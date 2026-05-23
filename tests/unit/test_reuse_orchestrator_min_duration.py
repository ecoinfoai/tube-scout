"""Unit tests for spec 023 T018 — minimum-duration filter orchestrator helper.

Pins the boundary contract in
``specs/023-reuse-algorithm-trust/research.md`` §R-5 + `data-model.md`:

  1. Short-duration pair is skipped (min(duration_a, duration_b) < min_sec).
  2. Default ``min_sec`` is 300 (5-minute hard floor).
  3. CLI override (e.g. 60) propagates through.
  4. Skipped pair count is recorded on the ``reuse_runs`` row.

The helper API under test:

    filter_short_duration_pairs(
        pairs, video_meta, min_sec
    ) -> tuple[list[Pair], int]

``video_meta`` is a ``dict[str, float]`` of ``video_id -> duration_sec``.
Pairs that reference a missing video pass through unchanged so that the
"video without metadata" path stays observable downstream (orchestrator
emits a separate warning).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import NamedTuple

import pytest

from tube_scout.services.reuse_orchestrator_meta import (
    DEFAULT_MIN_DURATION_SEC,
    filter_short_duration_pairs,
    record_pairs_skipped,
)


class _Pair(NamedTuple):
    """Lightweight pair stand-in for orchestrator helper tests."""

    a: str
    b: str


# ---------------------------------------------------------------------------
# T018 RED tests
# ---------------------------------------------------------------------------


def test_orchestrator_skips_pair_below_min_duration() -> None:
    """Pair with min(dur_a, dur_b) < min_sec is filtered out."""
    pairs = [
        _Pair("v_short", "v_long"),
        _Pair("v_long", "v_long2"),
    ]
    video_meta = {
        "v_short": 105.0,  # below 300
        "v_long": 600.0,
        "v_long2": 1200.0,
    }
    kept, skipped = filter_short_duration_pairs(pairs, video_meta, min_sec=300)
    assert kept == [_Pair("v_long", "v_long2")]
    assert skipped == 1


def test_min_duration_default_300() -> None:
    """The constant boundary is 300 seconds per R-5."""
    assert DEFAULT_MIN_DURATION_SEC == 300


def test_min_duration_cli_override() -> None:
    """CLI override of 60 honours the operator-supplied floor."""
    pairs = [_Pair("a", "b")]
    video_meta = {"a": 90.0, "b": 200.0}
    kept, skipped = filter_short_duration_pairs(pairs, video_meta, min_sec=60)
    assert kept == [_Pair("a", "b")]
    assert skipped == 0


def test_min_duration_rejects_negative_input() -> None:
    """Fail-fast on negative ``min_sec`` per Constitution §3.2.1 boundary."""
    with pytest.raises(ValueError, match="min_sec"):
        filter_short_duration_pairs([], {}, min_sec=-5)


def test_skipped_pair_count_recorded_in_reuse_runs(tmp_path: Path) -> None:
    """record_pairs_skipped writes the count under the run_id."""
    db_path = tmp_path / "reuse.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE reuse_runs (
                run_id                  TEXT PRIMARY KEY,
                department              TEXT NOT NULL,
                mode                    TEXT NOT NULL,
                started_at              TEXT NOT NULL,
                status                  TEXT NOT NULL,
                threshold_distribution_json TEXT
            );
            INSERT INTO reuse_runs (run_id, department, mode, started_at, status)
              VALUES ('run-1', 'nursing', 'full', '2026-05-24T00:00:00', 'running');
            """
        )
        conn.commit()
    finally:
        conn.close()

    record_pairs_skipped(db_path=db_path, run_id="run-1", pairs_skipped=3)

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT threshold_distribution_json FROM reuse_runs WHERE run_id=?",
            ("run-1",),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    import json

    payload = json.loads(row[0])
    assert payload["pairs_skipped_short_duration"] == 3
