"""T051 RED — integration test for incremental ``input_incomplete`` (FR-008).

Spec 019 User Story 2 acceptance scenario 2 (spec.md lines 77-80) +
FR-008 (spec.md lines 177-180): when an incremental ``reuse analyze``
call discovers new videos whose embedding / fingerprint / caption is
missing, the worker must:

* exit with code ``4`` (cli-commands.md §1.1),
* write ``reuse_runs.status = 'partial'``, ``reason =
  'input_incomplete'``, ``resumable = 0`` (worker-protocol.md §5,
  data-model.md §"reason 코드"),
* surface the missing video IDs to the audit log under
  ``excluded_videos`` (cli-commands.md §3),

and the operator must be instructed to re-ingest the missing inputs
before re-running.

The fixture (``tests/fixtures/dept_mini_incomplete``) seeds five
existing videos with full evidence, one complete new video
(``vid_6``), and one *incomplete* new video (``vid_7``) whose
embedding is intentionally absent from the Parquet.

RED expectation: every test case below fails today because

* the Rust worker does not yet detect missing embeddings / fingerprints
  in incremental mode (T054 wires this),
* the orchestrator's exit-code surface 4 path is wired but untested
  against a real worker that *can* trigger it (T056),
* the audit log's ``excluded_videos`` JSON cell is populated only when
  the worker's ``done`` summary includes the list (T054 again).

Any of the above failures (ImportError, non-zero ≠ 4 exit, missing
audit row, etc.) counts as a clean RED for the T051 contract.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import time
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner

from tests.fixtures.dept_mini_incomplete import (
    CUTOFF_DATE,
    DEPT_ALIAS,
    INCOMPLETE_VIDEO_ID,
    build_dept_mini_incomplete,
)
from tube_scout.cli.main import app

# ─── Constants ─────────────────────────────────────────────────────────────

_EXPECTED_EXIT_CODE: Final[int] = 4  # cli-commands.md §1.1 input_incomplete.
_EXPECTED_STATUS: Final[str] = "partial"  # data-model.md §"reason 코드".
_EXPECTED_REASON: Final[str] = "input_incomplete"
_EXPECTED_RESUMABLE: Final[int] = 0
_SANITY_TIMEOUT_SEC: Final[float] = 30.0


# ─── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def dept_incomplete_cwd(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Materialise ``dept_mini_incomplete`` once per module.

    Returns the parent of the ``data/`` directory (the CLI resolves
    ``data/<alias>/`` relative to cwd per cli-commands.md §2).
    """
    base = tmp_path_factory.mktemp("dept_mini_incomplete_root")
    build_dept_mini_incomplete(base)
    return base


@pytest.fixture(scope="module")
def reuse_db_path(dept_incomplete_cwd: Path) -> Path:
    """Convenience handle to the v5 SQLite under the fixture."""
    return (
        dept_incomplete_cwd
        / "data"
        / DEPT_ALIAS
        / "02_analyze"
        / "content"
        / "content_reuse.db"
    )


@pytest.fixture(scope="module")
def audit_csv_path(dept_incomplete_cwd: Path) -> Path:
    """Path to the ``reuse_analyze_audit.csv`` written by ``AuditWriter``.

    The orchestrator passes the department directory (``data/<alias>/``)
    to :class:`AuditWriter` as ``project_dir``, and the writer creates
    ``<project_dir>/01_collect/reuse_analyze_audit.csv``
    (audit_writer.py ``append_reuse_analyze_row``).
    """
    return (
        dept_incomplete_cwd
        / "data"
        / DEPT_ALIAS
        / "01_collect"
        / "reuse_analyze_audit.csv"
    )


@pytest.fixture(scope="module")
def cli_result(
    dept_incomplete_cwd: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[int, str, str, Path, float]:
    """Run ``tube-scout reuse analyze --since`` against the fixture once.

    Returns:
        Tuple of ``(exit_code, stdout, stderr, output_dir, elapsed_sec)``
        so every downstream assertion can inspect the same run without
        re-invoking the orchestrator and re-spawning the Rust worker.
    """
    output_dir = tmp_path_factory.mktemp("dept_mini_incomplete_report")
    runner = CliRunner()
    wall_start = time.monotonic()
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(dept_incomplete_cwd)
        result = runner.invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                DEPT_ALIAS,
                "--since",
                CUTOFF_DATE,
                "--output-dir",
                str(output_dir),
            ],
        )
    elapsed = time.monotonic() - wall_start
    stdout = result.stdout
    try:
        stderr = result.stderr
    except ValueError:
        stderr = ""
    return result.exit_code, stdout, stderr, output_dir, elapsed


