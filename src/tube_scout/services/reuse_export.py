"""Spec 024 Stream W operator-facing export service.

Materialises the v9 export VIEWs (``v_video_analysis_export`` +
``v_pair_analysis_export``) plus a per-run metadata sheet into either
a 3-sheet XLSX workbook or a single-sheet CSV. The auto-export hook
attached to ``reuse analyze`` always lands on the XLSX path so the
operator can open the workbook adjacent to the HTML report.

Contracts:
* contracts/reuse_export_cli.md — sheet inventory + exit codes.
* data-model.md §1.3 / §1.4 — VIEW column lists.
* data-model.md §2.1 — policy snapshot payload.

All heavy imports (openpyxl, polars) are function-local so the main
``.venv`` invariant §5 in ``CLAUDE.md`` stays intact — the export
path only touches openpyxl when called.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Literal

from tube_scout.storage.file_modes import restrict_file_mode

__all__ = [
    "ExportError",
    "MissingDatabaseError",
    "MissingRunError",
    "export_to_csv",
    "export_to_xlsx",
]


# Python-aggregated Section B columns appended after the view columns
# in the Video sheet. They are *not* part of the SQL VIEW (the VIEW
# only exposes paths); the export service stat()s the files + parses
# the JSON to populate them.
_SECTION_B_COLUMNS: tuple[str, ...] = (
    "caption_file_size_bytes",
    "caption_extracted_at",
    "caption_segment_count",
    "caption_total_chars",
    "embedding_chunk_count",
    "embedding_vector_dim",
)


class ExportError(Exception):
    """Base class for export-time boundary failures."""


class MissingDatabaseError(ExportError):
    """Raised when the department's content_reuse.db is absent."""


class MissingRunError(ExportError):
    """Raised when no ``reuse_runs`` row exists (or the supplied id is unknown)."""


# ---------------------------------------------------------------------------
# Path resolution helpers
# ---------------------------------------------------------------------------


def _resolve_db_path(department: str, db_path: Path | None) -> Path:
    """Resolve the SQLite path either from the override or the canonical layout.

    Args:
        department: Department alias (e.g. ``nursing``).
        db_path: Optional override (test fixtures). When ``None`` the
            canonical ``data/<dept>/02_analyze/content/content_reuse.db``
            location is used.

    Returns:
        Absolute path to the SQLite database.

    Raises:
        MissingDatabaseError: Database file does not exist.
    """
    if db_path is not None:
        resolved = Path(db_path)
    else:
        resolved = (
            Path("data")
            / department
            / "02_analyze"
            / "content"
            / "content_reuse.db"
        )
    if not resolved.exists():
        raise MissingDatabaseError(
            f"content_reuse.db not found at {resolved}; "
            f"run `tube-scout reuse analyze --department {department}` first."
        )
    return resolved


def _resolve_dept_dir(department: str, db_path: Path) -> Path:
    """Derive the department root from the resolved SQLite path.

    The canonical layout puts ``content_reuse.db`` at
    ``<dept>/02_analyze/content/`` — two ``parent`` hops up the tree
    lands on the department root.
    """
    return db_path.parent.parent.parent


def _latest_run_id(conn: sqlite3.Connection, department: str) -> str | None:
    """Return the most-recent ``run_id`` for ``department`` or ``None``."""
    row = conn.execute(
        "SELECT run_id FROM reuse_runs WHERE department = ? "
        "ORDER BY started_at DESC LIMIT 1",
        (department,),
    ).fetchone()
    return row[0] if row is not None else None


# ---------------------------------------------------------------------------
# Row builders
# ---------------------------------------------------------------------------


def _view_column_names(
    conn: sqlite3.Connection, view: str
) -> list[str]:
    """Return the ordered column names for an SQL VIEW."""
    cur = conn.execute(f"SELECT * FROM {view} LIMIT 0")
    return [d[0] for d in cur.description]


