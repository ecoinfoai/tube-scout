"""Unit tests for spec 024 suspicion_score + grade mapping (T017 RED).

Tests the spec 011 권위 invariant: whole-week reuse on its own reaches
the *critical* bucket without additional indicators; scattered different-week
reuse with moderate-strength signals reaches at least the *moderate* bucket.

Implements the contract in contracts/enrichment_columns.md lines 84-132.
"""

from __future__ import annotations

import pytest

from tube_scout.models.reuse_v2 import LayerAttribution, PolicyConfig


def _layer_pass_attribution() -> list[LayerAttribution]:
    """Return a Layer A/B/C/D pass-through attribution sequence."""
    return [
        LayerAttribution(layer="A", action="no-op", reason="passed length check"),
        LayerAttribution(layer="B", action="no-op", reason="no baseline match"),
        LayerAttribution(layer="C", action="no-op", reason="outside evolution band"),
        LayerAttribution(layer="D", action="no-op", reason="no whitelist match"),
    ]


def test_whole_week_reuse_reaches_critical_bucket() -> None:
    """spec 011 invariant: whole-week reuse alone → critical bucket.

    A pair with very high i1/i2 (near-identical caption + cosine) and
    i6 covering essentially the full shorter video should land at
    suspicion >= 80 (critical threshold per default policy).
    """
    from tube_scout.services.reuse_scoring import (
        compute_suspicion_score,
        map_grade,
    )

    policy = PolicyConfig()
    layer_attribution = _layer_pass_attribution()

    score = compute_suspicion_score(
        i1_cosine=0.99,
        i2_subtitle_jaccard=0.98,
        i3_change_rate=0.0,
        i4_new_term_count=0,
        i5_duration_diff_seconds=0.0,
        i6_longest_contiguous_seconds=1900.0,
        i7_distribution_dispersion=0.95,
        i8_position_diversity=1.0,
        duration_a_seconds=1900.0,
        duration_b_seconds=1900.0,
        total_terms_b=200,
        layer_attribution=layer_attribution,
        policy=policy,
    )
    assert 0.0 <= score <= 100.0
    assert score >= 80.0, f"Expected critical (>=80), got {score}"

    grade = map_grade(score, layer_attribution, policy)
    assert grade == "critical"


def test_scattered_different_week_reuse_exceeds_moderate_bucket() -> None:
    """Moderate signals across different-week reuse exceed the moderate bucket.

    Per the spec 011 권위 invariant a meaningful different-week scattered
    pattern with moderate strength must surface above the moderate threshold
    (default 40) — operators must still see these as actionable.
    """
    from tube_scout.services.reuse_scoring import (
        compute_suspicion_score,
        map_grade,
    )

    policy = PolicyConfig()
    layer_attribution = _layer_pass_attribution()

    score = compute_suspicion_score(
        i1_cosine=0.65,
        i2_subtitle_jaccard=0.55,
        i3_change_rate=0.50,
        i4_new_term_count=20,
        i5_duration_diff_seconds=120.0,
        i6_longest_contiguous_seconds=600.0,
        i7_distribution_dispersion=0.6,
        i8_position_diversity=0.66,
        duration_a_seconds=1800.0,
        duration_b_seconds=2000.0,
        total_terms_b=200,
        layer_attribution=layer_attribution,
        policy=policy,
    )
    assert score >= 40.0, f"Expected >= moderate (40), got {score}"

    grade = map_grade(score, layer_attribution, policy)
    assert grade in ("moderate", "high"), f"Expected moderate or high, got {grade}"


def test_layer_c_demote_drops_grade_one_step() -> None:
    """Layer C demotion drops critical → moderate, high → moderate, moderate → normal."""
    from tube_scout.services.reuse_scoring import map_grade

    policy = PolicyConfig()
    demoted_attribution = [
        LayerAttribution(layer="A", action="no-op", reason="passed"),
        LayerAttribution(layer="B", action="no-op", reason="none"),
        LayerAttribution(
            layer="C",
            action="demoted",
            reason="gradual-evolution",
        ),
        LayerAttribution(layer="D", action="no-op", reason="none"),
    ]

    # critical (>=80) → moderate after demote
    assert map_grade(95.0, demoted_attribution, policy) == "moderate"
    # high (60..79) → moderate after demote
    assert map_grade(70.0, demoted_attribution, policy) == "moderate"
    # moderate (40..59) → normal after demote
    assert map_grade(50.0, demoted_attribution, policy) == "normal"


def test_suspicion_score_clamped_to_0_100() -> None:
    """Score is always clamped to [0, 100]."""
    from tube_scout.services.reuse_scoring import compute_suspicion_score

    policy = PolicyConfig()
    layer_attribution = _layer_pass_attribution()

    score = compute_suspicion_score(
        i1_cosine=0.0,
        i2_subtitle_jaccard=0.0,
        i3_change_rate=0.0,
        i4_new_term_count=0,
        i5_duration_diff_seconds=0.0,
        i6_longest_contiguous_seconds=0.0,
        i7_distribution_dispersion=0.0,
        i8_position_diversity=0.0,
        duration_a_seconds=1000.0,
        duration_b_seconds=1000.0,
        total_terms_b=100,
        layer_attribution=layer_attribution,
        policy=policy,
    )
    assert 0.0 <= score <= 100.0


def test_unavailable_indicators_neutralize_placeholder_floor() -> None:
    """spec 024 fix: indicators marked unavailable contribute 0.0, not their
    inverted-from-zero full weight.

    With every raw indicator at 0, the *drift* indicators i3/i4/i5 invert to
    1.0 and floor their weight onto the score (i3+i4+i5 = 10+5+5 = 20 under
    the default policy). Marking i3/i4 unavailable must drop exactly their
    combined weight (15), leaving only i5.
    """
    from tube_scout.services.reuse_scoring import compute_suspicion_score

    policy = PolicyConfig()
    attribution = _layer_pass_attribution()
    common = dict(
        i1_cosine=0.0,
        i2_subtitle_jaccard=0.0,
        i3_change_rate=0.0,
        i4_new_term_count=0,
        i5_duration_diff_seconds=0.0,
        i6_longest_contiguous_seconds=0.0,
        i7_distribution_dispersion=0.0,
        i8_position_diversity=0.0,
        duration_a_seconds=1000.0,
        duration_b_seconds=1000.0,
        total_terms_b=200,
        layer_attribution=attribution,
        policy=policy,
    )
    weights = policy.suspicion_score_weights

    floored = compute_suspicion_score(**common)
    # i3 + i4 + i5 each invert from zero to a full-weight 1.0.
    assert floored == pytest.approx(
        weights["i3"] + weights["i4"] + weights["i5"]
    )

    fixed = compute_suspicion_score(
        **common, unavailable_indicators=frozenset({"i3", "i4"})
    )
    assert fixed == pytest.approx(floored - weights["i3"] - weights["i4"])
    assert fixed < floored
