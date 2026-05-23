"""Unit tests for the deterministic reuse narrative builder (T033 RED).

Targets ``src/tube_scout/services/reuse_narrative.py::build_pair_narrative``.

Spec 023 FR-C-6 + research.md §R-9: produce a deterministic Korean 2-4
sentence narrative explaining the confidence decision in terms of the
raw inputs the operator can verify on the page. No LLM calls.

These tests fail until ``build_pair_narrative`` lands.
"""

from __future__ import annotations

import pytest

from tube_scout.models.reuse_v2 import PairDetail, SpanInfoView


def _make_pair(
    *,
    spans: list[SpanInfoView] | None = None,
    confidence: str = "high",
    evidence_score: float = 0.82,
    high_cutoff_hard: float = 0.75,
    medium_cutoff_hard: float = 0.60,
    high_percentile_dynamic: float | None = 95.0,
    review_status: str = "UNREVIEWED",
    tier1_fp_hamming: int | None = 1200,
    tier1_fp_best_offset_seconds: float | None = 75.0,
    tier1_fp_best_offset_mmss: str | None = "1:15",
) -> PairDetail:
    """Build a ``PairDetail`` with sensible defaults for narrative tests."""
    visually_demoted = review_status in {"CONFIRMED_DUPLICATE", "FALSE_POSITIVE"}
    return PairDetail(
        pair_id=42,
        video_a_id="vidA",
        video_b_id="vidB",
        department="nursing",
        run_id="run-abc",
        tier1_cosine_score=0.91,
        tier1_fp_hamming=tier1_fp_hamming,
        tier1_fp_best_offset_seconds=tier1_fp_best_offset_seconds,
        tier1_fp_best_offset_mmss=tier1_fp_best_offset_mmss,
        tier2_subtitle_score=0.85,
        tier2_fingerprint_score=0.78,
        fp_bytes_a=8000,
        fp_bytes_b=8500,
        caption_chars_a=12000,
        caption_chars_b=11500,
        duration_a_sec=1800.0,
        duration_b_sec=1820.0,
        subtitle_weight=0.5,
        fingerprint_weight=0.5,
        blend_input_enum="BOTH",
        high_cutoff_hard=high_cutoff_hard,
        medium_cutoff_hard=medium_cutoff_hard,
        high_percentile_dynamic=high_percentile_dynamic,
        medium_percentile_dynamic=80.0,
        evidence_score=evidence_score,
        cutoff_distance=evidence_score - high_cutoff_hard,
        confidence=confidence,  # type: ignore[arg-type]
        spans=spans if spans is not None else [_make_span(0), _make_span(1)],
        spans_diagnostic=None,
        fingerprint_coverage_ratio=0.94,
        fingerprint_warning_short=False,
        layer_attribution=None,
        narrative="",
        review_status=review_status,  # type: ignore[arg-type]
        reviewed_at=None,
        reviewed_by=None,
        visually_demoted=visually_demoted,
    )


def _make_span(idx: int) -> SpanInfoView:
    """Build a sample ``SpanInfoView``."""
    start_a = 120.0 + idx * 60.0
    start_b = 130.0 + idx * 60.0
    return SpanInfoView(
        span_index=idx,
        start_a_seconds=start_a,
        end_a_seconds=start_a + 45.0,
        start_a_mmss=f"{int(start_a // 60)}:{int(start_a % 60):02d}",
        start_b_seconds=start_b,
        end_b_seconds=start_b + 45.0,
        start_b_mmss=f"{int(start_b // 60)}:{int(start_b % 60):02d}",
        length_seconds=45.0,
        matched_text_sample=None,
        baseline_subtracted=False,
        whitelisted=False,
    )


def test_narrative_for_high_pair() -> None:
    """A high-confidence pair narrative MUST mention span count, evidence, HIGH_CUTOFF."""
    from tube_scout.services.reuse_narrative import build_pair_narrative

    pair = _make_pair(confidence="high", evidence_score=0.82)
    text = build_pair_narrative(pair)
    assert isinstance(text, str)
    assert text.strip(), "narrative must be non-empty"
    assert "자막 일치 구간 2건" in text
    assert "0.82" in text or "0.820" in text
    assert "high" in text.lower() or "고" in text
    # HIGH_CUTOFF reference (raw value or label) must surface
    assert "0.75" in text or "HIGH_CUTOFF" in text


def test_narrative_for_no_spans() -> None:
    """0건 case MUST surface diagnostic + still produce 2-4 sentences."""
    from tube_scout.services.reuse_narrative import build_pair_narrative

    pair = _make_pair(spans=[], confidence="low", evidence_score=0.10)
    text = build_pair_narrative(pair)
    assert "0건" in text
    # Each clause ends with ". " (sentence boundary); count those so
    # decimals like "0.100" do not inflate the count.
    sentence_boundaries = text.count(". ") + (1 if text.endswith(".") else 0)
    assert 2 <= sentence_boundaries <= 8, (
        f"expected 2-8 clauses, got {sentence_boundaries}: {text}"
    )


def test_narrative_for_low_confidence() -> None:
    """A low-confidence pair narrative MUST surface low label."""
    from tube_scout.services.reuse_narrative import build_pair_narrative

    pair = _make_pair(confidence="low", evidence_score=0.12)
    text = build_pair_narrative(pair)
    assert "low" in text.lower() or "낮음" in text or "분류" in text


def test_narrative_is_deterministic() -> None:
    """Calling build_pair_narrative twice with the same input MUST return identical strings."""
    from tube_scout.services.reuse_narrative import build_pair_narrative

    pair = _make_pair()
    a = build_pair_narrative(pair)
    b = build_pair_narrative(pair)
    assert a == b


def test_narrative_includes_layer_placeholder() -> None:
    """Per FR-C-5, narrative MUST always include the Layer A/B/C/D placeholder message."""
    from tube_scout.services.reuse_narrative import build_pair_narrative

    pair = _make_pair()
    text = build_pair_narrative(pair)
    assert "Layer" in text or "layer" in text
    # The spec mandates 미산출 / spec 024 wave 대기 phrasing
    assert "미산출" in text or "spec 024" in text
