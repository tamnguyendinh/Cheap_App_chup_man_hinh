"""Atomic image saving and Hybrid Quick-Share export orchestration."""

from __future__ import annotations

from datetime import datetime
import logging
import os
from pathlib import Path
from typing import Callable, Sequence

from PySide6.QtCore import QFile, QIODevice
from PySide6.QtGui import QImage, QImageWriter

from quickcap.annotations.compositor import AnnotationCompositor
from quickcap.annotations.models import AnnotationItem
from quickcap.app.config_store import ConfigStore
from quickcap.export.staging_manager import StagingManager
from quickcap.i18n import tr
from quickcap.platform_win.chat_targets import activate_chat_window, send_ctrl_v_only
from quickcap.platform_win.clipboard_win import (
    write_file_only_to_clipboard,
    write_image_and_file_to_clipboard,
)
from quickcap.platform_win.types import (
    CapturedRegion,
    ChatTarget,
    SaveResult,
    ShareActionResult,
    prepare_opaque_png_image,
)
from quickcap.platform_win.win_share import invoke_windows_share_sheet, reveal_file_in_explorer

logger = logging.getLogger(__name__)


def generate_default_filename(ext: str = "png", now: datetime | None = None) -> str:
    """Generate default Capture_YYYYMMDD_HHMMSS.<ext> filename."""
    clean_ext = ext.strip().lower().lstrip(".")
    if clean_ext in ("jpg", "jpeg"):
        clean_ext = "jpg"
    else:
        clean_ext = "png"
    ts = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return f"Capture_{ts}.{clean_ext}"


def save_image_atomic(
    image: QImage,
    target_path: Path,
    jpeg_quality: int = 95,
) -> SaveResult:
    """Save 24-bit lossless PNG or optimized JPEG atomically via .<pid>.tmp + os.replace."""
    if image.isNull():
        return SaveResult(
            ok=False,
            cancelled=False,
            file_path=None,
            error_message=tr("export.err_empty_image"),
        )

    target = Path(target_path)
    suffix = target.suffix.lower()
    if suffix in (".jpg", ".jpeg"):
        img_format = "JPG"
        quality = max(60, min(100, int(jpeg_quality)))
    else:
        img_format = "PNG"
        quality = -1

    tmp_path = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        prepared = prepare_opaque_png_image(image)
        qfile = QFile(str(tmp_path))
        if not qfile.open(QIODevice.OpenModeFlag.WriteOnly):
            raise RuntimeError(tr("export.err_save_failed", fmt=img_format))
        try:
            writer = QImageWriter(qfile, img_format.encode("ascii"))
            if img_format == "JPG":
                writer.setQuality(quality)
                writer.setOptimizedWrite(True)
            saved = writer.write(prepared)
            qfile.flush()
        finally:
            qfile.close()
        if not saved or not tmp_path.exists() or tmp_path.stat().st_size <= 0:
            raise RuntimeError(tr("export.err_save_failed", fmt=img_format))
        os.replace(tmp_path, target)
        logger.info("Saved screenshot atomically (%s, %dx%d)", img_format, image.width(), image.height())
        return SaveResult(ok=True, cancelled=False, file_path=target, error_message="")
    except Exception as exc:
        logger.error("Atomic image save failed for %s: %s", target, exc)
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return SaveResult(ok=False, cancelled=False, file_path=None, error_message=str(exc))


