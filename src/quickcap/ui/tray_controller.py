"""System Tray icon controller with programmatically rendered vector icon and context menu."""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import Callable

from PySide6.QtCore import QObject, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from quickcap import APP_NAME
from quickcap.i18n import tr

logger = logging.getLogger(__name__)


def _has_windows_shell_tray_window() -> bool:
    """Return True when the Windows Explorer taskbar window (Shell_TrayWnd) exists."""
    if sys.platform != "win32":
        return True
    from ctypes import wintypes

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        return bool(user32.FindWindowW("Shell_TrayWnd", None))
    except OSError:
        return False


def _is_windows_tray_available() -> bool:
    """Return True when Qt reports tray availability and Windows Shell_TrayWnd is ready."""
    if not QSystemTrayIcon.isSystemTrayAvailable():
        return False
    if sys.platform == "win32" and not TrayController._is_headless_platform():
        return _has_windows_shell_tray_window()
    return True


def create_quickcap_icon() -> QIcon:
    """Render a crisp vector QuickCap viewfinder icon without external asset file dependencies."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pad = max(1.0, size * 0.06)
            bg_rect = QRectF(pad, pad, size - 2 * pad, size - 2 * pad)
            radius = size * 0.22
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor("#007AFF")))
            painter.drawRoundedRect(bg_rect, radius, radius)

            # White viewfinder crop corners
            stroke = max(1.6, size * 0.09)
            pen = QPen(QColor("#FFFFFF"), stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)

            m = size * 0.24
            arm = size * 0.16
            x0, y0 = m, m
            x1, y1 = size - m, size - m

            # Top-left
            painter.drawLine(int(x0), int(y0), int(x0 + arm), int(y0))
            painter.drawLine(int(x0), int(y0), int(x0), int(y0 + arm))
            # Top-right
            painter.drawLine(int(x1), int(y0), int(x1 - arm), int(y0))
            painter.drawLine(int(x1), int(y0), int(x1), int(y0 + arm))
            # Bottom-left
            painter.drawLine(int(x0), int(y1), int(x0 + arm), int(y1))
            painter.drawLine(int(x0), int(y1), int(x0), int(y1 - arm))
            # Bottom-right
            painter.drawLine(int(x1), int(y1), int(x1 - arm), int(y1))
            painter.drawLine(int(x1), int(y1), int(x1), int(y1 - arm))

            # Center shutter dot
            r = max(1.8, size * 0.11)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor("#FFCC00")))
            painter.drawEllipse(QRectF(size * 0.5 - r, size * 0.5 - r, 2 * r, 2 * r))
        finally:
            painter.end()
        icon.addPixmap(pm)
    return icon


class TrayController(QObject):
    """Manages QSystemTrayIcon, context menu, toast notifications, and clean app exit."""

    capture_requested = Signal()
    open_control_requested = Signal()
    update_action_requested = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        initial_hotkey: str,
        parent: QObject | None = None,
        *,
        tray_available_fn: Callable[[], bool] | None = None,
        tray_retry_interval_ms: int = 1000,
        tray_max_retries: int = 30,
    ) -> None:
        super().__init__(parent)
        self._icon = create_quickcap_icon()
        self._tray = QSystemTrayIcon(self._icon, self)
        self._menu = QMenu()
        self._last_hotkey_text: str = initial_hotkey
        self._last_registered: bool = True
        self._ready_update_version: str | None = None
        self._custom_tray_available_fn: bool = tray_available_fn is not None
        self._tray_available_fn: Callable[[], bool] = (
            tray_available_fn
            if tray_available_fn is not None
            else _is_windows_tray_available
        )
        self._tray_retry_interval_ms: int = max(1, int(tray_retry_interval_ms))
        self._tray_max_retries: int = max(0, int(tray_max_retries))
        self._retry_count: int = 0
        self._tray_retry_timer = QTimer(self)
        self._tray_retry_timer.setSingleShot(True)
        self._tray_retry_timer.timeout.connect(self._try_show_tray)

        self._act_capture = QAction("", self._menu)
        self._act_capture.triggered.connect(self.capture_requested.emit)
        self._menu.addAction(self._act_capture)

        self._act_open = QAction("", self._menu)
        self._act_open.triggered.connect(self.open_control_requested.emit)
        self._menu.addAction(self._act_open)

        self._act_update = QAction("", self._menu)
        self._act_update.triggered.connect(self.update_action_requested.emit)
        self._menu.addAction(self._act_update)

        self._menu.addSeparator()

        self._act_quit = QAction("", self._menu)
        self._act_quit.triggered.connect(self.quit_requested.emit)
        self._menu.addAction(self._act_quit)

        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._on_activated)
        self.retranslate_ui()

    @property
    def icon(self) -> QIcon:
        return self._icon

    @staticmethod
    def _is_headless_platform() -> bool:
        app = QApplication.instance()
        if app is None:
            return False
        return app.platformName().lower() in ("offscreen", "minimal")

    def show(self) -> None:
        self._tray_retry_timer.stop()
        self._retry_count = 0
        self._try_show_tray()

    def _try_show_tray(self) -> None:
        if self._tray_available_fn():
            self._tray.show()
            if self._tray.isVisible():
                self._tray_retry_timer.stop()
                if self._retry_count > 0:
                    logger.info(
                        "System tray icon became visible after %d retry attempt(s).",
                        self._retry_count,
                    )
                self._retry_count = 0
                return

        if self._is_headless_platform() and not self._custom_tray_available_fn:
            return

        if self._retry_count == 0:
            logger.warning(
                "System tray is not available yet; retrying up to %d times every %d ms.",
                self._tray_max_retries,
                self._tray_retry_interval_ms,
            )
        if self._retry_count < self._tray_max_retries:
            self._retry_count += 1
            self._tray_retry_timer.start(self._tray_retry_interval_ms)
        else:
            logger.warning(
                "System tray remained unavailable after %d retry attempt(s).",
                self._tray_max_retries,
            )

    def hide(self) -> None:
        self._tray_retry_timer.stop()
        self._retry_count = 0
        self._tray.hide()

    def update_hotkey_display(self, hotkey_text: str, registered: bool) -> None:
        self._last_hotkey_text = hotkey_text
        self._last_registered = registered
        self._act_capture.setText(tr("tray.action_capture", hotkey=hotkey_text))
        if registered:
            self._tray.setToolTip(
                tr("tray.tooltip_active", app=APP_NAME, hotkey=hotkey_text)
            )
        else:
            self._tray.setToolTip(
                tr("tray.tooltip_conflict", app=APP_NAME, hotkey=hotkey_text)
            )

    def _render_update_action(self) -> None:
        if self._ready_update_version:
            self._act_update.setText(
                tr("tray.action_apply_update", version=self._ready_update_version)
            )
        else:
            self._act_update.setText(tr("tray.action_check_update"))

    def set_update_ready_version(self, version: str | None) -> None:
        """Switch Tray update menu item between Check for Updates and Update to vX.Y.Z..."""
        cleaned = version.strip() if isinstance(version, str) and version.strip() else None
        self._ready_update_version = cleaned
        self._render_update_action()

    def retranslate_ui(self) -> None:
        """Refresh Tray menu actions and tooltip for the active i18n language."""
        self._act_open.setText(tr("tray.action_open"))
        self._render_update_action()
        self._act_quit.setText(tr("tray.action_quit"))
        self.update_hotkey_display(self._last_hotkey_text, registered=self._last_registered)

    def show_notification(self, title: str, message: str, duration_ms: int = 3500) -> None:
        if self._tray_available_fn() and self._tray.isVisible():
            self._tray.showMessage(title, message, self._icon, duration_ms)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.open_control_requested.emit()
