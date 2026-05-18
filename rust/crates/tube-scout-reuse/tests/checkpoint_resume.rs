//! T060 RED — checkpoint commit cadence + `--resume-from` integration tests.
//!
//! Pins three contracts of the spec 019 Rust worker that go GREEN with
//! T066 (`checkpoint::commit`) and T068 (`--resume-from` wiring):
//!
//! 1. **research.md §10 — 1024-pair commit boundary.** The worker
//!    transacts `comparison_results` INSERTs in fixed-size batches of
//!    `--checkpoint-every` pairs (default 1024). For `N = 64` synthetic
//!    videos the full-mode `nC2` pool is `64 * 63 / 2 = 2016` pairs, so
//!    a default-cadence run commits in **two** batches of size 1024 and
//!    992 respectively. The first test pins that cadence by counting
//!    distinct `evaluated_at` timestamps (one per transaction).
//!
//! 2. **worker-protocol.md §7 — resume flow.** Given a pre-existing
//!    checkpoint at `last_completed_pair_idx = N - 1`, the worker must
//!    `pair_iter.skip(N)` before emitting any new pair, so a subsequent
//!    `--resume-from N-1` invocation INSERTs exactly the remaining
//!    `total - N` pairs without re-evaluating the already-committed
//!    prefix. The second test fakes a 1024-pair "prior run" by
//!    pre-populating `comparison_results` with a sentinel `evaluated_at`
//!    of `'2020-01-01T00:00:00Z'` and asserts that those sentinel rows
//!    survive untouched (= worker skipped them) while exactly 992 new
//!    rows land for pair indices `1024..2015`.
//!
//! 3. **worker-protocol.md §7 — NON-NEGOTIABLE pair-iter determinism.**
//!    Two clean full-mode runs over the same `(department, mode,
//!    since_ts, video pool)` must visit pairs in the same lex order so
//!    a resumed worker cannot lose or duplicate pairs. The third test
//!    runs the worker twice to completion (clearing `comparison_results`
//!    between runs to keep the table writable) and asserts the
//!    `rowid`-ordered `(video_a_id, video_b_id)` sequences are
//!    byte-identical.
//!
//! ## RED state today (T060)
//!
//! * Test 1 ("checkpoint cadence") may already be **GREEN** because
//!   `commit_batch` in `main.rs` has wrapped the 1024-pair transaction
//!   since T042. The assertion is kept as a regression guard.
//! * Test 2 ("resume skips first idx+1 pairs") is RED today because
//!   `Args::resume_from` is wired through clap (T031) but `run_analyze`
//!   does NOT call `pair_iter.skip(idx + 1)` yet — it ignores the value.
//!   T068 must add the skip to flip this test to GREEN.
//! * Test 3 ("determinism across runs") may already be GREEN because
//!   `PairIterator::new_full` is deterministic by design (T038), but is
//!   pinned here as a regression guard: any future swap to a hash-based
//!   walk (e.g. iterating a `HashMap`) would silently violate
//!   worker-protocol.md §7 without this test.
//!
//! Option **A** (subprocess invocation) is intentionally chosen over a
//! library refactor of `run_analyze`: keeping the integration boundary
//! at the binary surface mirrors the actual Python orchestrator call
//! path (`subprocess.Popen` per worker-protocol.md §1) and avoids
//! refactoring `main.rs` private items inside a RED test.

use std::fs::File;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Arc;

use arrow::array::{Float64Builder, ListBuilder, RecordBatch, StringArray};
use arrow::datatypes::{DataType, Field, Schema};
use parquet::arrow::ArrowWriter;
use rusqlite::Connection;
use tempfile::TempDir;

/// Synthetic department size pinned by the task description (T060):
/// 64 videos → `C(64, 2) = 2016` pairs, which crosses the 1024-pair
/// commit boundary exactly twice (1024 + 992). Larger N would slow the
/// test linearly without revealing extra failure modes; smaller N would
/// not exercise the multi-batch boundary at all.
const N_VIDEOS: usize = 64;

