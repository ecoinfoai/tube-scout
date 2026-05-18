//! SC-005 regression — exhaustive tier-1 coverage.
//!
//! Pins the *non-negotiable* exhaustive-evaluation principle from
//! `specs/019-reuse-rust-worker/spec.md`:
//!
//! - **FR-015**: "후보의 일부가 누락될 수 있는 검색 기법 (Approximate
//!   Nearest Neighbor 등) 을 1 차 후보 평가에 사용하지 않는다. 모든 영상
//!   쌍이 1 차 평가를 받아야 한다."
//! - **FR-016**: "전수 평가가 자동 회귀 테스트로 검증되며, 사양에 명시되지
//!   않은 새로운 후보 축소 기법이 도입되면 회귀가 실패한다."
//! - **SC-005**: "학과 풀 안의 모든 가능한 영상 쌍 (i, j), i < j 가 1 차
//!   후보 평가를 받았음을 자동 회귀 테스트가 100 % 보장한다 (전수 원칙)."
//!
//! The test feeds N = 100 synthetic videos into the full-mode pair
//! iterator, runs `tier1::run` with an injected counting callback, and
//! asserts the callback was invoked exactly `N * (N - 1) / 2 = 4950`
//! times. Any future tier-1 optimization that introduces ANN, hash-prefix
//! bucketing, or any other candidate-pruning step will drop the counter
//! below 4950 and trip this regression.
//!
//! # Current state (T035 RED)
//!
//! `tube_scout_reuse::pair_iter::PairIterator::new_full` and
//! `tube_scout_reuse::tier1::run` are both `unimplemented!()` stubs at the
//! moment, so this test fails by panic. T038 fills in `pair_iter`; T040
//! fills in `tier1`. Once both land the panic is replaced by the
//! attributable assertion: `assert_eq!(count, 4950)`.

use std::collections::HashMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use ndarray::Array2;

use tube_scout_core::parquet_io::EmbeddingsMatrix;
use tube_scout_core::types::Pair;
use tube_scout_reuse::pair_iter::PairIterator;
use tube_scout_reuse::tier1;

/// Population size used by the regression test. Chosen large enough that
/// any naive pair-pruning bug (e.g. only-self, neighbor-only) lands at a
/// count that is *not* `100 * 99 / 2 == 4950`, so the assertion message
/// makes the failure mode legible.
const N: usize = 100;

/// Build the deterministic synthetic video id list `v000 .. v099`.
fn synthetic_video_ids() -> Vec<String> {
    (0..N).map(|i| format!("v{:03}", i)).collect()
}

/// Build an `EmbeddingsMatrix` whose rows are pairwise *orthogonal-ish*
/// in 8-dim space — each row has a single unit value at column `i % 8`
/// and zeros elsewhere. This guarantees no pair can pass a reasonable
/// cosine threshold by accident; the SC-005 contract is about evaluation
/// *coverage*, not detection, so the matrix only needs to be present and
/// have one row per video id in matching order.
fn synthetic_embeddings(video_ids: &[String]) -> EmbeddingsMatrix {
    let dim = 8usize;
    let mut matrix = Array2::<f32>::zeros((video_ids.len(), dim));
    for (row, _id) in video_ids.iter().enumerate() {
        matrix[[row, row % dim]] = 1.0;
    }
    EmbeddingsMatrix {
        video_ids: video_ids.to_vec(),
        matrix,
    }
}

