"""Unit tests for SQLite v6 -> v7 migration (spec 023 T006/T007).

Asserts that ``migrate_to_v7(db_path)``:

* Activates the ``match_spans`` table (spec 011 권위 schema byte-identical)
  with ``CREATE TABLE IF NOT EXISTS`` + ``idx_span_cmp`` index.
* Adds ``reuse_runs.threshold_distribution_json TEXT`` column without
  affecting existing rows (NULL default).
* Stamps ``_schema_version`` with ``('spec-023', 'v1')`` and preserves
  the pre-existing ``('spec-022', 'v1')`` stamp.
* Is idempotent: a second call is a no-op (no errors, schema unchanged,
  exactly one ``('spec-023', 'v1')`` row).
* Creates a byte-identical ``.v6.bak`` backup before destructive DDL.
* Tolerates a fresh DB whose ``_schema_version`` table does not yet
  exist (graceful early-path).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tube_scout.storage.migrate import migrate_to_v6, migrate_to_v7

# ---------------------------------------------------------------------------
# Helpers — reuse the same v5-shape DDL the v6 tests use so the two test
# suites validate the migration chain against identical baselines.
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
    """Create a minimal v5-shape DB with the legacy UNIQUE constraint.

    Mirrors :func:`tests.unit.test_v6_migration._seed_v5_with_legacy_unique`
    so the v7 tests start from the same baseline the v6 suite validates.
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


def _column_exists(db_path: Path, table: str, column: str) -> bool:
    """Return ``True`` when ``column`` exists on ``table``."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT name FROM pragma_table_info(?)", (table,)
        ).fetchall()
        return any(row[0] == column for row in rows)
    finally:
        conn.close()


@pytest.fixture
def v6_db(tmp_path: Path) -> Path:
    """Provide a v6-migrated SQLite file (spec 022 stamp present)."""
    db = tmp_path / "content_reuse.db"
    _seed_v5_with_legacy_unique(db)
    migrate_to_v6(db)
    return db


# ---------------------------------------------------------------------------
# Test cases (8 RED tests per T006)
# ---------------------------------------------------------------------------


def test_migrate_v7_fresh_db_stamps_both_v6_and_v7(tmp_path: Path) -> None:
    """A v5-shape DB advanced through v6 then v7 carries both stamps."""
    db = tmp_path / "fresh.db"
    _seed_v5_with_legacy_unique(db)

    migrate_to_v6(db)
    migrate_to_v7(db)

    conn = sqlite3.connect(str(db))
    try:
        stamps = {
            (row[0], row[1])
            for row in conn.execute(
                "SELECT spec, version FROM _schema_version"
            ).fetchall()
        }
    finally:
        conn.close()

    assert ("spec-022", "v1") in stamps, (
        f"v6 stamp must survive v7 migration, got {stamps}"
    )
    assert ("spec-023", "v1") in stamps, (
        f"v7 migration must stamp ('spec-023', 'v1'), got {stamps}"
    )


def test_migrate_v7_on_v6_db_activates_match_spans(v6_db: Path) -> None:
    """v7 migration creates the ``match_spans`` table on a v6-migrated DB."""
    # Pre-condition: match_spans must not exist yet.
    conn = sqlite3.connect(str(v6_db))
    try:
        row = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='match_spans'"
        ).fetchone()
    finally:
        conn.close()
    assert row is None, "pre-condition: match_spans must be absent on v6 DB"

    migrate_to_v7(v6_db)

    conn = sqlite3.connect(str(v6_db))
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type='table' AND name='match_spans'"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None, "match_spans table must exist after v7 migration"

    ddl = row[0]
    # Spec 011 권위 byte-identical schema markers.
    assert "comparison_id" in ddl, f"missing comparison_id column: {ddl!r}"
    assert "span_index" in ddl, f"missing span_index column: {ddl!r}"
    assert "PRIMARY KEY" in ddl.upper(), (
        f"match_spans must declare composite PRIMARY KEY: {ddl!r}"
    )
    assert "start_a_seconds" in ddl
    assert "end_a_seconds" in ddl
    assert "length_seconds" in ddl
    assert "baseline_subtracted" in ddl
    assert "whitelisted" in ddl


def test_migrate_v7_idempotent(v6_db: Path) -> None:
    """Calling migrate_to_v7 twice does not raise and leaves schema unchanged."""
    migrate_to_v7(v6_db)

    def _snapshot() -> dict[str, object]:
        c = sqlite3.connect(str(v6_db))
        try:
            objects = c.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' "
                "ORDER BY type, name"
            ).fetchall()
            cr_cols = sorted(
                row[1]
                for row in c.execute("PRAGMA table_info('comparison_results')")
            )
            ms_cols = sorted(
                row[1]
                for row in c.execute("PRAGMA table_info('match_spans')")
            )
            rr_cols = sorted(
                row[1]
                for row in c.execute("PRAGMA table_info('reuse_runs')")
            )
            ver_rows = c.execute(
                "SELECT spec, version FROM _schema_version ORDER BY spec"
            ).fetchall()
        finally:
            c.close()
        return {
            "objects": objects,
            "cr_cols": cr_cols,
            "ms_cols": ms_cols,
            "rr_cols": rr_cols,
            "ver_rows": ver_rows,
        }

    before = _snapshot()

    # Second call must be a no-op.
    migrate_to_v7(v6_db)

    after = _snapshot()
    assert before == after, (
        "schema must be identical after second migrate_to_v7 call"
    )

    # Exactly one spec-023 v1 stamp.
    conn = sqlite3.connect(str(v6_db))
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM _schema_version "
            "WHERE spec='spec-023' AND version='v1'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1, (
        f"_schema_version must have exactly 1 spec-023 v1 row, got {count}"
    )


def test_migrate_v7_preserves_v6_bak(v6_db: Path) -> None:
    """A ``<db>.v6.bak`` file is written before destructive DDL runs."""
    backup = v6_db.with_suffix(v6_db.suffix + ".v6.bak")
    assert not backup.exists(), "pre-condition: no stale .v6.bak present"

    pre_bytes = v6_db.read_bytes()

    migrate_to_v7(v6_db)

    assert backup.exists(), (
        f"expected backup file {backup} to exist after migrate_to_v7"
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


def test_migrate_v7_preserves_existing_reuse_runs(v6_db: Path) -> None:
    """ALTER TABLE ADD COLUMN does not affect pre-existing reuse_runs rows."""
    conn = sqlite3.connect(str(v6_db))
    try:
        conn.execute(
            "INSERT INTO reuse_runs (run_id, department, started_at) "
            "VALUES ('run-pre-v7', 'nursing', datetime('now'))"
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v7(v6_db)

    conn = sqlite3.connect(str(v6_db))
    try:
        row = conn.execute(
            "SELECT run_id, department, threshold_distribution_json "
            "FROM reuse_runs WHERE run_id='run-pre-v7'"
        ).fetchone()
    finally:
        conn.close()

    assert row is not None, "pre-existing reuse_runs row must survive v7 migration"
    assert row[0] == "run-pre-v7"
    assert row[1] == "nursing"
    assert row[2] is None, (
        f"threshold_distribution_json must default NULL for pre-existing rows, "
        f"got {row[2]!r}"
    )


def test_migrate_v7_handles_missing_schema_version_table(
    tmp_path: Path,
) -> None:
    """A v6-shape DB whose ``_schema_version`` table is absent migrates cleanly.

    Mirrors the v6 runner's boundary tolerance: a fresh / hand-rolled DB
    that carries comparison_results + reuse_runs but no _schema_version
    must not trip the idempotency guard. The runner falls through to the
    DDL execution path which creates the table via ``CREATE TABLE IF NOT
    EXISTS`` (or via the v6 stamp INSERT path if the v6 migration also
    ran).
    """
    db = tmp_path / "no_schema_version.db"
    conn = sqlite3.connect(str(db))
    try:
        # No _schema_version table at all — only reuse_runs +
        # comparison_results without the legacy UNIQUE so v6 isn't
        # required for the test scope.
        conn.executescript(
            f"""
            {_REUSE_RUNS_DDL};
            CREATE TABLE comparison_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_video_id TEXT NOT NULL,
                target_video_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                matching_mode TEXT NOT NULL DEFAULT 'M-default',
                i1_hash_match INTEGER NOT NULL DEFAULT 0,
                review_status TEXT NOT NULL DEFAULT 'UNREVIEWED'
            );
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Must NOT raise — proceed through migration.
    migrate_to_v7(db)

    # Verify v7 was applied: match_spans + reuse_runs column + stamp.
    assert _column_exists(db, "reuse_runs", "threshold_distribution_json"), (
        "threshold_distribution_json column must be added even when "
        "_schema_version was absent"
    )
    conn = sqlite3.connect(str(db))
    try:
        ms = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='match_spans'"
        ).fetchone()
        stamp = conn.execute(
            "SELECT spec, version FROM _schema_version "
            "WHERE spec='spec-023' AND version='v1'"
        ).fetchone()
    finally:
        conn.close()
    assert ms is not None, "match_spans must be activated even without _schema_version"
    assert stamp is not None, (
        "_schema_version must carry spec-023 v1 row after migration"
    )


