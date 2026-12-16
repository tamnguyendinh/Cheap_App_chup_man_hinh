"""Offscreen Qt integration tests for OverlayCoordinator, ScreenOverlayWindow, Toolbar, and Export flows."""

from __future__ import annotations

from pathlib import Path
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QFont, QFontMetrics, QImage, QKeyEvent, QMouseEvent, QPixmap
from PySide6.QtWidgets import QApplication, QPushButton

from quickcap.annotations.compositor import AnnotationCompositor
from quickcap.annotations.models import (
    AnnotationStyle,
    AnnotationTool,
    DEFAULT_HIGHLIGHTER_COLOR_HEX,
    DEFAULT_MOSAIC_BLOCK_SIZE,
    HighlighterAnnotation,
    MosaicAnnotation,
    RectAnnotation,
    TextAnnotation,
    create_annotation_id,
)
from quickcap.app.config_store import AppConfig, ConfigStore
from quickcap.export.export_service import ExportService
from quickcap.export.staging_manager import StagingManager
from quickcap.i18n import set_language
from quickcap.platform_win.hotkey import ERROR_HOTKEY_ALREADY_REGISTERED, parse_hotkey_string
from quickcap.platform_win.types import (
    CaptureState,
    CapturedMonitorFrame,
    ChatTarget,
    HotkeyRegistrationResult,
    LogicalRect,
    MonitorGeometry,
)
from quickcap.ui import overlay_coordinator as overlay_coordinator_mod
from quickcap.ui.control_window import ControlWindow
from quickcap.ui.overlay_coordinator import OverlayCoordinator
from quickcap.ui.share_popover import format_chat_target_button_label


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


class _FakeCaptureService:
    def __init__(self) -> None:
        self.frame_calls: list[tuple[MonitorGeometry, bool]] = []
        self.coord_ref: OverlayCoordinator | None = None

    def capture_monitor_frame(self, monitor: MonitorGeometry) -> CapturedMonitorFrame:
        any_visible = (
            any(ov.isVisible() for ov in self.coord_ref.overlays)
            if self.coord_ref is not None
            else False
        )
        self.frame_calls.append((monitor, any_visible))
        # BGRA with alpha=0 to confirm end-to-end RGB32->ARGB32 opacity handling
        raw = bytes([240, 240, 240, 0]) * (monitor.physical_width * monitor.physical_height)
        return CapturedMonitorFrame(
            monitor=monitor,
            image_bytes_bgra=raw,
            width_px=monitor.physical_width,
            height_px=monitor.physical_height,
            backend="dxgi_sdr",
        )


def _make_fake_screen_and_monitor():
    fake_screen = SimpleNamespace(
        name=lambda: r"\\.\DISPLAY1",
        geometry=lambda: QRect(0, 0, 1280, 720),
        devicePixelRatio=lambda: 1.5,
    )
    monitor = MonitorGeometry(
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
        device_pixel_ratio=1.5,
    )
    return fake_screen, monitor


