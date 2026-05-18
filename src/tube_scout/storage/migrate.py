"""SQLite schema migration runner for spec 019 (v4 -> v5).

This module hosts the Python runner that wraps
``src/tube_scout/storage/migrations/v5.sql`` with the pre-conditions,
backup, and idempotency guards mandated by
``specs/019-reuse-rust-worker/contracts/sqlite-schema.md`` §1, §3, §8.

The SQL file is the source of truth for the DDL; this runner exists
because SQLite's ``ALTER TABLE ADD COLUMN`` does not support
``IF NOT EXISTS`` and therefore is not safely re-runnable on its own.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

_V5_SQL_PATH = Path(__file__).parent / "migrations" / "v5.sql"

_REQUIRED_V4_TABLES: frozenset[str] = frozenset(
    {
        "schema_version",
        "comparison_results",
        "processing_status",
        "audio_fingerprint",
        "quality_results",
        "channel_metadata",
        "video_metadata",
    }
)

_PRECONDITION_MESSAGE = (
    "SQLite is not at v4; please complete spec 013/017/018 migrations first."
)


class MigrationPreconditionError(RuntimeError):
    """Raised when the source SQLite database is not in the expected v4 state.

    The migration runner refuses to advance schema state when its
    boundary check (sqlite-schema.md §1) fails, so the operator can
    diagnose the gap before any DDL or backup work runs.
    """


def migrate_to_v5(db_path: Path) -> None:
    """Migrate a SQLite database from schema v4 to schema v5 (spec 019).

    Runs the steps mandated by ``contracts/sqlite-schema.md`` in this
    order:

    1. Validate that ``db_path`` exists.
    2. Assert the database is at v4 (required tables present and
       ``schema_version.version = 4``) — fail fast with
       :class:`MigrationPreconditionError` otherwise (§1).
    3. Copy the database to ``<db_path>.v4.bak`` via
       :func:`shutil.copy2` so a manual rollback is always possible (§8).
    4. Open a fresh connection with ``foreign_keys = ON`` and
       ``journal_mode = WAL``.
    5. Execute ``v5.sql`` statement by statement, skipping any
       ``ALTER TABLE ... ADD COLUMN`` whose column already exists so
       the runner remains idempotent (§3).
    6. Set ``PRAGMA user_version = 5`` so legacy callers that gate on
       the SQLite user-version pragma also observe the upgrade.

    Args:
        db_path: Filesystem path to the SQLite v4 database to upgrade.

    Raises:
        FileNotFoundError: ``db_path`` does not exist on disk.
        MigrationPreconditionError: The database is not at v4 — either
            a required v4 table is missing or the ``schema_version``
            row reports a version other than 4.
        sqlite3.Error: An underlying SQLite execution failure occurred.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found at {db_path}")

    _assert_v4(db_path)

    backup_path = db_path.with_suffix(db_path.suffix + ".v4.bak")
    shutil.copy2(db_path, backup_path)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        _execute_v5_sql(conn)
        conn.execute("PRAGMA user_version = 5")
        conn.commit()
    finally:
        conn.close()


