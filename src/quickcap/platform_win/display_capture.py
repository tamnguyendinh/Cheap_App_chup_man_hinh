"""Multi-monitor DPI V2 physical geometry mapping, DWM sync, and tiered 1:1 desktop capture."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import sys
from typing import Callable, Sequence

import mss
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QScreen

from quickcap.platform_win.dxgi_capture import DxgiDesktopCapturer
from quickcap.platform_win.types import (
    CaptureBackendName,
    CapturedMonitorFrame,
    CapturedRegion,
    LogicalRect,
    MonitorGeometry,
    PhysicalRect,
)

logger = logging.getLogger(__name__)

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
PROCESS_PER_MONITOR_DPI_AWARE = 2
ERROR_ACCESS_DENIED = 5
E_ACCESSDENIED_U32 = 0x80070005

MDT_EFFECTIVE_DPI = 0
MONITOR_DEFAULTTONULL = 0
ENUM_CURRENT_SETTINGS = 0xFFFFFFFF

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
BI_RGB = 0
DIB_RGB_COLORS = 0


class MONITORINFOEXW(ctypes.Structure):
    """Win32 MONITORINFOEXW (104 bytes) providing physical monitor rect and szDevice name."""

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class _POINTL(ctypes.Structure):
    _fields_ = [
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
    ]


class DEVMODEW(ctypes.Structure):
    """Win32 DEVMODEW (220 bytes) display branch for EnumDisplaySettingsW."""

    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmPosition", _POINTL),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


@dataclass(frozen=True)
class PhysicalMonitorInfo:
    device_name: str
    hmonitor: int
    left: int
    top: int
    width: int
    height: int
    effective_dpi_x: int
    effective_dpi_y: int
    rotation: int = 1


_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HMONITOR,
    wintypes.HDC,
    ctypes.POINTER(wintypes.RECT),
    wintypes.LPARAM,
)


def _create_user32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.EnumDisplayMonitors.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        _MONITORENUMPROC,
        wintypes.LPARAM,
    ]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplaySettingsW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(DEVMODEW),
    ]
    user32.EnumDisplaySettingsW.restype = wintypes.BOOL
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HMONITOR
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    return user32


def _create_gdi32():
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPVOID,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    return gdi32


def lock_process_dpi_awareness() -> bool:
    """Lock process DPI awareness to PerMonitorV2 before creating QApplication."""
    if sys.platform != "win32":
        return False

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        set_ctx = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if set_ctx is not None:
            set_ctx.argtypes = [ctypes.c_void_p]
            set_ctx.restype = wintypes.BOOL
            ctypes.set_last_error(0)
            if set_ctx(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)):
                return True
            if ctypes.get_last_error() == ERROR_ACCESS_DENIED:
                # Already locked by Windows application manifest or an earlier call
                return True
    except OSError as exc:
        logger.debug("SetProcessDpiAwarenessContext unavailable: %s", exc)

    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        hr = int(shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE))
        if hr == 0 or (hr & 0xFFFFFFFF) == E_ACCESSDENIED_U32:
            return True
    except OSError as exc:
        logger.debug("SetProcessDpiAwareness unavailable: %s", exc)

    return False


def configure_qt_highdpi_policy() -> None:
    """Enforce Qt HighDPI PassThrough rounding policy prior to QGuiApplication creation."""
    if QGuiApplication.instance() is None:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )


def wait_dwm_flush() -> bool:
    """Synchronize with the Windows Desktop Window Manager composition VSync."""
    if sys.platform != "win32":
        return False
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwmapi.DwmFlush.argtypes = []
        dwmapi.DwmFlush.restype = ctypes.c_long
        return int(dwmapi.DwmFlush()) == 0
    except OSError:
        return False


def get_monitor_effective_dpi(hmonitor: int) -> tuple[int, int] | None:
    """Query Win32 effective DPI (X, Y) for an HMONITOR via shcore.GetDpiForMonitor."""
    if sys.platform != "win32" or hmonitor <= 0:
        return None
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.GetDpiForMonitor.argtypes = [
            wintypes.HMONITOR,
            ctypes.c_int,
            ctypes.POINTER(wintypes.UINT),
            ctypes.POINTER(wintypes.UINT),
        ]
        shcore.GetDpiForMonitor.restype = ctypes.c_long
        dpi_x = wintypes.UINT(0)
        dpi_y = wintypes.UINT(0)
        hr = int(
            shcore.GetDpiForMonitor(
                wintypes.HMONITOR(hmonitor),
                MDT_EFFECTIVE_DPI,
                ctypes.byref(dpi_x),
                ctypes.byref(dpi_y),
            )
        )
        if hr == 0 and dpi_x.value > 0 and dpi_y.value > 0:
            return (int(dpi_x.value), int(dpi_y.value))
    except OSError:
        pass
    return None


def enumerate_physical_monitors_detailed() -> list[PhysicalMonitorInfo]:
    """Enumerate physical Windows monitors with HMONITOR, DEVMODE dimensions, rotation, and DPI."""
    if sys.platform != "win32":
        return []

    user32 = _create_user32()
    results: list[PhysicalMonitorInfo] = []

    def _callback(hmonitor, _hdc, _lprect, _lparam) -> int:
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            rc = info.rcMonitor
            left = int(rc.left)
            top = int(rc.top)
            width = int(rc.right - rc.left)
            height = int(rc.bottom - rc.top)
            rotation = 1

            dm = DEVMODEW()
            dm.dmSize = ctypes.sizeof(DEVMODEW)
            if user32.EnumDisplaySettingsW(info.szDevice, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
                if dm.dmPelsWidth > 0 and dm.dmPelsHeight > 0:
                    width = int(dm.dmPelsWidth)
                    height = int(dm.dmPelsHeight)
                orientation = int(dm.dmDisplayOrientation)
                if 0 <= orientation <= 3:
                    rotation = orientation + 1

            hmon_int = int(hmonitor or 0)
            dpi_pair = get_monitor_effective_dpi(hmon_int)
            eff_dpi_x, eff_dpi_y = dpi_pair if dpi_pair is not None else (0, 0)

            results.append(
                PhysicalMonitorInfo(
                    device_name=info.szDevice,
                    hmonitor=hmon_int,
                    left=left,
                    top=top,
                    width=max(1, width),
                    height=max(1, height),
                    effective_dpi_x=eff_dpi_x,
                    effective_dpi_y=eff_dpi_y,
                    rotation=rotation,
                )
            )
        return 1

    enum_cb = _MONITORENUMPROC(_callback)
    if not user32.EnumDisplayMonitors(None, None, enum_cb, 0):
        logger.warning("EnumDisplayMonitors failed (err=%d)", ctypes.get_last_error())
    return results


def enumerate_physical_monitors() -> list[tuple[str, int, int, int, int]]:
    """Enumerate physical Windows display monitors using MONITORINFOEXW (104 bytes)."""
    return [
        (m.device_name, m.left, m.top, m.width, m.height)
        for m in enumerate_physical_monitors_detailed()
    ]


def _normalize_device_name(name: str) -> str:
    return name.strip().lower()


def _default_monitor_from_point(px: int, py: int) -> int:
    if sys.platform != "win32":
        return 0
    try:
        user32 = _create_user32()
        hmon = user32.MonitorFromPoint(wintypes.POINT(px, py), MONITOR_DEFAULTTONULL)
        return int(hmon or 0)
    except OSError:
        return 0


def match_qscreens_to_monitors(
    screens: Sequence[QScreen],
    physical_monitors: Sequence[tuple[str, int, int, int, int]] | None = None,
    detailed_monitors: Sequence[PhysicalMonitorInfo] | None = None,
    monitor_from_point_fn: Callable[[int, int], int] | None = None,
) -> list[MonitorGeometry]:
    """Pair each Qt QScreen deterministically with its physical Win32 monitor geometry."""
    if detailed_monitors is not None:
        detailed_list = list(detailed_monitors)
    elif physical_monitors is not None:
        detailed_list = [
            PhysicalMonitorInfo(
                device_name=dev,
                hmonitor=0,
                left=pl,
                top=pt,
                width=pw,
                height=ph,
                effective_dpi_x=0,
                effective_dpi_y=0,
                rotation=1,
            )
            for dev, pl, pt, pw, ph in physical_monitors
        ]
    else:
        detailed_list = enumerate_physical_monitors_detailed()

    used_indices: set[int] = set()
    by_name: dict[str, int] = {
        _normalize_device_name(entry.device_name): idx for idx, entry in enumerate(detailed_list)
    }
    by_hmonitor: dict[int, int] = {
        entry.hmonitor: idx for idx, entry in enumerate(detailed_list) if entry.hmonitor > 0
    }
    point_lookup = monitor_from_point_fn or _default_monitor_from_point

    geometries: list[MonitorGeometry] = []
    for screen_index, screen in enumerate(screens):
        geom = screen.geometry()
        dpr = float(screen.devicePixelRatio() or 1.0)
        screen_name = screen.name()
        norm_name = _normalize_device_name(screen_name)

        matched_idx: int | None = None
        if norm_name in by_name and by_name[norm_name] not in used_indices:
            matched_idx = by_name[norm_name]
        elif by_hmonitor:
            # Qt6 on Windows exposes QScreen.geometry().topLeft() in physical virtual desktop coords
            cx = int(geom.x()) + round(geom.width() * dpr) // 2
            cy = int(geom.y()) + round(geom.height() * dpr) // 2
            hmon = int(point_lookup(cx, cy) or 0)
            if hmon in by_hmonitor and by_hmonitor[hmon] not in used_indices:
                matched_idx = by_hmonitor[hmon]

        if matched_idx is None and detailed_list:
            expected_w = round(geom.width() * dpr)
            expected_h = round(geom.height() * dpr)
            expected_x = int(geom.x())
            expected_y = int(geom.y())
            best_score: float | None = None
            for idx, entry in enumerate(detailed_list):
                if idx in used_indices:
                    continue
                size_diff = abs(entry.width - expected_w) + abs(entry.height - expected_h)
                if size_diff > 16:
                    continue
                pos_dist = abs(entry.left - expected_x) + abs(entry.top - expected_y)
                score = size_diff * 100.0 + pos_dist
                if best_score is None or score < best_score:
                    best_score = score
                    matched_idx = idx

        if matched_idx is not None:
            used_indices.add(matched_idx)
            matched = detailed_list[matched_idx]
            dev_name = matched.device_name
            pl, pt, pw, ph = matched.left, matched.top, matched.width, matched.height
            hmonitor = matched.hmonitor
            eff_dpi_x = matched.effective_dpi_x
            eff_dpi_y = matched.effective_dpi_y
            rotation = matched.rotation
        else:
            dev_name = screen_name or f"SCREEN_{screen_index}"
            pl = int(geom.x())
            pt = int(geom.y())
            pw = max(1, round(geom.width() * dpr))
            ph = max(1, round(geom.height() * dpr))
            hmonitor = 0
            eff_dpi_x = 0
            eff_dpi_y = 0
            rotation = 1

        geometries.append(
            MonitorGeometry(
                device_name=dev_name,
                screen_index=screen_index,
                logical_x=int(geom.x()),
                logical_y=int(geom.y()),
                logical_width=max(1, int(geom.width())),
                logical_height=max(1, int(geom.height())),
                physical_left=int(pl),
                physical_top=int(pt),
                physical_width=max(1, int(pw)),
                physical_height=max(1, int(ph)),
                device_pixel_ratio=dpr,
                hmonitor=hmonitor,
                effective_dpi_x=eff_dpi_x,
                effective_dpi_y=eff_dpi_y,
                rotation=rotation,
            )
        )

    return geometries


def local_logical_to_physical_rect(
    monitor: MonitorGeometry,
    local_rect: LogicalRect,
) -> PhysicalRect:
    """Map monitor-local logical selection coordinates to clamped physical desktop pixels."""
    if monitor.logical_width <= 0 or monitor.logical_height <= 0:
        raise ValueError("Monitor logical width and height must be positive.")

    norm = local_rect.normalized()
    scale_x = monitor.physical_width / monitor.logical_width
    scale_y = monitor.physical_height / monitor.logical_height

    raw_left = monitor.physical_left + round(norm.x * scale_x)
    raw_top = monitor.physical_top + round(norm.y * scale_y)
    raw_right = monitor.physical_left + round((norm.x + norm.width) * scale_x)
    raw_bottom = monitor.physical_top + round((norm.y + norm.height) * scale_y)

    mon_left = monitor.physical_left
    mon_top = monitor.physical_top
    mon_right = monitor.physical_left + monitor.physical_width
    mon_bottom = monitor.physical_top + monitor.physical_height

    clamped_left = max(mon_left, min(raw_left, mon_right))
    clamped_top = max(mon_top, min(raw_top, mon_bottom))
    clamped_right = max(clamped_left, min(raw_right, mon_right))
    clamped_bottom = max(clamped_top, min(raw_bottom, mon_bottom))

    return PhysicalRect(
        left=clamped_left,
        top=clamped_top,
        width=clamped_right - clamped_left,
        height=clamped_bottom - clamped_top,
    )


def snap_logical_rect_to_physical_grid(
    monitor: MonitorGeometry,
    local_rect: LogicalRect,
) -> tuple[LogicalRect, PhysicalRect]:
    """Snap a logical selection rectangle onto exact integer physical pixel boundaries."""
    phys = local_logical_to_physical_rect(monitor, local_rect)
    scale_x = monitor.physical_width / monitor.logical_width
    scale_y = monitor.physical_height / monitor.logical_height
    snapped_logical = LogicalRect(
        x=(phys.left - monitor.physical_left) / scale_x,
        y=(phys.top - monitor.physical_top) / scale_y,
        width=phys.width / scale_x,
        height=phys.height / scale_y,
    )
    return (snapped_logical, phys)


def crop_physical_rect(
    frame: CapturedMonitorFrame,
    local_rect: LogicalRect,
) -> CapturedRegion:
    """Zero-latency 1:1 in-memory crop from a frozen CapturedMonitorFrame onto physical grid."""
    snapped_logical, phys = snap_logical_rect_to_physical_grid(frame.monitor, local_rect)
    if phys.width <= 0 or phys.height <= 0:
        raise ValueError(f"Selection mapped to empty physical region: {phys}")

    rel_left = phys.left - frame.monitor.physical_left
    rel_top = phys.top - frame.monitor.physical_top
    rel_right = rel_left + phys.width
    rel_bottom = rel_top + phys.height

    if (
        rel_left < 0
        or rel_top < 0
        or rel_right > frame.width_px
        or rel_bottom > frame.height_px
    ):
        raise ValueError(
            f"Physical crop [{rel_left}..{rel_right}, {rel_top}..{rel_bottom}] "
            f"exceeds frozen frame {frame.width_px}x{frame.height_px}"
        )

    row_stride = frame.width_px * 4
    expected_frame_bytes = row_stride * frame.height_px
    if len(frame.image_bytes_bgra) < expected_frame_bytes:
        raise ValueError(
            f"Frozen frame BGRA buffer too small: got {len(frame.image_bytes_bgra)}, "
            f"expected {expected_frame_bytes}"
        )

    mv = memoryview(frame.image_bytes_bgra)
    if rel_left == 0 and phys.width == frame.width_px:
        cropped = bytes(mv[rel_top * row_stride : rel_bottom * row_stride])
    else:
        left_b = rel_left * 4
        right_b = rel_right * 4
        cropped = b"".join(
            mv[y * row_stride + left_b : y * row_stride + right_b]
            for y in range(rel_top, rel_bottom)
        )

    return CapturedRegion(
        monitor=frame.monitor,
        selection_local_logical=snapped_logical,
        selection_physical=phys,
        image_bytes_bgra=cropped,
        width_px=phys.width,
        height_px=phys.height,
        backend=frame.backend,
    )


def _capture_gdi_bitblt(phys_rect: PhysicalRect) -> tuple[bytes, int, int]:
    """Fallback physical capture using Win32 GDI BitBlt + top-down 32-bit GetDIBits."""
    user32 = _create_user32()
    gdi32 = _create_gdi32()

    width = max(1, phys_rect.width)
    height = max(1, phys_rect.height)

    screen_dc = user32.GetDC(None)
    if not screen_dc:
        raise RuntimeError("GetDC(None) failed during BitBlt fallback.")

    mem_dc = None
    bitmap = None
    old_obj = None
    try:
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            raise RuntimeError("CreateCompatibleDC failed during BitBlt fallback.")

        bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
        if not bitmap:
            raise RuntimeError("CreateCompatibleBitmap failed during BitBlt fallback.")

        old_obj = gdi32.SelectObject(mem_dc, bitmap)
        ok = gdi32.BitBlt(
            mem_dc,
            0,
            0,
            width,
            height,
            screen_dc,
            phys_rect.left,
            phys_rect.top,
            SRCCOPY | CAPTUREBLT,
        )
        if not ok:
            raise RuntimeError(f"BitBlt failed (err={ctypes.get_last_error()}).")

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down BGRA
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bmi.bmiHeader.biSizeImage = width * height * 4

        buf = ctypes.create_string_buffer(width * height * 4)
        rows = gdi32.GetDIBits(
            mem_dc,
            bitmap,
            0,
            height,
            buf,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
        )
        if rows != height:
            raise RuntimeError(f"GetDIBits returned {rows} rows, expected {height}.")
        return buf.raw, width, height
    finally:
        if mem_dc and old_obj:
            gdi32.SelectObject(mem_dc, old_obj)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)


class DisplayCaptureService:
    """Captures 1:1 physical monitors via Tier 1 DXGI Desktop Duplication -> Tier 2 GDI fallback."""

    def __init__(
        self,
        dxgi_capturer: DxgiDesktopCapturer | None = None,
        prefer_dxgi: bool = True,
    ) -> None:
        self._prefer_dxgi = bool(prefer_dxgi)
        self._dxgi_capturer = (
            dxgi_capturer
            if dxgi_capturer is not None
            else (DxgiDesktopCapturer() if self._prefer_dxgi else None)
        )

    def capture_monitor_frame(self, monitor: MonitorGeometry) -> CapturedMonitorFrame:
        """Capture an entire physical monitor at 1:1 native pixel resolution."""
        full_phys = PhysicalRect(
            left=monitor.physical_left,
            top=monitor.physical_top,
            width=monitor.physical_width,
            height=monitor.physical_height,
        )
        if full_phys.width <= 0 or full_phys.height <= 0:
            raise ValueError(f"Monitor has empty physical bounds: {full_phys}")

        bgra_bytes: bytes | None = None
        width_px = 0
        height_px = 0
        backend: CaptureBackendName = "gdi_mss"

        if self._prefer_dxgi and self._dxgi_capturer is not None:
            try:
                bgra_bytes, width_px, height_px, backend = self._dxgi_capturer.capture_monitor(
                    monitor
                )
            except Exception as exc:
                logger.warning(
                    "DXGI capture unavailable on %s (%s); falling back to GDI.",
                    monitor.device_name,
                    exc,
                )

        if bgra_bytes is None:
            try:
                with mss.mss() as sct:
                    shot = sct.grab(
                        {
                            "left": full_phys.left,
                            "top": full_phys.top,
                            "width": full_phys.width,
                            "height": full_phys.height,
                        }
                    )
                    bgra_bytes = bytes(shot.raw)
                    width_px, height_px = int(shot.width), int(shot.height)
                    backend = "gdi_mss"
            except Exception as exc:
                logger.warning(
                    "MSS capture failed on %s (%s); falling back to Win32 BitBlt.",
                    monitor.device_name,
                    exc,
                )
                bgra_bytes, width_px, height_px = _capture_gdi_bitblt(full_phys)
                backend = "gdi_bitblt"

        logger.info(
            "Captured monitor frame %dx%d on %s (backend=%s, effective_dpi=%dx%d)",
            width_px,
            height_px,
            monitor.device_name,
            backend,
            monitor.resolved_dpi_x,
            monitor.resolved_dpi_y,
        )
        return CapturedMonitorFrame(
            monitor=monitor,
            image_bytes_bgra=bgra_bytes,
            width_px=width_px,
            height_px=height_px,
            backend=backend,
        )

    def capture_physical_rect(
        self,
        monitor: MonitorGeometry,
        local_rect: LogicalRect,
    ) -> CapturedRegion:
        frame = self.capture_monitor_frame(monitor)
        return crop_physical_rect(frame, local_rect)
