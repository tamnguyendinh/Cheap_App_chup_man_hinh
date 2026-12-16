"""Multi-monitor overlay coordinator and CaptureState state machine."""

from __future__ import annotations

import logging
from pathlib import Path
import time
from typing import Callable, Sequence

from PySide6.QtCore import QMimeData, QObject, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QCursor, QDrag, QGuiApplication, QPixmap, QScreen
from PySide6.QtWidgets import QApplication, QFileDialog

from quickcap.annotations.document import AnnotationDocument
from quickcap.annotations.models import AnnotationStyle
from quickcap.app.config_store import AppConfig, ConfigStore
from quickcap.export.export_service import ExportService, generate_default_filename, save_image_atomic
from quickcap.i18n import tr
from quickcap.platform_win.chat_targets import (
    bring_window_to_foreground,
    discover_running_chat_targets,
)
from quickcap.platform_win.display_capture import (
    DisplayCaptureService,
    crop_physical_rect,
    match_qscreens_to_monitors,
    wait_dwm_flush,
)
from quickcap.platform_win.types import (
    CaptureState,
    CapturedMonitorFrame,
    CapturedRegion,
    ChatTarget,
    LogicalRect,
    MonitorGeometry,
)
from quickcap.ui.screen_overlay import ScreenOverlayWindow

logger = logging.getLogger(__name__)


