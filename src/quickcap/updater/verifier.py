"""Fail-Closed 4-layer update package verifier (SemVer, size cap, SHA-256, and msi.dll DB)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import hmac
from pathlib import Path
import re
import sys
from typing import Callable

from quickcap.updater.models import (
    DOWNLOAD_CHUNK_BYTES,
    MAX_MSI_DOWNLOAD_BYTES,
    MSI_EXPECTED_PRODUCT_NAME,
    MSI_EXPECTED_UPGRADE_CODE,
)
from quickcap.updater.versioning import is_remote_newer, parse_strict_semver99

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

_ERROR_SUCCESS = 0
_ERROR_MORE_DATA = 234
_ERROR_NO_MORE_ITEMS = 259
_MSIDBOPEN_READONLY = ctypes.c_void_p(0)


class UpdateVerificationError(ValueError):
    """Raised whenever any Fail-Closed verification layer rejects an update package."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def parse_checksums_txt(raw_text: str, expected_filename: str) -> str:
    """Strictly parse `<64-hex>  <expected_filename>` from checksums.txt (Fail-Closed)."""
    if not isinstance(raw_text, str) or not isinstance(expected_filename, str) or not expected_filename:
        raise UpdateVerificationError("Invalid checksums input or expected filename")

    cleaned_text = raw_text.lstrip("\ufeff")
    non_empty_lines = [line.rstrip("\r") for line in cleaned_text.splitlines() if line.strip()]
    if len(non_empty_lines) != 1:
        raise UpdateVerificationError(
            f"checksums.txt must contain exactly 1 entry, found {len(non_empty_lines)}"
        )

    pattern = re.compile(rf"^(?P<hash>[0-9a-f]{{64}})  {re.escape(expected_filename)}$")
    match = pattern.fullmatch(non_empty_lines[0])
    if match is None:
        raise UpdateVerificationError(
            f"checksums.txt entry does not strictly match '{expected_filename}'"
        )
    return match.group("hash")


def compute_file_sha256(
    file_path: Path,
    *,
    chunk_size: int = DOWNLOAD_CHUNK_BYTES,
    max_bytes: int = MAX_MSI_DOWNLOAD_BYTES,
) -> tuple[str, int]:
    """Stream-compute SHA-256 and byte size of `file_path` using built-in hashlib (0-OpenSSL)."""
    target = Path(file_path)
    if not target.is_file():
        raise UpdateVerificationError(f"Staged file missing: {target}")

    try:
        st_size = target.stat().st_size
    except OSError as exc:
        raise UpdateVerificationError(f"Unable to stat staged file: {exc}") from exc

    if st_size <= 0:
        raise UpdateVerificationError("Staged MSI file is empty (0 bytes)")
    if st_size > max_bytes:
        raise UpdateVerificationError(
            f"Staged MSI size {st_size} exceeds maximum limit {max_bytes}"
        )

    hasher = hashlib.sha256()
    total = 0
    try:
        with open(target, "rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise UpdateVerificationError(
                        f"Staged MSI size exceeded maximum limit {max_bytes}"
                    )
                hasher.update(chunk)
    except OSError as exc:
        raise UpdateVerificationError(f"Unable to read staged file: {exc}") from exc

    if total <= 0:
        raise UpdateVerificationError("Staged MSI file is empty (0 bytes)")
    return (hasher.hexdigest(), total)


def normalize_guid_braced(raw_guid: str) -> str:
    """Normalize a Windows Installer GUID to uppercase `{...}` braced form."""
    if not isinstance(raw_guid, str):
        raise UpdateVerificationError("GUID value must be a string")
    stripped = raw_guid.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        stripped = stripped[1:-1].strip()
    if not stripped:
        raise UpdateVerificationError("GUID value is empty")
    return "{" + stripped.upper() + "}"


