"""Integration tests for ``tube-scout admin cleanup-source`` (spec 025 T026 RED).

SC-5: derived-complete videos are offered for deletion; incomplete (fingerprinted_at
NULL) are auto-excluded and their mp4 files survive.

Seeded department:
  - vid_complete_a: collected_at + fingerprinted_at both non-NULL → CANDIDATE
  - vid_complete_b: collected_at + fingerprinted_at both non-NULL → CANDIDATE
  - vid_incomplete: collected_at non-NULL, fingerprinted_at NULL → AUTO-EXCLUDED

The test builds a production-shape DB through the v2→v8 migration chain (same
helper used in test_data_deletion.py), creates real dummy mp4 files under
``data/<alias>/동영상/``, and drives the Rich Confirm.ask prompt via CliRunner
``input="y\n"`` / ``"n\n"``.

Dry-run choice: ``--dry-run`` presents the table, writes NO deletion mirror row,
and exits 0. This is the simplest correct choice — no confirmed state exists
during a dry-run, so writing a source_cleanup audit row with deleted_count=0 would
be misleading.
"""

from __future__ import annotations

import csv
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.unit.test_data_deletion import _build_dept_db

_NOW = datetime.now(UTC).isoformat()
_CHANNEL = "UC_test_channel"
_ALIAS = "nursing"
_MP4_BYTES = b"\x00\x01\x02\x03" * 256  # 1 KB dummy mp4


# ─── helpers ──────────────────────────────────────────────────────────────────


def _make_dept_db(data_dir: Path, alias: str) -> Path:
    """Create a production-shape content_reuse.db at the standard path."""
    content_dir = data_dir / alias / "02_analyze" / "content"
    return _build_dept_db(content_dir, alias)


def _seed_video_metadata(db_path: Path, video_id: str, mp4_rel: str) -> None:
    """Insert a video_metadata row with mp4_relative_path set."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT OR IGNORE INTO video_metadata "
            "(video_id, channel_id, title, source, ingested_at, mp4_relative_path) "
            "VALUES (?,?,?,?,?,?)",
            (video_id, _CHANNEL, f"title-{video_id}", "synthetic", _NOW, mp4_rel),
        )
        conn.commit()
    finally:
        conn.close()


def _seed_processing_complete(db_path: Path, video_id: str) -> None:
    """Insert a processing_status row with both collected_at and fingerprinted_at."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT OR IGNORE INTO processing_status "
            "(video_id, channel_id, status, collected_at, fingerprinted_at, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (video_id, _CHANNEL, "collected", _NOW, _NOW, _NOW),
        )
        conn.commit()
    finally:
        conn.close()


