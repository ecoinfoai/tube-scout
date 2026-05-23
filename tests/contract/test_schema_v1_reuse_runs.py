"""Contract test — FR-002 schema_version stamp + reuse_runs trigger.

After ``collect ingest`` populates the v4 schema, the database must
carry a ``(spec-013, v4, _)`` row in ``_schema_version`` so the later
``migrate_to_v5`` (spec 019) sees a legitimised v4 baseline. After
``reuse status / analyze / rebuild`` runs, the database must contain
the v5 stamp ``(spec-019, v1, _)`` plus the ``reuse_runs`` and
``reuse_checkpoints`` tables — even on a fresh zero-base DB that has
never seen the spec 019 Rust worker.

Re-running the reuse command a second time must not duplicate the
stamp row (R-3 idempotent guarantee).

Constitution I: written **before** the spec 022 T010 / T011 GREEN
patches; the test must fail until those land.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from tube_scout.cli.reuse import app as reuse_app
from tube_scout.storage.content_db import migrate_to_v3, migrate_to_v4

runner = CliRunner()


def _bootstrap_v2(db_path: Path) -> None:
    """Hand-roll a minimal spec 011 v2 baseline.

    The real ``migrate_to_v2`` expects an already-initialised ContentDB
    which transitively imports heavy modules — we sidestep that here
    because the contract assertions only need the v4 surface.
    """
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


@pytest.fixture
def v4_db_with_dept(tmp_path: Path) -> Path:
    """Set up a v4 SQLite DB inside a department layout, ready for reuse.

    Returns the v4 DB path. The caller can pass the parent
    ``data/<dept>`` tree to ``reuse status --data-dir ...``.
    """
    data_dir = tmp_path / "data"
    dept_dir = data_dir / "nursing"
    content_dir = dept_dir / "02_analyze" / "content"
    content_dir.mkdir(parents=True)
    db_path = content_dir / "content_reuse.db"
    db_path.touch()
    _bootstrap_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)
    return db_path


def _read_schema_version(db_path: Path) -> dict[str, tuple[str, str]]:
    """Return ``{spec: (version, applied_at)}`` from ``_schema_version``."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT spec, version, applied_at FROM _schema_version"
        ).fetchall()
    finally:
        conn.close()
    return {row[0]: (row[1], row[2]) for row in rows}


def _table_exists(db_path: Path, table: str) -> bool:
    """Return ``True`` when ``table`` is present in ``sqlite_master``."""
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def test_v4_ingest_stamps_spec_013_v4(v4_db_with_dept: Path) -> None:
    """FR-002 (a): ``migrate_to_v4`` must leave a ``(spec-013, v4, _)`` stamp.

    Until the v4 migrator stamps the row, ``migrate_to_v5`` (spec 019)
    cannot tell the v4 baseline apart from a half-initialised DB and
    refuses to advance — the regression that produced ZB-2.
    """
    stamps = _read_schema_version(v4_db_with_dept)
    assert "spec-013" in stamps, (
        f"_schema_version must include spec-013 after v4 migration; "
        f"got {sorted(stamps)!r}"
    )
    assert stamps["spec-013"][0] == "v4", (
        f"spec-013 version must be 'v4'; got {stamps['spec-013'][0]!r}"
    )


def test_reuse_status_stamps_spec_019_v1_and_creates_reuse_runs(
    v4_db_with_dept: Path,
) -> None:
    """FR-002 (b): the first reuse command call triggers the v5 migration.

    The status command is read-only from the operator's perspective
    (cli-commands.md §1.2) but it now also bears the responsibility of
    bootstrapping the v5 schema on the fly so that the subsequent
    ``reuse analyze`` call has the ``reuse_runs`` / ``reuse_checkpoints``
    tables to write into.
    """
    db_path = v4_db_with_dept
    data_dir = db_path.parent.parent.parent.parent

    # Stub the Rust worker boundary so the test stays hermetic.
    with patch(
        "tube_scout.services.isolated_venv.subprocess.run"
    ):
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
        f"reuse status must succeed on a freshly-stamped v4 DB; "
        f"got {result.exit_code}\noutput={result.output}"
    )
    stamps = _read_schema_version(db_path)
    assert "spec-019" in stamps, (
        f"reuse status must stamp (spec-019, v1) after auto-migrating; "
        f"got {sorted(stamps)!r}"
    )
    assert stamps["spec-019"][0] == "v1"
    assert _table_exists(db_path, "reuse_runs"), (
        "reuse_runs must exist after reuse status auto-migrates to v5"
    )
    assert _table_exists(db_path, "reuse_checkpoints")


def test_reuse_status_is_idempotent(v4_db_with_dept: Path) -> None:
    """FR-002 (c): a second reuse status call must not duplicate stamps."""
    db_path = v4_db_with_dept
    data_dir = db_path.parent.parent.parent.parent

    with patch("tube_scout.services.isolated_venv.subprocess.run"):
        for _ in range(2):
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

    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT spec, COUNT(*) FROM _schema_version GROUP BY spec"
        ).fetchall()
    finally:
        conn.close()
    duplicates = {spec: count for spec, count in rows if count > 1}
    assert not duplicates, (
        f"_schema_version must have exactly one row per spec; "
        f"duplicates: {duplicates!r}"
    )
