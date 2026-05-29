"""End-to-end integration tests for spec 024 enrichment lifecycle (T019 RED).

Verifies the data-model.md §4.1 pipeline:

    Rust worker → _apply_enrichment_layer → UPDATE comparison_results
    → HTML report 4 surfaces → admin web UI surfaces

These tests are intentionally minimal — they exercise the Python
``_apply_enrichment_layer`` hook in isolation against a SQLite v9 fixture
so the orchestrator + reporting + spec 011 권위 enrichment columns can
be observed without spawning the Rust binary.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest


def _seed_v9_db_with_pairs(
    tmp_path: Path,
    *,
    long_match_seconds: float = 1200.0,
    short_match_seconds: float = 10.0,
    with_durations: bool = True,
) -> tuple[Path, str, int, int]:
    """Seed a v9 SQLite DB with one Layer-A-pass + one Layer-A-fail pair.

    Args:
        tmp_path: pytest tmp_path.
        long_match_seconds: i6 length for the eligible pair.
        short_match_seconds: i6 length for the ineligible pair
            (below ``layer_a_min_seconds=30`` default).
        with_durations: when False, video_metadata rows are inserted with
            NULL ``duration_seconds`` (spec 024 missing-duration regression).

    Returns:
        (db_path, run_id, eligible_pair_id, ineligible_pair_id).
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
    migrate.migrate_to_v8(db_path)
    migrate.migrate_to_v9(db_path)

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = OFF")
    now = datetime.now(UTC).isoformat()
    run_id = "run-spec024-e2e-001"
    cur = conn.cursor()

    cur.execute(
        "INSERT INTO channel_metadata (youtube_channel_id, channel_alias, source, ingested_at) "
        "VALUES (?, ?, 'takeout', ?)",
        ("ch_nursing", "nursing", now),
    )
    cur.execute(
        "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
        "source, ingested_at) VALUES (?, ?, ?, ?, 'takeout', ?)",
        ("vidA", "ch_nursing", "강의 A", 1800.0 if with_durations else None, now),
    )
    cur.execute(
        "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
        "source, ingested_at) VALUES (?, ?, ?, ?, 'takeout', ?)",
        ("vidB", "ch_nursing", "강의 B", 1820.0 if with_durations else None, now),
    )
    cur.execute(
        "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
        "source, ingested_at) VALUES (?, ?, ?, ?, 'takeout', ?)",
        ("vidC", "ch_nursing", "강의 C", 1500.0 if with_durations else None, now),
    )
    cur.execute(
        "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
        "source, ingested_at) VALUES (?, ?, ?, ?, 'takeout', ?)",
        ("vidD", "ch_nursing", "강의 D", 1600.0, now),
    )
    cur.execute(
        "INSERT INTO reuse_runs (run_id, department, mode, cosine_threshold, "
        "fp_distance_threshold, started_at, status) "
        "VALUES (?, 'nursing', 'full', 0.6, 800, ?, 'success')",
        (run_id, now),
    )

    # Eligible pair — long match
    cur.execute(
        "INSERT INTO comparison_results ("
        "run_id, video_a_id, video_b_id, source_video_id, target_video_id, "
        "tier1_cosine_score, tier1_fp_hamming, "
        "tier2_evidence_score, confidence, "
        "evaluated_at, created_at, i1_hash_match, matching_mode"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'M-default')",
        (
            run_id, "vidA", "vidB", "vidA", "vidB",
            0.92, 800, 0.83, "high",
            now, now,
        ),
    )
    eligible_pair_id = cur.lastrowid

    cur.execute(
        "INSERT INTO match_spans (comparison_id, span_index, start_a_seconds, "
        "end_a_seconds, start_b_seconds, end_b_seconds, length_seconds, "
        "matched_text_sample, baseline_subtracted, whitelisted) "
        "VALUES (?, 0, 0.0, ?, 0.0, ?, ?, ?, 0, 0)",
        (
            eligible_pair_id, long_match_seconds, long_match_seconds,
            long_match_seconds, "강의 내용 동일",
        ),
    )

    # Ineligible pair — short match (Layer A excludes)
    cur.execute(
        "INSERT INTO comparison_results ("
        "run_id, video_a_id, video_b_id, source_video_id, target_video_id, "
        "tier1_cosine_score, tier1_fp_hamming, "
        "tier2_evidence_score, confidence, "
        "evaluated_at, created_at, i1_hash_match, matching_mode"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'M-default')",
        (
            run_id, "vidC", "vidD", "vidC", "vidD",
            0.55, 1500, 0.38, "low",
            now, now,
        ),
    )
    ineligible_pair_id = cur.lastrowid

    cur.execute(
        "INSERT INTO match_spans (comparison_id, span_index, start_a_seconds, "
        "end_a_seconds, start_b_seconds, end_b_seconds, length_seconds, "
        "matched_text_sample, baseline_subtracted, whitelisted) "
        "VALUES (?, 0, 0.0, ?, 0.0, ?, ?, ?, 0, 0)",
        (
            ineligible_pair_id, short_match_seconds, short_match_seconds,
            short_match_seconds, "짧은 문구",
        ),
    )

    conn.commit()
    conn.close()
    return db_path, run_id, eligible_pair_id, ineligible_pair_id


