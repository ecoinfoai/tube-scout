"""Typer subcommand: ``tube-scout reuse <action>`` (spec 019, T046).

The CLI surface is the *boundary* between the operator and the rest of
the spec 019 stack — every argument is validated here before the
orchestrator (which in turn spawns the Rust worker) gets a chance to
fault.

References:
    specs/019-reuse-rust-worker/contracts/cli-commands.md §1.1 (analyze
    command), §2 (boundary validation table), §3 (audit emission),
    §4 (English operator messages).
    specs/019-reuse-rust-worker/quickstart.md §0 step 5 (v5 auto-
    migration).
"""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

import tube_scout
from tube_scout.models.reuse import AnalysisInput
from tube_scout.services import reuse_orchestrator, reuse_report
from tube_scout.services.reuse_lock import ConcurrentRunError

__all__ = ["app", "analyze"]

app = typer.Typer(
    name="reuse",
    help="Department-scope reuse detection (spec 019).",
    no_args_is_help=True,
)


# Accepts ``YYYY-MM-DD`` or ``YYYY-MM-DDTHH:MM:SS`` per cli-commands.md §2.
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?$")


def _error(message: str) -> typer.Exit:
    """Emit ``message`` to stderr and return a ``typer.Exit(2)`` to raise.

    Args:
        message: English operator-facing message (cli-commands.md §4).

    Returns:
        A :class:`typer.Exit` instance with exit code ``2`` that the
        caller is expected to raise immediately.
    """
    typer.echo(message, err=True)
    return typer.Exit(code=2)


def _validate_since(since: str | None) -> None:
    """Validate ``--since`` against ISO-8601 ``YYYY-MM-DD[THH:MM:SS]``.

    Args:
        since: Raw operator-supplied value or ``None``.

    Raises:
        typer.Exit: With exit code 2 if the value cannot be parsed.
    """
    if since is None:
        return
    if not _ISO_DATE_RE.match(since):
        raise _error(
            f"--since must be ISO-8601 (YYYY-MM-DD[THH:MM:SS]); got {since!r}"
        )


def _resolve_paths(
    data_dir: Path,
    department: str,
) -> tuple[Path, Path, Path]:
    """Resolve department, SQLite, and embeddings parquet paths.

    Args:
        data_dir: Root data directory (defaults to ``./data``).
        department: Department alias (subdirectory name under ``data/``).

    Returns:
        Tuple ``(dept_dir, db_path, embeddings_path)``.

    Raises:
        typer.Exit: With exit code 2 if any of the three required paths
            are missing on disk (cli-commands.md §2).
    """
    dept_dir = data_dir / department
    if not dept_dir.is_dir():
        raise _error(f"Department '{department}' not found under data/")

    reuse_dir = dept_dir / "02_analyze" / "reuse"
    db_path = reuse_dir / "reuse.db"
    if not db_path.exists():
        raise _error(
            f"SQLite database not found at {db_path}; "
            "run `tube-scout collect ingest` first."
        )

    embeddings_path = reuse_dir / "embeddings.parquet"
    if not embeddings_path.exists():
        raise _error(
            f"Embedding Parquet not found at {embeddings_path}; "
            "run `tube-scout content embed` first."
        )

    return dept_dir, db_path, embeddings_path


def _resolve_repo_root() -> Path:
    """Best-effort repo-root resolution for worker binary discovery.

    The orchestrator searches under ``<repo_root>/rust/target/...`` for
    the worker binary. When the user's cwd is inside a Typer test
    fixture (``mp.chdir(tmp_path)``) ``Path.cwd()`` no longer points at
    the project tree, so we anchor the search at the tube-scout package
    location instead.

    Returns:
        The directory containing ``rust/`` for an editable install of
        tube-scout, or :func:`Path.cwd` as a last resort.
    """
    env_override = os.environ.get("TUBE_SCOUT_REPO_ROOT")
    if env_override:
        candidate = Path(env_override)
        if (candidate / "rust").exists():
            return candidate
    pkg_path = Path(tube_scout.__file__).resolve()
    for parent in pkg_path.parents:
        if (parent / "rust" / "target").exists():
            return parent
    return Path.cwd()


def _default_output_dir(department: str) -> Path:
    """Build the default per-job output directory.

    research §8 mandates ``projects/<auto-job-id>/reuse-department/
    <alias>/`` so each invocation lands in a fresh, time-stamped folder.

    Args:
        department: Department alias for the per-job leaf segment.

    Returns:
        Resolved :class:`pathlib.Path` under ``projects/``.
    """
    job_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path("projects") / job_id / "reuse-department" / department


def _validate_output_dir(output_dir: Path) -> None:
    """Validate ``--output-dir``: parent must exist and be writable.

    Args:
        output_dir: Directory where the report artifacts will land.

    Raises:
        typer.Exit: With exit code 2 if the parent is missing or read-
            only on the filesystem.
    """
    parent = output_dir.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _error(
            f"--output-dir parent is not creatable: {parent} ({exc})"
        ) from None


