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
//! Full-mode implementation (T038) and incremental K*(N-K) + K-nC2 mode
//! (T053) both live here. The two share the same lex-ordered walk over
//! `sorted_ids`; incremental mode additionally filters each candidate
//! pair against the "new" subset (see `Filter::Incremental`).

use std::collections::HashSet;

use tube_scout_core::types::Pair;

/// Per-pair filter applied inside `next` to select which `(i, j)` cells
/// of the lex-ordered nC2 grid are emitted.
///
/// Kept as a private enum so the public API stays mode-free (callers use
/// dedicated constructors: `new_full`, `new_incremental`). Branching on
/// the variant inside `next` is O(1) and avoids two parallel iterator
/// types with duplicated lex-walk logic.
enum Filter {
    /// Full mode: emit every `(i, j)` with `i < j`.
    Full,
    /// Incremental mode: emit `(i, j)` only when at least one of
    /// `sorted_ids[i]` / `sorted_ids[j]` lives in `new_set`, and (when
    /// both live in `new_set`) only if `include_new_pair_nc2` is true.
    Incremental {
        new_set: HashSet<String>,
        include_new_pair_nc2: bool,
        /// Pre-computed remaining pair count for cheap `size_hint`.
        /// Decremented on each successful yield.
        remaining: usize,
    },
}

