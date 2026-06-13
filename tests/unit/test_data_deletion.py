"""Unit tests for the shared deletion engine (spec 025 T009 RED).

Covers the Tier 1 / Tier 2 primitives that purge-video, purge-professor,
and retention-sweep all reuse: ``_discover_dbs``, ``_delete_tier1``,
``_delete_tier2`` (with and without review snapshot), the cross-DB
``reuse_review_status`` cleanup in ``admin.db``, and the atomic
``embeddings.parquet`` rewrite.

The test DB is built through the production migration chain
(``ContentDB`` + ``migrate_to_v2/v3/v4`` + ``migrate_to_v5/v6/v7/v8``)
so the schema matches what ``tube-scout reuse analyze`` produces — in
particular the ``match_spans`` table with the
``ON DELETE CASCADE`` foreign key onto ``comparison_results(id)`` and
the v6+ ``video_a_id`` / ``video_b_id`` / ``evaluated_at`` columns.
"""

from __future__ import annotations

import csv
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from tube_scout.services import data_deletion
from tube_scout.storage.content_db import (
    ContentDB,
    migrate_to_v2,
    migrate_to_v3,
    migrate_to_v4,
)
from tube_scout.storage.migrate import (
    migrate_to_v5,
    migrate_to_v6,
    migrate_to_v7,
    migrate_to_v8,
)
from tube_scout.web.repo import db as admin_db

_NOW = datetime.now(UTC).isoformat()
_CHANNEL = "UC_test_channel"


# ─── DB / fixture builders ───────────────────────────────────────────────


def _build_dept_db(content_dir: Path, alias: str) -> Path:
    """Create a production-shape ``content_reuse.db`` under ``content_dir``.

    Runs the full v2→v8 migration chain so the resulting DB carries the
    4 Tier 1 tables, the v6+ ``comparison_results`` columns, and the
    ``match_spans`` cascade FK.
    """
    content_dir.mkdir(parents=True, exist_ok=True)
    db_path = content_dir / "content_reuse.db"

    ContentDB(db_path).close()
    migrate_to_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO channel_metadata "
            "(channel_id, channel_alias, source, ingested_at) VALUES (?,?,?,?)",
            (_CHANNEL, alias, "synthetic", _NOW),
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(db_path)
    migrate_to_v6(db_path)
    migrate_to_v7(db_path)
    migrate_to_v8(db_path)
    return db_path


def _seed_tier1(db_path: Path, video_id: str) -> None:
    """Insert one row keyed on ``video_id`` into all 4 Tier 1 tables."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO processing_status "
            "(video_id, channel_id, status, collected_at, fingerprinted_at, "
            "updated_at) VALUES (?,?,?,?,?,?)",
            (video_id, _CHANNEL, "collected", _NOW, _NOW, _NOW),
        )
        conn.execute(
            "INSERT INTO fingerprint_hashes "
            "(video_id, sha256_hash, full_text_length, created_at) "
            "VALUES (?,?,?,?)",
            (video_id, "deadbeef", 100, _NOW),
        )
        conn.execute(
            "INSERT INTO audio_fingerprint "
            "(video_id, fingerprint, duration, extracted_at) VALUES (?,?,?,?)",
            (video_id, b"\x00\x01\x02\x03", 600.0, _NOW),
        )
        conn.execute(
            "INSERT INTO quality_results (video_id, checked_at) VALUES (?,?)",
            (video_id, _NOW),
        )
        conn.commit()
    finally:
        conn.close()


def _tier1_row_count(db_path: Path, video_id: str) -> int:
    """Total rows keyed on ``video_id`` across the 4 Tier 1 tables."""
    conn = sqlite3.connect(str(db_path))
    try:
        total = 0
        for table in (
            "processing_status",
            "fingerprint_hashes",
            "audio_fingerprint",
            "quality_results",
        ):
            total += conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE video_id=?", (video_id,)
            ).fetchone()[0]
        return total
    finally:
        conn.close()


def _write_parquet(path: Path, rows: list[tuple[str, int]]) -> None:
    """Write an embeddings parquet of ``(video_id, chunk_index)`` rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "video_id": [r[0] for r in rows],
            "chunk_index": [r[1] for r in rows],
            "department": ["dept"] * len(rows),
            "vector": [[0.1, 0.2]] * len(rows),
        },
        schema={
            "video_id": pl.Utf8,
            "chunk_index": pl.Int32,
            "department": pl.Utf8,
            "vector": pl.List(pl.Float64),
        },
    ).write_parquet(path)


