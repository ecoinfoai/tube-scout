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

Section §6 covers contracts/embeddings_parquet.md §5 (migration):

  6. ``tube-scout content embed`` auto-detects an existing legacy
     spec 011 flat parquet, backs it up to ``<path>.spec011.bak``,
     and rebuilds with the spec 023 chunked schema even when the
     caller did NOT pass ``--force``.
  7. The backup is preserved when ``<path>.spec011.bak`` already
     exists from a prior auto-rebuild (no silent overwrite).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from typer.testing import CliRunner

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


# ---------------------------------------------------------------------------
# §6 / §7 — legacy parquet auto-migration (operator walkthrough fix)
# ---------------------------------------------------------------------------


def _write_legacy_flat_parquet(path: Path, video_ids: list[str]) -> None:
    """Write a spec 011 flat-schema parquet (one row per video).

    The spec 011 surface predates ``chunk_index`` — its schema is
    ``(video_id: Utf8, embedding: List<Float64>)`` per
    ``test_content_embed_contract.py`` baseline.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"video_id": vid, "embedding": [0.1, 0.2, 0.3]} for vid in video_ids
    ]
    df = pl.DataFrame(
        rows,
        schema={"video_id": pl.Utf8, "embedding": pl.List(pl.Float64)},
    )
    df.write_parquet(path)


def _write_transcript_json(path: Path, video_id: str, text: str) -> None:
    """Minimal spec 013 transcript JSON fixture."""
    path.write_text(
        json.dumps(
            {
                "video_id": video_id,
                "source": "asr:fake:fixture",
                "language": "ko",
                "duration": 60.0,
                "segments": [{"start": 0.0, "end": 30.0, "text": text}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


@pytest.fixture
def nursing_legacy_tree(tmp_path: Path) -> Path:
    """Department tree with 3 transcripts + a legacy flat parquet.

    Returns the ``data/`` root path expected by the CLI ``--data-dir``.
    """
    data_root = tmp_path / "data"
    dept_dir = data_root / "nursing"
    transcripts_dir = dept_dir / "02_analyze" / "transcripts"
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    for vid, text in [
        ("vidA", "alpha beta gamma " * 10),
        ("vidB", "delta epsilon zeta " * 10),
        ("vidC", "eta theta iota " * 10),
    ]:
        _write_transcript_json(transcripts_dir / f"{vid}.json", vid, text)

    parquet_path = dept_dir / "02_analyze" / "reuse" / "embeddings.parquet"
    _write_legacy_flat_parquet(parquet_path, ["vidA", "vidB", "vidC"])
    return data_root


@pytest.fixture
def stub_chunked_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    """Route ``invoke_wrapper`` to in-process ``build_chunked_embeddings``.

    Mirrors the contract test pattern: avoid spawning the isolated venv
    subprocess by short-circuiting ``isolated_venv.invoke_wrapper`` to
    invoke ``build_chunked_embeddings`` directly, with the
    sentence-transformers encoder replaced by ``_FakeEncoder``.
    """
    from tube_scout.services import isolated_venv, reuse_embed

    monkeypatch.setattr(
        reuse_embed,
        "_load_encoder",
        lambda model_name: _FakeEncoder(),
    )

    def _fake_ensure(*, force_resync: bool = False) -> Path:
        return Path("/tmp/embed-venv-fixture")

    def _fake_invoke_wrapper(
        *,
        venv_path: Path,
        module: str,
        stdin_json: str,
        timeout: float,
        env: dict[str, str] | None = None,
    ) -> dict[str, int]:
        payload = json.loads(stdin_json)
        return reuse_embed.build_chunked_embeddings(
            transcripts_dir=Path(payload["transcripts_dir"]),
            output_path=Path(payload["output_path"]),
            department=payload["department"],
            model_name=payload["model_name"],
            force=bool(payload.get("force", False)),
        )

    monkeypatch.setattr(isolated_venv, "ensure_embed_venv", _fake_ensure)
    monkeypatch.setattr(isolated_venv, "invoke_wrapper", _fake_invoke_wrapper)


def test_embed_auto_rebuilds_on_legacy_flat_schema(
    nursing_legacy_tree: Path,
    stub_chunked_wrapper: None,
) -> None:
    """Existing legacy parquet → auto backup + chunked rebuild without --force.

    Contract: ``contracts/embeddings_parquet.md`` §5 — operator runs
    ``content embed`` against a department whose parquet pre-dates
    spec 023, and the CLI must detect the schema drift, preserve the
    original bytes in ``<path>.spec011.bak``, and overwrite the
    parquet with the chunked schema (``chunk_index`` column present).
    """
    from tube_scout.cli.content import content_app

    parquet_path = (
        nursing_legacy_tree
        / "nursing"
        / "02_analyze"
        / "reuse"
        / "embeddings.parquet"
    )
    backup_path = parquet_path.with_suffix(".parquet.spec011.bak")
    original_bytes = parquet_path.read_bytes()
    assert not backup_path.exists()

    runner = CliRunner()
    result = runner.invoke(
        content_app,
        [
            "embed",
            "--department",
            "nursing",
            "--data-dir",
            str(nursing_legacy_tree),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "legacy" in result.output.lower() or "spec011" in result.output.lower()

    # Backup preserves the original bytes byte-for-byte.
    assert backup_path.exists(), "expected .spec011.bak after auto-rebuild"
    assert backup_path.read_bytes() == original_bytes

    # New parquet carries the spec 023 chunked schema.
    df = pl.read_parquet(parquet_path)
    assert "chunk_index" in df.columns, (
        f"expected chunk_index column, got {df.columns}"
    )
    assert "vector" in df.columns
    assert df.height >= 3  # at least one chunk per video


def test_embed_preserves_existing_spec011_backup(
    nursing_legacy_tree: Path,
    stub_chunked_wrapper: None,
) -> None:
    """A pre-existing ``.spec011.bak`` must NOT be overwritten.

    Defends against losing the FIRST recorded legacy snapshot when an
    operator re-runs the command after an aborted upgrade attempt.
    """
    from tube_scout.cli.content import content_app

    parquet_path = (
        nursing_legacy_tree
        / "nursing"
        / "02_analyze"
        / "reuse"
        / "embeddings.parquet"
    )
    backup_path = parquet_path.with_suffix(".parquet.spec011.bak")
    # Pre-seed the backup with sentinel bytes from a prior aborted run.
    sentinel = b"PRIOR-BACKUP-DO-NOT-OVERWRITE"
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path.write_bytes(sentinel)

    runner = CliRunner()
    result = runner.invoke(
        content_app,
        [
            "embed",
            "--department",
            "nursing",
            "--data-dir",
            str(nursing_legacy_tree),
        ],
    )
    assert result.exit_code == 0, result.output

    # Sentinel survives — the auto-rebuild preserves the first snapshot.
    assert backup_path.read_bytes() == sentinel
