"""T076 — wall-clock perf baseline for ``tube-scout reuse analyze``.

Spec 019 polish-phase perf regression. The test invokes the production
``tube-scout reuse analyze`` CLI against a synthetic 100-video
department (``PERF_VIDEO_COUNT`` below) and records the observed
wall-clock to ``_workspace/measurement/reuse_analyze_perf.md``. The
recorded measurement is the *baseline* against which future code
changes can detect regressions; the test itself does **not** assert a
hard wall-clock budget — only that the run completed (``exit_code ==
0``).

The synthetic 100-video fixture yields ``C(100, 2) = 4_950`` pairs,
which on a modern laptop completes in ~30 s release-mode and is the
scaling anchor for spec 019's two operator-facing budgets:

* **SC-002**: full-mode N=2,400 dept analyze ≤ 30 min wall clock.
* **SC-003**: K=50 new + N=2,400 incremental analyze ≤ 5 min wall clock.

Neither budget is asserted here — extrapolation from the recorded
per-pair cost is informational only and printed to test stdout so the
maintainer can sanity-check the trend after each commit.

Execution policy
----------------
The test is registered under the ``perf`` pytest marker, which is
*deselected by default* via the ``addopts`` line in
``pyproject.toml``. To exercise the baseline explicitly::

    uv run pytest tests/perf/test_reuse_analyze_perf.py -v -m perf

A regular ``uv run pytest`` will collect-and-deselect the test, so this
file MUST stay import-clean even on machines without ``fpcalc`` /
``ffmpeg`` installed.

Skip conditions
---------------
Mirrors the spec 018 contract (``tests/integration/
test_spec019_e2e_with_spec017_018.py``): if ``fpcalc`` or ``ffmpeg``
are missing from ``PATH``, the test ``skipif``s cleanly — those tools
are not invoked by this test (the fingerprint blobs are synthesised
deterministically), but their absence indicates a runner whose
tube-scout install cannot exercise the production spec 019 pipeline
end-to-end.

Cross-spec column contract
--------------------------
The dept_mini / dept_large fixtures both seed the ``audio_fingerprint``
table with the production v3 column names — ``fingerprint`` BLOB +
``duration`` REAL — exactly as written by spec 013/017/018 via
``src/tube_scout/storage/content_db.py`` ``_V3_AUDIO_FINGERPRINT_SQL``.
This perf fixture follows the same shape — see
``tests/fixtures/dept_mini/__init__.py`` and
``rust/crates/tube-scout-reuse/src/main.rs`` for the column-name
contract.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import polars as pl
import pytest
from typer.testing import CliRunner

from tube_scout.cli.main import app
from tube_scout.storage.migrate import migrate_to_v5

# ─── Tunables ──────────────────────────────────────────────────────────────

#: Synthetic department alias. Kept under ``data/<alias>/`` like every
#: real department (cli-commands.md §2 boundary table).
PERF_DEPT_ALIAS: Final[str] = "dept_perf_100"

#: 100 videos → C(100, 2) == 4_950 pairs. On modern hardware this
#: completes in ~30 s release-mode; well within the 5-min ceiling
#: mandated by the task brief for laptop runs.
PERF_VIDEO_COUNT: Final[int] = 100

#: Embedding dim mirrors dept_mini / dept_large (1024). Changing this
#: invalidates cross-fixture comparisons.
PERF_EMBEDDING_DIM: Final[int] = 1024

#: Total nC2 pair count derived from :data:`PERF_VIDEO_COUNT`.
PERF_TOTAL_PAIRS: Final[int] = (
    PERF_VIDEO_COUNT * (PERF_VIDEO_COUNT - 1) // 2
)

#: Where the appended measurement record lives. The test creates the
#: parent directory on demand — there is no pre-flight fixture step
#: that depends on its presence.
_MEASUREMENT_OUT: Final[Path] = (
    Path(__file__).resolve().parents[2]
    / "_workspace"
    / "measurement"
    / "reuse_analyze_perf.md"
)

#: SC-002 / SC-003 scaling anchors from spec.md §Success Criteria.
_SC002_DEPT_VIDEO_COUNT: Final[int] = 2_400
_SC002_BUDGET_SECONDS: Final[float] = 30.0 * 60.0  # 30 min
_SC003_EXISTING_VIDEOS: Final[int] = 2_400
_SC003_NEW_VIDEOS: Final[int] = 50
_SC003_BUDGET_SECONDS: Final[float] = 5.0 * 60.0  # 5 min


pytestmark = pytest.mark.skipif(
    shutil.which("fpcalc") is None or shutil.which("ffmpeg") is None,
    reason=(
        "chromaprint (fpcalc) + ffmpeg required for the spec 018/019 "
        "production pipeline contract; perf baseline skipped on this host"
    ),
)


# ─── Deterministic synthesis (mirrors dept_mini / dept_large) ─────────────


def _fingerprint_for(video_id: str) -> bytes:
    """Return a deterministic 64-byte chromaprint blob for ``video_id``.

    Every video receives its own seed so no pair lands at hamming
    distance below the default tier-1 threshold of 50 — the perf
    fixture intentionally surfaces *zero* tier-2 work so the measured
    wall-clock is dominated by the tier-1 ``C(N, 2)`` pair loop, which
    is the cost SC-002 / SC-003 actually scale against.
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


