"""Deterministic Korean narrative builder for the reuse pair detail page.

Implements spec 023 FR-C-6 / research.md §R-9: an operator-facing 2-4
sentence Korean narrative that explains the confidence decision for a
single comparison pair *in terms of the raw inputs the operator can
verify on the same page*.

Design notes:

* Deterministic — same input ``PairDetail`` produces the same output
  string across calls and across processes. No LLM, no randomness, no
  wall-clock reads. Constitution II Anti-Hallucination + research.md
  §R-9 alternative-considered "Anthropic API call" rejection.
* Korean prose; English identifiers preserved (e.g. ``evidence``,
  ``HIGH_CUTOFF``) so the operator can cross-reference the FR-C-1 +
  FR-C-2 tables on the same page.
* Always includes the Layer A/B/C/D *placeholder* sentence (FR-C-5)
  so the operator is never misled into thinking layer attribution
  has been computed.

Boundary contract:
    Input  : a fully-populated :class:`PairDetail` instance.
    Output : a Korean string of 2-5 sentences joined by ". " and
             terminated with a single period.
    Raises : nothing. The function is total over the model's domain.
"""

from __future__ import annotations

from tube_scout.models.reuse_v2 import PairDetail

__all__ = ["build_pair_narrative"]


_LAYER_PLACEHOLDER: str = "Layer A/B/C/D 분석: 미산출 (spec 024 wave 대기)"


def _format_evidence_clause(pair: PairDetail) -> str:
    """Format the evidence + threshold clause.

    Includes raw ``evidence_score`` (3 d.p.), the *hard* ``HIGH_CUTOFF``
    floor, and the dynamic percentile band if available. Operator can
    cross-check both numbers against the FR-C-2 blend-decision table.
    """
    percentile_label: str
    if pair.high_percentile_dynamic is not None:
        percentile_label = f"상위 {100.0 - pair.high_percentile_dynamic:.0f}%"
    else:
        percentile_label = "분포 미산출"
    return (
        f"evidence={pair.evidence_score:.3f}, "
        f"HIGH_CUTOFF={pair.high_cutoff_hard:.2f}, "
        f"run percentile={percentile_label}"
    )


def _format_spans_clause(pair: PairDetail) -> str:
    """Format the subtitle-spans clause.

    If spans is empty, surfaces ``spans_diagnostic`` (or a default
    "Jaccard 0.6 미달" fallback) so the operator knows *why* no spans
    were extracted. Otherwise reports count + average length, both
    derivable directly from the same-page FR-C-3 span table.
    """
    if not pair.spans:
        diagnostic = pair.spans_diagnostic or "Jaccard 0.6 미달"
        return f"자막 일치 구간 0건 ({diagnostic})"
    span_count = len(pair.spans)
    avg_length = sum(s.length_seconds for s in pair.spans) / span_count
    return f"자막 일치 구간 {span_count}건 / 평균 {avg_length:.0f}초 일치"


def _format_fingerprint_clause(pair: PairDetail) -> str:
    """Format the fingerprint-alignment clause.

    Combines ``tier1_fp_best_offset_mmss`` + ``tier1_fp_hamming`` so
    the operator can cross-check the FR-C-4 fingerprint-align section.
    Falls back to "음향 지문 부재" when both signals are NULL (e.g. a
    pair where ASR-only ingestion left no chromaprint blob).
    """
    offset = pair.tier1_fp_best_offset_mmss
    hamming = pair.tier1_fp_hamming
    if offset is None and hamming is None:
        return "음향 지문 alignment 부재"
    offset_str = offset if offset is not None else "—"
    hamming_str = str(hamming) if hamming is not None else "—"
    return f"음향 지문 alignment best_offset={offset_str}, hamming={hamming_str}"


def _format_classification_clause(pair: PairDetail) -> str:
    """Format the final classification clause."""
    return f"분류: {pair.confidence}"


def build_pair_narrative(pair: PairDetail) -> str:
    """Build a deterministic 2-5 sentence Korean narrative for ``pair``.

    The output stitches together five clauses in fixed order so callers
    can ``assert narrative_a == narrative_b`` for identical inputs:

    1. Subtitle-spans clause (count + avg length, or 0건 + diagnostic).
    2. Fingerprint-alignment clause (best_offset + hamming).
    3. Evidence + threshold + run-percentile clause.
    4. Final classification clause.
    5. Layer A/B/C/D placeholder (always present per FR-C-5).

    Args:
        pair: The fully-populated :class:`PairDetail` for the comparison.

    Returns:
        A Korean string of the form ``"clause1. clause2. clause3. clause4. clause5."``.
    """
    clauses = [
        _format_spans_clause(pair),
        _format_fingerprint_clause(pair),
        _format_evidence_clause(pair),
        _format_classification_clause(pair),
        _LAYER_PLACEHOLDER,
    ]
    return ". ".join(clauses) + "."
