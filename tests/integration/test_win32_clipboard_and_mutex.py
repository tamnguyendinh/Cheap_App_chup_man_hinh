"""Integration tests on real Windows Named Mutex IPC and Win32 Clipboard multi-format readback."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
import uuid

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from quickcap.app import single_instance as single_instance_mod
from quickcap.app.single_instance import SingleInstanceGuard
from quickcap.platform_win.clipboard_win import (
    CF_DIB,
    CF_HDROP,
    write_file_only_to_clipboard,
    write_image_and_file_to_clipboard,
)


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _read_clipboard_formats(fmt_ids: list[int], retries: int = 10, delay_s: float = 0.02) -> dict[int, bytes | None]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE

    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t

    opened = False
    for _ in range(retries):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(delay_s)
    if not opened:
        raise RuntimeError("Could not open Windows Clipboard for verification after retries.")

    results: dict[int, bytes | None] = {}
    try:
        for fmt_id in fmt_ids:
            if not user32.IsClipboardFormatAvailable(fmt_id):
                results[fmt_id] = None
                continue
            handle = user32.GetClipboardData(fmt_id)
            if not handle:
                results[fmt_id] = None
                continue
            size = int(kernel32.GlobalSize(handle))
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                results[fmt_id] = None
                continue
            try:
                results[fmt_id] = ctypes.string_at(ptr, size)
            finally:
                kernel32.GlobalUnlock(handle)
        return results
    finally:
        user32.CloseClipboard()


def test_real_win32_named_mutex_and_qlocalserver_wakeup() -> None:
    app = _ensure_qapp()
    token = uuid.uuid4().hex[:10]
    mutex_name = rf"Local\QuickCap_Test_Mutex_{token}"
    ipc_name = f"QuickCap_Test_IPC_{token}"

    guard1 = SingleInstanceGuard(mutex_name=mutex_name, ipc_server_name=ipc_name)
    guard3 = SingleInstanceGuard(mutex_name=mutex_name, ipc_server_name=ipc_name)

    woke_count = 0

    def _on_wake() -> None:
        nonlocal woke_count
        woke_count += 1

    guard1.activate_requested.connect(_on_wake)

    try:
        assert guard1.try_acquire_or_notify() is True

        # Launch a genuine second Python process to verify cross-process Win32 Mutex + IPC
        child_script = (
            "from PySide6.QtWidgets import QApplication; "
            "from quickcap.app.single_instance import SingleInstanceGuard; "
            "app = QApplication([]); "
            f"g = SingleInstanceGuard(mutex_name={mutex_name!r}, ipc_server_name={ipc_name!r}); "
            "print('ACQUIRED=' + str(g.try_acquire_or_notify())); "
            "g.release()"
        )
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        proc = subprocess.Popen(
            [sys.executable, "-c", child_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )

        deadline = time.monotonic() + 8.0
        while (proc.poll() is None or woke_count == 0) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

        stdout, stderr = proc.communicate(timeout=3.0)
        assert proc.returncode == 0, f"Secondary process failed: {stderr}"
        assert "ACQUIRED=False" in stdout
        assert woke_count == 1
    finally:
        guard1.release()

    try:
        # After guard1 releases mutex, a fresh instance can acquire it cleanly
        assert guard3.try_acquire_or_notify() is True
    finally:
        guard3.release()


def test_single_instance_notify_grants_foreground_permission_before_ipc_write(monkeypatch) -> None:
    app = _ensure_qapp()
    token = uuid.uuid4().hex[:10]
    mutex_name = rf"Local\QuickCap_Test_FG_Mutex_{token}"
    ipc_name = f"QuickCap_Test_FG_IPC_{token}"

    events: list[str] = []
    primary = SingleInstanceGuard(mutex_name=mutex_name, ipc_server_name=ipc_name)
    secondary = SingleInstanceGuard(mutex_name=mutex_name, ipc_server_name=ipc_name)
    primary.activate_requested.connect(lambda: events.append("activate_requested"))

    monkeypatch.setattr(
        single_instance_mod,
        "allow_set_foreground_window",
        lambda *_args, **_kwargs: (events.append("allow_set_foreground") or True),
    )

    try:
        assert primary.try_acquire_or_notify() is True
        notify_result: list[bool] = []

        def _run_notify() -> None:
            notify_result.append(secondary._notify_existing_instance())

        worker = threading.Thread(target=_run_notify, daemon=True)
        worker.start()

        deadline = time.monotonic() + 3.0
        while (worker.is_alive() or "activate_requested" not in events) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

        worker.join(timeout=1.0)
        assert notify_result == [True]
        assert events == ["allow_set_foreground", "activate_requested"]
    finally:
        secondary.release()
        primary.release()


def test_real_win32_clipboard_writes_24bit_dib_png_and_hdrop(tmp_path: Path) -> None:
    # Odd width (5x3) verifies 4-byte row stride alignment: 5*3=15 -> 16 bytes/row
    img = QImage(5, 3, QImage.Format.Format_ARGB32)
    img.fill(QColor(12, 34, 56, 255))
    img.setPixelColor(0, 0, QColor(250, 10, 20, 255))  # top-left
    img.setPixelColor(4, 2, QColor(30, 200, 240, 255))  # bottom-right
    # 120 DPI (125% scaling) -> 4724 dots/meter preserved across both CF_DIB and PNG pHYs
    img.setDotsPerMeterX(4724)
    img.setDotsPerMeterY(4724)

    staging_file = tmp_path / "quickcap_clip_test.png"
    assert img.save(str(staging_file), "PNG")

    ok, err = write_image_and_file_to_clipboard(img, staging_file=staging_file, mode="full")
    assert ok is True, f"Clipboard write failed: {err}"

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    png_fmt = int(user32.RegisterClipboardFormatW("PNG"))

    formats = _read_clipboard_formats([CF_DIB, png_fmt, CF_HDROP])

    # 1. Verify CF_DIB (24-bit BI_RGB bottom-up, 4-byte aligned stride + exact DPI header)
    dib_raw = formats[CF_DIB]
    assert dib_raw is not None
    (
        bi_size,
        width,
        height,
        planes,
        bit_count,
        comp,
        img_size,
        xpels,
        ypels,
    ) = struct.unpack_from("<IiiHHIIii", dib_raw, 0)
    assert (bi_size, width, height, planes, bit_count, comp) == (40, 5, 3, 1, 24, 0)
    assert (xpels, ypels) == (4724, 4724)
    stride = 16  # ((5 * 3 + 3) // 4) * 4
    assert img_size == stride * 3
    assert len(dib_raw) >= 40 + img_size

    # Bottom-up row 0 corresponds to y=2 (bottom-right pixel at x=4 -> offset 4*3=12)
    bottom_row_offset = 40
    b_br, g_br, r_br = dib_raw[bottom_row_offset + 12 : bottom_row_offset + 15]
    assert (r_br, g_br, b_br) == (30, 200, 240)

    # Bottom-up row 2 corresponds to y=0 (top-left pixel at x=0)
    top_row_offset = 40 + 2 * stride
    b_tl, g_tl, r_tl = dib_raw[top_row_offset : top_row_offset + 3]
    assert (r_tl, g_tl, b_tl) == (250, 10, 20)

    # 2. Verify registered "PNG" format (24-bit RGB colortype=2 + pHYs 4724 dpm)
    png_raw = formats[png_fmt]
    assert png_raw is not None
    assert png_raw.startswith(b"\x89PNG\r\n\x1a\n")
    assert png_raw[25] == 2  # IHDR color type 2 = 24-bit RGB
    loaded = QImage.fromData(png_raw, "PNG")
    assert not loaded.isNull() and (loaded.width(), loaded.height()) == (5, 3)
    assert (loaded.dotsPerMeterX(), loaded.dotsPerMeterY()) == (4724, 4724)

    # 3. Verify CF_HDROP
    hdrop_raw = formats[CF_HDROP]
    assert hdrop_raw is not None
    p_files, _, _, _, f_wide = struct.unpack_from("<IiiII", hdrop_raw, 0)
    assert p_files == 20 and f_wide == 1
    decoded_paths = hdrop_raw[20:].decode("utf-16-le").split("\x00")
    assert decoded_paths[0] == str(staging_file.resolve())


def test_real_win32_clipboard_file_only_mode_writes_only_cf_hdrop(tmp_path: Path) -> None:
    img = QImage(8, 6, QImage.Format.Format_ARGB32)
    img.fill(QColor(100, 150, 200, 255))
    staging_file = tmp_path / "quickcap_file_only.png"
    assert img.save(str(staging_file), "PNG")

    # Failure guard on missing staging file
    ok_missing, err_missing = write_file_only_to_clipboard(tmp_path / "does_not_exist.png")
    assert ok_missing is False and err_missing == "MISSING_STAGING_FILE"

    ok, err = write_image_and_file_to_clipboard(
        img, staging_file=staging_file, mode="file_only"
    )
    assert ok is True, f"file_only clipboard write failed: {err}"

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    png_fmt = int(user32.RegisterClipboardFormatW("PNG"))

    formats = _read_clipboard_formats([CF_DIB, png_fmt, CF_HDROP])
    # CRITICAL: file_only mode MUST omit CF_DIB and PNG so chat apps upload the original file
    assert formats[CF_DIB] is None
    assert formats[png_fmt] is None
    hdrop_raw = formats[CF_HDROP]
    assert hdrop_raw is not None
    p_files, _, _, _, f_wide = struct.unpack_from("<IiiII", hdrop_raw, 0)
    assert p_files == 20 and f_wide == 1
    decoded_paths = hdrop_raw[20:].decode("utf-16-le").split("\x00")
    assert decoded_paths[0] == str(staging_file.resolve())
