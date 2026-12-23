"""Merge page (spec v1.1.0): pure helpers, the four modes, lists, trims, plan summary, queue, settings."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from fakes import FakeBackend, make_info
from mat.core import i18n, settings
from mat.ui import merge_logic as logic
from mat.ui.widgets.common import combo_value, set_combo_value
from mat.ui.widgets.sortable_list import ROW_MIME
from test_ui_pages import app, fake, pump, visible_texts, wait_until, win  # noqa: F401 - fixtures

# --------------------------------------------------------------------------- pure helpers


def test_clock_parse_and_format() -> None:
    assert logic.parse_clock("") is None
    assert logic.parse_clock("90") == 90
    assert logic.parse_clock("1:30") == 90
    assert logic.parse_clock("1:30,5") == pytest.approx(90.5)
    assert logic.parse_clock("0:01:30.5") == pytest.approx(90.5)
    for bad in ("-1", "1:-2", "a", "1:2:3:4", "1.5:00", "1:"):
        assert logic.clock_or_error(bad) == (None, False), bad
    assert logic.format_clock(65.46) == "1:05.5"
    assert logic.format_clock(3723) == "1:02:03.0"
    assert logic.format_clock(None) == ""
    assert logic.format_total(205.4) == "3:25"
    assert logic.format_total(None) == "—"


def test_media_summary_and_streams() -> None:
    v = make_info("a.mp4", video=("h264", 1920, 1080, 29.97), audio=("aac", 48000, 2))
    assert logic.media_summary(v).startswith("H.264 1920×1080")
    assert "AAC" in logic.media_summary(v)
    rotated = make_info("p.mp4", video=("hevc", 1920, 1080, 30.0), rotation=90)
    assert "1080×1920" in logic.media_summary(rotated)
    a = make_info("x.flac", audio=("flac", 96000, 2, 24))
    assert logic.media_summary(a, "{n} ch") == "FLAC · 96 kHz · 24-bit · 2 ch"
    assert logic.has_picture(v) and logic.has_sound(v)
    assert not logic.has_picture(a) and logic.has_sound(a)
    silent = make_info("s.mp4", audio=None)
    assert not logic.has_sound(silent)


def test_joined_length_and_reasons() -> None:
    items = [logic.Item(make_info("a.mp4", duration=10), None, None),
             logic.Item(make_info("b.mp4", duration=20), 5.0, 15.0)]
    assert logic.joined_length(items) == pytest.approx(20)
    assert logic.joined_length(items, overlap=1) == pytest.approx(19)
    assert logic.joined_length(items, gap=2) == pytest.approx(22)
    assert logic.reason_keys(["merge.reason.size", "merge.reason.size", "fps"]) == [
        "merge.reason.size", "merge.reason.fps"]
    assert logic.snap(1100, logic.TRANSITION_MS) == 1000
    assert logic.allowed_bit_depths("mp3_320") is None
    assert "24" in (logic.allowed_bit_depths("flac") or ())


# --------------------------------------------------------------------------- page fixtures


@pytest.fixture
def page(win: QWidget, fake: FakeBackend):  # noqa: F811, ANN201
    win.show_page("merge")
    pump()
    return win.merge_page


def _add(page, fake: FakeBackend, files: dict[str, dict], tmp: Path | None = None) -> list[str]:  # noqa: ANN001
    paths = []
    for name, kw in files.items():
        path = (tmp / name) if tmp else Path("C:/media") / name
        fake.file_infos[name] = make_info(path, **kw)
        paths.append(str(path))
    page.add_paths(paths)
    assert wait_until(lambda: not page.probing)
    page.refresh_plan()
    return paths


def _keys(page) -> list[str]:  # noqa: ANN001
    return [Path(r.path).name for r in page.list_rows()]


# --------------------------------------------------------------------------- modes / settings


def test_modes_switch_and_persist(page, win: QWidget) -> None:  # noqa: ANN001, F811
    assert page.current_mode() == settings.current().merge_mode == "music"
    for mode in logic.MODES:
        page.set_mode(mode)
        pump()
        assert page.option_pages[mode].isVisibleTo(page)
        assert all(not g.isVisibleTo(page) for m, g in page.option_pages.items() if m != mode)
        assert page.list_box.isVisibleTo(page) == (mode in logic.LIST_MODES)
    page.flush_settings()
    assert settings.load().merge_mode == "mux"


def test_defaults_come_from_settings(fake: FakeBackend, app: QApplication) -> None:  # noqa: F811
    cfg = settings.current()
    cfg.merge_mode = "join_audio"
    cfg.merge_music_volume = 65
    cfg.merge_crossfade = 3
    cfg.merge_transition = "fade"
    from mat.ui.merge_page import MergePage

    p = MergePage()
    assert p.current_mode() == "join_audio"
    assert p.music_volume.value() == 65
    assert combo_value(p.combo_crossfade) == "3"
    assert combo_value(p.combo_transition) == "fade"
    assert not p.combo_gap.isEnabled()  # gap only without crossfade
    p.deleteLater()


def test_options_saved_but_files_never(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": {}, "b.mp4": {}})
    set_combo_value(page.combo_transition, "fadeblack")
    page.music_volume.setValue(70)
    page.flush_settings()
    saved = settings.load()
    assert saved.merge_transition == "fadeblack"
    assert saved.merge_music_volume == 70
    from mat.core import paths

    raw = paths.settings_file().read_text("utf-8")
    assert "a.mp4" not in raw and "b.mp4" not in raw


# --------------------------------------------------------------------------- mode A (music)


def test_music_slots_and_silent_video_locks_original_options(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("music")
    _add(page, fake, {"clip.mp4": dict(audio=None, duration=30), "song.mp3": dict(duration=200)})
    assert page.slots["video"].path.endswith("clip.mp4")
    assert page.slots["music"].path.endswith("song.mp3")
    assert not page.combo_mix.isEnabled() and combo_value(page.combo_mix) == "replace"
    assert not page.orig_volume.isEnabled()
    assert page.music_hint.isVisibleTo(page)
    assert page.btn_merge.isEnabled()
    assert page.path_label.text() == i18n.tr("merge.path.video_copy")
    # loop only when the output follows the video
    set_combo_value(page.combo_length, "music")
    pump()
    assert not page.chk_loop.isEnabled()
    set_combo_value(page.combo_length, "video")
    pump()
    assert page.chk_loop.isEnabled()
    # the saved "mix" choice is not overwritten by the lock
    page.flush_settings()
    assert settings.load().merge_music_mix is True


def test_music_needs_both_files_and_valid_times(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("music")
    _add(page, fake, {"clip.mp4": dict(duration=30)})
    assert not page.btn_merge.isEnabled()
    assert page.error_label.text() == i18n.tr("merge.need_files.music")
    _add(page, fake, {"song.mp3": dict(duration=200)})
    assert page.btn_merge.isEnabled()
    page.music_start.setText("abc")
    page._on_time_edited()  # noqa: SLF001 - what textEdited triggers
    page.refresh_plan()
    assert not page.btn_merge.isEnabled()
    assert page.music_start.property("invalid") is True
    page.music_start.setText("3:30")  # past the end of the song
    page._on_time_edited()  # noqa: SLF001
    page.refresh_plan()
    assert not page.btn_merge.isEnabled()
    assert "song.mp3" in page.error_label.text()


# --------------------------------------------------------------------------- mode B (join video)


def test_join_video_reorder_by_buttons_keys_and_drag(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": {}, "b.mp4": {}, "c.mp4": {}})
    assert _keys(page) == ["a.mp4", "b.mp4", "c.mp4"]
    rows = page.list_rows()
    rows[2].btn_up.click()
    pump()
    assert _keys(page) == ["a.mp4", "c.mp4", "b.mp4"]
    row_a = page.list_rows()[0]
    row_a.setFocus()
    QTest.keyClick(row_a, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
    pump()
    assert _keys(page) == ["c.mp4", "a.mp4", "b.mp4"]
    lst = page.lists["join_video"]
    md = QMimeData()
    md.setData(ROW_MIME, page.list_rows()[2].key.encode())
    assert lst.handle_drop(md, QPoint(10, 1))
    pump()
    assert _keys(page) == ["b.mp4", "c.mp4", "a.mp4"]
    assert [r.index_label.text() for r in page.list_rows()] == ["1", "2", "3"]
    assert not page.list_rows()[0].btn_up.isEnabled() and not page.list_rows()[2].btn_down.isEnabled()


def test_join_video_external_drop_inserts_at_position(page, fake: FakeBackend, tmp_path: Path) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": {}, "b.mp4": {}})
    extra = tmp_path / "x.mp4"
    extra.write_bytes(b"x")
    fake.file_infos["x.mp4"] = make_info(extra)
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(extra))])
    assert page.lists["join_video"].handle_drop(md, QPoint(10, 1))
    assert wait_until(lambda: not page.probing)
    assert _keys(page) == ["x.mp4", "a.mp4", "b.mp4"]


def test_join_video_remove_clear_and_counts(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": {}, "b.mp4": {}, "c.mp4": {}})
    assert page.source_count.text() == "3"
    page.list_rows()[1].btn_remove.click()
    pump()
    assert _keys(page) == ["a.mp4", "c.mp4"]
    page.clear_inputs()
    pump()
    assert page.list_rows() == [] and not page.btn_merge.isEnabled()
    assert not page.source_count.isVisibleTo(page)


def test_fast_path_keep_option_and_trims(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": dict(duration=10), "b.mp4": dict(duration=20)})
    # same codec/size/fps -> "keep" becomes available
    assert "keep" in [page.combo_vformat.itemData(i) for i in range(page.combo_vformat.count())]
    set_combo_value(page.combo_vformat, "keep")
    page.refresh_plan()
    assert page.path_label.text() == i18n.tr("merge.path.fast")
    assert page.duration_label.text() == i18n.tr("merge.total_duration", duration="0:30")
    assert not page.quality.isEnabled() and not page.chk_hw.isEnabled()
    # a trim forces re-encoding; "keep" disappears, the choice falls back to H.264
    row = page.list_rows()[1]
    row.trim_start.setText("0:05")
    row.trim_changed.emit(row)
    page.refresh_plan()
    assert "keep" not in [page.combo_vformat.itemData(i) for i in range(page.combo_vformat.count())]
    assert combo_value(page.combo_vformat) == "mp4_h264"
    assert i18n.tr("merge.reason.trim") in page.path_label.text()
    assert page.duration_label.text() == i18n.tr("merge.total_duration", duration="0:25")
    # invalid trim text blocks the button and names the file
    row.trim_end.setText("zz")
    row.trim_changed.emit(row)
    page.refresh_plan()
    assert not page.btn_merge.isEnabled()
    assert "b.mp4" in page.error_label.text()
    row.reset_trim()
    page.refresh_plan()
    assert row.trims() == (None, None, True)
    assert page.btn_merge.isEnabled()


def test_mixed_clips_explain_reencoding_and_warn_hdr(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": dict(video=("h264", 1920, 1080, 30.0)),
                      "b.mov": dict(video=("hevc", 3840, 2160, 60.0), pix_fmt="yuv420p10le",
                                    color_transfer="smpte2084")})
    text = page.path_label.text()
    assert i18n.tr("merge.reason.size") in text and i18n.tr("merge.reason.fps") in text
    assert page.warn_banner.isVisibleTo(page)
    assert page.btn_merge.isEnabled()


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_files_that_cannot_be_copied_say_why(page, fake: FakeBackend, lang: str) -> None:  # noqa: ANN001, F811
    """1.1.1: another time base or codec header, and FLAC, are never joined by copying."""
    i18n.translator().load(lang)
    try:
        for kw, reason in ((dict(time_base="1/90000"), "timebase"), (dict(extradata="SHA256:2"), "encoder")):
            page.set_mode("join_video")
            page.clear_inputs()
            _add(page, fake, {"a.mp4": dict(time_base="1/15360", extradata="SHA256:1"),
                              "b.mp4": {"time_base": "1/15360", "extradata": "SHA256:1", **kw}})
            assert page.path_label.text() == i18n.tr("merge.path.reencode", reasons=i18n.tr(f"merge.reason.{reason}"))
            assert "keep" not in [page.combo_vformat.itemData(i) for i in range(page.combo_vformat.count())]
            assert page.btn_merge.isEnabled() and page.quality.isEnabled()
        assert fake.probed_tails and all(fake.probed_tails)  # the end of an MP4 is looked at, too
        page.set_mode("join_audio")
        page.clear_inputs()
        _add(page, fake, {"1.flac": {}, "2.flac": {}})
        assert "keep" not in [page.combo_aformat.itemData(i) for i in range(page.combo_aformat.count())]
        assert page.path_label.text() == i18n.tr("merge.path.reencode", reasons=i18n.tr("merge.reason.flac"))
        assert page.ext_label.text() == ".flac" and page.btn_merge.isEnabled()
    finally:
        i18n.translator().load("en")


def test_transition_length_enabled_only_with_transition(page) -> None:  # noqa: ANN001
    page.set_mode("join_video")
    set_combo_value(page.combo_transition, "none")
    pump()
    assert not page.combo_transition_s.isEnabled()
    set_combo_value(page.combo_transition, "fade")
    pump()
    assert page.combo_transition_s.isEnabled()


# --------------------------------------------------------------------------- mode C / D


def test_join_audio_crossfade_disables_gap_and_bit_depth_rules(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("join_audio")
    _add(page, fake, {"1.flac": dict(audio=("flac", 96000, 2, 24)), "2.flac": dict(audio=("flac", 96000, 2, 24))})
    assert page.combo_bd.isEnabled()  # automatic -> FLAC (all lossless)
    set_combo_value(page.combo_crossfade, "2")
    pump()
    assert not page.combo_gap.isEnabled()
    set_combo_value(page.combo_aformat, "mp3_320")
    pump()
    assert not page.combo_bd.isEnabled()
    assert page.btn_merge.isEnabled()
    assert page.ext_label.text() == ".mp3"


def test_mux_share_mp4_locked_for_unsupported_picture(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("mux")
    _add(page, fake, {"pic.avi": dict(video=("mpeg4", 1280, 720, 25.0), audio=None),
                      "snd.m4a": dict(audio=("aac", 48000, 2))})
    assert not page.chk_share.isEnabled()
    assert page.share_hint.property("status") == "warning"
    assert page.btn_merge.isEnabled()
    page.set_mode("music")
    page.set_mode("mux")
    page.clear_inputs()
    _add(page, fake, {"pic.mp4": dict(audio=None), "snd.m4a": dict(audio=("aac", 48000, 2))})
    assert page.chk_share.isEnabled()
    page.offset.setValue(-10.0)  # the 10 s sound would be cut away completely
    page.refresh_plan()
    assert not page.btn_merge.isEnabled()
    assert page.error_label.text() == i18n.tr("error.merge_offset")
    page.offset.setValue(1.5)
    page.refresh_plan()
    assert page.btn_merge.isEnabled()
    assert page.chk_share.isEnabled()


# --------------------------------------------------------------------------- probe failure / queue


def test_probe_failure_marks_row_and_blocks(page, fake: FakeBackend, tmp_path: Path) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": {}})
    bad = tmp_path / "notes.txt"
    bad.write_text("x")
    page.add_paths([str(bad)])
    assert wait_until(lambda: not page.probing)
    page.refresh_plan()
    rows = page.list_rows()
    assert len(rows) == 2 and rows[1].info is False
    assert not page.btn_merge.isEnabled()
    assert "notes.txt" in page.error_label.text()
    assert rows[1].property("error") is True


def test_merge_queues_options_and_shows_job(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    paths = _add(page, fake, {"a.mp4": dict(duration=10), "b.mp4": dict(duration=12)})
    page.name_edit.setText("Holiday")
    page.name_edit.textEdited.emit("Holiday")
    page.refresh_plan()
    page.merge()
    assert wait_until(lambda: not page.probing)
    q = fake.merge_queue()
    assert len(q.added) == 1
    opts = q.added[0]
    assert opts.mode == "join_video" and opts.output_name == "Holiday"
    assert [str(i.path) for i in opts.inputs] == paths
    assert len(q.added_info[0]) == 2
    job_id = q.last_id()
    row = page.queue_panel.row(job_id)
    assert row is not None and row.kind == "merge"
    q.start(job_id)
    q.emit_progress(job_id, 40.0, "2.0x", "0:10")
    pump()
    assert any("40" in t for t in visible_texts(row))
    q.finish(job_id, "C:/out/Holiday.mp4")
    pump()
    assert row.state == "done"
    # the list is still there for another run
    assert len(page.list_rows()) == 2


def test_default_name_follows_first_file_until_edited(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": {}, "b.mp4": {}})
    assert page.name_edit.text() == "a - merged"
    page.list_rows()[1].btn_up.click()
    pump()
    assert page.name_edit.text() == "b - merged"
    page.name_edit.setText("mine")
    page.name_edit.textEdited.emit("mine")
    page.list_rows()[1].btn_up.click()
    pump()
    assert page.name_edit.text() == "mine"


def test_not_ready_without_merger(fake: FakeBackend, app: QApplication) -> None:  # noqa: F811
    fake._fake_modules.pop("merger")  # noqa: SLF001
    from mat.ui.merge_page import MergePage

    p = MergePage()
    p.show()
    pump()
    assert p.banner.isVisibleTo(p)
    assert not p.btn_merge.isEnabled()
    p.close()
    p.deleteLater()


# --------------------------------------------------------------------------- i18n / layout


def test_retranslate_and_min_size(page, win: QWidget, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    translator = i18n.translator()
    win.resize(1000, 680)
    for mode in logic.MODES:
        page.set_mode(mode)
        if mode == "join_video":
            _add(page, fake, {"a.mp4": {}, "b.mp4": {}})
        for lang in ("vi", "en"):
            translator.load(lang)
            pump()
            texts = visible_texts(page)
            assert not [t for t in texts if t.startswith(("merge.", "error.merge"))], texts
            area = page.findChild(QWidget, "pageScroll")
            assert wait_until(lambda: area.horizontalScrollBar().maximum() == 0, 1500), (
                mode, lang, area.horizontalScrollBar().maximum())
    assert not translator._missing  # noqa: SLF001


# --------------------------------------------------------------------------- review fixes (#4, #6, #10, #12)


def test_failed_probe_is_not_sticky(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    """#4: a probe that failed (engine missing, timeout) is read again on re-add and after engines change."""
    conv = fake._fake_modules["converter"]  # noqa: SLF001
    real_probe = conv.probe_file
    calls = {"n": 0}

    def flaky(path: Path, timeout: float = 30.0, tail: bool = False):  # noqa: ANN202
        calls["n"] += 1
        if calls["n"] == 1:
            from fakes.fake_core import ConvertError

            raise ConvertError("error.engine_missing", "", name="ffprobe")
        return real_probe(path, timeout, tail)

    conv.probe_file = flaky
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": {}})
    row = page.list_rows()[0]
    assert row.info is False and not page.btn_merge.isEnabled()
    row.btn_remove.click()
    pump()
    assert "C:\\media\\a.mp4" not in page._infos and str(Path("C:/media/a.mp4")) not in page._infos  # noqa: SLF001
    _add(page, fake, {"a.mp4": {}, "b.mp4": {}})
    assert all(r.info for r in page.list_rows())
    assert page.btn_merge.isEnabled()
    # failure again, then the engines get installed: failed files are read again by themselves
    calls["n"] = 0
    page.clear_inputs()
    _add(page, fake, {"c.mp4": {}, "d.mp4": {}})
    assert page.list_rows()[0].info is False
    from mat.ui.bus import bus

    bus().engines_changed.emit()
    assert wait_until(lambda: not page.probing and all(r.info for r in page.list_rows()))


