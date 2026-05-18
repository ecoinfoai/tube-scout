//! Writable SQLite connection helpers for the spec 019 Rust worker.
//!
//! T026 ships the RED unit tests against the surface the T027 GREEN step
//! will introduce here:
//!
//! * [`open_writable`] — open a `rusqlite::Connection` with
//!   `PRAGMA busy_timeout=5000` and `PRAGMA foreign_keys=ON` so the
//!   worker cooperates with the orchestrator's WAL writers.
//! * [`INSERT_COMPARISON_RESULT`] — prepared SQL that binds the 7 new
//!   spec 019 columns of `comparison_results` (data-model.md
//!   §"Comparison Result").
//! * [`UPSERT_CHECKPOINT`] — `INSERT … ON CONFLICT(run_id) DO UPDATE`
//!   for `reuse_checkpoints` (data-model.md §"Reuse Checkpoint").
//! * [`UPDATE_RUN_PROGRESS`] / [`UPDATE_RUN_TERMINAL`] — progress and
//!   terminal-state writes on `reuse_runs`.
//! * [`SELECT_RESUME_FROM`] — read `last_completed_pair_idx` for resume.
//!
//! The test module below is intentionally written against undefined
//! names; cargo emits unresolved-import / unresolved-name errors which
//! satisfies the TDD RED signal for T026.

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use tempfile::TempDir;

    use crate::db::{
        open_writable, INSERT_COMPARISON_RESULT, SELECT_RESUME_FROM,
        UPSERT_CHECKPOINT,
    };

    /// Bootstrap an empty SQLite file under `tmp` and return its path.
    ///
    /// The file is *not* migrated — these tests only assert on PRAGMA
    /// settings and prepared-statement SQL strings, not on schema.
    fn tmp_db_path(tmp: &TempDir) -> PathBuf {
        tmp.path().join("test_reuse.db")
    }

    #[test]
    fn test_open_writable_sets_busy_timeout_to_5000_ms() {
        let tmp = TempDir::new().expect("tempdir");
        let db_path = tmp_db_path(&tmp);

        let conn = open_writable(&db_path).expect("open_writable should succeed");
        let timeout: i64 = conn
            .query_row("PRAGMA busy_timeout", [], |row| row.get(0))
            .expect("PRAGMA busy_timeout returns a row");

        assert_eq!(
            timeout, 5000,
            "open_writable must set busy_timeout to 5000 ms (sqlite-schema.md §4.1)"
        );
    }

    #[test]
    fn test_open_writable_enables_foreign_keys() {
        let tmp = TempDir::new().expect("tempdir");
        let db_path = tmp_db_path(&tmp);

        let conn = open_writable(&db_path).expect("open_writable should succeed");
        let fk: i64 = conn
            .query_row("PRAGMA foreign_keys", [], |row| row.get(0))
            .expect("PRAGMA foreign_keys returns a row");

        assert_eq!(
            fk, 1,
            "open_writable must enable foreign_keys (data-model.md §v5)"
        );
    }

    #[test]
    fn test_open_writable_returns_err_on_missing_path() {
        let bogus = PathBuf::from("/nonexistent_dir_T026/does/not/exist/reuse.db");
        let result = open_writable(&bogus);
        assert!(
            result.is_err(),
            "open_writable on a missing parent directory must return Err"
        );
    }

    #[test]
    fn test_insert_comparison_result_sql_binds_seven_v5_columns() {
        // data-model.md §"Comparison Result" — the 7 new spec 019 columns.
        let required = [
            "run_id",
            "tier1_cosine_score",
            "tier1_fp_hamming",
            "tier2_evidence_score",
            "span_info_json",
            "confidence",
            "evaluated_at",
        ];
        for column in required {
            assert!(
                INSERT_COMPARISON_RESULT.contains(column),
                "INSERT_COMPARISON_RESULT must bind v5 column `{column}` \
                 (data-model.md §Comparison Result); SQL was: {INSERT_COMPARISON_RESULT}"
            );
        }
    }

    #[test]
    fn test_upsert_checkpoint_sql_has_on_conflict_do_update() {
        // reuse_checkpoints upsert must keep a single row per run_id.
        let upper = UPSERT_CHECKPOINT.to_ascii_uppercase();
        assert!(
            upper.contains("ON CONFLICT"),
            "UPSERT_CHECKPOINT must use ON CONFLICT (data-model.md §Reuse Checkpoint)"
        );
        assert!(
            upper.contains("DO UPDATE"),
            "UPSERT_CHECKPOINT must use DO UPDATE so a checkpoint is overwritten in place"
        );
        assert!(
            UPSERT_CHECKPOINT.contains("reuse_checkpoints"),
            "UPSERT_CHECKPOINT must target the reuse_checkpoints table"
        );
    }

    #[test]
    fn test_select_resume_from_reads_last_completed_pair_idx() {
        // The resume read must project last_completed_pair_idx scoped by run_id.
        assert!(
            SELECT_RESUME_FROM.contains("last_completed_pair_idx"),
            "SELECT_RESUME_FROM must project last_completed_pair_idx"
        );
        assert!(
            SELECT_RESUME_FROM.contains("reuse_checkpoints"),
            "SELECT_RESUME_FROM must read from reuse_checkpoints"
        );
        assert!(
            SELECT_RESUME_FROM.contains("run_id"),
            "SELECT_RESUME_FROM must filter by run_id"
        );
    }
}
