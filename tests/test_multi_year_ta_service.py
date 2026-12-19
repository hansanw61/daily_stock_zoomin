# -*- coding: utf-8 -*-
"""Offline unit tests for multi-year technical analysis service and API endpoint."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from api.v1.endpoints.stocks import router as stocks_router
from src.services.multi_year_ta_service import (
    _apply_conservative_guardrail,
    _compute_causal_indicators,
    _compute_dimension_scores_vectorized,
    analyze_multi_year_ta,
    evaluate_technical_consensus,
    load_multi_year_daily_bars,
    run_signal_backtest,
)


def _make_ohlcv_df(closes: np.ndarray, volumes: np.ndarray | None = None, start: date = date(2020, 1, 2)) -> pd.DataFrame:
    n = len(closes)
    dates = [start + timedelta(days=i) for i in range(n)]
    opens = closes * 0.995
    highs = closes * 1.01
    lows = closes * 0.99
    if volumes is None:
        volumes = np.full(n, 1_000_000.0)
    return pd.DataFrame(
        {
            "date": dates,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
        }
    )


def test_uptrend_downtrend_sideways_ratings():
    # Steady 5-year uptrend
    n = 900
    up_closes = 100.0 * np.exp(np.linspace(0.0, 0.9, n))
    up_vols = np.linspace(1_000_000.0, 2_200_000.0, n)
    up_res = evaluate_technical_consensus(_make_ohlcv_df(up_closes, up_vols), years=5, conservative=False)
    assert up_res["rating"] in ("buy", "strong_buy")
    assert up_res["score"] >= 60.0
    assert up_res["risk_plan"]["stop_loss"] < up_res["risk_plan"]["latest_close"]
    assert up_res["risk_plan"]["take_profit_2r"] > up_res["risk_plan"]["latest_close"]

    # Steady downtrend
    down_closes = 250.0 * np.exp(np.linspace(0.0, -0.9, n))
    down_vols = np.linspace(1_000_000.0, 2_200_000.0, n)
    down_res = evaluate_technical_consensus(_make_ohlcv_df(down_closes, down_vols), years=5, conservative=True)
    assert down_res["rating"] in ("sell", "strong_sell")
    assert down_res["score"] <= 40.0

    # Sideways oscillation around 100
    t = np.linspace(0.0, 40.0 * np.pi, n)
    flat_closes = 100.0 + 3.0 * np.sin(t)
    flat_res = evaluate_technical_consensus(_make_ohlcv_df(flat_closes), years=5, conservative=True)
    assert 30.0 <= flat_res["score"] <= 70.0
    assert flat_res["rating"] in ("neutral", "buy", "sell")


def test_conservative_guardrail_downgrades():
    # Below MA240 downgrades strong_buy -> buy
    r1, trig1, notes1 = _apply_conservative_guardrail("strong_buy", 95.0, 100.0, 2.0, conservative=True)
    assert r1 == "buy"
    assert trig1 is True
    assert len(notes1) == 1

    # High MA20 bias > 8% downgrades strong_buy -> buy
    r2, trig2, _ = _apply_conservative_guardrail("strong_buy", 110.0, 95.0, 9.5, conservative=True)
    assert r2 == "buy"
    assert trig2 is True

    # Very high MA20 bias > 12% downgrades buy -> neutral (and strong_buy -> neutral)
    r3, trig3, notes3 = _apply_conservative_guardrail("strong_buy", 120.0, 95.0, 14.0, conservative=True)
    assert r3 == "neutral"
    assert trig3 is True
    assert len(notes3) == 2

    # Standard mode skips guardrail
    r4, trig4, notes4 = _apply_conservative_guardrail("strong_buy", 90.0, 100.0, 15.0, conservative=False)
    assert r4 == "strong_buy"
    assert trig4 is False
    assert notes4 == []


def test_no_lookahead_bias():
    n = 600
    rng = np.random.default_rng(42)
    steps = rng.normal(0.0005, 0.015, n)
    closes = 100.0 * np.exp(np.cumsum(steps))
    df_orig = _make_ohlcv_df(closes)

    # Severely shock future bars after index t=400
    cutoff = 400
    shocked_closes = closes.copy()
    shocked_closes[cutoff + 1 :] = shocked_closes[cutoff + 1 :] * 5.0
    df_shocked = _make_ohlcv_df(shocked_closes)

    ind_a = _compute_causal_indicators(df_orig, years=3)
    ind_b = _compute_causal_indicators(df_shocked, years=3)
    scores_a = _compute_dimension_scores_vectorized(ind_a)
    scores_b = _compute_dimension_scores_vectorized(ind_b)

    for key in ("trend", "momentum", "volume", "volatility_risk", "long_term_position", "total"):
        np.testing.assert_allclose(
            scores_a[key][: cutoff + 1],
            scores_b[key][: cutoff + 1],
            rtol=0.0,
            atol=1e-12,
        )


def test_backtest_summary_and_buy_and_hold():
    n = 500
    closes = 100.0 * np.exp(np.linspace(0.0, 0.5, n))
    df = _make_ohlcv_df(closes)
    bt = run_signal_backtest(df, years=3, conservative=True)

    assert bt["evaluated_days"] > 0
    assert bt["buy_and_hold_return_pct"] > 0.0
    assert len(bt["by_rating"]) == 5
    total_signals = sum(item["total_signals"] for item in bt["by_rating"])
    assert total_signals == bt["evaluated_days"]

    # Every rating row has all 4 horizons
    for row in bt["by_rating"]:
        assert [h["horizon_days"] for h in row["horizons"]] == [1, 5, 10, 20]


def test_load_multi_year_bars_uses_fetcher_when_cache_empty():
    df_mock = _make_ohlcv_df(100.0 + np.arange(120, dtype=float) * 0.2)

    class _FakeDb:
        def __init__(self):
            self.saved = False

        def get_data_range(self, code, start_date, end_date):
            return []

        def save_daily_data(self, df, code, data_source="Unknown"):
            self.saved = True
            return len(df)

    class _FakeFetcher:
        def get_daily_data(self, code, start_date=None, end_date=None):
            return df_mock

    fake_db = _FakeDb()
    out_df, source = load_multi_year_daily_bars("2317.TW", years=5, db=fake_db, fetcher=_FakeFetcher())
    assert source == "YfinanceFetcher"
    assert len(out_df) == 120
    assert fake_db.saved is True


def test_fastapi_multi_year_ta_endpoint():
    app = FastAPI()
    app.include_router(stocks_router, prefix="/api/v1/stocks")
    client = TestClient(app)

    sample_df = _make_ohlcv_df(100.0 * np.exp(np.linspace(0.0, 0.4, 400)))
    sample_result = analyze_multi_year_ta("2317.TW", years=5, conservative=True, df=sample_df)

    with patch("api.v1.endpoints.stocks.analyze_multi_year_ta", return_value=sample_result):
        resp = client.get("/api/v1/stocks/2317.TW/multi-year-ta?years=5&conservative=true")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["stock_code"] == "2317.TW"
        assert payload["years"] == 5
        assert len(payload["dimensions"]) == 5
        assert len(payload["backtest"]["by_rating"]) == 5

    # Invalid years parameter -> 422
    resp_invalid = client.get("/api/v1/stocks/2317.TW/multi-year-ta?years=0")
    assert resp_invalid.status_code == 422

    # Insufficient data -> 404
    with patch(
        "api.v1.endpoints.stocks.analyze_multi_year_ta",
        side_effect=ValueError("Insufficient historical data for BAD.TW: got 10 bars, need at least 60"),
    ):
        resp_404 = client.get("/api/v1/stocks/BAD.TW/multi-year-ta")
        assert resp_404.status_code == 404
        assert resp_404.json()["detail"]["error"] == "not_found"
