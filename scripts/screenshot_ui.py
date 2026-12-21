"""Capture QA screenshots of every page on the real Windows platform plugin (not offscreen).

    .venv\\Scripts\\python.exe scripts\\screenshot_ui.py [--out project-docs/qa] [--size WxH]

Uses the real core where it works offline (``converter.probe_file`` on media generated with ffmpeg,
``hwaccel`` detection, engine versions, the options dataclasses) and the fakes from ``tests/fakes`` for
everything that needs the network or long-running jobs (link analysis, queues, updater). ``--fake-core``
(or no ffmpeg) uses the fakes only. Isolated profile; saves:
* ``t3-<page>-light-en.png`` and ``t3-<page>-dark-vi.png`` for download / convert / settings / about
* ``t3-download-queue-<theme>-<lang>.png``  - analyzed link + queue with running / merging / done / failed jobs
* ``t3-convert-hires-<theme>-<lang>.png``   - Audio tab, FLAC 24-bit 96 kHz, Hi-Res badge visible
* ``t3-min-<page>-vi.png``                   - 1000x680 minimum size in Vietnamese (longest strings)
* ``t3-qa-*.png``                           - QA round 1: long preview title, toasts over the queue,
  cancelled convert job, GitHub rate limit (vi + en), all at 1000x680

``--v102`` (fakes only, default ``--out project-docs/qa-screens``) saves just the 1.0.2 shots, in Light/Dark x
EN/VI: ``v102-download-threads-*`` (detected platform + a 2-video Threads post analyzed),
``v102-download-mixed-*`` (YouTube + TikTok links), ``v102-download-login-hint-*`` (Instagram + Facebook:
cookies hint) and ``v102-about-platforms-*`` (Supported platforms card). The output folder field shows a
neutral path.

``--v103`` (same rules, Light/Dark x EN/VI) saves the 1.0.3 shots of "Easy to share (H.264)": ``v103-option-off-*``,
``v103-option-on-*`` (Format locked to MP4), ``v103-queue-converting-*`` (converting, failed with a long file name,
done), plus ``v103-min-option-on-*`` and ``v103-audio-mode-*`` at 1000x680 (Light).

``--v104`` (same rules, Light/Dark x EN/VI) saves the new name and logo: ``v104-main-*`` and ``v104-about-*``.
Set ``QT_SCALE_FACTOR`` to see another display scaling, and ``--tag`` to keep the files apart.

``--merge`` (same rules, Light/Dark x EN/VI) saves the Merge page: ``merge-<mode>-*`` (files added) and
``merge-<mode>-options-*`` (scrolled to the options) for the 4 modes, ``merge-queue-*`` (running / done / failed
jobs), ``merge-error-*`` (invalid trim), plus ``merge-min-<mode>-*`` at 1000x680 (Light, VI and EN).

``--hidden`` renders with the native fonts without showing the window on the screen.

README pictures (``docs/screenshots``): run with ``--size 1120x680 --hidden``, then copy ``t3-download-<theme>-<lang>.png`` and
``t3-convert-hires-<theme>-<lang>.png`` there without the ``t3-`` prefix.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["QT_QPA_PLATFORM"] = "windows" if sys.platform == "win32" else os.environ.get("QT_QPA_PLATFORM", "")
_tmp = Path(tempfile.mkdtemp(prefix="mat-shots-"))
os.environ["MAT_DATA_DIR"] = str(_tmp / "data")
os.environ["MAT_CONFIG_DIR"] = str(_tmp / "config")
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6.QtCore import QEventLoop, QPointF, QRectF, Qt, QTimer, QUrl  # noqa: E402
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath  # noqa: E402

from fakes import FakeBackend, make_info, make_media_info  # noqa: E402
from mat import app as mat_app  # noqa: E402
from mat.core import i18n, settings, theme  # noqa: E402
from mat.ui.backend import Backend, set_backend  # noqa: E402

COMBOS = (("light", "en"), ("dark", "vi"))
PAGES = ("download", "convert", "merge", "settings", "about")
NEUTRAL_OUTPUT_DIR = r"D:\Videos\Multimedia Auto Tool"  # no user name in the shots
V102_COMBOS = (("light", "en"), ("light", "vi"), ("dark", "en"), ("dark", "vi"))
THREADS_POST = "https://www.threads.com/@creators/post/DWO52_igL3r"


class HybridBackend(FakeBackend):
    """Real core for offline pieces; fake queues / link probe / updater (no network, scripted job states)."""

    def __init__(self) -> None:
        super().__init__()
        from mat.core import converter, downloader, hwaccel

        fm = self._fake_modules
        fm["converter"] = types.SimpleNamespace(**{
            **vars(fm["converter"]), "ConvertOptions": converter.ConvertOptions, "FileInfo": converter.FileInfo,
            "probe_file": converter.probe_file, "crf_for_quality": converter.crf_for_quality})
        fm["downloader"] = types.SimpleNamespace(**{**vars(fm["downloader"]),
                                                    "DownloadOptions": downloader.DownloadOptions})
        fm["hwaccel"] = hwaccel
        # The (fake) update check reports the real installed versions; only yt-dlp gets a newer "latest".
        import re

        from mat.core import engines

        real = {name: engines.version(name) for name in ("yt-dlp", "ffmpeg", "deno")}
        ff = re.search(r"(20\d{6})", real["ffmpeg"] or "")
        ff_date = ff.group(1) if ff else "20261205"
        self.updater.engine_result = {
            "yt-dlp": (real["yt-dlp"], "2026.12.20"),
            "ffmpeg": (ff_date, ff_date),
            "deno": (real["deno"], real["deno"] or "2.9.8"),
        }

    def engines_missing(self) -> list[str]:
        return Backend.engines_missing(self)

    def engine_version(self, name: str) -> str | None:
        return Backend.engine_version(self, name)

    def invalidate_engines(self) -> None:
        Backend.invalidate_engines(self)


def make_media(folder: Path) -> list[Path] | None:
    """Short real files: WAV 24/96, FLAC 24/96, MP4 3840x2160 (needs ffmpeg)."""
    from mat.core import engines

    ffmpeg = engines.find("ffmpeg")
    if ffmpeg is None:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    tone = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=96000:duration=3", "-ac", "2"]
    jobs = {
        "Studio master - Track 01.wav": tone + ["-c:a", "pcm_s24le"],
        "Live session (24-96).flac": tone + ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"],
        "Concert 4K.mp4": ["-f", "lavfi", "-i", "testsrc2=size=3840x2160:rate=30:duration=2", "-f", "lavfi", "-i",
                           "sine=duration=2", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                           "-c:a", "aac", "-shortest"],
    }
    out = []
    for name, args in jobs.items():
        target = folder / name
        subprocess.run([str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", *args, str(target)], check=True,
                       **engines.popen_kwargs())
        out.append(target)
    return out


def pump(ms: int = 250) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def make_thumbnail(path: Path) -> str:
    """A 16:9 gradient poster with a play glyph, used as the fake video thumbnail."""
    img = QImage(640, 360, QImage.Format.Format_ARGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(0, 0, 640, 360)
    grad.setColorAt(0, QColor("#ff9a3c"))
    grad.setColorAt(0.55, QColor("#e2456b"))
    grad.setColorAt(1, QColor("#5b2a86"))
    p.fillRect(img.rect(), grad)
    p.setBrush(QColor(255, 255, 255, 60))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(470, 90), 140, 140)
    p.setBrush(QColor(0, 0, 0, 90))
    p.drawEllipse(QPointF(320, 180), 54, 54)
    tri = QPainterPath()
    tri.moveTo(305, 152)
    tri.lineTo(350, 180)
    tri.lineTo(305, 208)
    tri.closeSubpath()
    p.fillPath(tri, QColor("#ffffff"))
    p.setBrush(QColor(255, 255, 255, 230))
    p.drawRoundedRect(QRectF(24, 300, 220, 36), 8, 8)
    p.end()
    img.save(str(path))
    return QUrl.fromLocalFile(str(path)).toString()


def clear_toasts(win) -> None:  # noqa: ANN001
    from mat.ui.widgets.toast import Toast

    for t in Toast.active(win):
        t._remove()  # noqa: SLF001 - immediate removal for clean screenshots


def scroll_to(page, widget=None) -> None:  # noqa: ANN001
    """Scroll the page's QScrollArea so ``widget`` is at the top (``None`` = back to the top)."""
    from PySide6.QtWidgets import QScrollArea

    area = page.findChild(QScrollArea)
    if area is None:
        return
    bar = area.verticalScrollBar()
    if widget is None:
        bar.setValue(0)
    else:
        bar.setValue(max(0, widget.mapTo(area.widget(), widget.rect().topLeft()).y() - 24))
    pump(100)


