"""Unit tests for spec 019 reuse report renderer (T037 RED).

Exercises ``tube_scout.services.reuse_report.generate_report`` — the
function T044 will introduce that SELECTs the top-N comparison rows
via ``contracts/sqlite-schema.md`` §5.6, renders the
``templates/reuse_department/index.html.j2`` Jinja2 template into
``<output_dir>/index.html``, and writes ``report-data.json`` (FR-022
machine-readable sidecar, containing **all** threshold-passing pairs)
plus ``run-meta.json``.

Until T044 lands the module does not exist; the expected RED signal
is ``ModuleNotFoundError`` at collection time. Once the implementation
appears, every assertion in this file must hold:

* ``index.html`` is materialized and reflects template substitution
  (run_id, department, at least one pair video_id appear in the body).
* The HTML pair table respects ``top_n`` — 60 threshold-passing pairs
  seeded, ``top_n=50`` keeps 50 rows.
* The JSON sidecar carries **all** 60 pairs regardless of ``top_n``
  (FR-022 "기계 가독 부산물 ... 임계치 통과 *전수*").
* ``top_n=0`` means "no cap" (cli-commands.md §1.1: "0 = 전수").
* ``run-meta.json`` is written alongside the other artifacts.

References:
    specs/019-reuse-rust-worker/spec.md FR-022.
    specs/019-reuse-rust-worker/contracts/cli-commands.md §1.1.
    specs/019-reuse-rust-worker/contracts/sqlite-schema.md §5.6.
    specs/019-reuse-rust-worker/data-model.md §"Comparison Result".
    specs/019-reuse-rust-worker/research.md §8 (output directory).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

import pytest

# Import deferred to module top so collection RED-fails with ImportError
# until T044 implements ``src/tube_scout/services/reuse_report.py``.
from tube_scout.services.reuse_report import generate_report
from tube_scout.storage.migrate import migrate_to_v5

# ---------------------------------------------------------------------------
# Seed parameters
# ---------------------------------------------------------------------------

# 60 threshold-passing pairs — enough to prove top_n=50 caps the HTML
# table while the JSON sidecar still includes the full population.
_SEEDED_PAIRS: int = 60

# Spread the confidence bucket assignment per data-model.md §"Comparison
# Result": high ≥ 0.75, medium ≥ 0.60, low < 0.60.
_HIGH_COUNT: int = 20
_MEDIUM_COUNT: int = 20
_LOW_COUNT: int = _SEEDED_PAIRS - _HIGH_COUNT - _MEDIUM_COUNT

_RUN_ID: str = "00000000-0000-4000-8000-000000000019"
_DEPARTMENT_ALIAS: str = "dept_report_test"
_COSINE_THRESHOLD: float = 0.55
_FP_DISTANCE_THRESHOLD: int = 50


# ---------------------------------------------------------------------------
# HTML parsing helper
# ---------------------------------------------------------------------------


class _TableRowCounter(HTMLParser):
    """Count ``<tr>`` tags inside the pair-rows tbody (spec 023 + 024).

    Prefers ``<tbody class="pair-rows">`` (the dedicated pair table)
    so the spec 024 enrichment summary sections that introduce
    additional ``<tbody>`` blocks do not pollute the count. Falls
    back to first-encountered ``<tbody>`` (legacy templates), then
    to top-level ``<tr>`` count minus a single header row.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._depth_in_tbody: int = 0
        self._depth_in_pair_tbody: int = 0
        self.rows_in_tbody: int = 0
        self.rows_in_pair_tbody: int = 0
        self.rows_anywhere: int = 0

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "tbody":
            self._depth_in_tbody += 1
            attr_dict = {k: v for k, v in attrs}
            classes = (attr_dict.get("class") or "").split()
            if "pair-rows" in classes:
                self._depth_in_pair_tbody += 1
        elif tag == "tr":
            self.rows_anywhere += 1
            if self._depth_in_pair_tbody > 0:
                self.rows_in_pair_tbody += 1
            if self._depth_in_tbody > 0:
                self.rows_in_tbody += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "tbody":
            if self._depth_in_pair_tbody > 0:
                self._depth_in_pair_tbody -= 1
            if self._depth_in_tbody > 0:
                self._depth_in_tbody -= 1


