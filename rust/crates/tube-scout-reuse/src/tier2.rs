//! Tier 2 evidence-score evaluation per data-model.md §"Comparison Result".
//!
//! Tier 2 is invoked by the main orchestration loop only on pairs that
//! passed tier 1 (research.md §7). It combines two precision signals:
//!
//! 1. **Subtitle reuse span finding** — Jaccard-based segment matching
//!    plus a greedy first-match anchor that extends `(i+1, j+1)` while
//!    matches hold. The longest run's token count divided by
//!    `min(total_tokens_a, total_tokens_b)` becomes the subtitle score.
//!    Greedy chosen over LIS-DP for simplicity; segment counts are small
//!    (<= few hundred per video) and operator-facing review compensates
//!    for any sub-optimal anchor choice.
//! 2. **Fingerprint alignment** — sliding-window hamming distance over
//!    the chromaprint blob; the shorter slice slides byte-by-byte across
//!    the longer one and the minimum hamming wins. The score is
//!    `1.0 - min_hamming / (8 * min(len_a, len_b))`. The denominator is
//!    `min_len`, not `max_len`, because the mathematical maximum of the
//!    sliding-window hamming is `8 * min_len` (every bit of the shorter
//!    slice can differ from its overlap). Using `max_len` would inflate
//!    short-vs-long pairs into the High band even when the two
//!    fingerprints share no signal (spec 023 §R-2 / spec 022 Evidence 1).
//!
//! The blended evidence score uses an **equal-weight 50/50 mix** of the
//! two signals — BOTH signals required; single-signal scores 0.0
//! (spec 023 §R-3 / FR-A-3). A pair carrying only subtitle OR only
//! fingerprint evidence is too weak to classify on its own (spec 022
//! Evidence 2: single-fingerprint pairs landed in the High band via
//! music/jingle false positives), and is demoted to Low so the
//! operator can manually review it. This 50/50 mix is a defensible
//! operational starting point — tune it via spec 011 / operator
//! feedback rather than guessing.
//!
//! Confidence labelling follows data-model.md line 162-170 exactly:
//! `>= 0.75 → High`, `>= 0.60 → Medium`, otherwise `Low`.

use std::collections::HashSet;

use anyhow::Result;
use serde::{Deserialize, Serialize};

use tube_scout_core::types::{ConfidenceLabel, Pair};

/// Caption segment as ingested by spec 013/017 (timeline + text).
///
/// Accepts both the legacy `start_sec`/`end_sec` field names (used by
/// integration test fixtures + the spec 013 design sketch) and the
/// spec 013/017 production ASR writer's `start`/`end` keys (see
/// `services/asr.py::transcribe` line 671). Operator-side transcripts
/// landed before spec 023 use `start`/`end`; the alias keeps the Rust
/// loader compatible without forcing a re-encode of every transcript.
#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct CaptionSegment {
    #[serde(alias = "start")]
    pub start_sec: f64,
    #[serde(alias = "end")]
    pub end_sec: f64,
    pub text: String,
}

/// Per-side inputs to [`evaluate_pair`]. Either component may be absent;
/// when a signal is missing on either side the corresponding score is
/// dropped from the blend.
#[derive(Debug, Clone)]
pub struct SideInputs<'a> {
    pub captions: Option<&'a [CaptionSegment]>,
    pub fingerprint: Option<&'a [u8]>,
}

/// One contiguous matched span (caption side). Both A and B timelines
/// are reported because operators inspect the two videos side-by-side.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct SpanInfo {
    pub start_a: f64,
    pub end_a: f64,
    pub start_b: f64,
    pub end_b: f64,
    pub token_count: usize,
}

/// Tier-2 outcome for a single video pair.
#[derive(Debug, Clone, Serialize)]
pub struct Tier2Outcome {
    /// Blended evidence score in `[0.0, 1.0]`.
    pub evidence_score: f64,
    /// Bucketed label per data-model.md §"Comparison Result".
    pub confidence: ConfidenceLabel,
    /// Contiguous caption spans, sorted by `start_a`. Empty when caption
    /// data is missing on either side.
    pub spans: Vec<SpanInfo>,
}

