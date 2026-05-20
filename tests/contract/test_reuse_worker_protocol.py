"""T033 RED — contract tests for the `tube-scout-worker` stdout progress protocol.

Spec 019 (Phase 3, US1 MVP). Anchors the JSON-line schema documented in
``specs/019-reuse-rust-worker/contracts/worker-protocol.md`` §3:

    init -> tier1 -> tier2 -> writing -> done

Every record is one JSON object per line with required fields ``ts``,
``phase``, ``done``, ``total``, ``eta_sec``, ``run_id``. The final record
(``phase="done"``) additionally carries a ``summary`` object with seven
sub-fields (``pairs_evaluated_tier1``, ``pairs_passed_tier1``,
``pairs_evaluated_tier2``, ``confidence_high``, ``confidence_medium``,
``confidence_low``, ``excluded_videos``).

RED expectation (commit ``e1e51a4`` / T031 stub): the worker binary
parses+validates CLI args and then exits ``0`` without writing anything
to stdout. Every assertion below that probes for a JSON line therefore
fails until T039 (``progress.rs`` emitter) and T042 (main orchestration
wiring) land.

References:
    specs/019-reuse-rust-worker/contracts/worker-protocol.md §3.1, §3.2, §3.3
    specs/019-reuse-rust-worker/tasks.md T033, T039, T042
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from tube_scout.storage.migrate import migrate_to_v5

# Module-scoped run identifier — must already exist in ``reuse_runs``
# before the worker starts (worker-protocol.md §2 boundary check).
_RUN_ID = "9e3a4f12-0000-0000-0000-000000000033"
_DEPARTMENT = "nursing"
_COSINE_THRESHOLD = "0.55"
_FP_DISTANCE_THRESHOLD = "50"
_SUBPROCESS_TIMEOUT_SEC = 30

# Required keys on every progress tick per worker-protocol.md §3.1.
_TICK_REQUIRED_KEYS: frozenset[str] = frozenset(
    {"ts", "phase", "done", "total", "eta_sec", "run_id"}
)

# Required sub-fields of ``summary`` on the final ``phase="done"`` record
# per worker-protocol.md §3.3.
_SUMMARY_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "pairs_evaluated_tier1",
        "pairs_passed_tier1",
        "pairs_evaluated_tier2",
        "confidence_high",
        "confidence_medium",
        "confidence_low",
        "excluded_videos",
    }
)

# Legal phase labels per worker-protocol.md §3.1.
_PHASES: frozenset[str] = frozenset({"init", "tier1", "tier2", "writing", "done"})


# ---------------------------------------------------------------------------
# Worker binary discovery
# ---------------------------------------------------------------------------


def _candidate_worker_paths() -> list[Path]:
    """Return ordered candidates for the worker binary on this host.

    Cargo's build outputs are preferred because they reflect the current
    ``rust/crates/...`` source tree. The nix-build result is consulted
    last because a stale ``result/`` symlink can outlive the latest
    source edits (as observed on dev hosts where ``nix build`` was last
    run before T031).
    """
    repo_root = Path(__file__).resolve().parents[2]
    return [
        repo_root / "rust" / "target" / "release" / "tube-scout-worker",
        repo_root / "rust" / "target" / "debug" / "tube-scout-worker",
        repo_root / "result" / "bin" / "tube-scout-worker",
    ]


@pytest.fixture(scope="module")
def worker_binary() -> Path:
    """Resolve a runnable ``tube-scout-worker`` binary or skip the module.

    The binary is built by T006 (stub) / T031 (clap parsing). T033 only
    requires that *some* build exists so the contract test can be
    exercised; on a fresh checkout that has never run ``nix build`` or
    ``cargo build``, the entire module skips with an actionable hint.
    """
    for candidate in _candidate_worker_paths():
        if candidate.exists() and os.access(candidate, os.X_OK):
            return candidate
    pytest.skip(
        "tube-scout-worker binary not found. Build it first via "
        "`nix build .#tube-scout-worker` or "
        "`cd rust && cargo build --bin tube-scout-worker`."
    )


# ---------------------------------------------------------------------------
# SQLite v5 seed + reuse_runs row
# ---------------------------------------------------------------------------


def _seed_v4_schema(db_path: Path) -> None:
    """Lay down the minimal v4 schema accepted by :func:`migrate_to_v5`.

    Mirrors the seed pattern in ``tests/unit/test_reuse_db.py``: only the
    tables and columns the v5 boundary check (``MigrationPreconditionError``)
    looks at are created — enough for the migration to succeed.
    """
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
                video_id     TEXT PRIMARY KEY,
                title        TEXT,
                ingested_at  TEXT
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
        conn.commit()
    finally:
        conn.close()


def _register_run(db_path: Path, run_id: str) -> None:
    """Pre-register the run row that the worker boundary check requires.

    Per ``worker-protocol.md §2``, the worker must reject a ``--run-id``
    that is not already in ``reuse_runs`` (orchestrator owns INSERT to
    avoid a race). We seed it here so the binary can advance past
    validation and reach the progress emitter we are pinning.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO reuse_runs ("
            "run_id, department, mode, cosine_threshold, "
            "fp_distance_threshold, started_at, status, resumable, "
            "total_pairs_planned, total_pairs_completed, "
            "excluded_videos_count) VALUES (?, ?, 'full', ?, ?, "
            "datetime('now'), 'running', 0, 0, 0, 0)",
            (
                run_id,
                _DEPARTMENT,
                float(_COSINE_THRESHOLD),
                int(_FP_DISTANCE_THRESHOLD),
            ),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture(scope="module")
def v5_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Provide a v5-migrated SQLite file with one pre-registered run row."""
    base = tmp_path_factory.mktemp("worker_protocol_db")
    db = base / "reuse.db"
    _seed_v4_schema(db)
    migrate_to_v5(db)
    _register_run(db, _RUN_ID)
    return db


# ---------------------------------------------------------------------------
# Tiny embeddings.parquet (spec 011 schema: video_id Utf8 + embedding List<Float64>)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def embeddings_parquet(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Write a 3-video x 4-dim embeddings Parquet that the worker can load.

    Schema mirrors the spec 011 contract documented in
    ``rust/crates/tube-scout-core/src/parquet_io.rs``:
    ``video_id: Utf8``, ``embedding: List<Float64>``. Three rows give a
    non-trivial pair iterator (``C(3, 2) = 3`` pairs) without bloating
    the test fixture.

    The fixture prefers ``polars`` (project's pinned Parquet writer);
    if it is not importable the module skips with a hint instead of
    failing, since this is an RED test for a future GREEN step.
    """
    try:
        import polars as pl
    except ImportError:
        pytest.skip(
            "polars is not installed; activate the project venv "
            "(`uv sync`) before running T033 contract tests."
        )

    base = tmp_path_factory.mktemp("worker_protocol_parquet")
    parquet_path = base / "embeddings.parquet"

    df = pl.DataFrame(
        {
            "video_id": ["aaa111", "bbb222", "ccc333"],
            "embedding": [
                [0.10, 0.20, 0.30, 0.40],
                [0.15, 0.25, 0.35, 0.45],
                [0.90, 0.80, 0.70, 0.60],
            ],
        }
    )
    df.write_parquet(parquet_path)
    return parquet_path


# ---------------------------------------------------------------------------
# Worker invocation
# ---------------------------------------------------------------------------


def _run_worker(
    worker_binary: Path, v5_db: Path, embeddings_parquet: Path
) -> subprocess.CompletedProcess[str]:
    """Invoke the worker with a fully-validated argument set.

    All inputs pass the boundary check in
    ``rust/crates/tube-scout-reuse/src/main.rs::validate`` so the binary
    proceeds to the progress emission step that T039/T042 will implement.
    """
    return subprocess.run(
        [
            str(worker_binary),
            "--db",
            str(v5_db),
            "--run-id",
            _RUN_ID,
            "--department",
            _DEPARTMENT,
            "--mode",
            "full",
            "--cosine-threshold",
            _COSINE_THRESHOLD,
            "--fp-distance-threshold",
            _FP_DISTANCE_THRESHOLD,
            "--embeddings",
            str(embeddings_parquet),
        ],
        capture_output=True,
        text=True,
        timeout=_SUBPROCESS_TIMEOUT_SEC,
        check=False,
    )


@pytest.fixture(scope="module")
def worker_run(
    worker_binary: Path, v5_db: Path, embeddings_parquet: Path
) -> subprocess.CompletedProcess[str]:
    """Run the worker once per module and share the captured output."""
    return _run_worker(worker_binary, v5_db, embeddings_parquet)


@pytest.fixture(scope="module")
def progress_lines(
    worker_run: subprocess.CompletedProcess[str],
) -> list[dict[str, object]]:
    """Parse every non-blank stdout line into a JSON object.

    Lines that fail :func:`json.loads` are still surfaced as dicts with
    a ``_parse_error`` marker so individual tests can assert on shape
    issues without aborting the whole module at fixture time.
    """
    records: list[dict[str, object]] = []
    for raw in worker_run.stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            records.append({"_parse_error": str(exc), "_raw": line})
            continue
        if not isinstance(obj, dict):
            records.append({"_parse_error": "not a JSON object", "_raw": line})
            continue
        records.append(obj)
    return records


# ---------------------------------------------------------------------------
# Tests — RED until T039 + T042
# ---------------------------------------------------------------------------


def test_worker_exits_zero_for_valid_args(
    worker_run: subprocess.CompletedProcess[str],
) -> None:
    """Sanity guard — valid args must not produce a non-zero exit.

    Failure here means the boundary validator regressed or the SQLite/
    Parquet fixtures stopped matching the worker contract. Either case
    invalidates the JSON-line assertions below.
    """
    assert worker_run.returncode == 0, (
        f"worker exited {worker_run.returncode} with valid args; "
        f"stderr={worker_run.stderr!r}"
    )


def test_worker_emits_at_least_one_progress_line(
    progress_lines: list[dict[str, object]],
) -> None:
    """stdout must contain >= 1 JSON-line progress record.

    RED: T031 stub emits nothing, so ``progress_lines`` is empty.
    """
    assert len(progress_lines) >= 1, (
        "worker stdout produced zero JSON lines; expected the progress "
        "stream documented in worker-protocol.md §3 (T039/T042)."
    )


def test_worker_progress_lines_are_valid_json(
    progress_lines: list[dict[str, object]],
) -> None:
    """Every non-blank stdout line must be a valid JSON object."""
    parse_errors = [r for r in progress_lines if "_parse_error" in r]
    assert not parse_errors, (
        "worker stdout contains lines that are not valid JSON objects: "
        f"{parse_errors!r}"
    )


def test_worker_emits_init_phase_first_line(
    progress_lines: list[dict[str, object]],
) -> None:
    """The first JSON line must have ``phase="init"`` (worker-protocol.md §3.1).

    RED until T039 emits the init record before pair iteration starts.
    """
    assert progress_lines, "no JSON lines emitted (see T039/T042)."
    first = progress_lines[0]
    assert first.get("phase") == "init", (
        "first stdout JSON line must carry phase='init' per "
        f"worker-protocol.md §3.1; got phase={first.get('phase')!r}"
    )


def test_worker_emits_tier1_phase_during_run(
    progress_lines: list[dict[str, object]],
) -> None:
    """At least one record must report ``phase="tier1"`` mid-run.

    Spec 019 contract — the tier-1 loop emits a tick per 1024-pair batch
    (worker-protocol.md §3). For a 3-video fixture there is exactly one
    batch worth of pairs, so we expect >= 1 tier1 record.
    """
    tier1_records = [r for r in progress_lines if r.get("phase") == "tier1"]
    assert tier1_records, (
        "no progress record with phase='tier1' observed; "
        "expected the tier-1 cosine/fp evaluation loop to emit at "
        "least one tick (worker-protocol.md §3.1)."
    )


def test_worker_emits_done_phase_last_line(
    progress_lines: list[dict[str, object]],
) -> None:
    """The final non-blank JSON line must have ``phase="done"``.

    Per worker-protocol.md §3.1 the ``done`` phase is "정상 종료 직전
    마지막 한 줄" — exactly one terminal record.
    """
    assert progress_lines, "no JSON lines emitted (see T039/T042)."
    last = progress_lines[-1]
    assert last.get("phase") == "done", (
        "last stdout JSON line must carry phase='done' per "
        f"worker-protocol.md §3.1; got phase={last.get('phase')!r}"
    )


def test_worker_progress_record_has_required_fields(
    progress_lines: list[dict[str, object]],
) -> None:
    """Every tick must contain ``ts, phase, done, total, eta_sec, run_id``."""
    assert progress_lines, "no JSON lines emitted (see T039/T042)."
    for idx, record in enumerate(progress_lines):
        missing = _TICK_REQUIRED_KEYS - record.keys()
        assert not missing, (
            f"line {idx} is missing required fields {sorted(missing)!r} "
            f"(worker-protocol.md §3.1); record={record!r}"
        )
        assert record["run_id"] == _RUN_ID, (
            f"line {idx} run_id={record['run_id']!r} does not match the "
            f"orchestrator-issued id {_RUN_ID!r}"
        )
        assert record["phase"] in _PHASES, (
            f"line {idx} carries unknown phase {record['phase']!r}; "
            f"legal values per worker-protocol.md §3.1: {sorted(_PHASES)!r}"
        )


def test_worker_done_line_includes_summary_object(
    progress_lines: list[dict[str, object]],
) -> None:
    """The ``phase='done'`` line must include a ``summary`` object."""
    done_records = [r for r in progress_lines if r.get("phase") == "done"]
    assert done_records, (
        "no record with phase='done' observed; cannot validate summary."
    )
    done = done_records[-1]
    assert "summary" in done, (
        "phase='done' record must include a 'summary' object per "
        f"worker-protocol.md §3.3; got keys={sorted(done.keys())!r}"
    )
    assert isinstance(done["summary"], dict), (
        f"'summary' must be a JSON object; got {type(done['summary']).__name__}"
    )
    # ``eta_sec`` is documented to be exactly 0 on the done record.
    assert done.get("eta_sec") == 0, (
        f"phase='done' record must report eta_sec=0; got {done.get('eta_sec')!r}"
    )


def test_worker_summary_field_set_matches_protocol(
    progress_lines: list[dict[str, object]],
) -> None:
    """The ``summary`` object must carry all seven keys from §3.3."""
    done_records = [r for r in progress_lines if r.get("phase") == "done"]
    assert done_records, "no phase='done' record present."
    summary = done_records[-1].get("summary")
    assert isinstance(summary, dict), (
        f"'summary' must be a JSON object; got {type(summary).__name__}"
    )
    missing = _SUMMARY_REQUIRED_KEYS - summary.keys()
    assert not missing, (
        f"summary is missing required keys {sorted(missing)!r} "
        f"(worker-protocol.md §3.3); summary={summary!r}"
    )
    # excluded_videos is documented as a JSON list (may be empty).
    assert isinstance(summary["excluded_videos"], list), (
        "summary.excluded_videos must be a list per worker-protocol.md §3.3; "
        f"got {type(summary['excluded_videos']).__name__}"
    )


__all__: list[str] = [
    "test_worker_exits_zero_for_valid_args",
    "test_worker_emits_at_least_one_progress_line",
    "test_worker_progress_lines_are_valid_json",
    "test_worker_emits_init_phase_first_line",
    "test_worker_emits_tier1_phase_during_run",
    "test_worker_emits_done_phase_last_line",
    "test_worker_progress_record_has_required_fields",
    "test_worker_done_line_includes_summary_object",
    "test_worker_summary_field_set_matches_protocol",
]
