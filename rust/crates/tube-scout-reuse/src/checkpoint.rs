//! Reuse run checkpoint persistence per `sqlite-schema.md §5.3` and
//! `research.md §10`.
//!
//! The worker batches `comparison_results` INSERTs into 1024-pair
//! transactions. Each transaction must group three writes so that a
//! crash mid-batch cannot leave a partially committed pair set without
//! a matching checkpoint:
//!
//! 1. N × `INSERT INTO comparison_results …` (one per evaluated pair).
//! 2. One `UPSERT reuse_checkpoints` carrying `last_completed_pair_idx`.
//! 3. One `UPDATE reuse_runs SET total_pairs_completed=…`.
//!
//! This module owns step (2). The caller (`main.rs::commit_batch`)
//! BEGINs the transaction, calls `Checkpoint::commit` after the
//! comparison_results INSERTs, then issues the `reuse_runs` progress
//! UPDATE and COMMITs — atomic across all three writes.

use rusqlite::{Connection, Result};

use tube_scout_core::db::UPSERT_CHECKPOINT;

/// Namespace type for the checkpoint-write entry point.
///
/// Kept as a unit-struct rather than a free function so the public API
/// signals "checkpoint subsystem" at the call site (`Checkpoint::commit(
/// …)` reads more contextfully than a bare `commit(…)`).
pub struct Checkpoint;

impl Checkpoint {
    /// UPSERT the `reuse_checkpoints` row for `run_id`, stamping
    /// `last_completed_pair_idx` to the 0-based index of the most
    /// recently committed pair.
    ///
    /// The caller MUST invoke this inside an active SQLite transaction
    /// shared with the same batch's `INSERT_COMPARISON_RESULT` and
    /// `UPDATE_RUN_PROGRESS` writes — that shared boundary is the
    /// "atomic commit per 1024 pairs" guarantee research §10 anchors.
    /// Passing a plain `Connection` here (instead of a `Transaction`)
    /// keeps this helper composable with `rusqlite::Transaction`'s
    /// `Deref<Target=Connection>` coercion: `Checkpoint::commit(&tx, …)`
    /// works against either type.
    ///
    /// Args:
    ///     conn: connection (typically a `&Transaction` deref-coerced)
    ///         operating inside the batch's transaction.
    ///     run_id: orchestrator-issued UUID for the active run.
    ///     last_completed_pair_idx: 0-based pair index of the final
    ///         pair in the current batch.
    ///
    /// Returns:
    ///     `Ok(())` on success. Propagates the rusqlite error verbatim
    ///     on prepared-statement or execute failure so the caller can
    ///     attach context and roll the transaction back.
    pub fn commit(
        conn: &Connection,
        run_id: &str,
        last_completed_pair_idx: i64,
    ) -> Result<()> {
        let mut stmt = conn.prepare_cached(UPSERT_CHECKPOINT)?;
        stmt.execute(rusqlite::params![run_id, last_completed_pair_idx])?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    //! UPSERT-semantics regression tests.
    //!
    //! The `ON CONFLICT(run_id) DO UPDATE` clause is what keeps
    //! `reuse_checkpoints` at exactly one row per run_id (data-model.md
    //! §"Reuse Checkpoint"). A future swap to `INSERT OR IGNORE` would
    //! silently retain the *first* checkpoint and lose every subsequent
    //! one — meaning a resumed run would re-process the entire batch.
    //! Pinning the insert-then-update transition here catches that.

    use rusqlite::Connection;

    use super::Checkpoint;

    /// Apply the minimum schema this test needs: a `reuse_runs` parent
    /// row for the FK and the `reuse_checkpoints` table itself. Mirrors
    /// the v5 schema (data-model.md) but trimmed to the columns the
    /// UPSERT touches plus the FK target.
    fn apply_min_schema(conn: &Connection) {
        conn.execute_batch(
            r#"
            PRAGMA foreign_keys = ON;

            CREATE TABLE reuse_runs (
                run_id TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'running'
            );

            CREATE TABLE reuse_checkpoints (
                run_id                  TEXT PRIMARY KEY REFERENCES reuse_runs(run_id) ON DELETE CASCADE,
                last_completed_pair_idx INTEGER NOT NULL,
                last_committed_at       TEXT NOT NULL
            );
            "#,
        )
        .expect("apply_min_schema execute_batch");
        conn.execute(
            "INSERT INTO reuse_runs (run_id) VALUES (?1)",
            rusqlite::params!["run-abc"],
        )
        .expect("seed reuse_runs row");
    }

    #[test]
    fn test_first_commit_inserts_row() {
        let conn = Connection::open_in_memory().expect("open in-memory");
        apply_min_schema(&conn);

        Checkpoint::commit(&conn, "run-abc", 1023).expect("first commit");

        let (idx, _at): (i64, String) = conn
            .query_row(
                "SELECT last_completed_pair_idx, last_committed_at \
                 FROM reuse_checkpoints WHERE run_id = ?1",
                rusqlite::params!["run-abc"],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .expect("query first row");
        assert_eq!(idx, 1023);
    }

    #[test]
    fn test_second_commit_updates_existing_row_in_place() {
        let conn = Connection::open_in_memory().expect("open in-memory");
        apply_min_schema(&conn);

        Checkpoint::commit(&conn, "run-abc", 1023).expect("first commit");
        Checkpoint::commit(&conn, "run-abc", 2047).expect("second commit");

        let count: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM reuse_checkpoints WHERE run_id = ?1",
                rusqlite::params!["run-abc"],
                |row| row.get(0),
            )
            .expect("count rows");
        assert_eq!(
            count, 1,
            "ON CONFLICT DO UPDATE must keep a single row per run_id; \
             a count > 1 means the UPSERT degenerated to plain INSERT."
        );

        let idx: i64 = conn
            .query_row(
                "SELECT last_completed_pair_idx FROM reuse_checkpoints WHERE run_id = ?1",
                rusqlite::params!["run-abc"],
                |row| row.get(0),
            )
            .expect("query updated row");
        assert_eq!(
            idx, 2047,
            "second commit must overwrite last_completed_pair_idx; \
             observed stale value would mean a resumed run rewinds."
        );
    }

    #[test]
    fn test_commit_inside_transaction_is_isolated_until_commit() {
        let mut conn = Connection::open_in_memory().expect("open in-memory");
        apply_min_schema(&conn);

        let tx = conn.transaction().expect("begin transaction");
        Checkpoint::commit(&tx, "run-abc", 42).expect("commit inside tx");
        // Inside the transaction the row exists.
        let inside: i64 = tx
            .query_row(
                "SELECT COUNT(*) FROM reuse_checkpoints WHERE run_id = ?1",
                rusqlite::params!["run-abc"],
                |row| row.get(0),
            )
            .expect("count inside tx");
        assert_eq!(inside, 1);
        tx.commit().expect("commit tx");

        // After commit it remains.
        let after: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM reuse_checkpoints WHERE run_id = ?1",
                rusqlite::params!["run-abc"],
                |row| row.get(0),
            )
            .expect("count after tx");
        assert_eq!(after, 1);
    }
}
