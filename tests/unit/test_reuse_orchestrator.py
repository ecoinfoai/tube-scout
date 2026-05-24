"""Unit tests for :mod:`tube_scout.services.reuse_orchestrator` (spec 019 T043).

Covers the orchestrator-side behaviors documented in
``specs/019-reuse-rust-worker/contracts/worker-protocol.md`` §5/§8 and
``contracts/cli-commands.md`` §3:

  1. Happy-path: valid init/tier1/done JSON line stream + exit 0 →
     ``RunOutcome(status='success', exit_code=0)`` and one audit row.
  2. SIGTERM (worker exit 130) → ``status='partial'``,
     ``reason='worker_terminated'``, ``resumable=1``, ``exit_code=10``;
     orchestrator performs the recovery UPDATE itself.
  3. Concurrent lock contention raises
     :class:`tube_scout.services.reuse_lock.ConcurrentRunError`.
  4. Missing worker binary raises
     :class:`reuse_orchestrator.WorkerBinaryNotFoundError` with the
     documented install hint.
  5. Audit row carries every cli-commands.md §3 field.
  6. Non-TTY callers see each JSON progress line re-emitted to stdout
     verbatim.

Subprocess execution is fully mocked — the Rust worker is not invoked
in unit tests (the integration test at T034 covers that path).
"""

from __future__ import annotations

import io
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from tube_scout.models.reuse import AnalysisInput
from tube_scout.services import reuse_orchestrator
from tube_scout.services.reuse_lock import ConcurrentRunError
from tube_scout.services.reuse_orchestrator import (
    WorkerBinaryNotFoundError,
    run_analyze,
)

# ─── fixtures ─────────────────────────────────────────────────────────────────


_FIXED_RUN_ID = "9e3a0000-0000-0000-0000-aaaaaaaaaaaa"
_FIXED_NOW = datetime(2026, 5, 18, 10, 23, 45, 123456, tzinfo=UTC)


def _make_worker_binary(tmp_path: Path) -> Path:
    """Drop an executable placeholder at the standard worker path."""
    binary = tmp_path / "rust" / "target" / "release" / "tube-scout-worker"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    return binary


