//! SC-007 / FR-019 regression — multicore utilisation in tier1.
//!
//! Pins the multicore-parallelism invariant from
//! `specs/019-reuse-rust-worker/spec.md`:
//!
//! - **FR-019**: "분석 워커 실행이 멀티코어 환경에서 단일 코어에 묶이지
//!   않고 활용 가능한 코어를 병렬로 사용한다."
//! - **SC-007**: "분석 워커가 표준 8 코어 운영 머신에서 평균 6 코어 이상을
//!   활용한다."
//!
//! The strategy: feed `N = 100` synthetic videos through `tier1::run`,
//! capture the `ThreadId` of every thread that executes the `on_pair`
//! callback, and assert on the cardinality of the observed thread set.
//! Because the callback bound is `Fn + Sync + Send` (see
//! `tier1.rs` doc-comment on `on_pair`), all rayon workers funnel
//! through it — the observed set is a faithful sample of the pool that
//! actually ran the workload.
//!
//! # RED → GREEN framing
//!
//! Tier 1 already uses `rayon::par_iter` as of T040, so on any
//! multi-core host these tests land **GREEN immediately**. T061 is
//! therefore a *regression guard*: if a future refactor accidentally
//! switches `par_iter` back to `iter` (e.g. while debugging
//! determinism), the SC-007 invariant trips here before reaching CI's
//! end-to-end run. Per FR-016's spirit, the spec-level invariant gets
//! its own automated checkpoint.
//!
//! # Portability
//!
//! Test 1 (the literal "≥ 6 threads on 8-core" check) is gated on
//! `rayon::current_num_threads() >= 8`; smaller hosts skip with a
//! diagnostic `eprintln!` rather than fail. Test 2 is the universal
//! regression guard (`> 1` thread observed) and runs on any pool with
//! at least 2 workers. Test 3 pins the rayon configuration — the pool
//! size must equal `rayon::current_num_threads()` (worker count, not
//! `1`).

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};
use std::thread::ThreadId;

use ndarray::Array2;

use tube_scout_core::parquet_io::EmbeddingsMatrix;
use tube_scout_core::types::Pair;
use tube_scout_reuse::pair_iter::PairIterator;
use tube_scout_reuse::tier1;

/// Population size — large enough that rayon has plenty of work units
/// to spread across the pool. N=100 yields 4950 pairs, several orders
/// of magnitude above the rayon work-stealing granularity, so under
/// healthy parallel scheduling all workers should see some work.
const N: usize = 100;

/// Deterministic synthetic video ids `v000 .. v099`.
fn synthetic_video_ids() -> Vec<String> {
    (0..N).map(|i| format!("v{:03}", i)).collect()
}

/// Build an `EmbeddingsMatrix` whose rows are pairwise *orthogonal-ish*
/// in 8-dim space. The matrix only needs to be present and row-aligned
/// with the video id list; SC-007 is about *thread utilisation*, not
/// detection accuracy.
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

/// Run tier1 with the standard SC-005 fixture (N=100 orthogonal rows,
/// no fingerprints) and return the set of distinct `ThreadId`s that
/// executed the `on_pair` callback.
fn collect_thread_ids_used_by_tier1() -> HashSet<ThreadId> {
    let video_ids = synthetic_video_ids();
    let embeddings = synthetic_embeddings(&video_ids);
    let fingerprints: HashMap<String, Vec<u8>> = HashMap::new();

    let thread_ids: Arc<Mutex<HashSet<ThreadId>>> = Arc::new(Mutex::new(HashSet::new()));
    let thread_ids_clone = Arc::clone(&thread_ids);
    let on_pair = move |_pair: &Pair| {
        let id = std::thread::current().id();
        thread_ids_clone
            .lock()
            .expect("thread_ids mutex poisoned")
            .insert(id);
    };

    let pair_iter = PairIterator::new_full(&video_ids);
    tier1::run(pair_iter, &embeddings, &fingerprints, 0.55, 50, on_pair)
        .expect("tier1::run must not err on a clean synthetic input set");

    let final_set = thread_ids.lock().expect("thread_ids mutex poisoned");
    final_set.clone()
}

/// SC-007 regression: on an ≥ 8-core host, tier1 must distribute work
/// across at least 6 threads. Smaller hosts skip with a diagnostic.
///
/// Skip rule: if `rayon::current_num_threads() < 8` we cannot make the
/// SC-007 claim — the spec frames the success criterion against the
/// "표준 8 코어 운영 머신" — so we report and return rather than
/// failing on under-provisioned CI runners.
#[test]
fn test_tier1_uses_at_least_six_threads_on_eight_core_machine() {
    let pool_size = rayon::current_num_threads();
    if pool_size < 8 {
        eprintln!(
            "[skip] SC-007: host has rayon::current_num_threads() = {} (< 8). \
             The SC-007 success criterion targets the '표준 8 코어 운영 머신' \
             baseline; smaller hosts are not in scope for this assertion. \
             Test 2 (test_tier1_does_not_pin_to_single_core_on_multi_core_machine) \
             provides the universal multi-core regression guard.",
            pool_size,
        );
        return;
    }

    let observed = collect_thread_ids_used_by_tier1();
    eprintln!(
        "[SC-007] rayon pool size = {}, distinct thread ids observed = {}",
        pool_size,
        observed.len(),
    );
    assert!(
        observed.len() >= 6,
        "SC-007 regression (FR-019): tier1 must spread work across \
         ≥ 6 threads on an ≥ 8-core host. rayon pool size = {}, but \
         only {} distinct thread ids observed during the on_pair \
         callback. A drop to a smaller set indicates rayon parallelism \
         was disabled (e.g. par_iter → iter) or the work was funnelled \
         through a single worker by an inadvertent serialization point.",
        pool_size,
        observed.len(),
    );
}

/// FR-019 universal regression: tier1 must not pin to a single core on
/// any multi-core host. This is the always-runnable guard — it fires
/// even on 2-core CI runners where the SC-007 ≥ 6 claim is out of
/// scope.
#[test]
fn test_tier1_does_not_pin_to_single_core_on_multi_core_machine() {
    let pool_size = rayon::current_num_threads();
    if pool_size < 2 {
        eprintln!(
            "[skip] FR-019: host reports rayon::current_num_threads() = 1; \
             multi-core regression guard is not meaningful on a uniprocessor.",
        );
        return;
    }

    let observed = collect_thread_ids_used_by_tier1();
    assert!(
        observed.len() > 1,
        "FR-019 regression: tier1 must use more than one thread on a \
         multi-core host (rayon pool size = {}). Observed only {} \
         distinct thread id(s) during the on_pair callback — tier1 has \
         been pinned to a single core, likely because par_iter was \
         replaced with iter. The exhaustive evaluation contract still \
         applies, but the throughput SC-007 claim is broken.",
        pool_size,
        observed.len(),
    );
}

/// Sanity guard on the rayon configuration itself: `current_num_threads`
/// must be > 1 on this CI host, otherwise the multicore tests above
/// were silently no-ops. Catches a misconfigured rayon pool (e.g. an
/// accidental `ThreadPoolBuilder::num_threads(1).build_global()` left
/// in some test setup).
#[test]
fn test_tier1_thread_pool_size_respects_rayon_global_default() {
    let pool_size = rayon::current_num_threads();
    let available = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1);

    // If the host advertises ≥ 2 cores but rayon insists on 1, something
    // misconfigured the global pool — the parallelism contract is then
    // unverifiable.
    assert!(
        !(available >= 2 && pool_size < 2),
        "FR-019 regression: rayon::current_num_threads() = {} on a host \
         with std::thread::available_parallelism = {}. A pool of size 1 \
         on multi-core hardware means the global rayon pool was \
         configured to serialize work; SC-007 cannot hold under that \
         configuration. Check for stray ThreadPoolBuilder::num_threads(1) \
         calls in test setup.",
        pool_size,
        available,
    );
}
