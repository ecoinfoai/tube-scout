"""T049 RED — integration test for ``tube-scout reuse analyze --since`` (US2).

Spec 019 User Story 2 (P2 incremental). Builds on the US1 fixture
pattern (``tests/fixtures/dept_mini``) by extending the 5-video pool
with K=2 *new* videos and pre-seeding a successful prior full run so
the call under test is the *second* run on the database.

The CLI invocation under test:

.. code-block:: shell

    tube-scout reuse analyze \
        --department dept_mini_inc \
        --since 2026-05-10

Acceptance assertions (one per test function so failures pinpoint the
broken sub-invariant):

1. ``test_incremental_analyze_creates_run_with_mode_incremental`` —
   new ``reuse_runs`` row has ``mode='incremental'`` and ``since_ts``
   reflects the operator's ``--since`` value (data-model.md §"Reuse
   Run", cli-commands.md §1.1).
2. ``test_incremental_analyze_evaluates_k_times_n_plus_kc2_pairs`` —
   ``comparison_results`` bound to the new run holds exactly
   ``K * N + C(K, 2) == 2*5 + 1 == 11`` rows (FR-006 / FR-007 / US2
   Scenario 1).
3. ``test_incremental_analyze_skips_existing_pair_combinations`` — no
   row in the new run has *both* ``video_a_id`` and ``video_b_id`` in
   the pre-existing 5-video set (FR-006: incremental MUST NOT re-score
   the pre-existing N × N region).
4. ``test_incremental_analyze_terminates_success`` — the new run
   reaches terminal ``status='success'`` (data-model.md §"Reuse Run"
   state machine + cli-commands.md §1.1 exit code 0).

RED expectation today (Phase 3 closed, Phase 4 not yet started):

* The Rust worker only ships ``pair_iter::new_full`` — T053 lands the
  ``incremental`` mode. Today's incremental call iterates the *full*
  7-video pool and produces C(7, 2) == 21 rows, not 11.
* The worker's ``--since`` is parsed by clap but unused (main.rs:90).
* The orchestrator already forwards ``--since`` to the worker, so the
  ``mode='incremental'`` row IS written (assertions 1 + 4 may pass
  depending on the worker's exit code path); the K*N + C(K,2) and
  "no pre-existing pair" invariants WILL fail.

Either failure mode (wrong pair count, wrong filter set, or a worker
crash propagating a non-zero exit) is acceptable RED for T049.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner

from tests.fixtures.dept_mini_incremental import (
    ALL_VIDEO_IDS,
    CUTOFF_ISO,
    DEPT_ALIAS,
    EXISTING_VIDEO_IDS,
    NEW_VIDEO_IDS,
    PRIOR_RUN_ID,
    build_dept_mini_incremental,
)
from tube_scout.cli.main import app

# ─── Invariants ────────────────────────────────────────────────────────────

_K: Final[int] = len(NEW_VIDEO_IDS)
_N: Final[int] = len(EXISTING_VIDEO_IDS)

#: ``K * N + C(K, 2)`` — the exact pair count an incremental analyze must
#: produce per FR-006 / FR-007 / US2 Acceptance Scenario 1.
_EXPECTED_NEW_RUN_PAIRS: Final[int] = _K * _N + (_K * (_K - 1)) // 2

assert _EXPECTED_NEW_RUN_PAIRS == 11, (
    "fixture invariant: K=2 new + N=5 existing must yield exactly "
    "K*N + C(K,2) == 11 pairs (US2 Scenario 1)"
)
assert _K == len(NEW_VIDEO_IDS), "K must equal len(NEW_VIDEO_IDS)"
assert len(ALL_VIDEO_IDS) == _N + _K, "fixture invariant: 7 videos total"


# ─── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def dept_inc_cwd(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Materialize the dept_mini_inc fixture once per module.

    Returns the parent of the ``data/`` directory so tests can chdir
    into it before invoking the Typer CLI (cli-commands.md §2 boundary
    rule: ``data/<alias>/`` is resolved relative to cwd).
    """
    base = tmp_path_factory.mktemp("dept_mini_inc_root")
    build_dept_mini_incremental(base)
    return base


@pytest.fixture(scope="module")
def reuse_db_path(dept_inc_cwd: Path) -> Path:
    """Convenience handle to the v5 SQLite under the fixture."""
    return (
        dept_inc_cwd
        / "data"
        / DEPT_ALIAS
        / "02_analyze"
        / "content"
        / "content_reuse.db"
    )


