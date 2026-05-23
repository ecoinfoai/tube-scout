"""Unit tests for spec 023 T017 — chunked embedding pipeline.

Pins the boundary contract in
``specs/023-reuse-algorithm-trust/contracts/embeddings_parquet.md`` §2/§3:

  1. Empty token stream → 0 chunks (no Parquet row, video skipped).
  2. Short token stream (< window) → exactly 1 chunk covering the
     whole range.
  3. Long token stream → sliding window with stride overlap.
  4. ``ChunkSpec`` rejects vectors whose length is not 1024.
  5. Polars round-trip preserves the chunked schema columns + values.

Subprocess execution is fully mocked — the sentence-transformers
encoder is replaced by a deterministic fake whose tokenizer/encode
matches the expected token IDs and 1024-dim vectors.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl
import pytest

from tube_scout.models.reuse_v2 import ChunkSpec
from tube_scout.services.reuse_embed import (
    EMBEDDING_DIM,
    chunk_caption_tokens,
    encode_video_chunks,
    write_chunked_parquet,
)


class _FakeTokenizer:
    """Token-passthrough tokenizer for deterministic chunk tests."""

    def encode(self, text: str, add_special_tokens: bool = False) -> list[int]:
        # 1 token per space-separated word — predictable token counts.
        return [hash(w) % 32000 for w in text.split()]

    def decode(self, ids: list[int]) -> str:
        # Reverse just enough for the prefix check; the test fake only
        # needs len-preservation.
        return " ".join(f"t{i}" for i in ids)


class _FakeEncoder:
    """sentence-transformers stand-in returning deterministic vectors."""

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        self.tokenizer = _FakeTokenizer()
        self._dim = dim
        self.last_texts: list[str] | None = None

    def encode(
        self,
        texts: list[str] | str,
        *,
        normalize_embeddings: bool = True,
        batch_size: int = 32,
        show_progress_bar: bool = False,
    ) -> Any:
        if isinstance(texts, str):
            texts = [texts]
        self.last_texts = list(texts)
        # Each chunk gets a unit vector at a deterministic dimension.
        out = []
        for idx, _ in enumerate(texts):
            vec = [0.0] * self._dim
            vec[idx % self._dim] = 1.0
            out.append(vec)
        return out


# ---------------------------------------------------------------------------
# T017 RED tests
# ---------------------------------------------------------------------------


def test_chunk_empty_returns_none() -> None:
    """Empty token stream yields no chunks (FR-A-3 None signal handling)."""
    chunks = list(chunk_caption_tokens([]))
    assert chunks == []


def test_chunk_short_returns_one() -> None:
    """Token count < window yields exactly one chunk covering [0, n)."""
    tokens = list(range(100))  # n=100 < window=256
    chunks = list(chunk_caption_tokens(tokens, window=256, stride=128))
    assert chunks == [(0, 100)]


def test_chunk_long_uses_stride() -> None:
    """Token count > window slides with the configured stride."""
    tokens = list(range(700))  # 700 / 128 stride steps with 256 window
    chunks = list(chunk_caption_tokens(tokens, window=256, stride=128))
    # Expected: (0,256), (128,384), (256,512), (384,640), (512,700)
    assert chunks == [
        (0, 256),
        (128, 384),
        (256, 512),
        (384, 640),
        (512, 700),
    ]
    # Final chunk reaches n exactly; loop terminates.
    assert chunks[-1][1] == 700


def test_chunk_spec_validates_vector_length() -> None:
    """ChunkSpec must reject vectors whose length is not 1024."""
    short_vec = [0.0] * 512
    with pytest.raises(ValueError, match="vector length must be 1024"):
        ChunkSpec(
            video_id="vid_a",
            chunk_index=0,
            department="nursing",
            chunk_start_token=0,
            chunk_end_token=256,
            vector=short_vec,
        )


def test_parquet_round_trip(tmp_path: Path) -> None:
    """encode_video_chunks → write_chunked_parquet → polars read preserves schema."""
    encoder = _FakeEncoder()
    chunks = encode_video_chunks(
        video_id="vid_a",
        text="alpha beta gamma " * 200,  # 600 tokens → multiple chunks
        department="nursing",
        encoder=encoder,
    )
    assert chunks, "encode_video_chunks must emit at least one ChunkSpec"
    for c in chunks:
        assert isinstance(c, ChunkSpec)
        assert c.video_id == "vid_a"
        assert c.department == "nursing"
        assert len(c.vector) == EMBEDDING_DIM

    parquet_path = tmp_path / "embeddings.parquet"
    write_chunked_parquet(parquet_path, chunks)
    df = pl.read_parquet(parquet_path)
    # Schema must carry the chunked column surface (R-1).
    expected_cols = {
        "video_id",
        "chunk_index",
        "department",
        "chunk_start_token",
        "chunk_end_token",
        "vector",
    }
    assert expected_cols.issubset(set(df.columns))
    # Row count matches chunk count.
    assert df.height == len(chunks)
    # First row preserves values.
    first = df.row(0, named=True)
    assert first["video_id"] == "vid_a"
    assert first["chunk_index"] == 0
    assert first["department"] == "nursing"
    assert first["chunk_start_token"] == chunks[0].chunk_start_token
    assert first["chunk_end_token"] == chunks[0].chunk_end_token
    assert len(first["vector"]) == EMBEDDING_DIM
