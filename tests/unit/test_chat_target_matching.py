"""Unit tests for PC chat target process/title matching and no-VK_RETURN safety invariants."""

from __future__ import annotations

import ctypes
import inspect

import pytest

from quickcap.platform_win import (
    allow_set_foreground_window,
    bring_window_to_foreground,
    chat_targets,
)
from quickcap.platform_win.chat_targets import _INPUT, match_window_to_chat_app


@pytest.mark.parametrize(
    ("proc_name", "title", "expected_key", "expected_display"),
    [
        ("Zalo.exe", "Zalo", "zalo", "Zalo"),
        ("zalo.exe", "Zalo - Nhóm dự án", "zalo", "Zalo"),
        ("Telegram.exe", "Telegram (3)", "telegram", "Telegram"),
        ("Discord.exe", "#general - Discord", "discord", "Discord"),
        ("DiscordPTB.exe", "Discord PTB", "discord", "Discord"),
        ("ms-teams.exe", "Chat | Microsoft Teams", "teams", "Microsoft Teams"),
        ("Teams.exe", "Microsoft Teams", "teams", "Microsoft Teams"),
        ("WhatsApp.exe", "WhatsApp", "whatsapp", "WhatsApp"),
        ("slack.exe", "Slack | Engineering", "slack", "Slack"),
        ("Viber.exe", "Viber", "viber", "Viber"),
        ("Messenger.exe", "Messenger", "messenger_app", "Messenger"),
    ],
)
def test_matches_native_pc_chat_apps(
    proc_name: str,
    title: str,
    expected_key: str,
    expected_display: str,
) -> None:
    matched = match_window_to_chat_app(proc_name, title)
    assert matched == (expected_key, expected_display)


@pytest.mark.parametrize(
    ("proc_name", "title", "expected_fragment"),
    [
        ("chrome.exe", "Messenger - Google Chrome", "Messenger"),
        ("msedge.exe", "Zalo Web - Microsoft Edge", "Zalo Web"),
        ("brave.exe", "Telegram Web - Brave", "Telegram Web"),
        ("firefox.exe", "WhatsApp — Mozilla Firefox", "WhatsApp Web"),
        ("coccoc.exe", "Discord | #dev - Cốc Cốc", "Discord Web"),
        ("chrome.exe", "Slack - Workspace - Chrome", "Slack Web"),
        ("msedge.exe", "Microsoft Teams - Edge", "Teams Web"),
    ],
)
def test_matches_browser_chat_tabs(proc_name: str, title: str, expected_fragment: str) -> None:
    matched = match_window_to_chat_app(proc_name, title)
    assert matched is not None
    assert matched[0] == "browser_chat"
    assert expected_fragment in matched[1]


@pytest.mark.parametrize(
    ("proc_name", "title"),
    [
        ("chrome.exe", "Google Search - Google Chrome"),
        ("msedge.exe", "YouTube - Microsoft Edge"),
        ("notepad.exe", "Messenger notes.txt - Notepad"),
        ("explorer.exe", "Zalo Downloads"),
        ("Zalo.exe", ""),
        ("", "Zalo"),
    ],
)
def test_ignores_non_chat_windows_and_non_chat_browser_tabs(proc_name: str, title: str) -> None:
    assert match_window_to_chat_app(proc_name, title) is None


def test_chat_targets_never_declares_or_uses_vk_return_and_has_valid_input_size() -> None:
    assert not hasattr(chat_targets, "VK_RETURN")
    source = inspect.getsource(chat_targets)
    assert "VK_RETURN" not in source
    expected_size = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(_INPUT) == expected_size


def test_foreground_helpers_handle_invalid_hwnd_and_preserve_external_chat_caret(monkeypatch) -> None:
    assert bring_window_to_foreground(0) == (False, "INVALID_HWND")
    assert bring_window_to_foreground(-5) == (False, "INVALID_HWND")
    assert isinstance(allow_set_foreground_window(), bool)

    set_focus_calls: list[int] = []
    attach_calls: list[tuple[int, int, bool]] = []
    show_calls: list[tuple[int, int]] = []
    tids_by_hwnd = {100: 1111, 200: 2222, 300: 3333}

    class _FakeUser32:
        def IsWindow(self, hwnd: int) -> int:
            return 1 if hwnd in tids_by_hwnd else 0

        def IsIconic(self, _hwnd: int) -> int:
            return 0

        def ShowWindow(self, hwnd: int, cmd: int) -> int:
            show_calls.append((hwnd, cmd))
            return 1

        def GetForegroundWindow(self) -> int:
            return 300

        def GetWindowThreadProcessId(self, hwnd: int, _pid_ptr) -> int:
            return tids_by_hwnd.get(hwnd, 0)

        def AttachThreadInput(self, cur: int, other: int, attach: bool) -> int:
            attach_calls.append((cur, other, bool(attach)))
            return 1

        def BringWindowToTop(self, _hwnd: int) -> int:
            return 1

        def SetForegroundWindow(self, _hwnd: int) -> int:
            return 1

        def SetFocus(self, hwnd: int) -> int:
            set_focus_calls.append(hwnd)
            return hwnd

    class _FakeKernel32:
        def GetCurrentThreadId(self) -> int:
            return 1111

    monkeypatch.setattr(chat_targets, "_create_win32_window_apis", lambda: (_FakeUser32(), _FakeKernel32()))

    # 1. Own QuickCap window (target_tid == cur_tid == 1111) -> attaches to fg thread AND calls SetFocus
    assert bring_window_to_foreground(100, show_window=False) == (True, "")
    assert set_focus_calls == [100]
    assert (1111, 3333, True) in attach_calls and (1111, 3333, False) in attach_calls
    assert show_calls == []

    # 2. External chat app (target_tid == 2222 != cur_tid) -> NEVER calls SetFocus (keeps chat input caret)
    set_focus_calls.clear()
    attach_calls.clear()
    assert chat_targets.activate_chat_window(200) == (True, "")
    assert set_focus_calls == []
    assert (200, chat_targets.SW_SHOW) in show_calls
    assert (1111, 2222, True) in attach_calls and (1111, 2222, False) in attach_calls

    # 3. Missing window HWND returns WINDOW_NOT_FOUND
    assert bring_window_to_foreground(9999) == (False, "WINDOW_NOT_FOUND")