def _count_pair_rows(html: str) -> int:
    """Return the number of pair rows in ``html``.

    Priority order:
        1. ``<tbody class="pair-rows">`` count (spec 023 + 024 idiom).
        2. Any ``<tbody>`` count (legacy single-table templates).
        3. Top-level ``<tr>`` count minus a single header row.
    """
    parser = _TableRowCounter()
    parser.feed(html)
    if parser.rows_in_pair_tbody > 0:
        return parser.rows_in_pair_tbody
    if parser.rows_in_tbody > 0:
        return parser.rows_in_tbody
    if parser.rows_anywhere > 0:
        return max(parser.rows_anywhere - 1, 0)
    return 0


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _video_id(index: int) -> str:
    """Return a zero-padded, deterministic, lex-sortable video id.

    The width is wide enough that for 60 seeded pairs (120 ids) the
    ``video_a_id < video_b_id`` invariant is trivially preserved by
    integer-indexed pair construction.
    """
    return f"vid_{index:04d}"


def _confidence_for(pair_index: int) -> tuple[str, float]:
    """Map a 0-based pair index to (confidence_label, tier2_evidence_score).

    Buckets follow data-model.md §"Comparison Result": high ≥ 0.75,
    medium ≥ 0.60, low < 0.60. Scores are spread within each bucket so
    the report's ``ORDER BY tier2_evidence_score DESC`` (§5.6) is
    deterministic.
    """
    if pair_index < _HIGH_COUNT:
        # 20 high scores in (0.99, 0.99 - 0.20*0.01) → still ≥ 0.75
        # by far. Keep them well above the boundary.
        return "high", 0.99 - pair_index * 0.005
    if pair_index < _HIGH_COUNT + _MEDIUM_COUNT:
        # 20 medium scores between 0.74 and 0.60.
        offset = pair_index - _HIGH_COUNT
        return "medium", 0.74 - offset * 0.007
    # 20 low scores between 0.59 and 0.40.
    offset = pair_index - _HIGH_COUNT - _MEDIUM_COUNT
    return "low", 0.59 - offset * 0.009


def _seed_v5_db(db_path: Path) -> None:
    """Create a v5 SQLite at ``db_path`` and populate it for the report.

    Layout:

    * 120 ``video_metadata`` rows (vid_0000 .. vid_0119) so every
      seeded pair joins cleanly.
    * 1 ``reuse_runs`` row keyed by ``_RUN_ID`` (status='success').
    * 60 ``comparison_results`` rows, each with a non-null
      ``confidence`` (threshold-passing — FR-022 sidecar should include
      all 60).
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
            (_DEPARTMENT_ALIAS,),
        )

        # Provision 2 * _SEEDED_PAIRS distinct video_metadata rows so
        # the LEFT/INNER JOIN in sqlite-schema.md §5.6 always succeeds.
        for i in range(2 * _SEEDED_PAIRS):
            conn.execute(
                "INSERT INTO video_metadata (video_id, title, ingested_at) "
                "VALUES (?, ?, ?)",
                (_video_id(i), f"Title for {_video_id(i)}", now),
            )

        conn.commit()
    finally:
        conn.close()

    # Apply spec 019 v5 migration before inserting v5-only rows.
    migrate_to_v5(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            """
            INSERT INTO reuse_runs (
                run_id, department, mode, since_ts,
                cosine_threshold, fp_distance_threshold,
                started_at, ended_at, status, resumable,
                total_pairs_planned, total_pairs_completed,
                worker_exit_code
            ) VALUES (?, ?, 'full', NULL, ?, ?, ?, ?, 'success', 0,
                     ?, ?, 0)
            """,
            (
                _RUN_ID,
                _DEPARTMENT_ALIAS,
                _COSINE_THRESHOLD,
                _FP_DISTANCE_THRESHOLD,
                now,
                now,
                _SEEDED_PAIRS,
                _SEEDED_PAIRS,
            ),
        )

        for pair_idx in range(_SEEDED_PAIRS):
            video_a = _video_id(pair_idx * 2)
            video_b = _video_id(pair_idx * 2 + 1)
            confidence, tier2_score = _confidence_for(pair_idx)
            # Tier 1 scores are kept at-or-above the default thresholds
            # so the rows are unambiguously "threshold-passing" per
            # FR-022 — the sidecar must include them all.
            conn.execute(
                """
                INSERT INTO comparison_results (
                    video_a_id, video_b_id,
                    i2_cosine_similarity, audio_fp_hamming,
                    run_id, tier1_cosine_score, tier1_fp_hamming,
                    tier2_evidence_score, span_info_json,
                    confidence, evaluated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    video_a,
                    video_b,
                    0.80,
                    10,
                    _RUN_ID,
                    0.80,
                    10,
                    tier2_score,
                    '[{"start_a": 0.0, "end_a": 30.0, '
                    '"start_b": 0.0, "end_b": 30.0}]',
                    confidence,
                    now,
                ),
            )

        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def seeded_db(tmp_path: Path) -> Path:
    """Provide a freshly seeded v5 SQLite per test (no inter-test state)."""
    db_path = tmp_path / "reuse.db"
    _seed_v5_db(db_path)
    return db_path


