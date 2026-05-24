"""Sibling fixture: dept_mini extended with K=2 *new* videos for spec 019 US2.

T049 (RED) needs a synthetic department where the operator runs an
incremental ``--since <ts>`` analyze after an initial full run has
already accumulated comparison results. To keep the existing
:mod:`tests.fixtures.dept_mini` invariants stable for T034 / T048 (5
videos exactly, C(5, 2) == 10 pairs, vid_2/vid_4 duplicate pair), this
module ships a *sibling* builder that:

1. Materializes a v5 SQLite DB and embeddings parquet with **7** videos:
   the 5 originals (``vid_1`` … ``vid_5``) at ``ingested_at`` =
   ``2026-05-01T00:00:00+00:00`` and 2 new ones (``vid_6``, ``vid_7``)
   at ``ingested_at`` = ``2026-05-15T00:00:00+00:00``.
2. Pre-seeds a *prior* ``reuse_runs`` row in ``status='success'`` plus
   the C(5, 2) == 10 ``comparison_results`` rows that correspond to the
   pre-existing full run — i.e. simulates "US1 already ran" without
   needing to re-execute the full pipeline inside the test.
3. Exposes the cutoff ``--since`` value
   (``CUTOFF_ISO = "2026-05-10"``) so callers do not stringly-couple
   to the fixture date format.

The 2 new videos use embeddings/fingerprints orthogonal to all others —
the test does not assert on confidence labels for incremental pairs; it
only asserts on (a) ``mode='incremental'``, (b) pair count = K*N + C(K,2)
= 2*5 + 1 = 11, (c) no pair has *both* videos in the pre-existing set,
and (d) status='success'.

References:
    specs/019-reuse-rust-worker/spec.md US2 (FR-006, FR-007).
    specs/019-reuse-rust-worker/contracts/cli-commands.md §1.1 (--since).
    specs/019-reuse-rust-worker/data-model.md §"Reuse Run" (mode/since_ts).
"""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import polars as pl

from tube_scout.storage.content_db import (
    ContentDB,
    migrate_to_v2,
    migrate_to_v3,
    migrate_to_v4,
)
from tube_scout.storage.migrate import migrate_to_v5

# ─── Public API ────────────────────────────────────────────────────────────

DEPT_ALIAS: Final[str] = "dept_mini_inc"
EMBEDDING_DIM: Final[int] = 1024

#: Original 5 videos seeded with the *old* ``ingested_at``.
EXISTING_VIDEO_IDS: Final[tuple[str, ...]] = (
    "vid_1",
    "vid_2",
    "vid_3",
    "vid_4",
    "vid_5",
)

#: 2 new videos seeded with ``ingested_at`` *after* :data:`CUTOFF_ISO`.
NEW_VIDEO_IDS: Final[tuple[str, ...]] = ("vid_6", "vid_7")

#: Full pool used to build embeddings + fingerprints.
ALL_VIDEO_IDS: Final[tuple[str, ...]] = EXISTING_VIDEO_IDS + NEW_VIDEO_IDS

#: ``ingested_at`` timestamp for the 5 originals (pre-cutoff).
EXISTING_INGESTED_AT: Final[str] = "2026-05-01T00:00:00+00:00"

#: ``ingested_at`` timestamp for the 2 new videos (post-cutoff).
NEW_INGESTED_AT: Final[str] = "2026-05-15T00:00:00+00:00"

#: ``--since`` value the test passes on the CLI.
CUTOFF_ISO: Final[str] = "2026-05-10"

#: Pre-seeded full run identifier so tests can distinguish prior vs new run.
PRIOR_RUN_ID: Final[str] = "00000000-0000-4000-8000-000000000001"


