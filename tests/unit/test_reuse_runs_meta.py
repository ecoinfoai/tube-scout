"""Unit tests for spec 023 T019 — reuse_runs threshold metadata.

Pins the boundary contract in
``specs/023-reuse-algorithm-trust/contracts/reuse_runs_meta.md`` §3-§4:

  1. Empty evidence list → ``ThresholdDistribution`` carries zero
     distribution (deterministic placeholder, no NaN).
  2. Normal distribution → ``apply_dynamic_label`` flips top-percentile
     row to ``high`` per R-4 (score ≥ p95 AND ≥ hard cutoff).
  3. Cluster collapse (p25 > MEDIUM_CUTOFF_HARD) → warning True + msg.
  4. Normal distribution (p25 below floor) → warning False, msg None.
  5. ``pairs_skipped_short_duration`` flows through into the persisted row.
  6. Repeat invocation of ``apply_dynamic_label`` is idempotent.
  7. ``ThresholdDistribution.model_dump_json`` → ``model_validate_json``
     round-trip identity.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest

from tube_scout.models.reuse_v2 import ThresholdDistribution
from tube_scout.services.reuse_orchestrator_meta import (
    apply_dynamic_label,
    finalize_run_meta,
)


@dataclass
class _AnalyzeConfigStub:
    """Mimics the orchestrator-side config passed into finalize_run_meta."""

    high_cutoff_hard: float = 0.75
    medium_cutoff_hard: float = 0.60
    min_duration_sec: int = 300


def _make_db(tmp_path: Path) -> Path:
    """Build a minimal v7-shaped SQLite for the meta tests."""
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
            INSERT INTO reuse_runs
              (run_id, department, mode, started_at, status)
              VALUES ('run-1', 'nursing', 'full', '2026-05-24T00:00:00', 'running');
            CREATE TABLE comparison_results (
                comparison_id          INTEGER PRIMARY KEY,
                run_id                 TEXT NOT NULL,
                tier2_evidence_score   REAL,
                confidence             TEXT
            );
            """
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _seed_pairs(db_path: Path, scores: list[float]) -> None:
    """Insert one comparison_results row per evidence score."""
    conn = sqlite3.connect(str(db_path))
    try:
        for i, s in enumerate(scores):
            conn.execute(
                "INSERT INTO comparison_results (comparison_id, run_id, "
                "tier2_evidence_score, confidence) VALUES (?, 'run-1', ?, 'low')",
                (i + 1, s),
            )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# T019 RED tests
# ---------------------------------------------------------------------------


def test_empty_run_returns_empty_distribution(tmp_path: Path) -> None:
    """No evidence scores → zero-filled distribution + warning False."""
    db_path = _make_db(tmp_path)
    config = _AnalyzeConfigStub()
    meta = finalize_run_meta(
        db_path=db_path,
        run_id="run-1",
        evidence_scores=[],
        pairs_skipped=0,
        config=config,
    )
    assert isinstance(meta, ThresholdDistribution)
    assert meta.cluster_collapse_warning is False
    for key in ("p05", "p25", "p50", "p75", "p95", "min", "max", "mean", "stddev"):
        assert meta.evidence_score_distribution[key] == 0.0


def test_dynamic_label_high_threshold(tmp_path: Path) -> None:
    """Top-5% score gets relabeled to 'high' when hard floor is also met."""
    db_path = _make_db(tmp_path)
    # 20 scores: 19 around 0.62 (medium territory) + 1 spike at 0.95 (top 5%).
    scores = [0.62 + i * 0.001 for i in range(19)] + [0.95]
    _seed_pairs(db_path, scores)
    config = _AnalyzeConfigStub()
    meta = finalize_run_meta(
        db_path=db_path,
        run_id="run-1",
        evidence_scores=scores,
        pairs_skipped=0,
        config=config,
    )
    apply_dynamic_label(db_path=db_path, run_id="run-1", meta=meta)
    conn = sqlite3.connect(str(db_path))
    try:
        # Highest-scoring row (comparison_id=20, score=0.95) should be HIGH.
        top = conn.execute(
            "SELECT confidence FROM comparison_results "
            "WHERE comparison_id=?",
            (20,),
        ).fetchone()
        # A mid-range row should remain low (under hard cutoff).
        mid = conn.execute(
            "SELECT confidence FROM comparison_results WHERE comparison_id=?",
            (1,),
        ).fetchone()
    finally:
        conn.close()
    assert top is not None and top[0] == "high"
    assert mid is not None and mid[0] == "low"


