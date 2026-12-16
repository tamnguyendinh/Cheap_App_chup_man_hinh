"""Unit tests for QuickCap AppConfig validation, atomic save, and corrupt-file recovery."""

from __future__ import annotations

import json
from pathlib import Path

from quickcap.app.config_store import (
    CONFIG_SCHEMA_VERSION,
    DEFAULT_HOTKEY,
    AppConfig,
    ConfigStore,
)


def test_load_missing_config_returns_safe_defaults(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "config.json")
    cfg = store.load()
    assert cfg.schema_version == CONFIG_SCHEMA_VERSION
    assert cfg.hotkey == DEFAULT_HOTKEY
    assert cfg.default_image_format == "png"
    assert cfg.jpeg_quality == 95
    assert cfg.default_color_hex == "#FF3B30"
    assert cfg.default_stroke_width == 4
    assert cfg.default_font_size == 18
    assert cfg.default_highlighter_color_hex == "#FFF100"
    assert cfg.default_mosaic_block_size == 12
    assert cfg.language == "vi"
    assert cfg.auto_paste_on_share is False
    assert cfg.share_as_original_file is True
    assert cfg.start_with_windows is False
    assert cfg.start_minimized_to_tray is False
    assert cfg.auto_check_updates is True
    assert cfg.staging_retention_hours == 24


def test_save_and_reload_atomic_roundtrip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "nested" / "config.json"
    store = ConfigStore(cfg_path)
    custom = AppConfig(
        hotkey="alt+shift+s",
        last_save_dir=str(tmp_path),
        default_image_format="JPG",
        jpeg_quality=85,
        default_color_hex="#007aff",
        default_stroke_width=6,
        default_font_size=24,
        auto_paste_on_share=True,
        share_as_original_file=False,
        start_with_windows=True,
        start_minimized_to_tray=True,
        auto_check_updates=False,
        staging_retention_hours=48,
    )
    store.save(custom)

    # Ensure no leftover .tmp files exist after atomic replace
    leftovers = list(cfg_path.parent.glob("*.tmp"))
    assert leftovers == []
    assert cfg_path.exists()

    reloaded = store.load()
    assert reloaded.hotkey == "Alt+Shift+S"
    assert reloaded.last_save_dir == str(tmp_path)
    assert reloaded.default_image_format == "jpg"
    assert reloaded.jpeg_quality == 85
    assert reloaded.default_color_hex == "#007AFF"
    assert reloaded.default_stroke_width == 6
    assert reloaded.default_font_size == 24
    assert reloaded.auto_paste_on_share is True
    assert reloaded.share_as_original_file is False
    assert reloaded.start_with_windows is True
    assert reloaded.start_minimized_to_tray is True
    assert reloaded.auto_check_updates is False
    assert reloaded.staging_retention_hours == 48


