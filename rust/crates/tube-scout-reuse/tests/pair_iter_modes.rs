//! Incremental pair-iter contract — FR-006 / FR-007 / US2 acceptance #1.
//!
//! Pins the *incremental*-mode pair generation rules from
//! `specs/019-reuse-rust-worker/spec.md`:
//!
//! - **FR-006**: incremental mode evaluates `K × (N - K) + K-nC2` pairs
//!   in a single call.
//! - **FR-007**: new-new nC2 is in the default set but MUST be excludable
//!   via an option (`--no-new-pair-nc2`).
//! - **US2 acceptance #1** (spec.md line 70-76): N=2400, K=50 yields
//!   exactly 121,225 pairs (50*2350 + 50*49/2 = 117,500 + 1,225). The
//!   tests below pin the formula with smaller numbers chosen so any
//!   off-by-one bug lands at a non-matching count and the assertion
//!   message remains attributable.
//! - **worker-protocol.md §7**: same input → same pair sequence
//!   (NON-NEGOTIABLE determinism contract).
//!
//! # Current state (T050 RED)
//!
//! `PairIterator::new_incremental` is an `unimplemented!()` stub (added
//! alongside this test file). Every test below panics at iterator
//! construction. T053 will replace the stub with the real K×(N-K)
//! + K-nC2 implementation and the panics flip to the assertions below.

use std::collections::HashSet;

use tube_scout_core::types::Pair;
use tube_scout_reuse::pair_iter::PairIterator;

/// Helper — synthesise `count` deterministic video ids `v000..v{count-1}`.
///
/// Lex order matches insertion order, which makes "first K elements are
/// new" easy to reason about without re-sorting in the test body.
fn synthetic_ids(count: usize) -> Vec<String> {
    (0..count).map(|i| format!("v{:03}", i)).collect()
}

/// FR-006 / US2 #1: with new-new nC2 included (default), the emitted
/// pair count equals `K*(N-K) + K*(K-1)/2`.
///
/// N = 10 total, K = 3 new → 3*7 + 3*2/2 = 21 + 3 = 24.
#[test]
fn test_incremental_pair_count_with_new_nc2_included() {
    let all = synthetic_ids(10);
    let new: Vec<String> = all[0..3].to_vec();
    let iter = PairIterator::new_incremental(&all, &new, true);
    let pairs: Vec<Pair> = iter.collect();
    let k = new.len();
    let n = all.len();
    let expected = k * (n - k) + k * (k - 1) / 2;
    assert_eq!(
        pairs.len(),
        expected,
        "FR-006 regression: incremental mode (include_new_pair_nc2=true) \
         must yield K*(N-K) + K*(K-1)/2 pairs. N={}, K={}, expected={}, \
         got={}",
        n,
        k,
        expected,
        pairs.len(),
    );
}

/// FR-007: `--no-new-pair-nc2` strips the K-nC2 block while preserving
/// the K*(N-K) new-old block.
///
/// Same N = 10, K = 3 but `include_new_pair_nc2 = false` → 3*7 + 0 = 21.
#[test]
fn test_incremental_pair_count_with_new_nc2_excluded() {
    let all = synthetic_ids(10);
    let new: Vec<String> = all[0..3].to_vec();
    let iter = PairIterator::new_incremental(&all, &new, false);
    let pairs: Vec<Pair> = iter.collect();
    let k = new.len();
    let n = all.len();
    let expected = k * (n - k);
    assert_eq!(
        pairs.len(),
        expected,
        "FR-007 regression: incremental mode with include_new_pair_nc2=\
         false must yield K*(N-K) pairs (no K-nC2 block). N={}, K={}, \
         expected={}, got={}",
        n,
        k,
        expected,
        pairs.len(),
    );
}

