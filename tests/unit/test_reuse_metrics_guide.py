"""Unit tests for spec 024 Stream V metrics guide service (T031 RED).

Exercises ``tube_scout.services.reuse_metrics_guide`` — the function
T034 will introduce that lazy-imports ``markdown`` and ``weasyprint``
to convert ``docs/reuse-metrics-guide.md`` into a PDF for the 교무과
operator-facing decision surface (User Story 2, FR-013).

The test file also asserts the *content shape* of the Markdown
source itself (T033 deliverable) — exactly 5 sections with the
8 spec 011 indicator names + at least one formula each — so that
operator-facing acceptance scenarios stay observable.

References:
    specs/024-reuse-enrichment-cleanup/spec.md User Story 2.
    specs/024-reuse-enrichment-cleanup/contracts/reuse_metrics_guide_cli.md.
    specs/024-reuse-enrichment-cleanup/contracts/enrichment_columns.md (i1-i8).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


_REPO_ROOT: Path = Path(__file__).resolve().parents[2]
_GUIDE_MD: Path = _REPO_ROOT / "docs" / "reuse-metrics-guide.md"


# ---------------------------------------------------------------------------
# Markdown source assertions (T033 deliverable)
# ---------------------------------------------------------------------------


def _read_guide_text() -> str:
    """Return the Korean metrics guide Markdown source as text.

    Raises:
        pytest.skip.Exception: When the file is missing on disk — the
            T033 deliverable has not landed yet and the per-section
            assertions are vacuous.
    """
    if not _GUIDE_MD.exists():
        pytest.skip(
            f"{_GUIDE_MD} missing; T033 has not landed yet."
        )
    return _GUIDE_MD.read_text(encoding="utf-8")


def test_render_markdown_has_5_sections() -> None:
    """Guide MUST have 5 top-level sections numbered 1-5 (FR-012)."""
    text = _read_guide_text()
    # spec.md User Story 2 requires exactly 5 numbered sections
    # (overview / metrics table / weight basis / threshold basis /
    # decision tree). The numbering convention is "# 1. ..." through
    # "# 5. ..." at the top level (h1).
    for n in range(1, 6):
        marker = f"# {n}."
        assert marker in text, (
            f"Section marker {marker!r} missing from "
            f"{_GUIDE_MD.relative_to(_REPO_ROOT)}"
        )
    # Reject a stray "# 6." which would indicate scope creep
    assert "# 6." not in text, (
        "Guide must have exactly 5 top-level sections; "
        "found a 6th — trim scope per FR-012."
    )


def test_section_2_lists_all_8_metrics_with_formulas() -> None:
    """Section 2 MUST mention all 8 indicators i1..i8 + at least one formula each.

    The 8 indicators come from spec 011 권위 + spec 024
    contracts/enrichment_columns.md table lines 84-115. Each indicator
    must appear by its short id (``i1`` .. ``i8``) so cross-references
    in operator-facing prose stay grep-able.
    """
    text = _read_guide_text()
    # Locate Section 2 (Metrics) — bounded by next "# 3." marker.
    section_2_start = text.find("# 2.")
    section_3_start = text.find("# 3.")
    assert section_2_start != -1, "Section 2 marker missing"
    assert section_3_start != -1, "Section 3 marker missing"
    assert section_3_start > section_2_start, (
        "Sections must appear in numeric order"
    )
    section_2 = text[section_2_start:section_3_start]

    # 8 indicator names — spec 011 권위 i1..i8.
    for idx in range(1, 9):
        marker = f"i{idx}"
        assert marker in section_2, (
            f"Indicator {marker!r} missing from Section 2"
        )

    # Each indicator should have at least one formula companion.
    # Conservative heuristic: Section 2 must mention enough formula
    # primitives (cosine / Jaccard / hamming / blend / clip / max) to
    # cover the 8-indicator surface. We look for a minimum of 4 of
    # these primitives — under-counting still surfaces a missing
    # formula table without false-positives on pure-prose guides.
    formula_primitives = (
        "cosine", "Jaccard", "hamming", "blend",
        "clip", "max", "min", "normalize",
    )
    hits = sum(1 for prim in formula_primitives if prim in section_2)
    assert hits >= 4, (
        "Section 2 must include at least 4 formula primitives "
        f"(cosine/Jaccard/hamming/blend/clip/max/min/normalize); found {hits}"
    )


# ---------------------------------------------------------------------------
# PDF rendering service (T034 deliverable)
# ---------------------------------------------------------------------------


def _import_render_pdf():
    """Import ``render_pdf`` lazily so collection-time RED is clear.

    Returns:
        The ``render_pdf`` callable from the service module.
    """
    # Importing the service module triggers a clean ImportError at
    # collection time until T034 lands — that is the desired RED
    # signal. Tests that need the function call this helper so the
    # module-level import does not poison the entire test file's
    # collection on a fresh checkout.
    from tube_scout.services.reuse_metrics_guide import render_pdf
    return render_pdf


def test_render_pdf_via_weasyprint(tmp_path: Path) -> None:
    """``render_pdf`` MUST emit a valid PDF when both libs are present."""
    render_pdf = _import_render_pdf()

    # Skip when the test host lacks either optional library — the
    # behaviour is exercised separately by
    # ``test_render_pdf_falls_back_to_markdown_on_weasyprint_missing``.
    pytest.importorskip("weasyprint")
    pytest.importorskip("markdown")

    src_md = tmp_path / "guide.md"
    src_md.write_text(
        "# 1. 개요\n\n간단한 한국어 문장입니다.\n",
        encoding="utf-8",
    )
    output_pdf = tmp_path / "guide.pdf"

    result = render_pdf(src_md, output_pdf)

    assert result is True, "render_pdf must return True on success"
    assert output_pdf.exists(), "PDF file was not written"
    header = output_pdf.read_bytes()[:5]
    assert header.startswith(b"%PDF-"), (
        f"Output file lacks a PDF header; got {header!r}"
    )


def test_render_pdf_falls_back_to_markdown_on_weasyprint_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``render_pdf`` MUST return False when weasyprint cannot be imported.

    The caller (CLI layer T035) decides what to do with the False —
    typically exit 13 + Korean hint. The service itself stays inert:
    it does NOT delete or move the source Markdown.
    """
    render_pdf = _import_render_pdf()

    src_md = tmp_path / "guide.md"
    src_md.write_text("# 1. 개요\n\n간단.\n", encoding="utf-8")
    output_pdf = tmp_path / "guide.pdf"

    # Simulate weasyprint ImportError by registering a stub module in
    # ``sys.modules`` whose attribute access raises ImportError. The
    # function-local ``import weasyprint`` inside ``render_pdf`` then
    # surfaces an ImportError that the implementation MUST translate
    # to a False return.
    monkeypatch.setitem(sys.modules, "weasyprint", None)

    result = render_pdf(src_md, output_pdf)

    assert result is False, (
        "render_pdf must return False when weasyprint is missing"
    )
    # Source file untouched.
    assert src_md.exists(), "Source markdown must not be deleted"