@pytest.fixture
def output_dir(tmp_path: Path) -> Path:
    """Provide an empty output directory the report function will fill."""
    out = tmp_path / "report_out"
    out.mkdir()
    return out


# ---------------------------------------------------------------------------
# Test cases (six axes from T037)
# ---------------------------------------------------------------------------


def test_generate_report_is_importable_with_expected_signature() -> None:
    """``generate_report`` is importable from the spec'd module path.

    Smallest possible assertion — collection alone fails with
    ``ImportError`` until T044 lands.
    """
    assert callable(generate_report), (
        "generate_report must be a callable exported from "
        "tube_scout.services.reuse_report"
    )


def test_html_reflects_template_substitution(
    seeded_db: Path, output_dir: Path
) -> None:
    """Rendered HTML contains run_id, department alias, and pair video_ids.

    Proves the function actually rendered the Jinja2 template rather
    than (e.g.) writing a hardcoded stub. The substitutions all derive
    from the seeded SQLite — if the template were not exercised these
    values would be absent.
    """
    generate_report(
        run_id=_RUN_ID,
        output_dir=output_dir,
        db_path=seeded_db,
        top_n=50,
    )

    html_path = output_dir / "index.html"
    assert html_path.exists(), (
        f"index.html missing under {output_dir}; "
        "generate_report must render the Jinja2 template"
    )
    html_bytes = html_path.read_bytes()
    assert html_bytes, "index.html is empty — template did not render"

    html = html_bytes.decode("utf-8")
    assert _RUN_ID in html, (
        "rendered HTML must contain the run_id; template substitution missing"
    )
    assert _DEPARTMENT_ALIAS in html, (
        "rendered HTML must contain the department alias; "
        "template substitution missing"
    )
    # First seeded pair's video ids — both should appear if the
    # comparison_results rows were iterated by the template.
    assert _video_id(0) in html, (
        "rendered HTML must contain at least one pair's video_id; "
        "template did not iterate comparison_results rows"
    )
    assert _video_id(1) in html, (
        "rendered HTML must contain both video ids of seeded pair 0"
    )


def test_html_table_caps_at_top_n_50(
    seeded_db: Path, output_dir: Path
) -> None:
    """With 60 seeded pairs and ``top_n=50``, the HTML table has 50 rows.

    Verifies FR-022: "가독 보고서는 default 로 ... 상위 50 건". The
    JSON sidecar still carries all 60 (asserted separately).
    """
    generate_report(
        run_id=_RUN_ID,
        output_dir=output_dir,
        db_path=seeded_db,
        top_n=50,
    )

    html = (output_dir / "index.html").read_text(encoding="utf-8")
    pair_rows = _count_pair_rows(html)
    assert pair_rows == 50, (
        f"HTML pair table should contain exactly 50 rows when top_n=50 "
        f"and 60 pairs are seeded, got {pair_rows}. "
        "FR-022 default top-50 cap is not being applied."
    )


