"""Generate PyInstaller VSVersionInfo resource file synced to strict X.Y.Z (0..99)."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

STRICT_VERSION_RE = re.compile(r"^(?P<maj>0|[1-9][0-9]?)\.(?P<min>0|[1-9][0-9]?)\.(?P<pat>0|[1-9][0-9]?)$")


def render_version_info(version: str) -> str:
    m = STRICT_VERSION_RE.match(version.strip())
    if not m:
        raise ValueError(
            f"Invalid version '{version}': must match X.Y.Z with 0 <= X, Y, Z <= 99 and no leading zeros."
        )
    maj = int(m.group("maj"))
    minor = int(m.group("min"))
    pat = int(m.group("pat"))
    ver_tuple = f"({maj}, {minor}, {pat}, 0)"
    ver_four = f"{maj}.{minor}.{pat}.0"
    ver_str = f"{maj}.{minor}.{pat}"

    return f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={ver_tuple},
    prodvers={ver_tuple},
    mask=0x3F,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '040904B0',
          [
            StringStruct('CompanyName', 'TAM NGUYEN'),
            StringStruct('FileDescription', 'QuickCap — Windows Screenshot & Vector Annotation Tool'),
            StringStruct('FileVersion', '{ver_four}'),
            StringStruct('InternalName', 'quickcap'),
            StringStruct('LegalCopyright', 'Copyright (c) 2026 TAM NGUYEN'),
            StringStruct('OriginalFilename', 'quickcap.exe'),
            StringStruct('ProductName', 'QuickCap'),
            StringStruct('ProductVersion', '{ver_str}')
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate PyInstaller Windows version info file.")
    parser.add_argument("--version", required=True, help="Strict X.Y.Z version (0..99)")
    parser.add_argument("--output", required=True, help="Output file path")
    args = parser.parse_args(argv)
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_version_info(args.version), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
