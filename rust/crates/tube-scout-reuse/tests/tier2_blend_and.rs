//! Regression for spec 023 §R-3 / FR-A-3: the tier-2 blend MUST treat
//! single-signal pairs as `0.0` (Low band). Pre-fix, the blend fell
//! back to whichever signal was present, allowing fingerprint-only
//! pairs (e.g. no captions on either side) to land in the High band
//! via the music/jingle false-positive path documented in spec 022.
//!
//! The AND policy is the user-facing acceptance criterion for §R-3:
//! "both signals required; single-signal scores 0.0". Tests below
//! exercise the public [`evaluate_pair`] surface — the private `blend`
//! is reached by toggling caption / fingerprint presence on the two
//! `SideInputs`.

use tube_scout_core::types::Pair;
use tube_scout_reuse::tier2::{evaluate_pair, CaptionSegment, SideInputs};

fn caption(text: &str) -> Vec<CaptionSegment> {
    vec![CaptionSegment {
        start_sec: 0.0,
        end_sec: 5.0,
        text: text.to_string(),
    }]
}

fn pair_ab() -> Pair {
    Pair::new("vid_a".to_string(), "vid_b".to_string())
}

/// `blend(None, Some(_))` MUST return 0.0 — fingerprint alone is not
/// sufficient evidence. Pre-fix the score equals the fp score (here
/// ≈ 1.0 for identical fingerprints) and lands in High.
#[test]
fn test_blend_none_some_returns_zero() {
    let fp = vec![0xAB_u8; 64];
    let side_a = SideInputs {
        captions: None,
        fingerprint: Some(&fp),
    };
    let side_b = SideInputs {
        captions: None,
        fingerprint: Some(&fp),
    };
    let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 must not err");
    assert!(
        out.evidence_score.abs() < 1e-9,
        "single-fingerprint signal must score 0.0 under AND policy, got {}",
        out.evidence_score
    );
}

/// `blend(Some(_), None)` MUST return 0.0 — subtitle alone is not
/// sufficient evidence. Pre-fix the score equals the subtitle score
/// (here ≈ 1.0 for identical captions) and lands in High.
#[test]
fn test_blend_some_none_returns_zero() {
    let caps = caption("identical text on both sides for subtitle score one");
    let side_a = SideInputs {
        captions: Some(&caps),
        fingerprint: None,
    };
    let side_b = SideInputs {
        captions: Some(&caps),
        fingerprint: None,
    };
    let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 must not err");
    assert!(
        out.evidence_score.abs() < 1e-9,
        "single-subtitle signal must score 0.0 under AND policy, got {}",
        out.evidence_score
    );
}

/// `blend(Some(s), Some(f))` MUST return the equal-weight average
/// `0.5 * s + 0.5 * f`. This pins the AND policy's positive case so
/// future refactors can't accidentally collapse "both signals" to
/// "either signal" or change the weighting silently.
#[test]
fn test_blend_both_returns_weighted_average() {
    // Identical captions on both sides → subtitle_score = 1.0.
    let caps = caption("identical text on both sides for subtitle score one");
    // Equal-length fps differing in 50% of bits → hamming = 64*4 = 256;
    // max_bits = 8*64 = 512; fp_score = 1 - 256/512 = 0.5.
    let fp_a = vec![0x00_u8; 64];
    let fp_b = vec![0x0F_u8; 64];
    let side_a = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&fp_a),
    };
    let side_b = SideInputs {
        captions: Some(&caps),
        fingerprint: Some(&fp_b),
    };
    let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 must not err");

    // Expected: 0.5 * 1.0 + 0.5 * 0.5 = 0.75.
    let expected = 0.5 * 1.0 + 0.5 * 0.5;
    assert!(
        (out.evidence_score - expected).abs() < 1e-6,
        "expected weighted average {}, got {}",
        expected,
        out.evidence_score
    );
}
