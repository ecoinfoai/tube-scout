//! `tube-scout-worker` — Rust analysis worker entry point.
//!
//! Parses the orchestrator-facing CLI surface defined in
//! `specs/019-reuse-rust-worker/contracts/worker-protocol.md §2` and enforces
//! the boundary contract for argument validation (exit code `2` on any user
//! input error, mirroring clap's usage-error convention).
//!
//! T042 wires `pair_iter` + `tier1` + `tier2` + `progress` into the
//! orchestration loop:
//!
//! ```text
//! init → tier1 (cosine + hamming, rayon) → tier2 (span + fp align)
//!      → writing (1024-pair commits) → done (summary)
//! ```
//!
//! Resume / SIGINT handling lands later (T066/T067/T068). Today's scope is
//! a clean full-mode run with checkpointed SQLite writes per
//! `research.md §10` and a JSON-line progress stream per
//! `worker-protocol.md §3`.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use anyhow::{Context, Result};
use clap::Parser;
use rusqlite::Connection;
use serde::Deserialize;

use tube_scout_core::db::{
    insert_match_spans, open_writable, MatchSpanRow, DELETE_CHECKPOINT,
    INSERT_COMPARISON_RESULT, UPDATE_RUN_PROGRESS, UPDATE_RUN_TERMINAL,
};
use tube_scout_core::parquet_io::{load_chunked_embeddings, ChunkedEmbeddings};
use tube_scout_core::types::{ConfidenceLabel, Pair};

use tube_scout_reuse::checkpoint::Checkpoint;
use tube_scout_reuse::pair_iter::PairIterator;
use tube_scout_reuse::progress::{Phase, ProgressEmitter, WorkerSummary};
use tube_scout_reuse::tier1::{self, Tier1Evaluation};
use tube_scout_reuse::tier2::{self, CaptionSegment, SideInputs, SpanInfo, Tier2Outcome};

/// One pair's outcome accumulated in the batch before commit.
///
/// Every tier-1-evaluated pair produces exactly one entry — passing
/// pairs carry a `Some(Tier2Outcome)`, failing pairs carry `None` and
/// land in `comparison_results` with NULL tier2/confidence columns
/// (data-model.md §"Comparison Result": `confidence = NULL` ⇒ "tier1
/// 통과 못함 = tier2 미수행"). Persisting failing pairs is what makes
/// SC-005 / FR-015 verifiable downstream — the SQLite row is the
/// evidence that a pair was evaluated.
struct PairCommit {
    evaluation: Tier1Evaluation,
    tier2: Option<Tier2Outcome>,
}

/// `--version` string used by the Python orchestrator to verify that the
/// worker binary matches the SQLite schema version it expects before
/// spawning a long-running analysis (worker-protocol.md §10).
const VERSION: &str = concat!(env!("CARGO_PKG_VERSION"), " (sqlite-schema v5)");

/// Default checkpoint commit cadence in pairs. Used both as the clap
/// `default_value_t` for `--checkpoint-every` and as the fallback when a
/// caller passes a non-positive value at runtime (research.md §10 —
/// 1024-pair transactions amortize the SQLite write tax while keeping
/// the recovery window bounded).
const DEFAULT_CHECKPOINT_EVERY: i64 = 1024;

/// Worker CLI surface. Mirrors `worker-protocol.md §2` one-to-one.
#[derive(Parser, Debug)]
#[command(name = "tube-scout-worker", version = VERSION)]
struct Args {
    /// SQLite v5 database path (read+write).
    #[arg(long)]
    db: PathBuf,

    /// Run identifier (UUID v4) — orchestrator-generated, must already
    /// exist in `reuse_runs`.
    #[arg(long)]
    run_id: String,

    /// Department alias (`data/<alias>/` directory name).
    #[arg(long)]
    department: String,

    /// Analysis mode.
    #[arg(long, value_parser = ["full", "incremental"])]
    mode: String,

    /// Incremental cutoff (ISO-8601). Required when `--mode=incremental`.
    #[arg(long)]
    since: Option<String>,

    /// Tier 1 cosine threshold (0.0 to 1.0).
    #[arg(long)]
    cosine_threshold: f64,

    /// Tier 1 chromaprint hamming distance threshold (>= 0).
    #[arg(long)]
    fp_distance_threshold: i64,

    /// Embedding parquet (spec 011 output).
    #[arg(long)]
    embeddings: PathBuf,

    /// In incremental mode, skip new-K-pairwise comparisons.
    #[arg(long)]
    no_new_pair_nc2: bool,

    /// Resume from `pair_idx` (skip first `idx + 1` pairs).
    #[arg(long)]
    resume_from: Option<i64>,

    /// Checkpoint commit cadence (default 1024).
    #[arg(long, default_value_t = DEFAULT_CHECKPOINT_EVERY)]
    checkpoint_every: i64,

    /// Rayon thread count.
    #[arg(long)]
    threads: Option<i64>,

    /// Progress emitter format.
    #[arg(long, value_parser = ["json", "silent"], default_value = "json")]
    progress_format: String,
}

