# -*- coding: utf-8 -*-
"""YAML configuration loader and validator for Research Studio."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional

import yaml

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "targets.yaml"
VALID_TARGET_TYPES = frozenset({"market", "stock"})


@dataclass
class StudioSettings:
    """Runtime settings loaded from targets.yaml."""

    model: str = ""
    kline_days: int = 120
    institutional_days: int = 10
    url_timeout_seconds: int = 8
    url_max_chars: int = 6000
    inline_pdf_max_mb: int = 15
    output_dir: str = "reports/research"
    host: str = "127.0.0.1"
    port: int = 8765


@dataclass
class Target:
    """Selectable analysis target definition."""

    id: str
    label: str
    type: str
    market: str
    symbol: str
    fetch_institutional: bool = False
    public_urls: List[str] = field(default_factory=list)


@dataclass
class StudioConfig:
    """Top-level Research Studio configuration."""

    settings: StudioSettings
    targets: List[Target]


def load_config(path: Optional[Path] = None) -> StudioConfig:
    """Load and validate targets.yaml."""
    cfg_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid config root in {cfg_path}: expected a mapping")

    raw_settings = raw.get("settings") or {}
    if not isinstance(raw_settings, dict):
        raise ValueError("Config 'settings' must be a mapping")

    settings = StudioSettings(
        model=str(raw_settings.get("model") or "").strip(),
        kline_days=int(raw_settings.get("kline_days", 120)),
        institutional_days=int(raw_settings.get("institutional_days", 10)),
        url_timeout_seconds=int(raw_settings.get("url_timeout_seconds", 8)),
        url_max_chars=int(raw_settings.get("url_max_chars", 6000)),
        inline_pdf_max_mb=int(raw_settings.get("inline_pdf_max_mb", 15)),
        output_dir=str(raw_settings.get("output_dir") or "reports/research").strip(),
        host=str(raw_settings.get("host") or "127.0.0.1").strip(),
        port=int(raw_settings.get("port", 8765)),
    )

    raw_targets = raw.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        raise ValueError("Config 'targets' must be a non-empty list")

    targets: List[Target] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_targets):
        if not isinstance(item, dict):
            raise ValueError(f"Target entry #{idx} must be a mapping")

        target_id = str(item.get("id") or "").strip()
        if not target_id:
            raise ValueError(f"Target entry #{idx} is missing a non-empty 'id'")
        if target_id in seen_ids:
            raise ValueError(f"Duplicate target id: {target_id}")
        seen_ids.add(target_id)

        target_type = str(item.get("type") or "").strip().lower()
        if target_type not in VALID_TARGET_TYPES:
            raise ValueError(
                f"Invalid target type '{target_type}' for '{target_id}'; expected one of {sorted(VALID_TARGET_TYPES)}"
            )

        symbol = str(item.get("symbol") or "").strip()
        if not symbol:
            raise ValueError(f"Target '{target_id}' is missing a non-empty 'symbol'")

        label = str(item.get("label") or target_id).strip()
        market = str(item.get("market") or "").strip().lower()
        fetch_institutional = bool(item.get("fetch_institutional", False))

        raw_urls = item.get("public_urls") or []
        if not isinstance(raw_urls, list):
            raise ValueError(f"Target '{target_id}' field 'public_urls' must be a list")
        public_urls = [str(u).strip() for u in raw_urls if str(u).strip()]

        targets.append(
            Target(
                id=target_id,
                label=label,
                type=target_type,
                market=market,
                symbol=symbol,
                fetch_institutional=fetch_institutional,
                public_urls=public_urls,
            )
        )

    return StudioConfig(settings=settings, targets=targets)


def get_target(cfg: StudioConfig, target_id: str) -> Target:
    """Return a target by id or raise KeyError."""
    for target in cfg.targets:
        if target.id == target_id:
            return target
    raise KeyError(f"Unknown target id: {target_id}")


def resolve_model(settings: StudioSettings, app_cfg: Any) -> str:
    """Resolve the Gemini model id from Studio settings and app config."""
    if settings.model:
        return settings.model.strip()

    litellm_model = str(getattr(app_cfg, "litellm_model", "") or "").strip()
    if litellm_model.startswith("gemini/"):
        model_name = litellm_model[len("gemini/"):].strip()
        if model_name:
            return model_name

    fallback = str(getattr(app_cfg, "gemini_model", "") or "").strip()
    if fallback:
        return fallback
    return "gemini-4-hydrogen"
