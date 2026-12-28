# -*- coding: utf-8 -*-
"""
Google OAuth 2.0 authentication & signed session helpers.

Authentication is controlled by GOOGLE_AUTH_ENABLED (defaults to true).
Sessions carry signed user identity (email, name, timestamp); role and
approval status are resolved live from AccountStore on every request.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from dotenv import dotenv_values

logger = logging.getLogger(__name__)

COOKIE_NAME = "dsa_session"
OAUTH_STATE_COOKIE_NAME = "dsa_oauth_state"
SESSION_MAX_AGE_HOURS_DEFAULT = 24
OAUTH_STATE_MAX_AGE_SEC = 600

# Lazy-loaded state
_auth_enabled: Optional[bool] = None
_session_secret: Optional[bytes] = None


def _ensure_env_loaded() -> None:
    """Ensure .env is loaded before reading config."""
    from src.config import setup_env

    setup_env()


def _get_data_dir() -> Path:
    """Return DATA_DIR as parent of DATABASE_PATH."""
    db_path = os.getenv("DATABASE_PATH", "./data/stock_analysis.db")
    return Path(db_path).resolve().parent


def _read_env_file_values() -> Dict[str, Optional[str]]:
    """Read key-value pairs from ENV_FILE or repository .env if present."""
    env_file = os.getenv("ENV_FILE")
    env_path = Path(env_file) if env_file else Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return {}
    return dotenv_values(env_path)


def _get_setting(key: str, default: str = "") -> str:
    """Read setting from process environment first, then .env file."""
    if key in os.environ:
        val = os.environ.get(key)
        if val is not None:
            return val.strip()
    _ensure_env_loaded()
    if key in os.environ:
        val = os.environ.get(key)
        if val is not None:
            return val.strip()
    values = _read_env_file_values()
    raw = values.get(key)
    if raw is not None:
        return raw.strip()
    return default


def _parse_bool_flag(value: str) -> Optional[bool]:
    normalized = (value or "").strip().lower()
    if normalized in ("true", "1", "yes", "on"):
        return True
    if normalized in ("false", "0", "no", "off"):
        return False
    return None


def _is_auth_enabled_from_env() -> bool:
    """Determine whether Google OAuth auth enforcement is enabled.

    Precedence:
    1. Explicit GOOGLE_AUTH_ENABLED env var (os.environ)
    2. GOOGLE_AUTH_ENABLED in ENV_FILE / .env
    3. Legacy test compatibility: explicit ADMIN_AUTH_ENABLED=false disables auth
       when GOOGLE_AUTH_ENABLED is unset everywhere.
    4. Default: True (fail-closed).
    """
    env_override = os.environ.get("GOOGLE_AUTH_ENABLED")
    if env_override is not None and env_override.strip() != "":
        parsed = _parse_bool_flag(env_override)
        if parsed is not None:
            return parsed

    values = _read_env_file_values()
    file_val = values.get("GOOGLE_AUTH_ENABLED")
    if file_val is not None and file_val.strip() != "":
        parsed = _parse_bool_flag(file_val)
        if parsed is not None:
            return parsed

    # Backward-safe fallback for existing test suites that write ADMIN_AUTH_ENABLED=false
    legacy_env = os.environ.get("ADMIN_AUTH_ENABLED")
    if legacy_env is not None and _parse_bool_flag(legacy_env) is False:
        return False
    legacy_file = values.get("ADMIN_AUTH_ENABLED")
    if legacy_file is not None and _parse_bool_flag(legacy_file) is False:
        return False

    return True


def _decode_secret_value(raw: str) -> Optional[bytes]:
    text = (raw or "").strip()
    if not text:
        return None
    # 64 hex chars -> exact 32 bytes
    if len(text) == 64:
        try:
            decoded = bytes.fromhex(text)
            if len(decoded) == 32:
                return decoded
        except ValueError:
            pass
    # Valid base64 decoding to 32 bytes
    try:
        decoded = base64.standard_b64decode(text, validate=True)
        if len(decoded) == 32:
            return decoded
    except Exception:
        pass
    # Derive deterministic 32-byte key from high-entropy secret string
    if len(text) >= 16:
        return hashlib.sha256(text.encode("utf-8")).digest()
    return None


def _load_session_secret() -> Optional[bytes]:
    """Load session secret from env (Cloud Run Secret Manager) or local file."""
    global _session_secret
    if _session_secret is not None:
        return _session_secret

    env_secret_raw = _get_setting("AUTH_SESSION_SECRET") or _get_setting("ADMIN_SESSION_SECRET")
    if env_secret_raw:
        decoded = _decode_secret_value(env_secret_raw)
        if decoded is not None:
            _session_secret = decoded
            return _session_secret
        logger.warning("Invalid AUTH_SESSION_SECRET length; falling back to local secret file")

    data_dir = _get_data_dir()
    secret_path = data_dir / ".session_secret"

    try:
        if secret_path.exists():
            raw_bytes = secret_path.read_bytes()
            if len(raw_bytes) == 32:
                _session_secret = raw_bytes
                return _session_secret
            logger.warning("Invalid .session_secret length, regenerating")
            if rotate_session_secret():
                return _session_secret
            return None

        data_dir.mkdir(parents=True, exist_ok=True)
        new_secret = secrets.token_bytes(32)
        try:
            with open(secret_path, "xb") as f:
                f.write(new_secret)
            try:
                secret_path.chmod(0o600)
            except OSError:
                pass
        except FileExistsError:
            _session_secret = secret_path.read_bytes()
        else:
            _session_secret = new_secret
        return _session_secret
    except OSError as exc:
        logger.error("Failed to create or read .session_secret: %s", exc)
        return None


def rotate_session_secret() -> bool:
    """Rotate local session signing secret (invalidates all active sessions)."""
    global _session_secret
    data_dir = _get_data_dir()
    secret_path = data_dir / ".session_secret"
    data_dir.mkdir(parents=True, exist_ok=True)
    new_secret = secrets.token_bytes(32)
    try:
        tmp_path = secret_path.with_suffix(".tmp")
        tmp_path.write_bytes(new_secret)
        try:
            tmp_path.chmod(0o600)
        except OSError:
            pass
        tmp_path.replace(secret_path)
        _session_secret = new_secret
        logger.info("Session secret rotated successfully")
        return True
    except OSError as exc:
        logger.error("Failed to rotate .session_secret: %s", exc)
        return False


def refresh_auth_state() -> None:
    """Reload auth-related state from disk and environment."""
    global _auth_enabled, _session_secret
    _auth_enabled = None
    _session_secret = None


def is_auth_enabled() -> bool:
    """Return whether authentication is enabled."""
    global _auth_enabled
    if _auth_enabled is not None:
        return _auth_enabled
    _auth_enabled = _is_auth_enabled_from_env()
    return _auth_enabled


def get_google_oauth_config() -> Dict[str, str]:
    """Return Google OAuth 2.0 client configuration."""
    return {
        "client_id": _get_setting("GOOGLE_OAUTH_CLIENT_ID"),
        "client_secret": _get_setting("GOOGLE_OAUTH_CLIENT_SECRET"),
        "redirect_uri": _get_setting("GOOGLE_OAUTH_REDIRECT_URI"),
    }


def is_google_oauth_configured() -> bool:
    """Return True if Google OAuth client ID and secret are configured."""
    cfg = get_google_oauth_config()
    return bool(cfg["client_id"] and cfg["client_secret"])


def get_session_max_age_hours() -> int:
    """Return configured session max age in hours."""
    raw = _get_setting("AUTH_SESSION_MAX_AGE_HOURS") or _get_setting("ADMIN_SESSION_MAX_AGE_HOURS")
    if raw:
        try:
            parsed = int(raw)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return SESSION_MAX_AGE_HOURS_DEFAULT


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def _get_session_secret() -> Optional[bytes]:
    if not is_auth_enabled():
        return None
    return _load_session_secret()


def sanitize_redirect_path(redirect: Optional[str]) -> str:
    """Ensure redirect targets stay strictly relative to this app origin."""
    raw = (redirect or "").strip()
    if not raw or not raw.startswith("/") or raw.startswith("//") or raw.startswith("/\\"):
        return "/"
    parsed = urlparse(raw)
    if parsed.scheme or parsed.netloc:
        return "/"
    if raw.startswith("/login"):
        return "/"
    return raw


def create_session(email: str, name: str = "") -> str:
    """Create a signed session cookie token carrying user email and name."""
    secret = _get_session_secret()
    if not secret:
        return ""
    normalized_email = (email or "").strip().lower()
    if not normalized_email:
        return ""
    payload = {
        "email": normalized_email,
        "name": (name or "").strip()[:120],
        "ts": int(time.time()),
        "nonce": secrets.token_urlsafe(16),
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def parse_session(value: Optional[str]) -> Optional[Dict[str, Any]]:
    """Verify signature & expiry of a session token and return its payload."""
    secret = _get_session_secret()
    if not secret or not value:
        return None
    parts = value.split(".")
    if len(parts) != 2:
        return None
    payload_b64, sig = parts[0], parts[1]
    expected = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    email = payload.get("email")
    ts = payload.get("ts")
    if not isinstance(email, str) or not email.strip() or not isinstance(ts, (int, float)):
        return None
    if time.time() - float(ts) > get_session_max_age_hours() * 3600:
        return None
    return {
        "email": email.strip().lower(),
        "name": str(payload.get("name") or "").strip(),
        "ts": int(ts),
    }


def verify_session(value: Optional[str]) -> bool:
    """Return True if the session cookie token is valid and unexpired."""
    return parse_session(value) is not None


def create_oauth_state(redirect: str = "/") -> str:
    """Create an HMAC-signed OAuth CSRF state token."""
    secret = _load_session_secret()
    if not secret:
        return ""
    payload = {
        "redirect": sanitize_redirect_path(redirect),
        "ts": int(time.time()),
        "nonce": secrets.token_urlsafe(16),
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def verify_oauth_state(state: Optional[str], cookie_state: Optional[str]) -> Optional[str]:
    """Validate OAuth state query parameter against cookie and return sanitized redirect."""
    secret = _load_session_secret()
    if not secret or not state or not cookie_state:
        return None
    if not hmac.compare_digest(state, cookie_state):
        return None
    parts = state.split(".")
    if len(parts) != 2:
        return None
    payload_b64, sig = parts[0], parts[1]
    expected = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    ts = payload.get("ts")
    if not isinstance(ts, (int, float)):
        return None
    if time.time() - float(ts) > OAUTH_STATE_MAX_AGE_SEC:
        return None
    return sanitize_redirect_path(str(payload.get("redirect") or "/"))


def get_client_ip(request) -> str:
    """Get client IP, respecting TRUST_X_FORWARDED_FOR."""
    if os.getenv("TRUST_X_FORWARDED_FOR", "false").lower() == "true":
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[-1].strip()
    if request.client:
        return request.client.host or "127.0.0.1"
    return "127.0.0.1"
