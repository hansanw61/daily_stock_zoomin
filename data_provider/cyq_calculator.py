# -*- coding: utf-8 -*-
"""
Pure Python / NumPy CYQ (Chip Distribution) calculator.

Implements the standard 150-bin triangular price distribution with daily
turnover-rate decay model (aligned with EastMoney ``CYQCalculator``),
requiring only historical OHLCV daily bars and valid circulating shares.
"""

from __future__ import annotations

import logging
import math
from typing import Optional

import numpy as np
import pandas as pd

from .realtime_types import ChipDistribution

logger = logging.getLogger(__name__)

_MIN_REQUIRED_BARS = 20
_DEFAULT_LOOKBACK = 210
_DEFAULT_FACTOR = 150


def _cost_by_chip(xdata: np.ndarray, min_price: float, accuracy: float, target_chip: float) -> float:
    """Scan cumulative chip volume to find the price corresponding to ``target_chip``."""
    cumulative = 0.0
    for idx, val in enumerate(xdata):
        v = float(val)
        if cumulative + v >= target_chip:
            return min_price + idx * accuracy
        cumulative += v
    return min_price + (len(xdata) - 1) * accuracy


def compute_cyq_chip_distribution(
    df: Optional[pd.DataFrame],
    *,
    shares: Optional[float],
    code: str,
    source: str = "local_cyq",
    lookback: int = _DEFAULT_LOOKBACK,
    factor: int = _DEFAULT_FACTOR,
) -> Optional[ChipDistribution]:
    """
    Compute CYQ chip distribution from OHLCV daily bars and share count.

    Returns ``None`` cleanly when share count is invalid (<= 0 / non-finite)
    or fewer than 20 valid daily bars are available — never fabricates turnover.
    """
    if df is None or getattr(df, "empty", True):
        return None

    if shares is None:
        return None
    try:
        shares_val = float(shares)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(shares_val) or shares_val <= 0:
        return None

    required_cols = ("open", "high", "low", "close", "volume")
    if any(col not in df.columns for col in required_cols):
        return None

    work = df.copy()
    for col in required_cols:
        work[col] = pd.to_numeric(work[col], errors="coerce")

    if "date" in work.columns:
        work["_sort_date"] = pd.to_datetime(work["date"], errors="coerce")
        work = work.dropna(subset=["_sort_date"])
        work = work.sort_values("_sort_date", ascending=True)

    valid_mask = (
        work["open"].notna()
        & work["high"].notna()
        & work["low"].notna()
        & work["close"].notna()
        & work["volume"].notna()
        & (work["close"] > 0)
        & (work["high"] > 0)
        & (work["low"] > 0)
        & (work["volume"] >= 0)
        & np.isfinite(work["open"])
        & np.isfinite(work["high"])
        & np.isfinite(work["low"])
        & np.isfinite(work["close"])
        & np.isfinite(work["volume"])
    )
    work = work.loc[valid_mask]
    if len(work) < _MIN_REQUIRED_BARS:
        return None

    if lookback > 0 and len(work) > lookback:
        work = work.iloc[-lookback:]

    work = work.reset_index(drop=True)

    min_price = float(work["low"].min())
    max_price = float(work["high"].max())
    if not (math.isfinite(min_price) and math.isfinite(max_price)) or max_price <= 0:
        return None

    factor = max(int(factor), 2)
    accuracy = max(0.01, (max_price - min_price) / (factor - 1))
    xdata = np.zeros(factor, dtype=np.float64)
    yrange = min_price + accuracy * np.arange(factor, dtype=np.float64)

    opens = work["open"].to_numpy(dtype=np.float64)
    highs = work["high"].to_numpy(dtype=np.float64)
    lows = work["low"].to_numpy(dtype=np.float64)
    closes = work["close"].to_numpy(dtype=np.float64)
    volumes = work["volume"].to_numpy(dtype=np.float64)

    for i in range(len(work)):
        o = float(opens[i])
        h = float(highs[i])
        l = float(lows[i])
        c = float(closes[i])
        if h < l:
            h, l = l, h
        avg = (o + c + h + l) / 4.0
        turnover_rate = min(1.0, max(0.0, float(volumes[i]) / shares_val))

        xdata *= (1.0 - turnover_rate)

        if abs(h - l) < 1e-12:
            bin_idx = min(max(int(math.floor((avg - min_price) / accuracy)), 0), factor - 1)
            xdata[bin_idx] += (factor - 1) * turnover_rate / 2.0
            continue

        peak = 2.0 / (h - l)
        low_idx = max(0, int(math.ceil((l - min_price) / accuracy)))
        high_idx = min(factor - 1, int(math.floor((h - min_price) / accuracy)))
        if low_idx > high_idx:
            bin_idx = min(max(int(math.floor((avg - min_price) / accuracy)), 0), factor - 1)
            xdata[bin_idx] += peak * turnover_rate
            continue

        prices = yrange[low_idx : high_idx + 1]
        lower_mask = prices <= avg
        if np.any(lower_mask):
            denom_low = avg - l
            if abs(denom_low) < 1e-8:
                xdata[low_idx : high_idx + 1][lower_mask] += peak * turnover_rate
            else:
                xdata[low_idx : high_idx + 1][lower_mask] += (
                    (prices[lower_mask] - l) / denom_low * peak * turnover_rate
                )
        upper_mask = ~lower_mask
        if np.any(upper_mask):
            denom_high = h - avg
            if abs(denom_high) < 1e-8:
                xdata[low_idx : high_idx + 1][upper_mask] += peak * turnover_rate
            else:
                xdata[low_idx : high_idx + 1][upper_mask] += (
                    (h - prices[upper_mask]) / denom_high * peak * turnover_rate
                )

    total_chips = float(xdata.sum())
    if not math.isfinite(total_chips) or total_chips <= 0:
        return None

    current_price = float(closes[-1])
    if "_sort_date" in work.columns:
        latest_date = work["_sort_date"].iloc[-1].strftime("%Y-%m-%d")
    elif "date" in work.columns:
        latest_date = str(work["date"].iloc[-1])[:10]
    else:
        latest_date = ""

    below_chips = float(xdata[yrange <= current_price].sum())
    profit_ratio = min(1.0, max(0.0, below_chips / total_chips))

    avg_cost = _cost_by_chip(xdata, min_price, accuracy, total_chips * 0.5)
    cost_90_low = _cost_by_chip(xdata, min_price, accuracy, total_chips * 0.05)
    cost_90_high = _cost_by_chip(xdata, min_price, accuracy, total_chips * 0.95)
    cost_70_low = _cost_by_chip(xdata, min_price, accuracy, total_chips * 0.15)
    cost_70_high = _cost_by_chip(xdata, min_price, accuracy, total_chips * 0.85)

    concentration_90 = (
        (cost_90_high - cost_90_low) / (cost_90_high + cost_90_low)
        if (cost_90_high + cost_90_low) > 0
        else 0.0
    )
    concentration_70 = (
        (cost_70_high - cost_70_low) / (cost_70_high + cost_70_low)
        if (cost_70_high + cost_70_low) > 0
        else 0.0
    )

    return ChipDistribution(
        code=code,
        date=latest_date,
        source=source,
        profit_ratio=round(profit_ratio, 4),
        avg_cost=round(avg_cost, 4),
        cost_90_low=round(cost_90_low, 4),
        cost_90_high=round(cost_90_high, 4),
        concentration_90=round(max(0.0, concentration_90), 4),
        cost_70_low=round(cost_70_low, 4),
        cost_70_high=round(cost_70_high, 4),
        concentration_70=round(max(0.0, concentration_70), 4),
    )
