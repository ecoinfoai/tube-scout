"""Content reuse detection CLI commands.

Provides fingerprint, compare, quality, review, and scan subcommands
under the 'tube-scout content' command group (spec 007), plus professor,
baseline, whitelist, and policy subcommand groups (spec 011 placeholders).
"""

import logging
import os
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from tube_scout.cli._deprecation import resolve_alias
from tube_scout.cli.project import is_producer, resolve_project
from tube_scout.services.auth import load_registry
from tube_scout.storage.content_db import ContentDB
from tube_scout.storage.json_store import read_json

logger = logging.getLogger(__name__)

content_app = typer.Typer(
    help="Content reuse detection and quality analysis.",
    no_args_is_help=True,
)
console = Console()

# --- spec 011 subcommand groups ---

professor_app = typer.Typer(
    name="professor",
    help="Manage professor mappings (spec 011).",
    no_args_is_help=True,
)
baseline_app = typer.Typer(
    name="baseline",
    help="Manage per-professor baseline corpus (spec 011).",
    no_args_is_help=True,
)
whitelist_app = typer.Typer(
    name="whitelist",
    help="Manage Layer D pair/phrase whitelist (spec 011).",
    no_args_is_help=True,
)
policy_app = typer.Typer(
    name="policy",
    help="Inspect policy.yaml (spec 011, read-only).",
    no_args_is_help=True,
)

content_app.add_typer(professor_app, name="professor")
content_app.add_typer(baseline_app, name="baseline")
content_app.add_typer(whitelist_app, name="whitelist")
content_app.add_typer(policy_app, name="policy")

# Module-level flag: lazy migration runs at most once per process invocation.
_SPEC011_MIGRATED: bool = False


def _ensure_v2_schema(project: Path) -> Path:
    """Lazy migration hook: run migrate_to_v2 once per process invocation.

    Also resolves broken symlinks — if the canonical path does not exist but
    a symlink target in the same directory does, returns the resolved target
    with an actionable console message.

    Args:
        project: Project root directory.

    Returns:
        Absolute path to the content_reuse.db file.
    """
    global _SPEC011_MIGRATED
    db_path = project / "02_analyze" / "content" / "content_reuse.db"

    if db_path.is_symlink() and not db_path.exists():
        broken_target = Path(db_path).resolve()
        console.print(
            f"[yellow]Warning: {db_path} is a broken symlink "
            f"(target: {broken_target}). "
            "Run 'tube-scout collect ingest' to rebuild the DB and symlink, "
            "or pass --db-path to specify an existing DB.[/yellow]"
        )

    if not _SPEC011_MIGRATED:
        from tube_scout.storage.content_db import migrate_to_v2

        migrate_to_v2(db_path)
        _SPEC011_MIGRATED = True
    return db_path


def _resolve_channel_id(channel: str) -> str:
    """Resolve channel alias to channel ID.

    Args:
        channel: Channel alias.

    Returns:
        YouTube channel ID.

    Raises:
        typer.Exit: If channel is not registered.
    """
    registry = load_registry()
    if channel not in registry:
        console.print(
            f"[red]Channel '{channel}' not registered. "
            f"Run 'tube-scout auth --department {channel}' first.[/red]"
        )
        raise typer.Exit(code=1)
    return registry[channel].channel_id


def _get_db(project_dir: Path) -> ContentDB:
    """Get or create ContentDB for a project.

    Args:
        project_dir: Project directory path.

    Returns:
        ContentDB instance.
    """
    return ContentDB(project_dir / "tube_scout.db")


def _load_transcripts(
    collect_dir: Path, channel_id: str
) -> dict[str, list[dict[str, Any]]]:
    """Load transcript segments keyed by video_id.

    Args:
        collect_dir: 01_collect directory path.
        channel_id: YouTube channel ID.

    Returns:
        Dict mapping video_id to list of segment dicts.
    """
    transcripts_dir = collect_dir / "channels" / channel_id / "transcripts"
    if not transcripts_dir.exists():
        # Try flat transcripts dir
        transcripts_dir = collect_dir / "transcripts"

    result: dict[str, list[dict[str, Any]]] = {}
    if not transcripts_dir.exists():
        return result

    for path in transcripts_dir.glob("*.json"):
        data = read_json(path)
        if data and "segments" in data:
            vid = data.get("video_id", path.stem)
            result[vid] = data["segments"]

    return result


def _load_parsed_titles(analyze_dir: Path, channel_id: str) -> list[dict[str, Any]]:
    """Load parsed title data.

    Args:
        analyze_dir: 02_analyze directory path.
        channel_id: YouTube channel ID.

    Returns:
        List of parsed title dicts.
    """
    # Try multiple possible locations
    candidates = [
        analyze_dir / "channels" / channel_id / "parsed_titles.json",
        analyze_dir / "parsed_titles.json",
    ]
    for path in candidates:
        data = read_json(path)
        if data:
            return data if isinstance(data, list) else data.get("titles", [])
    return []


def _load_videos_meta(collect_dir: Path, channel_id: str) -> list[dict[str, Any]]:
    """Load video metadata.

    Args:
        collect_dir: 01_collect directory path.
        channel_id: YouTube channel ID.

    Returns:
        List of video metadata dicts.
    """
    videos_path = collect_dir / "channels" / channel_id / "videos_meta.json"
    data = read_json(videos_path)
    if data:
        return data if isinstance(data, list) else data.get("videos", [])
    return []


@content_app.command(name="fingerprint")
def content_fingerprint_command(
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias (등록된 alias, e.g. nursing).",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    project: str = typer.Option(
        "latest",
        "--project",
        help="Project path or 'latest'.",
    ),
    project_dir: str = typer.Option(
        "./projects",
        "--project-dir",
        help="Projects root directory.",
    ),
    year: int | None = typer.Option(
        None,
        "--year",
        help="Filter by academic year.",
    ),
    semester: int | None = typer.Option(
        None,
        "--semester",
        help="Filter by semester (1 or 2).",
    ),
    force_refresh: bool = typer.Option(
        False,
        "--force-refresh",
        help="Re-generate fingerprints even if already done.",
    ),
) -> None:
    """Generate SHA-256 hash and semantic embedding for each video's caption text.

    Args:
        department: 학과 alias (canonical).
        channel: Deprecated alias for ``--department`` (removed in 0.7.0).
        project: Project path or 'latest'.
        project_dir: Projects root directory.
        year: Academic year filter.
        semester: Semester filter.
        force_refresh: Re-generate fingerprints.
    """
    from tube_scout.services.fingerprint import FingerprintService

    alias = resolve_alias(department=department, channel=channel)
    channel_id = _resolve_channel_id(alias)
    mgr = resolve_project(project_dir, project, producer=is_producer("content"))
    db = _get_db(mgr.project_dir)
    fp_service = FingerprintService()

    transcripts = _load_transcripts(mgr.collect_dir, channel_id)
    if not transcripts:
        console.print(
            "[yellow]No transcripts found. "
            "Run 'tube-scout collect transcripts' first.[/yellow]"
        )
        raise typer.Exit(code=2)

    count = len(transcripts)
    console.print(f"[bold]Generating fingerprints for {count} videos...[/bold]")

    processed = 0
    skipped = 0
    for video_id, segments in transcripts.items():
        if not force_refresh:
            existing = db.get_fingerprint(video_id)
            if existing:
                skipped += 1
                continue

        try:
            fp = fp_service.generate_hash(segments)
            db.upsert_fingerprint(video_id, fp.sha256_hash, fp.full_text_length)
            db.upsert_processing_status(video_id, channel_id, "fingerprinted")
            processed += 1
        except ValueError as e:
            logger.warning("Skipping %s: %s", video_id, e)
            db.upsert_processing_status(
                video_id, channel_id, "failed", error_message=str(e)
            )

    console.print(
        f"[green]Fingerprints generated: {processed} new, {skipped} skipped.[/green]"
    )


