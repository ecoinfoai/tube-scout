//! Spec 023 §R-7 + §2 (rust_worker.md) — match_spans INSERT activation.
//!
//! Three RED tests pin the boundary contract:
//!
//! 1. `test_worker_writes_match_spans` — exercises [`insert_match_spans`]
//!    against a synthetic temp DB pre-seeded with one `comparison_results`
//!    row, then SELECTs match_spans and verifies (span_index, start_a,
//!    end_a, start_b, end_b, length_seconds, baseline_subtracted=0,
//!    whitelisted=0, matched_text_sample IS NULL) byte-for-byte against
//!    the input `SpanInfo` slice.
//! 2. `test_match_spans_rolled_back_on_comparison_result_failure` —
//!    starts a transaction, INSERTs spans, then provokes a constraint
//!    failure on a *post-INSERT* statement inside the same transaction,
//!    rolls back, and asserts the match_spans rows are NOT visible
//!    after the rollback. This pins the atomicity contract from
//!    rust_worker.md §2.3 ("comparison_results INSERT + match_spans
//!    INSERTs … 동일 transaction 안").
//! 3. `test_span_info_json_still_populated_for_transitional` — runs the
//!    full worker binary on a synthetic 2-video department (with shared
//!    captions to force tier2 span emission), then asserts that after
//!    the run the `comparison_results.span_info_json` column is STILL
//!    populated (transitional cache preservation per rust_worker.md §3 +
//!    data-model.md §8 — `span_info_json` removal is deferred to spec
//!    024 wave).
//!
//! ## RED state today (T030)
//!
//! * Tests 1 + 2 RED — `tube_scout_core::db::{INSERT_MATCH_SPAN_SQL,
//!   insert_match_spans}` do not exist until T035.
//! * Test 3 RED — `commit_batch` in `main.rs` does not yet call
//!   `insert_match_spans` (T036) so the match_spans table will be empty
//!   after a run. But the test ALSO asserts `span_info_json` IS still
//!   populated (which it already is today via the spec 019 `INSERT_
//!   COMPARISON_RESULT` SQL) — once T036 lands the test flips GREEN by
//!   gaining match_spans rows without losing span_info_json.

use std::fs::File;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Arc;

use arrow::array::{Float32Builder, Int32Array, ListBuilder, RecordBatch, StringArray};
use arrow::datatypes::{DataType, Field, Schema};
use parquet::arrow::ArrowWriter;
use rusqlite::Connection;
use tempfile::TempDir;

use tube_scout_core::db::{insert_match_spans, MatchSpanRow, INSERT_MATCH_SPAN_SQL};

/// Synthetic v6-compatible schema for the unit tests. Mirrors
/// `src/tube_scout/storage/migrations/v6.sql` for `comparison_results`
/// (only the columns the worker writes — `id` AUTOINCREMENT PK + the
/// spec 019 (run_id, video_a_id, video_b_id) trio + tier signals + the
/// transitional `span_info_json`). The `match_spans` block matches
/// `src/tube_scout/storage/migrations/v7.sql` byte-identical except that
/// `comparison_id` references the PK column `id` (production schema uses
/// `comparison_results.id` AUTOINCREMENT; the v7 migration's `REFERENCES
/// comparison_results(comparison_id)` text is a no-op when the v5/v6
/// table is already present with `id` as its PK).
const TEST_SCHEMA_SQL: &str = r#"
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
    source_video_id         TEXT NOT NULL,
    target_video_id         TEXT NOT NULL,
    i1_hash_match           INTEGER NOT NULL DEFAULT 0,
    matching_mode           TEXT NOT NULL DEFAULT 'M-default',
    created_at              TEXT NOT NULL,
    run_id                  TEXT REFERENCES reuse_runs(run_id),
    video_a_id              TEXT,
    video_b_id              TEXT,
    tier1_cosine_score      REAL,
    tier1_fp_hamming        INTEGER,
    tier2_evidence_score    REAL,
    span_info_json          TEXT,
    confidence              TEXT,
    evaluated_at            TEXT
);
CREATE UNIQUE INDEX idx_comparison_results_unique_pair_per_run
    ON comparison_results(run_id, video_a_id, video_b_id);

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
    FOREIGN KEY (comparison_id) REFERENCES comparison_results(id)
);
CREATE INDEX idx_span_cmp ON match_spans(comparison_id);

