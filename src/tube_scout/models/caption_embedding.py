"""Caption embedding parquet schema validator (spec 020 E-2, FR-005..FR-008).

Read-only schema check over the polars DataFrame written to
``data/<alias>/02_analyze/reuse/embeddings.parquet`` by
``services.reuse_embed``. The validator is *not* a Pydantic BaseModel —
the embedding store is a columnar parquet, not a row-per-record JSON,
so we validate the frame schema + per-row invariants directly.

Constitution II (Fail-Fast): raises ``ValueError`` on the first
violation with a message naming the offending column / row index, so a
malformed parquet produced by a buggy embedder is rejected before it
contaminates downstream reuse analysis.
"""

from __future__ import annotations

import re

import polars as pl

# Re-export the authoritative constants defined by ``services.reuse_embed``
# so that downstream callers (Phase 8 wrapper code) can import them from a
# single ``models.caption_embedding`` namespace without pulling in the
# heavy ``[embed]`` extra. The values must agree — assertion below.
from tube_scout.services.reuse_embed import (
    DEFAULT_MODEL as _SERVICE_DEFAULT_MODEL,
)
from tube_scout.services.reuse_embed import (
    EMBEDDING_DIM as _SERVICE_EMBEDDING_DIM,
)

EMBEDDING_DIM: int = _SERVICE_EMBEDDING_DIM
DEFAULT_MODEL: str = _SERVICE_DEFAULT_MODEL

# Single-source-of-truth tripwire: keep models.caption_embedding and
# services.reuse_embed locked to the same values. A future commit that
# changes one without the other trips this at import time. Uses
# ``if … raise RuntimeError`` rather than ``assert`` so the check
# survives ``python -O`` / ``PYTHONOPTIMIZE=1`` stripping (Constitution
# II Fail-Fast: silent drift between the two namespaces is unacceptable
# in any runtime mode).
if EMBEDDING_DIM != 1024:
    raise RuntimeError(
        f"EMBEDDING_DIM must be 1024 per data-model.md E-2, got "
        f"{EMBEDDING_DIM}; services.reuse_embed and "
        "models.caption_embedding have drifted"
    )
if DEFAULT_MODEL != "intfloat/multilingual-e5-large":
    raise RuntimeError(
        "DEFAULT_MODEL must be intfloat/multilingual-e5-large per "
        f"data-model.md E-2, got {DEFAULT_MODEL!r}; "
        "services.reuse_embed and models.caption_embedding have drifted"
    )

ALLOWED_CAPTION_SOURCES: frozenset[str] = frozenset(
    {"takeout", "asr", "youtube_api"}
)

# 64-char lowercase hex digest (sha256). Pinned to lowercase to match the
# ``hashlib.sha256(...).hexdigest()`` output that services.reuse_embed
# produces; mixed-case digests indicate a different hashing pipeline and
# are rejected so downstream idempotent checks stay deterministic.
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

_EXPECTED_SCHEMA: dict[str, pl.DataType] = {
    "video_id": pl.Utf8,
    "language": pl.Utf8,
    "embedding": pl.List(pl.Float64),
    "model_name": pl.Utf8,
    "caption_source": pl.Utf8,
    "text_hash": pl.Utf8,
    "created_at": pl.Datetime,
}


def validate_caption_embedding_frame(df: pl.DataFrame) -> None:
    """Validate the caption-embedding parquet schema + per-row invariants.

    Args:
        df: polars DataFrame loaded from ``embeddings.parquet``.

    Raises:
        ValueError: On the first violation encountered. The message names
            the offending column (and row index when applicable) so the
            operator can locate the bad row in the parquet quickly.

    The checks, in order:

    1. Required columns are all present (data-model.md E-2 column list).
    2. Each column has the expected polars dtype.
    3. Every ``embedding`` row is a list of length :data:`EMBEDDING_DIM`.
    4. Every ``caption_source`` value is one of
       :data:`ALLOWED_CAPTION_SOURCES`.
    5. Every ``text_hash`` is a 64-character lowercase hex digest.
    """
    for column in _EXPECTED_SCHEMA:
        if column not in df.columns:
            raise ValueError(
                f"missing required column {column!r} in caption embedding frame"
            )

    for column, expected_dtype in _EXPECTED_SCHEMA.items():
        actual_dtype = df.schema[column]
        # polars >= 1.0 normalizes parameterized dtypes so the bare class
        # ``pl.Datetime`` compares equal to ``pl.Datetime(time_unit='us')``
        # and ``pl.List(pl.Float64)`` compares equal to itself. The
        # ``test_dtype_naive_equality_holds_for_all_expected_types`` test
        # locks this assumption to the pinned polars version.
        if actual_dtype != expected_dtype:
            raise ValueError(
                f"column {column!r} has wrong type: expected {expected_dtype}, "
                f"got {actual_dtype}"
            )

    embeddings = df.get_column("embedding").to_list()
    for idx, vec in enumerate(embeddings):
        if vec is None or len(vec) != EMBEDDING_DIM:
            actual = "None" if vec is None else len(vec)
            raise ValueError(
                f"embedding length mismatch at row {idx}: expected "
                f"{EMBEDDING_DIM}, got {actual}"
            )

    sources = df.get_column("caption_source").to_list()
    for idx, src in enumerate(sources):
        if src not in ALLOWED_CAPTION_SOURCES:
            raise ValueError(
                f"caption_source {src!r} at row {idx} is not one of "
                f"{sorted(ALLOWED_CAPTION_SOURCES)}"
            )

    hashes = df.get_column("text_hash").to_list()
    for idx, h in enumerate(hashes):
        if not isinstance(h, str) or not _SHA256_HEX_RE.fullmatch(h):
            raise ValueError(
                f"text_hash at row {idx} must be a 64-character lowercase "
                f"hex digest (sha256); got {h!r}"
            )


