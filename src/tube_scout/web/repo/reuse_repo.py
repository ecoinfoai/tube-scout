"""Read-only repository for spec 023 admin reuse pair-detail surface (T038/T039).

Joins ``comparison_results`` + ``match_spans`` + ``reuse_runs`` + the
``video_metadata`` + ``audio_fingerprint`` ingestion tables into a
fully-populated :class:`PairDetail` (Pydantic v2). The repo is *read-
only*: writes go through the Rust worker and the Python orchestrator.

The repo computes the derived UI fields required by the FR-C-1..FR-C-7
template surfaces:

* ``tier1_fp_best_offset_mmss`` — formatted from ``audio_fp_best_offset``.
* ``cutoff_distance``           — ``evidence_score - high_cutoff_hard``.
* ``blend_input_enum``          — derived from tier2 subtitle / fingerprint
                                  presence (BOTH / SUBTITLE_ONLY / …).
* ``visually_demoted``          — review_status ∈ {CONFIRMED_DUPLICATE,
                                  FALSE_POSITIVE} per FR-C-9.
* ``narrative``                 — :func:`build_pair_narrative` injection.

Boundary: spec 008 admin web UI → spec 023 reuse routes. SQLite handle
is opened read-only (URI ``mode=ro``) so accidental writes raise
``OperationalError`` (mirrors spec 019 ``open_readonly``).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from tube_scout.models.reuse_v2 import (
    PairDetail,
    SpanInfoView,
    ThresholdDistribution,
)
from tube_scout.services.reuse_narrative import build_pair_narrative

__all__ = [
    "department_db_path",
    "load_pair_detail",
    "load_pairs_for_department",
]

# Default hard floors per spec 023 R-4. The runtime values can also be
# read from ``reuse_runs.threshold_distribution_json`` when populated.
_DEFAULT_HIGH_CUTOFF_HARD: float = 0.75
_DEFAULT_MEDIUM_CUTOFF_HARD: float = 0.60
_DEFAULT_SUBTITLE_WEIGHT: float = 0.5
_DEFAULT_FINGERPRINT_WEIGHT: float = 0.5

_DEMOTED_REVIEW_STATUSES: frozenset[str] = frozenset(
    {"CONFIRMED_DUPLICATE", "FALSE_POSITIVE"}
)

_REVIEW_STATUS_FALLBACK: str = "UNREVIEWED"
_VALID_REVIEW_STATUSES: frozenset[str] = frozenset(
    {"UNREVIEWED", "PENDING", "CONFIRMED_DUPLICATE", "FALSE_POSITIVE"}
)


def department_db_path(state_dir: Path, department_alias: str) -> Path:
    """Return the conventional ``content_reuse.db`` path for a department.

    Args:
        state_dir: Application state directory (env ``TUBE_SCOUT_STATE_DIR``).
        department_alias: spec 020 권위 department alias.

    Returns:
        Path to ``{state_dir}/departments/{alias}/02_analyze/content/content_reuse.db``.
    """
    return (
        state_dir
        / "departments"
        / department_alias
        / "02_analyze"
        / "content"
        / "content_reuse.db"
    )


def _seconds_to_mmss(seconds: float | int | None) -> str | None:
    """Format seconds as ``M:SS`` (or ``MM:SS`` for ≥10 min). Returns None for None."""
    if seconds is None:
        return None
    total = int(round(float(seconds)))
    minutes, secs = divmod(total, 60)
    return f"{minutes}:{secs:02d}"


def _coerce_review_status(raw: str | None) -> str:
    """Map raw DB review_status to the four spec 023 enum values."""
    if raw is None:
        return _REVIEW_STATUS_FALLBACK
    if raw in _VALID_REVIEW_STATUSES:
        return raw
    return _REVIEW_STATUS_FALLBACK


def _coerce_confidence(raw: str | None) -> str:
    """Map raw DB confidence to lowercase {high, medium, low}.

    NULL or unknown values fall back to ``low`` so the PairDetail Pydantic
    Literal constraint stays satisfied — the operator still sees the raw
    NULL signal in the FR-C-2 evidence table separately.
    """
    if raw is None:
        return "low"
    lower = raw.lower()
    if lower in {"high", "medium", "low"}:
        return lower
    return "low"


def _derive_blend_input_enum(
    subtitle_score: float | None, fingerprint_score: float | None
) -> str:
    """Map (subtitle, fingerprint) presence to FR-C-2 blend_input_enum."""
    has_sub = subtitle_score is not None
    has_fp = fingerprint_score is not None
    if has_sub and has_fp:
        return "BOTH"
    if has_sub:
        return "SUBTITLE_ONLY"
    if has_fp:
        return "FINGERPRINT_ONLY"
    return "NEITHER"


def _load_threshold_distribution(
    threshold_json: str | None,
) -> ThresholdDistribution | None:
    """Parse the ``reuse_runs.threshold_distribution_json`` blob (spec 023 R-4)."""
    if not threshold_json:
        return None
    try:
        payload = json.loads(threshold_json)
        return ThresholdDistribution.model_validate(payload)
    except (json.JSONDecodeError, ValueError):
        return None


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    """Open ``db_path`` with ``mode=ro`` URI semantics (parity with spec 019)."""
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _fetch_match_spans(
    conn: sqlite3.Connection, comparison_id: int
) -> list[SpanInfoView]:
    """Return all ``match_spans`` rows for ``comparison_id`` as SpanInfoView."""
    rows = conn.execute(
        "SELECT span_index, start_a_seconds, end_a_seconds, "
        "start_b_seconds, end_b_seconds, length_seconds, "
        "matched_text_sample, baseline_subtracted, whitelisted "
        "FROM match_spans WHERE comparison_id = ? ORDER BY span_index",
        (comparison_id,),
    ).fetchall()
    spans: list[SpanInfoView] = []
    for row in rows:
        spans.append(
            SpanInfoView(
                span_index=int(row["span_index"]),
                start_a_seconds=float(row["start_a_seconds"]),
                end_a_seconds=float(row["end_a_seconds"]),
                start_a_mmss=_seconds_to_mmss(row["start_a_seconds"]) or "0:00",
                start_b_seconds=float(row["start_b_seconds"]),
                end_b_seconds=float(row["end_b_seconds"]),
                start_b_mmss=_seconds_to_mmss(row["start_b_seconds"]) or "0:00",
                length_seconds=float(row["length_seconds"]),
                matched_text_sample=row["matched_text_sample"],
                baseline_subtracted=bool(row["baseline_subtracted"]),
                whitelisted=bool(row["whitelisted"]),
            )
        )
    return spans


def _fetch_fp_bytes(conn: sqlite3.Connection, video_id: str) -> int:
    """Return ``length(fingerprint)`` for ``video_id`` (0 if missing)."""
    row = conn.execute(
        "SELECT length(fingerprint) AS n FROM audio_fingerprint WHERE video_id = ?",
        (video_id,),
    ).fetchone()
    return int(row["n"]) if row and row["n"] is not None else 0


def _fetch_caption_chars(conn: sqlite3.Connection, video_id: str) -> int:
    """Return ``full_text_length`` from ``fingerprint_hashes`` (0 if missing)."""
    row = conn.execute(
        "SELECT full_text_length FROM fingerprint_hashes WHERE video_id = ?",
        (video_id,),
    ).fetchone()
    if row is None or row["full_text_length"] is None:
        return 0
    return int(row["full_text_length"])


def _fetch_duration(conn: sqlite3.Connection, video_id: str) -> float:
    """Return ``duration_seconds`` from ``video_metadata`` (0.0 if missing)."""
    row = conn.execute(
        "SELECT duration_seconds FROM video_metadata WHERE video_id = ?",
        (video_id,),
    ).fetchone()
    if row is None or row["duration_seconds"] is None:
        return 0.0
    return float(row["duration_seconds"])


def _parse_iso_datetime(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp; return None on failure or None input."""
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _build_pair_detail_from_row(
    conn: sqlite3.Connection, row: sqlite3.Row, department_alias: str
) -> PairDetail:
    """Compose a :class:`PairDetail` from a comparison_results row + side reads."""
    comparison_id = int(row["id"])
    video_a_id = row["video_a_id"] or row["source_video_id"]
    video_b_id = row["video_b_id"] or row["target_video_id"]

    tier1_cosine = row["tier1_cosine_score"]
    tier1_fp_hamming = row["tier1_fp_hamming"]
    tier2_evidence = row["tier2_evidence_score"]

    # Spec 011 had no explicit tier2_subtitle_score column; we synthesize a
    # subtitle-presence signal from i2_cosine_similarity for FR-C-1
    # backwards compatibility. tier2_fingerprint_score is derived from
    # audio_fp_hamming when present.
    tier2_subtitle_score = row["i2_cosine_similarity"]
    audio_fp_hamming = row["audio_fp_hamming"]
    audio_fp_best_offset = row["audio_fp_best_offset"]

    fp_a_bytes = _fetch_fp_bytes(conn, video_a_id)
    fp_b_bytes = _fetch_fp_bytes(conn, video_b_id)

    # Fingerprint coverage ratio = min/max (FR-C-4).
    if fp_a_bytes > 0 and fp_b_bytes > 0:
        fp_coverage_ratio = min(fp_a_bytes, fp_b_bytes) / max(fp_a_bytes, fp_b_bytes)
        # MIN_FP_BYTES heuristic: spec 023 doesn't fix the threshold yet;
        # use 2000 bytes (~ 60 sec of chromaprint) as a conservative
        # operator-facing warning surface.
        fp_warning_short = min(fp_a_bytes, fp_b_bytes) < 2000
    else:
        fp_coverage_ratio = 0.0
        fp_warning_short = True

    # tier2_fingerprint_score: a rough operator-facing reconstruction
    # from sliding hamming over min_len, kept None when no fp signal.
    if audio_fp_hamming is not None and min(fp_a_bytes, fp_b_bytes) > 0:
        min_len = min(fp_a_bytes, fp_b_bytes)
        tier2_fingerprint_score: float | None = max(
            0.0, 1.0 - float(audio_fp_hamming) / (8.0 * min_len)
        )
    else:
        tier2_fingerprint_score = None

    blend_input_enum = _derive_blend_input_enum(
        tier2_subtitle_score, tier2_fingerprint_score
    )

    # Threshold metadata — pull dynamic percentiles from reuse_runs.
    threshold_row = conn.execute(
        "SELECT threshold_distribution_json FROM reuse_runs WHERE run_id = ?",
        (row["run_id"],),
    ).fetchone() if row["run_id"] is not None else None
    threshold_dist = (
        _load_threshold_distribution(threshold_row["threshold_distribution_json"])
        if threshold_row is not None
        else None
    )

    high_cutoff_hard = (
        threshold_dist.high_cutoff_hard
        if threshold_dist is not None
        else _DEFAULT_HIGH_CUTOFF_HARD
    )
    medium_cutoff_hard = (
        threshold_dist.medium_cutoff_hard
        if threshold_dist is not None
        else _DEFAULT_MEDIUM_CUTOFF_HARD
    )
    high_percentile_dynamic = (
        threshold_dist.high_percentile_dynamic
        if threshold_dist is not None
        else None
    )
    medium_percentile_dynamic = (
        threshold_dist.medium_percentile_dynamic
        if threshold_dist is not None
        else None
    )

    evidence_score = float(tier2_evidence) if tier2_evidence is not None else 0.0
    cutoff_distance = evidence_score - high_cutoff_hard
    confidence = _coerce_confidence(row["confidence"])
    spans = _fetch_match_spans(conn, comparison_id)

    review_status = _coerce_review_status(row["review_status"])
    visually_demoted = review_status in _DEMOTED_REVIEW_STATUSES
    reviewed_at = _parse_iso_datetime(row["reviewed_at"])

    spans_diagnostic: str | None = None
    if not spans:
        spans_diagnostic = "자막 일치 구간 추출 실패 또는 Jaccard 임계값 미달"

    pair = PairDetail(
        pair_id=comparison_id,
        video_a_id=video_a_id,
        video_b_id=video_b_id,
        department=department_alias,
        run_id=row["run_id"] if row["run_id"] is not None else "",
        tier1_cosine_score=float(tier1_cosine) if tier1_cosine is not None else None,
        tier1_fp_hamming=(
            int(tier1_fp_hamming) if tier1_fp_hamming is not None else None
        ),
        tier1_fp_best_offset_seconds=(
            float(audio_fp_best_offset) if audio_fp_best_offset is not None else None
        ),
        tier1_fp_best_offset_mmss=_seconds_to_mmss(audio_fp_best_offset),
        tier2_subtitle_score=(
            float(tier2_subtitle_score) if tier2_subtitle_score is not None else None
        ),
        tier2_fingerprint_score=tier2_fingerprint_score,
        fp_bytes_a=fp_a_bytes,
        fp_bytes_b=fp_b_bytes,
        caption_chars_a=_fetch_caption_chars(conn, video_a_id),
        caption_chars_b=_fetch_caption_chars(conn, video_b_id),
        duration_a_sec=_fetch_duration(conn, video_a_id),
        duration_b_sec=_fetch_duration(conn, video_b_id),
        subtitle_weight=_DEFAULT_SUBTITLE_WEIGHT,
        fingerprint_weight=_DEFAULT_FINGERPRINT_WEIGHT,
        blend_input_enum=blend_input_enum,  # type: ignore[arg-type]
        high_cutoff_hard=high_cutoff_hard,
        medium_cutoff_hard=medium_cutoff_hard,
        high_percentile_dynamic=high_percentile_dynamic,
        medium_percentile_dynamic=medium_percentile_dynamic,
        evidence_score=evidence_score,
        cutoff_distance=cutoff_distance,
        confidence=confidence,  # type: ignore[arg-type]
        spans=spans,
        spans_diagnostic=spans_diagnostic,
        fingerprint_coverage_ratio=fp_coverage_ratio,
        fingerprint_warning_short=fp_warning_short,
        layer_attribution=None,
        narrative="",  # filled in below
        review_status=review_status,  # type: ignore[arg-type]
        reviewed_at=reviewed_at,
        reviewed_by=row["reviewed_by"],
        visually_demoted=visually_demoted,
    )
    # Pydantic models are frozen — re-instantiate with the narrative now
    # that the rest of the fields are validated.
    return pair.model_copy(update={"narrative": build_pair_narrative(pair)})


