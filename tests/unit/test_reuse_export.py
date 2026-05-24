"""Unit tests for reuse_export service (spec 024 T037 RED).

Spec 024 Stream W (Phase 5). The export service materialises a
3-sheet XLSX (Video / Pair / RunMeta) or a single-sheet CSV from the
v9 export VIEWs + per-run policy snapshot. The auto-export hook fires
right after ``reuse analyze`` completes so the operator always finds
an up-to-date workbook adjacent to the HTML report.

Contracts:
* contracts/reuse_export_cli.md — sheet inventory + exit codes
* data-model.md §1.3 / §1.4 — VIEW column lists
* data-model.md §2.1 — policy snapshot fields

The tests fail at import time until ``services.reuse_export`` exposes
the four documented functions, satisfying Constitution §4.1 RED step.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from tube_scout.services.reuse_export import (
    export_to_csv,
    export_to_xlsx,
)


# ---------------------------------------------------------------------------
# Fixture helpers — seed a department layout the export service understands.
# ---------------------------------------------------------------------------


def _seed_department(tmp_path: Path, *, with_pairs: bool = True) -> tuple[Path, Path]:
    """Build a minimal department tree with a v9-migrated DB.

    Returns ``(dept_dir, db_path)``. When ``with_pairs`` is False the
    ``comparison_results`` table is left empty so we can exercise the
    "header-only" branch.
    """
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
        conn.execute(
            "INSERT INTO video_metadata ("
            "video_id, channel_id, title, duration_seconds, source, ingested_at"
            ") VALUES (?,?,?,?,?,?)",
            ("vidA", "UC_test", "Lecture 1", 600.0, "takeout", "2026-05-24T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO video_metadata ("
            "video_id, channel_id, title, duration_seconds, source, ingested_at"
            ") VALUES (?,?,?,?,?,?)",
            ("vidB", "UC_test", "Lecture 2", 610.0, "takeout", "2026-05-24T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO reuse_runs ("
            "run_id, department, mode, cosine_threshold, fp_distance_threshold, "
            "started_at, ended_at, status, total_pairs_planned, total_pairs_completed"
            ") VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "run-1",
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
        if with_pairs:
            conn.execute(
                "INSERT INTO comparison_results ("
                "source_video_id, target_video_id, video_a_id, video_b_id, "
                "run_id, tier1_cosine_score, tier1_fp_hamming, "
                "tier2_evidence_score, confidence, grade, review_status, "
                "i6_longest_contiguous_seconds, i7_distribution_dispersion, "
                "i8_position_diversity, reuse_pattern, "
                "baseline_subtracted_length_seconds, "
                "matching_mode, created_at, evaluated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "vidA",
                    "vidB",
                    "vidA",
                    "vidB",
                    "run-1",
                    0.82,
                    32,
                    0.78,
                    "high",
                    "high",
                    "UNREVIEWED",
                    42.5,
                    0.31,
                    0.66,
                    "whole-same-week",
                    12.5,
                    "M-default",
                    "2026-05-24T10:00:00Z",
                    "2026-05-24T10:05:00Z",
                ),
            )
        conn.commit()
    finally:
        conn.close()

    # Seed a transcript JSON so caption file stat / segment_count are real.
    transcript = transcripts_dir / "vidA.json"
    transcript.write_text(
        json.dumps(
            {
                "segments": [
                    {"text": "hello", "start": 0.0, "duration": 2.0},
                    {"text": "world", "start": 2.0, "duration": 3.0},
                ]
            }
        ),
        encoding="utf-8",
    )
    return dept_dir, db_path


# ---------------------------------------------------------------------------
# XLSX
# ---------------------------------------------------------------------------


def test_xlsx_has_3_sheets(tmp_path: Path) -> None:
    """``export_to_xlsx`` must produce exactly 3 sheets: Video, Pair, RunMeta."""
    import openpyxl

    _, db_path = _seed_department(tmp_path)
    out = tmp_path / "out.xlsx"
    result = export_to_xlsx("nursing", out, db_path=db_path)
    assert result == out
    assert out.exists()

    wb = openpyxl.load_workbook(out, read_only=True)
    try:
        assert wb.sheetnames == ["Video", "Pair", "RunMeta"]
    finally:
        wb.close()


def test_xlsx_video_sheet_columns_match_spec(tmp_path: Path) -> None:
    """Video sheet header must include the v_video_analysis_export columns
    plus the Section B aggregation columns (caption stat / parquet meta)."""
    import openpyxl

    _, db_path = _seed_department(tmp_path)
    out = tmp_path / "out.xlsx"
    export_to_xlsx("nursing", out, db_path=db_path)

    wb = openpyxl.load_workbook(out, read_only=True)
    try:
        ws = wb["Video"]
        header = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
    finally:
        wb.close()

    # View-derived columns (subset assertion — schema is large).
    # professor_name / week_number etc. are NULL placeholders in the
    # production v9 schema but still appear in the header (column
    # names survive even when every value is NULL).
    for col in (
        "video_id",
        "video_title",
        "professor_name",
        "duration_seconds",
        "caption_storage_path",
        "embedding_parquet_path",
        "total_pairs_evaluated",
        "pairs_classified_critical",
        "pairs_classified_high",
        "pairs_classified_moderate",
        "pairs_classified_normal",
    ):
        assert col in header, f"missing view column {col!r} in Video header"

    # Python-aggregated Section B columns.
    for col in (
        "caption_file_size_bytes",
        "caption_segment_count",
        "caption_total_chars",
    ):
        assert col in header, f"missing aggregation column {col!r}"


def test_xlsx_pair_sheet_columns_match_spec(tmp_path: Path) -> None:
    """Pair sheet header must include every v_pair_analysis_export column."""
    import openpyxl

    _, db_path = _seed_department(tmp_path)
    out = tmp_path / "out.xlsx"
    export_to_xlsx("nursing", out, db_path=db_path)

    wb = openpyxl.load_workbook(out, read_only=True)
    try:
        ws = wb["Pair"]
        header = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
    finally:
        wb.close()

    for col in (
        "pair_id",
        "video_a_id",
        "video_b_id",
        "tier1_cosine_score",
        "tier1_fp_hamming",
        "tier2_evidence_score",
        "i6_longest_contiguous_seconds",
        "i7_distribution_dispersion",
        "i8_position_diversity",
        "reuse_pattern",
        "baseline_subtracted_length_seconds",
        "confidence",
        "review_status",
        "run_id",
    ):
        assert col in header, f"missing pair column {col!r} in Pair header"


def test_xlsx_runmeta_sheet_includes_policy_snapshot(tmp_path: Path) -> None:
    """RunMeta sheet must carry run_id, started_at, ended_at, policy snapshot,
    and a grade breakdown."""
    import openpyxl

    _, db_path = _seed_department(tmp_path)
    out = tmp_path / "out.xlsx"
    export_to_xlsx("nursing", out, db_path=db_path)

    wb = openpyxl.load_workbook(out, read_only=True)
    try:
        ws = wb["RunMeta"]
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()

    # RunMeta uses a key/value layout (col A = field name, col B = value).
    keys = [row[0] for row in rows if row and row[0] is not None]
    assert "run_id" in keys
    assert "started_at" in keys
    assert "ended_at" in keys
    assert "policy_snapshot_json" in keys
    assert "grade_critical_count" in keys
    assert "grade_high_count" in keys
    assert "grade_moderate_count" in keys
    assert "grade_normal_count" in keys

    # The policy_snapshot_json value must be parseable JSON.
    payload = {row[0]: row[1] for row in rows if row and row[0] is not None}
    parsed = json.loads(payload["policy_snapshot_json"])
    assert isinstance(parsed, dict)
    assert "layer_a_min_seconds" in parsed or "suspicion_score_weights" in parsed


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def test_csv_single_sheet_default_video(tmp_path: Path) -> None:
    """``export_to_csv`` default ``sheet='video'`` writes the Video columns."""
    _, db_path = _seed_department(tmp_path)
    out = tmp_path / "video.csv"
    result = export_to_csv("nursing", out, db_path=db_path)
    assert result == out
    assert out.exists()
    text = out.read_text(encoding="utf-8")
    header_line = text.splitlines()[0]
    assert "video_id" in header_line
    assert "caption_storage_path" in header_line


def test_csv_sheet_pair(tmp_path: Path) -> None:
    """``export_to_csv(sheet='pair')`` writes the Pair columns."""
    _, db_path = _seed_department(tmp_path)
    out = tmp_path / "pair.csv"
    export_to_csv("nursing", out, sheet="pair", db_path=db_path)
    text = out.read_text(encoding="utf-8")
    header_line = text.splitlines()[0]
    assert "pair_id" in header_line
    assert "tier2_evidence_score" in header_line


# ---------------------------------------------------------------------------
# Auto-export hook (FR-020) — fires inside cli.reuse.analyze
# ---------------------------------------------------------------------------


def test_auto_export_after_analyze(tmp_path: Path, monkeypatch) -> None:
    """The analyze hook must produce an XLSX at the documented default path.

    Stubs the orchestrator so the heavy Rust subprocess is bypassed; the
    export hook is the only thing under test here.
    """
    from typer.testing import CliRunner

    from tube_scout.cli.main import app
    from tube_scout.services import reuse_orchestrator

    dept_dir, db_path = _seed_department(tmp_path)
    data_root = dept_dir.parent
    # Empty embeddings parquet so the orchestrator's R-5 pre-filter survives.
    import polars as pl

    pl.DataFrame(
        schema={"video_id": pl.Utf8, "embedding": pl.List(pl.Float32)}
    ).write_parquet(dept_dir / "02_analyze" / "reuse" / "embeddings.parquet")

    class _StubOutcome:
        run_id = "run-1"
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
            str(tmp_path / "projects" / "job"),
        ],
    )
    # Auto-export must not break analyze success.
    assert result.exit_code == 0, result.output

    # Hunt for *any* xlsx file under the per-job output dir (the hook
    # writes to <output-dir>/exports/full-export.xlsx).
    xlsx_files = list((tmp_path / "projects" / "job" / "exports").glob("*.xlsx"))
    assert xlsx_files, "auto-export hook did not produce an xlsx file"


# ---------------------------------------------------------------------------
# Empty-pairs and run_id override branches
# ---------------------------------------------------------------------------


def test_fresh_dept_with_no_pairs_emits_header_only(tmp_path: Path) -> None:
    """A run with 0 pairs still produces a 3-sheet XLSX with headers only."""
    import openpyxl

    _, db_path = _seed_department(tmp_path, with_pairs=False)
    out = tmp_path / "empty.xlsx"
    export_to_xlsx("nursing", out, db_path=db_path)

    wb = openpyxl.load_workbook(out, read_only=True)
    try:
        assert wb.sheetnames == ["Video", "Pair", "RunMeta"]
        pair_ws = wb["Pair"]
        rows = list(pair_ws.iter_rows(values_only=True))
        # Header row must exist; no data rows allowed.
        assert len(rows) >= 1
        assert all(c is not None for c in rows[0])
        assert len(rows) == 1, "pair sheet must have header only when 0 pairs"
    finally:
        wb.close()


def test_run_id_override(tmp_path: Path) -> None:
    """Passing an explicit ``run_id`` selects that run instead of the latest."""
    import openpyxl

    _, db_path = _seed_department(tmp_path)
    # Insert a second, more-recent run and a pair tagged to it; the
    # default "latest" pick would otherwise grab run-2, not run-1.
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO reuse_runs ("
            "run_id, department, mode, cosine_threshold, fp_distance_threshold, "
            "started_at, ended_at, status, total_pairs_planned, "
            "total_pairs_completed) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "run-2",
                "nursing",
                "full",
                0.55,
                50,
                "2026-05-25T10:00:00Z",
                "2026-05-25T10:05:00Z",
                "success",
                0,
                0,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    out = tmp_path / "override.xlsx"
    export_to_xlsx("nursing", out, db_path=db_path, run_id="run-1")

    wb = openpyxl.load_workbook(out, read_only=True)
    try:
        ws = wb["RunMeta"]
        rows = list(ws.iter_rows(values_only=True))
        payload = {row[0]: row[1] for row in rows if row and row[0] is not None}
    finally:
        wb.close()

    assert payload["run_id"] == "run-1"
