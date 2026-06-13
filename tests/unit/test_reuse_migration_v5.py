"""Unit tests for SQLite v4 -> v5 migration (spec 019 T011 + spec 020 F-5).

Asserts that ``migrate_to_v5(db_path)``:

* Creates the ``reuse_runs`` and ``reuse_checkpoints`` tables with the
  required columns and CHECK constraints (data-model.md
  §"v4 -> v5 마이그레이션").
* Adds 7 nullable columns to ``comparison_results`` without breaking
  spec 007/011/013 rows.
* Creates 3 indexes (``idx_reuse_runs_dept_mode``,
  ``idx_comparison_results_run_confidence``,
  ``idx_comparison_results_unique_pair_per_run`` — the last UNIQUE).
* Inserts exactly one ``_schema_version`` row for ``('spec-019', 'v1')``.
* Writes a ``<db>.v4.bak`` backup file before applying the migration
  (contracts/sqlite-schema.md §8).
* Is idempotent when invoked twice on the same database.
* Aborts with the documented English error message when the source DB
  is not at v4 (contracts/sqlite-schema.md §1).

Spec 020 F-5 (2026-05-20): the seed helper now stamps
``_schema_version`` with the spec 011 authoritative form instead of
the buggy ``schema_version`` (no-underscore) integer surface; the
``schema_version_row_5`` assertion was likewise rewritten to query
``_schema_version`` for the new ``('spec-019', 'v1')`` row.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tube_scout.storage.migrate import migrate_to_v5

_REUSE_RUNS_COLUMNS = {
    "run_id": "TEXT",
    "department": "TEXT",
    "mode": "TEXT",
    "since_ts": "TEXT",
    "cosine_threshold": "REAL",
    "fp_distance_threshold": "INTEGER",
    "started_at": "TEXT",
    "ended_at": "TEXT",
    "status": "TEXT",
    "reason": "TEXT",
    "resumable": "INTEGER",
    "total_pairs_planned": "INTEGER",
    "total_pairs_completed": "INTEGER",
    "excluded_videos_count": "INTEGER",
    "worker_exit_code": "INTEGER",
}

_REUSE_CHECKPOINTS_COLUMNS = {
    "run_id": "TEXT",
    "last_completed_pair_idx": "INTEGER",
    "last_committed_at": "TEXT",
    "pair_iterator_state": "BLOB",
}

_COMPARISON_RESULTS_NEW_COLUMNS = {
    "run_id": "TEXT",
    "tier1_cosine_score": "REAL",
    "tier1_fp_hamming": "INTEGER",
    "tier2_evidence_score": "REAL",
    "span_info_json": "TEXT",
    "confidence": "TEXT",
    "evaluated_at": "TEXT",
}


def _seed_v4(db_path: Path) -> None:
    """Create a minimal v4 schema so ``migrate_to_v5`` recognizes the file.

    Only the tables required by the v5 migration boundary check are
    seeded — spec 013's full v4 schema is intentionally not reproduced
    here (Constitution §3.2 simplicity).
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE _schema_version (
                spec       TEXT NOT NULL,
                version    TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                PRIMARY KEY (spec, version)
            );
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-018', 'v1', datetime('now'));

            CREATE TABLE channel_metadata (
                alias TEXT PRIMARY KEY
            );

            CREATE TABLE video_metadata (
                video_id TEXT PRIMARY KEY,
                title    TEXT
            );

            CREATE TABLE audio_fingerprint (
                video_id    TEXT PRIMARY KEY,
                fingerprint BLOB,
                duration    REAL
            );

            CREATE TABLE processing_status (
                video_id TEXT PRIMARY KEY,
                status   TEXT NOT NULL
            );

            CREATE TABLE quality_results (
                video_id TEXT PRIMARY KEY,
                flags    TEXT
            );

            CREATE TABLE comparison_results (
                video_a_id           TEXT NOT NULL,
                video_b_id           TEXT NOT NULL,
                i2_cosine_similarity REAL,
                audio_fp_hamming     INTEGER,
                PRIMARY KEY (video_a_id, video_b_id)
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def _column_types(conn: sqlite3.Connection, table: str) -> dict[str, str]:
    """Return ``{column_name: declared_type_uppercase}`` for ``table``."""
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {row[1]: (row[2] or "").upper() for row in rows}


@pytest.fixture
def v4_db(tmp_path: Path) -> Path:
    """Provide a freshly seeded v4 SQLite file for each test."""
    db = tmp_path / "reuse.db"
    _seed_v4(db)
    return db


def test_v5_creates_reuse_runs_table_with_all_columns_and_checks(
    v4_db: Path,
) -> None:
    """``reuse_runs`` is created with the 15 required columns and CHECKs."""
    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        cols = _column_types(conn, "reuse_runs")
        for name, declared in _REUSE_RUNS_COLUMNS.items():
            assert name in cols, f"reuse_runs missing column {name!r}"
            assert declared in cols[name], (
                f"reuse_runs.{name} declared type {cols[name]!r} "
                f"does not contain expected {declared!r}"
            )

        # CHECK constraints are stored in the CREATE TABLE SQL — assert
        # the documented predicates are present so v5 cannot silently
        # ship without them.
        ddl = conn.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type='table' AND name='reuse_runs'"
        ).fetchone()[0]
        for predicate in (
            "mode IN ('full', 'incremental')",
            "status IN ('running', 'success', 'partial', 'failed')",
            "resumable IN (0, 1)",
            "cosine_threshold",
            "fp_distance_threshold",
        ):
            assert predicate in ddl, (
                f"reuse_runs DDL missing CHECK fragment {predicate!r}"
            )
    finally:
        conn.close()


