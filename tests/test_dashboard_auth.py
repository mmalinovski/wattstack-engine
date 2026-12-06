"""Unit tests for Supabase Auth protection on the WattStack Ops Dashboard."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

from src.config import Settings
from src.dashboard.app import create_dashboard_app
from src.dashboard.auth import ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME


class _FakeAuthApi:
    def __init__(self, users: dict[str, str]) -> None:
        self._users = users
        self._tokens: dict[str, str] = {}
        self._refresh_tokens: dict[str, str] = {}

    def sign_in_with_password(self, creds: dict[str, str]) -> Any:
        email = creds["email"]
        password = creds["password"]
        if self._users.get(email) != password:
            raise ValueError("Invalid login credentials")
        access = f"access-for-{email}"
        refresh = f"refresh-for-{email}"
        self._tokens[access] = email
        self._refresh_tokens[refresh] = email
        return SimpleNamespace(
            user=SimpleNamespace(email=email),
            session=SimpleNamespace(access_token=access, refresh_token=refresh),
        )

    def get_user(self, jwt: str) -> Any:
        email = self._tokens.get(jwt)
        if not email:
            raise ValueError("Invalid or expired JWT")
        return SimpleNamespace(user=SimpleNamespace(email=email))

    def refresh_session(self, refresh_token: str) -> Any:
        email = self._refresh_tokens.get(refresh_token)
        if not email:
            raise ValueError("Invalid refresh token")
        new_access = f"refreshed-access-for-{email}"
        self._tokens[new_access] = email
        return SimpleNamespace(
            user=SimpleNamespace(email=email),
            session=SimpleNamespace(access_token=new_access, refresh_token=refresh_token),
        )


class _FakeSupabaseAuthClient:
    def __init__(self, users: dict[str, str]) -> None:
        self.auth = _FakeAuthApi(users)


def test_dashboard_auth_blocks_unauthenticated_and_allows_admin_login() -> None:
    cfg = Settings(
        _env_file=None,
        dashboard_auth_enabled=True,
        dashboard_admin_emails="martin@wattstack.io",
    )
    fake_auth = _FakeSupabaseAuthClient(
        {"martin@wattstack.io": "strongpass123", "intruder@other.com": "strongpass123"}
    )
    app = create_dashboard_app(settings=cfg, auth_client=fake_auth)
    client = TestClient(app)

    # /health stays public for Railway/Render healthchecks
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["auth_enabled"] is True

    # Unauthenticated browser request redirects to /login
    home = client.get("/", follow_redirects=False)
    assert home.status_code == 303
    assert home.headers["location"] == "/login"

    # Unauthenticated HTMX request returns 401 with HX-Redirect
    htmx = client.get("/partials/scrapers", headers={"HX-Request": "true"})
    assert htmx.status_code == 401
    assert htmx.headers["HX-Redirect"] == "/login"

    # Non-allowlisted email rejected even with valid password
    bad_email = client.post(
        "/login",
        data={"email": "intruder@other.com", "password": "strongpass123"},
        follow_redirects=False,
    )
    assert bad_email.status_code == 401
    assert "allowlist" in bad_email.text.lower()

    # Wrong password rejected
    bad_pw = client.post(
        "/login",
        data={"email": "martin@wattstack.io", "password": "wrong"},
        follow_redirects=False,
    )
    assert bad_pw.status_code == 401

    # Valid admin login sets HttpOnly cookies and unlocks dashboard
    ok = client.post(
        "/login",
        data={"email": "martin@wattstack.io", "password": "strongpass123"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert ok.headers["location"] == "/"
    assert ACCESS_COOKIE_NAME in ok.cookies
    assert REFRESH_COOKIE_NAME in ok.cookies

    dash = client.get("/")
    assert dash.status_code == 200
    assert "martin@wattstack.io" in dash.text
    assert "Sign Out" in dash.text

    # Expired access token refreshes transparently via refresh token
    client.cookies.set(ACCESS_COOKIE_NAME, "expired-jwt")
    refreshed_dash = client.get("/")
    assert refreshed_dash.status_code == 200
    assert "martin@wattstack.io" in refreshed_dash.text

    # Logout clears cookies and blocks dashboard again
    out = client.post("/logout", follow_redirects=False)
    assert out.status_code == 303
    assert out.headers["location"] == "/login"
    assert client.get("/", follow_redirects=False).status_code == 303
