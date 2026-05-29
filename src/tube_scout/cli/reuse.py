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

import json
import os
import re
import sqlite3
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
from tube_scout.services.reuse_orchestrator_meta import (
    DEFAULT_MIN_DURATION_SEC,
    _BasicConfig,
    apply_dynamic_label,
    filter_short_duration_pairs,
    finalize_run_meta,
)
from tube_scout.storage import reuse_db
from tube_scout.storage.migrate import (
    MigrationPreconditionError,
    migrate_to_v5,
    migrate_to_v6,
    migrate_to_v7,
    migrate_to_v8,
    migrate_to_v9,
)

__all__ = [
    "analyze",
    "app",
    "baseline_app",
    "export",
    "metrics_guide_app",
    "rebuild",
    "status",
]

app = typer.Typer(
    name="reuse",
    help="Department-scope reuse detection (spec 019).",
    no_args_is_help=True,
)

# Spec 024 Stream V (T035): metrics-guide subcommand group. Mounted as
# ``tube-scout reuse metrics-guide <command>`` so the operator-facing
# PDF render path stays adjacent to ``reuse analyze`` / ``reuse status``.
metrics_guide_app = typer.Typer(
    name="metrics-guide",
    help="Render the 교무과 facing 메트릭 산출 설명서 (FR-013).",
    no_args_is_help=True,
)
app.add_typer(metrics_guide_app, name="metrics-guide")

# Spec 024 Stream W (T045): baseline subcommand group exposing
# operator-curated baseline.yaml CRUD. Mounted as
# ``tube-scout reuse baseline {add,remove,list}``.
baseline_app = typer.Typer(
    name="baseline",
    help="Operator-curated baseline phrase CRUD (FR-008).",
    no_args_is_help=True,
)
app.add_typer(baseline_app, name="baseline")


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

    # Spec 020 Clarifications Q3 + FR-012/FR-013: spec 013/017 의 적재
    # 경로 ``02_analyze/content/content_reuse.db`` 가 한 권위 경로.
    # 디렉토리 의미 계층상 *재사용 탐지는 콘텐츠 분석의 한 분과* 이므로
    # ``content/`` 우산 아래가 자연. 임베딩 parquet 는 spec 011 baseline
    # (commit 8c267fa) 의 ``02_analyze/reuse/embeddings.parquet`` 그대로.
    db_path = dept_dir / "02_analyze" / "content" / "content_reuse.db"
    if not db_path.exists():
        raise _error(
            f"SQLite database not found at {db_path}; "
            f"run `tube-scout collect ingest --department {department}` first."
        )

    embeddings_path = dept_dir / "02_analyze" / "reuse" / "embeddings.parquet"
    if not embeddings_path.exists():
        raise _error(
            f"Embedding Parquet not found at {embeddings_path}; "
            f"run `tube-scout content embed --department {department}` first."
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


def _apply_spec023_meta(
    *,
    db_path: Path,
    run_id: str,
    high_cutoff: float,
    medium_cutoff: float,
    min_duration_sec: int,
    pairs_skipped: int = 0,
) -> None:
    """Apply spec 023 finalisation: distribution meta + dynamic labels.

    Reads ``comparison_results.tier2_evidence_score`` for the supplied
    run, computes the R-4 percentile distribution, persists the
    ``threshold_distribution_json`` payload, and overrides the
    confidence column with the dynamic-percentile decision (T026 + T027).

    The helper is idempotent — re-invoking it against the same run
    yields the same label set and the same persisted JSON payload.

    Args:
        db_path: SQLite v7 database path.
        run_id: Reuse run UUID emitted by the orchestrator.
        high_cutoff: Spec 023 R-4 hard floor for the High label.
        medium_cutoff: Spec 023 R-4 hard floor for the Medium label.
        min_duration_sec: Operator-supplied minimum-duration filter
            value (carried into the persisted meta payload).
        pairs_skipped: Count of pairs the R-5 pre-tier1 filter dropped
            (computed by :func:`_apply_min_duration_filter`). Surfaced
            in ``threshold_distribution_json.pairs_skipped_short_duration``
            so the operator can audit how many pairs the worker never
            evaluated.
    """
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT tier2_evidence_score FROM comparison_results "
            "WHERE run_id = ? AND tier2_evidence_score IS NOT NULL",
            (run_id,),
        ).fetchall()
    finally:
        conn.close()

    scores = [float(r[0]) for r in rows]
    config = _BasicConfig(
        high_cutoff_hard=high_cutoff,
        medium_cutoff_hard=medium_cutoff,
        min_duration_sec=min_duration_sec,
    )
    meta = finalize_run_meta(
        db_path=db_path,
        run_id=run_id,
        evidence_scores=scores,
        pairs_skipped=pairs_skipped,
        config=config,
    )
    if scores:
        apply_dynamic_label(db_path=db_path, run_id=run_id, meta=meta)


