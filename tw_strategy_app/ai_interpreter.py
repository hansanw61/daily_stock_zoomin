# -*- coding: utf-8 -*-
"""Multi-provider on-demand AI strategy interpreter for tw_strategy_app (no news search).

Supports:
  - ``auto``: reuses repository GeminiAnalyzer / .env routing (with direct env fallback)
  - ``gemini``: Google AI Studio Gemini API (GEMINI_API_KEY / GOOGLE_API_KEY)
  - ``vertexai``: Google Cloud Vertex AI (ADC + project/location or VERTEXAI_API_KEY)
  - ``openrouter``: OpenRouter (OPENROUTER_API_KEY)
  - ``local``: Local LLMs via Ollama or OpenAI-compatible servers (LM Studio / vLLM / llama.cpp)
"""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import ipaddress
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

import httpx
from json_repair import repair_json

from src.llm.native_resolve import url_origin
from src.llm.response_content import strip_leading_think_wrapper
from src.llm.transport import dispatch_completion
from tw_strategy_app.config import TwStrategySettings, normalize_ai_provider
from tw_strategy_app.market_store import TwMarketBundle
from tw_strategy_app.strategy_engine import STRATEGY_SPEC_MAP, load_strategy_instructions

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "你是專業的台灣股市量化與技術分析顧問。請一律使用繁體中文（台灣用語）回答。"
    "你只能依據提供的 K 線、技術指標、量化因子、策略檢核表與三大法人資料做分析，"
    "嚴禁杜撰新聞、財報或未提供的數據。請只回傳合法 JSON 物件，不要加上額外說明文字。"
)

_PROVIDER_DEFAULT_MODELS: Dict[str, str] = {
    "gemini": "gemini-2.5-flash",
    "vertexai": "gemini-3-flash-preview",
    "openrouter": "google/gemini-2.5-flash",
    "local": "qwen3:8b",
}

_PROVIDER_SUGGESTED_MODELS: Dict[str, List[str]] = {
    "auto": [],
    "gemini": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.5-flash-lite"],
    "vertexai": ["gemini-3-flash-preview", "gemini-2.5-flash", "gemini-2.5-pro", "anthropic/claude-sonnet-4-6"],
    "openrouter": [
        "google/gemini-2.5-flash",
        "deepseek/deepseek-chat-v3-0324",
        "anthropic/claude-3.7-sonnet",
        "openai/gpt-4.1-mini",
    ],
    "local": ["qwen3:8b", "gemma3:12b", "deepseek-r1:8b", "llama3.2:latest"],
}

_DEFAULT_LOCAL_BASE_URL = "http://127.0.0.1:11434"


@dataclass(frozen=True)
class AiCallOptions:
    """Per-request AI provider/model configuration (no plaintext API keys)."""

    provider: str = "auto"
    model: str = ""
    vertex_project: str = ""
    vertex_location: str = ""
    local_base_url: str = ""
    temperature: float = 0.2
    max_output_tokens: int = 2048


def _get_analyzer() -> Any:
    from src.analyzer import GeminiAnalyzer

    return GeminiAnalyzer()


def _first_non_empty_env(names: Sequence[str], *, split_commas: bool = False) -> Tuple[str, str]:
    for name in names:
        raw = os.getenv(name, "").strip()
        if not raw:
            continue
        if split_commas:
            parts = [p.strip() for p in raw.split(",") if p.strip()]
            if parts:
                return parts[0], name
        else:
            return raw, name
    return "", ""


def _resolve_gemini_api_key() -> Tuple[str, str]:
    key, source = _first_non_empty_env(("GEMINI_API_KEY", "GOOGLE_API_KEY", "LLM_GEMINI_API_KEY"))
    if key:
        return key, source
    return _first_non_empty_env(("GEMINI_API_KEYS", "LLM_GEMINI_API_KEYS"), split_commas=True)


