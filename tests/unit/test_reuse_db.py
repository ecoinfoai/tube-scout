"""Unit tests for `tube_scout.storage.reuse_db` (spec 019, T020 RED).

These tests pin the contract for the Python-side read helpers that
T021 will implement on top of the SQLite v5 schema produced by T012/T014.
Five helpers are exercised:

* :func:`open_readonly` — connect with the ``file:<path>?mode=ro`` URI
  so the orchestrator cannot accidentally write through this handle
  (sqlite-schema.md §4.2).
* :func:`find_existing_run` — idempotent guard SELECT scoped by
  ``(department, mode, since_ts, cosine_threshold, fp_distance_threshold)``
  per sqlite-schema.md §5.1.
* :func:`fetch_top_n` — Top-N JOIN with ``video_metadata`` per
  sqlite-schema.md §5.6, ordered ``confidence`` (high < medium < low)
  then ``tier2_evidence_score DESC``.
* :func:`fetch_checkpoint` — resume-point reader for ``reuse_checkpoints``.
* :func:`list_new_videos` — incremental-mode helper that returns videos
  whose ``video_metadata.ingested_at >= since_ts``.

The import target ``tube_scout.storage.reuse_db`` does not yet exist;
the expected RED signal is :class:`ModuleNotFoundError` at collection
time. T021 will introduce the implementation and turn this file GREEN.

References:
    specs/019-reuse-rust-worker/contracts/sqlite-schema.md §4.2, §5.1, §5.6.
    specs/019-reuse-rust-worker/data-model.md §"Reuse Run",
    §"Comparison Result", §"Reuse Checkpoint".
    specs/019-reuse-rust-worker/spec.md FR-011, FR-023 (threshold-scoped
    idempotent guard).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tube_scout.storage.migrate import migrate_to_v5
from tube_scout.storage.reuse_db import (
    fetch_checkpoint,
    fetch_top_n,
    find_existing_run,
    list_new_videos,
    open_readonly,
)

# ---------------------------------------------------------------------------
# Schema seeding helpers
# ---------------------------------------------------------------------------


def _seed_v4(db_path: Path) -> None:
    """Create a minimal v4 schema accepted by :func:`migrate_to_v5`.

    The schema is intentionally a small subset of spec 013's v4 — just
    enough surface for the v5 boundary check plus the columns the T020
    tests assert on (``video_metadata.title`` and
    ``video_metadata.ingested_at``).
    """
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

            CREATE TABLE channel_metadata (
                alias TEXT PRIMARY KEY
            );

            CREATE TABLE video_metadata (
                video_id     TEXT PRIMARY KEY,
                title        TEXT,
                ingested_at  TEXT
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
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def v5_db(tmp_path: Path) -> Path:
    """Provide a freshly migrated v5 SQLite file for each test."""
    db = tmp_path / "reuse.db"
    _seed_v4(db)
    migrate_to_v5(db)
    return db


def _insert_reuse_run(
    db_path: Path,
    *,
    run_id: str,
    department: str = "간호학과",
    mode: str = "full",
    since_ts: str | None = None,
    cosine_threshold: float = 0.55,
    fp_distance_threshold: int = 50,
    started_at: str = "2026-05-18T09:00:00",
    status: str = "running",
    resumable: int = 0,
) -> None:
    """Insert one ``reuse_runs`` row with the supplied fields."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO reuse_runs ("
            "run_id, department, mode, since_ts, cosine_threshold, "
            "fp_distance_threshold, started_at, status, resumable, "
            "total_pairs_planned, total_pairs_completed, "
            "excluded_videos_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0)",
            (
                run_id,
                department,
                mode,
                since_ts,
                cosine_threshold,
                fp_distance_threshold,
                started_at,
                status,
                resumable,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_video(
    db_path: Path,
    *,
    video_id: str,
    title: str | None = None,
    ingested_at: str | None = None,
) -> None:
    """Insert one ``video_metadata`` row (test-only minimal columns)."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO video_metadata (video_id, title, ingested_at) "
            "VALUES (?, ?, ?)",
            (video_id, title, ingested_at),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_comparison(
    db_path: Path,
    *,
    run_id: str,
    video_a_id: str,
    video_b_id: str,
    tier1_cosine_score: float | None = None,
    tier1_fp_hamming: int | None = None,
    tier2_evidence_score: float | None = None,
    confidence: str | None = None,
    span_info_json: str | None = None,
) -> None:
    """Insert one ``comparison_results`` row scoped to ``run_id``."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO comparison_results ("
            "video_a_id, video_b_id, run_id, tier1_cosine_score, "
            "tier1_fp_hamming, tier2_evidence_score, confidence, "
            "span_info_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                video_a_id,
                video_b_id,
                run_id,
                tier1_cosine_score,
                tier1_fp_hamming,
                tier2_evidence_score,
                confidence,
                span_info_json,
            ),
        )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# open_readonly
