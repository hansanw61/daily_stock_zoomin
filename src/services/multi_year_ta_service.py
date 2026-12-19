# -*- coding: utf-8 -*-
"""
Multi-year stock technical analysis consensus and no-lookahead backtest service.

Reuses local SQLite daily bars (cache-first) and YfinanceFetcher for multi-year
split/dividend-adjusted OHLCV data. All indicators are computed causally (bar t
depends only on bars 0..t) to eliminate lookahead bias in historical backtests.
"""

from __future__ import annotations

from datetime import date, timedelta
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

MIN_REQUIRED_BARS = 60
DEFAULT_BACKTEST_HORIZONS: Tuple[int, ...] = (1, 5, 10, 20)

RATING_ORDER: Tuple[str, ...] = (
    "strong_buy",
    "buy",
    "neutral",
    "sell",
    "strong_sell",
)

RATING_LABELS: Dict[str, str] = {
    "strong_buy": "強烈買進",
    "buy": "買進",
    "neutral": "中立",
    "sell": "賣出",
    "strong_sell": "強烈賣出",
}

DIMENSION_WEIGHTS: Dict[str, float] = {
    "trend": 0.30,
    "momentum": 0.25,
    "volume": 0.20,
    "volatility_risk": 0.15,
    "long_term_position": 0.10,
}

DIMENSION_NAMES: Dict[str, str] = {
    "trend": "多週期趨勢結構",
    "momentum": "動能與擺盪指標",
    "volume": "量能與資金流向",
    "volatility_risk": "波動與防追高風控",
    "long_term_position": "多年期歷史位階",
}

DISCLAIMER_TEXT = (
    "本分析僅為多年期歷史技術指標之統計共識與無前視偏差回測，"
    "不構成任何投資建議或獲利保證；股市投資具有本金虧損風險，請審慎評估。"
)


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return float(max(low, min(high, value)))


def _score_to_rating(score: float) -> str:
    if score >= 80.0:
        return "strong_buy"
    if score >= 60.0:
        return "buy"
    if score >= 40.0:
        return "neutral"
    if score >= 20.0:
        return "sell"
    return "strong_sell"


def _score_to_signal(score: float) -> str:
    if score >= 65.0:
        return "bullish"
    if score <= 35.0:
        return "bearish"
    return "neutral"


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if np.isnan(f) or np.isinf(f):
        return None
    return f


def _round_opt(val: Any, digits: int = 2) -> Optional[float]:
    f = _safe_float(val)
    return round(f, digits) if f is not None else None


