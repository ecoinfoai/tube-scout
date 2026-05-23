"""Integration tests for the admin reuse pair detail page (T031 + T032 RED).

Targets spec 023 FR-C-1 ~ FR-C-8 surfaces:

* T031: unauthenticated 401, cross-department 403, owner 200, unknown
  pair_id 404, template extends base layout.
* T032: CSV export includes all PairDetail parameters; JSON export
  round-trips through Pydantic v2.

These tests exercise ``GET /admin/reuse/{department_alias}/pairs/{pair_id}``
and the matching ``/export.csv`` + ``/export.json`` companions. They
construct a minimal SQLite ``content_reuse.db`` with one ``reuse_runs``
+ one ``comparison_results`` + two ``match_spans`` rows + two
``video_metadata`` rows so the repo can join them into a ``PairDetail``.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

import bcrypt
import pytest
from httpx import ASGITransport, AsyncClient

USERNAME = "ops"
PASSWORD = "S3cret-Pass!"
SECRET = "x" * 32
DEPT = "nursing"


@pytest.fixture
def admin_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    pw_hash = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()
    monkeypatch.setenv("TUBE_SCOUT_ADMIN_USERNAME", USERNAME)
    monkeypatch.setenv("TUBE_SCOUT_ADMIN_PASSWORD_BCRYPT", pw_hash)
    monkeypatch.setenv("TUBE_SCOUT_SESSION_SECRET", SECRET)
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(tmp_path / "cfg"))
    (tmp_path / "state").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cfg").mkdir(parents=True, exist_ok=True)
    return tmp_path


def _build_client(app) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://test",
        follow_redirects=False,
    )


def _seed_db(state_dir: Path) -> tuple[Path, int]:
    """Create a minimal ``content_reuse.db`` with one pair and two spans.

    Returns:
        (db_path, pair_id).
    """
    from tube_scout.storage import content_db, migrate

    db_dir = state_dir / "departments" / DEPT / "02_analyze" / "content"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "content_reuse.db"

    db = content_db.ContentDB(db_path)
    db.close()
    # Apply v2/v3/v4 (content_db) + v5/v6/v7 (migrate) so reuse_runs +
    # match_spans + tier1_/tier2_ columns exist.
    content_db.migrate_to_v2(db_path)
    content_db.migrate_to_v3(db_path)
    content_db.migrate_to_v4(db_path)
    migrate.migrate_to_v5(db_path)
    migrate.migrate_to_v6(db_path)
    migrate.migrate_to_v7(db_path)

    conn = sqlite3.connect(str(db_path))
    # FKs left OFF in this fixture: the v6 rename-copy-drop leaves
    # match_spans' textual FK pointing to the dropped intermediate
    # ``_v5_comparison_results``; recreating match_spans would re-bind
    # the reference but is outside the scope of these tests. The repo
    # under test only reads, so FK enforcement is unnecessary here.
    conn.execute("PRAGMA foreign_keys=OFF")
    cur = conn.cursor()
    now = datetime.now(UTC).isoformat()
    cur.execute(
        "INSERT INTO channel_metadata (channel_id, channel_alias, source, ingested_at) "
        "VALUES (?, ?, 'takeout', ?)",
        ("ch_nursing", DEPT, now),
    )
    cur.execute(
        "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
        "source, ingested_at) VALUES (?, ?, ?, ?, 'takeout', ?)",
        ("vidA", "ch_nursing", "강의 A", 1800.0, now),
    )
    cur.execute(
        "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
        "source, ingested_at) VALUES (?, ?, ?, ?, 'takeout', ?)",
        ("vidB", "ch_nursing", "강의 B", 1820.0, now),
    )
    cur.execute(
        "INSERT INTO audio_fingerprint (video_id, fingerprint, duration, extracted_at) "
        "VALUES (?, ?, ?, ?)",
        ("vidA", b"\x00" * 8000, 1800.0, now),
    )
    cur.execute(
        "INSERT INTO audio_fingerprint (video_id, fingerprint, duration, extracted_at) "
        "VALUES (?, ?, ?, ?)",
        ("vidB", b"\x00" * 8500, 1820.0, now),
    )
    cur.execute(
        "INSERT INTO reuse_runs (run_id, department, mode, cosine_threshold, "
        "fp_distance_threshold, started_at, status) VALUES (?, ?, 'full', 0.6, 800, ?, 'success')",
        ("run-test-001", DEPT, now),
    )
    cur.execute(
        "INSERT INTO comparison_results ("
        "run_id, video_a_id, video_b_id, source_video_id, target_video_id, "
        "tier1_cosine_score, tier1_fp_hamming, tier2_evidence_score, "
        "span_info_json, confidence, evaluated_at, created_at, "
        "i1_hash_match, matching_mode"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'M-default')",
        (
            "run-test-001",
            "vidA",
            "vidB",
            "vidA",
            "vidB",
            0.91,
            1200,
            0.82,
            None,
            "high",
            now,
            now,
        ),
    )
    pair_id = cur.lastrowid
    cur.execute(
        "INSERT INTO match_spans ("
        "comparison_id, span_index, start_a_seconds, end_a_seconds, "
        "start_b_seconds, end_b_seconds, length_seconds, matched_text_sample, "
        "baseline_subtracted, whitelisted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0)",
        (pair_id, 0, 120.0, 165.0, 130.0, 175.0, 45.0, "샘플 텍스트 A"),
    )
    cur.execute(
        "INSERT INTO match_spans ("
        "comparison_id, span_index, start_a_seconds, end_a_seconds, "
        "start_b_seconds, end_b_seconds, length_seconds, matched_text_sample, "
        "baseline_subtracted, whitelisted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0)",
        (pair_id, 1, 300.0, 360.0, 310.0, 370.0, 60.0, "샘플 텍스트 B"),
    )
    conn.commit()
    conn.close()
    return db_path, pair_id


def _seed_department(alias: str = DEPT) -> None:
    """Seed a department row in the admin SQLite (for ownership lookups)."""
    from tube_scout.web.repo import db as web_db
    from tube_scout.web.repo.departments_repo import DepartmentsRepo

    web_db.bootstrap()
    DepartmentsRepo().add(
        {
            "alias": alias,
            "display_name": f"{alias} 학과",
            "channel_id_env": f"TUBE_SCOUT_CHANNEL_ID_{alias.upper()}",
            "client_secret_env": f"TUBE_SCOUT_CLIENT_SECRET_{alias.upper()}",
            "api_key_env": f"TUBE_SCOUT_API_KEY_{alias.upper()}",
            "registered_at": datetime.now(UTC).isoformat(),
        }
    )


async def _login(client: AsyncClient) -> None:
    form = await client.get("/login")
    csrf = re.search(
        r'name="csrf_token"\s+value="([0-9a-f]{32})"', form.text
    ).group(1)
    resp = await client.post(
        "/login",
        data={"username": USERNAME, "password": PASSWORD, "csrf_token": csrf},
    )
    assert resp.status_code in {302, 303}


def _forge_session_cookie(*, department_alias: str | None = None) -> str:
    """Forge a signed session cookie for ownership-mismatch tests."""
    from tube_scout.web.middleware.session import SessionSigner

    signer = SessionSigner(secret=SECRET)
    payload: dict = {
        "username": USERNAME,
        "issued_at": int(time.time()),
        "last_active": int(time.time()),
        "csrf_token": "0" * 32,
    }
    if department_alias is not None:
        payload["department_alias"] = department_alias
    return signer.sign(payload)


# ---------------------------------------------------------------------------
# T031 — GET pair detail integration tests
# ---------------------------------------------------------------------------


async def test_unauthenticated_returns_401(admin_env: Path) -> None:
    """No session cookie MUST result in 401 / redirect (NOT 200)."""
    from tube_scout.web.app import create_app

    _seed_db(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1")
    # Spec contract says 401; existing middleware uses 302→/login.
    # Either is acceptable as "unauthenticated rejection".
    assert resp.status_code in {302, 303, 401}
    if resp.status_code in {302, 303}:
        assert "/login" in resp.headers.get("location", "")


async def test_foreign_department_returns_403(admin_env: Path) -> None:
    """Authenticated session with a non-matching department claim MUST get 403."""
    from tube_scout.web.app import create_app

    _seed_db(admin_env / "state")
    _seed_department()
    _seed_department(alias="other")

    foreign_cookie = _forge_session_cookie(department_alias="other")
    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            client.cookies.set("session", foreign_cookie)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1")
    assert resp.status_code == 403


async def test_owner_gets_pair_detail(admin_env: Path) -> None:
    """Logged-in admin SHOULD see the rendered pair-detail HTML with the pair id + run id."""
    from tube_scout.web.app import create_app

    _, pair_id = _seed_db(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{pair_id}")
    assert resp.status_code == 200, resp.text[:500]
    body = resp.text
    assert "run-test-001" in body
    assert "vidA" in body and "vidB" in body
    # Pair detail page must render section markers for FR-C-1..FR-C-8
    assert "raw-signals" in body or "raw_signals" in body or "tier1" in body
    assert "evidence" in body.lower() or "evidence_score" in body
    # Narrative section must surface
    assert "narrative" in body.lower() or "자막 일치 구간" in body


async def test_unknown_pair_id_returns_404(admin_env: Path) -> None:
    """Nonexistent pair_id MUST get 404 with the route's own HTML page."""
    from tube_scout.web.app import create_app

    _seed_db(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/9999999")
    assert resp.status_code == 404
    assert "html" in resp.headers.get("content-type", "").lower()


async def test_template_extends_base_layout(admin_env: Path) -> None:
    """Pair detail HTML MUST extend base.html (carries the page header + CSS link)."""
    from tube_scout.web.app import create_app

    _, pair_id = _seed_db(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{pair_id}")
    assert resp.status_code == 200
    body = resp.text
    assert "<!DOCTYPE html>" in body
    assert "Tube Scout 운영 콘솔" in body
    assert '/static/css/app.css' in body
    assert '<main class="page-main">' in body


# ---------------------------------------------------------------------------
# T032 — export endpoint tests
# ---------------------------------------------------------------------------


async def test_csv_export_includes_all_parameters(admin_env: Path) -> None:
    """CSV export MUST include all PairDetail parameter columns (header row)."""
    from tube_scout.web.app import create_app

    _, pair_id = _seed_db(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(
                f"/admin/reuse/{DEPT}/pairs/{pair_id}/export.csv"
            )
    assert resp.status_code == 200, resp.text[:300]
    ctype = resp.headers.get("content-type", "")
    assert "text/csv" in ctype.lower()

    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    assert len(rows) >= 2, "CSV must contain header + at least one data row"
    headers = rows[0]
    # Core PairDetail surfaces that MUST be in the CSV header:
    must_have = [
        "pair_id",
        "video_a_id",
        "video_b_id",
        "department",
        "run_id",
        "tier1_cosine_score",
        "tier1_fp_hamming",
        "tier2_subtitle_score",
        "tier2_fingerprint_score",
        "evidence_score",
        "confidence",
        "high_cutoff_hard",
        "medium_cutoff_hard",
        "subtitle_weight",
        "fingerprint_weight",
        "blend_input_enum",
        "review_status",
    ]
    for name in must_have:
        assert name in headers, f"CSV header missing required column: {name!r}"


async def test_json_export_pydantic_round_trip(admin_env: Path) -> None:
    """JSON export MUST round-trip through Pydantic v2 PairDetail."""
    from pydantic import ValidationError

    from tube_scout.models.reuse_v2 import PairDetail
    from tube_scout.web.app import create_app

    _, pair_id = _seed_db(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(
                f"/admin/reuse/{DEPT}/pairs/{pair_id}/export.json"
            )
    assert resp.status_code == 200, resp.text[:300]
    ctype = resp.headers.get("content-type", "")
    assert "application/json" in ctype.lower()

    payload = json.loads(resp.text)
    assert isinstance(payload, dict)
    try:
        round_tripped = PairDetail.model_validate(payload)
    except ValidationError as exc:
        pytest.fail(f"JSON export did not round-trip: {exc}")
    assert round_tripped.pair_id == pair_id
    assert round_tripped.video_a_id == "vidA"
    assert round_tripped.video_b_id == "vidB"
    assert round_tripped.department == DEPT
    assert round_tripped.confidence == "high"


# ---------------------------------------------------------------------------
# T049 — POST review / phrases / baseline-seeds endpoints
# ---------------------------------------------------------------------------


async def _login_capture_csrf(client: AsyncClient, *, pair_id: int) -> str:
    """Login + GET the pair detail page to capture the session-bound csrf token.

    The CSRF token rendered in any authenticated form is bound to the
    server-side session (verified via constant-time compare). The
    login-form token is only valid for the login POST and is discarded
    afterward, so we have to read a fresh token from a page rendered
    while the verified session is active.
    """
    form = await client.get("/login")
    login_csrf = re.search(
        r'name="csrf_token"\s+value="([0-9a-f]{32})"', form.text
    ).group(1)
    resp = await client.post(
        "/login",
        data={"username": USERNAME, "password": PASSWORD, "csrf_token": login_csrf},
    )
    assert resp.status_code in {302, 303}
    detail = await client.get(f"/admin/reuse/{DEPT}/pairs/{pair_id}")
    assert detail.status_code == 200, detail.text[:200]
    match = re.search(r'name="csrf_token"\s+value="([0-9a-f]{32})"', detail.text)
    assert match, "csrf token not found on pair detail form"
    return match.group(1)


async def test_review_post_updates_db(admin_env: Path) -> None:
    """POST /review with action=mark_fp updates review_status + redirects (303)."""
    from tube_scout.web.app import create_app

    db_path, pair_id = _seed_db(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            csrf = await _login_capture_csrf(client, pair_id=pair_id)
            resp = await client.post(
                f"/admin/reuse/{DEPT}/pairs/{pair_id}/review",
                data={"action": "mark_fp", "csrf_token": csrf},
            )
    assert resp.status_code == 303, resp.text[:300]
    assert resp.headers.get("location", "").endswith(f"/pairs/{pair_id}")

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT review_status, reviewed_by FROM comparison_results WHERE id = ?",
            (pair_id,),
        ).fetchone()
    finally:
        conn.close()
    assert row[0] == "FALSE_POSITIVE"
    assert row[1] == USERNAME


async def test_invalid_review_action_returns_422(admin_env: Path) -> None:
    """POST /review with an unknown action MUST return 422 (Pydantic Literal fail)."""
    from tube_scout.web.app import create_app

    _, pair_id = _seed_db(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            csrf = await _login_capture_csrf(client, pair_id=pair_id)
            resp = await client.post(
                f"/admin/reuse/{DEPT}/pairs/{pair_id}/review",
                data={"action": "bogus_action", "csrf_token": csrf},
            )
    assert resp.status_code == 422, resp.text[:300]


async def test_phrase_whitelist_insert_visible_to_next_analyze(admin_env: Path) -> None:
    """POST /phrases inserts a phrase_whitelist row visible to subsequent reads."""
    from tube_scout.services.phrase_whitelist import normalize_phrase
    from tube_scout.web.app import create_app

    db_path, pair_id = _seed_db(admin_env / "state")
    # Seed a professor row so the FK has a target if PRAGMA enforces it.
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO professor_pool (professor_id, display_name, created_at, "
        "created_by) VALUES (?, ?, ?, ?)",
        ("prof-park", "Park", datetime.now(UTC).isoformat(), "ops"),
    )
    conn.commit()
    conn.close()
    _seed_department()

    raw_phrase = "  안녕하세요 여러분  "

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            csrf = await _login_capture_csrf(client, pair_id=pair_id)
            resp = await client.post(
                f"/admin/reuse/{DEPT}/phrases",
                data={
                    "professor_id": "prof-park",
                    "phrase_normalized": raw_phrase,
                    "csrf_token": csrf,
                },
            )
    assert resp.status_code == 303, resp.text[:300]

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT phrase_normalized, phrase_raw, registered_by FROM "
            "phrase_whitelist WHERE professor_id = ?",
            ("prof-park",),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] == normalize_phrase(raw_phrase)
    assert row[2] == USERNAME


async def test_baseline_seed_insert(admin_env: Path) -> None:
    """POST /baseline-seeds inserts a baseline_corpus row tagged ``seeded=0``."""
    from tube_scout.services.phrase_whitelist import normalize_phrase
    from tube_scout.web.app import create_app

    db_path, pair_id = _seed_db(admin_env / "state")
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO professor_pool (professor_id, display_name, created_at, "
        "created_by) VALUES (?, ?, ?, ?)",
        ("prof-park", "Park", datetime.now(UTC).isoformat(), "ops"),
    )
    conn.commit()
    conn.close()
    _seed_department()

    raw_phrase = "그 결과를 봅시다."

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            csrf = await _login_capture_csrf(client, pair_id=pair_id)
            resp = await client.post(
                f"/admin/reuse/{DEPT}/baseline-seeds",
                data={
                    "professor_id": "prof-park",
                    "phrase_normalized": raw_phrase,
                    "weight": "2.0",
                    "csrf_token": csrf,
                },
            )
    assert resp.status_code == 303, resp.text[:300]

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT phrase_normalized, phrase_raw, seeded, registered_by FROM "
            "baseline_corpus WHERE professor_id = ?",
            ("prof-park",),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] == normalize_phrase(raw_phrase)
    assert row[2] == 0  # operator-seeded (vs. bootstrap=1)
    assert row[3] == USERNAME


async def test_dashboard_demotes_false_positive_pair(admin_env: Path) -> None:
    """After marking FP, GET pair detail MUST surface the visually_demoted CSS class.

    FR-C-9 visual demotion: the pair-detail (and dashboard) HTML MUST
    carry a ``visually-demoted`` marker once review_status flips to
    FALSE_POSITIVE/CONFIRMED_DUPLICATE so operators see at a glance
    that the row has been deprioritised.
    """
    from tube_scout.web.app import create_app

    db_path, pair_id = _seed_db(admin_env / "state")
    _seed_department()

    # Mark the pair FALSE_POSITIVE directly in the DB so we exercise the
    # render path independently of the POST handler.
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "UPDATE comparison_results SET review_status='FALSE_POSITIVE', "
        "reviewed_at=?, reviewed_by=? WHERE id = ?",
        (datetime.now(UTC).isoformat(), USERNAME, pair_id),
    )
    conn.commit()
    conn.close()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{pair_id}")
    assert resp.status_code == 200, resp.text[:300]
    body = resp.text
    assert "visually-demoted" in body, (
        "demoted CSS class missing from rendered pair detail"
    )
    # The Korean tag for FALSE_POSITIVE — confirms FR-C-9 wording.
    assert "검토 완료: FP" in body or "FALSE_POSITIVE" in body
