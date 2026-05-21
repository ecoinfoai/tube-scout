"""RED unit tests for spec 019 Pydantic models in `tube_scout.models.reuse`.

These tests will fail at import time (ModuleNotFoundError) until T017 lands
the actual model module. The RED signal proves the TDD loop is active per
Constitution §4.1.

Ref: specs/019-reuse-rust-worker/data-model.md §"Reuse Run",
"Comparison Result", "Reuse Checkpoint"; plan.md §"Models" (AnalysisInput,
ReportRow); research.md §7 (default thresholds).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from tube_scout.models.reuse import (
    AnalysisInput,
    ComparisonResult,
    ReportRow,
    ReuseCheckpoint,
    ReuseRun,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def valid_full_run_dict() -> dict:
    """A complete, valid ReuseRun payload in full mode."""
    return {
        "run_id": "11111111-1111-4111-8111-111111111111",
        "department": "간호학과",
        "mode": "full",
        "since_ts": None,
        "cosine_threshold": 0.55,
        "fp_distance_threshold": 50,
        "started_at": "2026-05-18T09:00:00",
        "ended_at": None,
        "status": "running",
        "reason": None,
        "resumable": 0,
        "total_pairs_planned": 1000,
        "total_pairs_completed": 0,
        "excluded_videos_count": 0,
        "worker_exit_code": None,
    }


@pytest.fixture
def valid_incremental_run_dict() -> dict:
    """A complete, valid ReuseRun payload in incremental mode."""
    return {
        "run_id": "22222222-2222-4222-8222-222222222222",
        "department": "간호학과",
        "mode": "incremental",
        "since_ts": "2026-05-01T00:00:00",
        "cosine_threshold": 0.55,
        "fp_distance_threshold": 50,
        "started_at": "2026-05-18T09:00:00",
        "ended_at": "2026-05-18T09:30:00",
        "status": "success",
        "reason": None,
        "resumable": 0,
        "total_pairs_planned": 200,
        "total_pairs_completed": 200,
        "excluded_videos_count": 0,
        "worker_exit_code": 0,
    }


# ---------------------------------------------------------------------------
# ReuseRun
# ---------------------------------------------------------------------------


class TestReuseRun:
    """Field constraints for ReuseRun (data-model.md §"Reuse Run")."""

    def test_reuse_run_accepts_valid_full_run(
        self, valid_full_run_dict: dict
    ) -> None:
        run = ReuseRun(**valid_full_run_dict)
        assert run.mode == "full"
        assert run.status == "running"
        assert run.cosine_threshold == 0.55
        assert run.fp_distance_threshold == 50

    def test_reuse_run_accepts_valid_incremental_run(
        self, valid_incremental_run_dict: dict
    ) -> None:
        run = ReuseRun(**valid_incremental_run_dict)
        assert run.mode == "incremental"
        assert run.since_ts == "2026-05-01T00:00:00"
        assert run.status == "success"

    def test_reuse_run_rejects_invalid_mode(
        self, valid_full_run_dict: dict
    ) -> None:
        valid_full_run_dict["mode"] = "bogus"
        with pytest.raises(ValidationError, match="mode"):
            ReuseRun(**valid_full_run_dict)

    def test_reuse_run_rejects_invalid_status(
        self, valid_full_run_dict: dict
    ) -> None:
        valid_full_run_dict["status"] = "cancelled"
        with pytest.raises(ValidationError, match="status"):
            ReuseRun(**valid_full_run_dict)

    def test_reuse_run_accepts_all_valid_statuses(
        self, valid_full_run_dict: dict
    ) -> None:
        for status in ("running", "success", "partial", "failed"):
            valid_full_run_dict["status"] = status
            run = ReuseRun(**valid_full_run_dict)
            assert run.status == status

    def test_reuse_run_rejects_invalid_resumable(
        self, valid_full_run_dict: dict
    ) -> None:
        valid_full_run_dict["resumable"] = 2
        with pytest.raises(ValidationError, match="resumable"):
            ReuseRun(**valid_full_run_dict)

    def test_reuse_run_rejects_cosine_threshold_above_range(
        self, valid_full_run_dict: dict
    ) -> None:
        valid_full_run_dict["cosine_threshold"] = 1.5
        with pytest.raises(ValidationError, match="cosine_threshold"):
            ReuseRun(**valid_full_run_dict)

    def test_reuse_run_rejects_cosine_threshold_below_range(
        self, valid_full_run_dict: dict
    ) -> None:
        valid_full_run_dict["cosine_threshold"] = -0.1
        with pytest.raises(ValidationError, match="cosine_threshold"):
            ReuseRun(**valid_full_run_dict)

    def test_reuse_run_rejects_negative_fp_distance_threshold(
        self, valid_full_run_dict: dict
    ) -> None:
        valid_full_run_dict["fp_distance_threshold"] = -1
        with pytest.raises(ValidationError, match="fp_distance_threshold"):
            ReuseRun(**valid_full_run_dict)

    def test_reuse_run_rejects_negative_total_pairs_planned(
        self, valid_full_run_dict: dict
    ) -> None:
        valid_full_run_dict["total_pairs_planned"] = -1
        with pytest.raises(ValidationError, match="total_pairs_planned"):
            ReuseRun(**valid_full_run_dict)

    def test_reuse_run_rejects_empty_department(
        self, valid_full_run_dict: dict
    ) -> None:
        valid_full_run_dict["department"] = ""
        with pytest.raises(ValidationError, match="department"):
            ReuseRun(**valid_full_run_dict)


# ---------------------------------------------------------------------------
# ComparisonResult
# ---------------------------------------------------------------------------


class TestComparisonResult:
    """Field constraints for ComparisonResult (data-model.md §"Comparison Result")."""

    def test_comparison_result_accepts_legacy_row(self) -> None:
        """v4-era row with only legacy columns must still validate."""
        row = ComparisonResult(
            video_a_id="aaa111",
            video_b_id="bbb222",
            i2_cosine_similarity=0.82,
            audio_fp_hamming=12,
        )
        assert row.video_a_id == "aaa111"
        assert row.run_id is None
        assert row.confidence is None

    def test_comparison_result_accepts_v5_row(self) -> None:
        """v5 row with run_id, tier scores, confidence must validate."""
        row = ComparisonResult(
            video_a_id="aaa111",
            video_b_id="bbb222",
            i2_cosine_similarity=None,
            audio_fp_hamming=None,
            run_id="11111111-1111-4111-8111-111111111111",
            tier1_cosine_score=0.78,
            tier1_fp_hamming=18,
            tier2_evidence_score=0.81,
            span_info_json='[{"start": 0.0, "end": 12.5}]',
            confidence="high",
            evaluated_at="2026-05-18T09:15:00",
        )
        assert row.confidence == "high"
        assert row.tier2_evidence_score == 0.81

    def test_comparison_result_rejects_video_a_id_geq_b(self) -> None:
        """Application contract: video_a_id < video_b_id (lexicographic)."""
        with pytest.raises(ValidationError, match="video_a_id"):
            ComparisonResult(
                video_a_id="zzz999",
                video_b_id="aaa111",
            )

    def test_comparison_result_rejects_video_a_id_equal_b(self) -> None:
        """video_a_id == video_b_id is also forbidden (no self-pair)."""
        with pytest.raises(ValidationError, match="video_a_id"):
            ComparisonResult(
                video_a_id="same01",
                video_b_id="same01",
            )

    def test_comparison_result_rejects_invalid_confidence(self) -> None:
        with pytest.raises(ValidationError, match="confidence"):
            ComparisonResult(
                video_a_id="aaa111",
                video_b_id="bbb222",
                confidence="excellent",
            )

    def test_comparison_result_accepts_all_valid_confidences(self) -> None:
        for conf in ("high", "medium", "low"):
            row = ComparisonResult(
                video_a_id="aaa111",
                video_b_id="bbb222",
                confidence=conf,
            )
            assert row.confidence == conf


# ---------------------------------------------------------------------------
# ReuseCheckpoint
# ---------------------------------------------------------------------------


class TestReuseCheckpoint:
    """Field constraints for ReuseCheckpoint (data-model.md §"Reuse Checkpoint")."""

    def test_reuse_checkpoint_accepts_valid_row(self) -> None:
        cp = ReuseCheckpoint(
            run_id="11111111-1111-4111-8111-111111111111",
            last_completed_pair_idx=1023,
            last_committed_at="2026-05-18T09:10:00",
            pair_iterator_state=None,
        )
        assert cp.last_completed_pair_idx == 1023
        assert cp.pair_iterator_state is None

    def test_reuse_checkpoint_accepts_blob_state(self) -> None:
        cp = ReuseCheckpoint(
            run_id="11111111-1111-4111-8111-111111111111",
            last_completed_pair_idx=0,
            last_committed_at="2026-05-18T09:10:00",
            pair_iterator_state=b"\x00\x01\x02",
        )
        assert cp.pair_iterator_state == b"\x00\x01\x02"

    def test_reuse_checkpoint_rejects_negative_pair_idx(self) -> None:
        with pytest.raises(ValidationError, match="last_completed_pair_idx"):
            ReuseCheckpoint(
                run_id="11111111-1111-4111-8111-111111111111",
                last_completed_pair_idx=-1,
                last_committed_at="2026-05-18T09:10:00",
            )

    def test_reuse_checkpoint_rejects_empty_run_id(self) -> None:
        with pytest.raises(ValidationError, match="run_id"):
            ReuseCheckpoint(
                run_id="",
                last_completed_pair_idx=0,
                last_committed_at="2026-05-18T09:10:00",
            )


# ---------------------------------------------------------------------------
# AnalysisInput
# ---------------------------------------------------------------------------


class TestAnalysisInput:
    """Operator-supplied parameters for a reuse analysis run (plan.md §Models)."""

    def test_analysis_input_full_mode_no_since(self) -> None:
        ai = AnalysisInput(department="간호학과", mode="full")
        assert ai.mode == "full"
        assert ai.since_ts is None

    def test_analysis_input_incremental_requires_since(self) -> None:
        with pytest.raises(ValidationError, match="since_ts"):
            AnalysisInput(department="간호학과", mode="incremental")

    def test_analysis_input_incremental_with_since_ok(self) -> None:
        ai = AnalysisInput(
            department="간호학과",
            mode="incremental",
            since_ts="2026-05-01T00:00:00",
        )
        assert ai.mode == "incremental"
        assert ai.since_ts == "2026-05-01T00:00:00"

    def test_analysis_input_default_thresholds_match_research_defaults(
        self,
    ) -> None:
        """research.md §7: cosine 0.55 / fp_distance 50."""
        ai = AnalysisInput(department="간호학과", mode="full")
        assert ai.cosine_threshold == 0.55
        assert ai.fp_distance_threshold == 50

    def test_analysis_input_default_top_n_is_50(self) -> None:
        ai = AnalysisInput(department="간호학과", mode="full")
        assert ai.top_n == 50

    def test_analysis_input_default_flags_false(self) -> None:
        ai = AnalysisInput(department="간호학과", mode="full")
        assert ai.no_new_pair_nc2 is False
        assert ai.force is False

    def test_analysis_input_default_output_dir_none(self) -> None:
        ai = AnalysisInput(department="간호학과", mode="full")
        assert ai.output_dir is None

    def test_analysis_input_output_dir_is_path(self, tmp_path: Path) -> None:
        ai = AnalysisInput(
            department="간호학과", mode="full", output_dir=tmp_path
        )
        assert isinstance(ai.output_dir, Path)

    def test_analysis_input_rejects_empty_department(self) -> None:
        with pytest.raises(ValidationError, match="department"):
            AnalysisInput(department="", mode="full")

    def test_analysis_input_rejects_invalid_mode(self) -> None:
        with pytest.raises(ValidationError, match="mode"):
            AnalysisInput(department="간호학과", mode="weird")

    def test_analysis_input_rejects_cosine_threshold_out_of_range(self) -> None:
        with pytest.raises(ValidationError, match="cosine_threshold"):
            AnalysisInput(
                department="간호학과", mode="full", cosine_threshold=1.5
            )

    def test_analysis_input_rejects_negative_fp_distance(self) -> None:
        with pytest.raises(ValidationError, match="fp_distance_threshold"):
            AnalysisInput(
                department="간호학과", mode="full", fp_distance_threshold=-1
            )

    def test_analysis_input_rejects_negative_top_n(self) -> None:
        with pytest.raises(ValidationError, match="top_n"):
            AnalysisInput(department="간호학과", mode="full", top_n=-1)


# ---------------------------------------------------------------------------
# ReportRow
# ---------------------------------------------------------------------------


class TestReportRow:
    """Top-N HTML report row schema (plan.md §Models)."""

    def test_report_row_accepts_valid_high_confidence(self) -> None:
        row = ReportRow(
            video_a_id="aaa111",
            title_a="3주차 1차시 강의",
            video_b_id="bbb222",
            title_b="3주차 2차시 강의",
            tier1_cosine_score=0.81,
            tier1_fp_hamming=14,
            tier2_evidence_score=0.83,
            confidence="high",
            span_info=[{"start": 0.0, "end": 12.5}],
        )
        assert row.confidence == "high"
        assert row.span_info is not None
        assert row.span_info[0]["start"] == 0.0

    def test_report_row_accepts_none_titles_and_spans(self) -> None:
        row = ReportRow(
            video_a_id="aaa111",
            title_a=None,
            video_b_id="bbb222",
            title_b=None,
            tier1_cosine_score=0.60,
            tier1_fp_hamming=None,
            tier2_evidence_score=0.62,
            confidence="medium",
            span_info=None,
        )
        assert row.title_a is None
        assert row.title_b is None
        assert row.span_info is None

    def test_report_row_rejects_invalid_confidence(self) -> None:
        with pytest.raises(ValidationError, match="confidence"):
            ReportRow(
                video_a_id="aaa111",
                video_b_id="bbb222",
                confidence="best",
            )

    def test_report_row_accepts_all_valid_confidences(self) -> None:
        for conf in ("high", "medium", "low"):
            row = ReportRow(
                video_a_id="aaa111",
                video_b_id="bbb222",
                confidence=conf,
            )
            assert row.confidence == conf