def test_full_overlay_lifecycle_annotate_text_resize_save_cancel_and_save_ok(tmp_path: Path) -> None:
    app = _ensure_qapp()
    fake_screen, monitor = _make_fake_screen_and_monitor()
    config_store = ConfigStore(tmp_path / "config.json")
    config = AppConfig(last_save_dir=str(tmp_path))
    staging = StagingManager(tmp_path / "staging")
    compositor = AnnotationCompositor()
    fake_capture = _FakeCaptureService()
    export_svc = ExportService(
        config_store=config_store,
        staging_manager=staging,
        compositor=compositor,
        clipboard_writer=lambda img, p: (True, ""),
    )

    dialog_responses: list[tuple[str, str]] = [
        ("", ""),  # 1st Save attempt: user clicks Cancel
        (str(tmp_path / "sub" / "final_shot.png"), "PNG Image (*.png)"),  # 2nd Save: succeeds
    ]
    dialog_overlay_visible_states: list[bool] = []
    dwm_flush_calls: list[int] = []

    coord_holder: list[OverlayCoordinator] = []

    def fake_save_dialog(_parent, _title, _path, _filt):
        ov = coord_holder[0].active_overlay
        dialog_overlay_visible_states.append(bool(ov.isVisible()) if ov else False)
        return dialog_responses.pop(0)

    coord = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=fake_capture,  # type: ignore[arg-type]
        export_service=export_svc,
        screen_provider=lambda: [fake_screen],  # type: ignore[list-item]
        monitor_matcher=lambda _screens: [monitor],
        dwm_flush_fn=lambda: (dwm_flush_calls.append(1) or True),
        save_dialog_fn=fake_save_dialog,
        chat_discover_fn=lambda _pid: [],
        control_hide_delay_ms=0,
    )
    coord_holder.append(coord)
    fake_capture.coord_ref = coord

    hidden_signals: list[int] = []
    restored_signals: list[int] = []
    notifications: list[tuple[str, str]] = []
    coord.control_window_hide_requested.connect(lambda: hidden_signals.append(1))
    coord.control_window_restore_requested.connect(lambda: restored_signals.append(1))
    coord.notification_requested.connect(lambda t, m: notifications.append((t, m)))

    # 1. Start capture from control_window -> DWM flush x2, freeze BEFORE overlay, SELECTING
    assert coord.start_capture_session("control_window") is True
    assert coord.state == CaptureState.SELECTING
    assert len(hidden_signals) == 1
    assert len(dwm_flush_calls) == 2
    assert coord.start_capture_session("hotkey") is False  # re-entrancy blocked
    assert len(fake_capture.frame_calls) == 1
    assert fake_capture.frame_calls[0][1] is False  # captured BEFORE any overlay was visible!

    overlay = coord.overlays[0]
    assert overlay.toolbar.parent() is overlay
    assert overlay.share_popover.parent() is overlay

    # 2. Region selected -> 0ms in-memory crop from frozen frame (no new capture calls)
    sel_rect = LogicalRect(100.0, 80.0, 400.0, 240.0)
    overlay.region_selected.emit(monitor, sel_rect)
    app.processEvents()

    assert coord.state == CaptureState.ANNOTATING
    assert coord.active_overlay is overlay
    assert overlay.toolbar.isVisible() is True
    assert len(fake_capture.frame_calls) == 1  # zero extra OS captures on region select!

    # Verify FloatingToolbar clamped inside overlay bounds
    tb_geo = overlay.toolbar.geometry()
    assert tb_geo.left() >= 8 and tb_geo.top() >= 8
    assert tb_geo.right() <= overlay.width() - 8
    assert tb_geo.bottom() <= overlay.height() - 8

    # 3. Add Rect annotation & test inline Text editor does NOT trigger tool shortcuts
    rect_item = RectAnnotation(
        id=create_annotation_id(),
        style=AnnotationStyle("#FF3B30", 4, 18),
        x=30.0,
        y=40.0,
        width=120.0,
        height=70.0,
    )
    coord.document.add_item(rect_item)
    overlay.set_active_tool(AnnotationTool.TEXT)
    overlay._open_inline_text_editor(LogicalRect(50.0, 120.0, 160.0, 36.0))
    assert overlay.is_text_editing is True
    assert overlay._text_editor is not None

    # Typing R/E/A/T while editing text must go to QPlainTextEdit, NOT switch tool to RECT!
    overlay._text_editor.setPlainText("R E A T")
    key_r = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_R, Qt.KeyboardModifier.NoModifier, "r")
    QApplication.sendEvent(overlay._text_editor, key_r)
    assert overlay.active_tool == AnnotationTool.TEXT
    assert "r" in overlay._text_editor.toPlainText()

    # Commit with Ctrl+Return
    ctrl_enter = QKeyEvent(
        QKeyEvent.Type.KeyPress,
        Qt.Key.Key_Return,
        Qt.KeyboardModifier.ControlModifier,
    )
    QApplication.sendEvent(overlay._text_editor, ctrl_enter)
    app.processEvents()
    assert overlay.is_text_editing is False
    assert len(coord.document.items) == 2
    assert isinstance(coord.document.items[1], TextAnnotation)

    # 4. Resize selection shifting left/top -> snapped to physical pixel grid (65.0*1.5=97.5->98)
    resized_rect = LogicalRect(80.0, 65.0, 420.0, 255.0)
    overlay.region_resized.emit(monitor, sel_rect, resized_rect)
    app.processEvents()
    assert len(fake_capture.frame_calls) == 1  # 0ms resize re-crop from frozen frame!
    assert isinstance(coord.document.items[0], RectAnnotation)
    expected_dy = 80.0 - (98.0 / 1.5)
    assert coord.document.items[0].x == pytest.approx(50.0)
    assert coord.document.items[0].y == pytest.approx(40.0 + expected_dy)

    # 5. Save Cancel -> overlay hidden during dialog, restored cleanly with annotations intact
    overlay.save_requested.emit()
    app.processEvents()
    assert dialog_overlay_visible_states[0] is False
    assert coord.state == CaptureState.ANNOTATING
    assert overlay.isVisible() is True
    assert len(coord.document.items) == 2

    # 6. Save OK -> atomic 24-bit 1:1 PNG written, last_save_dir updated, frozen frames freed
    overlay.save_requested.emit()
    app.processEvents()
    saved_file = tmp_path / "sub" / "final_shot.png"
    assert saved_file.exists()
    raw_png = saved_file.read_bytes()
    assert raw_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert raw_png[25] == 2  # IHDR color type 2 = 24-bit RGB lossless
    saved_img = QImage(str(saved_file))
    # Snapped physical rect: left=120..750 (630px), top=98..480 (382px)
    assert saved_img.width() == 630
    assert saved_img.height() == 382
    assert coord.state == CaptureState.IDLE
    assert coord._frozen_frames == {}
    assert config_store.load().last_save_dir == str(saved_file.parent)
    assert restored_signals == []  # Completed save must NOT pop ControlWindow back up
    assert len(notifications) >= 1


