"""Pydantic v2 models for spec 011 full-stack subtitle reuse detection.

All models are immutable (frozen=True) unless noted. Import these into
service-layer code; never bypass validation by constructing dicts directly.
"""

import re
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class ReusePatternLabel(StrEnum):
    """Classification of a reuse pair by contiguity and week alignment.

    Values:
        WHOLE_SAME_WEEK: Single contiguous block reused within the same week.
        SCATTERED_SAME_WEEK: Multiple short spans reused within the same week.
        WHOLE_DIFF_WEEK: Single contiguous block reused across different weeks.
        SCATTERED_DIFF_WEEK: Multiple short spans reused across different weeks.
        RE_RECORDED_SAME_CONTENT: Same content re-recorded (spec 013 v4).
        TAIL_UPDATE: Same lecture with appended/updated tail segment (spec 013 v4).
    """

    WHOLE_SAME_WEEK = "whole-same-week"
    SCATTERED_SAME_WEEK = "scattered-same-week"
    WHOLE_DIFF_WEEK = "whole-different-week"
    SCATTERED_DIFF_WEEK = "scattered-different-week"
    RE_RECORDED_SAME_CONTENT = "re-recorded-same-content"
    TAIL_UPDATE = "tail-update"


class LayerAttribution(BaseModel):
    """Records how a single defense layer acted on a comparison pair.

    Attributes:
        layer: Which layer acted (A=length, B=baseline, C=evolution, D=whitelist).
        action: Effect applied by the layer.
        reason: English actionable explanation of why the action was taken.
    """

    model_config = {"frozen": True}

    layer: Literal["A", "B", "C", "D"]
    action: Literal["excluded", "demoted", "subtracted", "no-op"]
    reason: str


class MatchSpan(BaseModel):
    """A single contiguous segment of identical caption text between two videos.

    Attributes:
        start_a_seconds: Start time in video A (seconds).
        end_a_seconds: End time in video A (seconds).
        start_b_seconds: Start time in video B (seconds).
        end_b_seconds: End time in video B (seconds).
        length_seconds: Duration of the matching span (video A reference).
        matched_text_sample: Short sample of the matched text (50-100 chars).
        baseline_subtracted: True if Layer B removed this span from the score.
        whitelisted: True if Layer D phrase whitelist removed this span.
    """

    model_config = {"frozen": True}

    start_a_seconds: float = Field(..., ge=0.0)
    end_a_seconds: float = Field(..., ge=0.0)
    start_b_seconds: float = Field(..., ge=0.0)
    end_b_seconds: float = Field(..., ge=0.0)
    length_seconds: float = Field(..., ge=0.0)
    matched_text_sample: str
    baseline_subtracted: bool = False
    whitelisted: bool = False

    @model_validator(mode="after")
    def _end_after_start(self) -> "MatchSpan":
        if self.end_a_seconds <= self.start_a_seconds:
            raise ValueError(
                f"end_a_seconds ({self.end_a_seconds}) must be > "
                f"start_a_seconds ({self.start_a_seconds})"
            )
        if self.end_b_seconds <= self.start_b_seconds:
            raise ValueError(
                f"end_b_seconds ({self.end_b_seconds}) must be > "
                f"start_b_seconds ({self.start_b_seconds})"
            )
        return self


class VideoRef(BaseModel):
    """Reference to a single video within a channel/author context.

    Attributes:
        channel_alias: spec 003 channel alias.
        video_id: Video identifier (synthetic in tests).
        author_marker: parsed_titles professor field or '__channel_owner__'.
    """

    model_config = {"frozen": True}

    channel_alias: str
    video_id: str
    author_marker: str


class VideoPairRef(BaseModel):
    """A pair of video references yielded by the checkpoint iterator.

    Attributes:
        source_video_id: First video in the pair.
        target_video_id: Second video in the pair.
        professor_id: Professor pool this pair belongs to.
    """

    model_config = {"frozen": True}

    source_video_id: str
    target_video_id: str
    professor_id: str


class CaptionPool(BaseModel):
    """All videos belonging to one professor across potentially multiple channels.

    Attributes:
        professor_id: Professor identifier (e.g. 'prof-park-jc').
        video_refs: Ordered list of video references in this pool.
    """

    model_config = {"frozen": True}

    professor_id: str
    video_refs: list[VideoRef]


