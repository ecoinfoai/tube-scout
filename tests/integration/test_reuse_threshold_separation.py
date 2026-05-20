"""T063 RED — threshold-driven separate runs for ``tube-scout reuse analyze``.

Spec 019 FR-011 / FR-023 (User Story 3). The idempotent guard partitions
on the ``(department, mode, since, cosine_threshold,
fp_distance_threshold)`` tuple. Two invocations with different threshold
values must therefore land as **two distinct ``run_id`` rows**; two
invocations with **identical** parameters must short-circuit on the
guard and reuse the prior ``run_id``.

The five cases below pin this behavior end-to-end against the 5-video
``dept_mini`` fixture (10 pairs, fast):

1. ``test_two_different_cosine_thresholds_create_distinct_runs`` —
   ``--cosine-threshold 0.55`` then ``--cosine-threshold 0.70``: two
   distinct ``run_id`` rows in ``reuse_runs`` both with
   ``status='success'``.
2. ``test_two_different_fp_distance_thresholds_create_distinct_runs`` —
   same exercise on ``--fp-distance-threshold``.
3. ``test_same_thresholds_idempotent_guard_returns_existing_run`` —
   identical parameters twice: second call exits 0, surfaces the
   "Already analyzed" message + the original ``run_id``, and leaves
   exactly **one** row in ``reuse_runs``.
4. ``test_force_bypasses_idempotent_guard_even_with_same_thresholds`` —
   identical parameters but the second call carries ``--force``: two
   distinct ``run_id`` rows both ``status='success'``.
5. ``test_different_thresholds_results_table_can_distinguish_runs`` —
   ``comparison_results`` rows from the two threshold-distinct runs
   carry their respective ``run_id`` + ``reuse_runs`` records the
   threshold actually used (FR-023).

RED expectation (2026-05-19):

* Cases 1, 2, 5 may already pass GREEN because the orchestrator
  persists thresholds verbatim and every invocation gets a fresh UUID
  (no guard currently runs).
* Cases 3 and 4 will fail until T070 wires the idempotent guard into
  :func:`tube_scout.services.reuse_orchestrator.run_analyze` and T071
  routes ``--force`` past it. Either failure mode is acceptable RED for
  spec 019 Phase 6.

Spec references:
    specs/019-reuse-rust-worker/spec.md FR-011, FR-023.
    specs/019-reuse-rust-worker/contracts/cli-commands.md §1.1
        ("Idempotent behavior" bullet list, lines 82-90).
    specs/019-reuse-rust-worker/data-model.md ``idx_reuse_runs_dept_mode``
        index (line 61-62) — the guard query partition keys.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner

from tests.fixtures.dept_mini import DEPT_ALIAS, VIDEO_IDS, build_dept_mini
from tube_scout.cli.main import app

# ─── Constants ─────────────────────────────────────────────────────────────

_EXPECTED_PAIR_COUNT: Final[int] = len(VIDEO_IDS) * (len(VIDEO_IDS) - 1) // 2
# C(5, 2) == 10 — sanity invariant inherited from T034.

assert _EXPECTED_PAIR_COUNT == 10, (
    "fixture invariant: 5-video dept_mini must yield exactly 10 pairs"
)


# ─── Helpers (file-scoped so tests stay declarative) ──────────────────────


def _invoke_analyze(
    cwd: Path,
    output_dir: Path,
    *,
    cosine_threshold: float | None = None,
    fp_distance_threshold: int | None = None,
    force: bool = False,
) -> tuple[int, str, str]:
    """Invoke ``tube-scout reuse analyze`` once against the fixture.

    Args:
        cwd: Working directory containing ``data/dept_mini/...`` (the
            CLI resolves ``data/<alias>/`` relative to cwd; cli-commands
            §2 boundary table).
        output_dir: Per-invocation output dir for the HTML/JSON report.
        cosine_threshold: Optional override for ``--cosine-threshold``.
        fp_distance_threshold: Optional override for
            ``--fp-distance-threshold``.
        force: Whether to pass ``--force`` to bypass the idempotent
            guard (FR-011 semantics).

    Returns:
        Tuple of ``(exit_code, stdout, stderr)``. ``stderr`` defaults to
        an empty string when Click merges the streams.
    """
    argv: list[str] = [
        "reuse",
        "analyze",
        "--department",
        DEPT_ALIAS,
        "--output-dir",
        str(output_dir),
    ]
    if cosine_threshold is not None:
        argv += ["--cosine-threshold", str(cosine_threshold)]
    if fp_distance_threshold is not None:
        argv += ["--fp-distance-threshold", str(fp_distance_threshold)]
    if force:
        argv.append("--force")

    runner = CliRunner()
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(cwd)
        result = runner.invoke(app, argv)
    stdout = result.stdout
    try:
        stderr = result.stderr
    except ValueError:
        stderr = ""
    return result.exit_code, stdout, stderr


def _reuse_db_path(cwd: Path) -> Path:
    """Return the SQLite v5 content_reuse.db path under the fixture root."""
    return (
        cwd
        / "data"
        / DEPT_ALIAS
        / "02_analyze"
        / "content"
        / "content_reuse.db"
    )


def _all_runs(
    db_path: Path,
) -> list[tuple[str, str, float, int, str]]:
    """Return every row of ``reuse_runs`` ordered by ``started_at`` asc.

    Returns:
        List of ``(run_id, mode, cosine_threshold, fp_distance_threshold,
        status)`` tuples — the columns each test asserts on.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT run_id, mode, cosine_threshold, "
            "       fp_distance_threshold, status "
            "FROM reuse_runs "
            "ORDER BY started_at ASC"
        ).fetchall()
    finally:
        conn.close()
    return rows