def _load_msi_dll():
    """Load msi.dll with explicit x64-safe signatures (MSIHANDLE is 32-bit DWORD)."""
    if sys.platform != "win32":
        raise OSError("msi.dll is only available on Windows")

    msi = ctypes.WinDLL("msi", use_last_error=True)

    msihandle = wintypes.DWORD
    p_msihandle = ctypes.POINTER(wintypes.DWORD)
    lpdword = ctypes.POINTER(wintypes.DWORD)

    msi.MsiOpenDatabaseW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, p_msihandle]
    msi.MsiOpenDatabaseW.restype = wintypes.UINT

    msi.MsiDatabaseOpenViewW.argtypes = [msihandle, wintypes.LPCWSTR, p_msihandle]
    msi.MsiDatabaseOpenViewW.restype = wintypes.UINT

    msi.MsiViewExecute.argtypes = [msihandle, msihandle]
    msi.MsiViewExecute.restype = wintypes.UINT

    msi.MsiViewFetch.argtypes = [msihandle, p_msihandle]
    msi.MsiViewFetch.restype = wintypes.UINT

    msi.MsiRecordGetStringW.argtypes = [msihandle, wintypes.UINT, wintypes.LPWSTR, lpdword]
    msi.MsiRecordGetStringW.restype = wintypes.UINT

    msi.MsiCloseHandle.argtypes = [msihandle]
    msi.MsiCloseHandle.restype = wintypes.UINT

    return msi


def probe_msi_api_available() -> tuple[bool, str]:
    """Offline msi.dll symbol probe for --self-check (zero disk/network I/O)."""
    if sys.platform != "win32":
        return (False, "msi.dll is only supported on Windows")
    required_symbols = (
        "MsiOpenDatabaseW",
        "MsiDatabaseOpenViewW",
        "MsiViewExecute",
        "MsiViewFetch",
        "MsiRecordGetStringW",
        "MsiCloseHandle",
    )
    try:
        msi = _load_msi_dll()
        for sym in required_symbols:
            if getattr(msi, sym, None) is None:
                return (False, f"msi.dll missing required export '{sym}'")
        return (True, "msi.dll OK")
    except Exception as exc:
        return (False, f"msi.dll probe error: {exc}")


def _read_msi_record_string(msi, h_record: int, field_index: int) -> str:
    buf_len = wintypes.DWORD(256)
    buf = ctypes.create_unicode_buffer(buf_len.value)
    rc = msi.MsiRecordGetStringW(h_record, field_index, buf, ctypes.byref(buf_len))
    if rc == _ERROR_MORE_DATA:
        buf_len = wintypes.DWORD(buf_len.value + 1)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        rc = msi.MsiRecordGetStringW(h_record, field_index, buf, ctypes.byref(buf_len))
    if rc != _ERROR_SUCCESS:
        raise UpdateVerificationError(f"MsiRecordGetStringW failed (code {rc})")
    return buf.value


def read_msi_properties(
    msi_path: Path,
    property_names: tuple[str, ...] = (
        "ProductName",
        "ProductVersion",
        "UpgradeCode",
        "Manufacturer",
    ),
) -> dict[str, str]:
    """Read requested properties from the MSI `Property` table in read-only mode via msi.dll."""
    target = Path(msi_path)
    if not target.is_file():
        raise UpdateVerificationError(f"MSI file not found: {target}")

    try:
        msi = _load_msi_dll()
    except OSError as exc:
        raise UpdateVerificationError(f"Unable to load msi.dll: {exc}") from exc

    wanted = set(property_names)
    props: dict[str, str] = {}
    h_db = wintypes.DWORD(0)

    rc = msi.MsiOpenDatabaseW(str(target), _MSIDBOPEN_READONLY, ctypes.byref(h_db))
    if rc != _ERROR_SUCCESS or h_db.value == 0:
        raise UpdateVerificationError(f"MsiOpenDatabaseW failed (code {rc})")

    try:
        h_view = wintypes.DWORD(0)
        rc = msi.MsiDatabaseOpenViewW(
            h_db.value,
            "SELECT `Property`, `Value` FROM `Property`",
            ctypes.byref(h_view),
        )
        if rc != _ERROR_SUCCESS or h_view.value == 0:
            raise UpdateVerificationError(f"MsiDatabaseOpenViewW failed (code {rc})")

        try:
            rc = msi.MsiViewExecute(h_view.value, 0)
            if rc != _ERROR_SUCCESS:
                raise UpdateVerificationError(f"MsiViewExecute failed (code {rc})")

            while True:
                h_rec = wintypes.DWORD(0)
                rc = msi.MsiViewFetch(h_view.value, ctypes.byref(h_rec))
                if rc == _ERROR_NO_MORE_ITEMS:
                    break
                if rc != _ERROR_SUCCESS or h_rec.value == 0:
                    raise UpdateVerificationError(f"MsiViewFetch failed (code {rc})")
                try:
                    name = _read_msi_record_string(msi, h_rec.value, 1)
                    if name in wanted:
                        props[name] = _read_msi_record_string(msi, h_rec.value, 2)
                finally:
                    msi.MsiCloseHandle(h_rec.value)
        finally:
            msi.MsiCloseHandle(h_view.value)
    finally:
        msi.MsiCloseHandle(h_db.value)

    return props


