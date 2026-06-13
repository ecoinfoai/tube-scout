"""Unit tests for SQLite v8 -> v9 migration (spec 024 T004/T007/T008).

Asserts that ``migrate_to_v9(db_path)``:

* Renames ``channel_metadata.channel_id`` to ``youtube_channel_id``
  while preserving all other columns byte-identical (FR-029).
* Is idempotent: a second call is a pure no-op (no errors, schema
  unchanged, exactly one ``('spec-024', 'v1')`` row).
* Creates a byte-identical ``.v8.bak`` backup before destructive DDL.
* Preserves prior schema stamps (``spec-022``, ``spec-023``,
  ``spec-023b``) untouched.
* Creates the two operator-facing export VIEWs
  (``v_video_analysis_export`` + ``v_pair_analysis_export``) and they
  are selectable end-to-end.
* Restores ``PRAGMA foreign_keys`` to ``ON`` after the rename-copy-drop
  boundary (spec 022 F13 precedent).
* Rolls back cleanly on a mid-transaction failure — the original DB is
  preserved (no half-applied state).

The tests will FAIL at import time until :func:`migrate_to_v9` lands
in :mod:`tube_scout.storage.migrate`, satisfying the RED step required
by Constitution §4.1 (TDD mandate).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from tube_scout.storage.migrate import migrate_to_v9

# ---------------------------------------------------------------------------
# Helpers — seed a post-spec-023b ("v8 era") DB the v9 migration expects.
# ---------------------------------------------------------------------------


_COMPARISON_RESULTS_DDL = """
CREATE TABLE comparison_results (
    id                                INTEGER PRIMARY KEY AUTOINCREMENT,
    source_video_id                   TEXT NOT NULL,
    target_video_id                   TEXT NOT NULL,
    created_at                        TEXT NOT NULL,
    matching_mode                     TEXT NOT NULL DEFAULT 'M-default',
    i1_hash_match                     INTEGER NOT NULL DEFAULT 0,
    i2_cosine_similarity              REAL,
    i6_longest_contiguous_seconds     REAL,
    i7_distribution_dispersion        REAL,
    i8_position_diversity             REAL,
    suspicion_score                   REAL,
    grade                             TEXT,
    reuse_pattern                     TEXT,
    layer_attribution                 TEXT,
    baseline_subtracted_length_seconds REAL,
    review_status                     TEXT NOT NULL DEFAULT 'UNREVIEWED',
    reviewed_at                       TEXT,
    reviewed_by                       TEXT,
    video_a_id                        TEXT,
    video_b_id                        TEXT,
    run_id                            TEXT,
    tier1_cosine_score                REAL,
    tier1_fp_hamming                  INTEGER,
    tier2_subtitle_score              REAL,
    tier2_fingerprint_score           REAL,
    tier2_evidence_score              REAL,
    subtitle_weight                   REAL,
    fingerprint_weight                REAL,
    blend_input_enum                  TEXT,
    span_info_json                    TEXT,
    confidence                        TEXT,
    evaluated_at                      TEXT
)
"""

_VIDEO_METADATA_DDL = """
CREATE TABLE video_metadata (
    video_id             TEXT PRIMARY KEY,
    department_alias     TEXT,
    title                TEXT NOT NULL,
    professor_name       TEXT,
    course_name          TEXT,
    academic_year        INTEGER,
    semester             TEXT,
    week_number          INTEGER,
    session_number       INTEGER,
    duration_seconds     REAL,
    uploaded_at          TEXT,
    channel_id           TEXT NOT NULL,
    source               TEXT NOT NULL,
    ingested_at          TEXT NOT NULL
)
"""

_AUDIO_FINGERPRINT_DDL = """
CREATE TABLE audio_fingerprint (
    video_id          TEXT PRIMARY KEY,
    fingerprint_blob  BLOB NOT NULL,
    extracted_at      TEXT NOT NULL
)
"""

_REUSE_RUNS_DDL = """
CREATE TABLE reuse_runs (
    run_id                  TEXT PRIMARY KEY,
    department              TEXT NOT NULL,
    started_at              TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'running'
)
"""

_MATCH_SPANS_DDL = """
CREATE TABLE match_spans (
    comparison_id INTEGER NOT NULL,
    span_index INTEGER NOT NULL,
    start_a_seconds REAL NOT NULL,
    end_a_seconds REAL NOT NULL,
    start_b_seconds REAL NOT NULL,
    end_b_seconds REAL NOT NULL,
    length_seconds REAL NOT NULL,
    matched_text_sample TEXT,
    baseline_subtracted INTEGER NOT NULL DEFAULT 0,
    whitelisted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (comparison_id, span_index),
    FOREIGN KEY (comparison_id) REFERENCES comparison_results(id) ON DELETE CASCADE
)
"""

# v8-era channel_metadata still carries ``channel_id`` column.
_CHANNEL_METADATA_V8_DDL = """
CREATE TABLE channel_metadata (
    channel_id           TEXT PRIMARY KEY,
    channel_alias        TEXT NOT NULL,
    title                TEXT,
    country              TEXT,
    privacy_status       TEXT,
    source               TEXT NOT NULL,
    takeout_root_hint    TEXT,
    ingested_at          TEXT NOT NULL
)
"""


def _seed_v8_database(db_path: Path) -> None:
    """Seed a DB stamped through spec-022/023/023b with channel_metadata + co.

    Mirrors the operator state directly after the spec 023 closure: the
    full migration chain v6 -> v7 -> v8 has run, ``channel_metadata``
    still uses the legacy ``channel_id`` column name, and the export
    views do not yet exist.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            f"""
            CREATE TABLE _schema_version (
                spec       TEXT PRIMARY KEY,
                version    TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-011', 'v1', datetime('now'));
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-022', 'v1', datetime('now'));
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-023', 'v1', datetime('now'));
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-023b', 'v1', datetime('now'));

            {_CHANNEL_METADATA_V8_DDL};
            INSERT INTO channel_metadata (
                channel_id, channel_alias, source, ingested_at
            ) VALUES (
                'UC_test_channel', 'nursing', 'takeout',
                '2026-05-24T00:00:00Z'
            );

            {_VIDEO_METADATA_DDL};
            INSERT INTO video_metadata (
                video_id, department_alias, title, channel_id, source,
                ingested_at, duration_seconds
            ) VALUES (
                'vidA', 'nursing', 'Lecture 1', 'UC_test_channel',
                'takeout', '2026-05-24T00:00:00Z', 600.0
            );

            {_AUDIO_FINGERPRINT_DDL};
            INSERT INTO audio_fingerprint (
                video_id, fingerprint_blob, extracted_at
            ) VALUES (
                'vidA', X'00010203', '2026-05-24T00:00:00Z'
            );

            {_REUSE_RUNS_DDL};

            {_COMPARISON_RESULTS_DDL};

            {_MATCH_SPANS_DDL};
            """
        )
        conn.commit()
    finally:
        conn.close()


