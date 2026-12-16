"""Staging PNG file manager with atomic writes and 24-hour TTL cleanup."""

from __future__ import annotations

from datetime import datetime
import logging
import os
from pathlib import Path
import time

from PySide6.QtCore import QFile, QIODevice
from PySide6.QtGui import QImage, QImageWriter

from quickcap.platform_win.types import prepare_opaque_png_image

logger = logging.getLogger(__name__)


def get_default_staging_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
    return base / "QuickCap" / "staging"


class StagingManager:
    """Creates atomic temporary PNG files for Clipboard CF_HDROP, drag-drop, and share flows."""

    def __init__(self, staging_dir: Path | None = None, retention_hours: int = 24) -> None:
        self._staging_dir = staging_dir if staging_dir is not None else get_default_staging_dir()
        self._retention_hours = max(1, retention_hours)

    @property
    def staging_dir(self) -> Path:
        return self._staging_dir

    @property
    def retention_hours(self) -> int:
        return self._retention_hours

    def write_staging_png(self, image: QImage) -> Path:
        """Atomically save a PNG image inside the staging directory and return its path."""
        if image.isNull():
            raise ValueError("Cannot write null QImage to staging.")

        self._staging_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        ms = now.microsecond // 1000
        base_name = f"quickcap_{now.strftime('%Y%m%d_%H%M%S')}_{ms:03d}"
        target_path = self._staging_dir / f"{base_name}.png"
        counter = 1
        while target_path.exists():
            target_path = self._staging_dir / f"{base_name}_{counter}.png"
            counter += 1

        tmp_path = target_path.with_name(f"{target_path.name}.{os.getpid()}.tmp")
        try:
            png_img = prepare_opaque_png_image(image)
            qfile = QFile(str(tmp_path))
            if not qfile.open(QIODevice.OpenModeFlag.WriteOnly):
                raise RuntimeError(
                    f"Failed to open staging PNG temp file: {qfile.errorString()}"
                )
            try:
                writer = QImageWriter(qfile, b"PNG")
                saved = writer.write(png_img)
                qfile.flush()
            finally:
                qfile.close()
            if not saved or not tmp_path.exists() or tmp_path.stat().st_size <= 0:
                raise RuntimeError("Failed to write non-empty staging PNG file.")
            os.replace(tmp_path, target_path)
            return target_path
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise

    def cleanup_expired(self, now_epoch: float | None = None) -> int:
        """Delete staging files older than retention_hours; ignore locked files cleanly."""
        if not self._staging_dir.exists():
            return 0

        now = time.time() if now_epoch is None else now_epoch
        cutoff = now - (self._retention_hours * 3600.0)
        removed = 0

        for entry in self._staging_dir.iterdir():
            if not entry.is_file():
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed += 1
            except (PermissionError, OSError) as exc:
                logger.debug("Skipping locked/unremovable staging file %s: %s", entry.name, exc)

        if removed:
            logger.info("Cleaned up %d expired staging file(s).", removed)
        return removed
