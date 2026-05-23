-- =================================================================
-- spec 023 — match_spans activation + reuse_runs threshold metadata
-- See specs/023-reuse-algorithm-trust/contracts/db_schema_v7.md for
-- the full boundary contract (R-4 + R-7).
--
-- Strategy: pure additive DDL — no rename-copy-drop, no destructive
-- DROP. CREATE TABLE IF NOT EXISTS + CREATE INDEX IF NOT EXISTS keep
-- the script harmless against partially-applied state, while the
-- ALTER TABLE ADD COLUMN is gated by the Python runner's idempotent
-- ``_schema_version`` check (ALTER does not support IF NOT EXISTS in
-- SQLite, so it is the runner — not this file — that prevents a
-- second invocation from failing on a duplicate column).
--
-- Python runner contract: the runner executes this file inside an
-- explicit BEGIN/COMMIT and stamps _schema_version with
-- ('spec-023', 'v1') after a successful COMMIT.
-- =================================================================

-- 1) match_spans 활성 (spec 011 권위 schema byte-identical, data-model.md:406-421).
--
-- IMPORTANT: spec 023 closure post-fix — v2 (`content_db.py::migrate_to_v2`)
-- already creates `match_spans` with `FOREIGN KEY (comparison_id) REFERENCES
-- comparison_results(id)`. SQLite 3.25+'s default `ALTER TABLE ... RENAME
-- TO` rewrites that FK string to `_v5_comparison_results(id)` when v6's
-- rename-copy-drop runs, leaving `match_spans` with a dangling FK once
-- `_v5_comparison_results` is dropped. The Rust worker's
-- `INSERT_MATCH_SPAN_SQL` then fails at prepare time with
-- `no such table: main._v5_comparison_results`.
--
-- Repair strategy: drop `match_spans` first so this script recreates the
-- table with the correct FK regardless of whether the DB went through a
-- pre-fix v6 chain. Safe because match_spans rows are not yet written by
-- any production code path until spec 023 lands the Rust INSERT (T036).
DROP TABLE IF EXISTS match_spans;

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

CREATE INDEX IF NOT EXISTS idx_span_cmp ON match_spans(comparison_id);

-- 2) reuse_runs 의 threshold + percentile metadata 컬럼 추가 (NULL default).
--    Content schema = ThresholdDistribution Pydantic v2 (data-model.md §3).
ALTER TABLE reuse_runs ADD COLUMN threshold_distribution_json TEXT;

-- 3) Ensure the authoritative ``_schema_version`` table exists so the
--    Python runner's stamp INSERT cannot trip on a fresh DB that never
--    ran an earlier migration. Spec 020 F-5 mandates the single-column
--    PK ``spec`` form.
CREATE TABLE IF NOT EXISTS _schema_version (
    spec       TEXT PRIMARY KEY,
    version    TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
