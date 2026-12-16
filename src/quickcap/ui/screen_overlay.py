"""Per-monitor opaque frozen-backdrop overlay window for 1:1 region selection and annotation."""

from __future__ import annotations

from dataclasses import replace
import math
from typing import Callable

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QPlainTextEdit, QWidget

from quickcap.annotations.compositor import (
    AnnotationCompositor,
    TEXT_BOX_PADDING_PX,
    compute_annotation_pixel_font_size,
    draw_annotation_item,
    render_highlighter_subrect,
    render_mosaic_subrect,
)
from quickcap.annotations.document import AnnotationDocument
from quickcap.annotations.geometry import (
    HANDLE_SIZE_PX,
    HIT_TOLERANCE_PX,
    MIN_SHAPE_SIZE_PX,
    MIN_TEXT_HEIGHT_PX,
    MIN_TEXT_WIDTH_PX,
    apply_handle_resize,
    constrain_arrow_drag,
    constrain_rect_drag,
    get_item_bounds,
    get_item_handles,
    hit_test_handle,
    translate_item,
)
from quickcap.annotations.models import (
    AnnotationItem,
    AnnotationStyle,
    AnnotationTool,
    ArrowAnnotation,
    DEFAULT_HIGHLIGHTER_COLOR_HEX,
    DEFAULT_MOSAIC_BLOCK_SIZE,
    EllipseAnnotation,
    HandleKind,
    HighlighterAnnotation,
    MosaicAnnotation,
    RectAnnotation,
    TextAnnotation,
    create_annotation_id,
)
from quickcap.platform_win.display_capture import (
    local_logical_to_physical_rect,
    snap_logical_rect_to_physical_grid,
)
from quickcap.platform_win.types import (
    CaptureState,
    CapturedMonitorFrame,
    CapturedRegion,
    ChatTarget,
    LogicalRect,
    MonitorGeometry,
)
from quickcap.ui.floating_toolbar import FloatingToolbar, ToolbarContextMode
from quickcap.ui.share_popover import SharePopover
from quickcap.ui.toolbar_positioner import compute_toolbar_placement

_SELECTION_HANDLE_TOLERANCE = 8.0
_MIN_SELECTION_SIZE = 4.0


class _InlineTextEdit(QPlainTextEdit):
    """Transparent inline text editor matching draw_annotation_item() font & wrap metrics 1:1."""

    commit_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("QuickCapInlineTextEdit")
        self.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(TEXT_BOX_PADDING_PX)
        self.setViewportMargins(0, 0, 0, 0)

    def apply_annotation_style(self, style: AnnotationStyle) -> None:
        font = QFont(style.font_family)
        font.setPixelSize(compute_annotation_pixel_font_size(style.font_size, 1.0))
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)
        self.setStyleSheet(
            f"""
            QPlainTextEdit#QuickCapInlineTextEdit {{
                background-color: rgba(15, 17, 22, 90);
                color: {style.color_hex};
                border: 1.5px dashed #007AFF;
                border-radius: 3px;
                selection-background-color: #007AFF;
                selection-color: #FFFFFF;
            }}
            """
        )

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (
            mods & Qt.KeyboardModifier.ControlModifier
        ):
            self.commit_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


def _selection_handles(rect: LogicalRect) -> dict[HandleKind, tuple[float, float]]:
    norm = rect.normalized()
    left = norm.x
    top = norm.y
    right = norm.right
    bottom = norm.bottom
    mid_x = left + norm.width * 0.5
    mid_y = top + norm.height * 0.5
    return {
        HandleKind.TOP_LEFT: (left, top),
        HandleKind.TOP: (mid_x, top),
        HandleKind.TOP_RIGHT: (right, top),
        HandleKind.RIGHT: (right, mid_y),
        HandleKind.BOTTOM_RIGHT: (right, bottom),
        HandleKind.BOTTOM: (mid_x, bottom),
        HandleKind.BOTTOM_LEFT: (left, bottom),
        HandleKind.LEFT: (left, mid_y),
    }


def _cursor_for_handle(handle: HandleKind) -> Qt.CursorShape:
    if handle in (HandleKind.TOP_LEFT, HandleKind.BOTTOM_RIGHT):
        return Qt.CursorShape.SizeFDiagCursor
    if handle in (HandleKind.TOP_RIGHT, HandleKind.BOTTOM_LEFT):
        return Qt.CursorShape.SizeBDiagCursor
    if handle in (HandleKind.TOP, HandleKind.BOTTOM):
        return Qt.CursorShape.SizeVerCursor
    if handle in (HandleKind.LEFT, HandleKind.RIGHT):
        return Qt.CursorShape.SizeHorCursor
    if handle in (HandleKind.ARROW_START, HandleKind.ARROW_END):
        return Qt.CursorShape.SizeAllCursor
    if handle == HandleKind.MOVE:
        return Qt.CursorShape.SizeAllCursor
    return Qt.CursorShape.ArrowCursor


