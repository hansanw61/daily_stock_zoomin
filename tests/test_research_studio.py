# -*- coding: utf-8 -*-
"""Offline unit tests for the standalone research_studio package."""

from __future__ import annotations

import base64
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
import requests
from fastapi.testclient import TestClient

from research_studio.app import create_app
from research_studio.config import (
    StudioConfig,
    StudioSettings,
    Target,
    get_target,
    load_config,
    resolve_model,
)
from research_studio.gemini_client import GeminiClient, GeminiError, GeminiResult
from research_studio.market_data import (
    MarketData,
    build_kline_payload,
    fetch_institutional_series,
    summarize_kline,
)
from research_studio.pipeline import generate_report
from research_studio.renderer import render_report
from research_studio.web_sources import WebSource, fetch_url_text


def _sample_df(rows: int = 70) -> pd.DataFrame:
    dates = pd.date_range("2026-01-01", periods=rows, freq="D")
    return pd.DataFrame(
        {
            "date": dates,
            "open": [100.0 + i for i in range(rows)],
            "high": [102.0 + i for i in range(rows)],
            "low": [99.0 + i for i in range(rows)],
            "close": [101.0 + i for i in range(rows)],
            "volume": [1000 + i * 10 for i in range(rows)],
        }
    )


def _fake_response(status_code: int = 200, json_data=None, text: str = "", headers=None):
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.text = text
    resp.headers = headers or {}
    resp.encoding = "utf-8"
    resp.apparent_encoding = "utf-8"
    resp.json.return_value = json_data if json_data is not None else {}
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"HTTP {status_code}")
    else:
        resp.raise_for_status.return_value = None
    return resp