/// Jaccard similarity threshold for declaring two caption segments
/// "same content" during span finding. Chosen as a coarse heuristic
/// rather than a tuned value — span finding's contract is to surface
/// candidate spans for human review, not to grade them.
const SEGMENT_JACCARD_THRESHOLD: f64 = 0.6;

/// Equal-weight blend coefficient. Documented in module doc.
const SUBTITLE_WEIGHT: f64 = 0.5;
const FINGERPRINT_WEIGHT: f64 = 0.5;

/// High-confidence cutoff per data-model.md §"Comparison Result".
const HIGH_CUTOFF: f64 = 0.75;
/// Medium-confidence cutoff per data-model.md §"Comparison Result".
const MEDIUM_CUTOFF: f64 = 0.60;

/// Evaluate one tier-1-passing pair and return the tier-2 outcome.
///
/// # Arguments
///
/// * `_pair` — the candidate pair (currently unused inside tier 2 but
///   kept on the signature so T042's orchestrator can pass through
///   without re-plumbing later).
/// * `side_a`, `side_b` — caption + fingerprint inputs for each side.
///
/// # Errors
///
/// Currently never returns `Err`; the result type is kept for
/// forward-compatibility with future signal extensions.
pub fn evaluate_pair(
    _pair: &Pair,
    side_a: &SideInputs<'_>,
    side_b: &SideInputs<'_>,
) -> Result<Tier2Outcome> {
    let subtitle = match (side_a.captions, side_b.captions) {
        (Some(a), Some(b)) => Some(subtitle_score_and_spans(a, b)),
        _ => None,
    };

    let fingerprint_score = match (side_a.fingerprint, side_b.fingerprint) {
        (Some(a), Some(b)) => Some(fingerprint_align_score(a, b)),
        _ => None,
    };

    let subtitle_score = subtitle.as_ref().map(|(s, _)| *s);
    let spans = subtitle.map(|(_, spans)| spans).unwrap_or_default();

    let evidence_score = blend(subtitle_score, fingerprint_score);
    let confidence = label_for(evidence_score);

    Ok(Tier2Outcome {
        evidence_score,
        confidence,
        spans,
    })
}

/// Blend subtitle and fingerprint scores into a single evidence score.
///
/// AND policy (spec 023 §R-3 / FR-A-3): both present → equal-weight
/// average; any other combination → 0.0. Single-signal pairs are
/// demoted to Low so the operator can manually review them — without
/// this, fingerprint-only matches drift into the High band on music /
/// jingle overlap (spec 022 Evidence 2).
fn blend(subtitle: Option<f64>, fingerprint: Option<f64>) -> f64 {
    match (subtitle, fingerprint) {
        (Some(s), Some(f)) => SUBTITLE_WEIGHT * s + FINGERPRINT_WEIGHT * f,
        (Some(_), None) => 0.0,
        (None, Some(_)) => 0.0,
        (None, None) => 0.0,
    }
}

/// Bucket an evidence score into a [`ConfidenceLabel`] per data-model.md.
fn label_for(score: f64) -> ConfidenceLabel {
    if score >= HIGH_CUTOFF {
        ConfidenceLabel::High
    } else if score >= MEDIUM_CUTOFF {
        ConfidenceLabel::Medium
    } else {
        ConfidenceLabel::Low
    }
}

/// Tokenise + lowercase a caption segment's text.
///
/// Trailing ASCII punctuation is stripped from each whitespace-split
/// token so that "hello," and "hello" collide in the token set. No
/// stemming, no stop-word removal — span finding's contract is coarse
/// segment-level matching, not full text retrieval.
fn tokenise(text: &str) -> Vec<String> {
    text.split_whitespace()
        .map(|t| {
            t.trim_matches(|c: char| c.is_ascii_punctuation())
                .to_lowercase()
        })
        .filter(|t| !t.is_empty())
        .collect()
}

/// Jaccard similarity of two token sets, in `[0.0, 1.0]`.
///
/// Returns 0.0 when both sets are empty — an empty caption segment
/// carries no signal and must not promote a match.
fn jaccard(a: &HashSet<String>, b: &HashSet<String>) -> f64 {
    if a.is_empty() && b.is_empty() {
        return 0.0;
    }
    let intersection = a.intersection(b).count() as f64;
    let union = a.union(b).count() as f64;
    intersection / union
}

