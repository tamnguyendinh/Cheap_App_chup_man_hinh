"""Offline unit tests for Windows HKCU autostart production contract, UI wiring, uninstall cleanup, and Tray logon readiness."""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

import quickcap.app as app_pkg
from quickcap.app import (
    AUTOSTART_REG_PATH,
    AUTOSTART_VALUE_NAME,
    STARTUP_APPROVED_ENABLED_BYTES,
    STARTUP_APPROVED_RUN_PATH,
    AppConfig,
    AutostartReconcileResult,
    AutostartStatus,
    build_autostart_command,
    cleanup_autostart_on_uninstall,
    extract_autostart_executable,
    get_autostart_status,
    is_autostart_enabled,
    is_frozen_runtime,
    is_startup_approved_disabled_bytes,
    reconcile_autostart_on_startup,
    resolve_autostart_executable,
    set_autostart_enabled,
)
import quickcap.app.autostart as autostart_mod
from quickcap.i18n import get_language, set_language, tr
from quickcap.ui.control_window import ControlWindow
import quickcap.ui.tray_controller as tray_mod
from quickcap.ui.tray_controller import TrayController

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeRegKey:
    """Context-manager handle returned by _FakeWinReg.OpenKey / CreateKeyEx."""

    def __init__(self, subkey: str, access: int) -> None:
        self.subkey = subkey
        self.access = access

    def __enter__(self) -> _FakeRegKey:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _FakeWinReg:
    """In-memory winreg double guaranteeing zero access to the host HKCU Registry during pytest."""

    HKEY_CURRENT_USER = 0x80000001
    KEY_READ = 0x20019
    KEY_SET_VALUE = 0x0002
    REG_SZ = 1
    REG_EXPAND_SZ = 2
    REG_BINARY = 3

    def __init__(self) -> None:
        self.keys: dict[str, dict[str, tuple[Any, int]]] = {}
        self.set_calls: list[tuple[str, str, int, Any]] = []
        self.delete_calls: list[tuple[str, str]] = []
        self.fail_open_subkeys: dict[str, OSError] = {}
        self.fail_create_subkeys: dict[str, OSError] = {}
        self.fail_set_subkeys: dict[str, OSError] = {}
        self.fail_delete_subkeys: dict[str, OSError] = {}

    @staticmethod
    def _norm(subkey: str) -> str:
        return subkey.lower()

    def seed(self, subkey: str, value_name: str, value: Any, reg_type: int) -> None:
        self.keys.setdefault(self._norm(subkey), {})[value_name] = (value, reg_type)

    def get_entry(self, subkey: str, value_name: str) -> tuple[Any, int] | None:
        return self.keys.get(self._norm(subkey), {}).get(value_name)

    def OpenKey(self, hkey: int, subkey: str, reserved: int = 0, access: int = 0) -> _FakeRegKey:
        assert hkey == self.HKEY_CURRENT_USER
        _ = reserved
        norm = self._norm(subkey)
        if norm in self.fail_open_subkeys:
            raise self.fail_open_subkeys[norm]
        if norm not in self.keys:
            raise FileNotFoundError(subkey)
        return _FakeRegKey(norm, access)

    def CreateKeyEx(
        self, hkey: int, subkey: str, reserved: int = 0, access: int = 0
    ) -> _FakeRegKey:
        assert hkey == self.HKEY_CURRENT_USER
        _ = reserved
        norm = self._norm(subkey)
        if norm in self.fail_create_subkeys:
            raise self.fail_create_subkeys[norm]
        self.keys.setdefault(norm, {})
        return _FakeRegKey(norm, access)

    def QueryValueEx(self, key: _FakeRegKey, value_name: str) -> tuple[Any, int]:
        bucket = self.keys.get(key.subkey)
        if bucket is None or value_name not in bucket:
            raise FileNotFoundError(value_name)
        return bucket[value_name]

    def SetValueEx(
        self, key: _FakeRegKey, value_name: str, reserved: int, reg_type: int, value: Any
    ) -> None:
        _ = reserved
        if key.subkey in self.fail_set_subkeys:
            raise self.fail_set_subkeys[key.subkey]
        self.keys.setdefault(key.subkey, {})[value_name] = (value, reg_type)
        self.set_calls.append((key.subkey, value_name, reg_type, value))

    def DeleteValue(self, key: _FakeRegKey, value_name: str) -> None:
        if key.subkey in self.fail_delete_subkeys:
            raise self.fail_delete_subkeys[key.subkey]
        bucket = self.keys.get(key.subkey)
        if bucket is None or value_name not in bucket:
            raise FileNotFoundError(value_name)
        del bucket[value_name]
        self.delete_calls.append((key.subkey, value_name))


@pytest.fixture(autouse=True)
def fake_winreg(monkeypatch: pytest.MonkeyPatch) -> _FakeWinReg:
    fake = _FakeWinReg()
    monkeypatch.setattr(autostart_mod, "winreg", fake)
    return fake


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _pump_until(app: QApplication, predicate, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.005)
    app.processEvents()
    assert predicate(), "Timed out waiting for Qt timer condition"