def test_v5_creates_reuse_checkpoints_table_with_fk_cascade(v4_db: Path) -> None:
    """``reuse_checkpoints`` references ``reuse_runs`` with ON DELETE CASCADE."""
    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        cols = _column_types(conn, "reuse_checkpoints")
        for name, declared in _REUSE_CHECKPOINTS_COLUMNS.items():
            assert name in cols, (
                f"reuse_checkpoints missing column {name!r}"
            )
            if declared:
                assert declared in cols[name], (
                    f"reuse_checkpoints.{name} declared type "
                    f"{cols[name]!r} does not contain {declared!r}"
                )

        fks = conn.execute(
            "PRAGMA foreign_key_list(reuse_checkpoints)"
        ).fetchall()
        assert len(fks) == 1, (
            f"reuse_checkpoints must have exactly 1 FK, got {len(fks)}"
        )
        # Columns 2, 3 of pragma row: table, from
        assert fks[0][2] == "reuse_runs"
        assert fks[0][3] == "run_id"
        # Column 6: on_delete
        assert fks[0][6].upper() == "CASCADE"
    finally:
        conn.close()


def test_v5_adds_seven_columns_to_comparison_results_nullable(
    v4_db: Path,
) -> None:
    """``comparison_results`` gains 7 nullable columns; existing data preserved."""
    # Seed a legacy spec-007/011/013 row so we can prove the migration
    # does not destroy or NOT-NULL-promote existing data.
    conn = sqlite3.connect(str(v4_db))
    try:
        conn.execute(
            "INSERT INTO comparison_results "
            "(video_a_id, video_b_id, i2_cosine_similarity, audio_fp_hamming) "
            "VALUES (?, ?, ?, ?)",
            ("vidA", "vidB", 0.91, 7),
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        cols = _column_types(conn, "comparison_results")
        for name, declared in _COMPARISON_RESULTS_NEW_COLUMNS.items():
            assert name in cols, (
                f"comparison_results missing new column {name!r}"
            )
            assert declared in cols[name], (
                f"comparison_results.{name} declared type "
                f"{cols[name]!r} does not contain {declared!r}"
            )

        # Existing row preserved with NULLs in all new columns.
        row = conn.execute(
            "SELECT video_a_id, video_b_id, i2_cosine_similarity, "
            "audio_fp_hamming, run_id, tier1_cosine_score, "
            "tier1_fp_hamming, tier2_evidence_score, span_info_json, "
            "confidence, evaluated_at "
            "FROM comparison_results WHERE video_a_id='vidA'"
        ).fetchone()
        assert row is not None
        assert row[0] == "vidA"
        assert row[1] == "vidB"
        assert row[2] == 0.91
        assert row[3] == 7
        # 7 new columns all NULL on the legacy row.
        assert all(value is None for value in row[4:]), (
            f"new columns should default to NULL on legacy rows: {row[4:]}"
        )
    finally:
        conn.close()


def test_v5_creates_three_indexes(v4_db: Path) -> None:
    """All three v5 indexes exist; the pair-per-run index is UNIQUE."""
    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        rows = conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type='index' AND name IN ("
            "  'idx_reuse_runs_dept_mode',"
            "  'idx_comparison_results_run_confidence',"
            "  'idx_comparison_results_unique_pair_per_run'"
            ")"
        ).fetchall()
        by_name = {row[0]: row for row in rows}

        assert "idx_reuse_runs_dept_mode" in by_name
        assert by_name["idx_reuse_runs_dept_mode"][1] == "reuse_runs"

        assert "idx_comparison_results_run_confidence" in by_name
        assert (
            by_name["idx_comparison_results_run_confidence"][1]
            == "comparison_results"
        )

        assert "idx_comparison_results_unique_pair_per_run" in by_name
        unique_ddl = by_name["idx_comparison_results_unique_pair_per_run"][2]
        assert unique_ddl is not None, "UNIQUE index DDL missing"
        assert "UNIQUE" in unique_ddl.upper(), (
            "idx_comparison_results_unique_pair_per_run must be UNIQUE: "
            f"{unique_ddl!r}"
        )
    finally:
        conn.close()


def test_v5_inserts_schema_version_row_5(v4_db: Path) -> None:
    """Spec 020 F-5: a single ``('spec-019', 'v1', applied_at)`` row is recorded.

    The migration stamps spec 019's row in the authoritative
    ``_schema_version`` table (spec 011 form) — the buggy
    ``schema_version`` (no-underscore) integer surface is no longer
    populated.
    """
    migrate_to_v5(v4_db)

    conn = sqlite3.connect(str(v4_db))
    try:
        rows = conn.execute(
            "SELECT spec, version, applied_at FROM _schema_version "
            "WHERE spec='spec-019' AND version='v1'"
        ).fetchall()
        assert len(rows) == 1, (
            "_schema_version should have exactly 1 row for "
            f"('spec-019','v1'), got {len(rows)}"
        )
        assert rows[0][0] == "spec-019"
        assert rows[0][1] == "v1"
        assert rows[0][2], "applied_at must be a non-empty ISO-8601 string"

        # The buggy schema_version (no-underscore) table must NOT exist.
        legacy = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='schema_version'"
        ).fetchall()
        assert legacy == [], (
            "schema_version (no-underscore) must not exist after v5 migration"
        )
    finally:
        conn.close()


