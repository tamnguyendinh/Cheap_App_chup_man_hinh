"""Unit tests for pure-ctypes DXGI Desktop Duplication math, LUTs, rotation, and GDI fallback."""

from __future__ import annotations

import ast
import ctypes
from pathlib import Path
import struct

import pytest

from quickcap.platform_win import display_capture as display_capture_mod
from quickcap.platform_win.display_capture import DisplayCaptureService
from quickcap.platform_win.dxgi_capture import (
    D3D11_MAPPED_SUBRESOURCE,
    D3D11_TEXTURE2D_DESC,
    DISPLAYCONFIG_MODE_INFO,
    DISPLAYCONFIG_PATH_INFO,
    DISPLAYCONFIG_SDR_WHITE_LEVEL,
    DISPLAYCONFIG_SOURCE_DEVICE_NAME,
    DXGI_MODE_ROTATION_IDENTITY,
    DXGI_MODE_ROTATION_ROTATE90,
    DXGI_MODE_ROTATION_ROTATE180,
    DXGI_MODE_ROTATION_ROTATE270,
    DXGI_OUTDUPL_DESC,
    DXGI_OUTDUPL_FRAME_INFO,
    DXGI_OUTPUT_DESC1,
    DxgiCaptureUnavailableError,
    build_fp16_scrgb_to_srgb_lut,
    build_pq10_to_srgb_lut,
    convert_fp16_rgba_rows_to_bgra,
    convert_r10g10b10a2_rows_to_bgra,
    resolve_and_apply_dxgi_rotation,
    unpack_bgra8_rows,
    unrotate_bgra_buffer,
)
from quickcap.platform_win.types import MonitorGeometry


def _f16_bits(val: float) -> int:
    return struct.unpack("<H", struct.pack("<e", val))[0]


def test_dxgi_com_and_displayconfig_struct_sizes_and_zero_qtwidgets_import() -> None:
    assert ctypes.sizeof(DXGI_OUTDUPL_DESC) == 36
    assert ctypes.sizeof(DXGI_OUTDUPL_FRAME_INFO) == 48
    assert ctypes.sizeof(DXGI_OUTPUT_DESC1) == 152
    assert ctypes.sizeof(D3D11_TEXTURE2D_DESC) == 44
    assert ctypes.sizeof(D3D11_MAPPED_SUBRESOURCE) == 16
    assert ctypes.sizeof(DISPLAYCONFIG_PATH_INFO) == 72
    assert ctypes.sizeof(DISPLAYCONFIG_MODE_INFO) == 64
    assert ctypes.sizeof(DISPLAYCONFIG_SOURCE_DEVICE_NAME) == 84
    assert ctypes.sizeof(DISPLAYCONFIG_SDR_WHITE_LEVEL) == 24

    # Enforce strict ownership boundary: dxgi_capture.py must NEVER import QtWidgets
    src_path = Path(__file__).resolve().parents[2] / "src/quickcap/platform_win/dxgi_capture.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "QtWidgets" not in alias.name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert "QtWidgets" not in mod
            for alias in node.names:
                assert alias.name != "QtWidgets"


def test_fp16_scrgb_lut_preserves_sdr_identity_clamps_hdr_and_hits_cache() -> None:
    build_fp16_scrgb_to_srgb_lut.cache_clear()  # type: ignore[attr-defined]

    # At 80 nits SDR white, scale = 1.0 -> linear 1.0 maps strictly to sRGB 255 (no darkening)
    lut_80 = build_fp16_scrgb_to_srgb_lut(80.0)
    assert len(lut_80) == 65536
    assert lut_80[_f16_bits(0.0)] == 0
    assert lut_80[_f16_bits(1.0)] == 255
    assert lut_80[_f16_bits(0.5)] == 188  # IEC 61966-2-1 sRGB(0.5) = 0.73536 * 255 = 188
    assert lut_80[_f16_bits(4.0)] == 255  # HDR > 1.0 never overflows
    assert lut_80[0x7C00] == 255          # +Inf -> 255
    assert lut_80[0x7E00] == 0            # +NaN -> 0
    assert lut_80[_f16_bits(-0.5)] == 0   # negative -> 0

    # At 200 nits SDR white, Windows scRGB SDR white is 200/80 = 2.5 -> must map strictly to 255
    lut_200 = build_fp16_scrgb_to_srgb_lut(200.0)
    assert lut_200[_f16_bits(0.0)] == 0
    assert lut_200[_f16_bits(2.5)] == 255
    assert lut_200[_f16_bits(1.25)] == 188  # 0.5 normalized SDR linear -> 188
    assert lut_200[_f16_bits(12.0)] == 255

    # Cache hit on identical or rounded-equivalent white level
    lut_200_again = build_fp16_scrgb_to_srgb_lut(200.001)
    assert lut_200_again is lut_200
    assert build_fp16_scrgb_to_srgb_lut.cache_info().hits >= 1  # type: ignore[attr-defined]


