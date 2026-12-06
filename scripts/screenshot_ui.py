"""Capture QA screenshots of every page on the real Windows platform plugin (not offscreen).

    .venv\\Scripts\\python.exe scripts\\screenshot_ui.py [--out project-docs/qa] [--size 1100x720]

Uses the real core where it works offline (``converter.probe_file`` on media generated with ffmpeg,
``hwaccel`` detection, engine versions, the options dataclasses) and the fakes from ``tests/fakes`` for
everything that needs the network or long-running jobs (link analysis, queues, updater). ``--fake-core``
(or no ffmpeg) uses the fakes only. Isolated profile; saves:
* ``t3-<page>-light-en.png`` and ``t3-<page>-dark-vi.png`` for download / convert / settings / about
* ``t3-download-queue-<theme>-<lang>.png``  - analyzed link + queue with running / merging / done / failed jobs
* ``t3-convert-hires-<theme>-<lang>.png``   - Audio tab, FLAC 24-bit 96 kHz, Hi-Res badge visible
* ``t3-min-size-vi.png``                     - 1000x680 minimum size in Vietnamese (longest strings)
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

from fakes import FakeBackend, make_media_info  # noqa: E402
from mat import app as mat_app  # noqa: E402
from mat.core import i18n, settings, theme  # noqa: E402
from mat.ui.backend import Backend, set_backend  # noqa: E402

COMBOS = (("light", "en"), ("dark", "vi"))
PAGES = ("download", "convert", "settings", "about")
DISPLAY_OUTPUT_DIR = r"C:\Users\dunx\Videos\Multimedia Auto Tool"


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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "project-docs" / "qa"))
    ap.add_argument("--size", default="1100x720")
    ap.add_argument("--fake-core", action="store_true", help="fakes only (no ffmpeg needed)")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    w, h = (int(v) for v in args.size.lower().split("x"))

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
    out_dir = Path(DISPLAY_OUTPUT_DIR)
    _real_mkdir = Path.mkdir

    def _mkdir(self, *a, **kw):  # noqa: ANN001, ANN002, ANN003
        if str(self).startswith(DISPLAY_OUTPUT_DIR):
            return None
        return _real_mkdir(self, *a, **kw)

    Path.mkdir = _mkdir  # type: ignore[method-assign]
    cfg.output_dir = DISPLAY_OUTPUT_DIR

    thumb_url = make_thumbnail(_tmp / "thumb.png")
    url = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    fake.media[url] = make_media_info(url, thumbnail_url=thumb_url)

    from mat.ui.main_window import MainWindow

    win = MainWindow()
    win.resize(w, h)
    win.show()
    pump(600)

    for theme_name, lang in COMBOS:
        apply(theme_name, lang)
        fake.updater.release = None if lang == "en" else fake.updater.sample_release("1.1.0")
        for i, page in enumerate(PAGES):
            win.show_page(i)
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
        win.show_page(1)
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
    win.show_page(1)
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
        win.show_page(i)
        clear_toasts(win)
        grab(win, out, f"t3-min-{page}-vi.png")

    win._quit_confirmed = True  # noqa: SLF001 - fake jobs are "running"; skip the quit dialog
    win.close()
    app.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
