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

import logging
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

import polars as pl

from tube_scout.services.deletion_audit import append_deletion_audit
from tube_scout.services.source_video_cleanup import _check_path_containment
from tube_scout.storage.backup_crypto import encrypt_existing_plaintext_backups
from tube_scout.web.repo import db as admin_db

logger = logging.getLogger(__name__)


class VideoNotFoundError(Exception):
    """Raised when a video_id is absent from every targeted department DB.

    The message is in English so operators can act without translation.
    Maps to CLI exit code 2 (FR-003 — refuse a purge that targets nothing).
    """


class ProfessorNotFoundError(Exception):
    """Raised when a professor display_name matches no ``professor_pool`` row.

    The message is in English so operators can act without translation.
    Maps to CLI exit code 2 (FR-003 — refuse a purge that targets nothing).
    A professor that exists but owns zero videos is NOT an error: that path
    returns a zero-video result instead (the CLI reports it + exits 0).
    """


class ZeroTraceError(Exception):
    """Raised when ``--tier all`` cannot guarantee byte-level zero-trace.

    The message is in English so operators can act without translation.
    Maps to CLI exit code 1 (runtime error). The canonical cause is a
    busy WAL checkpoint: another connection (typically the admin web UI)
    holds a read transaction, so ``wal_checkpoint(TRUNCATE)`` cannot
    fully flush + truncate the ``-wal`` sidecar and video_id / PII bytes
    would survive there. Reporting success in that state would silently
    break SC-1, so we refuse instead.
    """

# Tier 1 raw tables keyed on ``video_id`` (TEXT PK on each).
_TIER1_TABLES: tuple[str, ...] = (
    "processing_status",
    "fingerprint_hashes",
    "audio_fingerprint",
    "quality_results",
)

# The single authoritative predicate selecting every comparison_results
# row that touches a video across all four id columns. Defined ONCE so
# the affected-row set can never diverge between discovery, snapshot, and
# deletion. Bound with four positional ``video_id`` parameters.
_FOUR_COL_MATCH: str = (
    "? = source_video_id OR ? = target_video_id "
    "OR ? = video_a_id OR ? = video_b_id"
)


class Tier1Counts(TypedDict):
    """Counts returned by :func:`_delete_tier1`."""

    rows: int
    files: int
    parquet_rows: int


class Tier2Counts(TypedDict):
    """Counts returned by :func:`_delete_tier2`."""

    rows: int
    reviews_cleared: int


class PurgeVideoResult(TypedDict):
    """Aggregate result returned by :func:`purge_video`."""

    t1_rows: int
    t2_rows: int
    files_removed: int
    result: str


class PurgeProfessorResult(TypedDict):
    """Aggregate result returned by :func:`purge_professor`."""

    videos_affected: int
    t1_rows: int
    t2_rows: int
    result: str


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
) -> Tier1Counts:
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
        :class:`Tier1Counts` ``{'rows', 'files', 'parquet_rows'}``.
    """
    rows = 0
    for table in _TIER1_TABLES:
        cur = conn.execute(
            f"DELETE FROM {table} WHERE video_id = ?", (video_id,)
        )
        rows += cur.rowcount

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
        f"SELECT id FROM comparison_results WHERE {_FOUR_COL_MATCH}",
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
) -> Tier2Counts:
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
        :class:`Tier2Counts` ``{'rows', 'reviews_cleared'}``.
    """
    # Single source of truth for which rows are affected. Snapshot and
    # delete both key off these ids so they can never select different
    # rows than discovery did.
    conn.execute("PRAGMA foreign_keys = ON")
    affected_ids = _affected_comparison_ids(conn, video_id)
    return _delete_comparison_ids(
        conn,
        affected_ids,
        snapshot_decisions=snapshot_decisions,
        operator=operator,
        reason=reason,
        triggering_stage=triggering_stage,
        timestamp=timestamp,
    )