def apply(theme_name: str, lang: str) -> None:
    theme.apply(theme_name)
    i18n.translator().load(lang)
    pump(150)


def grab(win, out: Path, name: str) -> Path:  # noqa: ANN001
    pump(350)
    path = out / name
    win.grab().save(str(path))
    print("saved", path.relative_to(ROOT) if path.is_relative_to(ROOT) else path)
    return path


def shoot_v102(win, fake, out: Path, thumb_url: str) -> None:  # noqa: ANN001
    """1.0.2: detected-platform label on the Download page and the Supported platforms card."""
    entry_formats = [{"format_id": "dash-v", "height": 1920, "vcodec": "vp9"},
                     {"format_id": "101", "height": 1280, "vcodec": "avc1"},
                     {"format_id": "dash-a", "vcodec": "none", "acodec": "mp4a"}]
    entries = [{"id": f"DWO52_igL3r-{n}", "title": f"Reorder photos and videos in your carousel ({n} of 2)",
                "thumbnail": thumb_url, "formats": entry_formats} for n in (1, 2)]
    fake.media[THREADS_POST] = make_media_info(
        THREADS_POST, title="Starting today, you can reorder photos and videos in your carousel posts",
        uploader="creators", duration=None, thumbnail_url=None, available_heights=(), is_playlist=True,
        entries=2, raw={"_type": "playlist", "entries": entries})
    dp, ab = win.download_page, win.about_page
    for theme_name, lang in V102_COMBOS:
        apply(theme_name, lang)
        tag = f"{theme_name}-{lang}"
        win.show_page(0)
        scroll_to(dp)
        dp.chk_playlist.setChecked(False)
        dp.url_edit.setPlainText(THREADS_POST)
        dp._analyze()  # noqa: SLF001
        pump(700)
        clear_toasts(win)
        grab(win, out, f"v102-download-threads-{tag}.png")
        dp.url_edit.setPlainText("https://www.youtube.com/watch?v=aqz-KE-bpKQ\n"
                                 "https://www.tiktok.com/@creator/video/7301234567890")
        dp._analyze()  # noqa: SLF001 - preview of the first link
        pump(700)
        clear_toasts(win)
        grab(win, out, f"v102-download-mixed-{tag}.png")
        dp.url_edit.setPlainText("https://www.instagram.com/reel/C1a2b3c4d5e/\n"
                                 "https://www.facebook.com/reel/1234567890")
        dp.preview_stack.setCurrentIndex(0)  # not analyzed: empty preview, no stale status
        dp._analyze_text = None  # noqa: SLF001
        dp.analyze_status.setText("")
        clear_toasts(win)
        grab(win, out, f"v102-download-login-hint-{tag}.png")
        dp.url_edit.setPlainText("")
        win.show_page("about")
        pump(300)
        scroll_to(ab, ab.platforms_card)
        clear_toasts(win)
        grab(win, out, f"v102-about-platforms-{tag}.png")
        scroll_to(ab)


