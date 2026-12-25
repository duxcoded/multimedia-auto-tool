"""Small building blocks shared by every page: cards, headers, segmented control, path picker,
spinner, banner, badge, combo helpers and text formatting."""

from __future__ import annotations

import html
import logging
import math
import os
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFontMetrics,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPen,
    QStandardItemModel,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from mat.core import i18n, theme
from mat.core.i18n import tr

log = logging.getLogger("mat.ui.widgets")

_AUTO_NAME = "_matAutoAccessibleName"


class AccessibleNames(QObject):
    """Application event filter: an icon-only button gets its tooltip as accessible name.

    Screen readers read ``accessibleName`` (falling back to the text). Icon-only buttons (Cancel / Retry /
    Open folder / Remove in a queue row, Open / Clear next to a path) have no text, so they were read as just
    "button". Every such button already has a translated tooltip; mirroring it covers all of them, now and
    later, and follows language switches (setToolTip sends ``ToolTipChange``).
    """

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.ToolTipChange and isinstance(obj, QAbstractButton):
            sync_accessible_name(obj)
        return False


def sync_accessible_name(btn: QAbstractButton) -> None:
    """Name an icon-only button after its tooltip; never override a name set by hand."""
    auto = btn.property(_AUTO_NAME)
    if btn.accessibleName() and btn.accessibleName() != auto:
        return
    name = btn.toolTip() if not btn.text().strip() else ""
    btn.setAccessibleName(name)
    btn.setProperty(_AUTO_NAME, name)


def install_accessible_names(app: QObject) -> None:
    """Install :class:`AccessibleNames` on *app* once."""
    if getattr(app, "_mat_a11y_filter", None) is None:
        app._mat_a11y_filter = AccessibleNames(app)  # type: ignore[attr-defined]
        app.installEventFilter(app._mat_a11y_filter)  # type: ignore[attr-defined]

KEY_ROLE = Qt.ItemDataRole.UserRole + 1
VALUE_ROLE = Qt.ItemDataRole.UserRole

_MONTHS_EN = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# ---- formatting ----------------------------------------------------------------

class _Blank(dict):
    def __missing__(self, key: str) -> str:
        return ""


def tr_safe(key: str, **kw: object) -> str:
    """``tr`` that never leaves ``{placeholder}`` tokens visible when values are unknown."""
    text = tr(key, **kw) if kw else tr(key)
    if "{" in text and "}" in text:
        try:
            text = text.format_map(_Blank(**{k: str(v) for k, v in kw.items()}))
        except (ValueError, IndexError):
            return text
        text = " ".join(text.replace(" .", ".").replace(" :", ":").split())
    return text


def format_size(n: int | float | None) -> str:
    if n is None or n < 0:
        return "—"
    if n < 1024:
        return tr("common.size.bytes", n=int(n))
    for key, div in (("common.size.kb", 1024), ("common.size.mb", 1024**2), ("common.size.gb", 1024**3)):
        if n < div * 1024 or key == "common.size.gb":
            value = n / div
            return tr(key, n=f"{value:.1f}" if value < 100 else f"{value:.0f}")
    return str(n)  # pragma: no cover


def format_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "—"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def format_date(iso: str, lang: str | None = None) -> str:
    """``2026-12-03`` -> vi ``03/12/2026`` / en ``Dec 3, 2026`` (locale independent)."""
    lang = lang or i18n.translator().language
    try:
        y, m, d = (int(p) for p in iso.strip()[:10].split("-"))
    except ValueError:
        return iso
    if lang == "vi":
        return f"{d:02d}/{m:02d}/{y:04d}"
    return f"{_MONTHS_EN[m - 1]} {d}, {y}"


def parse_timecode(text: str) -> float | None:
    """``"90"``, ``"1:30"``, ``"00:01:30.5"`` -> seconds. Empty -> ``None``. Raises ValueError."""
    text = text.strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(text)
    total = 0.0
    for part in parts:
        if not part or float(part) < 0:
            raise ValueError(text)
        total = total * 60 + float(part)
    return total


