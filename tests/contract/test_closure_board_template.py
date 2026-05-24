"""Contract tests for spec 024 closure-board-template Stream Z additions.

The closure-board-template.md is the operational closure protocol surface
inherited by every spec wave from spec 023 onwards. Spec 024 adds an
*Operator quickstart gate* row to the existing three NON-NEGOTIABLE gates
(Algorithm trust / Operator narrative-acceptance / Destructive re-run).

Coverage:
    - test_template_has_two_new_rows: both gate rows are present.
    - test_template_self_application_note: explanatory note for the
      spec 024 NON-NEGOTIABLE additions is rendered in the template
      header comment.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "reports" / "templates" / "closure-board-template.md"


@pytest.fixture(scope="module")
def template_text() -> str:
    """Read closure board template once for all cases in this module."""
    if not TEMPLATE_PATH.exists():
        pytest.fail(f"Template missing at {TEMPLATE_PATH}")
    return TEMPLATE_PATH.read_text(encoding="utf-8")


def test_template_has_two_new_rows(template_text: str) -> None:
    """Both Operator quickstart and Destructive re-run rows must exist.

    Destructive re-run was added by spec 023. Operator quickstart is the
    new spec 024 contribution. Both rows MUST remain in the template so
    that downstream waves inherit the 4 NON-NEGOTIABLE gates.
    """
    assert "Operator quickstart gate" in template_text, (
        "Operator quickstart gate row missing — spec 024 FR-022/FR-023 violated"
    )
    assert "Destructive re-run gate" in template_text, (
        "Destructive re-run gate row missing — spec 023 inherited row lost"
    )


def test_template_self_application_note(template_text: str) -> None:
    """Header comment must explain spec 024 NON-NEGOTIABLE additions.

    The note ensures future template editors understand why the Operator
    quickstart row is non-negotiable for schema-touching or review
    workflow waves.
    """
    assert "spec 024" in template_text, (
        "Template missing self-application note referencing spec 024"
    )
    assert "NON-NEGOTIABLE" in template_text, (
        "Template missing NON-NEGOTIABLE marker on the new gate row"
    )
    # Header comment must mention the four-gate count rather than three.
    assert "Four NON-NEGOTIABLE" in template_text or "4 NON-NEGOTIABLE" in template_text, (
        "Header comment must announce the new 4-gate baseline (was 3 in spec 023)"
    )