def test_pq10_lut_monotonic_sdr_white_and_cache_hit() -> None:
    build_pq10_to_srgb_lut.cache_clear()  # type: ignore[attr-defined]
    lut = build_pq10_to_srgb_lut(200.0)
    assert len(lut) == 1024
    assert lut[0] == 0
    assert lut[1023] == 255
    # ST.2084 code ~594 corresponds to 200 nits (SDR white -> 255)
    assert lut[600] == 255
    assert all(lut[i] <= lut[i + 1] for i in range(1023))

    lut_again = build_pq10_to_srgb_lut(200.0)
    assert lut_again is lut
    assert build_pq10_to_srgb_lut.cache_info().hits >= 1  # type: ignore[attr-defined]


def test_convert_fp16_rgba_rows_with_padded_row_pitch() -> None:
    # 2x2 image, 8 bytes/pixel => 16 bytes payload/row, padded to row_pitch=22 bytes (+6 garbage bytes)
    row0 = struct.pack("<8e", 2.5, 0.0, 1.25, 0.0, 0.0, 2.5, 0.0, 0.5) + b"\xAA\xBB\xCC\xDD\xEE\xFF"
    row1 = struct.pack("<8e", 0.0, 0.0, 2.5, 1.0, 6.0, 6.0, 6.0, 0.0) + b"\x11\x22\x33\x44\x55\x66"
    raw = row0 + row1

    bgra = convert_fp16_rgba_rows_to_bgra(raw, width=2, height=2, row_pitch=22, sdr_white_nits=200.0)
    assert len(bgra) == 2 * 2 * 4

    # (0, 0): R=2.5->255, G=0->0, B=1.25->188, A=255 -> BGRA = (188, 0, 255, 255)
    assert tuple(bgra[0:4]) == (188, 0, 255, 255)
    # (1, 0): R=0->0, G=2.5->255, B=0->0, A=255 -> BGRA = (0, 255, 0, 255)
    assert tuple(bgra[4:8]) == (0, 255, 0, 255)
    # (0, 1): R=0, G=0, B=2.5->255 -> BGRA = (255, 0, 0, 255)
    assert tuple(bgra[8:12]) == (255, 0, 0, 255)
    # (1, 1): HDR 6.0 -> clamped white (255, 255, 255, 255)
    assert tuple(bgra[12:16]) == (255, 255, 255, 255)


def test_convert_r10g10b10a2_sdr_and_pq_hdr_with_padded_row_pitch() -> None:
    def _pack10(r: int, g: int, b: int, a: int = 3) -> int:
        return (r & 0x3FF) | ((g & 0x3FF) << 10) | ((b & 0x3FF) << 20) | ((a & 0x3) << 30)

    # 2x2 image, 4 bytes/pixel => 8 bytes/row, padded to row_pitch=14 bytes (+6 garbage bytes)
    row0 = struct.pack("<2I", _pack10(1023, 0, 512), _pack10(0, 1023, 0)) + b"\x99" * 6
    row1 = struct.pack("<2I", _pack10(0, 0, 1023), _pack10(600, 600, 600)) + b"\x77" * 6
    raw = row0 + row1

    sdr = convert_r10g10b10a2_rows_to_bgra(raw, width=2, height=2, row_pitch=14, is_pq_hdr=False)
    assert len(sdr) == 16
    assert tuple(sdr[0:4]) == (128, 0, 255, 255)
    assert tuple(sdr[4:8]) == (0, 255, 0, 255)
    assert tuple(sdr[8:12]) == (255, 0, 0, 255)
    assert sdr[15] == 255

    pq = convert_r10g10b10a2_rows_to_bgra(
        raw, width=2, height=2, row_pitch=14, is_pq_hdr=True, sdr_white_nits=200.0
    )
    assert len(pq) == 16
    # Code 600 at 200 nits white level -> pure white (255, 255, 255, 255)
    assert tuple(pq[12:16]) == (255, 255, 255, 255)
    assert pq[3] == 255 and pq[7] == 255 and pq[11] == 255