/// `C(N_VIDEOS, 2)` — total nC2 pairs the full-mode pair iterator emits.
const TOTAL_PAIRS: usize = N_VIDEOS * (N_VIDEOS - 1) / 2;

/// Default commit cadence from `research.md §10`. Mirrored locally so
/// the test stays self-contained when the worker default eventually
/// becomes configurable through a config file.
const CHECKPOINT_EVERY: usize = 1024;

/// Sentinel `evaluated_at` written into the simulated prior-run rows in
/// test 2. Chosen far in the past so a `>` filter cleanly partitions
/// surviving rows from newly inserted ones.
const SENTINEL_EVALUATED_AT: &str = "2020-01-01T00:00:00Z";

/// Build the deterministic synthetic video id list `v00..v63`.
fn synthetic_video_ids() -> Vec<String> {
    (0..N_VIDEOS).map(|i| format!("v{:02}", i)).collect()
}

/// Write a minimal `embeddings.parquet` file matching the spec 011
/// schema `(video_id: Utf8, embedding: List<Float64>)`.
///
/// The matrix is filled with row-orthogonal unit vectors in 8-dim space
/// (`row[i % 8] = 1.0`). With `cosine_threshold = 0.55` no pair passes
/// tier 1 via the cosine signal alone, which keeps the test fast (no
/// tier 2 work) while still exercising every pair through the
/// `commit_batch` flush — tier-1-failing pairs are persisted to
/// `comparison_results` with `confidence = NULL` per FR-015 /
/// data-model.md §"Comparison Result".
fn write_embeddings_parquet(path: &Path, video_ids: &[String]) {
    let schema = Arc::new(Schema::new(vec![
        Field::new("video_id", DataType::Utf8, false),
        Field::new(
            "embedding",
            DataType::List(Arc::new(Field::new("item", DataType::Float64, true))),
            false,
        ),
    ]));

    let video_id_array = Arc::new(StringArray::from(
        video_ids.iter().map(|s| s.as_str()).collect::<Vec<_>>(),
    ));

    let value_builder = Float64Builder::new();
    let mut list_builder = ListBuilder::new(value_builder);
    for (i, _vid) in video_ids.iter().enumerate() {
        let unit_axis = i % 8;
        for j in 0..8 {
            list_builder
                .values()
                .append_value(if j == unit_axis { 1.0 } else { 0.0 });
        }
        list_builder.append(true);
    }
    let embedding_array = Arc::new(list_builder.finish());

    let batch =
        RecordBatch::try_new(schema.clone(), vec![video_id_array, embedding_array])
            .expect("RecordBatch::try_new must accept (video_id, embedding) columns");

    let file = File::create(path).expect("create embeddings parquet file");
    let mut writer =
        ArrowWriter::try_new(file, schema, None).expect("construct ArrowWriter");
    writer
        .write(&batch)
        .expect("write embeddings RecordBatch");
    writer.close().expect("close ArrowWriter");
}

/// Apply the minimum v5 schema the worker requires.
///
/// Mirrors `src/tube_scout/storage/migrations/v5.sql` but creates
/// `comparison_results` from scratch with only the columns the worker
/// references through `INSERT_COMPARISON_RESULT` (db.rs). Skipping the
/// spec 007/011/013 legacy columns keeps the fixture small while
/// remaining bytewise compatible with the worker's INSERT — every
/// column the worker binds is present and every other column is NOT
/// NULL-free (so SQLite never complains about defaults).
fn apply_test_schema(conn: &Connection) {
    conn.execute_batch(
        r#"
        PRAGMA foreign_keys = ON;

        CREATE TABLE reuse_runs (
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
            worker_exit_code        INTEGER
        );

        CREATE TABLE comparison_results (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id                  TEXT REFERENCES reuse_runs(run_id),
            video_a_id              TEXT NOT NULL,
            video_b_id              TEXT NOT NULL,
            tier1_cosine_score      REAL,
            tier1_fp_hamming        INTEGER,
            tier2_evidence_score    REAL,
            span_info_json          TEXT,
            confidence              TEXT,
            evaluated_at            TEXT
        );
        CREATE UNIQUE INDEX idx_comparison_results_unique_pair_per_run
            ON comparison_results(run_id, video_a_id, video_b_id);

        CREATE TABLE reuse_checkpoints (
            run_id                  TEXT PRIMARY KEY REFERENCES reuse_runs(run_id) ON DELETE CASCADE,
            last_completed_pair_idx INTEGER NOT NULL,
            last_committed_at       TEXT NOT NULL,
            pair_iterator_state     BLOB
        );

        CREATE TABLE audio_fingerprint (
            video_id                TEXT PRIMARY KEY,
            chromaprint_hash        BLOB
        );
        "#,
    )
    .expect("apply_test_schema execute_batch");
}