def test_v5_creates_backup_file_named_v4_bak(v4_db: Path) -> None:
    """A ``<db>.v4.bak`` file is written before the migration runs."""
    backup = v4_db.with_suffix(v4_db.suffix + ".v4.bak")
    assert not backup.exists()

    migrate_to_v5(v4_db)

    assert backup.exists(), (
        f"expected backup file {backup} to exist after migrate_to_v5"
    )
    # Spec 025 FR-016: the backup is Fernet-encrypted at rest, never a
    # plaintext SQLite file. Decrypting with the active key must yield a
    # real SQLite database.
    import os

    from cryptography.fernet import Fernet

    from tube_scout.storage.backup_crypto import is_encrypted

    assert is_encrypted(backup), "backup must be Fernet-encrypted (FR-016)"
    key = os.environ["TUBE_SCOUT_BACKUP_KEY_B64"].encode()
    header = Fernet(key).decrypt(backup.read_bytes())[:16]
    assert header.startswith(b"SQLite format 3"), (
        f"decrypted backup is not a SQLite database: header={header!r}"
    )


def test_v5_idempotent_when_run_twice(v4_db: Path) -> None:
    """Running ``migrate_to_v5`` twice leaves the schema in a stable state."""
    migrate_to_v5(v4_db)

    def snapshot() -> dict[str, object]:
        conn = sqlite3.connect(str(v4_db))
        try:
            objects = conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' "
                "ORDER BY type, name"
            ).fetchall()
            comparison_cols = sorted(
                _column_types(conn, "comparison_results").items()
            )
            version_rows = conn.execute(
                "SELECT spec, version FROM _schema_version ORDER BY spec"
            ).fetchall()
        finally:
            conn.close()
        return {
            "objects": objects,
            "comparison_cols": comparison_cols,
            "version_rows": version_rows,
        }

    before = snapshot()

    # Second invocation must NOT raise (no "duplicate column" or
    # "table already exists" errors leaking out).
    migrate_to_v5(v4_db)

    after = snapshot()
    assert before == after, (
        "schema must be byte-identical after a second migrate_to_v5 call"
    )

    # And exactly one row for ('spec-019','v1') — INSERT OR IGNORE.
    conn = sqlite3.connect(str(v4_db))
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM _schema_version "
            "WHERE spec='spec-019' AND version='v1'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1, (
        f"_schema_version must have exactly 1 row for ('spec-019','v1'), got {count}"
    )


def test_v5_aborts_when_db_not_at_v4(tmp_path: Path) -> None:
    """The migration refuses to run when the source DB is not at v4."""
    db = tmp_path / "not_v4.db"
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(
            """
            CREATE TABLE schema_version (
                version    INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            INSERT INTO schema_version (version, applied_at)
                VALUES (3, datetime('now'));
            """
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(Exception) as excinfo:
        migrate_to_v5(db)

    message = str(excinfo.value).lower()
    assert "v4" in message, (
        f"abort message must mention v4 prerequisite, got: {excinfo.value!r}"
    )
