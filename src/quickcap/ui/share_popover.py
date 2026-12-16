"""Child SharePopover inside ScreenOverlayWindow for Hybrid Quick-Share."""

from __future__ import annotations

import os
from typing import Callable

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from quickcap.i18n import tr
from quickcap.platform_win.chat_targets import discover_running_chat_targets
from quickcap.platform_win.types import ChatTarget
from quickcap.ui.floating_toolbar import DraggablePreviewButton
from quickcap.ui.toolbar_positioner import clamp_popover_position


def format_chat_target_button_label(
    target: ChatTarget,
    font_metrics: QFontMetrics,
    max_text_width_px: int,
    minimized_suffix: str | None = None,
) -> str:
    """Elide window_title by pixel width while preserving display_name prefix and minimized suffix."""
    prefix = f"{target.display_name} — "
    resolved_suffix = tr("share.minimized_suffix") if minimized_suffix is None else minimized_suffix
    suffix = resolved_suffix if target.is_minimized else ""
    suffix_px = font_metrics.horizontalAdvance(suffix)
    reserved_px = font_metrics.horizontalAdvance(prefix) + suffix_px
    remaining_px = max_text_width_px - reserved_px
    ellipsis_px = font_metrics.horizontalAdvance("...")

    if remaining_px <= ellipsis_px:
        avail_name_px = max(24, max_text_width_px - suffix_px)
        elided_name = font_metrics.elidedText(
            target.display_name,
            Qt.TextElideMode.ElideRight,
            avail_name_px,
        )
        return f"{elided_name}{suffix}"

    elided_title = font_metrics.elidedText(
        target.window_title,
        Qt.TextElideMode.ElideRight,
        remaining_px,
    )
    label = f"{prefix}{elided_title}{suffix}"
    overflow_px = font_metrics.horizontalAdvance(label) - max_text_width_px
    if overflow_px > 0:
        tight_px = max(ellipsis_px, remaining_px - overflow_px)
        elided_title = font_metrics.elidedText(
            target.window_title,
            Qt.TextElideMode.ElideRight,
            tight_px,
        )
        label = f"{prefix}{elided_title}{suffix}"
    return label


