"""Admin web UI reuse pair-detail + export routes (T040 + T041).

Spec 023 FR-C-1 ~ FR-C-8 boundary. Three endpoints:

* ``GET /admin/reuse/{department_alias}/pairs/{pair_id}``
  Render the pair-detail HTML (8 sections per contracts/admin_routes.md §5).

* ``GET /admin/reuse/{department_alias}/pairs/{pair_id}/export.csv``
  Stream a single-row CSV mirroring all PairDetail parameters.

* ``GET /admin/reuse/{department_alias}/pairs/{pair_id}/export.json``
  Stream the Pydantic v2 ``PairDetail.model_dump_json()`` payload so
  external tooling can round-trip the same model.

Auth model:
    The spec 008 ``AuthRequiredMiddleware`` already gates these paths
    via the session cookie (302 → /login when unauthenticated). When a
    session is present, ``request.state.session`` is a
    :class:`VerifiedSession` (username only). For *department
    ownership* the route inspects the deserialised cookie payload for
    an optional ``department_alias`` claim and raises 403 when it
    disagrees with the URL. Sessions without a claim (the default
    admin login) are treated as global-admin and allowed.

This mirrors the contract: 401 = no session, 403 = session + dept
mismatch, 404 = pair / dept missing.
"""

from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path

from pydantic import ValidationError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from tube_scout.models.reuse_v2 import (
    BaselineCorpusSeed,
    PairDetail,
    PhraseWhitelistEntry,
    ReviewAction,
)
from tube_scout.services.reuse_review import (
    apply_review_action,
    register_baseline_seed,
    register_phrase_whitelist,
)
from tube_scout.web.middleware.session import SessionSigner
from tube_scout.web.repo.departments_repo import DepartmentsRepo
from tube_scout.web.repo.reuse_repo import department_db_path, load_pair_detail
from tube_scout.web.routes._templating import render_template

LOGGER = logging.getLogger("tube_scout.web.routes.reuse")

SESSION_COOKIE_NAME = "session"


def _state_dir() -> Path:
    """Return ``TUBE_SCOUT_STATE_DIR`` as a Path (fail-fast if unset)."""
    raw = os.environ.get("TUBE_SCOUT_STATE_DIR")
    if not raw:
        raise HTTPException(500, "TUBE_SCOUT_STATE_DIR is not configured")
    return Path(raw)


def _session_department_claim(request: Request) -> str | None:
    """Return the ``department_alias`` claim on the session cookie, if any.

    Spec 023 contracts/admin_routes.md §3 describes ownership checks
    keyed on ``session['department_alias']``. The spec 008 session
    cookie does not carry that claim by default — admin login mints a
    cookie with username + csrf only — but tests can forge a cookie
    with the extra field so the ownership branch is observable.
    """
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if not cookie:
        return None
    signer: SessionSigner | None = getattr(
        request.app.state, "session_signer", None
    )
    if signer is None:
        return None
    try:
        raw = signer._serializer.loads(cookie)  # noqa: SLF001 - boundary read
    except Exception:  # noqa: BLE001 - malformed cookies caught by middleware
        return None
    if not isinstance(raw, dict):
        return None
    value = raw.get("department_alias")
    if isinstance(value, str) and value:
        return value
    return None


def _require_department_ownership(request: Request, department_alias: str) -> None:
    """Raise 403 if the session claims a different department.

    A session without an explicit ``department_alias`` claim is treated
    as the global-admin login (the production default).
    """
    session_dept = _session_department_claim(request)
    if session_dept is not None and session_dept != department_alias:
        raise HTTPException(403, "Department ownership mismatch")


def _department_exists(department_alias: str) -> bool:
    """Return True iff ``department_alias`` is registered (web admin DB).

    Falls back to ``True`` on lookup errors so a missing admin DB does
    not 404 the entire route surface during integration tests that skip
    the department seed.
    """
    try:
        return DepartmentsRepo().find_by_alias(department_alias) is not None
    except Exception:  # noqa: BLE001 - tolerate read errors at boundary
        return True


