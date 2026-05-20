"""Builder for spec 020 v4 baseline SQLite fixtures.

Constructs three databases at well-defined points in the
spec 011 -> 013 -> 017 -> 018 evolution timeline:

- ``v4_after_spec011.db``: ``_schema_version`` has 1 row (spec-011, v1)
- ``v4_after_spec017.db``: ``_schema_version`` has 3 rows
  (spec-011, spec-013, spec-017)
- ``v4_after_spec018.db``: ``_schema_version`` has 4 rows
  (spec-011, spec-013, spec-017, spec-018)

Per cross_spec_migration.contract.md Verify lines 14-16.

Invoked once by Phase 2 T011 to materialize the .db files. Invoked
again by Phase 3 RED tests (test_cross_spec_migration.py) which
``shutil.copy`` a fixture to ``tmp_path`` and verify spec 020's v5
migration succeeds on top of it.

Design choices (per dispatch prompt 'Option A'):

1. Schema construction reuses the production migration entrypoints in
   ``src/tube_scout/storage/content_db.py``:
   ``ContentDB(db_path)`` -> ``migrate_to_v2`` -> ``migrate_to_v3``
   -> ``migrate_to_v4``. This gives us the canonical v4 table set
   (``processing_status``, ``fingerprint_hashes``, ``comparison_results``,
   ``quality_results``, plus spec 011's 7 tables incl. ``_schema_version``,
   plus spec 012's ``audio_fingerprint``, plus spec 013's
   ``channel_metadata`` / ``video_metadata``).

2. Only ``migrate_to_v2`` stamps a ``_schema_version`` row in production.
   spec 013/017/018 migrations never stamped one (this is exactly the
   defect spec 020 is closing). For these fixtures we therefore manually
   ``INSERT OR REPLACE`` the four spec rows with deterministic
   timestamps so the snapshots reflect 'what should have been there had
   each spec stamped its own row'.

3. Sample data is omitted: contracts/cross_spec_migration.contract.md
   Verify-Scenario-A only asserts ``_schema_version`` row sets and
   table presence/absence. The v4 tables exist (their CREATE TABLE
   IF NOT EXISTS ran), they are just empty - which is enough for the
   scenarios covered.

Run::

    uv run python tests/fixtures/spec020/build_v4_fixtures.py
"""

from __future__ import annotations

import gc
import sqlite3
from pathlib import Path

from tube_scout.storage.content_db import (
    ContentDB,
    migrate_to_v2,
    migrate_to_v3,
    migrate_to_v4,
)

# Deterministic timestamps used for the four spec stamps. Sequential
# within a fictional ingest run; fixed strings keep the .db binary
# bytes reproducible across rebuilds.
_TS_SPEC_011 = "2026-05-19T10:00:00+00:00"
_TS_SPEC_013 = "2026-05-19T10:01:00+00:00"
_TS_SPEC_017 = "2026-05-19T10:02:00+00:00"
_TS_SPEC_018 = "2026-05-19T10:03:00+00:00"


