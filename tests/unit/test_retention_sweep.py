"""Unit tests for the retention-sweep service (spec 025 T016 RED).

Pins the expiry semantics of ``retention_sweep.run``:

- **Tier 1 — video-level action, row-level judgment.** A video is expired
  only when the MAX of its 4 Tier-1 timestamps is past the Tier-1 cutoff.
  A video with any recent Tier-1 activity is RETAINED (never over-deleted).
- **Tier 2 — row-level by comparison id.** Expired comparison rows are
  ``COALESCE(evaluated_at, created_at) < cutoff_tier2``; a single video may
  have both expired and non-expired comparisons and only the expired row is
  removed. Non-UNREVIEWED expired rows are snapshotted before deletion.
- **dry_run** deletes nothing but still computes candidate counts.

The DB is built through the production migration chain so the schema
matches ``tube-scout reuse analyze`` output (4 Tier-1 tables + the v6+
``comparison_results`` columns + ``match_spans`` cascade).
"""

from __future__ import annotations

import csv
import json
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


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _build_dept_db(data_dir: Path, alias: str) -> Path:
    """Create a production-shape ``content_reuse.db`` under ``data_dir``."""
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


def _seed_tier1(
    db_path: Path,
    video_id: str,
    *,
    collected_at: str,
    fingerprinted_at: str,
    fp_created_at: str,
    audio_extracted_at: str,
    quality_checked_at: str,
) -> None:
    """Seed one row per Tier-1 table with explicit per-table timestamps."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO processing_status "
            "(video_id, channel_id, status, collected_at, fingerprinted_at, "
            "updated_at) VALUES (?,?,?,?,?,?)",
            (video_id, _CHANNEL, "collected", collected_at, fingerprinted_at,
             fingerprinted_at),
        )
        conn.execute(
            "INSERT INTO fingerprint_hashes "
            "(video_id, sha256_hash, full_text_length, created_at) "
            "VALUES (?,?,?,?)",
            (video_id, "deadbeef", 100, fp_created_at),
        )
        conn.execute(
            "INSERT INTO audio_fingerprint "
            "(video_id, fingerprint, duration, extracted_at) VALUES (?,?,?,?)",
            (video_id, b"\x00\x01", 600.0, audio_extracted_at),
        )
        conn.execute(
            "INSERT INTO quality_results (video_id, checked_at) VALUES (?,?)",
            (video_id, quality_checked_at),
        )
        conn.commit()
    finally:
        conn.close()


def _tier1_total(db_path: Path, video_id: str) -> int:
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


def _seed_comparison(
    db_path: Path,
    *,
    source: str,
    target: str,
    evaluated_at: str | None,
    created_at: str,
    review_status: str = "UNREVIEWED",
) -> int:
    """Insert one comparison_results row + a match_spans child; return id."""
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        cur = conn.execute(
            "INSERT INTO comparison_results "
            "(source_video_id, target_video_id, video_a_id, video_b_id, "
            "review_status, reviewed_at, reviewed_by, created_at, "
            "evaluated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (source, target, source, target, review_status,
             created_at if review_status != "UNREVIEWED" else None,
             "op1" if review_status != "UNREVIEWED" else None,
             created_at, evaluated_at),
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


def _comparison_ids(db_path: Path) -> list[int]:
    conn = sqlite3.connect(str(db_path))
    try:
        return [
            r[0]
            for r in conn.execute(
                "SELECT id FROM comparison_results ORDER BY id"
            ).fetchall()
        ]
    finally:
        conn.close()


def _read_audit_rows(state_dir: Path) -> list[dict]:
    audit_path = state_dir / "audit" / "deletion-audit.csv"
    if not audit_path.exists():
        return []
    with audit_path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


_THRESHOLDS = RetentionConfig()  # 90 / 365 / 1825


# ─── Tier 1 video-level expiry (max-ts rule) ───────────────────────────────


def test_tier1_all_old_video_is_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path / "state"))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    old = _iso(_NOW - timedelta(days=200))
    _seed_tier1(
        db_path, "vid_old",
        collected_at=old, fingerprinted_at=old, fp_created_at=old,
        audio_extracted_at=old, quality_checked_at=old,
    )

    counts = retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    assert _tier1_total(db_path, "vid_old") == 0
    assert counts["tier1_deleted"] >= 1


def test_tier1_mixed_recent_ts_is_retained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A video with ANY recent Tier-1 ts (so MAX >= cutoff) is NOT deleted."""
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path / "state"))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    old = _iso(_NOW - timedelta(days=200))
    recent = _iso(_NOW - timedelta(days=10))  # within Tier-1 90d window
    _seed_tier1(
        db_path, "vid_mixed",
        collected_at=old, fingerprinted_at=old, fp_created_at=old,
        audio_extracted_at=recent,  # one recent ts → MAX is recent
        quality_checked_at=old,
    )

    counts = retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    assert _tier1_total(db_path, "vid_mixed") == 4
    assert counts["tier1_deleted"] == 0


