"""Unit tests for SQLite v5 -> v6 migration (spec 022 F13).

Asserts that ``migrate_to_v6(db_path)``:

* Removes the legacy ``UNIQUE(source_video_id, target_video_id)`` table-level
  constraint from ``comparison_results`` while preserving all 43 columns
  byte-identical.
* Preserves all existing rows intact after the table swap.
* Recreates ``idx_comparison_results_unique_pair_per_run`` (UNIQUE) and all
  other existing indexes.
* Is idempotent: a second call is a no-op (no errors, schema unchanged,
  ``_schema_version`` has exactly one ``('spec-022', 'v1')`` row).
* Allows the same ``(source_video_id, target_video_id)`` pair to be inserted
  with different ``run_id`` values — the root F13 regression scenario.
* Raises ``MigrationPreconditionError`` when the ``comparison_results`` table
  is entirely absent from the database.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tube_scout.storage.migrate import MigrationPreconditionError, migrate_to_v6

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_COMPARISON_RESULTS_DDL = """
CREATE TABLE comparison_results (
    id                                INTEGER PRIMARY KEY AUTOINCREMENT,
    source_video_id                   TEXT NOT NULL,
    target_video_id                   TEXT NOT NULL,
    professor                         TEXT,
    course                            TEXT,
    week                              INTEGER,
    session                           INTEGER,
    year_from                         INTEGER,
    year_to                           INTEGER,
    i1_hash_match                     INTEGER NOT NULL DEFAULT 0,
    i2_cosine_similarity              REAL,
    i3_change_rate                    REAL,
    i4_new_term_count                 INTEGER,
    i5_duration_diff_seconds          REAL,
    suspicion_score                   REAL,
    grade                             TEXT,
    review_status                     TEXT NOT NULL DEFAULT 'UNREVIEWED',
    reviewed_at                       TEXT,
    reviewed_by                       TEXT,
    created_at                        TEXT NOT NULL,
    matching_mode                     TEXT NOT NULL DEFAULT 'M-default',
    professor_id                      TEXT,
    i6_longest_contiguous_seconds     REAL,
    i7_distribution_dispersion        REAL,
    i8_position_diversity             REAL,
    reuse_pattern                     TEXT,
    layer_attribution                 TEXT,
    baseline_subtracted_length_seconds REAL,
    pre_subtraction_i2                REAL,
    pre_subtraction_i6                REAL,
    audio_fp_hamming                  INTEGER,
    audio_fp_best_offset              REAL,
    audio_fp_overlap_seconds          REAL,
    source_type_pair                  TEXT,
    video_a_id                        TEXT,
    video_b_id                        TEXT,
    run_id                            TEXT REFERENCES reuse_runs(run_id),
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


def _seed_v5_with_legacy_unique(db_path: Path) -> None:
    """Create a minimal v5-shape DB that still carries the legacy UNIQUE.

    This reproduces the operator's production state: spec 019 migration
    ran (added run_id etc.) but the original ``UNIQUE(source_video_id,
    target_video_id)`` from spec 011 DDL was not removed.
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
                VALUES ('spec-013', 'v4', datetime('now'));
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-019', 'v1', datetime('now'));

            {_REUSE_RUNS_DDL};

            {_COMPARISON_RESULTS_DDL};

            CREATE INDEX IF NOT EXISTS idx_cr_grade ON comparison_results(grade);
            CREATE INDEX IF NOT EXISTS idx_cr_review ON comparison_results(review_status);
            CREATE INDEX IF NOT EXISTS idx_cr_mode ON comparison_results(matching_mode);
            CREATE INDEX IF NOT EXISTS idx_cr_prof ON comparison_results(professor_id);
            CREATE INDEX IF NOT EXISTS idx_cr_pattern ON comparison_results(reuse_pattern);
            CREATE INDEX IF NOT EXISTS idx_comparison_results_run_confidence
                ON comparison_results(run_id, confidence, tier2_evidence_score DESC);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_comparison_results_unique_pair_per_run
                ON comparison_results(run_id, video_a_id, video_b_id);
            """
        )
        conn.commit()
    finally:
        conn.close()


def _get_comparison_results_ddl(db_path: Path) -> str:
    """Return the current CREATE TABLE DDL for ``comparison_results``."""
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type='table' AND name='comparison_results'"
        ).fetchone()
        assert row is not None, "comparison_results table not found"
        return row[0]
    finally:
        conn.close()


@pytest.fixture
def v5_db(tmp_path: Path) -> Path:
    """Provide a freshly seeded v5 SQLite file (with legacy UNIQUE) for each test."""
    db = tmp_path / "content_reuse.db"
    _seed_v5_with_legacy_unique(db)
    return db


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------


