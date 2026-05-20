-- =================================================================
-- spec 019 — SQLite v4 -> v5 migration (2026-05-18)
-- See specs/019-reuse-rust-worker/data-model.md §"v4 -> v5 마이그레이션"
-- for the authoritative DDL this file reproduces.
--
-- T014-runner contract: the Python runner (tube_scout.storage.migrate)
-- MUST gate each ALTER TABLE ADD COLUMN statement below with a
-- pragma_table_info() pre-check. SQLite's ALTER TABLE ADD COLUMN does
-- NOT support IF NOT EXISTS, so a naive second invocation would fail
-- with "duplicate column". CREATE TABLE / CREATE INDEX are already
-- idempotent via IF NOT EXISTS.
-- =================================================================

PRAGMA foreign_keys = ON;

-- 0) Jettison the buggy ``schema_version`` (no-underscore) table left
--    by pre-spec-020 v5.sql runs. ``_schema_version`` (spec 011 form)
--    is the sole authoritative schema-version surface from spec 020
--    onwards — see specs/020-cross-spec-integration-closure/
--    research.md R-3 + data-model.md E-4.
-- -----------------------------------------------------------------
DROP TABLE IF EXISTS schema_version;

-- 0a) Guarantee the authoritative ``_schema_version`` table exists.
--     spec 011's migrate_to_v2 already creates it on every database
--     that ran through that path; the IF NOT EXISTS guard makes this
--     statement safe on fresh databases (e.g. composite-PK shape
--     specified by data-model.md E-4).
-- -----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS _schema_version (
    spec       TEXT NOT NULL,
    version    TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    PRIMARY KEY (spec, version)
);

-- 1) reuse_runs — analysis run (Reuse Run entity)
-- -----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS reuse_runs (
    run_id                  TEXT PRIMARY KEY,
    department              TEXT NOT NULL,
    mode                    TEXT NOT NULL,
    since_ts                TEXT,
    cosine_threshold        REAL NOT NULL,
    fp_distance_threshold   INTEGER NOT NULL,
    started_at              TEXT NOT NULL,
    ended_at                TEXT,
    status                  TEXT NOT NULL,
    reason                  TEXT,
    resumable               INTEGER NOT NULL DEFAULT 0,
    total_pairs_planned     INTEGER NOT NULL DEFAULT 0,
    total_pairs_completed   INTEGER NOT NULL DEFAULT 0,
    excluded_videos_count   INTEGER NOT NULL DEFAULT 0,
    worker_exit_code        INTEGER,
    CHECK (mode IN ('full', 'incremental')),
    CHECK (status IN ('running', 'success', 'partial', 'failed')),
    CHECK (resumable IN (0, 1)),
    CHECK (cosine_threshold >= 0.0 AND cosine_threshold <= 1.0),
    CHECK (fp_distance_threshold >= 0)
);

CREATE INDEX IF NOT EXISTS idx_reuse_runs_dept_mode
    ON reuse_runs(department, mode, since_ts, cosine_threshold, fp_distance_threshold, status);

-- 2) comparison_results columns (spec 007/011/013 existing table)
-- -----------------------------------------------------------------
-- Each ALTER below is non-idempotent on its own; the T014 runner
-- skips any ALTER whose target column already exists.
ALTER TABLE comparison_results ADD COLUMN run_id TEXT REFERENCES reuse_runs(run_id);
ALTER TABLE comparison_results ADD COLUMN tier1_cosine_score REAL;
ALTER TABLE comparison_results ADD COLUMN tier1_fp_hamming INTEGER;
ALTER TABLE comparison_results ADD COLUMN tier2_evidence_score REAL;
ALTER TABLE comparison_results ADD COLUMN span_info_json TEXT;
ALTER TABLE comparison_results ADD COLUMN confidence TEXT;
ALTER TABLE comparison_results ADD COLUMN evaluated_at TEXT;

CREATE INDEX IF NOT EXISTS idx_comparison_results_run_confidence
    ON comparison_results(run_id, confidence, tier2_evidence_score DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_comparison_results_unique_pair_per_run
    ON comparison_results(run_id, video_a_id, video_b_id);

-- 3) reuse_checkpoints — worker progress (Reuse Checkpoint entity)
-- -----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS reuse_checkpoints (
    run_id                  TEXT PRIMARY KEY REFERENCES reuse_runs(run_id) ON DELETE CASCADE,
    last_completed_pair_idx INTEGER NOT NULL,
    last_committed_at       TEXT NOT NULL,
    pair_iterator_state     BLOB
);

-- 4) Stamp spec 019's migration row in the authoritative
--    ``_schema_version`` table. ``INSERT OR IGNORE`` makes the stamp
--    idempotent — re-running the migration on a v5 database is a
--    no-op (R-3).
-- -----------------------------------------------------------------
INSERT OR IGNORE INTO _schema_version (spec, version, applied_at)
    VALUES ('spec-019', 'v1', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
