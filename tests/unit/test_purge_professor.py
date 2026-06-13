"""Unit tests for purge-professor resolution + CLI enum (spec 025 T022 RED).

Covers the professor→video resolution chain and the CLI tier enum:

- ``resolve_professor_videos`` walks
  ``professor_pool.display_name`` → ``professor_id`` →
  ``professor_pool_membership.channel_alias`` →
  ``channel_metadata.channel_id`` → ``video_metadata.video_id`` across
  ALL department DBs (purge-professor has no ``--department``).
- A video attributed to ANOTHER professor's channel is NOT returned
  (FR-013a — only the specified professor's videos resolve).
- A professor that exists with 0 videos returns ``(True, [])``.
- A display_name absent from every DB returns ``(False, [])``.
- The ``purge-professor`` CLI tier enum offers ONLY ``raw`` / ``analysis``
  (no ``all`` — AS-2 / FR-012). ``--tier all`` → typer exit 2.

The test DB is built through the same production migration chain used by
``tests/unit/test_data_deletion.py`` so the professor-chain tables match
what ``tube-scout reuse analyze`` / registry ops produce.
"""

from __future__ import annotations

import csv
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tube_scout.services import data_deletion
from tube_scout.storage.content_db import (
    ContentDB,
    migrate_to_v2,
    migrate_to_v3,
    migrate_to_v4,
)
from tube_scout.storage.migrate import (
    migrate_to_v5,
    migrate_to_v6,
    migrate_to_v7,
    migrate_to_v8,
)

_NOW = datetime.now(UTC).isoformat()


# ─── DB / fixture builders ───────────────────────────────────────────────


def _build_dept_db(content_dir: Path, alias: str, channel_id: str) -> Path:
    """Create a production-shape ``content_reuse.db`` with one channel.

    Runs the full v2→v8 migration chain and seeds one ``channel_metadata``
    row (``channel_id`` ↔ ``alias``) so the professor chain can resolve.
    """
    content_dir.mkdir(parents=True, exist_ok=True)
    db_path = content_dir / "content_reuse.db"

    ContentDB(db_path).close()
    migrate_to_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO channel_metadata "
            "(channel_id, channel_alias, source, ingested_at) VALUES (?,?,?,?)",
            (channel_id, alias, "synthetic", _NOW),
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(db_path)
    migrate_to_v6(db_path)
    migrate_to_v7(db_path)
    migrate_to_v8(db_path)
    return db_path


def _seed_professor(
    db_path: Path, professor_id: str, display_name: str, channel_alias: str
) -> None:
    """Seed a professor_pool row + a membership tying it to a channel alias."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO professor_pool "
            "(professor_id, display_name, created_at, created_by) "
            "VALUES (?,?,?,?)",
            (professor_id, display_name, _NOW, "op"),
        )
        conn.execute(
            "INSERT INTO professor_pool_membership "
            "(professor_id, channel_alias, author_marker, registered_at, "
            "registered_by) VALUES (?,?,?,?,?)",
            (professor_id, channel_alias, "marker", _NOW, "op"),
        )
        conn.commit()
    finally:
        conn.close()


def _seed_video(db_path: Path, video_id: str, channel_id: str) -> None:
    """Seed one ``video_metadata`` row under ``channel_id``."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO video_metadata "
            "(video_id, channel_id, title, source, ingested_at) "
            "VALUES (?,?,?,?,?)",
            (video_id, channel_id, "T", "synthetic", _NOW),
        )
        conn.commit()
    finally:
        conn.close()


# ─── resolve_professor_videos ────────────────────────────────────────────


