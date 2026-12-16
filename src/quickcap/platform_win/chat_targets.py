"""Running PC chat window discovery, window activation, and safe Ctrl+V-only paste."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import time

import psutil

from quickcap.platform_win.types import ChatAppSignature, ChatTarget

logger = logging.getLogger(__name__)

SW_RESTORE = 9
SW_SHOW = 5
ASFW_ANY = 0xFFFFFFFF
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56

KNOWN_CHAT_APPS: tuple[ChatAppSignature, ...] = (
    ChatAppSignature(app_key="zalo", display_name="Zalo", process_names=("zalo.exe",)),
    ChatAppSignature(app_key="telegram", display_name="Telegram", process_names=("telegram.exe",)),
    ChatAppSignature(
        app_key="discord",
        display_name="Discord",
        process_names=("discord.exe", "discordptb.exe", "discordcanary.exe"),
    ),
    ChatAppSignature(
        app_key="teams",
        display_name="Microsoft Teams",
        process_names=("ms-teams.exe", "teams.exe"),
    ),
    ChatAppSignature(app_key="whatsapp", display_name="WhatsApp", process_names=("whatsapp.exe",)),
    ChatAppSignature(app_key="slack", display_name="Slack", process_names=("slack.exe",)),
    ChatAppSignature(app_key="viber", display_name="Viber", process_names=("viber.exe",)),
    ChatAppSignature(
        app_key="messenger_app",
        display_name="Messenger",
        process_names=("messenger.exe",),
    ),
    ChatAppSignature(
        app_key="browser_chat",
        display_name="Trình duyệt Chat",
        process_names=("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "coccoc.exe"),
        title_keywords=("messenger", "zalo", "telegram", "whatsapp", "discord", "teams", "slack"),
    ),
)

_BROWSER_LABELS: dict[str, str] = {
    "chrome.exe": "Chrome",
    "msedge.exe": "Edge",
    "brave.exe": "Brave",
    "firefox.exe": "Firefox",
    "coccoc.exe": "Cốc Cốc",
}

_KEYWORD_LABELS: dict[str, str] = {
    "messenger": "Messenger",
    "zalo": "Zalo Web",
    "telegram": "Telegram Web",
    "whatsapp": "WhatsApp Web",
    "discord": "Discord Web",
    "teams": "Teams Web",
    "slack": "Slack Web",
}

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("_union",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_union", _INPUT_UNION),
    ]


def _create_win32_window_apis():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.SetFocus.argtypes = [wintypes.HWND]
    user32.SetFocus.restype = wintypes.HWND
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT

    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    return user32, kernel32


def match_window_to_chat_app(process_name: str, window_title: str) -> tuple[str, str] | None:
    """Match a process executable name and window title to a known PC chat application."""
    proc_lower = process_name.strip().lower()
    title_clean = window_title.strip()
    if not proc_lower or not title_clean:
        return None
    title_lower = title_clean.lower()

    for sig in KNOWN_CHAT_APPS:
        if proc_lower not in sig.process_names:
            continue
        if not sig.title_keywords:
            return (sig.app_key, sig.display_name)
        for keyword in sig.title_keywords:
            if keyword in title_lower:
                browser_label = _BROWSER_LABELS.get(proc_lower, proc_lower)
                service_label = _KEYWORD_LABELS.get(keyword, keyword.title())
                return (sig.app_key, f"{service_label} ({browser_label})")
        return None
    return None


def discover_running_chat_targets(exclude_pid: int) -> list[ChatTarget]:
    """Scan open Windows desktop windows for active or minimized chat applications."""
    user32, _ = _create_win32_window_apis()
    seen_hwnds: set[int] = set()
    targets: list[ChatTarget] = []
    pid_name_cache: dict[int, str | None] = {}

    def _get_process_name(pid: int) -> str | None:
        if pid in pid_name_cache:
            return pid_name_cache[pid]
        try:
            name = psutil.Process(pid).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            name = None
        pid_name_cache[pid] = name
        return name

    def _enum_callback(hwnd_val: int, _lparam: int) -> int:
        hwnd = int(hwnd_val)
        if hwnd in seen_hwnds:
            return 1
        if not user32.IsWindowVisible(hwnd):
            return 1

        title_len = user32.GetWindowTextLengthW(hwnd)
        if title_len <= 0:
            return 1

        pid_dword = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_dword))
        pid = int(pid_dword.value)
        if pid <= 0 or pid == exclude_pid:
            return 1

        is_minimized = bool(user32.IsIconic(hwnd))
        # Only enforce positive GetWindowRect dimensions for non-minimized windows so
        # taskbar-minimized chat windows remain discoverable and restorable via SW_RESTORE.
        if not is_minimized:
            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return 1
            if (rect.right - rect.left) <= 0 or (rect.bottom - rect.top) <= 0:
                return 1

        buf = ctypes.create_unicode_buffer(title_len + 1)
        user32.GetWindowTextW(hwnd, buf, title_len + 1)
        title = buf.value.strip()
        if not title:
            return 1

        proc_name = _get_process_name(pid)
        if not proc_name:
            return 1

        matched = match_window_to_chat_app(proc_name, title)
        if matched is None:
            return 1

        app_key, display_name = matched
        seen_hwnds.add(hwnd)
        targets.append(
            ChatTarget(
                hwnd=hwnd,
                pid=pid,
                process_name=proc_name,
                app_key=app_key,
                display_name=display_name,
                window_title=title,
                is_minimized=is_minimized,
            )
        )
        return 1

    enum_proc = _WNDENUMPROC(_enum_callback)
    user32.EnumWindows(enum_proc, 0)

    targets.sort(
        key=lambda t: (
            1 if t.app_key == "browser_chat" else 0,
            t.display_name.lower(),
            t.window_title.lower(),
        )
    )
    return targets


def allow_set_foreground_window(process_id: int = ASFW_ANY) -> bool:
    """Permit another QuickCap process to take foreground focus during single-instance wake-up."""
    try:
        user32, _ = _create_win32_window_apis()
        return bool(user32.AllowSetForegroundWindow(int(process_id) & 0xFFFFFFFF))
    except Exception as exc:
        logger.debug("AllowSetForegroundWindow(%#x) failed: %s", process_id, exc)
        return False


def bring_window_to_foreground(hwnd: int, *, show_window: bool = False) -> tuple[bool, str]:
    """Restore (if minimized) and bring a Win32 window to the foreground safely.

    Only invokes SetFocus() when the target window belongs to the current thread so
    external chat applications keep their active text-input caret before Ctrl+V.
    """
    if hwnd <= 0:
        return False, "INVALID_HWND"

    user32, kernel32 = _create_win32_window_apis()
    if not user32.IsWindow(hwnd):
        return False, "WINDOW_NOT_FOUND"

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)

    cur_tid = int(kernel32.GetCurrentThreadId())
    fg_hwnd = user32.GetForegroundWindow()
    fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
    target_tid = int(user32.GetWindowThreadProcessId(hwnd, None))

    attached_fg = False
    attached_target = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if target_tid and target_tid != cur_tid and target_tid != fg_tid:
            attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))

        user32.BringWindowToTop(hwnd)
        if show_window:
            user32.ShowWindow(hwnd, SW_SHOW)
        fg_ok = bool(user32.SetForegroundWindow(hwnd))
        if target_tid and target_tid == cur_tid:
            user32.SetFocus(hwnd)
    finally:
        if attached_target:
            user32.AttachThreadInput(cur_tid, target_tid, False)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)

    if fg_ok or int(user32.GetForegroundWindow() or 0) == hwnd:
        return True, ""

    logger.warning("SetForegroundWindow blocked or failed for hwnd=%#x", hwnd)
    return False, "UIPI_OR_FOCUS_BLOCKED"


def activate_chat_window(hwnd: int) -> tuple[bool, str]:
    """Restore (if minimized) and bring a target chat window to the foreground safely."""
    return bring_window_to_foreground(hwnd, show_window=True)


def send_ctrl_v_only(delay_ms: int = 120) -> tuple[bool, str]:
    """Synthesize Ctrl+V (4 keyboard events only). Never sends Enter/Return."""
    if delay_ms > 0:
        time.sleep(delay_ms / 1000.0)

    user32, _ = _create_win32_window_apis()

    def _key_event(vk: int, flags: int) -> _INPUT:
        ev = _INPUT()
        ev.type = INPUT_KEYBOARD
        ev.ki.wVk = vk
        ev.ki.wScan = 0
        ev.ki.dwFlags = flags
        ev.ki.time = 0
        ev.ki.dwExtraInfo = 0
        return ev

    events = (_INPUT * 4)(
        _key_event(VK_CONTROL, 0),
        _key_event(VK_V, 0),
        _key_event(VK_V, KEYEVENTF_KEYUP),
        _key_event(VK_CONTROL, KEYEVENTF_KEYUP),
    )

    ctypes.set_last_error(0)
    sent = int(user32.SendInput(4, events, ctypes.sizeof(_INPUT)))
    if sent != 4:
        err = ctypes.get_last_error()
        logger.warning("SendInput(Ctrl+V) sent %d/4 events (err=%d)", sent, err)
        return False, f"SENDINPUT_FAILED (sent={sent}, err={err})"
    return True, ""
