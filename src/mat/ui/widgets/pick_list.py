"""List of the videos found on a web page: the user ticks the ones to download.

:class:`PickList` shows ``MediaInfo.picks`` (already ordered by the core) as one row each: tick box, picture,
title, ``length · resolution · host`` and a "May be an ad" badge. Rows that cannot be downloaded (live, DRM, not
to be told apart from another one) stay visible but cannot be ticked, with the reason in the row. At most
:data:`~mat.core.pagepick.MAX_SELECTED` rows can be ticked at once.

Every text and picture here comes from an unknown web page:

* texts are plain text, tooltips are escaped (Qt would render ``<img src=...>`` in both), hosts are ASCII;
* pictures arrive as bytes and are never fetched: PNG / JPEG / WebP / GIF only, with size limits checked before
  decoding, decoded in a worker thread. Anything else shows the video icon.

A long list appears in steps so that the window never stands still: the rows in view at once, the others a few at a
time, then the pictures.

Keyboard: the list is one Tab stop; Up / Down / Home / End / Page Up / Page Down move, Space ticks.
"""

from __future__ import annotations

import logging
import struct
import time
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import QFocusEvent, QImage, QKeyEvent, QPainter, QPaintEvent, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QVBoxLayout,
    QWidget,
)

from mat.core import theme
from mat.core.i18n import tr
from mat.core.pagepick import MAX_IMAGE, MAX_SELECTED, lock, preset
from mat.ui.widgets.common import (
    Badge,
    Banner,
    ElidedLabel,
    PlainLabel,
    cover_pixmap,
    format_duration,
    placeholder_pixmap,
    plain_tooltip,
    set_prop,
)
from mat.ui.workers import Task

log = logging.getLogger("mat.ui.pick_list")

MAX_VISIBLE = 5  # rows before the list scrolls
THUMB_W, THUMB_H = 72, 40
PICTURE_W, PICTURE_H = 288, 160  # decoded size, enough for the preview at 200 % scaling
MAX_PICTURE_PIXELS = 16_000_000
HOST_CHARS = 40  # longer hosts lose their left part: the right one says whose site it is
BOX = 18  # tick box
PAD = 12
PAGE_STEP = MAX_VISIBLE
FIRST_ROWS = MAX_VISIBLE + 1  # made at once: all that is in view
STEP_SECONDS = 0.01  # then rows for this long (Qt needs about as much again to show them), and back to the window
PICTURE_PAUSE = 0.03  # Qt decodes with Python's lock held: the UI thread needs a turn after every picture


# ---- untrusted text and pictures ---------------------------------------------------------

def one_line(text: Any) -> str:
    return " ".join(text.split()) if isinstance(text, str) else ""


def host_text(host: Any) -> str:
    """ASCII form of a host: a name in look-alike letters must not pass for a well-known site."""
    name = one_line(host)
    if name.isascii():
        return name
    try:
        return name.encode("idna").decode("ascii")
    except UnicodeError:
        return ""


