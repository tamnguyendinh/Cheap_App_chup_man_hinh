"""Single-instance enforcement using Win32 Named Mutex + QLocalServer/QLocalSocket."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from quickcap.platform_win.chat_targets import allow_set_foreground_window

logger = logging.getLogger(__name__)

MUTEX_NAME = r"Local\QuickCap_SingleInstance_Mutex_v1"
IPC_SERVER_NAME = "QuickCap_SingleInstance_IPC_v1"
ERROR_ALREADY_EXISTS = 183
IPC_ACTIVATE_MESSAGE = b"SHOW_CONTROL\n"


def _create_kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


class SingleInstanceGuard(QObject):
    """Ensures only one QuickCap instance runs and wakes the primary instance on second launch."""

    activate_requested = Signal()

    def __init__(
        self,
        parent: QObject | None = None,
        mutex_name: str = MUTEX_NAME,
        ipc_server_name: str = IPC_SERVER_NAME,
    ) -> None:
        super().__init__(parent)
        self._kernel32 = _create_kernel32()
        self._mutex_name = mutex_name
        self._ipc_server_name = ipc_server_name
        self._mutex_handle: int | None = None
        self._server: QLocalServer | None = None
        self._client_buffers: dict[QLocalSocket, bytearray] = {}

    def try_acquire_or_notify(self) -> bool:
        """Acquire single-instance lock, or notify existing instance and return False."""
        ctypes.set_last_error(0)
        handle = self._kernel32.CreateMutexW(None, False, self._mutex_name)
        last_error = ctypes.get_last_error()

        if not handle:
            logger.error("CreateMutexW failed with Win32 error %d", last_error)
            return True

        if last_error == ERROR_ALREADY_EXISTS:
            self._kernel32.CloseHandle(handle)
            self._notify_existing_instance()
            logger.info("Existing QuickCap instance detected and notified.")
            return False

        self._mutex_handle = int(handle)
        self._start_ipc_server()
        return True

    def _notify_existing_instance(self) -> bool:
        socket = QLocalSocket()
        socket.connectToServer(self._ipc_server_name)
        if not socket.waitForConnected(500):
            logger.warning(
                "Could not connect to existing QuickCap IPC server '%s': %s",
                self._ipc_server_name,
                socket.errorString(),
            )
            return False
        allow_set_foreground_window()
        socket.write(IPC_ACTIVATE_MESSAGE)
        socket.flush()
        socket.waitForBytesWritten(300)
        socket.waitForReadyRead(250)
        socket.disconnectFromServer()
        return True

    def _start_ipc_server(self) -> None:
        QLocalServer.removeServer(self._ipc_server_name)
        server = QLocalServer(self)
        server.newConnection.connect(self._on_new_connection)
        if not server.listen(self._ipc_server_name):
            logger.warning(
                "Failed to listen on QLocalServer '%s': %s",
                self._ipc_server_name,
                server.errorString(),
            )
            return
        self._server = server

    def _on_new_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            client = self._server.nextPendingConnection()
            if client is None:
                continue
            self._client_buffers[client] = bytearray()
            client.readyRead.connect(self._on_client_ready_read)
            client.disconnected.connect(self._on_client_disconnected)
            self._drain_client(client)

    def _on_client_ready_read(self) -> None:
        sender = self.sender()
        if isinstance(sender, QLocalSocket):
            self._drain_client(sender)

    def _drain_client(self, client: QLocalSocket) -> None:
        buf = self._client_buffers.get(client)
        if buf is None:
            return
        if client.bytesAvailable() > 0:
            buf.extend(bytes(client.readAll()))
        if b"SHOW_CONTROL" in buf:
            buf.clear()
            logger.info("Received SHOW_CONTROL wake-up from secondary instance.")
            self.activate_requested.emit()
            client.write(b"OK\n")
            client.flush()
            client.disconnectFromServer()

    def _on_client_disconnected(self) -> None:
        sender = self.sender()
        if isinstance(sender, QLocalSocket):
            self._client_buffers.pop(sender, None)
            sender.deleteLater()

    def release(self) -> None:
        """Close IPC server and release the Win32 Named Mutex."""
        for client in list(self._client_buffers.keys()):
            client.disconnectFromServer()
            client.deleteLater()
        self._client_buffers.clear()

        if self._server is not None:
            self._server.close()
            self._server.deleteLater()
            self._server = None
            QLocalServer.removeServer(self._ipc_server_name)

        if self._mutex_handle is not None:
            self._kernel32.CloseHandle(self._mutex_handle)
            self._mutex_handle = None