def test_migrate_v6_removes_legacy_unique_constraint(v5_db: Path) -> None:
    """After v6 migration the DDL for comparison_results must not contain
    ``UNIQUE(source_video_id, target_video_id)``."""
    ddl_before = _get_comparison_results_ddl(v5_db)
    assert "UNIQUE(source_video_id, target_video_id)" in ddl_before, (
        "pre-condition: seed DB must carry the legacy UNIQUE constraint"
    )

    migrate_to_v6(v5_db)

    ddl_after = _get_comparison_results_ddl(v5_db)
    assert "UNIQUE(source_video_id, target_video_id)" not in ddl_after, (
        f"v6 migration must remove the legacy UNIQUE; DDL after: {ddl_after!r}"
    )


def test_migrate_v6_preserves_existing_rows(v5_db: Path) -> None:
    """All rows present before migration must survive the table swap intact."""
    conn = sqlite3.connect(str(v5_db))
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executemany(
            "INSERT INTO comparison_results "
            "(source_video_id, target_video_id, i1_hash_match, "
            " review_status, created_at, matching_mode) "
            "VALUES (?, ?, 0, 'UNREVIEWED', datetime('now'), 'M-default')",
            [("vid_a1", "vid_b1"), ("vid_a2", "vid_b2"), ("vid_a3", "vid_b3")],
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v6(v5_db)

    conn = sqlite3.connect(str(v5_db))
    try:
        rows = conn.execute(
            "SELECT source_video_id, target_video_id "
            "FROM comparison_results "
            "ORDER BY source_video_id"
        ).fetchall()
        assert len(rows) == 3, (
            f"expected 3 rows after migration, got {len(rows)}"
        )
        assert rows[0][0] == "vid_a1"
        assert rows[1][0] == "vid_a2"
        assert rows[2][0] == "vid_a3"

        # Verify all 43 columns present
        col_names = {
            row[1]
            for row in conn.execute("PRAGMA table_info('comparison_results')")
        }
        expected_columns = {
            "id", "source_video_id", "target_video_id", "professor", "course",
            "week", "session", "year_from", "year_to", "i1_hash_match",
            "i2_cosine_similarity", "i3_change_rate", "i4_new_term_count",
            "i5_duration_diff_seconds", "suspicion_score", "grade",
            "review_status", "reviewed_at", "reviewed_by", "created_at",
            "matching_mode", "professor_id", "i6_longest_contiguous_seconds",
            "i7_distribution_dispersion", "i8_position_diversity",
            "reuse_pattern", "layer_attribution",
            "baseline_subtracted_length_seconds",
            "pre_subtraction_i2", "pre_subtraction_i6",
            "audio_fp_hamming", "audio_fp_best_offset", "audio_fp_overlap_seconds",
            "source_type_pair", "video_a_id", "video_b_id", "run_id",
            "tier1_cosine_score", "tier1_fp_hamming", "tier2_evidence_score",
            "span_info_json", "confidence", "evaluated_at",
        }
        missing = expected_columns - col_names
        assert not missing, (
            f"comparison_results missing columns after v6 migration: {sorted(missing)}"
        )
    finally:
        conn.close()


def test_migrate_v6_preserves_unique_per_run_index(v5_db: Path) -> None:
    """The per-run UNIQUE index survives the v6 table swap."""
    migrate_to_v6(v5_db)

    conn = sqlite3.connect(str(v5_db))
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type='index' "
            "AND name='idx_comparison_results_unique_pair_per_run'"
        ).fetchone()
        assert row is not None, (
            "idx_comparison_results_unique_pair_per_run must be recreated after v6"
        )
        assert "UNIQUE" in (row[0] or "").upper(), (
            "idx_comparison_results_unique_pair_per_run must be UNIQUE"
        )
    finally:
        conn.close()


def test_migrate_v6_idempotent(v5_db: Path) -> None:
    """Calling migrate_to_v6 twice does not raise and leaves schema unchanged."""
    migrate_to_v6(v5_db)

    def _snapshot() -> dict[str, object]:
        c = sqlite3.connect(str(v5_db))
        try:
            objects = c.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' "
                "ORDER BY type, name"
            ).fetchall()
            col_names = sorted(
                row[1]
                for row in c.execute("PRAGMA table_info('comparison_results')")
            )
            ver_rows = c.execute(
                "SELECT spec, version FROM _schema_version ORDER BY spec"
            ).fetchall()
        finally:
            c.close()
        return {"objects": objects, "col_names": col_names, "ver_rows": ver_rows}

    before = _snapshot()

    # Second call must be a no-op.
    migrate_to_v6(v5_db)

    after = _snapshot()
    assert before == after, (
        "schema must be identical after second migrate_to_v6 call"
    )

    # Exactly one spec-022 v1 stamp.
    conn = sqlite3.connect(str(v5_db))
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM _schema_version "
            "WHERE spec='spec-022' AND version='v1'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1, (
        f"_schema_version must have exactly 1 row for ('spec-022','v1'), got {count}"
    )


