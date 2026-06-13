"""Unit tests for deletion_audit module (spec 025, T004 RED).

Covers:
- append-only file created with mode 0o600
- header written exactly once (second append does not re-write header)
- flock(LOCK_EX) is called during write
- resolve_operator precedence: override → $TUBE_SCOUT_OPERATOR → getpass.getuser()
- append_deletion_audit rejects empty/missing reason (ValueError)
- unknown stage raises KeyError
- TUBE_SCOUT_STATE_DIR env redirects audit file path
"""

import csv
import os
import stat
from pathlib import Path
from unittest.mock import MagicMock, patch


# ─── resolve_operator ────────────────────────────────────────────────────────

def test_resolve_operator_uses_explicit_override(monkeypatch):
    monkeypatch.delenv("TUBE_SCOUT_OPERATOR", raising=False)
    from tube_scout.services.deletion_audit import resolve_operator

    result = resolve_operator("alice")
    assert result == "alice"


def test_resolve_operator_falls_through_to_env_when_override_none(monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_OPERATOR", "bob_env")
    from tube_scout.services.deletion_audit import resolve_operator

    result = resolve_operator(None)
    assert result == "bob_env"


def test_resolve_operator_falls_through_to_env_when_override_whitespace(monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_OPERATOR", "carol_env")
    from tube_scout.services.deletion_audit import resolve_operator

    result = resolve_operator("   ")
    assert result == "carol_env"


def test_resolve_operator_falls_through_to_getpass_when_env_unset(monkeypatch):
    monkeypatch.delenv("TUBE_SCOUT_OPERATOR", raising=False)
    from tube_scout.services.deletion_audit import resolve_operator

    with patch("getpass.getuser", return_value="system_user"):
        result = resolve_operator(None)
    assert result == "system_user"


def test_resolve_operator_falls_through_to_getpass_when_env_empty(monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_OPERATOR", "")
    from tube_scout.services.deletion_audit import resolve_operator

    with patch("getpass.getuser", return_value="system_user2"):
        result = resolve_operator(None)
    assert result == "system_user2"


def test_resolve_operator_rejects_empty_resolved_value(monkeypatch):
    monkeypatch.delenv("TUBE_SCOUT_OPERATOR", raising=False)
    from tube_scout.services.deletion_audit import resolve_operator

    with patch("getpass.getuser", return_value=""):
        import pytest
        with pytest.raises(ValueError, match="operator"):
            resolve_operator(None)


# ─── append_deletion_audit — boundary validation ─────────────────────────────

def test_append_deletion_audit_rejects_empty_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    import pytest
    with pytest.raises(ValueError, match="reason"):
        append_deletion_audit(
            "purge_video",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "testop",
                "video_id": "VID001",
                "department": "nursing",
                "tier": "raw",
                "reason": "",
                "t1_rows": 0,
                "t2_rows": 0,
                "files_removed": 0,
                "result": "success",
            },
        )


def test_append_deletion_audit_rejects_missing_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    import pytest
    with pytest.raises(ValueError, match="reason"):
        append_deletion_audit(
            "purge_video",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "testop",
                "video_id": "VID001",
                "department": "nursing",
                "tier": "raw",
                # reason deliberately absent
                "t1_rows": 0,
                "t2_rows": 0,
                "files_removed": 0,
                "result": "success",
            },
        )


def test_append_deletion_audit_rejects_whitespace_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    import pytest
    with pytest.raises(ValueError, match="reason"):
        append_deletion_audit(
            "purge_video",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "testop",
                "video_id": "VID001",
                "department": "nursing",
                "tier": "raw",
                "reason": "   ",
                "t1_rows": 0,
                "t2_rows": 0,
                "files_removed": 0,
                "result": "success",
            },
        )


def test_append_deletion_audit_rejects_invalid_result(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    import pytest
    with pytest.raises(ValueError, match="result"):
        append_deletion_audit(
            "purge_video",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "testop",
                "video_id": "VID001",
                "department": "nursing",
                "tier": "raw",
                "reason": "operator_request",
                "t1_rows": 0,
                "t2_rows": 0,
                "files_removed": 0,
                "result": "ok",
            },
        )


