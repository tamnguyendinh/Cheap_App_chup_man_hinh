"""Safe readonly QLineEdit for capturing global hotkey combinations."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFocusEvent, QKeyEvent
from PySide6.QtWidgets import QLineEdit, QWidget

from quickcap.i18n import tr
from quickcap.platform_win.hotkey import format_qt_key_event, parse_hotkey_string

_MODIFIER_KEY_TO_FLAG: dict[Qt.Key, Qt.KeyboardModifier] = {
    Qt.Key.Key_Control: Qt.KeyboardModifier.ControlModifier,
    Qt.Key.Key_Shift: Qt.KeyboardModifier.ShiftModifier,
    Qt.Key.Key_Alt: Qt.KeyboardModifier.AltModifier,
    Qt.Key.Key_Meta: Qt.KeyboardModifier.MetaModifier,
    Qt.Key.Key_AltGr: Qt.KeyboardModifier.GroupSwitchModifier,
}
_MODIFIER_KEYS = frozenset(_MODIFIER_KEY_TO_FLAG.keys())

DEFAULT_HOTKEY_EDIT_TOOLTIP = (
    "Bấm vào ô này rồi nhấn tổ hợp phím mới (vd: Ctrl+Shift+A hoặc PrintScreen).\n"
    "Nếu tổ hợp phím không hiện khi nhấn, phím đó đang được ứng dụng khác chiếm giữ "
    "trên Windows — hãy thử tổ hợp khác."
)

OCCUPIED_HOTKEY_HINT_MESSAGE = (
    "Tổ hợp phím không được chuyển vào ô nhập — có thể đang bị ứng dụng khác chiếm giữ "
    "trên Windows. Hãy chọn tổ hợp khác."
)


class HotkeySequenceEdit(QLineEdit):
    """Captures valid modifier+key combinations (or PrintScreen/F1-F12) for RegisterHotKey."""

    hotkey_changed = Signal(str)
    occupied_hotkey_hint_requested = Signal(str)

    def __init__(self, initial_hotkey: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._saw_modifier_only = False
        self._captured_combo_since_mod = False
        self.setReadOnly(True)
        self.retranslate_ui()
        if initial_hotkey:
            self.set_hotkey_text(initial_hotkey)

    def retranslate_ui(self) -> None:
        self.setPlaceholderText(tr("hotkey_edit.placeholder"))
        self.setToolTip(tr("hotkey_edit.tooltip"))

    def set_hotkey_text(self, hotkey_text: str) -> None:
        try:
            normalized = parse_hotkey_string(hotkey_text).display_text
        except ValueError:
            normalized = hotkey_text
        self.setText(normalized)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._saw_modifier_only = False
            self._captured_combo_since_mod = False
            self.clearFocus()
            event.accept()
            return

        if key in _MODIFIER_KEYS:
            if not self._captured_combo_since_mod:
                self._saw_modifier_only = True
            event.accept()
            return

        formatted = format_qt_key_event(event.modifiers(), key)
        if formatted is not None:
            self._captured_combo_since_mod = True
            self._saw_modifier_only = False
            self.setText(formatted)
            self.hotkey_changed.emit(formatted)
        event.accept()

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        released_flag = _MODIFIER_KEY_TO_FLAG.get(
            Qt.Key(event.key()), Qt.KeyboardModifier.NoModifier
        )
        remaining_mods = Qt.KeyboardModifier(event.modifiers().value & ~released_flag.value)
        if remaining_mods == Qt.KeyboardModifier.NoModifier:
            if self._saw_modifier_only and not self._captured_combo_since_mod:
                self.occupied_hotkey_hint_requested.emit(tr("hotkey_edit.occupied_hint"))
            self._saw_modifier_only = False
            self._captured_combo_since_mod = False
        event.accept()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        self._saw_modifier_only = False
        self._captured_combo_since_mod = False
        super().focusOutEvent(event)
