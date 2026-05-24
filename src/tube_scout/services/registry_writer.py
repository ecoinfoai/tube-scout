"""Atomic JSON persistence for the spec 020 ``departments.json`` registry.

Single authoritative module for read/write of
``~/.config/tube-scout/departments.json`` per spec 020 data-model.md E-1:

- File shape: ``{"departments": [<DepartmentEntry row>, ...]}``.
- Persistence guarantee: tempfile + ``fsync`` + ``os.replace`` so a
  crash between write and rename leaves the original byte-identical.
- Pydantic schema validation on every read; malformed rows raise rather
  than silently dropping (Constitution Principle II, Fail-Fast).
- Uniqueness invariants (alias unique; channel_id unique across rows)
  are enforced at write time so adversarial concurrent writes cannot
  produce a duplicate registry.

Module-level ``os`` and ``json`` are imported as plain names so tests
can monkeypatch them — specifically the atomic-write contract test
replaces ``os.replace`` with a synthetic exploder to verify
``departments.json`` survives a mid-write crash.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from tube_scout.models.department import DepartmentEntry

_REGISTRY_FILENAME = "departments.json"


class DuplicateAliasError(ValueError):
    """Raised when the operator attempts to add a duplicate alias."""


class DuplicateChannelIdError(ValueError):
    """Raised when a ``channel_id`` is already mapped to a different alias.

    Carries the conflicting alias so the CLI surface can render an
    actionable message naming the row the operator must resolve.
    """

    def __init__(self, channel_id: str, conflict_alias: str) -> None:
        self.channel_id = channel_id
        self.conflict_alias = conflict_alias
        super().__init__(
            f"channel_id {channel_id!r} is already registered to alias "
            f"{conflict_alias!r}"
        )


def get_registry_path() -> Path:
    """Resolve the canonical ``departments.json`` path for this environment.

    Honours the same env-var contract as the rest of the runtime
    (``TUBE_SCOUT_CONFIG_DIR`` overrides ``~/.config/tube-scout``)
    via :mod:`tube_scout.web.paths`. This keeps every spec 020 caller
    pointed at one location across tests and production.
    """
    from tube_scout.web.paths import get_config_dir

    return get_config_dir() / _REGISTRY_FILENAME


def read_registry(path: Path | None = None) -> dict[str, DepartmentEntry]:
    """Return the registry as ``{alias: DepartmentEntry}``.

    Returns an empty dict when the file does not exist (Constitution
    Principle II: this is a first-run condition, not an error). All
    other failure modes (malformed JSON, schema mismatch) propagate
    via ``ValueError`` / ``ValidationError`` so the operator sees the
    real problem rather than a silent empty registry.

    Args:
        path: Override the file location (tests inject ``tmp_path``).

    Returns:
        Mapping of alias to validated :class:`DepartmentEntry`.

    Raises:
        ValueError: When ``departments.json`` is present but malformed
            or contains a shape the parser does not recognise.
        ValidationError: When any row fails :class:`DepartmentEntry`
            field validation.
    """
    target = path or get_registry_path()
    if not target.exists():
        return {}
    raw = target.read_text(encoding="utf-8")
    try:
        blob = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"departments.json is malformed JSON: {exc}") from exc
    if isinstance(blob, dict) and "departments" in blob:
        entries = blob["departments"]
    elif isinstance(blob, list):
        entries = blob
    elif isinstance(blob, dict):
        # Legacy spec-003 ``channels.json`` shape (``{alias: row}``) —
        # we never want to *write* this here, but a fresh read of a
        # file that was rolled back manually should still surface a
        # clear error rather than silently treating it as "departments".
        raise ValueError(
            "departments.json must be a list or an object with a 'departments' key; "
            "got a plain mapping. Did you point CONFIG_DIR at a legacy channels.json?"
        )
    else:
        raise ValueError(
            "departments.json must be a list or an object with a 'departments' key"
        )

    result: dict[str, DepartmentEntry] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(
                f"departments.json: row {entry!r} is not a JSON object"
            )
        try:
            row = DepartmentEntry.model_validate(entry)
        except ValidationError:
            # Constitution II: do not silently drop; surface to caller.
            raise
        result[row.alias] = row
    return result


def write_registry(rows: dict[str, DepartmentEntry], path: Path | None = None) -> None:
    """Persist the registry atomically to ``departments.json``.

    Writes to a sibling temp file, ``fsync``s, then ``os.replace``s into
    place — a POSIX same-filesystem rename. A crash before the rename
    leaves the original file byte-identical (atomic-write contract test).

    Args:
        rows: Mapping of alias to :class:`DepartmentEntry`. Caller is
            responsible for invariant checks; this writer trusts its
            input. Use :func:`add_entry` for the higher-level
            uniqueness-enforcing surface.
        path: Override the file location (tests inject ``tmp_path``).

    Raises:
        OSError: On filesystem errors (disk full, permission denied
            on tmp dir, etc.) — propagates so the caller can surface
            an actionable message.
    """
    target = path or get_registry_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "departments": [json.loads(row.model_dump_json()) for row in rows.values()]
    }
    fd, tmp_name = tempfile.mkstemp(
        prefix=".departments.", suffix=".json.tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, str(target))
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            # intentional-skip: tmp may have been renamed before the failure
            pass
        raise


def add_entry(
    *,
    alias: str,
    display_name: str,
    channel_id: str,
    secret_env_var: str,
    legacy_channels_json_migrated_at: datetime | None = None,
    path: Path | None = None,
) -> DepartmentEntry:
    """Add a new department row, enforcing alias + channel_id uniqueness.

    Args:
        alias: Department alias (kebab-case slug).
        display_name: Operator-visible name.
        channel_id: YouTube ``UC...`` channel id.
        secret_env_var: agenix env-var *name* (never the value).
        legacy_channels_json_migrated_at: One-shot stamp for rows
            created by the spec 003 → spec 020 migration. Leave ``None``
            for new registrations.
        path: Override the file location (tests inject ``tmp_path``).

    Returns:
        The validated :class:`DepartmentEntry` just persisted.

    Raises:
        DuplicateAliasError: When ``alias`` already exists.
        DuplicateChannelIdError: When ``channel_id`` already maps to a
            different alias.
        ValidationError: When the inputs fail :class:`DepartmentEntry`
            schema validation (alias regex, channel_id regex,
            secret_env_var regex, etc.).
    """
    rows = read_registry(path)
    if alias in rows:
        raise DuplicateAliasError(
            f"Department '{alias}' is already registered. "
            f"Use 'tube-scout admin update-department --alias {alias}' "
            f"or 'remove-department' first."
        )
    for existing_alias, existing in rows.items():
        if existing.channel_id == channel_id:
            raise DuplicateChannelIdError(channel_id, existing_alias)
    now = datetime.now(UTC)
    entry = DepartmentEntry(
        alias=alias,
        display_name=display_name,
        channel_id=channel_id,
        secret_env_var=secret_env_var,
        created_at=now,
        updated_at=now,
        legacy_channels_json_migrated_at=legacy_channels_json_migrated_at,
    )
    rows[alias] = entry
    write_registry(rows, path)
    return entry


def update_entry(
    *,
    alias: str,
    display_name: str | None = None,
    secret_env_var: str | None = None,
    channel_id: str | None = None,
    path: Path | None = None,
) -> DepartmentEntry:
    """Partial-update a department row in place.

    Any ``None`` field is left untouched. ``updated_at`` is always
    refreshed; ``created_at`` and ``legacy_channels_json_migrated_at``
    are preserved.

    Args:
        alias: Target alias to mutate.
        display_name: New display name or ``None`` to keep.
        secret_env_var: New env-var name or ``None`` to keep.
        channel_id: New channel id or ``None`` to keep.
        path: Override the file location (tests).

    Returns:
        The updated :class:`DepartmentEntry`.

    Raises:
        KeyError: When ``alias`` is not present.
        DuplicateChannelIdError: When the new ``channel_id`` is already
            mapped to a different alias.
        ValidationError: When the merged row fails schema validation.
    """
    rows = read_registry(path)
    if alias not in rows:
        raise KeyError(f"Department '{alias}' is not registered")
    if channel_id is not None:
        for other_alias, other in rows.items():
            if other_alias != alias and other.channel_id == channel_id:
                raise DuplicateChannelIdError(channel_id, other_alias)
    current = rows[alias]
    merged = current.model_copy(
        update={
            "display_name": (
                display_name if display_name is not None else current.display_name
            ),
            "secret_env_var": (
                secret_env_var if secret_env_var is not None else current.secret_env_var
            ),
            "channel_id": channel_id if channel_id is not None else current.channel_id,
            "updated_at": datetime.now(UTC),
        }
    )
    # Re-run validation so a partial update with an invalid value
    # (e.g. ``secret_env_var`` containing ``=``) still fails fast.
    validated = DepartmentEntry.model_validate(merged.model_dump())
    rows[alias] = validated
    write_registry(rows, path)
    return validated


def remove_entry(*, alias: str, path: Path | None = None) -> DepartmentEntry:
    """Drop ``alias`` from the registry; return the deleted row.

    Note: token files at ``~/.config/tube-scout/tokens/<alias>.json``
    are intentionally *not* auto-deleted — the operator removes them
    explicitly after confirming no in-flight jobs depend on the alias.

    Args:
        alias: Target alias to delete.
        path: Override the file location (tests).

    Returns:
        The :class:`DepartmentEntry` that was just removed.

    Raises:
        KeyError: When ``alias`` is not present.
    """
    rows = read_registry(path)
    if alias not in rows:
        raise KeyError(f"Department '{alias}' is not registered")
    removed = rows.pop(alias)
    write_registry(rows, path)
    return removed
