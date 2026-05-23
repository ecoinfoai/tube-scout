"""Adversary — Phase5StubCliff (spec 022 Phase 5 test-side updates).

Motivation
----------
The Phase 5 commits (cf985b9, f839b51, 26b3a2f, 02e38ac, 306c64d,
103348f) updated adversary/integration tests to comply with the
spec 020 ``channel_id`` shape — specifically the ``UC...22-char``
pattern required by spec 020's ``DepartmentEntry.channel_id`` regex
``^UC[a-zA-Z0-9_-]{22}$``. A 24-char total (``UC`` + 22).

Off-by-one cliff risk: a stub that uses ``"UC" + "x" * 21`` (23 total)
or ``"UC" + "x" * 23`` (25 total) would silently fail registration in
prod. This adversary asserts the regex boundary explicitly:

  - 24 chars (UC + 22) → accepted.
  - 23 chars (UC + 21) → rejected.
  - 25 chars (UC + 23) → rejected.
  - Invalid characters at end → rejected.
  - Empty alias → rejected.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest


def test_channel_id_exactly_22_chars_after_uc_is_accepted() -> None:
    """The spec 020 regex requires EXACTLY 22 chars after ``UC``."""
    from tube_scout.models.department import DepartmentEntry

    now = datetime.now(UTC).isoformat()
    entry = DepartmentEntry.model_validate(
        {
            "alias": "nursing",
            "display_name": "Test",
            "channel_id": "UC" + "x" * 22,
            "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            "created_at": now,
            "updated_at": now,
        }
    )
    assert entry.channel_id == "UC" + "x" * 22


def test_channel_id_21_chars_after_uc_is_rejected() -> None:
    """A 23-char channel_id (UC + 21 chars) must be rejected — common
    typo cliff that adversary stub generators hit when they manually
    pad."""
    from tube_scout.models.department import DepartmentEntry

    now = datetime.now(UTC).isoformat()
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        DepartmentEntry.model_validate(
            {
                "alias": "nursing",
                "display_name": "Test",
                "channel_id": "UC" + "x" * 21,
                "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
                "created_at": now,
                "updated_at": now,
            }
        )


def test_channel_id_23_chars_after_uc_is_rejected() -> None:
    """A 25-char channel_id (UC + 23 chars) must also be rejected."""
    from pydantic import ValidationError

    from tube_scout.models.department import DepartmentEntry

    now = datetime.now(UTC).isoformat()
    with pytest.raises(ValidationError):
        DepartmentEntry.model_validate(
            {
                "alias": "nursing",
                "display_name": "Test",
                "channel_id": "UC" + "x" * 23,
                "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
                "created_at": now,
                "updated_at": now,
            }
        )


def test_channel_id_with_non_alphanumeric_char_at_position_24_is_rejected() -> None:
    """An invalid trailing char (e.g. ``!``) must trip the regex."""
    from pydantic import ValidationError

    from tube_scout.models.department import DepartmentEntry

    now = datetime.now(UTC).isoformat()
    with pytest.raises(ValidationError):
        DepartmentEntry.model_validate(
            {
                "alias": "nursing",
                "display_name": "Test",
                "channel_id": "UC" + "x" * 21 + "!",
                "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
                "created_at": now,
                "updated_at": now,
            }
        )


def test_alias_with_uppercase_is_rejected() -> None:
    """Spec 020 alias regex is lowercase-only ``^[a-z][a-z0-9-]{0,31}$``."""
    from pydantic import ValidationError

    from tube_scout.models.department import DepartmentEntry

    now = datetime.now(UTC).isoformat()
    with pytest.raises(ValidationError):
        DepartmentEntry.model_validate(
            {
                "alias": "Nursing",  # uppercase — illegal
                "display_name": "Test",
                "channel_id": "UC" + "x" * 22,
                "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
                "created_at": now,
                "updated_at": now,
            }
        )


def test_alias_starting_with_digit_is_rejected() -> None:
    """First char must be a letter per the regex."""
    from pydantic import ValidationError

    from tube_scout.models.department import DepartmentEntry

    now = datetime.now(UTC).isoformat()
    with pytest.raises(ValidationError):
        DepartmentEntry.model_validate(
            {
                "alias": "2nursing",
                "display_name": "Test",
                "channel_id": "UC" + "x" * 22,
                "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
                "created_at": now,
                "updated_at": now,
            }
        )


def test_empty_alias_is_rejected() -> None:
    """A zero-length alias must be rejected (the regex requires ≥1 char)."""
    from pydantic import ValidationError

    from tube_scout.models.department import DepartmentEntry

    now = datetime.now(UTC).isoformat()
    with pytest.raises(ValidationError):
        DepartmentEntry.model_validate(
            {
                "alias": "",
                "display_name": "Test",
                "channel_id": "UC" + "x" * 22,
                "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
                "created_at": now,
                "updated_at": now,
            }
        )
