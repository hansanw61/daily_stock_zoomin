# -*- coding: utf-8 -*-
"""Standalone FastAPI application for Taiwan stock strategy analysis."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from tw_strategy_app.ai_interpreter import get_llm_status, interpret_with_llm
from tw_strategy_app.config import (
    TwStrategySettings,
    load_settings,
    normalize_provider,
    resolve_sqlite_db_path,
)
from tw_strategy_app.market_store import SharedTwMarketDataStore, normalize_tw_symbol
from tw_strategy_app.strategy_engine import evaluate_strategies, list_strategy_specs
from tw_strategy_app.watchlist_sync import TwWatchlistEnvSync

logger = logging.getLogger(__name__)

INDEX_HTML_PATH = Path(__file__).resolve().parent / "templates" / "index.html"
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


class AnalyzeRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=20)
    market_hint: str = Field(default="TW", max_length=4)
    strategies: List[str] = Field(default_factory=list)
    provider: Optional[str] = Field(default=None, max_length=32)
    days: Optional[int] = Field(default=None, ge=30, le=1000)
    include_institutional: bool = Field(default=True)
    institutional_days: Optional[int] = Field(default=None, ge=1, le=20)
    force_refresh: bool = Field(default=False)
    cache_only: bool = Field(default=False)
    auto_add_env: Optional[bool] = Field(default=None)


class AIAnalyzeRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=20)
    market_hint: str = Field(default="TW", max_length=4)
    strategies: List[str] = Field(default_factory=list)
    provider: Optional[str] = Field(default=None, max_length=32)
    days: Optional[int] = Field(default=None, ge=30, le=1000)
    include_institutional: bool = Field(default=True)
    institutional_days: Optional[int] = Field(default=None, ge=1, le=20)


def _check_yuanta_configured() -> bool:
    try:
        from data_provider.yuanta_spark_fetcher import YuantaSparkFetcher

        return bool(YuantaSparkFetcher.has_configured_credentials())
    except Exception:
        return False


def _grouped_strategies() -> Dict[str, Any]:
    items = list_strategy_specs()
    counts = {
        "all": len(items),
        "quant": sum(1 for x in items if x["category"] == "quant"),
        "trend": sum(1 for x in items if x["category"] == "trend"),
        "pattern_reversal": sum(1 for x in items if x["category"] in ("pattern", "reversal")),
    }
    return {"items": items, "counts": counts}


def create_app(
    settings: Optional[TwStrategySettings] = None,
    *,
    store: Optional[SharedTwMarketDataStore] = None,
    watchlist_sync: Optional[TwWatchlistEnvSync] = None,
    llm_caller: Optional[Callable[..., Any]] = None,
) -> FastAPI:
    """Create the standalone Taiwan Stock Strategy FastAPI application."""
    cfg = settings if settings is not None else load_settings()
    market_store = store if store is not None else SharedTwMarketDataStore(cfg)
    wl_sync = watchlist_sync if watchlist_sync is not None else TwWatchlistEnvSync()

    app = FastAPI(title="Taiwan Stock Strategy Studio", version="0.1.0")
    app.state.settings = cfg
    app.state.market_store = market_store
    app.state.watchlist_sync = wl_sync
    app.state.llm_caller = llm_caller

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        return HTMLResponse(content=html, headers=_NO_CACHE_HEADERS)

    @app.get("/api/health")
    async def health() -> Dict[str, Any]:
        llm_ok, llm_model = await run_in_threadpool(get_llm_status)
        if app.state.llm_caller is not None:
            llm_ok = True
            llm_model = llm_model or "injected"
        db_exists = False
        try:
            db_exists = resolve_sqlite_db_path().exists()
        except Exception:
            db_exists = False
        return {
            "status": "ok",
            "default_provider": app.state.settings.provider,
            "fallback_to_yfinance": app.state.settings.fallback_to_yfinance,
            "yuanta_configured": _check_yuanta_configured(),
            "llm_available": llm_ok,
            "llm_model": llm_model,
            "db_path_exists": db_exists,
        }

    @app.get("/api/settings")
    async def get_settings() -> Dict[str, Any]:
        return app.state.settings.to_public_dict()

    @app.get("/api/strategies")
    async def get_strategies() -> Dict[str, Any]:
        return _grouped_strategies()

    @app.get("/api/watchlist")
    async def get_watchlist(provider: Optional[str] = Query(default=None)) -> Dict[str, Any]:
        def _load() -> Dict[str, Any]:
            prov = normalize_provider(provider, default=app.state.settings.provider)
            codes = app.state.watchlist_sync.list_tw_stocks()
            items = [app.state.market_store.inspect_code_cache_status(c, prov) for c in codes]
            return {"provider": prov, "count": len(items), "items": items}

        try:
            return await run_in_threadpool(_load)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/watchlist/{code}")
    async def delete_watchlist(code: str) -> Dict[str, Any]:
        try:
            result = await run_in_threadpool(app.state.watchlist_sync.remove_stock_from_env, code)
            return result
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/shared-data/{code}")
    async def get_shared_data(
        code: str,
        market_hint: str = Query(default="TW"),
        provider: Optional[str] = Query(default=None),
        days: Optional[int] = Query(default=None, ge=30, le=1000),
        include_institutional: bool = Query(default=True),
        institutional_days: Optional[int] = Query(default=None, ge=1, le=20),
        cache_only: bool = Query(default=False),
    ) -> Dict[str, Any]:
        def _load() -> Dict[str, Any]:
            bundle = app.state.market_store.get_market_bundle(
                code,
                market_hint=market_hint,
                provider=provider,
                days=days,
                include_institutional=include_institutional,
                institutional_days=institutional_days,
                force_refresh=False,
                cache_only=cache_only,
            )
            return bundle.to_shared_payload()

        try:
            return await run_in_threadpool(_load)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/analyze")
    async def analyze(payload: AnalyzeRequest) -> Dict[str, Any]:
        def _run() -> Dict[str, Any]:
            code = normalize_tw_symbol(payload.code, market_hint=payload.market_hint)
            eff_provider = normalize_provider(payload.provider, default=app.state.settings.provider)
            bundle = app.state.market_store.get_market_bundle(
                code,
                market_hint=payload.market_hint,
                provider=eff_provider,
                days=payload.days,
                include_institutional=payload.include_institutional,
                institutional_days=payload.institutional_days,
                force_refresh=payload.force_refresh,
                cache_only=payload.cache_only,
            )
            evaluation = evaluate_strategies(bundle.df, bundle.code, selected_ids=payload.strategies)

            should_add = (
                app.state.settings.auto_add_env
                if payload.auto_add_env is None
                else bool(payload.auto_add_env)
            )
            wl_result: Dict[str, Any] = {
                "code": bundle.code,
                "added": False,
                "already_present": False,
                "skipped": not should_add,
            }
            if should_add:
                try:
                    wl_result = app.state.watchlist_sync.ensure_stock_in_env(bundle.code)
                    wl_result["skipped"] = False
                except Exception as exc:
                    logger.warning("[tw-app] Failed to sync %s into .env: %s", bundle.code, exc)
                    bundle.warnings.append("分析完成，但自動寫入 .env STOCK_LIST 失敗。")
                    wl_result["error"] = str(exc)

            return {
                "code": bundle.code,
                "stock_name": bundle.stock_name,
                "provider_requested": bundle.provider_requested,
                "provider_used": bundle.provider_used,
                "kline_source": bundle.kline_source,
                "quote_source": bundle.quote_source,
                "institutional_source": bundle.institutional_source,
                "cache_hits": bundle.cache_hits,
                "warnings": bundle.warnings,
                "quote": bundle.quote,
                "institutional": bundle.institutional,
                "watchlist_sync": wl_result,
                **evaluation,
            }

        try:
            return await run_in_threadpool(_run)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            logger.warning("[tw-app] Analyze failed: %s", exc)
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/analyze/ai")
    async def analyze_ai(payload: AIAnalyzeRequest) -> Dict[str, Any]:
        def _run() -> Dict[str, Any]:
            code = normalize_tw_symbol(payload.code, market_hint=payload.market_hint)
            eff_provider = normalize_provider(payload.provider, default=app.state.settings.provider)
            bundle = app.state.market_store.get_market_bundle(
                code,
                market_hint=payload.market_hint,
                provider=eff_provider,
                days=payload.days,
                include_institutional=payload.include_institutional,
                institutional_days=payload.institutional_days,
                force_refresh=False,
                cache_only=False,
            )
            evaluation = evaluate_strategies(bundle.df, bundle.code, selected_ids=payload.strategies)
            return interpret_with_llm(
                bundle,
                evaluation,
                payload.strategies,
                llm_caller=app.state.llm_caller,
            )

        try:
            return await run_in_threadpool(_run)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            logger.warning("[tw-app] AI interpretation failed: %s", exc)
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    return app
