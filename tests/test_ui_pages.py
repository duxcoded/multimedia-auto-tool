"""Offscreen UI tests against the fakes in ``tests/fakes`` (no engines, no network)."""

from __future__ import annotations

import dataclasses
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QScrollArea, QWidget

from fakes import FakeBackend, make_media_info
from fakes.fake_core import HwCaps, make_pick
from mat import app as mat_app
from mat.core import i18n, pagepick, settings, theme
from mat.ui.backend import set_backend
from mat.ui.widgets.common import combo_value, set_combo_value
from mat.ui.widgets.job_row import JobRow

# Core tests use ``QCoreApplication.instance() or QCoreApplication()``; widgets need a QApplication, and
# only one application object can exist per process. Creating it at collection time (before any test
# runs) lets both suites share it whatever the execution order.
_QAPP = QApplication.instance() or QApplication(["pytest"])


def wait_until(cond: Callable[[], bool], timeout_ms: int = 3000) -> bool:
    """Process events until ``cond()`` (worker threads report through queued signals)."""
    end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < end:
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def pump(ms: int = 50) -> None:
    wait_until(lambda: False, ms)


def flush_deletes() -> None:
    """processEvents() does not run deleteLater(): leaked windows would slow every later restyle."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump()


@pytest.fixture
def fake() -> Iterator[FakeBackend]:
    be = FakeBackend()
    set_backend(be)
    yield be
    set_backend(None)


@pytest.fixture
def app(fake: FakeBackend) -> QApplication:  # noqa: ARG001 - backend must be set before pages exist
    qapp = mat_app.create_app(["pytest"])
    cfg = settings.current()
    cfg.check_updates_on_start = False
    i18n.translator().load("en")
    theme.apply("light")
    return qapp


@pytest.fixture
def win(app: QApplication) -> Iterator[QWidget]:  # noqa: ARG001
    from mat.ui.main_window import MainWindow

    w = MainWindow()
    w.resize(1100, 720)
    w.show()
    pump()
    yield w
    w._quit_confirmed = True  # noqa: SLF001 - fake jobs may be "running"
    w.close()
    w.deleteLater()
    flush_deletes()


def visible_texts(root: QWidget) -> list[str]:
    out: list[str] = []
    for w in root.findChildren(QWidget):
        if not w.isVisibleTo(root):
            continue
        if isinstance(w, (QLabel, QAbstractButton)) and w.text():
            out.append(w.text())
    return out


# --------------------------------------------------------------------------- language / theme
def test_language_switch_retranslates_every_page(win: QWidget) -> None:
    translator = i18n.translator()
    pages = [win.download_page, win.convert_page, win.merge_page, win.settings_page, win.about_page]
    for i in range(len(pages)):
        win.show_page(i)
        pump()
    english = [visible_texts(p) for p in pages]

    translator.load("vi")
    pump()
    vietnamese = [visible_texts(p) for p in pages]
    for en, vi in zip(english, vietnamese, strict=True):
        assert en != vi
    assert "Tải xuống" in vietnamese[0]
    assert win.nav.item(1).text() == "Chuyển đổi"
    assert not translator._missing, f"missing i18n keys: {translator._missing}"  # noqa: SLF001
    for texts in vietnamese:
        raw = [t for t in texts if "." in t and " " not in t and t.split(".")[0] in
               {"app", "nav", "download", "convert", "merge", "settings", "about", "update", "common", "error"}]
        assert not raw, f"raw i18n keys on screen: {raw}"

    translator.load("en")
    pump()
    assert [visible_texts(p) for p in pages][0] == english[0]


def test_settings_language_combo_applies_instantly(win: QWidget) -> None:
    sp = win.settings_page
    assert set_combo_value(sp.language, "vi")
    pump()
    assert i18n.translator().language == "vi"
    assert settings.current().language == "vi"
    assert win.download_page.header.title.text() == "Tải xuống"


def test_theme_switch_changes_stylesheet(win: QWidget) -> None:
    app = QApplication.instance()
    light = app.styleSheet()
    win.settings_page.theme.button("dark").click()
    pump()
    assert theme.manager().effective == "dark"
    assert app.styleSheet() != light
    assert settings.current().theme == "dark"
    win.settings_page.theme.button("light").click()
    pump()
    assert app.styleSheet() == light


# --------------------------------------------------------------------------- JobRow
def test_job_row_reacts_to_job_signals(app: QApplication) -> None:  # noqa: ARG001
    from fakes.fake_core import FakeJob

    job = FakeJob("j1", None, title="Clip")
    row = JobRow("j1", "Clip", "download", Path.home())
    row.bind(job)
    assert row.state == "queued"
    job.progress.emit(42.0, "3 MiB/s", "00:10")
    pump()
    assert row.state == "running"
    assert row.bar.value() == 420
    assert row.state_label.text() == "42%"
    assert "3 MiB/s" in row.meta_label.full_text()
    job.status_changed.emit("download.status.merging")
    pump()
    assert i18n.tr("download.status.merging") in row.meta_label.full_text()
    job.finished.emit(str(Path.home() / "Clip [abc].mkv"))  # webm -> mkv: the real extension is shown
    pump()
    assert row.state == "done"
    assert row.title_label.full_text() == "Clip [abc].mkv"
    assert row.btn_open.isVisibleTo(row) and not row.btn_cancel.isVisibleTo(row)


def test_job_row_failure_uses_error_params(app: QApplication) -> None:  # noqa: ARG001
    from fakes.fake_core import FakeJob

    job = FakeJob("j2", None)
    row = JobRow("j2", "x", "download", None)
    row.bind(job)
    job.error_params = {"path": r"D:\nope"}
    job.failed.emit("error.output_dir", "PermissionError: denied")
    pump()
    assert row.state == "failed"
    assert row.error_text() == i18n.tr("error.output_dir", path=r"D:\nope")
    assert "PermissionError" in row.raw_log
    assert row.btn_retry.isVisibleTo(row) and row.btn_details.isVisibleTo(row)


def test_job_row_cancel_and_encoder(app: QApplication) -> None:  # noqa: ARG001
    from fakes.fake_core import FakeJob

    job = FakeJob("j3", None)
    row = JobRow("j3", "a.mov", "convert", Path.home())
    row.bind(job)
    job.used_encoder = "hevc_qsv"
    job.progress.emit(10.0, "2.1x", "")
    pump()
    assert "hevc_qsv" in row.meta_label.full_text()
    job.cancelled.emit()
    pump()
    assert row.state == "cancelled"
    assert row.btn_retry.isVisibleTo(row)


# --------------------------------------------------------------------------- Download page
def test_download_analyze_and_queue(win: QWidget, fake: FakeBackend, tmp_path: Path) -> None:
    dp = win.download_page
    url = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    fake.media[url] = make_media_info(url, title="Big Buck Bunny", duration=634)
    dp.url_edit.setPlainText(url)
    dp.btn_analyze.click()
    assert wait_until(lambda: dp.preview_title.full_text() == "Big Buck Bunny"
                      if hasattr(dp.preview_title, "full_text") else dp.preview_title.text() == "Big Buck Bunny")
    assert "10:34" in dp.preview_duration.text()

    dp.output.set_path(str(tmp_path / "out"))
    set_combo_value(dp.quality, "1080")
    opts = dp.build_options(url)
    assert opts.url == url and opts.quality == "1080" and Path(opts.output_dir) == tmp_path / "out"

    dp.url_edit.setPlainText(url + "\nhttps://soundcloud.com/a/b")
    dp.btn_download.click()
    pump()
    q = dp._queue  # noqa: SLF001
    assert [o.url for o in q.added] == [url, "https://soundcloud.com/a/b"]
    assert len(dp.queue_panel.rows()) == 2
    assert (tmp_path / "out").is_dir()

    job_id = q.last_id()
    q.start(job_id)
    q.fail(job_id, "error.login_required", "ERROR: login")
    pump()
    row = dp.queue_panel.row(job_id)
    assert row.state == "failed"
    assert row.error_text() == i18n.tr("error.login_required")


def test_download_without_analyze_and_invalid_url(win: QWidget) -> None:
    dp = win.download_page
    dp.url_edit.setPlainText("not a link")
    dp.btn_download.click()
    pump()
    assert dp._queue.added == []  # noqa: SLF001
    dp.url_edit.setPlainText("https://vimeo.com/76979871")
    dp.btn_download.click()
    pump()
    assert len(dp._queue.added) == 1  # noqa: SLF001


def test_download_audio_mode_options(win: QWidget) -> None:
    dp = win.download_page
    dp.mode.button("audio").click()
    set_combo_value(dp.audio_format, "flac")
    opts = dp.build_options("https://soundcloud.com/a/b")
    assert opts.mode == "audio" and opts.audio_format == "flac"
    assert settings.current().download_mode == "audio"


# --------------------------------------------------------------------------- Convert page
def _files(tmp_path: Path, *names: str) -> list[str]:
    out = []
    for n in names:
        p = tmp_path / n
        p.write_bytes(b"\0")
        out.append(str(p))
    return out


def test_convert_hi_res_badges_and_upsample_warning(win: QWidget, tmp_path: Path) -> None:
    win.show_page("convert")
    cp = win.convert_page
    assert not cp.table.isVisibleTo(cp) and not cp.source_count.isVisibleTo(cp)
    cp.add_paths(_files(tmp_path, "master.flac"))
    assert wait_until(lambda: not cp.probing)
    assert cp.table.rowCount() == 1 and cp.table.isVisibleTo(cp)
    cp.tabs.setCurrentIndex(1)
    set_combo_value(cp.apreset, "flac")
    set_combo_value(cp.sample_rate, "96000")
    set_combo_value(cp.bit_depth, "24")
    pump()
    assert cp.badge_lossless.isVisibleTo(cp) and cp.badge_hires.isVisibleTo(cp)
    assert not cp.upsample_banner.isVisibleTo(cp)

    set_combo_value(cp.apreset, "mp3_320")
    pump()
    assert not cp.badge_hires.isVisibleTo(cp) and not cp.badge_lossless.isVisibleTo(cp)

    cp.clear_sources()
    cp.add_paths(_files(tmp_path, "song.mp3"))
    assert wait_until(lambda: not cp.probing)
    set_combo_value(cp.apreset, "flac")
    set_combo_value(cp.sample_rate, "96000")
    set_combo_value(cp.bit_depth, "24")
    pump()
    assert cp.upsample_banner.isVisibleTo(cp)
    assert "mp3" in cp.upsample_banner.text.text().lower()


def test_convert_queue_gets_options_info_and_caps(win: QWidget, fake: FakeBackend, tmp_path: Path) -> None:
    win.show_page("convert")
    cp = win.convert_page
    assert wait_until(lambda: cp._hw_state == "done")  # noqa: SLF001
    cp.add_paths(_files(tmp_path, "clip.mp4", "notes.txt"))
    assert wait_until(lambda: not cp.probing)
    assert cp.table.rowCount() == 1  # .txt is not a media file
    cp.tabs.setCurrentIndex(0)
    set_combo_value(cp.vpreset, "mp4_h265")
    cp.chk_hw.setChecked(True)
    cp.btn_convert.click()
    pump()
    q = cp._queue  # noqa: SLF001
    assert len(q.added) == 1
    opts = q.added[0]
    assert opts.kind == "video" and opts.preset == "mp4_h265" and opts.hw_accel is True
    assert q.added_info[0] is not None  # FileInfo handed over: no second probe in the job
    assert q.caps is fake.caps  # jobs run on GPU only if the UI passes the detected caps


def test_hw_detection_saves_cache_on_gui_thread(win: QWidget, fake: FakeBackend) -> None:
    fake.cached_caps = None
    win.show_page("convert")
    cp = win.convert_page
    assert wait_until(lambda: cp._hw_state == "done")  # noqa: SLF001
    assert fake.hw_detections == 1
    assert settings.current().hw_caps_cache.get("h264_nvenc") is True
    assert "NVENC" in cp.hw_status.text()

    # cached caps: no new detection; Settings "Re-detect" forces one
    fake.cached_caps = HwCaps(h264_qsv=True)
    win.show_page("settings")
    win.settings_page.btn_redetect.click()
    assert wait_until(lambda: fake.hw_detections == 2)
    pump()
    assert cp._caps is fake.caps  # noqa: SLF001 - shared through the UI bus


def test_convert_form_fits_minimum_window(win: QWidget) -> None:
    i18n.translator().load("vi")
    win.showNormal()
    win.resize(1000, 680)
    win.show_page("convert")
    pump(200)
    cp = win.convert_page
    area = cp.findChild(QScrollArea)
    assert area.widget().minimumSizeHint().width() <= area.viewport().width()
    assert not cp.video_grid.is_wide  # one pair per row in Vietnamese at 1000 px
    win.resize(1500, 900)
    pump(200)
    assert cp.video_grid.is_wide


# --------------------------------------------------------------------------- About / update badge
def test_about_date_and_author(win: QWidget) -> None:
    ap = win.about_page
    from mat.core import version

    i18n.translator().load("vi")
    pump()
    assert "Tác giả: dunx" in ap.author_label.text()
    y, m, d = version.release_date().split("-")
    assert f"{d}/{m}/{y}" in ap.date_label.text()
    i18n.translator().load("en")
    pump()
    assert "Author: dunx" in ap.author_label.text()


def test_update_available_shows_badge_and_changelog(win: QWidget, fake: FakeBackend) -> None:
    fake.updater.release = fake.updater.sample_release("1.1.0")
    assert not win.update_badge
    win.about_page.check_app()
    assert wait_until(lambda: win.update_badge)
    assert win.about_page.release_panel.isVisibleTo(win.about_page)
    assert "1.1.0" in win.about_page.app_status.text()


def test_portable_opens_release_page_instead_of_installing(win: QWidget, fake: FakeBackend,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    import mat.ui.about_page as about_mod

    opened: list[str] = []
    monkeypatch.setattr(about_mod, "open_url", opened.append)
    fake.updater.portable = True
    info = fake.updater.sample_release("1.1.0")
    info = type(info)(**{**info.__dict__, "html_url": "https://github.com/duxcoded/multimedia-auto-tool/releases/tag/v1.1.0"})
    ap = win.about_page
    ap.set_release(info)
    ap.retranslate()
    assert ap.btn_install.text() == i18n.tr("update.open_release_page")
    ap.btn_install.click()
    pump()
    assert opened == [info.html_url]
    assert "download_and_install_app" not in fake.updater.calls
    assert ap._app_state == "available"  # noqa: SLF001 - nothing was installed
    from mat.ui.widgets.toast import Toast

    toasts = Toast.active(win)
    assert toasts and toasts[-1].property("level") == "info"


def test_portable_error_from_core_is_information_not_failure(win: QWidget, fake: FakeBackend,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    import mat.ui.about_page as about_mod

    opened: list[str] = []
    monkeypatch.setattr(about_mod, "open_url", opened.append)
    fake.updater.portable_raise = True  # UI thinks it is installed, core refuses (portable.txt found)
    ap = win.about_page
    ap.set_release(fake.updater.sample_release("1.1.0"))
    ap.retranslate()
    assert ap.btn_install.text() == i18n.tr("update.btn_download_install").replace("&", "&&")
    ap.btn_install.click()
    assert wait_until(lambda: bool(opened))
    pump()
    assert opened == ["https://github.com/duxcoded/multimedia-auto-tool/releases/latest"]
    from mat.ui.widgets.toast import Toast

    levels = [t.property("level") for t in Toast.active(win)]
    assert "info" in levels and "error" not in levels
    assert ap._app_state == "available"  # noqa: SLF001


def test_engine_badge_uses_force_false_but_manual_table_force_true(win: QWidget, fake: FakeBackend) -> None:
    fake.updater.engine_result = {"yt-dlp": ("2026.12.06", "2026.12.06"), "ffmpeg": ("20261201", "20261205"),
                                  "deno": ("2.9.8", "2.9.8")}
    ap = win.about_page
    ap.check_engines_silent()
    assert wait_until(lambda: ap._engine_task is None)  # noqa: SLF001
    pump()
    assert not win.update_badge  # ffmpeg 4 days old: no red dot
    assert ap.pending_engines() == []
    ap.check_engines()  # manual: force=True shows the newer ffmpeg build
    assert wait_until(lambda: ap._engine_task is None)  # noqa: SLF001
    pump()
    assert ap.pending_engines() == ["ffmpeg"]
    assert not win.update_badge
    fake.updater.engine_result["ffmpeg"] = ("20261001", "20261205")
    ap.check_engines_silent()
    assert wait_until(lambda: win.update_badge)


def test_silent_check_ignores_network_errors(win: QWidget, fake: FakeBackend) -> None:
    fake.updater.fail_check = "error.network"
    win.about_page.check_app_silent()
    pump(300)
    assert not win.update_badge


def test_engine_update_refused_while_jobs_run(win: QWidget, fake: FakeBackend) -> None:
    ap = win.about_page
    win.show_page("about")
    ap.check_engines()
    assert wait_until(lambda: bool(ap.pending_engines()))
    dq = fake.download_queue()
    dq.add(object())
    ap.update_engines()
    pump()
    assert "update_engine" not in " ".join(map(str, fake.updater.calls))


# --------------------------------------------------------------------------- quit / update guard (review round 2)
def _record_questions(monkeypatch: pytest.MonkeyPatch, answer: str = "No") -> list[str]:
    import mat.ui.main_window as mw_mod
    from PySide6.QtWidgets import QMessageBox

    asked: list[str] = []

    def question(_parent: object, _title: str, text: str, *_a: object, **_kw: object) -> object:
        asked.append(text)
        return getattr(QMessageBox.StandardButton, answer)

    monkeypatch.setattr(mw_mod.QMessageBox, "question", staticmethod(question))
    return asked


def test_install_done_quits_without_asking(win: QWidget, fake: FakeBackend,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    import mat.ui.main_window as mw_mod

    asked = _record_questions(monkeypatch)
    quits: list[int] = []
    monkeypatch.setattr(mw_mod.QApplication, "quit", staticmethod(lambda: quits.append(1)))
    shutdowns: list[int] = []
    monkeypatch.setattr(fake, "shutdown", lambda timeout_ms=10000: shutdowns.append(timeout_ms))
    fake.download_queue().add(object())  # a job is "running": closeEvent would normally ask
    ap = win.about_page
    ap.set_release(fake.updater.sample_release("1.1.0"))
    ap._on_install_done(None)  # noqa: SLF001 - Setup launched
    assert wait_until(lambda: bool(quits), 4000)
    assert win._quit_confirmed  # noqa: SLF001
    win.close()  # what QApplication.quit() does in Qt 6: close events must be accepted silently
    pump()
    assert not win.isVisible()
    assert asked == []
    assert shutdowns == [5000]  # once, not again in closeEvent


def test_close_while_engine_update_runs_asks_then_cancels(win: QWidget, fake: FakeBackend,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    ap = win.about_page
    ap.check_engines()
    assert wait_until(lambda: bool(ap.pending_engines()))
    fake.updater.engine_block.clear()  # update_engine now hangs until set()
    try:
        ap.update_engines()
        assert ap.is_updating()
        asked = _record_questions(monkeypatch, "No")
        win.close()
        pump()
        assert asked == [i18n.tr("common.confirm_quit_updating")]
        assert win.isVisible() and ap.is_updating()
        asked = _record_questions(monkeypatch, "Yes")
        win.close()
        pump()
        assert asked == [i18n.tr("common.confirm_quit_updating")]
        assert not win.isVisible()
        assert ap._engine_task is not None and ap._engine_task.cancelled  # noqa: SLF001
    finally:
        fake.updater.engine_block.set()
    assert wait_until(lambda: ap._engine_task is None)  # noqa: SLF001


def test_silent_engine_check_disables_buttons_without_spinner(win: QWidget, fake: FakeBackend,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    ap = win.about_page
    fake.updater.engine_block.clear()
    try:
        ap.check_engines_silent()
        pump()
        assert not ap.btn_check_engines.isEnabled()
        assert not ap.btn_update_engines.isEnabled()
        assert not ap.engine_spinner.spinning
        assert not ap.is_updating()  # a check is not an update: closing does not ask about it
        asked = _record_questions(monkeypatch, "No")
        win.close()
        pump()
        assert asked == []
    finally:
        fake.updater.engine_block.set()
    assert wait_until(lambda: ap._engine_task is None)  # noqa: SLF001
    pump()
    assert ap.btn_check_engines.isEnabled()


def test_engine_and_app_messages_follow_language_switch(win: QWidget, fake: FakeBackend) -> None:
    ap = win.about_page
    translator = i18n.translator()
    try:
        ap.check_engines()
        assert wait_until(lambda: ap._engine_task is None)  # noqa: SLF001
        pump()
        n = len(ap.pending_engines())
        key = "update.engines_n_available" if n else "update.engines_all_latest"
        assert ap.engine_status.text() == i18n.tr(key, count=n)
        fake.updater.fail_check = "error.network"
        ap.check_app()
        assert wait_until(lambda: ap._app_state == "error")  # noqa: SLF001
        en_engine, en_app = ap.engine_status.text(), ap.app_status.text()
        translator.load("vi")
        pump()
        assert ap.engine_status.text() == i18n.tr(key, count=n) != en_engine
        assert ap.app_status.text() == f"{i18n.tr('update.check_failed')}: {i18n.tr('error.network')}" != en_app
    finally:
        translator.load("en")
    pump()
    assert ap.engine_status.text() == en_engine


def test_changelog_links_open_https_only(win: QWidget, monkeypatch: pytest.MonkeyPatch) -> None:
    import mat.ui.about_page as about_mod
    from PySide6.QtCore import QUrl

    opened: list[str] = []
    monkeypatch.setattr(about_mod, "open_url", opened.append)
    cl = win.about_page.changelog
    assert not cl.openExternalLinks() and not cl.openLinks()
    for bad in ("file:///C:/Windows/System32/calc.exe", "http://example.com/x", "ms-settings:privacy",
                "javascript:alert(1)", "//server/share/a.exe"):
        cl.anchorClicked.emit(QUrl(bad))
    cl.anchorClicked.emit(QUrl("https://github.com/duxcoded/multimedia-auto-tool/releases"))
    assert opened == ["https://github.com/duxcoded/multimedia-auto-tool/releases"]


def test_startup_cleans_updater_temp_in_background(win: QWidget, fake: FakeBackend) -> None:  # noqa: ARG001
    from mat.core.version import app_version

    assert wait_until(lambda: "cleanup_temp" in fake.updater.calls)
    assert fake.updater.cleanup_versions == [app_version()]

# --------------------------------------------------------------------------- QA round 1 (m1-m7)
def _fake_work_area(monkeypatch: pytest.MonkeyPatch, rect: tuple[int, int, int, int]) -> None:
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QScreen

    monkeypatch.setattr(QScreen, "availableGeometry", lambda _self: QRect(*rect))


def test_first_run_window_fits_small_work_area(app: QApplication, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ARG001
    from mat.ui import main_window as mw_mod

    _fake_work_area(monkeypatch, (0, 0, 1280, 752))  # 1920x1200 @150 % minus the taskbar
    settings.current().window_geometry = ""
    settings.current().window_maximized = False
    w = mw_mod.MainWindow()
    try:
        assert (w.width(), w.height()) == (1120, 680)  # height: min(760, 90 % of 752) -> kept >= 680 minimum
        assert w.x() >= 0 and w.y() >= 0
        assert w.x() + w.width() + mw_mod.FRAME_W <= 1280
        assert w.y() + w.height() + mw_mod.FRAME_H <= 752
        assert abs((w.x() + (w.width() + mw_mod.FRAME_W) / 2) - 640) <= 1  # centred
        # saved geometry from a bigger / other monitor: clamped into this work area
        w.resize(1600, 1000)
        w.move(900, 500)
        w.fit_to_screen()
        assert w.x() >= 0 and w.y() >= 0
        assert w.x() + w.width() + mw_mod.FRAME_W <= 1280
        assert w.y() + w.height() + mw_mod.FRAME_H <= 752
    finally:
        w._quit_confirmed = True  # noqa: SLF001
        w.close()
        w.deleteLater()
        flush_deletes()


def test_tiny_work_area_lowers_minimum_and_page_scrolls(app: QApplication,  # noqa: ARG001
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    from mat.ui import main_window as mw_mod

    _fake_work_area(monkeypatch, (0, 0, 1024, 600))
    settings.current().window_geometry = ""
    w = mw_mod.MainWindow()
    try:
        w.show()
        w.show_page("convert")
        pump()
        assert w.y() + w.height() + mw_mod.FRAME_H <= 600
        area = w.convert_page.findChild(QScrollArea, "pageScroll")
        btn = w.convert_page.btn_convert
        area.ensureWidgetVisible(btn)  # the main action is always reachable by scrolling
        pump()
        top_left = btn.mapTo(area.viewport(), btn.rect().topLeft())
        assert 0 <= top_left.y() and top_left.y() + btn.height() <= area.viewport().height()
    finally:
        w._quit_confirmed = True  # noqa: SLF001
        w.close()
        w.deleteLater()
        flush_deletes()


def test_long_job_name_does_not_resize_window(win: QWidget, tmp_path: Path) -> None:
    long_name = ("Very long title " * 19)[:300]
    before = win.size()
    dp = win.download_page
    dp.url_edit.setPlainText("https://vimeo.com/" + "1" * 250)
    dp.btn_download.click()
    pump()
    q = dp._queue  # noqa: SLF001
    jid = q.last_id()
    q.start(jid)
    q.emit_progress(jid, 40.0, "1.2MiB", "00:10")
    q.finish(jid, str(tmp_path / (long_name + ".mp4")))
    pump()
    row = dp.queue_panel.row(jid)
    row.title_label.setText(long_name)
    pump(150)
    assert win.size() == before
    assert row.title_label.minimumSizeHint().width() <= 40 and row.title_label.sizeHint().width() <= 40
    assert row.meta_label.minimumSizeHint().width() <= 40
    assert row.title_label.full_text() == long_name and row.title_label.text() != long_name  # elided


def test_preview_title_is_clamped_to_two_whole_lines(win: QWidget, fake: FakeBackend) -> None:
    from PySide6.QtGui import QFontMetrics, QFontMetricsF

    dp = win.download_page
    url = "https://www.youtube.com/watch?v=dM9oozHmNPc"
    title = "Love Can Make Your Heart Go Crazy - Tokyo Square (Lofi Cover) | Lyrics & Vietsub " * 3
    fake.media[url] = make_media_info(url, title=title, duration=233)
    dp.url_edit.setPlainText(url)
    dp.btn_analyze.click()
    assert wait_until(lambda: dp.preview_title.full_text() == title)
    pump(100)
    lbl = dp.preview_title
    lines = lbl.shown_lines()
    assert len(lines) == 2 and lines[-1].endswith("…")
    spacing = QFontMetricsF(lbl.font()).lineSpacing()
    assert spacing * 2 <= lbl.height() < QFontMetrics(lbl.font()).lineSpacing() * 2.5  # 2 whole lines, no 3rd
    assert lbl.toolTip() == title
    fake.media[url] = make_media_info(url, title="Short", duration=10)
    dp.btn_analyze.click()
    assert wait_until(lambda: dp.preview_title.full_text() == "Short")
    pump(50)
    assert lbl.shown_lines() == ["Short"] and lbl.toolTip() == ""


def test_toasts_stay_clear_of_job_row_buttons(win: QWidget, tmp_path: Path) -> None:
    from PySide6.QtCore import QRect

    from mat.ui.widgets.toast import Toast

    dp = win.download_page
    for i in range(3):
        dp.url_edit.setPlainText(f"https://vimeo.com/{i + 1}")
        dp.btn_download.click()
        pump()
    q = dp._queue  # noqa: SLF001
    for jid in list(q.job_map):
        q.start(jid)
        q.finish(jid, str(tmp_path / f"{jid}.mp4"))
    pump()
    area = dp.findChild(QScrollArea, "pageScroll")
    area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())  # queue in view
    pump()
    for i in range(5):
        Toast.show_message(win, f"Downloaded: a fairly long file name number {i}.mp4", "success")
    pump(250)
    toasts = Toast.active(win)
    visible = [t for t in toasts if not t._closing]  # noqa: SLF001
    assert len(visible) <= 3
    assert visible[-1].geometry().top() <= 20  # newest on top, flush with the top edge
    buttons = []
    for row in dp.queue_panel.rows():
        for b in (row.btn_cancel, row.btn_open, row.btn_remove, row.btn_retry, row.btn_details):
            if b.isVisible():
                buttons.append(QRect(b.mapTo(win, b.rect().topLeft()), b.size()))
    assert buttons
    for t in visible:
        assert not any(t.geometry().intersects(r) for r in buttons)


def test_cancelled_convert_row_has_its_own_hint(app: QApplication) -> None:  # noqa: ARG001
    for lang in ("en", "vi"):
        i18n.translator().load(lang)
        conv = JobRow("c1", "clip.mp4", kind="convert")
        conv.on_cancelled()
        dl = JobRow("d1", "clip.mp4", kind="download")
        dl.on_cancelled()
        assert conv.meta_label.full_text() == i18n.tr("convert.status.cancelled_hint")
        assert dl.meta_label.full_text() == i18n.tr("common.status.cancelled_hint")
        assert conv.meta_label.full_text() != dl.meta_label.full_text()
        conv.deleteLater()
        dl.deleteLater()
    i18n.translator().load("en")
    flush_deletes()


def test_vietnamese_has_no_stray_english_terms(resources: Path) -> None:
    import json
    import re

    vi = json.loads((resources / "i18n" / "vi.json").read_text(encoding="utf-8"))
    words = re.compile(r"\b(file|engine|log|link|playlist|preset|clipboard|thumbnail|codec|lossless|lossy|job|"
                       r"output|download|update)\b", re.IGNORECASE)
    allowed = {"app.name", "convert.preset.alac"}  # product names: "Download", "Apple Lossless"
    stray = {k: v for k, v in vi.items() if k not in allowed and words.search(re.sub(r"\{\w+\}", "", v))}
    assert not stray, stray


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_rate_limit_shows_core_key_with_reset_time(win: QWidget, fake: FakeBackend, lang: str) -> None:
    i18n.translator().load(lang)
    try:
        ap = win.about_page
        fake.updater.fail_check = "update.rate_limited"
        fake.updater.fail_params = {"time": "14:05"}
        ap.check_app()
        assert wait_until(lambda: ap._app_state == "error")  # noqa: SLF001
        expected = f"{i18n.tr('update.check_failed')}: {i18n.tr('update.rate_limited', time='14:05')}"
        assert ap.app_status.text() == expected and "14:05" in expected
        assert i18n.tr("update.failed") not in ap.app_status.text()
        fake.updater.fail_engine_check = "update.rate_limited"
        ap.check_engines()
        assert wait_until(lambda: ap._engine_task is None)  # noqa: SLF001
        pump()
        assert ap.engine_status.text() == expected
        # no reset time: "in about an hour" wording, never an empty placeholder
        fake.updater.fail_params = {}
        ap.check_app()
        assert wait_until(lambda: ap._app_task is None)  # noqa: SLF001
        pump()
        assert ap.app_status.text().endswith(i18n.tr("update.rate_limited_later"))
        # generic core failure: no misleading "Update failed" detail
        fake.updater.fail_check = "update.failed"
        ap.check_app()
        assert wait_until(lambda: ap._app_task is None)  # noqa: SLF001
        pump()
        assert ap.app_status.text() == i18n.tr("update.check_failed_generic")
    finally:
        i18n.translator().load("en")


def test_engine_update_error_params_reach_the_message(win: QWidget, fake: FakeBackend) -> None:
    ap = win.about_page
    ap.check_engines()
    assert wait_until(lambda: bool(ap.pending_engines()))
    name = ap.pending_engines()[0]
    ap._on_engine_progress((name, "error", "update.engine_locked", "locked", {"name": name}))  # noqa: SLF001
    assert ap.engine_status.text() == f"{name}: {i18n.tr('update.engine_locked', name=name)}"
    ap._on_engine_progress((name, "error", "update.rate_limited", "x", {"time": "09:30"}))  # noqa: SLF001
    assert "09:30" in ap.engine_status.text()

# --------------------------------------------------------------------------- missing core
def test_pages_build_when_core_modules_missing(app: QApplication) -> None:  # noqa: ARG001
    be = FakeBackend(missing=("downloader", "converter", "hwaccel", "updater"))
    set_backend(be)
    from mat.ui.main_window import MainWindow

    w = MainWindow()
    w.show()
    pump(100)
    try:
        assert w.download_page.banner.isVisibleTo(w.download_page)
        assert not w.download_page.btn_download.isEnabled() or w.download_page.banner.isVisibleTo(w.download_page)
        w.show_page("convert")
        pump()
        assert w.convert_page.banner.isVisibleTo(w.convert_page)
        assert w.about_page._app_state == "unavailable"  # noqa: SLF001
        w.download_page.url_edit.setPlainText("https://vimeo.com/1")
        w.download_page.btn_download.click()  # must not raise
        pump()
    finally:
        w.close()
        w.deleteLater()
        flush_deletes()
        set_backend(None)


def test_combo_value_round_trip(app: QApplication) -> None:  # noqa: ARG001
    from PySide6.QtWidgets import QComboBox

    from mat.ui.widgets.common import fill_combo

    c = QComboBox()
    fill_combo(c, [("a", "common.cancel", None), ("b", None, "Bee")])
    assert combo_value(c) == "a"
    assert set_combo_value(c, "b") and c.currentText() == "Bee"
    assert not set_combo_value(c, "zzz")


def test_convert_quality_slider_is_persisted(win: QWidget) -> None:
    cp = win.convert_page
    cp.quality.setValue(80)
    assert settings.current().convert_quality == 80
    assert settings.load().convert_quality == 80  # saved to disk


def test_r2_silent_engine_check_failure_reenables_buttons(win: QWidget, fake: FakeBackend) -> None:
    """QA round 2 N4: a failed start-up (silent) engine check left "Check engines" disabled for good."""
    ap = win.about_page
    fake.updater.fail_engine_check = "error.network"
    try:
        ap.check_engines_silent()
        assert wait_until(lambda: ap._engine_task is None)  # noqa: SLF001
        pump()
        assert ap.btn_check_engines.isEnabled()
        assert not ap.engine_spinner.spinning
        assert i18n.tr("error.network") not in ap.engine_status.text()  # still silent: no error text
        fake.updater.fail_engine_check = None
        fake.updater.calls.clear()
        ap.btn_check_engines.click()
        assert wait_until(lambda: ap._engine_task is None and "check_engine_updates" in fake.updater.calls)  # noqa: SLF001
    finally:
        fake.updater.fail_engine_check = None


def test_r2_analyze_error_follows_language_switch(win: QWidget, fake: FakeBackend) -> None:
    """QA round 2 n3: the error next to "Analyze" stayed in the old language after a switch."""
    dp = win.download_page
    translator = i18n.translator()
    fake.probe_error = "error.login_required"
    try:
        dp.url_edit.setPlainText("https://www.facebook.com/reel/999999999999999")
        dp.btn_analyze.click()
        assert wait_until(lambda: dp.analyze_status.text() != i18n.tr("download.analyzing")
                          and bool(dp.analyze_status.text()))
        en_text = i18n.tr("error.login_required")
        translator.load("vi")
        pump()
        vi_text = i18n.tr("error.login_required")
        assert vi_text != en_text
        shown = dp.analyze_status.full_text() if hasattr(dp.analyze_status, "full_text") else dp.analyze_status.text()
        assert shown == vi_text
    finally:
        fake.probe_error = None
        translator.load("en")
        pump()


def test_n7_icon_buttons_have_accessible_names(win: QWidget) -> None:
    """Smoke test n7: icon-only buttons were read as just "button" by screen readers."""
    from PySide6.QtWidgets import QToolButton

    dp = win.download_page
    dp.url_edit.setPlainText("https://vimeo.com/76979871")
    dp.btn_download.click()
    pump()
    translator = i18n.translator()
    try:
        for lang in ("en", "vi"):
            translator.load(lang)
            pump()
            unnamed = [b for b in win.findChildren(QAbstractButton)
                       if isinstance(b, QToolButton) and not b.text().strip() and b.toolTip()
                       and b.accessibleName() != b.toolTip()]
            assert not unnamed, [(b.objectName(), b.toolTip()) for b in unnamed]
            row = dp.queue_panel.rows()[0]
            assert row.btn_cancel.accessibleName() == i18n.tr("common.cancel")
            assert dp.output.btn_open.accessibleName() == i18n.tr("common.open_folder")
    finally:
        translator.load("en")
        pump()


# ---- 1.0.2: detected platform label, multi-video posts, Supported platforms card ---------------------

def _shown(label: QLabel) -> str:
    return label.full_text() if hasattr(label, "full_text") else label.text()


def test_v102_platform_label_single_multi_unknown(win: QWidget) -> None:
    dp = win.download_page
    badge, hint = dp.platform_badge, dp.platform_hint
    assert not badge.isVisibleTo(dp)  # empty box: nothing

    dp.url_edit.setPlainText("https://www.threads.com/@creators/post/DWO52_igL3r")
    assert badge.isVisibleTo(dp) and badge.text() == "Threads"
    assert badge.accessibleName() == i18n.tr("download.platform_detected", names="Threads")
    assert not hint.isVisibleTo(dp)  # Threads downloads anonymously: no cookies hint

    dp.url_edit.setPlainText("https://www.youtube.com/watch?v=a\nhttps://youtu.be/b")
    assert badge.text() == "YouTube"
    dp.url_edit.setPlainText("https://www.youtube.com/watch?v=a\nhttps://www.tiktok.com/@u/video/1")
    assert badge.text() == "YouTube · TikTok"
    dp.url_edit.setPlainText("https://www.youtube.com/watch?v=a\nhttps://www.tiktok.com/@u/video/1\n"
                             "https://x.com/u/status/1\nhttps://vimeo.com/1")
    assert badge.text() == "YouTube · TikTok · X (Twitter) +1"
    assert badge.accessibleName() == i18n.tr("download.platform_detected",
                                             names="YouTube, TikTok, X (Twitter), Vimeo")

    dp.url_edit.setPlainText("https://example.org/clip.mp4")  # unknown site: still downloadable, no label
    assert not badge.isVisibleTo(dp) and not hint.isVisibleTo(dp)
    assert dp.btn_download.isEnabled()

    dp.url_edit.setPlainText("https://www.instagram.com/reel/abc/\nhttps://www.youtube.com/watch?v=a")
    assert badge.text() == "Instagram · YouTube"
    expected = i18n.tr("download.platform_login_hint", names="Instagram")
    assert hint.isVisibleTo(dp) and _shown(hint) == expected
    assert hint.property("status") in (None, "")  # a hint, not styled as an error
    assert expected in badge.toolTip() and badge.accessibleDescription() == expected
    dp.url_edit.setPlainText("")
    assert not badge.isVisibleTo(dp) and not hint.isVisibleTo(dp)


def test_v102_platform_label_follows_language_and_theme(win: QWidget) -> None:
    dp = win.download_page
    translator = i18n.translator()
    dp.url_edit.setPlainText("https://www.facebook.com/reel/1\nhttps://www.tiktok.com/@u/video/1")
    en_hint = i18n.tr("download.platform_login_hint", names="Facebook")
    assert _shown(dp.platform_hint) == en_hint
    try:
        translator.load("vi")
        pump()
        vi_hint = i18n.tr("download.platform_login_hint", names="Facebook")
        assert vi_hint != en_hint and _shown(dp.platform_hint) == vi_hint
        assert dp.platform_badge.text() == "Facebook · TikTok"  # brand names are never translated
        assert dp.platform_badge.accessibleName() == i18n.tr("download.platform_detected", names="Facebook, TikTok")
        theme.apply("dark")
        pump()
        assert dp.platform_badge.isVisibleTo(dp) and dp.platform_badge.objectName() == "badge"
    finally:
        translator.load("en")
        theme.apply("light")
        pump()


def test_v102_multi_video_post_preview_and_queue(win: QWidget, fake: FakeBackend,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """A Threads/X post with 2 videos comes back as a playlist even from a --no-playlist probe."""
    from mat.ui.widgets import thumbnail

    requested: list[str] = []
    monkeypatch.setattr(thumbnail.loader(), "request", requested.append)
    dp = win.download_page
    url = "https://www.threads.com/@creators/post/DWO52_igL3r"
    entries = [{"id": f"DWO52_igL3r-{n}", "thumbnail": f"https://cdn.example/{n}.jpg",
                "formats": [{"height": 900, "vcodec": "vp9"}, {"vcodec": "none"}]} for n in (1, 2)]
    fake.media[url] = make_media_info(url, title="Carousel", thumbnail_url=None, available_heights=(),
                                      is_playlist=True, entries=2, raw={"_type": "playlist", "entries": entries})
    dp.chk_playlist.setChecked(False)
    dp.url_edit.setPlainText(url)
    dp.btn_analyze.click()
    assert wait_until(lambda: _shown(dp.preview_title) == "Carousel")
    assert dp.preview_duration.text() == i18n.tr("download.info_multi_video", count=2)
    assert i18n.tr("download.info_multi_video_note", count=2) in dp.preview_formats.text()
    assert "900p" in dp.preview_formats.text()
    assert requested == ["https://cdn.example/1.jpg"]

    i18n.translator().load("vi")
    pump()
    try:
        assert dp.preview_duration.text() == i18n.tr("download.info_multi_video", count=2)
    finally:
        i18n.translator().load("en")
        pump()

    dp.btn_download.click()  # one job for the post; yt-dlp fetches both videos (checked with the real engine)
    pump()
    assert [o.url for o in dp._queue.added] == [url] and dp._queue.added[0].playlist is False  # noqa: SLF001
    assert dp.queue_panel.rows()[0].property("thumb_url") == "https://cdn.example/1.jpg"

    dp.chk_playlist.setChecked(True)  # a real playlist probe keeps the playlist wording
    dp.url_edit.setPlainText(url)
    dp.btn_analyze.click()
    assert wait_until(lambda: dp.preview_duration.text() == i18n.tr("download.info_playlist", count=2))
    assert i18n.tr("download.info_multi_video_note", count=2) not in dp.preview_formats.text()
    dp.chk_playlist.setChecked(False)


def test_v102_login_error_names_the_platform_everywhere(win: QWidget, fake: FakeBackend) -> None:
    from fakes.fake_core import DownloadError

    dp = win.download_page
    expected = i18n.tr("error.login_required_platform", platform="Instagram")
    assert "Instagram" in expected and "{platform}" not in expected

    def probe(url: str, **_kw) -> None:  # noqa: ANN003
        raise DownloadError("error.login_required_platform", "ERROR: login", platform="Instagram")

    original = fake._fake_modules["downloader"].probe  # noqa: SLF001
    fake._fake_modules["downloader"].probe = probe  # noqa: SLF001
    try:
        dp.url_edit.setPlainText("https://www.instagram.com/reel/abc/")
        dp.btn_analyze.click()
        assert wait_until(lambda: _shown(dp.analyze_status) == expected)
    finally:
        fake._fake_modules["downloader"].probe = original  # noqa: SLF001

    dp.btn_download.click()
    pump()
    q = dp._queue  # noqa: SLF001
    job_id = q.last_id()
    q.start(job_id)
    q.fail(job_id, "error.login_required_platform", "ERROR: login", platform="Instagram")
    pump()
    row = dp.queue_panel.row(job_id)
    assert row.error_text() == expected  # red line in the row and the "Show details" dialog text


def test_v102_about_lists_supported_platforms(win: QWidget) -> None:
    from mat.core import platforms

    ap = win.about_page
    win.show_page("about")
    pump()
    names = [p.name for p in platforms.POPULAR]
    assert [c.text() for c in ap.platform_chips] == names
    assert all(c.isVisibleTo(ap) and c.accessibleName() == c.text() for c in ap.platform_chips)
    assert ap.platform_list.accessibleDescription() == ", ".join(names)
    login = ", ".join(p.name for p in platforms.POPULAR if p.needs_login_hint)
    translator = i18n.translator()
    try:
        for lang in ("en", "vi"):
            translator.load(lang)
            pump()
            assert ap.platforms_card.title.text() == i18n.tr("about.platforms")
            assert ap.platforms_more.text() == i18n.tr("about.platforms_more")
            assert ap.platforms_note.text() == i18n.tr("about.platforms_login_note", names=login)
            assert ap.platform_list.accessibleName() == i18n.tr("about.platforms")
    finally:
        translator.load("en")
        pump()
    # chips wrap inside the card at the minimum window width: none clipped, none overlapping
    win.resize(1000, 680)
    pump(150)
    box = ap.platform_list.rect()
    rects = [c.geometry() for c in ap.platform_chips]
    assert all(box.contains(r) for r in rects)
    assert not any(a.intersects(b) for i, a in enumerate(rects) for b in rects[i + 1:])
    assert len({r.y() for r in rects}) >= 2  # wrapped onto several rows



def test_n8_failed_analyze_clears_previous_preview(win: QWidget, fake: FakeBackend) -> None:
    """QA n8: a failed Analyze left the previous link's preview (e.g. "2 videos") next to the new error."""
    dp = win.download_page
    url = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    fake.media[url] = make_media_info(url, title="Big Buck Bunny")
    dp.url_edit.setPlainText(url)
    dp.btn_analyze.click()
    assert wait_until(lambda: dp.preview_stack.currentIndex() == 1)
    fake.probe_error = "error.no_video"
    try:
        dp.url_edit.setPlainText("https://www.threads.com/@someone/post/TEXTONLY1")
        dp.btn_analyze.click()
        assert wait_until(lambda: _shown(dp.analyze_status) == i18n.tr("error.no_video"))
    finally:
        fake.probe_error = None
    assert dp.preview_stack.currentIndex() == 0  # empty "Analyze a link..." state
    assert dp.preview_empty.text() == i18n.tr("download.preview_empty")
    assert _shown(dp.preview_title) == "" and dp.preview_formats.text() == ""
    assert dp.analyze_status.property("status") == "error"  # the error stays on the analyze line
    i18n.translator().load("vi")  # language switch must not resurrect the old preview
    pump()
    try:
        assert dp.preview_stack.currentIndex() == 0 and dp.preview_duration.text() == ""
    finally:
        i18n.translator().load("en")
        pump()


