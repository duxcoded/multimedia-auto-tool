"""Main window: left sidebar (Download / Convert / Merge / Settings / About) + QStackedWidget pages.

Contract for pages:
* Each page is a ``QWidget`` subclass exposing ``retranslate() -> None``.
* Pages receive no constructor arguments besides ``parent``; they read ``settings.current()``
  and reach the core through :func:`mat.ui.backend.backend`.
* The window connects ``i18n.translator().languageChanged`` to every page's ``retranslate``
  and ``theme.manager().themeChanged`` to :meth:`MainWindow._apply_icons` (pages listen to
  ``themeChanged`` themselves for their own icons).

Update badge: :meth:`set_update_badge` paints a red dot on the About item. With
``settings.check_updates_on_start`` the About page checks GitHub ``STARTUP_CHECK_DELAY_MS``
after the window is shown; network errors stay silent.
"""

from __future__ import annotations

import logging
from base64 import b64decode, b64encode
from typing import Any

from PySide6.QtCore import QByteArray, QModelIndex, QPointF, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from mat.core import i18n, settings, theme
from mat.core.i18n import tr
from mat.core.version import app_version
from mat.ui.about_page import AboutPage
from mat.ui.backend import backend
from mat.ui.bus import bus
from mat.ui.convert_page import ConvertPage
from mat.ui.download_page import DownloadPage
from mat.ui.logo import LogoLabel
from mat.ui.merge_page import MergePage
from mat.ui.settings_page import SettingsPage
from mat.ui.widgets.common import PlainLabel
from mat.ui.workers import Task

log = logging.getLogger("mat.ui.main")

SIDEBAR_WIDTH = 208
NAV_ICON_SIZE = 20
MIN_WIDTH, MIN_HEIGHT = 1000, 680
DEFAULT_WIDTH, DEFAULT_HEIGHT = 1120, 760
FRAME_W, FRAME_H = 16, 40  # Windows frame + title bar (logical px) around the client area
STARTUP_CHECK_DELAY_MS = 4000
HW_WARMUP_DELAY_MS = 1500  # first-run encoder detection takes ~5 s: start it in the background early
CLEANUP_DELAY_MS = 500  # updater leftovers: after the window is shown, before the 4 s update check
BADGE_ROLE = Qt.ItemDataRole.UserRole + 10

# (page name, i18n key, icon resource, page class) - order defines the sidebar order.
# Code addresses pages by name (page_index / page / navigate), never by a hard-coded row number.
PAGES: tuple[tuple[str, str, str, type[QWidget]], ...] = (
    ("download", "nav.download", "icons/download.svg", DownloadPage),
    ("convert", "nav.convert", "icons/convert.svg", ConvertPage),
    ("merge", "nav.merge", "icons/merge.svg", MergePage),
    ("settings", "nav.settings", "icons/settings.svg", SettingsPage),
    ("about", "nav.about", "icons/about.svg", AboutPage),
)
NAV_ITEMS: tuple[tuple[str, str, type[QWidget]], ...] = tuple((key, icon, cls) for _n, key, icon, cls in PAGES)
PAGE_NAMES: tuple[str, ...] = tuple(name for name, *_ in PAGES)


def page_index(name: str) -> int:
    """Sidebar row / stack index of the page called *name* (``ValueError`` if unknown)."""
    return PAGE_NAMES.index(name)


ABOUT_INDEX = page_index("about")  # derived: stays right when pages are added


