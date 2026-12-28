"""Lightweight logging and size-based log rotation helpers for Colorink.

Only depends on the Python standard library so it can be imported early from
``main.py`` before Qt or the rest of the application initializes.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

MAX_LOG_BYTES = 2 * 1024 * 1024  # 2 MiB per log file
LOG_BACKUPS = 1
APP_LOG_NAME = "app.log"
STDERR_LOG_NAME = "stderr.log"
FAULTHANDLER_LOG_NAME = "faulthandler.log"

_ROOT_LOGGER_NAME = "colorink"
_configured = False
_config_lock = threading.RLock()
_file_io_lock = threading.RLock()
_throttle_lock = threading.Lock()
_throttle_last: dict[str, float] = {}


def rotate_if_oversized(
    path: str,
    max_bytes: int = MAX_LOG_BYTES,
    backups: int = LOG_BACKUPS,
) -> bool:
    """Rotate *path* if it exists and exceeds *max_bytes*.

    Returns ``True`` when a rotation happened, ``False`` otherwise. Best-effort:
    never raises on locked or unwritable files.
    """
    with _file_io_lock:
        try:
            if not path or max_bytes <= 0 or backups <= 0:
                return False
            if not os.path.exists(path):
                return False
            if os.path.getsize(path) < max_bytes:
                return False
            for i in range(backups - 1, 0, -1):
                src = f"{path}.{i}"
                dst = f"{path}.{i + 1}"
                if os.path.exists(src):
                    os.replace(src, dst)
            os.replace(path, f"{path}.1")
            return True
        except OSError:
            return False


def append_rotating_log(
    path: str,
    text: str,
    max_bytes: int = MAX_LOG_BYTES,
    backups: int = LOG_BACKUPS,
) -> None:
    """Rotate *path* if oversized, then append UTF-8 *text*."""
    with _file_io_lock:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        rotate_if_oversized(path, max_bytes=max_bytes, backups=backups)
        with open(path, "a", encoding="utf-8", errors="replace") as f:
            f.write(text)


def _resolve_log_level() -> int:
    raw = (os.environ.get("COLORINK_LOG_LEVEL") or "").strip().upper()
    if raw in ("DEBUG", "INFO", "WARNING", "WARN", "ERROR", "CRITICAL"):
        return getattr(logging, raw)
    return logging.INFO


def _resolve_app_log_path() -> str | None:
    try:
        # Never import core.config here: config imports get_logger() at module
        # load time, which previously deadlocked on _config_lock when another
        # module imported get_logger() first.
        cfg_mod = sys.modules.get("core.config")
        get_dir = getattr(cfg_mod, "get_user_data_dir", None) if cfg_mod is not None else None
        if callable(get_dir):
            return os.path.join(get_dir(), APP_LOG_NAME)
        appdata = os.getenv("APPDATA") or os.path.expanduser("~")
        path = os.path.join(appdata, "Colorink")
        os.makedirs(path, exist_ok=True)
        return os.path.join(path, APP_LOG_NAME)
    except Exception:
        return None


def configure_logging(*, force_file: bool = False) -> logging.Logger:
    """Lazily configure the ``colorink`` root logger.

    Under pytest we skip attaching a file handler unless *force_file* is set
    so tests never pollute the real ``%APPDATA%\\Colorink\\app.log``.
    """
    global _configured
    root = logging.getLogger(_ROOT_LOGGER_NAME)
    with _config_lock:
        if _configured and not force_file:
            return root
        root.setLevel(_resolve_log_level())
        only_null = bool(root.handlers) and all(
            isinstance(h, logging.NullHandler) for h in root.handlers
        )
        if not root.handlers or (force_file and only_null):
            in_pytest = "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules
            if force_file or not in_pytest:
                log_path = _resolve_app_log_path()
                if log_path:
                    try:
                        handler = RotatingFileHandler(
                            log_path,
                            maxBytes=MAX_LOG_BYTES,
                            backupCount=LOG_BACKUPS,
                            encoding="utf-8",
                            delay=True,
                        )
                        handler.setFormatter(
                            logging.Formatter(
                                "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                                datefmt="%Y-%m-%d %H:%M:%S",
                            )
                        )
                        if only_null:
                            for old in list(root.handlers):
                                root.removeHandler(old)
                        root.addHandler(handler)
                    except OSError:
                        pass
            if not root.handlers:
                root.addHandler(logging.NullHandler())
        root.propagate = False
        _configured = True
    return root


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under ``colorink.<name>``."""
    configure_logging()
    short = name.removeprefix(f"{_ROOT_LOGGER_NAME}.")
    return logging.getLogger(f"{_ROOT_LOGGER_NAME}.{short}")


def log_throttled(
    logger: logging.Logger,
    key: str,
    message: str,
    *args,
    interval: float = 60.0,
    level: int = logging.DEBUG,
    exc_info: bool = False,
) -> bool:
    """Emit a log message at most once per *interval* seconds per *key*.

    Returns ``True`` if the record was emitted. Safe for high-frequency loops
    such as Win32 hooks, foreground polling, and memory sync ticks.
    """
    if not logger.isEnabledFor(level):
        return False
    now = time.monotonic()
    with _throttle_lock:
        last = _throttle_last.get(key)
        if last is not None and (now - last) < interval:
            return False
        _throttle_last[key] = now
    logger.log(level, message, *args, exc_info=exc_info)
    return True


def reset_throttle_cache() -> None:
    """Clear the throttle state (intended for tests)."""
    with _throttle_lock:
        _throttle_last.clear()