class BaselinePhrase(BaseModel):
    """A stylistic phrase associated with a professor's habitual speech patterns.

    Attributes:
        professor_id: Professor the phrase belongs to.
        phrase_normalized: R-7 normalized form used for matching.
        phrase_raw: Original text as registered (for display and audit).
        occurrences: Number of videos this phrase appeared in.
        source_video_ids: Video IDs that contributed to this phrase.
        seeded: True if added by bootstrap, False if added manually by admin.
    """

    model_config = {"frozen": True}

    professor_id: str
    phrase_normalized: str
    phrase_raw: str
    occurrences: int = Field(..., ge=1)
    source_video_ids: list[str]
    seeded: bool


class WhitelistPairEntry(BaseModel):
    """An admin-declared pair that should be excluded from reuse scoring.

    Attributes:
        source_video_id: First video of the pair.
        target_video_id: Second video of the pair.
        professor_id: Scoped professor (None = global pair exclusion).
        reason: Admin explanation for the exclusion.
        admin: Identifier of the admin who registered this entry.
        registered_at: UTC timestamp of registration.
    """

    model_config = {"frozen": True}

    source_video_id: str
    target_video_id: str
    professor_id: str | None = None
    reason: str
    admin: str
    registered_at: datetime


class WhitelistPhraseEntry(BaseModel):
    """An admin-declared phrase whose matches are excluded from scoring.

    Attributes:
        professor_id: Professor scope for this whitelist entry.
        phrase_normalized: R-7 normalized form used for matching.
        phrase_raw: Original text for display and audit.
        reason: Admin explanation for the exclusion.
        admin: Identifier of the admin who registered this entry.
        registered_at: UTC timestamp of registration.
    """

    model_config = {"frozen": True}

    professor_id: str
    phrase_normalized: str
    phrase_raw: str
    reason: str
    admin: str
    registered_at: datetime


class WhitelistView(BaseModel):
    """Aggregated view of all whitelist entries for a professor or project.

    Attributes:
        pair_entries: All pair-level whitelist entries.
        phrase_entries: All phrase-level whitelist entries.
    """

    model_config = {"frozen": True}

    pair_entries: list[WhitelistPairEntry] = Field(default_factory=list)
    phrase_entries: list[WhitelistPhraseEntry] = Field(default_factory=list)


class PairCheckpoint(BaseModel):
    """Progress metadata for an nC2 pair analysis run (resume support).

    Attributes:
        run_id: Unique run identifier (e.g. 'nc2-prof-park-jc-20260601-2300').
        professor_id: Professor whose pool is being analysed.
        matching_mode: Analysis mode used for this run.
        pair_count_total: Total pairs to process.
        pair_count_done: Pairs processed so far.
        started_at: UTC timestamp when the run began.
        last_pair_at: UTC timestamp of the last completed pair (None if none done).
        status: Current run lifecycle state.
    """

    model_config = {"frozen": True}

    run_id: str
    professor_id: str
    matching_mode: Literal["M-default", "M-nC2"]
    pair_count_total: int = Field(..., ge=0)
    pair_count_done: int = Field(..., ge=0)
    started_at: datetime
    last_pair_at: datetime | None = None
    status: Literal["in_progress", "completed", "aborted"]


_SPEC024_SUSPICION_KEYS: frozenset[str] = frozenset(
    {"i1", "i2", "i3", "i4", "i5", "i6", "i7", "i8"}
)

_SPEC024_GRADE_KEYS: tuple[str, str, str] = ("critical", "high", "moderate")

_SPEC024_BLEND_KEYS: frozenset[str] = frozenset({"subtitle", "fingerprint"})


def _default_suspicion_score_weights() -> dict[str, float]:
    """Return the spec 011 권위 default suspicion-score weights (sum=100)."""
    return {
        "i1": 25.0,
        "i2": 20.0,
        "i3": 10.0,
        "i4": 5.0,
        "i5": 5.0,
        "i6": 15.0,
        "i7": 10.0,
        "i8": 10.0,
    }


