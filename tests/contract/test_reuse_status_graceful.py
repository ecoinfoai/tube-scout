"""Contract test — FR-003 ``reuse status`` graceful fallback (spec 022).

``tube-scout reuse status --department <alias>`` is a *read-only* query
from the operator's perspective, so any of the three "empty state"
conditions below must exit 0 with a single-line guidance message and
zero raw traceback noise:

    (a) Pre-v5 schema (``MigrationPreconditionError``).
    (b) v5 schema present + ``reuse_runs`` rows = 0.
    (c) Legacy DB whose ``reuse_runs`` table is missing entirely
        (``sqlite3.OperationalError``).

The fourth scenario (v5 + ≥1 run rows) is a regression guard so the
graceful paths do not accidentally swallow the normal output.

See ``specs/022-runtime-stability-vocab-cleanup/contracts/reuse-status-graceful.md``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from tube_scout.cli.reuse import app as reuse_app
from tube_scout.storage.content_db import migrate_to_v3, migrate_to_v4
from tube_scout.storage.migrate import migrate_to_v5

runner = CliRunner()


def _bootstrap_v2(db_path: Path) -> None:
    """Hand-roll the minimal v2 baseline that ``migrate_to_v3`` accepts."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE processing_status (
                video_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                status TEXT NOT NULL,
                error_message TEXT,
                updated_at TEXT
            );
            CREATE TABLE fingerprint_hashes (
                video_id TEXT PRIMARY KEY,
                hash BLOB NOT NULL
            );
            CREATE TABLE comparison_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_video_id TEXT,
                target_video_id TEXT,
                similarity REAL,
                matching_mode TEXT
            );
            CREATE TABLE quality_results (
                video_id TEXT PRIMARY KEY,
                quality_score REAL
            );
            CREATE TABLE _schema_version (
                spec TEXT PRIMARY KEY,
                version TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            """
        )
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()


def _make_dept(tmp_path: Path) -> tuple[Path, Path]:
    """Create the ``data/<dept>/02_analyze/content/`` skeleton.

    Returns ``(data_dir, db_path)``.
    """
    data_dir = tmp_path / "data"
    dept_dir = data_dir / "nursing"
    content_dir = dept_dir / "02_analyze" / "content"
    content_dir.mkdir(parents=True)
    db_path = content_dir / "content_reuse.db"
    db_path.touch()
    return data_dir, db_path


def test_status_graceful_on_pre_v5_schema(tmp_path: Path) -> None:
    """Path (a): empty DB (no v4 stamp yet) must exit 0 with guidance."""
    data_dir, db_path = _make_dept(tmp_path)
    # Bare DB — no v4 tables yet, just an empty file (collect ingest skipped).
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE _schema_version (spec TEXT PRIMARY KEY, version TEXT NOT NULL, applied_at TEXT NOT NULL)")
    conn.commit()
    conn.close()

    result = runner.invoke(
        reuse_app,
        [
            "status",
            "--department",
            "nursing",
            "--data-dir",
            str(data_dir),
        ],
    )

    assert result.exit_code == 0, (
        f"reuse status must exit 0 on pre-v5 DB; got {result.exit_code}\n"
        f"output={result.output}"
    )
    assert "Traceback" not in result.output
    # Guidance message must reference the operator-facing next step.
    assert "collect ingest" in result.output or "schema" in result.output.lower()


def test_status_graceful_on_zero_runs(tmp_path: Path) -> None:
    """Path (b): v5 schema present, 0 reuse_runs rows → exit 0 + dim hint."""
    data_dir, db_path = _make_dept(tmp_path)
    _bootstrap_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)
    # Stamp spec-013 ourselves so migrate_to_v5 will advance the DB.
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT OR IGNORE INTO _schema_version (spec, version, applied_at) "
        "VALUES ('spec-013', 'v4', '2026-05-23T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    migrate_to_v5(db_path)

    result = runner.invoke(
        reuse_app,
        [
            "status",
            "--department",
            "nursing",
            "--data-dir",
            str(data_dir),
        ],
    )

    assert result.exit_code == 0, (
        f"reuse status must exit 0 on v5 + 0 runs; got {result.exit_code}\n"
        f"output={result.output}"
    )
    assert "Traceback" not in result.output
    # FR-003 path (b) — surface the "0 runs" hint so the operator does
    # not interpret an empty table as a silent failure.
    lower = result.output.lower()
    assert "0 runs" in lower or "no reuse" in lower or "no runs" in lower, (
        f"output should signal 0 runs explicitly; got {result.output!r}"
    )


def test_status_graceful_on_missing_reuse_runs_table(tmp_path: Path) -> None:
    """Path (c): legacy DB whose ``reuse_runs`` table is absent → exit 0."""
    data_dir, db_path = _make_dept(tmp_path)
    _bootstrap_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)

    # Stamp spec-019 to convince migrate_to_v5 it's already at v5 (idempotent
    # short-circuit), but leave reuse_runs intentionally absent.
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT OR IGNORE INTO _schema_version (spec, version, applied_at) "
        "VALUES ('spec-013', 'v4', '2026-05-23T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO _schema_version (spec, version, applied_at) "
        "VALUES ('spec-019', 'v1', '2026-05-23T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    # NOTE: not running migrate_to_v5 — so reuse_runs stays absent.

    result = runner.invoke(
        reuse_app,
        [
            "status",
            "--department",
            "nursing",
            "--data-dir",
            str(data_dir),
        ],
    )

    assert result.exit_code == 0, (
        f"reuse status must exit 0 on missing reuse_runs; "
        f"got {result.exit_code}\noutput={result.output}"
    )
    assert "Traceback" not in result.output


def test_status_renders_runs_when_present(tmp_path: Path) -> None:
    """Path (d) regression: v5 schema + ≥1 run rows → normal output."""
    data_dir, db_path = _make_dept(tmp_path)
    _bootstrap_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT OR IGNORE INTO _schema_version (spec, version, applied_at) "
        "VALUES ('spec-013', 'v4', '2026-05-23T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    migrate_to_v5(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO reuse_runs ("
            "run_id, department, mode, cosine_threshold, "
            "fp_distance_threshold, started_at, ended_at, status, "
            "resumable, total_pairs_planned, total_pairs_completed, "
            "worker_exit_code"
            ") VALUES ('rid-001', 'nursing', 'full', 0.85, 8, "
            "'2026-05-23T00:00:00Z', '2026-05-23T00:01:00Z', "
            "'success', 0, 1, 1, 0)"
        )
        conn.commit()
    finally:
        conn.close()

    result = runner.invoke(
        reuse_app,
        [
            "status",
            "--department",
            "nursing",
            "--data-dir",
            str(data_dir),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "rid-001" in result.output, (
        "normal output must surface the run_id when a row exists"
    )