class ScreenOverlayWindow(QWidget):
    """Opaque per-monitor overlay window presenting a 1:1 frozen desktop backdrop and vector annotations."""

    selection_started = Signal(object)
    region_selected = Signal(object, object)
    region_resized = Signal(object, object, object)
    cancel_requested = Signal()
    copy_requested = Signal()
    save_requested = Signal()
    chat_share_requested = Signal(object)
    windows_share_requested = Signal()
    drag_export_started = Signal()
    style_defaults_changed = Signal(str, int, int)
    highlighter_default_changed = Signal(str)
    mosaic_default_changed = Signal(int)

    def __init__(
        self,
        monitor: MonitorGeometry,
        frozen_frame: CapturedMonitorFrame,
        default_style: AnnotationStyle,
        default_highlighter_color: str = DEFAULT_HIGHLIGHTER_COLOR_HEX,
        default_mosaic_block_size: int = DEFAULT_MOSAIC_BLOCK_SIZE,
        chat_discover_fn: Callable[[int], list[ChatTarget]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        self._monitor = monitor
        self._frozen_frame = frozen_frame
        self._backdrop_image = frozen_frame.to_qimage()
        self._backdrop_pixmap = QPixmap.fromImage(self._backdrop_image)
        self._state = CaptureState.SELECTING
        self._style = default_style
        self._highlighter_color: str = default_highlighter_color.upper()
        self._mosaic_block_size: int = int(default_mosaic_block_size)
        self._active_tool = AnnotationTool.RECT

        # Selection state
        self._selecting_drag = False
        self._select_anchor: QPointF | None = None
        self._selection_rect: LogicalRect | None = None

        # Locked region, compositor cache & document (ANNOTATING state)
        self._compositor = AnnotationCompositor()
        self._captured_region: CapturedRegion | None = None
        self._locked_image: QImage | None = None
        self._locked_pixmap: QPixmap | None = None
        self._committed_surface: QImage | None = None
        self._committed_pixmap: QPixmap | None = None
        self._committed_cache_key: tuple[int, int, str | None, int, int, float, float] | None = None
        self._drag_base_surface: QImage | None = None
        self._drag_base_pixmap: QPixmap | None = None
        self._drag_item_index: int = -1
        self._document: AnnotationDocument | None = None

        # Interactive annotation editing state
        self._draft_item: AnnotationItem | None = None
        self._draw_anchor: tuple[float, float] | None = None
        self._active_item_handle: HandleKind = HandleKind.NONE
        self._active_item_id: str | None = None
        self._move_last_pos: tuple[float, float] | None = None

        # Interactive selection border resize state
        self._resizing_selection_handle: HandleKind = HandleKind.NONE
        self._resize_selection_start_rect: LogicalRect | None = None

        # Inline text editor state
        self._text_editor: _InlineTextEdit | None = None
        self._editing_text_id: str | None = None
        self._editing_text_box: LogicalRect | None = None

        # Child widgets (strictly inside overlay local coordinate space)
        self.toolbar = FloatingToolbar(self)
        self.toolbar.hide()
        self.share_popover = SharePopover(self, discover_fn=chat_discover_fn)
        self.share_popover.hide()

        self._wire_child_widgets()

    @property
    def monitor(self) -> MonitorGeometry:
        return self._monitor

    @property
    def selection_rect(self) -> LogicalRect | None:
        return self._selection_rect

    @property
    def state(self) -> CaptureState:
        return self._state

    @property
    def active_tool(self) -> AnnotationTool:
        return self._active_tool

    @property
    def is_text_editing(self) -> bool:
        return self._text_editor is not None and self._text_editor.isVisible()

    def _wire_child_widgets(self) -> None:
        self.toolbar.tool_selected.connect(self.set_active_tool)
        self.toolbar.color_changed.connect(self._on_color_changed)
        self.toolbar.stroke_width_changed.connect(self._on_stroke_changed)
        self.toolbar.font_size_changed.connect(self._on_font_size_changed)
        self.toolbar.highlighter_color_changed.connect(self._on_highlighter_color_changed)
        self.toolbar.mosaic_block_size_changed.connect(self._on_mosaic_block_size_changed)
        self.toolbar.undo_requested.connect(self._on_undo)
        self.toolbar.redo_requested.connect(self._on_redo)
        self.toolbar.copy_requested.connect(self._on_copy_requested)
        self.toolbar.save_requested.connect(self._on_save_requested)
        self.toolbar.share_menu_requested.connect(self._on_share_menu_requested)
        self.toolbar.drag_export_started.connect(self._on_drag_export_started)
        self.toolbar.close_requested.connect(self.cancel_requested.emit)

        self.share_popover.chat_target_selected.connect(self._on_chat_target_selected)
        self.share_popover.drag_export_started.connect(self._on_drag_export_started)
        self.share_popover.windows_share_requested.connect(self._on_windows_share_requested)
        self.share_popover.copy_requested.connect(self._on_copy_requested)

    def enter_annotating(
        self,
        region: CapturedRegion,
        document: AnnotationDocument,
    ) -> None:
        """Lock captured 1:1 region as background and show edge-clamped FloatingToolbar."""
        self._state = CaptureState.ANNOTATING
        self._document = document
        self.update_captured_region(region)
        self.toolbar.set_active_tool(self._active_tool)
        self._sync_toolbar_context()
        self._sync_undo_redo_buttons()
        self.toolbar.show()
        self.toolbar.raise_()
        self._reposition_toolbar()
        self._update_cursor(QPointF(0, 0))
        self.update()

    def update_captured_region(self, region: CapturedRegion) -> None:
        self._captured_region = region
        self._selection_rect = region.selection_local_logical.normalized()
        self._locked_image = region.to_qimage()
        self._locked_pixmap = QPixmap.fromImage(self._locked_image)
        self._invalidate_surface_cache()
        self._clear_drag_layer_cache()
        if self._state == CaptureState.ANNOTATING:
            self._reposition_toolbar()
        self.update()

    def set_active_tool(self, tool: AnnotationTool) -> None:
        self.commit_active_text_editor()
        self._clear_drag_layer_cache()
        self._active_tool = tool
        self.toolbar.set_active_tool(tool)
        if tool != AnnotationTool.SELECT and self._document is not None:
            self._document.select(None)
        self._sync_toolbar_context()
        self.update()

    def _resolve_context_mode(self) -> ToolbarContextMode:
        if self._active_tool in (
            AnnotationTool.RECT,
            AnnotationTool.ELLIPSE,
            AnnotationTool.ARROW,
        ):
            return "shape"
        if self._active_tool == AnnotationTool.TEXT:
            return "text"
        if self._active_tool == AnnotationTool.HIGHLIGHTER:
            return "highlighter"
        if self._active_tool == AnnotationTool.MOSAIC:
            return "mosaic"
        sel_item = self._document.selected_item if self._document is not None else None
        if sel_item is None:
            return "select_empty"
        if isinstance(sel_item, TextAnnotation):
            return "text"
        if isinstance(sel_item, HighlighterAnnotation):
            return "highlighter"
        if isinstance(sel_item, MosaicAnnotation):
            return "mosaic"
        return "shape"

    def _sync_toolbar_context(self) -> None:
        mode = self._resolve_context_mode()
        self.toolbar.set_context_mode(mode)
        sel_item = self._document.selected_item if self._document is not None else None
        if isinstance(
            sel_item, (RectAnnotation, EllipseAnnotation, ArrowAnnotation, TextAnnotation)
        ):
            self.toolbar.set_style(
                sel_item.style.color_hex,
                sel_item.style.stroke_width,
                sel_item.style.font_size,
            )
        else:
            self.toolbar.set_style(
                self._style.color_hex, self._style.stroke_width, self._style.font_size
            )
        if isinstance(sel_item, HighlighterAnnotation):
            self.toolbar.set_highlighter_color(sel_item.color_hex)
        else:
            self.toolbar.set_highlighter_color(self._highlighter_color)
        if isinstance(sel_item, MosaicAnnotation):
            self.toolbar.set_mosaic_block_size(sel_item.block_size)
        else:
            self.toolbar.set_mosaic_block_size(self._mosaic_block_size)

    def _invalidate_surface_cache(self) -> None:
        self._committed_surface = None
        self._committed_pixmap = None
        self._committed_cache_key = None

    def _clear_drag_layer_cache(self) -> None:
        self._drag_base_surface = None
        self._drag_base_pixmap = None
        self._drag_item_index = -1

    def _prepare_drag_layer_cache(self, item_id: str) -> None:
        self._clear_drag_layer_cache()
        if (
            self._locked_image is None
            or self._locked_image.isNull()
            or self._document is None
            or self._selection_rect is None
        ):
            return
        idx = self._document.index_of(item_id)
        if idx < 0:
            return
        sel = self._selection_rect.normalized()
        prefix_items = [
            it for it in self._document.items[:idx] if it.id != self._editing_text_id
        ]
        base_surface = self._compositor.render(
            self._locked_image, prefix_items, (sel.width, sel.height)
        )
        self._drag_base_surface = base_surface
        self._drag_base_pixmap = QPixmap.fromImage(base_surface)
        self._drag_item_index = idx

    def _compute_scale_factors(self) -> tuple[float, float]:
        if (
            self._locked_image is None
            or self._locked_image.isNull()
            or self._selection_rect is None
        ):
            return (1.0, 1.0)
        sel = self._selection_rect.normalized()
        scale_x = self._locked_image.width() / sel.width if sel.width > 0 else 1.0
        scale_y = self._locked_image.height() / sel.height if sel.height > 0 else 1.0
        return (scale_x, scale_y)

    def _ensure_committed_surface(self) -> tuple[QImage | None, QPixmap | None]:
        if (
            self._locked_image is None
            or self._locked_image.isNull()
            or self._selection_rect is None
        ):
            return (None, None)
        sel = self._selection_rect.normalized()
        doc = self._document
        cache_key = (
            id(doc) if doc is not None else 0,
            doc.revision if doc is not None else -1,
            self._editing_text_id,
            self._locked_image.width(),
            self._locked_image.height(),
            sel.width,
            sel.height,
        )
        if (
            self._committed_cache_key == cache_key
            and self._committed_surface is not None
            and self._committed_pixmap is not None
        ):
            return (self._committed_surface, self._committed_pixmap)

        items = (
            [it for it in doc.items if it.id != self._editing_text_id]
            if doc is not None
            else []
        )
        surface = self._compositor.render(self._locked_image, items, (sel.width, sel.height))
        pixmap = QPixmap.fromImage(surface)
        self._committed_surface = surface
        self._committed_pixmap = pixmap
        self._committed_cache_key = cache_key
        return (surface, pixmap)

    def _monitor_scale_factors(self) -> tuple[float, float]:
        sx = self._monitor.physical_width / max(1, self._monitor.logical_width)
        sy = self._monitor.physical_height / max(1, self._monitor.logical_height)
        return (sx, sy)

    def _paint_pixmap_device_pixel_exact(
        self,
        painter: QPainter,
        pixmap: QPixmap,
        phys_rel_x: int,
        phys_rel_y: int,
    ) -> None:
        if pixmap.isNull():
            return
        scale_x, scale_y = self._monitor_scale_factors()
        widget_dpr = float(self.devicePixelRatioF() or 1.0)
        painter.save()
        try:
            if abs(widget_dpr - scale_x) < 1e-4 and abs(widget_dpr - scale_y) < 1e-4:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                painter.scale(1.0 / widget_dpr, 1.0 / widget_dpr)
                painter.drawPixmap(phys_rel_x, phys_rel_y, pixmap)
            else:
                target = QRectF(
                    phys_rel_x / scale_x,
                    phys_rel_y / scale_y,
                    pixmap.width() / scale_x,
                    pixmap.height() / scale_y,
                )
                painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
        finally:
            painter.restore()

    def _paint_qimage_device_pixel_exact(
        self,
        painter: QPainter,
        image: QImage,
        phys_rel_x: int,
        phys_rel_y: int,
    ) -> None:
        if image.isNull():
            return
        scale_x, scale_y = self._monitor_scale_factors()
        widget_dpr = float(self.devicePixelRatioF() or 1.0)
        painter.save()
        try:
            if abs(widget_dpr - scale_x) < 1e-4 and abs(widget_dpr - scale_y) < 1e-4:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                painter.scale(1.0 / widget_dpr, 1.0 / widget_dpr)
                painter.drawImage(phys_rel_x, phys_rel_y, image)
            else:
                target = QRectF(
                    phys_rel_x / scale_x,
                    phys_rel_y / scale_y,
                    image.width() / scale_x,
                    image.height() / scale_y,
                )
                painter.drawImage(target, image, QRectF(image.rect()))
        finally:
            painter.restore()

    def _draw_mosaic_draft_border(self, painter: QPainter, item: MosaicAnnotation) -> None:
        norm = LogicalRect(item.x, item.y, item.width, item.height).normalized()
        if norm.width <= 0.0 or norm.height <= 0.0:
            return
        painter.save()
        try:
            painter.setPen(QPen(QColor("#007AFF"), 1.0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(norm.x, norm.y, norm.width, norm.height))
        finally:
            painter.restore()

    def _reposition_toolbar(self) -> None:
        if self._selection_rect is None:
            return
        self.toolbar.adjustSize()
        size = self.toolbar.sizeHint()
        placement = compute_toolbar_placement(
            selection_rect=self._selection_rect,
            toolbar_width=size.width(),
            toolbar_height=size.height(),
            screen_width=max(1, self.width()),
            screen_height=max(1, self.height()),
        )
        self.toolbar.move(placement.x, placement.y)

    def _sync_undo_redo_buttons(self) -> None:
        if self._document is None:
            self.toolbar.set_undo_redo_enabled(False, False)
            return
        self.toolbar.set_undo_redo_enabled(self._document.can_undo, self._document.can_redo)

    def _on_color_changed(self, color_hex: str) -> None:
        self._style = replace(self._style, color_hex=color_hex)
        if self._document is not None and self._document.set_selected_style(color_hex=color_hex):
            self._sync_undo_redo_buttons()
        if self._text_editor is not None:
            self._text_editor.apply_annotation_style(self._style)
        self.style_defaults_changed.emit(
            self._style.color_hex, self._style.stroke_width, self._style.font_size
        )
        self.update()

    def _on_stroke_changed(self, width_px: int) -> None:
        self._style = replace(self._style, stroke_width=width_px)
        if self._document is not None and self._document.set_selected_style(stroke_width=width_px):
            self._sync_undo_redo_buttons()
        self.style_defaults_changed.emit(
            self._style.color_hex, self._style.stroke_width, self._style.font_size
        )
        self.update()

    def _on_font_size_changed(self, font_pt: int) -> None:
        self._style = replace(self._style, font_size=font_pt)
        if self._document is not None and self._document.set_selected_style(font_size=font_pt):
            self._sync_undo_redo_buttons()
        if self._text_editor is not None:
            self._text_editor.apply_annotation_style(self._style)
        self.style_defaults_changed.emit(
            self._style.color_hex, self._style.stroke_width, self._style.font_size
        )
        self.update()

    def _on_highlighter_color_changed(self, color_hex: str) -> None:
        normalized = color_hex.upper()
        self._highlighter_color = normalized
        if self._document is not None and self._document.set_selected_highlighter_color(normalized):
            self._sync_undo_redo_buttons()
        self.highlighter_default_changed.emit(normalized)
        self.update()

    def _on_mosaic_block_size_changed(self, block_size: int) -> None:
        self._mosaic_block_size = int(block_size)
        if self._document is not None and self._document.set_selected_mosaic_block_size(
            self._mosaic_block_size
        ):
            self._sync_undo_redo_buttons()
        self.mosaic_default_changed.emit(self._mosaic_block_size)
        self.update()

    def _on_undo(self) -> None:
        self.commit_active_text_editor()
        self._clear_drag_layer_cache()
        if self._document is not None and self._document.undo():
            self._sync_undo_redo_buttons()
            self._sync_toolbar_context()
            self.update()

    def _on_redo(self) -> None:
        self.commit_active_text_editor()
        self._clear_drag_layer_cache()
        if self._document is not None and self._document.redo():
            self._sync_undo_redo_buttons()
            self._sync_toolbar_context()
            self.update()

    def _on_copy_requested(self) -> None:
        self.commit_active_text_editor()
        self.share_popover.hide()
        self.copy_requested.emit()

    def _on_save_requested(self) -> None:
        self.commit_active_text_editor()
        self.share_popover.hide()
        self.save_requested.emit()

    def _on_share_menu_requested(self, anchor_in_overlay: QPoint) -> None:
        self.commit_active_text_editor()
        if self.share_popover.isVisible():
            self.share_popover.hide()
            return
        self.share_popover.open_at(
            anchor_in_overlay=anchor_in_overlay,
            screen_width=max(1, self.width()),
            screen_height=max(1, self.height()),
            avoid_rect=self.toolbar.geometry(),
        )

    def _on_chat_target_selected(self, target: ChatTarget) -> None:
        self.commit_active_text_editor()
        self.chat_share_requested.emit(target)

    def _on_windows_share_requested(self) -> None:
        self.commit_active_text_editor()
        self.windows_share_requested.emit()

    def _on_drag_export_started(self) -> None:
        self.commit_active_text_editor()
        self.drag_export_started.emit()

    # ---- Inline Text Annotation Editor ----

    def _open_inline_text_editor(
        self,
        box_rel: LogicalRect,
        initial_text: str = "",
        editing_item_id: str | None = None,
        style: AnnotationStyle | None = None,
    ) -> None:
        if self._selection_rect is None:
            return
        self.commit_active_text_editor()

        sel = self._selection_rect
        norm = box_rel.normalized()
        width = max(MIN_TEXT_WIDTH_PX, norm.width)
        height = max(MIN_TEXT_HEIGHT_PX, norm.height)
        rel_x = max(0.0, min(norm.x, max(0.0, sel.width - width)))
        rel_y = max(0.0, min(norm.y, max(0.0, sel.height - height)))

        editor = _InlineTextEdit(self)
        active_style = style or self._style
        editor.apply_annotation_style(active_style)
        editor.setPlainText(initial_text)
        editor.setGeometry(
            QRect(
                round(sel.x + rel_x),
                round(sel.y + rel_y),
                round(width),
                round(height),
            )
        )
        editor.commit_requested.connect(self.commit_active_text_editor)
        editor.cancel_requested.connect(self._cancel_active_text_editor)
        editor.textChanged.connect(self._auto_grow_text_editor)
        editor.show()
        editor.raise_()
        editor.setFocus(Qt.FocusReason.MouseFocusReason)
        cursor = editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        editor.setTextCursor(cursor)

        self._text_editor = editor
        self._editing_text_id = editing_item_id
        self._editing_text_box = LogicalRect(rel_x, rel_y, width, height)
        self.update()

    def _auto_grow_text_editor(self) -> None:
        if self._text_editor is None or self._selection_rect is None or self._editing_text_box is None:
            return
        doc_h = self._text_editor.document().size().height()
        line_h = self._text_editor.fontMetrics().lineSpacing()
        needed_h = max(MIN_TEXT_HEIGHT_PX, doc_h * line_h + 12.0)
        max_h = max(MIN_TEXT_HEIGHT_PX, self._selection_rect.height - self._editing_text_box.y)
        new_h = min(max_h, max(self._editing_text_box.height, needed_h))
        if abs(new_h - self._editing_text_box.height) >= 2.0:
            self._editing_text_box = replace(self._editing_text_box, height=new_h)
            self._text_editor.resize(round(self._editing_text_box.width), round(new_h))

    def commit_active_text_editor(self) -> None:
        if self._text_editor is None:
            return
        editor = self._text_editor
        editing_id = self._editing_text_id
        box = self._editing_text_box
        text = editor.toPlainText().rstrip("\n")

        self._text_editor = None
        self._editing_text_id = None
        self._editing_text_box = None
        editor.hide()
        editor.deleteLater()

        if self._document is not None and box is not None:
            if editing_id is not None:
                existing = self._document.get_item(editing_id)
                if isinstance(existing, TextAnnotation):
                    if text.strip():
                        self._document.update_item(
                            replace(existing, text=text, width=box.width, height=box.height),
                            record_undo=True,
                        )
                    else:
                        self._document.select(editing_id)
                        self._document.delete_selected()
            elif text.strip():
                item = TextAnnotation(
                    id=create_annotation_id(),
                    style=self._style,
                    x=box.x,
                    y=box.y,
                    width=max(MIN_TEXT_WIDTH_PX, box.width),
                    height=max(MIN_TEXT_HEIGHT_PX, box.height),
                    text=text,
                )
                self._document.add_item(item)

        self._sync_undo_redo_buttons()
        self._sync_toolbar_context()
        self.setFocus()
        self.update()

    def _cancel_active_text_editor(self) -> None:
        if self._text_editor is None:
            return
        editor = self._text_editor
        self._text_editor = None
        self._editing_text_id = None
        self._editing_text_box = None
        editor.hide()
        editor.deleteLater()
        self._sync_toolbar_context()
        self.setFocus()
        self.update()

    # ---- Coordinate Helpers ----

    def _to_selection_rel(self, pos: QPointF) -> tuple[float, float]:
        assert self._selection_rect is not None
        return (pos.x() - self._selection_rect.x, pos.y() - self._selection_rect.y)

    def _point_in_selection(self, pos: QPointF) -> bool:
        if self._selection_rect is None:
            return False
        s = self._selection_rect
        return s.x <= pos.x() <= s.right and s.y <= pos.y() <= s.bottom

    def _hit_test_selection_handle(self, pos: QPointF) -> HandleKind:
        if self._selection_rect is None:
            return HandleKind.NONE
        best = HandleKind.NONE
        best_dist = _SELECTION_HANDLE_TOLERANCE
        for kind, (hx, hy) in _selection_handles(self._selection_rect).items():
            dist = math.hypot(pos.x() - hx, pos.y() - hy)
            if dist <= best_dist:
                best_dist = dist
                best = kind
        return best

    def _apply_selection_handle_drag(self, handle: HandleKind, pos: QPointF) -> LogicalRect:
        assert self._resize_selection_start_rect is not None
        start = self._resize_selection_start_rect
        left, top, right, bottom = start.x, start.y, start.right, start.bottom
        px = max(0.0, min(float(self.width()), pos.x()))
        py = max(0.0, min(float(self.height()), pos.y()))

        if handle in (HandleKind.TOP_LEFT, HandleKind.LEFT, HandleKind.BOTTOM_LEFT):
            left = px
        if handle in (HandleKind.TOP_RIGHT, HandleKind.RIGHT, HandleKind.BOTTOM_RIGHT):
            right = px
        if handle in (HandleKind.TOP_LEFT, HandleKind.TOP, HandleKind.TOP_RIGHT):
            top = py
        if handle in (HandleKind.BOTTOM_LEFT, HandleKind.BOTTOM, HandleKind.BOTTOM_RIGHT):
            bottom = py

        raw_rect = LogicalRect(x=left, y=top, width=right - left, height=bottom - top).normalized()
        snapped, _ = snap_logical_rect_to_physical_grid(self._monitor, raw_rect)
        return snapped

    def _update_cursor(self, pos: QPointF) -> None:
        if self._state == CaptureState.SELECTING:
            self.setCursor(Qt.CursorShape.CrossCursor)
            return

        if self._document is not None and self._selection_rect is not None:
            rel_x, rel_y = self._to_selection_rel(pos)
            sel_item = self._document.selected_item
            if sel_item is not None:
                h = hit_test_handle(sel_item, rel_x, rel_y, HIT_TOLERANCE_PX)
                if h != HandleKind.NONE:
                    self.setCursor(_cursor_for_handle(h))
                    return

        sel_handle = self._hit_test_selection_handle(pos)
        if sel_handle != HandleKind.NONE:
            self.setCursor(_cursor_for_handle(sel_handle))
            return

        if self._point_in_selection(pos):
            if self._active_tool == AnnotationTool.TEXT:
                self.setCursor(Qt.CursorShape.IBeamCursor)
            elif self._active_tool == AnnotationTool.SELECT:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    # ---- Mouse Events ----

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            if self.share_popover.isVisible():
                self.share_popover.hide()
            elif self._state == CaptureState.SELECTING and self._selecting_drag:
                self._selecting_drag = False
                self._selection_rect = None
                self.update()
            event.accept()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        pos = event.position()

        if self.share_popover.isVisible() and not self.share_popover.geometry().contains(pos.toPoint()):
            self.share_popover.hide()
            event.accept()
            return

        if self._text_editor is not None and not self._text_editor.geometry().contains(pos.toPoint()):
            self.commit_active_text_editor()

        if self._state == CaptureState.SELECTING:
            self._selecting_drag = True
            self._select_anchor = pos
            self._selection_rect = LogicalRect(pos.x(), pos.y(), 0.0, 0.0)
            self.selection_started.emit(self._monitor)
            self.update()
            event.accept()
            return

        if self._state != CaptureState.ANNOTATING or self._selection_rect is None or self._document is None:
            return

        rel_x, rel_y = self._to_selection_rel(pos)

        # 1. Active selected annotation handle takes priority
        selected_item = self._document.selected_item
        if selected_item is not None:
            item_handle = hit_test_handle(selected_item, rel_x, rel_y, HIT_TOLERANCE_PX)
            if item_handle != HandleKind.NONE:
                self._active_item_handle = item_handle
                self._active_item_id = selected_item.id
                self._document.begin_transaction()
                self._prepare_drag_layer_cache(selected_item.id)
                event.accept()
                return

        # 2. Selection border 8 handles (for re-framing region cleanly)
        sel_handle = self._hit_test_selection_handle(pos)
        if sel_handle != HandleKind.NONE:
            self._resizing_selection_handle = sel_handle
            self._resize_selection_start_rect = self._selection_rect
            self.toolbar.hide()
            self.update()
            event.accept()
            return

        if not self._point_in_selection(pos):
            self._document.select(None)
            self._sync_toolbar_context()
            self.update()
            event.accept()
            return

        # 3. Tool-specific action inside selection
        if self._active_tool == AnnotationTool.SELECT:
            hit_id = self._document.select_at(rel_x, rel_y, HIT_TOLERANCE_PX)
            if hit_id is not None:
                hit_item = self._document.selected_item
                if isinstance(
                    hit_item, (RectAnnotation, EllipseAnnotation, ArrowAnnotation, TextAnnotation)
                ):
                    self._style = hit_item.style
                self._active_item_handle = HandleKind.MOVE
                self._active_item_id = hit_id
                self._move_last_pos = (rel_x, rel_y)
                self._document.begin_transaction()
                self._prepare_drag_layer_cache(hit_id)
            self._sync_toolbar_context()
            self.update()
            event.accept()
            return

        if self._active_tool == AnnotationTool.TEXT:
            hit_id = self._document.select_at(rel_x, rel_y, HIT_TOLERANCE_PX)
            hit_item = self._document.selected_item if hit_id else None
            if isinstance(hit_item, TextAnnotation):
                self._active_item_handle = HandleKind.MOVE
                self._active_item_id = hit_item.id
                self._move_last_pos = (rel_x, rel_y)
                self._document.begin_transaction()
                self._prepare_drag_layer_cache(hit_item.id)
                self._sync_toolbar_context()
                self.update()
                event.accept()
                return
            self._document.select(None)
            default_w = min(220.0, max(MIN_TEXT_WIDTH_PX, self._selection_rect.width - rel_x))
            default_h = max(MIN_TEXT_HEIGHT_PX, float(compute_annotation_pixel_font_size(self._style.font_size) + 14))
            self._open_inline_text_editor(
                LogicalRect(rel_x, rel_y, default_w, default_h),
                initial_text="",
                editing_item_id=None,
            )
            self._sync_toolbar_context()
            event.accept()
            return

        # 4. Start drawing Rect / Ellipse / Arrow / Highlighter / Mosaic
        self._draw_anchor = (rel_x, rel_y)
        new_id = create_annotation_id()
        if self._active_tool == AnnotationTool.RECT:
            self._draft_item = RectAnnotation(new_id, self._style, rel_x, rel_y, 0.0, 0.0)
        elif self._active_tool == AnnotationTool.ELLIPSE:
            self._draft_item = EllipseAnnotation(new_id, self._style, rel_x, rel_y, 0.0, 0.0)
        elif self._active_tool == AnnotationTool.ARROW:
            self._draft_item = ArrowAnnotation(new_id, self._style, rel_x, rel_y, rel_x, rel_y)
        elif self._active_tool == AnnotationTool.HIGHLIGHTER:
            self._draft_item = HighlighterAnnotation(
                new_id, self._highlighter_color, rel_x, rel_y, 0.0, 0.0
            )
        elif self._active_tool == AnnotationTool.MOSAIC:
            self._draft_item = MosaicAnnotation(
                new_id, self._mosaic_block_size, rel_x, rel_y, 0.0, 0.0
            )
        self.update()
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        shift_held = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)

        if self._state == CaptureState.SELECTING and self._selecting_drag and self._select_anchor is not None:
            raw_rect = LogicalRect(
                x=self._select_anchor.x(),
                y=self._select_anchor.y(),
                width=pos.x() - self._select_anchor.x(),
                height=pos.y() - self._select_anchor.y(),
            ).normalized()
            snapped, _ = snap_logical_rect_to_physical_grid(self._monitor, raw_rect)
            self._selection_rect = snapped
            self.update()
            event.accept()
            return

        if self._resizing_selection_handle != HandleKind.NONE:
            self._selection_rect = self._apply_selection_handle_drag(
                self._resizing_selection_handle, pos
            )
            self.update()
            event.accept()
            return

        if self._state == CaptureState.ANNOTATING and self._selection_rect is not None and self._document is not None:
            rel_x, rel_y = self._to_selection_rel(pos)

            if self._active_item_id is not None and self._active_item_handle != HandleKind.NONE:
                item = self._document.get_item(self._active_item_id)
                if item is not None:
                    if self._active_item_handle == HandleKind.MOVE and self._move_last_pos is not None:
                        dx = rel_x - self._move_last_pos[0]
                        dy = rel_y - self._move_last_pos[1]
                        self._move_last_pos = (rel_x, rel_y)
                        self._document.update_item(translate_item(item, dx, dy), record_undo=False)
                    else:
                        resized = apply_handle_resize(
                            item, self._active_item_handle, rel_x, rel_y, keep_aspect=shift_held
                        )
                        self._document.update_item(resized, record_undo=False)
                    self.update()
                event.accept()
                return

            if self._draft_item is not None and self._draw_anchor is not None:
                ax, ay = self._draw_anchor
                if isinstance(
                    self._draft_item,
                    (RectAnnotation, EllipseAnnotation, HighlighterAnnotation, MosaicAnnotation),
                ):
                    r = constrain_rect_drag(ax, ay, rel_x, rel_y, keep_square=shift_held)
                    self._draft_item = replace(
                        self._draft_item, x=r.x, y=r.y, width=r.width, height=r.height
                    )
                elif isinstance(self._draft_item, ArrowAnnotation):
                    ex, ey = constrain_arrow_drag(ax, ay, rel_x, rel_y, snap_45_deg=shift_held)
                    self._draft_item = replace(self._draft_item, end_x=ex, end_y=ey)
                self.update()
                event.accept()
                return

        self._update_cursor(pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return

        if self._state == CaptureState.SELECTING and self._selecting_drag:
            self._selecting_drag = False
            self._select_anchor = None
            if self._selection_rect is not None and self._selection_rect.is_valid_selection(_MIN_SELECTION_SIZE):
                snapped, _ = snap_logical_rect_to_physical_grid(self._monitor, self._selection_rect)
                self._selection_rect = snapped
                self.region_selected.emit(self._monitor, snapped)
            else:
                self._selection_rect = None
                self.update()
            event.accept()
            return

        if self._resizing_selection_handle != HandleKind.NONE:
            old_rect = self._resize_selection_start_rect
            new_rect = self._selection_rect
            self._resizing_selection_handle = HandleKind.NONE
            self._resize_selection_start_rect = None
            if (
                old_rect is not None
                and new_rect is not None
                and new_rect.is_valid_selection(_MIN_SELECTION_SIZE)
                and new_rect != old_rect
            ):
                self.region_resized.emit(self._monitor, old_rect, new_rect.normalized())
            else:
                self._selection_rect = old_rect
            self.toolbar.show()
            self._reposition_toolbar()
            self.update()
            event.accept()
            return

        if self._active_item_id is not None and self._document is not None:
            self._document.commit_transaction()
            self._clear_drag_layer_cache()
            self._active_item_id = None
            self._active_item_handle = HandleKind.NONE
            self._move_last_pos = None
            self._sync_undo_redo_buttons()
            self._sync_toolbar_context()
            self.update()
            event.accept()
            return

        if self._draft_item is not None and self._document is not None:
            draft = self._draft_item
            self._draft_item = None
            self._draw_anchor = None
            valid = False
            if isinstance(
                draft,
                (RectAnnotation, EllipseAnnotation, HighlighterAnnotation, MosaicAnnotation),
            ):
                valid = draft.width >= MIN_SHAPE_SIZE_PX and draft.height >= MIN_SHAPE_SIZE_PX
            elif isinstance(draft, ArrowAnnotation):
                valid = math.hypot(draft.end_x - draft.start_x, draft.end_y - draft.start_y) >= MIN_SHAPE_SIZE_PX
            if valid:
                self._document.add_item(draft)
                self._sync_undo_redo_buttons()
                self._sync_toolbar_context()
            self.update()
            event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._state == CaptureState.ANNOTATING
            and self._selection_rect is not None
            and self._document is not None
        ):
            rel_x, rel_y = self._to_selection_rel(event.position())
            hit_id = self._document.select_at(rel_x, rel_y, HIT_TOLERANCE_PX)
            item = self._document.selected_item if hit_id else None
            if isinstance(item, TextAnnotation):
                self._open_inline_text_editor(
                    LogicalRect(item.x, item.y, item.width, item.height),
                    initial_text=item.text,
                    editing_item_id=item.id,
                    style=item.style,
                )
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    # ---- Keyboard Events ----

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self.is_text_editing:
            super().keyPressEvent(event)
            return

        key = event.key()
        mods = event.modifiers()

        if key == Qt.Key.Key_Escape:
            if self.share_popover.isVisible():
                self.share_popover.hide()
            else:
                self.cancel_requested.emit()
            event.accept()
            return

        if self._state != CaptureState.ANNOTATING:
            return

        if mods & Qt.KeyboardModifier.ControlModifier:
            if key == Qt.Key.Key_Z:
                if mods & Qt.KeyboardModifier.ShiftModifier:
                    self._on_redo()
                else:
                    self._on_undo()
                event.accept()
                return
            if key == Qt.Key.Key_Y:
                self._on_redo()
                event.accept()
                return
            if key == Qt.Key.Key_C:
                self._on_copy_requested()
                event.accept()
                return
            if key == Qt.Key.Key_S:
                self._on_save_requested()
                event.accept()
                return

        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self._document is not None and self._document.delete_selected():
                self._clear_drag_layer_cache()
                self._sync_undo_redo_buttons()
                self._sync_toolbar_context()
                self.update()
            event.accept()
            return

        shortcut_map = {
            Qt.Key.Key_V: AnnotationTool.SELECT,
            Qt.Key.Key_R: AnnotationTool.RECT,
            Qt.Key.Key_E: AnnotationTool.ELLIPSE,
            Qt.Key.Key_A: AnnotationTool.ARROW,
            Qt.Key.Key_T: AnnotationTool.TEXT,
            Qt.Key.Key_H: AnnotationTool.HIGHLIGHTER,
            Qt.Key.Key_M: AnnotationTool.MOSAIC,
        }
        if mods == Qt.KeyboardModifier.NoModifier and key in shortcut_map:
            self.set_active_tool(shortcut_map[key])
            event.accept()
            return

        super().keyPressEvent(event)

    # ---- Painting ----

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

            full_rect = QRectF(0.0, 0.0, float(self.width()), float(self.height()))

            # 1. Paint 1:1 frozen full-monitor desktop backdrop without bilinear resampling
            self._paint_pixmap_device_pixel_exact(painter, self._backdrop_pixmap, 0, 0)

            if self._selection_rect is None:
                painter.fillRect(full_rect, QColor(0, 0, 0, 48))
                return

            sel = self._selection_rect.normalized()
            sel_qrect = QRectF(sel.x, sel.y, sel.width, sel.height)

            # 2. Dim area outside selection (cutout reveals 1:1 frozen backdrop directly)
            outer_path = QPainterPath()
            outer_path.addRect(full_rect)
            inner_path = QPainterPath()
            inner_path.addRect(sel_qrect)
            mask_path = outer_path.subtracted(inner_path)
            painter.fillPath(mask_path, QColor(0, 0, 0, 96))

            # 3. ANNOTATING: 1:1 device-pixel WYSIWYG True Z-Order rendering
            if (
                self._state == CaptureState.ANNOTATING
                and self._captured_region is not None
                and self._locked_image is not None
                and not self._locked_image.isNull()
                and self._resizing_selection_handle == HandleKind.NONE
            ):
                phys_rel_x = (
                    self._captured_region.selection_physical.left - self._monitor.physical_left
                )
                phys_rel_y = (
                    self._captured_region.selection_physical.top - self._monitor.physical_top
                )
                scale_x, scale_y = self._compute_scale_factors()

                # Interactive drag/resize of existing item (uses split-layer drag cache)
                if (
                    self._active_item_id is not None
                    and self._drag_base_surface is not None
                    and self._drag_base_pixmap is not None
                    and self._drag_item_index >= 0
                    and self._document is not None
                ):
                    tail_items = [
                        it
                        for it in self._document.items[self._drag_item_index :]
                        if it.id != self._editing_text_id
                    ]
                    if len(tail_items) == 1:
                        self._paint_pixmap_device_pixel_exact(
                            painter, self._drag_base_pixmap, phys_rel_x, phys_rel_y
                        )
                        active_item = tail_items[0]
                        if isinstance(active_item, HighlighterAnnotation):
                            sub_res = render_highlighter_subrect(
                                self._drag_base_surface, active_item, scale_x, scale_y
                            )
                            if sub_res is not None:
                                clamped, sub_img = sub_res
                                painter.save()
                                try:
                                    painter.setClipRect(sel_qrect)
                                    self._paint_qimage_device_pixel_exact(
                                        painter,
                                        sub_img,
                                        phys_rel_x + clamped.x(),
                                        phys_rel_y + clamped.y(),
                                    )
                                finally:
                                    painter.restore()
                        elif isinstance(active_item, MosaicAnnotation):
                            sub_res = render_mosaic_subrect(
                                self._drag_base_surface, active_item, scale_x, scale_y
                            )
                            if sub_res is not None:
                                clamped, sub_img = sub_res
                                painter.save()
                                try:
                                    painter.setClipRect(sel_qrect)
                                    self._paint_qimage_device_pixel_exact(
                                        painter,
                                        sub_img,
                                        phys_rel_x + clamped.x(),
                                        phys_rel_y + clamped.y(),
                                    )
                                finally:
                                    painter.restore()
                        else:
                            painter.save()
                            try:
                                painter.setClipRect(sel_qrect)
                                painter.translate(sel.x, sel.y)
                                draw_annotation_item(painter, active_item, scale_x=1.0, scale_y=1.0)
                            finally:
                                painter.restore()
                    elif len(tail_items) > 1:
                        composed = self._compositor.render(
                            self._drag_base_surface, tail_items, (sel.width, sel.height)
                        )
                        self._paint_qimage_device_pixel_exact(
                            painter, composed, phys_rel_x, phys_rel_y
                        )
                    else:
                        self._paint_pixmap_device_pixel_exact(
                            painter, self._drag_base_pixmap, phys_rel_x, phys_rel_y
                        )
                else:
                    # Idle or drawing new _draft_item (uses committed surface cache)
                    committed_surface, committed_pixmap = self._ensure_committed_surface()
                    if committed_pixmap is not None and not committed_pixmap.isNull():
                        self._paint_pixmap_device_pixel_exact(
                            painter, committed_pixmap, phys_rel_x, phys_rel_y
                        )
                    if self._draft_item is not None and committed_surface is not None:
                        if isinstance(self._draft_item, HighlighterAnnotation):
                            sub_res = render_highlighter_subrect(
                                committed_surface, self._draft_item, scale_x, scale_y
                            )
                            if sub_res is not None:
                                clamped, sub_img = sub_res
                                painter.save()
                                try:
                                    painter.setClipRect(sel_qrect)
                                    self._paint_qimage_device_pixel_exact(
                                        painter,
                                        sub_img,
                                        phys_rel_x + clamped.x(),
                                        phys_rel_y + clamped.y(),
                                    )
                                finally:
                                    painter.restore()
                        elif isinstance(self._draft_item, MosaicAnnotation):
                            sub_res = render_mosaic_subrect(
                                committed_surface, self._draft_item, scale_x, scale_y
                            )
                            if sub_res is not None:
                                clamped, sub_img = sub_res
                                painter.save()
                                try:
                                    painter.setClipRect(sel_qrect)
                                    self._paint_qimage_device_pixel_exact(
                                        painter,
                                        sub_img,
                                        phys_rel_x + clamped.x(),
                                        phys_rel_y + clamped.y(),
                                    )
                                finally:
                                    painter.restore()
                            painter.save()
                            try:
                                painter.setClipRect(sel_qrect)
                                painter.translate(sel.x, sel.y)
                                self._draw_mosaic_draft_border(painter, self._draft_item)
                            finally:
                                painter.restore()
                        else:
                            painter.save()
                            try:
                                painter.setClipRect(sel_qrect)
                                painter.translate(sel.x, sel.y)
                                draw_annotation_item(
                                    painter, self._draft_item, scale_x=1.0, scale_y=1.0
                                )
                            finally:
                                painter.restore()

                # Active item selection handles overlay
                if self._document is not None:
                    sel_item = self._document.selected_item
                    if sel_item is not None and sel_item.id != self._editing_text_id:
                        painter.save()
                        try:
                            painter.setClipRect(sel_qrect)
                            painter.translate(sel.x, sel.y)
                            self._draw_item_selection_overlay(painter, sel_item)
                        finally:
                            painter.restore()

            # Selection border (#007AFF, 2px)
            border_pen = QPen(QColor("#007AFF"), 2.0)
            painter.setPen(border_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(sel_qrect)

            # Selection resize handles in ANNOTATING
            if self._state == CaptureState.ANNOTATING:
                self._draw_selection_handles(painter, sel)

            # Physical pixel dimensions badge (W x H px)
            self._draw_size_badge(painter, sel)
        finally:
            painter.end()

    def _draw_selection_handles(self, painter: QPainter, sel: LogicalRect) -> None:
        half = HANDLE_SIZE_PX * 0.5
        painter.setPen(QPen(QColor("#007AFF"), 1.5))
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        for _, (hx, hy) in _selection_handles(sel).items():
            painter.drawRect(QRectF(hx - half, hy - half, HANDLE_SIZE_PX, HANDLE_SIZE_PX))

    def _draw_item_selection_overlay(self, painter: QPainter, item: AnnotationItem) -> None:
        if not isinstance(item, ArrowAnnotation):
            bounds = get_item_bounds(item)
            dash_pen = QPen(QColor("#007AFF"), 1.2, Qt.PenStyle.DashLine)
            painter.setPen(dash_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(bounds.x, bounds.y, bounds.width, bounds.height))

        half = HANDLE_SIZE_PX * 0.5
        painter.setPen(QPen(QColor("#007AFF"), 1.5))
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        for kind, (hx, hy) in get_item_handles(item).items():
            if kind in (HandleKind.ARROW_START, HandleKind.ARROW_END):
                painter.drawEllipse(QPointF(hx, hy), half + 1.0, half + 1.0)
            else:
                painter.drawRect(QRectF(hx - half, hy - half, HANDLE_SIZE_PX, HANDLE_SIZE_PX))

    def _draw_size_badge(self, painter: QPainter, sel: LogicalRect) -> None:
        phys = local_logical_to_physical_rect(self._monitor, sel)
        label = f"{phys.width} × {phys.height} px"
        font = QFont("Segoe UI")
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)

        fm = painter.fontMetrics()
        text_w = fm.horizontalAdvance(label)
        text_h = fm.height()
        pad_x = 8
        pad_y = 4
        badge_w = text_w + pad_x * 2
        badge_h = text_h + pad_y * 2

        bx = max(8.0, min(sel.x, float(self.width()) - badge_w - 8.0))
        by = sel.y - badge_h - 6.0
        if by < 8.0:
            by = sel.y + 6.0

        badge_rect = QRectF(bx, by, float(badge_w), float(badge_h))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(22, 24, 30, 220)))
        painter.drawRoundedRect(badge_rect, 5.0, 5.0)
        painter.setPen(QPen(QColor("#FFFFFF")))
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, label)