def _default_grade_thresholds() -> dict[str, int]:
    """Return the spec 011 권위 default grade thresholds (descending)."""
    return {"critical": 80, "high": 60, "moderate": 40}


def _default_blend_weights() -> dict[str, float]:
    """Return the spec 023 default subtitle/fingerprint blend weights (sum=1.0)."""
    return {"subtitle": 0.5, "fingerprint": 0.5}


class PolicyConfig(BaseModel):
    """Project-level policy thresholds loaded from policy.yaml.

    Spec 023 era keeps ``composite_weights`` (sum-to-1.0) as the
    backward-compat surface for legacy callers in ``cli/content.py``.
    Spec 024 adds the authoritative vocabulary
    (``suspicion_score_weights`` sum=100, ``grade_thresholds``
    descending, ``blend_weights`` sum=1.0) per data-model.md §3.1 +
    contracts/policy_yaml_schema.md.

    Attributes:
        layer_a_min_seconds: Minimum contiguous match length to clear Layer A.
        layer_b_bootstrap_videos: Earliest N videos to seed baseline corpus.
        layer_b_bootstrap_phrase_min_occurrence: Min N-of-bootstrap_videos
            occurrence threshold for a phrase to seed.
        layer_c_evolution_band: (low, high) cosine band that demotes to moderate.
        layer_c_gradual_dispersion_threshold: Gradual evolution dispersion ceiling.
        layer_c_gradual_position_threshold: Gradual evolution position-diversity
            ceiling.
        layer_c_cut_paste_dispersion_threshold: Cut-paste detection dispersion floor.
        layer_c_cut_paste_position_threshold: Cut-paste detection position-diversity
            floor.
        layer_d_apply_phrase_whitelist: Apply operator-registered phrase whitelist.
        layer_d_apply_pair_whitelist: Apply operator-registered pair whitelist.
        matching_cosine_cull: Cosine threshold for the 1st-pass candidate filter.
        pattern_whole_threshold_ratio: I-6/min_duration ratio for whole vs scattered.
        composite_weights: Legacy per-indicator weights (i1..i8) summing to 1.0
            (kept for backward compatibility with the spec 011 era surface).
        suspicion_score_weights: Spec 024 authoritative per-indicator weights
            (i1..i8) summing to 100.0 ± 0.01 per FR-006.
        grade_thresholds: Spec 024 absolute grade thresholds — must satisfy
            critical > high > moderate > 0 per FR-007.
        blend_weights: Spec 023 권위 subtitle/fingerprint blend weights
            (sum to 1.0 per the AND policy).
    """

    model_config = {"frozen": True}

    layer_a_min_seconds: float = Field(default=30.0, gt=0.0)
    layer_b_bootstrap_videos: int = Field(default=5, ge=1)
    layer_b_bootstrap_phrase_min_occurrence: int = Field(default=3, ge=1)
    layer_c_evolution_band: tuple[float, float] = (0.60, 0.75)
    layer_c_gradual_dispersion_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    layer_c_gradual_position_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    layer_c_cut_paste_dispersion_threshold: float = Field(default=0.4, ge=0.0, le=1.0)
    layer_c_cut_paste_position_threshold: float = Field(default=0.3, ge=0.0, le=1.0)
    layer_d_apply_phrase_whitelist: bool = True
    layer_d_apply_pair_whitelist: bool = True
    matching_cosine_cull: float = Field(default=0.55, ge=0.0, le=1.0)
    pattern_whole_threshold_ratio: float = Field(default=0.50, gt=0.0, lt=1.0)
    composite_weights: dict[str, float] = Field(
        default_factory=lambda: {
            "i1": 0.20,
            "i2": 0.20,
            "i3": 0.10,
            "i4": 0.05,
            "i5": 0.05,
            "i6": 0.20,
            "i7": 0.10,
            "i8": 0.10,
        }
    )
    suspicion_score_weights: dict[str, float] = Field(
        default_factory=_default_suspicion_score_weights
    )
    grade_thresholds: dict[str, int] = Field(
        default_factory=_default_grade_thresholds
    )
    blend_weights: dict[str, float] = Field(
        default_factory=_default_blend_weights
    )

    @field_validator("layer_c_evolution_band")
    @classmethod
    def _band_valid(cls, v: tuple[float, float]) -> tuple[float, float]:
        low, high = v
        if not (0.0 <= low < high <= 1.0):
            raise ValueError(
                f"layer_c_evolution_band must satisfy 0 <= low < high <= 1, got {v}"
            )
        return v

    @model_validator(mode="after")
    def _weights_sum_to_one(self) -> "PolicyConfig":
        total = sum(self.composite_weights.values())
        if abs(total - 1.0) > 0.01:
            raise ValueError(
                f"composite_weights must sum to 1.0 ± 0.01, got {total:.4f}"
            )
        return self

    @model_validator(mode="after")
    def _suspicion_weights_sum_to_100(self) -> "PolicyConfig":
        missing = _SPEC024_SUSPICION_KEYS - self.suspicion_score_weights.keys()
        if missing:
            raise ValueError(
                "suspicion_score_weights missing required keys: "
                f"{sorted(missing)}"
            )
        total = sum(self.suspicion_score_weights.values())
        if abs(total - 100.0) > 0.01:
            raise ValueError(
                "suspicion_score_weights must sum to 100 (spec 011 권위 0-100 "
                f"range), got {total:.4f}"
            )
        return self

    @model_validator(mode="after")
    def _grade_thresholds_descending(self) -> "PolicyConfig":
        missing = set(_SPEC024_GRADE_KEYS) - self.grade_thresholds.keys()
        if missing:
            raise ValueError(
                f"grade_thresholds missing required keys: {sorted(missing)}"
            )
        critical = self.grade_thresholds["critical"]
        high = self.grade_thresholds["high"]
        moderate = self.grade_thresholds["moderate"]
        if not (critical > high > moderate > 0):
            raise ValueError(
                "grade_thresholds must be descending critical > high > "
                f"moderate > 0, got {self.grade_thresholds}"
            )
        return self

    @model_validator(mode="after")
    def _blend_weights_sum_to_one(self) -> "PolicyConfig":
        missing = _SPEC024_BLEND_KEYS - self.blend_weights.keys()
        if missing:
            raise ValueError(
                f"blend_weights missing required keys: {sorted(missing)}"
            )
        total = sum(self.blend_weights.values())
        if abs(total - 1.0) > 0.01:
            raise ValueError(
                "blend_weights must sum to 1.0 (subtitle + fingerprint), "
                f"got {total:.4f}"
            )
        return self


