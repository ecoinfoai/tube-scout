//! Tier 1 candidate filter — cosine GEMM + chromaprint hamming.
//!
//! Tier 1 evaluates every video pair emitted by [`crate::pair_iter`] and
//! retains those that pass *either* of the two cheap signals
//! (research.md §"tier-1 cull"):
//!
//! 1. **Caption cosine similarity** ≥ `cosine_threshold`, computed by
//!    pre-normalising each embedding row to unit length and reading
//!    `M[row(a)][row(b)]` from the cached NxN dot-product matrix.
//! 2. **Chromaprint hamming distance** ≤ `fp_distance_threshold`,
//!    computed via byte-wise XOR + popcount on the spec 013 audio
//!    fingerprints.
//!
//! Pair passes tier 1 iff `cosine ≥ cosine_threshold OR hamming ≤
//! fp_distance_threshold` (research.md §7). The OR (not AND) is
//! deliberate — either signal alone is sufficient evidence to promote
//! the pair to tier 2.
//!
//! Per FR-015 / FR-016 every pair MUST be evaluated — no ANN, no
//! candidate culling. SC-005 enforces this with the regression test in
//! `tests/tier1_exhaustive.rs`, which counts `on_pair` invocations.

use std::collections::HashMap;

use anyhow::Result;
use ndarray::Array2;
use rayon::prelude::*;

use tube_scout_core::parquet_io::{ChunkedEmbeddings, EmbeddingsMatrix};
use tube_scout_core::types::Pair;

/// Hamming distance between two byte slices.
///
/// Counts the number of differing bits between corresponding bytes via
/// XOR + popcount. When the slices differ in length, the trailing bytes
/// of the longer slice are counted as full mismatches (8 bits each) —
/// chromaprint fingerprints are variable-length by design, and a longer
/// fingerprint vs a shorter one represents additional unmatched audio
/// content.
///
/// Args:
///     a: First byte slice.
///     b: Second byte slice.
///
/// Returns:
///     The hamming distance as an `i64` (matching the threshold type).
fn hamming(a: &[u8], b: &[u8]) -> i64 {
    let len = a.len().min(b.len());
    let mut dist: i64 = 0;
    for i in 0..len {
        dist += (a[i] ^ b[i]).count_ones() as i64;
    }
    let extra = a.len().abs_diff(b.len());
    dist += (extra * 8) as i64;
    dist
}

/// L2-normalise each row of `matrix` in place to unit length.
///
/// Rows whose L2 norm is zero (or numerically negligible) are left as
/// all-zero rows; dot-products against such rows naturally yield 0.0,
/// which fails any positive cosine threshold without raising.
fn normalise_rows_in_place(matrix: &mut Array2<f32>) {
    for mut row in matrix.rows_mut() {
        let norm_sq: f32 = row.iter().map(|v| v * v).sum();
        let norm = norm_sq.sqrt();
        if norm > 0.0 {
            row.mapv_inplace(|v| v / norm);
        }
    }
}

/// Per-pair tier-1 evaluation record, emitted for *every* pair pulled
/// from `pair_iter` regardless of pass/fail outcome.
///
/// FR-015 / SC-005 / data-model.md §"Comparison Result" all require that
/// every pair the worker evaluates is persisted into `comparison_results`
/// — tier1-failing pairs land with `tier2_evidence_score = NULL` and
/// `confidence = NULL`, which is only observable if the row was actually
/// INSERTed. This struct is the wire between tier 1 and the main.rs
/// orchestration loop that performs those INSERTs.
///
/// Fields:
///     pair: The canonical `(a, b)` pair (`a < b`) that was evaluated.
///     cosine_score: `Some(score)` if both endpoints had embedding rows,
///         else `None` (no cosine signal available).
///     fp_hamming: `Some(distance)` if both endpoints had chromaprint
///         bytes, else `None` (no fingerprint signal available).
///     passed: `true` iff at least one signal was present AND passed its
///         threshold (cosine ≥ cosine_threshold OR hamming ≤
///         fp_distance_threshold). A pair with both signals missing
///         falls through as `passed = false`.
#[derive(Debug, Clone)]
pub struct Tier1Evaluation {
    pub pair: Pair,
    pub cosine_score: Option<f32>,
    pub fp_hamming: Option<i64>,
    pub passed: bool,
}

