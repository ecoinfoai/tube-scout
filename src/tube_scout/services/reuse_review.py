"""Operator review workflow service layer (T050 + T051 + T052).

Spec 023 Phase 5 US3 — single source of truth for review state
transitions, phrase whitelist registration, and baseline corpus seed
registration. Per Constitution Principle IV, the admin web UI POST
handlers + any future ``reuse review`` CLI command share this module
so the state machine is enforced in one place.

Boundary contract:
    - Inputs validated at the service entry point (boundary §3.2.1).
    - All writes commit synchronously and run inside a single
      transaction per call so partial state cannot leak.
    - ``ValueError`` is the diagnostic for invalid input (unknown pair,
      illegal state transition); the route handler maps it to 422.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from tube_scout.models.reuse_v2 import (
    BaselineCorpusSeed,
    PhraseWhitelistEntry,
    ReviewAction,
)
from tube_scout.services.phrase_whitelist import normalize_phrase

__all__ = [
    "apply_review_action",
    "register_baseline_seed",
    "register_phrase_whitelist",
]


# State machine encoded per data-model.md §6.1. The transition table
# maps (current_status, action) → next_status. Combinations absent from
# the table are illegal and raise ValueError.
_TRANSITIONS: Final[dict[tuple[str, str], str]] = {
    ("UNREVIEWED", "mark_fp"): "FALSE_POSITIVE",
    ("UNREVIEWED", "mark_confirmed"): "CONFIRMED_DUPLICATE",
    ("UNREVIEWED", "mark_pending"): "PENDING",
    ("PENDING", "mark_fp"): "FALSE_POSITIVE",
    ("PENDING", "mark_confirmed"): "CONFIRMED_DUPLICATE",
    ("CONFIRMED_DUPLICATE", "unreview"): "UNREVIEWED",
    ("FALSE_POSITIVE", "unreview"): "UNREVIEWED",
}


def _now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat()


_logger = logging.getLogger(__name__)


def _append_review_change_audit(
    db_path: Path,
    *,
    pair_id: int,
    department_alias: str,
    old_status: str,
    new_status: str,
    action: str,
    user: str,
) -> None:
    """Append one ``review_change`` audit row next to the department DB.

    Privacy audit H-3 (2026-06-13): ``comparison_results`` only holds the
    *latest* review verdict (last-write-wins UPDATE), so the append-only
    audit CSV is the transition history — who moved which pair from
    which status to which, and when. Audit failure never aborts the
    review itself (warning only).
    """
    try:
        from tube_scout.services.audit_writer import AuditWriter

        # {state}/departments/{alias}/02_analyze/content/content_reuse.db
        # → parents[2] is the department directory.
        AuditWriter(db_path.parents[2]).append_row(
            "review_change",
            {
                "pair_id": pair_id,
                "department": department_alias,
                "old_status": old_status,
                "new_status": new_status,
                "action": action,
                "result": "success",
                "reason": "operator_review",
                "user": user,
                "timestamp": _now_iso(),
            },
        )
    except OSError as exc:
        _logger.warning(
            "review_change audit row not written for pair_id=%s (%s)",
            pair_id,
            exc,
        )


def apply_review_action(
    *,
    db_path: Path,
    pair_id: int,
    department_alias: str,
    user: str,
    action: ReviewAction,
) -> None:
    """Apply an operator review action to a comparison pair.

    Per data-model.md §6.1 the transition table is:

    .. code-block:: text

        UNREVIEWED          --mark_fp--------->  FALSE_POSITIVE
        UNREVIEWED          --mark_confirmed-->  CONFIRMED_DUPLICATE
        UNREVIEWED          --mark_pending---->  PENDING
        PENDING             --mark_fp--------->  FALSE_POSITIVE
        PENDING             --mark_confirmed-->  CONFIRMED_DUPLICATE
        CONFIRMED_DUPLICATE --unreview-------->  UNREVIEWED
        FALSE_POSITIVE      --unreview-------->  UNREVIEWED

    On ``unreview`` the ``reviewed_at`` / ``reviewed_by`` audit columns
    are cleared so a future re-review starts from a clean slate.

    Args:
        db_path: Path to the department's ``content_reuse.db``.
        pair_id: ``comparison_results.id`` of the pair under review.
        department_alias: Department alias (auditing only — the route
            handler enforces ownership before calling this service).
        user: Session username (recorded in ``reviewed_by``).
        action: Validated :class:`ReviewAction` POST body.

    Raises:
        ValueError: ``pair_id`` does not exist or the transition is
            illegal for the current ``review_status``.
    """
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT review_status FROM comparison_results WHERE id = ?",
            (pair_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"comparison_results pair_id={pair_id!r} not found")

        current_status = row["review_status"] or "UNREVIEWED"
        key = (current_status, action.action)
        next_status = _TRANSITIONS.get(key)
        if next_status is None:
            raise ValueError(
                "invalid transition: "
                f"current={current_status!r} action={action.action!r}"
            )

        if action.action == "unreview":
            conn.execute(
                "UPDATE comparison_results "
                "SET review_status = ?, reviewed_at = NULL, reviewed_by = NULL "
                "WHERE id = ?",
                (next_status, pair_id),
            )
        else:
            conn.execute(
                "UPDATE comparison_results "
                "SET review_status = ?, reviewed_at = ?, reviewed_by = ? "
                "WHERE id = ?",
                (next_status, _now_iso(), user, pair_id),
            )
        conn.commit()
    finally:
        conn.close()

    _append_review_change_audit(
        db_path,
        pair_id=pair_id,
        department_alias=department_alias,
        old_status=current_status,
        new_status=next_status,
        action=action.action,
        user=user,
    )


def register_phrase_whitelist(
    *,
    db_path: Path,
    entry: PhraseWhitelistEntry,
    user: str,
) -> None:
    """Insert a phrase whitelist row into the spec 011 권위 table.

    The Pydantic ``phrase_normalized`` field is the *operator-typed*
    text; this service runs it through
    :func:`services.phrase_whitelist.normalize_phrase` before inserting
    so the resulting row matches the spec 011 layer-D matching contract.
    The original (un-normalized) input is preserved as ``phrase_raw``
    for the audit trail.

    Args:
        db_path: Path to the department's ``content_reuse.db``.
        entry: Validated :class:`PhraseWhitelistEntry` POST body.
        user: Session username (recorded in ``registered_by``).
    """
    raw_text = entry.phrase_normalized
    normalized = normalize_phrase(raw_text)
    reason = entry.note or "operator-registered (admin web UI)"

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO phrase_whitelist "
            "(professor_id, phrase_normalized, phrase_raw, reason, "
            "registered_at, registered_by) VALUES (?, ?, ?, ?, ?, ?)",
            (
                entry.professor_id,
                normalized,
                raw_text,
                reason,
                _now_iso(),
                user,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def register_baseline_seed(
    *,
    db_path: Path,
    seed: BaselineCorpusSeed,
    user: str,
) -> None:
    """Insert a manually-registered baseline corpus seed row.

    Bootstrap-inserted rows carry ``seeded=1``; operator-registered
    seeds carry ``seeded=0`` so subsequent bootstrap runs do not
    overwrite human-curated entries.

    The Pydantic ``weight`` field accepts a float in ``[0.0, 10.0]``;
    spec 011 권위 ``baseline_corpus`` schema does not store float
    weights, so the value is rounded up to an ``occurrences`` integer
    (semantic: stronger seeds count more times during bootstrap merge).
    The ``note`` is preserved as the ``phrase_raw`` audit text only when
    the operator left ``phrase_normalized`` unchanged; otherwise the raw
    operator-typed text takes precedence so an admin can read back
    exactly what they entered.

    Args:
        db_path: Path to the department's ``content_reuse.db``.
        seed: Validated :class:`BaselineCorpusSeed` POST body.
        user: Session username (recorded in ``registered_by``).
    """
    raw_text = seed.phrase_normalized
    normalized = normalize_phrase(raw_text)
    occurrences = max(1, int(round(seed.weight)))

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO baseline_corpus "
            "(professor_id, phrase_normalized, phrase_raw, occurrences, "
            "source_video_ids, seeded, registered_at, registered_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                seed.professor_id,
                normalized,
                raw_text,
                occurrences,
                None,
                0,
                _now_iso(),
                user,
            ),
        )
        conn.commit()
    finally:
        conn.close()