class CandidatePair(BaseModel):
    """A video pair that passed the cosine cull threshold and awaits full analysis.

    Attributes:
        source_video_id: First video ID.
        target_video_id: Second video ID.
        cosine: Cosine similarity score that cleared the cull threshold.
        professor_id: Professor pool this pair belongs to.
    """

    model_config = {"frozen": True}

    source_video_id: str
    target_video_id: str
    cosine: float = Field(..., ge=0.0, le=1.0)
    professor_id: str


class TimeAxisResult(BaseModel):
    """Computed time-axis indicators for a candidate pair.

    Attributes:
        i6_longest_contiguous_seconds: I-6: length of the longest matching span.
        i7_distribution_dispersion: I-7: positional dispersion of spans along
            the video-A timeline, stdev-of-bucket-counts based (1=even, 0=clustered).
        i8_position_diversity: I-8: spread across early/middle/late timeline thirds.
        spans: All matching spans found by segment alignment.
    """

    model_config = {"frozen": True}

    i6_longest_contiguous_seconds: float = Field(..., ge=0.0)
    i7_distribution_dispersion: float = Field(..., ge=0.0)
    i8_position_diversity: float = Field(..., ge=0.0, le=1.0)
    spans: list[MatchSpan]


class ProfessorMapping(BaseModel):
    """A registration linking a channel/author combination to a professor pool.

    Attributes:
        professor_id: Destination professor pool identifier.
        display_name: Human-readable name for the professor.
        channel_alias: spec 003 channel alias.
        author_marker: Video author field or '__channel_owner__'.
        registered_at: UTC timestamp of registration.
        registered_by: Admin identifier who created this mapping.
        notes: Optional free-text notes.
    """

    model_config = {"frozen": True}

    professor_id: str
    display_name: str
    channel_alias: str
    author_marker: str
    registered_at: datetime
    registered_by: str
    notes: str | None = None