def test_append_deletion_audit_review_snapshot_without_result_succeeds(
    tmp_path, monkeypatch
):
    """review_snapshot has no result column; absent result must be allowed."""
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    append_deletion_audit(
        "review_snapshot",
        {
            "timestamp": "2026-06-13T00:00:00+00:00",
            "operator": "testop",
            "pair_id": "123",
            "source_video_id": "S1",
            "target_video_id": "T1",
            "review_status": "CONFIRMED_DUPLICATE",
            "reviewed_at": "2026-06-12T00:00:00+00:00",
            "reviewed_by": "reviewer",
            "triggering_stage": "retention_sweep",
            "reason": "lifecycle_deletion",
        },
    )

    audit_file = tmp_path / "audit" / "deletion-audit.csv"
    rows = list(csv.DictReader(audit_file.open(encoding="utf-8")))
    assert len(rows) == 1
    assert rows[0]["stage"] == "review_snapshot"
    assert rows[0]["result"] == ""


def test_append_deletion_audit_unknown_stage_raises_key_error(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    import pytest
    with pytest.raises(KeyError):
        append_deletion_audit(
            "nonexistent_stage",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "testop",
                "reason": "test",
                "result": "success",
            },
        )


# ─── append_deletion_audit — file creation + mode + header-once ──────────────