def _resolve_openrouter_api_key() -> Tuple[str, str]:
    key, source = _first_non_empty_env(("OPENROUTER_API_KEY", "LLM_OPENROUTER_API_KEY"))
    if key:
        return key, source
    return _first_non_empty_env(("OPENROUTER_API_KEYS", "LLM_OPENROUTER_API_KEYS"), split_commas=True)


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _has_gcp_adc_file() -> bool:
    gac = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if gac and _safe_is_file(Path(gac)):
        return True
    appdata = os.getenv("APPDATA", "").strip()
    if appdata:
        win_adc = Path(appdata) / "gcloud" / "application_default_credentials.json"
        if _safe_is_file(win_adc):
            return True
    try:
        unix_adc = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
        if _safe_is_file(unix_adc):
            return True
    except Exception:
        pass
    return False


def _resolve_vertex_config(
    *,
    explicit_project: str = "",
    explicit_location: str = "",
    settings: Optional[TwStrategySettings] = None,
) -> Tuple[str, str, str, bool]:
    """Return ``(project, location, express_api_key, has_adc_file)``."""
    project = (
        str(explicit_project or "").strip()
        or (str(settings.vertex_project or "").strip() if settings else "")
        or os.getenv("VERTEXAI_PROJECT", "").strip()
        or os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
        or os.getenv("GCLOUD_PROJECT", "").strip()
    )
    location = (
        str(explicit_location or "").strip()
        or (str(settings.vertex_location or "").strip() if settings else "")
        or os.getenv("VERTEXAI_LOCATION", "").strip()
        or os.getenv("GOOGLE_CLOUD_LOCATION", "").strip()
        or "us-central1"
    )
    express_key = os.getenv("VERTEXAI_API_KEY", "").strip()
    has_adc = _has_gcp_adc_file()
    return project, location, express_key, has_adc


def _resolve_default_local_url(settings: Optional[TwStrategySettings] = None) -> str:
    if settings is not None and str(settings.local_base_url or "").strip():
        return str(settings.local_base_url).strip()
    env_url, _ = _first_non_empty_env(("LOCAL_LLM_BASE_URL", "OLLAMA_API_BASE", "LLM_OLLAMA_BASE_URL"))
    return env_url or _DEFAULT_LOCAL_BASE_URL


def _env_allowed_local_origins() -> set[Tuple[str, str, int]]:
    origins: set[Tuple[str, str, int]] = set()
    for name in ("OLLAMA_API_BASE", "LLM_OLLAMA_BASE_URL", "LOCAL_LLM_BASE_URL"):
        raw = os.getenv(name, "").strip()
        if not raw:
            continue
        orig = url_origin(raw)
        if orig is not None:
            origins.add(orig)
    return origins


def validate_local_llm_base_url(raw_url: str) -> str:
    """Validate that a local LLM URL targets localhost, a private LAN IP, or an env-configured origin."""
    text = str(raw_url or "").strip().rstrip("/")
    if not text:
        raise ValueError("Local LLM base URL is required.")
    parsed = urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("Local LLM URL must use http:// or https://.")
    if parsed.username or parsed.password:
        raise ValueError("Local LLM URL must not contain embedded credentials.")
    host = (parsed.hostname or "").strip()
    if not host:
        raise ValueError("Local LLM URL must include a hostname or IP address.")

    if host.lower() == "localhost":
        return text

    target_origin = url_origin(text)
    if target_origin is not None and target_origin in _env_allowed_local_origins():
        return text

    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError(
            "Local LLM URL must target localhost or a private LAN IP address."
        ) from exc

    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        raise ValueError("Local LLM URL cannot target link-local, multicast, or unspecified addresses.")
    if not (ip.is_loopback or ip.is_private):
        raise ValueError("Local LLM URL must target localhost or a private LAN IP address.")
    return text