def _embedding_for(video_id: str) -> list[float]:
    """Return a deterministic 1024-dim embedding for ``video_id``.

    LCG-derived so vectors stay near-orthogonal and tier-2 work stays
    at zero (see :func:`_fingerprint_for` for the rationale).
    """
    state = int.from_bytes(
        hashlib.sha256(video_id.encode("utf-8")).digest()[:4], "big"
    )
    out: list[float] = []
    for _ in range(PERF_EMBEDDING_DIM):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        out.append(((state / 0x7FFFFFFF) * 2.0) - 1.0)
    return out


def _build_dept_perf(root: Path) -> tuple[Path, tuple[str, ...]]:
    """Materialise the 100-video perf fixture under ``root``.

    Layout matches ``tests/fixtures/dept_mini`` and
    ``tests/fixtures/dept_large`` (spec 020 F-4 권위 경로): SQLite at
    ``02_analyze/content/content_reuse.db`` and embeddings parquet at
    ``02_analyze/reuse/embeddings.parquet``. Helper is inlined here
    rather than placed under ``tests/fixtures/`` because the perf
    baseline is the only consumer — keeping it private avoids polluting
    the shared fixture namespace.

    Args:
        root: Parent directory under which ``data/<alias>/`` is created.
            Must exist.

    Returns:
        Tuple ``(data_root, video_ids)`` — ``data_root`` is the parent
        of the ``data/`` directory (the CLI resolves ``data/<alias>/``
        relative to cwd, so the caller chdirs into this path).
    """
    if not isinstance(root, Path):
        raise TypeError(f"root must be a Path, got {type(root).__name__}")
    if not root.exists():
        raise FileNotFoundError(f"fixture root does not exist: {root}")

    video_ids = tuple(f"vid_{i:04d}" for i in range(PERF_VIDEO_COUNT))

    data_root = root / "data"
    content_dir = data_root / PERF_DEPT_ALIAS / "02_analyze" / "content"
    reuse_dir = data_root / PERF_DEPT_ALIAS / "02_analyze" / "reuse"
    content_dir.mkdir(parents=True, exist_ok=True)
    reuse_dir.mkdir(parents=True, exist_ok=True)

    db_path = content_dir / "content_reuse.db"
    parquet_path = reuse_dir / "embeddings.parquet"

    _seed_v4_then_migrate(db_path, video_ids)
    _write_embeddings_parquet(parquet_path, video_ids)

    return data_root, video_ids