def test_null_ratio_zero_on_eligible_pairs(tmp_path: Path) -> None:
    """Layer A 통과 페어의 enrichment 컬럼이 모두 non-NULL이어야 함."""
    from tube_scout.services.reuse_orchestrator import _apply_enrichment_layer

    db_path, run_id, eligible_pair_id, _ = _seed_v9_db_with_pairs(tmp_path)
    _apply_enrichment_layer(db_path=db_path, run_id=run_id, department_alias="nursing")

    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT i6_longest_contiguous_seconds, i7_distribution_dispersion, "
        "i8_position_diversity, suspicion_score, grade, layer_attribution "
        "FROM comparison_results WHERE id = ?",
        (eligible_pair_id,),
    ).fetchone()
    conn.close()

    assert row is not None
    i6, i7, i8, suspicion, grade, layer_attr_json = row
    assert i6 is not None
    assert i7 is not None
    assert i8 is not None
    assert suspicion is not None
    assert grade is not None
    assert layer_attr_json is not None


def test_layer_a_excluded_pairs_remain_null(tmp_path: Path) -> None:
    """Layer A 미통과 페어는 suspicion_score / grade NULL을 유지."""
    from tube_scout.services.reuse_orchestrator import _apply_enrichment_layer

    db_path, run_id, _, ineligible_pair_id = _seed_v9_db_with_pairs(tmp_path)
    _apply_enrichment_layer(db_path=db_path, run_id=run_id, department_alias="nursing")

    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT suspicion_score, grade, reuse_pattern, layer_attribution "
        "FROM comparison_results WHERE id = ?",
        (ineligible_pair_id,),
    ).fetchone()
    conn.close()

    assert row is not None
    suspicion, grade, reuse_pattern, layer_attr_json = row
    assert suspicion is None
    assert grade is None
    assert reuse_pattern is None
    # Layer attribution still populated (records the Layer A exclusion)
    assert layer_attr_json is not None
    parsed = json.loads(layer_attr_json)
    assert isinstance(parsed, list)
    a_attrs = [a for a in parsed if a.get("layer") == "A"]
    assert any(a.get("action") == "excluded" for a in a_attrs)


