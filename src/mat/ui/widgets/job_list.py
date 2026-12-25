"""Queue card: title + counter + "Clear finished", rows newest-first, friendly empty state."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

from mat.core.i18n import tr
from mat.ui.widgets.common import Badge, Card, PlainLabel
from mat.ui.widgets.job_row import FINAL_STATES, JobRow


class JobListPanel(Card):
    clear_finished_requested = Signal(list)  # job ids whose rows are in a final state

    def __init__(self, title_key: str, empty_key: str, parent: QWidget | None = None) -> None:
        super().__init__(title_key, parent)
        self.setObjectName("queueCard")
        self._empty_key = empty_key
        self._rows: dict[str, JobRow] = {}

        self.counter = Badge("neutral", self)
        self.header.insertWidget(1, self.counter)
        self.btn_clear = QPushButton(self)
        self.btn_clear.setProperty("flat", True)
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(self._on_clear)
        self.header.addWidget(self.btn_clear)

        self.empty = PlainLabel(parent=self)
        self.empty.setObjectName("emptyState")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setMinimumHeight(72)
        self.body.addWidget(self.empty)

        self.list_layout = QVBoxLayout()
        self.list_layout.setSpacing(8)
        self.body.addLayout(self.list_layout)
        self._sync()
        self.retranslate()

    # ---- rows ---------------------------------------------------------------------
    def add_row(self, row: JobRow) -> None:
        self._rows[row.job_id] = row
        self.list_layout.insertWidget(0, row)
        self._sync()

    def remove_row(self, job_id: str) -> None:
        row = self._rows.pop(job_id, None)
        if row is not None:
            self.list_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._sync()

    def row(self, job_id: str) -> JobRow | None:
        return self._rows.get(job_id)

    def rows(self) -> list[JobRow]:
        return list(self._rows.values())

    def refresh(self) -> None:
        self._sync()

    def _sync(self) -> None:
        n = len(self._rows)
        self.empty.setVisible(n == 0)
        self.counter.setVisible(n > 0)
        self.counter.setText(str(n))
        self.btn_clear.setVisible(any(r.state in FINAL_STATES for r in self._rows.values()))

    def _on_clear(self) -> None:
        ids = [jid for jid, r in self._rows.items() if r.state in FINAL_STATES]
        self.clear_finished_requested.emit(ids)

    def retranslate(self) -> None:
        super().retranslate()
        if hasattr(self, "btn_clear"):
            self.btn_clear.setText(tr("common.clear_finished"))
            self.empty.setText(tr(self._empty_key))
            for row in self._rows.values():
                row.retranslate()

    def on_theme_changed(self, *_: object) -> None:
        for row in self._rows.values():
            row.on_theme_changed()