def _make_db(tmp_path: Path) -> Path:
    """Create a SQLite database carrying the v5 ``reuse_runs`` table.

    Returns:
        Path to the freshly initialised database file.
    """
    db_path = tmp_path / "reuse.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE reuse_runs (
                run_id                  TEXT PRIMARY KEY,
                department              TEXT NOT NULL,
                mode                    TEXT NOT NULL,
                since_ts                TEXT,
                cosine_threshold        REAL NOT NULL,
                fp_distance_threshold   INTEGER NOT NULL,
                started_at              TEXT NOT NULL,
                ended_at                TEXT,
                status                  TEXT NOT NULL,
                reason                  TEXT,
                resumable               INTEGER NOT NULL DEFAULT 0,
                total_pairs_planned     INTEGER NOT NULL DEFAULT 0,
                total_pairs_completed   INTEGER NOT NULL DEFAULT 0,
                excluded_videos_count   INTEGER NOT NULL DEFAULT 0,
                worker_exit_code        INTEGER
            );
            """
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _embeddings_stub(tmp_path: Path) -> Path:
    """Create an empty embeddings.parquet placeholder; argv only references the path."""
    path = tmp_path / "embeddings.parquet"
    path.write_bytes(b"")
    return path


def _analysis_input(department: str = "nursing") -> AnalysisInput:
    return AnalysisInput(
        department=department,
        mode="full",
        cosine_threshold=0.55,
        fp_distance_threshold=50,
    )


class _FakePopen:
    """In-memory stand-in for :class:`subprocess.Popen` (text mode)."""

    def __init__(
        self,
        stdout_lines: list[str],
        exit_code: int,
        stderr: str = "",
    ) -> None:
        self.stdout = io.StringIO("".join(line + "\n" for line in stdout_lines))
        self.stderr = io.StringIO(stderr)
        self._exit_code = exit_code
        self.wait_called = False
        self.returncode: int | None = None

    def wait(self) -> int:
        self.wait_called = True
        self.returncode = self._exit_code
        return self._exit_code


def _happy_lines(run_id: str = _FIXED_RUN_ID) -> list[str]:
    """Three valid worker stdout records — init -> tier1 -> done summary."""
    return [
        json.dumps(
            {
                "ts": "2026-05-18T10:23:45.000Z",
                "phase": "init",
                "done": 0,
                "total": 10,
                "eta_sec": 0.0,
                "run_id": run_id,
            }
        ),
        json.dumps(
            {
                "ts": "2026-05-18T10:23:46.000Z",
                "phase": "tier1",
                "done": 5,
                "total": 10,
                "eta_sec": 2.0,
                "run_id": run_id,
            }
        ),
        json.dumps(
            {
                "ts": "2026-05-18T10:23:47.000Z",
                "phase": "done",
                "done": 10,
                "total": 10,
                "eta_sec": 0.0,
                "run_id": run_id,
                "summary": {
                    "pairs_evaluated_tier1": 10,
                    "pairs_passed_tier1": 3,
                    "pairs_evaluated_tier2": 3,
                    "confidence_high": 1,
                    "confidence_medium": 1,
                    "confidence_low": 1,
                    "excluded_videos": [],
                },
            }
        ),
    ]


# ─── 1. Happy-path ────────────────────────────────────────────────────────────


def test_run_analyze_happy_path_returns_success_outcome(tmp_path: Path) -> None:
    """Valid worker run returns ``status='success'`` and one audit row."""
    binary = _make_worker_binary(tmp_path)
    db_path = _make_db(tmp_path)
    embeddings = _embeddings_stub(tmp_path)
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    fake_proc = _FakePopen(_happy_lines(), exit_code=0)
    audit_writer = MagicMock()

    with patch.object(
        reuse_orchestrator.subprocess,
        "Popen",
        return_value=fake_proc,
    ) as popen_mock:
        outcome = run_analyze(
            _analysis_input(),
            db_path=db_path,
            embeddings_path=embeddings,
            project_dir=project_dir,
            repo_root=tmp_path,
            audit_writer=audit_writer,
            worker_binary=binary,
            stdout_stream=io.StringIO(),
            isatty=False,
            now=_FIXED_NOW,
            run_id=_FIXED_RUN_ID,
        )

    assert popen_mock.called
    assert outcome.status == "success"
    assert outcome.exit_code == 0
    assert outcome.run_id == _FIXED_RUN_ID
    assert outcome.pairs_total == 10
    assert outcome.pairs_high == 1
    assert outcome.pairs_medium == 1
    assert outcome.pairs_low == 1
    assert outcome.reason is None
    assert outcome.worker_exit_code == 0
    assert outcome.resumable == 0
    assert audit_writer.append_reuse_analyze_row.call_count == 1


# ─── 2. SIGTERM → partial + recovery UPDATE ───────────────────────────────────


def test_run_analyze_maps_sigterm_to_partial_resumable(tmp_path: Path) -> None:
    """Worker exit 130 → partial(resumable=1), exit 10, recovery UPDATE applied."""
    binary = _make_worker_binary(tmp_path)
    db_path = _make_db(tmp_path)
    embeddings = _embeddings_stub(tmp_path)
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    # Worker emitted progress but was SIGTERM'd before the 'done' line.
    partial_lines = [
        json.dumps(
            {
                "ts": "2026-05-18T10:23:45.000Z",
                "phase": "tier1",
                "done": 3,
                "total": 10,
                "eta_sec": 4.0,
                "run_id": _FIXED_RUN_ID,
            }
        )
    ]
    fake_proc = _FakePopen(partial_lines, exit_code=130)
    audit_writer = MagicMock()

    with patch.object(
        reuse_orchestrator.subprocess,
        "Popen",
        return_value=fake_proc,
    ):
        outcome = run_analyze(
            _analysis_input(),
            db_path=db_path,
            embeddings_path=embeddings,
            project_dir=project_dir,
            repo_root=tmp_path,
            audit_writer=audit_writer,
            worker_binary=binary,
            stdout_stream=io.StringIO(),
            isatty=False,
            now=_FIXED_NOW,
            run_id=_FIXED_RUN_ID,
        )

    assert outcome.status == "partial"
    assert outcome.reason == "worker_terminated"
    assert outcome.resumable == 1
    assert outcome.exit_code == 10
    assert outcome.worker_exit_code == 130

    # Orchestrator must own the recovery UPDATE (worker-protocol.md §5).
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT status, reason, resumable, worker_exit_code, ended_at "
            "FROM reuse_runs WHERE run_id = ?",
            (_FIXED_RUN_ID,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None, "reuse_runs row must exist after orchestrator UPDATE"
    status, reason, resumable, worker_exit_code, ended_at = row
    assert status == "partial"
    assert reason == "worker_terminated"
    assert resumable == 1
    assert worker_exit_code == 130
    assert ended_at is not None


# ─── 3. Concurrent lock contention ────────────────────────────────────────────


def test_run_analyze_concurrent_lock_raises_concurrent_run_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second concurrent invocation surfaces ConcurrentRunError with the live run_id."""
    binary = _make_worker_binary(tmp_path)
    db_path = _make_db(tmp_path)
    embeddings = _embeddings_stub(tmp_path)
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    # Force XDG_CACHE_HOME into tmp_path so the test's lock file lives there.
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))

    fake_proc = _FakePopen(_happy_lines(), exit_code=0)
    audit_writer = MagicMock()
    other_run_id = "11111111-2222-3333-4444-555555555555"

    # Acquire the lock manually before invoking run_analyze.
    from tube_scout.services.reuse_lock import acquire_department_lock

    holder = acquire_department_lock("nursing", other_run_id)
    holder.__enter__()
    try:
        with patch.object(
            reuse_orchestrator.subprocess,
            "Popen",
            return_value=fake_proc,
        ):
            with pytest.raises(ConcurrentRunError) as exc_info:
                run_analyze(
                    _analysis_input(),
                    db_path=db_path,
                    embeddings_path=embeddings,
                    project_dir=project_dir,
                    repo_root=tmp_path,
                    audit_writer=audit_writer,
                    worker_binary=binary,
                    stdout_stream=io.StringIO(),
                    isatty=False,
                    now=_FIXED_NOW,
                    run_id=_FIXED_RUN_ID,
                )
    finally:
        holder.__exit__(None, None, None)

    assert exc_info.value.existing_run_id == other_run_id
    assert exc_info.value.alias == "nursing"


