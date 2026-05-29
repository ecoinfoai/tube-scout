"""Python orchestrator for the Rust ``tube-scout-worker`` subprocess (spec 019).

The orchestrator is the only Python <-> Rust boundary in the reuse pipeline.
It owns the operations the Rust side must NOT own:

* Department-scoped file lock (concurrency gate, FR-021).
* INSERTing the ``reuse_runs`` row in ``status='running'`` BEFORE spawning
  the worker, so the worker can reference the run_id on entry without a
  race (worker-protocol.md §2).
* Spawning ``tube-scout-worker`` via :func:`subprocess.Popen` with a
  line-buffered stdout pipe and forwarding the JSON progress stream to
  either a Rich progress bar (TTY) or untouched JSON lines (non-TTY,
  cli-commands.md §5).
* Mapping the worker's POSIX exit code to the Python-side exit code and
  ``reuse_runs.status`` per worker-protocol.md §5 and §8 — including the
  SIGKILL / SIGSEGV recovery UPDATE the worker cannot perform itself.
* Emitting the ``reuse_analyze`` audit row (cli-commands.md §3).

The orchestrator does NOT:

* Compute pairs, evaluate Tier 1 / Tier 2, or write
  ``comparison_results`` — those are the Rust worker's job.
* Render the HTML report — that lives in
  :mod:`tube_scout.services.reuse_report` (T044).
* Validate CLI input — the Typer subcommand (T046) is the boundary for
  user-facing argument parsing.

References:
    specs/019-reuse-rust-worker/contracts/worker-protocol.md §2, §3, §5, §8.
    specs/019-reuse-rust-worker/contracts/cli-commands.md §1.1, §3, §5.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from tube_scout.models.reuse import AnalysisInput

if TYPE_CHECKING:
    from tube_scout.models.reuse_v2 import MatchSpan
from tube_scout.services.audit_writer import AuditWriter
from tube_scout.services.reuse_lock import ConcurrentRunError, acquire_department_lock
from tube_scout.storage import reuse_db
from tube_scout.storage.migrate import migrate_to_v5

__all__ = [
    "RunOutcome",
    "WorkerBinaryNotFoundError",
    "_apply_enrichment_layer",
    "get_pair_enrichment",
    "run_analyze",
]

_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Return type
# ---------------------------------------------------------------------------


@dataclass
class RunOutcome:
    """Result of one :func:`run_analyze` invocation.

    The CLI surface (T046) consumes these fields to render the
    documented summary line (cli-commands.md §1.1) and to compute the
    process exit code.

    Attributes:
        run_id: UUID of the ``reuse_runs`` row written at start.
        status: Final ``reuse_runs.status`` for the run — one of
            ``"success"``, ``"partial"``, ``"failed"``.
        exit_code: Python-side exit code to bubble up to the shell
            (worker-protocol.md §5 mapping).
        pairs_total: ``WorkerSummary.pairs_evaluated_tier1`` if the
            worker emitted a final summary; ``0`` otherwise.
        pairs_high: High-confidence pair count from the summary.
        pairs_medium: Medium-confidence pair count from the summary.
        pairs_low: Low-confidence pair count from the summary.
        report_path: Path to the materialized HTML report; ``""`` until
            :mod:`reuse_report` writes one (T044 wires this in).
        reason: ``reuse_runs.reason`` value (``None`` on success).
        duration_sec: Wall-clock duration of the worker subprocess.
        excluded_videos: Video IDs the worker skipped entirely.
        worker_exit_code: Raw POSIX exit code returned by the worker.
        resumable: ``1`` if the run can be resumed, ``0`` otherwise.
    """

    run_id: str
    status: str
    exit_code: int
    pairs_total: int = 0
    pairs_high: int = 0
    pairs_medium: int = 0
    pairs_low: int = 0
    report_path: str = ""
    reason: str | None = None
    duration_sec: float = 0.0
    excluded_videos: list[str] = field(default_factory=list)
    worker_exit_code: int | None = None
    resumable: int = 0


class WorkerBinaryNotFoundError(FileNotFoundError):
    """Raised when ``tube-scout-worker`` is not found on disk.

    The build/install hint lives in the message body so the operator
    can resolve it without trawling the docs.
    """


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def run_analyze(
    input: AnalysisInput,
    *,
    db_path: Path,
    embeddings_path: Path,
    project_dir: Path,
    repo_root: Path | None = None,
    audit_writer: AuditWriter | None = None,
    worker_binary: Path | None = None,
    stdout_stream: IO[str] | None = None,
    isatty: bool | None = None,
    now: datetime | None = None,
    run_id: str | None = None,
    threads: int | None = None,
) -> RunOutcome:
    """Spawn the Rust worker, stream progress, finalize, return the outcome.

    The function is the single Python entry point referenced by the
    Typer CLI (T046) and the integration tests (T034). It is
    deliberately keyword-heavy on the side parameters so callers in the
    CLI layer can inject paths derived from ``--data-dir`` without this
    function reaching back into the filesystem for resolution.

    Args:
        input: Validated :class:`AnalysisInput` carrying department,
            thresholds, mode, and ``since_ts``.
        db_path: Filesystem path to the SQLite v5 database the worker
            will read and write.
        embeddings_path: Path to the spec 011 embedding Parquet file.
        project_dir: Project root used by :class:`AuditWriter` to place
            ``01_collect/reuse_analyze_audit.csv``.
        repo_root: Repository root used to discover the worker binary
            when ``worker_binary`` is not supplied. Defaults to the
            current working directory.
        audit_writer: Pre-built audit writer (tests inject mocks). When
            ``None``, a fresh :class:`AuditWriter` is constructed from
            ``project_dir``.
        worker_binary: Explicit worker binary path. When ``None``, the
            function searches the standard candidate locations under
            ``repo_root``.
        stdout_stream: Stream to which non-TTY JSON lines and the TTY
            progress bar render. Defaults to :data:`sys.stdout`.
        isatty: TTY override for testing. ``None`` means consult
            ``stdout_stream.isatty()``.
        now: Injectable clock for deterministic ``ts`` values in tests.
        run_id: Optional pre-generated run UUID — tests inject this so
            audit assertions are stable.

    Returns:
        A :class:`RunOutcome` populated from the worker's final summary
        line (when available) and the orchestrator's exit-code mapping.

    Raises:
        ConcurrentRunError: Another reuse analyze is already running
            for the same department; the caller (T046) maps this to
            process exit code 3.
        WorkerBinaryNotFoundError: The ``tube-scout-worker`` binary was
            not located under ``repo_root``. Carries an English install
            hint in the message body.
    """
    if stdout_stream is None:
        stdout_stream = sys.stdout
    if repo_root is None:
        repo_root = Path.cwd()
    if audit_writer is None:
        audit_writer = AuditWriter(project_dir)
    if worker_binary is None:
        worker_binary = _find_worker_binary(repo_root)

    effective_isatty = (
        isatty if isatty is not None else _stream_is_tty(stdout_stream)
    )
    resolved_run_id = run_id or str(uuid.uuid4())
    started_at = (now or datetime.now(UTC)).isoformat()

    # T056 — eager ISO-8601 validation at the Python/Rust boundary
    # (Constitution §3.2.1). The Typer CLI already gates `--since` but a
    # non-CLI caller (e.g. future web admin surface) would otherwise hand
    # a malformed string straight to `tube-scout-worker --since`, which
    # clap accepts as-is. Failing here returns the documented exit-code-2
    # surface (`reason='input_validation'`) without spawning the worker.
    if input.since_ts is not None:
        try:
            datetime.fromisoformat(input.since_ts)
        except (TypeError, ValueError) as exc:
            _logger.error(
                "reuse_orchestrator: invalid since_ts %r (ISO-8601 required): %s",
                input.since_ts,
                exc,
            )
            return RunOutcome(
                run_id=resolved_run_id,
                status="failed",
                exit_code=2,
                reason="input_validation",
            )

    # T048 — auto-migrate to schema v5 if the database is still at v4
    # (quickstart.md §0 step 5). The migration is idempotent, but we
    # gate on the version probe so the operator log line is suppressed
    # when no work is actually performed.
    try:
        _ensure_schema_v5(db_path)
    except Exception as exc:  # noqa: BLE001 — translate to RunOutcome
        _logger.error("reuse_orchestrator: v5 auto-migration failed: %s", exc)
        return RunOutcome(
            run_id=resolved_run_id,
            status="failed",
            exit_code=1,
            reason="migration_error",
        )

    # T070 — idempotent guard (cli-commands.md §1.1, FR-011).
    # ``--force`` (FR-012) routes past every short-circuit branch and
    # forces a fresh ``run_id``. Otherwise we consult the
    # ``(department, mode, since, thresholds)`` partition key on
    # ``reuse_runs`` and pick the appropriate branch.
    resume_from: int | None = None
    is_resume = False
    if not input.force:
        existing = _lookup_existing_run(db_path=db_path, input=input)
        if existing is not None:
            if existing.status == "running":
                _logger.info(
                    "reuse_orchestrator: concurrent run detected for "
                    "department=%s run_id=%s",
                    input.department,
                    existing.run_id,
                )
                raise ConcurrentRunError(existing.run_id, input.department)
            if existing.status == "success":
                outcome = RunOutcome(
                    run_id=existing.run_id,
                    status="success",
                    exit_code=0,
                    pairs_total=existing.total_pairs_completed,
                    pairs_high=0,
                    pairs_medium=0,
                    pairs_low=0,
                    report_path="",
                    reason="already_analyzed",
                    duration_sec=0.0,
                    excluded_videos=[],
                    worker_exit_code=existing.worker_exit_code,
                    resumable=existing.resumable,
                )
                _emit_audit_row(
                    audit_writer=audit_writer,
                    outcome=outcome,
                    input=input,
                    ts=(now or datetime.now(UTC)).isoformat(),
                )
                return outcome
            if existing.status == "partial" and existing.resumable == 1:
                # Resume path: reuse the SAME run_id, look up the
                # checkpoint, and pass ``--resume-from`` to the worker.
                resolved_run_id = existing.run_id
                resume_from = _lookup_resume_idx(
                    db_path=db_path, run_id=existing.run_id
                )
                is_resume = True
                _logger.info(
                    "reuse_orchestrator: resuming partial run %s from "
                    "pair_idx=%s",
                    existing.run_id,
                    resume_from,
                )
            elif existing.status == "partial" and existing.resumable == 0:
                outcome = RunOutcome(
                    run_id=existing.run_id,
                    status="partial",
                    exit_code=4,
                    pairs_total=existing.total_pairs_completed,
                    pairs_high=0,
                    pairs_medium=0,
                    pairs_low=0,
                    report_path="",
                    reason="input_incomplete",
                    duration_sec=0.0,
                    excluded_videos=[],
                    worker_exit_code=existing.worker_exit_code,
                    resumable=0,
                )
                _emit_audit_row(
                    audit_writer=audit_writer,
                    outcome=outcome,
                    input=input,
                    ts=(now or datetime.now(UTC)).isoformat(),
                )
                return outcome

    if is_resume:
        # Resume flow: flip the existing partial row back to running so
        # the lock + finalize path treats it like a fresh attempt. The
        # worker's terminal UPDATE will then move it to ``success`` /
        # ``partial`` per the post-resume outcome.
        _reset_partial_to_running(
            db_path=db_path,
            run_id=resolved_run_id,
            started_at=started_at,
        )
    else:
        _insert_running_row(
            db_path=db_path,
            run_id=resolved_run_id,
            input=input,
            started_at=started_at,
        )

    argv = _build_worker_argv(
        worker_binary=worker_binary,
        db_path=db_path,
        embeddings_path=embeddings_path,
        run_id=resolved_run_id,
        input=input,
        resume_from=resume_from,
        threads=threads,
    )
    _logger.info(
        "reuse_orchestrator: spawning worker run_id=%s department=%s mode=%s",
        resolved_run_id,
        input.department,
        input.mode,
    )

    summary: dict[str, Any] | None
    worker_exit: int
    wall_start = time.monotonic()
    try:
        with acquire_department_lock(input.department, resolved_run_id):
            proc = subprocess.Popen(  # noqa: S603 — argv is built internally
                [str(a) for a in argv],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=1,
                text=True,
                encoding="utf-8",
            )
            summary, worker_exit = _consume_worker(
                proc=proc,
                stdout_stream=stdout_stream,
                isatty=effective_isatty,
            )
    except ConcurrentRunError:
        _mark_run_failed_concurrent(db_path=db_path, run_id=resolved_run_id)
        raise

    duration_sec = round(time.monotonic() - wall_start, 3)
    exit_code, status, reason, resumable = _map_worker_exit(worker_exit)

    if status == "partial" and reason == "worker_terminated":
        _recover_terminated_run(
            db_path=db_path,
            run_id=resolved_run_id,
            worker_exit=worker_exit,
            ended_at=(now or datetime.now(UTC)).isoformat(),
        )

    summary = summary or {}
    excluded = list(summary.get("excluded_videos") or [])
    # cli-commands.md §3 requires the audit row to carry the absolute
    # report path on every successful run. The CLI renders the report
    # AFTER this orchestrator call returns, but the destination is
    # already pinned by ``input.output_dir`` (the CLI populates it via
    # ``_default_output_dir`` when ``--output-dir`` is omitted), so we
    # can pre-compute the path for audit truthfulness without coupling
    # the orchestrator to the report renderer (T078).
    predicted_report_path = (
        str((input.output_dir / "index.html").resolve())
        if status == "success" and input.output_dir is not None
        else ""
    )
    outcome = RunOutcome(
        run_id=resolved_run_id,
        status=status,
        exit_code=exit_code,
        pairs_total=int(summary.get("pairs_evaluated_tier1") or 0),
        pairs_high=int(summary.get("confidence_high") or 0),
        pairs_medium=int(summary.get("confidence_medium") or 0),
        pairs_low=int(summary.get("confidence_low") or 0),
        report_path=predicted_report_path,
        reason=reason,
        duration_sec=duration_sec,
        excluded_videos=excluded,
        worker_exit_code=worker_exit,
        resumable=resumable,
    )

    _emit_audit_row(
        audit_writer=audit_writer,
        outcome=outcome,
        input=input,
        ts=(now or datetime.now(UTC)).isoformat(),
    )
    return outcome


# ---------------------------------------------------------------------------
# Worker binary discovery
# ---------------------------------------------------------------------------


def _find_worker_binary(repo_root: Path) -> Path:
    """Locate ``tube-scout-worker`` under standard build output locations.

    Search order (release wins so production runs pick the optimized
    artifact when both exist):

    1. ``<repo_root>/rust/target/release/tube-scout-worker``
    2. ``<repo_root>/rust/target/debug/tube-scout-worker``
    3. ``<repo_root>/result/bin/tube-scout-worker`` (nix build output)

    Args:
        repo_root: Repository root the search is anchored at.

    Returns:
        Absolute path to the first executable candidate found.

    Raises:
        WorkerBinaryNotFoundError: None of the candidate paths exist
            and are executable. The message body carries the build /
            install hint.
    """
    candidates = (
        repo_root / "rust" / "target" / "release" / "tube-scout-worker",
        repo_root / "rust" / "target" / "debug" / "tube-scout-worker",
        repo_root / "result" / "bin" / "tube-scout-worker",
    )
    for candidate in candidates:
        if candidate.exists() and os.access(candidate, os.X_OK):
            return candidate
    raise WorkerBinaryNotFoundError(
        "tube-scout-worker binary not found. Build via "
        "`nix build .#tube-scout-worker` or "
        "`cd rust && cargo build --release --bin tube-scout-worker`."
    )


# ---------------------------------------------------------------------------
# argv construction (worker-protocol.md §2)
# ---------------------------------------------------------------------------


def _build_worker_argv(
    *,
    worker_binary: Path,
    db_path: Path,
    embeddings_path: Path,
    run_id: str,
    input: AnalysisInput,
    resume_from: int | None = None,
    threads: int | None = None,
) -> list[str]:
    """Build the worker argv from the IPC contract.

    Args:
        worker_binary: Absolute path to ``tube-scout-worker``.
        db_path: SQLite v5 database path passed to ``--db``.
        embeddings_path: spec 011 Parquet path passed to ``--embeddings``.
        run_id: Pre-inserted ``reuse_runs.run_id`` value.
        input: Operator-supplied :class:`AnalysisInput`.
        resume_from: Pair index from ``reuse_checkpoints`` to resume
            past. ``None`` means a fresh run.
        threads: Operator-supplied rayon thread count override (T074 /
            FR-019). ``None`` lets the worker pick its own default.

    Returns:
        argv list ready for :func:`subprocess.Popen`. ``--progress-format``
        is always ``json`` — the orchestrator does its own TTY rendering
        on top of the JSON stream so behavior is uniform.
    """
    argv: list[str] = [
        str(worker_binary),
        "--db",
        str(db_path),
        "--run-id",
        run_id,
        "--department",
        input.department,
        "--mode",
        input.mode,
        "--cosine-threshold",
        f"{input.cosine_threshold}",
        "--fp-distance-threshold",
        str(input.fp_distance_threshold),
        "--embeddings",
        str(embeddings_path),
        "--progress-format",
        "json",
    ]
    if input.since_ts is not None:
        argv.extend(["--since", input.since_ts])
    if input.no_new_pair_nc2:
        argv.append("--no-new-pair-nc2")
    if resume_from is not None and resume_from >= 0:
        argv.extend(["--resume-from", str(resume_from)])
    if threads is not None:
        argv.extend(["--threads", str(threads)])
    return argv


# ---------------------------------------------------------------------------
# stdout consumption
# ---------------------------------------------------------------------------


def _stream_is_tty(stream: IO[str]) -> bool:
    """Return whether ``stream.isatty()`` returns True (defensive)."""
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    try:
        return bool(isatty())
    except (ValueError, OSError):
        return False


def _consume_worker(
    *,
    proc: subprocess.Popen[str],
    stdout_stream: IO[str],
    isatty: bool,
) -> tuple[dict[str, Any] | None, int]:
    """Pump the worker's stdout, capture summary, return exit code.

    On TTY callers the function drives a Rich :class:`Progress` bar
    that re-uses the worker's per-phase counters. On non-TTY callers
    every parsed JSON line is re-emitted verbatim to ``stdout_stream``
    so downstream JSON consumers see an untouched record stream
    (cli-commands.md §5).

    Args:
        proc: Already-spawned worker subprocess with PIPE'd stdout.
        stdout_stream: Stream that receives the non-TTY pass-through.
        isatty: Whether to render the Rich progress bar.

    Returns:
        Tuple of ``(summary, worker_exit)``. ``summary`` is the
        ``summary`` object of the final ``phase="done"`` JSON line, or
        ``None`` when the worker never emitted one (crashed before
        completion).
    """
    assert proc.stdout is not None  # contract: stdout=PIPE always set
    summary: dict[str, Any] | None = None

    if isatty:
        summary = _drive_rich_progress(proc.stdout)
    else:
        summary = _passthrough_jsonlines(proc.stdout, stdout_stream)

    worker_exit = proc.wait()
    if proc.stderr is not None:
        stderr_blob = proc.stderr.read() or ""
        if stderr_blob:
            for line in stderr_blob.splitlines():
                _logger.info("worker.stderr: %s", line)
    return summary, worker_exit


def _drive_rich_progress(
    stdout_pipe: IO[str],
) -> dict[str, Any] | None:
    """Render the worker's JSON progress to a Rich progress bar.

    Imports of ``rich.progress`` are function-local so non-TTY callers
    that do not need Rich do not pay the import cost on the lean
    install profile.

    Args:
        stdout_pipe: Readable pipe attached to the worker subprocess.

    Returns:
        Summary object from the final ``phase="done"`` line if seen;
        ``None`` otherwise.
    """
    from rich.progress import (  # noqa: PLC0415 — lazy by design (CLAUDE.md)
        BarColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )

    summary: dict[str, Any] | None = None
    progress = Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.fields[phase]}"),
        BarColumn(),
        TaskProgressColumn(),
        TextColumn("•"),
        TimeElapsedColumn(),
        TextColumn("•"),
        TimeRemainingColumn(),
    )
    task_id = None
    with progress:
        task_id = progress.add_task("init", total=None, phase="init")
        for record in _iter_json_records(stdout_pipe):
            _handle_progress_record(record, progress, task_id)
            if record.get("phase") == "done":
                summary = record.get("summary") if isinstance(record, dict) else None
    return summary


def _passthrough_jsonlines(
    stdout_pipe: IO[str],
    stdout_stream: IO[str],
) -> dict[str, Any] | None:
    """Re-emit each JSON line and capture the final summary.

    Args:
        stdout_pipe: Worker subprocess stdout.
        stdout_stream: Stream that consumers (jq, log aggregators) see.

    Returns:
        Summary object from the final ``phase="done"`` line, or
        ``None`` if the worker exited before emitting one.
    """
    summary: dict[str, Any] | None = None
    for line in stdout_pipe:
        stripped = line.rstrip("\n")
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            _logger.warning("reuse_orchestrator: non-JSON worker line: %r", stripped)
            continue
        stdout_stream.write(stripped + "\n")
        stdout_stream.flush()
        _logger.debug("worker.progress: %s", stripped)
        if isinstance(record, dict) and record.get("phase") == "done":
            summary = record.get("summary")
    return summary


def _iter_json_records(stdout_pipe: IO[str]) -> Iterable[dict[str, Any]]:
    """Yield decoded JSON dicts from a line-oriented worker stdout pipe.

    Malformed lines are logged and skipped — the IPC contract treats
    them as recoverable.
    """
    for line in stdout_pipe:
        stripped = line.rstrip("\n")
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            _logger.warning("reuse_orchestrator: non-JSON worker line: %r", stripped)
            continue
        if isinstance(record, dict):
            yield record


def _handle_progress_record(
    record: dict[str, Any],
    progress: Any,
    task_id: Any,
) -> None:
    """Apply one progress record to the Rich progress bar.

    Args:
        record: Decoded JSON dict from the worker.
        progress: Rich ``Progress`` instance.
        task_id: Task ID returned by ``progress.add_task``.
    """
    phase = record.get("phase", "init")
    done = int(record.get("done") or 0)
    total = record.get("total")
    fields: dict[str, Any] = {"phase": phase}
    if total is not None:
        try:
            total_int = int(total)
        except (TypeError, ValueError):
            total_int = None
        if total_int and total_int > 0:
            progress.update(
                task_id,
                completed=done,
                total=total_int,
                **fields,
            )
            return
    progress.update(task_id, completed=done, **fields)


# ---------------------------------------------------------------------------
# Exit-code mapping (worker-protocol.md §5)
# ---------------------------------------------------------------------------


def _map_worker_exit(worker_exit: int) -> tuple[int, str, str | None, int]:
    """Map a POSIX worker exit code to ``(python_exit, status, reason, resumable)``.

    Args:
        worker_exit: Raw return value from :meth:`subprocess.Popen.wait`.

    Returns:
        Four-tuple matching worker-protocol.md §5:
        ``(python_exit, status, reason, resumable)``.
        Values per the contract:

        * 0 → (0, "success", None, 0)
        * 2 → (2, "failed", "input_validation", 0)
        * 3 → (1, "failed", "db_error", 0)
        * 4 → (4, "partial", "input_incomplete", 0)
        * 130/137/139/negative → (10, "partial", "worker_terminated", 1)
        * anything else (including 1) → (1, "failed", "unknown_exit", 0)
    """
    if worker_exit == 0:
        return 0, "success", None, 0
    if worker_exit == 2:
        return 2, "failed", "input_validation", 0
    if worker_exit == 3:
        return 1, "failed", "db_error", 0
    if worker_exit == 4:
        return 4, "partial", "input_incomplete", 0
    if worker_exit in (130, 137, 139) or worker_exit < 0:
        return 10, "partial", "worker_terminated", 1
    return 1, "failed", "unknown_exit", 0


# ---------------------------------------------------------------------------
# SQLite writes the orchestrator owns
# ---------------------------------------------------------------------------


_INSERT_RUN_SQL = """
INSERT INTO reuse_runs (
    run_id, department, mode, since_ts,
    cosine_threshold, fp_distance_threshold,
    started_at, status, resumable,
    total_pairs_planned, total_pairs_completed, excluded_videos_count
) VALUES (
    :run_id, :department, :mode, :since_ts,
    :cosine_threshold, :fp_distance_threshold,
    :started_at, 'running', 0,
    0, 0, 0
)
"""


_RECOVER_TERMINATED_SQL = """
UPDATE reuse_runs
   SET status = 'partial',
       reason = 'worker_terminated',
       resumable = 1,
       worker_exit_code = :worker_exit,
       ended_at = :ended_at
 WHERE run_id = :run_id