/// Compute the subtitle score and emit one `SpanInfo` per contiguous
/// run of matched segments.
///
/// Algorithm: build per-segment token sets for each side, mark every
/// `(i, j)` whose Jaccard ≥ [`SEGMENT_JACCARD_THRESHOLD`] as a match,
/// then collapse consecutive matches into "spans" where both `i` and
/// `j` increase by 1 simultaneously. The longest span's combined token
/// count divides `min(total_tokens_a, total_tokens_b)` to yield the
/// score. All spans are returned (not just the longest) so operators
/// can review every reused region.
fn subtitle_score_and_spans(
    captions_a: &[CaptionSegment],
    captions_b: &[CaptionSegment],
) -> (f64, Vec<SpanInfo>) {
    let tokens_a: Vec<Vec<String>> = captions_a.iter().map(|c| tokenise(&c.text)).collect();
    let tokens_b: Vec<Vec<String>> = captions_b.iter().map(|c| tokenise(&c.text)).collect();
    let sets_a: Vec<HashSet<String>> = tokens_a
        .iter()
        .map(|toks| toks.iter().cloned().collect())
        .collect();
    let sets_b: Vec<HashSet<String>> = tokens_b
        .iter()
        .map(|toks| toks.iter().cloned().collect())
        .collect();

    let total_a: usize = tokens_a.iter().map(|t| t.len()).sum();
    let total_b: usize = tokens_b.iter().map(|t| t.len()).sum();
    let denom = total_a.min(total_b);
    if denom == 0 {
        return (0.0, Vec::new());
    }

    // Walk both sides with two cursors, greedily extending the current
    // run whenever the next-pair Jaccard clears the threshold. This is
    // an O(N*M) worst-case search constrained to monotonic advances —
    // sufficient for span-level matching of a few hundred segments per
    // side per research.md (no spec target above this scale).
    let mut spans: Vec<SpanInfo> = Vec::new();
    let mut longest_token_count: usize = 0;

    let mut i: usize = 0;
    while i < captions_a.len() {
        // Find the first `j` that matches `i`.
        let j_opt: Option<usize> = sets_b
            .iter()
            .position(|set_b| jaccard(&sets_a[i], set_b) >= SEGMENT_JACCARD_THRESHOLD);
        let Some(mut j) = j_opt else {
            i += 1;
            continue;
        };

        // Extend the run while both sides keep matching.
        let start_i = i;
        let start_j = j;
        let mut run_tokens: usize = tokens_a[i].len() + tokens_b[j].len();
        loop {
            let next_i = i + 1;
            let next_j = j + 1;
            if next_i >= captions_a.len() || next_j >= captions_b.len() {
                break;
            }
            if jaccard(&sets_a[next_i], &sets_b[next_j]) >= SEGMENT_JACCARD_THRESHOLD {
                i = next_i;
                j = next_j;
                run_tokens += tokens_a[i].len() + tokens_b[j].len();
            } else {
                break;
            }
        }

        // Average token count across both sides of the span (truncated
        // by integer division). The longest-span normalisation
        // denominator is `min(total_a, total_b)` so the public token
        // count metric is reported as an average rather than the smaller
        // side — operators inspect both timelines and the average
        // mirrors that symmetry.
        let run_tokens_avg = run_tokens / 2;
        if run_tokens_avg > longest_token_count {
            longest_token_count = run_tokens_avg;
        }

        spans.push(SpanInfo {
            start_a: captions_a[start_i].start_sec,
            end_a: captions_a[i].end_sec,
            start_b: captions_b[start_j].start_sec,
            end_b: captions_b[j].end_sec,
            token_count: run_tokens_avg,
        });

        i += 1;
    }

    spans.sort_by(|x, y| x.start_a.partial_cmp(&y.start_a).unwrap_or(std::cmp::Ordering::Equal));

    let score = (longest_token_count as f64 / denom as f64).clamp(0.0, 1.0);
    (score, spans)
}

