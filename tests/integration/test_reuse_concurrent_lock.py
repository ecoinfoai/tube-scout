"""T062 RED — integration test for concurrent-call lock rejection (FR-024).

Spec 019 User Story 3 / Q4 decision (spec.md line 16):

    Fail-Fast 거부. 두 번째 호출은 즉시 실패 + 진행 중 run_id 메시지로
    운영자에게 명확히 보고한다.

The user-facing contract is documented in
``specs/019-reuse-rust-worker/contracts/cli-commands.md`` §1.1 (exit code
3) and §2 (concurrent-call boundary). The Python-side gate lives in
:func:`tube_scout.services.reuse_lock.acquire_department_lock` (T019),
which uses a POSIX advisory file lock under
``$XDG_CACHE_HOME/tube-scout/reuse-locks/<alias>.lock``.

Test isolation strategy:

* Redirect ``XDG_CACHE_HOME`` to a per-test ``tmp_path`` via
  ``monkeypatch.setenv`` so we never touch the operator's real
  ``~/.cache``. The lock implementation honors that env var (research.md
  §9, ``reuse_lock._lock_dir``).
* Hold the lock directly from the test process by calling
  ``acquire_department_lock`` as a context manager, then invoke
  ``tube-scout reuse analyze`` via :class:`typer.testing.CliRunner`
  inside the ``with`` block. ``fcntl.flock`` is per-open-file-
  description on Linux, so two separate ``os.open`` calls in the same
  process contend correctly — no subprocess timing windows, no flakes.
* Use the existing ``dept_mini`` synthetic fixture so the CLI path
  resolves all required artefacts (``content_reuse.db``,
  ``embeddings.parquet``) without depending on a real Takeout archive.

Assertions (one per test function so failures pinpoint the broken
sub-invariant):

1. ``test_second_invocation_exits_3_when_lock_held`` — exit code is
   exactly ``3`` per cli-commands.md §1.1 exit-code table.
2. ``test_second_invocation_stderr_mentions_in_progress_run_id`` —
   stderr contains the in-progress run_id AND the English operator
   message ``"Another analysis is in progress"`` per FR-024 wording.
3. ``test_second_invocation_does_not_leave_running_orphan`` — no
   ``reuse_runs`` row remains in ``status='running'`` after the
   rejected call (the lock-holder is the test process, which never
   wrote a running row; any row left running would be a bug in the
   orchestrator's ``_mark_run_failed_concurrent`` cleanup, FR-024).
4. ``test_lock_released_after_first_holder_completes`` — once the lock
   holder exits the ``with`` block, a fresh analyze invocation
   succeeds (exit 0) on the same fixture, confirming the lock is
   actually released and reusable (no permanent lockout).

RED expectation: the orchestrator + CLI already wire
:class:`ConcurrentRunError` to exit code 3 (cli/reuse.py lines 312-318),
so most assertions may pass GREEN immediately — this test serves as a
regression guard for FR-024. If the CLI message wording drifts, or the
orchestrator forgets to clean up its own pre-insert row, those specific
assertions will RED.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.fixtures.dept_mini import DEPT_ALIAS, build_dept_mini
from tube_scout.cli.main import app
from tube_scout.services.reuse_lock import acquire_department_lock

# ─── Constants ─────────────────────────────────────────────────────────────

_HOLDER_RUN_ID = "11111111-2222-3333-4444-555555555555"
_IN_PROGRESS_MESSAGE = "Another analysis is in progress"


# ─── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture
def isolated_lock_cache(
    tmp_path: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Redirect ``XDG_CACHE_HOME`` to a tmp dir for the duration of the test.

    The reuse lock file lives under ``$XDG_CACHE_HOME/tube-scout/reuse-
    locks/`` (reuse_lock._lock_dir). Without this redirection the test
    would create / hold a lock on the operator's real ``~/.cache``
    directory, which is both impolite and a flake source on CI.
    """
    cache_root = tmp_path / "xdg-cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_root))
    return cache_root


@pytest.fixture
def dept_mini_cwd(tmp_path: Path) -> Path:
    """Materialise the dept_mini fixture under a per-test cwd.

    Module-scoped reuse is intentionally avoided here: each concurrent-
    lock case mutates ``reuse_runs`` (the rejected call still emits an
    INSERT then UPDATE), so cross-test SQLite state would muddy the
    "no orphan running row" assertion in test 3.
    """
    base = tmp_path / "fixture_root"
    base.mkdir(parents=True, exist_ok=True)
    build_dept_mini(base)
    return base


@pytest.fixture
def reuse_db_path(dept_mini_cwd: Path) -> Path:
    """Convenience handle to the v5 SQLite under the fixture."""
    return (
        dept_mini_cwd
        / "data"
        / DEPT_ALIAS
        / "02_analyze"
        / "content"
        / "content_reuse.db"
    )


def _invoke_analyze(
    cwd: Path,
    output_dir: Path,
) -> tuple[int, str, str]:
    """Invoke ``tube-scout reuse analyze`` against the fixture cwd.

    Returns:
        Tuple of ``(exit_code, stdout, stderr)``. Streams are captured
        defensively because newer typer/click merge stderr into stdout
        when ``mix_stderr`` is the default.
    """
    runner = CliRunner()
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(cwd)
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
    stdout = result.stdout
    try:
        stderr = result.stderr
    except ValueError:
        stderr = ""
    return result.exit_code, stdout, stderr


# ─── 1. Exit code 3 on contention ─────────────────────────────────────────