def _load_quickcap_entry_module() -> Any:
    entry_path = REPO_ROOT / "packaging" / "windows" / "quickcap_entry.py"
    spec = importlib.util.spec_from_file_location("_quickcap_autostart_test_entry", entry_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_resolve_and_build_autostart_command_frozen_only_and_rejects_python(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Removed legacy pythonw resolver must not exist anywhere on public or module API
    assert not hasattr(autostart_mod, "resolve_default_pythonw")
    assert not hasattr(app_pkg, "resolve_default_pythonw")

    frozen_exe = (
        tmp_path
        / "Users"
        / "TAM NGUYEN"
        / "AppData"
        / "Local"
        / "Custom Dir"
        / "quickcap.exe"
    )
    frozen_exe.parent.mkdir(parents=True, exist_ok=True)
    frozen_exe.write_bytes(b"stub")

    dev_dir = tmp_path / "QuickCap Dev" / ".venv" / "Scripts"
    dev_dir.mkdir(parents=True, exist_ok=True)
    dev_python = dev_dir / "python.exe"
    dev_pythonw = dev_dir / "pythonw.exe"
    dev_python.write_bytes(b"py")
    dev_pythonw.write_bytes(b"pyw")

    # 1. Python interpreter stem classifier & path equality helper
    for py_name in (
        "python.exe",
        "PYTHON.EXE",
        "pythonw.exe",
        "python3.exe",
        "pythonw3.exe",
        "python3.13.exe",
        "pythonw3.13.exe",
    ):
        assert autostart_mod._is_python_interpreter(Path(f"C:/Tools/{py_name}")) is True
    for non_py in (None, Path("C:/Tools/quickcap.exe"), Path("C:/Tools/python_helper.exe")):
        assert autostart_mod._is_python_interpreter(non_py) is False

    assert autostart_mod._paths_equal(frozen_exe, Path(str(frozen_exe).upper())) is True
    assert autostart_mod._paths_equal(frozen_exe, None) is False
    assert autostart_mod._paths_equal(None, frozen_exe) is False

    # 2. Frozen runtime emits canonical "<resolved_exe>" --tray (never -m quickcap)
    monkeypatch.setattr(autostart_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(autostart_mod.sys, "executable", str(frozen_exe))
    assert is_frozen_runtime() is True
    assert resolve_autostart_executable() == frozen_exe.resolve()
    cmd = build_autostart_command()
    assert cmd == f'"{frozen_exe.resolve()}" --tray'
    assert "-m quickcap" not in cmd

    # Explicit frozen=False is blocked unconditionally even if a frozen exe path is supplied
    with pytest.raises(RuntimeError):
        resolve_autostart_executable(frozen=False, executable=frozen_exe)
    with pytest.raises(RuntimeError):
        build_autostart_command(frozen_exe, frozen=False)

    # 3. Non-frozen (.venv) runtime refuses default resolution/build
    monkeypatch.delattr(autostart_mod.sys, "frozen", raising=False)
    monkeypatch.setattr(autostart_mod.sys, "executable", str(dev_python))
    assert is_frozen_runtime() is False
    with pytest.raises(RuntimeError):
        resolve_autostart_executable()
    with pytest.raises(RuntimeError):
        build_autostart_command()

    # Passing an explicit non-Python executable with frozen=None is supported for tests
    assert build_autostart_command(frozen_exe) == f'"{frozen_exe.resolve()}" --tray'

    # Any Python interpreter target is rejected with ValueError
    for bad_py in (dev_python, dev_pythonw, dev_dir / "python3.13.exe", dev_dir / "pythonw3.exe"):
        with pytest.raises(ValueError):
            resolve_autostart_executable(frozen=True, executable=bad_py)
        with pytest.raises(ValueError):
            build_autostart_command(bad_py, frozen=True)


def test_extract_autostart_executable_windows_paths_and_edge_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\TAM NGUYEN\AppData\Local")

    # Quoted frozen path containing spaces and Windows backslashes
    assert extract_autostart_executable(
        r'"C:\Users\TAM NGUYEN\AppData\Local\Programs\QuickCap\quickcap.exe" --tray'
    ) == Path(r"C:\Users\TAM NGUYEN\AppData\Local\Programs\QuickCap\quickcap.exe")

    # Quoted dev path with -m quickcap --tray (backslashes MUST NOT be stripped)
    assert extract_autostart_executable(
        r'"G:\chup_man_hinh\.venv\Scripts\pythonw.exe" -m quickcap --tray'
    ) == Path(r"G:\chup_man_hinh\.venv\Scripts\pythonw.exe")

    # Unquoted legacy path with spaces ending in .exe
    assert extract_autostart_executable(
        r"C:\Users\TAM NGUYEN\AppData\Local\Programs\QuickCap\quickcap.exe --tray"
    ) == Path(r"C:\Users\TAM NGUYEN\AppData\Local\Programs\QuickCap\quickcap.exe")

    # Unquoted .exe with no arguments
    assert extract_autostart_executable(r"C:\Tools\QuickCap\quickcap.exe") == Path(
        r"C:\Tools\QuickCap\quickcap.exe"
    )

    # Environment variable expansion inside quoted and unquoted commands
    assert extract_autostart_executable(
        r'"%LOCALAPPDATA%\Programs\QuickCap\quickcap.exe" --tray'
    ) == Path(r"C:\Users\TAM NGUYEN\AppData\Local\Programs\QuickCap\quickcap.exe")

    # Unquoted non-.exe fallback token
    assert extract_autostart_executable(r"C:\Tools\quickcap_bin --tray") == Path(
        r"C:\Tools\quickcap_bin"
    )

    # Malformed / empty inputs return None
    assert extract_autostart_executable(r'"C:\unclosed\quickcap.exe --tray') is None
    assert extract_autostart_executable('"" --tray') is None
    assert extract_autostart_executable('"   " --tray') is None
    assert extract_autostart_executable("   ") is None
    assert extract_autostart_executable("") is None


@pytest.mark.parametrize(
    ("raw_bytes", "expected_disabled"),
    [
        (None, False),
        (b"", False),
        (STARTUP_APPROVED_ENABLED_BYTES, False),
        (b"\x02" + b"\x00" * 11, False),
        (b"\x06" + b"\x00" * 11, False),
        (bytearray(b"\x02" + b"\x00" * 11), False),
        (b"\x03" + b"\x00" * 11, True),
        (b"\x07" + b"\x00" * 11, True),
        (b"\x01" + b"\x00" * 11, True),
        (b"\x05" + b"\x00" * 11, True),
        (bytearray(b"\x03" + b"\x00" * 11), True),
    ],
)
def test_is_startup_approved_disabled_bytes(
    raw_bytes: bytes | bytearray | None, expected_disabled: bool
) -> None:
    assert is_startup_approved_disabled_bytes(raw_bytes) is expected_disabled


def test_get_autostart_status_ownership_python_detection_and_startup_approved(
    fake_winreg: _FakeWinReg, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 1. Absent Run key
    st_empty = get_autostart_status(frozen=False)
    assert st_empty == AutostartStatus(
        registered=False,
        raw_command=None,
        target_path=None,
        target_exists=False,
        target_is_python=False,
        target_matches_current=False,
        disabled_by_windows=False,
        effective_enabled=False,
        active_for_current_exe=False,
    )
    assert is_autostart_enabled() is False

    # 2. Dead legacy pythonw.exe path
    dead_cmd = r'"G:\chup_man_hinh\.venv\Scripts\pythonw.exe" -m quickcap --tray'
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, dead_cmd, _FakeWinReg.REG_SZ)
    st_dead = get_autostart_status(frozen=True, current_executable=tmp_path / "quickcap.exe")
    assert st_dead.registered is True
    assert st_dead.target_path == Path(r"G:\chup_man_hinh\.venv\Scripts\pythonw.exe")
    assert st_dead.target_exists is False
    assert st_dead.target_is_python is True
    assert st_dead.target_matches_current is False
    assert st_dead.disabled_by_windows is False
    assert st_dead.effective_enabled is False
    assert st_dead.active_for_current_exe is False

    # 3. Live pythonw.exe path is NEVER considered effective_enabled
    live_pyw = tmp_path / ".venv" / "Scripts" / "pythonw.exe"
    live_pyw.parent.mkdir(parents=True, exist_ok=True)
    live_pyw.write_bytes(b"pyw")
    fake_winreg.seed(
        AUTOSTART_REG_PATH,
        AUTOSTART_VALUE_NAME,
        f'"{live_pyw}" -m quickcap --tray',
        _FakeWinReg.REG_SZ,
    )
    st_py = get_autostart_status(frozen=True, current_executable=live_pyw)
    assert st_py.registered is True
    assert st_py.target_exists is True
    assert st_py.target_is_python is True
    assert st_py.target_matches_current is False
    assert st_py.effective_enabled is False
    assert st_py.active_for_current_exe is False
    assert is_autostart_enabled() is False

    # 4. Live target via REG_EXPAND_SZ matching current_executable
    live_root = tmp_path / "TAM NGUYEN"
    live_exe = live_root / "CustomApps" / "QuickCap" / "quickcap.exe"
    live_exe.parent.mkdir(parents=True, exist_ok=True)
    live_exe.write_bytes(b"exe")
    other_exe = tmp_path / "Staging" / "quickcap.exe"
    other_exe.parent.mkdir(parents=True, exist_ok=True)
    other_exe.write_bytes(b"other")

    monkeypatch.setenv("LOCALAPPDATA", str(live_root))
    fake_winreg.seed(
        AUTOSTART_REG_PATH,
        AUTOSTART_VALUE_NAME,
        r'"%LOCALAPPDATA%\CustomApps\QuickCap\quickcap.exe" --tray',
        _FakeWinReg.REG_EXPAND_SZ,
    )

    st_match = get_autostart_status(frozen=True, current_executable=Path(str(live_exe).upper()))
    assert st_match.registered is True
    assert st_match.target_path == live_exe
    assert st_match.target_exists is True
    assert st_match.target_is_python is False
    assert st_match.target_matches_current is True
    assert st_match.disabled_by_windows is False
    assert st_match.effective_enabled is True
    assert st_match.active_for_current_exe is True
    assert is_autostart_enabled() is True

    # Different frozen executable sees effective_enabled=True but target_matches_current=False
    st_other = get_autostart_status(frozen=True, current_executable=other_exe)
    assert st_other.target_matches_current is False
    assert st_other.effective_enabled is True
    assert st_other.active_for_current_exe is False

    # Dev runtime (frozen=False) sees effective_enabled=True, target_matches_current=False
    st_dev = get_autostart_status(frozen=False, current_executable=live_exe)
    assert st_dev.target_matches_current is False
    assert st_dev.effective_enabled is True
    assert st_dev.active_for_current_exe is False

    # 5. Task Manager disabled via StartupApproved\Run (0x03...) -> effective_enabled False
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        b"\x03" + b"\x00" * 11,
        _FakeWinReg.REG_BINARY,
    )
    st_blocked = get_autostart_status(frozen=True, current_executable=live_exe)
    assert st_blocked.registered is True
    assert st_blocked.target_exists is True
    assert st_blocked.target_matches_current is True
    assert st_blocked.disabled_by_windows is True
    assert st_blocked.effective_enabled is False
    assert st_blocked.active_for_current_exe is False
    assert is_autostart_enabled() is False

    # 6. Task Manager enabled via StartupApproved\Run (0x02...) -> active_for_current_exe True
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        STARTUP_APPROVED_ENABLED_BYTES,
        _FakeWinReg.REG_BINARY,
    )
    st_reapproved = get_autostart_status(frozen=True, current_executable=live_exe)
    assert st_reapproved.active_for_current_exe is True
    assert is_autostart_enabled() is True


def test_set_autostart_enabled_frozen_writes_dev_fail_closed_and_command_validation(
    fake_winreg: _FakeWinReg, tmp_path: Path
) -> None:
    exe = tmp_path / "TAM NGUYEN" / "quickcap.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"exe")
    cmd = build_autostart_command(exe, frozen=True)

    # 1. Dev runtime (.venv / frozen=False) fails closed on BOTH enable and disable with 0 writes
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, cmd, _FakeWinReg.REG_SZ)
    fake_winreg.set_calls.clear()
    fake_winreg.delete_calls.clear()

    ok_dev_on, err_dev_on = set_autostart_enabled(True, command=cmd, frozen=False)
    assert ok_dev_on is False
    assert err_dev_on == tr("autostart.err_dev_mode")

    ok_dev_off, err_dev_off = set_autostart_enabled(False, frozen=False)
    assert ok_dev_off is False
    assert err_dev_off == tr("autostart.err_dev_mode")

    assert fake_winreg.set_calls == []
    assert fake_winreg.delete_calls == []
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) == (
        cmd,
        _FakeWinReg.REG_SZ,
    )

    # 2. Frozen runtime rejects invalid or Python-targeting explicit commands with 0 writes
    fake_winreg.keys.clear()
    for bad_cmd in (
        "",
        "   ",
        r'"C:\unclosed\quickcap.exe --tray',
        r'"G:\quickcap\.venv\Scripts\python.exe" -m quickcap --tray',
        r'"G:\quickcap\.venv\Scripts\pythonw.exe" -m quickcap --tray',
        r'"C:\Python313\python3.13.exe" -m quickcap --tray',
    ):
        ok_bad, err_bad = set_autostart_enabled(True, command=bad_cmd, frozen=True)
        assert ok_bad is False
        assert "Invalid autostart command target" in err_bad
    assert fake_winreg.set_calls == []

    # ValueError from Python executable argument is caught cleanly
    ok_py_exe, err_py_exe = set_autostart_enabled(
        True,
        frozen=True,
        executable=tmp_path / "pythonw.exe",
    )
    assert ok_py_exe is False
    assert "Python interpreter" in err_py_exe
    assert fake_winreg.set_calls == []

    # 3. Frozen enable writes Run value and resets disabled StartupApproved back to 0x02...
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        b"\x03" + b"\x00" * 11,
        _FakeWinReg.REG_BINARY,
    )
    ok, err = set_autostart_enabled(True, frozen=True, executable=exe)
    assert (ok, err) == (True, "")
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) == (
        cmd,
        _FakeWinReg.REG_SZ,
    )
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) == (
        STARTUP_APPROVED_ENABLED_BYTES,
        _FakeWinReg.REG_BINARY,
    )
    assert is_autostart_enabled() is True

    # 4. Frozen disable removes BOTH Run and StartupApproved\Run entries
    ok_off, err_off = set_autostart_enabled(False, frozen=True)
    assert (ok_off, err_off) == (True, "")
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) is None
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) is None
    assert is_autostart_enabled() is False

    # Disabling again when keys are missing is idempotent
    assert set_autostart_enabled(False, frozen=True) == (True, "")

    # 5. OSError during Run key creation returns (False, message)
    fake_winreg.fail_create_subkeys[AUTOSTART_REG_PATH.lower()] = OSError("access denied")
    ok_fail, err_fail = set_autostart_enabled(True, command=cmd, frozen=True)
    assert ok_fail is False
    assert "access denied" in err_fail