def test_drag_button_threshold_and_overlay_hide_restore_on_drag_cancel_and_accept(tmp_path: Path) -> None:
    app = _ensure_qapp()
    fake_screen, monitor = _make_fake_screen_and_monitor()
    config_store = ConfigStore(tmp_path / "config.json")
    config = AppConfig(last_save_dir=str(tmp_path))
    staging = StagingManager(tmp_path / "staging")
    export_svc = ExportService(
        config_store=config_store,
        staging_manager=staging,
        compositor=AnnotationCompositor(),
    )
    fake_capture = _FakeCaptureService()

    drag_outcomes = [Qt.DropAction.IgnoreAction, Qt.DropAction.CopyAction]
    drag_seen_visible: list[bool] = []
    drag_seen_files: list[Path] = []
    coord_holder: list[OverlayCoordinator] = []

    def fake_drag_runner(staging_path: Path, _thumb: QPixmap) -> Qt.DropAction:
        ov = coord_holder[0].active_overlay
        drag_seen_visible.append(bool(ov.isVisible()) if ov else False)
        drag_seen_files.append(staging_path)
        return drag_outcomes.pop(0)

    coord = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=fake_capture,  # type: ignore[arg-type]
        export_service=export_svc,
        screen_provider=lambda: [fake_screen],  # type: ignore[list-item]
        monitor_matcher=lambda _screens: [monitor],
        dwm_flush_fn=lambda: True,
        drag_runner=fake_drag_runner,
        control_hide_delay_ms=0,
    )
    coord_holder.append(coord)

    assert coord.start_capture_session("hotkey") is True
    overlay = coord.overlays[0]
    overlay.region_selected.emit(monitor, LogicalRect(50.0, 50.0, 200.0, 150.0))
    app.processEvents()

    # Clicking DraggablePreviewButton must NOT trigger drag_export_started
    overlay.toolbar.btn_drag.click()
    app.processEvents()
    assert drag_seen_files == []

    # Pressing & moving >= startDragDistance() triggers drag export
    btn = overlay.toolbar.btn_drag
    press = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(5, 5),
        QPointF(5, 5),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    move_far = QMouseEvent(
        QMouseEvent.Type.MouseMove,
        QPointF(5 + QApplication.startDragDistance() + 10, 5),
        QPointF(5 + QApplication.startDragDistance() + 10, 5),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(btn, press)
    QApplication.sendEvent(btn, move_far)
    app.processEvents()

    # 1st drag returned IgnoreAction -> overlay was hidden during drag, then restored to ANNOTATING
    assert len(drag_seen_files) == 1 and drag_seen_files[0].exists()
    assert drag_seen_visible[0] is False
    assert coord.state == CaptureState.ANNOTATING
    assert overlay.isVisible() is True

    # Release and drag again -> 2nd drag returns CopyAction -> finishes IDLE
    release = QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        QPointF(5, 5),
        QPointF(5, 5),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(btn, release)
    QApplication.sendEvent(btn, press)
    QApplication.sendEvent(btn, move_far)
    app.processEvents()

    assert len(drag_seen_files) == 2
    assert coord.state == CaptureState.IDLE


def test_pre_overlay_atomic_freeze_dwm_flush_esc_layers_and_restore_rules(tmp_path: Path) -> None:
    app = _ensure_qapp()
    fake_screen, monitor = _make_fake_screen_and_monitor()
    config_store = ConfigStore(tmp_path / "config.json")
    config = AppConfig(last_save_dir=str(tmp_path))
    export_svc = ExportService(
        config_store=config_store,
        staging_manager=StagingManager(tmp_path / "staging"),
        compositor=AnnotationCompositor(),
    )
    fake_capture = _FakeCaptureService()

    sample_chat = ChatTarget(
        hwnd=999,
        pid=123,
        process_name="Zalo.exe",
        app_key="zalo",
        display_name="Zalo",
        window_title="Zalo",
        is_minimized=True,
    )

    dwm_calls: list[int] = []
    coord = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=fake_capture,  # type: ignore[arg-type]
        export_service=export_svc,
        screen_provider=lambda: [fake_screen],  # type: ignore[list-item]
        monitor_matcher=lambda _screens: [monitor],
        dwm_flush_fn=lambda: (dwm_calls.append(1) or False),  # Exercises DWM-unavailable fallback path
        chat_discover_fn=lambda _pid: [sample_chat],
        control_hide_delay_ms=0,
    )
    fake_capture.coord_ref = coord

    restored_signals: list[int] = []
    coord.control_window_restore_requested.connect(lambda: restored_signals.append(1))

    # 1. Control-window trigger freezes desktop BEFORE any overlay exists/is visible
    assert coord.start_capture_session("control_window") is True
    assert len(dwm_calls) == 1
    assert len(fake_capture.frame_calls) == 1
    assert fake_capture.frame_calls[0][1] is False
    overlay = coord.overlays[0]
    assert overlay in coord._frozen_frames
    overlay.region_selected.emit(monitor, LogicalRect(20.0, 20.0, 200.0, 140.0))
    app.processEvents()

    assert len(fake_capture.frame_calls) == 1  # 0ms in-memory crop
    assert overlay.isVisible() is True

    # 2. Resize re-crops from the same frozen buffer without extra OS captures
    overlay.region_resized.emit(
        monitor, LogicalRect(20.0, 20.0, 200.0, 140.0), LogicalRect(10.0, 10.0, 220.0, 160.0)
    )
    app.processEvents()
    assert len(fake_capture.frame_calls) == 1

    # 3. Open SharePopover, then press Esc -> closes popover first without cancelling session
    overlay._on_share_menu_requested(QPoint(100, 200))
    assert overlay.share_popover.isVisible() is True

    esc_ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(overlay, esc_ev)
    app.processEvents()
    assert overlay.share_popover.isVisible() is False
    assert coord.state == CaptureState.ANNOTATING

    # 4. Second Esc cancels session, releases frozen frames, and restores ControlWindow
    QApplication.sendEvent(overlay, esc_ev)
    app.processEvents()
    assert coord.state == CaptureState.IDLE
    assert coord._frozen_frames == {}
    assert len(restored_signals) == 1

    # 5. Hotkey trigger + Esc must NEVER restore ControlWindow
    restored_signals.clear()
    assert coord.start_capture_session("hotkey") is True
    coord.cancel_session()
    assert coord.state == CaptureState.IDLE
    assert coord._frozen_frames == {}
    assert restored_signals == []

    # 6. Zero-monitor capture failure keeps IDLE and restores hidden ControlWindow
    class _FailingCaptureService:
        def capture_monitor_frame(self, _mon: MonitorGeometry) -> CapturedMonitorFrame:
            raise RuntimeError("simulated display capture failure")

    fail_restored: list[int] = []
    fail_notes: list[tuple[str, str]] = []
    fail_coord = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=_FailingCaptureService(),  # type: ignore[arg-type]
        export_service=export_svc,
        screen_provider=lambda: [fake_screen],  # type: ignore[list-item]
        monitor_matcher=lambda _screens: [monitor],
        dwm_flush_fn=lambda: True,
        control_hide_delay_ms=0,
    )
    fail_coord.control_window_restore_requested.connect(lambda: fail_restored.append(1))
    fail_coord.notification_requested.connect(lambda t, m: fail_notes.append((t, m)))
    assert fail_coord.start_capture_session("control_window") is False
    assert fail_coord.state == CaptureState.IDLE
    assert len(fail_restored) == 1
    assert len(fail_notes) == 1


