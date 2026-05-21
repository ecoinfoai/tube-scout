"""T059 RED — integration test for ``tube-scout reuse analyze`` crash recovery.

Spec 019 User Story 3 (P3, spec.md lines 85-119) — *분석 워커 프로세스
격리 + 자동 복구*. The test exercises two acceptance scenarios end-to-end
through a real ``subprocess.Popen`` invocation of the Typer CLI:

1. **SIGKILL mid-run** (spec.md acceptance scenario 1): the worker is
   killed via ``os.kill(pid, SIGKILL)`` after at least one
   ``reuse_checkpoints`` commit has landed. The Python orchestrator
   must survive the signal, map it to exit code ``10``, and finalize
   the ``reuse_runs`` row as ``status='partial'``,
   ``reason='worker_terminated'``, ``resumable=1``,
   ``worker_exit_code=<sig>`` (worker-protocol.md §5 rows 6-8 + §8
   SIGKILL/SIGSEGV branch).
2. **Same-command resume** (spec.md acceptance scenario 2): a second
   invocation of the *exact same* analyze command must detect the
   partial / resumable=1 run, hand the worker ``--resume-from
   <last_completed_pair_idx>``, and converge on ``status='success'``
   with **zero** pair reprocessing — every ``(video_a_id, video_b_id)``
   row appears exactly once in ``comparison_results`` for that
   ``run_id`` (worker-protocol.md §7, sqlite-schema.md §5.4
   "checkpoint 삭제").

RED expectation today (Phase 5 tests land before T066-T070):

* T067 has not implemented the worker's SIGINT/SIGTERM handler — SIGKILL
  bypasses it anyway, so the orchestrator's existing signal mapping
  (services/reuse_orchestrator.py ``_map_worker_exit``) may already
  surface exit 10 + partial. Tests 1-3 hinge on the SIGKILL window
  hitting at the right moment; if the worker completes first they fail
  with "exit_code=0 instead of 10" — also a clean RED.
* T068 has not wired ``--resume-from`` to ``pair_iter.skip()`` — the
  resume invocation will either run fresh (no skip) or fail outright.
* T070 has not added the idempotent guard that detects the previous
  partial run and routes it back through the same ``run_id`` —
  without that the second invocation starts a *new* run_id and tests
  4-5 fail with "different run_id" / "duplicate pair rows".

The test is intentionally marked ``slow`` so the default
``-m "not slow"`` deselect (pyproject.toml ``addopts``) keeps it out
of the lean unit/integration sweep; CI / Phase 5 implementers opt-in
with ``uv run pytest -m slow tests/integration/test_reuse_worker_crash_recovery.py``.

References:
    specs/019-reuse-rust-worker/spec.md US3 acceptance scenarios 1 + 2.
    specs/019-reuse-rust-worker/contracts/worker-protocol.md §5, §6, §7.
    specs/019-reuse-rust-worker/data-model.md §"Reuse Checkpoint".
    specs/019-reuse-rust-worker/tasks.md T059.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Final

import pytest

from tests.fixtures.dept_large import DEPT_ALIAS, build_dept_large

pytestmark = pytest.mark.slow

# ─── Constants ─────────────────────────────────────────────────────────────

#: Python exit code surfaced by the orchestrator on SIGKILL recovery
#: (worker-protocol.md §5 row 8).
_EXPECTED_KILL_EXIT_CODE: Final[int] = 10

#: ``reuse_runs.status`` and ``reuse_runs.reason`` mandated by the SIGKILL
#: recovery UPDATE (worker-protocol.md §5 row 8 + §8 SIGKILL/SIGSEGV
#: branch).
_EXPECTED_PARTIAL_STATUS: Final[str] = "partial"
_EXPECTED_PARTIAL_REASON: Final[str] = "worker_terminated"
_EXPECTED_RESUMABLE: Final[int] = 1

#: Hard ceiling on the first (interrupted) invocation. Worker on a
#: dept_large-sized fixture finishes in roughly 300 ms in release mode;
#: 90 s leaves ample headroom for debug builds + slower CI hosts while
#: still failing fast if the orchestrator hangs.
_KILL_TIMEOUT_SEC: Final[float] = 90.0

#: Hard ceiling on the resume invocation. The resumed worker has at
#: most ``TOTAL_PAIRS`` pairs left and the idempotent guard short-
#: circuits on a clean ``success``.
_RESUME_TIMEOUT_SEC: Final[float] = 90.0

#: How long to wait between stdout poll iterations while looking for
#: a tier2 progress line. 25 ms keeps the busy-wait CPU cost low while
#: still giving the test a ~40 Hz sampling rate against the worker's
#: per-batch emit cadence.
_POLL_INTERVAL_SEC: Final[float] = 0.025


# ─── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def dept_large_cwd(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Materialise the ``dept_large`` synthetic fixture once per module.

    The fixture is expensive to build (300 videos × 1024-dim float64
    embeddings ≈ 2.2 MB parquet plus 300 SQLite rows) so we cache it at
    module scope. The crash-recovery + resume tests must share state
    because the resume test reads the partial state the kill test wrote.

    Returns:
        The parent of the ``data/`` directory. CLI tests chdir into this
        path before invoking ``tube-scout reuse`` (cli-commands.md §2
        boundary table).
    """
    base = tmp_path_factory.mktemp("dept_large_root")
    build_dept_large(base)
    return base


