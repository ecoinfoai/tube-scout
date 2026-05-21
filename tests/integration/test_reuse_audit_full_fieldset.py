"""T078 — audit fieldset cross-check on real analyze/rebuild runs.

T022 (`tests/unit/test_audit_writer_reuse_stage.py`) covers
``AuditWriter.append_reuse_analyze_row`` at the unit level by calling
the emitter directly. T078 extends that coverage to the integration
boundary: drive the real ``tube-scout reuse analyze`` and ``tube-scout
reuse rebuild`` CLIs against the ``dept_mini`` fixture and inspect the
``reuse_analyze_audit.csv`` they emit.

The contract asserted here is cli-commands.md §3 — every analyze /
rebuild invocation must append exactly one row to
``<project_dir>/01_collect/reuse_analyze_audit.csv`` with the full
15-column field set populated according to the success conventions in
that section (empty ``since`` for ``mode='full'``, empty ``reason`` on
clean success, ``outcome='success'``, ``exit_code='0'``,
``report_path`` ending in ``/index.html``).

Mirrors the invocation pattern from
``tests/integration/test_reuse_analyze_full.py`` (Typer ``CliRunner`` +
``monkeypatch.chdir`` into the synthetic fixture root) — no new
dependencies, and ``dept_mini`` synthesises fingerprints directly into
SQLite so neither ``fpcalc`` nor ``ffmpeg`` is required.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner

from tests.fixtures.dept_mini import DEPT_ALIAS, VIDEO_IDS, build_dept_mini
from tube_scout.cli.main import app
from tube_scout.services.audit_writer import REUSE_ANALYZE_FIELDNAMES

# ─── Constants ─────────────────────────────────────────────────────────────

_EXPECTED_PAIR_COUNT: Final[int] = len(VIDEO_IDS) * (len(VIDEO_IDS) - 1) // 2
# C(5, 2) == 10 — the full-mode dept_mini fixture evaluates every pair.

assert _EXPECTED_PAIR_COUNT == 10, (
    "fixture invariant: 5-video dept_mini must yield exactly 10 pairs"
)

# Columns that cli-commands.md §3 permits to be empty on a clean
# success-mode full run. Every other column in REUSE_ANALYZE_FIELDNAMES
# must carry a non-empty value (the test below enforces that).
_PERMITTED_EMPTY_COLUMNS_FULL_SUCCESS: Final[frozenset[str]] = frozenset({
    # mode='full' carries no --since (cli-commands.md §1.1 + §3).
    "since",
    # 'reason' is informational on success — empty when nothing notable
    # happened. cli-commands.md §3 row "reason" annotates this as
    # "empty when outcome='success' and no special branch was taken".
    "reason",
    # excluded_videos is serialized as "[]" (JSON empty array) by
    # AuditWriter for an empty list. We assert "[]" explicitly below,
    # so it is NOT in the "permitted empty" set.
})


# ─── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def dept_mini_cwd(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Materialise the dept_mini synthetic fixture once per module."""
    base = tmp_path_factory.mktemp("dept_mini_audit_root")
    build_dept_mini(base)
    return base


@pytest.fixture(scope="module")
def audit_csv_path(dept_mini_cwd: Path) -> Path:
    """Resolve the reuse_analyze_audit.csv emission path.

    The CLI passes ``project_dir=dept_dir`` (``data/<alias>/``) to the
    orchestrator (``src/tube_scout/cli/reuse.py:324``); ``AuditWriter``
    writes to ``<project_dir>/01_collect/reuse_analyze_audit.csv``
    (``src/tube_scout/services/audit_writer.py:231 + 410``).
    """
    return (
        dept_mini_cwd
        / "data"
        / DEPT_ALIAS
        / "01_collect"
        / "reuse_analyze_audit.csv"
    )


@pytest.fixture(scope="module")
def analyze_then_rebuild_result(
    dept_mini_cwd: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, object]:
    """Drive ``reuse analyze`` then ``reuse rebuild`` against the fixture.

    Two sequential CLI invocations produce two appended rows in the
    same ``reuse_analyze_audit.csv``. The fixture returns both exit
    codes plus the per-invocation output directories so downstream
    assertions can correlate row N with run N.
    """
    analyze_output = tmp_path_factory.mktemp("dept_mini_analyze_report")
    rebuild_output = tmp_path_factory.mktemp("dept_mini_rebuild_report")
    runner = CliRunner()

    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(dept_mini_cwd)
        analyze_result = runner.invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                DEPT_ALIAS,
                "--output-dir",
                str(analyze_output),
            ],
        )
        rebuild_result = runner.invoke(
            app,
            [
                "reuse",
                "rebuild",
                "--department",
                DEPT_ALIAS,
                "--output-dir",
                str(rebuild_output),
            ],
        )

    return {
        "analyze_exit": analyze_result.exit_code,
        "analyze_stdout": analyze_result.stdout,
        "rebuild_exit": rebuild_result.exit_code,
        "rebuild_stdout": rebuild_result.stdout,
        "analyze_output": analyze_output,
        "rebuild_output": rebuild_output,
    }


