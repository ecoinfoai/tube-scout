"""Synthetic department fixture for the incremental ``input_incomplete`` case.

T051 (RED) introduces this fixture so the integration test for
``tube-scout reuse analyze --since <cutoff>`` can exercise the
FR-008 / spec.md acceptance scenario 2 path where some "new" videos
were added after the cutoff but are missing the embedding *or*
fingerprint they need to be evaluated.

Layout produced by :func:`build_dept_mini_incomplete` (spec 020 F-4
권위 경로):

.. code-block:: text

    <root>/
      data/
        dept_mini_incomplete/
          02_analyze/
            content/
              content_reuse.db    # SQLite v5 (migrated from minimal v4 seed)
            reuse/
              embeddings.parquet  # 6 video_ids x 1024-dim Float64 list
                                  #   = 5 existing + 1 complete-new
                                  #   (vid_7 is omitted on purpose)

Seed semantics:

* ``vid_1 .. vid_5`` are the "existing" pool with ``ingested_at``
  *before* :data:`CUTOFF_ISO`. All five have embeddings AND fingerprints.
* ``vid_6`` and ``vid_7`` are "new" — ``ingested_at`` *after* the
  cutoff.
* ``vid_6`` is the *complete* new video: embedding + fingerprint
  present (it must not be excluded from the run).
* ``vid_7`` is the *incomplete* new video: a fingerprint row is
  written, but the embeddings Parquet *intentionally* skips it. This
  is the row FR-008 requires the worker to surface as an excluded
  video and to flip the run to ``status='partial'``,
  ``reason='input_incomplete'``, ``resumable=0`` (data-model.md §"reason
  코드", cli-commands.md §1.1 exit 4).

References:
    specs/019-reuse-rust-worker/spec.md FR-008 + US2 acceptance
        scenario 2.
    specs/019-reuse-rust-worker/contracts/worker-protocol.md §5
        (exit 4 → partial / input_incomplete / resumable=0).
    specs/019-reuse-rust-worker/contracts/cli-commands.md §1.1
        (exit 4 surface) + §3 (audit ``excluded_videos`` field).
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Final

import polars as pl

from tube_scout.storage.migrate import migrate_to_v5

# ─── Public API ────────────────────────────────────────────────────────────

DEPT_ALIAS: Final[str] = "dept_mini_incomplete"
EMBEDDING_DIM: Final[int] = 1024

#: ``ingested_at`` cutoff: anything strictly < this string is "existing",
#: anything >= this string is "new" (FR-006).
CUTOFF_ISO: Final[str] = "2026-05-10T00:00:00+00:00"

#: ``--since`` flag the test passes to the CLI; date-only form is
#: accepted by cli-commands.md §2.
CUTOFF_DATE: Final[str] = "2026-05-10"

EXISTING_VIDEO_IDS: Final[tuple[str, ...]] = (
    "vid_1",
    "vid_2",
    "vid_3",
    "vid_4",
    "vid_5",
)
NEW_VIDEO_IDS: Final[tuple[str, ...]] = ("vid_6", "vid_7")

#: ``vid_7`` is intentionally absent from the embeddings Parquet — this
#: is the video the worker MUST surface as excluded under FR-008.
INCOMPLETE_VIDEO_ID: Final[str] = "vid_7"

#: Every video that ends up in the embeddings Parquet (5 existing + the
#: single *complete* new video). Excludes :data:`INCOMPLETE_VIDEO_ID`.
EMBEDDED_VIDEO_IDS: Final[tuple[str, ...]] = (
    *EXISTING_VIDEO_IDS,
    "vid_6",
)

#: ``ingested_at`` timestamp for the existing pool — strictly before
#: :data:`CUTOFF_ISO`.
EXISTING_INGESTED_AT: Final[str] = "2026-05-01T00:00:00+00:00"

#: ``ingested_at`` for the new pool — strictly at-or-after the cutoff
#: so :func:`list_new_videos` will return them.
NEW_INGESTED_AT: Final[str] = "2026-05-15T00:00:00+00:00"


def build_dept_mini_incomplete(root: Path) -> Path:
    """Materialise the ``dept_mini_incomplete`` synthetic fixture.

    Creates ``<root>/data/dept_mini_incomplete/02_analyze/content/
    content_reuse.db`` (spec 020 F-4 권위 경로) plus ``<root>/data/
    dept_mini_incomplete/02_analyze/reuse/embeddings.parquet`` (spec
    011 baseline) as described in the module docstring.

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
    """Create a v4-shaped DB with 7 videos + fingerprints, then migrate to v5.

    All 7 videos receive a fingerprint and a processing_status row. Only
    ``vid_7`` is omitted from the embeddings Parquet, so the worker
    (T054) will detect the missing embedding as the trigger for FR-008.
    """
    if db_path.exists():
        db_path.unlink()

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

        all_videos: tuple[tuple[str, str], ...] = tuple(
            (vid, EXISTING_INGESTED_AT) for vid in EXISTING_VIDEO_IDS
        ) + tuple((vid, NEW_INGESTED_AT) for vid in NEW_VIDEO_IDS)

        for video_id, ingested_at in all_videos:
            conn.execute(
                "INSERT INTO video_metadata (video_id, title, ingested_at) "
                "VALUES (?, ?, ?)",
                (video_id, f"Title for {video_id}", ingested_at),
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

    All seven videos receive distinct fingerprints so no spurious tier-1
    matches occur — the only signal under test is FR-008's missing-
    embedding detection.
    """
    seed = int.from_bytes(
        hashlib.sha256(video_id.encode("utf-8")).digest()[:4], "big"
    )
    raw = bytearray(64)
    for i in range(64):
        raw[i] = (seed >> (i % 24)) & 0xFF
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
    return bytes(raw)


def _write_embeddings_parquet(path: Path) -> None:
    """Write the embeddings parquet, *skipping* :data:`INCOMPLETE_VIDEO_ID`.

    Schema matches the layout consumed by the Rust worker
    (``rust/crates/tube-scout-core/src/parquet_io.rs``): ``video_id:
    Utf8, embedding: List(Float64)``.
    """
    if path.exists():
        path.unlink()

    embeddings = [_embedding_for(video_id) for video_id in EMBEDDED_VIDEO_IDS]
    df = pl.DataFrame(
        {
            "video_id": list(EMBEDDED_VIDEO_IDS),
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

    All embeddings are distinct so no spurious tier-1 matches confound
    the FR-008 assertion.
    """
    state = int.from_bytes(
        hashlib.sha256(video_id.encode("utf-8")).digest()[:4], "big"
    )
    out: list[float] = []
    for _ in range(EMBEDDING_DIM):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        out.append(((state / 0x7FFFFFFF) * 2.0) - 1.0)
    return out


__all__ = [
    "CUTOFF_DATE",
    "CUTOFF_ISO",
    "DEPT_ALIAS",
    "EMBEDDED_VIDEO_IDS",
    "EMBEDDING_DIM",
    "EXISTING_INGESTED_AT",
    "EXISTING_VIDEO_IDS",
    "INCOMPLETE_VIDEO_ID",
    "NEW_INGESTED_AT",
    "NEW_VIDEO_IDS",
    "build_dept_mini_incomplete",
]