@app.command("analyze")
def analyze(
    department: Annotated[
        str,
        typer.Option("--department", help="Department alias (data/<alias>/)."),
    ],
    since: Annotated[
        str | None,
        typer.Option(
            "--since",
            help=(
                "ISO-8601 boundary (YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS). "
                "Videos ingested at or after this timestamp are treated "
                "as 'new' for incremental mode; supplying this flag "
                "activates incremental mode (FR-006). Omit for full nC2."
            ),
        ),
    ] = None,
    cosine_threshold: Annotated[
        float,
        typer.Option(
            "--cosine-threshold",
            help="Tier 1 cosine threshold in [0.0, 1.0]. Default 0.55.",
        ),
    ] = 0.55,
    fp_distance_threshold: Annotated[
        int,
        typer.Option(
            "--fp-distance-threshold",
            help="Tier 1 chromaprint hamming threshold, >= 0. Default 50.",
        ),
    ] = 50,
    top_n: Annotated[
        int,
        typer.Option(
            "--top-n",
            help="Top-N pairs shown in HTML report; 0 = unbounded. Default 50.",
        ),
    ] = 50,
    no_new_pair_nc2: Annotated[
        bool,
        typer.Option(
            "--no-new-pair-nc2",
            help=(
                "Skip new-vs-new pair comparisons in incremental mode. "
                "By default the incremental sub-pass evaluates both "
                "K*(N-K) new-vs-existing pairs AND K*(K-1)/2 new-vs-new "
                "pairs (FR-007); this flag suppresses the latter."
            ),
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Bypass the idempotency guard and start a fresh run.",
        ),
    ] = False,
    output_dir: Annotated[
        Path | None,
        typer.Option(
            "--output-dir",
            help="Report output directory; default projects/<job-id>/...",
        ),
    ] = None,
    data_dir: Annotated[
        Path,
        typer.Option(
            "--data-dir",
            help="Root data directory (default ./data).",
        ),
    ] = Path("./data"),
    verbose: Annotated[
        bool,
        typer.Option("-v", "--verbose", help="Increase stderr log verbosity."),
    ] = False,
) -> None:
    """Run department-scope reuse analysis (cli-commands.md §1.1).

    Boundary validation runs first (cli-commands.md §2). On a clean
    validation pass the orchestrator spawns the Rust worker, streams
    progress, and returns a :class:`~tube_scout.services.reuse_orchestrator.RunOutcome`.
    The CLI then renders the HTML + JSON report when the run succeeded
    and prints the one-line summary defined in cli-commands.md §1.1.

    Exit codes follow cli-commands.md §1.1: ``0`` success, ``1`` general
    failure, ``2`` user/boundary error, ``3`` concurrent-run rejection,
    ``4`` input-incomplete (resumable=0), ``10`` worker terminated
    (resumable=1).
    """
    # ── Boundary validation (cli-commands.md §2) ─────────────────────
    if not (0.0 <= cosine_threshold <= 1.0):
        raise _error(
            f"--cosine-threshold must be in [0.0, 1.0]; got {cosine_threshold}"
        )
    if fp_distance_threshold < 0:
        raise _error(
            f"--fp-distance-threshold must be >= 0; got {fp_distance_threshold}"
        )
    if top_n < 0:
        raise _error(f"--top-n must be >= 0 (0 = unbounded); got {top_n}")
    _validate_since(since)

    dept_dir, db_path, embeddings_path = _resolve_paths(data_dir, department)

    resolved_output_dir = (
        Path(output_dir) if output_dir is not None else _default_output_dir(department)
    )
    _validate_output_dir(resolved_output_dir)

    # ── Build the validated analysis input ───────────────────────────
    mode = "incremental" if since is not None else "full"
    try:
        analysis_input = AnalysisInput(
            department=department,
            mode=mode,
            since_ts=since,
            cosine_threshold=cosine_threshold,
            fp_distance_threshold=fp_distance_threshold,
            top_n=top_n,
            no_new_pair_nc2=no_new_pair_nc2,
            force=force,
            output_dir=resolved_output_dir,
        )
    except ValidationError as exc:
        raise _error(f"Invalid analyze input: {exc}") from None

    # ── Dispatch to orchestrator (which owns the Rust subprocess) ────
    try:
        outcome = reuse_orchestrator.run_analyze(
            analysis_input,
            db_path=db_path,
            embeddings_path=embeddings_path,
            project_dir=dept_dir,
            repo_root=_resolve_repo_root(),
        )
    except ConcurrentRunError as exc:
        typer.echo(
            f"Another analysis is in progress for department '{department}' "
            f"(run_id={exc.existing_run_id}); refusing concurrent run.",
            err=True,
        )
        raise typer.Exit(code=3) from None
    except reuse_orchestrator.WorkerBinaryNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None

    # ── Idempotent short-circuit (cli-commands.md §4) ────────────────
    if outcome.status == "success" and outcome.reason == "already_analyzed":
        typer.echo(
            f"Already analyzed (run_id={outcome.run_id}); "
            "use --force to rebuild."
        )
        raise typer.Exit(code=0)

    # ── Render the report on a clean success when one is not preset ──
    report_path = outcome.report_path
    if outcome.status == "success" and not report_path:
        resolved_output_dir.mkdir(parents=True, exist_ok=True)
        artifacts = reuse_report.generate_report(
            run_id=outcome.run_id,
            output_dir=resolved_output_dir,
            db_path=db_path,
            top_n=top_n,
        )
        report_path = str(artifacts.index_html)

    # ── Summary line (cli-commands.md §1.1) ──────────────────────────
    if outcome.status == "success":
        summary = (
            f"✅ analysis complete | run_id={outcome.run_id} | "
            f"pairs={outcome.pairs_total} | high={outcome.pairs_high} | "
            f"medium={outcome.pairs_medium} | low={outcome.pairs_low} | "
            f"report={report_path}"
        )
        typer.echo(summary)
    else:
        typer.echo(
            f"Run finished with status={outcome.status!r} "
            f"reason={outcome.reason!r} run_id={outcome.run_id}",
            err=True,
        )

    if verbose:
        typer.echo(
            f"duration_sec={outcome.duration_sec} "
            f"worker_exit_code={outcome.worker_exit_code}",
            err=True,
        )

    raise typer.Exit(code=outcome.exit_code)


if __name__ == "__main__":  # pragma: no cover — module-level dispatcher
    sys.exit(app())
