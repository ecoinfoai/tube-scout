"""Contract tests — spec 020 `_schema_version` authority (T012, F-5).

Verifies the spec 020 v4 -> v5 migration uses ``_schema_version``
(spec 011 authoritative form) as the only schema-version surface and
drops any leftover ``schema_version`` (no-underscore) table left over
from the buggy spec 019 v5.sql.

Scenarios covered (per contracts/cross_spec_migration.contract.md):

* **A** — v4 -> v5 on the production-shaped ``v4_after_spec018.db``
  fixture. Verifies exit code 0, the five expected ``_schema_version``
  rows, and the absence of ``schema_version`` (no-underscore).
* **D** — buggy ``schema_version`` jettison. A fixture that carries
  *both* ``_schema_version`` and an empty ``schema_version``
  (no-underscore) gets the legacy table dropped during migration.
* **PK uniqueness** — ``(spec, version)`` pairs in ``_schema_version``
  are unique (data-model.md E-4).
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from tube_scout.storage.migrate import migrate_to_v5

_FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "spec020"
_V4_AFTER_SPEC018 = _FIXTURE_DIR / "v4_after_spec018.db"

_EXPECTED_PRIOR_ROWS = [
    ("spec-011", "v1"),
    ("spec-013", "v1"),
    ("spec-017", "v1"),
    ("spec-018", "v1"),
]


def _copy_fixture(name: str, dest_dir: Path) -> Path:
    """Copy a fixture .db into ``dest_dir`` and return the copy path."""
    src = _FIXTURE_DIR / name
    if not src.exists():
        pytest.fail(
            f"Required spec 020 fixture missing: {src} — "
            "re-run tests/fixtures/spec020/build_v4_fixtures.py"
        )
    dst = dest_dir / name
    shutil.copy2(src, dst)
    return dst


def _table_names(db_path: Path) -> set[str]:
    """Return the set of table names in ``db_path``."""
    conn = sqlite3.connect(str(db_path))
    try:
        return {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    finally:
        conn.close()


def _schema_version_rows(db_path: Path) -> list[tuple[str, str]]:
    """Return ``(spec, version)`` rows from ``_schema_version`` in order."""
    conn = sqlite3.connect(str(db_path))
    try:
        return [
            (row[0], row[1])
            for row in conn.execute(
                "SELECT spec, version FROM _schema_version ORDER BY applied_at"
            )
        ]
    finally:
        conn.close()


# ─── Scenario A — production-shaped v4 -> v5 ──────────────────────────────


def test_scenario_a_v4_spec018_fixture_migrates_to_v5(tmp_path: Path) -> None:
    """Scenario A — ``v4_after_spec018.db`` migrates to v5 cleanly.

    Pass criteria (contract Scenario A row):
    * exit 0 (no exception)
    * ``_schema_version`` has 5 rows (4 prior + spec-019)
    * ``schema_version`` (no-underscore) is absent in sqlite_master
    """
    db = _copy_fixture("v4_after_spec018.db", tmp_path)

    migrate_to_v5(db)

    rows = _schema_version_rows(db)
    assert rows == [
        *_EXPECTED_PRIOR_ROWS,
        ("spec-019", "v1"),
    ], f"_schema_version rows mismatch after v5 migration: {rows!r}"

    tables = _table_names(db)
    assert "schema_version" not in tables, (
        "schema_version (no-underscore) must NOT exist after v5 migration "
        "— spec 020 jettisons the buggy spec 019 form. "
        f"sqlite_master tables: {sorted(tables)!r}"
    )


# ─── Scenario D — buggy schema_version jettison ───────────────────────────


def test_scenario_d_buggy_schema_version_table_is_dropped(
    tmp_path: Path,
) -> None:
    """Scenario D — empty ``schema_version`` table left by buggy spec 019 is dropped.

    Spec 019's pre-fix v5.sql ran ``CREATE TABLE IF NOT EXISTS
    schema_version (version INTEGER ...)`` even on databases that
    already had spec 011's authoritative ``_schema_version`` (spec, version)
    table. If a partial-migration left the no-underscore table behind,
    spec 020 must drop it during the next migration attempt.
    """
    db = _copy_fixture("v4_after_spec018.db", tmp_path)

    # Seed the buggy empty ``schema_version`` (no-underscore) table on top
    # of the existing v4 fixture so the migration starts with both tables
    # present.
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(
            "CREATE TABLE schema_version ("
            " version INTEGER PRIMARY KEY,"
            " applied_at TEXT NOT NULL)"
        )
        conn.commit()
    finally:
        conn.close()

    assert "schema_version" in _table_names(db), (
        "test setup: schema_version (no-underscore) seeding failed"
    )

    migrate_to_v5(db)

    tables = _table_names(db)
    assert "schema_version" not in tables, (
        "spec 020 v5 migration must DROP TABLE IF EXISTS schema_version. "
        f"Tables present: {sorted(tables)!r}"
    )
    # _schema_version remains authoritative with all 5 expected rows.
    rows = _schema_version_rows(db)
    assert rows == [
        *_EXPECTED_PRIOR_ROWS,
        ("spec-019", "v1"),
    ], f"_schema_version rows after Scenario D: {rows!r}"


# ─── PK uniqueness on _schema_version ─────────────────────────────────────


def test_schema_version_spec_version_pairs_are_unique(tmp_path: Path) -> None:
    """``(spec, version)`` pairs in ``_schema_version`` are unique.

    Data-model.md E-4 requires ``(spec, version)`` to uniquely identify
    a migration stamp. The check is independent of whether the table
    uses a composite PK or ``spec`` alone as PK — both shapes enforce
    uniqueness given each spec stamps exactly one row per call.
    """
    db = _copy_fixture("v4_after_spec018.db", tmp_path)
    migrate_to_v5(db)

    conn = sqlite3.connect(str(db))
    try:
        # Confirm at least one PK column is named 'spec' so the table
        # carries the expected primary-key shape (spec 011 single-column
        # or spec 020 composite both satisfy).
        pk_columns = [
            row[1]
            for row in conn.execute("PRAGMA table_info('_schema_version')")
            if row[5]  # pk index column
        ]
        assert "spec" in pk_columns, (
            f"_schema_version PK must include 'spec'; got pk_columns={pk_columns!r}"
        )

        # Count distinct vs total (spec, version) tuples.
        total = conn.execute(
            "SELECT COUNT(*) FROM _schema_version"
        ).fetchone()[0]
        distinct = conn.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT spec, version FROM _schema_version)"
        ).fetchone()[0]
    finally:
        conn.close()

    assert total == distinct, (
        f"_schema_version has duplicate (spec, version) tuples: "
        f"total={total} distinct={distinct}"
    )

    # And idempotent re-invocation must not create a duplicate spec-019 row.
    migrate_to_v5(db)
    rows = _schema_version_rows(db)
    spec_counts: dict[str, int] = {}
    for spec, _version in rows:
        spec_counts[spec] = spec_counts.get(spec, 0) + 1
    assert spec_counts.get("spec-019", 0) == 1, (
        f"spec-019 must have exactly one row after two migrations: {spec_counts!r}"
    )
