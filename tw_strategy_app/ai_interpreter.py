# -*- coding: utf-8 -*-
"""On-demand AI strategy interpreter reusing repository `.env` LLM routing (no news search)."""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from json_repair import repair_json

from tw_strategy_app.market_store import TwMarketBundle
from tw_strategy_app.strategy_engine import STRATEGY_SPEC_MAP, load_strategy_instructions

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "你是專業的台灣股市量化與技術分析顧問。請一律使用繁體中文（台灣用語）回答。"
    "你只能依據提供的 K 線、技術指標、量化因子、策略檢核表與三大法人資料做分析，"
    "嚴禁杜撰新聞、財報或未提供的數據。請只回傳合法 JSON 物件，不要加上額外說明文字。"
)


def _get_analyzer() -> Any:
    from src.analyzer import GeminiAnalyzer

    return GeminiAnalyzer()


def get_llm_status() -> Tuple[bool, str]:
    """Check whether the repository LLM backend is configured without exposing secrets."""
    try:
        from src.config import get_config

        cfg = get_config()
        model_label = str(
            getattr(cfg, "litellm_model", None)
            or getattr(cfg, "gemini_model", None)
            or ""
        ).strip()
        analyzer = _get_analyzer()
        available = bool(analyzer.is_available())
        return available, (model_label if available else "")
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


def _parse_llm_json(raw_text: str) -> Dict[str, Any]:
    text = str(raw_text or "").strip()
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


def interpret_with_llm(
    bundle: TwMarketBundle,
    evaluation: Dict[str, Any],
    selected_ids: Sequence[str],
    *,
    llm_caller: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Run on-demand LLM strategy interpretation over cached bundle and rule results."""
    valid_ids = [sid for sid in selected_ids if sid in STRATEGY_SPEC_MAP]
    if not valid_ids:
        valid_ids = [r["id"] for r in (evaluation.get("selected_strategies") or [])]

    prompt = _build_user_prompt(bundle, evaluation, valid_ids)
    model_used = "unknown"

    if llm_caller is not None:
        raw_text, model_used = llm_caller(prompt, _SYSTEM_PROMPT)
    else:
        analyzer = _get_analyzer()
        if not analyzer.is_available():
            raise RuntimeError("LLM is not configured in .env. Please set GEMINI_API_KEY or LITELLM_MODEL.")
        result = analyzer._call_litellm(
            prompt,
            {"temperature": 0.2, "max_output_tokens": 2048},
            system_prompt=_SYSTEM_PROMPT,
            return_generation_result=True,
        )
        if hasattr(result, "text"):
            raw_text = result.text
            model_used = str(getattr(result, "model_used", None) or getattr(result, "model", None) or "configured_llm")
        elif isinstance(result, tuple):
            raw_text = str(result[0] or "")
            model_used = str(result[1] or "configured_llm")
        else:
            raw_text = str(result or "")
            model_used = "configured_llm"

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
        "model_used": model_used,
        "news_skipped": True,
    }
