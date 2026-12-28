# -*- coding: utf-8 -*-
"""Offline unit and FastAPI integration tests for tw_strategy_app."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import httpx
import pandas as pd
import pytest

from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote
from tw_strategy_app.ai_interpreter import (
    AiCallOptions,
    interpret_with_llm,
    validate_local_llm_base_url,
)
from tw_strategy_app.app import create_app
from tw_strategy_app.config import (
    TwStrategySettings,
    load_settings,
    normalize_ai_provider,
    normalize_provider,
)
from tw_strategy_app.market_store import SharedTwMarketDataStore, normalize_tw_symbol
from tw_strategy_app.shared_cache import TwSharedCache
from tw_strategy_app.stock_directory import TwStockDirectory, TwStockEntry
from tw_strategy_app.strategy_engine import TW_CORE_STRATEGIES, evaluate_strategies
from tw_strategy_app.watchlist_sync import TwWatchlistEnvSync

_TPE = timezone(timedelta(hours=8))


class _FakeBar:
    def __init__(self, row: dict, data_source: str) -> None:
        self.date = date.fromisoformat(str(row["date"])[:10])
        self.data_source = data_source
        self._row = {**row, "data_source": data_source}

    def to_dict(self) -> dict:
        return dict(self._row)


class _InMemoryDailyDB:
    """Minimal stand-in for DatabaseManager stock_daily storage."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], _FakeBar] = {}

    def get_data_range(self, code: str, start_date: date, end_date: date):
        out = []
        for (c, d_str), bar in self.rows.items():
            if c == code and start_date <= bar.date <= end_date:
                out.append(bar)
        out.sort(key=lambda b: b.date)
        return out

    def save_daily_data(self, df: pd.DataFrame, code: str, data_source: str = "Unknown") -> int:
        added = 0
        for row in df.to_dict(orient="records"):
            d_str = str(row["date"])[:10]
            key = (code, d_str)
            if key not in self.rows:
                added += 1
            self.rows[key] = _FakeBar({**row, "date": d_str}, data_source)
        return added


def _make_ohlcv(
    count: int = 85,
    *,
    end: date = date(2026, 12, 24),
    pattern: str = "uptrend",
) -> pd.DataFrame:
    dates: list[date] = []
    cur = end
    while len(dates) < count:
        if cur.weekday() < 5:
            dates.append(cur)
        cur -= timedelta(days=1)
    dates.reverse()

    rows = []
    price = 100.0
    for i, d in enumerate(dates):
        if pattern == "uptrend":
            o = price
            c = price * 1.006
            h = c * 1.008
            lo = o * 0.996
            vol = 1000000 + i * 5000
        elif pattern == "downtrend":
            o = price
            c = price * 0.985
            h = o * 1.005
            lo = c * 0.992
            vol = 1200000
        else:
            o = price
            c = price * (1.002 if i % 2 == 0 else 0.998)
            h = max(o, c) * 1.005
            lo = min(o, c) * 0.995
            vol = 1000000
        rows.append(
            {
                "date": d.isoformat(),
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(lo, 2),
                "close": round(c, 2),
                "volume": float(vol),
                "amount": round(c * vol, 2),
            }
        )
        price = c

    if pattern == "one_yang_three_yin" and len(rows) >= 5:
        base = rows[-6]["close"]
        rows[-5].update({"open": round(base, 2), "high": round(base * 1.05, 2), "low": round(base * 0.995, 2), "close": round(base * 1.045, 2), "volume": 5000000.0})
        for k in (-4, -3, -2):
            rows[k].update({"open": round(base * 1.04, 2), "high": round(base * 1.045, 2), "low": round(base * 1.01, 2), "close": round(base * 1.03, 2), "volume": 1500000.0})
        rows[-1].update({"open": round(base * 1.03, 2), "high": round(base * 1.07, 2), "low": round(base * 1.028, 2), "close": round(base * 1.065, 2), "volume": 4200000.0})
    elif pattern == "bottom_volume" and len(rows) >= 20:
        last_close = rows[-2]["close"]
        rows[-1].update(
            {
                "open": round(last_close * 0.98, 2),
                "low": round(last_close * 0.94, 2),
                "high": round(last_close * 1.02, 2),
                "close": round(last_close * 1.01, 2),
                "volume": 5500000.0,
            }
        )
    return pd.DataFrame(rows)


def _fake_quote(code: str, source: RealtimeSource = RealtimeSource.YFINANCE, name: str = "鴻海") -> UnifiedRealtimeQuote:
    return UnifiedRealtimeQuote(
        code=code,
        name=name,
        source=source,
        market="tw",
        currency="TWD",
        price=210.0,
        open_price=206.0,
        high=212.0,
        low=205.0,
        pre_close=204.0,
        change_amount=6.0,
        change_pct=2.94,
        volume=35000000,
        amount=7350000000.0,
    )


