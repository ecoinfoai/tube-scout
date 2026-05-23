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

import json as _json
import sqlite3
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

    Returns the data root containing the department alias subdir. The
    layout follows spec 020 F-4 권위 경로: SQLite at
    ``02_analyze/content/content_reuse.db``, embeddings parquet at
    ``02_analyze/reuse/embeddings.parquet``.

    Spec 022 G-1 fix: the SQLite stub is bootstrapped to the v4
    baseline (``_schema_version`` row ``(spec-013, v4, _)`` + the v4
    required-table set) so that ``cli/reuse.py::analyze``'s idempotent
    ``migrate_to_v5`` call from T014 finds a legitimised v4 DB and
    advances cleanly instead of tripping ``MigrationPreconditionError``.
    Source of truth for the FR-002 v4 stamp is unchanged — only the
    fixture catches up with the new ingest contract.
    """
    import sqlite3

    data_root = tmp_path / "data"
    dept_dir = data_root / alias
    content_dir = dept_dir / "02_analyze" / "content"
    reuse_dir = dept_dir / "02_analyze" / "reuse"
    content_dir.mkdir(parents=True)
    reuse_dir.mkdir(parents=True)
    # SQLite + embeddings parquet stubs (cli-commands.md §2 input checks).
    db_path = content_dir / "content_reuse.db"
    conn = sqlite3.connect(str(db_path))
    try:
        # Minimal v4 base: the seven tables ``migrate.py::_REQUIRED_V4_TABLES``
        # checks before allowing the v5 advance. Column shapes are kept to
        # the smallest viable surface; the contract tests stub the
        # orchestrator with ``StubOrchestrator`` so the Rust worker never
        # actually reads from these tables.
        conn.executescript(
            """
            CREATE TABLE _schema_version (
                spec TEXT PRIMARY KEY,
                version TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            CREATE TABLE comparison_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                video_a_id TEXT,
                video_b_id TEXT
            );
            CREATE TABLE processing_status (
                video_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE audio_fingerprint (
                video_id TEXT PRIMARY KEY,
                fingerprint BLOB NOT NULL,
                duration REAL NOT NULL,
                extracted_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'fpcalc:1.6.0'
            );
            CREATE TABLE quality_results (
                video_id TEXT PRIMARY KEY,
                quality_score REAL
            );
            CREATE TABLE channel_metadata (
                channel_id TEXT PRIMARY KEY,
                channel_alias TEXT NOT NULL,
                source TEXT NOT NULL,
                ingested_at TEXT NOT NULL
            );
            CREATE TABLE video_metadata (
                video_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                ingested_at TEXT NOT NULL
            );
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-013', 'v4', '2026-05-23T00:00:00+00:00');
            PRAGMA user_version = 4;
            """
        )
        conn.commit()
    finally:
        conn.close()
    (reuse_dir / "embeddings.parquet").write_bytes(b"")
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


# ─── 6. T052 RED — `--since` / `--no-new-pair-nc2` incremental contract ─────
#
# cli-commands.md §1.1 (line 46-47, 53-54) + §2 (line 169-170) + spec.md
# FR-006/FR-007 govern incremental mode activation and the new-vs-new
# nC2 sub-pass toggle. T057 (Phase 4 impl) wires both options through
# to ``AnalysisInput`` (T017 already exposes the field surface).
#
# Each test patches ``reuse_orchestrator.run_analyze`` and asserts the
# orchestrator was invoked with the correctly-built ``AnalysisInput``.
# The ``AnalysisInput`` field names per ``models/reuse.py`` are:
#     mode: Literal["full", "incremental"]
#     since_ts: str | None
#     no_new_pair_nc2: bool
# Tests below pin those exact names — if T057 lands with a different
# field name, this contract will surface the mismatch.


def _success_stub(run_id_suffix: str) -> _StubRunOutcome:
    """Build a no-op success stub for tests that exercise option wiring.

    Args:
        run_id_suffix: 12-char suffix appended to the synthetic UUID so
            individual tests stay distinguishable in failure messages.

    Returns:
        A :class:`_StubRunOutcome` whose exit_code is ``0`` and whose
        report_path is empty — sufficient to drive the CLI past the
        orchestrator call without triggering report rendering branches.
    """
    return _StubRunOutcome(
        run_id=f"9e3a0000-0000-0000-0000-{run_id_suffix:>012s}",
        status="success",
        exit_code=0,
        pairs_total=0,
        pairs_high=0,
        pairs_medium=0,
        pairs_low=0,
        report_path="",
        reason="already_analyzed",  # short-circuits report rendering
    )


def _extract_analysis_input(mock_run_analyze) -> object:
    """Return the ``AnalysisInput`` instance the CLI passed to the orchestrator.

    ``run_analyze`` takes ``input`` as the first positional argument
    (see ``services/reuse_orchestrator.py`` line 124). The CLI in
    ``tube_scout.cli.reuse.analyze`` calls it positionally, so we
    read ``call_args.args[0]``.

    Args:
        mock_run_analyze: The patched ``run_analyze`` mock.

    Returns:
        The :class:`AnalysisInput` passed by the CLI.
    """
    assert mock_run_analyze.called, "CLI did not invoke run_analyze"
    call = mock_run_analyze.call_args
    if call.args:
        return call.args[0]
    return call.kwargs["input"]


def test_since_option_activates_incremental_mode(tmp_path: Path) -> None:
    """``--since YYYY-MM-DD`` must promote mode to ``"incremental"``.

    cli-commands.md §1.1 line 46-47 + FR-006: any operator-supplied
    ``--since`` flips the run from full to incremental and the parsed
    timestamp is forwarded to the orchestrator as ``since_ts``.
    """
    data_root = _make_department_dir(tmp_path)
    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=_success_stub("000000000010"),
    ) as mock_run_analyze:
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--since",
                "2026-05-10",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0, (
        f"--since with valid ISO date must succeed, got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    analysis_input = _extract_analysis_input(mock_run_analyze)
    assert analysis_input.mode == "incremental", (
        "AnalysisInput.mode must be 'incremental' when --since is supplied "
        f"(cli-commands.md §1.1, FR-006); got {analysis_input.mode!r}"
    )
    assert analysis_input.since_ts == "2026-05-10", (
        "AnalysisInput.since_ts must carry the parsed --since value verbatim "
        f"(cli-commands.md §1.1); got {analysis_input.since_ts!r}"
    )


def test_since_invalid_iso_8601_exits_2(tmp_path: Path) -> None:
    """Non-ISO-8601 ``--since`` value must exit 2 (cli-commands.md §2)."""
    data_root = _make_department_dir(tmp_path)
    result = _runner().invoke(
        app,
        [
            "reuse",
            "analyze",
            "--department",
            "nursing",
            "--since",
            "not-a-date",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 2, (
        "Invalid ISO-8601 --since must exit 2 per cli-commands.md §2 "
        f"(line 169-170); got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    combined = _combined_output(result)
    assert (
        "ISO-8601" in combined or "Invalid date" in combined or "invalid" in combined.lower()
    ), (
        "Error message must mention ISO-8601 / Invalid date per "
        f"cli-commands.md §4 (English operator messages); combined={combined!r}"
    )


def test_since_omitted_defaults_to_full_mode(tmp_path: Path) -> None:
    """No ``--since`` => mode='full', since_ts=None (cli-commands.md §1.1)."""
    data_root = _make_department_dir(tmp_path)
    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=_success_stub("000000000011"),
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
        f"Default invocation must succeed, got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    analysis_input = _extract_analysis_input(mock_run_analyze)
    assert analysis_input.mode == "full", (
        "AnalysisInput.mode must default to 'full' when --since is omitted "
        f"(cli-commands.md §1.1, FR-006); got {analysis_input.mode!r}"
    )
    assert analysis_input.since_ts is None, (
        "AnalysisInput.since_ts must be None in full mode "
        f"(cli-commands.md §1.1); got {analysis_input.since_ts!r}"
    )
    assert analysis_input.no_new_pair_nc2 is False, (
        "AnalysisInput.no_new_pair_nc2 must default to False "
        f"(cli-commands.md §1.1); got {analysis_input.no_new_pair_nc2!r}"
    )


def test_no_new_pair_nc2_flag_forwarded_to_orchestrator(tmp_path: Path) -> None:
    """``--no-new-pair-nc2`` must set ``AnalysisInput.no_new_pair_nc2=True``.

    cli-commands.md §1.1 line 53-54 + FR-007: in incremental mode the
    operator can opt out of the new-vs-new nC2 sub-pass. The flag is
    forwarded verbatim to the orchestrator as ``no_new_pair_nc2``.
    """
    data_root = _make_department_dir(tmp_path)
    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=_success_stub("000000000012"),
    ) as mock_run_analyze:
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--since",
                "2026-05-10",
                "--no-new-pair-nc2",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0, (
        f"--since + --no-new-pair-nc2 combo must succeed, got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    analysis_input = _extract_analysis_input(mock_run_analyze)
    assert analysis_input.mode == "incremental", (
        "AnalysisInput.mode must be 'incremental' when --since is supplied "
        f"(cli-commands.md §1.1); got {analysis_input.mode!r}"
    )
    assert analysis_input.no_new_pair_nc2 is True, (
        "AnalysisInput.no_new_pair_nc2 must be True when --no-new-pair-nc2 "
        f"is supplied (cli-commands.md §1.1 line 53-54, FR-007); "
        f"got {analysis_input.no_new_pair_nc2!r}"
    )


def test_no_new_pair_nc2_without_since_is_silent_no_op(tmp_path: Path) -> None:
    """``--no-new-pair-nc2`` without ``--since`` must be a silent no-op.

    cli-commands.md §1.1 does not forbid the combination explicitly.
    Operationally the flag is meaningless in full mode (no new-K pool
    exists). The chosen contract is **silent no-op**: CLI still exits
    0, mode='full', and the flag is forwarded as-is so the orchestrator
    can log / audit it but ignore it semantically.
    """
    data_root = _make_department_dir(tmp_path)
    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=_success_stub("000000000013"),
    ) as mock_run_analyze:
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--no-new-pair-nc2",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0, (
        "--no-new-pair-nc2 without --since must be silent no-op (exit 0), "
        f"got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    analysis_input = _extract_analysis_input(mock_run_analyze)
    assert analysis_input.mode == "full", (
        "AnalysisInput.mode must remain 'full' when --since is omitted, "
        f"even if --no-new-pair-nc2 is present; got {analysis_input.mode!r}"
    )
    assert analysis_input.no_new_pair_nc2 is True, (
        "AnalysisInput.no_new_pair_nc2 must still forward the flag (the "
        "orchestrator decides how to treat it in full mode); "
        f"got {analysis_input.no_new_pair_nc2!r}"
    )


def test_since_iso_date_with_time_component_parses(tmp_path: Path) -> None:
    """``--since 2026-05-10T15:30:00`` (full ISO-8601) must parse.

    cli-commands.md §2 line 170: regex
    ``YYYY-MM-DD[THH:MM:SS]`` — both shapes are valid.
    """
    data_root = _make_department_dir(tmp_path)
    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=_success_stub("000000000014"),
    ) as mock_run_analyze:
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--since",
                "2026-05-10T15:30:00",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0, (
        "Full ISO-8601 timestamp must parse per cli-commands.md §2, "
        f"got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    analysis_input = _extract_analysis_input(mock_run_analyze)
    assert analysis_input.since_ts == "2026-05-10T15:30:00", (
        "AnalysisInput.since_ts must carry the full timestamp verbatim "
        f"(cli-commands.md §2); got {analysis_input.since_ts!r}"
    )
    assert analysis_input.mode == "incremental", (
        f"mode must be 'incremental'; got {analysis_input.mode!r}"
    )


def test_since_propagates_to_orchestrator_audit_inputs(tmp_path: Path) -> None:
    """The ``AnalysisInput`` handed to the orchestrator carries mode+since.

    cli-commands.md §3 (audit log shape) requires the audit record to
    include ``mode`` and ``since`` columns. The orchestrator (T043) owns
    actual CSV emission; this contract test pins the *handoff* — i.e.
    that the orchestrator receives the right values so it can emit them
    truthfully. End-to-end CSV schema validation lives in T078.
    """
    data_root = _make_department_dir(tmp_path)
    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=_success_stub("000000000015"),
    ) as mock_run_analyze:
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                "nursing",
                "--since",
                "2026-05-10",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0, (
        f"Audit-input handoff test must succeed, got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    analysis_input = _extract_analysis_input(mock_run_analyze)
    # These two fields feed the audit row 'mode' + 'since' columns
    # (audit_writer.REUSE_ANALYZE_FIELDNAMES, cli-commands.md §3).
    assert analysis_input.mode == "incremental", (
        "Audit row 'mode' column derives from AnalysisInput.mode "
        f"(cli-commands.md §3); got {analysis_input.mode!r}"
    )
    assert analysis_input.since_ts == "2026-05-10", (
        "Audit row 'since' column derives from AnalysisInput.since_ts "
        f"(cli-commands.md §3); got {analysis_input.since_ts!r}"
    )


# ─── 7. T065 RED — `reuse status` + `reuse rebuild` action contract ────────
#
# cli-commands.md §1.2 (`reuse status`) + §1.3 (`reuse rebuild`).
# T073 (status) + T072 (rebuild) own the implementation. These tests
# stay RED until those tasks land:
#
# * `status` action does not exist on the Typer app yet → Typer surfaces
#   ``Usage: …`` + exit 2 instead of the documented run table.
# * `rebuild` action does not exist on the Typer app yet → same.
#
# Both actions are implemented as thin façades; the tests exercise the
# CLI surface (option parsing, dispatch shape) — not the orchestrator /
# DB internals, which are covered by T064 (integration) and the
# `reuse_db.list_runs` unit tests planned in T073.

def _seed_reuse_runs(tmp_path: Path, runs: list[dict[str, object]]) -> Path:
    """Materialise a minimal v5 reuse.db with operator-supplied rows.

    Schema fields are restricted to what ``reuse status`` needs to read
    per cli-commands.md §1.2: run_id, department, mode, status,
    started_at, ended_at, cosine_threshold, fp_distance_threshold,
    reason, resumable, total_pairs_planned, total_pairs_completed.

    Args:
        tmp_path: Test-scoped temp directory.
        runs: Iterable of column dicts. Missing columns default to NULL.

    Returns:
        Path to the data root containing the seeded department.
    """
    department = "nursing"
    data_root = tmp_path / "data"
    content_dir = data_root / department / "02_analyze" / "content"
    reuse_dir = data_root / department / "02_analyze" / "reuse"
    content_dir.mkdir(parents=True)
    reuse_dir.mkdir(parents=True)
    db_path = content_dir / "content_reuse.db"
    (reuse_dir / "embeddings.parquet").write_bytes(b"")

    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE _schema_version (
                spec       TEXT NOT NULL,
                version    TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                PRIMARY KEY (spec, version)
            );
            -- Spec 022 G-1: ``cli/reuse.py::status`` (T011) calls
            -- ``migrate_to_v5`` on entry, which requires both the v4
            -- spec stamp and the v4 required-table set even when the
            -- DB is already short-circuited to v5. Stamp both specs
            -- and add the minimal v4 base tables here so the migration
            -- runner finds a legitimised baseline before re-discovering
            -- the already-present ``reuse_runs`` table.
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-013', 'v4', datetime('now'));
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-019', 'v1', datetime('now'));
            CREATE TABLE comparison_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                video_a_id TEXT,
                video_b_id TEXT
            );
            CREATE TABLE processing_status (
                video_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE audio_fingerprint (
                video_id TEXT PRIMARY KEY,
                fingerprint BLOB NOT NULL,
                duration REAL NOT NULL,
                extracted_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'fpcalc:1.6.0'
            );
            CREATE TABLE quality_results (
                video_id TEXT PRIMARY KEY,
                quality_score REAL
            );
            CREATE TABLE channel_metadata (
                channel_id TEXT PRIMARY KEY,
                channel_alias TEXT NOT NULL,
                source TEXT NOT NULL,
                ingested_at TEXT NOT NULL
            );
            CREATE TABLE video_metadata (
                video_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                ingested_at TEXT NOT NULL
            );
            CREATE TABLE reuse_runs (
                run_id                  TEXT PRIMARY KEY,
                department              TEXT NOT NULL,
                mode                    TEXT NOT NULL,
                since_ts                TEXT,
                cosine_threshold        REAL NOT NULL,
                fp_distance_threshold   INTEGER NOT NULL,
                started_at              TEXT NOT NULL,
                ended_at                TEXT,
                status                  TEXT NOT NULL,
                reason                  TEXT,
                resumable               INTEGER NOT NULL DEFAULT 0,
                total_pairs_planned     INTEGER,
                total_pairs_completed   INTEGER,
                excluded_videos_count   INTEGER NOT NULL DEFAULT 0,
                worker_exit_code        INTEGER
            );
            """
        )
        for run in runs:
            conn.execute(
                """
                INSERT INTO reuse_runs (
                    run_id, department, mode, since_ts,
                    cosine_threshold, fp_distance_threshold,
                    started_at, ended_at, status, reason,
                    resumable, total_pairs_planned,
                    total_pairs_completed, excluded_videos_count,
                    worker_exit_code
                ) VALUES (
                    :run_id, :department, :mode, :since_ts,
                    :cosine_threshold, :fp_distance_threshold,
                    :started_at, :ended_at, :status, :reason,
                    :resumable, :total_pairs_planned,
                    :total_pairs_completed, :excluded_videos_count,
                    :worker_exit_code
                )
                """,
                {
                    "since_ts": None,
                    "ended_at": None,
                    "reason": None,
                    "resumable": 0,
                    "total_pairs_planned": 0,
                    "total_pairs_completed": 0,
                    "excluded_videos_count": 0,
                    "worker_exit_code": None,
                    **run,
                },
            )
        conn.commit()
    finally:
        conn.close()
    return data_root