def _seed_comparison_four_columns(db_path: Path, video_id: str) -> list[int]:
    """Insert 4 comparison_results rows — one matching on each id column.

    Returns the inserted row ids in seed order: source, target, a, b.
    The first row (source match) is marked CONFIRMED_DUPLICATE so the
    snapshot test has a non-UNREVIEWED row; the rest stay UNREVIEWED.
    Each row gets one ``match_spans`` child to prove the cascade.
    """
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    ids: list[int] = []
    try:
        specs = [
            # (source, target, a, b, review_status, reviewed_at, reviewed_by)
            (video_id, "other1", "x1", "y1", "CONFIRMED_DUPLICATE", _NOW, "op1"),
            ("other2", video_id, "x2", "y2", "UNREVIEWED", None, None),
            ("other3", "other4", video_id, "y3", "UNREVIEWED", None, None),
            ("other5", "other6", "x4", video_id, "UNREVIEWED", None, None),
        ]
        for src, tgt, a, b, status, r_at, r_by in specs:
            cur = conn.execute(
                "INSERT INTO comparison_results "
                "(source_video_id, target_video_id, video_a_id, video_b_id, "
                "review_status, reviewed_at, reviewed_by, created_at, "
                "evaluated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (src, tgt, a, b, status, r_at, r_by, _NOW, _NOW),
            )
            cmp_id = cur.lastrowid
            ids.append(cmp_id)
            conn.execute(
                "INSERT INTO match_spans "
                "(comparison_id, span_index, start_a_seconds, end_a_seconds, "
                "start_b_seconds, end_b_seconds, length_seconds) "
                "VALUES (?,?,?,?,?,?,?)",
                (cmp_id, 0, 0.0, 5.0, 0.0, 5.0, 5.0),
            )
        conn.commit()
    finally:
        conn.close()
    return ids


def _bootstrap_admin_db_with_pair(pair_id: str) -> None:
    """Create admin.db with a reuse_review_status row for ``pair_id``."""
    admin_db.bootstrap()
    conn = admin_db.connect()
    try:
        with conn:
            conn.execute(
                "INSERT INTO analysis_jobs "
                "(job_id, department_alias, professor_name, course_name, "
                "period_start, period_end, status, processed_count, "
                "total_count, started_at, created_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("job1", "dept", "prof", "course", "2026-01-01",
                 "2026-01-02", "completed", 0, 0, _NOW, "op"),
            )
            conn.execute(
                "INSERT INTO reuse_review_status "
                "(pair_id, job_id, status) VALUES (?,?,?)",
                (pair_id, "job1", "confirmed_duplicate"),
            )
    finally:
        conn.close()


def _admin_pair_count(pair_id: str) -> int:
    """Count reuse_review_status rows for ``pair_id`` in admin.db."""
    conn = admin_db.connect()
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM reuse_review_status WHERE pair_id=?",
            (pair_id,),
        ).fetchone()[0]
    finally:
        conn.close()


def _read_audit_rows(state_dir: Path) -> list[dict]:
    """Read all rows from the deletion-audit CSV under ``state_dir``."""
    audit_path = state_dir / "audit" / "deletion-audit.csv"
    if not audit_path.exists():
        return []
    with audit_path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ─── _discover_dbs ─────────────────────────────────────────────────────────