fn main() -> ExitCode {
    let args = match Args::try_parse() {
        Ok(a) => a,
        Err(e) => {
            // clap routes `--help` / `--version` through the error channel;
            // those are not failures and must exit `0`. Every other clap
            // error (missing required arg, bad value parser, etc.) is a
            // usage error and exits `2` to match the contract test in
            // `tests/cli_arguments.rs::test_missing_db_arg_exits_with_code_2`.
            e.print().ok();
            return match e.kind() {
                clap::error::ErrorKind::DisplayHelp
                | clap::error::ErrorKind::DisplayVersion => ExitCode::SUCCESS,
                _ => ExitCode::from(2),
            };
        }
    };

    if let Err(msg) = validate(&args) {
        eprintln!("{msg}");
        return ExitCode::from(2);
    }

    // worker-protocol.md §6: SIGINT / SIGTERM must trigger a graceful
    // shutdown that flushes the current batch, transitions the
    // `reuse_runs` row to (`status='partial'`, `reason='worker_
    // terminated'`, `resumable=1`), and exits 130. `ctrlc::set_handler`
    // wires both signals to the same closure on POSIX (Linux + macOS)
    // via the underlying `signal-hook` integration. The handler stores
    // into an `Arc<AtomicBool>` checked at every batch boundary inside
    // `run_analyze`; we deliberately avoid running cleanup logic *in*
    // the handler to dodge the async-signal-safety footguns
    // (allocator, SQLite, etc. — none of which are signal-safe).
    let interrupted = Arc::new(AtomicBool::new(false));
    let handler_flag = Arc::clone(&interrupted);
    if let Err(e) = ctrlc::set_handler(move || {
        handler_flag.store(true, Ordering::SeqCst);
    }) {
        eprintln!("failed to install SIGINT/SIGTERM handler: {e}");
        return ExitCode::from(1);
    }

    // Orchestration loop (T042 + T067). Maps the structured outcome to
    // the POSIX exit code matrix defined in worker-protocol.md §5:
    //
    // * `RunOutcome::Success`         → 0
    // * `RunOutcome::InputIncomplete` → 4 (FR-008, cli-commands.md §1.1)
    // * `RunOutcome::Interrupted`     → 130 (worker-protocol.md §6)
    // * `Err(_)`                      → 1 (catch-all per §5 "그 외 → 1")
    //
    // SQLite-specific (3) routing lands with the SQLite error wrapping
    // work — out of scope for this commit.
    match run_analyze(&args, Arc::clone(&interrupted)) {
        Ok(RunOutcome::Success) => ExitCode::SUCCESS,
        Ok(RunOutcome::InputIncomplete) => ExitCode::from(4),
        Ok(RunOutcome::Interrupted) => ExitCode::from(130),
        Err(err) => {
            eprintln!("worker error: {err:#}");
            ExitCode::from(1)
        }
    }
}

/// Structured terminal outcome of [`run_analyze`].
///
/// The worker exit-code matrix in `worker-protocol.md §5` distinguishes
/// terminal states that are NOT errors (e.g. `input_incomplete` is a
/// *partial* run with `resumable=0`, not a crash). Returning an enum
/// here lets `main` route those cleanly without overloading
/// `Result::Err` for the legitimate "operator must re-ingest" path.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum RunOutcome {
    /// Clean run — every pair scored and persisted.
    Success,
    /// At least one new video in incremental mode lacked an embedding
    /// or fingerprint. Per FR-008 the run is flipped to
    /// `status='partial' / reason='input_incomplete' / resumable=0`
    /// inside the worker before exit.
    InputIncomplete,
    /// SIGINT or SIGTERM was observed at a batch boundary. The worker
    /// has flushed the current batch, written the partial terminal row
    /// (`status='partial' / reason='worker_terminated' / resumable=1`)
    /// and emitted the final `done` summary. `main` maps this to exit
    /// code 130 per worker-protocol.md §5 + §6.
    Interrupted,
}

/// Semantic boundary validation beyond clap's structural parsing.
///
/// Args:
///     args: parsed CLI arguments.
///
/// Returns:
///     `Ok(())` if every cross-field invariant holds, otherwise an
///     `Err(String)` describing the first failure in English. The caller
///     is expected to print the message to stderr and exit with code `2`.
fn validate(args: &Args) -> Result<(), String> {
    if args.mode == "incremental" && args.since.is_none() {
        return Err("--since is required when --mode=incremental".into());
    }
    if !(0.0..=1.0).contains(&args.cosine_threshold) {
        return Err(format!(
            "--cosine-threshold must be in [0.0, 1.0], got {}",
            args.cosine_threshold
        ));
    }
    if args.fp_distance_threshold < 0 {
        return Err(format!(
            "--fp-distance-threshold must be >= 0, got {}",
            args.fp_distance_threshold
        ));
    }
    if !args.db.exists() {
        return Err(format!(
            "--db file does not exist: {}",
            args.db.display()
        ));
    }
    if !args.embeddings.exists() {
        return Err(format!(
            "--embeddings file does not exist: {}",
            args.embeddings.display()
        ));
    }
    Ok(())
}

