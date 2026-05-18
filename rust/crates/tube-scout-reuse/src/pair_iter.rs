//! Deterministic pair iterator for nC2 reuse analysis.
//!
//! Contract (worker-protocol.md §7 "Pair iterator 결정성", NON-NEGOTIABLE):
//!
//! Given the same `(department, mode, since_ts, video input)`, two builds of
//! the iterator must yield the *same* pair sequence in the *same* order. The
//! orchestrator relies on this when issuing `--resume-from <pair_idx>` after
//! a checkpoint — any drift in ordering would cause silent pair loss or
//! duplication.
//!
//! Ordering rule: video ids are sorted lexicographically, then pairs are
//! emitted as `(i, j)` with `i < j` in row-major lex order — i.e.
//! `(ids[0], ids[1]), (ids[0], ids[2]), ..., (ids[N-2], ids[N-1])`.
//!
//! T036 scope: stub surface + RED unit tests. T038 will implement
//! `PairIterator::new_full` and `Iterator::next` for full-mode nC2; the
//! incremental K×N + new-K-nC2 variant arrives later (see spec.md FR-016
//! and the incremental-mode plan).

use tube_scout_core::types::Pair;

/// Iterator over deterministic, canonicalized `(a, b)` video pairs.
///
/// Construction modes are surfaced via dedicated constructors
/// (`new_full`, future `new_incremental`) rather than a mode enum so each
/// path can carry its own pre-sorted input invariant without runtime
/// branching inside `next`.
#[allow(dead_code)]
pub struct PairIterator {
    /// Lex-sorted, deduplicated video ids. `next` indexes into this slice.
    sorted_ids: Vec<String>,
    /// Outer index `i` of the next pair to emit.
    i: usize,
    /// Inner index `j` of the next pair to emit, always `> i`.
    j: usize,
}

impl PairIterator {
    /// Build an iterator yielding every full-mode nC2 pair over `video_ids`.
    ///
    /// Caller may pass `video_ids` in any order; the constructor must take
    /// ownership of a sorted, deduplicated copy so that two builds with the
    /// same input set yield byte-identical pair sequences regardless of
    /// caller-side ordering.
    ///
    /// Args:
    ///     video_ids: department video pool. May be unsorted; duplicates
    ///         are removed.
    ///
    /// Returns:
    ///     A `PairIterator` whose `Iterator` impl yields `N*(N-1)/2`
    ///     pairs, each satisfying `a < b`, in lex-tuple ascending order.
    #[allow(unused_variables)]
    pub fn new_full(video_ids: &[String]) -> Self {
        unimplemented!("T038 will implement PairIterator::new_full");
    }
}

impl Iterator for PairIterator {
    type Item = Pair;

    fn next(&mut self) -> Option<Self::Item> {
        unimplemented!("T038 will implement Iterator::next for PairIterator");
    }
}

#[cfg(test)]
mod tests {
    //! RED unit tests for the determinism contract.
    //!
    //! These tests are expected to panic via `unimplemented!()` until T038
    //! lands the real implementation. The names describe the behavior
    //! being pinned, not the current panic shape.

    use super::*;

    /// Build the canonical 5-video input used by several tests.
    fn five_videos() -> Vec<String> {
        vec![
            "vid_a".to_string(),
            "vid_b".to_string(),
            "vid_c".to_string(),
            "vid_d".to_string(),
            "vid_e".to_string(),
        ]
    }

    #[test]
    fn test_pair_iter_full_yields_correct_count() {
        // FR-015 / FR-016: full mode must yield N*(N-1)/2 pairs — no
        // skipping, no duplication. For N=5 that is exactly 10.
        let ids = five_videos();
        let count = PairIterator::new_full(&ids).count();
        assert_eq!(count, 10, "expected C(5,2)=10 pairs, got {}", count);
    }

    #[test]
    fn test_pair_iter_full_is_deterministic_across_builds() {
        // worker-protocol.md §7: same input set => same pair sequence.
        // Build twice and compare byte-for-byte. This is the contract
        // that resume-from depends on.
        let ids = five_videos();
        let first: Vec<Pair> = PairIterator::new_full(&ids).collect();
        let second: Vec<Pair> = PairIterator::new_full(&ids).collect();
        assert_eq!(
            first, second,
            "pair sequence differed between two builds of the same input"
        );
    }

    #[test]
    fn test_pair_iter_full_pairs_are_lex_sorted_with_a_before_b() {
        // Per-pair invariant: a < b. Sequence invariant: pairs are
        // monotonically non-decreasing under tuple-lex ordering.
        let ids = five_videos();
        let pairs: Vec<Pair> = PairIterator::new_full(&ids).collect();
        for p in &pairs {
            assert!(
                p.a < p.b,
                "pair violates a < b invariant: a={:?}, b={:?}",
                p.a,
                p.b
            );
        }
        for window in pairs.windows(2) {
            let prev = &window[0];
            let next = &window[1];
            let prev_key = (&prev.a, &prev.b);
            let next_key = (&next.a, &next.b);
            assert!(
                prev_key < next_key,
                "pair sequence not strictly lex-increasing: {:?} -> {:?}",
                prev,
                next
            );
        }
    }

    #[test]
    fn test_pair_iter_full_handles_unsorted_input() {
        // Determinism contract requires the iterator to canonicalize
        // caller-side ordering. Passing ["b", "a", "c"] must yield the
        // same sequence as ["a", "b", "c"]: (a,b), (a,c), (b,c).
        let unsorted = vec!["b".to_string(), "a".to_string(), "c".to_string()];
        let pairs: Vec<Pair> = PairIterator::new_full(&unsorted).collect();
        assert_eq!(pairs.len(), 3, "expected C(3,2)=3 pairs");
        assert_eq!(pairs[0].a, "a");
        assert_eq!(pairs[0].b, "b");
        assert_eq!(pairs[1].a, "a");
        assert_eq!(pairs[1].b, "c");
        assert_eq!(pairs[2].a, "b");
        assert_eq!(pairs[2].b, "c");
    }
}
