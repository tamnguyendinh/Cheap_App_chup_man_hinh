"""Application bootstrap, CLI argument parser, and dependency wiring."""

from __future__ import annotations

import argparse
import logging
import sys
from typing import Callable

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from quickcap import APP_NAME, APP_VERSION
from quickcap.annotations.compositor import AnnotationCompositor
from quickcap.app.autostart import (
    is_frozen_runtime,
    reconcile_autostart_on_startup,
    set_autostart_enabled,
)
from quickcap.app.config_store import ConfigStore
from quickcap.app.logging_setup import configure_logging
from quickcap.app.single_instance import SingleInstanceGuard
from quickcap.export.export_service import ExportService
from quickcap.export.staging_manager import StagingManager
from quickcap.i18n import set_language, tr
from quickcap.platform_win.display_capture import (
    DisplayCaptureService,
    configure_qt_highdpi_policy,
    lock_process_dpi_awareness,
    wait_dwm_flush,
)
from quickcap.platform_win.hotkey import GlobalHotkeyManager
from quickcap.platform_win.types import CaptureState, HotkeyRegistrationResult, HotkeySpec
from quickcap.ui.control_window import ControlWindow
from quickcap.ui.overlay_coordinator import OverlayCoordinator
from quickcap.ui.tray_controller import TrayController
from quickcap.ui.update_dialog import UpdateReadyDialog
from quickcap.updater import (
    MsiApplyOrchestrator,
    StagedUpdate,
    UpdateService,
    UpdateSnapshot,
    UpdateState,
    UpdateStateStore,
)

logger = logging.getLogger(__name__)


def resolve_tray_hotkey_state(
    result: HotkeyRegistrationResult,
    active_spec: HotkeySpec | None,
    fallback_hotkey: str,
) -> tuple[str, bool]:
    """Resolve accurate System Tray hotkey label and registered flag after a hotkey apply attempt."""
    if result.registered and result.spec is not None:
        return (result.spec.display_text, True)
    if active_spec is not None:
        # Dual-ID swap rejected the new hotkey, so the previously registered hotkey remains live.
        return (active_spec.display_text, True)
    failed_text = result.spec.display_text if result.spec is not None else fallback_hotkey
    return (failed_text, False)


def parse_cli_args(argv: list[str]) -> argparse.Namespace:
    """Parse supported QuickCap command-line options."""
    parser = argparse.ArgumentParser(
        prog="quickcap",
        description=tr("app.cli_description"),
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help=tr("app.cli_help_tray"),
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help=tr("app.cli_help_debug"),
    )
    return parser.parse_args(argv)


