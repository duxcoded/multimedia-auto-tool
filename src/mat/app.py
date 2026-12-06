"""QApplication bootstrap: logging -> settings -> engines -> i18n -> theme -> MainWindow."""

from __future__ import annotations

import logging
import logging.handlers
import sys

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from mat.core import engines, i18n, paths, settings, theme
from mat.core.version import app_version, release_date

log = logging.getLogger("mat.app")

LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUPS = 5


def setup_logging(level: int = logging.INFO) -> None:
    """Rotating file log (``logs/app.log``, 5 x 2 MB) plus stderr when a console exists."""
    root = logging.getLogger()
    if root.handlers:  # already configured (tests, re-entry)
        return
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    try:
        paths.logs_dir().mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            paths.log_file(), maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError as exc:  # read-only location etc. - never block start-up
        sys.stderr.write(f"mat: cannot open log file: {exc}\n")
    if sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        root.addHandler(sh)


def create_app(argv: list[str] | None = None) -> QApplication:
    """Create the QApplication with metadata, settings, i18n and theme applied (no window)."""
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontShowIconsInMenus, False)
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(paths.APP_NAME)
    app.setApplicationDisplayName(paths.APP_NAME)
    app.setOrganizationName(paths.ORG_NAME)
    app.setApplicationVersion(app_version())
    app.setWindowIcon(app_icon())

    paths.ensure_dirs()
    cfg = settings.load()
    settings.set_current(cfg)

    copied = engines.bootstrap_from_bundle()
    if copied:
        log.info("engines copied from bundle: %s", ", ".join(copied))
    missing = engines.missing()
    if missing:
        log.warning("engines missing: %s (update page will offer to download)", ", ".join(missing))

    i18n.translator().load(i18n.resolve_language(cfg.language))
    theme.apply(cfg.theme)
    from mat.ui.widgets.common import install_accessible_names  # noqa: PLC0415 - UI layer, loaded with the app

    install_accessible_names(app)  # icon-only buttons: tooltip -> accessible name (screen readers)
    return app


def app_icon() -> QIcon:
    """Prefer the multi-size .ico, fall back to the SVG."""
    ico = paths.resource("icons/app.ico")
    if ico.exists():
        return QIcon(str(ico))
    return QIcon(str(paths.resource("icons/app.svg")))


def main(argv: list[str] | None = None) -> int:
    """Program entry point (``python -m mat`` / PyInstaller)."""
    setup_logging()
    log.info("%s %s (%s) starting; frozen=%s", paths.APP_NAME, app_version(), release_date(), paths.is_frozen())
    app = create_app(argv)

    from mat.ui.main_window import MainWindow  # imported late so core can be used headless

    window = MainWindow()
    window.show()
    code = app.exec()
    log.info("exit code %s", code)
    return code
