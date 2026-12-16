"""Unit tests for multi-monitor negative coordinates, mixed DPI mapping, MONITORINFOEXW, and RGB32->ARGB32."""

from __future__ import annotations

import ctypes
from types import SimpleNamespace

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage

from quickcap.platform_win.display_capture import (
    DEVMODEW,
    MONITORINFOEXW,
    PhysicalMonitorInfo,
    crop_physical_rect,
    local_logical_to_physical_rect,
    match_qscreens_to_monitors,
    snap_logical_rect_to_physical_grid,
)
from quickcap.platform_win.types import (
    CapturedMonitorFrame,
    CapturedRegion,
    LogicalRect,
    MonitorGeometry,
    PhysicalRect,
    compute_dots_per_meter,
)


def test_monitorinfoexw_struct_size_is_104_bytes() -> None:
    assert ctypes.sizeof(MONITORINFOEXW) == 104
    assert ctypes.sizeof(DEVMODEW) == 220
    assert compute_dots_per_meter(96) == 3780
    assert compute_dots_per_meter(120) == 4724
    assert compute_dots_per_meter(144) == 5669
    assert compute_dots_per_meter(192) == 7559


def test_mixed_dpi_primary_and_negative_secondary_mapping() -> None:
    # Secondary monitor on left: negative physical origin (-1920, 0), 100% DPI
    left_mon = MonitorGeometry(
        device_name=r"\\.\DISPLAY2",
        screen_index=1,
        logical_x=-1920,
        logical_y=0,
        logical_width=1920,
        logical_height=1080,
        physical_left=-1920,
        physical_top=0,
        physical_width=1920,
        physical_height=1080,
        device_pixel_ratio=1.0,
    )
    phys_left = local_logical_to_physical_rect(
        left_mon, LogicalRect(x=100.0, y=50.0, width=400.0, height=300.0)
    )
    assert phys_left == PhysicalRect(left=-1820, top=50, width=400, height=300)

    # Primary monitor at (0, 0) scaled 150%: logical 1280x720 -> physical 1920x1080
    primary_mon = MonitorGeometry(
        device_name=r"\\.\DISPLAY1",
        screen_index=0,
        logical_x=0,
        logical_y=0,
        logical_width=1280,
        logical_height=720,
        physical_left=0,
        physical_top=0,
        physical_width=1920,
        physical_height=1080,
        device_pixel_ratio=1.5,
    )
    phys_primary = local_logical_to_physical_rect(
        primary_mon, LogicalRect(x=100.0, y=200.0, width=200.0, height=100.0)
    )
    assert phys_primary == PhysicalRect(left=150, top=300, width=300, height=150)

    # Reverse drag and out-of-bounds clamping
    clamped = local_logical_to_physical_rect(
        primary_mon, LogicalRect(x=1300.0, y=750.0, width=-150.0, height=-100.0)
    )
    assert clamped.left == 1725
    assert clamped.top == 975
    assert clamped.right == 1920
    assert clamped.bottom == 1080


def test_match_qscreens_to_monitors_by_device_name() -> None:
    fake_screens = [
        SimpleNamespace(
            name=lambda: r"\\.\DISPLAY1",
            geometry=lambda: QRect(0, 0, 1280, 720),
            devicePixelRatio=lambda: 1.5,
        ),
        SimpleNamespace(
            name=lambda: r"\\.\DISPLAY2",
            geometry=lambda: QRect(-1920, 0, 1920, 1080),
            devicePixelRatio=lambda: 1.0,
        ),
    ]
    phys = [
        (r"\\.\DISPLAY2", -1920, 0, 1920, 1080),
        (r"\\.\DISPLAY1", 0, 0, 1920, 1080),
    ]
    matched = match_qscreens_to_monitors(fake_screens, physical_monitors=phys)  # type: ignore[arg-type]
    assert len(matched) == 2
    assert matched[0].device_name == r"\\.\DISPLAY1"
    assert matched[0].physical_width == 1920
    assert matched[1].device_name == r"\\.\DISPLAY2"
    assert matched[1].physical_left == -1920


def test_captured_region_to_qimage_forces_opaque_alpha_from_zero_alpha_bgra() -> None:
    mon = MonitorGeometry(
        device_name=r"\\.\DISPLAY1",
        screen_index=0,
        logical_x=0,
        logical_y=0,
        logical_width=2,
        logical_height=1,
        physical_left=0,
        physical_top=0,
        physical_width=2,
        physical_height=1,
        device_pixel_ratio=1.0,
    )
    # 2 pixels in BGRA with alpha=0x00 (typical BitBlt/mss artifact):
    # pixel 0: B=10, G=20, R=240, A=0 -> must become (240, 20, 10, 255)
    # pixel 1: B=200, G=150, R=30, A=0 -> must become (30, 150, 200, 255)
    raw_bgra = bytes([10, 20, 240, 0, 200, 150, 30, 0])
    region = CapturedRegion(
        monitor=mon,
        selection_local_logical=LogicalRect(0, 0, 2, 1),
        selection_physical=PhysicalRect(0, 0, 2, 1),
        image_bytes_bgra=raw_bgra,
        width_px=2,
        height_px=1,
    )
    img = region.to_qimage()
    assert img.format() == QImage.Format.Format_ARGB32
    assert img.pixelColor(0, 0) == QColor(240, 20, 10, 255)
    assert img.pixelColor(1, 0) == QColor(30, 150, 200, 255)
    assert img.dotsPerMeterX() == 3780
    assert img.dotsPerMeterY() == 3780


