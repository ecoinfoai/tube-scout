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
//! * [`DELETE_CHECKPOINT`] — drop the resume row on successful run
//!   termination (sqlite-schema.md §5.4).
//!
//! The test module below is intentionally written against undefined
//! names; cargo emits unresolved-import / unresolved-name errors which
//! satisfies the TDD RED signal for T026.

use std::path::Path;

use anyhow::{Context, Result};
use rusqlite::{Connection, Transaction};

/// Open a writable SQLite connection at `db_path` with the spec 019
/// cooperative PRAGMAs applied.
///
/// `PRAGMA busy_timeout = 5000` gives the worker a 5-second window to
/// wait on a WAL writer lock held by the Python orchestrator before it
/// surfaces a `SQLITE_BUSY` error (sqlite-schema.md §4.1). `PRAGMA
/// foreign_keys = ON` enforces the v5 referential integrity for
/// `reuse_runs` / `reuse_checkpoints` / `comparison_results`
/// (data-model.md §v5).
///
/// Args:
///     db_path: Filesystem path to the SQLite database file.
///
/// Returns:
///     A `rusqlite::Connection` with PRAGMAs applied.
///
/// Errors:
///     Returns an error if the connection cannot be opened (e.g. the
///     parent directory does not exist) or if the PRAGMA batch fails.
pub fn open_writable(db_path: &Path) -> Result<Connection> {
    let conn = Connection::open(db_path)?;
    conn.execute_batch("PRAGMA busy_timeout = 5000; PRAGMA foreign_keys = ON;")?;
    Ok(conn)
}

/// Upsert a row in `comparison_results` keyed by `(run_id, video_a_id,
/// video_b_id)`, binding the 7 new spec 019 columns (data-model.md
/// §"Comparison Result").
// Spec 022 F12 — schema unification compatibility layer.
//
// spec 020's `_schema_version` consolidation preserved both spec 011's
// legacy analysis columns (`source_video_id`/`target_video_id` NOT NULL,
// `i1_hash_match` NOT NULL, `created_at` NOT NULL, `matching_mode` NOT
// NULL DEFAULT 'M-default') *and* spec 019's worker columns
// (`video_a_id`/`video_b_id` + tier1/tier2/confidence). The Rust worker
// originally bound only the spec 019 columns, so the NOT NULL
// constraints on the spec 011 columns fired at commit time with
// "comparison_results.source_video_id NOT NULL constraint failed".
//
// This INSERT mirrors `?2`/`?3` into both column families so a single
// transaction satisfies both spec 011 readers (`reporting/professor_nc2.py`)
// and spec 019 readers (`services/reuse_report.py`, the HTML templates).
// `?9` (the worker's `evaluated_at` ISO timestamp) is mirrored to
// `created_at` so spec 011 readers see a non-NULL row-creation time.
// `i1_hash_match` and `matching_mode` carry literal NOT NULL defaults
// that match the spec 011 contract — the spec 019 worker does not
// produce hash-match or matching-mode signals, and downstream spec 023
// enrichment is the long-term home for those columns.
//
// Cross-Spec Boundary: this is a B-3 boundary modification (the Rust
// worker SQL changes), documented in `reports/spec022-closure-board.md`
// §1. The worker binary still runs the spec 019 algorithm verbatim;
// only the persistence layer's compatibility surface is widened.
pub const INSERT_COMPARISON_RESULT: &str = r#"
INSERT INTO comparison_results (
    run_id, video_a_id, video_b_id,
    source_video_id, target_video_id,
    tier1_cosine_score, tier1_fp_hamming,
    tier2_evidence_score, span_info_json, confidence,
    evaluated_at, created_at,
    i1_hash_match, matching_mode
) VALUES (?1, ?2, ?3, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?9, 0, 'M-default')
ON CONFLICT(run_id, video_a_id, video_b_id) DO UPDATE SET
    tier1_cosine_score = excluded.tier1_cosine_score,
    tier1_fp_hamming = excluded.tier1_fp_hamming,
    tier2_evidence_score = excluded.tier2_evidence_score,
    span_info_json = excluded.span_info_json,
    confidence = excluded.confidence,
    evaluated_at = excluded.evaluated_at
RETURNING id
"#;

/// Upsert a row in `reuse_checkpoints` so that exactly one row per
/// `run_id` records the most recently committed pair index
/// (data-model.md §"Reuse Checkpoint").
pub const UPSERT_CHECKPOINT: &str = r#"
INSERT INTO reuse_checkpoints (run_id, last_completed_pair_idx, last_committed_at)
VALUES (?1, ?2, datetime('now'))
ON CONFLICT(run_id) DO UPDATE SET
    last_completed_pair_idx = excluded.last_completed_pair_idx,
    last_committed_at = excluded.last_committed_at
"#;

/// Update the running pair-completion counter on `reuse_runs` without
/// touching the terminal state columns.
pub const UPDATE_RUN_PROGRESS: &str = r#"
UPDATE reuse_runs SET total_pairs_completed = ?1 WHERE run_id = ?2
"#;

/// Write the terminal state of a run (`status`, `reason`, `resumable`,
/// `ended_at`, `worker_exit_code`) on `reuse_runs`.
pub const UPDATE_RUN_TERMINAL: &str = r#"
UPDATE reuse_runs SET
    status = ?1,
    reason = ?2,
    resumable = ?3,
    ended_at = datetime('now'),
    worker_exit_code = ?4
WHERE run_id = ?5
"#;

/// Read the last committed pair index for a run so a resumed worker
/// can skip already-processed pairs.
pub const SELECT_RESUME_FROM: &str = r#"
SELECT last_completed_pair_idx
FROM reuse_checkpoints
WHERE run_id = ?1
"#;