def test_settings_defaults_to_yfinance_and_supports_yuanta_override(tmp_path: Path):
    default_cfg = load_settings()
    assert default_cfg.host == "0.0.0.0"
    assert default_cfg.provider == "yfinance"
    assert default_cfg.fallback_to_yfinance is False
    assert default_cfg.port == 8766

    custom_yaml = tmp_path / "custom.yaml"
    custom_yaml.write_text(
        "server:\n  port: 9001\ndata_source:\n  provider: yuanta\n  fallback_to_yfinance: true\n",
        encoding="utf-8",
    )
    loaded = load_settings(custom_yaml)
    assert loaded.host == "0.0.0.0"
    assert loaded.provider == "yuanta"
    assert loaded.fallback_to_yfinance is True
    assert loaded.port == 9001

    assert normalize_provider("yahoo") == "yfinance"
    assert normalize_provider("yuanta_spark") == "yuanta"
    with pytest.raises(ValueError):
        normalize_provider("invalid_source")


def test_normalize_tw_symbol():
    assert normalize_tw_symbol("2317.TW") == "2317.TW"
    assert normalize_tw_symbol("6505.two") == "6505.TWO"
    assert normalize_tw_symbol("2317") == "2317.TW"
    assert normalize_tw_symbol("6505", market_hint="TWO") == "6505.TWO"
    with pytest.raises(ValueError):
        normalize_tw_symbol("AAPL")
    with pytest.raises(ValueError):
        normalize_tw_symbol("600519")


def test_market_store_yfinance_db_first_delta_and_shared_cache(tmp_path: Path):
    db = _InMemoryDailyDB()
    cache = TwSharedCache(db_path=tmp_path / "shared.db")
    fixed_now = datetime(2026, 12, 24, 15, 0, tzinfo=_TPE)  # Thursday post-close
    full_df = _make_ohlcv(80, end=date(2026, 12, 24))

    yf = MagicMock()
    yf.get_daily_data.return_value = full_df
    yf.get_realtime_quote.return_value = _fake_quote("2317.TW", RealtimeSource.YFINANCE, "Hon Hai")

    inst = MagicMock()
    inst.get_institutional_net.side_effect = lambda code, date=None: {
        "date": f"{date[:4]}-{date[4:6]}-{date[6:8]}",
        "market": "twse",
        "foreign": 1200000,
        "trust": 300000,
        "dealer": -100000,
        "total": 1400000,
    }

    settings = TwStrategySettings(provider="yfinance", default_kline_days=60, institutional_days=2)
    store = SharedTwMarketDataStore(
        settings,
        db=db,
        shared_cache=cache,
        yfinance_fetcher=yf,
        yuanta_fetcher=MagicMock(),
        institutional_fetcher=inst,
        now_fn=lambda: fixed_now,
    )

    # First call fetches from yfinance and caches everything.
    b1 = store.get_market_bundle("2317.TW", days=60, institutional_days=2)
    assert b1.provider_used == "yfinance"
    assert b1.cache_hits == {"kline": False, "quote": False, "institutional": False}
    assert yf.get_daily_data.call_count == 1
    assert yf.get_realtime_quote.call_count == 1
    assert inst.get_institutional_net.call_count == 2

    # Second call hits DB + shared quote cache + shared institutional cache (0 network calls).
    b2 = store.get_market_bundle("2317.TW", days=60, institutional_days=2)
    assert b2.cache_hits == {"kline": True, "quote": True, "institutional": True}
    assert yf.get_daily_data.call_count == 1
    assert yf.get_realtime_quote.call_count == 1
    assert inst.get_institutional_net.call_count == 2

    # Advance clock to next trading day -> delta fetch requests only recent gap window.
    next_day = datetime(2026, 12, 25, 15, 0, tzinfo=_TPE)
    delta_row = _make_ohlcv(1, end=date(2026, 12, 25))
    yf.get_daily_data.return_value = delta_row
    store_next = SharedTwMarketDataStore(
        settings,
        db=db,
        shared_cache=cache,
        yfinance_fetcher=yf,
        institutional_fetcher=inst,
        now_fn=lambda: next_day,
    )
    b3 = store_next.get_market_bundle("2317.TW", days=60, include_institutional=False)
    assert b3.kline_source.startswith("delta:")
    last_call_kwargs = yf.get_daily_data.call_args.kwargs
    assert last_call_kwargs["start_date"] == "2026-12-21"
    assert last_call_kwargs["end_date"] == "2026-12-25"


