"""HTML + JSON sidecar renderer for spec 019 학과 풀 재사용 보고서 (T044).

Loads the comparison results that the Rust worker has persisted into
SQLite v5 and writes three artifacts under ``output_dir`` per the
contract defined in:

* ``specs/019-reuse-rust-worker/spec.md`` FR-022 (가독 보고서 + 기계
  가독 사이드카, 임계치 통과 *전수* 사이드카에 포함).
* ``specs/019-reuse-rust-worker/contracts/sqlite-schema.md`` §5.6
  (top-N JOIN query against ``comparison_results`` + ``video_metadata``).
* ``specs/019-reuse-rust-worker/research.md`` §8 (출력 디렉토리 컨벤션
  — ``index.html`` / ``report-data.json`` / ``run-meta.json``).

The module is intentionally read-only with respect to SQLite — it opens
the database in URI mode with ``?mode=ro`` so a concurrent worker or
operator session cannot be perturbed. The two JSON sidecars are written
atomically (``tempfile`` + :func:`os.replace`) so a partial write never
leaves a malformed file in place.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from tube_scout.storage.file_modes import restrict_file_mode

_TEMPLATE_DIR: Path = (
    Path(__file__).resolve().parent.parent
    / "reporting"
    / "templates"
    / "reuse_department"
)

_INDEX_TEMPLATE_NAME: str = "index.html.j2"

# Order matches ``sqlite-schema.md`` §5.6. The query is expressed as an
# f-string with a single LIMIT toggle so ``top_n == 0`` can be honoured
# (no LIMIT) without resorting to LIMIT -1 magic.
_BASE_PAIR_QUERY: str = """
SELECT
    cr.video_a_id,
    cr.video_b_id,
    cr.confidence,
    cr.tier2_evidence_score,
    cr.span_info_json,
    cr.tier1_cosine_score,
    cr.tier1_fp_hamming,
    {review_status_select},
    va.title AS video_a_title,
    vb.title AS video_b_title
FROM comparison_results cr
LEFT JOIN video_metadata va ON va.video_id = cr.video_a_id
LEFT JOIN video_metadata vb ON vb.video_id = cr.video_b_id
WHERE cr.run_id = ?
  AND cr.confidence IS NOT NULL
ORDER BY
    CASE cr.confidence
        WHEN 'high' THEN 1
        WHEN 'medium' THEN 2
        WHEN 'low' THEN 3
        ELSE 4
    END,
    cr.tier2_evidence_score DESC
"""

# FR-C-9: pairs marked CONFIRMED_DUPLICATE or FALSE_POSITIVE are
# visually demoted in the static HTML report (gray row + tag) per
# spec 023 wave acceptance contract.
_DEMOTED_REVIEW_STATUSES: frozenset[str] = frozenset(
    {"CONFIRMED_DUPLICATE", "FALSE_POSITIVE"}
)


def _is_visually_demoted(review_status: str | None) -> bool:
    """Return True if the review status triggers FR-C-9 visual demotion."""
    return review_status in _DEMOTED_REVIEW_STATUSES

_RUN_META_QUERY: str = """
SELECT
    run_id, department, mode, since_ts,
    cosine_threshold, fp_distance_threshold,
    started_at, ended_at, status, reason,
    resumable, total_pairs_planned, total_pairs_completed,
    excluded_videos_count, worker_exit_code
