"""Spec 023 R-5 minimum-duration filter — end-to-end CLI wire-up test.

This test pins the integration contract for the spec 023 R-5 boundary:
``filter_short_duration_pairs`` must be invoked from ``_run_analyze``
*before* the Rust worker spawn, and the resulting skip count must land
on ``reuse_runs.threshold_distribution_json`` so the operator can audit
how many pairs were excluded from tier 1.

Before this test landed the helper existed (T025) and was unit-tested
(``tests/unit/test_reuse_orchestrator_min_duration.py``) but the CLI
path never called it — the wired ``_apply_spec023_meta`` call hard-
coded ``pairs_skipped=0`` so R-5 was unverifiable end-to-end (Phase
3-B review blocker).

The Rust worker subprocess is mocked via ``patch`` on
``tube_scout.services.reuse_orchestrator.run_analyze`` so the test
does not depend on a built ``tube-scout-worker`` binary. The mock
asserts the ``embeddings_path`` it receives is *not* the original
parquet on disk — the CLI must materialise a filtered parquet that
omits the short-duration video before handing off.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import polars as pl
from typer.testing import CliRunner

from tube_scout.cli.main import app
from tube_scout.storage import parquet_store

# ─── synthetic RunOutcome shape (mirrors reuse_orchestrator.RunOutcome) ─────


@dataclass
class _StubRunOutcome:
    """Subset of ``reuse_orchestrator.RunOutcome`` the CLI consumes."""

    run_id: str
    status: str
    exit_code: int
    pairs_total: int
    pairs_high: int
    pairs_medium: int
    pairs_low: int
    report_path: str
    reason: str | None = None
    duration_sec: float = 0.0
    excluded_videos: list[str] | None = None
    worker_exit_code: int | None = 0
    resumable: int = 0


# ─── fixture: dept with mixed-duration video_metadata ──────────────────────


_DEPT_ALIAS = "min_dur_dept"
_RUN_ID = "ab000000-0000-0000-0000-000000000001"

# Three "long" videos (600s each), two "short" videos (60s each).
# Full-mode nC2 over 5 videos = 10 pairs; removing the 2 short videos
# leaves nC2(3) = 3 kept pairs → 7 pairs should be reported as skipped.
_LONG_VIDS = ["vid_long_1", "vid_long_2", "vid_long_3"]
_SHORT_VIDS = ["vid_short_1", "vid_short_2"]
_ALL_VIDS = _LONG_VIDS + _SHORT_VIDS


def _build_dept(root: Path) -> Path:
    """Materialise a department layout with mixed-duration metadata.

    Returns:
        The data root directory so the CLI's ``--data-dir`` flag can
        target the synthetic tree without resolving cwd.
    """
    data_root = root / "data"
    dept_dir = data_root / _DEPT_ALIAS
    content_dir = dept_dir / "02_analyze" / "content"
    reuse_dir = dept_dir / "02_analyze" / "reuse"
    content_dir.mkdir(parents=True)
    reuse_dir.mkdir(parents=True)

    db_path = content_dir / "content_reuse.db"
    conn = sqlite3.connect(str(db_path))
    try:
        # v4 baseline tables (subset that ``migrate_to_v5`` requires) +
        # the production-shape ``video_metadata`` with ``duration_seconds``
        # so the R-5 filter has actual data to query.
        conn.executescript(
            """
            CREATE TABLE _schema_version (
                spec TEXT PRIMARY KEY,
                version TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            -- spec 011/013-shape comparison_results so migrate_to_v6
            -- can rename-copy-drop with its full column list.
            CREATE TABLE comparison_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_video_id TEXT NOT NULL,
                target_video_id TEXT NOT NULL,
                professor TEXT,
                course TEXT,
                week INTEGER,
                session INTEGER,
                year_from INTEGER,
                year_to INTEGER,
                i1_hash_match INTEGER NOT NULL DEFAULT 0,
                i2_cosine_similarity REAL,
                i3_change_rate REAL,
                i4_new_term_count INTEGER,
                i5_duration_diff_seconds REAL,
                suspicion_score REAL,
                grade TEXT,
                review_status TEXT NOT NULL DEFAULT 'UNREVIEWED',
                reviewed_at TEXT,
                reviewed_by TEXT,
                created_at TEXT NOT NULL,
                matching_mode TEXT NOT NULL DEFAULT 'M-default',
                professor_id TEXT,
                i6_longest_contiguous_seconds REAL,
                i7_distribution_dispersion REAL,
                i8_position_diversity REAL,
                reuse_pattern TEXT,
                layer_attribution TEXT,
                baseline_subtracted_length_seconds REAL,
                pre_subtraction_i2 REAL,
                pre_subtraction_i6 REAL,
                audio_fp_hamming INTEGER,
                audio_fp_best_offset REAL,
                audio_fp_overlap_seconds REAL,
                source_type_pair TEXT,
                UNIQUE(source_video_id, target_video_id)
            );
            CREATE TABLE processing_status (
                video_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE audio_fingerprint (
                video_id TEXT PRIMARY KEY,
                fingerprint BLOB NOT NULL,
                duration REAL NOT NULL,
                extracted_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'fpcalc:1.6.0'
            );
            CREATE TABLE quality_results (
                video_id TEXT PRIMARY KEY,
                quality_score REAL
            );
            CREATE TABLE channel_metadata (
                channel_id TEXT PRIMARY KEY,
                channel_alias TEXT NOT NULL,
                source TEXT NOT NULL,
                ingested_at TEXT NOT NULL
            );
            CREATE TABLE video_metadata (
                video_id          TEXT PRIMARY KEY,
                channel_id        TEXT NOT NULL,
                title             TEXT NOT NULL,
                duration_seconds  REAL,
                source            TEXT NOT NULL,
                ingested_at       TEXT NOT NULL
            );
            INSERT INTO _schema_version (spec, version, applied_at)
                VALUES ('spec-013', 'v4', '2026-05-24T00:00:00+00:00');
            PRAGMA user_version = 4;
            """
        )
        conn.execute(
            "INSERT INTO channel_metadata "
            "(channel_id, channel_alias, source, ingested_at) "
            "VALUES (?, ?, ?, ?)",
            ("UC_test", _DEPT_ALIAS, "takeout", "2026-05-24T00:00:00+00:00"),
        )
        for vid in _LONG_VIDS:
            conn.execute(
                "INSERT INTO video_metadata "
                "(video_id, channel_id, title, duration_seconds, source, "
                " ingested_at) VALUES (?, ?, ?, ?, ?, ?)",
                (vid, "UC_test", vid, 600.0, "takeout",
                 "2026-05-24T00:00:00+00:00"),
            )
        for vid in _SHORT_VIDS:
            conn.execute(
                "INSERT INTO video_metadata "
                "(video_id, channel_id, title, duration_seconds, source, "
                " ingested_at) VALUES (?, ?, ?, ?, ?, ?)",
                (vid, "UC_test", vid, 60.0, "takeout",
                 "2026-05-24T00:00:00+00:00"),
            )
        conn.commit()
    finally:
        conn.close()

    # Embeddings parquet — 5 rows (one per video).
    rows = [
        {"video_id": vid, "embedding": [0.1, 0.2, 0.3]} for vid in _ALL_VIDS
    ]
    df = pl.DataFrame(
        rows, schema={"video_id": pl.Utf8, "embedding": pl.List(pl.Float64)}
    )
    parquet_store.write_parquet(reuse_dir / "embeddings.parquet", df)

    return data_root


# ─── helpers ────────────────────────────────────────────────────────────────


def _runner() -> CliRunner:
    """Build a CliRunner across click/typer versions."""
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:
        return CliRunner()


def _read_threshold_payload(db_path: Path, run_id: str) -> dict[str, object]:
    """Return the parsed ``threshold_distribution_json`` payload."""
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT threshold_distribution_json FROM reuse_runs "
            "WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None, f"no reuse_runs row for run_id={run_id}"
    assert row[0] is not None, "threshold_distribution_json must be populated"
    payload = json.loads(row[0])
    assert isinstance(payload, dict)
    return payload


def _captured_embeddings_path(call_kwargs: dict[str, object]) -> Path:
    """Pull the ``embeddings_path`` the CLI handed the orchestrator."""
    raw = call_kwargs.get("embeddings_path")
    assert raw is not None, "embeddings_path kwarg missing from orchestrator call"
    return Path(str(raw))


# ─── tests ─────────────────────────────────────────────────────────────────


def test_min_duration_filter_records_skip_count_in_reuse_runs(
    tmp_path: Path,
) -> None:
    """End-to-end: short videos drive ``pairs_skipped_short_duration > 0``.

    Mocks the orchestrator so the test does not need a built Rust
    worker binary. The mock:

    1. Inserts a ``reuse_runs`` row keyed on ``_RUN_ID`` so the CLI's
       post-worker ``_apply_spec023_meta`` UPDATE has a target.
    2. Returns a ``RunOutcome`` flagged ``status='success'``.
    3. Captures kwargs so the test can assert the CLI handed off a
       *filtered* embeddings path (sidecar, not the original).
    """
    data_root = _build_dept(tmp_path)
    db_path = (
        data_root / _DEPT_ALIAS / "02_analyze" / "content" / "content_reuse.db"
    )
    orig_embeddings_path = (
        data_root / _DEPT_ALIAS / "02_analyze" / "reuse" / "embeddings.parquet"
    )

    captured_kwargs: dict[str, object] = {}

    def _fake_run_analyze(*args: object, **kwargs: object) -> _StubRunOutcome:
        captured_kwargs.update(kwargs)
        # Mock the orchestrator's side effect of inserting a reuse_runs
        # row in ``status='success'`` so the CLI's post-worker UPDATE
        # has somewhere to land.
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT INTO reuse_runs (run_id, department, mode, "
                " cosine_threshold, fp_distance_threshold, started_at, "
                " status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    _RUN_ID,
                    _DEPT_ALIAS,
                    "full",
                    0.55,
                    50,
                    "2026-05-24T00:00:00+00:00",
                    "success",
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return _StubRunOutcome(
            run_id=_RUN_ID,
            status="success",
            exit_code=0,
            pairs_total=3,  # nC2(3 long videos) = 3 pairs evaluated
            pairs_high=0,
            pairs_medium=0,
            pairs_low=3,
            report_path=str(tmp_path / "index.html"),
            excluded_videos=[],
        )

    report_dir = tmp_path / "report"
    # Pre-create the index.html so the CLI's render-skip branch fires
    # and we do not depend on real ``reuse_report.generate_report``.
    report_dir.mkdir()
    (report_dir / "index.html").write_text("<html/>", encoding="utf-8")

    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        side_effect=_fake_run_analyze,
    ):
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                _DEPT_ALIAS,
                "--data-dir",
                str(data_root),
                "--output-dir",
                str(report_dir),
                "--min-duration-sec",
                "300",
            ],
        )

    assert result.exit_code == 0, (
        f"analyze must succeed; output={result.output!r}"
    )

    # ── (1) skip count surfaces on the reuse_runs row
    payload = _read_threshold_payload(db_path, _RUN_ID)
    skipped = payload.get("pairs_skipped_short_duration")
    assert isinstance(skipped, int), (
        "pairs_skipped_short_duration must be an integer; "
        f"got {type(skipped).__name__}"
    )
    assert skipped > 0, (
        "R-5 wire-up: pairs_skipped_short_duration must be > 0 when the "
        f"dataset contains short videos (got {skipped})"
    )
    # ``_LONG_VIDS=3, _SHORT_VIDS=2`` → nC2(5)=10 total, nC2(3)=3 kept
    # → 7 pairs touched at least one short video → expected skip count.
    assert skipped == 7, (
        f"expected exactly 7 skipped pairs (10 nC2 - 3 long-only); got {skipped}"
    )
    assert payload.get("min_duration_sec_applied") == 300

    # ── (2) the orchestrator received a *filtered* embeddings path
    handed_off = _captured_embeddings_path(captured_kwargs)
    assert handed_off != orig_embeddings_path, (
        "CLI must hand the worker a sidecar parquet, not the raw one, "
        "so the worker never sees short-duration videos"
    )
    assert handed_off.exists(), (
        f"filtered embeddings parquet must exist on disk: {handed_off}"
    )
    filtered_df = parquet_store.read_parquet(handed_off)
    assert filtered_df is not None
    filtered_ids = set(filtered_df["video_id"].to_list())
    assert filtered_ids == set(_LONG_VIDS), (
        f"filtered parquet must contain only long videos; got {filtered_ids}"
    )


def test_min_duration_zero_disables_filter(tmp_path: Path) -> None:
    """``--min-duration-sec 0`` must bypass the filter entirely.

    Operator-supplied ``0`` means "disable the filter"; the CLI must
    hand the orchestrator the original parquet path and persist
    ``pairs_skipped_short_duration == 0``.
    """
    data_root = _build_dept(tmp_path)
    db_path = (
        data_root / _DEPT_ALIAS / "02_analyze" / "content" / "content_reuse.db"
    )
    orig_embeddings_path = (
        data_root / _DEPT_ALIAS / "02_analyze" / "reuse" / "embeddings.parquet"
    )

    captured_kwargs: dict[str, object] = {}

    def _fake_run_analyze(*args: object, **kwargs: object) -> _StubRunOutcome:
        captured_kwargs.update(kwargs)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT INTO reuse_runs (run_id, department, mode, "
                " cosine_threshold, fp_distance_threshold, started_at, "
                " status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    _RUN_ID,
                    _DEPT_ALIAS,
                    "full",
                    0.55,
                    50,
                    "2026-05-24T00:00:00+00:00",
                    "success",
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return _StubRunOutcome(
            run_id=_RUN_ID,
            status="success",
            exit_code=0,
            pairs_total=10,
            pairs_high=0,
            pairs_medium=0,
            pairs_low=10,
            report_path=str(tmp_path / "index.html"),
            excluded_videos=[],
        )

    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "index.html").write_text("<html/>", encoding="utf-8")

    with patch(
        "tube_scout.services.reuse_orchestrator.run_analyze",
        side_effect=_fake_run_analyze,
    ):
        result = _runner().invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                _DEPT_ALIAS,
                "--data-dir",
                str(data_root),
                "--output-dir",
                str(report_dir),
                "--min-duration-sec",
                "0",
            ],
        )

    assert result.exit_code == 0, (
        f"analyze must succeed; output={result.output!r}"
    )

    payload = _read_threshold_payload(db_path, _RUN_ID)
    assert payload.get("pairs_skipped_short_duration") == 0
    assert payload.get("min_duration_sec_applied") == 0

    handed_off = _captured_embeddings_path(captured_kwargs)
    assert handed_off == orig_embeddings_path, (
        "min-duration=0 must bypass the filter and pass the original "
        "parquet path through unchanged"
    )