def _normalize_ohlcv_df(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Normalize input OHLCV DataFrame to sorted ascending daily bars."""
    if raw_df is None or raw_df.empty:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])

    df = raw_df.copy()
    col_map = {str(c).lower(): c for c in df.columns}

    required = ("date", "open", "high", "low", "close")
    for req in required:
        if req not in col_map:
            if req == "date" and isinstance(df.index, pd.DatetimeIndex):
                df["date"] = df.index
                col_map["date"] = "date"
            else:
                raise ValueError(f"Missing required OHLCV column: {req}")

    out = pd.DataFrame(
        {
            "date": pd.to_datetime(df[col_map["date"]], errors="coerce").dt.normalize(),
            "open": pd.to_numeric(df[col_map["open"]], errors="coerce"),
            "high": pd.to_numeric(df[col_map["high"]], errors="coerce"),
            "low": pd.to_numeric(df[col_map["low"]], errors="coerce"),
            "close": pd.to_numeric(df[col_map["close"]], errors="coerce"),
            "volume": (
                pd.to_numeric(df[col_map["volume"]], errors="coerce").fillna(0.0)
                if "volume" in col_map
                else 0.0
            ),
        }
    )

    out = out.dropna(subset=["date", "open", "high", "low", "close"])
    out = out[out["close"] > 0]
    out = out.sort_values("date").drop_duplicates(subset=["date"], keep="last")
    out = out.reset_index(drop=True)
    return out


def _records_to_df(rows: Sequence[Any]) -> pd.DataFrame:
    records = []
    for row in rows:
        close = _safe_float(getattr(row, "close", None))
        if close is None or close <= 0:
            continue
        open_p = _safe_float(getattr(row, "open", None))
        high_p = _safe_float(getattr(row, "high", None))
        low_p = _safe_float(getattr(row, "low", None))
        vol = _safe_float(getattr(row, "volume", None))
        records.append(
            {
                "date": getattr(row, "date", None),
                "open": open_p if open_p is not None else close,
                "high": high_p if high_p is not None else close,
                "low": low_p if low_p is not None else close,
                "close": close,
                "volume": vol if vol is not None else 0.0,
            }
        )
    return _normalize_ohlcv_df(pd.DataFrame(records))


def load_multi_year_daily_bars(
    stock_code: str,
    years: int = 5,
    *,
    db: Any = None,
    fetcher: Any = None,
) -> Tuple[pd.DataFrame, str]:
    """
    Load N years of daily adjusted OHLCV bars (SQLite cache first, then YfinanceFetcher).

    Returns:
        Tuple of (normalized DataFrame sorted ascending by date, data_source label).
    """
    code = str(stock_code).strip()
    if not code:
        raise ValueError("stock_code must not be empty")
    years = max(1, min(20, int(years)))

    end_date = date.today()
    # Extra 40 calendar days buffer to keep enough trading days for indicators.
    start_date = end_date - timedelta(days=int(years * 365.25) + 40)
    min_cached_rows = max(120, int(years * 200))

    active_db = db
    if active_db is None:
        try:
            from src.storage import get_db

            active_db = get_db()
        except Exception as exc:
            logger.warning("Failed to initialize database for cache lookup: %s", exc)
            active_db = None

    if active_db is not None:
        try:
            cached_rows = active_db.get_data_range(code, start_date, end_date)
            if cached_rows:
                cached_df = _records_to_df(cached_rows)
                if not cached_df.empty:
                    latest_bar_date = cached_df["date"].iloc[-1].date()
                    if (
                        len(cached_df) >= min_cached_rows
                        and (end_date - latest_bar_date).days <= 5
                    ):
                        logger.info(
                            "Loaded %d multi-year daily bars for %s from sqlite_cache",
                            len(cached_df),
                            code,
                        )
                        return cached_df, "sqlite_cache"
        except Exception as exc:
            logger.warning("SQLite cache lookup failed for %s: %s", code, exc)

    active_fetcher = fetcher
    if active_fetcher is None:
        from data_provider.yfinance_fetcher import YfinanceFetcher

        active_fetcher = YfinanceFetcher()

    start_str = start_date.strftime("%Y-%m-%d")
    end_str = end_date.strftime("%Y-%m-%d")
    logger.info(
        "Fetching %d-year daily bars for %s via YfinanceFetcher (%s..%s)",
        years,
        code,
        start_str,
        end_str,
    )
    raw_df = active_fetcher.get_daily_data(code, start_date=start_str, end_date=end_str)
    df = _normalize_ohlcv_df(raw_df)

    if len(df) < MIN_REQUIRED_BARS:
        raise ValueError(
            f"Insufficient historical data for {code}: got {len(df)} bars, "
            f"need at least {MIN_REQUIRED_BARS}"
        )

    if active_db is not None:
        try:
            active_db.save_daily_data(df, code, data_source="YfinanceFetcher")
        except Exception as exc:
            logger.warning("Failed to persist multi-year daily bars for %s: %s", code, exc)

    return df, "YfinanceFetcher"


def _compute_causal_indicators(df: pd.DataFrame, years: int = 5) -> pd.DataFrame:
    """
    Compute all technical indicators causally (bar t uses only bars 0..t).
    """
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    volume = df["volume"].astype(float).clip(lower=0.0)
    prev_close = close.shift(1)

    ind = pd.DataFrame(index=df.index)
    ind["date"] = df["date"]
    ind["close"] = close
    ind["high"] = high
    ind["low"] = low
    ind["volume"] = volume

    # Moving averages
    for w in (5, 10, 20, 60, 120, 240):
        ind[f"ma{w}"] = close.rolling(window=w, min_periods=w).mean()

    ind["ma240_slope20"] = (ind["ma240"] - ind["ma240"].shift(20)) / ind["ma240"].shift(20) * 100.0
    # Causal weekly proxy (5-bar rolling close vs 100-bar rolling close ~20-week MA)
    ind["weekly_close"] = close.rolling(window=5, min_periods=5).mean()
    ind["weekly_ma20"] = close.rolling(window=100, min_periods=60).mean()

    # True Range & ATR(14)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    ind["atr14"] = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    ind["atr_pct"] = ind["atr14"] / close * 100.0

    # ADX(14), +DI, -DI (Wilder smoothing)
    up_move = high - high.shift(1)
    down_move = low.shift(1) - low
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    plus_dm_s = pd.Series(plus_dm, index=df.index).ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    minus_dm_s = pd.Series(minus_dm, index=df.index).ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    atr_safe = ind["atr14"].replace(0.0, np.nan)
    ind["plus_di"] = 100.0 * plus_dm_s / atr_safe
    ind["minus_di"] = 100.0 * minus_dm_s / atr_safe
    di_sum = (ind["plus_di"] + ind["minus_di"]).replace(0.0, np.nan)
    dx = 100.0 * (ind["plus_di"] - ind["minus_di"]).abs() / di_sum
    ind["adx14"] = dx.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()

    # MACD(12,26,9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    ind["macd_dif"] = ema12 - ema26
    ind["macd_dea"] = ind["macd_dif"].ewm(span=9, adjust=False).mean()
    ind["macd_hist"] = ind["macd_dif"] - ind["macd_dea"]
    ind["macd_hist_prev"] = ind["macd_hist"].shift(1)

    # RSI(14) (Wilder smoothing)
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # Handle zero-loss (pure uptrend) and zero-gain (pure downtrend)
    rsi = np.where((avg_loss == 0.0) & (avg_gain > 0.0), 100.0, rsi)
    rsi = np.where((avg_gain == 0.0) & (avg_loss > 0.0), 0.0, rsi)
    rsi = np.where((avg_gain == 0.0) & (avg_loss == 0.0), 50.0, rsi)
    ind["rsi14"] = pd.Series(rsi, index=df.index)

    # KDJ(9,3,3)
    low9 = low.rolling(window=9, min_periods=9).min()
    high9 = high.rolling(window=9, min_periods=9).max()
    rsv = ((close - low9) / (high9 - low9).replace(0.0, np.nan) * 100.0).fillna(50.0)
    ind["kdj_k"] = rsv.ewm(alpha=1.0 / 3.0, adjust=False).mean()
    ind["kdj_d"] = ind["kdj_k"].ewm(alpha=1.0 / 3.0, adjust=False).mean()
    ind["kdj_j"] = 3.0 * ind["kdj_k"] - 2.0 * ind["kdj_d"]

    # Volume & Money Flow
    ind["vol_ma20"] = volume.rolling(window=20, min_periods=5).mean()
    ind["vol_ratio"] = volume / ind["vol_ma20"].replace(0.0, np.nan)
    ind["ret1"] = close.pct_change()

    price_sign = np.sign(delta.fillna(0.0))
    obv = (price_sign * volume).cumsum()
    ind["obv"] = obv
    ind["obv_ma20"] = obv.rolling(window=20, min_periods=10).mean()

    typical_price = (high + low + close) / 3.0
    tp_delta = typical_price.diff()
    raw_mf = typical_price * volume
    pos_mf = pd.Series(np.where(tp_delta > 0, raw_mf, 0.0), index=df.index)
    neg_mf = pd.Series(np.where(tp_delta < 0, raw_mf, 0.0), index=df.index)
    pos_sum = pos_mf.rolling(window=14, min_periods=14).sum()
    neg_sum = neg_mf.rolling(window=14, min_periods=14).sum()
    mfi_ratio = pos_sum / neg_sum.replace(0.0, np.nan)
    mfi = 100.0 - (100.0 / (1.0 + mfi_ratio))
    mfi = np.where((neg_sum == 0.0) & (pos_sum > 0.0), 100.0, mfi)
    mfi = np.where((pos_sum == 0.0) & (neg_sum == 0.0), 50.0, mfi)
    ind["mfi14"] = pd.Series(mfi, index=df.index)

    vwap_num = (typical_price * volume).rolling(window=20, min_periods=10).sum()
    vwap_den = volume.rolling(window=20, min_periods=10).sum().replace(0.0, np.nan)
    ind["vwap20"] = vwap_num / vwap_den

    # Bollinger Bands(20, 2) & Donchian(20)
    boll_mid = ind["ma20"]
    boll_std = close.rolling(window=20, min_periods=20).std(ddof=0)
    ind["boll_upper"] = boll_mid + 2.0 * boll_std
    ind["boll_lower"] = boll_mid - 2.0 * boll_std
    ind["boll_pctb"] = (close - ind["boll_lower"]) / (ind["boll_upper"] - ind["boll_lower"]).replace(0.0, np.nan)

    # Use previous 20 bars to detect breakout/breakdown causally
    ind["donchian_high20_prev"] = high.shift(1).rolling(window=20, min_periods=20).max()
    ind["donchian_low20_prev"] = low.shift(1).rolling(window=20, min_periods=20).min()

    # MA20 bias (%)
    ind["bias_ma20"] = (close - ind["ma20"]) / ind["ma20"].replace(0.0, np.nan) * 100.0

    # Causal rolling N-year historical position
    pos_window = max(60, min(len(df), int(years) * 252))
    ind["price_pct_rank"] = (
        close.rolling(window=pos_window, min_periods=MIN_REQUIRED_BARS)
        .apply(lambda arr: float(np.mean(arr <= arr[-1]) * 100.0), raw=True)
    )
    rolling_high = high.rolling(window=pos_window, min_periods=MIN_REQUIRED_BARS).max()
    ind["drawdown_high"] = (close - rolling_high) / rolling_high.replace(0.0, np.nan) * 100.0

    return ind


def _compute_dimension_scores_vectorized(ind: pd.DataFrame) -> Dict[str, np.ndarray]:
    """Compute causal 0..100 dimension scores across all bars using NumPy."""
    n = len(ind)
    close = ind["close"].to_numpy(dtype=float)

    # 1. Trend (30%)
    trend = np.full(n, 50.0, dtype=float)
    ma_pairs = [
        ("ma5", "ma10", 8.0),
        ("ma10", "ma20", 8.0),
        ("ma20", "ma60", 10.0),
        ("ma60", "ma120", 8.0),
        ("ma120", "ma240", 6.0),
    ]
    for fast_col, slow_col, pts in ma_pairs:
        fast = ind[fast_col].to_numpy(dtype=float)
        slow = ind[slow_col].to_numpy(dtype=float)
        valid = (~np.isnan(fast)) & (~np.isnan(slow))
        trend += np.where(valid & (fast > slow), pts, 0.0)
        trend += np.where(valid & (fast < slow), -pts, 0.0)

    ma240_slope = ind["ma240_slope20"].to_numpy(dtype=float)
    valid_slope = ~np.isnan(ma240_slope)
    trend += np.where(valid_slope & (ma240_slope > 0.5), 6.0, 0.0)
    trend += np.where(valid_slope & (ma240_slope < -0.5), -6.0, 0.0)

    w_close = ind["weekly_close"].to_numpy(dtype=float)
    w_ma = ind["weekly_ma20"].to_numpy(dtype=float)
    valid_w = (~np.isnan(w_close)) & (~np.isnan(w_ma))
    trend += np.where(valid_w & (w_close > w_ma), 7.0, 0.0)
    trend += np.where(valid_w & (w_close < w_ma), -7.0, 0.0)

    adx = ind["adx14"].to_numpy(dtype=float)
    pdi = ind["plus_di"].to_numpy(dtype=float)
    mdi = ind["minus_di"].to_numpy(dtype=float)
    valid_adx = (~np.isnan(adx)) & (~np.isnan(pdi)) & (~np.isnan(mdi))
    trend += np.where(valid_adx & (adx >= 20.0) & (pdi > mdi), 7.0, 0.0)
    trend += np.where(valid_adx & (adx >= 20.0) & (pdi < mdi), -7.0, 0.0)
    trend = np.clip(trend, 0.0, 100.0)

    # 2. Momentum (25%)
    mom = np.full(n, 50.0, dtype=float)
    dif = ind["macd_dif"].to_numpy(dtype=float)
    dea = ind["macd_dea"].to_numpy(dtype=float)
    hist = ind["macd_hist"].to_numpy(dtype=float)
    hist_prev = ind["macd_hist_prev"].to_numpy(dtype=float)

    valid_macd = (~np.isnan(dif)) & (~np.isnan(dea))
    mom += np.where(valid_macd & (dif > dea), 12.0, 0.0)
    mom += np.where(valid_macd & (dif < dea), -12.0, 0.0)
    mom += np.where(valid_macd & (dif > 0.0), 6.0, 0.0)
    mom += np.where(valid_macd & (dif < 0.0), -6.0, 0.0)
    valid_hist = (~np.isnan(hist)) & (~np.isnan(hist_prev))
    mom += np.where(valid_hist & (hist > hist_prev), 6.0, 0.0)
    mom += np.where(valid_hist & (hist < hist_prev), -6.0, 0.0)

    rsi = ind["rsi14"].to_numpy(dtype=float)
    valid_rsi = ~np.isnan(rsi)
    mom += np.where(valid_rsi & (rsi >= 55.0) & (rsi <= 72.0), 14.0, 0.0)
    mom += np.where(valid_rsi & (rsi > 72.0) & (rsi <= 80.0), 6.0, 0.0)
    mom += np.where(valid_rsi & (rsi > 80.0), -6.0, 0.0)
    mom += np.where(valid_rsi & (rsi >= 30.0) & (rsi <= 45.0), -10.0, 0.0)
    mom += np.where(valid_rsi & (rsi < 30.0), -14.0, 0.0)

    k_val = ind["kdj_k"].to_numpy(dtype=float)
    d_val = ind["kdj_d"].to_numpy(dtype=float)
    j_val = ind["kdj_j"].to_numpy(dtype=float)
    valid_kdj = (~np.isnan(k_val)) & (~np.isnan(d_val))
    mom += np.where(valid_kdj & (k_val > d_val), 8.0, 0.0)
    mom += np.where(valid_kdj & (k_val < d_val), -8.0, 0.0)
    mom += np.where(valid_kdj & (j_val > 100.0), -5.0, 0.0)
    mom += np.where(valid_kdj & (j_val < 0.0), 5.0, 0.0)
    mom = np.clip(mom, 0.0, 100.0)

    # 3. Volume & Money Flow (20%)
    vol_score = np.full(n, 50.0, dtype=float)
    obv = ind["obv"].to_numpy(dtype=float)
    obv_ma = ind["obv_ma20"].to_numpy(dtype=float)
    valid_obv = (~np.isnan(obv)) & (~np.isnan(obv_ma))
    vol_score += np.where(valid_obv & (obv > obv_ma), 16.0, 0.0)
    vol_score += np.where(valid_obv & (obv < obv_ma), -16.0, 0.0)

    mfi = ind["mfi14"].to_numpy(dtype=float)
    valid_mfi = ~np.isnan(mfi)
    vol_score += np.where(valid_mfi & (mfi >= 55.0) & (mfi <= 80.0), 12.0, 0.0)
    vol_score += np.where(valid_mfi & (mfi > 80.0), 2.0, 0.0)
    vol_score += np.where(valid_mfi & (mfi < 45.0) & (mfi >= 20.0), -10.0, 0.0)
    vol_score += np.where(valid_mfi & (mfi < 20.0), -4.0, 0.0)

    vwap = ind["vwap20"].to_numpy(dtype=float)
    valid_vwap = ~np.isnan(vwap)
    vol_score += np.where(valid_vwap & (close > vwap), 12.0, 0.0)
    vol_score += np.where(valid_vwap & (close < vwap), -12.0, 0.0)

    vr = ind["vol_ratio"].to_numpy(dtype=float)
    ret1 = ind["ret1"].to_numpy(dtype=float)
    valid_vr = (~np.isnan(vr)) & (~np.isnan(ret1))
    vol_score += np.where(valid_vr & (vr >= 1.2) & (ret1 > 0.0), 10.0, 0.0)
    vol_score += np.where(valid_vr & (vr >= 1.2) & (ret1 < 0.0), -10.0, 0.0)
    vol_score = np.clip(vol_score, 0.0, 100.0)

    # 4. Volatility & Risk / Anti-Chase (15%)
    vol_risk = np.full(n, 55.0, dtype=float)
    pctb = ind["boll_pctb"].to_numpy(dtype=float)
    valid_pctb = ~np.isnan(pctb)
    vol_risk += np.where(valid_pctb & (pctb >= 0.45) & (pctb <= 0.85), 14.0, 0.0)
    vol_risk += np.where(valid_pctb & (pctb > 0.98), -12.0, 0.0)
    vol_risk += np.where(valid_pctb & (pctb < 0.05), 4.0, 0.0)
    vol_risk += np.where(valid_pctb & (pctb >= 0.10) & (pctb < 0.40), -10.0, 0.0)

    dh = ind["donchian_high20_prev"].to_numpy(dtype=float)
    dl = ind["donchian_low20_prev"].to_numpy(dtype=float)
    valid_don = (~np.isnan(dh)) & (~np.isnan(dl))
    vol_risk += np.where(valid_don & (close > dh), 14.0, 0.0)
    vol_risk += np.where(valid_don & (close < dl), -16.0, 0.0)

    bias20 = ind["bias_ma20"].to_numpy(dtype=float)
    valid_bias = ~np.isnan(bias20)
    vol_risk += np.where(valid_bias & (bias20 > 12.0), -26.0, 0.0)
    vol_risk += np.where(valid_bias & (bias20 > 8.0) & (bias20 <= 12.0), -14.0, 0.0)
    vol_risk += np.where(valid_bias & (bias20 < -10.0), -8.0, 0.0)

    atr_pct = ind["atr_pct"].to_numpy(dtype=float)
    valid_atr = ~np.isnan(atr_pct)
    vol_risk += np.where(valid_atr & (atr_pct > 5.0), -10.0, 0.0)
    vol_risk += np.where(valid_atr & (atr_pct <= 2.5), 6.0, 0.0)
    vol_risk = np.clip(vol_risk, 0.0, 100.0)

    # 5. N-Year Historical Position (10%)
    pos = np.full(n, 50.0, dtype=float)
    pct_rank = ind["price_pct_rank"].to_numpy(dtype=float)
    valid_pr = ~np.isnan(pct_rank)
    pos += np.where(valid_pr & (pct_rank <= 25.0), 22.0, 0.0)
    pos += np.where(valid_pr & (pct_rank > 25.0) & (pct_rank <= 50.0), 10.0, 0.0)
    pos += np.where(valid_pr & (pct_rank > 50.0) & (pct_rank <= 75.0), 0.0, 0.0)
    pos += np.where(valid_pr & (pct_rank > 75.0) & (pct_rank <= 90.0), -10.0, 0.0)
    pos += np.where(valid_pr & (pct_rank > 90.0), -20.0, 0.0)

    dd = ind["drawdown_high"].to_numpy(dtype=float)
    valid_dd = ~np.isnan(dd)
    pos += np.where(valid_dd & (dd <= -25.0), 10.0, 0.0)
    pos += np.where(valid_dd & (dd > -5.0), -6.0, 0.0)
    pos = np.clip(pos, 0.0, 100.0)

    total = (
        trend * DIMENSION_WEIGHTS["trend"]
        + mom * DIMENSION_WEIGHTS["momentum"]
        + vol_score * DIMENSION_WEIGHTS["volume"]
        + vol_risk * DIMENSION_WEIGHTS["volatility_risk"]
        + pos * DIMENSION_WEIGHTS["long_term_position"]
    )
    total = np.clip(total, 0.0, 100.0)

    return {
        "trend": trend,
        "momentum": mom,
        "volume": vol_score,
        "volatility_risk": vol_risk,
        "long_term_position": pos,
        "total": total,
    }


def _apply_conservative_guardrail(
    raw_rating: str,
    close: float,
    ma240: Optional[float],
    bias_ma20: Optional[float],
    conservative: bool,
) -> Tuple[str, bool, List[str]]:
    """Apply conservative risk guardrail rules and return adjusted rating + notes."""
    rating = raw_rating
    notes: List[str] = []
    if not conservative:
        return rating, False, notes

    if ma240 is not None and close < ma240 and rating == "strong_buy":
        rating = "buy"
        notes.append(
            f"收盤價 ({close:.2f}) 低於年線 MA240 ({ma240:.2f})，保守風控將「強烈買進」降級為「買進」。"
        )

    if bias_ma20 is not None:
        if bias_ma20 > 8.0 and rating == "strong_buy":
            rating = "buy"
            notes.append(
                f"MA20 正乖離率達 +{bias_ma20:.1f}%（>8%），保守風控將「強烈買進」降級為「買進」。"
            )
        if bias_ma20 > 12.0 and rating == "buy":
            rating = "neutral"
            notes.append(
                f"MA20 正乖離率達 +{bias_ma20:.1f}%（>12%），保守風控將「買進」降級為「中立」防追高。"
            )

    return rating, bool(notes), notes


def _build_dimension_reasons(ind: pd.DataFrame, idx: int) -> Dict[str, List[str]]:
    """Build concise human-readable reasons in Traditional Chinese for bar idx."""
    row = ind.iloc[idx]
    close = float(row["close"])

    # Trend reasons
    trend_reasons: List[str] = []
    ma20 = _safe_float(row["ma20"])
    ma60 = _safe_float(row["ma60"])
    ma240 = _safe_float(row["ma240"])
    if ma20 is not None and ma60 is not None:
        trend_reasons.append(
            f"MA20 ({ma20:.2f}) {'高於' if ma20 > ma60 else '低於'}季線 MA60 ({ma60:.2f})"
        )
    if ma240 is not None:
        slope = _safe_float(row["ma240_slope20"])
        slope_str = f"，斜率 {slope:+.2f}%" if slope is not None else ""
        trend_reasons.append(
            f"收盤價{'站上' if close >= ma240 else '跌破'}年線 MA240 ({ma240:.2f}){slope_str}"
        )
    adx = _safe_float(row["adx14"])
    pdi = _safe_float(row["plus_di"])
    mdi = _safe_float(row["minus_di"])
    if adx is not None and pdi is not None and mdi is not None:
        trend_dir = "多方主導" if pdi > mdi else "空方主導"
        strength = "趨勢明確" if adx >= 20 else "盤整偏弱"
        trend_reasons.append(f"ADX(14)={adx:.1f}（{strength}，{trend_dir}）")

    # Momentum reasons
    mom_reasons: List[str] = []
    dif = _safe_float(row["macd_dif"])
    dea = _safe_float(row["macd_dea"])
    if dif is not None and dea is not None:
        state = "金叉/多頭" if dif > dea else "死叉/空頭"
        axis = "零軸上方" if dif > 0 else "零軸下方"
        mom_reasons.append(f"MACD 處於{axis}{state}（DIF {dif:.2f} / DEA {dea:.2f}）")
    rsi = _safe_float(row["rsi14"])
    if rsi is not None:
        if rsi > 72:
            zone = "偏熱"
        elif rsi < 30:
            zone = "超賣"
        elif rsi >= 55:
            zone = "偏強"
        elif rsi <= 45:
            zone = "偏弱"
        else:
            zone = "中性"
        mom_reasons.append(f"RSI(14)={rsi:.1f}（{zone}）")
    k_val = _safe_float(row["kdj_k"])
    d_val = _safe_float(row["kdj_d"])
    if k_val is not None and d_val is not None:
        mom_reasons.append(
            f"KDJ K={k_val:.1f} / D={d_val:.1f}（{'多頭排列' if k_val > d_val else '空頭排列'}）"
        )

    # Volume reasons
    vol_reasons: List[str] = []
    obv = _safe_float(row["obv"])
    obv_ma = _safe_float(row["obv_ma20"])
    if obv is not None and obv_ma is not None:
        vol_reasons.append(f"OBV {'高於' if obv > obv_ma else '低於'} 20 日均線，量能{'偏多' if obv > obv_ma else '偏空'}")
    mfi = _safe_float(row["mfi14"])
    if mfi is not None:
        vol_reasons.append(f"MFI(14)={mfi:.1f}")
    vwap = _safe_float(row["vwap20"])
    if vwap is not None:
        vol_reasons.append(f"收盤價{'高於' if close > vwap else '低於'} 20 日 VWAP ({vwap:.2f})")
    vr = _safe_float(row["vol_ratio"])
    if vr is not None:
        vol_reasons.append(f"量比 {vr:.2f}x")

    # Volatility & Risk reasons
    risk_reasons: List[str] = []
    pctb = _safe_float(row["boll_pctb"])
    if pctb is not None:
        risk_reasons.append(f"布林通道 %B={pctb * 100:.0f}%")
    bias20 = _safe_float(row["bias_ma20"])
    if bias20 is not None:
        tag = "（注意追高風險）" if bias20 > 8.0 else ""
        risk_reasons.append(f"MA20 乖離率 {bias20:+.1f}%{tag}")
    atr_pct = _safe_float(row["atr_pct"])
    if atr_pct is not None:
        risk_reasons.append(f"ATR(14) 波動幅度 {atr_pct:.2f}%")

    # Long-term position reasons
    pos_reasons: List[str] = []
    pr = _safe_float(row["price_pct_rank"])
    if pr is not None:
        level = "相對低檔區" if pr <= 30 else ("相對高檔區" if pr >= 75 else "歷史中軸區")
        pos_reasons.append(f"收盤價位於區間 {pr:.1f}% 分位（{level}）")
    dd = _safe_float(row["drawdown_high"])
    if dd is not None:
        pos_reasons.append(f"距離區間高點回撤 {dd:.1f}%")

    return {
        "trend": trend_reasons,
        "momentum": mom_reasons,
        "volume": vol_reasons,
        "volatility_risk": risk_reasons,
        "long_term_position": pos_reasons,
    }


def evaluate_technical_consensus(
    df: pd.DataFrame,
    *,
    years: int = 5,
    conservative: bool = True,
) -> Dict[str, Any]:
    """
    Evaluate the 5-dimension technical consensus for the latest bar of df.
    """
    norm_df = _normalize_ohlcv_df(df)
    if len(norm_df) < MIN_REQUIRED_BARS:
        raise ValueError(
            f"Insufficient historical data: got {len(norm_df)} bars, need at least {MIN_REQUIRED_BARS}"
        )

    ind = _compute_causal_indicators(norm_df, years=years)
    scores_map = _compute_dimension_scores_vectorized(ind)
    last_idx = len(ind) - 1
    last_row = ind.iloc[last_idx]

    total_score = round(float(scores_map["total"][last_idx]), 1)
    raw_rating = _score_to_rating(total_score)
    latest_close = float(last_row["close"])
    ma240 = _safe_float(last_row["ma240"])
    bias_ma20 = _safe_float(last_row["bias_ma20"])

    final_rating, triggered, guardrail_notes = _apply_conservative_guardrail(
        raw_rating,
        latest_close,
        ma240,
        bias_ma20,
        conservative,
    )

    reasons_map = _build_dimension_reasons(ind, last_idx)
    dimensions: List[Dict[str, Any]] = []
    summary_reasons: List[str] = []
    for key in ("trend", "momentum", "volume", "volatility_risk", "long_term_position"):
        dim_score = round(float(scores_map[key][last_idx]), 1)
        dim_reasons = reasons_map[key]
        dimensions.append(
            {
                "key": key,
                "name": DIMENSION_NAMES[key],
                "weight": DIMENSION_WEIGHTS[key],
                "score": dim_score,
                "signal": _score_to_signal(dim_score),
                "reasons": dim_reasons,
            }
        )
        if dim_reasons:
            summary_reasons.append(f"{DIMENSION_NAMES[key]}：{dim_reasons[0]}")

    atr14 = _safe_float(last_row["atr14"])
    if atr14 is None or atr14 <= 0:
        atr14 = max(0.01, latest_close * 0.02)
    atr_pct = (atr14 / latest_close) * 100.0 if latest_close > 0 else 0.0
    stop_loss = round(max(0.01, latest_close - 2.0 * atr14), 2)
    take_profit_2r = round(latest_close + 4.0 * atr14, 2)

    return {
        "as_of_date": last_row["date"].strftime("%Y-%m-%d"),
        "bars_count": len(norm_df),
        "conservative_mode": bool(conservative),
        "score": total_score,
        "raw_rating": raw_rating,
        "rating": final_rating,
        "rating_label": RATING_LABELS[final_rating],
        "guardrail_triggered": triggered,
        "guardrail_notes": guardrail_notes,
        "summary_reasons": summary_reasons,
        "dimensions": dimensions,
        "risk_plan": {
            "latest_close": round(latest_close, 2),
            "atr14": round(atr14, 2),
            "atr_pct": round(atr_pct, 2),
            "stop_loss": stop_loss,
            "take_profit_2r": take_profit_2r,
            "risk_reward_ratio": 2.0,
            "ma240": _round_opt(ma240, 2),
            "bias_ma20_pct": _round_opt(bias_ma20, 2),
            "price_percentile_pct": _round_opt(last_row["price_pct_rank"], 1),
            "drawdown_from_high_pct": _round_opt(last_row["drawdown_high"], 2),
        },
    }


def run_signal_backtest(
    df: pd.DataFrame,
    *,
    years: int = 5,
    conservative: bool = True,
    horizons: Sequence[int] = DEFAULT_BACKTEST_HORIZONS,
) -> Dict[str, Any]:
    """
    Run a strictly causal (no-lookahead-bias) rolling signal backtest over df.
    """
    norm_df = _normalize_ohlcv_df(df)
    if len(norm_df) < MIN_REQUIRED_BARS:
        raise ValueError(
            f"Insufficient historical data for backtest: got {len(norm_df)} bars, need at least {MIN_REQUIRED_BARS}"
        )

    ind = _compute_causal_indicators(norm_df, years=years)
    scores_map = _compute_dimension_scores_vectorized(ind)
    closes = ind["close"].to_numpy(dtype=float)
    ma240_arr = ind["ma240"].to_numpy(dtype=float)
    bias20_arr = ind["bias_ma20"].to_numpy(dtype=float)
    total_arr = scores_map["total"]

    n = len(norm_df)
    warmup = 60 if n < 120 else min(240, max(60, n // 4))
    warmup = min(warmup, max(0, n - 2))

    horizon_list = [int(h) for h in horizons if int(h) > 0]
    if not horizon_list:
        horizon_list = list(DEFAULT_BACKTEST_HORIZONS)

    # Precompute causal final ratings for each bar t in [warmup, n - 2]
    ratings: List[str] = []
    for t in range(warmup, n - 1):
        raw_r = _score_to_rating(float(total_arr[t]))
        m240 = None if np.isnan(ma240_arr[t]) else float(ma240_arr[t])
        b20 = None if np.isnan(bias20_arr[t]) else float(bias20_arr[t])
        final_r, _, _ = _apply_conservative_guardrail(raw_r, float(closes[t]), m240, b20, conservative)
        ratings.append(final_r)

    buckets: Dict[str, Dict[int, List[float]]] = {
        r: {h: [] for h in horizon_list} for r in RATING_ORDER
    }
    signal_counts: Dict[str, int] = {r: 0 for r in RATING_ORDER}

    for offset, r in enumerate(ratings):
        t = warmup + offset
        signal_counts[r] += 1
        base_close = closes[t]
        if base_close <= 0:
            continue
        for h in horizon_list:
            if t + h < n:
                fwd_ret = (closes[t + h] - base_close) / base_close * 100.0
                buckets[r][h].append(float(fwd_ret))

    by_rating: List[Dict[str, Any]] = []
    for r in RATING_ORDER:
        is_bearish = r in ("sell", "strong_sell")
        h_stats: List[Dict[str, Any]] = []
        for h in horizon_list:
            rets = buckets[r][h]
            if not rets:
                h_stats.append(
                    {
                        "horizon_days": h,
                        "count": 0,
                        "win_rate_pct": None,
                        "avg_return_pct": None,
                        "median_return_pct": None,
                        "worst_return_pct": None,
                    }
                )
                continue
            arr = np.asarray(rets, dtype=float)
            wins = np.sum(arr < 0.0) if is_bearish else np.sum(arr > 0.0)
            h_stats.append(
                {
                    "horizon_days": h,
                    "count": int(len(arr)),
                    "win_rate_pct": round(float(wins / len(arr) * 100.0), 1),
                    "avg_return_pct": round(float(np.mean(arr)), 2),
                    "median_return_pct": round(float(np.median(arr)), 2),
                    "worst_return_pct": round(float(np.min(arr)), 2),
                }
            )
        by_rating.append(
            {
                "rating": r,
                "label": RATING_LABELS[r],
                "total_signals": signal_counts[r],
                "horizons": h_stats,
            }
        )

    bh_return = 0.0
    if closes[warmup] > 0:
        bh_return = (closes[-1] - closes[warmup]) / closes[warmup] * 100.0

    return {
        "period_start": ind["date"].iloc[warmup].strftime("%Y-%m-%d"),
        "period_end": ind["date"].iloc[-1].strftime("%Y-%m-%d"),
        "evaluated_days": len(ratings),
        "buy_and_hold_return_pct": round(float(bh_return), 2),
        "by_rating": by_rating,
    }


def analyze_multi_year_ta(
    stock_code: str,
    *,
    years: int = 5,
    conservative: bool = True,
    df: Optional[pd.DataFrame] = None,
    db: Any = None,
    fetcher: Any = None,
) -> Dict[str, Any]:
    """
    Run end-to-end multi-year technical analysis consensus and causal backtest.
    """
    years = max(1, min(20, int(years)))
    code = str(stock_code).strip()
    if not code:
        raise ValueError("stock_code must not be empty")

    if df is not None:
        bars_df = _normalize_ohlcv_df(df)
        data_source = "provided_dataframe"
        if len(bars_df) < MIN_REQUIRED_BARS:
            raise ValueError(
                f"Insufficient historical data for {code}: got {len(bars_df)} bars, "
                f"need at least {MIN_REQUIRED_BARS}"
            )
    else:
        bars_df, data_source = load_multi_year_daily_bars(
            code,
            years=years,
            db=db,
            fetcher=fetcher,
        )

    consensus = evaluate_technical_consensus(bars_df, years=years, conservative=conservative)
    backtest = run_signal_backtest(bars_df, years=years, conservative=conservative)

    return {
        "stock_code": code,
        "years": years,
        "data_source": data_source,
        **consensus,
        "backtest": backtest,
        "disclaimer": DISCLAIMER_TEXT,
    }