@pytest.fixture(scope="module")
def reuse_db_path(dept_large_cwd: Path) -> Path:
    """Convenience handle to the v5 SQLite under the fixture."""
    return (
        dept_large_cwd
        / "data"
        / DEPT_ALIAS
        / "02_analyze"
        / "content"
        / "content_reuse.db"
    )


@pytest.fixture(scope="module")
def cli_argv() -> list[str]:
    """argv shared by the kill and resume invocations.

    The two invocations MUST agree on every parameter that goes into
    the idempotent-guard key (department, mode, since, thresholds) —
    T070 partitions the resume lookup on exactly those fields per
    sqlite-schema.md §5.1.
    """
    return [
        _resolve_cli(),
        "reuse",
        "analyze",
        "--department",
        DEPT_ALIAS,
        "--cosine-threshold",
        "0.55",
        "--fp-distance-threshold",
        "50",
    ]


@pytest.fixture(scope="module")
def crash_and_resume_outcomes(
    dept_large_cwd: Path,
    reuse_db_path: Path,
    cli_argv: list[str],
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, object]:
    """Run analyze, SIGKILL the worker mid-run, then resume.

    The fixture caches the *outcomes* of both invocations so the five
    test cases share a single end-to-end execution. Re-running the
    subprocess twice per case would be ~30 s of wall clock on a release
    build (worse on debug / CI), which would tip the suite over the
    ``slow`` budget gratuitously.

    Returns:
        Dictionary with keys:

        * ``kill_exit_code`` — Python process exit code from the SIGKILL
          invocation.
        * ``kill_stdout`` / ``kill_stderr`` — captured streams.
        * ``kill_signal`` — POSIX signal number sent to the worker
          (``signal.SIGKILL`` if the kill succeeded, ``None`` if the
          worker exited before the kill window opened).
        * ``kill_run_id`` — ``run_id`` the first invocation registered
          (resolved from ``reuse_runs`` after exit).
        * ``resume_exit_code`` — exit code from the resume invocation.
        * ``resume_stdout`` / ``resume_stderr`` — captured streams.
        * ``resume_run_id`` — ``run_id`` of the second invocation (same
          as ``kill_run_id`` iff the idempotent guard recognised the
          partial run).
    """
    output_kill = tmp_path_factory.mktemp("dept_large_kill_report")
    output_resume = tmp_path_factory.mktemp("dept_large_resume_report")

    # ── First invocation: SIGKILL mid-run ───────────────────────────────
    env = _child_env(dept_large_cwd)
    argv_kill = list(cli_argv) + ["--output-dir", str(output_kill)]
    kill_run_id_before = _all_run_ids(reuse_db_path)

    kill_proc = subprocess.Popen(  # noqa: S603 — argv is built internally
        argv_kill,
        cwd=str(dept_large_cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        bufsize=1,
    )
    try:
        kill_signal, kill_stdout_lines = _poll_until_tier2_then_kill(kill_proc)
        kill_proc.wait(timeout=_KILL_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        kill_proc.kill()
        kill_proc.wait(timeout=5)
        pytest.fail(
            "First (kill) invocation did not terminate within "
            f"{_KILL_TIMEOUT_SEC}s — orchestrator hang suspected."
        )
    kill_stdout_remainder = kill_proc.stdout.read() if kill_proc.stdout else ""
    kill_stderr = kill_proc.stderr.read() if kill_proc.stderr else ""
    kill_stdout = "\n".join(kill_stdout_lines) + ("\n" + kill_stdout_remainder).rstrip()
    kill_exit_code = kill_proc.returncode

    kill_run_ids_after = _all_run_ids(reuse_db_path)
    new_run_ids = [r for r in kill_run_ids_after if r not in kill_run_id_before]
    kill_run_id = new_run_ids[0] if new_run_ids else None

    # Snapshot the partial-state surface BEFORE the resume invocation
    # mutates the row. With T070 wired in, the resume invocation reuses
    # the same ``run_id`` and transitions it from ``partial`` to
    # ``success`` (or back to ``partial`` if it crashes again), so tests
    # 2 + 3 that assert on the SIGKILL terminal state must observe it
    # here — not via a post-resume SELECT.
    kill_run_row: tuple[object, ...] | None = None
    kill_checkpoint_idx: int | None = None
    if kill_run_id is not None:
        kill_run_row = _select_one_row(
            reuse_db_path,
            "SELECT status, reason, resumable, worker_exit_code "
            "FROM reuse_runs WHERE run_id = ?",
            (kill_run_id,),
        )
        checkpoint_row = _select_one_row(
            reuse_db_path,
            "SELECT last_completed_pair_idx FROM reuse_checkpoints "
            "WHERE run_id = ?",
            (kill_run_id,),
        )
        if checkpoint_row is not None:
            kill_checkpoint_idx = int(checkpoint_row[0])

    # ── Second invocation: same command, expect resume ──────────────────
    argv_resume = list(cli_argv) + ["--output-dir", str(output_resume)]
    resume_proc = subprocess.Popen(  # noqa: S603 — argv is built internally
        argv_resume,
        cwd=str(dept_large_cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )
    try:
        resume_stdout, resume_stderr = resume_proc.communicate(
            timeout=_RESUME_TIMEOUT_SEC
        )
    except subprocess.TimeoutExpired:
        resume_proc.kill()
        resume_proc.wait(timeout=5)
        pytest.fail(
            "Resume invocation did not terminate within "
            f"{_RESUME_TIMEOUT_SEC}s — resume flow hang suspected."
        )
    resume_exit_code = resume_proc.returncode

    resume_run_ids = _all_run_ids(reuse_db_path)
    resume_only = [r for r in resume_run_ids if r not in kill_run_ids_after]
    # When the idempotent guard recognises the partial run the resume
    # invocation re-uses ``kill_run_id`` and ``resume_only`` is empty.
    resume_run_id = resume_only[0] if resume_only else kill_run_id

    return {
        "kill_exit_code": kill_exit_code,
        "kill_stdout": kill_stdout,
        "kill_stderr": kill_stderr,
        "kill_signal": kill_signal,
        "kill_run_id": kill_run_id,
        "kill_run_row": kill_run_row,
        "kill_checkpoint_idx": kill_checkpoint_idx,
        "resume_exit_code": resume_exit_code,
        "resume_stdout": resume_stdout,
        "resume_stderr": resume_stderr,
        "resume_run_id": resume_run_id,
    }


# ─── 1. Python exit code is 10 on SIGKILL ─────────────────────────────────


def test_sigkill_mid_run_exits_python_10(
    crash_and_resume_outcomes: dict[str, object],
) -> None:
    """The orchestrator must surface Python exit code ``10`` after SIGKILL.

    worker-protocol.md §5 row 8 + §8 SIGKILL/SIGSEGV branch: the
    orchestrator detects the signalled exit (137/139/negative), maps to
    Python exit ``10``, and finalizes the ``reuse_runs`` row. The
    fixture builder sizes the run so the SIGKILL hits before completion
    — if the worker completes naturally before the poll window opens the
    assertion fails with "kill_signal=None" which is the correct RED
    breadcrumb for the implementer.
    """
    exit_code = crash_and_resume_outcomes["kill_exit_code"]
    kill_signal = crash_and_resume_outcomes["kill_signal"]
    kill_stderr = crash_and_resume_outcomes["kill_stderr"]
    assert kill_signal == signal.SIGKILL, (
        "SIGKILL poller did not fire before the worker completed; "
        "increase dept_large.VIDEO_COUNT or lower _POLL_INTERVAL_SEC. "
        f"kill_signal={kill_signal!r} stderr={kill_stderr!r}"
    )
    assert exit_code == _EXPECTED_KILL_EXIT_CODE, (
        f"Python exit code after SIGKILL must be {_EXPECTED_KILL_EXIT_CODE} "
        "(worker-protocol.md §5 row 8). "
        f"Got exit_code={exit_code}. stderr={kill_stderr!r}"
    )


# ─── 2. reuse_runs row reaches partial / worker_terminated ────────────────


def test_sigkill_mid_run_persists_partial_state(
    crash_and_resume_outcomes: dict[str, object],
    reuse_db_path: Path,
) -> None:
    """``reuse_runs`` must terminate as partial / worker_terminated / resumable=1.

    The Rust worker cannot UPDATE the row from inside a SIGKILL because
    the signal bypasses every handler — worker-protocol.md §8 makes this
    the orchestrator's responsibility (``_recover_terminated_run`` in
    services/reuse_orchestrator.py).

    Implementation note: the fixture snapshots ``reuse_runs`` BEFORE the
    resume invocation mutates the row (T070 reuses the run_id and
    eventually transitions it back to ``success``). Reading from the
    snapshot keeps this test focused on the SIGKILL terminal state.
    """
    run_id = crash_and_resume_outcomes["kill_run_id"]
    assert run_id is not None, (
        "First invocation did not register a reuse_runs row at all; "
        "the orchestrator must INSERT in `status='running'` before "
        "spawning the worker (worker-protocol.md §2 + §4.5)."
    )

    row = crash_and_resume_outcomes["kill_run_row"]
    assert row is not None, (
        "Fixture snapshot missing for the SIGKILLed run "
        f"(run_id={run_id!r}); see fixture body where kill_run_row is "
        "populated between kill and resume invocations."
    )
    status, reason, resumable, worker_exit_code = row
    assert status == _EXPECTED_PARTIAL_STATUS, (
        f"reuse_runs.status must be {_EXPECTED_PARTIAL_STATUS!r} after "
        f"SIGKILL recovery; got {status!r} reason={reason!r} "
        f"worker_exit_code={worker_exit_code!r} "
        "(worker-protocol.md §5 row 8)."
    )
    assert reason == _EXPECTED_PARTIAL_REASON, (
        f"reuse_runs.reason must be {_EXPECTED_PARTIAL_REASON!r} after "
        f"SIGKILL recovery; got {reason!r} status={status!r} "
        "(data-model.md §'reason 코드')."
    )
    assert resumable == _EXPECTED_RESUMABLE, (
        f"reuse_runs.resumable must be {_EXPECTED_RESUMABLE} after "
        f"SIGKILL recovery; got {resumable!r} reason={reason!r} "
        "(worker-protocol.md §5 row 8)."
    )
    # SIGKILL = signal 9 → POSIX-reported exit code 137 (128 + 9). The
    # orchestrator's `_recover_terminated_run` passes the raw exit code
    # through to ``reuse_runs.worker_exit_code``.
    assert worker_exit_code in (137, -signal.SIGKILL.value), (
        "reuse_runs.worker_exit_code must match the signal that killed "
        "the worker (137 on POSIX-reported, -9 if Python surfaced the "
        f"negative form); got {worker_exit_code!r}."
    )


# ─── 3. reuse_checkpoints row present ─────────────────────────────────────


def test_sigkill_mid_run_writes_checkpoint_row(
    crash_and_resume_outcomes: dict[str, object],
    reuse_db_path: Path,
) -> None:
    """At least one ``reuse_checkpoints`` row must exist for the run_id.

    The worker's ``commit_batch`` UPSERTs ``reuse_checkpoints`` inside
    every checkpointed transaction (worker-protocol.md §4 #3 +
    sqlite-schema.md §5.3). If the SIGKILL fires before the first batch
    commits there is no row to resume from — the fixture sizing in
    :mod:`tests.fixtures.dept_large` guarantees at least one batch
    boundary at the default ``--checkpoint-every`` of 1024 pairs
    (research.md §10).
    """
    run_id = crash_and_resume_outcomes["kill_run_id"]
    assert run_id is not None, (
        "First invocation did not register a reuse_runs row at all; "
        "see test_sigkill_mid_run_persists_partial_state for context."
    )

    # The fixture snapshots ``last_completed_pair_idx`` between the
    # kill and resume invocations. The resume path's ON-COMPLETE
    # checkpoint cleanup (sqlite-schema.md §5.4) would otherwise delete
    # the row before this test could observe it.
    last_completed_pair_idx = crash_and_resume_outcomes["kill_checkpoint_idx"]
    assert last_completed_pair_idx is not None, (
        "reuse_checkpoints missing row for the SIGKILLed run "
        f"(run_id={run_id!r}); the worker's commit_batch UPSERT must "
        "land before SIGKILL exposes the resume contract."
    )
    assert last_completed_pair_idx >= 0, (
        "last_completed_pair_idx must be a non-negative pair index "
        f"(data-model.md §'Reuse Checkpoint'); got {last_completed_pair_idx!r}."
    )


# ─── 4. Resume invocation converges on success ────────────────────────────


def test_resume_after_sigkill_completes_with_success(
    crash_and_resume_outcomes: dict[str, object],
    reuse_db_path: Path,
) -> None:
    """A second invocation of the same command must resume and succeed.

    spec.md US3 acceptance scenario 2: the idempotent guard
    (T070) detects ``status='partial' AND resumable=1`` and hands the
    worker ``--resume-from <last_completed_pair_idx>``. The worker
    skips already-processed pairs and finishes with ``status='success'``
    on the same ``run_id`` (worker-protocol.md §7).
    """
    kill_run_id = crash_and_resume_outcomes["kill_run_id"]
    resume_run_id = crash_and_resume_outcomes["resume_run_id"]
    resume_exit_code = crash_and_resume_outcomes["resume_exit_code"]
    resume_stderr = crash_and_resume_outcomes["resume_stderr"]

    assert resume_exit_code == 0, (
        "Resume invocation must exit 0 once the worker finishes the "
        f"remaining pairs; got {resume_exit_code}. "
        f"stderr={resume_stderr!r}"
    )
    assert resume_run_id == kill_run_id, (
        "Resume invocation must operate on the SAME run_id as the "
        f"interrupted run (worker-protocol.md §7). "
        f"kill_run_id={kill_run_id!r} resume_run_id={resume_run_id!r}"
    )

    row = _select_one_row(
        reuse_db_path,
        "SELECT status, reason, resumable FROM reuse_runs WHERE run_id = ?",
        (kill_run_id,),
    )
    status, reason, resumable = row
    assert status == "success", (
        "reuse_runs.status must converge to 'success' after a clean "
        f"resume; got {status!r} reason={reason!r} resumable={resumable!r} "
        "(sqlite-schema.md §5.4)."
    )


# ─── 5. No pair is reprocessed during the resume ──────────────────────────


def test_resume_after_sigkill_does_not_reprocess_pairs(
    crash_and_resume_outcomes: dict[str, object],
    reuse_db_path: Path,
) -> None:
    """Each pair must appear exactly once in ``comparison_results`` per run.

    spec.md US3 acceptance scenario 2 + sqlite-schema.md §2.3 unique
    index ``idx_comparison_results_unique_pair_per_run`` together
    mandate exactly-once persistence: a resume that re-iterates pairs
    already committed by the killed run would violate the index (SQLite
    would raise) and the spec invariant (재처리 0).

    The assertion has TWO halves so neither timing flake nor a partial
    resume can mask a regression:

    1. ``COUNT(*) == TOTAL_PAIRS`` — the full nC2 pool must be
       persisted exactly once (FR-015/FR-016 + SC-005 regression).
    2. No ``(video_a_id, video_b_id)`` appears twice under
       ``kill_run_id`` — even with the unique index in place,
       duplicate-row attempts would surface as a *resume failure*
       upstream; this query catches the case where the index was
       dropped or the resume wrote rows under a different run_id and
       merged them back via UPDATE (which would slip past the index).
    """
    from tests.fixtures.dept_large import TOTAL_PAIRS

    kill_run_id = crash_and_resume_outcomes["kill_run_id"]
    resume_run_id = crash_and_resume_outcomes["resume_run_id"]
    assert kill_run_id is not None, (
        "First invocation did not register a reuse_runs row at all; "
        "see test_sigkill_mid_run_persists_partial_state for context."
    )
    # Precondition: resume must have re-used the SAME run_id (otherwise
    # the "no reprocessing" question is meaningless — two different
    # runs trivially carry independent row sets).
    assert resume_run_id == kill_run_id, (
        "Resume invocation must operate on the kill invocation's "
        f"run_id (worker-protocol.md §7). kill={kill_run_id!r} "
        f"resume={resume_run_id!r}"
    )

    conn = sqlite3.connect(str(reuse_db_path))
    try:
        (total_rows,) = conn.execute(
            "SELECT COUNT(*) FROM comparison_results WHERE run_id = ?",
            (kill_run_id,),
        ).fetchone()
        duplicate_rows = conn.execute(
            "SELECT video_a_id, video_b_id, COUNT(*) AS n "
            "FROM comparison_results "
            "WHERE run_id = ? "
            "GROUP BY video_a_id, video_b_id "
            "HAVING n > 1 "
            "LIMIT 5",
            (kill_run_id,),
        ).fetchall()
    finally:
        conn.close()

    assert total_rows == TOTAL_PAIRS, (
        "Resumed run must persist exactly C(N, 2) == "
        f"{TOTAL_PAIRS} comparison_results rows (FR-015/FR-016 + "
        f"SC-005); got {total_rows} for run_id={kill_run_id!r}."
    )
    assert duplicate_rows == [], (
        "Resume must not reprocess pairs already committed before the "
        "SIGKILL (worker-protocol.md §7 NON-NEGOTIABLE pair iterator "
        f"determinism). Found duplicate rows: {duplicate_rows!r}"
    )


# ─── Helpers ──────────────────────────────────────────────────────────────


def _resolve_cli() -> str:
    """Locate the ``tube-scout`` console script for the test subprocess.

    Prefers the ``.venv/bin/tube-scout`` shipped by ``uv sync`` so the
    test is hermetic against the operator's ``$PATH``. Falls back to
    ``python -m tube_scout.cli.main`` if the script is unavailable
    (e.g. running tests directly against a source checkout without an
    installed entry point).
    """
    venv_bin = Path(sys.executable).parent / "tube-scout"
    if venv_bin.exists() and os.access(venv_bin, os.X_OK):
        return str(venv_bin)
    return sys.executable + " -m tube_scout.cli.main"


def _child_env(cwd: Path) -> dict[str, str]:
    """Build the env handed to the test subprocess.

    The fixture directory is sometimes outside the repo tree (pytest
    tmp_path_factory), so ``TUBE_SCOUT_REPO_ROOT`` is set explicitly to
    the repository root so :func:`tube_scout.cli.reuse._resolve_repo_root`
    can locate ``rust/target/release/tube-scout-worker``.

    Args:
        cwd: Fixture root the CLI subprocess will be invoked from.

    Returns:
        Environment dict suitable for :func:`subprocess.Popen`.
    """
    env = os.environ.copy()
    env["TUBE_SCOUT_REPO_ROOT"] = str(_repo_root())
    # Force non-TTY stdout so the orchestrator picks `_passthrough_jsonlines`
    # — the JSON line stream is the only way for the poller to see when
    # tier2 has committed at least one batch.
    env["NO_COLOR"] = "1"
    return env


def _repo_root() -> Path:
    """Best-effort repository root resolution for env propagation."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "rust" / "Cargo.toml").exists():
            return parent
    return here.parents[2]


def _poll_until_tier2_then_kill(
    proc: subprocess.Popen[str],
) -> tuple[int | None, list[str]]:
    """Poll the orchestrator's stdout until a batch commits, then SIGKILL.

    The orchestrator forwards every JSON progress line from the worker
    onto its own stdout (``_passthrough_jsonlines``). The worker emits:

    1. an ``init`` line,
    2. two ``tier1`` lines (entry done=0 + exit done=N),
    3. a ``tier2`` *entry* line with done=0 (BEFORE any batch commit),
    4. one ``tier2`` line per ``--checkpoint-every`` (default 1024)
       pair-batch that *just* committed (worker-protocol.md §4 + main.rs
       ``commit_batch`` call at line 444),
    5. ``writing`` then ``done``.

    A SIGKILL on receipt of the very first ``tier2`` line catches the
    worker BEFORE any batch has committed → no ``reuse_checkpoints`` row
    is written and the resume path has nothing to skip from. The poll
    therefore waits for *either*:

    * a second ``tier2`` line (post-batch-commit emit per #4 above), or
    * any ``writing``/``done`` line (worker raced past tier2 — also
      acceptable because the trailing partial-batch flush at
      main.rs:462 still wrote the final checkpoint UPSERT).

    Args:
        proc: Already-spawned orchestrator subprocess with PIPE'd
            stdout.

    Returns:
        Tuple ``(signal_sent, stdout_lines_seen)``. ``signal_sent`` is
        :data:`signal.SIGKILL` when the kill succeeded or ``None`` when
        the worker completed before the poll window opened (the
        downstream tests will report this as a fixture-sizing failure
        with a clear breadcrumb).
    """
    if not shutil.which("ps"):
        # On hosts without `ps` we still rely on /proc/<pid>/task/<pid>/
        # children which is part of the standard procfs surface on Linux
        # (Constitution §5.1). The check is purely defensive in case a
        # very minimal CI container happens to omit /proc.
        pass

    deadline = time.monotonic() + _KILL_TIMEOUT_SEC
    lines: list[str] = []
    tier2_seen_count = 0
    ready_to_kill = False
    sent_signal: int | None = None

    assert proc.stdout is not None
    while time.monotonic() < deadline and proc.poll() is None:
        line = proc.stdout.readline()
        if not line:
            time.sleep(_POLL_INTERVAL_SEC)
            continue
        stripped = line.rstrip("\n")
        lines.append(stripped)
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        phase = record.get("phase")
        if phase == "tier2":
            tier2_seen_count += 1
            # The first tier2 line is the phase-entry emit (no commit
            # yet). The second tier2 line is the first post-batch-
            # commit emit — by that point reuse_checkpoints carries a
            # last_completed_pair_idx the resume flow can act on.
            if tier2_seen_count >= 2:
                ready_to_kill = True
                break
        elif phase in ("writing", "done"):
            # Worker raced past tier2. The trailing partial-batch
            # flush still wrote a final checkpoint UPSERT before this
            # line was emitted, so a SIGKILL here would still leave a
            # valid resume target. In practice ``done`` will already
            # have triggered the worker's exit; ``writing`` is the
            # only short window where the kill can still race in
            # before terminal_run finalizes the row.
            ready_to_kill = phase == "writing"
            break

    if not ready_to_kill:
        return None, lines

    worker_pid = _find_worker_pid(proc.pid)
    if worker_pid is None:
        return None, lines
    try:
        os.kill(worker_pid, signal.SIGKILL)
        sent_signal = signal.SIGKILL
    except ProcessLookupError:
        # Worker exited between the /proc scan and the kill — treat as
        # a race-loss; downstream tests fail with kill_signal=None.
        return None, lines

    return sent_signal, lines


def _find_worker_pid(parent_pid: int, *, max_depth: int = 3) -> int | None:
    """Locate the ``tube-scout-worker`` descendant of ``parent_pid``.

    The orchestrator (a child of our Popen) spawns the worker as its
    own subprocess. We descend the /proc children tree up to
    ``max_depth`` levels because intermediate shells (`uv run`, console
    script shim) can introduce extra hops.

    Args:
        parent_pid: PID of the Python orchestrator subprocess we
            launched.
        max_depth: Maximum descent depth to bound the search.

    Returns:
        PID of the ``tube-scout-worker`` process, or ``None`` if none
        is found within the depth budget.
    """
    frontier: list[tuple[int, int]] = [(parent_pid, 0)]
    seen: set[int] = set()
    while frontier:
        pid, depth = frontier.pop(0)
        if pid in seen or depth > max_depth:
            continue
        seen.add(pid)
        comm = _read_comm(pid)
        if comm == "tube-scout-work" or comm == "tube-scout-worker":
            return pid
        for child_pid in _read_children(pid):
            frontier.append((child_pid, depth + 1))
    return None


def _read_comm(pid: int) -> str:
    """Return the comm name of ``pid`` or empty string on read failure."""
    path = Path(f"/proc/{pid}/comm")
    try:
        return path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return ""


def _read_children(pid: int) -> list[int]:
    """Return the child PIDs of ``pid`` per ``/proc/<pid>/task/<pid>/children``."""
    path = Path(f"/proc/{pid}/task/{pid}/children")
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return []
    if not raw:
        return []
    out: list[int] = []
    for token in raw.split():
        try:
            out.append(int(token))
        except ValueError:
            continue
    return out


def _all_run_ids(db_path: Path) -> set[str]:
    """Return every ``run_id`` currently present in ``reuse_runs``.

    Robust against an absent table or empty DB — both yield an empty
    set so the fixture can call this *before* the very first
    invocation as a baseline reference.
    """
    if not db_path.exists():
        return set()
    conn = sqlite3.connect(str(db_path))
    try:
        try:
            rows = conn.execute("SELECT run_id FROM reuse_runs").fetchall()
        except sqlite3.OperationalError:
            return set()
    finally:
        conn.close()
    return {row[0] for row in rows}


def _select_one_row(
    db_path: Path,
    sql: str,
    params: tuple[object, ...],
) -> tuple[object, ...] | None:
    """Execute a single-row SELECT and return the row tuple (or ``None``)."""
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()