def _seed_v4_then_migrate(db_path: Path, video_ids: tuple[str, ...]) -> None:
    """Create a v4-shaped DB then run the v5 migration."""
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
            (PERF_DEPT_ALIAS,),
        )

        ingested_at = "2026-05-01T00:00:00+00:00"
        for video_id in video_ids:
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


def _write_embeddings_parquet(
    path: Path, video_ids: tuple[str, ...]
) -> None:
    """Write the embeddings parquet for the full ``video_ids`` pool.

    Spec 023 chunked schema (``chunk_index`` + ``vector``) — one chunk
    per video keeps the perf workload deterministic.
    """
    if path.exists():
        path.unlink()

    embeddings = [_embedding_for(video_id) for video_id in video_ids]
    df = pl.DataFrame(
        {
            "video_id": list(video_ids),
            "chunk_index": [0] * len(video_ids),
            "vector": embeddings,
        },
        schema={
            "video_id": pl.Utf8,
            "chunk_index": pl.Int32,
            "vector": pl.List(pl.Float64),
        },
    )
    df.write_parquet(path)


# ─── Measurement record ───────────────────────────────────────────────────


def _append_measurement(
    elapsed_seconds: float,
    sc002_estimate_seconds: float,
    sc003_estimate_seconds: float,
) -> None:
    """Append one perf record to the measurement log.

    Args:
        elapsed_seconds: Wall clock measured around the CLI invocation.
        sc002_estimate_seconds: Extrapolated SC-002 estimate (informational).
        sc003_estimate_seconds: Extrapolated SC-003 estimate (informational).
    """
    _MEASUREMENT_OUT.parent.mkdir(parents=True, exist_ok=True)
    header_needed = not _MEASUREMENT_OUT.exists()
    with _MEASUREMENT_OUT.open("a", encoding="utf-8") as fh:
        if header_needed:
            fh.write(
                "# spec 019 T076 — `reuse analyze` wall-clock baseline\n\n"
                "Each entry is appended by "
                "`tests/perf/test_reuse_analyze_perf.py` when run with "
                "`-m perf`. The synthetic 100-video department yields "
                f"C({PERF_VIDEO_COUNT}, 2) = {PERF_TOTAL_PAIRS} pairs; "
                "the wall-clock is the cost of the full pipeline "
                "(orchestrator + worker subprocess + report renderer). "
                "SC-002 / SC-003 estimates are informational "
                "extrapolations from the observed per-pair cost; the "
                "baseline does not assert against either budget.\n\n"
                "| timestamp_utc | videos | pairs | elapsed_seconds | "
                "per_pair_us | sc002_est_seconds | sc003_est_seconds |\n"
                "|---|---|---|---|---|---|---|\n"
            )
        per_pair_us = elapsed_seconds / max(PERF_TOTAL_PAIRS, 1) * 1_000_000
        fh.write(
            f"| {datetime.now(UTC).isoformat(timespec='seconds')} | "
            f"{PERF_VIDEO_COUNT} | {PERF_TOTAL_PAIRS} | "
            f"{elapsed_seconds:.2f} | {per_pair_us:.2f} | "
            f"{sc002_estimate_seconds:.0f} | "
            f"{sc003_estimate_seconds:.0f} |\n"
        )


def _extrapolate_budgets(elapsed_seconds: float) -> tuple[float, float]:
    """Project SC-002 / SC-003 wall clocks from observed per-pair cost.

    The projection assumes linear scaling in nC2, which is the worker's
    actual algorithmic shape (tier 1 visits every pair). It deliberately
    ignores fixed-cost setup (orchestrator + report rendering) — the
    estimate is a *floor*, not a budget guarantee. Used only for the
    informational stdout print and the measurement table.

    Args:
        elapsed_seconds: Observed wall clock for ``PERF_TOTAL_PAIRS``.

    Returns:
        Tuple ``(sc002_estimate_seconds, sc003_estimate_seconds)``.
    """
    per_pair_cost = elapsed_seconds / max(PERF_TOTAL_PAIRS, 1)

    sc002_pairs = (
        _SC002_DEPT_VIDEO_COUNT * (_SC002_DEPT_VIDEO_COUNT - 1) // 2
    )
    # SC-003: incremental K*(N-K) new-vs-existing + K*(K-1)/2 new-vs-new.
    n = _SC003_EXISTING_VIDEOS + _SC003_NEW_VIDEOS
    k = _SC003_NEW_VIDEOS
    sc003_pairs = k * (n - k) + k * (k - 1) // 2

    return (
        sc002_pairs * per_pair_cost,
        sc003_pairs * per_pair_cost,
    )


