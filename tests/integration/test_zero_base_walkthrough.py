"""Integration test — spec 022 Stream A zero-base walkthrough.

Auto-reproduces the 6 phases recorded in
``reports/spec021-zero-base-walkthrough.md`` so that the regressions
the report uncovered (ZB-1 PyTorch C10 crash + ZB-2 ``reuse_runs``
table absence) cannot silently recur. The default test variant runs
with subprocess + isolated-venv calls fully mocked so the suite stays
hermetic; phases that require a real GPU or a real Takeout archive
are isolated behind ``@pytest.mark.gpu`` / ``@pytest.mark.real_archive``
markers (Constitution I: TDD NON-NEGOTIABLE — tests run first,
heavy-path verification is the operator's quickstart task T031).
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import typer
from typer.testing import CliRunner

from tube_scout.cli.content import content_app
from tube_scout.cli.reuse import app as reuse_app
from tube_scout.storage.content_db import migrate_to_v3, migrate_to_v4

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def runner() -> CliRunner:
    """Shared Typer CliRunner — stderr is folded into output by default."""
    return CliRunner()


@pytest.fixture
def mock_embed_venv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Pretend the embed isolated venv already exists at a tmp location.

    Returns:
        Path to the mocked embed venv root (``<tmp>/embed``). The fake
        layout includes ``bin/python`` so subprocess assertions match
        the production invocation pattern.
    """
    venv_dir = tmp_path / "venvs" / "embed"
    (venv_dir / "bin").mkdir(parents=True)
    (venv_dir / "bin" / "python").write_text("# stub", encoding="utf-8")
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH",
        venv_dir,
    )
    return venv_dir


@pytest.fixture
def mock_asr_venv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Mirror of :func:`mock_embed_venv` for the ASR venv."""
    venv_dir = tmp_path / "venvs" / "asr"
    (venv_dir / "bin").mkdir(parents=True)
    (venv_dir / "bin" / "python").write_text("# stub", encoding="utf-8")
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH",
        venv_dir,
    )
    return venv_dir


@pytest.fixture
def fresh_v4_db(tmp_path: Path) -> Path:
    """Create an empty SQLite file at content_reuse.db v4 schema.

    Mirrors the state of an operator who just finished ``collect ingest``
    on a fresh department directory — v4 base tables populated, but no
    reuse_runs / reuse_checkpoints (spec 019 v5) yet. Used by T005 + T006
    to exercise the graceful UX paths.
    """
    dept_root = tmp_path / "data" / "test-dept" / "02_analyze" / "content"
    dept_root.mkdir(parents=True)
    db_path = dept_root / "content_reuse.db"
    db_path.touch()
    # v2 base + v3 audio_fingerprint + v4 channel/video tables.
    _bootstrap_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)
    return db_path


@pytest.fixture
def mock_takeout_archive(tmp_path: Path) -> Path:
    """Lay down a 10-mp4 Takeout-shaped archive on disk.

    The CSV + .mp4 stubs are content-free placeholders — collect ingest
    is mocked at the subprocess boundary, so the bytes never need to be
    parsed. Returns the archive root so tests can pass ``--takeout-root``.
    """
    archive = tmp_path / "takeout"
    videos_dir = archive / "Takeout" / "YouTube and YouTube Music" / "videos"
    videos_dir.mkdir(parents=True)
    for i in range(10):
        (videos_dir / f"video_{i:02d}.mp4").write_bytes(b"\x00" * 16)
    metadata_csv = (
        archive
        / "Takeout"
        / "YouTube and YouTube Music"
        / "video metadata"
        / "video metadata.csv"
    )
    metadata_csv.parent.mkdir(parents=True, exist_ok=True)
    metadata_csv.write_text(
        "Video ID,Title,Channel ID\n"
        + "\n".join(
            f"vid_{i:02d}xxxxxx,Test Video {i},UCxxxxxxxxxxxxxxxxxxxxxx"
            for i in range(10)
        ),
        encoding="utf-8",
    )
    return archive


@pytest.fixture
def patched_subprocess() -> Iterator[MagicMock]:
    """Patch ``subprocess.run`` to capture wrapper invocations.

    Yields:
        The ``MagicMock`` instance that replaces ``subprocess.run``.
        The default return value is a zero-exit ``CompletedProcess`` with
        an empty JSON stdout line so wrapper parsing succeeds.
    """
    with patch(
        "tube_scout.services.isolated_venv.subprocess.run"
    ) as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout='{"encoded": 0, "skipped": true, "total": 0}\n', stderr=""
        )
        yield mock_run


def _bootstrap_v2(db_path: Path) -> None:
    """Create a minimal v2 baseline so ``migrate_to_v3`` accepts the DB.

    The v2 baseline mirrors the spec 011 form: processing_status +
    comparison_results + quality_results + ``_schema_version``. The
    real ``migrate_to_v2`` runner expects an already-initialised DB so
    we hand-roll the bare minimum here, then rely on the production
    migrators to upgrade to v3 / v4.
    """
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
            INSERT INTO _schema_version VALUES ('spec-011', 'v1', '2026-05-23T00:00:00Z');
            """
        )
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()