def test_migrate_v7_creates_match_spans_index(v6_db: Path) -> None:
    """``idx_span_cmp`` is created on ``match_spans(comparison_id)``."""
    migrate_to_v7(v6_db)

    conn = sqlite3.connect(str(v6_db))
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type='index' AND name='idx_span_cmp'"
        ).fetchone()
    finally:
        conn.close()

    assert row is not None, (
        "idx_span_cmp must be created on match_spans after v7 migration"
    )
    assert "match_spans" in (row[0] or ""), (
        f"idx_span_cmp must target match_spans table: {row[0]!r}"
    )
    assert "comparison_id" in (row[0] or ""), (
        f"idx_span_cmp must index comparison_id: {row[0]!r}"
    )


def test_migrate_v7_adds_threshold_distribution_column(v6_db: Path) -> None:
    """``reuse_runs.threshold_distribution_json TEXT`` is added (NULL default)."""
    assert not _column_exists(v6_db, "reuse_runs", "threshold_distribution_json"), (
        "pre-condition: column must be absent on v6 baseline"
    )

    migrate_to_v7(v6_db)

    assert _column_exists(v6_db, "reuse_runs", "threshold_distribution_json"), (
        "threshold_distribution_json column must exist after v7 migration"
    )

    # Verify the column is nullable (TEXT default NULL) by inserting a row
    # without the column and reading it back.
    conn = sqlite3.connect(str(v6_db))
    try:
        conn.execute(
            "INSERT INTO reuse_runs (run_id, department, started_at) "
            "VALUES ('run-null-test', 'nursing', datetime('now'))"
        )
        conn.commit()
        row = conn.execute(
            "SELECT threshold_distribution_json FROM reuse_runs "
            "WHERE run_id='run-null-test'"
        ).fetchone()
    finally:
        conn.close()

    assert row is not None
    assert row[0] is None, (
        f"threshold_distribution_json must default NULL, got {row[0]!r}"
    )
