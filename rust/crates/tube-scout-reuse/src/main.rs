//! `tube-scout-worker` — Rust analysis worker entry point.
//!
//! Parses the orchestrator-facing CLI surface defined in
//! `specs/019-reuse-rust-worker/contracts/worker-protocol.md §2` and enforces
//! the boundary contract for argument validation (exit code `2` on any user
//! input error, mirroring clap's usage-error convention).
//!
//! T031 scope: clap parsing + semantic boundary checks. The downstream
//! orchestration (run resolution, candidate generation, tier evaluation,
//! checkpoint loop) is wired in by T042 and T067; this binary currently
//! exits `0` on a fully-validated argument set.

use clap::Parser;
use std::path::PathBuf;
use std::process::ExitCode;

/// `--version` string used by the Python orchestrator to verify that the
/// worker binary matches the SQLite schema version it expects before
/// spawning a long-running analysis (worker-protocol.md §10).
const VERSION: &str = concat!(env!("CARGO_PKG_VERSION"), " (sqlite-schema v5)");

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
    #[arg(long, default_value_t = 1024)]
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

    // T031 stops here. T042 will replace this success path with the
    // orchestration entry point.
    ExitCode::SUCCESS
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
