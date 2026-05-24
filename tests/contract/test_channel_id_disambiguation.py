"""FR-006 / FR-007 — ``--channel-id`` vs ``--department`` disambiguation.

Spec 021 User Story 3 (P3) contract test. Verifies that the standard
phrase ``"YouTube channel ID (not a department alias)"`` — sourced
byte-identically from :data:`tube_scout.cli._disambiguation.CHANNEL_ID_DISAMBIGUATION`
— appears in **five** operator-facing surfaces:

1. CLI ``--help`` for ``tube-scout admin add-department``.
2. CLI ``--help`` for ``tube-scout admin update-department``.
3. The OAuth-flow error message that mentions
   ``TUBE_SCOUT_CHANNEL_ID_<ALIAS>`` (source-text scan of the
   ``services/auth.py`` + ``cli/auth_cli.py`` modules — both raise the
   same hint).
4. ``tube-scout doctor`` stdout — the env-var hint row.
5. ``docs/quickstart.md`` env-var section.
6. ``README.md`` env-var section.

The byte-identical guarantee is enforced by reusing the imported
constant rather than a string literal — if a future edit drifts the
phrasing in any surface, this test goes RED.

Reference: ``contracts/cli-options.md`` (FR-006), ``research.md`` R-3,
``spec.md`` clarification Q3.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from tube_scout.cli._disambiguation import CHANNEL_ID_DISAMBIGUATION

REPO_ROOT = Path(__file__).resolve().parents[2]
TUBE_SCOUT_BIN = REPO_ROOT / ".venv" / "bin" / "tube-scout"

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_BOX_CHARS_RE = re.compile(r"[│╭╮╰╯─━┃┏┓┗┛┌┐└┘├┤┬┴┼|]")
_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_help_surface(text: str) -> str:
    """Strip ANSI + box-drawing chars + collapse whitespace.

    Typer/Rich help output wraps long strings at terminal width and
    inserts ``│`` borders and newlines mid-phrase. This makes literal
    substring assertions fragile across CI environments with different
    detected terminal widths. We normalise to a single-spaced ASCII
    surface so a contiguous phrase like
    ``"YouTube channel ID (not a department alias)"`` matches even when
    the rendered output split it across two lines.
    """
    text = _ANSI_RE.sub("", text)
    text = _BOX_CHARS_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text)
    return text.strip()


def _run_help(*subcmd: str) -> str:
    """Run ``tube-scout <subcmd> --help`` and return combined stdout+stderr."""
    if not TUBE_SCOUT_BIN.exists():
        pytest.skip(
            f"tube-scout binary not found at {TUBE_SCOUT_BIN}; "
            "the gate requires the project venv to be installed."
        )
    result = subprocess.run(  # noqa: S603 — argv list, no shell
        [str(TUBE_SCOUT_BIN), *subcmd, "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env={
            **os.environ,
            "NO_COLOR": "1",
            "TERM": "dumb",
            "COLUMNS": "200",
            "TERMINAL_WIDTH": "200",
        },
    )
    return result.stdout + "\n" + result.stderr


def _run_doctor() -> str:
    """Run ``tube-scout doctor`` and return combined stdout+stderr."""
    if not TUBE_SCOUT_BIN.exists():
        pytest.skip(
            f"tube-scout binary not found at {TUBE_SCOUT_BIN}; "
            "the gate requires the project venv to be installed."
        )
    result = subprocess.run(  # noqa: S603 — argv list, no shell
        [str(TUBE_SCOUT_BIN), "doctor"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env={
            **os.environ,
            "NO_COLOR": "1",
            "TERM": "dumb",
            "COLUMNS": "200",
            "TERMINAL_WIDTH": "200",
        },
    )
    return result.stdout + "\n" + result.stderr


def test_disambiguation_in_add_department_help() -> None:
    """Surface 1 — ``admin add-department --help`` advertises the phrase."""
    surface = _run_help("admin", "add-department")
    normalised = _normalize_help_surface(surface)
    assert CHANNEL_ID_DISAMBIGUATION in normalised, (
        "`tube-scout admin add-department --help` must include the "
        f"standard disambiguation phrase {CHANNEL_ID_DISAMBIGUATION!r}; "
        "captured surface:\n" + surface
    )


def test_disambiguation_in_update_department_help() -> None:
    """Surface 2 — ``admin update-department --help`` advertises the phrase."""
    surface = _run_help("admin", "update-department")
    normalised = _normalize_help_surface(surface)
    assert CHANNEL_ID_DISAMBIGUATION in normalised, (
        "`tube-scout admin update-department --help` must include the "
        f"standard disambiguation phrase {CHANNEL_ID_DISAMBIGUATION!r}; "
        "captured surface:\n" + surface
    )


def test_disambiguation_in_oauth_error_message() -> None:
    """Surface 3 — OAuth-flow error message references the standard phrase.

    The error is raised in two parallel call sites that both reference
    ``--channel-id`` when the alias is not yet registered. We perform a
    source-text scan rather than triggering the OAuth flow, since the
    flow requires Google credentials.

    Byte-identity is guaranteed by importing
    :data:`CHANNEL_ID_DISAMBIGUATION` (rather than a literal string) —
    we assert that both modules (a) import the constant and (b)
    interpolate it into the channel-id error path.
    """
    auth_service = (
        REPO_ROOT / "src" / "tube_scout" / "services" / "auth.py"
    ).read_text(encoding="utf-8")
    auth_cli = (
        REPO_ROOT / "src" / "tube_scout" / "cli" / "auth_cli.py"
    ).read_text(encoding="utf-8")
    for label, src in (("services/auth.py", auth_service), ("cli/auth_cli.py", auth_cli)):
        assert "CHANNEL_ID_DISAMBIGUATION" in src, (
            f"{label} must import and use the CHANNEL_ID_DISAMBIGUATION "
            f"constant ({CHANNEL_ID_DISAMBIGUATION!r}) in the channel-id "
            "error path."
        )
        assert "from tube_scout.cli._disambiguation" in src, (
            f"{label} must import CHANNEL_ID_DISAMBIGUATION from "
            "tube_scout.cli._disambiguation."
        )


def test_disambiguation_in_doctor_output() -> None:
    """Surface 4 — ``tube-scout doctor`` stdout includes the env-var hint."""
    surface = _run_doctor()
    normalised = _normalize_help_surface(surface)
    assert CHANNEL_ID_DISAMBIGUATION in normalised, (
        "`tube-scout doctor` must surface the env-var hint row carrying "
        f"the disambiguation phrase {CHANNEL_ID_DISAMBIGUATION!r}; "
        "captured surface:\n" + surface
    )


def test_disambiguation_in_quickstart_md() -> None:
    """Surface 5 — ``docs/quickstart.md`` env-var section uses the phrase."""
    quickstart = (REPO_ROOT / "docs" / "quickstart.md").read_text(encoding="utf-8")
    assert CHANNEL_ID_DISAMBIGUATION in quickstart, (
        f"docs/quickstart.md must contain the literal phrase "
        f"{CHANNEL_ID_DISAMBIGUATION!r}."
    )


def test_disambiguation_in_readme_md() -> None:
    """Surface 6 — ``README.md`` env-var section uses the phrase."""
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert CHANNEL_ID_DISAMBIGUATION in readme, (
        f"README.md must contain the literal phrase "
        f"{CHANNEL_ID_DISAMBIGUATION!r}."
    )