def _is_legacy_flat_parquet(parquet_path: Path) -> bool:
    """Return True when ``parquet_path`` carries the spec 011 flat schema.

    The spec 023 chunked schema (R-1) has a ``chunk_index`` column; the
    legacy spec 011 surface has only ``(video_id, embedding)``. We use a
    schema-only peek (``polars.read_parquet_schema``) so the check stays
    in the millisecond range and does not load any vector data.

    Args:
        parquet_path: Existing embeddings parquet file path. Caller must
            have already verified ``parquet_path.exists()``.

    Returns:
        True if the parquet is detected as legacy flat (no
        ``chunk_index`` column). False on any read failure or when the
        chunked column is present — failure-safe defaults to "not
        legacy" so a transient read error never destroys the existing
        file.
    """
    try:
        import polars as pl  # noqa: PLC0415 — boundary-only import
    except ImportError:
        return False
    try:
        schema = pl.read_parquet_schema(parquet_path)
    except Exception:  # noqa: BLE001 — never re-raise from a probe
        return False
    return "chunk_index" not in schema


@content_app.command(name="embed")
def content_embed_command(
    department: str = typer.Option(
        ...,
        "--department",
        help="Department alias (subdirectory under data/).",
    ),
    data_dir: str = typer.Option(
        "./data",
        "--data-dir",
        help="Root data directory (default: ./data).",
    ),
    model: str | None = typer.Option(
        None,
        "--model",
        help="HuggingFace sentence-transformers model (default: spec 020 pin).",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-encode even if embeddings.parquet already covers all transcripts.",
    ),
) -> None:
    """Build caption embeddings parquet for one department's transcripts.

    Reads ``<data-dir>/<department>/02_analyze/transcripts/*.json`` and
    writes ``<data-dir>/<department>/02_analyze/reuse/embeddings.parquet``
    with schema ``(video_id: Utf8, embedding: List<Float64>)`` — the
    contract consumed by ``services.nc2_matcher`` and the spec 019 Rust
    reuse worker.

    Args:
        department: Department alias under the data root.
        data_dir: Root data directory.
        model: Override the default HuggingFace model identifier.
        force: Re-encode and overwrite even when the existing parquet
            already covers every input transcript.
    """
    # spec 020 F-3 / R-2: route the sentence-transformers payload through
    # the isolated `[embed]` venv so the main process never imports torch.
    # `reuse_embed.DEFAULT_MODEL` is read here (no heavy import — module
    # body is stdlib only) so the CLI advertises the resolved model name.
    import json as _json

    from tube_scout.services import isolated_venv, reuse_embed

    model_name = model or reuse_embed.DEFAULT_MODEL
    data_root = Path(data_dir)
    dept_dir = data_root / department
    transcripts_dir = dept_dir / "02_analyze" / "transcripts"
    output_path = dept_dir / "02_analyze" / "reuse" / "embeddings.parquet"

    if not transcripts_dir.is_dir():
        console.print(
            f"[red]No transcripts directory at {transcripts_dir}[/red] — "
            f"run `tube-scout collect ingest --department {department}` first."
        )
        raise typer.Exit(code=2)

    # Spec 023 contract `contracts/embeddings_parquet.md` §5: existing
    # spec 011 flat parquet (no `chunk_index` column) must be auto-
    # migrated — back up + force-regen with chunked schema — instead of
    # the silent coverage-skip that would leave doctor's `Embedding
    # chunked schema` probe FAILing forever (operator walkthrough bug).
    effective_force = force
    if not force and output_path.exists():
        if _is_legacy_flat_parquet(output_path):
            backup_path = output_path.with_suffix(".parquet.spec011.bak")
            if backup_path.exists():
                console.print(
                    f"[yellow]Detected legacy spec 011 flat schema in "
                    f"{output_path}. Existing backup {backup_path.name} "
                    f"preserved; regenerating with spec 023 chunked "
                    f"schema...[/yellow]"
                )
            else:
                import shutil  # noqa: PLC0415 — boundary-only import

                shutil.copy2(output_path, backup_path)
                console.print(
                    f"[yellow]Detected legacy spec 011 flat schema in "
                    f"{output_path}. Backing up to {backup_path.name} and "
                    f"regenerating with spec 023 chunked schema...[/yellow]"
                )
            effective_force = True

    console.print(
        f"[bold]Embedding {department!r} transcripts → {output_path}[/bold]\n"
        f"  model: {model_name}"
    )

    embed_venv = isolated_venv.ensure_embed_venv()
    stdin_json = _json.dumps({
        "transcripts_dir": str(transcripts_dir),
        "output_path": str(output_path),
        "department": department,
        "model_name": model_name,
        "force": effective_force,
    })
    # Spec 022 FR-001 (ZB-1): NixOS glibc-2.42-61 + the torch wheel
    # shipped with [embed] hits a C10 ApproximateClock assert when the
    # Kineto profiler probes CLOCK_MONOTONIC_RAW. Disabling the CPU
    # backend prevents the probe before sentence-transformers imports
    # torch. `setdefault` preserves an operator override (e.g. "0" if
    # they want the original behaviour back for diagnosis).
    env_overrides = dict(os.environ)
    env_overrides.setdefault("KINETO_DISABLE_CPU_BACKEND", "1")
    try:
        report = isolated_venv.invoke_wrapper(
            venv_path=embed_venv,
            module="tube_scout.services.embed_subprocess_wrapper",
            stdin_json=stdin_json,
            timeout=isolated_venv.DEFAULT_EMBED_TIMEOUT_SECONDS,
            env=env_overrides,
        )
    except (ValueError, FileNotFoundError) as e:
        console.print(f"[red]Embedding build failed: {e}[/red]")
        raise typer.Exit(code=2) from e
    except (RuntimeError, TimeoutError) as e:
        console.print(f"[red]Embedding wrapper system fault: {e}[/red]")
        raise typer.Exit(code=2) from e

    if report["skipped"]:
        console.print(
            f"[yellow]Skipped — existing parquet already covers all "
            f"{report['total']} transcripts. Pass --force to regenerate.[/yellow]"
        )
    else:
        console.print(
            f"[green]Wrote {report['encoded']}/{report['total']} embeddings "
            f"to {output_path}[/green]"
        )


