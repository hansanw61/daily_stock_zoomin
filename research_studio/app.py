# -*- coding: utf-8 -*-
"""Standalone FastAPI app for Research Studio."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse

from research_studio.config import StudioConfig, load_config
from research_studio.gemini_client import GeminiError
from research_studio.pipeline import generate_report, resolve_output_dir

logger = logging.getLogger(__name__)

INDEX_HTML_PATH = Path(__file__).resolve().parent / "templates" / "index.html"
_SAFE_REPORT_NAME_RE = re.compile(r"^[A-Za-z0-9_\-]+\.html$")


def create_app(studio_cfg: Optional[StudioConfig] = None) -> FastAPI:
    """Create the standalone FastAPI application."""
    cfg = studio_cfg if studio_cfg is not None else load_config()
    app = FastAPI(title="Research Studio", version="0.1.0")
    app.state.studio_cfg = cfg

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse(INDEX_HTML_PATH.read_text(encoding="utf-8"))

    @app.get("/api/targets")
    async def list_targets() -> List[dict]:
        return [
            {
                "id": t.id,
                "label": t.label,
                "type": t.type,
                "symbol": t.symbol,
            }
            for t in app.state.studio_cfg.targets
        ]

    @app.get("/api/reports")
    async def list_reports() -> List[dict]:
        output_dir = resolve_output_dir(app.state.studio_cfg.settings.output_dir)
        if not output_dir.exists():
            return []
        files = [
            p
            for p in output_dir.iterdir()
            if p.is_file() and _SAFE_REPORT_NAME_RE.fullmatch(p.name)
        ]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        items = []
        for path in files[:20]:
            mtime = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            items.append(
                {
                    "filename": path.name,
                    "url": f"/reports/{path.name}",
                    "mtime": mtime,
                }
            )
        return items

    @app.post("/api/reports")
    async def create_report(
        target_id: str = Form(...),
        urls: str = Form(""),
        files: List[UploadFile] = File(default=[]),
    ) -> dict:
        extra_urls = [line.strip() for line in (urls or "").splitlines() if line.strip()]
        pdfs: List[Tuple[str, bytes]] = []
        for upload in files or []:
            if not upload.filename:
                continue
            data = await upload.read()
            pdfs.append((upload.filename, data))

        try:
            result = await run_in_threadpool(
                generate_report,
                target_id,
                pdfs,
                extra_urls,
                studio_cfg=app.state.studio_cfg,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except GeminiError as exc:
            logger.error("Gemini error during report generation: %s", exc)
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - return clean error JSON to UI
            logger.exception("Unexpected error during report generation")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        return {
            "filename": result.filename,
            "url": f"/reports/{result.filename}",
            "warnings": result.warnings,
        }

    @app.get("/reports/{filename}")
    async def get_report(filename: str) -> FileResponse:
        if not _SAFE_REPORT_NAME_RE.fullmatch(filename or ""):
            raise HTTPException(status_code=404, detail="Report not found")
        output_dir = resolve_output_dir(app.state.studio_cfg.settings.output_dir).resolve()
        target_path = (output_dir / filename).resolve()
        if target_path.parent != output_dir or not target_path.is_file():
            raise HTTPException(status_code=404, detail="Report not found")
        return FileResponse(target_path, media_type="text/html; charset=utf-8")

    return app