# ---- OS helpers --------------------------------------------------------------------

def open_path(path: str | Path) -> None:
    """Open a folder / file with the shell."""
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def reveal_file(path: str | Path) -> None:
    """Open Explorer with *path* selected (falls back to opening its folder)."""
    p = Path(path)
    if sys.platform == "win32" and p.exists():
        try:
            subprocess.Popen(["explorer", "/select,", str(p)])  # noqa: S603,S607 - fixed program
            return
        except OSError:
            log.exception("reveal_file failed")
    open_path(p.parent if p.suffix else p)


def open_url(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


# ---- theme helpers -------------------------------------------------------------------

def themed_icon(rel: str, var: str = "fg", size: int = 16) -> QIcon:
    """Tinted icon rendered at 2x so it stays crisp on HiDPI screens."""
    return theme.tinted_icon(rel, theme.manager().color(var, "#808080"), size * 2)


def set_icon(button: QAbstractButton, rel: str, var: str = "fg", size: int = 16) -> None:
    button.setIcon(themed_icon(rel, var, size))
    button.setIconSize(QSize(size, size))


def repolish(widget: QWidget) -> None:
    """Re-apply the stylesheet after a dynamic property change."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_prop(widget: QWidget, name: str, value: Any) -> None:
    if widget.property(name) != value:
        widget.setProperty(name, value)
        repolish(widget)


# ---- combo helpers ---------------------------------------------------------------------

def fill_combo(combo: QComboBox, items: Iterable[tuple[str, str | None, str | None]]) -> None:
    """Fill with ``(value, i18n_key, fixed_text)``. Text is ``tr(key)`` or the fixed text."""
    combo.blockSignals(True)
    combo.clear()
    for value, key, fixed in items:
        combo.addItem(tr(key) if key else (fixed or value), value)
        combo.setItemData(combo.count() - 1, key, KEY_ROLE)
    combo.blockSignals(False)


def retranslate_combo(combo: QComboBox) -> None:
    for i in range(combo.count()):
        key = combo.itemData(i, KEY_ROLE)
        if key:
            combo.setItemText(i, tr(key))


def combo_value(combo: QComboBox) -> str:
    value = combo.currentData(VALUE_ROLE)
    return "" if value is None else str(value)


def set_combo_value(combo: QComboBox, value: str) -> bool:
    idx = combo.findData(value, VALUE_ROLE)
    if idx >= 0:
        combo.setCurrentIndex(idx)
        return True
    return False


def set_combo_enabled_values(combo: QComboBox, allowed: Sequence[str] | None) -> None:
    """Grey out items whose value is not in *allowed* (``None`` = all enabled)."""
    model = combo.model()
    if not isinstance(model, QStandardItemModel):
        return
    for i in range(combo.count()):
        item = model.item(i)
        if item is not None:
            item.setEnabled(allowed is None or combo.itemData(i, VALUE_ROLE) in allowed)


# ---- widgets ------------------------------------------------------------------------------

def plain_tooltip(text: str, wrap: bool = False) -> str:
    """Tooltip that shows *text* literally: Qt guesses the format of a tooltip and has no switch for it, so a text
    with a "<" is escaped. *wrap*: break long lines (Qt only does so in HTML)."""
    if text and (wrap or "<" in text):
        return f"<qt>{html.escape(text).replace(chr(10), '<br>')}</qt>"
    return text


class PlainLabel(QLabel):
    """Label whose text and tooltip are always shown literally, never as HTML.

    Every label with a text is one: names of files and videos, texts of web pages and error output end up in most of
    them. The rare label that wants a link is an ordinary ``QLabel`` with ``setTextFormat(RichText)`` and a text made
    here; one that only shows a picture is an ordinary ``QLabel`` too."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        super().setTextFormat(Qt.TextFormat.PlainText)
        super().setText(text)

    def setToolTip(self, text: str) -> None:  # noqa: N802
        super().setToolTip(plain_tooltip(text))


class Card(QFrame):
    """Rounded panel with an optional title row (title + right-aligned header widgets)."""

    def __init__(self, title_key: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.setProperty("card", True)
        self._title_key = title_key
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 18)
        outer.setSpacing(12)
        self.header = QHBoxLayout()
        self.header.setSpacing(8)
        self.title = PlainLabel(parent=self)
        self.title.setObjectName("cardTitle")
        self.header.addWidget(self.title)
        self.header.addStretch(1)
        if title_key:
            outer.addLayout(self.header)
        else:
            self.title.hide()
        self.body = QVBoxLayout()
        self.body.setSpacing(12)
        outer.addLayout(self.body)
        self.retranslate()

    def retranslate(self) -> None:
        if self._title_key:
            self.title.setText(tr(self._title_key))


class PageHeader(QWidget):
    def __init__(self, title_key: str, subtitle_key: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._title_key = title_key
        self._subtitle_key = subtitle_key
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 4)
        lay.setSpacing(2)
        self.title = PlainLabel(parent=self)
        self.title.setObjectName("pageTitle")
        lay.addWidget(self.title)
        self.subtitle = PlainLabel(parent=self)
        self.subtitle.setObjectName("pageSubtitle")
        self.subtitle.setWordWrap(True)
        lay.addWidget(self.subtitle)
        self.subtitle.setVisible(bool(subtitle_key))
        self.retranslate()

    def retranslate(self) -> None:
        self.title.setText(tr(self._title_key))
        if self._subtitle_key:
            self.subtitle.setText(tr(self._subtitle_key))


class FieldLabel(PlainLabel):
    """Left-column form label."""

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.key = key
        self.setObjectName("fieldLabel")
        self.retranslate()

    def retranslate(self) -> None:
        self.setText(tr(self.key))


class SegmentedControl(QWidget):
    """Row of exclusive toggle buttons (``Video | Audio``, ``Light | Dark | Auto``)."""

    changed = Signal(str)

    def __init__(self, items: Sequence[tuple[str, str, str | None]], parent: QWidget | None = None) -> None:
        """*items*: ``(value, i18n_key, icon_rel)``."""
        super().__init__(parent)
        self.setObjectName("segmented")
        self._items = list(items)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        last = len(self._items) - 1
        for i, (value, _key, _icon) in enumerate(self._items):
            btn = QPushButton(self)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("segment", "first" if i == 0 else "last" if i == last else "middle")
            btn.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            self._group.addButton(btn)
            self._buttons[value] = btn
            lay.addWidget(btn)
            btn.toggled.connect(self._on_toggled)
        if self._items:
            self._buttons[self._items[0][0]].setChecked(True)
        self.retranslate()
        self.on_theme_changed()

    def button(self, value: str) -> QPushButton:
        return self._buttons[value]

    def value(self) -> str:
        for value, btn in self._buttons.items():
            if btn.isChecked():
                return value
        return ""

    def set_value(self, value: str, emit: bool = False) -> None:
        btn = self._buttons.get(value)
        if btn is None:
            return
        if not emit:
            self.blockSignals(True)
        btn.setChecked(True)
        if not emit:
            self.blockSignals(False)

    def _on_toggled(self, checked: bool) -> None:
        if checked:
            self.on_theme_changed()
            self.changed.emit(self.value())

    def retranslate(self) -> None:
        for value, key, _icon in self._items:
            self._buttons[value].setText(tr(key))

    def on_theme_changed(self, *_: object) -> None:
        for value, _key, icon in self._items:
            if icon:
                btn = self._buttons[value]
                set_icon(btn, icon, "accent_fg" if btn.isChecked() else "fg_muted", 16)


class Spinner(QWidget):
    """Small indeterminate busy indicator (rotating arc); hidden while stopped."""

    def __init__(self, size: int = 18, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def start(self) -> None:
        self.show()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    @property
    def spinning(self) -> bool:
        return self._timer.isActive()

    def _tick(self) -> None:
        self._angle = (self._angle + 30) % 360
        self.update()

    def paintEvent(self, _event: object) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        pen_w = max(2.0, w / 8)
        rect = QRectF(pen_w / 2, pen_w / 2, w - pen_w, w - pen_w)
        track = theme.manager().color("progress_bg", "#cccccc")
        pen = QPen(track, pen_w)
        p.setPen(pen)
        p.drawEllipse(rect)
        pen.setColor(theme.manager().color("accent", "#2f7bf5"))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(rect, -self._angle * 16, 100 * 16)
        p.end()


class Banner(QFrame):
    """Inline message strip (info / warning / error) with an optional action button."""

    action_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("banner")
        self.setProperty("level", "warning")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 8, 8)
        lay.setSpacing(10)
        self.icon = QLabel(self)
        self.icon.setFixedSize(18, 18)
        lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        self.text = PlainLabel(parent=self)
        self.text.setObjectName("bannerText")
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.text, 1)
        self.button = QPushButton(self)
        self.button.setObjectName("bannerButton")
        self.button.hide()
        self.button.clicked.connect(self.action_clicked)
        lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

    def show_message(self, text: str, level: str = "warning", action: str | None = None) -> None:
        set_prop(self, "level", level)
        self.text.setText(text)
        self.button.setVisible(bool(action))
        if action:
            self.button.setText(action)
        self._paint_icon()
        self.show()

    def _paint_icon(self) -> None:
        level = self.property("level") or "warning"
        rel = {"info": "icons/info.svg", "success": "icons/check_circle.svg"}.get(level, "icons/alert.svg")
        var = {"info": "accent", "success": "success", "error": "danger"}.get(level, "warning")
        self.icon.setPixmap(themed_icon(rel, var, 18).pixmap(18, 18))

    def on_theme_changed(self, *_: object) -> None:
        self._paint_icon()