def test_reconcile_autostart_on_startup_covers_all_seven_decision_rows(
    fake_winreg: _FakeWinReg, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    installed_exe = tmp_path / "TAM NGUYEN" / "InstallA" / "quickcap.exe"
    installed_exe.parent.mkdir(parents=True, exist_ok=True)
    installed_exe.write_bytes(b"installed")

    staging_exe = tmp_path / "Repo" / "dist" / "bin" / "quickcap.exe"
    staging_exe.parent.mkdir(parents=True, exist_ok=True)
    staging_exe.write_bytes(b"staging")

    dev_pyw = tmp_path / "quickcap_repo" / ".venv" / "Scripts" / "pythonw.exe"
    dev_pyw.parent.mkdir(parents=True, exist_ok=True)
    dev_pyw.write_bytes(b"pyw")

    desired_installed_cmd = f'"{installed_exe.resolve()}" --tray'
    live_dev_cmd = f'"{dev_pyw.resolve()}" -m quickcap --tray'
    dead_cmd = r'"G:\chup_man_hinh\.venv\Scripts\pythonw.exe" -m quickcap --tray'

    # --- Row 1: frozen=False (.venv) -> 0 Registry writes, sync_config=False, UI disabled + dev tooltip ---
    fake_winreg.seed(
        AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, desired_installed_cmd, _FakeWinReg.REG_SZ
    )
    fake_winreg.set_calls.clear()
    fake_winreg.delete_calls.clear()
    res_r1 = reconcile_autostart_on_startup(config_enabled=True, frozen=False)
    assert res_r1 == AutostartReconcileResult(
        ui_checked=True,
        ui_enabled=False,
        sync_config=False,
        config_value=True,
        disabled_by_windows=False,
        tooltip_key="control.chk_autostart_dev_mode_tip",
        other_target_path=None,
    )
    assert fake_winreg.set_calls == []
    assert fake_winreg.delete_calls == []
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) == (
        desired_installed_cmd,
        _FakeWinReg.REG_SZ,
    )

    # Row 1 with Run absent & config_enabled=False preserves config_value=False
    fake_winreg.keys.clear()
    res_r1_empty = reconcile_autostart_on_startup(config_enabled=False, frozen=False)
    assert res_r1_empty == AutostartReconcileResult(
        ui_checked=False,
        ui_enabled=False,
        sync_config=False,
        config_value=False,
        disabled_by_windows=False,
        tooltip_key="control.chk_autostart_dev_mode_tip",
    )

    # --- Row 2: Run absent -> 0 writes, evaluated BEFORE disabled_by_windows (orphan StartupApproved ignored) ---
    fake_winreg.keys.clear()
    disabled_bytes = b"\x03" + b"\x00" * 11
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME, disabled_bytes, _FakeWinReg.REG_BINARY
    )
    fake_winreg.set_calls.clear()
    fake_winreg.delete_calls.clear()
    res_r2 = reconcile_autostart_on_startup(
        config_enabled=True,
        frozen=True,
        current_executable=installed_exe,
    )
    assert res_r2 == AutostartReconcileResult(
        ui_checked=False,
        ui_enabled=True,
        sync_config=True,
        config_value=False,
        disabled_by_windows=False,
        tooltip_key=None,
    )
    assert fake_winreg.set_calls == []
    assert fake_winreg.delete_calls == []
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) is None

    # --- Row 3: Registered + StartupApproved disabled -> 0 writes, WARNING, disabled tooltip ---
    fake_winreg.keys.clear()
    fake_winreg.seed(
        AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, desired_installed_cmd, _FakeWinReg.REG_SZ
    )
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME, disabled_bytes, _FakeWinReg.REG_BINARY
    )
    fake_winreg.set_calls.clear()
    fake_winreg.delete_calls.clear()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=autostart_mod.logger.name):
        res_r3 = reconcile_autostart_on_startup(
            config_enabled=True,
            frozen=True,
            current_executable=installed_exe,
        )
    assert res_r3 == AutostartReconcileResult(
        ui_checked=False,
        ui_enabled=True,
        sync_config=True,
        config_value=False,
        disabled_by_windows=True,
        tooltip_key="control.chk_autostart_disabled_by_windows_tip",
    )
    assert fake_winreg.set_calls == []
    assert fake_winreg.delete_calls == []
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) == (
        disabled_bytes,
        _FakeWinReg.REG_BINARY,
    )
    assert any("StartupApproved" in rec.message for rec in caplog.records)

    # --- Row 4: Same frozen exe + canonical match (case-insensitive) -> 0 writes ---
    fake_winreg.keys.clear()
    fake_winreg.seed(
        AUTOSTART_REG_PATH,
        AUTOSTART_VALUE_NAME,
        desired_installed_cmd.upper(),
        _FakeWinReg.REG_SZ,
    )
    fake_winreg.set_calls.clear()
    res_r4 = reconcile_autostart_on_startup(
        config_enabled=False,
        frozen=True,
        expected_command=desired_installed_cmd,
    )
    assert res_r4 == AutostartReconcileResult(
        ui_checked=True,
        ui_enabled=True,
        sync_config=True,
        config_value=True,
        disabled_by_windows=False,
        tooltip_key=None,
    )
    assert fake_winreg.set_calls == []

    # --- Row 5: Same frozen exe + legacy syntax ("-m quickcap --tray") -> normalize in place ---
    legacy_frozen_cmd = f'"{installed_exe.resolve()}" -m quickcap --tray'
    fake_winreg.keys.clear()
    fake_winreg.seed(
        AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, legacy_frozen_cmd, _FakeWinReg.REG_SZ
    )
    fake_winreg.set_calls.clear()
    res_r5 = reconcile_autostart_on_startup(
        config_enabled=True,
        frozen=True,
        current_executable=installed_exe,
    )
    assert res_r5 == AutostartReconcileResult(
        ui_checked=True,
        ui_enabled=True,
        sync_config=True,
        config_value=True,
        disabled_by_windows=False,
        tooltip_key=None,
    )
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) == (
        desired_installed_cmd,
        _FakeWinReg.REG_SZ,
    )
    assert len(fake_winreg.set_calls) == 1

    # Row 5 error resilience: write failure still logs WARNING and keeps ui_checked=True
    fake_winreg.keys.clear()
    fake_winreg.seed(
        AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, legacy_frozen_cmd, _FakeWinReg.REG_SZ
    )
    fake_winreg.fail_set_subkeys[AUTOSTART_REG_PATH.lower()] = OSError("normalize blocked")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=autostart_mod.logger.name):
        res_r5_err = reconcile_autostart_on_startup(
            config_enabled=True,
            frozen=True,
            current_executable=installed_exe,
        )
    assert res_r5_err.ui_checked is True
    assert res_r5_err.sync_config is True
    assert res_r5_err.config_value is True
    assert any("Failed to normalize" in rec.message for rec in caplog.records)
    fake_winreg.fail_set_subkeys.clear()

    # --- Row 6: DIFFERENT live non-Python .exe -> ZERO HIJACK (0 Registry writes, sync_config=False) ---
    fake_winreg.keys.clear()
    fake_winreg.seed(
        AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, desired_installed_cmd, _FakeWinReg.REG_SZ
    )
    fake_winreg.set_calls.clear()
    fake_winreg.delete_calls.clear()
    res_r6 = reconcile_autostart_on_startup(
        config_enabled=True,
        frozen=True,
        current_executable=staging_exe,
    )
    assert res_r6 == AutostartReconcileResult(
        ui_checked=False,
        ui_enabled=True,
        sync_config=False,
        config_value=True,
        disabled_by_windows=False,
        tooltip_key=None,
        other_target_path=installed_exe.resolve(),
    )
    assert fake_winreg.set_calls == []
    assert fake_winreg.delete_calls == []
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) == (
        desired_installed_cmd,
        _FakeWinReg.REG_SZ,
    )

    # --- Row 7a: Dead path + config_enabled=True -> self-heal to current frozen exe ---
    fake_winreg.keys.clear()
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, dead_cmd, _FakeWinReg.REG_SZ)
    fake_winreg.set_calls.clear()
    res_r7a = reconcile_autostart_on_startup(
        config_enabled=True,
        frozen=True,
        current_executable=installed_exe,
    )
    assert res_r7a == AutostartReconcileResult(
        ui_checked=True,
        ui_enabled=True,
        sync_config=True,
        config_value=True,
        disabled_by_windows=False,
        tooltip_key=None,
    )
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) == (
        desired_installed_cmd,
        _FakeWinReg.REG_SZ,
    )
    assert len(fake_winreg.set_calls) == 1

    # --- Row 7a (Python): Live pythonw.exe + config_enabled=True -> self-heal to current frozen exe ---
    fake_winreg.keys.clear()
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, live_dev_cmd, _FakeWinReg.REG_SZ)
    fake_winreg.set_calls.clear()
    res_r7a_py = reconcile_autostart_on_startup(
        config_enabled=True,
        frozen=True,
        current_executable=installed_exe,
    )
    assert res_r7a_py == AutostartReconcileResult(
        ui_checked=True,
        ui_enabled=True,
        sync_config=True,
        config_value=True,
        disabled_by_windows=False,
        tooltip_key=None,
    )
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) == (
        desired_installed_cmd,
        _FakeWinReg.REG_SZ,
    )

    # --- Row 7a error path: Dead path + config_enabled=True + OSError -> healed=False ---
    fake_winreg.keys.clear()
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, dead_cmd, _FakeWinReg.REG_SZ)
    fake_winreg.fail_set_subkeys[AUTOSTART_REG_PATH.lower()] = OSError("write blocked")
    res_r7a_err = reconcile_autostart_on_startup(
        config_enabled=True,
        frozen=True,
        current_executable=installed_exe,
    )
    assert res_r7a_err == AutostartReconcileResult(
        ui_checked=False,
        ui_enabled=True,
        sync_config=True,
        config_value=False,
        disabled_by_windows=False,
        tooltip_key=None,
    )
    fake_winreg.fail_set_subkeys.clear()

    # --- Row 7b: Dead path + config_enabled=False -> purge BOTH Run and StartupApproved ---
    fake_winreg.keys.clear()
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, dead_cmd, _FakeWinReg.REG_SZ)
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        STARTUP_APPROVED_ENABLED_BYTES,
        _FakeWinReg.REG_BINARY,
    )
    fake_winreg.set_calls.clear()
    fake_winreg.delete_calls.clear()
    res_r7b = reconcile_autostart_on_startup(
        config_enabled=False,
        frozen=True,
        current_executable=installed_exe,
    )
    assert res_r7b == AutostartReconcileResult(
        ui_checked=False,
        ui_enabled=True,
        sync_config=True,
        config_value=False,
        disabled_by_windows=False,
        tooltip_key=None,
    )
    assert fake_winreg.set_calls == []
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) is None
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) is None

    # --- Row 7b (Python): Live pythonw.exe + config_enabled=False -> purge BOTH Run and StartupApproved ---
    fake_winreg.keys.clear()
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, live_dev_cmd, _FakeWinReg.REG_SZ)
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        STARTUP_APPROVED_ENABLED_BYTES,
        _FakeWinReg.REG_BINARY,
    )
    res_r7b_py = reconcile_autostart_on_startup(
        config_enabled=False,
        frozen=True,
        current_executable=installed_exe,
    )
    assert res_r7b_py.ui_checked is False
    assert res_r7b_py.sync_config is True
    assert res_r7b_py.config_value is False
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) is None
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) is None


