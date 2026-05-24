"""Pattern classifier service for spec 011 reuse pattern labelling.

Classifies a comparison pair into one of four reuse patterns based on
I-6 contiguity ratio and week alignment flag.

spec 013 §D adds classify() with RE_RECORDED_SAME_CONTENT and TAIL_UPDATE.
spec 024 T023 adds classify_reuse_pattern_v2() with the contracts/
enrichment_columns.md whole_ratio + week_eq + i7 tie-break formula.
"""

from typing import TYPE_CHECKING, Literal

from tube_scout.models.content import ComparisonResult
from tube_scout.models.reuse_v2 import MatchSpan, PolicyConfig, ReusePatternLabel

if TYPE_CHECKING:
    pass

ReusePatternStr = Literal[
    "whole-same-week",
    "scattered-same-week",
    "whole-different-week",
    "scattered-different-week",
]


def classify_reuse_pattern(
    comparison: ComparisonResult,
    durations: tuple[float, float],
    same_week: bool,
    policy: PolicyConfig,
) -> ReusePatternLabel:
    """Return one of 4 pattern labels using I-6 ratio + I-7 distribution + week flag.

    The whole-vs-scattered decision is based on:
        ratio = i6_longest_contiguous_seconds / min(durations)
        if ratio >= policy.pattern_whole_threshold_ratio → WHOLE, else SCATTERED

    Args:
        comparison: ComparisonResult with i6_longest_contiguous_seconds populated.
        durations: (duration_a, duration_b) in seconds for the two videos.
        same_week: True if both videos are from the same course week.
        policy: PolicyConfig containing pattern_whole_threshold_ratio.

    Returns:
        ReusePatternLabel indicating the pattern classification.

    Raises:
        ValueError: If i6_longest_contiguous_seconds is None.
        ValueError: If both durations are 0 (cannot compute ratio).
    """
    if comparison.i6_longest_contiguous_seconds is None:
        raise ValueError(
            "i6_longest_contiguous_seconds must not be None for pattern classification"
        )

    min_duration = min(durations)
    if min_duration <= 0.0:
        raise ValueError(
            f"duration must be positive to compute contiguity ratio, got {durations}"
        )

    ratio = comparison.i6_longest_contiguous_seconds / min_duration
    is_whole = ratio >= policy.pattern_whole_threshold_ratio

    if is_whole and same_week:
        return ReusePatternLabel.WHOLE_SAME_WEEK
    if is_whole and not same_week:
        return ReusePatternLabel.WHOLE_DIFF_WEEK
    if not is_whole and same_week:
        return ReusePatternLabel.SCATTERED_SAME_WEEK
    return ReusePatternLabel.SCATTERED_DIFF_WEEK


# ─── spec 013 §D: classify() with 6 patterns ─────────────────────────────────


_WHOLE_THRESHOLD_RATIO = 0.80  # i6/min_duration >= this → "whole"


def classify(
    pair: ComparisonResult,
    src_duration: float,
    tgt_duration: float,
    audio_fp_hamming: int | None,
    spans: list[MatchSpan],
    *,
    same_week: bool,
    audio_fp_hamming_threshold: int = 50,
) -> ReusePatternLabel:
    """Classify pair into one of 6 patterns per spec 013 §D decision tree.

    Decision tree (in priority order):
      1. RE_RECORDED_SAME_CONTENT override:
         audio_fp_hamming > threshold AND i2 >= 0.85 AND i6/min_dur >= 0.50
      2. TAIL_UPDATE override:
         i8_first_half >= 0.85 AND i8_second_half <= 0.15
      3. Base classification:
         i6/min_dur >= 0.80 → "whole", else "scattered"
         same_week → "same-week", else "different-week"

    Args:
        pair: ComparisonResult with i6_longest_contiguous_seconds populated.
        src_duration: Source video duration in seconds.
        tgt_duration: Target video duration in seconds.
        audio_fp_hamming: Chromaprint hamming distance, or None if unavailable.
        spans: Matching spans used for i8 half-split calculation.
        same_week: True if both videos are from the same course week.
        audio_fp_hamming_threshold: Hamming distance above which audio is "different".

    Returns:
        ReusePatternLabel for this pair.

    Raises:
        ValueError: If i6_longest_contiguous_seconds is None.
        ValueError: If both durations are 0.
    """
    if pair.i6_longest_contiguous_seconds is None:
        raise ValueError(
            "i6_longest_contiguous_seconds must not be None for pattern classification"
        )

    min_duration = min(src_duration, tgt_duration)
    if min_duration <= 0.0:
        raise ValueError(
            f"duration must be positive to compute contiguity ratio, "
            f"got ({src_duration}, {tgt_duration})"
        )

    i6 = pair.i6_longest_contiguous_seconds

    # Override 1: RE_RECORDED_SAME_CONTENT
    if (
        audio_fp_hamming is not None
        and audio_fp_hamming > audio_fp_hamming_threshold
        and pair.i2_cosine_similarity is not None
        and pair.i2_cosine_similarity >= 0.85
        and i6 / min_duration >= 0.50
    ):
        return ReusePatternLabel.RE_RECORDED_SAME_CONTENT

    # Override 2: TAIL_UPDATE via i8 half-split
    from tube_scout.services.time_axis_indicators import compute_i8_half_split

    i8_first, i8_second = compute_i8_half_split(spans, src_duration)
    if i8_first >= 0.85 and i8_second <= 0.15:
        return ReusePatternLabel.TAIL_UPDATE

    # Base classification
    is_whole = i6 / min_duration >= _WHOLE_THRESHOLD_RATIO
    if is_whole and same_week:
        return ReusePatternLabel.WHOLE_SAME_WEEK
    if is_whole and not same_week:
        return ReusePatternLabel.WHOLE_DIFF_WEEK
    if not is_whole and same_week:
        return ReusePatternLabel.SCATTERED_SAME_WEEK
    return ReusePatternLabel.SCATTERED_DIFF_WEEK


