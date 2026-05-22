"""T010 RED — contract tests for --channel → --department rename (spec 021 US1).

Parametrized across 5 representative CLI commands (one per command family):

1. ``collect ingest``    — collect family
2. ``content fingerprint`` — content family
3. ``admin update-department`` — admin family (NOT add-department, which
   has special --channel-id disambiguation handled by US3 T031-T035)
4. ``report content``    — report family
5. ``auth``              — auth family

Three contract verifications per command:

* **FR-001 / FR-002 surface** — ``--help`` exposes BOTH ``--department``
  and ``--channel`` option lines; the ``--channel`` line contains the
  exact substring ``(deprecated, removed in 0.7.0)``
  (contracts/cli-options.md §6).
* **FR-005 conflict** — invoking with both ``--channel x --department y``
  → exit code 2 and stderr mentions BOTH option names
  (contracts/cli-options.md §5).

The tests invoke the production ``tube-scout`` console script via
``subprocess.run`` so the full Typer entrypoint surface is exercised
(research.md R-2: "production CLI surface, not in-process Click
helpers").

RED EXPECTATION (T010 phase, before T012-T016 implementation lands):

* ``--help`` surface checks RED — ``--department`` is not yet declared
  on any of the 5 commands.
* Conflict checks RED — passing ``--department`` today yields typer's
  generic "No such option: --department" message which does NOT mention
  ``--channel``; the assertion that BOTH names appear in stderr fails.

T012 (collect.py), T013 (content.py), T014 (admin.py), T015 (report.py),
T016 (auth_cli.py) implement the rename + deprecation alias, after
which these tests GREEN.

References:
    specs/021-cli-vocabulary-consistency/contracts/cli-options.md §5, §6.
    specs/021-cli-vocabulary-consistency/spec.md FR-001/FR-002/FR-005.
    specs/021-cli-vocabulary-consistency/tasks.md T010.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT: Path = Path(__file__).resolve().parents[2]

#: Exact deprecation marker required in the ``--channel`` help text line
#: (contracts/cli-options.md §6 — FR-008 gate also keys off this string).
_DEPRECATION_HELP_MARKER = "(deprecated, removed in 0.7.0)"

#: The 5 representative commands. Each entry is (command-tokens, label).
#: ``label`` is a human-readable id used by pytest in the parametrize
#: report — keeps failures legible when one of N commands regresses.
_COMMANDS: list[tuple[tuple[str, ...], str]] = [
    (("collect", "ingest"), "collect-ingest"),
    (("content", "fingerprint"), "content-fingerprint"),
    (("admin", "update-department"), "admin-update-department"),
    (("report", "content"), "report-content"),
    (("auth",), "auth"),
]

#: Extra placeholder argv each command needs so the parser reaches the
#: ``resolve_alias`` step (instead of failing earlier on a missing
#: ``required`` option). Empty tuple = no extra placeholder needed.
_EXTRA_ARGS: dict[str, tuple[str, ...]] = {
    "collect-ingest": ("--takeout-dir", "/tmp/spec021-fixture-nonexistent"),
    "content-fingerprint": (),
    "admin-update-department": ("--display-name", "spec021-placeholder"),
    "report-content": (),
    "auth": (),
}


def _resolve_cli() -> str:
    """Locate the ``tube-scout`` console script for the test subprocess.

    Prefers the ``.venv/bin/tube-scout`` shipped by ``uv sync`` so the
    test is hermetic against the operator's ``$PATH``. Falls back to
    ``python -m tube_scout.cli.main`` if the script is unavailable.
    """
    venv_bin = Path(sys.executable).parent / "tube-scout"
    if venv_bin.exists() and os.access(venv_bin, os.X_OK):
        return str(venv_bin)
    return f"{sys.executable} -m tube_scout.cli.main"


def _run(argv: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Invoke a tube-scout subcommand and return the completed process.

    Always uses ``check=False`` because the test asserts on the exit
    code itself. ``timeout=30`` is well above the longest --help render
    (≈100ms) so a hang surfaces as a clean test failure.
    """
    return subprocess.run(  # noqa: S603 — argv is built from internal constants
        [_resolve_cli(), *argv],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        cwd=str(REPO_ROOT),
        env=env if env is not None else os.environ.copy(),
    )