/// Full- and incremental-mode orchestration entry point.
///
/// Wires the building blocks introduced in T038–T041 into a single
/// straight-line run: load inputs → tier 1 → tier 2 → checkpointed
/// commits → terminal `reuse_runs` UPDATE → final `done` summary.
///
/// Incremental mode (T054): when `args.mode == "incremental"` we read
/// `video_metadata.ingested_at >= args.since` to derive the new-video
/// subset and switch the pair iterator to `new_incremental` (K*(N-K)
/// cross block + optional K-nC2 sub-pass). Any new video missing its
/// embedding or fingerprint triggers FR-008 / cli-commands.md §1.1
/// exit 4: we emit `embedding_missing` / `fingerprint_missing` warnings,
/// finalize the run row as `status='partial'`, `reason='input_incomplete'`,
/// `resumable=0`, and short-circuit before tier-1 work begins.
fn run_analyze(args: &Args, interrupted: Arc<AtomicBool>) -> Result<RunOutcome> {
    let mut emitter = ProgressEmitter::new(args.run_id.clone());

    // Phase 1 — init. `total=0` is the documented sentinel for "not yet
    // known" (worker-protocol.md §3.1) until we have measured the
    // department pair count.
    emitter
        .emit(Phase::Init, 0, 0)
        .context("emit init progress line")?;

    // Open the writable connection up front so any SQLite issue surfaces
    // before we burn CPU on tier-1.
    let mut conn = open_writable(&args.db).context("open SQLite database")?;

    // Load the embeddings pool (spec 023 chunked parquet schema —
    // `video_id × chunk_index × vector` multi-row layout produced by
    // `tube-scout content embed` after the spec 023 wave). The legacy
    // flat `embedding` column path was retired with the wire-in below.
    let embeddings: ChunkedEmbeddings =
        load_chunked_embeddings(&args.embeddings).context("load embeddings parquet")?;

    // Build the canonical video pool from the embeddings index. The
    // pair iterator owns the lex-sort + canonicalization invariant per
    // its constructor contract.
    let video_ids: Vec<String> = embeddings.video_ids.clone();

    // Load auxiliary signals. Either may be empty for fixtures that
    // have not yet ingested fingerprints / captions; downstream tier
    // logic handles missing-signal pairs by skipping that signal.
    let fingerprints = load_fingerprints(&conn).context("load audio_fingerprint blobs")?;
    let captions = load_captions_for_pool(&args.db, &video_ids);

    // ── Resume offset (T068) ────────────────────────────────────────
    //
    // worker-protocol.md §7: `--resume-from <pair_idx>` instructs the
    // worker to skip the first `pair_idx + 1` pairs of the canonical
    // iterator sequence so iteration continues with pair index
    // `pair_idx + 1`. Values < 0 are treated as "no resume" — the clap
    // parser already keeps them as Option<i64>, but the explicit guard
    // here protects against a future migration to a non-optional type.
    let resume_skip: usize = match args.resume_from {
        Some(idx) if idx >= 0 => (idx as usize).saturating_add(1),
        _ => 0,
    };

    // ── Pair iterator selection (T054 + T068) ───────────────────────
    //
    // Incremental mode reads `video_metadata.ingested_at >= since` for
    // the new-video subset, then drives `PairIterator::new_incremental`
    // (K*(N-K) + optional K-nC2). When any new video lacks its
    // embedding OR fingerprint we short-circuit with exit 4 per FR-008
    // (cli-commands.md §1.1, worker-protocol.md §5).
    let (pair_iter, total_pairs) = if args.mode == "incremental" {
        let since = args
            .since
            .as_deref()
            .expect("incremental mode requires --since (validated by validate())");
        let new_video_ids = load_new_video_ids(&conn, since)
            .context("load new video_ids from video_metadata")?;

        // FR-008 input completeness check on the *new* subset: each new
        // video must have BOTH an embedding row (present in
        // `video_ids`) AND a fingerprint blob (present in
        // `fingerprints`). Anything else aborts the run with exit 4.
        let embedding_set: HashSet<&str> = video_ids.iter().map(|s| s.as_str()).collect();
        let mut excluded: Vec<String> = Vec::new();
        for vid in &new_video_ids {
            if !embedding_set.contains(vid.as_str()) {
                emitter
                    .emit_warning(Phase::Init, "embedding_missing", vid)
                    .context("emit embedding_missing warning")?;
                excluded.push(vid.clone());
                continue;
            }
            if !fingerprints.contains_key(vid) {
                emitter
                    .emit_warning(Phase::Init, "fingerprint_missing", vid)
                    .context("emit fingerprint_missing warning")?;
                excluded.push(vid.clone());
            }
        }
        if !excluded.is_empty() {
            finalize_input_incomplete(&mut conn, &args.run_id, excluded.len() as i64)
                .context("finalize input_incomplete run row")?;
            let summary = WorkerSummary {
                pairs_evaluated_tier1: 0,
                pairs_passed_tier1: 0,
                pairs_evaluated_tier2: 0,
                confidence_high: 0,
                confidence_medium: 0,
                confidence_low: 0,
                excluded_videos: excluded,
            };
            emitter
                .emit_done(summary)
                .context("emit done summary for input_incomplete")?;
            return Ok(RunOutcome::InputIncomplete);
        }

        let include_new_pair_nc2 = !args.no_new_pair_nc2;
        let k = new_video_ids.len() as u64;
        let n = video_ids.len() as u64;
        let cross = k * n.saturating_sub(k);
        let new_nc2 = if include_new_pair_nc2 {
            k * k.saturating_sub(1) / 2
        } else {
            0
        };
        let total = cross + new_nc2;
        let iter = PairIterator::new_incremental_from(
            &video_ids,
            &new_video_ids,
            include_new_pair_nc2,
            resume_skip,
        );
        (iter, total)
    } else {
        // Full mode — every nC2 pair. Total = C(N, 2).
        let n = video_ids.len() as u64;
        let total: u64 = if n < 2 { 0 } else { (n * (n - 1)) / 2 };
        (PairIterator::new_full_from(&video_ids, resume_skip), total)
    };

    // ── Tier 1 ──────────────────────────────────────────────────────
    //
    // Two progress emits bracket the rayon-parallel tier1::run call:
    // one at done=0 to mark the phase entry (which also resets the
    // ETA anchor — see progress.rs `update_anchor_and_eta`) and one
    // at done=N after the parallel sweep returns. Emitting *from
    // inside* rayon would require a stdout mutex and would interleave
    // with the actual counter advance under rayon's work-stealing
    // scheduler. For 2400-video departments the tier1 phase finishes
    // in seconds — the operator-facing bar is dominated by tier2 /
    // writing, so the orchestrator's Rich bar progresses naturally
    // off the post-loop tick + tier2 ticks.
    emitter
        .emit(Phase::Tier1, 0, total_pairs)
        .context("emit initial tier1 progress")?;

    use std::sync::atomic::{AtomicU64, Ordering};
    let tier1_counter = AtomicU64::new(0);
    let on_pair = |_p: &Pair| {
        tier1_counter.fetch_add(1, Ordering::Relaxed);
    };

    let tier1_evaluations: Vec<Tier1Evaluation> = tier1::run_chunked(
        pair_iter,
        &embeddings,
        &fingerprints,
        args.cosine_threshold,
        args.fp_distance_threshold,
        on_pair,
    )
    .context("tier1 evaluation")?;

    let pairs_evaluated_tier1 = tier1_counter.load(Ordering::Relaxed);
    let pairs_passed_tier1 = tier1_evaluations.iter().filter(|e| e.passed).count() as u64;

    emitter
        .emit(Phase::Tier1, pairs_evaluated_tier1, total_pairs)
        .context("emit final tier1 progress")?;

    // ── Tier 2 + checkpointed SQLite writes ────────────────────────
    //
    // Per research.md §10 and sqlite-schema.md §5.3 we batch
    // 1024-pair transactions: BEGIN, INSERT N comparison_results
    // rows, UPSERT one reuse_checkpoints row, UPDATE total_pairs_
    // completed, COMMIT. Each commit boundary is also a progress tick.
    //
    // FR-015 / data-model.md §"Comparison Result": every tier-1
    // evaluated pair must be persisted, even when it fails tier 1.
    // Failing pairs land with NULL tier2 columns and NULL confidence
    // (interpreted as "tier1 통과 못함 = tier2 미수행"). The batch loop
    // iterates the full evaluation set; tier 2 runs only for passing
    // entries.
    emitter
        .emit(Phase::Tier2, 0, pairs_passed_tier1)
        .context("emit initial tier2 progress")?;

    let checkpoint_every: usize = if args.checkpoint_every <= 0 {
        DEFAULT_CHECKPOINT_EVERY as usize
    } else {
        args.checkpoint_every as usize
    };

    let mut confidence_high: u64 = 0;
    let mut confidence_medium: u64 = 0;
    let mut confidence_low: u64 = 0;
    let mut pairs_evaluated_tier2: u64 = 0;
    // Both counters start from the resume offset so the checkpoint and
    // `reuse_runs.total_pairs_completed` it stamps are *absolute* pair
    // indices over the canonical lex sequence — not relative to this
    // resumed worker invocation. Without this, a `--resume-from 1023`
    // run would write `last_completed_pair_idx = (992 - 1) = 991` on
    // its terminal batch and a subsequent re-resume would re-process
    // pairs 992..1023 (worker-protocol.md §7).
    let mut total_pairs_completed: u64 = resume_skip as u64;
    let mut batch: Vec<PairCommit> = Vec::with_capacity(checkpoint_every);
    let mut next_pair_idx: i64 = resume_skip as i64;

    // T067: latched after a batch flush triggered by SIGINT/SIGTERM.
    // We do not abort *mid-tier2* — the current pair finishes so its
    // outcome lands in the batch; the latch is only consulted at the
    // batch boundary (which is also the SQLite transaction boundary).
    // This keeps the partial commit's row set internally consistent.
    let mut signal_interrupted = false;
    for evaluation in tier1_evaluations.into_iter() {
        let tier2_outcome = if evaluation.passed {
            let pair = &evaluation.pair;
            let side_a = SideInputs {
                captions: captions.get(&pair.a).map(|v| v.as_slice()),
                fingerprint: fingerprints.get(&pair.a).map(|v| v.as_slice()),
            };
            let side_b = SideInputs {
                captions: captions.get(&pair.b).map(|v| v.as_slice()),
                fingerprint: fingerprints.get(&pair.b).map(|v| v.as_slice()),
            };
            let outcome = tier2::evaluate_pair(pair, &side_a, &side_b)
                .context("tier2 evaluate_pair")?;
            match outcome.confidence {
                ConfidenceLabel::High => confidence_high += 1,
                ConfidenceLabel::Medium => confidence_medium += 1,
                ConfidenceLabel::Low => confidence_low += 1,
            }
            pairs_evaluated_tier2 += 1;
            Some(outcome)
        } else {
            None
        };

        batch.push(PairCommit {
            evaluation,
            tier2: tier2_outcome,
        });

        if batch.len() >= checkpoint_every {
            next_pair_idx += batch.len() as i64;
            total_pairs_completed += batch.len() as u64;
            commit_batch(
                &mut conn,
                &args.run_id,
                &mut batch,
                next_pair_idx - 1,
                total_pairs_completed,
            )
            .context("commit tier2 batch")?;
            emitter
                .emit(Phase::Tier2, pairs_evaluated_tier2, pairs_passed_tier1)
                .context("emit tier2 progress")?;

            if interrupted.load(Ordering::SeqCst) {
                signal_interrupted = true;
                break;
            }
        }
    }

    // Flush the trailing partial batch.
    if !batch.is_empty() {
        next_pair_idx += batch.len() as i64;
        total_pairs_completed += batch.len() as u64;
        commit_batch(
            &mut conn,
            &args.run_id,
            &mut batch,
            next_pair_idx - 1,
            total_pairs_completed,
        )
        .context("commit final tier2 batch")?;
    }

    emitter
        .emit(Phase::Tier2, pairs_evaluated_tier2, pairs_passed_tier1)
        .context("emit final tier2 progress")?;

    // T067: catch a signal that arrived after the last batch commit
    // but before finalize. The flushed batch is durable; we just need
    // to record the partial terminal state and exit cleanly.
    if !signal_interrupted && interrupted.load(Ordering::SeqCst) {
        signal_interrupted = true;
    }

    let excluded_videos = videos_missing_all_signals(&video_ids, &fingerprints, &captions);
    let summary = WorkerSummary {
        pairs_evaluated_tier1,
        pairs_passed_tier1,
        pairs_evaluated_tier2,
        confidence_high,
        confidence_medium,
        confidence_low,
        excluded_videos,
    };

    if signal_interrupted {
        // ── Partial terminal UPDATE (worker-protocol.md §5 + §6) ───
        //
        // SIGINT / SIGTERM observed: the worker has already flushed
        // the in-flight batch (loop body) or had no pending batch
        // (post-loop check). Stamp the partial terminal row
        // (`status='partial' / reason='worker_terminated' /
        // resumable=1 / worker_exit_code=130`), KEEP the
        // `reuse_checkpoints` row (operator must be able to resume),
        // emit a final `done` summary so the orchestrator can parse
        // the partial result + counters, and bubble the outcome up to
        // main for exit 130.
        finalize_partial_interrupted(&mut conn, &args.run_id)
            .context("finalize reuse_runs row on signal")?;
        emitter
            .emit_done(summary)
            .context("emit done summary on signal")?;
        return Ok(RunOutcome::Interrupted);
    }

    // ── Writing phase + terminal UPDATE ────────────────────────────
    //
    // `total_pairs_completed` is already persisted because the final
    // `commit_batch` above wrote it inside its transaction via
    // `UPDATE_RUN_PROGRESS`. `finalize_run` only flips the terminal
    // columns and drops the now-redundant checkpoint row.
    emitter
        .emit(Phase::Writing, 0, 0)
        .context("emit writing progress")?;
    finalize_run(&mut conn, &args.run_id)
        .context("finalize reuse_runs row")?;

    // ── Done summary ───────────────────────────────────────────────
    emitter.emit_done(summary).context("emit done summary")?;

    Ok(RunOutcome::Success)
}

