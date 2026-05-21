"""Caption-to-embedding service for spec 011/019 reuse detection.

Reads spec 013 transcript JSONs from
``data/<alias>/02_analyze/transcripts/*.json`` and writes the embeddings
parquet at ``data/<alias>/02_analyze/reuse/embeddings.parquet`` with the
schema consumed by ``services.nc2_matcher`` and the spec 019 Rust reuse
worker:

    (video_id: Utf8, embedding: List<Float64>)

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
from pathlib import Path
from typing import Any, Protocol

import polars as pl

from tube_scout.storage import parquet_store

DEFAULT_MODEL: str = "intfloat/multilingual-e5-large"
EMBEDDING_DIM: int = 1024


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