def test_second_invocation_exits_3_when_lock_held(
    isolated_lock_cache: Path,
    dept_mini_cwd: Path,
    tmp_path: Path,
) -> None:
    """A second analyze call must exit 3 while the per-department lock is held.

    cli-commands.md §1.1 maps :class:`ConcurrentRunError` to exit code
    ``3``. The CLI catches it in ``cli/reuse.py`` and re-raises a
    ``typer.Exit(code=3)``.
    """
    output_dir = tmp_path / "report-out"
    with acquire_department_lock(DEPT_ALIAS, _HOLDER_RUN_ID):
        exit_code, stdout, stderr = _invoke_analyze(dept_mini_cwd, output_dir)

    assert exit_code == 3, (
        "Second analyze invocation must exit 3 when the department lock is "
        f"held (cli-commands.md §1.1); got exit={exit_code}.\n"
        f"stdout={stdout!r}\nstderr={stderr!r}"
    )


# ─── 2. Stderr mentions in-progress run_id + English wording ──────────────


def test_second_invocation_stderr_mentions_in_progress_run_id(
    isolated_lock_cache: Path,
    dept_mini_cwd: Path,
    tmp_path: Path,
) -> None:
    """Operator message must carry the in-progress run_id AND the FR-024 phrase.

    FR-024 (spec.md line 136-140) requires the rejection message to
    include the in-progress ``run_id`` so the operator can identify or
    kill the existing run. cli-commands.md §4 mandates English wording
    on operator-facing CLI messages.
    """
    output_dir = tmp_path / "report-out"
    with acquire_department_lock(DEPT_ALIAS, _HOLDER_RUN_ID):
        exit_code, stdout, stderr = _invoke_analyze(dept_mini_cwd, output_dir)

    # CliRunner may merge streams; check both for resilience.
    combined = f"{stdout}\n{stderr}"
    assert _HOLDER_RUN_ID in combined, (
        f"Concurrent-rejection message must include the in-progress run_id "
        f"({_HOLDER_RUN_ID!r}) so the operator can identify the running "
        f"analysis (FR-024).\nexit={exit_code}\n"
        f"stdout={stdout!r}\nstderr={stderr!r}"
    )
    assert _IN_PROGRESS_MESSAGE in combined, (
        "Concurrent-rejection message must contain the English operator "
        f"phrase {_IN_PROGRESS_MESSAGE!r} per cli-commands.md §4 / FR-024.\n"
        f"exit={exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )


# ─── 3. No stray 'running' row left behind ────────────────────────────────


def test_second_invocation_does_not_leave_running_orphan(
    isolated_lock_cache: Path,
    dept_mini_cwd: Path,
    reuse_db_path: Path,
    tmp_path: Path,
) -> None:
    """Rejected call must not leave ``status='running'`` rows in ``reuse_runs``.

    The orchestrator pre-INSERTs a ``status='running'`` row before
    attempting to acquire the lock (worker-protocol.md §2). When
    contention raises :class:`ConcurrentRunError` the orchestrator's
    ``_mark_run_failed_concurrent`` UPDATE must downgrade that row to
    ``status='failed'`` / ``reason='concurrent_run'`` so no orphan
    ``running`` row poisons subsequent idempotent fast-exit checks.

    The test holds the lock directly (no first-invocation row), so any
    ``running`` row after the rejected call must come from the
    rejected call itself — and that is exactly the orphan FR-024
    cleanup is supposed to prevent.
    """
    output_dir = tmp_path / "report-out"
    with acquire_department_lock(DEPT_ALIAS, _HOLDER_RUN_ID):
        exit_code, stdout, stderr = _invoke_analyze(dept_mini_cwd, output_dir)

    assert exit_code == 3, (
        f"this test depends on the second call being rejected (exit 3); "
        f"got exit={exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    conn = sqlite3.connect(str(reuse_db_path))
    try:
        running_rows = conn.execute(
            "SELECT run_id, status, reason FROM reuse_runs "
            "WHERE status = 'running'"
        ).fetchall()
    finally:
        conn.close()

    assert running_rows == [], (
        "No ``reuse_runs`` row may remain in status='running' after a "
        "concurrent-rejection cleanup (FR-024). Found orphan rows: "
        f"{running_rows!r}.\nstdout={stdout!r}\nstderr={stderr!r}"
    )


# ─── 4. Lock released after holder exits the context ──────────────────────


def test_lock_released_after_first_holder_completes(
    isolated_lock_cache: Path,
    dept_mini_cwd: Path,
    tmp_path: Path,
) -> None:
    """Once the lock holder exits, a fresh analyze must succeed (no permanent lockout).

    Guards against a regression where the lock file is unlinked,
    permission-bumped, or otherwise rendered un-acquirable on release.
    The fixture's small 5-video pool makes the post-release analyze
    complete in well under the default pytest timeout.
    """
    output_dir = tmp_path / "report-out"
    with acquire_department_lock(DEPT_ALIAS, _HOLDER_RUN_ID):
        # Inside the with-block: lock is held, second call is rejected.
        held_exit, _, _ = _invoke_analyze(dept_mini_cwd, output_dir)
        assert held_exit == 3, (
            "sanity: while the lock is held the analyze call must exit 3; "
            f"got {held_exit}"
        )

    # After the with-block exits, the kernel-level fcntl lock is released
    # (reuse_lock.acquire_department_lock cleans up via fcntl.LOCK_UN in
    # its ``finally`` block). A fresh invocation must now succeed.
    post_exit, post_stdout, post_stderr = _invoke_analyze(
        dept_mini_cwd, tmp_path / "report-out-2"
    )

    assert post_exit == 0, (
        "After the first holder releases the lock, a fresh analyze must "
        f"succeed (exit 0); got exit={post_exit}.\n"
        f"stdout={post_stdout!r}\nstderr={post_stderr!r}"
    )
