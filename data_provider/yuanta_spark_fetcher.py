# -*- coding: utf-8 -*-
"""
Yuanta Securities Spark API read-only market-data fetcher (Taiwan .TW / .TWO).

Design constraints:
- Strictly read-only: trading/order methods are never imported, referenced, or exposed.
- Lazy in-process singleton session: connects only on the first Taiwan market request.
- Uses .NET 8 CoreCLR via pythonnet to load YuantaSparkAPI.dll from YT_SPARK_DIR.
- Converts asynchronous OnResponse callbacks into synchronous calls with bounded timeouts.
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import math
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import pandas as pd

from .base import (
    BaseFetcher,
    DataFetchError,
    DataSourceUnavailableError,
    STANDARD_COLUMNS,
)
from .realtime_types import RealtimeSource, UnifiedRealtimeQuote, safe_float, safe_int
from src.services.market_symbol_utils import is_suffix_market_symbol

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_SPARK_DIR = "./yt_spark_api"
_DEFAULT_REQUEST_TIMEOUT_SECONDS = 15.0
_DEFAULT_LOGIN_COOLDOWN_SECONDS = 120.0
_DEFAULT_CONNECT_WAIT_SECONDS = 30.0
_POST_GS_CONNECT_SETTLE_SECONDS = 0.25
_REJECTED_CALLBACK_GRACE_SECONDS = 0.3
_MAX_LOGIN_DISPATCH_ATTEMPTS = 3
_LOGIN_RETRY_DELAY_SECONDS = 1.0
_POST_LOGIN_SETTLE_SECONDS = 0.5
_MAX_KLINE_CHUNK_DAYS = 360
_LOGIN_SUCCESS_CODES = frozenset({"0001", "00001"})
_CERT_ERROR_HINTS = ("cert", "ca ", "ca_", "pfx", "憑證", "凭证", "簽章", "签章", "certificate")
_NON_GS_SOCKET_LABELS = ("即時回報", "台股報價", "國內期貨報價", "國外期貨報價")
_GS_HOST_LABEL = "交易主機"
_GS_CONNECT_FAILED_HINT = "無法連線交易主機"
_OPEN_CONNECT_ERROR_PREFIX = "[開啟連線]"


def _get_config_safe(config: Any = None) -> Any:
    if config is not None:
        return config
    try:
        from src.config import get_config

        return get_config()
    except Exception:
        return None


def _read_setting(config: Any, attr_name: str, env_name: str, default: Any = None) -> Any:
    cfg = _get_config_safe(config)
    if cfg is not None and hasattr(cfg, attr_name):
        value = getattr(cfg, attr_name)
        if value is not None and (not isinstance(value, str) or value.strip() != ""):
            return value
    env_val = os.getenv(env_name)
    if env_val is not None and env_val.strip() != "":
        return env_val.strip()
    return default


def _mask_secret(value: Optional[str]) -> str:
    text = (value or "").strip()
    if not text:
        return "***"
    if len(text) <= 4:
        return "*" * len(text)
    return f"{text[:2]}{'*' * (len(text) - 4)}{text[-2:]}"


def _sanitize_message(message: Any, secrets: Iterable[Optional[str]]) -> str:
    text = str(message or "").strip()
    for secret in secrets:
        s = (secret or "").strip()
        if s and s in text:
            text = text.replace(s, _mask_secret(s))
    return text


def _parse_tw_symbol(stock_code: str) -> Optional[Tuple[str, str]]:
    """Parse a Taiwan suffix symbol into (base_code, market_key).

    Examples:
        '2317.TW'  -> ('2317', 'TSE')
        '6505.TWO' -> ('6505', 'OTC')
    """
    code = (stock_code or "").strip().upper()
    if not is_suffix_market_symbol(code, "tw"):
        return None
    base, suffix = code.rsplit(".", 1)
    market_key = "OTC" if suffix == "TWO" else "TSE"
    return base, market_key


def _parse_date_str(value: Any) -> Optional[str]:
    """Normalize Yuanta timestamp/date values (including .NET DateTime) to YYYY-MM-DD."""
    if value is None:
        return None
    # Handle .NET System.DateTime directly to avoid locale-dependent string formats
    # such as "2026/12/26 上午 12:00:00".
    if hasattr(value, "Year") and hasattr(value, "Month") and hasattr(value, "Day"):
        try:
            year = int(value.Year)
            month = int(value.Month)
            day = int(value.Day)
            if 1900 <= year <= 2200 and 1 <= month <= 12 and 1 <= day <= 31:
                return f"{year:04d}-{month:02d}-{day:02d}"
        except Exception:
            pass
    if hasattr(value, "strftime"):
        try:
            return value.strftime("%Y-%m-%d")
        except Exception:
            pass
    text = str(value).strip()
    if not text:
        return None
    token = text.split(" ")[0].split("T")[0].strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(token, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    parsed = pd.to_datetime(text, errors="coerce")
    if pd.notna(parsed):
        return parsed.strftime("%Y-%m-%d")
    return None


def _get_attr(obj: Any, names: Tuple[str, ...], default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return default
    for name in names:
        if hasattr(obj, name):
            val = getattr(obj, name)
            if val is not None:
                return val
    return default


def _to_finite_float(value: Any) -> Optional[float]:
    num = safe_float(value, default=None)
    if num is None or not math.isfinite(num):
        return None
    return num


def _to_int_or_none(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_pos_int(value: Any, default: int = 1000) -> int:
    parsed = safe_int(value, default=None)
    if parsed is None or parsed < 1:
        return default
    return parsed


def _iter_dotnet_collection(collection: Any) -> List[Any]:
    if collection is None:
        return []
    try:
        return list(collection)
    except TypeError:
        count = getattr(collection, "Count", None)
        if count is None:
            return []
        items = []
        for idx in range(int(count)):
            items.append(collection[idx])
        return items


def _resolve_enum_member(enum_cls: Any, candidates: Tuple[str, ...], fallback: Any = None) -> Any:
    if enum_cls is None:
        return fallback
    for name in candidates:
        if hasattr(enum_cls, name):
            return getattr(enum_cls, name)
    return fallback


def _is_login_success(msg_code: Any, count: Any = None) -> bool:
    """Evaluate Yuanta LoginStatus per Login_IO_Spec.doc.

    Official spec: '0000' = failure, '0001' (or '00001' in sample) = success.
    """
    code_text = str(msg_code).strip() if msg_code is not None else ""
    if code_text == "0000":
        return False
    if code_text in _LOGIN_SUCCESS_CODES:
        return True
    parsed_count = _to_int_or_none(count)
    if parsed_count is not None and parsed_count > 0:
        return True
    return False


def _split_date_chunks(start_date: str, end_date: str, max_days: int = _MAX_KLINE_CHUNK_DAYS) -> List[Tuple[str, str]]:
    """Split an inclusive YYYY-MM-DD range into chunks of at most max_days."""
    start_dt = datetime.strptime(start_date[:10], "%Y-%m-%d").date()
    end_dt = datetime.strptime(end_date[:10], "%Y-%m-%d").date()
    if start_dt > end_dt:
        return []
    chunks: List[Tuple[str, str]] = []
    cur = start_dt
    while cur <= end_dt:
        chunk_end = min(end_dt, cur + timedelta(days=max_days - 1))
        chunks.append((cur.strftime("%Y-%m-%d"), chunk_end.strftime("%Y-%m-%d")))
        cur = chunk_end + timedelta(days=1)
    return chunks


@dataclass(frozen=True)
class _YuantaRuntimeConfig:
    account: str
    password: str
    spark_dir: Path
    env_mode: str = "PROD"
    cert_path: Optional[str] = None
    cert_password: Optional[str] = None
    volume_unit_multiplier: int = 1000
    request_timeout_seconds: float = _DEFAULT_REQUEST_TIMEOUT_SECONDS
    connect_timeout_seconds: float = _DEFAULT_CONNECT_WAIT_SECONDS
    login_cooldown_seconds: float = _DEFAULT_LOGIN_COOLDOWN_SECONDS

    def secret_values(self) -> Tuple[Optional[str], ...]:
        return (self.account, self.password, self.cert_password)


@dataclass
class _PendingRequest:
    expected_indices: Tuple[str, ...]
    expected_code: Optional[str]
    event: threading.Event
    payload: Any = None
    received_index: str = ""
    received: bool = False
    error_dw_index: Optional[int] = None
    error_message: str = ""


class _YuantaSparkSession:
    """Thread-safe lazy singleton wrapper over YuantaSparkAPITrader callbacks."""

    def __init__(
        self,
        runtime_cfg: _YuantaRuntimeConfig,
        *,
        trader_factory: Optional[Callable[[], Tuple[Any, Dict[str, Any]]]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cfg = runtime_cfg
        self._trader_factory = trader_factory
        self._clock = clock

        self._lifecycle_lock = threading.RLock()
        self._request_lock = threading.RLock()
        self._pending_lock = threading.Lock()
        self._pending: Optional[_PendingRequest] = None

        self._trader: Any = None
        self._sdk_types: Dict[str, Any] = {}
        self._logged_in = False
        self._open_done_event = threading.Event()
        self._gs_connected = False
        self._open_error = ""
        self._last_system_message = ""
        self._cooldown_until = 0.0
        self._last_error = ""
        self._handler_attached = False
        self._response_delegate: Any = None
        self._atexit_registered = False

    def in_cooldown(self) -> bool:
        return (not self._logged_in) and self._clock() < self._cooldown_until

    def _enter_cooldown(self, reason: str) -> None:
        self._last_error = _sanitize_message(reason, self._cfg.secret_values())
        self._cooldown_until = self._clock() + self._cfg.login_cooldown_seconds
        self._logged_in = False

    def _load_sdk_and_trader(self) -> Tuple[Any, Dict[str, Any]]:
        if self._trader_factory is not None:
            return self._trader_factory()

        spark_dir = self._cfg.spark_dir
        dll_path = spark_dir / "YuantaSparkAPI.dll"
        if not spark_dir.exists() or not dll_path.is_file():
            raise DataSourceUnavailableError(
                f"YuantaSparkAPI.dll not found under {spark_dir}. "
                "Place the Yuanta Spark API SDK in YT_SPARK_DIR (default: ./yt_spark_api)."
            )

        try:
            from pythonnet import load as pythonnet_load
        except ImportError as exc:
            raise DataSourceUnavailableError(
                "pythonnet is not installed. Run `pip install pythonnet` to enable YuantaSparkFetcher."
            ) from exc

        try:
            pythonnet_load("coreclr")
        except Exception as exc:
            # CoreCLR may already be loaded in the current process.
            logger.debug("[YuantaSpark] coreclr load notice: %s", exc)

        import clr  # type: ignore

        spark_dir_str = str(spark_dir)
        if spark_dir_str not in sys.path:
            sys.path.append(spark_dir_str)
        if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
            os.add_dll_directory(spark_dir_str)

        clr.AddReference("System.Collections")
        clr.AddReference("YuantaSparkAPI")

        from System.Collections.Generic import List as DotNetList  # type: ignore
        from YuantaOneAPI import (  # type: ignore
            KLineType,
            OnResponseEventHandler,
            Quote,
            YuantaSparkAPITrader,
            enumEnvironmentMode,
            enumLangType,
            enumLogType,
            enumMarketType,
        )

        sdk_types = {
            "KLineType": KLineType,
            "OnResponseEventHandler": OnResponseEventHandler,
            "Quote": Quote,
            "DotNetList": DotNetList,
            "enumEnvironmentMode": enumEnvironmentMode,
            "enumLangType": enumLangType,
            "enumLogType": enumLogType,
            "enumMarketType": enumMarketType,
        }
        trader = YuantaSparkAPITrader()
        return trader, sdk_types

    def _cert_hint_if_needed(self, msg: str, dw_index: Optional[int] = None) -> str:
        lowered = (msg or "").lower()
        if self._cfg.cert_path:
            return ""
        if dw_index == 9 or any(token in lowered for token in _CERT_ERROR_HINTS):
            return " (hint: set YT_CERT_PATH and YT_CERT_PASSWORD if certificate login is required)"
        return ""

    def _login_error_hint(self, msg_code: Any, msg: str, dw_index: Optional[int] = None) -> str:
        code_text = str(msg_code or "").strip()
        if code_text == "0112":
            return (
                " (hint: verify Yuanta Spark API PROD permission is activated for this account; "
                "check YT_ENV_MODE=PROD vs UAT)"
            )
        if code_text == "0102":
            return " (hint: Yuanta account password may be frozen or not yet enabled)"
        return self._cert_hint_if_needed(msg, dw_index)

    def _on_response(self, int_mark: Any, dw_index: Any, str_index: Any, obj_handle: Any, obj_value: Any) -> None:
        mark = _to_int_or_none(int_mark)
        dw = _to_int_or_none(dw_index)
        index_name = str(str_index or "").strip()

        if mark == 0:
            sys_msg = _sanitize_message(obj_value, self._cfg.secret_values())
            self._last_system_message = sys_msg
            is_aux_socket = (
                any(label in sys_msg for label in _NON_GS_SOCKET_LABELS)
                and (_GS_HOST_LABEL not in sys_msg)
            )
            if dw == 1:
                if not is_aux_socket:
                    self._gs_connected = True
                    self._open_error = ""
                    self._open_done_event.set()
                    logger.debug("[YuantaSpark] Trading host connected (dwIndex=1): %s", sys_msg)
                else:
                    logger.debug("[YuantaSpark] Auxiliary channel connected (dwIndex=1): %s", sys_msg)
            elif dw == 0 and _GS_CONNECT_FAILED_HINT in sys_msg:
                self._gs_connected = False
                self._open_error = sys_msg
                self._open_done_event.set()
                logger.warning("[YuantaSpark] Trading host unavailable (dwIndex=0): %s", sys_msg)
            elif dw in (2, 3):
                if _OPEN_CONNECT_ERROR_PREFIX in sys_msg:
                    self._gs_connected = False
                    self._logged_in = False
                    self._open_error = sys_msg
                    self._open_done_event.set()
                    logger.warning("[YuantaSpark] Open connection failed (dwIndex=%s): %s", dw, sys_msg)
                elif is_aux_socket:
                    logger.debug("[YuantaSpark] Auxiliary channel disconnected (dwIndex=%s): %s", dw, sys_msg)
                else:
                    self._gs_connected = False
                    self._logged_in = False
                    logger.warning("[YuantaSpark] Trading host disconnected or network error (dwIndex=%s): %s", dw, sys_msg)
            else:
                logger.debug("[YuantaSpark] System event (dwIndex=%s): %s", dw, sys_msg)
            return

        if mark == 1 and index_name == "":
            err_msg = _sanitize_message(obj_value, self._cfg.secret_values())
            if dw == 7 and "255.255.255.255" in err_msg:
                logger.debug("[YuantaSpark] Ignored background socket read error (dwIndex=7): %s", err_msg)
                return
            with self._pending_lock:
                pending = self._pending
                if pending is None:
                    return
                pending.error_dw_index = dw
                pending.error_message = err_msg
                pending.event.set()
            return

        with self._pending_lock:
            pending = self._pending
            if pending is None:
                return
            if pending.expected_indices and index_name not in pending.expected_indices:
                return
            if pending.expected_code and obj_value is not None:
                resp_code = str(_get_attr(obj_value, ("StockCode", "StkCode"), "") or "").strip().upper()
                if resp_code and resp_code != pending.expected_code.upper():
                    return
            pending.payload = obj_value
            pending.received_index = index_name
            pending.received = True
            pending.event.set()

    def _send_and_wait(
        self,
        expected_indices: Tuple[str, ...],
        sender: Callable[[], Any],
        *,
        expected_code: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Tuple[str, Any]:
        wait_timeout = self._cfg.request_timeout_seconds if timeout is None else timeout
        with self._request_lock:
            pending = _PendingRequest(
                expected_indices=expected_indices,
                expected_code=expected_code,
                event=threading.Event(),
            )
            with self._pending_lock:
                self._pending = pending
            try:
                sent = sender()
                if sent is False:
                    # Synchronous SDK calls (e.g. Login) may emit OnResponse before returning False.
                    pending.event.wait(_REJECTED_CALLBACK_GRACE_SECONDS)
                    if pending.error_dw_index is not None:
                        hint = self._cert_hint_if_needed(pending.error_message, pending.error_dw_index)
                        raise DataFetchError(
                            f"Yuanta Spark error for {expected_indices[0]} "
                            f"(dwIndex={pending.error_dw_index}): {pending.error_message or 'unknown error'}{hint}"
                        )
                    if pending.received:
                        return pending.received_index, pending.payload
                    detail = f": {self._last_system_message}" if self._last_system_message else ""
                    raise DataFetchError(
                        f"Yuanta Spark command {expected_indices[0]} rejected before dispatch{detail}"
                    )
                if not pending.event.wait(wait_timeout):
                    raise DataFetchError(
                        f"Yuanta Spark response timeout after {wait_timeout:.1f}s for {expected_indices[0]}"
                    )
                if pending.error_dw_index is not None:
                    hint = self._cert_hint_if_needed(pending.error_message, pending.error_dw_index)
                    raise DataFetchError(
                        f"Yuanta Spark error for {expected_indices[0]} "
                        f"(dwIndex={pending.error_dw_index}): {pending.error_message or 'unknown error'}{hint}"
                    )
                return pending.received_index, pending.payload
            finally:
                with self._pending_lock:
                    if self._pending is pending:
                        self._pending = None

    def _close_trader_quietly(self) -> None:
        trader = self._trader
        was_logged_in = self._logged_in
        self._logged_in = False
        self._gs_connected = False
        self._open_done_event.clear()
        self._trader = None
        self._handler_attached = False
        self._response_delegate = None
        if trader is None:
            return
        if was_logged_in:
            try:
                if hasattr(trader, "LogOut"):
                    trader.LogOut()
            except Exception:
                logger.debug("[YuantaSpark] LogOut during shutdown failed", exc_info=True)
        try:
            if hasattr(trader, "Close"):
                trader.Close()
        except Exception:
            logger.debug("[YuantaSpark] Close during shutdown failed", exc_info=True)

    def ensure_connected(self) -> Any:
        if self._logged_in and self._trader is not None:
            return self._trader

        with self._lifecycle_lock:
            if self._logged_in and self._trader is not None:
                return self._trader
            if self.in_cooldown():
                raise DataSourceUnavailableError(
                    f"YuantaSparkFetcher in cooldown after previous error: {self._last_error or 'connection failed'}"
                )

            try:
                trader, sdk_types = self._load_sdk_and_trader()
                self._trader = trader
                self._sdk_types = sdk_types

                if hasattr(trader, "SetLogType"):
                    log_mode = _resolve_enum_member(sdk_types.get("enumLogType"), ("COMMON",), None)
                    if log_mode is not None:
                        trader.SetLogType(log_mode)

                if not self._handler_attached:
                    handler_cls = sdk_types.get("OnResponseEventHandler")
                    if handler_cls is not None:
                        self._response_delegate = handler_cls(self._on_response)
                        trader.OnResponse += self._response_delegate
                    else:
                        trader.OnResponse += self._on_response
                    self._handler_attached = True

                env_enum = sdk_types.get("enumEnvironmentMode")
                if self._cfg.env_mode == "UAT":
                    env_mode = _resolve_enum_member(env_enum, ("UAT", "Test", "TEST"), "UAT")
                else:
                    env_mode = _resolve_enum_member(env_enum, ("PROD", "Production", "PRODUCTION"), "PROD")

                self._open_done_event.clear()
                self._gs_connected = False
                self._open_error = ""
                self._last_system_message = ""
                logger.info(
                    "[YuantaSpark] Opening session (env=%s, account=%s)",
                    self._cfg.env_mode,
                    _mask_secret(self._cfg.account),
                )
                trader.Open(env_mode)

                self._open_done_event.wait(timeout=self._cfg.connect_timeout_seconds)
                if self._open_error:
                    raise DataSourceUnavailableError(f"Yuanta Spark open failed: {self._open_error}")
                if not self._gs_connected:
                    if self._trader_factory is None:
                        raise DataSourceUnavailableError(
                            f"Yuanta Spark trading host did not connect within {self._cfg.connect_timeout_seconds:.1f}s"
                        )
                    logger.debug(
                        "[YuantaSpark] Mock connect event not emitted within %.1fs; proceeding with login attempt",
                        self._cfg.connect_timeout_seconds,
                    )

                if self._trader_factory is None:
                    # SDK emits trading host connected just before flipping IsGsDisconnected
                    # and constructing LoginClientHandle.
                    time.sleep(_POST_GS_CONNECT_SETTLE_SECONDS)

                def _dispatch_login_once() -> Any:
                    if self._cfg.cert_path:
                        # Official 4-argument signature: Login(PfxPath, PfxPass, Account, Pass)
                        return trader.Login(
                            self._cfg.cert_path,
                            self._cfg.cert_password or "",
                            self._cfg.account,
                            self._cfg.password,
                        )
                    return trader.Login(self._cfg.account, self._cfg.password)

                mode_label = "certificate" if self._cfg.cert_path else "account/password"
                max_attempts = _MAX_LOGIN_DISPATCH_ATTEMPTS if self._trader_factory is None else 1
                login_resp = None
                for attempt in range(1, max_attempts + 1):
                    logger.info(
                        "[YuantaSpark] Logging in with %s mode (attempt %d/%d, account=%s)",
                        mode_label,
                        attempt,
                        max_attempts,
                        _mask_secret(self._cfg.account),
                    )
                    try:
                        _, login_resp = self._send_and_wait(("Login",), _dispatch_login_once)
                        break
                    except DataFetchError as exc:
                        if "rejected before dispatch" not in str(exc) or attempt >= max_attempts:
                            raise
                        logger.debug(
                            "[YuantaSpark] Login rejected before dispatch (attempt %d/%d); retrying in %.1fs",
                            attempt,
                            max_attempts,
                            _LOGIN_RETRY_DELAY_SECONDS,
                        )
                        time.sleep(_LOGIN_RETRY_DELAY_SECONDS)

                status = _get_attr(login_resp, ("LoginStatus", "Status"), login_resp)
                msg_code = _get_attr(status, ("MsgCode", "Code"), None)
                msg_count = _get_attr(status, ("Count",), None)
                msg_content = _sanitize_message(
                    _get_attr(status, ("MsgContent", "Message"), ""),
                    self._cfg.secret_values(),
                )
                if not _is_login_success(msg_code, msg_count):
                    hint = self._login_error_hint(msg_code, msg_content)
                    raise DataSourceUnavailableError(
                        f"Yuanta Spark login failed (code={msg_code}): {msg_content or 'unknown error'}{hint}"
                    )

                self._logged_in = True
                self._cooldown_until = 0.0
                self._last_error = ""
                if not self._atexit_registered:
                    atexit.register(self.close)
                    self._atexit_registered = True
                if self._trader_factory is None:
                    time.sleep(_POST_LOGIN_SETTLE_SECONDS)
                logger.info("[YuantaSpark] Session login succeeded (account=%s)", _mask_secret(self._cfg.account))
                return trader

            except DataSourceUnavailableError as exc:
                safe_msg = _sanitize_message(exc, self._cfg.secret_values())
                self._close_trader_quietly()
                self._enter_cooldown(safe_msg)
                logger.warning("[YuantaSpark] Connection unavailable: %s", safe_msg)
                raise DataSourceUnavailableError(safe_msg) from exc
            except Exception as exc:
                safe_msg = _sanitize_message(exc, self._cfg.secret_values())
                self._close_trader_quietly()
                self._enter_cooldown(safe_msg)
                logger.warning("[YuantaSpark] Login error: %s", safe_msg)
                raise DataSourceUnavailableError(f"Yuanta Spark connection failed: {safe_msg}") from exc

    def _resolve_market_enum(self, market_key: str) -> Any:
        market_enum = self._sdk_types.get("enumMarketType")
        if market_key == "OTC":
            return _resolve_enum_member(market_enum, ("TWOTC", "OTC", "TPEx", "TPEX"), "TWOTC")
        return _resolve_enum_member(market_enum, ("TWSE", "TSE"), "TWSE")

    def _resolve_day_kline_enum(self) -> Any:
        kline_enum = self._sdk_types.get("KLineType")
        member = _resolve_enum_member(kline_enum, ("日線", "Day", "DAY"), None)
        if member is not None:
            return member
        if callable(kline_enum):
            return kline_enum(11)
        return "日線"

    def _resolve_lang_enum(self) -> Any:
        lang_enum = self._sdk_types.get("enumLangType")
        return _resolve_enum_member(lang_enum, ("UTF8", "NORMAL"), 0)

    def get_kline_chunk(self, base_code: str, market_key: str, start_date: str, end_date: str) -> List[Dict[str, Any]]:
        trader = self.ensure_connected()
        day_type = self._resolve_day_kline_enum()
        market_type = self._resolve_market_enum(market_key)
        lang_type = self._resolve_lang_enum()
        s_date = start_date[:10].replace("-", "/")
        e_date = end_date[:10].replace("-", "/")

        _, resp = self._send_and_wait(
            ("GetKLine",),
            lambda: trader.GetKLine(
                self._cfg.account,
                day_type,
                market_type,
                base_code,
                s_date,
                e_date,
                lang_type,
            ),
            expected_code=base_code,
        )
        raw_list = _get_attr(resp, ("KLineList", "DataList", "Items"), resp)
        items = _iter_dotnet_collection(raw_list)
        rows: List[Dict[str, Any]] = []
        for item in items:
            row_date = _parse_date_str(_get_attr(item, ("TimeStamp", "Date", "TradeDate", "MatchDate")))
            if not row_date:
                continue
            rows.append(
                {
                    "date": row_date,
                    "open": _to_finite_float(_get_attr(item, ("OpenPrice", "Open"))),
                    "high": _to_finite_float(_get_attr(item, ("HighPrice", "High"))),
                    "low": _to_finite_float(_get_attr(item, ("LowPrice", "Low"))),
                    "close": _to_finite_float(_get_attr(item, ("ClosePrice", "Close", "DealPrice"))),
                    "volume": _to_finite_float(_get_attr(item, ("DealVol", "Volume", "TotalVol"))),
                    "amount": _to_finite_float(_get_attr(item, ("DealAmt", "Amount", "TotalAmt"))),
                }
            )
        return rows

    def _build_quote_list(self, base_code: str, market_type: Any) -> Any:
        quote_cls = self._sdk_types.get("Quote")
        dotnet_list_cls = self._sdk_types.get("DotNetList")
        if quote_cls is not None:
            q = quote_cls()
            q.MarketType = market_type
            q.StockCode = base_code
            if dotnet_list_cls is not None:
                quote_list = dotnet_list_cls[quote_cls]()
                quote_list.Add(q)
                return quote_list
            return [q]
        return [{"MarketType": market_type, "StockCode": base_code}]

    def get_quote_snapshot(self, base_code: str, market_key: str) -> Optional[Dict[str, Any]]:
        trader = self.ensure_connected()
        market_type = self._resolve_market_enum(market_key)
        lang_type = self._resolve_lang_enum()

        if not (hasattr(trader, "GetWatchListAll") and callable(getattr(trader, "GetWatchListAll"))):
            logger.debug("[YuantaSpark] Trader does not expose GetWatchListAll")
            return None

        quote_list = self._build_quote_list(base_code, market_type)
        _, resp = self._send_and_wait(
            ("GetWatchListAll", "QueryWatchList"),
            lambda: trader.GetWatchListAll(self._cfg.account, quote_list, lang_type),
        )
        if resp is None:
            return None

        entries = _iter_dotnet_collection(
            _get_attr(resp, ("QueryWatchList", "WatchList", "QuoteList", "Items"), None)
        )
        target_item = None
        if entries:
            for item in entries:
                item_code = str(_get_attr(item, ("StkCode", "StockCode", "Code"), "") or "").strip().upper()
                if item_code == base_code.upper():
                    target_item = item
                    break
            if target_item is None and len(entries) == 1:
                target_item = entries[0]
        else:
            target_item = resp

        if target_item is None:
            return None

        deal_price = _to_finite_float(_get_attr(target_item, ("DealPrice", "ClosePrice", "LastPrice", "Price")))
        open_price = _to_finite_float(_get_attr(target_item, ("OpenPrice", "Open")))
        pre_close = _to_finite_float(_get_attr(target_item, ("YstPrice", "PrevClose", "ReferencePrice")))
        open_ref = _to_finite_float(_get_attr(target_item, ("OpenRefPrice", "RefPrice")))
        price = deal_price
        if (price is None or price <= 0.0) and (open_price is None or open_price <= 0.0):
            if open_ref is not None and open_ref > 0.0:
                price = open_ref
            elif pre_close is not None and pre_close > 0.0:
                price = pre_close

        return {
            "code": str(_get_attr(target_item, ("StkCode", "StockCode", "Code"), base_code) or base_code).strip(),
            "name": str(_get_attr(target_item, ("StkName", "StockName", "Name"), "") or "").strip(),
            "price": price,
            "open": open_price,
            "high": _to_finite_float(_get_attr(target_item, ("HighPrice", "High"))),
            "low": _to_finite_float(_get_attr(target_item, ("LowPrice", "Low"))),
            "pre_close": pre_close,
            "volume": _to_finite_float(_get_attr(target_item, ("TotalVol", "DealVol", "Vol", "Volume"))),
            # TotalDealAmt is an int32 in the official spec with exchange-specific unit;
            # compute amount from price * volume in caller until confirmed live.
            "raw_total_deal_amt": _to_finite_float(_get_attr(target_item, ("TotalDealAmt",))),
        }

    def close(self) -> None:
        with self._lifecycle_lock:
            self._close_trader_quietly()


_SHARED_SESSION_LOCK = threading.Lock()
_SHARED_SESSIONS: Dict[Tuple[Any, ...], _YuantaSparkSession] = {}


def _get_shared_session(runtime_cfg: _YuantaRuntimeConfig) -> _YuantaSparkSession:
    key = (
        runtime_cfg.account,
        str(runtime_cfg.spark_dir),
        runtime_cfg.env_mode,
        runtime_cfg.cert_path or "",
    )
    with _SHARED_SESSION_LOCK:
        session = _SHARED_SESSIONS.get(key)
        if session is None:
            session = _YuantaSparkSession(runtime_cfg)
            _SHARED_SESSIONS[key] = session
        return session


def reset_shared_sessions() -> None:
    """Close and clear cached Yuanta Spark sessions (mainly for tests/reload)."""
    with _SHARED_SESSION_LOCK:
        sessions = list(_SHARED_SESSIONS.values())
        _SHARED_SESSIONS.clear()
    for session in sessions:
        session.close()


class YuantaSparkFetcher(BaseFetcher):
    """Read-only Taiwan stock (.TW / .TWO) fetcher backed by Yuanta Spark API."""

    name = "YuantaSparkFetcher"
    allow_empty_daily_data = False

    def __init__(
        self,
        *,
        config: Any = None,
        session: Optional[_YuantaSparkSession] = None,
        trader_factory: Optional[Callable[[], Tuple[Any, Dict[str, Any]]]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runtime_cfg = self._build_runtime_config(config)
        self.priority = _to_pos_int(_read_setting(config, "yt_priority", "YT_PRIORITY", 1), default=1)
        if _read_setting(config, "yt_priority", "YT_PRIORITY", None) in ("0", 0):
            self.priority = 0

        if session is not None:
            self._session = session
        elif trader_factory is not None:
            self._session = _YuantaSparkSession(self._runtime_cfg, trader_factory=trader_factory, clock=clock)
        else:
            self._session = _get_shared_session(self._runtime_cfg)

        self._stock_name_cache: Dict[str, str] = {}
        self._name_lock = threading.RLock()

    @classmethod
    def resolve_spark_dir(cls, config: Any = None) -> Path:
        raw = str(_read_setting(config, "yt_spark_dir", "YT_SPARK_DIR", _DEFAULT_SPARK_DIR) or _DEFAULT_SPARK_DIR).strip()
        path = Path(raw)
        if not path.is_absolute():
            path = (_REPO_ROOT / path).resolve()
        return path

    @classmethod
    def has_configured_credentials(cls, config: Any = None) -> bool:
        account = str(_read_setting(config, "yt_account", "YT_ACCOUNT", "") or "").strip()
        password = str(_read_setting(config, "yt_password", "YT_PASSWORD", "") or "").strip()
        return bool(account and password)

    @classmethod
    def _build_runtime_config(cls, config: Any = None) -> _YuantaRuntimeConfig:
        account = str(_read_setting(config, "yt_account", "YT_ACCOUNT", "") or "").strip()
        password = str(_read_setting(config, "yt_password", "YT_PASSWORD", "") or "").strip()
        env_mode = str(_read_setting(config, "yt_env_mode", "YT_ENV_MODE", "PROD") or "PROD").strip().upper()
        if env_mode not in ("PROD", "UAT"):
            env_mode = "PROD"
        cert_path = str(_read_setting(config, "yt_cert_path", "YT_CERT_PATH", "") or "").strip() or None
        cert_password = str(_read_setting(config, "yt_cert_password", "YT_CERT_PASSWORD", "") or "").strip() or None
        multiplier = _to_pos_int(
            _read_setting(config, "yt_volume_unit_multiplier", "YT_VOLUME_UNIT_MULTIPLIER", 1000),
            default=1000,
        )
        return _YuantaRuntimeConfig(
            account=account,
            password=password,
            spark_dir=cls.resolve_spark_dir(config),
            env_mode=env_mode,
            cert_path=cert_path,
            cert_password=cert_password,
            volume_unit_multiplier=multiplier,
        )

    def is_available_for_request(self, capability: str = "") -> bool:
        if not (self._runtime_cfg.account and self._runtime_cfg.password):
            return False
        if self._session.in_cooldown():
            return False
        return True

    def _fetch_raw_data(self, stock_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        parsed = _parse_tw_symbol(stock_code)
        if parsed is None:
            raise DataSourceUnavailableError(f"YuantaSparkFetcher supports only .TW/.TWO symbols: {stock_code}")
        base_code, market_key = parsed

        chunks = _split_date_chunks(start_date, end_date, max_days=_MAX_KLINE_CHUNK_DAYS)
        all_rows: List[Dict[str, Any]] = []
        for chunk_start, chunk_end in chunks:
            rows = self._session.get_kline_chunk(base_code, market_key, chunk_start, chunk_end)
            all_rows.extend(rows)

        if not all_rows:
            return pd.DataFrame()
        return pd.DataFrame(all_rows)

    def _normalize_data(self, df: pd.DataFrame, stock_code: str) -> pd.DataFrame:
        if df is None or df.empty:
            return pd.DataFrame(columns=STANDARD_COLUMNS)

        work = df.copy()
        work["date"] = pd.to_datetime(work["date"], errors="coerce")
        work = work.dropna(subset=["date"])
        for col in ("open", "high", "low", "close", "volume", "amount"):
            if col in work.columns:
                work[col] = pd.to_numeric(work[col], errors="coerce")
            else:
                work[col] = float("nan")

        work = work.dropna(subset=["close"])
        work = work.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
        if work.empty:
            return pd.DataFrame(columns=STANDARD_COLUMNS)

        for col in ("open", "high", "low"):
            work[col] = work[col].fillna(work["close"])

        multiplier = float(self._runtime_cfg.volume_unit_multiplier)
        work["volume"] = work["volume"].fillna(0.0) * multiplier

        computed_amount = work["volume"] * work["close"]
        raw_amount = work["amount"].fillna(0.0)
        work["amount"] = raw_amount.where(raw_amount > 0.0, computed_amount)

        work["pct_chg"] = (work["close"].pct_change() * 100.0).fillna(0.0).round(2)
        work["date"] = work["date"].dt.strftime("%Y-%m-%d")

        return work[STANDARD_COLUMNS].copy()

    def _cache_name(self, canonical_code: str, name: str) -> None:
        clean = (name or "").strip()
        if not clean or clean.upper() == canonical_code.upper():
            return
        with self._name_lock:
            self._stock_name_cache[canonical_code] = clean

    def _get_cached_name(self, canonical_code: str) -> Optional[str]:
        with self._name_lock:
            return self._stock_name_cache.get(canonical_code)

    def get_realtime_quote(self, stock_code: str) -> Optional[UnifiedRealtimeQuote]:
        parsed = _parse_tw_symbol(stock_code)
        if parsed is None:
            return None
        base_code, market_key = parsed
        canonical_code = stock_code.strip().upper()

        try:
            snap = self._session.get_quote_snapshot(base_code, market_key)
        except Exception as exc:
            logger.warning("[YuantaSpark] Failed to fetch realtime quote for %s: %s", canonical_code, exc)
            return None

        if not snap:
            return None

        name = str(snap.get("name") or "").strip()
        if name:
            self._cache_name(canonical_code, name)

        price = _to_finite_float(snap.get("price"))
        pre_close = _to_finite_float(snap.get("pre_close"))
        open_price = _to_finite_float(snap.get("open"))
        high = _to_finite_float(snap.get("high"))
        low = _to_finite_float(snap.get("low"))
        raw_vol = _to_finite_float(snap.get("volume"))
        volume = int(round(raw_vol * self._runtime_cfg.volume_unit_multiplier)) if raw_vol is not None else None
        amount = (
            price * volume
            if (price is not None and price > 0 and volume is not None and volume > 0)
            else None
        )

        change_amount: Optional[float] = None
        change_pct: Optional[float] = None
        if price is not None and pre_close is not None and pre_close > 0:
            change_amount = round(price - pre_close, 4)
            change_pct = round((change_amount / pre_close) * 100.0, 2)

        amplitude: Optional[float] = None
        if high is not None and low is not None and pre_close is not None and pre_close > 0:
            amplitude = round(((high - low) / pre_close) * 100.0, 2)

        missing_fields = [
            field
            for field, val in (
                ("price", price),
                ("prev_close", pre_close),
                ("volume", volume),
            )
            if val is None
        ]
        return UnifiedRealtimeQuote(
            code=canonical_code,
            name=name,
            source=RealtimeSource.YUANTA_SPARK,
            market="tw",
            currency="TWD",
            data_quality="partial" if missing_fields else "ok",
            missing_fields=missing_fields or None,
            price=price,
            change_pct=change_pct,
            change_amount=change_amount,
            volume=volume,
            amount=amount,
            amplitude=amplitude,
            open_price=open_price,
            high=high,
            low=low,
            pre_close=pre_close,
            pe_ratio=None,
            pb_ratio=None,
            total_mv=None,
            circ_mv=None,
        )

    def get_stock_name(self, stock_code: str, *, allow_network: bool = True) -> Optional[str]:
        parsed = _parse_tw_symbol(stock_code)
        if parsed is None:
            return None
        canonical_code = stock_code.strip().upper()
        cached = self._get_cached_name(canonical_code)
        if cached:
            return cached
        if not allow_network:
            return None
        quote = self.get_realtime_quote(canonical_code)
        if quote is not None and quote.name:
            self._cache_name(canonical_code, quote.name)
            return quote.name
        return None