"""


_MARK_FAILED_CONCURRENT_SQL = """
UPDATE reuse_runs
   SET status = 'failed',
       reason = 'concurrent_run',
       resumable = 0,
       ended_at = datetime('now')
 WHERE run_id = :run_id
   AND status = 'running'
"""


def _ensure_schema_v5(db_path: Path) -> None:
    """Migrate ``db_path`` to schema v5 when it is still at v4 (T048).

    The reuse pipeline depends on the v5 tables (``reuse_runs``,
    ``comparison_results.run_id`` column, ``reuse_checkpoints``) so any
    v4 database must be advanced before the orchestrator can INSERT its
    running row. The probe + migrate is idempotent: a database already
    at v5 (detected via ``user_version`` pragma, ``_schema_version``
    table holding a ``('spec-019', 'v1')`` row, or presence of v5-only
    tables) short-circuits without log output.

    Spec 020 F-5: ``_schema_version`` (spec 011 authoritative form)
    replaces the buggy ``schema_version`` (no-underscore) probe. When
    ``_schema_version`` records ``spec-019`` but a v5-only table is
    missing the database is in a partial-migration state — surface a
    RuntimeError with an English message (Principle II) rather than
    silently retrying.

    Args:
        db_path: Path to the SQLite database used by the reuse run.

    Raises:
        RuntimeError: ``_schema_version`` claims spec-019 has run but a
            required v5 table is missing.
        Exception: Any failure from :func:`migrate_to_v5` is re-raised
            so the caller can translate it into a failed
            :class:`RunOutcome`.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        user_version_row = conn.execute("PRAGMA user_version").fetchone()
        user_version = user_version_row[0] if user_version_row else 0

        spec_019_stamped = False
        try:
            row = conn.execute(
                "SELECT 1 FROM _schema_version "
                "WHERE spec = 'spec-019' AND version = 'v1' LIMIT 1"
            ).fetchone()
            spec_019_stamped = row is not None
        except sqlite3.OperationalError:
            spec_019_stamped = False

        # Probe for v5-only artefacts: if ``reuse_runs`` exists the
        # database has already been advanced (unit-test fixtures take
        # this shortcut without seeding the v4 baseline).
        v5_table_present = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='table' AND name='reuse_runs' LIMIT 1"
            ).fetchone()
        )
    finally:
        conn.close()

    if spec_019_stamped and not v5_table_present:
        raise RuntimeError(
            f"reuse_orchestrator: _schema_version reports spec-019/v1 has "
            f"been applied to {db_path} but the v5 table 'reuse_runs' is "
            "missing — refusing to silently re-run migration. Restore the "
            "matching <db>.v4.bak backup or hand-inspect the schema."
        )

    if user_version >= 5 or spec_019_stamped or v5_table_present:
        return

    _logger.info(
        "reuse_orchestrator: auto-migrating %s to schema v5 "
        "(user_version=%d spec_019_stamped=%s)",
        db_path,
        user_version,
        spec_019_stamped,
    )
    migrate_to_v5(db_path)


