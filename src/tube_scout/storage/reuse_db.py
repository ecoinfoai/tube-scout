"""Read-only SQLite helpers for spec 019 reuse-rust-worker.

The Python orchestrator opens the SQLite v5 database in read-only mode
(``file:<path>?mode=ro`` URI) when it only needs to read reuse-run
metadata, comparison rows, or checkpoint state. Writes go through the
Rust worker (``tube-scout-worker``) on its own writable WAL handle, so
the orchestrator cannot accidentally race with worker writes when using
these helpers.

The helpers exposed here cover the four reads the orchestrator performs:

* :func:`open_readonly` — connect with ``mode=ro`` so accidental
  ``INSERT`` / ``UPDATE`` raises :class:`sqlite3.OperationalError`
  (sqlite-schema.md §4.2).
* :func:`find_existing_run` — threshold-scoped idempotent guard query
  used at ``reuse analyze`` start (sqlite-schema.md §5.1, FR-011, FR-023).
* :func:`fetch_top_n` — Top-N JOIN over ``comparison_results`` +
  ``video_metadata`` used to materialize the HTML report
  (sqlite-schema.md §5.6).
* :func:`fetch_checkpoint` — resume-point reader for
  ``reuse_checkpoints``.
* :func:`list_new_videos` — incremental-mode helper returning videos
  ingested at or after the supplied cutoff timestamp. Validates the
  ISO-8601 ``since_ts`` at the boundary and raises ``ValueError`` on a
  malformed value (Constitution §3.2.1).

References:
    specs/019-reuse-rust-worker/contracts/sqlite-schema.md §4.2, §5.1,
        §5.6.
    specs/019-reuse-rust-worker/data-model.md §"Reuse Run",
        §"Comparison Result", §"Reuse Checkpoint".
    specs/019-reuse-rust-worker/spec.md FR-011, FR-023.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from tube_scout.models.reuse import ReportRow, ReuseRun

__all__ = [
    "fetch_checkpoint",
    "fetch_top_n",
    "find_existing_run",
    "list_new_videos",
    "list_runs",
    "open_readonly",
]


_FIND_EXISTING_RUN_SQL = """
SELECT run_id, department, mode, since_ts, cosine_threshold,
       fp_distance_threshold, started_at, ended_at, status, reason,
       resumable, total_pairs_planned, total_pairs_completed,
       excluded_videos_count, worker_exit_code
FROM reuse_runs
WHERE department = :department
  AND mode = :mode
  AND (
        (since_ts IS NULL AND :since_ts IS NULL)
        OR since_ts = :since_ts
      )
  AND cosine_threshold = :cosine_threshold
  AND fp_distance_threshold = :fp_distance_threshold
  AND status IN ('running', 'success', 'partial')
ORDER BY started_at DESC
LIMIT 1
"""


_FETCH_TOP_N_SQL = """
SELECT v1.video_id AS video_a_id, v1.title AS title_a,
       v2.video_id AS video_b_id, v2.title AS title_b,
       cr.tier1_cosine_score, cr.tier1_fp_hamming,
       cr.tier2_evidence_score, cr.confidence, cr.span_info_json
FROM comparison_results cr
JOIN video_metadata v1 ON cr.video_a_id = v1.video_id
JOIN video_metadata v2 ON cr.video_b_id = v2.video_id
WHERE cr.run_id = :run_id
  AND cr.confidence IS NOT NULL
ORDER BY
    CASE cr.confidence
        WHEN 'high'   THEN 1
        WHEN 'medium' THEN 2
        WHEN 'low'    THEN 3
        ELSE 4
    END,
    cr.tier2_evidence_score DESC
LIMIT :n
"""


_FETCH_CHECKPOINT_SQL = """
SELECT last_completed_pair_idx, last_committed_at
FROM reuse_checkpoints
WHERE run_id = :run_id
"""


_LIST_NEW_VIDEOS_SQL = """
SELECT video_id
FROM video_metadata
WHERE ingested_at IS NOT NULL
  AND ingested_at >= :since_ts
ORDER BY video_id
"""


_LIST_RUNS_BASE_SQL = """
SELECT run_id, department, mode, since_ts, cosine_threshold,
       fp_distance_threshold, started_at, ended_at, status, reason,
       resumable, total_pairs_planned, total_pairs_completed,
       excluded_videos_count, worker_exit_code