def shoot_v103(win, fake, out: Path, thumb_url: str) -> None:  # noqa: ANN001
    """1.0.3: the "Easy to share (H.264)" option and a queue that is converting."""
    from mat.ui.widgets.common import set_combo_value

    title = "Starting today, you can reorder photos and videos in your carousel posts"
    fake.media[THREADS_POST] = make_media_info(THREADS_POST, title=title, uploader="creators", duration=30.0,
                                               thumbnail_url=thumb_url, available_heights=(1080, 720))
    dp = win.download_page
    win.show_page(0)
    set_combo_value(dp.container, "mkv")  # the format that has to come back when the option is off
    dp.url_edit.setPlainText(THREADS_POST)
    dp._analyze()  # noqa: SLF001
    pump(700)
    for theme_name, lang in V102_COMBOS:
        apply(theme_name, lang)
        for state in ("off", "on"):
            dp.chk_h264.setChecked(state == "on")
            scroll_to(dp)
            clear_toasts(win)
            grab(win, out, f"v103-option-{state}-{theme_name}-{lang}.png")

    # queue: one job converting, one whose conversion failed (long file name), one done
    dp.url_edit.setPlainText(f"{THREADS_POST}\nhttps://www.tiktok.com/@creator/video/7301234567890\n"
                             "https://www.youtube.com/watch?v=aqz-KE-bpKQ")
    dp._download()  # noqa: SLF001
    q = dp._queue  # noqa: SLF001
    converting, failed, done = list(q.job_map)
    long_name = ("A very long video title that keeps going and going until it no longer fits on one line of the queue "
                 "[7301234567890] (H.264).mp4")
    q.start(done)
    q.finish(done, str(Path(NEUTRAL_OUTPUT_DIR) / "Big Buck Bunny [aqz-KE-bpKQ] (H.264).mp4"))
    q.start(failed)
    q.job_map[failed].title = long_name
    q.emit_status(failed, "download.status.converting_h264")
    q.fail(failed, "error.h264_failed", "ffmpeg: conversion failed", name=long_name)
    q.start(converting)
    q.job_map[converting].title = title
    q.emit_status(converting, "download.status.converting_h264")
    q.emit_progress(converting, 86.0, "2.4x", "00:12")
    for theme_name, lang in V102_COMBOS:
        apply(theme_name, lang)
        clear_toasts(win)
        scroll_to(dp, dp.queue_panel)
        grab(win, out, f"v103-queue-converting-{theme_name}-{lang}.png")

    win.showNormal()
    win.resize(1000, 680)
    for lang in ("en", "vi"):
        apply("light", lang)
        for mode, name in (("video", "min-option-on"), ("audio", "audio-mode")):
            dp.mode.button(mode).click()
            scroll_to(dp, dp.options_card)
            clear_toasts(win)
            grab(win, out, f"v103-{name}-light-{lang}.png")
        dp.mode.button("video").click()


