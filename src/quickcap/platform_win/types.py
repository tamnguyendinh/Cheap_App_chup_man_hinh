"""Core platform and cross-module data contracts for QuickCap."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal

from PySide6.QtGui import QColor, QImage, QPainter


ClipboardPayloadMode = Literal["full", "file_only"]
CaptureBackendName = Literal["dxgi_sdr", "dxgi_hdr", "gdi_mss", "gdi_bitblt"]


def compute_dots_per_meter(dpi: int) -> int:
    """Convert physical DPI to integer pixels-per-meter for PNG pHYs and CF_DIB headers."""
    return max(1, round(dpi / 0.0254))


def prepare_opaque_png_image(image: QImage) -> QImage:
    """Normalize an image to opaque 24-bit RGB888 while preserving physical DPI metadata."""
    if image.isNull():
        return QImage()
    dpm_x = image.dotsPerMeterX()
    dpm_y = image.dotsPerMeterY()
    if image.format() == QImage.Format.Format_RGB888:
        rgb = image.copy()
    elif image.hasAlphaChannel():
        opaque = QImage(image.width(), image.height(), QImage.Format.Format_RGB32)
        opaque.fill(QColor(255, 255, 255))
        painter = QPainter(opaque)
        try:
            painter.drawImage(0, 0, image)
        finally:
            painter.end()
        rgb = opaque.convertToFormat(QImage.Format.Format_RGB888)
    else:
        rgb = image.convertToFormat(QImage.Format.Format_RGB888)
    if dpm_x > 0:
        rgb.setDotsPerMeterX(dpm_x)
    if dpm_y > 0:
        rgb.setDotsPerMeterY(dpm_y)
    return rgb


class CaptureState(Enum):
    IDLE = "idle"
    SELECTING = "selecting"
    ANNOTATING = "annotating"
    EXPORTING = "exporting"


@dataclass(frozen=True)
class LogicalRect:
    x: float
    y: float
    width: float
    height: float

    def normalized(self) -> LogicalRect:
        x = self.x
        y = self.y
        w = self.width
        h = self.height
        if w < 0:
            x = x + w
            w = -w
        if h < 0:
            y = y + h
            h = -h
        return LogicalRect(x=x, y=y, width=w, height=h)

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    def is_valid_selection(self, min_size: float = 4.0) -> bool:
        norm = self.normalized()
        return norm.width >= min_size and norm.height >= min_size


@dataclass(frozen=True)
class PhysicalRect:
    left: int
    top: int
    width: int
    height: int

    def normalized(self) -> PhysicalRect:
        left = self.left
        top = self.top
        width = self.width
        height = self.height
        if width < 0:
            left = left + width
            width = -width
        if height < 0:
            top = top + height
            height = -height
        return PhysicalRect(left=left, top=top, width=width, height=height)

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height


@dataclass(frozen=True)
class MonitorGeometry:
    device_name: str
    screen_index: int
    logical_x: int
    logical_y: int
    logical_width: int
    logical_height: int
    physical_left: int
    physical_top: int
    physical_width: int
    physical_height: int
    device_pixel_ratio: float
    hmonitor: int = 0
    effective_dpi_x: int = 0
    effective_dpi_y: int = 0
    rotation: int = 1

    @property
    def resolved_dpi_x(self) -> int:
        return (
            self.effective_dpi_x
            if self.effective_dpi_x > 0
            else max(96, round(96.0 * self.device_pixel_ratio))
        )

    @property
    def resolved_dpi_y(self) -> int:
        return (
            self.effective_dpi_y
            if self.effective_dpi_y > 0
            else max(96, round(96.0 * self.device_pixel_ratio))
        )


@dataclass(frozen=True)
class CapturedMonitorFrame:
    monitor: MonitorGeometry
    image_bytes_bgra: bytes
    width_px: int
    height_px: int
    backend: CaptureBackendName = "gdi_mss"

    def to_qimage(self) -> QImage:
        """Convert immutable full-monitor BGRA bytes to an owned opaque ARGB32 QImage with DPI."""
        if self.width_px <= 0 or self.height_px <= 0:
            return QImage()
        expected_bytes = self.width_px * self.height_px * 4
        if len(self.image_bytes_bgra) < expected_bytes:
            raise ValueError(
                f"BGRA buffer too small: got {len(self.image_bytes_bgra)}, expected {expected_bytes}"
            )
        raw_view = QImage(
            self.image_bytes_bgra,
            self.width_px,
            self.height_px,
            self.width_px * 4,
            QImage.Format.Format_RGB32,
        )
        img = raw_view.convertToFormat(QImage.Format.Format_ARGB32)
        img.setDotsPerMeterX(compute_dots_per_meter(self.monitor.resolved_dpi_x))
        img.setDotsPerMeterY(compute_dots_per_meter(self.monitor.resolved_dpi_y))
        return img


@dataclass(frozen=True)
class CapturedRegion:
    monitor: MonitorGeometry
    selection_local_logical: LogicalRect
    selection_physical: PhysicalRect
    image_bytes_bgra: bytes
    width_px: int
    height_px: int
    backend: CaptureBackendName = "gdi_mss"

    def to_qimage(self) -> QImage:
        """Convert immutable BGRA bytes to an owned opaque ARGB32 QImage with physical DPI metadata.

        Reads as Format_RGB32 first so any zeroed alpha byte from Windows BitBlt/mss
        is ignored, then converts to Format_ARGB32 which forces 0xFF alpha and copies
        into QImage-owned memory independent of Python bytes lifetime.
        """
        if self.width_px <= 0 or self.height_px <= 0:
            return QImage()
        expected_bytes = self.width_px * self.height_px * 4
        if len(self.image_bytes_bgra) < expected_bytes:
            raise ValueError(
                f"BGRA buffer too small: got {len(self.image_bytes_bgra)}, expected {expected_bytes}"
            )
        raw_view = QImage(
            self.image_bytes_bgra,
            self.width_px,
            self.height_px,
            self.width_px * 4,
            QImage.Format.Format_RGB32,
        )
        img = raw_view.convertToFormat(QImage.Format.Format_ARGB32)
        img.setDotsPerMeterX(compute_dots_per_meter(self.monitor.resolved_dpi_x))
        img.setDotsPerMeterY(compute_dots_per_meter(self.monitor.resolved_dpi_y))
        return img


@dataclass(frozen=True)
class HotkeySpec:
    modifiers: int
    vk_code: int
    display_text: str


@dataclass(frozen=True)
class HotkeyRegistrationResult:
    registered: bool
    spec: HotkeySpec | None
    error_code: int | None
    error_message: str
    error_key: str = ""
    error_params: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ChatAppSignature:
    app_key: str
    display_name: str
    process_names: tuple[str, ...]
    title_keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChatTarget:
    hwnd: int
    pid: int
    process_name: str
    app_key: str
    display_name: str
    window_title: str
    is_minimized: bool


@dataclass(frozen=True)
class SaveResult:
    ok: bool
    cancelled: bool
    file_path: Path | None
    error_message: str


@dataclass(frozen=True)
class ShareActionResult:
    ok: bool
    method: str
    target_name: str
    staging_path: Path | None
    degraded_reason: str
    user_message: str


@dataclass(frozen=True)
class ToolbarPlacement:
    x: int
    y: int
    anchor_zone: Literal["below", "above", "inside"]