/// Run tier-1 evaluation over `pair_iter`, returning one
/// [`Tier1Evaluation`] per pair (passing AND failing alike).
///
/// # Arguments
///
/// * `pair_iter` — deterministic pair source from [`crate::pair_iter`].
/// * `embeddings` — spec 011 caption embedding matrix; the cosine
///   signal is computed against the rows whose `video_ids[i]` match a
///   pair's `a` / `b`. Videos with no row in the matrix have no cosine
///   signal and must pass tier-1 solely via hamming (or fail).
/// * `fingerprints` — `video_id -> chromaprint bytes` map; the hamming
///   signal is computed against the byte vector for each pair side.
///   Videos with no entry have no hamming signal and must pass tier-1
///   solely via cosine (or fail). When both signals are unavailable for
///   a pair, the pair fails tier 1.
/// * `cosine_threshold` — pass cutoff, expected in `[0.0, 1.0]` (see
///   `worker-protocol.md §2`).
/// * `fp_distance_threshold` — pass cutoff, expected `≥ 0`.
/// * `on_pair` — callback invoked once per pair pulled from
///   `pair_iter`, *before* pass/fail evaluation. The SC-005 regression
///   test in `tests/tier1_exhaustive.rs` uses this hook to count
///   evaluations and assert exhaustive coverage. `Sync + Send` is
///   required because the pair loop runs under rayon.
///
/// # Returns
///
/// A `Vec<Tier1Evaluation>` of length `N * (N - 1) / 2`, in
/// `pair_iter` source order (rayon's `collect()` preserves source order
/// when the closure is deterministic). Callers filter by
/// `evaluation.passed` to recover the tier-2 candidate subset; the full
/// vector is required so that main.rs can INSERT one
/// `comparison_results` row per evaluated pair (FR-015, data-model.md
/// §"Comparison Result" — `confidence = NULL` means "tier1 통과 못함 =
/// tier2 미수행", which is only observable if the row is persisted).
///
/// # Errors
///
/// Currently never returns `Err`; the return type is kept as
/// `Result<Vec<Tier1Evaluation>>` so that T042 can surface I/O or
/// numerical errors from cosine GEMM without a breaking-change refactor.
pub fn run<I, F>(
    pair_iter: I,
    embeddings: &EmbeddingsMatrix,
    fingerprints: &HashMap<String, Vec<u8>>,
    cosine_threshold: f64,
    fp_distance_threshold: i64,
    on_pair: F,
) -> Result<Vec<Tier1Evaluation>>
where
    I: IntoIterator<Item = Pair>,
    F: Fn(&Pair) + Sync + Send,
{
    // Build the video_id -> row_index lookup once. O(N) construction,
    // O(1) per-pair lookup. Pairs whose endpoints are absent from the
    // map have no cosine signal.
    let mut row_of: HashMap<&str, usize> = HashMap::with_capacity(embeddings.video_ids.len());
    for (idx, vid) in embeddings.video_ids.iter().enumerate() {
        row_of.insert(vid.as_str(), idx);
    }

    // Pre-normalise rows and compute the NxN cosine matrix once via
    // `Array2::dot`. After row normalisation `M[i, j] == cosine(i, j)`.
    // For N=2400 this is ~23 MB of f32 — well within budget.
    let mut normalised = embeddings.matrix.clone();
    normalise_rows_in_place(&mut normalised);
    let cosine_matrix: Array2<f32> = normalised.dot(&normalised.t());

    // Collect into Vec so rayon can index-parallelise without a lazy
    // iterator. Source order is preserved by `par_iter().collect()`
    // when the closure is pure — the runtime guarantees output index
    // alignment with input index.
    let pairs: Vec<Pair> = pair_iter.into_iter().collect();

    let cosine_threshold_f32 = cosine_threshold as f32;

    let evaluations: Vec<Tier1Evaluation> = pairs
        .par_iter()
        .map(|pair| {
            // SC-005 NON-NEGOTIABLE: fire on_pair exactly once per
            // pair, BEFORE the pass/fail decision. Any early-return
            // before this call would silently break FR-015 / FR-016.
            on_pair(pair);

            let row_a = row_of.get(pair.a.as_str()).copied();
            let row_b = row_of.get(pair.b.as_str()).copied();
            let cosine_signal: Option<f32> = match (row_a, row_b) {
                (Some(ra), Some(rb)) => Some(cosine_matrix[[ra, rb]]),
                _ => None,
            };

            let fp_a = fingerprints.get(pair.a.as_str());
            let fp_b = fingerprints.get(pair.b.as_str());
            let hamming_signal: Option<i64> = match (fp_a, fp_b) {
                (Some(a), Some(b)) => Some(hamming(a, b)),
                _ => None,
            };

            let cosine_pass = cosine_signal
                .map(|c| c >= cosine_threshold_f32)
                .unwrap_or(false);
            let hamming_pass = hamming_signal
                .map(|h| h <= fp_distance_threshold)
                .unwrap_or(false);

            // If both signals are missing the pair cannot be evaluated
            // and falls through as `passed = false`. T042 owns the
            // warning emit via the progress channel; tier1 itself only
            // records the verdict.
            Tier1Evaluation {
                pair: pair.clone(),
                cosine_score: cosine_signal,
                fp_hamming: hamming_signal,
                passed: cosine_pass || hamming_pass,
            }
        })
        .collect();

    Ok(evaluations)
}

