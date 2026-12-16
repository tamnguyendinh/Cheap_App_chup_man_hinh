"""Unit tests for 1:1 AnnotationCompositor, atomic PNG/JPG save, staging TTL, and ExportService."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import struct
import time

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage, QPainter

from quickcap.annotations.compositor import (
    AnnotationCompositor,
    compute_annotation_pixel_font_size,
    draw_annotation_item,
    logical_rect_to_physical_qrect,
    render_highlighter_subrect,
    render_mosaic_subrect,
)
from quickcap.annotations.models import (
    AnnotationStyle,
    ArrowAnnotation,
    EllipseAnnotation,
    HighlighterAnnotation,
    MosaicAnnotation,
    RectAnnotation,
    TextAnnotation,
)
from quickcap.app.config_store import ConfigStore
from quickcap.export.export_service import (
    ExportService,
    generate_default_filename,
    save_image_atomic,
)
from quickcap.export.staging_manager import StagingManager
from quickcap.i18n import set_language
from quickcap.platform_win import build_explorer_select_command, win_share
from quickcap.platform_win.clipboard_win import qimage_to_png_bytes
from quickcap.platform_win.types import (
    CapturedRegion,
    ChatTarget,
    LogicalRect,
    MonitorGeometry,
    PhysicalRect,
    compute_dots_per_meter,
    prepare_opaque_png_image,
)


def _make_sample_region(logical_w: int = 200, logical_h: int = 100, dpr: float = 1.5) -> CapturedRegion:
    phys_w = round(logical_w * dpr)
    phys_h = round(logical_h * dpr)
    # Solid white BGRA with alpha=0 to verify RGB32->ARGB32 conversion inside export pipeline too
    raw_bgra = bytes([255, 255, 255, 0]) * (phys_w * phys_h)
    mon = MonitorGeometry(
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
        device_pixel_ratio=dpr,
    )
    return CapturedRegion(
        monitor=mon,
        selection_local_logical=LogicalRect(10.0, 20.0, float(logical_w), float(logical_h)),
        selection_physical=PhysicalRect(15, 30, phys_w, phys_h),
        image_bytes_bgra=raw_bgra,
        width_px=phys_w,
        height_px=phys_h,
    )


def test_pixel_font_size_formula_consistent_across_scales() -> None:
    assert compute_annotation_pixel_font_size(18, 1.0) == 24
    assert compute_annotation_pixel_font_size(18, 1.5) == 36
    assert compute_annotation_pixel_font_size(14, 1.0) == 19


def test_compositor_renders_1_to_1_physical_without_mutating_base() -> None:
    region = _make_sample_region(logical_w=200, logical_h=100, dpr=1.5)
    base = region.to_qimage()
    assert (base.width(), base.height()) == (300, 150)

    style_red = AnnotationStyle(color_hex="#FF3B30", stroke_width=4, font_size=18)
    style_blue = AnnotationStyle(color_hex="#007AFF", stroke_width=4, font_size=18)
    items = [
        RectAnnotation(id="r1", style=style_red, x=20.0, y=20.0, width=60.0, height=40.0),
        EllipseAnnotation(id="e1", style=style_blue, x=100.0, y=10.0, width=60.0, height=60.0),
        ArrowAnnotation(id="a1", style=style_red, start_x=10.0, start_y=80.0, end_x=180.0, end_y=80.0),
        TextAnnotation(id="t1", style=style_blue, x=20.0, y=60.0, width=140.0, height=35.0, text="Test"),
    ]

    compositor = AnnotationCompositor()
    out = compositor.render(base, items, (200.0, 100.0))

    assert (out.width(), out.height()) == (300, 150)
    # Base image remains untouched solid white at rect top-left scaled pixel (30, 30)
    assert base.pixelColor(30, 30) == QColor(255, 255, 255, 255)
    # Composited image drew red rectangle at physical (30, 30)
    drawn = out.pixelColor(30, 30)
    assert drawn.red() > 200 and drawn.green() < 100 and drawn.blue() < 100
    # Arrow shaft midpoint at logical (90, 80) -> physical (135, 120) must be red
    arrow_px = out.pixelColor(135, 120)
    assert arrow_px.red() > 200 and arrow_px.blue() < 100


def test_atomic_save_png_and_jpg_and_filename_generation(tmp_path: Path) -> None:
    dt = datetime(2026, 12, 12, 20, 15, 30)
    assert generate_default_filename("png", dt) == "Capture_20261212_201530.png"
    assert generate_default_filename("jpeg", dt) == "Capture_20261212_201530.jpg"

    img = QImage(64, 48, QImage.Format.Format_ARGB32)
    img.fill(QColor("#34C759"))

    png_path = tmp_path / "shot.png"
    res_png = save_image_atomic(img, png_path)
    assert res_png.ok is True and res_png.file_path == png_path
    assert png_path.exists() and png_path.stat().st_size > 0
    assert list(tmp_path.glob("*.tmp")) == []

    reloaded_png = QImage(str(png_path))
    assert (reloaded_png.width(), reloaded_png.height()) == (64, 48)

    jpg_path = tmp_path / "shot.jpg"
    res_jpg = save_image_atomic(img, jpg_path, jpeg_quality=90)
    assert res_jpg.ok is True and res_jpg.file_path == jpg_path
    assert jpg_path.exists() and jpg_path.stat().st_size > 0
    assert list(tmp_path.glob("*.tmp")) == []

    null_res = save_image_atomic(QImage(), tmp_path / "bad.png")
    assert null_res.ok is False


def test_staging_manager_write_and_ttl_cleanup(tmp_path: Path) -> None:
    mgr = StagingManager(staging_dir=tmp_path / "staging", retention_hours=24)
    img = QImage(32, 32, QImage.Format.Format_ARGB32)
    img.fill(QColor("#007AFF"))

    fresh = mgr.write_staging_png(img)
    old = mgr.write_staging_png(img)
    assert fresh.exists() and old.exists() and fresh != old

    now = time.time()
    # Set old file mtime to 30 hours ago
    old_mtime = now - (30 * 3600)
    os.utime(old, (old_mtime, old_mtime))

    removed = mgr.cleanup_expired(now_epoch=now)
    assert removed == 1
    assert not old.exists()
    assert fresh.exists()


def test_export_service_chat_share_and_windows_fallback(tmp_path: Path) -> None:
    region = _make_sample_region()
    store = ConfigStore(tmp_path / "config.json")
    staging = StagingManager(tmp_path / "staging")
    compositor = AnnotationCompositor()

    clipboard_calls: list[Path | None] = []
    paste_calls: list[int] = []
    explorer_calls: list[Path] = []

    target = ChatTarget(
        hwnd=12345,
        pid=999,
        process_name="Zalo.exe",
        app_key="zalo",
        display_name="Zalo",
        window_title="Zalo",
        is_minimized=False,
    )

    # 1. auto_paste=False: copies & focuses, NEVER invokes paste sender
    svc = ExportService(
        config_store=store,
        staging_manager=staging,
        compositor=compositor,
        clipboard_writer=lambda img, p: (clipboard_calls.append(p) or True, ""),
        window_activator=lambda hwnd: (True, ""),
        paste_sender=lambda: (paste_calls.append(1) or True, ""),
        win_share_invoker=lambda hwnd, p: (False, "OWNER_WINDOW_HIDDEN"),
        explorer_revealer=lambda p: (explorer_calls.append(p) or True),
    )

    res_manual = svc.share_to_chat_target(region, [], target, auto_paste=False)
    assert res_manual.ok is True
    assert res_manual.method == "chat_target"
    assert len(clipboard_calls) == 1
    assert paste_calls == []

    # 2. auto_paste=True: invokes Ctrl+V-only paste sender
    res_auto = svc.share_to_chat_target(region, [], target, auto_paste=True)
    assert res_auto.ok is True
    assert res_auto.method == "chat_target_autopaste"
    assert len(paste_calls) == 1

    # 3. UIPI focus failure: does NOT invoke paste even if auto_paste=True, keeps clipboard success
    paste_calls.clear()
    svc_uipi = ExportService(
        config_store=store,
        staging_manager=staging,
        compositor=compositor,
        clipboard_writer=lambda img, p: (True, ""),
        window_activator=lambda hwnd: (False, "UIPI_OR_FOCUS_BLOCKED"),
        paste_sender=lambda: (paste_calls.append(1) or True, ""),
    )
    res_uipi = svc_uipi.share_to_chat_target(region, [], target, auto_paste=True)
    assert res_uipi.ok is True
    assert res_uipi.degraded_reason == "UIPI_OR_FOCUS_BLOCKED"
    assert paste_calls == []

    # 4. Windows Share fallback routes cleanly to Explorer /select
    res_win = svc.share_via_windows_sheet(region, [], owner_hwnd=0)
    assert res_win.ok is True
    assert res_win.method == "explorer_fallback"
    assert len(explorer_calls) == 1
    assert explorer_calls[0].exists()


def test_build_explorer_select_command_quotes_only_path_with_spaces_and_unicode() -> None:
    spaced = Path(r"C:\Users\TAM NGUYEN\AppData\Local\QuickCap\staging\ảnh chụp 01.png")
    cmd = build_explorer_select_command(spaced)
    assert cmd == f'explorer.exe /select,"{spaced.resolve()}"'
    assert cmd.startswith('explorer.exe /select,"')
    assert '"/select,' not in cmd


def test_reveal_file_in_explorer_prefers_shell_com_and_falls_back_to_raw_command(
    tmp_path: Path,
    monkeypatch,
) -> None:
    # 1. Missing file returns False without calling Shell COM or Popen
    missing = tmp_path / "TAM NGUYEN" / "missing.png"
    shell_calls: list[str] = []
    popen_calls: list[object] = []

    monkeypatch.setattr(win_share, "_reveal_via_shell_api", lambda p: (shell_calls.append(p) or True))
    monkeypatch.setattr(win_share.subprocess, "Popen", lambda arg: popen_calls.append(arg))
    assert win_share.reveal_file_in_explorer(missing) is False
    assert shell_calls == []
    assert popen_calls == []

    # 2. Existing file with spaces uses Shell COM primary path without spawning explorer.exe
    spaced_dir = tmp_path / "TAM NGUYEN" / "staging"
    spaced_dir.mkdir(parents=True, exist_ok=True)
    target = spaced_dir / "quickcap_sample 01.png"
    target.write_bytes(b"\x89PNG\r\n\x1a\n")

    assert win_share.reveal_file_in_explorer(target) is True
    assert shell_calls == [str(target.resolve())]
    assert popen_calls == []

    # 3. Shell COM failure falls back to raw explorer.exe /select,"<path>" string (NOT a list)
    monkeypatch.setattr(win_share, "_reveal_via_shell_api", lambda _p: False)
    assert win_share.reveal_file_in_explorer(target) is True
    assert len(popen_calls) == 1
    assert isinstance(popen_calls[0], str)
    assert popen_calls[0] == build_explorer_select_command(target)
    assert '"/select,' not in popen_calls[0]

    # 4. Fallback OSError returns False cleanly
    def _raise_oserror(_cmd):
        raise OSError("explorer missing")

    monkeypatch.setattr(win_share.subprocess, "Popen", _raise_oserror)
    assert win_share.reveal_file_in_explorer(target) is False


def test_compositor_highlighter_multiply_preserves_black_text_and_base_immutability() -> None:
    base = QImage(100, 60, QImage.Format.Format_ARGB32)
    base.fill(QColor(255, 255, 255, 255))
    # Draw crisp black pixels (simulating black text) inside the highlight area
    for x in range(25, 35):
        for y in range(20, 30):
            base.setPixelColor(x, y, QColor(0, 0, 0, 255))

    hl = HighlighterAnnotation(
        id="hl1", color_hex="#FFF100", x=20.0, y=15.0, width=50.0, height=30.0
    )
    compositor = AnnotationCompositor()
    out = compositor.render(base, [hl], (100.0, 60.0))

    # White background inside box becomes #FFF100 (255, 241, 0)
    bg_hl = out.pixelColor(50, 25)
    assert (bg_hl.red(), bg_hl.green(), bg_hl.blue(), bg_hl.alpha()) == (255, 241, 0, 255)
    # Black pixels inside box remain crisp #000000
    black_hl = out.pixelColor(30, 25)
    assert (black_hl.red(), black_hl.green(), black_hl.blue(), black_hl.alpha()) == (0, 0, 0, 255)
    # Outside box remains pure white
    outside = out.pixelColor(5, 5)
    assert (outside.red(), outside.green(), outside.blue()) == (255, 255, 255)
    # Base image remains completely untouched
    assert base.pixelColor(50, 25) == QColor(255, 255, 255, 255)

    # Exact bit-for-bit parity with render_highlighter_subrect helper
    sub_res = render_highlighter_subrect(base, hl, 1.0, 1.0)
    assert sub_res is not None
    clamped, sub_img = sub_res
    assert clamped == QRect(20, 15, 50, 30)
    assert sub_img == out.copy(clamped)


def test_compositor_mosaic_dpi_scaling_zero_bleed_clamping_and_parity() -> None:
    def _make_striped_image(w: int, h: int) -> QImage:
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        for y in range(h):
            for x in range(w):
                # High-frequency alternating black/white vertical stripes (2px period)
                c = QColor(0, 0, 0, 255) if (x % 2 == 0) else QColor(255, 255, 255, 255)
                img.setPixelColor(x, y, c)
        return img

    compositor = AnnotationCompositor()
    mosaic = MosaicAnnotation(id="m1", block_size=12, x=24.0, y=12.0, width=72.0, height=48.0)

    # 1. DPR 1.0 (120x80 logical == 120x80 physical)
    base_1x = _make_striped_image(120, 80)
    out_1x = compositor.render(base_1x, [mosaic], (120.0, 80.0))
    # Zero bleed outside rect
    for x in (0, 10, 23, 96, 119):
        assert out_1x.pixelColor(x, 20) == base_1x.pixelColor(x, 20)
    # Inside mosaic, stripes are averaged into uniform grey blocks (not pure 0/255 alternation)
    mid_px = out_1x.pixelColor(30, 30)
    assert 60 < mid_px.red() < 200
    # Exact parity with render_mosaic_subrect
    sub_1x = render_mosaic_subrect(base_1x, mosaic, 1.0, 1.0)
    assert sub_1x is not None
    assert sub_1x[1] == out_1x.copy(sub_1x[0])

    # 2. DPR 2.0 (120x80 logical == 240x160 physical)
    # At 2x DPR, block_size=12 logical -> 24px physical blocks (2x wider than 12px @ 1x DPR)
    base_2x = QImage(240, 160, QImage.Format.Format_ARGB32)
    for y in range(160):
        for x in range(240):
            c = QColor(255, 0, 0, 255) if ((x // 12) % 2 == 0) else QColor(0, 0, 255, 255)
            base_2x.setPixelColor(x, y, c)
    out_2x = compositor.render(base_2x, [mosaic], (120.0, 80.0))
    # Zero bleed outside physical rect [48..192, 24..120)
    assert out_2x.pixelColor(47, 50) == base_2x.pixelColor(47, 50)
    assert out_2x.pixelColor(192, 50) == base_2x.pixelColor(192, 50)
    # Within the first 24px physical block [48..72), pixels across the 12px boundary (50 vs 65)
    # collapse to identical quantized color!
    assert out_2x.pixelColor(50, 50) == out_2x.pixelColor(65, 50)
    # Exact parity with render_mosaic_subrect at 2x DPR
    sub_2x = render_mosaic_subrect(base_2x, mosaic, 2.0, 2.0)
    assert sub_2x is not None
    assert sub_2x[1] == out_2x.copy(sub_2x[0])

    # 3. Overflowing bounds and narrow 4px box execute cleanly without error
    narrow_overflow = MosaicAnnotation(id="m2", block_size=12, x=-10.0, y=5.0, width=14.0, height=4.0)
    out_narrow = compositor.render(base_1x, [narrow_overflow], (120.0, 80.0))
    assert not out_narrow.isNull()
    assert out_narrow.pixelColor(20, 5) == base_1x.pixelColor(20, 5)


def test_compositor_true_z_order_both_directions_and_zero_size_guard() -> None:
    # Zero-size guard prevents 1px stray strip on fractional coordinates
    assert (
        logical_rect_to_physical_qrect(10.3, 20.7, 0.0, 0.0, 1.5, 1.5, QRect(0, 0, 100, 100)).isEmpty()
        is True
    )
    assert (
        logical_rect_to_physical_qrect(10.0, 10.0, 20.0, 20.0, 0.0, 1.0, QRect(0, 0, 100, 100)).isEmpty()
        is True
    )

    base = QImage(120, 120, QImage.Format.Format_ARGB32)
    base.fill(QColor(255, 255, 255, 255))

    mosaic = MosaicAnnotation(id="m1", block_size=12, x=10.0, y=10.0, width=100.0, height=100.0)
    rect_red = RectAnnotation(
        id="r1",
        style=AnnotationStyle(color_hex="#FF3B30", stroke_width=4, font_size=18),
        x=30.0,
        y=30.0,
        width=60.0,
        height=60.0,
    )
    compositor = AnnotationCompositor()

    # Order 1: [Mosaic -> Red Rect] => Red Rect drawn on top stays razor-sharp #FF3B30
    out_rect_on_top = compositor.render(base, [mosaic, rect_red], (120.0, 120.0))
    px_sharp = out_rect_on_top.pixelColor(30, 60)
    assert px_sharp.red() >= 250 and px_sharp.green() <= 70 and px_sharp.blue() <= 60

    # Order 2: [Red Rect -> Mosaic] => Mosaic blurs the Red Rect stroke with surrounding white
    out_mosaic_on_top = compositor.render(base, [rect_red, mosaic], (120.0, 120.0))
    px_blurred = out_mosaic_on_top.pixelColor(30, 60)
    assert px_blurred.green() > 140 and px_blurred.blue() > 140

    # draw_annotation_item safely handles MosaicAnnotation & HighlighterAnnotation (no AttributeError)
    scratch = QImage(40, 40, QImage.Format.Format_ARGB32)
    scratch.fill(QColor(255, 255, 255, 255))
    p = QPainter(scratch)
    try:
        draw_annotation_item(p, mosaic, 1.0, 1.0)
        draw_annotation_item(
            p,
            HighlighterAnnotation("h1", "#FFF100", 5.0, 5.0, 10.0, 10.0),
            1.0,
            1.0,
        )
    finally:
        p.end()
    assert scratch.pixelColor(8, 8) == QColor(255, 241, 0, 255)


def test_export_service_english_messages_preserve_technical_degraded_reasons(tmp_path: Path) -> None:
    set_language("en")
    region = _make_sample_region()
    store = ConfigStore(tmp_path / "config.json")
    staging = StagingManager(tmp_path / "staging")
    compositor = AnnotationCompositor()

    null_res = save_image_atomic(QImage(), tmp_path / "empty.png")
    assert null_res.ok is False
    assert null_res.error_message == "Cannot save an empty image."

    target = ChatTarget(
        hwnd=12345,
        pid=999,
        process_name="Zalo.exe",
        app_key="zalo",
        display_name="Zalo",
        window_title="Zalo",
        is_minimized=False,
    )
    svc = ExportService(
        config_store=store,
        staging_manager=staging,
        compositor=compositor,
        clipboard_writer=lambda _img, _p: (True, ""),
        window_activator=lambda _hwnd: (False, "UIPI_OR_FOCUS_BLOCKED"),
        win_share_invoker=lambda _hwnd, _p: (False, "OWNER_WINDOW_HIDDEN"),
        explorer_revealer=lambda _p: True,
    )

    clip_res = svc.copy_to_clipboard(region, [])
    assert clip_res.ok is True
    assert clip_res.user_message == "Copied image to Clipboard"

    uipi_res = svc.share_to_chat_target(region, [], target, auto_paste=True)
    assert uipi_res.ok is True
    assert uipi_res.degraded_reason == "UIPI_OR_FOCUS_BLOCKED"
    assert "could not focus Zalo" in uipi_res.user_message

    win_res = svc.share_via_windows_sheet(region, [], owner_hwnd=0)
    assert win_res.ok is True
    assert win_res.degraded_reason == "OWNER_WINDOW_HIDDEN"
    assert win_res.user_message == "Copied image and opened file folder for sharing"


def _parse_png_ihdr_and_phys(png_bytes: bytes) -> tuple[int, int, tuple[int, int, int] | None]:
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    pos = 8
    bit_depth = -1
    color_type = -1
    phys: tuple[int, int, int] | None = None
    while pos + 8 <= len(png_bytes):
        length = struct.unpack_from(">I", png_bytes, pos)[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        data = png_bytes[pos + 8 : pos + 8 + length]
        if ctype == b"IHDR":
            bit_depth = data[8]
            color_type = data[9]
        elif ctype == b"pHYs" and length == 9:
            phys = struct.unpack(">IIB", data)
        pos += 12 + length
    return (bit_depth, color_type, phys)


def test_compositor_preserves_dpi_and_24bit_rgb_png_phys_metadata(tmp_path: Path) -> None:
    base = QImage(32, 24, QImage.Format.Format_ARGB32)
    base.fill(QColor(12, 34, 56, 255))
    dpm_120 = compute_dots_per_meter(120)
    assert dpm_120 == 4724
    base.setDotsPerMeterX(dpm_120)
    base.setDotsPerMeterY(dpm_120)

    compositor = AnnotationCompositor()
    # Both empty-items early return AND annotated path must preserve dotsPerMeterX/Y
    out_empty = compositor.render(base, [], (32.0, 24.0))
    assert (out_empty.dotsPerMeterX(), out_empty.dotsPerMeterY()) == (4724, 4724)

    rect = RectAnnotation(
        id="r_dpi",
        style=AnnotationStyle("#FF3B30", 2, 14),
        x=4.0,
        y=4.0,
        width=12.0,
        height=12.0,
    )
    out_annotated = compositor.render(base, [rect], (32.0, 24.0))
    assert (out_annotated.dotsPerMeterX(), out_annotated.dotsPerMeterY()) == (4724, 4724)

    rgb = prepare_opaque_png_image(out_annotated)
    assert rgb.format() == QImage.Format.Format_RGB888
    assert (rgb.dotsPerMeterX(), rgb.dotsPerMeterY()) == (4724, 4724)

    # 1. save_image_atomic PNG -> 24-bit RGB (colortype=2) + exact pHYs chunk
    png_path = tmp_path / "dpi_24bit.png"
    res = save_image_atomic(out_annotated, png_path)
    assert res.ok is True
    bd, ct, phys = _parse_png_ihdr_and_phys(png_path.read_bytes())
    assert (bd, ct) == (8, 2)
    assert phys == (4724, 4724, 1)

    # 2. StagingManager PNG -> 24-bit RGB (colortype=2) + exact pHYs chunk
    staging = StagingManager(tmp_path / "staging")
    staged = staging.write_staging_png(out_annotated)
    s_bd, s_ct, s_phys = _parse_png_ihdr_and_phys(staged.read_bytes())
    assert (s_bd, s_ct) == (8, 2)
    assert s_phys == (4724, 4724, 1)

    # 3. qimage_to_png_bytes -> 24-bit RGB (colortype=2) + exact pHYs chunk
    c_bd, c_ct, c_phys = _parse_png_ihdr_and_phys(qimage_to_png_bytes(out_annotated))
    assert (c_bd, c_ct) == (8, 2)
    assert c_phys == (4724, 4724, 1)

    # 4. save_image_atomic JPG uses QImageWriter with default quality 95
    jpg_path = tmp_path / "dpi_95.jpg"
    res_jpg = save_image_atomic(out_annotated, jpg_path)
    assert res_jpg.ok is True
    assert jpg_path.read_bytes().startswith(b"\xff\xd8\xff")


def test_export_service_file_only_routing_and_fallbacks(tmp_path: Path) -> None:
    region = _make_sample_region()
    store = ConfigStore(tmp_path / "config.json")
    staging = StagingManager(tmp_path / "staging")
    compositor = AnnotationCompositor()
    target = ChatTarget(
        hwnd=5555,
        pid=111,
        process_name="Telegram.exe",
        app_key="telegram",
        display_name="Telegram",
        window_title="Telegram",
        is_minimized=False,
    )

    full_calls: list[Path | None] = []
    file_only_calls: list[Path] = []

    # 1. prefer_original_file=True invokes file_clipboard_writer ONLY
    svc = ExportService(
        config_store=store,
        staging_manager=staging,
        compositor=compositor,
        clipboard_writer=lambda _img, p: (full_calls.append(p) or True, ""),
        file_clipboard_writer=lambda p: (file_only_calls.append(p) or True, ""),
        window_activator=lambda _hwnd: (True, ""),
        paste_sender=lambda: (True, ""),
    )
    res_file = svc.share_to_chat_target(
        region, [], target, auto_paste=False, prefer_original_file=True
    )
    assert res_file.ok is True
    assert len(file_only_calls) == 1 and file_only_calls[0].exists()
    assert full_calls == []

    # 2. prefer_original_file=False invokes full clipboard_writer directly
    res_full = svc.share_to_chat_target(
        region, [], target, auto_paste=False, prefer_original_file=False
    )
    assert res_full.ok is True
    assert len(file_only_calls) == 1
    assert len(full_calls) == 1 and full_calls[0] is not None

    # 3. file_clipboard_writer failure automatically falls back to full clipboard_writer
    full_calls.clear()
    svc_fallback = ExportService(
        config_store=store,
        staging_manager=staging,
        compositor=compositor,
        clipboard_writer=lambda _img, p: (full_calls.append(p) or True, ""),
        file_clipboard_writer=lambda _p: (False, "FILE_ONLY_ERR"),
        window_activator=lambda _hwnd: (True, ""),
    )
    res_fb = svc_fallback.share_to_chat_target(
        region, [], target, auto_paste=False, prefer_original_file=True
    )
    assert res_fb.ok is True
    assert len(full_calls) == 1 and full_calls[0] is not None

    # 4. Staging PNG OSError falls back cleanly to full clipboard_writer(final_image, None)
    class _BrokenStaging(StagingManager):
        def write_staging_png(self, image: QImage) -> Path:
            raise OSError("disk full")

    full_calls.clear()
    file_only_calls.clear()
    svc_broken_staging = ExportService(
        config_store=store,
        staging_manager=_BrokenStaging(tmp_path / "broken_staging"),
        compositor=compositor,
        clipboard_writer=lambda _img, p: (full_calls.append(p) or True, ""),
        file_clipboard_writer=lambda p: (file_only_calls.append(p) or True, ""),
        window_activator=lambda _hwnd: (True, ""),
    )
    res_bs = svc_broken_staging.share_to_chat_target(
        region, [], target, auto_paste=False, prefer_original_file=True
    )
    assert res_bs.ok is True
    assert file_only_calls == []
    assert full_calls == [None]

    # 5. Injecting ONLY clipboard_writer keeps _file_clipboard_writer=None (never touches OS clipboard)
    svc_test_isolated = ExportService(
        config_store=store,
        staging_manager=staging,
        compositor=compositor,
        clipboard_writer=lambda _img, p: (full_calls.append(p) or True, ""),
        window_activator=lambda _hwnd: (True, ""),
    )
    assert svc_test_isolated._file_clipboard_writer is None
