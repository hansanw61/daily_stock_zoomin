# -*- coding: utf-8 -*-
"""Unit tests for Google Search Grounding rescue provider and TW query localization."""

from datetime import date, timedelta
import time
from unittest.mock import MagicMock, patch

from src.search_service import BaseSearchProvider, SearchResponse, SearchResult, SearchService
from src.services.google_grounding_search import (
    GoogleGroundingSearchProvider,
    detect_grounding_market,
)


class _FakeProvider(BaseSearchProvider):
    """Configurable test provider supporting delay, error, or fixed results."""

    def __init__(
        self,
        name: str,
        *,
        delay_seconds: float = 0.0,
        response: SearchResponse | None = None,
        error_message: str | None = None,
    ) -> None:
        super().__init__(["fake-key"], name)
        self.delay_seconds = delay_seconds
        self.fixed_response = response
        self.error_message = error_message
        self.calls: list[str] = []

    def _do_search(self, query: str, api_key: str, max_results: int, days: int = 7) -> SearchResponse:
        self.calls.append(query)
        if self.delay_seconds > 0:
            time.sleep(self.delay_seconds)
        if self.fixed_response is not None:
            return self.fixed_response
        if self.error_message:
            return SearchResponse(
                query=query,
                results=[],
                provider=self._name,
                success=False,
                error_message=self.error_message,
            )
        return SearchResponse(query=query, results=[], provider=self._name, success=True)


def _mock_gemini_response(
    *,
    text: str,
    chunks: list[dict] | None = None,
    supports: list[dict] | None = None,
    status_code: int = 200,
) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = {
        "candidates": [
            {
                "content": {"parts": [{"text": text}]},
                "groundingMetadata": {
                    "groundingChunks": chunks or [],
                    "groundingSupports": supports or [],
                },
            }
        ]
    }
    return resp


def test_detect_grounding_market_prioritizes_tw_hk_us_cn() -> None:
    assert detect_grounding_market("2330.TW", "台積電") == "tw"
    assert detect_grounding_market("6488.TWO", "環球晶") == "tw"
    assert detect_grounding_market("hk01810", "小米") == "hk"
    assert detect_grounding_market("00700.HK", "騰訊") == "hk"
    assert detect_grounding_market("AAPL", "Apple") == "us"
    assert detect_grounding_market("600519", "贵州茅台") == "cn"


def test_google_grounding_parses_grounded_lines_and_resolves_redirects() -> None:
    today_str = date.today().isoformat()
    provider = GoogleGroundingSearchProvider(["AIza-test"], model="gemini-4-hydrogen")
    mock_post_resp = _mock_gemini_response(
        text=f"{today_str} | 台積電營收創高 | cnyes.com | 台積電受惠 AI 需求帶動營收創高。",
        chunks=[
            {
                "web": {
                    "uri": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc",
                    "title": "news.cnyes.com",
                }
            }
        ],
        supports=[
            {
                "segment": {"text": "台積電營收創高"},
                "groundingChunkIndices": [0],
            }
        ],
    )
    mock_head_resp = MagicMock()
    mock_head_resp.url = "https://news.cnyes.com/news/id/123456"

    with (
        patch("src.services.google_grounding_search.requests.post", return_value=mock_post_resp) as post_mock,
        patch("src.services.google_grounding_search.requests.head", return_value=mock_head_resp),
    ):
        result = provider.search_for_target(
            "台積電 2330.TW 最新消息",
            stock_code="2330.TW",
            stock_name="台積電",
            max_results=5,
            days=3,
        )

    assert result.success is True
    assert result.provider == "GoogleGrounding"
    assert len(result.results) == 1
    item = result.results[0]
    assert item.title == "台積電營收創高"
    assert item.url == "https://news.cnyes.com/news/id/123456"
    assert item.source == "news.cnyes.com"
    assert item.published_date == today_str
    sent_payload = post_mock.call_args.kwargs["json"]
    assert sent_payload["tools"] == [{"google_search": {}}]
    assert "繁體中文" in sent_payload["contents"][0]["parts"][0]["text"]