class UpdateUiCoordinator:
    """Coordinates UpdateReadyDialog lifecycle and 2-way mutual exclusion with OverlayCoordinator."""

    def __init__(
        self,
        *,
        coordinator: OverlayCoordinator,
        control_window: ControlWindow,
        tray: TrayController,
        update_service: UpdateService,
        teardown_before_spawn: Callable[[], None] | None = None,
        current_version: str = APP_VERSION,
        dwm_flush_fn: Callable[[], bool] | None = None,
        process_events_fn: Callable[[], None] | None = None,
        dialog_factory: Callable[[str, StagedUpdate, ControlWindow], UpdateReadyDialog] | None = None,
    ) -> None:
        self._coordinator = coordinator
        self._control_window = control_window
        self._tray = tray
        self._update_service = update_service
        self._teardown_before_spawn = teardown_before_spawn or (lambda: None)
        self._current_version = current_version
        self._dwm_flush_fn = dwm_flush_fn if dwm_flush_fn is not None else wait_dwm_flush
        self._process_events_fn = (
            process_events_fn if process_events_fn is not None else self._default_process_events
        )
        self._dialog_factory = dialog_factory or (
            lambda ver, staged, parent: UpdateReadyDialog(ver, staged, parent=parent)
        )
        self._active_dialog: UpdateReadyDialog | None = None

    @staticmethod
    def _default_process_events() -> None:
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

    @property
    def active_dialog(self) -> UpdateReadyDialog | None:
        return self._active_dialog

    def close_active_dialog(self) -> bool:
        """Hide, close, and release any active UpdateReadyDialog. Returns True if it was visible."""
        dlg = self._active_dialog
        if dlg is None:
            return False
        self._active_dialog = None
        was_visible = False
        try:
            was_visible = bool(dlg.isVisible())
            dlg.hide()
            dlg.close()
            dlg.deleteLater()
        except RuntimeError:
            pass
        return was_visible

    def confirm_apply_update(self) -> None:
        """Invoke guarded MSI apply and show inline error on dialog if blocked."""
        result = self._update_service.apply_ready_update(
            teardown_before_spawn=self._teardown_before_spawn,
        )
        if not result.allowed:
            params = dict(result.error_params)
            msg = (
                tr(result.error_key, **params)
                if result.error_key
                else tr("update.err_launch_failed", detail="unknown")
            )
            dlg = self._active_dialog
            if dlg is not None:
                dlg.show_apply_error(
                    msg,
                    error_key=result.error_key or None,
                    error_params=params,
                )
            else:
                self._tray.show_notification(APP_NAME, msg)

    def open_update_dialog(self) -> UpdateReadyDialog | None:
        """Open or raise UpdateReadyDialog unless a capture session is currently active."""
        if self._coordinator.state != CaptureState.IDLE:
            logger.info(
                "Blocked UpdateReadyDialog while capture session is active (state=%s).",
                self._coordinator.state.value,
            )
            self._tray.show_notification(APP_NAME, tr("update.err_capture_active"))
            return None

        staged = self._update_service.staged_update
        if staged is None:
            return None

        existing = self._active_dialog
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return existing
            except RuntimeError:
                pass
            self.close_active_dialog()

        dialog = self._dialog_factory(self._current_version, staged, self._control_window)
        self._active_dialog = dialog
        dialog.confirm_apply_requested.connect(self.confirm_apply_update)

        def _on_dialog_finished(_code: int, target: UpdateReadyDialog = dialog) -> None:
            if self._active_dialog is target:
                self._active_dialog = None
                target.deleteLater()

        dialog.finished.connect(_on_dialog_finished)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def handle_tray_update_action(self) -> None:
        """Handle Tray update menu item while respecting capture mutual exclusion."""
        if self._update_service.staged_update is not None:
            if self._coordinator.state != CaptureState.IDLE:
                logger.info(
                    "Blocked tray update action while capture session is active (state=%s).",
                    self._coordinator.state.value,
                )
                self._tray.show_notification(APP_NAME, tr("update.err_capture_active"))
                return
            self._control_window.present()
            self.open_update_dialog()
            return
        started = self._update_service.check_now(manual=True)
        if not started:
            self._tray.show_notification(APP_NAME, tr("update.notify_checking"))

    def retranslate_active_dialog(self) -> None:
        """Live-retranslate the currently open UpdateReadyDialog, if any."""
        dlg = self._active_dialog
        if dlg is not None:
            try:
                dlg.retranslate_ui()
            except RuntimeError:
                self._active_dialog = None

    def start_capture_session(self, source: str) -> bool:
        """Start a capture session after enforcing 2-way mutual exclusion with UpdateReadyDialog / APPLYING."""
        if self._update_service.snapshot.state == UpdateState.APPLYING:
            logger.info(
                "Ignoring capture trigger (source=%s) while update apply is in progress.",
                source,
            )
            return False

        if self._active_dialog is not None:
            logger.info(
                "Closing active UpdateReadyDialog before capture session (source=%s).",
                source,
            )
            was_visible = self.close_active_dialog()
            if was_visible:
                self._process_events_fn()
                if self._dwm_flush_fn():
                    self._dwm_flush_fn()

        return bool(self._coordinator.start_capture_session(source))