def test_cluster_collapse_warning_on_high_p25(tmp_path: Path) -> None:
    """P25 above MEDIUM_CUTOFF_HARD raises cluster collapse warning."""
    db_path = _make_db(tmp_path)
    # All scores in [0.82, 0.90] — P25 well above 0.60.
    scores = [0.82 + i * 0.005 for i in range(20)]
    _seed_pairs(db_path, scores)
    config = _AnalyzeConfigStub()
    meta = finalize_run_meta(
        db_path=db_path,
        run_id="run-1",
        evidence_scores=scores,
        pairs_skipped=0,
        config=config,
    )
    assert meta.cluster_collapse_warning is True
    assert meta.cluster_collapse_message is not None
    assert "MEDIUM_CUTOFF" in meta.cluster_collapse_message


def test_no_warning_on_normal_distribution(tmp_path: Path) -> None:
    """Healthy spread (P25 below MEDIUM_CUTOFF) does not raise the warning."""
    db_path = _make_db(tmp_path)
    scores = [0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90]
    _seed_pairs(db_path, scores)
    config = _AnalyzeConfigStub()
    meta = finalize_run_meta(
        db_path=db_path,
        run_id="run-1",
        evidence_scores=scores,
        pairs_skipped=0,
        config=config,
    )
    assert meta.cluster_collapse_warning is False
    assert meta.cluster_collapse_message is None


def test_skipped_pairs_counted(tmp_path: Path) -> None:
    """pairs_skipped_short_duration is persisted on the reuse_runs row."""
    db_path = _make_db(tmp_path)
    config = _AnalyzeConfigStub()
    meta = finalize_run_meta(
        db_path=db_path,
        run_id="run-1",
        evidence_scores=[0.5, 0.6, 0.7],
        pairs_skipped=8,
        config=config,
    )
    assert meta.pairs_skipped_short_duration == 8
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT threshold_distribution_json FROM reuse_runs WHERE run_id=?",
            ("run-1",),
        ).fetchone()
    finally:
        conn.close()
    payload = json.loads(row[0])
    assert payload["pairs_skipped_short_duration"] == 8


def test_apply_dynamic_label_idempotent(tmp_path: Path) -> None:
    """Re-invoking apply_dynamic_label yields the same labels (R-4)."""
    db_path = _make_db(tmp_path)
    scores = [0.20, 0.30, 0.50, 0.65, 0.80, 0.96]
    _seed_pairs(db_path, scores)
    config = _AnalyzeConfigStub()
    meta = finalize_run_meta(
        db_path=db_path,
        run_id="run-1",
        evidence_scores=scores,
        pairs_skipped=0,
        config=config,
    )
    apply_dynamic_label(db_path=db_path, run_id="run-1", meta=meta)
    conn = sqlite3.connect(str(db_path))
    try:
        first_pass = [
            row[0]
            for row in conn.execute(
                "SELECT confidence FROM comparison_results ORDER BY comparison_id"
            ).fetchall()
        ]
    finally:
        conn.close()
    apply_dynamic_label(db_path=db_path, run_id="run-1", meta=meta)
    conn = sqlite3.connect(str(db_path))
    try:
        second_pass = [
            row[0]
            for row in conn.execute(
                "SELECT confidence FROM comparison_results ORDER BY comparison_id"
            ).fetchall()
        ]
    finally:
        conn.close()
    assert first_pass == second_pass


def test_threshold_distribution_round_trip(tmp_path: Path) -> None:
    """JSON serialization round-trip via pydantic v2 model is lossless."""
    db_path = _make_db(tmp_path)
    config = _AnalyzeConfigStub()
    meta = finalize_run_meta(
        db_path=db_path,
        run_id="run-1",
        evidence_scores=[0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90],
        pairs_skipped=2,
        config=config,
    )
    payload = meta.model_dump_json()
    restored = ThresholdDistribution.model_validate_json(payload)
    assert restored == meta
