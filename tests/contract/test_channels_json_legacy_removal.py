"""T058 RED — Spec 024 Phase 7 / FR-031: ``channels.json`` legacy registry
detection-only mode.

Spec 020 made ``departments.json`` the single authoritative registry;
``channels.json`` is the spec 003 legacy file that should now be safe to
delete. Spec 024 cuts the runtime over: when both files coexist the
loader emits an informational message and uses ``departments.json``
only; when only ``channels.json`` exists the existing one-shot
migration still runs so ancient installs still upgrade cleanly.

The contract is:

1. ``channels.json`` alone, no ``departments.json`` → spec 020 one-shot
   migration runs (legacy behavior preserved).
2. ``channels.json`` AND ``departments.json`` both present → operator
   sees an informational stderr message, ``departments.json`` is the
   ONLY registry consulted.
3. ``departments.json`` alone → silent, single-authority load.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest


@pytest.fixture()
def tokens_dir(tmp_path: Path) -> Path:
    """Fresh tokens dir per test."""
    d = tmp_path / "tokens"
    d.mkdir()
    return d


def _write_legacy(tokens_dir: Path, alias: str = "nursing") -> None:
    """Write a minimal spec 003 ``channels.json`` row."""
    blob = {
        alias: {
            "channel_id": "UC1234567890123456789012",
            "channel_name": f"{alias} 학과",
        }
    }
    (tokens_dir / "channels.json").write_text(
        json.dumps(blob), encoding="utf-8"
    )


def _write_departments(tokens_dir: Path, alias: str = "nursing") -> None:
    """Write a minimal spec 020 ``departments.json`` row."""
    now = datetime.now(UTC).isoformat()
    blob = {
        "departments": [
            {
                "alias": alias,
                "display_name": f"{alias} 학과",
                "channel_id": "UC1234567890123456789012",
                "secret_env_var": f"TUBE_SCOUT_{alias.upper()}_CLIENT_SECRET",
                "created_at": now,
                "updated_at": now,
            }
        ]
    }
    (tokens_dir / "departments.json").write_text(
        json.dumps(blob), encoding="utf-8"
    )


class TestChannelsJsonLegacyDetectionMode:
    """FR-031 — when both registries are present, ``departments.json`` is
    the single source of truth and ``channels.json`` becomes
    informational. The loader MUST NOT crash and MUST emit a one-line
    stderr message naming ``channels.json`` so operators know it is
    safe to delete."""

    def test_channels_json_legacy_detection_mode(
        self,
        tokens_dir: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from tube_scout.services.registry_legacy_migration import (
            maybe_auto_migrate,
        )

        _write_legacy(tokens_dir)
        _write_departments(tokens_dir)
        target = tokens_dir / "departments.json"

        # Must not raise (the historical migrator would have prompted for
        # display_name / secret_env_var and crashed in non-TTY mode; the
        # new contract is detection-only).
        maybe_auto_migrate(tokens_dir=tokens_dir, target_path=target)

        captured = capsys.readouterr()
        # Operator-facing informational message in Korean per FR-031.
        assert "channels.json" in captured.err, captured.err
        assert (
            "departments.json" in captured.err
            or "사용 안 함" in captured.err
        ), captured.err


class TestDepartmentsJsonIsSingleAuthority:
    """When ``departments.json`` is present alone (post-migration steady
    state) the loader is silent and the registry has the expected
    entries."""

    def test_departments_json_is_single_authority(
        self,
        tokens_dir: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from tube_scout.services.registry_legacy_migration import (
            maybe_auto_migrate,
        )
        from tube_scout.services.registry_writer import read_registry

        _write_departments(tokens_dir)
        target = tokens_dir / "departments.json"
        maybe_auto_migrate(tokens_dir=tokens_dir, target_path=target)

        rows = read_registry(target)
        assert "nursing" in rows
        # No informational stderr noise when channels.json is absent.
        assert capsys.readouterr().err == ""