@pytest.mark.parametrize(
    "cmd_tokens,label",
    _COMMANDS,
    ids=[label for _, label in _COMMANDS],
)
def test_help_exposes_department_option(
    cmd_tokens: tuple[str, ...], label: str
) -> None:
    """FR-001 — ``--help`` surface must list ``--department`` as an option.

    Spec 021 contracts/cli-options.md §6 mandates ``--department TEXT``
    is visible on every affected command. Pre-T012-T016 this assertion
    fails because the rename has not happened yet.
    """
    result = _run([*cmd_tokens, "--help"])

    assert result.returncode == 0, (
        f"[{label}] --help itself should exit 0; "
        f"got exit={result.returncode} stderr={result.stderr[:300]!r}"
    )
    assert "--department" in result.stdout, (
        f"[{label}] --department option missing from --help surface "
        f"(spec 021 FR-001). stdout head: {result.stdout[:500]!r}"
    )


@pytest.mark.parametrize(
    "cmd_tokens,label",
    _COMMANDS,
    ids=[label for _, label in _COMMANDS],
)
def test_help_exposes_channel_with_deprecation_marker(
    cmd_tokens: tuple[str, ...], label: str
) -> None:
    """FR-002 — ``--channel`` stays visible and marked as deprecated.

    Spec 021 contracts/cli-options.md §6 + clarification Q2 Option A
    require BOTH options visible (no ``hidden=True``) and the
    ``--channel`` line must contain the literal substring
    ``"(deprecated, removed in 0.7.0)"``. The FR-008 gate keys off this
    exact substring.

    Pre-T012-T016 the help line for ``--channel`` is the legacy
    "Channel alias" wording with no deprecation marker — RED.
    """
    result = _run([*cmd_tokens, "--help"])

    assert result.returncode == 0, (
        f"[{label}] --help itself should exit 0; "
        f"got exit={result.returncode}"
    )
    assert "--channel" in result.stdout, (
        f"[{label}] --channel option missing from --help surface; "
        f"the deprecation alias must remain visible. "
        f"stdout head: {result.stdout[:500]!r}"
    )
    assert _DEPRECATION_HELP_MARKER in result.stdout, (
        f"[{label}] --channel help text missing the deprecation marker "
        f"{_DEPRECATION_HELP_MARKER!r} (spec 021 FR-002 + contract §6). "
        f"stdout: {result.stdout!r}"
    )


@pytest.mark.parametrize(
    "cmd_tokens,label",
    _COMMANDS,
    ids=[label for _, label in _COMMANDS],
)
def test_conflict_both_options_exits_two(
    cmd_tokens: tuple[str, ...], label: str
) -> None:
    """FR-005 — passing both ``--channel`` and ``--department`` fails.

    Spec 021 contracts/cli-options.md §5 mandates:

    * exit code = 2,
    * stderr message names BOTH ``--channel`` and ``--department`` so
      the operator can resolve the ambiguity unambiguously.

    Pre-T012-T016 typer reports "No such option: --department" (because
    the canonical option does not exist yet) — the message mentions
    only ``--department``, so the "BOTH names in stderr" assertion
    fails. RED.
    """
    extra = _EXTRA_ARGS[label]
    argv = [
        *cmd_tokens,
        "--channel", "nursing",
        "--department", "nursing",
        *extra,
    ]
    result = _run(argv)

    assert result.returncode == 2, (
        f"[{label}] conflict invocation should exit 2; "
        f"got exit={result.returncode} stderr={result.stderr[:500]!r}"
    )
    assert "--channel" in result.stderr, (
        f"[{label}] conflict error must mention --channel "
        f"(spec 021 FR-005). stderr: {result.stderr!r}"
    )
    assert "--department" in result.stderr, (
        f"[{label}] conflict error must mention --department "
        f"(spec 021 FR-005). stderr: {result.stderr!r}"
    )
