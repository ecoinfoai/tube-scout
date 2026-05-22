"""OAuth2 authentication for YouTube Analytics API.

Supports both single-channel (legacy) and multi-channel token management.
"""

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httplib2
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from tube_scout.cli._disambiguation import CHANNEL_ID_DISAMBIGUATION
from tube_scout.models.config import DEFAULT_API_TIMEOUT_SECONDS, ChannelRegistration

SCOPES = [
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
REQUIRED_SCOPES = frozenset(SCOPES)
TOKEN_FILE = "token.json"

_ALIAS_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}$")


def _validate_alias(alias: str) -> None:
    """Raise UserFacingError if alias is unsafe for use as a filesystem path component.

    Allowed charset: ASCII alphanumeric, hyphens, underscores; 1–32 chars;
    must not start with a hyphen or dot. Rejects path-traversal sequences,
    null bytes, non-ASCII, and leading special characters.

    Args:
        alias: The channel alias string to validate.

    Raises:
        UserFacingError: If alias contains unsafe characters or fails length check.
    """
    from tube_scout.cli.errors import UserFacingError

    if not alias or not _ALIAS_RE.match(alias):
        raise UserFacingError(
            message=(
                f"Invalid channel alias {alias!r}. "
                "Aliases must be 1–32 ASCII characters: letters, digits, "
                "hyphens, underscores; must not start with a hyphen."
            ),
            next_command="tube-scout auth --department <safe-alias>",
        )


class ScopeReauthRequired(Exception):
    """Stored token lacks one or more required OAuth scopes (FR-IDEA6-005).

    Raised when ``_verify_scopes`` finds the credentials missing any
    member of :data:`REQUIRED_SCOPES`. Carries an actionable
    ``next_command`` so the CLI can render it via ``cli.errors.render_error``.
    """

    def __init__(self, alias: str, missing: list[str]) -> None:
        self.alias = alias
        self.missing = missing
        self.message = (
            f"Stored token for '{alias}' is missing required scope(s): "
            + ", ".join(missing)
        )
        self.next_command = (
            f"tube-scout auth --revoke {alias} && tube-scout auth --department {alias}"
        )
        super().__init__(self.message)


class InteractiveAuthRequired(Exception):
    """OAuth flow needs a TTY but stdin is not interactive (NFR-IDEA6-003 / B7).

    Raised by :func:`authenticate` and :func:`register_channel` before
    they would otherwise call ``flow.run_local_server`` and silently
    block forever in a headless / systemd context.
    """

    def __init__(self, alias: str = "default") -> None:
        self.alias = alias
        self.message = f"OAuth flow requires a TTY for channel '{alias}'."
        self.next_command = f"ssh to host and run tube-scout auth --department {alias}"
        super().__init__(self.message)


def has_required_scopes(creds: Credentials) -> bool:
    """Return True iff ``creds`` carries every scope in REQUIRED_SCOPES.

    Treats both ``creds.scopes`` and the optional ``granted_scopes``
    attribute as authoritative; the union must cover REQUIRED_SCOPES.
    """
    if creds is None:
        return False
    granted: set[str] = set()
    for attr in ("scopes", "granted_scopes"):
        value = getattr(creds, attr, None)
        if value:
            granted.update(value)
    return REQUIRED_SCOPES.issubset(granted)


def _verify_scopes(creds: Credentials, alias: str = "default") -> None:
    """Raise :class:`ScopeReauthRequired` if any required scope is missing."""
    if not has_required_scopes(creds):
        granted: set[str] = set()
        for attr in ("scopes", "granted_scopes"):
            value = getattr(creds, attr, None)
            if value:
                granted.update(value)
        missing = sorted(REQUIRED_SCOPES - granted)
        raise ScopeReauthRequired(alias=alias, missing=missing)


def _require_tty(alias: str = "default") -> None:
    """Raise :class:`InteractiveAuthRequired` if stdin is not a TTY."""
    import sys

    if not sys.stdin.isatty():
        raise InteractiveAuthRequired(alias=alias)