/// FR-006 invariant: every emitted pair touches the new set; no pair
/// has both ends inside the pre-existing (N-K) block.
///
/// This is the structural guarantee that makes incremental cheaper than
/// full mode — re-evaluating existing-existing pairs would be redundant
/// with the prior full run already persisted in `comparison_results`.
#[test]
fn test_incremental_all_pairs_touch_new_set() {
    let all = synthetic_ids(10);
    let new: Vec<String> = all[0..3].to_vec();
    let new_set: HashSet<&String> = new.iter().collect();
    let iter = PairIterator::new_incremental(&all, &new, true);
    for pair in iter {
        let touches_new = new_set.contains(&pair.a) || new_set.contains(&pair.b);
        assert!(
            touches_new,
            "FR-006 regression: incremental mode emitted a pair where \
             neither side is in the new set: a={:?}, b={:?}. Such pairs \
             belong to the existing×existing region and were already \
             evaluated by the prior full-mode run.",
            pair.a, pair.b,
        );
    }
}

/// Edge case — spec.md "Edge Cases / 신규 영상 0 개": K = 0 yields zero
/// pairs gracefully (no panic, no `i < 0` arithmetic underflow).
#[test]
fn test_incremental_pair_count_with_empty_new_set() {
    let all = synthetic_ids(10);
    let new: Vec<String> = Vec::new();
    let iter = PairIterator::new_incremental(&all, &new, true);
    let pairs: Vec<Pair> = iter.collect();
    assert_eq!(
        pairs.len(),
        0,
        "spec.md Edge Cases (신규 영상 0 개): incremental with K=0 must \
         yield zero pairs, got {} pairs",
        pairs.len(),
    );
}

/// Degenerate case — K = N means every video is "new". The K*(N-K)
/// block collapses to zero, leaving only the K-nC2 block, which equals
/// the full-mode nC2 count. Useful as a sanity check that the formula
/// composes cleanly at the boundary.
#[test]
fn test_incremental_pair_count_with_all_new() {
    let all = synthetic_ids(5);
    let new = all.clone();
    let iter = PairIterator::new_incremental(&all, &new, true);
    let pairs: Vec<Pair> = iter.collect();
    let n = all.len();
    let expected = n * (n - 1) / 2;
    assert_eq!(
        pairs.len(),
        expected,
        "incremental with K=N must degenerate to full-mode nC2 (N*(N-1)/\
         2). N={}, expected={}, got={}",
        n,
        expected,
        pairs.len(),
    );
}

/// worker-protocol.md §7 (NON-NEGOTIABLE): same `(all, new, flag)` →
/// same pair sequence in the same order. Without this guarantee, the
/// orchestrator's `--resume-from <pair_idx>` flow would lose or
/// duplicate pairs after a restart.
#[test]
fn test_incremental_pair_iter_is_deterministic() {
    let all = synthetic_ids(10);
    let new: Vec<String> = all[0..3].to_vec();
    let first: Vec<Pair> = PairIterator::new_incremental(&all, &new, true).collect();
    let second: Vec<Pair> = PairIterator::new_incremental(&all, &new, true).collect();
    assert_eq!(
        first, second,
        "worker-protocol.md §7 regression: incremental pair sequence \
         differed between two builds of the same input. Resume-from \
         would lose or duplicate pairs."
    );
}

/// worker-protocol.md §7: every emitted pair has `a < b`. The `Pair`
/// constructor enforces this defensively but the iterator should never
/// rely on that — emitting an `(a, b)` with `a >= b` would be a
/// canonicalisation bug.
#[test]
fn test_incremental_pair_iter_preserves_lex_invariant() {
    let all = synthetic_ids(10);
    let new: Vec<String> = all[0..3].to_vec();
    let iter = PairIterator::new_incremental(&all, &new, true);
    for pair in iter {
        assert!(
            pair.a < pair.b,
            "worker-protocol.md §7 regression: emitted pair violates \
             a < b canonicalisation: a={:?}, b={:?}",
            pair.a, pair.b,
        );
    }
}
