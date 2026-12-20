"""App logo: the right drawing for each size.

The logo has several drawings, because small sizes need thicker strokes and no circled 6. A size is
always rendered from its own drawing, never scaled down from a larger picture. ``scripts/make_icon.py``
uses the same table for ``app.ico``.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QLabel, QWidget

from mat.core import paths

log = logging.getLogger("mat.ui.logo")

# (largest size in real pixels, drawing); sizes above the last limit use FULL_DRAWING.
# 16 and 32 px share one drawing (16 px grid), 24 px has its own.
DRAWINGS = (
    (20, "icons/app-small.svg"),
    (28, "icons/app-24.svg"),
    (36, "icons/app-small.svg"),
    (95, "icons/app-48.svg"),
)
FULL_DRAWING = "icons/app.svg"  # with the circled 6, unreadable below 96 px


def drawing_for(px: int) -> str:
    """Resource path of the drawing for a logo that is ``px`` real pixels wide."""
    return next((rel for limit, rel in DRAWINGS if px <= limit), FULL_DRAWING)


def render_logo(px: int) -> QImage:
    """The logo at ``px`` x ``px`` real pixels, on a transparent background."""
    svg = paths.resource(drawing_for(px))
    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        raise ValueError(f"invalid SVG: {svg}")
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return img


class LogoLabel(QLabel):
    """Shows the logo at ``size`` logical pixels and follows the display scaling of its screen."""

    def __init__(self, size: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self._px = 0  # real pixels of the current picture; pixmap() returns a copy scaled by Qt
        self.setFixedSize(size, size)
        self._refresh()

    def event(self, e: QEvent) -> bool:
        if e.type() in (QEvent.Type.DevicePixelRatioChange, QEvent.Type.Show):
            self._refresh()
        return super().event(e)

    def _refresh(self) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        px = round(self._size * dpr)
        if px == self._px:
            return
        self._px = px
        try:
            pix = QPixmap.fromImage(render_logo(px))
        except ValueError as exc:  # a damaged installation must still start
            log.warning("logo not shown: %s", exc)
            self.clear()
            return
        pix.setDevicePixelRatio(dpr)
        self.setPixmap(pix)
