"""Confirmation dialog displaying a pre-staged QuickCap update before MSI installation."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from quickcap.i18n import tr
from quickcap.updater.models import StagedUpdate


class UpdateReadyDialog(QDialog):
    """Shows staged version details, release notes, inline errors, and guarded OK confirmation."""

    confirm_apply_requested = Signal()

    def __init__(
        self,
        current_version: str,
        staged: StagedUpdate,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._current_version = current_version
        self._staged = staged
        self._raw_release_notes = staged.release_notes.strip()
        self._last_error_key: str | None = None
        self._last_error_params: dict[str, str] = {}
        self._last_error_raw: str | None = None

        self.setObjectName("updateReadyDialog")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(440)

        self._build_ui()
        self._apply_stylesheet()
        self.retranslate_ui()
        self.adjustSize()

    @property
    def staged_update(self) -> StagedUpdate:
        return self._staged

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        self.lbl_heading = QLabel("", self)
        self.lbl_heading.setObjectName("updateDialogHeading")
        self.lbl_heading.setWordWrap(True)
        root.addWidget(self.lbl_heading)

        self.lbl_body = QLabel("", self)
        self.lbl_body.setObjectName("updateDialogBody")
        self.lbl_body.setWordWrap(True)
        root.addWidget(self.lbl_body)

        self.lbl_notes_title = QLabel("", self)
        self.lbl_notes_title.setObjectName("updateNotesTitle")
        root.addWidget(self.lbl_notes_title)

        self.txt_release_notes = QPlainTextEdit(self)
        self.txt_release_notes.setObjectName("updateReleaseNotes")
        self.txt_release_notes.setReadOnly(True)
        self.txt_release_notes.setMaximumHeight(160)
        self.txt_release_notes.setMinimumHeight(96)
        root.addWidget(self.txt_release_notes)

        self.lbl_inline_error = QLabel("", self)
        self.lbl_inline_error.setObjectName("updateInlineError")
        self.lbl_inline_error.setWordWrap(True)
        self.lbl_inline_error.setVisible(False)
        root.addWidget(self.lbl_inline_error)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.btn_later = QPushButton("", self)
        self.btn_later.setObjectName("btnUpdateLater")
        self.btn_later.setFixedHeight(32)
        self.btn_later.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_later.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_later)

        self.btn_ok = QPushButton("", self)
        self.btn_ok.setObjectName("btnUpdateOk")
        self.btn_ok.setFixedHeight(32)
        self.btn_ok.setMinimumWidth(88)
        self.btn_ok.setDefault(True)
        self.btn_ok.setAutoDefault(True)
        self.btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        # CRITICAL: never wire directly to self.accept() — guards must run before closing
        self.btn_ok.clicked.connect(self._on_ok_clicked)
        btn_row.addWidget(self.btn_ok)

        root.addLayout(btn_row)

    def _apply_stylesheet(self) -> None:
        self.setStyleSheet(
            """
            QDialog#updateReadyDialog {
                background-color: #F4F6FA;
            }
            QLabel#updateDialogHeading {
                color: #161A22;
                font-family: "Segoe UI";
                font-size: 14px;
                font-weight: 700;
            }
            QLabel#updateDialogBody {
                color: #2C3444;
                font-family: "Segoe UI";
                font-size: 12px;
            }
            QLabel#updateNotesTitle {
                color: #2C3444;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 600;
            }
            QPlainTextEdit#updateReleaseNotes {
                background-color: #FFFFFF;
                border: 1px solid #DDE3EE;
                border-radius: 8px;
                padding: 6px 8px;
                color: #1A202C;
                font-family: "Segoe UI";
                font-size: 12px;
            }
            QLabel#updateInlineError {
                color: #C62828;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton#btnUpdateOk {
                background-color: #16A34A;
                color: #FFFFFF;
                border: none;
                border-radius: 7px;
                padding: 4px 16px;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton#btnUpdateOk:hover {
                background-color: #15803D;
            }
            QPushButton#btnUpdateOk:disabled {
                background-color: #86EFAC;
                color: #FFFFFF;
            }
            QPushButton#btnUpdateLater {
                background-color: #EDF1F8;
                color: #1C2331;
                border: 1px solid #CFD7E6;
                border-radius: 7px;
                padding: 4px 14px;
                font-family: "Segoe UI";
                font-size: 12px;
                font-weight: 500;
            }
            QPushButton#btnUpdateLater:hover {
                background-color: #E2E8F4;
            }
            """
        )

    def _on_ok_clicked(self) -> None:
        self._last_error_key = None
        self._last_error_params = {}
        self._last_error_raw = None
        self.lbl_inline_error.setVisible(False)
        self.lbl_inline_error.setText("")
        self.set_applying(True)
        self.confirm_apply_requested.emit()

    def set_applying(self, busy: bool) -> None:
        """Disable confirmation controls while guard checks or MSI launch are in progress."""
        self.btn_ok.setEnabled(not busy)
        self.btn_later.setEnabled(not busy)

    def show_apply_error(
        self,
        message: str,
        *,
        error_key: str | None = None,
        error_params: dict[str, str] | None = None,
    ) -> None:
        """Show an inline error message, re-enable buttons, and keep dialog open for retry."""
        self._last_error_key = error_key
        self._last_error_params = dict(error_params) if error_params else {}
        self._last_error_raw = message
        self.lbl_inline_error.setText(message)
        self.lbl_inline_error.setVisible(True)
        self.set_applying(False)
        self.adjustSize()

    def retranslate_ui(self) -> None:
        """Live-update all dialog labels and buttons when interface language changes."""
        self.setWindowTitle(tr("update.dialog_title"))
        self.lbl_heading.setText(tr("update.dialog_heading", target=self._staged.version))
        self.lbl_body.setText(
            tr(
                "update.dialog_body",
                target=self._staged.version,
                current=self._current_version,
            )
        )
        self.lbl_notes_title.setText(tr("update.dialog_notes_label"))
        if self._raw_release_notes:
            self.txt_release_notes.setPlainText(self._raw_release_notes)
        else:
            self.txt_release_notes.setPlainText(tr("update.dialog_notes_empty"))
        self.btn_ok.setText(tr("update.dialog_btn_ok"))
        self.btn_later.setText(tr("update.dialog_btn_later"))
        if self.lbl_inline_error.isVisible():
            if self._last_error_key:
                self.lbl_inline_error.setText(
                    tr(self._last_error_key, **self._last_error_params)
                )
            elif self._last_error_raw is not None:
                self.lbl_inline_error.setText(self._last_error_raw)
        self.adjustSize()