def test_cleanup_autostart_on_uninstall_and_quickcap_entry_cli_zero_qt(
    fake_winreg: _FakeWinReg, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    installed_exe = tmp_path / "Install" / "quickcap.exe"
    installed_exe.parent.mkdir(parents=True, exist_ok=True)
    installed_exe.write_bytes(b"installed")

    other_exe = tmp_path / "Portable" / "quickcap.exe"
    other_exe.parent.mkdir(parents=True, exist_ok=True)
    other_exe.write_bytes(b"portable")

    dev_pyw = tmp_path / ".venv" / "Scripts" / "pythonw.exe"
    dev_pyw.parent.mkdir(parents=True, exist_ok=True)
    dev_pyw.write_bytes(b"pyw")

    installed_cmd = f'"{installed_exe.resolve()}" --tray'
    other_cmd = f'"{other_exe.resolve()}" --tray'

    # 1. Matching current executable -> deletes BOTH Run and StartupApproved
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, installed_cmd, _FakeWinReg.REG_SZ)
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        b"\x03" + b"\x00" * 11,
        _FakeWinReg.REG_BINARY,
    )
    assert cleanup_autostart_on_uninstall(current_executable=installed_exe) is True
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) is None
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) is None

    # 2. Absent Run with orphan StartupApproved -> removes orphan StartupApproved
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        b"\x03" + b"\x00" * 11,
        _FakeWinReg.REG_BINARY,
    )
    assert cleanup_autostart_on_uninstall(current_executable=installed_exe) is True
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) is None

    # 3. Dead target -> deletes BOTH
    fake_winreg.seed(
        AUTOSTART_REG_PATH,
        AUTOSTART_VALUE_NAME,
        r'"C:\Deleted\quickcap.exe" --tray',
        _FakeWinReg.REG_SZ,
    )
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        STARTUP_APPROVED_ENABLED_BYTES,
        _FakeWinReg.REG_BINARY,
    )
    assert cleanup_autostart_on_uninstall(current_executable=installed_exe) is True
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) is None
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) is None

    # 4. Live pythonw.exe target -> deletes BOTH
    fake_winreg.seed(
        AUTOSTART_REG_PATH,
        AUTOSTART_VALUE_NAME,
        f'"{dev_pyw}" -m quickcap --tray',
        _FakeWinReg.REG_SZ,
    )
    assert cleanup_autostart_on_uninstall(current_executable=installed_exe) is True
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) is None

    # 5. Unrelated live non-Python executable -> leaves untouched and returns True
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, other_cmd, _FakeWinReg.REG_SZ)
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        STARTUP_APPROVED_ENABLED_BYTES,
        _FakeWinReg.REG_BINARY,
    )
    assert cleanup_autostart_on_uninstall(current_executable=installed_exe) is True
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) == (
        other_cmd,
        _FakeWinReg.REG_SZ,
    )
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) == (
        STARTUP_APPROVED_ENABLED_BYTES,
        _FakeWinReg.REG_BINARY,
    )

    # 6. OSError during Run deletion -> returns False without raising
    fake_winreg.keys.clear()
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, installed_cmd, _FakeWinReg.REG_SZ)
    fake_winreg.fail_delete_subkeys[AUTOSTART_REG_PATH.lower()] = OSError("delete denied")
    assert cleanup_autostart_on_uninstall(current_executable=installed_exe) is False
    fake_winreg.fail_delete_subkeys.clear()

    # 7. quickcap_entry.main(["--cleanup-autostart"]) removes matching entries and returns 0
    quickcap_entry = _load_quickcap_entry_module()
    fake_winreg.keys.clear()
    fake_winreg.seed(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME, installed_cmd, _FakeWinReg.REG_SZ)
    fake_winreg.seed(
        STARTUP_APPROVED_RUN_PATH,
        AUTOSTART_VALUE_NAME,
        b"\x03" + b"\x00" * 11,
        _FakeWinReg.REG_BINARY,
    )
    with monkeypatch.context() as mp:
        mp.setattr(autostart_mod.sys, "executable", str(installed_exe))
        assert quickcap_entry.main(["--cleanup-autostart"]) == 0
    assert fake_winreg.get_entry(AUTOSTART_REG_PATH, AUTOSTART_VALUE_NAME) is None
    assert fake_winreg.get_entry(STARTUP_APPROVED_RUN_PATH, AUTOSTART_VALUE_NAME) is None

    # 8. Fresh-process isolation check: --cleanup-autostart NEVER imports PySide6 or bootstrap (0 host HKCU access)
    probe_script = (
        "import importlib.util, sys, types; "
        "fake = types.ModuleType('winreg'); "
        "fake.HKEY_CURRENT_USER = 0x80000001; fake.KEY_READ = 1; fake.KEY_SET_VALUE = 2; "
        "fake.REG_SZ = 1; fake.REG_EXPAND_SZ = 2; fake.REG_BINARY = 3; "
        "fake.OpenKey = lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError('fake')); "
        "sys.modules['winreg'] = fake; "
        f"spec = importlib.util.spec_from_file_location('qc_entry', {str(REPO_ROOT / 'packaging' / 'windows' / 'quickcap_entry.py')!r}); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        "rc = mod.main(['--cleanup-autostart']); "
        "assert rc == 0, f'unexpected rc={rc}'; "
        "assert 'PySide6' not in sys.modules, 'PySide6 was imported during --cleanup-autostart'; "
        "assert 'quickcap.app.bootstrap' not in sys.modules, 'bootstrap was imported during --cleanup-autostart'; "
        "assert 'quickcap.app.config_store' not in sys.modules, 'config_store was imported during --cleanup-autostart'; "
        "assert 'quickcap.app.single_instance' not in sys.modules, 'single_instance was imported during --cleanup-autostart'; "
        "print('ZERO_QT_CLEANUP_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_script],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(REPO_ROOT),
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r} stdout={proc.stdout!r}"
    assert "ZERO_QT_CLEANUP_OK" in proc.stdout