class ExportService:
    """Coordinates 1:1 flattening, atomic saving, Clipboard copy, and Hybrid Quick-Share."""

    def __init__(
        self,
        config_store: ConfigStore,
        staging_manager: StagingManager,
        compositor: AnnotationCompositor,
        clipboard_writer: Callable[[QImage, Path | None], tuple[bool, str]] | None = None,
        file_clipboard_writer: Callable[[Path], tuple[bool, str]] | None = None,
        window_activator: Callable[[int], tuple[bool, str]] | None = None,
        paste_sender: Callable[[], tuple[bool, str]] | None = None,
        win_share_invoker: Callable[[int, Path], tuple[bool, str]] | None = None,
        explorer_revealer: Callable[[Path], bool] | None = None,
    ) -> None:
        self._config_store = config_store
        self._staging_manager = staging_manager
        self._compositor = compositor
        self._clipboard_writer = clipboard_writer or write_image_and_file_to_clipboard
        if file_clipboard_writer is not None:
            self._file_clipboard_writer: Callable[[Path], tuple[bool, str]] | None = (
                file_clipboard_writer
            )
        elif clipboard_writer is None:
            self._file_clipboard_writer = write_file_only_to_clipboard
        else:
            self._file_clipboard_writer = None
        self._window_activator = window_activator or activate_chat_window
        self._paste_sender = paste_sender or send_ctrl_v_only
        self._win_share_invoker = win_share_invoker or invoke_windows_share_sheet
        self._explorer_revealer = explorer_revealer or reveal_file_in_explorer

    def compose_final_image(
        self,
        region: CapturedRegion,
        items: Sequence[AnnotationItem],
    ) -> QImage:
        base_qimage = region.to_qimage()
        sel = region.selection_local_logical.normalized()
        return self._compositor.render(base_qimage, items, (sel.width, sel.height))

    def save_to_path(
        self,
        region: CapturedRegion,
        items: Sequence[AnnotationItem],
        target_path: Path,
        jpeg_quality: int = 95,
    ) -> SaveResult:
        final_image = self.compose_final_image(region, items)
        return save_image_atomic(final_image, target_path, jpeg_quality=jpeg_quality)

    def prepare_drag_file(
        self,
        region: CapturedRegion,
        items: Sequence[AnnotationItem],
    ) -> Path:
        final_image = self.compose_final_image(region, items)
        return self._staging_manager.write_staging_png(final_image)

    def copy_to_clipboard(
        self,
        region: CapturedRegion,
        items: Sequence[AnnotationItem],
    ) -> ShareActionResult:
        final_image = self.compose_final_image(region, items)
        staging_path: Path | None = None
        try:
            staging_path = self._staging_manager.write_staging_png(final_image)
        except Exception as exc:
            logger.warning("Staging PNG failed during copy (%s); continuing with image formats.", exc)

        ok, err = self._clipboard_writer(final_image, staging_path)
        if not ok:
            return ShareActionResult(
                ok=False,
                method="clipboard",
                target_name="Clipboard",
                staging_path=staging_path,
                degraded_reason=err,
                user_message=tr("export.clipboard_failed", error=err),
            )
        return ShareActionResult(
            ok=True,
            method="clipboard",
            target_name="Clipboard",
            staging_path=staging_path,
            degraded_reason="",
            user_message=tr("export.clipboard_success"),
        )

    def share_to_chat_target(
        self,
        region: CapturedRegion,
        items: Sequence[AnnotationItem],
        target: ChatTarget,
        auto_paste: bool,
        prefer_original_file: bool = True,
    ) -> ShareActionResult:
        final_image = self.compose_final_image(region, items)
        staging_path: Path | None = None
        try:
            staging_path = self._staging_manager.write_staging_png(final_image)
        except Exception as exc:
            logger.warning(
                "Staging PNG failed during chat share (%s); falling back to full clipboard.",
                exc,
            )

        if (
            prefer_original_file
            and staging_path is not None
            and self._file_clipboard_writer is not None
        ):
            clip_ok, clip_err = self._file_clipboard_writer(staging_path)
            if not clip_ok:
                logger.warning(
                    "File-only clipboard write failed (%s); falling back to full clipboard.",
                    clip_err,
                )
                clip_ok, clip_err = self._clipboard_writer(final_image, staging_path)
        else:
            clip_ok, clip_err = self._clipboard_writer(final_image, staging_path)
        if not clip_ok:
            return ShareActionResult(
                ok=False,
                method="chat_target",
                target_name=target.display_name,
                staging_path=staging_path,
                degraded_reason=clip_err,
                user_message=tr("export.chat_clipboard_failed", error=clip_err),
            )

        focus_ok, focus_err = self._window_activator(target.hwnd)
        if not focus_ok:
            return ShareActionResult(
                ok=True,
                method="chat_target",
                target_name=target.display_name,
                staging_path=staging_path,
                degraded_reason=focus_err or "UIPI_OR_FOCUS_BLOCKED",
                user_message=tr("export.chat_focus_blocked", target=target.display_name),
            )

        if auto_paste:
            paste_ok, paste_err = self._paste_sender()
            if paste_ok:
                return ShareActionResult(
                    ok=True,
                    method="chat_target_autopaste",
                    target_name=target.display_name,
                    staging_path=staging_path,
                    degraded_reason="",
                    user_message=tr("export.chat_autopaste_success", target=target.display_name),
                )
            return ShareActionResult(
                ok=True,
                method="chat_target",
                target_name=target.display_name,
                staging_path=staging_path,
                degraded_reason=paste_err,
                user_message=tr("export.chat_autopaste_fallback", target=target.display_name),
            )

        return ShareActionResult(
            ok=True,
            method="chat_target",
            target_name=target.display_name,
            staging_path=staging_path,
            degraded_reason="",
            user_message=tr("export.chat_focus_success", target=target.display_name),
        )

    def share_via_windows_sheet(
        self,
        region: CapturedRegion,
        items: Sequence[AnnotationItem],
        owner_hwnd: int,
    ) -> ShareActionResult:
        final_image = self.compose_final_image(region, items)
        staging_path = self._staging_manager.write_staging_png(final_image)
        self._clipboard_writer(final_image, staging_path)

        win_ok, reason = self._win_share_invoker(owner_hwnd, staging_path)
        if win_ok:
            return ShareActionResult(
                ok=True,
                method="windows_share",
                target_name="Windows Share",
                staging_path=staging_path,
                degraded_reason="",
                user_message=tr("export.win_share_opened"),
            )

        explorer_ok = self._explorer_revealer(staging_path)
        if explorer_ok:
            return ShareActionResult(
                ok=True,
                method="explorer_fallback",
                target_name="Windows Explorer",
                staging_path=staging_path,
                degraded_reason=reason,
                user_message=tr("export.explorer_fallback_success"),
            )
        return ShareActionResult(
            ok=False,
            method="explorer_fallback",
            target_name="Windows Explorer",
            staging_path=staging_path,
            degraded_reason=reason or "EXPLORER_FAILED",
            user_message=tr("export.explorer_fallback_failed"),
        )
