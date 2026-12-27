# -*- coding: utf-8 -*-
"""Fail-open public web page text extractor for Research Studio."""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import List, Sequence
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_WHITESPACE_RE = re.compile(r"\s+")
_MAX_URLS = 8
_MIN_ARTICLE_CHARS = 200


@dataclass
class WebSource:
    """Extracted text content and status for a single URL."""

    url: str
    title: str = ""
    text: str = ""
    ok: bool = False
    error: str = ""


def _collapse_text(raw: str) -> str:
    return _WHITESPACE_RE.sub(" ", raw or "").strip()


def _extract_with_lxml(html_text: str) -> tuple[str, str]:
    from lxml import html as lxml_html

    tree = lxml_html.fromstring(html_text)
    for tag in tree.xpath("//script | //style | //noscript | //svg"):
        parent = tag.getparent()
        if parent is not None:
            parent.remove(tag)
    titles = tree.xpath("//title/text()")
    title = _collapse_text(titles[0]) if titles else ""
    text = _collapse_text(tree.text_content())
    return title, text


def fetch_url_text(url: str, timeout: int = 8, max_chars: int = 6000) -> WebSource:
    """Fetch a public HTTP/HTTPS page and extract readable text (fail-open)."""
    cleaned = str(url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return WebSource(url=cleaned, ok=False, error=f"Unsupported URL scheme: {parsed.scheme or 'none'}")

    try:
        resp = requests.get(
            cleaned,
            headers={"User-Agent": _DEFAULT_UA, "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"},
            timeout=timeout,
        )
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
            resp.encoding = resp.apparent_encoding or "utf-8"
        html_text = resp.text or ""
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("Failed to fetch URL %s: %s", cleaned, exc)
        return WebSource(url=cleaned, ok=False, error=str(exc))

    title = ""
    text = ""
    try:
        from newspaper import Article

        article = Article(cleaned)
        article.set_html(html_text)
        article.parse()
        title = _collapse_text(article.title or "")
        text = _collapse_text(article.text or "")
    except Exception as exc:  # noqa: BLE001 - fallback to lxml
        logger.debug("newspaper extraction failed for %s: %s", cleaned, exc)

    if len(text) < _MIN_ARTICLE_CHARS:
        try:
            fb_title, fb_text = _extract_with_lxml(html_text)
            if not title:
                title = fb_title
            if len(fb_text) > len(text):
                text = fb_text
        except Exception as exc:  # noqa: BLE001 - fail-open
            logger.warning("lxml extraction failed for %s: %s", cleaned, exc)
            if not text:
                return WebSource(url=cleaned, title=title, ok=False, error=str(exc))

    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars].rstrip() + "..."

    if not text:
        return WebSource(url=cleaned, title=title, ok=False, error="No readable text extracted")

    return WebSource(url=cleaned, title=title or parsed.netloc, text=text, ok=True)


def fetch_all(
    urls: Sequence[str],
    timeout: int = 8,
    max_chars: int = 6000,
) -> List[WebSource]:
    """Deduplicate, cap to _MAX_URLS, and fetch web sources concurrently."""
    unique_urls: List[str] = []
    seen: set[str] = set()
    for raw in urls:
        item = str(raw or "").strip()
        if not item or item in seen:
            continue
        seen.add(item)
        unique_urls.append(item)
        if len(unique_urls) >= _MAX_URLS:
            break

    if not unique_urls:
        return []

    max_workers = min(4, len(unique_urls))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        return list(pool.map(lambda u: fetch_url_text(u, timeout=timeout, max_chars=max_chars), unique_urls))