def test_control_window_autostart_state_and_live_i18n_retranslation() -> None:
    _ensure_qapp()
    prev_lang = get_language()
    cw: ControlWindow | None = None
    try:
        set_language("vi")
        cw = ControlWindow(AppConfig(language="vi", start_with_windows=False))
        emitted: list[bool] = []
        cw.autostart_toggled.connect(emitted.append)

        # Default initial state: enabled, empty tooltip, VI label
        assert cw.chk_autostart.isEnabled() is True
        assert cw.chk_autostart.isChecked() is False
        assert cw.chk_autostart.toolTip() == ""
        assert cw.chk_autostart.text() == tr("control.chk_autostart")

        # Dev-mode disabled state (does NOT emit autostart_toggled)
        cw.set_autostart_state(
            checked=True,
            enabled=False,
            tooltip_key="control.chk_autostart_dev_mode_tip",
        )
        assert emitted == []
        assert cw.chk_autostart.isChecked() is True
        assert cw.chk_autostart.isEnabled() is False
        assert cw.chk_autostart.toolTip() == tr("control.chk_autostart_dev_mode_tip")

        # Live switch VI -> EN retranslates both checkbox text and dev-mode tooltip while preserving disabled state
        set_language("en")
        cw.retranslate_ui()
        assert cw.chk_autostart.isChecked() is True
        assert cw.chk_autostart.isEnabled() is False
        assert cw.chk_autostart.text() == tr("control.chk_autostart")
        assert cw.chk_autostart.toolTip() == tr("control.chk_autostart_dev_mode_tip")
        assert ".venv" in cw.chk_autostart.toolTip()

        # Windows StartupApproved disabled state + live switch EN -> VI
        cw.set_autostart_state(
            checked=False,
            enabled=True,
            tooltip_key="control.chk_autostart_disabled_by_windows_tip",
        )
        assert emitted == []
        assert cw.chk_autostart.isChecked() is False
        assert cw.chk_autostart.isEnabled() is True
        assert cw.chk_autostart.toolTip() == tr("control.chk_autostart_disabled_by_windows_tip")

        set_language("vi")
        cw.retranslate_ui()
        assert cw.chk_autostart.toolTip() == tr("control.chk_autostart_disabled_by_windows_tip")
        assert "Task Manager" in cw.chk_autostart.toolTip()

        # Clearing tooltip after explicit user re-enable
        cw.set_autostart_state(checked=True, enabled=True, tooltip_key=None)
        assert emitted == []
        assert cw.chk_autostart.isChecked() is True
        assert cw.chk_autostart.isEnabled() is True
        assert cw.chk_autostart.toolTip() == ""
    finally:
        if cw is not None:
            cw.allow_quit()
            cw.close()
        set_language(prev_lang)


