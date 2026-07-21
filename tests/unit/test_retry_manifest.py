"""Unit tests for services/retry_manifest.py — T021 Acceptance Matrix 9 cases (spec 017 US3)."""

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

NOW = datetime(2026, 5, 16, 8, 43, 42, tzinfo=UTC)


def _make_entry(video_id: str = "abc123def45", attempt_count: int = 1):
    from tube_scout.models.content import RetryManifestEntry

    return RetryManifestEntry(
        video_id=video_id,
        mp4_filename=None,
        title="1주차 1차시",
        failed_stage="asr",
        failure_reason="model_loading_failed",
        last_attempt_at=NOW,
        attempt_count=attempt_count,
    )


def _make_failure(video_id: str = "abc123def45"):
    from tube_scout.models.content import FailureEntry

    return FailureEntry(
        video_id=video_id,
        title="1주차 1차시",
        failed_stage="transcript",
        failure_reason="model_loading_failed",
        attempted_at=NOW,
    )


# T021-1: load returns an empty manifest when the file is absent
def test_load_manifest_missing_file_returns_empty(tmp_path: Path) -> None:
    from tube_scout.services.retry_manifest import load_manifest

    manifest = load_manifest(tmp_path / "retry_pending.json")
    assert manifest.entries == []
    assert manifest.schema_version == 2


# T021-2: add a single failure
def test_add_or_update_failures_single_entry(tmp_path: Path) -> None:
    from tube_scout.services.retry_manifest import RetryManifest, add_or_update_failures

    manifest = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[])
    failure = _make_failure("vid001")
    delta = add_or_update_failures(manifest, [failure], now=NOW)

    assert len(manifest.entries) == 1
    assert manifest.entries[0].video_id == "vid001"
    assert manifest.entries[0].attempt_count == 1
    assert delta.added_count == 1
    assert delta.resolved_count == 0
    assert delta.remaining_count == 1


# T021-3: same video + same stage retried → attempt_count increments (3-tuple PK)
def test_add_or_update_failures_increments_attempt_count(tmp_path: Path) -> None:
    from tube_scout.services.retry_manifest import RetryManifest, add_or_update_failures

    entry = _make_entry("vid002", attempt_count=1)
    manifest = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[entry])

    later = datetime(2026, 5, 16, 9, 0, 0, tzinfo=UTC)
    failure = _make_failure("vid002")
    delta = add_or_update_failures(manifest, [failure], now=later)

    assert len(manifest.entries) == 1
    assert manifest.entries[0].attempt_count == 2
    assert manifest.entries[0].last_attempt_at == later
    assert delta.added_count == 0
    assert delta.remaining_count == 1


# T021-4: successful resolution → entries removed
def test_resolve_successes_removes_entry(tmp_path: Path) -> None:
    from tube_scout.services.retry_manifest import RetryManifest, resolve_successes

    entry = _make_entry("vid003")
    manifest = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[entry])

    delta = resolve_successes(manifest, {"vid003"})

    assert len(manifest.entries) == 0
    assert delta.resolved_count == 1
    assert delta.added_count == 0
    assert delta.remaining_count == 0


# T021-5: schema_version mismatch → ValueError
def test_load_manifest_schema_version_mismatch_raises(tmp_path: Path) -> None:
    from tube_scout.services.retry_manifest import load_manifest

    path = tmp_path / "retry_pending.json"
    path.write_text(
        '{"schema_version": 99, "alias": "nursing", "updated_at": "2026-05-16T08:43:42+00:00", "entries": []}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="schema_version"):
        load_manifest(path)


# T021-6: alias mismatch → ValueError
def test_load_manifest_alias_mismatch_raises(tmp_path: Path) -> None:
    from tube_scout.services.retry_manifest import (
        RetryManifest,
        load_manifest,
        save_manifest,
    )

    manifest = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[])
    path = tmp_path / "retry_pending.json"
    save_manifest(path, manifest)

    with pytest.raises(ValueError, match="alias"):
        load_manifest(path, expected_alias="pharmacy")


