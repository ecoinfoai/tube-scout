"""Synthetic 5-video department fixture for spec 019 reuse analysis tests.

T034 (RED) introduces this builder so the integration test for
``tube-scout reuse analyze`` can run end-to-end against deterministic
inputs without depending on a real Takeout archive.

Layout produced by :func:`build_dept_mini` (spec 020 F-4 권위 경로):

.. code-block:: text

    <root>/
      data/
        dept_mini/
          02_analyze/
            content/
              content_reuse.db    # SQLite v5 (migrated from minimal v4 seed)
            reuse/
              embeddings.parquet  # 5 video_ids x 1024-dim Float64 list

Schema notes:

* The v4 seed mirrors the minimal layout used by
  ``tests/unit/test_reuse_migration_v5.py`` — only the tables that the
  v5 boundary check requires, plus ``video_a_id`` / ``video_b_id`` /
  ``audio_fingerprint`` / ``video_metadata`` / ``channel_metadata`` so
  the reuse worker can pull metadata and fingerprint blobs.
* ``vid_2`` and ``vid_4`` are seeded as the "known duplicate" pair:
  their embeddings are identical and their chromaprint fingerprints
  share all bits (hamming distance 0). The integration test asserts
  this pair lands as ``confidence='high'`` after analysis.
* All other pairs are random orthogonal vectors with fingerprints that
  diverge by ~50% bits, well above any reasonable hamming threshold.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import polars as pl

from tube_scout.storage.migrate import migrate_to_v5

# ─── Public API ────────────────────────────────────────────────────────────

DEPT_ALIAS: Final[str] = "dept_mini"
EMBEDDING_DIM: Final[int] = 1024
VIDEO_IDS: Final[tuple[str, ...]] = ("vid_1", "vid_2", "vid_3", "vid_4", "vid_5")

# The known-duplicate pair the integration test asserts on.
DUPLICATE_PAIR: Final[tuple[str, str]] = ("vid_2", "vid_4")


def build_dept_mini(root: Path) -> Path:
    """Materialise the ``dept_mini`` synthetic fixture under ``root``.

    Creates ``<root>/data/dept_mini/02_analyze/content/content_reuse.db``
    (spec 020 F-4 권위 경로) and ``<root>/data/dept_mini/02_analyze/
    reuse/embeddings.parquet`` (spec 011 baseline) as described in the
    module docstring.

    Args:
        root: Directory under which the ``data/`` tree is created. Must
            already exist.

    Returns:
        The ``<root>/data`` path so callers can pass it straight to
        ``--data-dir`` on the CLI under test.

    Raises:
        TypeError: ``root`` is not a :class:`pathlib.Path`.
        FileNotFoundError: ``root`` does not exist.
    """
    if not isinstance(root, Path):
        raise TypeError(f"root must be a Path, got {type(root).__name__}")
    if not root.exists():
        raise FileNotFoundError(f"fixture root does not exist: {root}")

    data_root = root / "data"
    content_dir = data_root / DEPT_ALIAS / "02_analyze" / "content"
    reuse_dir = data_root / DEPT_ALIAS / "02_analyze" / "reuse"
    content_dir.mkdir(parents=True, exist_ok=True)
    reuse_dir.mkdir(parents=True, exist_ok=True)

    db_path = content_dir / "content_reuse.db"
    parquet_path = reuse_dir / "embeddings.parquet"

    _seed_v4_then_migrate(db_path)
    _write_embeddings_parquet(parquet_path)

    return data_root


# ─── Internal helpers ─────────────────────────────────────────────────────


def _seed_v4_then_migrate(db_path: Path) -> None:
    """Create a v4-shaped DB with 5 videos + fingerprints, then migrate to v5.

    Layout intentionally mirrors ``tests/unit/test_reuse_migration_v5.py``
    ``_seed_v4`` so the v5 migration runner accepts the file.
    """
    if db_path.exists():
        db_path.unlink()

    now = datetime.now(UTC).isoformat()

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE _schema_version (
                spec       TEXT NOT NULL,
                version    TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                PRIMARY KEY (spec, version)
            );
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-018', 'v1', datetime('now'));

            CREATE TABLE channel_metadata (
                alias TEXT PRIMARY KEY
            );

            CREATE TABLE video_metadata (
                video_id    TEXT PRIMARY KEY,
                title       TEXT,
                ingested_at TEXT
            );

            CREATE TABLE audio_fingerprint (
                video_id    TEXT PRIMARY KEY,
                fingerprint BLOB,
                duration    REAL
            );

            CREATE TABLE processing_status (
                video_id TEXT PRIMARY KEY,
                status   TEXT NOT NULL
            );

            CREATE TABLE quality_results (
                video_id TEXT PRIMARY KEY,
                flags    TEXT
            );

            CREATE TABLE comparison_results (
                video_a_id           TEXT NOT NULL,
                video_b_id           TEXT NOT NULL,
                i2_cosine_similarity REAL,
                audio_fp_hamming     INTEGER,
                PRIMARY KEY (video_a_id, video_b_id)
            );
            """
        )

        conn.execute(
            "INSERT INTO channel_metadata (alias) VALUES (?)",
            (DEPT_ALIAS,),
        )

        for video_id in VIDEO_IDS:
            conn.execute(
                "INSERT INTO video_metadata (video_id, title, ingested_at) "
                "VALUES (?, ?, ?)",
                (video_id, f"Title for {video_id}", now),
            )
            conn.execute(
                "INSERT INTO processing_status (video_id, status) VALUES (?, ?)",
                (video_id, "ingested"),
            )
            conn.execute(
                "INSERT INTO audio_fingerprint "
                "(video_id, fingerprint, duration) "
                "VALUES (?, ?, ?)",
                (video_id, _fingerprint_for(video_id), 600.0),
            )

        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(db_path)


