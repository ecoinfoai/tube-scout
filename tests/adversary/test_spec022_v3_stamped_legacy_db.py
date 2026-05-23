"""Adversary — V3StampedLegacyDB (spec 022 T010 follow-up / commit 2918c77).

Motivation
----------
Commit ``2918c77`` (T010 follow-up) added a guard inside
``storage/content_db.py::migrate_to_v4`` that conditionally stamps
``_schema_version`` with ``('spec-013', 'v4')`` only when the table
exists. The motivation was: legacy v3-only test fixtures skip the
``migrate_to_v2`` path entirely (which is where ``_schema_version``
is normally created), so a naïve ``INSERT INTO`` would fail with
``no such table: _schema_version``.

This adversary verifies:

  1. A DB stamped only with ``_schema_version`` (no v4 tables, just
     a phantom stamp inserted by an older release) must NOT silently
     be considered v4-ready. ``migrate_to_v5`` must refuse because
     required v4 tables are missing.
  2. The v4 migration is *idempotent* — running it twice on the same
     DB must not duplicate-insert the stamp row or violate the PK.
  3. A DB at v3 (PRAGMA user_version=3) with the full v3 table set but
     no ``_schema_version`` table must still receive the v4 stamp via
     the CREATE-IF-NOT-EXISTS guard added in commit 2918c77.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tube_scout.storage.content_db import migrate_to_v3, migrate_to_v4
from tube_scout.storage.migrate import (
    MigrationPreconditionError,
    migrate_to_v5,
)


def _bootstrap_v3_baseline(db_path: Path, *, skip_schema_version: bool = False) -> None:
    """Mimic a legacy v3 fixture that skipped the v2 migration entirely."""
    conn = sqlite3.connect(str(db_path))
    try:
        # Bare-minimum tables that migrate_to_v3 requires to advance.
        ddl = """
            CREATE TABLE processing_status (
                video_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                status TEXT NOT NULL,
                error_message TEXT,
                updated_at TEXT
            );
            CREATE TABLE fingerprint_hashes (
                video_id TEXT PRIMARY KEY,
                hash BLOB NOT NULL
            );
            CREATE TABLE comparison_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_video_id TEXT,
                target_video_id TEXT,
                similarity REAL,
                matching_mode TEXT
            );
            CREATE TABLE quality_results (
                video_id TEXT PRIMARY KEY,
                quality_score REAL
            );
        """
        if not skip_schema_version:
            ddl += """
            CREATE TABLE _schema_version (
                spec TEXT PRIMARY KEY,
                version TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            """
        conn.executescript(ddl)
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()


def test_phantom_schema_version_without_v4_tables_does_not_promote_to_v4(
    tmp_path: Path,
) -> None:
    """A DB carrying only ``_schema_version`` (no v4 tables, e.g. half-init)
    must NOT be considered v4-ready by migrate_to_v5.

    The risk: an older buggy release that stamped ``_schema_version``
    before running the actual v4 DDL. If migrate_to_v5 trusted the stamp
    alone, it would happily proceed and emit cryptic errors when the
    Rust worker tries to read missing tables.
    """
    db_path = tmp_path / "content_reuse.db"
    # Create only the _schema_version table + a foreign spec stamp; do
    # NOT run migrate_to_v3/v4.
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE _schema_version ("
        "spec TEXT PRIMARY KEY, version TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO _schema_version VALUES ('spec-013', 'v4', '2026-05-23T00:00:00Z')"
    )
    conn.commit()
    conn.close()

    with pytest.raises(MigrationPreconditionError) as exc_info:
        migrate_to_v5(db_path)
    # The error must list at least one missing v4 table by name.
    msg = str(exc_info.value).lower()
    assert "missing v4 tables" in msg, (
        f"precondition error must surface 'Missing v4 tables: …'; got {msg!r}"
    )


def test_v3_only_fixture_without_schema_version_promotes_to_v4_via_guarded_create(
    tmp_path: Path,
) -> None:
    """Commit 2918c77 guard: migrate_to_v4 must CREATE _schema_version
    when absent, then stamp spec-013 v4. Without the guard, a legacy v3
    fixture would crash with ``no such table: _schema_version``."""
    db_path = tmp_path / "content_reuse.db"
    _bootstrap_v3_baseline(db_path, skip_schema_version=True)
    migrate_to_v3(db_path)

    # Should NOT raise — CREATE-IF-NOT-EXISTS guard is in place.
    migrate_to_v4(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        stamps = conn.execute(
            "SELECT spec, version FROM _schema_version"
        ).fetchall()
    finally:
        conn.close()
    assert ("spec-013", "v4") in stamps, (
        f"migrate_to_v4 must stamp spec-013 v4; got {stamps!r}"
    )


def test_migrate_to_v4_is_idempotent_on_schema_version_stamp(tmp_path: Path) -> None:
    """Running migrate_to_v4 twice must not duplicate the spec-013 row.

    ``INSERT OR IGNORE INTO _schema_version`` is the idempotency
    guarantee. A regression to plain ``INSERT INTO`` would raise
    ``UNIQUE constraint failed`` on the second call.
    """
    db_path = tmp_path / "content_reuse.db"
    _bootstrap_v3_baseline(db_path, skip_schema_version=False)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)
    # version is already 4; second call returns early.
    migrate_to_v4(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT spec, version FROM _schema_version WHERE spec = 'spec-013'"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1, (
        f"spec-013 v4 must appear exactly once after double migrate_to_v4; "
        f"got {rows!r}"
    )


def test_migrate_to_v5_on_v4_stamped_db_is_idempotent(tmp_path: Path) -> None:
    """Running migrate_to_v5 twice must be a no-op the second time."""
    db_path = tmp_path / "content_reuse.db"
    _bootstrap_v3_baseline(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)
    migrate_to_v5(db_path)
    # Second call must succeed.
    migrate_to_v5(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        # reuse_runs table exists exactly once.
        cnt = conn.execute(
            "SELECT count(*) FROM sqlite_master "
            "WHERE type='table' AND name='reuse_runs'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert cnt == 1
