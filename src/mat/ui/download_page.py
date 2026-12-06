"""DownloadPage - placeholder created in T1; T3 replaces the body but must keep the class name
and the retranslate() method (called by MainWindow on language change)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from mat.core.i18n import tr


class DownloadPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        self.title = QLabel(self)
        self.title.setObjectName("pageTitle")
        layout.addWidget(self.title, 0, Qt.AlignmentFlag.AlignTop)
        layout.addStretch(1)
        self.retranslate()

    def retranslate(self) -> None:
        """Refresh every visible string from the active language."""
        self.title.setText(tr("download.title"))