@content_app.command(name="compare")
def content_compare_command(
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias (등록된 alias, e.g. nursing).",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    year_from: int = typer.Option(
        ...,
        "--year-from",
        help="Source year for comparison.",
    ),
    year_to: int = typer.Option(
        ...,
        "--year-to",
        help="Target year for comparison.",
    ),
    project: str = typer.Option(
        "latest",
        "--project",
        help="Project path or 'latest'.",
    ),
    project_dir: str = typer.Option(
        "./projects",
        "--project-dir",
        help="Projects root directory.",
    ),
    course: str | None = typer.Option(
        None,
        "--course",
        help="Filter by course name.",
    ),
    professor: str | None = typer.Option(
        None,
        "--professor",
        help="Filter by professor name.",
    ),
    mode: str = typer.Option(
        "legacy",
        "--mode",
        help=(
            "Compare mode: 'legacy' (year-pair) "
            "or 'nc2' (delegates to scan --mode nc2)."
        ),
    ),
) -> None:
    """Compare matched video pairs across years using 5 indicators.

    Args:
        department: 학과 alias (canonical).
        channel: Deprecated alias for ``--department`` (removed in 0.7.0).
        year_from: Source year.
        year_to: Target year.
        project: Project path or 'latest'.
        project_dir: Projects root directory.
        course: Course name filter.
        professor: Professor name filter.
        mode: Compare mode ('legacy' or 'nc2').
    """
    alias = resolve_alias(department=department, channel=channel)
    if mode == "nc2":
        if not professor:
            console.print(
                "[red]Missing --professor for nC2 mode. "
                "Provide a professor ID registered with "
                "'tube-scout content professor map'.[/red]"
            )
            raise typer.Exit(code=1)
        _run_nc2_scan(
            project=project,
            project_dir=project_dir,
            professor_id=professor,
            resume=False,
        )
        return
    from tube_scout.services.content_comparator import (
        ContentComparator,
        match_comparison_pairs,
    )
    from tube_scout.services.fingerprint import FingerprintService

    channel_id = _resolve_channel_id(alias)
    mgr = resolve_project(project_dir, project, producer=is_producer("content"))
    db = _get_db(mgr.project_dir)

    # Load parsed titles for pair matching
    parsed_titles = _load_parsed_titles(mgr.analyze_dir, channel_id)
    if not parsed_titles:
        console.print(
            "[yellow]No parsed titles found. Run title parsing first.[/yellow]"
        )
        raise typer.Exit(code=2)

    # Optional filters
    if course:
        parsed_titles = [t for t in parsed_titles if t.get("course") == course]
    if professor:
        parsed_titles = [
            t for t in parsed_titles if professor in t.get("professor", [])
        ]

    pairs = match_comparison_pairs(parsed_titles, year_from=year_from, year_to=year_to)
    if not pairs:
        console.print(
            "[yellow]No comparison pairs found for the specified years.[/yellow]"
        )
        raise typer.Exit(code=2)

    console.print(
        f"[bold]Comparing {len(pairs)} pairs ({year_from} vs {year_to})...[/bold]"
    )

    # Load transcripts for text comparison
    transcripts = _load_transcripts(mgr.collect_dir, channel_id)
    fp_service = FingerprintService()

    # Build text map
    text_map: dict[str, str] = {}
    for vid, segs in transcripts.items():
        text_map[vid] = fp_service.extract_full_text(segs)

    # Build duration map from video metadata
    videos = _load_videos_meta(mgr.collect_dir, channel_id)
    dur_map = {v["video_id"]: v.get("duration_seconds", 0) for v in videos}

    comparator = ContentComparator(
        fingerprint_lookup=lambda vid: db.get_fingerprint(vid),
        text_lookup=lambda vid: text_map.get(vid),
        duration_lookup=lambda vid: dur_map.get(vid),
    )

    results_count = 0
    for pair in pairs:
        result = comparator.compare_pair(pair)
        try:
            db.insert_comparison(**{
                k: result[k]
                for k in [
                    "source_video_id",
                    "target_video_id",
                    "professor",
                    "course",
                    "week",
                    "session",
                    "year_from",
                    "year_to",
                    "i1_hash_match",
                    "i2_cosine_similarity",
                    "i3_change_rate",
                    "i4_new_term_count",
                    "i5_duration_diff_seconds",
                    "suspicion_score",
                    "grade",
                ]
            })
            results_count += 1
        except Exception as e:
            logger.warning(
                "Failed to store comparison %s<>%s: %s",
                pair["source_video_id"],
                pair["target_video_id"],
                e,
            )

    # Show summary
    table = Table(title="Comparison Summary")
    table.add_column("Grade", style="bold")
    table.add_column("Count", justify="right")

    all_results = db.list_comparisons()
    grade_counts: dict[str, int] = {}
    for r in all_results:
        g = r.get("grade", "unknown")
        grade_counts[g] = grade_counts.get(g, 0) + 1

    grade_styles = {
        "critical": "red",
        "high": "yellow",
        "moderate": "cyan",
        "normal": "green",
    }
    for grade_name in ("critical", "high", "moderate", "normal"):
        count = grade_counts.get(grade_name, 0)
        table.add_row(grade_name, str(count), style=grade_styles.get(grade_name))

    console.print(table)
    console.print(f"[green]Compared {results_count} pairs successfully.[/green]")


@content_app.command(name="quality")
def content_quality_command(
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias (등록된 alias, e.g. nursing).",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    project: str = typer.Option(
        "latest",
        "--project",
        help="Project path or 'latest'.",
    ),
    project_dir: str = typer.Option(
        "./projects",
        "--project-dir",
        help="Projects root directory.",
    ),
    year: int | None = typer.Option(
        None,
        "--year",
        help="Filter by academic year.",
    ),
    semester: int | None = typer.Option(
        None,
        "--semester",
        help="Filter by semester (1 or 2).",
    ),
) -> None:
    """Run quality checklist (Q-001~Q-005) on all videos with captions.

    Args:
        department: 학과 alias (canonical).
        channel: Deprecated alias for ``--department`` (removed in 0.7.0).
        project: Project path or 'latest'.
        project_dir: Projects root directory.
        year: Academic year filter.
        semester: Semester filter.
    """
    from tube_scout.services.quality_checker import QualityChecker

    alias = resolve_alias(department=department, channel=channel)
    channel_id = _resolve_channel_id(alias)
    mgr = resolve_project(project_dir, project, producer=is_producer("content"))
    db = _get_db(mgr.project_dir)

    transcripts = _load_transcripts(mgr.collect_dir, channel_id)
    videos = _load_videos_meta(mgr.collect_dir, channel_id)
    dur_map = {v["video_id"]: v.get("duration_seconds", 0) for v in videos}

    # Load parsed titles for course relevance
    parsed_titles = _load_parsed_titles(mgr.analyze_dir, channel_id)
    course_map = {t["video_id"]: t.get("course") for t in parsed_titles}

    if not transcripts and not videos:
        console.print("[yellow]No data found. Run collection first.[/yellow]")
        raise typer.Exit(code=1)

    checker = QualityChecker()
    processed = 0

    all_video_ids = set(list(transcripts.keys()) + [v["video_id"] for v in videos])
    count = len(all_video_ids)
    console.print(f"[bold]Running quality checks on {count} videos...[/bold]")

    for video_id in all_video_ids:
        segments = transcripts.get(video_id)
        duration = dur_map.get(video_id, 0)
        course_name = course_map.get(video_id)

        result = checker.run_all_checks(
            segments=segments,
            duration_seconds=duration,
            course_name=course_name,
        )

        db.upsert_quality_result(
            video_id=video_id,
            q001_voice_present=result.q001_voice_present,
            q002_min_duration=result.q002_min_duration,
            q003_course_relevance=result.q003_course_relevance,
            q004_silence_ratio=result.q004_silence_ratio,
            q005_speech_density=result.q005_speech_density,
            pass_count=result.pass_count,
        )
        processed += 1

    console.print(f"[green]Quality checks completed for {processed} videos.[/green]")