# ---------------------------------------------------------------------------


def test_open_readonly_rejects_writes(v5_db: Path) -> None:
    """A read-only connection raises on INSERT (sqlite-schema.md §4.2)."""
    conn = open_readonly(v5_db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO reuse_runs ("
                "run_id, department, mode, cosine_threshold, "
                "fp_distance_threshold, started_at, status, resumable) "
                "VALUES ('x', 'd', 'full', 0.5, 10, '2026-05-18', "
                "'running', 0)"
            )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# find_existing_run
# ---------------------------------------------------------------------------


def test_find_existing_run_returns_none_when_no_match(v5_db: Path) -> None:
    """Empty ``reuse_runs`` returns ``None`` for any guard query."""
    conn = open_readonly(v5_db)
    try:
        result = find_existing_run(
            conn,
            department="간호학과",
            mode="full",
            since_ts=None,
            cosine_threshold=0.55,
            fp_distance_threshold=50,
        )
    finally:
        conn.close()
    assert result is None


def test_find_existing_run_matches_on_full_key(v5_db: Path) -> None:
    """A row matching all 5 guard keys is returned."""
    _insert_reuse_run(
        v5_db,
        run_id="11111111-1111-4111-8111-111111111111",
        department="간호학과",
        mode="full",
        since_ts=None,
        cosine_threshold=0.55,
        fp_distance_threshold=50,
        status="success",
    )

    conn = open_readonly(v5_db)
    try:
        result = find_existing_run(
            conn,
            department="간호학과",
            mode="full",
            since_ts=None,
            cosine_threshold=0.55,
            fp_distance_threshold=50,
        )
    finally:
        conn.close()

    assert result is not None
    assert result.run_id == "11111111-1111-4111-8111-111111111111"
    assert result.status == "success"


def test_find_existing_run_partitioned_by_threshold(v5_db: Path) -> None:
    """Different ``cosine_threshold`` does not match (FR-011 / FR-023)."""
    _insert_reuse_run(
        v5_db,
        run_id="11111111-1111-4111-8111-111111111111",
        cosine_threshold=0.55,
        status="success",
    )

    conn = open_readonly(v5_db)
    try:
        # Same dept/mode/since but bumped cosine threshold — must miss.
        result = find_existing_run(
            conn,
            department="간호학과",
            mode="full",
            since_ts=None,
            cosine_threshold=0.70,
            fp_distance_threshold=50,
        )
    finally:
        conn.close()
    assert result is None


def test_find_existing_run_returns_latest_when_multiple_match(
    v5_db: Path,
) -> None:
    """When multiple rows match the guard key, the latest ``started_at`` wins."""
    _insert_reuse_run(
        v5_db,
        run_id="11111111-1111-4111-8111-111111111111",
        started_at="2026-05-01T09:00:00",
        status="success",
    )
    _insert_reuse_run(
        v5_db,
        run_id="22222222-2222-4222-8222-222222222222",
        started_at="2026-05-18T09:00:00",
        status="running",
    )

    conn = open_readonly(v5_db)
    try:
        result = find_existing_run(
            conn,
            department="간호학과",
            mode="full",
            since_ts=None,
            cosine_threshold=0.55,
            fp_distance_threshold=50,
        )
    finally:
        conn.close()

    assert result is not None
    assert result.run_id == "22222222-2222-4222-8222-222222222222"
    assert result.status == "running"


# ---------------------------------------------------------------------------
# fetch_top_n
# ---------------------------------------------------------------------------


def test_fetch_top_n_orders_by_confidence_then_evidence(v5_db: Path) -> None:
    """Order: ``high < medium < low``, then ``tier2_evidence_score DESC``."""
    run_id = "11111111-1111-4111-8111-111111111111"
    _insert_reuse_run(v5_db, run_id=run_id, status="success")

    _insert_video(v5_db, video_id="aaa001", title="A")
    _insert_video(v5_db, video_id="bbb002", title="B")
    _insert_video(v5_db, video_id="ccc003", title="C")
    _insert_video(v5_db, video_id="ddd004", title="D")
    _insert_video(v5_db, video_id="eee005", title="E")
    _insert_video(v5_db, video_id="fff006", title="F")

    # Low confidence (should come last).
    _insert_comparison(
        v5_db,
        run_id=run_id,
        video_a_id="aaa001",
        video_b_id="bbb002",
        tier2_evidence_score=0.99,
        confidence="low",
    )
    # Medium confidence, mid evidence (should come middle).
    _insert_comparison(
        v5_db,
        run_id=run_id,
        video_a_id="ccc003",
        video_b_id="ddd004",
        tier2_evidence_score=0.70,
        confidence="medium",
    )
    # High confidence with two rows — tier2 0.50 vs 0.90; 0.90 first.
    _insert_comparison(
        v5_db,
        run_id=run_id,
        video_a_id="aaa001",
        video_b_id="eee005",
        tier2_evidence_score=0.50,
        confidence="high",
    )
    _insert_comparison(
        v5_db,
        run_id=run_id,
        video_a_id="bbb002",
        video_b_id="fff006",
        tier2_evidence_score=0.90,
        confidence="high",
    )

    conn = open_readonly(v5_db)
    try:
        rows = fetch_top_n(conn, run_id=run_id, n=10)
    finally:
        conn.close()

    confidences = [r.confidence for r in rows]
    assert confidences == ["high", "high", "medium", "low"]
    # Within "high": tier2 0.90 ahead of 0.50.
    assert rows[0].tier2_evidence_score == 0.90
    assert rows[1].tier2_evidence_score == 0.50


def test_fetch_top_n_limit_respected(v5_db: Path) -> None:
    """``n=2`` caps the result at 2 rows even if 5 candidates exist."""
    run_id = "11111111-1111-4111-8111-111111111111"
    _insert_reuse_run(v5_db, run_id=run_id, status="success")
    for idx in range(5):
        a = f"vidA{idx:03d}"
        b = f"vidB{idx:03d}"
        _insert_video(v5_db, video_id=a, title=f"A{idx}")
        _insert_video(v5_db, video_id=b, title=f"B{idx}")
        _insert_comparison(
            v5_db,
            run_id=run_id,
            video_a_id=a,
            video_b_id=b,
            tier2_evidence_score=0.80,
            confidence="medium",
        )

    conn = open_readonly(v5_db)
    try:
        rows = fetch_top_n(conn, run_id=run_id, n=2)
    finally:
        conn.close()
    assert len(rows) == 2


def test_fetch_top_n_joins_video_metadata_titles(v5_db: Path) -> None:
    """Joined ``title_a`` and ``title_b`` come from ``video_metadata``."""
    run_id = "11111111-1111-4111-8111-111111111111"
    _insert_reuse_run(v5_db, run_id=run_id, status="success")
    _insert_video(v5_db, video_id="aaa001", title="Lecture 3-1")
    _insert_video(v5_db, video_id="bbb002", title="Lecture 3-2")
    _insert_comparison(
        v5_db,
        run_id=run_id,
        video_a_id="aaa001",
        video_b_id="bbb002",
        tier1_cosine_score=0.81,
        tier1_fp_hamming=14,
        tier2_evidence_score=0.83,
        confidence="high",
    )

    conn = open_readonly(v5_db)
    try:
        rows = fetch_top_n(conn, run_id=run_id, n=5)
    finally:
        conn.close()

    assert len(rows) == 1
    assert rows[0].video_a_id == "aaa001"
    assert rows[0].title_a == "Lecture 3-1"
    assert rows[0].video_b_id == "bbb002"
    assert rows[0].title_b == "Lecture 3-2"


# ---------------------------------------------------------------------------
# fetch_checkpoint
# ---------------------------------------------------------------------------


def test_fetch_checkpoint_returns_idx_and_ts(v5_db: Path) -> None:
    """Seeded checkpoint returns the ``(idx, ts)`` tuple."""
    run_id = "11111111-1111-4111-8111-111111111111"
    _insert_reuse_run(v5_db, run_id=run_id, status="partial", resumable=1)
    conn = sqlite3.connect(str(v5_db))
    try:
        conn.execute(
            "INSERT INTO reuse_checkpoints "
            "(run_id, last_completed_pair_idx, last_committed_at) "
            "VALUES (?, ?, ?)",
            (run_id, 4096, "2026-05-18T09:30:00"),
        )
        conn.commit()
    finally:
        conn.close()

    conn = open_readonly(v5_db)
    try:
        result = fetch_checkpoint(conn, run_id=run_id)
    finally:
        conn.close()
    assert result == (4096, "2026-05-18T09:30:00")


def test_fetch_checkpoint_returns_none_when_absent(v5_db: Path) -> None:
    """No checkpoint row → ``None``."""
    run_id = "11111111-1111-4111-8111-111111111111"
    _insert_reuse_run(v5_db, run_id=run_id, status="success")

    conn = open_readonly(v5_db)
    try:
        result = fetch_checkpoint(conn, run_id=run_id)
    finally:
        conn.close()
    assert result is None


# ---------------------------------------------------------------------------
# list_new_videos
# ---------------------------------------------------------------------------


def test_list_new_videos_filters_by_ingested_at(v5_db: Path) -> None:
    """Only videos with ``ingested_at >= since_ts`` are returned."""
    _insert_video(
        v5_db, video_id="old001", title="old", ingested_at="2026-04-01T00:00:00"
    )
    _insert_video(
        v5_db, video_id="mid002", title="mid", ingested_at="2026-05-01T00:00:00"
    )
    _insert_video(
        v5_db,
        video_id="new003",
        title="new",
        ingested_at="2026-05-15T00:00:00",
    )

    conn = open_readonly(v5_db)
    try:
        new_ids = list_new_videos(
            conn, department="간호학과", since_ts="2026-05-01T00:00:00"
        )
    finally:
        conn.close()

    assert "old001" not in new_ids
    assert set(new_ids) >= {"mid002", "new003"}


def test_list_new_videos_returns_empty_when_no_videos_after_since(
    v5_db: Path,
) -> None:
    """All videos older than cutoff → empty result (no incremental work)."""
    _insert_video(
        v5_db, video_id="old001", title="old1", ingested_at="2026-03-01T00:00:00"
    )
    _insert_video(
        v5_db, video_id="old002", title="old2", ingested_at="2026-03-15T00:00:00"
    )
    _insert_video(
        v5_db, video_id="old003", title="old3", ingested_at="2026-04-01T00:00:00"
    )

    conn = open_readonly(v5_db)
    try:
        new_ids = list_new_videos(
            conn, department="간호학과", since_ts="2026-05-01T00:00:00"
        )
    finally:
        conn.close()
    assert new_ids == []


def test_list_new_videos_returns_lex_sorted(v5_db: Path) -> None:
    """Result is sorted lexicographically regardless of insertion order."""
    # Insert in deliberately scrambled order — the ORDER BY must enforce
    # lex order so the worker's pair iteration stays deterministic.
    _insert_video(
        v5_db, video_id="zzz", title="z", ingested_at="2026-05-15T00:00:00"
    )
    _insert_video(
        v5_db, video_id="aaa", title="a", ingested_at="2026-05-16T00:00:00"
    )
    _insert_video(
        v5_db, video_id="mmm", title="m", ingested_at="2026-05-17T00:00:00"
    )
    _insert_video(
        v5_db, video_id="bbb", title="b", ingested_at="2026-05-18T00:00:00"
    )

    conn = open_readonly(v5_db)
    try:
        new_ids = list_new_videos(
            conn, department="간호학과", since_ts="2026-05-01T00:00:00"
        )
    finally:
        conn.close()
    assert new_ids == ["aaa", "bbb", "mmm", "zzz"]


def test_list_new_videos_inclusive_boundary(v5_db: Path) -> None:
    """A video at exactly ``since_ts`` is included (``>=``, not ``>``)."""
    _insert_video(
        v5_db,
        video_id="boundary",
        title="boundary",
        ingested_at="2026-05-01T00:00:00",
    )
    _insert_video(
        v5_db,
        video_id="before",
        title="before",
        ingested_at="2026-04-30T23:59:59",
    )

    conn = open_readonly(v5_db)
    try:
        new_ids = list_new_videos(
            conn, department="간호학과", since_ts="2026-05-01T00:00:00"
        )
    finally:
        conn.close()
    assert new_ids == ["boundary"]


def test_list_new_videos_raises_on_malformed_since_ts(v5_db: Path) -> None:
    """Malformed ``since_ts`` fails fast at the boundary (§3.2.1)."""
    conn = open_readonly(v5_db)
    try:
        with pytest.raises(ValueError, match="Invalid ISO-8601 since timestamp"):
            list_new_videos(conn, department="간호학과", since_ts="not a date")
    finally:
        conn.close()