/// Drop the resume row for a `run_id` once the worker has reached its
/// terminal success state (sqlite-schema.md §5.4 — "checkpoint 삭제
/// (정상 종료 시 보존 불필요)"). Issued inside the same transaction as
/// the terminal `UPDATE_RUN_TERMINAL` so a crash between the two cannot
/// leave a successful run with a stale checkpoint row that would lure
/// a later resume attempt into reprocessing already-committed pairs.
pub const DELETE_CHECKPOINT: &str = r#"
DELETE FROM reuse_checkpoints WHERE run_id = ?1
"#;

/// Prepared INSERT for one `match_spans` row.
///
/// Spec 023 §R-7 / rust_worker.md §2.1 — the Rust worker activates this
/// table for the first time in the spec 023 wave. The `baseline_
/// subtracted` and `whitelisted` columns are bound as literal `0` here
/// because spec 023's surgical algorithm fix wave does not yet apply
/// Layer B (baseline subtraction) or Layer D (whitelist demotion) —
/// those land in the spec 024 wave (data-model.md §8 "spec 024 인계
/// 항목"). `matched_text_sample` is also NULL in spec 023 because the
/// Rust worker does not have the source caption JSON in scope for
/// re-lookup; spec 024 / Python post-processing will UPDATE it.
///
/// The seven positional placeholders bind:
///   ?1 comparison_id  (FK to comparison_results.id)
///   ?2 span_index     (0-based)
///   ?3 start_a_seconds
///   ?4 end_a_seconds
///   ?5 start_b_seconds
///   ?6 end_b_seconds
///   ?7 length_seconds (caller computes = end_a - start_a)
///   ?8 matched_text_sample (NULL in spec 023 wave)
pub const INSERT_MATCH_SPAN_SQL: &str = r#"
INSERT INTO match_spans
    (comparison_id, span_index, start_a_seconds, end_a_seconds,
     start_b_seconds, end_b_seconds, length_seconds, matched_text_sample,
     baseline_subtracted, whitelisted)
VALUES
    (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, 0, 0)
"#;

/// One row of the `match_spans` boundary input.
///
/// Carries only the columns the Rust worker writes in the spec 023
/// wave; spec 011's `matched_text_sample` is NULL-filled and the
/// `baseline_subtracted` / `whitelisted` flags are 0-filled by the
/// prepared SQL (see [`INSERT_MATCH_SPAN_SQL`]). Defining the boundary
/// struct here (rather than reusing `tube_scout_reuse::tier2::SpanInfo`)
/// keeps `tube-scout-core` independent of the higher-level analysis
/// crate — the caller in `tube-scout-reuse` constructs `MatchSpanRow`
/// values from its richer `SpanInfo` instances at the call site.
#[derive(Debug, Clone, PartialEq)]
pub struct MatchSpanRow {
    /// Start timestamp on the A-side video (seconds).
    pub start_a_seconds: f64,
    /// End timestamp on the A-side video (seconds, exclusive).
    pub end_a_seconds: f64,
    /// Start timestamp on the B-side video (seconds).
    pub start_b_seconds: f64,
    /// End timestamp on the B-side video (seconds, exclusive).
    pub end_b_seconds: f64,
}

/// Insert every row in `spans` into `match_spans` under the given
/// `comparison_id`, inside the caller-provided transaction.
///
/// Rows are assigned a 0-based dense `span_index` derived from their
/// position in the slice. `length_seconds` is computed as
/// `end_a_seconds - start_a_seconds` per data-model.md §2 validation
/// rule ("length_seconds ≈ end_a_seconds - start_a_seconds, tolerance
/// 0.01s"). `matched_text_sample` is bound as SQL NULL — the spec 023
/// wave defers caption sample re-lookup to Python post-processing
/// (rust_worker.md §2.2 "Note on matched_text_sample"). `baseline_
/// subtracted` and `whitelisted` are bound as literal `0` by the
/// prepared SQL because Layers B + D are spec 024 surface
/// (data-model.md §8).
///
/// Args:
///     tx: open SQLite transaction that ALSO carries the parent
///         `comparison_results` INSERT — the atomicity contract from
///         rust_worker.md §2.3 requires a single transaction.
///     comparison_id: FK into `comparison_results.id` (the AUTOINCREMENT
///         PK on the v6/v7 comparison_results table).
///     spans: span rows to persist; empty slice is a valid no-op.
///
/// Errors:
///     Returns `Err` if the prepared statement cannot be created or any
///     row fails to execute (FK violation, disk full, etc.). The error
///     is wrapped with `anyhow::Context` carrying the span index that
///     failed so the orchestrator's stderr message can pinpoint the
///     bad row.
pub fn insert_match_spans(
    tx: &Transaction,
    comparison_id: i64,
    spans: &[MatchSpanRow],
) -> Result<()> {
    let mut stmt = tx
        .prepare_cached(INSERT_MATCH_SPAN_SQL)
        .context("prepare INSERT_MATCH_SPAN_SQL")?;
    for (idx, span) in spans.iter().enumerate() {
        let length = span.end_a_seconds - span.start_a_seconds;
        stmt.execute(rusqlite::params![
            comparison_id,
            idx as i64,
            span.start_a_seconds,
            span.end_a_seconds,
            span.start_b_seconds,
            span.end_b_seconds,
            length,
            None::<String>,
        ])
        .with_context(|| {
            format!("INSERT match_spans row (comparison_id={comparison_id}, span_index={idx})")
        })?;
    }
    Ok(())
}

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