@content_app.command(name="review")
def content_review_command(
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias (등록된 alias, e.g. nursing).",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    project: str = typer.Option(
        "latest",
        "--project",
        help="Project path or 'latest'.",
    ),
    project_dir: str = typer.Option(
        "./projects",
        "--project-dir",
        help="Projects root directory.",
    ),
    status: str | None = typer.Option(
        None,
        "--status",
        help=(
            "Filter by review status (UNREVIEWED, CONFIRMED_DUPLICATE, FALSE_POSITIVE)."
        ),
    ),
    grade: str | None = typer.Option(
        None,
        "--grade",
        help="Filter by grade (critical, high, moderate, normal).",
    ),
    mark: str | None = typer.Option(
        None,
        "--mark",
        help="Mark comparison: '<id> <CONFIRMED_DUPLICATE|FALSE_POSITIVE>'.",
    ),
    pattern: str | None = typer.Option(
        None,
        "--pattern",
        help="Filter by reuse pattern (WHOLE_DUPLICATE, SCATTERED_DUPLICATE, etc.).",
    ),
    professor: str | None = typer.Option(
        None,
        "--professor",
        help="Filter by professor identifier.",
    ),
) -> None:
    """View and update review status for comparison results.

    Args:
        department: 학과 alias (canonical).
        channel: Deprecated alias for ``--department`` (removed in 0.7.0).
        project: Project path or 'latest'.
        project_dir: Projects root directory.
        status: Review status filter.
        grade: Grade filter.
        mark: Mark comparison with new status (uses advisory lock).
        pattern: Reuse pattern filter.
        professor: Professor identifier filter.
    """
    from tube_scout.services.advisory_lock import (
        ConcurrentWriteRejected,
        layer_d_write_lock,
    )

    # Resolve the --department/--channel pair for FR-001/FR-002/FR-005 parity.
    # The resolved alias is not consumed by the review body (review filters
    # by comparison_id / status / professor, not by department), but
    # resolve_alias still enforces the conflict + deprecation contract.
    _ = resolve_alias(department=department, channel=channel)

    mgr = resolve_project(project_dir, project, producer=is_producer("content"))
    db = _get_db(mgr.project_dir)
    db_path = mgr.project_dir / "02_analyze" / "content" / "content_reuse.db"

    # Mark mode — advisory lock required (FR-033)
    if mark:
        parts = mark.split(maxsplit=1)
        if len(parts) != 2:
            console.print(
                "[red]--mark format: '<comparison_id> "
                "<CONFIRMED_DUPLICATE|FALSE_POSITIVE>'[/red]"
            )
            raise typer.Exit(code=1)

        try:
            comp_id = int(parts[0])
        except ValueError:
            console.print(f"[red]Invalid comparison ID: {parts[0]}[/red]")
            raise typer.Exit(code=1)

        new_status = parts[1].upper()
        if new_status not in ("CONFIRMED_DUPLICATE", "FALSE_POSITIVE"):
            console.print(
                f"[red]Invalid status: {new_status}. "
                "Use CONFIRMED_DUPLICATE or FALSE_POSITIVE.[/red]"
            )
            raise typer.Exit(code=1)

        try:
            from datetime import UTC
            from datetime import datetime as _dt

            now = _dt.now(UTC).isoformat()
            with layer_d_write_lock(db_path) as lock_conn:
                cur = lock_conn.execute(
                    "UPDATE comparison_results SET review_status = ?, "
                    "reviewed_at = ?, reviewed_by = ? WHERE id = ?",
                    (new_status, now, "cli", comp_id),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"Comparison ID {comp_id} not found")
            console.print(
                f"[green]Comparison {comp_id} marked as {new_status}.[/green]"
            )
        except ConcurrentWriteRejected as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=3)
        except ValueError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(code=1)
        return

    # List mode
    results = db.list_comparisons(
        review_status=status,
        grade=grade,
        order_by_suspicion=True,
    )

    # Apply pattern and professor filters post-query
    if pattern is not None:
        results = [r for r in results if r.get("reuse_pattern") == pattern]
    if professor is not None:
        results = [
            r
            for r in results
            if r.get("professor") == professor or r.get("professor_id") == professor
        ]

    if not results:
        console.print("[yellow]No comparison results found.[/yellow]")
        raise typer.Exit(code=2)

    table = Table(title="Content Review")
    table.add_column("ID", justify="right")
    table.add_column("Professor")
    table.add_column("Course")
    table.add_column("W/S")
    table.add_column("Years")
    table.add_column("Score", justify="right")
    table.add_column("Grade")
    table.add_column("Status")

    grade_styles = {
        "critical": "red",
        "high": "yellow",
        "moderate": "cyan",
        "normal": "green",
    }

    for r in results:
        g = r.get("grade", "")
        table.add_row(
            str(r["id"]),
            r.get("professor", ""),
            r.get("course", ""),
            f"W{r.get('week', '?')}/S{r.get('session', '?')}",
            f"{r.get('year_from', '?')}->{r.get('year_to', '?')}",
            f"{r.get('suspicion_score', 0):.1f}",
            g,
            r.get("review_status", ""),
            style=grade_styles.get(g, ""),
        )

    console.print(table)
    console.print(
        f"[dim]Total: {len(results)} results. "
        "Use --mark '<id> <status>' to update.[/dim]"
    )


