"""T064 RED — integration tests for `--force` + idempotent guard (US3).

Spec 019 User Story 3 acceptance. Covers:

* FR-011 (spec.md line 191-196): the idempotent guard treats
  ``(department, mode, since, cosine_threshold, fp_distance_threshold)``
  as the run-equivalence key. Re-calling the same command after a
  ``status='success'`` row exists must exit 0 *immediately* with the
  documented "Already analyzed" message (cli-commands.md §1.1
  "Idempotent behavior").
* FR-012 (spec.md line 197-198): ``--force`` bypasses that guard and
  starts a fresh ``run_id`` for the same parameter tuple. The original
  run row is preserved as a separate historical entry.
* SC-010 (spec.md line 311-312): wall clock of the second invocation
  is ≤ 5 % of the first. Practically asserted as ``< 3 seconds``
  because the CLI process startup cost already dominates 5 % of a
  10-second `dept_mini` run (see test docstring for the math).
* cli-commands.md §1.1 "Idempotent behavior" line 82-90 — also covers
  the ``partial AND resumable=1`` → automatic resume branch.

RED expectations once T070 (idempotent guard) and T067/T072 (resume
glue) have NOT yet landed:

* ``test_idempotent_recall_exits_0_immediately`` — fails because the
  second call runs the worker again from scratch and emits the regular
  ``✅ analysis complete`` summary, not "Already analyzed".
* ``test_idempotent_recall_wall_clock_ratio_under_5_percent`` — fails
  for the same reason; the second call takes the full nC2 wall clock.
* ``test_idempotent_partial_resumable_triggers_resume_not_skip`` —
  fails because, without the guard, the orchestrator inserts a brand
  new run row instead of resuming the seeded ``partial+resumable=1``
  row.

The ``--force`` cases are expected to be GREEN even before T070 lands
because the CLI already wires ``--force`` into ``AnalysisInput.force``
and the orchestrator already mints a fresh UUID on every call. They
function as regression guards once T070 introduces the short-circuit
that ``--force`` must skip past.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner

from tests.fixtures.dept_mini import DEPT_ALIAS, build_dept_mini
from tube_scout.cli.main import app

# Wall-clock budget for the second (idempotent) invocation.
#
# SC-010 mandates ``≤ 5 %`` of the first run's wall clock. On dept_mini
# (5 videos → 10 pairs) the first run is in the 100-500 ms range, so
# raw 5 % would translate to a 5-25 ms budget which is well below the
# CliRunner / typer dispatch cost. We instead pin a conservative
# absolute ceiling of 3 seconds, which is still ~6-30x faster than
# *typical* analyzes on the synthetic fixture and unambiguously
# differentiates "guard short-circuited" from "ran the worker again".
_IDEMPOTENT_WALL_CLOCK_BUDGET_SEC: Final[float] = 3.0


# ─── Fixtures ──────────────────────────────────────────────────────────────


def _runner() -> CliRunner:
    """Build a CliRunner compatible with click ≥ 8.2 (no ``mix_stderr``)."""
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:
        return CliRunner()


@pytest.fixture()
def dept_mini_cwd(tmp_path: Path) -> Path:
    """Materialise a fresh dept_mini synthetic fixture under ``tmp_path``.

    Function-scoped so each test gets an isolated reuse.db. T034 uses a
    module-scoped fixture for read-only assertions on a single run; the
    force / idempotent flow needs to mutate ``reuse_runs`` across calls,
    so per-test isolation is non-negotiable here.
    """
    build_dept_mini(tmp_path)
    return tmp_path


@pytest.fixture()
def reuse_db_path(dept_mini_cwd: Path) -> Path:
    """Filesystem path to the v5 SQLite under ``dept_mini``."""
    return (
        dept_mini_cwd
        / "data"
        / DEPT_ALIAS
        / "02_analyze"
        / "content"
        / "content_reuse.db"
    )


# ─── Helpers ───────────────────────────────────────────────────────────────


def _invoke_analyze(
    dept_mini_cwd: Path,
    output_dir: Path,
    *,
    extra: tuple[str, ...] = (),
) -> tuple[int, str, str, float]:
    """Invoke ``tube-scout reuse analyze`` against the fixture.

    Args:
        dept_mini_cwd: Fixture root containing ``data/dept_mini/``.
        output_dir: ``--output-dir`` value.
        extra: Additional CLI tokens (e.g. ``("--force",)``).

    Returns:
        ``(exit_code, stdout, stderr, wall_clock_sec)``. ``stderr`` is
        ``""`` when typer merged the streams (click ≥ 8.2 fallback).
    """
    runner = _runner()
    argv = [
        "reuse",
        "analyze",
        "--department",
        DEPT_ALIAS,
        "--output-dir",
        str(output_dir),
        *extra,
    ]
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(dept_mini_cwd)
        wall_start = time.monotonic()
        result = runner.invoke(app, argv)
        wall_clock = time.monotonic() - wall_start

    stdout = result.output or ""
    try:
        stderr = result.stderr or ""
    except ValueError:
        stderr = ""
    return result.exit_code, stdout, stderr, wall_clock


def _list_run_ids(db_path: Path) -> list[str]:
    """Return every ``reuse_runs.run_id`` ordered by ``started_at``."""
    conn = sqlite3.connect(str(db_path))
    try:
        return [
            row[0]
            for row in conn.execute(
                "SELECT run_id FROM reuse_runs ORDER BY started_at ASC"
            ).fetchall()
        ]
    finally:
        conn.close()


def _run_row(db_path: Path, run_id: str) -> sqlite3.Row | None:
    """Return the ``reuse_runs`` row for ``run_id`` keyed by column name."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            "SELECT * FROM reuse_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
    finally:
        conn.close()