def _apply_min_duration_filter(
    *,
    db_path: Path,
    embeddings_path: Path,
    min_duration_sec: int,
) -> tuple[int, Path]:
    """Spec 023 R-5: drop short-duration videos from the embedding pool.

    Reads ``video_metadata.duration_seconds``, enumerates the full nC2
    pair set over the parquet pool, and hands the pair list to
    :func:`filter_short_duration_pairs` for the authoritative skip
    count. If at least one pair would be skipped, materialises a
    *filtered* sidecar parquet next to the original (omitting any video
    whose duration is known to be below ``min_duration_sec``) and
    returns that path so the orchestrator hands it to the Rust worker
    instead of the original.

    The "drop the short videos" semantic is consistent with the helper's
    accounting for the common operator dataset where ``video_metadata``
    carries ``duration_seconds`` for every collected video. Videos
    without a known duration pass through unchanged — both in the
    helper's per-pair logic and in the sidecar parquet — so the spec
    023 "no duration metadata" warning path remains observable.

    Args:
        db_path: SQLite v4/v5/v6/v7 database path. Only
            ``video_metadata.duration_seconds`` is queried in read-only
            mode.
        embeddings_path: spec 011 / 023 embeddings parquet handed to
            the Rust worker. Must already exist on disk; the boundary
            check ran in :func:`_resolve_paths`.
        min_duration_sec: R-5 hard floor in seconds. ``0`` disables
            the filter entirely.

    Returns:
        Tuple ``(pairs_skipped, effective_embeddings_path)``. If no
        pairs would be skipped, returns ``(0, embeddings_path)``
        unchanged. Otherwise returns the absolute path to the freshly-
        written sidecar parquet.

    Raises:
        sqlite3.Error: Surfaced when ``video_metadata.duration_seconds``
            is absent (e.g. a fixture that pre-dates spec 013's
            ``video_metadata`` column set). The caller is expected to
            translate this to a degraded "filter unavailable" warning
            rather than abort the analyze.
    """
    # Lazy import: polars is heavy and only the analyze path needs it.
    import polars as pl  # noqa: PLC0415

    from tube_scout.storage import parquet_store  # noqa: PLC0415

    if min_duration_sec <= 0:
        return (0, embeddings_path)

    df = parquet_store.read_parquet(embeddings_path)
    if df is None or "video_id" not in df.columns:
        return (0, embeddings_path)
    pool_video_ids: list[str] = df["video_id"].to_list()
    if not pool_video_ids:
        return (0, embeddings_path)
    pool_set = set(pool_video_ids)

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT video_id, duration_seconds FROM video_metadata "
            "WHERE duration_seconds IS NOT NULL"
        ).fetchall()
    finally:
        conn.close()

    video_meta: dict[str, float] = {
        vid: float(dur) for vid, dur in rows if vid in pool_set
    }
    if not video_meta:
        return (0, embeddings_path)

    # Enumerate the full nC2 pair set (canonical sort order so the
    # generated pair list is deterministic across runs). For incremental
    # mode the worker uses a subset of these pairs, so this count is the
    # *upper bound* on pairs touching a short-duration video — which is
    # the worst-case operator audit signal we want to surface anyway.
    sorted_ids = sorted(pool_set)

    class _Pair:
        __slots__ = ("a", "b")

        def __init__(self, a: str, b: str) -> None:
            self.a = a
            self.b = b

    all_pairs: list[_Pair] = [
        _Pair(a, b)
        for i, a in enumerate(sorted_ids)
        for b in sorted_ids[i + 1:]
    ]

    _kept_pairs, skipped = filter_short_duration_pairs(
        all_pairs, video_meta, min_duration_sec
    )

    if skipped == 0:
        return (0, embeddings_path)

    # Identify the videos that must be excluded from the worker's view:
    # any video whose KNOWN duration is below the floor. (Videos without
    # duration metadata stay in — the helper's pass-through rule.)
    short_ids = {
        vid for vid, dur in video_meta.items() if dur < float(min_duration_sec)
    }
    filtered_df = df.filter(~pl.col("video_id").is_in(list(short_ids)))

    sidecar_path = embeddings_path.with_name("embeddings.filtered.parquet")
    parquet_store.write_parquet(sidecar_path, filtered_df)
    return (skipped, sidecar_path)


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
    threads: Annotated[
        int | None,
        typer.Option(
            "--threads",
            help=(
                "Rayon worker thread count override (FR-019). When "
                "omitted the worker selects its own default based on "
                "os.cpu_count()."
            ),
        ),
    ] = None,
    min_duration_sec: Annotated[
        int,
        typer.Option(
            "--min-duration-sec",
            help=(
                "Spec 023 R-5 minimum-duration filter. Pairs where "
                "min(duration_a, duration_b) is below this floor are "
                "skipped before tier1; the count is recorded on the "
                "reuse_runs row. Default 300 (5 minutes). Set to 0 to "
                "disable."
            ),
        ),
    ] = DEFAULT_MIN_DURATION_SEC,
    high_cutoff: Annotated[
        float,
        typer.Option(
            "--high-cutoff",
            help=(
                "Spec 023 R-4 hard floor for the High label "
                "(score >= floor AND score >= p95_run). Default 0.75."
            ),
        ),
    ] = 0.75,
    medium_cutoff: Annotated[
        float,
        typer.Option(
            "--medium-cutoff",
            help=(
                "Spec 023 R-4 hard floor for the Medium label "
                "(score >= floor AND score >= p80_run). Default 0.60."
            ),
        ),
    ] = 0.60,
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
    if min_duration_sec < 0:
        raise _error(
            f"--min-duration-sec must be >= 0; got {min_duration_sec}"
        )
    if not (0.0 <= medium_cutoff <= high_cutoff <= 1.0):
        raise _error(
            "Spec 023 R-4: --medium-cutoff and --high-cutoff must satisfy "
            f"0.0 <= medium <= high <= 1.0; got medium={medium_cutoff}, "
            f"high={high_cutoff}"
        )
    _validate_since(since)

    dept_dir, db_path, embeddings_path = _resolve_paths(data_dir, department)

    # Spec 022 T014 / FR-002: bootstrap v5 schema on the fly so a fresh
    # zero-base operator's first analyze call finds the reuse_runs table
    # the orchestrator needs to claim a run_id against. Pre-v4 DBs hit
    # the precondition guard inside ``migrate_to_v5`` — surface a one-
    # line operator hint and exit 2 (analyze is *not* a read-only query
    # so we keep the boundary-error exit code instead of the status
    # command's exit 0).
    try:
        migrate_to_v5(db_path)
    except MigrationPreconditionError:
        raise _error(
            f"Reuse schema is not yet at v5; run `tube-scout collect "
            f"ingest --department {department}` first, then re-run "
            "`tube-scout reuse analyze`."
        ) from None
    try:
        migrate_to_v6(db_path)
    except MigrationPreconditionError:
        pass  # comparison_results absent — v5 precondition already guarded above
    # Spec 023 T008: chain v7 after v6. The runner is idempotent and has
    # no precondition guard of its own (additive DDL only).
    migrate_to_v7(db_path)
    # Spec 023 closure carry-over: v8 repairs the dangling match_spans FK
    # left behind on operator boxes that landed v7 before commit a1fbe59.
    # Idempotent — no-op once spec-023b is stamped.
    migrate_to_v8(db_path)
    # Spec 024 T009: v9 renames channel_metadata.channel_id →
    # youtube_channel_id (FR-029) and lands the operator-facing export
    # VIEWs (FR-019). Idempotent — no-op once spec-024 is stamped.
    # MigrationPreconditionError is tolerated here for the same reason
    # as the v6 path: a DB without channel_metadata is a pre-ingest
    # state already guarded by the v5 precondition above.
    try:
        migrate_to_v9(db_path)
    except MigrationPreconditionError:
        pass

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

    # ── Spec 023 R-5: pre-tier1 minimum-duration filter ──────────────
    # Drop short-duration videos from the embedding pool BEFORE the
    # worker enumerates pairs, so tier1 / tier2 never see them. The
    # exact skip count is computed via :func:`filter_short_duration_pairs`
    # and flows through to ``threshold_distribution_json`` below.
    pairs_skipped_count: int = 0
    effective_embeddings_path: Path = embeddings_path
    try:
        pairs_skipped_count, effective_embeddings_path = (
            _apply_min_duration_filter(
                db_path=db_path,
                embeddings_path=embeddings_path,
                min_duration_sec=min_duration_sec,
            )
        )
    except sqlite3.Error as exc:
        # Production DB missing ``duration_seconds`` (e.g. pre-spec-013
        # fixture). Degrade gracefully — the filter is a defense-in-
        # depth control, not a precondition for the analyze itself.
        typer.echo(
            f"Spec 023 R-5 filter unavailable ({exc}); proceeding without "
            "minimum-duration filtering.",
            err=True,
        )

    # ── Dispatch to orchestrator (which owns the Rust subprocess) ────
    effective_threads = threads if threads is not None else os.cpu_count()
    try:
        outcome = reuse_orchestrator.run_analyze(
            analysis_input,
            db_path=db_path,
            embeddings_path=effective_embeddings_path,
            project_dir=dept_dir,
            repo_root=_resolve_repo_root(),
            threads=effective_threads,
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

    # NOTE (spec 024 audit): the Spec 023 R-5 ``embeddings.filtered.parquet``
    # sidecar is intentionally RETAINED beside the authoritative
    # embeddings.parquet — it is pinned by
    # test_reuse_min_duration_integration as a persisted artifact and is
    # deterministically overwritten on the next analyze (bounded to one
    # copy, not unbounded growth). Cleanup would require a product decision
    # + that test's contract update, so it is deliberately NOT removed here.

    # ── Idempotent short-circuit (cli-commands.md §4) ────────────────
    if outcome.status == "success" and outcome.reason == "already_analyzed":
        typer.echo(
            f"Already analyzed (run_id={outcome.run_id}); "
            "use --force to rebuild."
        )
        raise typer.Exit(code=0)

    # ── Spec 023 R-4 dynamic percentile + meta finalisation ──────────
    # The Rust worker already wrote comparison_results with hard-
    # threshold confidence labels; here we read the evidence scores
    # back, compute the run-scope distribution, persist the
    # threshold_distribution_json column, and override the labels
    # with the dynamic percentile decision (idempotent). We also fire
    # the helper when ``pairs_skipped_count > 0`` so the R-5 audit
    # signal survives even when every kept pair was rejected by the
    # cosine + fingerprint thresholds (``pairs_total == 0``).
    if outcome.status == "success" and (
        outcome.pairs_total > 0 or pairs_skipped_count > 0
    ):
        try:
            _apply_spec023_meta(
                db_path=db_path,
                run_id=outcome.run_id,
                high_cutoff=high_cutoff,
                medium_cutoff=medium_cutoff,
                min_duration_sec=min_duration_sec,
                pairs_skipped=pairs_skipped_count,
            )
        except sqlite3.Error as exc:
            # Schema mismatch or DB lock; surface but do not fail the
            # report render so the operator still sees the HTML output.
            typer.echo(
                f"Spec 023 meta finalisation failed for run "
                f"{outcome.run_id}: {exc}",
                err=True,
            )

    # ── Spec 024 enrichment: spec 011 권위 analysis columns ──────────
    # The Rust worker writes only the raw 4-tier signals + match_spans;
    # the operator-facing grade / suspicion_score / i6-i8 / reuse_pattern
    # / layer_attribution columns are computed here, right after the
    # worker ends (data-model.md §4.1). Without this call every run
    # leaves those columns NULL and the report + admin UI grade surface
    # is empty (spec 024 audit, 2026-05-30). A DB-level fault is surfaced
    # but must not mask the analyze success so the operator still gets
    # the raw-signal report; a genuine config error (missing policy)
    # propagates so it is loud, not silently swallowed.
    if outcome.status == "success" and outcome.pairs_total > 0:
        try:
            reuse_orchestrator._apply_enrichment_layer(
                db_path=db_path,
                run_id=outcome.run_id,
                department_alias=department,
            )
        except sqlite3.Error as exc:
            typer.echo(
                f"Spec 024 enrichment failed for run {outcome.run_id}: {exc}",
                err=True,
            )

    # ── Render the report on a clean success ─────────────────────────
    # The orchestrator pre-populates ``outcome.report_path`` with the
    # predicted destination so the audit row is truthful even before
    # rendering happens (T078). The CLI still owns the actual file
    # materialisation — but only when the predicted file doesn't yet
    # exist on disk, so callers that pre-render (e.g., contract test
    # stubs) are not double-rendered against an empty SQLite.
    report_path = outcome.report_path
    if outcome.status == "success" and (
        not report_path or not Path(report_path).exists()
    ):
        resolved_output_dir.mkdir(parents=True, exist_ok=True)
        artifacts = reuse_report.generate_report(
            run_id=outcome.run_id,
            output_dir=resolved_output_dir,
            db_path=db_path,
            top_n=top_n,
        )
        report_path = str(artifacts.index_html)

    # ── Spec 024 T043: auto-export hook (FR-020) ─────────────────────
    # Drop a full XLSX export adjacent to the report so the operator
    # always finds an up-to-date workbook. Export failure MUST NOT mask
    # the analyze success — surface a stderr one-liner and keep going.
    if outcome.status == "success":
        try:
            from tube_scout.services.reuse_export import (  # noqa: PLC0415
                export_to_xlsx,
            )

            export_path = (
                resolved_output_dir / "exports" / "full-export.xlsx"
            )
            export_to_xlsx(
                department=department,
                output_path=export_path,
                run_id=outcome.run_id,
                db_path=db_path,
            )
        except Exception as exc:  # noqa: BLE001 — boundary swallow per FR-020
            typer.echo(
                f"Auto-export failed (analyze success preserved): {exc}",
                err=True,
            )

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


@app.command("rebuild")
def rebuild(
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
                "Same semantics as ``analyze --since``."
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
            help="Skip new-vs-new pair comparisons in incremental mode.",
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
    threads: Annotated[
        int | None,
        typer.Option(
            "--threads",
            help="Rayon worker thread count override (FR-019).",
        ),
    ] = None,
    min_duration_sec: Annotated[
        int,
        typer.Option(
            "--min-duration-sec",
            help="Spec 023 R-5 minimum-duration filter. Default 300.",
        ),
    ] = DEFAULT_MIN_DURATION_SEC,
    high_cutoff: Annotated[
        float,
        typer.Option(
            "--high-cutoff",
            help="Spec 023 R-4 high-label hard floor. Default 0.75.",
        ),
    ] = 0.75,
    medium_cutoff: Annotated[
        float,
        typer.Option(
            "--medium-cutoff",
            help="Spec 023 R-4 medium-label hard floor. Default 0.60.",
        ),
    ] = 0.60,
    verbose: Annotated[
        bool,
        typer.Option("-v", "--verbose", help="Increase stderr log verbosity."),
    ] = False,
) -> None:
    """Rebuild a department report (cli-commands.md §1.3).

    ``reuse rebuild`` is the operator-facing alias for ``analyze
    --force``: it shares the entire option surface and exit-code matrix
    with :func:`analyze`, the only difference being that ``--force`` is
    implicit so the idempotent guard is always bypassed.
    """
    analyze(
        department=department,
        since=since,
        cosine_threshold=cosine_threshold,
        fp_distance_threshold=fp_distance_threshold,
        top_n=top_n,
        no_new_pair_nc2=no_new_pair_nc2,
        force=True,
        output_dir=output_dir,
        data_dir=data_dir,
        threads=threads,
        min_duration_sec=min_duration_sec,
        high_cutoff=high_cutoff,
        medium_cutoff=medium_cutoff,
        verbose=verbose,
    )


def _find_status_db(data_dir: Path, department: str | None) -> Path | None:
    """Locate a ``content_reuse.db`` under ``data_dir`` for ``status``.

    When ``department`` is supplied we target that subdirectory
    directly. Otherwise we scan ``data/<alias>/02_analyze/content/
    content_reuse.db`` (spec 020 Clarifications Q3 권위 경로) until the
    first hit — ``status`` is allowed to cross-cut departments per
    cli-commands.md §1.2.

    Args:
        data_dir: Root data directory (``--data-dir``).
        department: Department alias filter; ``None`` means search all.

    Returns:
        Path to the SQLite database, or ``None`` when nothing matches.
    """
    if department is not None:
        candidate = (
            data_dir / department / "02_analyze" / "content" / "content_reuse.db"
        )
        return candidate if candidate.exists() else None
    if not data_dir.is_dir():
        return None
    for child in sorted(data_dir.iterdir()):
        candidate = child / "02_analyze" / "content" / "content_reuse.db"
        if candidate.exists():
            return candidate
    return None


def _run_to_dict(run: object) -> dict[str, object]:
    """Convert a :class:`ReuseRun` instance into a plain mapping.

    ``ReuseRun`` is a pydantic v2 model, so :meth:`model_dump` returns a
    JSON-serialisable mapping verbatim. Wrapping the call here keeps
    the rendering helpers terse.

    Args:
        run: A :class:`tube_scout.models.reuse.ReuseRun`.

    Returns:
        Plain ``dict`` ready for :func:`json.dumps` / Rich table cells.
    """
    return run.model_dump()


def _render_status_table(runs: list[object]) -> None:
    """Render the status list as a Rich table on stdout.

    Args:
        runs: List of :class:`ReuseRun` rows most-recent-first.
    """
    from rich.console import Console  # noqa: PLC0415 — lazy by design
    from rich.table import Table  # noqa: PLC0415 — lazy by design

    console = Console()
    table = Table(title="reuse_runs")
    table.add_column("run_id")
    table.add_column("dept")
    table.add_column("mode")
    table.add_column("status")
    table.add_column("pairs", justify="right")
    table.add_column("thresh")
    table.add_column("started_at")
    for run in runs:
        data = _run_to_dict(run)
        pairs = (
            f"{data.get('total_pairs_completed', 0)}/"
            f"{data.get('total_pairs_planned', 0)}"
        )
        thresh = (
            f"c={data.get('cosine_threshold')}/"
            f"fp={data.get('fp_distance_threshold')}"
        )
        table.add_row(
            str(data.get("run_id", "")),
            str(data.get("department", "")),
            str(data.get("mode", "")),
            str(data.get("status", "")),
            pairs,
            thresh,
            str(data.get("started_at", "")),
        )
    console.print(table)


def _render_status_detail(run: object) -> None:
    """Render a single-run detail view on stdout.

    Args:
        run: The :class:`ReuseRun` to render.
    """
    from rich.console import Console  # noqa: PLC0415 — lazy by design
    from rich.table import Table  # noqa: PLC0415 — lazy by design

    console = Console()
    data = _run_to_dict(run)
    table = Table(title=f"reuse_run {data.get('run_id', '')}")
    table.add_column("field")
    table.add_column("value")
    for field in (
        "run_id",
        "department",
        "mode",
        "since_ts",
        "cosine_threshold",
        "fp_distance_threshold",
        "started_at",
        "ended_at",
        "status",
        "reason",
        "resumable",
        "total_pairs_planned",
        "total_pairs_completed",
        "excluded_videos_count",
        "worker_exit_code",
    ):
        table.add_row(field, str(data.get(field)))
    pairs = (
        f"{data.get('total_pairs_completed', 0)}/"
        f"{data.get('total_pairs_planned', 0)}"
    )
    table.add_row("pair_progress", pairs)
    console.print(table)


@app.command("status")
def status(
    department: Annotated[
        str | None,
        typer.Option("--department", help="Filter by department alias."),
    ] = None,
    run_id: Annotated[
        str | None,
        typer.Option("--run-id", help="Show detail for a specific run_id."),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", help="Maximum rows to show. Default 20."),
    ] = 20,
    format: Annotated[
        str,
        typer.Option(
            "--format",
            help="Output format: 'table' (default) or 'json'.",
        ),
    ] = "table",
    data_dir: Annotated[
        Path,
        typer.Option(
            "--data-dir",
            help="Root data directory (default ./data).",
        ),
    ] = Path("./data"),
) -> None:
    """List reuse runs (cli-commands.md §1.2).

    Default surface is a Rich table summarising every run in the
    matching department(s). ``--run-id`` narrows the output to a single
    detail view; ``--format json`` emits a parseable JSON document on
    stdout for downstream tooling.

    Exit codes:
      * 0 — at least one row matched the filter (or zero rows matched
            without a ``--run-id`` filter).
      * 2 — ``--run-id`` was supplied but no row matched, or the data
            directory does not contain a reuse SQLite file.
    """
    if format not in ("table", "json"):
        raise _error(f"--format must be 'table' or 'json'; got {format!r}")
    if limit < 0:
        raise _error(f"--limit must be >= 0; got {limit}")

    db_path = _find_status_db(data_dir, department)
    if db_path is None:
        raise _error(
            f"No content_reuse.db found under {data_dir}/"
            + (f"{department}/" if department is not None else "<any>/")
            + "02_analyze/content/."
        )

    # Spec 022 FR-002 + FR-003 (a): bootstrap the v5 schema on the fly so
    # a fresh-from-ingest operator's first ``reuse status`` call lands on
    # a populated reuse_runs table. ``migrate_to_v5`` is idempotent — a
    # re-invocation against an already-v5 DB is a no-op.
    if not _ensure_v5_or_graceful_exit(db_path, department):
        return

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        runs = reuse_db.list_runs(
            conn,
            department=department,
            run_id=run_id,
            limit=limit if run_id is None else 1,
        )
    except sqlite3.OperationalError as exc:
        # Spec 022 FR-003 (c): a legacy DB that carries a spec-019 stamp
        # but is missing the reuse_runs table (mismatched migration
        # state) surfaces a one-line operator hint instead of a raw
        # traceback. spec 024 fix: scope this to the benign "schema not
        # migrated yet" case ONLY — genuine faults (database is locked,
        # disk I/O error, malformed image) MUST propagate rather than
        # masquerade as "no runs yet" and hide a real DB problem.
        msg = str(exc).lower()
        if "no such table" not in msg and "no such column" not in msg:
            raise
        _print_graceful(
            f"reuse status: no reuse runs yet for "
            f"{department!r}; run `tube-scout content embed --department "
            f"{department}` then `tube-scout reuse analyze --department "
            f"{department}`."
            if department is not None
            else "reuse status: no reuse runs yet; "
                 "run `tube-scout content embed` then "
                 "`tube-scout reuse analyze`."
        )
        return
    finally:
        conn.close()

    if run_id is not None and not runs:
        raise _error(
            f"No reuse run found with run_id={run_id!r}."
        )

    # Spec 022 FR-003 (b): when the schema is at v5 but no runs exist
    # yet (operator finished ingest + embed but hasn't run analyze
    # itself), say so explicitly — an empty table cell otherwise reads
    # like a silent failure.
    if not runs and run_id is None:
        _print_graceful(
            f"reuse status: 0 runs for {department!r}."
            if department is not None
            else "reuse status: 0 runs."
        )
        return

    if format == "json":
        payload = [_run_to_dict(run) for run in runs]
        typer.echo(json.dumps(payload, default=str))
        return

    if run_id is not None:
        _render_status_detail(runs[0])
    else:
        _render_status_table(runs)


def _ensure_v5_or_graceful_exit(db_path: Path, department: str | None) -> bool:
    """Idempotently advance ``db_path`` to schema v5 or graceful-exit.

    Spec 022 FR-002 / FR-003 (a). The reuse commands historically
    assumed the operator had already run a v5-aware ingest path, but
    fresh zero-base setups land here with only the v4 baseline. This
    helper closes that gap: a successful upgrade returns ``True`` so
    the caller proceeds; a ``MigrationPreconditionError`` (pre-v4 DB)
    is converted to a one-line guidance message and ``False`` so the
    caller can return cleanly with exit code 0.

    Args:
        db_path: SQLite path resolved from ``_find_status_db``.
        department: Optional department alias used to personalise the
            recovery hint.

    Returns:
        ``True`` when the DB is at (or has just reached) v5 and the
        caller should continue; ``False`` when the caller must short-
        circuit because the DB is still pre-v4.
    """
    try:
        migrate_to_v5(db_path)
    except MigrationPreconditionError:
        suffix = f" --department {department}" if department is not None else ""
        _print_graceful(
            "reuse status: schema is not yet at v5; "
            f"run `tube-scout collect ingest{suffix}` first to populate the "
            "v4 base tables, then re-run `reuse status`."
        )
        return False
    try:
        migrate_to_v6(db_path)
    except MigrationPreconditionError:
        pass  # comparison_results absent — tolerate gracefully in status path
    # Spec 023 T008: chain v7 after v6. The runner is idempotent and has
    # no precondition guard of its own (additive DDL only).
    migrate_to_v7(db_path)
    # Spec 023 closure carry-over: v8 repairs the dangling match_spans FK
    # left behind on operator boxes that landed v7 before commit a1fbe59.
    # Idempotent — no-op once spec-023b is stamped.
    migrate_to_v8(db_path)
    # Spec 024 T009: v9 renames channel_metadata.channel_id →
    # youtube_channel_id (FR-029) and lands the operator-facing export
    # VIEWs (FR-019). Idempotent — no-op once spec-024 is stamped.
    try:
        migrate_to_v9(db_path)
    except MigrationPreconditionError:
        pass  # channel_metadata absent — tolerate in status path
    return True


def _print_graceful(message: str) -> None:
    """Print a single-line operator-facing yellow hint to stdout.

    Args:
        message: Message body without Rich markup. The helper wraps the
            text with ``[yellow]…[/yellow]`` so it stands out from the
            normal table output but stays grep-friendly.
    """
    from rich.console import Console  # noqa: PLC0415 — lazy by design

    Console().print(f"[yellow]{message}[/yellow]")


# ---------------------------------------------------------------------------
# Spec 024 Stream V (T035): ``reuse metrics-guide render`` subcommand
# Contract: contracts/reuse_metrics_guide_cli.md
# ---------------------------------------------------------------------------


@metrics_guide_app.command("render")
def metrics_guide_render(
    source: Annotated[
        Path,
        typer.Option(
            "--source",
            help="Source Markdown path. Default: docs/reuse-metrics-guide.md.",
        ),
    ] = Path("docs/reuse-metrics-guide.md"),
    output: Annotated[
        Path,
        typer.Option(
            "--output",
            help="Output PDF path. Default: docs/reuse-metrics-guide.pdf.",
        ),
    ] = Path("docs/reuse-metrics-guide.pdf"),
) -> None:
    """Render the Korean metrics-guide Markdown to PDF (FR-013, FR-014).

    Exit codes (contracts/reuse_metrics_guide_cli.md §"Exit codes"):
      * 0 — success
      * 2 — argv error (typer-managed)
      * 11 — source Markdown missing
      * 12 — output write failure (OSError)
      * 13 — markdown or weasyprint library missing
    """
    import time  # noqa: PLC0415 — lazy by design

    from tube_scout.services.reuse_metrics_guide import (  # noqa: PLC0415
        render_pdf,
    )

    if not source.exists():
        typer.echo(
            f"source not found: {source}",
            err=True,
        )
        typer.echo(
            "한국어 안내: 가이드 Markdown 파일이 존재하지 않습니다. "
            "spec 024 Phase 4 T033 가 적용된 브랜치인지 확인하세요.",
            err=True,
        )
        raise typer.Exit(code=11)

    start = time.perf_counter()
    try:
        ok = render_pdf(source, output)
    except OSError as exc:
        typer.echo(
            f"output write failed: {output} ({exc})",
            err=True,
        )
        typer.echo(
            "한국어 안내: 출력 경로의 쓰기 권한 또는 디스크 공간을 확인하세요.",
            err=True,
        )
        raise typer.Exit(code=12) from None

    if not ok:
        typer.echo(
            "PDF rendering libraries unavailable (markdown or weasyprint).",
            err=True,
        )
        typer.echo(
            "한국어 안내: PDF 변환은 `uv sync --extra pdf` 후 재생성 가능합니다.",
            err=True,
        )
        raise typer.Exit(code=13)

    elapsed = time.perf_counter() - start
    size_kb = output.stat().st_size / 1024.0
    typer.echo(
        f"PDF rendered: {output} ({size_kb:.1f} KB, {elapsed:.1f}s)"
    )


# ---------------------------------------------------------------------------
# Spec 024 Stream W (T042): ``reuse export`` subcommand
# Contract: contracts/reuse_export_cli.md
# ---------------------------------------------------------------------------


@app.command("export")
def export(
    department: Annotated[
        str,
        typer.Option("--department", help="Department alias (data/<alias>/)."),
    ],
    format: Annotated[
        str,
        typer.Option(
            "--format",
            help="Output format: 'xlsx' (default 3-sheet) or 'csv'.",
        ),
    ] = "xlsx",
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            help=(
                "Output file path. Default: "
                "projects/<job-id>/reuse-department/<alias>/exports/"
                "full-export.<ext>."
            ),
        ),
    ] = None,
    sheet: Annotated[
        str,
        typer.Option(
            "--sheet",
            help=(
                "CSV sheet selector: 'video' (default), 'pair', or "
                "'runmeta'. Ignored when --format=xlsx (XLSX always "
                "writes all 3 sheets)."
            ),
        ),
    ] = "video",
    run_id: Annotated[
        str | None,
        typer.Option(
            "--run-id",
            help="Explicit reuse_runs.run_id; default = latest for the dept.",
        ),
    ] = None,
    data_dir: Annotated[
        Path,
        typer.Option(
            "--data-dir",
            help="Root data directory (default ./data).",
        ),
    ] = Path("./data"),
) -> None:
    """Emit a per-department analysis export (FR-016 ~ FR-021).

    Exit codes per contracts/reuse_export_cli.md:
      * 0 — success
      * 2 — argv error (typer-managed or boundary check below)
      * 10 — department not registered under ``data_dir``
      * 11 — no matching reuse run (analyze not yet run, or bad --run-id)
      * 12 — export output directory write failure (OSError)
      * 13 — SQLite DB absent or schema not yet at v9
    """
    if format not in ("xlsx", "csv"):
        raise _error(
            f"--format must be 'xlsx' or 'csv'; got {format!r}"
        )
    if sheet not in ("video", "pair", "runmeta"):
        raise _error(
            f"--sheet must be one of 'video', 'pair', 'runmeta'; got {sheet!r}"
        )

    dept_dir = data_dir / department
    if not dept_dir.is_dir():
        typer.echo(
            f"Department {department!r} not found under {data_dir}/.",
            err=True,
        )
        raise typer.Exit(code=10)

    db_path = dept_dir / "02_analyze" / "content" / "content_reuse.db"
    if not db_path.exists():
        typer.echo(
            f"SQLite database not found at {db_path}; "
            f"run `tube-scout collect ingest --department {department}` first.",
            err=True,
        )
        raise typer.Exit(code=13)

    # Spec 024 T009 pattern: idempotent migration chain so a fresh
    # operator's first export call finds the v9 VIEWs in place.
    try:
        migrate_to_v5(db_path)
    except MigrationPreconditionError:
        typer.echo(
            f"Reuse schema is not yet at v5 (department {department!r}); "
            "run `tube-scout reuse analyze` first.",
            err=True,
        )
        raise typer.Exit(code=13) from None
    try:
        migrate_to_v6(db_path)
    except MigrationPreconditionError:
        pass
    migrate_to_v7(db_path)
    migrate_to_v8(db_path)
    try:
        migrate_to_v9(db_path)
    except MigrationPreconditionError:
        pass

    # Default output path follows the per-job layout.
    if output is None:
        ext = "xlsx" if format == "xlsx" else "csv"
        output = (
            _default_output_dir(department) / "exports" / f"full-export.{ext}"
        )

    from tube_scout.services.reuse_export import (  # noqa: PLC0415
        ExportError,
        MissingRunError,
        export_to_csv,
        export_to_xlsx,
    )

    try:
        if format == "xlsx":
            result_path = export_to_xlsx(
                department=department,
                output_path=output,
                run_id=run_id,
                db_path=db_path,
            )
        else:
            result_path = export_to_csv(
                department=department,
                output_path=output,
                sheet=sheet,  # type: ignore[arg-type]
                run_id=run_id,
                db_path=db_path,
            )
    except MissingRunError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=11) from None
    except OSError as exc:
        typer.echo(
            f"Export write failure at {output}: {exc}",
            err=True,
        )
        raise typer.Exit(code=12) from None
    except ExportError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=13) from None

    typer.echo(f"Export written: {result_path}")