/// Sliding-window minimum hamming distance between two byte slices.
///
/// The shorter slice slides byte-by-byte across the longer one. At each
/// offset, the per-byte XOR+popcount hamming distance is computed over
/// the overlapping region; the minimum across all offsets is returned.
/// When the two slices have equal length, the result is the standard
/// fixed-position hamming distance.
fn sliding_hamming(a: &[u8], b: &[u8]) -> u64 {
    if a.is_empty() || b.is_empty() {
        // Degenerate case — return the maximum possible hamming over
        // the longer slice so the score reflects "no overlap".
        return (8 * a.len().max(b.len())) as u64;
    }
    let (short, long) = if a.len() <= b.len() { (a, b) } else { (b, a) };
    let max_offset = long.len() - short.len();
    let mut min_dist: u64 = u64::MAX;
    for offset in 0..=max_offset {
        let mut dist: u64 = 0;
        for k in 0..short.len() {
            dist += (short[k] ^ long[offset + k]).count_ones() as u64;
        }
        if dist < min_dist {
            min_dist = dist;
        }
    }
    min_dist
}

/// Fingerprint alignment score in `[0.0, 1.0]`.
///
/// Defined as `1.0 - sliding_hamming / (8 * min(len_a, len_b))`. The
/// denominator is the theoretical maximum sliding-window hamming over
/// the *shorter* slice (every bit of the shorter slice differs from
/// its overlap). Identical fingerprints yield 1.0; maximally different
/// fingerprints yield 0.0 regardless of length disparity. Spec 023
/// §R-2 / FR-A-1: `min_len` is required for length-invariant scoring
/// — the prior `max_len` formulation inflated short-vs-long pairs
/// into the High band (spec 022 Evidence 1).
fn fingerprint_align_score(a: &[u8], b: &[u8]) -> f64 {
    let min_len = a.len().min(b.len());
    if min_len == 0 {
        return 0.0;
    }
    let dist = sliding_hamming(a, b) as f64;
    let max_bits = (8 * min_len) as f64;
    (1.0 - dist / max_bits).clamp(0.0, 1.0)
}

#[cfg(test)]
mod tests {
    //! Tier 2 unit contract (spec 023 AND-blend policy):
    //!
    //! 1. Identical fingerprints + NO captions → score=0.0, Low (AND).
    //! 2. Identical captions + NO fingerprints → score=0.0, Low (AND).
    //! 3. Identical on both signals → score=1.0, High.
    //! 4. Orthogonal captions + opposite fingerprints → score≈0.0, Low.
    //! 5. Half-overlapping signals → score in [0.60, 0.75), Medium.
    //! 6. Both signals missing → score=0.0, Low.
    //! 7. Sliding-window detects offset-shifted fingerprints.
    //! 8. SpanInfo emitted for contiguous caption matches.
    //!
    //! Plus a handful of helper-level sanity checks (jaccard, tokenise,
    //! label_for) to keep the building blocks honest.
    use super::*;

    fn caption(start: f64, end: f64, text: &str) -> CaptionSegment {
        CaptionSegment {
            start_sec: start,
            end_sec: end,
            text: text.to_string(),
        }
    }

    fn pair_ab() -> Pair {
        Pair::new("vid_a".to_string(), "vid_b".to_string())
    }

    #[test]
    fn test_identical_fingerprints_zero_captions_yields_low_under_and_policy() {
        // Spec 023 §R-3 AND policy: fingerprint-only pair → score 0.0,
        // Low. Previously this case scored 1.0 / High under the
        // single-signal pass-through blend (spec 022 Evidence 2 false
        // positive path).
        let fp = vec![0xAB; 64];
        let side_a = SideInputs {
            captions: None,
            fingerprint: Some(&fp),
        };
        let side_b = SideInputs {
            captions: None,
            fingerprint: Some(&fp),
        };
        let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 ok");
        assert!(
            out.evidence_score.abs() < 1e-9,
            "single-fingerprint signal must score 0.0 under AND policy, got {}",
            out.evidence_score
        );
        assert_eq!(out.confidence, ConfidenceLabel::Low);
        assert!(out.spans.is_empty(), "no captions ⇒ no spans");
    }

