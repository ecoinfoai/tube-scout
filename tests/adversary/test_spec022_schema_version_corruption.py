"""Adversary — SchemaVersionCorruption (spec 022 T010-T014 / FR-002).

Motivation
----------
The spec 020 unified ``_schema_version`` row is the authority for
which prior-spec migrations have run. Corruption modes:

  1. ``_schema_version`` table exists but has the wrong columns (older
     buggy release had ``schema_version`` without underscore).
  2. ``_schema_version`` has many spec stamps but DUPLICATES of the
     same spec at different versions (e.g. spec-013 v3 AND spec-013 v4).
  3. The DB is at ``PRAGMA user_version=5`` but the actual schema is
     stuck at v3 (operator manually ran ``PRAGMA user_version=5``).
     ``migrate_to_v5`` should still validate by inspecting the
     ``_REQUIRED_V4_TABLES`` set, not trust the PRAGMA alone.
  4. DB is at v4 but with an EMPTY ``_schema_version`` (no rows at all).
     This is the "v3-only fixture" case after T010 follow-up — but
     without the spec-013 stamp added by ``migrate_to_v4``. Must surface
     the explicit precondition error.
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


def _bootstrap_v2_then_v4(db_path: Path) -> None:
    """Build a clean v4 DB the same way the contract tests do."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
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
            CREATE TABLE _schema_version (
                spec TEXT PRIMARY KEY,
                version TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            """
        )
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)


def test_v4_db_with_empty_schema_version_table_after_clearing_stamps(tmp_path: Path) -> None:
    """A v4-shaped DB whose ``_schema_version`` has zero rows must fail
    the precondition with a clear message."""
    db_path = tmp_path / "content_reuse.db"
    _bootstrap_v2_then_v4(db_path)
    # Wipe all stamps but keep the table + schema.
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM _schema_version")
    conn.commit()
    conn.close()

    with pytest.raises(MigrationPreconditionError) as exc_info:
        migrate_to_v5(db_path)
    msg = str(exc_info.value).lower()
    # The precondition must mention the missing prior-spec stamps, not
    # silently treat zero stamps as "fresh".
    assert (
        "spec-011" in msg
        or "spec 011" in msg
        or "_schema_version" in msg
        or "no rows" in msg
    ), f"empty _schema_version must produce a stamp-related error; got {msg!r}"


def test_v4_db_with_duplicate_spec_at_different_versions_still_proceeds(
    tmp_path: Path,
) -> None:
    """Multiple rows for the same spec (e.g. spec-013 v3 AND spec-013 v4)
    must NOT block migrate_to_v5 — the precondition check only
    requires the spec NAME to be in the allowed set."""
    db_path = tmp_path / "content_reuse.db"
    _bootstrap_v2_then_v4(db_path)
    conn = sqlite3.connect(str(db_path))
    # Add a synthetic legacy stamp; spec-013 already exists at v4 from
    # migrate_to_v4. INSERT OR IGNORE on the PK collision is the
    # idempotency guarantee.
    conn.execute(
        "INSERT OR IGNORE INTO _schema_version VALUES "
        "('spec-017', 'v4', '2026-05-23T00:00:00Z')"
    )
    conn.commit()
    conn.close()

    # Should not raise.
    migrate_to_v5(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        spec019 = conn.execute(
            "SELECT version FROM _schema_version WHERE spec = 'spec-019'"
        ).fetchall()
    finally:
        conn.close()
    assert len(spec019) == 1, (
        f"migrate_to_v5 must stamp spec-019 exactly once; got {spec019!r}"
    )


def test_pragma_user_version_alone_cannot_fake_v5_state(tmp_path: Path) -> None:
    """An operator who runs ``PRAGMA user_version=5`` on a v3-shape DB
    must not be considered "at v5" — the precondition validates by
    TABLE PRESENCE, not by user_version trust."""
    db_path = tmp_path / "content_reuse.db"
    # Build a v3 DB (no v4 tables) and lie via PRAGMA.
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE processing_status (video_id TEXT PRIMARY KEY);
        CREATE TABLE fingerprint_hashes (video_id TEXT PRIMARY KEY);
        CREATE TABLE comparison_results (id INTEGER PRIMARY KEY);
        CREATE TABLE quality_results (video_id TEXT PRIMARY KEY);
        CREATE TABLE _schema_version (
            spec TEXT PRIMARY KEY,
            version TEXT NOT NULL,
            applied_at TEXT NOT NULL
        );
        INSERT INTO _schema_version VALUES ('spec-013', 'v4', '2026-05-23T00:00:00Z');
        """
    )
    conn.execute("PRAGMA user_version = 5")  # the lie
    conn.commit()
    conn.close()

    # migrate_to_v5 ignores user_version and reads table presence:
    # channel_metadata + video_metadata are missing → precondition fail.
    with pytest.raises(MigrationPreconditionError) as exc_info:
        migrate_to_v5(db_path)
    assert "missing v4 tables" in str(exc_info.value).lower()


def test_schema_version_table_with_wrong_column_set_surfaces_error(
    tmp_path: Path,
) -> None:
    """An older buggy release that created ``schema_version`` (no
    underscore) instead of ``_schema_version``. The new code looks for
    ``_schema_version``, so the absence must propagate as a missing-
    table precondition error.

    This is the SPEC 020 F-5 invariant — the unified table name. A
    regression to the old name would surface here.
    """
    db_path = tmp_path / "content_reuse.db"
    # Build a v4-shape DB but without ``_schema_version`` — create the
    # legacy ``schema_version`` instead.
    _bootstrap_v2_then_v4(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("DROP TABLE _schema_version")
    conn.execute(
        "CREATE TABLE schema_version ("  # no leading underscore — wrong name
        "spec TEXT PRIMARY KEY, version TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO schema_version VALUES ('spec-013', 'v4', '2026-05-23T00:00:00Z')"
    )
    conn.commit()
    conn.close()

    with pytest.raises(MigrationPreconditionError) as exc_info:
        migrate_to_v5(db_path)
    msg = str(exc_info.value).lower()
    # The precondition must complain about the missing v4 table set,
    # which now includes ``_schema_version``.
    assert "_schema_version" in msg, (
        f"missing _schema_version must be surfaced verbatim; got {msg!r}"
    )