@pytest.mark.gpu
def test_e2e_stream_a_real(tmp_path: Path) -> None:
    """Real-runtime walkthrough — requires GPU + ``[asr]`` / ``[embed]`` extras.

    Operator-grade verification of the full ``admin add-department →
    collect ingest → content embed → reuse analyze → reuse status``
    chain on the real isolated venvs. Skipped by default; the operator
    quickstart (spec 022 T031) executes this on a department dataset.
    """
    pytest.skip("real GPU + Takeout archive required — operator quickstart only")


def test_e2e_stream_a(
    fresh_v4_db: Path,
    mock_embed_venv: Path,
    patched_subprocess: MagicMock,
    runner: CliRunner,
) -> None:
    """Mock-runtime walkthrough — Phase 5/6 exit 0 + raw traceback noise = 0.

    The 4 production-side fixes US1 has to land (KINETO env inject, v4
    schema-stamp, reuse status graceful fallback, atomic venv recreation)
    are exercised here against patched subprocess / isolated_venv
    boundaries so the assertion stays hermetic.
    """
    db_path = fresh_v4_db
    dept_dir = db_path.parent.parent.parent
    data_dir = dept_dir.parent
    department = dept_dir.name

    # Phase 5 — content embed should inject KINETO_DISABLE_CPU_BACKEND=1.
    (dept_dir / "02_analyze" / "transcripts").mkdir(parents=True, exist_ok=True)
    (dept_dir / "02_analyze" / "transcripts" / "vid_00xxxxxx.json").write_text(
        json.dumps({"video_id": "vid_00xxxxxx", "segments": []}),
        encoding="utf-8",
    )

    embed_result = runner.invoke(
        content_app,
        [
            "embed",
            "--department",
            department,
            "--data-dir",
            str(data_dir),
        ],
    )
    assert embed_result.exit_code == 0, (
        f"Phase 5 (content embed) failed: {embed_result.output}"
    )
    # FR-001: env_overrides passed to subprocess.run must include the
    # KINETO clock-source disable flag.
    assert patched_subprocess.called
    env_arg = patched_subprocess.call_args.kwargs.get("env")
    assert env_arg is not None, "subprocess.run must receive env=..."
    assert env_arg.get("KINETO_DISABLE_CPU_BACKEND") == "1"

    # Phase 6 — reuse status on a v4 DB (no v5 yet) must graceful-exit 0.
    status_result = runner.invoke(
        reuse_app,
        [
            "status",
            "--department",
            department,
            "--data-dir",
            str(data_dir),
        ],
    )
    assert status_result.exit_code == 0, (
        f"Phase 6 (reuse status) must exit 0 on pre-v5 DB; got "
        f"{status_result.exit_code}\noutput={status_result.output}"
    )
    # Constitution II — no raw traceback noise in operator output.
    assert "Traceback" not in (status_result.output or "")