FROM reuse_runs
WHERE run_id = ?
"""


@dataclass(frozen=True)
class ReportArtifacts:
    """Absolute paths of the three artifacts written by :func:`generate_report`.

    Attributes:
        index_html: Path of the human-readable Jinja2-rendered report.
        report_data_json: Path of the machine-readable JSON sidecar
            (FR-022 전수 — all threshold-passing pairs).
        run_meta_json: Path of the run metadata sidecar (run_id,
            thresholds, status, reason, resumable, ...).
    """

    index_html: Path
    report_data_json: Path
    run_meta_json: Path


def generate_report(
    run_id: str,
    output_dir: Path,
    db_path: Path,
    top_n: int = 50,
) -> ReportArtifacts:
    """Render the spec 019 학과 풀 재사용 보고서 trio.

    Reads ``comparison_results`` + ``reuse_runs`` from the SQLite v5
    database at ``db_path``, then writes three artifacts under
    ``output_dir``:

    * ``index.html`` — Jinja2-rendered human-readable report. The
      pair table is capped at ``top_n`` rows when ``top_n > 0``; when
      ``top_n == 0`` (cli-commands.md §1.1: "0 = 전수") the table
      shows every threshold-passing pair.
    * ``report-data.json`` — machine-readable JSON sidecar that
      always contains the full set of threshold-passing pairs
      regardless of ``top_n`` (FR-022 "기계 가독 부산물 ... 전수").
    * ``run-meta.json`` — run metadata sidecar (run_id, department,
      mode, thresholds, status, reason, resumable, ...).

    Args:
        run_id: UUID of the reuse run whose results should be rendered.
        output_dir: Directory that will receive the three artifacts.
            Must exist; the function does not create parents.
        db_path: Path to the SQLite v5 database containing
            ``reuse_runs`` and ``comparison_results``.
        top_n: Maximum number of pair rows to include in
            ``index.html``. ``0`` means "no cap" (전수). Negative
            values are rejected at the boundary.

    Returns:
        :class:`ReportArtifacts` referencing the three resolved
        absolute paths that were written.

    Raises:
        ValueError: ``top_n`` is negative.
        FileNotFoundError: ``output_dir`` or ``db_path`` does not
            exist on disk.
        LookupError: No ``reuse_runs`` row matches ``run_id``.
    """
    if top_n < 0:
        raise ValueError(
            f"top_n must be >= 0 (0 means '전수'); got {top_n}"
        )

    output_dir = Path(output_dir)
    db_path = Path(db_path)

    if not output_dir.exists():
        raise FileNotFoundError(
            f"output_dir does not exist: {output_dir}"
        )
    if not db_path.exists():
        raise FileNotFoundError(f"db_path does not exist: {db_path}")

    all_pairs = _fetch_pairs(db_path, run_id, limit=None)
    top_pairs = all_pairs if top_n == 0 else all_pairs[:top_n]
    run_meta = _fetch_run_meta(db_path, run_id)
    enrichment_summary = _summarize_enrichment(db_path, run_id)

    index_html_path = output_dir / "index.html"
    report_data_path = output_dir / "report-data.json"
    run_meta_path = output_dir / "run-meta.json"

    _render_index_html(
        index_html_path,
        run_id=run_id,
        run_meta=run_meta,
        pair_rows=top_pairs,
        pair_total=len(all_pairs),
        top_n=top_n,
        enrichment_summary=enrichment_summary,
    )

    _atomic_write_json(
        report_data_path,
        {
            "run_id": run_id,
            "department": run_meta.get("department"),
            "pair_total": len(all_pairs),
            "pairs": all_pairs,
        },
    )

    _atomic_write_json(run_meta_path, run_meta)

    return ReportArtifacts(
        index_html=index_html_path.resolve(),
        report_data_json=report_data_path.resolve(),
        run_meta_json=run_meta_path.resolve(),
    )


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    """Open ``db_path`` in read-only URI mode so the renderer never mutates state.

    Args:
        db_path: Filesystem path to the SQLite database.

    Returns:
        An :class:`sqlite3.Connection` configured with
        ``Row`` factory for dict-like access by column name.
    """
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _fetch_pairs(
    db_path: Path, run_id: str, limit: int | None
) -> list[dict[str, Any]]:
    """Fetch threshold-passing pair rows for ``run_id``.

    Args:
        db_path: Path to the SQLite v5 database.
        run_id: Run identifier used in the ``cr.run_id = ?`` filter.
        limit: Optional ``LIMIT`` clause value. ``None`` means
            unlimited (the JSON sidecar code path uses this).

    Returns:
        List of dictionaries — one per pair row — preserving the
        ordering defined in ``sqlite-schema.md`` §5.6.
    """
    conn = _open_readonly(db_path)
    try:
        # FR-C-9: spec 023 wave adds review_status to the report. Pre-v6
        # databases (older fixtures + a small set of legacy installs)
        # rebuilt comparison_results without it; in that case the SELECT
        # falls back to a NULL literal so the report still renders.
        has_review_status = _has_review_status_column(conn)
        review_select = (
            "cr.review_status" if has_review_status else "NULL AS review_status"
        )
        query = _BASE_PAIR_QUERY.format(review_status_select=review_select)
        params: tuple[Any, ...] = (run_id,)
        if limit is not None:
            query = f"{query}\nLIMIT ?"
            params = (run_id, limit)
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()
    pairs: list[dict[str, Any]] = []
    for row in rows:
        rec = dict(row)
        rec["visually_demoted"] = _is_visually_demoted(rec.get("review_status"))
        pairs.append(rec)
    return pairs


def _has_review_status_column(conn: sqlite3.Connection) -> bool:
    """Return True iff ``comparison_results`` has the ``review_status`` column.

    The pre-v6 fixture rebuilds ``comparison_results`` without it; the
    static report degrades gracefully to ``review_status=NULL`` on those
    databases instead of failing the entire render.
    """
    rows = conn.execute("PRAGMA table_info('comparison_results')").fetchall()
    return any(row["name"] == "review_status" for row in rows)


def _fetch_run_meta(db_path: Path, run_id: str) -> dict[str, Any]:
    """Fetch the ``reuse_runs`` row keyed by ``run_id``.

    Args:
        db_path: Path to the SQLite v5 database.
        run_id: Run identifier.

    Returns:
        Dictionary of the run's metadata columns.

    Raises:
        LookupError: No row matched ``run_id``.
    """
    conn = _open_readonly(db_path)
    try:
        row = conn.execute(_RUN_META_QUERY, (run_id,)).fetchone()
    finally:
        conn.close()

    if row is None:
        raise LookupError(
            f"No reuse_runs row matched run_id={run_id!r}; "
            "report cannot be rendered without a run record."
        )
    return dict(row)


def _detect_metrics_guide_presence() -> tuple[bool, bool]:
    """Probe ``docs/`` for the spec 024 metrics-guide artifacts (FR-014).

    Returns:
        Tuple ``(pdf_exists, md_exists)``. Both are computed against
        :func:`Path.cwd` because the report HTML embeds *relative*
        links (``href="docs/reuse-metrics-guide.{pdf,md}"``) — the
        operator opens the HTML inside the same repo root where
        ``docs/`` lives. Tests that need to control the detection
        ``monkeypatch.chdir`` to a fake tree.
    """
    docs_dir = Path("docs")
    pdf_exists = (docs_dir / "reuse-metrics-guide.pdf").exists()
    md_exists = (docs_dir / "reuse-metrics-guide.md").exists()
    return pdf_exists, md_exists


def _render_index_html(
    path: Path,
    *,
    run_id: str,
    run_meta: dict[str, Any],
    pair_rows: list[dict[str, Any]],
    pair_total: int,
    top_n: int,
    enrichment_summary: dict[str, Any] | None = None,
) -> None:
    """Render the index.html.j2 template into ``path``.

    Args:
        path: Destination filesystem path for the rendered HTML.
        run_id: Run identifier (passed explicitly so the template can
            reference it even when ``run_meta`` is sparse).
        run_meta: ``reuse_runs`` row as a dict.
        pair_rows: Pair rows to render in the table (already capped).
        pair_total: Total threshold-passing pair count (for the
            "표시 건수" caption — independent of ``pair_rows`` length).
        top_n: Effective ``top_n`` argument (0 means "전수").
        enrichment_summary: Spec 024 enrichment aggregates (4 surfaces
            — pattern distribution, layer-action distribution, grade
            distribution, suspicion histogram). Always supplied in
            production; tests may pass ``None`` to skip the section.
    """
    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template(_INDEX_TEMPLATE_NAME)
    # Spec 024 FR-014 — embed the "메트릭 산출 방식 보기" link at the top
    # of the report when either docs/reuse-metrics-guide.{pdf,md} is
    # present on disk. PDF wins when both exist.
    metrics_guide_pdf_exists, metrics_guide_md_exists = (
        _detect_metrics_guide_presence()
    )
    html = template.render(
        run_id=run_id,
        department=run_meta.get("department", ""),
        mode=run_meta.get("mode", ""),
        status=run_meta.get("status", ""),
        reason=run_meta.get("reason"),
        resumable=run_meta.get("resumable", 0),
        cosine_threshold=run_meta.get("cosine_threshold", ""),
        fp_distance_threshold=run_meta.get("fp_distance_threshold", ""),
        since_ts=run_meta.get("since_ts"),
        started_at=run_meta.get("started_at", ""),
        ended_at=run_meta.get("ended_at"),
        total_pairs_completed=run_meta.get("total_pairs_completed", 0),
        pair_rows=pair_rows,
        pair_total=pair_total,
        top_n=top_n,
        enrichment_summary=enrichment_summary or {},
        metrics_guide_pdf_exists=metrics_guide_pdf_exists,
        metrics_guide_md_exists=metrics_guide_md_exists,
    )
    path.write_text(html, encoding="utf-8")
    restrict_file_mode(path)  # PII/evaluation data (audit C-1).


# ---------------------------------------------------------------------------
# Spec 024 T028 — enrichment summary aggregates for the 4 new surfaces
# ---------------------------------------------------------------------------


_SCORE_BINS: tuple[tuple[int, int], ...] = (
    (0, 10), (10, 20), (20, 30), (30, 40), (40, 50),
    (50, 60), (60, 70), (70, 80), (80, 90), (90, 100),
)


def _summarize_enrichment(db_path: Path, run_id: str) -> dict[str, Any]:
    """Aggregate spec 024 enrichment counts for the report's 4 surfaces.

    Returns a dict shaped as:

        {
          "pattern_counts": {<pattern>: int, ...},
          "layer_action_counts": {<layer>: {<action>: int}, ...},
          "grade_counts": {"critical": int, "high": int, ...},
          "score_histogram": [(label, count), ...]  # 10 bins
        }

    Args:
        db_path: SQLite v9 database.
        run_id: Restrict the aggregate to a single run.

    Returns:
        Aggregated counts as plain Python dicts/lists ready for
        Jinja2 rendering.
    """
    conn = _open_readonly(db_path)
    try:
        # Spec 024 enrichment columns may be absent on legacy fixtures
        # (pre-v2 DBs, mocked test schemas). Probe column existence and
        # fall back to an empty summary so the report still renders.
        existing_cols = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info('comparison_results')"
            ).fetchall()
        }
        required = {
            "reuse_pattern", "grade", "suspicion_score", "layer_attribution"
        }
        if not required.issubset(existing_cols):
            return {
                "pattern_counts": {},
                "layer_action_counts": {"A": {}, "B": {}, "C": {}, "D": {}},
                "grade_counts": {
                    "critical": 0, "high": 0, "moderate": 0, "normal": 0
                },
                "score_histogram": [
                    (f"{low}-{high}", 0) for (low, high) in _SCORE_BINS
                ],
            }
        rows = conn.execute(
            "SELECT reuse_pattern, grade, suspicion_score, layer_attribution "
            "FROM comparison_results WHERE run_id = ?",
            (run_id,),
        ).fetchall()
    finally:
        conn.close()

    pattern_counts: dict[str, int] = {}
    grade_counts: dict[str, int] = {
        "critical": 0, "high": 0, "moderate": 0, "normal": 0
    }
    layer_action_counts: dict[str, dict[str, int]] = {
        "A": {}, "B": {}, "C": {}, "D": {}
    }
    histogram: list[int] = [0] * len(_SCORE_BINS)

    for row in rows:
        pattern = row["reuse_pattern"]
        if pattern:
            pattern_counts[pattern] = pattern_counts.get(pattern, 0) + 1
        grade = row["grade"]
        if grade in grade_counts:
            grade_counts[grade] += 1
        score = row["suspicion_score"]
        if score is not None:
            for idx, (low, high) in enumerate(_SCORE_BINS):
                is_last_bin = idx == len(_SCORE_BINS) - 1
                if low <= score < high or (is_last_bin and score == high):
                    histogram[idx] += 1
                    break
        attribution_json = row["layer_attribution"]
        if attribution_json:
            try:
                parsed = json.loads(attribution_json)
            except (json.JSONDecodeError, TypeError):
                parsed = []
            for item in parsed:
                layer = item.get("layer")
                action = item.get("action")
                if layer in layer_action_counts and action:
                    bucket = layer_action_counts[layer]
                    bucket[action] = bucket.get(action, 0) + 1

    score_histogram = [
        (f"{low}-{high}", histogram[idx])
        for idx, (low, high) in enumerate(_SCORE_BINS)
    ]
    return {
        "pattern_counts": pattern_counts,
        "layer_action_counts": layer_action_counts,
        "grade_counts": grade_counts,
        "score_histogram": score_histogram,
    }


def _atomic_write_json(path: Path, payload: Any) -> None:
    """Write ``payload`` to ``path`` atomically via tmp + :func:`os.replace`.

    Args:
        path: Destination JSON file path.
        payload: Any JSON-serialisable object.
    """
    parent = path.parent
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=str(parent),
        prefix=path.name + ".",
        suffix=".tmp",
        delete=False,
    ) as tmp:
        json.dump(payload, tmp, ensure_ascii=False, indent=2, default=str)
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, path)