def discover_local_models(
    base_url: str,
    *,
    timeout: float = 2.5,
    http_client: Any = None,
) -> Dict[str, Any]:
    """Probe an Ollama or OpenAI-compatible local LLM server for loaded models."""
    clean_url = validate_local_llm_base_url(base_url)
    parsed = urlsplit(clean_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path_lower = (parsed.path or "").rstrip("/").lower()

    if path_lower.endswith("/v1"):
        candidates = [("openai", f"{clean_url}/models"), ("ollama", f"{origin}/api/tags")]
    else:
        candidates = [("ollama", f"{origin}/api/tags"), ("openai", f"{origin}/v1/models")]

    owns_client = http_client is None
    client = (
        http_client
        if http_client is not None
        else httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)
    )
    models: List[str] = []
    seen: set[str] = set()
    detected_protocol = ""
    reachable = False
    last_error = ""

    try:
        for proto, probe_url in candidates:
            try:
                resp = client.get(probe_url, timeout=timeout)
                if resp.status_code != 200:
                    last_error = f"HTTP {resp.status_code}"
                    continue
                payload = resp.json()
                reachable = True
                extracted: List[str] = []
                if proto == "ollama" and isinstance(payload, dict):
                    raw_models = payload.get("models")
                    if isinstance(raw_models, list):
                        for item in raw_models:
                            if isinstance(item, dict):
                                name = str(item.get("name") or item.get("model") or "").strip()
                                if name:
                                    extracted.append(name)
                elif proto == "openai" and isinstance(payload, dict):
                    raw_data = payload.get("data")
                    if isinstance(raw_data, list):
                        for item in raw_data:
                            if isinstance(item, dict):
                                mid = str(item.get("id") or "").strip()
                                if mid:
                                    extracted.append(mid)
                for mid in extracted:
                    if mid not in seen:
                        seen.add(mid)
                        models.append(mid)
                if extracted or not detected_protocol:
                    detected_protocol = proto
                if models:
                    break
            except Exception as exc:  # noqa: BLE001 - fail-open local probe
                last_error = str(exc)[:180]
                logger.debug("[tw-ai] Local LLM probe failed url=%s: %s", probe_url, exc)
    finally:
        if owns_client:
            try:
                client.close()
            except Exception:
                pass

    return {
        "base_url": clean_url,
        "available": reachable,
        "protocol": detected_protocol or ("openai" if path_lower.endswith("/v1") else "ollama"),
        "models": models,
        "error": "" if reachable else (last_error or "無法連線至本地 LLM 服務"),
    }


def list_ai_providers_status(settings: Optional[TwStrategySettings] = None) -> Dict[str, Any]:
    """Return readiness status and suggested models for all AI providers without leaking secrets."""
    gem_key, gem_src = _resolve_gemini_api_key()
    or_key, or_src = _resolve_openrouter_api_key()
    v_proj, v_loc, v_key, v_adc = _resolve_vertex_config(settings=settings)
    local_url = _resolve_default_local_url(settings)

    analyzer_ok = False
    analyzer_model = ""
    try:
        from src.config import get_config

        cfg = get_config()
        analyzer_model = str(
            getattr(cfg, "litellm_model", None)
            or getattr(cfg, "gemini_model", None)
            or ""
        ).strip()
        analyzer = _get_analyzer()
        analyzer_ok = bool(analyzer.is_available())
    except Exception as exc:
        logger.debug("[tw-ai] Analyzer availability check failed: %s", exc)

    vertex_ok = bool(v_key or v_proj)
    if v_key and not v_proj:
        vertex_hint = "已偵測到 VERTEXAI_API_KEY（Express 模式）"
    elif v_proj and v_adc:
        vertex_hint = f"已偵測到專案 {v_proj}（{v_loc}，GCP ADC 就緒）"
    elif v_proj:
        vertex_hint = f"已設定專案 {v_proj}（{v_loc}），請確認已執行 GCP ADC 登入"
    else:
        vertex_hint = "請於 .env 設定 VERTEXAI_PROJECT（搭配 GCP ADC）或 VERTEXAI_API_KEY"

    auto_ok = bool(analyzer_ok or gem_key or vertex_ok or or_key)
    auto_hint = (
        f"將沿用主系統設定（{analyzer_model or '已偵測到可用憑證'}）"
        if analyzer_ok
        else (
            "主系統未設 LITELLM_MODEL，將自動使用已設定的雲端金鑰"
            if auto_ok
            else "未偵測到雲端金鑰，可改選本地 LLM 或於 .env 設定金鑰"
        )
    )

    providers = [
        {
            "id": "auto",
            "label": "自動（沿用 .env 設定）",
            "configured": auto_ok,
            "status_hint": auto_hint,
            "default_model": analyzer_model,
            "suggested_models": list(_PROVIDER_SUGGESTED_MODELS["auto"]),
        },
        {
            "id": "gemini",
            "label": "Google Gemini API",
            "configured": bool(gem_key),
            "status_hint": f"已偵測到 {gem_src}" if gem_key else "未偵測到 GEMINI_API_KEY，請於 .env 設定",
            "default_model": os.getenv("GEMINI_MODEL", "").strip() or _PROVIDER_DEFAULT_MODELS["gemini"],
            "suggested_models": list(_PROVIDER_SUGGESTED_MODELS["gemini"]),
        },
        {
            "id": "vertexai",
            "label": "Google Vertex AI",
            "configured": vertex_ok,
            "status_hint": vertex_hint,
            "default_model": _PROVIDER_DEFAULT_MODELS["vertexai"],
            "suggested_models": list(_PROVIDER_SUGGESTED_MODELS["vertexai"]),
        },
        {
            "id": "openrouter",
            "label": "OpenRouter",
            "configured": bool(or_key),
            "status_hint": f"已偵測到 {or_src}" if or_key else "未偵測到 OPENROUTER_API_KEY，請於 .env 設定",
            "default_model": _PROVIDER_DEFAULT_MODELS["openrouter"],
            "suggested_models": list(_PROVIDER_SUGGESTED_MODELS["openrouter"]),
        },
        {
            "id": "local",
            "label": "本地 LLM (Ollama / LM Studio / vLLM)",
            "configured": True,
            "status_hint": "直連本地或區網端點（免金鑰），請確認服務已啟動並點「偵測模型」",
            "default_model": _PROVIDER_DEFAULT_MODELS["local"],
            "suggested_models": list(_PROVIDER_SUGGESTED_MODELS["local"]),
        },
    ]

    return {
        "default_provider": normalize_ai_provider(
            settings.ai_provider if settings else "auto",
            default="auto",
        ),
        "default_model": str(settings.ai_model if settings else "").strip(),
        "vertex_project": v_proj,
        "vertex_location": v_loc,
        "local_base_url": local_url,
        "providers": providers,
    }


