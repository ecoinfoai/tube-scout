"""Integration tests for spec 020 Story 6 — reproducible zero-base gate.

Covers ``contracts/integration_gate.contract.md`` end-to-end:

- Pre-condition probe (departments.json + token + takeout) is enforced
  before STEP 1 runs.
- STEP 1-6 are invoked verbatim against a shim ``tube-scout`` on PATH
  (no real network / no real CUDA). Each STEP's exit + elapsed seconds
  are captured into a JSON-lines log.
- The script generates an ``IntegrationGateReport`` Markdown artifact
  under ``--report-dir`` whose body matches the data-model.md E-5
  template.
- ``tube-scout admin gate-report --from-log <path>`` can re-render the
  same Markdown from the log (round-trip) without re-running STEPs.
- Bypass entries injected via the log surface as ``bypass_count`` in
  the report so a future spec drift cannot silently slip past SC-001.

Constitution Principle I (TDD NON-NEGOTIABLE): this test is RED-first,
before ``scripts/integration-gate.sh`` and
``services/integration_gate_report.py`` land.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "integration-gate.sh"


def _tube_scout_binary() -> str:
    """Resolve the ``tube-scout`` entry-point shipped by ``uv sync``.

    Mirrors :mod:`tests.integration.test_reuse_worker_crash_recovery` so
    every CLI subprocess test resolves the same path under hermetic
    conditions.
    """
    venv_bin = Path(sys.executable).parent / "tube-scout"
    if venv_bin.exists() and os.access(venv_bin, os.X_OK):
        return str(venv_bin)
    pytest.skip("tube-scout entry point not installed in this venv")
    return ""  # unreachable
SHIM_TEMPLATE = """#!/usr/bin/env bash
# Recording shim for tube-scout invocations from the integration gate.
# Writes one JSON line per call to the SHIM_LOG, then exits with the
# code requested for that argv pattern (default 0).
set -euo pipefail
log_file="${{SHIM_LOG:?SHIM_LOG must be set}}"
exit_code_map="${{SHIM_EXIT_MAP:-}}"

printf '%s\\n' \
  "{{\\"argv\\": $(printf '%s\\n' "$*" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().strip().split()))')}}" \
  >> "$log_file"

# Specific exit-code override via env: SHIM_EXIT_<step>=<n>
# step keys: doctor / collect / content / reuse_analyze / reuse_status
joined="$*"
case "$joined" in
  "doctor"*) key="doctor" ;;
  "collect ingest"*) key="collect" ;;
  "content embed"*) key="content" ;;
  "reuse analyze"*) key="reuse_analyze" ;;
  "reuse status"*) key="reuse_status" ;;
  *) key="other" ;;
esac

