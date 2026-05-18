"""T034 RED — end-to-end integration test for ``tube-scout reuse analyze``.

Spec 019 User Story 1 (P1 MVP). Exercises the full department-analyze
flow on a 5-video synthetic fixture department (``tests/fixtures/
dept_mini``):

1. Invoke ``tube-scout reuse analyze --department dept_mini`` via the
   Typer ``CliRunner`` against the synthetic data root.
2. Assert exit code ``0`` (clean run).
3. Assert ``comparison_results`` contains exactly ``C(5, 2) == 10`` rows
   bound to the new ``run_id`` — SC-005 regression for FR-015/FR-016
   (every pair must be evaluated at tier 1, no skipping).
4. Assert the known duplicate pair (``vid_2``, ``vid_4``) lands as
   ``confidence='high'`` — the fixture seeds identical embeddings AND
   identical chromaprint blobs so both tier-1 paths pass and tier-2
   evidence_score must reach ≥ 0.75 (data-model.md §"Comparison
   Result").
5. Assert the HTML report + JSON sidecar are materialised on disk.

RED expectation: the entire flow is impossible today because

* ``tube_scout.cli.reuse`` does not exist (T046 lands it).
* The reuse Typer subcommand is not registered on ``main.app`` (T047).
* The Rust worker only parses arguments — tier1 / tier2 / report
  generation are stubs until T040-T044 land.

Either failure mode (ImportError at collection or non-zero exit at
runtime) is acceptable RED for spec 019 Phase 3.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner

from tests.fixtures.dept_mini import (
    DEPT_ALIAS,
    DUPLICATE_PAIR,
    VIDEO_IDS,
    build_dept_mini,
)
from tube_scout.cli.main import app

# ─── Constants ─────────────────────────────────────────────────────────────

_EXPECTED_PAIR_COUNT: Final[int] = len(VIDEO_IDS) * (len(VIDEO_IDS) - 1) // 2
# C(5, 2) == 10 — see FR-015/FR-016 (Constitution Principle V regression).

assert _EXPECTED_PAIR_COUNT == 10, (
    "fixture invariant: 5-video dept_mini must yield exactly 10 pairs"
)


# ─── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def dept_mini_cwd(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Materialise the dept_mini synthetic fixture once per module.

    Returns the parent of the ``data/`` directory. The CLI contract
    (cli-commands.md §2) resolves ``data/<alias>/`` relative to cwd, so
    tests chdir into this path before invoking ``tube-scout reuse``.
    """
    base = tmp_path_factory.mktemp("dept_mini_root")
    build_dept_mini(base)
    return base


@pytest.fixture(scope="module")
def reuse_db_path(dept_mini_cwd: Path) -> Path:
    """Convenience handle to the v5 SQLite under the fixture."""
    return dept_mini_cwd / "data" / DEPT_ALIAS / "02_analyze" / "reuse" / "reuse.db"


@pytest.fixture(scope="module")
def cli_result(
    dept_mini_cwd: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[int, str, str, Path]:
    """Run ``tube-scout reuse analyze`` against the fixture once per module.

    The CLI resolves ``data/<alias>/`` relative to cwd (cli-commands.md
    §2 boundary table), so this fixture chdirs into the fixture root
    for the duration of the invocation. ``--data-dir`` is intentionally
    *not* passed — it is not part of the option surface in §1.1.

    Returns:
        Tuple of ``(exit_code, stdout, stderr, output_dir)``. The
        ``output_dir`` is the value passed to ``--output-dir`` so each
        downstream assertion can inspect the materialised report files
        without re-running the whole pipeline.
    """
    output_dir = tmp_path_factory.mktemp("dept_mini_report")
    runner = CliRunner()
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(dept_mini_cwd)
        result = runner.invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                DEPT_ALIAS,
                "--output-dir",
                str(output_dir),
            ],
        )
    # Newer typer/click merges stderr into stdout when ``mix_stderr`` is
    # the default. ``result.stderr`` raises if the streams were merged,
    # so capture both defensively for the assertion messages below.
    stdout = result.stdout
    try:
        stderr = result.stderr
    except ValueError:
        stderr = ""
    return result.exit_code, stdout, stderr, output_dir