/// Insert a `running` `reuse_runs` row that the worker will UPDATE on
/// each commit cadence + terminate at end of run.
fn register_run(conn: &Connection, run_id: &str, total_pairs: i64) {
    conn.execute(
        "INSERT INTO reuse_runs (
            run_id, department, mode, since_ts, cosine_threshold,
            fp_distance_threshold, started_at, status, total_pairs_planned
        ) VALUES (?1, ?2, ?3, NULL, ?4, ?5, datetime('now'), 'running', ?6)",
        rusqlite::params![
            run_id,
            "test-dept",
            "full",
            0.55_f64,
            50_i64,
            total_pairs,
        ],
    )
    .expect("register_run INSERT");
}

/// Full setup: tempdir + DB at `reuse.db` + embeddings.parquet at
/// `embeddings.parquet`, run row pre-registered.
struct Fixture {
    _tmp: TempDir,
    db_path: PathBuf,
    embeddings_path: PathBuf,
    run_id: String,
    video_ids: Vec<String>,
}

fn build_fixture() -> Fixture {
    let tmp = TempDir::new().expect("tempdir");
    let db_path = tmp.path().join("reuse.db");
    let embeddings_path = tmp.path().join("embeddings.parquet");
    let video_ids = synthetic_video_ids();

    {
        let conn = Connection::open(&db_path).expect("open SQLite test DB");
        apply_test_schema(&conn);
    }
    write_embeddings_parquet(&embeddings_path, &video_ids);

    let run_id = format!("test-run-{}", uuid_like());
    {
        let conn = Connection::open(&db_path).expect("reopen SQLite test DB");
        register_run(&conn, &run_id, TOTAL_PAIRS as i64);
    }

    Fixture {
        _tmp: tmp,
        db_path,
        embeddings_path,
        run_id,
        video_ids,
    }
}

/// Best-effort unique suffix without pulling in `uuid` as a dev-dep.
/// The Rust binary already depends on `uuid` but exposing it here would
/// require a redundant manifest entry; nanosecond clock + thread id is
/// sufficient for a temp-dir-scoped unique run_id.
fn uuid_like() -> String {
    use std::time::{SystemTime, UNIX_EPOCH};
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    format!("{:x}", nanos)
}

/// Invoke `tube-scout-worker` with the boilerplate full-mode arguments.
///
/// Any extra args (e.g. `--resume-from 1023`) are appended verbatim.
/// Returns the captured `std::process::Output` so the caller can assert
/// against the exit code and stderr.
fn run_worker(
    fixture: &Fixture,
    extra_args: &[&str],
) -> std::process::Output {
    let bin = env!("CARGO_BIN_EXE_tube-scout-worker");
    let mut cmd = Command::new(bin);
    cmd.args([
        "--db",
        fixture.db_path.to_str().expect("db utf8"),
        "--run-id",
        &fixture.run_id,
        "--department",
        "test-dept",
        "--mode",
        "full",
        "--cosine-threshold",
        "0.55",
        "--fp-distance-threshold",
        "50",
        "--embeddings",
        fixture.embeddings_path.to_str().expect("emb utf8"),
        "--progress-format",
        "silent",
    ]);
    for arg in extra_args {
        cmd.arg(arg);
    }
    cmd.output().expect("spawn tube-scout-worker")
}

/// Count rows in `comparison_results` regardless of run scope. Useful
/// for after-run assertions on persisted pair count.
fn count_comparison_results(db_path: &Path) -> i64 {
    let conn = Connection::open(db_path).expect("reopen for count");
    conn.query_row(
        "SELECT COUNT(*) FROM comparison_results",
        [],
        |row| row.get::<_, i64>(0),
    )
    .expect("count query")
}

