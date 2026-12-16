"""Child FloatingToolbar and DraggablePreviewButton embedded inside ScreenOverlayWindow."""

from __future__ import annotations

from typing import Literal

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QIcon, QMouseEvent, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from quickcap.annotations.models import (
    AnnotationTool,
    DEFAULT_HIGHLIGHTER_COLOR_HEX,
    DEFAULT_MOSAIC_BLOCK_SIZE,
    DEFAULT_PALETTE_HEX,
    FONT_SIZE_PRESETS,
    HIGHLIGHTER_PALETTE_HEX,
    STROKE_WIDTH_PRESETS,
)
from quickcap.i18n import tr

ToolbarContextMode = Literal["shape", "text", "highlighter", "mosaic", "select_empty"]

MOSAIC_LEVEL_SPECS: tuple[tuple[int, str, str], ...] = (
    (8, "toolbar.mosaic_low", "toolbar.mosaic_low_tip"),
    (12, "toolbar.mosaic_medium", "toolbar.mosaic_medium_tip"),
    (18, "toolbar.mosaic_high", "toolbar.mosaic_high_tip"),
)

HIGHLIGHTER_COLOR_KEYS: dict[str, str] = {
    "#FFF100": "color.hl_yellow",
    "#9BFF6A": "color.hl_green",
    "#7CE8FF": "color.hl_cyan",
    "#FF9CE6": "color.hl_pink",
    "#FFC266": "color.hl_orange",
}


def _create_highlighter_icon(accent_hex: str = DEFAULT_HIGHLIGHTER_COLOR_HEX) -> QIcon:
    """Render a crisp 2x DPR tilted chisel-tip highlighter vector icon via pure QPainter."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    pm.setDevicePixelRatio(2.0)

    painter = QPainter(pm)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = QColor(accent_hex)
        dark = QColor("#1A1C22")

        # Highlight stroke bar underneath
        painter.setPen(QPen(dark, 0.7))
        painter.setBrush(QBrush(accent))
        painter.drawRoundedRect(QRectF(1.5, 12.2, 13.0, 2.6), 1.0, 1.0)

        # Tilted 45-degree marker body (#E8ECF2)
        body = QPolygonF(
            [
                QPointF(5.6, 8.6),
                QPointF(11.3, 2.9),
                QPointF(14.1, 5.7),
                QPointF(8.4, 11.4),
            ]
        )
        painter.setPen(QPen(dark, 0.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(QBrush(QColor("#E8ECF2")))
        painter.drawPolygon(body)

        # Chisel tip colored with accent_hex and dark outline
        tip = QPolygonF(
            [
                QPointF(5.6, 8.6),
                QPointF(8.4, 11.4),
                QPointF(5.1, 12.1),
                QPointF(3.6, 10.6),
            ]
        )
        painter.setPen(QPen(dark, 0.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(QBrush(accent))
        painter.drawPolygon(tip)
    finally:
        painter.end()

    return QIcon(pm)


def _create_mosaic_icon() -> QIcon:
    """Render a crisp 2x DPR 3x3 square-tile Mosaic icon via pure QPainter."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    pm.setDevicePixelRatio(2.0)

    painter = QPainter(pm)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        shades = (
            ("#F3F5F8", "#9AA3B2", "#545D6E"),
            ("#9AA3B2", "#545D6E", "#F3F5F8"),
            ("#545D6E", "#F3F5F8", "#9AA3B2"),
        )
        # 14x14 frame at (1, 1) subdivided cleanly into 3x3 tiles
        edges = (1, 6, 10, 15)
        painter.setPen(Qt.PenStyle.NoPen)
        for row_idx in range(3):
            y0, y1 = edges[row_idx], edges[row_idx + 1]
            for col_idx in range(3):
                x0, x1 = edges[col_idx], edges[col_idx + 1]
                painter.setBrush(QBrush(QColor(shades[row_idx][col_idx])))
                painter.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))

        painter.setPen(QPen(QColor("#1A1C22"), 0.9))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(1.0, 1.0, 14.0, 14.0))
    finally:
        painter.end()

    return QIcon(pm)


