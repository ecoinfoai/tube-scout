"""Cross-spec v4 -> v5 backward-compat regression tests (spec 019, T015).

Boundary contract: ``contracts/sqlite-schema.md`` §6.1 — the v5 migration
introduced by spec 019 MUST NOT break the SQL surface relied on by:

* spec 007 — ``comparison_results`` legacy SELECT (no ``run_id`` filter).
* spec 011 — cosine-cull SELECT against ``i2_cosine_similarity``.
* spec 013 — ``audio_fingerprint`` INSERT path (schema invariant).
* spec 017 — ``processing_status`` idempotent SELECT/INSERT guard.
* spec 018 — ``--force`` reason convention lives in CSV audit logs; the
  v5 SQLite migration must not introduce a colliding ``reason`` column
  on ``comparison_results``.

This is a regression-safety integration test: the assertions are
schema-level (re-running the prior spec's representative query against a
v5-migrated DB), not service-level. Path A from the T015 brief: the
spec text explicitly references schema operations ("audio_fingerprint
INSERT", "comparison_results SELECT"), and a service-level Path B would
require realistic audio/caption fixtures + network state outside the
scope of this regression matrix.

All five tests are expected to be GREEN on first run against the
post-T014 codebase — they document the invariants we will not break,
not behaviour still to be implemented.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tube_scout.storage.migrate import migrate_to_v5


def _seed_v4(db_path: Path) -> None:
    """Create a minimal v4 schema sufficient for the v5 migration boundary.

    Mirrors the helper in ``tests/unit/test_reuse_migration_v5.py``; the
    duplication is intentional so this integration test stays
    self-contained (Constitution §3.2 simplicity — no shared fixture
    plumbing for two callers).
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE _schema_version (
                spec       TEXT NOT NULL,
                version    TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                PRIMARY KEY (spec, version)
            );
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-018', 'v1', datetime('now'));

            CREATE TABLE channel_metadata (
                alias TEXT PRIMARY KEY
            );

            CREATE TABLE video_metadata (
                video_id TEXT PRIMARY KEY,
                title    TEXT
            );

            CREATE TABLE audio_fingerprint (
                video_id    TEXT PRIMARY KEY,
                fingerprint BLOB,
                duration    REAL
            );

            CREATE TABLE processing_status (
                video_id TEXT PRIMARY KEY,
                status   TEXT NOT NULL
            );

            CREATE TABLE quality_results (
                video_id TEXT PRIMARY KEY,
                flags    TEXT
            );

            CREATE TABLE comparison_results (
                video_a_id           TEXT NOT NULL,
                video_b_id           TEXT NOT NULL,
                i2_cosine_similarity REAL,
                audio_fp_hamming     INTEGER,
                PRIMARY KEY (video_a_id, video_b_id)
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def v4_db(tmp_path: Path) -> Path:
    """Provide a freshly seeded v4 SQLite file for each test."""
    db = tmp_path / "cross_spec.db"
    _seed_v4(db)
    return db


def test_spec013_fingerprint_insert_after_v5_migration(v4_db: Path) -> None:
    """spec 013 ``audio_fingerprint`` INSERT path is unaffected by v5 migration.

    Insert one v4-era fingerprint row, migrate to v5, insert a second
    fingerprint row using the *same* INSERT signature spec 013 uses,
    and assert both rows are visible to the SELECT spec 013 issues
    during fingerprint cull. v5 must not alter the ``audio_fingerprint``
    schema in any way that breaks this contract.
    """
    conn = sqlite3.connect(str(v4_db))
    try:
        conn.execute(
            "INSERT INTO audio_fingerprint "
            "(video_id, fingerprint, duration) VALUES (?, ?, ?)",
            ("v_pre_migration", b"\x00\x01\x02\x03", 120.5),
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        conn.execute(
            "INSERT INTO audio_fingerprint "
            "(video_id, fingerprint, duration) VALUES (?, ?, ?)",
            ("v_post_migration", b"\x04\x05\x06\x07", 200.0),
        )
        conn.commit()

        rows = conn.execute(
            "SELECT video_id, duration FROM audio_fingerprint "
            "ORDER BY video_id"
        ).fetchall()
    finally:
        conn.close()

    assert rows == [
        ("v_post_migration", 200.0),
        ("v_pre_migration", 120.5),
    ]


def test_spec011_cosine_cull_select_after_v5_migration(v4_db: Path) -> None:
    """spec 011 cosine-cull SELECT on legacy ``comparison_results`` still works.

    Spec 011's fullstack reuse pipeline issues a cosine-similarity
    threshold SELECT against ``comparison_results.i2_cosine_similarity``
    that pre-dates the v5 column expansion. After migration, the
    legacy query must continue to compile and return the same rows it
    did under v4.
    """
    conn = sqlite3.connect(str(v4_db))
    try:
        conn.execute(
            "INSERT INTO comparison_results "
            "(video_a_id, video_b_id, i2_cosine_similarity, audio_fp_hamming) "
            "VALUES (?, ?, ?, ?)",
            ("vid_A", "vid_B", 0.85, 12),
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        rows = conn.execute(
            "SELECT video_a_id, video_b_id, i2_cosine_similarity "
            "FROM comparison_results "
            "WHERE i2_cosine_similarity >= ?",
            (0.55,),
        ).fetchall()
    finally:
        conn.close()

    assert rows == [("vid_A", "vid_B", 0.85)]


def test_spec017_ingest_idempotent_guard_after_v5_migration(
    v4_db: Path,
) -> None:
    """spec 017 ``processing_status`` idempotent guard still functions after v5.

    Spec 017's ingest orchestrator reads ``processing_status`` before
    re-processing a video (the idempotent SELECT) and inserts new
    rows for unseen videos. v5 must not touch this table; the query
    surface must remain byte-identical.
    """
    conn = sqlite3.connect(str(v4_db))
    try:
        conn.execute(
            "INSERT INTO processing_status (video_id, status) VALUES (?, ?)",
            ("vid_X", "done"),
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        row = conn.execute(
            "SELECT status FROM processing_status WHERE video_id = ?",
            ("vid_X",),
        ).fetchone()
        assert row is not None
        assert row[0] == "done"

        conn.execute(
            "INSERT INTO processing_status (video_id, status) VALUES (?, ?)",
            ("vid_Y", "pending"),
        )
        conn.commit()

        count = conn.execute(
            "SELECT COUNT(*) FROM processing_status"
        ).fetchone()[0]
    finally:
        conn.close()

    assert count == 2


def test_spec018_audit_csv_schema_unaffected_by_v5_migration(
    v4_db: Path,
) -> None:
    """spec 018 ``--force`` ``reason`` CSV convention is not shadowed by v5.

    Spec 018 writes ``--force`` reasons to a CSV audit log; the
    ``reason`` field is a CSV-layer concept and must not collide with a
    SQLite column. The v5 migration introduces ``reuse_runs.reason``
    (spec 019's reuse-run termination reason) — that is the *only*
    place a ``reason`` column may appear. In particular,
    ``comparison_results`` must NOT gain a ``reason`` column, which
    would silently shadow spec 018's CSV semantics.
    """
    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        reuse_runs_cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info('reuse_runs')")
        }
        cr_cols = {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info('comparison_results')"
            )
        }
    finally:
        conn.close()

    assert "reason" in reuse_runs_cols, (
        "spec 019 reuse_runs.reason should exist as the sole 'reason' "
        "column in v5"
    )
    assert "reason" not in cr_cols, (
        "comparison_results must NOT add a 'reason' column — spec 018 "
        "reserves 'reason' for CSV audit logs, not SQLite. v5 'reason' "
        "lives in reuse_runs."
    )


def test_spec007_comparison_results_legacy_select_after_v5(
    v4_db: Path,
) -> None:
    """spec 007 ``comparison_results`` legacy SELECT still returns all rows.

    Spec 007's content-reuse SELECT predates the v5 ``run_id`` /
    ``confidence`` columns. A query that does not filter on those new
    columns must continue to return every row written under the v4
    schema after the migration runs.
    """
    conn = sqlite3.connect(str(v4_db))
    try:
        for a, b in [("v1", "v2"), ("v3", "v4"), ("v5", "v6")]:
            conn.execute(
                "INSERT INTO comparison_results "
                "(video_a_id, video_b_id, i2_cosine_similarity) "
                "VALUES (?, ?, ?)",
                (a, b, 0.7),
            )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        rows = conn.execute(
            "SELECT video_a_id, video_b_id FROM comparison_results "
            "ORDER BY video_a_id"
        ).fetchall()
    finally:
        conn.close()

    assert len(rows) == 3
    assert rows[0] == ("v1", "v2")
    assert rows[1] == ("v3", "v4")
    assert rows[2] == ("v5", "v6")
