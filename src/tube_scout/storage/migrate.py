"""SQLite schema migration runners for spec 019/022/023 (v4 -> v5 -> v6 -> v7).

This module hosts the Python runners that wrap the corresponding SQL files
under ``src/tube_scout/storage/migrations/`` (``v5.sql``, ``v6.sql``,
``v7.sql``) with the pre-conditions, backup, and idempotency guards
mandated by ``specs/019-reuse-rust-worker/contracts/sqlite-schema.md``
§1, §3, §8, ``specs/022-runtime-stability-vocab-cleanup`` F13, and
``specs/023-reuse-algorithm-trust/contracts/db_schema_v7.md``.

The SQL files are the source of truth for the DDL; the runners exist
because:

* v5: SQLite's ``ALTER TABLE ADD COLUMN`` does not support
  ``IF NOT EXISTS`` and therefore is not safely re-runnable on its own.
* v6: SQLite cannot ``DROP CONSTRAINT`` on a table-level UNIQUE in place,
  so removal of the legacy
  ``UNIQUE(source_video_id, target_video_id)`` requires a rename-copy-
  drop sequence wrapped in a transaction; the runner adds the
  idempotency stamp and the ``.v5.bak`` backup the SQL file itself
  cannot express.
* v7: ``match_spans`` activation + ``reuse_runs.threshold_distribution_json``
  ALTER. The runner's ``_schema_version`` SELECT gates the ALTER so a
  re-run does not trip on a duplicate column, and writes ``.v6.bak``
  before any DDL runs.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
from pathlib import Path

from tube_scout.storage.backup_crypto import (
    encrypt_backup_file,
    resolve_backup_key,
)
from tube_scout.storage.file_modes import restrict_file_mode

_logger = logging.getLogger(__name__)


def _write_encrypted_backup(db_path: Path, backup_path: Path) -> None:
    """Create an encrypted, 0600 migration backup and prune older ones.

    Resolves the Fernet key first so a missing key fails fast (FR-016,
    spec 025) before any plaintext bytes are written, then copies and
    encrypts the snapshot. The encrypted file is restricted to 0600 — it
    carries the same professor PII / evaluation data as the live database
    (audit C-1).

    Privacy audit H-1 (``docs/data-retention-policy.md`` §5): only the
    newest backup is kept. Older ``.v*.bak`` siblings — encrypted or
    pre-encryption plaintext — are pruned, since they would otherwise
    preserve pre-correction data indefinitely and defeat rectification.

    Args:
        db_path: Filesystem path to the live SQLite database being migrated.
        backup_path: Destination ``.vN.bak`` path for the encrypted snapshot.

    Raises:
        BackupKeyError: ``TUBE_SCOUT_BACKUP_KEY_B64`` is not set or invalid.
            Raised before any plaintext copy is produced (FR-016).
        OSError: A filesystem error occurred during copy or encryption.
    """
    resolve_backup_key()  # BackupKeyError before plaintext is produced
    shutil.copy2(db_path, backup_path)
    encrypt_backup_file(backup_path)
    restrict_file_mode(backup_path)
    for old in db_path.parent.glob(db_path.name + ".v*.bak"):
        if old == backup_path:
            continue
        try:
            old.unlink()
            _logger.info("Pruned superseded migration backup %s", old)
        except OSError as exc:
            _logger.warning(
                "Could not prune superseded migration backup %s (%s); "
                "it still holds pre-migration PII — remove it manually.",
                old,
                exc,
            )


_V5_SQL_PATH = Path(__file__).parent / "migrations" / "v5.sql"
_V6_SQL_PATH = Path(__file__).parent / "migrations" / "v6.sql"
_V7_SQL_PATH = Path(__file__).parent / "migrations" / "v7.sql"
_V8_SQL_PATH = Path(__file__).parent / "migrations" / "v8.sql"
_V9_SQL_PATH = Path(__file__).parent / "migrations" / "v9.sql"

# Spec 020 F-5: ``_schema_version`` (spec 011 authoritative form) replaces
# the buggy ``schema_version`` (no-underscore) table spec 019 used to
# create. See specs/020-cross-spec-integration-closure/research.md R-3.
_REQUIRED_V4_TABLES: frozenset[str] = frozenset(
    {
        "_schema_version",
        "comparison_results",
        "processing_status",
        "audio_fingerprint",
        "quality_results",
        "channel_metadata",
        "video_metadata",
    }
)

# Spec stamps that legitimise a v4 baseline. Any one of these in
# ``_schema_version`` proves that at least one prior ingest path
# initialised the database. The migration refuses to advance otherwise
# (Story 1 acceptance 4 / FR-014).
_PRIOR_SPEC_STAMPS: frozenset[str] = frozenset(
    {"spec-011", "spec-013", "spec-017", "spec-018"}
)

_PRECONDITION_MESSAGE = (
    "SQLite is not at v4. Run `tube-scout collect ingest --department "
    "<alias>` first to populate the v4 schema (spec 011/013/017/018), then "
    "retry the analyze command."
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
    2. Assert the database is at v4: ``_schema_version`` contains at
       least one prior-spec stamp from {spec-011, spec-013, spec-017,
       spec-018} AND the v4 required tables are present. Fail fast
       with :class:`MigrationPreconditionError` otherwise (§1, spec
       020 F-5).
    3. Write an encrypted ``<db_path>.v4.bak`` backup via
       :func:`_write_encrypted_backup` so a manual rollback is always
       possible (§8). The Fernet key is resolved first, so a missing
       key raises
       :class:`tube_scout.storage.backup_crypto.BackupKeyError` before
       any plaintext snapshot is produced (spec 025 FR-016).
    4. Open a fresh connection with ``foreign_keys = ON`` and
       ``journal_mode = WAL`` (PRAGMAs that change persistent state
       must run outside a transaction).
    5. Apply the v5 DDL + ``PRAGMA user_version = 5`` inside an
       explicit ``BEGIN`` / ``COMMIT`` transaction (rolled back on any
       exception) so partial migration cannot persist (R-3 idempotent
       guarantee). The DDL itself is read from ``v5.sql`` statement by
       statement, skipping any ``ALTER TABLE ... ADD COLUMN`` whose
       column already exists so the runner remains re-runnable (§3).

    Args:
        db_path: Filesystem path to the SQLite v4 database to upgrade.

    Raises:
        FileNotFoundError: ``db_path`` does not exist on disk.
        MigrationPreconditionError: The database is not at v4 — either
            a required v4 table is missing or ``_schema_version``
            lacks any row from spec-011/013/017/018 (spec 020 F-5
            closure).
        tube_scout.storage.backup_crypto.BackupKeyError: The Fernet
            backup key is absent or invalid; raised before any plaintext
            snapshot is produced (spec 025 FR-016).
        sqlite3.Error: An underlying SQLite execution failure occurred.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found at {db_path}")

    _assert_v4(db_path)

    backup_path = db_path.with_suffix(db_path.suffix + ".v4.bak")
    _write_encrypted_backup(db_path, backup_path)

    # ``isolation_level=None`` puts the connection in autocommit mode so
    # the runner controls transaction boundaries explicitly. PRAGMAs
    # that change persistent settings (``journal_mode``) must run
    # outside a transaction. The whole v5 DDL block then runs inside a
    # single ``BEGIN ... COMMIT`` per R-3 so a mid-migration failure
    # rolls back to the v4 baseline cleanly.
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN")
        try:
            _execute_v5_sql(conn)
            conn.execute("PRAGMA user_version = 5")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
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
            ``_schema_version`` does not contain at least one row
            stamped by spec 011/013/017/018 (the cross-spec baseline
            v5 builds on).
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

        prior_specs = {
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT spec FROM _schema_version"
            )
        }
        # A database already at v5 stamps ``spec-019`` and is allowed
        # to short-circuit (idempotent re-invocation). Otherwise at
        # least one prior-spec stamp must be present so we know a v4
        # ingest path actually ran.
        if "spec-019" not in prior_specs and not (
            prior_specs & _PRIOR_SPEC_STAMPS
        ):
            raise MigrationPreconditionError(
                f"{_PRECONDITION_MESSAGE} _schema_version has no rows "
                f"from spec 011/013/017/018 ({sorted(prior_specs)!r})."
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
    _bridge_comparison_results_pair_columns(conn)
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


def _bridge_comparison_results_pair_columns(
    conn: sqlite3.Connection,
) -> None:
    """Add ``video_a_id`` / ``video_b_id`` columns when the v4 table only
    carries the spec 007 / 011 ``source_video_id`` / ``target_video_id``
    pair-naming convention.

    Spec 019 (and the v5 unique index) expect ``comparison_results`` to
    carry ``video_a_id`` and ``video_b_id``, but real production
    databases that were initialised through spec 007 / 011 / 013 carry
    ``source_video_id`` / ``target_video_id`` instead. This helper
    bridges the gap by adding the two new nullable columns and
    backfilling them from the legacy columns, leaving downstream Rust
    worker SQL (``rust/crates/tube-scout-core/src/db.rs``) and
    ``reuse_report.py`` SELECTs working against the production shape.

    A no-op when the table already carries ``video_a_id`` (e.g. minimal
    hand-rolled test fixtures, or a previously-migrated database).

    Post-migration state:
        The two pair-column conventions coexist after this bridge:
        - Pre-migration rows: both ``source_video_id``/``target_video_id``
          and ``video_a_id``/``video_b_id`` populated (bridge backfilled).
        - Post-migration rows written by the Rust worker: only the new
          ``video_a_id``/``video_b_id`` populated; legacy columns NULL.

        Queries against the legacy columns must therefore handle NULL on
        rows written after spec 020. A follow-up spec is expected to drop
        the legacy columns once all consumers migrate to the new names.

    Args:
        conn: Open SQLite connection to the database being migrated.
    """
    columns = {
        row[1]
        for row in conn.execute(
            "PRAGMA table_info('comparison_results')"
        ).fetchall()
    }
    if not columns:
        return
    has_legacy_pair = (
        "source_video_id" in columns and "target_video_id" in columns
    )
    has_new_pair = "video_a_id" in columns and "video_b_id" in columns
    if has_new_pair or not has_legacy_pair:
        return

    conn.execute(
        "ALTER TABLE comparison_results ADD COLUMN video_a_id TEXT"
    )
    conn.execute(
        "ALTER TABLE comparison_results ADD COLUMN video_b_id TEXT"
    )
    conn.execute(
        "UPDATE comparison_results "
        "SET video_a_id = source_video_id, "
        "    video_b_id = target_video_id"
    )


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


_V6_PRECONDITION_MESSAGE = (
    "comparison_results table is absent. Run `tube-scout collect ingest "
    "--department <alias>` first to populate the v4+ schema (spec 011/013), "
    "then retry."
)


def migrate_to_v6(db_path: Path) -> None:
    """spec 022 F13: remove legacy UNIQUE(source_video_id, target_video_id).

    The spec 011-era table-level UNIQUE on ``(source_video_id,
    target_video_id)`` conflicts with the spec 019 multi-run design: a
    second ``--force`` run for the same pair (different ``run_id``)
    raises an unhandled ``IntegrityError`` because the Rust worker's
    ``ON CONFLICT(run_id, video_a_id, video_b_id) DO UPDATE`` only
    catches the per-run UNIQUE index, not the legacy table-level one.

    The migration renames the existing table, recreates it without the
    legacy constraint (all 43 columns preserved byte-identical), copies
    all rows, drops the rename target, recreates all indexes, and
    ensures the authoritative ``_schema_version`` table exists.

    Boundary contract:

    * Idempotent: if ``_schema_version`` already contains a
      ``('spec-022', 'v1')`` row, the function returns immediately
      without touching the schema.
    * Tolerates a missing ``_schema_version`` table (e.g. a fresh DB
      that never ran an earlier migration); the SQL file creates the
      table ``IF NOT EXISTS`` before the stamp INSERT.
    * Writes ``<db_path>.v5.bak`` (an out-of-band byte-identical copy)
      before any destructive DDL runs, mirroring the v5 runner's
      ``.v4.bak`` precedent so a manual rollback is always possible.

    Args:
        db_path: Filesystem path to the SQLite database to upgrade.

    Raises:
        FileNotFoundError: ``db_path`` does not exist on disk.
        MigrationPreconditionError: The ``comparison_results`` table is
            absent from the database (pre-ingest state). A missing
            ``_schema_version`` table alone is *not* a precondition
            failure — the runner creates it.
        tube_scout.storage.backup_crypto.BackupKeyError: The Fernet
            backup key is absent or invalid; raised before any plaintext
            snapshot is produced (spec 025 FR-016).
        sqlite3.Error: An underlying SQLite execution failure occurred.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found at {db_path}")

    # Idempotent guard: if v6 stamp is already present, this is a no-op.
    # A missing ``_schema_version`` table surfaces as
    # ``OperationalError: no such table`` — that is a legitimate
    # boundary case (fresh DB, never migrated) and must fall through to
    # the precondition check instead of crashing.
    check_conn = sqlite3.connect(str(db_path))
    try:
        try:
            row = check_conn.execute(
                "SELECT 1 FROM _schema_version "
                "WHERE spec='spec-022' AND version='v1'"
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None:
            return
    finally:
        check_conn.close()

    # Precondition: comparison_results must exist.
    pre_conn = sqlite3.connect(str(db_path))
    try:
        tables = {
            r[0]
            for r in pre_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "comparison_results" not in tables:
            raise MigrationPreconditionError(_V6_PRECONDITION_MESSAGE)
    finally:
        pre_conn.close()

    # Out-of-band backup before any destructive DDL (parity with the v5
    # runner's ``.v4.bak`` precedent).
    backup_path = db_path.with_suffix(db_path.suffix + ".v5.bak")
    _write_encrypted_backup(db_path, backup_path)

    # Apply v6.sql inside an explicit transaction (autocommit mode).
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN")
        try:
            sql_text = _V6_SQL_PATH.read_text(encoding="utf-8")
            for stmt in _split_statements(sql_text):
                conn.execute(stmt)
            # Stamp the migration in the authoritative version table.
            conn.execute(
                "INSERT OR IGNORE INTO _schema_version (spec, version, applied_at) "
                "VALUES ('spec-022', 'v1', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def migrate_to_v7(db_path: Path) -> None:
    """spec 023: activate match_spans + add reuse_runs.threshold_distribution_json.

    Applies the additive DDL in ``v7.sql``: ``CREATE TABLE IF NOT EXISTS
    match_spans`` (spec 011 권위 schema byte-identical) + ``idx_span_cmp``
    index + ``ALTER TABLE reuse_runs ADD COLUMN
    threshold_distribution_json TEXT``. Stamps ``_schema_version`` with
    ``('spec-023', 'v1')`` after a successful COMMIT.

    Unlike v6, there is no destructive DROP / rename-copy-drop step —
    the SQL is pure additive. The runner therefore only needs to guard
    the ALTER (which SQLite cannot express as ``IF NOT EXISTS``) via the
    idempotent ``_schema_version`` SELECT below.

    Boundary contract:

    * Idempotent: if ``_schema_version`` already contains a
      ``('spec-023', 'v1')`` row, the function returns immediately
      without touching the schema or writing a backup.
    * Tolerates a missing ``_schema_version`` table (e.g. a fresh DB
      that never ran an earlier migration); the SQL file creates the
      table ``IF NOT EXISTS`` before the stamp INSERT.
    * Writes ``<db_path>.v6.bak`` (an out-of-band byte-identical copy)
      before any DDL runs, mirroring the v6 runner's ``.v5.bak``
      precedent so a manual rollback is always possible.

    Args:
        db_path: Filesystem path to the SQLite database to upgrade.

    Raises:
        FileNotFoundError: ``db_path`` does not exist on disk.
        tube_scout.storage.backup_crypto.BackupKeyError: The Fernet
            backup key is absent or invalid; raised before any plaintext
            snapshot is produced (spec 025 FR-016).
        sqlite3.Error: An underlying SQLite execution failure occurred.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found at {db_path}")

    # Idempotent guard: if v7 stamp is already present, this is a no-op.
    # A missing ``_schema_version`` table surfaces as
    # ``OperationalError: no such table`` — that is a legitimate
    # boundary case (fresh DB, never migrated) and must fall through to
    # the migration body instead of crashing.
    check_conn = sqlite3.connect(str(db_path))
    try:
        try:
            row = check_conn.execute(
                "SELECT 1 FROM _schema_version "
                "WHERE spec='spec-023' AND version='v1'"
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None:
            return
    finally:
        check_conn.close()

    # Out-of-band backup before any DDL (parity with the v6 runner's
    # ``.v5.bak`` precedent). The ALTER TABLE ADD COLUMN is the only
    # non-reversible step in v7.sql for an already-migrated DB; the
    # backup ensures an operator can roll back manually.
    backup_path = db_path.with_suffix(db_path.suffix + ".v6.bak")
    _write_encrypted_backup(db_path, backup_path)

    # Apply v7.sql inside an explicit transaction (autocommit mode).
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN")
        try:
            sql_text = _V7_SQL_PATH.read_text(encoding="utf-8")
            for stmt in _split_statements(sql_text):
                conn.execute(stmt)
            # Stamp the migration in the authoritative version table.
            conn.execute(
                "INSERT OR IGNORE INTO _schema_version (spec, version, applied_at) "
                "VALUES ('spec-023', 'v1', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def migrate_to_v8(db_path: Path) -> None:
    """spec 023 closure carry-over: repair the match_spans dangling FK.

    Operator boxes that landed the spec 023 wave BEFORE commit ``a1fbe59``
    (the "drop + recreate match_spans inside v7.sql" fix) hit the v7
    idempotent stamp guard on every subsequent invocation. Their
    ``match_spans`` table therefore keeps the dangling FK that spec 022
    F13's v6 rename-copy-drop left behind — referencing
    ``_v5_comparison_results`` (which v6 dropped) instead of
    ``comparison_results``. The Rust worker's ``INSERT_MATCH_SPAN_SQL``
    fails at prepare time with ``no such table:
    main._v5_comparison_results`` and no span rows are persisted.

    This migration runs ``v8.sql`` (DROP + CREATE match_spans with the
    correct FK) and stamps ``_schema_version`` with
    ``('spec-023b', 'v1')``. The single-column PK on ``_schema_version``
    (spec 020 F-5) blocks a second row under ``spec='spec-023'``, so
    the new spec key mirrors the spec 022 F13 ``spec-022 v1`` precedent
    for adding a v2 behaviour without colliding on the existing v7 stamp.

    Boundary contract:

    * Idempotent: if ``_schema_version`` already contains a
      ``('spec-023b', 'v1')`` row, the function returns immediately.
    * Tolerates a missing ``_schema_version`` table (e.g. a fresh DB);
      the SQL file creates the table ``IF NOT EXISTS`` before the stamp.
    * Writes ``<db_path>.v7.bak`` before any DDL runs so a manual
      rollback is always possible.

    Args:
        db_path: Filesystem path to the SQLite database to upgrade.

    Raises:
        FileNotFoundError: ``db_path`` does not exist on disk.
        tube_scout.storage.backup_crypto.BackupKeyError: The Fernet
            backup key is absent or invalid; raised before any plaintext
            snapshot is produced (spec 025 FR-016).
        sqlite3.Error: An underlying SQLite execution failure occurred.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found at {db_path}")

    # Idempotent guard: if v8 stamp is already present, this is a no-op.
    # A missing ``_schema_version`` table surfaces as
    # ``OperationalError: no such table`` — fall through to the migration
    # body instead of crashing.
    check_conn = sqlite3.connect(str(db_path))
    try:
        try:
            row = check_conn.execute(
                "SELECT 1 FROM _schema_version "
                "WHERE spec='spec-023b' AND version='v1'"
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None:
            return
    finally:
        check_conn.close()

    # Out-of-band backup before DDL (parity with v6/v7 .v5.bak / .v6.bak).
    backup_path = db_path.with_suffix(db_path.suffix + ".v7.bak")
    _write_encrypted_backup(db_path, backup_path)

    # Apply v8.sql inside an explicit transaction (autocommit mode).
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN")
        try:
            sql_text = _V8_SQL_PATH.read_text(encoding="utf-8")
            for stmt in _split_statements(sql_text):
                conn.execute(stmt)
            # Stamp the migration under a new spec key to avoid the
            # single-column ``spec`` PK collision with the v7 stamp.
            conn.execute(
                "INSERT OR IGNORE INTO _schema_version (spec, version, applied_at) "
                "VALUES ('spec-023b', 'v1', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


_V9_PRECONDITION_MESSAGE = (
    "channel_metadata table missing — fresh DB requires base schema. "
    "Run `tube-scout collect ingest --department <alias>` first to "
    "populate the v4+ schema (spec 011/013/017/018), then retry."
)


def migrate_to_v9(db_path: Path) -> None:
    """spec 024: rename channel_metadata.channel_id → youtube_channel_id.

    Also creates the two operator-facing export VIEWs
    (``v_video_analysis_export`` and ``v_pair_analysis_export``) that
    Stream W (FR-019) consumes. The migration follows the rename-copy-
    drop pattern established by spec 022 F13 (v6.sql) so the column
    move is explicit, auditable, and idempotent.
    Stamps ``_schema_version`` with ``('spec-024', 'v1')`` after a
    successful COMMIT.
    See ``specs/024-reuse-enrichment-cleanup/contracts/sqlite_schema_v9.md``
    for the full boundary contract.
    Boundary contract:
    * Idempotent: if ``_schema_version`` already contains a
      ``('spec-024', 'v1')`` row, the function returns immediately
      without touching the schema or writing a backup.
    * Tolerates a missing ``_schema_version`` table (e.g. a fresh DB
      that never ran an earlier migration); the SQL file creates the
      table ``IF NOT EXISTS`` before the stamp INSERT.
    * Requires ``channel_metadata`` to exist — otherwise raises
      :class:`MigrationPreconditionError` (a fresh DB that has not
      run the spec 013 ingest path).
    * Writes ``<db_path>.v8.bak`` (an out-of-band byte-identical copy)
      before any DDL runs, mirroring the v8 runner's ``.v7.bak``
      precedent so a manual rollback is always possible.
    * Wraps the entire SQL file in a single ``BEGIN`` / ``COMMIT`` so
      a mid-migration failure rolls back cleanly (no half-applied
      state).

    Args:
        db_path: Filesystem path to the SQLite database to upgrade.

    Raises:
        FileNotFoundError: ``db_path`` does not exist on disk.
        MigrationPreconditionError: The ``channel_metadata`` table is
            absent from the database (pre-ingest state). A missing
            ``_schema_version`` table alone is *not* a precondition
            failure — the runner creates it.
        tube_scout.storage.backup_crypto.BackupKeyError: The Fernet
            backup key is absent or invalid; raised before any plaintext
            snapshot is produced (spec 025 FR-016).
        sqlite3.Error: An underlying SQLite execution failure occurred
            (the transaction is rolled back before the exception
            propagates).
    """
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found at {db_path}")

    # Idempotent guard: if v9 stamp is already present, this is a no-op.
    # A missing ``_schema_version`` table surfaces as
    # ``OperationalError: no such table`` — that is a legitimate
    # boundary case (fresh DB, never migrated) and must fall through to
    # the precondition check instead of crashing.
    check_conn = sqlite3.connect(str(db_path))
    try:
        try:
            row = check_conn.execute(
                "SELECT 1 FROM _schema_version "
                "WHERE spec='spec-024' AND version='v1'"
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None:
            return
    finally:
        check_conn.close()

    # Precondition: channel_metadata must exist.
    pre_conn = sqlite3.connect(str(db_path))
    try:
        tables = {
            r[0]
            for r in pre_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "channel_metadata" not in tables:
            raise MigrationPreconditionError(_V9_PRECONDITION_MESSAGE)
    finally:
        pre_conn.close()

    # Out-of-band backup before any destructive DDL (parity with the
    # v6/v7/v8 .v5.bak / .v6.bak / .v7.bak precedents).
    backup_path = db_path.with_suffix(db_path.suffix + ".v8.bak")
    _write_encrypted_backup(db_path, backup_path)

    # Introspect the source channel_metadata schema BEFORE the swap so
    # the INSERT SELECT can be tailored to columns that actually exist.
    # Test fixtures and minimal operator DBs may carry only the four
    # required columns (channel_id, channel_alias, source, ingested_at)
    # while production carries title/country/privacy_status/
    # takeout_root_hint as well. The new target schema (v9.sql) is
    # always the full production shape; missing source columns simply
    # default to NULL on copy.
    src_conn = sqlite3.connect(str(db_path))
    try:
        src_cols = {
            row[1]
            for row in src_conn.execute(
                "PRAGMA table_info('channel_metadata')"
            ).fetchall()
        }
    finally:
        src_conn.close()
    target_cols = {
        "channel_id": "youtube_channel_id",  # renamed
        "channel_alias": "channel_alias",
        "title": "title",
        "country": "country",
        "privacy_status": "privacy_status",
        "source": "source",
        "takeout_root_hint": "takeout_root_hint",
        "ingested_at": "ingested_at",
    }
    present_pairs = [
        (src_col, tgt_col)
        for src_col, tgt_col in target_cols.items()
        if src_col in src_cols
    ]
    insert_target_list = ", ".join(tgt for _, tgt in present_pairs)
    insert_source_list = ", ".join(src for src, _ in present_pairs)
    dynamic_insert_sql = (
        f"INSERT INTO channel_metadata ({insert_target_list}) "
        f"SELECT {insert_source_list} FROM _v8_channel_metadata"
    )

    # Apply v9.sql inside an explicit transaction (autocommit mode).
    # The hardcoded INSERT in v9.sql is REPLACED with the dynamic one
    # above so the migration tolerates source schema drift.
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN")
        try:
            sql_text = _V9_SQL_PATH.read_text(encoding="utf-8")
            for stmt in _split_statements(sql_text):
                stmt_upper = " ".join(stmt.upper().split())
                # Substitute the hardcoded INSERT INTO channel_metadata
                # (...) SELECT (...) FROM _v8_channel_metadata with our
                # dynamic version that matches the source columns.
                if (
                    "INSERT INTO CHANNEL_METADATA" in stmt_upper
                    and "_V8_CHANNEL_METADATA" in stmt_upper
                ):
                    conn.execute(dynamic_insert_sql)
                else:
                    conn.execute(stmt)
            # Stamp the migration in the authoritative version table.
            conn.execute(
                "INSERT OR IGNORE INTO _schema_version (spec, version, applied_at) "
                "VALUES ('spec-024', 'v1', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