/// Distinct `evaluated_at` values written by the worker for a given
/// run_id. Each `commit_batch` stamps a single `chrono::Utc::now()` on
/// all rows in the batch (`main.rs` line ~536), so the count equals
/// the number of committed transactions.
fn distinct_evaluated_at_count(db_path: &Path, run_id: &str) -> i64 {
    let conn = Connection::open(db_path).expect("reopen for distinct");
    conn.query_row(
        "SELECT COUNT(DISTINCT evaluated_at) FROM comparison_results \
         WHERE run_id = ?1 AND evaluated_at != ?2",
        rusqlite::params![run_id, SENTINEL_EVALUATED_AT],
        |row| row.get::<_, i64>(0),
    )
    .expect("distinct evaluated_at query")
}

/// Read every `(video_a_id, video_b_id)` row for a run_id in `rowid`
/// order. `rowid` is the SQLite insertion-order proxy; with autoincrement
/// `id` it is monotonically increasing in the order the worker emitted
/// INSERTs, which is the same order the pair iterator yielded pairs.
fn pairs_in_insertion_order(db_path: &Path, run_id: &str) -> Vec<(String, String)> {
    let conn = Connection::open(db_path).expect("reopen for pairs");
    let mut stmt = conn
        .prepare(
            "SELECT video_a_id, video_b_id FROM comparison_results \
             WHERE run_id = ?1 ORDER BY id ASC",
        )
        .expect("prepare pairs SELECT");
    let rows = stmt
        .query_map(rusqlite::params![run_id], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
        })
        .expect("execute pairs SELECT");
    rows.map(|r| r.expect("read pair row")).collect()
}

/// Synthesise the worker's full-mode pair sequence so the test can
/// pre-populate exactly the first 1024 pairs into `comparison_results`
/// (test 2). Mirrors `PairIterator::new_full`'s lex walk: ids sorted,
/// then `(i, j)` with `i < j` in row-major lex order. The function
/// works on the test's `synthetic_video_ids()` (which are already lex
/// sorted by construction).
fn expected_pair_sequence(video_ids: &[String]) -> Vec<(String, String)> {
    let mut sorted = video_ids.to_vec();
    sorted.sort();
    let mut out = Vec::with_capacity(sorted.len() * (sorted.len() - 1) / 2);
    for i in 0..sorted.len() {
        for j in (i + 1)..sorted.len() {
            out.push((sorted[i].clone(), sorted[j].clone()));
        }
    }
    out
}

