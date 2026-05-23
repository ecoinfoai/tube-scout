"""Adversary — EmptyContentDB + ReuseAnalyzeWithoutCollect (spec 022 / FR-002 + FR-003).

Motivation
----------
A first-time operator runs ``tube-scout reuse status --department <new>``
or ``tube-scout reuse analyze --department <new>`` before any
``collect ingest`` has populated the v4 schema. Three flavours of
"empty":

  (a) ``content_reuse.db`` is a zero-byte file (operator ran ``touch``
      to test something).
  (b) The file exists with a partial ``_schema_version`` table but no
      v4 tables (collect ingest crashed mid-bootstrap).
  (c) The file does not exist at all.

For ``status`` (read-only), spec 022 FR-003 (a) says: graceful exit 0
+ one-line operator hint + no Traceback. For ``analyze`` (write op),
FR-002 says: ``MigrationPreconditionError`` → exit 2 with explicit
hint pointing at ``tube-scout collect ingest``.

The two existing contract tests
(``test_reuse_status_graceful.py::test_status_graceful_on_pre_v5_schema``
+ ``test_reuse_analyze_cli_contract.py``) cover the happy versions of
these paths. This adversary surfaces edge variants:

  1. Zero-byte DB file → status exits 0 with guidance.
  2. DB completely absent → status raises exit 2 (no DB to gracefully
     guard) — this is the existing ``_find_status_db`` boundary, kept
     here as a regression guard.
  3. DB at v4 but ``_schema_version`` has only stamps NOT in the prior
     spec list → MigrationPreconditionError surfaces explicit list.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tube_scout.cli.reuse import app as reuse_app
from tube_scout.storage.content_db import migrate_to_v3, migrate_to_v4
from tube_scout.storage.migrate import (
    MigrationPreconditionError,
    migrate_to_v5,
)

runner = CliRunner()


def _bootstrap_v2(db_path: Path) -> None:
    """Hand-roll the minimal v2 baseline (copy of contract-test fixture)."""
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
    data_dir = tmp_path / "data"
    dept_dir = data_dir / "nursing"
    content_dir = dept_dir / "02_analyze" / "content"
    content_dir.mkdir(parents=True)
    db_path = content_dir / "content_reuse.db"
    return data_dir, db_path


def test_status_on_zero_byte_db_exits_0_with_guidance(tmp_path: Path) -> None:
    """A zero-byte DB file must hit FR-003 path (a) graceful — exit 0."""
    data_dir, db_path = _make_dept(tmp_path)
    db_path.touch()  # zero bytes
    assert db_path.stat().st_size == 0

    result = runner.invoke(
        reuse_app,
        ["status", "--department", "nursing", "--data-dir", str(data_dir)],
    )

    assert result.exit_code == 0, (
        f"zero-byte DB must surface graceful exit 0 not exit 2; "
        f"got {result.exit_code}\noutput={result.output}"
    )
    assert "Traceback" not in result.output
    # FR-003 (a) hint must be actionable — must point at the next step.
    lower = result.output.lower()
    assert "collect ingest" in lower or "schema" in lower or "v5" in lower, (
        f"output must reference collect-ingest recovery; got {result.output!r}"
    )


def test_status_when_db_file_absent_exits_2(tmp_path: Path) -> None:
    """When ``content_reuse.db`` does not exist at all, ``_find_status_db``
    short-circuits with exit 2 (no DB → no graceful fallback because
    there is nothing to guard against)."""
    data_dir, _db_path = _make_dept(tmp_path)
    # Do NOT touch — directory exists but no DB file.

    result = runner.invoke(
        reuse_app,
        ["status", "--department", "nursing", "--data-dir", str(data_dir)],
    )

    # Existing _find_status_db boundary — raises _error → exit 2.
    assert result.exit_code == 2, (
        f"missing DB must exit 2 (boundary error); got {result.exit_code}\n"
        f"output={result.output}"
    )
    # No Traceback noise even on the boundary error path.
    assert "Traceback" not in result.output


def test_analyze_without_collect_exits_2_with_actionable_recovery_hint(tmp_path: Path) -> None:
    """``reuse analyze`` with an unready data-dir must exit 2 with an
    actionable recovery hint.

    Three production preconditions are layered in ``_resolve_paths``
    BEFORE the spec 022 ``migrate_to_v5`` boundary kicks in:

      (i)   department dir present.
      (ii)  ``content_reuse.db`` present.
      (iii) ``embeddings.parquet`` present.

    Whichever fails first surfaces an exit 2 + recovery hint. The
    adversary asserts the operator sees ONE such hint — they should
    not need to dig through a traceback to find the next step.
    """
    data_dir, db_path = _make_dept(tmp_path)
    db_path.touch()  # empty DB, no v4 stamp

    result = runner.invoke(
        reuse_app,
        ["analyze", "--department", "nursing", "--data-dir", str(data_dir)],
    )

    assert result.exit_code == 2, (
        f"pre-v4 DB must surface exit 2 (analyze is a write path, "
        f"not a read-only query); got {result.exit_code}\n"
        f"output={result.output}"
    )
    assert "Traceback" not in result.output
    # FR-002 wording: at least ONE of the recovery hints must appear.
    # The order of checks ((i)→(ii)→(iii)→migrate_to_v5) means the
    # operator sees the earliest failure; the spec 022 surface adds the
    # migrate_to_v5 hint only when stages (i)-(iii) pass.
    combined = (result.output + result.stderr).lower()
    assert (
        "collect ingest" in combined
        or "content embed" in combined
        or "embedding parquet" in combined
    ), (
        f"analyze precondition failure must surface an actionable next "
        f"step; got {result.output!r} / stderr={result.stderr!r}"
    )


def test_analyze_with_db_and_parquet_but_no_v4_stamp_hits_migrate_to_v5_guard(
    tmp_path: Path,
) -> None:
    """When all _resolve_paths preconditions pass but the DB has no v4
    stamp, the spec 022 ``migrate_to_v5`` precondition guard fires
    with the explicit "collect ingest" recovery hint."""
    data_dir, db_path = _make_dept(tmp_path)
    db_path.touch()
    # Stage the embeddings.parquet so _resolve_paths advances all the
    # way to migrate_to_v5.
    parquet_dir = data_dir / "nursing" / "02_analyze" / "reuse"
    parquet_dir.mkdir(parents=True)
    (parquet_dir / "embeddings.parquet").write_bytes(b"PAR1")  # marker

    result = runner.invoke(
        reuse_app,
        ["analyze", "--department", "nursing", "--data-dir", str(data_dir)],
    )

    assert result.exit_code == 2, (
        f"migrate_to_v5 guard must surface exit 2; "
        f"got {result.exit_code}\noutput={result.output}"
    )
    assert "Traceback" not in result.output
    combined = (result.output + result.stderr).lower()
    assert "collect ingest" in combined, (
        f"FR-002 migrate_to_v5 guard must surface the 'collect ingest' "
        f"recovery; got {result.output!r}"
    )


def test_migrate_to_v5_rejects_db_with_unknown_spec_stamp_only(tmp_path: Path) -> None:
    """A DB whose ``_schema_version`` contains only foreign stamps
    (e.g. spec-999) must surface the explicit list in the error."""
    _data_dir, db_path = _make_dept(tmp_path)
    _bootstrap_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)
    # The v4 migration auto-stamps spec-013 (per commit 834255a). Clear
    # that stamp and replace with a synthetic foreign spec.
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM _schema_version")
    conn.execute(
        "INSERT INTO _schema_version (spec, version, applied_at) "
        "VALUES ('spec-999', 'v0', '2026-05-23T00:00:00Z')"
    )
    conn.commit()
    conn.close()

    with pytest.raises(MigrationPreconditionError) as exc_info:
        migrate_to_v5(db_path)
    msg = str(exc_info.value)
    # The error wording must surface the list of stamps actually present
    # so the operator sees WHY the precondition failed.
    assert "spec-999" in msg or "spec 011" in msg or "spec-011" in msg, (
        f"precondition error must reference the actual stamp list or the "
        f"required prior specs; got {msg!r}"
    )