# ─── spec 024 T023: 4-pattern classification with week-equality + i7 tie ────


def classify_reuse_pattern_v2(
    *,
    i6_longest_contiguous_seconds: float,
    i7_distribution_dispersion: float,
    duration_a_seconds: float,
    duration_b_seconds: float,
    week_a: int | None,
    week_b: int | None,
    policy: PolicyConfig,
) -> ReusePatternStr | None:
    """Return one of the 4 spec 011 권위 reuse-pattern strings or None.

    Implements the formula in contracts/enrichment_columns.md lines 67-81:

        whole_ratio = i6 / min(duration_a, duration_b)
        week_eq = (week_a == week_b)
        if whole_ratio >= evolution_band[1]:   prefix = whole
        elif whole_ratio < evolution_band[0]:  prefix = scattered
        else:  # band — i7 tie-break
            prefix = whole if i7 >= gradual_dispersion else scattered
        suffix = same-week if week_eq else different-week

    Args:
        i6_longest_contiguous_seconds: i6 in seconds (>= 0).
        i7_distribution_dispersion: i7 in [0, 1].
        duration_a_seconds: Video A duration in seconds (> 0).
        duration_b_seconds: Video B duration in seconds (> 0).
        week_a: Spec 011 ``week_number`` for video A. ``None`` means
            metadata absent — function returns ``None`` (unclassified).
        week_b: Spec 011 ``week_number`` for video B. ``None`` means
            metadata absent — function returns ``None`` (unclassified).
        policy: :class:`PolicyConfig` carrying
            ``layer_c_evolution_band`` and ``layer_c_gradual_dispersion_threshold``.

    Returns:
        ``"whole-same-week"`` / ``"scattered-same-week"`` /
        ``"whole-different-week"`` / ``"scattered-different-week"`` /
        ``None`` (when either ``week_a`` or ``week_b`` is None).

    Raises:
        ValueError: ``duration_a_seconds`` or ``duration_b_seconds`` is
            non-positive.
    """
    if week_a is None or week_b is None:
        return None
    if duration_a_seconds <= 0 or duration_b_seconds <= 0:
        raise ValueError(
            "duration_a_seconds and duration_b_seconds must be positive, "
            f"got ({duration_a_seconds}, {duration_b_seconds})"
        )

    min_duration = min(duration_a_seconds, duration_b_seconds)
    whole_ratio = i6_longest_contiguous_seconds / min_duration
    band_low, band_high = policy.layer_c_evolution_band

    if whole_ratio >= band_high:
        prefix = "whole"
    elif whole_ratio < band_low:
        prefix = "scattered"
    else:
        # In evolution band — i7 tie-break per spec 011 FR-009.
        prefix = (
            "whole"
            if i7_distribution_dispersion
            >= policy.layer_c_gradual_dispersion_threshold
            else "scattered"
        )

    suffix = "same-week" if week_a == week_b else "different-week"
    label: ReusePatternStr = f"{prefix}-{suffix}"  # type: ignore[assignment]
    return label