def test_changed_file_is_read_again_before_merging(page, fake: FakeBackend, tmp_path: Path) -> None:  # noqa: ANN001, F811
    """#4: a file re-exported under the same name is not merged with its old FileInfo."""
    page.set_mode("join_video")
    paths = _add(page, fake, {"a.mp4": dict(duration=10), "b.mp4": dict(duration=12)}, tmp_path)
    for p in paths:
        Path(p).write_bytes(b"x")
    page.clear_inputs()
    _add(page, fake, {"a.mp4": dict(duration=10), "b.mp4": dict(duration=12)}, tmp_path)
    assert page.duration_label.text() == i18n.tr("merge.total_duration", duration="0:22")
    probed = len(fake.probed_files)
    # re-added unchanged: the known info is reused (no new ffprobe run)
    page.add_paths([paths[0]])
    assert wait_until(lambda: not page.probing)
    assert len(fake.probed_files) == probed
    page.list_rows()[2].btn_remove.click()
    pump()
    # b.mp4 is replaced by a longer cut
    Path(paths[1]).write_bytes(b"longer file")
    fake.file_infos["b.mp4"] = make_info(paths[1], duration=40)
    page.merge()
    assert wait_until(lambda: not page.probing)
    page.refresh_plan()
    assert fake.merge_queue().added == []
    assert page.duration_label.text() == i18n.tr("merge.total_duration", duration="0:50")
    page.merge()
    assert wait_until(lambda: not page.probing)
    q = fake.merge_queue()
    assert len(q.added) == 1
    assert q.added_info[0][1].duration == 40