/// Spec 023 R-1 / FR-A-6: chunked tier 1 cosine GEMM.
///
/// Differs from the spec 011 [`run`] in that the embedding pool is now
/// `(video_id, chunk_index, vector)` multi-row — per pair we max-pool
/// cosine across the `|chunks_a| × |chunks_b|` cell grid.
///
/// Implementation strategy:
///   1. Pre-normalise the chunk matrix row-wise (L2 unit length).
///   2. For each pair, look up `(start_a, end_a)` / `(start_b, end_b)`
///      row ranges into the normalised matrix. Compute the cell-wise
///      cosine between every chunk of A and every chunk of B and emit
///      the max (clamped at 0.0).
///   3. Pairs whose endpoint lacks any chunk row carry `cosine_score =
///      None` — the OR signal logic from [`run`] is preserved.
///
/// The function returns one [`Tier1Evaluation`] per pair (passing AND
/// failing alike) so FR-015 / SC-005 stay green.
///
/// # Arguments
///
/// * `pair_iter` — canonical pair iterator.
/// * `chunked` — chunked embeddings pool (R-1 schema).
/// * `fingerprints` — `video_id -> chromaprint bytes` lookup.
/// * `cosine_threshold` — `[0.0, 1.0]` tier-1 pass cutoff.
/// * `fp_distance_threshold` — `>= 0` hamming pass cutoff.
/// * `on_pair` — pair-visit callback (SC-005 contract).
pub fn run_chunked<I, F>(
    pair_iter: I,
    chunked: &ChunkedEmbeddings,
    fingerprints: &HashMap<String, Vec<u8>>,
    cosine_threshold: f64,
    fp_distance_threshold: i64,
    on_pair: F,
) -> Result<Vec<Tier1Evaluation>>
where
    I: IntoIterator<Item = Pair>,
    F: Fn(&Pair) + Sync + Send,
{
    // Pre-normalise every chunk row to unit length so `dot(a, b)` reads
    // cosine directly. This is the chunked analogue of the flat
    // EmbeddingsMatrix preprocessing in [`run`].
    let mut normalised = chunked.matrix.clone();
    normalise_rows_in_place(&mut normalised);

    let pairs: Vec<Pair> = pair_iter.into_iter().collect();
    let cosine_threshold_f32 = cosine_threshold as f32;

    let evaluations: Vec<Tier1Evaluation> = pairs
        .par_iter()
        .map(|pair| {
            // SC-005 invariant — fire on_pair exactly once per pair,
            // BEFORE any early return.
            on_pair(pair);

            let range_a = chunked.range_for(pair.a.as_str());
            let range_b = chunked.range_for(pair.b.as_str());

            let cosine_signal: Option<f32> = match (range_a, range_b) {
                (Some((sa, ea)), Some((sb, eb))) if sa < ea && sb < eb => {
                    let mut max_cos = f32::NEG_INFINITY;
                    for i in sa..ea {
                        let va = normalised.row(i);
                        for j in sb..eb {
                            let vb = normalised.row(j);
                            // dot of two unit-length vectors == cosine.
                            let cos: f32 = va.iter().zip(vb.iter())
                                .map(|(x, y)| x * y)
                                .sum();
                            if cos > max_cos {
                                max_cos = cos;
                            }
                        }
                    }
                    // Clamp negative cosines to 0 (matches the flat-path
                    // contract — the report surface never displays
                    // negative cosine).
                    Some(max_cos.max(0.0))
                }
                _ => None,
            };

            let fp_a = fingerprints.get(pair.a.as_str());
            let fp_b = fingerprints.get(pair.b.as_str());
            let hamming_signal: Option<i64> = match (fp_a, fp_b) {
                (Some(a), Some(b)) => Some(hamming(a, b)),
                _ => None,
            };

            let cosine_pass = cosine_signal
                .map(|c| c >= cosine_threshold_f32)
                .unwrap_or(false);
            let hamming_pass = hamming_signal
                .map(|h| h <= fp_distance_threshold)
                .unwrap_or(false);

            Tier1Evaluation {
                pair: pair.clone(),
                cosine_score: cosine_signal,
                fp_hamming: hamming_signal,
                passed: cosine_pass || hamming_pass,
            }
        })
        .collect();

    Ok(evaluations)
}

