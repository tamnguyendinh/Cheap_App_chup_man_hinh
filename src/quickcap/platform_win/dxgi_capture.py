"""Pure-ctypes Multi-Adapter DXGI Desktop Duplication backend (SDR/HDR + rotation)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import functools
import logging
import math
import struct
import sys
from typing import Any, Sequence
import uuid

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QTransform

from quickcap.platform_win.types import CaptureBackendName, MonitorGeometry

logger = logging.getLogger(__name__)

# DXGI formats
DXGI_FORMAT_B8G8R8A8_UNORM = 87
DXGI_FORMAT_R16G16B16A16_FLOAT = 10
DXGI_FORMAT_R10G10B10A2_UNORM = 24

# DXGI mode rotations
DXGI_MODE_ROTATION_UNSPECIFIED = 0
DXGI_MODE_ROTATION_IDENTITY = 1
DXGI_MODE_ROTATION_ROTATE90 = 2
DXGI_MODE_ROTATION_ROTATE180 = 3
DXGI_MODE_ROTATION_ROTATE270 = 4

# DXGI adapter / error / color space constants
DXGI_ADAPTER_FLAG_SOFTWARE = 0x2
DXGI_ERROR_NOT_FOUND = 0x887A0002
DXGI_ERROR_UNSUPPORTED = 0x887A0004
DXGI_ERROR_ACCESS_LOST = 0x887A0026
DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027
E_ACCESSDENIED = 0x80070005
DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020 = 12

# D3D11 constants
D3D_DRIVER_TYPE_UNKNOWN = 0
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
D3D11_SDK_VERSION = 7
D3D11_USAGE_STAGING = 3
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_MAP_READ = 1

# DisplayConfig constants
QDC_ONLY_ACTIVE_PATHS = 2
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL = 11
ERROR_INSUFFICIENT_BUFFER = 122
DEFAULT_HDR_SDR_WHITE_NITS = 200.0

SUPPORTED_DXGI_FORMATS: tuple[int, ...] = (
    DXGI_FORMAT_B8G8R8A8_UNORM,
    DXGI_FORMAT_R16G16B16A16_FLOAT,
    DXGI_FORMAT_R10G10B10A2_UNORM,
)


class DxgiCaptureUnavailableError(RuntimeError):
    """Raised when DXGI Desktop Duplication cannot capture a monitor and GDI fallback should run."""


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid(cls, uuid_str: str) -> GUID:
        parsed = uuid.UUID(uuid_str)
        data4 = (ctypes.c_ubyte * 8)(*parsed.bytes[8:])
        return cls(parsed.time_low, parsed.time_mid, parsed.time_hi_version, data4)


IID_IDXGIFactory1 = GUID.from_uuid("{770aae78-f26f-4dba-a829-253c83d1b387}")
IID_IDXGIOutput1 = GUID.from_uuid("{00cddea8-939b-4b83-a340-a685226666cc}")
IID_IDXGIOutput5 = GUID.from_uuid("{80a07424-ab52-42eb-833c-0c42fd282d98}")
IID_IDXGIOutput6 = GUID.from_uuid("{068346e8-aaec-4b84-add7-137f513f77a1}")
IID_ID3D11Texture2D = GUID.from_uuid("{6f15aaf2-d208-4e89-9ab4-489535d34f9c}")


class LUID(ctypes.Structure):
    _fields_ = [
        ("LowPart", wintypes.DWORD),
        ("HighPart", wintypes.LONG),
    ]


class DXGI_RATIONAL(ctypes.Structure):
    _fields_ = [
        ("Numerator", wintypes.UINT),
        ("Denominator", wintypes.UINT),
    ]


class DXGI_MODE_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", wintypes.UINT),
        ("Height", wintypes.UINT),
        ("RefreshRate", DXGI_RATIONAL),
        ("Format", wintypes.UINT),
        ("ScanlineOrdering", wintypes.UINT),
        ("Scaling", wintypes.UINT),
    ]


class DXGI_OUTDUPL_DESC(ctypes.Structure):
    _fields_ = [
        ("ModeDesc", DXGI_MODE_DESC),
        ("Rotation", wintypes.UINT),
        ("DesktopImageInSystemMemory", wintypes.BOOL),
    ]


class DXGI_OUTDUPL_POINTER_POSITION(ctypes.Structure):
    _fields_ = [
        ("Position", wintypes.POINT),
        ("Visible", wintypes.BOOL),
    ]


class DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
    _fields_ = [
        ("LastPresentTime", ctypes.c_int64),
        ("LastMouseUpdateTime", ctypes.c_int64),
        ("AccumulatedFrames", wintypes.UINT),
        ("RectsCoalesced", wintypes.BOOL),
        ("ProtectedContentMaskedOut", wintypes.BOOL),
        ("PointerPosition", DXGI_OUTDUPL_POINTER_POSITION),
        ("TotalMetadataBufferSize", wintypes.UINT),
        ("PointerShapeBufferSize", wintypes.UINT),
    ]


class DXGI_ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [
        ("Description", wintypes.WCHAR * 128),
        ("VendorId", wintypes.UINT),
        ("DeviceId", wintypes.UINT),
        ("SubSysId", wintypes.UINT),
        ("Revision", wintypes.UINT),
        ("DedicatedVideoMemory", ctypes.c_size_t),
        ("DedicatedSystemMemory", ctypes.c_size_t),
        ("SharedSystemMemory", ctypes.c_size_t),
        ("AdapterLuid", LUID),
        ("Flags", wintypes.UINT),
    ]


class DXGI_OUTPUT_DESC(ctypes.Structure):
    _fields_ = [
        ("DeviceName", wintypes.WCHAR * 32),
        ("DesktopCoordinates", wintypes.RECT),
        ("AttachedToDesktop", wintypes.BOOL),
        ("Rotation", wintypes.UINT),
        ("Monitor", wintypes.HMONITOR),
    ]


class DXGI_OUTPUT_DESC1(ctypes.Structure):
    _fields_ = [
        ("DeviceName", wintypes.WCHAR * 32),
        ("DesktopCoordinates", wintypes.RECT),
        ("AttachedToDesktop", wintypes.BOOL),
        ("Rotation", wintypes.UINT),
        ("Monitor", wintypes.HMONITOR),
        ("BitsPerColor", wintypes.UINT),
        ("ColorSpace", wintypes.UINT),
        ("RedPrimary", ctypes.c_float * 2),
        ("GreenPrimary", ctypes.c_float * 2),
        ("BluePrimary", ctypes.c_float * 2),
        ("WhitePoint", ctypes.c_float * 2),
        ("MinLuminance", ctypes.c_float),
        ("MaxLuminance", ctypes.c_float),
        ("MaxFullFrameLuminance", ctypes.c_float),
    ]


class DXGI_SAMPLE_DESC(ctypes.Structure):
    _fields_ = [
        ("Count", wintypes.UINT),
        ("Quality", wintypes.UINT),
    ]


class D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", wintypes.UINT),
        ("Height", wintypes.UINT),
        ("MipLevels", wintypes.UINT),
        ("ArraySize", wintypes.UINT),
        ("Format", wintypes.UINT),
        ("SampleDesc", DXGI_SAMPLE_DESC),
        ("Usage", wintypes.UINT),
        ("BindFlags", wintypes.UINT),
        ("CPUAccessFlags", wintypes.UINT),
        ("MiscFlags", wintypes.UINT),
    ]


class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [
        ("pData", ctypes.c_void_p),
        ("RowPitch", wintypes.UINT),
        ("DepthPitch", wintypes.UINT),
    ]


class DISPLAYCONFIG_RATIONAL(ctypes.Structure):
    _fields_ = [
        ("Numerator", ctypes.c_uint32),
        ("Denominator", ctypes.c_uint32),
    ]


class DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", LUID),
        ("id", ctypes.c_uint32),
        ("modeInfoIdx", ctypes.c_uint32),
        ("statusFlags", ctypes.c_uint32),
    ]


class DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", LUID),
        ("id", ctypes.c_uint32),
        ("modeInfoIdx", ctypes.c_uint32),
        ("outputTechnology", ctypes.c_uint32),
        ("rotation", ctypes.c_uint32),
        ("scaling", ctypes.c_uint32),
        ("refreshRate", DISPLAYCONFIG_RATIONAL),
        ("scanLineOrdering", ctypes.c_uint32),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", ctypes.c_uint32),
    ]


class DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", DISPLAYCONFIG_PATH_SOURCE_INFO),
        ("targetInfo", DISPLAYCONFIG_PATH_TARGET_INFO),
        ("flags", ctypes.c_uint32),
    ]


class DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
    _fields_ = [
        ("infoType", ctypes.c_uint32),
        ("id", ctypes.c_uint32),
        ("adapterId", LUID),
        ("payload", ctypes.c_ubyte * 48),
    ]


class DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("size", ctypes.c_uint32),
        ("adapterId", LUID),
        ("id", ctypes.c_uint32),
    ]


class DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("viewGdiDeviceName", wintypes.WCHAR * 32),
    ]


class DISPLAYCONFIG_SDR_WHITE_LEVEL(ctypes.Structure):
    _fields_ = [
        ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("SDRWhiteLevel", wintypes.DWORD),
    ]


def _linear_to_srgb_u8(val: float) -> int:
    """Convert normalized linear light [0.0, 1.0] to 8-bit sRGB using IEC 61966-2-1 OETF."""
    if not math.isfinite(val) or val <= 0.0:
        return 0
    if val >= 1.0:
        return 255
    if val <= 0.0031308:
        srgb = 12.92 * val
    else:
        srgb = 1.055 * (val ** (1.0 / 2.4)) - 0.055
    return max(0, min(255, round(srgb * 255.0)))


@functools.lru_cache(maxsize=8)
def _build_fp16_scrgb_lut_cached(sdr_white_key: float) -> bytes:
    scale = 80.0 / sdr_white_key
    raw_u16 = struct.pack("<32768H", *range(32768))
    floats = struct.unpack("<32768e", raw_u16)
    out = bytearray(65536)
    for idx, fval in enumerate(floats):
        if idx >= 31744:
            # 0x7C00 = +Inf -> 255; 0x7C01..0x7FFF = +NaN -> 0
            out[idx] = 255 if idx == 31744 else 0
            continue
        linear = fval * scale
        if linear <= 0.0:
            out[idx] = 0
        elif linear >= 1.0:
            # Exact SDR identity in [0.0, 1.0] with overflow-safe clamp/roll-off above 1.0
            out[idx] = 255
        else:
            out[idx] = _linear_to_srgb_u8(linear)
    # Indices 32768..65535 have sign bit set (negative / -0.0 / -Inf / -NaN) -> 0
    return bytes(out)


def build_fp16_scrgb_to_srgb_lut(sdr_white_nits: float = DEFAULT_HDR_SDR_WHITE_NITS) -> bytes:
    """Build (and LRU-cache) a 65536-byte LUT mapping IEEE 754 FP16 scRGB bit patterns to sRGB8."""
    key = round(max(1.0, float(sdr_white_nits)), 2)
    return _build_fp16_scrgb_lut_cached(key)


build_fp16_scrgb_to_srgb_lut.cache_info = _build_fp16_scrgb_lut_cached.cache_info  # type: ignore[attr-defined]
build_fp16_scrgb_to_srgb_lut.cache_clear = _build_fp16_scrgb_lut_cached.cache_clear  # type: ignore[attr-defined]


@functools.lru_cache(maxsize=8)
def _build_pq10_to_srgb_lut_cached(sdr_white_key: float) -> bytes:
    m1 = 2610.0 / 16384.0
    m2 = (2523.0 / 4096.0) * 128.0
    c1 = 3424.0 / 4096.0
    c2 = (2413.0 / 4096.0) * 32.0
    c3 = (2392.0 / 4096.0) * 32.0

    inv_m1 = 1.0 / m1
    inv_m2 = 1.0 / m2
    out = bytearray(1024)
    for code in range(1024):
        n = code / 1023.0
        np = n ** inv_m2
        num = max(0.0, np - c1)
        den = c2 - c3 * np
        if num <= 0.0 or den <= 0.0:
            out[code] = 0
            continue
        nits = ((num / den) ** inv_m1) * 10000.0
        linear = nits / sdr_white_key
        if linear <= 0.0:
            out[code] = 0
        elif linear >= 1.0:
            out[code] = 255
        else:
            out[code] = _linear_to_srgb_u8(linear)
    return bytes(out)


def build_pq10_to_srgb_lut(sdr_white_nits: float = DEFAULT_HDR_SDR_WHITE_NITS) -> bytes:
    """Build (and LRU-cache) a 1024-byte LUT mapping 10-bit ST.2084 PQ codes to sRGB8."""
    key = round(max(1.0, float(sdr_white_nits)), 2)
    return _build_pq10_to_srgb_lut_cached(key)


build_pq10_to_srgb_lut.cache_info = _build_pq10_to_srgb_lut_cached.cache_info  # type: ignore[attr-defined]
build_pq10_to_srgb_lut.cache_clear = _build_pq10_to_srgb_lut_cached.cache_clear  # type: ignore[attr-defined]


_SDR10_TO_U8_LUT: bytes = bytes(round(i * 255 / 1023) for i in range(1024))


def unpack_bgra8_rows(
    raw_buf: bytes | memoryview,
    width: int,
    height: int,
    row_pitch: int,
) -> bytes:
    """Extract tightly packed BGRA8 pixel rows from a DXGI staging texture buffer."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid dimensions: {width}x{height}")
    row_bytes = width * 4
    if row_pitch < row_bytes:
        raise ValueError(f"row_pitch ({row_pitch}) is smaller than width * 4 ({row_bytes})")
    mv = memoryview(raw_buf).cast("B")
    min_needed = (height - 1) * row_pitch + row_bytes
    if len(mv) < min_needed:
        raise ValueError(f"Buffer too small: got {len(mv)}, need at least {min_needed}")
    if row_pitch == row_bytes:
        return bytes(mv[: height * row_bytes])
    return b"".join(mv[y * row_pitch : y * row_pitch + row_bytes] for y in range(height))