def test_tier1_null_processing_uses_collected_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """processing_status uses COALESCE(fingerprinted_at, collected_at)."""
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path / "state"))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    old = _iso(_NOW - timedelta(days=200))
    conn = sqlite3.connect(str(db_path))
    try:
        # fingerprinted_at NULL → collected_at (old) is the marker.
        conn.execute(
            "INSERT INTO processing_status "
            "(video_id, channel_id, status, collected_at, fingerprinted_at, "
            "updated_at) VALUES (?,?,?,?,?,?)",
            ("vid_np", _CHANNEL, "collected", old, None, old),
        )
        conn.execute(
            "INSERT INTO fingerprint_hashes "
            "(video_id, sha256_hash, full_text_length, created_at) "
            "VALUES (?,?,?,?)",
            ("vid_np", "x", 1, old),
        )
        conn.execute(
            "INSERT INTO audio_fingerprint "
            "(video_id, fingerprint, duration, extracted_at) VALUES (?,?,?,?)",
            ("vid_np", b"\x00", 1.0, old),
        )
        conn.execute(
            "INSERT INTO quality_results (video_id, checked_at) VALUES (?,?)",
            ("vid_np", old),
        )
        conn.commit()
    finally:
        conn.close()

    retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )
    assert _tier1_total(db_path, "vid_np") == 0


# ─── Tier 2 row-level expiry by comparison id ──────────────────────────────