def test_folder_scan_runs_off_the_gui_thread(page, fake: FakeBackend, tmp_path: Path) -> None:  # noqa: ANN001, F811
    """#10: dropping a folder scans it on a worker thread; the page shows it as busy meanwhile."""
    sub = tmp_path / "clips" / "day 2"
    sub.mkdir(parents=True)
    for p in (tmp_path / "clips" / "b.mp4", tmp_path / "clips" / "a.mp4", sub / "c.mp4", tmp_path / "clips" / "x.txt"):
        p.write_bytes(b"x")
    page.set_mode("join_video")
    page.add_paths([str(tmp_path / "clips")])
    assert page.probing and not page.btn_merge.isEnabled()
    assert wait_until(lambda: not page.probing)
    assert _keys(page) == ["a.mp4", "b.mp4", "c.mp4"]


def test_output_preview_does_not_touch_the_disk_on_the_gui_thread(page, fake: FakeBackend, tmp_path: Path,  # noqa: ANN001, F811
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """#10: the instant preview ignores taken names; the worker then finds the free one."""
    out = tmp_path / "out"
    out.mkdir()
    (out / "a - merged.mp4").write_bytes(b"x")
    page.output.set_path(str(out))
    page._on_output_changed(str(out))  # noqa: SLF001
    page.set_mode("join_video")
    import threading

    main = threading.main_thread()
    seen: list[bool] = []  # True = a disk-checking call ran on the GUI thread
    mod = fake._fake_modules["merger"]  # noqa: SLF001
    real = mod.merged_output_path

    def spy(*a, **kw):  # noqa: ANN002, ANN003, ANN202
        if "exists" not in kw:  # the default checks the disk
            seen.append(threading.current_thread() is main)
        return real(*a, **kw)

    monkeypatch.setattr(mod, "merged_output_path", spy)
    _add(page, fake, {"a.mp4": {}, "b.mp4": {}})
    assert wait_until(lambda: "(1)" in page.name_hint.text(), 3000)
    assert seen and not any(seen)


def test_hw_detection_is_shared_with_convert(win: QWidget, fake: FakeBackend) -> None:  # noqa: F811
    """#6: the Merge page never runs its own detection; it asks the Convert page and gets its answer."""
    calls = {"n": 0}
    real = fake.detect_hw

    def counting(force: bool = False):  # noqa: ANN202
        calls["n"] += 1
        return real(force)

    fake.detect_hw = counting
    cp, mp = win.convert_page, win.merge_page
    cp._hw_state = "idle"  # noqa: SLF001 - as before the warm-up
    mp._hw_state = "idle"  # noqa: SLF001
    mp._caps = None  # noqa: SLF001
    win.show_page("merge")
    assert wait_until(lambda: mp._hw_state == "done")  # noqa: SLF001
    assert calls["n"] == 1
    assert mp._caps is cp._caps  # noqa: SLF001
    mp.detect_hw(force=True)  # asking again answers from Convert, no new detection
    assert wait_until(lambda: mp._hw_state == "done")  # noqa: SLF001
    assert calls["n"] == 1


def test_quality_from_merge_updates_convert_tooltip(page, win: QWidget) -> None:  # noqa: ANN001, F811
    """#12: Convert's slider follows the Merge page, tooltip included."""
    page.quality.setValue(83)
    pump()
    assert win.convert_page.quality.value() == 83
    assert win.convert_page.quality.toolTip() == "83"
    win.convert_page.quality.setValue(21)
    pump()
    assert page.quality.value() == 21


def test_busy_dialog_texts_mention_merging() -> None:
    """#9."""
    tr = i18n.translator()
    for lang, word in (("en", "merge"), ("vi", "ghép")):
        tr.load(lang)
        assert word in i18n.tr("common.confirm_quit_busy")
        assert word in i18n.tr("update.confirm_busy_install")
    tr.load("en")


# --------------------------------------------------------------------------- QA round 1


def test_durations_round_to_nearest_second() -> None:
    """QA (c): 20.5 s is "0:21" (round() alone gives banker's 0:20), the same everywhere."""
    assert logic.format_total(20.5) == "0:21"
    assert logic.format_total(20.49) == "0:20"
    assert logic.format_total(21.5) == "0:22"
    assert logic.format_total(3599.5) == "1:00:00"
    assert logic.format_clock(0.25) == "0:00.3"
    assert logic.format_clock(20.45) == "0:20.5"


def test_row_and_total_durations_use_the_same_rounding(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": dict(duration=20.5), "b.mp4": dict(duration=10.0)})
    assert page.list_rows()[0].length_label.text() == "0:21"
    assert page.duration_label.text() == i18n.tr("merge.total_duration", duration="0:31")


def test_failed_merge_does_not_say_conversion(page, fake: FakeBackend) -> None:  # noqa: ANN001, F811
    """QA (a): ffmpeg failure of a merge job reads "Merging failed", in the row, the toast and both languages."""
    from mat.ui.widgets.toast import Toast

    page.set_mode("join_video")
    _add(page, fake, {"a.mp4": {}, "b.mp4": {}})
    page.merge()
    assert wait_until(lambda: not page.probing)
    q = fake.merge_queue()
    job_id = q.last_id()
    q.start(job_id)
    q.fail(job_id, "error.ffmpeg_failed", "Conversion failed (exit 1)")
    pump()
    row = page.queue_panel.row(job_id)
    for lang in ("en", "vi"):
        i18n.translator().load(lang)
        assert row.error_text() == i18n.tr("error.merge_ffmpeg_failed")
        assert i18n.tr("error.ffmpeg_failed") not in row.error_text()
    i18n.translator().load("en")
    toasts = " ".join(t.text for t in Toast.active(page))
    assert i18n.tr("merge.toast_failed", reason=i18n.tr("error.merge_ffmpeg_failed")) in toasts
    assert "Conversion" not in toasts
    for lang, prefix in (("en", "Merge failed"), ("vi", "Ghép thất bại")):
        i18n.translator().load(lang)
        toast = i18n.tr("merge.toast_failed", reason=i18n.tr(logic.merge_error_key("error.ffmpeg_failed")))
        assert toast.count(prefix) == 1, toast  # no "Merge failed: Merging failed..."
    i18n.translator().load("en")
    assert logic.merge_error_key("error.disk_full") == "error.disk_full"