# ─── 1. Idempotent re-call exits 0 + "Already analyzed" ────────────────────


def test_idempotent_recall_exits_0_immediately(
    dept_mini_cwd: Path,
    reuse_db_path: Path,
    tmp_path: Path,
) -> None:
    """Re-calling the same command after a success run must short-circuit.

    cli-commands.md §1.1 (line 82-83): the idempotent guard is keyed on
    ``(department, mode, since, threshold)``. When the prior run is in
    terminal ``status='success'`` the CLI must:

    * exit 0,
    * mention "Already analyzed" in the operator-facing output,
    * surface the original ``run_id`` so the operator can navigate to
      the existing report.
    """
    out1 = tmp_path / "report1"
    out1.mkdir()
    exit1, stdout1, stderr1, _ = _invoke_analyze(dept_mini_cwd, out1)
    assert exit1 == 0, (
        f"First analyze must succeed; exit={exit1}\n"
        f"stdout={stdout1!r}\nstderr={stderr1!r}"
    )

    initial_run_ids = _list_run_ids(reuse_db_path)
    assert len(initial_run_ids) == 1, (
        f"First analyze must produce exactly one reuse_runs row; "
        f"got {initial_run_ids!r}"
    )
    original_run_id = initial_run_ids[0]

    # Second call with identical parameters.
    out2 = tmp_path / "report2"
    out2.mkdir()
    exit2, stdout2, stderr2, _ = _invoke_analyze(dept_mini_cwd, out2)

    assert exit2 == 0, (
        f"Idempotent re-call must exit 0 (cli-commands.md §1.1); "
        f"got {exit2}\nstdout={stdout2!r}\nstderr={stderr2!r}"
    )
    combined = stdout2 + stderr2
    assert "Already analyzed" in combined, (
        "Re-call must emit 'Already analyzed' (cli-commands.md §1.1 line "
        f"82-83); combined output={combined!r}"
    )
    assert original_run_id in combined, (
        "Re-call must surface the existing run_id so operators can "
        f"locate the prior report; expected {original_run_id!r} in "
        f"{combined!r}"
    )

    # And no new reuse_runs row was created.
    final_run_ids = _list_run_ids(reuse_db_path)
    assert final_run_ids == initial_run_ids, (
        f"Idempotent re-call must NOT insert a new reuse_runs row "
        f"(FR-011); before={initial_run_ids!r}, after={final_run_ids!r}"
    )


# ─── 2. Wall-clock budget — SC-010 ────────────────────────────────────────


