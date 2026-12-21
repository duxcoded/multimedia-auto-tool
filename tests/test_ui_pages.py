"""Offscreen UI tests against the fakes in ``tests/fakes`` (no engines, no network)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QScrollArea, QWidget

from fakes import FakeBackend, make_media_info
from fakes.fake_core import HwCaps
from mat import app as mat_app
from mat.core import i18n, settings, theme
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

    def probe(url: str, playlist: bool = False, cookies_file: str = "", timeout: float = 60.0) -> None:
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