def test_native_drag_defers_overlay_hide_stops_timer_on_cancel_and_never_deadlocks_exporting(
    tmp_path: Path,
    monkeypatch,
) -> None:
    app = _ensure_qapp()
    fake_screen, monitor = _make_fake_screen_and_monitor()
    config_store = ConfigStore(tmp_path / "config.json")
    config = AppConfig(last_save_dir=str(tmp_path))
    export_svc = ExportService(
        config_store=config_store,
        staging_manager=StagingManager(tmp_path / "staging"),
        compositor=AnnotationCompositor(),
    )
    fake_capture = _FakeCaptureService()

    coord = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=fake_capture,  # type: ignore[arg-type]
        export_service=export_svc,
        screen_provider=lambda: [fake_screen],  # type: ignore[list-item]
        monitor_matcher=lambda _screens: [monitor],
        dwm_flush_fn=lambda: True,
        chat_discover_fn=lambda _pid: [],
        foreground_activator=lambda _hwnd: (True, ""),
        control_hide_delay_ms=0,
    )
    notifications: list[tuple[str, str]] = []
    coord.notification_requested.connect(lambda t, m: notifications.append((t, m)))

    mode: dict[str, str] = {"action": "instant_cancel"}
    observed: list[dict[str, object]] = []

    class _FakeQDrag:
        def __init__(self, parent) -> None:
            self.parent = parent
            self.mime = None
            self.pixmap = None

        def setMimeData(self, mime) -> None:
            self.mime = mime

        def setPixmap(self, pm) -> None:
            self.pixmap = pm

        def exec(self, _supported_actions) -> Qt.DropAction:
            ov = coord.active_overlay
            entry_vis = bool(ov.isVisible()) if ov is not None else False
            entry_pop_vis = bool(ov.share_popover.isVisible()) if ov is not None else False
            act = mode["action"]
            if act == "instant_cancel":
                observed.append({"entry_vis": entry_vis, "entry_pop_vis": entry_pop_vis})
                return Qt.DropAction.IgnoreAction
            if act == "raise_error":
                observed.append({"entry_vis": entry_vis})
                raise RuntimeError("simulated OLE drag failure")
            # Active drag: pump one modal event loop tick so deferred 0ms timer hides overlay
            app.processEvents()
            mid_vis = bool(ov.isVisible()) if ov is not None else False
            mid_pop_vis = bool(ov.share_popover.isVisible()) if ov is not None else False
            observed.append(
                {
                    "entry_vis": entry_vis,
                    "entry_pop_vis": entry_pop_vis,
                    "mid_vis": mid_vis,
                    "mid_pop_vis": mid_pop_vis,
                    "urls": [u.toLocalFile() for u in self.mime.urls()] if self.mime is not None else [],
                }
            )
            return Qt.DropAction.CopyAction

    monkeypatch.setattr(overlay_coordinator_mod, "QDrag", _FakeQDrag)

    assert coord.start_capture_session("hotkey") is True
    overlay = coord.overlays[0]
    overlay.region_selected.emit(monitor, LogicalRect(50.0, 50.0, 200.0, 150.0))
    app.processEvents()

    def _trigger_drag_on(btn) -> None:
        press = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(5, 5),
            QPointF(5, 5),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        move_far = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(5 + QApplication.startDragDistance() + 10, 5),
            QPointF(5 + QApplication.startDragDistance() + 10, 5),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(btn, press)
        QApplication.sendEvent(btn, move_far)

    # 1. Instant cancel -> overlay was STILL visible at QDrag.exec() entry; timer stopped cleanly;
    #    _drag_triggered reset even without MouseButtonRelease; overlay stays visible after pumping events
    mode["action"] = "instant_cancel"
    _trigger_drag_on(overlay.toolbar.btn_drag)
    app.processEvents()
    time.sleep(0.015)
    app.processEvents()
    assert observed[-1]["entry_vis"] is True
    assert coord.state == CaptureState.ANNOTATING
    assert overlay.isVisible() is True
    assert overlay.toolbar.btn_drag._drag_triggered is False

    # 2. Exception during QDrag.exec() -> NEVER deadlocks in CaptureState.EXPORTING
    mode["action"] = "raise_error"
    _trigger_drag_on(overlay.toolbar.btn_drag)
    app.processEvents()
    assert observed[-1]["entry_vis"] is True
    assert coord.state == CaptureState.ANNOTATING
    assert overlay.isVisible() is True
    assert any("Không thể kéo thả ảnh" in msg for _t, msg in notifications)

    # 3. Drag from SharePopover.btn_drag -> visible at entry, deferred hide hides overlay & popover mid-drag, CopyAction -> IDLE
    overlay.toolbar._emit_share_menu_requested()
    app.processEvents()
    assert overlay.share_popover.isVisible() is True
    mode["action"] = "accept_drop"
    _trigger_drag_on(overlay.share_popover.btn_drag)
    app.processEvents()
    last = observed[-1]
    assert last["entry_vis"] is True
    assert last["entry_pop_vis"] is True
    assert last["mid_vis"] is False
    assert last["mid_pop_vis"] is False
    assert len(last["urls"]) == 1 and Path(last["urls"][0]).exists()
    assert coord.state == CaptureState.IDLE