    #[test]
    fn test_identical_captions_zero_fingerprints_yields_low_under_and_policy() {
        // Spec 023 §R-3 AND policy: subtitle-only pair → score 0.0,
        // Low. Spans are still emitted for operator review surface but
        // the confidence label is demoted.
        let caps = vec![
            caption(0.0, 5.0, "machine learning is a field of study"),
            caption(5.0, 10.0, "neural networks learn from data"),
        ];
        let side_a = SideInputs {
            captions: Some(&caps),
            fingerprint: None,
        };
        let side_b = SideInputs {
            captions: Some(&caps),
            fingerprint: None,
        };
        let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 ok");
        assert!(
            out.evidence_score.abs() < 1e-9,
            "single-subtitle signal must score 0.0 under AND policy, got {}",
            out.evidence_score
        );
        assert_eq!(out.confidence, ConfidenceLabel::Low);
        assert!(!out.spans.is_empty(), "spans emitted for operator review");
    }

    #[test]
    fn test_identical_both_signals_yields_high_confidence() {
        let caps = vec![caption(0.0, 5.0, "hello world hello world")];
        let fp = vec![0x12, 0x34, 0x56, 0x78];
        let side_a = SideInputs {
            captions: Some(&caps),
            fingerprint: Some(&fp),
        };
        let side_b = SideInputs {
            captions: Some(&caps),
            fingerprint: Some(&fp),
        };
        let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 ok");
        assert!((out.evidence_score - 1.0).abs() < 1e-9);
        assert_eq!(out.confidence, ConfidenceLabel::High);
    }

    #[test]
    fn test_no_match_yields_low_confidence() {
        // Disjoint captions; opposite-bit fingerprints of equal length.
        let caps_a = vec![caption(0.0, 5.0, "alpha beta gamma delta")];
        let caps_b = vec![caption(0.0, 5.0, "epsilon zeta eta theta")];
        let fp_a = vec![0x00; 16];
        let fp_b = vec![0xFF; 16];
        let side_a = SideInputs {
            captions: Some(&caps_a),
            fingerprint: Some(&fp_a),
        };
        let side_b = SideInputs {
            captions: Some(&caps_b),
            fingerprint: Some(&fp_b),
        };
        let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 ok");
        assert!(
            out.evidence_score < 0.1,
            "expected near-zero, got {}",
            out.evidence_score
        );
        assert_eq!(out.confidence, ConfidenceLabel::Low);
    }

    #[test]
    fn test_partial_match_yields_medium_confidence() {
        // Caption side: 2 of 4 segments overlap perfectly → subtitle
        // score ≈ overlap_tokens / min_total_tokens. Per side: 4 segs,
        // each with 4 tokens = 16 tokens total. 2 matched segs = 8
        // tokens → subtitle score 8/16 = 0.5.
        //
        // Fingerprint side: equal-length blobs differing in 25% of
        // bits → score = 1 - 0.25 = 0.75.
        //
        // Blend: 0.5 * 0.5 + 0.5 * 0.75 = 0.625 → Medium.
        let caps_a = vec![
            caption(0.0, 5.0, "alpha alpha alpha alpha"),
            caption(5.0, 10.0, "beta beta beta beta"),
            caption(10.0, 15.0, "shared one two three"),
            caption(15.0, 20.0, "shared four five six"),
        ];
        let caps_b = vec![
            caption(0.0, 5.0, "gamma gamma gamma gamma"),
            caption(5.0, 10.0, "delta delta delta delta"),
            caption(10.0, 15.0, "shared one two three"),
            caption(15.0, 20.0, "shared four five six"),
        ];
        // 16 bytes (128 bits). 32 bits differ = 25% → score = 0.75.
        // fp_a: 4 bytes of 0xFF + 12 bytes of 0x00. fp_b: all 0x00.
        // → XOR contributes 8 bits each in the first 4 bytes = 32 bits.
        let mut fp_a = vec![0x00_u8; 16];
        let fp_b = vec![0x00_u8; 16];
        for byte in fp_a.iter_mut().take(4) {
            *byte = 0xFF;
        }

        let side_a = SideInputs {
            captions: Some(&caps_a),
            fingerprint: Some(&fp_a),
        };
        let side_b = SideInputs {
            captions: Some(&caps_b),
            fingerprint: Some(&fp_b),
        };
        let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 ok");
        assert!(
            (0.60..0.75).contains(&out.evidence_score),
            "expected medium band, got {}",
            out.evidence_score
        );
        assert_eq!(out.confidence, ConfidenceLabel::Medium);
    }

