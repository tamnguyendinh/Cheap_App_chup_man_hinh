"""Minimalist QuickCap main control window."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from quickcap import APP_NAME, APP_VERSION
from quickcap.app.config_store import AppConfig
from quickcap.i18n import EN_MESSAGES, LANGUAGE_LABELS, VI_MESSAGES, normalize_language, tr
from quickcap.platform_win.chat_targets import bring_window_to_foreground
from quickcap.platform_win.types import HotkeyRegistrationResult
from quickcap.ui.hotkey_edit import HotkeySequenceEdit

DEFAULT_HOTKEY_HINT_TEXT = (
    "Nhấp vào ô rồi nhấn tổ hợp phím. Nếu không hiện, phím đó đang bị ứng dụng khác "
    "chiếm giữ trên Windows."
)


class ControlWindow(QMainWindow):
    """Lightweight control panel for capture trigger, hotkey config, save directory, and options."""

    capture_requested = Signal()
    hotkey_apply_requested = Signal(str)
    save_dir_changed = Signal(str)
    auto_paste_toggled = Signal(bool)
    share_original_file_toggled = Signal(bool)
    autostart_toggled = Signal(bool)
    language_changed = Signal(str)
    hide_to_tray_requested = Signal()
    quit_requested = Signal()
    hidden_to_tray_first_time = Signal()
    update_button_clicked = Signal()

    def __init__(
        self,
        config: AppConfig,
        parent: QWidget | None = None,
        foreground_activator: Callable[[int], tuple[bool, str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._allow_quit = False
        self._notified_tray_once = False
        self._foreground_activator = foreground_activator or bring_window_to_foreground

        self._current_hotkey_text: str = config.hotkey
        self._last_hotkey_result: HotkeyRegistrationResult | None = None
        self._last_active_hotkey_text: str | None = None
        self._showing_occupied_hint: bool = False
        self._custom_occupied_hint: str | None = None
        self._ready_update_version: str | None = None
        self._autostart_available: bool = True
        self._autostart_tooltip_key: str | None = None

        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")

        self._build_ui(config)
        self._apply_stylesheet()
        self.retranslate_ui()
        self.setMinimumWidth(max(500, self.minimumSizeHint().width()))
        self._sync_window_height_to_contents(initial=True)

    def _build_ui(self, config: AppConfig) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # Header row: Title (left) + Update Pill (optional) + Language Dropdown (top-right)
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(10)
        self._header_row = header_row

        self.lbl_header_title = QLabel("", central)
        self.lbl_header_title.setObjectName("appHeaderTitle")
        header_row.addWidget(self.lbl_header_title, 1)

        self.btn_update_ready = QPushButton("", central)
        self.btn_update_ready.setObjectName("btnUpdateReady")
        self.btn_update_ready.setFixedHeight(28)
        self.btn_update_ready.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_update_ready.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update_ready.setVisible(False)
        self.btn_update_ready.clicked.connect(self.update_button_clicked.emit)
        header_row.addWidget(
            self.btn_update_ready,
            0,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )

        self.cmb_language = QComboBox(central)
        self.cmb_language.setObjectName("cmbLanguage")
        self.cmb_language.setFixedHeight(28)
        self.cmb_language.setMinimumWidth(104)
        self.cmb_language.setCursor(Qt.CursorShape.PointingHandCursor)
        for code, label in LANGUAGE_LABELS:
            self.cmb_language.addItem(label, code)
        self.set_language_silent(config.language)
        self.cmb_language.currentIndexChanged.connect(self._on_language_combo_changed)
        header_row.addWidget(
            self.cmb_language, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        root.addLayout(header_row)

        self.btn_capture_now = QPushButton("", central)
        self.btn_capture_now.setObjectName("btnCaptureNow")
        self.btn_capture_now.setFixedHeight(42)
        self.btn_capture_now.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_capture_now.clicked.connect(self.capture_requested.emit)
        root.addWidget(self.btn_capture_now)

        # Hotkey card
        hotkey_card = self._make_card(central)
        hk_layout = QVBoxLayout(hotkey_card)
        hk_layout.setContentsMargins(12, 10, 12, 12)
        hk_layout.setSpacing(8)

        self.lbl_hotkey_title = QLabel("", hotkey_card)
        self.lbl_hotkey_title.setObjectName("cardTitle")
        hk_layout.addWidget(self.lbl_hotkey_title)

        hk_row = QHBoxLayout()
        hk_row.setSpacing(8)
        self.hotkey_edit = HotkeySequenceEdit(config.hotkey, hotkey_card)
        self.hotkey_edit.setFixedHeight(30)
        self.hotkey_edit.occupied_hotkey_hint_requested.connect(self._on_occupied_hotkey_hint)
        self.hotkey_edit.hotkey_changed.connect(lambda _txt: self._reset_hotkey_hint())
        hk_row.addWidget(self.hotkey_edit, 1)

        self.btn_apply_hotkey = QPushButton("", hotkey_card)
        self.btn_apply_hotkey.setObjectName("btnApplyHotkey")
        self.btn_apply_hotkey.setFixedHeight(30)
        self.btn_apply_hotkey.setMinimumWidth(82)
        self.btn_apply_hotkey.clicked.connect(
            lambda: self.hotkey_apply_requested.emit(self.hotkey_edit.text().strip())
        )
        hk_row.addWidget(self.btn_apply_hotkey)
        hk_layout.addLayout(hk_row)

        self.lbl_hotkey_status = QLabel("", hotkey_card)
        self.lbl_hotkey_status.setObjectName("hotkeyStatusLabel")
        self.lbl_hotkey_status.setWordWrap(True)
        self.lbl_hotkey_status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.lbl_hotkey_status.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        hk_layout.addWidget(self.lbl_hotkey_status)

        self.lbl_hotkey_hint = QLabel("", hotkey_card)
        self.lbl_hotkey_hint.setObjectName("hotkeyHintLabel")
        self.lbl_hotkey_hint.setWordWrap(True)
        self.lbl_hotkey_hint.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.lbl_hotkey_hint.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        hk_layout.addWidget(self.lbl_hotkey_hint)
        root.addWidget(hotkey_card)

        # Save directory card
        save_card = self._make_card(central)
        save_layout = QVBoxLayout(save_card)
        save_layout.setContentsMargins(12, 10, 12, 10)
        save_layout.setSpacing(6)

        self.lbl_save_title = QLabel("", save_card)
        self.lbl_save_title.setObjectName("cardTitle")
        save_layout.addWidget(self.lbl_save_title)

        save_row = QHBoxLayout()
        save_row.setSpacing(8)
        self.edit_save_dir = QLineEdit(config.last_save_dir, save_card)
        self.edit_save_dir.setReadOnly(True)
        self.edit_save_dir.setFixedHeight(30)
        save_row.addWidget(self.edit_save_dir, 1)

        self.btn_browse_dir = QPushButton("", save_card)
        self.btn_browse_dir.setFixedHeight(30)
        self.btn_browse_dir.clicked.connect(self._on_browse_dir)
        save_row.addWidget(self.btn_browse_dir)
        save_layout.addLayout(save_row)
        root.addWidget(save_card)

        # Options card
        opt_card = self._make_card(central)
        opt_layout = QVBoxLayout(opt_card)
        opt_layout.setContentsMargins(12, 10, 12, 10)
        opt_layout.setSpacing(8)

        self.chk_auto_paste = QCheckBox("", opt_card)
        self.chk_auto_paste.setChecked(config.auto_paste_on_share)
        self.chk_auto_paste.toggled.connect(self.auto_paste_toggled.emit)
        opt_layout.addWidget(self.chk_auto_paste)

        self.chk_share_original_file = QCheckBox("", opt_card)
        self.chk_share_original_file.setChecked(config.share_as_original_file)
        self.chk_share_original_file.toggled.connect(self.share_original_file_toggled.emit)
        opt_layout.addWidget(self.chk_share_original_file)

        self.chk_autostart = QCheckBox("", opt_card)
        self.chk_autostart.setChecked(config.start_with_windows)
        self.chk_autostart.toggled.connect(self.autostart_toggled.emit)
        opt_layout.addWidget(self.chk_autostart)
        root.addWidget(opt_card)

        root.addStretch(1)

        # Bottom actions
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(8)
        self.btn_hide_tray = QPushButton("", central)
        self.btn_hide_tray.setFixedHeight(32)
        self.btn_hide_tray.clicked.connect(self._on_hide_to_tray_clicked)
        bottom_row.addWidget(self.btn_hide_tray, 1)

        self.btn_quit = QPushButton("", central)
        self.btn_quit.setObjectName("btnQuit")
        self.btn_quit.setFixedHeight(32)
        self.btn_quit.clicked.connect(self.quit_requested.emit)
        bottom_row.addWidget(self.btn_quit)
        root.addLayout(bottom_row)

    def _make_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("controlCard")
        card.setFrameShape(QFrame.Shape.NoFrame)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        return card

    def _apply_stylesheet(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow {
                background-color: #F4F6FA;
            }
            QLabel#appHeaderTitle {
                color: #161A22;
                font-family: "Segoe UI";
                font-size: 15px;
                font-weight: 700;
            }
            QPushButton#btnUpdateReady {
                background-color: #16A34A;
                color: #FFFFFF;
                border: none;
                border-radius: 6px;
                padding: 2px 10px;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton#btnUpdateReady:hover {
                background-color: #15803D;
            }
            QComboBox#cmbLanguage {
                background-color: #FFFFFF;
                border: 1px solid #CFD7E6;
                border-radius: 6px;
                padding: 2px 10px;
                color: #1A202C;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 500;
            }
            QComboBox#cmbLanguage:hover {
                border-color: #007AFF;
            }
            QComboBox#cmbLanguage:focus {
                border: 1.5px solid #007AFF;
            }
            QComboBox#cmbLanguage QAbstractItemView {
                background-color: #FFFFFF;
                color: #1A202C;
                border: 1px solid #CFD7E6;
                selection-background-color: #007AFF;
                selection-color: #FFFFFF;
            }
            QFrame#controlCard {
                background-color: #FFFFFF;
                border: 1px solid #DDE3EE;
                border-radius: 10px;
            }
            QLabel#cardTitle {
                color: #2C3444;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 600;
            }
            QLabel#hotkeyStatusLabel {
                color: #2C3444;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 600;
            }
            QLabel#hotkeyHintLabel {
                color: #5A6578;
                font-family: "Segoe UI";
                font-size: 11px;
            }
            QLineEdit {
                background-color: #F9FAFC;
                border: 1px solid #CFD7E6;
                border-radius: 6px;
                padding: 4px 8px;
                color: #1A202C;
                font-family: "Segoe UI";
                font-size: 12px;
            }
            QLineEdit:focus {
                border: 1.5px solid #007AFF;
                background-color: #FFFFFF;
            }
            QPushButton {
                background-color: #EDF1F8;
                color: #1C2331;
                border: 1px solid #CFD7E6;
                border-radius: 7px;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 500;
                padding: 4px 12px;
            }
            QPushButton:hover {
                background-color: #E2E8F4;
            }
            QPushButton#btnCaptureNow {
                background-color: #007AFF;
                color: #FFFFFF;
                border: none;
                border-radius: 9px;
                font-size: 14px;
                font-weight: 600;
            }
            QPushButton#btnCaptureNow:hover {
                background-color: #0066D6;
            }
            QPushButton#btnQuit {
                color: #C62828;
                border-color: #F1C5C5;
                background-color: #FFF5F5;
            }
            QPushButton#btnQuit:hover {
                background-color: #FFE4E4;
            }
            QCheckBox {
                color: #232A38;
                font-family: "Segoe UI";
                font-size: 12px;
                spacing: 6px;
            }
            """
        )

    def _on_language_combo_changed(self, _index: int) -> None:
        data = self.cmb_language.currentData()
        if isinstance(data, str) and data:
            self.language_changed.emit(normalize_language(data))

    def set_language_silent(self, lang: str) -> None:
        normalized = normalize_language(lang)
        idx = self.cmb_language.findData(normalized)
        if idx >= 0:
            self.cmb_language.blockSignals(True)
            self.cmb_language.setCurrentIndex(idx)
            self.cmb_language.blockSignals(False)

    def _on_browse_dir(self) -> None:
        current = self.edit_save_dir.text().strip() or str(Path.home() / "Pictures")
        selected = QFileDialog.getExistingDirectory(
            self, tr("control.dialog_browse_dir"), current
        )
        if selected:
            self.edit_save_dir.setText(selected)
            self.save_dir_changed.emit(selected)

    def _on_hide_to_tray_clicked(self) -> None:
        self.hide()
        self.hide_to_tray_requested.emit()

    def _on_occupied_hotkey_hint(self, message: str) -> None:
        self._showing_occupied_hint = True
        standard_hints = {
            VI_MESSAGES["hotkey_edit.occupied_hint"],
            EN_MESSAGES["hotkey_edit.occupied_hint"],
            tr("hotkey_edit.occupied_hint"),
        }
        self._custom_occupied_hint = (
            None if (not message or message in standard_hints) else message
        )
        self._render_hotkey_hint_label()
        self._sync_window_height_to_contents()

    def _reset_hotkey_hint(self) -> None:
        self._showing_occupied_hint = False
        self._custom_occupied_hint = None
        self._render_hotkey_hint_label()
        self._sync_window_height_to_contents()

    @staticmethod
    def _resolve_hotkey_error_detail(result: HotkeyRegistrationResult) -> str:
        if result.error_key:
            return tr(result.error_key, **dict(result.error_params))
        return result.error_message or tr("control.hotkey_conflict_default")

    def _render_hotkey_status_label(self) -> None:
        """Pure UI render for capture button + hotkey status label (zero side-effects on hotkey_edit)."""
        if self._last_hotkey_result is None:
            self.btn_capture_now.setText(
                tr("control.btn_capture_now", hotkey=self._current_hotkey_text)
            )
            self.lbl_hotkey_status.setText(tr("control.hotkey_initializing"))
            return

        result = self._last_hotkey_result
        active_hotkey_text = self._last_active_hotkey_text
        if result.registered and result.spec is not None:
            self.btn_capture_now.setText(
                tr("control.btn_capture_now", hotkey=result.spec.display_text)
            )
            self.lbl_hotkey_status.setText(
                tr("control.hotkey_active", hotkey=result.spec.display_text)
            )
            self.lbl_hotkey_status.setStyleSheet(
                'color: #1B7F3A; font-family: "Segoe UI"; font-size: 12px; font-weight: 600;'
            )
        else:
            btn_hotkey = active_hotkey_text or self._current_hotkey_text
            self.btn_capture_now.setText(tr("control.btn_capture_now", hotkey=btn_hotkey))
            detail = self._resolve_hotkey_error_detail(result)
            attempted_text = result.spec.display_text if result.spec is not None else ""
            suffix = ""
            if active_hotkey_text and active_hotkey_text != attempted_text:
                suffix = tr("control.hotkey_kept_suffix", hotkey=active_hotkey_text)
            self.lbl_hotkey_status.setText(
                tr("control.hotkey_conflict_status", detail=detail, suffix=suffix)
            )
            self.lbl_hotkey_status.setStyleSheet(
                'color: #C62828; font-family: "Segoe UI"; font-size: 12px; font-weight: 600;'
            )

    def _render_hotkey_hint_label(self) -> None:
        """Pure UI render for hotkey hint label (preserves occupied_hotkey_hint state)."""
        if self._showing_occupied_hint:
            self.lbl_hotkey_hint.setText(
                self._custom_occupied_hint or tr("hotkey_edit.occupied_hint")
            )
            self.lbl_hotkey_hint.setStyleSheet(
                'color: #B26A00; font-family: "Segoe UI"; font-size: 11px; font-weight: 500;'
            )
        else:
            self.lbl_hotkey_hint.setText(tr("control.hotkey_hint_default"))
            self.lbl_hotkey_hint.setStyleSheet(
                'color: #5A6578; font-family: "Segoe UI"; font-size: 11px;'
            )

    def _render_update_button(self) -> None:
        """Pure UI render for the topbar update pill button."""
        self.btn_update_ready.setText(tr("control.btn_update_ready"))
        if self._ready_update_version:
            self.btn_update_ready.setToolTip(
                tr("control.btn_update_ready_tip", version=self._ready_update_version)
            )
            self.btn_update_ready.setVisible(True)
        else:
            self.btn_update_ready.setToolTip("")
            self.btn_update_ready.setVisible(False)

    def set_update_ready_version(self, version: str | None) -> None:
        """Show or hide the topbar Update pill button for a verified staged release."""
        cleaned = version.strip() if isinstance(version, str) and version.strip() else None
        self._ready_update_version = cleaned
        self._render_update_button()
        self._sync_window_height_to_contents(initial=False)

    def _render_autostart_control(self) -> None:
        """Pure UI render for the Start with Windows checkbox label, enabled flag, and tooltip."""
        self.chk_autostart.setText(tr("control.chk_autostart"))
        self.chk_autostart.setEnabled(self._autostart_available)
        self.chk_autostart.setToolTip(
            tr(self._autostart_tooltip_key) if self._autostart_tooltip_key else ""
        )

    def retranslate_ui(self) -> None:
        """Live-update all ControlWindow strings, hotkey status/hint, and recompute geometry."""
        self.lbl_header_title.setText(tr("control.header_title", app=APP_NAME))
        self.cmb_language.setToolTip(tr("control.language_tooltip"))
        self.lbl_hotkey_title.setText(tr("control.hotkey_card_title"))
        self.btn_apply_hotkey.setText(tr("control.btn_apply"))
        self.lbl_save_title.setText(tr("control.save_dir_title"))
        self.btn_browse_dir.setText(tr("control.btn_browse_dir"))
        self.chk_auto_paste.setText(tr("control.chk_auto_paste"))
        self.chk_share_original_file.setText(tr("control.chk_share_original_file"))
        self._render_autostart_control()
        self.btn_hide_tray.setText(tr("control.btn_hide_tray"))
        self.btn_quit.setText(tr("control.btn_quit"))
        self.hotkey_edit.retranslate_ui()
        self._render_update_button()
        self._render_hotkey_status_label()
        self._render_hotkey_hint_label()
        self._sync_window_height_to_contents(initial=False)

    def _sync_window_height_to_contents(self, initial: bool = False) -> None:
        central = self.centralWidget()
        if central is None:
            return
        root_layout = central.layout()
        if root_layout is None:
            return

        effective_w = self.width() if (not initial and self.width() >= 500) else 500
        content_w = max(410, effective_w - 62)

        for lbl in (self.lbl_hotkey_status, self.lbl_hotkey_hint):
            lbl.ensurePolished()
            line_h = lbl.fontMetrics().lineSpacing()
            h_for_w = lbl.heightForWidth(content_w)
            lbl.setMinimumHeight(max(line_h, h_for_w) + 2)
            lbl.updateGeometry()

        hotkey_card = self.lbl_hotkey_status.parentWidget()
        if hotkey_card is not None:
            card_layout = hotkey_card.layout()
            if card_layout is not None:
                card_layout.invalidate()
                card_layout.activate()
            hotkey_card.updateGeometry()

        self.btn_update_ready.ensurePolished()
        self.btn_update_ready.updateGeometry()
        self._header_row.invalidate()
        self._header_row.activate()

        root_layout.invalidate()
        root_layout.activate()
        central.updateGeometry()
        win_layout = self.layout()
        if win_layout is not None:
            win_layout.invalidate()
            win_layout.activate()
        min_w = max(
            500,
            root_layout.totalMinimumSize().width(),
            self.minimumSizeHint().width(),
        )
        needed_w = max(min_w, root_layout.sizeHint().width())
        self.setMinimumWidth(min_w)
        needed_h = max(
            root_layout.totalMinimumSize().height(),
            self.minimumSizeHint().height(),
        )
        self.setMinimumHeight(needed_h)
        if initial:
            self.resize(needed_w, needed_h)
        else:
            target_w = max(self.width(), needed_w)
            target_h = max(self.height(), needed_h)
            if target_w != self.width() or target_h != self.height():
                self.resize(target_w, target_h)

    def set_hotkey_status(self, result: HotkeyRegistrationResult, active_hotkey_text: str | None = None) -> None:
        self._last_hotkey_result = result
        self._last_active_hotkey_text = active_hotkey_text
        if result.registered and result.spec is not None:
            self._current_hotkey_text = result.spec.display_text
            self.hotkey_edit.set_hotkey_text(result.spec.display_text)
            self._render_hotkey_status_label()
            self._reset_hotkey_hint()
        else:
            if active_hotkey_text:
                self._current_hotkey_text = active_hotkey_text
            self._render_hotkey_status_label()
            self._sync_window_height_to_contents()

    def set_save_dir_text(self, path_str: str) -> None:
        self.edit_save_dir.setText(path_str)

    def set_autostart_checked_silent(self, checked: bool) -> None:
        self.chk_autostart.blockSignals(True)
        self.chk_autostart.setChecked(checked)
        self.chk_autostart.blockSignals(False)

    def set_autostart_state(
        self,
        *,
        checked: bool,
        enabled: bool = True,
        tooltip_key: str | None = None,
    ) -> None:
        """Update autostart checkbox checked/enabled/tooltip state without emitting autostart_toggled."""
        self._autostart_available = bool(enabled)
        self._autostart_tooltip_key = tooltip_key
        self.set_autostart_checked_silent(checked)
        self._render_autostart_control()

    def present(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        self._foreground_activator(int(self.winId()))

    def allow_quit(self) -> None:
        self._allow_quit = True

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_quit:
            event.accept()
            return
        event.ignore()
        self.hide()
        if not self._notified_tray_once:
            self._notified_tray_once = True
            self.hidden_to_tray_first_time.emit()
