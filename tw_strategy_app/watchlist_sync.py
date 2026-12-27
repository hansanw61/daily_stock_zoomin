# -*- coding: utf-8 -*-
"""Safe atomic sync of analyzed Taiwan symbols into `.env` STOCK_LIST."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from src.core.config_manager import ConfigManager
from src.services.market_symbol_utils import is_suffix_market_symbol
from src.services.stock_list_parser import split_stock_list
from tw_strategy_app.market_store import normalize_tw_symbol

logger = logging.getLogger(__name__)

_MASK_TOKEN = "******"


def _collect_sensitive_keys() -> Set[str]:
    keys: Set[str] = {"YT_ACCOUNT", "YT_PASSWORD", "YT_CERT_PASSWORD"}
    try:
        from src.core.config_registry import get_field_definition, get_registered_field_keys

        for key in get_registered_field_keys():
            defn = get_field_definition(key) or {}
            if defn.get("is_sensitive"):
                keys.add(str(key).upper())
    except Exception:
        pass
    return keys


class TwWatchlistEnvSync:
    """Manage Taiwan entries in `.env` STOCK_LIST via ConfigManager atomic locking."""

    def __init__(self, env_path: Optional[Path] = None) -> None:
        self._cm = ConfigManager(env_path=Path(env_path) if env_path is not None else None)
        self._sensitive_keys = _collect_sensitive_keys()

    @property
    def env_path(self) -> Path:
        return self._cm.env_path

    def _read_stock_list(self) -> List[str]:
        cfg_map = self._cm.read_config_map()
        raw = str(cfg_map.get("STOCK_LIST") or "")
        return [item.strip() for item in split_stock_list(raw) if item and item.strip()]

    def list_tw_stocks(self) -> List[str]:
        """Return deduplicated Taiwan (.TW/.TWO) entries currently stored in `.env`."""
        seen: Set[str] = set()
        result: List[str] = []
        for item in self._read_stock_list():
            upper = item.upper()
            if is_suffix_market_symbol(upper, "tw") and upper not in seen:
                seen.add(upper)
                result.append(upper)
        return result

    def _sync_os_environ_if_default(self, value: str) -> None:
        default_env = ConfigManager._resolve_env_path().resolve()
        if self._cm.env_path.resolve() == default_env:
            os.environ["STOCK_LIST"] = value

    def ensure_stock_in_env(self, raw_code: str) -> Dict[str, Any]:
        """Atomically append a canonical Taiwan stock code to `.env` STOCK_LIST if absent."""
        code = normalize_tw_symbol(raw_code)
        added = False
        already_present = False
        total_count = 0
        tw_count = 0

        with self._cm.locked():
            current = self._read_stock_list()
            upper_set = {item.upper() for item in current}
            if code in upper_set:
                already_present = True
                updated = current
            else:
                updated = [*current, code]
                new_value = ",".join(updated)
                self._cm.apply_updates(
                    [("STOCK_LIST", new_value)],
                    sensitive_keys=self._sensitive_keys,
                    mask_token=_MASK_TOKEN,
                )
                self._sync_os_environ_if_default(new_value)
                added = True
                logger.info("[tw-watchlist] Added %s to STOCK_LIST in %s", code, self._cm.env_path.name)

            total_count = len(updated)
            tw_count = sum(1 for item in updated if is_suffix_market_symbol(item.upper(), "tw"))

        return {
            "code": code,
            "added": added,
            "already_present": already_present,
            "tw_count": tw_count,
            "total_count": total_count,
        }

    def remove_stock_from_env(self, raw_code: str) -> Dict[str, Any]:
        """Atomically remove a Taiwan stock code from `.env` STOCK_LIST."""
        code = normalize_tw_symbol(raw_code)
        removed = False
        tw_count = 0
        total_count = 0

        with self._cm.locked():
            current = self._read_stock_list()
            updated = [item for item in current if item.upper() != code]
            if len(updated) != len(current):
                new_value = ",".join(updated)
                self._cm.apply_updates(
                    [("STOCK_LIST", new_value)],
                    sensitive_keys=self._sensitive_keys,
                    mask_token=_MASK_TOKEN,
                )
                self._sync_os_environ_if_default(new_value)
                removed = True
                logger.info("[tw-watchlist] Removed %s from STOCK_LIST in %s", code, self._cm.env_path.name)
            total_count = len(updated)
            tw_count = sum(1 for item in updated if is_suffix_market_symbol(item.upper(), "tw"))

        return {
            "code": code,
            "removed": removed,
            "tw_count": tw_count,
            "total_count": total_count,
        }
