"""Contract tests for ``tube-scout admin purge-video`` (spec 025 T011 RED).

Pins the CLI surface (SC-3 + contracts/cli-purge-video.md):

- ``--reason`` missing → exit 2, NO deletion, NO audit row.
- with reason → after a successful purge, deletion-audit.csv carries
  exactly one ``purge_video`` row with operator/timestamp/reason.
- ``--tier`` invalid value → exit 2 (enum boundary).
- video_id not found in any department → exit 2 (FR-003).
- ``--help`` documents the options.

State and data are isolated via tmp + ``TUBE_SCOUT_STATE_DIR`` and
``--data-dir`` so the canonical audit CSV never escapes the test sandbox.
"""

from __future__ import annotations

import csv
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tube_scout.cli.admin import admin_app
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
_CHANNEL = "UC_test_channel"


@pytest.fixture()
def runner() -> CliRunner:
    return CliRunner()


def _build_dept_db(data_dir: Path, alias: str) -> Path:
    """Create a production-shape ``content_reuse.db`` for ``alias``."""
    content_dir = data_dir / alias / "02_analyze" / "content"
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
            (_CHANNEL, alias, "synthetic", _NOW),
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(db_path)
    migrate_to_v6(db_path)
    migrate_to_v7(db_path)
    migrate_to_v8(db_path)
    return db_path


def _seed_processing_status(db_path: Path, video_id: str) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO processing_status "
            "(video_id, channel_id, status, collected_at, fingerprinted_at, "
            "updated_at) VALUES (?,?,?,?,?,?)",
            (video_id, _CHANNEL, "collected", _NOW, _NOW, _NOW),
        )
        conn.commit()
    finally:
        conn.close()


def _read_audit_rows(state_dir: Path) -> list[dict]:
    audit_path = state_dir / "audit" / "deletion-audit.csv"
    if not audit_path.exists():
        return []
    with audit_path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _purge_video_rows(state_dir: Path) -> list[dict]:
    return [r for r in _read_audit_rows(state_dir) if r["stage"] == "purge_video"]


def test_reason_missing_rejected_no_deletion_no_audit(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AS-2 / FR-001: missing --reason → exit 2, nothing deleted/audited."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    _seed_processing_status(db_path, "vid_target")

    result = runner.invoke(
        admin_app,
        [
            "purge-video",
            "vid_target",
            "--tier",
            "raw",
            "--department",
            "alpha",
            "--data-dir",
            str(data_dir),
            "--yes",
        ],
    )

    assert result.exit_code == 2, result.output
    # Nothing deleted: the seeded Tier 1 row survives.
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM processing_status WHERE video_id=?",
            ("vid_target",),
        ).fetchone()[0] == 1
    finally:
        conn.close()
    # No purge_video audit row written on rejection.
    assert _purge_video_rows(state_dir) == []


def test_successful_purge_writes_exactly_one_audit_row(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SC-3: one purge_video row with operator/timestamp/reason."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    monkeypatch.setenv("TUBE_SCOUT_OPERATOR", "alice")
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    _seed_processing_status(db_path, "vid_target")

    result = runner.invoke(
        admin_app,
        [
            "purge-video",
            "vid_target",
            "--tier",
            "raw",
            "--reason",
            "right-to-erasure request",
            "--department",
            "alpha",
            "--data-dir",
            str(data_dir),
            "--yes",
        ],
    )

    assert result.exit_code == 0, result.output
    rows = _purge_video_rows(state_dir)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["operator"] == "alice"
    assert row["reason"] == "right-to-erasure request"
    assert row["video_id"] == "vid_target"
    assert row["tier"] == "raw"
    assert row["timestamp"]
    assert row["result"] == "success"
    # Tier 1 row actually removed.
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM processing_status WHERE video_id=?",
            ("vid_target",),
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_invalid_tier_rejected(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    _seed_processing_status(db_path, "vid_target")

    result = runner.invoke(
        admin_app,
        [
            "purge-video",
            "vid_target",
            "--tier",
            "bogus",
            "--reason",
            "x",
            "--department",
            "alpha",
            "--data-dir",
            str(data_dir),
            "--yes",
        ],
    )

    assert result.exit_code == 2, result.output
    assert _purge_video_rows(state_dir) == []


def test_video_not_found_exit_2(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-003: a video absent from every dept DB → exit 2."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    _build_dept_db(data_dir, "alpha")  # empty — no rows for the target

    result = runner.invoke(
        admin_app,
        [
            "purge-video",
            "ghost_video",
            "--tier",
            "raw",
            "--reason",
            "x",
            "--department",
            "alpha",
            "--data-dir",
            str(data_dir),
            "--yes",
        ],
    )

    assert result.exit_code == 2, result.output
    assert "not found" in result.output.lower()
    assert _purge_video_rows(state_dir) == []


def test_help_documents_options(runner: CliRunner) -> None:
    result = runner.invoke(admin_app, ["purge-video", "--help"])
    assert result.exit_code == 0, result.output
    out = result.output
    for token in ("--tier", "--reason", "--department", "--operator",
                  "--data-dir", "--yes"):
        assert token in out, f"{token} missing from --help: {out}"


# ─── retention-sweep CLI surface (spec 025 T020) ──────────────────────────


def test_retention_sweep_help_documents_options(runner: CliRunner) -> None:
    result = runner.invoke(admin_app, ["retention-sweep", "--help"])
    assert result.exit_code == 0, result.output
    out = result.output
    for token in ("--department", "--dry-run", "--operator", "--data-dir"):
        assert token in out, f"{token} missing from --help: {out}"


def test_retention_sweep_missing_department_exit_2(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR + contract: a department with no DB → exit 2."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)

    result = runner.invoke(
        admin_app,
        [
            "retention-sweep",
            "--department",
            "ghost",
            "--data-dir",
            str(data_dir),
        ],
    )

    assert result.exit_code == 2, result.output


# ─── Single-source retention-policy gate (spec 025 T021, spec 021 precedent)


def test_retention_policy_doc_matches_config_defaults() -> None:
    """``docs/data-retention-policy.md`` is the single number authority.

    Parses the "숫자 요약" line and asserts the three day counts equal
    ``RetentionConfig()`` defaults so policy and code can never drift.
    """
    import re

    from tube_scout.models.config import RetentionConfig

    repo_root = Path(__file__).resolve().parents[2]
    policy = (repo_root / "docs" / "data-retention-policy.md").read_text(
        encoding="utf-8"
    )

    # Match the "숫자 요약: Tier 1 = **90일**, Tier 2 = **365일**,
    # Tier 3 = **1825일**" line; ** markdown bold is optional.
    pattern = re.compile(
        r"숫자\s*요약.*?Tier\s*1\s*=\s*\**\s*(\d+)\s*일.*?"
        r"Tier\s*2\s*=\s*\**\s*(\d+)\s*일.*?"
        r"Tier\s*3\s*=\s*\**\s*(\d+)\s*일",
        re.DOTALL,
    )
    m = pattern.search(policy)
    assert m is not None, "숫자 요약 line not found in data-retention-policy.md"
    doc_t1, doc_t2, doc_t3 = (int(g) for g in m.groups())

    cfg = RetentionConfig()
    assert cfg.tier1_days == doc_t1
    assert cfg.tier2_days == doc_t2
    assert cfg.tier3_days == doc_t3
