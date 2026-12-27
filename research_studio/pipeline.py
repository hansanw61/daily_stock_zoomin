# -*- coding: utf-8 -*-
"""End-to-end report generation pipeline for Research Studio."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

from jinja2 import Template

from research_studio.config import StudioConfig, Target, get_target, load_config, resolve_model
from research_studio.gemini_client import GeminiClient
from research_studio.market_data import MarketData, collect_market_data
from research_studio.renderer import render_report
from research_studio.web_sources import WebSource, fetch_all

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
PROMPT_TEMPLATE_PATH = Path(__file__).resolve().parent / "prompts" / "report_prompt.md"
MAX_PDF_COUNT = 10
MAX_SINGLE_PDF_BYTES = 50 * 1024 * 1024


@dataclass
class ReportResult:
    """Result metadata for a generated report."""

    path: Path
    filename: str
    warnings: List[str] = field(default_factory=list)


def resolve_output_dir(output_dir: str) -> Path:
    """Resolve output directory relative to the repository root."""
    raw = Path(output_dir or "reports/research")
    return raw if raw.is_absolute() else (REPO_ROOT / raw)


def _validate_pdfs(
    pdfs: Sequence[Tuple[str, bytes]],
) -> Tuple[List[Tuple[str, bytes]], List[str]]:
    valid: List[Tuple[str, bytes]] = []
    warnings: List[str] = []

    if len(pdfs) > MAX_PDF_COUNT:
        warnings.append(f"附帶 PDF 數量超過上限 {MAX_PDF_COUNT} 份，僅保留前 {MAX_PDF_COUNT} 份。")
        pdfs = pdfs[:MAX_PDF_COUNT]

    for raw_name, data in pdfs:
        name = Path(str(raw_name or "document.pdf")).name
        if not name.lower().endswith(".pdf"):
            warnings.append(f"已略過非 PDF 檔案：{name}")
            continue
        if not data or not data.startswith(b"%PDF"):
            warnings.append(f"已略過無效 PDF 檔案（檔頭不符）：{name}")
            continue
        if len(data) > MAX_SINGLE_PDF_BYTES:
            warnings.append(f"已略過超過 50MB 上限的 PDF 檔案：{name}")
            continue
        valid.append((name, data))

    return valid, warnings


def _format_institutional_text(rows: Sequence[dict]) -> str:
    if not rows:
        return "本次無籌碼資料。"
    lines = ["| 日期 | 外資 | 投信 | 自營商 | 合計 |", "| --- | ---: | ---: | ---: | ---: |"]
    for row in rows:
        lines.append(
            f"| {row['date']} | {row['foreign']} | {row['trust']} | {row['dealer']} | {row['total']} |"
        )
    return "\n".join(lines)


def _format_web_sources_text(sources: Sequence[WebSource]) -> str:
    ok_sources = [ws for ws in sources if ws.ok and ws.text]
    if not ok_sources:
        return "本次無可用的公開網頁摘錄。"
    blocks = []
    for idx, ws in enumerate(ok_sources, start=1):
        blocks.append(f"### 網頁 {idx}：{ws.title}\n- URL：{ws.url}\n\n{ws.text}")
    return "\n\n".join(blocks)


def _build_prompt(
    *,
    today_str: str,
    target: Target,
    market_data: MarketData,
    web_sources: Sequence[WebSource],
    pdf_names: Sequence[str],
) -> str:
    template_text = PROMPT_TEMPLATE_PATH.read_text(encoding="utf-8")
    summary_json = (
        json.dumps(market_data.summary, ensure_ascii=False, indent=2)
        if market_data.summary
        else "{}"
    )
    pdf_list_text = "\n".join(f"- {name}" for name in pdf_names) if pdf_names else "（無）"
    return Template(template_text).render(
        today=today_str,
        target_label=target.label,
        target_symbol=target.symbol,
        target_type="大盤指數" if target.type == "market" else "個股",
        summary_json=summary_json,
        institutional_text=_format_institutional_text(market_data.institutional),
        web_sources_text=_format_web_sources_text(web_sources),
        pdf_list_text=pdf_list_text,
    )


def _get_gemini_api_key(app_cfg: Any) -> str:
    keys = getattr(app_cfg, "gemini_api_keys", None) or []
    for key in keys:
        cleaned = str(key or "").strip()
        if cleaned:
            return cleaned
    single = str(getattr(app_cfg, "gemini_api_key", "") or "").strip()
    if single:
        return single
    raise ValueError("GEMINI_API_KEY is not configured")


def generate_report(
    target_id: str,
    pdfs: Sequence[Tuple[str, bytes]] = (),
    extra_urls: Sequence[str] = (),
    *,
    studio_cfg: Optional[StudioConfig] = None,
    app_cfg: Optional[Any] = None,
    client: Optional[GeminiClient] = None,
    now: Optional[datetime] = None,
) -> ReportResult:
    """Run the full Research Studio pipeline and write a standalone HTML report."""
    cfg = studio_cfg if studio_cfg is not None else load_config()
    target = get_target(cfg, target_id)

    if app_cfg is None:
        from src.config import get_config, setup_env

        setup_env()
        app_cfg = get_config()

    model = resolve_model(cfg.settings, app_cfg)
    if client is None:
        api_key = _get_gemini_api_key(app_cfg)
        client = GeminiClient(api_key=api_key, model=model)
    else:
        model = getattr(client, "model", model) or model

    valid_pdfs, warnings = _validate_pdfs(pdfs)

    logger.info("Collecting market data for target=%s symbol=%s", target.id, target.symbol)
    market_data = collect_market_data(target, cfg.settings)

    all_urls = [*target.public_urls, *(extra_urls or [])]
    logger.info("Fetching %d candidate public URL(s) for target=%s", len(all_urls), target.id)
    web_sources = fetch_all(
        all_urls,
        timeout=cfg.settings.url_timeout_seconds,
        max_chars=cfg.settings.url_max_chars,
    )

    inline_max_bytes = max(1, int(cfg.settings.inline_pdf_max_mb)) * 1024 * 1024
    pdf_parts: List[dict] = []
    uploaded_names: List[str] = []
    timestamp = now if now is not None else datetime.now()
    today_str = timestamp.strftime("%Y-%m-%d")
    generated_at = timestamp.strftime("%Y-%m-%d %H:%M:%S")

    try:
        if valid_pdfs:
            logger.info("Preparing %d PDF attachment(s) for Gemini", len(valid_pdfs))
            pdf_parts, uploaded_names = client.build_pdf_parts(
                valid_pdfs,
                inline_max_bytes=inline_max_bytes,
            )

        prompt = _build_prompt(
            today_str=today_str,
            target=target,
            market_data=market_data,
            web_sources=web_sources,
            pdf_names=[name for name, _ in valid_pdfs],
        )
        logger.info("Calling Gemini model=%s for target=%s", model, target.id)
        ai_result = client.generate(prompt, pdf_parts=pdf_parts)
    finally:
        if uploaded_names:
            client.delete_files(uploaded_names)

    html = render_report(
        {
            "target": target,
            "generated_at": generated_at,
            "model": model,
            "data_source": market_data.source,
            "summary": market_data.summary,
            "kline": market_data.kline_payload or {"dates": [], "ohlc": [], "volume": [], "ma5": [], "ma20": [], "ma60": []},
            "institutional": market_data.institutional,
            "analysis_markdown": ai_result.text,
            "pdf_names": [name for name, _ in valid_pdfs],
            "web_sources": web_sources,
            "grounding_sources": ai_result.sources,
            "errors": market_data.errors,
            "warnings": warnings,
        }
    )

    output_dir = resolve_output_dir(cfg.settings.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{target.id}_{timestamp.strftime('%Y%m%d_%H%M%S')}.html"
    output_path = output_dir / filename
    output_path.write_text(html, encoding="utf-8")
    logger.info("Saved research report to %s", output_path)
    return ReportResult(path=output_path, filename=filename, warnings=warnings)