# T021-7: atomic-write partial failure → existing file preserved + recovery.json written
def test_save_manifest_partial_write_preserves_existing(tmp_path: Path) -> None:
    from tube_scout.services.retry_manifest import (
        RetryManifest,
        save_manifest,
    )

    path = tmp_path / "retry_pending.json"
    original = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[_make_entry()])
    save_manifest(path, original)
    original_text = path.read_text(encoding="utf-8")

    new_manifest = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[])

    with patch("os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            save_manifest(path, new_manifest)

    assert path.read_text(encoding="utf-8") == original_text


# T021-8: entries past max_attempts are excluded from select_retry_targets
def test_select_retry_targets_excludes_max_attempts_exceeded(tmp_path: Path) -> None:
    from tube_scout.services.retry_manifest import RetryManifest, select_retry_targets

    under = _make_entry("vid_under", attempt_count=4)
    at_max = _make_entry("vid_max", attempt_count=5)
    manifest = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[under, at_max])

    targets = select_retry_targets(manifest, max_attempts=5)

    assert "vid_under" in targets
    assert "vid_max" not in targets


# T021-9: 0o600 permission is enforced on save
def test_save_manifest_sets_0600_permission(tmp_path: Path) -> None:
    from tube_scout.services.retry_manifest import RetryManifest, save_manifest

    path = tmp_path / "retry_pending.json"
    manifest = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[])
    save_manifest(path, manifest)

    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode == 0o600, f"Expected 0o600, got {oct(mode)}"


# T021-10: loading a schema_version=1 file migrates to v2 (schema fallback, F-17)
def test_load_manifest_v1_migrates_to_v2(tmp_path: Path) -> None:
    import json

    from tube_scout.services.retry_manifest import load_manifest

    path = tmp_path / "retry_pending.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "alias": "nursing",
        "updated_at": "2026-05-16T08:43:42+00:00",
        "entries": [{
            "video_id": "vid001",
            "title": "1주차",
            "failed_stage": "transcript",
            "failure_reason": "model_loading_failed",
            "last_attempt_at": "2026-05-16T08:43:42+00:00",
            "attempt_count": 1,
        }],
    }), encoding="utf-8")

    manifest = load_manifest(path)
    assert manifest.schema_version == 2
    assert len(manifest.entries) == 1
    assert manifest.entries[0].failed_stage == "asr"  # transcript → asr migration
    assert manifest.entries[0].video_id == "vid001"


# T021-11: 3-tuple PK — same video_id with a different stage yields an independent entry
def test_add_or_update_failures_stage_independent_pk(tmp_path: Path) -> None:
    from tube_scout.models.content import FailureEntry
    from tube_scout.services.retry_manifest import RetryManifest, add_or_update_failures

    manifest = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[])

    f_asr = FailureEntry(
        video_id="vid001", title="1주차", failed_stage="transcript",
        failure_reason="asr_fail", attempted_at=NOW,
    )
    f_fp = FailureEntry(
        video_id="vid001", title="1주차", failed_stage="fingerprint",
        failure_reason="fp_fail", attempted_at=NOW,
    )
    add_or_update_failures(manifest, [f_asr, f_fp], now=NOW)

    assert len(manifest.entries) == 2
    stages = {e.failed_stage for e in manifest.entries}
    assert "asr" in stages
    assert "fingerprint" in stages


# ---------------------------------------------------------------------------
# F-11 follow-up (2026-05-17 audit v3): SIGINT → retry manifest persistence
#
# Operator hits Ctrl+C mid-ingest. The in-flight video was never recorded
# in the retry queue, so ``tube-scout collect ingest --resume`` silently
# skipped it. Fix: ``append_aborted_by_user`` atomically loads, appends a
# stage=aborted_by_user entry, and saves the manifest — callable from
# inside a signal handler (no FailureEntry round-trip because its Literal
# does not include the aborted_by_user stage).
# ---------------------------------------------------------------------------


