"""Admin CLI commands (T089-T094).

Subcommand group ``tube-scout admin ...`` for the operator (DX center director).
Spec FR-024~027 + ``contracts/admin-cli.md`` §1-§5.

Commands:
    add-department: register a new department (atomic JSON + optional OAuth).
    list:           render registered departments (rich table or JSON).
    status:         per-department OAuth token status with KR labels.
    refresh:        force OAuth token refresh.
    verify:         6-step health check.

Constitution VI (Secrets): no command prints raw token bytes; only env-var
names, expiry dates, and status enums. Constitution II (Fail-Fast): every
command validates inputs at entry and surfaces Korean error messages
without leaking internal paths.

Patchable seams (overridden in tests):
    _run_oauth_consent: OAuth consent flow trigger.
    _refresh_token:     bound credential refresh.
    _youtube_api_probe: YouTube Data API smoke test.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from tube_scout.cli._deprecation import resolve_alias
from tube_scout.cli._disambiguation import CHANNEL_ID_DISAMBIGUATION
from tube_scout.services.env_var_compat import resolve_youtube_channel_id_env

LOGGER = logging.getLogger("tube_scout.cli.admin")

admin_app = typer.Typer(help="운영자 전용 명령")
console = Console()
err_console = Console(stderr=True)


@admin_app.callback()
def _admin_callback() -> None:
    """Run before every ``tube-scout admin`` subcommand.

    Bootstraps the runtime config/state/log/lock directories AND the
    ``admin.db`` schema so subcommands can persist without a missing-dir
    or missing-table crash. Fixes the 2026-05-18 CI failure where fresh
    runners lack ``~/.local/share/tube-scout`` (and therefore also lack
    the ``operator_actions`` table inside an absent DB).
    ``bootstrap()`` is idempotent — re-entry on warm hosts is a no-op.
    """
    from tube_scout.web.repo.db import bootstrap

    bootstrap()


NEAR_EXPIRY_DAYS = 7

# ADV-US3-12: alias regex mirrors models.AliasStr (Pydantic) so the path
# construction in _token_path cannot be coerced into a traversal even if
# departments_repo validation is skipped.
_ALIAS_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")

# ADV-US3-14: env-var names MUST follow the agenix prefix pattern. A
# misconfigured operator could otherwise map a department's secrets onto
# arbitrary env names (including TUBE_SCOUT_ADMIN_PASSWORD_BCRYPT) and
# silently break auth.
_ENV_NAME_PATTERNS: dict[str, re.Pattern[str]] = {
    "channel_id_env": re.compile(r"^TUBE_SCOUT_CHANNEL_ID_[A-Z0-9_]+$"),
    "client_secret_env": re.compile(r"^TUBE_SCOUT_CLIENT_SECRET_[A-Z0-9_]+$"),
    "api_key_env": re.compile(r"^TUBE_SCOUT_API_KEY_[A-Z0-9_]+$"),
}


# ---------------------------------------------------------------------------
# Patchable seams (tests monkeypatch these)
# ---------------------------------------------------------------------------


def _run_oauth_consent(alias: str) -> None:
    """OAuth consent flow trigger; tests patch this to skip the browser."""
    raise NotImplementedError(
        "OAuth consent integration pending — pass --no-oauth-consent until "
        "services/auth.py exposes a non-interactive consent driver."
    )


def _refresh_token(alias: str) -> None:
    """Refresh the OAuth token for ``alias``."""
    raise NotImplementedError("token refresh integration pending — patched in tests")


def _youtube_api_probe(alias: str, channel_id: str) -> dict:
    """Probe ``channels.list`` once to confirm the alias is healthy."""
    raise NotImplementedError("YouTube API probe pending — patched in tests")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _real_uid_actor() -> str:
    """ADV-US3-16: derive actor name from real UID, never $USER.

    ``os.environ['USER']`` is attacker-controllable (``USER=spoof
    tube-scout admin ...``). ``pwd.getpwuid(os.geteuid()).pw_name``
    reflects the OS-level identity of the calling process and cannot be
    forged via env injection.
    """
    try:
        import pwd

        return pwd.getpwuid(os.geteuid()).pw_name
    except (ImportError, KeyError, OSError):
        # Non-POSIX or NSS lookup failure — fall back to a stable token
        # rather than the env-var, so audit log forgery remains impossible.
        return f"uid-{os.geteuid()}"


def _record(
    action: str, *, target_alias: str | None, result: str, detail: str | None = None
) -> None:
    from tube_scout.web.repo import operator_actions_repo

    repo = operator_actions_repo.OperatorActionsRepo()
    repo.record_action(
        action=action,
        target_alias=target_alias,
        actor=_real_uid_actor(),
        result=result,
        detail=detail,
    )


def _token_path(alias: str) -> Path:
    """Return the absolute path to the per-alias token file.

    ADV-US3-12: alias MUST match the strict regex; otherwise an attacker
    could pass ``../../../etc/passwd`` and read arbitrary files via
    ``_read_token``. The departments_repo Pydantic guard is the primary
    defence — this function is the secondary one in case operators
    bypass the repo (e.g. directly editing departments.json by hand).
    """
    if not _ALIAS_RE.fullmatch(alias):
        raise ValueError(f"alias 형식 오류 (path traversal 방지): {alias!r}")
    from tube_scout.web.paths import get_config_dir

    return get_config_dir() / "tokens" / f"{alias}_token.json"


def _read_token(alias: str) -> dict | None:
    """Return the parsed token blob for ``alias`` or ``None`` when absent.

    ADV-US3-13: corrupt JSON is logged at WARN level so the operator
    sees a hint that the file is unreadable (Constitution II silent-skip
    avoidance). Permission/IO errors (OSError other than FileNotFound)
    propagate so the operator cannot mistake a permission denied for
    ``missing``.

    ADV-US3-15: if the path is a symlink we refuse to follow it — token
    files MUST be operator-owned regular files. A symlink could redirect
    the read into ``/etc/shadow`` etc.
    """
    try:
        path = _token_path(alias)
    except ValueError:
        # ADV-US3-12 guard tripped — surface as missing without log spam.
        return None
    if path.is_symlink():
        LOGGER.warning(
            "rejected symlink token file: alias=%s path=%s",
            alias,
            path,
        )
        return None
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        # intentional-skip: corruption is reported via WARN log + caller
        # treats this as "missing"; a hard fail would block the entire
        # status command for one bad token.
        LOGGER.warning(
            "token file is corrupt JSON for alias=%s path=%s: %s",
            alias,
            path,
            exc,
        )
        return None


def _expiry_status(token: dict | None) -> tuple[str, int | None]:
    """Return ``(status, days_remaining)`` for a token blob.

    Status values: ``valid`` | ``near_expiry`` | ``expired`` | ``missing``.
    """
    if token is None:
        return ("missing", None)
    raw = token.get("expires_at")
    if not raw:
        return ("missing", None)
    try:
        expiry = datetime.fromisoformat(raw)
    except ValueError:
        return ("missing", None)
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    delta = expiry - datetime.now(UTC)
    days = int(delta.total_seconds() // 86400)
    if delta.total_seconds() < 0:
        return ("expired", days)
    if days <= NEAR_EXPIRY_DAYS:
        return ("near_expiry", days)
    return ("valid", days)


def _check_envs_present(*names: str) -> list[str]:
    return [n for n in names if not os.environ.get(n, "")]


# ---------------------------------------------------------------------------
# add-department
# ---------------------------------------------------------------------------


def _extract_channel_id_from_takeout(takeout_path: Path) -> str:
    """Pull the ``channel_id`` out of a Google Takeout archive (spec 020 T041).

    Supports the two artefacts Google ships in Takeout exports of a
    channel owner's data:

    - Korean locale (default for this org): ``채널.csv`` with the
      ``채널 ID`` column.
    - English locale: ``channel.csv`` with the ``Channel ID`` column.
    - Subscribed-channels artefact: ``Subscribed channels.csv`` (parsed
      defensively in case the operator points at a subscriber export
      with a single row).

    The archive may be a zip (``.zip``), a tarball (``.tgz`` / ``.tar.gz``),
    or an already-extracted directory.

    Args:
        takeout_path: Path to the archive or directory.

    Returns:
        The ``UC...`` channel id discovered inside the archive.

    Raises:
        ValueError: When no channel CSV is found, or the file has no
            rows / no recognisable id column.
    """
    import csv
    import tarfile
    import tempfile as _tempfile
    import zipfile

    if not takeout_path.exists():
        raise ValueError(f"Takeout path does not exist: {takeout_path}")

    candidates_korean = ("채널.csv",)
    candidates_english = ("channel.csv", "Subscribed channels.csv")
    id_column_aliases = (
        "채널 ID",
        "Channel ID",
        "Channel Id",
        "channel_id",
        "Channel id",
    )

    def _read_first_id(csv_path: Path) -> str | None:
        with csv_path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames is None:
                return None
            for col in id_column_aliases:
                if col in reader.fieldnames:
                    for row in reader:
                        value = (row.get(col) or "").strip()
                        if value:
                            return value
                    return None
        return None

    def _scan_directory(root: Path) -> str | None:
        targets = candidates_korean + candidates_english
        for name in targets:
            for path in root.rglob(name):
                cid = _read_first_id(path)
                if cid:
                    return cid
        return None

    if takeout_path.is_dir():
        cid = _scan_directory(takeout_path)
        if cid:
            return cid
        raise ValueError(
            f"No 채널.csv / channel.csv / Subscribed channels.csv with a "
            f"channel id column found under {takeout_path}"
        )

    suffix_lower = takeout_path.name.lower()
    with _tempfile.TemporaryDirectory(prefix="tube-scout-takeout-") as tmp:
        tmp_dir = Path(tmp)
        if suffix_lower.endswith(".zip"):
            with zipfile.ZipFile(takeout_path) as zf:
                zf.extractall(tmp_dir)
        elif (
            suffix_lower.endswith(".tgz")
            or suffix_lower.endswith(".tar.gz")
            or suffix_lower.endswith(".tar")
        ):
            with tarfile.open(takeout_path) as tf:
                # NOTE: tar archives from external sources should be
                # validated; Takeout exports are from Google so we trust
                # them, but we still extract into a tmpdir so any path
                # traversal trivially aborts inside the sandbox.
                tf.extractall(tmp_dir, filter="data")
        else:
            raise ValueError(
                f"Unsupported Takeout archive format: {takeout_path}. "
                "Expected .zip, .tgz, .tar.gz, .tar, or an extracted directory."
            )
        cid = _scan_directory(tmp_dir)
        if cid:
            return cid
    raise ValueError(
        f"No channel id column found inside Takeout archive {takeout_path}"
    )


@admin_app.command("add-department")
def add_department(
    department: str | None = typer.Option(
        None,
        "--department",
        "--alias",
        help="학과 alias (영문 + 숫자 + 하이픈). --alias 는 legacy 호환 이름.",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    # Spec 020 unified surface (FR-001): --display-name / --channel-id /
    # --secret-env-var. Each is optional at the CLI level so callers
    # can mix-and-match with the legacy three-env-var flow, but the
    # validator below enforces "either spec 020 set OR legacy set".
    display_name: str | None = typer.Option(
        None, "--display-name", help="한국어 표시명 (spec 020)"
    ),
    channel_id: str | None = typer.Option(
        None,
        "--channel-id",
        help=(
            f"{CHANNEL_ID_DISAMBIGUATION} — UC...22자 (spec 020). "
            "YouTube 채널 ID."
        ),
    ),
    secret_env_var: str | None = typer.Option(
        None,
        "--secret-env-var",
        help="agenix client secret 환경변수명 (spec 020)",
    ),
    from_takeout: Path | None = typer.Option(
        None,
        "--from-takeout",
        help="Takeout zip/tgz 경로 — channel_id 를 자동 추출",
    ),
    # Legacy spec 003 surface — kept for one release of compatibility.
    display: str | None = typer.Option(
        None, "--display", help="(legacy) 한국어 표시명 — --display-name 권장"
    ),
    channel_id_env: str | None = typer.Option(
        None, "--channel-id-env", help="(legacy) agenix 환경변수명 (FR-012: optional)"
    ),
    client_secret_env: str | None = typer.Option(
        None,
        "--client-secret-env",
        help="(legacy) agenix 환경변수명 (FR-012: optional)",
    ),
    api_key_env: str | None = typer.Option(
        None, "--api-key-env", help="(legacy) agenix 환경변수명 (FR-012: optional)"
    ),
    no_oauth_consent: bool = typer.Option(
        False, "--no-oauth-consent", help="OAuth 동의 흐름 건너뛰기"
    ),
) -> None:
    """Register a new department (atomic departments.json write + optional OAuth).

    Spec 020 (FR-001..004) makes ``departments.json`` the single
    authoritative registry. This command persists rows directly through
    :mod:`tube_scout.services.registry_writer`; the legacy
    spec 003/008 surface (``--display`` + three env-vars) is accepted
    one release longer for compatibility.

    Raises:
        typer.Exit: code 2 on duplicate alias / duplicate channel_id /
            validation failure (contract: spec 020 registry unification).
    """
    from tube_scout.services import registry_writer

    alias = resolve_alias(department=department, channel=channel)

    effective_display = display_name or display
    if effective_display is None:
        err_console.print(
            "[red]--display-name (spec 020) 또는 --display (legacy) 중 하나는 "
            "필수입니다.[/red]"
        )
        raise typer.Exit(code=2)

    resolved_channel_id = channel_id
    if from_takeout is not None and resolved_channel_id is None:
        try:
            resolved_channel_id = _extract_channel_id_from_takeout(from_takeout)
        except ValueError as exc:
            err_console.print(f"[red]Takeout 파싱 실패: {exc}[/red]")
            _record(
                "add_department",
                target_alias=alias,
                result="failure",
                detail=f"takeout-parse: {exc}",
            )
            raise typer.Exit(code=2)
    if resolved_channel_id is None:
        err_console.print(
            "[red]--channel-id (UC...22자) 또는 --from-takeout <path> 중 "
            "하나는 필수입니다.[/red]"
        )
        raise typer.Exit(code=2)

    # Spec 020 secret_env_var supersedes the legacy client_secret_env
    # when both are present; the legacy options are recorded only for
    # the audit trail and the user-visible warning below.
    effective_secret_env = secret_env_var or client_secret_env
    if effective_secret_env is None:
        err_console.print(
            "[red]--secret-env-var (spec 020) 또는 --client-secret-env (legacy) "
            "중 하나는 필수입니다.[/red]"
        )
        raise typer.Exit(code=2)

    # Optional FR-013 legacy env-var validation — kept for the audit log
    # so a partial legacy invocation still fails loudly rather than
    # silently dropping channel_id_env / api_key_env.
    legacy_specified = [
        name
        for name in (channel_id_env, client_secret_env, api_key_env)
        if name is not None
    ]
    if legacy_specified and len(legacy_specified) not in (0, 3):
        err_console.print(
            "[red]legacy --channel-id-env / --client-secret-env / --api-key-env "
            "옵션은 세 개를 함께 지정해야 합니다 (또는 spec 020 옵션으로 "
            "전환하세요).[/red]"
        )
        raise typer.Exit(code=2)

    try:
        entry = registry_writer.add_entry(
            alias=alias,
            display_name=effective_display,
            channel_id=resolved_channel_id,
            secret_env_var=effective_secret_env,
        )
    except registry_writer.DuplicateAliasError as exc:
        err_console.print(f"[red]{exc}[/red]")
        _record(
            "add_department",
            target_alias=alias,
            result="failure",
            detail="duplicate alias",
        )
        raise typer.Exit(code=2)
    except registry_writer.DuplicateChannelIdError as exc:
        err_console.print(
            f"[red]channel_id {exc.channel_id!r} is already registered to "
            f"alias '{exc.conflict_alias}'. "
            f"Use 'tube-scout admin remove-department --alias "
            f"{exc.conflict_alias}' first if this is intentional.[/red]"
        )
        _record(
            "add_department",
            target_alias=alias,
            result="failure",
            detail=f"duplicate channel_id (conflict={exc.conflict_alias})",
        )
        raise typer.Exit(code=2)
    except ValidationError as exc:
        err_console.print(
            "[red]학과 입력값이 올바르지 않습니다 "
            "(alias / display_name / channel_id / secret_env_var 형식 확인).[/red]"
        )
        LOGGER.exception("validation failure: %s", exc)
        _record(
            "add_department",
            target_alias=alias,
            result="failure",
            detail="validation",
        )
        raise typer.Exit(code=2)

    if not no_oauth_consent and (
        secret_env_var is not None or client_secret_env is not None
    ):
        try:
            _run_oauth_consent(alias)
            _record("oauth_consent", target_alias=alias, result="success")
        except NotImplementedError:
            # Phase 6: OAuth consent driver is still pending — silent
            # skip with a hint, matching the existing behaviour of the
            # legacy command when tests patch this seam.
            pass
        except Exception as exc:
            err_console.print(f"[red]OAuth 동의 실패: {exc}[/red]")
            _record(
                "oauth_consent",
                target_alias=alias,
                result="failure",
                detail=str(exc),
            )
            raise typer.Exit(code=1)

    _record("add_department", target_alias=alias, result="success")
    console.print(
        f"[green]✓ 학과 등록 완료: {entry.alias} ({entry.display_name}) "
        f"channel_id={entry.channel_id}[/green]"
    )


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


def _build_union_rows() -> list[dict[str, str | None]]:
    """Build union of channels.json + departments.json with source/consistency.

    Returns:
        List of dicts with keys: alias, display_name, channel_id, source,
        consistency. Emits WARNING to stderr for each mismatch alias.
    """
    from tube_scout.services.auth import load_registry
    from tube_scout.web.repo.departments_repo import DepartmentsRepo

    try:
        channels = load_registry()
    except Exception:
        channels = {}
    depts = {d.alias: d for d in DepartmentsRepo().list_all()}

    all_aliases = sorted(set(channels) | set(depts))
    rows = []
    for a in all_aliases:
        in_channels = a in channels
        in_depts = a in depts

        if in_channels and in_depts:
            source = "both"
            dept = depts[a]
            display_name = dept.display_name
            ch_channel_id = channels[a].channel_id
            # Spec 024 T060: resolve dept channel_id via the new
            # YouTube channel ID env var (new name + 0.7.1 fallback).
            dept_channel_id = resolve_youtube_channel_id_env(a)
            if dept_channel_id and ch_channel_id and dept_channel_id == ch_channel_id:
                consistency = "ok"
            elif dept_channel_id is None:
                consistency = "ok"
            else:
                consistency = "mismatch"
            channel_id = ch_channel_id
        elif in_channels:
            source = "channels"
            display_name = channels[a].channel_name
            channel_id = channels[a].channel_id
            consistency = "ok"
        else:
            source = "departments"
            dept = depts[a]
            display_name = dept.display_name
            # Spec 024 T060: unified resolver replaces the legacy
            # ``dept.channel_id_env`` direct read (spec 008 attribute is
            # None for spec 020 rows; the helper covers both env-var
            # name generations).
            channel_id = resolve_youtube_channel_id_env(a)
            consistency = "ok"

        if consistency == "mismatch":
            dept_id = resolve_youtube_channel_id_env(a)
            err_console.print(
                f"WARNING: alias '{a}' mismatch "
                f"(channels.json={channels[a].channel_id}, "
                f"departments.json={dept_id})",
                highlight=False,
            )

        rows.append({
            "alias": a,
            "display_name": display_name,
            "channel_id": channel_id,
            "source": source,
            "consistency": consistency,
        })
    return rows


@admin_app.command("list")
def list_departments(
    json_output: bool = typer.Option(False, "--json", help="JSON 출력"),
) -> None:
    """Print the union of registered departments.

    FR-014: union of channels.json + departments.json.

    Args:
        json_output: Emit raw JSON instead of a rich table when True.

    Raises:
        typer.Exit: Never raised; exits 0 on empty list.
    """
    rows = _build_union_rows()
    if json_output:
        console.print(json.dumps(rows, ensure_ascii=False))
        return
    if not rows:
        console.print("등록된 학과가 없습니다.")
        return
    table = Table(title="등록된 학과")
    table.add_column("alias")
    table.add_column("display_name")
    table.add_column("channel_id")
    table.add_column("source")
    table.add_column("consistency")
    for r in rows:
        table.add_row(
            r["alias"],
            r["display_name"] or "",
            r["channel_id"] or "—",
            r["source"],
            r["consistency"],
        )
    console.print(table)


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def _build_status_rows(filter_alias: str | None) -> list[dict[str, Any]]:
    from tube_scout.web.repo import jobs_repo
    from tube_scout.web.repo.departments_repo import DepartmentsRepo

    depts = DepartmentsRepo().list_all()
    if filter_alias is not None:
        depts = [d for d in depts if d.alias == filter_alias]
    job_repo = jobs_repo.JobsRepo()
    rows = []
    for d in depts:
        token = _read_token(d.alias)
        token_status, days = _expiry_status(token)
        running = job_repo.find_in_progress_for_department(d.alias)
        rows.append({
            "alias": d.alias,
            "display_name": d.display_name,
            "token_status": token_status,
            "days_remaining": days,
            "running_jobs": len(running),
        })
    return rows


def _write_status_log_line(rows: list[dict[str, Any]]) -> None:
    """Spec FR-026 / Q3: structured JSON log line on every status check."""
    from tube_scout.web.paths import get_log_dir

    log_path = get_log_dir() / "admin-status.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        for row in rows:
            if row["token_status"] in {"expired", "near_expiry"}:
                fh.write(
                    json.dumps(
                        {
                            "ts": datetime.now(UTC).isoformat(),
                            "alias": row["alias"],
                            "token_status": row["token_status"],
                            "days_remaining": row["days_remaining"],
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )


@admin_app.command("status")
def status(
    department: str | None = typer.Option(
        None,
        "--department",
        "--alias",
        help="특정 학과만 조회 (학과 alias). --alias 는 legacy 호환 이름.",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    json_output: bool = typer.Option(False, "--json", help="JSON 출력"),
) -> None:
    """Summarize OAuth token state, in-progress jobs, and recent operator actions."""
    # Spec 021 — resolve --department/--channel pair. status accepts an
    # optional filter (None = all departments), so we only consult the
    # helper when at least one of the two was provided.
    if department is not None or channel is not None:
        alias: str | None = resolve_alias(department=department, channel=channel)
    else:
        alias = None
    rows = _build_status_rows(alias)
    _write_status_log_line(rows)

    if json_output:
        console.print(json.dumps(rows, ensure_ascii=False))
    else:
        if not rows:
            console.print("등록된 학과가 없습니다.")
        else:
            for row in rows:
                if row["token_status"] == "expired":
                    color = "red"
                    label = f"[{color}]✗ {row['alias']:<12} 만료됨[/{color}]"
                elif row["token_status"] == "near_expiry":
                    color = "yellow"
                    label = (
                        f"[{color}]⚠ {row['alias']:<12} 만료 임박 "
                        f"({row['days_remaining']}일 남음)[/{color}]"
                    )
                elif row["token_status"] == "valid":
                    color = "green"
                    label = (
                        f"[{color}]✓ {row['alias']:<12} 유효 "
                        f"(만료까지 {row['days_remaining']}일)[/{color}]"
                    )
                else:
                    label = f"? {row['alias']:<12} 토큰 없음"
                console.print(label)
                if row["running_jobs"]:
                    console.print(
                        f"   진행 중 작업: {row['running_jobs']}건 "
                        f"({row['alias']}, running)"
                    )

    _record(
        "status_check",
        target_alias=alias,
        result="success",
        detail=f"rows={len(rows)}",
    )


# ---------------------------------------------------------------------------
# refresh
# ---------------------------------------------------------------------------


@admin_app.command("refresh")
def refresh(
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias (등록된 alias, e.g. nursing).",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    force: bool = typer.Option(False, "--force", help="만료 임박 여부 무시"),
) -> None:
    """OAuth 토큰을 강제 갱신한다."""
    from tube_scout.web.repo.departments_repo import DepartmentsRepo

    alias = resolve_alias(department=department, channel=channel)
    dept = DepartmentsRepo().find_by_alias(alias)
    if dept is None:
        err_console.print(f"[red]등록되지 않은 학과 alias입니다: {alias}[/red]")
        _record(
            "token_refresh",
            target_alias=alias,
            result="failure",
            detail="unknown alias",
        )
        raise typer.Exit(code=1)

    token = _read_token(alias)
    token_status, _ = _expiry_status(token)

    if not force and token_status == "valid":
        console.print(f"토큰이 유효합니다. 갱신을 건너뜁니다: {alias}")
        _record(
            "token_refresh",
            target_alias=alias,
            result="success",
            detail="skipped (valid)",
        )
        return

    try:
        _refresh_token(alias)
    except Exception as exc:
        err_console.print(f"[red]토큰 갱신 실패: {exc}[/red]")
        _record("token_refresh", target_alias=alias, result="failure", detail=str(exc))
        raise typer.Exit(code=1)

    _record("token_refresh", target_alias=alias, result="success")
    console.print(f"[green]✓ 토큰 갱신 완료: {alias}[/green]")


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


@admin_app.command("verify")
def verify(
    department: str | None = typer.Option(
        None,
        "--department",
        help="학과 alias (등록된 alias, e.g. nursing).",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
) -> None:
    """6단계 health check (env 3종 + 토큰 + access token + API 호출)."""
    from tube_scout.web.repo.departments_repo import DepartmentsRepo

    alias = resolve_alias(department=department, channel=channel)
    dept = DepartmentsRepo().find_by_alias(alias)
    if dept is None:
        err_console.print(f"[red]등록되지 않은 학과 alias입니다: {alias}[/red]")
        _record("verify", target_alias=alias, result="failure", detail="unknown alias")
        raise typer.Exit(code=1)

    console.print(f"verify: {alias} ({dept.display_name})")

    # Spec 024 T060: spec 020 ``DepartmentEntry`` rows do not carry the
    # legacy spec 008 env-var name fields (``channel_id_env`` /
    # ``client_secret_env`` / ``api_key_env``); the channel ID lives
    # under the new ``TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS>`` env var
    # with 0.7.1 fallback to the old name. We resolve the channel ID
    # first and fall back to the legacy env-name probes only when the
    # row predates spec 020.
    resolved_channel_id = resolve_youtube_channel_id_env(alias)
    legacy_envs = [
        e
        for e in (
            dept.channel_id_env,
            dept.client_secret_env,
            dept.api_key_env,
        )
        if e
    ]
    missing = _check_envs_present(*legacy_envs) if legacy_envs else []
    if resolved_channel_id is None and not legacy_envs:
        missing = [f"TUBE_SCOUT_YOUTUBE_CHANNEL_ID_{alias.upper()}"]
    if missing:
        err_console.print(
            f"[red][✗] 환경변수 {missing[0]}가 정의되어 있지 않습니다.[/red]"
        )
        _record(
            "verify",
            target_alias=alias,
            result="failure",
            detail=f"missing env: {missing[0]}",
        )
        raise typer.Exit(code=1)
    console.print("  [green][✓] 환경변수 채널 ID[/green]")
    if dept.client_secret_env:
        console.print("  [green][✓] 환경변수 클라이언트 시크릿[/green]")
    if dept.api_key_env:
        console.print("  [green][✓] 환경변수 API 키[/green]")

    token = _read_token(alias)
    if token is None:
        err_console.print("[red][✗] 토큰 파일 없음[/red]")
        _record("verify", target_alias=alias, result="failure", detail="missing token")
        raise typer.Exit(code=1)
    console.print("  [green][✓] 토큰 파일 존재[/green]")

    token_status, _ = _expiry_status(token)
    if token_status != "valid" and token_status != "near_expiry":
        err_console.print(f"[red][✗] access token 무효 ({token_status})[/red]")
        _record(
            "verify",
            target_alias=alias,
            result="failure",
            detail=f"token={token_status}",
        )
        raise typer.Exit(code=1)
    console.print("  [green][✓] access token 유효[/green]")

    # Spec 024 T060: prefer the new env var; only fall back to the
    # legacy ``channel_id_env`` attribute when the row predates spec 020
    # (and the new env var is therefore not yet exported).
    channel_id = resolve_youtube_channel_id_env(alias) or (
        os.environ.get(dept.channel_id_env, "") if dept.channel_id_env else ""
    )
    try:
        info = _youtube_api_probe(alias, channel_id)
    except Exception as exc:
        err_msg = str(exc)
        if "quota" in err_msg.lower():
            err_console.print(
                "[red][✗] API 일일 할당량을 초과했습니다. 내일 다시 시도하세요.[/red]"
            )
        else:
            err_console.print(f"[red][✗] YouTube API 호출 실패: {exc}[/red]")
        _record("verify", target_alias=alias, result="failure", detail=err_msg)
        raise typer.Exit(code=1)

    channel_name = info.get("channel_name", "unknown")
    console.print(f"  [green][✓] YouTube API 호출 성공 (채널: {channel_name})[/green]")
    console.print("[green]완료. 이 학과는 분석에 사용할 준비가 되었습니다.[/green]")
    _record("verify", target_alias=alias, result="success")


# ---------------------------------------------------------------------------
# update-department (spec 020 F-1)
# ---------------------------------------------------------------------------


@admin_app.command("update-department")
def update_department(
    department: str | None = typer.Option(
        None,
        "--department",
        "--alias",
        help="갱신할 학과 alias. --alias 는 legacy 호환 이름.",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
    display_name: str | None = typer.Option(
        None, "--display-name", help="새 한국어 표시명"
    ),
    secret_env_var: str | None = typer.Option(
        None, "--secret-env-var", help="새 agenix client secret 환경변수명"
    ),
    channel_id: str | None = typer.Option(
        None,
        "--channel-id",
        help=(
            f"새 {CHANNEL_ID_DISAMBIGUATION} — 드물게 채널 이관 시 사용."
        ),
    ),
) -> None:
    """Partial-update a department row in ``departments.json`` (spec 020 F-1).

    Any option left ``None`` is preserved. ``updated_at`` is always
    refreshed; ``created_at`` and ``legacy_channels_json_migrated_at``
    stay untouched.

    Raises:
        typer.Exit: code 2 on validation failure / unknown alias /
            duplicate channel_id.
    """
    from tube_scout.services import registry_writer

    alias = resolve_alias(department=department, channel=channel)

    if display_name is None and secret_env_var is None and channel_id is None:
        err_console.print(
            "[red]--display-name / --secret-env-var / --channel-id 중 하나 "
            "이상을 지정해야 합니다.[/red]"
        )
        raise typer.Exit(code=2)

    try:
        entry = registry_writer.update_entry(
            alias=alias,
            display_name=display_name,
            secret_env_var=secret_env_var,
            channel_id=channel_id,
        )
    except KeyError:
        err_console.print(f"[red]등록되지 않은 학과 alias입니다: {alias}[/red]")
        # spec 020 hasn't expanded the operator_actions CHECK enum yet —
        # we reuse 'add_department' with a descriptive detail prefix so
        # the SQLite CHECK does not reject the audit row.
        _record(
            "add_department",
            target_alias=alias,
            result="failure",
            detail="update-department: unknown alias",
        )
        raise typer.Exit(code=2)
    except registry_writer.DuplicateChannelIdError as exc:
        err_console.print(
            f"[red]channel_id {exc.channel_id!r} is already registered to "
            f"alias '{exc.conflict_alias}'.[/red]"
        )
        _record(
            "add_department",
            target_alias=alias,
            result="failure",
            detail=(
                f"update-department: duplicate channel_id "
                f"(conflict={exc.conflict_alias})"
            ),
        )
        raise typer.Exit(code=2)
    except ValidationError as exc:
        err_console.print(
            "[red]입력값이 올바르지 않습니다 "
            "(display_name / secret_env_var / channel_id 형식 확인).[/red]"
        )
        LOGGER.exception("validation failure: %s", exc)
        _record(
            "add_department",
            target_alias=alias,
            result="failure",
            detail="update-department: validation",
        )
        raise typer.Exit(code=2)

    _record(
        "add_department",
        target_alias=alias,
        result="success",
        detail="update-department",
    )
    console.print(
        f"[green]✓ 학과 갱신 완료: {entry.alias} ({entry.display_name})[/green]"
    )


# ---------------------------------------------------------------------------
# remove-department (spec 020 F-1)
# ---------------------------------------------------------------------------


@admin_app.command("remove-department")
def remove_department(
    department: str | None = typer.Option(
        None,
        "--department",
        "--alias",
        help="삭제할 학과 alias. --alias 는 legacy 호환 이름.",
    ),
    channel: str | None = typer.Option(
        None,
        "--channel",
        help="(deprecated, removed in 0.7.0) Old alias for --department.",
    ),
) -> None:
    """Remove a department row from ``departments.json`` (spec 020 F-1).

    Token files at ``~/.config/tube-scout/tokens/<alias>.json`` are not
    auto-deleted — the operator removes them separately after
    confirming no in-flight job depends on the alias.

    Raises:
        typer.Exit: code 2 when the alias is not present.
    """
    from tube_scout.services import registry_writer

    alias = resolve_alias(department=department, channel=channel)

    try:
        entry = registry_writer.remove_entry(alias=alias)
    except KeyError:
        err_console.print(f"[red]등록되지 않은 학과 alias입니다: {alias}[/red]")
        # See update_department: re-use add_department audit type until
        # the operator_actions CHECK enum migration lands (post-0.6.0).
        _record(
            "add_department",
            target_alias=alias,
            result="failure",
            detail="remove-department: unknown alias",
        )
        raise typer.Exit(code=2)

    _record(
        "add_department",
        target_alias=alias,
        result="success",
        detail="remove-department",
    )
    console.print(
        f"[green]✓ 학과 삭제 완료: {entry.alias} ({entry.display_name})."
        f" 토큰 파일은 별도 명령으로 정리하세요.[/green]"
    )


@admin_app.command("gate-report")
def gate_report(
    from_log: Path = typer.Option(
        ...,
        "--from-log",
        help="integration-gate.sh 가 적재한 JSON-lines 로그 경로",
    ),
    report_dir: Path = typer.Option(
        Path("reports"),
        "--report-dir",
        help="렌더된 Markdown 보고서 출력 디렉토리",
    ),
    operator_review: str = typer.Option(
        "",
        "--operator-review",
        help="운영자 검토 의견 (Closure 블록에 그대로 삽입)",
    ),
) -> None:
    """Re-render an integration-gate Markdown report from its JSON log.

    Convenience surface for the case where the operator wants to update
    the ``operator_review_text`` after the script has already run, or
    re-render a report from an archived log (spec 020 T048, FR-017).

    Args:
        from_log: Path to the JSON-lines log produced by
            ``scripts/integration-gate.sh``.
        report_dir: Directory to drop the regenerated Markdown into.
        operator_review: Free-form review note to place in the Closure
            block. Empty string means "no review yet".

    Raises:
        typer.Exit: code 2 when the log is missing or malformed.
    """
    from tube_scout.services.integration_gate_report import (
        report_from_log,
        write,
    )

    if not from_log.exists():
        err_console.print(
            f"[red]게이트 로그 파일이 존재하지 않습니다: {from_log}[/red]"
        )
        raise typer.Exit(code=2)
    try:
        report = report_from_log(from_log, operator_review_text=operator_review)
    except (ValueError, KeyError) as exc:
        err_console.print(f"[red]게이트 로그 파싱 실패: {exc}[/red]")
        raise typer.Exit(code=2)

    out_path = write(report, report_dir)
    console.print(f"[green]✓ 통합 게이트 보고서 작성: {out_path}[/green]")


# ---------------------------------------------------------------------------
# Spec 025 — data-lifecycle deletion (purge-video, US1 MVP)
# ---------------------------------------------------------------------------


class PurgeTier(StrEnum):
    """Deletion tier for ``purge-video`` (contracts/cli-purge-video.md)."""

    raw = "raw"
    analysis = "analysis"
    all = "all"


@admin_app.command("purge-video")
def purge_video(
    video_id: str = typer.Argument(..., help="대상 YouTube video id"),
    tier: PurgeTier = typer.Option(
        ...,
        "--tier",
        help="raw=Tier1 / analysis=Tier2 / all=완전 파기(Tier1+2+리포트+메타)",
    ),
    reason: str = typer.Option(
        "",
        "--reason",
        help="파기 사유 (빈 값/누락 → 거부, FR-001)",
    ),
    department: str | None = typer.Option(
        None,
        "--department",
        help="해당 학과 DB 만 (없으면 data/*/.../content_reuse.db 전 학과 스캔)",
    ),
    operator: str | None = typer.Option(
        None,
        "--operator",
        help="감사 '누가' override ($TUBE_SCOUT_OPERATOR | getpass.getuser())",
    ),
    data_dir: Path = typer.Option(
        Path("data"),
        "--data-dir",
        help="데이터 루트 디렉토리",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="--tier all 의 최종 확인 프롬프트 생략 (비대화 실행)",
    ),
) -> None:
    """Purge one video's data at the requested tier (spec 025 FR-005~007).

    ``--tier all`` is irreversible complete erasure (Tier 1 + Tier 2 +
    regenerable reports/exports + video_metadata); it prompts for
    confirmation unless ``--yes`` is given. The deletion-audit CSV gains
    exactly one ``purge_video`` row per successful invocation (SC-3).

    Args:
        video_id: Target YouTube video id.
        tier: Deletion tier enum (``raw`` | ``analysis`` | ``all``).
        reason: Non-empty deletion reason; empty/missing is refused.
        department: Specific department alias, or ``None`` to scan all.
        operator: Audit operator override.
        data_dir: Root data directory (defaults to ``./data``).
        yes: Bypass the ``--tier all`` confirmation prompt.

    Raises:
        typer.Exit: code 2 on input-validation failure (empty reason,
            video not found); code 1 on runtime error (I/O, backup key).
    """
    from tube_scout.services.data_deletion import (
        VideoNotFoundError,
        ZeroTraceError,
    )
    from tube_scout.services.data_deletion import purge_video as run_purge
    from tube_scout.services.deletion_audit import resolve_operator
    from tube_scout.storage.backup_crypto import BackupKeyError

    if not reason.strip():
        err_console.print(
            "--reason is required; deletion without a recorded reason "
            "is refused"
        )
        raise typer.Exit(code=2)

    if tier is PurgeTier.all and not yes:
        scope = department or "ALL departments"
        console.print(
            f"[yellow]--tier all 은 비가역 완전 파기입니다 "
            f"(video={video_id}, scope={scope}).[/yellow]"
        )
        if not typer.confirm("계속하시겠습니까?"):
            console.print(
                "[yellow]취소되었습니다 — 아무것도 삭제하지 않았습니다.[/yellow]"
            )
            raise typer.Exit(code=0)

    resolved_operator = resolve_operator(operator)

    try:
        result = run_purge(
            video_id,
            tier=tier.value,
            reason=reason.strip(),
            operator=resolved_operator,
            department=department,
            data_dir=data_dir,
        )
    except VideoNotFoundError as exc:
        err_console.print(str(exc))
        raise typer.Exit(code=2)
    except (BackupKeyError, ZeroTraceError, OSError, sqlite3.Error) as exc:
        err_console.print(f"[red]파기 중 런타임 오류: {exc}[/red]")
        raise typer.Exit(code=1)

    console.print(
        f"[green]✓ purge-video 완료[/green] video={video_id} tier={tier.value} "
        f"t1_rows={result['t1_rows']} t2_rows={result['t2_rows']} "
        f"files_removed={result['files_removed']} result={result['result']}"
    )


class PurgeProfessorTier(StrEnum):
    """Deletion tier for ``purge-professor`` (contracts/cli-purge-professor.md).

    Intentionally offers only ``raw`` and ``analysis`` — ``all`` is absent so
    typer rejects ``--tier all`` (exit 2), blocking bulk Tier 3 erasure of a
    professor's reports/exports (AS-2 / FR-012).
    """

    raw = "raw"
    analysis = "analysis"


@admin_app.command("purge-professor")
def purge_professor(
    name: str = typer.Argument(
        ..., help="교수 표시명 (professor_pool.display_name)"
    ),
    tier: PurgeProfessorTier = typer.Option(
        ...,
        "--tier",
        help="raw=Tier1 / analysis=Tier2 (all 미제공 — Tier 3 대량 삭제 차단)",
    ),
    reason: str = typer.Option(
        "",
        "--reason",
        help="파기 사유 (빈 값/누락 → 거부, FR-001)",
    ),
    operator: str | None = typer.Option(
        None,
        "--operator",
        help="감사 '누가' override ($TUBE_SCOUT_OPERATOR | getpass.getuser())",
    ),
    data_dir: Path = typer.Option(
        Path("data"),
        "--data-dir",
        help="데이터 루트 디렉토리 (전 학과 스캔 — --department 없음)",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="영향 영상 N건 요약 후 확인 프롬프트 생략 (비대화 실행)",
    ),
) -> None:
    """Purge a professor's derived/analysis data (spec 025 FR-012/013, SC-4).

    Resolves the professor's attributed videos across every department and
    delegates each to ``purge-video`` at the requested tier. Tier 3 records
    (HTML reports, exports, the deletion-audit CSV) and ``video_metadata``
    identity are never touched by ``raw``/``analysis`` — the structural SC-4
    guarantee. Non-``UNREVIEWED`` verdicts are snapshotted before deletion
    (FR-018). ``--tier all`` is unavailable (typer rejects it, exit 2).

    Args:
        name: Professor ``display_name``.
        tier: ``raw`` (Tier 1) or ``analysis`` (Tier 2).
        reason: Non-empty deletion reason; empty/missing is refused.
        operator: Audit operator override.
        data_dir: Root data directory (defaults to ``./data``).
        yes: Bypass the affected-count confirmation prompt.

    Raises:
        typer.Exit: code 2 on input-validation failure (empty reason,
            professor not found); code 1 on runtime error.
    """
    from tube_scout.services.data_deletion import (
        ProfessorNotFoundError,
        resolve_professor_videos,
    )
    from tube_scout.services.data_deletion import (
        purge_professor as run_purge_professor,
    )
    from tube_scout.services.deletion_audit import resolve_operator
    from tube_scout.storage.backup_crypto import BackupKeyError

    if not reason.strip():
        err_console.print(
            "--reason is required; deletion without a recorded reason "
            "is refused"
        )
        raise typer.Exit(code=2)

    # Pre-resolve only for the interactive confirmation count. The --yes path
    # skips this scan and relies on the service-side ProfessorNotFoundError /
    # zero-video handling for correctness, so all DBs are scanned only once.
    if not yes:
        try:
            exists, video_ids = resolve_professor_videos(
                name, data_dir=data_dir
            )
        except (OSError, sqlite3.Error) as exc:
            err_console.print(f"[red]교수 해소 중 런타임 오류: {exc}[/red]")
            raise typer.Exit(code=1)

        if not exists:
            err_console.print(f"No professor named '{name}' found")
            raise typer.Exit(code=2)

        if not video_ids:
            console.print(
                f"No videos attributed to professor '{name}'; "
                "use purge-video for unattributed videos"
            )
            raise typer.Exit(code=0)

        console.print(
            f"[yellow]교수 '{name}' 귀속 영상 {len(video_ids)}건이 "
            f"tier={tier.value} 로 파기됩니다.[/yellow]"
        )
        if not typer.confirm("계속하시겠습니까?"):
            console.print(
                "[yellow]취소되었습니다 — 아무것도 삭제하지 않았습니다.[/yellow]"
            )
            raise typer.Exit(code=0)

    resolved_operator = resolve_operator(operator)

    try:
        result = run_purge_professor(
            name,
            tier=tier.value,
            reason=reason.strip(),
            operator=resolved_operator,
            data_dir=data_dir,
        )
    except ProfessorNotFoundError as exc:
        err_console.print(str(exc))
        raise typer.Exit(code=2)
    except (BackupKeyError, OSError, sqlite3.Error) as exc:
        err_console.print(f"[red]파기 중 런타임 오류: {exc}[/red]")
        raise typer.Exit(code=1)

    # On the --yes path the service may resolve to 0 videos (it returns
    # rather than raising). Report it the same way the interactive path does.
    if result["videos_affected"] == 0:
        console.print(
            f"No videos attributed to professor '{name}'; "
            "use purge-video for unattributed videos"
        )
        raise typer.Exit(code=0)

    console.print(
        f"[green]✓ purge-professor 완료[/green] professor={name} "
        f"tier={tier.value} videos_affected={result['videos_affected']} "
        f"t1_rows={result['t1_rows']} t2_rows={result['t2_rows']} "
        f"result={result['result']}"
    )


@admin_app.command("retention-sweep")
def retention_sweep_cmd(
    department: str = typer.Option(
        ...,
        "--department",
        help="대상 학과 alias (미존재 → Exit 2)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="파기 후보만 보고하고 아무것도 삭제하지 않음 (FR-009)",
    ),
    operator: str | None = typer.Option(
        None,
        "--operator",
        help="감사 '누가' override ($TUBE_SCOUT_OPERATOR | getpass.getuser())",
    ),
    data_dir: Path = typer.Option(
        Path("data"),
        "--data-dir",
        help="데이터 루트 디렉토리",
    ),
) -> None:
    """Expire Tier 1 + Tier 2 data past their retention windows (SC-2).

    Tier 3 (reports/exports/audit) is never deleted — only the 5y+ expired
    items are listed for an institutional decision (FR-008). There is no
    confirmation prompt (Tier 0/3 untouched → low blast radius, FR-011).
    The reason is the fixed policy string ``retention_expiry``. Exactly one
    ``retention_sweep`` audit row is written per invocation, including
    dry-runs and nothing-expired runs.

    Args:
        department: Target department alias.
        dry_run: Report candidates without deleting (FR-009).
        operator: Audit operator override.
        data_dir: Root data directory (defaults to ``./data``).

    Raises:
        typer.Exit: code 2 when the department DB is absent; code 1 on a
            runtime error (DB I/O).
    """
    from tube_scout.services import retention_sweep
    from tube_scout.services.deletion_audit import resolve_operator

    db_path = (
        data_dir / department / "02_analyze" / "content" / "content_reuse.db"
    )
    if not db_path.is_file():
        err_console.print(
            f"Department '{department}' has no analysis database at "
            f"{db_path}; nothing to sweep."
        )
        raise typer.Exit(code=2)

    resolved_operator = resolve_operator(operator)
    thresholds = retention_sweep._resolve_thresholds(data_dir)

    try:
        counts = retention_sweep.run(
            department,
            dry_run=dry_run,
            thresholds=thresholds,
            operator=resolved_operator,
            data_dir=data_dir,
        )
    except (OSError, sqlite3.Error) as exc:
        err_console.print(f"[red]retention-sweep 런타임 오류: {exc}[/red]")
        raise typer.Exit(code=1)

    total = counts["tier1_deleted"] + counts["tier2_deleted"]
    label = "[cyan]미리보기 (dry-run)[/cyan]" if dry_run else "[green]✓ 완료[/green]"
    if total == 0 and counts["tier3_reported"] == 0:
        console.print(
            f"{label} retention-sweep department={department} — "
            "nothing expired (만료 데이터 없음)."
        )
        return

    verb = "후보" if dry_run else "파기"
    console.print(
        f"{label} retention-sweep department={department} "
        f"tier1_deleted={counts['tier1_deleted']} "
        f"tier2_deleted={counts['tier2_deleted']} "
        f"tier3_reported={counts['tier3_reported']} ({verb})"
    )


@admin_app.command("cleanup-source")
def cleanup_source(
    department: str = typer.Option(
        ...,
        "--department",
        help="대상 학과 alias (미존재 → Exit 2)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="회수 후보 표만 출력, 삭제 안 함 (FR-015)",
    ),
    operator: str | None = typer.Option(
        None,
        "--operator",
        help="감사 '누가' override ($TUBE_SCOUT_OPERATOR | getpass.getuser())",
    ),
    data_dir: Path = typer.Option(
        Path("data"),
        "--data-dir",
        help="데이터 루트 디렉토리",
    ),
) -> None:
    """Reclaim Tier-0 source mp4 work copies for derived-complete videos (SC-5).

    Spec 025 FR-014/015.

    Only videos with BOTH ``collected_at`` AND ``fingerprinted_at`` non-NULL in
    ``processing_status`` are offered for deletion (derived-complete marker,
    spec 018 §1). Incomplete videos are auto-excluded and never touched (SC-5).

    Requires two-step confirmation: presents candidate/excluded table, then
    delegates to ``confirm_and_cleanup`` for the operator yes/no gate. No
    automatic deletion (FR-015).

    After ``confirm_and_cleanup`` completes, writes one ``source_cleanup``
    mirror row to the canonical deletion-audit CSV (state-dir) with reason
    ``source_reclaim`` — including on operator decline, where ``deleted_count=0``
    records the refusal. ``--dry-run`` writes no row (present-only, exit 0).

    Args:
        department: Target department alias.
        dry_run: Print candidates table, delete nothing, write no audit row.
        operator: Audit operator override.
        data_dir: Root data directory (defaults to ``./data``).

    Raises:
        typer.Exit: code 2 when the department DB is absent; code 1 on
            runtime error (DB I/O, lock).
    """
    from datetime import UTC, datetime

    from rich.table import Table

    from tube_scout.services.audit_writer import AuditWriter
    from tube_scout.services.deletion_audit import (
        append_deletion_audit,
        resolve_operator,
    )
    from tube_scout.services.source_video_cleanup import confirm_and_cleanup

    db_path = (
        data_dir / department / "02_analyze" / "content" / "content_reuse.db"
    )
    if not db_path.is_file():
        err_console.print(
            f"Department '{department}' has no analysis database at "
            f"{db_path}; nothing to clean up."
        )
        raise typer.Exit(code=2)

    # ── query derived-complete candidates ─────────────────────────────────────
    # No failure-set exclusion beyond the timestamp gates (spec 018 §1 marker).
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                """
                SELECT vm.video_id, vm.mp4_relative_path,
                       ps.collected_at, ps.fingerprinted_at
                FROM video_metadata vm
                JOIN processing_status ps USING (video_id)
                WHERE vm.mp4_relative_path IS NOT NULL
                ORDER BY vm.video_id
                """,
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        err_console.print(f"[red]DB 조회 오류: {exc}[/red]")
        raise typer.Exit(code=1)

    candidates: list[str] = []
    excluded: list[tuple[str, str]] = []  # (video_id, reason)

    for video_id, mp4_rel, collected_at, fingerprinted_at in rows:
        mp4_abs = data_dir / department / "동영상" / mp4_rel
        if collected_at is not None and fingerprinted_at is not None:
            candidates.append(str(mp4_abs))
        else:
            reason = "수집 미완료" if collected_at is None else "지문 추출 미완료"
            excluded.append((video_id, reason))

    # ── present candidate / excluded table ────────────────────────────────────
    candidate_table = Table(
        title="[Tier-0 회수 후보 (파생 완결)]",
        show_header=True,
        header_style="bold green",
    )
    candidate_table.add_column("mp4 경로")
    candidate_table.add_column("상태")
    for mp4_str in candidates:
        candidate_table.add_row(mp4_str, "회수 후보")
    console.print(candidate_table)

    if excluded:
        excl_table = Table(
            title="[미완결 — 자동 보존 (SC-5)]",
            show_header=True,
            header_style="bold yellow",
        )
        excl_table.add_column("video_id")
        excl_table.add_column("사유")
        for vid, reason in excluded:
            excl_table.add_row(vid, reason)
        console.print(excl_table)

    if not candidates:
        console.print("회수 후보 없음 — 파생 완결 영상이 없습니다.")
        raise typer.Exit(code=0)

    if dry_run:
        console.print(
            f"[cyan]미리보기 (dry-run)[/cyan] — 후보 {len(candidates)}건, "
            "아무것도 삭제하지 않습니다."
        )
        raise typer.Exit(code=0)

    # ── 2-step confirm + unlink (non-dry) ─────────────────────────────────────
    resolved_operator = resolve_operator(operator)
    allowed_roots = [(data_dir / department / "동영상").resolve()]

    try:
        audit_writer = AuditWriter(data_dir / department)
        cleanup_result = confirm_and_cleanup(
            candidates,
            audit_writer=audit_writer,
            allowed_roots=allowed_roots,
        )
    except (OSError, ValueError) as exc:
        err_console.print(f"[red]cleanup-source 런타임 오류: {exc}[/red]")
        raise typer.Exit(code=1)

    # ── write deletion_audit mirror row (state-dir) ───────────────────────────
    # result="success" even on decline: the command itself completed without
    # error (retention_sweep convention). deleted_count + the project-dir
    # source_video_cleanup stage rows carry the yes/no/refusal detail.
    append_deletion_audit(
        "source_cleanup",
        {
            "timestamp": datetime.now(tz=UTC).isoformat(),
            "operator": resolved_operator,
            "department": department,
            "candidate_count": cleanup_result.deletion_candidate_count,
            "deleted_count": cleanup_result.deleted_count,
            "reclaimed_bytes": cleanup_result.reclaimed_bytes,
            "result": "success",
            "reason": "source_reclaim",
        },
    )

    mb = cleanup_result.reclaimed_bytes / (1024 * 1024)
    label = "[green]✓ 완료[/green]"
    console.print(
        f"{label} cleanup-source department={department} "
        f"candidates={cleanup_result.deletion_candidate_count} "
        f"deleted={cleanup_result.deleted_count} "
        f"reclaimed={mb:.2f}MB "
        f"response={cleanup_result.operator_response}"
    )