def test_google_grounding_discards_ungrounded_or_invalid_dates() -> None:
    today = date.today()
    future_str = (today + timedelta(days=5)).isoformat()
    today_str = today.isoformat()
    provider = GoogleGroundingSearchProvider(["AIza-test"], resolve_redirects=False)

    # 1. No grounding chunks -> empty results (anti-hallucination gate)
    no_chunk_resp = _mock_gemini_response(
        text=f"{today_str} | 假新聞 | example.com | 沒有實際搜尋來源。",
        chunks=[],
    )
    with patch("src.services.google_grounding_search.requests.post", return_value=no_chunk_resp):
        r1 = provider.search_for_target("2330.TW", stock_code="2330.TW")
    assert r1.success is True
    assert r1.results == []

    # 2. Invalid/future dates and unmatched chunks are discarded
    mixed_resp = _mock_gemini_response(
        text=(
            f"{future_str} | 未來日期 | cnyes.com | 應丟棄\n"
            "not-a-date | 壞日期 | cnyes.com | 應丟棄\n"
            f"{today_str} | 正常新聞 | unknown-blog.test | 對不上 chunk\n"
            f"{today_str} | 有效新聞 | udn.com | 對得上 chunk"
        ),
        chunks=[
            {"web": {"uri": "https://money.udn.com/story/1", "title": "money.udn.com"}},
            {"web": {"uri": "https://cnyes.com/news/2", "title": "cnyes.com"}},
        ],
    )
    with patch("src.services.google_grounding_search.requests.post", return_value=mixed_resp):
        r2 = provider.search_for_target("2330.TW", stock_code="2330.TW")
    assert len(r2.results) == 1
    assert r2.results[0].title == "有效新聞"
    assert r2.results[0].url == "https://money.udn.com/story/1"


def test_google_grounding_keeps_redirect_url_when_head_fails() -> None:
    today_str = date.today().isoformat()
    provider = GoogleGroundingSearchProvider(["AIza-test"])
    redirect_url = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/xyz"
    mock_post_resp = _mock_gemini_response(
        text=f"{today_str} | 鴻準法說會 | ctee.com.tw | 說明營運展望。",
        chunks=[{"web": {"uri": redirect_url, "title": "ctee.com.tw"}}],
    )
    with (
        patch("src.services.google_grounding_search.requests.post", return_value=mock_post_resp),
        patch("src.services.google_grounding_search.requests.head", side_effect=TimeoutError("head timeout")),
    ):
        res = provider.search_for_target("2354.TW", stock_code="2354.TW", stock_name="鴻準")
    assert len(res.results) == 1
    assert res.results[0].url == redirect_url
    assert res.results[0].source == "ctee.com.tw"


def test_google_grounding_daily_limit_stops_calls() -> None:
    today_str = date.today().isoformat()
    provider = GoogleGroundingSearchProvider(["AIza-test"], daily_limit=2, resolve_redirects=False)
    mock_resp = _mock_gemini_response(
        text=f"{today_str} | 測試 | cnyes.com | 內容",
        chunks=[{"web": {"uri": "https://cnyes.com/1", "title": "cnyes.com"}}],
    )
    with patch("src.services.google_grounding_search.requests.post", return_value=mock_resp) as post_mock:
        assert provider.search_for_target("q1").success is True
        assert provider.search_for_target("q2").success is True
        assert provider.is_available is False
        r3 = provider.search_for_target("q3")
    assert r3.success is False
    assert "daily limit" in (r3.error_message or "").lower()
    assert post_mock.call_count == 2