def test_unpack_bgra8_rows_tight_and_padded() -> None:
    p0 = bytes([1, 2, 3, 255])
    p1 = bytes([4, 5, 6, 255])
    p2 = bytes([7, 8, 9, 255])
    p3 = bytes([10, 11, 12, 255])

    tight = p0 + p1 + p2 + p3
    assert unpack_bgra8_rows(tight, width=2, height=2, row_pitch=8) == tight

    padded = p0 + p1 + b"\xEE\xEE\xEE\xEE" + p2 + p3 + b"\xDD\xDD\xDD\xDD"
    assert unpack_bgra8_rows(padded, width=2, height=2, row_pitch=12) == tight


def test_dxgi_converters_accept_ctypes_ubyte_memoryview_tight_and_padded_pitch() -> None:
    def _ctypes_ubyte_mv(payload: bytes) -> memoryview:
        arr = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
        raw_mv = memoryview(arr)
        assert raw_mv.format == "<B"
        return raw_mv

    # 1) FP16 (DXGI_FORMAT_R16G16B16A16_FLOAT): tight (row_pitch == width * 8 == 16) and padded (22)
    fp16_row0 = struct.pack("<8e", 2.5, 0.0, 1.25, 0.0, 0.0, 2.5, 0.0, 0.5)
    fp16_row1 = struct.pack("<8e", 0.0, 0.0, 2.5, 1.0, 6.0, 6.0, 6.0, 0.0)
    fp16_tight_mv = _ctypes_ubyte_mv(fp16_row0 + fp16_row1)
    fp16_padded_mv = _ctypes_ubyte_mv(
        fp16_row0 + b"\xAA\xBB\xCC\xDD\xEE\xFF" + fp16_row1 + b"\x11\x22\x33\x44\x55\x66"
    )

    fp16_tight_bgra = convert_fp16_rgba_rows_to_bgra(
        fp16_tight_mv, width=2, height=2, row_pitch=16, sdr_white_nits=200.0
    )
    fp16_padded_bgra = convert_fp16_rgba_rows_to_bgra(
        fp16_padded_mv, width=2, height=2, row_pitch=22, sdr_white_nits=200.0
    )
    assert len(fp16_tight_bgra) == 16
    assert tuple(fp16_tight_bgra[0:4]) == (188, 0, 255, 255)
    assert tuple(fp16_tight_bgra[4:8]) == (0, 255, 0, 255)
    assert tuple(fp16_tight_bgra[8:12]) == (255, 0, 0, 255)
    assert tuple(fp16_tight_bgra[12:16]) == (255, 255, 255, 255)
    assert fp16_tight_bgra == fp16_padded_bgra

    # 2) R10G10B10A2 (SDR & PQ10 HDR): tight (row_pitch == width * 4 == 8) and padded (14)
    def _pack10(r: int, g: int, b: int, a: int = 3) -> int:
        return (r & 0x3FF) | ((g & 0x3FF) << 10) | ((b & 0x3FF) << 20) | ((a & 0x3) << 30)

    r10_row0 = struct.pack("<2I", _pack10(1023, 0, 512), _pack10(0, 1023, 0))
    r10_row1 = struct.pack("<2I", _pack10(0, 0, 1023), _pack10(600, 600, 600))
    r10_tight_mv = _ctypes_ubyte_mv(r10_row0 + r10_row1)
    r10_padded_mv = _ctypes_ubyte_mv(r10_row0 + b"\x99" * 6 + r10_row1 + b"\x77" * 6)

    r10_sdr_tight = convert_r10g10b10a2_rows_to_bgra(
        r10_tight_mv, width=2, height=2, row_pitch=8, is_pq_hdr=False
    )
    r10_sdr_padded = convert_r10g10b10a2_rows_to_bgra(
        r10_padded_mv, width=2, height=2, row_pitch=14, is_pq_hdr=False
    )
    assert len(r10_sdr_tight) == 16
    assert tuple(r10_sdr_tight[0:4]) == (128, 0, 255, 255)
    assert tuple(r10_sdr_tight[4:8]) == (0, 255, 0, 255)
    assert tuple(r10_sdr_tight[8:12]) == (255, 0, 0, 255)
    assert r10_sdr_tight[15] == 255
    assert r10_sdr_tight == r10_sdr_padded

    r10_pq_tight = convert_r10g10b10a2_rows_to_bgra(
        r10_tight_mv, width=2, height=2, row_pitch=8, is_pq_hdr=True, sdr_white_nits=200.0
    )
    r10_pq_padded = convert_r10g10b10a2_rows_to_bgra(
        r10_padded_mv, width=2, height=2, row_pitch=14, is_pq_hdr=True, sdr_white_nits=200.0
    )
    assert len(r10_pq_tight) == 16
    assert tuple(r10_pq_tight[12:16]) == (255, 255, 255, 255)
    assert r10_pq_tight[3] == 255 and r10_pq_tight[7] == 255 and r10_pq_tight[11] == 255
    assert r10_pq_tight == r10_pq_padded

    # 3) BGRA8: tight (8), padded (12) via ctypes.c_ubyte memoryview, plus c_uint32 byte-length normalization
    bgra_row0 = bytes([1, 2, 3, 255, 4, 5, 6, 255])
    bgra_row1 = bytes([7, 8, 9, 255, 10, 11, 12, 255])
    bgra_tight = bgra_row0 + bgra_row1
    bgra_tight_mv = _ctypes_ubyte_mv(bgra_tight)
    bgra_padded_mv = _ctypes_ubyte_mv(
        bgra_row0 + b"\xEE\xEE\xEE\xEE" + bgra_row1 + b"\xDD\xDD\xDD\xDD"
    )
    assert unpack_bgra8_rows(bgra_tight_mv, width=2, height=2, row_pitch=8) == bgra_tight
    assert unpack_bgra8_rows(bgra_padded_mv, width=2, height=2, row_pitch=12) == bgra_tight

    bgra_u32_mv = memoryview((ctypes.c_uint32 * 4).from_buffer_copy(bgra_tight))
    assert unpack_bgra8_rows(bgra_u32_mv, width=2, height=2, row_pitch=8) == bgra_tight


