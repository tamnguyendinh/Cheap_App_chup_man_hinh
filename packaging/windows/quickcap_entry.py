"""Windows PyInstaller packaging entrypoint for QuickCap.

Handles `--version`, `--cleanup-autostart`, and read-only `--self-check` cleanly
even when built as a Windows GUI-subsystem binary (`console=False`), and normalizes
`quickcap.exe -m quickcap ...` invocations produced by legacy Windows HKCU Run
autostart entries without loading Qt for non-GUI CLI flags.
"""

from __future__ import annotations

import ctypes
import sys

from quickcap import APP_NAME, APP_VERSION

SELF_CHECK_PASS_TOKEN = "SELF_CHECK PASS"


def _write_stdout_line(text: str) -> None:
    payload = (text + "\n").encode("utf-8")
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        std_output_handle = -11
        invalid_handle = ctypes.c_void_p(-1).value
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        handle = kernel32.GetStdHandle(std_output_handle)
        if handle and handle != invalid_handle:
            written = ctypes.c_uint32(0)
            ok = kernel32.WriteFile(
                ctypes.c_void_p(handle),
                payload,
                len(payload),
                ctypes.byref(written),
                None,
            )
            if ok:
                return
        attach_parent_process = 0xFFFFFFFF
        if kernel32.AttachConsole(attach_parent_process):
            try:
                with open("CONOUT$", "wb") as conout:
                    conout.write(payload)
                    conout.flush()
                return
            except OSError:
                pass
    if sys.stdout is not None:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()


def _normalize_argv(argv: list[str]) -> list[str]:
    if len(argv) >= 2 and argv[0] == "-m" and argv[1] == "quickcap":
        return argv[2:]
    return argv