/// Iterator over deterministic, canonicalized `(a, b)` video pairs.
///
/// Construction modes are surfaced via dedicated constructors
/// (`new_full`, `new_incremental`) rather than a public mode enum so each
/// path can carry its own pre-sorted input invariant. Internally the
/// iterator owns a `Filter` that picks which `(i, j)` cells of the
/// lex-ordered nC2 grid get emitted.
pub struct PairIterator {
    /// Lex-sorted video ids. `next` indexes into this slice. Caller is
    /// responsible for distinctness (see `new_full` / `new_incremental`
    /// contracts).
    sorted_ids: Vec<String>,
    /// Outer index `i` of the next candidate pair.
    i: usize,
    /// Inner index `j` of the next candidate pair, always `> i`.
    j: usize,
    /// Per-pair filter — chooses which candidates the walk emits.
    filter: Filter,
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
            filter: Filter::Full,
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
        all_video_ids: &[String],
        new_video_ids: &[String],
        include_new_pair_nc2: bool,
    ) -> Self {
        let mut sorted_ids: Vec<String> = all_video_ids.to_vec();
        sorted_ids.sort();
        let new_set: HashSet<String> = new_video_ids.iter().cloned().collect();

        // Boundary fail-fast (Constitution §3.2.1): `new_video_ids` MUST
        // be a subset of `all_video_ids`. A new id missing from the pool
        // would silently inflate K in the count formula but yield zero
        // matching pairs in the walk — a stealth bug that breaks
        // FR-006's "incremental yields K*(N-K) + K-nC2" guarantee.
        // Validate eagerly at construction so the worker fails before
        // emitting a single progress line.
        let all_set: HashSet<&String> = sorted_ids.iter().collect();
        for nid in &new_set {
            assert!(
                all_set.contains(nid),
                "new_video_ids contains id {:?} that is not present in \
                 all_video_ids; new must be a subset of all",
                nid,
            );
        }

        let n = sorted_ids.len();
        let k = new_set.len();
        // K*(N-K) cross-block + optional K-nC2 new-new block.
        let cross = k * n.saturating_sub(k);
        let new_nc2 = if include_new_pair_nc2 {
            k * k.saturating_sub(1) / 2
        } else {
            0
        };
        let remaining = cross + new_nc2;

        PairIterator {
            sorted_ids,
            i: 0,
            j: 1,
            filter: Filter::Incremental {
                new_set,
                include_new_pair_nc2,
                remaining,
            },
        }
    }

    /// Skip the first `skip_count` pairs the iterator would otherwise
    /// emit, preserving exact `size_hint` semantics.
    ///
    /// Used by the worker's `--resume-from <pair_idx>` flow
    /// (worker-protocol.md §7) — after a partial run committed
    /// `last_completed_pair_idx`, the resumed worker must advance past
    /// the first `last_completed_pair_idx + 1` pairs so it emits
    /// exactly the unprocessed tail. Building the iterator and then
    /// calling `Iterator::skip(n)` would also work but would erase the
    /// `size_hint` exactness (the Skip adapter delegates to the
    /// underlying hint without subtracting `n`), which the
    /// orchestrator-facing ETA path relies on.
    ///
    /// Implementation: drain `skip_count` pairs via `next()` so the
    /// incremental-mode `remaining` counter and the full-mode `(i, j)`
    /// indices stay in lockstep with the iterator's actual position.
    /// This trades O(skip_count) cycles at construction time for the
    /// guarantee that downstream consumers (rayon + ETA) see the right
    /// remaining count.
    ///
    /// Args:
    ///     skip_count: number of pairs to discard from the front of
    ///         the iteration. Values exceeding the available pair
    ///         count exhaust the iterator (subsequent `next()` returns
    ///         `None`); zero is a no-op.
    pub fn advance_by(&mut self, skip_count: usize) {
        for _ in 0..skip_count {
            if self.next().is_none() {
                break;
            }
        }
    }

    /// Build a full-mode iterator already advanced past the first
    /// `start_idx` pairs, i.e. the next `next()` call returns the pair
    /// at position `start_idx`.
    ///
    /// Convenience wrapper over `new_full` + `advance_by` for the
    /// worker's `--resume-from <pair_idx>` flow: callers compute
    /// `start_idx = resume_from + 1` (the next pair to evaluate after
    /// the last committed one) and pass it here. Behaviour is identical
    /// to `new_full(...).advance_by(start_idx)` but reads more
    /// intentfully at the call site.
    ///
    /// Args:
    ///     video_ids: department video pool — same contract as
    ///         `new_full` (may be unsorted, MUST be distinct).
    ///     start_idx: 0-based pair index at which iteration should
    ///         start. `0` is equivalent to `new_full`. Values
    ///         exceeding `N*(N-1)/2` yield an empty iterator.
    pub fn new_full_from(video_ids: &[String], start_idx: usize) -> Self {
        let mut iter = Self::new_full(video_ids);
        iter.advance_by(start_idx);
        iter
    }

    /// Build an incremental-mode iterator already advanced past the
    /// first `start_idx` pairs the unsliced variant would have emitted.
    ///
    /// Mirrors `new_full_from` for the `--mode=incremental` + `--resume-
    /// from` combination. The skip semantics operate on the *post-filter*
    /// sequence (i.e. only pairs the iterator would actually yield count
    /// toward `start_idx`), which is what the orchestrator's
    /// `last_completed_pair_idx` records — that index counts emitted
    /// pairs, not raw `(i, j)` cells.
    pub fn new_incremental_from(
        all_video_ids: &[String],
        new_video_ids: &[String],
        include_new_pair_nc2: bool,
        start_idx: usize,
    ) -> Self {
        let mut iter =
            Self::new_incremental(all_video_ids, new_video_ids, include_new_pair_nc2);
        iter.advance_by(start_idx);
        iter
    }

    /// Remaining pair count for the current iterator state.
    ///
    /// Used by `Iterator::size_hint` (for downstream ETA) and as an
    /// internal helper. Full mode derives the count from `(i, j)` over
    /// the upper triangle; incremental mode reads the pre-computed
    /// counter that `new_incremental` initialised and `next` decrements
    /// on each emitted pair.
    fn remaining(&self) -> usize {
        match &self.filter {
            Filter::Full => {
                let n = self.sorted_ids.len();
                if n < 2 || self.i >= n {
                    return 0;
                }
                // Pairs left in the current row `i`: ids at index j..n.
                let in_row = n.saturating_sub(self.j);
                // Pairs left in the rows strictly after `i`:
                //   sum_{r=i+1..n-1}(n-1-r) = k*(k-1)/2 with k = n-1-i.
                let after_rows = if self.i + 1 < n {
                    let k = n - 1 - self.i;
                    k * (k - 1) / 2
                } else {
                    0
                };
                in_row + after_rows
            }
            Filter::Incremental { remaining, .. } => *remaining,
        }
    }
}