def test_unrotate_bgra_buffer_bit_exact_all_angles_and_double_rotation_guard() -> None:
    # 3x2 distinct pixels (B, G, R, A=255):
    # row 0: (0,0)=A, (1,0)=B, (2,0)=C
    # row 1: (0,1)=D, (1,1)=E, (2,1)=F
    pixels = {
        (0, 0): bytes([10, 20, 30, 255]),
        (1, 0): bytes([40, 50, 60, 255]),
        (2, 0): bytes([70, 80, 90, 255]),
        (0, 1): bytes([110, 120, 130, 255]),
        (1, 1): bytes([140, 150, 160, 255]),
        (2, 1): bytes([170, 180, 190, 255]),
    }
    src = b"".join(pixels[(x, y)] for y in range(2) for x in range(3))

    def _px(buf: bytes, w: int, x: int, y: int) -> bytes:
        off = (y * w + x) * 4
        return buf[off : off + 4]

    # IDENTITY (1)
    id_buf, id_w, id_h = unrotate_bgra_buffer(src, 3, 2, DXGI_MODE_ROTATION_IDENTITY)
    assert (id_w, id_h) == (3, 2) and id_buf == src

    # ROTATE90 CW (2): 3x2 -> 2x3, (x, y) -> (height - 1 - y, x) so (0, 0) -> (1, 0)
    r90_buf, r90_w, r90_h = unrotate_bgra_buffer(src, 3, 2, DXGI_MODE_ROTATION_ROTATE90)
    assert (r90_w, r90_h) == (2, 3)
    for (x, y), expected in pixels.items():
        assert _px(r90_buf, r90_w, 2 - 1 - y, x) == expected

    # ROTATE180 (3): 3x2 -> 3x2, (x, y) -> (width - 1 - x, height - 1 - y)
    r180_buf, r180_w, r180_h = unrotate_bgra_buffer(src, 3, 2, DXGI_MODE_ROTATION_ROTATE180)
    assert (r180_w, r180_h) == (3, 2)
    for (x, y), expected in pixels.items():
        assert _px(r180_buf, r180_w, 3 - 1 - x, 2 - 1 - y) == expected

    # ROTATE270 (4): 3x2 -> 2x3, (x, y) -> (y, width - 1 - x) so (0, 0) -> (0, 2)
    r270_buf, r270_w, r270_h = unrotate_bgra_buffer(src, 3, 2, DXGI_MODE_ROTATION_ROTATE270)
    assert (r270_w, r270_h) == (2, 3)
    for (x, y), expected in pixels.items():
        assert _px(r270_buf, r270_w, y, 3 - 1 - x) == expected

    # Double-rotation guard:
    # 1) Driver returns unrotated 3x2 on portrait 2x3 monitor -> rotates to 2x3
    applied, aw, ah = resolve_and_apply_dxgi_rotation(
        src, 3, 2, DXGI_MODE_ROTATION_ROTATE90, monitor_width=2, monitor_height=3
    )
    assert (aw, ah) == (2, 3) and applied == r90_buf

    # 2) Driver ALREADY rotated frame to 2x3 on portrait 2x3 monitor -> MUST NOT rotate again
    kept, kw, kh = resolve_and_apply_dxgi_rotation(
        r90_buf, 2, 3, DXGI_MODE_ROTATION_ROTATE90, monitor_width=2, monitor_height=3
    )
    assert (kw, kh) == (2, 3) and kept == r90_buf

    # 3) Dimension mismatch after rotation raises DxgiCaptureUnavailableError (triggers GDI fallback)
    with pytest.raises(DxgiCaptureUnavailableError):
        resolve_and_apply_dxgi_rotation(
            src, 3, 2, DXGI_MODE_ROTATION_IDENTITY, monitor_width=10, monitor_height=10
        )


