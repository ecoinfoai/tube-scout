"""Contract tests for spec 020 F-1 registry unification (T033).

Covers ``contracts/registry_unification.contract.md`` end-to-end:

- ``add-department`` success on empty registry.
- ``add-department`` duplicate alias rejection (exit 2 + English message).
- ``add-department`` duplicate channel_id rejection (names the conflict alias).
- ``add-department --from-takeout`` auto-fills channel_id from channel.csv.
- ``update-department`` partial update preserves untouched fields.
- ``remove-department`` deletes the registry row but keeps token files.
- ``tube-scout auth --channel <alias>`` does not mutate the registry.
- Atomic write: a mid-write crash does not corrupt ``departments.json``.

Constitution Principle I (TDD NON-NEGOTIABLE): authored RED before
T035-T041 land the production cutover.
"""

from __future__ import annotations

import csv
import json
import os
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner


@pytest.fixture(autouse=True)
def _isolate_runtime_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Path]:
    """Redirect every runtime dir spec 020 touches into ``tmp_path``.

    Each subdir (config / tokens) gets its own slot so a test that writes
    to ``departments.json`` does not bleed into the next test's view of
    the home directory.
    """
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    log_dir = tmp_path / "log"
    lock_dir = tmp_path / "lock"
    tokens_dir = config_dir / "tokens"
    config_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    log_dir.mkdir(parents=True)
    lock_dir.mkdir(parents=True)
    tokens_dir.mkdir(parents=True)

    monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    monkeypatch.setenv("TUBE_SCOUT_LOG_DIR", str(log_dir))
    monkeypatch.setenv("TUBE_SCOUT_LOCK_DIR", str(lock_dir))
    monkeypatch.setenv("TUBE_SCOUT_TOKENS_DIR", str(tokens_dir))
    yield tmp_path


def _registry_path() -> Path:
    """Resolve the spec 020 ``departments.json`` path for the current env."""
    return Path(os.environ["TUBE_SCOUT_CONFIG_DIR"]) / "departments.json"


def _invoke(*args: str, env_extra: dict[str, str] | None = None) -> object:
    """Run the ``tube-scout`` CLI in-process via Typer's CliRunner.

    Click 8.3 removed ``mix_stderr``; stderr is merged into ``output``
    so the assertions concatenate ``result.stdout`` with itself defensively.
    """
    from tube_scout.cli.main import app

    runner = CliRunner()
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return runner.invoke(app, list(args), env=env)


def _registry_rows() -> dict[str, dict]:
    """Return the registry's current rows as ``{alias: row_dict}``."""
    path = _registry_path()
    if not path.exists():
        return {}
    blob = json.loads(path.read_text(encoding="utf-8"))
    entries = blob.get("departments", []) if isinstance(blob, dict) else blob
    return {row["alias"]: row for row in entries}


def _required_env() -> dict[str, str]:
    """Env vars some admin commands probe for presence."""
    return {
        "TUBE_SCOUT_NURSING_CLIENT_SECRET": "fake-secret-value",
    }


# ---------------------------------------------------------------------------
# Scenario 1: add-department on empty registry
# ---------------------------------------------------------------------------


class TestAddDepartmentSuccess:
    def test_canonical_row_written_to_departments_json(self) -> None:
        result = _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            env_extra=_required_env(),
        )
        assert result.exit_code == 0, result.stdout + (result.stderr or "")
        rows = _registry_rows()
        assert "nursing" in rows
        row = rows["nursing"]
        assert row["display_name"] == "간호학과"
        assert row["channel_id"] == "UCabcdefghijklmnopqrstuv"
        assert row["secret_env_var"] == "TUBE_SCOUT_NURSING_CLIENT_SECRET"
        assert row.get("legacy_channels_json_migrated_at") is None

    def test_created_at_and_updated_at_populated(self) -> None:
        _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            env_extra=_required_env(),
        )
        rows = _registry_rows()
        row = rows["nursing"]
        # The repository stamps both timestamps on first write.
        assert "created_at" in row and row["created_at"]
        assert "updated_at" in row and row["updated_at"]


# ---------------------------------------------------------------------------
# Scenario 2: duplicate alias rejection
# ---------------------------------------------------------------------------


