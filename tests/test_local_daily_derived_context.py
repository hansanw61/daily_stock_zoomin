# -*- coding: utf-8 -*-
"""Regression tests for local-daily-derived chip, technical, and quote context."""

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd

from data_provider.base import DataFetcherManager
from data_provider.cyq_calculator import compute_cyq_chip_distribution
from data_provider.realtime_types import ChipDistribution, RealtimeSource, get_chip_circuit_breaker
from data_provider.yfinance_fetcher import YfinanceFetcher
from src.core.pipeline import StockAnalysisPipeline
from src.services.analysis_context_builder import (
    AnalysisContextBuilder,
    ContextFieldStatus,
    PipelineAnalysisArtifacts,
)
from src.stock_analyzer import TrendStatus, TrendAnalysisResult


def _make_bars_df(days: int = 40, *, start_price: float = 100.0, step: float = 0.5) -> pd.DataFrame:
    base = date(2026, 9, 1)
    rows = []
    for i in range(days):
        close = start_price + i * step
        rows.append(
            {
                "date": (base + timedelta(days=i)).isoformat(),
                "open": close - 0.3,
                "high": close + 0.8,
                "low": close - 0.8,
                "close": close,
                "volume": 1_000_000.0,
            }
        )
    return pd.DataFrame(rows)


def test_cyq_calculator_accuracy_and_guards() -> None:
    # 1. Uptrend produces high profit_ratio
    up_df = _make_bars_df(60, start_price=100.0, step=0.6)
    up_chip = compute_cyq_chip_distribution(up_df, shares=50_000_000.0, code="2317.TW", source="yfinance_cyq")
    assert up_chip is not None
    assert up_chip.source == "yfinance_cyq"
    assert up_chip.profit_ratio >= 0.7
    assert up_chip.avg_cost > 0
    assert up_chip.cost_90_low <= up_chip.avg_cost <= up_chip.cost_90_high
    assert 0.0 <= up_chip.concentration_90 <= 1.0

    # 2. Downtrend produces low profit_ratio
    down_df = _make_bars_df(60, start_price=150.0, step=-0.6)
    down_chip = compute_cyq_chip_distribution(down_df, shares=50_000_000.0, code="2317.TW")
    assert down_chip is not None
    assert down_chip.profit_ratio <= 0.3

    # 3. Flat limit bar (high == low) works without division by zero
    flat_df = _make_bars_df(25, start_price=50.0, step=0.0)
    flat_df["high"] = 50.0
    flat_df["low"] = 50.0
    flat_df["open"] = 50.0
    flat_chip = compute_cyq_chip_distribution(flat_df, shares=20_000_000.0, code="600519")
    assert flat_chip is not None
    assert flat_chip.avg_cost == 50.0

    # 4. Invalid shares or insufficient bars return None (never fabricate turnover)
    assert compute_cyq_chip_distribution(up_df, shares=None, code="2317.TW") is None
    assert compute_cyq_chip_distribution(up_df, shares=0.0, code="2317.TW") is None
    assert compute_cyq_chip_distribution(up_df.iloc[:10], shares=50_000_000.0, code="2317.TW") is None


def test_yfinance_realtime_quote_uses_yfinance_source_and_computes_turnover() -> None:
    fetcher = YfinanceFetcher()
    hist = pd.DataFrame(
        {
            "Open": [199.0, 200.0],
            "High": [202.0, 204.0],
            "Low": [198.0, 199.0],
            "Close": [200.0, 203.0],
            "Volume": [5_000_000, 10_000_000],
        },
        index=pd.to_datetime(["2026-12-17", "2026-12-18"]),
    )
    fake_ticker = SimpleNamespace(
        fast_info=SimpleNamespace(
            lastPrice=203.0,
            previousClose=200.0,
            open=200.0,
            dayHigh=204.0,
            dayLow=199.0,
            lastVolume=10_000_000,
            marketCap=2_000_000_000_000.0,
        ),
        info={
            "shortName": "Hon Hai",
            "currency": "TWD",
            "quoteType": "EQUITY",
            "floatShares": 10_000_000_000.0,
            "trailingPE": 15.2,
            "priceToBook": 1.8,
        },
        history=lambda *a, **k: hist,
    )

    with patch("yfinance.Ticker", return_value=fake_ticker):
        quote = fetcher.get_realtime_quote("2317.TW")

    assert quote is not None
    assert quote.source == RealtimeSource.YFINANCE
    assert quote.turnover_rate == 0.1  # 10M / 10B * 100 = 0.1%


