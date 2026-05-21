"""Unit tests for ``DepartmentEntry`` (spec 020 T005, data-model.md E-1).

RED tests authored *before* ``src/tube_scout/models/department.py`` exists.
Constitution Principle I (TDD NON-NEGOTIABLE): expected to fail with
``ImportError`` until the model lands.

Covers data-model.md E-1 validators:
- alias kebab-case regex
- channel_id ``UC...22`` regex
- secret_env_var uppercase-and-underscore regex + length <= 64 + reject ``=``
- legacy_channels_json_migrated_at defaults to None
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError


def _now() -> datetime:
    return datetime.now(UTC)


def _valid_payload(**overrides: object) -> dict:
    payload: dict = {
        "alias": "nursing",
        "display_name": "간호학과",
        "channel_id": "UCabcdefghijklmnopqrstuv",
        "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
        "created_at": _now(),
        "updated_at": _now(),
    }
    payload.update(overrides)
    return payload


class TestDepartmentEntryValid:
    def test_canonical_row_valid(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        entry = DepartmentEntry(**_valid_payload())
        assert entry.alias == "nursing"
        assert entry.display_name == "간호학과"
        assert entry.channel_id == "UCabcdefghijklmnopqrstuv"
        assert entry.secret_env_var == "TUBE_SCOUT_NURSING_CLIENT_SECRET"

    def test_legacy_migrated_at_defaults_to_none(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        entry = DepartmentEntry(**_valid_payload())
        assert entry.legacy_channels_json_migrated_at is None

    def test_legacy_migrated_at_accepts_datetime(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        ts = _now()
        entry = DepartmentEntry(
            **_valid_payload(legacy_channels_json_migrated_at=ts)
        )
        assert entry.legacy_channels_json_migrated_at == ts

    def test_alias_kebab_case_with_digits(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        entry = DepartmentEntry(**_valid_payload(alias="dept-2026"))
        assert entry.alias == "dept-2026"


class TestDepartmentEntryAliasInvalid:
    @pytest.mark.parametrize(
        "bad_alias",
        [
            "1nursing",  # starts with digit
            "Nursing",  # uppercase
            "n",  # single char (regex requires >= 2)
            "a" * 33,  # exceeds 32 chars
            "nursing_dept",  # underscore not allowed
            "nursing-",  # trailing hyphen
        ],
    )
    def test_invalid_alias_rejected(self, bad_alias: str) -> None:
        from tube_scout.models.department import DepartmentEntry

        with pytest.raises(ValidationError, match="alias"):
            DepartmentEntry(**_valid_payload(alias=bad_alias))


class TestDepartmentEntryChannelIdInvalid:
    @pytest.mark.parametrize(
        "bad_channel_id",
        [
            "ABCDEFGHIJKLMNOPQRSTUVWX",  # missing UC prefix
            "UCshort",  # too short (must be exactly UC + 22)
            "UCabcdefghijklmnopqrstuvw",  # 23 chars after UC
            "UCabcdefghijklmnopqrstu+",  # contains '+'
        ],
    )
    def test_invalid_channel_id_rejected(self, bad_channel_id: str) -> None:
        from tube_scout.models.department import DepartmentEntry

        with pytest.raises(ValidationError, match="channel_id"):
            DepartmentEntry(**_valid_payload(channel_id=bad_channel_id))


class TestDepartmentEntrySecretEnvVarInvalid:
    def test_lowercase_rejected(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        with pytest.raises(ValidationError, match="secret_env_var"):
            DepartmentEntry(**_valid_payload(secret_env_var="tube_scout_secret"))

    def test_contains_equals_rejected(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        # The regex already rejects '=' but the explicit validator gives a
        # clearer error message — assert the field is named in the error.
        with pytest.raises(ValidationError, match="secret_env_var"):
            DepartmentEntry(
                **_valid_payload(
                    secret_env_var="TUBE_SCOUT_SECRET=actual_value"
                )
            )

    def test_starts_with_digit_rejected(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        with pytest.raises(ValidationError, match="secret_env_var"):
            DepartmentEntry(**_valid_payload(secret_env_var="1SECRET"))

    def test_length_65_rejected(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        long_value = "A" + "B" * 64  # 65 chars total, all valid regex chars
        with pytest.raises(ValidationError, match="secret_env_var"):
            DepartmentEntry(**_valid_payload(secret_env_var=long_value))

    def test_length_64_accepted(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        boundary_value = "A" + "B" * 63  # exactly 64 chars
        entry = DepartmentEntry(
            **_valid_payload(secret_env_var=boundary_value)
        )
        assert entry.secret_env_var == boundary_value


class TestDepartmentEntryDisplayNameInvalid:
    def test_empty_display_name_rejected(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        with pytest.raises(ValidationError, match="display_name"):
            DepartmentEntry(**_valid_payload(display_name=""))
