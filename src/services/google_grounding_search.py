# -*- coding: utf-8 -*-
"""Google Search Grounding rescue provider powered by Gemini API.

Invoked only as an escalation/rescue channel when primary search providers
(SearXNG, Tavily, Brave, SerpAPI, etc.) time out, hit quota/rate limits, fail
with network errors, or yield zero usable results after filtering.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from itertools import cycle
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from src.services.market_symbol_utils import get_suffix_market

logger = logging.getLogger(__name__)

_GEMINI_GENERATE_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_REDIRECT_HOST = "vertexaisearch.cloud.google.com"
_DEFAULT_MODEL = "gemini-4-hydrogen"
_LINE_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*\|\s*(.+)$")
_US_TICKER_RE = re.compile(r"^[A-Z]{1,5}(?:\.[A-Z])?$")


def detect_grounding_market(stock_code: str, stock_name: str = "") -> str:
    """Detect target market for grounding prompt localization (tw > hk > us > cn)."""
    code = (stock_code or "").strip().upper()
    if code:
        suffix_market = get_suffix_market(code)
        if suffix_market in {"tw", "hk", "us", "jp", "kr", "au"}:
            return suffix_market
        if code.startswith("HK") and code[2:].isdigit() and 1 <= len(code[2:]) <= 5:
            return "hk"
        if code.endswith(".HK") and code[:-3].isdigit() and 1 <= len(code[:-3]) <= 5:
            return "hk"
        if code.isdigit() and len(code) == 6:
            return "cn"
        if code.startswith(("SH", "SZ", "BJ")) and code[2:].isdigit() and len(code[2:]) == 6:
            return "cn"
        if _US_TICKER_RE.fullmatch(code):
            return "us"

    name = (stock_name or "").strip()
    if any(token in name for token in ("台股", "台灣", "加權", "櫃買")):
        return "tw"
    if any(token in name for token in ("港股", "恒生", "恆生")):
        return "hk"
    if any(token in name.upper() for token in ("US MARKET", "NASDAQ", "S&P", "DOW")):
        return "us"
    return "cn"


class GoogleGroundingSearchProvider:
    """Rescue search provider using Gemini API Grounding with Google Search."""

    def __init__(
        self,
        api_keys: List[str],
        *,
        model: str = _DEFAULT_MODEL,
        daily_limit: int = 100,
        request_timeout: int = 25,
        resolve_redirects: bool = True,
    ) -> None:
        self._api_keys = [k.strip() for k in (api_keys or []) if k and k.strip()]
        self._name = "GoogleGrounding"
        self._model = (model or _DEFAULT_MODEL).strip()
        if self._model.startswith("gemini/"):
            self._model = self._model[len("gemini/"):]
        self._daily_limit = max(1, int(daily_limit))
        self._request_timeout = max(5, int(request_timeout))
        self._resolve_redirects_enabled = bool(resolve_redirects)

        self._key_cycle = cycle(self._api_keys) if self._api_keys else None
        self._key_errors: Dict[str, int] = {key: 0 for key in self._api_keys}
        self._state_lock = threading.RLock()
        self._usage_date: date = datetime.now().date()
        self._daily_count: int = 0
        self._cap_warned_date: Optional[date] = None

    @property
    def name(self) -> str:
        return self._name

    @property
    def model(self) -> str:
        return self._model

    @property
    def daily_count(self) -> int:
        with self._state_lock:
            self._rollover_daily_counter_locked()
            return self._daily_count

    @property
    def is_available(self) -> bool:
        if not self._api_keys:
            return False
        with self._state_lock:
            self._rollover_daily_counter_locked()
            return self._daily_count < self._daily_limit

    def _rollover_daily_counter_locked(self) -> None:
        today = datetime.now().date()
        if today != self._usage_date:
            self._usage_date = today
            self._daily_count = 0
            self._cap_warned_date = None

    def _reserve_daily_quota(self) -> bool:
        with self._state_lock:
            self._rollover_daily_counter_locked()
            if self._daily_count >= self._daily_limit:
                if self._cap_warned_date != self._usage_date:
                    self._cap_warned_date = self._usage_date
                    logger.warning(
                        "[%s] Daily call limit (%d) reached; rescue search paused until tomorrow",
                        self._name,
                        self._daily_limit,
                    )
                return False
            self._daily_count += 1
            return True

    def _get_next_key(self) -> Optional[str]:
        with self._state_lock:
            if not self._key_cycle:
                return None
            for _ in range(len(self._api_keys)):
                key = next(self._key_cycle)
                if self._key_errors.get(key, 0) < 3:
                    return key
            self._key_errors = {key: 0 for key in self._api_keys}
            return self._api_keys[0] if self._api_keys else None

    def _record_success(self, key: str) -> None:
        with self._state_lock:
            if key in self._key_errors and self._key_errors[key] > 0:
                self._key_errors[key] -= 1

    def _record_error(self, key: str) -> None:
        with self._state_lock:
            self._key_errors[key] = self._key_errors.get(key, 0) + 1

    def search(self, query: str, max_results: int = 5, days: int = 7) -> Any:
        """Standard search entrypoint compatible with BaseSearchProvider."""
        return self.search_for_target(
            query,
            stock_code="",
            stock_name="",
            max_results=max_results,
            days=days,
        )

    def search_for_target(
        self,
        query: str,
        *,
        stock_code: str = "",
        stock_name: str = "",
        max_results: int = 5,
        days: int = 7,
    ) -> Any:
        """Execute a Google-grounded search tailored to the target stock market."""
        from src.search_service import SearchResponse

        if not self._api_keys:
            return SearchResponse(
                query=query,
                results=[],
                provider=self._name,
                success=False,
                error_message="GoogleGrounding API key not configured",
            )

        if not self._reserve_daily_quota():
            return SearchResponse(
                query=query,
                results=[],
                provider=self._name,
                success=False,
                error_message=f"GoogleGrounding daily limit ({self._daily_limit}) reached",
            )

        api_key = self._get_next_key()
        if not api_key:
            return SearchResponse(
                query=query,
                results=[],
                provider=self._name,
                success=False,
                error_message="No usable Gemini API key available",
            )

        market = detect_grounding_market(stock_code, stock_name)
        prompt = self._build_prompt(
            query=query,
            market=market,
            stock_code=stock_code,
            stock_name=stock_name,
            days=days,
            max_results=max_results,
        )

        started_at = time.time()
        try:
            endpoint = _GEMINI_GENERATE_ENDPOINT.format(model=self._model)
            headers = {
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
            }
            payload = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "tools": [{"google_search": {}}],
                "generationConfig": {"temperature": 0.1},
            }
            resp = requests.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self._request_timeout,
            )
            elapsed = time.time() - started_at

            if resp.status_code != 200:
                self._record_error(api_key)
                err = self._parse_http_error(resp)
                logger.warning(
                    "[%s] Search '%s' failed (HTTP %d): %s",
                    self._name,
                    query,
                    resp.status_code,
                    err,
                )
                return SearchResponse(
                    query=query,
                    results=[],
                    provider=self._name,
                    success=False,
                    error_message=err,
                    search_time=elapsed,
                )

            body = resp.json()
            results = self._parse_grounded_items(body, max_results=max_results)
            if self._resolve_redirects_enabled and results:
                self._resolve_redirects(results)

            self._record_success(api_key)
            search_resp = SearchResponse(
                query=query,
                results=results,
                provider=self._name,
                success=True,
                search_time=elapsed,
            )
            search_resp.mark_retrieved()
            logger.info(
                "[%s] Search '%s' (market=%s) succeeded, %d grounded result(s) in %.2fs",
                self._name,
                query,
                market,
                len(results),
                elapsed,
            )
            return search_resp
        except Exception as exc:
            self._record_error(api_key)
            elapsed = time.time() - started_at
            logger.error("[%s] Search '%s' error: %s", self._name, query, exc)
            return SearchResponse(
                query=query,
                results=[],
                provider=self._name,
                success=False,
                error_message=str(exc),
                search_time=elapsed,
            )

    @staticmethod
    def _parse_http_error(resp: requests.Response) -> str:
        try:
            data = resp.json()
            msg = data.get("error", {}).get("message")
            if msg:
                return f"HTTP {resp.status_code}: {msg}"
        except Exception:
            pass
        return f"HTTP {resp.status_code}: {(resp.text or '')[:200]}"

    def _build_prompt(
        self,
        *,
        query: str,
        market: str,
        stock_code: str,
        stock_name: str,
        days: int,
        max_results: int,
    ) -> str:
        today_str = datetime.now().date().isoformat()
        target_label = f"{stock_name} ({stock_code})".strip() if (stock_name or stock_code) else query

        locale_instructions = {
            "tw": (
                "Focus on Taiwan stock market news in Traditional Chinese (繁體中文). "
                "Prefer authoritative Taiwan financial sources such as 鉅亨網 (cnyes), 經濟日報 (money.udn), "
                "工商時報 (ctee), MoneyDJ, 中央社 (cna), 自由財經, Yahoo奇摩股市, and 公開資訊觀測站 (MOPS)."
            ),
            "hk": (
                "Focus on Hong Kong stock market news in Traditional Chinese or English. "
                "Prefer sources such as 香港經濟日報 (hket), 信報 (hkej), AAStocks, 阿思達克, HKEXnews, and SCMP."
            ),
            "us": (
                "Focus on US stock market news in English. "
                "Prefer Reuters, Bloomberg, CNBC, WSJ, Yahoo Finance, MarketWatch, and SEC filings."
            ),
            "cn": (
                "Focus on Mainland China A-share stock news in Simplified Chinese. "
                "Prefer 财联社, 证券时报, 第一财经, 东方财富, and 巨潮资讯."
            ),
        }
        market_hint = locale_instructions.get(market, locale_instructions["cn"])
        window_days = max(1, int(days))
        count = max(1, int(max_results))

        return (
            f"Today is {today_str}. Use Google Search to find up to {count} recent, factual news items "
            f"within the last {window_days} day(s) about: {target_label}\n"
            f"Query focus: {query}\n"
            f"{market_hint}\n\n"
            "Output ONLY plain lines (no markdown bullets, no numbering, no extra commentary), "
            "one news item per line using this exact pipe-delimited format:\n"
            "YYYY-MM-DD | Headline Title | Source Domain | One-sentence factual summary\n\n"
            "Strict rules:\n"
            "- Only include items directly supported by your Google Search results.\n"
            "- Every line MUST start with a valid YYYY-MM-DD publication date (not after today).\n"
            "- Do NOT fabricate URLs, dates, or numbers. If no relevant recent news exists, output: NONE"
        )

    def _parse_grounded_items(self, body: Dict[str, Any], *, max_results: int) -> List[Any]:
        from src.search_service import SearchResult

        candidates = body.get("candidates") or []
        if not candidates or not isinstance(candidates, list):
            return []

        candidate = candidates[0] or {}
        content = candidate.get("content") or {}
        parts = content.get("parts") or []
        text = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
        if not text or text.upper() == "NONE":
            return []

        metadata = candidate.get("groundingMetadata") or {}
        raw_chunks = metadata.get("groundingChunks") or []
        chunks = self._extract_web_chunks(raw_chunks)
        if not chunks:
            # Anti-hallucination gate: discard ungrounded outputs without web chunks.
            return []

        supports = metadata.get("groundingSupports") or []
        today = datetime.now().date()
        results: List[SearchResult] = []
        seen_urls: set[str] = set()

        for raw_line in text.splitlines():
            line = raw_line.strip().lstrip("-*• ").strip()
            if not line or line.upper() == "NONE":
                continue

            match = _LINE_DATE_RE.match(line)
            if not match:
                continue

            pub_date_str = match.group(1)
            try:
                pub_date = date.fromisoformat(pub_date_str)
            except ValueError:
                continue
            if pub_date > today:
                continue

            fields = [f.strip() for f in match.group(2).split("|")]
            if len(fields) < 2:
                continue

            title = fields[0]
            source_hint = fields[1] if len(fields) >= 2 else ""
            snippet = fields[2] if len(fields) >= 3 else title
            if not title:
                continue

            matched_chunk = self._match_chunk(
                line_text=line,
                source_hint=source_hint,
                title=title,
                chunks=chunks,
                supports=supports,
            )
            if not matched_chunk:
                continue

            url = matched_chunk["url"]
            if url in seen_urls:
                continue
            seen_urls.add(url)

            source_label = matched_chunk["title"] or source_hint or self._extract_domain(url)
            results.append(
                SearchResult(
                    title=title,
                    snippet=snippet,
                    url=url,
                    source=source_label,
                    published_date=pub_date_str,
                )
            )
            if len(results) >= max_results:
                break

        return results

    @staticmethod
    def _extract_web_chunks(raw_chunks: List[Any]) -> List[Dict[str, str]]:
        extracted: List[Dict[str, str]] = []
        for idx, chunk in enumerate(raw_chunks):
            if not isinstance(chunk, dict):
                continue
            web = chunk.get("web") or {}
            uri = str(web.get("uri") or "").strip()
            if not uri:
                continue
            title = str(web.get("title") or "").strip()
            extracted.append(
                {
                    "index": str(idx),
                    "url": uri,
                    "title": title,
                    "domain": GoogleGroundingSearchProvider._extract_domain(uri).lower(),
                }
            )
        return extracted

    @staticmethod
    def _match_chunk(
        *,
        line_text: str,
        source_hint: str,
        title: str,
        chunks: List[Dict[str, str]],
        supports: List[Any],
    ) -> Optional[Dict[str, str]]:
        chunk_by_idx = {int(c["index"]): c for c in chunks}

        # 1. Match via groundingSupports segment text overlap
        line_lower = line_text.lower()
        title_lower = title.lower()
        for support in supports:
            if not isinstance(support, dict):
                continue
            segment = support.get("segment") or {}
            seg_text = str(segment.get("text") or "").strip().lower()
            if not seg_text:
                continue
            if seg_text in line_lower or (len(seg_text) >= 6 and seg_text in title_lower):
                for idx in support.get("groundingChunkIndices") or []:
                    if idx in chunk_by_idx:
                        return chunk_by_idx[idx]

        # 2. Match via source domain/title hint
        hint_lower = source_hint.lower().strip()
        if hint_lower:
            for chunk in chunks:
                c_title = chunk["title"].lower()
                c_domain = chunk["domain"]
                if (c_title and (c_title in hint_lower or hint_lower in c_title)) or (
                    c_domain and c_domain != _REDIRECT_HOST and (c_domain in hint_lower or hint_lower in c_domain)
                ):
                    return chunk

        # 3. Single-chunk or fallback only if at least one chunk exists for the query?
        # Keep strict: require support or source-hint match when multiple chunks exist;
        # allow the sole chunk only when there is exactly 1 web chunk in metadata.
        if len(chunks) == 1:
            return chunks[0]
        return None

    def _resolve_redirects(self, results: List[Any], *, timeout_seconds: float = 3.0) -> None:
        """Resolve vertexaisearch redirect URLs to final target URLs in parallel."""
        targets = [r for r in results if _REDIRECT_HOST in (r.url or "")]
        if not targets:
            return

        def _resolve_one(item: Any) -> None:
            try:
                resp = requests.head(
                    item.url,
                    allow_redirects=True,
                    timeout=timeout_seconds,
                )
                final_url = str(getattr(resp, "url", "") or "").strip()
                if final_url and _REDIRECT_HOST not in final_url:
                    item.url = final_url
                    resolved_domain = self._extract_domain(final_url)
                    if resolved_domain and resolved_domain != "未知来源":
                        item.source = resolved_domain
            except Exception:
                # Keep redirect URL and chunk title as source on failure.
                pass

        with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
            list(pool.map(_resolve_one, targets))

    @staticmethod
    def _extract_domain(url: str) -> str:
        try:
            domain = urlparse(url).netloc
            return domain.replace("www.", "") if domain else "未知来源"
        except Exception:
            return "未知来源"