# ---------------------------------------------------------------------------
# Spec 024 Stream W (T045): ``reuse baseline {add,remove,list}`` subcommands
# Contract: contracts/reuse_baseline_cli.md
# ---------------------------------------------------------------------------


def _resolve_baseline_dept_dir(
    data_dir: Path, department: str
) -> Path:
    """Resolve ``data_dir/<department>``, raising exit-10 on miss."""
    dept_dir = data_dir / department
    if not dept_dir.is_dir():
        typer.echo(
            f"Department {department!r} not found under {data_dir}/.",
            err=True,
        )
        raise typer.Exit(code=10)
    return dept_dir


def _validate_professor_known(
    data_dir: Path, department: str, professor_id: str
) -> None:
    """Best-effort check that ``professor_id`` exists in ``professor_pool``.

    If the table is absent (fresh DB pre-spec-011) the check is skipped
    — we let the operator add phrases even when the pool is empty so
    they can pre-curate before the first analyze run.
    """
    db_path = (
        data_dir
        / department
        / "02_analyze"
        / "content"
        / "content_reuse.db"
    )
    if not db_path.exists():
        return  # nothing to validate against; allow optimistically
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        try:
            row = conn.execute(
                "SELECT 1 FROM professor_pool WHERE professor_id = ?",
                (professor_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            # professor_pool absent — graceful skip.
            return
    finally:
        conn.close()
    if row is None:
        typer.echo(
            f"Unknown professor: {professor_id!r}. "
            "Check professor_pool table or seed via bootstrap_baseline.",
            err=True,
        )
        raise typer.Exit(code=11)


@baseline_app.command("add")
def baseline_add(
    department: Annotated[
        str,
        typer.Option("--department", help="Department alias (data/<alias>/)."),
    ],
    professor: Annotated[
        str,
        typer.Option("--professor", help="professor_pool.professor_id."),
    ],
    phrase: Annotated[
        str,
        typer.Option(
            "--phrase",
            help="Baseline phrase text to append (duplicate is a no-op).",
        ),
    ],
    data_dir: Annotated[
        Path,
        typer.Option(
            "--data-dir",
            help="Root data directory (default ./data).",
        ),
    ] = Path("./data"),
) -> None:
    """Append a phrase to ``professors[<id>].additional_phrases`` (FR-008)."""
    from tube_scout.services.baseline_yaml_loader import (  # noqa: PLC0415
        append_phrase,
    )

    dept_dir = _resolve_baseline_dept_dir(data_dir, department)
    _validate_professor_known(data_dir, department, professor)

    try:
        append_phrase(dept_dir, professor, phrase)
    except OSError as exc:
        typer.echo(
            f"baseline.yaml write failed: {exc}",
            err=True,
        )
        raise typer.Exit(code=13) from None
    typer.echo(f"baseline add: {professor} ← {phrase!r}")


@baseline_app.command("remove")
def baseline_remove(
    department: Annotated[
        str,
        typer.Option("--department", help="Department alias (data/<alias>/)."),
    ],
    professor: Annotated[
        str,
        typer.Option("--professor", help="professor_pool.professor_id."),
    ],
    phrase: Annotated[
        str,
        typer.Option(
            "--phrase",
            help="Phrase text to remove (or mark removed when --mark-auto-removed).",
        ),
    ],
    mark_auto_removed: Annotated[
        bool,
        typer.Option(
            "--mark-auto-removed",
            help=(
                "Add the phrase to removed_auto_phrases instead of "
                "removing from additional_phrases (subtracts an "
                "auto-bootstrapped phrase from the corpus)."
            ),
        ),
    ] = False,
    data_dir: Annotated[
        Path,
        typer.Option(
            "--data-dir",
            help="Root data directory (default ./data).",
        ),
    ] = Path("./data"),
) -> None:
    """Remove a phrase from ``additional_phrases`` or mark it auto-removed."""
    from tube_scout.models.reuse_baseline import (  # noqa: PLC0415
        BaselineYAMLConfig,
        ProfessorBaselineOverride,
    )
    from tube_scout.services.baseline_yaml_loader import (  # noqa: PLC0415
        _atomic_write,
        load_baseline_overrides,
        remove_phrase,
    )

    dept_dir = _resolve_baseline_dept_dir(data_dir, department)
    _validate_professor_known(data_dir, department, professor)

    try:
        if mark_auto_removed:
            # Append to removed_auto_phrases; load → mutate → atomic write.
            config = load_baseline_overrides(dept_dir)
            professors = {
                pid: ProfessorBaselineOverride(
                    additional_phrases=list(entry.additional_phrases),
                    removed_auto_phrases=list(entry.removed_auto_phrases),
                )
                for pid, entry in config.professors.items()
            }
            entry = professors.setdefault(
                professor, ProfessorBaselineOverride()
            )
            if phrase not in entry.removed_auto_phrases:
                professors[professor] = ProfessorBaselineOverride(
                    additional_phrases=list(entry.additional_phrases),
                    removed_auto_phrases=[
                        *entry.removed_auto_phrases,
                        phrase,
                    ],
                )
                _atomic_write(
                    dept_dir,
                    BaselineYAMLConfig(professors=professors),
                )
            typer.echo(
                f"baseline remove (mark-auto-removed): {professor} ← {phrase!r}"
            )
            return

        removed = remove_phrase(dept_dir, professor, phrase)
    except OSError as exc:
        typer.echo(
            f"baseline.yaml write failed: {exc}",
            err=True,
        )
        raise typer.Exit(code=13) from None

    if not removed:
        typer.echo(
            f"Phrase {phrase!r} not found in additional_phrases for "
            f"professor {professor!r}.",
            err=True,
        )
        raise typer.Exit(code=12)
    typer.echo(f"baseline remove: {professor} ← {phrase!r}")


@baseline_app.command("list")
def baseline_list(
    department: Annotated[
        str,
        typer.Option("--department", help="Department alias (data/<alias>/)."),
    ],
    professor: Annotated[
        str | None,
        typer.Option(
            "--professor",
            help="Filter by professor_id; omit to list every professor.",
        ),
    ] = None,
    data_dir: Annotated[
        Path,
        typer.Option(
            "--data-dir",
            help="Root data directory (default ./data).",
        ),
    ] = Path("./data"),
) -> None:
    """List manual baseline phrases (auto-extracted phrases TBD by spec 025)."""
    from rich.console import Console  # noqa: PLC0415 — lazy by design
    from rich.table import Table  # noqa: PLC0415 — lazy by design

    from tube_scout.services.baseline_yaml_loader import (  # noqa: PLC0415
        load_baseline_overrides,
    )

    dept_dir = _resolve_baseline_dept_dir(data_dir, department)

    config = load_baseline_overrides(dept_dir)

    table = Table(title=f"baseline ({department})")
    table.add_column("professor_id")
    table.add_column("source")
    table.add_column("phrase")

    selected_ids = (
        [professor] if professor is not None else sorted(config.professors)
    )
    for pid in selected_ids:
        entry = config.professors.get(pid)
        if entry is None:
            continue
        for p in entry.additional_phrases:
            table.add_row(pid, "manual", p)
        for p in entry.removed_auto_phrases:
            table.add_row(pid, "removed_auto", p)

    Console().print(table)


if __name__ == "__main__":  # pragma: no cover — module-level dispatcher
    sys.exit(app())
