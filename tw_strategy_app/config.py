# -*- coding: utf-8 -*-
"""Configuration loader for the standalone Taiwan Stock Strategy Web App."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS_PATH = Path(__file__).resolve().parent / "settings.yaml"

_PROVIDER_ALIASES: Dict[str, str] = {
    "yfinance": "yfinance",
    "yahoo": "yfinance",
    "yahoo_finance": "yfinance",
    "yuanta": "yuanta",
    "yuanta_spark": "yuanta",
}


def normalize_provider(value: Optional[str], default: str = "yfinance") -> str:
    """Normalize data source provider name to 'yfinance' or 'yuanta'."""
    if value is None or str(value).strip() == "":
        return default
    key = str(value).strip().lower()
    if key not in _PROVIDER_ALIASES:
        raise ValueError(
            f"Unsupported Taiwan data source provider: {value!r}. Expected 'yfinance' or 'yuanta'."
        )
    return _PROVIDER_ALIASES[key]


def _coerce_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return bool(value)


def _coerce_bounded_int(value: Any, default: int, *, minimum: int, maximum: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


@dataclass(frozen=True)
class TwStrategySettings:
    """Runtime settings for tw_strategy_app."""

    host: str = "127.0.0.1"
    port: int = 8766
    provider: str = "yfinance"
    fallback_to_yfinance: bool = False
    default_kline_days: int = 120
    quote_cache_ttl_seconds: int = 60
    institutional_days: int = 5
    auto_add_env: bool = True
    config_path: Path = DEFAULT_SETTINGS_PATH

    def to_public_dict(self) -> Dict[str, Any]:
        """Return JSON-safe settings without sensitive credentials."""
        return {
            "host": self.host,
            "port": self.port,
            "provider": self.provider,
            "fallback_to_yfinance": self.fallback_to_yfinance,
            "default_kline_days": self.default_kline_days,
            "quote_cache_ttl_seconds": self.quote_cache_ttl_seconds,
            "institutional_days": self.institutional_days,
            "auto_add_env": self.auto_add_env,
            "config_path": str(self.config_path),
        }


def load_settings(
    config_path: Optional[Path] = None,
    *,
    provider_override: Optional[str] = None,
    host_override: Optional[str] = None,
    port_override: Optional[int] = None,
) -> TwStrategySettings:
    """Load settings from settings.yaml with clean defaults and optional CLI overrides."""
    path = Path(config_path) if config_path is not None else DEFAULT_SETTINGS_PATH
    if not path.is_absolute():
        path = (_REPO_ROOT / path).resolve()

    raw: Dict[str, Any] = {}
    if path.is_file():
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        if loaded is not None:
            if not isinstance(loaded, dict):
                raise ValueError(f"Invalid settings YAML (expected mapping): {path}")
            raw = loaded

    server_cfg = raw.get("server") if isinstance(raw.get("server"), dict) else {}
    ds_cfg = raw.get("data_source") if isinstance(raw.get("data_source"), dict) else {}
    wl_cfg = raw.get("watchlist") if isinstance(raw.get("watchlist"), dict) else {}

    host = str(host_override if host_override is not None else server_cfg.get("host") or "127.0.0.1").strip()
    if not host:
        host = "127.0.0.1"
    port = _coerce_bounded_int(
        port_override if port_override is not None else server_cfg.get("port"),
        8766,
        minimum=1,
        maximum=65535,
    )
    provider = normalize_provider(
        provider_override if provider_override is not None else ds_cfg.get("provider"),
        default="yfinance",
    )
    fallback_to_yfinance = _coerce_bool(ds_cfg.get("fallback_to_yfinance"), False)
    default_kline_days = _coerce_bounded_int(
        ds_cfg.get("default_kline_days"),
        120,
        minimum=30,
        maximum=1000,
    )
    quote_cache_ttl_seconds = _coerce_bounded_int(
        ds_cfg.get("quote_cache_ttl_seconds"),
        60,
        minimum=0,
        maximum=3600,
    )
    institutional_days = _coerce_bounded_int(
        ds_cfg.get("institutional_days"),
        5,
        minimum=1,
        maximum=20,
    )
    auto_add_env = _coerce_bool(wl_cfg.get("auto_add_env"), True)

    return TwStrategySettings(
        host=host,
        port=port,
        provider=provider,
        fallback_to_yfinance=fallback_to_yfinance,
        default_kline_days=default_kline_days,
        quote_cache_ttl_seconds=quote_cache_ttl_seconds,
        institutional_days=institutional_days,
        auto_add_env=auto_add_env,
        config_path=path,
    )


def resolve_sqlite_db_path() -> Path:
    """Resolve the shared SQLite database path from repo configuration."""
    from src.config import get_config

    raw = str(getattr(get_config(), "database_path", "./data/stock_analysis.db") or "./data/stock_analysis.db")
    path = Path(raw)
    if not path.is_absolute():
        path = (_REPO_ROOT / path).resolve()
    return path
