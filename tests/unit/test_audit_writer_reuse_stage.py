"""Unit tests for AuditWriter `reuse_analyze` stage (spec 019, T022 RED).

cli-commands.md §3 requires emitting one append-only CSV row per
`tube-scout reuse analyze` invocation, capturing the full execution
metadata (run_id, department, mode, thresholds, outcome, exit_code,
duration, pairs_completed, excluded_videos, report_path).

T023 (GREEN) will:

  - Add ``REUSE_ANALYZE_FIELDNAMES`` (15-column tuple).
  - Register the stage in ``STAGE_FIELDNAMES["reuse_analyze"]``.
  - Expose ``AuditWriter.append_reuse_analyze_row(row: dict) -> None``
    that writes to ``<project_dir>/01_collect/reuse_analyze_audit.csv``.
  - Validate the ``outcome`` field against ``REUSE_ANALYZE_OUTCOMES``
    (``{"success", "partial", "failed"}``) — the existing
    ``VALID_RESULTS`` vocabulary applies to ``result`` columns, not
    ``outcome``, so the new emitter must bypass that check.

These tests assert the surface above. They MUST fail with
``ImportError`` on ``REUSE_ANALYZE_FIELDNAMES`` (and on
``append_reuse_analyze_row``) until T023 lands.
"""

from __future__ import annotations

import csv
import json
import re


REQUIRED_FIELDS: tuple[str, ...] = (
    "ts",
    "stage",
    "run_id",
    "department",
    "mode",
    "since",
    "cosine_threshold",
    "fp_distance_threshold",
    "outcome",
    "reason",
    "exit_code",
    "duration_sec",
    "pairs_completed",
    "excluded_videos",
    "report_path",
)


def _recover_excluded_videos(serialized: str) -> list[str]:
    """Recover the excluded_videos list from its CSV-serialized form.

    T023 picks the serialization (JSON array vs semicolon-joined string).
    This helper accepts either so that the test asserts recoverability
    without locking T023's choice.

    Args:
        serialized: The raw value read from the CSV column.

    Returns:
        Parsed list of video IDs (empty list for an empty column).
    """
    if serialized == "":
        return []
    try:
        decoded = json.loads(serialized)
        if isinstance(decoded, list):
            return [str(x) for x in decoded]
    except (json.JSONDecodeError, ValueError):
        pass
    return [token for token in serialized.split(";") if token]


# ─── 1. Fieldnames constant matches cli-commands.md §3 ────────────────────────


def test_reuse_analyze_fieldnames_match_cli_commands_spec():
    """REUSE_ANALYZE_FIELDNAMES contains the full 15-column spec set."""
    from tube_scout.services.audit_writer import REUSE_ANALYZE_FIELDNAMES

    assert REUSE_ANALYZE_FIELDNAMES == REQUIRED_FIELDS, (
        "REUSE_ANALYZE_FIELDNAMES must match cli-commands.md §3 exactly "
        f"(order + names). Got: {REUSE_ANALYZE_FIELDNAMES!r}"
    )


def test_reuse_analyze_registered_in_stage_fieldnames():
    """STAGE_FIELDNAMES must register 'reuse_analyze' -> REUSE_ANALYZE_FIELDNAMES."""
    from tube_scout.services.audit_writer import (
        REUSE_ANALYZE_FIELDNAMES,
        STAGE_FIELDNAMES,
    )

    assert "reuse_analyze" in STAGE_FIELDNAMES, (
        "STAGE_FIELDNAMES must include 'reuse_analyze' so the generic "
        "append_row dispatcher can resolve the fieldnames."
    )
    assert STAGE_FIELDNAMES["reuse_analyze"] == REUSE_ANALYZE_FIELDNAMES


# ─── 2. Full successful run emits one row with all 15 fields populated ────────


def test_reuse_analyze_record_full_full_run_success(tmp_path):
    from tube_scout.services.audit_writer import (
        REUSE_ANALYZE_FIELDNAMES,
        AuditWriter,
    )

    writer = AuditWriter(tmp_path)
    row = {
        "ts": "2026-05-18T10:23:45.123456+00:00",
        "stage": "reuse_analyze",
        "run_id": "11111111-2222-3333-4444-555555555555",
        "department": "physical-therapy",
        "mode": "full",
        "since": "",
        "cosine_threshold": 0.55,
        "fp_distance_threshold": 50,
        "outcome": "success",
        "reason": "",
        "exit_code": 0,
        "duration_sec": 1823.4,
        "pairs_completed": 288345,
        "excluded_videos": [],
        "report_path": "/abs/path/to/index.html",
    }
    writer.append_reuse_analyze_row(row)

    csv_path = tmp_path / "01_collect" / "reuse_analyze_audit.csv"
    assert csv_path.exists(), (
        f"Expected reuse_analyze_audit.csv at {csv_path}, but file not "
        "created."
    )

    rows = list(csv.DictReader(csv_path.open()))
    assert len(rows) == 1
    assert list(rows[0].keys()) == list(REUSE_ANALYZE_FIELDNAMES)

    record = rows[0]
    assert record["stage"] == "reuse_analyze"
    assert record["run_id"] == "11111111-2222-3333-4444-555555555555"
    assert record["department"] == "physical-therapy"
    assert record["mode"] == "full"
    assert record["since"] == ""
    assert record["cosine_threshold"] == "0.55"
    assert record["fp_distance_threshold"] == "50"
    assert record["outcome"] == "success"
    assert record["exit_code"] == "0"
    assert record["duration_sec"] == "1823.4"
    assert record["pairs_completed"] == "288345"
    assert _recover_excluded_videos(record["excluded_videos"]) == []
    assert record["report_path"] == "/abs/path/to/index.html"