_RESET_PARTIAL_TO_RUNNING_SQL = """
UPDATE reuse_runs
   SET status = 'running',
       reason = NULL,
       resumable = 0,
       ended_at = NULL,
       worker_exit_code = NULL,
       started_at = :started_at
 WHERE run_id = :run_id
"""


def _lookup_existing_run(
    *, db_path: Path, input: AnalysisInput
) -> object | None:
    """Run the threshold-scoped idempotent guard query.

    Args:
        db_path: SQLite v5 database path.
        input: Validated :class:`AnalysisInput` whose guard-key fields
            (``department``, ``mode``, ``since_ts``,
            ``cosine_threshold``, ``fp_distance_threshold``) drive the
            partition lookup.

    Returns:
        The most recent :class:`tube_scout.models.reuse.ReuseRun` whose
        guard tuple matches, or ``None`` when there is no candidate. A
        ``failed`` row is treated as no-candidate so retries are
        unblocked.
    """
    conn = reuse_db.open_readonly(db_path)
    try:
        return reuse_db.find_existing_run(
            conn,
            department=input.department,
            mode=input.mode,
            since_ts=input.since_ts,
            cosine_threshold=input.cosine_threshold,
            fp_distance_threshold=input.fp_distance_threshold,
        )
    finally:
        conn.close()