# ---- 1.0.3: "Easy to share (H.264)" option -----------------------------------------------------------

URL_V103 = "https://www.threads.com/@creators/post/DWO52_igL3r"


def _saved() -> settings.Settings:
    """What the next start of the app would read from disk."""
    return settings.load()


def _reopen(win: QWidget) -> QWidget:
    """A new window built from the settings on disk, as after an app restart."""
    from mat.ui.main_window import MainWindow

    win.close()
    settings.set_current(settings.load())
    again = MainWindow()
    again.show()
    pump()
    return again


def test_v103_h264_is_off_by_default_and_changes_nothing(win: QWidget) -> None:
    dp = win.download_page
    assert dp.chk_h264.isVisibleTo(dp) and not dp.chk_h264.isChecked()
    assert dp.container.isEnabled() and dp.lbl_container.isEnabled()
    set_combo_value(dp.container, "webm")
    opts = dp.build_options(URL_V103)
    assert opts.prefer_h264 is False and opts.container == "webm"
    assert _saved().prefer_h264 is False and _saved().download_container == "webm"


@pytest.mark.parametrize("own", ["mp4", "mkv", "webm"])
def test_v103_h264_locks_format_to_mp4_and_restores_it(win: QWidget, own: str) -> None:
    dp = win.download_page
    set_combo_value(dp.container, own)
    dp.chk_h264.click()
    assert combo_value(dp.container) == "mp4" and dp.container.currentText() == "MP4"
    assert not dp.container.isEnabled() and not dp.lbl_container.isEnabled()
    assert dp.build_options(URL_V103).container == "mp4"
    set_combo_value(dp.quality, "720")  # any other option saved meanwhile must not leak the forced MP4
    assert _saved().download_quality == "720" and _saved().prefer_h264 is True
    assert _saved().download_container == own
    dp.chk_h264.click()
    assert combo_value(dp.container) == own and dp.container.isEnabled() and dp.lbl_container.isEnabled()
    assert _saved().download_container == own and _saved().prefer_h264 is False


