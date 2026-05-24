"""Departments registry repository (T022).

Persists the operator-managed mapping of alias → display name + agenix env
names in ``departments.json`` under ``CONFIG_DIR``.

Persistence guarantees:
- **Atomic write**: writes a sibling ``.tmp`` file then ``os.replace()``
  (POSIX rename guarantee). A crash between tmp-write and rename leaves the
  original file intact (T007 ``test_atomic_write_no_partial_file_on_crash``).
- **mtime-based cache**: subsequent ``list_all()`` calls skip JSON parse when
  the file's mtime has not changed; an external rewrite (operator manually
  editing the file) is observed without a process restart (FR-025).
- **Pydantic validation**: each row goes through :class:`models.Department`
  so the alias / env-var regex rules are enforced at load and write.

Module-level ``os`` and ``json`` are imported as plain names so tests can
monkeypatch them (T007 atomic-write fixture replaces ``os.replace``).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from tube_scout.web.models import Department
from tube_scout.web.paths import get_config_dir

_FILENAME = "departments.json"


def _adapt_row(entry: dict[str, Any]) -> dict[str, Any]:
    """Adapt a ``departments.json`` row to the spec 008 ``Department`` shape.

    Spec 020 made ``tube_scout.models.department.DepartmentEntry``
    (``alias`` / ``display_name`` / ``channel_id`` / ``secret_env_var`` /
    ``created_at`` / ``updated_at`` / ``legacy_channels_json_migrated_at``)
    the authoritative shape of ``departments.json``, but this web repo
    still hydrates rows into the legacy spec 008 ``Department`` model
    (``alias`` / ``display_name`` / ``channel_id_env`` /
    ``client_secret_env`` / ``api_key_env`` / ``registered_at`` /
    ``last_used_at``). Without this adapter, every CLI-written row
    raises ``ValidationError('registered_at: Field required')`` on web
    load (spec 022 T024 F4).

    The mapping is intentionally lossy for fields the consumers do not
    read: web routes and templates only consume ``.alias`` and
    ``.display_name`` from ``Department``, so dropping
    ``channel_id`` / ``secret_env_var`` / ``updated_at`` /
    ``legacy_channels_json_migrated_at`` is invisible at runtime.

    Args:
        entry: A single row decoded from ``departments.json``. May be in
            either spec 008 shape (``registered_at`` present) or spec 020
            shape (``created_at`` present).

    Returns:
        A dict in spec 008 ``Department`` shape, ready for
        ``Department.model_validate(...)``. Spec 020 rows are mapped via
        ``created_at`` → ``registered_at`` with the spec-008-only env-var
        fields defaulted to ``None``; legacy spec 008 rows are returned
        unchanged (detected by ``registered_at`` key presence).

    Notes:
        Carry-over for spec 023: ``cli/admin.py:{570,574,589,596,858,894}``
        and ``cli/collect.py:2543`` still read ``.channel_id_env`` /
        ``.client_secret_env`` / ``.api_key_env``, which are ``None`` for
        spec 020 rows. Those call sites are stale since the spec 020
        cutover and need their own fix.

        Spec 024 T030: a row that carries BOTH ``registered_at`` (spec
        008) AND ``created_at`` (spec 020) is treated as the spec 008
        shape — the operator's web UI must keep seeing the owner
        department row instead of being silently dropped because the
        single-key heuristic mis-classified the hybrid shape.
    """
    if "registered_at" in entry:
        # Already in spec 008 shape (including hybrid rows that also
        # carry the spec 020 ``created_at`` field) — pass through
        # unchanged. Spec 024 T030.
        return entry
    return {
        "alias": entry.get("alias"),
        "display_name": entry.get("display_name"),
        "channel_id_env": None,
        "client_secret_env": None,
        "api_key_env": None,
        "registered_at": entry.get("created_at"),
        "last_used_at": None,
    }


class DuplicateAliasError(ValueError):
    """Raised when the operator attempts to add a duplicate alias."""


class DepartmentsRepo:
    """Read/write the ``departments.json`` registry.

    The instance maintains an in-memory cache keyed by file mtime; multiple
    repo instances are safe because each one re-checks the on-disk mtime
    before returning cached rows.
    """

    def __init__(self, path: Path | None = None) -> None:
        """Initialize the repository.

        Args:
            path: Override the JSON file location for tests. Defaults to
                ``${TUBE_SCOUT_TOKENS_DIR}/departments.json`` when the env var
                is set, otherwise ``${CONFIG_DIR}/departments.json``.
        """
        if path is not None:
            self._path = path
        else:
            tokens_dir = os.environ.get("TUBE_SCOUT_TOKENS_DIR")
            base = Path(tokens_dir) if tokens_dir else get_config_dir()
            self._path = base / _FILENAME
        self._cached_mtime_ns: int | None = None
        self._cached_rows: list[Department] | None = None

    @property
    def path(self) -> Path:
        """Return the absolute path to the registry file."""
        return self._path

    def list_all(self) -> list[Department]:
        """Return all registered departments (mtime-cached).

        Returns:
            Validated :class:`Department` rows. Empty list when the file
            does not yet exist.

        Raises:
            ValidationError: If the file is present but contains rows that
                fail Pydantic validation.
        """
        if not self._path.exists():
            self._cached_mtime_ns = None
            self._cached_rows = []
            return []
        current_mtime = self._path.stat().st_mtime_ns
        if self._cached_rows is not None and self._cached_mtime_ns == current_mtime:
            return list(self._cached_rows)
        rows = self._load_from_disk()
        self._cached_mtime_ns = current_mtime
        self._cached_rows = rows
        return list(rows)

    def find_by_alias(self, alias: str) -> Department | None:
        """Return the department with ``alias`` or None."""
        if not alias:
            raise ValueError("alias must be a non-empty string")
        for dept in self.list_all():
            if dept.alias == alias:
                return dept
        return None

    def add(self, payload: dict[str, Any]) -> Department:
        """Validate and persist a new department.

        Args:
            payload: Dict with the :class:`Department` field set.

        Returns:
            The validated :class:`Department` row.

        Raises:
            ValidationError: If the payload fails Pydantic validation.
            DuplicateAliasError: If a department with the same alias already
                exists.
        """
        candidate = Department.model_validate(payload)
        existing = self.list_all()
        if any(d.alias == candidate.alias for d in existing):
            raise DuplicateAliasError(
                f"department alias already registered: {candidate.alias}"
            )
        self._write_atomic([*existing, candidate])
        # Invalidate cache so the next read picks the new file mtime.
        self._cached_mtime_ns = None
        self._cached_rows = None
        return candidate

    def _load_from_disk(self) -> list[Department]:
        raw_text = self._path.read_text(encoding="utf-8")
        try:
            blob = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"departments.json is malformed JSON: {exc}") from exc
        # Support both legacy {"departments": [...]} and flat list formats.
        if isinstance(blob, dict) and "departments" in blob:
            entries = blob["departments"]
        elif isinstance(blob, list):
            entries = blob
        else:
            raise ValueError(
                "departments.json must be a list or an object with a 'departments' key"
            )
        rows = []
        for entry in entries:
            adapted = _adapt_row(entry)
            try:
                rows.append(Department.model_validate(adapted))
            except ValidationError:
                # Constitution II: do not silently drop invalid rows; surface to
                # caller so the operator sees the malformed entry immediately.
                raise
        return rows

    def _write_atomic(self, rows: list[Department]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"departments": [json.loads(d.model_dump_json()) for d in rows]}
        # tempfile.NamedTemporaryFile in the same directory so os.replace
        # is a POSIX same-filesystem atomic rename.
        fd, tmp_name = tempfile.mkstemp(
            prefix=".departments.", suffix=".json.tmp", dir=str(self._path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, str(self._path))
        except Exception:
            # Atomic-write contract: the tmp file must be cleaned up on any
            # failure path so the directory does not accumulate ``.tmp`` debris.
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                # intentional-skip: tmp may have been renamed before the failure
                pass
            raise