def test_search_service_escalates_on_timeout_and_cools_down_provider() -> None:
    today_str = date.today().isoformat()
    service = SearchService(
        google_grounding_keys=["AIza-test"],
        search_escalation_seconds=0.1,
    )
    slow_primary = _FakeProvider("SearXNG", delay_seconds=0.4)
    backup_normal = _FakeProvider("SerpAPI")
    service._providers = [slow_primary, backup_normal]

    rescue_resp = SearchResponse(
        query="台積電 2330.TW 股票 最新消息",
        results=[
            SearchResult(
                title="台積電 2330.TW 晶圓代工報價動態",
                snippet="台積電最新接單與產能消息。",
                url="https://news.cnyes.com/news/1",
                source="news.cnyes.com",
                published_date=today_str,
            )
        ],
        provider="GoogleGrounding",
        success=True,
    )
    with patch.object(service._rescue_provider, "search_for_target", return_value=rescue_resp) as rescue_mock:
        r1 = service.search_stock_news("2330.TW", "台積電", max_results=3)
        assert len(backup_normal.calls) == 0  # Line-cutting on timeout: skipped remaining normal providers
        # Second query should skip SearXNG immediately due to cooldown and try backup_normal
        r2 = service.search_stock_news("2317.TW", "鴻海", max_results=3)

    assert r1.success is True
    assert r1.provider == "GoogleGrounding"
    assert len(slow_primary.calls) == 1  # Cooldown prevented calling slow_primary a second time
    assert len(backup_normal.calls) == 1
    assert rescue_mock.call_count == 2
    assert r2.provider == "GoogleGrounding"


def test_search_service_escalates_on_quota_error_and_filtered_empty() -> None:
    today_str = date.today().isoformat()
    service = SearchService(google_grounding_keys=["AIza-test"])

    # Case 1: Quota 429 triggers immediate rescue
    quota_provider = _FakeProvider("Brave", error_message="HTTP 429: Too many request")
    trailing_provider = _FakeProvider("SearXNG")
    service._providers = [quota_provider, trailing_provider]

    rescue_resp = SearchResponse(
        query="q",
        results=[
            SearchResult(
                title="鴻準 2354.TW 營運消息",
                snippet="鴻準最新營收與法說動態。",
                url="https://money.udn.com/1",
                source="money.udn.com",
                published_date=today_str,
            )
        ],
        provider="GoogleGrounding",
        success=True,
    )
    with patch.object(service._rescue_provider, "search_for_target", return_value=rescue_resp):
        res = service.search_stock_news("2354.TW", "鴻準", max_results=3)
    assert res.provider == "GoogleGrounding"
    assert len(trailing_provider.calls) == 0

    # Case 2: Empty filtered results also trigger rescue
    empty_provider = _FakeProvider(
        "Tavily",
        response=SearchResponse(query="q", results=[], provider="Tavily", success=True),
    )
    service._providers = [empty_provider]
    with patch.object(service._rescue_provider, "search_for_target", return_value=rescue_resp):
        res_empty = service.search_stock_news("2354.TW", "鴻準", max_results=3)
    assert res_empty.provider == "GoogleGrounding"
    assert len(res_empty.results) == 1


def test_tw_query_localization_replaces_cn_terms() -> None:
    service = SearchService()
    assert service._brave_search_locale("2330.TW", prefer_chinese=True) == {
        "search_lang": "zh-hant",
        "country": "TW",
    }
    assert service._brave_search_locale("600519", prefer_chinese=True) == {
        "search_lang": "zh-hans",
        "country": "CN",
    }

    fake = _FakeProvider(
        "Tavily",
        response=SearchResponse(query="q", results=[], provider="Tavily", success=True),
    )
    service._providers = [fake]
    service.search_comprehensive_intel("2354.TW", "鴻準", max_searches=6)

    joined_queries = " || ".join(fake.calls)
    assert "公開資訊觀測站" in joined_queries
    assert "證交所" in joined_queries
    assert "cninfo" not in joined_queries
    assert "上交所" not in joined_queries
    assert "深交所" not in joined_queries
    assert "研报" not in joined_queries

    fake.calls.clear()
    service.search_stock_price_fallback("2354.TW", "鴻準", max_attempts=2)
    assert any("台股" in q or "報價" in q for q in fake.calls)