#[cfg(test)]
mod tests {
    //! Unit tests pinning the tier-1 contract:
    //!
    //! 1. Identical inputs (cosine=1.0, hamming=0) pass.
    //! 2. Cosine-only path: high cosine + distant fingerprint still passes (OR).
    //! 3. Hamming-only path: low cosine + identical fingerprint still passes (OR).
    //! 4. Both signals below threshold → fail.
    //! 5. `on_pair` fires exactly once per pair (SC-005 mini-version).
    //! 6. Missing fingerprint side → cosine-only fallback.
    //! 7. Missing embedding row → hamming-only fallback.
    //! 8. Output preserves `pair_iter` source order.

    use super::*;
    use ndarray::Array2;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Arc;

    /// Build an EmbeddingsMatrix from rows of equal length.
    fn embeddings_from_rows(rows: &[(&str, Vec<f32>)]) -> EmbeddingsMatrix {
        let n = rows.len();
        let dim = rows.first().map(|(_, v)| v.len()).unwrap_or(0);
        let mut flat: Vec<f32> = Vec::with_capacity(n * dim);
        let mut ids: Vec<String> = Vec::with_capacity(n);
        for (id, v) in rows {
            assert_eq!(v.len(), dim, "row length mismatch in test fixture");
            ids.push((*id).to_string());
            flat.extend(v.iter().copied());
        }
        let matrix = Array2::from_shape_vec((n, dim), flat).expect("test fixture shape");
        EmbeddingsMatrix {
            video_ids: ids,
            matrix,
        }
    }

    #[test]
    fn test_tier1_passes_pair_with_identical_embeddings_and_fingerprints() {
        let embeddings = embeddings_from_rows(&[
            ("vid_a", vec![1.0, 0.0, 0.0, 0.0]),
            ("vid_b", vec![1.0, 0.0, 0.0, 0.0]),
        ]);
        let mut fingerprints: HashMap<String, Vec<u8>> = HashMap::new();
        fingerprints.insert("vid_a".to_string(), vec![0xAA, 0xBB, 0xCC, 0xDD]);
        fingerprints.insert("vid_b".to_string(), vec![0xAA, 0xBB, 0xCC, 0xDD]);

        let pairs = vec![Pair::new("vid_a".to_string(), "vid_b".to_string())];
        let evaluations =
            run(pairs, &embeddings, &fingerprints, 0.55, 50, |_| {}).expect("tier1 must not err");
        assert_eq!(evaluations.len(), 1, "tier1 must emit one evaluation per pair");
        let eval = &evaluations[0];
        assert!(eval.passed, "identical pair should pass tier1");
        assert_eq!(eval.pair.a, "vid_a");
        assert_eq!(eval.pair.b, "vid_b");
    }

