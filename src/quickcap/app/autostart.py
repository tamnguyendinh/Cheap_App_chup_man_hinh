"""Windows HKCU\\...\\Run autostart registration, validation, and reconciliation for QuickCap."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re
import sys
from typing import Callable
import winreg

from quickcap.i18n import tr

logger = logging.getLogger(__name__)

AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "QuickCap"
STARTUP_APPROVED_RUN_PATH = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
)
STARTUP_APPROVED_ENABLED_BYTES: bytes = b"\x02" + b"\x00" * 11

_UNQUOTED_EXE_RE = re.compile(r"^(.+?\.exe)(?:\s|$)", re.IGNORECASE)
_PYTHON_INTERPRETER_STEMS: frozenset[str] = frozenset({"python", "pythonw"})
_PYTHON_VERSIONED_STEM_RE = re.compile(r"^pythonw?3(?:\.\d+)*$", re.IGNORECASE)


@dataclass(frozen=True)
class AutostartStatus:
    """Resolved snapshot of QuickCap's Windows HKCU Run and StartupApproved state."""

    registered: bool
    raw_command: str | None
    target_path: Path | None
    target_exists: bool
    target_is_python: bool
    target_matches_current: bool
    disabled_by_windows: bool
    effective_enabled: bool
    active_for_current_exe: bool


@dataclass(frozen=True)
class AutostartReconcileResult:
    """Outcome of startup autostart reconciliation for UI and ConfigStore wiring."""

    ui_checked: bool
    ui_enabled: bool
    sync_config: bool
    config_value: bool
    disabled_by_windows: bool
    tooltip_key: str | None = None
    other_target_path: Path | None = None


def is_frozen_runtime() -> bool:
    """Return True when running inside a frozen PyInstaller executable."""
    return bool(getattr(sys, "frozen", False))


def _is_python_interpreter(path: Path | None) -> bool:
    """Return True if *path* points to a Python/Pythonw interpreter executable."""
    if path is None:
        return False
    stem = path.stem.lower()
    return stem in _PYTHON_INTERPRETER_STEMS or bool(_PYTHON_VERSIONED_STEM_RE.match(stem))


def _normalize_comparable_path(path: Path) -> str:
    """Normalize a filesystem path for case- and separator-insensitive Windows comparison."""
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return os.path.normcase(os.path.normpath(str(resolved)))


def _paths_equal(path_a: Path | None, path_b: Path | None) -> bool:
    """Return True if two optional paths refer to the same normalized location."""
    if path_a is None or path_b is None:
        return False
    return _normalize_comparable_path(path_a) == _normalize_comparable_path(path_b)


def resolve_autostart_executable(
    *,
    frozen: bool | None = None,
    executable: Path | None = None,
) -> Path:
    """Resolve the absolute frozen QuickCap executable path used for Windows autostart."""
    if frozen is False:
        raise RuntimeError("Windows autostart requires a frozen QuickCap executable.")

    is_frozen = is_frozen_runtime() if frozen is None else bool(frozen)
    if executable is not None:
        raw_path = Path(executable)
    else:
        if not is_frozen:
            raise RuntimeError("Windows autostart requires a frozen QuickCap executable.")
        raw_path = Path(sys.executable)

    if _is_python_interpreter(raw_path):
        raise ValueError(f"Refusing Python interpreter as autostart target: {raw_path}")

    try:
        return raw_path.resolve()
    except OSError:
        return raw_path


def build_autostart_command(
    executable: Path | None = None,
    *,
    frozen: bool | None = None,
) -> str:
    """Build the canonical Registry Run command line to launch frozen QuickCap into System Tray."""
    target = resolve_autostart_executable(frozen=frozen, executable=executable)
    return f'"{target}" --tray'


def extract_autostart_executable(command: str) -> Path | None:
    """Parse the target executable path from a Windows Run Registry command line."""
    if not isinstance(command, str):
        return None
    stripped = command.strip()
    if not stripped:
        return None

    raw_exe: str
    if stripped.startswith('"'):
        end_quote = stripped.find('"', 1)
        if end_quote == -1:
            return None
        raw_exe = stripped[1:end_quote].strip()
    else:
        match = _UNQUOTED_EXE_RE.match(stripped)
        if match is not None:
            raw_exe = match.group(1).strip()
        else:
            raw_exe = stripped.split(None, 1)[0].strip()

    if not raw_exe:
        return None
    if "%" in raw_exe:
        raw_exe = os.path.expandvars(raw_exe).strip()
        if not raw_exe:
            return None
    return Path(raw_exe)