def test_control_window_geometry_no_overlap_and_occupied_hint_and_foreground_present() -> None:
    app = _ensure_qapp()
    fg_calls: list[int] = []
    cw = ControlWindow(
        AppConfig(hotkey="Ctrl+Shift+Q"),
        foreground_activator=lambda hwnd: (fg_calls.append(hwnd) or True, ""),
    )
    try:
        cw.show()
        app.processEvents()

        hotkey_card = cw.lbl_hotkey_status.parentWidget()
        assert hotkey_card is not None

        def _assert_card_geometry_clean() -> None:
            app.processEvents()
            status_geo = cw.lbl_hotkey_status.geometry()
            hint_geo = cw.lbl_hotkey_hint.geometry()
            edit_geo = cw.hotkey_edit.geometry()
            btn_geo = cw.btn_apply_hotkey.geometry()
            assert status_geo.top() >= edit_geo.bottom() + 6
            assert status_geo.top() >= btn_geo.bottom() + 6
            assert status_geo.height() >= cw.lbl_hotkey_status.heightForWidth(status_geo.width())
            assert hint_geo.top() >= status_geo.bottom() + 4
            assert hint_geo.height() >= cw.lbl_hotkey_hint.heightForWidth(hint_geo.width())
            assert hint_geo.bottom() <= hotkey_card.rect().bottom()
            assert cw.height() >= cw.minimumSizeHint().height()

        # 1. Active single-line status
        spec_q = parse_hotkey_string("Ctrl+Shift+Q")
        cw.set_hotkey_status(
            HotkeyRegistrationResult(
                registered=True,
                spec=spec_q,
                error_code=None,
                error_message="",
            ),
            active_hotkey_text="Ctrl+Shift+Q",
        )
        _assert_card_geometry_clean()

        # 2. Long multi-line conflict status while keeping previous active hotkey
        spec_k = parse_hotkey_string("Ctrl+Shift+K")
        cw.set_hotkey_status(
            HotkeyRegistrationResult(
                registered=False,
                spec=spec_k,
                error_code=ERROR_HOTKEY_ALREADY_REGISTERED,
                error_message="Phím tắt 'Ctrl+Shift+K' đang bị ứng dụng khác sử dụng trên Windows — hãy chọn tổ hợp khác.",
            ),
            active_hotkey_text="Ctrl+Shift+Q",
        )
        assert "(Phím hiện tại vẫn giữ: Ctrl+Shift+Q)" in cw.lbl_hotkey_status.text()
        _assert_card_geometry_clean()

        # 3. Occupied hotkey hint updates lbl_hotkey_hint cleanly without clipping
        cw.hotkey_edit.occupied_hotkey_hint_requested.emit(
            "Tổ hợp phím không được chuyển vào ô nhập — có thể đang bị ứng dụng khác chiếm giữ trên Windows. Hãy chọn tổ hợp khác."
        )
        assert "không được chuyển vào ô nhập" in cw.lbl_hotkey_hint.text()
        _assert_card_geometry_clean()

        # 4. present() clears minimized state and invokes foreground_activator
        cw.setWindowState(Qt.WindowState.WindowMinimized)
        cw.present()
        app.processEvents()
        assert not (cw.windowState() & Qt.WindowState.WindowMinimized)
        assert fg_calls and fg_calls[-1] == int(cw.winId())
    finally:
        cw.allow_quit()
        cw.close()


def test_overlay_strong_focus_and_foreground_activator_across_lifecycle(tmp_path: Path) -> None:
    app = _ensure_qapp()
    fake_screen, monitor = _make_fake_screen_and_monitor()
    config_store = ConfigStore(tmp_path / "config.json")
    config = AppConfig(last_save_dir=str(tmp_path))
    export_svc = ExportService(
        config_store=config_store,
        staging_manager=StagingManager(tmp_path / "staging"),
        compositor=AnnotationCompositor(),
    )
    fg_calls: list[int] = []
    coord = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=_FakeCaptureService(),  # type: ignore[arg-type]
        export_service=export_svc,
        screen_provider=lambda: [fake_screen],  # type: ignore[list-item]
        monitor_matcher=lambda _screens: [monitor],
        dwm_flush_fn=lambda: True,
        save_dialog_fn=lambda *_args: ("", ""),
        foreground_activator=lambda hwnd: (fg_calls.append(hwnd) or True, ""),
        control_hide_delay_ms=0,
    )

    assert coord.start_capture_session("hotkey") is True
    overlay = coord.overlays[0]
    assert overlay.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert len(fg_calls) >= 1 and fg_calls[-1] == int(overlay.winId())

    count_before_select = len(fg_calls)
    overlay.region_selected.emit(monitor, LogicalRect(40.0, 40.0, 200.0, 140.0))
    app.processEvents()
    assert len(fg_calls) > count_before_select

    count_before_save_cancel = len(fg_calls)
    overlay.save_requested.emit()
    app.processEvents()
    assert coord.state == CaptureState.ANNOTATING
    assert len(fg_calls) > count_before_save_cancel

    coord.cancel_session()


def test_floating_toolbar_share_popover_no_row2_overlap_bottom_flip_and_minimized_suffix(
    tmp_path: Path,
) -> None:
    app = _ensure_qapp()
    fake_screen, monitor = _make_fake_screen_and_monitor()
    config_store = ConfigStore(tmp_path / "config.json")
    config = AppConfig(last_save_dir=str(tmp_path))
    export_svc = ExportService(
        config_store=config_store,
        staging_manager=StagingManager(tmp_path / "staging"),
        compositor=AnnotationCompositor(),
    )
    long_minimized_chat = ChatTarget(
        hwnd=4242,
        pid=555,
        process_name="chrome.exe",
        app_key="browser_chat",
        display_name="Messenger (Chrome)",
        window_title="Nhóm dự án QuickCap Windows Screenshot cực kỳ dài để kiểm tra cắt lửng tiêu đề — Google Chrome",
        is_minimized=True,
    )

    btn_font = QFont("Segoe UI")
    btn_font.setPixelSize(12)
    fm = QFontMetrics(btn_font)
    normal_max_w = (
        fm.horizontalAdvance("Messenger (Chrome) — ")
        + fm.horizontalAdvance(" (thu nhỏ)")
        + fm.horizontalAdvance("Nhóm dự án...")
    )
    formatted = format_chat_target_button_label(long_minimized_chat, fm, normal_max_w)
    assert formatted.startswith("Messenger (Chrome) — ")
    assert formatted.endswith(" (thu nhỏ)")
    assert fm.horizontalAdvance(formatted) <= normal_max_w

    narrow_max_w = max(
        fm.horizontalAdvance(" (thu nhỏ)") + 40,
        fm.horizontalAdvance("Messenger (Chrome) — ") + fm.horizontalAdvance(" (thu nhỏ)") - 10,
    )
    narrow_formatted = format_chat_target_button_label(long_minimized_chat, fm, narrow_max_w)
    assert narrow_formatted.endswith(" (thu nhỏ)")
    assert fm.horizontalAdvance(narrow_formatted) <= narrow_max_w

    coord = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=_FakeCaptureService(),  # type: ignore[arg-type]
        export_service=export_svc,
        screen_provider=lambda: [fake_screen],  # type: ignore[list-item]
        monitor_matcher=lambda _screens: [monitor],
        dwm_flush_fn=lambda: True,
        chat_discover_fn=lambda _pid: [long_minimized_chat],
        foreground_activator=lambda _hwnd: (True, ""),
        control_hide_delay_ms=0,
    )

    try:
        assert coord.start_capture_session("hotkey") is True
        overlay = coord.overlays[0]
        overlay.region_selected.emit(monitor, LogicalRect(120.0, 80.0, 420.0, 200.0))
        app.processEvents()

        # 1. Mid-screen: SharePopover anchors strictly below Row 2 (zero intersection with toolbar)
        overlay.toolbar._emit_share_menu_requested()
        app.processEvents()
        assert overlay.share_popover.isVisible() is True
        tb_geo = overlay.toolbar.geometry()
        pop_geo = overlay.share_popover.geometry()
        assert not pop_geo.intersects(tb_geo)
        assert pop_geo.top() > tb_geo.bottom()

        target_btn = overlay.share_popover.findChild(QPushButton, "chat_target_browser_chat_4242")
        assert target_btn is not None
        assert target_btn.text().endswith(" (thu nhỏ)")
        assert "(đang thu nhỏ)" in target_btn.toolTip()

        # 2. Near bottom of screen: SharePopover flips cleanly ABOVE Row 1 (zero intersection)
        overlay.share_popover.hide()
        overlay.toolbar.move(tb_geo.left(), overlay.height() - tb_geo.height() - 12)
        overlay.toolbar._emit_share_menu_requested()
        app.processEvents()
        assert overlay.share_popover.isVisible() is True
        tb_bot = overlay.toolbar.geometry()
        pop_above = overlay.share_popover.geometry()
        assert not pop_above.intersects(tb_bot)
        assert pop_above.bottom() < tb_bot.top()
    finally:
        coord.cancel_session()


