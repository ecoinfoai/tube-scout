//! Tier 1 candidate filter — RED stub for T035 / T040.
//!
//! Tier 1 evaluates every video pair emitted by [`crate::pair_iter`] and
//! retains those that pass *either* of the two cheap signals (research.md
//! §"tier-1 cull"):
//!
//! 1. **Caption cosine similarity** ≥ `cosine_threshold`, computed via
//!    ndarray-linalg openblas GEMM on the spec 011 embeddings matrix.
//! 2. **Chromaprint hamming distance** ≤ `fp_distance_threshold`, computed
//!    via byte-wise XOR + popcount on the spec 013 audio fingerprints.
//!
//! Per FR-015 / FR-016 every pair MUST be evaluated — no ANN, no candidate
//! culling. SC-005 enforces this with the regression test in
//! `tests/tier1_exhaustive.rs`.
//!
//! # Current state
//!
//! Only the public surface is in place; [`run`] panics with
//! `unimplemented!()` so the RED tier1 tests fail attributably. T040 will
//! replace the body with the real cosine GEMM + hamming distance loop
//! parallelized over rayon, calling `on_pair` exactly once per pair
//! consumed from `pair_iter`.

use std::collections::HashMap;

use anyhow::Result;

use tube_scout_core::parquet_io::EmbeddingsMatrix;
use tube_scout_core::types::Pair;

/// Run tier-1 filtering over `pair_iter`, returning the subset of pairs
/// that pass the cosine-or-hamming threshold.
///
/// # Arguments
///
/// * `pair_iter` — deterministic pair source from [`crate::pair_iter`].
/// * `embeddings` — spec 011 caption embedding matrix; the cosine signal
///   is computed against the rows whose `video_ids[i]` match a pair's
///   `a` / `b`.
/// * `fingerprints` — `video_id -> chromaprint bytes` map; the hamming
///   signal is computed against the byte vector for each pair side.
///   Videos with no entry have no hamming signal and must pass tier-1
///   solely via cosine (or fail).
/// * `cosine_threshold` — pass cutoff, expected in `[0.0, 1.0]` (see
///   `worker-protocol.md §2`).
/// * `fp_distance_threshold` — pass cutoff, expected `≥ 0`.
/// * `on_pair` — callback invoked once per pair pulled from
///   `pair_iter`, before pass/fail evaluation. The SC-005 regression
///   test in `tests/tier1_exhaustive.rs` uses this hook to count
///   evaluations and assert exhaustive coverage. `Sync + Send` is
///   required because T040 will run the pair loop under rayon.
///
/// # Returns
///
/// A `Vec<Pair>` containing the pairs that passed tier 1. Order matches
/// the pair_iter source order (rayon will collect into a stable
/// per-pair-index buffer).
///
/// # Errors
///
/// Propagates I/O or numerical errors from the cosine GEMM. The RED stub
/// never returns `Ok` — it panics first.
#[allow(unused_variables)]
pub fn run<I, F>(
    pair_iter: I,
    embeddings: &EmbeddingsMatrix,
    fingerprints: &HashMap<String, Vec<u8>>,
    cosine_threshold: f64,
    fp_distance_threshold: i64,
    on_pair: F,
) -> Result<Vec<Pair>>
where
    I: IntoIterator<Item = Pair>,
    F: Fn(&Pair) + Sync + Send,
{
    unimplemented!("T040 will implement tier1::run (cosine GEMM + chromaprint hamming, FR-015/FR-016 exhaustive)");
}
