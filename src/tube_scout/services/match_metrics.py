"""Match-span derived metrics for spec 024 enrichment (T025).

Implements the i6/i7/i8 formulas from
``contracts/enrichment_columns.md`` lines 18-39. The functions are
pure (no DB or filesystem access) and consume :class:`MatchSpan`
objects produced by the spec 023 ``match_spans`` table.
"""

from __future__ import annotations

import math

from tube_scout.models.reuse_v2 import MatchSpan


def compute_i6_longest_contiguous(spans: list[MatchSpan]) -> float:
    """Return the longest contiguous match length in seconds.

    Per contracts/enrichment_columns.md:
        i6 = max(span.end_a - span.start_a) for span in spans, default 0

    Args:
        spans: All matching spans for one comparison pair.

    Returns:
        Largest ``end_a_seconds - start_a_seconds`` value across the
        spans, or ``0.0`` when ``spans`` is empty.
    """
    if not spans:
        return 0.0
    return max(span.end_a_seconds - span.start_a_seconds for span in spans)


def compute_i7_distribution_dispersion(
    spans: list[MatchSpan],
    video_length_seconds: float,
    buckets: int = 10,
) -> float:
    """Return the i7 dispersion score in [0.0, 1.0] (1=uniform, 0=clustered).

    Per contracts/enrichment_columns.md:
        buckets = [count of spans whose midpoint falls in bucket i]
        i7 = 1 - (std(buckets) / max(mean(buckets), 1))

    Args:
        spans: All matching spans for one comparison pair.
        video_length_seconds: Length of video A in seconds (used to
            assign each span midpoint to a bucket). Must be > 0.
        buckets: Number of equal-width buckets to split video A into.
            Default 10 per spec 011 권위.

    Returns:
        Uniformity score in [0.0, 1.0]. Returns ``0.0`` when there are
        no spans or ``video_length_seconds <= 0``.
    """
    if not spans or video_length_seconds <= 0 or buckets <= 0:
        return 0.0

    counts = [0] * buckets
    bucket_width = video_length_seconds / buckets
    for span in spans:
        midpoint = (span.start_a_seconds + span.end_a_seconds) / 2.0
        idx = int(midpoint / bucket_width)
        if idx < 0:
            idx = 0
        elif idx >= buckets:
            idx = buckets - 1
        counts[idx] += 1

    mean = sum(counts) / len(counts)
    if mean <= 0:
        return 0.0
    variance = sum((c - mean) ** 2 for c in counts) / len(counts)
    stddev = math.sqrt(variance)
    ratio = stddev / max(mean, 1.0)
    return max(0.0, min(1.0, 1.0 - ratio))


def compute_i8_position_diversity(
    spans: list[MatchSpan],
    video_length_seconds: float,
) -> float:
    """Return the i8 position-diversity score in [0.0, 1.0].

    Per contracts/enrichment_columns.md:
        Split video into 3 equal thirds. covered_thirds = thirds that
        contain at least 1 span midpoint. i8 = len(covered_thirds) / 3.

    Args:
        spans: All matching spans for one comparison pair.
        video_length_seconds: Length of video A in seconds. Must be > 0.

    Returns:
        Diversity score in {0.0, 1/3, 2/3, 1.0}. Returns ``0.0`` when
        ``spans`` is empty or ``video_length_seconds <= 0``.
    """
    if not spans or video_length_seconds <= 0:
        return 0.0

    third_width = video_length_seconds / 3.0
    covered: set[int] = set()
    for span in spans:
        midpoint = (span.start_a_seconds + span.end_a_seconds) / 2.0
        idx = int(midpoint / third_width)
        if idx < 0:
            idx = 0
        elif idx > 2:
            idx = 2
        covered.add(idx)
    return len(covered) / 3.0