def shoot_v104(win, out: Path, suffix: str) -> None:  # noqa: ANN001
    """1.0.4: the new name and logo in the sidebar and on the About page."""
    for theme_name, lang in V102_COMBOS:
        apply(theme_name, lang)
        for index, page in ((0, "main"), ("about", "about")):
            win.show_page(index)
            pump(400)
            clear_toasts(win)
            grab(win, out, f"v104-{page}-{theme_name}-{lang}{suffix}.png")


MERGE_DIR = Path(r"D:\Videos\Holiday 2026")
MERGE_FILES = {
    "join_video": (("Beach day 4K.mp4", dict(duration=95.4, video=("h264", 3840, 2160, 30.0))),
                   ("Sunset timelapse.mp4", dict(duration=42.0, video=("h264", 3840, 2160, 30.0))),
                   ("Drone flight over the bay with a very long file name (final edit).mov",
                    dict(duration=31.5, video=("hevc", 1920, 1080, 60.0)))),
    "music": (("Beach day 4K.mp4", dict(duration=95.4, video=("h264", 3840, 2160, 30.0))),
              ("Summer vibes.mp3", dict(duration=185.2))),
    "join_audio": (("01 - Intro.flac", dict(duration=64.0, audio=("flac", 96000, 2, 24))),
                   ("02 - Morning light.flac", dict(duration=241.7, audio=("flac", 96000, 2, 24))),
                   ("03 - Rain on the window.mp3", dict(duration=198.3))),
    "mux": (("Concert (picture only).webm", dict(duration=300.0, video=("vp9", 2560, 1440, 30.0), audio=None)),
            ("Concert (sound).m4a", dict(duration=301.2, audio=("aac", 48000, 2)))),
}