# ─── 1. analyze emits exactly one row with the full 15-column set ─────────


def test_analyze_emits_single_audit_row_with_full_fieldset(
    analyze_then_rebuild_result: dict[str, object],
    audit_csv_path: Path,
) -> None:
    """``reuse analyze`` must append exactly one row covering all 15 columns.

    Asserts that the CSV header matches ``REUSE_ANALYZE_FIELDNAMES``
    column-for-column (catches silent renames) and that every column
    not in ``_PERMITTED_EMPTY_COLUMNS_FULL_SUCCESS`` carries a non-empty
    value on a clean success.
    """
    assert analyze_then_rebuild_result["analyze_exit"] == 0, (
        "this test depends on the analyze command exiting cleanly; "
        f"exit={analyze_then_rebuild_result['analyze_exit']!r}\n"
        f"stdout={analyze_then_rebuild_result['analyze_stdout']!r}"
    )

    assert audit_csv_path.exists(), (
        f"reuse_analyze_audit.csv missing at {audit_csv_path}; "
        "the orchestrator (services/reuse_orchestrator.py:1069) must "
        "call AuditWriter.append_reuse_analyze_row on every run."
    )

    rows = _read_audit_rows(audit_csv_path, max_rows=1)
    assert len(rows) >= 1, (
        f"reuse_analyze_audit.csv at {audit_csv_path} has no data rows; "
        "cli-commands.md §3 requires one row per analyze invocation."
    )

    record = rows[0]
    # Header / column-set check — fails loudly if a column is silently
    # dropped or renamed in REUSE_ANALYZE_FIELDNAMES.
    assert set(record.keys()) == set(REUSE_ANALYZE_FIELDNAMES), (
        f"CSV column set must match REUSE_ANALYZE_FIELDNAMES exactly; "
        f"got {sorted(record.keys())!r}, "
        f"expected {sorted(REUSE_ANALYZE_FIELDNAMES)!r}"
    )

    # Every required column must be present.
    for column in REUSE_ANALYZE_FIELDNAMES:
        assert column in record, (
            f"Column {column!r} missing from reuse_analyze_audit.csv "
            f"(spec cli-commands.md §3, REUSE_ANALYZE_FIELDNAMES)."
        )

    # Non-empty enforcement for every column not in the permitted-empty
    # whitelist. excluded_videos becomes "[]" on an empty list (not "").
    for column, value in record.items():
        if column in _PERMITTED_EMPTY_COLUMNS_FULL_SUCCESS:
            continue
        assert value != "", (
            f"Column {column!r} unexpectedly empty in audit row; "
            f"cli-commands.md §3 only permits empty values for "
            f"{sorted(_PERMITTED_EMPTY_COLUMNS_FULL_SUCCESS)!r}. "
            f"Full row: {record!r}"
        )


# ─── 2. analyze row values match the cli-commands.md §3 success contract ──


def test_analyze_audit_row_values_match_success_contract(
    analyze_then_rebuild_result: dict[str, object],
    audit_csv_path: Path,
) -> None:
    """Each value in the analyze audit row must match the §3 contract.

    Verifies the cosmetic-but-load-bearing details: ``outcome``,
    ``mode``, ``exit_code``, ``pairs_completed`` (== C(5, 2) == 10),
    ``since`` (empty for full mode), ``excluded_videos`` (JSON ``[]``),
    and that ``report_path`` ends with ``/index.html``.
    """
    assert analyze_then_rebuild_result["analyze_exit"] == 0, (
        "this test depends on the analyze command exiting cleanly; "
        f"exit={analyze_then_rebuild_result['analyze_exit']!r}"
    )

    rows = _read_audit_rows(audit_csv_path, max_rows=1)
    record = rows[0]

    assert record["stage"] == "reuse_analyze", (
        f"stage column must be 'reuse_analyze'; got {record['stage']!r}"
    )
    assert record["department"] == DEPT_ALIAS, (
        f"department column must be {DEPT_ALIAS!r}; got {record['department']!r}"
    )
    assert record["mode"] == "full", (
        f"mode must be 'full' (no --since supplied); got {record['mode']!r}"
    )
    assert record["since"] == "", (
        f"since must be empty for mode='full'; got {record['since']!r}"
    )
    assert record["outcome"] == "success", (
        f"outcome must be 'success' on a clean run; got {record['outcome']!r}"
    )
    assert record["exit_code"] == "0", (
        f"exit_code must be '0' on success; got {record['exit_code']!r}"
    )
    assert record["pairs_completed"] == str(_EXPECTED_PAIR_COUNT), (
        f"pairs_completed must be {_EXPECTED_PAIR_COUNT} (== C(5, 2)); "
        f"got {record['pairs_completed']!r}"
    )
    assert record["excluded_videos"] == "[]", (
        f"excluded_videos must serialise to '[]' on an empty list; "
        f"got {record['excluded_videos']!r}"
    )
    assert record["report_path"].endswith("/index.html"), (
        f"report_path must end with '/index.html' (cli-commands.md §3); "
        f"got {record['report_path']!r}"
    )
    # run_id must be a non-empty token (UUID format is asserted by the
    # orchestrator's own unit tests — this test only checks "non-empty").
    assert record["run_id"], (
        f"run_id must be non-empty on every audit row; got {record['run_id']!r}"
    )


