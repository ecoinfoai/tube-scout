"""One-shot migration: spec 003 ``channels.json`` → spec 020 ``departments.json``.

FR-004 (spec 020) compatibility layer: when a fresh ``tube-scout``
process finds ``~/.config/tube-scout/tokens/channels.json`` present and
the new authority ``departments.json`` either absent or missing the
relevant aliases, this module merges the legacy rows into the new file.

Constitution VI (Secrets): the legacy schema carries neither
``display_name`` nor ``secret_env_var`` — the operator is prompted
inline for them. In non-TTY contexts the migration raises
:class:`RegistryMigrationError` with an actionable next command so CI
and systemd never see a hanging stdin.

The legacy ``channels.json`` is preserved untouched after migration
(rollback safety). The explicit deletion command is part of 0.7.0.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from tube_scout.models.department import DepartmentEntry
from tube_scout.services.registry_writer import read_registry, write_registry


class RegistryMigrationError(RuntimeError):
    """Raised when the legacy migration cannot proceed safely."""


def detect_legacy_channels_json(tokens_dir: Path) -> Path | None:
    """Return the path to ``tokens_dir/channels.json`` iff it exists."""
    candidate = tokens_dir / "channels.json"
    return candidate if candidate.exists() else None


def _is_interactive() -> bool:
    """Return True when both stdin and stdout are attached to a TTY.

    Indirected through a module-level helper so tests can monkeypatch
    interactivity without touching the real file descriptors.
    """
    return sys.stdin.isatty() and sys.stdout.isatty()


def _prompt(message: str) -> str:
    """Indirected ``input()`` wrapper so tests can supply scripted answers."""
    return input(message)


def _load_legacy_rows(legacy_path: Path) -> dict[str, dict]:
    """Read a spec 003 ``channels.json`` into a raw mapping.

    Args:
        legacy_path: Path to the legacy file.

    Returns:
        ``{alias: row_dict}`` — the on-disk representation verbatim.

    Raises:
        RegistryMigrationError: When the file is malformed or carries
            an unexpected shape so the operator sees the real problem
            rather than a silent empty migration.
    """
    try:
        raw = legacy_path.read_text(encoding="utf-8")
        blob = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RegistryMigrationError(
            f"channels.json is malformed JSON: {exc}. "
            f"Fix or remove {legacy_path} before re-running migration."
        ) from exc
    if not isinstance(blob, dict):
        raise RegistryMigrationError(
            f"channels.json must be a JSON object {{alias: row}}; "
            f"got {type(blob).__name__}"
        )
    return blob


def _gather_missing_fields(
    alias: str,
    legacy_row: dict,
    prompt_callable: Callable[[str], str] | None,
) -> tuple[str, str]:
    """Resolve ``display_name`` and ``secret_env_var`` for a legacy row.

    Uses the legacy ``channel_name`` (which spec 003 stored) as the
    default display name when available; the operator may override.

    Args:
        alias: Department alias from the legacy row.
        legacy_row: Raw legacy row contents (spec 003 schema).
        prompt_callable: Either an ``input``-compatible callable (TTY
            mode) or ``None`` (non-TTY — refuse to proceed).

    Returns:
        ``(display_name, secret_env_var)`` after operator confirmation.

    Raises:
        RegistryMigrationError: When ``prompt_callable`` is ``None``
            (non-TTY) or the operator provides empty input where a
            value is required.
    """
    if prompt_callable is None:
        raise RegistryMigrationError(
            f"channels.json carries alias {alias!r} but the migration needs "
            "operator input for display_name and secret_env_var. "
            "Run interactively first, or remove channels.json and use "
            f"'tube-scout admin add-department --alias {alias} ... ' manually."
        )
    default_display = legacy_row.get("channel_name") or alias
    raw_display = prompt_callable(
        f"[{alias}] display_name (default: {default_display!r}): "
    ).strip()
    display_name = raw_display or default_display
    if not display_name:
        raise RegistryMigrationError(
            f"display_name is required for alias {alias!r}; aborting migration."
        )
    raw_env = prompt_callable(
        f"[{alias}] secret_env_var (e.g. TUBE_SCOUT_{alias.upper()}_CLIENT_SECRET): "
    ).strip()
    if not raw_env:
        raise RegistryMigrationError(
            f"secret_env_var is required for alias {alias!r}; aborting migration."
        )
    return display_name, raw_env


def migrate_legacy_to_departments(
    *,
    legacy_path: Path,
    target_path: Path,
    prompt_callable: Callable[[str], str] | None = _prompt,
) -> dict[str, DepartmentEntry]:
    """Merge legacy ``channels.json`` rows into ``departments.json``.

    Idempotent on the alias key: rows that already exist in the target
    registry are left alone (the ``legacy_channels_json_migrated_at``
    stamp is only written on first migration of a row).

    Args:
        legacy_path: Path to the legacy ``channels.json``.
        target_path: Path to the spec 020 ``departments.json``.
        prompt_callable: ``input``-compatible callable for missing
            fields. Pass ``None`` to signal "no TTY available" and
            trigger the actionable :class:`RegistryMigrationError`.

    Returns:
        The post-merge ``{alias: DepartmentEntry}`` mapping (the same
        shape :func:`tube_scout.services.registry_writer.read_registry`
        produces).

    Raises:
        RegistryMigrationError: When the legacy file is malformed, the
            environment is non-interactive but legacy rows need
            enrichment, or the operator declines required values.
    """
    legacy_rows = _load_legacy_rows(legacy_path)
    target_rows = read_registry(target_path)

    now = datetime.now(UTC)
    new_rows_added = False
    for alias, legacy_row in legacy_rows.items():
        if alias in target_rows:
            # Idempotent: the row is already migrated. Skip without
            # re-prompting so re-running migration is a safe no-op.
            continue
        legacy_channel_id = legacy_row.get("channel_id")
        if (
            not isinstance(legacy_channel_id, str)
            or not legacy_channel_id.startswith("UC")
        ):
            raise RegistryMigrationError(
                f"channels.json row {alias!r} is missing a valid channel_id; "
                "fix the legacy file before re-running migration."
            )
        display_name, secret_env_var = _gather_missing_fields(
            alias, legacy_row, prompt_callable
        )
        entry = DepartmentEntry(
            alias=alias,
            display_name=display_name,
            channel_id=legacy_channel_id,
            secret_env_var=secret_env_var,
            created_at=now,
            updated_at=now,
            legacy_channels_json_migrated_at=now,
        )
        target_rows[alias] = entry
        new_rows_added = True

    if new_rows_added:
        write_registry(target_rows, target_path)
    return target_rows


def maybe_auto_migrate(
    *,
    tokens_dir: Path,
    target_path: Path,
) -> None:
    """Handle ``channels.json`` per the spec 024 detection-only contract.

    Spec 024 FR-031 (0.7.0 cutover): the authoritative registry is
    ``departments.json`` (spec 020 single source of truth). The legacy
    ``channels.json`` only triggers the prompt-driven migration when
    no ``departments.json`` exists yet (ancient install upgrade path).
    When BOTH files coexist the operator sees a one-line stderr
    informational message and ``departments.json`` is the only file
    consulted — the legacy migrator no longer prompts and no longer
    risks crashing in non-TTY CI.

    Args:
        tokens_dir: Directory housing ``channels.json`` (spec 009 tokens dir).
        target_path: Path to the spec 020 ``departments.json``.

    Raises:
        RegistryMigrationError: Only on the legacy upgrade path when
            the legacy file is malformed or required values cannot be
            gathered (preserved from spec 020).
    """
    legacy = detect_legacy_channels_json(tokens_dir)
    if legacy is None:
        return
    if target_path.exists():
        # Spec 024 FR-031: ``departments.json`` is authoritative.
        # Emit an operator-facing informational message naming both
        # files so the operator knows the legacy file is safe to
        # delete, then short-circuit without re-prompting.
        sys.stderr.write(
            "channels.json 은 0.7.0 부터 사용 안 함 — "
            "departments.json 으로 마이그레이션 완료. "
            "옛 파일 안전하게 제거 가능.\n"
        )
        return
    prompt: Callable[[str], str] | None = _prompt if _is_interactive() else None
    migrate_legacy_to_departments(
        legacy_path=legacy, target_path=target_path, prompt_callable=prompt
    )