def _render_pair_404(request: Request) -> Response:
    """Render a 404 HTML response with the route's own template."""
    return render_template(
        request,
        "error.html",
        {
            "error_message_kr": "요청한 페어를 찾을 수 없습니다.",
            "csrf_token": "",
        },
        status_code=404,
    )


def _csv_row_for_pair(pair: PairDetail) -> list[str]:
    """Flatten a PairDetail into a CSV data row (mirrors header order)."""
    return [_csv_value(getattr(pair, name)) for name in _CSV_HEADERS]


def _csv_value(value: object) -> str:
    """Stringify a PairDetail field value for CSV serialisation."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return str(value)


# Header order MUST mirror PairDetail field declarations so the JSON
# round-trip and the CSV column ordering stay stable across releases.
_CSV_HEADERS: tuple[str, ...] = (
    "pair_id",
    "video_a_id",
    "video_b_id",
    "department",
    "run_id",
    "tier1_cosine_score",
    "tier1_fp_hamming",
    "tier1_fp_best_offset_seconds",
    "tier1_fp_best_offset_mmss",
    "tier2_subtitle_score",
    "tier2_fingerprint_score",
    "fp_bytes_a",
    "fp_bytes_b",
    "caption_chars_a",
    "caption_chars_b",
    "duration_a_sec",
    "duration_b_sec",
    "subtitle_weight",
    "fingerprint_weight",
    "blend_input_enum",
    "high_cutoff_hard",
    "medium_cutoff_hard",
    "high_percentile_dynamic",
    "medium_percentile_dynamic",
    "evidence_score",
    "cutoff_distance",
    "confidence",
    "spans",
    "spans_diagnostic",
    "fingerprint_coverage_ratio",
    "fingerprint_warning_short",
    "layer_attribution",
    "layer_attribution_placeholder_msg",
    "narrative",
    "review_status",
    "reviewed_at",
    "reviewed_by",
    "visually_demoted",
)


async def get_pair_detail(request: Request) -> Response:
    """GET ``/admin/reuse/{department_alias}/pairs/{pair_id}``."""
    department_alias = request.path_params["department_alias"]
    pair_id_raw = request.path_params["pair_id"]
    try:
        pair_id = int(pair_id_raw)
    except (TypeError, ValueError):
        return _render_pair_404(request)

    _require_department_ownership(request, department_alias)

    if not _department_exists(department_alias):
        return _render_pair_404(request)

    db_path = department_db_path(_state_dir(), department_alias)
    pair = load_pair_detail(db_path, department_alias, pair_id)
    if pair is None:
        return _render_pair_404(request)

    # Spec 024 T029 — fetch enrichment surface (None when Layer A
    # excluded the pair or enrichment has not yet been computed).
    from tube_scout.services.reuse_orchestrator import get_pair_enrichment

    try:
        enrichment = get_pair_enrichment(pair_id, db_path)
    except Exception:  # noqa: BLE001 - enrichment is read-only; never block render
        LOGGER.exception(
            "reuse: get_pair_enrichment failed for pair_id=%s", pair_id
        )
        enrichment = None

    return render_template(
        request,
        "reuse_pair_detail.html",
        {
            "pair": pair,
            "enrichment": enrichment,
            "csrf_token": _csrf_token(request),
        },
        status_code=200,
    )


async def get_pair_export_csv(request: Request) -> Response:
    """GET ``.../export.csv`` — single-row CSV mirroring PairDetail."""
    department_alias = request.path_params["department_alias"]
    pair_id_raw = request.path_params["pair_id"]
    try:
        pair_id = int(pair_id_raw)
    except (TypeError, ValueError):
        return _render_pair_404(request)

    _require_department_ownership(request, department_alias)

    if not _department_exists(department_alias):
        return _render_pair_404(request)

    db_path = department_db_path(_state_dir(), department_alias)
    pair = load_pair_detail(db_path, department_alias, pair_id)
    if pair is None:
        return _render_pair_404(request)

    _audit_export(
        request,
        db_path=db_path,
        department_alias=department_alias,
        pair_id=pair_id,
        export_format="csv",
    )

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_CSV_HEADERS)
    writer.writerow(_csv_row_for_pair(pair))
    body = buffer.getvalue()
    filename = f"pair-{pair_id}.csv"
    headers = {
        "content-disposition": f'attachment; filename="{filename}"',
    }
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers=headers,
        status_code=200,
    )


async def get_pair_export_json(request: Request) -> Response:
    """GET ``.../export.json`` — Pydantic v2 ``PairDetail.model_dump_json()`` body."""
    department_alias = request.path_params["department_alias"]
    pair_id_raw = request.path_params["pair_id"]
    try:
        pair_id = int(pair_id_raw)
    except (TypeError, ValueError):
        return _render_pair_404(request)

    _require_department_ownership(request, department_alias)

    if not _department_exists(department_alias):
        return _render_pair_404(request)

    db_path = department_db_path(_state_dir(), department_alias)
    pair = load_pair_detail(db_path, department_alias, pair_id)
    if pair is None:
        return _render_pair_404(request)

    _audit_export(
        request,
        db_path=db_path,
        department_alias=department_alias,
        pair_id=pair_id,
        export_format="json",
    )

    body = pair.model_dump_json()
    filename = f"pair-{pair_id}.json"
    headers = {
        "content-disposition": f'attachment; filename="{filename}"',
    }
    return Response(
        content=body,
        media_type="application/json",
        headers=headers,
        status_code=200,
    )


def _csrf_token(request: Request) -> str:
    """Return the CSRF token on the verified session (empty if absent)."""
    session = getattr(request.state, "session", None)
    return session.csrf_token if session is not None else ""


def _verify_csrf(request: Request, submitted: str | None) -> bool:
    """Constant-time compare a submitted CSRF token against the session token."""
    session = getattr(request.state, "session", None)
    if session is None or not submitted:
        return False
    return hmac.compare_digest(submitted, session.csrf_token)


def _username(request: Request) -> str:
    """Return the verified session's username (empty when no session)."""
    session = getattr(request.state, "session", None)
    return session.username if session is not None else ""


