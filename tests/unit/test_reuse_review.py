"""Unit tests for ``services/reuse_review.py`` (T047 + T048).

Spec 023 Phase 5 US3 — operator review workflow service layer.

Coverage:
    * T047: ``apply_review_action`` state machine — 4 transitions
      (mark_fp, mark_confirmed, mark_pending, unreview).
    * T048: ``register_phrase_whitelist`` + ``register_baseline_seed``
      INSERT rows into the spec 011 권위 tables; ``phrase_normalized``
      is normalized via :func:`services.phrase_whitelist.normalize_phrase`.

These tests target the service layer directly (no HTTP) so the state
machine + DB writes are exercised in isolation. The integration tests
(T049) cover the POST handler + Pydantic validation + redirect.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tube_scout.models.reuse_v2 import (
    BaselineCorpusSeed,
    PhraseWhitelistEntry,
    ReviewAction,
)

DEPT = "nursing"


def _seed_db(tmp_path: Path) -> tuple[Path, int]:
    """Create a content_reuse.db v7 with a single UNREVIEWED pair.

    Returns:
        (db_path, pair_id).
    """
    from tube_scout.storage import content_db, migrate

    db_path = tmp_path / "content_reuse.db"
    db = content_db.ContentDB(db_path)
    db.close()
    content_db.migrate_to_v2(db_path)
    content_db.migrate_to_v3(db_path)
    content_db.migrate_to_v4(db_path)
    migrate.migrate_to_v5(db_path)
    migrate.migrate_to_v6(db_path)
    migrate.migrate_to_v7(db_path)

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=OFF")
    now = datetime.now(UTC).isoformat()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO reuse_runs (run_id, department, mode, cosine_threshold, "
        "fp_distance_threshold, started_at, status) "
        "VALUES (?, ?, 'full', 0.6, 800, ?, 'success')",
        ("run-t047", DEPT, now),
    )
    cur.execute(
        "INSERT INTO comparison_results ("
        "run_id, video_a_id, video_b_id, source_video_id, target_video_id, "
        "tier1_cosine_score, tier2_evidence_score, confidence, evaluated_at, "
        "created_at, i1_hash_match, matching_mode, review_status"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'M-default', 'UNREVIEWED')",
        ("run-t047", "vidA", "vidB", "vidA", "vidB", 0.91, 0.82, "high", now, now),
    )
    pair_id = cur.lastrowid
    cur.execute(
        "INSERT INTO professor_pool (professor_id, display_name, registered_at, registered_by) "
        "VALUES (?, ?, ?, ?)",
        ("prof-park", "Park", now, "ops"),
    )
    conn.commit()
    conn.close()
    return db_path, pair_id


def _fetch_review(db_path: Path, pair_id: int) -> tuple[str, str | None, str | None]:
    """Return (review_status, reviewed_at, reviewed_by) for the given pair."""
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT review_status, reviewed_at, reviewed_by "
            "FROM comparison_results WHERE id = ?",
            (pair_id,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    return row[0], row[1], row[2]


# ---------------------------------------------------------------------------
# T047 — apply_review_action transitions
# ---------------------------------------------------------------------------


def test_apply_review_action_marks_fp(tmp_path: Path) -> None:
    """mark_fp from UNREVIEWED transitions to FALSE_POSITIVE."""
    from tube_scout.services.reuse_review import apply_review_action

    db_path, pair_id = _seed_db(tmp_path)
    apply_review_action(
        db_path=db_path,
        pair_id=pair_id,
        department_alias=DEPT,
        user="ops",
        action=ReviewAction(action="mark_fp"),
    )
    status, reviewed_at, reviewed_by = _fetch_review(db_path, pair_id)
    assert status == "FALSE_POSITIVE"
    assert reviewed_at is not None
    assert reviewed_by == "ops"


def test_apply_review_action_marks_confirmed_duplicate(tmp_path: Path) -> None:
    """mark_confirmed transitions UNREVIEWED → CONFIRMED_DUPLICATE."""
    from tube_scout.services.reuse_review import apply_review_action

    db_path, pair_id = _seed_db(tmp_path)
    apply_review_action(
        db_path=db_path,
        pair_id=pair_id,
        department_alias=DEPT,
        user="ops",
        action=ReviewAction(action="mark_confirmed"),
    )
    status, _, reviewed_by = _fetch_review(db_path, pair_id)
    assert status == "CONFIRMED_DUPLICATE"
    assert reviewed_by == "ops"


def test_apply_review_action_marks_pending(tmp_path: Path) -> None:
    """mark_pending transitions UNREVIEWED → PENDING."""
    from tube_scout.services.reuse_review import apply_review_action

    db_path, pair_id = _seed_db(tmp_path)
    apply_review_action(
        db_path=db_path,
        pair_id=pair_id,
        department_alias=DEPT,
        user="ops",
        action=ReviewAction(action="mark_pending"),
    )
    status, _, _ = _fetch_review(db_path, pair_id)
    assert status == "PENDING"


def test_apply_review_action_unreview(tmp_path: Path) -> None:
    """unreview transitions FALSE_POSITIVE → UNREVIEWED + clears reviewer."""
    from tube_scout.services.reuse_review import apply_review_action

    db_path, pair_id = _seed_db(tmp_path)
    # First: move into FALSE_POSITIVE.
    apply_review_action(
        db_path=db_path,
        pair_id=pair_id,
        department_alias=DEPT,
        user="ops",
        action=ReviewAction(action="mark_fp"),
    )
    # Then: unreview should clear back to UNREVIEWED.
    apply_review_action(
        db_path=db_path,
        pair_id=pair_id,
        department_alias=DEPT,
        user="ops",
        action=ReviewAction(action="unreview"),
    )
    status, reviewed_at, reviewed_by = _fetch_review(db_path, pair_id)
    assert status == "UNREVIEWED"
    # data-model.md §6.1 says reviewed_at/reviewed_by are cleared on unreview.
    assert reviewed_at is None
    assert reviewed_by is None


def test_apply_review_action_invalid_transition_raises(tmp_path: Path) -> None:
    """Invalid transitions (e.g. mark_pending from FALSE_POSITIVE) raise ValueError."""
    from tube_scout.services.reuse_review import apply_review_action

    db_path, pair_id = _seed_db(tmp_path)
    apply_review_action(
        db_path=db_path,
        pair_id=pair_id,
        department_alias=DEPT,
        user="ops",
        action=ReviewAction(action="mark_fp"),
    )
    with pytest.raises(ValueError, match="invalid"):
        apply_review_action(
            db_path=db_path,
            pair_id=pair_id,
            department_alias=DEPT,
            user="ops",
            action=ReviewAction(action="mark_pending"),
        )


def test_apply_review_action_unknown_pair_raises(tmp_path: Path) -> None:
    """Calling on a missing pair_id raises ValueError (boundary diagnostic)."""
    from tube_scout.services.reuse_review import apply_review_action

    db_path, _ = _seed_db(tmp_path)
    with pytest.raises(ValueError, match="not found"):
        apply_review_action(
            db_path=db_path,
            pair_id=9999999,
            department_alias=DEPT,
            user="ops",
            action=ReviewAction(action="mark_fp"),
        )


# ---------------------------------------------------------------------------
# T048 — register_phrase_whitelist + register_baseline_seed INSERT rows
# ---------------------------------------------------------------------------


def test_register_phrase_whitelist_inserts_row(tmp_path: Path) -> None:
    """register_phrase_whitelist INSERTs a row with normalized phrase."""
    from tube_scout.services.phrase_whitelist import normalize_phrase
    from tube_scout.services.reuse_review import register_phrase_whitelist

    db_path, _ = _seed_db(tmp_path)
    raw_phrase = "  안녕하세요, 여러분!!  "
    entry = PhraseWhitelistEntry(
        professor_id="prof-park",
        phrase_normalized=raw_phrase,
        note="recurring greeting",
    )
    register_phrase_whitelist(
        db_path=db_path,
        entry=entry,
        user="ops",
    )

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT professor_id, phrase_normalized, phrase_raw, reason, "
            "registered_by FROM phrase_whitelist WHERE professor_id = ?",
            ("prof-park",),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] == "prof-park"
    # phrase_normalized must be normalized regardless of input.
    assert row[1] == normalize_phrase(raw_phrase)
    # phrase_raw preserves the input verbatim.
    assert row[2] == raw_phrase
    # registered_by tracks the session user.
    assert row[4] == "ops"


def test_register_baseline_seed_inserts_row(tmp_path: Path) -> None:
    """register_baseline_seed INSERTs a row into baseline_corpus with normalization."""
    from tube_scout.services.phrase_whitelist import normalize_phrase
    from tube_scout.services.reuse_review import register_baseline_seed

    db_path, _ = _seed_db(tmp_path)
    raw_phrase = "그 결과를 봅시다."
    seed = BaselineCorpusSeed(
        professor_id="prof-park",
        phrase_normalized=raw_phrase,
        weight=2.0,
        note="frequently used closer",
    )
    register_baseline_seed(
        db_path=db_path,
        seed=seed,
        user="ops",
    )

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT professor_id, phrase_normalized, phrase_raw, seeded, "
            "registered_by FROM baseline_corpus WHERE professor_id = ?",
            ("prof-park",),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] == "prof-park"
    assert row[1] == normalize_phrase(raw_phrase)
    assert row[2] == raw_phrase
    # Operator-registered seeds have seeded=0 (vs. bootstrap=1).
    assert row[3] == 0
    assert row[4] == "ops"