def _lookup_resume_idx(*, db_path: Path, run_id: str) -> int:
    """Return the ``last_completed_pair_idx`` for a resumable run.

    Args:
        db_path: SQLite v5 database path.
        run_id: Reuse run UUID flagged as ``status='partial'`` /
            ``resumable=1``.

    Returns:
        The checkpoint pair index to pass to ``--resume-from``. When no
        checkpoint exists yet (the worker died before its first batch
        commit) we return ``-1`` so the worker re-iterates from the
        first pair.
    """
    conn = reuse_db.open_readonly(db_path)
    try:
        checkpoint = reuse_db.fetch_checkpoint(conn, run_id=run_id)
    finally:
        conn.close()
    if checkpoint is None:
        return -1
    last_completed_pair_idx, _ = checkpoint
    return int(last_completed_pair_idx)


def _reset_partial_to_running(
    *, db_path: Path, run_id: str, started_at: str
) -> None:
    """Flip an existing partial row back to ``running`` for the resume pass.

    Without this step the worker's terminal UPDATE would see a row that
    already carries ``status='partial'`` and emit a confusing log line
    about reopening a terminal run. We keep the original ``started_at``
    column intact when the operator inspects ``reuse_runs``, but bump
    the timestamp so the audit row reflects the resume attempt.

    Args:
        db_path: SQLite v5 database path.
        run_id: Reuse run UUID to reset.
        started_at: ISO-8601 timestamp recorded as the new
            ``reuse_runs.started_at``.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        with conn:
            conn.execute(
                _RESET_PARTIAL_TO_RUNNING_SQL,
                {"run_id": run_id, "started_at": started_at},
            )
    finally:
        conn.close()


def _insert_running_row(
    *,
    db_path: Path,
    run_id: str,
    input: AnalysisInput,
    started_at: str,
) -> None:
    """Pre-register the run as ``status='running'`` (worker-protocol.md §2).

    The Rust worker validates ``run_id`` existence on entry; this
    INSERT must succeed before the subprocess is spawned or the
    worker exits with code 2.

    Args:
        db_path: Path to the SQLite v5 database.
        run_id: UUID assigned by the orchestrator.
        input: Validated :class:`AnalysisInput`.
        started_at: ISO-8601 UTC timestamp written to
            ``reuse_runs.started_at``.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        with conn:
            conn.execute(
                _INSERT_RUN_SQL,
                {
                    "run_id": run_id,
                    "department": input.department,
                    "mode": input.mode,
                    "since_ts": input.since_ts,
                    "cosine_threshold": input.cosine_threshold,
                    "fp_distance_threshold": input.fp_distance_threshold,
                    "started_at": started_at,
                },
            )
    finally:
        conn.close()


