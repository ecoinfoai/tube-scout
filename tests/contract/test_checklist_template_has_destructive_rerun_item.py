"""Contract test for .specify/templates/checklist-template.md inclusion.

`.specify/` is gitignored — these edits are LOCAL ONLY (operator-managed
templates supplied by spec-kit). The test is therefore tolerant: if the
file is absent we SKIP rather than FAIL. When the file is present we
assert that spec 024 FR-025 marker lines have been merged in.

Coverage:
    - test_checklist_template_includes_destructive_rerun_check: the
      operator destructive re-run reminder line is present.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECKLIST_PATH = REPO_ROOT / ".specify" / "templates" / "checklist-template.md"


def test_checklist_template_includes_destructive_rerun_check() -> None:
    """The destructive re-run reminder line must be present when file exists.

    `.specify/` is gitignored; skip when the file is absent (CI / fresh
    clone). On operator machines that have synced the spec-kit templates,
    the line is mandatory.
    """
    if not CHECKLIST_PATH.exists():
        pytest.skip(
            f".specify/templates/checklist-template.md absent — operator-managed "
            f"local-only file (gitignored). Path checked: {CHECKLIST_PATH}"
        )
    text = CHECKLIST_PATH.read_text(encoding="utf-8")
    assert "Operator destructive re-run scenario tested" in text, (
        "checklist-template.md missing destructive re-run reminder — "
        "spec 024 FR-025 violated. Add `- [ ] Operator destructive re-run "
        "scenario tested (`--force` 두 번 실행 + 정합 검증)` to the closure section."
    )
