"""Spec 023 orchestrator helpers — pre/post-worker meta + dynamic label.

This module is the Python boundary that wraps the Rust worker's raw
4-tier output with the spec 023 algorithm-trust controls (R-4 / R-5):

  * :func:`filter_short_duration_pairs` — eager pre-tier1 pair filter
    (FR-A-4) keyed on the per-video duration map.
  * :func:`finalize_run_meta` — post-worker numpy.percentile summary +
    cluster-collapse warning, persisted as
    ``reuse_runs.threshold_distribution_json``.
  * :func:`apply_dynamic_label` — idempotent override of the Rust
    worker's hard-threshold ``comparison_results.confidence`` column
    with the run-scope dynamic percentile label (R-4).

The helpers are intentionally side-effect-free at import time — they
do not pre-open any database connections — so the orchestrator can
wire them into ``run_analyze`` without changing the module-load
order of the spec 019 critical path.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeVar

import numpy as np

from tube_scout.models.reuse_v2 import ThresholdDistribution

__all__ = [
    "DEFAULT_MIN_DURATION_SEC",
    "MetaConfig",
    "apply_dynamic_label",
    "filter_short_duration_pairs",
    "finalize_run_meta",
    "record_pairs_skipped",
]


# Spec 023 R-5: hard floor for the minimum-duration filter.
DEFAULT_MIN_DURATION_SEC: int = 300

# Spec 023 R-4 dynamic percentile cutoffs.
_HIGH_PERCENTILE: float = 95.0
_MEDIUM_PERCENTILE: float = 80.0

# Required keys on every ``ThresholdDistribution.evidence_score_distribution``
# (mirrors the Pydantic v2 validator).
_DIST_KEYS: tuple[str, ...] = (
    "p05",
    "p25",
    "p50",
    "p75",
    "p95",
    "min",
    "max",
    "mean",
    "stddev",
)


# ---------------------------------------------------------------------------
# Config protocol — orchestrator + CLI both satisfy this duck-shape
# ---------------------------------------------------------------------------


class MetaConfig(Protocol):
    """Structural shape consumed by :func:`finalize_run_meta`.

    Both :class:`tube_scout.services.reuse_orchestrator_meta._BasicConfig`
    and the orchestrator's own ``AnalysisInput`` adapter satisfy this.
    """

    high_cutoff_hard: float
    medium_cutoff_hard: float
    min_duration_sec: int


@dataclass(frozen=True)
class _BasicConfig:
    """Convenience config dataclass for in-process orchestrator calls."""

    high_cutoff_hard: float
    medium_cutoff_hard: float
    min_duration_sec: int


# ---------------------------------------------------------------------------
# T025 — filter_short_duration_pairs
# ---------------------------------------------------------------------------


_PairLike = TypeVar("_PairLike")


def filter_short_duration_pairs(
    pairs: Sequence[_PairLike],
    video_meta: dict[str, float],
    min_sec: int,
) -> tuple[list[_PairLike], int]:
    """Drop pairs where ``min(duration_a, duration_b) < min_sec`` (R-5).

    The helper accepts any pair-like that exposes ``.a`` / ``.b`` string
    attributes (canonical orchestrator + Rust worker convention). Pairs
    whose endpoints are missing from ``video_meta`` are passed through
    unchanged so downstream code can surface the "no duration metadata"
    warning separately.

    Args:
        pairs: Input pair sequence (canonical order is preserved).
        video_meta: ``video_id -> duration_sec`` lookup.
        min_sec: Hard floor in seconds; pairs strictly below this floor
            are filtered out. Must be ``>= 0``.

    Returns:
        ``(kept_pairs, skipped_count)`` where ``kept_pairs`` preserves
        the input order and ``skipped_count`` is the integer count of
        dropped pairs.

    Raises:
        ValueError: If ``min_sec`` is negative (Constitution §3.2.1
            boundary input validation).
    """
    if min_sec < 0:
        raise ValueError(
            f"min_sec must be >= 0, got {min_sec} "
            f"(spec 023 R-5 minimum-duration filter)"
        )

    kept: list[_PairLike] = []
    skipped = 0
    for pair in pairs:
        dur_a = video_meta.get(getattr(pair, "a", None))  # type: ignore[arg-type]
        dur_b = video_meta.get(getattr(pair, "b", None))  # type: ignore[arg-type]
        if dur_a is None or dur_b is None:
            # Missing metadata is passed through — Rust worker / orchestrator
            # surfaces a distinct warning channel for that case (FR-A-3
            # None-signal handling is upstream).
            kept.append(pair)
            continue
        if min(dur_a, dur_b) < float(min_sec):
            skipped += 1
            continue
        kept.append(pair)
    return kept, skipped


# ---------------------------------------------------------------------------
# T026 — finalize_run_meta
# ---------------------------------------------------------------------------


def _empty_distribution_payload() -> dict[str, float]:
    """Return a zero-filled distribution placeholder (no NaN propagation)."""
    return {k: 0.0 for k in _DIST_KEYS}


def _distribution_from_scores(scores: Iterable[float]) -> dict[str, float]:
    """Compute the spec 023 evidence-score distribution."""
    arr = np.asarray(list(scores), dtype=float)
    if arr.size == 0:
        return _empty_distribution_payload()
    return {
        "p05": float(np.percentile(arr, 5)),
        "p25": float(np.percentile(arr, 25)),
        "p50": float(np.percentile(arr, 50)),
        "p75": float(np.percentile(arr, 75)),
        "p95": float(np.percentile(arr, 95)),
        "min": float(arr.min()),
        "max": float(arr.max()),
        "mean": float(arr.mean()),
        # ddof=1 matches the spec contract sketch; falls back to 0 when
        # n=1 to avoid NaN (a single-pair run still emits a usable row).
        "stddev": float(arr.std(ddof=1)) if arr.size > 1 else 0.0,
    }


def _build_meta(
    distribution: dict[str, float],
    pairs_skipped: int,
    config: MetaConfig,
) -> ThresholdDistribution:
    """Assemble a :class:`ThresholdDistribution` from the raw payload."""
    cluster_collapse = (
        distribution["p25"] > config.medium_cutoff_hard
    )
    message: str | None = None
    if cluster_collapse:
        message = (
            "Cluster collapse 의심 — evidence 분포 "
            f"P25={distribution['p25']:.3f} 가 "
            f"MEDIUM_CUTOFF={config.medium_cutoff_hard} 보다 높음. "
            "분류기 분리력 부재 가능."
        )
    return ThresholdDistribution(
        high_cutoff_hard=config.high_cutoff_hard,
        medium_cutoff_hard=config.medium_cutoff_hard,
        high_percentile_dynamic=_HIGH_PERCENTILE,
        medium_percentile_dynamic=_MEDIUM_PERCENTILE,
        evidence_score_distribution=distribution,
        cluster_collapse_warning=cluster_collapse,
        cluster_collapse_message=message,
        pairs_skipped_short_duration=pairs_skipped,
        min_duration_sec_applied=config.min_duration_sec,
    )


def finalize_run_meta(
    *,
    db_path: Path,
    run_id: str,
    evidence_scores: Sequence[float] | Iterable[float],
    pairs_skipped: int,
    config: MetaConfig,
) -> ThresholdDistribution:
    """Compute + persist the run-scope threshold + percentile metadata (R-4).

    Args:
        db_path: SQLite v7 database path.
        run_id: Reuse run UUID to update.
        evidence_scores: Run-scope evidence-score samples (one per
            tier2-evaluated pair).
        pairs_skipped: Count of pairs the FR-A-4 filter dropped.
        config: Carries the hard cutoffs and the applied min_duration_sec.

    Returns:
        The persisted :class:`ThresholdDistribution`.

    Raises:
        sqlite3.OperationalError: When the v7 column is missing — the
            CLI's migrate_to_v7 should have run before invocation; this
            error is intentionally surfaced rather than swallowed so the
            operator sees the schema mismatch.
    """
    distribution = _distribution_from_scores(evidence_scores)
    meta = _build_meta(distribution, pairs_skipped, config)
    payload = meta.model_dump_json()
    conn = sqlite3.connect(str(db_path))
    try:
        with conn:
            conn.execute(
                "UPDATE reuse_runs "
                "SET threshold_distribution_json = ? WHERE run_id = ?",
                (payload, run_id),
            )
    finally:
        conn.close()
    return meta


# ---------------------------------------------------------------------------
# Auxiliary helper for T018 — record_pairs_skipped (light-weight setter)
# ---------------------------------------------------------------------------


def record_pairs_skipped(
    *,
    db_path: Path,
    run_id: str,
    pairs_skipped: int,
) -> None:
    """Persist ``pairs_skipped_short_duration`` early in the run lifecycle.

    Used when the orchestrator wants to record the skip count *before*
    the Rust worker has produced any evidence scores (e.g. when every
    pair was filtered out by R-5). The payload is the empty distribution
    placeholder so the JSON contract stays well-formed.

    Args:
        db_path: SQLite v7 database path.
        run_id: Reuse run UUID to update.
        pairs_skipped: Count of pairs the FR-A-4 filter dropped.
    """
    config = _BasicConfig(
        high_cutoff_hard=0.75,
        medium_cutoff_hard=0.60,
        min_duration_sec=DEFAULT_MIN_DURATION_SEC,
    )
    distribution = _empty_distribution_payload()
    meta = _build_meta(distribution, pairs_skipped, config)
    conn = sqlite3.connect(str(db_path))
    try:
        with conn:
            conn.execute(
                "UPDATE reuse_runs "
                "SET threshold_distribution_json = ? WHERE run_id = ?",
                (meta.model_dump_json(), run_id),
            )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# T027 — apply_dynamic_label
# ---------------------------------------------------------------------------


def apply_dynamic_label(
    *,
    db_path: Path,
    run_id: str,
    meta: ThresholdDistribution,
) -> None:
    """Override Rust worker hard-threshold labels with dynamic ones (R-4).

    Per the R-4 decision matrix:

        High   = score >= p95_run AND score >= HIGH_CUTOFF_hard
        Medium = score >= p80_run AND score >= MEDIUM_CUTOFF_hard
        Low    = else

    The orchestrator computes ``p80`` on the fly from the run's
    ``comparison_results.tier2_evidence_score`` column (the distribution
    payload only carries p05/p25/p50/p75/p95, so p80 is recomputed at
    apply time).

    The override is idempotent — repeat invocation against the same
    run yields the same label set.

    Args:
        db_path: SQLite v7 database path.
        run_id: Reuse run UUID whose labels should be overridden.
        meta: The :class:`ThresholdDistribution` emitted by
            :func:`finalize_run_meta` (carries the hard floors).
    """
    p95 = meta.evidence_score_distribution["p95"]
    high_floor = meta.high_cutoff_hard
    medium_floor = meta.medium_cutoff_hard

    conn = sqlite3.connect(str(db_path))
    try:
        rows: list[tuple[Any, ...]] = conn.execute(
            "SELECT comparison_id, tier2_evidence_score "
            "FROM comparison_results "
            "WHERE run_id = ? AND tier2_evidence_score IS NOT NULL",
            (run_id,),
        ).fetchall()
        if not rows:
            conn.close()
            return

        scores = np.asarray([float(s) for _, s in rows], dtype=float)
        # p80 is the medium dynamic cutoff (R-4); recomputed at apply
        # time so the meta payload stays small (p05/p25/p50/p75/p95).
        p80 = float(np.percentile(scores, 80))

        updates: list[tuple[str, int]] = []
        for cid, score in rows:
            fscore = float(score)
            if fscore >= p95 and fscore >= high_floor:
                label = "high"
            elif fscore >= p80 and fscore >= medium_floor:
                label = "medium"
            else:
                label = "low"
            updates.append((label, cid))

        with conn:
            conn.executemany(
                "UPDATE comparison_results SET confidence = ? "
                "WHERE comparison_id = ?",
                updates,
            )
    finally:
        conn.close()
