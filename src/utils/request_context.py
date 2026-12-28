# -*- coding: utf-8 -*-
"""Per-request user identity context shared across sync/async call paths."""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Optional

_current_user_email: ContextVar[Optional[str]] = ContextVar(
    "dsa_current_user_email",
    default=None,
)


def get_current_user_email() -> Optional[str]:
    """Return the authenticated user's email for the current execution context."""
    value = _current_user_email.get()
    if value is None:
        return None
    normalized = value.strip().lower()
    return normalized or None


def set_current_user_email(email: Optional[str]) -> Token[Optional[str]]:
    """Set the authenticated user's email for the current execution context."""
    normalized = email.strip().lower() if isinstance(email, str) and email.strip() else None
    return _current_user_email.set(normalized)


def reset_current_user_email(token: Token[Optional[str]]) -> None:
    """Restore the previous user email context value."""
    _current_user_email.reset(token)
