"""Offline unit tests for updater SemVer99, changelog parsing, 4-layer MSI verifier, and 0-OpenSSL guard."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import sys

import pytest

from quickcap.updater.models import (
    MSI_EXPECTED_PRODUCT_NAME,
    MSI_EXPECTED_UPGRADE_CODE,
    SemVer99,
)
from quickcap.updater.verifier import (
    UpdateVerificationError,
    compute_file_sha256,
    normalize_guid_braced,
    parse_checksums_txt,
    probe_msi_api_available,
    verify_staged_msi,
)
from quickcap.updater.versioning import (
    extract_changelog_section,
    is_remote_newer,
    parse_release_tag,
    parse_strict_semver99,
)
from quickcap.updater.winhttp_transport import probe_winhttp_available

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_updater_package_contains_zero_forbidden_openssl_or_qssl_imports() -> None:
    updater_dir = REPO_ROOT / "src" / "quickcap" / "updater"
    py_files = sorted(updater_dir.glob("*.py"))
    assert len(py_files) == 8

    forbidden_modules = {"ssl", "_ssl", "urllib.request", "http.client"}
    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden_modules, f"Forbidden import {alias.name} in {path}"
                    assert "QSsl" not in alias.name, f"Forbidden QSsl import in {path}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert mod not in forbidden_modules, f"Forbidden from-import {mod} in {path}"
                for alias in node.names:
                    full = f"{mod}.{alias.name}" if mod else alias.name
                    assert full not in forbidden_modules, f"Forbidden import {full} in {path}"
                    assert "QSsl" not in alias.name, f"Forbidden QSsl symbol {alias.name} in {path}"


def test_parse_strict_semver99_and_release_tag_bounds() -> None:
    assert parse_strict_semver99("0.0.0") == SemVer99(0, 0, 0)
    assert parse_strict_semver99("0.1.4").text == "0.1.4"
    assert parse_strict_semver99("0.1.10") > parse_strict_semver99("0.1.9")
    assert parse_strict_semver99("99.99.99") == SemVer99(99, 99, 99)

    for bad in (
        "",
        "v0.1.4",
        "01.2.3",
        "1.02.3",
        "1.2.03",
        "1.2.100",
        "100.0.0",
        "1.2",
        "1.2.3.4",
        "1.2.3-beta",
        " 1.2.3 ",
        "1.-1.0",
    ):
        with pytest.raises(ValueError):
            parse_strict_semver99(bad)

    assert parse_release_tag("v0.1.5") == SemVer99(0, 1, 5)
    assert parse_release_tag("V12.34.56") == SemVer99(12, 34, 56)
    assert parse_release_tag(" 0.1.5 ") == SemVer99(0, 1, 5)

    for bad_tag in ("", "vv0.1.5", "v01.2.3", "v0.1.100", "release-0.1.5"):
        with pytest.raises(ValueError):
            parse_release_tag(bad_tag)


def test_is_remote_newer_fail_closed_anti_downgrade_and_numeric_order() -> None:
    assert is_remote_newer("0.1.5", "0.1.4") is True
    assert is_remote_newer("0.1.10", "0.1.9") is True
    assert is_remote_newer("0.2.0", "0.1.99") is True
    assert is_remote_newer("1.0.0", "0.99.99") is True

    # Equal, downgrade, or malformed inputs must all fail closed (False)
    assert is_remote_newer("0.1.4", "0.1.4") is False
    assert is_remote_newer("0.1.3", "0.1.4") is False
    assert is_remote_newer("0.1.9", "0.1.10") is False
    assert is_remote_newer("v0.1.5", "0.1.4") is False
    assert is_remote_newer("0.1.100", "0.1.4") is False
    assert is_remote_newer("0.1.5", "bad") is False


def test_extract_changelog_section_matches_publish_script_rules() -> None:
    changelog = (
        "# Changelog\n\n"
        "## [Version 0.1.5] - 2026-12-15: Auto-Update\n"
        "- Added pre-staged MSI auto-updater.\n"
        "- Added topbar Update pill button.\n\n"
        "---\n\n"
        "## [Version 0.1.4] - 2026-12-14: DXGI 1:1 Capture\n"
        "- Improved capture fidelity.\n"
    )
    section = extract_changelog_section(changelog, "0.1.5")
    assert "- Added pre-staged MSI auto-updater." in section
    assert "- Added topbar Update pill button." in section
    assert "Improved capture fidelity" not in section
    assert not section.endswith("---")

    assert extract_changelog_section(changelog, "0.1.4") == "- Improved capture fidelity."
    assert extract_changelog_section(changelog, "0.1.9") == ""
    assert extract_changelog_section(changelog, "invalid") == ""


def test_parse_checksums_txt_strict_matching_and_fail_closed() -> None:
    valid_hash = "a" * 64
    filename = "quickcap-0.1.5-windows-x64.msi"

    assert parse_checksums_txt(f"{valid_hash}  {filename}\n", filename) == valid_hash
    assert parse_checksums_txt(f"\ufeff{valid_hash}  {filename}\r\n", filename) == valid_hash

    for bad_text in (
        "",
        f"{valid_hash} {filename}\n",  # single space instead of two
        f"{'A' * 64}  {filename}\n",  # uppercase hex rejected
        f"{'a' * 63}  {filename}\n",  # short hash
        f"{valid_hash}  quickcap-0.1.4-windows-x64.msi\n",  # wrong filename
        f"{valid_hash}  {filename}\n{valid_hash}  {filename}\n",  # duplicate lines
        f"{valid_hash}  {filename}\n{'b' * 64}  other.msi\n",  # multi-line ambiguity
    ):
        with pytest.raises(UpdateVerificationError):
            parse_checksums_txt(bad_text, filename)


def test_compute_file_sha256_and_normalize_guid_braced(tmp_path: Path) -> None:
    payload = b"QuickCap MSI bytes" * 128
    msi_file = tmp_path / "quickcap-0.1.5-windows-x64.msi"
    msi_file.write_bytes(payload)

    digest, size = compute_file_sha256(msi_file)
    assert digest == hashlib.sha256(payload).hexdigest()
    assert size == len(payload)

    with pytest.raises(UpdateVerificationError, match="exceeds maximum limit"):
        compute_file_sha256(msi_file, max_bytes=len(payload) - 1)

    empty_file = tmp_path / "empty.msi"
    empty_file.write_bytes(b"")
    with pytest.raises(UpdateVerificationError, match="empty"):
        compute_file_sha256(empty_file)

    with pytest.raises(UpdateVerificationError, match="missing"):
        compute_file_sha256(tmp_path / "does_not_exist.msi")

    assert normalize_guid_braced("8b3f4c21-6e9d-4a5b-9c12-7d4e5f8a3b10") == MSI_EXPECTED_UPGRADE_CODE
    assert normalize_guid_braced(f"  {MSI_EXPECTED_UPGRADE_CODE.lower()} ") == MSI_EXPECTED_UPGRADE_CODE
    with pytest.raises(UpdateVerificationError):
        normalize_guid_braced("{}")


def test_verify_staged_msi_enforces_all_four_layers(tmp_path: Path) -> None:
    payload = b"fake-msi-content-v0.1.5"
    expected_sha = hashlib.sha256(payload).hexdigest()
    msi_path = tmp_path / "quickcap-0.1.5-windows-x64.msi"
    msi_path.write_bytes(payload)

    def _good_props(_path: Path) -> dict[str, str]:
        return {
            "ProductName": MSI_EXPECTED_PRODUCT_NAME,
            "ProductVersion": "0.1.5.0",
            # Verify unbraced lowercase UpgradeCode normalizes cleanly
            "UpgradeCode": "8b3f4c21-6e9d-4a5b-9c12-7d4e5f8a3b10",
            "Manufacturer": "TAM NGUYEN",
        }

    # Happy path
    sha, size = verify_staged_msi(
        msi_path,
        "0.1.5",
        expected_sha,
        current_version="0.1.4",
        msi_property_reader=_good_props,
    )
    assert sha == expected_sha
    assert size == len(payload)

    # Layer 1: Anti-downgrade & anti-same-version
    with pytest.raises(UpdateVerificationError, match="not newer"):
        verify_staged_msi(
            msi_path,
            "0.1.4",
            expected_sha,
            current_version="0.1.4",
            msi_property_reader=_good_props,
        )
    with pytest.raises(UpdateVerificationError, match="not newer"):
        verify_staged_msi(
            msi_path,
            "0.1.3",
            expected_sha,
            current_version="0.1.4",
            msi_property_reader=_good_props,
        )

    # Layer 3: SHA-256 mismatch
    with pytest.raises(UpdateVerificationError, match="SHA-256 mismatch"):
        verify_staged_msi(
            msi_path,
            "0.1.5",
            "0" * 64,
            current_version="0.1.4",
            msi_property_reader=_good_props,
        )

    # Layer 4: Wrong ProductName
    with pytest.raises(UpdateVerificationError, match="ProductName"):
        verify_staged_msi(
            msi_path,
            "0.1.5",
            expected_sha,
            current_version="0.1.4",
            msi_property_reader=lambda _p: {**_good_props(_p), "ProductName": "OtherApp"},
        )

    # Layer 4: Wrong UpgradeCode
    with pytest.raises(UpdateVerificationError, match="UpgradeCode"):
        verify_staged_msi(
            msi_path,
            "0.1.5",
            expected_sha,
            current_version="0.1.4",
            msi_property_reader=lambda _p: {
                **_good_props(_p),
                "UpgradeCode": "{11111111-2222-3333-4444-555555555555}",
            },
        )

    # Layer 4: Wrong ProductVersion
    with pytest.raises(UpdateVerificationError, match="ProductVersion"):
        verify_staged_msi(
            msi_path,
            "0.1.5",
            expected_sha,
            current_version="0.1.4",
            msi_property_reader=lambda _p: {**_good_props(_p), "ProductVersion": "0.1.4.0"},
        )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native DLL probes")
def test_offline_winhttp_and_msi_dll_probes_succeed() -> None:
    winhttp_ok, winhttp_msg = probe_winhttp_available()
    assert winhttp_ok is True, winhttp_msg
    msi_ok, msi_msg = probe_msi_api_available()
    assert msi_ok is True, msi_msg