def _delete_comparison_ids(
    conn: sqlite3.Connection,
    comparison_ids: list[int],
    *,
    snapshot_decisions: bool,
    operator: str,
    reason: str,
    triggering_stage: str,
    timestamp: str,
) -> Tier2Counts:
    """Delete an explicit set of ``comparison_results`` rows by id.

    The single implementation of the Tier 2 deletion core (snapshot of
    non-UNREVIEWED verdicts + ``match_spans`` cascade + ``admin.db``
    ``reuse_review_status`` cleanup). Both :func:`_delete_tier2` (4-column
    video match → ids) and ``retention_sweep`` (expired ids) delegate here
    so the snapshot/cascade/admin-cleanup logic exists exactly once.

    The caller owns the transaction on ``conn`` and must set
    ``PRAGMA foreign_keys = ON`` so the ``match_spans`` cascade fires; this
    function executes the ``DELETE`` but does NOT commit. The ``admin.db``
    cleanup uses its own connection and commits independently.

    Args:
        conn: Open connection to the department ``content_reuse.db``.
        comparison_ids: Exact comparison row ids to delete.
        snapshot_decisions: Whether to snapshot non-UNREVIEWED verdicts
            before deletion (lifecycle) or not (erasure, FR-018).
        operator: Resolved operator identity for the audit row.
        reason: Non-empty deletion reason (enforced by the audit writer).
        triggering_stage: Lifecycle stage that triggered the snapshot
            (e.g. ``purge_video``, ``retention_sweep``).
        timestamp: ISO-8601 UTC timestamp for the snapshot row.

    Returns:
        :class:`Tier2Counts` ``{'rows', 'reviews_cleared'}``.
    """
    if not comparison_ids:
        return {"rows": 0, "reviews_cleared": 0}

    id_placeholders = ", ".join("?" for _ in comparison_ids)

    if snapshot_decisions:
        snapshot_rows = conn.execute(
            "SELECT id, source_video_id, target_video_id, review_status, "
            f"reviewed_at, reviewed_by FROM comparison_results "
            f"WHERE id IN ({id_placeholders})",
            comparison_ids,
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
        f"DELETE FROM comparison_results WHERE id IN ({id_placeholders})",
        comparison_ids,
    )
    rows = cur.rowcount

    reviews_cleared = _clean_admin_review_status(comparison_ids)

    return {"rows": rows, "reviews_cleared": reviews_cleared}


def _clean_admin_review_status(affected_ids: list[int]) -> int:
    """Best-effort delete ``reuse_review_status`` rows in ``admin.db``.

    The web admin database is optional when the lifecycle CLI runs
    standalone, so a missing ``admin.db`` is skipped silently (returns
    ``0``) and is never created as a side effect. The cleanup is also
    best-effort against connection/lock failures: if ``admin.db`` exists
    but cannot be opened or written (e.g. the admin web UI holds a write
    lock concurrently), the ``sqlite3.OperationalError`` is caught, a
    warning is logged, and ``0`` is returned — the caller's Tier 2
    deletion of the authoritative ``content_reuse.db`` rows must not be
    aborted by a stale row in the optional mirror table.

    Args:
        affected_ids: Comparison ids whose review-status rows should be
            removed. ``pair_id`` in ``admin.db`` is the string form of
            these ids.

    Returns:
        Number of ``reuse_review_status`` rows deleted (``0`` when
        ``admin.db`` is absent or its cleanup failed).
    """
    if not affected_ids:
        return 0
    if not admin_db.db_path().is_file():
        return 0

    pair_ids = [str(i) for i in affected_ids]
    placeholders = ", ".join("?" for _ in pair_ids)
    try:
        conn = admin_db.connect()
        try:
            with conn:
                cur = conn.execute(
                    "DELETE FROM reuse_review_status "
                    f"WHERE pair_id IN ({placeholders})",
                    pair_ids,
                )
            return cur.rowcount
        finally:
            conn.close()
    except sqlite3.OperationalError as exc:
        logger.warning(
            "admin.db reuse_review_status cleanup skipped (best-effort): %s",
            exc,
        )
        return 0


