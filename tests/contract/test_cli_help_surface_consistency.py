"""FR-008 — production CLI ``--help`` ↔ scripts/specs command line parity.

Spec 021 User Story 2 (P2) contract test. Walks ``scripts/*.sh`` and
``specs/*/quickstart.md``, extracts every executable ``tube-scout ...``
command line from fenced ``bash``/``sh``/``shell`` blocks, and confirms
that every long-form option (``--foo-bar``) referenced in those lines
is also advertised by the matching ``tube-scout <subcmd> --help``
surface. Mismatches are flagged with ``file:lineno`` + the offending
option set so reviewers can fix the doc-vs-CLI drift in one place.

The gate honours an opt-out marker
``<!-- speckit:deprecated-example -->`` placed on the *directly
preceding* non-blank line of a fenced block — that block is then
excluded from the check (used by migration-guide style documentation
that intentionally shows the legacy form).

Reference: ``contracts/help-surface-gate.md`` §3 (algorithm) and
``research.md`` R-2 (rationale + implementation sketch).
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
SPECS_DIR = REPO_ROOT / "specs"
TUBE_SCOUT_BIN = REPO_ROOT / ".venv" / "bin" / "tube-scout"

_FENCE_RE = re.compile(r"^\s*```(?:bash|sh|shell)\s*$")
_END_FENCE_RE = re.compile(r"^\s*```\s*$")
_DEPRECATED_MARKER_RE = re.compile(r"<!--\s*speckit:deprecated-example\s*-->")
_TUBE_SCOUT_CMD_RE = re.compile(r"^\s*tube-scout\s+(?P<rest>.+)$")
_OPTION_RE = re.compile(r"--[a-z][a-z0-9-]*")

# Some referenced commands document an env-var-only invocation
# ("TUBE_SCOUT_NO_DEPRECATION_WARN=1 tube-scout collect ingest ...");
# strip a leading ``FOO=bar`` assignment list so the subcommand parser
# still finds ``tube-scout`` at position 0 of the cleaned tokens.
_ENV_PREFIX_RE = re.compile(r"^\s*(?:[A-Z_][A-Z0-9_]*=\S+\s+)+")


def _strip_env_prefix(line: str) -> str:
    """Drop a leading ``FOO=bar BAR=baz`` env-var assignment block.

    The marker for the command body is the ``tube-scout`` token; this
    helper just normalises so the existing match regex can find it at
    the start of the cleaned string.
    """
    return _ENV_PREFIX_RE.sub("", line, count=1)


def iter_command_lines(path: Path) -> Iterator[tuple[int, str]]:
    """Yield (lineno, command) from executable command lines.

    For ``*.sh`` files the entire body is shell code, so every
    non-comment, non-blank line is a candidate. For ``*.md`` files
    (quickstart.md), commands live inside fenced ``bash``/``sh``/
    ``shell`` blocks; blocks whose directly preceding non-blank line
    carries the ``speckit:deprecated-example`` marker are skipped.

    The yielded command string is stripped of leading whitespace and
    any leading ``FOO=bar`` env-var assignment list, so the caller
    can run a single match against ``_TUBE_SCOUT_CMD_RE``.
    """
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".sh":
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.lstrip()
            if not stripped or stripped.startswith("#"):
                continue
            cleaned = _strip_env_prefix(line)
            m = _TUBE_SCOUT_CMD_RE.match(cleaned)
            if m:
                yield lineno, cleaned.strip()
        return

    # Markdown — fenced-block state machine.
    in_fence = False
    skip_block = False
    last_non_blank = ""
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not in_fence and _FENCE_RE.match(line):
            in_fence = True
            skip_block = bool(_DEPRECATED_MARKER_RE.search(last_non_blank))
            # The fence opener itself becomes the new last_non_blank so
            # the marker only protects the *immediately following*
            # block.
            last_non_blank = line
            continue
        if in_fence and _END_FENCE_RE.match(line):
            in_fence = False
            skip_block = False
            last_non_blank = line
            continue
        if in_fence and not skip_block:
            cleaned = _strip_env_prefix(line)
            m = _TUBE_SCOUT_CMD_RE.match(cleaned)
            if m:
                yield lineno, cleaned.strip()
        if line.strip():
            last_non_blank = line


_MAX_SUBCMD_DEPTH = 3


def _resolve_subcommand(cmd: str) -> list[str]:
    """Extract subcommand tokens from a ``tube-scout ...`` command line.

    Drops the leading ``tube-scout`` token, then collects up to
    :data:`_MAX_SUBCMD_DEPTH` non-option positional tokens (e.g.
    ``["content", "policy", "show"]``). Stops at the first
    ``-``-prefixed token because typer subcommands are always
    positional.

    Positional *values* (e.g. file paths, alias strings) appear after
    the subcommand chain, but since typer rejects extra positional
    tokens for non-group commands, the resolver only collects tokens
    that look like subcommand names — short, lowercase, optionally
    hyphenated (``[a-z][a-z0-9-]*``).
    """
    tokens = cmd.split()
    if len(tokens) < 2:
        return []
    subcmd_tokens: list[str] = []
    subcmd_name_re = re.compile(r"^[a-z][a-z0-9-]*$")
    for tok in tokens[1:]:
        if tok.startswith("-"):
            break
        if not subcmd_name_re.match(tok):
            # Stop at the first non-subcommand-shaped token (paths,
            # quoted aliases, etc.). Typer subcommand names are always
            # lowercase identifiers.
            break
        subcmd_tokens.append(tok)
        if len(subcmd_tokens) == _MAX_SUBCMD_DEPTH:
            break
    return subcmd_tokens


def _resolve_tube_scout_bin() -> str:
    """Return the tube-scout binary path, preferring the project ``.venv``.

    Falls back to PATH lookup so the gate works in CI environments that
    install the package into a different prefix.
    """
    if TUBE_SCOUT_BIN.exists():
        return str(TUBE_SCOUT_BIN)
    return "tube-scout"


_HELP_CACHE: dict[tuple[str, ...], set[str]] = {}


def extract_help_options(subcmd_tokens: list[str]) -> set[str]:
    """Run ``tube-scout <subcmd...> --help`` and return advertised options.

    Results are memoised across the parametrised test corpus so the
    subprocess fan-out stays under the contract's <30s budget.
    """
    key = tuple(subcmd_tokens)
    if key in _HELP_CACHE:
        return _HELP_CACHE[key]
    bin_path = _resolve_tube_scout_bin()
    result = subprocess.run(  # noqa: S603 — argv list, no shell
        [bin_path, *subcmd_tokens, "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env={**os.environ, "NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"},
    )
    # Both Rich-rendered tables and plain text expose ``--foo`` tokens
    # in the captured stdout; combine stdout + stderr defensively.
    surface = result.stdout + "\n" + result.stderr
    found = set(_OPTION_RE.findall(surface))
    _HELP_CACHE[key] = found
    return found


def _doc_paths() -> list[Path]:
    paths: list[Path] = []
    if SCRIPTS_DIR.exists():
        paths.extend(sorted(SCRIPTS_DIR.glob("*.sh")))
    if SPECS_DIR.exists():
        paths.extend(sorted(SPECS_DIR.glob("*/quickstart.md")))
    return paths


@pytest.mark.parametrize(
    "doc_path",
    _doc_paths(),
    ids=lambda p: str(p.relative_to(REPO_ROOT)),
)
def test_doc_options_subset_of_help(doc_path: Path) -> None:
    """Every option in doc command lines must appear in production ``--help``.

    A mismatch indicates one of:

    - the doc references a flag that no longer exists on the CLI;
    - the doc uses the deprecated alias outside of an
      ``<!-- speckit:deprecated-example -->`` block;
    - the CLI dropped a documented option without updating the doc.

    The failure message reports ``file:lineno`` and the missing option
    set, so the reviewer can locate and fix the drift directly.
    """
    if not doc_path.exists():
        pytest.skip(f"{doc_path} not present")
    if not TUBE_SCOUT_BIN.exists():
        pytest.skip(
            f"tube-scout binary not found at {TUBE_SCOUT_BIN}; "
            "the gate requires the project venv to be installed."
        )

    violations: list[str] = []
    for lineno, cmd in iter_command_lines(doc_path):
        used = set(_OPTION_RE.findall(cmd))
        if not used:
            continue
        subcmd_tokens = _resolve_subcommand(cmd)
        if not subcmd_tokens:
            continue
        # Try the deepest subcommand path first; if --help produces no
        # option surface (typer group with only subcommands), peel off
        # the trailing token and retry. This handles commands like
        # ``tube-scout content policy show --project ...`` where the
        # leaf is 3 tokens deep, AND ``tube-scout collect ingest --foo``
        # where the leaf is 2 tokens deep — without spawning extra
        # processes for the common case (cached lookup).
        attempt_tokens = list(subcmd_tokens)
        help_opts: set[str] = set()
        while attempt_tokens:
            help_opts = extract_help_options(attempt_tokens)
            if help_opts - {"--help"}:
                break
            attempt_tokens.pop()
        if not (help_opts - {"--help"}):
            violations.append(
                f"{doc_path.relative_to(REPO_ROOT)}:{lineno} — "
                f"`tube-scout {' '.join(subcmd_tokens)} --help` produced no "
                "option surface (dead pointer or import failure)."
            )
            continue
        missing = used - help_opts
        if missing:
            violations.append(
                f"{doc_path.relative_to(REPO_ROOT)}:{lineno} — options "
                f"{sorted(missing)} not in production "
                f"`tube-scout {' '.join(attempt_tokens)} --help` surface."
            )
    assert not violations, "\n".join(violations)


# Spec 025 T029 — explicit registration gate for the four data-lifecycle
# deletion subcommands. The parametrised doc-vs-help test above can only
# catch drift for command lines that already appear in a quickstart; this
# gate independently asserts the commands stay wired with their required
# options, even if the quickstart text is later edited away.
_SPEC_025_COMMANDS: tuple[tuple[list[str], tuple[str, ...]], ...] = (
    (["admin", "purge-video"], ("--reason", "--tier")),
    (["admin", "purge-professor"], ("--reason", "--tier")),
    (["admin", "retention-sweep"], ("--department",)),
    (["admin", "cleanup-source"], ("--department",)),
)


@pytest.mark.parametrize(
    ("subcmd_tokens", "required_options"),
    _SPEC_025_COMMANDS,
    ids=[" ".join(toks) for toks, _ in _SPEC_025_COMMANDS],
)
def test_spec_025_commands_registered(
    subcmd_tokens: list[str], required_options: tuple[str, ...]
) -> None:
    """Each spec 025 deletion subcommand exists and advertises its options.

    Runs ``tube-scout <subcmd> --help`` directly (exit 0) and confirms the
    contract-required long options appear in the help surface. A regression
    that unregisters a command or drops a required option FAILs here.
    """
    if not TUBE_SCOUT_BIN.exists():
        pytest.skip(
            f"tube-scout binary not found at {TUBE_SCOUT_BIN}; "
            "the gate requires the project venv to be installed."
        )

    bin_path = _resolve_tube_scout_bin()
    result = subprocess.run(  # noqa: S603 — argv list, no shell
        [bin_path, *subcmd_tokens, "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env={**os.environ, "NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"},
    )
    assert result.returncode == 0, (
        f"`tube-scout {' '.join(subcmd_tokens)} --help` exited "
        f"{result.returncode}\nstderr: {result.stderr}"
    )
    surface = set(_OPTION_RE.findall(result.stdout + "\n" + result.stderr))
    missing = set(required_options) - surface
    assert not missing, (
        f"`tube-scout {' '.join(subcmd_tokens)} --help` missing required "
        f"options {sorted(missing)}; surface had {sorted(surface)}"
    )