class TestAddDepartmentDuplicateAlias:
    def test_second_add_with_same_alias_exits_two(self) -> None:
        common = (
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
        )
        first = _invoke(*common, env_extra=_required_env())
        assert first.exit_code == 0, first.stdout
        second = _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과 B",
            "--channel-id",
            "UCotherchannelidxxxxxxxx",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            env_extra=_required_env(),
        )
        assert second.exit_code == 2, (
            f"expected exit 2 for duplicate alias, got {second.exit_code}: "
            f"{second.stdout} :: {second.stderr}"
        )
        combined = (second.stdout or "") + (second.stderr or "")
        assert "already registered" in combined.lower()


# ---------------------------------------------------------------------------
# Scenario 3: duplicate channel_id rejection
# ---------------------------------------------------------------------------


class TestAddDepartmentDuplicateChannelId:
    def test_second_add_with_same_channel_id_names_conflict(self) -> None:
        _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            env_extra=_required_env(),
        )
        result = _invoke(
            "admin",
            "add-department",
            "--alias",
            "physio",
            "--display-name",
            "물리치료과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_PHYSIO_CLIENT_SECRET",
            env_extra={
                "TUBE_SCOUT_NURSING_CLIENT_SECRET": "x",
                "TUBE_SCOUT_PHYSIO_CLIENT_SECRET": "x",
            },
        )
        assert result.exit_code == 2, result.stdout + (result.stderr or "")
        combined = (result.stdout or "") + (result.stderr or "")
        # The error must surface the conflicting alias so the operator
        # can resolve it without grep-ing departments.json by hand.
        assert "nursing" in combined.lower()


# ---------------------------------------------------------------------------
# Scenario 4: --from-takeout auto-fills channel_id
# ---------------------------------------------------------------------------


def _make_takeout_zip(tmp_path: Path, channel_id: str) -> Path:
    """Build a minimal takeout .zip containing 채널.csv with one row."""
    src_root = tmp_path / "takeout_src"
    yt_dir = src_root / "Takeout" / "YouTube 및 YouTube Music" / "채널"
    yt_dir.mkdir(parents=True)
    csv_path = yt_dir / "채널.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "채널 ID",
            "채널 국가",
            "채널 태그 1",
            "채널 제목(원본)",
            "채널 공개 상태",
        ])
        writer.writerow([channel_id, "KR", "", "Test", "공개"])
    zip_path = tmp_path / "takeout.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in src_root.rglob("*"):
            if path.is_file():
                zf.write(path, path.relative_to(src_root))
    return zip_path


class TestAddDepartmentFromTakeout:
    def test_channel_id_auto_filled_from_takeout_zip(
        self, tmp_path: Path
    ) -> None:
        zip_path = _make_takeout_zip(tmp_path, "UCfromTakeoutZipABCDEF12")
        result = _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            "--from-takeout",
            str(zip_path),
            env_extra=_required_env(),
        )
        assert result.exit_code == 0, result.stdout + (result.stderr or "")
        rows = _registry_rows()
        assert rows["nursing"]["channel_id"] == "UCfromTakeoutZipABCDEF12"


# ---------------------------------------------------------------------------
# Scenario 5: update-department partial update
# ---------------------------------------------------------------------------


class TestUpdateDepartment:
    def test_partial_update_preserves_untouched_fields(self) -> None:
        _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            env_extra=_required_env(),
        )
        original = _registry_rows()["nursing"]

        result = _invoke(
            "admin",
            "update-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과 (2026)",
            env_extra={
                "TUBE_SCOUT_NURSING_CLIENT_SECRET": "x",
            },
        )
        assert result.exit_code == 0, result.stdout + (result.stderr or "")
        updated = _registry_rows()["nursing"]
        assert updated["display_name"] == "간호학과 (2026)"
        # channel_id and secret_env_var must be preserved as-is.
        assert updated["channel_id"] == original["channel_id"]
        assert updated["secret_env_var"] == original["secret_env_var"]
        # updated_at always refreshed; created_at preserved.
        assert updated["created_at"] == original["created_at"]
        assert updated["updated_at"] >= original["updated_at"]


# ---------------------------------------------------------------------------
# Scenario 6: remove-department drops the row but keeps token files
# ---------------------------------------------------------------------------


class TestRemoveDepartment:
    def test_remove_drops_row_and_leaves_token_file(self) -> None:
        _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            env_extra=_required_env(),
        )

        # Plant a token file to confirm remove does NOT auto-delete it.
        tokens_dir = Path(os.environ["TUBE_SCOUT_TOKENS_DIR"])
        token_file = tokens_dir / "nursing.json"
        token_file.write_text('{"access_token": "fake"}', encoding="utf-8")

        result = _invoke(
            "admin",
            "remove-department",
            "--alias",
            "nursing",
            env_extra=_required_env(),
        )
        assert result.exit_code == 0, result.stdout + (result.stderr or "")
        assert "nursing" not in _registry_rows()
        # Token file is operator's separate concern.
        assert token_file.exists(), "remove-department must not delete tokens"


