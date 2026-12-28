# -*- coding: utf-8 -*-
"""Google OAuth 2.0 authentication endpoints and access-request workflow."""

from __future__ import annotations

import logging
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from src.account_store import get_account_store
from src.auth import (
    COOKIE_NAME,
    OAUTH_STATE_COOKIE_NAME,
    OAUTH_STATE_MAX_AGE_SEC,
    create_oauth_state,
    create_session,
    get_google_oauth_config,
    get_session_max_age_hours,
    is_auth_enabled,
    is_google_oauth_configured,
    parse_session,
    sanitize_redirect_path,
    verify_oauth_state,
)

logger = logging.getLogger(__name__)

router = APIRouter()

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"


class AccessRequestNoteBody(BaseModel):
    """Request body for submitting or updating an access-request note."""

    note: str = Field(default="", max_length=300, description="Optional reason or note for admin review")


def _cookie_params(request: Request, max_age: int | None = None) -> dict:
    """Build cookie attributes honoring reverse-proxy HTTPS headers (e.g. Cloud Run)."""
    forwarded_proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    oauth_cfg = get_google_oauth_config()
    secure = (
        forwarded_proto == "https"
        or request.url.scheme == "https"
        or (oauth_cfg.get("redirect_uri") or "").lower().startswith("https://")
    )
    resolved_max_age = max_age if max_age is not None else get_session_max_age_hours() * 3600
    return {
        "httponly": True,
        "samesite": "lax",
        "secure": secure,
        "path": "/",
        "max_age": resolved_max_age,
    }


