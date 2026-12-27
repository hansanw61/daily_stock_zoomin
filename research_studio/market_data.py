# -*- coding: utf-8 -*-
"""Market data adapter reusing data_provider and TwInstitutionalFetcher."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from research_studio.config import StudioSettings, Target

logger = logging.getLogger(__name__)


@dataclass
class MarketData:
    """Normalized market data payload for charts and prompt grounding."""

    kline_payload: Dict[str, Any] = field(default_factory=dict)
    summary: Dict[str, Any] = field(default_factory=dict)
    institutional: List[Dict[str, Any]] = field(default_factory=list)
    source: str = ""
    errors: List[str] = field(default_factory=list)


def _round_or_none(value: Any, ndigits: int = 2) -> Optional[float]:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return round(num, ndigits)


def _format_date(value: Any) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    return text[:10] if len(text) >= 10 else text


def _normalize_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out.columns = [str(c).strip().lower() for c in out.columns]
    if "date" not in out.columns:
        out = out.reset_index()
        out.columns = [str(c).strip().lower() for c in out.columns]
        if "date" not in out.columns and "index" in out.columns:
            out = out.rename(columns={"index": "date"})
    out["date"] = out["date"].map(_format_date)
    for col in ("open", "high", "low", "close", "volume"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
        else:
            out[col] = float("nan")
    out = out.dropna(subset=["open", "high", "low", "close"])
    out = out.sort_values("date").reset_index(drop=True)
    return out


def fetch_kline(target: Target, days: int = 120) -> Tuple[pd.DataFrame, str]:
    """Fetch daily OHLCV DataFrame for a market index or stock target."""
    if target.type == "market":
        import yfinance as yf

        period_days = max(int(days) * 2, 30)
        ticker = yf.Ticker(target.symbol)
        raw = ticker.history(period=f"{period_days}d", auto_adjust=False)
        if raw is None or raw.empty:
            raise RuntimeError(f"yfinance returned empty history for {target.symbol}")
        df = _normalize_frame(raw)
        return df.tail(days).reset_index(drop=True), "yfinance"

    from data_provider import DataFetcherManager

    manager = DataFetcherManager()
    raw, source = manager.get_daily_data(target.symbol, days=days)
    if raw is None or raw.empty:
        raise RuntimeError(f"DataFetcherManager returned empty data for {target.symbol}")
    df = _normalize_frame(raw)
    return df.tail(days).reset_index(drop=True), str(source or "data_provider")


def build_kline_payload(df: pd.DataFrame) -> Dict[str, Any]:
    """Build ECharts-compatible candlestick, volume, and moving-average payload."""
    if df is None or df.empty:
        return {"dates": [], "ohlc": [], "volume": [], "ma5": [], "ma20": [], "ma60": []}

    work = _normalize_frame(df)
    close_series = work["close"]
    ma5 = close_series.rolling(5).mean()
    ma20 = close_series.rolling(20).mean()
    ma60 = close_series.rolling(60).mean()

    dates = work["date"].tolist()
    # ECharts candlestick expects [open, close, low, high].
    ohlc = [
        [
            _round_or_none(o, 2),
            _round_or_none(c, 2),
            _round_or_none(low, 2),
            _round_or_none(h, 2),
        ]
        for o, c, low, h in zip(work["open"], work["close"], work["low"], work["high"])
    ]
    volume = [
        _round_or_none(v, 0) if _round_or_none(v, 0) is not None else 0
        for v in work["volume"]
    ]

    return {
        "dates": dates,
        "ohlc": ohlc,
        "volume": volume,
        "ma5": [_round_or_none(v, 2) for v in ma5],
        "ma20": [_round_or_none(v, 2) for v in ma20],
        "ma60": [_round_or_none(v, 2) for v in ma60],
    }


def summarize_kline(df: pd.DataFrame) -> Dict[str, Any]:
    """Compute concise factual metrics from OHLCV history for prompt grounding."""
    if df is None or df.empty:
        return {}

    work = _normalize_frame(df)
    if work.empty:
        return {}

    closes = work["close"]
    volumes = work["volume"].fillna(0)
    last = work.iloc[-1]
    latest_close = float(last["close"])

    day_chg_pct: Optional[float] = None
    if len(work) >= 2:
        prev_close = float(work.iloc[-2]["close"])
        if prev_close:
            day_chg_pct = round((latest_close - prev_close) / prev_close * 100.0, 2)

    chg_20d_pct: Optional[float] = None
    if len(work) >= 21:
        base_20 = float(work.iloc[-21]["close"])
        if base_20:
            chg_20d_pct = round((latest_close - base_20) / base_20 * 100.0, 2)

    vol_ratio_5_20: Optional[float] = None
    if len(volumes) >= 20:
        avg5 = float(volumes.tail(5).mean())
        avg20 = float(volumes.tail(20).mean())
        if avg20 > 0:
            vol_ratio_5_20 = round(avg5 / avg20, 2)

    return {
        "as_of_date": last["date"],
        "bars": len(work),
        "period_start": work.iloc[0]["date"],
        "period_end": last["date"],
        "latest_open": _round_or_none(last["open"], 2),
        "latest_high": _round_or_none(last["high"], 2),
        "latest_low": _round_or_none(last["low"], 2),
        "latest_close": _round_or_none(latest_close, 2),
        "latest_volume": _round_or_none(last["volume"], 0),
        "day_chg_pct": day_chg_pct,
        "chg_20d_pct": chg_20d_pct,
        "ma5": _round_or_none(closes.rolling(5).mean().iloc[-1], 2),
        "ma20": _round_or_none(closes.rolling(20).mean().iloc[-1], 2),
        "ma60": _round_or_none(closes.rolling(60).mean().iloc[-1], 2),
        "period_high": _round_or_none(work["high"].max(), 2),
        "period_low": _round_or_none(work["low"].min(), 2),
        "vol_ratio_5_20": vol_ratio_5_20,
    }


def _is_tw_stock_symbol(symbol: str) -> bool:
    upper = str(symbol or "").strip().upper()
    return upper.endswith(".TW") or upper.endswith(".TWO")


def _shares_to_lots(value: Any) -> int:
    try:
        return int(round(float(value) / 1000.0))
    except (TypeError, ValueError):
        return 0


def fetch_institutional_series(
    symbol: str,
    dates: Sequence[str],
    fetcher: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Fetch Taiwan 三大法人 daily net buy/sell series in lots (張)."""
    if not _is_tw_stock_symbol(symbol):
        return []
    if not dates:
        return []

    if fetcher is None:
        from data_provider.tw_institutional_fetcher import TwInstitutionalFetcher

        fetcher = TwInstitutionalFetcher()

    series: List[Dict[str, Any]] = []
    for raw_date in dates:
        norm = str(raw_date).replace("-", "").replace("/", "").strip()
        if not (len(norm) == 8 and norm.isdigit()):
            continue
        record = fetcher.get_institutional_net(symbol, date=norm)
        if not record:
            continue
        rec_date = str(record.get("date") or norm).strip()
        display_date = (
            f"{rec_date[:4]}-{rec_date[4:6]}-{rec_date[6:8]}"
            if len(rec_date) == 8 and rec_date.isdigit()
            else str(raw_date)
        )
        foreign = _shares_to_lots(record.get("foreign_net", 0))
        trust = _shares_to_lots(record.get("trust_net", 0))
        dealer = _shares_to_lots(record.get("dealer_net", 0))
        total_raw = record.get("total_net")
        total = _shares_to_lots(total_raw) if total_raw is not None else (foreign + trust + dealer)
        series.append(
            {
                "date": display_date,
                "foreign": foreign,
                "trust": trust,
                "dealer": dealer,
                "total": total,
            }
        )
    return series