def test_v103_h264_persists_across_restart_without_touching_format(win: QWidget) -> None:
    dp = win.download_page
    set_combo_value(dp.container, "mkv")
    dp.chk_h264.click()
    again = _reopen(win)
    try:
        dp2 = again.download_page
        assert dp2.chk_h264.isChecked() and combo_value(dp2.container) == "mp4" and not dp2.container.isEnabled()
        dp2.chk_playlist.click()  # saves every option
        assert _saved().download_container == "mkv"
        dp2.chk_h264.click()
        assert combo_value(dp2.container) == "mkv" and dp2.container.isEnabled()
    finally:
        again.close()
        again.deleteLater()
        flush_deletes()


def test_v103_h264_in_audio_mode_is_hidden_and_keeps_its_value(win: QWidget) -> None:
    dp = win.download_page
    set_combo_value(dp.container, "webm")
    dp.chk_h264.click()
    dp.mode.button("audio").click()
    pump()
    assert not dp.chk_h264.isVisibleTo(dp) and dp.chk_h264.isChecked()
    opts = dp.build_options(URL_V103)
    assert opts.mode == "audio" and opts.prefer_h264 is False
    assert _saved().prefer_h264 is True and _saved().download_container == "webm"

    again = _reopen(win)  # started in Audio mode: the value and the format are still there
    try:
        dp2 = again.download_page
        assert dp2.mode.value() == "audio" and not dp2.chk_h264.isVisibleTo(dp2)
        dp2.mode.button("video").click()
        pump()
        assert dp2.chk_h264.isVisibleTo(dp2) and dp2.chk_h264.isChecked()
        assert combo_value(dp2.container) == "mp4" and not dp2.container.isEnabled()
        assert _saved().download_container == "webm"
        dp2.chk_h264.click()
        assert combo_value(dp2.container) == "webm"
    finally:
        again.close()
        again.deleteLater()
        flush_deletes()


