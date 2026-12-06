"""Main window: left sidebar (Download / Convert / Settings / About) + QStackedWidget pages.

Contract for pages (implemented in T3):
* Each page is a ``QWidget`` subclass exposing ``retranslate() -> None``.
* Pages receive no constructor arguments besides ``parent``; they read ``settings.current()``.
* The window connects ``i18n.translator().languageChanged`` to every page's ``retranslate``
  and ``theme.manager().themeChanged`` to :meth:`MainWindow._apply_icons`.
"""

from __future__ import annotations

import logging
from base64 import b64decode, b64encode

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mat.core import i18n, settings, theme
from mat.core.i18n import tr
from mat.core.version import app_version
from mat.ui.about_page import AboutPage
from mat.ui.convert_page import ConvertPage
from mat.ui.download_page import DownloadPage
from mat.ui.settings_page import SettingsPage

log = logging.getLogger("mat.ui.main")

SIDEBAR_WIDTH = 200
NAV_ICON_SIZE = 20

# (i18n key, icon resource, page class) - order defines the sidebar order
NAV_ITEMS: tuple[tuple[str, str, type[QWidget]], ...] = (
    ("nav.download", "icons/download.svg", DownloadPage),
    ("nav.convert", "icons/convert.svg", ConvertPage),
    ("nav.settings", "icons/settings.svg", SettingsPage),
    ("nav.about", "icons/about.svg", AboutPage),
)


class MainWindow(QMainWindow):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(900, 600)
        self._pages: list[QWidget] = []
        self._build()
        self._restore_geometry()
        self.retranslate()
        self._apply_icons(theme.manager().effective)

        i18n.translator().languageChanged.connect(self.retranslate)
        theme.manager().themeChanged.connect(self._apply_icons)

    # ---- construction --------------------------------------------------------
    def _build(self) -> None:
        central = QWidget(self)
        central.setObjectName("central")
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # sidebar
        sidebar = QWidget(central)
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(SIDEBAR_WIDTH)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(0)

        self.app_title = QLabel(sidebar)
        self.app_title.setObjectName("appTitle")
        self.app_title.setWordWrap(True)
        side_layout.addWidget(self.app_title)

        self.nav = QListWidget(sidebar)
        self.nav.setObjectName("navList")
        self.nav.setIconSize(QSize(NAV_ICON_SIZE, NAV_ICON_SIZE))
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_layout.addWidget(self.nav, 1)

        self.version_label = QLabel(sidebar)
        self.version_label.setObjectName("versionLabel")
        side_layout.addWidget(self.version_label)

        # pages
        self.stack = QStackedWidget(central)
        for key, _icon, page_cls in NAV_ITEMS:
            item = QListWidgetItem(self.nav)
            item.setData(Qt.ItemDataRole.UserRole, key)
            page = page_cls(self.stack)
            page.setObjectName("page")
            self.stack.addWidget(page)
            self._pages.append(page)

        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

        root.addWidget(sidebar)
        root.addWidget(self.stack, 1)
        self.setCentralWidget(central)

    # ---- dynamic text / icons -------------------------------------------------
    def retranslate(self, *_: object) -> None:
        self.setWindowTitle(tr("app.name"))
        self.app_title.setText(tr("app.name"))
        self.version_label.setText(tr("common.version", version=app_version()))
        for row, (key, _icon, _cls) in enumerate(NAV_ITEMS):
            self.nav.item(row).setText(tr(key))
        for page in self._pages:
            retranslate = getattr(page, "retranslate", None)
            if callable(retranslate):
                retranslate()

    def _apply_icons(self, _effective: str) -> None:
        color = theme.manager().color("sidebar_fg", "#808080")
        for row, (_key, icon, _cls) in enumerate(NAV_ITEMS):
            self.nav.item(row).setIcon(theme.tinted_icon(icon, color, NAV_ICON_SIZE))

    def show_page(self, index: int) -> None:
        self.nav.setCurrentRow(index)

    # ---- geometry persistence --------------------------------------------------
    def _restore_geometry(self) -> None:
        cfg = settings.current()
        restored = False
        if cfg.window_geometry:
            try:
                restored = self.restoreGeometry(QByteArray(b64decode(cfg.window_geometry)))
            except (ValueError, TypeError):
                restored = False
        if not restored:
            self.resize(1100, 720)
        if cfg.window_maximized:
            self.showMaximized()

    def closeEvent(self, event: QCloseEvent) -> None:
        cfg = settings.current()
        cfg.window_maximized = self.isMaximized()
        if not self.isMaximized():
            cfg.window_geometry = b64encode(bytes(self.saveGeometry().data())).decode("ascii")
        settings.save(cfg)
        super().closeEvent(event)