def _row_to_dict(cursor: sqlite3.Cursor) -> list[dict]:
    """Materialise all rows from ``cursor`` as a list of dicts."""
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def _export_video_sheet_rows(
    conn: sqlite3.Connection,
    run_id: str,
    department: str,
    dept_dir: Path,
) -> tuple[list[str], list[list]]:
    """Build (header, rows) for the Video sheet.

    Combines the v_video_analysis_export view with Python-side caption
    file stat + JSON segment parse + Parquet metadata. The view's
    placeholder ``<dept>`` token in caption_storage_path /
    embedding_parquet_path is rewritten to the real department alias.

    Args:
        conn: Open SQLite connection (any FK setting).
        run_id: Reuse run identifier. Used only to scope the
            ``pairs_classified_*`` rollups (the view itself ignores
            run_id today — pair counts are global).
        department: Department alias, substituted into the path
            placeholders.
        dept_dir: Department root used to resolve transcript JSON
            files for Section B aggregation.

    Returns:
        Tuple ``(header_columns, rows)`` ready to write to a sheet.
    """
    view_columns = _view_column_names(conn, "v_video_analysis_export")
    rows = _row_to_dict(conn.execute("SELECT * FROM v_video_analysis_export"))

    header = list(view_columns) + list(_SECTION_B_COLUMNS)

    parquet_path = (
        dept_dir / "02_analyze" / "reuse" / "embeddings.parquet"
    )
    parquet_chunks, parquet_dim = _parquet_metadata(parquet_path)

    out_rows: list[list] = []
    for row in rows:
        # Rewrite the placeholder ``<dept>`` token to the real alias.
        caption_path_raw = row.get("caption_storage_path") or ""
        caption_path = (
            caption_path_raw.replace("<dept>", department)
            if isinstance(caption_path_raw, str)
            else ""
        )
        embedding_path_raw = row.get("embedding_parquet_path") or ""
        embedding_path = (
            embedding_path_raw.replace("<dept>", department)
            if isinstance(embedding_path_raw, str)
            else ""
        )
        row["caption_storage_path"] = caption_path
        row["embedding_parquet_path"] = embedding_path

        caption_stat = _caption_aggregation(Path(caption_path))

        record = [row[col] for col in view_columns]
        record.extend(
            [
                caption_stat.get("caption_file_size_bytes"),
                caption_stat.get("caption_extracted_at"),
                caption_stat.get("caption_segment_count"),
                caption_stat.get("caption_total_chars"),
                parquet_chunks,
                parquet_dim,
            ]
        )
        out_rows.append(record)

    return header, out_rows


def _export_pair_sheet_rows(
    conn: sqlite3.Connection,
    run_id: str,
) -> tuple[list[str], list[list]]:
    """Build (header, rows) for the Pair sheet from v_pair_analysis_export."""
    view_columns = _view_column_names(conn, "v_pair_analysis_export")
    cur = conn.execute(
        "SELECT * FROM v_pair_analysis_export WHERE run_id = ?",
        (run_id,),
    )
    rows = _row_to_dict(cur)
    out_rows: list[list] = [[row[col] for col in view_columns] for row in rows]
    return list(view_columns), out_rows


def _caption_aggregation(transcript_path: Path) -> dict:
    """Stat the transcript JSON + parse it for segment_count / total_chars.

    Returns an empty mapping when the file is missing — operators may
    legitimately have a video that never ran through transcription.
    """
    if not transcript_path.exists():
        return {}
    stat = transcript_path.stat()
    try:
        payload = json.loads(transcript_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "caption_file_size_bytes": stat.st_size,
            "caption_extracted_at": _iso_from_mtime(stat.st_mtime),
        }
    segments = payload.get("segments") or []
    total_chars = sum(len(str(s.get("text", ""))) for s in segments)
    return {
        "caption_file_size_bytes": stat.st_size,
        "caption_extracted_at": _iso_from_mtime(stat.st_mtime),
        "caption_segment_count": len(segments),
        "caption_total_chars": total_chars,
    }


def _iso_from_mtime(mtime: float) -> str:
    """Convert a POSIX mtime to an ISO-8601 UTC string."""
    from datetime import UTC, datetime  # noqa: PLC0415 — lazy

    return datetime.fromtimestamp(mtime, tz=UTC).isoformat()


