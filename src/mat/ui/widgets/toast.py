"""Non-blocking notifications stacked in the bottom-right corner of the main window.

    Toast.show_message(self, tr("download.toast_added", count=3), "success")

Levels: ``info`` (default), ``success``, ``warning``, ``error``. Click to dismiss.
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, Qt, QTimer
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QWidget

from mat.ui.widgets.common import themed_icon

MARGIN = 20
GAP = 8
MAX_WIDTH = 420
_ICONS = {
    "info": ("icons/info.svg", "accent"),
    "success": ("icons/check_circle.svg", "success"),
    "warning": ("icons/alert.svg", "warning"),
    "error": ("icons/alert.svg", "danger"),
}


class _Stack(QObject):
    """Per-window list of toasts; re-positions them on resize."""

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self.window = window
        self.toasts: list[Toast] = []
        window.installEventFilter(self)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.window and event.type() == QEvent.Type.Resize:
            self.layout()
        return False

    def layout(self) -> None:
        y = self.window.height() - MARGIN
        for toast in reversed(self.toasts):
            toast.adjustSize()
            y -= toast.height()
            toast.move(self.window.width() - toast.width() - MARGIN, y)
            y -= GAP


class Toast(QFrame):
    def __init__(self, window: QWidget, text: str, level: str, msec: int) -> None:
        super().__init__(window)
        self.setObjectName("toast")
        self.setProperty("level", level)
        self.level = level
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 16, 10)
        lay.setSpacing(10)
        icon_rel, var = _ICONS.get(level, _ICONS["info"])
        icon = QLabel(self)
        icon.setFixedSize(18, 18)
        icon.setPixmap(themed_icon(icon_rel, var, 18).pixmap(18, 18))
        lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.label = QLabel(text, self)
        self.label.setObjectName("toastText")
        self.label.setWordWrap(True)
        self.label.setMaximumWidth(MAX_WIDTH - 60)
        lay.addWidget(self.label, 1)
        self.setMaximumWidth(MAX_WIDTH)

        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._closing = False
        QTimer.singleShot(msec, self.dismiss)

    @property
    def text(self) -> str:
        return self.label.text()

    def appear(self) -> None:
        self.show()
        self.raise_()
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def dismiss(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._anim.stop()
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(0.0)
        self._anim.finished.connect(self._remove)
        self._anim.start()

    def _remove(self) -> None:
        stack = _stack_for(self.parentWidget(), create=False)
        if stack is not None and self in stack.toasts:
            stack.toasts.remove(self)
            stack.layout()
        self.hide()
        self.deleteLater()

    def mousePressEvent(self, event: object) -> None:  # noqa: N802
        self.dismiss()

    # ---- API ------------------------------------------------------------------------
    @staticmethod
    def show_message(anchor: QWidget, text: str, level: str = "info", msec: int | None = None) -> "Toast":
        window = anchor.window()
        if msec is None:
            msec = 6000 if level == "error" else 3500
        toast = Toast(window, text, level, msec)
        stack = _stack_for(window, create=True)
        stack.toasts.append(toast)
        if len(stack.toasts) > 4:
            stack.toasts[0].dismiss()
        stack.layout()
        toast.appear()
        return toast

    @staticmethod
    def active(anchor: QWidget) -> list["Toast"]:
        stack = _stack_for(anchor.window(), create=False)
        return list(stack.toasts) if stack else []


def _stack_for(window: QWidget | None, create: bool) -> _Stack | None:
    if window is None:
        return None
    stack = window.findChild(_Stack, "toastStack")
    if stack is None and create:
        stack = _Stack(window)
        stack.setObjectName("toastStack")
    return stack