def _picture_format(data: bytes) -> str | None:
    """Format from the first bytes; ``None`` for anything not allowed (SVG, BMP, HTML...)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    return None


def _picture_size(data: bytes, fmt: str) -> tuple[int, int]:
    """Pixels from the header, (0, 0) when unreadable: a small file can unpack to gigabytes.

    Not ``QImageReader.size()``: it needs a device made in Python, and Qt calls such a device back while it holds a
    lock the UI thread waits for with the GIL held (any icon being loaded). In a worker thread that hangs the app."""
    if fmt == "png":
        return struct.unpack(">II", data[16:24]) if data[12:16] == b"IHDR" and len(data) >= 24 else (0, 0)
    if fmt == "gif":
        return struct.unpack("<HH", data[6:10]) if len(data) >= 10 else (0, 0)
    if fmt == "webp":
        if len(data) < 30:
            return 0, 0
        if data[12:16] == b"VP8X":
            return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
        if data[12:16] == b"VP8L" and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
        if data[12:16] == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
        return 0, 0
    pos = 2  # JPEG: walk the segments up to the frame header
    while (pos := data.find(b"\xff", pos)) != -1:
        while data[pos:pos + 1] == b"\xff":
            pos += 1
        marker = data[pos:pos + 1]
        pos += 1
        if not marker or marker == b"\xda":  # picture data before any frame header
            break
        if marker[0] in (0x00, 0x01) or 0xD0 <= marker[0] <= 0xD8:  # no length
            continue
        if 0xC0 <= marker[0] <= 0xCF and marker[0] not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[pos + 3:pos + 7]) if len(data) >= pos + 7 else (0, 0)
            return width, height
        pos += max(2, int.from_bytes(data[pos:pos + 2], "big"))
    return 0, 0


def decode_picture(data: Any) -> QImage | None:
    """Untrusted bytes -> small image of the size used here, or ``None``. Safe in a worker thread."""
    if not isinstance(data, bytes) or len(data) > MAX_IMAGE:
        return None
    fmt = _picture_format(data)
    if fmt is None:
        return None
    width, height = _picture_size(data, fmt)
    if width < 1 or height < 1 or width * height > MAX_PICTURE_PIXELS:
        return None
    image = QImage.fromData(data, fmt)
    if image.isNull():
        return None
    w, h = image.width(), image.height()
    crop_w, crop_h = min(w, max(1, h * PICTURE_W // PICTURE_H)), min(h, max(1, w * PICTURE_H // PICTURE_W))
    image = image.copy((w - crop_w) // 2, (h - crop_h) // 2, crop_w, crop_h)
    return image.scaled(PICTURE_W, PICTURE_H, Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)


# ---- pick helpers -------------------------------------------------------------------------

def lock_key(pick: Any) -> str:
    """i18n key of why *pick* cannot be downloaded, "" when it can."""
    reason = lock(pick)
    return f"download.pick_locked_{reason}" if reason else ""


def duration_text(pick: Any) -> str:
    if pick.live:
        return tr("download.pick_live_now")
    return format_duration(pick.duration) if pick.duration else tr("download.pick_unknown_duration")


def resolution_text(pick: Any) -> str:
    if pick.width and pick.height:
        return f"{pick.width}×{pick.height}"
    return f"{pick.height}p" if pick.height else tr("download.pick_unknown_resolution")


def facts(pick: Any) -> list[str]:
    """Length and resolution; of several videos in one row only how many: the rest is true for one of them."""
    if pick.count > 1:
        return [tr("download.info_multi_video", count=pick.count)]
    return [duration_text(pick), resolution_text(pick)]


def title_text(pick: Any) -> str:
    return one_line(pick.title) or tr("download.pick_untitled")


class _RowLabel(ElidedLabel):
    """One text of a row. The mouse goes to the row, which has the full tooltip."""

    def __init__(self, name: str, parent: QWidget) -> None:
        super().__init__("", parent=parent)
        self.setObjectName(name)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)


# =============================================================================================
# Row
# =============================================================================================


class PickRow(QCheckBox):
    """One video. A real check box (role, state and Space key for free) drawn as a row."""

    step = Signal(object, int)  # (row, delta) - arrow keys
    focused = Signal(object, bool)  # (row, came by keyboard)
    changed = Signal(object)  # ticked or unticked

    _STEPS = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1, Qt.Key.Key_PageUp: -PAGE_STEP, Qt.Key.Key_PageDown: PAGE_STEP,
              Qt.Key.Key_Home: -10_000, Qt.Key.Key_End: 10_000}

    def __init__(self, pick: Any, show_file: bool, icon: Callable[[float], QPixmap],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.pick = pick
        self._icon = icon  # shown without a picture; one for all rows, it takes long to draw
        self.lock = lock_key(pick)
        self.blocked = False  # the limit is reached and this row is not ticked
        self._show_file = show_file
        self._picture: QPixmap | None = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

        root = QHBoxLayout(self)
        root.setContentsMargins(PAD + BOX + PAD, 8, PAD, 8)
        root.setSpacing(PAD)
        self.thumb = QLabel(self)
        self.thumb.setFixedSize(THUMB_W, THUMB_H)
        self.thumb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        root.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignVCenter)
        mid = QVBoxLayout()
        mid.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.title_label = _RowLabel("rowName", self)
        top.addWidget(self.title_label, 1)
        self.ad_badge = Badge("warning", self)
        self.ad_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.ad_badge.setVisible(bool(pick.suspected))
        top.addWidget(self.ad_badge)
        mid.addLayout(top)
        self.meta_label = _RowLabel("rowMeta", self)
        mid.addWidget(self.meta_label)
        self.lock_label = _RowLabel("hintLabel", self)
        set_prop(self.lock_label, "status", "warning")
        self.lock_label.setVisible(bool(self.lock))
        mid.addWidget(self.lock_label)
        root.addLayout(mid, 1)
        if self.lock:
            set_prop(self.title_label, "role", "muted")
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggled.connect(self._on_toggled)
        self.retranslate()
        self.repaint_thumb()

    # ---- state ----------------------------------------------------------------------------
    @property
    def key(self) -> str:
        return self.pick.key

    def _on_toggled(self, _checked: bool) -> None:
        self.changed.emit(self)

    def untick(self) -> None:
        """Take back a tick that is not allowed. Assistive tools toggle without a click, so it comes here late."""
        self.blockSignals(True)
        self.setChecked(False)
        self.blockSignals(False)

    def set_blocked(self, blocked: bool) -> None:
        if blocked != self.blocked:
            self.blocked = blocked
            self._update_accessible()
            self.update()

    def set_picture(self, pixmap: QPixmap | None) -> None:
        self._picture = pixmap
        self.repaint_thumb()

    # ---- text -----------------------------------------------------------------------------
    def retranslate(self) -> None:
        host = host_text(self.pick.host)
        short = f"…{host[-HOST_CHARS:]}" if len(host) > HOST_CHARS else host
        parts = [*facts(self.pick), short or tr("download.pick_unknown_host")]
        file = one_line(self.pick.file) if self.pick.count == 1 else ""
        if self._show_file and file:
            parts.append(file)
        self.title_label.setText(title_text(self.pick))
        self.meta_label.setText("  ·  ".join(parts))
        self.ad_badge.setText(tr("download.pick_ad"))
        reason = tr(self.lock) if self.lock else ""
        self.lock_label.setText(reason)
        lines = [t for t in (title_text(self.pick), file, host, reason) if t]
        self.setToolTip(plain_tooltip("\n".join(lines), wrap=True))
        self._update_accessible()

    def _update_accessible(self) -> None:
        """Everything the row shows goes into the name: not every screen reader reads the description."""
        parts = [title_text(self.pick), *facts(self.pick),
                 host_text(self.pick.host) or tr("download.pick_unknown_host")]
        if self._show_file and self.pick.count == 1:
            parts.append(one_line(self.pick.file))
        if self.pick.suspected:
            parts.append(tr("download.pick_ad"))
        if self.lock:
            parts.append(tr(self.lock))
        elif self.blocked:
            parts.append(tr("download.pick_limit", max=MAX_SELECTED))
        self.setAccessibleName(", ".join(p for p in parts if p))
        self.setAccessibleDescription(tr("download.pick_keys_hint"))

    def repaint_thumb(self) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        if self._picture is not None:
            self.thumb.setPixmap(cover_pixmap(self._picture, THUMB_W, THUMB_H, 6, dpr))
        else:
            self.thumb.setPixmap(self._icon(dpr))

    # ---- Qt -------------------------------------------------------------------------------
    def sizeHint(self) -> QSize:  # noqa: N802
        return self.layout().sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.layout().minimumSize()

    def hitButton(self, pos: Any) -> bool:  # noqa: N802 - the whole row ticks
        return self.rect().contains(pos)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        delta = self._STEPS.get(Qt.Key(event.key())) if not event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier \
            else None
        if delta is None:
            super().keyPressEvent(event)
        else:
            self.step.emit(self, delta)

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802
        super().focusInEvent(event)
        self.focused.emit(self, event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                                                   Qt.FocusReason.OtherFocusReason))

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802
        color = theme.manager().color
        option = QStyleOptionButton()
        self.initStyleOption(option)
        available = not self.lock and not self.blocked
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        focus = self.hasFocus()
        width = 2.0 if focus else 1.0
        p.setPen(QPen(color("accent" if focus or self.isChecked() else "card_border"), width))
        p.setBrush(color("accent_soft" if self.isChecked() else
                         "bg_hover" if available and self.underMouse() else "row_bg"))
        inset = width / 2
        p.drawRoundedRect(QRectF(self.rect()).adjusted(inset, inset, -inset, -inset), 9, 9)
        if not available:
            option.state &= ~QStyle.StateFlag.State_Enabled
        option.rect = QRect(PAD, (self.height() - BOX) // 2, BOX, BOX)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorCheckBox, option, p, self)
        p.end()


# =============================================================================================
# List
# =============================================================================================


class PickList(QFrame):
    selection_changed = Signal(int)  # number of videos in the ticked rows
    picture_ready = Signal(str, QPixmap)  # (pick key, decoded picture)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._picks: list[Any] = []
        self._rows: list[PickRow] = []  # of the first picks; the others follow, see _add_rows
        self._best: Any = None  # ticked at the start
        self._titles: Counter[str] = Counter()
        self._pictures: dict[str, QPixmap] = {}
        self._icon_made: tuple[tuple, QPixmap] | None = None
        self._task: Task | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(12)
        self.title = PlainLabel(parent=self)
        self.title.setObjectName("subTitle")
        self.title.setWordWrap(True)
        head.addWidget(self.title, 1)
        self.count_label = PlainLabel(parent=self)
        self.count_label.setObjectName("hintLabel")
        head.addWidget(self.count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(head)
        self.warning = Banner(self)  # only suspected videos / nothing can be downloaded
        outer.addWidget(self.warning)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the rows take the focus
        inner = QWidget(self.scroll)
        self._tab_start = QWidget(inner)  # never shown: keeps the place of the rows in the Tab order
        self._tab_start.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # Qt orders only widgets that can take the focus
        self._tab_start.hide()
        self.box = QVBoxLayout(inner)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(6)
        self.box.addStretch(1)
        self.scroll.setWidget(inner)
        outer.addWidget(self.scroll)

        self.limit_label = PlainLabel(parent=self)
        self.limit_label.setObjectName("hintLabel")
        self.limit_label.setProperty("status", "warning")
        self.limit_label.setWordWrap(True)
        self.limit_label.hide()
        outer.addWidget(self.limit_label)
        self.note_label = PlainLabel(parent=self)
        self.note_label.setObjectName("hintLabel")
        self.note_label.setWordWrap(True)
        outer.addWidget(self.note_label)
        self._row_timer = QTimer(self)
        self._row_timer.setSingleShot(True)
        self._row_timer.setInterval(1)
        self._row_timer.timeout.connect(self._add_rows)
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(0)
        self._fit_timer.timeout.connect(self._fit_height)
        self.hide()
        self.retranslate()

    # ---- content ---------------------------------------------------------------------------
    def set_picks(self, picks: Iterable[Any]) -> None:
        """Show *picks* in the given order; the first one that can be downloaded is ticked."""
        self.clear()
        self._picks = list(picks)
        self._best = preset(self._picks)
        self._titles = Counter(one_line(p.title).casefold() for p in self._picks)
        for _ in self._picks[:FIRST_ROWS]:
            self._add_row()
        self._retranslate_list()
        self._sync()
        self._fit_height()
        self._fit_timer.start()  # once more after the rows got their real size hints
        self._after_rows()

    def _add_row(self) -> None:
        pick = self._picks[len(self._rows)]
        row = PickRow(pick, self._titles[one_line(pick.title).casefold()] > 1, self._icon, self.scroll.widget())
        row.setChecked(pick is self._best)
        row.step.connect(self._on_step)
        row.focused.connect(self._on_focused)
        row.changed.connect(self._on_row_changed)
        row.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        QWidget.setTabOrder(self._rows[-1] if self._rows else self._tab_start, row)  # not after the whole window
        self._rows.append(row)
        self.box.insertWidget(self.box.count() - 1, row)
        row.show()  # the layout would do it later: until then the row cannot take the focus
        if len(self._rows) == 1 or (pick is self._best and not any(r.hasFocus() for r in self._rows)):
            self._set_current(row)

    def _add_rows(self) -> None:
        end = time.perf_counter() + STEP_SECONDS
        while len(self._rows) < len(self._picks):
            self._add_row()
            if time.perf_counter() >= end:
                break
        self._sync()
        self._after_rows()

    def _add_all_rows(self) -> None:
        if len(self._rows) < len(self._picks):
            while len(self._rows) < len(self._picks):
                self._add_row()
            self._sync()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)  # rows in place: one is scrolled to

    def _after_rows(self) -> None:
        if len(self._rows) < len(self._picks):
            self._row_timer.start()
        else:
            self._decode([(p.key, p.image) for p in self._picks if p.image])

    def clear(self) -> None:
        self._row_timer.stop()
        if self._task is not None:
            self._task.cancel()
        self._task = None  # a decoder still running reports to nobody
        self._picks, self._best = [], None
        self._pictures.clear()
        for row in self._rows:
            self.box.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._rows.clear()
        self.scroll.verticalScrollBar().setValue(0)
        self._sync()

    def rows(self) -> list[PickRow]:
        """The rows of all videos; makes the ones that are still to come."""
        self._add_all_rows()
        return list(self._rows)

    def selected(self) -> list[Any]:
        chosen = [r.pick for r in self._rows if r.isChecked()]
        coming = self._picks[len(self._rows):]
        return chosen + [p for p in coming if p is self._best]

    def chosen_videos(self) -> int:
        """Videos that the ticked rows stand for. The limit is about rows: each is one download."""
        return sum(p.count for p in self.selected())

    def can_select(self) -> bool:
        return any(not lock(p) for p in self._picks)

    def picture(self, key: str) -> QPixmap | None:
        return self._pictures.get(key)

    # ---- selection --------------------------------------------------------------------------
    def _on_row_changed(self, row: PickRow) -> None:
        if row.isChecked() and (row.lock or len(self.selected()) > MAX_SELECTED):
            row.untick()
        self._sync()

    def _sync(self) -> None:
        count = self.chosen_videos()
        full = len(self.selected()) >= MAX_SELECTED
        for row in self._rows:
            row.set_blocked(full and not row.isChecked() and not row.lock)
        self.limit_label.setVisible(full)
        self.count_label.setText(tr("download.pick_selected", count=count))
        self.selection_changed.emit(count)

    # ---- keyboard ---------------------------------------------------------------------------
    def focus_list(self) -> None:
        row = next((r for r in self._rows if r.focusPolicy() == Qt.FocusPolicy.StrongFocus), None)
        if row is not None:
            row.setFocus(Qt.FocusReason.OtherFocusReason)

    def _set_current(self, row: PickRow) -> None:
        for r in self._rows:  # one Tab stop: the row the user was on
            r.setFocusPolicy(Qt.FocusPolicy.StrongFocus if r is row else Qt.FocusPolicy.ClickFocus)

    def _on_step(self, row: PickRow, delta: int) -> None:
        index = max(0, min(self._rows.index(row) + delta, len(self._picks) - 1))
        if index >= len(self._rows):
            self._add_all_rows()
        self._rows[index].setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_focused(self, row: PickRow, by_keyboard: bool) -> None:
        self._set_current(row)
        if not by_keyboard:
            return
        area: QWidget | None = self.scroll
        while area is not None:  # this list, then the page around it
            if isinstance(area, QScrollArea):
                area.ensureWidgetVisible(row, 0, 12)
            area = area.parentWidget()

    # ---- pictures ---------------------------------------------------------------------------
    def _decode(self, items: list[tuple[str, bytes]]) -> None:
        if not items:
            return

        def work(task: Task) -> None:
            for key, data in items:
                if task.cancel_event.wait(PICTURE_PAUSE):
                    return
                image = decode_picture(data)
                if image is None:
                    log.info("picture of %s not usable", key)
                else:
                    task.report((task, key, image))

        self._task = Task(work, name="mat-pick-pictures")
        self._task.progress.connect(self._on_picture)
        self._task.start()

    @Slot(object)
    def _on_picture(self, payload: Any) -> None:
        task, key, image = payload
        if task is not self._task:
            return  # of a list that is gone
        pixmap = QPixmap.fromImage(image)
        self._pictures[key] = pixmap
        for row in self._rows:
            if row.key == key:
                row.set_picture(pixmap)
        self.picture_ready.emit(key, pixmap)

    # ---- layout / text / theme ----------------------------------------------------------------
    def _fit_height(self) -> None:
        shown = self._rows[:MAX_VISIBLE]
        height = sum(r.sizeHint().height() for r in shown) + self.box.spacing() * max(0, len(shown) - 1)
        if len(self._picks) > MAX_VISIBLE:
            height += self.box.spacing() + 22  # a peek at the next row says "there is more, scroll"
        self.scroll.setFixedHeight(height)

    def retranslate(self) -> None:
        self._retranslate_list()
        for row in self._rows:
            row.retranslate()

    def _retranslate_list(self) -> None:
        count = sum(p.count for p in self._picks)
        self.title.setText(tr("download.pick_title_one") if count == 1 else tr("download.pick_title", count=count))
        self.scroll.widget().setAccessibleName(tr("download.pick_list_name"))
        self.count_label.setText(tr("download.pick_selected", count=self.chosen_videos()))
        self.limit_label.setText(tr("download.pick_limit", max=MAX_SELECTED))
        self.note_label.setText(f"{tr('download.pick_no_extras')} {tr('download.pick_rights')}")
        if self._picks and not self.can_select():
            self.warning.show_message(tr("download.pick_none_available"))
        elif self._picks and all(p.suspected for p in self._picks):
            self.warning.show_message(tr("download.pick_only_ads"))
        else:
            self.warning.hide()

    def _icon(self, dpr: float) -> QPixmap:
        color = theme.manager().color
        key = (dpr, color("thumb_bg").name(), color("fg_muted").name())
        if self._icon_made is None or self._icon_made[0] != key:
            self._icon_made = key, placeholder_pixmap(THUMB_W, THUMB_H, 6, "icons/video.svg", dpr)
        return self._icon_made[1]

    def on_theme_changed(self, *_: object) -> None:
        self.warning.on_theme_changed()
        for row in self._rows:
            row.repaint_thumb()
            row.update()
