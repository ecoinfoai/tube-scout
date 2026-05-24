"""Post-0.7.0 contract tests for ``--channel`` removal across 5 commands.

Spec 024 Phase 7 (FR-028) removed the ``--channel`` deprecation alias
that spec 021 introduced. This file was originally the spec 021 "T010
RED" surface that asserted both options coexist with a deprecation
marker; it was rewritten in spec 024 to flip the invariant: ``--channel``
must now be rejected on every affected command, ``--department`` is the
sole accepted spelling, and ``--help`` no longer advertises a
deprecated alias line.

The 5 representative commands are unchanged so failures still map to
the same command families (collect / content / admin / report / auth).

References:
    specs/024-reuse-enrichment-cleanup/spec.md FR-028.
    docs/migration-channel-to-department.md.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT: Path = Path(__file__).resolve().parents[2]


#: The 5 representative commands.
_COMMANDS: list[tuple[tuple[str, ...], str]] = [
    (("collect", "ingest"), "collect-ingest"),
    (("content", "fingerprint"), "content-fingerprint"),
    (("admin", "update-department"), "admin-update-department"),
    (("report", "content"), "report-content"),
    (("auth",), "auth"),
]

#: Extra argv each command needs so parsing reaches the ``resolve_alias``
#: callback (instead of failing earlier on a missing required option).
_EXTRA_ARGS: dict[str, tuple[str, ...]] = {
    "collect-ingest": ("--takeout-dir", "/tmp/spec024-fixture-nonexistent"),
    "content-fingerprint": (),
    "admin-update-department": ("--display-name", "spec024-placeholder"),
    "report-content": (),
    "auth": (),
}

_USE_DEPARTMENT_PATTERN: re.Pattern[str] = re.compile(
    r"Use `?--department`? instead", re.IGNORECASE
)


def _resolve_cli() -> str:
    """Locate the ``tube-scout`` console script for subprocess testing."""
    venv_bin = Path(sys.executable).parent / "tube-scout"
    if venv_bin.exists() and os.access(venv_bin, os.X_OK):
        return str(venv_bin)
    return f"{sys.executable} -m tube_scout.cli.main"


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    """Invoke a tube-scout subcommand; return the completed process."""
    return subprocess.run(  # noqa: S603 — argv built from internal constants
        [_resolve_cli(), *argv],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        cwd=str(REPO_ROOT),
        env=os.environ.copy(),
    )


@pytest.mark.parametrize(
    "cmd_tokens,label",
    _COMMANDS,
    ids=[label for _, label in _COMMANDS],
)
def test_help_exposes_department_option(
    cmd_tokens: tuple[str, ...], label: str
) -> None:
    """``--department`` MUST remain visible on every command --help."""
    result = _run([*cmd_tokens, "--help"])
    assert result.returncode == 0, (
        f"[{label}] --help itself should exit 0; "
        f"got exit={result.returncode} stderr={result.stderr[:300]!r}"
    )
    assert "--department" in result.stdout, (
        f"[{label}] --department option missing from --help surface; "
        f"stdout head: {result.stdout[:500]!r}"
    )


@pytest.mark.parametrize(
    "cmd_tokens,label",
    _COMMANDS,
    ids=[label for _, label in _COMMANDS],
)
def test_channel_alias_rejected(
    cmd_tokens: tuple[str, ...], label: str
) -> None:
    """FR-028 — passing ``--channel`` must fail with the migration hint.

    The 0.7.0 cutover removed the silent alias fallback. Every command
    that previously accepted ``--channel`` must now respond with a
    non-zero exit and emit "Use ``--department`` instead" so operators
    have a one-line migration breadcrumb.
    """
    extra = _EXTRA_ARGS[label]
    argv = [
        *cmd_tokens,
        "--channel", "nursing",
        *extra,
    ]
    result = _run(argv)
    assert result.returncode != 0, (
        f"[{label}] --channel must fail in 0.7.0; "
        f"got exit={result.returncode}"
    )
    combined = (result.stdout or "") + "\n" + (result.stderr or "")
    assert _USE_DEPARTMENT_PATTERN.search(combined), (
        f"[{label}] rejection must include the migration hint "
        f'"Use --department instead"; combined output: {combined[:800]!r}'
    )
