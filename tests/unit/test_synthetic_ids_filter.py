"""Spec 024 audit follow-up — synthetic-id filtering in the embed chokepoint.

The reuse embedding builder must skip operator-seeded synthetic fixtures
(e.g. ``DUPTEST00001``) so they never reach the embeddings parquet and,
through it, the Rust worker's comparison_results — the contamination
mechanism the spec 024 audit (2026-05-30) traced.
"""

from __future__ import annotations

import json
from pathlib import Path

from tube_scout.services.reuse_embed import _read_transcripts
from tube_scout.services.synthetic_ids import is_synthetic_video_id


def test_is_synthetic_video_id_matches_known_markers() -> None:
    assert is_synthetic_video_id("DUPTEST00001")
    assert is_synthetic_video_id("duptest00002")
    assert is_synthetic_video_id("SYNTHVID9")
    assert is_synthetic_video_id("__TEST_pair")


def test_is_synthetic_video_id_passes_real_ids() -> None:
    # Real 11-char YouTube ids must never be filtered.
    assert not is_synthetic_video_id("j4wJbRxcAQA")
    assert not is_synthetic_video_id("_oYUS7rC2w0")
    assert not is_synthetic_video_id("dGtestreal0")


def _write_transcript(d: Path, video_id: str, text: str) -> None:
    (d / f"{video_id}.json").write_text(
        json.dumps({"video_id": video_id, "segments": [{"text": text}]}),
        encoding="utf-8",
    )


def test_read_transcripts_skips_synthetic_fixtures(tmp_path: Path) -> None:
    """``_read_transcripts`` must drop synthetic ids while keeping real ones."""
    _write_transcript(tmp_path, "j4wJbRxcAQA", "실제 강의 내용")
    _write_transcript(tmp_path, "DUPTEST00001", "복제된 합성 강의")

    items = _read_transcripts(tmp_path)
    ids = {vid for vid, _ in items}

    assert "j4wJbRxcAQA" in ids
    assert "DUPTEST00001" not in ids
