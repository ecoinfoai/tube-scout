"""Suspicion-score + grade-mapping service for spec 024 enrichment (T024).

Implements the spec 011 권위 weighted-composite + grade-bucket logic
documented in ``contracts/enrichment_columns.md`` lines 84-132.

The two public entries are pure functions — no DB or filesystem
access. Callers normalise the input indicators per the table in
contracts/enrichment_columns.md (i1/i2 already in [0, 1]; i3 capped at
1.0; i4 / i5 / i6 normalised against video-length anchors) so the
weighted sum stays in [0, 100].
"""

from __future__ import annotations

from typing import Literal

from tube_scout.models.reuse_v2 import LayerAttribution, PolicyConfig

Grade = Literal["critical", "high", "moderate", "normal"]


def _layer_c_demoted(layer_attribution: list[LayerAttribution]) -> bool:
    """Return True iff Layer C action == 'demoted' in the attribution list."""
    return any(
        la.layer == "C" and la.action == "demoted" for la in layer_attribution
    )


def _normalize_indicators(
    *,
    i1_cosine: float,
    i2_subtitle_jaccard: float,
    i3_change_rate: float,
    i4_new_term_count: int,
    i5_duration_diff_seconds: float,
    i6_longest_contiguous_seconds: float,
    i7_distribution_dispersion: float,
    i8_position_diversity: float,
    duration_a_seconds: float,
    duration_b_seconds: float,
    total_terms_b: int,
    unavailable_indicators: frozenset[str] = frozenset(),
) -> dict[str, float]:
    """Normalise indicators to [0, 1] per contracts/enrichment_columns.md.

    ``unavailable_indicators`` lists indicator keys whose underlying
    signal cannot be trusted for this pair (e.g. i3/i4 placeholders
    pending the spec 025 NLP layer, or duration-normalised i5/i6 when
    duration metadata is absent). Each such key is forced to ``0.0`` so
    it contributes nothing — see the inline note below for why this
    matters for the *inverted* drift indicators.
    """
    min_duration = max(min(duration_a_seconds, duration_b_seconds), 1.0)
    i4_total = max(total_terms_b, 1)
    # Spec 011 (tasks.md T038a): i3 / i4 / i5 are *drift* indicators — low
    # drift means higher reuse suspicion. The composite formula keeps every
    # weighted term positive by *inverting* drift indicators before applying
    # the weight (so whole-week-identical reuse with i3=i4=i5=0 contributes
    # the FULL drift weight to suspicion).
    i3_norm = max(0.0, min(1.0, i3_change_rate))
    i4_norm = max(0.0, min(1.0, i4_new_term_count / i4_total))
    i5_norm = max(0.0, min(1.0, i5_duration_diff_seconds / min_duration))
    norm = {
        "i1": max(0.0, min(1.0, i1_cosine)),
        "i2": max(0.0, min(1.0, i2_subtitle_jaccard)),
        "i3": 1.0 - i3_norm,
        "i4": 1.0 - i4_norm,
        "i5": 1.0 - i5_norm,
        "i6": max(0.0, min(1.0, i6_longest_contiguous_seconds / min_duration)),
        "i7": max(0.0, min(1.0, i7_distribution_dispersion)),
        "i8": max(0.0, min(1.0, i8_position_diversity)),
    }
    # spec 024 fix: an indicator marked *unavailable* contributes 0.0 —
    # NOT its inverted-from-zero full weight. The drift indicators i3/i4/i5
    # are inverted above (1 - norm), so a placeholder zero (i3=i4=0) would
    # otherwise resolve to 1.0 and floor a fixed +weight onto EVERY pair's
    # suspicion score (i3+i4 = +15 pts by default), inflating grades. Same
    # for duration-normalised i5/i6 when duration metadata is missing.
    for key in unavailable_indicators:
        if key in norm:
            norm[key] = 0.0
    return norm


