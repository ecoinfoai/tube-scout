"""Admin add-department contract — adapted for spec 020 F-1 cutover.

Spec 016's ``contracts/admin-add-department.md`` defined a four-row
option matrix (A: Takeout-only no env, B: full OAuth, C: 1-of-3, D:
2-of-3). Spec 020 collapses the legacy three-env-var surface into a
single ``--secret-env-var`` and makes ``channel_id`` mandatory at
registration. The new matrix is:

- Spec 020 canonical (--channel-id + --secret-env-var) → exit 0
- Legacy ``--display`` alias still accepted → exit 0
- Partial legacy env options → exit 2
- Wrong alias format → exit 2 (Pydantic regex)
- Missing required options → exit 2 (clear message)

The spec 020 contract test suite proper lives at
``tests/contract/test_registry_unification.py``; this file preserves
the *intent* of the spec 016 RED matrix while pointing at the new
surface so a regression in either still surfaces a failure.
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


@pytest.fixture()
def tokens_env(tmp_path: Path) -> dict:
    tokens_dir = tmp_path / "tokens"
    tokens_dir.mkdir()
    config_dir = tmp_path / "config"
    return {
        "TUBE_SCOUT_TOKENS_DIR": str(tokens_dir),
        "TUBE_SCOUT_CONFIG_DIR": str(config_dir),
        "_tokens_dir": str(tokens_dir),
        "_config_dir": str(config_dir),
    }


class TestAdminAddDepartmentContract:
    """Spec 020 add-department option matrix."""

    def test_combination_a_spec020_canonical_exit0(
        self, tmp_path: Path, tokens_env: dict
    ) -> None:
        """Canonical spec 020 invocation → exit 0; departments.json populated."""
        env = {k: v for k, v in tokens_env.items() if not k.startswith("_")}
        config_dir = Path(tokens_env["_config_dir"])

        result = _run(
            [
                "admin", "add-department",
                "--alias", "dept-a",
                "--display-name", "학과A",
                "--channel-id", "UCabcdefghijklmnopqrstuv",
                "--secret-env-var", "TUBE_SCOUT_DEPT_A_CLIENT_SECRET",
            ],
            env=env,
        )
        assert result.returncode == 0, (
            f"Spec 020 canonical invocation must exit 0.\n"
            f"stdout:{result.stdout}\nstderr:{result.stderr}"
        )
        dept_file = config_dir / "departments.json"
        assert dept_file.exists()
        data = json.loads(dept_file.read_text(encoding="utf-8"))
        if isinstance(data, list):
            entries = data
        elif isinstance(data, dict) and "departments" in data:
            entries = data["departments"]
        else:
            entries = list(data.values())
        entry = next(e for e in entries if e.get("alias") == "dept-a")
        assert entry["channel_id"] == "UCabcdefghijklmnopqrstuv"
        assert entry["secret_env_var"] == "TUBE_SCOUT_DEPT_A_CLIENT_SECRET"

    def test_combination_b_legacy_display_still_works_exit0(
        self, tmp_path: Path, tokens_env: dict
    ) -> None:
        """Legacy ``--display`` synonym for ``--display-name`` is still accepted."""
        env = {k: v for k, v in tokens_env.items() if not k.startswith("_")}

        result = _run(
            [
                "admin", "add-department",
                "--alias", "dept-b",
                "--display", "학과B",
                "--channel-id", "UCabcdefghijklmnopqrstuv",
                "--secret-env-var", "TUBE_SCOUT_DEPT_B_CLIENT_SECRET",
                "--no-oauth-consent",
            ],
            env=env,
        )
        assert result.returncode == 0, (
            f"Legacy --display option must exit 0.\n"
            f"stdout:{result.stdout}\nstderr:{result.stderr}"
        )

    def test_combination_c_partial_legacy_env_exit2(
        self, tmp_path: Path, tokens_env: dict
    ) -> None:
        """Only 1 of 3 legacy env opts specified → exit 2."""
        env = {k: v for k, v in tokens_env.items() if not k.startswith("_")}

        result = _run(
            [
                "admin", "add-department",
                "--alias", "dept-c",
                "--display-name", "학과C",
                "--channel-id", "UCabcdefghijklmnopqrstuv",
                "--secret-env-var", "TUBE_SCOUT_DEPT_C_CLIENT_SECRET",
                "--channel-id-env", "TUBE_SCOUT_CHANNEL_ID_DEPTC",
            ],
            env=env,
        )
        assert result.returncode == 2, (
            f"Partial legacy env (1 of 3) must exit 2.\n"
            f"stdout:{result.stdout}\nstderr:{result.stderr}"
        )

    def test_combination_d_missing_channel_id_exit2(
        self, tmp_path: Path, tokens_env: dict
    ) -> None:
        """Missing ``--channel-id`` (and no ``--from-takeout``) → exit 2."""
        env = {k: v for k, v in tokens_env.items() if not k.startswith("_")}

        result = _run(
            [
                "admin", "add-department",
                "--alias", "dept-d",
                "--display-name", "학과D",
                "--secret-env-var", "TUBE_SCOUT_DEPT_D_CLIENT_SECRET",
            ],
            env=env,
        )
        assert result.returncode == 2, (
            f"Missing channel_id must exit 2.\n"
            f"stdout:{result.stdout}\nstderr:{result.stderr}"
        )
        combined = result.stdout + result.stderr
        assert "--channel-id" in combined or "from-takeout" in combined