def test_display_capture_service_per_monitor_dxgi_to_mss_to_bitblt_fallback(monkeypatch) -> None:
    mon_a = MonitorGeometry(
        device_name=r"\\.\DISPLAY1",
        screen_index=0,
        logical_x=0,
        logical_y=0,
        logical_width=4,
        logical_height=2,
        physical_left=0,
        physical_top=0,
        physical_width=4,
        physical_height=2,
        device_pixel_ratio=1.0,
        hmonitor=101,
        effective_dpi_x=96,
        effective_dpi_y=96,
    )
    mon_b = MonitorGeometry(
        device_name=r"\\.\DISPLAY5",
        screen_index=1,
        logical_x=4,
        logical_y=0,
        logical_width=4,
        logical_height=2,
        physical_left=4,
        physical_top=0,
        physical_width=4,
        physical_height=2,
        device_pixel_ratio=1.0,
        hmonitor=102,
        effective_dpi_x=96,
        effective_dpi_y=96,
    )

    dxgi_pixels = bytes([10, 20, 30, 255]) * 8
    mss_pixels = bytes([40, 50, 60, 255]) * 8
    gdi_pixels = bytes([70, 80, 90, 255]) * 8

    class _FakeDxgi:
        def capture_monitor(self, monitor: MonitorGeometry):
            if monitor.device_name == r"\\.\DISPLAY1":
                return (dxgi_pixels, 4, 2, "dxgi_sdr")
            raise DxgiCaptureUnavailableError("static desktop timeout on DISPLAY5")

    class _FakeShot:
        width = 4
        height = 2
        raw = mss_pixels

    class _FakeMssCtx:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def grab(self, _rect):
            return _FakeShot()

    monkeypatch.setattr(display_capture_mod.mss, "mss", lambda: _FakeMssCtx())
    svc = DisplayCaptureService(dxgi_capturer=_FakeDxgi(), prefer_dxgi=True)  # type: ignore[arg-type]

    # Monitor A succeeds on Tier 1 DXGI; Monitor B isolates fault and falls back to Tier 2 MSS
    frame_a = svc.capture_monitor_frame(mon_a)
    frame_b = svc.capture_monitor_frame(mon_b)
    assert frame_a.backend == "dxgi_sdr" and frame_a.image_bytes_bgra == dxgi_pixels
    assert frame_b.backend == "gdi_mss" and frame_b.image_bytes_bgra == mss_pixels

    # When MSS also fails on Monitor B, falls back cleanly to Tier 2 Win32 BitBlt
    def _broken_mss():
        raise RuntimeError("mss failure")

    monkeypatch.setattr(display_capture_mod.mss, "mss", _broken_mss)
    monkeypatch.setattr(
        display_capture_mod, "_capture_gdi_bitblt", lambda _phys: (gdi_pixels, 4, 2)
    )
    frame_b_gdi = svc.capture_monitor_frame(mon_b)
    assert frame_b_gdi.backend == "gdi_bitblt" and frame_b_gdi.image_bytes_bgra == gdi_pixels
