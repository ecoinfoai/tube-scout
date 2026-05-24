"""End-to-end integration tests for spec 024 Stream W export (T039 RED).

These cases drive the export path against a real v9-migrated SQLite DB
(no orchestrator stub for the view assertions). They confirm:

* The generated XLSX is loadable by openpyxl in read_only mode.
* Both ``v_video_analysis_export`` and ``v_pair_analysis_export`` are
  SELECT-able after the v9 migration runs.
* The auto-export hook attached to ``reuse analyze`` actually drops a
  file at the documented per-job ``exports/`` path.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest


def _seed_v9_db_with_pair(tmp_path: Path) -> tuple[Path, Path]:
    """Seed a fully-migrated v9 DB with one row of every relevant table."""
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
        migrate_to_v9,
    )

    dept_dir = tmp_path / "data" / "nursing"
    content_dir = dept_dir / "02_analyze" / "content"
    reuse_dir = dept_dir / "02_analyze" / "reuse"
    transcripts_dir = dept_dir / "02_analyze" / "transcripts"
    content_dir.mkdir(parents=True)
    reuse_dir.mkdir(parents=True)
    transcripts_dir.mkdir(parents=True)
    db_path = content_dir / "content_reuse.db"
    ContentDB(db_path).close()
    migrate_to_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)
    migrate_to_v5(db_path)
    migrate_to_v6(db_path)
    migrate_to_v7(db_path)
    migrate_to_v8(db_path)
    migrate_to_v9(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO channel_metadata ("
            "youtube_channel_id, channel_alias, source, ingested_at"
            ") VALUES (?,?,?,?)",
            ("UC_test", "nursing", "takeout", "2026-05-24T00:00:00Z"),
        )
        for vid in ("vidA", "vidB"):
            conn.execute(
                "INSERT INTO video_metadata ("
                "video_id, channel_id, title, duration_seconds, source, ingested_at"
                ") VALUES (?,?,?,?,?,?)",
                (
                    vid,
                    "UC_test",
                    f"Lecture {vid}",
                    600.0,
                    "takeout",
                    "2026-05-24T00:00:00Z",
                ),
            )
        conn.execute(
            "INSERT INTO reuse_runs ("
            "run_id, department, mode, cosine_threshold, fp_distance_threshold, "
            "started_at, ended_at, status, total_pairs_planned, "
            "total_pairs_completed) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "run-e2e",
                "nursing",
                "full",
                0.55,
                50,
                "2026-05-24T10:00:00Z",
                "2026-05-24T10:05:00Z",
                "success",
                1,
                1,
            ),
        )
        conn.execute(
            "INSERT INTO comparison_results ("
            "source_video_id, target_video_id, video_a_id, video_b_id, "
            "run_id, tier1_cosine_score, tier1_fp_hamming, "
            "tier2_evidence_score, confidence, grade, review_status, "
            "matching_mode, created_at, evaluated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "vidA",
                "vidB",
                "vidA",
                "vidB",
                "run-e2e",
                0.82,
                32,
                0.78,
                "high",
                "high",
                "UNREVIEWED",
                "M-default",
                "2026-05-24T10:00:00Z",
                "2026-05-24T10:05:00Z",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    transcript = transcripts_dir / "vidA.json"
    transcript.write_text(
        json.dumps({"segments": [{"text": "hi", "start": 0.0, "duration": 1.0}]}),
        encoding="utf-8",
    )
    return dept_dir, db_path


def test_e2e_xlsx_loadable_via_openpyxl(tmp_path: Path) -> None:
    """The export service writes a workbook openpyxl can re-open and read."""
    import openpyxl

    from tube_scout.services.reuse_export import export_to_xlsx

    _, db_path = _seed_v9_db_with_pair(tmp_path)
    out = tmp_path / "loadable.xlsx"
    export_to_xlsx("nursing", out, db_path=db_path)

    wb = openpyxl.load_workbook(out, read_only=True)
    try:
        for sheet in ("Video", "Pair", "RunMeta"):
            assert sheet in wb.sheetnames, f"{sheet} sheet missing"
        # The Video sheet must contain at least the seeded video row.
        video_rows = list(wb["Video"].iter_rows(values_only=True))
        assert len(video_rows) >= 2  # header + 1 row
    finally:
        wb.close()


def test_e2e_views_selectable_after_migration(tmp_path: Path) -> None:
    """The 2 export views must return rows on a real v9 schema."""
    _, db_path = _seed_v9_db_with_pair(tmp_path)
    conn = sqlite3.connect(str(db_path))
    try:
        video_rows = conn.execute(
            "SELECT * FROM v_video_analysis_export"
        ).fetchall()
        pair_rows = conn.execute(
            "SELECT * FROM v_pair_analysis_export"
        ).fetchall()
    finally:
        conn.close()
    assert len(video_rows) == 2, "view must surface 2 videos seeded"
    assert len(pair_rows) == 1, "view must surface 1 pair seeded"


def test_e2e_auto_export_hook_creates_file(tmp_path: Path, monkeypatch) -> None:
    """``reuse analyze`` end-to-end must drop full-export.xlsx via the hook."""
    import polars as pl
    from typer.testing import CliRunner

    from tube_scout.cli.main import app
    from tube_scout.services import reuse_orchestrator

    dept_dir, _db_path = _seed_v9_db_with_pair(tmp_path)
    data_root = dept_dir.parent
    pl.DataFrame(
        schema={"video_id": pl.Utf8, "embedding": pl.List(pl.Float32)}
    ).write_parquet(dept_dir / "02_analyze" / "reuse" / "embeddings.parquet")

    class _StubOutcome:
        run_id = "run-e2e"
        status = "success"
        exit_code = 0
        pairs_total = 1
        pairs_high = 1
        pairs_medium = 0
        pairs_low = 0
        report_path = ""
        duration_sec = 1.0
        worker_exit_code = 0
        reason = None

    def _stub_run_analyze(*_args, **_kwargs):
        return _StubOutcome()

    monkeypatch.setattr(reuse_orchestrator, "run_analyze", _stub_run_analyze)

    output_dir = tmp_path / "projects" / "auto-export-job"
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "reuse",
            "analyze",
            "--department",
            "nursing",
            "--data-dir",
            str(data_root),
            "--output-dir",
            str(output_dir),
        ],
    )
    assert result.exit_code == 0, result.output
    xlsx_files = list((output_dir / "exports").glob("full-export.xlsx"))
    assert xlsx_files, "auto-export hook did not create full-export.xlsx"
