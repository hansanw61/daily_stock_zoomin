# -*- coding: utf-8 -*-
"""Incremental daily OHLCV history synchronization and 300-day prefetch helpers.

Keeps a local SQLite copy in ``stock_daily`` up to date by fetching only the
latest few bars (with a short overlap window) when sufficient local history
already exists, recomputing rolling indicators (MA5/MA10/MA20/volume_ratio)
across the merged series, and automatically falling back to a full fetch if a
dividend/split adjustment drift is detected on overlapping dates.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd

logger = logging.getLogger(__name__)

INCREMENTAL_MIN_LOCAL_BARS = 20
INCREMENTAL_MAX_GAP_DAYS = 14
INCREMENTAL_OVERLAP_CALENDAR_DAYS = 5
INCREMENTAL_PRICE_DRIFT_TOLERANCE = 0.005  # 0.5%
INCREMENTAL_INDICATOR_TAIL_BARS = 25
DEFAULT_HISTORY_PREFETCH_DAYS = 300
# Allow ~35 calendar days slack for holidays/weekends at the start of a 300-day window.
_PREFETCH_COVERAGE_SLACK_DAYS = 35


def _coerce_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        parsed = pd.to_datetime(value, errors="coerce")
        if pd.isna(parsed):
            return None
        return parsed.date()
    except Exception:
        return None


def _row_to_record(row: Any) -> Optional[Dict[str, Any]]:
    if isinstance(row, dict):
        rec = dict(row)
    elif hasattr(row, "to_dict") and callable(row.to_dict):
        rec = dict(row.to_dict())
    else:
        rec = {
            col: getattr(row, col, None)
            for col in (
                "date",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
                "pct_chg",
                "ma5",
                "ma10",
                "ma20",
                "volume_ratio",
                "data_source",
            )
        }
    row_date = _coerce_date(rec.get("date"))
    if row_date is None:
        return None
    rec["date"] = row_date
    return rec


def normalize_local_rows(local_rows: Any) -> List[Dict[str, Any]]:
    """Safely convert ORM rows or dicts into date-sorted plain records."""
    if not isinstance(local_rows, (list, tuple)):
        return []
    records: Dict[date, Dict[str, Any]] = {}
    for row in local_rows:
        rec = _row_to_record(row)
        if rec is not None:
            records[rec["date"]] = rec
    return [records[d] for d in sorted(records)]


def compute_incremental_start_date(
    local_rows: Any,
    target_date: date,
    *,
    min_local_bars: int = INCREMENTAL_MIN_LOCAL_BARS,
    max_gap_days: int = INCREMENTAL_MAX_GAP_DAYS,
    overlap_calendar_days: int = INCREMENTAL_OVERLAP_CALENDAR_DAYS,
) -> Optional[date]:
    """Return narrow incremental ``start_date`` if local cache qualifies, else ``None``."""
    records = normalize_local_rows(local_rows)
    if len(records) < min_local_bars:
        return None

    local_latest = records[-1]["date"]
    gap_days = (target_date - local_latest).days
    if gap_days <= 0 or gap_days > max_gap_days:
        return None

    return local_latest - timedelta(days=max(1, int(overlap_calendar_days)))


def detect_adjustment_drift(
    local_rows: Any,
    fetched_df: Optional[pd.DataFrame],
    *,
    tolerance: float = INCREMENTAL_PRICE_DRIFT_TOLERANCE,
) -> bool:
    """Return True if overlapping dates show close-price drift (e.g. split/dividend)."""
    if fetched_df is None or fetched_df.empty or "date" not in fetched_df.columns or "close" not in fetched_df.columns:
        return False

    records = normalize_local_rows(local_rows)
    if not records:
        return False
    local_close_by_date: Dict[date, float] = {}
    for rec in records:
        close_val = rec.get("close")
        if close_val is not None:
            try:
                fval = float(close_val)
                if fval > 0:
                    local_close_by_date[rec["date"]] = fval
            except (TypeError, ValueError):
                continue

    for row in fetched_df.to_dict(orient="records"):
        row_date = _coerce_date(row.get("date"))
        if row_date is None or row_date not in local_close_by_date:
            continue
        remote_close_raw = row.get("close")
        if remote_close_raw is None:
            continue
        try:
            remote_close = float(remote_close_raw)
        except (TypeError, ValueError):
            continue
        local_close = local_close_by_date[row_date]
        if local_close <= 0 or remote_close <= 0:
            continue
        rel_diff = abs(remote_close - local_close) / local_close
        if rel_diff > tolerance:
            logger.warning(
                "[IncrementalSync] Adjustment drift detected on %s (local=%.4f, remote=%.4f, diff=%.2f%%); falling back to full fetch",
                row_date.isoformat(),
                local_close,
                remote_close,
                rel_diff * 100.0,
            )
            return True
    return False


def merge_and_recompute_indicators(
    local_rows: Any,
    fetched_df: pd.DataFrame,
    *,
    tail_only: bool = True,
    indicator_lookback: int = INCREMENTAL_INDICATOR_TAIL_BARS,
) -> pd.DataFrame:
    """Merge local tail bars with incremental remote bars and recompute rolling indicators."""
    records = normalize_local_rows(local_rows)
    tail_records = records[-indicator_lookback:] if indicator_lookback > 0 else records

    merged_by_date: Dict[date, Dict[str, Any]] = {rec["date"]: dict(rec) for rec in tail_records}
    fetched_min_date: Optional[date] = None

    for row in fetched_df.to_dict(orient="records"):
        rec = _row_to_record(row)
        if rec is None:
            continue
        merged_by_date[rec["date"]] = rec
        if fetched_min_date is None or rec["date"] < fetched_min_date:
            fetched_min_date = rec["date"]

    if not merged_by_date:
        return fetched_df.copy()

    ordered_dates = sorted(merged_by_date)
    merged_df = pd.DataFrame([merged_by_date[d] for d in ordered_dates])

    for col in ("open", "high", "low", "close", "volume", "amount", "pct_chg"):
        if col in merged_df.columns:
            merged_df[col] = pd.to_numeric(merged_df[col], errors="coerce")

    if "close" in merged_df.columns:
        merged_df["ma5"] = merged_df["close"].rolling(window=5, min_periods=1).mean().round(2)
        merged_df["ma10"] = merged_df["close"].rolling(window=10, min_periods=1).mean().round(2)
        merged_df["ma20"] = merged_df["close"].rolling(window=20, min_periods=1).mean().round(2)
        computed_pct = (merged_df["close"].pct_change() * 100.0).round(2)
        if "pct_chg" not in merged_df.columns:
            merged_df["pct_chg"] = computed_pct.fillna(0.0)
        else:
            merged_df["pct_chg"] = merged_df["pct_chg"].fillna(computed_pct).fillna(0.0)

    if "volume" in merged_df.columns:
        avg_vol_5 = merged_df["volume"].rolling(window=5, min_periods=1).mean()
        merged_df["volume_ratio"] = (merged_df["volume"] / avg_vol_5.shift(1)).fillna(1.0).round(2)

    if tail_only and fetched_min_date is not None:
        merged_df = merged_df[merged_df["date"] >= fetched_min_date].reset_index(drop=True)
    else:
        merged_df = merged_df.reset_index(drop=True)

    return merged_df


def needs_history_prefetch(
    local_rows: Any,
    target_date: date,
    *,
    lookback_days: int = DEFAULT_HISTORY_PREFETCH_DAYS,
) -> bool:
    """Return True if local DB does not yet cover the requested lookback window."""
    records = normalize_local_rows(local_rows)
    if not records:
        return True
    earliest_needed = target_date - timedelta(days=max(1, int(lookback_days) - _PREFETCH_COVERAGE_SLACK_DAYS))
    return records[0]["date"] > earliest_needed


def prefetch_stock_history(
    db: Any,
    fetcher_manager: Any,
    stock_codes: Sequence[str],
    *,
    lookback_days: int = DEFAULT_HISTORY_PREFETCH_DAYS,
    target_date: Optional[date] = None,
    force: bool = False,
    resolve_target_date: Optional[Callable[[str], date]] = None,
    filter_closed_bars: Optional[Callable[[pd.DataFrame, date], pd.DataFrame]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Pre-populate local ``stock_daily`` with ``lookback_days`` of history for all stocks.

    Stocks that already cover the requested lookback window are skipped unless
    ``force=True``. Failures on one stock do not abort remaining stocks.
    """
    results: Dict[str, Dict[str, Any]] = {}
    days_window = max(30, int(lookback_days))

    for raw_code in stock_codes:
        code = str(raw_code or "").strip()
        if not code:
            continue
        effective_end = (
            target_date
            if target_date is not None
            else (resolve_target_date(code) if callable(resolve_target_date) else date.today())
        )
        start_dt = effective_end - timedelta(days=days_window)
        try:
            existing_rows = db.get_data_range(code, start_dt, effective_end) if hasattr(db, "get_data_range") else []
            if not force and not needs_history_prefetch(existing_rows, effective_end, lookback_days=days_window):
                logger.info(
                    "[HistoryPrefetch] %s already covers ~%dd history (%d bars), skipping",
                    code,
                    days_window,
                    len(normalize_local_rows(existing_rows)),
                )
                results[code] = {"status": "skipped", "saved": 0, "total_bars": len(normalize_local_rows(existing_rows))}
                continue

            logger.info(
                "[HistoryPrefetch] Fetching %s history: %s ~ %s (%d calendar days)",
                code,
                start_dt.isoformat(),
                effective_end.isoformat(),
                days_window,
            )
            df, source_name = fetcher_manager.get_daily_data(
                code,
                start_date=start_dt.isoformat(),
                end_date=effective_end.isoformat(),
            )
            if df is None or df.empty:
                logger.warning("[HistoryPrefetch] %s returned empty data", code)
                results[code] = {"status": "empty", "saved": 0}
                continue

            if callable(filter_closed_bars):
                df = filter_closed_bars(df, effective_end)
                if df is None or df.empty:
                    results[code] = {"status": "empty", "saved": 0}
                    continue

            saved_count = db.save_daily_data(df, code, source_name)
            logger.info(
                "[HistoryPrefetch] %s saved %d new bars (fetched=%d, source=%s)",
                code,
                saved_count,
                len(df),
                source_name,
            )
            results[code] = {
                "status": "ok",
                "saved": saved_count,
                "fetched": len(df),
                "source": source_name,
            }
        except Exception as exc:
            logger.warning("[HistoryPrefetch] %s failed: %s", code, exc)
            results[code] = {"status": "error", "error": str(exc)}

    return results