def verify_staged_msi(
    msi_path: Path,
    expected_version: str,
    expected_sha256: str,
    *,
    current_version: str,
    msi_property_reader: Callable[[Path], dict[str, str]] | None = None,
) -> tuple[str, int]:
    """Run all 4 Fail-Closed verification layers against a staged MSI file."""
    # Layer 1: Strict SemVer 0..99 + Anti-Downgrade / Anti-Reinstall
    try:
        expected_sv = parse_strict_semver99(expected_version)
    except ValueError as exc:
        raise UpdateVerificationError(f"Invalid target version '{expected_version}': {exc}") from exc

    if not is_remote_newer(expected_sv.text, current_version):
        raise UpdateVerificationError(
            f"Target version {expected_sv.text} is not newer than current {current_version}"
        )

    if not isinstance(expected_sha256, str) or not _SHA256_HEX_RE.fullmatch(expected_sha256):
        raise UpdateVerificationError("Expected SHA-256 digest is malformed")

    # Layer 3: Size cap + SHA-256 exact match (Layer 2 host/HTTPS enforced at transport)
    actual_sha256, size_bytes = compute_file_sha256(
        msi_path,
        max_bytes=MAX_MSI_DOWNLOAD_BYTES,
    )
    if not hmac.compare_digest(actual_sha256, expected_sha256):
        raise UpdateVerificationError(
            f"SHA-256 mismatch (expected {expected_sha256[:12]}..., got {actual_sha256[:12]}...)"
        )

    # Layer 4: MSI Property table identity verification
    reader = msi_property_reader or read_msi_properties
    try:
        props = reader(Path(msi_path))
    except UpdateVerificationError:
        raise
    except Exception as exc:
        raise UpdateVerificationError(f"Failed to read MSI properties: {exc}") from exc

    product_name = props.get("ProductName", "")
    if product_name != MSI_EXPECTED_PRODUCT_NAME:
        raise UpdateVerificationError(
            f"MSI ProductName mismatch: expected '{MSI_EXPECTED_PRODUCT_NAME}', got '{product_name}'"
        )

    raw_upgrade_code = props.get("UpgradeCode", "")
    if normalize_guid_braced(raw_upgrade_code) != normalize_guid_braced(MSI_EXPECTED_UPGRADE_CODE):
        raise UpdateVerificationError(
            f"MSI UpgradeCode mismatch: got '{raw_upgrade_code}'"
        )

    expected_msi_ver = f"{expected_sv.text}.0"
    actual_msi_ver = props.get("ProductVersion", "")
    if actual_msi_ver != expected_msi_ver:
        raise UpdateVerificationError(
            f"MSI ProductVersion mismatch: expected '{expected_msi_ver}', got '{actual_msi_ver}'"
        )

    return (actual_sha256, size_bytes)
