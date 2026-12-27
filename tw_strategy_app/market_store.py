# -*- coding: utf-8 -*-
"""Shared Taiwan market-data store with configurable Yahoo Finance / Yuanta Spark provider."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging
import math
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

from data_provider.base import STANDARD_COLUMNS
from data_provider.realtime_types import UnifiedRealtimeQuote
from src.services.market_symbol_utils import is_suffix_market_symbol
from tw_strategy_app.config import TwStrategySettings, normalize_provider
from tw_strategy_app.shared_cache import (
    TwSharedCache,
    latest_expected_tw_trade_date,
    now_taipei,
)

logger = logging.getLogger(__name__)

_BARE_TW_CODE_RE = re.compile(r"^[0-9]{4,5}[A-Za-z]?$")
_YUANTA_KLINE_MIN_INTERVAL_SEC = 1.1
_YUANTA_QUOTE_MIN_INTERVAL_SEC = 0.4
_DELTA_MAX_GAP_DAYS = 25
_YUANTA_SOURCE_NAME = "YuantaSparkFetcher"
_YFINANCE_SOURCE_NAME = "YfinanceFetcher"
_PROVIDER_TO_SOURCE = {
    "yuanta": _YUANTA_SOURCE_NAME,
    "yfinance": _YFINANCE_SOURCE_NAME,
}


def normalize_tw_symbol(raw_code: str, market_hint: str = "TW") -> str:
    """Normalize a Taiwan stock input to canonical ``CODE.TW`` or ``CODE.TWO``."""
    text = str(raw_code or "").strip().upper()
    if not text:
        raise ValueError("Taiwan stock code is required")
    if text.endswith(".TW") or text.endswith(".TWO"):
        if not is_suffix_market_symbol(text, "tw"):
            raise ValueError(f"Unsupported Taiwan stock symbol: {raw_code!r}")
        return text
    if "." in text:
        raise ValueError(f"Only Taiwan .TW / .TWO symbols are supported: {raw_code!r}")
    if not _BARE_TW_CODE_RE.fullmatch(text):
        raise ValueError(
            f"Invalid Taiwan stock code: {raw_code!r}. Expected format like 2317.TW, 6505.TWO, or 2317."
        )
    hint = str(market_hint or "TW").strip().upper().lstrip(".")
    suffix = "TWO" if hint == "TWO" else "TW"
    candidate = f"{text}.{suffix}"
    if not is_suffix_market_symbol(candidate, "tw"):
        raise ValueError(f"Invalid Taiwan stock symbol: {candidate!r}")
    return candidate


def _coerce_bar_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        token = value.strip().replace("/", "-")[:10]
        try:
            return date.fromisoformat(token)
        except ValueError:
            return None
    if hasattr(value, "date"):
        try:
            d = value.date()
            return d if isinstance(d, date) else None
        except Exception:
            return None
    return None


def _finite_float_or_none(value: Any, decimals: int = 4) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return round(num, decimals)


def _normalize_ohlcv_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=STANDARD_COLUMNS)
    work = df.copy()
    work.columns = [str(c).strip().lower() for c in work.columns]
    if "date" not in work.columns:
        work = work.reset_index()
        work.columns = [str(c).strip().lower() for c in work.columns]
        if "date" not in work.columns and "index" in work.columns:
            work = work.rename(columns={"index": "date"})
    if "date" not in work.columns or "close" not in work.columns:
        return pd.DataFrame(columns=STANDARD_COLUMNS)

    work["date"] = pd.to_datetime(work["date"], errors="coerce")
    work = work.dropna(subset=["date"])
    for col in ("open", "high", "low", "close", "volume", "amount", "pct_chg"):
        if col in work.columns:
            work[col] = pd.to_numeric(work[col], errors="coerce")
        else:
            work[col] = float("nan")
    work = work.dropna(subset=["close"])
    work = work[work["close"] > 0]
    work = work.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
    if work.empty:
        return pd.DataFrame(columns=STANDARD_COLUMNS)

    for col in ("open", "high", "low"):
        work[col] = work[col].where(work[col] > 0, work["close"]).fillna(work["close"])
    work["volume"] = work["volume"].fillna(0.0)
    computed_amt = work["volume"] * work["close"]
    work["amount"] = work["amount"].where(work["amount"] > 0, computed_amt).fillna(computed_amt)
    work["pct_chg"] = (work["close"].pct_change() * 100.0).fillna(0.0).round(2)
    work["date"] = work["date"].dt.strftime("%Y-%m-%d")
    return work[STANDARD_COLUMNS].copy()


def _attach_db_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Attach ma5/ma10/ma20/volume_ratio before persisting to shared stock_daily table."""
    work = _normalize_ohlcv_df(df)
    if work.empty:
        return work
    closes = work["close"]
    vols = work["volume"]
    work["ma5"] = closes.rolling(5, min_periods=1).mean().round(4)
    work["ma10"] = closes.rolling(10, min_periods=1).mean().round(4)
    work["ma20"] = closes.rolling(20, min_periods=1).mean().round(4)
    vol_ma5 = vols.rolling(5, min_periods=1).mean().shift(1)
    ratio = vols / vol_ma5.replace(0, float("nan"))
    work["volume_ratio"] = ratio.replace([float("inf"), float("-inf")], float("nan")).fillna(0.0).round(2)
    return work