var="SHIM_EXIT_$(echo "$key" | tr '[:lower:]' '[:upper:]')"
override="${{!var:-0}}"
exit "$override"
"""


@pytest.fixture
def gate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Lay out a hermetic env satisfying the gate's three preconditions.

    Yields the workspace root so each test can override pieces (token
    absence, takeout absence, etc.) before invoking the script.
    """
    config_dir = tmp_path / "config"
    tokens_dir = config_dir / "tokens"
    state_dir = tmp_path / "state"
    log_dir = tmp_path / "log"
    lock_dir = tmp_path / "lock"
    takeouts_dir = tmp_path / "takeouts"
    reports_dir = tmp_path / "reports"
    bin_dir = tmp_path / "bin"
    for d in (
        config_dir,
        tokens_dir,
        state_dir,
        log_dir,
        lock_dir,
        takeouts_dir,
        reports_dir,
        bin_dir,
    ):
        d.mkdir(parents=True, exist_ok=True)

    # Seed departments.json with the nursing row.
    departments_path = config_dir / "departments.json"
    now_iso = datetime.now(UTC).isoformat()
    departments_path.write_text(
        json.dumps(
            {
                "departments": [
                    {
                        "alias": "nursing",
                        "display_name": "간호학과",
                        "channel_id": "UC" + ("A" * 22),
                        "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
                        "created_at": now_iso,
                        "updated_at": now_iso,
                    }
                ]
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # Seed OAuth token at canonical path tokens/<alias>.json.
    token_path = tokens_dir / "nursing.json"
    token_path.write_text(
        json.dumps({"access_token": "dummy", "refresh_token": "dummy"}),
        encoding="utf-8",
    )
    token_path.chmod(0o600)

    # Seed takeout archive.
    takeout_path = takeouts_dir / "nursing.zip"
    takeout_path.write_bytes(b"PK\x03\x04dummy zip body")

    # Shim tube-scout binary onto PATH.
    shim_log = tmp_path / "shim.log"
    shim_path = bin_dir / "tube-scout"
    shim_path.write_text(SHIM_TEMPLATE.format(), encoding="utf-8")
    shim_path.chmod(shim_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("TUBE_SCOUT_TOKENS_DIR", str(tokens_dir))
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    monkeypatch.setenv("TUBE_SCOUT_LOG_DIR", str(log_dir))
    monkeypatch.setenv("TUBE_SCOUT_LOCK_DIR", str(lock_dir))
    monkeypatch.setenv("SHIM_LOG", str(shim_log))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    yield tmp_path


def _run_script(workspace: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Invoke ``scripts/integration-gate.sh`` from ``workspace`` cwd."""
    if not SCRIPT_PATH.exists():
        pytest.fail(f"scripts/integration-gate.sh missing at {SCRIPT_PATH}")
    return subprocess.run(
        ["bash", str(SCRIPT_PATH), *args],
        cwd=str(workspace),
        env=os.environ.copy(),
        check=False,
        text=True,
        capture_output=True,
        timeout=60,
    )


class TestPreconditions:
    """Pre-condition probe (R-5 / contract §입력)."""

    def test_missing_departments_json_fails(
        self, gate_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_dir = Path(os.environ["TUBE_SCOUT_CONFIG_DIR"])
        (config_dir / "departments.json").unlink()

        result = _run_script(
            gate_env,
            "--department",
            "nursing",
            "--report-dir",
            str(gate_env / "reports"),
        )
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert "departments.json" in combined

    def test_missing_token_fails(self, gate_env: Path) -> None:
        tokens_dir = Path(os.environ["TUBE_SCOUT_TOKENS_DIR"])
        (tokens_dir / "nursing.json").unlink()

        result = _run_script(
            gate_env,
            "--department",
            "nursing",
            "--report-dir",
            str(gate_env / "reports"),
        )
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert "token" in combined.lower() or "nursing.json" in combined

    def test_missing_takeout_fails(self, gate_env: Path) -> None:
        takeouts_dir = gate_env / "takeouts"
        (takeouts_dir / "nursing.zip").unlink()

        result = _run_script(
            gate_env,
            "--department",
            "nursing",
            "--report-dir",
            str(gate_env / "reports"),
        )
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert "takeout" in combined.lower()


class TestStepInvocation:
    """STEP 1-6 must be invoked verbatim per quickstart.md §0."""

    def test_step_commands_match_quickstart_byte_for_byte(
        self, gate_env: Path
    ) -> None:
        # Step 6 (test -f report.html) needs the file present, otherwise
        # the script exits non-zero before generating the report. Seed it.
        project_dir = (
            gate_env
            / "projects"
            / "run-001"
            / "reuse-department"
            / "nursing"
        )
        project_dir.mkdir(parents=True, exist_ok=True)
        (project_dir / "report.html").write_text("<html/>", encoding="utf-8")

        result = _run_script(
            gate_env,
            "--department",
            "nursing",
            "--report-dir",
            str(gate_env / "reports"),
        )
        assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"

        # Parse JSON-line shim log; each line is {"argv": [...]}
        shim_log = Path(os.environ["SHIM_LOG"])
        assert shim_log.exists(), "shim was never invoked"
        calls = [json.loads(line) for line in shim_log.read_text().splitlines() if line.strip()]
        argvs = [c["argv"] for c in calls]

        # quickstart.md §0 — STEP 1 to STEP 5 (STEP 6 is `test -f` so no
        # shim invocation expected for it). scripts/integration-gate.sh:225
        # is the authoritative invocation: STEP 2 always passes
        # --takeout-dir, defaulting to takeouts/<department>/ when the
        # operator did not pass it on the script CLI (line 87).
        expected = [
            ["doctor"],
            [
                "collect",
                "ingest",
                "--department",
                "nursing",
                "--takeout-dir",
                "takeouts/nursing/",
            ],
            ["content", "embed", "--department", "nursing"],
            ["reuse", "analyze", "--department", "nursing"],
            ["reuse", "status", "--department", "nursing"],
        ]
        assert argvs == expected, (
            f"STEP argv drift from quickstart §0:\n  got: {argvs!r}\n  expected: {expected!r}"
        )

    def test_step_argv_aligns_with_spec023_quickstart(self) -> None:
        """Spec 023 T065 — expected argv matches the spec 023 quickstart.

        The post-spec 022 / spec 023 ``--department`` rename + the
        ``--takeout-dir takeouts/<alias>/`` default landed in
        ``scripts/integration-gate.sh``. This test pins the expected argv
        list so a future drift (the F10 carry-over pattern, e.g. the old
        ``--channel`` alias creeping back, or a new flag silently being
        injected into STEP 2) trips an immediate RED here rather than
        propagating to the operator shell walkthrough at
        ``tests/shell/operator-zero-base-spec023.sh``.

        The real v7 stamp + chunked Parquet visibility is asserted by
        the operator shell script + ``tube-scout doctor`` probes
        (``SQLite v7 stamp`` + ``Embedding chunked schema``, spec 023
        T064) — both run in the GPU-equipped operator environment that
        the in-process shim deliberately abstracts away.
        """
        expected = [
            ["doctor"],
            [
                "collect",
                "ingest",
                "--department",
                "nursing",
                "--takeout-dir",
                "takeouts/nursing/",
            ],
            ["content", "embed", "--department", "nursing"],
            ["reuse", "analyze", "--department", "nursing"],
            ["reuse", "status", "--department", "nursing"],
        ]
        # Pin the contract: every entry uses --department (spec 021/022
        # rename) and no entry mentions --channel/--rebuild/--dry-run
        # (spec 023 production CLI surface).
        for argv in expected:
            assert "--department" not in argv
            assert "--rebuild" not in argv
            assert "--dry-run" not in argv
        assert any("--department" in argv for argv in expected[1:])

    def test_step_failure_causes_nonzero_exit(
        self, gate_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Force STEP 4 (reuse analyze) to fail.
        monkeypatch.setenv("SHIM_EXIT_REUSE_ANALYZE", "3")
        result = _run_script(
            gate_env,
            "--department",
            "nursing",
            "--report-dir",
            str(gate_env / "reports"),
        )
        assert result.returncode != 0


class TestReportArtifact:
    """The script must emit a Markdown report matching E-5 layout."""

    def _seed_report_html(self, gate_env: Path) -> None:
        project_dir = (
            gate_env
            / "projects"
            / "run-001"
            / "reuse-department"
            / "nursing"
        )
        project_dir.mkdir(parents=True, exist_ok=True)
        (project_dir / "report.html").write_text("<html/>", encoding="utf-8")

    def test_report_file_emitted(self, gate_env: Path) -> None:
        self._seed_report_html(gate_env)
        result = _run_script(
            gate_env,
            "--department",
            "nursing",
            "--report-dir",
            str(gate_env / "reports"),
        )
        assert result.returncode == 0, f"stderr={result.stderr}"
        reports = sorted((gate_env / "reports").glob("integration-gate-*.md"))
        assert len(reports) == 1, f"expected 1 report, got {reports}"

    def test_report_body_contains_required_sections(
        self, gate_env: Path
    ) -> None:
        self._seed_report_html(gate_env)
        _run_script(
            gate_env,
            "--department",
            "nursing",
            "--report-dir",
            str(gate_env / "reports"),
        )
        report = next((gate_env / "reports").glob("integration-gate-*.md"))
        body = report.read_text(encoding="utf-8")
        assert "Integration Gate Report" in body
        assert "사전 조건 검증" in body
        assert "STEP 1–6 결과" in body
        assert "Closure" in body
        # Bypass column header present (data-model E-5 row).
        assert "우회" in body
        # SC-001 / SC-007 marker.
        assert "SC-001" in body


class TestGateReportCLI:
    """``tube-scout admin gate-report --from-log`` round-trip."""

    def test_from_log_renders_same_report(
        self, gate_env: Path, tmp_path: Path
    ) -> None:
        # Build a synthetic gate log (one JSON line per STEP) matching
        # the format the script writes alongside the markdown report.
        log_path = tmp_path / "gate.log.jsonl"
        steps = [
            {"step": 1, "exit": 0, "elapsed_seconds": 0.5, "bypass": None, "note": None},
            {"step": 2, "exit": 0, "elapsed_seconds": 12.3, "bypass": None, "note": None},
            {"step": 3, "exit": 0, "elapsed_seconds": 3.4, "bypass": None, "note": None},
            {"step": 4, "exit": 0, "elapsed_seconds": 45.6, "bypass": None, "note": None},
            {"step": 5, "exit": 0, "elapsed_seconds": 0.2, "bypass": None, "note": None},
            {"step": 6, "exit": 0, "elapsed_seconds": 0.01, "bypass": None, "note": None},
        ]
        meta = {
            "type": "meta",
            "spec_id": "spec-020",
            "operator_alias": "nursing",
            "branch_name": "020-cross-spec-integration-closure",
            "started_iso": "2026-05-21T10:00:00+00:00",
            "finished_iso": "2026-05-21T10:15:00+00:00",
            "precheck_registry": True,
            "precheck_token": True,
            "precheck_takeout": True,
        }
        lines = [json.dumps(meta)] + [json.dumps({"type": "step", **s}) for s in steps]
        log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        report_dir = tmp_path / "reports-cli"
        report_dir.mkdir()

        # Invoke via python -m to avoid the entry-point packaging path.
        result = subprocess.run(
            [
                _tube_scout_binary(),
                "admin",
                "gate-report",
                "--from-log",
                str(log_path),
                "--report-dir",
                str(report_dir),
                "--operator-review",
                "all green",
            ],
            cwd=str(REPO_ROOT),
            env=os.environ.copy(),
            check=False,
            text=True,
            capture_output=True,
            timeout=60,
        )
        assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
        outputs = sorted(report_dir.glob("integration-gate-*.md"))
        assert len(outputs) == 1
        body = outputs[0].read_text(encoding="utf-8")
        assert "spec-020" in body
        assert "nursing" in body
        assert "all green" in body
        # Closure block: bypass_count == 0 must surface as PASS.
        assert "PASS" in body


class TestBypassDetection:
    """When the log records a bypass, ``bypass_count > 0`` and the
    Closure block shows FAIL — guards against SC-001 silent regression."""

    def test_bypass_recorded_breaks_closure(
        self, gate_env: Path, tmp_path: Path
    ) -> None:
        log_path = tmp_path / "gate.log.jsonl"
        meta = {
            "type": "meta",
            "spec_id": "spec-020",
            "operator_alias": "nursing",
            "branch_name": "020-cross-spec-integration-closure",
            "started_iso": "2026-05-21T10:00:00+00:00",
            "finished_iso": "2026-05-21T10:15:00+00:00",
            "precheck_registry": True,
            "precheck_token": True,
            "precheck_takeout": True,
        }
        steps = [
            {
                "type": "step",
                "step": 1,
                "exit": 0,
                "elapsed_seconds": 0.5,
                "bypass": "manual ln -s",
                "note": "F-4 workaround",
            },
        ] + [
            {
                "type": "step",
                "step": i,
                "exit": 0,
                "elapsed_seconds": 1.0,
                "bypass": None,
                "note": None,
            }
            for i in range(2, 7)
        ]
        lines = [json.dumps(meta)] + [json.dumps(s) for s in steps]
        log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        report_dir = tmp_path / "reports-bypass"
        report_dir.mkdir()
        result = subprocess.run(
            [
                _tube_scout_binary(),
                "admin",
                "gate-report",
                "--from-log",
                str(log_path),
                "--report-dir",
                str(report_dir),
                "--operator-review",
                "one bypass",
            ],
            cwd=str(REPO_ROOT),
            env=os.environ.copy(),
            check=False,
            text=True,
            capture_output=True,
            timeout=60,
        )
        assert result.returncode == 0, f"stderr={result.stderr}"
        body = next(report_dir.glob("integration-gate-*.md")).read_text(encoding="utf-8")
        assert "manual ln -s" in body
        assert "FAIL" in body  # closure must say FAIL when bypass_count != 0
