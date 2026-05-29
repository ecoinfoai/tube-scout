"""Spec 024 audit follow-up — enrichment must be wired into the CLI path.

The spec 024 enrichment hook ``_apply_enrichment_layer`` was defined and
unit/isolation-tested but never invoked from ``tube-scout reuse
analyze``. As a result every production run left the spec 011 권위
enrichment columns (suspicion_score / grade / i6 / i7 / i8 /
reuse_pattern / layer_attribution) NULL, and the operator-facing grade
surface in the report + admin UI was always empty.

This test pins the *end-to-end CLI contract*: after a successful
``reuse analyze`` the enrichment columns of a Layer-A-pass pair must be
populated. Unlike ``test_reuse_analyze_enrichment_e2e.py`` (which calls
the hook in isolation), this drives the actual Typer command via
``CliRunner`` with the Rust worker mocked, so it fails when the wiring
is absent and passes only once the CLI invokes the enrichment layer.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import polars as pl
from typer.testing import CliRunner

from tests.integration.test_reuse_analyze_enrichment_e2e import (
    _seed_v9_db_with_pairs,
)
from tube_scout.cli.main import app
from tube_scout.storage import parquet_store

_DEPT_ALIAS = "wiredept"
_RUN_ID = "run-spec024-e2e-001"
_ALL_VIDS = ["vidA", "vidB", "vidC", "vidD"]


@dataclass
class _StubRunOutcome:
    """Subset of ``reuse_orchestrator.RunOutcome`` the CLI consumes."""

    run_id: str
    status: str
    exit_code: int
    pairs_total: int
    pairs_high: int
    pairs_medium: int
    pairs_low: int
    report_path: str
    reason: str | None = None
    duration_sec: float = 0.0
    excluded_videos: list[str] | None = None
    worker_exit_code: int | None = 0
    resumable: int = 0


def _runner() -> CliRunner:
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:
        return CliRunner()


def _build_dept(root: Path) -> tuple[Path, Path]:
    """Materialise a department layout backed by the v9 enrichment fixture.

    Returns:
        ``(data_root, db_path)`` so the CLI can target the synthetic tree.
    """
    data_root = root / "data"
    dept_dir = data_root / _DEPT_ALIAS
    content_dir = dept_dir / "02_analyze" / "content"
    reuse_dir = dept_dir / "02_analyze" / "reuse"
    content_dir.mkdir(parents=True)
    reuse_dir.mkdir(parents=True)

    # Seed the canonical v9 DB (reuse_runs + comparison_results +
    # match_spans + video_metadata) directly at the dept content path.
    db_path, run_id, _, _ = _seed_v9_db_with_pairs(content_dir)
    assert run_id == _RUN_ID
    assert db_path == content_dir / "content_reuse.db"

    rows = [
        {"video_id": vid, "embedding": [0.1, 0.2, 0.3]} for vid in _ALL_VIDS
    ]
    df = pl.DataFrame(
        rows, schema={"video_id": pl.Utf8, "embedding": pl.List(pl.Float64)}
    )
    parquet_store.write_parquet(reuse_dir / "embeddings.parquet", df)
    return data_root, db_path


def _invoke_analyze(data_root: Path, report_dir: Path) -> object:
    report_dir.mkdir()
    (report_dir / "index.html").write_text("<html/>", encoding="utf-8")

    def _fake_run_analyze(*args: object, **kwargs: object) -> _StubRunOutcome:
        # The worker has "already" written comparison_results + match_spans
        # (seeded in the fixture); the orchestrator stub just reports success.
        return _StubRunOutcome(
            run_id=_RUN_ID,
            status="success",
            exit_code=0,
            pairs_total=2,
            pairs_high=1,
            pairs_medium=0,
            pairs_low=1,
            report_path=str(report_dir / "index.html"),
            excluded_videos=[],
        )

    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        side_effect=_fake_run_analyze,
    ):
        return _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                _DEPT_ALIAS,
                "--data-dir",
                str(data_root),
                "--output-dir",
                str(report_dir),
                "--min-duration-sec",
                "0",
            ],
        )


def test_cli_analyze_populates_enrichment_on_eligible_pair(
    tmp_path: Path,
) -> None:
    """A Layer-A-pass pair must have non-NULL enrichment after ``reuse analyze``."""
    data_root, db_path = _build_dept(tmp_path)

    result = _invoke_analyze(data_root, tmp_path / "report")
    assert result.exit_code == 0, f"analyze must succeed; output={result.output!r}"

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT suspicion_score, grade, i6_longest_contiguous_seconds, "
            "i7_distribution_dispersion, i8_position_diversity, "
            "layer_attribution FROM comparison_results "
            "WHERE video_a_id = 'vidA' AND video_b_id = 'vidB'"
        ).fetchone()
    finally:
        conn.close()

    assert row is not None, "eligible pair vidA/vidB must exist"
    suspicion, grade, i6, i7, i8, layer_attr = row
    assert suspicion is not None, "suspicion_score NULL — enrichment not wired"
    assert grade is not None, "grade NULL — enrichment not wired"
    assert i6 is not None, "i6 NULL — enrichment not wired"
    assert i7 is not None
    assert i8 is not None
    assert layer_attr is not None


def test_cli_analyze_marks_layer_a_excluded_pair(tmp_path: Path) -> None:
    """The Layer-A-excluded pair stays NULL-suspicion but records attribution."""
    data_root, db_path = _build_dept(tmp_path)

    result = _invoke_analyze(data_root, tmp_path / "report")
    assert result.exit_code == 0, f"analyze must succeed; output={result.output!r}"

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT suspicion_score, grade, layer_attribution "
            "FROM comparison_results "
            "WHERE video_a_id = 'vidC' AND video_b_id = 'vidD'"
        ).fetchone()
    finally:
        conn.close()

    assert row is not None
    suspicion, grade, layer_attr = row
    assert suspicion is None
    assert grade is None
    # Enrichment still ran on this pair — proven by the attribution column.
    assert layer_attr is not None, "layer_attribution NULL — enrichment not wired"