def convert_fp16_rgba_rows_to_bgra(
    raw_buf: bytes | memoryview,
    width: int,
    height: int,
    row_pitch: int,
    sdr_white_nits: float = DEFAULT_HDR_SDR_WHITE_NITS,
) -> bytes:
    """Vectorized conversion from DXGI_FORMAT_R16G16B16A16_FLOAT rows to tightly packed BGRA8."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid dimensions: {width}x{height}")
    row_bytes = width * 8
    if row_pitch < row_bytes:
        raise ValueError(f"row_pitch ({row_pitch}) is smaller than width * 8 ({row_bytes})")
    mv = memoryview(raw_buf).cast("B")
    min_needed = (height - 1) * row_pitch + row_bytes
    if len(mv) < min_needed:
        raise ValueError(f"Buffer too small: got {len(mv)}, need at least {min_needed}")

    if row_pitch == row_bytes:
        packed = mv[: height * row_bytes]
    else:
        # Tightly slice each row before casting to uint16 so padded/unaligned row_pitch never fails
        packed = memoryview(
            b"".join(mv[y * row_pitch : y * row_pitch + row_bytes] for y in range(height))
        )

    u16 = packed.cast("H")
    lut = build_fp16_scrgb_to_srgb_lut(sdr_white_nits)
    lut_get = lut.__getitem__

    n_pixels = width * height
    out = bytearray(n_pixels * 4)
    out[0::4] = bytes(map(lut_get, u16[2::4]))
    out[1::4] = bytes(map(lut_get, u16[1::4]))
    out[2::4] = bytes(map(lut_get, u16[0::4]))
    out[3::4] = b"\xff" * n_pixels
    return bytes(out)


def convert_r10g10b10a2_rows_to_bgra(
    raw_buf: bytes | memoryview,
    width: int,
    height: int,
    row_pitch: int,
    is_pq_hdr: bool,
    sdr_white_nits: float = DEFAULT_HDR_SDR_WHITE_NITS,
) -> bytes:
    """Vectorized conversion from DXGI_FORMAT_R10G10B10A2_UNORM (SDR or PQ10 HDR) to BGRA8."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid dimensions: {width}x{height}")
    row_bytes = width * 4
    if row_pitch < row_bytes:
        raise ValueError(f"row_pitch ({row_pitch}) is smaller than width * 4 ({row_bytes})")
    mv = memoryview(raw_buf).cast("B")
    min_needed = (height - 1) * row_pitch + row_bytes
    if len(mv) < min_needed:
        raise ValueError(f"Buffer too small: got {len(mv)}, need at least {min_needed}")

    if row_pitch == row_bytes:
        packed = mv[: height * row_bytes]
    else:
        # Tightly slice each row before casting to uint32 so padded row_pitch never fails
        packed = memoryview(
            b"".join(mv[y * row_pitch : y * row_pitch + row_bytes] for y in range(height))
        )

    u32 = packed.cast("I")
    lut = build_pq10_to_srgb_lut(sdr_white_nits) if is_pq_hdr else _SDR10_TO_U8_LUT
    n_pixels = width * height
    out = bytearray(n_pixels * 4)
    out[0::4] = bytes(lut[(p >> 20) & 0x3FF] for p in u32)
    out[1::4] = bytes(lut[(p >> 10) & 0x3FF] for p in u32)
    out[2::4] = bytes(lut[p & 0x3FF] for p in u32)
    out[3::4] = b"\xff" * n_pixels
    return bytes(out)