def _delete_video_metadata(conn: sqlite3.Connection, video_id: str) -> int:
    """Delete the ``video_metadata`` row for ``video_id`` (parameterized).

    Used ONLY by ``--tier all`` — complete erasure of the video's
    identity/PII (title, published_at, mp4_relative_path). ``raw`` and
    ``analysis`` tiers preserve this row so the video can be re-derived
    or cleaned up at the source. Idempotent: an already-absent row
    reports ``0``.

    The caller owns the transaction: this executes the ``DELETE`` but
    does NOT commit.

    Args:
        conn: Open connection to the department ``content_reuse.db``.
        video_id: Video whose metadata row is removed.

    Returns:
        Number of rows deleted (``0`` or ``1``).
    """
    cur = conn.execute(
        "DELETE FROM video_metadata WHERE video_id = ?", (video_id,)
    )
    return cur.rowcount


def _scrub_reports_exports(dept_dir: Path, video_id: str) -> int:
    """Remove regenerable report/export files referencing ``video_id``.

    Scope is strictly the department's ``03_report`` subtree (HTML
    reports under ``content/v2`` and export CSV/XLSX/JSON under
    ``exports/``). A file matches when ``video_id`` appears as a substring
    of its filename OR as a token-bounded occurrence in its byte content.
    The content match uses ``[A-Za-z0-9_-]`` token boundaries so a
    ``video_id`` that is merely a substring of a longer id-like token in
    an unrelated file is NOT a match (avoids deleting in the wrong
    direction). A file that cannot be read is skipped (not a match). Each
    candidate is path-containment checked against ``03_report`` to defeat
    symlink escape before it is unlinked. Idempotent: a missing tree or
    already-removed files report ``0``.

    This NEVER touches the DB, ``.bak`` backups, or transcript JSONs —
    Tier 1 owns those (FR-017: backups are preserved + re-encrypted).

    Args:
        dept_dir: The department's ``data/<alias>`` directory.
        video_id: Video whose regenerable artifacts are removed.

    Returns:
        Number of files unlinked.
    """
    report_root = dept_dir / "03_report"
    if not report_root.is_dir():
        return 0

    needle = video_id.encode()
    # Token-bounded content matcher: the video_id must stand alone (not be
    # a substring of a longer id-like token) to count as content residue.
    content_re = re.compile(
        rb"(?<![A-Za-z0-9_-])" + re.escape(needle) + rb"(?![A-Za-z0-9_-])"
    )
    removed = 0
    for path in report_root.rglob("*"):
        if not path.is_file():
            continue

        if video_id in path.name:
            matched = True
        else:
            try:
                matched = content_re.search(path.read_bytes()) is not None
            except OSError:
                continue

        if not matched:
            continue

        # Symlink-escape guard: the candidate must resolve inside the
        # 03_report tree. A path that points outside raises ValueError.
        _check_path_containment(path, [report_root])
        path.unlink(missing_ok=True)
        removed += 1

    return removed


def _video_present(conn: sqlite3.Connection, video_id: str) -> bool:
    """Return whether ``video_id`` appears anywhere in one department DB.

    Searches ``video_metadata`` (PK), ``processing_status`` (PK), and the
    four ``comparison_results`` id columns — the union used by FR-003 to
    decide a purge has a real target.

    Args:
        conn: Open connection to the department ``content_reuse.db``.
        video_id: Video to look for.

    Returns:
        ``True`` if at least one row references the video.
    """
    if conn.execute(
        "SELECT 1 FROM video_metadata WHERE video_id = ? LIMIT 1", (video_id,)
    ).fetchone():
        return True
    if conn.execute(
        "SELECT 1 FROM processing_status WHERE video_id = ? LIMIT 1",
        (video_id,),
    ).fetchone():
        return True
    if conn.execute(
        f"SELECT 1 FROM comparison_results WHERE {_FOUR_COL_MATCH} LIMIT 1",
        (video_id, video_id, video_id, video_id),
    ).fetchone():
        return True
    return False