def test_migrate_v6_allows_same_pair_different_runs(v5_db: Path) -> None:
    """After v6, two rows with the same source/target but different run_id succeed.

    This is the original F13 regression: the legacy UNIQUE on
    ``(source_video_id, target_video_id)`` blocked a second ``--force``
    run on the same pair (different ``run_id``).
    """
    migrate_to_v6(v5_db)

    conn = sqlite3.connect(str(v5_db))
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        # First run
        conn.execute(
            "INSERT INTO comparison_results "
            "(source_video_id, target_video_id, i1_hash_match, "
            " review_status, created_at, matching_mode, run_id) "
            "VALUES ('vid_src', 'vid_tgt', 0, 'UNREVIEWED', "
            "        datetime('now'), 'M-default', 'run-001')"
        )
        # Second run — same pair, different run_id.  Must NOT raise.
        conn.execute(
            "INSERT INTO comparison_results "
            "(source_video_id, target_video_id, i1_hash_match, "
            " review_status, created_at, matching_mode, run_id) "
            "VALUES ('vid_src', 'vid_tgt', 0, 'UNREVIEWED', "
            "        datetime('now'), 'M-default', 'run-002')"
        )
        conn.commit()

        count = conn.execute(
            "SELECT COUNT(*) FROM comparison_results "
            "WHERE source_video_id='vid_src' AND target_video_id='vid_tgt'"
        ).fetchone()[0]
        assert count == 2, (
            f"expected 2 rows for same pair with different run_id, got {count}"
        )
    finally:
        conn.close()


def test_migrate_v6_missing_table_raises(tmp_path: Path) -> None:
    """MigrationPreconditionError is raised when comparison_results is absent."""
    db = tmp_path / "no_cr.db"
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(
            "CREATE TABLE _schema_version ("
            "spec TEXT PRIMARY KEY, version TEXT NOT NULL, "
            "applied_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO _schema_version VALUES ('spec-013', 'v4', datetime('now'))"
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(MigrationPreconditionError) as exc_info:
        migrate_to_v6(db)

    assert "comparison_results" in str(exc_info.value).lower(), (
        f"error message should mention comparison_results, got: {exc_info.value!r}"
    )


def test_migrate_v6_tolerates_missing_schema_version(tmp_path: Path) -> None:
    """A DB with comparison_results but no _schema_version migrates cleanly.

    Important Issue 1 boundary contract: the idempotency guard must not
    crash on a fresh / hand-rolled DB whose ``_schema_version`` table has
    not been created yet. The runner proceeds to the precondition check
    and applies v6 normally, creating ``_schema_version`` along the way
    so the final stamp INSERT succeeds.
    """
    db = tmp_path / "no_schema_version.db"
    conn = sqlite3.connect(str(db))
    try:
        # No _schema_version table at all — only the v5 reuse_runs +
        # comparison_results shape (with the legacy UNIQUE).
        conn.executescript(
            f"""
            {_REUSE_RUNS_DDL};
            {_COMPARISON_RESULTS_DDL};
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Must NOT raise — proceed through migration.
    migrate_to_v6(db)

    # Verify v6 was applied: legacy UNIQUE gone + spec-022 stamp present.
    ddl = _get_comparison_results_ddl(db)
    assert "UNIQUE(source_video_id, target_video_id)" not in ddl, (
        "legacy UNIQUE must be removed even when _schema_version was absent"
    )
    conn = sqlite3.connect(str(db))
    try:
        rows = conn.execute(
            "SELECT spec, version FROM _schema_version "
            "WHERE spec='spec-022' AND version='v1'"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1, (
        f"_schema_version must contain exactly 1 spec-022 v1 row, got {len(rows)}"
    )


def test_migrate_v6_creates_v5_backup_file(v5_db: Path) -> None:
    """A ``<db>.v5.bak`` file is written before destructive DDL runs."""
    backup = v5_db.with_suffix(v5_db.suffix + ".v5.bak")
    assert not backup.exists(), "pre-condition: no stale backup present"

    pre_bytes = v5_db.read_bytes()

    migrate_to_v6(v5_db)

    assert backup.exists(), (
        f"expected backup file {backup} to exist after migrate_to_v6"
    )
    # Spec 025 FR-016: backup is Fernet-encrypted at rest; decrypting with
    # the active key must yield the byte-identical pre-migration database.
    import os

    from cryptography.fernet import Fernet

    from tube_scout.storage.backup_crypto import is_encrypted

    assert is_encrypted(backup), "backup must be Fernet-encrypted (FR-016)"
    key = os.environ["TUBE_SCOUT_BACKUP_KEY_B64"].encode()
    decrypted = Fernet(key).decrypt(backup.read_bytes())
    assert decrypted[:16].startswith(b"SQLite format 3"), (
        f"decrypted backup is not a SQLite database: header={decrypted[:16]!r}"
    )
    assert decrypted == pre_bytes, (
        "decrypted backup must be a byte-identical copy of the pre-migration DB"
    )