# ─── 1. CLI exit code ──────────────────────────────────────────────────────


def test_reuse_analyze_full_exit_zero_on_dept_mini(
    cli_result: tuple[int, str, str, Path],
) -> None:
    """A clean run on the 5-video fixture must exit 0 (cli-commands.md §1.1)."""
    exit_code, stdout, stderr, _output_dir = cli_result
    assert exit_code == 0, (
        f"`tube-scout reuse analyze` must exit 0 on dept_mini, "
        f"got {exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )


# ─── 2. Pair count — SC-005 regression ─────────────────────────────────────


def test_reuse_analyze_full_evaluates_all_ten_pairs_tier1(
    cli_result: tuple[int, str, str, Path],
    reuse_db_path: Path,
) -> None:
    """All C(5,2) == 10 pairs must be persisted under the run_id.

    FR-015 / FR-016 mandate that tier 1 evaluates every pair in full
    mode. SC-005 is the regression guard: a skip in tier 1 would let
    duplicate pairs slip past detection.
    """
    exit_code, stdout, stderr, _ = cli_result
    assert exit_code == 0, (
        "this test depends on the analyze command exiting cleanly; "
        f"exit={exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    run_id = _latest_run_id(reuse_db_path)
    conn = sqlite3.connect(str(reuse_db_path))
    try:
        (pair_count,) = conn.execute(
            "SELECT COUNT(*) FROM comparison_results WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    finally:
        conn.close()

    assert pair_count == _EXPECTED_PAIR_COUNT, (
        f"comparison_results must hold exactly C(5,2) == {_EXPECTED_PAIR_COUNT} "
        f"rows for run_id={run_id!r} (FR-015/FR-016); got {pair_count}. "
        "A miscount here breaks SC-005 — tier 1 must visit every pair."
    )


# ─── 3. Known duplicate pair as 'high' confidence ─────────────────────────


def test_reuse_analyze_full_reports_duplicate_pair_as_high_confidence(
    cli_result: tuple[int, str, str, Path],
    reuse_db_path: Path,
) -> None:
    """The seeded ``(vid_2, vid_4)`` duplicate pair must land confidence='high'.

    The fixture writes identical embeddings (cosine == 1.0) and identical
    chromaprint blobs (hamming == 0) for ``vid_2`` and ``vid_4``. Tier 1
    must pass on both axes, tier 2's evidence_score must reach ≥ 0.75,
    and the labelling rule in data-model.md §"Comparison Result" must
    surface that as ``confidence='high'``.
    """
    exit_code, stdout, stderr, _ = cli_result
    assert exit_code == 0, (
        "this test depends on the analyze command exiting cleanly; "
        f"exit={exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    run_id = _latest_run_id(reuse_db_path)
    a, b = sorted(DUPLICATE_PAIR)  # video_a_id < video_b_id (data-model §1)

    conn = sqlite3.connect(str(reuse_db_path))
    try:
        row = conn.execute(
            "SELECT confidence, tier1_cosine_score, tier1_fp_hamming, "
            "       tier2_evidence_score "
            "FROM comparison_results "
            "WHERE run_id = ? AND video_a_id = ? AND video_b_id = ?",
            (run_id, a, b),
        ).fetchone()
    finally:
        conn.close()

    assert row is not None, (
        f"Duplicate pair ({a!r}, {b!r}) missing from comparison_results "
        f"for run_id={run_id!r}. Tier 1 must persist every evaluated pair."
    )
    confidence, cosine_score, fp_hamming, evidence_score = row
    assert confidence == "high", (
        f"Duplicate pair ({a!r}, {b!r}) must surface as confidence='high' "
        f"(data-model.md §'Comparison Result'); got confidence={confidence!r}, "
        f"cosine={cosine_score!r}, fp_hamming={fp_hamming!r}, "
        f"evidence_score={evidence_score!r}."
    )


# ─── 4. Report materialised on disk ───────────────────────────────────────


def test_reuse_analyze_full_materializes_report_files(
    cli_result: tuple[int, str, str, Path],
) -> None:
    """``index.html`` and ``report-data.json`` must exist under output_dir.

    cli-commands.md §1.1 and quickstart.md §1 require the HTML report
    plus the JSON sidecar (FR-022) to land in the per-job directory.
    """
    exit_code, stdout, stderr, output_dir = cli_result
    assert exit_code == 0, (
        "this test depends on the analyze command exiting cleanly; "
        f"exit={exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    html_path = _find_report_file(output_dir, "index.html")
    json_path = _find_report_file(output_dir, "report-data.json")

    assert html_path is not None, (
        f"index.html missing under {output_dir}; report renderer (T044) "
        "must materialise the HTML report per cli-commands.md §1.1."
    )
    assert json_path is not None, (
        f"report-data.json missing under {output_dir}; FR-022 requires "
        "the JSON sidecar alongside the HTML report."
    )

    # Sanity: HTML is non-empty and JSON is valid JSON. Detailed schema
    # validation lives in T037 (services/reuse_report.py unit test).
    assert html_path.stat().st_size > 0, (
        f"index.html at {html_path} must not be empty (FR-022)."
    )
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert isinstance(payload, (dict, list)), (
        f"report-data.json must be a JSON object or list; got {type(payload)}"
    )


# ─── 5. reuse_runs row reflects a terminal success ────────────────────────


def test_reuse_analyze_full_reuse_runs_row_status_success(
    cli_result: tuple[int, str, str, Path],
    reuse_db_path: Path,
) -> None:
    """``reuse_runs`` row must reach terminal ``status='success'`` on a clean run.

    User Story 1 acceptance scenario terminates here. Other column
    semantics (``mode``, ``department``, ``total_pairs_completed``) are
    asserted by the CLI contract test (T032) and the orchestrator
    state-machine test (T043); this T034 case only guards the terminal
    success transition mandated by data-model.md §"Reuse Run".
    """
    exit_code, stdout, stderr, _ = cli_result
    assert exit_code == 0, (
        "this test depends on the analyze command exiting cleanly; "
        f"exit={exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    run_id = _latest_run_id(reuse_db_path)
    conn = sqlite3.connect(str(reuse_db_path))
    try:
        row = conn.execute(
            "SELECT status FROM reuse_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    finally:
        conn.close()

    assert row is not None, (
        f"reuse_runs missing row for run_id={run_id!r}; orchestrator "
        "(T043) must INSERT before invoking the worker."
    )
    (status,) = row
    assert status == "success", (
        f"Terminal status must be 'success' on a clean run; got {status!r} "
        "(data-model.md §'Reuse Run' state machine)."
    )


# ─── Helpers ──────────────────────────────────────────────────────────────


def _latest_run_id(db_path: Path) -> str:
    """Return the most-recently-started ``run_id`` in ``reuse_runs``.

    The fixture starts with an empty ``reuse_runs`` table, so the only
    row after a clean analyze is the run under test.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT run_id FROM reuse_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None, (
        f"reuse_runs is empty in {db_path}; the orchestrator must "
        "register a run row before the worker starts."
    )
    return row[0]


def _find_report_file(root: Path, name: str) -> Path | None:
    """Locate ``name`` anywhere under ``root`` (output dir layout TBD by T044)."""
    matches = sorted(root.rglob(name))
    return matches[0] if matches else None


__all__ = [
    "test_reuse_analyze_full_exit_zero_on_dept_mini",
    "test_reuse_analyze_full_evaluates_all_ten_pairs_tier1",
    "test_reuse_analyze_full_reports_duplicate_pair_as_high_confidence",
    "test_reuse_analyze_full_materializes_report_files",
    "test_reuse_analyze_full_reuse_runs_row_status_success",
]
