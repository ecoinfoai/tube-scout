"""Integration-gate report models (spec 020 E-5, FR-017).

Captures the result of running ``scripts/integration-gate.sh`` end-to-end
against a single department. The Markdown artifact lives at
``reports/integration-gate-YYYYMMDD-HHMMSS.md`` (rendered by
``services.integration_gate_report`` from
``templates/integration_gate_report.md.j2``) and is committed alongside
each release as zero-base evidence of cross-spec wholeness.

Constitution II (Fail-Fast): the ``steps`` length is validated at
construction so a mistakenly-truncated rendering pipeline cannot produce
an under-specified report.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, model_validator

_EXPECTED_STEP_COUNT = 6


class StepResult(BaseModel):
    """Outcome of a single STEP in the zero-base integration gate.

    Mirrors the data-model.md E-5 ``StepResult`` block verbatim, including
    the ``bypass=None`` default that distinguishes "STEP ran cleanly" from
    "STEP needed an operator workaround".
    """

    exit: int
    elapsed_seconds: float
    bypass: str | None = None
    note: str | None = None


class IntegrationGateReport(BaseModel):
    """Aggregated report for one integration-gate run.

    Properties:
        bypass_count: How many STEPs needed an operator workaround.
            spec 020 closure requires this to be exactly 0 (SC-001).
        all_step_pass: True iff every STEP exited 0. Combined with
            ``bypass_count == 0`` this is the merge gate.
    """

    spec_id: str
    operator_alias: str
    branch_name: str
    started_iso: datetime
    finished_iso: datetime
    precheck_registry: bool
    precheck_token: bool
    precheck_takeout: bool
    steps: list[StepResult]
    operator_review_text: str

    @model_validator(mode="after")
    def _steps_must_be_exactly_six(self) -> IntegrationGateReport:
        if len(self.steps) != _EXPECTED_STEP_COUNT:
            raise ValueError(
                f"steps must contain exactly {_EXPECTED_STEP_COUNT} entries "
                f"(STEP 1-6 of the integration gate); got {len(self.steps)}"
            )
        return self

    @property
    def bypass_count(self) -> int:
        """Number of STEPs whose ``bypass`` field is not None."""
        return sum(1 for s in self.steps if s.bypass is not None)

    @property
    def all_step_pass(self) -> bool:
        """True iff every STEP exited 0."""
        return all(s.exit == 0 for s in self.steps)
