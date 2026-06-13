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

# ─── Stage vocabulary + write schema (spec 025, data-model §4) ────────────────

_VALID_STAGES: frozenset[str] = frozenset({
    "purge_video",
    "purge_professor",
    "retention_sweep",
    "source_cleanup",
    "review_snapshot",
})

_VALID_RESULTS: frozenset[str] = frozenset({"success", "partial", "skip", "fail"})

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
        stage: Lifecycle stage key. Must be in ``_VALID_STAGES``; unknown value
            raises ``KeyError`` (boundary fail-fast).
        row: Audit row dict. Must contain a non-empty ``reason`` value;
            missing or empty ``reason`` raises ``ValueError`` (FR-001 double-defense).
            When ``result`` is present and non-empty it must be one of
            ``_VALID_RESULTS``; the ``review_snapshot`` stage has no ``result``
            column, so an absent/empty ``result`` is allowed.
            ``timestamp`` must be provided by the caller as ISO-8601 UTC.
            Extra keys beyond ``_CANONICAL_FIELDNAMES`` are silently ignored.

    Raises:
        KeyError: ``stage`` is not in the known stage vocabulary.
        ValueError: ``row['reason']`` is absent/empty, or ``row['result']`` is
            present but not in ``_VALID_RESULTS``.
    """
    if stage not in _VALID_STAGES:
        valid = sorted(_VALID_STAGES)
        raise KeyError(
            f"Unknown deletion audit stage: {stage!r}. Valid stages: {valid}"
        )

    reason = row.get("reason", "")
    if not reason or not str(reason).strip():
        raise ValueError(
            f"row['reason'] must be a non-empty string for stage {stage!r}"
        )

    result = row.get("result")
    if result not in (None, "") and result not in _VALID_RESULTS:
        raise ValueError(
            f"row['result'] must be one of {sorted(_VALID_RESULTS)}, got {result!r}"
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
