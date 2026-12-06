"""Render ``resources/icons/app.svg`` to ``app.ico`` (16..256 px).

Uses QtSvg for rasterising. Writes the ICO with Pillow when it is installed, otherwise with a
small pure-Python writer (PNG-compressed ICO entries, supported since Windows Vista).

    python scripts/make_icon.py
"""

from __future__ import annotations

import io
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "src" / "mat" / "resources" / "icons"
SIZES = (256, 128, 64, 48, 32, 24, 16)


def render_pngs(svg: Path, sizes: tuple[int, ...]) -> dict[int, bytes]:
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    app = QGuiApplication.instance() or QGuiApplication([sys.argv[0], "-platform", "offscreen"])
    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        raise SystemExit(f"invalid SVG: {svg}")
    out: dict[int, bytes] = {}
    for size in sizes:
        img = QImage(size, size, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter)
        painter.end()
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        out[size] = bytes(buf.data())
    del app
    return out


def write_ico_pillow(pngs: dict[int, bytes], target: Path) -> bool:
    try:
        from PIL import Image
    except ImportError:
        return False
    largest = Image.open(io.BytesIO(pngs[max(pngs)]))
    largest.save(target, format="ICO", sizes=[(s, s) for s in sorted(pngs)])
    return True


def write_ico_pure(pngs: dict[int, bytes], target: Path) -> None:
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


def main() -> int:
    svg = ICONS / "app.svg"
    target = ICONS / "app.ico"
    pngs = render_pngs(svg, SIZES)
    if write_ico_pillow(pngs, target):
        how = "Pillow"
    else:
        write_ico_pure(pngs, target)
        how = "pure-python"
    print(f"wrote {target} ({target.stat().st_size} bytes, {len(pngs)} sizes, {how})")
    (ICONS / "app-256.png").write_bytes(pngs[256])
    return 0


if __name__ == "__main__":
    sys.exit(main())