@content_app.command(name="scan")
def content_scan_command(
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias (등록된 alias, e.g. nursing).",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    year_from: int = typer.Option(
        ...,
        "--year-from",
        help="Source year.",
    ),
    year_to: int = typer.Option(
        ...,
        "--year-to",
        help="Target year.",
    ),
    project: str = typer.Option(
        "latest",
        "--project",
        help="Project path or 'latest'.",
    ),
    project_dir: str = typer.Option(
        "./projects",
        "--project-dir",
        help="Projects root directory.",
    ),
    force_refresh: bool = typer.Option(
        False,
        "--force-refresh",
        help="Force re-processing of all stages.",
    ),
    mode: str = typer.Option(
        "legacy",
        "--mode",
        help=(
            "Scan mode: 'legacy' (spec 007 year-pair) "
            "or 'nc2' (spec 011 nC2 professor pool)."
        ),
    ),
    professor: str | None = typer.Option(
        None,
        "--professor",
        help="Professor ID (required for --mode nc2).",
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        help="Resume an interrupted nC2 run from the last checkpoint.",
    ),
) -> None:
    """Run full pipeline: fingerprint -> compare -> quality.

    In 'nc2' mode, runs the nC2 professor-pool matching pipeline instead
    of the legacy year-pair compare stage.

    Args:
        department: 학과 alias (canonical).
        channel: Deprecated alias for ``--department`` (removed in 0.7.0).
        year_from: Source year.
        year_to: Target year.
        project: Project path or 'latest'.
        project_dir: Projects root directory.
        force_refresh: Force re-processing.
        mode: Scan mode ('legacy' or 'nc2').
        professor: Professor ID (required for nc2 mode).
        resume: Resume from last checkpoint (nc2 mode only).
    """
    alias = resolve_alias(department=department, channel=channel)
    if mode == "nc2":
        if not professor:
            console.print(
                "[red]Missing --professor for nC2 mode. "
                "Provide a professor ID registered with "
                "'tube-scout content professor map'.[/red]"
            )
            raise typer.Exit(code=1)
        _run_nc2_scan(
            project=project,
            project_dir=project_dir,
            professor_id=professor,
            resume=resume,
        )
        return

    console.print("[bold]Running content scan pipeline...[/bold]\n")

    # Stage 1: Fingerprint
    console.print("[bold cyan]Stage 1/3: Fingerprint[/bold cyan]")
    from tube_scout.cli.errors import UserFacingError, render_error

    def _run_stage(stage_num: int, stage_name: str, fn) -> None:  # type: ignore[no-untyped-def]
        """Run a content-scan sub-stage; raise actionable error on failure.

        idea6 ADR-IDEA6-008 / FR-IDEA6-010 / SILENT-1..3 fix.
        Sub-stages with SystemExit code != 0 propagate via
        UserFacingError so the master content-scan pipeline aborts
        rather than printing "Content scan pipeline complete" with a
        broken intermediate artifact.
        """
        try:
            fn()
        except SystemExit as exc:
            code = getattr(exc, "code", 0)
            if code:
                err = UserFacingError(
                    message=(
                        f"Content-scan stage {stage_num}/3 '{stage_name}' "
                        f"failed (exit_code={code}). Subsequent stages "
                        "were not run."
                    ),
                    next_command=(
                        f"Run the failing sub-command in isolation: "
                        f"tube-scout content {stage_name.lower()} "
                        f"--department {alias}"
                    ),
                )
                render_error(err)
                raise err

    _run_stage(
        1,
        "Fingerprint",
        lambda: content_fingerprint_command(
            department=alias,
            channel=None,
            project=project,
            project_dir=project_dir,
            year=None,
            semester=None,
            force_refresh=force_refresh,
        ),
    )

    # Stage 2: Compare
    console.print("\n[bold cyan]Stage 2/3: Compare[/bold cyan]")
    _run_stage(
        2,
        "Compare",
        lambda: content_compare_command(
            department=alias,
            channel=None,
            year_from=year_from,
            year_to=year_to,
            project=project,
            project_dir=project_dir,
            course=None,
            professor=None,
            mode="legacy",
        ),
    )

    # Stage 3: Quality
    console.print("\n[bold cyan]Stage 3/3: Quality[/bold cyan]")
    _run_stage(
        3,
        "Quality",
        lambda: content_quality_command(
            department=alias,
            channel=None,
            project=project,
            project_dir=project_dir,
            year=None,
            semester=None,
        ),
    )

    console.print("\n[bold green]Content scan pipeline complete.[/bold green]")


