"""Pydantic v2 models for spec 019 reuse-rust-worker.

Schema contracts shared between the Python orchestrator and the Rust
analysis worker. Five models mirror SQLite v5 rows and CLI inputs
(ReuseRun, ComparisonResult, ReuseCheckpoint, AnalysisInput, ReportRow);
two models cover worker IPC over the stdout JSON-line channel
(ProgressRecord, WorkerSummary).

References:
    specs/019-reuse-rust-worker/data-model.md §"Reuse Run",
    "Comparison Result", "Reuse Checkpoint".
    specs/019-reuse-rust-worker/plan.md §"Models".
    specs/019-reuse-rust-worker/contracts/worker-protocol.md §3
    (progress / warning / summary line shapes).
    specs/019-reuse-rust-worker/research.md §7 (default thresholds).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

__all__ = [
    "AnalysisInput",
    "ComparisonResult",
    "ProgressRecord",
    "ReportRow",
    "ReuseCheckpoint",
    "ReuseRun",
    "WorkerSummary",
]


# ---------------------------------------------------------------------------
# Simple / leaf models
# ---------------------------------------------------------------------------


class ReuseCheckpoint(BaseModel):
    """Resume-point row for an in-flight reuse run.

    Mirrors SQLite v5 table ``reuse_checkpoints``. Written by the Rust
    worker at every batch boundary and read by the Python orchestrator
    on ``--resume``.

    Attributes:
        run_id: UUID of the owning ``reuse_runs`` row. Non-empty.
        last_completed_pair_idx: Zero-based index of the last pair fully
            committed to ``comparison_results``. Non-negative.
        last_committed_at: ISO-8601 UTC timestamp of the commit.
        pair_iterator_state: Opaque worker-defined blob used to rebuild
            the pair iterator after restart; ``None`` for stateless
            iterators.
    """

    run_id: str = Field(..., min_length=1)
    last_completed_pair_idx: int = Field(..., ge=0)
    last_committed_at: str
    pair_iterator_state: bytes | None = None


class ReportRow(BaseModel):
    """Single row in the Top-N HTML report.

    Materialized by the Python orchestrator from the joined view of
    ``comparison_results`` + ``video_metadata`` after the Rust worker
    finishes. The HTML template (T029) iterates over a list of these.

    Attributes:
        video_a_id: Lexicographically smaller video ID of the pair.
        title_a: Display title for video_a (``None`` if metadata missing).
        video_b_id: Lexicographically larger video ID of the pair.
        title_b: Display title for video_b (``None`` if metadata missing).
        tier1_cosine_score: I2 cosine similarity in [0, 1] or ``None``
            for legacy v4 rows.
        tier1_fp_hamming: Chromaprint hamming distance or ``None`` when
            either side has no fingerprint.
        tier2_evidence_score: Composite evidence score from spec 011
            scorer; ``None`` if Tier 2 was not run for this pair.
        confidence: Categorical bucket assigned by the scorer.
        span_info: Decoded ``span_info_json`` — list of
            ``{"start": float, "end": float}`` ranges, or ``None``.
    """

    video_a_id: str
    title_a: str | None = None
    video_b_id: str
    title_b: str | None = None
    tier1_cosine_score: float | None = None
    tier1_fp_hamming: int | None = None
    tier2_evidence_score: float | None = None
    confidence: Literal["high", "medium", "low"]
    span_info: list[dict[str, Any]] | None = None


class ProgressRecord(BaseModel):
    """One line emitted by the Rust worker over stdout during a run.

    Contract: ``specs/019-reuse-rust-worker/contracts/worker-protocol.md``
    §3.1 (tick) and §3.2 (warning). The orchestrator parses these line
    by line to drive the Rich progress bar and surface warnings.

    Attributes:
        ts: ISO-8601 UTC emission timestamp.
        phase: Pipeline phase the worker is currently in.
        done: Number of pairs already finished.
        total: Total pairs planned for the run.
        eta_sec: Estimated seconds remaining; ``0.0`` when unknown.
        run_id: UUID of the owning ``reuse_runs`` row.
        warning: Optional warning code (e.g. ``"embedding_missing"``).
        video_id: Optional video ID associated with the warning.
    """

    ts: str
    phase: Literal["init", "tier1", "tier2", "writing", "done"]
    done: int = Field(..., ge=0)
    total: int = Field(..., ge=0)
    eta_sec: float = Field(..., ge=0.0)
    run_id: str
    warning: str | None = None
    video_id: str | None = None


class WorkerSummary(BaseModel):
    """Final-tick summary payload from the Rust worker.

    Contract: ``specs/019-reuse-rust-worker/contracts/worker-protocol.md``
    §3.3. Emitted exactly once on the ``phase="done"`` line so the
    orchestrator can render run totals and finalize the run row.

    Attributes:
        pairs_evaluated_tier1: Pairs scored by the I2-cosine + FP gate.
        pairs_passed_tier1: Subset that survived Tier 1 and entered
            Tier 2 evidence scoring.
        pairs_evaluated_tier2: Pairs scored by Tier 2.
        confidence_high: Final count bucketed as ``"high"``.
        confidence_medium: Final count bucketed as ``"medium"``.
        confidence_low: Final count bucketed as ``"low"``.
        excluded_videos: IDs of videos skipped entirely (no embedding,
            short, blacklisted, etc.).
    """

    pairs_evaluated_tier1: int = Field(..., ge=0)
    pairs_passed_tier1: int = Field(..., ge=0)
    pairs_evaluated_tier2: int = Field(..., ge=0)
    confidence_high: int = Field(..., ge=0)
    confidence_medium: int = Field(..., ge=0)
    confidence_low: int = Field(..., ge=0)
    excluded_videos: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# ComparisonResult
# ---------------------------------------------------------------------------


class ComparisonResult(BaseModel):
    """One row in SQLite v5 ``comparison_results``.

    Carries both the legacy v4 columns (``i2_cosine_similarity``,
    ``audio_fp_hamming``) and the spec 019 v5 columns (``run_id``,
    ``tier1_*``, ``tier2_evidence_score``, ``span_info_json``,
    ``confidence``, ``evaluated_at``). All v5 columns are nullable so
    rows written by older workers still validate.

    The pair is canonically ordered: ``video_a_id < video_b_id``
    (lexicographic). This invariant means each unordered video pair
    appears at most once in the table.

    Attributes:
        video_a_id: Lexicographically smaller video ID.
        video_b_id: Lexicographically larger video ID.
        i2_cosine_similarity: v4 legacy column; cosine in [-1, 1].
        audio_fp_hamming: v4 legacy column; hamming distance.
        run_id: v5 — owning ``reuse_runs`` UUID.
        tier1_cosine_score: v5 — Tier 1 cosine score.
        tier1_fp_hamming: v5 — Tier 1 fingerprint distance.
        tier2_evidence_score: v5 — Tier 2 composite evidence score.
        span_info_json: v5 — JSON array of matched time spans.
        confidence: v5 — ``"high" | "medium" | "low"`` or ``None``.
        evaluated_at: v5 — ISO-8601 UTC evaluation timestamp.

    Raises:
        ValidationError: If ``video_a_id >= video_b_id``.
    """

    video_a_id: str
    video_b_id: str
    i2_cosine_similarity: float | None = None
    audio_fp_hamming: int | None = None
    run_id: str | None = None
    tier1_cosine_score: float | None = None
    tier1_fp_hamming: int | None = None
    tier2_evidence_score: float | None = None
    span_info_json: str | None = None
    confidence: Literal["high", "medium", "low"] | None = None
    evaluated_at: str | None = None

    @model_validator(mode="after")
    def _check_video_pair_order(self) -> ComparisonResult:
        """Enforce the canonical ``video_a_id < video_b_id`` ordering.

        Returns:
            The validated instance unchanged.

        Raises:
            ValueError: If the pair is equal or out of order. Pydantic
                wraps this as a ``ValidationError`` whose loc contains
                ``video_a_id``.
        """
        if self.video_a_id >= self.video_b_id:
            raise ValueError(
                "video_a_id must be lexicographically less than video_b_id "
                f"(got video_a_id={self.video_a_id!r}, "
                f"video_b_id={self.video_b_id!r})"
            )
        return self


# ---------------------------------------------------------------------------
# ReuseRun
# ---------------------------------------------------------------------------


class ReuseRun(BaseModel):
    """One row in SQLite v5 ``reuse_runs``.

    Tracks the lifecycle of a department-scoped reuse analysis run.
    Written by the Python orchestrator at start, updated by the worker
    at progress ticks, finalized on exit.

    Attributes:
        run_id: UUID for this run (primary key).
        department: Department alias being analyzed; non-empty.
        mode: ``"full"`` (nC2 over all videos) or ``"incremental"``
            (new videos vs existing).
        since_ts: ISO-8601 cutoff for incremental mode; ``None`` for
            full mode.
        cosine_threshold: Tier 1 cosine cutoff in [0, 1].
        fp_distance_threshold: Tier 1 fingerprint hamming cutoff, ≥ 0.
        started_at: ISO-8601 UTC start timestamp.
        ended_at: ISO-8601 UTC end timestamp; ``None`` while running.
        status: Run lifecycle bucket.
        reason: Free-form English reason on partial/failed exit.
        resumable: ``1`` if the run can be resumed, ``0`` otherwise.
        total_pairs_planned: Pair count computed at start; ≥ 0.
        total_pairs_completed: Pairs fully scored; ≥ 0.
        excluded_videos_count: Count of skipped videos; ≥ 0.
        worker_exit_code: POSIX exit code of the Rust subprocess.
    """

    run_id: str = Field(..., min_length=1)
    department: str = Field(..., min_length=1)
    mode: Literal["full", "incremental"]
    since_ts: str | None = None
    cosine_threshold: float = Field(..., ge=0.0, le=1.0)
    fp_distance_threshold: int = Field(..., ge=0)
    started_at: str
    ended_at: str | None = None
    status: Literal["running", "success", "partial", "failed"]
    reason: str | None = None
    resumable: int = Field(..., ge=0, le=1)
    total_pairs_planned: int = Field(default=0, ge=0)
    total_pairs_completed: int = Field(default=0, ge=0)
    excluded_videos_count: int = Field(default=0, ge=0)
    worker_exit_code: int | None = None


# ---------------------------------------------------------------------------
# AnalysisInput (validator-heavy)
# ---------------------------------------------------------------------------


class AnalysisInput(BaseModel):
    """Operator-supplied parameters for ``tube-scout reuse analyze``.

    Built from CLI flags by ``cli/reuse.py``; passed to the orchestrator
    which materializes a ``ReuseRun`` row and spawns the Rust worker.

    Defaults come from ``research.md §7``: cosine 0.55, fp_distance 50,
    top_n 50.

    Attributes:
        department: Department alias; non-empty.
        mode: ``"full"`` or ``"incremental"``.
        since_ts: ISO-8601 cutoff. Required iff ``mode == "incremental"``.
        cosine_threshold: Tier 1 cosine cutoff in [0, 1]. Default 0.55.
        fp_distance_threshold: Tier 1 hamming cutoff ≥ 0. Default 50.
        top_n: Report row cap ≥ 0. Default 50.
        no_new_pair_nc2: If ``True`` in incremental mode, skip the
            new-vs-new nC2 sub-pass.
        force: Bypass the ``--resume`` prompt and start fresh.
        output_dir: Optional override for the report output directory;
            ``None`` means use the convention-based default.

    Raises:
        ValidationError: If ``mode == "incremental"`` and ``since_ts``
            is ``None``.
    """

    department: str = Field(..., min_length=1)
    mode: Literal["full", "incremental"]
    since_ts: str | None = None
    cosine_threshold: float = Field(default=0.55, ge=0.0, le=1.0)
    fp_distance_threshold: int = Field(default=50, ge=0)
    top_n: int = Field(default=50, ge=0)
    no_new_pair_nc2: bool = False
    force: bool = False
    output_dir: Path | None = None

    @model_validator(mode="after")
    def _check_incremental_requires_since(self) -> AnalysisInput:
        """Require ``since_ts`` whenever ``mode == "incremental"``.

        Returns:
            The validated instance unchanged.

        Raises:
            ValueError: If incremental mode is requested without a
                ``since_ts`` cutoff. Pydantic surfaces this as a
                ``ValidationError`` whose loc contains ``since_ts``.
        """
        if self.mode == "incremental" and self.since_ts is None:
            raise ValueError(
                "since_ts is required when mode='incremental' "
                "(supply an ISO-8601 cutoff such as '2026-05-01T00:00:00')"
            )
        return self
