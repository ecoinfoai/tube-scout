"""Rendering + atomic persistence for ``IntegrationGateReport`` (spec 020 T047).

The model itself lives in :mod:`tube_scout.models.integration_gate` (E-5).
This module attaches two side-effecting surfaces:

- :func:`render` — produce the Markdown body via the jinja2 template
  ``templates/integration_gate_report.md.j2``.
- :func:`write` — atomically persist the rendered body to
  ``<report_dir>/integration-gate-YYYYMMDD-HHMMSS.md`` using the same
  tempfile + fsync + os.replace pattern as
  :mod:`tube_scout.services.registry_writer`.

Constitution II (Fail-Fast): callers validate the
:class:`IntegrationGateReport` at the model boundary; the writer trusts
its already-validated input.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from tube_scout.models.integration_gate import IntegrationGateReport, StepResult

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
_TEMPLATE_NAME = "integration_gate_report.md.j2"


def _jinja_env() -> Environment:
    """Build a jinja2 ``Environment`` rooted at the templates dir."""
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(disabled_extensions=("j2", "md")),
        keep_trailing_newline=True,
    )


def render(report: IntegrationGateReport) -> str:
    """Render ``report`` to Markdown per data-model.md E-5.

    Args:
        report: A validated :class:`IntegrationGateReport` with exactly
            six step results.

    Returns:
        Markdown body string (UTF-8 capable).
    """
    env = _jinja_env()
    template = env.get_template(_TEMPLATE_NAME)
    s1, s2, s3, s4, s5, s6 = report.steps
    return template.render(
        session_date=report.started_iso.strftime("%Y-%m-%d"),
        spec_id=report.spec_id,
        operator_alias=report.operator_alias,
        branch_name=report.branch_name,
        started_iso=report.started_iso.isoformat(),
        finished_iso=report.finished_iso.isoformat(),
        precheck_registry=report.precheck_registry,
        precheck_token=report.precheck_token,
        precheck_takeout=report.precheck_takeout,
        step1=s1,
        step2=s2,
        step3=s3,
        step4=s4,
        step5=s5,
        step6=s6,
        bypass_count=report.bypass_count,
        all_step_pass=report.all_step_pass,
        operator_review_text=report.operator_review_text,
    )


def _atomic_write_text(path: Path, body: str) -> None:
    """Write ``body`` to ``path`` via tempfile + fsync + os.replace.

    Args:
        path: Destination file path. Parent dir is created if missing.
        body: UTF-8 string to persist.

    Raises:
        OSError: On filesystem errors (disk full, permission denied,
            etc.) — propagated so callers see the real problem rather
            than a silent partial write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".integration-gate.", suffix=".md.tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, str(path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            # intentional-skip: tmp may have been renamed before failure
            pass
        raise


def write(
    report: IntegrationGateReport,
    report_dir: Path,
    *,
    timestamp: datetime | None = None,
) -> Path:
    """Render and atomically persist a report under ``report_dir``.

    The filename follows the data-model.md E-5 convention
    ``integration-gate-YYYYMMDD-HHMMSS.md`` derived from
    ``report.started_iso`` (or ``timestamp`` if supplied — tests use
    this to make filenames deterministic).

    Args:
        report: The validated :class:`IntegrationGateReport`.
        report_dir: Directory to drop the Markdown artifact into.
        timestamp: Optional override for the filename timestamp; defaults
            to ``report.started_iso``.

    Returns:
        Path to the written Markdown file.
    """
    if not isinstance(report_dir, Path):
        raise TypeError(f"report_dir must be a Path, got {type(report_dir).__name__}")
    stamp = (timestamp or report.started_iso).strftime("%Y%m%d-%H%M%S")
    out_path = report_dir / f"integration-gate-{stamp}.md"
    body = render(report)
    _atomic_write_text(out_path, body)
    return out_path


def report_from_log(
    log_path: Path, *, operator_review_text: str = ""
) -> IntegrationGateReport:
    """Parse a gate JSON-lines log into an :class:`IntegrationGateReport`.

    Log format (one JSON object per line):

    - One ``{"type": "meta", ...}`` line with the report-level fields
      (``spec_id``, ``operator_alias``, ``branch_name``, ``started_iso``,
      ``finished_iso``, ``precheck_*``).
    - Six ``{"type": "step", "step": <1-6>, "exit": ..., ...}`` lines
      ordered by ``step``.

    Args:
        log_path: Path to the JSON-lines log written by
            ``scripts/integration-gate.sh``.
        operator_review_text: Free-form review note appended to the
            Closure section. Empty when the operator has not yet
            reviewed the run.

    Returns:
        A validated :class:`IntegrationGateReport`.

    Raises:
        FileNotFoundError: When ``log_path`` does not exist.
        ValueError: When the log is missing the meta line or does not
            contain exactly six step lines (Constitution II Fail-Fast —
            silent truncation must not produce a passing report).
    """
    if not log_path.exists():
        raise FileNotFoundError(f"gate log not found: {log_path}")
    meta: dict | None = None
    steps: list[StepResult] = []
    step_records: list[dict] = []
    for raw in log_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"gate log {log_path} contains malformed JSON line: {exc}"
            ) from exc
        kind = obj.get("type")
        if kind == "meta":
            meta = obj
        elif kind == "step":
            step_records.append(obj)
        else:
            raise ValueError(
                f"gate log {log_path}: unknown line type {kind!r} "
                f"(expected 'meta' or 'step')"
            )
    if meta is None:
        raise ValueError(f"gate log {log_path} has no 'meta' line")
    if len(step_records) != 6:
        raise ValueError(
            f"gate log {log_path}: expected 6 'step' lines, got {len(step_records)}"
        )
    step_records.sort(key=lambda r: r.get("step", 0))
    for rec in step_records:
        steps.append(
            StepResult(
                exit=int(rec["exit"]),
                elapsed_seconds=float(rec.get("elapsed_seconds", 0.0)),
                bypass=rec.get("bypass"),
                note=rec.get("note"),
            )
        )
    return IntegrationGateReport(
        spec_id=meta["spec_id"],
        operator_alias=meta["operator_alias"],
        branch_name=meta["branch_name"],
        started_iso=meta["started_iso"],
        finished_iso=meta["finished_iso"],
        precheck_registry=bool(meta.get("precheck_registry", False)),
        precheck_token=bool(meta.get("precheck_token", False)),
        precheck_takeout=bool(meta.get("precheck_takeout", False)),
        steps=steps,
        operator_review_text=operator_review_text,
    )