def test_corrupt_json_creates_bak_and_recovers_defaults(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("{not valid json!!!", encoding="utf-8")

    store = ConfigStore(cfg_path)
    cfg = store.load()

    assert cfg.hotkey == DEFAULT_HOTKEY
    assert cfg.auto_paste_on_share is False

    backups = list(tmp_path.glob("config.json.corrupt_*.bak"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not valid json!!!"

    # Recovered file on disk must now be valid JSON
    parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert parsed["hotkey"] == DEFAULT_HOTKEY


def test_non_object_json_root_triggers_recovery(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("[1, 2, 3]", encoding="utf-8")

    store = ConfigStore(cfg_path)
    cfg = store.load()
    assert cfg.hotkey == DEFAULT_HOTKEY
    assert len(list(tmp_path.glob("config.json.corrupt_*.bak"))) == 1


def test_validate_and_normalize_enforces_all_bounds() -> None:
    cfg = ConfigStore.validate_and_normalize(
        {
            "schema_version": 0,
            "hotkey": "A",  # invalid without modifier
            "last_save_dir": "   ",
            "default_image_format": "bmp",
            "jpeg_quality": 10,
            "default_color_hex": "red",
            "default_stroke_width": 99,
            "default_font_size": 4,
            "auto_paste_on_share": "true",  # non-bool must fall back to False
            "share_as_original_file": "false",  # non-bool must fall back to default True
            "start_with_windows": 1,
            "start_minimized_to_tray": None,
            "auto_check_updates": "false",  # non-bool must fall back to default True
            "staging_retention_hours": 500,
        }
    )
    assert cfg.schema_version == CONFIG_SCHEMA_VERSION
    assert cfg.hotkey == DEFAULT_HOTKEY
    assert bool(cfg.last_save_dir)
    assert cfg.default_image_format == "png"
    assert cfg.jpeg_quality == 60
    assert cfg.default_color_hex == "#FF3B30"
    assert cfg.default_stroke_width == 20
    assert cfg.default_font_size == 10
    assert cfg.auto_paste_on_share is False
    assert cfg.share_as_original_file is True
    assert cfg.start_with_windows is False
    assert cfg.start_minimized_to_tray is False
    assert cfg.auto_check_updates is True
    assert cfg.staging_retention_hours == 168


def test_new_fields_roundtrip_clamp_normalize_and_v1_backward_compat(tmp_path: Path) -> None:
    # 1. Roundtrip for highlighter color, mosaic block size, and language
    cfg_path = tmp_path / "config.json"
    store = ConfigStore(cfg_path)
    store.save(
        AppConfig(
            default_highlighter_color_hex="#9bff6a",
            default_mosaic_block_size=18,
            language="EN-us",
        )
    )
    reloaded = store.load()
    assert reloaded.default_highlighter_color_hex == "#9BFF6A"
    assert reloaded.default_mosaic_block_size == 18
    assert reloaded.language == "en"

    # 2. Clamp / normalize invalid values safely
    clamped_high = ConfigStore.validate_and_normalize(
        {
            "default_highlighter_color_hex": "not-a-color",
            "default_mosaic_block_size": 999,
            "language": "jp",
        }
    )
    assert clamped_high.default_highlighter_color_hex == "#FFF100"
    assert clamped_high.default_mosaic_block_size == 48
    assert clamped_high.language == "vi"

    clamped_bool = ConfigStore.validate_and_normalize(
        {
            "default_mosaic_block_size": True,
            "language": "EN-us",
        }
    )
    assert clamped_bool.default_mosaic_block_size == 12
    assert clamped_bool.language == "en"

    clamped_low = ConfigStore.validate_and_normalize(
        {
            "default_mosaic_block_size": 1,
            "language": None,
        }
    )
    assert clamped_low.default_mosaic_block_size == 4
    assert clamped_low.language == "vi"

    # 3. Backward-compatibility with legacy v0.1.2 schema v1 JSON missing the 3 new keys (0 .bak files)
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    legacy_path = legacy_dir / "config.json"
    legacy_payload = {
        "schema_version": 1,
        "hotkey": "Ctrl+Shift+Q",
        "last_save_dir": str(legacy_dir),
        "default_image_format": "png",
        "jpeg_quality": 92,
        "default_color_hex": "#007AFF",
        "default_stroke_width": 6,
        "default_font_size": 24,
        "auto_paste_on_share": True,
        "start_with_windows": False,
        "start_minimized_to_tray": False,
        "staging_retention_hours": 24,
    }
    legacy_path.write_text(json.dumps(legacy_payload), encoding="utf-8")

    legacy_store = ConfigStore(legacy_path)
    loaded_legacy = legacy_store.load()
    assert loaded_legacy.schema_version == CONFIG_SCHEMA_VERSION
    assert loaded_legacy.hotkey == "Ctrl+Shift+Q"
    assert loaded_legacy.jpeg_quality == 92
    assert loaded_legacy.share_as_original_file is True
    assert loaded_legacy.default_color_hex == "#007AFF"
    assert loaded_legacy.default_highlighter_color_hex == "#FFF100"
    assert loaded_legacy.default_mosaic_block_size == 12
    assert loaded_legacy.language == "vi"
    assert loaded_legacy.auto_check_updates is True
    assert list(legacy_dir.glob("*.bak")) == []