/// Test 1 — research.md §10 cadence regression.
///
/// Run the worker to natural completion and assert every committed
/// transaction landed inside its own 1024-pair batch boundary. With
/// `N_VIDEOS = 64` and the default `--checkpoint-every = 1024` cadence
/// the worker MUST emit exactly two transactions (1024 + 992 pairs);
/// the assertion is on distinct `evaluated_at` timestamps because the
/// `reuse_checkpoints` row is deleted on success (sqlite-schema.md
/// §5.4 — "checkpoint 삭제 (정상 종료 시 보존 불필요)").
///
/// This test may already be GREEN today via T042 — keeping it as a
/// regression guard so any future swap to per-pair commits (which
/// would tank SC-002 throughput) or larger-than-1024 batches (which
/// would tank SC-004 commit-loss bound) trips here.
#[test]
fn test_checkpoint_row_written_every_1024_pairs() {
    let fixture = build_fixture();
    let output = run_worker(&fixture, &[]);
    assert!(
        output.status.success(),
        "worker must exit 0 on a clean full-mode run; got status {:?}, \
         stderr: {}",
        output.status,
        String::from_utf8_lossy(&output.stderr),
    );

    let row_count = count_comparison_results(&fixture.db_path);
    assert_eq!(
        row_count, TOTAL_PAIRS as i64,
        "research.md §10 regression: every nC2 pair must be persisted \
         (FR-015). Expected {} comparison_results rows, got {}.",
        TOTAL_PAIRS, row_count,
    );

    let conn = Connection::open(&fixture.db_path).expect("reopen for run row");
    let (status, total_completed): (String, i64) = conn
        .query_row(
            "SELECT status, total_pairs_completed FROM reuse_runs WHERE run_id = ?1",
            rusqlite::params![&fixture.run_id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .expect("query reuse_runs terminal row");
    assert_eq!(
        status, "success",
        "reuse_runs.status must be 'success' on a clean run (worker-\
         protocol.md §5); got {:?}",
        status,
    );
    assert_eq!(
        total_completed, TOTAL_PAIRS as i64,
        "reuse_runs.total_pairs_completed must equal TOTAL_PAIRS ({}); got {}",
        TOTAL_PAIRS, total_completed,
    );

    let distinct_batches = distinct_evaluated_at_count(&fixture.db_path, &fixture.run_id);
    let expected_batches = TOTAL_PAIRS.div_ceil(CHECKPOINT_EVERY);
    assert_eq!(
        distinct_batches, expected_batches as i64,
        "research.md §10 cadence regression: each commit_batch stamps a \
         single evaluated_at on its rows, so distinct timestamps == batch \
         count. With TOTAL_PAIRS={} and CHECKPOINT_EVERY={} we expect {} \
         batches; got {}. A drift here means the worker is committing at \
         a different cadence than the 1024-pair contract.",
        TOTAL_PAIRS, CHECKPOINT_EVERY, expected_batches, distinct_batches,
    );

    let checkpoint_rows: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM reuse_checkpoints WHERE run_id = ?1",
            rusqlite::params![&fixture.run_id],
            |row| row.get(0),
        )
        .expect("query reuse_checkpoints");
    assert_eq!(
        checkpoint_rows, 0,
        "sqlite-schema.md §5.4 regression: reuse_checkpoints row must be \
         deleted on successful run termination; found {} row(s) remaining.",
        checkpoint_rows,
    );
}

/// Test 2 — worker-protocol.md §7 resume contract.
///
/// Pre-populate `comparison_results` with the *first 1024* pairs the
/// worker would emit, stamped with `SENTINEL_EVALUATED_AT`. Insert a
/// `reuse_checkpoints` row at `last_completed_pair_idx = 1023`. Invoke
/// the worker with `--resume-from 1023`. The worker MUST:
///
/// * Skip exactly `1024` pairs from the iterator (`skip(idx + 1)`).
/// * Insert exactly `TOTAL_PAIRS - 1024 = 992` new rows for pairs
///   `1024..2015` with fresh `evaluated_at` timestamps.
/// * Leave the 1024 sentinel rows untouched (no UPSERT collision in
///   the unique `(run_id, video_a_id, video_b_id)` index).
///
/// **RED until T068**: today `--resume-from` parses through clap (T031)
/// but `run_analyze` never calls `pair_iter.skip(...)`, so the worker
/// re-emits pair 0 and the ON CONFLICT clause UPDATES the sentinel rows,
/// overwriting `evaluated_at` to `chrono::Utc::now()`. The assertion on
/// sentinel-row survival catches that regression.
#[test]
fn test_resume_from_skips_pairs_correctly() {
    let fixture = build_fixture();
    let expected_pairs = expected_pair_sequence(&fixture.video_ids);
    assert_eq!(
        expected_pairs.len(),
        TOTAL_PAIRS,
        "expected_pair_sequence must yield TOTAL_PAIRS",
    );

    // Pre-populate the first 1024 rows as the "prior run" output.
    {
        let conn =
            Connection::open(&fixture.db_path).expect("reopen for prior-run seed");
        let mut stmt = conn
            .prepare(
                "INSERT INTO comparison_results \
                 (run_id, video_a_id, video_b_id, evaluated_at) \
                 VALUES (?1, ?2, ?3, ?4)",
            )
            .expect("prepare prior-run INSERT");
        for (a, b) in expected_pairs.iter().take(CHECKPOINT_EVERY) {
            stmt.execute(rusqlite::params![
                &fixture.run_id,
                a,
                b,
                SENTINEL_EVALUATED_AT,
            ])
            .expect("INSERT prior-run row");
        }
        // Stamp the checkpoint row at the boundary.
        conn.execute(
            "INSERT INTO reuse_checkpoints \
             (run_id, last_completed_pair_idx, last_committed_at) \
             VALUES (?1, ?2, datetime('now'))",
            rusqlite::params![&fixture.run_id, 1023_i64],
        )
        .expect("seed reuse_checkpoints row");
        // Mirror the orchestrator-side progress UPDATE so the run row
        // is consistent with the synthetic checkpoint.
        conn.execute(
            "UPDATE reuse_runs SET total_pairs_completed = ?1 WHERE run_id = ?2",
            rusqlite::params![CHECKPOINT_EVERY as i64, &fixture.run_id],
        )
        .expect("UPDATE reuse_runs for prior-run state");
    }

    let resume_idx = (CHECKPOINT_EVERY - 1).to_string();
    let output = run_worker(&fixture, &["--resume-from", &resume_idx]);
    assert!(
        output.status.success(),
        "worker --resume-from must exit 0 on a clean resume; got status \
         {:?}, stderr: {}",
        output.status,
        String::from_utf8_lossy(&output.stderr),
    );

    // Sentinel rows must survive untouched — count them as a proxy for
    // "the worker did not re-process pairs 0..1023".
    let sentinel_count: i64 = {
        let conn = Connection::open(&fixture.db_path).expect("reopen for sentinel count");
        conn.query_row(
            "SELECT COUNT(*) FROM comparison_results \
             WHERE run_id = ?1 AND evaluated_at = ?2",
            rusqlite::params![&fixture.run_id, SENTINEL_EVALUATED_AT],
            |row| row.get(0),
        )
        .expect("sentinel count query")
    };
    assert_eq!(
        sentinel_count, CHECKPOINT_EVERY as i64,
        "worker-protocol.md §7 regression: --resume-from {} must skip \
         pair indices 0..{} entirely. Sentinel rows pre-populated with \
         evaluated_at='{}' should remain untouched, but only {} of {} \
         survived. The worker is re-processing already-committed pairs, \
         which means `pair_iter.skip(idx + 1)` was not applied.",
        resume_idx,
        CHECKPOINT_EVERY - 1,
        SENTINEL_EVALUATED_AT,
        sentinel_count,
        CHECKPOINT_EVERY,
    );

    // Exactly `TOTAL_PAIRS - 1024 = 992` fresh rows for pairs 1024..2015.
    let fresh_count: i64 = {
        let conn = Connection::open(&fixture.db_path).expect("reopen for fresh count");
        conn.query_row(
            "SELECT COUNT(*) FROM comparison_results \
             WHERE run_id = ?1 AND evaluated_at != ?2",
            rusqlite::params![&fixture.run_id, SENTINEL_EVALUATED_AT],
            |row| row.get(0),
        )
        .expect("fresh count query")
    };
    let expected_fresh = (TOTAL_PAIRS - CHECKPOINT_EVERY) as i64;
    assert_eq!(
        fresh_count, expected_fresh,
        "worker-protocol.md §7 regression: --resume-from must INSERT \
         exactly TOTAL_PAIRS - (idx + 1) = {} new rows; got {}. Either \
         the skip count is wrong or the trailing pairs were not all \
         emitted.",
        expected_fresh, fresh_count,
    );

    // Inserted pairs must be exactly the tail of the expected sequence.
    let inserted_tail: Vec<(String, String)> = {
        let conn = Connection::open(&fixture.db_path).expect("reopen for tail SELECT");
        let mut stmt = conn
            .prepare(
                "SELECT video_a_id, video_b_id FROM comparison_results \
                 WHERE run_id = ?1 AND evaluated_at != ?2 \
                 ORDER BY id ASC",
            )
            .expect("prepare tail SELECT");
        let rows = stmt
            .query_map(
                rusqlite::params![&fixture.run_id, SENTINEL_EVALUATED_AT],
                |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)),
            )
            .expect("execute tail SELECT");
        rows.map(|r| r.expect("read tail pair")).collect()
    };
    let expected_tail: Vec<(String, String)> =
        expected_pairs.iter().skip(CHECKPOINT_EVERY).cloned().collect();
    assert_eq!(
        inserted_tail, expected_tail,
        "worker-protocol.md §7 regression: --resume-from must emit \
         exactly the tail of the pair sequence in lex order. The \
         observed tail differs from the expected tail.",
    );
}

