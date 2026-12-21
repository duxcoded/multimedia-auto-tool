"""Headless smoke test: start the real app (offscreen), switch pages/language/theme, quit.

    python scripts/smoke_ui.py
Exit code 0 means no exception escaped; any traceback fails the check.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# keep the smoke run away from the real user profile
_tmp = tempfile.mkdtemp(prefix="mat-smoke-")
os.environ.setdefault("MAT_DATA_DIR", os.path.join(_tmp, "data"))
os.environ.setdefault("MAT_CONFIG_DIR", os.path.join(_tmp, "config"))

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QTimer  # noqa: E402

from mat import app as mat_app  # noqa: E402
from mat.core import i18n, theme  # noqa: E402
from mat.core.i18n import tr  # noqa: E402
from mat.ui.main_window import MainWindow  # noqa: E402

errors: list[str] = []


def main() -> int:
    mat_app.setup_logging()
    app = mat_app.create_app([sys.argv[0]])
    win = MainWindow()
    win.show()

    def step1() -> None:
        try:
            assert win.windowTitle() == "Download", win.windowTitle()
            assert win.nav.count() == 5, win.nav.count()
            win.show_page("merge")
            assert win.stack.currentWidget() is win.merge_page
            win.show_page("settings")
            i18n.translator().load("vi")
            assert win.nav.item(0).text() == tr("nav.download") == "Tải xuống", win.nav.item(0).text()
            theme.apply("dark")
            assert theme.manager().effective == "dark"
            assert len(app.styleSheet()) > 1000 and "@" not in app.styleSheet().replace("@media", "")
            theme.apply("light")
            i18n.translator().load("en")
            assert win.nav.item(2).text() == "Merge" and win.nav.item(4).text() == "About"
            print("smoke: pages=%d lang=%s theme=%s qss=%d chars" % (
                win.stack.count(), i18n.translator().language, theme.manager().effective, len(app.styleSheet())))
        except Exception:  # noqa: BLE001 - report and exit non-zero
            import traceback

            errors.append(traceback.format_exc())
        finally:
            win.close()
            app.quit()

    QTimer.singleShot(500, step1)
    QTimer.singleShot(8000, app.quit)  # safety net
    code = app.exec()
    if errors:
        print("smoke FAILED:", *errors, sep="\n  ")
        return 1
    print("smoke OK (exit %d)" % code)
    return code


if __name__ == "__main__":
    sys.exit(main())
