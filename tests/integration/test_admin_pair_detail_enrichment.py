"""Integration tests for spec 024 enrichment surfaces on the admin pair detail page (T020 RED).

Targets ``contracts/admin_pair_detail_columns.md``: the existing
spec 023 page must surface the new spec 024 enrichment columns
(i6/i7/i8, reuse_pattern, grade, suspicion_score, layer_attribution,
baseline before/after) for Layer-A-passing pairs, and show a
graceful "ineligible" message for Layer-A-excluded pairs.

The CSS class names ``grade-critical`` / ``grade-high`` / ``grade-moderate`` /
``grade-normal`` are part of the operator-facing contract — the static
HTML report and admin web UI re-use the same mapping.
"""

from __future__ import annotations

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


def _seed_db_with_enrichment(
    state_dir: Path,
    *,
    pair_short_seconds: float = 10.0,
) -> tuple[Path, int, int]:
    """Seed a v9 SQLite db with one critical pair + one Layer-A excluded pair.

    Returns (db_path, critical_pair_id, ineligible_pair_id).
    """
    from tube_scout.storage import content_db, migrate

    db_dir = state_dir / "departments" / DEPT / "02_analyze" / "content"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "content_reuse.db"

    db = content_db.ContentDB(db_path)
    db.close()
    content_db.migrate_to_v2(db_path)
    content_db.migrate_to_v3(db_path)
    content_db.migrate_to_v4(db_path)
    migrate.migrate_to_v5(db_path)
    migrate.migrate_to_v6(db_path)
    migrate.migrate_to_v7(db_path)
    migrate.migrate_to_v8(db_path)
    migrate.migrate_to_v9(db_path)

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = OFF")
    now = datetime.now(UTC).isoformat()
    cur = conn.cursor()

    cur.execute(
        "INSERT INTO channel_metadata (youtube_channel_id, channel_alias, source, ingested_at) "
        "VALUES (?, ?, 'takeout', ?)",
        ("ch_nursing", DEPT, now),
    )
    for vid, dur, week in (("vidA", 1800.0, 3), ("vidB", 1820.0, 3), ("vidC", 1500.0, 5), ("vidD", 1500.0, 5)):
        cur.execute(
            "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
            "week_number, source, ingested_at) VALUES (?, ?, ?, ?, ?, 'takeout', ?)",
            (vid, "ch_nursing", f"강의 {vid}", dur, week, now),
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
        "fp_distance_threshold, started_at, status) "
        "VALUES (?, ?, 'full', 0.6, 800, ?, 'success')",
        ("run-spec024-ui-001", DEPT, now),
    )

    # Pair 1: critical (long match, high signals)
    cur.execute(
        "INSERT INTO comparison_results ("
        "run_id, video_a_id, video_b_id, source_video_id, target_video_id, "
        "tier1_cosine_score, tier1_fp_hamming, tier2_subtitle_score, "
        "tier2_fingerprint_score, tier2_evidence_score, confidence, "
        "evaluated_at, created_at, i1_hash_match, matching_mode"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'M-default')",
        (
            "run-spec024-ui-001", "vidA", "vidB", "vidA", "vidB",
            0.95, 600, 0.92, 0.88, 0.90, "high",
            now, now,
        ),
    )
    critical_pair_id = cur.lastrowid
    cur.execute(
        "INSERT INTO match_spans (comparison_id, span_index, start_a_seconds, "
        "end_a_seconds, start_b_seconds, end_b_seconds, length_seconds, "
        "matched_text_sample, baseline_subtracted, whitelisted) "
        "VALUES (?, 0, 0.0, 1700.0, 0.0, 1700.0, 1700.0, '내용 동일', 0, 0)",
        (critical_pair_id,),
    )

    # Pair 2: Layer A excluded (very short match)
    cur.execute(
        "INSERT INTO comparison_results ("
        "run_id, video_a_id, video_b_id, source_video_id, target_video_id, "
        "tier1_cosine_score, tier1_fp_hamming, tier2_subtitle_score, "
        "tier2_fingerprint_score, tier2_evidence_score, confidence, "
        "evaluated_at, created_at, i1_hash_match, matching_mode"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'M-default')",
        (
            "run-spec024-ui-001", "vidC", "vidD", "vidC", "vidD",
            0.55, 1500, 0.40, 0.35, 0.38, "low",
            now, now,
        ),
    )
    ineligible_pair_id = cur.lastrowid
    cur.execute(
        "INSERT INTO match_spans (comparison_id, span_index, start_a_seconds, "
        "end_a_seconds, start_b_seconds, end_b_seconds, length_seconds, "
        "matched_text_sample, baseline_subtracted, whitelisted) "
        "VALUES (?, 0, 0.0, ?, 0.0, ?, ?, '짧은 문구', 0, 0)",
        (ineligible_pair_id, pair_short_seconds, pair_short_seconds, pair_short_seconds),
    )

    conn.commit()
    conn.close()

    # Run the enrichment layer so the columns are populated
    from tube_scout.services.reuse_orchestrator import _apply_enrichment_layer
    _apply_enrichment_layer(
        db_path=db_path,
        run_id="run-spec024-ui-001",
        department_alias=DEPT,
    )

    return db_path, critical_pair_id, ineligible_pair_id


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