# ─── Test ─────────────────────────────────────────────────────────────────


@pytest.mark.perf
def test_reuse_analyze_perf_100_video_baseline(
    tmp_path: Path,
) -> None:
    """Record wall-clock for ``reuse analyze`` on a 100-video synthetic dept.

    The test is deselected by default (``perf`` marker; see
    ``pyproject.toml`` ``addopts``). When invoked explicitly with
    ``-m perf`` it:

    1. Builds the synthetic department fixture *outside* the timed
       section so embedding/fingerprint synthesis is not charged
       against the wall-clock baseline.
    2. Times only the ``CliRunner.invoke`` call around
       ``tube-scout reuse analyze --department <alias> --output-dir
       <tmp>``.
    3. Appends the measurement to
       ``_workspace/measurement/reuse_analyze_perf.md``.
    4. Prints an informational SC-002 / SC-003 extrapolation; does NOT
       assert against either budget.
    """
    # Fixture synthesis is intentionally outside the timed window —
    # otherwise the LCG-driven 1024-dim × 100-video embedding build
    # would dominate the recorded wall-clock and drown out the
    # production code path we actually want to track.
    fixture_root = tmp_path / "perf_fixture_root"
    fixture_root.mkdir(parents=True)
    _build_dept_perf(fixture_root)

    output_dir = tmp_path / "perf_report_out"
    output_dir.mkdir(parents=True)

    runner = CliRunner()

    start = time.perf_counter()
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(fixture_root)
        result = runner.invoke(
            app,
            [
                "reuse",
                "analyze",
                "--department",
                PERF_DEPT_ALIAS,
                "--output-dir",
                str(output_dir),
            ],
        )
    elapsed = time.perf_counter() - start

    # Defensive stderr capture — typer/click merges streams when
    # ``mix_stderr`` is the default; ``result.stderr`` raises in that
    # case, so we wrap to keep the assertion message useful.
    stdout = result.stdout
    try:
        stderr = result.stderr
    except ValueError:
        stderr = ""

    assert result.exit_code == 0, (
        f"`tube-scout reuse analyze` must exit 0 on the perf fixture; "
        f"got {result.exit_code}\nstdout={stdout!r}\nstderr={stderr!r}"
    )

    sc002_est, sc003_est = _extrapolate_budgets(elapsed)
    _append_measurement(elapsed, sc002_est, sc003_est)

    per_pair_us = elapsed / PERF_TOTAL_PAIRS * 1_000_000
    # Surface the baseline to the operator. Pytest captures stdout by
    # default; pass ``-s`` / ``--capture=no`` on the command line to
    # see this line live. The same data is appended to
    # ``_workspace/measurement/reuse_analyze_perf.md`` regardless of
    # capture mode.
    print(
        f"\n[T076 perf baseline] {PERF_VIDEO_COUNT} videos / "
        f"{PERF_TOTAL_PAIRS} pairs / {elapsed:.2f}s "
        f"({per_pair_us:.1f} us/pair)\n"
        f"  SC-002 estimate (N={_SC002_DEPT_VIDEO_COUNT}): "
        f"{sc002_est:.0f}s (budget {_SC002_BUDGET_SECONDS:.0f}s)\n"
        f"  SC-003 estimate (K={_SC003_NEW_VIDEOS}, "
        f"N={_SC003_EXISTING_VIDEOS}): "
        f"{sc003_est:.0f}s (budget {_SC003_BUDGET_SECONDS:.0f}s)"
    )