def test_json_sidecar_contains_all_threshold_passing_pairs(
    seeded_db: Path, output_dir: Path
) -> None:
    """``report-data.json`` carries all 60 pairs regardless of ``top_n``.

    Verifies FR-022: "기계 가독 부산물에는 임계치 통과 *전수* 가
    포함되어 자동 후속 분석 / 검증 / 외부 도구 연동에 누락 없이
    사용된다." The HTML cap must not bleed into the JSON sidecar.
    """
    generate_report(
        run_id=_RUN_ID,
        output_dir=output_dir,
        db_path=seeded_db,
        top_n=50,
    )

    json_path = output_dir / "report-data.json"
    assert json_path.exists(), (
        f"report-data.json missing under {output_dir}; "
        "FR-022 machine-readable sidecar must materialize"
    )
    payload = json.loads(json_path.read_text(encoding="utf-8"))

    # The sidecar may be a bare list or an object with a "pairs" key —
    # accept both shapes. The contract is that the count equals the
    # number of threshold-passing pairs (60), not the HTML cap (50).
    if isinstance(payload, list):
        pairs = payload
    elif isinstance(payload, dict):
        # Pull the first list-typed value that looks like the pair set.
        candidates = [v for v in payload.values() if isinstance(v, list)]
        assert candidates, (
            "report-data.json object must contain a list of pairs; "
            f"got top-level keys: {sorted(payload.keys())!r}"
        )
        pairs = max(candidates, key=len)
    else:
        raise AssertionError(
            "report-data.json must deserialize to a list or dict, "
            f"got {type(payload).__name__}"
        )

    assert len(pairs) == _SEEDED_PAIRS, (
        f"report-data.json must include ALL {_SEEDED_PAIRS} threshold-"
        f"passing pairs (FR-022 전수), got {len(pairs)}. The HTML "
        "top_n cap must not be applied to the machine-readable sidecar."
    )


def test_top_n_zero_shows_all_pairs_in_html(
    seeded_db: Path, output_dir: Path
) -> None:
    """``top_n=0`` means "전수" (cli-commands.md §1.1) — no HTML cap.

    All 60 seeded pairs must appear in the HTML table.
    """
    generate_report(
        run_id=_RUN_ID,
        output_dir=output_dir,
        db_path=seeded_db,
        top_n=0,
    )

    html = (output_dir / "index.html").read_text(encoding="utf-8")
    pair_rows = _count_pair_rows(html)
    assert pair_rows == _SEEDED_PAIRS, (
        f"HTML table should contain all {_SEEDED_PAIRS} pairs when "
        f"top_n=0 (전수), got {pair_rows}. cli-commands.md §1.1: "
        '"0 = 전수".'
    )


def test_run_meta_json_is_materialized(
    seeded_db: Path, output_dir: Path
) -> None:
    """``run-meta.json`` is written alongside ``index.html``.

    FR-022 calls for "분석 회차 메타 (임계치, 종료 상태, reason /
    resumable)" — research.md §8 names the file ``run-meta.json``.
    The minimum contract here is existence + valid JSON + presence of
    the run_id; field-by-field schema validation is deferred to T044's
    contract test.
    """
    generate_report(
        run_id=_RUN_ID,
        output_dir=output_dir,
        db_path=seeded_db,
        top_n=50,
    )

    meta_path = output_dir / "run-meta.json"
    assert meta_path.exists(), (
        f"run-meta.json missing under {output_dir}; FR-022 metadata "
        "sidecar must materialize alongside index.html and "
        "report-data.json"
    )

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert isinstance(meta, dict), (
        f"run-meta.json must deserialize to a dict, got "
        f"{type(meta).__name__}"
    )
    # Run identification is mandatory; the rest of the schema is
    # T044's design space.
    assert _RUN_ID in json.dumps(meta), (
        "run-meta.json must reference the run_id under analysis"
    )


# ---------------------------------------------------------------------------
# T058 — incremental-mode header
# ---------------------------------------------------------------------------


