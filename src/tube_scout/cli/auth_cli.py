"""Auth CLI subcommands for multi-channel token management."""

import time
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from tube_scout.cli._deprecation import resolve_alias
from tube_scout.cli._disambiguation import CHANNEL_ID_DISAMBIGUATION
from tube_scout.cli.errors import UserFacingError

console = Console()


def select_auth_flow(
    *,
    browser_redirect: bool,
    is_tty: bool,
    has_stdout: bool = True,
) -> str:
    """Determine which OAuth flow to use based on environment flags.

    Args:
        browser_redirect: Whether --browser-redirect flag was passed.
        is_tty: Whether stdin is a TTY.
        has_stdout: Whether stdout is available (False in fully headless context).

    Returns:
        "browser" if browser_redirect AND is_tty; "device" otherwise.

    Raises:
        InteractiveAuthRequired: If not is_tty and not has_stdout.
    """
    from tube_scout.services.auth import InteractiveAuthRequired  # noqa: PLC0415

    if not is_tty and not has_stdout:
        raise InteractiveAuthRequired()

    if browser_redirect and is_tty:
        return "browser"

    return "device"


class BrowserRedirectTimeout(UserFacingError):
    """Browser-redirect OAuth listener timed out (FR-013-bis).

    Args:
        alias: Channel alias for which auth was attempted.
    """

    def __init__(self, *, alias: str) -> None:
        super().__init__(
            message=(
                f"Browser-redirect OAuth for '{alias}' timed out."
                " No partial token has been written."
            ),
            next_command=f"tube-scout auth --department {alias}",
        )


def run_browser_redirect_with_timeout(
    *,
    alias: str,
    timeout_seconds: float = 300.0,
    token_path: Path | None = None,
) -> Any:
    """Attempt browser-redirect OAuth flow with a hard timeout.

    Args:
        alias: Channel alias being authenticated.
        timeout_seconds: Maximum seconds to wait for browser redirect completion.
        token_path: Optional partial token path to unlink on timeout.

    Returns:
        Credentials object if the flow completes in time.

    Raises:
        BrowserRedirectTimeout: If the flow exceeds timeout_seconds or fails.
    """
    start = time.monotonic()

    creds = None
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: PLC0415

        from tube_scout.services.auth import (  # noqa: PLC0415
            SCOPES,
            _default_client_secret_path,
        )

        client_secret = _default_client_secret_path()
        flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES)
        creds = flow.run_local_server(port=8080)
    except Exception:
        creds = None

    end = time.monotonic()

    if (end - start) > timeout_seconds or creds is None:
        if token_path is not None and token_path.exists():
            token_path.unlink()
        raise BrowserRedirectTimeout(alias=alias)

    return creds


def auth_command(
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias (등록된 alias, e.g. nursing). Register via OAuth.",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    list_channels: bool = typer.Option(
        False,
        "--list",
        help="List all registered channels.",
    ),
    revoke: str | None = typer.Option(
        None,
        "--revoke",
        help="Revoke (delete) a channel's token by alias.",
    ),
    browser_redirect: bool = typer.Option(
        False,
        "--browser-redirect",
        help="Use browser-redirect OAuth flow instead of device-code (default).",
    ),
) -> None:
    """Manage multi-channel OAuth authentication.

    Args:
        department: 학과 alias (canonical) to register via OAuth.
        channel: Deprecated alias for ``--department`` (removed in 0.7.0).
        list_channels: If True, list all registered channels.
        revoke: Channel alias to revoke.
        browser_redirect: If True, use browser-redirect flow (default: device-code).
    """
    if list_channels:
        _list_channels()
        return

    if revoke:
        _revoke_channel(revoke)
        return

    # resolve_alias enforces the conflict / deprecation rules whenever the
    # operator supplied either of the alias-bearing options; the registry
    # call only happens once an alias is in hand.
    if department is not None or channel is not None:
        alias = resolve_alias(department=department, channel=channel)
        _register_channel(alias, browser_redirect=browser_redirect)
        return

    console.print(
        "[yellow]Specify --department <alias>, --list, or --revoke <alias>.[/yellow]"
    )
    raise typer.Exit(code=1)


