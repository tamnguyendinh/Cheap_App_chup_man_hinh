"""Persistent JSON configuration with atomic writes and corrupt-file recovery."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
from typing import Any

from quickcap.annotations.models import (
    DEFAULT_HIGHLIGHTER_COLOR_HEX,
    DEFAULT_MOSAIC_BLOCK_SIZE,
    MOSAIC_BLOCK_SIZE_MAX,
    MOSAIC_BLOCK_SIZE_MIN,
)
from quickcap.i18n import DEFAULT_LANGUAGE, normalize_language
from quickcap.platform_win.hotkey import parse_hotkey_string

logger = logging.getLogger(__name__)

DEFAULT_HOTKEY = "Ctrl+Shift+A"
CONFIG_SCHEMA_VERSION = 1

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _default_pictures_dir() -> str:
    return str(Path.home() / "Pictures")


def get_default_config_path() -> Path:
    app_data = os.environ.get("APPDATA")
    base = Path(app_data) if app_data else (Path.home() / "AppData" / "Roaming")
    return base / "QuickCap" / "config.json"


@dataclass
class AppConfig:
    schema_version: int = CONFIG_SCHEMA_VERSION
    hotkey: str = DEFAULT_HOTKEY
    last_save_dir: str = field(default_factory=_default_pictures_dir)
    default_image_format: str = "png"
    jpeg_quality: int = 95
    default_color_hex: str = "#FF3B30"
    default_stroke_width: int = 4
    default_font_size: int = 18
    default_highlighter_color_hex: str = DEFAULT_HIGHLIGHTER_COLOR_HEX
    default_mosaic_block_size: int = DEFAULT_MOSAIC_BLOCK_SIZE
    language: str = DEFAULT_LANGUAGE
    auto_paste_on_share: bool = False
    share_as_original_file: bool = True
    start_with_windows: bool = False
    start_minimized_to_tray: bool = False
    auto_check_updates: bool = True
    staging_retention_hours: int = 24


def _coerce_int(value: Any, default: int, min_val: int, max_val: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    if num < min_val or num > max_val:
        return max(min_val, min(num, max_val))
    return num


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return default


class ConfigStore:
    """Loads and saves AppConfig atomically at %APPDATA%\\QuickCap\\config.json."""

    def __init__(self, config_path: Path | None = None) -> None:
        self._config_path = config_path if config_path is not None else get_default_config_path()

    @property
    def config_path(self) -> Path:
        return self._config_path

    @staticmethod
    def validate_and_normalize(raw: dict[str, Any]) -> AppConfig:
        """Validate and normalize untrusted JSON payload into a safe AppConfig."""
        defaults = AppConfig()
        if not isinstance(raw, dict):
            return defaults

        raw_schema = raw.get("schema_version", CONFIG_SCHEMA_VERSION)
        if isinstance(raw_schema, bool):
            schema_version = CONFIG_SCHEMA_VERSION
        else:
            try:
                parsed_schema = int(raw_schema)
                schema_version = parsed_schema if parsed_schema >= 1 else CONFIG_SCHEMA_VERSION
            except (TypeError, ValueError):
                schema_version = CONFIG_SCHEMA_VERSION

        raw_hotkey = raw.get("hotkey", defaults.hotkey)
        hotkey = DEFAULT_HOTKEY
        if isinstance(raw_hotkey, str):
            try:
                hotkey = parse_hotkey_string(raw_hotkey).display_text
            except ValueError:
                hotkey = DEFAULT_HOTKEY

        raw_save_dir = raw.get("last_save_dir", defaults.last_save_dir)
        last_save_dir = (
            raw_save_dir.strip()
            if isinstance(raw_save_dir, str) and raw_save_dir.strip()
            else defaults.last_save_dir
        )

        raw_fmt = raw.get("default_image_format", defaults.default_image_format)
        default_image_format = (
            raw_fmt.strip().lower()
            if isinstance(raw_fmt, str) and raw_fmt.strip().lower() in ("png", "jpg")
            else defaults.default_image_format
        )

        jpeg_quality = _coerce_int(raw.get("jpeg_quality"), defaults.jpeg_quality, 60, 100)

        raw_color = raw.get("default_color_hex", defaults.default_color_hex)
        default_color_hex = (
            raw_color.upper()
            if isinstance(raw_color, str) and _HEX_COLOR_RE.match(raw_color)
            else defaults.default_color_hex
        )

        default_stroke_width = _coerce_int(
            raw.get("default_stroke_width"), defaults.default_stroke_width, 1, 20
        )
        default_font_size = _coerce_int(
            raw.get("default_font_size"), defaults.default_font_size, 10, 72
        )

        raw_hl_color = raw.get(
            "default_highlighter_color_hex", defaults.default_highlighter_color_hex
        )
        default_highlighter_color_hex = (
            raw_hl_color.upper()
            if isinstance(raw_hl_color, str) and _HEX_COLOR_RE.match(raw_hl_color)
            else defaults.default_highlighter_color_hex
        )

        default_mosaic_block_size = _coerce_int(
            raw.get("default_mosaic_block_size"),
            defaults.default_mosaic_block_size,
            MOSAIC_BLOCK_SIZE_MIN,
            MOSAIC_BLOCK_SIZE_MAX,
        )

        language = normalize_language(raw.get("language", defaults.language))

        auto_paste_on_share = _coerce_bool(
            raw.get("auto_paste_on_share"), defaults.auto_paste_on_share
        )
        share_as_original_file = _coerce_bool(
            raw.get("share_as_original_file"), defaults.share_as_original_file
        )
        start_with_windows = _coerce_bool(
            raw.get("start_with_windows"), defaults.start_with_windows
        )
        start_minimized_to_tray = _coerce_bool(
            raw.get("start_minimized_to_tray"), defaults.start_minimized_to_tray
        )
        auto_check_updates = _coerce_bool(
            raw.get("auto_check_updates"), defaults.auto_check_updates
        )
        staging_retention_hours = _coerce_int(
            raw.get("staging_retention_hours"), defaults.staging_retention_hours, 1, 168
        )

        return AppConfig(
            schema_version=schema_version,
            hotkey=hotkey,
            last_save_dir=last_save_dir,
            default_image_format=default_image_format,
            jpeg_quality=jpeg_quality,
            default_color_hex=default_color_hex,
            default_stroke_width=default_stroke_width,
            default_font_size=default_font_size,
            default_highlighter_color_hex=default_highlighter_color_hex,
            default_mosaic_block_size=default_mosaic_block_size,
            language=language,
            auto_paste_on_share=auto_paste_on_share,
            share_as_original_file=share_as_original_file,
            start_with_windows=start_with_windows,
            start_minimized_to_tray=start_minimized_to_tray,
            auto_check_updates=auto_check_updates,
            staging_retention_hours=staging_retention_hours,
        )

    def _backup_corrupt_file(self) -> Path | None:
        if not self._config_path.exists():
            return None
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup_path = self._config_path.with_name(
            f"{self._config_path.name}.corrupt_{timestamp}.bak"
        )
        try:
            os.replace(self._config_path, backup_path)
            logger.warning("Backed up corrupt config to %s", backup_path)
            return backup_path
        except OSError as exc:
            logger.error("Failed to back up corrupt config %s: %s", self._config_path, exc)
            return None

    def load(self) -> AppConfig:
        """Load AppConfig from disk; back up corrupt JSON and return defaults on error."""
        if not self._config_path.exists():
            return AppConfig()

        try:
            raw_text = self._config_path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise ValueError("Config root JSON value must be an object.")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Corrupt config at %s (%s); restoring defaults.", self._config_path, exc)
            self._backup_corrupt_file()
            defaults = AppConfig()
            try:
                self.save(defaults)
            except OSError as save_exc:
                logger.error("Could not write recovered default config: %s", save_exc)
            return defaults

        return self.validate_and_normalize(parsed)

    def save(self, config: AppConfig) -> None:
        """Atomically persist AppConfig via .<pid>.tmp + fsync + os.replace."""
        normalized = self.validate_and_normalize(asdict(config))
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._config_path.with_name(f"{self._config_path.name}.{os.getpid()}.tmp")
        payload = json.dumps(asdict(normalized), indent=2, ensure_ascii=False) + "\n"
        try:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self._config_path)
        except OSError:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise
