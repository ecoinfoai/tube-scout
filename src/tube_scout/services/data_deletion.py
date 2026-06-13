"""Shared deletion engine for spec 025 (data-lifecycle-deletion).

The Tier primitives in this module are the single source of truth that
``purge-video``, ``purge-professor``, and ``retention-sweep`` all reuse.
Each primitive operates on ONE department's ``content_reuse.db`` (the
caller iterates over the DBs returned by :func:`_discover_dbs`) and is
idempotent: deleting already-absent rows/files reports ``0`` rather than
raising (FR-004).

Authoritative deletion-surface mapping: ``data-model.md`` §1 (Tier 1 raw
+ Tier 2 analysis) and §2 (pseudocode).

Cross-DB note (``reuse_review_status``): that table does NOT live in the
per-department ``content_reuse.db``. It lives in the web admin database
``admin.db`` under the state dir, where ``pair_id`` is the string form of
``comparison_results.id``. :func:`_delete_tier2` therefore computes the
affected comparison ids in the dept DB and then best-effort deletes the
matching ``reuse_review_status`` rows from ``admin.db`` if that file
exists. ``pair_id`` carries no department scoping, so id collisions
across departments are theoretically possible; per spec this low-blast-
radius behaviour is acceptable and we delete strictly by the affected
ids (a department-global delete by id).
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import polars as pl

from tube_scout.services.deletion_audit import append_deletion_audit
from tube_scout.web.repo import db as admin_db

# Tier 1 raw tables keyed on ``video_id`` (TEXT PK on each).
_TIER1_TABLES: tuple[str, ...] = (
    "processing_status",
    "fingerprint_hashes",
    "audio_fingerprint",
    "quality_results",
)


def _discover_dbs(data_dir: Path) -> list[Path]:
    """Return every existing per-department ``content_reuse.db`` under ``data_dir``.

    Globs ``data_dir/*/02_analyze/content/content_reuse.db`` (the spec 020
    F-4 authoritative path) and filters to files that exist.

    Args:
        data_dir: Root ``data/`` directory holding one subdirectory per
            department alias.

    Returns:
        Sorted list of existing ``content_reuse.db`` paths.
    """
    matches = data_dir.glob("*/02_analyze/content/content_reuse.db")
    return sorted(p for p in matches if p.is_file())


def _rewrite_embeddings_parquet(parquet_path: Path, video_id: str) -> int:
    """Remove all rows whose ``video_id`` equals ``video_id`` from a parquet.

    The rewrite is atomic: a temp file in the SAME directory is written
    and then ``os.replace``-d over the original, so a crash mid-write
    never leaves a truncated parquet. A missing file is a no-op.

    Args:
        parquet_path: Path to the embeddings parquet (spec 023 chunked
            ``video_id × chunk_index`` schema).
        video_id: Video whose rows should be dropped.

    Returns:
        Number of rows removed (``0`` when the file is missing or holds
        no matching rows).
    """
    if not parquet_path.is_file():
        return 0

    df = pl.read_parquet(parquet_path)
    before = df.height
    kept = df.filter(pl.col("video_id") != video_id)
    removed = before - kept.height
    if removed == 0:
        return 0

    tmp_path = parquet_path.with_name(parquet_path.name + ".tmp")
    kept.write_parquet(tmp_path)
    os.replace(tmp_path, parquet_path)
    return removed


def _delete_tier1(
    conn: sqlite3.Connection, video_id: str, *, dept_dir: Path
) -> dict:
    """Delete the Tier 1 raw surface for one video in one department.

    Removes ``video_id``-keyed rows from the 4 raw tables, unlinks the
    transcript JSONs at the three documented locations, and rewrites the
    embeddings parquet to drop the video's chunk rows. Idempotent: an
    already-empty surface reports zero counts.

    The caller owns the transaction: this function executes ``DELETE``
    statements but does NOT commit, so a multi-tier operation can commit
    Tier 1 + Tier 2 atomically.

    Args:
        conn: Open connection to the department ``content_reuse.db``.
        video_id: Video whose raw surface is removed.
        dept_dir: The department's ``data/<alias>`` directory, used to
            resolve transcript files and the embeddings parquet.

    Returns:
        Counts dict ``{'rows': int, 'files': int, 'parquet_rows': int}``.
    """
    rows = 0
    for table in _TIER1_TABLES:
        cur = conn.execute(
            f"DELETE FROM {table} WHERE video_id = ?", (video_id,)
        )
        rows += cur.rowcount if cur.rowcount > 0 else 0

    files = 0
    alias = dept_dir.name
    transcript_paths = (
        dept_dir / "02_analyze" / "transcripts" / f"{video_id}.json",
        dept_dir / "01_collect" / alias / "transcripts" / f"{video_id}.json",
        dept_dir
        / "01_collect"
        / alias
        / "transcripts_normalized"
        / f"{video_id}.json",
    )
    for path in transcript_paths:
        if path.is_file():
            path.unlink()
            files += 1

    parquet_path = dept_dir / "02_analyze" / "reuse" / "embeddings.parquet"
    parquet_rows = _rewrite_embeddings_parquet(parquet_path, video_id)

    return {"rows": rows, "files": files, "parquet_rows": parquet_rows}