/// Test 3 — worker-protocol.md §7 NON-NEGOTIABLE determinism.
///
/// Two clean full-mode runs over the same input MUST visit pairs in
/// the same lex order. The test runs the worker to completion, snapshots
/// the `(video_a_id, video_b_id)` sequence by insertion order, resets
/// the analysis state (clears `comparison_results`, replaces the
/// terminated `reuse_runs` row with a fresh `running` row), runs again,
/// and asserts the two sequences are byte-identical.
///
/// Without this guarantee, a partial-then-resumed run could lose or
/// duplicate pairs because `--resume-from <pair_idx>` interprets `idx`
/// against whatever pair sequence the second invocation builds.
#[test]
fn test_resume_pair_order_matches_original_run() {
    let fixture = build_fixture();

    let output_1 = run_worker(&fixture, &[]);
    assert!(
        output_1.status.success(),
        "worker run #1 must exit 0; got {:?}, stderr: {}",
        output_1.status,
        String::from_utf8_lossy(&output_1.stderr),
    );
    let sequence_1 = pairs_in_insertion_order(&fixture.db_path, &fixture.run_id);
    assert_eq!(
        sequence_1.len(),
        TOTAL_PAIRS,
        "worker run #1 must persist every pair; got {} rows",
        sequence_1.len(),
    );

    // Reset for run #2: drop the worker's writes and re-arm the
    // reuse_runs row to 'running'. Reusing the same run_id keeps the
    // determinism comparison tight — only the worker's pair-iter walk
    // can produce a different sequence.
    {
        let conn = Connection::open(&fixture.db_path).expect("reopen for reset");
        conn.execute(
            "DELETE FROM comparison_results WHERE run_id = ?1",
            rusqlite::params![&fixture.run_id],
        )
        .expect("delete comparison_results for reset");
        conn.execute(
            "DELETE FROM reuse_checkpoints WHERE run_id = ?1",
            rusqlite::params![&fixture.run_id],
        )
        .expect("delete checkpoint for reset (no-op on success)");
        conn.execute(
            "UPDATE reuse_runs SET status = 'running', ended_at = NULL, \
             reason = NULL, resumable = 0, total_pairs_completed = 0, \
             worker_exit_code = NULL WHERE run_id = ?1",
            rusqlite::params![&fixture.run_id],
        )
        .expect("rearm reuse_runs row for run #2");
    }

    let output_2 = run_worker(&fixture, &[]);
    assert!(
        output_2.status.success(),
        "worker run #2 must exit 0; got {:?}, stderr: {}",
        output_2.status,
        String::from_utf8_lossy(&output_2.stderr),
    );
    let sequence_2 = pairs_in_insertion_order(&fixture.db_path, &fixture.run_id);

    assert_eq!(
        sequence_2.len(),
        TOTAL_PAIRS,
        "worker run #2 must persist every pair; got {} rows",
        sequence_2.len(),
    );
    assert_eq!(
        sequence_1, sequence_2,
        "worker-protocol.md §7 (NON-NEGOTIABLE) regression: two full-\
         mode runs over the same input must visit pairs in the same \
         lex order. The sequences diverged; a resume-from invocation \
         could lose or duplicate pairs.",
    );

    // Bonus invariant: sequence MUST match the locally synthesised
    // expected sequence. Without this assertion a deterministic-but-
    // wrong order (e.g. column-major rather than row-major) would slip
    // past the sequence-equality check.
    let expected = expected_pair_sequence(&fixture.video_ids);
    assert_eq!(
        sequence_1, expected,
        "pair iterator must emit pairs in row-major lex order \
         (worker-protocol.md §7). The observed order diverged from the \
         canonical `(i, j) with i < j, i outer`-loop reference.",
    );
}

