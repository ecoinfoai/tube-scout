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
//! Full-mode implementation lives here (T038). The incremental K×N +
//! new-K-nC2 variant arrives later via a separate constructor (see
//! spec.md FR-016 and the incremental-mode plan in T053).

use tube_scout_core::types::Pair;

/// Iterator over deterministic, canonicalized `(a, b)` video pairs.
///
/// Construction modes are surfaced via dedicated constructors
/// (`new_full`, future `new_incremental`) rather than a mode enum so each
/// path can carry its own pre-sorted input invariant without runtime
/// branching inside `next`.
pub struct PairIterator {
    /// Lex-sorted video ids. `next` indexes into this slice. Caller is
    /// responsible for distinctness (see `new_full` contract).
    sorted_ids: Vec<String>,
    /// Outer index `i` of the next pair to emit.
    i: usize,
    /// Inner index `j` of the next pair to emit, always `> i`.
    j: usize,
}

impl PairIterator {
    /// Build an iterator yielding every full-mode nC2 pair over `video_ids`.
    ///
    /// Caller may pass `video_ids` in any order; the constructor takes a
    /// lex-sorted copy so that two builds with the same input set yield
    /// byte-identical pair sequences regardless of caller-side ordering.
    /// This is the determinism contract pinned by
    /// `specs/019-reuse-rust-worker/contracts/worker-protocol.md` §7
    /// ("Pair iterator 결정성", NON-NEGOTIABLE) — the orchestrator's
    /// `--resume-from <pair_idx>` flow relies on a stable order.
    ///
    /// Caller MUST pass distinct `video_id` values; duplicates panic via
    /// `Pair::new`'s `a != b` invariant. Distinctness is enforced at the
    /// Parquet loader boundary (Constitution §3.2.1 fail-fast); silently
    /// deduplicating here would hide an upstream data bug.
    ///
    /// Args:
    ///     video_ids: department video pool. May be unsorted, MUST be
    ///         distinct.
    ///
    /// Returns:
    ///     A `PairIterator` whose `Iterator` impl yields `N*(N-1)/2`
    ///     pairs, each satisfying `a < b`, in lex-tuple ascending order.
    ///     `N = 0` or `N = 1` is accepted and yields zero pairs.
    pub fn new_full(video_ids: &[String]) -> Self {
        let mut sorted_ids: Vec<String> = video_ids.to_vec();
        sorted_ids.sort();
        PairIterator {
            sorted_ids,
            i: 0,
            j: 1,
        }
    }

    /// Build an iterator yielding incremental-mode pairs over `all_video_ids`.
    ///
    /// Incremental mode (spec.md FR-006 / FR-007) restricts the pair set so
    /// that the worker only evaluates pairs touching the *new* video subset:
    ///
    /// - every `new × existing` pair (K × (N - K)), and
    /// - optionally every `new × new` pair (K-choose-2) when
    ///   `include_new_pair_nc2` is true.
    ///
    /// `existing × existing` pairs are NEVER emitted in incremental mode —
    /// they were already evaluated by an earlier full-mode run and live in
    /// the persistent `comparison_results` store.
    ///
    /// Args:
    ///     all_video_ids: the complete department video pool
    ///         (existing ∪ new). May be unsorted, MUST be distinct.
    ///     new_video_ids: the subset of `all_video_ids` newly ingested
    ///         since `--since`. MUST be a subset of `all_video_ids` and
    ///         MUST be distinct.
    ///     include_new_pair_nc2: when true, include the K*(K-1)/2 new-new
    ///         pairs in the output. When false (the `--no-new-pair-nc2`
    ///         CLI flag) only K*(N-K) new-old pairs are emitted.
    ///
    /// Returns:
    ///     A `PairIterator` yielding K*(N-K) + (K*(K-1)/2 if
    ///     `include_new_pair_nc2` else 0) pairs. Each pair satisfies
    ///     `a < b` and at least one of `{a, b}` is in `new_video_ids`.
    ///     `K = 0` (no new videos) yields zero pairs; `K = N` (everything
    ///     is new) degenerates to the same nC2 sequence as `new_full`
    ///     when `include_new_pair_nc2` is true.
    ///
    /// # Determinism
    ///
    /// Same `(all_video_ids, new_video_ids, include_new_pair_nc2)` →
    /// same emitted sequence regardless of caller-side input ordering.
    /// This pins worker-protocol.md §7 ("Pair iterator 결정성",
    /// NON-NEGOTIABLE).
    pub fn new_incremental(
        _all_video_ids: &[String],
        _new_video_ids: &[String],
        _include_new_pair_nc2: bool,
    ) -> Self {
        unimplemented!("T053 will implement PairIterator::new_incremental")
    }

    /// Remaining pair count for the current iterator state.
    ///
    /// Used by both `Iterator::size_hint` (for downstream ETA) and as an
    /// internal helper. For an iterator that has yielded `k` pairs out of
    /// `total = N*(N-1)/2`, this returns `total - k`.
    fn remaining(&self) -> usize {
        let n = self.sorted_ids.len();
        if n < 2 || self.i >= n {
            return 0;
        }
        // Pairs left in the current row `i`: ids at index j..n.
        let in_row = n.saturating_sub(self.j);
        // Pairs left in the rows strictly after `i`: sum_{r=i+1..n-1}(n-1-r)
        //   = sum_{m=1..n-2-i} m = (n - 1 - i) * (n - 2 - i) / 2.
        let after_rows = if self.i + 1 < n {
            let k = n - 1 - self.i; // number of rows strictly after `i`
            // After-row count = (n-2-i)*(n-1-i)/2 = k*(k-1)/2.
            k * (k - 1) / 2
        } else {
            0
        };
        in_row + after_rows
    }
}

impl Iterator for PairIterator {
    type Item = Pair;

    fn next(&mut self) -> Option<Self::Item> {
        let n = self.sorted_ids.len();
        if n < 2 {
            return None;
        }
        // Advance to the next valid (i, j) with i < j < n. If the inner
        // index has walked past the end of the row, drop to the next row
        // with j = i + 1.
        while self.i < n - 1 && self.j >= n {
            self.i += 1;
            self.j = self.i + 1;
        }
        if self.i >= n - 1 {
            return None;
        }
        let a = self.sorted_ids[self.i].clone();
        let b = self.sorted_ids[self.j].clone();
        self.j += 1;
        // After the post-sort invariant `a < b` holds structurally;
        // `Pair::new` re-normalizes defensively and documents the
        // contract at the type boundary (Constitution §3.2.1).
        Some(Pair::new(a, b))
    }

    fn size_hint(&self) -> (usize, Option<usize>) {
        let remaining = self.remaining();
        (remaining, Some(remaining))
    }
}

#[cfg(test)]
mod tests {
    //! Unit tests pinning the determinism contract: pair count
    //! (`N*(N-1)/2`), byte-identical sequences across rebuilds,
    //! per-pair `a < b` plus monotone lex-tuple ordering, and
    //! canonicalisation of unsorted caller input.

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
