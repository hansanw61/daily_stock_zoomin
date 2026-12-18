# -*- coding: utf-8 -*-
"""Offline unit tests for incremental daily history sync and 300-day prefetch."""

from datetime import date, timedelta
from unittest.mock import MagicMock

import pandas as pd

from src.core.pipeline import StockAnalysisPipeline
from src.services.incremental_history_sync import (
    compute_incremental_start_date,
    detect_adjustment_drift,
    merge_and_recompute_indicators,
    needs_history_prefetch,
    prefetch_stock_history,
)


def _make_bars(start: date, count: int, base_close: float = 100.0) -> list[dict]:
    rows = []
    for idx in range(count):
        d = start + timedelta(days=idx)
        close = round(base_close + idx * 1.5, 2)
        rows.append(
            {
                "date": d,
                "open": close - 0.5,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
                "volume": 10000 + idx * 500,
                "amount": close * (10000 + idx * 500),
                "pct_chg": 0.0 if idx == 0 else round(((close - (base_close + (idx - 1) * 1.5)) / (base_close + (idx - 1) * 1.5)) * 100.0, 2),
                "data_source": "YfinanceFetcher",
            }
        )
    return rows


def test_compute_incremental_start_date_boundaries() -> None:
    start = date(2026, 10, 1)
    rows_25 = _make_bars(start, 25)  # ends 2026-10-25
    target = date(2026, 10, 27)

    # Qualifies: >= 20 bars and gap = 2 days (<= 14)
    assert compute_incremental_start_date(rows_25, target) == date(2026, 10, 20)

    # Too few local bars (< 20)
    assert compute_incremental_start_date(_make_bars(start, 10), target) is None

    # Gap too large (> 14 days)
    assert compute_incremental_start_date(rows_25, date(2026, 11, 20)) is None

    # Already up to date (gap <= 0)
    assert compute_incremental_start_date(rows_25, date(2026, 10, 25)) is None


def test_merge_and_recompute_indicators_matches_full_series() -> None:
    full_rows = _make_bars(date(2026, 10, 1), 30, base_close=200.0)
    full_df = pd.DataFrame(full_rows)
    expected_ma5 = full_df["close"].rolling(window=5, min_periods=1).mean().round(2)
    expected_ma10 = full_df["close"].rolling(window=10, min_periods=1).mean().round(2)
    expected_ma20 = full_df["close"].rolling(window=20, min_periods=1).mean().round(2)
    expected_vr = (full_df["volume"] / full_df["volume"].rolling(window=5, min_periods=1).mean().shift(1)).fillna(1.0).round(2)

    local_rows = full_rows[:25]
    # Incremental fetch overlaps 5 days (indices 20..24) and adds 5 new days (indices 25..29)
    remote_df = pd.DataFrame(full_rows[20:])

    merged_tail = merge_and_recompute_indicators(local_rows, remote_df, tail_only=True)
    assert len(merged_tail) == 10
    assert list(merged_tail["ma5"]) == list(expected_ma5.iloc[20:])
    assert list(merged_tail["ma10"]) == list(expected_ma10.iloc[20:])
    assert list(merged_tail["ma20"]) == list(expected_ma20.iloc[20:])
    assert list(merged_tail["volume_ratio"]) == list(expected_vr.iloc[20:])


def test_detect_adjustment_drift_triggers_on_split_or_dividend() -> None:
    local_rows = _make_bars(date(2026, 10, 1), 25, base_close=100.0)
    # No drift
    ok_remote = pd.DataFrame(local_rows[-3:])
    assert detect_adjustment_drift(local_rows, ok_remote) is False

    # 10% split/dividend adjustment on overlapping close
    drifted = [dict(r) for r in local_rows[-3:]]
    drifted[0]["close"] = round(drifted[0]["close"] * 0.9, 2)
    assert detect_adjustment_drift(local_rows, pd.DataFrame(drifted)) is True


def test_pipeline_fetch_uses_incremental_and_falls_back_on_drift() -> None:
    full_rows = _make_bars(date(2026, 10, 1), 28, base_close=500.0)
    local_rows = full_rows[:25]  # ends 2026-10-25
    target = date(2026, 10, 28)

    # Case 1: Clean incremental fetch
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.db = MagicMock()
    pipeline.db.has_today_data.return_value = False
    pipeline.db.get_latest_data.return_value = local_rows
    pipeline.db.save_daily_data.return_value = 3
    pipeline.fetcher_manager = MagicMock()
    pipeline.fetcher_manager.get_stock_name.return_value = "台積電"
    pipeline._resolve_resume_target_date = MagicMock(return_value=target)
    pipeline._filter_closed_daily_bars = lambda df, _d: df
    pipeline.fetcher_manager.get_daily_data.return_value = (pd.DataFrame(full_rows[20:]), "YfinanceFetcher")

    ok, err = pipeline.fetch_and_save_stock_data("2330.TW", force_refresh=False)
    assert (ok, err) == (True, None)
    pipeline.fetcher_manager.get_daily_data.assert_called_once_with(
        "2330.TW",
        start_date="2026-10-20",
        end_date="2026-10-28",
    )

    # Case 2: Drift detected -> falls back to full days=30 fetch
    drifted_inc = [dict(r) for r in full_rows[20:]]
    drifted_inc[0]["close"] = round(drifted_inc[0]["close"] * 0.5, 2)
    pipeline.fetcher_manager.get_daily_data.reset_mock()
    pipeline.fetcher_manager.get_daily_data.side_effect = [
        (pd.DataFrame(drifted_inc), "YfinanceFetcher"),
        (pd.DataFrame(full_rows), "YfinanceFetcher"),
    ]

    ok2, err2 = pipeline.fetch_and_save_stock_data("2330.TW", force_refresh=False)
    assert (ok2, err2) == (True, None)
    assert pipeline.fetcher_manager.get_daily_data.call_count == 2
    assert pipeline.fetcher_manager.get_daily_data.call_args_list[1].kwargs["days"] == 240


def test_prefetch_stock_history_300_days_skips_covered_and_fetches_missing() -> None:
    target = date(2026, 12, 11)
    covered_rows = _make_bars(target - timedelta(days=295), 200)
    short_rows = _make_bars(target - timedelta(days=50), 35)

    assert needs_history_prefetch(covered_rows, target, lookback_days=300) is False
    assert needs_history_prefetch(short_rows, target, lookback_days=300) is True

    db = MagicMock()
    db.get_data_range.side_effect = lambda code, s, e: covered_rows if code == "2330.TW" else short_rows
    db.save_daily_data.return_value = 180

    fetcher = MagicMock()
    fetcher.get_daily_data.return_value = (pd.DataFrame(covered_rows), "YfinanceFetcher")

    summary = prefetch_stock_history(
        db,
        fetcher,
        ["2330.TW", "2354.TW"],
        lookback_days=300,
        target_date=target,
    )

    assert summary["2330.TW"]["status"] == "skipped"
    assert summary["2354.TW"]["status"] == "ok"
    assert summary["2354.TW"]["saved"] == 180
    fetcher.get_daily_data.assert_called_once_with(
        "2354.TW",
        start_date=(target - timedelta(days=300)).isoformat(),
        end_date=target.isoformat(),
    )
