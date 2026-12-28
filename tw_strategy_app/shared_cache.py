# -*- coding: utf-8 -*-
"""Non-intrusive SQLite WAL shared cache for Taiwan quotes and institutional flows."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, time as dt_time, timedelta, timezone
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any, Dict, Iterator, List, Optional, Sequence

from tw_strategy_app.config import resolve_sqlite_db_path

logger = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo

    _TPE_TZ = ZoneInfo("Asia/Taipei")
except Exception:  # pragma: no cover - fallback when tzdata is unavailable
    _TPE_TZ = timezone(timedelta(hours=8))

_MARKET_OPEN = dt_time(9, 0)
_MARKET_CLOSE = dt_time(13, 35)


def now_taipei() -> datetime:
    """Return current timezone-aware datetime in Asia/Taipei."""
    return datetime.now(tz=_TPE_TZ)


def _to_tpe(dt_value: Optional[datetime]) -> datetime:
    if dt_value is None:
        return now_taipei()
    if dt_value.tzinfo is None:
        return dt_value.replace(tzinfo=_TPE_TZ)
    return dt_value.astimezone(_TPE_TZ)


def is_tw_market_open(now_tpe: Optional[datetime] = None) -> bool:
    """Return True during Taiwan cash market regular trading window (Mon-Fri 09:00-13:35)."""
    cur = _to_tpe(now_tpe)
    if cur.weekday() >= 5:
        return False
    return _MARKET_OPEN <= cur.time() <= _MARKET_CLOSE


def latest_expected_tw_trade_date(now_tpe: Optional[datetime] = None) -> date:
    """Return the latest Taiwan trading date expected to have daily bar data."""
    cur = _to_tpe(now_tpe)
    d = cur.date()
    if cur.weekday() == 5:  # Saturday
        return d - timedelta(days=1)
    if cur.weekday() == 6:  # Sunday
        return d - timedelta(days=2)
    if cur.time() < _MARKET_OPEN:
        # Before opening bell, expect previous weekday's bar.
        return d - timedelta(days=3 if cur.weekday() == 0 else 1)
    return d


def _normalize_iso_date(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    text = str(value).strip().replace("/", "-")
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if len(text) >= 10:
        candidate = text[:10]
        try:
            date.fromisoformat(candidate)
            return candidate
        except ValueError:
            return None
    return None


class TwSharedCache:
    """Lightweight SQLite WAL cache sharing quote and institutional snapshots across processes.

    Creates only its own additive tables (`tw_shared_quote_cache` and
    `tw_shared_institutional_cache`) in the shared database without altering any
    upstream ORM model or table in `src/storage.py`.
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._db_path = Path(db_path) if db_path is not None else resolve_sqlite_db_path()
        self._initialized = False

    @property
    def db_path(self) -> Path:
        return self._db_path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def ensure_schema(self) -> None:
        if self._initialized and self._db_path.exists():
            return
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tw_shared_quote_cache (
                    code TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    name TEXT,
                    source TEXT,
                    payload_json TEXT NOT NULL,
                    trade_date TEXT,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (code, provider)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tw_shared_institutional_cache (
                    code TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    market TEXT,
                    foreign_net INTEGER,
                    trust_net INTEGER,
                    dealer_net INTEGER,
                    total_net INTEGER,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (code, trade_date)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tw_shared_ai_cache (
                    cache_key TEXT PRIMARY KEY,
                    code TEXT NOT NULL,
                    provider_used TEXT,
                    model_used TEXT,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tw_shared_ai_cache_code ON tw_shared_ai_cache(code)"
            )
            conn.commit()
        self._initialized = True

    def _is_quote_row_fresh(
        self,
        row: sqlite3.Row,
        *,
        ttl_seconds: int,
        now_tpe: Optional[datetime] = None,
    ) -> bool:
        cur = _to_tpe(now_tpe)
        fetched_raw = str(row["fetched_at"] or "")
        age_seconds: Optional[float] = None
        if fetched_raw:
            try:
                fetched_dt = _to_tpe(datetime.fromisoformat(fetched_raw))
                age_seconds = max(0.0, (cur - fetched_dt).total_seconds())
            except ValueError:
                age_seconds = None

        if is_tw_market_open(cur):
            if ttl_seconds <= 0:
                return False
            return age_seconds is not None and age_seconds <= float(ttl_seconds)

        # Outside regular trading hours, reuse snapshot from latest expected trading day.
        trade_date_str = _normalize_iso_date(row["trade_date"])
        expected_str = latest_expected_tw_trade_date(cur).isoformat()
        if trade_date_str and trade_date_str >= expected_str:
            return True
        if ttl_seconds > 0 and age_seconds is not None and age_seconds <= float(ttl_seconds):
            return True
        return False

    def get_quote(
        self,
        code: str,
        provider: str,
        *,
        ttl_seconds: int = 60,
        allow_any_provider: bool = False,
        now_tpe: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Read a fresh cached quote snapshot for the given Taiwan symbol."""
        self.ensure_schema()
        canonical_code = str(code or "").strip().upper()
        providers = ("yuanta", "yfinance") if allow_any_provider else (str(provider or "yfinance").strip().lower(),)
        with self._connect() as conn:
            for cand in providers:
                row = conn.execute(
                    """
                    SELECT code, provider, name, source, payload_json, trade_date, fetched_at
                    FROM tw_shared_quote_cache
                    WHERE code = ? AND provider = ?
                    """,
                    (canonical_code, cand),
                ).fetchone()
                if row is None:
                    continue
                if not self._is_quote_row_fresh(row, ttl_seconds=ttl_seconds, now_tpe=now_tpe):
                    continue
                try:
                    payload = json.loads(row["payload_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                if isinstance(payload, dict):
                    payload.setdefault("provider", row["provider"])
                    payload.setdefault("fetched_at", row["fetched_at"])
                    payload.setdefault("trade_date", row["trade_date"])
                    return payload
        return None

    def get_last_known_quote(self, code: str, *, provider: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Return latest cached quote regardless of TTL (used for cache-only inspection)."""
        self.ensure_schema()
        canonical_code = str(code or "").strip().upper()
        with self._connect() as conn:
            if provider:
                row = conn.execute(
                    """
                    SELECT code, provider, name, source, payload_json, trade_date, fetched_at
                    FROM tw_shared_quote_cache
                    WHERE code = ? AND provider = ?
                    """,
                    (canonical_code, provider.strip().lower()),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT code, provider, name, source, payload_json, trade_date, fetched_at
                    FROM tw_shared_quote_cache
                    WHERE code = ?
                    ORDER BY fetched_at DESC
                    LIMIT 1
                    """,
                    (canonical_code,),
                ).fetchone()
            if row is None:
                return None
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, json.JSONDecodeError):
                return None
            if isinstance(payload, dict):
                payload.setdefault("provider", row["provider"])
                payload.setdefault("fetched_at", row["fetched_at"])
                payload.setdefault("trade_date", row["trade_date"])
                return payload
        return None

    def save_quote(
        self,
        code: str,
        provider: str,
        payload: Dict[str, Any],
        *,
        trade_date: Optional[str] = None,
        now_tpe: Optional[datetime] = None,
    ) -> None:
        """Persist a normalized quote snapshot into tw_shared_quote_cache."""
        self.ensure_schema()
        canonical_code = str(code or "").strip().upper()
        prov = str(provider or "yfinance").strip().lower()
        cur = _to_tpe(now_tpe)
        iso_trade_date = _normalize_iso_date(trade_date) or latest_expected_tw_trade_date(cur).isoformat()
        fetched_at = cur.isoformat(timespec="seconds")
        name = str(payload.get("name") or "").strip()
        source = str(payload.get("source") or prov).strip()
        serialized = json.dumps(payload, ensure_ascii=False, default=str)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tw_shared_quote_cache (code, provider, name, source, payload_json, trade_date, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code, provider) DO UPDATE SET
                    name = excluded.name,
                    source = excluded.source,
                    payload_json = excluded.payload_json,
                    trade_date = excluded.trade_date,
                    fetched_at = excluded.fetched_at
                """,
                (canonical_code, prov, name, source, serialized, iso_trade_date, fetched_at),
            )
            conn.commit()

    def get_institutional_range(self, code: str, trade_dates: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        """Read cached institutional records keyed by ISO YYYY-MM-DD."""
        self.ensure_schema()
        canonical_code = str(code or "").strip().upper()
        normalized_dates = [d for d in (_normalize_iso_date(x) for x in trade_dates) if d]
        if not normalized_dates:
            return {}
        placeholders = ",".join("?" for _ in normalized_dates)
        params: List[Any] = [canonical_code, *normalized_dates]
        out: Dict[str, Dict[str, Any]] = {}
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT trade_date, payload_json
                FROM tw_shared_institutional_cache
                WHERE code = ? AND trade_date IN ({placeholders})
                ORDER BY trade_date ASC
                """,
                params,
            ).fetchall()
            for row in rows:
                try:
                    parsed = json.loads(row["payload_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                if isinstance(parsed, dict):
                    out[str(row["trade_date"])] = parsed
        return out

    def save_institutional_records(
        self,
        code: str,
        records: Sequence[Dict[str, Any]],
        *,
        now_tpe: Optional[datetime] = None,
    ) -> int:
        """Persist Taiwan institutional investor net buy/sell records."""
        if not records:
            return 0
        self.ensure_schema()
        canonical_code = str(code or "").strip().upper()
        fetched_at = _to_tpe(now_tpe).isoformat(timespec="seconds")
        saved = 0
        with self._connect() as conn:
            for rec in records:
                iso_date = _normalize_iso_date(rec.get("date") or rec.get("trade_date"))
                if not iso_date:
                    continue
                payload = dict(rec)
                payload["date"] = iso_date
                serialized = json.dumps(payload, ensure_ascii=False, default=str)
                conn.execute(
                    """
                    INSERT INTO tw_shared_institutional_cache
                        (code, trade_date, market, foreign_net, trust_net, dealer_net, total_net, payload_json, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code, trade_date) DO UPDATE SET
                        market = excluded.market,
                        foreign_net = excluded.foreign_net,
                        trust_net = excluded.trust_net,
                        dealer_net = excluded.dealer_net,
                        total_net = excluded.total_net,
                        payload_json = excluded.payload_json,
                        fetched_at = excluded.fetched_at
                    """,
                    (
                        canonical_code,
                        iso_date,
                        payload.get("market"),
                        payload.get("foreign_net"),
                        payload.get("trust_net"),
                        payload.get("dealer_net"),
                        payload.get("total_net"),
                        serialized,
                        fetched_at,
                    ),
                )
                saved += 1
            conn.commit()
        return saved

    def get_ai_result(
        self,
        cache_key: str,
        *,
        ttl_seconds: int = 43200,
        now_tpe: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Read a fresh shared AI interpretation result if within ``ttl_seconds``."""
        self.ensure_schema()
        key = str(cache_key or "").strip()
        if not key or ttl_seconds <= 0:
            return None
        cur = _to_tpe(now_tpe)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json, created_at
                FROM tw_shared_ai_cache
                WHERE cache_key = ?
                """,
                (key,),
            ).fetchone()
            if row is None:
                return None
            created_raw = str(row["created_at"] or "")
            try:
                created_dt = _to_tpe(datetime.fromisoformat(created_raw))
                age_seconds = (cur - created_dt).total_seconds()
            except ValueError:
                age_seconds = float(ttl_seconds) + 1.0
            if age_seconds >= float(ttl_seconds) or age_seconds < 0:
                conn.execute("DELETE FROM tw_shared_ai_cache WHERE cache_key = ?", (key,))
                return None
            try:
                payload = json.loads(str(row["payload_json"]))
            except json.JSONDecodeError:
                conn.execute("DELETE FROM tw_shared_ai_cache WHERE cache_key = ?", (key,))
                return None
            if not isinstance(payload, dict):
                return None
            payload["cache_hit"] = True
            payload["cached_at"] = created_raw
            payload["cache_ttl_seconds"] = int(ttl_seconds)
            return payload

    def save_ai_result(
        self,
        cache_key: str,
        code: str,
        payload: Dict[str, Any],
        *,
        now_tpe: Optional[datetime] = None,
    ) -> str:
        """Persist an AI interpretation result in the shared SQLite cache."""
        self.ensure_schema()
        key = str(cache_key or "").strip()
        canonical_code = str(code or "").strip().upper()
        created_at = _to_tpe(now_tpe).isoformat(timespec="seconds")
        stored = dict(payload)
        stored.pop("cache_hit", None)
        stored.pop("cached_at", None)
        stored.pop("cache_ttl_seconds", None)
        serialized = json.dumps(stored, ensure_ascii=False, default=str)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tw_shared_ai_cache
                    (cache_key, code, provider_used, model_used, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    code = excluded.code,
                    provider_used = excluded.provider_used,
                    model_used = excluded.model_used,
                    payload_json = excluded.payload_json,
                    created_at = excluded.created_at
                """,
                (
                    key,
                    canonical_code,
                    str(stored.get("provider_used") or ""),
                    str(stored.get("model_used") or ""),
                    serialized,
                    created_at,
                ),
            )
            conn.commit()
        return created_at