def _secure_write(path: Path, content: str) -> None:
    """Write content to file atomically with 0o600 permissions.

    Args:
        path: Target file path.
        content: String content to write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp", prefix=".token_")
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp_path, 0o600)
        os.rename(tmp_path, path)
    except Exception:
        os.unlink(tmp_path)
        raise


def _default_client_secret_path() -> Path:
    """Return path to client secret JSON.

    idea6 ADR-IDEA6-004 (D-4 fix): delegates to
    ``services.secret_loader.resolve_client_secret_path`` which now
    accepts both ``TUBE_SCOUT_CLIENT_SECRET`` (path) and
    ``TUBE_SCOUT_CLIENT_SECRET_B64`` (base64-encoded JSON, decoded to a
    0o600 tmpfile). The thin wrapper preserves the historical
    public name so existing callers keep working.

    Returns:
        Path to the client secret JSON file (real or tmpfs).

    Raises:
        SecretConfigError: A :class:`UserFacingError` sub-class — kept
            distinct from :class:`ValueError` to enable centralised
            actionable rendering at the CLI boundary.
    """
    from tube_scout.services.secret_loader import resolve_client_secret_path

    return resolve_client_secret_path()


def _token_path() -> Path:
    """Return path to cached OAuth token."""
    config_dir = Path.home() / ".config" / "tube-scout"
    config_dir.mkdir(parents=True, exist_ok=True)
    return config_dir / TOKEN_FILE


def _tokens_dir() -> Path:
    """Return the tokens directory path.

    Returns:
        Path to tokens directory. Uses TUBE_SCOUT_TOKENS_DIR env var
        if set, otherwise ~/.config/tube-scout/tokens/.
    """
    env_dir = os.environ.get("TUBE_SCOUT_TOKENS_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".config" / "tube-scout" / "tokens"


# ─── Legacy single-channel auth ───


def authenticate() -> Credentials:
    """Authenticate via OAuth2 and return credentials.

    Returns:
        Authenticated Google OAuth2 credentials.

    Raises:
        FileNotFoundError: If client secret file is not found.
    """
    token_path = _token_path()
    creds: Credentials | None = None

    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if creds and creds.valid:
        _verify_scopes(creds, alias="default")
        return creds

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        # idea6 NFR-IDEA6-003 §"Headless guard" (B7): refuse to call
        # flow.run_local_server when stdin is not a TTY (e.g. systemd
        # context) because it would silently block on a port no one is
        # connecting to.
        _require_tty(alias="default")
        client_secret = _default_client_secret_path()
        flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES)
        creds = flow.run_local_server(port=8080)

    _verify_scopes(creds, alias="default")
    _secure_write(token_path, creds.to_json())
    return creds


def _authorized_http(creds: Credentials) -> AuthorizedHttp:
    """Create an AuthorizedHttp transport with default timeout.

    Args:
        creds: Authenticated Google OAuth2 credentials.

    Returns:
        AuthorizedHttp with timeout configured.
    """
    http = httplib2.Http(timeout=DEFAULT_API_TIMEOUT_SECONDS)
    return AuthorizedHttp(creds, http=http)


def build_data_client(alias: str) -> Any:
    """Build and return an authenticated YouTube Data API client.

    Spec-009 T032 follow-up: parallel to ``build_analytics_client(alias)``
    and ``build_reporting_client(alias)`` so every CLI subcommand can
    obtain a per-alias YouTube Data API client through a single helper
    instead of re-inlining the ``authenticate_channel`` + ``build``
    pattern at every call site.

    Args:
        alias: Channel alias to authenticate (routed via authenticate_channel).

    Returns:
        YouTube Data API v3 client resource (OAuth-authorized; can access
        unlisted videos and the calling user's caption tracks).

    Raises:
        UserFacingError: If alias is invalid or not registered.
    """
    _validate_alias(alias)
    creds = authenticate_channel(alias)
    return build("youtube", "v3", credentials=creds)


def build_analytics_client(alias: str) -> Any:
    """Build and return an authenticated YouTube Analytics API client.

    Args:
        alias: Channel alias to authenticate (routed via authenticate_channel).

    Returns:
        YouTube Analytics API client resource.

    Raises:
        UserFacingError: If alias is invalid or not registered.
    """
    _validate_alias(alias)
    creds = authenticate_channel(alias)
    return build("youtubeAnalytics", "v2", http=_authorized_http(creds))


def build_reporting_client(alias: str) -> Any:
    """Build and return an authenticated YouTube Reporting API client.

    Args:
        alias: Channel alias to authenticate (routed via authenticate_channel).

    Returns:
        YouTube Reporting API v1 client resource.

    Raises:
        UserFacingError: If alias is invalid or not registered.
    """
    _validate_alias(alias)
    creds = authenticate_channel(alias)
    return build("youtubereporting", "v1", http=_authorized_http(creds))


# ─── Multi-channel registry management ───


def _adapt_department_to_channel_registration(
    entry: Any,  # DepartmentEntry — imported lazily to keep test-time isolation
    tokens_path: Path,
) -> ChannelRegistration:
    """Adapt a spec 020 :class:`DepartmentEntry` to the legacy registration shape.

    The spec 020 model carries fewer fields than :class:`ChannelRegistration`
    (no ``channel_name`` or ``token_path``) — we synthesise them from
    ``display_name`` and ``alias`` so every existing caller keeps working
    without each one rewriting its access pattern.

    Args:
        entry: A :class:`tube_scout.models.department.DepartmentEntry`.
        tokens_path: Tokens directory used to materialise ``token_path``.

    Returns:
        The adapted :class:`ChannelRegistration`.
    """
    return ChannelRegistration(
        alias=entry.alias,
        channel_id=entry.channel_id,
        channel_name=entry.display_name,
        registered_at=entry.created_at.isoformat(),
        last_used_at=entry.updated_at.isoformat(),
        token_path=str(tokens_path / f"{entry.alias}.json"),
    )


def load_registry(tokens_path: Path | None = None) -> dict[str, ChannelRegistration]:
    """Load channel registry from ``departments.json`` (spec 020 authority).

    Per spec 020 FR-001/FR-004:

    - Single source of truth is ``~/.config/tube-scout/departments.json``
      (resolved via :func:`registry_writer.get_registry_path`).
    - When the legacy ``channels.json`` is present and the spec 020
      file is empty, an auto-migration runs once (FR-004). The legacy
      file is preserved untouched for rollback safety.
    - Downstream consumers keep their existing
      ``dict[str, ChannelRegistration]`` view via an in-memory adapter;
      no caller has to learn the new schema in lockstep.

    Args:
        tokens_path: Path to tokens directory. Defaults to ``_tokens_dir()``.
            Used to synthesise per-alias ``token_path`` on the returned
            ``ChannelRegistration`` rows.

    Returns:
        Dictionary mapping alias to :class:`ChannelRegistration`.

    Raises:
        ValueError: If ``departments.json`` is present but malformed.
        ValidationError: If a row fails :class:`DepartmentEntry` validation.
    """
    from tube_scout.services import registry_legacy_migration, registry_writer

    tokens_path = tokens_path or _tokens_dir()
    tokens_path.mkdir(parents=True, exist_ok=True)

    registry_path = registry_writer.get_registry_path()
    legacy_path = registry_legacy_migration.detect_legacy_channels_json(tokens_path)
    target_rows = registry_writer.read_registry(registry_path)

    # FR-004: trigger one-shot migration only when there is legacy data
    # to merge AND it has not already been migrated. The migrator is
    # itself idempotent on the alias key, so a redundant call is safe.
    if legacy_path is not None:
        legacy_aliases = set(json.loads(legacy_path.read_text(encoding="utf-8")).keys())
        if legacy_aliases - set(target_rows):
            registry_legacy_migration.maybe_auto_migrate(
                tokens_dir=tokens_path, target_path=registry_path
            )
            target_rows = registry_writer.read_registry(registry_path)

    return {
        alias: _adapt_department_to_channel_registration(entry, tokens_path)
        for alias, entry in target_rows.items()
    }


def save_registry(
    tokens_path: Path | None,
    registry: dict[str, ChannelRegistration],
) -> None:
    """Save channel registry — spec 020 thin compatibility shim.

    Spec 020 makes ``departments.json`` the single authority; the
    operator manages it via ``tube-scout admin add-department`` /
    ``update-department`` / ``remove-department`` which write through
    :mod:`tube_scout.services.registry_writer` directly.

    This shim remains so the OAuth ``register_channel`` flow (which
    historically called ``save_registry`` after a successful login) can
    still operate, but it now upserts each :class:`ChannelRegistration`
    into the spec 020 ``departments.json`` rather than the legacy
    ``channels.json``. ``ChannelRegistration`` lacks a ``secret_env_var``,
    so we synthesise a conventional ``TUBE_SCOUT_<ALIAS>_CLIENT_SECRET``
    placeholder; the operator should follow up with ``update-department``
    if the agenix variable uses a different name.

    Args:
        tokens_path: Path to tokens directory. Defaults to ``_tokens_dir()``.
        registry: Mapping alias → :class:`ChannelRegistration` (the
            in-memory view returned by :func:`load_registry`).
    """
    from tube_scout.models.department import DepartmentEntry
    from tube_scout.services import registry_writer

    tokens_path = tokens_path or _tokens_dir()
    tokens_path.mkdir(parents=True, exist_ok=True)

    target_path = registry_writer.get_registry_path()
    existing = registry_writer.read_registry(target_path)

    now = datetime.now(UTC)
    merged: dict[str, DepartmentEntry] = dict(existing)
    for alias, reg in registry.items():
        prev = existing.get(alias)
        # Preserve the original secret_env_var + created_at when the row
        # already exists; only refresh updated_at / display_name /
        # channel_id which the legacy flow may have changed.
        secret_env = (
            prev.secret_env_var
            if prev is not None
            else f"TUBE_SCOUT_{alias.upper().replace('-', '_')}_CLIENT_SECRET"
        )
        created_at = prev.created_at if prev is not None else now
        merged[alias] = DepartmentEntry(
            alias=alias,
            display_name=reg.channel_name,
            channel_id=reg.channel_id,
            secret_env_var=secret_env,
            created_at=created_at,
            updated_at=now,
            legacy_channels_json_migrated_at=(
                prev.legacy_channels_json_migrated_at if prev is not None else None
            ),
        )
    registry_writer.write_registry(merged, target_path)


def update_last_used(tokens_path: Path | None, alias: str) -> None:
    """Touch the last_used_at tracker for a channel (FR-003 spec 020 no-op).

    Historical behaviour: persist a fresh ``last_used_at`` timestamp to
    ``channels.json`` on every authenticated call. Spec 020 FR-003
    explicitly says the OAuth token-refresh path must *not* mutate the
    registry; the new :class:`DepartmentEntry` deliberately omits
    ``last_used_at`` for that reason.

    We keep the function name so call sites (and unit tests) don't have
    to be rewritten; it just validates the alias and confirms the row
    exists. Future telemetry needs would live in a separate file
    (``data/<dept>/auth_audit.log`` or similar) — not the authoritative
    registry.

    Args:
        tokens_path: Tokens directory (kept for the legacy signature).
        alias: Channel alias to validate.

    Raises:
        KeyError: When ``alias`` is not registered.
    """
    _validate_alias(alias)
    tokens_path = tokens_path or _tokens_dir()
    registry = load_registry(tokens_path)
    if alias not in registry:
        raise KeyError(f"Channel '{alias}' is not registered")
    # intentional-no-op (spec 020 FR-003): the spec 020 schema has no
    # last_used_at field; the historical write is suppressed so OAuth
    # refresh leaves departments.json byte-identical.


# ─── Multi-channel auth operations ───


def list_channels() -> list[ChannelRegistration]:
    """List all registered channels.

    Returns:
        List of ChannelRegistration objects.
    """
    registry = load_registry(_tokens_dir())
    return list(registry.values())


def authenticate_channel(alias: str) -> Credentials:
    """Authenticate using a stored per-channel token.

    Args:
        alias: Channel alias to authenticate.

    Returns:
        Authenticated Google OAuth2 credentials.

    Raises:
        KeyError: If alias is not registered.
        FileNotFoundError: If token file is missing.
        ValueError: If token is expired and has no refresh_token.
        UserFacingError: If legacy token migration lock cannot be acquired.
        google.auth.exceptions.RefreshError: If token refresh fails.
    """
    _validate_alias(alias)

    from tube_scout.services import auth_migration  # noqa: PLC0415

    auth_migration.run_once(config_dir=Path.home() / ".config" / "tube-scout")

    tokens_path = _tokens_dir()
    registry = load_registry(tokens_path)
    if alias not in registry:
        raise KeyError(
            f"Channel '{alias}' is not registered. "
            f"Run 'tube-scout auth --department {alias}' first."
        )

    reg = registry[alias]
    token_file = Path(reg.token_path)
    if not token_file.exists():
        raise FileNotFoundError(f"Token file not found for '{alias}': {reg.token_path}")

    creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)

    if creds.valid:
        _verify_scopes(creds, alias=alias)
        update_last_used(tokens_path, alias)
        return creds

    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        _verify_scopes(creds, alias=alias)
        _secure_write(token_file, creds.to_json())
        update_last_used(tokens_path, alias)
        return creds

    raise ValueError(
        f"Token for '{alias}' cannot be refreshed. "
        "Please re-authenticate with 'tube-scout auth --department "
        f"{alias}'."
    )


def register_channel(alias: str) -> ChannelRegistration:
    """Obtain an OAuth token for an already-registered channel alias.

    Spec 020 FR-003: ``tube-scout auth --department <alias>`` MUST NOT
    mutate ``departments.json``. The registry is the operator's
    responsibility — ``tube-scout admin add-department`` is the only
    surface that writes rows. This function therefore requires the
    alias to be pre-registered, drives the OAuth flow, persists the
    refreshed token to ``~/.config/tube-scout/tokens/<alias>.json``
    (0600 atomic), and returns a :class:`ChannelRegistration` view
    synthesised from the registry row + the freshly obtained token.

    The OAuth-returned ``channel_id`` is compared against the
    registered value BEFORE the token is persisted; a mismatch raises
    so an operator who authenticated with the wrong Google account
    never produces a token file on disk bound to the wrong channel.

    Args:
        alias: Department alias previously registered via
            ``tube-scout admin add-department --alias <alias> ...``.

    Returns:
        :class:`ChannelRegistration` view of the registered row.

    Raises:
        UserFacingError: When ``alias`` is not pre-registered, or the
            OAuth flow returns a channel_id that does not match the
            registered one.
        FileNotFoundError: If the client secret file is not found.
        ValueError: If no channel is found on the authenticated account.
        InteractiveAuthRequired: If stdin is not a TTY.
    """
    # Validate-then-persist: token bytes only hit disk after channel_id matches the registry.  # noqa: E501
    from tube_scout.cli.errors import UserFacingError  # noqa: PLC0415

    _validate_alias(alias)
    tokens_path = _tokens_dir()
    tokens_path.mkdir(parents=True, exist_ok=True)

    # Spec 020 FR-003 precondition: alias must already live in
    # departments.json. The operator pre-registers via the admin
    # command; this OAuth surface only refreshes tokens.
    registry = load_registry(tokens_path)
    if alias not in registry:
        raise UserFacingError(
            message=(
                f"Alias '{alias}' is not registered. Run "
                f"'tube-scout admin add-department --alias {alias} "
                "--display-name '<name>' --channel-id UC... "
                "--secret-env-var <ENV_VAR>' first, then re-run this "
                f"command to obtain the OAuth token. The --channel-id "
                f"value is the {CHANNEL_ID_DISAMBIGUATION}."
            ),
            next_command=(
                f"tube-scout admin add-department --alias {alias} ..."
            ),
        )

    # idea6 NFR-IDEA6-003 §"Headless guard" (B7): refuse the
    # interactive OAuth flow when stdin is not a TTY (systemd / CI).
    _require_tty(alias=alias)

    # Run OAuth flow
    client_secret = _default_client_secret_path()
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES)
    creds = flow.run_local_server(port=8080)
    _verify_scopes(creds, alias=alias)

    # Auto-detect channel ID
    yt_service = build("youtube", "v3", credentials=creds)
    response = yt_service.channels().list(mine=True, part="snippet").execute()
    items = response.get("items", [])

    if not items:
        raise ValueError(
            "No channel found on the authenticated account. "
            "Ensure the account owns a YouTube channel."
        )

    # Take first channel (multi-channel selection is for interactive use)
    channel = items[0]
    channel_id = channel["id"]

    # Spec 020 FR-003 channel-id guard: the OAuth-returned channel must
    # match the row registered via add-department. A mismatch usually
    # means the operator authenticated with the wrong Google account;
    # we refuse to persist the token so no bound-to-wrong-channel bytes
    # ever hit disk.
    registered_entry = registry[alias]
    if channel_id != registered_entry.channel_id:
        raise UserFacingError(
            message=(
                f"OAuth channel_id mismatch for alias '{alias}': "
                f"registered={registered_entry.channel_id!r} but the "
                f"authenticated account owns channel_id={channel_id!r}. "
                "Re-run auth with the correct Google account, or update "
                "the registered channel_id via "
                f"'tube-scout admin update-department --alias {alias} "
                f"--channel-id {channel_id}'."
            ),
            next_command=f"tube-scout auth --department {alias}",
        )

    # Save token file (atomic, 0600) — last side effect, only after
    # channel_id matched the registry row.
    token_file = tokens_path / f"{alias}.json"
    _secure_write(token_file, creds.to_json())

    # Synthesize a ChannelRegistration view from the registry row + the
    # now-fresh token. We deliberately do NOT write back to the registry
    # (FR-003): the registry already holds the canonical row.
    return ChannelRegistration(
        alias=alias,
        channel_id=registered_entry.channel_id,
        channel_name=registered_entry.channel_name,
        registered_at=registered_entry.registered_at,
        last_used_at=datetime.now(UTC).isoformat(),
        token_path=str(token_file),
    )


def revoke_channel(alias: str) -> None:
    """Revoke (delete) a channel's token and registry entry.

    Args:
        alias: Channel alias to revoke.

    Raises:
        KeyError: If alias is not registered.
    """
    from tube_scout.services import registry_writer

    _validate_alias(alias)
    tokens_path = _tokens_dir()
    registry = load_registry(tokens_path)
    if alias not in registry:
        raise KeyError(f"Channel '{alias}' is not registered. Nothing to revoke.")

    # Delete token file if it exists
    token_file = Path(registry[alias].token_path)
    if token_file.exists():
        token_file.unlink()

    # Remove from the spec 020 authoritative registry. ``save_registry``
    # is upsert-only by design, so we call the writer directly for the
    # destructive case.
    registry_writer.remove_entry(alias=alias)


# ─── Channel alias resolution (spec 009 FR-006) ───


def resolve_channel_alias(
    explicit: str | None,
    registry: dict[str, "ChannelRegistration"],
) -> str:
    """Resolve a channel alias from an explicit flag or the registry.

    Implements FR-006 auto-select / multi-alias guard:
    - explicit provided and valid → return it
    - explicit provided but not in registry → raise UserFacingError
    - explicit=None, registry empty → raise NoAliasRegistered
    - explicit=None, registry has 1 alias → auto-select, emit dim notice
    - explicit=None, registry has 2+ aliases → raise MultipleAliasesNoSelection

    Args:
        explicit: The alias passed via --department, or None if omitted.
        registry: Mapping of alias → ChannelRegistration (from load_registry).

    Returns:
        Resolved alias string.

    Raises:
        NoAliasRegistered: No aliases in registry and none given explicitly.
        MultipleAliasesNoSelection: Multiple aliases registered, none specified.
        UserFacingError: Explicit alias not found in registry.
    """
    from tube_scout.cli.errors import (
        MultipleAliasesNoSelection,
        NoAliasRegistered,
        UserFacingError,
    )

    if explicit is not None:
        if explicit not in registry:
            raise UserFacingError(
                message=(
                    f"Channel alias '{explicit}' is not registered."
                    f" Registered: {', '.join(registry) or '(none)'}."
                ),
                next_command=f"tube-scout auth --department {explicit}",
            )
        return explicit

    aliases = list(registry)
    if len(aliases) == 0:
        raise NoAliasRegistered()
    if len(aliases) == 1:
        from rich.console import Console

        Console(stderr=True).print(
            f"[dim]Auto-selected channel alias '{aliases[0]}'.[/dim]"
        )
        return aliases[0]

    raise MultipleAliasesNoSelection(aliases=aliases)
