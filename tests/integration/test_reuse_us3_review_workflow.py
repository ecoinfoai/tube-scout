"""Integration test for spec 023 US3 operator review workflow end-to-end (T058).

Targets: full operator path through the admin web UI ---

    1. Admin login (session cookie issued).
    2. GET ``/admin/reuse/{dept}/pairs/{pair_id}`` (extract session csrf token).
    3. POST ``/.../pairs/{pair_id}/review`` with ``action=mark_fp``.
    4. Confirm SQLite ``comparison_results.review_status='FALSE_POSITIVE'``.
    5. GET the same pair page again — confirm visual demotion class +
       Korean tag are rendered.
    6. POST ``/.../phrases`` with a normalized phrase whitelist entry.
    7. Confirm a row exists in the spec 011 ``phrase_whitelist`` table.
    8. Simulate "next analyze" by re-opening the DB and verifying the
       phrase is still present (write-only persistence in spec 023; Layer D
       algorithm-time application is deferred to spec 024).

This test is the *user-story acceptance* test; the per-task POST tests
in ``test_admin_reuse_pair_detail.py`` (T049) exercise the individual
endpoints in isolation.
"""

from __future__ import annotations

import re
import sqlite3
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
    """Create a minimal content_reuse.db with one UNREVIEWED pair + 1 professor."""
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

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=OFF")
    now = datetime.now(UTC).isoformat()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO channel_metadata (channel_id, channel_alias, source, ingested_at) "
        "VALUES (?, ?, 'takeout', ?)",
        ("ch_us3", DEPT, now),
    )
    cur.execute(
        "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
        "source, ingested_at) VALUES (?, ?, ?, ?, 'takeout', ?)",
        ("vidA", "ch_us3", "강의 A", 1800.0, now),
    )
    cur.execute(
        "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
        "source, ingested_at) VALUES (?, ?, ?, ?, 'takeout', ?)",
        ("vidB", "ch_us3", "강의 B", 1820.0, now),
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
        ("run-us3-001", DEPT, now),
    )
    cur.execute(
        "INSERT INTO comparison_results ("
        "run_id, video_a_id, video_b_id, source_video_id, target_video_id, "
        "tier1_cosine_score, tier2_evidence_score, confidence, evaluated_at, "
        "created_at, i1_hash_match, matching_mode, review_status"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'M-default', 'UNREVIEWED')",
        (
            "run-us3-001",
            "vidA",
            "vidB",
            "vidA",
            "vidB",
            0.91,
            0.82,
            "high",
            now,
            now,
        ),
    )
    pair_id = cur.lastrowid
    cur.execute(
        "INSERT INTO professor_pool (professor_id, display_name, created_at, "
        "created_by) VALUES (?, ?, ?, ?)",
        ("prof-park", "Park", now, "ops"),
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


async def _session_csrf(client: AsyncClient, pair_id: int) -> str:
    """Extract a session-bound CSRF token from the pair detail page."""
    resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{pair_id}")
    assert resp.status_code == 200, resp.text[:300]
    match = re.search(r'name="csrf_token"\s+value="([0-9a-f]{32})"', resp.text)
    assert match, "csrf token not found on pair detail page"
    return match.group(1)


async def test_operator_marks_fp_and_registers_phrase(admin_env: Path) -> None:
    """Full US3 acceptance: mark FP → demotion visible → phrase whitelist persists."""
    from tube_scout.services.phrase_whitelist import normalize_phrase
    from tube_scout.web.app import create_app

    db_path, pair_id = _seed_db(admin_env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            # Step 1: admin login.
            await _login(client)

            # Step 2: GET the pair page (also extracts a session csrf).
            csrf = await _session_csrf(client, pair_id)

            # Step 3: POST mark_fp.
            resp = await client.post(
                f"/admin/reuse/{DEPT}/pairs/{pair_id}/review",
                data={"action": "mark_fp", "csrf_token": csrf},
            )
            assert resp.status_code == 303, resp.text[:300]

            # Step 4: confirm review_status='FALSE_POSITIVE' in DB.
            conn = sqlite3.connect(str(db_path))
            try:
                row = conn.execute(
                    "SELECT review_status, reviewed_by FROM comparison_results "
                    "WHERE id = ?",
                    (pair_id,),
                ).fetchone()
            finally:
                conn.close()
            assert row[0] == "FALSE_POSITIVE"
            assert row[1] == USERNAME

            # Step 5: GET pair detail again — visual demotion class + tag.
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/{pair_id}")
            assert resp.status_code == 200
            assert "visually-demoted" in resp.text
            assert "검토 완료: FP" in resp.text or "FALSE_POSITIVE" in resp.text

            # Step 6: POST phrase_whitelist (the session csrf is still valid).
            raw_phrase = "오늘 강의를 시작하겠습니다."
            resp = await client.post(
                f"/admin/reuse/{DEPT}/phrases",
                data={
                    "professor_id": "prof-park",
                    "phrase_normalized": raw_phrase,
                    "csrf_token": csrf,
                },
            )
            assert resp.status_code == 303, resp.text[:300]

    # Step 7: confirm the phrase_whitelist row landed.
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT phrase_normalized, phrase_raw, registered_by FROM "
            "phrase_whitelist WHERE professor_id = ?",
            ("prof-park",),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None, "phrase_whitelist row missing after POST"
    assert row[0] == normalize_phrase(raw_phrase)
    assert row[2] == USERNAME

    # Step 8: simulate "next analyze" by re-opening the DB and re-reading.
    # Spec 023 wave persists the row but does NOT apply Layer D at
    # algorithm time (that's deferred to spec 024). The acceptance is
    # that the row remains visible to a fresh connection.
    conn2 = sqlite3.connect(str(db_path))
    try:
        count = conn2.execute(
            "SELECT COUNT(*) FROM phrase_whitelist WHERE professor_id = ? "
            "AND phrase_normalized = ?",
            ("prof-park", normalize_phrase(raw_phrase)),
        ).fetchone()[0]
    finally:
        conn2.close()
    assert count == 1, (
        "phrase_whitelist write-only persistence MUST survive a fresh "
        "connection (the next analyze run reads the same DB)"
    )