def _run_self_check() -> tuple[bool, str]:
    """Run read-only runtime smoke verification for the frozen Windows bundle.

    Verifies:
    1. 0-OpenSSL stdlib/dependencies (`hashlib`, `uuid`, `logging.handlers`, `mss`, `psutil`).
    2. Qt Widgets + QPA platform plugin + real PNG and JPEG (`qjpeg.dll`) encoding.
    3. Local Named-Pipe IPC (`QtNetwork` `QLocalServer`/`QLocalSocket`) on a random pipe name.

    Strictly read-only: never writes config/logs, never touches HKCU registry,
    never acquires production single-instance mutex, never touches clipboard,
    never shows UI/tray, and never calls `app.quit()`.
    """
    try:
        import hashlib
        import logging.handlers
        import uuid

        import mss
        import psutil

        digest = hashlib.sha256(b"quickcap-self-check").hexdigest()
        if len(digest) != 64:
            raise RuntimeError(f"Unexpected SHA-256 digest length: {len(digest)}")

        token = uuid.uuid4().hex
        if len(token) != 32:
            raise RuntimeError(f"Unexpected UUID4 hex length: {len(token)}")

        if logging.handlers.RotatingFileHandler is None:
            raise RuntimeError("logging.handlers.RotatingFileHandler unavailable")
        if mss.mss is None:
            raise RuntimeError("mss.mss unavailable")
        if psutil.Process().pid <= 0:
            raise RuntimeError("psutil.Process().pid returned non-positive PID")

        if sys.platform == "win32":
            from quickcap.updater.verifier import probe_msi_api_available
            from quickcap.updater.winhttp_transport import probe_winhttp_available

            winhttp_ok, winhttp_detail = probe_winhttp_available()
            if not winhttp_ok:
                raise RuntimeError(f"WinHTTP offline probe failed: {winhttp_detail}")
            msi_ok, msi_detail = probe_msi_api_available()
            if not msi_ok:
                raise RuntimeError(f"MSI API offline probe failed: {msi_detail}")

        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QColor, QImage, QImageWriter
        from PySide6.QtWidgets import QApplication
        from quickcap.platform_win.display_capture import (
            configure_qt_highdpi_policy,
            lock_process_dpi_awareness,
        )

        lock_process_dpi_awareness()
        configure_qt_highdpi_policy()

        app = QApplication.instance() or QApplication(["quickcap", "--self-check"])
        if not app.platformName():
            raise RuntimeError("QApplication.platformName() is empty")

        if sys.platform == "win32" and app.platformName().lower() == "windows":
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            shcore.GetProcessDpiAwareness.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
            shcore.GetProcessDpiAwareness.restype = ctypes.c_long
            awareness = ctypes.c_int(-1)
            hr = int(shcore.GetProcessDpiAwareness(None, ctypes.byref(awareness)))
            if hr != 0 or awareness.value != 2:
                raise RuntimeError(
                    f"Expected PROCESS_PER_MONITOR_DPI_AWARE (2), got awareness={awareness.value} (hr={hr:#x})"
                )

        formats = {
            bytes(fmt).decode("ascii", errors="ignore").lower()
            for fmt in QImageWriter.supportedImageFormats()
        }
        if "png" not in formats:
            raise RuntimeError(f"PNG writer missing from QImageWriter formats: {sorted(formats)}")
        if "jpg" not in formats and "jpeg" not in formats:
            raise RuntimeError(
                f"JPEG writer missing from QImageWriter formats (qjpeg.dll): {sorted(formats)}"
            )

        probe_img = QImage(4, 4, QImage.Format.Format_ARGB32)
        probe_img.fill(QColor(12, 34, 56, 255))

        png_buf = QBuffer()
        if not png_buf.open(QIODevice.OpenModeFlag.WriteOnly):
            raise RuntimeError("Failed to open QBuffer for PNG probe")
        try:
            saved_png = probe_img.save(png_buf, "PNG")
            png_bytes = bytes(png_buf.data())
        finally:
            png_buf.close()
        if not saved_png or not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            raise RuntimeError("PNG encoding probe failed")

        jpg_buf = QBuffer()
        if not jpg_buf.open(QIODevice.OpenModeFlag.WriteOnly):
            raise RuntimeError("Failed to open QBuffer for JPG probe")
        try:
            saved_jpg = probe_img.save(jpg_buf, "JPG", 92)
            jpg_bytes = bytes(jpg_buf.data())
        finally:
            jpg_buf.close()
        if not saved_jpg or not jpg_bytes.startswith(b"\xff\xd8\xff"):
            raise RuntimeError("JPG encoding probe failed (qjpeg.dll)")

        from PySide6.QtNetwork import QLocalServer, QLocalSocket

        pipe_name = f"QuickCap_SelfCheck_IPC_{token[:12]}"
        server = QLocalServer()
        client = QLocalSocket()
        conn: QLocalSocket | None = None
        try:
            QLocalServer.removeServer(pipe_name)
            if not server.listen(pipe_name):
                raise RuntimeError(f"QLocalServer.listen failed: {server.errorString()}")

            client.connectToServer(pipe_name)
            if not client.waitForConnected(500):
                raise RuntimeError(f"QLocalSocket.waitForConnected failed: {client.errorString()}")

            if not server.waitForNewConnection(500):
                raise RuntimeError(
                    f"QLocalServer.waitForNewConnection failed: {server.errorString()}"
                )
            conn = server.nextPendingConnection()
            if conn is None:
                raise RuntimeError("QLocalServer.nextPendingConnection returned None")

            written = client.write(b"PING\n")
            if written != 5:
                raise RuntimeError(f"QLocalSocket.write wrote {written} bytes (expected 5)")
            client.flush()
            if client.bytesToWrite() > 0 and not client.waitForBytesWritten(300):
                raise RuntimeError(
                    f"QLocalSocket.waitForBytesWritten failed: {client.errorString()}"
                )

            if conn.bytesAvailable() == 0 and not conn.waitForReadyRead(300):
                raise RuntimeError(f"QLocalSocket.waitForReadyRead failed: {conn.errorString()}")
            received = bytes(conn.readAll())
            if b"PING" not in received:
                raise RuntimeError(f"Unexpected QLocalServer IPC payload: {received!r}")
        finally:
            if conn is not None:
                conn.close()
            client.close()
            server.close()
            QLocalServer.removeServer(pipe_name)

        return (True, f"{APP_NAME} {APP_VERSION} {SELF_CHECK_PASS_TOKEN}")
    except Exception as exc:
        return (False, f"{APP_NAME} {APP_VERSION} SELF_CHECK FAIL: {exc}")


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    args = _normalize_argv(raw_args)
    if "--version" in args:
        _write_stdout_line(f"{APP_NAME} {APP_VERSION}")
        return 0
    if "--cleanup-autostart" in args:
        from quickcap.app.autostart import cleanup_autostart_on_uninstall

        cleanup_autostart_on_uninstall()
        return 0
    if "--self-check" in args:
        ok, message = _run_self_check()
        _write_stdout_line(message)
        return 0 if ok else 1
    from quickcap.app.bootstrap import run_application

    return run_application(args)


if __name__ == "__main__":
    raise SystemExit(main())
