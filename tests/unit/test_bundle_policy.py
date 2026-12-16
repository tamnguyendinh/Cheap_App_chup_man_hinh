"""Unit tests for Windows packaging allowlist policy, host-isolation guard, and frozen self-check."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType

import pytest

from quickcap import APP_NAME, APP_VERSION

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_packaging_module(module_name: str, rel_path: str) -> ModuleType:
    """Load a repo script under `packaging/` directly without colliding with PyPI `packaging`."""
    module_path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


bundle_policy = _load_packaging_module(
    "_quickcap_test_bundle_policy",
    "packaging/windows/bundle_policy.py",
)
quickcap_entry = _load_packaging_module(
    "_quickcap_test_quickcap_entry",
    "packaging/windows/quickcap_entry.py",
)


def _create_valid_payload_dir(dist_bin_dir: Path, byte_fill: bytes = b"x" * 64) -> None:
    """Populate a minimal valid `dist/bin` fixture containing `quickcap.exe` + all 19 required files."""
    dist_bin_dir.mkdir(parents=True, exist_ok=True)
    (dist_bin_dir / "quickcap.exe").write_bytes(b"MZ" + byte_fill)
    internal = dist_bin_dir / "_internal"
    internal.mkdir(parents=True, exist_ok=True)
    for rel in bundle_policy.get_required_bundle_entries():
        target = internal / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(byte_fill)


def test_normalize_bundle_relpath_handles_slashes_prefixes_and_case() -> None:
    assert (
        bundle_policy.normalize_bundle_relpath(r".\PySide6\plugins\imageformats\QJPEG.DLL")
        == "pyside6/plugins/imageformats/qjpeg.dll"
    )
    assert (
        bundle_policy.normalize_bundle_relpath("/./PySide6//Qt6Core.dll")
        == "pyside6/qt6core.dll"
    )
    assert bundle_policy.normalize_bundle_relpath("") == ""
    assert bundle_policy.normalize_bundle_relpath("   ") == ""


def test_get_required_bundle_entries_tracks_python_version_and_core_crt() -> None:
    current_dll = f"python{sys.version_info.major}{sys.version_info.minor}.dll"
    required = bundle_policy.get_required_bundle_entries()
    assert len(required) == 19
    assert current_dll in required
    assert "vcruntime140.dll" in required
    assert "pyside6/msvcp140.dll" in required
    assert "pyside6/plugins/platforms/qwindows.dll" in required
    assert "pyside6/plugins/styles/qmodernwindowsstyle.dll" in required
    assert "pyside6/plugins/imageformats/qjpeg.dll" in required

    custom_required = bundle_policy.get_required_bundle_entries((3, 14))
    assert len(custom_required) == 19
    assert "python314.dll" in custom_required
    if current_dll != "python314.dll":
        assert current_dll not in custom_required


def test_filter_toc_entries_keeps_allowlist_and_drops_forbidden_and_unknown_pyside6() -> None:
    allowed_entries = [
        ("python313.dll", r"C:\Python313\python313.dll", "BINARY"),
        ("base_library.zip", r"G:\repo\build\base_library.zip", "DATA"),
        ("VCRUNTIME140.dll", r"C:\Python313\VCRUNTIME140.dll", "BINARY"),
        (r"psutil\_psutil_windows.pyd", r"G:\repo\.venv\psutil\_psutil_windows.pyd", "EXTENSION"),
        (r"shiboken6\Shiboken.pyd", r"G:\repo\.venv\shiboken6\Shiboken.pyd", "EXTENSION"),
        (r"shiboken6\shiboken6.abi3.dll", r"G:\repo\.venv\shiboken6\shiboken6.abi3.dll", "BINARY"),
        (r"PySide6\Qt6Core.dll", r"G:\repo\.venv\PySide6\Qt6Core.dll", "BINARY"),
        (r"PySide6\QtCore.pyd", r"G:\repo\.venv\PySide6\QtCore.pyd", "EXTENSION"),
        (r"PySide6\Qt6Gui.dll", r"G:\repo\.venv\PySide6\Qt6Gui.dll", "BINARY"),
        (r"PySide6\QtGui.pyd", r"G:\repo\.venv\PySide6\QtGui.pyd", "EXTENSION"),
        (r"PySide6\Qt6Widgets.dll", r"G:\repo\.venv\PySide6\Qt6Widgets.dll", "BINARY"),
        (r"PySide6\QtWidgets.pyd", r"G:\repo\.venv\PySide6\QtWidgets.pyd", "EXTENSION"),
        (r"PySide6\Qt6Network.dll", r"G:\repo\.venv\PySide6\Qt6Network.dll", "BINARY"),
        (r"PySide6\QtNetwork.pyd", r"G:\repo\.venv\PySide6\QtNetwork.pyd", "EXTENSION"),
        (r"PySide6\pyside6.abi3.dll", r"G:\repo\.venv\PySide6\pyside6.abi3.dll", "BINARY"),
        (r"PySide6\MSVCP140.dll", r"G:\repo\.venv\PySide6\MSVCP140.dll", "BINARY"),
        (r"PySide6\MSVCP140_1.dll", r"G:\repo\.venv\PySide6\MSVCP140_1.dll", "BINARY"),
        (r"PySide6\MSVCP140_2.dll", r"G:\repo\.venv\PySide6\MSVCP140_2.dll", "BINARY"),
        (r"PySide6\VCRUNTIME140.dll", r"G:\repo\.venv\PySide6\VCRUNTIME140.dll", "BINARY"),
        (r"PySide6\VCRUNTIME140_1.dll", r"G:\repo\.venv\PySide6\VCRUNTIME140_1.dll", "BINARY"),
        (
            r"PySide6\plugins\platforms\qwindows.dll",
            r"G:\repo\.venv\PySide6\plugins\platforms\qwindows.dll",
            "BINARY",
        ),
        (
            r"PySide6\plugins\styles\qmodernwindowsstyle.dll",
            r"G:\repo\.venv\PySide6\plugins\styles\qmodernwindowsstyle.dll",
            "BINARY",
        ),
        (
            r"PySide6\plugins\imageformats\qjpeg.dll",
            r"G:\repo\.venv\PySide6\plugins\imageformats\qjpeg.dll",
            "BINARY",
        ),
    ]
    blocked_entries = [
        (r"PySide6\opengl32sw.dll", r"G:\repo\.venv\PySide6\opengl32sw.dll", "BINARY"),
        (r"PySide6\Qt6Qml.dll", r"G:\repo\.venv\PySide6\Qt6Qml.dll", "BINARY"),
        (r"PySide6\Qt6Quick.dll", r"G:\repo\.venv\PySide6\Qt6Quick.dll", "BINARY"),
        (r"PySide6\Qt6QmlModels.dll", r"G:\repo\.venv\PySide6\Qt6QmlModels.dll", "BINARY"),
        (r"PySide6\Qt6Pdf.dll", r"G:\repo\.venv\PySide6\Qt6Pdf.dll", "BINARY"),
        (r"PySide6\Qt6Svg.dll", r"G:\repo\.venv\PySide6\Qt6Svg.dll", "BINARY"),
        (r"PySide6\Qt6OpenGL.dll", r"G:\repo\.venv\PySide6\Qt6OpenGL.dll", "BINARY"),
        (
            r"PySide6\Qt6VirtualKeyboard.dll",
            r"G:\repo\.venv\PySide6\Qt6VirtualKeyboard.dll",
            "BINARY",
        ),
        (
            r"PySide6\translations\qtbase_en.qm",
            r"G:\repo\.venv\PySide6\translations\qtbase_en.qm",
            "DATA",
        ),
        (
            r"PySide6\plugins\tls\qopensslbackend.dll",
            r"G:\repo\.venv\PySide6\plugins\tls\qopensslbackend.dll",
            "BINARY",
        ),
        (
            r"PySide6\plugins\platforms\qdirect2d.dll",
            r"G:\repo\.venv\PySide6\plugins\platforms\qdirect2d.dll",
            "BINARY",
        ),
        (
            r"PySide6\plugins\platforms\qoffscreen.dll",
            r"G:\repo\.venv\PySide6\plugins\platforms\qoffscreen.dll",
            "BINARY",
        ),
        (
            r"PySide6\plugins\imageformats\qtiff.dll",
            r"G:\repo\.venv\PySide6\plugins\imageformats\qtiff.dll",
            "BINARY",
        ),
        (
            "libcrypto-3-x64.dll",
            r"C:\Users\dev\AppData\Local\Microsoft\WinGet\Packages\PHP.PHP.8.5\libcrypto-3-x64.dll",
            "BINARY",
        ),
        (
            "libssl-3-x64.dll",
            r"C:\Users\dev\AppData\Local\Microsoft\WinGet\Packages\PHP.PHP.8.5\libssl-3-x64.dll",
            "BINARY",
        ),
        ("libcrypto-3.dll", r"C:\Python313\DLLs\libcrypto-3.dll", "BINARY"),
        ("libssl-3.dll", r"C:\Python313\DLLs\libssl-3.dll", "BINARY"),
        ("_ssl.pyd", r"C:\Python313\DLLs\_ssl.pyd", "EXTENSION"),
        ("_hashlib.pyd", r"C:\Python313\DLLs\_hashlib.pyd", "EXTENSION"),
        # Future unknown PySide6 plugin & DLL must be rejected by strict allowlist
        (
            r"PySide6\plugins\newplugin\foo.dll",
            r"G:\repo\.venv\PySide6\plugins\newplugin\foo.dll",
            "BINARY",
        ),
        (r"PySide6\Qt6FutureWidget.dll", r"G:\repo\.venv\PySide6\Qt6FutureWidget.dll", "BINARY"),
    ]

    kept, dropped = bundle_policy.filter_toc_entries([*allowed_entries, *blocked_entries])
    assert kept == allowed_entries
    assert dropped == blocked_entries


def test_assert_host_isolated_binaries_cross_drive_and_php_openssl_leak_regression() -> None:
    allowed_roots = [
        Path(r"G:\quickcap\.venv"),
        Path(r"C:\Users\dev\AppData\Local\Programs\Python\Python313"),
        Path(r"C:\Windows\System32"),
    ]

    # Cross-drive (G: and C:) binaries inside allowed roots pass cleanly without ValueError
    clean_binaries = [
        (
            r"PySide6\Qt6Core.dll",
            r"G:\quickcap\.venv\Lib\site-packages\PySide6\Qt6Core.dll",
            "BINARY",
        ),
        (
            "python313.dll",
            r"C:\Users\dev\AppData\Local\Programs\Python\Python313\python313.dll",
            "BINARY",
        ),
        ("ucrtbase.dll", r"C:\Windows\System32\ucrtbase.dll", "BINARY"),
        ("virtual_entry.dll", "", "BINARY"),
    ]
    bundle_policy.assert_host_isolated_binaries(clean_binaries, allowed_roots)

    # Real-world regression: PHP 8.5 OpenSSL DLL pulled from host PATH must fail fast
    php_leak_binaries = [
        *clean_binaries,
        (
            "libcrypto-3-x64.dll",
            r"C:\Users\dev\AppData\Local\Microsoft\WinGet\Packages\PHP.PHP.8.5\libcrypto-3-x64.dll",
            "BINARY",
        ),
    ]
    with pytest.raises(RuntimeError) as exc_info:
        bundle_policy.assert_host_isolated_binaries(php_leak_binaries, allowed_roots)
    assert "libcrypto-3-x64.dll" in str(exc_info.value)
    assert "PHP.PHP.8.5" in str(exc_info.value)

    # Prefix-spoofing sibling path (Python313_evil vs Python313) must also fail
    prefix_spoof = [
        (
            "spoof.dll",
            r"C:\Users\dev\AppData\Local\Programs\Python\Python313_evil\spoof.dll",
            "BINARY",
        ),
    ]
    with pytest.raises(RuntimeError):
        bundle_policy.assert_host_isolated_binaries(prefix_spoof, allowed_roots)


def test_assert_required_entries_present_and_no_forbidden_entries() -> None:
    all_required_toc = [
        (entry.replace("/", "\\").upper(), f"C:\\src\\{entry}", "BINARY")
        for entry in bundle_policy.get_required_bundle_entries()
    ]
    bundle_policy.assert_required_entries_present(all_required_toc)
    bundle_policy.assert_no_forbidden_entries(all_required_toc)

    for critical_entry in (
        "pyside6/plugins/imageformats/qjpeg.dll",
        "pyside6/plugins/platforms/qwindows.dll",
        "vcruntime140.dll",
        "pyside6/msvcp140.dll",
    ):
        trimmed = [
            item
            for item in all_required_toc
            if bundle_policy.normalize_bundle_relpath(item[0]) != critical_entry
        ]
        with pytest.raises(RuntimeError) as exc_info:
            bundle_policy.assert_required_entries_present(trimmed)
        assert critical_entry in str(exc_info.value)

    with pytest.raises(RuntimeError) as exc_info:
        bundle_policy.assert_no_forbidden_entries(
            [
                *all_required_toc,
                (r"PySide6\opengl32sw.dll", r"G:\repo\.venv\PySide6\opengl32sw.dll", "BINARY"),
            ]
        )
    assert "pyside6/opengl32sw.dll" in str(exc_info.value)


def test_audit_built_payload_ignores_sibling_files_and_enforces_gates(tmp_path: Path) -> None:
    dist_bin = tmp_path / "dist" / "bin"
    _create_valid_payload_dir(dist_bin, byte_fill=b"A" * 100)

    # Plant sibling release files in dist/bin (including a huge .msi > max_bytes)
    (dist_bin / "change.md").write_text("# Changelog\n", encoding="utf-8")
    (dist_bin / "checksums.txt").write_text("0" * 64 + "  quickcap.msi\n", encoding="utf-8")
    (dist_bin / "quickcap-0.1.2-windows-x64.msi").write_bytes(b"M" * 50_000)

    report = bundle_policy.audit_built_payload(dist_bin, max_bytes=10_000)
    assert report.ok is True
    assert report.file_count == 20  # quickcap.exe + 19 files inside _internal
    assert report.total_bytes < 10_000
    assert report.forbidden_files == ()
    assert report.non_allowlisted_pyside6_files == ()
    assert report.missing_required_files == ()

    # Size budget exceeded fails
    tight_report = bundle_policy.audit_built_payload(dist_bin, max_bytes=500)
    assert tight_report.ok is False
    assert tight_report.total_bytes > 500

    # Forbidden file inside _internal fails
    leaked_openssl = dist_bin / "_internal" / "libcrypto-3-x64.dll"
    leaked_openssl.write_bytes(b"bad")
    report_forbidden = bundle_policy.audit_built_payload(dist_bin, max_bytes=10_000)
    assert report_forbidden.ok is False
    assert "libcrypto-3-x64.dll" in report_forbidden.forbidden_files
    leaked_openssl.unlink()

    # Non-allowlisted PySide6 file inside _internal fails
    unknown_plugin = dist_bin / "_internal" / "PySide6" / "plugins" / "newplugin" / "foo.dll"
    unknown_plugin.parent.mkdir(parents=True, exist_ok=True)
    unknown_plugin.write_bytes(b"unknown")
    report_unknown = bundle_policy.audit_built_payload(dist_bin, max_bytes=10_000)
    assert report_unknown.ok is False
    assert "pyside6/plugins/newplugin/foo.dll" in report_unknown.non_allowlisted_pyside6_files
    unknown_plugin.unlink()

    # Missing required qjpeg.dll fails
    qjpeg = dist_bin / "_internal" / "pyside6" / "plugins" / "imageformats" / "qjpeg.dll"
    qjpeg.unlink()
    report_missing = bundle_policy.audit_built_payload(dist_bin, max_bytes=10_000)
    assert report_missing.ok is False
    assert "pyside6/plugins/imageformats/qjpeg.dll" in report_missing.missing_required_files

    # Missing quickcap.exe raises FileNotFoundError
    (dist_bin / "quickcap.exe").unlink()
    with pytest.raises(FileNotFoundError):
        bundle_policy.audit_built_payload(dist_bin)


def test_audit_built_msi_and_cli_exit_codes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dist_bin = tmp_path / "dist_bin"
    _create_valid_payload_dir(dist_bin, byte_fill=b"B" * 128)

    msi_ok = tmp_path / "quickcap-0.1.2-windows-x64.msi"
    msi_ok.write_bytes(b"MSI" * 1024)
    msi_empty = tmp_path / "empty.msi"
    msi_empty.write_bytes(b"")
    msi_missing = tmp_path / "missing.msi"

    ok, size, msg = bundle_policy.audit_built_msi(msi_ok, max_bytes=10_000)
    assert ok is True and size == 3072 and msg.startswith("MSI_AUDIT PASS:")

    ok_empty, size_empty, msg_empty = bundle_policy.audit_built_msi(msi_empty, max_bytes=10_000)
    assert ok_empty is False and size_empty == 0 and "empty" in msg_empty.lower()

    ok_missing, size_missing, msg_missing = bundle_policy.audit_built_msi(
        msi_missing, max_bytes=10_000
    )
    assert ok_missing is False and size_missing == 0 and "missing" in msg_missing.lower()

    ok_over, size_over, msg_over = bundle_policy.audit_built_msi(msi_ok, max_bytes=1024)
    assert ok_over is False and size_over == 3072 and "exceeds budget" in msg_over

    # CLI happy paths
    assert bundle_policy.main(["--audit-payload", str(dist_bin), "--max-payload-mb", "60"]) == 0
    captured = capsys.readouterr()
    assert "PAYLOAD_AUDIT PASS:" in captured.out

    assert bundle_policy.main(["--audit-msi", str(msi_ok), "--max-msi-mb", "25"]) == 0
    captured = capsys.readouterr()
    assert "MSI_AUDIT PASS:" in captured.out

    # CLI failure paths
    (dist_bin / "_internal" / "PySide6" / "opengl32sw.dll").write_bytes(b"mesa")
    assert bundle_policy.main(["--audit-payload", str(dist_bin), "--max-payload-mb", "0.0001"]) == 1
    captured = capsys.readouterr()
    assert "FORBIDDEN:" in captured.err
    assert "SIZE_EXCEEDED:" in captured.err

    assert bundle_policy.main(["--audit-msi", str(msi_ok), "--max-msi-mb", "0.0001"]) == 1
    captured = capsys.readouterr()
    assert "MSI_AUDIT FAIL:" in captured.err

    assert bundle_policy.main([]) == 1
    assert bundle_policy.main(["--audit-msi", str(msi_ok), "--max-msi-mb", "0"]) == 1


def test_quickcap_entry_version_self_check_and_normalize_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert quickcap_entry._normalize_argv(["-m", "quickcap", "--version"]) == ["--version"]
    assert quickcap_entry._normalize_argv(["-m", "quickcap", "--self-check"]) == ["--self-check"]
    assert quickcap_entry._normalize_argv(["--self-check"]) == ["--self-check"]

    ok, message = quickcap_entry._run_self_check()
    assert ok is True
    assert message == f"{APP_NAME} {APP_VERSION} {quickcap_entry.SELF_CHECK_PASS_TOKEN}"

    # Use monkeypatch on `_write_stdout_line` (NOT capsys, because Win32 WriteFile bypasses sys.stdout)
    captured: list[str] = []
    monkeypatch.setattr(quickcap_entry, "_write_stdout_line", captured.append)

    assert quickcap_entry.main(["--version"]) == 0
    assert captured[-1] == f"{APP_NAME} {APP_VERSION}"

    assert quickcap_entry.main(["--self-check"]) == 0
    assert captured[-1] == f"{APP_NAME} {APP_VERSION} SELF_CHECK PASS"

    assert quickcap_entry.main(["-m", "quickcap", "--self-check"]) == 0
    assert captured[-1] == f"{APP_NAME} {APP_VERSION} SELF_CHECK PASS"

    # Failure path returns exit code 1 and writes SELF_CHECK FAIL message
    monkeypatch.setattr(
        quickcap_entry,
        "_run_self_check",
        lambda: (False, f"{APP_NAME} {APP_VERSION} SELF_CHECK FAIL: simulated failure"),
    )
    assert quickcap_entry.main(["--self-check"]) == 1
    assert captured[-1] == f"{APP_NAME} {APP_VERSION} SELF_CHECK FAIL: simulated failure"


def test_windows_permonitorv2_manifest_and_spec_binding() -> None:
    manifest_path = REPO_ROOT / "packaging" / "windows" / "quickcap.manifest"
    assert manifest_path.is_file()
    raw_bytes = manifest_path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")
    text = raw_bytes.decode("utf-8")
    assert "PerMonitorV2" in text
    assert "<dpiAware" in text and "true/pm" in text

    spec_text = (REPO_ROOT / "packaging" / "windows" / "quickcap.spec").read_text(encoding="utf-8")
    assert "quickcap.manifest" in spec_text
    assert "manifest=str(manifest_path)" in spec_text
