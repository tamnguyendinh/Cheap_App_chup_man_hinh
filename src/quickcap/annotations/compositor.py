"""Single-source-of-truth vector renderer and 1:1 physical compositor."""

from __future__ import annotations

import math
from typing import Sequence

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPolygonF, QTextOption

from quickcap.annotations.geometry import compute_arrow_head_polygon
from quickcap.annotations.models import (
    AnnotationItem,
    ArrowAnnotation,
    EllipseAnnotation,
    HighlighterAnnotation,
    MosaicAnnotation,
    RectAnnotation,
    TextAnnotation,
)
from quickcap.platform_win.types import LogicalRect

TEXT_BOX_PADDING_PX = 4.0


def compute_annotation_pixel_font_size(font_size_pt: int, scale: float = 1.0) -> int:
    """Compute exact pixel font size shared across inline editor, live overlay, and 1:1 export."""
    return max(1, round(font_size_pt * scale * 96.0 / 72.0))


def logical_rect_to_physical_qrect(
    x: float,
    y: float,
    width: float,
    height: float,
    scale_x: float,
    scale_y: float,
    bounds: QRect,
) -> QRect:
    """Map a logical rectangle to clamped physical integer QRect with zero-size guard."""
    norm = LogicalRect(x=x, y=y, width=width, height=height).normalized()
    if norm.width <= 0.0 or norm.height <= 0.0 or scale_x <= 0.0 or scale_y <= 0.0:
        return QRect()
    left = math.floor(norm.x * scale_x)
    top = math.floor(norm.y * scale_y)
    right = math.ceil(norm.right * scale_x)
    bottom = math.ceil(norm.bottom * scale_y)
    return QRect(left, top, max(0, right - left), max(0, bottom - top)).intersected(bounds)