def test_v103_h264_language_switch_text_tooltip_and_accessibility(win: QWidget) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QAccessible

    dp = win.download_page
    set_combo_value(dp.container, "mkv")
    dp.chk_h264.click()
    label = {"en": "Easy to share (H.264)", "vi": "Dễ chia sẻ (H.264)"}
    try:
        for lang in ("vi", "en"):
            i18n.translator().load(lang)
            pump()
            assert dp.chk_h264.text() == label[lang]
            assert dp.chk_h264.toolTip() == i18n.tr("download.option_h264_tooltip") and "WhatsApp" in dp.chk_h264.toolTip()
            iface = QAccessible.queryAccessibleInterface(dp.chk_h264)
            assert iface.text(QAccessible.Text.Name) == label[lang]
            assert iface.text(QAccessible.Text.Description) == dp.chk_h264.toolTip().replace("\n", " ")
            assert dp.chk_h264.isChecked() and combo_value(dp.container) == "mp4" and not dp.container.isEnabled()
            assert _saved().download_container == "mkv"
    finally:
        i18n.translator().load("en")
        pump()
    assert dp.chk_h264.focusPolicy() & Qt.FocusPolicy.TabFocus


def test_v103_h264_is_keyboard_reachable(win: QWidget) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    dp = win.download_page
    win.activateWindow()
    dp.chk_thumbnail.setFocus()
    QTest.keyClick(dp.chk_thumbnail, Qt.Key.Key_Tab)
    assert win.focusWidget() is dp.chk_h264
    QTest.keyClick(dp.chk_h264, Qt.Key.Key_Space)
    assert dp.chk_h264.isChecked() and not dp.container.isEnabled()


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_v103_option_row_fits_minimum_window(win: QWidget, lang: str) -> None:
    from PySide6.QtCore import QRect

    i18n.translator().load(lang)
    try:
        win.showNormal()
        dp = win.download_page
        boxes = [dp.chk_playlist, dp.chk_subtitles, dp.chk_thumbnail, dp.chk_h264]
        for width in (1500, 1000):  # one row on a wide window; as many as needed at the minimum
            win.resize(width, 680)
            pump(200)
            rects = [c.geometry() for c in boxes]
            assert all(c.width() >= c.sizeHint().width() for c in boxes)  # text not cut
            assert all(dp.options_card.rect().contains(r) for r in rects)
            assert not any(a.intersects(b) for i, a in enumerate(rects) for b in rects[i + 1:])
            below = QRect(dp.cookies.mapTo(dp.options_card, dp.cookies.rect().topLeft()), dp.cookies.size())
            assert max(r.bottom() for r in rects) < below.top()
        card = dp.options_card.layout()
        assert card.heightForWidth(420) > card.heightForWidth(2000)  # the card grows when the row wraps
    finally:
        i18n.translator().load("en")
        pump()


