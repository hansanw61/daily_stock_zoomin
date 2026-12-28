# -*- coding: utf-8 -*-
"""Plain-text account allowlist & approval store with hot-reload and optional GCS sync."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

VALID_ROLES: Tuple[str, ...] = ("admin", "user")
VALID_STATUSES: Tuple[str, ...] = ("approved", "pending", "rejected", "disabled")
DEFAULT_ADMIN_FALLBACK = "hans.anw61@gmail.com"
MAX_NOTE_LENGTH = 300
MAX_NAME_LENGTH = 120
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TZ_UTC8 = timezone(timedelta(hours=8))

_FILE_HEADER = (
    "# Daily Stock Analysis - Authorized Accounts\n"
    "# Format: email | role(admin/user) | status(approved/pending/rejected/disabled) | name | note | updated_at\n"
    "# Lines starting with # and blank lines are ignored.\n"
)


class AccountVersionConflictError(Exception):
    """Raised when raw account file update detects a concurrent modification."""


@dataclass
class AccountRecord:
    """Single authorized or pending account entry."""

    email: str
    role: str = "user"
    status: str = "pending"
    name: str = ""
    note: str = ""
    updated_at: str = ""

    def to_dict(self) -> Dict[str, str]:
        """Serialize account record for JSON API responses (camelCase)."""
        return {
            "email": self.email,
            "role": self.role,
            "status": self.status,
            "name": self.name,
            "note": self.note,
            "updatedAt": self.updated_at,
        }


def _now_iso() -> str:
    return datetime.now(tz=_TZ_UTC8).isoformat(timespec="seconds")


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _sanitize_field(value: str, max_len: int) -> str:
    cleaned = (value or "").replace("|", "/").replace("\r", " ").replace("\n", " ").strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    return cleaned


def _compute_version(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_default_admins() -> List[str]:
    raw = os.getenv("AUTH_DEFAULT_ADMINS")
    if raw is None or not raw.strip():
        raw = DEFAULT_ADMIN_FALLBACK
    admins: List[str] = []
    seen = set()
    for part in raw.split(","):
        email = _normalize_email(part)
        if email and _EMAIL_RE.match(email) and email not in seen:
            seen.add(email)
            admins.append(email)
    if not admins:
        admins.append(DEFAULT_ADMIN_FALLBACK)
    return admins


def parse_accounts_text(text: str) -> Tuple[List[AccountRecord], List[str]]:
    """Parse plain-text account list into records and line-numbered errors."""
    records: List[AccountRecord] = []
    errors: List[str] = []
    seen_emails: Dict[str, int] = {}

    for line_no, raw_line in enumerate((text or "").splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = [part.strip() for part in stripped.split("|")]
        if len(parts) > 6:
            errors.append(f"Line {line_no}: expected at most 6 '|' separated fields.")
            continue

        email = _normalize_email(parts[0])
        if not email or not _EMAIL_RE.match(email):
            errors.append(f"Line {line_no}: invalid email '{parts[0]}'.")
            continue
        if email in seen_emails:
            errors.append(
                f"Line {line_no}: duplicate email '{email}' (first seen on line {seen_emails[email]})."
            )
            continue

        role = (parts[1] if len(parts) >= 2 and parts[1] else "user").lower()
        if role not in VALID_ROLES:
            errors.append(
                f"Line {line_no}: invalid role '{role}' (allowed: {', '.join(VALID_ROLES)})."
            )
            continue

        status = (parts[2] if len(parts) >= 3 and parts[2] else "pending").lower()
        if status not in VALID_STATUSES:
            errors.append(
                f"Line {line_no}: invalid status '{status}' (allowed: {', '.join(VALID_STATUSES)})."
            )
            continue

        name = _sanitize_field(parts[3], MAX_NAME_LENGTH) if len(parts) >= 4 else ""
        note = _sanitize_field(parts[4], MAX_NOTE_LENGTH) if len(parts) >= 5 else ""
        updated_at = parts[5].strip() if len(parts) >= 6 else ""

        seen_emails[email] = line_no
        records.append(
            AccountRecord(
                email=email,
                role=role,
                status=status,
                name=name,
                note=note,
                updated_at=updated_at,
            )
        )

    return records, errors


def serialize_accounts(accounts: List[AccountRecord]) -> str:
    """Serialize account records back to canonical plain-text format."""
    lines = [_FILE_HEADER.rstrip("\n")]
    for rec in accounts:
        email = _normalize_email(rec.email)
        role = rec.role.lower() if rec.role in VALID_ROLES else "user"
        status = rec.status.lower() if rec.status in VALID_STATUSES else "pending"
        name = _sanitize_field(rec.name, MAX_NAME_LENGTH)
        note = _sanitize_field(rec.note, MAX_NOTE_LENGTH)
        updated_at = (rec.updated_at or _now_iso()).strip()
        lines.append(f"{email} | {role} | {status} | {name} | {note} | {updated_at}")
    return "\n".join(lines) + "\n"


def _has_active_admin(accounts: List[AccountRecord]) -> bool:
    return any(rec.role == "admin" and rec.status == "approved" for rec in accounts)


def _parse_gcs_uri(uri: str) -> Optional[Tuple[str, str]]:
    text = (uri or "").strip()
    if not text.startswith("gs://"):
        return None
    remainder = text[len("gs://"):]
    if "/" not in remainder:
        return None
    bucket, obj = remainder.split("/", 1)
    bucket = bucket.strip()
    obj = obj.strip().lstrip("/")
    if not bucket or not obj:
        return None
    return bucket, obj


def _get_gcs_access_token() -> Optional[str]:
    try:
        import google.auth
        from google.auth.transport.requests import Request as GoogleAuthRequest

        creds, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/devstorage.read_write"]
        )
        creds.refresh(GoogleAuthRequest())
        return creds.token
    except Exception as exc:
        logger.warning("Failed to obtain GCP credentials for account store GCS sync: %s", exc)
        return None


def compute_account_counts(accounts: List[AccountRecord]) -> Dict[str, int]:
    """Compute summary counts for account list."""
    counts = {
        "total": len(accounts),
        "pending": 0,
        "approved": 0,
        "rejected": 0,
        "disabled": 0,
        "admins": 0,
    }
    for rec in accounts:
        if rec.status in counts:
            counts[rec.status] += 1
        if rec.role == "admin" and rec.status == "approved":
            counts["admins"] += 1
    return counts


class AccountStore:
    """Thread-safe plain-text account repository with hot-reload and optional GCS sync."""

    def __init__(self, file_path: Optional[Path] = None, gcs_uri: Optional[str] = None) -> None:
        self._explicit_path = Path(file_path) if file_path is not None else None
        self._explicit_gcs_uri = gcs_uri
        self._lock = threading.RLock()
        self._cache_key: Optional[Tuple[str, int, int]] = None
        self._cached_text: str = ""
        self._cached_records: List[AccountRecord] = []
        self._gcs_pulled_once: bool = False

    def _resolve_file_path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        from src.config import setup_env

        setup_env()
        configured = os.getenv("AUTH_ACCOUNTS_FILE", "").strip()
        if configured:
            return Path(configured).expanduser().resolve()
        db_path = os.getenv("DATABASE_PATH", "./data/stock_analysis.db")
        return Path(db_path).resolve().parent / "auth_accounts.txt"

    def _resolve_gcs_uri(self) -> str:
        if self._explicit_gcs_uri is not None:
            return self._explicit_gcs_uri.strip()
        return os.getenv("AUTH_ACCOUNTS_GCS_URI", "").strip()

    @property
    def file_path(self) -> Path:
        return self._resolve_file_path()

    def _pull_from_gcs(self) -> Optional[str]:
        gcs_uri = self._resolve_gcs_uri()
        parsed = _parse_gcs_uri(gcs_uri)
        if not parsed:
            return None
        bucket, obj = parsed
        token = _get_gcs_access_token()
        if not token:
            return None
        url = (
            f"https://storage.googleapis.com/storage/v1/b/{quote(bucket, safe='')}"
            f"/o/{quote(obj, safe='')}?alt=media"
        )
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(url, headers={"Authorization": f"Bearer {token}"})
            if resp.status_code == 404:
                logger.info("GCS account store object not found, will seed locally: %s", gcs_uri)
                return None
            resp.raise_for_status()
            return resp.text
        except Exception as exc:
            logger.warning("Failed to pull account store from GCS (%s): %s", gcs_uri, exc)
            return None

    def _push_to_gcs(self, content: str) -> None:
        gcs_uri = self._resolve_gcs_uri()
        parsed = _parse_gcs_uri(gcs_uri)
        if not parsed:
            return
        bucket, obj = parsed
        token = _get_gcs_access_token()
        if not token:
            return
        url = (
            f"https://storage.googleapis.com/upload/storage/v1/b/{quote(bucket, safe='')}"
            f"/o?uploadType=media&name={quote(obj, safe='')}"
        )
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "text/plain; charset=utf-8",
                    },
                    content=content.encode("utf-8"),
                )
            resp.raise_for_status()
            logger.info("Synced account store to GCS: %s", gcs_uri)
        except Exception as exc:
            logger.warning("Failed to push account store to GCS (%s): %s", gcs_uri, exc)

    def _write_file_atomic(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(content, encoding="utf-8")
        try:
            tmp_path.chmod(0o600)
        except OSError:
            pass
        os.replace(tmp_path, path)
        stat = path.stat()
        self._cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
        self._cached_text = content

    def _seed_default_accounts(self) -> List[AccountRecord]:
        now = _now_iso()
        return [
            AccountRecord(
                email=email,
                role="admin",
                status="approved",
                name="Default Admin",
                note="Default admin",
                updated_at=now,
            )
            for email in _parse_default_admins()
        ]

    def ensure_initialized(self) -> None:
        """Ensure account text file exists and cache is up to date."""
        with self._lock:
            self._reload_locked()

    def _reload_locked(self) -> List[AccountRecord]:
        path = self._resolve_file_path()
        if not self._gcs_pulled_once and self._resolve_gcs_uri():
            self._gcs_pulled_once = True
            remote_text = self._pull_from_gcs()
            if remote_text:
                records, errors = parse_accounts_text(remote_text)
                if not errors and _has_active_admin(records):
                    self._write_file_atomic(path, remote_text)
                    self._cached_records = records
                    return list(records)
                logger.warning(
                    "Ignored invalid GCS account store content: errors=%s",
                    errors[:3],
                )

        if not path.exists():
            seeded = self._seed_default_accounts()
            content = serialize_accounts(seeded)
            self._write_file_atomic(path, content)
            self._cached_records = seeded
            self._push_to_gcs(content)
            return list(seeded)

        stat = path.stat()
        cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
        if self._cache_key == cache_key:
            return list(self._cached_records)

        text = path.read_text(encoding="utf-8")
        records, errors = parse_accounts_text(text)
        if errors:
            logger.warning(
                "Account store file %s has %d invalid line(s); valid entries retained: %s",
                path,
                len(errors),
                "; ".join(errors[:3]),
            )
        self._cache_key = cache_key
        self._cached_text = text
        self._cached_records = records
        return list(records)

    def _persist_records_locked(self, records: List[AccountRecord]) -> List[AccountRecord]:
        if not _has_active_admin(records):
            raise ValueError("At least one approved admin account must remain.")
        path = self._resolve_file_path()
        content = serialize_accounts(records)
        self._write_file_atomic(path, content)
        self._cached_records = list(records)
        self._push_to_gcs(content)
        return list(records)

    def list_accounts(self) -> List[AccountRecord]:
        with self._lock:
            return self._reload_locked()

    def get_account(self, email: str) -> Optional[AccountRecord]:
        target = _normalize_email(email)
        if not target:
            return None
        with self._lock:
            for rec in self._reload_locked():
                if rec.email == target:
                    return AccountRecord(**rec.__dict__)
        return None

    def register_or_touch_google_user(self, email: str, name: str = "") -> AccountRecord:
        normalized = _normalize_email(email)
        if not _EMAIL_RE.match(normalized):
            raise ValueError(f"Invalid email address: {email}")
        clean_name = _sanitize_field(name, MAX_NAME_LENGTH)
        default_admins = set(_parse_default_admins())

        with self._lock:
            records = self._reload_locked()
            for idx, rec in enumerate(records):
                if rec.email == normalized:
                    if clean_name and clean_name != rec.name:
                        updated = AccountRecord(
                            email=rec.email,
                            role=rec.role,
                            status=rec.status,
                            name=clean_name,
                            note=rec.note,
                            updated_at=_now_iso(),
                        )
                        records[idx] = updated
                        self._persist_records_locked(records)
                        return updated
                    return AccountRecord(**rec.__dict__)

            if normalized in default_admins:
                new_rec = AccountRecord(
                    email=normalized,
                    role="admin",
                    status="approved",
                    name=clean_name or "Default Admin",
                    note="Default admin",
                    updated_at=_now_iso(),
                )
            else:
                new_rec = AccountRecord(
                    email=normalized,
                    role="user",
                    status="pending",
                    name=clean_name,
                    note="",
                    updated_at=_now_iso(),
                )
            records.append(new_rec)
            self._persist_records_locked(records)
            return new_rec

    def update_pending_note(self, email: str, note: str) -> AccountRecord:
        normalized = _normalize_email(email)
        clean_note = _sanitize_field(note, MAX_NOTE_LENGTH)
        with self._lock:
            records = self._reload_locked()
            for idx, rec in enumerate(records):
                if rec.email == normalized:
                    updated = AccountRecord(
                        email=rec.email,
                        role=rec.role,
                        status=rec.status,
                        name=rec.name,
                        note=clean_note,
                        updated_at=_now_iso(),
                    )
                    records[idx] = updated
                    self._persist_records_locked(records)
                    return updated
        raise KeyError(f"Account not found: {normalized}")

    def upsert_account(
        self,
        email: str,
        role: str = "user",
        status: str = "pending",
        name: Optional[str] = None,
        note: Optional[str] = None,
    ) -> AccountRecord:
        normalized = _normalize_email(email)
        if not _EMAIL_RE.match(normalized):
            raise ValueError(f"Invalid email address: {email}")
        norm_role = (role or "user").strip().lower()
        if norm_role not in VALID_ROLES:
            raise ValueError(f"Invalid role '{role}'. Allowed: {', '.join(VALID_ROLES)}.")
        norm_status = (status or "pending").strip().lower()
        if norm_status not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{status}'. Allowed: {', '.join(VALID_STATUSES)}.")

        with self._lock:
            records = self._reload_locked()
            now = _now_iso()
            for idx, rec in enumerate(records):
                if rec.email == normalized:
                    updated = AccountRecord(
                        email=normalized,
                        role=norm_role,
                        status=norm_status,
                        name=_sanitize_field(name, MAX_NAME_LENGTH) if name is not None else rec.name,
                        note=_sanitize_field(note, MAX_NOTE_LENGTH) if note is not None else rec.note,
                        updated_at=now,
                    )
                    records[idx] = updated
                    self._persist_records_locked(records)
                    return updated

            created = AccountRecord(
                email=normalized,
                role=norm_role,
                status=norm_status,
                name=_sanitize_field(name or "", MAX_NAME_LENGTH),
                note=_sanitize_field(note or "", MAX_NOTE_LENGTH),
                updated_at=now,
            )
            records.append(created)
            self._persist_records_locked(records)
            return created

    def batch_update_status(self, emails: List[str], status: str) -> List[AccountRecord]:
        norm_status = (status or "").strip().lower()
        if norm_status not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{status}'. Allowed: {', '.join(VALID_STATUSES)}.")
        targets = {_normalize_email(item) for item in emails if _normalize_email(item)}
        if not targets:
            return []

        with self._lock:
            records = self._reload_locked()
            now = _now_iso()
            updated_records: List[AccountRecord] = []
            for idx, rec in enumerate(records):
                if rec.email in targets:
                    updated = AccountRecord(
                        email=rec.email,
                        role=rec.role,
                        status=norm_status,
                        name=rec.name,
                        note=rec.note,
                        updated_at=now,
                    )
                    records[idx] = updated
                    updated_records.append(updated)
            if updated_records:
                self._persist_records_locked(records)
            return updated_records

    def delete_account(self, email: str) -> bool:
        normalized = _normalize_email(email)
        with self._lock:
            records = self._reload_locked()
            remaining = [rec for rec in records if rec.email != normalized]
            if len(remaining) == len(records):
                return False
            self._persist_records_locked(remaining)
            return True

    def read_raw_text(self) -> Tuple[str, str, str]:
        """Return (raw_content, sha256_version, file_path)."""
        with self._lock:
            self._reload_locked()
            path = self._resolve_file_path()
            content = self._cached_text
            return content, _compute_version(content), str(path)

    def write_raw_text(
        self,
        content: str,
        expected_version: Optional[str] = None,
    ) -> Tuple[List[AccountRecord], str]:
        """Validate and atomically overwrite the raw plain-text accounts file."""
        with self._lock:
            self._reload_locked()
            current_version = _compute_version(self._cached_text)
            if expected_version and expected_version.strip() and expected_version.strip() != current_version:
                raise AccountVersionConflictError(
                    "The account file was modified elsewhere. Reload and try again."
                )

            records, errors = parse_accounts_text(content)
            if errors:
                raise ValueError("\n".join(errors))
            if not _has_active_admin(records):
                raise ValueError("At least one approved admin account must remain.")

            normalized_content = content if content.endswith("\n") else (content + "\n")
            path = self._resolve_file_path()
            self._write_file_atomic(path, normalized_content)
            self._cached_records = records
            self._push_to_gcs(normalized_content)
            return list(records), _compute_version(normalized_content)


_account_store_lock = threading.Lock()
_account_store_instance: Optional[AccountStore] = None


def get_account_store() -> AccountStore:
    """Return the process-wide AccountStore singleton."""
    global _account_store_instance
    if _account_store_instance is None:
        with _account_store_lock:
            if _account_store_instance is None:
                _account_store_instance = AccountStore()
    return _account_store_instance


def reset_account_store() -> None:
    """Reset the AccountStore singleton (intended for tests)."""
    global _account_store_instance
    with _account_store_lock:
        _account_store_instance = None
