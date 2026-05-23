"""Admin add-department unit tests — adapted for spec 020 F-1 cutover.

Spec 016 used to define a "Takeout-only registration" mode where the
operator passed ``--alias`` + ``--display`` and ``channel_id`` was
filled in later from the Takeout archive. Spec 020 makes
``channel_id`` mandatory at registration time (FR-001: "alias /
표시명 / 채널 식별자 / 시크릿 참조 are all required").

The tests below preserve the *intent* of the spec 016 RED suite while
calling the spec 020 surface:

- Auto-creation of state / config dirs on a fresh CI runner (T030 intent).
- Validation errors surface to the operator with a clear message
  (T031 intent).
- Legacy three-env-var options still work for one release (T032 intent).
- Duplicate-alias rejection (T033 intent), now mapped onto exit 2
  per the spec 020 contract.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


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


def _read_entries(dept_file: Path) -> list[dict]:
    data = json.loads(dept_file.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and "departments" in data:
        return data["departments"]
    return list(data.values())


class TestAdminEnsuresRuntimeDirs:
    """Fresh CI runner — admin command must auto-create state/config dirs."""

    def test_add_department_creates_state_dir_when_missing(
        self, tmp_path: Path
    ) -> None:
        tokens_dir = tmp_path / "tokens"
        tokens_dir.mkdir()
        state_target = tmp_path / "state-target"
        config_target = tmp_path / "config-target"
        assert not state_target.exists()
        assert not config_target.exists()

        result = _run(
            [
                "admin", "add-department",
                "--alias", "nursing2",
                "--display-name", "테스트학과",
                "--channel-id", "UCabcdefghijklmnopqrstuv",
                "--secret-env-var", "TUBE_SCOUT_NURSING2_CLIENT_SECRET",
            ],
            env={
                "TUBE_SCOUT_TOKENS_DIR": str(tokens_dir),
                "TUBE_SCOUT_STATE_DIR": str(state_target),
                "TUBE_SCOUT_CONFIG_DIR": str(config_target),
            },
        )

        assert result.returncode == 0, (
            f"Expected exit 0 with fresh state dir.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert state_target.exists(), (
            "admin command must auto-create state dir via ensure_runtime_dirs()"
        )
        assert (state_target / "admin.db").exists(), (
            "admin.db must be created under the resolved state dir"
        )


class TestAddDepartmentSpec020Success:
    """spec 020 canonical surface — all four required options."""

    def test_canonical_invocation_succeeds(self, tmp_path: Path) -> None:
        tokens_dir = tmp_path / "tokens"
        tokens_dir.mkdir()
        config_dir = tmp_path / "config"
        dept_file = config_dir / "departments.json"

        result = _run(
            [
                "admin", "add-department",
                "--alias", "nursing2",
                "--display-name", "테스트학과",
                "--channel-id", "UCabcdefghijklmnopqrstuv",
                "--secret-env-var", "TUBE_SCOUT_NURSING2_CLIENT_SECRET",
            ],
            env={
                "TUBE_SCOUT_TOKENS_DIR": str(tokens_dir),
                "TUBE_SCOUT_CONFIG_DIR": str(config_dir),
            },
        )

        assert result.returncode == 0, (
            f"Expected exit 0 for canonical spec 020 invocation.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert dept_file.exists(), "departments.json must be created"
        entries = _read_entries(dept_file)
        match = next((e for e in entries if e.get("alias") == "nursing2"), None)
        assert match is not None, "nursing2 entry must exist in departments.json"
        assert match["channel_id"] == "UCabcdefghijklmnopqrstuv"
        assert match["secret_env_var"] == "TUBE_SCOUT_NURSING2_CLIENT_SECRET"


class TestAddDepartmentMissingRequiredOption:
    """Spec 020 makes channel_id mandatory; legacy partial-env still rejected."""

    def test_missing_channel_id_exits_two(self, tmp_path: Path) -> None:
        tokens_dir = tmp_path / "tokens"
        tokens_dir.mkdir()

        result = _run(
            [
                "admin", "add-department",
                "--alias", "nursing3",
                "--display-name", "테스트학과",
                "--secret-env-var", "TUBE_SCOUT_NURSING3_CLIENT_SECRET",
                # --channel-id intentionally omitted
            ],
            env={"TUBE_SCOUT_TOKENS_DIR": str(tokens_dir)},
        )

        assert result.returncode == 2, (
            f"Expected exit 2 when channel_id is missing.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        combined = result.stdout + result.stderr
        assert "--channel-id" in combined or "from-takeout" in combined

    def test_partial_legacy_env_options_rejected(self, tmp_path: Path) -> None:
        tokens_dir = tmp_path / "tokens"
        tokens_dir.mkdir()

        result = _run(
            [
                "admin", "add-department",
                "--alias", "nursing4",
                "--display-name", "부분등록학과",
                "--channel-id", "UCabcdefghijklmnopqrstuv",
                "--secret-env-var", "TUBE_SCOUT_NURSING4_CLIENT_SECRET",
                "--channel-id-env", "TUBE_SCOUT_CHANNEL_ID_NURSING4",
                # client-secret-env and api-key-env intentionally omitted
            ],
            env={"TUBE_SCOUT_TOKENS_DIR": str(tokens_dir)},
        )

        assert result.returncode == 2, (
            f"Expected exit 2 for partial legacy env options.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )


class TestAddDepartmentLegacyCompat:
    """Legacy ``--display`` + three-env-var surface still works one release."""

    def test_legacy_display_still_accepted(self, tmp_path: Path) -> None:
        tokens_dir = tmp_path / "tokens"
        tokens_dir.mkdir()
        config_dir = tmp_path / "config"

        result = _run(
            [
                "admin", "add-department",
                "--alias", "nursingt",
                "--display", "테스트OAuth학과",
                "--channel-id", "UCabcdefghijklmnopqrstuv",
                "--secret-env-var", "TUBE_SCOUT_NURSINGT_CLIENT_SECRET",
                "--no-oauth-consent",
            ],
            env={
                "TUBE_SCOUT_TOKENS_DIR": str(tokens_dir),
                "TUBE_SCOUT_CONFIG_DIR": str(config_dir),
            },
        )

        assert result.returncode == 0, (
            f"Expected exit 0 with legacy --display alias.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        dept_file = config_dir / "departments.json"
        assert dept_file.exists()
        entries = _read_entries(dept_file)
        match = next((e for e in entries if e.get("alias") == "nursingt"), None)
        assert match is not None
        assert match["display_name"] == "테스트OAuth학과"


class TestAddDepartmentDuplicateAlias:
    """Duplicate alias → spec 020 exit 2 (contract)."""

    def test_duplicate_alias_exits_two(self, tmp_path: Path) -> None:
        tokens_dir = tmp_path / "tokens"
        tokens_dir.mkdir()
        config_dir = tmp_path / "config"

        common_env = {
            "TUBE_SCOUT_TOKENS_DIR": str(tokens_dir),
            "TUBE_SCOUT_CONFIG_DIR": str(config_dir),
        }

        first = _run(
            [
                "admin", "add-department",
                "--alias", "nursing",
                "--display-name", "간호학과",
                "--channel-id", "UCabcdefghijklmnopqrstuv",
                "--secret-env-var", "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            ],
            env=common_env,
        )
        assert first.returncode == 0, first.stdout + first.stderr

        second = _run(
            [
                "admin", "add-department",
                "--alias", "nursing",
                "--display-name", "간호학과 B",
                "--channel-id", "UCanotherchannel98765432",
                "--secret-env-var", "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            ],
            env=common_env,
        )
        assert second.returncode == 2, (
            f"Expected exit 2 for duplicate alias.\n"
            f"stdout: {second.stdout}\nstderr: {second.stderr}"
        )
        combined = second.stdout + second.stderr
        assert "nursing" in combined.lower()
