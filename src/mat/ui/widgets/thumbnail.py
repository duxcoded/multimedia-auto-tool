"""Asynchronous thumbnail fetching with QNetworkAccessManager (UI thread, non-blocking).

QNAM uses the OS TLS stack (Schannel on Windows), so it keeps working behind antivirus /
corporate MITM proxies exactly like ``core/net.py`` (ADR-004). ``file://`` URLs work too
(tests and the screenshot script use local images).
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

log = logging.getLogger("mat.ui.thumbnail")

MAX_CACHE = 64
TIMEOUT_MS = 15000


class ThumbnailLoader(QObject):
    loaded = Signal(str, QPixmap)  # (url, pixmap) - pixmap is never null

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._nam: QNetworkAccessManager | None = None
        self._cache: dict[str, QPixmap] = {}
        self._pending: set[str] = set()

    def cached(self, url: str) -> QPixmap | None:
        return self._cache.get(url)

    def request(self, url: str | None) -> None:
        """Fetch *url*; ``loaded`` fires later (also for cache hits, asynchronously)."""
        if not url:
            return
        if url in self._cache:
            QTimer.singleShot(0, lambda u=url: self.loaded.emit(u, self._cache[u]))
            return
        if url in self._pending:
            return
        if self._nam is None:
            self._nam = QNetworkAccessManager(self)
            self._nam.finished.connect(self._on_finished)
        req = QNetworkRequest(QUrl(url))
        req.setTransferTimeout(TIMEOUT_MS)
        req.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, "MultimediaAutoTool")
        self._pending.add(url)
        reply = self._nam.get(req)
        reply.setProperty("mat_url", url)

    @Slot(QNetworkReply)
    def _on_finished(self, reply: QNetworkReply) -> None:
        url = str(reply.property("mat_url") or reply.request().url().toString())
        self._pending.discard(url)
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                log.info("thumbnail: %s failed: %s", url, reply.errorString())
                return
            pix = QPixmap()
            if not pix.loadFromData(bytes(reply.readAll().data())) or pix.isNull():
                log.info("thumbnail: %s is not a supported image", url)
                return
            if len(self._cache) >= MAX_CACHE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[url] = pix
            self.loaded.emit(url, pix)
        finally:
            reply.deleteLater()


_instance: ThumbnailLoader | None = None


def loader() -> ThumbnailLoader:
    global _instance
    if _instance is None:
        _instance = ThumbnailLoader()
    return _instance
