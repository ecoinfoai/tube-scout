"""End-to-end US2 traceability gate (T046).

Spec 023 Acceptance Scenario: operator opens the admin web UI, clicks
into a pair detail page, and gets a narrative answer to "why are these
two videos similar?" along with downloadable CSV + JSON evidence.

This test exercises the full happy path:

1. ``create_app()`` boots with agenix-shaped env vars.
2. Login as admin.
3. GET ``/admin/reuse/{dept}/pairs/{pair_id}``.
4. Verify all 8 FR-C surfaces are present.
5. Narrative is non-empty + Korean + mentions the span signal.
6. CSV + JSON downloads succeed with the expected MIME types.

The DB is seeded by ``_seed_db`` (same minimal fixture as
``test_admin_reuse_pair_detail.py``).
"""

from __future__ import annotations

import csv
import io
import json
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
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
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
    """Create a content_reuse.db with one high-confidence pair + spans."""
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
    cur = conn.cursor()
    now = datetime.now(UTC).isoformat()
    cur.execute(
        "INSERT INTO channel_metadata (channel_id, channel_alias, source, ingested_at) "
        "VALUES (?, ?, 'takeout', ?)",
        ("ch_nursing", DEPT, now),
    )
    for vid in ("vidA", "vidB"):
        cur.execute(
            "INSERT INTO video_metadata (video_id, channel_id, title, duration_seconds, "
            "source, ingested_at) VALUES (?, 'ch_nursing', ?, 1800.0, 'takeout', ?)",
            (vid, f"강의 {vid}", now),
        )
        cur.execute(
            "INSERT INTO audio_fingerprint (video_id, fingerprint, duration, extracted_at) "
            "VALUES (?, ?, 1800.0, ?)",
            (vid, b"\x00" * 8000, now),
        )
    cur.execute(
        "INSERT INTO reuse_runs (run_id, department, mode, cosine_threshold, "
        "fp_distance_threshold, started_at, status) VALUES (?, ?, 'full', 0.6, 800, ?, 'success')",
        ("run-us2-001", DEPT, now),
    )
    cur.execute(
        "INSERT INTO comparison_results ("
        "run_id, video_a_id, video_b_id, source_video_id, target_video_id, "
        "tier1_cosine_score, tier1_fp_hamming, tier2_evidence_score, "
        "confidence, evaluated_at, created_at, i1_hash_match, matching_mode"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'M-default')",
        (
            "run-us2-001",
            "vidA",
            "vidB",
            "vidA",
            "vidB",
            0.93,
            900,
            0.84,
            "high",
            now,
            now,
        ),
    )
    pair_id = cur.lastrowid
    for idx, (sa, ea, sb, eb) in enumerate(
        [(60.0, 120.0, 70.0, 130.0), (300.0, 360.0, 310.0, 370.0)]
    ):
        cur.execute(
            "INSERT INTO match_spans ("
            "comparison_id, span_index, start_a_seconds, end_a_seconds, "
            "start_b_seconds, end_b_seconds, length_seconds, "
            "matched_text_sample, baseline_subtracted, whitelisted"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0)",
            (pair_id, idx, sa, ea, sb, eb, ea - sa, f"샘플 {idx}"),
        )
    conn.commit()
    conn.close()
    return db_path, pair_id


def _seed_department() -> None:
    from tube_scout.web.repo import db as web_db
    from tube_scout.web.repo.departments_repo import DepartmentsRepo

    web_db.bootstrap()
    DepartmentsRepo().add(
        {
            "alias": DEPT,
            "display_name": "간호학과",
            "channel_id_env": "TUBE_SCOUT_CHANNEL_ID_NURSING",
            "client_secret_env": "TUBE_SCOUT_CLIENT_SECRET_NURSING",
            "api_key_env": "TUBE_SCOUT_API_KEY_NURSING",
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


async def test_operator_clicks_pair_and_gets_narrative_answer(env: Path) -> None:
    """Full US2 happy path: login -> GET pair detail -> narrative + downloads."""
    from tube_scout.models.reuse_v2 import PairDetail
    from tube_scout.web.app import create_app

    _, pair_id = _seed_db(env / "state")
    _seed_department()

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)

            # Step 1 — pair detail page.
            html_resp = await client.get(
                f"/admin/reuse/{DEPT}/pairs/{pair_id}"
            )
            assert html_resp.status_code == 200, html_resp.text[:300]
            body = html_resp.text

            # All 8 FR-C surfaces (sections labelled or section-keyed)
            for marker in (
                "raw-signals",
                "blend-decision",
                "match-spans",
                "fingerprint-align",
                "layer-attribution",
                "narrative",
                "review-workflow",
                "export",
            ):
                assert marker in body, f"section {marker!r} missing from rendered HTML"

            # Narrative non-empty + Korean + references the span signal.
            assert "자막 일치 구간" in body
            assert "evidence" in body.lower()
            assert "Layer A/B/C/D" in body

            # Step 2 — CSV download.
            csv_resp = await client.get(
                f"/admin/reuse/{DEPT}/pairs/{pair_id}/export.csv"
            )
            assert csv_resp.status_code == 200
            assert "text/csv" in csv_resp.headers["content-type"].lower()
            reader = csv.reader(io.StringIO(csv_resp.text))
            csv_rows = list(reader)
            assert len(csv_rows) == 2
            header = csv_rows[0]
            data = csv_rows[1]
            assert "pair_id" in header
            assert str(pair_id) == data[header.index("pair_id")]
            assert "narrative" in header
            assert data[header.index("narrative")].strip(), (
                "narrative column must not be empty in CSV"
            )

            # Step 3 — JSON download + Pydantic round-trip.
            json_resp = await client.get(
                f"/admin/reuse/{DEPT}/pairs/{pair_id}/export.json"
            )
            assert json_resp.status_code == 200
            assert "application/json" in json_resp.headers["content-type"].lower()
            payload = json.loads(json_resp.text)
            round_tripped = PairDetail.model_validate(payload)
            assert round_tripped.pair_id == pair_id
            assert round_tripped.narrative.strip()
            assert "자막 일치 구간" in round_tripped.narrative