def _affected_comparison_ids(
    conn: sqlite3.Connection, video_id: str
) -> list[int]:
    """Return ids of ``comparison_results`` rows touching ``video_id``.

    Matches the video across all four id columns (``source_video_id``,
    ``target_video_id``, ``video_a_id``, ``video_b_id``).

    Args:
        conn: Open connection to the department ``content_reuse.db``.
        video_id: Video to match.

    Returns:
        Affected comparison row ids.
    """
    rows = conn.execute(
        "SELECT id FROM comparison_results WHERE "
        "? = source_video_id OR ? = target_video_id "
        "OR ? = video_a_id OR ? = video_b_id",
        (video_id, video_id, video_id, video_id),
    ).fetchall()
    return [r[0] for r in rows]


def _delete_tier2(
    conn: sqlite3.Connection,
    video_id: str,
    *,
    snapshot_decisions: bool,
    operator: str,
    reason: str,
    triggering_stage: str,
    timestamp: str,
) -> dict:
    """Delete the Tier 2 analysis surface for one video in one department.

    Affected pairs are ``comparison_results`` rows matching ``video_id``
    across the four id columns. ``match_spans`` children are removed
    automatically by ``ON DELETE CASCADE`` — this function sets
    ``PRAGMA foreign_keys = ON`` on ``conn`` first so the cascade fires.

    When ``snapshot_decisions`` is ``True`` (lifecycle deletion), each
    affected row whose ``review_status != 'UNREVIEWED'`` is captured in a
    ``review_snapshot`` deletion-audit row BEFORE the delete, preserving
    the operator's verdict (FR-018). When ``False`` (``--tier all``
    erasure) NO snapshot is written.

    The matching ``reuse_review_status`` rows in the web ``admin.db`` are
    cleaned best-effort: if ``admin.db`` is absent the cleanup is skipped
    silently and is not created. See the module docstring for the
    cross-DB / id-collision limitation.

    The caller owns the transaction on ``conn``: this function executes
    the ``DELETE`` but does NOT commit. The ``admin.db`` cleanup uses its
    own connection and commits independently.

    Args:
        conn: Open connection to the department ``content_reuse.db``.
        video_id: Video whose analysis surface is removed.
        snapshot_decisions: Whether to snapshot non-UNREVIEWED verdicts
            before deletion (lifecycle) or not (erasure, FR-018).
        operator: Resolved operator identity for the audit row.
        reason: Non-empty deletion reason (enforced by the audit writer).
        triggering_stage: Lifecycle stage that triggered the snapshot
            (e.g. ``purge_video``, ``retention_sweep``).
        timestamp: ISO-8601 UTC timestamp for the snapshot row.

    Returns:
        Counts dict ``{'rows': int, 'reviews_cleared': int}``.
    """
    conn.execute("PRAGMA foreign_keys = ON")

    affected_ids = _affected_comparison_ids(conn, video_id)
    if not affected_ids:
        return {"rows": 0, "reviews_cleared": 0}

    if snapshot_decisions:
        snapshot_rows = conn.execute(
            "SELECT id, source_video_id, target_video_id, review_status, "
            "reviewed_at, reviewed_by FROM comparison_results WHERE "
            "? = source_video_id OR ? = target_video_id "
            "OR ? = video_a_id OR ? = video_b_id",
            (video_id, video_id, video_id, video_id),
        ).fetchall()
        for cmp_id, src, tgt, status, reviewed_at, reviewed_by in snapshot_rows:
            if status == "UNREVIEWED":
                continue
            append_deletion_audit(
                "review_snapshot",
                {
                    "timestamp": timestamp,
                    "operator": operator,
                    "pair_id": str(cmp_id),
                    "source_video_id": src,
                    "target_video_id": tgt,
                    "review_status": status,
                    "reviewed_at": reviewed_at,
                    "reviewed_by": reviewed_by,
                    "triggering_stage": triggering_stage,
                    "reason": reason,
                },
            )

    cur = conn.execute(
        "DELETE FROM comparison_results WHERE "
        "? = source_video_id OR ? = target_video_id "
        "OR ? = video_a_id OR ? = video_b_id",
        (video_id, video_id, video_id, video_id),
    )
    rows = cur.rowcount if cur.rowcount > 0 else 0

    reviews_cleared = _clean_admin_review_status(affected_ids)

    return {"rows": rows, "reviews_cleared": reviews_cleared}


def _clean_admin_review_status(affected_ids: list[int]) -> int:
    """Best-effort delete ``reuse_review_status`` rows in ``admin.db``.

    The web admin database is optional when the lifecycle CLI runs
    standalone, so a missing ``admin.db`` is skipped silently (returns
    ``0``) and is never created as a side effect.

    Args:
        affected_ids: Comparison ids whose review-status rows should be
            removed. ``pair_id`` in ``admin.db`` is the string form of
            these ids.

    Returns:
        Number of ``reuse_review_status`` rows deleted (``0`` when
        ``admin.db`` is absent).
    """
    if not affected_ids:
        return 0
    if not admin_db.db_path().is_file():
        return 0

    pair_ids = [str(i) for i in affected_ids]
    placeholders = ", ".join("?" for _ in pair_ids)
    conn = admin_db.connect()
    try:
        with conn:
            cur = conn.execute(
                f"DELETE FROM reuse_review_status WHERE pair_id IN ({placeholders})",
                pair_ids,
            )
        return cur.rowcount if cur.rowcount > 0 else 0
    finally:
        conn.close()