def _quote_obj_to_dict(code: str, provider: str, quote: UnifiedRealtimeQuote) -> Dict[str, Any]:
    return {
        "code": code,
        "name": str(getattr(quote, "name", "") or "").strip(),
        "provider": provider,
        "source": str(getattr(getattr(quote, "source", None), "value", getattr(quote, "source", provider))),
        "market": "tw",
        "currency": "TWD",
        "price": _finite_float_or_none(getattr(quote, "price", None), 4),
        "open": _finite_float_or_none(getattr(quote, "open_price", None), 4),
        "high": _finite_float_or_none(getattr(quote, "high", None), 4),
        "low": _finite_float_or_none(getattr(quote, "low", None), 4),
        "pre_close": _finite_float_or_none(getattr(quote, "pre_close", None), 4),
        "change_amount": _finite_float_or_none(getattr(quote, "change_amount", None), 4),
        "change_pct": _finite_float_or_none(getattr(quote, "change_pct", None), 2),
        "volume": _finite_float_or_none(getattr(quote, "volume", None), 0),
        "amount": _finite_float_or_none(getattr(quote, "amount", None), 2),
        "amplitude": _finite_float_or_none(getattr(quote, "amplitude", None), 2),
        "volume_ratio": _finite_float_or_none(getattr(quote, "volume_ratio", None), 2),
    }


def _synthesize_quote_from_df(code: str, provider: str, df: pd.DataFrame, stock_name: str = "") -> Dict[str, Any]:
    last = df.iloc[-1]
    prev_close = float(df.iloc[-2]["close"]) if len(df) >= 2 else float(last["open"])
    price = float(last["close"])
    change_amount = round(price - prev_close, 4) if prev_close > 0 else None
    change_pct = round((change_amount / prev_close) * 100.0, 2) if (change_amount is not None and prev_close > 0) else None
    high = float(last["high"])
    low = float(last["low"])
    amplitude = round(((high - low) / prev_close) * 100.0, 2) if prev_close > 0 else None
    return {
        "code": code,
        "name": stock_name,
        "provider": provider,
        "source": f"kline_close:{provider}",
        "market": "tw",
        "currency": "TWD",
        "price": _finite_float_or_none(price, 4),
        "open": _finite_float_or_none(last["open"], 4),
        "high": _finite_float_or_none(high, 4),
        "low": _finite_float_or_none(low, 4),
        "pre_close": _finite_float_or_none(prev_close, 4),
        "change_amount": change_amount,
        "change_pct": change_pct,
        "volume": _finite_float_or_none(last["volume"], 0),
        "amount": _finite_float_or_none(last["amount"], 2),
        "amplitude": amplitude,
        "volume_ratio": None,
        "trade_date": str(last["date"])[:10],
    }