def _run_nc2_scan(
    project: str, project_dir: str, professor_id: str, resume: bool
) -> None:
    """Execute the nC2 professor-pool matching pipeline.

    INTEGRATION: time_axis_indicators + compute_suspicion_score + insert_match_spans
    + layer_defense.apply_layers + pattern_classifier.classify_reuse_pattern
    + filter_pair_whitelisted 호출됨
    (orchestrator: cli/content.py, task: T039+T050+T051).

    Args:
        project: Project path or 'latest'.
        project_dir: Projects root directory.
        professor_id: Professor identifier.
        resume: If True, resume from last in-progress checkpoint run.
    """
    import json
    import sqlite3
    from datetime import UTC, datetime

    from tube_scout.models.content import ComparisonResult
    from tube_scout.models.reuse_v2 import CandidatePair
    from tube_scout.services.content_comparator import compute_suspicion_score
    from tube_scout.services.layer_defense import apply_layers, filter_pair_whitelisted
    from tube_scout.services.nc2_matcher import generate_nc2_pairs
    from tube_scout.services.pair_checkpoint import (
        finalize_run,
        iterate_unfinished_pairs,
        mark_pair_done,
        resume_run,
        start_run,
    )
    from tube_scout.services.pattern_classifier import classify_reuse_pattern
    from tube_scout.services.policy_loader import load_policy
    from tube_scout.services.professor_resolver import resolve_caption_pool
    from tube_scout.services.time_axis_indicators import compute_time_axis
    from tube_scout.storage.content_db import insert_match_spans

    mgr = resolve_project(project_dir, project, producer=is_producer("content"))
    db_path = _ensure_v2_schema(mgr.project_dir)
    policy = load_policy(mgr.project_dir)
    captions_dir = mgr.collect_dir

    run_id: str | None = None
    if resume:
        run_id = resume_run(professor_id, "M-nC2", db_path)
        if run_id:
            console.print(
                f"[bold]Resuming nC2 run {run_id} "
                f"for professor '{professor_id}'...[/bold]"
            )

    whitelisted_count = 0
    if not run_id:
        candidates = generate_nc2_pairs(
            professor_id=professor_id,
            db_path=db_path,
            captions_dir=captions_dir,
            cosine_cull_threshold=policy.matching_cosine_cull,
        )
        # T051: Layer D pair-whitelist pre-filter
        pre_filter_count = len(candidates)
        candidates = filter_pair_whitelisted(candidates, db_path)
        whitelisted_count = pre_filter_count - len(candidates)

        run_id = start_run(
            professor_id=professor_id,
            matching_mode="M-nC2",
            pair_count_total=len(candidates),
            db_path=db_path,
        )
        console.print(
            f"[bold]Starting nC2 run {run_id} — {len(candidates)} pairs "
            f"for professor '{professor_id}'.[/bold]"
        )
        if whitelisted_count > 0:
            console.print(
                f"[dim]excluded by Layer D pair-whitelist: {whitelisted_count}[/dim]"
            )

    pool = resolve_caption_pool(professor_id, db_path)

    def now_fn():
        return datetime.now(UTC).isoformat()

    conn = sqlite3.connect(str(db_path))
    processed = 0
    try:
        for pair_ref in iterate_unfinished_pairs(pool, "M-nC2", db_path):
            # ① Load caption segments for both videos
            segs_a: list[dict] = []
            segs_b: list[dict] = []
            for vid, target_list in [
                (pair_ref.source_video_id, segs_a),
                (pair_ref.target_video_id, segs_b),
            ]:
                caption_path = captions_dir / f"{vid}.json"
                if caption_path.exists():
                    data = json.loads(caption_path.read_text(encoding="utf-8"))
                    target_list.extend(data.get("segments", []))

            # ② Compute time-axis indicators (I-6/I-7/I-8) if captions available
            i6: float | None = None
            i7: float | None = None
            i8: float | None = None
            spans: list = []
            if segs_a and segs_b:
                cp = CandidatePair(
                    source_video_id=pair_ref.source_video_id,
                    target_video_id=pair_ref.target_video_id,
                    cosine=0.0,
                    professor_id=professor_id,
                )
                ta = compute_time_axis(cp, segs_a, segs_b)
                i6 = ta.i6_longest_contiguous_seconds
                i7 = ta.i7_distribution_dispersion
                i8 = ta.i8_position_diversity
                spans = list(ta.spans)

            # ③ Compute initial 8-indicator composite score
            score, grade = compute_suspicion_score(
                i1_hash_match=False,
                i2_cosine_similarity=0.0,
                i3_change_rate=1.0,
                i4_new_term_count=0,
                i5_duration_diff_seconds=0.0,
                i6_longest_contiguous_seconds=i6,
                i7_distribution_dispersion=i7,
                i8_position_diversity=i8,
                policy=policy,
            )

            # Build a ComparisonResult for layer_defense + pattern_classifier
            cr = ComparisonResult(
                source_video_id=pair_ref.source_video_id,
                target_video_id=pair_ref.target_video_id,
                professor=professor_id,
                course="",
                week=0,
                session=0,
                year_from=0,
                year_to=0,
                matching_mode="M-nC2",
                professor_id=professor_id,
                i6_longest_contiguous_seconds=i6,
                i7_distribution_dispersion=i7,
                i8_position_diversity=i8,
                suspicion_score=score,
                grade=grade,
            )

            # T050: Apply 4-layer defense A→B→D-phrase→C
            cr, spans = apply_layers(cr, spans, professor_id, db_path, policy)

            # Layer A excluded → skip DB persistence
            if any(
                la.layer == "A" and la.action == "excluded"
                for la in cr.layer_attribution
            ):
                mark_pair_done(run_id, db_path)
                continue

            # Recompute score+grade after Layer B/D subtraction (updated i6)
            updated_i6 = (
                max((s.length_seconds for s in spans), default=0.0) if spans else i6
            )
            score, grade = compute_suspicion_score(
                i1_hash_match=False,
                i2_cosine_similarity=0.0,
                i3_change_rate=1.0,
                i4_new_term_count=0,
                i5_duration_diff_seconds=0.0,
                i6_longest_contiguous_seconds=updated_i6,
                i7_distribution_dispersion=i7,
                i8_position_diversity=i8,
                policy=policy,
            )
            # Layer C may have already demoted grade
            if cr.grade is not None:
                grade = cr.grade

            # 4-pattern classification (same_week=False for nc2 cross-year pairs)
            reuse_pattern: str | None = None
            if i6 is not None and i6 > 0.0:
                try:
                    pattern_label = classify_reuse_pattern(
                        cr, (2400.0, 2400.0), same_week=False, policy=policy
                    )
                    reuse_pattern = pattern_label.value
                except (ValueError, ZeroDivisionError):
                    reuse_pattern = None

            import json as _json

            layer_attr_json = _json.dumps([
                {"layer": la.layer, "action": la.action, "reason": la.reason}
                for la in cr.layer_attribution
            ])

            cursor = conn.execute(
                "INSERT OR IGNORE INTO comparison_results "
                "(source_video_id, target_video_id, matching_mode, professor_id, "
                "i6_longest_contiguous_seconds, i7_distribution_dispersion, "
                "i8_position_diversity, suspicion_score, grade, reuse_pattern, "
                "layer_attribution, created_at) "
                "VALUES (?, ?, 'M-nC2', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pair_ref.source_video_id,
                    pair_ref.target_video_id,
                    professor_id,
                    i6,
                    i7,
                    i8,
                    score,
                    grade,
                    reuse_pattern,
                    layer_attr_json,
                    now_fn(),
                ),
            )
            conn.commit()

            # ④ Persist match_spans using lastrowid
            comparison_id = cursor.lastrowid
            if comparison_id and comparison_id > 0 and spans:
                insert_match_spans(comparison_id, spans, db_path)

            mark_pair_done(run_id, db_path)
            processed += 1
    finally:
        conn.close()

    finalize_run(run_id, db_path, "completed")
    console.print(f"[green]nC2 scan complete: {processed} pairs processed.[/green]")


# ---------------------------------------------------------------------------
# spec 011 placeholder commands — professor group
# ---------------------------------------------------------------------------


@professor_app.command("map")
def professor_map(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    professor_id: str = typer.Option(
        ..., "--professor-id", help="Professor identifier."
    ),
    display_name: str = typer.Option(
        ..., "--display-name", help="Human-readable name."
    ),
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias (등록된 alias, e.g. nursing).",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    author: str = typer.Option(
        ..., "--author", help="Author marker or __channel_owner__."
    ),
    note: str | None = typer.Option(None, "--note", help="Optional notes."),
) -> None:
    """Register or extend a professor pool mapping.

    Args:
        project: Project directory.
        professor_id: Professor identifier.
        display_name: Human-readable name.
        department: 학과 alias (canonical).
        channel: Deprecated alias for ``--department`` (removed in 0.7.0).
        author: Author marker.
        note: Optional notes.
    """
    from tube_scout.services.professor_resolver import map_professor

    alias = resolve_alias(department=department, channel=channel)
    db_path = _ensure_v2_schema(project)
    try:
        mapping = map_professor(
            professor_id=professor_id,
            display_name=display_name,
            channel_alias=alias,
            author_marker=author,
            db_path=db_path,
            registered_by="cli",
            note=note,
        )
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(code=1)
    console.print(
        f"[green]Mapped professor '{mapping.professor_id}' "
        f"({mapping.display_name}) -> channel '{mapping.channel_alias}'.[/green]"
    )


@professor_app.command("list")
def professor_list(
    project: Path = typer.Option(..., "--project", help="Project directory."),
) -> None:
    """List all registered professor mappings.

    Args:
        project: Project directory.
    """
    from tube_scout.services.professor_resolver import list_professors

    db_path = _ensure_v2_schema(project)
    mappings = list_professors(db_path)
    if not mappings:
        console.print("[yellow]No professor mappings registered.[/yellow]")
        return

    for m in mappings:
        console.print(
            f"{m.professor_id}  {m.display_name}  {m.channel_alias}  "
            f"{m.author_marker}  {m.registered_by}"
        )


@professor_app.command("show")
def professor_show(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    professor_id: str = typer.Option(
        ..., "--professor-id", help="Professor identifier."
    ),
) -> None:
    """Show a single professor's mappings.

    Args:
        project: Project directory.
        professor_id: Professor identifier.

    Raises:
        NotImplementedError: Always — pending US1 implementation.
    """
    _ensure_v2_schema(project)
    raise NotImplementedError(
        "tube-scout content professor show is not yet implemented. "
        "Pending US1 implementation (T034). "
        "See specs/011-reuse-fullstack-subtitle/contracts/cli_content.md §5."
    )