class BaselineBootstrapReport(BaseModel):
    """Summary of an automatic baseline bootstrap run for a professor.

    Attributes:
        professor_id: Professor whose corpus was bootstrapped.
        phrases_added: Number of phrases seeded into baseline_corpus.
        phrases_skipped: Number of candidates rejected (below occurrence threshold).
        sample_phrases: Up to 5 sample phrases that were added (for admin review).
    """

    model_config = {"frozen": True}

    professor_id: str
    phrases_added: int = Field(..., ge=0)
    phrases_skipped: int = Field(..., ge=0)
    sample_phrases: list[str]


# ---------------------------------------------------------------------------
# spec 023 wave — Reuse Algorithm Trust + Report Traceability (T009-T011)
# ---------------------------------------------------------------------------

_REQUIRED_DISTRIBUTION_KEYS: frozenset[str] = frozenset(
    {"p05", "p25", "p50", "p75", "p95", "min", "max", "mean", "stddev"}
)

_MMSS_PATTERN: re.Pattern[str] = re.compile(r"^\d+:\d{2}$")

_VECTOR_LENGTH: int = 1024
_MAX_E5_SEQ_LENGTH: int = 512

_LAYER_ATTRIBUTION_PLACEHOLDER_MSG: str = (
    "Layer A/B/C/D 분석: 미산출 (spec 024 wave 대기)"
)

_DEMOTED_REVIEW_STATUSES: frozenset[str] = frozenset(
    {"CONFIRMED_DUPLICATE", "FALSE_POSITIVE"}
)


class ThresholdDistribution(BaseModel):
    """Threshold + distribution metadata per reuse run (R-4 dynamic percentile).

    Wired to ``reuse_runs.threshold_distribution_json`` column (spec 023 v7).

    Attributes:
        high_cutoff_hard: Static floor for the High label (default 0.75).
        medium_cutoff_hard: Static floor for the Medium label (default 0.60).
        high_percentile_dynamic: Dynamic percentile cutoff (95.0 = top 5%).
        medium_percentile_dynamic: Dynamic percentile cutoff (80.0 = top 20%).
        evidence_score_distribution: Run-scope percentile dict; keys must be
            {p05, p25, p50, p75, p95, min, max, mean, stddev}. Values are
            evidence_score samples in [0.0, 1.0]; stddev may exceed 1.0.
        cluster_collapse_warning: True iff p25 > medium_cutoff_hard.
        cluster_collapse_message: Operator-facing diagnostic message (optional).
        pairs_skipped_short_duration: Count of pairs dropped by FR-A-4 filter.
        min_duration_sec_applied: Minimum duration filter applied (default 300).
    """

    model_config = {"frozen": True}

    high_cutoff_hard: float = Field(..., ge=0.0)
    medium_cutoff_hard: float = Field(..., ge=0.0)
    high_percentile_dynamic: float | None = None
    medium_percentile_dynamic: float | None = None
    evidence_score_distribution: dict[str, float]
    cluster_collapse_warning: bool
    cluster_collapse_message: str | None = None
    pairs_skipped_short_duration: int = Field(..., ge=0)
    min_duration_sec_applied: int = Field(..., ge=0)

    @field_validator("evidence_score_distribution")
    @classmethod
    def _distribution_shape(cls, v: dict[str, float]) -> dict[str, float]:
        missing = _REQUIRED_DISTRIBUTION_KEYS - v.keys()
        if missing:
            raise ValueError(
                f"evidence_score_distribution missing required keys: "
                f"{sorted(missing)}"
            )
        for key, value in v.items():
            if key == "stddev":
                continue
            if not (0.0 <= value <= 1.0):
                raise ValueError(
                    f"evidence_score_distribution[{key!r}] = {value} "
                    f"must be in [0.0, 1.0] (stddev is the only exemption)"
                )
        return v

    @model_validator(mode="after")
    def _monotonic_and_warning_invariant(self) -> "ThresholdDistribution":
        if self.high_cutoff_hard < self.medium_cutoff_hard:
            raise ValueError(
                f"high_cutoff_hard ({self.high_cutoff_hard}) must be "
                f">= medium_cutoff_hard ({self.medium_cutoff_hard})"
            )
        expected_warning = (
            self.evidence_score_distribution["p25"] > self.medium_cutoff_hard
        )
        if expected_warning != self.cluster_collapse_warning:
            raise ValueError(
                "cluster_collapse_warning invariant violated: expected "
                f"{expected_warning} (p25="
                f"{self.evidence_score_distribution['p25']} vs "
                f"medium_cutoff_hard={self.medium_cutoff_hard}), got "
                f"{self.cluster_collapse_warning}"
            )
        return self