def _resolve_redirect_uri(request: Request) -> str:
    cfg = get_google_oauth_config()
    configured = (cfg.get("redirect_uri") or "").strip()
    if configured:
        return configured
    forwarded_proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    proto = forwarded_proto or request.url.scheme or "http"
    forwarded_host = (request.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
    host = forwarded_host or request.headers.get("host") or "localhost:8000"
    return f"{proto}://{host}/api/v1/auth/google/callback"


def _set_session_cookie(response: Response, session_value: str, request: Request) -> None:
    params = _cookie_params(request)
    response.set_cookie(
        key=COOKIE_NAME,
        value=session_value,
        httponly=params["httponly"],
        samesite=params["samesite"],
        secure=params["secure"],
        path=params["path"],
        max_age=params["max_age"],
    )


def _get_auth_status_dict(request: Request | None = None) -> dict:
    """Build consistent auth status payload for frontend bootstrap."""
    auth_enabled = is_auth_enabled()
    google_configured = is_google_oauth_configured()

    if not auth_enabled or request is None:
        return {
            "authEnabled": auth_enabled,
            "googleConfigured": google_configured,
            "loggedIn": False,
            "user": None,
        }

    cookie_val = request.cookies.get(COOKIE_NAME)
    session_data = parse_session(cookie_val) if cookie_val else None
    if session_data is None:
        return {
            "authEnabled": True,
            "googleConfigured": google_configured,
            "loggedIn": False,
            "user": None,
        }

    account = get_account_store().get_account(session_data["email"])
    if account is None:
        user_payload = {
            "email": session_data["email"],
            "name": session_data.get("name", ""),
            "role": "user",
            "status": "disabled",
            "note": "",
            "updatedAt": "",
        }
    else:
        user_payload = account.to_dict()

    return {
        "authEnabled": True,
        "googleConfigured": google_configured,
        "loggedIn": True,
        "user": user_payload,
    }


@router.get(
    "/status",
    summary="Get auth status",
    description="Returns whether Google OAuth auth is enabled and the current user's live approval status.",
)
async def auth_status(request: Request):
    """Return authEnabled, googleConfigured, loggedIn, and live user profile."""
    return _get_auth_status_dict(request)


@router.get(
    "/google/login",
    summary="Start Google OAuth 2.0 login",
    description="Redirects the browser to Google's consent screen with a signed CSRF state cookie.",
)
async def google_login(request: Request, redirect: str = "/"):
    """Initiate Google OAuth 2.0 authorization code flow."""
    if not is_google_oauth_configured():
        return RedirectResponse(url="/login?error=oauth_not_configured", status_code=302)

    cfg = get_google_oauth_config()
    safe_redirect = sanitize_redirect_path(redirect)
    state = create_oauth_state(safe_redirect)
    if not state:
        return RedirectResponse(url="/login?error=session_secret_error", status_code=302)

    callback_uri = _resolve_redirect_uri(request)
    query = urlencode({
        "client_id": cfg["client_id"],
        "redirect_uri": callback_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
        "access_type": "online",
    })
    response = RedirectResponse(url=f"{GOOGLE_AUTH_URL}?{query}", status_code=302)
    params = _cookie_params(request, max_age=OAUTH_STATE_MAX_AGE_SEC)
    response.set_cookie(
        key=OAUTH_STATE_COOKIE_NAME,
        value=state,
        httponly=params["httponly"],
        samesite=params["samesite"],
        secure=params["secure"],
        path=params["path"],
        max_age=params["max_age"],
    )
    return response


async def _exchange_code_for_google_profile(code: str, cfg: dict, callback_uri: str) -> dict:
    """Exchange OAuth authorization code for verified Google userinfo payload."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        token_resp = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": cfg["client_id"],
                "client_secret": cfg["client_secret"],
                "redirect_uri": callback_uri,
                "grant_type": "authorization_code",
            },
        )
        token_resp.raise_for_status()
        token_payload = token_resp.json()
        access_token = str(token_payload.get("access_token") or "").strip()
        if not access_token:
            raise ValueError("Missing access_token in Google token response")

        userinfo_resp = await client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        userinfo_resp.raise_for_status()
        return userinfo_resp.json()


@router.get(
    "/google/callback",
    summary="Google OAuth 2.0 callback",
    description="Exchanges the authorization code for Google profile info, updates the account store, and issues a session cookie.",
)
async def google_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    """Complete Google OAuth 2.0 login flow."""
    if error:
        resp = RedirectResponse(url="/login?error=oauth_denied", status_code=302)
        resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
        return resp

    cookie_state = request.cookies.get(OAUTH_STATE_COOKIE_NAME)
    target_redirect = verify_oauth_state(state, cookie_state)
    if target_redirect is None:
        resp = RedirectResponse(url="/login?error=invalid_state", status_code=302)
        resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
        return resp

    if not code:
        resp = RedirectResponse(url="/login?error=missing_code", status_code=302)
        resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
        return resp

    cfg = get_google_oauth_config()
    if not cfg["client_id"] or not cfg["client_secret"]:
        resp = RedirectResponse(url="/login?error=oauth_not_configured", status_code=302)
        resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
        return resp

    callback_uri = _resolve_redirect_uri(request)
    try:
        userinfo = await _exchange_code_for_google_profile(code, cfg, callback_uri)
    except Exception as exc:
        logger.warning("Google OAuth token/userinfo exchange failed: %s", exc)
        resp = RedirectResponse(url="/login?error=oauth_exchange_failed", status_code=302)
        resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
        return resp

    email = str(userinfo.get("email") or "").strip().lower()
    email_verified = bool(userinfo.get("email_verified"))
    name = str(userinfo.get("name") or "").strip()
    if not email or not email_verified:
        resp = RedirectResponse(url="/login?error=email_unverified", status_code=302)
        resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
        return resp

    try:
        account = get_account_store().register_or_touch_google_user(email=email, name=name)
    except Exception as exc:
        logger.error("Failed to register Google account in store: %s", exc)
        resp = RedirectResponse(url="/login?error=account_store_error", status_code=302)
        resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
        return resp

    session_val = create_session(account.email, account.name)
    if not session_val:
        resp = RedirectResponse(url="/login?error=session_secret_error", status_code=302)
        resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
        return resp

    destination = target_redirect if account.status == "approved" else "/login"
    response = RedirectResponse(url=destination, status_code=302)
    _set_session_cookie(response, session_val, request)
    response.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
    return response


@router.post(
    "/request-access",
    summary="Submit or update access request note",
    description="Allows a logged-in pending user to attach or update a short note for admin review.",
)
async def request_access(request: Request, body: AccessRequestNoteBody):
    """Update the authenticated user's access-request note."""
    if not is_auth_enabled():
        return JSONResponse(
            status_code=400,
            content={"error": "auth_disabled", "message": "Authentication is disabled"},
        )

    cookie_val = request.cookies.get(COOKIE_NAME)
    session_data = parse_session(cookie_val) if cookie_val else None
    if session_data is None:
        return JSONResponse(
            status_code=401,
            content={"error": "unauthorized", "message": "Google login required"},
        )

    try:
        account = get_account_store().update_pending_note(session_data["email"], body.note)
    except KeyError:
        return JSONResponse(
            status_code=404,
            content={"error": "account_not_found", "message": "Account record not found"},
        )
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_request", "message": str(exc)},
        )

    return {"ok": True, "user": account.to_dict()}


@router.post(
    "/logout",
    summary="Logout",
    description="Clears only the caller's session cookie without invalidating other users' sessions.",
)
async def auth_logout():
    """Clear current user's session cookies."""
    resp = Response(status_code=204)
    resp.delete_cookie(key=COOKIE_NAME, path="/")
    resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
    return resp