def test_tier2_only_expired_comparison_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A video with both expired + non-expired comparisons: only old gone."""
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path / "state"))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    old = _iso(_NOW - timedelta(days=400))   # > 365d
    recent = _iso(_NOW - timedelta(days=30))  # within Tier-2 window
    expired_id = _seed_comparison(
        db_path, source="vid_a", target="vid_b",
        evaluated_at=old, created_at=old,
    )
    kept_id = _seed_comparison(
        db_path, source="vid_a", target="vid_c",
        evaluated_at=recent, created_at=recent,
    )

    counts = retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    surviving = _comparison_ids(db_path)
    assert expired_id not in surviving
    assert kept_id in surviving
    assert counts["tier2_deleted"] == 1


def test_tier2_coalesce_evaluated_then_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """evaluated_at NULL → created_at governs expiry."""
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path / "state"))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    old = _iso(_NOW - timedelta(days=400))
    expired_id = _seed_comparison(
        db_path, source="vid_a", target="vid_b",
        evaluated_at=None, created_at=old,
    )

    retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )
    assert expired_id not in _comparison_ids(db_path)


def test_tier2_expired_non_unreviewed_is_snapshotted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-018: an expired CONFIRMED_DUPLICATE pair is snapshotted first."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    old = _iso(_NOW - timedelta(days=400))
    cmp_id = _seed_comparison(
        db_path, source="vid_a", target="vid_b",
        evaluated_at=old, created_at=old,
        review_status="CONFIRMED_DUPLICATE",
    )

    retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    snaps = [
        r for r in _read_audit_rows(state_dir)
        if r["stage"] == "review_snapshot"
    ]
    assert len(snaps) == 1
    assert snaps[0]["pair_id"] == str(cmp_id)
    assert snaps[0]["review_status"] == "CONFIRMED_DUPLICATE"
    assert snaps[0]["triggering_stage"] == "retention_sweep"


# ─── dry-run + audit ───────────────────────────────────────────────────────


def test_dry_run_deletes_nothing_but_audits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    old = _iso(_NOW - timedelta(days=200))
    _seed_tier1(
        db_path, "vid_old",
        collected_at=old, fingerprinted_at=old, fp_created_at=old,
        audio_extracted_at=old, quality_checked_at=old,
    )
    _seed_comparison(
        db_path, source="vid_a", target="vid_b",
        evaluated_at=_iso(_NOW - timedelta(days=400)),
        created_at=_iso(_NOW - timedelta(days=400)),
    )

    counts = retention_sweep.run(
        "alpha", dry_run=True, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    # Candidate counts are reported but NOTHING is deleted.
    assert counts["tier1_deleted"] >= 1
    assert counts["tier2_deleted"] == 1
    assert _tier1_total(db_path, "vid_old") == 4
    assert len(_comparison_ids(db_path)) == 1

    rows = [
        r for r in _read_audit_rows(state_dir)
        if r["stage"] == "retention_sweep"
    ]
    assert len(rows) == 1
    assert rows[0]["dry_run"] == "true"
    assert rows[0]["reason"] == "retention_expiry"


def test_nothing_expired_returns_zero_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    recent = _iso(_NOW - timedelta(days=5))
    _seed_tier1(
        db_path, "vid_recent",
        collected_at=recent, fingerprinted_at=recent, fp_created_at=recent,
        audio_extracted_at=recent, quality_checked_at=recent,
    )
    _seed_comparison(
        db_path, source="vid_a", target="vid_b",
        evaluated_at=recent, created_at=recent,
    )

    counts = retention_sweep.run(
        "alpha", dry_run=False, thresholds=_THRESHOLDS,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    assert counts["tier1_deleted"] == 0
    assert counts["tier2_deleted"] == 0
    assert counts["tier3_reported"] == 0
    assert _tier1_total(db_path, "vid_recent") == 4
    # Audit row still written even with nothing expired.
    rows = [
        r for r in _read_audit_rows(state_dir)
        if r["stage"] == "retention_sweep"
    ]
    assert len(rows) == 1


# ─── threshold resolution (config.json override, contract) ────────────────


def _write_config_json(data_dir: Path, retention: dict) -> None:
    """Write a minimal valid config.json with a retention override."""
    data_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "channels": [
            {"channel_id": "UCabcdef123", "professor_name": "Dr. Test"}
        ],
        "settings": {"retention": retention},
    }
    (data_dir / "config.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def test_resolve_thresholds_defaults_when_no_config(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    cfg = retention_sweep._resolve_thresholds(data_dir)
    assert cfg.tier1_days == 90
    assert cfg.tier2_days == 365
    assert cfg.tier3_days == 1825


def test_resolve_thresholds_reads_config_override(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _write_config_json(data_dir, {"tier1_days": 30})
    cfg = retention_sweep._resolve_thresholds(data_dir)
    assert cfg.tier1_days == 30
    # Unspecified tiers keep their defaults.
    assert cfg.tier2_days == 365
    assert cfg.tier3_days == 1825


def test_sweep_uses_config_override_tier1_30_days(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A config.json tier1_days=30 expires a 40d-old video that the
    default 90d window would have retained."""
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path / "state"))
    data_dir = tmp_path / "data"
    db_path = _build_dept_db(data_dir, "alpha")
    _write_config_json(data_dir, {"tier1_days": 30})

    # 40 days old: expired under the 30d override, retained under 90d.
    ts = _iso(_NOW - timedelta(days=40))
    _seed_tier1(
        db_path, "vid_40d",
        collected_at=ts, fingerprinted_at=ts, fp_created_at=ts,
        audio_extracted_at=ts, quality_checked_at=ts,
    )

    thresholds = retention_sweep._resolve_thresholds(data_dir)
    counts = retention_sweep.run(
        "alpha", dry_run=False, thresholds=thresholds,
        operator="op1", data_dir=data_dir, now=_NOW,
    )

    assert counts["tier1_deleted"] == 1
    assert _tier1_total(db_path, "vid_40d") == 0

    # Sanity: with the 90d default the same video survives.
    db_path2 = _build_dept_db(data_dir, "beta")
    _seed_tier1(
        db_path2, "vid_40d",
        collected_at=ts, fingerprinted_at=ts, fp_created_at=ts,
        audio_extracted_at=ts, quality_checked_at=ts,
    )
    counts_default = retention_sweep.run(
        "beta", dry_run=False, thresholds=RetentionConfig(),
        operator="op1", data_dir=data_dir, now=_NOW,
    )
    assert counts_default["tier1_deleted"] == 0
    assert _tier1_total(db_path2, "vid_40d") == 4