def test_load_config_default_and_validation(tmp_path: Path):
    cfg = load_config()
    assert len(cfg.targets) >= 2
    tw_2317 = get_target(cfg, "tw_2317")
    assert tw_2317.symbol == "2317.TW"
    assert tw_2317.fetch_institutional is True
    with pytest.raises(KeyError):
        get_target(cfg, "nonexistent")

    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text(
        """
targets:
  - id: a
    label: A
    type: stock
    market: tw
    symbol: 2317.TW
  - id: a
    label: A2
    type: stock
    market: tw
    symbol: 2330.TW
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate target id"):
        load_config(dup_yaml)

    bad_type_yaml = tmp_path / "bad.yaml"
    bad_type_yaml.write_text(
        """
targets:
  - id: bad
    label: Bad
    type: crypto
    market: us
    symbol: BTC
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Invalid target type"):
        load_config(bad_type_yaml)


def test_resolve_model_precedence():
    app_cfg = SimpleNamespace(litellm_model="gemini/gemini-4-hydrogen", gemini_model="gemini-3.5-flash-lite")
    assert resolve_model(StudioSettings(model=""), app_cfg) == "gemini-4-hydrogen"
    assert resolve_model(StudioSettings(model="gemini-2.5-pro"), app_cfg) == "gemini-2.5-pro"
    no_litellm = SimpleNamespace(litellm_model="", gemini_model="gemini-3.5-flash-lite")
    assert resolve_model(StudioSettings(model=""), no_litellm) == "gemini-3.5-flash-lite"


def test_build_kline_payload_and_summary():
    df = _sample_df(70)
    payload = build_kline_payload(df)
    assert len(payload["dates"]) == 70
    assert len(payload["ohlc"]) == 70
    assert len(payload["volume"]) == 70
    # ECharts order: [open, close, low, high]
    assert payload["ohlc"][0] == [100.0, 101.0, 99.0, 102.0]
    assert payload["ma5"][:4] == [None, None, None, None]
    assert payload["ma5"][4] == 103.0
    assert payload["ma60"][58] is None
    assert payload["ma60"][59] is not None

    summary = summarize_kline(df)
    assert summary["bars"] == 70
    assert summary["latest_close"] == 170.0
    assert summary["day_chg_pct"] is not None
    assert summary["chg_20d_pct"] is not None
    assert summary["vol_ratio_5_20"] is not None


def test_fetch_institutional_series_converts_lots_and_skips_none():
    class FakeFetcher:
        def __init__(self):
            self.calls = []

        def get_institutional_net(self, stock_code: str, date: str | None = None):
            self.calls.append((stock_code, date))
            if date == "20260602":
                return None
            return {
                "stock_code": "2317",
                "date": date,
                "foreign_net": 12500,
                "trust_net": -3000,
                "dealer_net": 500,
                "total_net": 10000,
            }

    fake = FakeFetcher()
    series = fetch_institutional_series(
        "2317.TW",
        ["2026-06-01", "2026-06-02", "2026-06-03"],
        fetcher=fake,
    )
    assert len(series) == 2
    assert series[0] == {
        "date": "2026-06-01",
        "foreign": 12,
        "trust": -3,
        "dealer": 0,
        "total": 10,
    }
    assert series[1]["date"] == "2026-06-03"

    non_tw_fake = FakeFetcher()
    assert fetch_institutional_series("AAPL", ["2026-06-01"], fetcher=non_tw_fake) == []
    assert non_tw_fake.calls == []


def test_build_pdf_parts_inline_and_files_api(monkeypatch):
    client = GeminiClient(api_key="test-key", model="gemini/gemini-4-hydrogen")
    assert client.model == "gemini-4-hydrogen"

    pdf_bytes = b"%PDF-1.4 hello world"
    parts, uploaded = client.build_pdf_parts([("a.pdf", pdf_bytes)], inline_max_bytes=1024)
    assert uploaded == []
    assert parts[0]["inlineData"]["mimeType"] == "application/pdf"
    assert base64.b64decode(parts[0]["inlineData"]["data"]) == pdf_bytes

    post_calls = []

    def fake_post(url, headers=None, json=None, data=None, timeout=None):
        post_calls.append((url, headers, json, data))
        if len(post_calls) == 1:
            return _fake_response(
                status_code=200,
                headers={"x-goog-upload-url": "https://upload.example/session-1"},
            )
        return _fake_response(
            status_code=200,
            json_data={
                "file": {
                    "name": "files/abc123",
                    "uri": "https://generativelanguage.googleapis.com/v1beta/files/abc123",
                    "state": "PROCESSING",
                }
            },
        )

    def fake_get(url, headers=None, timeout=None):
        assert url.endswith("/files/abc123")
        return _fake_response(
            status_code=200,
            json_data={
                "name": "files/abc123",
                "uri": "https://generativelanguage.googleapis.com/v1beta/files/abc123",
                "state": "ACTIVE",
            },
        )

    monkeypatch.setattr("research_studio.gemini_client.requests.post", fake_post)
    monkeypatch.setattr("research_studio.gemini_client.requests.get", fake_get)
    monkeypatch.setattr("research_studio.gemini_client.time.sleep", lambda _s: None)

    parts2, uploaded2 = client.build_pdf_parts([("big.pdf", pdf_bytes)], inline_max_bytes=4)
    assert uploaded2 == ["files/abc123"]
    assert parts2 == [
        {
            "fileData": {
                "mimeType": "application/pdf",
                "fileUri": "https://generativelanguage.googleapis.com/v1beta/files/abc123",
            }
        }
    ]
    assert len(post_calls) == 2


def test_gemini_generate_parses_text_sources_and_errors(monkeypatch):
    client = GeminiClient(api_key="test-key", model="gemini-4-hydrogen")

    ok_body = {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {
                    "parts": [
                        {"text": "internal thought", "thought": True},
                        {"text": "## 一句話結論\n偏多。"},
                    ]
                },
                "groundingMetadata": {
                    "groundingChunks": [
                        {"web": {"uri": "https://example.com/1", "title": "Source 1"}},
                        {"web": {"uri": "https://example.com/1", "title": "Source 1 dup"}},
                        {"web": {"uri": "https://example.com/2", "title": "Source 2"}},
                    ]
                },
            }
        ],
        "usageMetadata": {"totalTokenCount": 42},
    }
    monkeypatch.setattr(
        "research_studio.gemini_client.requests.post",
        lambda *a, **kw: _fake_response(200, json_data=ok_body),
    )
    res = client.generate("hello")
    assert res.text == "## 一句話結論\n偏多。"
    assert len(res.sources) == 2
    assert res.usage == {"totalTokenCount": 42}

    monkeypatch.setattr(
        "research_studio.gemini_client.requests.post",
        lambda *a, **kw: _fake_response(400, json_data={"error": {"message": "Bad request"}}),
    )
    with pytest.raises(GeminiError, match="Bad request"):
        client.generate("hello")

    safety_body = {"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]}
    monkeypatch.setattr(
        "research_studio.gemini_client.requests.post",
        lambda *a, **kw: _fake_response(200, json_data=safety_body),
    )
    with pytest.raises(GeminiError, match="SAFETY"):
        client.generate("hello")


def test_fetch_url_text_success_error_and_scheme(monkeypatch):
    bad = fetch_url_text("ftp://example.com/file")
    assert bad.ok is False

    html_doc = "<html><head><title>測試新聞</title></head><body><p>" + ("台股表現強勁。" * 50) + "</p></body></html>"
    monkeypatch.setattr(
        "research_studio.web_sources.requests.get",
        lambda *a, **kw: _fake_response(200, text=html_doc),
    )
    ok = fetch_url_text("https://example.com/news", timeout=5, max_chars=80)
    assert ok.ok is True
    assert len(ok.text) <= 83
    assert ok.text.endswith("...")

    def boom(*a, **kw):
        raise requests.ConnectionError("network down")

    monkeypatch.setattr("research_studio.web_sources.requests.get", boom)
    err = fetch_url_text("https://example.com/fail", timeout=5)
    assert err.ok is False
    assert "network down" in err.error


def test_render_report_escapes_html_and_includes_chart_and_print():
    target = Target(id="tw_2317", label="鴻海（2317.TW）", type="stock", market="tw", symbol="2317.TW")
    html = render_report(
        {
            "target": target,
            "generated_at": "2026-12-20 13:00:00",
            "model": "gemini-4-hydrogen",
            "data_source": "yfinance",
            "summary": {"as_of_date": "2026-12-19", "latest_close": 200.0, "day_chg_pct": 1.5, "chg_20d_pct": 4.2, "ma5": 198.0, "ma20": 195.0, "ma60": 190.0, "vol_ratio_5_20": 1.1},
            "kline": {"dates": ["2026-12-19"], "ohlc": [[198, 200, 197, 201]], "volume": [10000], "ma5": [198], "ma20": [195], "ma60": [190]},
            "institutional": [{"date": "2026-12-19", "foreign": 120, "trust": 30, "dealer": -10, "total": 140}],
            "analysis_markdown": "## 一句話結論\n測試 <script>alert(1)</script>",
            "pdf_names": ["broker.pdf"],
            "web_sources": [WebSource(url="https://example.com", title="Ex", text="ok", ok=True)],
            "grounding_sources": [{"title": "G", "uri": "https://g.example.com"}],
            "errors": [],
            "warnings": [],
        }
    )
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "KLINE_DATA" in html
    assert "INST_DATA" in html
    assert "列印／另存 PDF" in html


def test_pipeline_generate_report_and_guards(monkeypatch, tmp_path: Path):
    cfg = StudioConfig(
        settings=StudioSettings(output_dir=str(tmp_path)),
        targets=[
            Target(id="tw_2317", label="鴻海（2317.TW）", type="stock", market="tw", symbol="2317.TW", fetch_institutional=True),
        ],
    )
    app_cfg_no_key = SimpleNamespace(gemini_api_keys=[], gemini_api_key="", litellm_model="", gemini_model="gemini-4-hydrogen")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        generate_report("tw_2317", studio_cfg=cfg, app_cfg=app_cfg_no_key)

    fake_client = MagicMock(spec=GeminiClient)
    fake_client.model = "gemini-4-hydrogen"
    fake_client.build_pdf_parts.return_value = ([{"inlineData": {"mimeType": "application/pdf", "data": "abc"}}], ["files/temp1"])
    fake_client.generate.return_value = GeminiResult(
        text="## 一句話結論\n測試報告。",
        sources=[{"title": "Test Source", "uri": "https://example.com"}],
    )

    monkeypatch.setattr(
        "research_studio.pipeline.collect_market_data",
        lambda t, s: MarketData(
            kline_payload={"dates": ["2026-12-19"], "ohlc": [[10, 11, 9, 12]], "volume": [100], "ma5": [10], "ma20": [10], "ma60": [10]},
            summary={"as_of_date": "2026-12-19", "latest_close": 11.0},
            institutional=[],
            source="mock",
        ),
    )
    monkeypatch.setattr("research_studio.pipeline.fetch_all", lambda *a, **kw: [])

    app_cfg_ok = SimpleNamespace(gemini_api_keys=["k"], gemini_api_key="k", litellm_model="gemini/gemini-4-hydrogen", gemini_model="gemini-4-hydrogen")
    result = generate_report(
        "tw_2317",
        pdfs=[("valid.pdf", b"%PDF-1.4 content"), ("notes.txt", b"not a pdf")],
        studio_cfg=cfg,
        app_cfg=app_cfg_ok,
        client=fake_client,
        now=datetime(2026, 12, 20, 13, 30, 0),
    )
    assert result.path.exists()
    assert result.filename == "tw_2317_20261220_133000.html"
    assert any("notes.txt" in w for w in result.warnings)
    fake_client.delete_files.assert_called_once_with(["files/temp1"])


def test_fastapi_routes_and_path_traversal_guard(monkeypatch, tmp_path: Path):
    cfg = StudioConfig(
        settings=StudioSettings(output_dir=str(tmp_path)),
        targets=[Target(id="tw_2317", label="鴻海（2317.TW）", type="stock", market="tw", symbol="2317.TW")],
    )
    app = create_app(cfg)
    client = TestClient(app)

    r_targets = client.get("/api/targets")
    assert r_targets.status_code == 200
    assert r_targets.json()[0]["id"] == "tw_2317"

    fake_path = tmp_path / "tw_2317_20261220_133000.html"
    fake_path.write_text("<html>ok</html>", encoding="utf-8")

    monkeypatch.setattr(
        "research_studio.app.generate_report",
        lambda *a, **kw: SimpleNamespace(path=fake_path, filename=fake_path.name, warnings=[]),
    )
    r_create = client.post(
        "/api/reports",
        data={"target_id": "tw_2317", "urls": "https://example.com"},
        files=[("files", ("a.pdf", b"%PDF-1.4 x", "application/pdf"))],
    )
    assert r_create.status_code == 200
    assert r_create.json()["url"] == f"/reports/{fake_path.name}"

    r_get = client.get(f"/reports/{fake_path.name}")
    assert r_get.status_code == 200
    assert "ok" in r_get.text

    assert client.get("/reports/..%2Fsecret.html").status_code == 404
    assert client.get("/reports/not_exists.html").status_code == 404