def test_v103_queue_gets_option_and_row_shows_conversion(win: QWidget) -> None:
    dp = win.download_page
    set_combo_value(dp.container, "mkv")
    dp.chk_h264.click()
    dp.url_edit.setPlainText(URL_V103)
    dp.btn_download.click()
    pump()
    q = dp._queue  # noqa: SLF001
    assert q.added[-1].prefer_h264 is True and q.added[-1].container == "mp4"
    jid = q.last_id()
    row = dp.queue_panel.row(jid)
    q.start(jid)
    q.emit_progress(jid, 75.0, "8.4 MiB/s", "")
    q.emit_status(jid, "download.status.converting_h264")
    q.emit_progress(jid, 86.0, "2.4x", "00:12")
    pump()
    try:
        for lang, text in (("en", "Converting to H.264..."), ("vi", "Đang chuyển sang H.264...")):
            i18n.translator().load(lang)
            pump()
            assert row.meta_label.full_text().startswith(text) and "2.4x" in row.meta_label.full_text()
            assert row.state_label.text() == "86%" and row.bar.value() == 860
    finally:
        i18n.translator().load("en")
        pump()
    assert row.btn_cancel.isVisibleTo(row)
    row.btn_cancel.click()
    pump()
    assert q.cancelled_ids == [jid] and row.state == "cancelled" and row.btn_retry.isVisibleTo(row)
    row.btn_retry.click()
    pump()
    assert q.added[-1].prefer_h264 is True  # a retry keeps the option


@pytest.mark.parametrize("name", ["Clip [abc].mp4", "long_name_" * 20 + "[abc].mp4", "Very long title " * 12 + "[abc].mp4"])
def test_v103_h264_failure_names_the_file_and_does_not_claim_download_failed(win: QWidget, name: str) -> None:
    from mat.ui.widgets.job_row import LogDialog
    from mat.ui.widgets.toast import Toast

    dp = win.download_page
    before = win.size()
    dp.chk_h264.click()
    dp.url_edit.setPlainText(URL_V103)
    dp.btn_download.click()
    pump()
    q = dp._queue  # noqa: SLF001
    jid = q.last_id()
    q.start(jid)
    q.fail(jid, "error.h264_failed", "ffmpeg: failed", name=name)
    pump(150)
    row = dp.queue_panel.row(jid)
    text = i18n.tr("error.h264_failed", name=name)
    assert name in text
    assert row.error_text() == text and row.meta_label.full_text() == text
    if row.meta_label.text() != text:  # elided: the whole message is in the tooltip
        assert row.meta_label.toolTip() == text
    assert win.size() == before
    toasts = [t.text for t in Toast.active(win)]
    assert text in toasts  # not "Download failed: Downloaded, but ..."
    dlg = LogDialog(row.title_label.full_text(), row.error_text(), row.log_text(), win)
    dlg.show()
    pump(100)
    try:
        assert dlg.width() <= 760
    finally:
        dlg.close()
        dlg.deleteLater()
        flush_deletes()


def test_v103_disk_full_while_converting_is_not_a_failed_download(win):
    """Any error key: when only the conversion failed, the toast must not say "Download failed"."""
    from mat.ui.widgets.toast import Toast

    dp = win.download_page
    reason = i18n.tr("error.disk_full")
    for conversion_failed, expected in ((True, reason), (False, i18n.tr("download.toast_failed", reason=reason))):
        dp.url_edit.setPlainText(URL_V103)
        dp.btn_download.click()
        pump()
        q = dp._queue  # noqa: SLF001
        jid = q.last_id()
        q.start(jid)
        q.job(jid).conversion_failed = conversion_failed
        q.fail(jid, "error.disk_full", "No space left on device")
        pump(150)
        assert expected in [t.text for t in Toast.active(win)]


# ---- 1.2.0: several videos found on a page ---------------------------------------------------------------

PAGE = "https://films.example/watch/1"


def _page(fake: FakeBackend, *picks: object, url: str = PAGE) -> None:
    fake.media[url] = make_media_info(url, title="The page", thumbnail_url="https://films.example/poster.jpg",
                                      duration=None, available_heights=(), picks=picks)


def _analyzed(win: QWidget, fake: FakeBackend, *picks: object, text: str = PAGE) -> QWidget:
    dp = win.download_page
    _page(fake, *picks, url=text.split()[0])
    dp.url_edit.setPlainText(text)
    dp.btn_analyze.click()
    assert wait_until(lambda: not dp._probing() and bool(dp._picks_url))  # noqa: SLF001
    pump()
    return dp


