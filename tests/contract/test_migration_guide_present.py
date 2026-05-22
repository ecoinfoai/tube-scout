"""FR-010 + SC-007 — migration guide산출물 존재 + 필수 항목 검증.

Spec 021 User Story 3 (P3) contract test. Verifies that
``docs/migration-channel-to-department.md`` exists and carries the six
structural elements required by
``contracts/migration-guide.md`` §3:

1. File exists.
2. ≥ 5 old→new command-mapping rows in a markdown table.
3. Warning-suppress section anchors (``TUBE_SCOUT_NO_DEPRECATION_WARN``
   + ``--quiet``).
4. 0.7.0 removal-schedule keyword.
5. ``--channel-id`` disambiguation paragraph carrying the exact phrase
   ``"YouTube channel ID (not a department alias)"``.
6. External-automation checklist with ≥ 3 ``- [ ]`` markdown items.
"""

from __future__ import annotations

from pathlib import Path

GUIDE_PATH = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "migration-channel-to-department.md"
)


def test_migration_guide_exists() -> None:
    """FR-010 — guide file must exist."""
    assert GUIDE_PATH.is_file(), f"Migration guide missing: {GUIDE_PATH}"


def test_migration_guide_has_command_mapping_table() -> None:
    """FR-010 (a) — at least 5 old→new command mappings."""
    content = GUIDE_PATH.read_text(encoding="utf-8")
    mapping_rows = [
        line
        for line in content.splitlines()
        if line.startswith("|")
        and "--channel " in line
        and "--department " in line
    ]
    assert len(mapping_rows) >= 5, (
        f"Migration guide must contain ≥5 command mapping rows "
        f"(found {len(mapping_rows)})."
    )


def test_migration_guide_has_suppress_section() -> None:
    """FR-010 (b) — env var + --quiet documented."""
    content = GUIDE_PATH.read_text(encoding="utf-8")
    assert "TUBE_SCOUT_NO_DEPRECATION_WARN" in content, "missing env var anchor"
    assert "--quiet" in content, "missing --quiet anchor"


def test_migration_guide_has_removal_schedule() -> None:
    """FR-010 (c) — 0.7.0 removal schedule explicit."""
    content = GUIDE_PATH.read_text(encoding="utf-8")
    assert "0.7.0" in content, "missing 0.7.0 removal anchor"


def test_migration_guide_has_channel_id_disambiguation() -> None:
    """FR-010 (d) — --channel-id disambiguation."""
    content = GUIDE_PATH.read_text(encoding="utf-8")
    assert "--channel-id" in content, "missing --channel-id reference"
    assert "YouTube channel ID (not a department alias)" in content, (
        "missing standard disambiguation phrase"
    )


def test_migration_guide_has_external_checklist() -> None:
    """FR-010 (e) — external automation checklist."""
    content = GUIDE_PATH.read_text(encoding="utf-8")
    checklist_items = [
        line for line in content.splitlines() if line.lstrip().startswith("- [ ]")
    ]
    assert len(checklist_items) >= 3, (
        f"External automation checklist must have ≥3 items "
        f"(found {len(checklist_items)})."
    )
