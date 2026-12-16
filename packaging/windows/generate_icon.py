"""Generate a multi-resolution Windows .ico asset matching QuickCap's vector icon."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import struct
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication


def _render_icon_png(size: int) -> bytes:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pad = max(1.0, size * 0.06)
        bg_rect = QRectF(pad, pad, size - 2 * pad, size - 2 * pad)
        radius = size * 0.22
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#007AFF")))
        painter.drawRoundedRect(bg_rect, radius, radius)

        stroke = max(1.6, size * 0.09)
        pen = QPen(
            QColor("#FFFFFF"),
            stroke,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        m = size * 0.24
        arm = size * 0.16
        x0, y0 = m, m
        x1, y1 = size - m, size - m

        painter.drawLine(int(x0), int(y0), int(x0 + arm), int(y0))
        painter.drawLine(int(x0), int(y0), int(x0), int(y0 + arm))
        painter.drawLine(int(x1), int(y0), int(x1 - arm), int(y0))
        painter.drawLine(int(x1), int(y0), int(x1), int(y0 + arm))
        painter.drawLine(int(x0), int(y1), int(x0 + arm), int(y1))
        painter.drawLine(int(x0), int(y1), int(x0), int(y1 - arm))
        painter.drawLine(int(x1), int(y1), int(x1 - arm), int(y1))
        painter.drawLine(int(x1), int(y1), int(x1), int(y1 - arm))

        r = max(1.8, size * 0.11)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#FFCC00")))
        painter.drawEllipse(QRectF(size * 0.5 - r, size * 0.5 - r, 2 * r, 2 * r))
    finally:
        painter.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not img.save(buf, "PNG"):
        raise RuntimeError(f"Failed to encode {size}x{size} icon frame to PNG.")
    return bytes(buf.data())


def build_ico(output_path: Path, sizes: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)) -> None:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["generate_icon"])

    frames: list[tuple[int, bytes]] = [(s, _render_icon_png(s)) for s in sizes]
    count = len(frames)
    header = struct.pack("<HHH", 0, 1, count)
    offset = 6 + 16 * count
    entries = bytearray()
    payload = bytearray()

    for size, png_bytes in frames:
        dim = 0 if size >= 256 else size
        entries.extend(
            struct.pack(
                "<BBBBHHII",
                dim,
                dim,
                0,
                0,
                1,
                32,
                len(png_bytes),
                offset,
            )
        )
        payload.extend(png_bytes)
        offset += len(png_bytes)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(header + bytes(entries) + bytes(payload))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate QuickCap Windows .ico file.")
    parser.add_argument("--output", required=True, help="Output .ico file path")
    args = parser.parse_args(argv)
    build_ico(Path(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