def unrotate_bgra_buffer(
    bgra_bytes: bytes,
    width: int,
    height: int,
    rotation: int,
) -> tuple[bytes, int, int]:
    """Bit-exact C++ rotation of a tightly packed BGRA buffer via PySide6.QtGui QTransform."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid dimensions: {width}x{height}")
    expected_bytes = width * height * 4
    if len(bgra_bytes) < expected_bytes:
        raise ValueError(f"BGRA buffer too small: got {len(bgra_bytes)}, expected {expected_bytes}")

    if rotation in (DXGI_MODE_ROTATION_UNSPECIFIED, DXGI_MODE_ROTATION_IDENTITY):
        return (bytes(bgra_bytes[:expected_bytes]), width, height)

    angle_map = {
        DXGI_MODE_ROTATION_ROTATE90: (90.0, height, width),
        DXGI_MODE_ROTATION_ROTATE180: (180.0, width, height),
        DXGI_MODE_ROTATION_ROTATE270: (270.0, height, width),
    }
    if rotation not in angle_map:
        raise ValueError(f"Unsupported DXGI rotation value: {rotation}")

    angle_deg, out_w, out_h = angle_map[rotation]
    src_img = QImage(
        bgra_bytes,
        width,
        height,
        width * 4,
        QImage.Format.Format_RGB32,
    )
    rotated = src_img.transformed(
        QTransform().rotate(angle_deg),
        Qt.TransformationMode.FastTransformation,
    )
    if rotated.format() != QImage.Format.Format_RGB32:
        rotated = rotated.convertToFormat(QImage.Format.Format_RGB32)
    if rotated.width() != out_w or rotated.height() != out_h:
        raise RuntimeError(
            f"Unexpected rotated dimensions: got {rotated.width()}x{rotated.height()}, "
            f"expected {out_w}x{out_h}"
        )
    stride = rotated.bytesPerLine()
    raw_view = memoryview(rotated.constBits())[: stride * out_h]
    return (unpack_bgra8_rows(raw_view, out_w, out_h, stride), out_w, out_h)


def resolve_and_apply_dxgi_rotation(
    bgra_bytes: bytes,
    tex_w: int,
    tex_h: int,
    dupl_rotation: int,
    monitor_width: int,
    monitor_height: int,
) -> tuple[bytes, int, int]:
    """Apply DXGI rotation with a double-rotation guard and strict dimension validation."""
    out_bytes, out_w, out_h = bgra_bytes, tex_w, tex_h
    if dupl_rotation in (DXGI_MODE_ROTATION_ROTATE90, DXGI_MODE_ROTATION_ROTATE270):
        # Guard against double rotation: only rotate when texture dimensions are still swapped
        if (tex_w, tex_h) == (monitor_height, monitor_width):
            out_bytes, out_w, out_h = unrotate_bgra_buffer(bgra_bytes, tex_w, tex_h, dupl_rotation)
    elif dupl_rotation == DXGI_MODE_ROTATION_ROTATE180:
        out_bytes, out_w, out_h = unrotate_bgra_buffer(bgra_bytes, tex_w, tex_h, dupl_rotation)

    if (out_w, out_h) != (monitor_width, monitor_height):
        raise DxgiCaptureUnavailableError(
            f"DXGI frame dimensions {out_w}x{out_h} do not match monitor "
            f"{monitor_width}x{monitor_height} (rotation={dupl_rotation})"
        )
    return (out_bytes, out_w, out_h)


def query_monitor_sdr_white_level_nits(device_name: str) -> float:
    """Query Windows DisplayConfig SDR white level (in nits) for a GDI display device name."""
    if sys.platform != "win32" or not device_name:
        return DEFAULT_HDR_SDR_WHITE_NITS

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetDisplayConfigBufferSizes.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        user32.GetDisplayConfigBufferSizes.restype = wintypes.LONG
        user32.QueryDisplayConfig.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(DISPLAYCONFIG_PATH_INFO),
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(DISPLAYCONFIG_MODE_INFO),
            ctypes.c_void_p,
        ]
        user32.QueryDisplayConfig.restype = wintypes.LONG
        user32.DisplayConfigGetDeviceInfo.argtypes = [ctypes.POINTER(DISPLAYCONFIG_DEVICE_INFO_HEADER)]
        user32.DisplayConfigGetDeviceInfo.restype = wintypes.LONG

        target_norm = device_name.strip().lower()
        paths = None
        path_count = ctypes.c_uint32(0)
        mode_count = ctypes.c_uint32(0)

        for _ in range(3):
            res = int(
                user32.GetDisplayConfigBufferSizes(
                    QDC_ONLY_ACTIVE_PATHS,
                    ctypes.byref(path_count),
                    ctypes.byref(mode_count),
                )
            )
            if res != 0 or path_count.value == 0:
                return DEFAULT_HDR_SDR_WHITE_NITS
            paths = (DISPLAYCONFIG_PATH_INFO * path_count.value)()
            modes = (DISPLAYCONFIG_MODE_INFO * max(1, mode_count.value))()
            res = int(
                user32.QueryDisplayConfig(
                    QDC_ONLY_ACTIVE_PATHS,
                    ctypes.byref(path_count),
                    paths,
                    ctypes.byref(mode_count),
                    modes,
                    None,
                )
            )
            if res == 0:
                break
            if res != ERROR_INSUFFICIENT_BUFFER:
                return DEFAULT_HDR_SDR_WHITE_NITS
        else:
            return DEFAULT_HDR_SDR_WHITE_NITS

        assert paths is not None
        for idx in range(path_count.value):
            path = paths[idx]
            src_name = DISPLAYCONFIG_SOURCE_DEVICE_NAME()
            src_name.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            src_name.header.size = ctypes.sizeof(DISPLAYCONFIG_SOURCE_DEVICE_NAME)
            src_name.header.adapterId = path.sourceInfo.adapterId
            src_name.header.id = path.sourceInfo.id

            if int(user32.DisplayConfigGetDeviceInfo(ctypes.byref(src_name.header))) != 0:
                continue
            if src_name.viewGdiDeviceName.strip().lower() != target_norm:
                continue

            sdr_info = DISPLAYCONFIG_SDR_WHITE_LEVEL()
            sdr_info.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL
            sdr_info.header.size = ctypes.sizeof(DISPLAYCONFIG_SDR_WHITE_LEVEL)
            # CRITICAL: SDR white level belongs to path.targetInfo (NOT sourceInfo)
            sdr_info.header.adapterId = path.targetInfo.adapterId
            sdr_info.header.id = path.targetInfo.id
            if (
                int(user32.DisplayConfigGetDeviceInfo(ctypes.byref(sdr_info.header))) == 0
                and sdr_info.SDRWhiteLevel > 0
            ):
                return (float(sdr_info.SDRWhiteLevel) * 80.0) / 1000.0
    except Exception as exc:
        logger.debug("query_monitor_sdr_white_level_nits(%s) fallback: %s", device_name, exc)

    return DEFAULT_HDR_SDR_WHITE_NITS


def _vtable_func(ptr: int, slot: int, restype: Any, argtypes: Sequence[Any]) -> Any:
    vtable_ptr = ctypes.c_void_p.from_address(ptr).value
    if not vtable_ptr:
        raise DxgiCaptureUnavailableError("COM interface vtable pointer is null.")
    func_addr = ctypes.c_void_p.from_address(
        vtable_ptr + slot * ctypes.sizeof(ctypes.c_void_p)
    ).value
    if not func_addr:
        raise DxgiCaptureUnavailableError(f"COM vtable slot {slot} is null.")
    prototype = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return prototype(func_addr)


def _com_release(ptr: int | None) -> None:
    if not ptr:
        return
    try:
        release_fn = _vtable_func(ptr, 2, ctypes.c_ulong, ())
        release_fn(ptr)
    except Exception:
        pass


class DxgiDesktopCapturer:
    """Multi-adapter pure-ctypes DXGI Desktop Duplication capturer (SDR & HDR)."""

    def capture_monitor(
        self,
        monitor: MonitorGeometry,
        timeout_ms: int = 80,
        max_attempts: int = 3,
    ) -> tuple[bytes, int, int, CaptureBackendName]:
        if sys.platform != "win32":
            raise DxgiCaptureUnavailableError("DXGI capture is only supported on Windows.")

        try:
            dxgi = ctypes.WinDLL("dxgi")
            d3d11 = ctypes.WinDLL("d3d11")
        except OSError as exc:
            raise DxgiCaptureUnavailableError(f"Failed to load dxgi/d3d11 DLLs: {exc}") from exc

        dxgi.CreateDXGIFactory1.argtypes = [
            ctypes.POINTER(GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        dxgi.CreateDXGIFactory1.restype = ctypes.c_long

        d3d11.D3D11CreateDevice.argtypes = [
            ctypes.c_void_p,
            wintypes.UINT,
            wintypes.HMODULE,
            wintypes.UINT,
            ctypes.c_void_p,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        d3d11.D3D11CreateDevice.restype = ctypes.c_long

        factory_ptr: int | None = None
        matched_adapter_ptr: int | None = None
        matched_output_ptr: int | None = None
        output6_ptr: int | None = None
        output5_ptr: int | None = None
        output1_ptr: int | None = None
        device_ptr: int | None = None
        context_ptr: int | None = None
        dupl_ptr: int | None = None
        desktop_res_ptr: int | None = None
        frame_tex_ptr: int | None = None
        staging_tex_ptr: int | None = None
        frame_acquired = False

        try:
            raw_factory = ctypes.c_void_p()
            hr = int(dxgi.CreateDXGIFactory1(ctypes.byref(IID_IDXGIFactory1), ctypes.byref(raw_factory)))
            if hr != 0 or not raw_factory.value:
                raise DxgiCaptureUnavailableError(f"CreateDXGIFactory1 failed: hr={hr & 0xFFFFFFFF:#x}")
            factory_ptr = int(raw_factory.value)

            enum_adapters1 = _vtable_func(
                factory_ptr,
                12,
                ctypes.c_long,
                (wintypes.UINT, ctypes.POINTER(ctypes.c_void_p)),
            )

            target_dev_norm = monitor.device_name.strip().lower()
            adapter_idx = 0
            while matched_output_ptr is None:
                raw_adapter = ctypes.c_void_p()
                hr = int(enum_adapters1(factory_ptr, adapter_idx, ctypes.byref(raw_adapter)))
                adapter_idx += 1
                hr_u32 = hr & 0xFFFFFFFF
                if hr_u32 == DXGI_ERROR_NOT_FOUND:
                    break
                if hr != 0 or not raw_adapter.value:
                    continue

                cur_adapter = int(raw_adapter.value)
                keep_adapter = False
                try:
                    get_desc1 = _vtable_func(
                        cur_adapter,
                        10,
                        ctypes.c_long,
                        (ctypes.POINTER(DXGI_ADAPTER_DESC1),),
                    )
                    adapter_desc = DXGI_ADAPTER_DESC1()
                    if int(get_desc1(cur_adapter, ctypes.byref(adapter_desc))) != 0:
                        continue
                    if adapter_desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE:
                        continue

                    enum_outputs = _vtable_func(
                        cur_adapter,
                        7,
                        ctypes.c_long,
                        (wintypes.UINT, ctypes.POINTER(ctypes.c_void_p)),
                    )
                    out_idx = 0
                    while True:
                        raw_output = ctypes.c_void_p()
                        ohr = int(enum_outputs(cur_adapter, out_idx, ctypes.byref(raw_output)))
                        out_idx += 1
                        if (ohr & 0xFFFFFFFF) == DXGI_ERROR_NOT_FOUND:
                            break
                        if ohr != 0 or not raw_output.value:
                            continue

                        cur_output = int(raw_output.value)
                        keep_output = False
                        try:
                            out_get_desc = _vtable_func(
                                cur_output,
                                7,
                                ctypes.c_long,
                                (ctypes.POINTER(DXGI_OUTPUT_DESC),),
                            )
                            out_desc = DXGI_OUTPUT_DESC()
                            if int(out_get_desc(cur_output, ctypes.byref(out_desc))) != 0:
                                continue
                            if not out_desc.AttachedToDesktop:
                                continue
                            out_hmon = int(out_desc.Monitor or 0)
                            out_name_norm = out_desc.DeviceName.strip().lower()
                            hmon_match = monitor.hmonitor > 0 and out_hmon == monitor.hmonitor
                            name_match = bool(target_dev_norm) and out_name_norm == target_dev_norm
                            if hmon_match or name_match:
                                matched_adapter_ptr = cur_adapter
                                matched_output_ptr = cur_output
                                keep_adapter = True
                                keep_output = True
                                break
                        finally:
                            if not keep_output:
                                _com_release(cur_output)
                finally:
                    if not keep_adapter:
                        _com_release(cur_adapter)

            if matched_adapter_ptr is None or matched_output_ptr is None:
                raise DxgiCaptureUnavailableError(
                    f"No hardware DXGI output matched monitor {monitor.device_name} "
                    f"(hmonitor={monitor.hmonitor:#x})"
                )

            # Create ID3D11Device strictly on the adapter that owns the target IDXGIOutput
            raw_device = ctypes.c_void_p()
            raw_context = ctypes.c_void_p()
            hr = int(
                d3d11.D3D11CreateDevice(
                    ctypes.c_void_p(matched_adapter_ptr),
                    D3D_DRIVER_TYPE_UNKNOWN,
                    None,
                    D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                    None,
                    0,
                    D3D11_SDK_VERSION,
                    ctypes.byref(raw_device),
                    None,
                    ctypes.byref(raw_context),
                )
            )
            if hr != 0 or not raw_device.value or not raw_context.value:
                raise DxgiCaptureUnavailableError(
                    f"D3D11CreateDevice failed on adapter for {monitor.device_name}: hr={hr & 0xFFFFFFFF:#x}"
                )
            device_ptr = int(raw_device.value)
            context_ptr = int(raw_context.value)

            # Query IDXGIOutput6 (slot 27) for optional HDR color space detection
            color_space = 0
            out_qi = _vtable_func(
                matched_output_ptr,
                0,
                ctypes.c_long,
                (ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)),
            )
            raw_out6 = ctypes.c_void_p()
            if int(out_qi(matched_output_ptr, ctypes.byref(IID_IDXGIOutput6), ctypes.byref(raw_out6))) == 0 and raw_out6.value:
                output6_ptr = int(raw_out6.value)
                out6_get_desc1 = _vtable_func(
                    output6_ptr,
                    27,
                    ctypes.c_long,
                    (ctypes.POINTER(DXGI_OUTPUT_DESC1),),
                )
                desc1 = DXGI_OUTPUT_DESC1()
                if int(out6_get_desc1(output6_ptr, ctypes.byref(desc1))) == 0:
                    color_space = int(desc1.ColorSpace)

            # Prefer IDXGIOutput5::DuplicateOutput1 (slot 26) for HDR & SDR formats
            raw_dupl = ctypes.c_void_p()
            raw_out5 = ctypes.c_void_p()
            if int(out_qi(matched_output_ptr, ctypes.byref(IID_IDXGIOutput5), ctypes.byref(raw_out5))) == 0 and raw_out5.value:
                output5_ptr = int(raw_out5.value)
                dupl_output1 = _vtable_func(
                    output5_ptr,
                    26,
                    ctypes.c_long,
                    (
                        ctypes.c_void_p,
                        wintypes.UINT,
                        wintypes.UINT,
                        ctypes.POINTER(wintypes.UINT),
                        ctypes.POINTER(ctypes.c_void_p),
                    ),
                )
                formats_arr = (wintypes.UINT * len(SUPPORTED_DXGI_FORMATS))(*SUPPORTED_DXGI_FORMATS)
                hr_d1 = int(
                    dupl_output1(
                        output5_ptr,
                        ctypes.c_void_p(device_ptr),
                        0,
                        len(SUPPORTED_DXGI_FORMATS),
                        formats_arr,
                        ctypes.byref(raw_dupl),
                    )
                )
                if hr_d1 != 0:
                    raw_dupl = ctypes.c_void_p()

            # Fallback to IDXGIOutput1::DuplicateOutput (slot 22)
            if not raw_dupl.value:
                raw_out1 = ctypes.c_void_p()
                hr_qi1 = int(
                    out_qi(matched_output_ptr, ctypes.byref(IID_IDXGIOutput1), ctypes.byref(raw_out1))
                )
                if hr_qi1 != 0 or not raw_out1.value:
                    raise DxgiCaptureUnavailableError(
                        f"IDXGIOutput1 QueryInterface failed: hr={hr_qi1 & 0xFFFFFFFF:#x}"
                    )
                output1_ptr = int(raw_out1.value)
                dupl_output = _vtable_func(
                    output1_ptr,
                    22,
                    ctypes.c_long,
                    (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                )
                hr_d0 = int(dupl_output(output1_ptr, ctypes.c_void_p(device_ptr), ctypes.byref(raw_dupl)))
                if hr_d0 != 0 or not raw_dupl.value:
                    raise DxgiCaptureUnavailableError(
                        f"DuplicateOutput failed for {monitor.device_name}: hr={hr_d0 & 0xFFFFFFFF:#x}"
                    )
            dupl_ptr = int(raw_dupl.value)

            dupl_get_desc = _vtable_func(
                dupl_ptr,
                7,
                None,
                (ctypes.POINTER(DXGI_OUTDUPL_DESC),),
            )
            dupl_desc = DXGI_OUTDUPL_DESC()
            dupl_get_desc(dupl_ptr, ctypes.byref(dupl_desc))
            dupl_rotation = int(dupl_desc.Rotation)

            acquire_next_frame = _vtable_func(
                dupl_ptr,
                8,
                ctypes.c_long,
                (
                    wintypes.UINT,
                    ctypes.POINTER(DXGI_OUTDUPL_FRAME_INFO),
                    ctypes.POINTER(ctypes.c_void_p),
                ),
            )
            release_frame = _vtable_func(dupl_ptr, 14, ctypes.c_long, ())

            attempts = max(1, int(max_attempts))
            for _attempt in range(attempts):
                frame_info = DXGI_OUTDUPL_FRAME_INFO()
                raw_res = ctypes.c_void_p()
                hr_acq = int(
                    acquire_next_frame(
                        dupl_ptr,
                        max(1, int(timeout_ms)),
                        ctypes.byref(frame_info),
                        ctypes.byref(raw_res),
                    )
                )
                hr_u32 = hr_acq & 0xFFFFFFFF
                if hr_u32 == DXGI_ERROR_WAIT_TIMEOUT:
                    continue
                if hr_acq != 0 or not raw_res.value:
                    raise DxgiCaptureUnavailableError(
                        f"AcquireNextFrame failed for {monitor.device_name}: hr={hr_u32:#x}"
                    )
                frame_acquired = True
                desktop_res_ptr = int(raw_res.value)

                # Guard against uninitialized black initial frame (LastPresentTime == 0)
                if frame_info.LastPresentTime == 0:
                    _com_release(desktop_res_ptr)
                    desktop_res_ptr = None
                    release_frame(dupl_ptr)
                    frame_acquired = False
                    continue
                break

            if not frame_acquired or desktop_res_ptr is None:
                raise DxgiCaptureUnavailableError(
                    f"DXGI AcquireNextFrame produced no presented frame for {monitor.device_name}"
                )

            res_qi = _vtable_func(
                desktop_res_ptr,
                0,
                ctypes.c_long,
                (ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)),
            )
            raw_tex = ctypes.c_void_p()
            hr_tex = int(
                res_qi(desktop_res_ptr, ctypes.byref(IID_ID3D11Texture2D), ctypes.byref(raw_tex))
            )
            if hr_tex != 0 or not raw_tex.value:
                raise DxgiCaptureUnavailableError(
                    f"QueryInterface(ID3D11Texture2D) failed: hr={hr_tex & 0xFFFFFFFF:#x}"
                )
            frame_tex_ptr = int(raw_tex.value)

            tex_get_desc = _vtable_func(
                frame_tex_ptr,
                10,
                None,
                (ctypes.POINTER(D3D11_TEXTURE2D_DESC),),
            )
            tex_desc = D3D11_TEXTURE2D_DESC()
            tex_get_desc(frame_tex_ptr, ctypes.byref(tex_desc))

            staging_desc = D3D11_TEXTURE2D_DESC()
            staging_desc.Width = tex_desc.Width
            staging_desc.Height = tex_desc.Height
            staging_desc.MipLevels = 1
            staging_desc.ArraySize = 1
            staging_desc.Format = tex_desc.Format
            staging_desc.SampleDesc.Count = 1
            staging_desc.SampleDesc.Quality = 0
            staging_desc.Usage = D3D11_USAGE_STAGING
            staging_desc.BindFlags = 0
            staging_desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ
            staging_desc.MiscFlags = 0

            create_tex2d = _vtable_func(
                device_ptr,
                5,
                ctypes.c_long,
                (
                    ctypes.POINTER(D3D11_TEXTURE2D_DESC),
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                ),
            )
            raw_staging = ctypes.c_void_p()
            hr_stage = int(
                create_tex2d(device_ptr, ctypes.byref(staging_desc), None, ctypes.byref(raw_staging))
            )
            if hr_stage != 0 or not raw_staging.value:
                raise DxgiCaptureUnavailableError(
                    f"CreateTexture2D(STAGING) failed: hr={hr_stage & 0xFFFFFFFF:#x}"
                )
            staging_tex_ptr = int(raw_staging.value)

            copy_resource = _vtable_func(
                context_ptr,
                47,
                None,
                (ctypes.c_void_p, ctypes.c_void_p),
            )
            copy_resource(
                context_ptr,
                ctypes.c_void_p(staging_tex_ptr),
                ctypes.c_void_p(frame_tex_ptr),
            )

            # Release desktop duplication frame immediately after GPU copy
            _com_release(frame_tex_ptr)
            frame_tex_ptr = None
            _com_release(desktop_res_ptr)
            desktop_res_ptr = None
            release_frame(dupl_ptr)
            frame_acquired = False

            ctx_map = _vtable_func(
                context_ptr,
                14,
                ctypes.c_long,
                (
                    ctypes.c_void_p,
                    wintypes.UINT,
                    wintypes.UINT,
                    wintypes.UINT,
                    ctypes.POINTER(D3D11_MAPPED_SUBRESOURCE),
                ),
            )
            ctx_unmap = _vtable_func(
                context_ptr,
                15,
                None,
                (ctypes.c_void_p, wintypes.UINT),
            )

            mapped = D3D11_MAPPED_SUBRESOURCE()
            hr_map = int(
                ctx_map(
                    context_ptr,
                    ctypes.c_void_p(staging_tex_ptr),
                    0,
                    D3D11_MAP_READ,
                    0,
                    ctypes.byref(mapped),
                )
            )
            if hr_map != 0 or not mapped.pData:
                raise DxgiCaptureUnavailableError(
                    f"ID3D11DeviceContext::Map failed: hr={hr_map & 0xFFFFFFFF:#x}"
                )

            tex_w = int(tex_desc.Width)
            tex_h = int(tex_desc.Height)
            row_pitch = int(mapped.RowPitch)
            fmt = int(tex_desc.Format)
            try:
                total_mapped_bytes = row_pitch * tex_h
                raw_array = (ctypes.c_ubyte * total_mapped_bytes).from_address(int(mapped.pData))
                raw_view = memoryview(raw_array).cast("B")
                if fmt == DXGI_FORMAT_B8G8R8A8_UNORM:
                    bgra_bytes = unpack_bgra8_rows(raw_view, tex_w, tex_h, row_pitch)
                    backend: CaptureBackendName = "dxgi_sdr"
                elif fmt == DXGI_FORMAT_R16G16B16A16_FLOAT:
                    sdr_nits = query_monitor_sdr_white_level_nits(monitor.device_name)
                    bgra_bytes = convert_fp16_rgba_rows_to_bgra(
                        raw_view, tex_w, tex_h, row_pitch, sdr_nits
                    )
                    backend = "dxgi_hdr"
                elif fmt == DXGI_FORMAT_R10G10B10A2_UNORM:
                    is_pq = color_space == DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020
                    sdr_nits = (
                        query_monitor_sdr_white_level_nits(monitor.device_name)
                        if is_pq
                        else DEFAULT_HDR_SDR_WHITE_NITS
                    )
                    bgra_bytes = convert_r10g10b10a2_rows_to_bgra(
                        raw_view, tex_w, tex_h, row_pitch, is_pq, sdr_nits
                    )
                    backend = "dxgi_hdr" if is_pq else "dxgi_sdr"
                else:
                    raise DxgiCaptureUnavailableError(f"Unsupported DXGI texture format: {fmt}")
            finally:
                ctx_unmap(context_ptr, ctypes.c_void_p(staging_tex_ptr), 0)

            out_bytes, out_w, out_h = resolve_and_apply_dxgi_rotation(
                bgra_bytes,
                tex_w,
                tex_h,
                dupl_rotation,
                monitor.physical_width,
                monitor.physical_height,
            )
            return (out_bytes, out_w, out_h, backend)
        finally:
            if frame_acquired and dupl_ptr:
                try:
                    _vtable_func(dupl_ptr, 14, ctypes.c_long, ())(dupl_ptr)
                except Exception:
                    pass
            for ptr in (
                staging_tex_ptr,
                frame_tex_ptr,
                desktop_res_ptr,
                dupl_ptr,
                output6_ptr,
                output5_ptr,
                output1_ptr,
                matched_output_ptr,
                context_ptr,
                device_ptr,
                matched_adapter_ptr,
                factory_ptr,
            ):
                _com_release(ptr)
