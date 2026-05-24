"""T075 — Cross-spec 017 → 011 → 019 end-to-end boundary regression.

Principle VII (Cross-Spec Boundary Discipline) regression test. This file
does *not* re-prove that each spec works in isolation — their own test
suites already do that. Its job is to lock in the **data-flow contract**
between specs 017 (Takeout metadata ingest), 018 (idempotent
caption/fingerprint persistence), 011 (caption embeddings), and 019
(department reuse analyze) on a single archive, end-to-end.

Stages
------
* **A — spec 017.** :func:`tube_scout.services.takeout_ingest
  .ingest_takeout` parses the synthetic Takeout archive under
  ``tests/fixtures/takeout_sample/`` and persists ``video_metadata`` +
  ``channel_metadata`` rows in a fresh v4 SQLite.
* **A2 — spec 018.** The spec 018 idempotent persist invariant (caption
  JSONs on disk + ``audio_fingerprint`` rows in SQLite) is materialised
  on top of the ingest output. ``migrate_to_v3`` (already invoked by
  ``ingest_takeout``) leaves ``audio_fingerprint`` with the v3 shape
  ``(video_id, fingerprint, duration, extracted_at, source)`` — and that
  is exactly the column set the spec 019 worker reads via ``SELECT
  video_id, fingerprint FROM audio_fingerprint`` (see
  ``rust/crates/tube-scout-reuse/src/main.rs``). No schema rebuild is
  required for ``audio_fingerprint``. The helper still rebuilds
  ``comparison_results`` to bridge the legacy
  ``source_video_id/target_video_id`` shape to the v5
  ``video_a_id/video_b_id`` shape the v5 migration's unique index
  requires, plus seeds a ``schema_version`` row so the v5 boundary
  check accepts the DB.
* **B — spec 011.** The same ``video_id`` set drives synthesis of
  ``02_analyze/reuse/embeddings.parquet`` (spec 011 baseline) with the spec 023
  chunked ``(video_id: Utf8, chunk_index: Int32, vector: List[Float64])`` schema
  (see ``tests/fixtures/dept_mini/__init__.py`` for the reference pattern).
* **C — spec 019.** ``tube-scout reuse analyze`` is invoked via Typer's
  :class:`CliRunner` against the same data root.

Single video_id (``aaaaaaaaaaa``) is traced end-to-end across all four
artifacts in :func:`test_video_id_flows_end_to_end` — the load-bearing
Principle VII assertion.

Environment skip
----------------
``fpcalc`` (chromaprint CLI) and ``ffmpeg`` are not invoked by this test
— the fingerprint blobs are synthesised deterministically — but their
absence indicates a CI runner whose tube-scout install cannot run the
production spec 018 path at all, so the test skips cleanly.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from unittest.mock import MagicMock, patch

import polars as pl
import pytest
from typer.testing import CliRunner

from tube_scout.cli.main import app
from tube_scout.services.takeout_ingest import ingest_takeout

_ALIAS: Final[str] = "samplech"
_CHANNEL_ID: Final[str] = "UCfakeAnonChan0123456789"
_TAKEOUT_FIXTURE: Final[Path] = (
    Path(__file__).resolve().parents[1] / "fixtures" / "takeout_sample"
)
_EMBEDDING_DIM: Final[int] = 1024
# First row of ``동영상.csv``; ``unlisted`` privacy so it survives ingest.
_TRACE_VIDEO_ID: Final[str] = "aaaaaaaaaaa"

pytestmark = pytest.mark.skipif(
    shutil.which("fpcalc") is None or shutil.which("ffmpeg") is None,
    reason="chromaprint (fpcalc) + ffmpeg required for the spec 018 contract",
)


# ─── Deterministic synthesis helpers ───────────────────────────────────────


def _deterministic_fingerprint(video_id: str) -> bytes:
    """Return a 64-byte chromaprint blob keyed by ``video_id``."""
    return (hashlib.sha256(video_id.encode("utf-8")).digest() * 2)[:64]


def _deterministic_embedding(video_id: str) -> list[float]:
    """Return a 1024-dim deterministic embedding keyed by ``video_id``.

    Linear congruential generator seeded by SHA-256 of ``video_id`` so
    the fixture is reproducible without a numpy / random seed.
    """
    state = int.from_bytes(
        hashlib.sha256(video_id.encode("utf-8")).digest()[:4], "big"
    )
    out: list[float] = []
    for _ in range(_EMBEDDING_DIM):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        out.append(((state / 0x7FFFFFFF) * 2.0) - 1.0)
    return out


# ─── Stage builders ────────────────────────────────────────────────────────


def _run_stage_a_ingest(base: Path) -> tuple[Path, Path, list[str]]:
    """Stage A — invoke ``ingest_takeout`` (spec 017 boundary).

    Spec 020 F-4 권위 경로: the v4 SQLite lands at ``02_analyze/
    content/content_reuse.db``, the spec 011 embedding parquet at
    ``02_analyze/reuse/embeddings.parquet``.
    """
    data_dir = base / "data"
    content_dir = data_dir / _ALIAS / "02_analyze" / "content"
    content_dir.mkdir(parents=True, exist_ok=True)
    db_path = content_dir / "content_reuse.db"

    mock_reg = MagicMock()
    mock_reg.channel_id = _CHANNEL_ID
    with patch(
        "tube_scout.services.takeout_ingest._load_alias_registry",
        return_value={_ALIAS: mock_reg},
    ):
        ingest_takeout(
            takeout_dir=_TAKEOUT_FIXTURE,
            channel_alias=_ALIAS,
            db_path=db_path,
            work_root=data_dir,
            use_symlinks=False,
            dry_run=False,
        )

    with sqlite3.connect(db_path) as conn:
        video_ids = [
            row[0]
            for row in conn.execute(
                "SELECT video_id FROM video_metadata ORDER BY video_id"
            )
        ]
    return data_dir, db_path, video_ids


def _materialise_spec018_persistence(
    db_path: Path,
    data_dir: Path,
    video_ids: list[str],
) -> None:
    """Stage A2 — caption JSON + ``audio_fingerprint`` rows (spec 018 boundary).

    Also rebuilds ``comparison_results`` and seeds the ``schema_version``
    row to a shape compatible with ``migrate_to_v5._assert_v4`` — see the
    module docstring for the boundary rationale.
    """
    transcript_dir = data_dir / _ALIAS / "02_analyze" / "transcripts"
    transcript_dir.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS _schema_version ("
            "    spec       TEXT NOT NULL,"
            "    version    TEXT NOT NULL,"
            "    applied_at TEXT NOT NULL,"
            "    PRIMARY KEY (spec, version)"
            ")"
        )
        conn.execute(
            "INSERT OR IGNORE INTO _schema_version (spec, version, applied_at) "
            "VALUES ('spec-018', 'v1', datetime('now'))"
        )
        # Spec 022 F13 carry-over: the post-v4 / post-v6 schema needs
        # the full spec 011 column surface (``source_video_id``,
        # ``matching_mode``, ``created_at``, …) so the chained v6
        # rename-copy SELECT and the Rust worker's INSERT both succeed.
        # Do NOT drop comparison_results here — preserve whatever shape
        # the existing v4 ingest left behind.
        now_iso_fp = datetime.now(UTC).isoformat()
        for video_id in video_ids:
            conn.execute(
                "INSERT OR REPLACE INTO audio_fingerprint "
                "(video_id, fingerprint, duration, extracted_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    video_id,
                    _deterministic_fingerprint(video_id),
                    600.0,
                    now_iso_fp,
                ),
            )
        conn.commit()

    now_iso = datetime.now(UTC).isoformat()
    for video_id in video_ids:
        (transcript_dir / f"{video_id}.json").write_text(
            json.dumps(
                {
                    "video_id": video_id,
                    "language": "ko",
                    "source": "synthetic_spec018_boundary",
                    "generated_at": now_iso,
                    "segments": [
                        {"start": 0.0, "end": 1.0, "text": f"caption {video_id}"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )


def _stage_b_write_embeddings(db_path: Path, video_ids: list[str]) -> Path:
    """Stage B — synthesise ``embeddings.parquet`` (spec 011 boundary).

    The parquet lives at the spec 011 baseline ``02_analyze/reuse/
    embeddings.parquet`` — *not* alongside the spec 020 F-4 SQLite at
    ``02_analyze/content/``.
    """
    # db_path is ``<dept>/02_analyze/content/content_reuse.db``; jump two
    # parents to reach the dept dir, then descend into ``reuse/``.
    parquet_path = db_path.parent.parent / "reuse" / "embeddings.parquet"
    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    df = pl.DataFrame(
        {
            "video_id": video_ids,
            "chunk_index": [0] * len(video_ids),
            "vector": [_deterministic_embedding(v) for v in video_ids],
        },
        schema={
            "video_id": pl.Utf8,
            "chunk_index": pl.Int32,
            "vector": pl.List(pl.Float64),
        },
    )
    df.write_parquet(parquet_path)
    return parquet_path


# ─── Pipeline fixture ──────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def cross_spec_pipeline(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, object]:
    """Run the full A → A2 → B → C pipeline once per module."""
    base = tmp_path_factory.mktemp("spec019_cross_spec")
    data_dir, db_path, video_ids = _run_stage_a_ingest(base)
    _materialise_spec018_persistence(db_path, data_dir, video_ids)
    parquet_path = _stage_b_write_embeddings(db_path, video_ids)

    output_dir = tmp_path_factory.mktemp("spec019_cross_spec_report")
    runner = CliRunner()
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(base)
        result = runner.invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                _ALIAS,
                "--output-dir",
                str(output_dir),
                "--data-dir",
                str(data_dir),
            ],
        )
    return {
        "data_dir": data_dir,
        "db_path": db_path,
        "video_ids": video_ids,
        "parquet_path": parquet_path,
        "output_dir": output_dir,
        "exit_code": result.exit_code,
        "stdout": result.stdout,
    }


# ─── Assertions: boundary contracts ────────────────────────────────────────


def test_stage_a_ingest_persisted_video_metadata(
    cross_spec_pipeline: dict[str, object],
) -> None:
    """Stage A — ``ingest_takeout`` populated ``video_metadata`` (spec 017)."""
    video_ids = cross_spec_pipeline["video_ids"]
    assert isinstance(video_ids, list)
    assert len(video_ids) >= 1, (
        "ingest_takeout must persist at least one video_metadata row from "
        "the synthetic Takeout fixture (spec 017 boundary)."
    )
    assert _TRACE_VIDEO_ID in video_ids, (
        f"trace video_id {_TRACE_VIDEO_ID!r} missing from ingest output."
    )


def test_stage_c_reuse_analyze_terminates_success(
    cross_spec_pipeline: dict[str, object],
) -> None:
    """Stage C — analyze exits 0, reuse_runs status='success', HTML rendered."""
    exit_code = cross_spec_pipeline["exit_code"]
    stdout = cross_spec_pipeline["stdout"]
    db_path = cross_spec_pipeline["db_path"]
    output_dir = cross_spec_pipeline["output_dir"]
    assert isinstance(db_path, Path)
    assert isinstance(output_dir, Path)

    assert exit_code == 0, (
        f"reuse analyze must exit 0 on the cross-spec input; got {exit_code}\n"
        f"stdout={stdout!r}"
    )
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT status FROM reuse_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None, "reuse_runs must contain at least one row."
    (status,) = row
    assert status == "success", (
        f"terminal status must be 'success' on a clean run; got {status!r}."
    )

    html_matches = sorted(output_dir.rglob("index.html"))
    assert html_matches, (
        f"index.html missing under {output_dir}; report renderer must "
        "materialise the HTML report (cli-commands.md §1.1)."
    )
    assert html_matches[0].stat().st_size > 0, (
        f"index.html at {html_matches[0]} must be non-empty."
    )


def test_video_id_flows_end_to_end(
    cross_spec_pipeline: dict[str, object],
) -> None:
    """The trace ``video_id`` must appear in every cross-spec artifact.

    Load-bearing Principle VII assertion — confirms a single ``video_id``
    survives the 017 → 018 → 011 → 019 chain without being silently
    dropped or renamed at any boundary.
    """
    db_path = cross_spec_pipeline["db_path"]
    data_dir = cross_spec_pipeline["data_dir"]
    parquet_path = cross_spec_pipeline["parquet_path"]
    assert isinstance(db_path, Path)
    assert isinstance(data_dir, Path)
    assert isinstance(parquet_path, Path)

    with sqlite3.connect(db_path) as conn:
        in_video_metadata = conn.execute(
            "SELECT 1 FROM video_metadata WHERE video_id = ?",
            (_TRACE_VIDEO_ID,),
        ).fetchone()
        in_fingerprint = conn.execute(
            "SELECT 1 FROM audio_fingerprint WHERE video_id = ?",
            (_TRACE_VIDEO_ID,),
        ).fetchone()
        run_row = conn.execute(
            "SELECT run_id FROM reuse_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        assert run_row is not None, "reuse_runs must contain a row after analyze."
        run_id = run_row[0]
        in_comparison_results = conn.execute(
            "SELECT 1 FROM comparison_results "
            "WHERE run_id = ? AND (video_a_id = ? OR video_b_id = ?) LIMIT 1",
            (run_id, _TRACE_VIDEO_ID, _TRACE_VIDEO_ID),
        ).fetchone()

    transcript_path = (
        data_dir / _ALIAS / "02_analyze" / "transcripts" / f"{_TRACE_VIDEO_ID}.json"
    )
    in_parquet = (
        pl.read_parquet(parquet_path)
        .filter(pl.col("video_id") == _TRACE_VIDEO_ID)
        .height
    )

    assert in_video_metadata is not None, (
        f"trace video {_TRACE_VIDEO_ID!r} lost at spec 017 boundary."
    )
    assert in_fingerprint is not None, (
        f"trace video {_TRACE_VIDEO_ID!r} lost at spec 018 (audio_fingerprint)."
    )
    assert transcript_path.exists(), (
        f"trace video {_TRACE_VIDEO_ID!r} lost at spec 018 (transcript JSON)."
    )
    assert in_parquet == 1, (
        f"trace video {_TRACE_VIDEO_ID!r} lost at spec 011 boundary."
    )
    assert in_comparison_results is not None, (
        f"trace video {_TRACE_VIDEO_ID!r} lost at spec 019 boundary."
    )