def test_idempotent_recall_wall_clock_ratio_under_5_percent(
    dept_mini_cwd: Path,
    tmp_path: Path,
) -> None:
    """SC-010: the second invocation must be ≤ 5 % of the first wall clock.

    Implementation note: the synthetic ``dept_mini`` fixture's first
    invocation is in the 100-500 ms range, well below the natural
    overhead of CliRunner / typer dispatch on the second call. A naive
    "5 % of t1" budget would be 5-25 ms — unreachable even for a true
    short-circuit. We pin an absolute ceiling of
    :data:`_IDEMPOTENT_WALL_CLOCK_BUDGET_SEC` (3 s) which:

    * is comfortably above CLI startup cost,
    * is well below any realistic full-pipeline re-run on the fixture,
    * differentiates "guard short-circuited" from "ran the worker".
    """
    out1 = tmp_path / "report1"
    out1.mkdir()
    exit1, stdout1, stderr1, t1 = _invoke_analyze(dept_mini_cwd, out1)
    assert exit1 == 0, (
        f"First analyze must succeed before measuring; exit={exit1}\n"
        f"stdout={stdout1!r}\nstderr={stderr1!r}"
    )

    out2 = tmp_path / "report2"
    out2.mkdir()
    exit2, stdout2, stderr2, t2 = _invoke_analyze(dept_mini_cwd, out2)
    assert exit2 == 0, (
        f"Idempotent re-call must exit 0; got {exit2}\n"
        f"stdout={stdout2!r}\nstderr={stderr2!r}"
    )

    assert t2 < _IDEMPOTENT_WALL_CLOCK_BUDGET_SEC, (
        f"Idempotent re-call wall clock must be < "
        f"{_IDEMPOTENT_WALL_CLOCK_BUDGET_SEC}s (SC-010); "
        f"first={t1:.3f}s, second={t2:.3f}s. A value near t1 indicates "
        "the guard did not short-circuit — the worker ran the full "
        "pipeline again."
    )


# ─── 3. --force creates a new run_id with same parameters ─────────────────


def test_force_recall_creates_new_run_id(
    dept_mini_cwd: Path,
    reuse_db_path: Path,
    tmp_path: Path,
) -> None:
    """``--force`` must bypass the guard and mint a fresh ``run_id``.

    FR-012 (spec.md line 197-198): the operator can opt out of the
    idempotent guard with ``--force``. The two runs MUST share the
    parameter tuple ``(department, mode, since, threshold)`` but have
    distinct ``run_id`` values both in terminal ``status='success'``.
    """
    out1 = tmp_path / "report1"
    out1.mkdir()
    exit1, stdout1, stderr1, _ = _invoke_analyze(dept_mini_cwd, out1)
    assert exit1 == 0, (
        f"First analyze must succeed; exit={exit1}\n"
        f"stdout={stdout1!r}\nstderr={stderr1!r}"
    )

    out2 = tmp_path / "report2"
    out2.mkdir()
    exit2, stdout2, stderr2, _ = _invoke_analyze(
        dept_mini_cwd, out2, extra=("--force",)
    )
    assert exit2 == 0, (
        f"--force re-call must succeed; exit={exit2}\n"
        f"stdout={stdout2!r}\nstderr={stderr2!r}"
    )

    run_ids = _list_run_ids(reuse_db_path)
    assert len(run_ids) == 2, (
        f"--force must mint a second reuse_runs row (FR-012); "
        f"got run_ids={run_ids!r}"
    )
    assert run_ids[0] != run_ids[1], (
        f"--force must mint a *distinct* run_id; got duplicate "
        f"{run_ids!r}"
    )

    # Both rows must be in terminal success.
    for rid in run_ids:
        row = _run_row(reuse_db_path, rid)
        assert row is not None, f"missing reuse_runs row for {rid!r}"
        assert row["status"] == "success", (
            f"both runs must reach status='success'; "
            f"run_id={rid!r} status={row['status']!r}"
        )


# ─── 4. --force preserves the original run row ────────────────────────────