def is_startup_approved_disabled_bytes(raw_bytes: bytes | bytearray | None) -> bool:
    """Return True if a Windows StartupApproved REG_BINARY value marks the startup entry disabled."""
    if not raw_bytes or not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        return False
    return bool(raw_bytes[0] & 0x01)


def _path_is_file_safe(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _read_run_command(value_name: str) -> str | None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_READ
        ) as key:
            val, reg_type = winreg.QueryValueEx(key, value_name)
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("Failed to read autostart registry value (%s): %s", value_name, exc)
        return None

    if reg_type not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
        return None
    if not isinstance(val, str) or not val.strip():
        return None
    return val


def _read_startup_approved_bytes(value_name: str) -> bytes | None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_RUN_PATH, 0, winreg.KEY_READ
        ) as key:
            val, reg_type = winreg.QueryValueEx(key, value_name)
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning(
            "Failed to read Windows StartupApproved value (%s): %s", value_name, exc
        )
        return None

    if reg_type != winreg.REG_BINARY or not isinstance(val, (bytes, bytearray)):
        return None
    return bytes(val)


def get_autostart_status(
    value_name: str = AUTOSTART_VALUE_NAME,
    *,
    exists_fn: Callable[[Path], bool] | None = None,
    frozen: bool | None = None,
    current_executable: Path | None = None,
) -> AutostartStatus:
    """Inspect HKCU Run, executable ownership/existence, and Windows StartupApproved status."""
    raw_command = _read_run_command(value_name)
    registered = raw_command is not None
    target_path = extract_autostart_executable(raw_command) if raw_command is not None else None
    check_exists = exists_fn if exists_fn is not None else _path_is_file_safe
    target_exists = bool(target_path is not None and check_exists(target_path))
    target_is_python = _is_python_interpreter(target_path)

    is_frozen = is_frozen_runtime() if frozen is None else bool(frozen)
    if current_executable is not None:
        active_exe: Path | None = Path(current_executable)
    elif is_frozen:
        active_exe = Path(sys.executable)
    else:
        active_exe = None

    target_matches_current = bool(
        is_frozen
        and active_exe is not None
        and target_path is not None
        and not target_is_python
        and _paths_equal(target_path, active_exe)
    )

    approved_bytes = _read_startup_approved_bytes(value_name)
    disabled_by_windows = is_startup_approved_disabled_bytes(approved_bytes)
    effective_enabled = (
        registered and target_exists and not target_is_python and not disabled_by_windows
    )
    active_for_current_exe = effective_enabled and target_matches_current

    return AutostartStatus(
        registered=registered,
        raw_command=raw_command,
        target_path=target_path,
        target_exists=target_exists,
        target_is_python=target_is_python,
        target_matches_current=target_matches_current,
        disabled_by_windows=disabled_by_windows,
        effective_enabled=effective_enabled,
        active_for_current_exe=active_for_current_exe,
    )


def is_autostart_enabled(value_name: str = AUTOSTART_VALUE_NAME) -> bool:
    """Return True if QuickCap autostart points to an existing non-Python binary and is not blocked by Windows."""
    return get_autostart_status(value_name=value_name).effective_enabled


def _clear_startup_approved_disabled(value_name: str) -> None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            STARTUP_APPROVED_RUN_PATH,
            0,
            winreg.KEY_READ | winreg.KEY_SET_VALUE,
        ) as key:
            try:
                val, reg_type = winreg.QueryValueEx(key, value_name)
            except FileNotFoundError:
                return
            if (
                reg_type == winreg.REG_BINARY
                and isinstance(val, (bytes, bytearray))
                and is_startup_approved_disabled_bytes(val)
            ):
                winreg.SetValueEx(
                    key,
                    value_name,
                    0,
                    winreg.REG_BINARY,
                    STARTUP_APPROVED_ENABLED_BYTES,
                )
                logger.info(
                    "Cleared Windows StartupApproved disabled state for autostart (%s)",
                    value_name,
                )
    except FileNotFoundError:
        return
    except OSError as exc:
        logger.warning(
            "Failed to clear Windows StartupApproved disabled state (%s): %s",
            value_name,
            exc,
        )