def test_reuse_status_lists_runs_in_table_format(tmp_path: Path) -> None:
    """``tube-scout reuse status`` must surface a table with run rows.

    cli-commands.md §1.2 (line 111-149): default output is a Rich table
    showing ``run_id``, ``dept``, ``mode``, ``status``, pair progress,
    threshold, and ``started_at``. Two seeded rows must both appear.
    """
    data_root = _seed_reuse_runs(
        tmp_path,
        [
            {
                "run_id": "aaaa1111-aaaa-aaaa-aaaa-aaaa11110001",
                "department": "nursing",
                "mode": "full",
                "cosine_threshold": 0.55,
                "fp_distance_threshold": 50,
                "started_at": "2026-05-18T10:00:00",
                "status": "success",
                "total_pairs_planned": 10,
                "total_pairs_completed": 10,
            },
            {
                "run_id": "bbbb2222-bbbb-bbbb-bbbb-bbbb22220002",
                "department": "nursing",
                "mode": "incremental",
                "cosine_threshold": 0.55,
                "fp_distance_threshold": 50,
                "started_at": "2026-05-19T11:00:00",
                "status": "partial",
                "total_pairs_planned": 121000,
                "total_pairs_completed": 42000,
            },
        ],
    )
    result = _runner().invoke(
        app,
        ["reuse", "status", "--data-dir", str(data_root)],
    )
    assert result.exit_code == 0, (
        f"`reuse status` must exit 0 with no run-id filter "
        f"(cli-commands.md §1.2); got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    combined = _combined_output(result)
    # Short-form (first 4 hex chars) and full run_id are both valid
    # surface representations — cli-commands.md §1.2 shows ``9e3a...``
    # truncated form. Accept either.
    for short_uid in ("aaaa1111", "bbbb2222"):
        assert short_uid in combined, (
            f"Seeded run prefix {short_uid!r} missing from table output "
            f"(cli-commands.md §1.2); combined={combined!r}"
        )
    assert "nursing" in combined, (
        "Department column must be rendered (cli-commands.md §1.2 "
        f"table sample); combined={combined!r}"
    )
    assert "success" in combined and "partial" in combined, (
        "Status column must surface both seeded states "
        f"(cli-commands.md §1.2); combined={combined!r}"
    )


def test_reuse_status_filter_by_department_returns_subset(
    tmp_path: Path,
) -> None:
    """``--department <alias>`` must scope status output to that alias.

    cli-commands.md §1.2 line 119-120: optional department filter; when
    supplied, rows from other departments must not appear. We seed a
    second department row by hand so the filter has something to drop.
    """
    data_root = _seed_reuse_runs(
        tmp_path,
        [
            {
                "run_id": "cccc3333-cccc-cccc-cccc-cccc33330003",
                "department": "nursing",
                "mode": "full",
                "cosine_threshold": 0.55,
                "fp_distance_threshold": 50,
                "started_at": "2026-05-18T12:00:00",
                "status": "success",
            },
        ],
    )
    # Seed an additional non-nursing row in the same DB to verify the
    # filter excludes it. ``cli-commands.md §1.2`` scopes the query at
    # the reuse_runs.department column, not at the data/ directory tree,
    # so a single SQLite file is sufficient for the test.
    db_path = (
        data_root / "nursing" / "02_analyze" / "content" / "content_reuse.db"
    )
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            INSERT INTO reuse_runs (
                run_id, department, mode, cosine_threshold,
                fp_distance_threshold, started_at, status
            ) VALUES (
                'dddd4444-dddd-dddd-dddd-dddd44440004',
                'radiology', 'full', 0.55, 50,
                '2026-05-18T13:00:00', 'success'
            )
            """
        )
        conn.commit()
    finally:
        conn.close()

    result = _runner().invoke(
        app,
        [
            "reuse",
            "status",
            "--department",
            "nursing",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, (
        f"--department filter must exit 0; got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    combined = _combined_output(result)
    assert "cccc3333" in combined, (
        f"Nursing run must appear under --department nursing; "
        f"combined={combined!r}"
    )
    assert "dddd4444" not in combined and "radiology" not in combined, (
        "Non-nursing run must be filtered out (cli-commands.md §1.2 "
        f"line 119-120); combined={combined!r}"
    )


def test_reuse_status_specific_run_id_shows_detail(tmp_path: Path) -> None:
    """``--run-id <uuid>`` must render the run detail view.

    cli-commands.md §1.2 line 121-122: with ``--run-id`` the surface
    switches from list-of-runs to a single-run detail view exposing
    pair progress, reason, resumable flag, and the report path.
    """
    run_id = "eeee5555-eeee-eeee-eeee-eeee55550005"
    data_root = _seed_reuse_runs(
        tmp_path,
        [
            {
                "run_id": run_id,
                "department": "nursing",
                "mode": "full",
                "cosine_threshold": 0.55,
                "fp_distance_threshold": 50,
                "started_at": "2026-05-18T14:00:00",
                "ended_at": "2026-05-18T14:15:00",
                "status": "partial",
                "reason": "worker_terminated",
                "resumable": 1,
                "total_pairs_planned": 100,
                "total_pairs_completed": 37,
                "worker_exit_code": 130,
            }
        ],
    )
    result = _runner().invoke(
        app,
        [
            "reuse",
            "status",
            "--run-id",
            run_id,
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, (
        f"--run-id must exit 0 when the run exists; got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    combined = _combined_output(result)
    # Detail view must expose progress + reason at minimum.
    assert run_id in combined or "eeee5555" in combined, (
        f"Detail view must echo the run_id; combined={combined!r}"
    )
    assert "worker_terminated" in combined, (
        "Detail view must surface the reason column "
        f"(cli-commands.md §1.2 line 121-122); combined={combined!r}"
    )
    assert "37" in combined and "100" in combined, (
        "Detail view must surface pair progress (37/100); "
        f"combined={combined!r}"
    )


def test_reuse_status_unknown_run_id_exits_2(tmp_path: Path) -> None:
    """``--run-id`` against a nonexistent UUID must exit 2.

    cli-commands.md §1.2 line 128-130: ``Exit codes`` row "2: 사용자
    오류 (run_id 미존재 등)".
    """
    data_root = _seed_reuse_runs(
        tmp_path,
        [
            {
                "run_id": "ffff6666-ffff-ffff-ffff-ffff66660006",
                "department": "nursing",
                "mode": "full",
                "cosine_threshold": 0.55,
                "fp_distance_threshold": 50,
                "started_at": "2026-05-18T15:00:00",
                "status": "success",
            }
        ],
    )
    result = _runner().invoke(
        app,
        [
            "reuse",
            "status",
            "--run-id",
            "deadbeef-dead-dead-dead-deadbeefdead",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 2, (
        "Unknown --run-id must exit 2 per cli-commands.md §1.2 line "
        f"128-130; got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    combined = _combined_output(result)
    # Guard against the false-GREEN where the `status` action does not
    # exist yet — Typer would emit "No such command 'status'" + exit 2.
    # The actual contract failure surface must name the missing run_id.
    assert "deadbeef" in combined or "run_id" in combined.lower(), (
        "Error message must name the missing run_id (cli-commands.md §4 "
        "English operator messages), not Typer's generic 'No such "
        f"command' fallthrough; combined={combined!r}"
    )


def test_reuse_status_format_json_outputs_machine_readable(
    tmp_path: Path,
) -> None:
    """``--format json`` must emit a parseable JSON document on stdout.

    cli-commands.md §1.2 line 123-124: ``--format <table|json>``; the
    JSON variant is for downstream tooling (pipelines, dashboards) and
    must therefore parse cleanly with :func:`json.loads`.
    """
    data_root = _seed_reuse_runs(
        tmp_path,
        [
            {
                "run_id": "11111111-1111-1111-1111-111111110007",
                "department": "nursing",
                "mode": "full",
                "cosine_threshold": 0.55,
                "fp_distance_threshold": 50,
                "started_at": "2026-05-18T16:00:00",
                "status": "success",
            }
        ],
    )
    result = _runner().invoke(
        app,
        [
            "reuse",
            "status",
            "--format",
            "json",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, (
        f"--format json must exit 0; got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    # The JSON payload is on stdout; stderr may carry informational
    # logs which are not part of the machine-readable contract.
    payload = _json.loads(result.output)
    assert isinstance(payload, (list, dict)), (
        "--format json must emit a JSON list or object "
        f"(cli-commands.md §1.2); got {type(payload).__name__}"
    )


def test_reuse_rebuild_is_alias_for_analyze_force(tmp_path: Path) -> None:
    """``reuse rebuild`` must delegate to the same orchestrator with ``force=True``.

    cli-commands.md §1.3 line 151-163: ``rebuild`` is the operator-
    facing alias for ``analyze --force``. They share the option surface
    and exit-code matrix; the only contract difference is the spelling.
    The test patches the orchestrator and asserts the
    :class:`AnalysisInput` passed to ``run_analyze`` carries
    ``force=True``.
    """
    data_root = _make_department_dir(tmp_path)
    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=_success_stub("000000000020"),
    ) as mock_run_analyze:
        result = _runner().invoke(
            app,
            [
                "reuse",
                "rebuild",
                "--department",
                "nursing",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0, (
        f"`reuse rebuild` must exit 0 on a clean stub; got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    analysis_input = _extract_analysis_input(mock_run_analyze)
    assert analysis_input.force is True, (
        "`reuse rebuild` must set AnalysisInput.force=True "
        f"(cli-commands.md §1.3 alias-of-analyze-force); "
        f"got force={analysis_input.force!r}"
    )


def test_reuse_rebuild_accepts_all_analyze_options(tmp_path: Path) -> None:
    """``reuse rebuild`` must accept the full ``analyze`` option surface.

    cli-commands.md §1.3 line 158-159: ``rebuild`` exposes the *same*
    options as ``analyze``. The test invokes rebuild with a mix of
    threshold + ``--since`` and asserts each value reaches the
    orchestrator's :class:`AnalysisInput` unchanged.
    """
    data_root = _make_department_dir(tmp_path)
    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        return_value=_success_stub("000000000021"),
    ) as mock_run_analyze:
        result = _runner().invoke(
            app,
            [
                "reuse",
                "rebuild",
                "--department",
                "nursing",
                "--cosine-threshold",
                "0.7",
                "--since",
                "2026-05-10",
                "--data-dir",
                str(data_root),
            ],
        )

    assert result.exit_code == 0, (
        f"`reuse rebuild` with full options must exit 0; got {result.exit_code}\n"
        f"output={result.output!r} stderr={result.stderr!r}"
    )
    analysis_input = _extract_analysis_input(mock_run_analyze)
    assert analysis_input.force is True, (
        "rebuild must still imply force=True even with other options "
        f"(cli-commands.md §1.3); got {analysis_input.force!r}"
    )
    assert analysis_input.cosine_threshold == pytest.approx(0.7), (
        "rebuild must forward --cosine-threshold unchanged; "
        f"got {analysis_input.cosine_threshold!r}"
    )
    assert analysis_input.mode == "incremental", (
        "rebuild must promote mode to 'incremental' when --since is "
        f"supplied (cli-commands.md §1.3 inherits §1.1 semantics); "
        f"got {analysis_input.mode!r}"
    )
    assert analysis_input.since_ts == "2026-05-10", (
        "rebuild must forward --since verbatim; "
        f"got {analysis_input.since_ts!r}"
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
    # T052 — incremental-mode contract extension
    "test_since_option_activates_incremental_mode",
    "test_since_invalid_iso_8601_exits_2",
    "test_since_omitted_defaults_to_full_mode",
    "test_no_new_pair_nc2_flag_forwarded_to_orchestrator",
    "test_no_new_pair_nc2_without_since_is_silent_no_op",
    "test_since_iso_date_with_time_component_parses",
    "test_since_propagates_to_orchestrator_audit_inputs",
    # T065 — `reuse status` + `reuse rebuild` action contract
    "test_reuse_status_lists_runs_in_table_format",
    "test_reuse_status_filter_by_department_returns_subset",
    "test_reuse_status_specific_run_id_shows_detail",
    "test_reuse_status_unknown_run_id_exits_2",
    "test_reuse_status_format_json_outputs_machine_readable",
    "test_reuse_rebuild_is_alias_for_analyze_force",
    "test_reuse_rebuild_accepts_all_analyze_options",
]


# Silence "unused import" linters for the dataclass / pytest imports;
# these are part of the contract surface even when not directly used by
# every test.
_ = pytest