class DraggablePreviewButton(QPushButton):
    """Drag-initiation button shared by FloatingToolbar and SharePopover.

    Triggers drag_export_started strictly inside mouseMoveEvent once pointer movement
    reaches QApplication.startDragDistance() while the left mouse button is still pressed
    (never on clicked, where button release would immediately abort Windows OLE QDrag).
    """

    drag_export_started = Signal()

    def __init__(self, text: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(tr("toolbar.drag") if text is None else text, parent)
        self._press_pos: QPoint | None = None
        self._drag_triggered = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
            self._drag_triggered = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._press_pos is not None
            and not self._drag_triggered
            and (event.buttons() & Qt.MouseButton.LeftButton)
        ):
            distance = (event.position().toPoint() - self._press_pos).manhattanLength()
            if distance >= QApplication.startDragDistance():
                self._drag_triggered = True
                self._press_pos = None
                self.setDown(False)
                try:
                    self.drag_export_started.emit()
                finally:
                    self._drag_triggered = False
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._press_pos = None
        self._drag_triggered = False
        super().mouseReleaseEvent(event)


class FloatingToolbar(QFrame):
    """Edge-clamped child toolbar inside ScreenOverlayWindow for annotation and export actions."""

    tool_selected = Signal(object)
    color_changed = Signal(str)
    stroke_width_changed = Signal(int)
    font_size_changed = Signal(int)
    highlighter_color_changed = Signal(str)
    mosaic_block_size_changed = Signal(int)
    undo_requested = Signal()
    redo_requested = Signal()
    copy_requested = Signal()
    save_requested = Signal()
    share_menu_requested = Signal(QPoint)
    drag_export_started = Signal()
    close_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("QuickCapFloatingToolbar")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._active_color = DEFAULT_PALETTE_HEX[0]
        self._active_stroke = STROKE_WIDTH_PRESETS[1]
        self._active_font_size = FONT_SIZE_PRESETS[1]
        self._active_highlighter_color = DEFAULT_HIGHLIGHTER_COLOR_HEX
        self._active_mosaic_block_size = DEFAULT_MOSAIC_BLOCK_SIZE
        self._context_mode: ToolbarContextMode = "shape"

        self._tool_buttons: dict[AnnotationTool, QPushButton] = {}
        self._color_buttons: dict[str, QPushButton] = {}
        self._stroke_buttons: dict[int, QPushButton] = {}
        self._font_buttons: dict[int, QPushButton] = {}
        self._highlighter_color_buttons: dict[str, QPushButton] = {}
        self._mosaic_buttons: dict[int, QPushButton] = {}

        self._build_ui()
        self._apply_stylesheet()
        self.set_active_tool(AnnotationTool.RECT)
        self.set_style(self._active_color, self._active_stroke, self._active_font_size)
        self.set_highlighter_color(self._active_highlighter_color)
        self.set_mosaic_block_size(self._active_mosaic_block_size)
        self.set_context_mode("shape")
        self.set_undo_redo_enabled(False, False)
        self.retranslate_ui()
        self.adjustSize()

    @property
    def active_context_mode(self) -> ToolbarContextMode:
        return self._context_mode

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(5)

        # Row 1: Tools, History, Export
        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(4)

        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)

        text_tool_specs: list[tuple[AnnotationTool, str, str, int]] = [
            (AnnotationTool.SELECT, "btn_tool_select", "", 54),
            (AnnotationTool.RECT, "btn_tool_rect", "▢", 32),
            (AnnotationTool.ELLIPSE, "btn_tool_ellipse", "◯", 32),
            (AnnotationTool.ARROW, "btn_tool_arrow", "↗", 32),
            (AnnotationTool.TEXT, "btn_tool_text", "T", 32),
        ]
        for tool, obj_name, label, min_w in text_tool_specs:
            btn = QPushButton(label, self)
            btn.setObjectName(obj_name)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedHeight(28)
            btn.setMinimumWidth(min_w)
            btn.clicked.connect(lambda _checked=False, t=tool: self.tool_selected.emit(t))
            self._tool_group.addButton(btn)
            self._tool_buttons[tool] = btn
            row1.addWidget(btn)

        self.btn_tool_select = self._tool_buttons[AnnotationTool.SELECT]

        # Vector icon-only buttons for Highlighter (H) and Mosaic (M)
        self.btn_tool_highlighter = QPushButton("", self)
        self.btn_tool_highlighter.setObjectName("btn_tool_highlighter")
        self.btn_tool_highlighter.setCheckable(True)
        self.btn_tool_highlighter.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_tool_highlighter.setFixedSize(34, 28)
        self.btn_tool_highlighter.setIcon(_create_highlighter_icon(self._active_highlighter_color))
        self.btn_tool_highlighter.setIconSize(QSize(16, 16))
        self.btn_tool_highlighter.clicked.connect(
            lambda _checked=False: self.tool_selected.emit(AnnotationTool.HIGHLIGHTER)
        )
        self._tool_group.addButton(self.btn_tool_highlighter)
        self._tool_buttons[AnnotationTool.HIGHLIGHTER] = self.btn_tool_highlighter
        row1.addWidget(self.btn_tool_highlighter)

        self.btn_tool_mosaic = QPushButton("", self)
        self.btn_tool_mosaic.setObjectName("btn_tool_mosaic")
        self.btn_tool_mosaic.setCheckable(True)
        self.btn_tool_mosaic.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_tool_mosaic.setFixedSize(34, 28)
        self.btn_tool_mosaic.setIcon(_create_mosaic_icon())
        self.btn_tool_mosaic.setIconSize(QSize(16, 16))
        self.btn_tool_mosaic.clicked.connect(
            lambda _checked=False: self.tool_selected.emit(AnnotationTool.MOSAIC)
        )
        self._tool_group.addButton(self.btn_tool_mosaic)
        self._tool_buttons[AnnotationTool.MOSAIC] = self.btn_tool_mosaic
        row1.addWidget(self.btn_tool_mosaic)

        row1.addWidget(self._make_divider())

        self.btn_undo = self._make_action_button("↶", "btn_undo", "", 30)
        self.btn_undo.clicked.connect(self.undo_requested.emit)
        row1.addWidget(self.btn_undo)

        self.btn_redo = self._make_action_button("↷", "btn_redo", "", 30)
        self.btn_redo.clicked.connect(self.redo_requested.emit)
        row1.addWidget(self.btn_redo)

        row1.addWidget(self._make_divider())

        self.btn_copy = self._make_action_button("", "btn_copy", "", 48)
        self.btn_copy.clicked.connect(self.copy_requested.emit)
        row1.addWidget(self.btn_copy)

        self.btn_save = self._make_action_button("", "btn_save", "", 44)
        self.btn_save.setProperty("accent", "primary")
        self.btn_save.clicked.connect(self.save_requested.emit)
        row1.addWidget(self.btn_save)

        self.btn_share = self._make_action_button("", "btn_share", "", 76)
        self.btn_share.clicked.connect(self._emit_share_menu_requested)
        row1.addWidget(self.btn_share)

        self.btn_drag = DraggablePreviewButton(None, self)
        self.btn_drag.setObjectName("btn_drag")
        self.btn_drag.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_drag.setFixedHeight(28)
        self.btn_drag.setMinimumWidth(62)
        self.btn_drag.drag_export_started.connect(self.drag_export_started.emit)
        row1.addWidget(self.btn_drag)

        self.btn_close = self._make_action_button("✕", "btn_close", "", 30)
        self.btn_close.setProperty("accent", "danger")
        self.btn_close.clicked.connect(self.close_requested.emit)
        row1.addWidget(self.btn_close)

        root.addLayout(row1)

        # Row 2: Fixed-height contextual option container (24px, zero layout jump)
        self._row2_container = QWidget(self)
        self._row2_container.setObjectName("toolbarRow2Container")
        self._row2_container.setFixedHeight(24)

        row2 = QHBoxLayout(self._row2_container)
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(4)

        # Group 1: Standard drawing color swatches (Rect / Ellipse / Arrow / Text)
        self._group_drawing_color = QWidget(self._row2_container)
        g_color_layout = QHBoxLayout(self._group_drawing_color)
        g_color_layout.setContentsMargins(0, 0, 0, 0)
        g_color_layout.setSpacing(4)

        self._lbl_color = QLabel("", self._group_drawing_color)
        self._lbl_color.setObjectName("toolbarSectionLabel")
        g_color_layout.addWidget(self._lbl_color)

        for hex_color in DEFAULT_PALETTE_HEX:
            swatch = QPushButton("", self._group_drawing_color)
            swatch.setObjectName(f"swatch_{hex_color.lstrip('#')}")
            swatch.setProperty("swatch", True)
            swatch.setCheckable(True)
            swatch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            swatch.setFixedSize(18, 18)
            swatch.clicked.connect(lambda _checked=False, c=hex_color: self._on_color_clicked(c))
            self._color_buttons[hex_color] = swatch
            g_color_layout.addWidget(swatch)
        row2.addWidget(self._group_drawing_color)

        # Group 2: Stroke divider & presets
        self._group_stroke_divider = self._make_divider(self._row2_container)
        row2.addWidget(self._group_stroke_divider)

        self._group_stroke = QWidget(self._row2_container)
        g_stroke_layout = QHBoxLayout(self._group_stroke)
        g_stroke_layout.setContentsMargins(0, 0, 0, 0)
        g_stroke_layout.setSpacing(4)

        self._lbl_stroke = QLabel("", self._group_stroke)
        self._lbl_stroke.setObjectName("toolbarSectionLabel")
        g_stroke_layout.addWidget(self._lbl_stroke)

        for width_px in STROKE_WIDTH_PRESETS:
            s_btn = QPushButton(f"{width_px}", self._group_stroke)
            s_btn.setObjectName(f"btn_stroke_{width_px}")
            s_btn.setProperty("pill", True)
            s_btn.setCheckable(True)
            s_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            s_btn.setFixedSize(24, 22)
            s_btn.clicked.connect(lambda _checked=False, w=width_px: self._on_stroke_clicked(w))
            self._stroke_buttons[width_px] = s_btn
            g_stroke_layout.addWidget(s_btn)
        row2.addWidget(self._group_stroke)

        # Group 3: Font divider & presets
        self._group_font_divider = self._make_divider(self._row2_container)
        row2.addWidget(self._group_font_divider)

        self._group_font = QWidget(self._row2_container)
        g_font_layout = QHBoxLayout(self._group_font)
        g_font_layout.setContentsMargins(0, 0, 0, 0)
        g_font_layout.setSpacing(4)

        self._lbl_font = QLabel("", self._group_font)
        self._lbl_font.setObjectName("toolbarSectionLabel")
        g_font_layout.addWidget(self._lbl_font)

        for font_pt in FONT_SIZE_PRESETS:
            f_btn = QPushButton(f"{font_pt}", self._group_font)
            f_btn.setObjectName(f"btn_font_{font_pt}")
            f_btn.setProperty("pill", True)
            f_btn.setCheckable(True)
            f_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            f_btn.setFixedSize(28, 22)
            f_btn.clicked.connect(lambda _checked=False, f=font_pt: self._on_font_clicked(f))
            self._font_buttons[font_pt] = f_btn
            g_font_layout.addWidget(f_btn)
        row2.addWidget(self._group_font)

        # Group 4: Highlighter neon pastel swatches (5 colors, isolated from drawing colors)
        self._group_highlighter_color = QWidget(self._row2_container)
        g_hl_layout = QHBoxLayout(self._group_highlighter_color)
        g_hl_layout.setContentsMargins(0, 0, 0, 0)
        g_hl_layout.setSpacing(4)

        self._lbl_hl_color = QLabel("", self._group_highlighter_color)
        self._lbl_hl_color.setObjectName("toolbarSectionLabel")
        g_hl_layout.addWidget(self._lbl_hl_color)

        for hex_color in HIGHLIGHTER_PALETTE_HEX:
            hl_swatch = QPushButton("", self._group_highlighter_color)
            hl_swatch.setObjectName(f"hl_swatch_{hex_color.lstrip('#')}")
            hl_swatch.setProperty("swatch", True)
            hl_swatch.setCheckable(True)
            hl_swatch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            hl_swatch.setFixedSize(18, 18)
            hl_swatch.clicked.connect(
                lambda _checked=False, c=hex_color: self._on_highlighter_color_clicked(c)
            )
            self._highlighter_color_buttons[hex_color] = hl_swatch
            g_hl_layout.addWidget(hl_swatch)
        row2.addWidget(self._group_highlighter_color)

        # Group 5: Mosaic strength pills (8 / 12 / 18 logical px)
        self._group_mosaic_strength = QWidget(self._row2_container)
        g_mosaic_layout = QHBoxLayout(self._group_mosaic_strength)
        g_mosaic_layout.setContentsMargins(0, 0, 0, 0)
        g_mosaic_layout.setSpacing(4)

        self._lbl_mosaic = QLabel("", self._group_mosaic_strength)
        self._lbl_mosaic.setObjectName("toolbarSectionLabel")
        g_mosaic_layout.addWidget(self._lbl_mosaic)

        for block_size, _label_key, _tip_key in MOSAIC_LEVEL_SPECS:
            m_btn = QPushButton("", self._group_mosaic_strength)
            m_btn.setObjectName(f"btn_mosaic_{block_size}")
            m_btn.setProperty("pill", True)
            m_btn.setProperty("pillWide", True)
            m_btn.setCheckable(True)
            m_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            m_btn.setFixedHeight(22)
            m_btn.setMinimumWidth(44)
            m_btn.clicked.connect(
                lambda _checked=False, sz=block_size: self._on_mosaic_clicked(sz)
            )
            self._mosaic_buttons[block_size] = m_btn
            g_mosaic_layout.addWidget(m_btn)
        row2.addWidget(self._group_mosaic_strength)

        # Group 6: Empty selection hint
        self._lbl_select_hint = QLabel("", self._row2_container)
        self._lbl_select_hint.setObjectName("toolbarSectionLabel")
        row2.addWidget(self._lbl_select_hint)

        row2.addStretch(1)
        root.addWidget(self._row2_container)

    def _make_divider(self, parent: QWidget | None = None) -> QFrame:
        div = QFrame(self if parent is None else parent)
        div.setObjectName("toolbarDivider")
        div.setFixedSize(1, 20)
        return div

    def _make_action_button(
        self,
        text: str,
        obj_name: str,
        tooltip: str,
        min_width: int,
    ) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setObjectName(obj_name)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setToolTip(tooltip)
        btn.setFixedHeight(28)
        btn.setMinimumWidth(min_width)
        return btn

    def _apply_stylesheet(self) -> None:
        self.setStyleSheet(
            """
            #QuickCapFloatingToolbar {
                background-color: rgba(26, 28, 34, 242);
                border: 1px solid rgba(255, 255, 255, 42);
                border-radius: 10px;
            }
            QLabel#toolbarSectionLabel {
                color: rgba(230, 234, 240, 200);
                font-family: "Segoe UI";
                font-size: 11px;
                padding-right: 2px;
            }
            QFrame#toolbarDivider {
                background-color: rgba(255, 255, 255, 36);
            }
            QPushButton {
                background-color: rgba(255, 255, 255, 16);
                color: #F3F5F8;
                border: 1px solid transparent;
                border-radius: 6px;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 500;
                padding: 2px 6px;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 34);
            }
            QPushButton:checked {
                background-color: #007AFF;
                color: #FFFFFF;
                border: 1px solid rgba(255, 255, 255, 70);
            }
            QPushButton:disabled {
                color: rgba(255, 255, 255, 75);
                background-color: rgba(255, 255, 255, 8);
            }
            QPushButton[accent="primary"] {
                background-color: #007AFF;
                color: #FFFFFF;
                font-weight: 600;
            }
            QPushButton[accent="primary"]:hover {
                background-color: #1A88FF;
            }
            QPushButton[accent="danger"]:hover {
                background-color: #E53935;
                color: #FFFFFF;
            }
            QPushButton[pill="true"] {
                font-size: 11px;
                padding: 0px;
                border-radius: 5px;
            }
            QPushButton[pill="true"][pillWide="true"] {
                padding: 0px 8px;
            }
            """
        )
        self._refresh_swatch_styles()
        self._refresh_highlighter_swatch_styles()

    def _refresh_swatch_styles(self) -> None:
        for hex_color, btn in self._color_buttons.items():
            is_active = hex_color.upper() == self._active_color.upper()
            border = "2px solid #FFFFFF" if is_active else "1px solid rgba(255, 255, 255, 100)"
            if is_active and hex_color.upper() == "#FFFFFF":
                border = "2px solid #007AFF"
            btn.setChecked(is_active)
            btn.setStyleSheet(
                f"background-color: {hex_color}; border: {border}; border-radius: 9px; padding: 0px;"
            )

    def _refresh_highlighter_swatch_styles(self) -> None:
        for hex_color, btn in self._highlighter_color_buttons.items():
            is_active = hex_color.upper() == self._active_highlighter_color.upper()
            border = "2px solid #007AFF" if is_active else "1px solid rgba(255, 255, 255, 110)"
            btn.setChecked(is_active)
            btn.setStyleSheet(
                f"background-color: {hex_color}; border: {border}; border-radius: 9px; padding: 0px;"
            )

    def _on_color_clicked(self, hex_color: str) -> None:
        self._active_color = hex_color.upper()
        self._refresh_swatch_styles()
        self.color_changed.emit(self._active_color)

    def _on_stroke_clicked(self, width_px: int) -> None:
        self._active_stroke = width_px
        for w, btn in self._stroke_buttons.items():
            btn.setChecked(w == width_px)
        self.stroke_width_changed.emit(width_px)

    def _on_font_clicked(self, font_pt: int) -> None:
        self._active_font_size = font_pt
        for f, btn in self._font_buttons.items():
            btn.setChecked(f == font_pt)
        self.font_size_changed.emit(font_pt)

    def _on_highlighter_color_clicked(self, hex_color: str) -> None:
        self._active_highlighter_color = hex_color.upper()
        self._refresh_highlighter_swatch_styles()
        self.btn_tool_highlighter.setIcon(_create_highlighter_icon(self._active_highlighter_color))
        self.highlighter_color_changed.emit(self._active_highlighter_color)

    def _on_mosaic_clicked(self, block_size: int) -> None:
        self._active_mosaic_block_size = int(block_size)
        for sz, btn in self._mosaic_buttons.items():
            btn.setChecked(sz == self._active_mosaic_block_size)
        self.mosaic_block_size_changed.emit(self._active_mosaic_block_size)

    def _emit_share_menu_requested(self) -> None:
        anchor = self.mapToParent(QPoint(self.btn_share.geometry().left(), self.height()))
        self.share_menu_requested.emit(anchor)

    def set_active_tool(self, tool: AnnotationTool) -> None:
        btn = self._tool_buttons.get(tool)
        if btn is not None:
            btn.setChecked(True)

    def set_context_mode(self, mode: ToolbarContextMode) -> None:
        self._context_mode = mode
        is_shape = mode == "shape"
        is_text = mode == "text"
        is_hl = mode == "highlighter"
        is_mosaic = mode == "mosaic"
        is_select_empty = mode == "select_empty"

        self._group_drawing_color.setVisible(is_shape or is_text)
        self._group_stroke_divider.setVisible(is_shape)
        self._group_stroke.setVisible(is_shape)
        self._group_font_divider.setVisible(is_text)
        self._group_font.setVisible(is_text)
        self._group_highlighter_color.setVisible(is_hl)
        self._group_mosaic_strength.setVisible(is_mosaic)
        self._lbl_select_hint.setVisible(is_select_empty)

    def set_style(self, color_hex: str, stroke_width: int, font_size: int) -> None:
        self._active_color = color_hex.upper()
        self._active_stroke = stroke_width
        self._active_font_size = font_size
        self._refresh_swatch_styles()
        for w, btn in self._stroke_buttons.items():
            btn.setChecked(w == stroke_width)
        for f, btn in self._font_buttons.items():
            btn.setChecked(f == font_size)

    def set_highlighter_color(self, color_hex: str) -> None:
        self._active_highlighter_color = color_hex.upper()
        self._refresh_highlighter_swatch_styles()
        self.btn_tool_highlighter.setIcon(_create_highlighter_icon(self._active_highlighter_color))

    def set_mosaic_block_size(self, block_size: int) -> None:
        self._active_mosaic_block_size = int(block_size)
        for sz, btn in self._mosaic_buttons.items():
            btn.setChecked(sz == self._active_mosaic_block_size)

    def set_undo_redo_enabled(self, can_undo: bool, can_redo: bool) -> None:
        self.btn_undo.setEnabled(can_undo)
        self.btn_redo.setEnabled(can_redo)

    def retranslate_ui(self) -> None:
        """Refresh all toolbar button labels and tooltips for the active i18n language."""
        self._tool_buttons[AnnotationTool.SELECT].setText(tr("toolbar.tool_select"))
        self._tool_buttons[AnnotationTool.SELECT].setToolTip(tr("toolbar.tool_select_tip"))
        self._tool_buttons[AnnotationTool.RECT].setToolTip(tr("toolbar.tool_rect_tip"))
        self._tool_buttons[AnnotationTool.ELLIPSE].setToolTip(tr("toolbar.tool_ellipse_tip"))
        self._tool_buttons[AnnotationTool.ARROW].setToolTip(tr("toolbar.tool_arrow_tip"))
        self._tool_buttons[AnnotationTool.TEXT].setToolTip(tr("toolbar.tool_text_tip"))
        self._tool_buttons[AnnotationTool.HIGHLIGHTER].setToolTip(tr("toolbar.tool_highlighter_tip"))
        self._tool_buttons[AnnotationTool.MOSAIC].setToolTip(tr("toolbar.tool_mosaic_tip"))

        self.btn_undo.setToolTip(tr("toolbar.undo_tip"))
        self.btn_redo.setToolTip(tr("toolbar.redo_tip"))
        self.btn_copy.setText(tr("toolbar.copy"))
        self.btn_copy.setToolTip(tr("toolbar.copy_tip"))
        self.btn_save.setText(tr("toolbar.save"))
        self.btn_save.setToolTip(tr("toolbar.save_tip"))
        self.btn_share.setText(tr("toolbar.share"))
        self.btn_share.setToolTip(tr("toolbar.share_tip"))
        self.btn_drag.setText(tr("toolbar.drag"))
        self.btn_drag.setToolTip(tr("toolbar.drag_tip"))
        self.btn_close.setToolTip(tr("toolbar.close_tip"))

        self._lbl_color.setText(tr("toolbar.lbl_color"))
        for hex_color, btn in self._color_buttons.items():
            btn.setToolTip(tr("toolbar.swatch_tip", hex=hex_color))

        self._lbl_stroke.setText(tr("toolbar.lbl_stroke"))
        for width_px, btn in self._stroke_buttons.items():
            btn.setToolTip(tr("toolbar.stroke_tip", width=width_px))

        self._lbl_font.setText(tr("toolbar.lbl_font"))
        for font_pt, btn in self._font_buttons.items():
            btn.setToolTip(tr("toolbar.font_tip", size=font_pt))

        self._lbl_hl_color.setText(tr("toolbar.lbl_hl_color"))
        for hex_color, btn in self._highlighter_color_buttons.items():
            color_key = HIGHLIGHTER_COLOR_KEYS.get(hex_color.upper())
            color_name = tr(color_key) if color_key else hex_color
            btn.setToolTip(tr("toolbar.hl_swatch_tip", name=color_name, hex=hex_color))

        self._lbl_mosaic.setText(tr("toolbar.lbl_mosaic"))
        for block_size, label_key, tip_key in MOSAIC_LEVEL_SPECS:
            btn = self._mosaic_buttons[block_size]
            btn.setText(tr(label_key))
            btn.setToolTip(tr(tip_key))

        self._lbl_select_hint.setText(tr("toolbar.select_empty_hint"))
