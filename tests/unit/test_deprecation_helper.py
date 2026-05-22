"""Unit tests for ``tube_scout.cli._deprecation`` (spec 021 T007).

These tests pin down the resolve_alias / _emit_warning /
_quiet_flag_present contract from spec 021 (cli-options.md §3-5,
research.md R-1). Written RED before T008 lands the implementation.

Coverage:

- ``resolve_alias`` return value for the four (department, channel)
  presence quadrants.
- ``resolve_alias`` raises ``typer.Exit(code=2)`` on conflict and
  ``typer.BadParameter`` on absence — FR-005 / FR-002.
- ``_emit_warning`` writes the byte-identical FR-003 line to stderr
  and honors both suppress paths (FR-004 + SC-003).
- ``_quiet_flag_present`` direct behavior on ``sys.argv``.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator

import pytest
import typer

from tube_scout.cli._deprecation import (
    _emit_warning,
    _quiet_flag_present,
    resolve_alias,
)

EXPECTED_WARNING: str = (
    "--channel is deprecated; use --department instead. "
    "Removal scheduled for 0.7.0.\n"
)


@pytest.fixture(autouse=True)
def _isolate_env_and_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Default state: env var absent, argv has no --quiet flag.

    Individual tests opt back into either by re-setting via the same
    monkeypatch fixture (pytest re-uses the same instance per test).
    """
    monkeypatch.delenv("TUBE_SCOUT_NO_DEPRECATION_WARN", raising=False)
    monkeypatch.setattr(sys, "argv", ["tube-scout", "collect", "ingest"])
    yield


class TestResolveAliasHappyPath:
    """Cases where exactly one of (department, channel) is set."""

    def test_department_only_returns_value(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        result = resolve_alias(department="nursing", channel=None)
        assert result == "nursing"
        captured = capsys.readouterr()
        assert captured.err == ""
        assert captured.out == ""

    def test_channel_only_returns_value(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        result = resolve_alias(department=None, channel="nursing")
        assert result == "nursing"

    def test_channel_only_emits_warning(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        resolve_alias(department=None, channel="nursing")
        captured = capsys.readouterr()
        assert captured.err == EXPECTED_WARNING


class TestResolveAliasConflict:
    """FR-005 — both options together is an error, regardless of value."""

    def test_both_provided_raises_exit_2(self) -> None:
        with pytest.raises(typer.Exit) as exc_info:
            resolve_alias(department="x", channel="y")
        assert exc_info.value.exit_code == 2

    def test_both_provided_writes_conflict_error_to_stderr(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(typer.Exit):
            resolve_alias(department="x", channel="y")
        captured = capsys.readouterr()
        assert "--channel" in captured.err
        assert "--department" in captured.err

    def test_both_same_value_still_conflicts(self) -> None:
        with pytest.raises(typer.Exit) as exc_info:
            resolve_alias(department="x", channel="x")
        assert exc_info.value.exit_code == 2


class TestResolveAliasMissing:
    """FR-002 — at least one of the two options is required."""

    def test_neither_provided_raises_bad_parameter(self) -> None:
        with pytest.raises(typer.BadParameter):
            resolve_alias(department=None, channel=None)


class TestWarningSuppress:
    """FR-004 — env var or --quiet suppresses the warning line."""

    def test_warning_suppressed_by_env_var(
        self,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TUBE_SCOUT_NO_DEPRECATION_WARN", "1")
        resolve_alias(department=None, channel="nursing")
        captured = capsys.readouterr()
        assert captured.err == ""

    def test_warning_not_suppressed_by_env_var_value_other_than_1(
        self,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TUBE_SCOUT_NO_DEPRECATION_WARN", "true")
        resolve_alias(department=None, channel="nursing")
        captured = capsys.readouterr()
        assert captured.err == EXPECTED_WARNING

    def test_warning_not_suppressed_by_env_var_zero(
        self,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TUBE_SCOUT_NO_DEPRECATION_WARN", "0")
        resolve_alias(department=None, channel="nursing")
        captured = capsys.readouterr()
        assert captured.err == EXPECTED_WARNING

    def test_warning_suppressed_by_quiet_in_sys_argv(
        self,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "tube-scout",
                "collect",
                "ingest",
                "--channel",
                "nursing",
                "--quiet",
            ],
        )
        resolve_alias(department=None, channel="nursing")
        captured = capsys.readouterr()
        assert captured.err == ""


class TestEmitWarningDirect:
    """Direct calls to _emit_warning with custom args."""

    def test_emit_warning_writes_expected_line(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _emit_warning(
            old_flag="--channel", new_flag="--department", removal="0.7.0"
        )
        captured = capsys.readouterr()
        assert captured.err == EXPECTED_WARNING

    def test_emit_warning_honors_custom_flags(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _emit_warning(
            old_flag="--old", new_flag="--new", removal="1.2.3"
        )
        captured = capsys.readouterr()
        assert captured.err == (
            "--old is deprecated; use --new instead. "
            "Removal scheduled for 1.2.3.\n"
        )


class TestQuietFlagPresent:
    """Direct behavior of the sys.argv probe."""

    def test_quiet_flag_present_when_present(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            sys, "argv", ["tube-scout", "collect", "ingest", "--quiet"]
        )
        assert _quiet_flag_present() is True

    def test_quiet_flag_absent_when_absent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            sys, "argv", ["tube-scout", "collect", "ingest"]
        )
        assert _quiet_flag_present() is False
