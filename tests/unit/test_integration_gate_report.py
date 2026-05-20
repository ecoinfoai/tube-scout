"""Unit tests for ``StepResult`` + ``IntegrationGateReport`` (spec 020 T006).

Mirrors data-model.md E-5 and contracts/integration_gate.contract.md.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError


def _step(
    *,
    exit: int = 0,
    elapsed_seconds: float = 1.5,
    bypass: str | None = None,
    note: str | None = None,
) -> dict:
    return {
        "exit": exit,
        "elapsed_seconds": elapsed_seconds,
        "bypass": bypass,
        "note": note,
    }


def _report_payload(
    *,
    steps: list[dict] | None = None,
    started_iso: str | datetime | None = None,
    finished_iso: str | datetime | None = None,
) -> dict:
    if steps is None:
        steps = [_step() for _ in range(6)]
    return {
        "spec_id": "spec-020",
        "operator_alias": "nursing",
        "branch_name": "020-cross-spec-integration-closure",
        "started_iso": started_iso or "2026-05-20T10:00:00+00:00",
        "finished_iso": finished_iso or "2026-05-20T10:15:00+00:00",
        "precheck_registry": True,
        "precheck_token": True,
        "precheck_takeout": True,
        "steps": steps,
        "operator_review_text": "all green",
    }


class TestStepResult:
    def test_basic_construction(self) -> None:
        from tube_scout.models.integration_gate import StepResult

        s = StepResult(exit=0, elapsed_seconds=1.2)
        assert s.exit == 0
        assert s.elapsed_seconds == 1.2
        assert s.bypass is None
        assert s.note is None

    def test_with_bypass_and_note(self) -> None:
        from tube_scout.models.integration_gate import StepResult

        s = StepResult(
            exit=1,
            elapsed_seconds=0.4,
            bypass="manual symlink",
            note="F-4 workaround",
        )
        assert s.bypass == "manual symlink"
        assert s.note == "F-4 workaround"


class TestIntegrationGateReport:
    def test_all_six_steps_pass(self) -> None:
        from tube_scout.models.integration_gate import IntegrationGateReport

        report = IntegrationGateReport(**_report_payload())
        assert report.bypass_count == 0
        assert report.all_step_pass is True
        assert len(report.steps) == 6

    def test_one_step_failure_breaks_all_step_pass(self) -> None:
        from tube_scout.models.integration_gate import IntegrationGateReport

        steps = [_step() for _ in range(5)] + [_step(exit=1)]
        report = IntegrationGateReport(**_report_payload(steps=steps))
        assert report.all_step_pass is False
        assert report.bypass_count == 0

    def test_one_step_bypass_counted(self) -> None:
        from tube_scout.models.integration_gate import IntegrationGateReport

        steps = [_step(bypass="manual symlink")] + [_step() for _ in range(5)]
        report = IntegrationGateReport(**_report_payload(steps=steps))
        assert report.bypass_count == 1
        assert report.all_step_pass is True

    def test_multiple_bypasses_counted(self) -> None:
        from tube_scout.models.integration_gate import IntegrationGateReport

        steps = [
            _step(bypass="manual symlink"),
            _step(),
            _step(bypass="vim channels.json"),
            _step(),
            _step(bypass="manual INSERT _schema_version"),
            _step(),
        ]
        report = IntegrationGateReport(**_report_payload(steps=steps))
        assert report.bypass_count == 3

    @pytest.mark.parametrize("step_count", [0, 1, 5, 7, 10])
    def test_steps_must_be_exactly_six(self, step_count: int) -> None:
        from tube_scout.models.integration_gate import IntegrationGateReport

        bad_steps = [_step() for _ in range(step_count)]
        with pytest.raises(ValidationError, match="steps"):
            IntegrationGateReport(**_report_payload(steps=bad_steps))

    def test_iso_datetime_strings_parsed(self) -> None:
        from tube_scout.models.integration_gate import IntegrationGateReport

        report = IntegrationGateReport(
            **_report_payload(
                started_iso="2026-05-20T10:00:00+00:00",
                finished_iso="2026-05-20T10:30:00+00:00",
            )
        )
        assert isinstance(report.started_iso, datetime)
        assert isinstance(report.finished_iso, datetime)
        assert report.started_iso.tzinfo is not None

    def test_datetime_objects_accepted(self) -> None:
        from tube_scout.models.integration_gate import IntegrationGateReport

        start = datetime(2026, 5, 20, 10, 0, 0, tzinfo=UTC)
        end = datetime(2026, 5, 20, 10, 30, 0, tzinfo=UTC)
        report = IntegrationGateReport(
            **_report_payload(started_iso=start, finished_iso=end)
        )
        assert report.started_iso == start
        assert report.finished_iso == end