def build_dept_mini_incremental(root: Path) -> Path:
    """Materialize the ``dept_mini_inc`` fixture under ``root``.

    Creates ``<root>/data/dept_mini_inc/02_analyze/content/
    content_reuse.db`` (spec 020 F-4 권위 경로) and ``<root>/data/
    dept_mini_inc/02_analyze/reuse/embeddings.parquet`` (spec 011
    baseline), then pre-seeds a successful prior full run (run_id
    :data:`PRIOR_RUN_ID`) so the incremental analyze under test is the
    *second* run on this database.

    Args:
        root: Directory under which the ``data/`` tree is created. Must
            already exist.

    Returns:
        The ``<root>/data`` path so callers can pass it straight to the
        Typer CLI (the CLI resolves ``data/<alias>/`` relative to cwd).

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
    _seed_prior_full_run(db_path)

    return data_root


# ─── Internal helpers ─────────────────────────────────────────────────────


def _seed_v4_then_migrate(db_path: Path) -> None:
    """Build a v4 DB with 7 videos + fingerprints, then migrate to v5.

    Spec 022 F13 carry-over: replay the production
    ``ContentDB + migrate_to_v2 + v3 + v4`` chain so v6 / v7 advance
    cleanly when ``cli/reuse.py`` chains them.
    """
    if db_path.exists():
        db_path.unlink()

    channel_id = f"UC_{DEPT_ALIAS}_synthetic"

    ContentDB(db_path).close()
    migrate_to_v2(db_path)
    migrate_to_v3(db_path)
    migrate_to_v4(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "INSERT INTO channel_metadata "
            "(channel_id, channel_alias, source, ingested_at) "
            "VALUES (?, ?, ?, ?)",
            (channel_id, DEPT_ALIAS, "synthetic", EXISTING_INGESTED_AT),
        )

        for video_id in EXISTING_VIDEO_IDS:
            conn.execute(
                "INSERT INTO video_metadata "
                "(video_id, channel_id, title, duration_seconds, source, "
                "ingested_at) VALUES (?, ?, ?, ?, ?, ?)",
                (video_id, channel_id, f"Title for {video_id}", 600.0,
                 "synthetic", EXISTING_INGESTED_AT),
            )
            conn.execute(
                "INSERT INTO processing_status "
                "(video_id, channel_id, status, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (video_id, channel_id, "collected", EXISTING_INGESTED_AT),
            )
            conn.execute(
                "INSERT INTO audio_fingerprint "
                "(video_id, fingerprint, duration, extracted_at) "
                "VALUES (?, ?, ?, ?)",
                (video_id, _fingerprint_for(video_id), 600.0,
                 EXISTING_INGESTED_AT),
            )

        for video_id in NEW_VIDEO_IDS:
            conn.execute(
                "INSERT INTO video_metadata "
                "(video_id, channel_id, title, duration_seconds, source, "
                "ingested_at) VALUES (?, ?, ?, ?, ?, ?)",
                (video_id, channel_id, f"Title for {video_id}", 600.0,
                 "synthetic", NEW_INGESTED_AT),
            )
            conn.execute(
                "INSERT INTO processing_status "
                "(video_id, channel_id, status, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (video_id, channel_id, "collected", NEW_INGESTED_AT),
            )
            conn.execute(
                "INSERT INTO audio_fingerprint "
                "(video_id, fingerprint, duration, extracted_at) "
                "VALUES (?, ?, ?, ?)",
                (video_id, _fingerprint_for(video_id), 600.0,
                 NEW_INGESTED_AT),
            )

        conn.commit()
    finally:
        conn.close()

    migrate_to_v5(db_path)


def _seed_prior_full_run(db_path: Path) -> None:
    """Insert a fully-successful prior full run + C(5, 2) comparison rows.

    Simulates "US1 already ran on the 5 originals" so the incremental
    call under test is the *second* run on the database. The seeded
    rows are bound to :data:`PRIOR_RUN_ID` so the test can filter the
    new (incremental) run's results without ambiguity.
    """
    started_at = datetime(2026, 5, 2, 0, 0, 0, tzinfo=UTC).isoformat()
    ended_at = datetime(2026, 5, 2, 0, 5, 0, tzinfo=UTC).isoformat()
    evaluated_at = ended_at

    conn = sqlite3.connect(str(db_path))
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO reuse_runs (
                    run_id, department, mode, since_ts,
                    cosine_threshold, fp_distance_threshold,
                    started_at, ended_at, status, reason,
                    resumable, total_pairs_planned, total_pairs_completed,
                    excluded_videos_count, worker_exit_code
                ) VALUES (
                    :run_id, :department, 'full', NULL,
                    0.55, 50,
                    :started_at, :ended_at, 'success', NULL,
                    0, 10, 10,
                    0, 0
                )
                """,
                {
                    "run_id": PRIOR_RUN_ID,
                    "department": DEPT_ALIAS,
                    "started_at": started_at,
                    "ended_at": ended_at,
                },
            )

            for i, a in enumerate(EXISTING_VIDEO_IDS):
                for b in EXISTING_VIDEO_IDS[i + 1 :]:
                    # Spec 022 F13 carry-over: the post-v4 schema makes
                    # source_video_id / target_video_id / created_at NOT
                    # NULL, so seed the legacy spec 011 pair columns to
                    # the same values as the spec 019 video_a_id /
                    # video_b_id pair convention.
                    conn.execute(
                        """
                        INSERT INTO comparison_results (
                            source_video_id, target_video_id,
                            video_a_id, video_b_id,
                            i2_cosine_similarity, audio_fp_hamming,
                            run_id, tier1_cosine_score, tier1_fp_hamming,
                            tier2_evidence_score, span_info_json,
                            confidence, evaluated_at, created_at
                        ) VALUES (
                            :a, :b,
                            :a, :b,
                            0.1, 32,
                            :run_id, 0.1, 32,
                            NULL, NULL, NULL, :evaluated_at, :evaluated_at
                        )
                        """,
                        {
                            "a": a,
                            "b": b,
                            "run_id": PRIOR_RUN_ID,
                            "evaluated_at": evaluated_at,
                        },
                    )
    finally:
        conn.close()