def _resolve_target_dbs(
    data_dir: Path, department: str | None
) -> list[Path]:
    """Return the department ``content_reuse.db`` path(s) to operate on.

    Args:
        data_dir: Root ``data/`` directory.
        department: Specific department alias, or ``None`` to scan every
            department (D-6).

    Returns:
        List of existing ``content_reuse.db`` paths (possibly empty when
        a named department has no DB yet).
    """
    if department is not None:
        db_path = (
            data_dir / department / "02_analyze" / "content"
            / "content_reuse.db"
        )
        return [db_path] if db_path.is_file() else []
    return _discover_dbs(data_dir)


def _checkpoint_truncate_or_raise(
    conn: sqlite3.Connection, db_path: Path, *, attempts: int = 3
) -> None:
    """Run ``wal_checkpoint(TRUNCATE)`` and refuse to proceed if busy.

    ``PRAGMA wal_checkpoint(TRUNCATE)`` returns one row
    ``(busy, log_frames, checkpointed_frames)``. A non-zero ``busy``
    means another connection holds a read transaction (typically the
    admin web UI), so the WAL is NOT fully truncated and video_id / PII
    bytes survive in the ``-wal`` sidecar. For the zero-trace tier that
    must never be reported as success — we retry a few times and then
    raise :class:`ZeroTraceError` (CLI → exit 1).

    Args:
        conn: Open connection to the department DB.
        db_path: Path to the DB (for the operator-facing message).
        attempts: Maximum checkpoint attempts before giving up.

    Raises:
        ZeroTraceError: The checkpoint stayed busy across all attempts.
    """
    busy = 1
    for _ in range(attempts):
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        # row may be None on a non-WAL DB; treat that as fully flushed.
        busy = row[0] if row else 0
        if busy == 0:
            return
    raise ZeroTraceError(
        f"Cannot guarantee zero-trace for {db_path}: WAL checkpoint stayed "
        "busy (another connection holds a read transaction). Close other "
        "connections to the database (stop the admin web UI) and retry."
    )


