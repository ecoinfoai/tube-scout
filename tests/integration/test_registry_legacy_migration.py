"""Integration tests for spec 020 F-1 legacy ``channels.json`` migration (T034).

Covers the FR-004 compatibility layer end-to-end:

- On first registry read with ``channels.json`` present and
  ``departments.json`` absent, the migration runs *automatically*.
- After migration the legacy ``channels.json`` is preserved untouched
  (rollback safety) — only ``departments.json`` is created.
- Every migrated row carries ``legacy_channels_json_migrated_at``.
- Missing ``display_name`` and ``secret_env_var`` (legacy schema has
  neither) are gathered via an interactive prompt. In non-TTY contexts
  the migration refuses to proceed with a clear, actionable English
  ERROR rather than silently skipping (Constitution Principle II).

Constitution Principle I (TDD NON-NEGOTIABLE): RED before T040 lands
``services/registry_legacy_migration.py``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_runtime_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Path]:
    """Pin every runtime dir into ``tmp_path`` for hermetic execution."""
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    log_dir = tmp_path / "log"
    lock_dir = tmp_path / "lock"
    tokens_dir = config_dir / "tokens"
    for d in (config_dir, state_dir, log_dir, lock_dir, tokens_dir):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    monkeypatch.setenv("TUBE_SCOUT_LOG_DIR", str(log_dir))
    monkeypatch.setenv("TUBE_SCOUT_LOCK_DIR", str(lock_dir))
    monkeypatch.setenv("TUBE_SCOUT_TOKENS_DIR", str(tokens_dir))
    yield tmp_path


def _seed_legacy_channels_json(rows: dict[str, dict]) -> Path:
    """Write a spec 003-format ``channels.json`` to the active tokens dir."""
    tokens_dir = Path(os.environ["TUBE_SCOUT_TOKENS_DIR"])
    path = tokens_dir / "channels.json"
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _departments_json_path() -> Path:
    return Path(os.environ["TUBE_SCOUT_CONFIG_DIR"]) / "departments.json"


def _legacy_row(alias: str = "nursing", channel_id: str = "UCabcdef0123456789abcdef") -> dict:
    now = datetime.now(UTC).isoformat()
    return {
        "alias": alias,
        "channel_id": channel_id,
        "channel_name": "간호학과",
        "registered_at": now,
        "last_used_at": now,
        "token_path": str(
            Path(os.environ["TUBE_SCOUT_TOKENS_DIR"]) / f"{alias}.json"
        ),
    }


# ---------------------------------------------------------------------------
# Auto-migration on first read
# ---------------------------------------------------------------------------


class TestAutoMigrationOnFirstRead:
    def test_migration_creates_departments_json_with_legacy_marker(self) -> None:
        from tube_scout.services import registry_legacy_migration

        legacy_path = _seed_legacy_channels_json({"nursing": _legacy_row()})
        target = _departments_json_path()
        assert not target.exists()

        prompt_answers = iter([
            "간호학과",  # display_name
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",  # secret_env_var
        ])

        def prompt(msg: str) -> str:
            return next(prompt_answers)

        registry_legacy_migration.migrate_legacy_to_departments(
            legacy_path=legacy_path,
            target_path=target,
            prompt_callable=prompt,
        )

        assert target.exists()
        blob = json.loads(target.read_text(encoding="utf-8"))
        rows = blob.get("departments", []) if isinstance(blob, dict) else blob
        assert len(rows) == 1
        row = rows[0]
        assert row["alias"] == "nursing"
        assert row["display_name"] == "간호학과"
        assert row["channel_id"].startswith("UC")
        assert row["secret_env_var"] == "TUBE_SCOUT_NURSING_CLIENT_SECRET"
        assert row.get("legacy_channels_json_migrated_at") is not None

    def test_channels_json_preserved_after_migration(self) -> None:
        from tube_scout.services import registry_legacy_migration

        legacy_path = _seed_legacy_channels_json({"nursing": _legacy_row()})
        before = legacy_path.read_bytes()
        target = _departments_json_path()

        prompt_answers = iter([
            "간호학과",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
        ])

        registry_legacy_migration.migrate_legacy_to_departments(
            legacy_path=legacy_path,
            target_path=target,
            prompt_callable=lambda _msg: next(prompt_answers),
        )

        assert legacy_path.read_bytes() == before, (
            "channels.json must be preserved verbatim (rollback safety)"
        )

    def test_non_tty_environment_raises_actionable_error(self) -> None:
        from tube_scout.services import registry_legacy_migration

        legacy_path = _seed_legacy_channels_json({"nursing": _legacy_row()})
        target = _departments_json_path()

        # The migration must surface a clear ERROR in non-TTY contexts
        # so the operator sees an actionable next command instead of a
        # blocking interactive prompt in CI / systemd.
        with pytest.raises(registry_legacy_migration.RegistryMigrationError) as exc_info:
            registry_legacy_migration.migrate_legacy_to_departments(
                legacy_path=legacy_path,
                target_path=target,
                prompt_callable=None,  # signal non-TTY
            )
        # Error message must mention how to recover.
        msg = str(exc_info.value)
        assert "interactively" in msg.lower() or "admin add-department" in msg.lower()
        # Target file must not be created in the failure path.
        assert not target.exists()

    def test_migration_idempotent_when_target_already_holds_alias(self) -> None:
        """Re-running migration on an already-migrated registry is a no-op.

        The second migration call must not duplicate rows or overwrite
        ``legacy_channels_json_migrated_at`` (a once-only stamp).
        """
        from tube_scout.services import registry_legacy_migration

        legacy_path = _seed_legacy_channels_json({"nursing": _legacy_row()})
        target = _departments_json_path()

        answers = iter([
            "간호학과",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
        ])
        registry_legacy_migration.migrate_legacy_to_departments(
            legacy_path=legacy_path,
            target_path=target,
            prompt_callable=lambda _msg: next(answers),
        )
        first_bytes = target.read_bytes()

        # Second invocation: should refuse to re-prompt because the row
        # is already present. No-op result.
        registry_legacy_migration.migrate_legacy_to_departments(
            legacy_path=legacy_path,
            target_path=target,
            prompt_callable=lambda _msg: pytest.fail(
                "Prompt must not be invoked for an already-migrated alias"
            ),
        )
        assert target.read_bytes() == first_bytes


# ---------------------------------------------------------------------------
# Auth-flow integration: first load_registry triggers migration
# ---------------------------------------------------------------------------


class TestAuthLoadRegistryTriggersMigration:
    def test_load_registry_auto_migrates_when_legacy_present(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tube_scout.services import auth as auth_mod

        _seed_legacy_channels_json({"nursing": _legacy_row()})

        # Inject prompt answers for the auto-migration path; auth.load_registry
        # must route through the legacy migrator's prompt_callable hook.
        answers = iter([
            "간호학과",
            "TUBE_SCOUT_NURSING_CLIENT_SECRET",
        ])
        monkeypatch.setattr(
            "tube_scout.services.registry_legacy_migration._prompt",
            lambda _msg: next(answers),
        )
        # Force the migration to believe we have a TTY.
        monkeypatch.setattr(
            "tube_scout.services.registry_legacy_migration._is_interactive",
            lambda: True,
        )

        registry = auth_mod.load_registry()
        assert "nursing" in registry
        # departments.json must now exist with the migrated row.
        target = _departments_json_path()
        assert target.exists()
        blob = json.loads(target.read_text(encoding="utf-8"))
        rows = blob.get("departments", []) if isinstance(blob, dict) else blob
        assert any(r["alias"] == "nursing" for r in rows)