def _fingerprint_for(video_id: str) -> bytes:
    """Return a deterministic 64-byte chromaprint blob for ``video_id``.

    Every video gets its own seed — the incremental fixture intentionally
    has *no* duplicate pairs so the test asserts on pair *counts* rather
    than confidence labels (T034 owns the duplicate-pair semantics).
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
    """Write the 7-video embeddings parquet covering existing + new videos.

    Schema: ``video_id: Utf8, chunk_index: Int32, vector: List(Float64)``
    — the spec 023 chunked layout consumed by
    ``load_chunked_embeddings``. One chunk per video.
    """
    if path.exists():
        path.unlink()

    embeddings = [_embedding_for(video_id) for video_id in ALL_VIDEO_IDS]
    df = pl.DataFrame(
        {
            "video_id": list(ALL_VIDEO_IDS),
            "chunk_index": [0] * len(ALL_VIDEO_IDS),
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

    No duplicate buckets — every video gets its own seeded vector so
    pair-level cosine scores stay near zero and confidence labels are
    irrelevant to the assertions in :mod:`tests.integration.
    test_reuse_incremental`.
    """
    state = int.from_bytes(
        hashlib.sha256(video_id.encode("utf-8")).digest()[:4], "big"
    )
    out: list[float] = []
    for _ in range(EMBEDDING_DIM):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        out.append(((state / 0x7FFFFFFF) * 2.0) - 1.0)
    return out


# Silences "unused" lints when the test file only imports a subset; tests
# may also synthesize their own run_id for assertions independent of the
# fixture's prior-run UUID, so the public surface stays explicit.
_uuid_check = uuid.UUID(PRIOR_RUN_ID)
assert _uuid_check.version == 4, "PRIOR_RUN_ID must be a UUID v4 literal"


__all__ = [
    "ALL_VIDEO_IDS",
    "CUTOFF_ISO",
    "DEPT_ALIAS",
    "EMBEDDING_DIM",
    "EXISTING_INGESTED_AT",
    "EXISTING_VIDEO_IDS",
    "NEW_INGESTED_AT",
    "NEW_VIDEO_IDS",
    "PRIOR_RUN_ID",
    "build_dept_mini_incremental",
]
