"""T032 RED — contract tests for `tube-scout reuse analyze` CLI command.

Spec 019 (Phase 3, US1 MVP). Covers cli-commands.md §1.1:
  - Required `--department` argument
  - Boundary validation per cli-commands.md §2 (exit 2 on bad inputs)
  - Exit code matrix: 0 (success), 1 (failure), 2 (user error),
    4 (input_incomplete), 10 (worker terminated)
  - Help surface lists every documented option
  - stdout summary line format on success
  - Audit log emission via `reuse_analyze` stage (cli-commands.md §3)

RED expectation: every test fails at import time because
``tube_scout.cli.reuse`` does not yet exist. T046 will implement the
module and T047 will register the Typer subcommand.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner, Result

# The module under test does not exist yet (T046). Importing it at
# collection time produces the RED signal expected by the spec.
from tube_scout.cli import reuse as reuse_cli  # noqa: F401
from tube_scout.cli.main import app

# ─── Synthetic RunOutcome shape used in mocked success paths ────────────────


@dataclass
class _StubRunOutcome:
    """Shape of `reuse_orchestrator.run_analyze` return for CLI tests.

    T043 will define the real `RunOutcome` dataclass; this stub mirrors
    the fields the CLI surface needs in order to render the summary
    line documented in cli-commands.md §1.1.
    """

    run_id: str
    status: str
    exit_code: int
    pairs_total: int
    pairs_high: int
    pairs_medium: int
    pairs_low: int
    report_path: str
    reason: str | None = None


# ─── Fixture helpers ────────────────────────────────────────────────────────


def _make_department_dir(tmp_path: Path, alias: str = "nursing") -> Path:
    """Create the directory layout cli-commands.md §2 expects.

    Returns the data root containing the department alias subdir.
    """
    data_root = tmp_path / "data"
    dept_dir = data_root / alias
    analyze_dir = dept_dir / "02_analyze" / "reuse"
    analyze_dir.mkdir(parents=True)
    # SQLite + embeddings parquet stubs (cli-commands.md §2 input checks).
    (analyze_dir / "reuse.db").write_bytes(b"")
    (analyze_dir / "embeddings.parquet").write_bytes(b"")
    return data_root


def _runner() -> CliRunner:
    """Build a CliRunner.

    Newer typer/click (>=0.13 / >=8.2) dropped the ``mix_stderr`` kwarg
    in favour of always merging the streams. We construct the runner
    defensively so the contract test runs against either version. The
    individual tests use ``_combined_output(result)`` to read stderr
    content without tripping the ``stderr_separate=False`` ValueError
    that the merged-stream variant raises.
    """
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:
        return CliRunner()


def _combined_output(result: Result) -> str:
    """Return ``result.output + result.stderr`` across runner variants.

    On click >=8.2 / typer >=0.13 the streams are merged and accessing
    ``result.stderr`` raises ``ValueError``. We fall back to
    ``result.output`` (which already contains both streams) in that
    case so the contract assertions remain meaningful.
    """
    output = result.output or ""
    try:
        stderr = result.stderr or ""
    except ValueError:
        return output
    return output + stderr


# ─── 1. Required argument & input validation (exit 2) ──────────────────────


def test_reuse_analyze_requires_department_arg() -> None:
    """Missing `--department` must exit 2 (Typer's missing-option signal)."""
    result = _runner().invoke(app, ["reuse", "analyze"])
    assert result.exit_code == 2, (
        "Missing --department must exit 2 per cli-commands.md §1.1\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )


def test_reuse_analyze_rejects_unknown_department(tmp_path: Path) -> None:
    """Unknown department alias must exit 2 with English error message."""
    data_root = tmp_path / "data"
    data_root.mkdir()  # empty data/, alias does not exist under it
    result = _runner().invoke(
        app,
        [
            "reuse",
            "analyze",
            "--department",
            "nonexistent_dept",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 2, (
        "Unknown department must exit 2 per cli-commands.md §2\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    combined = _combined_output(result)
    assert "nonexistent_dept" in combined, (
        "Error message must name the missing alias (cli-commands.md §4)"
    )


def test_reuse_analyze_rejects_invalid_cosine_threshold(tmp_path: Path) -> None:
    """`--cosine-threshold` outside [0.0, 1.0] must exit 2."""
    data_root = _make_department_dir(tmp_path)
    result = _runner().invoke(
        app,
        [
            "reuse",
            "analyze",
            "--department",
            "nursing",
            "--cosine-threshold",
            "1.5",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 2, (
        "cosine threshold > 1.0 must exit 2 per cli-commands.md §2\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )


def test_reuse_analyze_rejects_negative_fp_distance_threshold(tmp_path: Path) -> None:
    """Negative `--fp-distance-threshold` must exit 2."""
    data_root = _make_department_dir(tmp_path)
    result = _runner().invoke(
        app,
        [
            "reuse",
            "analyze",
            "--department",
            "nursing",
            "--fp-distance-threshold",
            "-1",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 2, (
        "Negative fp-distance threshold must exit 2 per cli-commands.md §2\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )


def test_reuse_analyze_rejects_negative_top_n(tmp_path: Path) -> None:
    """Negative `--top-n` must exit 2 (0 is allowed = unbounded)."""
    data_root = _make_department_dir(tmp_path)
    result = _runner().invoke(
        app,
        [
            "reuse",
            "analyze",
            "--department",
            "nursing",
            "--top-n",
            "-5",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 2, (
        "Negative top-n must exit 2 per cli-commands.md §2\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )


# ─── 2. Help surface ────────────────────────────────────────────────────────


def test_reuse_analyze_help_includes_required_options() -> None:
    """`reuse analyze --help` must list every documented option."""
    result = _runner().invoke(app, ["reuse", "analyze", "--help"])
    assert result.exit_code == 0, (
        f"--help must exit 0\noutput={result.output!r}"
    )
    expected_options = [
        "--department",
        "--since",
        "--cosine-threshold",
        "--fp-distance-threshold",
        "--top-n",
        "--no-new-pair-nc2",
        "--force",
        "--output-dir",
    ]
    for opt in expected_options:
        assert opt in result.output, (
            f"--help must mention {opt} per cli-commands.md §1.1\n"
            f"help_output={result.output!r}"
        )


def test_reuse_subcommand_help_lists_actions() -> None:
    """`tube-scout reuse --help` must advertise the `analyze` action."""
    result = _runner().invoke(app, ["reuse", "--help"])
    assert result.exit_code == 0
    assert "analyze" in result.output, (
        "reuse subcommand group must expose the analyze action "
        "per cli-commands.md §1"
    )


# ─── 3. Success path — stdout summary line + audit emission ────────────────


def test_reuse_analyze_stdout_summary_line_on_success(tmp_path: Path) -> None:
    """On success, stdout must end with the documented summary line.

    cli-commands.md §1.1 summary line format:
      ``✅ analysis complete | run_id=<uuid> | pairs=<N> | high=<n> | \
        medium=<n> | low=<n> | report=<path>``
    """
    data_root = _make_department_dir(tmp_path)
    report_path = tmp_path / "report" / "index.html"
    report_path.parent.mkdir(parents=True)
    report_path.write_text("<html/>", encoding="utf-8")

    stub = _StubRunOutcome(
        run_id="9e3a0000-0000-0000-0000-000000000001",
        status="success",
        exit_code=0,
        pairs_total=120,
        pairs_high=2,
        pairs_medium=5,
        pairs_low=10,
        report_path=str(report_path),
    )

    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=stub,
    ):
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0, (
        f"Success path must exit 0, got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    last_line = [ln for ln in result.output.splitlines() if ln.strip()][-1]
    assert "analysis complete" in last_line, (
        "Summary line must contain 'analysis complete' "
        f"(cli-commands.md §1.1); last_line={last_line!r}"
    )
    assert "run_id=9e3a0000-0000-0000-0000-000000000001" in last_line
    assert "pairs=120" in last_line
    assert "high=2" in last_line
    assert "medium=5" in last_line
    assert "low=10" in last_line
    assert f"report={report_path}" in last_line


def test_reuse_analyze_emits_audit_record(tmp_path: Path) -> None:
    """A success run must emit one `reuse_analyze` audit row (cli-commands.md §3)."""
    data_root = _make_department_dir(tmp_path)
    report_path = tmp_path / "report" / "index.html"
    report_path.parent.mkdir(parents=True)
    report_path.write_text("<html/>", encoding="utf-8")

    stub = _StubRunOutcome(
        run_id="9e3a0000-0000-0000-0000-000000000002",
        status="success",
        exit_code=0,
        pairs_total=10,
        pairs_high=1,
        pairs_medium=0,
        pairs_low=0,
        report_path=str(report_path),
    )

    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=stub,
    ) as mock_run_analyze:
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0, (
        f"Success path must exit 0, got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    # The CLI must invoke the orchestrator — the orchestrator (T043) owns
    # `reuse_analyze` audit row emission per cli-commands.md §3.
    # End-to-end audit-row schema validation lives in T078.
    assert mock_run_analyze.called, (
        "CLI must delegate to reuse_orchestrator.run_analyze, which owns "
        "audit_writer.append_reuse_analyze_row emission per cli-commands.md §3"
    )


# ─── 4. Exit-code matrix beyond user-error (0/1/4/10) ──────────────────────


def test_reuse_analyze_exit_code_4_input_incomplete(tmp_path: Path) -> None:
    """Orchestrator returning partial/resumable=0 must surface exit 4."""
    data_root = _make_department_dir(tmp_path)
    stub = _StubRunOutcome(
        run_id="9e3a0000-0000-0000-0000-000000000003",
        status="partial",
        exit_code=4,
        pairs_total=0,
        pairs_high=0,
        pairs_medium=0,
        pairs_low=0,
        report_path="",
        reason="input_incomplete",
    )

    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=stub,
    ):
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 4, (
        "partial+resumable=0 must surface exit 4 per cli-commands.md §1.1\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )


def test_reuse_analyze_exit_code_10_worker_terminated(tmp_path: Path) -> None:
    """Orchestrator returning partial/resumable=1 + worker crash → exit 10."""
    data_root = _make_department_dir(tmp_path)
    stub = _StubRunOutcome(
        run_id="9e3a0000-0000-0000-0000-000000000004",
        status="partial",
        exit_code=10,
        pairs_total=42,
        pairs_high=0,
        pairs_medium=0,
        pairs_low=0,
        report_path="",
        reason="worker_terminated",
    )

    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=stub,
    ):
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 10, (
        "partial+resumable=1 + abnormal worker exit must surface exit 10 "
        "per cli-commands.md §1.1\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )


def test_reuse_analyze_exit_code_1_general_failure(tmp_path: Path) -> None:
    """Orchestrator returning status='failed' must surface exit 1."""
    data_root = _make_department_dir(tmp_path)
    stub = _StubRunOutcome(
        run_id="9e3a0000-0000-0000-0000-000000000005",
        status="failed",
        exit_code=1,
        pairs_total=0,
        pairs_high=0,
        pairs_medium=0,
        pairs_low=0,
        report_path="",
        reason="worker_internal_error",
    )

    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=stub,
    ):
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 1, (
        "status='failed' must surface exit 1 per cli-commands.md §1.1\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )


# ─── 5. Idempotent behavior surface ────────────────────────────────────────


def test_reuse_analyze_already_analyzed_message(tmp_path: Path) -> None:
    """When orchestrator reports a prior success, CLI must exit 0 with the documented message."""
    data_root = _make_department_dir(tmp_path)
    stub = _StubRunOutcome(
        run_id="9e3a0000-0000-0000-0000-000000000006",
        status="success",
        exit_code=0,
        pairs_total=0,
        pairs_high=0,
        pairs_medium=0,
        pairs_low=0,
        report_path="",
        reason="already_analyzed",
    )

    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=stub,
    ):
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0
    combined = _combined_output(result)
    assert "Already analyzed" in combined or "already" in combined.lower(), (
        "Idempotent success short-circuit must surface 'Already analyzed' "
        "per cli-commands.md §4\n"
        f"output={result.output!r}"
    )


# Compile-time sanity: pytest will import this module and find these tests.
# The import of ``tube_scout.cli.reuse`` at the top of this file is the
# primary RED signal — once T046 lands, the import resolves and the
# individual tests start executing against the real CLI surface.
__all__: list[str] = [
    "test_reuse_analyze_requires_department_arg",
    "test_reuse_analyze_rejects_unknown_department",
    "test_reuse_analyze_rejects_invalid_cosine_threshold",
    "test_reuse_analyze_rejects_negative_fp_distance_threshold",
    "test_reuse_analyze_rejects_negative_top_n",
    "test_reuse_analyze_help_includes_required_options",
    "test_reuse_subcommand_help_lists_actions",
    "test_reuse_analyze_stdout_summary_line_on_success",
    "test_reuse_analyze_emits_audit_record",
    "test_reuse_analyze_exit_code_4_input_incomplete",
    "test_reuse_analyze_exit_code_10_worker_terminated",
    "test_reuse_analyze_exit_code_1_general_failure",
    "test_reuse_analyze_already_analyzed_message",
]


# Silence "unused import" linters for the dataclass / pytest imports;
# these are part of the contract surface even when not directly used by
# every test.
_ = pytest