def purge_video(
    video_id: str,
    tier: str,
    reason: str,
    operator: str,
    *,
    department: str | None = None,
    data_dir: Path,
) -> PurgeVideoResult:
    """Purge one video across the relevant department database(s).

    Orchestrates the shared Tier primitives (data-model §2). For each
    target DB the dept-DB transaction is committed atomically; counts are
    aggregated across DBs and a single ``purge_video`` audit row is
    appended for the whole invocation.

    Boundaries:
        ``reason`` must be non-empty and ``tier`` must be one of
        ``{'raw', 'analysis', 'all'}`` (validated at the CLI boundary;
        re-checked here for direct callers). If ``video_id`` is present
        in no target DB, :class:`VideoNotFoundError` is raised before any
        deletion (FR-003).

    Tier semantics:
        - ``raw``: Tier 1 only (rows + transcripts + parquet rows).
        - ``analysis``: Tier 2 only, snapshotting non-UNREVIEWED verdicts
          first (FR-018).
        - ``all``: Tier 1 + Tier 2 (NO snapshot — complete erasure) +
          ``03_report`` scrub + ``video_metadata`` row.

    Idempotency:
        Already-absent rows/files count as ``0``, never an error (FR-004).

    Args:
        video_id: Target YouTube video id.
        tier: ``'raw'`` | ``'analysis'`` | ``'all'``.
        reason: Non-empty deletion reason (audited).
        operator: Resolved operator identity (audited).
        department: Specific department alias, or ``None`` to scan all.
        data_dir: Root ``data/`` directory.

    Returns:
        :class:`PurgeVideoResult` ``{'t1_rows', 't2_rows',
        'files_removed', 'result'}``.

    Raises:
        ValueError: ``reason`` is empty or ``tier`` is unknown.
        VideoNotFoundError: ``video_id`` is absent from every target DB.
        ZeroTraceError: ``--tier all`` could not flush the WAL (busy
            checkpoint) so byte-level zero-trace cannot be guaranteed.
    """
    if not reason or not reason.strip():
        raise ValueError(
            "reason must be a non-empty string; deletion without a "
            "recorded reason is refused"
        )
    if tier not in ("raw", "analysis", "all"):
        raise ValueError(
            f"tier must be one of 'raw', 'analysis', 'all'; got {tier!r}"
        )

    timestamp = datetime.now(UTC).isoformat()
    db_paths = _resolve_target_dbs(data_dir, department)

    found = False
    for db_path in db_paths:
        conn = sqlite3.connect(str(db_path))
        try:
            if _video_present(conn, video_id):
                found = True
                break
        finally:
            conn.close()

    if not found:
        raise VideoNotFoundError(
            f"Video '{video_id}' not found in any department database"
        )

    t1_rows = 0
    t2_rows = 0
    files_removed = 0
    result = "success"

    for db_path in db_paths:
        dept_dir = db_path.parent.parent.parent  # data/<alias>/...content/db
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA foreign_keys = ON")
        # SC-1/FR-007 zero-trace: secure_delete zeroes deleted cell
        # content (incl. WAL frames) so the video_id and video_metadata
        # PII cannot be recovered from freed pages. Set BEFORE any DELETE.
        conn.execute("PRAGMA secure_delete = ON")
        try:
            # FR-017: ensure sibling .bak backups stay encrypted; never
            # delete them. Run before deletion so a key error aborts the
            # DB before any rows are touched.
            encrypt_existing_plaintext_backups(db_path)

            if tier in ("raw", "all"):
                t1 = _delete_tier1(conn, video_id, dept_dir=dept_dir)
                t1_rows += t1["rows"]
                files_removed += t1["files"]

            if tier in ("analysis", "all"):
                t2 = _delete_tier2(
                    conn,
                    video_id,
                    snapshot_decisions=(tier != "all"),
                    operator=operator,
                    reason=reason,
                    triggering_stage="purge_video",
                    timestamp=timestamp,
                )
                t2_rows += t2["rows"]

            if tier == "all":
                files_removed += _scrub_reports_exports(dept_dir, video_id)
                _delete_video_metadata(conn, video_id)

            conn.commit()

            # --tier all is complete erasure: flush the WAL into the main
            # file and shrink it so NO residue (freed pages, WAL frames)
            # survives the byte-grep gate (SC-1, quickstart.md:30). The
            # busy-aware checkpoint refuses (ZeroTraceError) rather than
            # reporting success when the WAL cannot be truncated. VACUUM
            # rewrites the whole DB and must run outside a transaction.
            # It operates only on the live DB — the encrypted .bak is
            # untouched (FR-017). raw/analysis intentionally keep video
            # identity, so they skip VACUUM.
            if tier == "all":
                _checkpoint_truncate_or_raise(conn, db_path)
                conn.execute("VACUUM")
        except (sqlite3.Error, OSError):
            # Expected runtime faults (DB I/O, filesystem) degrade this
            # DB to a partial result; the aggregate audit row is still
            # written once. A path-containment ValueError (symlink-escape
            # — a security signal) and any unexpected exception are NOT
            # swallowed: they propagate so the CLI maps them to exit 1.
            conn.rollback()
            result = "partial"
            logger.exception(
                "purge_video failed for db %s; transaction rolled back",
                db_path,
            )
        finally:
            conn.close()

    append_deletion_audit(
        "purge_video",
        {
            "timestamp": timestamp,
            "operator": operator,
            "video_id": video_id,
            "department": department or "*",
            "tier": tier,
            "reason": reason,
            "t1_rows": t1_rows,
            "t2_rows": t2_rows,
            "files_removed": files_removed,
            "result": result,
        },
    )

    return {
        "t1_rows": t1_rows,
        "t2_rows": t2_rows,
        "files_removed": files_removed,
        "result": result,
    }


