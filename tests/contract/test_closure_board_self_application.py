"""Contract test for spec 024 closure-board self-application (FR-027).

The spec 024 closure board (`reports/spec024-closure-board.md`) must
itself pass the two new NON-NEGOTIABLE gates it introduces:

  - Operator quickstart gate (★ new in spec 024)
  - Destructive re-run gate (★ inherited from spec 023)

Both rows MUST appear in the Final 판정 table. Sign-off marks (✅ / ⬜)
are operator-controlled; the contract only requires that the rows be
present so an operator can review and sign off.

Coverage:
    - test_spec024_closure_board_passes_both_gates: closure board file
      exists AND contains both gate rows.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CLOSURE_BOARD_PATH = REPO_ROOT / "reports" / "spec024-closure-board.md"


@pytest.fixture(scope="module")
def closure_board_text() -> str:
    """Load spec 024 closure board content once per module."""
    if not CLOSURE_BOARD_PATH.exists():
        pytest.fail(
            f"reports/spec024-closure-board.md missing — spec 024 Stream Z "
            f"self-application (FR-027) not yet executed. Path: {CLOSURE_BOARD_PATH}"
        )
    return CLOSURE_BOARD_PATH.read_text(encoding="utf-8")


def test_spec024_closure_board_passes_both_gates(closure_board_text: str) -> None:
    """Both Operator quickstart and Destructive re-run rows must appear.

    The closure board is the canonical evidence surface for spec 024.
    Sign-off status (✅ or ⬜) is operator-driven; this test only enforces
    that the rows exist so the operator has something to sign off on.
    """
    assert "Operator quickstart gate" in closure_board_text, (
        "Spec 024 closure board missing Operator quickstart gate row — "
        "FR-022/FR-027 violated"
    )
    assert "Destructive re-run gate" in closure_board_text, (
        "Spec 024 closure board missing Destructive re-run gate row — "
        "spec 023 inherited NON-NEGOTIABLE gate must be transcribed"
    )
