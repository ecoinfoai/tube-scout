"""Contract tests for symmetric ``--department`` API across collect commands.

Spec 009 (T029) originally asserted ``--channel`` symmetry. Spec 021
introduced ``--department`` as the canonical name with ``--channel`` as
a deprecation alias. Spec 024 Phase 7 removed the alias entirely; this
file was rewritten then so the symmetric-help assertion targets
``--department`` and the invalid-alias path uses the canonical flag.
"""

from __future__ import annotations

import re

import pytest
from typer.testing import CliRunner

from tube_scout.cli.main import app

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences so token matches survive rich coloring.

    CI runners set FORCE_COLOR, which makes typer/rich split the literal
    "--channel" into separate ANSI-wrapped dashes ("--" → "\\x1b[36m-\\x1b[0m\\x1b[36m-channel\\x1b[0m").
    A plain substring match on result.output then fails even though the
    option is rendered. Stripping ANSI codes before the assertion keeps
    the test environment-agnostic.
    """
    return _ANSI_RE.sub("", text)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


SUBCOMMANDS = (
    "videos",
    "transcripts",
    "comments",
    "retention",
    "analytics",
    "bulk",
    "all",
)


@pytest.mark.parametrize("subcmd", SUBCOMMANDS)
def test_subcommand_help_mentions_department_option(
    runner: CliRunner, subcmd: str
) -> None:
    """Every collect subcommand's --help text MUST mention --department."""
    result = runner.invoke(app, ["collect", subcmd, "--help"])
    assert result.exit_code == 0, f"--help failed for collect {subcmd}: {result.output}"
    assert "--department" in _strip_ansi(result.output), (
        f"collect {subcmd} --help does not mention --department option"
    )


@pytest.mark.parametrize(
    "subcmd",
    ["videos", "transcripts", "comments", "retention", "analytics"],
)
def test_subcommand_rejects_invalid_alias_format(
    runner: CliRunner, subcmd: str, tmp_path
) -> None:
    """Invalid alias (path traversal) MUST be rejected with non-zero exit."""
    args = [
        "collect",
        subcmd,
        "--department",
        "../evil",
        "--project-dir",
        str(tmp_path / "projects"),
        "--data-dir",
        str(tmp_path / "data"),
    ]
    if subcmd == "bulk":
        args.extend(["--report-type", "channel_basic_a2"])
    result = runner.invoke(app, args)
    assert result.exit_code != 0, f"collect {subcmd} accepted invalid alias '../evil'"
