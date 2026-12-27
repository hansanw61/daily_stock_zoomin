# -*- coding: utf-8 -*-
"""Deterministic 12-strategy rule engine and ECharts indicator series builder for Taiwan stocks."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from src.quant_factors import compute_quant_factors
from src.stock_analyzer import StockTrendAnalyzer, TrendStatus
from src.utils.rsi import wilder_rsi

_REPO_ROOT = Path(__file__).resolve().parent.parent
_STRATEGIES_DIR = _REPO_ROOT / "strategies"


@dataclass(frozen=True)
class StrategySpec:
    """Metadata for one curated Taiwan technical/quant strategy."""

    id: str
    display_name: str
    category: str  # "quant" | "trend" | "pattern" | "reversal"
    category_label: str
    description: str
    yaml_path: Path

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "category": self.category,
            "category_label": self.category_label,
            "description": self.description,
        }


TW_CORE_STRATEGIES: Tuple[StrategySpec, ...] = (
    # Quant factors (5)
    StrategySpec(
        id="bollinger_squeeze",
        display_name="布林帶收口突破",
        category="quant",
        category_label="量化因子",
        description="識別布林帶寬極值收口後的放量方向突破，結合 ATR 波動擴張與 ADX 確認趨勢啟動。",
        yaml_path=_STRATEGIES_DIR / "bollinger_squeeze.yaml",
    ),
    StrategySpec(
        id="rsi_mean_reversion",
        display_name="RSI/KDJ 均值回歸",
        category="quant",
        category_label="量化因子",
        description="在震盪市利用 ADX 過濾強空頭趨勢，結合 RSI 超賣、KDJ 低位金叉與布林下軌偏離捕捉反彈。",
        yaml_path=_STRATEGIES_DIR / "rsi_mean_reversion.yaml",
    ),
    StrategySpec(
        id="turtle_donchian",
        display_name="海龜唐奇安趨勢",
        category="quant",
        category_label="量化因子",
        description="經典海龜交易法則，以 20 日唐奇安高點突破進場、10 日低點或 2 倍 ATR 動態停損。",
        yaml_path=_STRATEGIES_DIR / "turtle_donchian.yaml",
    ),
    StrategySpec(
        id="momentum_quality",
        display_name="動量低波複合因子",
        category="quant",
        category_label="量化因子",
        description="融合 20/60 日價格動量、年化波動率與最大回撤約束，輔以 VWAP/OBV 資金流確認。",
        yaml_path=_STRATEGIES_DIR / "momentum_quality.yaml",
    ),
    StrategySpec(
        id="vcp_breakout",
        display_name="VCP 波動收斂突破",
        category="quant",
        category_label="量化因子",
        description="篩選 Stage-2 多頭排列中振幅與成交量逐級收斂、緊貼 60 日高點蓄勢突破的強勢股。",
        yaml_path=_STRATEGIES_DIR / "vcp_breakout.yaml",
    ),
    # Trend strategies (5)
    StrategySpec(
        id="bull_trend",
        display_name="預設多頭趨勢",
        category="trend",
        category_label="趨勢順勢",
        description="辨識 MA5/MA10/MA20 多頭排列、MA20 上揚與回踩不追高之順勢進場機會。",
        yaml_path=_STRATEGIES_DIR / "bull_trend.yaml",
    ),
    StrategySpec(
        id="ma_golden_cross",
        display_name="均線金叉",
        category="trend",
        category_label="趨勢順勢",
        description="偵測近 3 日均線黃金交叉（MA5×MA10／MA10×MA20）搭配 MACD 與量能確認。",
        yaml_path=_STRATEGIES_DIR / "ma_golden_cross.yaml",
    ),
    StrategySpec(
        id="shrink_pullback",
        display_name="縮量回踩",
        category="trend",
        category_label="趨勢順勢",
        description="多頭趨勢中量縮回踩 MA5/MA10 均線支撐，屬風險報酬較佳之順勢買點。",
        yaml_path=_STRATEGIES_DIR / "shrink_pullback.yaml",
    ),
    StrategySpec(
        id="volume_breakout",
        display_name="放量突破",
        category="trend",
        category_label="趨勢順勢",
        description="收盤強勢站上近 20 日壓力位並伴隨明顯放量（量比 > 2.0）且乖離率可控。",
        yaml_path=_STRATEGIES_DIR / "volume_breakout.yaml",
    ),
    StrategySpec(
        id="dragon_head",
        display_name="龍頭動能策略",
        category="trend",
        category_label="趨勢順勢",
        description="量價動能強勁且乖離率可適度放寬至 7% 之強勢股評估（不含板塊排行與新聞）。",
        yaml_path=_STRATEGIES_DIR / "dragon_head.yaml",
    ),
    # Pattern / reversal (2)
    StrategySpec(
        id="one_yang_three_yin",
        display_name="一陽夾三陰",
        category="pattern",
        category_label="形態／反轉",
        description="偵測近 5 根 K 線：大紅 K 後連三根縮量小 K 不破開盤，第 5 日再度突破前紅 K 高收。",
        yaml_path=_STRATEGIES_DIR / "one_yang_three_yin.yaml",
    ),
    StrategySpec(
        id="bottom_volume",
        display_name="底部放量",
        category="reversal",
        category_label="形態／反轉",
        description="偵測持續回檔逾 15% 後於低檔爆量（量比 > 3.0）收紅留長下影線之反轉訊號。",
        yaml_path=_STRATEGIES_DIR / "bottom_volume.yaml",
    ),
)

STRATEGY_SPEC_MAP: Dict[str, StrategySpec] = {s.id: s for s in TW_CORE_STRATEGIES}


def list_strategy_specs() -> List[Dict[str, Any]]:
    """Return public metadata list of all 12 curated strategies."""
    return [spec.to_dict() for spec in TW_CORE_STRATEGIES]


def load_strategy_instructions(strategy_ids: Sequence[str]) -> Dict[str, str]:
    """Load raw YAML instructions for the requested strategy IDs."""
    import yaml

    out: Dict[str, str] = {}
    for sid in strategy_ids:
        spec = STRATEGY_SPEC_MAP.get(sid)
        if spec is None or not spec.yaml_path.is_file():
            continue
        data = yaml.safe_load(spec.yaml_path.read_text(encoding="utf-8")) or {}
        if isinstance(data, dict) and data.get("instructions"):
            out[sid] = str(data["instructions"]).strip()
    return out


def _round_or_none(value: Any, decimals: int = 2) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return round(num, decimals)


def _series_to_list(series: pd.Series, decimals: int = 2) -> List[Optional[float]]:
    return [_round_or_none(v, decimals) for v in series.tolist()]


def _safe_num(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return num


def _fmt_num(value: Any, suffix: str = "", decimals: int = 2) -> str:
    num = _safe_num(value)
    if num is None:
        return "資料不足"
    return f"{num:.{decimals}f}{suffix}"


def _signal_meta(score: int) -> Tuple[str, str, bool]:
    clamped = max(0, min(100, int(round(score))))
    if clamped >= 75:
        return "strong_buy", "強烈符合", True
    if clamped >= 62:
        return "buy", "偏多符合", True
    if clamped >= 45:
        return "watch", "中性觀望", False
    return "avoid", "暫不符合", False


def _prepare_clean_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    work = df.copy()
    work.columns = [str(c).strip().lower() for c in work.columns]
    if "date" in work.columns:
        work["date"] = pd.to_datetime(work["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        work = work.dropna(subset=["date"]).sort_values("date").drop_duplicates(subset=["date"], keep="last")
    work["close"] = pd.to_numeric(work["close"], errors="coerce")
    work = work[np.isfinite(work["close"]) & (work["close"] > 0)].copy()
    if work.empty:
        return pd.DataFrame()
    for col in ("open", "high", "low"):
        if col in work.columns:
            vals = pd.to_numeric(work[col], errors="coerce")
            work[col] = np.where(np.isfinite(vals) & (vals > 0), vals, work["close"])
        else:
            work[col] = work["close"]
    work["high"] = np.maximum(work["high"], np.maximum(work["open"], work["close"]))
    work["low"] = np.minimum(work["low"], np.minimum(work["open"], work["close"]))
    if "volume" in work.columns:
        vols = pd.to_numeric(work["volume"], errors="coerce")
        work["volume"] = np.where(np.isfinite(vols) & (vols >= 0), vols, 0.0)
    else:
        work["volume"] = 0.0
    return work.reset_index(drop=True)


def _compute_kdj_series(work: pd.DataFrame) -> Tuple[pd.Series, pd.Series, pd.Series]:
    low_9 = work["low"].rolling(9, min_periods=1).min()
    high_9 = work["high"].rolling(9, min_periods=1).max()
    denom = (high_9 - low_9).replace(0.0, np.nan)
    rsv = ((work["close"] - low_9) / denom * 100.0).fillna(50.0).clip(0.0, 100.0)
    k_vals = np.empty(len(work), dtype=float)
    d_vals = np.empty(len(work), dtype=float)
    prev_k, prev_d = 50.0, 50.0
    for idx, rsv_val in enumerate(rsv.to_numpy(dtype=float)):
        cur_k = (2.0 / 3.0) * prev_k + (1.0 / 3.0) * rsv_val
        cur_d = (2.0 / 3.0) * prev_d + (1.0 / 3.0) * cur_k
        k_vals[idx] = cur_k
        d_vals[idx] = cur_d
        prev_k, prev_d = cur_k, cur_d
    k_s = pd.Series(k_vals, index=work.index)
    d_s = pd.Series(d_vals, index=work.index)
    j_s = 3.0 * k_s - 2.0 * d_s
    return k_s, d_s, j_s


def _compute_adx_series(work: pd.DataFrame, period: int = 14) -> Tuple[pd.Series, pd.Series, pd.Series]:
    n = len(work)
    if n < period + 2:
        nan_s = pd.Series([np.nan] * n, index=work.index)
        return nan_s, nan_s, nan_s

    high = work["high"].to_numpy(dtype=float)
    low = work["low"].to_numpy(dtype=float)
    close = work["close"].to_numpy(dtype=float)

    tr = np.zeros(n, dtype=float)
    plus_dm = np.zeros(n, dtype=float)
    minus_dm = np.zeros(n, dtype=float)
    for i in range(1, n):
        up_move = high[i] - high[i - 1]
        down_move = low[i - 1] - low[i]
        plus_dm[i] = up_move if (up_move > down_move and up_move > 0) else 0.0
        minus_dm[i] = down_move if (down_move > up_move and down_move > 0) else 0.0
        tr[i] = max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))

    tr_s = pd.Series(tr, index=work.index).ewm(alpha=1.0 / period, adjust=False).mean()
    plus_s = pd.Series(plus_dm, index=work.index).ewm(alpha=1.0 / period, adjust=False).mean()
    minus_s = pd.Series(minus_dm, index=work.index).ewm(alpha=1.0 / period, adjust=False).mean()
    plus_di = (100.0 * plus_s / tr_s.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    minus_di = (100.0 * minus_s / tr_s.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    dx = (100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)).fillna(0.0)
    adx = dx.ewm(alpha=1.0 / period, adjust=False).mean()
    adx.iloc[: period * 2 - 1] = np.nan
    plus_di.iloc[:period] = np.nan
    minus_di.iloc[:period] = np.nan
    return adx, plus_di, minus_di


def build_indicator_series(df: pd.DataFrame) -> Dict[str, Any]:
    """Compute JSON-safe ECharts candlestick, overlay, and sub-chart time series."""
    work = _prepare_clean_df(df)
    if work.empty:
        return {
            "dates": [],
            "ohlc": [],
            "volume": [],
            "vol_ma5": [],
            "ma5": [],
            "ma10": [],
            "ma20": [],
            "ma60": [],
            "boll_upper": [],
            "boll_mid": [],
            "boll_lower": [],
            "donchian_high_20": [],
            "donchian_low_10": [],
            "vwap_20": [],
            "rsi_6": [],
            "rsi_12": [],
            "rsi_24": [],
            "kdj_k": [],
            "kdj_d": [],
            "kdj_j": [],
            "macd_dif": [],
            "macd_dea": [],
            "macd_bar": [],
            "adx_14": [],
            "plus_di_14": [],
            "minus_di_14": [],
        }

    close = work["close"]
    vol = work["volume"]

    ma5 = close.rolling(5).mean()
    ma10 = close.rolling(10).mean()
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()
    std20 = close.rolling(20).std(ddof=0)
    boll_upper = ma20 + 2.0 * std20
    boll_lower = ma20 - 2.0 * std20

    # Shift by 1 bar to align with no-lookahead Donchian definition in quant_factors.py.
    donchian_high_20 = work["high"].shift(1).rolling(20).max()
    donchian_low_10 = work["low"].shift(1).rolling(10).min()

    typical = (work["high"] + work["low"] + close) / 3.0
    tpv = (typical * vol).rolling(20).sum()
    vol_sum20 = vol.rolling(20).sum().replace(0.0, np.nan)
    vwap_20 = tpv / vol_sum20

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd_dif = ema12 - ema26
    macd_dea = macd_dif.ewm(span=9, adjust=False).mean()
    macd_bar = (macd_dif - macd_dea) * 2.0

    rsi_6 = wilder_rsi(close, 6, fill_warmup=False)
    rsi_12 = wilder_rsi(close, 12, fill_warmup=False)
    rsi_24 = wilder_rsi(close, 24, fill_warmup=False)
    kdj_k, kdj_d, kdj_j = _compute_kdj_series(work)
    adx_14, plus_di_14, minus_di_14 = _compute_adx_series(work, 14)

    # ECharts candlestick expects [open, close, low, high].
    ohlc = [
        [
            _round_or_none(o, 2),
            _round_or_none(c, 2),
            _round_or_none(lo, 2),
            _round_or_none(hi, 2),
        ]
        for o, c, lo, hi in zip(work["open"], close, work["low"], work["high"])
    ]

    return {
        "dates": work["date"].tolist(),
        "ohlc": ohlc,
        "volume": [_round_or_none(v, 0) or 0 for v in vol.tolist()],
        "vol_ma5": _series_to_list(vol.rolling(5).mean(), 0),
        "ma5": _series_to_list(ma5, 2),
        "ma10": _series_to_list(ma10, 2),
        "ma20": _series_to_list(ma20, 2),
        "ma60": _series_to_list(ma60, 2),
        "boll_upper": _series_to_list(boll_upper, 2),
        "boll_mid": _series_to_list(ma20, 2),
        "boll_lower": _series_to_list(boll_lower, 2),
        "donchian_high_20": _series_to_list(donchian_high_20, 2),
        "donchian_low_10": _series_to_list(donchian_low_10, 2),
        "vwap_20": _series_to_list(vwap_20, 2),
        "rsi_6": _series_to_list(rsi_6, 2),
        "rsi_12": _series_to_list(rsi_12, 2),
        "rsi_24": _series_to_list(rsi_24, 2),
        "kdj_k": _series_to_list(kdj_k, 2),
        "kdj_d": _series_to_list(kdj_d, 2),
        "kdj_j": _series_to_list(kdj_j, 2),
        "macd_dif": _series_to_list(macd_dif, 3),
        "macd_dea": _series_to_list(macd_dea, 3),
        "macd_bar": _series_to_list(macd_bar, 3),
        "adx_14": _series_to_list(adx_14, 2),
        "plus_di_14": _series_to_list(plus_di_14, 2),
        "minus_di_14": _series_to_list(minus_di_14, 2),
    }


@dataclass
class _EvalCtx:
    work: pd.DataFrame
    trend: Dict[str, Any]
    trend_status_enum: TrendStatus
    qf: Dict[str, Any]
    price: float
    ma5: float
    ma10: float
    ma20: float
    ma60: float
    ma20_rising: bool
    bias_ma5: float
    vol_ratio: float
    close_strength: float
    ma5_cross_10_3d: bool
    ma10_cross_20_3d: bool
    high_20_prev: Optional[float]
    low_recent_5: Optional[float]
    high_20_drawdown_pct: Optional[float]
    cross_day_vol_ratio: Optional[float]
    bar_notes: List[str] = field(default_factory=list)


def _build_eval_ctx(work: pd.DataFrame, trend_obj: Any, qf_dict: Dict[str, Any]) -> _EvalCtx:
    trend_dict = trend_obj.to_dict() if hasattr(trend_obj, "to_dict") else dict(trend_obj or {})
    close_s = work["close"]
    ma5_s = close_s.rolling(5).mean()
    ma10_s = close_s.rolling(10).mean()
    ma20_s = close_s.rolling(20).mean()
    vol_s = work["volume"]

    last = work.iloc[-1]
    price = float(last["close"])
    ma5 = float(_safe_num(trend_dict.get("ma5"), 0.0) or 0.0)
    ma10 = float(_safe_num(trend_dict.get("ma10"), 0.0) or 0.0)
    ma20 = float(_safe_num(trend_dict.get("ma20"), 0.0) or 0.0)
    ma60 = float(_safe_num(trend_dict.get("ma60"), 0.0) or 0.0)
    bias_ma5 = float(_safe_num(trend_dict.get("bias_ma5"), 0.0) or 0.0)

    # Prefer StockTrendAnalyzer's volume_ratio_5d, fall back to rolling calculation.
    vol_ratio = _safe_num(trend_dict.get("volume_ratio_5d"))
    if vol_ratio is None or vol_ratio <= 0:
        if len(vol_s) >= 6:
            avg5_prev = float(vol_s.iloc[-6:-1].mean())
            vol_ratio = float(vol_s.iloc[-1] / avg5_prev) if avg5_prev > 0 else 0.0
        else:
            vol_ratio = 0.0

    day_range = float(last["high"]) - float(last["low"])
    close_strength = (price - float(last["low"])) / day_range if day_range > 0 else 0.5

    ma20_rising = False
    if len(ma20_s) >= 25 and pd.notna(ma20_s.iloc[-1]) and pd.notna(ma20_s.iloc[-5]):
        ma20_rising = float(ma20_s.iloc[-1]) > float(ma20_s.iloc[-5])

    ma5_cross_10_3d = False
    ma10_cross_20_3d = False
    cross_day_vol_ratio: Optional[float] = None
    for offset in (1, 2, 3):
        idx = len(work) - offset
        if idx >= 1:
            if (
                pd.notna(ma5_s.iloc[idx])
                and pd.notna(ma10_s.iloc[idx])
                and pd.notna(ma5_s.iloc[idx - 1])
                and pd.notna(ma10_s.iloc[idx - 1])
                and float(ma5_s.iloc[idx - 1]) <= float(ma10_s.iloc[idx - 1])
                and float(ma5_s.iloc[idx]) > float(ma10_s.iloc[idx])
            ):
                if not ma5_cross_10_3d:
                    ma5_cross_10_3d = True
                    if idx >= 5:
                        base_vol = float(vol_s.iloc[idx - 5 : idx].mean())
                        if base_vol > 0:
                            cross_day_vol_ratio = float(vol_s.iloc[idx] / base_vol)
            if (
                pd.notna(ma10_s.iloc[idx])
                and pd.notna(ma20_s.iloc[idx])
                and pd.notna(ma10_s.iloc[idx - 1])
                and pd.notna(ma20_s.iloc[idx - 1])
                and float(ma10_s.iloc[idx - 1]) <= float(ma20_s.iloc[idx - 1])
                and float(ma10_s.iloc[idx]) > float(ma20_s.iloc[idx])
            ):
                ma10_cross_20_3d = True

    high_20_prev = None
    if len(work) >= 21:
        high_20_prev = float(work["high"].iloc[-21:-1].max())
    elif len(work) >= 5:
        high_20_prev = float(work["high"].iloc[:-1].max())

    low_recent_5 = float(work["low"].iloc[-5:].min()) if len(work) >= 5 else float(work["low"].min())
    high_20_drawdown_pct = None
    if len(work) >= 20:
        h20 = float(work["high"].iloc[-20:].max())
        l_min = float(work["low"].iloc[-5:].min())
        if h20 > 0:
            high_20_drawdown_pct = round((l_min - h20) / h20 * 100.0, 2)

    notes: List[str] = []
    if len(work) < 60:
        notes.append(f"目前僅 {len(work)} 根日 K，60 日相關指標（MA60／ROC60／Sharpe60／最大回撤）樣本受限。")

    return _EvalCtx(
        work=work,
        trend=trend_dict,
        trend_status_enum=getattr(trend_obj, "trend_status", TrendStatus.CONSOLIDATION),
        qf=qf_dict,
        price=price,
        ma5=ma5,
        ma10=ma10,
        ma20=ma20,
        ma60=ma60,
        ma20_rising=ma20_rising,
        bias_ma5=bias_ma5,
        vol_ratio=float(vol_ratio),
        close_strength=float(close_strength),
        ma5_cross_10_3d=ma5_cross_10_3d,
        ma10_cross_20_3d=ma10_cross_20_3d,
        high_20_prev=high_20_prev,
        low_recent_5=low_recent_5,
        high_20_drawdown_pct=high_20_drawdown_pct,
        cross_day_vol_ratio=cross_day_vol_ratio,
        bar_notes=notes,
    )


def _check(label: str, passed: bool, actual: str, threshold: str, weight: int) -> Dict[str, Any]:
    return {
        "label": label,
        "passed": bool(passed),
        "actual": actual,
        "threshold": threshold,
        "weight": int(weight),
    }


def _pack_result(
    spec: StrategySpec,
    score: int,
    checks: List[Dict[str, Any]],
    *,
    entry_zone: str,
    stop_loss: Optional[float],
    target_price: Optional[float],
    level_note: str,
    limitations: List[str],
) -> Dict[str, Any]:
    clamped = max(0, min(100, int(round(score))))
    sig, sig_label, matched = _signal_meta(clamped)
    return {
        **spec.to_dict(),
        "score": clamped,
        "signal": sig,
        "signal_label": sig_label,
        "matched": matched,
        "passed_count": sum(1 for c in checks if c["passed"]),
        "total_checks": len(checks),
        "checklist": checks,
        "levels": {
            "entry_zone": entry_zone,
            "stop_loss": _round_or_none(stop_loss, 2),
            "target_price": _round_or_none(target_price, 2),
            "note": level_note,
        },
        "data_limitations": limitations,
    }


def _eval_bollinger_squeeze(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    qf = ctx.qf
    bw = _safe_num(qf.get("boll_bandwidth_pct"), 0.0) or 0.0
    prev_bw = _safe_num(qf.get("prev_boll_bandwidth_pct"))
    pct_b = _safe_num(qf.get("boll_pct_b"), 0.5)
    vwap = _safe_num(qf.get("vwap_20"))
    vcp = _safe_num(qf.get("vcp_contraction_ratio"))
    obv_trend = str(qf.get("obv_trend") or "flat")

    squeeze_ok = bool(
        qf.get("boll_squeeze_prior")
        or qf.get("boll_squeeze_breakout")
        or qf.get("boll_squeeze")
        or (prev_bw is not None and prev_bw < 8.0)
        or bw < 8.0
    )
    vcp_ok = vcp is not None and vcp < 0.75
    breakout_ok = (pct_b is not None and pct_b >= 0.75) and (vwap is None or ctx.price > vwap)
    vol_ok = ctx.vol_ratio >= 1.5 or obv_trend == "rising"
    breakdown = pct_b is not None and pct_b <= 0.15

    score = 45
    score += 18 if squeeze_ok else -6
    score += 10 if vcp_ok else 0
    score += 16 if breakout_ok else 0
    score += 10 if vol_ok else 0
    if qf.get("boll_squeeze_breakout"):
        score += 8
    if breakdown:
        score -= 18

    checks = [
        _check(
            "布林帶寬收口確認",
            squeeze_ok,
            f"BW={bw:.2f}%, 前日={_fmt_num(prev_bw, '%')}, breakout={bool(qf.get('boll_squeeze_breakout'))}",
            "收口旗標為真或 BW < 8%",
            18,
        ),
        _check("VCP 振幅收斂共振", vcp_ok, _fmt_num(vcp, "x"), "< 0.75x", 10),
        _check(
            "向上突破確認",
            breakout_ok,
            f"%B={_fmt_num(pct_b)}, 收盤={ctx.price:.2f}, VWAP20={_fmt_num(vwap)}",
            "%B >= 0.75 且站上 VWAP20",
            16,
        ),
        _check("量能／OBV 配合", vol_ok, f"量比={ctx.vol_ratio:.2f}, OBV={obv_trend}", "量比 >= 1.5 或 OBV 上升", 10),
    ]
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"{_fmt_num(qf.get('boll_mid'))} ～ {_fmt_num(qf.get('boll_upper'))}",
        stop_loss=_safe_num(qf.get("boll_mid")) or _safe_num(qf.get("atr_stop_loss_long")),
        target_price=_safe_num(qf.get("atr_take_profit_2r")),
        level_note="收口突破後以布林中軌或 2xATR 作為防守基準。",
        limitations=list(ctx.bar_notes),
    )


def _eval_rsi_mean_reversion(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    qf = ctx.qf
    adx = _safe_num(qf.get("adx_14"))
    adx_dir = str(qf.get("adx_direction") or "neutral")
    rsi_6 = _safe_num(ctx.trend.get("rsi_6"))
    mfi = _safe_num(qf.get("mfi_14"))
    kdj_j = _safe_num(qf.get("kdj_j"))
    kdj_status = str(qf.get("kdj_status") or "neutral")
    pct_b = _safe_num(qf.get("boll_pct_b"))
    vwap_bias = _safe_num(qf.get("vwap_bias_pct"))
    obv_div = str(qf.get("obv_divergence") or "none")

    strong_bear_veto = adx is not None and adx >= 28.0 and adx_dir == "bearish"
    regime_ok = (adx is not None and adx < 25.0) or (not strong_bear_veto)
    oversold_ok = (
        (rsi_6 is not None and rsi_6 < 30.0)
        or (mfi is not None and mfi <= 25.0)
        or (kdj_j is not None and kdj_j < 15.0)
    )
    space_ok = (pct_b is not None and pct_b <= 0.10) or (vwap_bias is not None and vwap_bias <= -4.0)
    turn_ok = kdj_status == "golden_cross_low" or obv_div == "bullish_divergence"

    score = 45
    if strong_bear_veto:
        score -= 22
    elif adx is not None and adx < 25.0:
        score += 12
    score += 14 if oversold_ok else 0
    score += 12 if space_ok else 0
    score += 14 if turn_ok else 0
    if kdj_j is not None and kdj_j > 80.0 and pct_b is not None and pct_b >= 0.5:
        score -= 10

    checks = [
        _check(
            "趨勢過濾（禁接強空頭飛刀）",
            regime_ok,
            f"ADX={_fmt_num(adx, decimals=1)} ({adx_dir})",
            "非 (ADX >= 28 且空頭)",
            12,
        ),
        _check(
            "動量超賣極值",
            oversold_ok,
            f"RSI6={_fmt_num(rsi_6, decimals=1)}, MFI={_fmt_num(mfi, decimals=1)}, J={_fmt_num(kdj_j, decimals=1)}",
            "RSI6 < 30 或 MFI <= 25 或 J < 15",
            14,
        ),
        _check(
            "空間偏離（下軌／負乖離）",
            space_ok,
            f"%B={_fmt_num(pct_b)}, VWAP乖離={_fmt_num(vwap_bias, '%')}",
            "%B <= 0.10 或 VWAP乖離 <= -4%",
            12,
        ),
        _check(
            "右側止跌共振",
            turn_ok,
            f"KDJ={kdj_status}, OBV背離={obv_div}",
            "KDJ 低位金叉或 OBV 底背離",
            14,
        ),
    ]
    limitations = list(ctx.bar_notes)
    if strong_bear_veto:
        limitations.append("觸發 ADX >= 28 強空頭主跌風控，停用逆勢抄底。")
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"{_fmt_num(qf.get('boll_lower'))} 附近止跌",
        stop_loss=_safe_num(qf.get("atr_stop_loss_long")),
        target_price=_safe_num(qf.get("boll_mid")) or _safe_num(qf.get("vwap_20")),
        level_note="均值回歸第一目標看布林中軌／VWAP20，破 2xATR 嚴格停損。",
        limitations=limitations,
    )


def _eval_turtle_donchian(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    qf = ctx.qf
    sig = str(qf.get("donchian_signal") or "inside")
    adx_dir = str(qf.get("adx_direction") or "neutral")
    atr_pct = _safe_num(qf.get("atr_pct"), 0.0) or 0.0
    breached = bool(qf.get("atr_trailing_stop_breached"))

    breakout_ok = sig == "breakout_20_high"
    trend_ok = ctx.ma20_rising or adx_dir == "bullish"
    vol_sizing_ok = 0.0 < atr_pct <= 5.0
    trail_safe = not breached and sig != "breakdown_10_low"

    score = 45
    score += 24 if breakout_ok else (8 if sig == "inside" and trend_ok else -10 if sig == "breakdown_10_low" else 0)
    score += 12 if trend_ok else -4
    score += 8 if (1.0 <= atr_pct <= 3.5) else (4 if vol_sizing_ok else -6)
    score += 6 if trail_safe else -14

    checks = [
        _check("20 日唐奇安高點突破", breakout_ok, f"訊號={sig}, 20日高={_fmt_num(qf.get('donchian_high_20'))}", "breakout_20_high", 24),
        _check("趨勢環境過濾", trend_ok, f"MA20上揚={ctx.ma20_rising}, ADX方向={adx_dir}", "MA20 上揚或 ADX 多頭", 12),
        _check("ATR 波動率倉位評估", vol_sizing_ok, f"ATR%={atr_pct:.2f}%", "<= 5.0%（>5% 建議減半倉）", 8),
        _check("10 日低點與追蹤停損未破", trail_safe, f"10日低={_fmt_num(qf.get('donchian_low_10'))}, 跌破追蹤={breached}", "未跌破 10 日低點與 2xATR 追蹤止損", 6),
    ]
    trail_stop = _safe_num(qf.get("atr_trailing_stop_long"))
    d10_low = _safe_num(qf.get("donchian_low_10"))
    stop_val = max(x for x in (trail_stop, d10_low) if x is not None) if (trail_stop or d10_low) else _safe_num(qf.get("atr_stop_loss_long"))
    limitations = list(ctx.bar_notes)
    if atr_pct > 5.0:
        limitations.append("ATR% > 5%，屬高波動標的，建議依海龜法則減半部位。")
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"突破 {_fmt_num(qf.get('donchian_high_20'))}",
        stop_loss=stop_val,
        target_price=_safe_num(qf.get("atr_take_profit_2r")),
        level_note="以 10 日低點與 2xATR 追蹤停損取較緊者防守。",
        limitations=limitations,
    )


def _eval_momentum_quality(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    qf = ctx.qf
    roc5 = _safe_num(qf.get("roc_5_pct"))
    roc20 = _safe_num(qf.get("roc_20_pct"))
    roc60 = _safe_num(qf.get("roc_60_pct"))
    sharpe = _safe_num(qf.get("sharpe_60"))
    mdd = _safe_num(qf.get("max_drawdown_60_pct"))
    hv20 = _safe_num(qf.get("hv_20_annualized_pct"))
    vwap_bias = _safe_num(qf.get("vwap_bias_pct"))
    obv_trend = str(qf.get("obv_trend") or "flat")

    mom_ok = (roc20 is not None and roc20 > 0) and (roc60 is not None and roc60 > 0)
    sharpe_ok = sharpe is not None and sharpe >= 1.0
    defensive_ok = (mdd is not None and mdd >= -15.0) and (hv20 is not None and hv20 <= 45.0)
    not_overheated = not ((roc5 is not None and roc5 > 15.0) and ctx.bias_ma5 > 5.0)
    flow_ok = (vwap_bias is not None and 0.0 <= vwap_bias <= 8.0) or obv_trend == "rising"

    score = 45
    score += 18 if mom_ok else (-8 if (roc20 is not None and roc20 < 0 and roc60 is not None and roc60 < 0) else 0)
    score += 12 if sharpe_ok else 0
    score += 14 if defensive_ok else (-10 if ((mdd is not None and mdd < -25.0) or (hv20 is not None and hv20 > 65.0)) else 0)
    score += 8 if flow_ok else 0
    score += 0 if not_overheated else -10

    checks = [
        _check("20/60 日動量同向為正", mom_ok, f"ROC20={_fmt_num(roc20, '%')}, ROC60={_fmt_num(roc60, '%')}", "皆 > 0%", 18),
        _check("60 日夏普值品質", sharpe_ok, _fmt_num(sharpe), ">= 1.00", 12),
        _check("低回撤低波動結構", defensive_ok, f"MDD60={_fmt_num(mdd, '%')}, HV20={_fmt_num(hv20, '%')}", "MDD >= -15% 且 HV20 <= 45%", 14),
        _check("未過度噴出過熱", not_overheated, f"ROC5={_fmt_num(roc5, '%')}, MA5乖離={ctx.bias_ma5:.2f}%", "非 (ROC5>15% 且乖離>5%)", 6),
        _check("VWAP/OBV 資金承接", flow_ok, f"VWAP乖離={_fmt_num(vwap_bias, '%')}, OBV={obv_trend}", "VWAP乖離 0~8% 或 OBV 上升", 8),
    ]
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"回踩 VWAP20 {_fmt_num(qf.get('vwap_20'))} ～ MA10 {ctx.ma10:.2f}",
        stop_loss=_safe_num(qf.get("atr_stop_loss_long")),
        target_price=_safe_num(qf.get("atr_take_profit_2r")),
        level_note="中期動量低波持股，優先於 VWAP20/MA10 附近分批承接。",
        limitations=list(ctx.bar_notes),
    )


def _eval_vcp_breakout(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    qf = ctx.qf
    roc60 = _safe_num(qf.get("roc_60_pct"))
    dist60 = _safe_num(qf.get("dist_from_high_60_pct"))
    vcp = _safe_num(qf.get("vcp_contraction_ratio"))
    squeeze_ok = bool(qf.get("boll_squeeze_prior") or qf.get("boll_squeeze"))
    is_breakout = qf.get("donchian_signal") == "breakout_20_high" or bool(qf.get("boll_squeeze_breakout"))

    stage2_ok = ctx.price > ctx.ma20 and (ctx.ma60 <= 0 or ctx.price > ctx.ma60) and (roc60 is not None and roc60 > 0)
    near_high_ok = dist60 is not None and dist60 >= -12.0
    vcp_ok = vcp is not None and vcp < 0.70
    vol_pattern_ok = ctx.vol_ratio <= 0.85 or (is_breakout and ctx.vol_ratio >= 1.5)

    score = 45
    score += 16 if stage2_ok else -6
    score += 12 if near_high_ok else -4
    score += (16 if (vcp is not None and vcp < 0.55) else 12) if vcp_ok else 0
    score += 8 if squeeze_ok else 0
    score += 10 if (is_breakout and ctx.vol_ratio >= 1.5) else (5 if vol_pattern_ok else 0)

    checks = [
        _check("Stage-2 多頭趨勢前置", stage2_ok, f"收盤={ctx.price:.2f}, MA20={ctx.ma20:.2f}, MA60={ctx.ma60:.2f}, ROC60={_fmt_num(roc60, '%')}", "站上 MA20/MA60 且 ROC60 > 0", 16),
        _check("緊貼近 60 日高點", near_high_ok, _fmt_num(dist60, "%"), ">= -12%", 12),
        _check("VCP 振幅逐級收斂", vcp_ok, _fmt_num(vcp, "x"), "< 0.70x（理想 < 0.55x）", 16),
        _check("收口或縮量／放量突破", vol_pattern_ok or squeeze_ok, f"量比={ctx.vol_ratio:.2f}, 收口={squeeze_ok}, 突破={is_breakout}", "量比<=0.85 蓄勢或放量>=1.5 突破", 10),
    ]
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"樞軸高點 {_fmt_num(qf.get('donchian_high_20'))}",
        stop_loss=_safe_num(qf.get("atr_stop_loss_long")) or (ctx.ma20 if ctx.ma20 > 0 else None),
        target_price=_safe_num(qf.get("atr_take_profit_2r")),
        level_note="VCP 突破講究窄停損，跌回樞軸下方或破 2xATR 即停損。",
        limitations=list(ctx.bar_notes),
    )


def _eval_bull_trend(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    bull_align = ctx.ma5 >= ctx.ma10 >= ctx.ma20 and ctx.ma20 > 0
    bias_ok = ctx.bias_ma5 < 5.0
    support_ok = bool(ctx.trend.get("support_ma5") or ctx.trend.get("support_ma10"))
    above_ma20 = ctx.ma20 > 0 and ctx.price >= ctx.ma20

    score = 48
    score += 18 if (bull_align and ctx.ma20_rising) else (10 if bull_align else -12 if not above_ma20 else 0)
    score += 12 if bias_ok else -8
    score += 10 if support_ok else 0
    score += 8 if ctx.vol_ratio >= 1.0 and ctx.price >= float(ctx.work.iloc[-1]["open"]) else 0

    checks = [
        _check("均線多頭排列", bull_align, f"MA5={ctx.ma5:.2f} / MA10={ctx.ma10:.2f} / MA20={ctx.ma20:.2f}", "MA5 >= MA10 >= MA20", 18),
        _check("MA20 斜率向上", ctx.ma20_rising, "上揚" if ctx.ma20_rising else "走平或下彎", "近 5 日 MA20 走升", 10),
        _check("乖離率安全不追高", bias_ok, f"{ctx.bias_ma5:.2f}%", "< 5.0%", 12),
        _check("關鍵均線支撐", support_ok, f"MA5支撐={bool(ctx.trend.get('support_ma5'))}, MA10支撐={bool(ctx.trend.get('support_ma10'))}", "任一均線形成支撐", 10),
    ]
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"MA5 {ctx.ma5:.2f} ～ MA10 {ctx.ma10:.2f}",
        stop_loss=round(ctx.ma20 * 0.985, 2) if ctx.ma20 > 0 else _safe_num(ctx.qf.get("atr_stop_loss_long")),
        target_price=_safe_num(ctx.qf.get("atr_take_profit_2r")),
        level_note="順勢操作優先回踩 MA5/MA10 承接，有效跌破 MA20 減碼或停損。",
        limitations=list(ctx.bar_notes),
    )


def _eval_ma_golden_cross(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    macd_status = str(ctx.trend.get("macd_status") or "")
    macd_ok = "金叉" in macd_status or "多头" in macd_status or "多頭" in macd_status
    macd_zero_gc = "零轴" in macd_status or "零軸" in macd_status
    vol_ok = (ctx.cross_day_vol_ratio or ctx.vol_ratio) > 1.2
    bias_ok = ctx.bias_ma5 < 5.0

    score = 44
    score += 18 if ctx.ma5_cross_10_3d else 0
    score += 14 if ctx.ma10_cross_20_3d else 0
    score += 12 if macd_zero_gc else (7 if macd_ok else 0)
    score += 8 if vol_ok else 0
    score += 4 if bias_ok else -6

    checks = [
        _check("近 3 日 MA5 上穿 MA10", ctx.ma5_cross_10_3d, "已發生" if ctx.ma5_cross_10_3d else "未發生", "近 3 交易日內金叉", 18),
        _check("近 3 日 MA10 上穿 MA20", ctx.ma10_cross_20_3d, "已發生" if ctx.ma10_cross_20_3d else "未發生", "近 3 交易日內金叉", 14),
        _check("MACD 動能配合", macd_ok, macd_status or "未知", "金叉或多頭排列", 12),
        _check("金叉量能確認", vol_ok, f"量比={_fmt_num(ctx.cross_day_vol_ratio or ctx.vol_ratio)}", "> 1.2", 8),
        _check("乖離率未過大", bias_ok, f"{ctx.bias_ma5:.2f}%", "< 5.0%", 4),
    ]
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"交叉均線 MA10 {ctx.ma10:.2f} 附近",
        stop_loss=round(ctx.ma20 * 0.985, 2) if ctx.ma20 > 0 else _safe_num(ctx.qf.get("atr_stop_loss_long")),
        target_price=_safe_num(ctx.qf.get("atr_take_profit_2r")),
        level_note="理想買點在金叉均線附近，跌回交叉下方需重新評估。",
        limitations=list(ctx.bar_notes),
    )


def _eval_shrink_pullback(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    bull_align = ctx.ma5 > ctx.ma10 > ctx.ma20 and ctx.ma20 > 0
    near_ma5 = ctx.ma5 > 0 and abs(ctx.price - ctx.ma5) / ctx.ma5 <= 0.01
    near_ma10 = ctx.ma10 > 0 and abs(ctx.price - ctx.ma10) / ctx.ma10 <= 0.02
    pullback_ok = near_ma5 or near_ma10
    shrink_ok = ctx.vol_ratio > 0 and ctx.vol_ratio < 0.70
    bias_tight_ok = ctx.bias_ma5 < 2.0

    score = 44
    score += 18 if bull_align else -10
    score += 16 if pullback_ok else 0
    score += 14 if shrink_ok else 0
    score += 8 if bias_tight_ok else 0

    checks = [
        _check("多頭排列前提", bull_align, f"MA5={ctx.ma5:.2f}, MA10={ctx.ma10:.2f}, MA20={ctx.ma20:.2f}", "MA5 > MA10 > MA20", 18),
        _check("回踩 MA5/MA10 區間", pullback_ok, f"收盤={ctx.price:.2f}, 距MA5={ctx.bias_ma5:.2f}%", "MA5 ±1% 或 MA10 ±2%", 16),
        _check("成交量明顯萎縮", shrink_ok, f"量比={ctx.vol_ratio:.2f}", "< 0.70", 14),
        _check("MA5 乖離率收斂", bias_tight_ok, f"{ctx.bias_ma5:.2f}%", "< 2.0%", 8),
    ]
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"MA5 {ctx.ma5:.2f}（次選 MA10 {ctx.ma10:.2f}）",
        stop_loss=ctx.ma20 if ctx.ma20 > 0 else _safe_num(ctx.qf.get("atr_stop_loss_long")),
        target_price=_safe_num(ctx.qf.get("atr_take_profit_2r")),
        level_note="縮量回踩守住 MA5/MA10 承接，跌破 MA20 停損。",
        limitations=[*ctx.bar_notes, "純技術模式未納入新聞利空與籌碼集中度檢查。"],
    )


def _eval_volume_breakout(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    res = ctx.high_20_prev
    break_ok = res is not None and ctx.price > res
    vol_ok = ctx.vol_ratio > 2.0
    strong_close = ctx.close_strength >= 0.70
    bias_ok = ctx.bias_ma5 < 5.0

    score = 42
    score += 20 if break_ok else 0
    score += 18 if vol_ok else (8 if ctx.vol_ratio >= 1.5 else 0)
    score += 10 if strong_close else 0
    score += 8 if bias_ok else -8

    checks = [
        _check("收盤突破 20 日阻力位", break_ok, f"收盤={ctx.price:.2f}, 前20日高={_fmt_num(res)}", "收盤 > 前 20 日高點", 20),
        _check("爆發性放量確認", vol_ok, f"量比={ctx.vol_ratio:.2f}", "> 2.0", 18),
        _check("強勢收高（振幅上緣 30%）", strong_close, f"位置={ctx.close_strength * 100:.1f}%", ">= 70%", 10),
        _check("突破後乖離可控", bias_ok, f"{ctx.bias_ma5:.2f}%", "< 5.0%", 8),
    ]
    stop_val = round(res * 0.97, 2) if res else _safe_num(ctx.qf.get("atr_stop_loss_long"))
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"突破位 {_fmt_num(res)} 附近",
        stop_loss=stop_val,
        target_price=_safe_num(ctx.qf.get("atr_take_profit_2r")),
        level_note="理想停損設於突破位下方 3%，隔日需防假突破回落。",
        limitations=[*ctx.bar_notes, "純技術模式未納入板塊共振與本益比／新聞檢查。"],
    )


def _eval_dragon_head(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    roc5 = _safe_num(ctx.qf.get("roc_5_pct"))
    roc20 = _safe_num(ctx.qf.get("roc_20_pct"))
    vol_ok = ctx.vol_ratio > 1.5
    mom_ok = (roc5 is not None and roc5 > 3.0) and (roc20 is not None and roc20 > 10.0)
    bias_relaxed_ok = ctx.bias_ma5 <= 7.0
    bias_danger = ctx.bias_ma5 > 10.0
    trend_ok = ctx.ma5 >= ctx.ma10 >= ctx.ma20 and ctx.ma20 > 0

    score = 45
    score += 14 if trend_ok else -6
    score += 14 if vol_ok else 0
    score += 16 if mom_ok else 0
    score += 6 if bias_relaxed_ok else (-12 if bias_danger else 0)

    checks = [
        _check("短中期強勢動能", mom_ok, f"ROC5={_fmt_num(roc5, '%')}, ROC20={_fmt_num(roc20, '%')}", "ROC5 > 3% 且 ROC20 > 10%", 16),
        _check("活躍量能（量比）", vol_ok, f"量比={ctx.vol_ratio:.2f}", "> 1.5", 14),
        _check("多頭趨勢結構", trend_ok, f"MA排列={ctx.trend.get('ma_alignment', '')}", "MA5 >= MA10 >= MA20", 14),
        _check("放寬乖離率檢查", bias_relaxed_ok, f"{ctx.bias_ma5:.2f}%", "<= 7.0%（>10% 警戒）", 6),
    ]
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"強勢股回檔 MA5 {ctx.ma5:.2f} 附近",
        stop_loss=ctx.ma10 if ctx.ma10 > 0 else _safe_num(ctx.qf.get("atr_stop_loss_long")),
        target_price=_safe_num(ctx.qf.get("atr_take_profit_2r")),
        level_note="強勢動能標的容忍較高乖離，但 >10% 忌追高。",
        limitations=[*ctx.bar_notes, "龍頭策略原含板塊排行與新聞催化評估；本模式僅依量價動能檢核。"],
    )


def _eval_one_yang_three_yin(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    work = ctx.work
    bull_align = ctx.ma5 > ctx.ma10 > ctx.ma20 and ctx.ma20 > 0
    if len(work) < 5:
        checks = [_check("近 5 日 K 線形態", False, f"僅 {len(work)} 根", "需至少 5 根日 K", 40)]
        return _pack_result(
            spec, 40, checks, entry_zone="資料不足", stop_loss=None, target_price=None,
            level_note="至少需要 5 根日 K 才可判別一陽夾三陰。", limitations=ctx.bar_notes,
        )

    b0, b1, b2, b3, b4 = [work.iloc[i] for i in range(-5, 0)]
    b0_open, b0_close, b0_vol = float(b0["open"]), float(b0["close"]), float(b0["volume"])
    body_pct = (b0_close - b0_open) / b0_open * 100.0 if b0_open > 0 else 0.0
    day1_ok = b0_close > b0_open and body_pct > 2.0

    mid_bars = (b1, b2, b3)
    hold_ok = all(float(b["low"]) >= b0_open and float(b["close"]) <= b0_close * 1.01 for b in mid_bars)
    mid_vol_avg = sum(float(b["volume"]) for b in mid_bars) / 3.0
    shrink_ok = b0_vol > 0 and mid_vol_avg < b0_vol * 0.8
    day5_ok = float(b4["close"]) > float(b4["open"]) and float(b4["close"]) > b0_close

    score = 42
    score += 12 if day1_ok else 0
    score += 12 if hold_ok else 0
    score += 10 if shrink_ok else 0
    score += 16 if day5_ok else 0
    score += 8 if bull_align else 0

    checks = [
        _check("第 1 日大紅 K 啟動", day1_ok, f"實體={body_pct:.2f}%", "收紅且實體 > 2%", 12),
        _check("第 2–4 日守住第 1 日開盤", hold_ok, f"第1日開盤={b0_open:.2f}", "三日最低價均 >= 第 1 日開盤", 12),
        _check("第 2–4 日整理量縮", shrink_ok, f"均量/第1日={mid_vol_avg / b0_vol:.2f}x" if b0_vol > 0 else "N/A", "< 0.80x", 10),
        _check("第 5 日紅 K 突破前紅 K 收盤", day5_ok, f"第5日收={float(b4['close']):.2f}, 第1日收={b0_close:.2f}", "收紅且突破第 1 日收盤", 16),
        _check("多頭均線順勢加分", bull_align, f"MA排列={ctx.trend.get('ma_alignment', '')}", "MA5 > MA10 > MA20", 8),
    ]
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"第 5 日收盤 {float(b4['close']):.2f} 附近",
        stop_loss=round(b0_open * 0.99, 2),
        target_price=_safe_num(ctx.qf.get("atr_take_profit_2r")),
        level_note="經典整理突破形態，停損設於第 1 日大紅 K 開盤價下方。",
        limitations=list(ctx.bar_notes),
    )


def _eval_bottom_volume(ctx: _EvalCtx, spec: StrategySpec) -> Dict[str, Any]:
    dd = ctx.high_20_drawdown_pct
    drawdown_ok = dd is not None and dd <= -15.0
    bear_ok = ctx.trend_status_enum in (TrendStatus.BEAR, TrendStatus.STRONG_BEAR)
    surge_ok = ctx.vol_ratio > 3.0
    last = ctx.work.iloc[-1]
    o, h, lo, c = float(last["open"]), float(last["high"]), float(last["low"]), float(last["close"])
    body = max(c - o, 0.0)
    lower_shadow = min(o, c) - lo
    bullish_candle = c > o
    shadow_ok = lower_shadow >= body * 0.5 and lo >= (ctx.low_recent_5 or lo) * 0.995

    score = 40
    score += 14 if drawdown_ok else 0
    score += 10 if bear_ok else 0
    score += 18 if surge_ok else (8 if ctx.vol_ratio >= 2.0 else 0)
    score += 12 if (bullish_candle and shadow_ok) else (6 if bullish_candle else 0)

    checks = [
        _check("近 20 日明顯回檔", drawdown_ok, _fmt_num(dd, "%"), "<= -15.0%", 14),
        _check("處於空頭趨勢背景", bear_ok, ctx.trend_status_enum.value, "空頭排列／強勢空頭", 10),
        _check("低檔爆量異動", surge_ok, f"量比={ctx.vol_ratio:.2f}", "> 3.0", 18),
        _check("收紅留長下影止跌", bullish_candle and shadow_ok, f"收紅={bullish_candle}, 下影={lower_shadow:.2f}", "收紅且具下影線支撐", 12),
    ]
    return _pack_result(
        spec,
        score,
        checks,
        entry_zone=f"低檔企穩 {c:.2f} 附近（建議輕倉 2-3 成）",
        stop_loss=round((ctx.low_recent_5 or lo) * 0.985, 2),
        target_price=_safe_num(ctx.qf.get("boll_mid")) or (ctx.ma20 if ctx.ma20 > 0 else None),
        level_note="反轉訊號風險高於順勢交易，嚴守近期低點停損。",
        limitations=[*ctx.bar_notes, "反轉策略原含新聞催化與籌碼集中度檢查；本模式僅依量價判斷。"],
    )


_EVALUATORS: Dict[str, Callable[[_EvalCtx, StrategySpec], Dict[str, Any]]] = {
    "bollinger_squeeze": _eval_bollinger_squeeze,
    "rsi_mean_reversion": _eval_rsi_mean_reversion,
    "turtle_donchian": _eval_turtle_donchian,
    "momentum_quality": _eval_momentum_quality,
    "vcp_breakout": _eval_vcp_breakout,
    "bull_trend": _eval_bull_trend,
    "ma_golden_cross": _eval_ma_golden_cross,
    "shrink_pullback": _eval_shrink_pullback,
    "volume_breakout": _eval_volume_breakout,
    "dragon_head": _eval_dragon_head,
    "one_yang_three_yin": _eval_one_yang_three_yin,
    "bottom_volume": _eval_bottom_volume,
}


def evaluate_strategies(
    df: pd.DataFrame,
    code: str,
    selected_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Run StockTrendAnalyzer, compute_quant_factors, and all 12 Taiwan strategy evaluators."""
    work = _prepare_clean_df(df)
    if work.empty:
        raise ValueError(f"Insufficient price history to analyze {code}")

    analyzer = StockTrendAnalyzer()
    trend_obj = analyzer.analyze(work, code)
    qf_obj = compute_quant_factors(work, code)
    qf_dict = qf_obj.to_dict()
    ctx = _build_eval_ctx(work, trend_obj, qf_dict)

    all_results: List[Dict[str, Any]] = []
    for spec in TW_CORE_STRATEGIES:
        evaluator = _EVALUATORS[spec.id]
        all_results.append(evaluator(ctx, spec))

    by_id = {r["id"]: r for r in all_results}
    if selected_ids:
        valid_ids = [sid for sid in selected_ids if sid in by_id]
        deduped = list(dict.fromkeys(valid_ids))
        selected_results = [by_id[sid] for sid in deduped] if deduped else all_results[:5]
    else:
        selected_results = [r for r in all_results if r["category"] == "quant"]

    ranked_all = sorted(all_results, key=lambda r: (r["score"], r["passed_count"]), reverse=True)
    avg_selected = (
        int(round(sum(r["score"] for r in selected_results) / len(selected_results)))
        if selected_results
        else 50
    )
    matched_ids = [r["display_name"] for r in ranked_all if r["matched"]]

    return {
        "trend": ctx.trend,
        "quant_factors": qf_dict,
        "selected_strategies": selected_results,
        "all_strategies": ranked_all,
        "chart_series": build_indicator_series(work),
        "summary": {
            "bars_analyzed": int(len(work)),
            "selected_count": len(selected_results),
            "matched_count": len(matched_ids),
            "matched_names": matched_ids,
            "consensus_score": avg_selected,
            "top_strategy": ranked_all[0]["display_name"] if ranked_all else "",
            "top_score": ranked_all[0]["score"] if ranked_all else 0,
        },
    }
