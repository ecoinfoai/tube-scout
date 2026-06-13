"""Append-only deletion audit CSV for spec 025 (FR-001, FR-002, SC-3, SC-4).

Single canonical file at ``get_state_dir()/audit/deletion-audit.csv``.
``stage`` is a column — all lifecycle commands share one file.
Durability contract: POSIX flock(LOCK_EX) + 0o600 + header written once.
"""

from __future__ import annotations

import csv
import getpass
import os
from pathlib import Path

from tube_scout.web.paths import get_state_dir

# ─── Stage fieldnames (spec 025, data-model §4) ───────────────────────────────

_PURGE_VIDEO_FIELDNAMES: tuple[str, ...] = (
    "timestamp",
    "operator",
    "stage",
    "video_id",
    "department",
    "tier",
    "reason",
    "t1_rows",
    "t2_rows",
    "files_removed",
    "result",
)

_PURGE_PROFESSOR_FIELDNAMES: tuple[str, ...] = (
    "timestamp",
    "operator",
    "stage",
    "professor",
    "tier",
    "reason",
    "videos_affected",
    "t1_rows",
    "t2_rows",
    "result",
)

_RETENTION_SWEEP_FIELDNAMES: tuple[str, ...] = (
    "timestamp",
    "operator",
    "stage",
    "department",
    "dry_run",
    "tier1_deleted",
    "tier2_deleted",
    "tier3_reported",
    "reason",
    "result",
)

_SOURCE_CLEANUP_FIELDNAMES: tuple[str, ...] = (
    "timestamp",
    "operator",
    "stage",
    "department",
    "candidate_count",
    "deleted_count",
    "reclaimed_bytes",
    "reason",
    "result",
)

_REVIEW_SNAPSHOT_FIELDNAMES: tuple[str, ...] = (
    "timestamp",
    "operator",
    "stage",
    "pair_id",
    "source_video_id",
    "target_video_id",
    "review_status",
    "reviewed_at",
    "reviewed_by",
    "triggering_stage",
    "reason",
)

STAGE_FIELDNAMES: dict[str, tuple[str, ...]] = {
    "purge_video": _PURGE_VIDEO_FIELDNAMES,
    "purge_professor": _PURGE_PROFESSOR_FIELDNAMES,
    "retention_sweep": _RETENTION_SWEEP_FIELDNAMES,
    "source_cleanup": _SOURCE_CLEANUP_FIELDNAMES,
    "review_snapshot": _REVIEW_SNAPSHOT_FIELDNAMES,
}

# Union of all stage-specific columns, ordered: common prefix first then extras.
# Used as the single CSV header so every stage can append to one file
# with extrasaction='ignore'. New stage columns extend this set in the same PR.
_CANONICAL_FIELDNAMES: tuple[str, ...] = (
    "timestamp",
    "operator",
    "stage",
    "reason",
    "result",
    # purge_video extras
    "video_id",
    "department",
    "tier",
    "t1_rows",
    "t2_rows",
    "files_removed",
    # purge_professor extras
    "professor",
    "videos_affected",
    # retention_sweep extras
    "dry_run",
    "tier1_deleted",
    "tier2_deleted",
    "tier3_reported",
    # source_cleanup extras
    "candidate_count",
    "deleted_count",
    "reclaimed_bytes",
    # review_snapshot extras
    "pair_id",
    "source_video_id",
    "target_video_id",
    "review_status",
    "reviewed_at",
    "reviewed_by",
    "triggering_stage",
)


def _flock_ex(fd: int) -> None:
    """Acquire exclusive POSIX flock; no-op on non-POSIX platforms."""
    try:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)
    except ImportError:
        pass


def _flock_un(fd: int) -> None:
    """Release POSIX flock; no-op on non-POSIX platforms."""
    try:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)
    except ImportError:
        pass


def resolve_operator(override: str | None) -> str:
    """Resolve operator identity with three-tier fallback.

    Priority: explicit override → $TUBE_SCOUT_OPERATOR → getpass.getuser().
    Empty or whitespace-only values at each tier are treated as absent and
    fall through to the next tier. A fully resolved empty string is rejected.

    Args:
        override: Caller-supplied operator name, or None.

    Returns:
        Non-empty operator string.

    Raises:
        ValueError: If the resolved operator is empty after all fallbacks.
    """
    if override and override.strip():
        return override.strip()

    env_val = os.environ.get("TUBE_SCOUT_OPERATOR", "").strip()
    if env_val:
        return env_val

    system_user = getpass.getuser()
    if system_user:
        return system_user

    raise ValueError(
        "operator resolved to empty string: supply --operator, "
        "set $TUBE_SCOUT_OPERATOR, or ensure getpass.getuser() returns a value"
    )


def append_deletion_audit(stage: str, row: dict) -> None:
    """Append one deletion audit row to ``get_state_dir()/audit/deletion-audit.csv``.

    Design: single canonical CSV file; ``stage`` is a column. The header is the
    union of all stage-specific columns (``_CANONICAL_FIELDNAMES``); per-stage
    unknown columns are silently dropped via ``extrasaction='ignore'``.

    Durability: POSIX ``flock(LOCK_EX)`` + ``os.open`` mode ``0o600`` +
    header written only when the file is empty, decided from ``os.fstat`` under
    the exclusive lock (no pre-lock existence check — closes a TOCTOU race).

    Args:
        stage: Lifecycle stage key. Must be in STAGE_FIELDNAMES; unknown value
            raises ``KeyError`` (boundary fail-fast).
        row: Audit row dict. Must contain a non-empty ``reason`` value;
            missing or empty ``reason`` raises ``ValueError`` (FR-001 double-defense).
            ``timestamp`` must be provided by the caller as ISO-8601 UTC.
            Extra keys beyond ``_CANONICAL_FIELDNAMES`` are silently ignored.

    Raises:
        KeyError: ``stage`` is not in the known stage vocabulary.
        ValueError: ``row['reason']`` is absent or empty.
    """
    if stage not in STAGE_FIELDNAMES:
        valid = sorted(STAGE_FIELDNAMES)
        raise KeyError(
            f"Unknown deletion audit stage: {stage!r}. Valid stages: {valid}"
        )

    reason = row.get("reason", "")
    if not reason or not str(reason).strip():
        raise ValueError(
            f"row['reason'] must be a non-empty string for stage {stage!r}"
        )

    audit_dir = get_state_dir() / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
    audit_path = audit_dir / "deletion-audit.csv"

    row_with_stage = {**row, "stage": stage}

    fd = os.open(
        str(audit_path),
        os.O_CREAT | os.O_WRONLY | os.O_APPEND,
        0o600,
    )
    try:
        _flock_ex(fd)
        # Decide header-need under the exclusive lock to close a TOCTOU race:
        # a pre-lock existence check lets two processes both write the header.
        write_header = os.fstat(fd).st_size == 0
        with os.fdopen(fd, "a", newline="", encoding="utf-8", closefd=False) as f:
            writer = csv.DictWriter(
                f, fieldnames=_CANONICAL_FIELDNAMES, extrasaction="ignore"
            )
            if write_header:
                writer.writeheader()
            writer.writerow(row_with_stage)
    finally:
        _flock_un(fd)
        os.close(fd)