def load_pair_detail(
    db_path: Path, department_alias: str, pair_id: int
) -> PairDetail | None:
    """Load a single pair's :class:`PairDetail` view, or ``None`` if missing.

    Args:
        db_path: Path to the department's ``content_reuse.db``.
        department_alias: spec 020 권위 alias (carried through to PairDetail).
        pair_id: ``comparison_results.id`` value.

    Returns:
        A fully-populated :class:`PairDetail` or ``None`` when the pair
        does not exist in this department's DB.
    """
    if not db_path.exists():
        return None
    conn = _open_readonly(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM comparison_results WHERE id = ?", (pair_id,)
        ).fetchone()
        if row is None:
            return None
        return _build_pair_detail_from_row(conn, row, department_alias)
    finally:
        conn.close()


def load_pairs_for_department(
    db_path: Path,
    department_alias: str,
    run_id: str | None = None,
    *,
    limit: int = 200,
) -> list[PairDetail]:
    """List recent pairs for a department (dashboard listing, T039).

    Args:
        db_path: Path to the department's ``content_reuse.db``.
        department_alias: spec 020 권위 alias.
        run_id: Optional ``reuse_runs.run_id`` filter; ``None`` returns
            the most recent rows across all runs.
        limit: Cap on rows returned (defaults to 200 — small enough for
            the dashboard table without offering full pagination).

    Returns:
        A list of :class:`PairDetail` ordered by descending evidence_score.
    """
    if not db_path.exists():
        return []
    conn = _open_readonly(db_path)
    try:
        if run_id is None:
            rows = conn.execute(
                "SELECT * FROM comparison_results "
                "WHERE confidence IS NOT NULL "
                "ORDER BY tier2_evidence_score DESC NULLS LAST, id DESC "
                "LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM comparison_results "
                "WHERE run_id = ? AND confidence IS NOT NULL "
                "ORDER BY tier2_evidence_score DESC NULLS LAST, id DESC "
                "LIMIT ?",
                (run_id, limit),
            ).fetchall()
        return [
            _build_pair_detail_from_row(conn, row, department_alias) for row in rows
        ]
    finally:
        conn.close()
