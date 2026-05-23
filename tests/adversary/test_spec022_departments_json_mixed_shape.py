"""Adversary — DepartmentsJSONMixedShape + MalformedRow (spec 022 T024 F4).

Motivation
----------
``web/repo/departments_repo.py::_adapt_row`` heuristically detects spec
008 rows (``registered_at`` present) vs spec 020 rows (``created_at``
present). The implementation note says "spec 020 rows are mapped via
``created_at`` → ``registered_at``; legacy spec 008 rows are returned
unchanged". The heuristic boundary is a single key check —
``"registered_at" in entry`` — so the failure modes are:

  1. **Mixed shapes in one file**: one spec-008 row + one spec-020 row.
     ``list_all()`` should return BOTH as valid ``Department`` instances.
     A regression to "all-or-nothing detection" would silently drop one.
  2. **Malformed row** missing both keys: must surface a clear
     ``ValidationError`` (Pydantic), NOT silently default to ``None``
     for the required ``registered_at`` field (which the model
     rejects).
  3. **Spec-008 row with extra spec-020 keys**: detection still picks
     the spec-008 path (because ``registered_at`` is present); the
     extra keys must be silently ignored (Pydantic ``extra='ignore'``
     by default).
  4. **Spec-020 row with both ``created_at`` AND ``registered_at``**:
     the adapter takes the spec-008 branch (``registered_at in entry``);
     the ``created_at`` is dropped. Documents the current behaviour;
     if production data ever carries both, the spec-008 wins.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError


@pytest.fixture
def repo_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("TUBE_SCOUT_TOKENS_DIR", raising=False)
    return tmp_path / "departments.json"


def test_mixed_spec008_and_spec020_rows_in_one_file(repo_path: Path) -> None:
    """One legacy spec-008 row + one spec-020 row in the same file —
    both must hydrate to valid ``Department`` instances."""
    from tube_scout.web.repo import departments_repo

    now_iso = datetime.now(UTC).isoformat()
    spec008_row = {
        "alias": "nursing",
        "display_name": "간호학과",
        "channel_id_env": "TUBE_SCOUT_CHANNEL_ID_NURSING",
        "client_secret_env": "TUBE_SCOUT_CLIENT_SECRET_NURSING",
        "api_key_env": "TUBE_SCOUT_API_KEY_NURSING",
        "registered_at": now_iso,
        "last_used_at": None,
    }
    spec020_row = {
        "alias": "physiology",
        "display_name": "물리치료과",
        "channel_id": "UCabcdefghijklmnopqrstuv",
        "secret_env_var": "TUBE_SCOUT_PHYSIOLOGY_SECRET",
        "created_at": now_iso,
        "updated_at": now_iso,
        "legacy_channels_json_migrated_at": None,
    }
    payload = {"departments": [spec008_row, spec020_row]}
    repo_path.write_text(json.dumps(payload), encoding="utf-8")

    repo = departments_repo.DepartmentsRepo()
    rows = repo.list_all()

    assert len(rows) == 2, (
        f"both shape variants must hydrate; got {len(rows)} rows: {rows!r}"
    )
    aliases = {r.alias for r in rows}
    assert aliases == {"nursing", "physiology"}, aliases

    # spec-008 row should keep its env-var fields populated; spec-020
    # row should have them as None per the adapter contract.
    by_alias = {r.alias: r for r in rows}
    assert by_alias["nursing"].channel_id_env == "TUBE_SCOUT_CHANNEL_ID_NURSING"
    assert by_alias["physiology"].channel_id_env is None
    assert by_alias["physiology"].client_secret_env is None
    assert by_alias["physiology"].api_key_env is None


def test_row_with_neither_registered_at_nor_created_at_surfaces_validation_error(
    repo_path: Path,
) -> None:
    """A row missing both timestamp keys must NOT be silently dropped.

    ``_adapt_row`` falls into the spec-020 branch (no ``registered_at``)
    and maps ``entry.get("created_at")`` → ``registered_at``. With no
    ``created_at`` either, the result is ``None`` → Pydantic raises
    ``ValidationError(registered_at: Field required)``. The contract
    promise in ``_load_from_disk`` is to surface the error (Constitution
    II: do not silently drop invalid rows).
    """
    from tube_scout.web.repo import departments_repo

    now_iso = datetime.now(UTC).isoformat()
    valid_row = {
        "alias": "nursing",
        "display_name": "간호학과",
        "channel_id_env": "TUBE_SCOUT_CHANNEL_ID_NURSING",
        "client_secret_env": "TUBE_SCOUT_CLIENT_SECRET_NURSING",
        "api_key_env": "TUBE_SCOUT_API_KEY_NURSING",
        "registered_at": now_iso,
    }
    malformed_row = {
        "alias": "broken",
        "display_name": "Broken Department",
        # No registered_at, no created_at — adapter cannot fabricate one.
    }
    payload = {"departments": [valid_row, malformed_row]}
    repo_path.write_text(json.dumps(payload), encoding="utf-8")

    repo = departments_repo.DepartmentsRepo()
    with pytest.raises(ValidationError) as exc_info:
        repo.list_all()
    # The error must reference the missing field by name so the operator
    # can find the offending row.
    msg = str(exc_info.value).lower()
    assert "registered_at" in msg or "field required" in msg, (
        f"ValidationError should mention the missing field; got {msg!r}"
    )


def test_spec008_row_with_stray_spec020_keys_ignores_the_extras(repo_path: Path) -> None:
    """Heuristic boundary: ``registered_at in entry`` wins. The stray
    spec-020 keys must be silently ignored by Pydantic."""
    from tube_scout.web.repo import departments_repo

    now_iso = datetime.now(UTC).isoformat()
    weird_row = {
        "alias": "nursing",
        "display_name": "간호학과",
        "channel_id_env": "TUBE_SCOUT_CHANNEL_ID_NURSING",
        "client_secret_env": "TUBE_SCOUT_CLIENT_SECRET_NURSING",
        "api_key_env": "TUBE_SCOUT_API_KEY_NURSING",
        "registered_at": now_iso,
        # Stray spec-020-style keys that shouldn't influence detection.
        "channel_id": "UCxxxxxxxxxxxxxxxxxxxxxx",
        "secret_env_var": "TUBE_SCOUT_NURSING_SECRET",
        "created_at": now_iso,
    }
    payload = {"departments": [weird_row]}
    repo_path.write_text(json.dumps(payload), encoding="utf-8")

    repo = departments_repo.DepartmentsRepo()
    rows = repo.list_all()
    assert len(rows) == 1
    assert rows[0].channel_id_env == "TUBE_SCOUT_CHANNEL_ID_NURSING", (
        "spec-008 detection should win when registered_at is present; "
        "channel_id_env must come from the spec-008 keys"
    )


def test_row_that_is_not_a_dict_surfaces_validation_error(repo_path: Path) -> None:
    """A list-of-departments containing a string instead of an object
    must surface an error, not silently coerce."""
    from tube_scout.web.repo import departments_repo

    payload = {"departments": ["not a dict, just a string"]}
    repo_path.write_text(json.dumps(payload), encoding="utf-8")

    repo = departments_repo.DepartmentsRepo()
    # The adapter calls ``entry.get(...)`` on a string → AttributeError
    # or TypeError. Either is a hard fail; what matters is no silent
    # drop.
    with pytest.raises((AttributeError, TypeError, ValidationError, ValueError)):
        repo.list_all()


def test_malformed_top_level_json_surfaces_value_error(repo_path: Path) -> None:
    """A file with malformed JSON (truncated brace, garbage) must surface
    a ``ValueError`` from ``_load_from_disk``."""
    from tube_scout.web.repo import departments_repo

    repo_path.write_text('{"departments": [{"alias": "broken"', encoding="utf-8")

    repo = departments_repo.DepartmentsRepo()
    with pytest.raises(ValueError, match="malformed JSON"):
        repo.list_all()


def test_top_level_neither_list_nor_dict_surfaces_value_error(repo_path: Path) -> None:
    """A file whose top-level JSON is a bare scalar must surface a clear
    error (``departments.json must be a list or an object with a
    'departments' key``)."""
    from tube_scout.web.repo import departments_repo

    repo_path.write_text('"just a string"', encoding="utf-8")

    repo = departments_repo.DepartmentsRepo()
    with pytest.raises(ValueError, match="must be a list or an object"):
        repo.list_all()
