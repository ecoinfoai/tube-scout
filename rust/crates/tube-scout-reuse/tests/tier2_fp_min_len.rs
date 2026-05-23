//! Regression for spec 022 Evidence 1 (short-fp inflation): the
//! fingerprint alignment score's denominator MUST be `min_len`, not
//! `max_len`. Spec 023 §R-2 / FR-A-1.
//!
//! Background: `sliding_hamming(a, b)` slides the shorter slice across
//! the longer one and returns the minimum hamming distance over the
//! overlap. The *mathematical maximum* of that distance is `8 * min_len`
//! (every bit of the shorter slice differs from its overlap). Dividing
//! by `8 * max_len` therefore *cannot* reach 0.0 when the slices are
//! length-mismatched — the resulting score is bounded below by
//! `1 - min_len / max_len`, which inflates short-vs-long pairs into the
//! High confidence band even when the two fingerprints share no signal.
//!
//! Spec 022 Evidence 1 nursing dataset:
//!   short fp = `sUJbkkYzNGc` baseline (1,871 bytes, 105-sec promo)
//!   long  fp = ~56,155 bytes (50-min lecture)
//!   max_len denominator → score ≥ 1 - 14968/449240 ≈ 0.967 → "High"
//!   min_len denominator → score = 1 - 14968/14968 = 0.0      → "Low"
//!
//! Both tests below exercise the public [`evaluate_pair`] surface and
//! provide identical captions on both sides so that the fingerprint
//! signal is *not* masked by spec 023's AND-blend policy (T021). The
//! subtitle leg contributes a fixed `0.5 * 1.0 = 0.5` term, and the
//! remaining `0.5 * fp_score` term is the quantity under test.

use tube_scout_core::types::{ConfidenceLabel, Pair};
use tube_scout_reuse::tier2::{evaluate_pair, CaptionSegment, SideInputs};

/// Build a single caption segment shared by both sides of the pair so
/// the subtitle blend leg yields `score = 1.0` and the fingerprint leg
/// is the only variable.
fn shared_caption() -> Vec<CaptionSegment> {
    vec![CaptionSegment {
        start_sec: 0.0,
        end_sec: 5.0,
        text: "shared identical caption content for blend isolation".to_string(),
    }]
}

/// Short fp = 1,871 bytes of all-zero bits; long fp = 56,155 bytes of
/// all-one bits. `sliding_hamming` overlaps `min_len = 1871` bytes, each
/// XOR-ing to `0xFF` (popcount = 8), so the hamming distance is exactly
/// `8 * 1871 = 14,968` differing bits.
///
/// Under the `max_len` bug:
///   fp_score = 1 - 14968 / (8 * 56155) = 1 - 14968 / 449240 ≈ 0.9667
///   evidence_score = 0.5 * 1.0 + 0.5 * 0.9667 ≈ 0.983  → High
///
/// Under the `min_len` fix:
///   fp_score = 1 - 14968 / (8 * 1871)  = 1 - 14968 / 14968   = 0.0
///   evidence_score = 0.5 * 1.0 + 0.5 * 0.0                   = 0.5  → Low
///
/// The test asserts `evidence_score < 0.6` (below the Medium cutoff) —
/// any score approaching the pre-fix ceiling would indicate the bug
/// resurfaced.
#[test]
fn test_fp_score_short_vs_long_returns_bounded_below_high() {
    let short = vec![0x00_u8; 1871];
    let long = vec![0xFF_u8; 56_155];
    let caps = shared_caption();

    let side_a = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&short),
    };
    let side_b = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&long),
    };
    let pair = Pair::new("vid_short".to_string(), "vid_long".to_string());
    let out = evaluate_pair(&pair, &side_a, &side_b).expect("tier2 must not err");

    // Wide guard band: pre-fix score is ~0.983; post-fix is ~0.5.
    // Anything ≥ 0.6 indicates the `max_len` bug is still in place.
    assert!(
        out.evidence_score < 0.6,
        "expected evidence score below 0.6 with min_len fp denominator, got {} (confidence={:?})",
        out.evidence_score,
        out.confidence
    );
    // Concretely: maximally-different short-vs-long fingerprints must
    // drop out of the High band entirely. Spec 022 Evidence 1's
    // user-facing acceptance criterion is "short promo videos must not
    // be flagged as reusing 50-min lectures".
    assert_ne!(
        out.confidence,
        ConfidenceLabel::High,
        "maximally-different short-vs-long fingerprints must not be classified High"
    );
}

/// Length-invariance under the min_len denominator: extending the
/// *longer* side of an already-mismatched pair (while holding the
/// shorter side fixed) MUST NOT change the fingerprint score. Under
/// the `max_len` bug, growing the long side shrinks `dist / max_bits`
/// and *inflates* the score artificially — that asymmetry is the
/// signal this test pins down.
///
/// Construction: short fp = 1,000 bytes of all-zeros. Two long fps are
/// derived from a shared all-ones prefix:
///   long_small = 4,000 bytes of `0xFF`
///   long_big   = 16,000 bytes of `0xFF`
/// The sliding-window minimum hamming over the overlap is identical in
/// both cases (`8 * 1000 = 8000` differing bits — the all-ones tail of
/// the long side cannot reduce the per-offset hamming below that floor
/// since the short side is all-zeros). With the `min_len` fix both
/// score values resolve to `1 - 8000 / 8000 = 0.0`; with the `max_len`
/// bug they diverge by ~0.18.
#[test]
fn test_fp_score_swap_arguments_returns_same_value() {
    let short = vec![0x00_u8; 1000];
    let long_small = vec![0xFF_u8; 4000];
    let long_big = vec![0xFF_u8; 16_000];
    let caps = shared_caption();

    let pair_ab = Pair::new("vid_a".to_string(), "vid_b".to_string());
    let side_a_small = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&short),
    };
    let side_b_small = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&long_small),
    };
    let out_small = evaluate_pair(&pair_ab, &side_a_small, &side_b_small).expect("tier2 small");

    let side_a_big = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&short),
    };
    let side_b_big = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&long_big),
    };
    let out_big = evaluate_pair(&pair_ab, &side_a_big, &side_b_big).expect("tier2 big");

    // Under `min_len`: both evidence_scores ≈ 0.5 (the subtitle leg only).
    // Under `max_len`: out_small ≈ 0.5 + 0.5 * (1 - 8000/32000)  = 0.875
    //                  out_big   ≈ 0.5 + 0.5 * (1 - 8000/128000) = 0.969
    // The min_len fix collapses both to a single length-invariant value.
    assert!(
        (out_small.evidence_score - out_big.evidence_score).abs() < 1e-6,
        "fp score must be invariant to the longer side's length, \
         got small={} big={}",
        out_small.evidence_score,
        out_big.evidence_score
    );
    // Argument-order symmetry sanity check — the existing
    // `sliding_hamming` already enforces this by sorting the slices by
    // length, so this leg is a regression guard rather than a RED test.
    let side_a_swap = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&long_small),
    };
    let side_b_swap = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&short),
    };
    let out_swap = evaluate_pair(&pair_ab, &side_a_swap, &side_b_swap).expect("tier2 swap");
    assert!(
        (out_small.evidence_score - out_swap.evidence_score).abs() < 1e-9,
        "fp score must be argument-order invariant"
    );
}