@professor_app.command("unmap")
def professor_unmap(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    professor_id: str = typer.Option(
        ..., "--professor-id", help="Professor identifier."
    ),
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias to remove (등록된 alias, e.g. nursing).",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    author: str = typer.Option(..., "--author", help="Author marker of the row."),
) -> None:
    """Remove a professor pool membership row.

    Args:
        project: Project directory.
        professor_id: Professor identifier.
        department: 학과 alias (canonical).
        channel: Deprecated alias for ``--department`` (removed in 0.7.0).
        author: Author marker.
    """
    from tube_scout.services.professor_resolver import unmap_professor

    alias = resolve_alias(department=department, channel=channel)
    db_path = _ensure_v2_schema(project)
    removed = unmap_professor(
        professor_id=professor_id,
        channel_alias=alias,
        author_marker=author,
        db_path=db_path,
    )
    if removed:
        console.print(
            f"[green]Unmapped professor '{professor_id}' from channel '{alias}' "
            f"(author: {author}).[/green]"
        )
    else:
        console.print(
            f"[yellow]No membership row found for professor '{professor_id}' "
            f"on channel '{alias}' (author: {author}).[/yellow]"
        )


# ---------------------------------------------------------------------------
# spec 011 placeholder commands — baseline group
# ---------------------------------------------------------------------------


@baseline_app.command("bootstrap")
def baseline_bootstrap(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    professor: str = typer.Option(..., "--professor", help="Professor identifier."),
    earliest_n: int = typer.Option(
        5, "--earliest-n", help="Number of earliest videos."
    ),
    min_occurrences: int = typer.Option(
        3, "--min-occurrences", help="Minimum video occurrences."
    ),
) -> None:
    """Seed baseline corpus from earliest N videos.

    Args:
        project: Project directory.
        professor: Professor identifier.
        earliest_n: Number of earliest videos to use.
        min_occurrences: Minimum occurrences threshold.
    """
    from tube_scout.services.baseline_corpus import bootstrap_baseline

    db_path = _ensure_v2_schema(project)
    captions_dir = project / "01_collect" / "transcripts"
    if not captions_dir.exists():
        console.print(
            f"[red]Captions directory not found: {captions_dir}. "
            "Run 'tube-scout collect transcripts' first.[/red]"
        )
        raise typer.Exit(code=2)

    report = bootstrap_baseline(
        professor_id=professor,
        db_path=db_path,
        captions_dir=captions_dir,
        earliest_n=earliest_n,
        min_occurrences=min_occurrences,
        registered_by="admin",
    )
    console.print(
        f"[green]Bootstrap complete for professor '{professor}': "
        f"{report.phrases_added} phrases added, "
        f"{report.phrases_skipped} skipped.[/green]"
    )
    if report.sample_phrases:
        console.print("[dim]Sample phrases:[/dim]")
        for phrase in report.sample_phrases:
            console.print(f"  {phrase}")


@baseline_app.command("add")
def baseline_add(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    professor: str = typer.Option(..., "--professor", help="Professor identifier."),
    phrase: str = typer.Option(..., "--phrase", help="Phrase text to add."),
    source_video: list[str] = typer.Option(
        [], "--source-video", help="Source video IDs."
    ),
    reason: str | None = typer.Option(None, "--reason", help="Reason for addition."),
) -> None:
    """Add a single phrase to a professor's baseline corpus.

    Args:
        project: Project directory.
        professor: Professor identifier.
        phrase: Phrase text.
        source_video: Source video IDs.
        reason: Reason for addition.
    """
    from tube_scout.services.baseline_corpus import add_baseline_phrase

    db_path = _ensure_v2_schema(project)
    try:
        result = add_baseline_phrase(
            professor_id=professor,
            phrase_raw=phrase,
            db_path=db_path,
            source_video_ids=list(source_video) if source_video else None,
            registered_by="admin",
        )
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(code=1)

    console.print(
        f"[green]Added phrase for professor '{professor}': {result.phrase_raw!r} "
        f"(occurrences: {result.occurrences})[/green]"
    )


@baseline_app.command("list")
def baseline_list(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    professor: str | None = typer.Option(
        None, "--professor", help="Professor identifier filter."
    ),
) -> None:
    """List baseline corpus phrases.

    Args:
        project: Project directory.
        professor: Optional professor filter.
    """
    from tube_scout.services.baseline_corpus import list_baseline

    db_path = _ensure_v2_schema(project)
    phrases = list_baseline(professor, db_path)
    if not phrases:
        console.print("[yellow]No baseline phrases found.[/yellow]")
        return

    for p in phrases:
        console.print(
            f"{p.professor_id}  {p.phrase_raw!r}  "
            f"occurrences={p.occurrences}  seeded={p.seeded}"
        )


@baseline_app.command("remove")
def baseline_remove(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    professor: str = typer.Option(..., "--professor", help="Professor identifier."),
    phrase: str = typer.Option(..., "--phrase", help="Phrase text to remove."),
) -> None:
    """Remove a phrase from a professor's baseline corpus.

    Args:
        project: Project directory.
        professor: Professor identifier.
        phrase: Phrase text to remove.
    """
    from tube_scout.services.baseline_corpus import remove_baseline_phrase

    db_path = _ensure_v2_schema(project)
    removed = remove_baseline_phrase(
        professor_id=professor,
        phrase_raw=phrase,
        db_path=db_path,
    )

    if removed:
        console.print(
            f"[green]Removed phrase from professor '{professor}': {phrase!r}[/green]"
        )
    else:
        console.print(
            f"[yellow]Phrase not found in baseline corpus "
            f"for professor '{professor}': {phrase!r}[/yellow]"
        )


# ---------------------------------------------------------------------------
# spec 011 whitelist commands (T059)
# ---------------------------------------------------------------------------


@whitelist_app.command("add-pair")
def whitelist_add_pair(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    source_video_id: str = typer.Option(
        ..., "--source-video-id", help="Source video ID."
    ),
    target_video_id: str = typer.Option(
        ..., "--target-video-id", help="Target video ID."
    ),
    reason: str = typer.Option(..., "--reason", help="Reason for whitelisting."),
    registered_by: str = typer.Option(
        "cli", "--registered-by", help="Admin identifier."
    ),
) -> None:
    """Whitelist a comparison pair (mark as FALSE_POSITIVE).

    Args:
        project: Project directory.
        source_video_id: Source video identifier.
        target_video_id: Target video identifier.
        reason: Reason text.
        registered_by: Admin identifier.
    """
    from tube_scout.services.advisory_lock import (
        ConcurrentWriteRejected,
        layer_d_write_lock,
    )
    from tube_scout.services.phrase_whitelist import add_pair_whitelist

    db_path = _ensure_v2_schema(project)
    try:
        with layer_d_write_lock(db_path) as lock_conn:
            affected_id = add_pair_whitelist(
                source_video_id=source_video_id,
                target_video_id=target_video_id,
                reason=reason,
                db_path=db_path,
                registered_by=registered_by,
                _conn=lock_conn,
            )
        console.print(f"[green]Pair whitelisted (comparison id={affected_id}).[/green]")
    except ConcurrentWriteRejected as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=3)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@whitelist_app.command("add-phrase")