def compute_suspicion_score(
    *,
    i1_cosine: float,
    i2_subtitle_jaccard: float,
    i3_change_rate: float,
    i4_new_term_count: int,
    i5_duration_diff_seconds: float,
    i6_longest_contiguous_seconds: float,
    i7_distribution_dispersion: float,
    i8_position_diversity: float,
    duration_a_seconds: float,
    duration_b_seconds: float,
    total_terms_b: int,
    layer_attribution: list[LayerAttribution],
    policy: PolicyConfig,
    unavailable_indicators: frozenset[str] = frozenset(),
) -> float:
    """Return the spec 011 권위 weighted suspicion score in [0.0, 100.0].

    Note: Layer A *excluded* pairs do not call this function — the
    orchestrator handles them with ``suspicion_score = None``. Layer C
    *demoted* pairs keep their raw score; the demotion is applied in
    :func:`map_grade`.

    Args:
        i1_cosine: tier1_cosine_score in [0, 1].
        i2_subtitle_jaccard: tier2 subtitle Jaccard in [0, 1].
        i3_change_rate: segment-level edit ratio in [0, ∞)
            (clipped to [0, 1] inside).
        i4_new_term_count: Count of B-side terms absent from A.
        i5_duration_diff_seconds: ``|dur_a - dur_b|`` in seconds.
        i6_longest_contiguous_seconds: Pre-normalisation i6 value.
        i7_distribution_dispersion: Already in [0, 1] (or clipped).
        i8_position_diversity: Already in [0, 1] (or clipped).
        duration_a_seconds: Video A duration (for i5/i6 normalisation).
        duration_b_seconds: Video B duration (for i5/i6 normalisation).
        total_terms_b: Total term count in video B (for i4 ratio).
        layer_attribution: Layer A/B/C/D attribution list (Layer C
            demote affects :func:`map_grade`, NOT this function).
        policy: :class:`PolicyConfig` carrying ``suspicion_score_weights``.
        unavailable_indicators: Indicator keys (e.g. ``{"i3", "i4"}``)
            whose underlying signal is not trustworthy for this pair;
            each is forced to ``0.0`` contribution rather than its
            inverted-from-zero full weight (spec 024 floor fix).

    Returns:
        Weighted composite in [0.0, 100.0]. Clamped at the boundary.

    Raises:
        ValueError: ``policy.suspicion_score_weights`` does not sum to
            100 (delegated to ``PolicyConfig`` validator at construction).
    """
    weights = policy.suspicion_score_weights
    norm = _normalize_indicators(
        i1_cosine=i1_cosine,
        i2_subtitle_jaccard=i2_subtitle_jaccard,
        i3_change_rate=i3_change_rate,
        i4_new_term_count=i4_new_term_count,
        i5_duration_diff_seconds=i5_duration_diff_seconds,
        i6_longest_contiguous_seconds=i6_longest_contiguous_seconds,
        i7_distribution_dispersion=i7_distribution_dispersion,
        i8_position_diversity=i8_position_diversity,
        duration_a_seconds=duration_a_seconds,
        duration_b_seconds=duration_b_seconds,
        total_terms_b=total_terms_b,
        unavailable_indicators=unavailable_indicators,
    )
    raw = sum(weights[k] * norm[k] for k in norm)
    return max(0.0, min(100.0, raw))


def map_grade(
    suspicion_score: float,
    layer_attribution: list[LayerAttribution],
    policy: PolicyConfig,
) -> Grade:
    """Bucket a suspicion score into one of {critical, high, moderate, normal}.

    Layer C demotion (gradual-evolution) drops the bucket by one step:

    * critical → moderate
    * high     → moderate
    * moderate → normal

    Args:
        suspicion_score: Score in [0.0, 100.0] from
            :func:`compute_suspicion_score`.
        layer_attribution: Layer A/B/C/D attribution list — checked for
            a ``layer='C', action='demoted'`` entry.
        policy: :class:`PolicyConfig` carrying ``grade_thresholds``
            (critical / high / moderate, descending).

    Returns:
        One of ``"critical"`` / ``"high"`` / ``"moderate"`` / ``"normal"``.

    Raises:
        ValueError: ``suspicion_score`` is outside [0, 100].
    """
    if not 0.0 <= suspicion_score <= 100.0:
        raise ValueError(
            "suspicion_score out of range: "
            f"{suspicion_score:.4f} (expected 0~100)"
        )

    thresholds = policy.grade_thresholds
    if suspicion_score >= thresholds["critical"]:
        grade: Grade = "critical"
    elif suspicion_score >= thresholds["high"]:
        grade = "high"
    elif suspicion_score >= thresholds["moderate"]:
        grade = "moderate"
    else:
        grade = "normal"

    if _layer_c_demoted(layer_attribution):
        if grade == "critical":
            return "moderate"
        if grade == "high":
            return "moderate"
        if grade == "moderate":
            return "normal"
        # normal: no further demotion
    return grade