def collect_market_data(target: Target, settings: StudioSettings) -> MarketData:
    """Collect OHLCV, summary metrics, and optional Taiwan institutional flows (fail-open)."""
    result = MarketData()
    dates: List[str] = []

    try:
        df, source = fetch_kline(target, days=settings.kline_days)
        result.kline_payload = build_kline_payload(df)
        result.summary = summarize_kline(df)
        result.source = source
        dates = list(result.kline_payload.get("dates") or [])
    except Exception as exc:  # noqa: BLE001 - fail-open so report can still be generated
        logger.warning("Failed to fetch kline for %s (%s): %s", target.id, target.symbol, exc)
        result.errors.append(f"Kline fetch failed for {target.symbol}: {exc}")

    if target.fetch_institutional and target.type == "stock" and _is_tw_stock_symbol(target.symbol):
        try:
            inst_dates = dates[-settings.institutional_days :] if settings.institutional_days > 0 else []
            result.institutional = fetch_institutional_series(target.symbol, inst_dates)
            if not result.institutional:
                logger.info("No institutional data returned for %s", target.symbol)
        except Exception as exc:  # noqa: BLE001 - fail-open
            logger.warning("Failed to fetch institutional data for %s: %s", target.symbol, exc)
            result.errors.append(f"Institutional fetch failed for {target.symbol}: {exc}")

    return result
