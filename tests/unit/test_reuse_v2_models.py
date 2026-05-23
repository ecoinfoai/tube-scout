"""RED unit tests for spec 023 Pydantic v2 models in `tube_scout.models.reuse_v2`.

These exercise every validator + Literal narrowing + JSON round-trip for the
seven new models added by Phase 2-B (T009-T011):

* ``ThresholdDistribution`` (T009, data-model.md §3)
* ``SpanInfoView``        (T010, data-model.md §5.1)
* ``PairDetail``          (T010, data-model.md §5.1)
* ``ReviewAction``        (T011, data-model.md §5.2)
* ``PhraseWhitelistEntry``(T011, data-model.md §5.3)
* ``BaselineCorpusSeed``  (T011, data-model.md §5.4)
* ``ChunkSpec``           (T011, data-model.md §5.5)

The tests will fail at import time (ImportError) until T009-T011 land the
new model classes, which is the RED signal required by Constitution §4.1
(TDD mandate).
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from tube_scout.models.reuse_v2 import (
    BaselineCorpusSeed,
    ChunkSpec,
    PairDetail,
    PhraseWhitelistEntry,
    ReviewAction,
    SpanInfoView,
    ThresholdDistribution,
)

# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


def _valid_distribution_dict() -> dict[str, float]:
    """Return a baseline percentile distribution dict (all keys, p25 below mid)."""
    return {
        "p05": 0.05,
        "p25": 0.20,
        "p50": 0.40,
        "p75": 0.65,
        "p95": 0.90,
        "min": 0.01,
        "max": 0.99,
        "mean": 0.42,
        "stddev": 0.21,
    }


@pytest.fixture
def valid_span_view_dict() -> dict:
    return {
        "span_index": 0,
        "start_a_seconds": 12.0,
        "end_a_seconds": 75.5,
        "start_a_mmss": "00:12",
        "start_b_seconds": 30.0,
        "end_b_seconds": 92.0,
        "start_b_mmss": "00:30",
        "length_seconds": 63.5,
        "matched_text_sample": "the mitochondria is the powerhouse",
        "baseline_subtracted": False,
        "whitelisted": False,
    }


@pytest.fixture
def valid_pair_detail_dict(valid_span_view_dict: dict) -> dict:
    return {
        "pair_id": 42,
        "video_a_id": "vidA",
        "video_b_id": "vidB",
        "department": "nursing",
        "run_id": "run-2026-05-24-0001",
        "tier1_cosine_score": 0.82,
        "tier1_fp_hamming": 30,
        "tier1_fp_best_offset_seconds": 12.5,
        "tier1_fp_best_offset_mmss": "00:12",
        "tier2_subtitle_score": 0.74,
        "tier2_fingerprint_score": 0.65,
        "fp_bytes_a": 1024,
        "fp_bytes_b": 1100,
        "caption_chars_a": 3500,
        "caption_chars_b": 4000,
        "duration_a_sec": 600.0,
        "duration_b_sec": 620.0,
        "subtitle_weight": 0.5,
        "fingerprint_weight": 0.5,
        "blend_input_enum": "BOTH",
        "high_cutoff_hard": 0.75,
        "medium_cutoff_hard": 0.60,
        "high_percentile_dynamic": 95.0,
        "medium_percentile_dynamic": 80.0,
        "evidence_score": 0.695,
        "cutoff_distance": 0.095,
        "confidence": "medium",
        "spans": [valid_span_view_dict],
        "spans_diagnostic": None,
        "fingerprint_coverage_ratio": 0.93,
        "fingerprint_warning_short": False,
        "layer_attribution": None,
        "layer_attribution_placeholder_msg": (
            "Layer A/B/C/D 분석: 미산출 (spec 024 wave 대기)"
        ),
        "narrative": "Both videos share a 63s contiguous span at 00:12 / 00:30.",
        "review_status": "UNREVIEWED",
        "reviewed_at": None,
        "reviewed_by": None,
        "visually_demoted": False,
    }


# ---------------------------------------------------------------------------
# ThresholdDistribution (T009)
# ---------------------------------------------------------------------------


class TestThresholdDistribution:
    def test_accepts_valid_payload(self) -> None:
        model = ThresholdDistribution(
            high_cutoff_hard=0.75,
            medium_cutoff_hard=0.60,
            high_percentile_dynamic=95.0,
            medium_percentile_dynamic=80.0,
            evidence_score_distribution=_valid_distribution_dict(),
            cluster_collapse_warning=False,
            cluster_collapse_message=None,
            pairs_skipped_short_duration=3,
            min_duration_sec_applied=300,
        )
        assert model.high_cutoff_hard == 0.75
        assert model.medium_cutoff_hard == 0.60
        assert model.cluster_collapse_warning is False

    def test_monotonic_threshold_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ThresholdDistribution(
                high_cutoff_hard=0.50,  # < medium_cutoff_hard, invalid
                medium_cutoff_hard=0.60,
                high_percentile_dynamic=None,
                medium_percentile_dynamic=None,
                evidence_score_distribution=_valid_distribution_dict(),
                cluster_collapse_warning=False,
                cluster_collapse_message=None,
                pairs_skipped_short_duration=0,
                min_duration_sec_applied=300,
            )

    def test_negative_medium_cutoff_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ThresholdDistribution(
                high_cutoff_hard=0.75,
                medium_cutoff_hard=-0.01,
                high_percentile_dynamic=None,
                medium_percentile_dynamic=None,
                evidence_score_distribution=_valid_distribution_dict(),
                cluster_collapse_warning=False,
                cluster_collapse_message=None,
                pairs_skipped_short_duration=0,
                min_duration_sec_applied=300,
            )

    def test_missing_percentile_key_rejected(self) -> None:
        bad = _valid_distribution_dict()
        del bad["p25"]
        with pytest.raises(ValidationError):
            ThresholdDistribution(
                high_cutoff_hard=0.75,
                medium_cutoff_hard=0.60,
                high_percentile_dynamic=None,
                medium_percentile_dynamic=None,
                evidence_score_distribution=bad,
                cluster_collapse_warning=False,
                cluster_collapse_message=None,
                pairs_skipped_short_duration=0,
                min_duration_sec_applied=300,
            )

    def test_percentile_out_of_range_rejected(self) -> None:
        bad = _valid_distribution_dict()
        bad["p50"] = 1.5  # > 1.0, must be rejected (stddev is the only exemption)
        with pytest.raises(ValidationError):
            ThresholdDistribution(
                high_cutoff_hard=0.75,
                medium_cutoff_hard=0.60,
                high_percentile_dynamic=None,
                medium_percentile_dynamic=None,
                evidence_score_distribution=bad,
                cluster_collapse_warning=False,
                cluster_collapse_message=None,
                pairs_skipped_short_duration=0,
                min_duration_sec_applied=300,
            )

    def test_stddev_can_exceed_one(self) -> None:
        dist = _valid_distribution_dict()
        dist["stddev"] = 1.42
        model = ThresholdDistribution(
            high_cutoff_hard=0.75,
            medium_cutoff_hard=0.60,
            high_percentile_dynamic=None,
            medium_percentile_dynamic=None,
            evidence_score_distribution=dist,
            cluster_collapse_warning=False,
            cluster_collapse_message=None,
            pairs_skipped_short_duration=0,
            min_duration_sec_applied=300,
        )
        assert model.evidence_score_distribution["stddev"] == 1.42

    def test_cluster_collapse_warning_invariant_violated(self) -> None:
        """warning=False but p25 > medium_cutoff_hard → ValidationError."""
        dist = _valid_distribution_dict()
        dist["p25"] = 0.75  # > medium_cutoff_hard=0.60
        with pytest.raises(ValidationError):
            ThresholdDistribution(
                high_cutoff_hard=0.85,
                medium_cutoff_hard=0.60,
                high_percentile_dynamic=None,
                medium_percentile_dynamic=None,
                evidence_score_distribution=dist,
                cluster_collapse_warning=False,  # should be True
                cluster_collapse_message=None,
                pairs_skipped_short_duration=0,
                min_duration_sec_applied=300,
            )

    def test_cluster_collapse_warning_invariant_satisfied(self) -> None:
        dist = _valid_distribution_dict()
        dist["p25"] = 0.75
        model = ThresholdDistribution(
            high_cutoff_hard=0.85,
            medium_cutoff_hard=0.60,
            high_percentile_dynamic=None,
            medium_percentile_dynamic=None,
            evidence_score_distribution=dist,
            cluster_collapse_warning=True,
            cluster_collapse_message="P25 of evidence above medium cutoff",
            pairs_skipped_short_duration=0,
            min_duration_sec_applied=300,
        )
        assert model.cluster_collapse_warning is True

    def test_negative_skipped_count_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ThresholdDistribution(
                high_cutoff_hard=0.75,
                medium_cutoff_hard=0.60,
                high_percentile_dynamic=None,
                medium_percentile_dynamic=None,
                evidence_score_distribution=_valid_distribution_dict(),
                cluster_collapse_warning=False,
                cluster_collapse_message=None,
                pairs_skipped_short_duration=-1,
                min_duration_sec_applied=300,
            )

    def test_json_round_trip(self) -> None:
        original = ThresholdDistribution(
            high_cutoff_hard=0.75,
            medium_cutoff_hard=0.60,
            high_percentile_dynamic=95.0,
            medium_percentile_dynamic=80.0,
            evidence_score_distribution=_valid_distribution_dict(),
            cluster_collapse_warning=False,
            cluster_collapse_message=None,
            pairs_skipped_short_duration=2,
            min_duration_sec_applied=300,
        )
        payload = original.model_dump_json()
        restored = ThresholdDistribution.model_validate_json(payload)
        assert restored == original


# ---------------------------------------------------------------------------
# SpanInfoView (T010)
# ---------------------------------------------------------------------------


class TestSpanInfoView:
    def test_accepts_valid_payload(self, valid_span_view_dict: dict) -> None:
        model = SpanInfoView(**valid_span_view_dict)
        assert model.span_index == 0
        assert model.start_a_mmss == "00:12"

    def test_start_a_after_end_a_rejected(self, valid_span_view_dict: dict) -> None:
        bad = dict(valid_span_view_dict)
        bad["end_a_seconds"] = bad["start_a_seconds"]  # not strictly greater
        with pytest.raises(ValidationError):
            SpanInfoView(**bad)

    def test_start_b_after_end_b_rejected(self, valid_span_view_dict: dict) -> None:
        bad = dict(valid_span_view_dict)
        bad["end_b_seconds"] = bad["start_b_seconds"] - 1.0
        with pytest.raises(ValidationError):
            SpanInfoView(**bad)

    def test_mmss_format_invalid_rejected(self, valid_span_view_dict: dict) -> None:
        bad = dict(valid_span_view_dict)
        bad["start_a_mmss"] = "12.34"  # not MM:SS
        with pytest.raises(ValidationError):
            SpanInfoView(**bad)

    def test_mmss_format_with_three_digit_seconds_rejected(
        self, valid_span_view_dict: dict
    ) -> None:
        bad = dict(valid_span_view_dict)
        bad["start_b_mmss"] = "1:234"  # 3-digit seconds not allowed
        with pytest.raises(ValidationError):
            SpanInfoView(**bad)

    def test_json_round_trip(self, valid_span_view_dict: dict) -> None:
        model = SpanInfoView(**valid_span_view_dict)
        restored = SpanInfoView.model_validate_json(model.model_dump_json())
        assert restored == model


# ---------------------------------------------------------------------------
# PairDetail (T010)
# ---------------------------------------------------------------------------


class TestPairDetail:
    def test_accepts_valid_payload(self, valid_pair_detail_dict: dict) -> None:
        model = PairDetail(**valid_pair_detail_dict)
        assert model.pair_id == 42
        assert model.confidence == "medium"
        assert model.review_status == "UNREVIEWED"
        assert model.layer_attribution is None

    def test_layer_attribution_always_none(
        self, valid_pair_detail_dict: dict
    ) -> None:
        bad = dict(valid_pair_detail_dict)
        bad["layer_attribution"] = {"A": "applied"}  # spec 023 forbids non-None
        with pytest.raises(ValidationError):
            PairDetail(**bad)

    def test_confidence_literal_narrowing(
        self, valid_pair_detail_dict: dict
    ) -> None:
        bad = dict(valid_pair_detail_dict)
        bad["confidence"] = "very-high"  # not in Literal set
        with pytest.raises(ValidationError):
            PairDetail(**bad)

    def test_review_status_literal_narrowing(
        self, valid_pair_detail_dict: dict
    ) -> None:
        bad = dict(valid_pair_detail_dict)
        bad["review_status"] = "REJECTED"  # not in 4-value set
        with pytest.raises(ValidationError):
            PairDetail(**bad)

    def test_blend_input_enum_literal_narrowing(
        self, valid_pair_detail_dict: dict
    ) -> None:
        bad = dict(valid_pair_detail_dict)
        bad["blend_input_enum"] = "PARTIAL"
        with pytest.raises(ValidationError):
            PairDetail(**bad)

    def test_visually_demoted_invariant_confirmed_duplicate(
        self, valid_pair_detail_dict: dict
    ) -> None:
        d = dict(valid_pair_detail_dict)
        d["review_status"] = "CONFIRMED_DUPLICATE"
        d["reviewed_at"] = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
        d["reviewed_by"] = "admin"
        d["visually_demoted"] = True
        model = PairDetail(**d)
        assert model.visually_demoted is True

    def test_visually_demoted_invariant_violation_unreviewed(
        self, valid_pair_detail_dict: dict
    ) -> None:
        d = dict(valid_pair_detail_dict)
        d["review_status"] = "UNREVIEWED"
        d["visually_demoted"] = True  # should be False for UNREVIEWED
        with pytest.raises(ValidationError):
            PairDetail(**d)

    def test_visually_demoted_invariant_violation_false_positive(
        self, valid_pair_detail_dict: dict
    ) -> None:
        d = dict(valid_pair_detail_dict)
        d["review_status"] = "FALSE_POSITIVE"
        d["reviewed_at"] = datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc)
        d["reviewed_by"] = "admin"
        d["visually_demoted"] = False  # should be True
        with pytest.raises(ValidationError):
            PairDetail(**d)

    def test_optional_tier1_signals_accept_none(
        self, valid_pair_detail_dict: dict
    ) -> None:
        d = dict(valid_pair_detail_dict)
        d["tier1_cosine_score"] = None
        d["tier1_fp_hamming"] = None
        d["tier1_fp_best_offset_seconds"] = None
        d["tier1_fp_best_offset_mmss"] = None
        d["tier2_subtitle_score"] = None
        d["tier2_fingerprint_score"] = None
        model = PairDetail(**d)
        assert model.tier1_cosine_score is None

    def test_json_round_trip(self, valid_pair_detail_dict: dict) -> None:
        model = PairDetail(**valid_pair_detail_dict)
        restored = PairDetail.model_validate_json(model.model_dump_json())
        assert restored == model


# ---------------------------------------------------------------------------
# ReviewAction (T011)
# ---------------------------------------------------------------------------


class TestReviewAction:
    @pytest.mark.parametrize(
        "action", ["mark_fp", "mark_confirmed", "mark_pending", "unreview"]
    )
    def test_accepts_valid_action(self, action: str) -> None:
        model = ReviewAction(action=action, note=None)
        assert model.action == action

    def test_rejects_unknown_action(self) -> None:
        with pytest.raises(ValidationError):
            ReviewAction(action="approve", note=None)

    def test_note_max_length_enforced(self) -> None:
        with pytest.raises(ValidationError):
            ReviewAction(action="mark_fp", note="x" * 501)

    def test_note_default_none(self) -> None:
        model = ReviewAction(action="unreview")
        assert model.note is None

    def test_json_round_trip(self) -> None:
        model = ReviewAction(action="mark_confirmed", note="duplicate of lecture 03")
        restored = ReviewAction.model_validate_json(model.model_dump_json())
        assert restored == model


# ---------------------------------------------------------------------------
# PhraseWhitelistEntry (T011)
# ---------------------------------------------------------------------------


class TestPhraseWhitelistEntry:
    def test_accepts_valid_payload(self) -> None:
        model = PhraseWhitelistEntry(
            professor_id="prof-park-jc",
            phrase_normalized="여러분 안녕하세요",
            note="opening greeting",
        )
        assert model.professor_id == "prof-park-jc"

    def test_phrase_required(self) -> None:
        with pytest.raises(ValidationError):
            PhraseWhitelistEntry(professor_id="prof-park-jc")  # type: ignore[call-arg]

    def test_note_max_length_enforced(self) -> None:
        with pytest.raises(ValidationError):
            PhraseWhitelistEntry(
                professor_id="prof-park-jc",
                phrase_normalized="여러분",
                note="x" * 501,
            )

    def test_json_round_trip(self) -> None:
        model = PhraseWhitelistEntry(
            professor_id="prof-park-jc",
            phrase_normalized="여러분",
            note=None,
        )
        restored = PhraseWhitelistEntry.model_validate_json(model.model_dump_json())
        assert restored == model


# ---------------------------------------------------------------------------
# BaselineCorpusSeed (T011)
# ---------------------------------------------------------------------------


class TestBaselineCorpusSeed:
    def test_accepts_valid_payload(self) -> None:
        model = BaselineCorpusSeed(
            professor_id="prof-park-jc",
            phrase_normalized="오늘은 이렇게",
        )
        assert model.weight == 1.0  # default

    def test_weight_lower_bound(self) -> None:
        with pytest.raises(ValidationError):
            BaselineCorpusSeed(
                professor_id="prof-park-jc",
                phrase_normalized="x",
                weight=-0.1,
            )

    def test_weight_upper_bound(self) -> None:
        with pytest.raises(ValidationError):
            BaselineCorpusSeed(
                professor_id="prof-park-jc",
                phrase_normalized="x",
                weight=10.01,
            )

    def test_weight_at_upper_bound_accepted(self) -> None:
        model = BaselineCorpusSeed(
            professor_id="prof-park-jc",
            phrase_normalized="x",
            weight=10.0,
        )
        assert model.weight == 10.0

    def test_note_max_length_enforced(self) -> None:
        with pytest.raises(ValidationError):
            BaselineCorpusSeed(
                professor_id="prof-park-jc",
                phrase_normalized="x",
                note="x" * 501,
            )

    def test_json_round_trip(self) -> None:
        model = BaselineCorpusSeed(
            professor_id="prof-park-jc",
            phrase_normalized="오늘은",
            weight=2.5,
            note="frequent opener",
        )
        restored = BaselineCorpusSeed.model_validate_json(model.model_dump_json())
        assert restored == model


# ---------------------------------------------------------------------------
# ChunkSpec (T011)
# ---------------------------------------------------------------------------


def _vec(length: int) -> list[float]:
    return [0.0] * length


class TestChunkSpec:
    def test_accepts_valid_payload(self) -> None:
        model = ChunkSpec(
            video_id="vidA",
            chunk_index=0,
            department="nursing",
            chunk_start_token=0,
            chunk_end_token=512,
            vector=_vec(1024),
        )
        assert len(model.vector) == 1024

    def test_vector_length_too_short_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ChunkSpec(
                video_id="vidA",
                chunk_index=0,
                department="nursing",
                chunk_start_token=0,
                chunk_end_token=128,
                vector=_vec(1023),
            )

    def test_vector_length_too_long_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ChunkSpec(
                video_id="vidA",
                chunk_index=0,
                department="nursing",
                chunk_start_token=0,
                chunk_end_token=128,
                vector=_vec(1025),
            )

    def test_chunk_index_negative_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ChunkSpec(
                video_id="vidA",
                chunk_index=-1,
                department="nursing",
                chunk_start_token=0,
                chunk_end_token=128,
                vector=_vec(1024),
            )

    def test_chunk_end_must_be_greater_than_start(self) -> None:
        with pytest.raises(ValidationError):
            ChunkSpec(
                video_id="vidA",
                chunk_index=0,
                department="nursing",
                chunk_start_token=128,
                chunk_end_token=128,  # equal, must be strictly greater
                vector=_vec(1024),
            )

    def test_chunk_window_exceeds_max_seq_length_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ChunkSpec(
                video_id="vidA",
                chunk_index=0,
                department="nursing",
                chunk_start_token=0,
                chunk_end_token=513,  # 513 - 0 = 513 > 512
                vector=_vec(1024),
            )

    def test_chunk_window_at_max_seq_length_accepted(self) -> None:
        model = ChunkSpec(
            video_id="vidA",
            chunk_index=0,
            department="nursing",
            chunk_start_token=0,
            chunk_end_token=512,
            vector=_vec(1024),
        )
        assert model.chunk_end_token - model.chunk_start_token == 512

    def test_json_round_trip(self) -> None:
        model = ChunkSpec(
            video_id="vidA",
            chunk_index=2,
            department="nursing",
            chunk_start_token=256,
            chunk_end_token=512,
            vector=_vec(1024),
        )
        restored = ChunkSpec.model_validate_json(model.model_dump_json())
        assert restored == model