def whitelist_add_phrase(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    professor: str = typer.Option(..., "--professor", help="Professor identifier."),
    phrase: str = typer.Option(..., "--phrase", help="Phrase text."),
    reason: str = typer.Option(..., "--reason", help="Reason for whitelisting."),
    registered_by: str = typer.Option(
        "cli", "--registered-by", help="Admin identifier."
    ),
) -> None:
    """Add a phrase to the per-professor whitelist.

    Args:
        project: Project directory.
        professor: Professor identifier.
        phrase: Phrase text.
        reason: Reason text.
        registered_by: Admin identifier.
    """
    from tube_scout.services.advisory_lock import (
        ConcurrentWriteRejected,
        layer_d_write_lock,
    )
    from tube_scout.services.phrase_whitelist import add_phrase_whitelist

    db_path = _ensure_v2_schema(project)
    try:
        with layer_d_write_lock(db_path) as lock_conn:
            entry = add_phrase_whitelist(
                professor_id=professor,
                phrase_raw=phrase,
                reason=reason,
                db_path=db_path,
                registered_by=registered_by,
                _conn=lock_conn,
            )
        console.print(f"[green]Phrase whitelisted for {entry.professor_id}.[/green]")
    except ConcurrentWriteRejected as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=3)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@whitelist_app.command("list")
def whitelist_list(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    professor: str | None = typer.Option(
        None, "--professor", help="Professor identifier filter."
    ),
    kind: str | None = typer.Option(
        None, "--kind", help="Filter by kind: pair or phrase."
    ),
) -> None:
    """List whitelist entries.

    Args:
        project: Project directory.
        professor: Optional professor filter.
        kind: Optional kind filter (pair|phrase).
    """
    from tube_scout.services.phrase_whitelist import list_whitelist

    db_path = _ensure_v2_schema(project)
    view = list_whitelist(db_path, professor_id=professor, kind=kind)

    if not view.pair_entries and not view.phrase_entries:
        console.print("[yellow]No whitelist entries found.[/yellow]")
        return

    if view.pair_entries:
        table = Table(title="Pair Whitelist")
        table.add_column("Source Video")
        table.add_column("Target Video")
        table.add_column("Reason")
        table.add_column("Admin")
        table.add_column("Registered At")
        for e in view.pair_entries:
            table.add_row(
                e.source_video_id,
                e.target_video_id,
                e.reason,
                e.admin,
                e.registered_at.isoformat(),
            )
        console.print(table)

    if view.phrase_entries:
        table = Table(title="Phrase Whitelist")
        table.add_column("Professor")
        table.add_column("Phrase")
        table.add_column("Reason")
        table.add_column("Admin")
        table.add_column("Registered At")
        for e in view.phrase_entries:
            table.add_row(
                e.professor_id,
                e.phrase_raw,
                e.reason,
                e.admin,
                e.registered_at.isoformat(),
            )
        console.print(table)


@whitelist_app.command("export")
def whitelist_export(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    fmt: str = typer.Option(
        ..., "--fmt", help="Export format: csv, xlsx, or markdown."
    ),
    output: Path = typer.Option(..., "--output", help="Output file path."),
) -> None:
    """Export whitelist to CSV, XLSX, or Markdown.

    Args:
        project: Project directory.
        fmt: Export format (csv|xlsx|markdown).
        output: Output file path.
    """
    from tube_scout.services.phrase_whitelist import export_whitelist

    db_path = _ensure_v2_schema(project)
    try:
        result_path = export_whitelist(db_path, fmt=fmt, output_path=output)
        console.print(f"[green]Whitelist exported to {result_path}.[/green]")
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@whitelist_app.command("remove")
def whitelist_remove(
    project: Path = typer.Option(..., "--project", help="Project directory."),
    kind: str = typer.Option(..., "--kind", help="Entry kind: pair or phrase."),
    id: int = typer.Option(..., "--id", help="Entry ID to remove."),
) -> None:
    """Remove a whitelist entry by kind and ID.

    Args:
        project: Project directory.
        kind: Entry kind (pair|phrase).
        id: Entry ID.
    """
    from tube_scout.services.advisory_lock import (
        ConcurrentWriteRejected,
        layer_d_write_lock,
    )
    from tube_scout.services.phrase_whitelist import remove_whitelist

    db_path = _ensure_v2_schema(project)
    try:
        with layer_d_write_lock(db_path) as lock_conn:
            removed = remove_whitelist(db_path, kind=kind, entry_id=id, _conn=lock_conn)
        if removed:
            console.print(f"[green]Whitelist entry {id} ({kind}) removed.[/green]")
        else:
            console.print(
                f"[yellow]No whitelist entry found with id={id} kind={kind}.[/yellow]"
            )
            raise typer.Exit(code=1)
    except ConcurrentWriteRejected as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=3)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# spec 011 placeholder commands — policy group
# ---------------------------------------------------------------------------


@policy_app.command("show")
def policy_show(
    project: Path = typer.Option(..., "--project", help="Project directory."),
) -> None:
    """Display the current policy.yaml contents (or default if not found).

    Args:
        project: Project directory.
    """
    import yaml

    from tube_scout.models.reuse_v2 import PolicyConfig

    _ensure_v2_schema(project)
    policy_path = project / "02_analyze" / "content" / "policy.yaml"
    if policy_path.exists():
        typer.echo(policy_path.read_text(encoding="utf-8"))
    else:
        defaults = PolicyConfig()
        output = yaml.safe_dump(
            {
                "layer_a_min_seconds": defaults.layer_a_min_seconds,
                "layer_c_evolution_band": list(defaults.layer_c_evolution_band),
                "matching_cosine_cull": defaults.matching_cosine_cull,
                "pattern_whole_threshold_ratio": defaults.pattern_whole_threshold_ratio,
                "composite_weights": defaults.composite_weights,
            },
            default_flow_style=False,
            allow_unicode=True,
        )
        typer.echo(output)


@policy_app.command("validate")
def policy_validate(
    project: Path = typer.Option(..., "--project", help="Project directory."),
) -> None:
    """Validate policy.yaml against spec 011 schema rules.

    Args:
        project: Project directory.
    """
    from tube_scout.services.policy_loader import load_policy

    _ensure_v2_schema(project)
    try:
        policy = load_policy(project)
        weight_sum = sum(policy.composite_weights.values())
        typer.echo(
            f"Policy OK. composite_weights sum={weight_sum:.3f}, "
            f"layer_a_min_seconds={policy.layer_a_min_seconds}, "
            f"layer_c_evolution_band={list(policy.layer_c_evolution_band)}, "
            f"all bands within [0,1]."
        )
    except FileNotFoundError:
        typer.echo(
            f"Policy file not found at "
            f"{project / '02_analyze' / 'content' / 'policy.yaml'}. "
            "Create from template: 'tube-scout content policy show > policy.yaml'.",
            err=True,
        )
        raise typer.Exit(code=4)
    except (ValueError, Exception) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=4)