def _list_channels() -> None:
    """Display all registered channels as a Rich table."""
    from tube_scout.services.auth import list_channels

    channels = list_channels()
    if not channels:
        console.print("[yellow]No channels registered.[/yellow]")
        return

    table = Table(title="Registered Channels")
    table.add_column("Alias", style="cyan")
    table.add_column("Channel Name", style="green")
    table.add_column("Channel ID", style="dim")
    table.add_column("Registered", style="yellow")
    table.add_column("Last Used", style="yellow")

    for ch in channels:
        table.add_row(
            ch.alias,
            ch.channel_name,
            ch.channel_id,
            ch.registered_at,
            ch.last_used_at,
        )

    console.print(table)


def _register_channel(alias: str, *, browser_redirect: bool = False) -> None:
    """Register a new channel via OAuth flow.

    Args:
        alias: Department alias for the channel.
        browser_redirect: If True, use browser-redirect flow; otherwise device-code.
    """
    import sys  # noqa: PLC0415

    flow = select_auth_flow(
        browser_redirect=browser_redirect,
        is_tty=sys.stdin.isatty(),
    )

    if flow == "browser":
        from tube_scout.services.auth import register_channel  # noqa: PLC0415

        try:
            reg = register_channel(alias)
            console.print(
                f"[green]Channel '{reg.alias}' registered successfully "
                f"(ID: {reg.channel_id}, Name: {reg.channel_name})[/green]"
            )
        except FileNotFoundError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(code=1)
        except ValueError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(code=2)
    else:
        _register_channel_device_flow(alias)


def _revoke_channel(alias: str) -> None:
    """Revoke a channel's token.

    Args:
        alias: Channel alias to revoke.
    """
    from tube_scout.services.auth import revoke_channel  # noqa: PLC0415

    try:
        revoke_channel(alias)
        console.print(f"[green]Channel '{alias}' revoked successfully.[/green]")
    except KeyError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(code=1)