def pixelate_subimage(
    surface: QImage,
    physical_rect: QRect,
    block_size_px: int,
) -> tuple[QRect, QImage] | None:
    """Compute a clamped square-block Mosaic sub-image using pure PySide6 Smooth->Fast scaling."""
    if surface.isNull():
        return None
    clamped = physical_rect.intersected(surface.rect())
    if clamped.isEmpty():
        return None
    eff_block = max(2, int(block_size_px))
    small_w = max(1, round(clamped.width() / eff_block))
    small_h = max(1, round(clamped.height() / eff_block))
    crop = surface.copy(clamped)
    tiny = crop.scaled(
        small_w,
        small_h,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    mosaic = tiny.scaled(
        clamped.width(),
        clamped.height(),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.FastTransformation,
    )
    if mosaic.format() != QImage.Format.Format_ARGB32:
        mosaic = mosaic.convertToFormat(QImage.Format.Format_ARGB32)
    return (clamped, mosaic)


def render_highlighter_subrect(
    surface: QImage,
    item: HighlighterAnnotation,
    scale_x: float,
    scale_y: float,
) -> tuple[QRect, QImage] | None:
    """Render a Highlight Box using CompositionMode_Multiply onto an opaque ARGB32 sub-image."""
    if surface.isNull():
        return None
    clamped = logical_rect_to_physical_qrect(
        item.x, item.y, item.width, item.height, scale_x, scale_y, surface.rect()
    )
    if clamped.isEmpty():
        return None
    sub = surface.copy(clamped).convertToFormat(QImage.Format.Format_ARGB32)
    painter = QPainter(sub)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
        painter.fillRect(sub.rect(), QColor(item.color_hex))
    finally:
        painter.end()
    return (clamped, sub)


def render_mosaic_subrect(
    surface: QImage,
    item: MosaicAnnotation,
    scale_x: float,
    scale_y: float,
) -> tuple[QRect, QImage] | None:
    """Render a DPI-normalized Mosaic sub-image clamped strictly to surface bounds."""
    if surface.isNull():
        return None
    clamped = logical_rect_to_physical_qrect(
        item.x, item.y, item.width, item.height, scale_x, scale_y, surface.rect()
    )
    if clamped.isEmpty():
        return None
    avg_scale = (scale_x + scale_y) * 0.5
    phys_block = max(2, round(item.block_size * avg_scale))
    return pixelate_subimage(surface, clamped, phys_block)


def draw_annotation_item(
    painter: QPainter,
    item: AnnotationItem,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
) -> None:
    """Single source of truth for rendering any vector annotation onto a QPainter."""
    if isinstance(item, MosaicAnnotation):
        return

    if isinstance(item, HighlighterAnnotation):
        norm = LogicalRect(x=item.x, y=item.y, width=item.width, height=item.height).normalized()
        if norm.width <= 0.0 or norm.height <= 0.0 or scale_x <= 0.0 or scale_y <= 0.0:
            return
        left = math.floor(norm.x * scale_x)
        top = math.floor(norm.y * scale_y)
        right = math.ceil(norm.right * scale_x)
        bottom = math.ceil(norm.bottom * scale_y)
        if right <= left or bottom <= top:
            return
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.fillRect(QRect(left, top, right - left, bottom - top), QColor(item.color_hex))
        finally:
            painter.restore()
        return

    if not isinstance(
        item, (RectAnnotation, EllipseAnnotation, ArrowAnnotation, TextAnnotation)
    ):
        return

    avg_scale = (scale_x + scale_y) * 0.5
    color = QColor(item.style.color_hex)
    stroke_w = max(1.0, item.style.stroke_width * avg_scale)

    painter.save()
    try:
        if isinstance(item, RectAnnotation):
            pen = QPen(color, stroke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap, Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(
                QRectF(
                    item.x * scale_x,
                    item.y * scale_y,
                    item.width * scale_x,
                    item.height * scale_y,
                )
            )

        elif isinstance(item, EllipseAnnotation):
            pen = QPen(color, stroke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(
                QRectF(
                    item.x * scale_x,
                    item.y * scale_y,
                    item.width * scale_x,
                    item.height * scale_y,
                )
            )

        elif isinstance(item, ArrowAnnotation):
            tip_l, wing1_l, wing2_l = compute_arrow_head_polygon(
                item.start_x,
                item.start_y,
                item.end_x,
                item.end_y,
                item.style.stroke_width,
            )
            base_mid_x = 0.5 * (wing1_l[0] + wing2_l[0])
            base_mid_y = 0.5 * (wing1_l[1] + wing2_l[1])
            # Stop shaft slightly inside arrowhead base so tip stays razor-sharp
            shaft_end_x = base_mid_x + 0.25 * (tip_l[0] - base_mid_x)
            shaft_end_y = base_mid_y + 0.25 * (tip_l[1] - base_mid_y)

            pen = QPen(color, stroke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(
                QPointF(item.start_x * scale_x, item.start_y * scale_y),
                QPointF(shaft_end_x * scale_x, shaft_end_y * scale_y),
            )

            polygon = QPolygonF(
                [
                    QPointF(tip_l[0] * scale_x, tip_l[1] * scale_y),
                    QPointF(wing1_l[0] * scale_x, wing1_l[1] * scale_y),
                    QPointF(wing2_l[0] * scale_x, wing2_l[1] * scale_y),
                ]
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawPolygon(polygon)

        elif isinstance(item, TextAnnotation):
            if not item.text:
                return
            font = QFont(item.style.font_family)
            font.setPixelSize(compute_annotation_pixel_font_size(item.style.font_size, avg_scale))
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(QPen(color))

            pad_x = TEXT_BOX_PADDING_PX * scale_x
            pad_y = TEXT_BOX_PADDING_PX * scale_y
            text_rect = QRectF(
                item.x * scale_x + pad_x,
                item.y * scale_y + pad_y,
                max(1.0, item.width * scale_x - 2.0 * pad_x),
                max(1.0, item.height * scale_y - 2.0 * pad_y),
            )
            option = QTextOption(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
            painter.drawText(text_rect, item.text, option)
    finally:
        painter.restore()


class AnnotationCompositor:
    """Flattens vector annotations onto an immutable base QImage at exact 1:1 physical resolution."""

    def render(
        self,
        base_image: QImage,
        items: Sequence[AnnotationItem],
        logical_size: tuple[float, float],
    ) -> QImage:
        if base_image.isNull():
            return QImage()

        output = base_image.convertToFormat(QImage.Format.Format_ARGB32)
        if base_image.dotsPerMeterX() > 0:
            output.setDotsPerMeterX(base_image.dotsPerMeterX())
        if base_image.dotsPerMeterY() > 0:
            output.setDotsPerMeterY(base_image.dotsPerMeterY())
        if not items:
            return output

        logical_w, logical_h = logical_size
        scale_x = output.width() / logical_w if logical_w > 0 else 1.0
        scale_y = output.height() / logical_h if logical_h > 0 else 1.0

        painter: QPainter | None = None

        def _ensure_painter() -> QPainter:
            nonlocal painter
            if painter is None:
                painter = QPainter(output)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            return painter

        try:
            for item in items:
                if isinstance(item, (MosaicAnnotation, HighlighterAnnotation)):
                    if painter is not None:
                        painter.end()
                        painter = None
                    if isinstance(item, MosaicAnnotation):
                        sub_res = render_mosaic_subrect(output, item, scale_x, scale_y)
                    else:
                        sub_res = render_highlighter_subrect(output, item, scale_x, scale_y)
                    if sub_res is not None:
                        clamped_rect, sub_img = sub_res
                        active_painter = _ensure_painter()
                        active_painter.save()
                        try:
                            active_painter.setCompositionMode(
                                QPainter.CompositionMode.CompositionMode_Source
                            )
                            active_painter.drawImage(clamped_rect.topLeft(), sub_img)
                        finally:
                            active_painter.restore()
                else:
                    active_painter = _ensure_painter()
                    draw_annotation_item(active_painter, item, scale_x=scale_x, scale_y=scale_y)
        finally:
            if painter is not None:
                painter.end()

        return output