def test_tray_controller_shell_tray_wnd_probe_and_retry_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _ensure_qapp()

    # 1. _is_windows_tray_available skips Win32 FindWindowW on headless offscreen platform
    shell_calls: list[int] = []

    def _fail_if_called() -> bool:
        shell_calls.append(1)
        return False

    with monkeypatch.context() as mp:
        mp.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
        mp.setattr(tray_mod, "_has_windows_shell_tray_window", _fail_if_called)
        assert TrayController._is_headless_platform() is True
        assert tray_mod._is_windows_tray_available() is True
        assert shell_calls == []

        # When Qt reports tray unavailable -> False immediately
        mp.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
        assert tray_mod._is_windows_tray_available() is False

    # 2. On real Windows GUI platform (_is_headless_platform() == False), probes FindWindowW("Shell_TrayWnd", None)
    hwnd_values = iter([0, 0, 0x1234])
    find_window_args: list[tuple[str | None, str | None]] = []

    class _FakeFindWindowW:
        argtypes: Any = None
        restype: Any = None

        def __call__(self, cls_name: str | None, win_name: str | None) -> int:
            find_window_args.append((cls_name, win_name))
            return next(hwnd_values, 0x1234)

    class _FakeUser32:
        def __init__(self) -> None:
            self.FindWindowW: Any = _FakeFindWindowW()

    fake_user32 = _FakeUser32()
    with monkeypatch.context() as mp:
        mp.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
        mp.setattr(TrayController, "_is_headless_platform", staticmethod(lambda: False))
        mp.setattr(tray_mod.sys, "platform", "win32")
        mp.setattr(tray_mod.ctypes, "WinDLL", lambda name, use_last_error=True: fake_user32)

        assert tray_mod._has_windows_shell_tray_window() is False
        assert tray_mod._is_windows_tray_available() is False
        assert tray_mod._is_windows_tray_available() is True
        assert find_window_args == [
            ("Shell_TrayWnd", None),
            ("Shell_TrayWnd", None),
            ("Shell_TrayWnd", None),
        ]

        # TrayController with default probe retries until Shell_TrayWnd becomes non-zero
        hwnd_retry = iter([0, 0, 0x5678])
        retry_find_calls: list[tuple[str | None, str | None]] = []

        def _retry_find(cls_name: str | None, win_name: str | None) -> int:
            retry_find_calls.append((cls_name, win_name))
            return next(hwnd_retry, 0x5678)

        fake_user32.FindWindowW = type(
            "_RetryFindWindowW",
            (),
            {"argtypes": None, "restype": None, "__call__": staticmethod(_retry_find)},
        )()
        tray_shell = TrayController(
            "Ctrl+Shift+A",
            tray_retry_interval_ms=15,
            tray_max_retries=5,
        )
        try:
            tray_shell.show()
            assert tray_shell._tray_retry_timer.isActive() is True
            _pump_until(
                app,
                lambda: tray_shell._tray.isVisible() and not tray_shell._tray_retry_timer.isActive(),
            )
            assert len(retry_find_calls) == 3
            assert tray_shell._retry_count == 0
        finally:
            tray_shell.hide()

    # 3. Default offscreen platform without injected probe does NOT schedule dangling retry timers
    default_tray = TrayController("Ctrl+Shift+A")
    try:
        actions = default_tray._menu.actions()
        assert len(actions) == 5
        assert sum(1 for a in actions if a.isSeparator()) == 1
        default_tray.show()
        assert default_tray._tray_retry_timer.isActive() is False
    finally:
        default_tray.hide()

    # 4. Delayed injected readiness: False -> False -> True succeeds and stops timer
    readiness = iter([False, False, True])
    probe_calls: list[int] = []

    def _delayed_ready() -> bool:
        probe_calls.append(1)
        return next(readiness, True)

    tray_retry = TrayController(
        "Ctrl+Shift+A",
        tray_available_fn=_delayed_ready,
        tray_retry_interval_ms=15,
        tray_max_retries=5,
    )
    try:
        tray_retry.show()
        assert tray_retry._tray_retry_timer.isActive() is True
        _pump_until(
            app,
            lambda: tray_retry._tray.isVisible() and not tray_retry._tray_retry_timer.isActive(),
        )
        assert len(probe_calls) == 3
        assert tray_retry._retry_count == 0
    finally:
        tray_retry.hide()

    # 5. Exhausted retries stop cleanly at tray_max_retries
    exhaust_calls: list[int] = []
    tray_exhaust = TrayController(
        "Ctrl+Shift+A",
        tray_available_fn=lambda: (exhaust_calls.append(1) or False),
        tray_retry_interval_ms=15,
        tray_max_retries=2,
    )
    try:
        tray_exhaust.show()
        _pump_until(
            app,
            lambda: len(exhaust_calls) == 3 and not tray_exhaust._tray_retry_timer.isActive(),
        )
        assert tray_exhaust._tray.isVisible() is False
    finally:
        tray_exhaust.hide()

    # 6. Calling hide() during pending retries stops timer and resets retry counter
    cancel_calls: list[int] = []
    tray_cancel = TrayController(
        "Ctrl+Shift+A",
        tray_available_fn=lambda: (cancel_calls.append(1) or False),
        tray_retry_interval_ms=200,
        tray_max_retries=10,
    )
    tray_cancel.show()
    assert tray_cancel._tray_retry_timer.isActive() is True
    assert tray_cancel._retry_count == 1
    tray_cancel.hide()
    assert tray_cancel._tray_retry_timer.isActive() is False
    assert tray_cancel._retry_count == 0
    assert len(cancel_calls) == 1