def test_append_aborted_by_user_creates_entry_when_manifest_missing(tmp_path: Path) -> None:
    """No prior manifest → file created with exactly one aborted_by_user entry."""
    from tube_scout.services.retry_manifest import (
        append_aborted_by_user,
        load_manifest,
    )

    manifest_path = tmp_path / "retry_pending.json"
    assert not manifest_path.exists()

    delta = append_aborted_by_user(
        manifest_path,
        channel_alias="nursing",
        video_id="vidAborted1",
        mp4_filename="lecture-3주차.mp4",
        title="3주차 1차시",
        now=NOW,
    )

    assert delta.added_count == 1
    assert delta.remaining_count == 1
    assert manifest_path.exists()

    manifest = load_manifest(manifest_path, expected_alias="nursing")
    assert len(manifest.entries) == 1
    e = manifest.entries[0]
    assert e.video_id == "vidAborted1"
    assert e.mp4_filename == "lecture-3주차.mp4"
    assert e.failed_stage == "aborted_by_user"
    assert e.failure_reason == "aborted_by_user"
    assert e.attempt_count == 1


def test_append_aborted_by_user_increments_attempt_for_same_pk(tmp_path: Path) -> None:
    """Same (video_id, mp4_filename, aborted_by_user) PK → attempt_count++."""
    from tube_scout.services.retry_manifest import (
        append_aborted_by_user,
        load_manifest,
    )

    manifest_path = tmp_path / "retry_pending.json"
    for _ in range(3):
        append_aborted_by_user(
            manifest_path,
            channel_alias="nursing",
            video_id="vidAborted2",
            mp4_filename="lecture-4주차.mp4",
            title="4주차 1차시",
            now=NOW,
        )

    manifest = load_manifest(manifest_path, expected_alias="nursing")
    assert len(manifest.entries) == 1
    assert manifest.entries[0].attempt_count == 3


def test_append_aborted_by_user_accepts_mp4_only_pk(tmp_path: Path) -> None:
    """mp4 with no resolved video_id (ingest_mapping failure → SIGINT) is still
    representable: video_id=None, mp4_filename must be non-None per PK validator."""
    from tube_scout.services.retry_manifest import (
        append_aborted_by_user,
        load_manifest,
    )

    manifest_path = tmp_path / "retry_pending.json"
    append_aborted_by_user(
        manifest_path,
        channel_alias="nursing",
        video_id=None,
        mp4_filename="orphan-lecture.mp4",
        title="orphan-lecture",
        now=NOW,
    )

    manifest = load_manifest(manifest_path, expected_alias="nursing")
    assert len(manifest.entries) == 1
    assert manifest.entries[0].video_id is None
    assert manifest.entries[0].mp4_filename == "orphan-lecture.mp4"


def test_append_aborted_by_user_leaves_no_tmp_residue(tmp_path: Path) -> None:
    """Atomic write: no .tmp files left after success."""
    from tube_scout.services.retry_manifest import append_aborted_by_user

    manifest_path = tmp_path / "retry_pending.json"
    append_aborted_by_user(
        manifest_path,
        channel_alias="nursing",
        video_id="vidAborted3",
        mp4_filename="lecture.mp4",
        title="t",
        now=NOW,
    )

    leftovers = [p for p in tmp_path.iterdir() if p.suffix in (".tmp", ".lock")]
    assert leftovers == [], f"atomic write leftover detected: {leftovers}"


# T021-12: video_id=None + mp4_filename required — Pydantic PK validator
def test_retry_manifest_entry_both_none_raises() -> None:
    from tube_scout.models.content import RetryManifestEntry

    with pytest.raises(Exception):
        RetryManifestEntry(
            video_id=None,
            mp4_filename=None,
            title="t",
            failed_stage="ingest_mapping",
            failure_reason="no_match",
            last_attempt_at=NOW,
            attempt_count=1,
        )


# ---------------------------------------------------------------------------
# P2-b (0.7.2 fix): deterministic failures must not burn the retry budget
# ---------------------------------------------------------------------------


