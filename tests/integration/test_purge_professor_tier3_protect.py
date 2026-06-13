"""Integration test: purge-professor protects Tier 3 (spec 025 T023 RED, SC-4).

Seeds a department where a professor owns >=2 videos with Tier 2
``comparison_results`` (one ``CONFIRMED_DUPLICATE``) + ``match_spans``,
an HTML report under ``03_report``, and an analysis export. Runs
``purge-professor <name> --tier analysis`` and asserts:

- Tier 2 comparison rows for the professor's videos are deleted (with
  the ``match_spans`` cascade).
- The ``03_report`` HTML files STILL EXIST (Tier 3 is never scrubbed by
  the analysis tier).
- ``video_metadata`` rows STILL EXIST (analysis preserves identity).
- ``deletion-audit.csv`` line count STRICTLY INCREASED (the audit is a
  Tier 3 record — never deleted, only appended) and contains a
  ``purge_professor`` row plus delegated ``purge_video`` rows.
- The non-UNREVIEWED pair got a ``review_snapshot`` row BEFORE deletion
  (FR-018 — institutional judgments are preserved).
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
_CHANNEL = "UC_nursing"


def _build_dept(data_dir: Path, alias: str) -> Path:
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


def _seed(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        conn.execute(
            "INSERT INTO professor_pool "
            "(professor_id, display_name, created_at, created_by) "
            "VALUES (?,?,?,?)",
            ("prof-1", "Dr Lee", _NOW, "op"),
        )
        conn.execute(
            "INSERT INTO professor_pool_membership "
            "(professor_id, channel_alias, author_marker, registered_at, "
            "registered_by) VALUES (?,?,?,?,?)",
            ("prof-1", "nursing", "marker", _NOW, "op"),
        )
        for vid in ("vidA", "vidB"):
            conn.execute(
                "INSERT INTO video_metadata "
                "(video_id, channel_id, title, source, ingested_at) "
                "VALUES (?,?,?,?,?)",
                (vid, _CHANNEL, "T", "synthetic", _NOW),
            )
        # Two comparison pairs touching the professor's videos; the first
        # is CONFIRMED_DUPLICATE (must be snapshotted before deletion).
        specs = [
            ("vidA", "vidB", "vidA", "vidB", "CONFIRMED_DUPLICATE", _NOW, "op"),
            ("vidB", "other", "vidB", "other", "UNREVIEWED", None, None),
        ]
        for src, tgt, a, b, status, r_at, r_by in specs:
            cur = conn.execute(
                "INSERT INTO comparison_results "
                "(source_video_id, target_video_id, video_a_id, video_b_id, "
                "review_status, reviewed_at, reviewed_by, created_at, "
                "evaluated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (src, tgt, a, b, status, r_at, r_by, _NOW, _NOW),
            )
            conn.execute(
                "INSERT INTO match_spans "
                "(comparison_id, span_index, start_a_seconds, end_a_seconds, "
                "start_b_seconds, end_b_seconds, length_seconds) "
                "VALUES (?,?,?,?,?,?,?)",
                (cur.lastrowid, 0, 0.0, 5.0, 0.0, 5.0, 5.0),
            )
        conn.commit()
    finally:
        conn.close()


def _audit_line_count(state_dir: Path) -> int:
    path = state_dir / "audit" / "deletion-audit.csv"
    if not path.exists():
        return 0
    return sum(1 for _ in path.open(encoding="utf-8"))


def _audit_rows(state_dir: Path) -> list[dict]:
    path = state_dir / "audit" / "deletion-audit.csv"
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_purge_professor_analysis_protects_tier3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))

    data_dir = tmp_path / "data"
    db_path = _build_dept(data_dir, "nursing")
    _seed(db_path)

    dept_dir = data_dir / "nursing"
    report_dir = dept_dir / "03_report" / "nursing" / "content" / "v2"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_html = report_dir / "vidA.html"
    report_html.write_text("<p>pair vidA vs vidB</p>", encoding="utf-8")
    export_dir = dept_dir / "03_report" / "nursing" / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    export_csv = export_dir / "pairs.csv"
    export_csv.write_text("source,target\nvidA,vidB\n", encoding="utf-8")

    before_lines = _audit_line_count(state_dir)

    runner = CliRunner()
    result = runner.invoke(
        admin_app,
        [
            "purge-professor",
            "Dr Lee",
            "--tier",
            "analysis",
            "--reason",
            "graduation cleanup",
            "--operator",
            "tester",
            "--data-dir",
            str(data_dir),
            "--yes",
        ],
    )

    assert result.exit_code == 0, result.output

    # Tier 2 analysis surface deleted (+ match_spans cascade).
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM comparison_results"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM match_spans"
        ).fetchone()[0] == 0
        # Tier 3 / identity preserved: video_metadata still present.
        assert conn.execute(
            "SELECT COUNT(*) FROM video_metadata"
        ).fetchone()[0] == 2
    finally:
        conn.close()

    # Tier 3 report + export files survive (analysis never scrubs reports).
    assert report_html.exists()
    assert export_csv.exists()

    # Audit grew monotonically and carries the expected stages.
    after_lines = _audit_line_count(state_dir)
    assert after_lines > before_lines

    rows = _audit_rows(state_dir)
    stages = [r["stage"] for r in rows]
    assert "purge_professor" in stages
    assert stages.count("purge_video") >= 1

    prof_rows = [r for r in rows if r["stage"] == "purge_professor"]
    assert len(prof_rows) == 1
    assert prof_rows[0]["professor"] == "Dr Lee"
    assert prof_rows[0]["videos_affected"] == "2"

    # FR-018: the CONFIRMED_DUPLICATE pair was snapshotted before deletion.
    snaps = [r for r in rows if r["stage"] == "review_snapshot"]
    assert any(r["review_status"] == "CONFIRMED_DUPLICATE" for r in snaps)
