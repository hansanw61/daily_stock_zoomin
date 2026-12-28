# -*- coding: utf-8 -*-
"""Standalone FastAPI application for Taiwan stock strategy analysis."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from tw_strategy_app.ai_interpreter import (
    AiCallOptions,
    discover_local_models,
    get_llm_status,
    interpret_with_llm,
    list_ai_providers_status,
)
from tw_strategy_app.config import (
    TwStrategySettings,
    load_settings,
    normalize_ai_provider,
    normalize_provider,
    resolve_sqlite_db_path,
)
from tw_strategy_app.market_store import SharedTwMarketDataStore, normalize_tw_symbol
from tw_strategy_app.stock_directory import TwStockDirectory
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
    code: str = Field(..., min_length=1, max_length=30)
    market_hint: str = Field(default="AUTO", max_length=8)
    strategies: List[str] = Field(default_factory=list)
    provider: Optional[str] = Field(default=None, max_length=32)
    days: Optional[int] = Field(default=None, ge=30, le=1000)
    include_institutional: bool = Field(default=True)
    institutional_days: Optional[int] = Field(default=None, ge=1, le=20)
    force_refresh: bool = Field(default=False)
    cache_only: bool = Field(default=False)
    auto_add_env: Optional[bool] = Field(default=None)


AI_CACHE_TTL_SECONDS = 12 * 60 * 60


class AIAnalyzeRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=30)
    market_hint: str = Field(default="AUTO", max_length=8)
    strategies: List[str] = Field(default_factory=list)
    provider: Optional[str] = Field(default=None, max_length=32)
    days: Optional[int] = Field(default=None, ge=30, le=1000)
    include_institutional: bool = Field(default=True)
    institutional_days: Optional[int] = Field(default=None, ge=1, le=20)
    ai_provider: Optional[str] = Field(default=None, max_length=32)
    ai_model: Optional[str] = Field(default=None, max_length=120)
    local_base_url: Optional[str] = Field(default=None, max_length=256)
    vertex_project: Optional[str] = Field(default=None, max_length=128)
    vertex_location: Optional[str] = Field(default=None, max_length=64)
    force_refresh: bool = Field(default=False)


def _build_ai_cache_key(
    *,
    code: str,
    strategies: List[str],
    ai_provider: str,
    ai_model: str,
    include_institutional: bool,
) -> str:
    payload = {
        "code": str(code or "").strip().upper(),
        "strategies": sorted({str(s).strip() for s in strategies if str(s).strip()}),
        "ai_provider": str(ai_provider or "auto").strip().lower(),
        "ai_model": str(ai_model or "").strip(),
        "include_institutional": bool(include_institutional),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _is_ascii_only(text: str) -> bool:
    return bool(text) and all(ord(ch) < 128 for ch in text)


def _is_empty_kline_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    return any(
        token in msg
        for token in ("empty k-line data", "no cached k-line", "returned empty", "no data found")
    )


def _build_symbol_404(raw_code: str, status: str, suggestions: List[Dict[str, Any]]) -> HTTPException:
    is_ambiguous = status == "ambiguous"
    return HTTPException(
        status_code=404,
        detail={
            "error_code": "SYMBOL_AMBIGUOUS" if is_ambiguous else "SYMBOL_NOT_FOUND",
            "message": (
                f"「{raw_code}」有多筆相符股票，請選擇要分析的標的："
                if is_ambiguous
                else f"找不到股票「{raw_code}」，請確認輸入或從以下建議選擇："
            ),
            "query": raw_code,
            "suggestions": suggestions,
        },
    )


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
    stock_directory: Optional[TwStockDirectory] = None,
    llm_caller: Optional[Callable[..., Any]] = None,
    llm_transport: Optional[Any] = None,
    local_http_client: Optional[Any] = None,
) -> FastAPI:
    """Create the standalone Taiwan Stock Strategy FastAPI application."""
    cfg = settings if settings is not None else load_settings()
    market_store = store if store is not None else SharedTwMarketDataStore(cfg)
    wl_sync = watchlist_sync if watchlist_sync is not None else TwWatchlistEnvSync()
    directory = stock_directory if stock_directory is not None else TwStockDirectory()

    app = FastAPI(title="Taiwan Stock Strategy Studio", version="0.1.0")
    app.state.settings = cfg
    app.state.market_store = market_store
    app.state.watchlist_sync = wl_sync
    app.state.stock_directory = directory
    app.state.llm_caller = llm_caller
    app.state.llm_transport = llm_transport
    app.state.local_http_client = local_http_client

    def _enrich_stock_name(bundle: Any) -> None:
        cur_name = str(getattr(bundle, "stock_name", "") or "").strip()
        if not cur_name or cur_name.upper() == bundle.code.upper() or _is_ascii_only(cur_name):
            zh_name = app.state.stock_directory.lookup_name(bundle.code, allow_network=False)
            if zh_name:
                bundle.stock_name = zh_name
                if isinstance(getattr(bundle, "quote", None), dict):
                    bundle.quote["name"] = zh_name

    def _resolve_and_load_bundle(
        raw_code: str,
        *,
        market_hint: str,
        provider: str,
        days: Optional[int],
        include_institutional: bool,
        institutional_days: Optional[int],
        force_refresh: bool,
        cache_only: bool,
    ) -> Any:
        res = app.state.stock_directory.resolve_or_suggest(raw_code, market_hint=market_hint, limit=8)
        if res["status"] in ("ambiguous", "not_found"):
            raise _build_symbol_404(raw_code, res["status"], res["suggestions"])

        candidates: List[str] = list(res.get("candidates") or [])
        last_exc: Optional[Exception] = None
        all_empty_errors = True
        for cand in candidates:
            cand_hint = "TWO" if cand.endswith(".TWO") else "TW"
            try:
                bundle = app.state.market_store.get_market_bundle(
                    cand,
                    market_hint=cand_hint,
                    provider=provider,
                    days=days,
                    include_institutional=include_institutional,
                    institutional_days=institutional_days,
                    force_refresh=force_refresh,
                    cache_only=cache_only,
                )
                _enrich_stock_name(bundle)
                return bundle
            except RuntimeError as exc:
                last_exc = exc
                if not _is_empty_kline_error(exc):
                    all_empty_errors = False
                    raise

        if all_empty_errors and res["status"] == "probe":
            suggestions = [
                e.to_dict() for e in app.state.stock_directory.search(raw_code, limit=8, allow_network=False)
            ]
            raise _build_symbol_404(raw_code, "not_found", suggestions)
        if last_exc is not None:
            raise last_exc
        suggestions = [
            e.to_dict() for e in app.state.stock_directory.search(raw_code, limit=8, allow_network=False)
        ]
        raise _build_symbol_404(raw_code, "not_found", suggestions)

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        return HTMLResponse(content=html, headers=_NO_CACHE_HEADERS)

    @app.get("/api/health")
    async def health() -> Dict[str, Any]:
        llm_ok, llm_model = await run_in_threadpool(get_llm_status, app.state.settings)
        if app.state.llm_caller is not None or app.state.llm_transport is not None:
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

    @app.get("/api/llm/providers")
    async def get_llm_providers() -> Dict[str, Any]:
        data = await run_in_threadpool(list_ai_providers_status, app.state.settings)
        if app.state.llm_caller is not None:
            for item in data["providers"]:
                if item["id"] == "auto":
                    item["configured"] = True
                    item["status_hint"] = "已注入測試用 LLM caller"
        return data

    @app.get("/api/llm/local-models")
    async def get_local_models(
        base_url: Optional[str] = Query(default=None, max_length=256),
    ) -> Dict[str, Any]:
        eff_url = (base_url or "").strip() or app.state.settings.local_base_url
        try:
            return await run_in_threadpool(
                discover_local_models,
                eff_url,
                http_client=app.state.local_http_client,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/settings")
    async def get_settings() -> Dict[str, Any]:
        return app.state.settings.to_public_dict()

    @app.get("/api/strategies")
    async def get_strategies() -> Dict[str, Any]:
        return _grouped_strategies()

    @app.get("/api/symbols/search")
    async def search_symbols(
        q: str = Query(..., min_length=1, max_length=30),
        limit: int = Query(default=8, ge=1, le=20),
    ) -> Dict[str, Any]:
        def _search() -> Dict[str, Any]:
            items = [e.to_dict() for e in app.state.stock_directory.search(q, limit=limit)]
            return {"query": q, "count": len(items), "items": items}

        return await run_in_threadpool(_search)

    @app.get("/api/watchlist")
    async def get_watchlist(provider: Optional[str] = Query(default=None)) -> Dict[str, Any]:
        def _load() -> Dict[str, Any]:
            prov = normalize_provider(provider, default=app.state.settings.provider)
            codes = app.state.watchlist_sync.list_tw_stocks()
            items = []
            for c in codes:
                item = app.state.market_store.inspect_code_cache_status(c, prov)
                cur_name = str(item.get("name") or "").strip()
                if not cur_name or _is_ascii_only(cur_name):
                    zh_name = app.state.stock_directory.lookup_name(item["code"], allow_network=False)
                    if zh_name:
                        item["name"] = zh_name
                items.append(item)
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
            eff_provider = normalize_provider(payload.provider, default=app.state.settings.provider)
            bundle = _resolve_and_load_bundle(
                payload.code,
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
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            logger.warning("[tw-app] Analyze failed: %s", exc)
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/analyze/ai")
    async def analyze_ai(payload: AIAnalyzeRequest) -> Dict[str, Any]:
        def _run() -> Dict[str, Any]:
            eff_provider = normalize_provider(payload.provider, default=app.state.settings.provider)
            eff_ai_provider = normalize_ai_provider(
                payload.ai_provider,
                default=app.state.settings.ai_provider,
            )
            eff_ai_model = (payload.ai_model or "").strip() or app.state.settings.ai_model
            ai_opts = AiCallOptions(
                provider=eff_ai_provider,
                model=eff_ai_model,
                vertex_project=(payload.vertex_project or "").strip() or app.state.settings.vertex_project,
                vertex_location=(payload.vertex_location or "").strip() or app.state.settings.vertex_location,
                local_base_url=(payload.local_base_url or "").strip() or app.state.settings.local_base_url,
                temperature=app.state.settings.ai_temperature,
                max_output_tokens=app.state.settings.ai_max_output_tokens,
            )
            shared_cache = getattr(app.state.market_store, "_shared_cache", None)
            res = app.state.stock_directory.resolve_or_suggest(
                payload.code, market_hint=payload.market_hint, limit=8
            )
            if res["status"] in ("ambiguous", "not_found"):
                raise _build_symbol_404(payload.code, res["status"], res["suggestions"])

            if not payload.force_refresh and shared_cache is not None and res["status"] == "resolved":
                for cand in res.get("candidates") or []:
                    cache_key = _build_ai_cache_key(
                        code=cand,
                        strategies=payload.strategies,
                        ai_provider=eff_ai_provider,
                        ai_model=eff_ai_model,
                        include_institutional=payload.include_institutional,
                    )
                    cached = shared_cache.get_ai_result(cache_key, ttl_seconds=AI_CACHE_TTL_SECONDS)
                    if cached is not None:
                        return cached

            bundle = _resolve_and_load_bundle(
                payload.code,
                market_hint=payload.market_hint,
                provider=eff_provider,
                days=payload.days,
                include_institutional=payload.include_institutional,
                institutional_days=payload.institutional_days,
                force_refresh=False,
                cache_only=False,
            )
            cache_key = _build_ai_cache_key(
                code=bundle.code,
                strategies=payload.strategies,
                ai_provider=eff_ai_provider,
                ai_model=eff_ai_model,
                include_institutional=payload.include_institutional,
            )
            if not payload.force_refresh and shared_cache is not None:
                cached = shared_cache.get_ai_result(cache_key, ttl_seconds=AI_CACHE_TTL_SECONDS)
                if cached is not None:
                    return cached

            evaluation = evaluate_strategies(bundle.df, bundle.code, selected_ids=payload.strategies)
            result = interpret_with_llm(
                bundle,
                evaluation,
                payload.strategies,
                options=ai_opts,
                settings=app.state.settings,
                llm_caller=app.state.llm_caller,
                transport=app.state.llm_transport,
            )
            created_at = ""
            if shared_cache is not None:
                try:
                    created_at = shared_cache.save_ai_result(cache_key, bundle.code, result)
                except Exception as exc:
                    logger.warning("[tw-app] Failed to persist AI cache for %s: %s", bundle.code, exc)
            result["cache_hit"] = False
            result["cached_at"] = created_at
            result["cache_ttl_seconds"] = AI_CACHE_TTL_SECONDS
            return result

        try:
            return await run_in_threadpool(_run)
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            logger.warning("[tw-app] AI interpretation failed: %s", exc)
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    return app