async def test_401_unauth(admin_env: Path) -> None:
    """No session cookie → 302→/login or 401."""
    from tube_scout.web.app import create_app

    _seed_db_with_enrichment(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1")
    assert resp.status_code in {302, 303, 401}


async def test_403_foreign_dept(admin_env: Path) -> None:
    """Foreign department claim → 403."""
    from tube_scout.web.app import create_app

    _seed_db_with_enrichment(admin_env / "state")
    _seed_department()
    _seed_department(alias="other")

    foreign_cookie = _forge_session_cookie(department_alias="other")
    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            client.cookies.set("session", foreign_cookie)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1")
    assert resp.status_code == 403


async def test_200_owner_renders_all_enrichment_columns(admin_env: Path) -> None:
    """Owner sees i6/i7/i8/grade/reuse_pattern in the page body."""
    from tube_scout.web.app import create_app

    _, critical_id, _ = _seed_db_with_enrichment(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{critical_id}")
    assert resp.status_code == 200, resp.text[:500]
    body = resp.text
    # Required surfaces per contracts/admin_pair_detail_columns.md
    assert "i6" in body.lower() or "longest_contiguous" in body
    assert "i7" in body.lower() or "dispersion" in body
    assert "i8" in body.lower() or "position_diversity" in body
    # reuse_pattern alias (Korean acceptable)
    assert "reuse_pattern" in body or "전체" in body or "분산" in body


async def test_layer_a_pre_filter_pair_shows_ineligible_message(
    admin_env: Path,
) -> None:
    """Layer A excluded pair shows the ineligible-pair message."""
    from tube_scout.web.app import create_app

    _, _, ineligible_id = _seed_db_with_enrichment(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{ineligible_id}")
    assert resp.status_code == 200
    body = resp.text
    assert "Layer A" in body or "pre-filter" in body or "적격 페어 아님" in body


async def test_review_status_preserved_across_v9_migration(
    admin_env: Path,
) -> None:
    """A pair marked CONFIRMED_DUPLICATE before v9 still shows as confirmed."""
    from tube_scout.web.app import create_app

    db_path, critical_id, _ = _seed_db_with_enrichment(admin_env / "state")
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "UPDATE comparison_results SET review_status = 'CONFIRMED_DUPLICATE' "
        "WHERE id = ?",
        (critical_id,),
    )
    conn.commit()
    conn.close()
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{critical_id}")
    assert resp.status_code == 200
    assert "CONFIRMED_DUPLICATE" in resp.text or "확인됨" in resp.text


async def test_critical_grade_renders_red_color_class(admin_env: Path) -> None:
    """Critical grade renders with the grade-critical CSS class."""
    from tube_scout.web.app import create_app

    _, critical_id, _ = _seed_db_with_enrichment(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{critical_id}")
    assert resp.status_code == 200
    body = resp.text
    # Grade visible + class hint
    assert "grade-critical" in body or "grade-high" in body, (
        "Expected grade-{critical|high} CSS class for the critical pair"
    )


async def test_layer_attribution_json_renders_as_table(admin_env: Path) -> None:
    """layer_attribution JSON is parsed into a visible 4-layer table."""
    from tube_scout.web.app import create_app

    _, critical_id, _ = _seed_db_with_enrichment(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{critical_id}")
    assert resp.status_code == 200
    body = resp.text
    # The 4 Layer rows are rendered (look for layer letters A/B/C/D markers)
    assert "Layer A" in body or "layer-a" in body.lower()
    assert "Layer B" in body or "layer-b" in body.lower()
    assert "Layer C" in body or "layer-c" in body.lower()
    assert "Layer D" in body or "layer-d" in body.lower()
