"""Contract tests for spec 024 FR-014 — HTML report top link (T032 RED).

Asserts that ``reuse_report.generate_report`` (the renderer Phase 3
extended in T028) emits a "메트릭 산출 방식 보기" link at the top of
the rendered ``index.html``:

  * PDF present → link points to ``docs/reuse-metrics-guide.pdf``.
  * PDF absent + Markdown present → link points to
    ``docs/reuse-metrics-guide.md``.

References:
    specs/024-reuse-enrichment-cleanup/spec.md FR-014 + User Story 2 AS1.
    specs/024-reuse-enrichment-cleanup/tasks.md T032 + T036.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tube_scout.services.reuse_report import generate_report
from tube_scout.storage.migrate import migrate_to_v5


_RUN_ID: str = "00000000-0000-4000-8000-000000000124"
_DEPT: str = "dept_metrics_guide_link"


def _seed_minimum_v5_db(db_path: Path) -> None:
    """Seed the minimum SQLite v5 surface the report renderer needs.

    Mirrors the seeding pattern from ``tests/unit/test_reuse_report.py``
    but trimmed to a single ``reuse_runs`` row + zero pairs (the link
    contract is independent of pair counts).
    """
    if db_path.exists():
        db_path.unlink()
    now = datetime.now(UTC).isoformat()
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
            CREATE TABLE channel_metadata (alias TEXT PRIMARY KEY);
            CREATE TABLE video_metadata (
                video_id    TEXT PRIMARY KEY,
                title       TEXT,
                ingested_at TEXT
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
        conn.execute(
            "INSERT INTO channel_metadata (alias) VALUES (?)", (_DEPT,)
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            INSERT INTO reuse_runs (
                run_id, department, mode, since_ts,
                cosine_threshold, fp_distance_threshold,
                started_at, ended_at, status, resumable,
                total_pairs_planned, total_pairs_completed,
                worker_exit_code
            ) VALUES (?, ?, 'full', NULL, 0.55, 50, ?, ?, 'success',
                     0, 0, 0, 0)
            """,
            (_RUN_ID, _DEPT, now, now),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def _seeded_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "content_reuse.db"
    _seed_minimum_v5_db(db_path)
    return db_path


def test_html_report_top_link_renders_when_pdf_exists(
    tmp_path: Path,
    _seeded_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When PDF exists, the rendered HTML MUST link to the PDF (FR-014)."""
    # Stage a fake docs/ tree with both PDF + Markdown present. The
    # renderer prefers the PDF (PDF wins when both exist).
    fake_root = tmp_path / "repo_root"
    docs_dir = fake_root / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "reuse-metrics-guide.pdf").write_bytes(b"%PDF-1.4 fake")
    (docs_dir / "reuse-metrics-guide.md").write_text("# 1. 개요\n", encoding="utf-8")

    # Pin the report renderer's repo-root probe to the fake tree so
    # filesystem detection lands on our stub.
    monkeypatch.chdir(fake_root)

    output_dir = tmp_path / "out"
    output_dir.mkdir()

    artifacts = generate_report(
        run_id=_RUN_ID,
        output_dir=output_dir,
        db_path=_seeded_db,
        top_n=10,
    )
    html = artifacts.index_html.read_text(encoding="utf-8")

    # FR-014 — link MUST be present and point to the PDF.
    assert "메트릭 산출 방식 보기" in html, (
        "Top-of-page link label '메트릭 산출 방식 보기' is missing"
    )
    assert "docs/reuse-metrics-guide.pdf" in html, (
        "PDF path must be referenced when PDF exists"
    )


def test_html_report_top_link_renders_when_only_markdown_exists(
    tmp_path: Path,
    _seeded_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When only Markdown exists, the link MUST fall back to Markdown."""
    fake_root = tmp_path / "repo_root_md_only"
    docs_dir = fake_root / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "reuse-metrics-guide.md").write_text("# 1. 개요\n", encoding="utf-8")
    # PDF intentionally absent.

    monkeypatch.chdir(fake_root)

    output_dir = tmp_path / "out_md_only"
    output_dir.mkdir()

    artifacts = generate_report(
        run_id=_RUN_ID,
        output_dir=output_dir,
        db_path=_seeded_db,
        top_n=10,
    )
    html = artifacts.index_html.read_text(encoding="utf-8")

    assert "메트릭 산출 방식 보기" in html, (
        "Top-of-page link label '메트릭 산출 방식 보기' is missing"
    )
    assert "docs/reuse-metrics-guide.md" in html, (
        "Markdown path must be referenced when only Markdown exists"
    )
    assert "reuse-metrics-guide.pdf" not in html, (
        "Must NOT reference PDF when it does not exist"
    )