def test_incremental_run_header_displays_since_ts(tmp_path: Path) -> None:
    """An incremental run's HTML header must surface ``mode`` + ``since_ts``.

    FR-022 run-meta surface (spec.md): operators reading a report later
    must be able to distinguish a full-mode run from an incremental run
    and recover the operator-supplied ``--since`` cutoff that defined
    the new-video subset. The Jinja2 template emits ``mode`` always and
    ``since_ts`` conditionally — this test pins both invariants against
    a freshly-seeded incremental run row, so any template churn that
    drops the fields surfaces here instead of silently after a release.
    """
    db_path = tmp_path / "reuse_inc.db"
    output_dir = tmp_path / "report_out"
    output_dir.mkdir()

    _seed_v5_db(db_path)

    incremental_run_id = "00000000-0000-4000-8000-00000000019b"
    since_ts = "2026-05-10T00:00:00+00:00"
    now_ts = datetime.now(UTC).isoformat()

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        # Reuse the seeded comparison_results pool by binding a fresh
        # incremental run row that points at the same threshold values.
        conn.execute(
            """
            INSERT INTO reuse_runs (
                run_id, department, mode, since_ts,
                cosine_threshold, fp_distance_threshold,
                started_at, ended_at, status, resumable,
                total_pairs_planned, total_pairs_completed,
                worker_exit_code
            ) VALUES (?, ?, 'incremental', ?, ?, ?, ?, ?, 'success', 0,
                     ?, ?, 0)
            """,
            (
                incremental_run_id,
                _DEPARTMENT_ALIAS,
                since_ts,
                _COSINE_THRESHOLD,
                _FP_DISTANCE_THRESHOLD,
                now_ts,
                now_ts,
                _SEEDED_PAIRS,
                _SEEDED_PAIRS,
            ),
        )
        # Re-point one threshold-passing pair at the incremental run so
        # the report renderer's WHERE cr.run_id = ? clause is satisfied
        # (otherwise the pair table is empty and the body assertion is
        # not load-bearing — we want a non-degenerate render).
        conn.execute(
            "UPDATE comparison_results SET run_id = ? WHERE video_a_id = ?",
            (incremental_run_id, _video_id(0)),
        )
        conn.commit()
    finally:
        conn.close()

    generate_report(
        run_id=incremental_run_id,
        output_dir=output_dir,
        db_path=db_path,
        top_n=50,
    )

    html = (output_dir / "index.html").read_text(encoding="utf-8")
    assert "incremental" in html, (
        "FR-022: incremental-mode runs must render mode='incremental' "
        "in the HTML header so operators can distinguish them from "
        "full-mode runs"
    )
    assert since_ts in html, (
        "FR-022: the operator-supplied --since cutoff must appear in "
        "the HTML header for incremental runs so the report is "
        f"self-describing; expected {since_ts!r} to appear in the body"
    )

    meta = json.loads((output_dir / "run-meta.json").read_text(encoding="utf-8"))
    assert meta.get("mode") == "incremental", (
        "FR-022: run-meta.json must carry mode='incremental' for "
        f"incremental runs; got {meta.get('mode')!r}"
    )
    assert meta.get("since_ts") == since_ts, (
        "FR-022: run-meta.json must echo the operator's --since value; "
        f"got {meta.get('since_ts')!r}, expected {since_ts!r}"
    )


# ---------------------------------------------------------------------------
# T057 — FR-C-9 visual demotion in the static HTML report
# ---------------------------------------------------------------------------


def test_report_html_demotes_false_positive_pair(
    seeded_db: Path, output_dir: Path
) -> None:
    """Pair marked FALSE_POSITIVE MUST render with the visually-demoted class.

    The static HTML report (a backup surface to the admin UI) carries
    FR-C-9 visual demotion: rows for pairs whose ``review_status`` is
    in {CONFIRMED_DUPLICATE, FALSE_POSITIVE} get a ``visually-demoted``
    table-row class + a Korean tag so an operator scanning the printed
    report can tell at a glance which suspicions were dismissed.
    """
    # The seeded fixture rebuilds comparison_results without
    # review_status (pre-v6 shape). Add the column + tag one pair.
    conn = sqlite3.connect(str(seeded_db))
    try:
        conn.execute(
            "ALTER TABLE comparison_results ADD COLUMN review_status TEXT"
        )
        conn.execute(
            "UPDATE comparison_results SET review_status='FALSE_POSITIVE' "
            "WHERE rowid IN (SELECT rowid FROM comparison_results LIMIT 1)"
        )
        conn.commit()
    finally:
        conn.close()

    generate_report(
        run_id=_RUN_ID,
        output_dir=output_dir,
        db_path=seeded_db,
        top_n=10,
    )

    html = (output_dir / "index.html").read_text(encoding="utf-8")
    assert "visually-demoted" in html, (
        "FR-C-9: a FALSE_POSITIVE pair MUST render with the "
        "visually-demoted CSS class in the static HTML report"
    )
    # Korean tag for FALSE_POSITIVE (admin UI parity).
    assert "검토 완료: FP" in html, (
        "FR-C-9: the FALSE_POSITIVE Korean tag MUST appear in the "
        "report so operators can identify dismissed suspicions"
    )
