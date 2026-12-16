"""Unit tests for pure-Python EN/VI i18n catalogs, placeholder parity, and I18nManager."""

from __future__ import annotations

import string

from PySide6.QtCore import QObject

from quickcap.i18n import (
    DEFAULT_LANGUAGE,
    EN_MESSAGES,
    LANGUAGE_LABELS,
    SUPPORTED_LANGUAGES,
    VI_MESSAGES,
    I18nManager,
    get_language,
    normalize_language,
    set_language,
    tr,
)


def _extract_placeholders(template: str) -> set[str]:
    fields: set[str] = set()
    for _literal, field_name, _format_spec, _conversion in string.Formatter().parse(template):
        if field_name is not None:
            fields.add(field_name)
    return fields


def test_catalog_key_and_placeholder_parity_100_percent() -> None:
    vi_keys = set(VI_MESSAGES.keys())
    en_keys = set(EN_MESSAGES.keys())
    assert vi_keys == en_keys
    assert len(vi_keys) >= 85

    for key in sorted(vi_keys):
        vi_val = VI_MESSAGES[key]
        en_val = EN_MESSAGES[key]
        assert isinstance(vi_val, str) and vi_val.strip() != "", f"Empty VI value for {key}"
        assert isinstance(en_val, str) and en_val.strip() != "", f"Empty EN value for {key}"
        assert _extract_placeholders(vi_val) == _extract_placeholders(en_val), (
            f"Placeholder mismatch for key '{key}'"
        )

    # Verify hotkey_edit.tooltip uses real newline character, not literal '\n'
    assert "\n" in VI_MESSAGES["hotkey_edit.tooltip"]
    assert "\\n" not in VI_MESSAGES["hotkey_edit.tooltip"]
    assert "\n" in EN_MESSAGES["hotkey_edit.tooltip"]
    assert "\\n" not in EN_MESSAGES["hotkey_edit.tooltip"]


def test_normalize_language_and_supported_constants() -> None:
    assert DEFAULT_LANGUAGE == "vi"
    assert SUPPORTED_LANGUAGES == ("vi", "en")
    assert dict(LANGUAGE_LABELS) == {"vi": "Tiếng Việt", "en": "English"}

    assert normalize_language("vi") == "vi"
    assert normalize_language("vi_VN") == "vi"
    assert normalize_language("VI-vn") == "vi"
    assert normalize_language("en") == "en"
    assert normalize_language("en-US") == "en"
    assert normalize_language("EN_gb") == "en"
    assert normalize_language("fr") == "vi"
    assert normalize_language("") == "vi"
    assert normalize_language("   ") == "vi"
    assert normalize_language(None) == "vi"
    assert normalize_language(123) == "vi"


def test_i18n_manager_pure_python_fallback_and_subscriptions() -> None:
    # Must NEVER inherit QObject (Shiboken shutdown safety + zero Qt dependency)
    assert not issubclass(I18nManager, QObject)

    mgr = I18nManager("vi")
    assert mgr.language == "vi"
    assert mgr.translate("toolbar.save") == "Lưu"
    assert mgr.translate("unknown.missing.key") == "unknown.missing.key"

    # Missing or wrong format arguments must never raise at runtime
    missing_arg_result = mgr.translate("control.hotkey_active")
    assert isinstance(missing_arg_result, str) and "{hotkey}" in missing_arg_result
    wrong_arg_result = mgr.translate("control.hotkey_active", invalid_key="X")
    assert isinstance(wrong_arg_result, str) and "{hotkey}" in wrong_arg_result

    received: list[str] = []

    def _broken_listener(_lang: str) -> None:
        raise RuntimeError("listener failure must be isolated")

    unsub_broken = mgr.subscribe(_broken_listener)
    unsub_ok = mgr.subscribe(received.append)

    # Same language is a no-op (listeners not invoked)
    assert mgr.set_language("vi-VN") == "vi"
    assert received == []

    # Switching language invokes healthy listener even if earlier listener raises
    assert mgr.set_language("en-US") == "en"
    assert mgr.language == "en"
    assert mgr.translate("toolbar.save") == "Save"
    assert received == ["en"]

    # Unsubscribe cleanly
    unsub_broken()
    unsub_ok()
    assert mgr.set_language("vi") == "vi"
    assert received == ["en"]


def test_global_tr_and_language_switch() -> None:
    assert get_language() == "vi"
    assert tr("control.btn_apply") == "Áp dụng"
    assert set_language("en") == "en"
    assert get_language() == "en"
    assert tr("control.btn_apply") == "Apply"
    assert tr("control.hotkey_active", hotkey="Ctrl+Shift+A") == "Active: Ctrl+Shift+A"
    assert tr("nonexistent.key.xyz") == "nonexistent.key.xyz"
