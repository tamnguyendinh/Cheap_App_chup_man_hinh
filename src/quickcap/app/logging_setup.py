"""Structured rotating file logging for QuickCap."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path

LOG_FILENAME = "quickcap.log"
LOG_MAX_BYTES = 2_097_152
LOG_BACKUP_COUNT = 3


def get_log_dir() -> Path:
    """Return %LOCALAPPDATA%\\QuickCap\\logs (creating parent directories if needed)."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
    return base / "QuickCap" / "logs"


def configure_logging(debug: bool = False) -> Path:
    """Configure UTF-8 rotating file logging and return the active log file path."""
    log_dir = get_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / LOG_FILENAME

    root_logger = logging.getLogger("quickcap")
    level = logging.DEBUG if debug else logging.INFO
    root_logger.setLevel(level)

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    resolved_target = str(log_path.resolve())
    has_file_handler = any(
        isinstance(h, RotatingFileHandler)
        and getattr(h, "baseFilename", None) == resolved_target
        for h in root_logger.handlers
    )
    if not has_file_handler:
        file_handler = RotatingFileHandler(
            filename=str(log_path),
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

    if debug:
        has_stream = any(
            type(h) is logging.StreamHandler for h in root_logger.handlers
        )
        if not has_stream:
            stream_handler = logging.StreamHandler()
            stream_handler.setLevel(logging.DEBUG)
            stream_handler.setFormatter(formatter)
            root_logger.addHandler(stream_handler)

    return log_path