def test_market_store_yuanta_mode_isolation_and_optional_fallback(tmp_path: Path):
    db = _InMemoryDailyDB()
    cache = TwSharedCache(db_path=tmp_path / "shared.db")
    fixed_now = datetime(2026, 12, 24, 15, 0, tzinfo=_TPE)
    stale_yf = _make_ohlcv(65, end=date(2026, 12, 24))
    db.save_daily_data(stale_yf, "2317.TW", data_source="YfinanceFetcher")

    yt = MagicMock()
    yt.get_daily_data.side_effect = RuntimeError("Yuanta code=0112")
    yf = MagicMock()
    yf.get_daily_data.return_value = stale_yf
    yf.get_realtime_quote.return_value = _fake_quote("2317.TW")

    strict_store = SharedTwMarketDataStore(
        TwStrategySettings(provider="yuanta", fallback_to_yfinance=False, default_kline_days=60),
        db=db,
        shared_cache=cache,
        yfinance_fetcher=yf,
        yuanta_fetcher=yt,
        now_fn=lambda: fixed_now,
    )
    # Strict Yuanta mode must NOT reuse YfinanceFetcher rows or fall back to Yahoo.
    with pytest.raises(RuntimeError, match="0112"):
        strict_store.get_market_bundle("2317.TW", include_institutional=False)
    yf.get_daily_data.assert_not_called()

    # With fallback_to_yfinance=True, gracefully falls back and records warning.
    fb_store = SharedTwMarketDataStore(
        TwStrategySettings(provider="yuanta", fallback_to_yfinance=True, default_kline_days=60),
        db=db,
        shared_cache=cache,
        yfinance_fetcher=yf,
        yuanta_fetcher=yt,
        now_fn=lambda: fixed_now,
    )
    bundle = fb_store.get_market_bundle("2317.TW", include_institutional=False)
    assert bundle.provider_used == "yfinance"
    assert bundle.warnings


def test_market_store_yfinance_reuses_existing_yuanta_db_bars(tmp_path: Path):
    db = _InMemoryDailyDB()
    cache = TwSharedCache(db_path=tmp_path / "shared.db")
    fixed_now = datetime(2026, 12, 24, 15, 0, tzinfo=_TPE)
    db.save_daily_data(_make_ohlcv(70, end=date(2026, 12, 24)), "2317.TW", data_source="YuantaSparkFetcher")
    yf = MagicMock()

    store = SharedTwMarketDataStore(
        TwStrategySettings(provider="yfinance", default_kline_days=60),
        db=db,
        shared_cache=cache,
        yfinance_fetcher=yf,
        now_fn=lambda: fixed_now,
    )
    bundle = store.get_market_bundle("2317.TW", include_institutional=False)
    assert bundle.kline_source == "db_cache:YuantaSparkFetcher"
    assert bundle.cache_hits["kline"] is True
    yf.get_daily_data.assert_not_called()


def test_all_12_strategies_evaluate_cleanly_and_detect_patterns():
    assert len(TW_CORE_STRATEGIES) == 12
    up_df = _make_ohlcv(85, pattern="uptrend")
    res = evaluate_strategies(up_df, "2317.TW")
    assert len(res["all_strategies"]) == 12
    assert len(res["selected_strategies"]) == 5  # default quant 5
    for item in res["all_strategies"]:
        assert 0 <= item["score"] <= 100
        assert isinstance(item["checklist"], list) and item["checklist"]
    assert res["chart_series"]["dates"]

    # Pattern: one_yang_three_yin
    pat_df = _make_ohlcv(80, pattern="one_yang_three_yin")
    pat_res = evaluate_strategies(pat_df, "2317.TW", selected_ids=["one_yang_three_yin"])
    one_yang = pat_res["selected_strategies"][0]
    assert one_yang["id"] == "one_yang_three_yin"
    assert one_yang["score"] >= 75

    # Reversal: bottom_volume
    bot_df = _make_ohlcv(80, pattern="downtrend")
    last_close = float(bot_df.iloc[-2]["close"])
    bot_df.loc[bot_df.index[-1], ["open", "low", "high", "close", "volume"]] = [
        round(last_close * 0.98, 2),
        round(last_close * 0.94, 2),
        round(last_close * 1.02, 2),
        round(last_close * 1.01, 2),
        6000000.0,
    ]
    bot_res = evaluate_strategies(bot_df, "2317.TW", selected_ids=["bottom_volume"])
    assert bot_res["selected_strategies"][0]["passed_count"] >= 3

    # RSI bearish veto under strong downtrend
    down_res = evaluate_strategies(_make_ohlcv(85, pattern="downtrend"), "2317.TW", selected_ids=["rsi_mean_reversion"])
    rsi_strat = down_res["selected_strategies"][0]
    assert rsi_strat["score"] <= 55


