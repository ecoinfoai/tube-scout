"""T054 RED — Spec 024 Phase 7 / FR-028: `--channel` deprecation alias
정식 제거 (0.7.0 cutover).

Spec 021 introduced `--channel <alias>` as a *hidden, deprecated* typer
option that resolved to the canonical `--department <alias>` via
``tube_scout.cli._deprecation.resolve_alias``. Spec 024 Phase 7 removes
the alias entirely: callers that still pass `--channel` MUST receive a
hard error pointing at the new flag, not a silent fallback.

These tests pin down that contract for the two operator-facing entry
points (``admin add-department`` and ``collect ingest``) plus a generic
exit-code/message helper case that any other affected subcommand can
piggyback on.
"""

from __future__ import annotations

import re

import pytest
from typer.testing import CliRunner


_USE_DEPARTMENT_PATTERN: re.Pattern[str] = re.compile(
    r"Use `?--department`? instead", re.IGNORECASE
)


@pytest.fixture()
def runner() -> CliRunner:
    """A CliRunner that folds stdout + stderr into ``result.output`` so
    we can match the rejection text regardless of which stream typer
    chose for the message."""
    return CliRunner()


def _combined_output(result) -> str:
    """Return ``result.output`` (mixed stdout + stderr) for matching."""
    return result.output or ""


class TestAdminAddDepartmentRejectsChannelFlag:
    """FR-028 — `tube-scout admin add-department --channel nursing` MUST
    exit non-zero with a `Use --department instead` hint."""

    def test_admin_add_department_channel_flag_raises_typer_error(
        self, runner: CliRunner
    ) -> None:
        from tube_scout.cli.admin import admin_app

        result = runner.invoke(
            admin_app, ["add-department", "--channel", "nursing"]
        )
        assert result.exit_code != 0, (
            "admin add-department --channel must fail in 0.7.0 (spec 024 "
            f"FR-028); got exit_code={result.exit_code}, output={result.output!r}"
        )
        combined = _combined_output(result)
        assert _USE_DEPARTMENT_PATTERN.search(combined), combined


class TestCollectRejectsChannelFlag:
    """FR-028 — any `collect` subcommand that previously accepted
    `--channel` as a deprecated alias must now reject it outright."""

    def test_collect_channel_flag_raises_typer_error(
        self, runner: CliRunner
    ) -> None:
        from tube_scout.cli.main import app

        # ``collect ingest`` is the canonical Takeout entry point and
        # carries the alias on its argv surface (spec 021 closure
        # parity). Pass only `--channel` so we exercise the rejection
        # path even with no other args; typer parsing must short-circuit
        # before the function body runs.
        # ``--takeout-dir`` is required, so typer's "Missing option"
        # check would otherwise short-circuit before ``resolve_alias``
        # runs. Supply a placeholder path so parsing reaches the
        # callback body and the channel-removal rejection fires.
        result = runner.invoke(
            app,
            [
                "collect",
                "ingest",
                "--channel",
                "nursing",
                "--takeout-dir",
                "/tmp/nonexistent-takeout",
            ],
        )
        assert result.exit_code != 0, (
            "collect ingest --channel must fail in 0.7.0 (spec 024 "
            f"FR-028); got exit_code={result.exit_code}, output={result.output!r}"
        )
        combined = _combined_output(result)
        assert _USE_DEPARTMENT_PATTERN.search(combined), combined


class TestExitCodeAndMessageContract:
    """Generic contract — any caller that triggers the rejection must
    see a non-zero exit code and the byte-stable "Use --department"
    hint. We exercise this via ``admin status`` because it is the
    cheapest read-only entry point."""

    def test_exit_code_non_zero_with_use_department_message(
        self, runner: CliRunner
    ) -> None:
        from tube_scout.cli.admin import admin_app

        result = runner.invoke(admin_app, ["status", "--channel", "nursing"])
        assert result.exit_code != 0, result.output
        combined = _combined_output(result)
        assert _USE_DEPARTMENT_PATTERN.search(combined), combined
