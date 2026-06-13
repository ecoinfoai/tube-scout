"""End-to-end retention-sweep test (spec 025 T017 RED, SC-2 / AS-1 / AS-3).

Seeds a department with:
- an expired (>90d) Tier-1 video,
- an expired (>365d) Tier-2 comparison (with a ``match_spans`` child),
- within-retention Tier-1 + Tier-2 rows,
- a 5y+ (>1825d) Tier-3 HTML report file,
- the deletion-audit CSV.

After a non-dry-run sweep: the expired Tier-1 video is gone, the expired
Tier-2 comparison + its ``match_spans`` child are gone, the within-
retention rows survive, the Tier-3 file STILL EXISTS (report-only,
FR-008), and a ``retention_sweep`` audit row is present. A second
(idempotent) run reports 0 deletions but still writes an audit row
(AS-3). A dry-run deletes nothing but audits with ``dry_run=true`` (AS-1).
"""

from __future__ import annotations

import csv
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tube_scout.models.config import RetentionConfig
from tube_scout.services import retention_sweep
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

_CHANNEL = "UC_test_channel"
_NOW = datetime(2026, 6, 1, tzinfo=UTC)
_THRESHOLDS = RetentionConfig()


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _build_dept_db(data_dir: Path, alias: str) -> Path:
    content_dir = data_dir / alias / "02_analyze" / "content"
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
            (_CHANNEL, alias, "synthetic", _iso(_NOW)),
        )
        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(db_path)
    migrate_to_v6(db_path)
    migrate_to_v7(db_path)
    migrate_to_v8(db_path)
    return db_path


def _seed_tier1(db_path: Path, video_id: str, ts: str) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO processing_status "
            "(video_id, channel_id, status, collected_at, fingerprinted_at, "
            "updated_at) VALUES (?,?,?,?,?,?)",
            (video_id, _CHANNEL, "collected", ts, ts, ts),
        )
        conn.execute(
            "INSERT INTO fingerprint_hashes "
            "(video_id, sha256_hash, full_text_length, created_at) "
            "VALUES (?,?,?,?)",
            (video_id, "deadbeef", 100, ts),
        )
        conn.execute(
            "INSERT INTO audio_fingerprint "
            "(video_id, fingerprint, duration, extracted_at) VALUES (?,?,?,?)",
            (video_id, b"\x00\x01", 600.0, ts),
        )
        conn.execute(
            "INSERT INTO quality_results (video_id, checked_at) VALUES (?,?)",
            (video_id, ts),
        )
        conn.commit()
    finally:
        conn.close()


def _seed_comparison(db_path: Path, source: str, target: str, ts: str) -> int:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        cur = conn.execute(
            "INSERT INTO comparison_results "
            "(source_video_id, target_video_id, video_a_id, video_b_id, "
            "review_status, created_at, evaluated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (source, target, source, target, "UNREVIEWED", ts, ts),
        )
        cmp_id = cur.lastrowid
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
    return cmp_id


def _count(db_path: Path, sql: str, params: tuple = ()) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def _retention_rows(state_dir: Path) -> list[dict]:
    audit_path = state_dir / "audit" / "deletion-audit.csv"
    if not audit_path.exists():
        return []
    with audit_path.open(newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r["stage"] == "retention_sweep"]


def _seed_full_dept(data_dir: Path) -> tuple[Path, int, int, Path]:
    """Build a dept with expired + retained rows and a 5y+ Tier-3 report."""
    db_path = _build_dept_db(data_dir, "alpha")
    old1 = _iso(_NOW - timedelta(days=200))   # > 90d Tier-1
    old2 = _iso(_NOW - timedelta(days=400))   # > 365d Tier-2
    recent = _iso(_NOW - timedelta(days=10))

    _seed_tier1(db_path, "vid_expired", old1)
    _seed_tier1(db_path, "vid_recent", recent)
    expired_cmp = _seed_comparison(db_path, "vid_a", "vid_b", old2)
    kept_cmp = _seed_comparison(db_path, "vid_c", "vid_d", recent)

    # Tier-3 report file, 5y+ old by mtime.
    report_dir = data_dir / "alpha" / "03_report"
    report_dir.mkdir(parents=True, exist_ok=True)
    report = report_dir / "summary_old.html"
    report.write_text("<html>old report</html>", encoding="utf-8")
    old_epoch = (_NOW - timedelta(days=2000)).timestamp()
    os.utime(report, (old_epoch, old_epoch))

    return db_path, expired_cmp, kept_cmp, report


def test_sweep_deletes_expired_keeps_tier3_and_audits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    db_path, expired_cmp, kept_cmp, report = _seed_full_dept(data_dir)

    counts = retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    # SC-2: expired Tier-1 video gone, recent survives.
    assert _count(
        db_path, "SELECT COUNT(*) FROM processing_status WHERE video_id=?",
        ("vid_expired",),
    ) == 0
    assert _count(
        db_path, "SELECT COUNT(*) FROM processing_status WHERE video_id=?",
        ("vid_recent",),
    ) == 1
    # Expired Tier-2 comparison + its match_spans child gone, recent kept.
    assert _count(
        db_path, "SELECT COUNT(*) FROM comparison_results WHERE id=?",
        (expired_cmp,),
    ) == 0
    assert _count(
        db_path, "SELECT COUNT(*) FROM match_spans WHERE comparison_id=?",
        (expired_cmp,),
    ) == 0
    assert _count(
        db_path, "SELECT COUNT(*) FROM comparison_results WHERE id=?",
        (kept_cmp,),
    ) == 1

    # Tier-3 report file STILL EXISTS (report-only, FR-008) but is counted.
    assert report.exists()
    assert counts["tier3_reported"] >= 1

    rows = _retention_rows(state_dir)
    assert len(rows) == 1
    assert rows[0]["dry_run"] == "false"
    assert rows[0]["reason"] == "retention_expiry"
    assert rows[0]["department"] == "alpha"
    assert rows[0]["operator"] == "op1"


def test_second_run_idempotent_nothing_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AS-3: a second run finds nothing left, still writes an audit row."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    _seed_full_dept(data_dir)

    retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )
    counts2 = retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    assert counts2["tier1_deleted"] == 0
    assert counts2["tier2_deleted"] == 0
    # Two audit rows total (one per run).
    assert len(_retention_rows(state_dir)) == 2


def test_dry_run_audits_but_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AS-1: dry-run → 0 deletions, audit row with dry_run=true."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    db_path, expired_cmp, _kept, report = _seed_full_dept(data_dir)

    counts = retention_sweep.run(
        "alpha", dry_run=True, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    assert counts["tier1_deleted"] >= 1
    assert counts["tier2_deleted"] == 1
    # Nothing actually deleted.
    assert _count(
        db_path, "SELECT COUNT(*) FROM processing_status WHERE video_id=?",
        ("vid_expired",),
    ) == 1
    assert _count(
        db_path, "SELECT COUNT(*) FROM comparison_results WHERE id=?",
        (expired_cmp,),
    ) == 1
    assert report.exists()

    rows = _retention_rows(state_dir)
    assert len(rows) == 1
    assert rows[0]["dry_run"] == "true"