def get_llm_status(settings: Optional[TwStrategySettings] = None) -> Tuple[bool, str]:
    """Check whether any configured AI provider is available without exposing secrets."""
    try:
        info = list_ai_providers_status(settings=settings)
        default_prov = info["default_provider"]
        by_id = {p["id"]: p for p in info["providers"]}
        target = by_id.get(default_prov)
        if target and target["configured"]:
            label = info["default_model"] or target["default_model"] or default_prov
            return True, label
        for pid in ("gemini", "vertexai", "openrouter", "auto"):
            p = by_id.get(pid)
            if p and p["configured"]:
                return True, p["default_model"] or pid
        return False, ""
    except Exception as exc:
        logger.debug("[tw-ai] LLM availability check failed: %s", exc)
        return False, ""


def _build_user_prompt(
    bundle: TwMarketBundle,
    evaluation: Dict[str, Any],
    selected_ids: Sequence[str],
) -> str:
    instructions_map = load_strategy_instructions(selected_ids)
    quote = bundle.quote or {}
    trend = evaluation.get("trend") or {}
    qf = evaluation.get("quant_factors") or {}
    selected = evaluation.get("selected_strategies") or []

    recent_rows: List[str] = []
    if bundle.df is not None and not bundle.df.empty:
        for row in bundle.df.tail(15).to_dict(orient="records"):
            recent_rows.append(
                f"{row.get('date')}: O={row.get('open')}, H={row.get('high')}, "
                f"L={row.get('low')}, C={row.get('close')}, V={row.get('volume')}"
            )

    inst_lines: List[str] = []
    for rec in bundle.institutional or []:
        inst_lines.append(
            f"{rec.get('date')}: 外資={rec.get('foreign_lots')}張, "
            f"投信={rec.get('trust_lots')}張, 自營={rec.get('dealer_lots')}張, "
            f"合計={rec.get('total_lots')}張"
        )

    strat_blocks: List[str] = []
    for item in selected:
        sid = item.get("id", "")
        checks_text = "\n".join(
            f"  - [{'通過' if c.get('passed') else '未過'}] {c.get('label')}: 實際={c.get('actual')} / 門檻={c.get('threshold')}"
            for c in item.get("checklist", [])
        )
        raw_inst = instructions_map.get(sid, "")
        strat_blocks.append(
            f"### {item.get('display_name')} ({sid})\n"
            f"- 規則分數：{item.get('score')}/100 ({item.get('signal_label')})\n"
            f"- 檢核結果：\n{checks_text}\n"
            f"- 參考規則原文：\n{raw_inst[:1200]}"
        )

    inst_section = "\n".join(inst_lines) if inst_lines else "（本次未載入三大法人資料）"
    return (
        f"標的：{bundle.code} {bundle.stock_name}\n"
        f"資料來源：{bundle.provider_used} (K線={bundle.kline_source}, 報價={bundle.quote_source})\n"
        f"現價：{quote.get('price')} | 漲跌：{quote.get('change_pct')}% | 成交量：{quote.get('volume')}\n"
        f"趨勢摘要：{json.dumps({k: trend.get(k) for k in ('trend_status','ma_alignment','ma5','ma10','ma20','ma60','bias_ma5','volume_ratio_5d','macd_status','rsi_6','rsi_12','rsi_24','signal_score')}, ensure_ascii=False)}\n"
        f"量化因子：{json.dumps(qf, ensure_ascii=False)}\n"
        f"\n近 15 交易日 K 線：\n" + "\n".join(recent_rows) +
        f"\n\n三大法人買賣超：\n{inst_section}\n"
        f"\n\n選定策略與規則檢核：\n" + "\n\n".join(strat_blocks) +
        """

請輸出嚴格 JSON 格式（所有文字皆使用繁體中文台灣用語）：
{
  "summary": "2 到 3 句核心結論",
  "score": 0到100整數,
  "action": "買進/分批低接/續抱/觀望/減碼/避開",
  "confidence": "高/中/低",
  "entry_zone": "建議觀察進場區間",
  "stop_loss": "建議停損價位",
  "target_price": "建議目標價位",
  "strategy_comments": [
    {"id": "策略id", "name": "策略名稱", "verdict": "偏多/中性/偏空", "comment": "簡短精準點評"}
  ],
  "risk_warnings": ["風險提示1", "風險提示2"]
}
"""
    )


