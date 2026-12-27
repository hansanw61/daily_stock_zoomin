# -*- coding: utf-8 -*-
"""Minimal Gemini REST client supporting PDF multimodal parts and Google Search grounding."""

from __future__ import annotations

import base64
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests

logger = logging.getLogger(__name__)

_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_UPLOAD_URL = "https://generativelanguage.googleapis.com/upload/v1beta/files"
_RETRY_BACKOFF_SECONDS = (5, 15)
_FILE_POLL_INTERVAL_SECONDS = 2
_FILE_POLL_MAX_SECONDS = 60
_BLOCKING_FINISH_REASONS = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}
)


class GeminiError(RuntimeError):
    """Raised when Gemini API returns an error or unusable response."""


@dataclass
class GeminiResult:
    """Parsed Gemini generation output and grounding sources."""

    text: str
    sources: List[Dict[str, str]] = field(default_factory=list)
    usage: Dict[str, Any] = field(default_factory=dict)


def _extract_error_message(resp: requests.Response) -> str:
    try:
        data = resp.json()
        msg = data.get("error", {}).get("message")
        if msg:
            return f"HTTP {resp.status_code}: {msg}"
    except Exception:
        pass
    return f"HTTP {resp.status_code}: {(resp.text or '')[:300]}"


class GeminiClient:
    """Thin REST wrapper around Gemini generateContent and Files API."""

    def __init__(self, api_key: str, model: str, timeout: int = 300) -> None:
        key = str(api_key or "").strip()
        if not key:
            raise ValueError("Gemini API key is required")
        cleaned_model = str(model or "").strip()
        if cleaned_model.startswith("gemini/"):
            cleaned_model = cleaned_model[len("gemini/"):]
        if not cleaned_model:
            raise ValueError("Gemini model name is required")
        self.api_key = key
        self.model = cleaned_model
        self.timeout = max(10, int(timeout))

    def _auth_headers(self) -> Dict[str, str]:
        return {"x-goog-api-key": self.api_key}

    def build_pdf_parts(
        self,
        pdfs: Sequence[Tuple[str, bytes]],
        inline_max_bytes: int = 15 * 1024 * 1024,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Build inlineData or Files API fileData parts for PDF attachments."""
        if not pdfs:
            return [], []

        total_bytes = sum(len(data) for _, data in pdfs)
        if total_bytes <= inline_max_bytes:
            parts: List[Dict[str, Any]] = []
            for _name, data in pdfs:
                encoded = base64.b64encode(data).decode("ascii")
                parts.append(
                    {
                        "inlineData": {
                            "mimeType": "application/pdf",
                            "data": encoded,
                        }
                    }
                )
            return parts, []

        parts = []
        uploaded_names: List[str] = []
        try:
            for filename, data in pdfs:
                uri, name = self._upload_pdf(filename, data)
                uploaded_names.append(name)
                parts.append(
                    {
                        "fileData": {
                            "mimeType": "application/pdf",
                            "fileUri": uri,
                        }
                    }
                )
        except Exception:
            if uploaded_names:
                self.delete_files(uploaded_names)
            raise
        return parts, uploaded_names

    def _upload_pdf(self, filename: str, data: bytes) -> Tuple[str, str]:
        start_headers = {
            **self._auth_headers(),
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(len(data)),
            "X-Goog-Upload-Header-Content-Type": "application/pdf",
            "Content-Type": "application/json",
        }
        start_resp = requests.post(
            _UPLOAD_URL,
            headers=start_headers,
            json={"file": {"display_name": filename}},
            timeout=self.timeout,
        )
        if start_resp.status_code >= 400:
            raise GeminiError(f"Files API start failed: {_extract_error_message(start_resp)}")

        upload_url = (
            start_resp.headers.get("x-goog-upload-url")
            or start_resp.headers.get("X-Goog-Upload-URL")
            or ""
        ).strip()
        if not upload_url:
            raise GeminiError("Files API start response missing x-goog-upload-url header")

        upload_headers = {
            "Content-Length": str(len(data)),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        }
        upload_resp = requests.post(
            upload_url,
            headers=upload_headers,
            data=data,
            timeout=self.timeout,
        )
        if upload_resp.status_code >= 400:
            raise GeminiError(f"Files API upload failed: {_extract_error_message(upload_resp)}")

        body = upload_resp.json()
        file_obj = body.get("file") if isinstance(body, dict) else None
        if not isinstance(file_obj, dict):
            raise GeminiError("Files API upload response missing 'file' object")

        uri = str(file_obj.get("uri") or "").strip()
        name = str(file_obj.get("name") or "").strip()
        state = str(file_obj.get("state") or "ACTIVE").strip().upper()
        if not uri or not name:
            raise GeminiError("Files API upload response missing uri or name")

        if state == "PROCESSING":
            uri = self._wait_for_file_active(name, uri)
        elif state == "FAILED":
            raise GeminiError(f"Files API processing failed for {filename} ({name})")

        logger.info("Uploaded PDF via Files API: %s (%s)", filename, name)
        return uri, name

    def _wait_for_file_active(self, name: str, fallback_uri: str) -> str:
        deadline = time.monotonic() + _FILE_POLL_MAX_SECONDS
        poll_url = f"{_API_BASE}/{name}"
        while time.monotonic() < deadline:
            time.sleep(_FILE_POLL_INTERVAL_SECONDS)
            resp = requests.get(poll_url, headers=self._auth_headers(), timeout=self.timeout)
            if resp.status_code >= 400:
                raise GeminiError(f"Files API poll failed for {name}: {_extract_error_message(resp)}")
            info = resp.json()
            state = str(info.get("state") or "").strip().upper()
            if state == "ACTIVE":
                return str(info.get("uri") or fallback_uri).strip()
            if state == "FAILED":
                raise GeminiError(f"Files API processing failed for {name}")
        raise RuntimeError(f"Timed out waiting for Gemini file {name} to become ACTIVE")

    def delete_files(self, names: Sequence[str]) -> None:
        """Best-effort cleanup of uploaded Gemini Files API artifacts."""
        for name in names:
            cleaned = str(name or "").strip()
            if not cleaned:
                continue
            try:
                resp = requests.delete(
                    f"{_API_BASE}/{cleaned}",
                    headers=self._auth_headers(),
                    timeout=30,
                )
                if resp.status_code >= 400:
                    logger.warning("Failed to delete Gemini file %s: %s", cleaned, _extract_error_message(resp))
                else:
                    logger.info("Deleted temporary Gemini file: %s", cleaned)
            except Exception as exc:  # noqa: BLE001 - cleanup must not mask main error
                logger.warning("Exception deleting Gemini file %s: %s", cleaned, exc)

    def generate(
        self,
        prompt_text: str,
        pdf_parts: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> GeminiResult:
        """Call Gemini generateContent with optional PDF parts and Google Search grounding."""
        url = f"{_API_BASE}/models/{self.model}:generateContent"
        parts: List[Dict[str, Any]] = list(pdf_parts or [])
        parts.append({"text": prompt_text})
        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.4},
        }
        headers = {**self._auth_headers(), "Content-Type": "application/json"}

        last_error: Optional[str] = None
        resp: Optional[requests.Response] = None
        for attempt in range(len(_RETRY_BACKOFF_SECONDS) + 1):
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
            except requests.RequestException as exc:
                last_error = str(exc)
                if attempt < len(_RETRY_BACKOFF_SECONDS):
                    wait = _RETRY_BACKOFF_SECONDS[attempt]
                    logger.warning("Gemini request network error (attempt %d), retrying in %ds: %s", attempt + 1, wait, exc)
                    time.sleep(wait)
                    continue
                raise GeminiError(f"Gemini request failed: {exc}") from exc

            if resp.status_code == 200:
                break

            last_error = _extract_error_message(resp)
            if resp.status_code in {429} or 500 <= resp.status_code < 600:
                if attempt < len(_RETRY_BACKOFF_SECONDS):
                    wait = _RETRY_BACKOFF_SECONDS[attempt]
                    logger.warning("Gemini transient error (attempt %d), retrying in %ds: %s", attempt + 1, wait, last_error)
                    time.sleep(wait)
                    continue
            raise GeminiError(last_error)

        if resp is None or resp.status_code != 200:
            raise GeminiError(last_error or "Gemini request did not succeed")

        body = resp.json()
        return self._parse_response(body)

    @staticmethod
    def _parse_response(body: Dict[str, Any]) -> GeminiResult:
        prompt_feedback = body.get("promptFeedback") or {}
        block_reason = prompt_feedback.get("blockReason")
        if block_reason:
            raise GeminiError(f"Gemini prompt blocked: {block_reason}")

        candidates = body.get("candidates") or []
        if not candidates or not isinstance(candidates, list):
            raise GeminiError("Gemini response contained no candidates")

        candidate = candidates[0] or {}
        finish_reason = str(candidate.get("finishReason") or "").strip().upper()
        if finish_reason in _BLOCKING_FINISH_REASONS:
            raise GeminiError(f"Gemini generation stopped due to {finish_reason}")

        content = candidate.get("content") or {}
        raw_parts = content.get("parts") or []
        text_chunks: List[str] = []
        for part in raw_parts:
            if not isinstance(part, dict):
                continue
            if part.get("thought") is True:
                continue
            chunk = part.get("text")
            if isinstance(chunk, str) and chunk:
                text_chunks.append(chunk)
        text = "".join(text_chunks).strip()
        if not text:
            raise GeminiError(f"Gemini returned empty text (finishReason={finish_reason or 'unknown'})")

        metadata = candidate.get("groundingMetadata") or {}
        sources: List[Dict[str, str]] = []
        seen_uris: set[str] = set()
        for chunk in metadata.get("groundingChunks") or []:
            if not isinstance(chunk, dict):
                continue
            web = chunk.get("web") or {}
            uri = str(web.get("uri") or "").strip()
            if not uri or uri in seen_uris:
                continue
            seen_uris.add(uri)
            title = str(web.get("title") or uri).strip()
            sources.append({"title": title, "uri": uri})

        usage = body.get("usageMetadata") if isinstance(body.get("usageMetadata"), dict) else {}
        return GeminiResult(text=text, sources=sources, usage=usage)
