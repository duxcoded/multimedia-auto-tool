"""AboutPage: identity (name, version, date, author, GitHub), app update, supported platforms,
engine versions and engine update, third-party licenses.

Updater contract (01-architecture section 6): ``check_app_update(current)``,
``download_and_install_app(info, progress_cb, cancel, status_cb=)``, ``check_engine_updates()``,
``engine_update_available(name, current, latest)``, ``update_engine(name, progress_cb, cancel, is_busy)``.
Every call runs in a :class:`~mat.ui.workers.Task`; network errors come back as i18n keys.
"""

from __future__ import annotations

import datetime as _dt
import inspect
import logging
import re
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from mat.core import paths, platforms, settings, theme
from mat.core.i18n import tr
from mat.core.version import app_version, release_date
from mat.ui.backend import backend
from mat.ui.bus import bus
from mat.ui.widgets.common import (
    Badge,
    Card,
    ElidedLabel,
    FlowLayout,
    PageHeader,
    Spinner,
    format_date,
    hline,
    open_path,
    open_url,
    set_icon,
    set_prop,
    themed_icon,
    tr_safe,
)
from mat.ui.widgets.toast import Toast
from mat.ui.workers import Task

log = logging.getLogger("mat.ui.about")

AUTHOR = "dunx"
GITHUB_URL = "https://github.com/duxcoded/multimedia-auto-tool"
ENGINE_ROWS = ("yt-dlp", "ffmpeg", "deno")
_FFMPEG_DATE = re.compile(r"^(?:(.*)-)?(\d{8})$")


GENERIC_UPDATE_KEYS = frozenset({"", "update.failed", "error.generic"})


def update_error_detail(key: str, params: dict | None = None) -> str:
    """Text for the key the core raised (``UpdateError.key`` + ``.params``); "" for generic keys.

    ``update.rate_limited`` carries ``{time}`` (local HH:MM when GitHub lifts the limit); without it
    the "try again in about an hour" variant is used so no empty placeholder shows.
    """
    params = dict(params or {})
    if key == "update.rate_limited":
        time = str(params.get("time") or "").strip()
        return tr("update.rate_limited", time=time) if time else tr("update.rate_limited_later")
    if key in GENERIC_UPDATE_KEYS:
        return ""
    return tr_safe(key, **params)


def check_error_text(key: str, params: dict | None = None) -> str:
    """"Could not check for updates: <reason>" (app and engine checks)."""
    detail = update_error_detail(key, params)
    return f"{tr('update.check_failed')}: {detail}" if detail else tr("update.check_failed_generic")


def engine_display(name: str, version: str | None) -> str:
    """Human-friendly engine version (ffmpeg build ``N-129547-g…-20261205`` -> ``2026-12-05 · N-129547``)."""
    if not version:
        return "—"
    if name == "ffmpeg":
        m = _FFMPEG_DATE.match(version)
        if m:
            date = f"{m.group(2)[:4]}-{m.group(2)[4:6]}-{m.group(2)[6:]}"
            build = "-".join((m.group(1) or "").split("-")[:2])
            return f"{date} · {build}" if build else date
    return version


def _fallback_outdated(name: str, current: str | None, latest: str | None) -> bool:
    if not current:
        return True
    if not latest:
        return False
    if name == "ffmpeg":
        m = _FFMPEG_DATE.match(current)
        return bool(m) and latest.isdigit() and latest > m.group(2)
    return current != latest


class AboutPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._be = backend()
        self._app_task: Task | None = None
        self._install_task: Task | None = None
        self._engine_task: Task | None = None
        self._versions_task: Task | None = None
        self._release: Any = None
        self._app_state = "idle"  # idle | checking | latest | available | error | downloading | installing | unavailable
        # Messages are stored lazily (re-evaluated on render) so a language switch re-translates them.
        self._app_error: Callable[[], str] = str
        self._install_pct = -1
        self._install_status = ""
        self._installed: dict[str, str | None] = {}
        self._latest: dict[str, str | None] = {}
        self._engine_state: dict[str, str] = {}  # name -> unknown|ok|outdated|missing|updating|updated|error
        self._engine_msg: Callable[[], str] | None = None
        self._engine_task_kind = ""  # "check" | "update" while _engine_task runs
        self._versions_loaded = False
        if self._updater() is None:
            self._app_state = "unavailable"
        self._build()
        self.retranslate()
        self.on_theme_changed()
        theme.manager().themeChanged.connect(self.on_theme_changed)
        bus().engines_changed.connect(self.refresh_versions)

    # ===================================================================== build
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setObjectName("pageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        content = QWidget(scroll)
        content.setObjectName("pageContent")
        scroll.setWidget(content)
        lay = QVBoxLayout(content)
        lay.setContentsMargins(28, 22, 28, 28)
        lay.setSpacing(16)
        self.header = PageHeader("about.title", None, content)
        lay.addWidget(self.header)
        lay.addWidget(self._build_hero(content))
        lay.addWidget(self._build_update_card(content))
        lay.addWidget(self._build_platforms_card(content))  # after updates: the update badge leads here
        lay.addWidget(self._build_engines_card(content))
        lay.addWidget(self._build_license_card(content))
        lay.addStretch(1)

    def _build_hero(self, parent: QWidget) -> Card:
        card = Card(None, parent)
        card.setObjectName("heroCard")
        row = QHBoxLayout()
        row.setSpacing(22)
        self.logo = QLabel(card)
        self.logo.setFixedSize(96, 96)
        row.addWidget(self.logo, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        self.app_name = QLabel(card)
        self.app_name.setObjectName("heroTitle")
        col.addWidget(self.app_name)
        self.tagline = QLabel(card)
        self.tagline.setObjectName("hintLabel")
        col.addWidget(self.tagline)
        col.addSpacing(6)
        meta = QHBoxLayout()
        meta.setSpacing(8)
        self.version_badge = Badge("accent", card)
        meta.addWidget(self.version_badge)
        self.date_label = QLabel(card)
        self.date_label.setObjectName("metaLabel")
        meta.addWidget(self.date_label)
        self.dot = QLabel("·", card)
        self.dot.setObjectName("hintLabel")
        meta.addWidget(self.dot)
        self.author_label = QLabel(card)
        self.author_label.setObjectName("metaLabel")
        meta.addWidget(self.author_label)
        meta.addStretch(1)
        col.addLayout(meta)
        col.addSpacing(4)
        link_row = QHBoxLayout()
        link_row.setSpacing(6)
        self.github_icon = QLabel(card)
        self.github_icon.setFixedSize(16, 16)
        link_row.addWidget(self.github_icon)
        self.github = QLabel(card)
        self.github.setObjectName("linkLabel")
        self.github.setTextFormat(Qt.TextFormat.RichText)
        self.github.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.github.setOpenExternalLinks(False)
        self.github.linkActivated.connect(open_url)
        link_row.addWidget(self.github)
        link_row.addStretch(1)
        col.addLayout(link_row)
        row.addLayout(col, 1)
        card.body.addLayout(row)
        return card

    def _build_update_card(self, parent: QWidget) -> Card:
        card = Card("update.title", parent)
        self.update_card = card
        row = QHBoxLayout()
        row.setSpacing(10)
        self.app_status_icon = QLabel(card)
        self.app_status_icon.setFixedSize(20, 20)
        row.addWidget(self.app_status_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.app_status = QLabel(card)
        self.app_status.setObjectName("statusText")
        self.app_status.setWordWrap(True)
        row.addWidget(self.app_status, 1)
        self.app_spinner = Spinner(18, card)
        row.addWidget(self.app_spinner)
        self.btn_check = QPushButton(card)
        self.btn_check.clicked.connect(self.check_app)
        row.addWidget(self.btn_check)
        card.body.addLayout(row)

        self.release_panel = QFrame(card)
        self.release_panel.setObjectName("releasePanel")
        rp = QVBoxLayout(self.release_panel)
        rp.setContentsMargins(14, 12, 14, 12)
        rp.setSpacing(8)
        self.changelog_title = QLabel(self.release_panel)
        self.changelog_title.setObjectName("subTitle")
        rp.addWidget(self.changelog_title)
        self.changelog = QTextBrowser(self.release_panel)
        self.changelog.setObjectName("changelog")
        # Release notes come from the network: never let Qt follow links itself (file:, custom
        # schemes...). _on_changelog_link opens https:// only.
        self.changelog.setOpenExternalLinks(False)
        self.changelog.setOpenLinks(False)
        self.changelog.anchorClicked.connect(self._on_changelog_link)
        self.changelog.setMaximumHeight(150)
        rp.addWidget(self.changelog)
        prow = QHBoxLayout()
        prow.setSpacing(10)
        self.install_bar = QProgressBar(self.release_panel)
        self.install_bar.setRange(0, 1000)
        self.install_bar.setTextVisible(False)
        self.install_bar.setFixedHeight(6)
        prow.addWidget(self.install_bar, 1)
        self.install_label = QLabel(self.release_panel)
        self.install_label.setObjectName("hintLabel")
        prow.addWidget(self.install_label)
        rp.addLayout(prow)
        brow = QHBoxLayout()
        brow.addStretch(1)
        self.btn_cancel_install = QPushButton(self.release_panel)
        self.btn_cancel_install.clicked.connect(self._cancel_install)
        brow.addWidget(self.btn_cancel_install)
        self.btn_install = QPushButton(self.release_panel)
        self.btn_install.setProperty("primary", True)
        self.btn_install.clicked.connect(self.download_and_install)
        brow.addWidget(self.btn_install)
        rp.addLayout(brow)
        self.release_panel.hide()
        card.body.addWidget(self.release_panel)
        return card

    def _build_platforms_card(self, parent: QWidget) -> Card:
        """Chips with the well-known platforms (wrapping), "...and 1000+ other sites", cookies note."""
        card = Card("about.platforms", parent)
        self.platforms_card = card
        self.platform_list = QWidget(card)
        self.platform_list.setObjectName("platformList")
        flow = FlowLayout(self.platform_list, 8, 8)
        self.platform_chips: list[QLabel] = []
        for platform in platforms.POPULAR:
            chip = QLabel(platform.name, self.platform_list)  # brand name: never translated
            chip.setObjectName("platformChip")
            chip.setAccessibleName(platform.name)
            flow.addWidget(chip)
            self.platform_chips.append(chip)
        card.body.addWidget(self.platform_list)
        self.platforms_more = QLabel(card)
        self.platforms_more.setWordWrap(True)
        card.body.addWidget(self.platforms_more)
        self.platforms_note = QLabel(card)
        self.platforms_note.setObjectName("hintLabel")
        self.platforms_note.setWordWrap(True)
        card.body.addWidget(self.platforms_note)
        return card

    def _retranslate_platforms(self) -> None:
        names = ", ".join(p.name for p in platforms.POPULAR)
        self.platform_list.setAccessibleName(tr("about.platforms"))
        self.platform_list.setAccessibleDescription(names)
        self.platforms_more.setText(tr("about.platforms_more"))
        login = [p.name for p in platforms.POPULAR if p.needs_login_hint]
        self.platforms_note.setText(tr("about.platforms_login_note", names=", ".join(login)) if login else "")
        self.platforms_note.setVisible(bool(login))

    def _build_engines_card(self, parent: QWidget) -> Card:
        card = Card("about.engines", parent)
        self.engines_card = card
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        self.col_headers = [QLabel(card) for _ in range(4)]
        for c, lbl in enumerate(self.col_headers):
            lbl.setObjectName("columnHeader")
            grid.addWidget(lbl, 0, c)
        self._engine_widgets: dict[str, dict[str, Any]] = {}
        for r, name in enumerate(ENGINE_ROWS, start=1):
            w: dict[str, Any] = {}
            w["name"] = QLabel(name, card)
            w["name"].setObjectName("engineName")
            w["installed"] = ElidedLabel("", parent=card)
            w["latest"] = ElidedLabel("", parent=card)
            w["latest"].setObjectName("hintLabel")
            status_box = QVBoxLayout()
            status_box.setSpacing(3)
            w["status"] = Badge("neutral", card)
            status_box.addWidget(w["status"], 0, Qt.AlignmentFlag.AlignLeft)
            w["bar"] = QProgressBar(card)
            w["bar"].setRange(0, 1000)
            w["bar"].setTextVisible(False)
            w["bar"].setFixedHeight(4)
            w["bar"].setFixedWidth(140)
            w["bar"].hide()
            status_box.addWidget(w["bar"])
            grid.addWidget(w["name"], r, 0)
            grid.addWidget(w["installed"], r, 1)
            grid.addWidget(w["latest"], r, 2)
            grid.addLayout(status_box, r, 3)
            grid.setRowMinimumHeight(r, 34)
            self._engine_widgets[name] = w
        grid.setColumnMinimumWidth(3, 150)
        card.body.addLayout(grid)
        card.body.addWidget(hline(card))

        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.engine_spinner = Spinner(18, card)
        foot.addWidget(self.engine_spinner)
        self.engine_status = QLabel(card)
        self.engine_status.setObjectName("hintLabel")
        self.engine_status.setWordWrap(True)
        foot.addWidget(self.engine_status, 1)
        self.btn_check_engines = QPushButton(card)
        self.btn_check_engines.clicked.connect(self.check_engines)
        foot.addWidget(self.btn_check_engines)
        self.btn_update_engines = QPushButton(card)
        self.btn_update_engines.setProperty("primary", True)
        self.btn_update_engines.clicked.connect(self.update_engines)
        self.btn_update_engines.setEnabled(False)
        foot.addWidget(self.btn_update_engines)
        card.body.addLayout(foot)
        return card

    def _build_license_card(self, parent: QWidget) -> Card:
        card = Card("about.third_party", parent)
        self.license_card = card
        self.third_party = QLabel(card)
        self.third_party.setWordWrap(True)
        card.body.addWidget(self.third_party)
        self.license = QLabel(card)
        self.license.setObjectName("hintLabel")
        self.license.setWordWrap(True)
        card.body.addWidget(self.license)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_logs = QPushButton(card)
        self.btn_logs.clicked.connect(self._open_logs)
        row.addWidget(self.btn_logs)
        self.btn_github = QPushButton(card)
        self.btn_github.clicked.connect(lambda: open_url(GITHUB_URL))
        row.addWidget(self.btn_github)
        row.addStretch(1)
        card.body.addLayout(row)
        return card

    # ===================================================================== lifecycle
    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._versions_loaded:
            self.refresh_versions()

    def refresh_versions(self) -> None:
        """Read installed engine versions in the background."""
        if self._versions_task is not None and self._versions_task.running:
            return
        self._versions_loaded = True

        be = self._be

        def work(_t: Task) -> dict[str, str | None]:
            return {name: be.engine_version(name) for name in ENGINE_ROWS}

        task = Task(work, name="mat-engine-versions")
        task.done.connect(self._on_versions)
        self._versions_task = task
        for name in ENGINE_ROWS:
            self._engine_widgets[name]["installed"].setText(tr("common.loading"))
        task.start()

    @Slot(object)
    def _on_versions(self, versions: dict) -> None:
        self._versions_task = None
        self._installed = dict(versions)
        for name, v in self._installed.items():
            if not v:
                self._engine_state[name] = "missing"
            elif name in getattr(self, "_latest_pairs", {}):  # the update check finished first: re-evaluate with real versions
                self._engine_state[name] = "outdated" if self._outdated(name) else "ok"
        self._render_engines()

    def _updater(self) -> Any | None:
        return self._be.module("updater")

    # ===================================================================== app update
    def check_app(self, *_: object, silent: bool = False) -> None:
        """Ask GitHub for a newer release. ``silent`` = start-up check (no toast on error)."""
        mod = self._updater()
        if mod is None or not hasattr(mod, "check_app_update"):
            if not silent:
                self._app_state = "unavailable"
                self._render_app()
            return
        if (self._app_task is not None and self._app_task.running) or self._app_state in ("downloading", "installing"):
            return
        current = app_version()
        task = Task(lambda _t: mod.check_app_update(current), name="mat-check-app")
        task.done.connect(self._on_app_checked)
        task.failed.connect(self._on_app_check_failed)
        task.setProperty("silent", silent)
        self._app_task = task
        self._silent = silent
        if not silent:
            self._app_state = "checking"
            self._render_app()
        task.start()

    def check_app_silent(self) -> None:
        self.check_app(silent=True)

    @Slot(object)
    def _on_app_checked(self, info: Any) -> None:
        self._app_task = None
        settings.current().last_update_check = _dt.datetime.now().isoformat(timespec="seconds")
        settings.save_current()
        self._release = info
        if info is None:
            if not getattr(self, "_silent", False) or self._app_state != "available":
                self._app_state = "latest"
        else:
            self._app_state = "available"
        self._render_app()
        bus().update_available.emit(info)

    @Slot(str, str, object)
    def _on_app_check_failed(self, key: str, raw: str, params: dict) -> None:
        self._app_task = None
        log.info("update check failed: %s %s", key, raw[:300])
        if getattr(self, "_silent", False):
            return  # start-up check: network errors stay silent
        self._app_state = "error"
        self._app_error = lambda: check_error_text(key, params)  # re-translated on language switch
        self._render_app()
        Toast.show_message(self, self._app_error(), "error")

    def set_release(self, info: Any) -> None:
        """Show *info* as available (used by tests / start-up)."""
        self._release = info
        self._app_state = "available" if info is not None else "latest"
        self._render_app()

    def is_portable(self) -> bool:
        """Portable zip copy: never download Setup.exe, send the user to the release page instead."""
        mod = self._updater()
        fn = getattr(mod, "is_portable", None) if mod is not None else None
        try:
            return bool(fn()) if callable(fn) else False
        except Exception:  # noqa: BLE001
            log.exception("is_portable failed")
            return False

    def _release_page_url(self, info: Any = None) -> str:
        mod = self._updater()
        fn = getattr(mod, "release_page_url", None) if mod is not None else None
        if callable(fn):
            return str(fn(info))
        url = getattr(info, "html_url", "") or ""
        return url if url.startswith("https://") else f"{GITHUB_URL}/releases/latest"

    def _open_release_page(self, url: str = "") -> None:
        """Portable flow: open the release page and explain what to do (information, not an error)."""
        url = url if url.startswith("https://") else self._release_page_url(self._release)
        open_url(url)
        Toast.show_message(self, tr("update.portable_hint"), "info", 10000)

    def download_and_install(self) -> None:
        mod = self._updater()
        info = self._release
        if mod is None or info is None:
            return
        if self.is_portable():
            self._open_release_page(self._release_page_url(info))
            return
        if not hasattr(mod, "download_and_install_app"):
            return
        if self._be.is_busy():
            answer = QMessageBox.question(self, tr("update.title"), tr("update.confirm_busy_install"))
            if answer != QMessageBox.StandardButton.Yes:
                return
        fn = mod.download_and_install_app
        accepts_status = "status_cb" in inspect.signature(fn).parameters

        def work(t: Task) -> Any:
            kwargs: dict[str, Any] = {}
            if accepts_status:
                kwargs["status_cb"] = lambda key: t.report(("status", key, 0))
            return fn(info, lambda done, total: t.report(("progress", done, total)), t.cancel_event, **kwargs)

        task = Task(work, name="mat-install-app")
        task.progress.connect(self._on_install_progress)
        task.done.connect(self._on_install_done)
        task.failed.connect(self._on_install_failed)
        self._install_task = task
        self._app_state = "downloading"
        self._install_pct = 0
        self._install_status = "update.downloading"
        self._render_app()
        task.start()

    @Slot(object)
    def _on_install_progress(self, payload: Any) -> None:
        kind, a, b = payload
        if kind == "status":
            self._install_status = str(a)
        elif b:
            self._install_pct = int(a * 100 / b)
        self._render_app()

    @Slot(object)
    def _on_install_done(self, _path: Any) -> None:
        self._install_task = None
        self._app_state = "installing"
        self._render_app()
        if self._be.is_busy():
            self._be.cancel_all()
        # MainWindow.quit_for_update skips the "jobs running" dialog (Qt6 quit() sends close events).
        QTimer.singleShot(1500, bus().quit_for_update.emit)

    @Slot(str, str, object)
    def _on_install_failed(self, key: str, raw: str, params: dict) -> None:
        self._install_task = None
        cancelled = key == "error.cancelled"
        self._app_state = "available"
        self._render_app()
        if key == "update.portable_hint":  # updater.KEY_PORTABLE: raw_log is the release page URL
            self._open_release_page(raw.strip())
            return
        if not cancelled:
            log.warning("install failed: %s %s", key, raw[:500])
            detail = update_error_detail(key, params)
            Toast.show_message(self, f"{tr('update.failed')}: {detail}" if detail else tr("update.failed"), "error")

    def _cancel_install(self) -> None:
        if self._install_task is not None:
            self._install_task.cancel()
        else:
            self.release_panel.hide()

    @Slot(QUrl)
    def _on_changelog_link(self, url: QUrl) -> None:
        """Release-notes links: open https:// in the browser, ignore every other scheme."""
        if url.scheme().lower() == "https" and url.host():
            open_url(url.toString())
        else:
            log.warning("changelog link blocked: %s", url.toString()[:200])

    # ---- quit guard (MainWindow.closeEvent) -----------------------------------
    def is_updating(self) -> bool:
        """True while the Setup download or an engine update (not a mere check) is running."""
        install = self._install_task is not None and self._install_task.running
        engines = (self._engine_task is not None and self._engine_task.running
                   and self._engine_task_kind == "update")
        return install or engines

    def cancel_updates(self) -> None:
        for task in (self._install_task, self._engine_task):
            if task is not None and task.running:
                task.cancel()

    def _render_app(self) -> None:
        st = self._app_state
        busy = st in ("checking", "downloading")
        self.app_spinner.start() if st == "checking" else self.app_spinner.stop()
        self.btn_check.setEnabled(not busy and st != "installing" and self._updater() is not None)
        level, text = "info", tr("update.never_checked")
        if st == "checking":
            text = tr("update.checking")
        elif st == "latest":
            level, text = "success", tr("update.app_up_to_date", version=app_version())
        elif st in ("available", "downloading", "installing") and self._release is not None:
            level, text = "accent", tr("update.app_available", version=getattr(self._release, "version", "?"))
        elif st == "error":
            level, text = "error", self._app_error()
        elif st == "unavailable":
            level, text = "warning", tr("common.module_not_ready", feature=tr("update.title"))
        self.app_status.setText(text)
        set_prop(self.app_status, "status", level)
        self._paint_status_icon(level)

        show_panel = st in ("available", "downloading", "installing") and self._release is not None
        self.release_panel.setVisible(show_panel)
        if show_panel:
            body = getattr(self._release, "body", "") or tr("update.no_changelog")
            if self.changelog.property("body") != body:
                self.changelog.setMarkdown(body)
                self.changelog.setProperty("body", body)
            working = st == "downloading"
            self.install_bar.setVisible(working or st == "installing")
            self.install_label.setVisible(working or st == "installing")
            if st == "installing":
                self.install_bar.setValue(1000)
                self.install_label.setText(tr("update.installing"))
            elif working:
                pct = max(0, self._install_pct)
                self.install_bar.setValue(pct * 10)
                key = self._install_status or "update.downloading"
                self.install_label.setText(tr(key, pct=pct) if key == "update.downloading" else tr(key))
            self.btn_install.setEnabled(st == "available")
            self.btn_cancel_install.setText(tr("common.cancel") if working else tr("update.btn_later"))
            self.btn_cancel_install.setEnabled(st != "installing")

    def _paint_status_icon(self, level: str) -> None:
        rel, var = {
            "success": ("icons/check_circle.svg", "success"),
            "accent": ("icons/update.svg", "accent"),
            "error": ("icons/alert.svg", "danger"),
            "warning": ("icons/alert.svg", "warning"),
        }.get(level, ("icons/info.svg", "fg_muted"))
        self.app_status_icon.setPixmap(themed_icon(rel, var, 20).pixmap(20, 20))

    # ===================================================================== engines
    def check_engines(self, *_: object, silent: bool = False) -> None:
        """Compare installed engines with the latest releases.

        Manual check (button): ``force=True`` - every newer ffmpeg build counts. Silent start-up check:
        ``force=False`` - ffmpeg only when the installed build is >= 30 days old; errors stay quiet.
        """
        mod = self._updater()
        if mod is None or not hasattr(mod, "check_engine_updates"):
            if not silent:
                self._engine_msg = lambda: tr("common.module_not_ready", feature=tr("about.engines"))
                self._render_engines()
            return
        if self._engine_task is not None and self._engine_task.running:
            return
        fn = mod.check_engine_updates
        kwargs = {"force": True} if not silent and "force" in inspect.signature(fn).parameters else {}
        task = Task(lambda _t: fn(**kwargs), name="mat-check-engines")
        task.done.connect(self._on_engines_checked)
        task.failed.connect(self._on_engines_failed)
        self._engine_task = task
        self._engine_task_kind = "check"
        self._engine_force = not silent
        self._engine_silent = silent
        if not silent:
            self._engine_msg = lambda: tr("update.checking")
            self.engine_spinner.start()
        task.start()
        self._render_engines()  # silent too: buttons disabled while the check runs (no spinner)

    def check_engines_silent(self) -> None:
        self.check_engines(silent=True)

    def _engine_available(self, name: str, current: Any, latest: Any, force: bool) -> bool:
        mod = self._updater()
        fn = getattr(mod, "engine_update_available", None) if mod is not None else None
        if callable(fn):
            try:
                if "force" in inspect.signature(fn).parameters:
                    return bool(fn(name, current, latest, force=force))
                return bool(fn(name, current, latest))
            except Exception:  # noqa: BLE001
                log.exception("engine_update_available failed")
        return _fallback_outdated(name, current, latest)

    def badge_engines(self) -> list[str]:
        """Engines that justify the sidebar red dot: always ``force=False`` (ffmpeg >= 30 days old)."""
        pairs = getattr(self, "_latest_pairs", {})
        mod = self._updater()
        fn = getattr(mod, "updates_available", None) if mod is not None else None
        if callable(fn) and pairs:
            try:
                if "force" in inspect.signature(fn).parameters:
                    return list(fn(pairs, force=False))
                return list(fn(pairs))
            except Exception:  # noqa: BLE001
                log.exception("updates_available failed")
        return [n for n, (cur, latest) in pairs.items() if self._engine_available(n, cur, latest, False)]

    def _outdated(self, name: str) -> bool:
        current = getattr(self, "_latest_pairs", {}).get(name, (None, None))[0] or self._installed.get(name)
        return self._engine_available(name, current, self._latest.get(name), getattr(self, "_engine_force", False))

    @Slot(object)
    def _on_engines_checked(self, result: Any) -> None:
        self._engine_task = None
        self.engine_spinner.stop()
        self._latest_pairs = {k: tuple(v) for k, v in dict(result).items()}
        self._latest = {k: v[1] for k, v in self._latest_pairs.items()}
        for name in ENGINE_ROWS:
            if name not in self._latest_pairs:
                continue
            cur = self._latest_pairs[name][0]
            if not cur and not self._installed.get(name):
                self._engine_state[name] = "missing"
            else:
                self._engine_state[name] = "outdated" if self._outdated(name) else "ok"
        n = sum(1 for s in self._engine_state.values() if s in ("outdated", "missing"))
        self._engine_msg = ((lambda: tr("update.engines_n_available", count=n)) if n
                            else (lambda: tr("update.engines_all_latest")))
        self._render_engines()
        bus().engine_updates.emit(self.badge_engines())

    @Slot(str, str, object)
    def _on_engines_failed(self, key: str, raw: str, params: dict) -> None:
        self._engine_task = None
        self.engine_spinner.stop()
        log.info("engine check failed: %s %s", key, raw[:300])
        if not getattr(self, "_engine_silent", False):  # start-up check: network errors stay silent
            self._engine_msg = lambda: check_error_text(key, params)
        self._render_engines()  # always: re-enables the buttons the running check had disabled (QA round 2, N4)

    def pending_engines(self) -> list[str]:
        return [n for n in ENGINE_ROWS if self._engine_state.get(n) in ("outdated", "missing")]

    def update_engines(self) -> None:
        mod = self._updater()
        names = self.pending_engines()
        if mod is None or not names or not hasattr(mod, "update_engine"):
            return
        if self._be.is_busy():
            Toast.show_message(self, tr("update.engines_busy"), "warning")
            return
        if self._engine_task is not None and self._engine_task.running:
            return
        is_busy = self._be.is_busy

        def work(t: Task) -> dict[str, Any]:
            results: dict[str, Any] = {}
            for name in names:
                if t.cancelled:
                    break
                t.report((name, "start", 0, 0))
                try:
                    version = mod.update_engine(name, lambda d, tot, n=name: t.report((n, "progress", d, tot)),
                                                t.cancel_event, is_busy)
                    results[name] = version
                    t.report((name, "done", version, 0))
                except Exception as exc:  # noqa: BLE001 - per engine; keep going
                    key = getattr(exc, "key", "error.generic")
                    results[name] = None
                    params = getattr(exc, "params", None)
                    t.report((name, "error", key, getattr(exc, "raw_log", str(exc)),
                              dict(params) if isinstance(params, dict) else {}))
                    if key == "update.engines_busy":
                        break
            return results

        task = Task(work, name="mat-update-engines")
        task.progress.connect(self._on_engine_progress)
        task.done.connect(self._on_engines_updated)
        task.failed.connect(self._on_engines_failed)
        self._engine_task = task
        self._engine_task_kind = "update"
        self.engine_spinner.start()
        task.start()
        self._render_engines()

    @Slot(object)
    def _on_engine_progress(self, payload: Any) -> None:
        name, kind, a, b, *rest = payload
        w = self._engine_widgets.get(name)
        if w is None:
            return
        if kind == "start":
            self._engine_state[name] = "updating"
            w["bar"].setValue(0)
            self._engine_msg = lambda: tr("update.engine_updating", name=name)
        elif kind == "progress":
            if b:
                w["bar"].setValue(int(a * 1000 / b))
        elif kind == "done":
            self._engine_state[name] = "updated"
            pairs = getattr(self, "_latest_pairs", {})
            if name in pairs:  # now on the latest build: drop it from the red-dot list
                pairs[name] = (pairs[name][1], pairs[name][1])
            self._installed[name] = str(a)
            self._latest[name] = str(a) if name != "ffmpeg" else self._latest.get(name)
            w["bar"].setValue(1000)
            self._engine_msg = lambda: tr("update.engine_updated", name=name, version=engine_display(name, str(a)))
        elif kind == "error":
            self._engine_state[name] = "error"
            params = {"name": name, **(rest[0] if rest else {})}
            self._engine_msg = lambda: f"{name}: {update_error_detail(str(a), params) or tr('update.failed')}"
            log.warning("engine %s update failed: %s", name, b)
        self._render_engines()

    @Slot(object)
    def _on_engines_updated(self, results: Any) -> None:
        self._engine_task = None
        self.engine_spinner.stop()
        ok = [n for n, v in dict(results).items() if v]
        failed = [n for n, v in dict(results).items() if not v]
        if failed:
            Toast.show_message(self, tr("update.engines_failed", names=", ".join(failed)), "error")
        if ok:
            Toast.show_message(self, tr("update.engines_done", names=", ".join(ok)), "success")
            try:
                self._be.invalidate_engines()
            except Exception:  # noqa: BLE001
                log.exception("invalidate engines failed")
            bus().engines_changed.emit()
        self._render_engines()
        bus().engine_updates.emit(self.badge_engines())

    def _render_engines(self) -> None:
        working = self._engine_task is not None and self._engine_task.running
        for name in ENGINE_ROWS:
            w = self._engine_widgets[name]
            installed = self._installed.get(name)
            w["installed"].setText(engine_display(name, installed) if (installed or self._versions_task is None)
                                   else tr("common.loading"))
            if not installed and self._versions_task is None and self._versions_loaded:
                w["installed"].setText(tr("about.engine_missing"))
            w["installed"].setToolTip(installed or "")
            latest = self._latest.get(name)
            w["latest"].setText(engine_display(name, latest) if latest else "—")
            state = self._engine_state.get(name, "unknown")
            kind, key = {
                "ok": ("success", "update.engine_state_ok"),
                "outdated": ("accent", "update.engine_state_outdated"),
                "missing": ("warning", "update.engine_state_missing"),
                "updating": ("accent", "update.engine_state_updating"),
                "updated": ("success", "update.engine_state_updated"),
                "error": ("danger", "update.engine_state_error"),
            }.get(state, ("neutral", "update.engine_state_unknown"))
            w["status"].set_kind(kind)
            w["status"].setText(tr(key))
            w["bar"].setVisible(state == "updating" or (working and state == "updated"))
        pending = self.pending_engines()
        has_updater = self._updater() is not None
        self.btn_check_engines.setEnabled(not working and has_updater)
        self.btn_update_engines.setEnabled(bool(pending) and not working and has_updater)
        self.btn_update_engines.setText(
            tr("update.btn_update_n_engines", count=len(pending)) if pending else tr("update.btn_update_all_engines"))
        self.engine_status.setText(self._engine_msg() if self._engine_msg else tr("update.engines_hint"))

    # ===================================================================== misc
    def _open_logs(self) -> None:
        folder = paths.logs_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        open_path(folder)

    def _render_identity(self) -> None:
        self.app_name.setText(tr("app.name"))
        self.tagline.setText(tr("app.tagline"))
        self.version_badge.setText(tr("about.version", version=app_version()))
        self.date_label.setText(tr("about.release_date", date=format_date(release_date())))
        self.author_label.setText(tr("about.author", author=AUTHOR))
        accent = theme.manager().variables.get("accent", "#2f7bf5")
        shown = GITHUB_URL.removeprefix("https://")
        self.github.setText(f'<a href="{GITHUB_URL}" style="color:{accent}; text-decoration:none;">{shown}</a>')
        self.github.setToolTip(tr("about.github"))

    def retranslate(self) -> None:
        """Refresh every visible string from the active language."""
        self.header.retranslate()
        for card in (self.update_card, self.platforms_card, self.engines_card, self.license_card):
            card.retranslate()
        self._render_identity()
        self._retranslate_platforms()
        self.btn_check.setText(tr("about.btn_check_updates"))
        self.changelog_title.setText(tr("update.changelog"))
        install_key = "update.open_release_page" if self.is_portable() else "update.btn_download_install"
        self.btn_install.setText(tr(install_key).replace("&", "&&"))  # & is a mnemonic in buttons
        for lbl, key in zip(self.col_headers, ("about.col_engine", "about.col_installed", "about.col_latest",
                                               "about.col_status"), strict=True):
            lbl.setText(tr(key))
        self.btn_check_engines.setText(tr("update.btn_check_engines"))
        self.third_party.setText(tr("about.third_party_text"))
        self.license.setText(tr("about.license"))
        self.btn_logs.setText(tr("about.btn_open_logs"))
        self.btn_github.setText(tr("about.github"))
        self._render_app()
        self._render_engines()

    def on_theme_changed(self, *_: object) -> None:
        pix = QPixmap(str(paths.resource("icons/app.svg")))
        dpr = self.devicePixelRatioF() or 1.0
        if not pix.isNull():
            size = int(96 * dpr)
            pix = pix.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            pix.setDevicePixelRatio(dpr)
            self.logo.setPixmap(pix)
        self.github_icon.setPixmap(themed_icon("icons/github.svg", "fg_muted", 16).pixmap(16, 16))
        set_icon(self.btn_check, "icons/update.svg", "fg", 16)
        set_icon(self.btn_check_engines, "icons/search.svg", "fg", 16)
        set_icon(self.btn_update_engines, "icons/download.svg", "accent_fg", 16)
        set_icon(self.btn_install, "icons/download.svg", "accent_fg", 16)
        set_icon(self.btn_logs, "icons/log.svg", "fg", 16)
        set_icon(self.btn_github, "icons/external.svg", "fg", 16)
        self._render_identity()
        self._render_app()