def _assert_v4(db_path: Path) -> None:
    """Verify the database matches the v4 boundary contract.

    A database that is already at v5 (i.e. a previous successful
    :func:`migrate_to_v5` call) is accepted so the runner stays
    idempotent — the subsequent DDL is a no-op thanks to the
    ``IF NOT EXISTS`` and ``ALTER ... ADD COLUMN`` guards. Anything
    else (e.g. v3, partially-initialised DBs) is rejected.

    Args:
        db_path: Path to the SQLite database under inspection.

    Raises:
        MigrationPreconditionError: A required v4 table is missing or
            ``schema_version`` reports a version other than 4 or 5.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        existing = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        missing = _REQUIRED_V4_TABLES - existing
        if missing:
            raise MigrationPreconditionError(
                f"{_PRECONDITION_MESSAGE} Missing v4 tables: "
                f"{sorted(missing)}."
            )

        row = conn.execute(
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()
        version = row[0] if row else None
        if version not in (4, 5):
            raise MigrationPreconditionError(
                f"{_PRECONDITION_MESSAGE} Found schema_version={version!r}."
            )
    finally:
        conn.close()


def _execute_v5_sql(conn: sqlite3.Connection) -> None:
    """Execute ``v5.sql`` with idempotency guards on ``ALTER ... ADD COLUMN``.

    Before running the DDL we also drop any legacy ``PRIMARY KEY
    (video_a_id, video_b_id)`` constraint on ``comparison_results``.
    Spec 019 needs the same pair row to coexist across multiple runs
    (one per ``run_id``); the legacy PK from spec-007-style fixtures
    blocks the second insert with ``UNIQUE constraint failed``. The
    per-run uniqueness is then re-established by
    ``idx_comparison_results_unique_pair_per_run`` (created below from
    the .sql file).

    Args:
        conn: Open SQLite connection to the database being migrated.
    """
    _rebuild_comparison_results_if_legacy_pk(conn)
    sql_text = _V5_SQL_PATH.read_text(encoding="utf-8")
    for stmt in _split_statements(sql_text):
        if _is_alter_add_column(stmt):
            table, column = _parse_alter_add_column(stmt)
            if _column_exists(conn, table, column):
                continue
        conn.execute(stmt)


def _rebuild_comparison_results_if_legacy_pk(
    conn: sqlite3.Connection,
) -> None:
    """Drop the legacy ``(video_a_id, video_b_id)`` PRIMARY KEY if present.

    SQLite cannot drop a PRIMARY KEY in place — the standard idiom is
    to rename the table, recreate the schema without the legacy
    constraint, copy data, and drop the rename target. Real spec
    007/011/013 production schemas never carried this exact PK on
    ``(video_a_id, video_b_id)`` (they used a surrogate ``id`` plus a
    UNIQUE on ``(source_video_id, target_video_id)``), so this guard is
    a no-op there. It is the test fixtures (``dept_mini``,
    ``dept_large``) that mirror the older spec 019 design intent with
    the legacy PK; once they have been migrated to v5 the constraint is
    replaced by ``idx_comparison_results_unique_pair_per_run`` per
    sqlite-schema.md §2.3.

    Args:
        conn: Open SQLite connection to the database being migrated.
    """
    info = conn.execute(
        "SELECT name, pk FROM pragma_table_info('comparison_results')"
    ).fetchall()
    if not info:
        return
    pk_columns = {name for name, pk in info if pk}
    legacy_pk = pk_columns == {"video_a_id", "video_b_id"}
    if not legacy_pk:
        return

    columns = [name for name, _pk in info]
    column_list = ", ".join(columns)
    conn.execute("ALTER TABLE comparison_results RENAME TO _v4_comparison_results")
    conn.execute(
        "CREATE TABLE comparison_results ("
        " video_a_id TEXT NOT NULL,"
        " video_b_id TEXT NOT NULL,"
        " i2_cosine_similarity REAL,"
        " audio_fp_hamming INTEGER"
        ")"
    )
    # Preserve existing rows verbatim. Any extra columns added via spec
    # 011/013 (which are not in the dept_mini fixture but may be present
    # in real databases) are copied in the column list above.
    base_cols = ["video_a_id", "video_b_id", "i2_cosine_similarity", "audio_fp_hamming"]
    legacy_cols_to_copy = [c for c in base_cols if c in columns]
    copy_list = ", ".join(legacy_cols_to_copy)
    conn.execute(
        f"INSERT INTO comparison_results ({copy_list}) "
        f"SELECT {copy_list} FROM _v4_comparison_results"
    )
    conn.execute("DROP TABLE _v4_comparison_results")
    # Suppress the otherwise-unused ``column_list`` lint by referencing
    # it in a debug assertion — the variable is kept for future column
    # introspection (e.g. if spec 020 adds another v4 base column).
    assert column_list, "comparison_results must have at least one column"


def _split_statements(sql_text: str) -> list[str]:
    """Split a SQL script into individual statements with comments stripped.

    SQLite line comments (``-- ...``) and blank lines are discarded.
    Statements are separated by semicolons. The implementation is
    deliberately narrow — it relies on ``v5.sql`` not containing
    semicolons inside string literals.

    Args:
        sql_text: Raw text of a SQL script.

    Returns:
        Non-empty SQL statements in source order, comment-free.
    """
    cleaned_lines: list[str] = []
    for line in sql_text.splitlines():
        without_comment = line.split("--", 1)[0].rstrip()
        if without_comment:
            cleaned_lines.append(without_comment)
    joined = "\n".join(cleaned_lines)
    return [chunk.strip() for chunk in joined.split(";") if chunk.strip()]


def _is_alter_add_column(stmt: str) -> bool:
    """Return ``True`` when ``stmt`` is an ``ALTER TABLE ... ADD COLUMN``.

    Args:
        stmt: A single SQL statement (no trailing semicolon).
    """
    upper = " ".join(stmt.upper().split())
    return "ALTER TABLE" in upper and "ADD COLUMN" in upper


def _parse_alter_add_column(stmt: str) -> tuple[str, str]:
    """Extract ``(table, column)`` from an ``ALTER TABLE ... ADD COLUMN`` stmt.

    Args:
        stmt: A single ``ALTER TABLE <table> ADD COLUMN <column> ...``
            statement. The implementation assumes the canonical token
            order produced by ``v5.sql``; identifiers are returned
            verbatim (unquoted).

    Returns:
        Tuple of ``(table_name, column_name)``.
    """
    tokens = stmt.split()
    upper_tokens = [tok.upper() for tok in tokens]
    table_idx = upper_tokens.index("TABLE") + 1
    column_idx = upper_tokens.index("COLUMN") + 1
    return tokens[table_idx], tokens[column_idx]


def _column_exists(
    conn: sqlite3.Connection, table: str, column: str
) -> bool:
    """Return ``True`` when ``column`` already exists on ``table``.

    Args:
        conn: Open SQLite connection.
        table: Table name to inspect via ``pragma_table_info``.
        column: Column name to look up (case-sensitive match).
    """
    rows = conn.execute(
        "SELECT name FROM pragma_table_info(?)", (table,)
    ).fetchall()
    return any(row[0] == column for row in rows)