class SpanInfoView(BaseModel):
    """Single ``match_spans`` row, expanded for UI rendering (FR-C-3).

    Attributes:
        span_index: Span position within the comparison (0-based).
        start_a_seconds: Start time in video A (seconds).
        end_a_seconds: End time in video A (seconds), strictly > start_a.
        start_a_mmss: ``MM:SS`` formatted start_a_seconds.
        start_b_seconds: Start time in video B (seconds).
        end_b_seconds: End time in video B (seconds), strictly > start_b.
        start_b_mmss: ``MM:SS`` formatted start_b_seconds.
        length_seconds: Duration of the matching span (video A reference).
        matched_text_sample: Short sample of the matched text (<=200 chars).
        baseline_subtracted: True if Layer B removed this span from the score.
        whitelisted: True if Layer D phrase whitelist removed this span.
    """

    model_config = {"frozen": True}

    span_index: int = Field(..., ge=0)
    start_a_seconds: float = Field(..., ge=0.0)
    end_a_seconds: float = Field(..., ge=0.0)
    start_a_mmss: str
    start_b_seconds: float = Field(..., ge=0.0)
    end_b_seconds: float = Field(..., ge=0.0)
    start_b_mmss: str
    length_seconds: float = Field(..., ge=0.0)
    matched_text_sample: str | None = None
    baseline_subtracted: bool = False
    whitelisted: bool = False

    @field_validator("start_a_mmss", "start_b_mmss")
    @classmethod
    def _validate_mmss(cls, v: str) -> str:
        if not _MMSS_PATTERN.match(v):
            raise ValueError(f"mmss must match ^\\d+:\\d{{2}}$, got {v!r}")
        return v

    @model_validator(mode="after")
    def _end_after_start(self) -> "SpanInfoView":
        if self.end_a_seconds <= self.start_a_seconds:
            raise ValueError(
                f"end_a_seconds ({self.end_a_seconds}) must be > "
                f"start_a_seconds ({self.start_a_seconds})"
            )
        if self.end_b_seconds <= self.start_b_seconds:
            raise ValueError(
                f"end_b_seconds ({self.end_b_seconds}) must be > "
                f"start_b_seconds ({self.start_b_seconds})"
            )
        return self


