r"""Print where each engine was found and its version, as ``mat.core.engines`` sees it.

    python scripts/check_engines.py            # search %LOCALAPPDATA%\\...\\bin then build/engines
    set MAT_BIN_DIR=build\\engines && python scripts/check_engines.py
Exit code 1 when any engine is missing or its version cannot be read.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mat.core import engines, paths  # noqa: E402


def main() -> int:
    print(f"search dirs: {[str(d) for d in engines.search_dirs()]}")
    print(f"bundle dir : {paths.resource('engines')} (exists={paths.resource('engines').is_dir()})")
    ok = True
    for name, info in engines.status().items():
        state = "OK " if info.version else ("NOVER" if info.path else "MISSING")
        ok &= bool(info.version)
        print(f"  {state:7s} {name:8s} {info.version or '-':28s} {info.path or ''}")
    print("all engines OK" if ok else f"missing/unreadable: {engines.missing() or 'version read failed'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