/// Commit one batch of tier-2 outcomes inside a single BEGIN/COMMIT.
///
/// Per worker-protocol.md §4 and sqlite-schema.md §5.3 each transaction
/// must group (a) the comparison_results INSERTs, (b) the
/// reuse_checkpoints UPSERT, and (c) the reuse_runs progress UPDATE so
/// that a crash mid-batch cannot leave a partial row set without a
/// matching checkpoint.
///
/// Args:
///     conn: writable SQLite connection (foreign_keys ON, busy_timeout
///         5000 ms — see `open_writable`).
///     run_id: orchestrator-issued UUID for this run.
///     batch: tier-2 outcomes to persist; drained on success.
///     last_pair_idx: 0-based index of the final pair in this batch,
///         written to `reuse_checkpoints.last_completed_pair_idx`.
///     total_completed: running pair-completion counter for
///         `reuse_runs.total_pairs_completed`.
fn commit_batch(
    conn: &mut Connection,
    run_id: &str,
    batch: &mut Vec<PairCommit>,
    last_pair_idx: i64,
    total_completed: u64,
) -> Result<()> {
    let tx = conn.transaction().context("begin transaction")?;
    {
        let mut insert_stmt = tx
            .prepare_cached(INSERT_COMPARISON_RESULT)
            .context("prepare INSERT_COMPARISON_RESULT")?;
        let now = chrono::Utc::now().to_rfc3339();
        for commit in batch.iter() {
            let pair = &commit.evaluation.pair;
            // Tier-1 signal columns are populated from the
            // Tier1Evaluation; either side may be NULL when the
            // corresponding signal (embedding row or fingerprint blob)
            // was unavailable for one of the two videos.
            let cosine_score: Option<f64> =
                commit.evaluation.cosine_score.map(|v| v as f64);
            let fp_hamming: Option<i64> = commit.evaluation.fp_hamming;

            // FR-015 / data-model.md §"Comparison Result":
            // tier1-failing pairs MUST still be persisted, with NULL
            // tier2 columns + NULL confidence to mark the "tier1 통과
            // 못함 = tier2 미수행" state. Passing pairs carry the full
            // tier-2 verdict produced by `tier2::evaluate_pair`.
            let (evidence_score, span_json, confidence_str): (
                Option<f64>,
                Option<String>,
                Option<&'static str>,
            ) = match &commit.tier2 {
                Some(outcome) => {
                    let span_json = serde_json::to_string(&outcome.spans)
                        .context("serialize span_info_json")?;
                    (
                        Some(outcome.evidence_score),
                        Some(span_json),
                        Some(outcome.confidence.as_str()),
                    )
                }
                None => (None, None, None),
            };
            // The spec 022 F12 INSERT uses `ON CONFLICT … DO UPDATE …
            // RETURNING id` so we recover the autoincrement PK of the
            // row (whether freshly INSERTed or UPDATEd on a re-run).
            // `last_insert_rowid()` would be wrong on the UPDATE branch
            // — RETURNING is the contract that survives both branches.
            let comparison_id: i64 = insert_stmt
                .query_row(
                    rusqlite::params![
                        run_id,
                        pair.a,
                        pair.b,
                        cosine_score,
                        fp_hamming,
                        evidence_score,
                        span_json,
                        confidence_str,
                        now,
                    ],
                    |row| row.get::<_, i64>(0),
                )
                .context("INSERT comparison_results row (RETURNING id)")?;

            // Spec 023 R-7 (rust_worker.md §2.3): match_spans rows live
            // inside the SAME transaction as their parent
            // comparison_results row so a partial flush cannot orphan
            // span rows. The spec 019 `span_info_json` column is left
            // populated above as a transitional cache (data-model.md
            // §8 — removal deferred to spec 024).
            if let Some(outcome) = &commit.tier2 {
                if !outcome.spans.is_empty() {
                    let span_rows = match_spans_from_tier2(&outcome.spans);
                    insert_match_spans(&tx, comparison_id, &span_rows)
                        .context("INSERT match_spans rows for pair")?;
                }
            }
        }

        Checkpoint::commit(&tx, run_id, last_pair_idx)
            .context("UPSERT reuse_checkpoints row")?;

        let mut run_stmt = tx
            .prepare_cached(UPDATE_RUN_PROGRESS)
            .context("prepare UPDATE_RUN_PROGRESS")?;
        run_stmt
            .execute(rusqlite::params![total_completed as i64, run_id])
            .context("UPDATE reuse_runs total_pairs_completed")?;
    }
    tx.commit().context("commit transaction")?;
    batch.clear();
    Ok(())
}