def test_discover_dbs_returns_only_existing(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _build_dept_db(data_dir / "alpha" / "02_analyze" / "content", "alpha")
    _build_dept_db(data_dir / "beta" / "02_analyze" / "content", "beta")
    # Third dept dir without a DB.
    (data_dir / "gamma" / "02_analyze" / "content").mkdir(parents=True)

    found = data_deletion._discover_dbs(data_dir)

    assert len(found) == 2
    names = sorted(p.parent.parent.parent.name for p in found)
    assert names == ["alpha", "beta"]
    assert all(p.exists() for p in found)


# ─── _rewrite_embeddings_parquet ─────────────────────────────────────────────


def test_rewrite_embeddings_parquet_removes_only_target(tmp_path: Path) -> None:
    path = tmp_path / "embeddings.parquet"
    _write_parquet(path, [("v1", 0), ("v1", 1), ("v2", 0)])

    removed = data_deletion._rewrite_embeddings_parquet(path, "v1")

    assert removed == 2
    remaining = pl.read_parquet(path)
    assert remaining["video_id"].to_list() == ["v2"]


def test_rewrite_embeddings_parquet_missing_file_is_noop(tmp_path: Path) -> None:
    assert data_deletion._rewrite_embeddings_parquet(
        tmp_path / "nope.parquet", "v1"
    ) == 0


# ─── _delete_tier1 ─────────────────────────────────────────────────────────


def test_delete_tier1_removes_rows_files_and_parquet_rows(
    tmp_path: Path,
) -> None:
    dept_dir = tmp_path / "data" / "alpha"
    content_dir = dept_dir / "02_analyze" / "content"
    db_path = _build_dept_db(content_dir, "alpha")
    video_id = "vid_target"
    _seed_tier1(db_path, video_id)

    # Transcript files across the three documented locations.
    analyze_tr = dept_dir / "02_analyze" / "transcripts"
    collect_tr = dept_dir / "01_collect" / "alpha" / "transcripts"
    collect_norm = dept_dir / "01_collect" / "alpha" / "transcripts_normalized"
    for d in (analyze_tr, collect_tr, collect_norm):
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{video_id}.json").write_text("[]", encoding="utf-8")

    parquet = dept_dir / "02_analyze" / "reuse" / "embeddings.parquet"
    _write_parquet(parquet, [(video_id, 0), (video_id, 1), ("vid_keep", 0)])

    assert _tier1_row_count(db_path, video_id) == 4

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        counts = data_deletion._delete_tier1(conn, video_id, dept_dir=dept_dir)
        conn.commit()
    finally:
        conn.close()

    assert _tier1_row_count(db_path, video_id) == 0
    assert not (analyze_tr / f"{video_id}.json").exists()
    assert not (collect_tr / f"{video_id}.json").exists()
    assert not (collect_norm / f"{video_id}.json").exists()

    remaining = pl.read_parquet(parquet)
    assert remaining["video_id"].to_list() == ["vid_keep"]

    assert counts["rows"] == 4
    assert counts["files"] == 3
    assert counts["parquet_rows"] == 2


def test_delete_tier1_idempotent(tmp_path: Path) -> None:
    dept_dir = tmp_path / "data" / "alpha"
    db_path = _build_dept_db(dept_dir / "02_analyze" / "content", "alpha")
    video_id = "vid_target"
    _seed_tier1(db_path, video_id)

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        data_deletion._delete_tier1(conn, video_id, dept_dir=dept_dir)
        conn.commit()
        again = data_deletion._delete_tier1(conn, video_id, dept_dir=dept_dir)
        conn.commit()
    finally:
        conn.close()

    assert again["rows"] == 0
    assert again["files"] == 0
    assert again["parquet_rows"] == 0


# ─── _delete_tier2 ─────────────────────────────────────────────────────────


def test_delete_tier2_four_col_match_cascade_and_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))

    db_path = _build_dept_db(
        tmp_path / "data" / "alpha" / "02_analyze" / "content", "alpha"
    )
    video_id = "vid_target"
    ids = _seed_comparison_four_columns(db_path, video_id)

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        counts = data_deletion._delete_tier2(
            conn,
            video_id,
            snapshot_decisions=True,
            operator="op1",
            reason="lifecycle",
            triggering_stage="purge_video",
            timestamp=_NOW,
        )
        conn.commit()
    finally:
        conn.close()

    # All 4 comparison rows gone (4-column match).
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM comparison_results"
        ).fetchone()[0] == 0
        # match_spans children gone via ON DELETE CASCADE.
        assert conn.execute(
            "SELECT COUNT(*) FROM match_spans"
        ).fetchone()[0] == 0
    finally:
        conn.close()

    assert counts["rows"] == 4

    # A review_snapshot row was written for the CONFIRMED_DUPLICATE pair.
    snaps = [
        r for r in _read_audit_rows(state_dir)
        if r["stage"] == "review_snapshot"
    ]
    assert len(snaps) == 1
    assert snaps[0]["pair_id"] == str(ids[0])
    assert snaps[0]["review_status"] == "CONFIRMED_DUPLICATE"
    assert snaps[0]["triggering_stage"] == "purge_video"
    assert snaps[0]["reason"] == "lifecycle"


def test_delete_tier2_erasure_writes_no_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))

    db_path = _build_dept_db(
        tmp_path / "data" / "alpha" / "02_analyze" / "content", "alpha"
    )
    video_id = "vid_target"
    _seed_comparison_four_columns(db_path, video_id)

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        data_deletion._delete_tier2(
            conn,
            video_id,
            snapshot_decisions=False,
            operator="op1",
            reason="erasure",
            triggering_stage="purge_video",
            timestamp=_NOW,
        )
        conn.commit()
    finally:
        conn.close()

    snaps = [
        r for r in _read_audit_rows(state_dir)
        if r["stage"] == "review_snapshot"
    ]
    assert snaps == []


def test_delete_tier2_cleans_admin_review_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))

    db_path = _build_dept_db(
        tmp_path / "data" / "alpha" / "02_analyze" / "content", "alpha"
    )
    video_id = "vid_target"
    ids = _seed_comparison_four_columns(db_path, video_id)

    # Bootstrap admin.db with a review-status row keyed on the first id.
    pair_id = str(ids[0])
    _bootstrap_admin_db_with_pair(pair_id)
    assert _admin_pair_count(pair_id) == 1

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        data_deletion._delete_tier2(
            conn,
            video_id,
            snapshot_decisions=True,
            operator="op1",
            reason="lifecycle",
            triggering_stage="purge_video",
            timestamp=_NOW,
        )
        conn.commit()
    finally:
        conn.close()

    assert _admin_pair_count(pair_id) == 0