class Badge(PlainLabel):
    """Small rounded pill (``Lossless``, ``Hi-Res``, counts)."""

    def __init__(self, kind: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.setObjectName("badge")
        self.setProperty("kind", kind)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set_kind(self, kind: str) -> None:
        set_prop(self, "kind", kind)


class InfoTip(QLabel):
    """``(i)`` icon that shows a tooltip on hover."""

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.setFixedSize(18, 18)
        self.setCursor(Qt.CursorShape.WhatsThisCursor)
        self.retranslate()
        self.on_theme_changed()

    def retranslate(self) -> None:
        self.setToolTip(tr(self.key))

    def on_theme_changed(self, *_: object) -> None:
        self.setPixmap(themed_icon("icons/info.svg", "fg_muted", 16).pixmap(16, 16))


class ElidedLabel(PlainLabel):
    """Single-line label that elides the middle/end of long text instead of growing."""

    def __init__(self, text: str = "", mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self._full = text
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)
        self._refresh()

    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self._full = text
        self._refresh()

    def full_text(self) -> str:
        return self._full

    # Width hints never follow the text: a 300-character file name must not widen the window.
    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.minimumWidth(), super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.minimumWidth(), super().minimumSizeHint().height())

    def resizeEvent(self, event: object) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refresh()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - stylesheet fonts arrive late
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._refresh()

    def _refresh(self) -> None:
        fm = QFontMetrics(self.font())
        shown = fm.elidedText(self._full, self._mode, max(10, self.width()))
        super().setText(shown)
        self.setToolTip(self._full if shown != self._full else "")