impl Iterator for PairIterator {
    type Item = Pair;

    fn next(&mut self) -> Option<Self::Item> {
        let n = self.sorted_ids.len();
        if n < 2 {
            return None;
        }
        // Walk lex-ordered `(i, j)` candidates with `i < j < n`. Full
        // mode emits every candidate; incremental mode skips those that
        // do not match the filter (and the loop continues until either
        // a match is found or the grid is exhausted). Lex order across
        // the survivors is preserved by construction — we never
        // re-order, only skip.
        loop {
            // Drop to next row when current row is exhausted.
            while self.i < n - 1 && self.j >= n {
                self.i += 1;
                self.j = self.i + 1;
            }
            if self.i >= n - 1 {
                return None;
            }
            let a_idx = self.i;
            let b_idx = self.j;
            self.j += 1;

            let a = &self.sorted_ids[a_idx];
            let b = &self.sorted_ids[b_idx];

            let emit = match &self.filter {
                Filter::Full => true,
                Filter::Incremental {
                    new_set,
                    include_new_pair_nc2,
                    ..
                } => {
                    let a_new = new_set.contains(a);
                    let b_new = new_set.contains(b);
                    match (a_new, b_new) {
                        (false, false) => false,
                        (true, true) => *include_new_pair_nc2,
                        _ => true,
                    }
                }
            };

            if !emit {
                continue;
            }

            let a_owned = a.clone();
            let b_owned = b.clone();
            // Decrement the incremental-mode counter so `size_hint`
            // stays exact across the lifetime of the iterator.
            if let Filter::Incremental { remaining, .. } = &mut self.filter {
                *remaining = remaining.saturating_sub(1);
            }
            // The post-sort invariant guarantees `a_owned < b_owned`
            // structurally; `Pair::new` re-normalizes defensively at
            // the type boundary (Constitution §3.2.1).
            return Some(Pair::new(a_owned, b_owned));
        }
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
    fn test_pair_iter_full_from_skips_first_n_pairs() {
        // worker-protocol.md §7 resume flow: `--resume-from idx` means
        // the worker must continue with pair index `idx + 1`. For N=5
        // the canonical sequence is:
        //   0: (a,b)  1: (a,c)  2: (a,d)  3: (a,e)
        //   4: (b,c)  5: (b,d)  6: (b,e)
        //   7: (c,d)  8: (c,e)
        //   9: (d,e)
        // `new_full_from(..., 4)` must yield the tail [(b,c), (b,d), …,
        // (d,e)] — i.e. the original sequence with the first 4 dropped.
        let ids = five_videos();
        let full: Vec<Pair> = PairIterator::new_full(&ids).collect();
        let resumed: Vec<Pair> = PairIterator::new_full_from(&ids, 4).collect();
        let expected_tail: Vec<Pair> = full.iter().skip(4).cloned().collect();
        assert_eq!(
            resumed, expected_tail,
            "new_full_from must yield the tail of the full sequence \
             starting at the requested index"
        );
        assert_eq!(resumed.len(), 6, "C(5,2)=10 minus 4 skipped = 6");
    }

    #[test]
    fn test_pair_iter_full_from_size_hint_matches_remaining() {
        // The exact-size contract on size_hint is what the orchestrator
        // reads to drive ETA + rayon partitioning. After skipping 4
        // pairs of a 10-pair full run, the hint must report 6 — not 10
        // (Skip<Iterator> bug) and not 0 (over-eager advance).
        let ids = five_videos();
        let resumed = PairIterator::new_full_from(&ids, 4);
        assert_eq!(resumed.size_hint(), (6, Some(6)));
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