# ─── 3. Partial run with reason + excluded_videos round-trips ─────────────────


def test_reuse_analyze_record_partial_with_reason_and_excluded(tmp_path):
    from tube_scout.services.audit_writer import AuditWriter

    writer = AuditWriter(tmp_path)
    excluded = ["vid_aaaaaaa01", "vid_bbbbbbb02"]
    row = {
        "ts": "2026-05-18T11:00:00.000000+00:00",
        "stage": "reuse_analyze",
        "run_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "department": "nursing",
        "mode": "incremental",
        "since": "2026-05-10T00:00:00+09:00",
        "cosine_threshold": 0.60,
        "fp_distance_threshold": 40,
        "outcome": "partial",
        "reason": "worker_terminated",
        "exit_code": 10,
        "duration_sec": 412.7,
        "pairs_completed": 9123,
        "excluded_videos": excluded,
        "report_path": "/projects/job-007/reuse-department/nursing/index.html",
    }
    writer.append_reuse_analyze_row(row)

    csv_path = tmp_path / "01_collect" / "reuse_analyze_audit.csv"
    rows = list(csv.DictReader(csv_path.open()))
    assert len(rows) == 1
    record = rows[0]

    assert record["outcome"] == "partial"
    assert record["reason"] == "worker_terminated"
    assert record["exit_code"] == "10"
    assert record["mode"] == "incremental"
    assert record["since"] == "2026-05-10T00:00:00+09:00"
    # T023 picks serialization (json array vs ';'-join) — helper accepts both.
    assert _recover_excluded_videos(record["excluded_videos"]) == excluded


# ─── 4. Append-only — two calls produce two data rows, single header ──────────


def test_reuse_analyze_record_appends_when_called_twice(tmp_path):
    from tube_scout.services.audit_writer import AuditWriter

    writer = AuditWriter(tmp_path)
    base = {
        "ts": "2026-05-18T12:00:00.000000+00:00",
        "stage": "reuse_analyze",
        "run_id": "11111111-1111-1111-1111-111111111111",
        "department": "radiology",
        "mode": "full",
        "since": "",
        "cosine_threshold": 0.55,
        "fp_distance_threshold": 50,
        "outcome": "success",
        "reason": "",
        "exit_code": 0,
        "duration_sec": 1000.0,
        "pairs_completed": 1000,
        "excluded_videos": [],
        "report_path": "/r1/index.html",
    }
    writer.append_reuse_analyze_row(base)
    writer.append_reuse_analyze_row({
        **base,
        "run_id": "22222222-2222-2222-2222-222222222222",
        "report_path": "/r2/index.html",
    })

    csv_path = tmp_path / "01_collect" / "reuse_analyze_audit.csv"
    lines = csv_path.read_text().splitlines()
    header_count = sum(1 for line in lines if line.startswith("ts,"))
    assert header_count == 1, (
        f"Header must be written exactly once; got {header_count} header "
        f"lines in {lines!r}"
    )

    rows = list(csv.DictReader(csv_path.open()))
    assert len(rows) == 2
    assert rows[0]["run_id"] == "11111111-1111-1111-1111-111111111111"
    assert rows[1]["run_id"] == "22222222-2222-2222-2222-222222222222"
    assert rows[0]["report_path"] == "/r1/index.html"
    assert rows[1]["report_path"] == "/r2/index.html"


# ─── 5. ts column is ISO-8601 with 'T' separator ──────────────────────────────


def test_reuse_analyze_record_uses_timestamp_in_iso_format(tmp_path):
    from tube_scout.services.audit_writer import AuditWriter

    writer = AuditWriter(tmp_path)
    row = {
        "ts": "2026-05-18T10:23:45.123456+00:00",
        "stage": "reuse_analyze",
        "run_id": "33333333-3333-3333-3333-333333333333",
        "department": "dental-hygiene",
        "mode": "full",
        "since": "",
        "cosine_threshold": 0.55,
        "fp_distance_threshold": 50,
        "outcome": "success",
        "reason": "",
        "exit_code": 0,
        "duration_sec": 250.0,
        "pairs_completed": 500,
        "excluded_videos": [],
        "report_path": "/abs/index.html",
    }
    writer.append_reuse_analyze_row(row)

    csv_path = tmp_path / "01_collect" / "reuse_analyze_audit.csv"
    rows = list(csv.DictReader(csv_path.open()))
    assert len(rows) == 1
    ts = rows[0]["ts"]

    # ISO-8601 with 'T' date/time separator (RFC 3339 subset).
    iso_pattern = re.compile(
        r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"
        r"(\.\d+)?"
        r"(Z|[+-]\d{2}:?\d{2})?$"
    )
    assert iso_pattern.match(ts), (
        f"ts column must be ISO-8601 with 'T' separator; got {ts!r}"
    )