# ─── 3. rebuild appends a second row tagged as a force re-run ─────────────


def test_rebuild_appends_second_audit_row_with_full_fieldset(
    analyze_then_rebuild_result: dict[str, object],
    audit_csv_path: Path,
) -> None:
    """``reuse rebuild`` after a successful analyze must append row 2.

    cli-commands.md §1.3 defines ``rebuild`` as ``analyze --force``;
    §3 mandates the same 15-column audit emission. The rebuild row
    must carry ``outcome='success'`` with a distinct ``run_id`` from
    the first row (since ``--force`` bypasses the idempotency guard
    and creates a fresh run).
    """
    assert analyze_then_rebuild_result["rebuild_exit"] == 0, (
        "this test depends on the rebuild command exiting cleanly; "
        f"exit={analyze_then_rebuild_result['rebuild_exit']!r}\n"
        f"stdout={analyze_then_rebuild_result['rebuild_stdout']!r}"
    )

    rows = _read_audit_rows(audit_csv_path)
    assert len(rows) == 2, (
        f"reuse_analyze_audit.csv must hold exactly 2 rows after "
        f"analyze + rebuild; got {len(rows)} rows: {rows!r}"
    )

    rebuild_row = rows[1]

    # Same header / column-set guarantee as the analyze row.
    assert set(rebuild_row.keys()) == set(REUSE_ANALYZE_FIELDNAMES), (
        f"rebuild row column set must match REUSE_ANALYZE_FIELDNAMES; "
        f"got {sorted(rebuild_row.keys())!r}"
    )
    for column in REUSE_ANALYZE_FIELDNAMES:
        assert column in rebuild_row, (
            f"Column {column!r} missing from rebuild audit row."
        )

    # Non-empty enforcement (same conventions as the analyze row).
    for column, value in rebuild_row.items():
        if column in _PERMITTED_EMPTY_COLUMNS_FULL_SUCCESS:
            continue
        assert value != "", (
            f"Column {column!r} unexpectedly empty in rebuild audit row; "
            f"full row: {rebuild_row!r}"
        )

    # Success-contract values.
    assert rebuild_row["stage"] == "reuse_analyze"
    assert rebuild_row["department"] == DEPT_ALIAS
    assert rebuild_row["mode"] == "full"
    assert rebuild_row["since"] == ""
    assert rebuild_row["outcome"] == "success", (
        f"rebuild outcome must be 'success'; got {rebuild_row['outcome']!r}"
    )
    assert rebuild_row["exit_code"] == "0"
    assert rebuild_row["pairs_completed"] == str(_EXPECTED_PAIR_COUNT)
    assert rebuild_row["excluded_videos"] == "[]"
    assert rebuild_row["report_path"].endswith("/index.html")

    # Force re-run signature: the rebuild row's run_id must differ from
    # the original analyze row's (--force always allocates a fresh
    # run_id per reuse_orchestrator._lookup_existing_run).
    analyze_row = rows[0]
    assert rebuild_row["run_id"] != analyze_row["run_id"], (
        "rebuild must allocate a new run_id (--force bypasses the "
        f"idempotency guard); both rows share run_id={analyze_row['run_id']!r}."
    )


# ─── Helpers ──────────────────────────────────────────────────────────────


def _read_audit_rows(
    csv_path: Path, *, max_rows: int | None = None
) -> list[dict[str, str]]:
    """Read all rows from ``csv_path`` via :class:`csv.DictReader`.

    Args:
        csv_path: Path to the audit CSV file.
        max_rows: Optional cap on the number of rows returned. ``None``
            returns every data row.

    Returns:
        A list of row dicts in file order. Empty when the file is empty
        or contains only the header.
    """
    with csv_path.open(encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    if max_rows is not None:
        return rows[:max_rows]
    return rows