class SharePopover(QFrame):
    """Child popover embedded inside ScreenOverlayWindow listing PC chat targets and share actions."""

    chat_target_selected = Signal(object)
    drag_export_started = Signal()
    windows_share_requested = Signal()
    copy_requested = Signal()

    def __init__(
        self,
        parent: QWidget,
        discover_fn: Callable[[int], list[ChatTarget]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("QuickCapSharePopover")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMinimumWidth(290)
        self.setMaximumWidth(360)

        self._discover_fn = discover_fn or discover_running_chat_targets
        self._targets_layout: QVBoxLayout | None = None
        self._build_ui()
        self._apply_stylesheet()
        self.retranslate_ui()
        self.hide()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        self._lbl_header = QLabel("", self)
        self._lbl_header.setObjectName("popoverTitle")
        root.addWidget(self._lbl_header)

        self._targets_container = QWidget(self)
        self._targets_layout = QVBoxLayout(self._targets_container)
        self._targets_layout.setContentsMargins(0, 0, 0, 0)
        self._targets_layout.setSpacing(4)
        root.addWidget(self._targets_container)

        divider = QFrame(self)
        divider.setObjectName("popoverDivider")
        divider.setFixedHeight(1)
        root.addWidget(divider)

        self.btn_drag = DraggablePreviewButton("", self)
        self.btn_drag.setObjectName("popover_btn_drag")
        self.btn_drag.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_drag.setFixedHeight(30)
        self.btn_drag.drag_export_started.connect(self.drag_export_started.emit)
        root.addWidget(self.btn_drag)

        self.btn_win_share = QPushButton("", self)
        self.btn_win_share.setObjectName("popover_btn_win_share")
        self.btn_win_share.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_win_share.setFixedHeight(30)
        self.btn_win_share.clicked.connect(self._on_win_share_clicked)
        root.addWidget(self.btn_win_share)

        self.btn_copy = QPushButton("", self)
        self.btn_copy.setObjectName("popover_btn_copy")
        self.btn_copy.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_copy.setFixedHeight(28)
        self.btn_copy.clicked.connect(self._on_copy_clicked)
        root.addWidget(self.btn_copy)

    def retranslate_ui(self) -> None:
        self._lbl_header.setText(tr("share.header"))
        self.btn_drag.setText(tr("share.btn_drag"))
        self.btn_drag.setToolTip(tr("share.btn_drag_tip"))
        self.btn_win_share.setText(tr("share.btn_win_share"))
        self.btn_copy.setText(tr("share.btn_copy"))

    def _apply_stylesheet(self) -> None:
        self.setStyleSheet(
            """
            #QuickCapSharePopover {
                background-color: rgba(26, 28, 34, 248);
                border: 1px solid rgba(255, 255, 255, 48);
                border-radius: 10px;
            }
            QLabel#popoverTitle {
                color: #FFFFFF;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 600;
            }
            QLabel#popoverEmptyLabel {
                color: rgba(220, 224, 232, 190);
                font-family: "Segoe UI";
                font-size: 11px;
                padding: 6px 4px;
            }
            QFrame#popoverDivider {
                background-color: rgba(255, 255, 255, 36);
            }
            QPushButton {
                background-color: rgba(255, 255, 255, 16);
                color: #F3F5F8;
                border: 1px solid transparent;
                border-radius: 6px;
                font-family: "Segoe UI";
                font-size: 12px;
                padding: 4px 10px;
                text-align: left;
            }
            QPushButton:hover {
                background-color: #007AFF;
                color: #FFFFFF;
            }
            """
        )

    def _clear_targets(self) -> None:
        assert self._targets_layout is not None
        while self._targets_layout.count():
            item = self._targets_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _populate_targets(self, targets: list[ChatTarget]) -> None:
        assert self._targets_layout is not None
        self._clear_targets()

        if not targets:
            empty = QLabel(
                tr("share.empty_targets"),
                self._targets_container,
            )
            empty.setObjectName("popoverEmptyLabel")
            empty.setWordWrap(True)
            self._targets_layout.addWidget(empty)
            return

        btn_font = QFont("Segoe UI")
        btn_font.setPixelSize(12)
        font_metrics = QFontMetrics(btn_font)
        max_text_width_px = max(120, self.maximumWidth() - 52)

        for target in targets[:8]:
            label = format_chat_target_button_label(target, font_metrics, max_text_width_px)
            btn = QPushButton(label, self._targets_container)
            btn.setObjectName(f"chat_target_{target.app_key}_{target.hwnd}")
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedHeight(30)
            tooltip = f"{target.process_name}: {target.window_title}"
            if target.is_minimized:
                tooltip += tr("share.minimized_tooltip_suffix")
            btn.setToolTip(tooltip)
            btn.clicked.connect(lambda _checked=False, t=target: self._on_target_clicked(t))
            self._targets_layout.addWidget(btn)

    def _on_target_clicked(self, target: ChatTarget) -> None:
        self.hide()
        self.chat_target_selected.emit(target)

    def _on_win_share_clicked(self) -> None:
        self.hide()
        self.windows_share_requested.emit()

    def _on_copy_clicked(self) -> None:
        self.hide()
        self.copy_requested.emit()

    def open_at(
        self,
        anchor_in_overlay: QPoint,
        screen_width: int,
        screen_height: int,
        targets: list[ChatTarget] | None = None,
        avoid_rect: QRect | None = None,
    ) -> None:
        """Refresh running chat apps, position clamped inside overlay bounds, and show."""
        self.retranslate_ui()
        resolved_targets = (
            targets if targets is not None else self._discover_fn(os.getpid())
        )
        self._populate_targets(resolved_targets)
        self.adjustSize()
        size = self.sizeHint()
        popover_w = min(self.maximumWidth(), max(size.width(), self.minimumWidth()))
        x, y = clamp_popover_position(
            preferred_x=anchor_in_overlay.x(),
            preferred_y=anchor_in_overlay.y() + 6,
            popover_width=popover_w,
            popover_height=size.height(),
            screen_width=screen_width,
            screen_height=screen_height,
            avoid_top=avoid_rect.top() if avoid_rect is not None else None,
            avoid_bottom=avoid_rect.bottom() if avoid_rect is not None else None,
            gap=6,
        )
        self.move(x, y)
        self.show()
        self.raise_()