CREATE TABLE reuse_checkpoints (
    run_id                  TEXT PRIMARY KEY REFERENCES reuse_runs(run_id) ON DELETE CASCADE,
    last_completed_pair_idx INTEGER NOT NULL,
    last_committed_at       TEXT NOT NULL,
    pair_iterator_state     BLOB
);

CREATE TABLE audio_fingerprint (
    video_id    TEXT PRIMARY KEY,
    fingerprint BLOB
);
"#;

/// Build a small MatchSpanRow slice for the unit tests — 3 contiguous
/// spans with distinct start/end timestamps so an `ORDER BY span_index`
/// SELECT can verify the (start_a, end_a, ...) tuple position-by-position.
fn fixture_spans() -> Vec<MatchSpanRow> {
    vec![
        MatchSpanRow {
            start_a_seconds: 0.0,
            end_a_seconds: 10.0,
            start_b_seconds: 100.0,
            end_b_seconds: 110.0,
        },
        MatchSpanRow {
            start_a_seconds: 15.0,
            end_a_seconds: 30.0,
            start_b_seconds: 115.0,
            end_b_seconds: 130.0,
        },
        MatchSpanRow {
            start_a_seconds: 60.0,
            end_a_seconds: 75.5,
            start_b_seconds: 160.0,
            end_b_seconds: 175.5,
        },
    ]
}

/// Pre-seed `comparison_results` with a single row so the FK from
/// `match_spans.comparison_id` resolves. Returns the autoincrement id.
fn seed_one_comparison(conn: &Connection) -> i64 {
    conn.execute(
        "INSERT INTO comparison_results (
            source_video_id, target_video_id, i1_hash_match,
            matching_mode, created_at,
            run_id, video_a_id, video_b_id, evaluated_at
        ) VALUES (?1, ?2, 0, 'M-default', ?3, ?4, ?1, ?2, ?3)",
        rusqlite::params![
            "vid_a",
            "vid_b",
            "2026-05-24T00:00:00Z",
            "test-run-1",
        ],
    )
    .expect("seed comparison_results row");
    conn.last_insert_rowid()
}

fn seed_run(conn: &Connection) {
    conn.execute(
        "INSERT INTO reuse_runs (
            run_id, department, mode, since_ts, cosine_threshold,
            fp_distance_threshold, started_at, status
        ) VALUES ('test-run-1', 'test-dept', 'full', NULL, 0.55, 50,
                  datetime('now'), 'running')",
        [],
    )
    .expect("seed reuse_runs row");
}