    #[test]
    fn test_both_sides_missing_returns_zero_score() {
        let side_a = SideInputs {
            captions: None,
            fingerprint: None,
        };
        let side_b = SideInputs {
            captions: None,
            fingerprint: None,
        };
        let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 ok");
        assert_eq!(out.evidence_score, 0.0);
        assert_eq!(out.confidence, ConfidenceLabel::Low);
        assert!(out.spans.is_empty());
    }

    #[test]
    fn test_sliding_window_finds_minimum_hamming() {
        // fp_b = fp_a shifted right by 2 bytes (prefix padding). The
        // sliding window should align them with zero hamming over the
        // 8-byte overlap.
        let fp_a = vec![0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0xFF, 0x11, 0x22];
        let fp_b = vec![
            0x00, 0x00, 0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0xFF, 0x11, 0x22,
        ];
        let dist = sliding_hamming(&fp_a, &fp_b);
        assert_eq!(
            dist, 0,
            "sliding window must find the zero-hamming alignment"
        );
        let score = fingerprint_align_score(&fp_a, &fp_b);
        assert!(
            score > 0.99,
            "offset-shifted fp should score near 1.0, got {}",
            score
        );
    }

    #[test]
    fn test_span_info_emitted_for_contiguous_match() {
        let caps_a = vec![
            caption(0.0, 5.0, "intro intro intro"),
            caption(5.0, 10.0, "shared part one alpha"),
            caption(10.0, 15.0, "shared part two beta"),
            caption(15.0, 20.0, "outro outro outro"),
        ];
        let caps_b = vec![
            caption(100.0, 105.0, "different different different"),
            caption(105.0, 110.0, "shared part one alpha"),
            caption(110.0, 115.0, "shared part two beta"),
            caption(115.0, 120.0, "ending ending ending"),
        ];
        let side_a = SideInputs {
            captions: Some(&caps_a),
            fingerprint: None,
        };
        let side_b = SideInputs {
            captions: Some(&caps_b),
            fingerprint: None,
        };
        let out = evaluate_pair(&pair_ab(), &side_a, &side_b).expect("tier2 ok");
        assert!(!out.spans.is_empty(), "expected at least one matched span");
        let span = &out.spans[0];
        assert!((span.start_a - 5.0).abs() < 1e-9);
        assert!((span.end_a - 15.0).abs() < 1e-9);
        assert!((span.start_b - 105.0).abs() < 1e-9);
        assert!((span.end_b - 115.0).abs() < 1e-9);
        assert!(span.token_count > 0);
    }

    // ---------- Helper-level sanity checks ----------

    #[test]
    fn test_label_for_boundaries() {
        assert_eq!(label_for(1.0), ConfidenceLabel::High);
        assert_eq!(label_for(0.75), ConfidenceLabel::High);
        assert_eq!(label_for(0.7499), ConfidenceLabel::Medium);
        assert_eq!(label_for(0.60), ConfidenceLabel::Medium);
        assert_eq!(label_for(0.5999), ConfidenceLabel::Low);
        assert_eq!(label_for(0.0), ConfidenceLabel::Low);
    }

    #[test]
    fn test_jaccard_basic() {
        let a: HashSet<String> = ["one", "two", "three"].iter().map(|s| s.to_string()).collect();
        let b: HashSet<String> = ["two", "three", "four"].iter().map(|s| s.to_string()).collect();
        // intersection = {two, three} = 2; union = {one, two, three, four} = 4
        assert!((jaccard(&a, &b) - 0.5).abs() < 1e-9);
    }

    #[test]
    fn test_tokenise_strips_trailing_punctuation_and_lowercases() {
        let toks = tokenise("Hello, World! foo");
        assert_eq!(toks, vec!["hello", "world", "foo"]);
    }
}