/// Write the terminal `success` row on `reuse_runs` and drop the
/// resume checkpoint.
///
/// `reuse_runs.total_pairs_completed` is already up-to-date because the
/// final `commit_batch` (or the last full-cadence one) wrote it inside
/// the same transaction as the comparison_results rows. The terminal
/// UPDATE only flips status / resumable / worker_exit_code and stamps
/// `ended_at` — see sqlite-schema.md §5.4. Per the same section the
/// `reuse_checkpoints` row is also removed on a successful run
/// ("checkpoint 삭제 (정상 종료 시 보존 불필요)"). Both writes go inside
/// a single transaction so a crash between them cannot leave a
/// successful run with a stale checkpoint that would lure a future
/// resume attempt into reprocessing already-committed pairs.
fn finalize_run(conn: &mut Connection, run_id: &str) -> Result<()> {
    let tx = conn
        .transaction()
        .context("begin finalize_run transaction")?;
    {
        let mut update_stmt = tx
            .prepare_cached(UPDATE_RUN_TERMINAL)
            .context("prepare UPDATE_RUN_TERMINAL")?;
        // (status, reason, resumable, worker_exit_code, run_id)
        update_stmt
            .execute(rusqlite::params![
                "success",
                rusqlite::types::Null,
                0_i64,
                0_i64,
                run_id,
            ])
            .context("UPDATE reuse_runs terminal row")?;

        let mut delete_stmt = tx
            .prepare_cached(DELETE_CHECKPOINT)
            .context("prepare DELETE_CHECKPOINT")?;
        delete_stmt
            .execute(rusqlite::params![run_id])
            .context("DELETE reuse_checkpoints row on success")?;
    }
    tx.commit().context("commit finalize_run transaction")?;
    Ok(())
}