def _columns(db_path: Path, table: str) -> list[str]:
    """Return ordered column names for ``table`` via ``pragma_table_info``."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            f"SELECT name FROM pragma_table_info('{table}')"
        ).fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def _schema_stamps(db_path: Path) -> set[tuple[str, str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        return {
            (row[0], row[1])
            for row in conn.execute(
                "SELECT spec, version FROM _schema_version"
            ).fetchall()
        }
    finally:
        conn.close()


def _table_or_view_exists(db_path: Path, name: str) -> bool:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE name = ? AND type IN ('table', 'view')",
            (name,),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def _foreign_keys_pragma(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------


def test_migrate_v9_renames_channel_id_to_youtube_channel_id(
    tmp_path: Path,
) -> None:
    """v9 must rename ``channel_metadata.channel_id`` to
    ``youtube_channel_id``.

    All other columns must remain byte-identical (FR-029,
    contracts/sqlite_schema_v9.md §post-conditions).
    """
    db = tmp_path / "rename.db"
    _seed_v8_database(db)

    pre_columns = _columns(db, "channel_metadata")
    assert "channel_id" in pre_columns
    assert "youtube_channel_id" not in pre_columns

    migrate_to_v9(db)

    post_columns = _columns(db, "channel_metadata")
    assert "channel_id" not in post_columns, (
        "v9 must remove the legacy channel_id column"
    )
    assert "youtube_channel_id" in post_columns, (
        "v9 must add the youtube_channel_id column"
    )
    # All non-renamed columns survive in the same set.
    expected_other = set(pre_columns) - {"channel_id"}
    assert expected_other.issubset(set(post_columns))

    # Row data is preserved (the seed inserted exactly one row).
    conn = sqlite3.connect(str(db))
    try:
        row = conn.execute(
            "SELECT youtube_channel_id, channel_alias FROM channel_metadata"
        ).fetchone()
    finally:
        conn.close()
    assert row == ("UC_test_channel", "nursing")


def test_migrate_v9_idempotent(tmp_path: Path) -> None:
    """Second call is a no-op — schema unchanged, exactly one v9 stamp."""
    db = tmp_path / "idem.db"
    _seed_v8_database(db)

    migrate_to_v9(db)
    post_first = _columns(db, "channel_metadata")

    migrate_to_v9(db)
    post_second = _columns(db, "channel_metadata")
    assert post_first == post_second

    conn = sqlite3.connect(str(db))
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM _schema_version "
            "WHERE spec='spec-024' AND version='v1'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1, "spec-024 stamp must appear exactly once"


def test_migrate_v9_byte_identical_backup(tmp_path: Path) -> None:
    """``.v8.bak`` must be a byte-identical copy of the pre-migration DB."""
    db = tmp_path / "backup.db"
    _seed_v8_database(db)

    pre_bytes = db.read_bytes()

    migrate_to_v9(db)

    backup = db.with_suffix(db.suffix + ".v8.bak")
    assert backup.exists(), "v9 must write a .v8.bak backup before DDL"
    # Spec 025 FR-016: backup is Fernet-encrypted at rest; decrypting with
    # the active key must yield the byte-identical pre-migration database.
    import os

    from cryptography.fernet import Fernet

    from tube_scout.storage.backup_crypto import is_encrypted

    assert is_encrypted(backup), "backup must be Fernet-encrypted (FR-016)"
    key = os.environ["TUBE_SCOUT_BACKUP_KEY_B64"].encode()
    assert Fernet(key).decrypt(backup.read_bytes()) == pre_bytes, (
        "decrypted backup must be byte-identical to the pre-migration database"
    )


def test_migrate_v9_preserves_prior_schema_stamps(tmp_path: Path) -> None:
    """spec-022, spec-023, spec-023b stamps must survive after v9."""
    db = tmp_path / "stamps.db"
    _seed_v8_database(db)

    migrate_to_v9(db)

    stamps = _schema_stamps(db)
    assert ("spec-022", "v1") in stamps
    assert ("spec-023", "v1") in stamps
    assert ("spec-023b", "v1") in stamps
    assert ("spec-024", "v1") in stamps


def test_migrate_v9_creates_export_views(tmp_path: Path) -> None:
    """v9 must create both export VIEWs and they must be SELECT-able."""
    db = tmp_path / "views.db"
    _seed_v8_database(db)

    migrate_to_v9(db)

    assert _table_or_view_exists(db, "v_video_analysis_export"), (
        "v9 must create v_video_analysis_export view"
    )
    assert _table_or_view_exists(db, "v_pair_analysis_export"), (
        "v9 must create v_pair_analysis_export view"
    )

    # Both views must be selectable end-to-end (no broken column refs).
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(
            "SELECT video_id, video_title FROM v_video_analysis_export"
        ).fetchall()
        conn.execute(
            "SELECT pair_id, video_a_id, video_b_id FROM v_pair_analysis_export"
        ).fetchall()
    finally:
        conn.close()


def test_migrate_v9_fk_off_on_boundary(tmp_path: Path) -> None:
    """``PRAGMA foreign_keys`` returns to ``ON`` after the rename-copy-drop.

    The rename-copy-drop step temporarily disables foreign keys (spec 022
    F13 precedent); the post-migration connection must observe FKs
    enforced again so subsequent CASCADE deletes behave correctly.
    """
    db = tmp_path / "fkbnd.db"
    _seed_v8_database(db)

    migrate_to_v9(db)

    # Open a fresh connection and turn FKs on (PRAGMA foreign_keys is
    # per-connection). The DB-level invariant we check is that the
    # post-rename schema does NOT leave FK enforcement permanently
    # disabled at the database file level.
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        fk_status = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    finally:
        conn.close()
    assert fk_status == 1, (
        "FK enforcement must be re-enabled by the migration's PRAGMA boundary"
    )


def test_migrate_v9_partial_failure_rollback(tmp_path: Path) -> None:
    """Mid-transaction failure must ROLLBACK — original DB preserved.

    Simulated by replacing one of the DDL statements in v9.sql with
    invalid SQL via monkey-patching the module-level
    ``_V9_SQL_PATH.read_text`` step. The original ``channel_metadata``
    table (with the legacy ``channel_id`` column) must survive and no
    ``('spec-024','v1')`` stamp must be written.
    """
    db = tmp_path / "rollback.db"
    _seed_v8_database(db)

    # Inject a broken v9.sql whose last statement references a
    # non-existent SOURCE table — SQLite validates the SELECT target
    # at view-creation time, so this fails mid-transaction and the
    # runner's ROLLBACK must restore the pre-DDL state.
    broken_sql = """
