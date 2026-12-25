"""File rows of the Merge page.

* :class:`MediaRow` - one clip / track of a join list: thumbnail, name, short codec line, per-row trim
  (``From`` / ``To`` in ``m:ss.s`` + reset) and Up / Down / Remove. Drag it anywhere outside its inputs to
  reorder (see :mod:`mat.ui.widgets.sortable_list`); Alt+Up / Alt+Down move it from the keyboard.
* :class:`MediaSlot` - one named input of the two-file modes ("Video", "Music", "Picture from", "Sound
  from"): empty drop target with a Choose button, or the chosen file with Change / Remove.

Both are dumb views: the page owns the probed info and decides what to show.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent, QKeySequence, QMouseEvent, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from mat.core.i18n import tr
from mat.ui import merge_logic as logic
from mat.ui.widgets.common import (
    ElidedLabel,
    PlainLabel,
    cover_pixmap,
    placeholder_pixmap,
    set_icon,
    set_prop,
    themed_icon,
)
from mat.ui.widgets.sortable_list import start_row_drag

THUMB_W, THUMB_H = 72, 40
TRIM_EDIT_W = 74


def _tool(parent: QWidget, size: int = 28) -> QToolButton:
    btn = QToolButton(parent)
    btn.setObjectName("rowAction")
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setFixedSize(size, size)
    return btn


class _Thumb(QLabel):
    """Rounded 72x40 thumbnail with a video / music placeholder."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("jobThumb")
        self.setFixedSize(THUMB_W, THUMB_H)
        self.media = "video"
        self.pixmap_src: QPixmap | None = None

    def set_media(self, media: str) -> None:
        self.media = "audio" if media == "audio" else "video"
        self.repaint_thumb()

    def set_source(self, pix: QPixmap | None) -> None:
        self.pixmap_src = pix if pix is not None and not pix.isNull() else None
        self.repaint_thumb()

    def repaint_thumb(self) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        if self.pixmap_src is not None:
            self.setPixmap(cover_pixmap(self.pixmap_src, THUMB_W, THUMB_H, 6, dpr))
        else:
            icon = "icons/music.svg" if self.media == "audio" else "icons/video.svg"
            self.setPixmap(placeholder_pixmap(THUMB_W, THUMB_H, 6, icon, dpr))


# =============================================================================================
# List row
# =============================================================================================