def _resolve_professor_videos_in_db(
    conn: sqlite3.Connection, name: str
) -> tuple[bool, list[str]]:
    """Resolve a professor display_name to video ids within ONE department DB.

    Walks the attribution chain with a single parameterized join:
    ``professor_pool.display_name`` → ``professor_id`` →
    ``professor_pool_membership.channel_alias`` →
    ``channel_metadata.channel_id`` → ``video_metadata.video_id``. Scoping
    by the professor's own ``channel_alias`` set is what naturally excludes
    videos that belong only to other professors' channels (FR-013a).

    Args:
        conn: Open connection to the department ``content_reuse.db``.
        name: Professor ``display_name`` to resolve.

    Returns:
        ``(exists, video_ids)``. ``exists`` is ``True`` if at least one
        ``professor_pool`` row carries ``display_name == name`` (even with
        zero attributed videos).
    """
    exists = (
        conn.execute(
            "SELECT 1 FROM professor_pool WHERE display_name = ? LIMIT 1",
            (name,),
        ).fetchone()
        is not None
    )
    if not exists:
        return False, []

    rows = conn.execute(
        "SELECT vm.video_id "
        "FROM professor_pool pp "
        "JOIN professor_pool_membership ppm "
        "  ON ppm.professor_id = pp.professor_id "
        "JOIN channel_metadata cm "
        "  ON cm.channel_alias = ppm.channel_alias "
        "JOIN video_metadata vm "
        "  ON vm.channel_id = cm.channel_id "
        "WHERE pp.display_name = ?",
        (name,),
    ).fetchall()
    return True, [r[0] for r in rows]


def resolve_professor_videos(
    name: str, *, data_dir: Path
) -> tuple[bool, list[str]]:
    """Resolve a professor display_name to attributed video ids (all depts).

    ``purge-professor`` has no ``--department``, so every per-department
    ``content_reuse.db`` under ``data_dir`` is scanned and the results are
    unioned. The attribution chain per DB is
    ``professor_pool.display_name`` → ``professor_id`` →
    ``professor_pool_membership.channel_alias`` →
    ``channel_metadata.channel_id`` → ``video_metadata.video_id``. The
    chain scopes naturally to the named professor's own channels, so a
    video attributed only to another professor is never returned
    (FR-013a). All SQL is parameterized.

    Args:
        name: Professor ``display_name``.
        data_dir: Root ``data/`` directory.

    Returns:
        ``(professor_exists, video_ids)``. ``professor_exists`` is ``True``
        when ``name`` matches a ``professor_pool`` row in ANY DB (even with
        zero attributed videos). ``video_ids`` is deduped and sorted.
    """
    exists = False
    ids: set[str] = set()
    for db_path in _discover_dbs(data_dir):
        conn = sqlite3.connect(str(db_path))
        try:
            db_exists, db_ids = _resolve_professor_videos_in_db(conn, name)
        finally:
            conn.close()
        exists = exists or db_exists
        ids.update(db_ids)
    return exists, sorted(ids)