/// Write the SIGINT/SIGTERM `worker_terminated` terminal row on
/// `reuse_runs`.
///
/// Per worker-protocol.md §5 row 6 and §6 the worker, on graceful
/// signal-driven shutdown, transitions the run to:
///
/// * `status = 'partial'`
/// * `reason = 'worker_terminated'`
/// * `resumable = 1` (operator can re-invoke with `--resume-from`)
/// * `worker_exit_code = 130`
///
/// The `reuse_checkpoints` row is intentionally **preserved** — it
/// carries the `last_completed_pair_idx` that the resume flow reads to
/// build the next worker's `--resume-from <idx>` argument.
///
/// Args:
///     conn: writable SQLite connection.
///     run_id: orchestrator-issued UUID for this run.
fn finalize_partial_interrupted(conn: &mut Connection, run_id: &str) -> Result<()> {
    let tx = conn
        .transaction()
        .context("begin finalize_partial_interrupted transaction")?;
    {
        let mut update_stmt = tx
            .prepare_cached(UPDATE_RUN_TERMINAL)
            .context("prepare UPDATE_RUN_TERMINAL")?;
        // (status, reason, resumable, worker_exit_code, run_id)
        update_stmt
            .execute(rusqlite::params![
                "partial",
                "worker_terminated",
                1_i64,
                130_i64,
                run_id,
            ])
            .context("UPDATE reuse_runs to worker_terminated terminal row")?;
    }
    tx.commit()
        .context("commit finalize_partial_interrupted transaction")?;
    Ok(())
}

