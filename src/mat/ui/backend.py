"""Lazy, failure-tolerant access to the optional core services.

The UI must open even when ``mat.core.downloader`` / ``converter`` / ``hwaccel`` / ``updater``
are missing or half-written (they are built in parallel by other tasks). Every page asks
:func:`backend` for a module or a queue and shows a "not ready" state when it gets ``None``.

Tests and ``scripts/screenshot_ui.py`` inject fakes with :func:`set_backend`.
"""

from __future__ import annotations

import importlib
import logging
import subprocess
from pathlib import Path
from typing import Any

from mat.core import engines, settings

log = logging.getLogger("mat.ui.backend")

OPTIONAL_MODULES = ("downloader", "converter", "merger", "hwaccel", "updater")
THUMB_TIMEOUT_S = 15.0


class Backend:
    """Holds the lazily imported core modules and the job queues (download, convert, merge; one each per app)."""

    def __init__(self) -> None:
        self._modules: dict[str, Any] = {}
        self._download_queue: Any = None
        self._convert_queue: Any = None
        self._merge_queue: Any = None

    # ---- modules -------------------------------------------------------------
    def module(self, name: str) -> Any | None:
        """``mat.core.<name>`` or ``None`` if it cannot be imported (logged once)."""
        if name not in self._modules:
            try:
                self._modules[name] = importlib.import_module(f"mat.core.{name}")
            except ImportError as exc:
                log.warning("backend: mat.core.%s not available (%s)", name, exc)
                self._modules[name] = None
            except Exception:  # noqa: BLE001 - a broken module must not take the UI down
                log.exception("backend: mat.core.%s failed to import", name)
                self._modules[name] = None
        return self._modules[name]

    def has(self, name: str, *attrs: str) -> bool:
        """True when the module imports and exposes every attribute in *attrs*."""
        mod = self.module(name)
        return mod is not None and all(hasattr(mod, a) for a in attrs)

    # ---- engines -------------------------------------------------------------
    def engines_missing(self) -> list[str]:
        """Engine names not found on disk (cheap file checks, safe on the UI thread)."""
        try:
            return engines.missing()
        except Exception:  # noqa: BLE001
            log.exception("backend: engines.missing failed")
            return []

    def engine_version(self, name: str) -> str | None:
        """Blocking (runs ``<engine> --version``) - call from a worker Task only."""
        return engines.version(name)

    # ---- hardware encoders ------------------------------------------------------------
    def can_detect_hw(self) -> bool:
        return self.has("hwaccel", "detect")

    def detect_hw(self, force: bool = False) -> tuple[Any, bool]:
        """Blocking (worker thread). ``(caps, fresh)``: the cached caps unless ``force``/stale, else a new
        :func:`hwaccel.detect`. Never writes settings - :meth:`remember_hw_caps` does that on the GUI thread."""
        mod = self.module("hwaccel")
        if mod is None:
            raise RuntimeError("hwaccel module not available")
        if not force and hasattr(mod, "cached"):
            caps = mod.cached(settings.current())
            if caps is not None:
                return caps, False
        return mod.detect(), True

    def remember_hw_caps(self, caps: Any) -> None:
        """GUI thread: store freshly detected caps in ``settings.hw_caps_cache`` and save."""
        to_dict = getattr(caps, "to_dict", None)
        if caps is None or to_dict is None:
            return
        cfg = settings.current()
        cfg.hw_caps_cache = to_dict()
        settings.save_current()

    def invalidate_engines(self) -> None:
        engines.invalidate_cache()

    def frame_thumbnail(self, path: str | Path, at: float = 0.0, width: int = 160,
                        timeout: float = THUMB_TIMEOUT_S) -> bytes | None:
        """Blocking (worker thread): one PNG frame of *path* at *at* seconds, *width* px wide.

        Merge page rows only. ``None`` when ffmpeg is missing or the file has no picture. The path goes
        to ffmpeg as one argv item (no shell); stdout is the image, nothing is written to disk.
        """
        ffmpeg = engines.find("ffmpeg")
        if ffmpeg is None:
            return None
        args = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{max(0.0, at):.2f}",
                "-i", str(path), "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale={int(width)}:-2",
                "-f", "image2pipe", "-c:v", "png", "-"]
        try:
            res = subprocess.run(args, capture_output=True, timeout=timeout, check=False,  # noqa: S603
                                 **engines.popen_kwargs())
        except (OSError, subprocess.TimeoutExpired):
            log.info("backend: thumbnail of %s failed", path, exc_info=True)
            return None
        return res.stdout if res.returncode == 0 and res.stdout.startswith(b"\x89PNG") else None

    # ---- queues --------------------------------------------------------------
    def download_queue(self) -> Any | None:
        if self._download_queue is None:
            self._download_queue = self._make_queue("downloader", "DownloadQueue",
                                                    settings.current().max_parallel_downloads)
        return self._download_queue

    def convert_queue(self) -> Any | None:
        if self._convert_queue is None:
            self._convert_queue = self._make_queue("converter", "ConvertQueue",
                                                   settings.current().max_parallel_converts)
        return self._convert_queue

    def merge_queue(self) -> Any | None:
        """``merger.MergeQueue``; shares ``max_parallel_converts`` with the convert queue."""
        if self._merge_queue is None:
            self._merge_queue = self._make_queue("merger", "MergeQueue", settings.current().max_parallel_converts)
        return self._merge_queue

    def _queues(self) -> tuple[Any, ...]:
        return (self._download_queue, self._convert_queue, self._merge_queue)

    def _make_queue(self, module: str, cls_name: str, max_parallel: int) -> Any | None:
        mod = self.module(module)
        cls = getattr(mod, cls_name, None) if mod is not None else None
        if cls is None:
            return None
        try:
            return cls(max_parallel=max_parallel)
        except Exception:  # noqa: BLE001
            log.exception("backend: cannot create %s", cls_name)
            return None

    def set_max_parallel(self, kind: str, value: int) -> None:
        """*kind* "download" sets the download queue, "convert" the convert and merge queues."""
        queues = (self._download_queue,) if kind == "download" else (self._convert_queue, self._merge_queue)
        for queue in queues:
            if queue is None:
                continue
            try:
                queue.max_parallel = value
            except Exception:  # noqa: BLE001
                log.exception("backend: cannot set max_parallel on %s queue", kind)

    def is_busy(self) -> bool:
        """True when a download, conversion or merge is queued or running (engines must not be replaced)."""
        for queue in self._queues():
            if queue is None:
                continue
            try:
                if queue.is_busy():
                    return True
            except Exception:  # noqa: BLE001
                log.exception("backend: is_busy failed")
        return False

    def shutdown(self, timeout_ms: int = 5000) -> None:
        """Cancel jobs and wait for worker threads (``closeEvent``). Uses ``queue.shutdown`` if present."""
        for queue in self._queues():
            if queue is None:
                continue
            fn = getattr(queue, "shutdown", None)
            try:
                if callable(fn):
                    fn(timeout_ms)
                else:
                    queue.cancel_all()
            except Exception:  # noqa: BLE001
                log.exception("backend: queue shutdown failed")

    def cancel_all(self) -> None:
        for queue in self._queues():
            if queue is None:
                continue
            try:
                queue.cancel_all()
            except Exception:  # noqa: BLE001
                log.exception("backend: cancel_all failed")


_instance: Backend | None = None


def backend() -> Backend:
    global _instance
    if _instance is None:
        _instance = Backend()
    return _instance


def set_backend(instance: Backend | None) -> None:
    """Replace the process-wide backend (tests, screenshot script). ``None`` resets."""
    global _instance
    _instance = instance
