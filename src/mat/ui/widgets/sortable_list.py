"""Vertical list of row widgets the user can reorder: drag & drop, Up/Down buttons, Alt+Up / Alt+Down.

Rows are any ``QWidget`` with a unique ``key`` attribute and an optional ``set_position(index, count)``
method (numbering, Up/Down enabled state). A row starts a drag with :func:`start_row_drag`; the list
moves it where it is dropped and shows a thin indicator line meanwhile. Files dragged in from Explorer
are offered back through ``files_dropped(paths, index)`` so they can be inserted where they were dropped.

The rows live in an inner scroll area that grows up to ``max_visible`` rows, then scrolls (50 clips
must not push the options off the page). While dragging near its top or bottom edge it auto-scrolls.
"""

from __future__ import annotations

import os
from collections.abc import Iterable

from PySide6.QtCore import QByteArray, QMimeData, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QDrag, QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QFrame, QScrollArea, QVBoxLayout, QWidget

ROW_MIME = "application/x-mat-sortable-row"
EDGE_PX = 28  # auto-scroll zone while dragging
SCROLL_STEP = 18


def start_row_drag(row: QWidget) -> None:
    """Drag *row* (call from its ``mouseMoveEvent`` once the press moved far enough)."""
    md = QMimeData()
    md.setData(ROW_MIME, QByteArray(str(getattr(row, "key", "")).encode("utf-8")))
    drag = QDrag(row)
    drag.setMimeData(md)
    pix = row.grab()
    drag.setPixmap(pix)
    drag.setHotSpot(QPoint(min(40, pix.width() // 2), pix.height() // 2 if pix.height() else 0))
    drag.exec(Qt.DropAction.MoveAction)


class _Inner(QWidget):
    """The widget inside the scroll area: holds the rows and receives the drops."""

    def __init__(self, owner: "SortableList") -> None:
        super().__init__()
        self._owner = owner
        self.setAcceptDrops(True)
        self.setObjectName("sortableInner")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if self._owner.accepts(event.mimeData()):
            event.acceptProposedAction()
            self._owner.show_indicator(event.position().toPoint())
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        if self._owner.accepts(event.mimeData()):
            event.acceptProposedAction()
            self._owner.show_indicator(event.position().toPoint())
            self._owner.auto_scroll(event.position().toPoint())
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: ANN001, N802
        self._owner.hide_indicator()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._owner.hide_indicator()
        if self._owner.handle_drop(event.mimeData(), event.position().toPoint()):
            event.acceptProposedAction()
        else:
            event.ignore()


class SortableList(QFrame):
    order_changed = Signal()  # rows were moved (drag, buttons or keys)
    files_dropped = Signal(list, int)  # local paths from Explorer, insert index

    def __init__(self, parent: QWidget | None = None, *, max_visible: int = 5, spacing: int = 6) -> None:
        super().__init__(parent)
        self.setObjectName("sortableList")
        self._rows: list[QWidget] = []
        self._max_visible = max_visible
        self._spacing = spacing
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("sortableScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        self.inner = _Inner(self)
        self.scroll.setWidget(self.inner)
        self.box = QVBoxLayout(self.inner)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(spacing)
        self.box.addStretch(1)
        self.indicator = QFrame(self.inner)
        self.indicator.setObjectName("dropIndicator")
        self.indicator.setFixedHeight(3)
        self.indicator.hide()
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(0)
        self._fit_timer.timeout.connect(self._fit_height)
        self._sync()

    # ---- rows ---------------------------------------------------------------------------
    def rows(self) -> list[QWidget]:
        return list(self._rows)

    def keys(self) -> list[str]:
        return [str(getattr(r, "key", "")) for r in self._rows]

    def count(self) -> int:
        return len(self._rows)

    def row(self, key: str) -> QWidget | None:
        return next((r for r in self._rows if getattr(r, "key", None) == key), None)

    def index_of(self, row: QWidget) -> int:
        return self._rows.index(row) if row in self._rows else -1

    def add_rows(self, rows: Iterable[QWidget], index: int | None = None) -> None:
        at = len(self._rows) if index is None else max(0, min(index, len(self._rows)))
        for row in rows:
            row.setParent(self.inner)
            self._rows.insert(at, row)
            self.box.insertWidget(at, row)
            row.show()
            at += 1
        self._sync()

    def add_row(self, row: QWidget, index: int | None = None) -> None:
        self.add_rows([row], index)

    def remove_row(self, row: QWidget) -> None:
        if row not in self._rows:
            return
        self._rows.remove(row)
        self.box.removeWidget(row)
        row.hide()
        row.deleteLater()
        self._sync()

    def clear(self) -> None:
        for row in list(self._rows):
            self.box.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._rows.clear()
        self._sync()

    def move_row(self, row: QWidget, to_index: int) -> bool:
        """Move *row* so it ends up at *to_index* (in the list without it). True if the order changed."""
        src = self.index_of(row)
        if src < 0:
            return False
        to_index = max(0, min(to_index, len(self._rows) - 1))
        if to_index == src:
            return False
        focus = self.window().focusWidget() if self.window() is not None else None
        self._rows.pop(src)
        self._rows.insert(to_index, row)
        self.box.removeWidget(row)
        self.box.insertWidget(to_index, row)
        self._sync()
        if focus is not None and (focus is row or row.isAncestorOf(focus)) and focus.isEnabled():
            focus.setFocus(Qt.FocusReason.OtherFocusReason)  # keyboard users stay on the moved row
        elif focus is not None and (focus is row or row.isAncestorOf(focus)):
            row.setFocus(Qt.FocusReason.OtherFocusReason)
        QTimer.singleShot(0, lambda r=row: self._ensure_visible(r))
        self.order_changed.emit()
        return True

    def move_by(self, row: QWidget, delta: int) -> bool:
        idx = self.index_of(row)
        return idx >= 0 and self.move_row(row, idx + delta)

    def _ensure_visible(self, row: QWidget) -> None:
        if row in self._rows:
            self.scroll.ensureWidgetVisible(row, 0, 8)

    # ---- layout ---------------------------------------------------------------------------
    def _sync(self) -> None:
        n = len(self._rows)
        for i, row in enumerate(self._rows):
            fn = getattr(row, "set_position", None)
            if callable(fn):
                fn(i, n)
        self.setVisible(n > 0)
        self._fit_height()
        self._fit_timer.start()  # once more after the rows got their real size hints

    def _fit_height(self) -> None:
        shown = self._rows[: self._max_visible]
        if not shown:
            self.scroll.setFixedHeight(0)
            return
        h = sum(r.sizeHint().height() for r in shown) + self._spacing * (len(shown) - 1)
        if len(self._rows) > self._max_visible:
            h += self._spacing + 18  # a peek at the next row says "there is more, scroll"
        self.scroll.setFixedHeight(h + 2)

    # ---- drag & drop ----------------------------------------------------------------------
    @staticmethod
    def _local_paths(md: QMimeData) -> list[str]:
        if not md.hasUrls():
            return []
        return [os.path.normpath(u.toLocalFile()) for u in md.urls() if u.isLocalFile() and u.toLocalFile()]

    def accepts(self, md: QMimeData) -> bool:
        if md.hasFormat(ROW_MIME):
            key = bytes(md.data(ROW_MIME).data()).decode("utf-8", "replace")
            return self.row(key) is not None
        return bool(self._local_paths(md))

    def drop_index(self, pos: QPoint) -> int:
        """Insert position (0..n) for a drop at *pos* (inner widget coordinates)."""
        for i, row in enumerate(self._rows):
            if pos.y() < row.geometry().center().y():
                return i
        return len(self._rows)

    def show_indicator(self, pos: QPoint) -> None:
        if not self._rows:
            self.indicator.hide()
            return
        idx = self.drop_index(pos)
        if idx < len(self._rows):
            y = self._rows[idx].geometry().top() - (self._spacing + self.indicator.height()) // 2
        else:
            y = self._rows[-1].geometry().bottom() + (self._spacing - self.indicator.height()) // 2 + 1
        self.indicator.setGeometry(4, max(0, y), max(10, self.inner.width() - 8), self.indicator.height())
        self.indicator.raise_()
        self.indicator.show()

    def hide_indicator(self) -> None:
        self.indicator.hide()

    def auto_scroll(self, pos: QPoint) -> None:
        bar = self.scroll.verticalScrollBar()
        y = self.inner.mapTo(self.scroll.viewport(), pos).y()
        if y < EDGE_PX:
            bar.setValue(bar.value() - SCROLL_STEP)
        elif y > self.scroll.viewport().height() - EDGE_PX:
            bar.setValue(bar.value() + SCROLL_STEP)

    def handle_drop(self, md: QMimeData, pos: QPoint) -> bool:
        idx = self.drop_index(pos)
        if md.hasFormat(ROW_MIME):
            row = self.row(bytes(md.data(ROW_MIME).data()).decode("utf-8", "replace"))
            if row is None:
                return False
            src = self.index_of(row)
            self.move_row(row, idx - 1 if idx > src else idx)
            return True
        paths = self._local_paths(md)
        if paths:
            self.files_dropped.emit(paths, idx)
            return True
        return False