/// Write the FR-008 `input_incomplete` terminal row on `reuse_runs`.
///
/// Used by the incremental-mode short-circuit (T054) when at least one
/// new video lacks an embedding or fingerprint. Per
/// `worker-protocol.md §5` row 5 and `data-model.md §"reason 코드"` this
/// transitions the run to:
///
/// * `status = 'partial'`
/// * `reason = 'input_incomplete'`
/// * `resumable = 0` (operator must re-ingest before re-running)
/// * `worker_exit_code = 4`
///
/// The pre-existing checkpoint row (if any) is deleted in the same
/// transaction so a stale resume offset cannot lure a future
/// `--resume` flow into re-processing pairs from this aborted run.
///
/// Args:
///     conn: writable SQLite connection.
///     run_id: orchestrator-issued UUID for this run.
///     excluded_count: number of new videos that triggered the abort —
///         persisted to `reuse_runs.excluded_videos_count` so the
///         post-mortem SELECT (cli-commands.md §3) carries the count
///         alongside the `excluded_videos` list streamed through the
///         done summary.
fn finalize_input_incomplete(
    conn: &mut Connection,
    run_id: &str,
    excluded_count: i64,
) -> Result<()> {
    let tx = conn
        .transaction()
        .context("begin finalize_input_incomplete transaction")?;
    {
        let mut update_stmt = tx
            .prepare_cached(UPDATE_RUN_TERMINAL)
            .context("prepare UPDATE_RUN_TERMINAL")?;
        // (status, reason, resumable, worker_exit_code, run_id)
        update_stmt
            .execute(rusqlite::params![
                "partial",
                "input_incomplete",
                0_i64,
                4_i64,
                run_id,
            ])
            .context("UPDATE reuse_runs to input_incomplete terminal row")?;

        // Persist the excluded count alongside the terminal columns so
        // the post-mortem SELECT (cli-commands.md §3) has the number to
        // surface even when the audit CSV row is the operator's only
        // post-hoc record. The streamed `excluded_videos` list in the
        // done summary keeps the per-video detail for audit_writer.
        tx.execute(
            "UPDATE reuse_runs SET excluded_videos_count = ?1 WHERE run_id = ?2",
            rusqlite::params![excluded_count, run_id],
        )
        .context("UPDATE reuse_runs excluded_videos_count")?;

        let mut delete_stmt = tx
            .prepare_cached(DELETE_CHECKPOINT)
            .context("prepare DELETE_CHECKPOINT")?;
        delete_stmt
            .execute(rusqlite::params![run_id])
            .context("DELETE reuse_checkpoints row on input_incomplete")?;
    }
    tx.commit()
        .context("commit finalize_input_incomplete transaction")?;
    Ok(())
}

/// Return the lex-sorted `video_id`s in `video_metadata` whose
/// `ingested_at >= since`.
///
/// Used by the incremental-mode pair-iterator construction (T054). The
/// SQL mirrors `tube_scout.storage.reuse_db.list_new_videos` (T055) so
/// the Python `--since` boundary semantics carry through to the Rust
/// side: inclusive left boundary, NULL `ingested_at` excluded, lex
/// order on `video_id` to keep pair ordering deterministic across
/// runs.
fn load_new_video_ids(conn: &Connection, since: &str) -> Result<Vec<String>> {
    let mut stmt = conn
        .prepare(
            "SELECT video_id FROM video_metadata \
             WHERE ingested_at IS NOT NULL AND ingested_at >= ?1 \
             ORDER BY video_id",
        )
        .context("prepare list_new_videos SELECT")?;
    let rows = stmt
        .query_map([since], |row| row.get::<_, String>(0))
        .context("execute list_new_videos SELECT")?;
    let mut out: Vec<String> = Vec::new();
    for row in rows {
        out.push(row.context("read new video_id row")?);
    }
    Ok(out)
}

/// Load every `(video_id, fingerprint)` row from `audio_fingerprint`
/// into an in-memory `HashMap`.
///
/// The `fingerprint` column is the v3 production column name (see
/// `src/tube_scout/storage/content_db.py` `_V3_AUDIO_FINGERPRINT_SQL`
/// and spec 013 `data-model.md` §"audio_fingerprint (v3)"). Rows with
/// NULL fingerprint are skipped — they have no usable signal and
/// downstream tier-1 hamming treats them as a missing fingerprint
/// (cosine fallback).
fn load_fingerprints(conn: &Connection) -> Result<HashMap<String, Vec<u8>>> {
    let mut out: HashMap<String, Vec<u8>> = HashMap::new();
    let mut stmt = conn
        .prepare("SELECT video_id, fingerprint FROM audio_fingerprint")
        .context("prepare audio_fingerprint SELECT")?;
    let mut rows = stmt
        .query([])
        .context("execute audio_fingerprint SELECT")?;
    while let Some(row) = rows.next().context("iterate audio_fingerprint rows")? {
        let vid: String = row.get(0).context("read video_id")?;
        let fingerprint: Option<Vec<u8>> = row.get(1).context("read fingerprint")?;
        if let Some(bytes) = fingerprint {
            if !bytes.is_empty() {
                out.insert(vid, bytes);
            }
        }
    }
    Ok(out)
}

