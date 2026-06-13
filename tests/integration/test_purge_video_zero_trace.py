"""Zero-trace integration tests for ``purge_video`` (spec 025 T012 RED).

SC-1: after ``--tier all`` the live DB, reports, and exports hold no
plaintext occurrence of the video_id, the embeddings parquet drops its
rows, ``video_metadata`` is erased, and the pre-existing migration
backup (``.bak``) survives and stays Fernet-encrypted (FR-017). Because
``--tier all`` is complete erasure, NO ``review_snapshot`` is written
(FR-018).

AS-3: ``--tier raw`` removes only the Tier 1 surface — analysis
(``comparison_results``) and ``video_metadata`` are preserved.

The department DB is built through the production migration chain via
the shared helper in ``tests/unit/test_data_deletion.py`` so the schema
matches what ``tube-scout reuse analyze`` produces.
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

import polars as pl
import pytest

# Reuse the production-shape DB builders + seeders from the unit suite so
# the schema can never drift between the two test layers.
from tests.unit.test_data_deletion import (
    _NOW,
    _build_dept_db,
    _seed_comparison_four_columns,
    _seed_tier1,
    _write_parquet,
)
from tube_scout.services import data_deletion
from tube_scout.storage.backup_crypto import encrypt_backup_file, is_encrypted

_BACKUP_KEY = "TUBE_SCOUT_BACKUP_KEY_B64"


def _seed_video_metadata(
    db_path: Path, video_id: str, title: str = "Secret PII Title"
) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO video_metadata "
            "(video_id, channel_id, title, published_at, source, ingested_at) "
            "VALUES (?,?,?,?,?,?)",
            (video_id, "UC_test_channel", title, _NOW, "synthetic", _NOW),
        )
        conn.commit()
    finally:
        conn.close()


def _video_metadata_count(db_path: Path, video_id: str) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM video_metadata WHERE video_id=?", (video_id,)
        ).fetchone()[0]
    finally:
        conn.close()


def _comparison_count(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM comparison_results"
        ).fetchone()[0]
    finally:
        conn.close()


def _tier1_count(db_path: Path, video_id: str) -> int:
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


def _match_spans_count(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT COUNT(*) FROM match_spans").fetchone()[0]
    finally:
        conn.close()


def _db_residue_bytes(db_path: Path) -> bytes:
    """Concatenate the live DB file with its ``-wal``/``-shm`` sidecars.

    SC-1's acceptance greps the whole ``data/<alias>`` tree, so residue
    in the WAL sidecar counts just as much as residue in the main file.
    """
    blob = db_path.read_bytes()
    for suffix in ("-wal", "-shm"):
        side = db_path.with_name(db_path.name + suffix)
        if side.exists():
            blob += side.read_bytes()
    return blob


def _read_audit_rows(state_dir: Path) -> list[dict]:
    audit_path = state_dir / "audit" / "deletion-audit.csv"
    if not audit_path.exists():
        return []
    with audit_path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _fully_populate(
    data_dir: Path,
    alias: str,
    video_id: str,
    title: str = "Secret PII Title",
) -> Path:
    """Seed a department with the video present across every surface."""
    dept_dir = data_dir / alias
    db_path = _build_dept_db(dept_dir / "02_analyze" / "content", alias)
    _seed_tier1(db_path, video_id)
    _seed_comparison_four_columns(db_path, video_id)
    _seed_video_metadata(db_path, video_id, title)

    # Transcript JSON (Tier 1 file surface).
    tr_dir = dept_dir / "02_analyze" / "transcripts"
    tr_dir.mkdir(parents=True, exist_ok=True)
    (tr_dir / f"{video_id}.json").write_text("[]", encoding="utf-8")

    # Embeddings parquet rows.
    parquet = dept_dir / "02_analyze" / "reuse" / "embeddings.parquet"
    _write_parquet(parquet, [(video_id, 0), (video_id, 1), ("vid_keep", 0)])

    # Tier 3 regenerable artifacts referencing the video_id (filename + body).
    report_dir = dept_dir / "03_report" / alias / "content" / "v2"
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / f"{video_id}.html").write_text(
        f"<html>pair for {video_id}</html>", encoding="utf-8"
    )
    # A report whose body references the id but filename does not.
    (report_dir / "index.html").write_text(
        f"<a href='{video_id}.html'>{video_id}</a>", encoding="utf-8"
    )
    export_dir = dept_dir / "03_report" / alias / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "pairs.csv").write_text(
        f"video_id,score\n{video_id},0.9\n", encoding="utf-8"
    )
    return db_path


def test_tier_all_zero_trace_and_backup_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))
    # Provide a real Fernet key so the pre-existing .bak can be encrypted.
    from cryptography.fernet import Fernet

    monkeypatch.setenv(_BACKUP_KEY, Fernet.generate_key().decode())

    data_dir = tmp_path / "data"
    alias = "alpha"
    # Unique markers so the byte-grep cannot accidentally match unrelated
    # schema/template bytes in the DB file (SC-1 — quickstart.md:30).
    video_id = "ZTRACE0marker9vid"
    pii_title = "PII_UNIQUE_5d3f1c_Professor_Name"
    db_path = _fully_populate(data_dir, alias, video_id, pii_title)
    dept_dir = data_dir / alias

    # Pre-fix sanity: the markers ARE present in the DB residue (file +
    # WAL sidecar) before the purge — proving the byte-grep below is a
    # real gate, not a tautology.
    pre = _db_residue_bytes(db_path)
    assert video_id.encode() in pre
    assert pii_title.encode() in pre

    # Pre-existing migration backup sibling, encrypted upfront.
    bak = db_path.with_name(db_path.name + ".v8.bak")
    bak.write_bytes(db_path.read_bytes())
    encrypt_backup_file(bak)
    assert is_encrypted(bak)

    report_dir = dept_dir / "03_report" / alias / "content" / "v2"
    export_csv = dept_dir / "03_report" / alias / "exports" / "pairs.csv"

    result = data_deletion.purge_video(
        video_id,
        tier="all",
        reason="misattribution correction",
        operator="op1",
        department=alias,
        data_dir=data_dir,
    )

    # Tier 1 + Tier 2 + metadata erased.
    assert _tier1_count(db_path, video_id) == 0
    assert _comparison_count(db_path) == 0
    assert _match_spans_count(db_path) == 0
    assert _video_metadata_count(db_path, video_id) == 0

    # Transcript + parquet rows gone.
    assert not (dept_dir / "02_analyze" / "transcripts" / f"{video_id}.json").exists()
    remaining = pl.read_parquet(
        dept_dir / "02_analyze" / "reuse" / "embeddings.parquet"
    )
    assert remaining["video_id"].to_list() == ["vid_keep"]

    # Tier 3 regenerable artifacts referencing the id are gone (filename
    # match AND content match).
    assert not (report_dir / f"{video_id}.html").exists()
    assert not (report_dir / "index.html").exists()
    assert not export_csv.exists()

    # SC-1 byte-level zero-trace: neither the video_id nor the PII title
    # may survive as readable bytes anywhere in the DB residue (live file
    # + any -wal/-shm sidecar). Plain DELETE leaves them in freed pages —
    # secure_delete + wal_checkpoint(TRUNCATE) + VACUUM must remove them.
    # This mirrors the spec's `grep -r "<video_id>" data/<alias>`
    # acceptance (quickstart.md:30).
    residue = _db_residue_bytes(db_path)
    assert video_id.encode() not in residue, "video_id residue in DB/WAL"
    assert pii_title.encode() not in residue, "PII title residue in DB/WAL"

    # Happy-path checkpoint contract: with no other connection holding the
    # DB, the WAL was fully truncated (busy == 0). The busy != 0 path —
    # where the operator must close the admin web UI and retry — is
    # documented on _checkpoint_truncate_or_raise / ZeroTraceError and is
    # not simulated here (it requires a concurrent reader).
    conn = sqlite3.connect(str(db_path))
    try:
        busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        assert busy == 0
    finally:
        conn.close()

    # Backup STILL EXISTS and stays encrypted (FR-017 — purge never
    # touches .bak).
    assert bak.exists()
    assert is_encrypted(bak)

    # Audit: exactly one purge_video row, NO review_snapshot (erasure).
    rows = _read_audit_rows(state_dir)
    purge_rows = [r for r in rows if r["stage"] == "purge_video"]
    assert len(purge_rows) == 1
    assert purge_rows[0]["tier"] == "all"
    assert purge_rows[0]["result"] == "success"
    assert [r for r in rows if r["stage"] == "review_snapshot"] == []

    assert result["t1_rows"] >= 4
    assert result["t2_rows"] == 4


def test_tier_raw_preserves_analysis_and_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AS-3: --tier raw removes only Tier 1, leaving Tier 2 + metadata."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(state_dir))

    data_dir = tmp_path / "data"
    alias = "beta"
    video_id = "vid_raw_only"
    db_path = _fully_populate(data_dir, alias, video_id)
    dept_dir = data_dir / alias

    result = data_deletion.purge_video(
        video_id,
        tier="raw",
        reason="storage reclaim",
        operator="op1",
        department=alias,
        data_dir=data_dir,
    )

    # Tier 1 gone.
    assert _tier1_count(db_path, video_id) == 0
    assert not (
        dept_dir / "02_analyze" / "transcripts" / f"{video_id}.json"
    ).exists()

    # Tier 2 + metadata preserved (AS-3).
    assert _comparison_count(db_path) == 4
    assert _video_metadata_count(db_path, video_id) == 1

    # Report/export untouched by raw tier.
    report = dept_dir / "03_report" / alias / "content" / "v2" / f"{video_id}.html"
    assert report.exists()

    rows = _read_audit_rows(state_dir)
    purge_rows = [r for r in rows if r["stage"] == "purge_video"]
    assert len(purge_rows) == 1
    assert purge_rows[0]["tier"] == "raw"
    assert result["t2_rows"] == 0