def _parquet_metadata(path: Path) -> tuple[int | None, int | None]:
    """Return ``(chunk_count, vector_dim)`` from the embeddings parquet.

    Falls back to ``(None, None)`` when the file is absent or polars
    cannot read it (corrupt / empty placeholder).
    """
    if not path.exists():
        return (None, None)
    try:
        import polars as pl  # noqa: PLC0415 — lazy

        df = pl.read_parquet(path)
    except Exception:
        return (None, None)
    chunks = int(df.height)
    dim: int | None = None
    if "embedding" in df.columns and chunks > 0:
        try:
            first = df["embedding"][0]
            if first is not None:
                dim = int(len(first))
        except (TypeError, ValueError):
            dim = None
    return (chunks, dim)


def _export_runmeta_rows(
    conn: sqlite3.Connection,
    run_id: str,
    department: str,
) -> tuple[list[str], list[list]]:
    """Build the (header, rows) payload for the RunMeta sheet.

    The sheet uses a key/value column layout (col A = field name,
    col B = value) because the metadata is heterogeneous (scalars +
    a JSON-encoded policy snapshot). Operators are expected to read
    the sheet vertically.
    """
    run_row = conn.execute(
        "SELECT run_id, department, mode, since_ts, cosine_threshold, "
        "fp_distance_threshold, started_at, ended_at, status, reason, "
        "total_pairs_planned, total_pairs_completed, worker_exit_code "
        "FROM reuse_runs WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    if run_row is None:
        raise MissingRunError(
            f"reuse_runs row not found for run_id={run_id!r}."
        )
    keys = [d[0] for d in conn.execute(
        "SELECT * FROM reuse_runs LIMIT 0"
    ).description]
    # Re-fetch as a dict so we surface every column the table carries
    # (defensive against schema additions in later waves).
    full_row = conn.execute(
        "SELECT * FROM reuse_runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    run_payload = dict(zip(keys, full_row, strict=True))

    grade_breakdown = _grade_breakdown(conn, run_id)
    policy_snapshot = _policy_snapshot(department)

    rows: list[list] = [["field", "value"]]
    for key in (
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
        "total_pairs_planned",
        "total_pairs_completed",
        "worker_exit_code",
    ):
        # openpyxl write_only collapses trailing ``None`` cells into
        # a shorter row tuple (so iter_rows downstream returns
        # ``("ended_at",)`` instead of ``("ended_at", None)``).
        # Substitute the empty string so each row stays a 2-column
        # key/value pair that operators can read consistently.
        value = run_payload.get(key)
        rows.append([key, value if value is not None else ""])
    for grade in ("critical", "high", "moderate", "normal"):
        rows.append([f"grade_{grade}_count", grade_breakdown.get(grade, 0)])
    rows.append(["policy_snapshot_json", policy_snapshot])
    return ["field", "value"], rows


def _grade_breakdown(
    conn: sqlite3.Connection, run_id: str
) -> dict[str, int]:
    """Return ``{grade: count}`` for the supplied run."""
    cur = conn.execute(
        "SELECT grade, COUNT(*) FROM comparison_results "
        "WHERE run_id = ? GROUP BY grade",
        (run_id,),
    )
    return {row[0] or "unknown": row[1] for row in cur.fetchall()}


def _policy_snapshot(department: str) -> str:
    """Serialise the per-department policy as JSON for the metadata sheet.

    Best-effort: a missing repo-default YAML is surfaced as an explicit
    ``{"error": "..."}`` value rather than aborting the whole export —
    the operator can still open the rest of the workbook to read the
    raw pair data.
    """
    try:
        from tube_scout.services.policy_loader import (  # noqa: PLC0415
            load_policy_for_department,
        )

        policy = load_policy_for_department(department)
        return policy.model_dump_json()
    except Exception as exc:
        return json.dumps({"error": f"policy snapshot unavailable: {exc}"})


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def export_to_xlsx(
    department: str,
    output_path: Path,
    *,
    run_id: str | None = None,
    db_path: Path | None = None,
) -> Path:
    """Materialise the 3-sheet XLSX export workbook.

    Args:
        department: Department alias (data/<alias>/).
        output_path: Destination path for the workbook. Parent
            directories are created on the fly.
        run_id: Optional explicit run identifier. When ``None`` the
            most recent run for the department is selected.
        db_path: Optional override for the SQLite path (used by tests
            with tmp_path fixtures).

    Returns:
        The resolved ``output_path``.

    Raises:
        MissingDatabaseError: ``content_reuse.db`` is absent.
        MissingRunError: No ``reuse_runs`` row matches the request.
    """
    # Lazy openpyxl import keeps the main `.venv` lean (CLAUDE.md §5).
    import openpyxl  # noqa: PLC0415 — lazy by design

    resolved_db = _resolve_db_path(department, db_path)
    dept_dir = _resolve_dept_dir(department, resolved_db)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(f"file:{resolved_db}?mode=ro", uri=True)
    try:
        effective_run_id = run_id or _latest_run_id(conn, department)
        if effective_run_id is None:
            raise MissingRunError(
                f"No reuse runs found for department {department!r}."
            )
        video_header, video_rows = _export_video_sheet_rows(
            conn, effective_run_id, department, dept_dir
        )
        pair_header, pair_rows = _export_pair_sheet_rows(
            conn, effective_run_id
        )
        runmeta_header, runmeta_rows = _export_runmeta_rows(
            conn, effective_run_id, department
        )
    finally:
        conn.close()

    wb = openpyxl.Workbook(write_only=True)

    video_ws = wb.create_sheet("Video")
    video_ws.append(video_header)
    for row in video_rows:
        video_ws.append(row)

    pair_ws = wb.create_sheet("Pair")
    pair_ws.append(pair_header)
    for row in pair_rows:
        pair_ws.append(row)

    runmeta_ws = wb.create_sheet("RunMeta")
    # RunMeta is already a list-of-lists (header is the first row).
    for row in runmeta_rows:
        runmeta_ws.append(row)

    wb.save(str(output_path))
    restrict_file_mode(output_path)  # PII/evaluation data (audit C-1).
    return output_path


def export_to_csv(
    department: str,
    output_path: Path,
    *,
    sheet: Literal["video", "pair", "runmeta"] = "video",
    run_id: str | None = None,
    db_path: Path | None = None,
) -> Path:
    """Materialise a single-sheet CSV export.

    Args:
        department: Department alias.
        output_path: Destination CSV path.
        sheet: Which view to export (``video``, ``pair``, or
            ``runmeta``). Default ``video``.
        run_id: Optional explicit run id.
        db_path: Optional SQLite override.

    Returns:
        The resolved ``output_path``.

    Raises:
        MissingDatabaseError: Database file absent.
        MissingRunError: No matching run.
        ValueError: ``sheet`` outside the documented enum.
    """
    if sheet not in ("video", "pair", "runmeta"):
        raise ValueError(
            f"sheet must be one of 'video', 'pair', 'runmeta'; got {sheet!r}"
        )

    resolved_db = _resolve_db_path(department, db_path)
    dept_dir = _resolve_dept_dir(department, resolved_db)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(f"file:{resolved_db}?mode=ro", uri=True)
    try:
        effective_run_id = run_id or _latest_run_id(conn, department)
        if effective_run_id is None:
            raise MissingRunError(
                f"No reuse runs found for department {department!r}."
            )
        if sheet == "video":
            header, rows = _export_video_sheet_rows(
                conn, effective_run_id, department, dept_dir
            )
        elif sheet == "pair":
            header, rows = _export_pair_sheet_rows(conn, effective_run_id)
        else:
            _, rows = _export_runmeta_rows(
                conn, effective_run_id, department
            )
            # The runmeta sheet already carries its own header as the
            # first row of the payload — drop it so csv.writer does not
            # double up.
            header = list(rows[0])
            rows = [list(r) for r in rows[1:]]
    finally:
        conn.close()

    with output_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for row in rows:
            writer.writerow(row)
    restrict_file_mode(output_path)  # PII/evaluation data (audit C-1).
    return output_path