# ─── Per-test fixture: fresh dept_mini per case ───────────────────────────
#
# Each test mutates ``reuse_runs`` and ``comparison_results`` so the
# fixture has to be **function-scoped** — a module-scoped fixture would
# leak run rows from one case into the next and corrupt the row-count
# assertions.


@pytest.fixture
def dept_cwd(tmp_path: Path) -> Path:
    """Materialise a fresh ``dept_mini`` fixture per test.

    Returns:
        Path that contains a ``data/dept_mini/...`` tree so the CLI
        boundary check (cli-commands §2) passes when invoked from this
        directory.
    """
    build_dept_mini(tmp_path)
    return tmp_path


# ─── 1. Different cosine thresholds → two distinct success rows ───────────


def test_two_different_cosine_thresholds_create_distinct_runs(
    dept_cwd: Path,
    tmp_path: Path,
) -> None:
    """FR-011: ``--cosine-threshold`` is part of the idempotent guard key.

    Two analyses with thresholds ``0.55`` and ``0.70`` must therefore
    produce **two distinct** ``run_id`` rows, both terminating at
    ``status='success'`` and each persisting its own cosine threshold
    value (FR-023).
    """
    exit_a, _stdout_a, stderr_a = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_a",
        cosine_threshold=0.55,
    )
    assert exit_a == 0, (
        f"first analyze (cosine=0.55) must exit 0; got {exit_a}\n"
        f"stderr={stderr_a!r}"
    )

    exit_b, _stdout_b, stderr_b = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_b",
        cosine_threshold=0.70,
    )
    assert exit_b == 0, (
        f"second analyze (cosine=0.70) must exit 0; got {exit_b}\n"
        f"stderr={stderr_b!r}"
    )

    rows = _all_runs(_reuse_db_path(dept_cwd))
    assert len(rows) == 2, (
        f"expected 2 reuse_runs rows after two different-threshold runs; "
        f"got {len(rows)}: {rows!r}"
    )
    run_ids = {row[0] for row in rows}
    assert len(run_ids) == 2, (
        f"run_ids must be distinct across threshold-divergent runs; got {run_ids!r}"
    )
    cosine_values = sorted(row[2] for row in rows)
    assert cosine_values == pytest.approx([0.55, 0.70]), (
        f"reuse_runs.cosine_threshold must record both invoked thresholds "
        f"(FR-023); got {cosine_values!r}"
    )
    statuses = {row[4] for row in rows}
    assert statuses == {"success"}, (
        f"both runs must reach status='success'; got {statuses!r}"
    )