def test_append_deletion_audit_creates_file_with_mode_0o600(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    append_deletion_audit(
        "purge_video",
        {
            "timestamp": "2026-06-13T00:00:00+00:00",
            "operator": "testop",
            "video_id": "VID001",
            "department": "nursing",
            "tier": "raw",
            "reason": "operator_request",
            "t1_rows": 3,
            "t2_rows": 0,
            "files_removed": 2,
            "result": "success",
        },
    )

    audit_file = tmp_path / "audit" / "deletion-audit.csv"
    assert audit_file.exists(), "audit file should be created"

    mode = stat.S_IMODE(audit_file.stat().st_mode)
    assert mode == 0o600, f"expected mode 0o600, got {oct(mode)}"


def test_append_deletion_audit_header_written_once(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    row = {
        "timestamp": "2026-06-13T00:00:00+00:00",
        "operator": "testop",
        "video_id": "VID001",
        "department": "nursing",
        "tier": "raw",
        "reason": "operator_request",
        "t1_rows": 3,
        "t2_rows": 0,
        "files_removed": 2,
        "result": "success",
    }

    append_deletion_audit("purge_video", row)
    row2 = {**row, "video_id": "VID002", "t1_rows": 1}
    append_deletion_audit("purge_video", row2)

    audit_file = tmp_path / "audit" / "deletion-audit.csv"
    lines = audit_file.read_text(encoding="utf-8").splitlines()

    # first line is header; subsequent lines are data rows
    header_count = sum(1 for line in lines if line.startswith("timestamp"))
    assert header_count == 1, f"header should appear exactly once, found {header_count}"

    rows = list(csv.DictReader(audit_file.open(encoding="utf-8")))
    assert len(rows) == 2


def test_append_deletion_audit_header_decided_under_lock_for_empty_file(
    tmp_path, monkeypatch
):
    """Header-once holds via the in-lock size guard (TOCTOU regression).

    A pre-created empty (size 0) file must receive the header on first append;
    a subsequent append must not re-write it. This guards the os.fstat-based
    decision that replaced the racy pre-lock existence check.
    """
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    # Pre-create the audit file as empty (size 0) — existence check would have
    # wrongly skipped the header; the size guard must still write it.
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    audit_file = audit_dir / "deletion-audit.csv"
    audit_file.touch()
    assert audit_file.stat().st_size == 0

    row = {
        "timestamp": "2026-06-13T00:00:00+00:00",
        "operator": "testop",
        "video_id": "VID001",
        "department": "nursing",
        "tier": "raw",
        "reason": "operator_request",
        "t1_rows": 1,
        "t2_rows": 0,
        "files_removed": 0,
        "result": "success",
    }

    append_deletion_audit("purge_video", row)
    append_deletion_audit("purge_video", {**row, "video_id": "VID002"})

    lines = audit_file.read_text(encoding="utf-8").splitlines()
    header_count = sum(1 for line in lines if line.startswith("timestamp"))
    assert header_count == 1, f"header should appear exactly once, found {header_count}"

    rows = list(csv.DictReader(audit_file.open(encoding="utf-8")))
    assert len(rows) == 2


def test_append_deletion_audit_stage_column_present(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    append_deletion_audit(
        "purge_professor",
        {
            "timestamp": "2026-06-13T01:00:00+00:00",
            "operator": "testop",
            "professor": "Prof. Kim",
            "tier": "raw",
            "reason": "data_erasure_request",
            "videos_affected": 5,
            "t1_rows": 10,
            "t2_rows": 0,
            "result": "success",
        },
    )

    audit_file = tmp_path / "audit" / "deletion-audit.csv"
    rows = list(csv.DictReader(audit_file.open(encoding="utf-8")))
    assert len(rows) == 1
    assert rows[0]["stage"] == "purge_professor"


# ─── flock called during write ────────────────────────────────────────────────

def test_append_deletion_audit_calls_flock_ex(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))

    import fcntl

    flock_calls: list[int] = []
    original_flock = fcntl.flock

    def tracking_flock(fd: int, op: int) -> None:
        flock_calls.append(op)
        original_flock(fd, op)

    with patch("fcntl.flock", side_effect=tracking_flock):
        from tube_scout.services import deletion_audit as da_mod

        da_mod.append_deletion_audit(
            "purge_video",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "testop",
                "video_id": "VID001",
                "department": "nursing",
                "tier": "raw",
                "reason": "operator_request",
                "t1_rows": 1,
                "t2_rows": 0,
                "files_removed": 0,
                "result": "success",
            },
        )

    assert fcntl.LOCK_EX in flock_calls, "LOCK_EX must be called during write"


# ─── all valid stages accepted ────────────────────────────────────────────────

def test_all_valid_stages_accepted(tmp_path, monkeypatch):
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path))
    from tube_scout.services.deletion_audit import append_deletion_audit

    stage_rows = [
        (
            "purge_video",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "op",
                "video_id": "V1",
                "department": "nursing",
                "tier": "raw",
                "reason": "r",
                "t1_rows": 0,
                "t2_rows": 0,
                "files_removed": 0,
                "result": "success",
            },
        ),
        (
            "purge_professor",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "op",
                "professor": "Prof. A",
                "tier": "raw",
                "reason": "r",
                "videos_affected": 0,
                "t1_rows": 0,
                "t2_rows": 0,
                "result": "success",
            },
        ),
        (
            "retention_sweep",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "op",
                "department": "nursing",
                "dry_run": False,
                "tier1_deleted": 0,
                "tier2_deleted": 0,
                "tier3_reported": 0,
                "reason": "retention_expiry",
                "result": "success",
            },
        ),
        (
            "source_cleanup",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "op",
                "department": "nursing",
                "candidate_count": 0,
                "deleted_count": 0,
                "reclaimed_bytes": 0,
                "reason": "cleanup_confirmed",
                "result": "success",
            },
        ),
        (
            "review_snapshot",
            {
                "timestamp": "2026-06-13T00:00:00+00:00",
                "operator": "op",
                "pair_id": "123",
                "source_video_id": "S1",
                "target_video_id": "T1",
                "review_status": "CONFIRMED_DUPLICATE",
                "reviewed_at": "2026-06-12T00:00:00+00:00",
                "reviewed_by": "reviewer",
                "triggering_stage": "retention_sweep",
                "reason": "lifecycle_deletion",
            },
        ),
    ]

    for stage, row in stage_rows:
        append_deletion_audit(stage, row)  # must not raise

    audit_file = tmp_path / "audit" / "deletion-audit.csv"
    rows = list(csv.DictReader(audit_file.open(encoding="utf-8")))
    assert len(rows) == len(stage_rows)


# ─── state-dir routing ────────────────────────────────────────────────────────

def test_audit_file_uses_tube_scout_state_dir(tmp_path, monkeypatch):
    """TUBE_SCOUT_STATE_DIR override is honored; real ~/.local/share is not touched."""
    custom_dir = tmp_path / "custom_state"
    custom_dir.mkdir()
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(custom_dir))

    from tube_scout.services.deletion_audit import append_deletion_audit

    append_deletion_audit(
        "purge_video",
        {
            "timestamp": "2026-06-13T00:00:00+00:00",
            "operator": "testop",
            "video_id": "VID001",
            "department": "nursing",
            "tier": "raw",
            "reason": "operator_request",
            "t1_rows": 0,
            "t2_rows": 0,
            "files_removed": 0,
            "result": "success",
        },
    )

    audit_file = custom_dir / "audit" / "deletion-audit.csv"
    assert audit_file.exists(), f"expected audit at {audit_file}"
    # confirm real home dir was NOT touched
    real_home_audit = Path.home() / ".local" / "share" / "tube-scout" / "audit" / "deletion-audit.csv"
    assert not real_home_audit.exists() or real_home_audit.stat().st_mtime < audit_file.stat().st_mtime