def _normalize_institutional_record(code: str, raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    raw_date = str(raw.get("date") or "").strip().replace("/", "-")
    if len(raw_date) == 8 and raw_date.isdigit():
        iso_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
    elif len(raw_date) >= 10:
        iso_date = raw_date[:10]
    else:
        return None
    try:
        date.fromisoformat(iso_date)
    except ValueError:
        return None

    def _int_or_none(v: Any) -> Optional[int]:
        if v is None or isinstance(v, bool):
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    foreign_net = _int_or_none(raw.get("foreign_net", raw.get("foreign")))
    trust_net = _int_or_none(raw.get("trust_net", raw.get("trust")))
    dealer_net = _int_or_none(raw.get("dealer_net", raw.get("dealer")))
    total_net = _int_or_none(raw.get("total_net", raw.get("total")))
    if total_net is None and any(v is not None for v in (foreign_net, trust_net, dealer_net)):
        total_net = sum(v or 0 for v in (foreign_net, trust_net, dealer_net))

    return {
        "code": code,
        "date": iso_date,
        "market": str(raw.get("market") or ("tpex" if code.endswith(".TWO") else "twse")),
        "foreign_net": foreign_net,
        "trust_net": trust_net,
        "dealer_net": dealer_net,
        "total_net": total_net,
        "foreign_lots": round(foreign_net / 1000.0, 1) if foreign_net is not None else None,
        "trust_lots": round(trust_net / 1000.0, 1) if trust_net is not None else None,
        "dealer_lots": round(dealer_net / 1000.0, 1) if dealer_net is not None else None,
        "total_lots": round(total_net / 1000.0, 1) if total_net is not None else None,
    }


def _sanitize_error(exc: Exception) -> str:
    msg = str(exc or exc.__class__.__name__).strip()
    return msg[:400]


@dataclass
class TwMarketBundle:
    """Standardized shared market-data bundle for strategy analysis and reuse."""

    code: str
    stock_name: str
    provider_requested: str
    provider_used: str
    kline_source: str
    quote_source: str
    df: pd.DataFrame
    quote: Optional[Dict[str, Any]] = None
    institutional: List[Dict[str, Any]] = field(default_factory=list)
    institutional_source: str = "disabled"
    cache_hits: Dict[str, bool] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def to_shared_payload(self) -> Dict[str, Any]:
        """Serialize bundle for /api/shared-data/{code}."""
        records = self.df.to_dict(orient="records") if self.df is not None and not self.df.empty else []
        return {
            "code": self.code,
            "stock_name": self.stock_name,
            "provider_requested": self.provider_requested,
            "provider_used": self.provider_used,
            "kline_source": self.kline_source,
            "quote_source": self.quote_source,
            "institutional_source": self.institutional_source,
            "cache_hits": dict(self.cache_hits),
            "warnings": list(self.warnings),
            "quote": self.quote,
            "institutional": list(self.institutional),
            "bars": records,
            "bar_count": len(records),
        }


class SharedTwMarketDataStore:
    """DB-first, delta-fetching Taiwan market store shared across local tools.

    Direct provider instantiation ensures `provider="yfinance"` works cleanly
    even when the main repository `.env` sets `YT_DISABLE_TW_YFINANCE=true`, and
    `provider="yuanta"` stays strictly read-only with optional fallback.
    """

    def __init__(
        self,
        settings: TwStrategySettings,
        *,
        db: Any = None,
        shared_cache: Optional[TwSharedCache] = None,
        yfinance_fetcher: Any = None,
        yuanta_fetcher: Any = None,
        institutional_fetcher: Any = None,
        clock: Callable[[], float] = time.monotonic,
        now_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._shared_cache = shared_cache if shared_cache is not None else TwSharedCache()
        self._yfinance_fetcher = yfinance_fetcher
        self._yuanta_fetcher = yuanta_fetcher
        self._institutional_fetcher = institutional_fetcher
        self._clock = clock
        self._now_fn = now_fn or now_taipei

        self._init_lock = threading.Lock()
        self._flight_locks_guard = threading.Lock()
        self._flight_locks: Dict[Tuple[str, str], threading.Lock] = {}
        self._yuanta_kline_lock = threading.Lock()
        self._yuanta_kline_last_at = 0.0
        self._yuanta_quote_lock = threading.Lock()
        self._yuanta_quote_last_at = 0.0
        self._kline_checked_lock = threading.Lock()
        # Maps (code, provider, expected_date) -> (checked_monotonic, latest_bar_date)
        # Prevents repeatedly probing upstream on market holidays when no newer bar exists.
        self._kline_checked_at: Dict[Tuple[str, str, str], Tuple[float, Optional[date]]] = {}

    def _get_db(self) -> Any:
        if self._db is None:
            with self._init_lock:
                if self._db is None:
                    from src.storage import get_db

                    self._db = get_db()
        return self._db

    def _get_fetcher(self, provider: str) -> Any:
        if provider == "yuanta":
            if self._yuanta_fetcher is None:
                with self._init_lock:
                    if self._yuanta_fetcher is None:
                        from data_provider.yuanta_spark_fetcher import YuantaSparkFetcher

                        self._yuanta_fetcher = YuantaSparkFetcher()
            return self._yuanta_fetcher

        if self._yfinance_fetcher is None:
            with self._init_lock:
                if self._yfinance_fetcher is None:
                    from data_provider.yfinance_fetcher import YfinanceFetcher

                    self._yfinance_fetcher = YfinanceFetcher()
        return self._yfinance_fetcher

    def _get_institutional_fetcher(self) -> Any:
        if self._institutional_fetcher is None:
            with self._init_lock:
                if self._institutional_fetcher is None:
                    from data_provider.tw_institutional_fetcher import TwInstitutionalFetcher

                    self._institutional_fetcher = TwInstitutionalFetcher()
        return self._institutional_fetcher

    def _get_flight_lock(self, code: str, provider: str) -> threading.Lock:
        key = (code, provider)
        with self._flight_locks_guard:
            lock = self._flight_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._flight_locks[key] = lock
            return lock

    def _throttle_yuanta_kline(self) -> None:
        with self._yuanta_kline_lock:
            elapsed = self._clock() - self._yuanta_kline_last_at
            wait_sec = _YUANTA_KLINE_MIN_INTERVAL_SEC - elapsed
            if self._yuanta_kline_last_at > 0 and wait_sec > 0:
                time.sleep(wait_sec)
            self._yuanta_kline_last_at = self._clock()

    def _throttle_yuanta_quote(self) -> None:
        with self._yuanta_quote_lock:
            elapsed = self._clock() - self._yuanta_quote_last_at
            wait_sec = _YUANTA_QUOTE_MIN_INTERVAL_SEC - elapsed
            if self._yuanta_quote_last_at > 0 and wait_sec > 0:
                time.sleep(wait_sec)
            self._yuanta_quote_last_at = self._clock()

    def _load_db_bars(
        self,
        code: str,
        start_date: date,
        end_date: date,
        provider: str,
    ) -> Tuple[pd.DataFrame, Optional[date], str]:
        db = self._get_db()
        bars = list(db.get_data_range(code, start_date, end_date) or [])
        if not bars:
            return pd.DataFrame(columns=STANDARD_COLUMNS), None, ""

        if provider == "yuanta":
            accepted = [b for b in bars if getattr(b, "data_source", None) == _YUANTA_SOURCE_NAME]
        else:
            accepted = [
                b
                for b in bars
                if getattr(b, "data_source", None) in (_YUANTA_SOURCE_NAME, _YFINANCE_SOURCE_NAME)
            ]

        if not accepted:
            return pd.DataFrame(columns=STANDARD_COLUMNS), None, ""

        rows = [b.to_dict() if hasattr(b, "to_dict") else dict(b) for b in accepted]
        df = _normalize_ohlcv_df(pd.DataFrame(rows))
        if df.empty:
            return df, None, ""
        latest_date = _coerce_bar_date(df.iloc[-1]["date"])
        sources = Counter(str(getattr(b, "data_source", "") or "unknown") for b in accepted)
        dominant_source = sources.most_common(1)[0][0]
        return df, latest_date, dominant_source

    def _fetch_kline_from_provider(
        self,
        code: str,
        provider: str,
        start_str: str,
        end_str: str,
    ) -> Tuple[pd.DataFrame, str]:
        fetcher = self._get_fetcher(provider)
        if provider == "yuanta":
            self._throttle_yuanta_kline()
        raw_df = fetcher.get_daily_data(code, start_date=start_str, end_date=end_str)
        norm_df = _normalize_ohlcv_df(raw_df)
        if norm_df.empty:
            raise RuntimeError(f"{provider} returned empty K-line data for {code}")
        return norm_df, _PROVIDER_TO_SOURCE[provider]

    def _load_or_fetch_kline(
        self,
        code: str,
        provider: str,
        days: int,
        *,
        force_refresh: bool,
        cache_only: bool,
        warnings: List[str],
    ) -> Tuple[pd.DataFrame, str, str, bool]:
        now_tpe = self._now_fn()
        expected_date = latest_expected_tw_trade_date(now_tpe)
        start_date = expected_date - timedelta(days=int(days * 1.9) + 20)

        with self._get_flight_lock(code, provider):
            cached_df, latest_bar_date, dominant_source = self._load_db_bars(
                code, start_date, expected_date, provider
            )

            if (
                not force_refresh
                and not cached_df.empty
                and len(cached_df) >= days
                and latest_bar_date is not None
                and latest_bar_date >= expected_date
            ):
                return (
                    cached_df.tail(days).reset_index(drop=True),
                    provider,
                    f"db_cache:{dominant_source}",
                    True,
                )

            check_key = (code, provider, expected_date.isoformat())
            if not force_refresh and not cached_df.empty and len(cached_df) >= days:
                with self._kline_checked_lock:
                    prev_check = self._kline_checked_at.get(check_key)
                if (
                    prev_check is not None
                    and (self._clock() - prev_check[0]) < 600.0
                    and prev_check[1] == latest_bar_date
                ):
                    return (
                        cached_df.tail(days).reset_index(drop=True),
                        provider,
                        f"db_cache:{dominant_source}",
                        True,
                    )

            if cache_only:
                if cached_df.empty:
                    raise RuntimeError(f"No cached {provider} K-line data found for {code}")
                if latest_bar_date is None or latest_bar_date < expected_date:
                    warnings.append(
                        f"目前顯示本地快取資料（最新日期：{latest_bar_date.isoformat() if latest_bar_date else '未知'}）。"
                    )
                return (
                    cached_df.tail(days).reset_index(drop=True),
                    provider,
                    f"db_cache:{dominant_source}",
                    True,
                )

            use_delta = (
                not force_refresh
                and not cached_df.empty
                and len(cached_df) >= days
                and latest_bar_date is not None
                and latest_bar_date < expected_date
                and (expected_date - latest_bar_date).days <= _DELTA_MAX_GAP_DAYS
            )
            fetch_start = (
                (latest_bar_date - timedelta(days=3)).isoformat()
                if use_delta
                else start_date.isoformat()
            )
            fetch_end = expected_date.isoformat()

            provider_used = provider
            try:
                fetched_df, data_source = self._fetch_kline_from_provider(
                    code, provider, fetch_start, fetch_end
                )
            except Exception as exc:
                safe_err = _sanitize_error(exc)
                if provider == "yuanta" and self._settings.fallback_to_yfinance:
                    logger.warning(
                        "[tw-store] Yuanta K-line fetch failed for %s (%s); falling back to yfinance",
                        code,
                        safe_err,
                    )
                    warnings.append(f"元大行情取得失敗（{safe_err}），已依設定改用 Yahoo Finance 備援。")
                    provider_used = "yfinance"
                    cached_fb_df, fb_latest, _ = self._load_db_bars(
                        code, start_date, expected_date, "yfinance"
                    )
                    fb_start = (
                        (fb_latest - timedelta(days=3)).isoformat()
                        if (
                            not force_refresh
                            and not cached_fb_df.empty
                            and len(cached_fb_df) >= days
                            and fb_latest is not None
                            and (expected_date - fb_latest).days <= _DELTA_MAX_GAP_DAYS
                        )
                        else start_date.isoformat()
                    )
                    fetched_df, data_source = self._fetch_kline_from_provider(
                        code, "yfinance", fb_start, fetch_end
                    )
                    cached_df = cached_fb_df
                    use_delta = fb_start != start_date.isoformat()
                else:
                    raise RuntimeError(f"Failed to fetch {provider} K-line for {code}: {safe_err}") from exc

            if use_delta and not cached_df.empty:
                merged_df = _normalize_ohlcv_df(pd.concat([cached_df, fetched_df], ignore_index=True))
                source_label = f"delta:{data_source}"
            else:
                merged_df = fetched_df
                source_label = data_source

            # Persist normalized daily bars into shared stock_daily table.
            try:
                to_save = _attach_db_indicators(fetched_df if use_delta else merged_df)
                if not to_save.empty:
                    self._get_db().save_daily_data(to_save, code, data_source=data_source)
            except Exception as exc:
                logger.warning("[tw-store] Failed to persist daily bars for %s: %s", code, exc)
                warnings.append("日 K 資料寫入共用快取資料庫失敗，本次結果僅保留於記憶體。")

            final_latest = _coerce_bar_date(merged_df.iloc[-1]["date"]) if not merged_df.empty else None
            with self._kline_checked_lock:
                self._kline_checked_at[check_key] = (self._clock(), final_latest)

            return merged_df.tail(days).reset_index(drop=True), provider_used, source_label, False

    def _load_or_fetch_quote(
        self,
        code: str,
        provider_used: str,
        df: pd.DataFrame,
        *,
        force_refresh: bool,
        cache_only: bool,
        warnings: List[str],
    ) -> Tuple[Optional[Dict[str, Any]], str, bool]:
        now_tpe = self._now_fn()
        if not force_refresh:
            cached = self._shared_cache.get_quote(
                code,
                provider_used,
                ttl_seconds=self._settings.quote_cache_ttl_seconds,
                allow_any_provider=(provider_used == "yfinance"),
                now_tpe=now_tpe,
            )
            if cached is not None:
                return cached, f"shared_cache:{cached.get('provider', provider_used)}", True

        if cache_only:
            last_known = self._shared_cache.get_last_known_quote(
                code,
                provider="yuanta" if provider_used == "yuanta" else None,
            )
            if last_known is not None:
                return last_known, f"shared_cache:{last_known.get('provider', provider_used)}", True
            return _synthesize_quote_from_df(code, provider_used, df), f"kline_close:{provider_used}", True

        try:
            fetcher = self._get_fetcher(provider_used)
            if provider_used == "yuanta":
                self._throttle_yuanta_quote()
            quote_obj = fetcher.get_realtime_quote(code)
            if quote_obj is not None:
                quote_dict = _quote_obj_to_dict(code, provider_used, quote_obj)
                trade_date_str = str(df.iloc[-1]["date"])[:10] if not df.empty else None
                quote_dict["trade_date"] = trade_date_str
                self._shared_cache.save_quote(
                    code,
                    provider_used,
                    quote_dict,
                    trade_date=trade_date_str,
                    now_tpe=now_tpe,
                )
                return quote_dict, _PROVIDER_TO_SOURCE[provider_used], False
        except Exception as exc:
            logger.warning("[tw-store] Realtime quote failed for %s (%s): %s", code, provider_used, exc)
            warnings.append(f"即時報價暫時無法取得（{_sanitize_error(exc)}），改以最新日 K 收盤資訊顯示。")

        fallback_quote = _synthesize_quote_from_df(code, provider_used, df)
        return fallback_quote, f"kline_close:{provider_used}", False

    def _load_or_fetch_institutional(
        self,
        code: str,
        df: pd.DataFrame,
        inst_days: int,
        *,
        force_refresh: bool,
        cache_only: bool,
        warnings: List[str],
    ) -> Tuple[List[Dict[str, Any]], str, bool]:
        if df is None or df.empty:
            return [], "no_dates", False
        target_dates = [str(d)[:10] for d in df["date"].tail(inst_days).tolist()]
        cached_map = (
            {}
            if force_refresh
            else self._shared_cache.get_institutional_range(code, target_dates)
        )
        missing_dates = [d for d in target_dates if d not in cached_map]
        if not missing_dates:
            rows = [cached_map[d] for d in target_dates if d in cached_map]
            return rows, "shared_cache:tw_inst", True
        if cache_only:
            rows = [cached_map[d] for d in target_dates if d in cached_map]
            return rows, "shared_cache:tw_inst", bool(rows)

        fetched_records: List[Dict[str, Any]] = []
        try:
            inst_fetcher = self._get_institutional_fetcher()
            if code.endswith(".TWO"):
                # TPEx OpenAPI serves only the latest trading day.
                raw = inst_fetcher.get_institutional_net(code, date=None)
                if raw:
                    norm = _normalize_institutional_record(code, raw)
                    if norm:
                        fetched_records.append(norm)
            else:
                for iso_date in missing_dates:
                    compact = iso_date.replace("-", "")
                    raw = inst_fetcher.get_institutional_net(code, date=compact)
                    if raw:
                        norm = _normalize_institutional_record(code, raw)
                        if norm:
                            fetched_records.append(norm)
        except Exception as exc:
            logger.info("[tw-store] Institutional fetch failed for %s: %s", code, exc)
            warnings.append("三大法人資料暫時無法取得，本次僅顯示價量與技術指標。")

        if fetched_records:
            try:
                self._shared_cache.save_institutional_records(
                    code, fetched_records, now_tpe=self._now_fn()
                )
            except Exception as exc:
                logger.warning("[tw-store] Failed to save institutional cache for %s: %s", code, exc)
            for rec in fetched_records:
                cached_map[rec["date"]] = rec

        rows = [cached_map[d] for d in sorted(cached_map.keys()) if d in target_dates or code.endswith(".TWO")]
        rows.sort(key=lambda r: r.get("date", ""))
        cache_hit = bool(cached_map) and not fetched_records
        source = "shared_cache:tw_inst" if cache_hit else ("twse_tpex" if fetched_records else "unavailable")
        return rows, source, cache_hit

    def get_market_bundle(
        self,
        raw_code: str,
        *,
        market_hint: str = "TW",
        provider: Optional[str] = None,
        days: Optional[int] = None,
        include_institutional: bool = True,
        institutional_days: Optional[int] = None,
        force_refresh: bool = False,
        cache_only: bool = False,
    ) -> TwMarketBundle:
        """Load a complete Taiwan market data bundle using shared cache + active provider."""
        code = normalize_tw_symbol(raw_code, market_hint=market_hint)
        requested_provider = normalize_provider(provider, default=self._settings.provider)
        effective_days = max(30, min(1000, int(days or self._settings.default_kline_days)))
        effective_inst_days = max(
            1, min(20, int(institutional_days or self._settings.institutional_days))
        )
        warnings: List[str] = []

        df, provider_used, kline_source, kline_hit = self._load_or_fetch_kline(
            code,
            requested_provider,
            effective_days,
            force_refresh=force_refresh,
            cache_only=cache_only,
            warnings=warnings,
        )
        quote, quote_source, quote_hit = self._load_or_fetch_quote(
            code,
            provider_used,
            df,
            force_refresh=force_refresh,
            cache_only=cache_only,
            warnings=warnings,
        )
        stock_name = str((quote or {}).get("name") or "").strip()
        if not stock_name:
            cached_yuanta = self._shared_cache.get_last_known_quote(code, provider="yuanta")
            if cached_yuanta and cached_yuanta.get("name"):
                stock_name = str(cached_yuanta["name"]).strip()
        if not stock_name:
            stock_name = code
        if quote is not None and not quote.get("name"):
            quote["name"] = stock_name

        if include_institutional:
            institutional, inst_source, inst_hit = self._load_or_fetch_institutional(
                code,
                df,
                effective_inst_days,
                force_refresh=force_refresh,
                cache_only=cache_only,
                warnings=warnings,
            )
        else:
            institutional, inst_source, inst_hit = [], "disabled", False

        return TwMarketBundle(
            code=code,
            stock_name=stock_name,
            provider_requested=requested_provider,
            provider_used=provider_used,
            kline_source=kline_source,
            quote_source=quote_source,
            df=df,
            quote=quote,
            institutional=institutional,
            institutional_source=inst_source,
            cache_hits={
                "kline": kline_hit,
                "quote": quote_hit,
                "institutional": inst_hit,
            },
            warnings=warnings,
        )

    def inspect_code_cache_status(self, code: str, provider: Optional[str] = None) -> Dict[str, Any]:
        """Return lightweight local cache status for watchlist sidebar badges."""
        prov = normalize_provider(provider, default=self._settings.provider)
        try:
            canonical = normalize_tw_symbol(code)
        except ValueError:
            return {"code": code, "has_cache": False, "latest_date": None, "bar_count": 0, "source": None}
        end = latest_expected_tw_trade_date(self._now_fn())
        start = end - timedelta(days=365)
        try:
            df, latest_date, source = self._load_db_bars(canonical, start, end, prov)
        except Exception:
            return {"code": canonical, "has_cache": False, "latest_date": None, "bar_count": 0, "source": None}
        quote = self._shared_cache.get_last_known_quote(canonical)
        return {
            "code": canonical,
            "name": str((quote or {}).get("name") or "").strip(),
            "has_cache": not df.empty,
            "latest_date": latest_date.isoformat() if latest_date else None,
            "bar_count": int(len(df)),
            "source": source or None,
        }
