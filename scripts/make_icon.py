"""Render the logo drawings in ``resources/icons`` to ``app.ico`` (16..256 px) and ``app-256.png``.

Every size is rendered from its own drawing (the table is in ``mat.ui.logo``), never scaled down from a
larger picture. The ICO holds PNG-compressed entries (supported since Windows Vista) and is written
here without Pillow, so the result is the same whether Pillow is installed or not.

    python scripts/make_icon.py
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
ICONS = ROOT / "src" / "mat" / "resources" / "icons"
SIZES = (256, 128, 64, 48, 32, 24, 16)


def render_pngs(sizes: tuple[int, ...] = SIZES) -> dict[int, bytes]:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QGuiApplication, QImage

    from mat.ui.logo import render_logo

    app = QGuiApplication.instance() or QGuiApplication([sys.argv[0], "-platform", "offscreen"])
    out: dict[int, bytes] = {}
    for size in sizes:
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        render_logo(size).convertToFormat(QImage.Format.Format_ARGB32).save(buf, "PNG")
        out[size] = bytes(buf.data())
    del app
    return out


def write_ico(pngs: dict[int, bytes], target: Path) -> None:
    """ICONDIR + ICONDIRENTRY[] + PNG blobs (no BMP conversion needed)."""
    entries = sorted(pngs.items(), key=lambda kv: -kv[0])
    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = len(header) + 16 * len(entries)
    dir_entries = bytearray()
    body = bytearray()
    for size, data in entries:
        dim = 0 if size >= 256 else size
        dir_entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        body += data
        offset += len(data)
    target.write_bytes(header + bytes(dir_entries) + bytes(body))


def main(out_dir: Path = ICONS) -> int:
    target = out_dir / "app.ico"
    pngs = render_pngs()
    write_ico(pngs, target)
    (out_dir / "app-256.png").write_bytes(pngs[256])
    print(f"wrote {target} ({target.stat().st_size} bytes, {len(pngs)} sizes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
