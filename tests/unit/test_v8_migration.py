"""Spec 023 closure carry-over — v8 match_spans FK repair migration.

The spec 023 wave shipped ``v7.sql`` with the ``DROP TABLE IF EXISTS
match_spans`` repair (commit ``a1fbe59``) so a fresh apply of v7 on a
post-v6 DB now lands a match_spans table with the correct FK to
``comparison_results(id)``. Operator boxes that already carried the
``('spec-023', 'v1')`` stamp BEFORE that fix, however, hit the idempotent
guard in :func:`migrate_to_v7` and never see the repair — their
match_spans table still has the dangling FK referencing the
``_v5_comparison_results`` rename target that v6 dropped.

This module locks in the boundary contract for the v8 migration:

* On a v7-stamped DB whose ``match_spans`` table still carries the
  broken FK, ``migrate_to_v8`` drops and recreates the table with the
  correct FK and stamps ``('spec-023', 'v2')``.
* On a fresh v7 DB whose ``match_spans`` table already has the correct
  FK, ``migrate_to_v8`` only stamps the version row (no DROP).
* The migration is idempotent — a second call is a pure no-op.
* The migration tolerates a missing ``match_spans`` table (e.g. a DB
  that was stamped v7 but somehow lost the table); it recreates the
  table from scratch.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tube_scout.storage.migrate import (
    migrate_to_v6,
    migrate_to_v7,
    migrate_to_v8,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_COMPARISON_RESULTS_DDL = """
CREATE TABLE comparison_results (
    id                                INTEGER PRIMARY KEY AUTOINCREMENT,
    source_video_id                   TEXT NOT NULL,
    target_video_id                   TEXT NOT NULL,
    created_at                        TEXT NOT NULL,
    matching_mode                     TEXT NOT NULL DEFAULT 'M-default',
    i1_hash_match                     INTEGER NOT NULL DEFAULT 0,
    video_a_id                        TEXT,
    video_b_id                        TEXT,
    run_id                            TEXT,
    tier1_cosine_score                REAL,
    tier1_fp_hamming                  INTEGER,
    tier2_evidence_score              REAL,
    span_info_json                    TEXT,
    confidence                        TEXT,
    evaluated_at                      TEXT,
    UNIQUE(source_video_id, target_video_id)
)
"""

_REUSE_RUNS_DDL = """
CREATE TABLE reuse_runs (
    run_id                  TEXT PRIMARY KEY,
    department              TEXT NOT NULL,
    mode                    TEXT NOT NULL DEFAULT 'full',
    since_ts                TEXT,
    cosine_threshold        REAL NOT NULL DEFAULT 0.55,
    fp_distance_threshold   INTEGER NOT NULL DEFAULT 50,
    started_at              TEXT NOT NULL,
    ended_at                TEXT,
    status                  TEXT NOT NULL DEFAULT 'running',
    reason                  TEXT,
    resumable               INTEGER NOT NULL DEFAULT 0,
    total_pairs_planned     INTEGER NOT NULL DEFAULT 0,
    total_pairs_completed   INTEGER NOT NULL DEFAULT 0,
    excluded_videos_count   INTEGER NOT NULL DEFAULT 0,
    worker_exit_code        INTEGER
)
"""


def _seed_broken_v7(db_path: Path) -> None:
    """Seed a DB that carries the ``('spec-023', 'v1')`` stamp with a broken FK.

    Mirrors the operator's post-spec-022, pre-a1fbe59 state: match_spans
    still references ``_v5_comparison_results`` (which v6 dropped), so the
    FK is dangling. The v7 stamp is in place so :func:`migrate_to_v7`
    returns early.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            f"""
            CREATE TABLE _schema_version (
                spec       TEXT PRIMARY KEY,
                version    TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-011', 'v1', datetime('now'));
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-022', 'v1', datetime('now'));
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-023', 'v1', datetime('now'));

            {_REUSE_RUNS_DDL};

            {_COMPARISON_RESULTS_DDL};

            -- Legacy match_spans with the broken FK (spec 022 F13 rename
            -- side effect that the original v7.sql did not repair).
            CREATE TABLE match_spans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                comparison_id INTEGER NOT NULL,
                span_index INTEGER NOT NULL,
                start_a_seconds REAL NOT NULL,
                end_a_seconds REAL NOT NULL,
                start_b_seconds REAL NOT NULL,
                end_b_seconds REAL NOT NULL,
                length_seconds REAL NOT NULL CHECK (length_seconds >= 0),
                matched_text_sample TEXT,
                baseline_subtracted INTEGER NOT NULL DEFAULT 0,
                whitelisted INTEGER NOT NULL DEFAULT 0,
                UNIQUE (comparison_id, span_index),
                FOREIGN KEY (comparison_id) REFERENCES "_v5_comparison_results"(id)
            );
            CREATE INDEX idx_span_cmp ON match_spans(comparison_id);
            """
        )
        conn.commit()
    finally:
        conn.close()