def _delete_run_value(value_name: str) -> None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            AUTOSTART_REG_PATH,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            try:
                winreg.DeleteValue(key, value_name)
            except FileNotFoundError:
                pass
    except FileNotFoundError:
        pass


def _delete_startup_approved_value(value_name: str) -> None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            STARTUP_APPROVED_RUN_PATH,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.DeleteValue(key, value_name)
    except FileNotFoundError:
        return
    except OSError as exc:
        logger.debug(
            "Best-effort delete of StartupApproved value (%s) skipped: %s",
            value_name,
            exc,
        )


def set_autostart_enabled(
    enabled: bool,
    command: str | None = None,
    value_name: str = AUTOSTART_VALUE_NAME,
    *,
    frozen: bool | None = None,
    executable: Path | None = None,
) -> tuple[bool, str]:
    """Enable or disable QuickCap Windows startup under HKCU\\...\\Run and StartupApproved\\Run."""
    is_frozen = is_frozen_runtime() if frozen is None else bool(frozen)
    if not is_frozen:
        logger.info(
            "Blocked Windows autostart update (%s, enabled=%s) in non-frozen dev runtime.",
            value_name,
            enabled,
        )
        return False, tr("autostart.err_dev_mode")

    try:
        if enabled:
            if command is not None:
                parsed = extract_autostart_executable(command)
                if parsed is None or _is_python_interpreter(parsed):
                    logger.warning(
                        "Refused invalid Windows autostart command (%s): %r",
                        value_name,
                        command,
                    )
                    return False, "Invalid autostart command target"
                cmd = command
            else:
                cmd = build_autostart_command(executable=executable, frozen=True)

            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER,
                AUTOSTART_REG_PATH,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
            _clear_startup_approved_disabled(value_name)
            logger.info("Enabled Windows autostart (%s): %s", value_name, cmd)
            return True, ""

        _delete_run_value(value_name)
        _delete_startup_approved_value(value_name)
        logger.info("Disabled Windows autostart (%s)", value_name)
        return True, ""
    except (OSError, ValueError, RuntimeError) as exc:
        logger.error("Failed to update Windows autostart (%s): %s", value_name, exc)
        return False, str(exc)