# ─── 1. CLI exit code ──────────────────────────────────────────────────────


def test_input_incomplete_run_exit_code_is_4(
    cli_result: tuple[int, str, str, Path, float],
) -> None:
    """The CLI must exit ``4`` when incremental inputs are incomplete (FR-008).

    cli-commands.md §1.1 defines exit 4 as the *input_incomplete*
    surface: partial run, ``resumable=0``, operator action required to
    re-ingest the missing videos.
    """
    exit_code, stdout, stderr, _output_dir, _ = cli_result
    assert exit_code == _EXPECTED_EXIT_CODE, (
        f"`tube-scout reuse analyze --since {CUTOFF_DATE}` must exit "
        f"{_EXPECTED_EXIT_CODE} when a new video is missing its embedding "
        f"(FR-008 / cli-commands.md §1.1); got {exit_code}\n"
        f"stdout={stdout!r}\nstderr={stderr!r}"
    )


# ─── 2. reuse_runs.status ──────────────────────────────────────────────────


def test_input_incomplete_run_status_is_partial(
    cli_result: tuple[int, str, str, Path, float],
    reuse_db_path: Path,
) -> None:
    """``reuse_runs.status`` must be ``'partial'`` (data-model.md §reason 코드)."""
    _exit_code, stdout, stderr, _output_dir, _ = cli_result
    run_id = _latest_run_id(reuse_db_path)
    status = _select_one(
        reuse_db_path,
        "SELECT status FROM reuse_runs WHERE run_id = ?",
        (run_id,),
    )
    assert status == _EXPECTED_STATUS, (
        f"reuse_runs.status must be {_EXPECTED_STATUS!r} for FR-008 "
        f"input_incomplete runs; got {status!r}\n"
        f"stdout={stdout!r}\nstderr={stderr!r}"
    )


# ─── 3. reuse_runs.reason ──────────────────────────────────────────────────


def test_input_incomplete_run_reason_is_input_incomplete(
    cli_result: tuple[int, str, str, Path, float],
    reuse_db_path: Path,
) -> None:
    """``reuse_runs.reason`` must be ``'input_incomplete'`` (FR-008).

    data-model.md §"reason 코드" lines 137-142 enumerates the closed
    vocabulary and binds this reason to ``resumable=0``.
    """
    _exit_code, stdout, stderr, _output_dir, _ = cli_result
    run_id = _latest_run_id(reuse_db_path)
    reason = _select_one(
        reuse_db_path,
        "SELECT reason FROM reuse_runs WHERE run_id = ?",
        (run_id,),
    )
    assert reason == _EXPECTED_REASON, (
        f"reuse_runs.reason must be {_EXPECTED_REASON!r} when new videos "
        f"lack embeddings (FR-008); got {reason!r}\n"
        f"stdout={stdout!r}\nstderr={stderr!r}"
    )


# ─── 4. reuse_runs.resumable ───────────────────────────────────────────────


def test_input_incomplete_run_resumable_is_zero(
    cli_result: tuple[int, str, str, Path, float],
    reuse_db_path: Path,
) -> None:
    """``reuse_runs.resumable`` must be ``0`` *on a finalized partial run*.

    FR-008 mandates ``resumable=0`` so the idempotency guard (T070)
    forces the operator down the *re-ingest then re-run* path rather
    than auto-resuming. The ``ended_at IS NOT NULL`` co-assertion
    distinguishes the contract-correct terminal state from the
    incidental ``resumable=0`` value sitting on a still-``running`` row
    that the orchestrator inserted at start (worker-protocol.md §5).
    """
    _exit_code, stdout, stderr, _output_dir, _ = cli_result
    run_id = _latest_run_id(reuse_db_path)
    conn = sqlite3.connect(str(reuse_db_path))
    try:
        row = conn.execute(
            "SELECT resumable, reason, status FROM reuse_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None, (
        f"reuse_runs missing row for run_id={run_id!r}; orchestrator "
        "must register the run before the worker starts."
    )
    resumable, reason, status = row
    # Co-assert (reason, status) so the resumable=0 check fails RED for
    # the *right* contract (FR-008 partial + input_incomplete) rather
    # than passing incidentally on the orchestrator's INSERT default.
    assert (
        resumable == _EXPECTED_RESUMABLE
        and reason == _EXPECTED_REASON
        and status == _EXPECTED_STATUS
    ), (
        f"reuse_runs must terminate with (status={_EXPECTED_STATUS!r}, "
        f"reason={_EXPECTED_REASON!r}, resumable={_EXPECTED_RESUMABLE}) "
        "per FR-008 + worker-protocol.md §5; got "
        f"(status={status!r}, reason={reason!r}, resumable={resumable!r})\n"
        f"stdout={stdout!r}\nstderr={stderr!r}"
    )