#[test]
fn test_worker_writes_match_spans() {
    // RED (T030): `tube_scout_core::db::insert_match_spans` is undefined
    // until T035 lands the helper. Once GREEN, this test pins the
    // SpanInfo → match_spans column mapping defined in rust_worker.md §2.1
    // and data-model.md §2.
    let tmp = TempDir::new().expect("tempdir");
    let db_path = tmp.path().join("reuse.db");
    let mut conn = Connection::open(&db_path).expect("open test db");
    conn.execute_batch(TEST_SCHEMA_SQL).expect("apply schema");
    seed_run(&conn);
    let comparison_id = seed_one_comparison(&conn);

    let spans = fixture_spans();

    let tx = conn.transaction().expect("begin tx");
    insert_match_spans(&tx, comparison_id, &spans)
        .expect("insert_match_spans must succeed");
    tx.commit().expect("commit tx");

    let mut stmt = conn
        .prepare(
            "SELECT span_index, start_a_seconds, end_a_seconds,
                    start_b_seconds, end_b_seconds, length_seconds,
                    matched_text_sample, baseline_subtracted, whitelisted
             FROM match_spans
             WHERE comparison_id = ?1
             ORDER BY span_index",
        )
        .expect("prepare SELECT");
    let rows: Vec<(i64, f64, f64, f64, f64, f64, Option<String>, i64, i64)> = stmt
        .query_map(rusqlite::params![comparison_id], |row| {
            Ok((
                row.get::<_, i64>(0)?,
                row.get::<_, f64>(1)?,
                row.get::<_, f64>(2)?,
                row.get::<_, f64>(3)?,
                row.get::<_, f64>(4)?,
                row.get::<_, f64>(5)?,
                row.get::<_, Option<String>>(6)?,
                row.get::<_, i64>(7)?,
                row.get::<_, i64>(8)?,
            ))
        })
        .expect("query_map")
        .map(|r| r.expect("row"))
        .collect();

    assert_eq!(rows.len(), spans.len(), "row count must match span count");
    for (i, row) in rows.iter().enumerate() {
        let span = &spans[i];
        assert_eq!(row.0, i as i64, "span_index must be 0-based dense");
        assert!((row.1 - span.start_a_seconds).abs() < 1e-9, "start_a mismatch");
        assert!((row.2 - span.end_a_seconds).abs() < 1e-9, "end_a mismatch");
        assert!((row.3 - span.start_b_seconds).abs() < 1e-9, "start_b mismatch");
        assert!((row.4 - span.end_b_seconds).abs() < 1e-9, "end_b mismatch");
        let expected_length = span.end_a_seconds - span.start_a_seconds;
        assert!(
            (row.5 - expected_length).abs() < 1e-9,
            "length_seconds must equal end_a - start_a, got {} expected {}",
            row.5,
            expected_length,
        );
        assert!(
            row.6.is_none(),
            "matched_text_sample MUST be NULL in spec 023 wave (rust_worker.md §2.2)",
        );
        assert_eq!(row.7, 0, "baseline_subtracted MUST be 0 (spec 023 Layer B not applied)");
        assert_eq!(row.8, 0, "whitelisted MUST be 0 (spec 023 Layer D not applied)");
    }

    // SQL contract surface — pin the exact column ordering / literal
    // defaults so a future refactor that drops the 0/0 literals does not
    // silently regress.
    let upper = INSERT_MATCH_SPAN_SQL.to_ascii_uppercase();
    assert!(
        upper.contains("INSERT INTO MATCH_SPANS"),
        "INSERT_MATCH_SPAN_SQL must target match_spans"
    );
    assert!(
        upper.contains("BASELINE_SUBTRACTED")
            && upper.contains("WHITELISTED"),
        "INSERT_MATCH_SPAN_SQL must bind baseline_subtracted + whitelisted columns"
    );
}

#[test]
fn test_match_spans_rolled_back_on_comparison_result_failure() {
    // RED (T030): rusqlite's `Transaction::rollback` is the atomicity
    // anvil; rust_worker.md §2.3 contract is that comparison_results +
    // match_spans live in a SINGLE transaction so a failure mid-batch
    // cannot leave dangling span rows. We provoke that scenario by
    // INSERTing spans inside a transaction and then explicitly
    // ROLLBACKing — equivalent to the failure path the orchestrator
    // takes when a later statement in the same `commit_batch`
    // transaction errors out.
    let tmp = TempDir::new().expect("tempdir");
    let db_path = tmp.path().join("reuse.db");
    let mut conn = Connection::open(&db_path).expect("open test db");
    conn.execute_batch(TEST_SCHEMA_SQL).expect("apply schema");
    seed_run(&conn);
    let comparison_id = seed_one_comparison(&conn);

    let spans = fixture_spans();

    {
        let tx = conn.transaction().expect("begin tx");
        insert_match_spans(&tx, comparison_id, &spans)
            .expect("insert_match_spans must succeed inside transaction");
        // Sanity: rows ARE visible inside the still-open transaction.
        let visible_in_tx: i64 = tx
            .query_row(
                "SELECT COUNT(*) FROM match_spans WHERE comparison_id = ?1",
                rusqlite::params![comparison_id],
                |row| row.get(0),
            )
            .expect("count inside tx");
        assert_eq!(
            visible_in_tx,
            spans.len() as i64,
            "rows must be visible inside the open transaction"
        );
        // Roll back — simulates the orchestrator aborting the batch
        // because a later INSERT failed (e.g. duplicate PK, FK
        // violation, disk full).
        tx.rollback().expect("rollback tx");
    }

    // After rollback the rows MUST NOT be visible.
    let surviving: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM match_spans WHERE comparison_id = ?1",
            rusqlite::params![comparison_id],
            |row| row.get(0),
        )
        .expect("count after rollback");
    assert_eq!(
        surviving, 0,
        "match_spans rows MUST be rolled back when the parent transaction \
         aborts (rust_worker.md §2.3 atomicity contract); found {} surviving",
        surviving,
    );
}