def test_delete_tier2_admin_db_absent_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))

    db_path = _build_dept_db(
        tmp_path / "data" / "alpha" / "02_analyze" / "content", "alpha"
    )
    video_id = "vid_target"
    _seed_comparison_four_columns(db_path, video_id)

    # admin.db deliberately NOT created.
    assert not admin_db.db_path().exists()

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        counts = data_deletion._delete_tier2(
            conn,
            video_id,
            snapshot_decisions=True,
            operator="op1",
            reason="lifecycle",
            triggering_stage="purge_video",
            timestamp=_NOW,
        )
        conn.commit()
    finally:
        conn.close()

    assert counts["rows"] == 4
    # Must not have created admin.db as a side effect.
    assert not admin_db.db_path().exists()


def test_delete_tier2_admin_db_locked_is_best_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A locked/unopenable admin.db must not abort the tier2 deletion."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))

    db_path = _build_dept_db(
        tmp_path / "data" / "alpha" / "02_analyze" / "content", "alpha"
    )
    video_id = "vid_target"
    ids = _seed_comparison_four_columns(db_path, video_id)

    # admin.db EXISTS (so the is_file guard passes) but connect() raises
    # OperationalError to simulate the admin web UI holding a write lock.
    _bootstrap_admin_db_with_pair(str(ids[0]))
    assert admin_db.db_path().is_file()

    def _raise_locked(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(
        data_deletion.admin_db, "connect", _raise_locked
    )

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        counts = data_deletion._delete_tier2(
            conn,
            video_id,
            snapshot_decisions=True,
            operator="op1",
            reason="lifecycle",
            triggering_stage="purge_video",
            timestamp=_NOW,
        )
        conn.commit()
    finally:
        conn.close()

    # Authoritative comparison_results rows still deleted; admin cleanup
    # degraded gracefully to 0.
    assert counts["rows"] == 4
    assert counts["reviews_cleared"] == 0
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM comparison_results"
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_delete_tier2_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))

    db_path = _build_dept_db(
        tmp_path / "data" / "alpha" / "02_analyze" / "content", "alpha"
    )
    video_id = "vid_target"
    _seed_comparison_four_columns(db_path, video_id)

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        data_deletion._delete_tier2(
            conn, video_id, snapshot_decisions=False, operator="op1",
            reason="r", triggering_stage="purge_video", timestamp=_NOW,
        )
        conn.commit()
        again = data_deletion._delete_tier2(
            conn, video_id, snapshot_decisions=False, operator="op1",
            reason="r", triggering_stage="purge_video", timestamp=_NOW,
        )
        conn.commit()
    finally:
        conn.close()

    assert again["rows"] == 0


# ─── _scrub_reports_exports ──────────────────────────────────────────────


def test_scrub_reports_exports_token_boundary_content_match(
    tmp_path: Path,
) -> None:
    """Content match is token-bounded: an exact-id file is scrubbed but a
    file where the id is a substring of a LONGER id-like token is kept."""
    dept_dir = tmp_path / "data" / "alpha"
    report_dir = dept_dir / "03_report" / "alpha" / "content" / "v2"
    report_dir.mkdir(parents=True, exist_ok=True)
    video_id = "abc123XYZ"

    # Exact standalone occurrence in body → scrubbed.
    exact = report_dir / "report_exact.html"
    exact.write_text(f"<p>pair id {video_id} score 0.9</p>", encoding="utf-8")

    # video_id is a substring of a longer id-like token → NOT scrubbed.
    superstring = report_dir / "report_other.html"
    superstring.write_text(
        f"<p>unrelated id {video_id}EXTRA0 here</p>", encoding="utf-8"
    )

    removed = data_deletion._scrub_reports_exports(dept_dir, video_id)

    assert removed == 1
    assert not exact.exists()
    assert superstring.exists()


def test_scrub_reports_exports_filename_substring_match(tmp_path: Path) -> None:
    """Filename match stays a plain substring (filenames embed the id)."""
    dept_dir = tmp_path / "data" / "alpha"
    report_dir = dept_dir / "03_report" / "alpha" / "content" / "v2"
    report_dir.mkdir(parents=True, exist_ok=True)
    video_id = "abc123XYZ"

    named = report_dir / f"{video_id}.html"
    named.write_text("<p>no id in body</p>", encoding="utf-8")

    removed = data_deletion._scrub_reports_exports(dept_dir, video_id)

    assert removed == 1
    assert not named.exists()
