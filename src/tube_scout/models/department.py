"""Department registry entry model (spec 020 E-1, FR-001..FR-004).

``DepartmentEntry`` is the row schema persisted in
``~/.config/tube-scout/departments.json`` — the single authoritative
registry that supersedes spec 003's ``channels.json`` and spec 008's
``Department`` (``src/tube_scout/web/models.py``) once Phase 6 lands the
repo cutover.

Constitution VI (Secrets): ``secret_env_var`` carries only the
*environment-variable name* that agenix injects at runtime; the actual
secret value is never persisted. Validators reject obvious "value
leakage" patterns (length > 64 chars, presence of ``=``) so a misuse
like ``--secret-env-var FOO=bar`` fails at registration rather than
silently embedding the secret in the JSON file.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

_SECRET_ENV_VAR_MAX_LEN = 64


class DepartmentEntry(BaseModel):
    """Single row in ``departments.json``.

    Mirrors data-model.md E-1. Per-field validation:

    - ``alias``: kebab-case slug 2-32 chars, starts with lowercase
      letter, ends with lowercase letter or digit, contains only
      ``[a-z0-9-]``. Unique across the registry (uniqueness enforced by
      the repository layer, not this model).
    - ``display_name``: non-empty UTF-8 string shown to operators.
    - ``channel_id``: YouTube canonical channel id ``UC`` + 22 base64url
      characters.
    - ``secret_env_var``: agenix environment-variable name. Must match
      ``^[A-Z][A-Z0-9_]+$`` and be at most 64 characters long. The
      ``field_validator`` below additionally rejects the substring
      ``=`` so an operator who accidentally writes
      ``--secret-env-var FOO=bar`` (i.e. the secret value rather than
      the env-var name) sees a clear error.
    - ``created_at`` / ``updated_at``: ISO 8601 datetimes recorded by
      the repository.
    - ``legacy_channels_json_migrated_at``: populated only for rows
      created by the one-shot ``channels.json`` → ``departments.json``
      migration in spec 020. New registrations leave it ``None``.
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    alias: str = Field(pattern=r"^[a-z][a-z0-9\-]{0,30}[a-z0-9]$")
    display_name: str = Field(min_length=1)
    channel_id: str = Field(pattern=r"^UC[A-Za-z0-9_\-]{22}$")
    secret_env_var: str = Field(pattern=r"^[A-Z][A-Z0-9_]+$")
    created_at: datetime
    updated_at: datetime
    legacy_channels_json_migrated_at: datetime | None = None

    @field_validator("secret_env_var")
    @classmethod
    def _secret_env_var_must_be_env_name_not_value(cls, v: str) -> str:
        """Reject obvious "secret value leaked into env-var name" patterns.

        The ``Field(pattern=...)`` already enforces uppercase-and-underscore
        composition; this validator adds the length cap and the explicit
        ``=`` check so a misuse like ``--secret-env-var FOO=bar`` fails
        with a self-describing error message rather than the cryptic
        regex mismatch from the Field-level rule.
        """
        if len(v) > _SECRET_ENV_VAR_MAX_LEN:
            raise ValueError(
                f"secret_env_var must be at most {_SECRET_ENV_VAR_MAX_LEN} "
                f"characters (got {len(v)}); did you paste the secret "
                "value instead of the env-var name?"
            )
        if "=" in v:
            raise ValueError(
                "secret_env_var must be an env-var name, not 'NAME=value'; "
                "remove the '=' and any value after it"
            )
        return v
