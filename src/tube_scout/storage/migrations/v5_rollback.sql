-- =================================================================
-- spec 019 — SQLite v5 -> v4 rollback (2026-05-18)
-- Reverses migrations/v5.sql. See specs/019-reuse-rust-worker/
-- contracts/sqlite-schema.md §7 for the authoritative rollback
-- contract this file reproduces.
--
-- T014-runner contract:
--   1. Verify SQLite >= 3.35 (DROP COLUMN support) before executing
--      this file. Older SQLite: abort with a clear message OR fall
--      back to partial rollback (DROP TABLE + DELETE schema_version
--      row, leave the now-unused columns as nullable dead weight on
--      comparison_results — per sqlite-schema.md §7 point 2).
--   2. Wrap the whole rollback in a single transaction; commit only
--      on full success.
--   3. PRAGMA user_version reset (back to 4) is the runner's
--      responsibility, not this file's — this file only touches the
--      ``_schema_version`` table (spec 011 authoritative form).
-- =================================================================

PRAGMA foreign_keys = OFF;

-- 1) Drop indexes that reference the columns we're about to drop.
--    DROP TABLE auto-drops indexes attached to the dropped table, so
--    idx_reuse_runs_dept_mode does not need an explicit DROP. The two
--    indexes below live on comparison_results (which survives the
--    rollback) so they MUST be dropped explicitly before the columns
--    they index.
-- -----------------------------------------------------------------
DROP INDEX IF EXISTS idx_comparison_results_run_confidence;
DROP INDEX IF EXISTS idx_comparison_results_unique_pair_per_run;

-- 2) Drop the new tables.
--    Order: child (reuse_checkpoints, FK -> reuse_runs) before parent
--    (reuse_runs). foreign_keys is OFF above, so ordering is belt-
--    and-suspenders for clarity.
-- -----------------------------------------------------------------
DROP TABLE IF EXISTS reuse_checkpoints;
DROP TABLE IF EXISTS reuse_runs;

-- 3) Drop the 7 columns added to comparison_results by v5.sql.
--    Requires SQLite >= 3.35 (DROP COLUMN support). Older SQLite will
--    error here — the runner must gate on sqlite_version() first.
-- -----------------------------------------------------------------
ALTER TABLE comparison_results DROP COLUMN run_id;
ALTER TABLE comparison_results DROP COLUMN tier1_cosine_score;
ALTER TABLE comparison_results DROP COLUMN tier1_fp_hamming;
ALTER TABLE comparison_results DROP COLUMN tier2_evidence_score;
ALTER TABLE comparison_results DROP COLUMN span_info_json;
ALTER TABLE comparison_results DROP COLUMN confidence;
ALTER TABLE comparison_results DROP COLUMN evaluated_at;

-- 4) Remove spec 019's stamp from ``_schema_version`` (spec 011 form).
--    The table itself survives — other specs' rows remain.
-- -----------------------------------------------------------------
DELETE FROM _schema_version WHERE spec = 'spec-019' AND version = 'v1';
