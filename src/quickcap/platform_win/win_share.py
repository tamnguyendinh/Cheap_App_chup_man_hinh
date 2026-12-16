"""Windows Native Share Sheet (WinRT COM interop) with reliable Explorer /select fallback."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
from pathlib import Path
import subprocess

logger = logging.getLogger(__name__)

_RO_INIT_SINGLETHREADED = 0
_COINIT_APARTMENTTHREADED = 0x2
_S_OK = 0
_S_FALSE = 1
_RPC_E_CHANGED_MODE = 0x80010106
_DATATRANSFER_MANAGER_CLASS = "Windows.ApplicationModel.DataTransfer.DataTransferManager"


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


# IID_IDataTransferManagerInterop = {3A3DCD6C-3EAB-43DC-BCDE-45671CE800C8}
_IID_IDATA_TRANSFER_MANAGER_INTEROP = _GUID(
    0x3A3DCD6C,
    0x3EAB,
    0x43DC,
    (ctypes.c_ubyte * 8)(0xBC, 0xDE, 0x45, 0x67, 0x1C, 0xE8, 0x00, 0xC8),
)


def _is_window_visible(hwnd: int) -> bool:
    if hwnd <= 0:
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    return bool(user32.IsWindowVisible(wintypes.HWND(hwnd)))


def _release_com_interface(ptr_val: int) -> None:
    if not ptr_val:
        return
    try:
        vtable_ptr = ctypes.cast(ptr_val, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        release_fn = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable_ptr[2])
        release_fn(ptr_val)
    except Exception:
        pass


def _probe_winrt_datatransfer_interop() -> tuple[bool, str]:
    """Verify WinRT combase RoGetActivationFactory availability for IDataTransferManagerInterop."""
    try:
        combase = ctypes.WinDLL("combase.dll")
    except OSError:
        return False, "COMBASE_UNAVAILABLE"

    combase.RoInitialize.argtypes = [ctypes.c_int]
    combase.RoInitialize.restype = ctypes.c_long
    combase.RoUninitialize.argtypes = []
    combase.RoUninitialize.restype = None
    combase.WindowsCreateString.argtypes = [
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    combase.WindowsCreateString.restype = ctypes.c_long
    combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
    combase.WindowsDeleteString.restype = ctypes.c_long
    combase.RoGetActivationFactory.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    combase.RoGetActivationFactory.restype = ctypes.c_long

    hr_init = combase.RoInitialize(_RO_INIT_SINGLETHREADED)
    did_init = hr_init in (0, 1)
    if not did_init and (hr_init & 0xFFFFFFFF) != _RPC_E_CHANGED_MODE:
        return False, f"RO_INIT_FAILED_{hr_init & 0xFFFFFFFF:#x}"

    hstring = ctypes.c_void_p()
    factory = ctypes.c_void_p()
    try:
        hr_str = combase.WindowsCreateString(
            _DATATRANSFER_MANAGER_CLASS,
            len(_DATATRANSFER_MANAGER_CLASS),
            ctypes.byref(hstring),
        )
        if hr_str < 0:
            return False, f"HSTRING_FAILED_{hr_str & 0xFFFFFFFF:#x}"

        hr_fac = combase.RoGetActivationFactory(
            hstring,
            ctypes.byref(_IID_IDATA_TRANSFER_MANAGER_INTEROP),
            ctypes.byref(factory),
        )
        if hr_fac < 0 or not factory.value:
            return False, f"WINRT_FACTORY_UNAVAILABLE_{hr_fac & 0xFFFFFFFF:#x}"

        # Factory is available; cleanly report that pure-ctypes StorageFile DataRequested
        # delegate is not attached without external WinRT projection packages so ExportService
        # routes cleanly to Clipboard + Explorer /select fallback without showing an empty sheet.
        return False, "WINRT_SHARE_DELEGATE_FALLBACK"
    finally:
        if factory.value:
            _release_com_interface(factory.value)
        if hstring.value:
            combase.WindowsDeleteString(hstring)
        if did_init:
            combase.RoUninitialize()


def invoke_windows_share_sheet(
    hwnd: int,
    image_path: Path,
    title: str = "QuickCap Screenshot",
) -> tuple[bool, str]:
    """Attempt WinRT DataTransferManager share sheet; returns (False, reason) cleanly for fallback."""
    _ = title
    if not image_path.exists():
        return False, "IMAGE_FILE_MISSING"

    if not _is_window_visible(hwnd):
        logger.info("Skipping WinRT Share Sheet because owner HWND %#x is hidden.", hwnd)
        return False, "OWNER_WINDOW_HIDDEN"

    ok, reason = _probe_winrt_datatransfer_interop()
    if not ok:
        logger.info("WinRT Share Sheet unavailable (%s); caller will use Explorer fallback.", reason)
    return ok, reason


def build_explorer_select_command(file_path: Path) -> str:
    """Build raw explorer.exe /select command with quotes strictly around the file path."""
    resolved = str(Path(file_path).resolve())
    return f'explorer.exe /select,"{resolved}"'


def _reveal_via_shell_api(resolved: str) -> bool:
    """Open Explorer and select the exact item via Win32 Shell COM (immune to spaces/Unicode)."""
    try:
        ole32 = ctypes.WinDLL("ole32")
        shell32 = ctypes.WinDLL("shell32")
    except OSError as exc:
        logger.debug("Shell COM DLL unavailable for Explorer reveal: %s", exc)
        return False

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None

    shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.ILFree.restype = None

    hr_co = int(ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED))
    should_uninit = hr_co in (_S_OK, _S_FALSE)
    if not should_uninit and (hr_co & 0xFFFFFFFF) != _RPC_E_CHANGED_MODE:
        logger.warning("CoInitializeEx failed during Explorer reveal (hr=%#x)", hr_co & 0xFFFFFFFF)
        return False

    try:
        pidl = shell32.ILCreateFromPathW(resolved)
        if not pidl:
            logger.warning("ILCreateFromPathW returned NULL for %s", resolved)
            return False
        try:
            hr = int(shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0))
            if hr < 0:
                logger.warning(
                    "SHOpenFolderAndSelectItems failed for %s (hr=%#x)",
                    resolved,
                    hr & 0xFFFFFFFF,
                )
                return False
            return True
        finally:
            shell32.ILFree(pidl)
    finally:
        if should_uninit:
            ole32.CoUninitialize()


def reveal_file_in_explorer(file_path: Path) -> bool:
    """Open Windows Explorer selecting the given screenshot file."""
    resolved_path = Path(file_path).resolve()
    if not resolved_path.exists():
        logger.warning("Cannot reveal missing file in Explorer: %s", resolved_path)
        return False

    if _reveal_via_shell_api(str(resolved_path)):
        return True

    try:
        # Pass raw command line directly so list2cmdline never quotes the /select, switch.
        subprocess.Popen(build_explorer_select_command(resolved_path))
        return True
    except OSError as exc:
        logger.error("Failed to open Explorer for %s: %s", resolved_path, exc)
        return False
