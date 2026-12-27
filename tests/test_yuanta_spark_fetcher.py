# -*- coding: utf-8 -*-
"""Offline unit tests for YuantaSparkFetcher, TW yfinance isolation, and quant news skip."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from data_provider.base import DataFetcherManager, DataFetchError, DataSourceUnavailableError
from data_provider.realtime_types import RealtimeSource
from data_provider.yuanta_spark_fetcher import (
    YuantaSparkFetcher,
    _YuantaSparkSession,
    _is_login_success,
    _parse_date_str,
    _parse_tw_symbol,
    _split_date_chunks,
    reset_shared_sessions,
)
from src.quant_factors import compute_quant_factors


class _FakeEvent:
    def __init__(self) -> None:
        self._handlers = []

    def __iadd__(self, handler):
        self._handlers.append(handler)
        return self

    def emit(self, int_mark, dw_index, str_index, obj_handle, obj_value):
        for handler in list(self._handlers):
            handler(int_mark, dw_index, str_index, obj_handle, obj_value)


class _FakeQuote:
    def __init__(self) -> None:
        self.MarketType = None
        self.StockCode = ""


class _FakeTrader:
    """In-memory mock of YuantaSparkAPITrader matching official YuantaSparkAPI.dll signatures."""

    def __init__(
        self,
        *,
        login_code="0001",
        login_count=1,
        login_message="OK",
        kline_items=None,
        quote_items=None,
        omit_login_event=False,
        emit_login_error_dw=None,
        emit_login_error_msg="",
        reject_kline=False,
    ) -> None:
        self.OnResponse = _FakeEvent()
        self.login_code = login_code
        self.login_count = login_count
        self.login_message = login_message
        self.kline_items = kline_items if kline_items is not None else []
        self.quote_items = quote_items if quote_items is not None else []
        self.omit_login_event = omit_login_event
        self.emit_login_error_dw = emit_login_error_dw
        self.emit_login_error_msg = emit_login_error_msg
        self.reject_kline = reject_kline

        self.opened_env = None
        self.login_args = None
        self.kline_calls = []
        self.quote_calls = []
        self.logged_out = False
        self.closed = False

    def SetLogType(self, mode):
        self.log_type = mode

    def Open(self, env_mode):
        self.opened_env = env_mode
        # Official OnResponse_IO_Spec: intMark=0, dwIndex=1 means Connect.
        self.OnResponse.emit(0, 1, "", None, "Connected")

    def Login(self, *args):
        self.login_args = args
        if self.emit_login_error_dw is not None:
            self.OnResponse.emit(1, self.emit_login_error_dw, "", None, self.emit_login_error_msg)
            return True
        if not self.omit_login_event:
            payload = SimpleNamespace(
                LoginStatus=SimpleNamespace(
                    MsgCode=self.login_code,
                    MsgContent=self.login_message,
                    Count=self.login_count,
                )
            )
            self.OnResponse.emit(1, 0, "Login", None, payload)
        return True

    def GetKLine(self, account, kline_type, market_type, stock_code, s_date, e_date, lng):
        self.kline_calls.append((account, kline_type, market_type, stock_code, s_date, e_date, lng))
        if self.reject_kline:
            return False
        payload = SimpleNamespace(StockCode=stock_code, KLineList=list(self.kline_items))
        self.OnResponse.emit(1, 0, "GetKLine", None, payload)
        return True

    def GetWatchListAll(self, account, quote_list, lng):
        self.quote_calls.append((account, quote_list, lng))
        payload = SimpleNamespace(QueryWatchList=list(self.quote_items))
        self.OnResponse.emit(1, 0, "GetWatchListAll", None, payload)
        return True

    def LogOut(self):
        self.logged_out = True

    def Close(self):
        self.closed = True


def _fake_sdk_types():
    return {
        "KLineType": SimpleNamespace(日線="DAY_ENUM"),
        "Quote": _FakeQuote,
        "enumEnvironmentMode": SimpleNamespace(PROD="PROD", UAT="UAT"),
        "enumLangType": SimpleNamespace(UTF8="UTF8", NORMAL="NORMAL"),
        "enumLogType": SimpleNamespace(COMMON="COMMON"),
        "enumMarketType": SimpleNamespace(TWSE="TWSE", TWOTC="TWOTC"),
    }


def _make_config(**overrides):
    defaults = dict(
        yt_account="S98871234567",
        yt_password="SuperSecretPassword!",
        yt_spark_dir="./yt_spark_api",
        yt_env_mode="PROD",
        yt_cert_path=None,
        yt_cert_password=None,
        yt_priority=1,
        yt_disable_tw_yfinance=True,
        yt_volume_unit_multiplier=1000,
        enable_realtime_quote=True,
        enable_chip_distribution=True,
        enable_fundamental_pipeline=True,
        fundamental_stage_timeout_seconds=10.0,
        fundamental_fetch_timeout_seconds=5.0,
        fundamental_retry_max=1,
        fundamental_retry_backoff_seconds=0.0,
        fundamental_cache_ttl_seconds=0,
        fundamental_cache_max_entries=16,
        realtime_cache_ttl=60,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _sample_kline_items(count: int = 80, start: date = date(2026, 7, 1)):
    items = []
    cur = start
    price = 180.0
    while len(items) < count:
        if cur.weekday() < 5:
            open_p = round(price, 2)
            close_p = round(price + (0.8 if len(items) % 3 else -0.5), 2)
            high_p = round(max(open_p, close_p) + 1.5, 2)
            low_p = round(min(open_p, close_p) - 1.2, 2)
            items.append(
                SimpleNamespace(
                    TimeStamp=SimpleNamespace(Year=cur.year, Month=cur.month, Day=cur.day),
                    OpenPrice=open_p,
                    HighPrice=high_p,
                    LowPrice=low_p,
                    ClosePrice=close_p,
                    DealVol=1000 + len(items) * 10,
                )
            )
            price = close_p
        cur += timedelta(days=1)
    return items


@pytest.fixture(autouse=True)
def _cleanup_sessions():
    yield
    reset_shared_sessions()


def test_parse_tw_symbol_and_non_tw_rejection():
    assert _parse_tw_symbol("2317.TW") == ("2317", "TSE")
    assert _parse_tw_symbol("6505.two") == ("6505", "OTC")
    assert _parse_tw_symbol("00878.TW") == ("00878", "TSE")
    assert _parse_tw_symbol("AAPL") is None
    assert _parse_tw_symbol("600519") is None
    assert _parse_tw_symbol("0700.HK") is None


def test_parse_date_str_handles_dotnet_datetime_and_locale_strings():
    assert _parse_date_str(SimpleNamespace(Year=2026, Month=12, Day=26)) == "2026-12-26"
    assert _parse_date_str("2026/12/26 上午 12:00:00") == "2026-12-26"
    assert _parse_date_str("2026-07-01") == "2026-07-01"
    assert _parse_date_str("20260701") == "2026-07-01"


def test_is_login_success_follows_official_status_codes():
    assert _is_login_success("0001", 1) is True
    assert _is_login_success("00001", 0) is True
    assert _is_login_success("0000", 0) is False
    assert _is_login_success("0000", 1) is False
    assert _is_login_success("0102", 0) is False
    assert _is_login_success("0112", 0) is False


def test_split_date_chunks_respects_360_day_limit():
    chunks = _split_date_chunks("2024-01-01", "2026-06-01", max_days=360)
    assert len(chunks) >= 3
    assert chunks[0][0] == "2024-01-01"
    assert chunks[-1][1] == "2026-06-01"
    for s, e in chunks:
        s_dt = date.fromisoformat(s)
        e_dt = date.fromisoformat(e)
        assert 0 <= (e_dt - s_dt).days <= 359


def test_fetch_daily_data_normalizes_volume_and_drives_quant_factors():
    items = _sample_kline_items(85)
    trader = _FakeTrader(kline_items=items)
    cfg = _make_config(yt_volume_unit_multiplier=1000)
    fetcher = YuantaSparkFetcher(config=cfg, trader_factory=lambda: (trader, _fake_sdk_types()))

    df = fetcher.get_daily_data("2317.TW", start_date="2026-07-01", end_date="2026-11-30")
    assert not df.empty
    assert trader.login_args == ("S98871234567", "SuperSecretPassword!")
    assert trader.kline_calls[0][1] == "DAY_ENUM"
    assert trader.kline_calls[0][2] == "TWSE"
    assert trader.kline_calls[0][3] == "2317"
    assert trader.kline_calls[0][4] == "2026/07/01"
    assert trader.kline_calls[0][6] == "UTF8"
    assert df.iloc[0]["volume"] == 1000 * 1000
    assert "pct_chg" in df.columns
    assert "amount" in df.columns

    # Verify quant factors needed by all 5 quant strategies compute cleanly without NaN.
    qf = compute_quant_factors(df, "2317.TW")
    assert qf.sufficient_data is True
    assert qf.boll_upper >= qf.boll_mid >= qf.boll_lower
    assert qf.donchian_high_20 is not None
    assert qf.roc_60_pct is not None
    assert qf.sharpe_60 is not None
    assert qf.vcp_contraction_ratio is not None
    assert qf.kdj_status != ""


def test_otc_symbol_routes_to_twotc_market_enum():
    trader = _FakeTrader(kline_items=_sample_kline_items(25))
    fetcher = YuantaSparkFetcher(config=_make_config(), trader_factory=lambda: (trader, _fake_sdk_types()))
    fetcher.get_daily_data("6505.TWO", start_date="2026-07-01", end_date="2026-08-31")
    assert trader.kline_calls[0][2] == "TWOTC"
    assert trader.kline_calls[0][3] == "6505"


def test_cert_login_uses_official_four_argument_order():
    trader = _FakeTrader(kline_items=_sample_kline_items(5))
    cfg = _make_config(yt_cert_path="C:/certs/yuanta.pfx", yt_cert_password="CertPass123")
    fetcher = YuantaSparkFetcher(config=cfg, trader_factory=lambda: (trader, _fake_sdk_types()))
    fetcher.get_daily_data("2317.TW", start_date="2026-07-01", end_date="2026-07-15")
    assert trader.login_args == ("C:/certs/yuanta.pfx", "CertPass123", "S98871234567", "SuperSecretPassword!")


def test_login_code_0000_fails_and_masks_secrets_with_cooldown():
    trader = _FakeTrader(
        login_code="0000",
        login_count=0,
        login_message="Certificate required for S98871234567 pwd=SuperSecretPassword!",
    )
    now = [100.0]
    cfg = _make_config()
    session = _YuantaSparkSession(
        YuantaSparkFetcher._build_runtime_config(cfg),
        trader_factory=lambda: (trader, _fake_sdk_types()),
        clock=lambda: now[0],
    )
    with pytest.raises(DataSourceUnavailableError) as exc_info:
        session.ensure_connected()
    msg = str(exc_info.value)
    assert "SuperSecretPassword!" not in msg
    assert "S98871234567" not in msg
    assert "YT_CERT_PATH" in msg
    assert session.in_cooldown() is True

    # Calling again during cooldown fails fast without retrying Login.
    with pytest.raises(DataSourceUnavailableError, match="cooldown"):
        session.ensure_connected()


def test_onresponse_error_dwindex_9_aborts_immediately_with_cert_hint():
    trader = _FakeTrader(emit_login_error_dw=9, emit_login_error_msg="Signature failed")
    cfg = _make_config()
    session = _YuantaSparkSession(
        YuantaSparkFetcher._build_runtime_config(cfg),
        trader_factory=lambda: (trader, _fake_sdk_types()),
    )
    with pytest.raises(DataSourceUnavailableError) as exc_info:
        session.ensure_connected()
    msg = str(exc_info.value)
    assert "dwIndex=9" in msg
    assert "YT_CERT_PATH" in msg


def test_login_timeout_raises_and_enters_cooldown():
    trader = _FakeTrader(omit_login_event=True)
    cfg = _make_config()
    rt = YuantaSparkFetcher._build_runtime_config(cfg)
    rt = rt.__class__(**{**rt.__dict__, "request_timeout_seconds": 0.05})
    session = _YuantaSparkSession(rt, trader_factory=lambda: (trader, _fake_sdk_types()))
    with pytest.raises(DataSourceUnavailableError, match="timeout"):
        session.ensure_connected()
    assert session.in_cooldown() is True


def test_realtime_quote_and_stock_name_cache():
    quote_item = SimpleNamespace(
        StkCode="2317",
        StkName="鴻海",
        DealPrice=205.0,
        OpenPrice=202.0,
        HighPrice=206.0,
        LowPrice=201.0,
        YstPrice=200.0,
        OpenRefPrice=200.0,
        TotalVol=52000,
    )
    trader = _FakeTrader(quote_items=[quote_item])
    fetcher = YuantaSparkFetcher(config=_make_config(), trader_factory=lambda: (trader, _fake_sdk_types()))

    quote = fetcher.get_realtime_quote("2317.TW")
    assert quote is not None
    assert quote.source == RealtimeSource.YUANTA_SPARK
    assert quote.market == "tw"
    assert quote.currency == "TWD"
    assert quote.name == "鴻海"
    assert quote.price == 205.0
    assert quote.change_amount == 5.0
    assert quote.change_pct == 2.5
    assert quote.volume == 52000 * 1000
    assert quote.amount == 205.0 * 52000 * 1000

    # Verify official Quote list + enumLangType.UTF8 arguments were passed.
    sent_account, sent_quotes, sent_lang = trader.quote_calls[0]
    assert sent_account == "S98871234567"
    assert sent_quotes[0].MarketType == "TWSE"
    assert sent_quotes[0].StockCode == "2317"
    assert sent_lang == "UTF8"

    # Cached Chinese name resolves without another network call.
    assert fetcher.get_stock_name("2317.TW", allow_network=False) == "鴻海"
    assert len(trader.quote_calls) == 1


def test_realtime_quote_closed_market_falls_back_to_ref_or_prev_close():
    quote_item = SimpleNamespace(
        StkCode="2317",
        StkName="鴻海",
        DealPrice=0.0,
        OpenPrice=0.0,
        HighPrice=0.0,
        LowPrice=0.0,
        YstPrice=200.0,
        OpenRefPrice=201.0,
        TotalVol=0,
    )
    trader = _FakeTrader(quote_items=[quote_item])
    fetcher = YuantaSparkFetcher(config=_make_config(), trader_factory=lambda: (trader, _fake_sdk_types()))
    quote = fetcher.get_realtime_quote("2317.TW")
    assert quote is not None
    assert quote.price == 201.0


def test_manager_blocks_all_yfinance_paths_for_tw_when_yuanta_mode_enabled():
    cfg = _make_config(yt_disable_tw_yfinance=True)
    yf_fetcher = MagicMock()
    yf_fetcher.name = "YfinanceFetcher"
    yf_fetcher.priority = 4

    yuanta_fetcher = MagicMock()
    yuanta_fetcher.name = "YuantaSparkFetcher"
    yuanta_fetcher.priority = 1
    yuanta_fetcher.is_available_for_request.return_value = True
    yuanta_fetcher.get_daily_data.side_effect = DataFetchError("yuanta down")
    yuanta_fetcher.get_realtime_quote.return_value = None
    yuanta_fetcher.get_stock_name.return_value = None

    manager = DataFetcherManager(fetchers=[yuanta_fetcher, yf_fetcher])
    fake_tw_inst = MagicMock()
    fake_tw_inst.get_institutional_net.return_value = None
    manager._tw_institutional_fetcher = fake_tw_inst

    with (
        patch("src.config.get_config", return_value=cfg),
        patch.object(manager._yfinance_fundamental_adapter, "get_fundamental_bundle") as mock_yf_bundle,
    ):
        with pytest.raises(DataFetchError):
            manager.get_daily_data("2317.TW", days=30)
        assert manager.get_realtime_quote("2317.TW") is None
        # Use an unindexed symbol so get_stock_name traverses the provider loop.
        assert manager.get_stock_name("9999.TW", allow_realtime=False) == ""
        assert manager.get_chip_distribution("2317.TW") is None
        fund_ctx = manager.get_fundamental_context("2317.TW")
        assert fund_ctx["provider"] == "yuanta_spark"
        assert fund_ctx["coverage"]["valuation"] == "not_supported"
        assert fund_ctx["coverage"]["growth"] == "not_supported"
        assert fund_ctx["coverage"]["earnings"] == "not_supported"
        mock_yf_bundle.assert_not_called()

    yf_fetcher.get_daily_data.assert_not_called()
    yf_fetcher.get_realtime_quote.assert_not_called()
    yf_fetcher.get_stock_name.assert_not_called()
    yf_fetcher.get_chip_distribution.assert_not_called()


def test_manager_preserves_yfinance_for_tw_when_yuanta_not_configured(monkeypatch):
    monkeypatch.delenv("YT_ACCOUNT", raising=False)
    monkeypatch.delenv("YT_PASSWORD", raising=False)
    cfg = _make_config(yt_account=None, yt_password=None)

    assert DataFetcherManager._is_tw_yfinance_disabled(cfg) is False


def test_history_loader_discards_non_yuanta_tw_cache():
    from src.services.history_loader import load_history_df

    cfg = _make_config(yt_disable_tw_yfinance=True)
    stale_yf_bar = SimpleNamespace(
        date=date(2026, 12, 26),
        data_source="YfinanceFetcher",
        to_dict=lambda: {
            "date": "2026-12-26",
            "open": 200.0,
            "high": 202.0,
            "low": 199.0,
            "close": 201.0,
            "volume": 1000000,
            "data_source": "YfinanceFetcher",
        },
    )
    fake_db = MagicMock()
    fake_db.get_data_range.return_value = [stale_yf_bar] * 40

    fresh_df = pd.DataFrame(
        [
            {"date": "2026-12-26", "open": 201.0, "high": 203.0, "low": 200.0, "close": 202.0, "volume": 5000000}
        ]
    )
    fake_manager = MagicMock()
    fake_manager.get_daily_data.return_value = (fresh_df, "YuantaSparkFetcher")

    with (
        patch("src.config.get_config", return_value=cfg),
        patch("src.storage.get_db", return_value=fake_db),
        patch("src.services.history_loader._get_fetcher_manager", return_value=fake_manager),
    ):
        df, source = load_history_df("2317.TW", days=30, target_date=date(2026, 12, 26))

    assert source == "YuantaSparkFetcher"
    assert df is not None and len(df) == 1
    fake_manager.get_daily_data.assert_called_once()


def test_quant_only_skills_skip_news_and_intel_agent():
    from src.agent.orchestrator import AgentOrchestrator
    from src.core.pipeline import StockAnalysisPipeline

    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = _make_config(agent_skill_dir=None)
    pipeline.analysis_skills = ["bollinger_squeeze"]
    assert pipeline._should_skip_news_for_quant_skills() is True

    pipeline.analysis_skills = ["vcp_breakout", "turtle_donchian"]
    assert pipeline._should_skip_news_for_quant_skills() is True

    pipeline.analysis_skills = ["bull_trend"]
    assert pipeline._should_skip_news_for_quant_skills() is False

    pipeline.analysis_skills = ["bollinger_squeeze", "growth_quality"]
    assert pipeline._should_skip_news_for_quant_skills() is False

    pipeline.analysis_skills = None
    assert pipeline._should_skip_news_for_quant_skills() is False

    # Verify tool filtering removes news tools while keeping quant tools.
    from src.agent.tools.registry import ToolDefinition, ToolRegistry

    reg = ToolRegistry()
    for name in ("calculate_quant_factors", "analyze_trend", "search_stock_news", "search_comprehensive_intel"):
        reg.register(ToolDefinition(name=name, description=name, parameters=[], handler=lambda: {}))
    fake_executor = SimpleNamespace(tool_registry=reg)
    filtered = pipeline._filter_agent_tools_for_quant_skip_news(fake_executor)
    assert "calculate_quant_factors" in filtered.tool_registry.list_names()
    assert "analyze_trend" in filtered.tool_registry.list_names()
    assert "search_stock_news" not in filtered.tool_registry.list_names()
    assert "search_comprehensive_intel" not in filtered.tool_registry.list_names()

    # Verify AgentOrchestrator omits IntelAgent when skip_news_search is set.
    orch = AgentOrchestrator.__new__(AgentOrchestrator)
    orch.mode = "standard"
    orch.config = _make_config()
    orch.tool_registry = ToolRegistry()
    orch.llm_adapter = MagicMock()
    orch.skill_instructions = ""
    orch.skill_manager = None
    orch.technical_skill_policy = None
    orch.max_steps = 4
    orch._skill_agent_names = set()

    ctx_skip = orch._build_context("Analyze 2317.TW", {"stock_code": "2317.TW", "skip_news_search": True})
    chain_skip = orch._build_agent_chain(ctx_skip)
    assert [a.agent_name for a in chain_skip] == ["technical", "decision"]

    ctx_full = orch._build_context("Analyze 2317.TW", {"stock_code": "2317.TW"})
    chain_full = orch._build_agent_chain(ctx_full)
    assert [a.agent_name for a in chain_full] == ["technical", "intel", "decision"]


def test_pipeline_fetch_invalidates_non_yuanta_tw_cache():
    from src.core.pipeline import StockAnalysisPipeline

    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = _make_config(yt_disable_tw_yfinance=True)
    pipeline.db = MagicMock()
    pipeline.db.get_latest_data.return_value = [SimpleNamespace(data_source="YfinanceFetcher")]
    pipeline.db.has_today_data.return_value = True
    pipeline.db.save_daily_data.return_value = 1

    fresh_df = pd.DataFrame(
        [
            {"date": "2026-12-26", "open": 201.0, "high": 203.0, "low": 200.0, "close": 202.0, "volume": 5000000}
        ]
    )
    pipeline.fetcher_manager = MagicMock()
    pipeline.fetcher_manager.get_stock_name.return_value = "鴻海"
    pipeline.fetcher_manager.get_daily_data.return_value = (fresh_df, "YuantaSparkFetcher")
    pipeline._resolve_resume_target_date = MagicMock(return_value=date(2026, 12, 26))
    pipeline._filter_closed_daily_bars = lambda df, _target: df

    ok, err = pipeline.fetch_and_save_stock_data("2317.TW", force_refresh=False)
    assert ok is True
    assert err is None
    pipeline.fetcher_manager.get_daily_data.assert_called_once()
    pipeline.db.save_daily_data.assert_called_once()


def test_waits_for_trading_host_and_ignores_aux_socket_noise():
    import threading
    import time

    events = []

    class _OrderedTrader(_FakeTrader):
        def Open(self, env_mode):
            self.opened_env = env_mode
            self.OnResponse.emit(0, 1, "", None, "即時回報Is Connected!!")
            self.OnResponse.emit(0, 1, "", None, "台股報價Is Connected!!")

            def _emit_gs():
                time.sleep(0.05)
                events.append("gs_connected")
                self.OnResponse.emit(0, 1, "", None, "交易主機Is Connected!!")

            threading.Thread(target=_emit_gs, daemon=True).start()

        def Login(self, *args):
            events.append("login_called")
            return super().Login(*args)

        def GetWatchListAll(self, account, quote_list, lng):
            self.quote_calls.append((account, quote_list, lng))
            # Simulate background socket read error during an active gRPC query.
            self.OnResponse.emit(1, 7, "", None, "255.255.255.255 Error執行異常，RtnCode=0")
            payload = SimpleNamespace(QueryWatchList=list(self.quote_items))
            self.OnResponse.emit(1, 0, "GetWatchListAll", None, payload)
            return True

    quote_item = SimpleNamespace(
        StkCode="2317",
        StkName="鴻海",
        DealPrice=205.0,
        OpenPrice=202.0,
        HighPrice=206.0,
        LowPrice=201.0,
        YstPrice=200.0,
        OpenRefPrice=200.0,
        TotalVol=52000,
    )
    trader = _OrderedTrader(quote_items=[quote_item])
    fetcher = YuantaSparkFetcher(config=_make_config(), trader_factory=lambda: (trader, _fake_sdk_types()))

    quote = fetcher.get_realtime_quote("2317.TW")
    assert quote is not None
    assert quote.name == "鴻海"
    assert events == ["gs_connected", "login_called"]

    # Auxiliary socket disconnect must NOT drop the logged-in gRPC session.
    trader.OnResponse.emit(0, 2, "", None, "即時回報Is Disconnected")
    assert fetcher._session._logged_in is True


def test_open_errors_fail_fast_and_close_trader():
    for dw_index, err_msg in (
        (0, "無法連線交易主機"),
        (3, "[開啟連線] 無法取得服務主機設定檔"),
    ):

        class _FailingOpenTrader(_FakeTrader):
            def Open(self, env_mode):
                self.opened_env = env_mode
                self.OnResponse.emit(0, dw_index, "", None, err_msg)

        trader = _FailingOpenTrader()
        rt = YuantaSparkFetcher._build_runtime_config(_make_config())
        session = _YuantaSparkSession(rt, trader_factory=lambda t=trader: (t, _fake_sdk_types()))
        with pytest.raises(DataSourceUnavailableError, match="open failed"):
            session.ensure_connected()
        assert trader.login_args is None
        assert trader.closed is True
        assert session.in_cooldown() is True


def test_login_return_false_surfaces_0112_without_retrying():
    login_calls = []

    class _PermDeniedTrader(_FakeTrader):
        def Login(self, *args):
            login_calls.append(args)
            payload = SimpleNamespace(
                LoginStatus=SimpleNamespace(
                    MsgCode="0112",
                    MsgContent="無此權限使用此功能(0)",
                    Count=0,
                )
            )
            self.OnResponse.emit(1, 0, "Login", None, payload)
            return False

    trader = _PermDeniedTrader()
    rt = YuantaSparkFetcher._build_runtime_config(_make_config())
    session = _YuantaSparkSession(rt, trader_factory=lambda: (trader, _fake_sdk_types()))
    with pytest.raises(DataSourceUnavailableError) as exc_info:
        session.ensure_connected()
    msg = str(exc_info.value)
    assert "code=0112" in msg
    assert "無此權限使用此功能(0)" in msg
    assert "PROD" in msg
    assert len(login_calls) == 1
    assert trader.closed is True
    assert session.in_cooldown() is True