def merge_thumb_png(src: Path) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice

    img = QImage(str(src)).scaledToWidth(160, Qt.TransformationMode.SmoothTransformation)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(data.data())


def fill_merge(page, fake, mode: str) -> None:  # noqa: ANN001
    page.set_mode(mode)
    page.clear_inputs()
    files = []
    for name, kw in MERGE_FILES[mode]:
        path = MERGE_DIR / name
        fake.file_infos[name] = make_info(path, **kw)
        files.append(str(path))
    page.add_paths(files)
    for _ in range(40):
        pump(100)
        if not page.probing:
            break


def shoot_merge(win, fake, out: Path, thumb: Path) -> None:  # noqa: ANN001
    """1.1.0: the Merge page, 4 modes, queue, an error, and the minimum window size."""
    fake.thumb_png = merge_thumb_png(thumb)
    win.show_page("merge")
    page = win.merge_page
    for theme_name, lang in V102_COMBOS:
        apply(theme_name, lang)
        for mode in ("music", "join_video", "join_audio", "mux"):
            fill_merge(page, fake, mode)
            if mode == "join_video":
                page.list_rows()[1].trim_start.setText("0:05")
                page.list_rows()[1].trim_end.setText("0:35.5")
                page.list_rows()[1].trim_changed.emit(page.list_rows()[1])
            scroll_to(page)
            clear_toasts(win)
            grab(win, out, f"merge-{mode}-{theme_name}-{lang}.png")
            scroll_to(page, page.options_card)
            grab(win, out, f"merge-{mode}-options-{theme_name}-{lang}.png")
        # an invalid trim blocks the Merge button
        fill_merge(page, fake, "join_video")
        row = page.list_rows()[0]
        row.trim_start.setText("1:40")
        row.trim_changed.emit(row)
        pump(200)
        scroll_to(page, page.output_card)
        clear_toasts(win)
        grab(win, out, f"merge-error-{theme_name}-{lang}.png")
        # queue: running, done, failed
        q = page._queue  # noqa: SLF001
        for mode in ("join_video", "music", "join_audio"):
            fill_merge(page, fake, mode)
            page.merge()
            for _ in range(40):
                pump(100)
                if not page.probing:
                    break
        ids = list(q.job_map)[-3:]
        q.start(ids[0])
        q.emit_progress(ids[0], 46.0, "2.4x", "0:42")
        q.start(ids[1])
        q.finish(ids[1], str(Path(NEUTRAL_OUTPUT_DIR) / "Beach day 4K - merged.mp4"))
        q.start(ids[2])
        q.fail(ids[2], "error.disk_full", "No space left on device")
        pump(300)
        clear_toasts(win)
        scroll_to(page, page.queue_panel)
        grab(win, out, f"merge-queue-{theme_name}-{lang}.png")
        for job_id in ids:
            q.cancel(job_id)
            page._on_remove(job_id)  # noqa: SLF001
    win.resize(1000, 680)
    for lang in ("vi", "en"):
        apply("light", lang)
        for mode in ("music", "join_video", "join_audio", "mux"):
            fill_merge(page, fake, mode)
            scroll_to(page)
            clear_toasts(win)
            grab(win, out, f"merge-min-{mode}-{lang}.png")
            scroll_to(page, page.options_card)
            grab(win, out, f"merge-min-{mode}-options-{lang}.png")
            scroll_to(page, page.output_card)
            grab(win, out, f"merge-min-{mode}-output-{lang}.png")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "project-docs" / "qa"))
    ap.add_argument("--size", default="", help="WxH; default = the app's own first-run size for this screen")
    ap.add_argument("--fake-core", action="store_true", help="fakes only (no ffmpeg needed)")
    ap.add_argument("--v102", action="store_true", help="only the 1.0.2 platform shots (implies --fake-core)")
    ap.add_argument("--v103", action="store_true", help="only the 1.0.3 H.264 option shots (implies --fake-core)")
    ap.add_argument("--v104", action="store_true", help="only the 1.0.4 name and logo shots (implies --fake-core)")
    ap.add_argument("--merge", action="store_true", help="only the 1.1.0 Merge page shots (implies --fake-core)")
    ap.add_argument("--tag", default="", help="suffix of the --v104 file names, e.g. 125")
    ap.add_argument("--hidden", action="store_true", help="do not show the window on the screen")
    args = ap.parse_args()
    if args.v102 or args.v103 or args.v104 or args.merge:
        args.fake_core = True
        if args.out == ap.get_default("out"):
            args.out = str(ROOT / "project-docs" / "qa-screens")
    display_dir = NEUTRAL_OUTPUT_DIR
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    size = tuple(int(v) for v in args.size.lower().split("x")) if args.size else None

    mat_app.setup_logging()
    media = None if args.fake_core else make_media(_tmp / "music")
    fake = FakeBackend() if media is None else HybridBackend()
    print("core:", "fakes only" if media is None else "real converter/hwaccel/engines + fake queues/updater")
    set_backend(fake)
    app = mat_app.create_app([sys.argv[0]])
    cfg = settings.current()
    cfg.check_updates_on_start = False
    if media is not None:  # detect once up front (~5 s) so no screenshot shows "Detecting..."
        caps, fresh = fake.detect_hw()
        if fresh:
            fake.remember_hw_caps(caps)
        print("hw caps:", ", ".join(caps.encoders()) if hasattr(caps, "encoders") else caps)
    # A realistic-looking folder for the screenshots; mkdir on it is a no-op (nothing is written there).
    out_dir = Path(display_dir)
    _real_mkdir = Path.mkdir

    def _mkdir(self, *a, **kw):  # noqa: ANN001, ANN002, ANN003
        if str(self).startswith(display_dir):
            return None
        return _real_mkdir(self, *a, **kw)

    Path.mkdir = _mkdir  # type: ignore[method-assign]
    cfg.output_dir = display_dir
    if args.merge:
        cfg.convert_output_dir = display_dir
    cfg.download_playlist = False

    thumb_url = make_thumbnail(_tmp / "thumb.png")
    url = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    fake.media[url] = make_media_info(url, thumbnail_url=thumb_url)

    from mat.ui.main_window import MainWindow

    win = MainWindow()
    if args.hidden:
        win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    if size:
        win.resize(*size)
    win.show()
    print("window size:", win.size().toTuple(), "work area:", win.screen().availableGeometry().getRect())
    pump(600)
    if args.v102:
        shoot_v102(win, fake, out, thumb_url)
        win.close()
        app.quit()
        return 0
    if args.v104:
        shoot_v104(win, out, f"-{args.tag}" if args.tag else "")
        win.close()
        app.quit()
        return 0
    if args.merge:
        shoot_merge(win, fake, out, _tmp / "thumb.png")
        win._quit_confirmed = True  # noqa: SLF001 - fake jobs are "running"; skip the quit dialog
        win.close()
        app.quit()
        return 0
    if args.v103:
        shoot_v103(win, fake, out, thumb_url)
        win._quit_confirmed = True  # noqa: SLF001 - fake jobs are "running"; skip the quit dialog
        win.close()
        app.quit()
        return 0

    for theme_name, lang in COMBOS:
        apply(theme_name, lang)
        fake.updater.release = None if lang == "en" else fake.updater.sample_release("1.1.0")
        for i, page in enumerate(PAGES):
            win.show_page(page)
            if page == "about":
                win.about_page.check_app()
                win.about_page.check_engines()
                pump(500)
                for _ in range(40):  # real `<engine> --version` calls run on a worker thread
                    ap = win.about_page
                    if ap._versions_task is None and ap._engine_task is None:  # noqa: SLF001
                        break
                    pump(250)
            clear_toasts(win)
            grab(win, out, f"t3-{page}-{theme_name}-{lang}.png")

    # ---- download page with analyzed link and a running queue
    for theme_name, lang in COMBOS:
        apply(theme_name, lang)
        win.show_page(0)
        dp = win.download_page
        dp.url_edit.setPlainText(url)
        dp._analyze()  # noqa: SLF001
        pump(700)
        dp.url_edit.setPlainText(url)
        q = dp._queue  # noqa: SLF001
        if not q.job_map:
            dp._download()  # noqa: SLF001 - running job with thumbnail
            a = q.last_id()
            dp.url_edit.setPlainText("https://www.facebook.com/reel/1234567890\nhttps://soundcloud.com/artist/track-name"
                                     "\nhttps://www.tiktok.com/@creator/video/7301234567890")
            dp._download()  # noqa: SLF001
            ids = list(q.job_map)
            reel, sc, tt = ids[-3], ids[-2], ids[-1]
            q.job_map[sc].title = "Artist - Track Name (Original Mix)"
            q.start(a)
            q.emit_status(a, "download.status.downloading")
            q.emit_progress(a, 62.4, "8.4 MiB/s", "00:41")
            q.start(sc)
            q.emit_progress(sc, 100.0, "", "")
            q.emit_status(sc, "download.status.converting")
            q.start(tt)
            q.finish(tt, str(out_dir / "Creator - Funny cat compilation [7301234567890].mp4"))
            q.start(reel)
            q.fail(reel, "error.login_required", "ERROR: [facebook] 1234567890: This video is only available for registered users")
        dp.url_edit.setPlainText("")
        clear_toasts(win)
        pump(200)
        scroll_to(dp, dp.queue_panel)
        grab(win, out, f"t3-download-queue-{theme_name}-{lang}.png")
        scroll_to(dp)

    # ---- convert page: audio tab, FLAC 24-bit 96 kHz -> Hi-Res
    src_dir = _tmp / "music"
    files = media or [src_dir / "Studio master - Track 01.wav", src_dir / "Live session (24-96).flac",
                      src_dir / "Concert 4K.mp4"]
    if media is None:
        src_dir.mkdir()
        for f in files:
            f.write_bytes(bytes(1))
    for theme_name, lang in COMBOS:
        apply(theme_name, lang)
        win.show_page("convert")
        cp = win.convert_page
        if not cp._order:  # noqa: SLF001
            cp.add_paths([str(f) for f in files])
            pump(600)
            for _ in range(40):  # real ffprobe runs on a worker thread
                if not cp.probing:
                    break
                pump(250)
        cp.tabs.setCurrentIndex(1)
        from mat.ui.widgets.common import set_combo_value

        set_combo_value(cp.apreset, "flac")
        set_combo_value(cp.sample_rate, "96000")
        set_combo_value(cp.bit_depth, "24")
        cp.table.clearSelection()
        cp.table.selectRow(1)
        pump(200)
        clear_toasts(win)
        assert cp.badge_hires.isVisible(), "Hi-Res badge should be visible"
        grab(win, out, f"t3-convert-hires-{theme_name}-{lang}.png")

    # ---- convert queue: FLAC job running (encoder shown), one done, one queued
    apply("light", "en")
    win.show_page("convert")
    cp = win.convert_page
    cq = cp._queue  # noqa: SLF001
    if not cq.job_map:
        cp._convert()  # noqa: SLF001
        ids = list(cq.job_map)
        first, second = ids[0], ids[1]
        cq.start(second)
        cq.finish(second, str(src_dir / "Live session (24-96) (1).flac"))
        cq.start(first)
        cq.job_map[first].used_encoder = "flac"
        cq.emit_status(first, "convert.status.converting")
        cq.emit_progress(first, 37.0, "4.2x", "00:58")
    clear_toasts(win)
    pump(200)
    scroll_to(cp, cp.queue_panel)
    grab(win, out, "t3-convert-queue-light-en.png")
    scroll_to(cp)

    # ---- minimum size in Vietnamese (longest strings)
    apply("light", "vi")
    win.showNormal()
    win.resize(1000, 680)
    for i, page in enumerate(PAGES):
        win.show_page(page)
        clear_toasts(win)
        grab(win, out, f"t3-min-{page}-vi.png")

    # ---- QA round 1 scenes at 1000x680, Vietnamese (m1 rate limit, m3 width, m4 preview, m5 toasts, m6 cancel)
    from mat.ui.widgets.toast import Toast

    long_title = ("Love Can Make Your Heart Go Crazy - Tokyo Square (Lofi Cover) | Lyrics & Vietsub "
                  "[dM9oozHmNPc] - extended edition with a very long description that keeps going ") * 2
    long_url = "https://www.youtube.com/watch?v=dM9oozHmNPc"
    fake.media[long_url] = make_media_info(long_url, title=long_title[:300], thumbnail_url=thumb_url)
    win.show_page(0)
    dp = win.download_page
    size_before = win.size()
    dp.url_edit.setPlainText(long_url)
    dp._analyze()  # noqa: SLF001
    pump(700)
    dp._download()  # noqa: SLF001
    q = dp._queue  # noqa: SLF001
    lid = q.last_id()
    q.job_map[lid].title = long_title[:300]
    q.start(lid)
    q.finish(lid, str(out_dir / (long_title[:300] + ".mp4")))
    pump(300)
    print("window size before/after 300-char job:", size_before.toTuple(), win.size().toTuple())
    clear_toasts(win)
    scroll_to(dp)
    grab(win, out, "t3-qa-preview-long-title-vi.png")
    scroll_to(dp, dp.queue_panel)
    Toast.show_message(win, f"Đã tải: {long_title[:120]}.mp4", "success", 60000)
    Toast.show_message(win, "Đã thêm 1 liên kết vào hàng đợi", "info", 60000)
    grab(win, out, "t3-qa-toasts-queue-vi.png")
    clear_toasts(win)

    win.show_page("convert")
    cp = win.convert_page
    cq = cp._queue  # noqa: SLF001
    cp._convert()  # noqa: SLF001
    cid = cq.last_id()
    cq.start(cid)
    cq.emit_progress(cid, 20.0, "1.1x", "02:10")
    cq.job_map[cid].state = "cancelled"
    cq.job_map[cid].cancelled.emit()
    pump(200)
    clear_toasts(win)
    scroll_to(cp, cp.queue_panel)
    grab(win, out, "t3-qa-convert-cancelled-vi.png")
    scroll_to(cp)

    win.show_page("about")
    ab = win.about_page
    fake.updater.release = None
    fake.updater.fail_check = "update.rate_limited"
    fake.updater.fail_params = {"time": "14:05"}
    ab.check_app()
    pump(600)
    clear_toasts(win)
    grab(win, out, "t3-qa-ratelimit-vi.png")
    apply("light", "en")
    grab(win, out, "t3-qa-ratelimit-en.png")
    fake.updater.fail_check = None

    win._quit_confirmed = True  # noqa: SLF001 - fake jobs are "running"; skip the quit dialog
    win.close()
    app.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