# ─── 2. Different fp-distance thresholds → two distinct success rows ─────


def test_two_different_fp_distance_thresholds_create_distinct_runs(
    dept_cwd: Path,
    tmp_path: Path,
) -> None:
    """FR-011: ``--fp-distance-threshold`` is part of the guard key.

    Two analyses with hamming thresholds ``40`` and ``60`` must produce
    two distinct ``run_id`` rows, both ``status='success'``, each
    recording the threshold value that was passed (FR-023).
    """
    exit_a, _stdout_a, stderr_a = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_a",
        fp_distance_threshold=40,
    )
    assert exit_a == 0, (
        f"first analyze (fp=40) must exit 0; got {exit_a}\n"
        f"stderr={stderr_a!r}"
    )

    exit_b, _stdout_b, stderr_b = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_b",
        fp_distance_threshold=60,
    )
    assert exit_b == 0, (
        f"second analyze (fp=60) must exit 0; got {exit_b}\n"
        f"stderr={stderr_b!r}"
    )

    rows = _all_runs(_reuse_db_path(dept_cwd))
    assert len(rows) == 2, (
        f"expected 2 reuse_runs rows after two different fp-threshold runs; "
        f"got {len(rows)}: {rows!r}"
    )
    run_ids = {row[0] for row in rows}
    assert len(run_ids) == 2, (
        f"run_ids must be distinct across fp-threshold-divergent runs; "
        f"got {run_ids!r}"
    )
    fp_values = sorted(row[3] for row in rows)
    assert fp_values == [40, 60], (
        f"reuse_runs.fp_distance_threshold must record both invoked thresholds "
        f"(FR-023); got {fp_values!r}"
    )
    statuses = {row[4] for row in rows}
    assert statuses == {"success"}, (
        f"both runs must reach status='success'; got {statuses!r}"
    )


# ─── 3. Identical thresholds → idempotent guard returns existing run ─────


def test_same_thresholds_idempotent_guard_returns_existing_run(
    dept_cwd: Path,
    tmp_path: Path,
) -> None:
    """FR-011: identical (department, mode, since, threshold) tuple short-circuits.

    The second invocation must exit 0, surface the "Already analyzed"
    message containing the *original* ``run_id`` (cli-commands.md §1.1
    Idempotent behavior bullet 1), and leave **exactly one** row in
    ``reuse_runs`` — the second call must NOT create a new run row.
    """
    exit_a, _stdout_a, stderr_a = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_a",
        cosine_threshold=0.55,
        fp_distance_threshold=50,
    )
    assert exit_a == 0, (
        f"first analyze must exit 0; got {exit_a}\nstderr={stderr_a!r}"
    )

    rows_after_first = _all_runs(_reuse_db_path(dept_cwd))
    assert len(rows_after_first) == 1, (
        f"first run must produce exactly one reuse_runs row; "
        f"got {rows_after_first!r}"
    )
    original_run_id = rows_after_first[0][0]

    exit_b, stdout_b, stderr_b = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_b",
        cosine_threshold=0.55,
        fp_distance_threshold=50,
    )
    assert exit_b == 0, (
        f"second analyze with identical params must exit 0 (idempotent guard); "
        f"got {exit_b}\nstdout={stdout_b!r}\nstderr={stderr_b!r}"
    )

    combined_output = stdout_b + stderr_b
    assert "Already analyzed" in combined_output, (
        f"second invocation must surface the 'Already analyzed' message "
        f"(cli-commands.md §1.1); got stdout={stdout_b!r} stderr={stderr_b!r}"
    )
    assert original_run_id in combined_output, (
        f"'Already analyzed' message must reference the original run_id "
        f"{original_run_id!r}; got stdout={stdout_b!r} stderr={stderr_b!r}"
    )

    rows_after_second = _all_runs(_reuse_db_path(dept_cwd))
    assert len(rows_after_second) == 1, (
        f"idempotent guard must NOT create a second reuse_runs row; "
        f"got {rows_after_second!r}"
    )
    assert rows_after_second[0][0] == original_run_id, (
        f"the surviving row must be the original run_id {original_run_id!r}; "
        f"got {rows_after_second[0][0]!r}"
    )