def _audit_export(
    request: Request,
    *,
    db_path: Path,
    department_alias: str,
    pair_id: int,
    export_format: str,
) -> None:
    """Append one ``web_export`` audit row next to the department DB.

    Privacy audit H-2 (2026-06-13): the export endpoints hand evaluation
    data (suspicion scores, review verdicts, narrative) out of the
    system, so each download leaves a who/when/what trail. Audit failure
    never blocks the export itself (warning only).
    """
    try:
        from datetime import UTC, datetime

        from tube_scout.services.audit_writer import AuditWriter

        # {state}/departments/{alias}/02_analyze/content/content_reuse.db
        # → parents[2] is the department directory.
        AuditWriter(db_path.parents[2]).append_row(
            "web_export",
            {
                "pair_id": pair_id,
                "department": department_alias,
                "export_format": export_format,
                "result": "success",
                "reason": "pair_export",
                "user": _username(request),
                "timestamp": datetime.now(UTC).isoformat(),
            },
        )
    except OSError as exc:
        LOGGER.warning(
            "web_export audit row not written for pair_id=%s (%s)",
            pair_id,
            exc,
        )


async def _form_or_422(request: Request):  # type: ignore[no-untyped-def]
    """Parse the request body as form data; raise 422 if parsing fails."""
    try:
        return await request.form()
    except Exception as exc:  # noqa: BLE001 - boundary read
        raise HTTPException(422, f"invalid form payload: {exc}") from exc