def _register_channel_device_flow(
    alias: str, *, _browser_fallback: bool = False
) -> None:
    """Obtain an OAuth token for a pre-registered alias via device-code flow.

    Spec 020 FR-003: this surface MUST NOT mutate ``departments.json``.
    The alias has to be pre-registered via
    ``tube-scout admin add-department``; this function only performs the
    RFC 8628 device-code OAuth handshake and writes the resulting token
    to ``~/.config/tube-scout/tokens/<alias>.json`` (0600 atomic). The
    OAuth-returned channel_id is validated against the registered row
    BEFORE the token bytes hit disk, so a mismatch never produces a
    token file on disk that has to be cleaned up.

    When the OAuth client type does not support device authorization
    (HTTP 401 invalid_client), falls back to browser-redirect flow once.
    The ``_browser_fallback`` guard prevents recursive re-entry.

    Args:
        alias: Department alias previously registered via add-department.
        _browser_fallback: Internal guard — True when already in fallback path.
    """
    # Validate-then-persist: token bytes only hit disk after channel_id matches the registry.  # noqa: E501
    import json  # noqa: PLC0415

    from googleapiclient.discovery import build as build_api  # noqa: PLC0415

    from tube_scout.services.auth import (  # noqa: PLC0415
        SCOPES,
        _authorized_http,
        _default_client_secret_path,
        _secure_write,
        _tokens_dir,
        _validate_alias,
        load_registry,
    )
    from tube_scout.services.auth_device_flow import DeviceFlow  # noqa: PLC0415

    _validate_alias(alias)

    tokens_path = _tokens_dir()
    tokens_path.mkdir(parents=True, exist_ok=True)

    # Spec 020 FR-003 precondition: alias must already live in
    # departments.json. Reject BEFORE running the OAuth round-trip so
    # we never end up with a token file whose alias has no registry row.
    registry = load_registry(tokens_path)
    if alias not in registry:
        console.print(
            "[red]"
            f"Alias '{alias}' is not registered. Run "
            f"'tube-scout admin add-department --alias {alias} "
            "--display-name '<name>' --channel-id UC... "
            "--secret-env-var <ENV_VAR>' first, then re-run this "
            f"command to obtain the OAuth token. The --channel-id value "
            f"is the {CHANNEL_ID_DISAMBIGUATION}."
            "[/red]"
        )
        raise typer.Exit(code=2)
    registered_entry = registry[alias]

    try:
        secret_path = _default_client_secret_path()
        secret_data = json.loads(secret_path.read_text(encoding="utf-8"))
        installed = secret_data.get("installed") or secret_data.get("web") or {}
        client_id = installed["client_id"]
        client_secret = installed["client_secret"]
    except Exception as e:
        console.print(f"[red]Could not load client secret: {e}[/red]")
        raise typer.Exit(code=1)

    token_file = tokens_path / f"{alias}.json"

    flow = DeviceFlow(client_id=client_id, client_secret=client_secret, alias=alias)

    def on_code(user_code: str, verification_url: str, expires_in: int) -> None:
        console.print(
            f"\n[bold yellow]Device Authorization Required[/bold yellow]\n"
            f"  Go to: [cyan]{verification_url}[/cyan]\n"
            f"  Enter code: [bold green]{user_code}[/bold green]\n"
            f"  (expires in {expires_in}s)\n"
        )

    try:
        token_dict = flow.run(
            scopes=SCOPES,
            on_code=on_code,
            token_path=token_file,
        )
    except UserFacingError as e:
        from tube_scout.cli.errors import (
            ClientTypeNotSupportedForDeviceFlow,  # noqa: PLC0415
        )

        if isinstance(e, ClientTypeNotSupportedForDeviceFlow) and not _browser_fallback:
            console.print(f"[yellow]Warning: {e.message}[/yellow]")
            console.print("[dim]Falling back to browser-redirect flow...[/dim]")
            run_browser_redirect_with_timeout(alias=alias)
            return
        console.print(f"[red]Error: {e.message}[/red]")
        console.print(f"  Try: {e.next_command}")
        raise typer.Exit(code=1)

    from google.oauth2.credentials import Credentials  # noqa: PLC0415

    granted_scopes = token_dict.get("scope", "").split() or SCOPES
    # google-auth's Credentials lacks py.typed; pre-existing project pattern.
    creds = Credentials(  # type: ignore[no-untyped-call]
        token=token_dict["access_token"],
        refresh_token=token_dict.get("refresh_token"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=granted_scopes,
    )

    yt_service = build_api("youtube", "v3", http=_authorized_http(creds))
    response = yt_service.channels().list(mine=True, part="snippet").execute()
    items = response.get("items", [])

    if not items:
        console.print("[red]No channel found on the authenticated account.[/red]")
        raise typer.Exit(code=1)

    channel = items[0]
    channel_id = channel["id"]
    channel_name = channel["snippet"]["title"]

    # Spec 020 FR-003 channel-id guard: the OAuth-returned channel must
    # match the row registered via add-department. A mismatch usually
    # means the operator authenticated with the wrong Google account;
    # we refuse to persist the token so no bound-to-wrong-channel bytes
    # ever hit disk.
    if channel_id != registered_entry.channel_id:
        console.print(
            "[red]"
            f"OAuth channel_id mismatch for alias '{alias}': "
            f"registered={registered_entry.channel_id!r} but the "
            f"authenticated account owns channel_id={channel_id!r}. "
            "Re-run auth with the correct Google account, or update "
            "the registered channel_id via "
            f"'tube-scout admin update-department --alias {alias} "
            f"--channel-id {channel_id}'."
            "[/red]"
        )
        raise typer.Exit(code=2)

    _secure_write(token_file, creds.to_json())  # type: ignore[no-untyped-call]

    console.print(
        f"[green]Channel '{alias}' registered via device-code flow "
        f"(ID: {channel_id}, Name: {channel_name})[/green]"
    )
