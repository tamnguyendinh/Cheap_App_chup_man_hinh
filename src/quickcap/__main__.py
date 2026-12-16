"""QuickCap module entrypoint (python -m quickcap and quickcap gui-script)."""

from __future__ import annotations

from quickcap.app.bootstrap import run_application


def main() -> int:
    return run_application()


if __name__ == "__main__":
    raise SystemExit(main())
