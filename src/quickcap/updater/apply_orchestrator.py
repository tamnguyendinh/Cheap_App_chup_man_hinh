"""Pre-apply safety guards, TOCTOU re-verification, and detached msiexec.exe launcher."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import subprocess
import sys
from typing import Callable

from quickcap import APP_NAME
from quickcap.i18n import tr
from quickcap.updater.models import (
    MSI_EXECUTING_MUTEX_NAME,
    MSI_RELAUNCH_PROPERTY,
    MSI_UI_FLAG,
    ApplyGuardResult,
    PendingApplyRecord,
    StagedUpdate,
)
from quickcap.updater.state_store import UpdateStateStore
from quickcap.updater.verifier import UpdateVerificationError, verify_staged_msi

logger = logging.getLogger(__name__)

_SYNCHRONIZE = 0x00100000
_ERROR_FILE_NOT_FOUND = 2
_ERROR_ACCESS_DENIED = 5
_MB_OK_ICONERROR = 0x00000010


def is_frozen_installed_runtime() -> bool:
    """Return True iff running from a frozen PyInstaller executable (not source/.venv)."""
    return bool(getattr(sys, "frozen", False))


def is_msi_execute_mutex_busy(mutex_name: str = MSI_EXECUTING_MUTEX_NAME) -> bool:
    """Return True if Windows Installer currently holds Global\\_MSIExecute (avoids error 1618)."""
    if sys.platform != "win32":
        return False

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    ctypes.set_last_error(0)
    handle = kernel32.OpenMutexW(_SYNCHRONIZE, False, mutex_name)
    if handle:
        kernel32.CloseHandle(handle)
        return True

    err = ctypes.get_last_error()
    if err == _ERROR_ACCESS_DENIED:
        # Elevated SYSTEM Windows Installer session holds the mutex -> busy
        return True
    if err == _ERROR_FILE_NOT_FOUND:
        return False

    logger.debug("OpenMutexW(%s) returned unexpected Win32 error %d", mutex_name, err)
    return False


def resolve_msiexec_path() -> Path:
    """Resolve the absolute system path to msiexec.exe."""
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    return Path(system_root) / "System32" / "msiexec.exe"


def build_msiexec_args(
    msi_path: Path,
    msi_log_path: Path,
    *,
    ui_flag: str = MSI_UI_FLAG,
) -> list[str]:
    """Build argument vector for detached msiexec.exe (safe for paths containing spaces)."""
    return [
        str(resolve_msiexec_path()),
        "/i",
        str(Path(msi_path)),
        ui_flag,
        "/norestart",
        "/l*v",
        str(Path(msi_log_path)),
        MSI_RELAUNCH_PROPERTY,
    ]


def launch_detached_msiexec(
    msi_path: Path,
    msi_log_path: Path,
    *,
    ui_flag: str = MSI_UI_FLAG,
) -> int:
    """Spawn detached msiexec.exe directly (0 dynamic scripts, no CREATE_BREAKAWAY_FROM_JOB)."""
    log_target = Path(msi_log_path)
    log_target.parent.mkdir(parents=True, exist_ok=True)
    args = build_msiexec_args(msi_path, log_target, ui_flag=ui_flag)
    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    proc = subprocess.Popen(
        args,
        creationflags=creationflags,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return int(proc.pid)


def _default_native_error_notifier(title: str, message: str) -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MessageBoxW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.UINT,
        ]
        user32.MessageBoxW.restype = ctypes.c_int
        user32.MessageBoxW(None, message, title, _MB_OK_ICONERROR)
    except Exception:
        pass


class MsiApplyOrchestrator:
    """Enforces pre-apply guards, TOCTOU re-verify, pending marker write, teardown, and exit."""

    def __init__(
        self,
        state_store: UpdateStateStore,
        current_version: str,
        *,
        is_capture_idle_fn: Callable[[], bool],
        is_frozen_fn: Callable[[], bool] = is_frozen_installed_runtime,
        is_msi_busy_fn: Callable[[], bool] = is_msi_execute_mutex_busy,
        msi_property_reader: Callable[[Path], dict[str, str]] | None = None,
        spawner: Callable[[Path, Path], int] = launch_detached_msiexec,
        exit_fn: Callable[[int], None] = os._exit,
        fallback_error_notifier: Callable[[str, str], None] | None = None,
    ) -> None:
        self._state_store = state_store
        self._current_version = current_version
        self._is_capture_idle_fn = is_capture_idle_fn
        self._is_frozen_fn = is_frozen_fn
        self._is_msi_busy_fn = is_msi_busy_fn
        self._msi_property_reader = msi_property_reader
        self._spawner = spawner
        self._exit_fn = exit_fn
        self._fallback_error_notifier = (
            fallback_error_notifier
            if fallback_error_notifier is not None
            else _default_native_error_notifier
        )

    def check_apply_guards(self, staged: StagedUpdate) -> ApplyGuardResult:
        """Check CaptureState.IDLE, frozen runtime, binary/MSI existence, and MSI mutex."""
        if not self._is_capture_idle_fn():
            return ApplyGuardResult(allowed=False, error_key="update.err_capture_active")

        if not self._is_frozen_fn():
            return ApplyGuardResult(allowed=False, error_key="update.err_dev_mode")

        msiexec_path = resolve_msiexec_path()
        if not msiexec_path.is_file():
            return ApplyGuardResult(
                allowed=False,
                error_key="update.err_launch_failed",
                error_params=(("detail", f"msiexec.exe missing at {msiexec_path}"),),
            )

        if not Path(staged.msi_path).is_file():
            return ApplyGuardResult(
                allowed=False,
                error_key="update.err_verify_failed",
                error_params=(("detail", "staged MSI file missing"),),
            )

        if self._is_msi_busy_fn():
            return ApplyGuardResult(allowed=False, error_key="update.err_msi_busy")

        return ApplyGuardResult(allowed=True)

    def execute_apply(
        self,
        staged: StagedUpdate,
        *,
        teardown_before_spawn: Callable[[], None],
    ) -> ApplyGuardResult:
        """Run guards + TOCTOU re-verify + pending_apply.json + teardown + detached msiexec + exit."""
        guard = self.check_apply_guards(staged)
        if not guard.allowed:
            if guard.error_key == "update.err_verify_failed":
                self._state_store.clear_staged_update()
                self._state_store.cleanup_stale_files(keep_version=None)
            return guard

        # Mandatory TOCTOU re-verification immediately before teardown
        try:
            verify_staged_msi(
                staged.msi_path,
                staged.version,
                staged.sha256,
                current_version=self._current_version,
                msi_property_reader=self._msi_property_reader,
            )
        except UpdateVerificationError as exc:
            logger.error("TOCTOU verification failed before MSI apply: %s", exc.detail)
            self._state_store.clear_staged_update()
            self._state_store.cleanup_stale_files(keep_version=None)
            return ApplyGuardResult(
                allowed=False,
                error_key="update.err_verify_failed",
                error_params=(("detail", exc.detail),),
            )

        msi_log_path = self._state_store.get_msi_log_path(staged.version)
        pending = PendingApplyRecord(
            from_version=self._current_version,
            target_version=staged.version,
            msi_path=Path(staged.msi_path),
            msi_log_path=msi_log_path,
            started_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        try:
            self._state_store.save_pending_apply(pending)
        except OSError as exc:
            logger.error("Failed to persist pending_apply.json before teardown: %s", exc)
            return ApplyGuardResult(
                allowed=False,
                error_key="update.err_launch_failed",
                error_params=(("detail", str(exc)),),
            )

        logger.info(
            "Starting teardown and MSI upgrade %s -> %s (msi=%s, log=%s)",
            self._current_version,
            staged.version,
            staged.msi_path,
            msi_log_path,
        )
        teardown_before_spawn()

        try:
            pid = self._spawner(Path(staged.msi_path), msi_log_path)
            logger.info("Spawned detached msiexec.exe pid=%s", pid)
        except OSError as exc:
            self._state_store.clear_pending_apply()
            try:
                self._fallback_error_notifier(
                    APP_NAME,
                    tr("update.err_launch_failed", detail=str(exc)),
                )
            except Exception:
                pass
            self._exit_fn(1)
            return ApplyGuardResult(
                allowed=False,
                error_key="update.err_launch_failed",
                error_params=(("detail", str(exc)),),
            )

        self._exit_fn(0)
        return ApplyGuardResult(allowed=True)
