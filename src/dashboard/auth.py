"""Supabase Auth helper for WattStack Ops Dashboard (HttpOnly cookies + admin email allowlist)."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request, Response

from src.config import Settings

logger = logging.getLogger(__name__)

ACCESS_COOKIE_NAME = "wattstack_access_token"
REFRESH_COOKIE_NAME = "wattstack_refresh_token"


def get_auth_client(settings: Settings, override_client: Any | None = None) -> Any:
    """Create a Supabase client suitable for Auth operations (prefers publishable/anon key)."""
    if override_client is not None:
        return override_client
    key = (
        settings.supabase_anon_key.get_secret_value()
        or settings.supabase_service_role_key.get_secret_value()
    )
    if not settings.supabase_url or not key:
        raise RuntimeError(
            "Supabase Auth requires SUPABASE_URL and SUPABASE_ANON_KEY (or SUPABASE_SERVICE_ROLE_KEY)."
        )
    from supabase import create_client

    return create_client(settings.supabase_url, key)


def set_auth_cookies(
    response: Response,
    *,
    access_token: str,
    refresh_token: str | None,
    settings: Settings,
) -> None:
    secure = settings.wattstack_env != "development"
    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=60 * 60,  # 1 hour
        path="/",
    )
    if refresh_token:
        response.set_cookie(
            key=REFRESH_COOKIE_NAME,
            value=refresh_token,
            httponly=True,
            secure=secure,
            samesite="lax",
            max_age=60 * 60 * 24 * 14,  # 14 days
            path="/",
        )


def clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(key=ACCESS_COOKIE_NAME, path="/")
    response.delete_cookie(key=REFRESH_COOKIE_NAME, path="/")


def is_email_allowed(email: str | None, settings: Settings) -> bool:
    if not email:
        return False
    allowlist = settings.admin_email_allowlist
    if not allowlist:
        return True
    return email.strip().lower() in allowlist


def sign_in_admin(
    *,
    email: str,
    password: str,
    settings: Settings,
    auth_client: Any | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Authenticate an admin user against Supabase Auth.

    Returns `(session_dict, error_message)`.
    """
    normalized_email = email.strip().lower()
    if not is_email_allowed(normalized_email, settings):
        return None, "This email is not on the WattStack Ops admin allowlist."

    try:
        sb = get_auth_client(settings, auth_client)
        res = sb.auth.sign_in_with_password({"email": normalized_email, "password": password})
        session = getattr(res, "session", None)
        user = getattr(res, "user", None)
        if not session or not getattr(session, "access_token", None):
            return None, "Invalid email or password."

        user_email = getattr(user, "email", normalized_email) if user else normalized_email
        if not is_email_allowed(user_email, settings):
            return None, "This account is not authorized for the Ops Dashboard."

        return (
            {
                "email": user_email,
                "access_token": session.access_token,
                "refresh_token": getattr(session, "refresh_token", None),
            },
            None,
        )
    except Exception as exc:
        logger.warning("Supabase Auth sign-in failed for %s: %s", normalized_email, exc)
        return None, "Invalid email or password."


def verify_session_from_request(
    request: Request,
    *,
    settings: Settings,
    auth_client: Any | None = None,
) -> tuple[str | None, dict[str, str] | None]:
    """Verify the active Supabase session cookie on an incoming request.

    Returns `(authenticated_email, refreshed_tokens_or_None)`.
    """
    access_token = request.cookies.get(ACCESS_COOKIE_NAME)
    refresh_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if not access_token and not refresh_token:
        return None, None

    try:
        sb = get_auth_client(settings, auth_client)
    except Exception as exc:
        logger.error("Auth client initialization failed: %s", exc)
        return None, None

    # 1. Verify current access_token JWT with Supabase Auth
    if access_token:
        try:
            user_resp = sb.auth.get_user(access_token)
            user = getattr(user_resp, "user", None)
            email = getattr(user, "email", None) if user else None
            if email and is_email_allowed(email, settings):
                return email, None
        except Exception:
            pass  # Fall through to refresh_token

    # 2. Refresh expired access_token seamlessly if refresh_token is present
    if refresh_token:
        try:
            refreshed = sb.auth.refresh_session(refresh_token)
            session = getattr(refreshed, "session", None)
            user = getattr(refreshed, "user", None)
            email = getattr(user, "email", None) if user else None
            if session and getattr(session, "access_token", None) and is_email_allowed(email, settings):
                return email, {
                    "access_token": session.access_token,
                    "refresh_token": getattr(session, "refresh_token", refresh_token),
                }
        except Exception:
            pass

    return None, None
