# -*- mode: python ; coding: utf-8 -*-
"""Version-controlled PyInstaller spec for QuickCap Windows x64 (Option A — Sub-option A1).

Enforces:
- `upx=False` on both EXE and COLLECT (prevents AV/SmartScreen false positives & preserves DLL demand-paging).
- Strict PySide6 allowlist & forbidden denylist filtering via `bundle_policy.filter_toc_entries`.
- Gate 1 build-time assertions: host-environment isolation, zero forbidden entries, and all required core entries present.
"""

import os
from pathlib import Path
import sys

spec_dir = Path(SPECPATH).resolve()  # noqa: F821
repo_root = spec_dir.parents[1]

if str(spec_dir) not in sys.path:
    sys.path.insert(0, str(spec_dir))

import bundle_policy  # noqa: E402

icon_path = Path(
    os.environ.get("QUICKCAP_ICON_PATH", str(repo_root / "build/windows/quickcap.ico"))
).resolve()
version_info_path = Path(
    os.environ.get(
        "QUICKCAP_VERSION_INFO_PATH",
        str(repo_root / "build/windows/version_info.txt"),
    )
).resolve()
manifest_path = (spec_dir / "quickcap.manifest").resolve()

if not icon_path.is_file():
    raise FileNotFoundError(f"Missing QuickCap build icon file: {icon_path}")
if not version_info_path.is_file():
    raise FileNotFoundError(f"Missing QuickCap version info file: {version_info_path}")
if not manifest_path.is_file():
    raise FileNotFoundError(f"Missing QuickCap Windows manifest file: {manifest_path}")

a = Analysis(  # noqa: F821
    [str(spec_dir / "quickcap_entry.py")],
    pathex=[str(repo_root / "src")],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=list(bundle_policy.EXCLUDED_MODULES),
    noarchive=False,
    optimize=0,
)

kept_binaries, dropped_binaries = bundle_policy.filter_toc_entries(a.binaries)
kept_datas, dropped_datas = bundle_policy.filter_toc_entries(a.datas)
a.binaries = kept_binaries
a.datas = kept_datas

allowed_roots = bundle_policy.get_default_allowed_source_roots(repo_root=repo_root)
bundle_policy.assert_host_isolated_binaries(a.binaries, allowed_roots)
bundle_policy.assert_no_forbidden_entries([*a.binaries, *a.datas])
bundle_policy.assert_required_entries_present([*a.binaries, *a.datas])

print(
    f"[quickcap.spec] Allowlist filter summary: "
    f"binaries kept={len(kept_binaries)} dropped={len(dropped_binaries)}, "
    f"datas kept={len(kept_datas)} dropped={len(dropped_datas)}"
)

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="quickcap",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(version_info_path),
    manifest=str(manifest_path),
    icon=[str(icon_path)],
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="quickcap",
)