def test_run_analyze_db_status_running_raises_concurrent_run_error_with_alias(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stale ``status='running'`` row must surface ConcurrentRunError, not TypeError.

    Regression guard for orchestrator.py:254 where
    ``ConcurrentRunError(existing.run_id)`` omitted the required
    ``alias`` positional argument, crashing user-facing CLI invocations
    whenever a previous run was killed mid-flight and left
    ``reuse_runs.status='running'`` behind.
    """
    from types import SimpleNamespace

    binary = _make_worker_binary(tmp_path)
    db_path = _make_db(tmp_path)
    embeddings = _embeddings_stub(tmp_path)
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    stale_run_id = "deadbeef-0000-4000-8000-000000000001"
    monkeypatch.setattr(
        reuse_orchestrator,
        "_lookup_existing_run",
        lambda *, db_path, input: SimpleNamespace(
            run_id=stale_run_id, status="running"
        ),
    )

    with pytest.raises(ConcurrentRunError) as exc_info:
        run_analyze(
            _analysis_input(),
            db_path=db_path,
            embeddings_path=embeddings,
            project_dir=project_dir,
            repo_root=tmp_path,
            audit_writer=MagicMock(),
            worker_binary=binary,
            stdout_stream=io.StringIO(),
            isatty=False,
            now=_FIXED_NOW,
            run_id=_FIXED_RUN_ID,
        )

    assert exc_info.value.existing_run_id == stale_run_id
    assert exc_info.value.alias == "nursing"


# ─── 4. Missing worker binary ─────────────────────────────────────────────────


def test_run_analyze_missing_worker_binary_raises_file_not_found(
    tmp_path: Path,
) -> None:
    """No worker on disk → WorkerBinaryNotFoundError with install hint."""
    db_path = _make_db(tmp_path)
    embeddings = _embeddings_stub(tmp_path)
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    empty_repo = tmp_path / "empty_repo"
    empty_repo.mkdir()

    with pytest.raises(WorkerBinaryNotFoundError) as exc_info:
        run_analyze(
            _analysis_input(),
            db_path=db_path,
            embeddings_path=embeddings,
            project_dir=project_dir,
            repo_root=empty_repo,
            audit_writer=MagicMock(),
            worker_binary=None,
            stdout_stream=io.StringIO(),
            isatty=False,
            now=_FIXED_NOW,
            run_id=_FIXED_RUN_ID,
        )

    msg = str(exc_info.value)
    assert "tube-scout-worker binary not found" in msg
    assert "cargo build" in msg or "nix build" in msg
    # FileNotFoundError compatibility (callers may already except it).
    assert isinstance(exc_info.value, FileNotFoundError)


# ─── 5. Audit row carries every cli-commands.md §3 field ──────────────────────


def test_run_analyze_emits_audit_record_with_required_fields(
    tmp_path: Path,
) -> None:
    """All 15 cli-commands.md §3 fields appear on the audit row payload."""
    binary = _make_worker_binary(tmp_path)
    db_path = _make_db(tmp_path)
    embeddings = _embeddings_stub(tmp_path)
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    fake_proc = _FakePopen(_happy_lines(), exit_code=0)
    audit_writer = MagicMock()

    with patch.object(
        reuse_orchestrator.subprocess,
        "Popen",
        return_value=fake_proc,
    ):
        run_analyze(
            _analysis_input(),
            db_path=db_path,
            embeddings_path=embeddings,
            project_dir=project_dir,
            repo_root=tmp_path,
            audit_writer=audit_writer,
            worker_binary=binary,
            stdout_stream=io.StringIO(),
            isatty=False,
            now=_FIXED_NOW,
            run_id=_FIXED_RUN_ID,
        )

    assert audit_writer.append_reuse_analyze_row.called
    (row,), _ = audit_writer.append_reuse_analyze_row.call_args
    required_fields = (
        "ts",
        "stage",
        "run_id",
        "department",
        "mode",
        "since",
        "cosine_threshold",
        "fp_distance_threshold",
        "outcome",
        "reason",
        "exit_code",
        "duration_sec",
        "pairs_completed",
        "excluded_videos",
        "report_path",
    )
    for key in required_fields:
        assert key in row, f"audit row missing required field {key!r}: {row!r}"

    assert row["stage"] == "reuse_analyze"
    assert row["run_id"] == _FIXED_RUN_ID
    assert row["department"] == "nursing"
    assert row["mode"] == "full"
    assert row["outcome"] == "success"
    assert row["exit_code"] == 0
    assert row["pairs_completed"] == 10
    assert row["excluded_videos"] == []


# ─── 6. Non-TTY pass-through ──────────────────────────────────────────────────


def test_run_analyze_passes_through_json_progress_when_not_tty(
    tmp_path: Path,
) -> None:
    """Non-TTY callers see each parsed JSON progress line re-emitted verbatim."""
    binary = _make_worker_binary(tmp_path)
    db_path = _make_db(tmp_path)
    embeddings = _embeddings_stub(tmp_path)
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    lines = _happy_lines()
    fake_proc = _FakePopen(lines, exit_code=0)
    audit_writer = MagicMock()
    stdout_stream = io.StringIO()

    with patch.object(
        reuse_orchestrator.subprocess,
        "Popen",
        return_value=fake_proc,
    ):
        run_analyze(
            _analysis_input(),
            db_path=db_path,
            embeddings_path=embeddings,
            project_dir=project_dir,
            repo_root=tmp_path,
            audit_writer=audit_writer,
            worker_binary=binary,
            stdout_stream=stdout_stream,
            isatty=False,
            now=_FIXED_NOW,
            run_id=_FIXED_RUN_ID,
        )

    captured = stdout_stream.getvalue().splitlines()
    assert len(captured) == len(lines), (
        f"Expected {len(lines)} pass-through lines, got {len(captured)}: "
        f"{captured!r}"
    )
    # Each emitted line must round-trip as JSON with the worker's phase.
    decoded: list[dict[str, Any]] = [json.loads(ln) for ln in captured]
    phases = [rec["phase"] for rec in decoded]
    assert phases == ["init", "tier1", "done"]