def _recover_terminated_run(
    *,
    db_path: Path,
    run_id: str,
    worker_exit: int,
    ended_at: str,
) -> None:
    """Perform the SIGKILL/SIGSEGV recovery UPDATE (worker-protocol.md §5).

    When the worker is killed before it could update its own
    ``reuse_runs`` row, the orchestrator owns the terminal update so
    operators see a consistent ``partial`` status and the resume flow
    can pick up from the last checkpoint.

    Args:
        db_path: Path to the SQLite v5 database.
        run_id: UUID of the affected run.
        worker_exit: Raw worker exit code (signal number for
            SIGKILL/SIGSEGV).
        ended_at: ISO-8601 UTC end timestamp.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        with conn:
            conn.execute(
                _RECOVER_TERMINATED_SQL,
                {
                    "run_id": run_id,
                    "worker_exit": worker_exit,
                    "ended_at": ended_at,
                },
            )
    finally:
        conn.close()


def _mark_run_failed_concurrent(*, db_path: Path, run_id: str) -> None:
    """Mark the orchestrator's own pre-insert row as failed on contention.

    Reached when the lock acquisition raises :class:`ConcurrentRunError`
    AFTER the running row was inserted (e.g. another process pre-empted
    us between INSERT and lock acquisition). Without this cleanup the
    row would be a permanent ``status='running'`` orphan.
    """
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            with conn:
                conn.execute(_MARK_FAILED_CONCURRENT_SQL, {"run_id": run_id})
        finally:
            conn.close()
    except sqlite3.Error as exc:
        _logger.warning(
            "reuse_orchestrator: failed to cleanup running row on contention: %s",
            exc,
        )


# ---------------------------------------------------------------------------
# Audit row emission
# ---------------------------------------------------------------------------


def _emit_audit_row(
    *,
    audit_writer: AuditWriter,
    outcome: RunOutcome,
    input: AnalysisInput,
    ts: str,
) -> None:
    """Append one ``reuse_analyze`` audit row (cli-commands.md §3).

    Args:
        audit_writer: Initialized :class:`AuditWriter`.
        outcome: Populated :class:`RunOutcome`.
        input: Validated :class:`AnalysisInput`.
        ts: ISO-8601 timestamp to record on the audit row.
    """
    row = {
        "ts": ts,
        "stage": "reuse_analyze",
        "run_id": outcome.run_id,
        "department": input.department,
        "mode": input.mode,
        "since": input.since_ts or "",
        "cosine_threshold": input.cosine_threshold,
        "fp_distance_threshold": input.fp_distance_threshold,
        "outcome": outcome.status,
        "reason": outcome.reason or "",
        "exit_code": outcome.exit_code,
        "duration_sec": outcome.duration_sec,
        "pairs_completed": outcome.pairs_total,
        "excluded_videos": list(outcome.excluded_videos),
        "report_path": outcome.report_path,
    }
    audit_writer.append_reuse_analyze_row(row)


# ---------------------------------------------------------------------------
# Spec 024 — Stream X enrichment hook (T026 + T027)
# ---------------------------------------------------------------------------


_ENRICHMENT_UPDATE_SQL = """
UPDATE comparison_results
   SET i6_longest_contiguous_seconds = :i6,
       i7_distribution_dispersion = :i7,
       i8_position_diversity = :i8,
       suspicion_score = :suspicion,
       grade = :grade,
       reuse_pattern = :pattern,
       layer_attribution = :layer_attribution_json,
       baseline_subtracted_length_seconds = :baseline_sub,
       pre_subtraction_i2 = :pre_i2,
       pre_subtraction_i6 = :pre_i6
 WHERE id = :pair_id