    #[test]
    fn test_tier1_passes_pair_via_cosine_only_when_fingerprint_distant() {
        let embeddings = embeddings_from_rows(&[
            ("vid_a", vec![1.0, 0.0]),
            ("vid_b", vec![1.0, 0.0]),
        ]);
        let mut fingerprints: HashMap<String, Vec<u8>> = HashMap::new();
        // 8 bytes of all 0xFF vs all 0x00 = 64 bits differ; above the
        // 50 threshold, so hamming alone would NOT pass.
        fingerprints.insert("vid_a".to_string(), vec![0x00; 8]);
        fingerprints.insert("vid_b".to_string(), vec![0xFF; 8]);

        let pairs = vec![Pair::new("vid_a".to_string(), "vid_b".to_string())];
        let evaluations = run(pairs, &embeddings, &fingerprints, 0.55, 50, |_| {})
            .expect("tier1 must not err");
        assert_eq!(evaluations.len(), 1, "tier1 must emit one evaluation per pair");
        assert!(evaluations[0].passed, "cosine-only OR path should pass tier1");
    }

    #[test]
    fn test_tier1_passes_pair_via_hamming_only_when_cosine_low() {
        let embeddings = embeddings_from_rows(&[
            ("vid_a", vec![1.0, 0.0]),
            ("vid_b", vec![0.0, 1.0]),
        ]);
        let mut fingerprints: HashMap<String, Vec<u8>> = HashMap::new();
        // Identical fingerprints → hamming 0 → ≤ 50.
        fingerprints.insert("vid_a".to_string(), vec![0xAB, 0xCD, 0xEF, 0x01]);
        fingerprints.insert("vid_b".to_string(), vec![0xAB, 0xCD, 0xEF, 0x01]);

        let pairs = vec![Pair::new("vid_a".to_string(), "vid_b".to_string())];
        let evaluations = run(pairs, &embeddings, &fingerprints, 0.55, 50, |_| {})
            .expect("tier1 must not err");
        assert_eq!(evaluations.len(), 1, "tier1 must emit one evaluation per pair");
        assert!(evaluations[0].passed, "hamming-only OR path should pass tier1");
    }

    #[test]
    fn test_tier1_fails_pair_when_both_signals_below_threshold() {
        // Orthogonal embeddings → cosine 0.0 < 0.55.
        let embeddings = embeddings_from_rows(&[
            ("vid_a", vec![1.0, 0.0]),
            ("vid_b", vec![0.0, 1.0]),
        ]);
        let mut fingerprints: HashMap<String, Vec<u8>> = HashMap::new();
        // 8 bytes of 0x00 vs 0xFF → 64 bits differ > 50.
        fingerprints.insert("vid_a".to_string(), vec![0x00; 8]);
        fingerprints.insert("vid_b".to_string(), vec![0xFF; 8]);

        let pairs = vec![Pair::new("vid_a".to_string(), "vid_b".to_string())];
        let evaluations = run(pairs, &embeddings, &fingerprints, 0.55, 50, |_| {})
            .expect("tier1 must not err");
        // FR-015 / data-model.md "confidence = NULL = tier1 통과 못함":
        // every evaluated pair MUST be reported, including failures.
        assert_eq!(
            evaluations.len(),
            1,
            "tier1 must emit one evaluation per pair, even on failure"
        );
        assert!(
            !evaluations[0].passed,
            "both-signals-below-threshold pair must report passed=false"
        );
    }

    #[test]
    fn test_tier1_invokes_on_pair_exactly_once_per_pair() {
        // N=10 → C(10,2) = 45 pairs. The callback must fire 45 times,
        // regardless of pass/fail outcome. This is the SC-005 contract
        // in miniature; tests/tier1_exhaustive.rs runs the N=100
        // version end-to-end.
        let n = 10usize;
        let ids: Vec<String> = (0..n).map(|i| format!("v{:02}", i)).collect();
        let rows: Vec<(&str, Vec<f32>)> = ids
            .iter()
            .enumerate()
            .map(|(i, id)| {
                let mut row = vec![0.0_f32; 8];
                row[i % 8] = 1.0;
                (id.as_str(), row)
            })
            .collect();
        let embeddings = embeddings_from_rows(&rows);
        let fingerprints: HashMap<String, Vec<u8>> = HashMap::new();

        let pair_iter = crate::pair_iter::PairIterator::new_full(&ids);
        let counter = Arc::new(AtomicUsize::new(0));
        let counter_clone = Arc::clone(&counter);
        let on_pair = move |_pair: &Pair| {
            counter_clone.fetch_add(1, Ordering::Relaxed);
        };
        let evaluations = run(pair_iter, &embeddings, &fingerprints, 0.55, 50, on_pair)
            .expect("tier1 must not err");
        let observed = counter.load(Ordering::Relaxed);
        assert_eq!(observed, 45, "expected 45 evaluations, got {}", observed);
        // FR-015 mirror: the returned Vec must also hold one row per
        // evaluated pair (the SC-005 invariant is observable both via
        // the callback count and via the persistable evaluation list).
        assert_eq!(
            evaluations.len(),
            45,
            "tier1 must return one evaluation per pair (FR-015)"
        );
    }