def test_watchlist_env_sync_preserves_comments_and_secrets(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# User config comment\n"
        "YT_ACCOUNT=S98871234567\n"
        "YT_PASSWORD=MySecretPass\n"
        "GEMINI_API_KEY=AIzaFakeKey\n"
        "STOCK_LIST=600519,AAPL\n",
        encoding="utf-8",
    )
    sync = TwWatchlistEnvSync(env_path=env_file)
    assert sync.list_tw_stocks() == []

    r1 = sync.ensure_stock_in_env("2317.tw")
    assert r1["added"] is True
    assert r1["code"] == "2317.TW"

    # Duplicate add is a no-op
    r2 = sync.ensure_stock_in_env("2317.TW")
    assert r2["added"] is False
    assert r2["already_present"] is True
    assert sync.list_tw_stocks() == ["2317.TW"]

    text_after_add = env_file.read_text(encoding="utf-8")
    assert "# User config comment" in text_after_add
    assert "YT_PASSWORD=MySecretPass" in text_after_add
    assert "GEMINI_API_KEY=AIzaFakeKey" in text_after_add
    assert "STOCK_LIST=600519,AAPL,2317.TW" in text_after_add

    r3 = sync.remove_stock_from_env("2317.TW")
    assert r3["removed"] is True
    assert sync.list_tw_stocks() == []
    assert "STOCK_LIST=600519,AAPL" in env_file.read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        sync.ensure_stock_in_env("AAPL")


