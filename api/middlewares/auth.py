# -*- coding: utf-8 -*-
"""
Auth middleware: protect /api/v1/* with Google OAuth session & account approval status.
"""

from __future__ import annotations

import logging
from typing import Callable

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from src.account_store import get_account_store
from src.auth import COOKIE_NAME, is_auth_enabled, parse_session
from src.utils.request_context import reset_current_user_email, set_current_user_email

logger = logging.getLogger(__name__)

EXEMPT_PATHS = frozenset({
    "/api/v1/auth/status",
    "/api/v1/auth/google/login",
    "/api/v1/auth/google/callback",
    "/api/v1/auth/logout",
    "/api/health",
    "/api/v1/health",
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
})

PENDING_ALLOWED_PATHS = frozenset({
    "/api/v1/auth/request-access",
})


def _normalize_path(path: str) -> str:
    return path.rstrip("/") or "/"


def _path_exempt(path: str) -> bool:
    """Check if path is exempt from authentication."""
    return _normalize_path(path) in EXEMPT_PATHS


class AuthMiddleware(BaseHTTPMiddleware):
    """Require valid approved Google session for /api/v1/* when auth is enabled."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable,
    ):
        if not is_auth_enabled():
            return await call_next(request)

        path = request.url.path
        normalized = _normalize_path(path)
        if normalized in EXEMPT_PATHS:
            return await call_next(request)

        if not path.startswith("/api/v1/"):
            return await call_next(request)

        cookie_val = request.cookies.get(COOKIE_NAME)
        session_data = parse_session(cookie_val) if cookie_val else None
        if session_data is None:
            return JSONResponse(
                status_code=401,
                content={
                    "error": "unauthorized",
                    "message": "Google login required",
                },
            )

        account = get_account_store().get_account(session_data["email"])
        request.state.session_user = session_data
        request.state.user = account

        if normalized in PENDING_ALLOWED_PATHS:
            token = set_current_user_email(session_data["email"])
            try:
                return await call_next(request)
            finally:
                reset_current_user_email(token)

        if account is None or account.status == "pending":
            return JSONResponse(
                status_code=403,
                content={
                    "error": "pending_approval",
                    "message": "Account is pending administrator approval",
                },
            )

        if account.status in ("rejected", "disabled"):
            return JSONResponse(
                status_code=403,
                content={
                    "error": "account_disabled",
                    "message": "Account access is disabled or rejected",
                },
            )

        if account.status != "approved":
            return JSONResponse(
                status_code=403,
                content={
                    "error": "account_disabled",
                    "message": "Account is not authorized to access this resource",
                },
            )

        token = set_current_user_email(account.email)
        try:
            return await call_next(request)
        finally:
            reset_current_user_email(token)


def add_auth_middleware(app):
    """Add auth middleware to protect API routes."""
    app.add_middleware(AuthMiddleware)