def test_yfinance_chip_distribution_uses_local_db_first_and_skips_etf() -> None:
    fetcher = YfinanceFetcher()
    fetcher._cache_ticker_meta("2317.TW", {"quoteType": "EQUITY", "floatShares": 50_000_000.0})
    fetcher._cache_ticker_meta("0050.TW", {"quoteType": "ETF", "floatShares": 100_000_000.0})

    df = _make_bars_df(35, start_price=200.0, step=0.4)
    fake_bars = [SimpleNamespace(to_dict=lambda row=row: dict(row)) for _, row in df.iterrows()]

    with (
        patch("src.storage.get_db", return_value=MagicMock()),
        patch("src.services.history_loader._select_best_bars", return_value=("2317.TW", fake_bars)),
        patch.object(fetcher, "get_daily_data", side_effect=AssertionError("Must not hit network when DB has bars")),
    ):
        chip = fetcher.get_chip_distribution("2317.TW")

    assert chip is not None
    assert chip.source == "yfinance_cyq"
    assert fetcher.get_chip_distribution("0050.TW") is None


def test_manager_chip_routing_skips_cn_only_and_uses_local_cyq_fallback() -> None:
    get_chip_circuit_breaker().reset()

    cn_provider = MagicMock()
    cn_provider.name = "AkshareFetcher"
    cn_provider.priority = 1
    cn_provider.get_chip_distribution.return_value = None

    yf_provider = MagicMock()
    yf_provider.name = "YfinanceFetcher"
    yf_provider.priority = 4
    yf_chip = ChipDistribution(
        code="2317.TW",
        date="2026-12-18",
        source="yfinance_cyq",
        profit_ratio=0.72,
        avg_cost=205.0,
        concentration_90=0.09,
    )
    yf_provider.get_chip_distribution.return_value = yf_chip

    manager = DataFetcherManager(fetchers=[cn_provider, yf_provider])
    with patch("src.config.get_config", return_value=SimpleNamespace(enable_chip_distribution=True)):
        got = manager.get_chip_distribution("2317.TW")

    assert got is yf_chip
    cn_provider.get_chip_distribution.assert_not_called()
    yf_provider.get_chip_distribution.assert_called_once_with("2317.TW")

    # Local CYQ fallback when CN provider returns None but inferred_shares is available
    df = _make_bars_df(35, start_price=100.0, step=0.3)
    fake_bars = [SimpleNamespace(to_dict=lambda row=row: dict(row)) for _, row in df.iterrows()]
    yf_provider.get_chip_distribution.return_value = None

    with (
        patch("src.config.get_config", return_value=SimpleNamespace(enable_chip_distribution=True)),
        patch("src.storage.get_db", return_value=MagicMock()),
        patch("src.services.history_loader._select_best_bars", return_value=("600519", fake_bars)),
    ):
        fallback_chip = manager.get_chip_distribution("600519", inferred_shares=50_000_000.0)

    assert fallback_chip is not None
    assert fallback_chip.source == "local_cyq"


def test_technical_block_has_local_source_and_pipeline_fallbacks() -> None:
    trend = TrendAnalysisResult(
        code="2317.TW",
        trend_status=TrendStatus.BULL,
        ma5=218.0,
        ma10=216.0,
        ma20=215.0,
        ma60=210.0,
        current_price=219.5,
    )
    artifacts = PipelineAnalysisArtifacts(
        code="2317.TW",
        stock_name="鴻海",
        market="tw",
        phase=None,
        base_context={"date": "2026-12-18", "today": {"close": 219.5}, "yesterday": {"close": 217.0}},
        enhanced_context={},
        realtime_quote=None,
        trend_result=trend,
        chip_data=None,
        fundamental_context=None,
        news_context=None,
        news_result_count=None,
        metadata={"chip_not_supported": False},
    )
    pack = AnalysisContextBuilder.build(artifacts)
    tech_block = pack.blocks["technical"]
    assert tech_block.status == ContextFieldStatus.AVAILABLE
    assert tech_block.source == "local_daily_bars"
    assert tech_block.items["trend_result"].source == "local_daily_bars"

    # Pipeline helper checks: chip_not_supported for ETF/index, and daily-close fallback quote
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace(enable_chip_distribution=True)
    assert pipeline._is_chip_distribution_not_supported("0050.TW", market="tw", is_index=False, realtime_quote=SimpleNamespace(quote_type="ETF")) is True
    assert pipeline._is_chip_distribution_not_supported("sh000300", market="cn", is_index=True) is True
    assert pipeline._is_chip_distribution_not_supported("2317.TW", market="tw", is_index=False, realtime_quote=SimpleNamespace(quote_type="EQUITY")) is False

    pipeline.db = MagicMock()
    pipeline.db.get_data_range.return_value = [
        SimpleNamespace(date=date(2026, 12, 17), open=215.0, high=218.0, low=214.0, close=217.0, volume=1000, amount=217000, pct_chg=0.9),
        SimpleNamespace(date=date(2026, 12, 18), open=217.0, high=220.0, low=216.0, close=219.5, volume=1200, amount=263400, pct_chg=None),
    ]
    quote = pipeline._build_daily_close_fallback_quote(
        code="2317.TW",
        stock_name="鴻海",
        market="tw",
        fallback_from="realtime_unavailable",
    )
    assert quote is not None
    assert quote.source == RealtimeSource.DAILY_CLOSE
    assert quote.price == 219.5
    assert quote.pre_close == 217.0
    assert quote.fallback_from == "realtime_unavailable"