    #[test]
    fn test_tier1_falls_back_to_cosine_when_fingerprint_missing() {
        let embeddings = embeddings_from_rows(&[
            ("vid_a", vec![1.0, 0.0]),
            ("vid_b", vec![1.0, 0.0]),
        ]);
        // Only one side has a fingerprint → hamming is unavailable.
        let mut fingerprints: HashMap<String, Vec<u8>> = HashMap::new();
        fingerprints.insert("vid_a".to_string(), vec![0xAA; 4]);

        let pairs = vec![Pair::new("vid_a".to_string(), "vid_b".to_string())];
        let evaluations = run(pairs, &embeddings, &fingerprints, 0.55, 50, |_| {})
            .expect("tier1 must not err");
        assert_eq!(evaluations.len(), 1, "tier1 must emit one evaluation per pair");
        assert!(
            evaluations[0].passed,
            "cosine fallback should pass identical embeddings"
        );
    }

    #[test]
    fn test_tier1_falls_back_to_hamming_when_embedding_missing() {
        // Only vid_a has an embedding row → cosine unavailable for the
        // pair (vid_a, vid_b). Identical fingerprints carry the pair.
        let embeddings = embeddings_from_rows(&[("vid_a", vec![1.0, 0.0])]);
        let mut fingerprints: HashMap<String, Vec<u8>> = HashMap::new();
        fingerprints.insert("vid_a".to_string(), vec![0xAB, 0xCD, 0xEF, 0x01]);
        fingerprints.insert("vid_b".to_string(), vec![0xAB, 0xCD, 0xEF, 0x01]);

        let pairs = vec![Pair::new("vid_a".to_string(), "vid_b".to_string())];
        let evaluations = run(pairs, &embeddings, &fingerprints, 0.55, 50, |_| {})
            .expect("tier1 must not err");
        assert_eq!(evaluations.len(), 1, "tier1 must emit one evaluation per pair");
        assert!(
            evaluations[0].passed,
            "hamming fallback should pass identical fingerprints"
        );
    }

    #[test]
    fn test_tier1_orders_passing_pairs_by_pair_iter_source_order() {
        // Build 4 videos where every pair passes via identical
        // embeddings; verify the returned Vec follows pair_iter source
        // order (lex-tuple ascending after pair_iter's internal sort).
        let ids = vec![
            "v01".to_string(),
            "v02".to_string(),
            "v03".to_string(),
            "v04".to_string(),
        ];
        let rows: Vec<(&str, Vec<f32>)> = ids
            .iter()
            .map(|id| (id.as_str(), vec![1.0_f32, 0.0_f32]))
            .collect();
        let embeddings = embeddings_from_rows(&rows);
        let fingerprints: HashMap<String, Vec<u8>> = HashMap::new();

        let pair_iter = crate::pair_iter::PairIterator::new_full(&ids);
        let evaluations = run(pair_iter, &embeddings, &fingerprints, 0.55, 50, |_| {})
            .expect("tier1 must not err");
        let expected: Vec<(String, String)> = vec![
            ("v01".to_string(), "v02".to_string()),
            ("v01".to_string(), "v03".to_string()),
            ("v01".to_string(), "v04".to_string()),
            ("v02".to_string(), "v03".to_string()),
            ("v02".to_string(), "v04".to_string()),
            ("v03".to_string(), "v04".to_string()),
        ];
        let observed: Vec<(String, String)> = evaluations
            .iter()
            .map(|e| (e.pair.a.clone(), e.pair.b.clone()))
            .collect();
        assert_eq!(
            observed, expected,
            "tier1 output must preserve pair_iter source order"
        );
        assert!(
            evaluations.iter().all(|e| e.passed),
            "all pairs share identical embeddings — every evaluation must report passed=true"
        );
    }
}