class PairDetail(BaseModel):
    """All evidence surfaces for the operator-facing pair detail page.

    Aggregates FR-C-1 raw signals, FR-C-2 blend metadata, FR-C-3 spans,
    FR-C-4 fingerprint coverage, FR-C-5 Layer attribution placeholder,
    FR-C-6 narrative, FR-C-7 review state, and FR-C-9 visual demotion flag.

    ``layer_attribution`` is intentionally always None in the spec 023 wave —
    Layer A/B/C/D algorithm output is deferred to spec 024.

    ``visually_demoted`` mirrors ``review_status in {CONFIRMED_DUPLICATE,
    FALSE_POSITIVE}`` (FR-C-9); the constructor enforces consistency.
    """

    model_config = {"frozen": True}

    pair_id: int
    video_a_id: str
    video_b_id: str
    department: str
    run_id: str

    # FR-C-1: raw input signals
    tier1_cosine_score: float | None
    tier1_fp_hamming: int | None
    tier1_fp_best_offset_seconds: float | None
    tier1_fp_best_offset_mmss: str | None
    tier2_subtitle_score: float | None
    tier2_fingerprint_score: float | None
    fp_bytes_a: int = Field(..., ge=0)
    fp_bytes_b: int = Field(..., ge=0)
    caption_chars_a: int = Field(..., ge=0)
    caption_chars_b: int = Field(..., ge=0)
    duration_a_sec: float = Field(..., ge=0.0)
    duration_b_sec: float = Field(..., ge=0.0)

    # FR-C-2: blend / threshold / label
    subtitle_weight: float
    fingerprint_weight: float
    blend_input_enum: Literal["BOTH", "SUBTITLE_ONLY", "FINGERPRINT_ONLY", "NEITHER"]
    high_cutoff_hard: float
    medium_cutoff_hard: float
    high_percentile_dynamic: float | None
    medium_percentile_dynamic: float | None
    evidence_score: float
    cutoff_distance: float
    confidence: Literal["high", "medium", "low"]

    # FR-C-3: subtitle match spans
    spans: list[SpanInfoView]
    spans_diagnostic: str | None = None

    # FR-C-4: fingerprint align visualization
    fingerprint_coverage_ratio: float = Field(..., ge=0.0, le=1.0)
    fingerprint_warning_short: bool

    # FR-C-5: Layer attribution placeholder (always None in spec 023)
    layer_attribution: dict | None = None
    layer_attribution_placeholder_msg: str = _LAYER_ATTRIBUTION_PLACEHOLDER_MSG

    # FR-C-6: narrative
    narrative: str

    # FR-C-7: review state
    review_status: Literal[
        "UNREVIEWED", "PENDING", "CONFIRMED_DUPLICATE", "FALSE_POSITIVE"
    ]
    reviewed_at: datetime | None = None
    reviewed_by: str | None = None

    # FR-C-9: visual demotion flag
    visually_demoted: bool

    @model_validator(mode="after")
    def _enforce_spec_023_invariants(self) -> "PairDetail":
        if self.layer_attribution is not None:
            raise ValueError(
                "layer_attribution must be None in spec 023 wave "
                "(Layer A/B/C/D is a spec 024 deliverable)"
            )
        expected_demoted = self.review_status in _DEMOTED_REVIEW_STATUSES
        if expected_demoted != self.visually_demoted:
            raise ValueError(
                "visually_demoted invariant violated: review_status="
                f"{self.review_status!r} requires visually_demoted="
                f"{expected_demoted}, got {self.visually_demoted}"
            )
        return self


class ReviewAction(BaseModel):
    """Operator review action POST body (FR-C-7).

    Attributes:
        action: Review verb — one of mark_fp, mark_confirmed, mark_pending,
            unreview. Drives the ``review_status`` state machine per
            data-model.md §6.1.
        note: Optional admin note (<=500 chars).
    """

    model_config = {"frozen": True}

    action: Literal["mark_fp", "mark_confirmed", "mark_pending", "unreview"]
    note: str | None = Field(default=None, max_length=500)


class PhraseWhitelistEntry(BaseModel):
    """Phrase whitelist registration POST body (FR-C-7, spec 011 권위).

    Attributes:
        professor_id: Professor scope (per-professor; spec 011 권위).
        phrase_normalized: R-7 normalized form (caller-side normalization).
        note: Optional admin note (<=500 chars).
    """

    model_config = {"frozen": True}

    professor_id: str
    phrase_normalized: str
    note: str | None = Field(default=None, max_length=500)


class BaselineCorpusSeed(BaseModel):
    """Baseline corpus seed registration POST body (FR-C-7, spec 011 권위).

    Attributes:
        professor_id: Professor whose baseline corpus is being seeded.
        phrase_normalized: R-7 normalized phrase form.
        weight: Seed weight in [0.0, 10.0]; default 1.0.
        note: Optional admin note (<=500 chars).
    """

    model_config = {"frozen": True}

    professor_id: str
    phrase_normalized: str
    weight: float = Field(default=1.0, ge=0.0, le=10.0)
    note: str | None = Field(default=None, max_length=500)