def test_missing_duration_pair_not_inflated(tmp_path: Path) -> None:
    """spec 024 fix: a Layer-A-pass pair whose videos lack duration metadata
    must NOT receive the inverted-placeholder (i3/i4) + floored-duration
    (i5/i6) suspicion floor. Before the fix, missing duration forced those
    indicators to a spurious full-weight 1.0 and inflated the grade.
    """
    from tube_scout.services.reuse_orchestrator import _apply_enrichment_layer

    db_path, run_id, eligible_pair_id, _ = _seed_v9_db_with_pairs(
        tmp_path, with_durations=False
    )
    _apply_enrichment_layer(
        db_path=db_path, run_id=run_id, department_alias="nursing"
    )

    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT suspicion_score, grade FROM comparison_results WHERE id = ?",
        (eligible_pair_id,),
    ).fetchone()
    conn.close()

    suspicion, grade = row
    # The pair still passes Layer A (long span) so it IS scored …
    assert suspicion is not None
    # … but with i3/i4 placeholders + missing-duration i5/i6 contributing 0,
    # only i1 (cosine) + i2 (tier2 evidence) remain live. The removed floor
    # (≈ +20..35 pts) must not inflate it into the high/critical buckets.
    assert grade not in ("critical", "high"), (
        f"missing-duration pair inflated to {grade!r} (suspicion={suspicion})"
    )
    assert suspicion < 50.0, f"placeholder floor not removed: {suspicion}"


def test_html_report_renders_4_distribution_surfaces(tmp_path: Path) -> None:
    """HTML report exposes 4 spec 024 distribution surfaces (pattern / Layer / grade / score)."""
    from tube_scout.services.reuse_orchestrator import _apply_enrichment_layer
    from tube_scout.services.reuse_report import generate_report

    db_path, run_id, _, _ = _seed_v9_db_with_pairs(tmp_path)
    _apply_enrichment_layer(db_path=db_path, run_id=run_id, department_alias="nursing")

    out_dir = tmp_path / "report-out"
    out_dir.mkdir()
    artifacts = generate_report(run_id=run_id, output_dir=out_dir, db_path=db_path)
    html = artifacts.index_html.read_text(encoding="utf-8")
    # 4 spec 024 surfaces — assert by id/section name (allow Korean labels)
    assert "reuse-pattern-distribution" in html or "재사용 패턴 분포" in html
    assert "layer-action-distribution" in html or "Layer A/B/C/D 작동" in html
    assert "grade-distribution" in html or "등급 분포" in html
    assert "suspicion-score-distribution" in html or "의심 점수 분포" in html


def test_baseline_subtraction_before_after_values_preserved(tmp_path: Path) -> None:
    """pre_subtraction_i2 / pre_subtraction_i6 columns are written by the layer."""
    from tube_scout.services.reuse_orchestrator import _apply_enrichment_layer

    db_path, run_id, eligible_pair_id, _ = _seed_v9_db_with_pairs(tmp_path)
    _apply_enrichment_layer(db_path=db_path, run_id=run_id, department_alias="nursing")

    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT pre_subtraction_i2, pre_subtraction_i6, "
        "baseline_subtracted_length_seconds "
        "FROM comparison_results WHERE id = ?",
        (eligible_pair_id,),
    ).fetchone()
    conn.close()

    assert row is not None
    pre_i2, pre_i6, baseline_sub_seconds = row
    assert pre_i2 is not None
    assert pre_i6 is not None
    # baseline_subtracted_length_seconds may be 0.0 (no baseline) but must not be NULL
    assert baseline_sub_seconds is not None


def test_i6_uses_match_spans_from_v7(tmp_path: Path) -> None:
    """i6 is computed from match_spans (spec 023 v7), not from raw tier1 columns."""
    from tube_scout.services.reuse_orchestrator import _apply_enrichment_layer

    # Use a custom long_match_seconds to verify it propagates into i6
    db_path, run_id, eligible_pair_id, _ = _seed_v9_db_with_pairs(
        tmp_path, long_match_seconds=999.0
    )
    _apply_enrichment_layer(db_path=db_path, run_id=run_id, department_alias="nursing")

    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT i6_longest_contiguous_seconds FROM comparison_results WHERE id = ?",
        (eligible_pair_id,),
    ).fetchone()
    conn.close()

    assert row is not None
    i6 = row[0]
    # i6 should match the longest span in match_spans (999.0 seconds)
    assert i6 == pytest.approx(999.0, rel=0.01)