class NavDelegate(QStyledItemDelegate):
    """Default item painting (keeps the QSS look) plus a red dot when ``BADGE_ROLE`` is set."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        super().paint(painter, option, index)
        if not index.data(BADGE_ROLE):
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = 4.5
        center = QPointF(option.rect.right() - 18, option.rect.center().y())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.manager().variables.get("sidebar_bg", "#ffffff")))
        painter.drawEllipse(center, r + 2, r + 2)
        painter.setBrush(QColor(theme.manager().variables.get("danger", "#d64545")))
        painter.drawEllipse(center, r, r)
        painter.restore()


class MainWindow(QMainWindow):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)  # may shrink on tiny work areas (_fit_minimum)
        self._pages: list[QWidget] = []
        self._update_badge = False
        self._quit_confirmed = False
        self._shut_down = False
        self._cleanup_task: Task | None = None
        self._build()
        self._restore_geometry()
        self.retranslate()
        self._apply_icons(theme.manager().effective)

        i18n.translator().languageChanged.connect(self.retranslate)
        theme.manager().themeChanged.connect(self._apply_icons)
        bus().navigate.connect(self.navigate)
        bus().update_available.connect(self._on_update_available)
        bus().engine_updates.connect(self._on_engine_updates)
        bus().quit_for_update.connect(self.quit_for_update)
        if settings.current().check_updates_on_start:
            QTimer.singleShot(STARTUP_CHECK_DELAY_MS, self._startup_update_check)
        QTimer.singleShot(HW_WARMUP_DELAY_MS, self._warm_up_hw)
        QTimer.singleShot(CLEANUP_DELAY_MS, self._cleanup_update_temp)

    # ---- construction --------------------------------------------------------
    def _build(self) -> None:
        central = QWidget(self)
        central.setObjectName("central")
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QWidget(central)
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(SIDEBAR_WIDTH)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(0)

        brand = QWidget(sidebar)
        brand.setObjectName("brand")
        brand_layout = QHBoxLayout(brand)
        brand_layout.setContentsMargins(16, 18, 12, 14)
        brand_layout.setSpacing(10)
        self.app_logo = LogoLabel(32, brand)
        brand_layout.addWidget(self.app_logo, 0, Qt.AlignmentFlag.AlignVCenter)
        self.app_title = PlainLabel(parent=brand)
        self.app_title.setObjectName("appTitle")
        self.app_title.setWordWrap(True)
        brand_layout.addWidget(self.app_title, 1)
        side_layout.addWidget(brand)

        self.nav = QListWidget(sidebar)
        self.nav.setObjectName("navList")
        self.nav.setIconSize(QSize(NAV_ICON_SIZE, NAV_ICON_SIZE))
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setItemDelegate(NavDelegate(self.nav))
        self.nav.setCursor(Qt.CursorShape.PointingHandCursor)
        side_layout.addWidget(self.nav, 1)

        self.version_label = PlainLabel(parent=sidebar)
        self.version_label.setObjectName("versionLabel")
        side_layout.addWidget(self.version_label)

        self.stack = QStackedWidget(central)
        for key, _icon, page_cls in NAV_ITEMS:
            item = QListWidgetItem(self.nav)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setSizeHint(QSize(SIDEBAR_WIDTH - 16, 42))
            page = page_cls(self.stack)
            page.setObjectName("page")
            self.stack.addWidget(page)
            self._pages.append(page)

        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

        root.addWidget(sidebar)
        root.addWidget(self.stack, 1)
        self.setCentralWidget(central)

    # ---- pages -------------------------------------------------------------------
    def page(self, name: str) -> QWidget:
        return self._pages[page_index(name)]

    @property
    def download_page(self) -> DownloadPage:
        return self.page("download")  # type: ignore[return-value]

    @property
    def convert_page(self) -> ConvertPage:
        return self.page("convert")  # type: ignore[return-value]

    @property
    def merge_page(self) -> MergePage:
        return self.page("merge")  # type: ignore[return-value]

    @property
    def settings_page(self) -> SettingsPage:
        return self.page("settings")  # type: ignore[return-value]

    @property
    def about_page(self) -> AboutPage:
        return self.page("about")  # type: ignore[return-value]

    def pages(self) -> list[QWidget]:
        return list(self._pages)

    def show_page(self, index: int | str) -> None:
        """Show a page by row number or by name ("download", "convert", "merge", "settings", "about")."""
        self.nav.setCurrentRow(page_index(index) if isinstance(index, str) else index)

    def navigate(self, name: str) -> None:
        if name in PAGE_NAMES:
            self.show_page(PAGE_NAMES.index(name))

    # ---- dynamic text / icons -------------------------------------------------
    def retranslate(self, *_: object) -> None:
        self.setWindowTitle(tr("app.name"))
        self.app_title.setText(tr("app.name"))
        self.version_label.setText(tr("common.version", version=app_version()))
        for row, (key, _icon, _cls) in enumerate(NAV_ITEMS):
            self.nav.item(row).setText(tr(key))
        self._apply_badge_tooltip()
        for page in self._pages:
            retranslate = getattr(page, "retranslate", None)
            if callable(retranslate):
                retranslate()

    def _apply_icons(self, _effective: str) -> None:
        color = theme.manager().color("sidebar_fg", "#808080")
        for row, (_key, icon, _cls) in enumerate(NAV_ITEMS):
            self.nav.item(row).setIcon(theme.tinted_icon(icon, color, NAV_ICON_SIZE * 2))
        self.nav.viewport().update()

    # ---- update badge ------------------------------------------------------------
    def set_update_badge(self, visible: bool) -> None:
        """Red dot on the About item (T4 / About page call this when a release is available)."""
        self._update_badge = bool(visible)
        self.nav.item(ABOUT_INDEX).setData(BADGE_ROLE, self._update_badge)
        self._apply_badge_tooltip()
        self.nav.viewport().update()

    @property
    def update_badge(self) -> bool:
        return self._update_badge

    def _apply_badge_tooltip(self) -> None:
        self.nav.item(ABOUT_INDEX).setToolTip(tr("update.badge_tooltip") if self._update_badge else "")

    def _on_update_available(self, info: Any) -> None:
        self._app_update = info is not None
        self.set_update_badge(self._app_update or bool(getattr(self, "_engine_updates", [])))

    def _on_engine_updates(self, names: Any) -> None:
        self._engine_updates = list(names or [])
        self.set_update_badge(getattr(self, "_app_update", False) or bool(self._engine_updates))

    def _warm_up_hw(self) -> None:
        """Detect (or load cached) HW encoders on a worker thread so the Convert page is ready."""
        page = self.convert_page
        if getattr(page, "_hw_state", "") == "idle":
            page.detect_hw(force=False)

    def _startup_update_check(self) -> None:
        if not settings.current().check_updates_on_start:
            return
        log.info("start-up update check")
        self.about_page.check_app_silent()
        self.about_page.check_engines_silent()  # force=False: ffmpeg only when >= 30 days old

    def _cleanup_update_temp(self) -> None:
        """Remove updater leftovers (old Setup, *.part, engine work dirs) off the GUI thread."""
        mod = self.about_page._updater()
        fn = getattr(mod, "cleanup_temp", None) if mod is not None else None
        if not callable(fn) or (self._cleanup_task is not None and self._cleanup_task.running):
            return
        version = app_version()
        task = Task(lambda _t: fn(version), name="mat-cleanup-temp")
        task.failed.connect(self._on_cleanup_failed)
        self._cleanup_task = task
        task.start()

    def _on_cleanup_failed(self, key: str, raw: str, _params: object) -> None:
        log.info("update temp cleanup failed: %s %s", key, raw[:300])

    # ---- geometry persistence / quit ---------------------------------------------
    def _restore_geometry(self) -> None:
        """First run: default size capped to 90 % of the work area, centred. Saved geometry: restored,
        then clamped into the work area of the screen it lands on (screens/DPI may have changed)."""
        cfg = settings.current()
        restored = False
        if cfg.window_geometry:
            try:
                restored = self.restoreGeometry(QByteArray(b64decode(cfg.window_geometry)))
            except (ValueError, TypeError):
                restored = False
        if restored:
            self.fit_to_screen()
        else:
            self.place_default()
        if cfg.window_maximized:
            self.showMaximized()

    def _work_area(self) -> QRect:
        screen = QGuiApplication.screenAt(self.geometry().center()) or self.screen() or QGuiApplication.primaryScreen()
        return screen.availableGeometry() if screen is not None else QRect(0, 0, DEFAULT_WIDTH, DEFAULT_HEIGHT)

    def _fit_minimum(self, avail: QRect) -> None:
        """Keep the 1000x680 minimum unless the work area itself is smaller (pages scroll then)."""
        self.setMinimumSize(min(MIN_WIDTH, avail.width() - FRAME_W), min(MIN_HEIGHT, avail.height() - FRAME_H))

    def place_default(self) -> None:
        avail = self._work_area()
        self._fit_minimum(avail)
        w = max(self.minimumWidth(), min(DEFAULT_WIDTH, int(avail.width() * 0.9)))
        h = max(self.minimumHeight(), min(DEFAULT_HEIGHT, int(avail.height() * 0.9)))
        self.resize(w, h)
        self.move(avail.x() + (avail.width() - w - FRAME_W) // 2, avail.y() + (avail.height() - h - FRAME_H) // 2)

    def fit_to_screen(self) -> None:
        """Clamp size and position so the whole window (frame included) is inside the work area."""
        avail = self._work_area()
        self._fit_minimum(avail)
        w = max(self.minimumWidth(), min(self.width(), avail.width() - FRAME_W))
        h = max(self.minimumHeight(), min(self.height(), avail.height() - FRAME_H))
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
        x = min(max(self.x(), avail.left()), avail.left() + avail.width() - w - FRAME_W)
        y = min(max(self.y(), avail.top()), avail.top() + avail.height() - h - FRAME_H)
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def quit_for_update(self) -> None:
        """Setup has been launched: quit without asking (it needs our files unlocked)."""
        log.info("quitting for update")
        self._quit_confirmed = True
        self._shutdown_backend()
        QApplication.quit()

    def _shutdown_backend(self) -> None:
        if not self._shut_down:
            self._shut_down = True
            self.download_page.shutdown()
            backend().shutdown(5000)

    def closeEvent(self, event: QCloseEvent) -> None:
        be = backend()
        if not self._quit_confirmed:
            updating = self.about_page.is_updating()
            if updating or be.is_busy():
                key = "common.confirm_quit_updating" if updating else "common.confirm_quit_busy"
                answer = QMessageBox.question(self, tr("app.name"), tr(key))
                if answer != QMessageBox.StandardButton.Yes:
                    event.ignore()
                    return
            self.about_page.cancel_updates()
        self._shutdown_backend()
        cfg = settings.current()
        cfg.window_maximized = self.isMaximized()
        if not self.isMaximized():
            cfg.window_geometry = b64encode(bytes(self.saveGeometry().data())).decode("ascii")
        settings.save(cfg)
        super().closeEvent(event)