def test_resolve_professor_videos_walks_full_chain(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db = _build_dept_db(
        data_dir / "alpha" / "02_analyze" / "content", "alpha", "UC_alpha"
    )
    _seed_professor(db, "prof-a", "Dr Kim", "alpha")
    _seed_video(db, "vid1", "UC_alpha")
    _seed_video(db, "vid2", "UC_alpha")

    exists, ids = data_deletion.resolve_professor_videos(
        "Dr Kim", data_dir=data_dir
    )

    assert exists is True
    assert sorted(ids) == ["vid1", "vid2"]


def test_resolve_professor_videos_scopes_to_specified_professor(
    tmp_path: Path,
) -> None:
    """FR-013a — resolving professor A must NOT return professor B's video."""
    data_dir = tmp_path / "data"
    db = _build_dept_db(
        data_dir / "alpha" / "02_analyze" / "content", "alpha", "UC_alpha"
    )
    # Channel beta lives in the same DB but belongs to professor B only.
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(
            "INSERT INTO channel_metadata "
            "(channel_id, channel_alias, source, ingested_at) VALUES (?,?,?,?)",
            ("UC_beta", "beta", "synthetic", _NOW),
        )
        conn.commit()
    finally:
        conn.close()

    _seed_professor(db, "prof-a", "Dr A", "alpha")
    _seed_professor(db, "prof-b", "Dr B", "beta")
    _seed_video(db, "vid_a", "UC_alpha")
    _seed_video(db, "vid_b", "UC_beta")

    exists, ids = data_deletion.resolve_professor_videos(
        "Dr A", data_dir=data_dir
    )

    assert exists is True
    assert ids == ["vid_a"]
    assert "vid_b" not in ids


def test_resolve_professor_videos_exists_with_zero_videos(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    db = _build_dept_db(
        data_dir / "alpha" / "02_analyze" / "content", "alpha", "UC_alpha"
    )
    _seed_professor(db, "prof-a", "Dr Empty", "alpha")
    # No video_metadata rows.

    exists, ids = data_deletion.resolve_professor_videos(
        "Dr Empty", data_dir=data_dir
    )

    assert exists is True
    assert ids == []


def test_resolve_professor_videos_absent_name(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _build_dept_db(
        data_dir / "alpha" / "02_analyze" / "content", "alpha", "UC_alpha"
    )

    exists, ids = data_deletion.resolve_professor_videos(
        "Nobody", data_dir=data_dir
    )

    assert exists is False
    assert ids == []


def test_resolve_professor_videos_dedupes_across_dbs(tmp_path: Path) -> None:
    """A professor name present in two department DBs dedupes video ids."""
    data_dir = tmp_path / "data"
    db1 = _build_dept_db(
        data_dir / "alpha" / "02_analyze" / "content", "alpha", "UC_alpha"
    )
    db2 = _build_dept_db(
        data_dir / "beta" / "02_analyze" / "content", "beta", "UC_beta"
    )
    _seed_professor(db1, "prof-a", "Dr Shared", "alpha")
    _seed_professor(db2, "prof-a2", "Dr Shared", "beta")
    _seed_video(db1, "vid1", "UC_alpha")
    _seed_video(db2, "vid2", "UC_beta")

    exists, ids = data_deletion.resolve_professor_videos(
        "Dr Shared", data_dir=data_dir
    )

    assert exists is True
    assert sorted(ids) == ["vid1", "vid2"]


# ─── CLI tier enum (AS-2 / FR-012) ───────────────────────────────────────


def test_purge_professor_tier_enum_excludes_all() -> None:
    from tube_scout.cli.admin import PurgeProfessorTier

    values = {t.value for t in PurgeProfessorTier}
    assert values == {"raw", "analysis"}
    assert "all" not in values


def test_purge_professor_cli_rejects_tier_all(tmp_path: Path) -> None:
    from tube_scout.cli.admin import admin_app

    runner = CliRunner()
    result = runner.invoke(
        admin_app,
        [
            "purge-professor",
            "Dr Kim",
            "--tier",
            "all",
            "--reason",
            "x",
            "--data-dir",
            str(tmp_path / "data"),
        ],
    )

    assert result.exit_code == 2


def test_purge_professor_cli_empty_reason_rejected(tmp_path: Path) -> None:
    """Empty --reason → exit 2, no deletion, no audit (FR-001 gate)."""
    from tube_scout.cli.admin import admin_app

    state_dir = tmp_path / "state"
    data_dir = tmp_path / "data"
    db = _build_dept_db(
        data_dir / "alpha" / "02_analyze" / "content", "alpha", "UC_alpha"
    )
    _seed_professor(db, "prof-a", "Dr Kim", "alpha")
    _seed_video(db, "vid1", "UC_alpha")

    runner = CliRunner()
    result = runner.invoke(
        admin_app,
        [
            "purge-professor",
            "Dr Kim",
            "--tier",
            "analysis",
            "--reason",
            "",
            "--data-dir",
            str(data_dir),
            "--yes",
        ],
        env={"TUBE_SCOUT_STATE_DIR": str(state_dir)},
    )

    assert result.exit_code == 2
    # No deletion happened: the deletion-audit CSV must not have been created.
    assert not (state_dir / "audit" / "deletion-audit.csv").exists()


# ─── purge_professor TOCTOU skip (REQUIRED — SC-3 audit completeness) ─────


def test_purge_professor_skips_vanished_video_and_still_audits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A video that vanishes between resolution and purge is skipped, the
    other id is purged, and the aggregate purge_professor audit row is
    still written (SC-3)."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))

    data_dir = tmp_path / "data"
    db = _build_dept_db(
        data_dir / "alpha" / "02_analyze" / "content", "alpha", "UC_alpha"
    )
    _seed_professor(db, "prof-a", "Dr Kim", "alpha")
    _seed_video(db, "vid1", "UC_alpha")
    _seed_video(db, "vid2", "UC_alpha")

    purged: list[str] = []

    def _fake_purge_video(
        video_id: str, tier: str, reason: str, operator: str, **kwargs: object
    ) -> dict:
        if video_id == "vid1":
            raise data_deletion.VideoNotFoundError(f"{video_id} vanished")
        purged.append(video_id)
        return {
            "t1_rows": 0,
            "t2_rows": 3,
            "files_removed": 0,
            "result": "success",
        }

    monkeypatch.setattr(data_deletion, "purge_video", _fake_purge_video)

    result = data_deletion.purge_professor(
        "Dr Kim",
        tier="analysis",
        reason="cleanup",
        operator="op",
        data_dir=data_dir,
    )

    # The surviving video was purged; the vanished one was skipped.
    assert purged == ["vid2"]
    # videos_affected counts every resolved id (incl. the skipped one).
    assert result["videos_affected"] == 2
    assert result["t2_rows"] == 3
    # A vanished video is idempotent — aggregate stays success.
    assert result["result"] == "success"

    # The mandatory aggregate audit row was written despite the skip.
    audit_path = state_dir / "audit" / "deletion-audit.csv"
    assert audit_path.exists()

    with audit_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    prof_rows = [r for r in rows if r["stage"] == "purge_professor"]
    assert len(prof_rows) == 1
    assert prof_rows[0]["videos_affected"] == "2"
    assert prof_rows[0]["result"] == "success"