class OverlayCoordinator(QObject):
    """Coordinates synchronized per-screen overlays and Variant 1A capture/annotate/export flows."""

    state_changed = Signal(object)
    notification_requested = Signal(str, str)
    control_window_hide_requested = Signal()
    control_window_restore_requested = Signal()

    def __init__(
        self,
        config: AppConfig,
        config_store: ConfigStore,
        capture_service: DisplayCaptureService,
        export_service: ExportService,
        owner_hwnd_provider: Callable[[], int] | None = None,
        screen_provider: Callable[[], Sequence[QScreen]] | None = None,
        monitor_matcher: Callable[[Sequence[QScreen]], list[MonitorGeometry]] | None = None,
        dwm_flush_fn: Callable[[], bool] | None = None,
        save_dialog_fn: Callable[[object, str, str, str], tuple[str, str]] | None = None,
        drag_runner: Callable[[Path, QPixmap], Qt.DropAction] | None = None,
        chat_discover_fn: Callable[[int], list[ChatTarget]] | None = None,
        foreground_activator: Callable[[int], tuple[bool, str]] | None = None,
        control_hide_delay_ms: int = 60,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._config_store = config_store
        self._capture_service = capture_service
        self._export_service = export_service
        self._owner_hwnd_provider = owner_hwnd_provider or (lambda: 0)
        self._screen_provider = screen_provider or QGuiApplication.screens
        self._monitor_matcher = monitor_matcher or match_qscreens_to_monitors
        self._dwm_flush_fn = dwm_flush_fn or wait_dwm_flush
        self._save_dialog_fn = save_dialog_fn or QFileDialog.getSaveFileName
        self._drag_runner = drag_runner
        self._chat_discover_fn = chat_discover_fn or discover_running_chat_targets
        self._foreground_activator = foreground_activator or bring_window_to_foreground
        self._control_hide_delay_ms = max(0, control_hide_delay_ms)

        self._state = CaptureState.IDLE
        self._trigger_source: str = "hotkey"
        self._overlays: list[ScreenOverlayWindow] = []
        self._frozen_frames: dict[ScreenOverlayWindow, CapturedMonitorFrame] = {}
        self._active_overlay: ScreenOverlayWindow | None = None
        self._captured_region: CapturedRegion | None = None
        self._document = AnnotationDocument()

    @property
    def state(self) -> CaptureState:
        return self._state

    @property
    def active_overlay(self) -> ScreenOverlayWindow | None:
        return self._active_overlay

    @property
    def overlays(self) -> tuple[ScreenOverlayWindow, ...]:
        return tuple(self._overlays)

    @property
    def captured_region(self) -> CapturedRegion | None:
        return self._captured_region

    @property
    def document(self) -> AnnotationDocument:
        return self._document

    def update_config(self, config: AppConfig) -> None:
        self._config = config

    def _set_state(self, new_state: CaptureState) -> None:
        if self._state != new_state:
            self._state = new_state
            self.state_changed.emit(new_state)

    def _default_annotation_style(self) -> AnnotationStyle:
        return AnnotationStyle(
            color_hex=self._config.default_color_hex,
            stroke_width=self._config.default_stroke_width,
            font_size=self._config.default_font_size,
        )

    def _activate_overlay_foreground(self, overlay: ScreenOverlayWindow) -> None:
        try:
            overlay.raise_()
            overlay.activateWindow()
            self._foreground_activator(int(overlay.winId()))
            overlay.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        except RuntimeError:
            pass

    def start_capture_session(self, trigger_source: str = "hotkey") -> bool:
        """Atomically capture all monitors first, then spawn opaque 1:1 per-screen overlays."""
        if self._state != CaptureState.IDLE:
            logger.debug("Ignoring capture trigger while state=%s", self._state.value)
            return False

        self._trigger_source = trigger_source
        if trigger_source == "control_window":
            self.control_window_hide_requested.emit()
            app = QApplication.instance()
            if app is not None:
                app.processEvents()
            if self._dwm_flush_fn():
                # Two DWM VSync flushes ensure ControlWindow is fully removed from composition
                self._dwm_flush_fn()
            elif self._control_hide_delay_ms > 0:
                time.sleep(self._control_hide_delay_ms / 1000.0)

        screens = list(self._screen_provider())
        if not screens:
            logger.error("No QScreen instances available; cannot open capture overlay.")
            if trigger_source == "control_window":
                self.control_window_restore_requested.emit()
            return False

        monitors = self._monitor_matcher(screens)

        # Pre-Overlay Atomic Freeze: capture all monitors BEFORE creating or showing any overlay
        captured_pairs: list[tuple[QScreen, MonitorGeometry, CapturedMonitorFrame]] = []
        last_error: Exception | None = None
        for screen, monitor in zip(screens, monitors):
            try:
                frame = self._capture_service.capture_monitor_frame(monitor)
                captured_pairs.append((screen, monitor, frame))
            except Exception as exc:
                last_error = exc
                logger.error("Failed to freeze monitor %s: %s", monitor.device_name, exc)

        if not captured_pairs:
            self.notification_requested.emit(
                "QuickCap",
                tr("notify.capture_failed", error=last_error or "no monitors captured"),
            )
            if trigger_source == "control_window":
                self.control_window_restore_requested.emit()
            return False

        default_style = self._default_annotation_style()

        self._overlays.clear()
        self._frozen_frames.clear()
        self._active_overlay = None
        self._captured_region = None
        self._document.clear()

        cursor_pos = QCursor.pos()
        focus_overlay: ScreenOverlayWindow | None = None

        for screen, monitor, frame in captured_pairs:
            overlay = ScreenOverlayWindow(
                monitor=monitor,
                frozen_frame=frame,
                default_style=default_style,
                default_highlighter_color=self._config.default_highlighter_color_hex,
                default_mosaic_block_size=self._config.default_mosaic_block_size,
                chat_discover_fn=self._chat_discover_fn,
            )
            self._wire_overlay(overlay)

            # Bind top-level QWindow to exact target QScreen BEFORE setGeometry for mixed-DPI parity
            overlay.createWinId()
            if overlay.windowHandle() is not None and isinstance(screen, QScreen):
                overlay.windowHandle().setScreen(screen)

            geom = screen.geometry()
            overlay.setGeometry(geom)
            overlay.show()
            overlay.raise_()

            self._frozen_frames[overlay] = frame
            self._overlays.append(overlay)

            if geom.contains(cursor_pos):
                focus_overlay = overlay

        target_focus = focus_overlay or (self._overlays[0] if self._overlays else None)
        if target_focus is not None:
            self._activate_overlay_foreground(target_focus)

        self._set_state(CaptureState.SELECTING)
        if target_focus is not None:
            def _reinforce_select_focus(ov: ScreenOverlayWindow = target_focus) -> None:
                try:
                    if (
                        self._state == CaptureState.SELECTING
                        and ov in self._overlays
                        and ov.isVisible()
                        and not ov.isActiveWindow()
                    ):
                        self._activate_overlay_foreground(ov)
                except RuntimeError:
                    pass

            QTimer.singleShot(20, _reinforce_select_focus)
        logger.info("Capture session started across %d screen(s) (source=%s)", len(self._overlays), trigger_source)
        return True

    def _wire_overlay(self, overlay: ScreenOverlayWindow) -> None:
        overlay.region_selected.connect(
            lambda mon, rect, ov=overlay: self._on_region_selected(ov, mon, rect)
        )
        overlay.region_resized.connect(
            lambda mon, old_r, new_r, ov=overlay: self._on_region_resized(ov, mon, old_r, new_r)
        )
        overlay.cancel_requested.connect(self.cancel_session)
        overlay.copy_requested.connect(self._handle_copy)
        overlay.save_requested.connect(self._handle_save)
        overlay.chat_share_requested.connect(self._handle_share_chat)
        overlay.windows_share_requested.connect(self._handle_share_windows)
        overlay.drag_export_started.connect(self._handle_drag_export)
        overlay.style_defaults_changed.connect(self._on_style_defaults_changed)
        overlay.highlighter_default_changed.connect(self._on_highlighter_default_changed)
        overlay.mosaic_default_changed.connect(self._on_mosaic_default_changed)

    def _on_style_defaults_changed(self, color_hex: str, stroke_width: int, font_size: int) -> None:
        self._config.default_color_hex = color_hex
        self._config.default_stroke_width = stroke_width
        self._config.default_font_size = font_size
        try:
            self._config_store.save(self._config)
        except OSError as exc:
            logger.warning("Failed to persist style defaults: %s", exc)

    def _on_highlighter_default_changed(self, color_hex: str) -> None:
        self._config.default_highlighter_color_hex = color_hex.upper()
        try:
            self._config_store.save(self._config)
        except OSError as exc:
            logger.warning("Failed to persist highlighter default color: %s", exc)

    def _on_mosaic_default_changed(self, block_size: int) -> None:
        self._config.default_mosaic_block_size = int(block_size)
        try:
            self._config_store.save(self._config)
        except OSError as exc:
            logger.warning("Failed to persist mosaic default block size: %s", exc)

    def _on_region_selected(
        self,
        overlay: ScreenOverlayWindow,
        monitor: MonitorGeometry,
        local_rect: LogicalRect,
    ) -> None:
        if self._state != CaptureState.SELECTING:
            return

        # Close overlays on all non-selected monitors and release their frozen buffers immediately
        for other in list(self._overlays):
            if other is not overlay:
                other.close()
                self._overlays.remove(other)
                self._frozen_frames.pop(other, None)

        try:
            frame = self._frozen_frames[overlay]
            region = crop_physical_rect(frame, local_rect)
        except Exception as exc:
            logger.error("Region crop from frozen frame failed: %s", exc)
            self.notification_requested.emit("QuickCap", tr("notify.capture_failed", error=exc))
            self.cancel_session()
            return

        self._active_overlay = overlay
        self._captured_region = region
        self._document.clear()
        self._set_state(CaptureState.ANNOTATING)
        overlay.enter_annotating(region, self._document)
        self._activate_overlay_foreground(overlay)

    def _on_region_resized(
        self,
        overlay: ScreenOverlayWindow,
        monitor: MonitorGeometry,
        old_rect: LogicalRect,
        new_rect: LogicalRect,
    ) -> None:
        if self._state != CaptureState.ANNOTATING or overlay is not self._active_overlay:
            return

        try:
            frame = self._frozen_frames[overlay]
            new_region = crop_physical_rect(frame, new_rect)
        except Exception as exc:
            logger.error("Region re-crop after resize failed: %s", exc)
            self.notification_requested.emit("QuickCap", tr("notify.recapture_failed", error=exc))
            return

        # Keep existing annotations AND all Undo/Redo snapshots aligned to the snapped logical grid
        dx = old_rect.x - new_region.selection_local_logical.x
        dy = old_rect.y - new_region.selection_local_logical.y
        self._document.shift_all_items(dx, dy)

        self._captured_region = new_region
        overlay.update_captured_region(new_region)

    def _restore_overlay_after_cancelled_modal(self, overlay: ScreenOverlayWindow) -> None:
        self._set_state(CaptureState.ANNOTATING)
        overlay.show()
        self._activate_overlay_foreground(overlay)

    def _handle_save(self) -> None:
        if self._state != CaptureState.ANNOTATING or self._active_overlay is None or self._captured_region is None:
            return

        overlay = self._active_overlay
        region = self._captured_region
        items = self._document.items

        self._set_state(CaptureState.EXPORTING)
        final_image = self._export_service.compose_final_image(region, items)

        # Clean hide() without touching window flags (avoids unnecessary HWND recreation)
        overlay.hide()
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

        save_dir = Path(self._config.last_save_dir)
        if not save_dir.exists():
            save_dir = Path.home() / "Pictures"
        default_name = generate_default_filename(self._config.default_image_format)
        suggested_path = str(save_dir / default_name)

        selected_path, selected_filter = self._save_dialog_fn(
            None,
            tr("dialog.save_title"),
            suggested_path,
            tr("dialog.save_filter"),
        )

        if not selected_path:
            # User cancelled Save dialog -> restore ANNOTATING with full annotations intact
            self._restore_overlay_after_cancelled_modal(overlay)
            return

        target_path = Path(selected_path)
        if not target_path.suffix:
            if "JPEG" in selected_filter.upper() or "JPG" in selected_filter.upper():
                target_path = target_path.with_suffix(".jpg")
            else:
                target_path = target_path.with_suffix(".png")

        save_res = save_image_atomic(
            final_image,
            target_path,
            jpeg_quality=self._config.jpeg_quality,
        )
        if not save_res.ok or save_res.file_path is None:
            self.notification_requested.emit(
                tr("notify.save_error_title"),
                save_res.error_message or tr("notify.save_error_default"),
            )
            self._restore_overlay_after_cancelled_modal(overlay)
            return

        self._config.last_save_dir = str(save_res.file_path.parent)
        self._config.default_image_format = (
            "jpg" if save_res.file_path.suffix.lower() in (".jpg", ".jpeg") else "png"
        )
        try:
            self._config_store.save(self._config)
        except OSError as exc:
            logger.warning("Failed to save last_save_dir to config: %s", exc)

        self._finish_session(cancelled=False)
        self.notification_requested.emit(
            "QuickCap", tr("notify.save_success", path=save_res.file_path)
        )

    def _handle_copy(self) -> None:
        if self._state != CaptureState.ANNOTATING or self._captured_region is None:
            return
        region = self._captured_region
        items = self._document.items

        self._set_state(CaptureState.EXPORTING)
        result = self._export_service.copy_to_clipboard(region, items)
        self._finish_session(cancelled=False)
        self.notification_requested.emit("QuickCap", result.user_message)

    def _handle_share_chat(self, target: ChatTarget) -> None:
        if self._state != CaptureState.ANNOTATING or self._captured_region is None:
            return
        region = self._captured_region
        items = self._document.items

        self._set_state(CaptureState.EXPORTING)
        # Close overlays BEFORE activating target chat window so overlay never blocks foreground focus
        self._close_all_overlays()
        result = self._export_service.share_to_chat_target(
            region,
            items,
            target,
            auto_paste=self._config.auto_paste_on_share,
            prefer_original_file=self._config.share_as_original_file,
        )
        self._finish_session(cancelled=False)
        self.notification_requested.emit("QuickCap", result.user_message)

    def _handle_share_windows(self) -> None:
        if self._state != CaptureState.ANNOTATING or self._captured_region is None:
            return
        region = self._captured_region
        items = self._document.items

        self._set_state(CaptureState.EXPORTING)
        self._close_all_overlays()
        result = self._export_service.share_via_windows_sheet(
            region,
            items,
            owner_hwnd=self._owner_hwnd_provider(),
        )
        self._finish_session(cancelled=False)
        self.notification_requested.emit("QuickCap", result.user_message)

    def _run_native_drag(
        self,
        overlay: ScreenOverlayWindow,
        staging_path: Path,
        thumb: QPixmap,
    ) -> Qt.DropAction:
        """Start OLE QDrag while overlay is visible, then hide overlay on the first modal tick."""
        drag_in_progress = True
        hide_timer = QTimer(self)
        hide_timer.setSingleShot(True)

        def _hide_overlay_for_active_drag() -> None:
            if not drag_in_progress or self._state != CaptureState.EXPORTING:
                return
            try:
                overlay.share_popover.hide()
                overlay.hide()
            except RuntimeError:
                pass

        hide_timer.timeout.connect(_hide_overlay_for_active_drag)
        try:
            # Parent QDrag to self (alive OverlayCoordinator), NEVER to WA_DeleteOnClose overlay
            drag = QDrag(self)
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(staging_path.resolve()))])
            drag.setMimeData(mime)
            if not thumb.isNull():
                drag.setPixmap(thumb)
            # Defer hide() until ole32!DoDragDrop() owns Win32 mouse capture so drop succeeds cleanly.
            hide_timer.start(0)
            return drag.exec(Qt.DropAction.CopyAction)
        finally:
            drag_in_progress = False
            hide_timer.stop()
            hide_timer.deleteLater()

    def _handle_drag_export(self) -> None:
        if self._state != CaptureState.ANNOTATING or self._active_overlay is None or self._captured_region is None:
            return

        overlay = self._active_overlay
        region = self._captured_region
        items = self._document.items

        self._set_state(CaptureState.EXPORTING)
        completed = False
        try:
            staging_path = self._export_service.prepare_drag_file(region, items)
            final_img = self._export_service.compose_final_image(region, items)
            thumb = QPixmap.fromImage(final_img).scaled(
                160,
                120,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )

            if self._drag_runner is not None:
                overlay.share_popover.hide()
                overlay.hide()
                drop_action = self._drag_runner(staging_path, thumb)
            else:
                drop_action = self._run_native_drag(overlay, staging_path, thumb)

            if drop_action != Qt.DropAction.IgnoreAction:
                self._finish_session(cancelled=False)
                self.notification_requested.emit("QuickCap", tr("notify.drag_success"))
                completed = True
        except Exception as exc:
            logger.error("Drag-drop export failed: %s", exc)
            self.notification_requested.emit("QuickCap", tr("notify.drag_failed", error=exc))
        finally:
            if not completed and self._state == CaptureState.EXPORTING:
                try:
                    self._restore_overlay_after_cancelled_modal(overlay)
                except RuntimeError:
                    self._finish_session(cancelled=True)

    def cancel_session(self) -> None:
        if self._state == CaptureState.IDLE and not self._overlays:
            return
        self._finish_session(cancelled=True)

    def _close_all_overlays(self) -> None:
        for ov in list(self._overlays):
            try:
                ov.hide()
                ov.close()
            except RuntimeError:
                pass
        self._overlays.clear()
        self._frozen_frames.clear()
        self._active_overlay = None

    def _finish_session(self, cancelled: bool) -> None:
        self._close_all_overlays()
        self._frozen_frames.clear()
        self._captured_region = None
        self._document.clear()
        self._set_state(CaptureState.IDLE)

        # Unique restore rule (§4.5.7): ONLY restore ControlWindow when triggered from ControlWindow AND cancelled
        if cancelled and self._trigger_source == "control_window":
            self.control_window_restore_requested.emit()