def _fingerprint_for(video_id: str) -> bytes:
    """Return a deterministic 64-byte chromaprint blob for ``video_id``.

    ``vid_2`` and ``vid_4`` share the exact same fingerprint bytes so the
    pair lands at hamming distance 0 — far below any reasonable
    ``--fp-distance-threshold`` (default 50) and therefore guaranteed to
    pass tier 1 in the integration test.
    """
    bucket = "duplicate" if video_id in DUPLICATE_PAIR else video_id
    seed = int.from_bytes(
        hashlib.sha256(bucket.encode("utf-8")).digest()[:4], "big"
    )
    raw = bytearray(64)
    for i in range(64):
        raw[i] = (seed >> (i % 24)) & 0xFF
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
    return bytes(raw)


def _write_embeddings_parquet(path: Path) -> None:
    """Write the 5-video embeddings parquet with the duplicate pair seeded.

    Schema: ``video_id: Utf8, embedding: List(Float64)`` — matches the
    layout that ``rust/crates/tube-scout-core/src/parquet_io.rs``
    ``load_embeddings`` expects.
    """
    if path.exists():
        path.unlink()

    embeddings = [_embedding_for(video_id) for video_id in VIDEO_IDS]
    df = pl.DataFrame(
        {
            "video_id": list(VIDEO_IDS),
            "embedding": embeddings,
        },
        schema={
            "video_id": pl.Utf8,
            "embedding": pl.List(pl.Float64),
        },
    )
    df.write_parquet(path)


def _embedding_for(video_id: str) -> list[float]:
    """Return a deterministic 1024-dim embedding for ``video_id``.

    ``vid_2`` and ``vid_4`` are emitted with the exact same vector so
    their cosine similarity is ``1.0`` and the pair is guaranteed to
    pass tier 1 (default ``--cosine-threshold`` 0.55).
    """
    # Reuse the same embedding for vid_2 and vid_4 so cosine == 1.0.
    bucket = "duplicate" if video_id in DUPLICATE_PAIR else video_id

    # Linear congruential generator keeps the fixture reproducible
    # without relying on numpy / random module state.
    state = int.from_bytes(
        hashlib.sha256(bucket.encode("utf-8")).digest()[:4], "big"
    )
    out: list[float] = []
    for _ in range(EMBEDDING_DIM):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        # Scale into roughly [-1.0, 1.0] so the dot products are well-
        # conditioned without dominating any single dimension.
        out.append(((state / 0x7FFFFFFF) * 2.0) - 1.0)
    return out


__all__ = [
    "DEPT_ALIAS",
    "DUPLICATE_PAIR",
    "EMBEDDING_DIM",
    "VIDEO_IDS",
    "build_dept_mini",
]
