"""Drag & drop target for files / folders, with "Add files" / "Add folder" buttons."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent
from PySide6.QtWidgets import QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from mat.core.i18n import tr
from mat.ui.widgets.common import PlainLabel, set_icon, set_prop, themed_icon


class DropArea(QFrame):
    paths_added = Signal(list)  # list[str] - files and/or folders, as dropped or picked

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropArea")
        self.setProperty("active", False)
        self.setAcceptDrops(True)
        self.setMinimumHeight(92)
        self._last_dir = ""

        root = QHBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(16)
        self.icon = QLabel(self)
        self.icon.setFixedSize(40, 40)
        root.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.hint = PlainLabel(parent=self)
        self.hint.setObjectName("dropHint")
        self.hint.setWordWrap(True)
        texts.addWidget(self.hint)
        self.sub = PlainLabel(parent=self)
        self.sub.setObjectName("dropSub")
        self.sub.setWordWrap(True)
        texts.addWidget(self.sub)
        root.addLayout(texts, 1)
        self.btn_files = QPushButton(self)
        self.btn_files.clicked.connect(self._pick_files)
        root.addWidget(self.btn_files, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_folder = QPushButton(self)
        self.btn_folder.clicked.connect(self._pick_folder)
        root.addWidget(self.btn_folder, 0, Qt.AlignmentFlag.AlignVCenter)
        self.retranslate()
        self.on_theme_changed()

    # ---- drag & drop ---------------------------------------------------------------
    @staticmethod
    def _local_paths(event: QDropEvent | QDragEnterEvent) -> list[str]:
        md = event.mimeData()
        if not md.hasUrls():
            return []
        return [os.path.normpath(u.toLocalFile()) for u in md.urls() if u.isLocalFile() and u.toLocalFile()]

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
            self.paths_added.emit(paths)

    # ---- dialogs ------------------------------------------------------------------------
    def _pick_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, tr("convert.btn_add_files"), self._last_dir,
                                                tr("convert.file_filter"))
        if files:
            self._last_dir = os.path.dirname(files[0])
            self.paths_added.emit([os.path.normpath(f) for f in files])

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("convert.btn_add_folder"), self._last_dir)
        if folder:
            self._last_dir = folder
            self.paths_added.emit([os.path.normpath(folder)])

    def retranslate(self) -> None:
        self.hint.setText(tr("convert.drop_hint"))
        self.sub.setText(tr("convert.drop_sub"))
        self.btn_files.setText(tr("convert.btn_add_files"))
        self.btn_folder.setText(tr("convert.btn_add_folder"))

    def on_theme_changed(self, *_: object) -> None:
        self.icon.setPixmap(themed_icon("icons/upload.svg", "accent", 40).pixmap(40, 40))
        set_icon(self.btn_files, "icons/file_plus.svg", "fg", 16)
        set_icon(self.btn_folder, "icons/folder_plus.svg", "fg", 16)