def purge_professor(
    name: str,
    tier: str,
    reason: str,
    operator: str,
    *,
    data_dir: Path,
) -> PurgeProfessorResult:
    """Purge one professor's derived/analysis data across all departments.

    Resolves the professor's attributed video ids (:func:`resolve_professor_videos`)
    and delegates each to :func:`purge_video` with ``department=None`` so the
    right department DB is discovered. Tier 3 records (HTML reports, exports,
    and the deletion-audit CSV) are never touched by ``raw``/``analysis`` and
    ``video_metadata`` identity is preserved — the structural guarantee behind
    SC-4. The deletion-audit grows: each delegated ``purge_video`` writes its
    own row and this function appends exactly one aggregate ``purge_professor``
    row.

    Boundaries:
        ``tier`` must be ``'raw'`` or ``'analysis'`` — ``'all'`` is refused
        (the bulk Tier 3 erasure path is intentionally unavailable here,
        FR-012). ``reason`` must be non-empty. If ``name`` matches no
        professor, :class:`ProfessorNotFoundError` is raised before any
        deletion (FR-003). A professor with zero attributed videos is not an
        error: a zero-video result is returned (the CLI reports it + exits 0).

    Concurrency:
        If a video vanishes between resolution and its delegated purge (a
        concurrent ``purge-video --tier all``), the resulting
        :class:`VideoNotFoundError` is swallowed and the id is skipped
        (logged at WARNING) — an already-gone video is idempotent per
        FR-004. It still counts toward ``videos_affected`` and the aggregate
        ``result`` stays ``'success'`` (the desired post-condition is met);
        ``'partial'`` is reserved for genuine delegated-purge faults. The
        aggregate ``purge_professor`` audit row is always written (SC-3).

    Args:
        name: Professor ``display_name``.
        tier: ``'raw'`` (Tier 1) or ``'analysis'`` (Tier 2 with FR-018
            snapshot of non-UNREVIEWED verdicts).
        reason: Non-empty deletion reason (audited).
        operator: Resolved operator identity (audited).
        data_dir: Root ``data/`` directory.

    Returns:
        :class:`PurgeProfessorResult` ``{'videos_affected', 't1_rows',
        't2_rows', 'result'}``.

    Raises:
        ValueError: ``reason`` is empty or ``tier`` is not ``raw``/``analysis``.
        ProfessorNotFoundError: ``name`` matches no ``professor_pool`` row.
    """
    if not reason or not reason.strip():
        raise ValueError(
            "reason must be a non-empty string; deletion without a "
            "recorded reason is refused"
        )
    if tier not in ("raw", "analysis"):
        raise ValueError(
            "tier must be 'raw' or 'analysis' for purge_professor "
            f"('all' is refused — bulk Tier 3 erasure is unavailable); got {tier!r}"
        )

    exists, video_ids = resolve_professor_videos(name, data_dir=data_dir)
    if not exists:
        raise ProfessorNotFoundError(
            f"No professor named '{name}' found in any department database"
        )

    timestamp = datetime.now(UTC).isoformat()
    t1_rows = 0
    t2_rows = 0
    result = "success"

    for video_id in video_ids:
        try:
            vr = purge_video(
                video_id,
                tier,
                reason,
                operator,
                department=None,
                data_dir=data_dir,
            )
        except VideoNotFoundError:
            # TOCTOU: a concurrent ``purge-video --tier all`` removed this
            # video between resolution and this loop. Per FR-004 a vanished
            # video is idempotently already-gone, not a fault — the
            # aggregate result stays ``success`` (this is the post-condition
            # purge_professor wanted). It still counts toward
            # ``videos_affected`` (contributing 0 rows) so the audit row
            # reflects every id we set out to purge. We must NOT propagate:
            # that would skip the mandatory aggregate audit row (SC-3).
            logger.warning(
                "purge_professor: video %s vanished between resolution and "
                "purge (skip)",
                video_id,
            )
            continue
        t1_rows += vr["t1_rows"]
        t2_rows += vr["t2_rows"]
        if vr["result"] != "success":
            result = "partial"

    append_deletion_audit(
        "purge_professor",
        {
            "timestamp": timestamp,
            "operator": operator,
            "professor": name,
            "tier": tier,
            "reason": reason,
            "videos_affected": len(video_ids),
            "t1_rows": t1_rows,
            "t2_rows": t2_rows,
            "result": result,
        },
    )

    return {
        "videos_affected": len(video_ids),
        "t1_rows": t1_rows,
        "t2_rows": t2_rows,
        "result": result,
    }