def run_application(argv: list[str] | None = None) -> int:
    """Initialize services, enforce single-instance, wire UI/hotkeys, and run QApplication."""
    args = parse_cli_args(list(sys.argv[1:] if argv is None else argv))
    log_path = configure_logging(debug=args.debug)
    logger.info(
        "Starting %s v%s (log=%s, tray=%s, frozen=%s, exe=%s)",
        APP_NAME,
        APP_VERSION,
        log_path,
        bool(args.tray),
        is_frozen_runtime(),
        sys.executable,
    )

    lock_process_dpi_awareness()
    configure_qt_highdpi_policy()

    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0]])
    assert isinstance(app, QApplication)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    # CRITICAL INVARIANT: never terminate process when overlay closes while ControlWindow is hidden in Tray
    app.setQuitOnLastWindowClosed(False)

    single_instance = SingleInstanceGuard()
    if not single_instance.try_acquire_or_notify():
        single_instance.release()
        return 0

    config_store = ConfigStore()
    config = config_store.load()
    set_language(config.language)

    staging_manager = StagingManager(retention_hours=config.staging_retention_hours)
    staging_manager.cleanup_expired()

    compositor = AnnotationCompositor()
    capture_service = DisplayCaptureService()
    export_service = ExportService(
        config_store=config_store,
        staging_manager=staging_manager,
        compositor=compositor,
    )

    control_window = ControlWindow(config)
    tray = TrayController(config.hotkey)
    app.setWindowIcon(tray.icon)
    control_window.setWindowIcon(tray.icon)

    coordinator = OverlayCoordinator(
        config=config,
        config_store=config_store,
        capture_service=capture_service,
        export_service=export_service,
        owner_hwnd_provider=lambda: int(control_window.winId()),
    )

    hotkey_manager = GlobalHotkeyManager()

    update_state_store = UpdateStateStore()
    apply_orchestrator = MsiApplyOrchestrator(
        state_store=update_state_store,
        current_version=APP_VERSION,
        is_capture_idle_fn=lambda: coordinator.state == CaptureState.IDLE,
    )
    update_service = UpdateService(
        current_version=APP_VERSION,
        auto_check_enabled=config.auto_check_updates,
        state_store=update_state_store,
        orchestrator=apply_orchestrator,
    )

    # Reconcile HKCU Registry autostart state (frozen-only, zero-hijack, respects StartupApproved)
    autostart_reconcile = reconcile_autostart_on_startup(config_enabled=config.start_with_windows)
    if (
        autostart_reconcile.sync_config
        and autostart_reconcile.config_value != config.start_with_windows
    ):
        config.start_with_windows = autostart_reconcile.config_value
        try:
            config_store.save(config)
        except OSError as exc:
            logger.warning("Could not sync autostart config state: %s", exc)
    control_window.set_autostart_state(
        checked=autostart_reconcile.ui_checked,
        enabled=autostart_reconcile.ui_enabled,
        tooltip_key=autostart_reconcile.tooltip_key,
    )

    def _apply_hotkey(new_hotkey: str, persist: bool = True) -> None:
        res = hotkey_manager.register_capture_hotkey(new_hotkey)
        active_spec = hotkey_manager.active_spec
        active_text = active_spec.display_text if active_spec is not None else None
        control_window.set_hotkey_status(res, active_hotkey_text=active_text)
        tray_text, tray_registered = resolve_tray_hotkey_state(
            res,
            active_spec,
            new_hotkey.strip() or config.hotkey,
        )
        tray.update_hotkey_display(tray_text, registered=tray_registered)
        if res.registered and res.spec is not None and persist and config.hotkey != res.spec.display_text:
            config.hotkey = res.spec.display_text
            try:
                config_store.save(config)
            except OSError as exc:
                logger.warning("Could not persist updated hotkey: %s", exc)

    def _on_save_dir_changed(new_dir: str) -> None:
        config.last_save_dir = new_dir
        try:
            config_store.save(config)
        except OSError as exc:
            logger.warning("Could not persist last_save_dir: %s", exc)

    def _on_auto_paste_toggled(enabled: bool) -> None:
        config.auto_paste_on_share = enabled
        try:
            config_store.save(config)
        except OSError as exc:
            logger.warning("Could not persist auto_paste_on_share: %s", exc)

    def _on_share_original_file_toggled(enabled: bool) -> None:
        config.share_as_original_file = enabled
        try:
            config_store.save(config)
        except OSError as exc:
            logger.warning("Could not persist share_as_original_file: %s", exc)

    def _on_autostart_toggled(enabled: bool) -> None:
        ok, err = set_autostart_enabled(enabled)
        if not ok:
            control_window.set_autostart_checked_silent(not enabled)
            tray.show_notification(
                APP_NAME,
                tr("app.notify_autostart_failed", error=err),
            )
            return
        control_window.set_autostart_state(checked=enabled, enabled=True, tooltip_key=None)
        config.start_with_windows = enabled
        try:
            config_store.save(config)
        except OSError as exc:
            logger.warning("Could not persist start_with_windows: %s", exc)

    def _teardown_before_msi_spawn() -> None:
        update_service.shutdown()
        coordinator.cancel_session()
        hotkey_manager.unregister_all()
        tray.hide()
        update_ui.close_active_dialog()
        control_window.allow_quit()
        control_window.close()
        single_instance.release()
        logging.shutdown()

    update_ui = UpdateUiCoordinator(
        coordinator=coordinator,
        control_window=control_window,
        tray=tray,
        update_service=update_service,
        teardown_before_spawn=_teardown_before_msi_spawn,
        current_version=APP_VERSION,
    )

    def _on_update_state_changed(snapshot: object) -> None:
        if not isinstance(snapshot, UpdateSnapshot):
            return
        ready_ver = snapshot.staged.version if snapshot.staged is not None else None
        control_window.set_update_ready_version(ready_ver)
        tray.set_update_ready_version(ready_ver)

    def _on_update_ready(staged: object, should_notify_tray: bool) -> None:
        if not isinstance(staged, StagedUpdate):
            return
        control_window.set_update_ready_version(staged.version)
        tray.set_update_ready_version(staged.version)
        if should_notify_tray:
            tray.show_notification(
                APP_NAME,
                tr("update.notify_ready", version=staged.version),
            )

    def _on_language_changed(new_lang: str) -> None:
        normalized = set_language(new_lang)
        config.language = normalized
        try:
            config_store.save(config)
        except OSError as exc:
            logger.warning("Could not persist language setting: %s", exc)
        control_window.set_language_silent(normalized)
        control_window.retranslate_ui()
        tray.retranslate_ui()
        update_ui.retranslate_active_dialog()

    def _quit_application() -> None:
        logger.info("User requested full QuickCap shutdown.")
        update_service.shutdown()
        update_ui.close_active_dialog()
        coordinator.cancel_session()
        control_window.allow_quit()
        control_window.close()
        app.quit()

    def _cleanup_on_exit() -> None:
        update_service.shutdown()
        update_ui.close_active_dialog()
        coordinator.cancel_session()
        hotkey_manager.unregister_all()
        tray.hide()
        single_instance.release()
        logger.info("%s shut down cleanly.", APP_NAME)

    # Wire signals across lifecycle boundaries
    single_instance.activate_requested.connect(control_window.present)
    hotkey_manager.hotkey_triggered.connect(lambda _id: update_ui.start_capture_session("hotkey"))
    control_window.capture_requested.connect(lambda: update_ui.start_capture_session("control_window"))
    control_window.hotkey_apply_requested.connect(lambda txt: _apply_hotkey(txt, persist=True))
    control_window.save_dir_changed.connect(_on_save_dir_changed)
    control_window.auto_paste_toggled.connect(_on_auto_paste_toggled)
    control_window.share_original_file_toggled.connect(_on_share_original_file_toggled)
    control_window.autostart_toggled.connect(_on_autostart_toggled)
    control_window.language_changed.connect(_on_language_changed)
    control_window.update_button_clicked.connect(update_ui.open_update_dialog)
    control_window.quit_requested.connect(_quit_application)
    control_window.hidden_to_tray_first_time.connect(
        lambda: tray.show_notification(
            APP_NAME,
            tr("app.notify_hidden_to_tray"),
        )
    )

    tray.capture_requested.connect(lambda: update_ui.start_capture_session("tray"))
    tray.open_control_requested.connect(control_window.present)
    tray.update_action_requested.connect(update_ui.handle_tray_update_action)
    tray.quit_requested.connect(_quit_application)

    update_service.state_changed.connect(_on_update_state_changed)
    update_service.update_ready.connect(_on_update_ready)
    update_service.manual_check_feedback.connect(tray.show_notification)

    coordinator.notification_requested.connect(tray.show_notification)
    coordinator.control_window_hide_requested.connect(control_window.hide)
    coordinator.control_window_restore_requested.connect(control_window.present)
    coordinator.state_changed.connect(
        lambda _st: control_window.set_save_dir_text(config.last_save_dir)
    )

    app.aboutToQuit.connect(_cleanup_on_exit)

    _apply_hotkey(config.hotkey, persist=False)
    tray.show()
    post_apply = update_service.start()

    if (post_apply.status == "succeeded") or not (args.tray or config.start_minimized_to_tray):
        control_window.present()

    if post_apply.status == "succeeded":
        QTimer.singleShot(
            400,
            lambda: tray.show_notification(
                APP_NAME,
                tr("update.notify_succeeded", version=post_apply.target_version),
            ),
        )
    elif post_apply.status == "failed":
        QTimer.singleShot(
            400,
            lambda: tray.show_notification(
                APP_NAME,
                tr(
                    "update.notify_apply_failed",
                    target=post_apply.target_version,
                    detail=post_apply.detail,
                    log_path=str(post_apply.msi_log_path or ""),
                ),
            ),
        )

    return int(app.exec())