# ─── 4. --force bypasses the guard even with identical thresholds ────────


def test_force_bypasses_idempotent_guard_even_with_same_thresholds(
    dept_cwd: Path,
    tmp_path: Path,
) -> None:
    """``--force`` MUST bypass the guard (cli-commands.md §1.1 ``--force`` flag).

    Two analyses with identical parameters, the second carrying
    ``--force``, must therefore yield **two distinct** ``run_id`` rows
    both reaching ``status='success'``.
    """
    exit_a, _stdout_a, stderr_a = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_a",
        cosine_threshold=0.55,
        fp_distance_threshold=50,
    )
    assert exit_a == 0, (
        f"first analyze must exit 0; got {exit_a}\nstderr={stderr_a!r}"
    )

    exit_b, _stdout_b, stderr_b = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_b",
        cosine_threshold=0.55,
        fp_distance_threshold=50,
        force=True,
    )
    assert exit_b == 0, (
        f"second analyze with --force must exit 0; got {exit_b}\n"
        f"stderr={stderr_b!r}"
    )

    rows = _all_runs(_reuse_db_path(dept_cwd))
    assert len(rows) == 2, (
        f"--force must bypass the guard and produce a second reuse_runs row; "
        f"got {rows!r}"
    )
    run_ids = {row[0] for row in rows}
    assert len(run_ids) == 2, (
        f"the two runs must carry distinct run_ids; got {run_ids!r}"
    )
    statuses = {row[4] for row in rows}
    assert statuses == {"success"}, (
        f"both runs must reach status='success'; got {statuses!r}"
    )


# ─── 5. comparison_results distinguishes the threshold-distinct runs ─────


def test_different_thresholds_results_table_can_distinguish_runs(
    dept_cwd: Path,
    tmp_path: Path,
) -> None:
    """FR-023: ``comparison_results.run_id`` partitions per analysis run.

    After two threshold-divergent analyses, each ``comparison_results``
    row must reference the run that produced it, and each
    ``reuse_runs`` row must record the threshold values that were used.
    """
    exit_a, _stdout_a, stderr_a = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_a",
        cosine_threshold=0.55,
    )
    assert exit_a == 0, (
        f"first analyze must exit 0; got {exit_a}\nstderr={stderr_a!r}"
    )

    exit_b, _stdout_b, stderr_b = _invoke_analyze(
        dept_cwd,
        tmp_path / "out_b",
        cosine_threshold=0.70,
    )
    assert exit_b == 0, (
        f"second analyze must exit 0; got {exit_b}\nstderr={stderr_b!r}"
    )

    db_path = _reuse_db_path(dept_cwd)
    rows = _all_runs(db_path)
    assert len(rows) == 2, (
        f"expected 2 reuse_runs rows; got {len(rows)}: {rows!r}"
    )
    run_id_by_threshold = {row[2]: row[0] for row in rows}
    assert set(run_id_by_threshold) == {0.55, 0.70}, (
        f"reuse_runs.cosine_threshold must record both invoked thresholds "
        f"(FR-023); got {set(run_id_by_threshold)!r}"
    )

    conn = sqlite3.connect(str(db_path))
    try:
        counts = dict(
            conn.execute(
                "SELECT run_id, COUNT(*) FROM comparison_results "
                "WHERE run_id IN (?, ?) "
                "GROUP BY run_id",
                (run_id_by_threshold[0.55], run_id_by_threshold[0.70]),
            ).fetchall()
        )
    finally:
        conn.close()

    assert counts.get(run_id_by_threshold[0.55]) == _EXPECTED_PAIR_COUNT, (
        f"run with cosine=0.55 must own exactly {_EXPECTED_PAIR_COUNT} "
        f"comparison_results rows; got {counts.get(run_id_by_threshold[0.55])!r}"
    )
    assert counts.get(run_id_by_threshold[0.70]) == _EXPECTED_PAIR_COUNT, (
        f"run with cosine=0.70 must own exactly {_EXPECTED_PAIR_COUNT} "
        f"comparison_results rows; got {counts.get(run_id_by_threshold[0.70])!r}"
    )