def _extract_completion_text(resp: Any, fallback_model: str) -> Tuple[str, str]:
    if isinstance(resp, str):
        return resp, fallback_model
    if isinstance(resp, tuple) and len(resp) >= 2:
        return str(resp[0] or ""), str(resp[1] or fallback_model)
    model_used = str(getattr(resp, "model_used", None) or getattr(resp, "model", None) or fallback_model)
    if hasattr(resp, "text") and not hasattr(resp, "choices"):
        return str(getattr(resp, "text") or ""), model_used
    choices = getattr(resp, "choices", None)
    if choices is None and isinstance(resp, dict):
        choices = resp.get("choices")
        model_used = str(resp.get("model") or model_used)
    if isinstance(choices, list) and choices:
        first = choices[0]
        msg = first.get("message") if isinstance(first, dict) else getattr(first, "message", None)
        if isinstance(msg, dict):
            content = msg.get("content")
        else:
            content = getattr(msg, "content", None)
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and item.get("text"):
                    parts.append(str(item["text"]))
                elif isinstance(item, str):
                    parts.append(item)
            return "\n".join(parts), model_used
        return str(content or ""), model_used
    return str(resp or ""), model_used


def _parse_llm_json(raw_text: str) -> Dict[str, Any]:
    text = strip_leading_think_wrapper(str(raw_text or "").strip())
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        repaired = repair_json(text)
        parsed = json.loads(repaired)
    if not isinstance(parsed, dict):
        raise ValueError("LLM response is not a JSON object")
    return parsed


def _infer_provider_from_model_prefix(model: str) -> Optional[str]:
    lowered = str(model or "").strip().lower()
    if lowered.startswith(("vertex_ai/", "vertex_ai_beta/")):
        return "vertexai"
    if lowered.startswith("openrouter/"):
        return "openrouter"
    if lowered.startswith(("ollama/", "ollama_chat/")):
        return "local"
    if lowered.startswith("gemini/"):
        return "gemini"
    return None


