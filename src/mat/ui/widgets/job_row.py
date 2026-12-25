"""One row of a download / convert / merge queue.

Binds to a core job (``DownloadJob`` / ``ConvertJob``, see 01-architecture section 3-4):
``progress(float pct, str speed, str eta)``, ``status_changed(str key)``, ``finished(str path)``,
``failed(str key, str raw)``, ``cancelled()``, ``log_line(str)``.
Jobs live in their own QThread; the connections are queued automatically because the row
lives in the UI thread.

The row never talks to the queue itself: it emits ``cancel_requested / retry_requested /
remove_requested(job_id)`` and the page forwards them.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from mat.core.i18n import tr
from mat.ui.merge_logic import merge_error_key
from mat.ui.widgets.common import (
    ElidedLabel,
    PlainLabel,
    cover_pixmap,
    placeholder_pixmap,
    reveal_file,
    open_path,
    set_icon,
    set_prop,
    tr_safe,
)

STATES = ("queued", "running", "done", "failed", "cancelled")
FINAL_STATES = ("done", "failed", "cancelled")
# last status of a finished job that says more than "done": shown before the path
PARTIAL_NOTES = ("download.status.partial", "download.status.partial_not_scanned")  # some items are missing
DONE_NOTES = (*PARTIAL_NOTES, "download.status.done_not_scanned")
THUMB_W, THUMB_H = 72, 40
MAX_LOG_LINES = 2000


class JobRow(QFrame):
    cancel_requested = Signal(str)
    retry_requested = Signal(str)
    remove_requested = Signal(str)

    def __init__(self, job_id: str, title: str, kind: str = "download", output_dir: str | Path | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("jobRow")
        self.job_id = job_id
        self.kind = kind  # "download" | "convert" | "merge"
        self.output_dir = Path(output_dir) if output_dir else None
        self.output_path: str = ""
        self.error_key: str = ""
        self.error_params: dict[str, Any] = {}
        self.raw_log: str = ""
        self._log: list[str] = []
        self._state = "queued"
        self.media = "video"  # "video" | "audio": placeholder thumbnail icon
        self._status_key = "common.status.queued"
        self._pct = 0.0
        self._speed = ""
        self._eta = ""
        self._job: Any = None
        self._thumb: QPixmap | None = None
        self._build(title)
        self._apply_state()
        self.retranslate()
        self.on_theme_changed()

    # ---- construction ---------------------------------------------------------
    def _build(self, title: str) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 10, 10, 10)
        root.setSpacing(12)

        self.thumb = QLabel(self)
        self.thumb.setObjectName("jobThumb")
        self.thumb.setFixedSize(THUMB_W, THUMB_H)
        root.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignVCenter)

        mid = QVBoxLayout()
        mid.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.title_label = ElidedLabel(title, parent=self)
        self.title_label.setObjectName("jobTitle")
        top.addWidget(self.title_label, 1)
        self.state_label = PlainLabel(parent=self)
        self.state_label.setObjectName("jobState")
        top.addWidget(self.state_label, 0)
        mid.addLayout(top)

        self.bar = QProgressBar(self)
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        mid.addWidget(self.bar)

        self.meta_label = ElidedLabel("", parent=self)
        self.meta_label.setObjectName("jobMeta")
        mid.addWidget(self.meta_label)
        root.addLayout(mid, 1)

        actions = QHBoxLayout()
        actions.setSpacing(2)
        self.btn_details = QPushButton(self)
        self.btn_details.setObjectName("linkButton")
        self.btn_details.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_details.clicked.connect(self.show_details)
        actions.addWidget(self.btn_details)
        self.btn_cancel = self._tool(actions, self._on_cancel)
        self.btn_retry = self._tool(actions, self._on_retry)
        self.btn_open = self._tool(actions, self._on_open)
        self.btn_remove = self._tool(actions, self._on_remove)
        root.addLayout(actions, 0)

    def _tool(self, layout: QHBoxLayout, slot: Any) -> QToolButton:
        btn = QToolButton(self)
        btn.setObjectName("rowAction")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedSize(30, 30)
        btn.clicked.connect(slot)
        layout.addWidget(btn)
        return btn

    # ---- job binding ----------------------------------------------------------
    def bind(self, job: Any) -> None:
        """Connect the core job's signals to this row (queued across threads)."""
        self._job = job
        for sig, slot in (
            ("progress", self.on_progress),
            ("status_changed", self.on_status),
            ("finished", self.on_finished),
            ("failed", self.on_failed),
            ("cancelled", self.on_cancelled),
            ("log_line", self.on_log_line),
        ):
            signal = getattr(job, sig, None)
            if signal is not None:
                signal.connect(slot)

    def _refresh_title_from_job(self) -> None:
        title = getattr(self._job, "title", "") if self._job is not None else ""
        if isinstance(title, str) and title and title != self.title_label.full_text():
            self.title_label.setText(title)

    # ---- slots ---------------------------------------------------------------------
    @Slot(float, str, str)
    def on_progress(self, pct: float, speed: str, eta: str) -> None:
        if self._state in FINAL_STATES:
            return
        if self._state == "queued":
            self._state = "running"
            self._apply_state()
        if self._status_key in ("common.status.queued", "download.status.preparing", "convert.status.probing"):
            self._status_key = {"download": "download.status.downloading",
                                "merge": "merge.status.merging"}.get(self.kind, "convert.status.converting")
        self._pct = max(0.0, min(100.0, float(pct)))
        self._speed = speed or ""
        self._eta = eta or ""
        self.bar.setValue(int(self._pct * 10))
        self._refresh_title_from_job()
        self._update_texts()

    @Slot(str)
    def on_status(self, key: str) -> None:
        if self._state in FINAL_STATES:
            return
        self._status_key = key
        if self._state == "queued":
            self._state = "running"
            self._apply_state()
        self._refresh_title_from_job()
        self._update_texts()

    @Slot(str)
    def on_finished(self, out_path: str) -> None:
        self.output_path = out_path or ""
        if self.output_path:
            self.title_label.setText(Path(self.output_path).name)
        self._pct = 100.0
        self.bar.setValue(1000)
        self._take_params()
        self.set_state("done")

    @Slot(str, str)
    def on_failed(self, key: str, raw: str) -> None:
        self.error_key = key or "error.generic"
        self.raw_log = raw or ""
        self._take_params()
        self.set_state("failed")

    def _take_params(self) -> None:
        """Values of the job's last text: the error, or how many items a list got."""
        params = getattr(self._job, "error_params", None) if self._job is not None else None
        self.error_params = dict(params) if isinstance(params, dict) else {}

    @Slot()
    def on_cancelled(self) -> None:
        self.set_state("cancelled")

    @Slot(str)
    def on_log_line(self, line: str) -> None:
        self._log.append(line)
        if len(self._log) > MAX_LOG_LINES:
            del self._log[: len(self._log) - MAX_LOG_LINES]

    def set_started(self) -> None:
        if self._state == "queued":
            self._state = "running"
            self._status_key = {"download": "download.status.preparing",
                                "merge": "merge.status.merging"}.get(self.kind, "convert.status.probing")
            self._apply_state()
            self._update_texts()

    def set_state(self, state: str) -> None:
        """Force a state (also used for ``job_finished(job_id, state)`` from the queue)."""
        if state not in STATES or state == self._state:
            return
        if self._state in FINAL_STATES and state in ("queued", "running"):
            return
        self._state = state
        self._apply_state()
        self._update_texts()

    @property
    def state(self) -> str:
        return self._state

    @property
    def partial(self) -> bool:
        """Finished, but not everything that was asked for is there."""
        return self._state == "done" and self._status_key in PARTIAL_NOTES

    def set_media(self, media: str) -> None:
        """``DownloadOptions.mode`` / ``ConvertOptions.kind``: picks the placeholder icon."""
        self.media = "audio" if media == "audio" else "video"
        self._paint_thumb()

    def set_thumbnail(self, pixmap: QPixmap | None) -> None:
        self._thumb = pixmap
        self._paint_thumb()

    # ---- visuals -------------------------------------------------------------------
    def _apply_state(self) -> None:
        st = self._state
        bar_state = {"done": "done", "failed": "error", "cancelled": "paused"}.get(st, "")
        set_prop(self.bar, "state", "paused" if self.partial else bar_state)
        set_prop(self.state_label, "state", "partial" if self.partial else st)
        set_prop(self, "state", st)
        if st == "cancelled" and self._pct <= 0:
            self.bar.setValue(0)
        self.btn_cancel.setVisible(st in ("queued", "running"))
        self.btn_retry.setVisible(st in ("failed", "cancelled"))
        self.btn_open.setVisible(st == "done" or (st != "running" and self.output_dir is not None))
        self.btn_remove.setVisible(st != "running")
        self.btn_details.setVisible(st == "failed")

    def _update_texts(self) -> None:
        st = self._state
        if st == "queued":
            self.state_label.setText(tr("common.status.queued"))
            self.meta_label.setText(tr("common.status.queued_hint"))
        elif st == "running":
            self.state_label.setText(f"{self._pct:.0f}%")
            parts = [tr_safe(self._status_key)]
            if self._speed:
                parts.append(self._speed)
            if self._eta:
                parts.append(tr("common.progress.eta", eta=self._eta))
            if self.encoder():
                parts.append(tr("convert.job_encoder", encoder=self.encoder()))
            self.meta_label.setText("  ·  ".join(parts))
        elif st == "done":
            self.state_label.setText(tr("common.status.partial" if self.partial else "common.status.done"))
            text = self.output_path or tr({"download": "download.status.done",
                                           "merge": "merge.status.done"}.get(self.kind, "convert.status.done"))
            if self.encoder():
                text = f"{tr('convert.job_encoder', encoder=self.encoder())}  ·  {text}"
            if self._status_key in DONE_NOTES:
                text = f"{self.note_text()}  ·  {text}"
            self.meta_label.setText(text)
        elif st == "failed":
            self.state_label.setText(tr("common.status.failed"))
            self.meta_label.setText(self.error_text())
        elif st == "cancelled":
            self.state_label.setText(tr("common.status.cancelled"))
            self.meta_label.setText(tr({"download": "common.status.cancelled_hint",
                                        "merge": "merge.status.cancelled_hint"}.get(self.kind,
                                                                                   "convert.status.cancelled_hint")))

    def encoder(self) -> str:
        """Encoder actually used by a convert / merge job (``used_encoder``, e.g. ``hevc_qsv``)."""
        if self.kind not in ("convert", "merge") or self._job is None:
            return ""
        value = getattr(self._job, "used_encoder", None)
        return value if isinstance(value, str) else ""

    def _paint_thumb(self) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        if self._thumb is not None and not self._thumb.isNull():
            self.thumb.setPixmap(cover_pixmap(self._thumb, THUMB_W, THUMB_H, 6, dpr))
        else:
            icon = "icons/music.svg" if self.media == "audio" else "icons/video.svg"
            self.thumb.setPixmap(placeholder_pixmap(THUMB_W, THUMB_H, 6, icon, dpr))

    def retranslate(self) -> None:
        self.btn_cancel.setToolTip(tr("common.cancel"))
        self.btn_retry.setToolTip(tr("common.retry"))
        self.btn_open.setToolTip(tr("common.open_folder"))
        self.btn_remove.setToolTip(tr("common.remove"))
        self.btn_details.setText(tr("error.show_log"))
        self._update_texts()

    def on_theme_changed(self, *_: object) -> None:
        set_icon(self.btn_cancel, "icons/cancel.svg", "fg_muted", 16)
        set_icon(self.btn_retry, "icons/retry.svg", "fg_muted", 16)
        set_icon(self.btn_open, "icons/folder_open.svg", "fg_muted", 16)
        set_icon(self.btn_remove, "icons/trash.svg", "fg_muted", 16)
        self._paint_thumb()

    # ---- actions ------------------------------------------------------------------
    def _on_cancel(self) -> None:
        self.cancel_requested.emit(self.job_id)

    def _on_retry(self) -> None:
        self.retry_requested.emit(self.job_id)

    def _on_remove(self) -> None:
        self.remove_requested.emit(self.job_id)

    def _on_open(self) -> None:
        if self.output_path and Path(self.output_path).exists():
            reveal_file(self.output_path)
        elif self.output_dir is not None:
            open_path(self.output_dir)

    def error_text(self) -> str:
        key = self.error_key or "error.generic"
        if self.kind == "merge":
            key = merge_error_key(key)
        return tr_safe(key, **self.error_params)

    def note_text(self) -> str:
        """What a finished job said last (:data:`DONE_NOTES`)."""
        return tr_safe(self._status_key, **self.error_params)

    def log_text(self) -> str:
        parts = []
        if self.raw_log:
            parts.append(self.raw_log.rstrip())
        if self._log:
            parts.append("\n".join(self._log))
        return "\n\n".join(parts)

    def show_details(self) -> None:
        LogDialog(self.title_label.full_text(), self.error_text(), self.log_text(),
                  self.window()).exec()


def breakable(text: str) -> str:
    """Let a word-wrapped label break very long words (file names without spaces, links).

    Without this the longest word sets the dialog's minimum width: wider than the screen.
    """
    return re.sub(r"\S{30}(?=\S)", lambda m: m.group() + "\u200b", text)


class LogDialog(QDialog):
    """Read-only error details with a ``Copy log`` button."""

    def __init__(self, title: str, message: str, log_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("logDialog")
        self.setWindowTitle(tr("error.show_log"))
        self.resize(720, 420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        head = PlainLabel(breakable(title), self)
        head.setObjectName("cardTitle")
        head.setWordWrap(True)
        lay.addWidget(head)
        msg = PlainLabel(breakable(message), self)
        msg.setWordWrap(True)
        msg.setProperty("status", "error")
        lay.addWidget(msg)
        self.text = QPlainTextEdit(self)
        self.text.setObjectName("logView")
        self.text.setReadOnly(True)
        self.text.setPlainText(log_text or tr("common.no_log"))
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        copy = QPushButton(tr("error.copy_log"), self)
        copy.clicked.connect(self._copy)
        row.addWidget(copy)
        close = QPushButton(tr("common.close"), self)
        close.setProperty("primary", True)
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.text.toPlainText())
