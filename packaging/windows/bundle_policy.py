"""SSOT Windows packaging allowlist policy, host-isolation guard, and build audit CLI.

Implements QuickCap Windows Packaging Allowlist Optimization (Option A — Sub-option A1):
- Keeps Python 3.13 + PySide6 (QtCore, QtGui, QtWidgets, QtNetwork) + 3 required Qt plugins
  (`qwindows.dll`, `qmodernwindowsstyle.dll`, `qjpeg.dll`) + local VC++ CRT DLLs.
- Strips Mesa `opengl32sw.dll`, OpenSSL DLLs/extensions (`libcrypto*`, `libssl*`, `_ssl`,
  `_hashlib`), unused Qt6 modules (`Qt6Qml*`, `Qt6Quick*`, `Qt6Pdf*`, `Qt6OpenGL*`,
  `Qt6Svg*`, `Qt6VirtualKeyboard*`), Qt translations, and all non-allowlisted Qt plugins.
- Blocks third-party DLL leakage from host `PATH` (e.g., WinGet PHP OpenSSL) via
  cross-drive-safe host-environment isolation checks.
- Enforces on-disk payload (<= 60 MiB) and WiX MSI (<= 25 MiB) size/content budgets.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
import fnmatch
import os
from pathlib import Path
import sys

TocEntry = tuple[str, str, str]  # (dest_name, src_path, typecode)

MAX_PAYLOAD_SIZE_BYTES: int = 60 * 1024 * 1024
MAX_MSI_SIZE_BYTES: int = 25 * 1024 * 1024

EXCLUDED_MODULES: tuple[str, ...] = (
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtBluetooth",
    "PySide6.QtSql",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtLocation",
    "PySide6.QtPositioning",
    "PySide6.QtPrintSupport",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtTest",
    "PySide6.QtUiTools",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtXml",
    "PySide6.QtVirtualKeyboard",
    "PySide6.QtShaderTools",
    "PySide6.QtQmlModels",
    "PySide6.QtQmlMeta",
    "PySide6.QtQmlWorkerScript",
    "ssl",
    "_ssl",
    "_hashlib",
    "pytest",
    "tkinter",
)

ALLOWED_PYSIDE6_ROOT_FILES: frozenset[str] = frozenset(
    {
        "pyside6/qt6core.dll",
        "pyside6/qtcore.pyd",
        "pyside6/qt6gui.dll",
        "pyside6/qtgui.pyd",
        "pyside6/qt6widgets.dll",
        "pyside6/qtwidgets.pyd",
        "pyside6/qt6network.dll",
        "pyside6/qtnetwork.pyd",
        "pyside6/pyside6.abi3.dll",
        "pyside6/msvcp140.dll",
        "pyside6/msvcp140_1.dll",
        "pyside6/msvcp140_2.dll",
        "pyside6/vcruntime140.dll",
        "pyside6/vcruntime140_1.dll",
    }
)

ALLOWED_PYSIDE6_PLUGINS: frozenset[str] = frozenset(
    {
        "pyside6/plugins/platforms/qwindows.dll",
        "pyside6/plugins/styles/qmodernwindowsstyle.dll",
        "pyside6/plugins/imageformats/qjpeg.dll",
    }
)

REQUIRED_STATIC_BUNDLE_ENTRIES: frozenset[str] = frozenset(
    {
        "base_library.zip",
        "vcruntime140.dll",
        "psutil/_psutil_windows.pyd",
        "shiboken6/shiboken.pyd",
        "shiboken6/shiboken6.abi3.dll",
        "pyside6/qt6core.dll",
        "pyside6/qtcore.pyd",
        "pyside6/qt6gui.dll",
        "pyside6/qtgui.pyd",
        "pyside6/qt6widgets.dll",
        "pyside6/qtwidgets.pyd",
        "pyside6/qt6network.dll",
        "pyside6/qtnetwork.pyd",
        "pyside6/pyside6.abi3.dll",
        "pyside6/msvcp140.dll",
        "pyside6/plugins/platforms/qwindows.dll",
        "pyside6/plugins/styles/qmodernwindowsstyle.dll",
        "pyside6/plugins/imageformats/qjpeg.dll",
    }
)

FORBIDDEN_PATH_PREFIXES: tuple[str, ...] = (
    "pyside6/translations/",
    "pyside6/plugins/tls/",
    "pyside6/plugins/networkinformation/",
    "pyside6/plugins/iconengines/",
    "pyside6/plugins/generic/",
    "pyside6/plugins/platforminputcontexts/",
)

FORBIDDEN_FILENAME_GLOBS: tuple[str, ...] = (
    "opengl32sw.dll",
    "libcrypto*.dll",
    "libssl*.dll",
    "_ssl.pyd",
    "_hashlib.pyd",
    "qt6qml*.dll",
    "qt6quick*.dll",
    "qt6pdf*.dll",
    "qt6opengl*.dll",
    "qt6svg*.dll",
    "qt6virtualkeyboard*.dll",
    "qdirect2d.dll",
    "qoffscreen.dll",
    "qminimal.dll",
    "qtiff.dll",
    "qwebp.dll",
    "qpdf.dll",
    "qsvg.dll",
    "qgif.dll",
    "qtga.dll",
    "qwbmp.dll",
    "qicns.dll",
    "qico.dll",
)


@dataclass(frozen=True)
class BundleAuditReport:
    file_count: int
    total_bytes: int
    max_bytes: int
    forbidden_files: tuple[str, ...]
    non_allowlisted_pyside6_files: tuple[str, ...]
    missing_required_files: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return (
            self.total_bytes <= self.max_bytes
            and not self.forbidden_files
            and not self.non_allowlisted_pyside6_files
            and not self.missing_required_files
        )


def normalize_bundle_relpath(relpath: str) -> str:
    """Normalize a relative path inside `_internal/` to lowercase forward-slash form."""
    norm = relpath.replace("\\", "/").strip()
    while norm.startswith("./") or norm.startswith("/"):
        if norm.startswith("./"):
            norm = norm[2:]
        else:
            norm = norm[1:]
    while "//" in norm:
        norm = norm.replace("//", "/")
    return norm.lower()


def get_required_bundle_entries(py_version: tuple[int, int] | None = None) -> frozenset[str]:
    """Return all 19 required `_internal/` entries including version-matched `pythonXY.dll`."""
    if py_version is None:
        major, minor = sys.version_info.major, sys.version_info.minor
    else:
        major, minor = py_version
    return REQUIRED_STATIC_BUNDLE_ENTRIES | {f"python{major}{minor}.dll"}


def is_forbidden_bundle_path(relpath: str) -> bool:
    """Return True if `relpath` matches any forbidden prefix or filename glob."""
    norm = normalize_bundle_relpath(relpath)
    if not norm:
        return False
    if norm.startswith(FORBIDDEN_PATH_PREFIXES):
        return True
    basename = norm.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(basename, pattern) for pattern in FORBIDDEN_FILENAME_GLOBS)


def is_allowed_bundle_path(relpath: str) -> bool:
    """Return True iff `relpath` passes denylist and strict `PySide6/` allowlist."""
    norm = normalize_bundle_relpath(relpath)
    if not norm:
        return False
    if is_forbidden_bundle_path(norm):
        return False
    if norm.startswith("pyside6/"):
        return norm in ALLOWED_PYSIDE6_ROOT_FILES or norm in ALLOWED_PYSIDE6_PLUGINS
    return True


def filter_toc_entries(entries: Iterable[TocEntry]) -> tuple[list[TocEntry], list[TocEntry]]:
    """Split PyInstaller TOC entries into `(kept_entries, dropped_entries)`."""
    kept: list[TocEntry] = []
    dropped: list[TocEntry] = []
    for entry in entries:
        if is_allowed_bundle_path(entry[0]):
            kept.append(entry)
        else:
            dropped.append(entry)
    return kept, dropped


def get_default_allowed_source_roots(repo_root: Path | None = None) -> tuple[Path, ...]:
    """Return deduplicated resolved roots allowed to supply native binaries."""
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidates: list[Path] = [
        Path(sys.prefix),
        Path(sys.base_prefix),
        Path(sys.base_exec_prefix),
        system_root / "System32",
        system_root / "SysWOW64",
    ]
    if repo_root is not None:
        candidates.append(Path(repo_root))

    roots: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        key = os.path.normcase(str(resolved))
        if key not in seen:
            seen.add(key)
            roots.append(resolved)
    return tuple(roots)


def assert_host_isolated_binaries(
    binaries: Iterable[TocEntry],
    allowed_roots: Sequence[Path],
) -> None:
    """Fail fast if any bundled binary originates outside `allowed_roots` (cross-drive safe)."""
    normalized_roots = [os.path.normcase(str(Path(root).resolve())) for root in allowed_roots]
    violations: list[str] = []
    for dest, src, _kind in binaries:
        if not src or not str(src).strip():
            continue
        src_resolved = Path(src).resolve()
        src_norm = os.path.normcase(str(src_resolved))
        matched = False
        for root_norm in normalized_roots:
            try:
                if os.path.commonpath([src_norm, root_norm]) == root_norm:
                    matched = True
                    break
            except ValueError:
                # Cross-drive path comparison on Windows (e.g., C: vs G:)
                continue
        if not matched:
            violations.append(f"{dest} <- {src_resolved}")
    if violations:
        roots_display = ", ".join(normalized_roots)
        details = "\n  - ".join(violations)
        raise RuntimeError(
            f"Host-environment isolation violation ({len(violations)} binary/binaries outside "
            f"allowed roots [{roots_display}]):\n  - {details}"
        )


def assert_required_entries_present(
    entries: Iterable[TocEntry],
    required: frozenset[str] | None = None,
) -> None:
    """Fail fast if any required core binary/plugin/data entry is missing from TOC."""
    expected = (
        get_required_bundle_entries()
        if required is None
        else frozenset(normalize_bundle_relpath(item) for item in required)
    )
    present = {normalize_bundle_relpath(entry[0]) for entry in entries}
    missing = sorted(expected - present)
    if missing:
        details = "\n  - ".join(missing)
        raise RuntimeError(
            f"Missing required bundle entries ({len(missing)}):\n  - {details}"
        )


def assert_no_forbidden_entries(entries: Iterable[TocEntry]) -> None:
    """Fail fast if any forbidden path or filename glob remains in TOC."""
    forbidden = sorted(
        {
            normalize_bundle_relpath(entry[0])
            for entry in entries
            if is_forbidden_bundle_path(entry[0])
        }
    )
    if forbidden:
        details = "\n  - ".join(forbidden)
        raise RuntimeError(
            f"Forbidden bundle entries detected ({len(forbidden)}):\n  - {details}"
        )


def audit_built_payload(
    dist_bin_dir: Path,
    max_bytes: int = MAX_PAYLOAD_SIZE_BYTES,
    binary_name: str = "quickcap.exe",
) -> BundleAuditReport:
    """Audit on-disk `<dist_bin_dir>/<binary_name>` + `<dist_bin_dir>/_internal/**` only.

    Sibling release artifacts inside `<dist_bin_dir>` (such as `change.md`, `checksums.txt`,
    and `*.msi`) are intentionally excluded from payload size and file scans.
    """
    dist_root = Path(dist_bin_dir)
    exe_path = dist_root / binary_name
    internal_dir = dist_root / "_internal"

    if not exe_path.is_file():
        raise FileNotFoundError(f"Missing payload executable: {exe_path}")
    if not internal_dir.is_dir():
        raise FileNotFoundError(f"Missing payload _internal directory: {internal_dir}")

    file_count = 1
    total_bytes = exe_path.stat().st_size
    present_relpaths: set[str] = set()
    forbidden_files: list[str] = []
    non_allowlisted_pyside6_files: list[str] = []

    for candidate in sorted(internal_dir.rglob("*")):
        if not candidate.is_file():
            continue
        file_count += 1
        total_bytes += candidate.stat().st_size
        rel = normalize_bundle_relpath(candidate.relative_to(internal_dir).as_posix())
        present_relpaths.add(rel)
        if is_forbidden_bundle_path(rel):
            forbidden_files.append(rel)
        elif rel.startswith("pyside6/") and not is_allowed_bundle_path(rel):
            non_allowlisted_pyside6_files.append(rel)

    missing_required = tuple(sorted(get_required_bundle_entries() - present_relpaths))
    return BundleAuditReport(
        file_count=file_count,
        total_bytes=total_bytes,
        max_bytes=max_bytes,
        forbidden_files=tuple(sorted(forbidden_files)),
        non_allowlisted_pyside6_files=tuple(sorted(non_allowlisted_pyside6_files)),
        missing_required_files=missing_required,
    )


def audit_built_msi(
    msi_path: Path,
    max_bytes: int = MAX_MSI_SIZE_BYTES,
) -> tuple[bool, int, str]:
    """Audit on-disk MSI existence, non-zero size, and upper size budget."""
    target = Path(msi_path)
    max_mb = max_bytes / (1024 * 1024)
    if not target.is_file():
        return (False, 0, f"MSI_AUDIT FAIL: missing MSI file '{target}'")
    size_bytes = target.stat().st_size
    size_mb = size_bytes / (1024 * 1024)
    if size_bytes <= 0:
        return (False, size_bytes, f"MSI_AUDIT FAIL: empty MSI file '{target}' (0 bytes)")
    if size_bytes > max_bytes:
        return (
            False,
            size_bytes,
            f"MSI_AUDIT FAIL: size_mb={size_mb:.2f}/{max_mb:.2f} exceeds budget "
            f"({size_bytes} > {max_bytes} bytes)",
        )
    return (True, size_bytes, f"MSI_AUDIT PASS: size_mb={size_mb:.2f}/{max_mb:.2f}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit QuickCap Windows PyInstaller payload and WiX MSI budgets."
    )
    parser.add_argument(
        "--audit-payload",
        type=Path,
        default=None,
        help="Path to dist/bin directory containing quickcap.exe and _internal/.",
    )
    parser.add_argument(
        "--audit-msi",
        type=Path,
        default=None,
        help="Path to built WiX MSI installer file.",
    )
    parser.add_argument(
        "--max-payload-mb",
        type=float,
        default=MAX_PAYLOAD_SIZE_BYTES / (1024 * 1024),
        help="Maximum allowed payload size in MiB (default: 60).",
    )
    parser.add_argument(
        "--max-msi-mb",
        type=float,
        default=MAX_MSI_SIZE_BYTES / (1024 * 1024),
        help="Maximum allowed MSI size in MiB (default: 25).",
    )
    args = parser.parse_args(argv)

    if args.audit_payload is None and args.audit_msi is None:
        print(
            "BUNDLE_AUDIT FAIL: specify at least one of --audit-payload or --audit-msi.",
            file=sys.stderr,
        )
        return 1

    if args.max_payload_mb <= 0 or args.max_msi_mb <= 0:
        print(
            "BUNDLE_AUDIT FAIL: --max-payload-mb and --max-msi-mb must be positive numbers.",
            file=sys.stderr,
        )
        return 1

    overall_ok = True

    if args.audit_payload is not None:
        max_payload_bytes = int(args.max_payload_mb * 1024 * 1024)
        try:
            report = audit_built_payload(args.audit_payload, max_bytes=max_payload_bytes)
        except FileNotFoundError as exc:
            print(f"PAYLOAD_AUDIT FAIL: {exc}", file=sys.stderr)
            overall_ok = False
        else:
            total_mb = report.total_bytes / (1024 * 1024)
            max_mb = report.max_bytes / (1024 * 1024)
            if report.ok:
                print(
                    f"PAYLOAD_AUDIT PASS: files={report.file_count}, "
                    f"total_mb={total_mb:.2f}/{max_mb:.2f}"
                )
            else:
                overall_ok = False
                print(
                    f"PAYLOAD_AUDIT FAIL: files={report.file_count}, "
                    f"total_mb={total_mb:.2f}/{max_mb:.2f}",
                    file=sys.stderr,
                )
                if report.forbidden_files:
                    print(
                        "  FORBIDDEN: " + ", ".join(report.forbidden_files),
                        file=sys.stderr,
                    )
                if report.non_allowlisted_pyside6_files:
                    print(
                        "  NON_ALLOWLISTED_PYSIDE6: "
                        + ", ".join(report.non_allowlisted_pyside6_files),
                        file=sys.stderr,
                    )
                if report.missing_required_files:
                    print(
                        "  MISSING_REQUIRED: " + ", ".join(report.missing_required_files),
                        file=sys.stderr,
                    )
                if report.total_bytes > report.max_bytes:
                    print(
                        f"  SIZE_EXCEEDED: {report.total_bytes} bytes > {report.max_bytes} bytes "
                        f"({total_mb:.2f} MiB > {max_mb:.2f} MiB)",
                        file=sys.stderr,
                    )

    if args.audit_msi is not None:
        max_msi_bytes = int(args.max_msi_mb * 1024 * 1024)
        ok, _size_bytes, message = audit_built_msi(args.audit_msi, max_bytes=max_msi_bytes)
        if ok:
            print(message)
        else:
            overall_ok = False
            print(message, file=sys.stderr)

    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