def test_highlighter_and_mosaic_toolbar_context_isolation_guards_and_1to1_export(
    tmp_path: Path,
) -> None:
    app = _ensure_qapp()
    fake_screen, monitor = _make_fake_screen_and_monitor()
    config_store = ConfigStore(tmp_path / "config.json")
    config = AppConfig(last_save_dir=str(tmp_path))
    export_svc = ExportService(
        config_store=config_store,
        staging_manager=StagingManager(tmp_path / "staging"),
        compositor=AnnotationCompositor(),
    )

    class _PatternCaptureService:
        def capture_monitor_frame(self, mon: MonitorGeometry) -> CapturedMonitorFrame:
            # White on left (x < 450) and high-contrast 2px black/white vertical bars for x >= 450
            # For sel_rect=(100, 80, 400, 240) @ 1.5 DPR -> phys x in [150..750), split at x=450
            white_px = b"\xff\xff\xff\xff"
            black_px = b"\x00\x00\x00\xff"
            row = bytearray()
            for x in range(mon.physical_width):
                if x >= 450 and (x % 4) < 2:
                    row.extend(black_px)
                else:
                    row.extend(white_px)
            raw = bytes(row) * mon.physical_height
            return CapturedMonitorFrame(
                monitor=mon,
                image_bytes_bgra=raw,
                width_px=mon.physical_width,
                height_px=mon.physical_height,
                backend="dxgi_sdr",
            )

    saved_target = tmp_path / "hl_mosaic_1to1.png"
    coord = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=_PatternCaptureService(),  # type: ignore[arg-type]
        export_service=export_svc,
        screen_provider=lambda: [fake_screen],  # type: ignore[list-item]
        monitor_matcher=lambda _screens: [monitor],
        dwm_flush_fn=lambda: True,
        save_dialog_fn=lambda *_args: (str(saved_target), "PNG Image (*.png)"),
        chat_discover_fn=lambda _pid: [],
        control_hide_delay_ms=0,
    )

    try:
        assert coord.start_capture_session("hotkey") is True
        overlay = coord.overlays[0]
        sel_rect = LogicalRect(100.0, 80.0, 400.0, 240.0)
        overlay.region_selected.emit(monitor, sel_rect)
        app.processEvents()

        tb = overlay.toolbar
        # 1. Row 1 vector icon-only buttons + tooltips (H / M)
        hl_btn = tb.findChild(QPushButton, "btn_tool_highlighter")
        mo_btn = tb.findChild(QPushButton, "btn_tool_mosaic")
        assert hl_btn is not None and mo_btn is not None
        assert hl_btn.text() == "" and not hl_btn.icon().isNull() and "(H)" in hl_btn.toolTip()
        assert mo_btn.text() == "" and not mo_btn.icon().isNull() and "(M)" in mo_btn.toolTip()

        # 2. Fixed toolbar height across all 5 contextual Row 2 modes + Mosaic QSS property safety
        base_height = tb.height()
        assert tb.active_context_mode == "shape"

        QApplication.sendEvent(
            overlay,
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_H, Qt.KeyboardModifier.NoModifier, "h"),
        )
        app.processEvents()
        assert overlay.active_tool == AnnotationTool.HIGHLIGHTER
        assert tb.active_context_mode == "highlighter"
        assert tb.height() == base_height

        QApplication.sendEvent(
            overlay,
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_M, Qt.KeyboardModifier.NoModifier, "m"),
        )
        app.processEvents()
        assert overlay.active_tool == AnnotationTool.MOSAIC
        assert tb.active_context_mode == "mosaic"
        assert tb.height() == base_height
        for sz in (8, 12, 18):
            m_btn = tb.findChild(QPushButton, f"btn_mosaic_{sz}")
            assert m_btn is not None
            assert m_btn.property("pill") is True
            assert m_btn.property("pillWide") is True
            assert m_btn.styleSheet() == ""
            assert m_btn.height() >= 20

        QApplication.sendEvent(
            overlay,
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_T, Qt.KeyboardModifier.NoModifier, "t"),
        )
        app.processEvents()
        assert tb.active_context_mode == "text"
        assert tb.height() == base_height

        QApplication.sendEvent(
            overlay,
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_V, Qt.KeyboardModifier.NoModifier, "v"),
        )
        app.processEvents()
        assert tb.active_context_mode == "select_empty"
        assert tb.height() == base_height

        # 3. Style isolation: drawing color change does not alter highlighter/mosaic presets;
        #    selecting existing green Highlighter or strong Mosaic in SELECT (V) does NOT overwrite defaults
        tb._on_color_clicked("#007AFF")
        assert overlay._style.color_hex == "#007AFF"
        assert overlay._highlighter_color == DEFAULT_HIGHLIGHTER_COLOR_HEX
        assert overlay._mosaic_block_size == DEFAULT_MOSAIC_BLOCK_SIZE

        hl_item = HighlighterAnnotation(
            id="hl_green", color_hex="#9BFF6A", x=20.0, y=20.0, width=100.0, height=60.0
        )
        mo_item = MosaicAnnotation(
            id="mo_strong", block_size=18, x=220.0, y=40.0, width=120.0, height=120.0
        )
        coord.document.add_item(hl_item)
        coord.document.add_item(mo_item)
        coord.document.select(None)

        # Click inside filled Highlighter in SELECT mode
        press_hl = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(sel_rect.x + 70.0, sel_rect.y + 50.0),
            QPointF(sel_rect.x + 70.0, sel_rect.y + 50.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        release_hl = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease,
            QPointF(sel_rect.x + 70.0, sel_rect.y + 50.0),
            QPointF(sel_rect.x + 70.0, sel_rect.y + 50.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(overlay, press_hl)
        assert overlay._drag_base_surface is not None  # Split-layer drag cache populated on drag start
        QApplication.sendEvent(overlay, release_hl)
        assert overlay._drag_base_surface is None  # Cleared on release
        assert coord.document.selected_id == "hl_green"
        assert tb.active_context_mode == "highlighter"
        assert tb._highlighter_color_buttons["#9BFF6A"].isChecked() is True
        assert overlay._highlighter_color == DEFAULT_HIGHLIGHTER_COLOR_HEX  # Preset untouched!

        # Click inside filled Mosaic in SELECT mode
        press_mo = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(sel_rect.x + 280.0, sel_rect.y + 100.0),
            QPointF(sel_rect.x + 280.0, sel_rect.y + 100.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        release_mo = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease,
            QPointF(sel_rect.x + 280.0, sel_rect.y + 100.0),
            QPointF(sel_rect.x + 280.0, sel_rect.y + 100.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(overlay, press_mo)
        QApplication.sendEvent(overlay, release_mo)
        assert coord.document.selected_id == "mo_strong"
        assert tb.active_context_mode == "mosaic"
        assert tb._mosaic_buttons[18].isChecked() is True
        assert overlay._mosaic_block_size == DEFAULT_MOSAIC_BLOCK_SIZE  # Preset untouched!

        # 4. Guard: TEXT tool clicking on filled Mosaic clears selection & opens inline editor,
        #    and typing H/M while editing text goes into editor instead of switching tools
        overlay.set_active_tool(AnnotationTool.TEXT)
        QApplication.sendEvent(overlay, press_mo)
        app.processEvents()
        assert coord.document.selected_id is None
        assert overlay.is_text_editing is True
        assert overlay._text_editor is not None

        QApplication.sendEvent(
            overlay._text_editor,
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_H, Qt.KeyboardModifier.NoModifier, "h"),
        )
        QApplication.sendEvent(
            overlay._text_editor,
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_M, Qt.KeyboardModifier.NoModifier, "m"),
        )
        assert overlay.active_tool == AnnotationTool.TEXT
        assert "hm" in overlay._text_editor.toPlainText()
        overlay._cancel_active_text_editor()

        # 5. Live paintEvent renders cleanly and persists highlighter/mosaic preset changes
        overlay.grab()
        tb._on_highlighter_color_clicked("#7CE8FF")
        tb._on_mosaic_clicked(8)
        reloaded_cfg = config_store.load()
        assert reloaded_cfg.default_highlighter_color_hex == "#7CE8FF"
        assert reloaded_cfg.default_mosaic_block_size == 8

        # 6. End-to-end 1:1 PNG save contains real Multiply green & Mosaic pixels
        overlay.save_requested.emit()
        app.processEvents()
        assert saved_target.exists()
        saved_img = QImage(str(saved_target))
        assert (saved_img.width(), saved_img.height()) == (600, 360)
        # Highlighter at logical (20..120, 20..80) -> physical (30..180, 30..120) on white bg -> #9BFF6A
        hl_px = saved_img.pixelColor(90, 60)
        assert (hl_px.red(), hl_px.green(), hl_px.blue()) == (0x9B, 0xFF, 0x6A)
        # Mosaic at logical (220..340, 40..160) -> physical (330..510, 60..240) blurs black/white bars
        mo_px = saved_img.pixelColor(400, 120)
        assert 40 < mo_px.red() < 220
        assert coord.state == CaptureState.IDLE
    finally:
        coord.cancel_session()


def test_i18n_hot_switch_control_window_geometry_and_english_capture_session(
    tmp_path: Path,
) -> None:
    app = _ensure_qapp()
    cw = ControlWindow(AppConfig(hotkey="Ctrl+Shift+Q", language="vi"))
    emitted_langs: list[str] = []
    cw.language_changed.connect(emitted_langs.append)

    try:
        cw.show()
        app.processEvents()

        hotkey_card = cw.lbl_hotkey_status.parentWidget()
        assert hotkey_card is not None

        def _assert_clean_layout() -> None:
            app.processEvents()
            title_geo = cw.lbl_header_title.geometry()
            cmb_geo = cw.cmb_language.geometry()
            # Top-right header placement with zero horizontal overlap
            assert cmb_geo.left() > title_geo.right()
            assert not cmb_geo.intersects(title_geo)
            assert abs(cmb_geo.center().y() - title_geo.center().y()) <= 10

            status_geo = cw.lbl_hotkey_status.geometry()
            hint_geo = cw.lbl_hotkey_hint.geometry()
            edit_geo = cw.hotkey_edit.geometry()
            btn_geo = cw.btn_apply_hotkey.geometry()
            assert status_geo.top() >= edit_geo.bottom() + 6
            assert status_geo.top() >= btn_geo.bottom() + 6
            assert status_geo.height() >= cw.lbl_hotkey_status.heightForWidth(status_geo.width())
            assert hint_geo.top() >= status_geo.bottom() + 4
            assert hint_geo.height() >= cw.lbl_hotkey_hint.heightForWidth(hint_geo.width())
            assert hint_geo.bottom() <= hotkey_card.rect().bottom()
            assert cw.height() >= cw.minimumSizeHint().height()
            assert cw.width() >= cw.minimumSizeHint().width()

        # Put ControlWindow into conflict + occupied hint + uncommitted hotkey_edit text
        spec_k = parse_hotkey_string("Ctrl+Shift+K")
        cw.set_hotkey_status(
            HotkeyRegistrationResult(
                registered=False,
                spec=spec_k,
                error_code=ERROR_HOTKEY_ALREADY_REGISTERED,
                error_message="Phím tắt 'Ctrl+Shift+K' đang bị ứng dụng khác chiếm dụng — hãy chọn tổ hợp phím khác.",
                error_key="hotkey.err_already_registered",
                error_params=(("hotkey", "Ctrl+Shift+K"),),
            ),
            active_hotkey_text="Ctrl+Shift+Q",
        )
        cw.hotkey_edit.occupied_hotkey_hint_requested.emit(
            "Tổ hợp phím không được chuyển vào ô nhập — có thể đang bị ứng dụng khác chiếm giữ trên Windows. Hãy chọn tổ hợp khác."
        )
        cw.hotkey_edit.setText("Ctrl+Alt+Z")
        _assert_clean_layout()

        # Trigger language switch via cmb_language -> "en"
        en_idx = cw.cmb_language.findData("en")
        assert en_idx >= 0
        cw.cmb_language.setCurrentIndex(en_idx)
        assert emitted_langs == ["en"]

        set_language("en")
        cw.retranslate_ui()
        _assert_clean_layout()

        # Verify all labels, buttons, checkboxes, tooltip, conflict status, and occupied hint translated live
        assert "Screenshot & Quick Annotation" in cw.lbl_header_title.text()
        assert cw.lbl_hotkey_title.text() == "Global Hotkey"
        assert cw.btn_apply_hotkey.text() == "Apply"
        assert cw.lbl_save_title.text() == "Default Save Folder"
        assert cw.btn_browse_dir.text() == "Browse..."
        assert cw.btn_hide_tray.text() == "Hide to System Tray"
        assert cw.btn_quit.text() == "Quit Completely"
        assert "Auto-paste (Ctrl+V)" in cw.chk_auto_paste.text()
        assert cw.chk_share_original_file.isChecked() is True
        assert (
            cw.chk_share_original_file.text()
            == "Send original uncompressed PNG file to chat apps"
        )
        toggled_share: list[bool] = []
        cw.share_original_file_toggled.connect(toggled_share.append)
        cw.chk_share_original_file.setChecked(False)
        assert toggled_share == [False]
        assert "Start with Windows" in cw.chk_autostart.text()
        assert "Press shortcut" in cw.hotkey_edit.placeholderText()
        assert "another app on Windows" in cw.hotkey_edit.toolTip()
        assert "Hotkey conflict:" in cw.lbl_hotkey_status.text()
        assert "already in use by another app" in cw.lbl_hotkey_status.text()
        assert "(Current hotkey kept: Ctrl+Shift+Q)" in cw.lbl_hotkey_status.text()
        assert "not delivered to this input" in cw.lbl_hotkey_hint.text()
        # Uncommitted input in hotkey_edit must remain untouched!
        assert cw.hotkey_edit.text() == "Ctrl+Alt+Z"
    finally:
        cw.allow_quit()
        cw.close()

    # While active language is "en", launch a new capture session and verify FloatingToolbar & SharePopover
    fake_screen, monitor = _make_fake_screen_and_monitor()
    config_store = ConfigStore(tmp_path / "en_config.json")
    config = AppConfig(last_save_dir=str(tmp_path), language="en")
    export_svc = ExportService(
        config_store=config_store,
        staging_manager=StagingManager(tmp_path / "en_staging"),
        compositor=AnnotationCompositor(),
    )
    sample_chat = ChatTarget(
        hwnd=7777,
        pid=888,
        process_name="Telegram.exe",
        app_key="telegram",
        display_name="Telegram",
        window_title="QuickCap Team",
        is_minimized=True,
    )
    coord = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=_FakeCaptureService(),  # type: ignore[arg-type]
        export_service=export_svc,
        screen_provider=lambda: [fake_screen],  # type: ignore[list-item]
        monitor_matcher=lambda _screens: [monitor],
        dwm_flush_fn=lambda: True,
        chat_discover_fn=lambda _pid: [sample_chat],
        control_hide_delay_ms=0,
    )
    try:
        assert coord.start_capture_session("hotkey") is True
        overlay = coord.overlays[0]
        overlay.region_selected.emit(monitor, LogicalRect(80.0, 60.0, 360.0, 200.0))
        app.processEvents()

        tb = overlay.toolbar
        assert tb.btn_tool_select.text() == "Select"
        assert tb.btn_save.text() == "Save"
        assert tb.btn_share.text() == "Share ▾"
        assert tb.btn_drag.text() == "Drag"
        assert "Highlighter (H)" in tb.btn_tool_highlighter.toolTip()
        assert "Mosaic Blur (M)" in tb.btn_tool_mosaic.toolTip()
        assert tb._mosaic_buttons[8].text() == "Low"
        assert tb._mosaic_buttons[12].text() == "Med"
        assert tb._mosaic_buttons[18].text() == "High"

        overlay.toolbar._emit_share_menu_requested()
        app.processEvents()
        pop = overlay.share_popover
        assert pop._lbl_header.text() == "Quick-Share to Chat Apps"
        assert pop.btn_win_share.text() == "Share via Windows..."
        assert pop.btn_copy.text() == "Copy to Clipboard (Ctrl+C)"
        chat_btn = pop.findChild(QPushButton, "chat_target_telegram_7777")
        assert chat_btn is not None
        assert chat_btn.text().endswith(" (minimized)")
    finally:
        coord.cancel_session()
