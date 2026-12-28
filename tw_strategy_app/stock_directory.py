# -*- coding: utf-8 -*-
"""Taiwan stock directory with SQLite WAL caching, official open-data sync, and fuzzy lookup."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import difflib
import logging
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
import unicodedata

from tw_strategy_app.config import resolve_sqlite_db_path
from tw_strategy_app.market_store import normalize_tw_symbol

logger = logging.getLogger(__name__)

_TWSE_OPENAPI_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
_TPEX_OPENAPI_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

_STOCK_CODE_FILTER_RE = re.compile(r"^(?:00[0-9]{2,4}[A-Z]?|[1-9][0-9]{3}[A-Z]?)$")
_BARE_TW_CODE_RE = re.compile(r"^[0-9]{4,5}[A-Za-z]?$")
_ASCII_ALPHA_RE = re.compile(r"^[A-Za-z]{1,10}$")

# Built-in seed entries ensure offline usability and instant fallback suggestions.
_BUILTIN_SEED_STOCKS: Tuple[Tuple[str, str, str], ...] = (
    # TWSE (上市)
    ("2330", "台積電", "TW"),
    ("2317", "鴻海", "TW"),
    ("2454", "聯發科", "TW"),
    ("2308", "台達電", "TW"),
    ("2382", "廣達", "TW"),
    ("2303", "聯電", "TW"),
    ("2002", "中鋼", "TW"),
    ("2013", "中鋼構", "TW"),
    ("2006", "東和鋼鐵", "TW"),
    ("2014", "中鴻", "TW"),
    ("2027", "大成鋼", "TW"),
    ("2881", "富邦金", "TW"),
    ("2882", "國泰金", "TW"),
    ("2891", "中信金", "TW"),
    ("2886", "兆豐金", "TW"),
    ("2884", "玉山金", "TW"),
    ("2880", "華南金", "TW"),
    ("2885", "元大金", "TW"),
    ("2892", "第一金", "TW"),
    ("2890", "永豐金", "TW"),
    ("2412", "中華電", "TW"),
    ("3045", "台灣大", "TW"),
    ("4904", "遠傳", "TW"),
    ("1301", "台塑", "TW"),
    ("1303", "南亞", "TW"),
    ("1326", "台化", "TW"),
    ("6505", "台塑化", "TW"),
    ("1216", "統一", "TW"),
    ("2603", "長榮", "TW"),
    ("2609", "陽明", "TW"),
    ("2615", "萬海", "TW"),
    ("2618", "長榮航", "TW"),
    ("2610", "華航", "TW"),
    ("2357", "華碩", "TW"),
    ("2379", "瑞昱", "TW"),
    ("3034", "聯詠", "TW"),
    ("3231", "緯創", "TW"),
    ("6669", "緯穎", "TW"),
    ("3017", "奇鋐", "TW"),
    ("2345", "智邦", "TW"),
    ("3661", "世芯-KY", "TW"),
    ("3711", "日月光投控", "TW"),
    ("2327", "國巨", "TW"),
    ("3008", "大立光", "TW"),
    ("8046", "南電", "TW"),
    ("6781", "AES-KY", "TW"),
    ("0050", "元大台灣50", "TW"),
    ("0056", "元大高股息", "TW"),
    ("00878", "國泰永續高股息", "TW"),
    ("00919", "群益台灣精選高息", "TW"),
    ("00929", "復華台灣科技優息", "TW"),
    ("006208", "富邦台50", "TW"),
    # TPEx (上櫃)
    ("5347", "世界", "TWO"),
    ("6488", "環球晶", "TWO"),
    ("8299", "群聯", "TWO"),
    ("8069", "元太", "TWO"),
    ("5274", "信驊", "TWO"),
    ("3529", "力旺", "TWO"),
    ("6510", "精測", "TWO"),
    ("3105", "穩懋", "TWO"),
    ("5483", "中美晶", "TWO"),
    ("6147", "頎邦", "TWO"),
    ("3293", "鈊象", "TWO"),
    ("6274", "台燿", "TWO"),
    ("3324", "雙鴻", "TWO"),
    ("6223", "旺矽", "TWO"),
    ("4966", "譜瑞-KY", "TWO"),
    ("00679B", "元大美債20年", "TWO"),
)

_POPULAR_FALLBACK_CODES: Tuple[str, ...] = (
    "2330.TW",
    "2317.TW",
    "2002.TW",
    "2454.TW",
    "0050.TW",
    "5347.TWO",
    "6488.TWO",
    "8299.TWO",
)


@dataclass(frozen=True)
class TwStockEntry:
    """Single Taiwan listed/OTC stock or ETF directory entry."""

    code: str
    bare_code: str
    name: str
    market: str  # "twse" or "tpex"

    def to_dict(self) -> Dict[str, str]:
        return {
            "code": self.code,
            "bare_code": self.bare_code,
            "name": self.name,
            "market": self.market,
            "market_label": "上櫃" if self.market == "tpex" else "上市",
        }


def _seed_entries() -> List[TwStockEntry]:
    entries: List[TwStockEntry] = []
    for bare, name, suffix in _BUILTIN_SEED_STOCKS:
        market = "tpex" if suffix == "TWO" else "twse"
        entries.append(TwStockEntry(code=f"{bare}.{suffix}", bare_code=bare, name=name, market=market))
    return entries


def _normalize_query(raw: str) -> str:
    text = unicodedata.normalize("NFKC", str(raw or "")).strip().strip("'\"「」『』")
    return re.sub(r"\s+", "", text)


def _fetch_official_entries(timeout: int = 6) -> List[TwStockEntry]:
    """Fetch TWSE and TPEx stock/ETF lists from official free OpenAPI endpoints (fail-open)."""
    import requests

    results: Dict[str, TwStockEntry] = {}
    headers = {"User-Agent": _UA}

    # TWSE (上市)
    try:
        resp = requests.get(_TWSE_OPENAPI_URL, headers=headers, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list):
            for row in payload:
                if not isinstance(row, dict):
                    continue
                bare = str(row.get("Code") or "").strip().upper()
                name = str(row.get("Name") or "").strip()
                if not bare or not name or not _STOCK_CODE_FILTER_RE.fullmatch(bare):
                    continue
                code = f"{bare}.TW"
                results[code] = TwStockEntry(code=code, bare_code=bare, name=name, market="twse")
    except Exception as exc:  # noqa: BLE001 - fail-open by contract
        logger.info("[tw-dir] TWSE OpenAPI fetch failed: %s", exc)

    # TPEx (上櫃)
    try:
        resp = requests.get(_TPEX_OPENAPI_URL, headers=headers, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list):
            for row in payload:
                if not isinstance(row, dict):
                    continue
                bare = str(row.get("SecuritiesCompanyCode") or "").strip().upper()
                name = str(row.get("CompanyName") or "").strip()
                if not bare or not name or not _STOCK_CODE_FILTER_RE.fullmatch(bare):
                    continue
                code = f"{bare}.TWO"
                results[code] = TwStockEntry(code=code, bare_code=bare, name=name, market="tpex")
    except Exception as exc:  # noqa: BLE001 - fail-open by contract
        logger.info("[tw-dir] TPEx OpenAPI fetch failed: %s", exc)

    return list(results.values())


def _is_non_tw_symbol(query: str) -> bool:
    q_upper = query.upper()
    if "." in q_upper:
        return not (q_upper.endswith(".TW") or q_upper.endswith(".TWO"))
    if _ASCII_ALPHA_RE.fullmatch(query):
        return True
    if query.isdigit() and len(query) == 6 and not query.startswith("00"):
        return True
    return False


class TwStockDirectory:
    """SQLite-backed Taiwan stock directory supporting name/code auto-resolution and suggestions."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        ttl_seconds: int = 86400,
        timeout: int = 6,
        fetcher_fn: Optional[Callable[[], List[TwStockEntry]]] = None,
    ) -> None:
        self._db_path = Path(db_path) if db_path is not None else resolve_sqlite_db_path()
        self._ttl_seconds = max(0, int(ttl_seconds))
        self._timeout = max(1, int(timeout))
        self._fetcher_fn = fetcher_fn
        self._lock = threading.RLock()
        self._initialized = False
        self._mem_entries: Optional[List[TwStockEntry]] = None
        self._mem_by_code: Dict[str, TwStockEntry] = {}
        self._mem_updated_at: Optional[datetime] = None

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
                CREATE TABLE IF NOT EXISTS tw_stock_directory (
                    code TEXT PRIMARY KEY,
                    bare_code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    market TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tw_stock_dir_bare ON tw_stock_directory(bare_code)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tw_stock_dir_name ON tw_stock_directory(name)"
            )
            conn.commit()
        self._initialized = True

    def _merge_with_seeds(self, entries: List[TwStockEntry]) -> List[TwStockEntry]:
        merged: Dict[str, TwStockEntry] = {e.code: e for e in _seed_entries()}
        for entry in entries:
            merged[entry.code] = entry
        return list(merged.values())

    def _load_from_db(self) -> Tuple[List[TwStockEntry], Optional[datetime]]:
        self.ensure_schema()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT code, bare_code, name, market, updated_at FROM tw_stock_directory"
            ).fetchall()
        if not rows:
            return [], None
        entries: List[TwStockEntry] = []
        latest_ts: Optional[datetime] = None
        for r in rows:
            entries.append(
                TwStockEntry(
                    code=str(r["code"]).upper(),
                    bare_code=str(r["bare_code"]).upper(),
                    name=str(r["name"]).strip(),
                    market=str(r["market"]).strip().lower(),
                )
            )
            raw_ts = str(r["updated_at"] or "")
            if raw_ts:
                try:
                    dt = datetime.fromisoformat(raw_ts)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    if latest_ts is None or dt > latest_ts:
                        latest_ts = dt
                except ValueError:
                    pass
        return entries, latest_ts

    def _save_to_db(self, entries: List[TwStockEntry], updated_at: datetime) -> None:
        self.ensure_schema()
        ts_iso = updated_at.isoformat()
        rows = [(e.code, e.bare_code, e.name, e.market, ts_iso) for e in entries]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO tw_stock_directory (code, bare_code, name, market, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    bare_code = excluded.bare_code,
                    name = excluded.name,
                    market = excluded.market,
                    updated_at = excluded.updated_at
                """,
                rows,
            )

    def _is_fresh(self, updated_at: Optional[datetime]) -> bool:
        if updated_at is None or self._ttl_seconds <= 0:
            return False
        age = (datetime.now(tz=timezone.utc) - updated_at).total_seconds()
        return age <= float(self._ttl_seconds)

    def get_entries(self, *, allow_network: bool = True) -> List[TwStockEntry]:
        """Return merged TW stock entries from memory/SQLite cache, refreshing if stale."""
        with self._lock:
            if self._mem_entries is not None and (not allow_network or self._is_fresh(self._mem_updated_at)):
                return self._mem_entries

            db_entries: List[TwStockEntry] = []
            db_ts: Optional[datetime] = None
            try:
                db_entries, db_ts = self._load_from_db()
            except Exception as exc:
                logger.warning("[tw-dir] Failed to load SQLite stock directory: %s", exc)

            if db_entries and (not allow_network or self._is_fresh(db_ts)):
                merged = self._merge_with_seeds(db_entries)
                self._mem_entries = merged
                self._mem_by_code = {e.code: e for e in merged}
                self._mem_updated_at = db_ts
                return merged

            fetched: List[TwStockEntry] = []
            if allow_network:
                try:
                    if self._fetcher_fn is not None:
                        fetched = list(self._fetcher_fn() or [])
                    else:
                        fetched = _fetch_official_entries(timeout=self._timeout)
                except Exception as exc:
                    logger.warning("[tw-dir] Directory refresh failed: %s", exc)

            if fetched:
                now_utc = datetime.now(tz=timezone.utc)
                try:
                    self._save_to_db(fetched, now_utc)
                except Exception as exc:
                    logger.warning("[tw-dir] Failed to persist SQLite stock directory: %s", exc)
                merged = self._merge_with_seeds(fetched)
                self._mem_entries = merged
                self._mem_by_code = {e.code: e for e in merged}
                self._mem_updated_at = now_utc
                return merged

            merged = self._merge_with_seeds(db_entries)
            self._mem_entries = merged
            self._mem_by_code = {e.code: e for e in merged}
            self._mem_updated_at = db_ts
            return merged

    def lookup_name(self, code: str, *, allow_network: bool = False) -> str:
        """Return known Chinese stock name for a canonical ``CODE.TW`` / ``CODE.TWO`` symbol."""
        key = str(code or "").strip().upper()
        if not key:
            return ""
        self.get_entries(allow_network=allow_network)
        entry = self._mem_by_code.get(key)
        return entry.name if entry else ""

    def _fallback_suggestions(self, entries: List[TwStockEntry], limit: int) -> List[TwStockEntry]:
        by_code = {e.code: e for e in entries}
        out: List[TwStockEntry] = []
        for c in _POPULAR_FALLBACK_CODES:
            item = by_code.get(c)
            if item is not None:
                out.append(item)
            if len(out) >= limit:
                return out
        for item in entries:
            if item not in out:
                out.append(item)
            if len(out) >= limit:
                break
        return out

    def _score_entry(self, q_upper: str, entry: TwStockEntry) -> float:
        name_upper = entry.name.upper()
        bare = entry.bare_code
        code = entry.code
        if bare == q_upper or code == q_upper:
            return 100.0
        if name_upper == q_upper:
            return 98.0
        if bare.startswith(q_upper):
            return 85.0
        if name_upper.startswith(q_upper):
            return 80.0
        if q_upper in name_upper or q_upper in bare:
            return 70.0

        name_ratio = difflib.SequenceMatcher(None, q_upper, name_upper).ratio()
        code_ratio = difflib.SequenceMatcher(None, q_upper, bare).ratio() if q_upper.isdigit() else 0.0
        best_ratio = max(name_ratio, code_ratio)
        overlap = len(set(q_upper) & set(name_upper))
        if best_ratio >= 0.45:
            return 40.0 + best_ratio * 25.0
        if not q_upper.isdigit() and overlap > 0 and len(q_upper) <= 4:
            return 35.0 + (overlap / max(len(q_upper), 1)) * 18.0
        return 0.0

    def search(
        self,
        query: str,
        *,
        limit: int = 8,
        allow_network: bool = True,
    ) -> List[TwStockEntry]:
        """Search Taiwan stocks by code or Chinese name with fuzzy matching and fallback picks."""
        q = _normalize_query(query)
        eff_limit = max(1, min(20, int(limit)))
        entries = self.get_entries(allow_network=allow_network)
        if not q:
            return self._fallback_suggestions(entries, eff_limit)

        q_upper = q.upper()
        scored: List[Tuple[float, int, str, TwStockEntry]] = []
        for entry in entries:
            score = self._score_entry(q_upper, entry)
            if score > 0:
                market_rank = 0 if entry.market == "twse" else 1
                scored.append((score, -market_rank, entry.bare_code, entry))

        scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
        if scored:
            return [item[3] for item in scored[:eff_limit]]
        return self._fallback_suggestions(entries, eff_limit)

    def resolve_or_suggest(
        self,
        raw_query: str,
        *,
        market_hint: str = "AUTO",
        limit: int = 8,
        allow_network: bool = True,
    ) -> Dict[str, Any]:
        """Resolve a user stock input to canonical TW symbol(s) or return ranked suggestions.

        Returns a dict with:
          - ``status``: ``"resolved"`` | ``"probe"`` | ``"ambiguous"`` | ``"not_found"``
          - ``candidates``: list of canonical symbols to fetch (non-empty for resolved/probe)
          - ``entry``: matched ``TwStockEntry`` or ``None``
          - ``suggestions``: list of suggestion dicts (non-empty for ambiguous/not_found)
        """
        q = _normalize_query(raw_query)
        if not q:
            raise ValueError("Taiwan stock code or name is required")
        if _is_non_tw_symbol(q):
            raise ValueError(f"Unsupported non-Taiwan stock symbol: {raw_query!r}")

        q_upper = q.upper()
        hint = str(market_hint or "AUTO").strip().upper().lstrip(".")
        if hint not in ("AUTO", "TW", "TWO"):
            hint = "AUTO"

        # Case A: explicit .TW / .TWO suffix
        if q_upper.endswith(".TW") or q_upper.endswith(".TWO"):
            canonical = normalize_tw_symbol(q_upper)
            entry_name = self.lookup_name(canonical, allow_network=False)
            entry = (
                TwStockEntry(
                    code=canonical,
                    bare_code=canonical.rsplit(".", 1)[0],
                    name=entry_name,
                    market="tpex" if canonical.endswith(".TWO") else "twse",
                )
                if entry_name
                else None
            )
            return {"status": "resolved", "candidates": [canonical], "entry": entry, "suggestions": []}

        entries = self.get_entries(allow_network=allow_network)

        # Case B: bare numeric/alphanumeric TW code (e.g. 2002, 5347, 0050, 00679B)
        if _BARE_TW_CODE_RE.fullmatch(q_upper):
            exact_matches = [e for e in entries if e.bare_code == q_upper]
            if exact_matches:
                if hint in ("TW", "TWO"):
                    target_market = "tpex" if hint == "TWO" else "twse"
                    filtered = [e for e in exact_matches if e.market == target_market]
                    if filtered:
                        return {
                            "status": "resolved",
                            "candidates": [filtered[0].code],
                            "entry": filtered[0],
                            "suggestions": [],
                        }
                if len(exact_matches) == 1:
                    return {
                        "status": "resolved",
                        "candidates": [exact_matches[0].code],
                        "entry": exact_matches[0],
                        "suggestions": [],
                    }
                # Multiple markets for same bare code -> prefer TWSE first, allow fallback
                ordered = sorted(exact_matches, key=lambda e: 0 if e.market == "twse" else 1)
                return {
                    "status": "resolved",
                    "candidates": [e.code for e in ordered],
                    "entry": ordered[0],
                    "suggestions": [],
                }

            # Unknown bare code: probe .TW then .TWO in AUTO mode
            if hint == "AUTO":
                return {
                    "status": "probe",
                    "candidates": [f"{q_upper}.TW", f"{q_upper}.TWO"],
                    "entry": None,
                    "suggestions": [],
                }
            return {
                "status": "probe",
                "candidates": [f"{q_upper}.{hint}"],
                "entry": None,
                "suggestions": [],
            }

        # Case C: Chinese stock name or keyword
        exact_name_matches = [e for e in entries if e.name.upper() == q_upper]
        if hint in ("TW", "TWO"):
            target_market = "tpex" if hint == "TWO" else "twse"
            hinted_matches = [e for e in exact_name_matches if e.market == target_market]
            if hinted_matches:
                exact_name_matches = hinted_matches

        if len(exact_name_matches) == 1:
            return {
                "status": "resolved",
                "candidates": [exact_name_matches[0].code],
                "entry": exact_name_matches[0],
                "suggestions": [],
            }
        if len(exact_name_matches) > 1:
            return {
                "status": "ambiguous",
                "candidates": [],
                "entry": None,
                "suggestions": [e.to_dict() for e in exact_name_matches[:limit]],
            }

        # Prefix / substring match -> ambiguous suggestions
        scored: List[Tuple[float, int, str, TwStockEntry]] = []
        for entry in entries:
            score = self._score_entry(q_upper, entry)
            if score >= 70.0:
                market_rank = 0 if entry.market == "twse" else 1
                scored.append((score, -market_rank, entry.bare_code, entry))
        if scored:
            scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
            return {
                "status": "ambiguous",
                "candidates": [],
                "entry": None,
                "suggestions": [item[3].to_dict() for item in scored[:limit]],
            }

        # Fuzzy / fallback suggestions
        suggestions = self.search(q, limit=limit, allow_network=False)
        return {
            "status": "not_found",
            "candidates": [],
            "entry": None,
            "suggestions": [e.to_dict() for e in suggestions],
        }
