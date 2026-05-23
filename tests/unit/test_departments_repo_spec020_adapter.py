"""Regression tests for the spec 020 ↔ spec 008 shape adapter in
``DepartmentsRepo._load_from_disk`` (spec 022 T024 F4).

Spec 020 made ``tube_scout.models.department.DepartmentEntry``
(alias / display_name / channel_id / secret_env_var / created_at /
updated_at / legacy_channels_json_migrated_at) the authoritative shape
of ``departments.json``. The web admin's
``tube_scout.web.repo.departments_repo.DepartmentsRepo`` still hydrates
rows into the legacy spec 008 ``Department`` model
(alias / display_name / channel_id_env / client_secret_env / api_key_env
/ registered_at / last_used_at).

Before the F4 fix, every CLI-written row raised
``ValidationError('registered_at: Field required')`` on web load,
breaking the ``/jobs/new`` dropdown right after
``admin add-department``. The adapter inside ``_load_from_disk`` maps
spec 020 rows to ``Department`` kwargs while leaving rows already in
spec 008 shape untouched.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest


@pytest.fixture
def repo_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Redirect CONFIG_DIR to ``tmp_path`` and return the JSON file path."""
    monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("TUBE_SCOUT_TOKENS_DIR", raising=False)
    return tmp_path / "departments.json"


def test_load_from_disk_accepts_spec020_shape_row(repo_path: Path) -> None:
    """Spec 020 ``DepartmentEntry``-shape rows hydrate without error.

    ``created_at`` maps to ``registered_at``; the spec-008-only fields
    (``channel_id_env`` / ``client_secret_env`` / ``api_key_env`` /
    ``last_used_at``) default to ``None`` because no web route or
    template reads them.
    """
    from tube_scout.web.repo import departments_repo

    now_iso = datetime.now(UTC).isoformat()
    spec020_row = {
        "alias": "physiology",
        "display_name": "물리치료과",
        "channel_id": "UCabcdefghijklmnopqrstuv",
        "secret_env_var": "TUBE_SCOUT_PHYSIOLOGY_SECRET",
        "created_at": now_iso,
        "updated_at": now_iso,
        "legacy_channels_json_migrated_at": None,
    }
    payload = {"departments": [spec020_row]}
    repo_path.write_text(json.dumps(payload), encoding="utf-8")

    repo = departments_repo.DepartmentsRepo()
    rows = repo.list_all()

    assert len(rows) == 1
    dept = rows[0]
    assert dept.alias == "physiology"
    assert dept.display_name == "물리치료과"
    assert dept.registered_at.isoformat() == now_iso
    assert dept.channel_id_env is None
    assert dept.client_secret_env is None
    assert dept.api_key_env is None
    assert dept.last_used_at is None


def test_load_from_disk_accepts_legacy_spec008_shape_row(repo_path: Path) -> None:
    """Legacy spec 008 ``Department``-shape rows pass through unchanged.

    Detected by ``registered_at`` key presence; the adapter must not
    "convert" rows that are already in the target shape.
    """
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
    payload = {"departments": [spec008_row]}
    repo_path.write_text(json.dumps(payload), encoding="utf-8")

    repo = departments_repo.DepartmentsRepo()
    rows = repo.list_all()

    assert len(rows) == 1
    dept = rows[0]
    assert dept.alias == "nursing"
    assert dept.display_name == "간호학과"
    assert dept.channel_id_env == "TUBE_SCOUT_CHANNEL_ID_NURSING"
    assert dept.client_secret_env == "TUBE_SCOUT_CLIENT_SECRET_NURSING"
    assert dept.api_key_env == "TUBE_SCOUT_API_KEY_NURSING"
    assert dept.registered_at.isoformat() == now_iso
    assert dept.last_used_at is None