/// SC-005 regression: every pair (i, j) with i < j must be tier-1
/// evaluated. With N = 100 the exhaustive count is 4950.
///
/// FR-015 forbids ANN / candidate culling; FR-016 makes this regression
/// the enforcement mechanism — any pruning optimization shipped without
/// a spec amendment will fail this test.
///
/// # RED expectation
///
/// Until T038 / T040 land, this test panics inside
/// `PairIterator::new_full` (the first `unimplemented!()` it reaches).
/// Both panic and `assert_eq!` failure are acceptable RED signals; the
/// transition to GREEN replaces the panic with the assertion and the
/// assertion with `count == 4950`.
#[test]
fn test_tier1_evaluates_every_pair_exhaustively_sc005() {
    let video_ids = synthetic_video_ids();
    let embeddings = synthetic_embeddings(&video_ids);
    // No fingerprints — every pair must rely solely on the cosine path
    // for pass/fail. SC-005 only counts *evaluations*; the on_pair hook
    // is invoked regardless of pass/fail, so the empty fingerprint map
    // is deliberate.
    let fingerprints: HashMap<String, Vec<u8>> = HashMap::new();

    // Counter incremented exactly once per pair the tier-1 loop pulls
    // from `pair_iter`. `AtomicUsize` is the canonical pattern for a
    // rayon-parallel pair loop (T040 will parallelize via rayon, so the
    // callback bound is `Fn + Sync + Send`, not `FnMut`).
    let counter = Arc::new(AtomicUsize::new(0));
    // Witness vector for the uniqueness assertion. A `Mutex` is the
    // simplest way to satisfy the `Fn + Sync + Send` callback bound
    // while still collecting visited pairs.
    let visited: Arc<Mutex<Vec<Pair>>> = Arc::new(Mutex::new(Vec::with_capacity(
        N * (N - 1) / 2,
    )));

    let counter_clone = Arc::clone(&counter);
    let visited_clone = Arc::clone(&visited);
    let on_pair = move |pair: &Pair| {
        counter_clone.fetch_add(1, Ordering::Relaxed);
        visited_clone
            .lock()
            .expect("visited mutex poisoned")
            .push(pair.clone());
    };

    let pair_iter = PairIterator::new_full(&video_ids);

    // Thresholds chosen so no pair can pass (cosine path requires
    // ≥ 0.55 per research.md; orthogonal rows give 0.0). SC-005 is
    // about evaluation *count*, not detection — the chosen thresholds
    // simply remove a confounder.
    let evaluations = tier1::run(
        pair_iter,
        &embeddings,
        &fingerprints,
        0.55,
        50,
        on_pair,
    )
    .expect("tier1::run should not error on a clean synthetic input set");

    let observed = counter.load(Ordering::Relaxed);
    let expected = N * (N - 1) / 2;
    assert_eq!(
        observed, expected,
        "SC-005 regression (FR-015 / FR-016): tier1 must evaluate every \
         pair (i, j) with i < j. Expected {} evaluations for N = {} \
         videos, but only {} pairs reached the on_pair callback. Any \
         pruning optimization in tier1 violates the exhaustive-coverage \
         principle and must be reverted or accompanied by a spec amendment.",
        expected, N, observed,
    );

    // FR-015 also requires that every evaluated pair is *persistable*:
    // data-model.md §"Comparison Result" specifies that tier1-failing
    // pairs land with `confidence = NULL`, which is only observable if
    // the row exists. The worker INSERTs one row per element of the
    // returned `Vec<Tier1Evaluation>`, so the vector length is the
    // direct upstream of the SC-005 invariant in the SQLite layer.
    assert_eq!(
        evaluations.len(),
        expected,
        "SC-005 regression (FR-015): tier1::run must return one \
         Tier1Evaluation per pair (passing AND failing), not only the \
         passing subset. Expected {} evaluations, got {}. Persisting \
         only passing pairs would hide tier1-failing pairs from \
         comparison_results and violate data-model.md §'Comparison \
         Result'.",
        expected,
        evaluations.len(),
    );

    // FR-015 also implies *no duplication*: the same pair must not be
    // counted twice as a workaround for missing coverage. Assert that
    // the visited set is exactly the evaluated set, and that every pair
    // satisfies the canonical `a < b` invariant from
    // `tube_scout_core::types::Pair`.
    let visited_final = visited.lock().expect("visited mutex poisoned").clone();
    assert_eq!(
        visited_final.len(),
        expected,
        "SC-005 regression: visited pair vector length ({}) disagrees \
         with the atomic counter ({})",
        visited_final.len(),
        observed,
    );
    for pair in &visited_final {
        assert!(
            pair.a < pair.b,
            "SC-005 regression: pair violates a < b canonicalization \
             (worker-protocol.md §7): a = {:?}, b = {:?}",
            pair.a, pair.b,
        );
    }
    let mut unique_check: Vec<(String, String)> = visited_final
        .iter()
        .map(|p| (p.a.clone(), p.b.clone()))
        .collect();
    unique_check.sort();
    unique_check.dedup();
    assert_eq!(
        unique_check.len(),
        expected,
        "SC-005 regression: tier1 visited the same pair more than once \
         ({} unique pairs out of {} evaluations). Duplicate evaluation \
         is just as much a violation of the exhaustive principle as \
         under-evaluation.",
        unique_check.len(),
        observed,
    );
}