def test_v120_list_replaces_the_preview_and_each_choice_is_a_job(win: QWidget, fake: FakeBackend,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    from mat.ui.widgets import thumbnail

    asked: list[str] = []
    monkeypatch.setattr(thumbnail.ThumbnailLoader, "request", lambda _self, url: asked.append(url))
    picks = [make_pick(1), make_pick(2, own_url="https://player.example/v/2"), make_pick(3, suspected=True)]
    win.download_page.chk_playlist.setChecked(True)
    dp = _analyzed(win, fake, *picks)
    assert dp.pick_list.isVisibleTo(dp) and not dp.preview.isVisibleTo(dp)
    assert dp.btn_download.text() == "Download 1 video"
    dp.pick_list.rows()[1].click()
    assert dp.btn_download.text() == "Download 2 videos"
    dp.btn_download.click()
    pump()
    added = dp._queue.added  # noqa: SLF001
    assert [(o.url, o.pick, o.pick_url) for o in added] == [
        (PAGE, picks[0].key, ""), (PAGE, picks[1].key, "https://player.example/v/2")]
    assert not any(o.playlist or o.subtitles or o.embed_thumbnail for o in added)
    assert {r.title_label.full_text() for r in dp.queue_panel.rows()} == {"Film 1", "Film 2"}
    assert not dp.pick_list.isVisibleTo(dp) and dp.preview.isVisibleTo(dp)  # the link left the box
    assert dp.btn_download.text() == "Download" and dp.btn_download.isEnabled()
    assert asked == []  # neither the page's poster nor the pictures of the videos are fetched


def test_v120_single_video_has_no_list_but_downloads_by_key(win: QWidget, fake: FakeBackend) -> None:
    dp = _analyzed(win, fake, make_pick(1, title="Only film"))
    assert not dp.pick_list.isVisibleTo(dp) and dp.preview.isVisibleTo(dp)
    assert dp.preview_stack.currentIndex() == 1 and dp.preview_title.full_text() == "Only film"
    assert "1:30:00" in dp.preview_duration.text() and "1920×1080" in dp.preview_duration.text()
    dp.btn_download.click()
    pump()
    assert [o.pick for o in dp._queue.added] == [make_pick(1).key]  # noqa: SLF001


def test_v120_only_suspected_video_is_listed_with_a_warning(win: QWidget, fake: FakeBackend) -> None:
    dp = _analyzed(win, fake, make_pick(1, suspected=True, duration=15.0))
    assert dp.pick_list.isVisibleTo(dp) and len(dp.pick_list.rows()) == 1
    assert dp.pick_list.warning.isVisibleTo(dp)
    assert dp.pick_list.warning.text.text() == i18n.tr("download.pick_only_ads")


def test_v120_nothing_chosen_disables_download(win: QWidget, fake: FakeBackend) -> None:
    dp = _analyzed(win, fake, make_pick(1), make_pick(2))
    dp.pick_list.rows()[0].click()
    assert not dp.btn_download.isEnabled()
    assert dp.footer_hint.text() == i18n.tr("download.pick_choose_one")
    i18n.translator().load("vi")  # neither a language switch nor an engine check may enable it
    dp._refresh_readiness()  # noqa: SLF001
    assert not dp.btn_download.isEnabled()
    i18n.translator().load("en")
    dp.pick_list.rows()[1].click()
    assert dp.btn_download.isEnabled()
    dp.url_edit.setPlainText("https://films.example/other")
    assert dp.btn_download.isEnabled() and dp.btn_download.text() == "Download"

    dp = _analyzed(win, fake, make_pick(1, live=True), make_pick(2, drm=True))
    assert not dp.btn_download.isEnabled()
    assert dp.footer_hint.text() == i18n.tr("download.pick_none_available")


def test_v120_other_links_keep_their_own_options(win: QWidget, fake: FakeBackend) -> None:
    others = ["https://vimeo.com/76979871", "https://films.example/watch/2"]
    dp = win.download_page
    dp.chk_subtitles.setChecked(True)
    dp.chk_thumbnail.setChecked(True)
    _analyzed(win, fake, make_pick(1), make_pick(2), text="\n".join([PAGE, *others]))
    assert dp.chk_subtitles.isEnabled() and dp.chk_subtitles.isChecked()
    dp.pick_list.rows()[1].click()
    assert dp.btn_download.text() == "Download 4 items"
    dp.btn_download.click()
    pump()
    added = dp._queue.added  # noqa: SLF001
    assert [(o.url, o.pick) for o in added] == [(PAGE, make_pick(1).key), (PAGE, make_pick(2).key),
                                                (others[0], ""), (others[1], "")]
    assert [o.subtitles for o in added] == [False, False, True, True]
    assert [o.embed_thumbnail for o in added] == [False, False, True, True]


def test_v120_subtitles_and_thumbnail_are_off_but_not_forgotten(win: QWidget, fake: FakeBackend) -> None:
    dp = win.download_page
    dp.chk_subtitles.setChecked(True)
    dp.chk_thumbnail.setChecked(True)
    _analyzed(win, fake, make_pick(1), make_pick(2))
    boxes = (dp.chk_subtitles, dp.chk_thumbnail)
    assert not any(b.isEnabled() or b.isChecked() for b in boxes)
    assert all(b.toolTip() == b.accessibleDescription() == i18n.tr("download.pick_no_extras") for b in boxes)
    set_combo_value(dp.quality, "720")  # saves every option
    assert _saved().download_quality == "720"
    assert _saved().download_subtitles is True and _saved().embed_thumbnail is True
    dp.url_edit.clear()
    assert all(b.isEnabled() and b.isChecked() and not b.toolTip() for b in boxes)
    assert _saved().download_subtitles is True and _saved().embed_thumbnail is True


def test_v120_list_goes_with_its_link(win: QWidget, fake: FakeBackend) -> None:
    from PySide6.QtGui import QGuiApplication

    dp = _analyzed(win, fake, make_pick(1), make_pick(2))
    dp.pick_list.rows()[1].click()
    QGuiApplication.clipboard().setText("https://vimeo.com/76979871")
    dp.btn_paste.click()  # one more link: the choice stays
    assert dp.pick_list.isVisibleTo(dp) and len(dp.pick_list.selected()) == 2
    dp.url_edit.setPlainText(PAGE + "2")  # the link was edited
    assert not dp.pick_list.isVisibleTo(dp) and dp.pick_list.rows() == [] and dp.preview.isVisibleTo(dp)
    dp.btn_download.click()
    pump()
    assert [(o.url, o.pick) for o in dp._queue.added] == [(PAGE + "2", "")]  # noqa: SLF001


def test_v120_new_analysis_removes_the_old_list_at_once(win: QWidget, fake: FakeBackend) -> None:
    dp = _analyzed(win, fake, make_pick(1), make_pick(2))
    second = "https://films.example/watch/2"
    _page(fake, make_pick(7), make_pick(8), make_pick(9), url=second)
    fake.scan_gate.clear()
    try:
        dp.url_edit.setPlainText(f"{second}\n{PAGE}")  # the old link is still in the box
        dp.btn_analyze.click()
        assert not dp.pick_list.isVisibleTo(dp) and dp.pick_list.rows() == []
        assert wait_until(lambda: _shown(dp.analyze_status) == i18n.tr("download.status.scanning"))
        assert dp.preview_empty.text() == i18n.tr("download.scanning_hint")
        i18n.translator().load("vi")
        assert _shown(dp.analyze_status) == "Đang tìm video trong trang..."
        i18n.translator().load("en")
    finally:
        fake.scan_gate.set()
    assert wait_until(lambda: len(dp.pick_list.rows()) == 3)
    assert dp.preview_empty.text() == i18n.tr("download.preview_empty")


def test_v120_cancel_while_scanning(win: QWidget, fake: FakeBackend) -> None:
    dp = win.download_page
    win.activateWindow()
    _page(fake, make_pick(1), make_pick(2))
    dp.url_edit.setPlainText(PAGE)
    dp.btn_analyze.setFocus()
    fake.scan_gate.clear()
    try:
        dp.btn_analyze.click()
        assert win.focusWidget() is dp.btn_cancel and not dp.btn_analyze.isVisibleTo(dp)
        assert wait_until(lambda: _shown(dp.analyze_status) == i18n.tr("download.status.scanning"))
        dp.btn_cancel.click()
        assert win.focusWidget() is dp.btn_analyze and not dp.btn_cancel.isVisibleTo(dp)
        assert not dp.spinner.spinning and _shown(dp.analyze_status) == i18n.tr("error.cancelled")
        # another link right away, while the first probe is still winding down
        other = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
        fake.media[other] = make_media_info(other, title="Big Buck Bunny")
        dp.url_edit.setPlainText(f"{PAGE}\n{other}")
        dp.url_edit.setPlainText(f"{other}\n{PAGE}")
        dp.btn_analyze.click()
        assert wait_until(lambda: _shown(dp.preview_title) == "Big Buck Bunny")
    finally:
        fake.scan_gate.set()
    assert wait_until(lambda: fake.probe_cancelled == [PAGE])
    pump()
    assert not dp.pick_list.isVisibleTo(dp) and _shown(dp.preview_title) == "Big Buck Bunny"
    assert dp.analyze_status.property("status") != "error"


def test_v120_late_result_of_a_cancelled_probe_is_ignored(win: QWidget, fake: FakeBackend) -> None:
    """The core may have its answer at the very moment it is told to stop: it comes after the user moved on."""
    import threading

    gate = threading.Event()
    _page(fake, make_pick(1), make_pick(2))

    def probe(url: str, **_kw) -> object:  # noqa: ANN003
        gate.wait(10)
        return fake.media[url]

    fake.module("downloader").probe = probe
    dp = win.download_page
    dp.url_edit.setPlainText(PAGE)
    dp.btn_analyze.click()
    task = dp._probe_task  # noqa: SLF001
    dp.btn_cancel.click()
    gate.set()
    assert wait_until(lambda: not task.running)
    pump()
    assert not dp.pick_list.isVisibleTo(dp) and _shown(dp.analyze_status) == i18n.tr("error.cancelled")

    gate.clear()  # not cancelled, but the link was replaced while it ran
    dp.btn_analyze.click()
    dp.url_edit.setPlainText("https://vimeo.com/76979871")
    gate.set()
    assert wait_until(lambda: not dp._probing())  # noqa: SLF001
    pump()
    assert not dp.pick_list.isVisibleTo(dp) and dp.btn_download.isEnabled()


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_v120_nothing_can_be_chosen(win: QWidget, fake: FakeBackend, lang: str) -> None:
    i18n.translator().load(lang)
    try:
        dp = _analyzed(win, fake, make_pick(1, many=True))
        assert dp.pick_list.isVisibleTo(dp) and not dp.preview.isVisibleTo(dp)
        assert not dp.btn_download.isEnabled() and dp.footer_hint.text() == i18n.tr("download.pick_none_available")
        text = i18n.tr("error.pick_required").lower()  # also used when every video is locked
        assert not re.search(r"\bads?\b|quảng cáo", text)
    finally:
        i18n.translator().load("en")


PATH = r"D:\Videos\Film.mp4"


def _notice(dp: QWidget) -> str:
    return dp.notice.text.text() if dp.notice.isVisibleTo(dp) else ""


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_v120_not_scanned_notice(win: QWidget, fake: FakeBackend, lang: str) -> None:
    dp = win.download_page
    key = "download.notice_not_scanned"
    i18n.translator().load(lang)
    try:
        fake.media[PAGE] = make_media_info(PAGE, title="<b>Film</b>", ticket="matpick:gen:x:" + PAGE, notice=key)
        dp.url_edit.setPlainText(PAGE)
        dp.btn_analyze.click()
        assert wait_until(lambda: _notice(dp) == i18n.tr(key))
        assert dp.preview.isVisibleTo(dp) and dp.preview_stack.currentIndex() == 1
        assert not dp.notice.button.isVisibleTo(dp) and dp.btn_download.isEnabled()
        assert dp.chk_subtitles.isEnabled() and dp.chk_thumbnail.isEnabled()
        assert not [w for w in win.findChildren(QLabel) if "matpick:" in w.text() + w.toolTip()]
        i18n.translator().load("en" if lang == "vi" else "vi")
        assert _notice(dp) == i18n.tr(key)
        dp.url_edit.setPlainText(PAGE + "\nhttps://vimeo.com/76979871")
        assert _notice(dp)
        dp.url_edit.setPlainText("https://vimeo.com/76979871")
        assert not _notice(dp)
    finally:
        i18n.translator().load("en")


def test_v120_ticket_is_copied(win: QWidget, fake: FakeBackend) -> None:
    dp = win.download_page
    other = "https://vimeo.com/76979871"
    ticket = "matpick:gen:0123456789ab-1-5000:" + PAGE
    fake.media[PAGE] = make_media_info(PAGE, ticket=ticket, notice="download.notice_not_scanned")

    def analyze_and_add(text: str) -> list[tuple[str, str, str]]:
        dp._queue.added.clear()  # noqa: SLF001
        dp.url_edit.setPlainText(text)
        dp.btn_analyze.click()
        assert wait_until(lambda: dp._probe_task is None)  # noqa: SLF001
        dp.btn_download.click()
        pump()
        return [(o.url, o.pick, o.ticket) for o in dp._queue.added]  # noqa: SLF001

    assert analyze_and_add(f"{PAGE}\n{other}") == [(PAGE, "", ticket), (other, "", "")]
    dp._queue.added.clear()  # noqa: SLF001
    dp.url_edit.setPlainText(PAGE)  # pasted again later, not analyzed: the warning is not on the screen any more
    dp.btn_download.click()
    pump()
    assert [o.ticket for o in dp._queue.added] == [""]  # noqa: SLF001

    fake.probe_error = "error.timeout"  # analyzed again without success: the old ticket is void
    dp.url_edit.setPlainText(PAGE)
    dp._tickets[PAGE] = ticket  # noqa: SLF001
    assert analyze_and_add(PAGE) == [(PAGE, "", "")]
    fake.probe_error = None

    _page(fake, make_pick(1), make_pick(2))  # a chosen video never carries a ticket
    fake.media[PAGE] = dataclasses.replace(fake.media[PAGE], ticket="plain")
    assert analyze_and_add(PAGE) == [(PAGE, make_pick(1).key, "")]


@pytest.mark.parametrize("info", [
    {"picks": (make_pick(1), make_pick(2))}, {"picks": (make_pick(1),)}, {"ticket": "matpick:gen:5:x:" + PAGE},
    {"ticket": "plain", "notice": "download.notice_not_scanned"}], ids=["list", "one video", "ticket", "warning"])
@pytest.mark.parametrize("when", ["after", "meanwhile"])
def test_v120_other_playlist_choice_voids_the_analysis(win: QWidget, fake: FakeBackend, info: dict, when: str) -> None:
    dp = win.download_page
    fake.media[PAGE] = make_media_info(PAGE, **info)
    dp.url_edit.setPlainText(PAGE)
    fake.probe_delay = 0.3 if when == "meanwhile" else 0
    dp.btn_analyze.click()
    if when == "after":
        assert wait_until(lambda: not dp._probing())  # noqa: SLF001
        assert dp._picks_url or dp.preview_stack.currentIndex() == 1  # noqa: SLF001
    dp.chk_playlist.click()
    assert wait_until(lambda: not dp._probing())  # noqa: SLF001
    pump()
    assert not dp.pick_list.isVisibleTo(dp) and not dp.pick_list.rows() and not _notice(dp)
    assert dp.preview.isVisibleTo(dp) and dp.preview_stack.currentIndex() == 0  # "press Analyze"
    assert dp.btn_download.isEnabled() and dp.btn_download.text() == i18n.tr("download.btn_download")
    dp.btn_download.click()
    pump()
    assert [(o.pick, o.ticket, o.playlist) for o in dp._queue.added] == [("", "", True)]  # noqa: SLF001


def test_v120_other_playlist_choice_keeps_an_ordinary_preview(win: QWidget, fake: FakeBackend) -> None:
    dp = win.download_page
    fake.media[PAGE] = make_media_info(PAGE, ticket="plain")
    dp.url_edit.setPlainText(PAGE)
    dp.btn_analyze.click()
    assert wait_until(lambda: dp.preview_stack.currentIndex() == 1)
    dp.chk_playlist.click()
    assert dp.preview_stack.currentIndex() == 1 and not dp._tickets  # noqa: SLF001


@pytest.mark.parametrize("text", ["", "https://vimeo.com/76979871"])
@pytest.mark.parametrize("error", [None, "error.timeout", "error.no_video_on_page"])
def test_v120_nothing_is_said_about_a_link_that_is_gone(win: QWidget, fake: FakeBackend, text: str,
                                                        error: str | None) -> None:
    from mat.ui.widgets.toast import Toast

    dp = win.download_page
    fake.probe_delay, fake.probe_error = 0.3, error
    dp.url_edit.setPlainText("https://www.youtube.com/watch?v=aqz-KE-bpKQ")
    dp.btn_analyze.click()
    dp.url_edit.setPlainText(text)
    assert wait_until(lambda: not dp._probing())  # noqa: SLF001
    pump()
    assert dp.preview_stack.currentIndex() == 0 and not dp.preview_title.text()
    assert not _shown(dp.analyze_status) and not _notice(dp) and not Toast.active(win)


def test_v120_videos_of_every_kind_download_together(win: QWidget, fake: FakeBackend) -> None:
    """Files of the page and videos that only the first pass saw: each job gets its own video."""
    own, ticket = "https://player.example/v/9", "matpick:gen:0123456789ab-1-5000:" + PAGE
    picks = [make_pick(1), make_pick(2, own_url=own), make_pick(3, own_url=ticket, first_pass="rest"),
             make_pick(4, kind="embed")]
    dp = _analyzed(win, fake, *picks)
    for row in dp.pick_list.rows()[1:]:
        row.click()
    dp.btn_download.click()
    pump()
    options = dp._queue.added  # noqa: SLF001
    assert [(o.pick, o.pick_url, o.ticket) for o in options] == [(p.key, p.own_url, "") for p in picks]
    links = [pagepick.source(o.url, o.pick, o.pick_url, o.ticket).link for o in options]  # what the core makes of it
    assert links == [f"matpick:get:{picks[0].key}:{PAGE}", f"matpick:own:{picks[1].key}:{own}", f"matpick:gen:{PAGE}",
                     f"matpick:get:{picks[3].key}:{PAGE}"]
    titles = [dp.queue_panel.row(j).title_label.full_text() for j in dp._queue.job_map]  # noqa: SLF001
    assert titles == ["Film 1", "Film 2", "Film 3", "Film 4"]


@pytest.mark.parametrize(("lang", "found", "five", "button", "chosen", "items"), [
    ("en", "7 videos found", "5 videos", "Download 6 videos", "6 selected", "Download 3 items"),
    ("vi", "Tìm thấy 7 video", "5 video", "Tải 6 video", "Đã chọn 6", "Tải 3 mục")])
def test_v120_row_of_several_videos_says_how_many(win: QWidget, fake: FakeBackend, lang: str, found: str, five: str,
                                                  button: str, chosen: str, items: str) -> None:
    i18n.translator().load(lang)
    try:
        group = make_pick(2, count=5, first_pass="rest", own_url="matpick:gen:0123456789ab-5-:" + PAGE)
        dp = _analyzed(win, fake, make_pick(1), group, make_pick(3))
        box = dp.pick_list
        row = box.rows()[1]
        row.click()
        assert box.title.text().startswith(found)
        assert row.meta_label.full_text() == f"{five}  ·  video.example.com" and five in row.accessibleName()
        assert "1:30:00" not in row.accessibleName() and "film-2" not in row.toolTip()  # true for one of them only
        assert dp.btn_download.text() == button and box.count_label.text() == chosen
        box.retranslate()
        assert box.count_label.text() == chosen
        dp.url_edit.setPlainText(f"{PAGE}\nhttps://vimeo.com/76979871")
        assert dp.btn_download.text() == items  # links and rows: what goes into the queue
        dp.url_edit.setPlainText(PAGE)

        dp = _analyzed(win, fake, group)  # nothing to choose: the preview says it
        assert not box.isVisibleTo(dp) and dp.preview_duration.text() == five
        assert dp.btn_download.text() == button.replace("6", "5")
    finally:
        i18n.translator().load("en")


def test_v120_failed_job_does_not_hide_the_warning(win: QWidget, fake: FakeBackend) -> None:
    dp = _analyzed(win, fake, make_pick(1), make_pick(2))
    dp.btn_download.click()
    pump()
    job_id = dp._queue.last_id()  # noqa: SLF001
    fake.media[PAGE] = make_media_info(PAGE, ticket="plain", notice="download.notice_not_scanned")
    dp.url_edit.setPlainText(PAGE)
    dp.btn_analyze.click()
    assert wait_until(lambda: bool(_notice(dp)))
    dp._queue.start(job_id)  # noqa: SLF001
    dp._queue.fail(job_id, "error.pick_gone", "ERROR: gone")  # noqa: SLF001
    pump()
    assert _notice(dp) == i18n.tr("download.notice_not_scanned")


def test_v120_finished_row_keeps_what_the_job_said(win: QWidget, fake: FakeBackend) -> None:
    key = "download.status.done_not_scanned"
    dp = win.download_page
    dp.url_edit.setPlainText(PAGE)
    dp.btn_download.click()
    pump()
    q = dp._queue  # noqa: SLF001
    job_id = q.last_id()
    q.start(job_id)
    q.emit_status(job_id, key)
    q.finish(job_id, PATH)
    pump()
    row = dp.queue_panel.row(job_id)
    for lang in ("vi", "en"):
        i18n.translator().load(lang)
        assert row.meta_label.full_text() == f"{i18n.tr(key)}  ·  {PATH}"
        assert row.state_label.text() == i18n.tr("common.status.done")


@pytest.mark.parametrize(("key", "texts"), [
    ("download.status.partial", {"vi": "Đã tải 18 trên 20 mục, các mục còn lại không tải được",
                                 "en": "Downloaded 18 of 20 items; the rest could not be downloaded"}),
    ("download.status.partial_not_scanned", {
        "vi": "Đã tải 18 trên 20 mục. Không quét được trang nên trong đó có thể có quảng cáo",
        "en": "Downloaded 18 of 20 items. The page could not be scanned, so some of them may be ads"})])
def test_v120_list_with_missing_items_does_not_look_done(win: QWidget, fake: FakeBackend, key: str, texts: dict) -> None:
    from mat.ui.widgets.toast import Toast

    dp = win.download_page
    rows = []
    for last in (key, "download.status.done"):
        dp.url_edit.setPlainText(PAGE)
        dp.btn_download.click()
        pump()
        q = dp._queue  # noqa: SLF001
        job_id = q.last_id()
        q.start(job_id)
        q.job_map[job_id].error_params = {"done": 18, "total": 20, "count": 2} if last == key else {}
        q.emit_status(job_id, last)
        q.finish(job_id, PATH)
        pump()
        rows.append(dp.queue_panel.row(job_id))
    partial, whole = rows
    ended = [(t.level, t.text) for t in Toast.active(win) if t.text in (texts["en"], "Downloaded: Film.mp4")]
    assert ended == [("warning", texts["en"]), ("success", "Downloaded: Film.mp4")]
    color = lambda row: row.state_label.palette().color(row.state_label.foregroundRole())  # noqa: E731
    for lang in ("vi", "en", "vi"):  # changed while the row is there: the numbers stay
        i18n.translator().load(lang)
        pump()
        assert partial.meta_label.full_text() == f"{texts[lang]}  ·  {PATH}"
        assert whole.meta_label.full_text() == PATH
        assert partial.state_label.text() == {"vi": "Xong một phần", "en": "Partly done"}[lang]
        assert whole.state_label.text() == i18n.tr("common.status.done")
    for effective in ("light", "dark"):
        theme.apply(effective)
        pump()
        assert color(partial).name() == theme.manager().color("warning_fg").name() != color(whole).name()
    assert partial.bar.property("state") == "paused" and whole.bar.property("state") == "done"
    assert partial.state == "done"  # for the queue it is a finished job: it can be cleared, not cancelled


def test_v120_out_of_memory_is_shown_in_full(win: QWidget, fake: FakeBackend) -> None:
    from fakes.fake_core import DownloadError

    def probe(url: str, **_kw) -> None:  # noqa: ANN003
        raise DownloadError("error.out_of_memory", "MemoryError")

    fake.module("downloader").probe = probe
    dp = win.download_page
    dp.url_edit.setPlainText("https://films.example/1")
    dp.btn_analyze.click()
    assert wait_until(lambda: _notice(dp) == i18n.tr("error.out_of_memory"))
    assert not dp.analyze_status.full_text()


def test_v120_finished_row_without_a_note_shows_the_path_only(win: QWidget, fake: FakeBackend) -> None:
    dp = win.download_page
    dp.url_edit.setPlainText(PAGE)
    dp.btn_download.click()
    pump()
    q = dp._queue  # noqa: SLF001
    job_id = q.last_id()
    q.start(job_id)
    for key in ("download.status.converting_h264", "download.status.done"):
        q.emit_status(job_id, key)
    q.finish(job_id, "Film.mp4")
    pump()
    assert dp.queue_panel.row(job_id).meta_label.full_text() == "Film.mp4"


def test_v120_download_without_analyzing_leaves_the_choice_to_the_core(win: QWidget, fake: FakeBackend) -> None:
    dp = win.download_page
    _page(fake, make_pick(1), make_pick(2))
    dp.url_edit.setPlainText(f"{PAGE}\nhttps://vimeo.com/76979871")
    dp.btn_download.click()
    pump()
    assert [o.pick for o in dp._queue.added] == ["", ""]  # noqa: SLF001


@pytest.mark.parametrize("lang", ["en", "vi"])
@pytest.mark.parametrize("key", ["error.no_video_on_page", "error.scan_unsafe", "error.bot_check_page"])
def test_v120_long_errors_are_shown_in_full(win: QWidget, fake: FakeBackend, key: str, lang: str) -> None:
    dp = win.download_page
    i18n.translator().load(lang)
    try:
        fake.probe_error = key
        dp.url_edit.setPlainText(PAGE)
        dp.btn_analyze.click()
        assert wait_until(lambda: dp.notice.isVisibleTo(dp))
        assert dp.notice.text.text() == i18n.tr(key) != key and not dp.notice.button.isVisibleTo(dp)
        assert _shown(dp.analyze_status) == ""  # said once, in the notice
        i18n.translator().load("en" if lang == "vi" else "vi")
        assert dp.notice.text.text() == i18n.tr(key)
        dp.url_edit.setPlainText("https://vimeo.com/76979871")  # about a link that is gone
        assert not dp.notice.isVisibleTo(dp)
    finally:
        i18n.translator().load("en")


@pytest.mark.parametrize("key", ["error.pick_gone", "error.pick_required"])
@pytest.mark.parametrize("from_row", [False, True])
def test_v120_analyze_again_after_a_failed_job(win: QWidget, fake: FakeBackend, key: str, from_row: bool) -> None:
    dp = _analyzed(win, fake, make_pick(1), make_pick(2))
    dp.btn_download.click()
    pump()
    q = dp._queue  # noqa: SLF001
    job_id = q.last_id()
    q.start(job_id)
    q.fail(job_id, key, "ERROR: gone")
    pump()
    row = dp.queue_panel.row(job_id)
    again = i18n.tr("download.btn_analyze_again")
    assert dp.notice.text.text() == i18n.tr(key) and dp.notice.button.text() == again
    assert row.btn_retry.toolTip() == again
    dp.url_edit.setPlainText("https://vimeo.com/76979871")  # typed meanwhile: stays
    assert dp.notice.isVisibleTo(dp)
    (row.btn_retry if from_row else dp.notice.button).click()
    assert wait_until(lambda: dp.pick_list.isVisibleTo(dp))
    assert dp._urls() == [PAGE, "https://vimeo.com/76979871"]  # noqa: SLF001
    assert not dp.notice.isVisibleTo(dp) and len(q.added) == 1  # nothing downloaded by itself


def test_v120_page_texts_are_plain_everywhere(win: QWidget, fake: FakeBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import Qt

    from mat.ui.widgets.job_row import LogDialog

    evil = '<img src="file:///C:/Windows/win.ini">' + " long title" * 40
    dp = _analyzed(win, fake, make_pick(1, title=evil, host="h\u00f6st.example"))
    for label in (dp.preview_title, dp.preview_uploader):
        assert label.textFormat() == Qt.TextFormat.PlainText and "<img" not in label.toolTip()
    assert dp.preview_title.toolTip() and dp.preview_uploader.full_text().isascii()
    dp.btn_download.click()
    pump()
    row = dp.queue_panel.rows()[0]
    assert row.title_label.full_text() == evil.strip()
    assert row.title_label.textFormat() == Qt.TextFormat.PlainText
    assert row.title_label.toolTip() and "<img" not in row.title_label.toolTip()

    shown: list[LogDialog] = []
    monkeypatch.setattr(LogDialog, "exec", lambda self: shown.append(self))
    dp._queue.fail(row.job_id, "error.network", "ERROR: x")  # noqa: SLF001
    pump()
    row.btn_details.click()
    assert shown and all(w.textFormat() == Qt.TextFormat.PlainText for w in shown[0].findChildren(QLabel))
    shown[0].deleteLater()


def test_v120_keyboard_only(win: QWidget, fake: FakeBackend) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    dp = win.download_page
    win.activateWindow()
    _page(fake, *(make_pick(n) for n in range(1, 31)))
    dp.url_edit.setPlainText(PAGE)
    dp.btn_analyze.setFocus()
    QTest.keyClick(dp.btn_analyze, Qt.Key.Key_Space)
    assert wait_until(lambda: dp.pick_list.isVisibleTo(dp))
    rows = dp.pick_list.rows()
    assert win.focusWidget() is rows[0]
    QTest.keyClick(rows[0], Qt.Key.Key_Down)
    QTest.keyClick(rows[1], Qt.Key.Key_Space)
    assert len(dp.pick_list.selected()) == 2
    QTest.keyClick(rows[1], Qt.Key.Key_Tab)  # one Tab leaves the list, whatever its length
    assert not dp.pick_list.isAncestorOf(win.focusWidget())
    QTest.keyClick(win.focusWidget(), Qt.Key.Key_Backtab)
    assert win.focusWidget() is rows[1]  # and comes back to the same row


def _tab_stops(win: QWidget, start: QWidget, end: QWidget, *, back: bool = False) -> list[QWidget]:
    """Widgets that the Tab key (Shift+Tab: *back*) goes through from *start* to *end*, both included."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    start.setFocus()
    stops = [start]
    while stops[-1] is not end and len(stops) < 60:
        QTest.keyClick(stops[-1], Qt.Key.Key_Backtab if back else Qt.Key.Key_Tab)
        stops.append(win.focusWidget())
    return stops


def test_v120_tab_order_is_the_order_on_screen(win: QWidget, fake: FakeBackend) -> None:
    from PySide6.QtCore import QPoint, QRect

    dp = win.download_page
    win.activateWindow()
    without = _tab_stops(win, dp.url_edit, dp.btn_download)
    known = [dp.url_edit, dp.btn_paste, dp.btn_analyze, dp.quality, dp.container, dp.chk_playlist, dp.btn_download]
    assert [w for w in without if w in known] == known

    def check() -> None:
        rows = dp.pick_list.rows()
        stops = _tab_stops(win, dp.url_edit, dp.btn_download)
        in_list = [w for w in stops if w in rows]
        assert len(in_list) == 1 and stops[:4] == [dp.url_edit, dp.btn_paste, dp.btn_analyze, in_list[0]]
        off = (dp.chk_subtitles, dp.chk_thumbnail)  # disabled while only videos of the page are chosen
        assert stops[4:] == [w for w in without[3:] if w not in off]
        page = dp.scroll.widget()
        places = [QRect(w.mapTo(page, QPoint()), w.size()) for w in stops]
        for one, following in zip(places, places[1:], strict=False):  # further down, or to the right
            assert following.top() > one.bottom() or following.left() > one.right()
        assert _tab_stops(win, dp.btn_download, dp.url_edit, back=True) == stops[::-1]

    dp = _analyzed(win, fake, *(make_pick(n) for n in range(1, 31)))
    check()
    dp.pick_list.rows()[20].setFocus()
    check()
    try:
        i18n.translator().load("vi")
        theme.apply("dark")
        pump()
        check()
    finally:
        i18n.translator().load("en")
        theme.apply("light")
        pump()

    dp.url_edit.clear()
    assert wait_until(lambda: not dp.pick_list.isVisibleTo(dp))
    assert _tab_stops(win, dp.url_edit, dp.btn_download) == without  # a hidden list is no stop
    dp = _analyzed(win, fake, *(make_pick(n) for n in range(1, 8)))
    check()


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_v120_thirty_long_rows_fit_the_minimum_window(win: QWidget, fake: FakeBackend, lang: str) -> None:
    i18n.translator().load(lang)
    try:
        win.showNormal()
        win.resize(1000, 680)
        picks = [make_pick(n, title="A very long title that goes on " * 10, live=n == 2, suspected=n > 25,
                           host="cdn." * 20 + "films.example") for n in range(1, 31)]
        dp = _analyzed(win, fake, *picks)
        pump(150)
        assert win.width() == 1000
        margins = dp.scroll.widget().layout().contentsMargins()
        room = dp.scroll.viewport().width() - margins.left() - margins.right()
        assert dp.links_card.minimumSizeHint().width() <= room
        for row in dp.pick_list.rows():
            assert row.width() <= dp.pick_list.scroll.viewport().width()
            for label in (row.ad_badge, row.lock_label):
                if label.isVisibleTo(row):
                    assert label.width() >= label.fontMetrics().horizontalAdvance(label.text())
            assert row.lock_label.text() == row.lock_label.full_text()  # the reason is never cut
        first, view = dp.pick_list.rows()[0], dp.scroll.viewport()
        assert view.rect().contains(first.mapTo(view, first.rect().center()))  # scrolled to the list
    finally:
        i18n.translator().load("en")


def test_v120_every_state_and_error_has_a_text() -> None:
    keys = {"error.no_video_on_page", "error.pick_gone", "error.pick_required", "error.pick_live", "error.scan_unsafe",
            "error.timeout", "error.drm_protected", "error.bot_check_page", "download.status.scanning",
            "error.out_of_memory", "error.pick_too_long", "common.status.partial", "download.status.partial",
            "download.status.partial_not_scanned", "download.status.done_not_scanned", "download.notice_not_scanned"}
    for lang in ("en", "vi"):
        i18n.translator().load(lang)
        assert all(i18n.tr(k) != k for k in keys)
    i18n.translator().load("en")


# ---- names of files and videos are never rendered as HTML ------------------------------------------------
MARKUP = '<img src="file:///C:/Windows/win.ini"><b>Film</b> & more'


def _tooltip_shown(widget: QWidget) -> str:
    from PySide6 import QtGui

    tip = widget.toolTip()
    if not QtGui.Qt.mightBeRichText(tip):  # lives there, not in QtCore.Qt
        return tip
    doc = QtGui.QTextDocument()
    doc.setHtml(tip)
    return doc.toPlainText()


@pytest.mark.parametrize("kind", ["elided", "clamped", "plain"])
def test_name_labels_show_markup_literally(win: QWidget, kind: str) -> None:
    from PySide6.QtCore import Qt

    from mat.ui.widgets.common import ClampedLabel, ElidedLabel, PlainLabel

    label = {"elided": ElidedLabel, "clamped": ClampedLabel, "plain": PlainLabel}[kind](MARKUP, parent=win)
    try:
        assert label.textFormat() == Qt.TextFormat.PlainText
        long = MARKUP + " and a long name" * 40
        label.setText(long)
        label.resize(120, 40)  # cut again: the label sets its own tooltip
        pump()
        if kind != "plain":
            assert label.text() != long and label.full_text() == long
            assert _tooltip_shown(label) == long
        label.setToolTip(MARKUP + "\nsecond line")  # set by a page
        assert _tooltip_shown(label) == MARKUP + "\nsecond line"
        label.setToolTip("C:\\Videos\\Film & co.mp4")  # nothing to escape: as it is
        assert label.toolTip() == "C:\\Videos\\Film & co.mp4"
        label.setToolTip("")
        assert label.toolTip() == ""
    finally:
        label.deleteLater()


@pytest.mark.parametrize("kind", ["download", "convert", "merge"])
def test_job_rows_and_details_show_markup_literally(win: QWidget, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    from PySide6.QtCore import Qt

    from mat.ui.widgets.job_row import JobRow, LogDialog

    shown: list[LogDialog] = []
    monkeypatch.setattr(LogDialog, "exec", lambda self: shown.append(self))
    row = JobRow("1", MARKUP + " long" * 60, kind, None, win)
    try:
        row.on_failed("error.h264_failed", MARKUP)
        row.error_params = {"name": MARKUP}
        row.retranslate()
        for label in (row.title_label, row.meta_label):
            assert label.textFormat() == Qt.TextFormat.PlainText and "<b>" in label.full_text()
            assert "<b>" not in label.toolTip()
        row.show_details()
        texts = [w for w in shown[0].findChildren(QLabel) if "Film" in w.text()]
        assert texts and all(w.textFormat() == Qt.TextFormat.PlainText for w in shown[0].findChildren(QLabel))
        assert MARKUP in shown[0].text.toPlainText()
    finally:
        for dialog in shown:
            dialog.deleteLater()
        row.deleteLater()


def test_no_translation_relies_on_markup() -> None:
    """Most labels show plain text: a tag or entity in a translation would be read out as it is."""
    import json

    folder = Path(i18n.__file__).parents[1] / "resources" / "i18n"
    for file in folder.glob("*.json"):
        texts = json.loads(file.read_text("utf-8"))
        assert not [k for k, v in texts.items() if re.search(r"</?[a-z][^>]*>|&#?\w+;", str(v), re.I)], file.name


def test_no_label_guesses_the_format_of_its_text(win: QWidget) -> None:
    """On every page: a label is plain, or asks for HTML (the link to GitHub), or only shows a picture."""
    from PySide6.QtCore import Qt

    labels = win.findChildren(QLabel)
    guessing = [f"{type(w.parent()).__name__}/{w.objectName()}: {w.text()}" for w in labels
                if w.textFormat() not in (Qt.TextFormat.PlainText, Qt.TextFormat.RichText) and (w.text() or w.pixmap().isNull())]
    assert len(labels) > 80 and not guessing
    assert [w for w in labels if w.textFormat() == Qt.TextFormat.RichText] == [win.about_page.github]


def test_quitting_ends_a_running_analysis(win: QWidget, fake: FakeBackend) -> None:
    dp = win.download_page
    ended = []

    def probe(url: str, cancel, **_kw) -> None:  # noqa: ANN001, ANN003
        cancel.wait(10)
        ended.append(cancel.is_set())
        raise RuntimeError("stopped")

    fake.module("downloader").probe = probe
    dp.url_edit.setPlainText("https://films.example/1")
    dp.btn_analyze.click()
    win._quit_confirmed = True  # noqa: SLF001
    win.close()
    assert ended == [True]  # before close() returned: the core has deleted its copy of the cookies


def test_v120_rows_keep_the_title_of_the_chosen_video(win: QWidget, fake: FakeBackend) -> None:
    """A job is called like its link until yt-dlp has read the title: two videos of one page would look the same."""
    dp = _analyzed(win, fake, make_pick(1), make_pick(2))
    dp.pick_list.rows()[1].click()
    dp.btn_download.click()
    queue = dp._queue  # noqa: SLF001
    first, second = queue.job_map
    for job_id in (first, second):
        queue.start(job_id)
        queue.emit_status(job_id, "download.status.preparing")
        queue.emit_progress(job_id, 1.0, "", "")
    pump()
    title = lambda job_id: dp.queue_panel.row(job_id).title_label.full_text()  # noqa: E731
    assert [title(first), title(second)] == ["Film 1", "Film 2"]
    queue.job_map[first].title = "Film 1, as yt-dlp calls it"
    queue.emit_progress(first, 2.0, "", "")
    queue.fail(second, "error.network", "ERROR: x")
    pump()
    assert [title(first), title(second)] == ["Film 1, as yt-dlp calls it", "Film 2"]


@pytest.mark.parametrize("effective", ["light", "dark"])
def test_v120_failed_analysis_is_written_in_a_readable_red(win: QWidget, fake: FakeBackend, effective: str) -> None:
    from fakes.fake_core import DownloadError

    def probe(url: str, **_kw) -> None:  # noqa: ANN003
        raise DownloadError("error.no_video", "ERROR: x")

    def luminance(color: QColor) -> float:
        parts = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in color.getRgbF()[:3]]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    theme.apply(effective)
    dp = win.download_page
    label = dp.analyze_status
    color = lambda: label.palette().color(label.foregroundRole())  # noqa: E731
    fake.module("downloader").probe = probe
    dp.url_edit.setPlainText("https://films.example/1")
    muted = color()
    dp.btn_analyze.click()
    assert wait_until(lambda: _shown(label) == i18n.tr("error.no_video"))
    pump()
    red = color()
    assert red != muted and red.red() > 1.5 * max(red.green(), red.blue())
    corner = label.mapTo(win, label.rect().topRight())
    behind = win.grab().toImage().pixelColor(corner * win.devicePixelRatioF())
    low, high = sorted((luminance(red), luminance(behind)))
    assert (high + 0.05) / (low + 0.05) >= 4.5, (red.name(), behind.name())

    dp.btn_analyze.click()  # stopped by the user: not an error
    dp.btn_cancel.click()
    assert _shown(label) == i18n.tr("error.cancelled") and color() == muted
