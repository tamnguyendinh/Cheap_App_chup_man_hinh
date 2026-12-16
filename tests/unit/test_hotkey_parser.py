"""Unit tests for Win32 global hotkey parser, Qt key formatter, and dual-ID hot-swap manager."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QFocusEvent, QKeyEvent
from PySide6.QtWidgets import QApplication

from quickcap.app.bootstrap import resolve_tray_hotkey_state
from quickcap.i18n import set_language
from quickcap.platform_win.hotkey import (
    ERROR_HOTKEY_ALREADY_REGISTERED,
    HOTKEY_CAPTURE_IDS,
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    MOD_WIN,
    GlobalHotkeyManager,
    _Win32HotkeyEventFilter,
    format_qt_key_event,
    parse_hotkey_string,
)
from quickcap.platform_win.types import HotkeyRegistrationResult
from quickcap.ui.hotkey_edit import HotkeySequenceEdit
from quickcap.ui.tray_controller import TrayController


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_parse_standard_and_standalone_hotkeys() -> None:
    spec = parse_hotkey_string("shift + ctrl + a")
    assert spec.display_text == "Ctrl+Shift+A"
    assert spec.vk_code == 0x41
    assert spec.modifiers == (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT)

    win_spec = parse_hotkey_string("Win+Alt+5")
    assert win_spec.display_text == "Alt+Win+5"
    assert win_spec.vk_code == 0x35
    assert win_spec.modifiers == (MOD_ALT | MOD_WIN | MOD_NOREPEAT)

    prtsc = parse_hotkey_string("PrintScreen")
    assert prtsc.display_text == "PrintScreen"
    assert prtsc.vk_code == 0x2C
    assert prtsc.modifiers == MOD_NOREPEAT

    f9 = parse_hotkey_string("f9")
    assert f9.display_text == "F9"
    assert f9.vk_code == 0x78
    assert f9.modifiers == MOD_NOREPEAT


@pytest.mark.parametrize(
    "bad_input",
    [
        "",
        "   ",
        "A",
        "Ctrl+",
        "+A",
        "Ctrl+Ctrl+A",
        "Ctrl+A+B",
        "Ctrl+Shift",
        "Ctrl+UnknownKey",
        "Space",
    ],
)
def test_parse_hotkey_rejects_invalid_strings(bad_input: str) -> None:
    with pytest.raises(ValueError):
        parse_hotkey_string(bad_input)


def test_format_qt_key_event_handles_modifiers_and_keys() -> None:
    assert format_qt_key_event(Qt.KeyboardModifier.ControlModifier, Qt.Key.Key_Control) is None
    assert format_qt_key_event(Qt.KeyboardModifier.NoModifier, Qt.Key.Key_A) is None
    assert (
        format_qt_key_event(
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
            Qt.Key.Key_A,
        )
        == "Ctrl+Shift+A"
    )
    assert format_qt_key_event(Qt.KeyboardModifier.NoModifier, Qt.Key.Key_Print) == "PrintScreen"
    assert format_qt_key_event(Qt.KeyboardModifier.AltModifier, Qt.Key.Key_F4) == "Alt+F4"


def test_event_filter_uses_composition_not_qobject_multiple_inheritance() -> None:
    assert not issubclass(_Win32HotkeyEventFilter, QObject)


def test_global_hotkey_manager_atomic_dual_id_swap_and_conflict_preservation() -> None:
    _ensure_qapp()
    calls: list[tuple[str, int, int, int]] = []
    fail_next_vk: set[int] = set()

    def fake_register(hwnd: int, hotkey_id: int, modifiers: int, vk: int) -> tuple[bool, int]:
        calls.append(("reg", hotkey_id, modifiers, vk))
        if vk in fail_next_vk:
            return False, ERROR_HOTKEY_ALREADY_REGISTERED
        return True, 0

    def fake_unregister(hwnd: int, hotkey_id: int) -> bool:
        calls.append(("unreg", hotkey_id, 0, 0))
        return True

    mgr = GlobalHotkeyManager(register_fn=fake_register, unregister_fn=fake_unregister)
    try:
        # 1. Initial registration uses first ID
        r1 = mgr.register_capture_hotkey("Ctrl+Shift+A")
        assert r1.registered is True
        assert r1.spec is not None and r1.spec.display_text == "Ctrl+Shift+A"
        assert mgr.active_hotkey_id == HOTKEY_CAPTURE_IDS[0]

        # 2. Re-registering same hotkey is a no-op
        calls.clear()
        r_same = mgr.register_capture_hotkey("shift+ctrl+a")
        assert r_same.registered is True
        assert calls == []

        # 3. Invalid syntax fails without unregistering old hotkey
        r_bad = mgr.register_capture_hotkey("InvalidKey")
        assert r_bad.registered is False
        assert r_bad.spec is None
        assert mgr.active_hotkey_id == HOTKEY_CAPTURE_IDS[0]
        assert calls == []

        # 4. OS conflict on new hotkey keeps old hotkey intact (no unregister called)
        fail_next_vk.add(ord("S"))
        r_conflict = mgr.register_capture_hotkey("Ctrl+Shift+S")
        assert r_conflict.registered is False
        assert r_conflict.error_code == ERROR_HOTKEY_ALREADY_REGISTERED
        assert r_conflict.spec is not None and r_conflict.spec.display_text == "Ctrl+Shift+S"
        assert mgr.active_hotkey_id == HOTKEY_CAPTURE_IDS[0]
        assert mgr.active_spec is not None and mgr.active_spec.display_text == "Ctrl+Shift+A"
        assert [c[0] for c in calls] == ["reg"]
        assert calls[0][1] == HOTKEY_CAPTURE_IDS[1]

        # 5. Successful swap registers standby ID FIRST, then unregisters old ID
        fail_next_vk.clear()
        calls.clear()
        r_swap = mgr.register_capture_hotkey("Alt+Shift+Q")
        assert r_swap.registered is True
        assert mgr.active_hotkey_id == HOTKEY_CAPTURE_IDS[1]
        assert mgr.active_spec is not None and mgr.active_spec.display_text == "Alt+Shift+Q"
        assert calls == [
            ("reg", HOTKEY_CAPTURE_IDS[1], MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, ord("Q")),
            ("unreg", HOTKEY_CAPTURE_IDS[0], 0, 0),
        ]
    finally:
        mgr.unregister_all()
        assert mgr.active_hotkey_id is None


def test_resolve_tray_hotkey_state_covers_success_swap_failure_and_startup_conflict() -> None:
    _ensure_qapp()
    spec_old = parse_hotkey_string("Ctrl+Shift+Q")
    spec_new = parse_hotkey_string("Ctrl+Shift+K")

    # 1. Registration succeeded -> tray shows new hotkey as registered
    res_ok = HotkeyRegistrationResult(
        registered=True,
        spec=spec_new,
        error_code=None,
        error_message="",
    )
    assert resolve_tray_hotkey_state(res_ok, spec_new, "Ctrl+Shift+K") == ("Ctrl+Shift+K", True)

    # 2. Swap conflict while old hotkey remains active -> tray keeps old hotkey registered=True
    res_swap_fail = HotkeyRegistrationResult(
        registered=False,
        spec=spec_new,
        error_code=ERROR_HOTKEY_ALREADY_REGISTERED,
        error_message="Phím tắt đang bị ứng dụng khác sử dụng.",
    )
    tray_text, tray_reg = resolve_tray_hotkey_state(res_swap_fail, spec_old, "Ctrl+Shift+K")
    assert (tray_text, tray_reg) == ("Ctrl+Shift+Q", True)

    tray = TrayController("Ctrl+Shift+Q")
    tray.update_hotkey_display(tray_text, registered=tray_reg)
    assert "Phím tắt: Ctrl+Shift+Q" in tray._tray.toolTip()
    assert "xung đột" not in tray._tray.toolTip().lower()

    # 3. Startup conflict (no active hotkey) -> tray reports failed hotkey with registered=False
    res_startup_fail = HotkeyRegistrationResult(
        registered=False,
        spec=spec_old,
        error_code=ERROR_HOTKEY_ALREADY_REGISTERED,
        error_message="Phím tắt đang bị ứng dụng khác sử dụng.",
    )
    assert resolve_tray_hotkey_state(res_startup_fail, None, "Ctrl+Shift+A") == ("Ctrl+Shift+Q", False)

    res_parse_fail = HotkeyRegistrationResult(
        registered=False,
        spec=None,
        error_code=-1,
        error_message="Cú pháp không hợp lệ.",
    )
    assert resolve_tray_hotkey_state(res_parse_fail, None, "Ctrl+Shift+A") == ("Ctrl+Shift+A", False)


def test_hotkey_sequence_edit_tooltip_and_occupied_hint_signal() -> None:
    _ensure_qapp()
    edit = HotkeySequenceEdit("Ctrl+Shift+A")
    assert "chiếm giữ" in edit.toolTip()

    changed: list[str] = []
    hints: list[str] = []
    edit.hotkey_changed.connect(changed.append)
    edit.occupied_hotkey_hint_requested.connect(hints.append)

    # 1. Modifier-only sequence (simulating OS RegisterHotKey swallowing the main key) emits hint
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier),
    )
    QApplication.sendEvent(
        edit,
        QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_Shift,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        ),
    )
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyRelease, Qt.Key.Key_Shift, Qt.KeyboardModifier.ControlModifier),
    )
    assert hints == []
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyRelease, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier),
    )
    assert len(hints) == 1
    assert "chiếm giữ" in hints[0]
    assert changed == []

    # 2. Valid combination captures hotkey and does NOT emit occupied hint on modifier release
    hints.clear()
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier),
    )
    QApplication.sendEvent(
        edit,
        QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_K,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        ),
    )
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyRelease, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier),
    )
    assert changed == ["Ctrl+Shift+K"]
    assert hints == []

    # 3. Pressing Escape cancels without emitting occupied hint
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier),
    )
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier),
    )
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyRelease, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier),
    )
    assert hints == []

    # 4. Losing focus resets modifier state cleanly
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier),
    )
    QApplication.sendEvent(edit, QFocusEvent(QFocusEvent.Type.FocusOut))
    QApplication.sendEvent(
        edit,
        QKeyEvent(QKeyEvent.Type.KeyRelease, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier),
    )
    assert hints == []


def test_hotkey_errors_and_tray_retranslate_in_english() -> None:
    _ensure_qapp()
    set_language("en")

    with pytest.raises(ValueError, match="Hotkey cannot be empty."):
        parse_hotkey_string("")

    with pytest.raises(ValueError, match="requires at least one modifier key"):
        parse_hotkey_string("A")

    def fake_register(_hwnd: int, _hid: int, _mods: int, _vk: int) -> tuple[bool, int]:
        return False, ERROR_HOTKEY_ALREADY_REGISTERED

    mgr = GlobalHotkeyManager(register_fn=fake_register, unregister_fn=lambda _h, _i: True)
    try:
        res_conflict = mgr.register_capture_hotkey("Ctrl+Shift+S")
        assert res_conflict.registered is False
        assert res_conflict.error_key == "hotkey.err_already_registered"
        assert res_conflict.error_params == (("hotkey", "Ctrl+Shift+S"),)
        assert "already in use by another app" in res_conflict.error_message

        res_bad = mgr.register_capture_hotkey("Ctrl+UnknownKey")
        assert res_bad.registered is False
        assert res_bad.error_key == "hotkey.err_unsupported_key"
        assert "Unsupported key" in res_bad.error_message
    finally:
        mgr.unregister_all()

    # TrayController starts in VI, keeps minimal 4 actions + 1 separator (including Update), hot-switches to EN
    set_language("vi")
    tray = TrayController("Ctrl+Shift+Q")
    actions = tray._menu.actions()
    assert len(actions) == 5
    assert sum(1 for a in actions if a.isSeparator()) == 1
    assert tray._act_capture.text() == "Chụp màn hình (Ctrl+Shift+Q)"
    assert tray._act_open.text() == "Mở bảng điều khiển"
    assert tray._act_update.text() == "Kiểm tra cập nhật"
    assert tray._act_quit.text() == "Thoát"
    assert tray._tray.toolTip() == "QuickCap — Phím tắt: Ctrl+Shift+Q"

    set_language("en")
    tray.retranslate_ui()
    assert tray._act_capture.text() == "Capture Screen (Ctrl+Shift+Q)"
    assert tray._act_open.text() == "Open Control Panel"
    assert tray._act_update.text() == "Check for Updates"
    assert tray._act_quit.text() == "Exit"
    assert tray._tray.toolTip() == "QuickCap — Hotkey: Ctrl+Shift+Q"

    tray.update_hotkey_display("Ctrl+Shift+K", registered=False)
    assert "Warning: hotkey 'Ctrl+Shift+K' has a conflict" in tray._tray.toolTip()
