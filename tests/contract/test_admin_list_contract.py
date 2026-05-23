"""Admin list contract — spec 020 F-1 supersedes the dual-source view.

The historical contract (spec 016 ``contracts/admin-list.md``)
asserted a "union" view with ``source`` ∈ {channels, departments,
both} and a ``consistency`` ∈ {ok, mismatch} column. Spec 020 unifies
the registry, so the dual-source concept disappears.

Tests kept ``xfail`` document the obsolete intent. A single spec 020
canonical assertion (``admin list`` returns rows from the new
authority) lives at the bottom so the command's smoke test still
runs.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


def _run(args: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
    import os
    import shutil
    import sys
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    # Resolve the absolute path to the venv-installed `tube-scout`
    # console-script first; under pytest, `.venv/bin` is not always on
    # $PATH, so `shutil.which` returns None and the literal string
    # raises FileNotFoundError. Fall back to PATH lookup for non-venv
    # runs (e.g. system-installed wheel).
    venv_bin = Path(sys.executable).parent / "tube-scout"
    bin_ = str(venv_bin) if venv_bin.exists() else (shutil.which("tube-scout") or "tube-scout")
    return subprocess.run([bin_, *args], capture_output=True, text=True, env=full_env)


class TestAdminListContract:
    """Spec 016 dual-source contract — xfail under spec 020."""

    @pytest.mark.xfail(
        reason="spec 020 F-1: registry unified, no source/consistency columns",
        strict=False,
    )
    def test_json_output_has_source_and_consistency_fields(self) -> None:
        pytest.fail("Obsolete after spec 020 F-1 unification")

    @pytest.mark.xfail(
        reason="spec 020 F-1: registry unified, no mismatch concept",
        strict=False,
    )
    def test_stderr_warning_on_mismatch(self) -> None:
        pytest.fail("Obsolete after spec 020 F-1 unification")

    @pytest.mark.xfail(
        reason="spec 020 F-1: registry unified, source field gone",
        strict=False,
    )
    def test_both_source_when_alias_in_both_registries(self) -> None:
        pytest.fail("Obsolete after spec 020 F-1 unification")


class TestAdminListSpec020:
    """Smoke coverage for the unified ``admin list`` surface."""

    def test_list_returns_rows_from_unified_registry(self, tmp_path: Path) -> None:
        tokens_dir = tmp_path / "tokens"
        tokens_dir.mkdir()
        config_dir = tmp_path / "config"
        env = {
            "TUBE_SCOUT_TOKENS_DIR": str(tokens_dir),
            "TUBE_SCOUT_CONFIG_DIR": str(config_dir),
        }

        # Register two departments via the spec 020 surface.
        first = _run(
            [
                "admin", "add-department",
                "--alias", "nursing",
                "--display-name", "간호학과",
                "--channel-id", "UCabcdefghijklmnopqrstuv",
                "--secret-env-var", "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            ],
            env=env,
        )
        assert first.returncode == 0, first.stdout + first.stderr
        second = _run(
            [
                "admin", "add-department",
                "--alias", "physio",
                "--display-name", "물리치료과",
                "--channel-id", "UCanotherchanneliduuuuuu",
                "--secret-env-var", "TUBE_SCOUT_PHYSIO_CLIENT_SECRET",
            ],
            env=env,
        )
        assert second.returncode == 0, second.stdout + second.stderr

        result = _run(["admin", "list", "--json"], env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        rows = json.loads(result.stdout)
        aliases = {r["alias"] for r in rows}
        assert "nursing" in aliases
        assert "physio" in aliases
