"""Caption-to-embedding service for spec 011/019/023 reuse detection.

Reads spec 013 transcript JSONs from
``data/<alias>/02_analyze/transcripts/*.json`` and writes the embeddings
parquet at ``data/<alias>/02_analyze/reuse/embeddings.parquet``.

Spec 023 wave (R-1) replaces the spec 011 single-vector-per-video
schema with a chunked (영상 × chunk_index) multi-row schema:

    (video_id: Utf8, chunk_index: Int32, department: Utf8,
     chunk_start_token: Int32, chunk_end_token: Int32,
     vector: List<Float32>)

``build_embeddings`` keeps the legacy single-vector path so callers
still on the spec 011 surface compile, while
``build_chunked_embeddings`` is the spec 023 entry point used by the
Rust worker's chunked tier1 cosine GEMM.

Default model is ``intfloat/multilingual-e5-large`` (1024-dim,
multilingual, ``normalize_embeddings=True``) — pinned by operator
decision 2026-05-20 after the zero-base simulation follow-up F-2
revealed that two existing pointers (``nc2_matcher.py`` RuntimeError +
``cli/reuse.py`` advisory) named different non-existent commands.

The sentence-transformers import is function-local so this module is
cheap to import without the ``[embed]`` extra installed — the
``ImportError`` only fires when ``_load_encoder`` is actually called.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import polars as pl

from tube_scout.models.reuse_v2 import ChunkSpec
from tube_scout.services.synthetic_ids import is_synthetic_video_id
from tube_scout.storage import parquet_store

DEFAULT_MODEL: str = "intfloat/multilingual-e5-large"
EMBEDDING_DIM: int = 1024

# spec 023 R-1: sliding-window chunk parameters.
DEFAULT_CHUNK_WINDOW: int = 256
DEFAULT_CHUNK_STRIDE: int = 128


class _Encoder(Protocol):
    """Minimal structural type for a sentence-transformers encoder.

    Both the real ``SentenceTransformer`` and the test fake satisfy this.
    """

    def encode(
        self,
        texts: list[str] | str,
        *,
        normalize_embeddings: bool = True,
        batch_size: int = 32,
        show_progress_bar: bool = False,
    ) -> Any: ...


def _load_encoder(model_name: str) -> _Encoder:
    """Lazy-load sentence-transformers and instantiate the encoder.

    Args:
        model_name: HuggingFace model identifier.

    Returns:
        A ``SentenceTransformer`` instance ready to ``encode``.

    Raises:
        ImportError: If the ``[embed]`` extra is not installed; the
            message points at the exact ``uv sync`` recipe so the
            operator can recover without reading source.
    """
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as e:
        raise ImportError(
            "sentence-transformers is required for `tube-scout content embed`"
            " — install with `uv sync --extra embed` (or `--all-extras`)."
        ) from e
    return SentenceTransformer(model_name)  # type: ignore[return-value]


def _read_transcripts(transcripts_dir: Path) -> list[tuple[str, str]]:
    """Read spec 013 transcript JSONs and return per-video text.

    Args:
        transcripts_dir: Directory containing one ``<video_id>.json``
            per video, in the schema written by ``services.asr``.

    Returns:
        List of ``(video_id, concatenated_segment_text)`` ordered by
        filename so the output parquet is deterministic.

    Raises:
        ValueError: If a transcript is malformed, missing ``video_id``,
            or has no usable segment text.
    """
    out: list[tuple[str, str]] = []
    for fp in sorted(transcripts_dir.glob("*.json")):
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ValueError(f"malformed transcript JSON at {fp}: {e}") from e

        video_id = d.get("video_id")
        if not isinstance(video_id, str) or not video_id:
            raise ValueError(f"transcript {fp} missing 'video_id'")

        # Skip operator-seeded synthetic fixtures so they never enter the
        # embeddings parquet and contaminate real analysis (spec 024 audit).
        if is_synthetic_video_id(video_id):
            continue

        segments = d.get("segments") or []
        parts: list[str] = []
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            t = seg.get("text")
            if isinstance(t, str) and t.strip():
                parts.append(t.strip())

        full = " ".join(parts)
        if not full:
            raise ValueError(f"transcript {fp} has no usable segment text")
        out.append((video_id, full))
    return out


def _vector_to_list(vec: Any) -> list[float]:
    """Coerce one encoded row (numpy array or list) to a plain list[float]."""
    if hasattr(vec, "tolist"):
        return [float(x) for x in vec.tolist()]
    return [float(x) for x in vec]


def build_embeddings(
    transcripts_dir: Path,
    output_path: Path,
    *,
    model_name: str = DEFAULT_MODEL,
    force: bool = False,
) -> dict[str, int]:
    """Build the embeddings parquet for one department's transcripts.

    Args:
        transcripts_dir: Source directory of per-video transcript JSONs.
        output_path: Target ``embeddings.parquet`` path.
        model_name: HuggingFace model identifier. Defaults to
            ``DEFAULT_MODEL`` so the operator-pinned model is the path
            of least resistance.
        force: When False and the existing parquet already covers every
            input ``video_id``, return without rewriting. When True,
            always re-encode and overwrite.

    Returns:
        ``{"total": N, "encoded": K, "skipped": 0|1}`` — ``encoded``
        equals ``N`` on a real run and ``0`` on the idempotent skip
        branch.

    Raises:
        FileNotFoundError: If ``transcripts_dir`` does not exist.
        ValueError: If no transcripts are found or any one is malformed.
    """
    if not transcripts_dir.is_dir():
        raise FileNotFoundError(
            f"transcripts directory not found: {transcripts_dir}"
        )

    items = _read_transcripts(transcripts_dir)
    total = len(items)
    if total == 0:
        raise ValueError(f"no transcripts found under {transcripts_dir}")

    if not force and output_path.exists():
        existing = parquet_store.read_parquet(output_path)
        if existing is not None and "video_id" in existing.columns:
            existing_ids = set(existing["video_id"].to_list())
            input_ids = {vid for vid, _ in items}
            if input_ids.issubset(existing_ids):
                return {"total": total, "encoded": 0, "skipped": 1}

    # E5 family convention: passages are prefixed with "passage: " so
    # the encoder uses the symmetric-passage representation. This is
    # required for the model's reported cosine semantics to hold.
    prefixed = [f"passage: {text}" for _, text in items]

    encoder = _load_encoder(model_name)
    raw = encoder.encode(
        prefixed,
        normalize_embeddings=True,
        batch_size=8,
        show_progress_bar=False,
    )

    rows = [
        {"video_id": vid, "embedding": _vector_to_list(vec)}
        for (vid, _), vec in zip(items, raw, strict=True)
    ]

    df = pl.DataFrame(
        rows,
        schema={"video_id": pl.Utf8, "embedding": pl.List(pl.Float64)},
    )
    parquet_store.write_parquet(output_path, df)
    return {"total": total, "encoded": total, "skipped": 0}


# ---------------------------------------------------------------------------
# Spec 023 chunked embedding pipeline (R-1, T023)
# ---------------------------------------------------------------------------


def chunk_caption_tokens(
    tokens: list[int],
    window: int = DEFAULT_CHUNK_WINDOW,
    stride: int = DEFAULT_CHUNK_STRIDE,
) -> Iterator[tuple[int, int]]:
    """Yield ``(start, end)`` token indices for sliding chunks.

    Implements spec 023 R-1 sliding-window chunking with overlap. Empty
    token streams yield no chunks (caller treats the video as
    "no caption signal"). Short streams (``len(tokens) <= window``)
    yield exactly one chunk spanning the whole range.

    Args:
        tokens: Tokenized caption (SentencePiece IDs from e5-large).
        window: Chunk size in tokens (default 256).
        stride: Stride between consecutive chunks (default 128).

    Yields:
        ``(start, end)`` integer indices with
        ``0 <= start < end <= len(tokens)`` and
        ``end - start <= window``. Last yielded chunk always reaches
        ``len(tokens)`` exactly when the stream is non-empty.
    """
    if not tokens:
        return
    n = len(tokens)
    if n <= window:
        yield (0, n)
        return
    start = 0
    while start < n:
        end = min(start + window, n)
        yield (start, end)
        if end == n:
            break
        start += stride


def encode_video_chunks(
    video_id: str,
    text: str,
    department: str,
    encoder: Any,
    *,
    window: int = DEFAULT_CHUNK_WINDOW,
    stride: int = DEFAULT_CHUNK_STRIDE,
) -> list[ChunkSpec]:
    """Encode a single video's caption text into one ``ChunkSpec`` per chunk.

    R-1 boundary: token stream is sliced into overlapping chunks,
    each chunk is encoded with the ``"passage: "`` prefix that
    multilingual-e5-large requires for its cosine semantics to hold,
    and a 1024-dim ``ChunkSpec`` row is produced per chunk.

    Args:
        video_id: Composite-PK left field.
        text: Caption text already concatenated across segments.
        department: spec 020 권위 alias (composite-PK metadata).
        encoder: A sentence-transformers-compatible encoder; must
            expose ``encoder.tokenizer.encode`` /
            ``encoder.tokenizer.decode`` and an ``encode(list[str])``
            returning an iterable of 1024-dim vectors.
        window: Chunk size in tokens (R-1 default 256).
        stride: Stride between consecutive chunks (R-1 default 128).

    Returns:
        A list of :class:`ChunkSpec` rows in chunk_index order. Empty
        when the encoded token stream is empty (the video is skipped
        downstream — FR-A-3 None-signal handling).
    """
    tokens: list[int] = encoder.tokenizer.encode(text, add_special_tokens=False)
    chunks = list(chunk_caption_tokens(tokens, window=window, stride=stride))
    if not chunks:
        return []

    chunk_texts: list[str] = []
    for s, e in chunks:
        # The decoded substring keeps the original token surface so the
        # encoder lands on the correct passage representation; the
        # ``passage: `` prefix is the e5-large convention preserved
        # from spec 011 (`reuse_embed.py:175-180`).
        chunk_texts.append("passage: " + encoder.tokenizer.decode(tokens[s:e]))

    vectors = encoder.encode(
        chunk_texts,
        batch_size=8,
        show_progress_bar=False,
    )

    out: list[ChunkSpec] = []
    for idx, ((s, e), vec) in enumerate(zip(chunks, vectors, strict=True)):
        out.append(
            ChunkSpec(
                video_id=video_id,
                chunk_index=idx,
                department=department,
                chunk_start_token=s,
                chunk_end_token=e,
                vector=_vector_to_list(vec),
            )
        )
    return out


_CHUNKED_PARQUET_SCHEMA: dict[str, Any] = {
    "video_id": pl.Utf8,
    "chunk_index": pl.Int32,
    "department": pl.Utf8,
    "chunk_start_token": pl.Int32,
    "chunk_end_token": pl.Int32,
    "vector": pl.List(pl.Float32),
    "computed_at": pl.Datetime(time_unit="ms"),
}


def write_chunked_parquet(
    output_path: Path,
    chunks: list[ChunkSpec],
    *,
    computed_at: datetime | None = None,
) -> None:
    """Write spec 023 chunked embeddings to ``output_path`` (R-1).

    Args:
        output_path: Destination parquet path (parent directory is
            created if missing).
        chunks: All chunk rows for the department; order is preserved.
        computed_at: Optional UTC timestamp; defaults to
            :func:`datetime.now(UTC)` so a fresh write is observable
            against the ``computed_at`` column.
    """
    ts = (computed_at or datetime.now(UTC)).replace(tzinfo=None)
    rows = [
        {
            "video_id": c.video_id,
            "chunk_index": c.chunk_index,
            "department": c.department,
            "chunk_start_token": c.chunk_start_token,
            "chunk_end_token": c.chunk_end_token,
            "vector": [float(x) for x in c.vector],
            "computed_at": ts,
        }
        for c in chunks
    ]
    df = pl.DataFrame(rows, schema=_CHUNKED_PARQUET_SCHEMA)
    parquet_store.write_parquet(output_path, df)


def build_chunked_embeddings(
    transcripts_dir: Path,
    output_path: Path,
    department: str,
    *,
    model_name: str = DEFAULT_MODEL,
    force: bool = False,
) -> dict[str, int]:
    """Build the spec 023 chunked embeddings parquet for one department.

    Args:
        transcripts_dir: Source directory of per-video transcript JSONs.
        output_path: Target ``embeddings.parquet`` path.
        department: spec 020 권위 alias propagated into every chunk row.
        model_name: HuggingFace model identifier. Defaults to
            :data:`DEFAULT_MODEL` (multilingual-e5-large).
        force: When False and the existing parquet already carries the
            ``chunk_index`` column for every input ``video_id``, return
            without rewriting. When True, always re-encode and overwrite.

    Returns:
        ``{"total": N_videos, "encoded": K_videos, "chunks": N_chunks,
        "skipped": 0|1}``.

    Raises:
        FileNotFoundError: If ``transcripts_dir`` does not exist.
        ValueError: If no transcripts are found or any one is malformed.
    """
    if not transcripts_dir.is_dir():
        raise FileNotFoundError(
            f"transcripts directory not found: {transcripts_dir}"
        )

    items = _read_transcripts(transcripts_dir)
    total = len(items)
    if total == 0:
        raise ValueError(f"no transcripts found under {transcripts_dir}")

    if not force and output_path.exists():
        existing = parquet_store.read_parquet(output_path)
        if (
            existing is not None
            and "video_id" in existing.columns
            and "chunk_index" in existing.columns
        ):
            existing_ids = set(existing["video_id"].to_list())
            input_ids = {vid for vid, _ in items}
            if input_ids.issubset(existing_ids):
                return {
                    "total": total,
                    "encoded": 0,
                    "chunks": existing.height,
                    "skipped": 1,
                }

    encoder = _load_encoder(model_name)

    all_chunks: list[ChunkSpec] = []
    for vid, text in items:
        all_chunks.extend(
            encode_video_chunks(
                video_id=vid,
                text=text,
                department=department,
                encoder=encoder,
            )
        )

    write_chunked_parquet(output_path, all_chunks)
    return {
        "total": total,
        "encoded": total,
        "chunks": len(all_chunks),
        "skipped": 0,
    }
