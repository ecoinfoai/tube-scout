"""Post-0.7.0 integration tests for ``collect ingest`` alias removal.

Spec 021 introduced ``--channel`` as a deprecation alias for
``--department`` with a one-line stderr warning + suppress env var.
Spec 024 Phase 7 (FR-028) cut the alias entirely. This file was
rewritten then: the four spec 021 US1 scenarios collapse into two
post-cutover checks — the canonical form keeps working silently, and
``--channel`` is rejected with the "Use ``--department`` instead"
migration hint.

The ingest pipeline still fails when ``--takeout-dir`` points at a
nonexistent path; only the alias-parsing surface is asserted on.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT: Path = Path(__file__).resolve().parents[2]

_FAKE_TAKEOUT_DIR = "/tmp/spec024-fixture-nonexistent"

_USE_DEPARTMENT_PATTERN: re.Pattern[str] = re.compile(
    r"Use `?--department`? instead", re.IGNORECASE
)


def _resolve_cli() -> str:
    """Locate the ``tube-scout`` console script for subprocess testing."""
    venv_bin = Path(sys.executable).parent / "tube-scout"
    if venv_bin.exists() and os.access(venv_bin, os.X_OK):
        return str(venv_bin)
    return f"{sys.executable} -m tube_scout.cli.main"


def _run(
    argv: list[str], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Invoke ``tube-scout collect ingest`` with the given argv tail."""
    full_argv = [_resolve_cli(), "collect", "ingest", *argv]
    return subprocess.run(  # noqa: S603 — argv built from internal constants
        full_argv,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        cwd=str(REPO_ROOT),
        env=env if env is not None else os.environ.copy(),
    )


def test_department_alias_is_silent() -> None:
    """``--department`` (canonical) is recognised and emits no warning."""
    result = _run([
        "--department", "nursing",
        "--takeout-dir", _FAKE_TAKEOUT_DIR,
    ])
    assert "No such option: --department" not in result.stderr, result.stderr
    # No spec 021 deprecation warning lingers in the new build.
    assert "deprecated; use --department" not in result.stderr, result.stderr


def test_channel_alias_rejected_with_migration_hint() -> None:
    """FR-028 — ``--channel`` invocation must fail with the new hint."""
    result = _run([
        "--channel", "nursing",
        "--takeout-dir", _FAKE_TAKEOUT_DIR,
    ])
    assert result.returncode != 0, result.stdout + result.stderr
    combined = (result.stdout or "") + "\n" + (result.stderr or "")
    assert _USE_DEPARTMENT_PATTERN.search(combined), combined
