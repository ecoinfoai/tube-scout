"""Department-level retention sweep (spec 025 US2 — FR-008~011, SC-2).

Expires Tier 1 (raw) and Tier 2 (analysis) data past their retention
windows in one department's ``content_reuse.db`` and reports — without
deleting — Tier 3 (records) files past their window.

Expiry semantics (data-model §2 ``retention-sweep``):

- **Tier 1 — video-level action, row-level judgment.** A video's Tier 1
  surface is expired only when the MAX of its per-table timestamps is
  before the Tier 1 cutoff, so a video with any recent Tier 1 activity is
  never over-deleted. The per-table timestamps consulted are
  ``processing_status`` ``COALESCE(fingerprinted_at, collected_at)``,
  ``fingerprint_hashes.created_at``, ``audio_fingerprint.extracted_at``,
  and ``quality_results.checked_at``. Each expired video is removed via
  the shared :func:`data_deletion._delete_tier1` primitive.
- **Tier 2 — row-level by comparison id.** Expired comparison rows are
  ``COALESCE(evaluated_at, created_at) < cutoff_tier2``; a single video
  may have both expired and non-expired comparisons, so deletion is keyed
  on the explicit expired ids via
  :func:`data_deletion._delete_comparison_ids` (snapshot of non-UNREVIEWED
  verdicts + ``match_spans`` cascade + ``admin.db`` cleanup).
- **Tier 3 — report-only (FR-008).** Report/export files under
  ``dept_dir/03_report`` older than the Tier 3 cutoff (by mtime) are
  counted and listed; NOTHING in Tier 3 is deleted. The deletion-audit
  CSV is never a target.

Transaction ownership: this is a standalone sweep (not composed into a
larger transaction like ``purge_video``), so it opens its own connection,
runs the deletes, commits once, and closes. ``dry_run`` computes all
candidates and audits the candidate counts but deletes nothing (FR-009).
The deletion reason is the fixed policy-enforcement string
``retention_expiry``. The sweep is idempotent — a re-run after a full
sweep finds nothing expired and reports zero.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict

from tube_scout.models.config import AppConfig, RetentionConfig
from tube_scout.services import data_deletion
from tube_scout.services.deletion_audit import append_deletion_audit
from tube_scout.storage.json_store import read_json

logger = logging.getLogger(__name__)

_REASON = "retention_expiry"

# Report/export file extensions whose mtime governs Tier 3 expiry.
_TIER3_SUFFIXES: frozenset[str] = frozenset({".html", ".csv", ".xlsx", ".json"})


class SweepCounts(TypedDict):
    """Counts returned by :func:`run`."""

    tier1_deleted: int
    tier2_deleted: int
    tier3_reported: int


def _parse_iso(value: str) -> datetime | None:
    """Parse an ISO-8601 timestamp to an aware UTC datetime.

    Naive timestamps (no offset) are assumed to be UTC, matching the
    repository's storage convention of UTC-only ISO-8601 TEXT columns.
    A value that cannot be parsed returns ``None`` so the caller can treat
    it as "no usable timestamp" rather than crashing the whole sweep.

    Args:
        value: Candidate ISO-8601 timestamp string.

    Returns:
        Aware UTC ``datetime``, or ``None`` if unparseable.
    """
    try:
        dt = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        logger.warning(
            "retention-sweep: unparseable timestamp %r treated as recent "
            "(not expired); inspect the DB column for corruption",
            value,
        )
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _resolve_thresholds(data_dir: Path) -> RetentionConfig:
    """Resolve retention thresholds from ``data_dir/config.json``.

    Honors the contract that thresholds come from ``RetentionConfig`` with
    a ``config.json`` override (``contracts/cli-retention-sweep.md``).
    Loads ``data_dir/config.json`` via the established ``read_json`` +
    ``AppConfig`` pattern and returns its ``settings.retention``; when no
    ``config.json`` is present (not every department sweep ships one) the
    built-in defaults (90/365/1825) are returned.

    Args:
        data_dir: Root ``data/`` directory.

    Returns:
        The deployment ``RetentionConfig`` (config override or defaults).
    """
    config_data = read_json(data_dir / "config.json")
    if config_data is None:
        return RetentionConfig()
    return AppConfig(**config_data).settings.retention


def _expired_tier1_video_ids(
    conn: sqlite3.Connection, cutoff: datetime
) -> list[str]:
    """Return video_ids whose MAX Tier-1 timestamp is before ``cutoff``.

    The per-video maximum is taken across the four Tier-1 tables (using
    ``COALESCE(fingerprinted_at, collected_at)`` for ``processing_status``).
    A video is expired only when every Tier-1 timestamp is older than the
    cutoff — i.e. its newest activity predates the window.

    Args:
        conn: Open connection to the department ``content_reuse.db``.
        cutoff: Tier-1 expiry boundary (aware UTC).

    Returns:
        Sorted list of expired video_ids.
    """
    per_video_max: dict[str, datetime] = {}

    def _fold(rows: list[tuple[str, str | None]]) -> None:
        for video_id, ts in rows:
            parsed = _parse_iso(ts) if ts is not None else None
            if parsed is None:
                # An unparseable / missing timestamp is treated as "recent"
                # (unknown age) so it can never trigger over-deletion.
                per_video_max[video_id] = cutoff
                continue
            current = per_video_max.get(video_id)
            if current is None or parsed > current:
                per_video_max[video_id] = parsed

    _fold(
        conn.execute(
            "SELECT video_id, COALESCE(fingerprinted_at, collected_at) "
            "FROM processing_status"
        ).fetchall()
    )
    _fold(
        conn.execute(
            "SELECT video_id, created_at FROM fingerprint_hashes"
        ).fetchall()
    )
    _fold(
        conn.execute(
            "SELECT video_id, extracted_at FROM audio_fingerprint"
        ).fetchall()
    )
    _fold(
        conn.execute(
            "SELECT video_id, checked_at FROM quality_results"
        ).fetchall()
    )

    return sorted(
        video_id
        for video_id, newest in per_video_max.items()
        if newest < cutoff
    )


def _expired_tier2_ids(
    conn: sqlite3.Connection, cutoff: datetime
) -> list[int]:
    """Return ``comparison_results`` ids past the Tier-2 cutoff.

    Expiry is ``COALESCE(evaluated_at, created_at) < cutoff``, evaluated in
    Python on parsed datetimes to avoid lexicographic pitfalls with mixed
    timezone suffixes.

    Args:
        conn: Open connection to the department ``content_reuse.db``.
        cutoff: Tier-2 expiry boundary (aware UTC).

    Returns:
        Sorted list of expired comparison row ids.
    """
    rows = conn.execute(
        "SELECT id, COALESCE(evaluated_at, created_at) FROM comparison_results"
    ).fetchall()
    expired: list[int] = []
    for cmp_id, ts in rows:
        parsed = _parse_iso(ts) if ts is not None else None
        if parsed is not None and parsed < cutoff:
            expired.append(cmp_id)
    return sorted(expired)


def _expired_tier3_files(dept_dir: Path, cutoff: datetime) -> list[Path]:
    """Return report/export files under ``03_report`` older than ``cutoff``.

    Report-only (FR-008): the caller never deletes these — they are listed
    for the operator's institutional-decision review. Only the documented
    report/export extensions are considered; mtime governs age.

    Args:
        dept_dir: The department's ``data/<alias>`` directory.
        cutoff: Tier-3 expiry boundary (aware UTC).

    Returns:
        Sorted list of expired Tier-3 file paths.
    """
    report_root = dept_dir / "03_report"
    if not report_root.is_dir():
        return []
    cutoff_ts = cutoff.timestamp()
    expired: list[Path] = []
    for path in report_root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in _TIER3_SUFFIXES:
            continue
        if path.stat().st_mtime < cutoff_ts:
            expired.append(path)
    return sorted(expired)


def run(
    department: str,
    *,
    dry_run: bool,
    thresholds: RetentionConfig,
    operator: str,
    data_dir: Path,
    now: datetime | None = None,
) -> SweepCounts:
    """Sweep one department's expired Tier 1 + Tier 2 data; report Tier 3.

    Opens the department's ``content_reuse.db``, computes expired Tier 1
    videos and Tier 2 comparison ids relative to ``now`` and ``thresholds``,
    and (when ``dry_run`` is ``False``) deletes them via the shared
    deletion primitives, committing once. Tier 3 files are counted but
    never deleted (FR-008). Exactly one ``retention_sweep`` audit row is
    appended (also for ``dry_run`` and for nothing-expired runs).

    Args:
        department: Department alias (subdirectory under ``data_dir``).
        dry_run: When ``True`` compute candidates and audit them but delete
            nothing (FR-009).
        thresholds: Per-tier retention windows in days.
        operator: Resolved operator identity (audited).
        data_dir: Root ``data/`` directory.
        now: Reference instant; defaults to ``datetime.now(UTC)``. Provided
            in tests for deterministic cutoffs.

    Returns:
        :class:`SweepCounts` with the (candidate or actual) counts. Counts
        reflect candidates under ``dry_run`` and actual deletions otherwise;
        ``tier3_reported`` is always a report-only count.
    """
    now = now or datetime.now(UTC)
    cutoff_tier1 = now - timedelta(days=thresholds.tier1_days)
    cutoff_tier2 = now - timedelta(days=thresholds.tier2_days)
    cutoff_tier3 = now - timedelta(days=thresholds.tier3_days)

    dept_dir = data_dir / department
    db_path = dept_dir / "02_analyze" / "content" / "content_reuse.db"

    timestamp = now.isoformat()

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        tier1_videos = _expired_tier1_video_ids(conn, cutoff_tier1)
        tier2_ids = _expired_tier2_ids(conn, cutoff_tier2)
        tier3_files = _expired_tier3_files(dept_dir, cutoff_tier3)

        tier1_deleted = len(tier1_videos)
        tier2_deleted = len(tier2_ids)
        tier3_reported = len(tier3_files)

        if not dry_run:
            for video_id in tier1_videos:
                data_deletion._delete_tier1(
                    conn, video_id, dept_dir=dept_dir
                )
            data_deletion._delete_comparison_ids(
                conn,
                tier2_ids,
                snapshot_decisions=True,
                operator=operator,
                reason=_REASON,
                triggering_stage="retention_sweep",
                timestamp=timestamp,
            )
            conn.commit()
    finally:
        conn.close()

    append_deletion_audit(
        "retention_sweep",
        {
            "timestamp": timestamp,
            "operator": operator,
            "department": department,
            "dry_run": "true" if dry_run else "false",
            "tier1_deleted": tier1_deleted,
            "tier2_deleted": tier2_deleted,
            "tier3_reported": tier3_reported,
            "reason": _REASON,
            "result": "success",
        },
    )

    return {
        "tier1_deleted": tier1_deleted,
        "tier2_deleted": tier2_deleted,
        "tier3_reported": tier3_reported,
    }