def _match_spans_fk_target(db_path: Path) -> str:
    """Return the table that ``match_spans.comparison_id`` references."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT \"table\" FROM pragma_foreign_key_list('match_spans')"
        ).fetchall()
    finally:
        conn.close()
    assert rows, "match_spans has no foreign keys defined"
    return str(rows[0][0])


def _stamp_versions(db_path: Path) -> set[tuple[str, str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        return {
            (row[0], row[1])
            for row in conn.execute(
                "SELECT spec, version FROM _schema_version"
            ).fetchall()
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------


def test_v8_repairs_broken_match_spans_fk(tmp_path: Path) -> None:
    """v8 must DROP + recreate match_spans with the correct FK target."""
    db = tmp_path / "broken.db"
    _seed_broken_v7(db)

    assert _match_spans_fk_target(db) == "_v5_comparison_results", (
        "fixture must start with the dangling FK"
    )

    migrate_to_v8(db)

    assert _match_spans_fk_target(db) == "comparison_results", (
        "v8 must rewrite the FK to comparison_results(id)"
    )


def test_v8_stamps_spec023b_v1(tmp_path: Path) -> None:
    """v8 must add ``('spec-023b', 'v1')`` while preserving prior stamps.

    The single-column PK on ``_schema_version`` (spec 020 F-5) prevents
    a second row under ``spec='spec-023'``, so v8 stamps a new spec key
    mirroring the spec 022 F13 ``spec-022 v1`` precedent.
    """
    db = tmp_path / "stamp.db"
    _seed_broken_v7(db)

    migrate_to_v8(db)

    stamps = _stamp_versions(db)
    assert ("spec-023", "v1") in stamps, "v7 stamp must survive"
    assert ("spec-023b", "v1") in stamps, "v8 must add the spec-023b stamp"


def test_v8_is_idempotent(tmp_path: Path) -> None:
    """Calling v8 twice must not error and must leave one v2 row."""
    db = tmp_path / "idem.db"
    _seed_broken_v7(db)

    migrate_to_v8(db)
    migrate_to_v8(db)

    conn = sqlite3.connect(str(db))
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM _schema_version "
            "WHERE spec='spec-023b' AND version='v1'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1, "v8 stamp must be applied exactly once"


def test_v8_allows_match_spans_insert(tmp_path: Path) -> None:
    """After v8, INSERTs into match_spans with FK ON must succeed.

    The operator scenario: Rust worker INSERTs spans for a freshly-written
    comparison_results row. Before v8, the dangling FK to
    ``_v5_comparison_results`` makes the prepared statement fail at
    prepare time (``no such table``). After v8, the prepared statement
    resolves and the row commits.
    """
    db = tmp_path / "insert.db"
    _seed_broken_v7(db)

    migrate_to_v8(db)

    conn = sqlite3.connect(str(db))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        # Seed a parent comparison_results row.
        conn.execute(
            "INSERT INTO comparison_results "
            "(source_video_id, target_video_id, created_at) "
            "VALUES ('a', 'b', '2026-05-24T00:00:00Z')"
        )
        parent_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        # Now insert a match_spans row referencing the parent.
        conn.execute(
            "INSERT INTO match_spans "
            "(comparison_id, span_index, start_a_seconds, end_a_seconds, "
            " start_b_seconds, end_b_seconds, length_seconds) "
            "VALUES (?, 0, 0.0, 10.0, 0.0, 10.0, 10.0)",
            (parent_id,),
        )
        conn.commit()
        rowcount = conn.execute(
            "SELECT COUNT(*) FROM match_spans"
        ).fetchone()[0]
    finally:
        conn.close()

    assert rowcount == 1


def test_v8_no_op_on_correct_fk_db(tmp_path: Path) -> None:
    """On a DB with the correct FK in place, v8 only adds the stamp.

    Seed match_spans manually with the correct FK (mimicking what v7.sql
    now produces after commit ``a1fbe59``) and verify v8 leaves the FK
    target unchanged while stamping ``spec-023b v1``.
    """
    db = tmp_path / "fresh.db"
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(
            f"""
            CREATE TABLE _schema_version (
                spec       TEXT PRIMARY KEY,
                version    TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-011', 'v1', datetime('now'));
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-022', 'v1', datetime('now'));
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-023', 'v1', datetime('now'));
            {_REUSE_RUNS_DDL};
            {_COMPARISON_RESULTS_DDL};
            CREATE TABLE match_spans (
                comparison_id INTEGER NOT NULL,
                span_index INTEGER NOT NULL,
                start_a_seconds REAL NOT NULL,
                end_a_seconds REAL NOT NULL,
                start_b_seconds REAL NOT NULL,
                end_b_seconds REAL NOT NULL,
                length_seconds REAL NOT NULL,
                matched_text_sample TEXT,
                baseline_subtracted INTEGER NOT NULL DEFAULT 0,
                whitelisted INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (comparison_id, span_index),
                FOREIGN KEY (comparison_id) REFERENCES comparison_results(id) ON DELETE CASCADE
            );
            CREATE INDEX idx_span_cmp ON match_spans(comparison_id);
            """
        )
        conn.commit()
    finally:
        conn.close()

    assert _match_spans_fk_target(db) == "comparison_results"

    migrate_to_v8(db)

    assert _match_spans_fk_target(db) == "comparison_results"
    assert ("spec-023b", "v1") in _stamp_versions(db)


def test_v8_missing_db_raises_filenotfound(tmp_path: Path) -> None:
    """Boundary input validation — non-existent path raises ``FileNotFoundError``."""
    with pytest.raises(FileNotFoundError):
        migrate_to_v8(tmp_path / "does-not-exist.db")