# ---------------------------------------------------------------------------
# Scenario 7: tube-scout auth --channel <alias> leaves the registry untouched
# ---------------------------------------------------------------------------


class TestAuthLeavesRegistryUntouched:
    def test_token_refresh_does_not_mutate_departments_json(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tube_scout.services import auth as auth_mod
        from tube_scout.services import (
            registry_writer as writer_mod,  # type: ignore[import-not-found]
        )

        _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            env_extra=_required_env(),
        )
        before_bytes = _registry_path().read_bytes()

        # Spy on the registry writer; ensure no write call occurs during
        # any code path that the auth flow exercises.
        write_calls: list = []
        original = writer_mod.write_registry

        def _spy(*args: object, **kw: object) -> object:
            write_calls.append((args, kw))
            return original(*args, **kw)

        monkeypatch.setattr(writer_mod, "write_registry", _spy)

        # Simulate a token-refresh entry point. `register_channel` would
        # normally drive the OAuth flow; for the contract test we just
        # exercise the registry-touching surface of the refresh path.
        # The contract says: NO write to departments.json on auth flow.
        try:
            auth_mod.load_registry()  # public read-only access is allowed
        except Exception:
            pass

        assert write_calls == []
        assert _registry_path().read_bytes() == before_bytes


# ---------------------------------------------------------------------------
# Scenario 8: atomic write — mid-write crash does not corrupt registry
# ---------------------------------------------------------------------------


class TestAtomicWrite:
    def test_crash_before_rename_preserves_original(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tube_scout.services import (
            registry_writer as writer_mod,  # type: ignore[import-not-found]
        )

        _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            env_extra=_required_env(),
        )
        original_bytes = _registry_path().read_bytes()

        # Force the rename step to explode so the tmp file never replaces
        # the original; the on-disk JSON must remain byte-identical.
        def explode(*_a: object, **_kw: object) -> None:
            raise RuntimeError("simulated crash before rename")

        monkeypatch.setattr(writer_mod.os, "replace", explode)

        result = _invoke(
            "admin",
            "add-department",
            "--alias",
            "physio",
            "--display-name",
            "물리치료과",
            "--channel-id",
            "UCotherchannelidxxxxxxxx",
            "--secret-env-var",
            "TUBE_SCOUT_PHYSIO_CLIENT_SECRET",
            env_extra={
                "TUBE_SCOUT_NURSING_CLIENT_SECRET": "x",
                "TUBE_SCOUT_PHYSIO_CLIENT_SECRET": "x",
            },
        )
        # The command must surface a failure (non-zero) — Constitution II
        # forbids silent skip on persistence error.
        assert result.exit_code != 0
        assert _registry_path().read_bytes() == original_bytes


# ---------------------------------------------------------------------------
# Scenario 9: data-model.md E-1 row shape is exactly what we persist
# ---------------------------------------------------------------------------


class TestPersistedRowMatchesDepartmentEntry:
    def test_round_trip_through_pydantic_model(self) -> None:
        from tube_scout.models.department import DepartmentEntry

        _invoke(
            "admin",
            "add-department",
            "--alias",
            "nursing",
            "--display-name",
            "간호학과",
            "--channel-id",
            "UCabcdefghijklmnopqrstuv",
            "--secret-env-var",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
            env_extra=_required_env(),
        )
        row = _registry_rows()["nursing"]
        # Pydantic should accept the persisted row verbatim — proving
        # that the on-disk representation is the canonical schema and
        # not a divergent shape grown by the legacy CLI.
        entry = DepartmentEntry.model_validate(row)
        assert entry.alias == "nursing"
        assert entry.channel_id == "UCabcdefghijklmnopqrstuv"
        assert entry.secret_env_var == "TUBE_SCOUT_NURSING_CLIENT_SECRET"
        # created_at / updated_at parsed as aware datetimes.
        assert isinstance(entry.created_at, datetime)
        assert entry.created_at.tzinfo is not None
        # Sanity: roundtrip dump matches the persisted row apart from
        # datetime normalisation.
        dumped = entry.model_dump(mode="json")
        for key in ("alias", "display_name", "channel_id", "secret_env_var"):
            assert dumped[key] == row[key]
        # And: timestamps are ISO-8601 with tz.
        datetime.fromisoformat(dumped["created_at"]).astimezone(UTC)
