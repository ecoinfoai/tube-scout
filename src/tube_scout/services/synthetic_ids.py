"""Synthetic / test-fixture video-id detection for the reuse pipeline.

Operators occasionally seed synthetic "ground-truth" videos (e.g. a
deliberate duplicate keyed ``DUPTEST00001``) into a department's data
tree to validate the matching algorithm. Because ``data/`` is local-only
state outside version control, nothing previously stopped such fixtures
from entering the embeddings parquet and contaminating real analysis
output — the spec 024 audit (2026-05-30) found ``DUPTEST00001`` paired
against real nursing videos at cosine=1.0, masquerading as the only
high-confidence reuse hit.

This module centralises the *single* definition of what counts as a
synthetic id so the embedding chokepoint (and any defense-in-depth
caller) filters them consistently.
"""

from __future__ import annotations

# Explicit prefixes only — real YouTube ids are opaque 11-char tokens, so
# a conservative allow-list of operator-chosen synthetic markers avoids
# ever filtering a genuine video. Case-insensitive match on the prefix.
_SYNTHETIC_PREFIXES: tuple[str, ...] = ("DUPTEST", "SYNTHVID", "__TEST")


def is_synthetic_video_id(video_id: str) -> bool:
    """Return True if ``video_id`` is an operator/test synthetic fixture.

    Args:
        video_id: The candidate video identifier.

    Returns:
        True when the id starts with a known synthetic marker prefix and
        must therefore be excluded from production reuse analysis.
    """
    upper = video_id.upper()
    return any(upper.startswith(p.upper()) for p in _SYNTHETIC_PREFIXES)
