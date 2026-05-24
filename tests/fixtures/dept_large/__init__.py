"""Synthetic large-department fixture for spec 019 crash-recovery testing.

T059 (RED) introduces this builder so the integration test for the
SIGKILL + resume path of ``tube-scout reuse analyze`` can rely on a
worker invocation that takes long enough to be reliably killable
mid-run. The 5-video :mod:`tests.fixtures.dept_mini` fixture finishes
in ~6 ms on a release-mode worker, which is far below any realistic
kill window — see the timing notes in ``specs/019-reuse-rust-worker/
contracts/worker-protocol.md §6`` (SIGKILL bypasses the worker's
handler so the orchestrator owns the recovery UPDATE).

Layout produced by :func:`build_dept_large` (spec 020 F-4 권위 경로):

.. code-block:: text

    <root>/
      data/
        dept_large/
          02_analyze/
            content/
              content_reuse.db    # SQLite v5 (migrated from minimal v4 seed)
            reuse/
              embeddings.parquet  # N video_ids x 1024-dim Float64 list

Seed semantics:

* The pool has :data:`VIDEO_COUNT` videos with deterministic 1024-dim
  embeddings and 64-byte chromaprint fingerprints. All vectors are
  orthogonal-ish (LCG-derived) so no pair passes tier 1 — the test
  asserts on the *run-level* state (status / reason / resumable /
  checkpoint row), not on pair-level confidence labels.
* The fixture is intentionally large enough that the worker spends
  hundreds of ms in tier 2's batch loop, giving the SIGKILL poller
  enough budget to (a) see ``phase="tier2"`` with ``done > 0`` from
  the worker stdout passthrough and (b) locate the worker PID via
  ``/proc/<py-pid>/task/<py-pid>/children`` before the run completes.

References:
    specs/019-reuse-rust-worker/spec.md US3 acceptance scenarios 1+2.
    specs/019-reuse-rust-worker/contracts/worker-protocol.md §5 + §6
        (SIGKILL/SIGSEGV recovery UPDATE owned by the orchestrator,
        signal handler ownership inside the worker).
    specs/019-reuse-rust-worker/data-model.md §"Reuse Checkpoint"
        (last_completed_pair_idx semantics for the resume flow).
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Final

import polars as pl

from tube_scout.storage.migrate import migrate_to_v5

# ─── Public API ────────────────────────────────────────────────────────────

DEPT_ALIAS: Final[str] = "dept_large"
EMBEDDING_DIM: Final[int] = 1024

#: Number of synthetic videos. C(300, 2) = 44_850 pairs — enough to
#: trigger at least 40 checkpoint commits at the default 1024-pair
#: cadence (research.md §10) and to keep the worker busy for several
#: hundred milliseconds even in release mode, which is the budget the
#: SIGKILL poller relies on.
VIDEO_COUNT: Final[int] = 300

#: Lex-sorted video id list. The Rust worker's :type:`PairIterator`
#: relies on lex-sort for deterministic pair ordering across resume
#: invocations (worker-protocol.md §7 NON-NEGOTIABLE invariant), so the
#: fixture matches the canonicalization here.
VIDEO_IDS: Final[tuple[str, ...]] = tuple(f"vid_{i:04d}" for i in range(VIDEO_COUNT))

#: Total nC2 pair count derived from :data:`VIDEO_COUNT`. Exposed so
#: tests can compute expected ``comparison_results`` row counts without
#: re-deriving the formula.
TOTAL_PAIRS: Final[int] = VIDEO_COUNT * (VIDEO_COUNT - 1) // 2


def build_dept_large(root: Path) -> Path:
    """Materialise the ``dept_large`` synthetic fixture under ``root``.

    Creates ``<root>/data/dept_large/02_analyze/content/
    content_reuse.db`` (spec 020 F-4 권위 경로) plus ``<root>/data/
    dept_large/02_analyze/reuse/embeddings.parquet`` (spec 011 baseline)
    as described in the module docstring.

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
    """Create a v4-shaped DB with ``VIDEO_COUNT`` videos, then migrate to v5.

    Layout mirrors ``tests/fixtures/dept_mini`` so the v5 migration
    runner accepts the file. Every video receives a fingerprint and a
    ``processing_status`` row so the worker sees a complete input set
    (no FR-008 exclusions).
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

        ingested_at = "2026-05-01T00:00:00+00:00"
        for video_id in VIDEO_IDS:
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

    Every video gets its own seed so no pair lands at hamming distance
    below the default threshold of 50 — the only thing under test in
    T059 is the run-level checkpoint/resume contract.
    """
    seed = int.from_bytes(
        hashlib.sha256(video_id.encode("utf-8")).digest()[:4], "big"
    )
    raw = bytearray(64)
    state = seed
    for i in range(64):
        raw[i] = (state >> (i % 24)) & 0xFF
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
    return bytes(raw)


def _write_embeddings_parquet(path: Path) -> None:
    """Write the embeddings parquet for the full ``VIDEO_IDS`` pool.

    Schema: ``video_id: Utf8, chunk_index: Int32, vector: List(Float64)``
    — the spec 023 chunked layout consumed by
    ``rust/crates/tube-scout-core/src/parquet_io.rs::
    load_chunked_embeddings``. One chunk per video keeps the perf
    fixture deterministic without inflating the cosine-grid work.
    """
    if path.exists():
        path.unlink()

    embeddings = [_embedding_for(video_id) for video_id in VIDEO_IDS]
    df = pl.DataFrame(
        {
            "video_id": list(VIDEO_IDS),
            "chunk_index": [0] * len(VIDEO_IDS),
            "vector": embeddings,
        },
        schema={
            "video_id": pl.Utf8,
            "chunk_index": pl.Int32,
            "vector": pl.List(pl.Float64),
        },
    )
    df.write_parquet(path)


def _embedding_for(video_id: str) -> list[float]:
    """Return a deterministic 1024-dim embedding for ``video_id``.

    Vectors are LCG-derived so pair-level cosine scores stay near zero
    and no pair passes the default ``--cosine-threshold`` of 0.55. The
    fixture intentionally surfaces *zero* tier-2 work so tier-2 is
    dominated by the per-evaluation batch-flush loop the test relies on
    for SIGKILL timing.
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
    "DEPT_ALIAS",
    "EMBEDDING_DIM",
    "TOTAL_PAIRS",
    "VIDEO_COUNT",
    "VIDEO_IDS",
    "build_dept_large",
]