def test_fastapi_endpoints_end_to_end(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("STOCK_LIST=AAPL\n", encoding="utf-8")
    db = _InMemoryDailyDB()
    cache = TwSharedCache(db_path=tmp_path / "shared.db")
    fixed_now = datetime(2026, 12, 24, 15, 0, tzinfo=_TPE)
    yf = MagicMock()
    yf.get_daily_data.return_value = _make_ohlcv(80, end=date(2026, 12, 24), pattern="uptrend")
    yf.get_realtime_quote.return_value = _fake_quote("2317.TW", RealtimeSource.YFINANCE, "鴻海")

    settings = TwStrategySettings(provider="yfinance", default_kline_days=60, auto_add_env=True)
    store = SharedTwMarketDataStore(
        settings, db=db, shared_cache=cache, yfinance_fetcher=yf, now_fn=lambda: fixed_now
    )
    wl_sync = TwWatchlistEnvSync(env_path=env_file)

    def _fake_llm(prompt: str, sys_prompt: str):
        assert "2317.TW" in prompt
        payload = {
            "summary": "多頭排列明確且未過熱，可留意回踩承接。",
            "score": 78,
            "action": "分批低接",
            "confidence": "中",
            "entry_zone": "205-208",
            "stop_loss": "198",
            "target_price": "224",
            "strategy_comments": [{"id": "bull_trend", "name": "預設多頭趨勢", "verdict": "偏多", "comment": "均線多頭"}],
            "risk_warnings": ["僅依量價評估，未含新聞風險"],
        }
        return json.dumps(payload, ensure_ascii=False), "mock-gemini"

    directory = TwStockDirectory(db_path=tmp_path / "shared.db", fetcher_fn=lambda: [])
    app = create_app(
        settings,
        store=store,
        watchlist_sync=wl_sync,
        stock_directory=directory,
        llm_caller=_fake_llm,
    )
    client = TestClient(app)

    assert client.get("/").status_code == 200
    assert client.get("/api/health").json()["default_provider"] == "yfinance"
    assert client.get("/api/settings").json()["provider"] == "yfinance"
    assert len(client.get("/api/strategies").json()["items"]) == 12

    # Invalid code fails and must NOT touch .env
    bad = client.post("/api/analyze", json={"code": "AAPL"})
    assert bad.status_code == 400
    assert wl_sync.list_tw_stocks() == []

    # Valid TW analysis auto-adds 2317.TW into temp .env
    resp = client.post(
        "/api/analyze",
        json={"code": "2317.TW", "strategies": ["bull_trend", "bollinger_squeeze"], "include_institutional": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == "2317.TW"
    assert body["provider_used"] == "yfinance"
    assert body["watchlist_sync"]["added"] is True
    assert len(body["selected_strategies"]) == 2
    assert len(body["all_strategies"]) == 12

    # Shared-data endpoint hits cache (0 extra fetch)
    shared = client.get("/api/shared-data/2317.TW?include_institutional=false")
    assert shared.status_code == 200
    assert shared.json()["cache_hits"]["kline"] is True
    assert yf.get_daily_data.call_count == 1

    # On-demand AI interpretation reuses cached data
    ai_resp = client.post(
        "/api/analyze/ai",
        json={"code": "2317.TW", "strategies": ["bull_trend"], "include_institutional": False},
    )
    assert ai_resp.status_code == 200
    ai_body = ai_resp.json()
    assert ai_body["score"] == 78
    assert ai_body["news_skipped"] is True
    assert ai_body["model_used"] == "mock-gemini"

    # Watchlist list & delete rollback
    wl = client.get("/api/watchlist").json()
    assert wl["count"] == 1
    assert wl["items"][0]["has_cache"] is True
    assert client.delete("/api/watchlist/2317.TW").json()["removed"] is True
    assert client.get("/api/watchlist").json()["count"] == 0


def test_stock_directory_name_otc_and_suggestions(tmp_path: Path):
    fetched = [
        TwStockEntry(code="2002.TW", bare_code="2002", name="中鋼", market="twse"),
        TwStockEntry(code="2013.TW", bare_code="2013", name="中鋼構", market="twse"),
        TwStockEntry(code="5347.TWO", bare_code="5347", name="世界", market="tpex"),
        TwStockEntry(code="6488.TWO", bare_code="6488", name="環球晶", market="tpex"),
    ]
    directory = TwStockDirectory(db_path=tmp_path / "dir.db", fetcher_fn=lambda: fetched)

    # Exact Chinese name -> canonical TW symbol
    r_name = directory.resolve_or_suggest("中鋼")
    assert r_name["status"] == "resolved"
    assert r_name["candidates"] == ["2002.TW"]

    # Wrapped quotes are stripped automatically
    r_quoted = directory.resolve_or_suggest("'中鋼'")
    assert r_quoted["status"] == "resolved"
    assert r_quoted["candidates"] == ["2002.TW"]

    # Bare OTC code auto-detects .TWO without market hint
    r_otc = directory.resolve_or_suggest("5347")
    assert r_otc["status"] == "resolved"
    assert r_otc["candidates"] == ["5347.TWO"]

    # Multiple matches -> ambiguous with ranked suggestions
    r_amb = directory.resolve_or_suggest("鋼")
    assert r_amb["status"] == "ambiguous"
    assert any(s["code"] == "2002.TW" for s in r_amb["suggestions"])

    # Typo / not found -> suggestions including 中鋼
    r_miss = directory.resolve_or_suggest("中剛")
    assert r_miss["status"] == "not_found"
    assert len(r_miss["suggestions"]) > 0
    assert any(s["code"] == "2002.TW" for s in r_miss["suggestions"])

    # Non-TW foreign ticker still raises ValueError
    with pytest.raises(ValueError):
        directory.resolve_or_suggest("AAPL")


def test_api_smart_lookup_otc_probe_and_not_found_modal_payload(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("STOCK_LIST=\n", encoding="utf-8")
    db = _InMemoryDailyDB()
    cache = TwSharedCache(db_path=tmp_path / "shared.db")
    directory = TwStockDirectory(db_path=tmp_path / "shared.db", fetcher_fn=lambda: [])
    fixed_now = datetime(2026, 12, 24, 15, 0, tzinfo=_TPE)
    up_df = _make_ohlcv(80, end=date(2026, 12, 24), pattern="uptrend")

    yf = MagicMock()

    def _fake_daily(code: str, start_date: str = "", end_date: str = ""):
        # Unknown bare code 6805 only exists on .TWO; 9999 exists nowhere.
        if code in ("6805.TW", "9999.TW", "9999.TWO"):
            return pd.DataFrame()
        return up_df

    yf.get_daily_data.side_effect = _fake_daily
    yf.get_realtime_quote.side_effect = lambda code: _fake_quote(code, RealtimeSource.YFINANCE, "")

    settings = TwStrategySettings(provider="yfinance", default_kline_days=60, auto_add_env=True)
    store = SharedTwMarketDataStore(
        settings, db=db, shared_cache=cache, yfinance_fetcher=yf, now_fn=lambda: fixed_now
    )
    wl_sync = TwWatchlistEnvSync(env_path=env_file)
    app = create_app(settings, store=store, watchlist_sync=wl_sync, stock_directory=directory)
    client = TestClient(app)

    # Search endpoint
    sr = client.get("/api/symbols/search?q=中鋼")
    assert sr.status_code == 200
    assert sr.json()["items"][0]["code"] == "2002.TW"

    # Analyze by Chinese name resolves and populates Chinese stock_name
    r1 = client.post("/api/analyze", json={"code": "中鋼", "include_institutional": False})
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["code"] == "2002.TW"
    assert b1["stock_name"] == "中鋼"

    # Unknown bare code auto-probes .TW -> empty -> falls back to .TWO
    r_otc = client.post("/api/analyze", json={"code": "6805", "include_institutional": False})
    assert r_otc.status_code == 200
    assert r_otc.json()["code"] == "6805.TWO"

    # Typo Chinese name -> structured 404 with suggestions; must not touch .env
    env_before = env_file.read_text(encoding="utf-8")
    r_miss = client.post("/api/analyze", json={"code": "中剛", "include_institutional": False})
    assert r_miss.status_code == 404
    detail = r_miss.json()["detail"]
    assert detail["error_code"] == "SYMBOL_NOT_FOUND"
    assert isinstance(detail["suggestions"], list) and len(detail["suggestions"]) > 0
    assert env_file.read_text(encoding="utf-8") == env_before

    # Unknown numeric code failing both .TW and .TWO -> structured 404 with suggestions
    r_num_miss = client.post("/api/analyze", json={"code": "9999", "include_institutional": False})
    assert r_num_miss.status_code == 404
    assert r_num_miss.json()["detail"]["error_code"] == "SYMBOL_NOT_FOUND"
    assert len(r_num_miss.json()["detail"]["suggestions"]) > 0


def test_index_html_has_strategy_picker_and_single_row_topbar():
    app = create_app(TwStrategySettings(provider="yfinance"))
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    # First row strictly has 5 controls: strategy picker, input, analyze, AI, settings
    assert 'id="strategy-picker-btn"' in html
    assert "台股策略分析" in html
    assert 'id="code-input"' in html
    assert 'id="analyze-btn"' in html
    assert 'id="ai-btn"' in html
    assert 'id="settings-btn"' in html
    # Strategy drawer remains intact
    assert 'id="sidebar-panel"' in html
    assert 'id="cat-tabs"' in html
    assert 'id="strategy-list"' in html
    assert 'id="sidebar-backdrop"' in html
    assert 'id="drawer-close-btn"' in html
    assert 'typeof codeOverride === "string"' in html
    assert 'addEventListener("click", () => runAnalyze())' in html


def test_index_html_settings_and_suggest_modals():
    app = create_app(TwStrategySettings(provider="yfinance"))
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert "viewport-fit=cover" in html
    assert 'id="settings-modal"' in html
    assert 'id="market-select"' in html
    assert '<option value="AUTO" selected>' in html
    assert 'id="provider-select"' in html
    assert 'id="days-select"' in html
    assert 'id="chk-inst"' in html
    assert 'id="chk-force"' in html
    assert 'id="chk-cache-only"' in html
    assert 'id="chk-auto-env"' in html
    assert 'id="suggest-modal"' in html
    assert 'id="suggest-list"' in html
    assert "@media (max-width: 1023px)" in html
    assert "@media (pointer: coarse)" in html


def test_index_html_mobile_fullscreen_and_autohide_header():
    app = create_app(TwStrategySettings(provider="yfinance"))
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert "apple-mobile-web-app-capable" in html
    assert "mobile-web-app-capable" in html
    assert 'id="chart-card"' in html
    assert 'id="chart-fullscreen-btn"' in html
    assert 'id="chart-fullscreen-exit-btn"' in html
    assert "chart-fullscreen" in html
    assert "header-hidden" in html
    assert "requestFullscreen" in html
    assert "@media (max-width: 640px)" in html


def test_ai_provider_routing_gemini_vertex_openrouter_and_local(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")
    monkeypatch.delenv("VERTEXAI_API_KEY", raising=False)
    monkeypatch.delenv("VERTEXAI_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("LOCAL_LLM_API_KEY", raising=False)

    assert normalize_ai_provider("vertex_ai") == "vertexai"
    assert normalize_ai_provider("ollama") == "local"
    assert normalize_ai_provider("lmstudio") == "local"
    with pytest.raises(ValueError):
        normalize_ai_provider("unsupported_ai")

    db = _InMemoryDailyDB()
    cache = TwSharedCache(db_path=tmp_path / "shared.db")
    fixed_now = datetime(2026, 12, 24, 15, 0, tzinfo=_TPE)
    yf = MagicMock()
    yf.get_daily_data.return_value = _make_ohlcv(80, end=date(2026, 12, 24), pattern="uptrend")
    yf.get_realtime_quote.return_value = _fake_quote("2317.TW", RealtimeSource.YFINANCE, "鴻海")
    store = SharedTwMarketDataStore(
        TwStrategySettings(provider="yfinance", default_kline_days=60),
        db=db,
        shared_cache=cache,
        yfinance_fetcher=yf,
        now_fn=lambda: fixed_now,
    )
    bundle = store.get_market_bundle("2317.TW", include_institutional=False)
    evaluation = evaluate_strategies(bundle.df, bundle.code, selected_ids=["bull_trend"])

    calls = []

    class _FakeTransport:
        def completion(self, **kwargs):
            calls.append(kwargs)
            content = json.dumps(
                {
                    "summary": "測試解讀結論",
                    "score": 81,
                    "action": "買進",
                    "confidence": "高",
                    "entry_zone": "205-208",
                    "stop_loss": "198",
                    "target_price": "225",
                    "strategy_comments": [],
                    "risk_warnings": ["僅供測試"],
                },
                ensure_ascii=False,
            )
            if kwargs["model"].startswith("ollama/"):
                content = "<think>先檢視均線與量價結構...</think>\n" + content
            return SimpleNamespace(
                model=kwargs["model"],
                choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            )

    transport = _FakeTransport()

    # 1) Gemini API
    r_gem = interpret_with_llm(
        bundle,
        evaluation,
        ["bull_trend"],
        options=AiCallOptions(provider="gemini", model="gemini-2.5-flash"),
        transport=transport,
    )
    assert r_gem["provider_used"] == "gemini"
    assert calls[-1]["model"] == "gemini/gemini-2.5-flash"
    assert calls[-1]["api_key"] == "test-gem-key"

    # 2) Vertex AI (ADC project + location)
    r_vtx = interpret_with_llm(
        bundle,
        evaluation,
        ["bull_trend"],
        options=AiCallOptions(
            provider="vertexai",
            model="gemini-2.5-pro",
            vertex_project="demo-gcp-proj",
            vertex_location="asia-east1",
        ),
        transport=transport,
    )
    assert r_vtx["provider_used"] == "vertexai"
    assert calls[-1]["model"] == "vertex_ai/gemini-2.5-pro"
    assert calls[-1]["vertex_project"] == "demo-gcp-proj"
    assert calls[-1]["vertex_location"] == "asia-east1"

    # 3) OpenRouter
    r_or = interpret_with_llm(
        bundle,
        evaluation,
        ["bull_trend"],
        options=AiCallOptions(provider="openrouter", model="deepseek/deepseek-chat-v3-0324"),
        transport=transport,
    )
    assert r_or["provider_used"] == "openrouter"
    assert calls[-1]["model"] == "openrouter/deepseek/deepseek-chat-v3-0324"
    assert calls[-1]["api_key"] == "sk-or-test-key"

    # 4a) Local LLM - Ollama (with leading <think> block)
    r_ollama = interpret_with_llm(
        bundle,
        evaluation,
        ["bull_trend"],
        options=AiCallOptions(
            provider="local",
            model="qwen3:8b",
            local_base_url="http://127.0.0.1:11434",
        ),
        transport=transport,
    )
    assert r_ollama["provider_used"] == "local"
    assert r_ollama["score"] == 81
    assert calls[-1]["model"] == "ollama/qwen3:8b"
    assert calls[-1]["api_base"] == "http://127.0.0.1:11434"

    # 4b) Local LLM - OpenAI-compatible LM Studio / vLLM on LAN IP
    r_lm = interpret_with_llm(
        bundle,
        evaluation,
        ["bull_trend"],
        options=AiCallOptions(
            provider="local",
            model="gemma-3-12b",
            local_base_url="http://192.168.1.20:1234/v1",
        ),
        transport=transport,
    )
    assert r_lm["provider_used"] == "local"
    assert calls[-1]["model"] == "openai/gemma-3-12b"
    assert calls[-1]["api_base"] == "http://192.168.1.20:1234/v1"
    assert calls[-1]["api_key"] == "local"


def test_local_llm_url_ssrf_guard_and_discovery(tmp_path: Path):
    assert validate_local_llm_base_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    assert validate_local_llm_base_url("http://localhost:1234/v1") == "http://localhost:1234/v1"
    assert validate_local_llm_base_url("http://192.168.5.10:8000/v1") == "http://192.168.5.10:8000/v1"

    for bad_url in (
        "http://169.254.169.254/latest/meta-data",
        "https://api.evil.example.com/v1",
        "ftp://127.0.0.1:11434",
        "http://user:pass@127.0.0.1:11434",
    ):
        with pytest.raises(ValueError):
            validate_local_llm_base_url(bad_url)

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}, {"name": "gemma3:12b"}]})
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        app = create_app(TwStrategySettings(provider="yfinance"), local_http_client=mock_client)
        client = TestClient(app)

        ok_resp = client.get("/api/llm/local-models?base_url=http://127.0.0.1:11434")
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["available"] is True
        assert body["protocol"] == "ollama"
        assert body["models"] == ["qwen3:8b", "gemma3:12b"]

        blocked_resp = client.get("/api/llm/local-models?base_url=https://api.evil.example.com/v1")
        assert blocked_resp.status_code == 400
    finally:
        mock_client.close()


def test_llm_providers_endpoint_redacts_secrets_and_ui_controls(monkeypatch):
    secret_val = "sk-or-super-secret-value-12345"
    monkeypatch.setenv("OPENROUTER_API_KEY", secret_val)

    app = create_app(TwStrategySettings(provider="yfinance"))
    client = TestClient(app)

    resp = client.get("/api/llm/providers")
    assert resp.status_code == 200
    raw_json = resp.text
    assert secret_val not in raw_json
    data = resp.json()
    by_id = {p["id"]: p for p in data["providers"]}
    assert set(by_id.keys()) == {"auto", "gemini", "vertexai", "openrouter", "local"}
    assert by_id["openrouter"]["configured"] is True

    html = client.get("/").text
    assert 'id="ai-provider-select"' in html
    assert 'id="ai-model-input"' in html
    assert 'id="ai-vertex-project"' in html
    assert 'id="ai-vertex-location"' in html
    assert 'id="ai-local-url"' in html
    assert 'id="ai-detect-local-btn"' in html
    assert 'id="ai-modal"' in html
    assert 'id="ai-rerun-btn"' in html
    assert 'id="ai-cache-meta"' in html
    assert "共用快取" in html
    assert "force_refresh" in html


def test_shared_ai_cache_12h_across_clients_and_force_refresh(tmp_path: Path):
    db = _InMemoryDailyDB()
    cache = TwSharedCache(db_path=tmp_path / "shared.db")
    directory = TwStockDirectory(db_path=tmp_path / "shared.db", fetcher_fn=lambda: [])
    fixed_now = datetime(2026, 12, 24, 15, 0, tzinfo=_TPE)
    yf = MagicMock()
    yf.get_daily_data.return_value = _make_ohlcv(80, end=date(2026, 12, 24), pattern="uptrend")
    yf.get_realtime_quote.return_value = _fake_quote("2317.TW", RealtimeSource.YFINANCE, "鴻海")

    settings = TwStrategySettings(provider="yfinance", default_kline_days=60, auto_add_env=False)
    store = SharedTwMarketDataStore(
        settings, db=db, shared_cache=cache, yfinance_fetcher=yf, now_fn=lambda: fixed_now
    )
    calls = {"count": 0}

    def _fake_llm(prompt: str, sys_prompt: str):
        calls["count"] += 1
        return (
            json.dumps(
                {
                    "summary": f"第 {calls['count']} 次解讀",
                    "score": 80,
                    "action": "買進",
                    "confidence": "中",
                    "entry_zone": "205-208",
                    "stop_loss": "198",
                    "target_price": "224",
                    "strategy_comments": [],
                    "risk_warnings": [],
                },
                ensure_ascii=False,
            ),
            "mock-vertex",
        )

    app = create_app(settings, store=store, stock_directory=directory, llm_caller=_fake_llm)
    client_desktop = TestClient(app)
    client_tablet = TestClient(app)

    req_body = {"code": "2317.TW", "strategies": ["bull_trend"], "include_institutional": False}

    # First call from desktop runs LLM and populates shared SQLite cache.
    r1 = client_desktop.post("/api/analyze/ai", json=req_body)
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["cache_hit"] is False
    assert b1["cached_at"]
    assert b1["cache_ttl_seconds"] == 43200
    assert calls["count"] == 1

    # Second call from tablet hits shared cache (0 extra LLM calls).
    r2 = client_tablet.post("/api/analyze/ai", json=req_body)
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["cache_hit"] is True
    assert b2["summary"] == b1["summary"]
    assert calls["count"] == 1

    # Force refresh bypasses cache and updates shared entry.
    r3 = client_tablet.post("/api/analyze/ai", json={**req_body, "force_refresh": True})
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["cache_hit"] is False
    assert b3["summary"] == "第 2 次解讀"
    assert calls["count"] == 2

    # Direct TTL expiry check (> 12h evicted)
    expired_now = datetime.now(tz=_TPE) + timedelta(hours=13)
    assert cache.get_ai_result("nonexistent", ttl_seconds=43200, now_tpe=expired_now) is None
    with cache._connect() as conn:
        any_key = conn.execute("SELECT cache_key FROM tw_shared_ai_cache LIMIT 1").fetchone()["cache_key"]
    assert cache.get_ai_result(any_key, ttl_seconds=43200, now_tpe=expired_now) is None
