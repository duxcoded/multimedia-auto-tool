"""Light / Dark / Auto theming via QSS.

Files (``resources/styles/``):
* ``light.qss`` / ``dark.qss`` - start with a variable block ``@name: value;`` (one per line)
  followed by optional theme-specific rules.
* ``common.qss`` - the shared stylesheet, referencing ``@name`` tokens.

:class:`ThemeManager` merges them (variables substituted into both files) and applies the
result with ``QApplication.setStyleSheet``. ``auto`` follows
``QApplication.styleHints().colorScheme()`` and re-applies on ``colorSchemeChanged``.
Widgets needing theme-aware icons connect to ``themeChanged(str)`` (``"light"``/``"dark"``).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from mat.core import paths

log = logging.getLogger("mat.theme")

MODES = ("auto", "light", "dark")
_VAR_DEF = re.compile(r"^\s*@([A-Za-z_][\w-]*)\s*:\s*([^;]+);\s*$", re.MULTILINE)
_VAR_USE = re.compile(r"@([A-Za-z_][\w-]*)")


def parse_variables(qss: str) -> tuple[dict[str, str], str]:
    """Split ``@name: value;`` definitions out of *qss*. Returns ``(vars, remaining_qss)``."""
    variables = {m.group(1): m.group(2).strip() for m in _VAR_DEF.finditer(qss)}
    remaining = _VAR_DEF.sub("", qss)
    return variables, remaining


def substitute(qss: str, variables: dict[str, str]) -> str:
    """Replace every ``@name`` in *qss*; unknown names are logged and left as-is."""

    def repl(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in variables:
            return variables[name]
        log.warning("theme: unknown variable @%s", name)
        return m.group(0)

    return _VAR_USE.sub(repl, qss)


def build_stylesheet(effective: str, root: Path | None = None) -> tuple[str, dict[str, str]]:
    """Return ``(stylesheet, variables)`` for ``effective`` in ``("light", "dark")``."""
    root = root or paths.resource("styles")
    theme_src = _read(root / f"{effective}.qss")
    common_src = _read(root / "common.qss")
    variables, theme_rules = parse_variables(theme_src)
    sheet = substitute(common_src + "\n" + theme_rules, variables)
    return sheet, variables


def _read(path: Path) -> str:
    try:
        return path.read_text("utf-8")
    except OSError as exc:
        log.error("theme: cannot read %s: %s", path, exc)
        return ""


def system_scheme() -> str:
    """``"dark"`` or ``"light"`` according to the OS, defaulting to light."""
    app = QApplication.instance()
    if app is None:
        return "light"
    try:
        scheme = app.styleHints().colorScheme()
    except AttributeError:  # very old Qt
        return "light"
    return "dark" if scheme == Qt.ColorScheme.Dark else "light"


class ThemeManager(QObject):
    """Applies and tracks the theme. Use the :func:`manager` singleton."""

    themeChanged = Signal(str)  # effective theme: "light" | "dark"

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._mode = "auto"
        self._effective = ""
        self._variables: dict[str, str] = {}
        self._hooked = False

    @property
    def mode(self) -> str:
        """Requested mode: ``auto|light|dark``."""
        return self._mode

    @property
    def effective(self) -> str:
        """What is actually shown: ``light|dark``."""
        return self._effective or system_scheme()

    @property
    def variables(self) -> dict[str, str]:
        """Color variables of the active theme (e.g. ``variables["accent"]``)."""
        return dict(self._variables)

    def color(self, name: str, default: str = "#000000") -> QColor:
        return QColor(self._variables.get(name, default))

    def apply(self, mode: str) -> None:
        """Set *mode* and (re)apply the stylesheet to the running QApplication."""
        if mode not in MODES:
            log.warning("theme: unknown mode %r, using auto", mode)
            mode = "auto"
        self._mode = mode
        self._hook_system()
        self._force_qt_scheme(mode)
        self._reapply()

    # -- internals -------------------------------------------------------------
    def _reapply(self) -> None:
        app = QApplication.instance()
        if app is None:
            log.debug("theme: no QApplication yet, deferring")
            return
        effective = self._mode if self._mode != "auto" else system_scheme()
        sheet, variables = build_stylesheet(effective)
        self._variables = variables
        app.setStyleSheet(sheet)
        changed = effective != self._effective
        self._effective = effective
        log.info("theme: applied %s (mode=%s, %d vars)", effective, self._mode, len(variables))
        if changed:
            self.themeChanged.emit(effective)

    def _hook_system(self) -> None:
        app = QApplication.instance()
        if self._hooked or app is None:
            return
        try:
            app.styleHints().colorSchemeChanged.connect(self._on_system_changed)
            self._hooked = True
        except AttributeError:
            log.debug("theme: colorSchemeChanged not available")

    def _on_system_changed(self, *_: object) -> None:
        if self._mode == "auto":
            log.info("theme: system color scheme changed")
            self._reapply()

    @staticmethod
    def _force_qt_scheme(mode: str) -> None:
        """Make Qt's own palette (menus, tooltips, dialogs) follow the chosen mode."""
        app = QApplication.instance()
        if app is None:
            return
        hints = app.styleHints()
        try:
            if mode == "auto":
                hints.unsetColorScheme()
            else:
                hints.setColorScheme(Qt.ColorScheme.Dark if mode == "dark" else Qt.ColorScheme.Light)
        except AttributeError:
            pass


_instance: ThemeManager | None = None


def manager() -> ThemeManager:
    global _instance
    if _instance is None:
        _instance = ThemeManager()
    return _instance


def apply(mode: str) -> None:
    """Shortcut for ``manager().apply(mode)``."""
    manager().apply(mode)


# ---- icons -------------------------------------------------------------------

def tinted_icon(relpath: str, color: QColor | str, size: int = 20) -> QIcon:
    """Load an SVG resource and tint every opaque pixel with *color*.

    SVGs should be drawn in a single solid color; the shape is kept, the color replaced.
    Typical use: ``tinted_icon("icons/download.svg", manager().color("sidebar_fg"))``.
    """
    pix = QPixmap(str(paths.resource(relpath)))
    if pix.isNull():
        log.warning("theme: icon not found %s", relpath)
        return QIcon()
    if pix.width() != size:
        pix = pix.scaledToWidth(size, Qt.TransformationMode.SmoothTransformation)
    tinted = QPixmap(pix.size())
    tinted.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tinted)
    painter.drawPixmap(0, 0, pix)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(tinted.rect(), QColor(color))
    painter.end()
    return QIcon(tinted)