class ClampedLabel(PlainLabel):
    """Word-wrapped label limited to *max_lines*; the last visible line ends in an ellipsis.

    The height always matches the lines shown (never a half-cut line) and the width hint is 0, so
    long titles cannot widen their parent. The full text is in the tooltip when it is cut.
    """

    def __init__(self, text: str = "", max_lines: int = 2, parent: QWidget | None = None, *,
                 max_width: int | None = None) -> None:
        super().__init__(parent=parent)
        self._full = text
        self._max_lines = max(1, max_lines)
        self._max_width = max_width  # set: width hint = text width up to this (toasts); else 0
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.setSizePolicy(QSizePolicy.Policy.Ignored if max_width is None else QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(40)
        self._lines: list[str] = []
        self._refresh()

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text
        self._refresh()

    def full_text(self) -> str:
        return self._full

    def shown_lines(self) -> list[str]:
        return list(self._lines)

    def _hint_width(self) -> int:
        if self._max_width is None:
            return self.minimumWidth()
        m = self.contentsMargins()
        natural = QFontMetrics(self.font()).horizontalAdvance(" ".join(self._full.split())) + 2
        return max(self.minimumWidth(), min(self._max_width, natural + m.left() + m.right()))

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._hint_width(), self._height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._hint_width(), self._height())

    def resizeEvent(self, event: object) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refresh()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._refresh()

    def refresh(self) -> None:
        """Re-wrap for the current width (call after resizing a hidden label)."""
        self._refresh()

    def _height(self) -> int:
        m = self.contentsMargins()
        # QFontMetricsF + ceil: the integer lineSpacing() is rounded down per line at 125/150 % scaling, so the
        # last of 3 lines lost its bottom pixels (QA round 2, n2).
        lines = max(1, len(self._lines))
        return math.ceil(QFontMetricsF(self.font()).lineSpacing() * lines) + 1 + m.top() + m.bottom()

    def _refresh(self) -> None:
        fm = QFontMetrics(self.font())
        width = max(10, self.contentsRect().width())
        layout = QTextLayout(self._full, self.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        spans: list[tuple[int, int]] = []
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            spans.append((line.textStart(), line.textLength()))
        layout.endLayout()
        lines = [self._full[s:s + n].strip() for s, n in spans[: self._max_lines]]
        cut = len(spans) > self._max_lines
        if cut:
            start = spans[self._max_lines - 1][0]
            rest = " ".join(self._full[start:].split())
            lines[-1] = fm.elidedText(rest, Qt.TextElideMode.ElideRight, width)
        old_height = self._height()
        self._lines = lines
        super().setText("\n".join(lines))
        self.setToolTip(self._full if cut else "")
        if self._height() != old_height:
            self.updateGeometry()


class PathPicker(QWidget):
    """Path line edit + ``Change`` (+ ``Open`` / ``Clear``) buttons.

    ``mode``: ``"dir"`` or ``"file"``. Emits ``changed(str)`` after the user picks/clears.
    """

    changed = Signal(str)

    def __init__(self, mode: str = "dir", *, placeholder_key: str | None = None, file_filter_key: str | None = None,
                 show_open: bool = True, show_clear: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.mode = mode
        self._placeholder_key = placeholder_key
        self._filter_key = file_filter_key
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.edit = QLineEdit(self)
        self.edit.setObjectName("pathEdit")
        self.edit.editingFinished.connect(self._on_edited)
        lay.addWidget(self.edit, 1)
        self.btn_change = QPushButton(self)
        self.btn_change.clicked.connect(self._pick)
        lay.addWidget(self.btn_change)
        self.btn_open = QToolButton(self)
        self.btn_open.clicked.connect(self._open)
        self.btn_open.setVisible(show_open)
        lay.addWidget(self.btn_open)
        self.btn_clear = QToolButton(self)
        self.btn_clear.clicked.connect(self.clear)
        self._show_clear = show_clear  # the clear button only appears while a path is set
        self.btn_clear.setVisible(False)
        lay.addWidget(self.btn_clear)
        self.retranslate()
        self.on_theme_changed()

    def path(self) -> str:
        return self.edit.text().strip()

    def set_path(self, value: str) -> None:
        self.edit.setText(value or "")
        self._sync_buttons()

    def clear(self) -> None:
        if self.edit.text():
            self.edit.clear()
            self._sync_buttons()
            self.changed.emit("")

    def _on_edited(self) -> None:
        self._sync_buttons()
        self.changed.emit(self.path())

    def _sync_buttons(self) -> None:
        self.btn_clear.setVisible(self._show_clear and bool(self.path()))

    def _pick(self) -> None:
        start = self.path() or str(Path.home())
        if self.mode == "dir":
            chosen = QFileDialog.getExistingDirectory(self, tr("common.choose_folder"), start)
        else:
            flt = tr(self._filter_key) if self._filter_key else ""
            chosen, _ = QFileDialog.getOpenFileName(self, tr("common.choose_file"), start, flt)
        if chosen:
            self.set_path(os.path.normpath(chosen))
            self.changed.emit(self.path())

    def _open(self) -> None:
        target = self.path()
        if not target:
            return
        p = Path(target)
        if self.mode == "dir":
            try:
                p.mkdir(parents=True, exist_ok=True)
            except OSError:
                log.warning("cannot create %s", p)
            open_path(p)
        else:
            reveal_file(p)

    def retranslate(self) -> None:
        self.btn_change.setText(tr("common.change") if self.mode == "dir" else tr("common.browse"))
        self.btn_open.setToolTip(tr("common.open_folder"))
        self.btn_clear.setToolTip(tr("common.clear"))
        if self._placeholder_key:
            self.edit.setPlaceholderText(tr(self._placeholder_key))

    def on_theme_changed(self, *_: object) -> None:
        set_icon(self.btn_open, "icons/folder_open.svg", "fg", 16)
        set_icon(self.btn_clear, "icons/close.svg", "fg_muted", 14)


class FlowLayout(QLayout):
    """Left-to-right layout that wraps onto new rows (chips, tags); height follows the width."""

    def __init__(self, parent: QWidget | None = None, h_spacing: int = 8, v_spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h = h_spacing
        self._v = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802 - Qt naming
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _arrange(self, rect: QRect, move: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, row_h = area.x(), area.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            if x > area.x() and x + hint.width() > area.right() + 1:
                x, y, row_h = area.x(), y + row_h + self._v, 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._h
            row_h = max(row_h, hint.height())
        return y + row_h - rect.y() + m.bottom()


def hline(parent: QWidget | None = None) -> QFrame:
    line = QFrame(parent)
    line.setObjectName("separator")
    line.setFixedHeight(1)
    return line


def cover_pixmap(source: Any, width: int, height: int, radius: float, dpr: float = 1.0) -> Any:
    """Scale *source* (QPixmap) to cover ``width x height`` and clip to a rounded rect."""
    from PySide6.QtGui import QPainterPath, QPixmap

    w, h = int(width * dpr), int(height * dpr)
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    if source is None or source.isNull():
        return out
    scaled = source.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
    x = (scaled.width() - w) / 2
    y = (scaled.height() - h) / 2
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), radius * dpr, radius * dpr)
    p.setClipPath(path)
    p.drawPixmap(QPointF(-x, -y), scaled)
    p.end()
    out.setDevicePixelRatio(dpr)
    return out


def placeholder_pixmap(width: int, height: int, radius: float, icon_rel: str, dpr: float = 1.0) -> Any:
    """Neutral rounded tile with a centered icon (thumbnail not available yet)."""
    from PySide6.QtGui import QPainterPath, QPixmap

    w, h = int(width * dpr), int(height * dpr)
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), radius * dpr, radius * dpr)
    p.fillPath(path, QColor(theme.manager().color("thumb_bg", "#e2e6ec")))
    size = int(min(w, h) * 0.45)
    icon = themed_icon(icon_rel, "fg_muted", max(8, int(size / dpr)))
    pix = icon.pixmap(size, size)
    p.drawPixmap(int((w - size) / 2), int((h - size) / 2), size, size, pix)
    p.end()
    out.setDevicePixelRatio(dpr)
    return out