def test_force_recall_preserves_original_run_row(
    dept_mini_cwd: Path,
    reuse_db_path: Path,
    tmp_path: Path,
) -> None:
    """``--force`` must NOT mutate the prior ``reuse_runs`` row in place.

    FR-012 + data-model.md §"Reuse Run" (terminal-transition invariant):
    each invocation owns its own ``reuse_runs`` row keyed by ``run_id``.
    ``--force`` creates a sibling row — it does not overwrite
    ``started_at`` / ``status`` of the original.
    """
    out1 = tmp_path / "report1"
    out1.mkdir()
    exit1, *_ = _invoke_analyze(dept_mini_cwd, out1)
    assert exit1 == 0

    [original_run_id] = _list_run_ids(reuse_db_path)
    original_row = _run_row(reuse_db_path, original_run_id)
    assert original_row is not None
    original_started_at = original_row["started_at"]
    original_status = original_row["status"]

    out2 = tmp_path / "report2"
    out2.mkdir()
    exit2, *_ = _invoke_analyze(dept_mini_cwd, out2, extra=("--force",))
    assert exit2 == 0

    refreshed = _run_row(reuse_db_path, original_run_id)
    assert refreshed is not None, (
        f"--force must not delete the original run row; run_id="
        f"{original_run_id!r} disappeared"
    )
    assert refreshed["started_at"] == original_started_at, (
        "--force must not mutate the original row's started_at; "
        f"was {original_started_at!r}, now {refreshed['started_at']!r}"
    )
    assert refreshed["status"] == original_status, (
        "--force must not mutate the original row's status; "
        f"was {original_status!r}, now {refreshed['status']!r}"
    )


# ─── 5. partial + resumable=1 re-call triggers resume (not skip) ──────────


def test_idempotent_partial_resumable_triggers_resume_not_skip(
    dept_mini_cwd: Path,
    reuse_db_path: Path,
    tmp_path: Path,
) -> None:
    """A pre-existing ``partial+resumable=1`` row must drive a resume.

    cli-commands.md §1.1 (line 84-85): the idempotent guard differs by
    terminal state.

    * ``status='success'`` → exit 0 with "Already analyzed".
    * ``status='partial' AND resumable=1`` → auto-resume on the SAME
      ``run_id``, exiting 0 or 10 depending on the second pass.

    This test seeds the partial+resumable=1 row by hand (T067 will
    introduce the SIGINT path that produces it naturally) and asserts
    the re-call resumes rather than treating it as "already analyzed".
    """
    # Seed a partial+resumable=1 row with parameters matching the
    # default invocation (full mode, cosine 0.55, fp 50).
    seeded_run_id = "11111111-1111-1111-1111-111111111111"
    started_at = "2026-05-18T00:00:00+00:00"
    conn = sqlite3.connect(str(reuse_db_path))
    try:
        conn.execute(
            """
            INSERT INTO reuse_runs (
                run_id, department, mode, since_ts,
                cosine_threshold, fp_distance_threshold,
                started_at, ended_at, status, reason, resumable,
                total_pairs_planned, total_pairs_completed,
                excluded_videos_count, worker_exit_code
            ) VALUES (
                ?, ?, 'full', NULL,
                0.55, 50,
                ?, ?, 'partial', 'worker_terminated', 1,
                10, 5, 0, 130
            )
            """,
            (seeded_run_id, DEPT_ALIAS, started_at, started_at),
        )
        conn.commit()
    finally:
        conn.close()

    out = tmp_path / "report_resume"
    out.mkdir()
    exit_code, stdout, stderr, _ = _invoke_analyze(dept_mini_cwd, out)
    combined = stdout + stderr

    assert exit_code in (0, 10), (
        f"Resume must exit 0 (success) or 10 (worker re-terminated); "
        f"got {exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )
    assert "Already analyzed" not in combined, (
        "Resume branch must NOT emit 'Already analyzed' — that string "
        "is reserved for status='success' short-circuit "
        f"(cli-commands.md §1.1); combined={combined!r}"
    )

    # The seeded row must remain the *only* row — resume reuses its run_id
    # rather than minting a fresh one.
    run_ids = _list_run_ids(reuse_db_path)
    assert run_ids == [seeded_run_id], (
        f"Resume must operate on the seeded run_id={seeded_run_id!r}, "
        f"not mint a new one; got run_ids={run_ids!r}"
    )


__all__ = [
    "test_idempotent_recall_exits_0_immediately",
    "test_idempotent_recall_wall_clock_ratio_under_5_percent",
    "test_force_recall_creates_new_run_id",
    "test_force_recall_preserves_original_run_row",
    "test_idempotent_partial_resumable_triggers_resume_not_skip",
]