"""


def _apply_enrichment_layer(
    *,
    db_path: Path,
    run_id: str,
    department_alias: str,
) -> None:
    """Compute + persist spec 024 enrichment columns for every pair in a run.

    Boundary contract per ``data-model.md`` §4.1:

        1. policy = policy_loader.load_policy_for_department(alias).
        2. baseline overrides = baseline_yaml_loader.load(dept_dir).
        3. For each ``comparison_results`` row in the run:
             a. fetch match_spans
             b. compute i6 / i7 / i8 via match_metrics
             c. apply Layer A → B → D → C via layer_defense
             d. classify reuse_pattern via pattern_classifier
             e. compute suspicion + grade via reuse_scoring
             f. UPDATE comparison_results enrichment columns
        4. Single transaction (BEGIN/COMMIT). Rollback on exception.

    Layer A *excluded* pairs are persisted with NULL enrichment except
    for ``layer_attribution`` which records the exclusion reason.

    Args:
        db_path: SQLite database with raw 4-tier results from the
            Rust worker.
        run_id: spec 019 ``reuse_runs.run_id`` identifier.
        department_alias: spec 020 권위 alias used to load YAML policy
            (and, in future waves, baseline overrides).

    Raises:
        FileNotFoundError: Repo default policy YAML is missing.
        sqlite3.Error: Any underlying SQLite error propagates after
            the transaction is rolled back.
    """
    # Lazy imports keep main `.venv` lean and prevent import cycles.
    from tube_scout.services.layer_defense import apply_layers
    from tube_scout.services.match_metrics import (
        compute_i6_longest_contiguous,
        compute_i7_distribution_dispersion,
        compute_i8_position_diversity,
    )
    from tube_scout.services.pattern_classifier import classify_reuse_pattern_v2
    from tube_scout.services.policy_loader import load_policy_for_department
    from tube_scout.services.reuse_scoring import (
        compute_suspicion_score,
        map_grade,
    )

    policy = load_policy_for_department(department_alias)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN")

        pairs = conn.execute(
            "SELECT id, video_a_id, video_b_id, source_video_id, "
            "target_video_id, tier1_cosine_score, tier2_evidence_score "
            "FROM comparison_results WHERE run_id = ?",
            (run_id,),
        ).fetchall()

        for pair in pairs:
            pair_id = pair["id"]
            video_a_id = pair["video_a_id"] or pair["source_video_id"]
            video_b_id = pair["video_b_id"] or pair["target_video_id"]

            spans_rows = conn.execute(
                "SELECT start_a_seconds, end_a_seconds, start_b_seconds, "
                "end_b_seconds, length_seconds, matched_text_sample, "
                "baseline_subtracted, whitelisted "
                "FROM match_spans WHERE comparison_id = ? "
                "ORDER BY span_index",
                (pair_id,),
            ).fetchall()
            spans = [_row_to_match_span(row) for row in spans_rows]

            # Fetch only columns guaranteed to exist; week_number /
            # professor_name are spec 011 권위 *targets* but the spec
            # 020 video_metadata table does not yet hold them as native
            # columns. They are sourced from the spec 010 parsed_titles
            # cache in a later wave; for spec 024 we fall back to NULL.
            video_meta = conn.execute(
                "SELECT video_id, duration_seconds FROM video_metadata "
                "WHERE video_id IN (?, ?)",
                (video_a_id, video_b_id),
            ).fetchall()
            meta_by_id = {row["video_id"]: row for row in video_meta}
            row_a = meta_by_id.get(video_a_id)
            row_b = meta_by_id.get(video_b_id)
            duration_a = (row_a["duration_seconds"] if row_a else 0.0) or 0.0
            duration_b = (row_b["duration_seconds"] if row_b else 0.0) or 0.0
            week_a, week_b = _fetch_week_numbers(
                conn, video_a_id, video_b_id
            )

            # Compute i6/i7/i8 from match_spans before Layer A check.
            i6 = compute_i6_longest_contiguous(spans)
            # spec 024 fix: pass the REAL duration_a (do NOT floor to 1.0s).
            # compute_i7/i8 already return 0.0 when video_length <= 0, so a
            # missing-duration pair yields honest 0.0 position metrics
            # instead of degenerate values computed against a fake 1.0s.
            video_length = duration_a
            i7 = compute_i7_distribution_dispersion(spans, video_length)
            i8 = compute_i8_position_diversity(spans, video_length)
            # spec 024: tier1 cosine from the Rust GEMM is mathematically in
            # [-1, 1]; clamp to [0, 1] so the synthetic ComparisonResult's
            # i2_cosine_similarity Field(ge=0, le=1) never rejects a slightly
            # out-of-range float and aborts the whole enrichment transaction.
            tier1_cosine = max(0.0, min(1.0, pair["tier1_cosine_score"] or 0.0))
            # spec 024: tier2_subtitle_score does not exist as a native
            # column in the spec 023 schema; substitute tier2_evidence_score
            # (the blended signal) as the subtitle proxy. The strict
            # tier2_subtitle column is a spec 025 deliverable.
            tier2_subtitle = pair["tier2_evidence_score"] or 0.0
            pre_i2 = tier2_subtitle
            pre_i6 = i6

            # Apply layer defense on a synthetic ComparisonResult so the
            # existing apply_layers helper can populate attribution.
            from tube_scout.models.content import ComparisonResult

            synthetic = ComparisonResult(
                source_video_id=str(video_a_id),
                target_video_id=str(video_b_id),
                professor="",
                course="",
                week=week_a or 0,
                session=0,
                year_from=0,
                year_to=0,
                i1_hash_match=False,
                i2_cosine_similarity=tier1_cosine,
                i3_change_rate=None,
                i4_new_term_count=None,
                i5_duration_diff_seconds=None,
                i6_longest_contiguous_seconds=i6,
                i7_distribution_dispersion=i7,
                i8_position_diversity=i8,
                suspicion_score=None,
                grade=None,
                matching_mode="M-default",
                professor_id=None,
            )
            professor_id = "_unknown_"
            updated, _remaining = apply_layers(
                synthetic, spans, professor_id, db_path, policy
            )
            layer_attribution = updated.layer_attribution

            # Determine if Layer A excluded the pair.
            excluded = any(
                la.layer == "A" and la.action == "excluded"
                for la in layer_attribution
            )

            attribution_json = json.dumps(
                [
                    {
                        "layer": la.layer,
                        "action": la.action,
                        "reason": la.reason,
                    }
                    for la in layer_attribution
                ],
                ensure_ascii=False,
            )

            if excluded:
                conn.execute(
                    _ENRICHMENT_UPDATE_SQL,
                    {
                        "pair_id": pair_id,
                        "i6": None,
                        "i7": None,
                        "i8": None,
                        "suspicion": None,
                        "grade": None,
                        "pattern": None,
                        "layer_attribution_json": attribution_json,
                        "baseline_sub": None,
                        "pre_i2": pre_i2,
                        "pre_i6": pre_i6,
                    },
                )
                continue

            # Layer B baseline subtraction surface — best-effort, the
            # apply_layers helper only emits a reason text in spec 023.
            baseline_sub_seconds = _extract_baseline_seconds(layer_attribution)

            duration_a_safe = max(duration_a, 1.0)
            duration_b_safe = max(duration_b, 1.0)

            # spec 024 fix: i3/i4 are still hardcoded placeholders (real
            # drift signals are a spec 025 NLP deliverable), so mark them
            # *unavailable* — otherwise their inverted-from-zero value floors
            # +15 pts onto EVERY pair's suspicion score and inflates grades.
            # i5/i6 are duration-normalised, meaningful only when BOTH videos
            # carry a usable duration; without it the prior code floored
            # duration to 1.0s and i5/i6 resolved to a spurious full-weight
            # 1.0. i5 (= |dur_a - dur_b|) stays available when both durations
            # are present, because the duration difference IS a real signal.
            unavailable_indicators = {"i3", "i4"}
            if not (duration_a > 0.0 and duration_b > 0.0):
                unavailable_indicators.update({"i5", "i6"})

            suspicion = compute_suspicion_score(
                i1_cosine=tier1_cosine,
                i2_subtitle_jaccard=tier2_subtitle,
                i3_change_rate=0.0,
                i4_new_term_count=0,
                i5_duration_diff_seconds=abs(duration_a - duration_b),
                i6_longest_contiguous_seconds=i6,
                i7_distribution_dispersion=i7,
                i8_position_diversity=i8,
                duration_a_seconds=duration_a_safe,
                duration_b_seconds=duration_b_safe,
                total_terms_b=200,
                layer_attribution=layer_attribution,
                policy=policy,
                unavailable_indicators=frozenset(unavailable_indicators),
            )
            grade = map_grade(suspicion, layer_attribution, policy)

            pattern = classify_reuse_pattern_v2(
                i6_longest_contiguous_seconds=i6,
                i7_distribution_dispersion=i7,
                duration_a_seconds=duration_a_safe,
                duration_b_seconds=duration_b_safe,
                week_a=week_a,
                week_b=week_b,
                policy=policy,
            )

            conn.execute(
                _ENRICHMENT_UPDATE_SQL,
                {
                    "pair_id": pair_id,
                    "i6": i6,
                    "i7": i7,
                    "i8": i8,
                    "suspicion": suspicion,
                    "grade": grade,
                    "pattern": pattern,
                    "layer_attribution_json": attribution_json,
                    "baseline_sub": baseline_sub_seconds,
                    "pre_i2": pre_i2,
                    "pre_i6": pre_i6,
                },
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _fetch_week_numbers(
    conn: sqlite3.Connection,
    video_a_id: str,
    video_b_id: str,
) -> tuple[int | None, int | None]:
    """Return (week_a, week_b) for the two videos, or (None, None).

    Looks up the spec 010 ``parsed_titles`` table if present; week
    metadata is intentionally optional — spec 024 returns None when
    either video lacks a parsed week so ``classify_reuse_pattern_v2``
    can short-circuit to ``reuse_pattern=NULL`` per FR-002.
    """
    try:
        rows = conn.execute(
            "SELECT video_id, week FROM parsed_titles "
            "WHERE video_id IN (?, ?)",
            (video_a_id, video_b_id),
        ).fetchall()
    except sqlite3.OperationalError:
        return None, None
    by_id = {r["video_id"]: r["week"] for r in rows}
    return by_id.get(video_a_id), by_id.get(video_b_id)


def _row_to_match_span(row: sqlite3.Row) -> MatchSpan:
    """Convert a SQLite Row from match_spans into a MatchSpan model."""
    from tube_scout.models.reuse_v2 import MatchSpan

    return MatchSpan(
        start_a_seconds=row["start_a_seconds"],
        end_a_seconds=row["end_a_seconds"],
        start_b_seconds=row["start_b_seconds"],
        end_b_seconds=row["end_b_seconds"],
        length_seconds=row["length_seconds"],
        matched_text_sample=row["matched_text_sample"] or "",
        baseline_subtracted=bool(row["baseline_subtracted"]),
        whitelisted=bool(row["whitelisted"]),
    )


def _extract_baseline_seconds(layer_attribution: list[Any]) -> float:
    """Best-effort extraction of subtracted seconds from Layer B attribution.

    The current ``apply_layers`` helper encodes the subtraction amount in
    the reason text (e.g. ``"Subtracted 42.5s matching baseline ..."``);
    spec 024 will eventually return a structured value but until then we
    parse it out so the column is non-NULL when Layer B actually fired.
    """
    import re

    for la in layer_attribution:
        if la.layer != "B" or la.action != "subtracted":
            continue
        match = re.search(r"Subtracted\s+([0-9]+\.?[0-9]*)s", la.reason)
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                return 0.0
    return 0.0


def get_pair_enrichment(
    pair_id: int,
    db_path: Path,
):
    """Return spec 024 :class:`EnrichmentResult` for a pair or None.

    Used by the admin web UI pair-detail route to render the spec 024
    enrichment surfaces alongside the spec 023 raw signals.

    Args:
        pair_id: ``comparison_results.id`` primary key.
        db_path: SQLite database path.

    Returns:
        :class:`tube_scout.models.reuse_v2.EnrichmentResult` when the
        pair exists AND at least one enrichment column is populated.
        ``None`` when the pair is absent or all enrichment columns are
        NULL (Layer A excluded with no attribution row).

    Raises:
        TypeError: ``db_path`` is not a Path.
    """
    from tube_scout.models.reuse_v2 import EnrichmentResult, LayerAttribution

    if not isinstance(db_path, Path):
        raise TypeError(
            f"db_path must be a Path, got {type(db_path).__name__}"
        )

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT id, i6_longest_contiguous_seconds, "
            "i7_distribution_dispersion, i8_position_diversity, "
            "suspicion_score, grade, reuse_pattern, layer_attribution, "
            "baseline_subtracted_length_seconds, pre_subtraction_i2, "
            "pre_subtraction_i6 "
            "FROM comparison_results WHERE id = ?",
            (pair_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None
    if row["layer_attribution"] is None:
        return None

    try:
        raw_attr = json.loads(row["layer_attribution"])
    except (json.JSONDecodeError, TypeError):
        # spec 024 fix: a *corrupt* layer_attribution JSON is not the same
        # as an *absent* one — log it so a malformed enrichment row surfaces
        # instead of silently presenting as "no enrichment" in the admin UI.
        # Still return None to preserve the caller contract.
        _logger.warning(
            "get_pair_enrichment: corrupt layer_attribution JSON for "
            "pair_id=%s; treating as no enrichment",
            pair_id,
        )
        return None
    attributions: list[LayerAttribution] = []
    for item in raw_attr:
        try:
            attributions.append(
                LayerAttribution(
                    layer=item["layer"],
                    action=item["action"],
                    reason=item.get("reason", ""),
                )
            )
        except (KeyError, ValueError):
            continue

    return EnrichmentResult(
        pair_id=row["id"],
        i6_longest_contiguous_seconds=row["i6_longest_contiguous_seconds"],
        i7_distribution_dispersion=row["i7_distribution_dispersion"],
        i8_position_diversity=row["i8_position_diversity"],
        suspicion_score=row["suspicion_score"],
        grade=row["grade"],
        reuse_pattern=row["reuse_pattern"],
        layer_attribution=attributions,
        baseline_subtracted_length_seconds=row[
            "baseline_subtracted_length_seconds"
        ],
        pre_subtraction_i2=row["pre_subtraction_i2"],
        pre_subtraction_i6=row["pre_subtraction_i6"],
    )
