"""Windows multi-format Clipboard writer (24-bit CF_DIB + PNG + CF_HDROP)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
from pathlib import Path
import struct
import time

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QImage, QImageWriter, QPainter

from quickcap.platform_win.types import ClipboardPayloadMode, prepare_opaque_png_image

logger = logging.getLogger(__name__)

CF_DIB = 8
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GHND = 0x0042


def _create_win32_clipboard_apis():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    return user32, kernel32


def qimage_to_png_bytes(image: QImage) -> bytes:
    """Encode QImage as 24-bit lossless RGB PNG bytes preserving physical pHYs DPI metadata."""
    if image.isNull():
        raise ValueError("Cannot encode null QImage to PNG.")
    png_img = prepare_opaque_png_image(image)
    byte_array = QByteArray()
    buffer = QBuffer(byte_array)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    try:
        writer = QImageWriter(buffer, b"PNG")
        if not writer.write(png_img):
            raise RuntimeError(f"QImageWriter('PNG') failed: {writer.errorString()}")
    finally:
        buffer.close()
    return bytes(byte_array.data())


def qimage_to_cf_dib_bytes(image: QImage) -> bytes:
    """Encode QImage as 24-bit BGR BI_RGB bottom-up CF_DIB with 4-byte aligned stride and DPI header.

    Avoids black/transparent paste defects in Win32/Electron chat apps (Zalo, Telegram, Discord, Chrome).
    """
    if image.isNull():
        raise ValueError("Cannot encode null QImage to CF_DIB.")

    width = image.width()
    height = image.height()
    # Read physical DPI metadata BEFORE creating any intermediate QImage (which resets to 3780 dpm)
    dpm_x = max(0, int(image.dotsPerMeterX()))
    dpm_y = max(0, int(image.dotsPerMeterY()))

    # Composite onto opaque white if the source has alpha channel to avoid black transparency artifacts
    if image.hasAlphaChannel():
        opaque = QImage(width, height, QImage.Format.Format_RGB32)
        opaque.fill(QColor(255, 255, 255))
        painter = QPainter(opaque)
        try:
            painter.drawImage(0, 0, image)
        finally:
            painter.end()
        bgr_image = opaque.convertToFormat(QImage.Format.Format_BGR888)
    else:
        bgr_image = image.convertToFormat(QImage.Format.Format_BGR888)

    src_stride = bgr_image.bytesPerLine()
    raw_len = src_stride * height
    raw_view = memoryview(bgr_image.constBits())[:raw_len]

    row_payload_bytes = width * 3
    dib_stride = ((row_payload_bytes + 3) // 4) * 4
    pad_bytes = b"\x00" * (dib_stride - row_payload_bytes)
    image_size = dib_stride * height

    # BITMAPINFOHEADER (40 bytes): biBitCount=24, biCompression=BI_RGB(0), biHeight=+height (bottom-up)
    header = struct.pack(
        "<IiiHHIIiiII",
        40,
        width,
        height,
        1,
        24,
        0,
        image_size,
        dpm_x,
        dpm_y,
        0,
        0,
    )

    chunks = [header]
    for y in range(height - 1, -1, -1):
        start = y * src_stride
        chunks.append(bytes(raw_view[start : start + row_payload_bytes]))
        if pad_bytes:
            chunks.append(pad_bytes)

    return b"".join(chunks)


def build_cf_hdrop_bytes(file_paths: list[Path]) -> bytes:
    """Build Win32 DROPFILES (20-byte header, fWide=1) + double-null-terminated UTF-16LE paths."""
    if not file_paths:
        raise ValueError("CF_HDROP requires at least one file path.")
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    joined = "".join(f"{os.fspath(Path(p).resolve())}\x00" for p in file_paths) + "\x00"
    return header + joined.encode("utf-16-le")


def _alloc_and_set_clipboard_data(
    user32,
    kernel32,
    fmt_id: int,
    payload: bytes,
) -> bool:
    hglobal = kernel32.GlobalAlloc(GHND, len(payload))
    if not hglobal:
        return False
    ptr = kernel32.GlobalLock(hglobal)
    if not ptr:
        kernel32.GlobalFree(hglobal)
        return False
    try:
        ctypes.memmove(ptr, payload, len(payload))
    finally:
        kernel32.GlobalUnlock(hglobal)

    handle = user32.SetClipboardData(fmt_id, hglobal)
    if not handle:
        kernel32.GlobalFree(hglobal)
        return False
    return True


def write_file_only_to_clipboard(
    staging_file: Path,
    retry_count: int = 5,
    retry_delay_ms: int = 25,
) -> tuple[bool, str]:
    """Write ONLY CF_HDROP pointing to the original lossless PNG file to avoid chat-app bitmap recompression."""
    if staging_file is None or not Path(staging_file).is_file():
        return False, "MISSING_STAGING_FILE"

    try:
        hdrop_bytes = build_cf_hdrop_bytes([Path(staging_file)])
    except Exception as exc:
        logger.error("Failed to build CF_HDROP payload: %s", exc)
        return False, f"ENCODE_ERROR: {exc}"

    user32, kernel32 = _create_win32_clipboard_apis()

    opened = False
    attempts = max(1, retry_count)
    for attempt in range(attempts):
        ctypes.set_last_error(0)
        if user32.OpenClipboard(None):
            opened = True
            break
        if attempt + 1 < attempts:
            time.sleep(max(0, retry_delay_ms) / 1000.0)

    if not opened:
        err = ctypes.get_last_error()
        logger.warning("OpenClipboard failed after %d retries (err=%d)", attempts, err)
        return False, f"CLIPBOARD_LOCKED (err={err})"

    try:
        if not user32.EmptyClipboard():
            err = ctypes.get_last_error()
            return False, f"EMPTY_CLIPBOARD_FAILED (err={err})"

        if not _alloc_and_set_clipboard_data(user32, kernel32, CF_HDROP, hdrop_bytes):
            return False, "SET_CF_HDROP_FAILED"

        return True, ""
    finally:
        user32.CloseClipboard()


def write_image_and_file_to_clipboard(
    image: QImage,
    staging_file: Path | None = None,
    retry_count: int = 5,
    retry_delay_ms: int = 25,
    *,
    mode: ClipboardPayloadMode = "full",
) -> tuple[bool, str]:
    """Atomically write Clipboard formats in 'full' (CF_DIB+PNG+CF_HDROP) or 'file_only' (CF_HDROP) mode."""
    if mode == "file_only":
        if staging_file is None or not Path(staging_file).is_file():
            return False, "MISSING_STAGING_FILE"
        return write_file_only_to_clipboard(
            staging_file,
            retry_count=retry_count,
            retry_delay_ms=retry_delay_ms,
        )

    if image.isNull():
        return False, "NULL_IMAGE"

    try:
        dib_bytes = qimage_to_cf_dib_bytes(image)
        png_bytes = qimage_to_png_bytes(image)
        hdrop_bytes = build_cf_hdrop_bytes([staging_file]) if staging_file is not None else None
    except Exception as exc:
        logger.error("Failed to encode image for clipboard: %s", exc)
        return False, f"ENCODE_ERROR: {exc}"

    user32, kernel32 = _create_win32_clipboard_apis()
    png_format_id = int(user32.RegisterClipboardFormatW("PNG"))

    opened = False
    attempts = max(1, retry_count)
    for attempt in range(attempts):
        ctypes.set_last_error(0)
        if user32.OpenClipboard(None):
            opened = True
            break
        if attempt + 1 < attempts:
            time.sleep(max(0, retry_delay_ms) / 1000.0)

    if not opened:
        err = ctypes.get_last_error()
        logger.warning("OpenClipboard failed after %d retries (err=%d)", attempts, err)
        return False, f"CLIPBOARD_LOCKED (err={err})"

    try:
        if not user32.EmptyClipboard():
            err = ctypes.get_last_error()
            return False, f"EMPTY_CLIPBOARD_FAILED (err={err})"

        if not _alloc_and_set_clipboard_data(user32, kernel32, CF_DIB, dib_bytes):
            return False, "SET_CF_DIB_FAILED"

        if png_format_id:
            _alloc_and_set_clipboard_data(user32, kernel32, png_format_id, png_bytes)

        if hdrop_bytes is not None:
            _alloc_and_set_clipboard_data(user32, kernel32, CF_HDROP, hdrop_bytes)

        return True, ""
    finally:
        user32.CloseClipboard()