def _make_entry_class(failure_class: str, attempt_count: int = 1):
    from tube_scout.models.content import RetryManifestEntry

    return RetryManifestEntry(
        video_id="abc123def45",
        mp4_filename=None,
        title="corrupt clip",
        failed_stage="asr",
        failure_reason="audio_decode_failed: ffmpeg failed (exit 234)",
        last_attempt_at=NOW,
        attempt_count=attempt_count,
        failure_class=failure_class,
    )


def test_classify_failure_reason_audio_decode_is_deterministic() -> None:
    from tube_scout.services.retry_manifest import classify_failure_reason

    assert (
        classify_failure_reason("audio_decode_failed: ffmpeg failed (exit 234)")
        == "deterministic"
    )
    assert classify_failure_reason("model_loading_failed") == "transient"


def test_classify_audio_too_short_for_fingerprint_is_deterministic() -> None:
    """A truncated source yielding <30s audio never clears the fingerprint
    minimum on retry — source-invariant, so it must be deterministic (P2-b).

    Observed on real data: RF-3mYejams decodes to 24s (partial/truncated
    original) and fails fingerprint with "minimum 30s required", which would
    otherwise burn 5 retries.
    """
    from tube_scout.services.retry_manifest import classify_failure_reason

    reason = (
        "Audio /data/nursing/tmp_wav/RF-3mYejams.wav is 24s; "
        "minimum 30s required for fingerprint."
    )
    assert classify_failure_reason(reason) == "deterministic"


def test_select_retry_targets_excludes_deterministic_after_one_attempt() -> None:
    from tube_scout.services.retry_manifest import RetryManifest, select_retry_targets

    manifest = RetryManifest(
        schema_version=2,
        alias="nursing",
        updated_at=NOW,
        entries=[_make_entry_class("deterministic", attempt_count=1)],
    )
    # max_attempts=5 would keep a transient entry, but deterministic caps at 1.
    assert select_retry_targets(manifest, max_attempts=5) == []


def test_select_retry_targets_keeps_transient_below_max() -> None:
    from tube_scout.services.retry_manifest import RetryManifest, select_retry_targets

    manifest = RetryManifest(
        schema_version=2,
        alias="nursing",
        updated_at=NOW,
        entries=[_make_entry_class("transient", attempt_count=1)],
    )
    assert select_retry_targets(manifest, max_attempts=5) == ["abc123def45"]


def test_add_or_update_stamps_failure_class_from_reason(tmp_path: Path) -> None:
    from tube_scout.models.content import FailureEntry
    from tube_scout.services.retry_manifest import RetryManifest, add_or_update_failures

    manifest = RetryManifest(schema_version=2, alias="nursing", updated_at=NOW, entries=[])
    add_or_update_failures(
        manifest,
        [
            FailureEntry(
                video_id="RF-3mYejams",
                title="해부학 2주차",
                failed_stage="fingerprint",
                failure_reason="audio_decode_failed: ffmpeg failed (exit 234)",
                attempted_at=NOW,
            )
        ],
        now=NOW,
    )
    assert manifest.entries[0].failure_class == "deterministic"


def test_manifest_roundtrip_preserves_failure_class() -> None:
    from tube_scout.services.retry_manifest import RetryManifest

    manifest = RetryManifest(
        schema_version=2,
        alias="nursing",
        updated_at=NOW,
        entries=[_make_entry_class("deterministic")],
    )
    restored = RetryManifest.from_dict(manifest.to_dict())
    assert restored.entries[0].failure_class == "deterministic"


def test_manifest_from_dict_defaults_failure_class_transient() -> None:
    """Pre-0.7.2 manifests lack failure_class → default transient (5x retry)."""
    from tube_scout.services.retry_manifest import RetryManifest

    data = {
        "schema_version": 2,
        "alias": "nursing",
        "updated_at": NOW.isoformat(),
        "entries": [
            {
                "video_id": "abc123def45",
                "mp4_filename": None,
                "title": "old entry",
                "failed_stage": "asr",
                "failure_reason": "model_loading_failed",
                "last_attempt_at": NOW.isoformat(),
                "attempt_count": 2,
            }
        ],
    }
    restored = RetryManifest.from_dict(data)
    assert restored.entries[0].failure_class == "transient"