def _invoke_provider_completion(
    prompt: str,
    system_prompt: str,
    options: AiCallOptions,
    *,
    settings: Optional[TwStrategySettings] = None,
    transport: Optional[Any] = None,
) -> Tuple[str, str, str]:
    """Dispatch completion through the selected provider and return ``(text, model_used, provider_used)``."""
    provider = normalize_ai_provider(options.provider, default="auto")
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt},
    ]
    temperature = float(options.temperature)
    max_tokens = int(options.max_output_tokens)

    # Resolve auto mode cleanly
    if provider == "auto":
        prefixed = _infer_provider_from_model_prefix(options.model)
        if prefixed:
            provider = prefixed
        else:
            try:
                analyzer = _get_analyzer()
                if analyzer.is_available() and not options.model.strip():
                    result = analyzer._call_litellm(
                        prompt,
                        {"temperature": temperature, "max_output_tokens": max_tokens},
                        system_prompt=system_prompt,
                        return_generation_result=True,
                    )
                    text, model_used = _extract_completion_text(result, "configured_llm")
                    return text, model_used, "auto"
            except Exception as exc:
                logger.warning("[tw-ai] Default analyzer path failed in auto mode: %s", exc)
                raise

            gem_key, _ = _resolve_gemini_api_key()
            _, _, v_key, _ = _resolve_vertex_config(
                explicit_project=options.vertex_project,
                explicit_location=options.vertex_location,
                settings=settings,
            )
            v_proj, _, _, _ = _resolve_vertex_config(
                explicit_project=options.vertex_project,
                explicit_location=options.vertex_location,
                settings=settings,
            )
            or_key, _ = _resolve_openrouter_api_key()
            if gem_key:
                provider = "gemini"
            elif v_key or v_proj:
                provider = "vertexai"
            elif or_key:
                provider = "openrouter"
            else:
                raise RuntimeError(
                    "尚未設定任何可用的 AI 模型憑證。請於 .env 設定 GEMINI_API_KEY、VERTEXAI_PROJECT/VERTEXAI_API_KEY、OPENROUTER_API_KEY，或在「設定」改選本地 LLM。"
                )

    if provider == "gemini":
        gem_key, _ = _resolve_gemini_api_key()
        if not gem_key:
            raise RuntimeError("尚未設定 GEMINI_API_KEY，請在根目錄 .env 加入後重試。")
        raw_m = options.model.strip() or os.getenv("GEMINI_MODEL", "").strip() or _PROVIDER_DEFAULT_MODELS["gemini"]
        wire_model = raw_m if raw_m.lower().startswith("gemini/") else f"gemini/{raw_m}"
        logger.info("[tw-ai] Invoking Gemini provider model=%s", wire_model)
        resp = dispatch_completion(
            transport=transport,
            model=wire_model,
            api_key=gem_key,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        text, model_used = _extract_completion_text(resp, wire_model)
        return text, model_used, "gemini"

    if provider == "vertexai":
        raw_m = options.model.strip() or _PROVIDER_DEFAULT_MODELS["vertexai"]
        wire_model = (
            raw_m
            if raw_m.lower().startswith(("vertex_ai/", "vertex_ai_beta/"))
            else f"vertex_ai/{raw_m}"
        )
        project, location, express_key, _ = _resolve_vertex_config(
            explicit_project=options.vertex_project,
            explicit_location=options.vertex_location,
            settings=settings,
        )
        call_kw: Dict[str, Any] = {}
        if project:
            call_kw["vertex_project"] = project
            call_kw["vertex_location"] = location
        elif express_key:
            call_kw["api_key"] = express_key
        else:
            raise RuntimeError(
                "尚未設定 Vertex AI 憑證，請設定 VERTEXAI_PROJECT（搭配 GCP ADC）或 VERTEXAI_API_KEY。"
            )
        logger.info("[tw-ai] Invoking Vertex AI provider model=%s location=%s", wire_model, location)
        resp = dispatch_completion(
            transport=transport,
            model=wire_model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **call_kw,
        )
        text, model_used = _extract_completion_text(resp, wire_model)
        return text, model_used, "vertexai"

    if provider == "openrouter":
        or_key, _ = _resolve_openrouter_api_key()
        if not or_key:
            raise RuntimeError("尚未設定 OPENROUTER_API_KEY，請在根目錄 .env 加入後重試。")
        raw_m = options.model.strip() or _PROVIDER_DEFAULT_MODELS["openrouter"]
        wire_model = raw_m if raw_m.lower().startswith("openrouter/") else f"openrouter/{raw_m}"
        logger.info("[tw-ai] Invoking OpenRouter provider model=%s", wire_model)
        resp = dispatch_completion(
            transport=transport,
            model=wire_model,
            api_key=or_key,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        text, model_used = _extract_completion_text(resp, wire_model)
        return text, model_used, "openrouter"

    if provider == "local":
        eff_local_url = options.local_base_url.strip() or _resolve_default_local_url(settings)
        clean_base = validate_local_llm_base_url(eff_local_url)
        raw_m = options.model.strip() or _PROVIDER_DEFAULT_MODELS["local"]
        lower_m = raw_m.lower()
        if lower_m.startswith(("ollama/", "ollama_chat/", "openai/")):
            wire_model = raw_m
        elif urlsplit(clean_base).path.rstrip("/").lower().endswith("/v1"):
            wire_model = f"openai/{raw_m}"
        else:
            wire_model = f"ollama/{raw_m}"
        extra_kw: Dict[str, Any] = {}
        if wire_model.lower().startswith("openai/"):
            extra_kw["api_key"] = os.getenv("LOCAL_LLM_API_KEY", "").strip() or "local"
        logger.info("[tw-ai] Invoking local LLM provider model=%s base=%s", wire_model, clean_base)
        resp = dispatch_completion(
            transport=transport,
            model=wire_model,
            api_base=clean_base,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **extra_kw,
        )
        text, model_used = _extract_completion_text(resp, wire_model)
        return text, model_used, "local"

    raise ValueError(f"Unsupported AI provider: {provider!r}")


def interpret_with_llm(
    bundle: TwMarketBundle,
    evaluation: Dict[str, Any],
    selected_ids: Sequence[str],
    *,
    options: Optional[AiCallOptions] = None,
    settings: Optional[TwStrategySettings] = None,
    llm_caller: Optional[Callable[..., Any]] = None,
    transport: Optional[Any] = None,
) -> Dict[str, Any]:
    """Run on-demand multi-provider LLM strategy interpretation over cached bundle and rule results."""
    valid_ids = [sid for sid in selected_ids if sid in STRATEGY_SPEC_MAP]
    if not valid_ids:
        valid_ids = [r["id"] for r in (evaluation.get("selected_strategies") or [])]

    eff_options = options if options is not None else AiCallOptions()
    prompt = _build_user_prompt(bundle, evaluation, valid_ids)
    provider_used = normalize_ai_provider(eff_options.provider, default="auto")
    model_used = "unknown"

    if llm_caller is not None:
        sig = inspect.signature(llm_caller)
        positional_count = sum(
            1
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        if positional_count >= 3 or has_varargs:
            result = llm_caller(prompt, _SYSTEM_PROMPT, eff_options)
        else:
            result = llm_caller(prompt, _SYSTEM_PROMPT)
        raw_text, model_used = _extract_completion_text(result, "injected")
    else:
        raw_text, model_used, provider_used = _invoke_provider_completion(
            prompt,
            _SYSTEM_PROMPT,
            eff_options,
            settings=settings,
            transport=transport,
        )

    parsed = _parse_llm_json(raw_text)
    try:
        score = max(0, min(100, int(round(float(parsed.get("score", 50))))))
    except (TypeError, ValueError):
        score = 50

    raw_comments = parsed.get("strategy_comments")
    comments = raw_comments if isinstance(raw_comments, list) else []
    raw_risks = parsed.get("risk_warnings")
    risks = [str(x).strip() for x in raw_risks if str(x).strip()] if isinstance(raw_risks, list) else []

    return {
        "code": bundle.code,
        "stock_name": bundle.stock_name,
        "summary": str(parsed.get("summary") or "").strip(),
        "score": score,
        "action": str(parsed.get("action") or "觀望").strip(),
        "confidence": str(parsed.get("confidence") or "中").strip(),
        "entry_zone": str(parsed.get("entry_zone") or "").strip(),
        "stop_loss": str(parsed.get("stop_loss") or "").strip(),
        "target_price": str(parsed.get("target_price") or "").strip(),
        "strategy_comments": comments,
        "risk_warnings": risks,
        "provider_used": provider_used,
        "model_used": model_used,
        "news_skipped": True,
    }