def _build_v4_schema(db_path: Path) -> None:
    """Construct an empty v4 SQLite database using the production migrations.

    Args:
        db_path: Path where the new SQLite database should be written.
            Any existing file is removed first so the build is repeatable.
    """
    db_path.unlink(missing_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # Step 1 -- spec 007 baseline (v1) via ContentDB.__init__.
    db = ContentDB(db_path)
    db.close()

    # Step 2 -- spec 011 v2 schema. This is the only production migration
    # that writes a ``_schema_version`` row (for spec-011). We overwrite
    # it below with a deterministic timestamp.
    migrate_to_v2(db_path)

    # Step 3 -- spec 012 v3 audio_fingerprint table (and user_version = 3,
    # which migrate_to_v4 requires).
    migrate_to_v3(db_path)

    # Step 4 -- spec 013 v4 channel_metadata + video_metadata tables and
    # column expansions.
    migrate_to_v4(db_path)

    # ``migrate_to_v4`` uses ``with sqlite3.connect(...) as conn:`` which
    # commits but does not close the connection on Python 3.11. Force
    # garbage collection so any leftover connection handle is finalized
    # before the compaction step grabs an exclusive lock for ``VACUUM``.
    gc.collect()


def _stamp_schema_version(
    db_path: Path,
    rows: list[tuple[str, str, str]],
) -> None:
    """Replace the ``_schema_version`` rows with a deterministic set.

    Args:
        db_path: Path to the v4 SQLite database.
        rows: Iterable of ``(spec, version, applied_at)`` tuples to
            stamp. The production schema in ``content_db.py`` declares
            ``spec TEXT PRIMARY KEY``, so each ``spec`` value must be
            unique within the call.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        # Wipe any rows the production migrations stamped so the fixture
        # contains exactly the rows the caller requested with deterministic
        # timestamps (migrate_to_v2 writes a runtime-now row for spec-011
        # that would otherwise drift between rebuilds).
        conn.execute("DELETE FROM _schema_version")
        conn.executemany(
            "INSERT INTO _schema_version (spec, version, applied_at) VALUES (?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


def _compact(db_path: Path) -> None:
    """Compact the fixture so the committed binary stays under 50 KB.

    The production migrations switch ``journal_mode`` to WAL and use the
    default 4096-byte page size, which inflates a schema-only database
    to roughly 176 KB. Phase 3 tests ``shutil.copy`` the fixture to a
    tmp path before running ``migrate_to_v5`` (which re-enables WAL on
    the copy), so we can safely switch the on-disk fixture back to the
    rollback journal and a 1024-byte page size before committing.

    Args:
        db_path: Path to the v4 SQLite database.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.execute("PRAGMA page_size = 1024")
        conn.execute("VACUUM")
    finally:
        conn.close()


def build_v4_after_spec011(db_path: Path) -> None:
    """Build the ``v4_after_spec011.db`` fixture.

    State: v4 table schema is fully present, but ``_schema_version`` has
    only the ``spec-011`` row -- the snapshot of a project that ran spec
    011 collection then nothing else.

    Args:
        db_path: Output path for the SQLite file.
    """
    _build_v4_schema(db_path)
    _stamp_schema_version(
        db_path,
        [("spec-011", "v1", _TS_SPEC_011)],
    )
    _compact(db_path)


def build_v4_after_spec017(db_path: Path) -> None:
    """Build the ``v4_after_spec017.db`` fixture.

    State: v4 table schema fully present; ``_schema_version`` contains
    three rows for spec-011 / spec-013 / spec-017 with sequential
    deterministic timestamps.

    Args:
        db_path: Output path for the SQLite file.
    """
    _build_v4_schema(db_path)
    _stamp_schema_version(
        db_path,
        [
            ("spec-011", "v1", _TS_SPEC_011),
            ("spec-013", "v1", _TS_SPEC_013),
            ("spec-017", "v1", _TS_SPEC_017),
        ],
    )
    _compact(db_path)


def build_v4_after_spec018(db_path: Path) -> None:
    """Build the ``v4_after_spec018.db`` fixture.

    State: v4 table schema fully present; ``_schema_version`` contains
    four rows for spec-011 / spec-013 / spec-017 / spec-018 -- the
    actual production shape on a fully ingested project before spec
    020's v5 migration runs.

    Args:
        db_path: Output path for the SQLite file.
    """
    _build_v4_schema(db_path)
    _stamp_schema_version(
        db_path,
        [
            ("spec-011", "v1", _TS_SPEC_011),
            ("spec-013", "v1", _TS_SPEC_013),
            ("spec-017", "v1", _TS_SPEC_017),
            ("spec-018", "v1", _TS_SPEC_018),
        ],
    )
    _compact(db_path)


def main() -> None:
    """Build all three fixtures. Idempotent -- overwrites existing files."""
    fixture_dir = Path(__file__).parent
    build_v4_after_spec011(fixture_dir / "v4_after_spec011.db")
    build_v4_after_spec017(fixture_dir / "v4_after_spec017.db")
    build_v4_after_spec018(fixture_dir / "v4_after_spec018.db")
    print("3 fixtures built.")


if __name__ == "__main__":
    main()