/// Object-form transcript wrapper used by the production ASR writer.
///
/// The spec 013/017 `services/asr.py::transcribe` (line 671) writes the
/// caption JSON as `{video_id, source, language, duration, segments:
/// [{start, end, text, ...}]}`. The Rust loader treats this wrapper as
/// a fallback parse path so the `Vec<CaptionSegment>` top-level form
/// (used by integration fixtures + the spec 013 design sketch) keeps
/// working unchanged.
#[derive(Debug, Deserialize)]
struct TranscriptDocument {
    segments: Vec<CaptionSegment>,
}

/// Best-effort caption JSON loader, keyed by video_id.
///
/// Looks for `<db_dir>/transcripts/<video_id>.json` first and then
/// `<db_dir>/../transcripts/<video_id>.json`, mirroring the spec
/// 013/017 ingestion layout under `02_analyze/transcripts/`. Files
/// that are missing or fail to parse simply contribute no entry to
/// the returned map — tier 2 will treat them as a missing caption
/// signal (FP-only blend, or zero blend if the fingerprint is also
/// absent).
fn load_captions_for_pool(
    db_path: &Path,
    video_ids: &[String],
) -> HashMap<String, Vec<CaptionSegment>> {
    let mut out: HashMap<String, Vec<CaptionSegment>> = HashMap::new();
    let parent = match db_path.parent() {
        Some(p) => p,
        None => return out,
    };
    for vid in video_ids {
        let mut candidates: Vec<PathBuf> = Vec::with_capacity(2);
        candidates.push(parent.join("transcripts").join(format!("{vid}.json")));
        if let Some(grandparent) = parent.parent() {
            candidates.push(grandparent.join("transcripts").join(format!("{vid}.json")));
        }
        for candidate in &candidates {
            if !candidate.exists() {
                continue;
            }
            let raw = match std::fs::read_to_string(candidate) {
                Ok(s) => s,
                Err(_) => continue,
            };
            // Boundary rule (Constitution §3.2.1): this is filesystem
            // I/O, so a missing file is silent (handled by `.exists()`
            // above) but a present-but-malformed file gets an explicit
            // stderr warning. Without it an operator with a corrupt
            // transcript would see a silently smaller candidate set
            // and have no breadcrumb to investigate.
            // Spec 023 closure carry-over: caption JSON ships in two
            // shapes — the legacy ``Vec<CaptionSegment>`` top-level array
            // (integration fixtures + spec 013 design sketch) AND the
            // production ASR writer's object form ``{video_id, segments:
            // [...]}`` (``services/asr.py::transcribe`` line 671). Try
            // the array form first (cheaper), then fall back to the
            // object form so operators with v013/v017-era transcripts
            // don't see silent caption misses.
            let parsed_result = serde_json::from_str::<Vec<CaptionSegment>>(&raw)
                .or_else(|_| {
                    serde_json::from_str::<TranscriptDocument>(&raw)
                        .map(|doc| doc.segments)
                });
            match parsed_result {
                Ok(parsed) => {
                    out.insert(vid.clone(), parsed);
                    break;
                }
                Err(err) => {
                    eprintln!(
                        "[tube-scout-worker] WARN: failed to parse captions for {vid} at {}: {err}",
                        candidate.display()
                    );
                }
            }
        }
    }
    out
}

/// Adapt the tier-2 `SpanInfo` slice into the `MatchSpanRow` boundary
/// shape consumed by `tube_scout_core::db::insert_match_spans`.
///
/// The tier-2 struct carries a `token_count` field used for downstream
/// scoring; the `match_spans` table does not store it (the v7 schema
/// only persists the 4 time fields + the length + the two boolean
/// flags + the optional text sample). Conversion here keeps the boundary
/// surface narrow per data-model.md §2.
fn match_spans_from_tier2(spans: &[SpanInfo]) -> Vec<MatchSpanRow> {
    spans
        .iter()
        .map(|s| MatchSpanRow {
            start_a_seconds: s.start_a,
            end_a_seconds: s.end_a,
            start_b_seconds: s.start_b,
            end_b_seconds: s.end_b,
        })
        .collect()
}

/// Enumerate videos that lack *both* a fingerprint and captions.
///
/// Reported on the `phase=done` summary so the orchestrator can audit
/// which entries were silently dropped by the OR-signal cull in tier 1.
fn videos_missing_all_signals(
    video_ids: &[String],
    fingerprints: &HashMap<String, Vec<u8>>,
    captions: &HashMap<String, Vec<CaptionSegment>>,
) -> Vec<String> {
    let fp_keys: HashSet<&str> = fingerprints.keys().map(|s| s.as_str()).collect();
    let cap_keys: HashSet<&str> = captions.keys().map(|s| s.as_str()).collect();
    video_ids
        .iter()
        .filter(|vid| {
            !fp_keys.contains(vid.as_str()) && !cap_keys.contains(vid.as_str())
        })
        .cloned()
        .collect()
}