def test_match_qscreens_deterministic_hmonitor_with_edid_names_and_unscaled_origin() -> None:
    # Mirrors real mixed-DPI 3-monitor hardware where QScreen.name() returns EDID labels
    fake_screens = [
        SimpleNamespace(
            name=lambda: "Android TV",
            geometry=lambda: QRect(0, 0, 1536, 864),
            devicePixelRatio=lambda: 1.25,
        ),
        SimpleNamespace(
            name=lambda: "HDMI",
            geometry=lambda: QRect(-1440, 0, 1440, 900),
            devicePixelRatio=lambda: 1.0,
        ),
        SimpleNamespace(
            name=lambda: "2070W",
            geometry=lambda: QRect(1920, 0, 1600, 900),
            devicePixelRatio=lambda: 1.0,
        ),
    ]
    detailed = [
        PhysicalMonitorInfo(r"\\.\DISPLAY2", 2002, -1440, 0, 1440, 900, 96, 96, rotation=1),
        PhysicalMonitorInfo(r"\\.\DISPLAY5", 2005, 1920, 0, 1600, 900, 96, 96, rotation=2),
        PhysicalMonitorInfo(r"\\.\DISPLAY1", 2001, 0, 0, 1920, 1080, 120, 120, rotation=1),
    ]

    probed_points: list[tuple[int, int]] = []

    def _fake_monitor_from_point(px: int, py: int) -> int:
        probed_points.append((px, py))
        for m in detailed:
            if m.left <= px < m.left + m.width and m.top <= py < m.top + m.height:
                return m.hmonitor
        return 0

    matched = match_qscreens_to_monitors(
        fake_screens,  # type: ignore[arg-type]
        detailed_monitors=detailed,
        monitor_from_point_fn=_fake_monitor_from_point,
    )
    assert len(matched) == 3
    # Center probes use unscaled physical origin (geom.x(), geom.y()) + round(size * dpr) // 2
    assert probed_points == [(960, 540), (-720, 450), (2720, 450)]
    assert matched[0].device_name == r"\\.\DISPLAY1"
    assert matched[0].hmonitor == 2001
    assert (matched[0].effective_dpi_x, matched[0].effective_dpi_y) == (120, 120)
    assert matched[1].device_name == r"\\.\DISPLAY2"
    assert matched[1].physical_left == -1440
    assert matched[2].device_name == r"\\.\DISPLAY5"
    assert matched[2].physical_left == 1920
    assert matched[2].rotation == 2

    # Fallback when physical list is empty must NOT multiply geom.x()/geom.y() by dpr
    fallback_screen = SimpleNamespace(
        name=lambda: "Unmatched Display",
        geometry=lambda: QRect(1920, 100, 1536, 864),
        devicePixelRatio=lambda: 1.25,
    )
    unmatched = match_qscreens_to_monitors([fallback_screen], physical_monitors=[])  # type: ignore[arg-type]
    assert unmatched[0].physical_left == 1920
    assert unmatched[0].physical_top == 100
    assert (unmatched[0].physical_width, unmatched[0].physical_height) == (1920, 1080)


def test_snap_logical_rect_and_crop_physical_rect_bit_exact_and_dpi_metadata() -> None:
    mon_125 = MonitorGeometry(
        device_name=r"\\.\DISPLAY1",
        screen_index=0,
        logical_x=0,
        logical_y=0,
        logical_width=16,
        logical_height=8,
        physical_left=100,
        physical_top=200,
        physical_width=20,
        physical_height=10,
        device_pixel_ratio=1.25,
        hmonitor=500,
        effective_dpi_x=120,
        effective_dpi_y=120,
    )
    # Fill 20x10 frame where pixel (x, y) has B=x, G=y, R=(x+y), A=0 (alpha=0 tests RGB32 opacity)
    buf = bytearray(20 * 10 * 4)
    for y in range(10):
        for x in range(20):
            off = (y * 20 + x) * 4
            buf[off : off + 4] = bytes([x, y, x + y, 0])
    frame = CapturedMonitorFrame(
        monitor=mon_125,
        image_bytes_bgra=bytes(buf),
        width_px=20,
        height_px=10,
        backend="dxgi_sdr",
    )

    frame_img = frame.to_qimage()
    assert (frame_img.dotsPerMeterX(), frame_img.dotsPerMeterY()) == (4724, 4724)

    # Fractional logical rect snaps cleanly onto physical integer grid
    raw_sel = LogicalRect(x=3.0, y=1.0, width=7.0, height=5.0)
    snapped, phys = snap_logical_rect_to_physical_grid(mon_125, raw_sel)
    assert phys == PhysicalRect(left=104, top=201, width=8, height=7)
    assert snapped.x * 1.25 == 4.0
    assert snapped.y * 1.25 == 1.0
    assert snapped.width * 1.25 == 8.0
    assert snapped.height * 1.25 == 7.0

    region = crop_physical_rect(frame, raw_sel)
    assert region.backend == "dxgi_sdr"
    assert region.selection_local_logical == snapped
    assert region.selection_physical == phys
    assert (region.width_px, region.height_px) == (8, 7)

    reg_img = region.to_qimage()
    assert (reg_img.dotsPerMeterX(), reg_img.dotsPerMeterY()) == (4724, 4724)
    # Top-left of cropped region corresponds to physical frame pixel (4, 1)
    assert reg_img.pixelColor(0, 0) == QColor(5, 1, 4, 255)
    # Bottom-right corresponds to physical frame pixel (11, 7)
    assert reg_img.pixelColor(7, 6) == QColor(18, 7, 11, 255)