class MediaRow(QFrame):
    move_requested = Signal(object, int)  # (row, delta)
    remove_requested = Signal(object)  # row
    trim_changed = Signal(object)  # row

    def __init__(self, path: str, media: str = "video", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("mediaRow")
        self.key = uuid.uuid4().hex  # the same file may be in the list twice
        self.path = path
        self.info: Any = None  # FileInfo | None (probing) | False (probe failed)
        self.duration: float | None = None
        self._index = 0
        self._count = 1
        self._press: QPoint | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._build(media)
        self.retranslate()
        self.on_theme_changed()
        for seq, delta in (("Alt+Up", -1), ("Alt+Down", 1), ("Ctrl+Up", -1), ("Ctrl+Down", 1)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda d=delta: self.move_requested.emit(self, d))

    def _build(self, media: str) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)
        self.grip = QLabel(self)
        self.grip.setFixedSize(14, 20)
        root.addWidget(self.grip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.index_label = PlainLabel(parent=self)
        self.index_label.setObjectName("rowIndex")
        self.index_label.setFixedWidth(22)
        self.index_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(self.index_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.thumb = _Thumb(self)
        self.thumb.set_media(media)
        root.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignVCenter)

        mid = QVBoxLayout()
        mid.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.name_label = ElidedLabel(os.path.basename(self.path), Qt.TextElideMode.ElideMiddle, self)
        self.name_label.setObjectName("rowName")
        top.addWidget(self.name_label, 1)
        self.length_label = PlainLabel(parent=self)
        self.length_label.setObjectName("rowLength")
        top.addWidget(self.length_label, 0)
        mid.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.meta_label = ElidedLabel("", parent=self)
        self.meta_label.setObjectName("rowMeta")
        bottom.addWidget(self.meta_label, 1)
        self.lbl_from = PlainLabel(parent=self)
        self.lbl_from.setObjectName("rowTrimLabel")
        bottom.addWidget(self.lbl_from)
        self.trim_start = QLineEdit(self)
        self.trim_start.setObjectName("trimEdit")
        self.trim_start.setFixedWidth(TRIM_EDIT_W)
        self.trim_start.textEdited.connect(self._on_trim_edited)
        self.trim_start.editingFinished.connect(self._normalize)
        bottom.addWidget(self.trim_start)
        self.lbl_to = PlainLabel(parent=self)
        self.lbl_to.setObjectName("rowTrimLabel")
        bottom.addWidget(self.lbl_to)
        self.trim_end = QLineEdit(self)
        self.trim_end.setObjectName("trimEdit")
        self.trim_end.setFixedWidth(TRIM_EDIT_W)
        self.trim_end.textEdited.connect(self._on_trim_edited)
        self.trim_end.editingFinished.connect(self._normalize)
        bottom.addWidget(self.trim_end)
        self.btn_reset = _tool(self, 26)
        self.btn_reset.clicked.connect(self.reset_trim)
        bottom.addWidget(self.btn_reset)
        mid.addLayout(bottom)
        root.addLayout(mid, 1)

        self.btn_up = _tool(self)
        self.btn_up.clicked.connect(lambda: self.move_requested.emit(self, -1))
        root.addWidget(self.btn_up, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_down = _tool(self)
        self.btn_down.clicked.connect(lambda: self.move_requested.emit(self, 1))
        root.addWidget(self.btn_down, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_remove = _tool(self)
        self.btn_remove.clicked.connect(lambda: self.remove_requested.emit(self))
        root.addWidget(self.btn_remove, 0, Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    # ---- data ------------------------------------------------------------------------------
    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    def set_probing(self) -> None:
        self.info = None
        set_prop(self.meta_label, "status", "")
        self.meta_label.setText(tr("merge.status.probing"))
        self.length_label.setText("…")

    def set_info(self, info: Any) -> None:
        self.info = info
        self.duration = logic.media_duration(info)
        set_prop(self.meta_label, "status", "")
        self.meta_label.setText(logic.media_summary(info, tr("convert.channels")))
        self.length_label.setText(logic.format_total(self.duration))
        self.trim_end.setPlaceholderText(logic.format_clock(self.duration) or tr("convert.trim_placeholder_end"))
        if not logic.has_picture(info):
            self.thumb.set_media("audio")

    def set_failed(self, text: str) -> None:
        self.info = False
        self.duration = None
        self.length_label.setText("—")
        set_prop(self.meta_label, "status", "error")
        self.meta_label.setText(text)
        set_prop(self, "error", True)

    def set_thumbnail(self, pix: QPixmap | None) -> None:
        self.thumb.set_source(pix)

    def trims(self) -> tuple[float | None, float | None, bool]:
        """``(start, end, ok)``; ``ok`` False when a field holds text that is not a time."""
        start, ok1 = logic.clock_or_error(self.trim_start.text())
        end, ok2 = logic.clock_or_error(self.trim_end.text())
        return start, end, ok1 and ok2

    def set_error(self, on: bool) -> None:
        """Red outline when the plan's first error names this file (or its trim text is invalid)."""
        set_prop(self, "error", bool(on) or self.info is False)

    def set_position(self, index: int, count: int) -> None:
        self._index, self._count = index, count
        self.index_label.setText(str(index + 1))
        self.btn_up.setEnabled(index > 0)
        self.btn_down.setEnabled(index < count - 1)
        self._update_accessible()

    # ---- trims ----------------------------------------------------------------------------
    def _on_trim_edited(self, _text: str) -> None:
        for edit in (self.trim_start, self.trim_end):
            _v, ok = logic.clock_or_error(edit.text())
            set_prop(edit, "invalid", not ok)
        self.trim_changed.emit(self)

    def _normalize(self) -> None:
        """Rewrite a valid time as ``m:ss.s`` when the field loses focus ("90" -> "1:30.0")."""
        edit = self.sender()
        if not isinstance(edit, QLineEdit):
            return
        value, ok = logic.clock_or_error(edit.text())
        if ok and value is not None:
            text = logic.format_clock(value)
            if text != edit.text():
                edit.setText(text)

    def reset_trim(self) -> None:
        changed = bool(self.trim_start.text() or self.trim_end.text())
        self.trim_start.clear()
        self.trim_end.clear()
        set_prop(self.trim_start, "invalid", False)
        set_prop(self.trim_end, "invalid", False)
        if changed:
            self.trim_changed.emit(self)

    # ---- drag ------------------------------------------------------------------------------
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
            self.setFocus(Qt.FocusReason.MouseFocusReason)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if (event.position().toPoint() - self._press).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                start_row_drag(self)
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._press = None
        super().mouseReleaseEvent(event)

    # ---- text / theme ---------------------------------------------------------------------
    def _update_accessible(self) -> None:
        self.setAccessibleName(tr("merge.row_accessible", n=self._index + 1, name=self.name))
        self.setAccessibleDescription(tr("merge.list_keys_hint"))
        self.trim_start.setAccessibleName(f"{tr('merge.trim_start')} ({self.name})")
        self.trim_end.setAccessibleName(f"{tr('merge.trim_end')} ({self.name})")

    def retranslate(self) -> None:
        self.lbl_from.setText(tr("merge.trim_start"))
        self.lbl_to.setText(tr("merge.trim_end"))
        self.trim_start.setPlaceholderText("0:00.0")
        if self.duration is None:
            self.trim_end.setPlaceholderText(tr("convert.trim_placeholder_end"))
        for edit in (self.trim_start, self.trim_end):
            edit.setToolTip(tr("merge.trim_tooltip"))
        self.btn_reset.setToolTip(tr("merge.btn_reset_trim"))
        self.btn_up.setToolTip(tr("merge.btn_up"))
        self.btn_down.setToolTip(tr("merge.btn_down"))
        self.btn_remove.setToolTip(tr("merge.btn_remove"))
        self.grip.setToolTip(tr("merge.list_keys_hint"))
        if self.info:
            self.meta_label.setText(logic.media_summary(self.info, tr("convert.channels")))
        elif self.info is None:
            self.meta_label.setText(tr("merge.status.probing"))
        self._update_accessible()

    def set_failed_text(self, text: str) -> None:
        if self.info is False:
            self.meta_label.setText(text)

    def on_theme_changed(self, *_: object) -> None:
        self.grip.setPixmap(themed_icon("icons/grip.svg", "fg_muted", 14).pixmap(14, 14))
        set_icon(self.btn_reset, "icons/retry.svg", "fg_muted", 14)
        set_icon(self.btn_up, "icons/chevron_up.svg", "fg_muted", 16)
        set_icon(self.btn_down, "icons/chevron_down.svg", "fg_muted", 16)
        set_icon(self.btn_remove, "icons/close.svg", "fg_muted", 14)
        self.thumb.repaint_thumb()


# =============================================================================================
# Single-file slot
# =============================================================================================


class MediaSlot(QFrame):
    files_chosen = Signal(list)  # local paths (dropped or picked); the page uses the first
    remove_requested = Signal()

    def __init__(self, role: str, media: str = "video", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("mediaSlot")
        self.setProperty("active", False)
        self.setProperty("filled", False)
        self.setAcceptDrops(True)
        self.role = role  # "video" | "music" | "picture" | "sound"
        self.path: str = ""
        self.info: Any = None
        self._media = media
        self._last_dir = ""
        self._failed_text = ""
        self._build()
        self.retranslate()
        self.on_theme_changed()

    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 10, 10, 10)
        root.setSpacing(12)
        self.thumb = _Thumb(self)
        self.thumb.set_media(self._media)
        root.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignVCenter)
        mid = QVBoxLayout()
        mid.setSpacing(2)
        self.role_label = PlainLabel(parent=self)
        self.role_label.setObjectName("slotRole")
        mid.addWidget(self.role_label)
        self.name_label = ElidedLabel("", Qt.TextElideMode.ElideMiddle, self)
        self.name_label.setObjectName("rowName")
        mid.addWidget(self.name_label)
        self.meta_label = ElidedLabel("", parent=self)
        self.meta_label.setObjectName("rowMeta")
        mid.addWidget(self.meta_label)
        root.addLayout(mid, 1)
        self.btn_choose = QPushButton(self)
        self.btn_choose.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_choose.clicked.connect(self._pick)
        root.addWidget(self.btn_choose, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_remove = _tool(self, 30)
        self.btn_remove.clicked.connect(self.remove_requested)
        root.addWidget(self.btn_remove, 0, Qt.AlignmentFlag.AlignVCenter)

    # ---- state --------------------------------------------------------------------------
    def set_file(self, path: str) -> None:
        self.path = path
        self.info = None
        self._failed_text = ""
        self.thumb.set_source(None)
        self.thumb.set_media(self._media)
        set_prop(self, "filled", bool(path))
        set_prop(self, "error", False)
        set_prop(self.meta_label, "status", "")
        self._refresh_texts()

    def clear_file(self) -> None:
        self.set_file("")

    def set_info(self, info: Any) -> None:
        self.info = info
        if info and not logic.has_picture(info):
            self.thumb.set_media("audio")
        self._refresh_texts()

    def set_failed(self, text: str) -> None:
        self.info = False
        self._failed_text = text
        set_prop(self.meta_label, "status", "error")
        set_prop(self, "error", True)
        self._refresh_texts()

    def set_error(self, on: bool) -> None:
        set_prop(self, "error", bool(on) or self.info is False)

    def set_thumbnail(self, pix: QPixmap | None) -> None:
        self.thumb.set_source(pix)

    def _refresh_texts(self) -> None:
        filled = bool(self.path)
        self.btn_remove.setVisible(filled)
        self.btn_choose.setText(tr("merge.slot.change") if filled else tr("merge.slot.choose"))
        if not filled:
            self.name_label.setText(tr("merge.slot.drop"))
            set_prop(self.name_label, "empty", True)
            self.meta_label.setText(tr(f"merge.slot.hint.{self.role}"))
            set_prop(self.meta_label, "status", "")
        else:
            set_prop(self.name_label, "empty", False)
            self.name_label.setText(os.path.basename(self.path))
            if self.info is False:
                self.meta_label.setText(self._failed_text)
            elif self.info is None:
                self.meta_label.setText(tr("merge.status.probing"))
            else:
                summary = logic.media_summary(self.info, tr("convert.channels"))
                length = logic.format_total(logic.media_duration(self.info))
                self.meta_label.setText(f"{length} · {summary}" if summary else length)
        self.name_label.setToolTip(self.path)
        self.setAccessibleName(tr(f"merge.slot.{self.role}"))
        self.setAccessibleDescription(os.path.basename(self.path) if filled else tr("merge.slot.drop"))
        self.btn_choose.setAccessibleName(f"{self.btn_choose.text().rstrip('.…')} ({tr(f'merge.slot.{self.role}')})")

    def set_failed_text(self, text: str) -> None:
        if self.info is False:
            self._failed_text = text
            self._refresh_texts()

    # ---- drop / pick ----------------------------------------------------------------------
    @staticmethod
    def _local_paths(event: QDropEvent | QDragEnterEvent) -> list[str]:
        md = event.mimeData()
        if not md.hasUrls():
            return []
        return [os.path.normpath(u.toLocalFile()) for u in md.urls()
                if u.isLocalFile() and u.toLocalFile() and os.path.isfile(u.toLocalFile())]

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if self._local_paths(event):
            event.acceptProposedAction()
            set_prop(self, "active", True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # noqa: N802
        set_prop(self, "active", False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        set_prop(self, "active", False)
        paths = self._local_paths(event)
        if paths:
            event.acceptProposedAction()
            self.files_chosen.emit(paths)

    def _pick(self) -> None:
        start = os.path.dirname(self.path) if self.path else self._last_dir
        chosen, _ = QFileDialog.getOpenFileName(self, tr(f"merge.slot.{self.role}"), start, tr("convert.file_filter"))
        if chosen:
            self._last_dir = os.path.dirname(chosen)
            self.files_chosen.emit([os.path.normpath(chosen)])

    def retranslate(self) -> None:
        self.role_label.setText(tr(f"merge.slot.{self.role}"))
        self.btn_remove.setToolTip(tr("merge.slot.remove"))
        self._refresh_texts()

    def on_theme_changed(self, *_: object) -> None:
        set_icon(self.btn_remove, "icons/close.svg", "fg_muted", 14)
        self.thumb.repaint_thumb()
