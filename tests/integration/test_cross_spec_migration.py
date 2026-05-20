"""Integration tests — spec 020 cross-spec migration (T013, F-5).

Scenarios covered (per contracts/cross_spec_migration.contract.md):

* **B** — Idempotent re-invocation: a v5 database accepts a second
  ``migrate_to_v5`` call without raising and without duplicating the
  ``spec-019`` row.
* **C** — KILL-9 simulation + safe resume: the migration is wrapped in
  a single transaction, so a failure mid-flight leaves the DB at v4 and
  a clean re-invocation completes successfully.
* **E** — Empty environment: an empty SQLite database (no v4 tables)
  raises :class:`MigrationPreconditionError` with an English message
  that names the prior command the operator must run first.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from tube_scout.storage.migrate import (
    MigrationPreconditionError,
    migrate_to_v5,
)

_FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "spec020"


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


def _table_names(db_path: Path) -> set[str]:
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


# ─── Scenario B — idempotent re-invocation ────────────────────────────────


def test_scenario_b_idempotent_reinvocation(tmp_path: Path) -> None:
    """Calling ``migrate_to_v5`` twice produces a stable v5 state.

    The second call must not raise and must not duplicate ``spec-019``
    in ``_schema_version``.
    """
    db = _copy_fixture("v4_after_spec018.db", tmp_path)

    migrate_to_v5(db)
    first_rows = _schema_version_rows(db)

    migrate_to_v5(db)
    second_rows = _schema_version_rows(db)

    assert first_rows == second_rows, (
        f"Idempotent re-invocation must preserve _schema_version rows. "
        f"first={first_rows!r} second={second_rows!r}"
    )
    assert sum(1 for spec, _v in second_rows if spec == "spec-019") == 1, (
        "spec-019 must appear exactly once after two migrations"
    )


# ─── Scenario C — partial-progress safe resume ────────────────────────────


def test_scenario_c_partial_progress_safe_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mid-migration failure leaves the DB recoverable, retry completes.

    Simulates a KILL-9 by monkey-patching ``_execute_v5_sql`` to raise
    after the legacy-PK rebuild but before the v5.sql statements run.
    The first ``migrate_to_v5`` call raises; ``_schema_version`` does
    NOT yet contain a ``spec-019`` row (transaction rolled back). A
    second, normal invocation must complete and produce the full v5
    state.
    """
    from tube_scout.storage import migrate as migrate_module

    db = _copy_fixture("v4_after_spec018.db", tmp_path)

    # Snapshot pre-migration row set so we can verify rollback.
    pre_rows = _schema_version_rows(db)

    real_execute = migrate_module._execute_v5_sql
    call_count = {"n": 0}

    def boom(conn: sqlite3.Connection) -> None:
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("simulated SIGKILL mid-migration")
        real_execute(conn)

    monkeypatch.setattr(migrate_module, "_execute_v5_sql", boom)

    with pytest.raises(RuntimeError, match="simulated SIGKILL"):
        migrate_to_v5(db)

    # No spec-019 row leaked through the failed attempt.
    post_failure_rows = _schema_version_rows(db)
    assert post_failure_rows == pre_rows, (
        f"Failed migration must roll back _schema_version inserts. "
        f"pre={pre_rows!r} post_failure={post_failure_rows!r}"
    )

    # Second invocation (real implementation restored implicitly via
    # the wrapper that calls ``real_execute`` on subsequent calls).
    migrate_to_v5(db)

    final_rows = _schema_version_rows(db)
    assert ("spec-019", "v1") in final_rows, (
        f"Retry must produce a final v5 stamp: {final_rows!r}"
    )
    # All v5 tables present after the successful retry.
    tables = _table_names(db)
    for table in ("reuse_runs", "reuse_checkpoints"):
        assert table in tables, (
            f"Retry must create v5 table {table!r}; tables={sorted(tables)!r}"
        )


# ─── Scenario E — empty environment ───────────────────────────────────────


def test_scenario_e_empty_environment_points_to_prior_command(
    tmp_path: Path,
) -> None:
    """An empty SQLite raises with an English message naming the prior command.

    Story 1 acceptance 4 + FR-014: when no prior ingest has populated
    the database the migration must refuse with a clear English message
    telling the operator which command to run first.
    """
    db = tmp_path / "empty.db"
    # Touch the file so it exists but has no v4 tables.
    sqlite3.connect(str(db)).close()

    with pytest.raises(MigrationPreconditionError) as excinfo:
        migrate_to_v5(db)

    message = str(excinfo.value)
    # English message; must name a concrete prior command token so an
    # operator can copy-paste it.
    assert "_schema_version" in message or "v4" in message.lower(), (
        f"Message must explain the missing baseline: {message!r}"
    )
    assert "tube-scout" in message, (
        f"Message must name the tube-scout command to run first: {message!r}"
    )
    # The prior-stage command is collect ingest (spec 017 unified ingest).
    assert "collect" in message and "ingest" in message, (
        f"Message must point to `tube-scout collect ingest ...`: {message!r}"
    )