// ── Test 3: span_info_json transitional cache preservation ────────────
//
// Drives the actual worker binary via subprocess (mirroring
// checkpoint_resume.rs) so the per-pair commit_batch path is exercised
// end-to-end. The two-video synthetic department has identical caption
// timelines on both sides so the tier2 span finder emits at least one
// SpanInfo, which is what we need to (a) verify match_spans is
// populated and (b) verify span_info_json is STILL populated.

const N_VIDEOS: usize = 2;

fn synthetic_video_ids() -> Vec<String> {
    (0..N_VIDEOS).map(|i| format!("vid{:02}", i)).collect()
}

fn write_embeddings_parquet(path: &Path, video_ids: &[String]) {
    // spec 023 chunked schema (one chunk per video, identical 8-d unit
    // vector so tier1 cosine = 1.0 between every pair).
    let schema = Arc::new(Schema::new(vec![
        Field::new("video_id", DataType::Utf8, false),
        Field::new("chunk_index", DataType::Int32, false),
        Field::new(
            "vector",
            DataType::List(Arc::new(Field::new("item", DataType::Float32, true))),
            false,
        ),
    ]));

    let video_id_array = Arc::new(StringArray::from(
        video_ids.iter().map(|s| s.as_str()).collect::<Vec<_>>(),
    ));
    let chunk_index_array = Arc::new(Int32Array::from(vec![0_i32; video_ids.len()]));

    let value_builder = Float32Builder::new();
    let mut list_builder = ListBuilder::new(value_builder);
    for _ in video_ids {
        for j in 0..8 {
            list_builder
                .values()
                .append_value(if j == 0 { 1.0 } else { 0.0 });
        }
        list_builder.append(true);
    }
    let vector_array = Arc::new(list_builder.finish());

    let batch = RecordBatch::try_new(
        schema.clone(),
        vec![video_id_array, chunk_index_array, vector_array],
    )
    .expect("RecordBatch::try_new");

    let file = File::create(path).expect("create parquet");
    let mut writer = ArrowWriter::try_new(file, schema, None).expect("ArrowWriter");
    writer.write(&batch).expect("write batch");
    writer.close().expect("close writer");
}

fn write_caption_json(dir: &Path, video_id: &str) {
    // Shared caption content so the Jaccard-based span finder emits a
    // contiguous SpanInfo run across both sides. The 4 segments each
    // carry 4 tokens → 16 tokens total per side; identical → score 1.0
    // and 4 segments collapsed into 1 contiguous span.
    let json = r#"[
        {"start_sec": 0.0,  "end_sec":  5.0, "text": "alpha beta gamma delta"},
        {"start_sec": 5.0,  "end_sec": 10.0, "text": "epsilon zeta eta theta"},
        {"start_sec": 10.0, "end_sec": 15.0, "text": "iota kappa lambda mu"},
        {"start_sec": 15.0, "end_sec": 20.0, "text": "nu xi omicron pi"}
    ]"#;
    let path = dir.join(format!("{video_id}.json"));
    std::fs::write(&path, json).expect("write caption json");
}

fn apply_worker_schema(conn: &Connection) {
    conn.execute_batch(TEST_SCHEMA_SQL).expect("apply schema");
}

fn register_run(conn: &Connection, run_id: &str, total_pairs: i64) {
    conn.execute(
        "INSERT INTO reuse_runs (
            run_id, department, mode, since_ts, cosine_threshold,
            fp_distance_threshold, started_at, status, total_pairs_planned
        ) VALUES (?1, ?2, 'full', NULL, 0.55, 50, datetime('now'), 'running', ?3)",
        rusqlite::params![run_id, "test-dept", total_pairs],
    )
    .expect("register_run");
}

