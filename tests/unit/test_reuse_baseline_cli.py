"""Unit tests for ``tube-scout reuse baseline {add,remove,list}`` (T044 RED).

Contract: ``specs/024-reuse-enrichment-cleanup/contracts/reuse_baseline_cli.md``.

These cases exercise the CLI surface end-to-end via the typer
``CliRunner`` against a tmp_path department layout. The baseline.yaml
loader (``services.baseline_yaml_loader``) is the boundary used to
assert the round-trip semantics.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tube_scout.cli.main import app


def _runner() -> CliRunner:
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:
        return CliRunner()


def _seed_dept(tmp_path: Path, *, professors: list[str] | None = None) -> Path:
    """Build a minimal department tree + (optional) professor_pool entries.

    Returns the ``data_root`` (which contains the ``nursing`` alias dir).
    """
    from tube_scout.storage.content_db import (
        ContentDB,
        migrate_to_v2,
        migrate_to_v3,
        migrate_to_v4,
    )

    data_root = tmp_path / "data"
    dept_dir = data_root / "nursing"
    content_dir = dept_dir / "02_analyze" / "content"
    reuse_dir = dept_dir / "02_analyze" / "reuse"
    content_dir.mkdir(parents=True)
    reuse_dir.mkdir(parents=True)
    db_path = content_dir / "content_reuse.db"
    ContentDB(db_path).close()
    migrate_to_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)

    if professors:
        conn = sqlite3.connect(str(db_path))
        try:
            for pid in professors:
                conn.execute(
                    "INSERT INTO professor_pool ("
                    "professor_id, display_name, created_at, created_by"
                    ") VALUES (?,?,?,?)",
                    (pid, pid.replace("_", " ").title(), "2026-05-24T00:00:00Z", "test"),
                )
            conn.commit()
        finally:
            conn.close()
    return data_root


def _baseline_path(data_root: Path) -> Path:
    return data_root / "nursing" / "02_analyze" / "reuse" / "baseline.yaml"


# ---------------------------------------------------------------------------
# baseline add
# ---------------------------------------------------------------------------


def test_add_creates_yaml_if_missing(tmp_path: Path) -> None:
    """``baseline add`` writes a fresh baseline.yaml when none exists."""
    data_root = _seed_dept(tmp_path, professors=["prof_kim"])
    assert not _baseline_path(data_root).exists()

    result = _runner().invoke(
        app,
        [
            "reuse",
            "baseline",
            "add",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "오늘 강의 시작합니다",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, result.output
    assert _baseline_path(data_root).exists()
    from tube_scout.services.baseline_yaml_loader import load_baseline_overrides

    config = load_baseline_overrides(data_root / "nursing")
    assert "prof_kim" in config.professors
    assert "오늘 강의 시작합니다" in config.professors["prof_kim"].additional_phrases


def test_add_appends_to_existing(tmp_path: Path) -> None:
    """A second add for the same professor appends without dropping the first."""
    data_root = _seed_dept(tmp_path, professors=["prof_kim"])
    runner = _runner()
    runner.invoke(
        app,
        [
            "reuse",
            "baseline",
            "add",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "phrase one",
            "--data-dir",
            str(data_root),
        ],
    )
    result = runner.invoke(
        app,
        [
            "reuse",
            "baseline",
            "add",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "phrase two",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, result.output

    from tube_scout.services.baseline_yaml_loader import load_baseline_overrides

    config = load_baseline_overrides(data_root / "nursing")
    phrases = config.professors["prof_kim"].additional_phrases
    assert "phrase one" in phrases
    assert "phrase two" in phrases


def test_add_duplicate_noop(tmp_path: Path) -> None:
    """Re-adding the same phrase exits 0 without double-entry."""
    data_root = _seed_dept(tmp_path, professors=["prof_kim"])
    runner = _runner()
    runner.invoke(
        app,
        [
            "reuse",
            "baseline",
            "add",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "dup",
            "--data-dir",
            str(data_root),
        ],
    )
    result = runner.invoke(
        app,
        [
            "reuse",
            "baseline",
            "add",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "dup",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, result.output

    from tube_scout.services.baseline_yaml_loader import load_baseline_overrides

    config = load_baseline_overrides(data_root / "nursing")
    phrases = config.professors["prof_kim"].additional_phrases
    assert phrases.count("dup") == 1


# ---------------------------------------------------------------------------
# baseline remove
# ---------------------------------------------------------------------------


def test_remove_returns_zero_on_existing(tmp_path: Path) -> None:
    """Removing a present phrase exits 0 and drops it from the YAML."""
    data_root = _seed_dept(tmp_path, professors=["prof_kim"])
    runner = _runner()
    runner.invoke(
        app,
        [
            "reuse",
            "baseline",
            "add",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "to remove",
            "--data-dir",
            str(data_root),
        ],
    )
    result = runner.invoke(
        app,
        [
            "reuse",
            "baseline",
            "remove",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "to remove",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, result.output

    from tube_scout.services.baseline_yaml_loader import load_baseline_overrides

    config = load_baseline_overrides(data_root / "nursing")
    assert "to remove" not in config.professors["prof_kim"].additional_phrases


def test_remove_returns_12_on_absent(tmp_path: Path) -> None:
    """Removing a phrase that does not exist exits 12 per contract."""
    data_root = _seed_dept(tmp_path, professors=["prof_kim"])
    result = _runner().invoke(
        app,
        [
            "reuse",
            "baseline",
            "remove",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "never-added",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 12, (
        f"missing phrase remove must exit 12; got {result.exit_code}, "
        f"output={result.output!r}"
    )


def test_remove_with_mark_auto_removed_appends_to_removed_list(
    tmp_path: Path,
) -> None:
    """``--mark-auto-removed`` appends to ``removed_auto_phrases``."""
    data_root = _seed_dept(tmp_path, professors=["prof_kim"])
    result = _runner().invoke(
        app,
        [
            "reuse",
            "baseline",
            "remove",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "auto-extracted greeting",
            "--mark-auto-removed",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, result.output

    from tube_scout.services.baseline_yaml_loader import load_baseline_overrides

    config = load_baseline_overrides(data_root / "nursing")
    assert (
        "auto-extracted greeting"
        in config.professors["prof_kim"].removed_auto_phrases
    )


# ---------------------------------------------------------------------------
# baseline list
# ---------------------------------------------------------------------------


def test_list_combines_auto_and_manual(tmp_path: Path) -> None:
    """``baseline list`` surfaces both auto-bootstrap and manual phrases."""
    data_root = _seed_dept(tmp_path, professors=["prof_kim"])
    runner = _runner()
    runner.invoke(
        app,
        [
            "reuse",
            "baseline",
            "add",
            "--department",
            "nursing",
            "--professor",
            "prof_kim",
            "--phrase",
            "manual entry",
            "--data-dir",
            str(data_root),
        ],
    )

    result = runner.invoke(
        app,
        [
            "reuse",
            "baseline",
            "list",
            "--department",
            "nursing",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "manual entry" in result.output
    assert "prof_kim" in result.output