class ChunkSpec(BaseModel):
    """One chunk row to write to ``embeddings.parquet`` (R-1).

    Spec 023 replaces the spec 011 per-video single-vector schema with a
    per-(video_id, chunk_index) composite-PK schema. Each chunk vector is
    a 1024-dim multilingual-e5-large embedding.

    Attributes:
        video_id: Video identifier (composite PK part).
        chunk_index: 0-based chunk order (composite PK part).
        department: spec 020 권위 alias.
        chunk_start_token: Token offset where the chunk begins.
        chunk_end_token: Token offset where the chunk ends (exclusive).
        vector: 1024-dim float embedding.
    """

    model_config = {"frozen": True}

    video_id: str
    chunk_index: int = Field(ge=0)
    department: str
    chunk_start_token: int = Field(ge=0)
    chunk_end_token: int = Field(gt=0)
    vector: list[float]

    @field_validator("vector")
    @classmethod
    def _validate_vector_length(cls, v: list[float]) -> list[float]:
        if len(v) != _VECTOR_LENGTH:
            raise ValueError(
                f"vector length must be {_VECTOR_LENGTH}, got {len(v)}"
            )
        return v

    @model_validator(mode="after")
    def _validate_chunk_window(self) -> "ChunkSpec":
        if self.chunk_end_token <= self.chunk_start_token:
            raise ValueError(
                f"chunk_end_token ({self.chunk_end_token}) must be > "
                f"chunk_start_token ({self.chunk_start_token})"
            )
        span = self.chunk_end_token - self.chunk_start_token
        if span > _MAX_E5_SEQ_LENGTH:
            raise ValueError(
                f"chunk window {span} tokens exceeds e5-large max_seq_length "
                f"({_MAX_E5_SEQ_LENGTH})"
            )
        return self


# ---------------------------------------------------------------------------
# spec 024 wave — Stream X enrichment result (T012, data-model.md §3.3)
# ---------------------------------------------------------------------------


class EnrichmentResult(BaseModel):
    """Per-pair spec 024 enrichment result — the DB UPDATE input.

    Filled by the Stream X orchestrator after the Rust worker emits
    raw tier1/tier2 signals (spec 019/023). The 4 enrichment columns
    + suspicion_score + grade + reuse_pattern + layer_attribution
    + baseline subtraction surface populate the spec 011 권위
    enrichment vocabulary that the spec 023 wave left NULL.

    All numeric/Literal fields are nullable except :attr:`pair_id`
    and :attr:`layer_attribution` (which must always be present even
    when Layer A excludes the pair — the attribution records the
    exclusion reason).

    Attributes:
        pair_id: Primary key from ``comparison_results.id``.
        i6_longest_contiguous_seconds: Longest contiguous match seconds
            from match_spans; NULL when Layer A excludes the pair.
        i7_distribution_dispersion: Positional dispersion of spans along the
            video-A timeline (stdev/mean of per-bucket span-midpoint counts,
            1=spread evenly, 0=clustered); NULL when Layer A excludes the pair.
        i8_position_diversity: Spread across early/middle/late thirds
            in [0.0, 1.0]; NULL when Layer A excludes the pair.
        suspicion_score: Weighted i1..i8 composite in [0.0, 100.0];
            NULL when Layer A excludes the pair (FR-006).
        grade: One of {critical, high, moderate, normal} or NULL
            (per FR-007 + Clarification Q2).
        reuse_pattern: One of {whole-same-week, scattered-same-week,
            whole-different-week, scattered-different-week} or NULL
            (NULL when week metadata is absent, per FR-002).
        layer_attribution: Ordered list of LayerAttribution records
            (one per Layer A/B/C/D pass) — always populated.
        baseline_subtracted_length_seconds: Seconds removed by Layer B;
            0.0 when Layer B made no subtraction, NULL when Layer A
            excluded the pair.
        pre_subtraction_i2: I-2 value BEFORE Layer B subtraction (audit).
        pre_subtraction_i6: I-6 value BEFORE Layer B subtraction (audit).
    """

    model_config = {"frozen": True}

    pair_id: int
    i6_longest_contiguous_seconds: float | None = None
    i7_distribution_dispersion: float | None = None
    i8_position_diversity: float | None = None
    suspicion_score: float | None = Field(default=None, ge=0.0, le=100.0)
    grade: Literal["critical", "high", "moderate", "normal"] | None = None
    reuse_pattern: (
        Literal[
            "whole-same-week",
            "scattered-same-week",
            "whole-different-week",
            "scattered-different-week",
        ]
        | None
    ) = None
    layer_attribution: list[LayerAttribution]
    baseline_subtracted_length_seconds: float | None = None
    pre_subtraction_i2: float | None = None
    pre_subtraction_i6: float | None = None
