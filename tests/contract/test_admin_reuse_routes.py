"""Contract tests for spec 023 admin reuse routes (T034 RED).

Targets the 6 endpoints in
``specs/023-reuse-algorithm-trust/contracts/admin_routes.md`` §1.

These tests verify the *request/response status* table and *URL shape*
only — not the full HTML body. The integration tests in
``tests/integration/test_admin_reuse_pair_detail.py`` cover semantics.

Tests log in first so the auth-required middleware does not mask
unknown-route 404s with /login redirects.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

import bcrypt
import pytest
from httpx import ASGITransport, AsyncClient

USERNAME = "ops"
PASSWORD = "S3cret-Pass!"
SECRET = "x" * 32
DEPT = "nursing"


@pytest.fixture
def reuse_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    pw_hash = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()
    monkeypatch.setenv("TUBE_SCOUT_ADMIN_USERNAME", USERNAME)
    monkeypatch.setenv("TUBE_SCOUT_ADMIN_PASSWORD_BCRYPT", pw_hash)
    monkeypatch.setenv("TUBE_SCOUT_SESSION_SECRET", SECRET)
    monkeypatch.setenv("TUBE_SCOUT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(tmp_path / "cfg"))
    (tmp_path / "state").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cfg").mkdir(parents=True, exist_ok=True)


def _build_client(app) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://test",
        follow_redirects=False,
    )


async def _login(client: AsyncClient) -> None:
    """Drive POST /login as the admin user."""
    form = await client.get("/login")
    match = re.search(r'name="csrf_token"\s+value="([0-9a-f]{32})"', form.text)
    assert match, "CSRF token not found in login form"
    csrf = match.group(1)
    resp = await client.post(
        "/login",
        data={"username": USERNAME, "password": PASSWORD, "csrf_token": csrf},
    )
    assert resp.status_code in {302, 303}, f"login failed: {resp.status_code}"


async def test_get_pair_detail_route_exists_for_authed_user(reuse_env: None) -> None:
    """GET /admin/reuse/{dept}/pairs/{pair_id} MUST resolve to the reuse route handler.

    A logged-in user hitting an unregistered route would get the auth-
    middleware pass-through and then Starlette's default 404 (text/plain
    "Not Found"). The reuse route handler returns a structured response —
    either 200 / 404 (HTML) / 403 — so content-type stays text/html.
    """
    from tube_scout.web.app import create_app

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1")
    # Must not be 302 (no longer auth-redirected), and must not be 500
    assert resp.status_code in {200, 401, 403, 404}, (
        f"unexpected status {resp.status_code}: {resp.text[:200]}"
    )
    # If 404, must be the route's HTML response (not Starlette's
    # bare text/plain "Not Found" for an unregistered route).
    if resp.status_code == 404:
        ctype = resp.headers.get("content-type", "")
        assert "html" in ctype.lower(), (
            f"404 must be route's HTML response, got content-type={ctype!r}; "
            f"body={resp.text[:200]!r}"
        )


async def test_get_export_csv_route_exists_for_authed_user(reuse_env: None) -> None:
    """GET .../export.csv MUST be a registered route."""
    from tube_scout.web.app import create_app

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1/export.csv")
    assert resp.status_code in {200, 401, 403, 404}, (
        f"unexpected status {resp.status_code}"
    )
    if resp.status_code == 404:
        ctype = resp.headers.get("content-type", "")
        assert "html" in ctype.lower(), (
            f"404 must be the route's HTML response, got {ctype!r}"
        )


async def test_get_export_json_route_exists_for_authed_user(reuse_env: None) -> None:
    """GET .../export.json MUST be a registered route."""
    from tube_scout.web.app import create_app

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            await _login(client)
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1/export.json")
    assert resp.status_code in {200, 401, 403, 404}, (
        f"unexpected status {resp.status_code}"
    )


async def test_unauthenticated_pair_detail_redirects_or_401(reuse_env: None) -> None:
    """Without a session cookie, pair detail GET MUST NOT return 200 OK."""
    from tube_scout.web.app import create_app

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1")
    assert resp.status_code != 200, "unauthenticated MUST not see pair detail body"
    # Either 302 redirect to /login (existing middleware) or 401 (route layer).
    assert resp.status_code in {302, 303, 401}


async def test_unauthenticated_export_csv_does_not_return_200(reuse_env: None) -> None:
    """Without a session cookie, CSV export MUST NOT return 200."""
    from tube_scout.web.app import create_app

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1/export.csv")
    assert resp.status_code != 200
    assert resp.status_code in {302, 303, 401}


async def test_unauthenticated_export_json_does_not_return_200(reuse_env: None) -> None:
    """Without a session cookie, JSON export MUST NOT return 200."""
    from tube_scout.web.app import create_app

    app = create_app()
    async with _build_client(app) as client:
        async with app.router.lifespan_context(app):
            resp = await client.get(f"/admin/reuse/{DEPT}/pairs/1/export.json")
    assert resp.status_code != 200
    assert resp.status_code in {302, 303, 401}