# ─── 5. Audit log records the excluded video IDs ──────────────────────────


def test_input_incomplete_excluded_video_ids_in_audit_log(
    cli_result: tuple[int, str, str, Path, float],
    audit_csv_path: Path,
) -> None:
    """The ``excluded_videos`` audit cell must list the missing video IDs.

    cli-commands.md §3 documents ``excluded_videos`` as a list of
    ``video_id`` strings. ``audit_writer.append_reuse_analyze_row``
    JSON-serializes the list into the CSV cell so the audit log is the
    canonical post-hoc record of which videos blocked the run.
    """
    _exit_code, stdout, stderr, _output_dir, _ = cli_result
    assert audit_csv_path.exists(), (
        f"audit CSV {audit_csv_path} must be created for every reuse "
        "analyze invocation (cli-commands.md §3).\n"
        f"stdout={stdout!r}\nstderr={stderr!r}"
    )

    rows = _read_audit_rows(audit_csv_path)
    assert rows, (
        f"audit CSV {audit_csv_path} must contain at least one row for "
        "the FR-008 invocation (cli-commands.md §3)."
    )
    last_row = rows[-1]
    raw_excluded = last_row.get("excluded_videos", "")
    try:
        excluded = json.loads(raw_excluded) if raw_excluded else []
    except json.JSONDecodeError as exc:
        pytest.fail(
            "excluded_videos cell must be JSON-serialized per "
            f"audit_writer.append_reuse_analyze_row; got {raw_excluded!r} "
            f"({exc})"
        )

    assert INCOMPLETE_VIDEO_ID in excluded, (
        f"audit excluded_videos must list {INCOMPLETE_VIDEO_ID!r} (the "
        "new video missing its embedding) per FR-008 + cli-commands.md "
        f"§3; got {excluded!r}.\nstdout={stdout!r}\nstderr={stderr!r}"
    )


# ─── 6. Sanity timeout — no hangs ─────────────────────────────────────────


def test_input_incomplete_run_terminates_in_reasonable_time(
    cli_result: tuple[int, str, str, Path, float],
) -> None:
    """The run must terminate well within the sanity timeout.

    This is *not* a performance test — it guards against silent hangs
    where exit 4 was never returned (e.g. the worker stalls waiting on
    embeddings instead of failing fast under FR-008).
    """
    _exit_code, _stdout, _stderr, _output_dir, elapsed = cli_result
    assert elapsed < _SANITY_TIMEOUT_SEC, (
        f"reuse analyze hung for {elapsed:.1f}s (> {_SANITY_TIMEOUT_SEC}s "
        "sanity window); FR-008 demands fail-fast input validation."
    )


# ─── Helpers ──────────────────────────────────────────────────────────────


def _latest_run_id(db_path: Path) -> str:
    """Return the most-recently-started ``run_id`` in ``reuse_runs``.

    The fixture starts with an empty ``reuse_runs`` table, so the only
    row after a single analyze invocation is the run under test.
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


def _select_one(
    db_path: Path,
    sql: str,
    params: tuple[object, ...],
) -> object:
    """Return the first column of the first row, or ``None`` if absent."""
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(sql, params).fetchone()
    finally:
        conn.close()
    assert row is not None, (
        f"query {sql!r} with params {params!r} returned no row; the "
        "orchestrator did not finalize the run row."
    )
    return row[0]


def _read_audit_rows(csv_path: Path) -> list[dict[str, str]]:
    """Read the audit CSV into a list of dicts (header-aware)."""
    with csv_path.open("r", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))