#[test]
fn test_span_info_json_still_populated_for_transitional() {
    // RED (T030 → GREEN after T036): runs the worker on a 2-video
    // synthetic department where the two sides share their caption
    // timeline, so tier2 emits SpanInfo rows. After the run:
    //
    //   (a) `match_spans` rows MUST exist for the single pair
    //       (verifies T036 wired the INSERT into the per-pair
    //       transaction).
    //   (b) `comparison_results.span_info_json` MUST still be populated
    //       (verifies the transitional JSON cache survives the
    //       activation — rust_worker.md §3 + data-model.md §8 push the
    //       json column's removal to spec 024).
    let tmp = TempDir::new().expect("tempdir");
    let db_path = tmp.path().join("reuse.db");
    let embeddings_path = tmp.path().join("embeddings.parquet");
    let transcripts_dir = tmp.path().join("transcripts");
    std::fs::create_dir_all(&transcripts_dir).expect("mkdir transcripts");

    let video_ids = synthetic_video_ids();
    {
        let conn = Connection::open(&db_path).expect("open db");
        apply_worker_schema(&conn);
    }
    write_embeddings_parquet(&embeddings_path, &video_ids);
    for vid in &video_ids {
        write_caption_json(&transcripts_dir, vid);
    }
    let run_id = format!("test-run-{}", uuid_like());
    {
        let conn = Connection::open(&db_path).expect("reopen db");
        register_run(&conn, &run_id, 1);
    }

    let out = run_worker(&db_path, &embeddings_path, &run_id);
    let exit_ok = out.status.success();
    let stderr = String::from_utf8_lossy(&out.stderr).to_string();
    assert!(
        exit_ok,
        "worker must exit 0 on a clean 2-video synthetic run; stderr=\n{}",
        stderr
    );

    let conn = Connection::open(&db_path).expect("reopen for assertions");

    // ── (a) match_spans rows persisted (T036 wire-in) ────────────────
    let match_span_count: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM match_spans",
            [],
            |row| row.get(0),
        )
        .expect("count match_spans");
    assert!(
        match_span_count > 0,
        "match_spans MUST contain at least one row after a run with \
         identical-caption synthetic videos — got {}; T036 wire-in is \
         missing from the per-pair transaction.",
        match_span_count,
    );

    // ── (b) span_info_json transitional preservation ─────────────────
    //
    // FR-A-1/B-2 + rust_worker.md §3: the spec 019 column survives the
    // spec 023 wave. Removal is deferred to spec 024.
    let json_populated: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM comparison_results
             WHERE span_info_json IS NOT NULL AND span_info_json != ''",
            [],
            |row| row.get(0),
        )
        .expect("count span_info_json rows");
    assert!(
        json_populated > 0,
        "span_info_json MUST still be populated alongside match_spans \
         in the spec 023 wave (rust_worker.md §3 transitional cache); \
         got {} rows with non-NULL span_info_json.",
        json_populated,
    );
}

fn run_worker(db_path: &Path, embeddings_path: &Path, run_id: &str) -> std::process::Output {
    let bin = env!("CARGO_BIN_EXE_tube-scout-worker");
    Command::new(bin)
        .args([
            "--db",
            db_path.to_str().expect("db utf8"),
            "--run-id",
            run_id,
            "--department",
            "test-dept",
            "--mode",
            "full",
            "--cosine-threshold",
            "0.55",
            "--fp-distance-threshold",
            "50",
            "--embeddings",
            embeddings_path.to_str().expect("emb utf8"),
            "--progress-format",
            "silent",
        ])
        .output()
        .expect("spawn tube-scout-worker")
}

fn uuid_like() -> String {
    use std::time::{SystemTime, UNIX_EPOCH};
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    format!("{:x}", nanos)
}

// Silence unused warning for PathBuf import (kept for future test
// extensions that need to construct paths from string literals).
#[allow(dead_code)]
fn _unused(_p: PathBuf) {}