def _seed_processing_incomplete(db_path: Path, video_id: str) -> None:
    """Insert a processing_status row with fingerprinted_at=NULL (incomplete)."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT OR IGNORE INTO processing_status "
            "(video_id, channel_id, status, collected_at, fingerprinted_at, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (video_id, _CHANNEL, "collected", _NOW, None, _NOW),
        )
        conn.commit()
    finally:
        conn.close()


def _make_mp4(data_dir: Path, alias: str, filename: str) -> Path:
    """Create a real dummy mp4 file under data/<alias>/동영상/."""
    mp4_dir = data_dir / alias / "동영상"
    mp4_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = mp4_dir / filename
    mp4_path.write_bytes(_MP4_BYTES)
    return mp4_path


def _read_source_cleanup_rows(state_dir: Path) -> list[dict]:
    """Return deletion-audit.csv rows for stage=source_cleanup."""
    audit_path = state_dir / "audit" / "deletion-audit.csv"
    if not audit_path.exists():
        return []
    with audit_path.open(newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r.get("stage") == "source_cleanup"]


def _seed_dept(data_dir: Path) -> tuple[Path, Path, Path, Path]:
    """Seed the department and return (db_path, mp4_a, mp4_b, mp4_incomplete).

    vid_complete_a → CANDIDATE (collected_at + fingerprinted_at non-NULL)
    vid_complete_b → CANDIDATE
    vid_incomplete → AUTO-EXCLUDED (fingerprinted_at NULL)
    """
    db_path = _make_dept_db(data_dir, _ALIAS)

    mp4_a = _make_mp4(data_dir, _ALIAS, "vid_complete_a.mp4")
    mp4_b = _make_mp4(data_dir, _ALIAS, "vid_complete_b.mp4")
    mp4_inc = _make_mp4(data_dir, _ALIAS, "vid_incomplete.mp4")

    _seed_video_metadata(db_path, "vid_complete_a", "vid_complete_a.mp4")
    _seed_video_metadata(db_path, "vid_complete_b", "vid_complete_b.mp4")
    _seed_video_metadata(db_path, "vid_incomplete", "vid_incomplete.mp4")

    _seed_processing_complete(db_path, "vid_complete_a")
    _seed_processing_complete(db_path, "vid_complete_b")
    _seed_processing_incomplete(db_path, "vid_incomplete")

    return db_path, mp4_a, mp4_b, mp4_inc


def _invoke(args: list[str], input_str: str | None = None):
    from tube_scout.cli.main import app

    return CliRunner().invoke(
        app, args, input=input_str, catch_exceptions=False
    )


# ─── tests ────────────────────────────────────────────────────────────────────


def test_cleanup_source_yes_deletes_complete_preserves_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SC-5: confirmed-yes deletes 2 derived-complete mp4s; incomplete mp4 survives."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"

    db_path, mp4_a, mp4_b, mp4_inc = _seed_dept(data_dir)

    result = _invoke(
        [
            "admin", "cleanup-source",
            "--department", _ALIAS,
            "--data-dir", str(data_dir),
            "--operator", "test-op",
        ],
        input_str="y\n",
    )

    assert result.exit_code == 0, (
        f"Expected exit 0, got {result.exit_code}\n{result.output}"
    )

    # SC-5 / AS-3: derived-complete mp4s deleted.
    assert not mp4_a.exists(), "vid_complete_a.mp4 should have been deleted"
    assert not mp4_b.exists(), "vid_complete_b.mp4 should have been deleted"

    # SC-5 / AS-3: incomplete mp4 preserved.
    assert mp4_inc.exists(), "vid_incomplete.mp4 must survive (auto-excluded)"

    # deletion_audit mirror row written with deleted_count=2.
    rows = _read_source_cleanup_rows(state_dir)
    assert len(rows) == 1, f"Expected 1 source_cleanup audit row, got {rows}"
    assert rows[0]["deleted_count"] == "2"
    assert rows[0]["result"] == "success"
    assert rows[0]["operator"] == "test-op"


def test_cleanup_source_no_preserves_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Operator declines (n): 0 mp4s deleted, exit 0."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"

    _, mp4_a, mp4_b, mp4_inc = _seed_dept(data_dir)

    result = _invoke(
        [
            "admin", "cleanup-source",
            "--department", _ALIAS,
            "--data-dir", str(data_dir),
        ],
        input_str="n\n",
    )

    assert result.exit_code == 0, (
        f"Expected exit 0 on decline, got {result.exit_code}\n{result.output}"
    )
    assert mp4_a.exists(), "vid_complete_a.mp4 should survive on no"
    assert mp4_b.exists(), "vid_complete_b.mp4 should survive on no"
    assert mp4_inc.exists(), "vid_incomplete.mp4 should survive on no"

    # The unconditional mirror write still records the refusal: exactly one
    # source_cleanup row with deleted_count=0 (every invocation is audited).
    rows = _read_source_cleanup_rows(state_dir)
    assert len(rows) == 1, f"Expected 1 source_cleanup audit row on decline, got {rows}"
    assert rows[0]["deleted_count"] == "0"
    assert rows[0]["result"] == "success"


def test_cleanup_source_dry_run_shows_candidates_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--dry-run: table is printed, 0 files deleted, 0 deletion_audit rows written."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"

    _, mp4_a, mp4_b, mp4_inc = _seed_dept(data_dir)

    result = _invoke(
        [
            "admin", "cleanup-source",
            "--department", _ALIAS,
            "--data-dir", str(data_dir),
            "--dry-run",
        ],
    )

    assert result.exit_code == 0, (
        f"Expected exit 0 for dry-run, got {result.exit_code}\n{result.output}"
    )
    # No files deleted.
    assert mp4_a.exists()
    assert mp4_b.exists()
    assert mp4_inc.exists()
    # No deletion_audit rows written (dry-run = present-only).
    rows = _read_source_cleanup_rows(state_dir)
    assert rows == [], f"Expected 0 source_cleanup audit rows on dry-run, got {rows}"
    # Output mentions dry-run.
    assert "dry" in result.output.lower() or "미리보기" in result.output


def test_cleanup_source_missing_dept_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing department DB → exit 2."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"

    result = _invoke(
        [
            "admin", "cleanup-source",
            "--department", "nonexistent",
            "--data-dir", str(data_dir),
        ],
    )

    assert result.exit_code == 2, (
        f"Expected exit 2 for missing dept, got {result.exit_code}\n{result.output}"
    )
