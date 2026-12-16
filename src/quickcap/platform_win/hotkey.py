"""Win32 global hotkey parser and manager using RegisterHotKey + WM_HOTKEY."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
from typing import Callable, NoReturn

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Qt, Signal
from PySide6.QtWidgets import QWidget

from quickcap.i18n import tr
from quickcap.platform_win.types import HotkeyRegistrationResult, HotkeySpec

logger = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

HOTKEY_CAPTURE_IDS = (1001, 1002)
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

_MODIFIER_ALIASES: dict[str, tuple[int, str]] = {
    "ctrl": (MOD_CONTROL, "Ctrl"),
    "control": (MOD_CONTROL, "Ctrl"),
    "alt": (MOD_ALT, "Alt"),
    "shift": (MOD_SHIFT, "Shift"),
    "win": (MOD_WIN, "Win"),
    "meta": (MOD_WIN, "Win"),
    "super": (MOD_WIN, "Win"),
}

_MODIFIER_CANONICAL_ORDER: tuple[tuple[int, str], ...] = (
    (MOD_CONTROL, "Ctrl"),
    (MOD_ALT, "Alt"),
    (MOD_SHIFT, "Shift"),
    (MOD_WIN, "Win"),
)

_KEY_TABLE: dict[str, tuple[int, str]] = {
    **{chr(c).lower(): (c, chr(c)) for c in range(ord("A"), ord("Z") + 1)},
    **{chr(c): (c, chr(c)) for c in range(ord("0"), ord("9") + 1)},
    **{f"f{i}": (0x6F + i, f"F{i}") for i in range(1, 13)},
    "printscreen": (0x2C, "PrintScreen"),
    "prtsc": (0x2C, "PrintScreen"),
    "print": (0x2C, "PrintScreen"),
    "snapshot": (0x2C, "PrintScreen"),
    "space": (0x20, "Space"),
    "tab": (0x09, "Tab"),
    "insert": (0x2D, "Insert"),
    "ins": (0x2D, "Insert"),
    "delete": (0x2E, "Delete"),
    "del": (0x2E, "Delete"),
    "home": (0x24, "Home"),
    "end": (0x23, "End"),
    "pageup": (0x21, "PageUp"),
    "pgup": (0x21, "PageUp"),
    "pagedown": (0x22, "PageDown"),
    "pgdn": (0x22, "PageDown"),
    "up": (0x26, "Up"),
    "down": (0x28, "Down"),
    "left": (0x25, "Left"),
    "right": (0x27, "Right"),
    "`": (0xC0, "`"),
    "backtick": (0xC0, "`"),
    "-": (0xBD, "-"),
    "=": (0xBB, "="),
    "[": (0xDB, "["),
    "]": (0xDD, "]"),
    ";": (0xBA, ";"),
    "'": (0xDE, "'"),
    ",": (0xBC, ","),
    ".": (0xBE, "."),
    "/": (0xBF, "/"),
    "\\": (0xDC, "\\"),
}

_STANDALONE_ALLOWED_VKS: frozenset[int] = frozenset({0x2C, *range(0x70, 0x7C)})

_QT_KEY_TO_NAME: dict[int, str] = {
    **{int(getattr(Qt.Key, f"Key_{chr(c)}")): chr(c) for c in range(ord("A"), ord("Z") + 1)},
    **{int(getattr(Qt.Key, f"Key_{i}")): str(i) for i in range(10)},
    **{int(getattr(Qt.Key, f"Key_F{i}")): f"F{i}" for i in range(1, 13)},
    int(Qt.Key.Key_Print): "PrintScreen",
    int(Qt.Key.Key_Space): "Space",
    int(Qt.Key.Key_Tab): "Tab",
    int(Qt.Key.Key_Insert): "Insert",
    int(Qt.Key.Key_Delete): "Delete",
    int(Qt.Key.Key_Home): "Home",
    int(Qt.Key.Key_End): "End",
    int(Qt.Key.Key_PageUp): "PageUp",
    int(Qt.Key.Key_PageDown): "PageDown",
    int(Qt.Key.Key_Up): "Up",
    int(Qt.Key.Key_Down): "Down",
    int(Qt.Key.Key_Left): "Left",
    int(Qt.Key.Key_Right): "Right",
    int(Qt.Key.Key_QuoteLeft): "`",
    int(Qt.Key.Key_Minus): "-",
    int(Qt.Key.Key_Equal): "=",
    int(Qt.Key.Key_BracketLeft): "[",
    int(Qt.Key.Key_BracketRight): "]",
    int(Qt.Key.Key_Semicolon): ";",
    int(Qt.Key.Key_Apostrophe): "'",
    int(Qt.Key.Key_Comma): ",",
    int(Qt.Key.Key_Period): ".",
    int(Qt.Key.Key_Slash): "/",
    int(Qt.Key.Key_Backslash): "\\",
}

_IGNORED_QT_KEYS: frozenset[int] = frozenset(
    {
        0,
        int(Qt.Key.Key_unknown),
        int(Qt.Key.Key_Control),
        int(Qt.Key.Key_Shift),
        int(Qt.Key.Key_Alt),
        int(Qt.Key.Key_Meta),
        int(Qt.Key.Key_AltGr),
        int(Qt.Key.Key_CapsLock),
        int(Qt.Key.Key_NumLock),
        int(Qt.Key.Key_ScrollLock),
    }
)


class _HotkeyParseError(ValueError):
    """Structured parse error carrying i18n key and format parameters."""

    def __init__(
        self,
        message: str,
        *,
        error_key: str,
        error_params: tuple[tuple[str, str], ...] = (),
    ) -> None:
        super().__init__(message)
        self.error_key = error_key
        self.error_params = error_params


def _raise_parse_error(error_key: str, **params: str) -> NoReturn:
    param_items = tuple((k, str(v)) for k, v in params.items())
    raise _HotkeyParseError(
        tr(error_key, **params),
        error_key=error_key,
        error_params=param_items,
    )


def parse_hotkey_string(hotkey_text: str) -> HotkeySpec:
    """Parse a human-readable hotkey string into Win32 RegisterHotKey fields."""
    if not isinstance(hotkey_text, str):
        _raise_parse_error("hotkey.err_must_be_string")

    stripped = hotkey_text.strip()
    if not stripped:
        _raise_parse_error("hotkey.err_empty")

    raw_tokens = [token.strip() for token in stripped.split("+")]
    if any(not token for token in raw_tokens):
        _raise_parse_error("hotkey.err_invalid_format", hotkey=hotkey_text)

    mod_flags = 0
    vk_code: int | None = None
    canonical_key: str | None = None

    for token in raw_tokens:
        lower = token.lower()
        if lower in _MODIFIER_ALIASES:
            bit, _ = _MODIFIER_ALIASES[lower]
            if mod_flags & bit:
                _raise_parse_error("hotkey.err_duplicate_modifier", hotkey=hotkey_text)
            mod_flags |= bit
        elif lower in _KEY_TABLE:
            if vk_code is not None:
                _raise_parse_error("hotkey.err_multiple_main_keys", hotkey=hotkey_text)
            vk_code, canonical_key = _KEY_TABLE[lower]
        else:
            _raise_parse_error("hotkey.err_unsupported_key", hotkey=hotkey_text, token=token)

    if vk_code is None or canonical_key is None:
        _raise_parse_error("hotkey.err_missing_main_key", hotkey=hotkey_text)

    if mod_flags == 0 and vk_code not in _STANDALONE_ALLOWED_VKS:
        _raise_parse_error("hotkey.err_modifier_required", key=canonical_key)

    display_parts = [name for bit, name in _MODIFIER_CANONICAL_ORDER if mod_flags & bit]
    display_parts.append(canonical_key)
    display_text = "+".join(display_parts)

    return HotkeySpec(
        modifiers=mod_flags | MOD_NOREPEAT,
        vk_code=vk_code,
        display_text=display_text,
    )


def format_qt_key_event(modifiers: Qt.KeyboardModifiers, key: int) -> str | None:
    """Convert a Qt keyPressEvent (modifiers, key) into canonical hotkey text, or None."""
    key_int = int(key)
    if key_int in _IGNORED_QT_KEYS:
        return None

    key_name = _QT_KEY_TO_NAME.get(key_int)
    if key_name is None:
        return None

    parts: list[str] = []
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        parts.append("Ctrl")
    if modifiers & Qt.KeyboardModifier.AltModifier:
        parts.append("Alt")
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        parts.append("Shift")
    if modifiers & Qt.KeyboardModifier.MetaModifier:
        parts.append("Win")
    parts.append(key_name)

    candidate = "+".join(parts)
    try:
        spec = parse_hotkey_string(candidate)
    except ValueError:
        return None
    return spec.display_text


class _Win32HotkeyEventFilter(QAbstractNativeEventFilter):
    """Dedicated native event filter composed into GlobalHotkeyManager.

    Strictly separated from QObject to avoid PySide6/Shiboken multiple-inheritance layout issues.
    """

    def __init__(self, manager: GlobalHotkeyManager) -> None:
        super().__init__()
        self._manager = manager

    def nativeEventFilter(self, event_type, message):  # type: ignore[override]
        if bytes(event_type) != b"windows_generic_MSG":
            return False, 0

        active_id = self._manager.active_hotkey_id
        if active_id is None:
            return False, 0

        try:
            msg = wintypes.MSG.from_address(int(message))
        except (TypeError, ValueError, OSError):
            return False, 0

        if msg.message == WM_HOTKEY and int(msg.wParam) == active_id:
            self._manager._handle_native_hotkey(active_id)
            return True, 0
        return False, 0


def _create_user32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    return user32


class GlobalHotkeyManager(QObject):
    """Manages Win32 RegisterHotKey lifecycle with atomic dual-ID hot-swap."""

    hotkey_triggered = Signal(int)

    def __init__(
        self,
        parent: QObject | None = None,
        register_fn: Callable[[int, int, int, int], tuple[bool, int]] | None = None,
        unregister_fn: Callable[[int, int], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._user32 = _create_user32() if (register_fn is None or unregister_fn is None) else None
        self._register_fn = register_fn
        self._unregister_fn = unregister_fn

        self._message_window: QWidget | None = QWidget()
        self._message_window.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self._message_window.setObjectName("QuickCapHotkeyMessageWindow")
        self._hwnd: int = int(self._message_window.winId())

        self._active_hotkey_id: int | None = None
        self._active_spec: HotkeySpec | None = None

        self._event_filter: _Win32HotkeyEventFilter | None = _Win32HotkeyEventFilter(self)
        app = QCoreApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self._event_filter)

    @property
    def active_hotkey_id(self) -> int | None:
        return self._active_hotkey_id

    @property
    def active_spec(self) -> HotkeySpec | None:
        return self._active_spec

    @property
    def hwnd(self) -> int:
        return self._hwnd

    def _handle_native_hotkey(self, hotkey_id: int) -> None:
        logger.debug("WM_HOTKEY received for id=%d", hotkey_id)
        self.hotkey_triggered.emit(hotkey_id)

    def _call_register(self, hotkey_id: int, modifiers: int, vk_code: int) -> tuple[bool, int]:
        if self._register_fn is not None:
            return self._register_fn(self._hwnd, hotkey_id, modifiers, vk_code)
        assert self._user32 is not None
        ctypes.set_last_error(0)
        ok = bool(self._user32.RegisterHotKey(self._hwnd, hotkey_id, modifiers, vk_code))
        err = 0 if ok else ctypes.get_last_error()
        return ok, err

    def _call_unregister(self, hotkey_id: int) -> bool:
        if self._unregister_fn is not None:
            return self._unregister_fn(self._hwnd, hotkey_id)
        assert self._user32 is not None
        return bool(self._user32.UnregisterHotKey(self._hwnd, hotkey_id))

    def register_capture_hotkey(self, hotkey_text: str) -> HotkeyRegistrationResult:
        """Atomically register or swap the global capture hotkey without dropping the old key on failure."""
        try:
            spec = parse_hotkey_string(hotkey_text)
        except _HotkeyParseError as exc:
            logger.warning("Invalid hotkey rejected: %s", exc)
            return HotkeyRegistrationResult(
                registered=False,
                spec=None,
                error_code=None,
                error_message=str(exc),
                error_key=exc.error_key,
                error_params=exc.error_params,
            )
        except ValueError as exc:
            logger.warning("Invalid hotkey rejected: %s", exc)
            return HotkeyRegistrationResult(
                registered=False,
                spec=None,
                error_code=None,
                error_message=str(exc),
            )

        if self._active_spec == spec and self._active_hotkey_id is not None:
            return HotkeyRegistrationResult(
                registered=True,
                spec=spec,
                error_code=None,
                error_message="",
            )

        next_id = (
            HOTKEY_CAPTURE_IDS[1]
            if self._active_hotkey_id == HOTKEY_CAPTURE_IDS[0]
            else HOTKEY_CAPTURE_IDS[0]
        )

        ok, err_code = self._call_register(next_id, spec.modifiers, spec.vk_code)
        if not ok:
            if err_code == ERROR_HOTKEY_ALREADY_REGISTERED:
                err_key = "hotkey.err_already_registered"
                err_params: tuple[tuple[str, str], ...] = (("hotkey", spec.display_text),)
                msg = tr(err_key, hotkey=spec.display_text)
            else:
                err_key = "hotkey.err_win32_register_failed"
                err_params = (("hotkey", spec.display_text), ("code", str(err_code)))
                msg = tr(err_key, hotkey=spec.display_text, code=str(err_code))
            logger.warning(
                "RegisterHotKey failed for %s (id=%d, err=%d)",
                spec.display_text,
                next_id,
                err_code,
            )
            return HotkeyRegistrationResult(
                registered=False,
                spec=spec,
                error_code=err_code,
                error_message=msg,
                error_key=err_key,
                error_params=err_params,
            )

        old_id = self._active_hotkey_id
        self._active_hotkey_id = next_id
        self._active_spec = spec

        if old_id is not None:
            unreg_ok = self._call_unregister(old_id)
            if not unreg_ok:
                logger.warning("Failed to unregister superseded hotkey id=%d", old_id)

        logger.info("Registered global hotkey '%s' on id=%d", spec.display_text, next_id)
        return HotkeyRegistrationResult(
            registered=True,
            spec=spec,
            error_code=None,
            error_message="",
        )

    def unregister_all(self) -> None:
        """Unregister active hotkey and detach native event filter cleanly."""
        if self._active_hotkey_id is not None:
            self._call_unregister(self._active_hotkey_id)
            logger.info("Unregistered global hotkey id=%d", self._active_hotkey_id)
            self._active_hotkey_id = None
            self._active_spec = None

        if self._event_filter is not None:
            app = QCoreApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self._event_filter)
            self._event_filter = None

        if self._message_window is not None:
            self._message_window.close()
            self._message_window.deleteLater()
            self._message_window = None
