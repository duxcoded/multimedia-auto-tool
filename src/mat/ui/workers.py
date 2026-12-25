"""Run a blocking call off the UI thread and get the result back as Qt signals.

Why a daemon ``threading.Thread`` and not ``QThread``: short tasks here (probe a URL or a
file, read engine versions, detect HW encoders, call GitHub) may block on a subprocess or
the network for many seconds. A ``QThread`` still running when the app quits aborts the
process; a daemon thread simply dies with it. The :class:`Task` QObject lives in the UI
thread, so signals emitted from the worker thread are *queued* to the UI thread.

Rule: connect the signals to **bound methods of QObjects** (widgets), never to lambdas,
so the slot is guaranteed to run in the UI thread. Put whatever context the slot needs
into the returned value.

    task = Task(lambda t: (path, converter.probe_file(path)))
    task.done.connect(self._on_probe_done)        # receives (path, info)
    task.failed.connect(self._on_probe_failed)    # receives (i18n key, raw log, params dict)
    task.start()
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

log = logging.getLogger("mat.ui.workers")

_live: set["Task"] = set()


def error_key(exc: BaseException) -> tuple[str, str]:
    """Map an exception to ``(i18n key, raw log)`` following the core ``*.key / *.raw_log`` convention."""
    key = getattr(exc, "key", None)
    raw = getattr(exc, "raw_log", "") or f"{type(exc).__name__}: {exc}"
    if isinstance(key, str) and key:
        return key, raw
    module = type(exc).__module__ or ""
    if module.startswith(("requests", "urllib3", "socket")) or isinstance(exc, ConnectionError):
        return "error.network", raw
    if isinstance(exc, TimeoutError):
        return "error.timeout", raw
    return "error.generic", raw


class Task(QObject):
    """One blocking call ``fn(task)`` in a daemon thread.

    ``fn`` receives the task itself so it can call :meth:`report` (progress) and check
    :attr:`cancel_event`.
    """

    done = Signal(object)  # return value of fn
    failed = Signal(str, str, object)  # (i18n key, raw log, placeholder params dict)
    progress = Signal(object)  # any payload passed to report()
    _over = Signal()

    def __init__(self, fn: Callable[["Task"], Any], name: str = "mat-task", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._fn = fn
        self._name = name
        self.cancel_event = threading.Event()
        self.running = False
        self._thread: threading.Thread | None = None
        self._over.connect(self._cleanup)

    def start(self) -> "Task":
        _live.add(self)
        self.running = True
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()
        return self

    def cancel(self) -> None:
        self.cancel_event.set()

    def wait(self, timeout: float) -> None:
        """Wait until ``fn`` has returned, at most *timeout* seconds. Only for quitting: it blocks the UI."""
        if self._thread is not None:
            self._thread.join(timeout)

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def report(self, payload: Any) -> None:
        """Emit ``progress(payload)`` - call from inside ``fn`` (worker thread)."""
        self._emit(self.progress, payload)

    # ---- internals -----------------------------------------------------------
    def _run(self) -> None:
        try:
            result = self._fn(self)
        except Exception as exc:  # noqa: BLE001 - everything goes back to the UI as a key
            key, raw = error_key(exc)
            log.warning("task %s failed: %s (%s)", self._name, key, raw.splitlines()[0] if raw else "")
            params = getattr(exc, "params", None)
            self._emit(self.failed, key, raw, dict(params) if isinstance(params, dict) else {})
        else:
            self._emit(self.done, result)
        finally:
            self._emit(self._over)

    @staticmethod
    def _emit(signal: Any, *args: Any) -> None:
        try:
            signal.emit(*args)
        except RuntimeError:  # QObject already deleted (app shutting down)
            pass

    @Slot()
    def _cleanup(self) -> None:
        self.running = False
        _live.discard(self)


def live_tasks() -> int:
    """Number of tasks still running (tests use it to wait)."""
    return len(_live)
