"""Unit tests for ``tube_scout.cli._deprecation`` post-0.7.0 cutover.

Spec 024 Phase 7 (FR-028) removed the ``--channel`` deprecation alias.
The resolver helper kept the same signature so the 30+ call sites keep
working, but the semantics flipped: passing ``channel != None`` now
raises ``typer.BadParameter`` with the "Use ``--department`` instead"
migration hint instead of silently falling back to the legacy value.

Spec 021 era tests (``test_channel_only_returns_value``,
``test_warning_suppressed_by_env_var``, etc.) were rewritten in this
file when the cutover landed — see migration guide
``docs/migration-channel-to-department.md``.
"""

from __future__ import annotations

import pytest
import typer

from tube_scout.cli._deprecation import (
    _emit_warning,
    _quiet_flag_present,
    resolve_alias,
)


class TestResolveAliasHappyPath:
    """Spec 024 happy path — ``--department`` is the only accepted form."""

    def test_department_only_returns_value(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        result = resolve_alias(department="nursing", channel=None)
        assert result == "nursing"
        captured = capsys.readouterr()
        assert captured.err == ""
        assert captured.out == ""


class TestResolveAliasRejectsChannel:
    """FR-028 — the legacy ``--channel`` alias is rejected outright."""

    def test_channel_only_raises_bad_parameter(self) -> None:
        with pytest.raises(typer.BadParameter) as exc_info:
            resolve_alias(department=None, channel="nursing")
        assert "Use `--department` instead" in str(exc_info.value)

    def test_channel_only_message_mentions_removal_version(self) -> None:
        with pytest.raises(typer.BadParameter) as exc_info:
            resolve_alias(department=None, channel="nursing")
        assert "0.7.0" in str(exc_info.value)

    def test_both_provided_also_rejected(self) -> None:
        with pytest.raises(typer.BadParameter):
            resolve_alias(department="x", channel="y")


class TestResolveAliasMissing:
    """At least ``--department`` is required."""

    def test_neither_provided_raises_bad_parameter(self) -> None:
        with pytest.raises(typer.BadParameter):
            resolve_alias(department=None, channel=None)


class TestEmitWarningStillExists:
    """The legacy ``_emit_warning`` helper kept its signature even
    though the resolver no longer calls it — direct invocations from
    spec 021 era test scripts continue to behave."""

    def test_emit_warning_writes_expected_line(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _emit_warning(
            old_flag="--channel", new_flag="--department", removal="0.7.0"
        )
        captured = capsys.readouterr()
        assert "--channel" in captured.err
        assert "--department" in captured.err


class TestQuietFlagProbeUnchanged:
    """``_quiet_flag_present`` is unrelated to the cutover."""

    def test_quiet_flag_present_when_present(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sys

        monkeypatch.setattr(
            sys, "argv", ["tube-scout", "collect", "ingest", "--quiet"]
        )
        assert _quiet_flag_present() is True

    def test_quiet_flag_absent_when_absent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sys

        monkeypatch.setattr(
            sys, "argv", ["tube-scout", "collect", "ingest"]
        )
        assert _quiet_flag_present() is False