@pytest.fixture(scope="module")
def incremental_cli_result(
    dept_inc_cwd: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[int, str, str, Path]:
    """Run ``tube-scout reuse analyze --since`` against the fixture once.

    The CLI resolves ``data/<alias>/`` relative to cwd (cli-commands.md
    §2), so this fixture chdirs into the fixture root for the duration
    of the invocation. ``--data-dir`` is intentionally not passed — the
    boundary surface in §1.1 omits it for the incremental flow as well.

    Returns:
        Tuple of ``(exit_code, stdout, stderr, output_dir)``.
    """
    output_dir = tmp_path_factory.mktemp("dept_mini_inc_report")
    runner = CliRunner()
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(dept_inc_cwd)
        result = runner.invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                DEPT_ALIAS,
                "--since",
                CUTOFF_ISO,
                "--output-dir",
                str(output_dir),
            ],
        )
    stdout = result.stdout
    try:
        stderr = result.stderr
    except ValueError:
        stderr = ""
    return result.exit_code, stdout, stderr, output_dir


# ─── 1. mode='incremental' + since_ts persisted ───────────────────────────


def test_incremental_analyze_creates_run_with_mode_incremental(
    incremental_cli_result: tuple[int, str, str, Path],
    reuse_db_path: Path,
) -> None:
    """The new ``reuse_runs`` row must record ``mode='incremental'`` + ``since_ts``.

    FR-006 + data-model.md §"Reuse Run": ``--since`` activates
    incremental mode; the cutoff value must be persisted on the run row
    so operators can reproduce the run later.
    """
    exit_code, stdout, stderr, _ = incremental_cli_result
    assert exit_code == 0, (
        "incremental analyze must exit 0 on a healthy fixture "
        f"(US2 Scenario 1); got {exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    new_run_id = _latest_run_id_excluding(reuse_db_path, PRIOR_RUN_ID)
    assert new_run_id != PRIOR_RUN_ID, (
        "Incremental analyze must register a NEW run_id distinct from "
        f"the pre-seeded prior full run ({PRIOR_RUN_ID!r}); got {new_run_id!r}."
    )

    conn = sqlite3.connect(str(reuse_db_path))
    try:
        row = conn.execute(
            "SELECT mode, since_ts FROM reuse_runs WHERE run_id = ?",
            (new_run_id,),
        ).fetchone()
    finally:
        conn.close()

    assert row is not None, (
        f"reuse_runs missing row for new run_id={new_run_id!r}; "
        "orchestrator must INSERT before invoking the worker."
    )
    mode, since_ts = row
    assert mode == "incremental", (
        f"FR-006: ``--since`` must activate mode='incremental'; "
        f"got mode={mode!r}."
    )
    assert since_ts is not None and CUTOFF_ISO in since_ts, (
        f"data-model.md §'Reuse Run': since_ts must persist the operator's "
        f"--since value ({CUTOFF_ISO!r}); got since_ts={since_ts!r}."
    )


# ─── 2. Pair count == K*N + C(K, 2) ───────────────────────────────────────


def test_incremental_analyze_evaluates_k_times_n_plus_kc2_pairs(
    incremental_cli_result: tuple[int, str, str, Path],
    reuse_db_path: Path,
) -> None:
    """``comparison_results`` for the new run must hold exactly 11 rows.

    FR-006 + FR-007 + US2 Scenario 1: incremental analyze evaluates
    *only* K × N cross-pairs plus the K-pairwise nC2 (default
    behavior; ``--no-new-pair-nc2`` would drop the latter). For K=2
    and N=5: ``2 * 5 + 1 == 11`` rows.

    Today's RED: the Rust worker still uses ``pair_iter::new_full`` so
    it walks the full 7-video pool and produces ``C(7, 2) == 21`` rows.
    This assertion is the regression guard for T053 / T054.
    """
    exit_code, stdout, stderr, _ = incremental_cli_result
    assert exit_code == 0, (
        "incremental analyze must exit 0; "
        f"got {exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    new_run_id = _latest_run_id_excluding(reuse_db_path, PRIOR_RUN_ID)

    conn = sqlite3.connect(str(reuse_db_path))
    try:
        (pair_count,) = conn.execute(
            "SELECT COUNT(*) FROM comparison_results WHERE run_id = ?",
            (new_run_id,),
        ).fetchone()
    finally:
        conn.close()

    assert pair_count == _EXPECTED_NEW_RUN_PAIRS, (
        f"FR-006/FR-007/US2 Scenario 1: incremental analyze must produce "
        f"exactly K*N + C(K,2) == {_EXPECTED_NEW_RUN_PAIRS} pairs for the "
        f"new run (K={_K}, N={_N}); got {pair_count}. "
        "A higher count means the worker is iterating the full pool "
        "(pair_iter::new_full leaking into incremental mode — T053 owns "
        "the incremental constructor)."
    )


# ─── 3. No pair has BOTH endpoints in the pre-existing set ────────────────


def test_incremental_analyze_skips_existing_pair_combinations(
    incremental_cli_result: tuple[int, str, str, Path],
    reuse_db_path: Path,
) -> None:
    """No new-run row may have both endpoints inside the pre-existing N=5.

    FR-006: incremental mode MUST NOT re-score the pre-existing N × N
    region. Every row in the new run must touch at least one of the
    K=2 new videos (``vid_6`` or ``vid_7`` ∈ {video_a_id, video_b_id}).
    """
    exit_code, stdout, stderr, _ = incremental_cli_result
    assert exit_code == 0, (
        "incremental analyze must exit 0; "
        f"got {exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    new_run_id = _latest_run_id_excluding(reuse_db_path, PRIOR_RUN_ID)
    existing_set = set(EXISTING_VIDEO_IDS)
    new_set = set(NEW_VIDEO_IDS)

    conn = sqlite3.connect(str(reuse_db_path))
    try:
        rows = conn.execute(
            "SELECT video_a_id, video_b_id FROM comparison_results "
            "WHERE run_id = ?",
            (new_run_id,),
        ).fetchall()
    finally:
        conn.close()

    both_pre_existing = [
        (a, b) for (a, b) in rows if a in existing_set and b in existing_set
    ]
    assert not both_pre_existing, (
        "FR-006: incremental analyze must not re-evaluate pairs whose "
        "both endpoints are in the pre-existing N=5 set. Found "
        f"{len(both_pre_existing)} such row(s) under run_id={new_run_id!r}: "
        f"{both_pre_existing[:5]!r}{'…' if len(both_pre_existing) > 5 else ''}"
    )

    # Symmetric positive check: every row must touch the new set.
    new_touching = [
        (a, b) for (a, b) in rows if a in new_set or b in new_set
    ]
    assert len(new_touching) == len(rows), (
        f"FR-006: every incremental pair must touch the new K={_K} set "
        f"(vid_6/vid_7). {len(rows) - len(new_touching)} row(s) violate this "
        f"under run_id={new_run_id!r}."
    )


# ─── 4. status='success' terminal state ───────────────────────────────────


def test_incremental_analyze_terminates_success(
    incremental_cli_result: tuple[int, str, str, Path],
    reuse_db_path: Path,
) -> None:
    """The new ``reuse_runs`` row must reach ``status='success'``.

    US2 Acceptance Scenario 1: a clean incremental call terminates
    successfully (data-model.md §"Reuse Run" state machine, exit code
    0 per cli-commands.md §1.1).
    """
    exit_code, stdout, stderr, _ = incremental_cli_result
    assert exit_code == 0, (
        "incremental analyze must exit 0 on a clean run; "
        f"got {exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    new_run_id = _latest_run_id_excluding(reuse_db_path, PRIOR_RUN_ID)
    conn = sqlite3.connect(str(reuse_db_path))
    try:
        row = conn.execute(
            "SELECT status FROM reuse_runs WHERE run_id = ?",
            (new_run_id,),
        ).fetchone()
    finally:
        conn.close()

    assert row is not None, (
        f"reuse_runs missing row for new run_id={new_run_id!r}."
    )
    (status,) = row
    assert status == "success", (
        f"data-model.md §'Reuse Run' state machine: terminal status "
        f"on a clean incremental run must be 'success'; got {status!r}."
    )


# ─── Helpers ──────────────────────────────────────────────────────────────


def _latest_run_id_excluding(db_path: Path, prior_run_id: str) -> str:
    """Return the most-recent ``run_id`` in ``reuse_runs`` other than ``prior_run_id``.

    The fixture pre-seeds one prior full run (``prior_run_id``); the
    only other row after a clean incremental analyze is the run under
    test.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT run_id FROM reuse_runs "
            "WHERE run_id <> ? "
            "ORDER BY started_at DESC LIMIT 1",
            (prior_run_id,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None, (
        f"reuse_runs holds no run other than the seeded {prior_run_id!r} "
        f"in {db_path}; the orchestrator must INSERT a new run row before "
        "the worker starts."
    )
    return row[0]