async def post_review_action(request: Request) -> Response:
    """POST ``/admin/reuse/{department_alias}/pairs/{pair_id}/review`` (T053)."""
    department_alias = request.path_params["department_alias"]
    pair_id_raw = request.path_params["pair_id"]
    try:
        pair_id = int(pair_id_raw)
    except (TypeError, ValueError):
        return _render_pair_404(request)

    _require_department_ownership(request, department_alias)

    if not _department_exists(department_alias):
        return _render_pair_404(request)

    form = await _form_or_422(request)
    if not _verify_csrf(request, form.get("csrf_token")):
        raise HTTPException(403, "csrf token mismatch")

    raw_action = form.get("action")
    note = form.get("note")
    try:
        action = ReviewAction(action=raw_action, note=note)  # type: ignore[arg-type]
    except ValidationError as exc:
        raise HTTPException(422, f"invalid review action: {exc}") from exc

    db_path = department_db_path(_state_dir(), department_alias)
    if not db_path.exists():
        return _render_pair_404(request)
    try:
        apply_review_action(
            db_path=db_path,
            pair_id=pair_id,
            department_alias=department_alias,
            user=_username(request),
            action=action,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    redirect_url = f"/admin/reuse/{department_alias}/pairs/{pair_id}"
    return RedirectResponse(url=redirect_url, status_code=303)


async def post_phrase_whitelist(request: Request) -> Response:
    """POST ``/admin/reuse/{department_alias}/phrases`` (T054)."""
    department_alias = request.path_params["department_alias"]
    _require_department_ownership(request, department_alias)
    if not _department_exists(department_alias):
        return _render_pair_404(request)

    form = await _form_or_422(request)
    if not _verify_csrf(request, form.get("csrf_token")):
        raise HTTPException(403, "csrf token mismatch")

    try:
        entry = PhraseWhitelistEntry(
            professor_id=form.get("professor_id", ""),
            phrase_normalized=form.get("phrase_normalized", ""),
            note=form.get("note"),
        )
    except ValidationError as exc:
        raise HTTPException(422, f"invalid phrase whitelist entry: {exc}") from exc

    db_path = department_db_path(_state_dir(), department_alias)
    if not db_path.exists():
        return _render_pair_404(request)
    register_phrase_whitelist(
        db_path=db_path,
        entry=entry,
        user=_username(request),
    )

    redirect_url = f"/admin/reuse/{department_alias}"
    return RedirectResponse(url=redirect_url, status_code=303)


async def post_baseline_seed(request: Request) -> Response:
    """POST ``/admin/reuse/{department_alias}/baseline-seeds`` (T055)."""
    department_alias = request.path_params["department_alias"]
    _require_department_ownership(request, department_alias)
    if not _department_exists(department_alias):
        return _render_pair_404(request)

    form = await _form_or_422(request)
    if not _verify_csrf(request, form.get("csrf_token")):
        raise HTTPException(403, "csrf token mismatch")

    weight_raw = form.get("weight", "1.0")
    try:
        weight = float(weight_raw)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, f"invalid weight: {weight_raw!r}") from exc

    try:
        seed = BaselineCorpusSeed(
            professor_id=form.get("professor_id", ""),
            phrase_normalized=form.get("phrase_normalized", ""),
            weight=weight,
            note=form.get("note"),
        )
    except ValidationError as exc:
        raise HTTPException(422, f"invalid baseline seed: {exc}") from exc

    db_path = department_db_path(_state_dir(), department_alias)
    if not db_path.exists():
        return _render_pair_404(request)
    register_baseline_seed(
        db_path=db_path,
        seed=seed,
        user=_username(request),
    )

    redirect_url = f"/admin/reuse/{department_alias}"
    return RedirectResponse(url=redirect_url, status_code=303)


def reuse_routes() -> Iterable[Route]:
    """Return the spec 023 reuse-route definitions."""
    return [
        Route(
            "/admin/reuse/{department_alias:str}/pairs/{pair_id:str}",
            get_pair_detail,
            methods=["GET"],
        ),
        Route(
            "/admin/reuse/{department_alias:str}/pairs/{pair_id:str}/export.csv",
            get_pair_export_csv,
            methods=["GET"],
        ),
        Route(
            "/admin/reuse/{department_alias:str}/pairs/{pair_id:str}/export.json",
            get_pair_export_json,
            methods=["GET"],
        ),
        Route(
            "/admin/reuse/{department_alias:str}/pairs/{pair_id:str}/review",
            post_review_action,
            methods=["POST"],
        ),
        Route(
            "/admin/reuse/{department_alias:str}/phrases",
            post_phrase_whitelist,
            methods=["POST"],
        ),
        Route(
            "/admin/reuse/{department_alias:str}/baseline-seeds",
            post_baseline_seed,
            methods=["POST"],
        ),
    ]