def reconcile_autostart_on_startup(
    config_enabled: bool,
    value_name: str = AUTOSTART_VALUE_NAME,
    *,
    frozen: bool | None = None,
    current_executable: Path | None = None,
    expected_command: str | None = None,
    exists_fn: Callable[[Path], bool] | None = None,
) -> AutostartReconcileResult:
    """Reconcile HKCU Run autostart state at application startup following the 7-row decision table."""
    is_frozen = is_frozen_runtime() if frozen is None else bool(frozen)
    effective_exe = current_executable
    if effective_exe is None and expected_command is not None:
        effective_exe = extract_autostart_executable(expected_command)

    status = get_autostart_status(
        value_name=value_name,
        exists_fn=exists_fn,
        frozen=is_frozen,
        current_executable=effective_exe,
    )

    # Row 1: Non-frozen dev runtime (.venv) -> 0 Registry writes, 0 config writes, UI disabled
    if not is_frozen:
        return AutostartReconcileResult(
            ui_checked=status.effective_enabled,
            ui_enabled=False,
            sync_config=False,
            config_value=config_enabled,
            disabled_by_windows=status.disabled_by_windows,
            tooltip_key="control.chk_autostart_dev_mode_tip",
        )

    # Row 2: Run value absent -> 0 Registry writes (evaluated BEFORE disabled_by_windows)
    if not status.registered:
        return AutostartReconcileResult(
            ui_checked=False,
            ui_enabled=True,
            sync_config=True,
            config_value=False,
            disabled_by_windows=False,
            tooltip_key=None,
        )

    # Row 3: Disabled by Windows StartupApproved -> 0 Registry writes, log WARNING
    if status.disabled_by_windows:
        logger.warning(
            "Windows StartupApproved disabled autostart (%s); respecting OS preference.",
            value_name,
        )
        return AutostartReconcileResult(
            ui_checked=False,
            ui_enabled=True,
            sync_config=True,
            config_value=False,
            disabled_by_windows=True,
            tooltip_key="control.chk_autostart_disabled_by_windows_tip",
        )

    def _resolve_desired_command() -> str:
        return expected_command or build_autostart_command(
            executable=effective_exe,
            frozen=True,
        )

    # Row 4 & Row 5: Target matches current frozen executable and exists
    if status.target_matches_current and status.target_exists:
        desired_cmd = _resolve_desired_command()
        raw_norm = os.path.normcase((status.raw_command or "").strip())
        desired_norm = os.path.normcase(desired_cmd.strip())
        if raw_norm == desired_norm:
            return AutostartReconcileResult(
                ui_checked=True,
                ui_enabled=True,
                sync_config=True,
                config_value=True,
                disabled_by_windows=False,
                tooltip_key=None,
            )

        ok, err = set_autostart_enabled(
            True,
            command=desired_cmd,
            value_name=value_name,
            frozen=True,
        )
        if ok:
            logger.info(
                "Normalized Windows autostart entry for frozen runtime (%s): %s -> %s",
                value_name,
                status.raw_command,
                desired_cmd,
            )
        else:
            logger.warning(
                "Failed to normalize Windows autostart entry (%s): %s",
                value_name,
                err,
            )
        return AutostartReconcileResult(
            ui_checked=True,
            ui_enabled=True,
            sync_config=True,
            config_value=True,
            disabled_by_windows=False,
            tooltip_key=None,
        )

    # Row 6: Points to a different live non-Python .exe -> 0 Registry writes, 0 config writes (NO HIJACK)
    if status.target_exists and not status.target_is_python and not status.target_matches_current:
        logger.info(
            "Windows autostart entry (%s) points to another live executable (%s); preserving without hijacking.",
            value_name,
            status.target_path,
        )
        return AutostartReconcileResult(
            ui_checked=False,
            ui_enabled=True,
            sync_config=False,
            config_value=config_enabled,
            disabled_by_windows=False,
            tooltip_key=None,
            other_target_path=status.target_path,
        )

    # Row 7: Dead target (not target_exists) OR Python interpreter (target_is_python)
    if config_enabled:
        try:
            desired_cmd = _resolve_desired_command()
        except (ValueError, RuntimeError) as exc:
            logger.warning(
                "Failed to build replacement Windows autostart command (%s): %s",
                value_name,
                exc,
            )
            healed = False
        else:
            ok, err = set_autostart_enabled(
                True,
                command=desired_cmd,
                value_name=value_name,
                frozen=True,
            )
            if ok:
                logger.info(
                    "Repaired stale/legacy Windows autostart entry (%s): %s -> %s",
                    value_name,
                    status.raw_command,
                    desired_cmd,
                )
            else:
                logger.warning(
                    "Failed to repair stale/legacy Windows autostart entry (%s): %s",
                    value_name,
                    err,
                )
            healed = ok
    else:
        try:
            _delete_run_value(value_name)
            logger.info(
                "Purged stale/legacy Windows autostart entry (%s): %s",
                value_name,
                status.raw_command,
            )
        except OSError as exc:
            logger.warning(
                "Failed to purge stale/legacy Windows autostart entry (%s): %s",
                value_name,
                exc,
            )
        _delete_startup_approved_value(value_name)
        healed = False

    return AutostartReconcileResult(
        ui_checked=healed,
        ui_enabled=True,
        sync_config=True,
        config_value=healed,
        disabled_by_windows=False,
        tooltip_key=None,
    )


def cleanup_autostart_on_uninstall(
    value_name: str = AUTOSTART_VALUE_NAME,
    *,
    current_executable: Path | None = None,
    exists_fn: Callable[[Path], bool] | None = None,
) -> bool:
    """Remove QuickCap HKCU Run and StartupApproved entries during MSI uninstall."""
    status = get_autostart_status(
        value_name=value_name,
        exists_fn=exists_fn,
        frozen=True,
        current_executable=current_executable,
    )
    if not status.registered:
        _delete_startup_approved_value(value_name)
        return True

    if status.target_matches_current or not status.target_exists or status.target_is_python:
        try:
            _delete_run_value(value_name)
            _delete_startup_approved_value(value_name)
            logger.info("Cleaned up Windows autostart entry (%s) during uninstall.", value_name)
            return True
        except OSError as exc:
            logger.warning(
                "Failed to clean up Windows autostart entry (%s) during uninstall: %s",
                value_name,
                exc,
            )
            return False

    logger.info(
        "Skipped uninstall autostart cleanup (%s): Registry points to unrelated live executable (%s).",
        value_name,
        status.target_path,
    )
    return True
