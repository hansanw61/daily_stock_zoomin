# -*- coding: utf-8 -*-
"""Jinja2 HTML renderer for standalone Research Studio reports."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import markdown2
from jinja2 import Environment, FileSystemLoader, select_autoescape

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

_jinja_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "j2", "xml"]),
)


def render_markdown_safe(text: str) -> str:
    """Convert Markdown to HTML while escaping any raw HTML tags."""
    return markdown2.markdown(
        text or "",
        extras=["tables", "fenced-code-blocks", "break-on-newline"],
        safe_mode="escape",
    )


def render_report(context: Dict[str, Any]) -> str:
    """Render the standalone single-file HTML research report."""
    template = _jinja_env.get_template("report.html.j2")
    payload = dict(context)
    payload["analysis_html"] = render_markdown_safe(str(payload.get("analysis_markdown") or ""))
    return template.render(**payload)