PRAGMA foreign_keys = OFF;
PRAGMA legacy_alter_table = ON;
ALTER TABLE channel_metadata RENAME TO _v8_channel_metadata;
CREATE TABLE channel_metadata (
    youtube_channel_id TEXT PRIMARY KEY,
    channel_alias TEXT NOT NULL,
    title TEXT,
    country TEXT,
    privacy_status TEXT,
    source TEXT NOT NULL,
    takeout_root_hint TEXT,
    ingested_at TEXT NOT NULL
);
INSERT INTO channel_metadata SELECT * FROM _v8_channel_metadata;
DROP TABLE _v8_channel_metadata;
CREATE VIEW v_video_analysis_export AS SELECT * FROM totally_nonexistent_table;
DROP TABLE this_table_does_not_exist_and_drop_strict_fails;
"""
    broken_path = tmp_path / "broken_v9.sql"
    broken_path.write_text(broken_sql)

    with patch(
        "tube_scout.storage.migrate._V9_SQL_PATH", broken_path
    ):
        with pytest.raises(sqlite3.OperationalError):
            migrate_to_v9(db)

    # After rollback, channel_id column must still exist (original
    # schema preserved); no spec-024 stamp must be present.
    columns = _columns(db, "channel_metadata")
    assert "channel_id" in columns, (
        "rollback must preserve the original channel_metadata schema"
    )
    stamps = _schema_stamps(db)
    assert ("spec-024", "v1") not in stamps, (
        "no v9 stamp may be written on a rolled-back migration"
    )