FROM reuse_runs
"""


def open_readonly(db_path: Path) -> sqlite3.Connection:
    """Open ``db_path`` with a SQLite ``mode=ro`` URI connection.

    The returned connection rejects every write statement at the
    SQLite layer with :class:`sqlite3.OperationalError`, which is the
    contract relied on by sqlite-schema.md §4.2 to keep the
    orchestrator off the worker's writable WAL handle.

    Args:
        db_path: Absolute or relative path to the SQLite v5 database
            file. The file must already exist; mode=ro will not create
            it.

    Returns:
        A read-only :class:`sqlite3.Connection`. The caller is
        responsible for closing it (use ``try / finally`` or
        ``contextlib.closing``).

    Raises:
        sqlite3.OperationalError: If the file does not exist or cannot
            be opened.
    """
    uri = f"file:{db_path}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def find_existing_run(
    conn: sqlite3.Connection,
    *,
    department: str,
    mode: str,
    since_ts: str | None,
    cosine_threshold: float,
    fp_distance_threshold: int,
) -> ReuseRun | None:
    """Return the most recent matching reuse run, if any.

    Implements the threshold-scoped idempotent guard (FR-011, FR-023):
    two analyses are considered "the same run" when all five guard
    keys match — ``department``, ``mode``, ``since_ts``,
    ``cosine_threshold``, ``fp_distance_threshold``. Only rows whose
    ``status`` is one of ``running``, ``success``, ``partial`` are
    considered candidates (``failed`` rows do not block a retry).

    When multiple rows match, the one with the latest ``started_at``
    wins so the orchestrator can decide whether to resume or surface
    "already completed".

    Args:
        conn: SQLite connection (read-only is fine).
        department: Department alias to scope the query to.
        mode: ``"full"`` or ``"incremental"``.
        since_ts: ISO-8601 cutoff (or ``None`` for ``full`` mode).
        cosine_threshold: Tier 1 cosine cutoff used for the run.
        fp_distance_threshold: Tier 1 fingerprint hamming cutoff.

    Returns:
        A :class:`ReuseRun` for the latest matching row, or ``None``
        when no row matches.
    """
    row = conn.execute(
        _FIND_EXISTING_RUN_SQL,
        {
            "department": department,
            "mode": mode,
            "since_ts": since_ts,
            "cosine_threshold": cosine_threshold,
            "fp_distance_threshold": fp_distance_threshold,
        },
    ).fetchone()
    if row is None:
        return None
    (
        run_id,
        department_,
        mode_,
        since_ts_,
        cosine_threshold_,
        fp_distance_threshold_,
        started_at,
        ended_at,
        status,
        reason,
        resumable,
        total_pairs_planned,
        total_pairs_completed,
        excluded_videos_count,
        worker_exit_code,
    ) = row
    return ReuseRun(
        run_id=run_id,
        department=department_,
        mode=mode_,
        since_ts=since_ts_,
        cosine_threshold=cosine_threshold_,
        fp_distance_threshold=fp_distance_threshold_,
        started_at=started_at,
        ended_at=ended_at,
        status=status,
        reason=reason,
        resumable=resumable,
        total_pairs_planned=total_pairs_planned or 0,
        total_pairs_completed=total_pairs_completed or 0,
        excluded_videos_count=excluded_videos_count or 0,
        worker_exit_code=worker_exit_code,
    )


def fetch_top_n(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    n: int,
) -> list[ReportRow]:
    """Return the Top-N comparison rows for ``run_id``.

    Joins ``comparison_results`` to ``video_metadata`` twice to surface
    each side's title. Rows whose ``confidence`` is ``NULL`` are
    excluded — they represent Tier 1 hits that never reached Tier 2
    scoring. The sort order is ``confidence`` ascending
    (``high < medium < low``) and then ``tier2_evidence_score``
    descending, so the highest-confidence, strongest-evidence pairs
    show up first.

    ``span_info_json`` is decoded into a Python list of mapping rows.
    A malformed or absent payload becomes ``None``.

    Args:
        conn: SQLite connection (read-only is fine).
        run_id: Reuse-run UUID to scope the query to.
        n: Maximum number of rows to return; ``LIMIT`` is applied at
            the SQL layer.

    Returns:
        A list of :class:`ReportRow` instances of length ``<= n``,
        sorted as described above.
    """
    cursor = conn.execute(
        _FETCH_TOP_N_SQL,
        {"run_id": run_id, "n": n},
    )
    rows: list[ReportRow] = []
    for (
        video_a_id,
        title_a,
        video_b_id,
        title_b,
        tier1_cosine_score,
        tier1_fp_hamming,
        tier2_evidence_score,
        confidence,
        span_info_json,
    ) in cursor:
        rows.append(
            ReportRow(
                video_a_id=video_a_id,
                title_a=title_a,
                video_b_id=video_b_id,
                title_b=title_b,
                tier1_cosine_score=tier1_cosine_score,
                tier1_fp_hamming=tier1_fp_hamming,
                tier2_evidence_score=tier2_evidence_score,
                confidence=confidence,
                span_info=_decode_span_info(span_info_json),
            )
        )
    return rows


def fetch_checkpoint(
    conn: sqlite3.Connection,
    *,
    run_id: str,
) -> tuple[int, str] | None:
    """Return the latest checkpoint for ``run_id``, if any.

    Args:
        conn: SQLite connection (read-only is fine).
        run_id: Reuse-run UUID to look up.

    Returns:
        A ``(last_completed_pair_idx, last_committed_at)`` tuple, or
        ``None`` when no checkpoint row exists for the run.
    """
    row = conn.execute(
        _FETCH_CHECKPOINT_SQL,
        {"run_id": run_id},
    ).fetchone()
    if row is None:
        return None
    last_completed_pair_idx, last_committed_at = row
    return int(last_completed_pair_idx), str(last_committed_at)


def list_new_videos(
    conn: sqlite3.Connection,
    *,
    department: str,
    since_ts: str,
) -> list[str]:
    """Return ``video_id``s ingested at or after ``since_ts``.

    Used by the incremental-mode flow to assemble the "new videos"
    set. The ``department`` parameter is accepted for API symmetry
    with :func:`find_existing_run`; once the orchestrator wires up
    ``channel_metadata`` department aliases (spec 019 T053+), this
    helper will gain a JOIN to filter by department. Today it returns
    every video that satisfies the timestamp predicate so the test
    surface stays consistent with the minimal v4 schema seeded in
    ``tests/unit/test_reuse_db.py``.

    ``since_ts`` is validated at the boundary (Constitution §3.2.1):
    the value must parse via :meth:`datetime.fromisoformat`, otherwise
    a :class:`ValueError` is raised before any SQL is issued. This
    fail-fast guard prevents malformed cutoff strings from silently
    returning empty lists, which would otherwise look like "no new
    videos" to the incremental orchestrator.

    Args:
        conn: SQLite connection (read-only is fine).
        department: Department alias (accepted but not yet applied —
            see TODO above).
        since_ts: ISO-8601 cutoff (``YYYY-MM-DD`` or
            ``YYYY-MM-DDTHH:MM:SS``); only videos with
            ``ingested_at >= since_ts`` are returned. Inclusive on the
            left boundary.

    Returns:
        List of ``video_id`` strings sorted lexicographically.

    Raises:
        ValueError: If ``since_ts`` does not parse as ISO-8601.
    """
    try:
        datetime.fromisoformat(since_ts)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid ISO-8601 since timestamp: {since_ts!r}"
        ) from exc
    # TODO(spec-019 T053+): JOIN channel_metadata once the alias column
    # is wired so department-scoped incremental runs filter correctly.
    del department
    cursor = conn.execute(
        _LIST_NEW_VIDEOS_SQL,
        {"since_ts": since_ts},
    )
    return [str(row[0]) for row in cursor]


def list_runs(
    conn: sqlite3.Connection,
    *,
    department: str | None = None,
    run_id: str | None = None,
    limit: int = 20,
) -> list[ReuseRun]:
    """List reuse runs ordered by ``started_at`` descending.

    Backs the ``tube-scout reuse status`` action (cli-commands.md §1.2).
    Optional ``department`` and ``run_id`` filters narrow the result;
    when both are supplied, both are applied. ``limit`` caps the row
    count to keep the operator-facing table digestible — pass a large
    value when the caller intends to render the JSON form.

    Args:
        conn: SQLite connection (read-only is fine).
        department: Filter on ``reuse_runs.department`` equality. ``None``
            disables the filter.
        run_id: Filter on a specific ``run_id``. ``None`` disables the
            filter; when supplied, the result will contain at most one
            row.
        limit: Maximum number of rows to return. ``<= 0`` disables the
            cap.

    Returns:
        A list of :class:`ReuseRun` instances most-recent-first.
    """
    clauses: list[str] = []
    params: dict[str, object] = {}
    if department is not None:
        clauses.append("department = :department")
        params["department"] = department
    if run_id is not None:
        clauses.append("run_id = :run_id")
        params["run_id"] = run_id
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = _LIST_RUNS_BASE_SQL + where + " ORDER BY started_at DESC"
    if limit > 0:
        sql += " LIMIT :limit"
        params["limit"] = limit
    cursor = conn.execute(sql, params)
    runs: list[ReuseRun] = []
    for (
        run_id_,
        department_,
        mode_,
        since_ts_,
        cosine_threshold_,
        fp_distance_threshold_,
        started_at,
        ended_at,
        status,
        reason,
        resumable,
        total_pairs_planned,
        total_pairs_completed,
        excluded_videos_count,
        worker_exit_code,
    ) in cursor:
        runs.append(
            ReuseRun(
                run_id=run_id_,
                department=department_,
                mode=mode_,
                since_ts=since_ts_,
                cosine_threshold=cosine_threshold_,
                fp_distance_threshold=fp_distance_threshold_,
                started_at=started_at,
                ended_at=ended_at,
                status=status,
                reason=reason,
                resumable=resumable,
                total_pairs_planned=total_pairs_planned or 0,
                total_pairs_completed=total_pairs_completed or 0,
                excluded_videos_count=excluded_videos_count or 0,
                worker_exit_code=worker_exit_code,
            )
        )
    return runs


def _decode_span_info(payload: str | None) -> list[dict[str, object]] | None:
    """Decode a ``span_info_json`` payload into a Python list.

    Args:
        payload: Raw JSON string from ``comparison_results.span_info_json``
            or ``None``.

    Returns:
        Decoded list of span mappings, or ``None`` when the payload is
        absent or not a JSON list.
    """
    if payload is None:
        return None
    decoded = json.loads(payload)
    if not isinstance(decoded, list):
        return None
    return decoded
