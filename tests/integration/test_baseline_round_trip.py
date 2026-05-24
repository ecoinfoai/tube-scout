"""Integration round-trip for ``reuse baseline add`` → loader (T044).

The contract requirement (FR-008) is that an operator's CLI-side
``baseline add`` translates directly into a value the analyze pipeline
sees via :func:`baseline_yaml_loader.load_baseline_overrides`. This
single-case integration test stitches the two ends together.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from typer.testing import CliRunner

from tube_scout.cli.main import app


def _runner() -> CliRunner:
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:
        return CliRunner()


def _seed_dept(tmp_path: Path) -> Path:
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

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO professor_pool ("
            "professor_id, display_name, created_at, created_by"
            ") VALUES (?,?,?,?)",
            ("prof_kim", "Prof Kim", "2026-05-24T00:00:00Z", "test"),
        )
        conn.commit()
    finally:
        conn.close()
    return data_root


def test_round_trip_add_then_loader_observes_phrase(tmp_path: Path) -> None:
    """``baseline add`` writes a phrase that the loader returns verbatim."""
    from tube_scout.services.baseline_yaml_loader import load_baseline_overrides

    data_root = _seed_dept(tmp_path)
    runner = _runner()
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
            "오늘 강의 시작합니다",
            "--data-dir",
            str(data_root),
        ],
    )
    assert result.exit_code == 0, result.output

    config = load_baseline_overrides(data_root / "nursing")
    assert "prof_kim" in config.professors
    assert (
        "오늘 강의 시작합니다"
        in config.professors["prof_kim"].additional_phrases
    )
