"""Tests for mat.core.downloader (pure functions, queue logic, cleanup, process-tree kill)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from mat.core import downloader as dl
from mat.core import errors, settings

FIX = Path(__file__).parent / "fixtures"
EXE = Path(r"C:\e\yt-dlp.exe")
FFDIR = Path(r"C:\e")
DENO = Path(r"C:\e\deno.exe")


def args_for(**kw) -> list[str]:
    opts = dl.DownloadOptions(url="https://www.youtube.com/watch?v=dM9oozHmNPc", output_dir=Path(r"C:\out"), **kw)
    return dl.build_ytdlp_args(opts, ytdlp=EXE, ffmpeg_dir=FFDIR, deno=DENO)


def value_after(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


# ---- format selector / args ------------------------------------------------------


@pytest.mark.parametrize(
    ("quality", "container", "expected"),
    [
        ("best", "mp4", ["-f", "bv*+ba/b", "--merge-output-format", "mp4"]),
        ("1080", "mp4", ["-f", "bv*+ba/b", "-S", "res:1080", "--merge-output-format", "mp4"]),
        ("2160", "mkv", ["-f", "bv*+ba/b", "-S", "res:2160", "--merge-output-format", "mkv"]),
        ("360", "mp4", ["-f", "bv*+ba/b", "-S", "res:360", "--merge-output-format", "mp4"]),
        ("720", "webm", ["-f", "bv*[ext=webm]+ba[ext=webm]/bv*+ba/b", "-S", "res:720",
                         "--merge-output-format", "webm/mkv"]),
        ("best", "webm", ["-f", "bv*[ext=webm]+ba[ext=webm]/bv*+ba/b", "--merge-output-format", "webm/mkv"]),
    ],
)
def test_format_selector_video(quality: str, container: str, expected: list[str]) -> None:
    assert dl.format_selector("video", quality, container) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("fmt", "aq"), [("mp3", "320K"), ("m4a", "0"), ("flac", "0"), ("wav", "0"), ("opus", "0")]
)
def test_format_selector_audio(fmt: str, aq: str) -> None:
    assert dl.format_selector("audio", "best", fmt) == [  # type: ignore[arg-type]
        "-f", "ba/b", "-x", "--audio-format", fmt, "--audio-quality", aq,
    ]


def test_build_args_always_present() -> None:
    a = args_for()
    assert a[0] == str(EXE)
    for flag in ("--newline", "--no-colors", "--no-overwrites", "--windows-filenames", "--no-quiet", "--no-simulate"):
        assert flag in a
    assert value_after(a, "--js-runtimes") == f"deno:{DENO}"
    assert value_after(a, "--ffmpeg-location") == str(FFDIR)
    assert value_after(a, "-P") == r"C:\out"
    assert value_after(a, "-o") == "%(title).80s [%(id)s].%(ext)s"
    assert value_after(a, "--encoding") == "utf-8"
    tpl = value_after(a, "--progress-template")
    assert tpl.startswith("download:MAT|")
    assert "%(progress.total_bytes,progress.total_bytes_estimate)s" in tpl
    prints = [a[i + 1] for i, x in enumerate(a) if x == "--print"]
    assert "after_move:MATFILE|%(filepath)s" in prints
    assert a[-2:] == ["--", "https://www.youtube.com/watch?v=dM9oozHmNPc"]
    assert "--no-playlist" in a and "--yes-playlist" not in a


def test_build_args_video_options() -> None:
    a = args_for(quality="1080", container="mp4", subtitles=True, subtitle_langs="vi,en", embed_thumbnail=True,
                 cookies_file=r"C:\c\cookies.txt", rate_limit="5M", playlist=True)
    assert value_after(a, "-f") == "bv*+ba/b" and value_after(a, "-S") == "res:1080"
    assert value_after(a, "--merge-output-format") == "mp4"
    assert value_after(a, "--sub-langs") == "vi,en"
    assert "--write-subs" in a and "--embed-subs" in a
    assert "--embed-thumbnail" in a
    assert value_after(a, "--cookies") == r"C:\c\cookies.txt"
    assert value_after(a, "--limit-rate") == "5M"
    assert "--yes-playlist" in a and "--no-playlist" not in a


def test_build_args_audio_mp3() -> None:
    a = args_for(mode="audio", audio_format="mp3", subtitles=True, embed_thumbnail=True)
    assert value_after(a, "--audio-format") == "mp3"
    assert value_after(a, "--audio-quality") == "320K"
    assert "-x" in a
    assert "--merge-output-format" not in a
    assert "--write-subs" not in a  # no subtitles for audio
    assert "--embed-thumbnail" in a


@pytest.mark.parametrize(
    ("kw", "thumb"),
    [
        ({"mode": "audio", "audio_format": "wav"}, False),
        ({"mode": "audio", "audio_format": "flac"}, True),
        ({"mode": "audio", "audio_format": "opus"}, True),
        ({"mode": "video", "container": "webm"}, False),
        ({"mode": "video", "container": "mkv"}, True),
    ],
)
def test_embed_thumbnail_only_where_supported(kw: dict, thumb: bool) -> None:
    assert ("--embed-thumbnail" in args_for(embed_thumbnail=True, **kw)) is thumb


def test_invalid_rate_limit_ignored() -> None:
    assert "--limit-rate" not in args_for(rate_limit="fast please")
    assert value_after(args_for(rate_limit="1.5m"), "--limit-rate") == "1.5m"


def test_probe_args() -> None:
    a = dl.build_probe_args("https://x.y/z", False, ytdlp=EXE, deno=DENO)
    assert a[:4] == [str(EXE), "--compat-options", "no-certifi", "-J"] and "--no-playlist" in a and "--flat-playlist" not in a
    assert value_after(a, "--js-runtimes") == f"deno:{DENO}"
    b = dl.build_probe_args("https://x.y/z", True, ytdlp=EXE, deno=DENO, cookies_file="c.txt")
    assert "--flat-playlist" in b and value_after(b, "--cookies") == "c.txt"
    assert b[-1] == "https://x.y/z"


def test_from_settings() -> None:
    s = settings.Settings(download_mode="audio", audio_format="flac", download_quality="bogus",
                          output_dir=r"C:\dl", rate_limit="2M", cookies_file="ck.txt")
    o = dl.DownloadOptions.from_settings("  https://a.b/c  ", s)
    assert o.url == "https://a.b/c" and o.mode == "audio" and o.audio_format == "flac"
    assert o.quality == "best" and o.output_dir == Path(r"C:\dl") and o.rate_limit == "2M"
    assert o.cookies_file == "ck.txt"


# ---- progress parsing --------------------------------------------------------------


def test_parse_progress_line_basic() -> None:
    p = dl.parse_progress_line("MAT|1047552|4642934|12524233.349888831|0|downloading")
    assert p is not None
    assert p.downloaded == 1047552 and p.total == 4642934 and p.eta == 0
    assert p.pct == pytest.approx(22.56, abs=0.01)
    assert p.speed == pytest.approx(12524233.35)


def test_parse_progress_line_na_and_finished() -> None:
    p = dl.parse_progress_line("MAT|2048|NA|NA|NA|downloading")
    assert p is not None and p.total is None and p.speed is None and p.eta is None and p.pct == 0.0
    f = dl.parse_progress_line("MAT|4045309|4045309|8227306.1|NA|finished")
    assert f is not None and f.pct == 100.0 and f.status == "finished"
    # float estimate (total_bytes_estimate is a float for fragmented downloads)
    e = dl.parse_progress_line("MAT|500|1000.0|NA|3|downloading")
    assert e is not None and e.total == 1000 and e.pct == 50.0


@pytest.mark.parametrize("line", ["", "[download] 10%", "MAT|1|2", "xMAT|1|2|3|4|downloading"])
def test_parse_progress_line_rejects(line: str) -> None:
    assert dl.parse_progress_line(line) is None


def test_fixture_progress_and_status_sequence() -> None:
    lines = (FIX / "ytdlp_video_merge.log").read_text("utf-8").splitlines()
    tracker = dl._ProgressTracker()
    overall: list[float] = []
    statuses: list[str] = []
    for line in lines:
        p = dl.parse_progress_line(line)
        if p:
            overall.append(tracker.overall(p.pct))
            continue
        tracker.on_line(line)
        st = dl.status_for_line(line)
        if st and (not statuses or statuses[-1] != st):
            statuses.append(st)
    assert overall, "fixture must contain progress lines"
    assert overall == sorted(overall), "overall progress must not go backwards across video+audio parts"
    assert overall[-1] == pytest.approx(100.0)
    assert any(abs(o - 90.0) < 1e-6 for o in overall)  # finished video part = 90 % (it is most of the bytes)
    assert statuses[0] == "download.status.downloading"
    assert "download.status.merging" in statuses
    assert statuses[-1] == "download.status.postprocess"


def test_fixture_final_path_marker() -> None:
    lines = (FIX / "ytdlp_video_merge.log").read_text("utf-8").splitlines()
    files = [ln[len(dl.FILE_MARKER):] for ln in lines if ln.startswith(dl.FILE_MARKER)]
    assert len(files) == 1 and files[0].endswith("[dM9oozHmNPc].mp4")


def test_playlist_progress_tracker() -> None:
    t = dl._ProgressTracker()
    t.on_line("[download] Downloading item 2 of 4")
    t.on_line("[info] abc: Downloading 1 format(s): 251")
    t.on_line("[download] Destination: C:\\o\\x.webm")
    assert t.overall(50) == pytest.approx(37.5)


@pytest.mark.parametrize(
    ("bps", "text"),
    [(None, ""), (0, ""), (512, "512 B/s"), (2048, "2.0 KB/s"), (2.3 * 1024 * 1024, "2.3 MB/s")],
)
def test_format_speed(bps, text) -> None:
    assert dl.format_speed(bps) == text


@pytest.mark.parametrize(("sec", "text"), [(None, ""), (0, "00:00"), (42, "00:42"), (125, "02:05"), (3723, "1:02:03")])
def test_format_eta(sec, text) -> None:
    assert dl.format_eta(sec) == text


@pytest.mark.parametrize(
    ("name", "base"),
    [
        ("X [id].f396.mp4", "X [id]"),
        ("X [id].f396.mp4.part", "X [id]"),
        ("X [id].f251.webm.part-Frag12", "X [id]"),
        ("X [id].f616.mp4.part-Frag2.part", "X [id]"),
        ("X [id].mp4", "X [id]"),
        ("X [id].temp.mp4", "X [id]"),
        ("X [id].webp", "X [id]"),
        ("A.B [id].f140-drc.m4a", "A.B [id]"),
    ],
)
def test_file_base(name: str, base: str) -> None:
    assert dl.file_base(name) == base


# ---- media info ------------------------------------------------------------------------


def test_parse_media_info_fixture() -> None:
    data = json.loads((FIX / "ytdlp_probe_video.json").read_text("utf-8"))
    mi = dl.parse_media_info(data, "https://www.youtube.com/watch?v=dM9oozHmNPc")
    assert mi.title.startswith("Love Can Make Your Heart Go Crazy")
    assert mi.duration == 233
    assert not mi.is_playlist and mi.entries == 1
    assert mi.available_heights == (1080, 720, 480, 360, 240, 144)  # storyboards (27/45/90) excluded
    assert any(f.vcodec and f.vcodec.startswith("avc1") for f in mi.formats)
    assert mi.thumbnail_url


def test_parse_media_info_playlist() -> None:
    mi = dl.parse_media_info({"_type": "playlist", "title": "PL", "entries": [{"id": "a"}, {"id": "b"}]})
    assert mi.is_playlist and mi.entries == 2 and mi.formats == [] and mi.available_heights == ()


# ---- error classification -----------------------------------------------------------------

YTDLP_ERRORS = {
    errors.LOGIN_REQUIRED: [
        "ERROR: [instagram] C123: Requested content is not available, rate-limit reached or login required. "
        "Use --cookies, --cookies-from-browser, --username and --password, --netrc-cmd, or --netrc (instagram) "
        "to provide account credentials",
        "ERROR: [facebook] 123: This video is only available for registered users. Use --cookies",
        "ERROR: [youtube] abc: Join this channel to get access to members-only content like this video",
    ],
    errors.PRIVATE_VIDEO: ["ERROR: [youtube] abc: Private video. Sign in if you've been granted access to this video"],
    errors.GEO_BLOCKED: [
        "ERROR: [youtube] abc: The uploader has not made this video available in your country",
        "ERROR: [vimeo] 1: This video is not available in your country. Geo-restricted",
    ],
    errors.UNSUPPORTED_URL: [
        "ERROR: Unsupported URL: https://example.com/page",
        "ERROR: 'not a link' is not a valid URL. Set --default-search \"ytsearch\" to search YouTube",
    ],
    errors.VIDEO_UNAVAILABLE: [
        "ERROR: [youtube] abc: Video unavailable. This video has been removed by the uploader",
        "ERROR: [tiktok] 1: Unable to download webpage: HTTP Error 404: Not Found",
    ],
    errors.AGE_RESTRICTED: [
        "ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate for some users.",
    ],
    errors.RATE_LIMITED: ["ERROR: [youtube] abc: Unable to download webpage: HTTP Error 429: Too Many Requests"],
    errors.ENGINE_OUTDATED: [
        "ERROR: [youtube] abc: Unable to extract initial player response; please report this issue on "
        "https://github.com/yt-dlp/yt-dlp/issues",
        "WARNING: [youtube] abc: nsig extraction failed: Some formats may be missing\nERROR: [youtube] abc: "
        "nsig extraction failed: You may experience throttling",
    ],
    # 1.0.2: a 403 is the site refusing (Bilibili CDN, TikTok), not necessarily an outdated engine
    errors.HTTP_FORBIDDEN: ["ERROR: unable to download video data: HTTP Error 403: Forbidden"],
    errors.BOT_CHECK: [
        "ERROR: [youtube] abc: Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies "
        "for the authentication.",
        "ERROR: [youtube] abc: Sign in to confirm you\u2019re not a bot. This helps protect our community.",
    ],
    errors.NETWORK: [
        "ERROR: [youtube] abc: Unable to download webpage: <urlopen error [Errno 11001] getaddrinfo failed> "
        "(caused by URLError(gaierror(11001, 'getaddrinfo failed')))",
        "ERROR: [download] Got error: The read operation timed out. Giving up after 10 retries",
        "ERROR: [generic] Unable to download webpage: ('Connection aborted.', "
        "ConnectionResetError(10054, 'An existing connection was forcibly closed by the remote host'))",
    ],
    errors.DISK_FULL: ["ERROR: unable to write data: [Errno 28] No space left on device"],
    errors.ENGINE_MISSING: [
        "ERROR: You have requested merging of multiple formats but ffmpeg is not installed. Aborting due to "
        "--abort-on-error",
        "ERROR: Postprocessing: ffprobe and ffmpeg not found. Please install or provide the path using "
        "--ffmpeg-location",
    ],
    errors.GENERIC: ["", "ERROR: something completely different happened"],
}


@pytest.mark.parametrize(
    ("key", "text"), [(k, t) for k, samples in YTDLP_ERRORS.items() for t in samples]
)
def test_classify_error(key: str, text: str) -> None:
    assert dl.classify_error(text) == key


def test_classify_ignores_warnings_when_error_lines_exist() -> None:
    text = (
        "WARNING: [youtube] No supported JavaScript runtime could be found ... --cookies ...\n"
        "ERROR: [youtube] abc: Private video. Sign in if you've been granted access"
    )
    assert dl.classify_error(text) == errors.PRIVATE_VIDEO


def test_error_and_status_keys_exist_in_i18n(resources: Path) -> None:
    en = json.loads((resources / "i18n" / "en.json").read_text("utf-8"))
    missing = [k for k in errors.ALL_KEYS if k not in en]
    statuses = {k for _, k in dl.STATUS_PREFIXES} | {
        "download.status.preparing", "download.status.downloading", "download.status.done",
        "convert.status.probing", "convert.status.converting", "convert.status.done", "convert.warn_upsample",
    }
    missing += [k for k in statuses if k not in en]
    assert not missing, missing


# ---- queue logic (fake jobs, no engines) --------------------------------------------------------


class FakeJob(dl.JobBase):
    def __init__(self, job_id: str, options: dict) -> None:
        super().__init__(job_id, options)

    def _execute(self) -> None:
        end = time.monotonic() + self.options.get("seconds", 0.05)
        while time.monotonic() < end:
            if self._cancel.is_set():
                self._finish_cancelled()
                return
            time.sleep(0.01)
        if self.options.get("fail"):
            self._finish_failed(errors.NETWORK, "boom")
        else:
            self._finish_done("C:/out/file.mp4")


class FakeQueue(dl.JobQueueBase):
    def _create_job(self, job_id: str, options: dict, **kw) -> FakeJob:
        return FakeJob(job_id, options)


@pytest.fixture
def qapp():
    from PySide6.QtCore import QCoreApplication

    return QCoreApplication.instance() or QCoreApplication([])


def spin(qapp, cond, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("timeout waiting for condition")
        qapp.processEvents()
        time.sleep(0.005)


def test_queue_respects_max_parallel_and_reports(qapp) -> None:
    q = FakeQueue(max_parallel=2)
    finished: dict[str, str] = {}
    peak = [0]
    idle = []
    q.job_finished.connect(lambda j, s: finished.__setitem__(j, s))
    q.job_started.connect(lambda _j: peak.__setitem__(0, max(peak[0], q.running_count())))
    q.queue_idle.connect(lambda: idle.append(1))
    ids = [q.add({"seconds": 0.15}) for _ in range(4)] + [q.add({"seconds": 0.05, "fail": True})]
    assert q.is_busy()
    spin(qapp, lambda: len(finished) == 5)
    spin(qapp, lambda: not q._threads)
    assert peak[0] == 2
    assert [finished[i] for i in ids] == ["done"] * 4 + ["failed"]
    assert idle and not q.is_busy()
    job = q.job(ids[-1])
    assert job is not None and job.error_key == errors.NETWORK
    new_id = q.retry(ids[-1])
    assert new_id != ids[-1]
    spin(qapp, lambda: new_id in finished)
    q.remove(ids[0])
    assert q.job(ids[0]) is None


def test_queue_cancel_running_and_pending(qapp) -> None:
    q = FakeQueue(max_parallel=1)
    states: dict[str, str] = {}
    q.job_finished.connect(lambda j, s: states.__setitem__(j, s))
    a = q.add({"seconds": 5})
    b = q.add({"seconds": 5})
    spin(qapp, lambda: q.running_count() == 1)
    q.cancel(b)  # pending
    assert states[b] == "cancelled"
    q.cancel(a)  # running
    spin(qapp, lambda: a in states)
    assert states[a] == "cancelled"
    spin(qapp, lambda: not q._threads)
    assert not q.is_busy()


class FakeDownloadJob(dl.DownloadJob):
    """A real job on a real thread; ``behaviour`` ("ok" | "fail" | "slow") comes from the rate_limit field."""

    active: list[str] = []
    overlaps: list[str] = []

    def _execute(self) -> None:
        key = f"{self.options.url.strip().partition('#')[0]}|{self.options.output_dir}"
        self.overlaps += [key] if key in self.active else []
        self.active.append(key)
        try:
            end = time.monotonic() + (30.0 if self.options.rate_limit == "slow" else 0.15)
            while time.monotonic() < end and not self._cancel.is_set():
                time.sleep(0.01)
            if self._cancel.is_set():
                self._finish_cancelled()
            elif self.options.rate_limit == "fail":
                self._finish_failed(errors.NETWORK, "boom")
            else:
                self._finish_done("C:/out/file.mp4")
            time.sleep(0.1)  # cleaning up after the terminal signal
        finally:
            self.active.remove(key)


class SameLinkQueue(dl.DownloadQueue):
    def __init__(self, max_parallel: int = 3) -> None:
        super().__init__(max_parallel)
        FakeDownloadJob.active, FakeDownloadJob.overlaps = [], []
        self.states: dict[str, str] = {}
        self.started: list[str] = []
        self.job_finished.connect(lambda j, s: self.states.__setitem__(j, s))
        self.job_started.connect(self.started.append)

    def _create_job(self, job_id: str, options: dl.DownloadOptions, **kw) -> FakeDownloadJob:
        return FakeDownloadJob(job_id, options)

    def put(self, url: str = "https://a.b/v?id=1", folder: str = "C:/o", behaviour: str = "ok", **kw) -> str:
        return self.add(dl.DownloadOptions(url=url, output_dir=Path(folder), rate_limit=behaviour, **kw))


@pytest.mark.parametrize("prefer_h264", [False, True])
def test_same_link_twice_runs_one_after_the_other(qapp, prefer_h264: bool) -> None:
    q = SameLinkQueue()
    a = q.put(prefer_h264=prefer_h264)
    b = q.put(" https://a.b/v?id=1#t=5 ", "C:/x/../O/", prefer_h264=prefer_h264)
    other = q.put("https://a.b/v?id=2")
    assert q.started == [a, other] and q.job(b).state == "queued"  # type: ignore[union-attr]
    spin(qapp, lambda: len(q.states) == 3 and not q._threads)
    assert q.states == {a: "done", b: "done", other: "done"} and not FakeDownloadJob.overlaps
    assert not q.is_busy()


def test_waiting_download_does_not_use_a_slot(qapp) -> None:
    q = SameLinkQueue(max_parallel=2)
    a, b = q.put(behaviour="slow"), q.put()
    others = [q.put(f"https://a.b/v?id={n}") for n in (2, 3)]
    spin(qapp, lambda: all(o in q.states for o in others))  # both pass the waiting job
    assert q.job(b).state == "queued" and a not in q.states  # type: ignore[union-attr]
    q.cancel(a)
    spin(qapp, lambda: b in q.states and not q._threads)
    assert (q.states[a], q.states[b]) == ("cancelled", "done") and not FakeDownloadJob.overlaps


def test_cancel_a_waiting_download(qapp) -> None:
    q = SameLinkQueue()
    a, b, c = q.put(), q.put(), q.put()
    q.cancel(b)
    assert q.states == {b: "cancelled"}
    spin(qapp, lambda: len(q.states) == 3 and not q._threads)
    assert q.states == {a: "done", b: "cancelled", c: "done"} and q.started == [a, c]


def test_waiting_download_starts_after_a_failure(qapp) -> None:
    q = SameLinkQueue()
    a, b = q.put(behaviour="fail"), q.put()
    spin(qapp, lambda: len(q.states) == 2 and not q._threads)
    assert q.states == {a: "failed", b: "done"} and not FakeDownloadJob.overlaps


def test_different_folders_or_links_run_in_parallel(qapp) -> None:
    q = SameLinkQueue(max_parallel=4)
    ids = [q.put(), q.put(folder="C:/other"), q.put("https://a.b/v?id=1&x=2"), q.put("https://A.b/V?id=1")]
    assert q.started == ids
    spin(qapp, lambda: len(q.states) == 4 and not q._threads)


@pytest.mark.parametrize("bad", ["https://[abc/x#t", "https://[abc/x", "https://a.b/\0"])
@pytest.mark.parametrize("running", [False, True])
def test_a_bad_link_does_not_stop_the_queue(qapp, bad: str, running: bool) -> None:
    q = SameLinkQueue(max_parallel=1)
    ids = [q.put("https://a.b/first")] if running else []
    ids += [q.put(bad, behaviour="fail"), q.put(), q.put()]
    spin(qapp, lambda: len(q.states) == len(ids) and not q._threads)
    assert [q.states[i] for i in ids] == ["done"] * running + ["failed", "done", "done"] and not q.is_busy()


def test_a_failing_key_does_not_stop_the_queue(qapp, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(self, options):
        raise ValueError("no key")

    monkeypatch.setattr(dl.DownloadQueue, "_exclusive_key", broken)
    q = SameLinkQueue(max_parallel=1)
    ids = [q.put(f"https://a.b/{n}") for n in range(3)]
    spin(qapp, lambda: len(q.states) == 3 and not q._threads)
    assert [q.states[i] for i in ids] == ["done"] * 3


def test_retry_waits_for_the_removed_job_to_clean_up(qapp) -> None:
    q = SameLinkQueue()
    a = q.put(behaviour="fail")
    spin(qapp, lambda: a in q.states)
    b = q.retry(a)
    q.remove(a)
    c = q.put()
    assert q._threads and q.started == [a]  # its thread is still busy for a moment
    spin(qapp, lambda: len(q.states) == 3 and not q._threads)
    assert q.started == [a, b, c] and not FakeDownloadJob.overlaps and not q._held


def test_shutdown_while_a_download_waits(qapp) -> None:
    q = SameLinkQueue()
    a, b = q.put(behaviour="slow"), q.put()
    spin(qapp, lambda: FakeDownloadJob.active != [])
    start = time.monotonic()
    q.shutdown(5000)
    assert time.monotonic() - start < 3 and not dl._ORPHANS
    spin(qapp, lambda: not q._threads)
    assert q.states == {a: "cancelled", b: "cancelled"} and q.started == [a]


# ---- cancel cleanup ----------------------------------------------------------------------------


# ---- process tree kill (real processes) -----------------------------------------------------------


def _alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process tree semantics")
def test_process_tree_kill_takes_grandchildren(tmp_path: Path) -> None:
    pidfile = tmp_path / "grandchild.pid"
    code = (
        "import subprocess,sys,time;"
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']);"
        f"open(r'{pidfile}','w').write(str(p.pid));"
        "time.sleep(60)"
    )
    pt = dl.ProcessTree([sys.executable, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.monotonic() + 15
    while not (pidfile.exists() and pidfile.read_text().strip()):
        assert time.monotonic() < end, "grandchild did not start"
        time.sleep(0.05)
    gpid = int(pidfile.read_text())
    assert _alive(gpid)
    pt.kill()
    pt.wait(10)
    pt.close()
    end = time.monotonic() + 5
    while _alive(gpid) and time.monotonic() < end:
        time.sleep(0.1)
    assert not _alive(gpid), "grandchild survived kill()"
    assert not _alive(pt.pid)


def test_run_engine_timeout_kills(tmp_path: Path) -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        dl.run_engine([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)


def test_job_cancel_is_thread_safe_before_start() -> None:
    job = dl.DownloadJob("j", dl.DownloadOptions(url="https://a.b/c"))
    got = []
    job.cancelled.connect(lambda: got.append(1))
    threading.Thread(target=job.cancel).start()
    time.sleep(0.05)
    job.run()
    assert got == [1] and job.state == "cancelled"


def test_invalid_url_fails_fast() -> None:
    job = dl.DownloadJob("j", dl.DownloadOptions(url="not a url"))
    got = []
    job.failed.connect(lambda k, r: got.append(k))
    job.run()
    assert got == [errors.INVALID_URL] and job.error_params == {"url": "not a url"}


# =============================================================================
# Review round 1 regressions
# =============================================================================

ZOO = "Me at the zoo [jNQXAC9IVRw]"


def _cancelled_job(folder: Path, mode: str = "audio", playlist: bool = False) -> dl.DownloadJob:
    job = dl.DownloadJob("a", dl.DownloadOptions(url="https://y/x", mode=mode, output_dir=folder, playlist=playlist))
    job._started_at = time.time() - 30
    return job


def test_r1_cancel_keeps_other_jobs_file_same_url(tmp_path: Path) -> None:
    """#1: mp4 job finished, mp3 job of the same URL cancelled -> the mp4 must survive."""
    mp4 = tmp_path / f"{ZOO}.mp4"
    mp4.write_bytes(b"video job result")
    old_sub = tmp_path / f"{ZOO}.en.vtt"
    old_sub.write_bytes(b"x")
    os.utime(old_sub, (time.time() - 3600, time.time() - 3600))
    part = tmp_path / f"{ZOO}.webm.part"
    part.write_bytes(b"x")
    job = _cancelled_job(tmp_path)
    for line in (f"[download] Destination: {tmp_path / (ZOO + '.webm')}",):
        job._handle_line(line, dl._ProgressTracker())
    job._cleanup_after_cancel()
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([mp4.name, old_sub.name])


def test_r1_cancel_playlist_keeps_finished_items(tmp_path: Path) -> None:
    """#1: cancelling item 3 of a playlist keeps items 1-2 (reported via MATFILE)."""
    job = _cancelled_job(tmp_path, mode="video", playlist=True)
    tr = dl._ProgressTracker()
    for i in (1, 2):
        (tmp_path / f"Item {i} [id{i}].mp4").write_bytes(b"done")
        for line in (
            f"[download] Downloading item {i} of 3",
            f"[download] Destination: {tmp_path / f'Item {i} [id{i}].f137.mp4'}",
            f"[download] Destination: {tmp_path / f'Item {i} [id{i}].f140.m4a'}",
            f'[Merger] Merging formats into "{tmp_path / f"Item {i} [id{i}].mp4"}"',
            f"MATFILE|{tmp_path / f'Item {i} [id{i}].mp4'}",
        ):
            job._handle_line(line, tr)
    partial = [tmp_path / "Item 3 [id3].f137.mp4.part", tmp_path / "Item 3 [id3].f137.mp4.ytdl"]
    for p in partial:
        p.write_bytes(b"x")
    job._handle_line("[download] Downloading item 3 of 3", tr)
    job._handle_line(f"[download] Destination: {tmp_path / 'Item 3 [id3].f137.mp4'}", tr)
    job._cleanup_after_cancel()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Item 1 [id1].mp4", "Item 2 [id2].mp4"]


def test_r1_cancel_removes_all_temp_variants_of_exact_names(tmp_path: Path) -> None:
    job = _cancelled_job(tmp_path, mode="video")
    names = [f"{ZOO}.f396.mp4.part", f"{ZOO}.f396.mp4.part-Frag3", f"{ZOO}.f396.mp4.part-Frag3.part",
             f"{ZOO}.f396.mp4.ytdl", f"{ZOO}.f251.webm", f"{ZOO}.webp", f"{ZOO}.temp.mp4"]
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    keep = [f"{ZOO}.f396.mp4.bak", f"{ZOO} (live).mp4", "Song.ft-remix.mp3"]
    for n in keep:
        (tmp_path / n).write_bytes(b"x")
    tr = dl._ProgressTracker()
    for line in (
        f"[info] Writing video thumbnail 41 to: {tmp_path / (ZOO + '.webp')}",
        f"[download] Destination: {tmp_path / (ZOO + '.f396.mp4')}",
        f"[download] Destination: {tmp_path / (ZOO + '.f251.webm')}",
        f'[Merger] Merging formats into "{tmp_path / (ZOO + ".mp4")}"',
    ):
        job._handle_line(line, tr)
    job._cleanup_after_cancel()
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(keep)


@pytest.mark.parametrize(
    ("name", "target", "kind"),
    [
        ("a.mp4", "a.mp4", "exact"),
        ("a.mp4.part", "a.mp4", "temp"),
        ("a.mp4.part-Frag12", "a.mp4", "temp"),
        ("a.mp4.part-Frag12.part", "a.mp4", "temp"),
        ("a.mp4.ytdl", "a.mp4", "temp"),
        ("a.temp.mp4", "a.mp4", "temp"),
        ("a.mp4.partial-notes.txt", "a.mp4", None),
        ("a.mp3", "a.mp4", None),
        ("a (1).mp4", "a.mp4", None),
    ],
)
def test_r1_junk_kind(name: str, target: str, kind: str | None) -> None:
    assert dl.junk_kind(name, target) == kind


@pytest.mark.parametrize(
    ("name", "base"),
    [("Song.ft-remix.mp3", "Song.ft-remix"), ("Live 2024.f1.mp4", "Live 2024"), ("X.fhls-1080p.mp4", "X")],
)
def test_r1_file_base_keeps_non_format_suffixes(name: str, base: str) -> None:
    assert dl.file_base(name) == base


def test_r1_progress_skips_subtitles_and_never_goes_back() -> None:
    """#5: subtitle download (own MAT lines 0..100 %) must not move the bar."""
    tr = dl._ProgressTracker()
    seq: list[float] = []
    lines = [
        "[info] abc: Downloading subtitles: en",
        "[info] abc: Downloading 1 format(s): 18",
        "[info] Writing video subtitles to: C:\\o\\x.en.vtt",
        "[download] Destination: C:\\o\\x.en.vtt",
        "MAT|50|100|NA|NA|downloading",
        "MAT|100|100|NA|NA|finished",
        "[download] Destination: C:\\o\\x.mp4",
        "MAT|30|100|NA|NA|downloading",
        "MAT|60|100|NA|NA|downloading",
        "MAT|40|100|NA|NA|downloading",  # e.g. size estimate grew
        "MAT|100|100|NA|NA|finished",
    ]
    for line in lines:
        p = dl.parse_progress_line(line)
        if p:
            seq.append(tr.overall(p.pct))
        else:
            tr.on_line(line)
    assert seq == [0.0, 0.0, 30.0, 60.0, 60.0, 100.0]


def test_r1_progress_fragment_fallback() -> None:
    p = dl.parse_progress_line("MAT|123456|NA|1000|NA|downloading|25|100")
    assert p is not None and p.total is None and p.pct == 24.0  # fragment 25 in progress = 24 done
    assert (p.fragment_index, p.fragment_count) == (25, 100)
    assert "%(progress.fragment_index)s|%(progress.fragment_count)s" in dl.PROGRESS_TEMPLATE
    old = dl.parse_progress_line("MAT|1|2|NA|NA|downloading")  # 6-field lines still parse
    assert old is not None and old.pct == 50.0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_r1_kill_is_non_blocking_with_and_without_job_object(monkeypatch: pytest.MonkeyPatch) -> None:
    """#7: cancel() must not block the GUI thread (taskkill only in background)."""
    for disable_job in (False, True):
        if disable_job:
            monkeypatch.setattr(dl._WinJob, "for_process", classmethod(lambda cls, proc, memory=0: None))
        calls: list[float] = []
        real = dl.kill_process_tree

        def slow_taskkill(proc, _real=real):
            calls.append(time.monotonic())
            time.sleep(1.0)
            _real(proc)

        monkeypatch.setattr(dl, "kill_process_tree", slow_taskkill)
        pt = dl.ProcessTree([sys.executable, "-c", "import time; time.sleep(30)"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        t0 = time.monotonic()
        pt.kill()
        assert time.monotonic() - t0 < 0.3, "kill() blocked the caller"
        assert pt.wait(15) is not None
        pt.close()
        assert bool(calls) is disable_job  # taskkill only when no job object


def test_r1_cookies_private_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#10: yt-dlp gets a private copy; the user's file is untouched and the copy is removed."""
    user = tmp_path / "cookies.txt"
    user.write_text("# Netscape HTTP Cookie File\n", "utf-8")
    seen: dict[str, object] = {}

    def fake_run(self, args):
        c = Path(args[args.index("--cookies") + 1])
        seen["path"], seen["exists"] = c, c.exists()
        c.write_text("rewritten by yt-dlp", "utf-8")
        return 0

    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
    monkeypatch.setattr(dl.DownloadJob, "_run_ytdlp", fake_run)
    job = dl.DownloadJob("c", dl.DownloadOptions(url="https://a.b/c", output_dir=tmp_path / "o",
                                                 cookies_file=str(user), ticket="plain"))
    job.run()
    assert seen["exists"] is True and seen["path"] != user
    assert not Path(seen["path"]).exists()  # copy deleted
    assert user.read_text("utf-8") == "# Netscape HTTP Cookie File\n"
    missing = dl.DownloadJob("m", dl.DownloadOptions(url="https://a.b/c", output_dir=tmp_path / "o",
                                                     cookies_file=str(tmp_path / "nope.txt"), ticket="plain"))
    missing.run()
    assert missing.error_key == errors.FILE_NOT_FOUND


def test_r1_probe_uses_cookies_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user = tmp_path / "ck.txt"
    user.write_text("orig", "utf-8")
    seen = {}

    def fake_engine(args, timeout, **kw):
        c = Path(args[args.index("--cookies") + 1])
        seen["path"] = c
        c.write_text("changed", "utf-8")
        return subprocess.CompletedProcess(args, 0, b'{"title": "t", "formats": []}', b"")

    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
    monkeypatch.setattr(dl, "run_engine", fake_engine)
    assert dl.probe("https://a.b/c", cookies_file=str(user)).title == "t"
    assert seen["path"] != user and not seen["path"].exists() and user.read_text("utf-8") == "orig"


class StubbornJob(dl.JobBase):
    """Ignores cancel for ~1 s (simulates an engine that is slow to die)."""

    def _execute(self) -> None:
        time.sleep(1.0)
        self._finish_cancelled() if self._cancel.is_set() else self._finish_done("x")


class StubbornQueue(dl.JobQueueBase):
    def _create_job(self, job_id, options, **kw):
        return StubbornJob(job_id, options)


def test_r1_shutdown_keeps_running_thread_alive(qapp) -> None:
    """#4: shutdown() timing out must not let Python destroy a running QThread."""
    q = StubbornQueue(max_parallel=1)
    q.add({})
    spin(qapp, lambda: q.running_count() == 1)
    time.sleep(0.05)
    q.shutdown(timeout_ms=50)
    assert len(dl._ORPHANS) == 1
    thread = dl._ORPHANS[0][0]
    del q
    spin(qapp, lambda: not dl._ORPHANS, timeout=10)
    assert thread is not None


# =============================================================================
# Round 2: bot check, playlist partial
# =============================================================================


def test_r2_bot_check_is_not_engine_outdated() -> None:
    raw = "ERROR: [youtube] abc: Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies"
    assert dl.classify_error(raw) == errors.BOT_CHECK == "error.bot_check"
    assert errors.BOT_CHECK in errors.ALL_KEYS


def _run_fake_playlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: list[str], rc: int,
                       playlist: bool = True) -> tuple[dl.DownloadJob, list[str], list[str]]:
    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))

    def fake_run(self, args):
        tr = dl._ProgressTracker()
        for line in lines:
            self._emit_log(line)
            self._handle_line(line, tr)
        return rc

    monkeypatch.setattr(dl.DownloadJob, "_run_ytdlp", fake_run)
    job = dl.DownloadJob("p", dl.DownloadOptions(url="https://y/list", output_dir=tmp_path, playlist=playlist,
                                                 ticket="plain"))
    statuses: list[str] = []
    done: list[str] = []
    job.status_changed.connect(statuses.append)
    job.finished.connect(done.append)
    job.run()
    return job, statuses, done


def _item(i: int, n: int, tmp_path: Path) -> list[str]:
    return [f"[download] Downloading item {i} of {n}", f"MATFILE|{tmp_path / f'Item {i}.mp4'}"]


def test_r2_playlist_with_failed_items_is_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [
        *_item(1, 4, tmp_path),
        "[download] Downloading item 2 of 4",
        "ERROR: [youtube] id2: Video unavailable. This video is private",
        "ERROR: [youtube] id2: second line for the same item",
        *_item(3, 4, tmp_path),
        "[download] Downloading item 4 of 4",
        "ERROR: [youtube] id4: Sign in to confirm your age",
    ]
    job, statuses, done = _run_fake_playlist(tmp_path, monkeypatch, lines, rc=1)
    assert job.state == "done" and done == [str(tmp_path / "Item 3.mp4")]
    assert statuses[-1] == "download.status.partial"
    assert job.skipped_count == 2
    assert job.error_params == {"done": 2, "count": 2, "total": 4}


def test_r2_playlist_without_errors_is_done(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [*_item(1, 2, tmp_path), *_item(2, 2, tmp_path)]
    job, statuses, _ = _run_fake_playlist(tmp_path, monkeypatch, lines, rc=0)
    assert statuses[-1] == "download.status.done" and job.skipped_count == 0 and job.error_params == {}


def test_r2_single_video_error_still_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job, statuses, done = _run_fake_playlist(
        tmp_path, monkeypatch, ["ERROR: [youtube] x: Private video. Sign in if you've been granted access"],
        rc=1, playlist=False)
    assert job.state == "failed" and job.error_key == errors.PRIVATE_VIDEO and not done
    assert "download.status.partial" not in statuses


# =============================================================================
# QA round 1: F1 progress of fragmented (HLS) downloads, F2 login vs engine outdated
# =============================================================================

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeTree:
    def __init__(self, data: bytes) -> None:
        import io

        self.proc = type("P", (), {"stdout": io.BytesIO(data), "returncode": 0})()

    def wait(self, timeout=None) -> int:
        return 0

    def close(self) -> None:
        pass

    def kill(self) -> None:
        pass


def _replay(monkeypatch: pytest.MonkeyPatch, text: str) -> tuple[dl.DownloadJob, list[tuple[float, str, str]]]:
    data = text.encode("utf-8")
    monkeypatch.setattr(dl, "ProcessTree", lambda args, **kw: _FakeTree(data))
    job = dl.DownloadJob("q", dl.DownloadOptions(url="https://y/x", mode="video", quality="1080", output_dir=Path("C:/o")))
    job.PROGRESS_INTERVAL = 0
    seen: list[tuple[float, str, str]] = []
    job.progress.connect(lambda pct, speed, eta: seen.append((pct, speed, eta)))
    assert job._run_ytdlp(["yt-dlp"]) == 0
    return job, seen


def test_qa_f1_hls_progress_real_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real yt-dlp log of dM9oozHmNPc 1080p (HLS video, 42 fragments + webm audio)."""
    text = (FIXTURES / "ytdlp_hls_1080p_progress.log").read_text("utf-8")
    lines = text.splitlines()
    audio_dest = next(i for i, ln in enumerate(lines) if ln.startswith("[download] Destination") and ".f251." in ln)
    video_lines = sum(1 for ln in lines[:audio_dest] if ln.startswith("MAT|"))
    job, seen = _replay(monkeypatch, text)
    pcts = [p for p, _, _ in seen]
    assert pcts == sorted(pcts), "progress went backwards"
    assert pcts[0] < 3 and max(pcts[:20]) < 18, pcts[:20]  # no jump on the first video lines (video = 0..90 %)
    video = pcts[: video_lines - 1]  # the fragment-0 manifest line is skipped
    assert max(video[:-2]) < 90 and video[-1] == 90.0  # video = 0..90 %; "43/42" + "finished" close it
    assert len({round(p, 1) for p in video}) >= 8  # moves fragment by fragment (fixture keeps frags 1-6, 41-43)
    assert pcts[-1] == 100.0
    assert "B/s" in seen[0][1] and not seen[0][1].startswith("573")  # manifest line's speed not shown
    assert job.output_paths and job.output_paths[-1].endswith("[dM9oozHmNPc].mp4")


def test_qa_f1_parse_rules() -> None:
    manifest = dl.parse_progress_line("MAT|712|712|573.8|NA|downloading|0|42")
    assert manifest is not None and manifest.valid is False
    first = dl.parse_progress_line("MAT|712|59808.0|573.8|NA|downloading|1|42")
    assert first is not None and first.valid and first.pct == 0.0  # estimate 59 KB ignored
    wild = dl.parse_progress_line("MAT|1049991|44084670.0|328838|NA|downloading|2|42")
    assert wild is not None and wild.pct == pytest.approx(100 / 42)
    done_frags = dl.parse_progress_line("MAT|82312872|82312872|6467302|0|downloading|43|42")
    assert done_frags is not None and done_frags.pct == 100.0
    bogus = dl.parse_progress_line("MAT|712|712|NA|NA|downloading")  # plain download, estimate <= downloaded
    assert bogus is not None and bogus.valid is False
    plain = dl.parse_progress_line("MAT|1024|4045309|299509|13|downloading|NA|NA")
    assert plain is not None and plain.valid and plain.pct == pytest.approx(1024 * 100 / 4045309)
    fin = dl.parse_progress_line("MAT|4045309|4045309|9014088|NA|finished|NA|NA")
    assert fin is not None and fin.valid and fin.pct == 100.0


def test_qa_f2_facebook_login_real_message() -> None:
    raw = (FIXTURES / "ytdlp_facebook_login.log").read_text("utf-8")
    assert "please report this issue" in raw and "--cookies-from-browser" in raw
    assert dl.classify_error(raw) == errors.LOGIN_REQUIRED


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("ERROR: [x] 1: Something odd happened; please report this issue on https://github.com/yt-dlp/yt-dlp/issues",
         errors.GENERIC),
        ("ERROR: [youtube] a: Unable to extract yt initial data; please report this issue on https://github.com/",
         errors.ENGINE_OUTDATED),
        ("ERROR: [instagram] a: Requested content is not available, rate-limit reached or login required. "
         "Use --cookies", errors.LOGIN_REQUIRED),
        ("ERROR: [youtube] a: Private video. Sign in if you've been granted access to this video. "
         "Use --cookies-from-browser", errors.PRIVATE_VIDEO),
        ("ERROR: [youtube] a: Sign in to confirm your age. This video may be inappropriate for some users. "
         "Use --cookies", errors.AGE_RESTRICTED),
        ("ERROR: [youtube] a: Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies",
         errors.BOT_CHECK),
        ("ERROR: [youtube] a: Video unavailable. This video is not available; please report this issue",
         errors.VIDEO_UNAVAILABLE),
        ("ERROR: [youtube] a: The uploader has not made this video available in your country; please report",
         errors.GEO_BLOCKED),
    ],
)
def test_qa_f2_specific_causes_beat_engine_outdated(line: str, key: str) -> None:
    assert dl.classify_error(line) == key


def test_r2_progress_weights_video_part() -> None:
    """QA round 2 n1: video 0..90 %, audio 90..100 % (was 50/50, the bar sat at 50 % for most of the time)."""
    tr = dl._ProgressTracker()
    tr.on_line("[info] abc: Downloading 1 format(s): 248+251")
    tr.on_line("[download] Destination: C:/o/x.f248.webm")
    assert tr.overall(50) == pytest.approx(45.0)
    assert tr.overall(100) == pytest.approx(90.0)
    tr.on_line("[download] Destination: C:/o/x.f251.webm")
    assert tr.overall(50) == pytest.approx(95.0)
    assert tr.overall(100) == pytest.approx(100.0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job object")
def test_process_tree_starts_in_job_and_runs() -> None:
    """Started suspended, put in the job, then resumed: it must run normally and already be in the job."""
    import ctypes

    pt = dl.ProcessTree([sys.executable, "-c", "print('ok')"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        in_job = ctypes.c_int(0)
        assert ctypes.windll.kernel32.IsProcessInJob(ctypes.c_void_p(int(pt.proc._handle)),
                                                     ctypes.c_void_p(pt._job.handle), ctypes.byref(in_job))
        assert in_job.value == 1
        out, _ = pt.proc.communicate(timeout=20)
        assert out.decode().strip() == "ok" and pt.proc.returncode == 0
    finally:
        pt.close()


def test_process_tree_private_temp_removed_after_kill() -> None:
    """Smoke test n6: a killed yt-dlp.exe (PyInstaller onefile) left ~30 MB %TEMP%/_MEI* per Cancel."""
    code = (
        "import os,time,pathlib;"
        "d=pathlib.Path(os.environ['TEMP'])/'_MEIfake';d.mkdir();(d/'x.bin').write_bytes(b'0'*1024);"
        "print(os.environ['TEMP'],flush=True);time.sleep(60)"
    )
    pt = dl.ProcessTree([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    tmp = Path(pt.proc.stdout.readline().decode().strip())
    assert tmp.parent == dl.paths.temp_dir() and tmp.name.startswith(dl.PROC_TMP_PREFIX)
    assert (tmp / "_MEIfake" / "x.bin").is_file()
    pt.kill()
    pt.wait(10)
    pt.close()
    assert not tmp.exists()


def test_cleanup_stale_tmp_keeps_recent_folders() -> None:
    old = dl.paths.temp_dir() / f"{dl.PROC_TMP_PREFIX}old"
    new = dl.paths.temp_dir() / f"{dl.PROC_TMP_PREFIX}new"
    for d in (old, new):
        (d / "_MEI1").mkdir(parents=True)
    past = time.time() - 13 * 3600
    os.utime(old, (past, past))
    covers = [dl.paths.temp_dir() / f"{dl.COVER_TMP_PREFIX}{n}" for n in ("old", "new")]  # core.h264
    other = dl.paths.temp_dir() / "other.bin"
    for f in (*covers, other):
        f.write_bytes(b"x")
    for f in (covers[0], other):
        os.utime(f, (past, past))
    assert dl.cleanup_stale_tmp() == 2
    assert not old.exists() and new.exists()
    assert [f.exists() for f in (*covers, other)] == [False, True, True]


# =============================================================================
# 1.0.2: bundled yt-dlp plugins (Threads), "sign in" errors name the platform
# =============================================================================

PLUGINS = Path(r"C:\app\_internal\resources\ytdlp_plugins")


def test_plugin_dir_flag_in_download_args() -> None:
    opts = dl.DownloadOptions(url="https://www.threads.com/@u/post/abc", output_dir=Path(r"C:\out"))
    a = dl.build_ytdlp_args(opts, ytdlp=EXE, ffmpeg_dir=FFDIR, deno=DENO, plugin_dir=PLUGINS)
    assert value_after(a, "--plugin-dirs") == str(PLUGINS)
    assert a.index("--plugin-dirs") < a.index("--") and a[-1] == "https://www.threads.com/@u/post/abc"
    assert "--plugin-dirs" not in dl.build_ytdlp_args(opts, ytdlp=EXE, ffmpeg_dir=FFDIR, deno=DENO)
    assert "--plugin-dirs" not in dl.build_ytdlp_args(opts, ytdlp=EXE, ffmpeg_dir=FFDIR, deno=DENO, plugin_dir=None)


def test_plugin_dir_flag_in_probe_args() -> None:
    a = dl.build_probe_args("https://x.y/z", False, ytdlp=EXE, deno=DENO, plugin_dir=PLUGINS)
    assert value_after(a, "--plugin-dirs") == str(PLUGINS) and a[-2:] == ["--", "https://x.y/z"]
    assert "--plugin-dirs" not in dl.build_probe_args("https://x.y/z", False, ytdlp=EXE, deno=DENO)


def test_ytdlp_plugin_dir_from_resources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = dl.ytdlp_plugin_dir()
    assert d is not None and d == dl.paths.resource("ytdlp_plugins") and d.is_dir()
    assert list(d.glob("*/yt_dlp_plugins/extractor/*.py")), "no plugin in the bundled folder"
    # frozen layout: <_MEIPASS>/resources/ytdlp_plugins; missing folder -> no flag at all
    monkeypatch.setattr(dl.paths, "resource_root", lambda: tmp_path / "resources")
    assert dl.ytdlp_plugin_dir() is None
    (tmp_path / "resources" / "ytdlp_plugins").mkdir(parents=True)
    assert dl.ytdlp_plugin_dir() == tmp_path / "resources" / "ytdlp_plugins"


def _fake_engine(seen: dict, rc: int, out: bytes = b"", err: bytes = b""):
    def run(args, timeout, **kw):
        seen["args"] = args
        return subprocess.CompletedProcess(args, rc, out, err)
    return run


def test_probe_passes_plugin_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
    monkeypatch.setattr(dl, "run_engine", _fake_engine(seen, 0, b'{"title": "t", "formats": []}'))
    dl.probe("https://www.threads.com/@u/post/abc")
    assert value_after(seen["args"], "--plugin-dirs") == str(dl.ytdlp_plugin_dir())


LOGIN_LINE = ("ERROR: [Instagram] Cx: Requested content is not available, rate-limit reached or login required. "
              "Use --cookies, --cookies-from-browser, --username and --password, --netrc-cmd, or --netrc")


@pytest.mark.parametrize(
    ("url", "key", "params"),
    [
        ("https://www.instagram.com/reel/Cx/", errors.LOGIN_REQUIRED_PLATFORM, {"platform": "Instagram"}),
        ("https://m.facebook.com/watch/?v=1", errors.LOGIN_REQUIRED_PLATFORM, {"platform": "Facebook"}),
        ("https://x.com/u/status/1", errors.LOGIN_REQUIRED_PLATFORM, {"platform": "X (Twitter)"}),
        ("https://unknown.example/v/1", errors.LOGIN_REQUIRED, {}),
    ],
)
def test_probe_login_error_names_platform(monkeypatch: pytest.MonkeyPatch, url: str, key: str, params: dict) -> None:
    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
    monkeypatch.setattr(dl, "run_engine", _fake_engine({}, 1, err=LOGIN_LINE.encode()))
    with pytest.raises(dl.DownloadError) as ei:
        dl.probe(url)
    assert ei.value.key == key and ei.value.params == params and "login required" in ei.value.raw_log


def test_probe_other_errors_have_no_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
    monkeypatch.setattr(dl, "run_engine", _fake_engine(
        {}, 1, err=b"ERROR: [mat:threads] abc: This Threads post has no video"))
    with pytest.raises(dl.DownloadError) as ei:
        dl.probe("https://www.threads.com/@u/post/abc")
    assert ei.value.key == errors.NO_VIDEO and ei.value.params == {}


def _run_failing_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, lines: list[str]) -> tuple:
    seen: dict = {}
    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))

    def fake_run(self, args):
        seen["args"] = args
        for line in lines:
            self._emit_log(line)
        return 1

    monkeypatch.setattr(dl.DownloadJob, "_run_ytdlp", fake_run)
    job = dl.DownloadJob("j", dl.DownloadOptions(url=url, output_dir=tmp_path, ticket="plain"))
    failed: list[tuple[str, str]] = []
    job.failed.connect(lambda k, r: failed.append((k, r)))
    job.run()
    return job, seen, failed


def test_download_job_passes_plugin_dir_and_names_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job, seen, failed = _run_failing_job(tmp_path, monkeypatch, "https://www.threads.com/@u/post/abc",
                                         ["ERROR: [mat:threads] abc: Threads asks to sign in to see this post. "
                                          "Use --cookies-from-browser or --cookies for the authentication."])
    assert value_after(seen["args"], "--plugin-dirs") == str(dl.ytdlp_plugin_dir())
    assert job.state == "failed" and failed[0][0] == errors.LOGIN_REQUIRED_PLATFORM
    assert job.error_key == errors.LOGIN_REQUIRED_PLATFORM and job.error_params == {"platform": "Threads"}
    from mat.core import i18n

    t = i18n.Translator()
    t.load("en")
    text = t.tr(job.error_key, **job.error_params)
    assert "Threads" in text and "{platform}" not in text


def test_download_job_login_unknown_site_keeps_old_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job, _seen, _failed = _run_failing_job(tmp_path, monkeypatch, "https://unknown.example/v/1", [LOGIN_LINE])
    assert job.error_key == errors.LOGIN_REQUIRED and job.error_params == {}


def test_download_job_engine_missing_still_names_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job, _seen, _failed = _run_failing_job(tmp_path, monkeypatch, "https://www.youtube.com/watch?v=1",
                                           ["ERROR: Postprocessing: ffprobe and ffmpeg not found"])
    assert job.error_key == errors.ENGINE_MISSING and job.error_params == {"name": "ffmpeg"}


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("ERROR: [mat:threads] abc: This Threads post has no video", errors.NO_VIDEO),
        ("ERROR: [Instagram] abc: There is no video in this post", errors.NO_VIDEO),
        ("ERROR: [mat:threads] abc: This Threads post does not exist or is not public (it may have been deleted)",
         errors.VIDEO_UNAVAILABLE),
    ],
)
def test_threads_plugin_messages_classify(line: str, key: str) -> None:
    assert dl.classify_error(line) == key


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_platform_login_text_in_both_languages(lang: str) -> None:
    from mat.core import i18n

    t = i18n.Translator()
    t.load(lang)
    text = t.tr(errors.LOGIN_REQUIRED_PLATFORM, platform="Instagram")
    assert text.count("Instagram") == 2 and "{" not in text
    assert t.tr(errors.LOGIN_REQUIRED) != text
    assert t.tr(errors.NO_VIDEO) != errors.NO_VIDEO


# ---- 1.0.2: T0 platform matrix (real yt-dlp 2026.12.06 output, tests/fixtures/ytdlp_*.log) ----------------


@pytest.mark.parametrize(
    ("fixture", "url", "key", "params"),
    [
        ("ytdlp_bilibili_403.log", "https://www.bilibili.com/video/BV13x41117TL", errors.HTTP_FORBIDDEN, {}),
        ("ytdlp_tiktok_403.log", "https://www.tiktok.com/@scout2015/video/6718335390845095173",
         errors.HTTP_FORBIDDEN, {}),
        ("ytdlp_format_unavailable.log", "https://www.facebook.com/facebook/videos/10153231379946729/",
         errors.FORMAT_UNAVAILABLE, {}),
        ("ytdlp_douyin_fresh_cookies.log", "https://www.douyin.com/video/6961737553342991651",
         errors.LOGIN_REQUIRED_PLATFORM, {"platform": "Douyin"}),
        ("ytdlp_vimeo_drm.log", "https://player.vimeo.com/video/76979871", errors.DRM_PROTECTED, {}),
        ("ytdlp_vimeo_login.log", "https://vimeo.com/76979871", errors.LOGIN_REQUIRED_PLATFORM, {"platform": "Vimeo"}),
        ("ytdlp_x_no_video.log", "https://x.com/u/status/1087791357756956680", errors.NO_VIDEO, {}),
        ("ytdlp_zingmp3_vip.log", "https://zingmp3.vn/bai-hat/Xa-Mai-Xa-Bao-Thy/ZWZB9WAB.html",
         errors.PREMIUM_REQUIRED, {}),
        # unchanged: Facebook "No video found ... --cookies" stays a login problem, not "no video"
        ("ytdlp_facebook_login.log", "https://www.facebook.com/reel/999999999999999",
         errors.LOGIN_REQUIRED_PLATFORM, {"platform": "Facebook"}),
    ],
)
def test_t0_platform_errors_classify(fixture: str, url: str, key: str, params: dict) -> None:
    raw = (FIX / fixture).read_text("utf-8")
    assert errors.classify_ytdlp_failure(raw, url) == (key, params)


@pytest.mark.parametrize(
    "line",
    [
        "ERROR: unable to download video data: HTTP Error 403: Forbidden",
        "ERROR: [facebook] 1: Requested format is not available. Use --list-formats for a list of available formats",
    ],
)
def test_403_and_missing_format_are_not_engine_outdated(line: str) -> None:
    assert dl.classify_error(line) != errors.ENGINE_OUTDATED


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("ERROR: [youtube] a: This video is only available to Music Premium members", errors.PREMIUM_REQUIRED),
        ("ERROR: [x] a: This video is for premium members only", errors.PREMIUM_REQUIRED),
        ("ERROR: [youtube] a: Join this channel to get access to members-only content", errors.LOGIN_REQUIRED),
        ("ERROR: [x] a: This video requires a paid subscription", errors.PREMIUM_REQUIRED),
        ("ERROR: [x] a: This video is DRM-protected", errors.DRM_PROTECTED),
        ("ERROR: [youtube] a: Unable to extract nsig function", errors.ENGINE_OUTDATED),  # still outdated
    ],
)
def test_new_rules_edges(line: str, key: str) -> None:
    assert dl.classify_error(line) == key


@pytest.mark.parametrize("key", [errors.PREMIUM_REQUIRED, errors.DRM_PROTECTED, errors.HTTP_FORBIDDEN,
                                 errors.FORMAT_UNAVAILABLE, errors.NO_VIDEO, errors.LOGIN_REQUIRED_PLATFORM])
def test_new_keys_in_both_catalogs(key: str) -> None:
    for lang in ("en", "vi"):
        data = json.loads((dl.paths.resource(f"i18n/{lang}.json")).read_text("utf-8"))
        assert data.get(key), f"{key} missing in {lang}.json"
    assert key in errors.ALL_KEYS


# ---- 1.0.2 review: quality is a sort preference; YouTube "no format" after a failed JS challenge ----------


@pytest.mark.parametrize(
    ("fixture", "url", "key"),
    [
        # n challenge failed -> only images -> "Requested format is not available": update yt-dlp, not "choose Best"
        ("ytdlp_youtube_challenge_format.log", "https://www.youtube.com/watch?v=jNQXAC9IVRw", errors.ENGINE_OUTDATED),
        ("ytdlp_youtube_signature_403.log", "https://www.youtube.com/watch?v=jNQXAC9IVRw", errors.ENGINE_OUTDATED),
        # without such warnings the neutral keys stay
        ("ytdlp_format_unavailable.log", "https://www.facebook.com/facebook/videos/10153231379946729/",
         errors.FORMAT_UNAVAILABLE),
        ("ytdlp_bilibili_403.log", "https://www.bilibili.com/video/BV13x41117TL", errors.HTTP_FORBIDDEN),
        ("ytdlp_douyin_fresh_cookies.log", "https://www.douyin.com/video/6961737553342991651",
         errors.LOGIN_REQUIRED_PLATFORM),  # its 403 WARNING does not matter
    ],
)
def test_outdated_engine_hints_override_format_and_403(fixture: str, url: str, key: str) -> None:
    assert errors.classify_ytdlp_failure((FIX / fixture).read_text("utf-8"), url)[0] == key


def test_site_changed_is_not_engine_outdated() -> None:
    line = ("ERROR: [mat:threads] abc: Unable to extract Threads post data (page format changed) "
            "(caused by TypeError(\"'int' object is not iterable\"))")
    assert dl.classify_error(line) == errors.SITE_CHANGED


def test_quality_sort_never_filters() -> None:
    for q in dl.QUALITIES:
        a = dl.format_selector("video", q, "mp4")  # type: ignore[arg-type]
        assert value_after(a, "-f") == "bv*+ba/b"  # same selector for every quality
        assert ("-S" in a) == (q != "best")


def test_no_plugin_flag_when_folder_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    monkeypatch.setattr(dl.paths, "resource_root", lambda: tmp_path / "no-resources")
    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
    monkeypatch.setattr(dl, "run_engine", _fake_engine(seen, 0, b'{"title": "t", "formats": []}'))
    assert dl.ytdlp_plugin_dir() is None
    dl.probe("https://www.threads.com/@u/post/abc")
    assert "--plugin-dirs" not in seen["args"]
    job, seen2, _failed = _run_failing_job(tmp_path, monkeypatch, "https://www.threads.com/@u/post/abc", ["ERROR: x"])
    assert "--plugin-dirs" not in seen2["args"]


def test_parse_media_info_heights_are_the_short_side() -> None:
    """QA n9: the Quality box means the short side (720 on a portrait post gives 720x1280)."""
    data = {"formats": [
        {"format_id": "dash-1", "width": 1080, "height": 1920, "vcodec": "vp9"},
        {"format_id": "101", "width": 720, "height": 1280},  # vcodec unknown (None): still a video
        {"format_id": "h-only", "height": 480, "vcodec": "avc1"},  # no width: its height
        {"format_id": "a", "vcodec": "none", "acodec": "mp4a"},
        {"format_id": "sb", "width": 160, "height": 90, "vcodec": "none"},  # storyboard
    ]}
    mi = dl.parse_media_info(data)
    assert mi.available_heights == (1080, 720, 480)
    assert dl.short_side(1920, 1080) == 1080 and dl.short_side(None, 720) == 720 and dl.short_side(640, None) is None


# ---- a title with a line break can imitate any line of yt-dlp -----------------------------------

_NAMES_A_FILE = {
    "file": "MATFILE|{}",
    "destination": "[download] Destination: {}",
    "merger": '[Merger] Merging formats into "{}"',
    "thumbnail": "[info] Writing video thumbnail 0 to: {}",
    "subtitles": "[info] Writing video subtitles to: {}",
}


def _named_files(job: dl.DownloadJob) -> tuple:
    return job.output_paths, job._seen_paths, job._written, job._thumbs, job._item_thumb, job._item_subs


@pytest.mark.parametrize("kind", _NAMES_A_FILE)
def test_paths_outside_the_folder_are_ignored(tmp_path: Path, kind: str) -> None:
    folder = tmp_path / "out"
    job = dl.DownloadJob("j", dl.DownloadOptions(url="https://y/x", output_dir=folder, prefer_h264=True))
    tracker = dl._ProgressTracker()
    for bad in (tmp_path / "a.mp4", folder / ".." / "a.mp4", tmp_path / "out2" / "a.mp4", folder, r"..\a.mp4",
                r"\a.mp4", r"Q:\a.mp4", r"\\server\share\a.mp4", rf"\\?\{tmp_path}\a.mp4", rf"\\?\{folder}\..\a.mp4"):
        job._handle_line(_NAMES_A_FILE[kind].format(bad), tracker)
        assert _named_files(job) == ([], [], set(), [], None, []), bad
    good = str(folder / "a.en.vtt")
    job._handle_line(_NAMES_A_FILE[kind].format(good), tracker)
    assert job.output_paths == [good] if kind == "file" else job._seen_paths == [good]


def test_a_finished_file_without_a_folder_is_ignored(tmp_path: Path) -> None:
    """yt-dlp prints whole paths. "a.mp4" alone would be looked for in the folder the app was started from."""
    job = dl.DownloadJob("j", dl.DownloadOptions(url="https://y/x", output_dir=tmp_path))
    job._handle_line("MATFILE|a.mp4", dl._ProgressTracker())
    assert job.output_paths == []


def test_subtitles_named_out_of_the_folder_are_ignored(tmp_path: Path) -> None:
    job = dl.DownloadJob("j", dl.DownloadOptions(url="https://y/x", output_dir=tmp_path / "out", prefer_h264=True))
    video = tmp_path / "out" / "a.mp4"
    for line in (r"[info] Video subtitle \..\..\secret.vtt is already present",
                 "[info] Video subtitle vi.vtt is already present", f"MATFILE|{video}"):
        job._handle_line(line, dl._ProgressTracker())
    assert job._subs == {dl._path_key(video): [tmp_path / "out" / "a.vi.vtt"]}


@pytest.mark.parametrize(("folder", "printed"), [
    (r"C:\Videos", r"c:\videos\A.mp4"),
    ("C:/Videos/", r"C:\Videos\A.mp4"),
    (r"C:\Videos\x\..", r"C:\Videos\A.mp4"),
    ("D:\\", r"D:\A.mp4"),
    (r"C:\DUNGUY~1\Videos", r"C:\DUNGUY~1\Videos\sub\A.mp4"),
    (r"\\?\C:\Videos", r"\\?\C:\Videos\A.mp4"),
    (r"C:\Videos", r"\\?\C:\Videos\A.mp4"),
    (r"\\nas\film", r"\\nas\film\A.mp4"),
    ("\\\\nas\\film\\", r"\\?\UNC\nas\film\A.mp4"),
    ("Z:\\Tải về", r"z:\tải VỀ\A.mp4"),
])
def test_every_way_to_write_the_folder_is_accepted(folder: str, printed: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def ask(*_: object, **__: object) -> str:
        raise AssertionError("the names decide, the disk or the network is not asked")

    monkeypatch.setattr(os.path, "realpath", ask)
    job = dl.DownloadJob("j", dl.DownloadOptions(url="https://y/x", output_dir=Path(folder)))
    job._handle_line(f"[download] Destination: {printed}", dl._ProgressTracker())
    job._handle_line(f"MATFILE|{printed}", dl._ProgressTracker())
    assert job.output_paths == [printed] and job._written == {dl._path_key(printed)}


@pytest.mark.parametrize(("template", "printed", "accepted"), [
    ("%(uploader)s/%(title)s.%(ext)s", r"C:\Videos\me\A.mp4", True),
    (r"D:\Music\%(title)s.%(ext)s", r"D:\Music\A.mp4", True),
    (r"D:\Music\%(title)s.%(ext)s", r"D:\Other\A.mp4", False),
    ("~/Music/%(title)s.%(ext)s", r"C:\Users\me\Music\A.mp4", True),
    ("%USERPROFILE%/Music/%(title)s.%(ext)s", r"C:\Users\me\Music\A.mp4", True),
    ("../Music/%(title)s.%(ext)s", r"C:\Music\A.mp4", True),
    ("%(title)s.%(ext)s", r"C:\Music\A.mp4", False),
    ("", r"C:\Videos\A.mp4", True),
])
def test_a_template_with_its_own_folder(template: str, printed: str, accepted: bool,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERPROFILE", r"C:\Users\me")
    job = dl.DownloadJob("j", dl.DownloadOptions(url="https://y/x", output_dir=Path(r"C:\Videos"),
                                                 filename_template=template))
    job._handle_line(f"MATFILE|{printed}", dl._ProgressTracker())
    assert job.output_paths == ([printed] if accepted else [])


# ---- files that were in the folder before the job ------------------------------------------------


def _old(path: Path, data: bytes = b"mine", age: float = 3600) -> Path:
    path.write_bytes(data)
    _set_times(path, time.time() - age)
    return path


def _set_times(path: Path, when: float) -> None:
    """Also the time of creation, which ``os.utime`` leaves alone."""
    os.utime(path, (when, when))
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        handle = wintypes.HANDLE(k.CreateFileW(str(path), 0x100, 7, None, 3, 0x02000000, None))
        ticks = ctypes.c_ulonglong(int((when + 11644473600) * 10**7))
        try:
            assert k.SetFileTime(handle, ctypes.byref(ticks), None, None)
        finally:
            k.CloseHandle(handle)


def _started(folder: Path, **kw) -> dl.DownloadJob:
    job = dl.DownloadJob("j", dl.DownloadOptions(url="https://y/x", output_dir=folder, prefer_h264=True, **kw))
    job._started_at = time.time() - 60
    return job


@pytest.mark.parametrize("kind", _NAMES_A_FILE)
def test_files_that_were_there_are_not_ours(tmp_path: Path, kind: str) -> None:
    """A line about a file that is older than the job was not caused by the job, or comes from a title."""
    job = _started(tmp_path)
    old = _old(tmp_path / "holiday.vi.mp4")
    job._handle_line(_NAMES_A_FILE[kind].format(old), dl._ProgressTracker())
    assert (job._seen_paths, job._written, job._thumbs, job._item_thumb) == ([], set(), [], None)
    assert job.output_paths == ([str(old)] if kind == "file" else [])  # reported, converted under another name
    assert job._item_subs == (["vi.mp4"] if kind == "subtitles" else [])
    job._cleanup_after_cancel()
    assert old.read_bytes() == b"mine"


def test_files_of_this_job_are_ours(tmp_path: Path) -> None:
    """Not there yet, made since the start (the line was read late), or a resumed download."""
    job = _started(tmp_path)
    _old(tmp_path / "resumed.mp4.part")
    (tmp_path / "late.mp4").write_bytes(b"x")
    names = ["new.mp4", "late.mp4", "resumed.mp4"]
    for name in names:
        job._handle_line(f"[download] Destination: {tmp_path / name}", dl._ProgressTracker())
    (tmp_path / "new.mp4").write_bytes(b"x")
    _set_times(tmp_path / "new.mp4", time.time() - 3600)  # says nothing once the file is known
    job._handle_line(f'[Merger] Merging formats into "{tmp_path / "new.mp4"}"', dl._ProgressTracker())
    assert job._written == {dl._path_key(tmp_path / n) for n in names}


def test_only_the_named_file_is_looked_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The folder may hold thousands of files, or lie on another computer."""
    job = _started(tmp_path)
    seen: list[str] = []
    real = Path.stat
    monkeypatch.setattr(Path, "stat", lambda self, **kw: (seen.append(self.name), real(self, **kw))[1])
    for name in ("iterdir", "glob"):
        monkeypatch.setattr(Path, name, lambda *_: pytest.fail("no search of the folder"))
    monkeypatch.setattr(os, "scandir", lambda *_: pytest.fail("no search of the folder"))
    for i in range(3):
        job._handle_line(f"[download] Destination: {tmp_path / f'{i}.mp4'}", dl._ProgressTracker())
    assert seen == ["0.mp4", "1.mp4", "2.mp4"]


def test_cancel_keeps_an_older_part_that_was_not_resumed(tmp_path: Path) -> None:
    job = _started(tmp_path)
    idle, resumed = _old(tmp_path / "a.mp4.part"), _old(tmp_path / "b.mp4.part")
    for name in ("a.mp4", "b.mp4"):
        job._handle_line(f"[download] Destination: {tmp_path / name}", dl._ProgressTracker())
    with resumed.open("ab") as f:
        f.write(b"more")
    job._cleanup_after_cancel()
    assert idle.exists() and not resumed.exists()


# ---- limits of the engines -----------------------------------------------------------------------

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows job object")
ENGINES = [dl.engines.find(n) for n in ("yt-dlp", "ffmpeg", "deno")]
with_engines = pytest.mark.skipif(sys.platform != "win32" or None in ENGINES, reason="needs Windows and the engines")


def _commit(mb: int) -> list[str]:
    return [sys.executable, "-c", f"b=bytearray({mb}<<20);print('ok')"]


@windows
def test_memory_limit_counts_the_whole_tree() -> None:
    child = f"import subprocess,sys;b=bytearray(150<<20);sys.exit(subprocess.run({_commit(150)!r}).returncode)"
    assert dl.run_engine([sys.executable, "-c", child], 30, memory=400 << 20).returncode == 0
    assert dl.run_engine([sys.executable, "-c", child], 30, memory=250 << 20).returncode != 0


@windows
def test_memory_limit_leaves_room_for_youtube() -> None:
    """yt-dlp and deno take 420 MB together there. Below that some formats are missing and nothing says so, hence twice."""
    assert dl.PROBE_MEMORY <= dl.DOWNLOAD_MEMORY
    assert dl.run_engine(_commit(840), 30, memory=dl.PROBE_MEMORY).stdout.strip() == b"ok"


@with_engines
@pytest.mark.parametrize("what", ["html", "mpd"])
def test_probe_job_memory_limit(what: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A page of 400 MB, and a small DASH list with twenty million segments."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    mpd = ('<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT60S"><Period><AdaptationSet '
           'mimeType="video/mp4"><Representation id="1" bandwidth="1" codecs="avc1.4d401f"><SegmentTemplate timescale="1" '
           'media="$Number$.m4s" startNumber="1"><SegmentTimeline><S t="0" d="1" r="20000000"/></SegmentTimeline>'
           "</SegmentTemplate></Representation></AdaptationSet></Period></MPD>").encode()

    class Page(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/dash+xml" if what == "mpd" else "text/html")
            self.end_headers()
            for _ in range(1 if what == "mpd" else 400):
                try:
                    self.wfile.write(mpd if what == "mpd" else b"<p>hello</p>\n" * 80_000)
                except OSError:
                    return

        def log_message(self, *_: object) -> None:
            pass

    peaks: list[int] = []
    close = dl._WinJob.close

    def measure(job) -> None:
        if job.handle:
            ctypes, k32, info_type = job._load()
            info = info_type()
            k32.QueryInformationJobObject(ctypes.c_void_p(job.handle), 9, ctypes.byref(info), ctypes.sizeof(info), None)
            peaks.append(info.PeakJobMemoryUsed >> 20)
        close(job)

    monkeypatch.setattr(dl._WinJob, "close", measure)
    monkeypatch.setattr(dl, "PROBE_MEMORY", 250 << 20)
    monkeypatch.setattr(dl, "ytdlp_plugin_dir", lambda: None)  # it would refuse the list before
    monkeypatch.setattr(dl.engines, "find", dict(zip(("yt-dlp", "ffmpeg", "deno"), ENGINES)).get)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(dl.MatError) as e:
            dl.probe(f"http://127.0.0.1:{server.server_port}/a.{what}")
    finally:
        server.shutdown()
        server.server_close()
    assert e.value.key in (errors.GENERIC, errors.OUT_OF_MEMORY), e.value.key  # yt-dlp dies without a word, or says MemoryError
    assert len(peaks) == 1 and 200 < peaks[0] < 260, peaks  # one try, stopped at the limit


def test_only_ytdlp_has_a_memory_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []
    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))

    class Tree:
        def __init__(self, args: list[str], *, memory: int = 0, **kw) -> None:
            seen.append(memory)
            raise OSError("stop here")

    monkeypatch.setattr(dl, "ProcessTree", Tree)
    with pytest.raises(dl.MatError):
        dl.probe("https://www.youtube.com/watch?v=1")
    dl.DownloadJob("j", dl.DownloadOptions(url="https://y/x", output_dir=tmp_path, ticket="plain")).run()
    assert seen == [dl.PROBE_MEMORY, dl.DOWNLOAD_MEMORY] == [1 << 30, 2 << 30]


@windows
def test_convert_has_no_memory_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Encoding 4K needs gigabytes, and its files are the user's own."""
    from mat.core import converter

    seen: list[int] = []
    real = dl._WinJob.for_process.__func__
    monkeypatch.setattr(dl._WinJob, "for_process", classmethod(lambda cls, p, memory=0: (seen.append(memory), real(cls, p, memory))[1]))
    monkeypatch.setattr(converter.engines, "find", lambda name: Path(sys.executable))
    with pytest.raises(dl.MatError):
        converter.probe_file(Path(__file__))
    job = dl.JobBase("j", None)
    job._start_process(_commit(1), stdout=subprocess.DEVNULL).wait(20)
    job._end_process()
    assert seen and set(seen) == {0}


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_engine_output_is_limited(stream: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dl, "MAX_ENGINE_OUTPUT", 1 << 20)
    code = f"import sys\nfor _ in range(3000): sys.{stream}.write('x' * 65536)"
    start = time.monotonic()
    with pytest.raises(dl.MatError) as e:
        dl.run_engine([sys.executable, "-c", code + "\nimport time;time.sleep(60)"], 50)
    assert e.value.key == errors.GENERIC and time.monotonic() - start < 20
    fine = dl.run_engine([sys.executable, "-c", f"import sys;sys.{stream}.write('x' * 1000000)"], 50)
    assert len(getattr(fine, stream)) == 1_000_000 and fine.returncode == 0


def _alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, errors="replace").stdout
    return str(pid) in out


_PARENT_AND_CHILD = ("import subprocess,sys,time;c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(90)']);"
                     "open(sys.argv[1],'w').write(str(c.pid));{}time.sleep(90)")


@windows
def test_cancelled_probe_stops_the_whole_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing keeps running and nothing stays behind, also when the names have accents and spaces."""
    monkeypatch.setenv("MAT_DATA_DIR", str(tmp_path / "D\u1eef li\u1ec7u t\u1ea1m c\u1ee7a m\u00e1y"))
    pid, cancel = tmp_path / "pid", threading.Event()
    real = dl.run_engine
    code = _PARENT_AND_CHILD.format("import os;d=os.path.join(os.environ['TEMP'],'_MEI1');os.mkdir(d);open(d+'/x','w').close();")
    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
    monkeypatch.setattr(dl, "run_engine", lambda args, timeout, **kw: real([sys.executable, "-c", code, str(pid)], timeout, **kw))

    def stop() -> None:
        while not pid.exists() or not pid.read_text() or not list(dl.paths.temp_dir().glob("proc-*/_MEI1/x")):
            time.sleep(0.05)
        cancel.set()

    threading.Thread(target=stop, daemon=True).start()
    start = time.monotonic()
    with pytest.raises(dl.MatError) as e:
        dl.probe("https://y/x", cancel=cancel)
    assert e.value.key == errors.CANCELLED and time.monotonic() - start < 30
    assert not _alive(int(pid.read_text())) and list(dl.paths.temp_dir().iterdir()) == []


@windows
@pytest.mark.parametrize("way", ["scan", "download"])
def test_process_that_hangs_after_the_error_is_stopped(way: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dl, "END_AFTER_ERROR", 0.5)
    monkeypatch.setattr(dl, "_engine_paths", lambda: (Path(sys.executable), FFDIR, DENO))
    pid = tmp_path / "pid"
    say = "print('ERROR: [mat:page] x: MATPICK gone: not there',file=sys.stderr,flush=True);"
    args = [sys.executable, "-c", _PARENT_AND_CHILD.format(say), str(pid)]
    start = time.monotonic()
    if way == "scan":
        data, raw = dl._read_json(args, 60, None, dl.new_run_code())
        assert data is None and errors.classify_ytdlp_error(raw) == errors.PICK_GONE
    else:
        job = dl.DownloadJob("j", dl.DownloadOptions(url=PAGE, output_dir=tmp_path, pick=PICK))
        monkeypatch.setattr(dl, "build_ytdlp_args", lambda *_a, **_k: args)
        job.run()
        assert (job.state, job.error_key) == ("failed", errors.PICK_GONE)
    assert time.monotonic() - start < 20 and not _alive(int(pid.read_text()))


@windows
def test_words_of_a_title_do_not_stop_a_plain_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dl, "END_AFTER_ERROR", 0.2)
    monkeypatch.setattr(dl, "_engine_paths", lambda: (Path(sys.executable), FFDIR, DENO))
    film = tmp_path / "a.mp4"
    code = "import time;print('ERROR: [mat:page] x: MATPICK gone: x',flush=True);time.sleep(2);print('MATFILE|'+" + repr(str(film)) + ")"
    monkeypatch.setattr(dl, "build_ytdlp_args", lambda *_a, mark, **_k: [sys.executable, "-c", code.replace("E|", f"E|{mark}|")])
    job = dl.DownloadJob("j", dl.DownloadOptions(url=PAGE, output_dir=tmp_path, ticket="plain"))
    job.run()
    assert (job.state, job.output_paths) == ("done", [str(film)])


# ---- videos of a web page ------------------------------------------------------------------------

PAGE = "https://films.example/watch/7"
PICK = "v1-00000000000a-00000000000b-n-00000000000c-5400000"
UNSUPPORTED = f"ERROR: [generic] Unsupported URL: {PAGE}"
GENERIC = {"id": "7", "title": "Clip", "extractor_key": "Generic", "webpage_url": PAGE, "duration": 15.5,
           "thumbnail": "https://films.example/p.jpg", "formats": [{"url": "https://films.example/a.mp4"}]}
OWN_LINK = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"


def _video(n: int = 0, **kw) -> dict:
    return {"key": PICK[:-7] + str(5400000 + n), "kind": "hls", "title": f"Film {n}", "host": "cdn.example", "file": "f.m3u8",
            "duration": 5400.0, "width": 1920, "height": 1080, **kw}


def _found(*videos: dict, complete: bool = True, blocked: int = 0) -> dict:
    return {"_type": "playlist", "mat_scan": {"complete": complete, "blocked": blocked}, "mat_images": [],
            "entries": [{"mat_pick": v} for v in videos]}


def as_printed(args: list[str], log: str) -> list[str]:
    """The lines of *log* with what this run of yt-dlp adds to them: the mark, and a line in front of every video."""
    mark = next((a.split("|")[1] for a in args if a.startswith("after_video:")), "")
    lines, told = [], False
    for line in log.splitlines():
        if dl._RE_ITEM.match(line):
            told = False
        elif line.startswith("MATINFO|"):
            told = True
        elif not told and any(rx.match(line) for rx in dl._NAMES_FILE):
            lines.append(f"MATINFO|{mark}|NA|NA|NA")
            told = True
        lines.append(line.replace("|", f"|{mark}|", 1) if line.startswith(("MATINFO|", "MATFILE|", "MATEND|")) else line)
    return lines


class Engine:
    """yt-dlp that answers from a list: results and errors of ``-J``, lines of a download."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *answers) -> None:
        self.answers, self.commands, self.kw = list(answers), [], []
        monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
        monkeypatch.setattr(dl, "ProcessTree", self.tree)

    def tree(self, args: list[str], **kw):
        self.commands.append(args)
        self.kw.append(kw)
        answer = self.answers.pop(0)
        engine = self

        class Tree:
            def __init__(self) -> None:
                self.args, self.proc = args, self
                self.returncode = 1 if isinstance(answer, str) and "ERROR:" in answer else 0
                self.stdout = self
                self.lines = as_printed(args, (answer if isinstance(answer, str) else "").replace("<link>", args[-1]))
                self.pid = 0

            def readline(self) -> bytes:
                return (self.lines.pop(0) + "\n").encode() if self.lines else b""

            def communicate(self, timeout: float, **_kw):
                if isinstance(answer, Exception):
                    raise answer
                if isinstance(answer, dict):
                    return json.dumps(answer).encode(), b""
                return b"", answer.replace("<link>", args[-1]).encode()

            def wait(self, *_: object) -> int:
                return self.returncode

            def kill(self) -> None:
                pass

            close = kill

        return Tree()

    def runs(self) -> list[str]:
        return [value_after(a, "--extractor-args").partition("run=")[2][:32] for a in self.commands if "--extractor-args" in a]


def _job(folder: Path, **kw) -> tuple[dl.DownloadJob, list[str], list[str]]:
    job = dl.DownloadJob("j", dl.DownloadOptions(**{"url": PAGE, "output_dir": folder, **kw}))
    statuses: list[str] = []
    done: list[str] = []
    job.status_changed.connect(statuses.append)
    job.finished.connect(done.append)
    job.run()
    return job, statuses, done


def _saved(folder: Path) -> str:
    return f"[download] Destination: {folder / 'a.mp4'}\nMATFILE|{folder / 'a.mp4'}\n"


def test_known_links_are_read_once_with_the_command_of_before(monkeypatch: pytest.MonkeyPatch) -> None:
    for url in ("https://www.youtube.com/watch?v=1", "https://films.example/a.m3u8"):
        e = Engine(monkeypatch, {"title": "t", "extractor_key": "Generic"})
        info = dl.probe(url, status_cb=lambda key: pytest.fail(key))
        assert (info.ticket, info.picks, info.notice) == ("plain", (), "")
        assert e.commands == [[str(EXE), *dl.trust.YTDLP_ARGS, "-J", "--no-warnings", "--no-colors", "--encoding", "utf-8",
                               "--js-runtimes", f"deno:{DENO}", "--plugin-dirs", str(dl.ytdlp_plugin_dir()), "--no-playlist", "--", url]]


def test_probe_lists_the_videos_of_a_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cookies = tmp_path / "c.txt"
    cookies.write_text("x")
    e = Engine(monkeypatch, {**GENERIC, "duration": 15}, _found(_video(0, duration=15, host="films.example", file="a.mp4"), _video(1)))
    seen: list[str] = []
    info = dl.probe(PAGE, cookies_file=str(cookies), status_cb=seen.append)
    assert seen == ["download.status.scanning"]
    assert [(p.title, p.suspected) for p in info.picks] == [("Film 1", False), ("Film 0", True)]
    assert (info.ticket, info.notice, info.thumbnail_url, info.url) == ("", "", None, PAGE)
    first, second = e.commands
    assert value_after(first, "--cookies") == value_after(second, "--cookies") != str(cookies)
    assert "--flat-playlist" in second and second[-2:] == ["--", f"matpick:{e.runs()[0]}:scan:{PAGE}"]


def test_probe_of_an_embedded_video_does_not_ask_again(monkeypatch: pytest.MonkeyPatch) -> None:
    e = Engine(monkeypatch, {"id": "aqz-KE-bpKQ", "title": "T", "extractor_key": "Youtube", "webpage_url": OWN_LINK,
                             "thumbnail": "https://i.ytimg.com/a.jpg"}, _found())
    info = dl.probe(PAGE)
    assert value_after(e.commands[1], "--extractor-args").endswith(";known=Youtube:aqz-KE-bpKQ")
    assert info.ticket.startswith("matpick:own:v1-") and info.ticket.endswith(OWN_LINK)
    assert info.title == "T" and info.thumbnail_url is None and info.notice == ""


def test_probe_that_cannot_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    many = {**GENERIC, "_type": "playlist", "entries": [{"id": str(i)} for i in range(33)]}
    slow = "ERROR: [mat:page] <link>: MATPICK slow: x"
    for first, n in ((GENERIC, 1), (many, 33)):
        for second in (slow, subprocess.TimeoutExpired("yt-dlp", 60)):
            Engine(monkeypatch, first, second)
            info = dl.probe(PAGE)
            assert info.ticket.startswith("matpick:gen:") and info.notice == "download.notice_not_scanned"
            assert info.entries == n and info.thumbnail_url is None  # as many as will be downloaded
    for answers, key in (((UNSUPPORTED, _found()), errors.NO_VIDEO_ON_PAGE), ((UNSUPPORTED, slow), errors.TIMEOUT),
                         ((GENERIC, "ERROR: [mat:page] <link>: MATPICK blocked: 10.0.0.1"), errors.SCAN_UNSAFE),
                         ((GENERIC, dl.MatError(errors.GENERIC, "too much")), errors.GENERIC),
                         (("ERROR: [generic] Got HTTP Error 403 caused by Cloudflare anti-bot challenge",), errors.BOT_CHECK_PAGE)):
        e = Engine(monkeypatch, *answers)
        with pytest.raises(dl.MatError) as ei:
            dl.probe(PAGE)
        assert ei.value.key == key and e.answers == []
        assert not any(run in ei.value.raw_log for run in e.runs())


def test_run_code_is_new_each_time_and_not_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                  caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    e = Engine(monkeypatch, GENERIC, _found(_video()), "[mat:page] Extracting URL: <link>\nERROR: [mat:page] <link>: MATPICK gone: x",
               GENERIC, "[mat:page] Extracting URL: <link>\nERROR: [mat:page] <link>: MATPICK slow: x")
    job, _statuses, _done = _job(tmp_path)
    lines: list[str] = []
    job.log_line.connect(lines.append)
    assert job.error_key == errors.PICK_GONE
    info = dl.probe(PAGE)
    runs = e.runs()
    assert len(set(runs)) == len(runs) == 3 and all(len(r) == 32 and int(r, 16) for r in runs)
    everything = "\n".join([job.raw_log, job.tail_text(), caplog.text, repr(job.options), repr(info)])
    assert "Extracting URL: matpick:*:get:" in everything and "run=*" in everything
    assert not any(r in everything for r in runs)


def test_single_scanned_video_is_downloaded_by_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even when there is nothing to choose: the link itself would give whatever comes first, outside the guard."""
    e = Engine(monkeypatch, UNSUPPORTED, _found(_video()), _saved(tmp_path))
    job, statuses, done = _job(tmp_path, subtitles=True, embed_thumbnail=True, playlist=True)
    assert done == [str(tmp_path / "a.mp4")] and job.options.pick == ""  # a retry looks at the page again
    assert e.commands[2][-1] == f"matpick:{e.runs()[1]}:get:{_video()['key']}:{PAGE}"
    assert not {"--write-subs", "--embed-thumbnail", "--yes-playlist"} & set(e.commands[2])
    # "downloading" follows the search at once: the search may be the longest part
    assert statuses == ["download.status.preparing", "download.status.scanning", "download.status.downloading",
                        "download.status.done"]


def test_pick_command_takes_one_item() -> None:
    run = dl.new_run_code()
    kw = {"ytdlp": EXE, "ffmpeg_dir": FFDIR, "deno": DENO, "run_code": run}
    own = dl.pagepick.own_key("Youtube", OWN_LINK)
    for opts, items, link in (
        ({"pick": PICK}, "1", f"get:{PICK}:{PAGE}"), ({"pick": own, "pick_url": OWN_LINK}, "1", f"own:{own}:{OWN_LINK}"),
        ({"ticket": f"matpick:own:{own}:{OWN_LINK}"}, "1", f"own:{own}:{OWN_LINK}"),
        ({"ticket": f"matpick:ownlist:7:{own}:{OWN_LINK}"}, "1:7", f"own:{own}:{OWN_LINK}"),
        ({"ticket": f"matpick:gen:{'a' * 12}-3-:{PAGE}"}, "1:3", f"gen:{PAGE}")):
        args = dl.build_ytdlp_args(dl.DownloadOptions(url=PAGE, playlist=True, **opts), **kw)
        assert args.count("--playlist-items") == args.count("--extractor-args") == 1
        assert args[-6:-4] == ["--playlist-items", items]
        assert args[-2:] == ["--", f"matpick:{run}:{link}"]
        want = f";want={'a' * 12}-3-" if "gen" in link else ""
        assert value_after(args, "--extractor-args") == f"matpage:run={run}{want}"
        with pytest.raises(ValueError):
            dl.build_ytdlp_args(dl.DownloadOptions(url=PAGE, **opts), **{**kw, "run_code": ""})
    plain = dl.build_ytdlp_args(dl.DownloadOptions(url=PAGE, ticket="plain"), **kw)
    assert plain == dl.build_ytdlp_args(dl.DownloadOptions(url=PAGE), **kw) and plain[-2:] == ["--", PAGE]
    assert "--playlist-items" not in plain and "--extractor-args" not in plain


@pytest.mark.parametrize("ticket", [f"matpick:gen:{'a' * 12}-1-:https://films.example/watch/8", "matpick:gen:x", "x",
                                    f"matpick:own:{PICK}:file:///C:/a", f"matpick:own:{PICK}:https://a:b@youtube.com/"])
def test_ticket_must_match_the_link(ticket: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    e = Engine(monkeypatch)
    job, _statuses, _done = _job(tmp_path, ticket=ticket)
    assert (job.state, job.error_key, e.commands) == ("failed", errors.PICK_GONE, [])


@pytest.mark.parametrize("url", ["matpick:x:get:y:https://a/", f"matpick:{'0' * 32}:scan:https://a.b/"])
def test_nobody_types_a_link_of_the_plugin(url: str, tmp_path: Path) -> None:
    assert not dl.is_valid_url(url)
    assert _job(tmp_path, url=url)[0].error_key == errors.INVALID_URL


def test_done_status_says_not_scanned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slow = "ERROR: [mat:page] <link>: MATPICK slow: x"
    e = Engine(monkeypatch, GENERIC, slow, _saved(tmp_path))
    job, statuses, _done = _job(tmp_path)
    assert job.state == "done" and statuses[-1] == "download.status.done_not_scanned"
    assert len(e.commands) == 3 and e.commands[2][-1].endswith(f":gen:{PAGE}")
    # the user has seen the warning at the analysis
    Engine(monkeypatch, _saved(tmp_path))
    assert _job(tmp_path, ticket=f"matpick:gen:{'a' * 12}-1-:{PAGE}")[1][-1] == "download.status.done"
    # a failure is not tried again
    e = Engine(monkeypatch, GENERIC, slow, "ERROR: [mat:page] <link>: MATPICK slow: x")
    assert _job(tmp_path)[0].error_key == errors.TIMEOUT and e.answers == []


def test_list_that_nobody_looked_at_is_downloaded_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    big = {"_type": "playlist", "id": "1", "extractor_key": "SoundcloudPlaylist", "webpage_url": "https://soundcloud.com/a/sets/b",
           "entries": [{"id": str(i)} for i in range(50)]}
    e = Engine(monkeypatch, big, _found(), _saved(tmp_path))
    job, statuses, _done = _job(tmp_path)
    assert value_after(e.commands[2], "--playlist-items") == "1:50" and "--flat-playlist" in e.commands[0]
    assert statuses[-1] == "download.status.partial" and job.error_params == {"done": 1, "count": 49, "total": 50}
    e = Engine(monkeypatch, big, _found())
    assert ":ownlist:50:" in dl.probe(PAGE).ticket  # the user sees how many there are


@pytest.mark.parametrize(("videos", "key"), [
    ([{"host": "a.exoclick.com"}], errors.PICK_REQUIRED), ([{"twin": True}, {"many": True}], errors.PICK_REQUIRED),
    ([{"drm": True}], errors.DRM_PROTECTED), ([{"live": True}], errors.PICK_LIVE)])
def test_download_does_not_guess(videos: list[dict], key: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    e = Engine(monkeypatch, UNSUPPORTED, _found(*(_video(i, **v) for i, v in enumerate(videos))))
    job, _statuses, _done = _job(tmp_path)
    assert (job.state, job.error_key, len(e.commands)) == ("failed", key, 2)


def test_known_sites_and_files_are_not_analyzed_by_the_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for url in ("https://www.youtube.com/watch?v=1", "https://films.example/a.mp4", PAGE):
        e = Engine(monkeypatch, _saved(tmp_path))
        job, _statuses, _done = _job(tmp_path, url=url, ticket="plain" if url == PAGE else "")
        assert job.state == "done" and e.commands[0][-1] == url


def test_cancel_while_the_job_analyzes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    e = Engine(monkeypatch, GENERIC, dl.MatError(errors.CANCELLED))
    job = dl.DownloadJob("j", dl.DownloadOptions(url=PAGE, output_dir=tmp_path))
    job.status_changed.connect(lambda key: job.cancel() if key == "download.status.scanning" else None)
    job.run()
    assert job.state == "cancelled" and job.error_key == "" and len(e.commands) == 2


def test_something_blocked_is_not_a_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The last line may only say that a fragment was not found, or nothing at all."""
    trace = "[download] Got error: MATPICK blocked: 127.0.0.2. Retrying fragment 1\n"
    for end in ("ERROR: fragment 1 not found, unable to continue", _saved(tmp_path)):
        Engine(monkeypatch, trace + end)
        job, _statuses, done = _job(tmp_path, pick=PICK)
        assert (job.state, job.error_key, done) == ("failed", errors.SCAN_UNSAFE, [])
    Engine(monkeypatch, trace + _saved(tmp_path))  # words of a title, outside the plugin
    assert _job(tmp_path, ticket="plain")[0].state == "done"


@pytest.mark.parametrize(("text", "key"), [
    ("ERROR: [mat:page] https://a/b: MATPICK gone: MATPICK drm: x", errors.PICK_GONE),
    *[(f"ERROR: [mat:page] {PAGE}: MATPICK {code}: some words", key) for code, key in {
        "guard": errors.SCAN_UNSAFE, "blocked": errors.SCAN_UNSAFE, "dash": errors.SCAN_UNSAFE, "slow": errors.TIMEOUT,
        "drm": errors.DRM_PROTECTED, "large": errors.PICK_TOO_LONG, "live": errors.PICK_LIVE, "gone": errors.PICK_GONE, "notpage": errors.PICK_GONE,
        "run": errors.PICK_GONE, "key": errors.PICK_GONE, "busy": errors.RATE_LIMITED, "net": errors.NETWORK, "denied": errors.HTTP_FORBIDDEN, "dedicated": errors.GENERIC, "other": errors.GENERIC,
        "page": errors.GENERIC}.items()],
    ("ERROR: [mat:page] x: MATPICK page: HTTP Error 403: Forbidden", errors.HTTP_FORBIDDEN),
    ("ERROR: [mat:page] x: MATPICK page: <urlopen error timed out>", errors.NETWORK),
    ("ERROR: [generic] x: MATPICK dash: 9000000 segments", errors.SCAN_UNSAFE),
    # anywhere else they are words of the page
    ("ERROR: [generic] x: MATPICK gone: x", errors.GENERIC), ("[info] MATPICK blocked: x\nERROR: Unsupported URL: x", errors.UNSUPPORTED_URL),
    ("WARNING: [mat:page] x: MATPICK blocked: x", errors.GENERIC), ("ERROR: [youtube] a: MATPICK slow: Private video", errors.PRIVATE_VIDEO),
    ("ERROR: [mat:page] a title: MATPICK gone: x", errors.GENERIC)])
def test_matpick_code_only_from_the_plugin_error(text: str, key: str) -> None:
    assert errors.classify_ytdlp_error(text) == key
    assert key in errors.ALL_KEYS


def test_new_error_keys_have_a_text() -> None:
    texts = [json.loads((dl.paths.resource("i18n") / f"{lang}.json").read_text("utf-8")) for lang in ("en", "vi")]
    for key in (*errors.PAGE_KEYS, dl.STATUS_SCANNING, dl.STATUS_DONE_NOT_SCANNED, dl.STATUS_PARTIAL_NOT_SCANNED,
                dl.pagepick.NOT_SCANNED):
        assert all(t.get(key) for t in texts), key


# ---- as many files as there should be ------------------------------------------------------------


def test_jobs_of_one_page_run_one_after_the_other(tmp_path: Path) -> None:
    """A job without a choice may choose the video of the other one: both would write the same file."""
    q = dl.DownloadQueue(2)
    links = [(PAGE, "a"), (PAGE, "b"), (PAGE, ""), (PAGE.replace("https", "HTTPS"), ""), (f" {PAGE}#t=1", "a")]
    assert len({q._exclusive_key(dl.DownloadOptions(url=u, output_dir=tmp_path, pick=p)) for u, p in links}) == 1
    assert len({q._exclusive_key(dl.DownloadOptions(url=PAGE, output_dir=d)) for d in (tmp_path, tmp_path / "b")}) == 2


@pytest.mark.parametrize(("template", "name"), [
    ("%(title)s.%(ext)s", "%(title)s [%(id)s].%(ext)s"), ("%(title).80s.%(ext)s", "%(title).80s [%(id)s].%(ext)s"),
    ("%(title)s", "%(title)s [%(id)s]"), ("%(title).80s", "%(title).80s [%(id)s]"), ("film.mp4", "film [%(id)s].mp4"),
    ("%(title)s.mp3", "%(title)s [%(id)s].mp3"), ("D:/a.b/%(title)s.%(ext)s", "D:/a.b/%(title)s [%(id)s].%(ext)s"),
    ("%(id).5s.%(ext)s", "%(id).5s [%(id)s].%(ext)s"), ("%%(id)s.%(ext)s", "%%(id)s [%(id)s].%(ext)s"),
    ("%(id)s.%(ext)s", None), ("%(id)s/%(title)s.%(ext)s", None), ("%(title).80s [%(id)s].%(ext)s", None)])
def test_names_of_chosen_videos_have_the_id(template: str, name: str | None) -> None:
    kw = {"ytdlp": EXE, "ffmpeg_dir": FFDIR, "deno": DENO, "run_code": dl.new_run_code()}
    opts = dl.DownloadOptions(url=PAGE, filename_template=template)
    chosen = replace(opts, pick=PICK)

    def named(o: dl.DownloadOptions) -> str:  # without what cuts a title that is too long
        text = value_after(dl.build_ytdlp_args(o, **kw), "-o")
        return text.replace("%(mat_a_id|)s%(mat_b_id|)s", "%(id)s").replace("%(mat_title|)s", re.findall(r"%\(title\).*?s|$", template)[0])

    assert named(chosen) == (name or template) and chosen.names_have_id
    assert value_after(dl.build_ytdlp_args(opts, **kw), "-o") == template  # any other link: as the user wants it
    both = named(replace(chosen, prefer_h264=True))
    assert both.count("[%(id)s]") == (0 if name is None and "[" not in template else 1) and both.count(dl.H264_SUFFIX) == 1


def test_missing_parts_are_an_error_inside_the_guard() -> None:
    kw = {"ytdlp": EXE, "ffmpeg_dir": FFDIR, "deno": DENO, "run_code": dl.new_run_code()}
    for ticket, guarded in (("plain", False), (f"matpick:gen:{'a' * 12}-3-:{PAGE}", True)):
        args = dl.build_ytdlp_args(dl.DownloadOptions(url=PAGE, ticket=ticket), **kw)
        assert ("--abort-on-unavailable-fragments" in args) is guarded


@pytest.mark.parametrize("scheme", ["HTTPS", "Https"])
def test_scheme_in_capitals(scheme: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    typed = f" {scheme}{PAGE[5:]} "
    e = Engine(monkeypatch, GENERIC, "ERROR: [mat:page] <link>: MATPICK slow: x", _saved(tmp_path))
    info = dl.probe(typed)
    assert e.commands[0][-1] == PAGE and info.ticket.endswith(PAGE)
    job, _statuses, _done = _job(tmp_path, url=typed, ticket=info.ticket)  # the page still holds what was typed
    assert job.state == "done" and e.commands[2][-1].endswith(f":gen:{PAGE}")
    assert dl.clean_link("no link") == "no link" and dl.clean_link("HTTP://A.b/C?u=HTTP://D") == "http://A.b/C?u=HTTP://D"


def test_job_reads_lists_without_opening_every_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple] = []

    def probe(url: str, playlist: bool, cookies: str, timeout: float, **kw) -> None:
        seen.append((playlist, timeout, kw["flat"]))
        raise dl.MatError(errors.TIMEOUT)

    monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
    monkeypatch.setattr(dl, "probe", probe)
    for playlist in (False, True):
        _job(tmp_path, playlist=playlist)
    assert seen == [(False, 600.0, True), (True, 600.0, True)]
    args = [dl.build_probe_args(PAGE, p, ytdlp=EXE, deno=DENO, flat=True) for p in (False, True)]
    assert [("--flat-playlist" in a, "--no-playlist" in a) for a in args] == [(True, True), (True, False)]


def _file(folder: Path, name: str, video: str = "1") -> str:
    return f'MATINFO|"{video}"|"t"\n' f"[download] Destination: {folder / name}\nMATFILE|{folder / name}\n"


def test_whole_list_that_nobody_looked_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every video but ads and those nobody can download; one that fails does not stop the others."""
    page = _found(*(_video(i) for i in range(3)), _video(3, host="a.exoclick.com"), _video(4, drm=True))
    e = Engine(monkeypatch, UNSUPPORTED, page, _file(tmp_path, "0.mp4", "a"), "ERROR: [mat:page] <link>: MATPICK gone: x",
               _file(tmp_path, "2.mp4", "c"))
    job = dl.DownloadJob("j", dl.DownloadOptions(url=PAGE, output_dir=tmp_path, playlist=True))
    statuses: list[str] = []
    job.status_changed.connect(statuses.append)
    job.run()
    assert [c[-1].split(":")[3] for c in e.commands[2:]] == [_video(i)["key"] for i in range(3)] and e.answers == []
    assert job.state == "done" and job.output_paths == [str(tmp_path / n) for n in ("0.mp4", "2.mp4")]
    assert statuses[-1] == "download.status.partial" and job.error_params == {"done": 2, "total": 4, "count": 2}
    # without the option: the best one
    e = Engine(monkeypatch, UNSUPPORTED, page, _file(tmp_path, "0.mp4"))
    assert _job(tmp_path)[1][-1] == "download.status.done" and e.answers == []
    # nothing comes: the reason of yt-dlp
    Engine(monkeypatch, UNSUPPORTED, page, *["ERROR: [mat:page] <link>: MATPICK gone: x"] * 3)
    job, _statuses, _done = _job(tmp_path, playlist=True)
    assert (job.state, job.error_key) == ("failed", errors.PICK_GONE)


def test_videos_that_the_scan_missed_come_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = {**GENERIC, "_type": "playlist", "entries": [{"id": str(i), "url": f"https://films.example/{i}.mp4"} for i in range(5)]}
    five = "".join(_item_of(i + 1, 5) + _file(tmp_path, f"{i}.mp4", str(i)) for i in range(5))
    e = Engine(monkeypatch, first, _found(_video(), complete=False), _file(tmp_path, "a.mp4", "a"), five)
    job, statuses, _done = _job(tmp_path, playlist=True)
    assert statuses[-1] == "download.status.done" and len(job.output_paths) == 6, (job.error_params, job.raw_log)
    assert [":gen:" in c[-1] for c in e.commands[2:]] == [False, True] and "1-5" in e.commands[3]
    # two of them do not come
    Engine(monkeypatch, first, _found(_video(), complete=False), _file(tmp_path, "a.mp4", "a"), five.partition(_item_of(4, 5))[0])
    assert _job(tmp_path, playlist=True)[0].error_params == {"done": 4, "total": 6, "count": 2}
    # the site has more of them than its own answer says
    own = {**first, "extractor_key": "Films", "webpage_url": "https://other.example/x", "playlist_count": 5}
    Engine(monkeypatch, own, _found(_video(), complete=False), _file(tmp_path, "a.mp4"))
    assert _job(tmp_path, playlist=True)[0].error_params["done"] == 1


def test_film_that_only_the_first_pass_saw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    film = {**GENERIC, "duration": None}
    e = Engine(monkeypatch, film, _found(_video(duration=6)), _file(tmp_path, "a.mp4"))
    job, statuses, _done = _job(tmp_path)
    assert e.commands[2][-1].endswith(f":gen:{PAGE}") and statuses[-1] == "download.status.done" and job.state == "done"
    assert "--abort-on-unavailable-fragments" in e.commands[2]
    e = Engine(monkeypatch, film, _found(_video(duration=600)))  # the film, or an ad as long as that?
    assert _job(tmp_path)[0].error_key == errors.PICK_REQUIRED and e.answers == []
    e = Engine(monkeypatch, film, _found(_video(duration=600)), _file(tmp_path, "a.mp4"), _file(tmp_path, "b.mp4", "2"))
    assert len(_job(tmp_path, playlist=True)[0].output_paths) == 2  # nothing to guess


def test_bar_of_several_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    half = "MAT|100|100|1|1|finished|NA|NA\n" * 2
    Engine(monkeypatch, UNSUPPORTED, _found(_video(0), _video(1)), half + _file(tmp_path, "0.mp4", "a"),
           half + _file(tmp_path, "1.mp4", "b"))
    job = dl.DownloadJob("j", dl.DownloadOptions(url=PAGE, output_dir=tmp_path, playlist=True))
    seen: list[float] = []
    job.progress.connect(lambda pct, *_: seen.append(pct))
    job.run()
    assert seen == [50, 50, 100, 100, 100]


def _item_of(n: int, of: int) -> str:
    return f"[download] Downloading item {n} of {of}\n"


_LIST = "[download] Downloading playlist: x\n"
_A, _B, _C = ("a.mp4", "1"), ("b.mp4", "2"), ("c.mp4", "3")  # file, id
_TABS = [_LIST, _item_of(1, 2), _LIST, _item_of(1, 2), _A, _item_of(2, 2)]  # a list of lists, in the last video of the first


@pytest.mark.parametrize(("asked", "lines", "result"), [
    (0, [_A], None),
    (0, [_LIST, _item_of(1, 2), _A, _item_of(2, 2), _B], None),
    (0, [_LIST, _item_of(1, 2), _A, _item_of(2, 2)], (1, 2)),  # nothing says why
    (0, [_LIST, _item_of(1, 3), _A], (1, 3)),  # the run ends early
    (5, [_LIST, _item_of(1, 2), _A, _item_of(2, 2), _B], (2, 5)),  # the list is shorter than it was
    (0, [_LIST, _item_of(1, 2), _A, _item_of(2, 2), _A], None),  # the same video twice in the list
    (0, [_LIST, _item_of(1, 2), _A, _item_of(2, 2), ("a.mp4", "2")], (1, 2)),  # two videos, one name
    (0, [*_TABS, _B, _item_of(2, 2), _LIST, _item_of(1, 1), _C], None),
    (0, [*_TABS, _item_of(2, 2), _LIST, _item_of(1, 1), _C], (2, 3)),
    (0, [_LIST, _item_of(1, 2), _LIST, _item_of(2, 2), _A], None),  # one of them is empty
])
@pytest.mark.parametrize("playlist", [True, False])
def test_fewer_files_are_never_plain_done(asked: int, lines: list, result: tuple[int, int] | None, playlist: bool,
                                          tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Engine(monkeypatch, "".join(x if isinstance(x, str) else _file(tmp_path, *x) for x in lines))
    own = dl.pagepick.own_key("Youtube", OWN_LINK)
    job, statuses, _done = _job(tmp_path, playlist=playlist,
                                ticket=f"matpick:ownlist:{asked}:{own}:{OWN_LINK}" if asked else "plain")
    assert job.state == "done"
    if result is None:
        assert statuses[-1] == "download.status.done" and job.error_params == {}
    else:
        done, total = result
        assert statuses[-1] == "download.status.partial"
        assert job.error_params == {"done": done, "total": total, "count": total - done}


def test_partial_and_not_scanned_are_both_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = {**GENERIC, "_type": "playlist", "entries": [{"id": "1"}, {"id": "2"}]}
    log = _item_of(1, 2) + _file(tmp_path, "a.mp4") + _item_of(2, 2) + "ERROR: [generic] x: HTTP Error 404"
    Engine(monkeypatch, first, "ERROR: [mat:page] <link>: MATPICK slow: x", log)
    job, statuses, _done = _job(tmp_path, playlist=True)
    assert statuses[-1] == "download.status.partial_not_scanned" and job.error_params == {"done": 1, "total": 2, "count": 1}


def test_no_file_at_all_is_not_done(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Engine(monkeypatch, _LIST + "[download] Finished downloading playlist: x")
    job, _statuses, done = _job(tmp_path, playlist=True, ticket="plain")
    assert (job.state, job.error_key, done) == ("failed", errors.NO_VIDEO, [])
    Engine(monkeypatch, "MATFILE|C:\\elsewhere\\a.mp4")  # a file name template that leads out of the folder
    assert _job(tmp_path, ticket="plain")[2] == [str(tmp_path)]


@pytest.mark.parametrize("h264", [False, True])
def test_blocked_download_leaves_nothing(h264: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mat.core import h264 as shareable

    monkeypatch.setattr(shareable, "make_shareable", lambda *_a, **_k: pytest.fail("converted"))
    monkeypatch.setattr(dl.engines, "find", lambda name: EXE)
    old = [tmp_path / n for n in ("old.mp4", "old.mp4.part", "other.part")]
    for f in old:
        f.write_text("x")
        _set_times(f, time.time() - 1000)
    trace = "[download] Got error: MATPICK blocked: 127.0.0.2. Retrying fragment 1\n"
    for end, names in (("ERROR: fragment 1 not found, unable to continue", ("a.mp4.part", "a.mp4.part-Frag3", "a.mp4.ytdl")),
                       (f"MATFILE|{tmp_path / 'a.mp4'}\n", ("a.mp4",))):
        Engine(monkeypatch, f"[download] Destination: {tmp_path / 'a.mp4'}\n" + trace + end)
        run = dl.DownloadJob._run_ytdlp

        def writes(self, args, run=run, names=names) -> int:
            rc = run(self, args)
            for name in names:
                (tmp_path / name).write_text("half")
            return rc

        with monkeypatch.context() as m:
            m.setattr(dl.DownloadJob, "_run_ytdlp", writes)
            job, _statuses, done = _job(tmp_path, pick=PICK, prefer_h264=h264)
        assert (job.state, job.error_key, done, job.output_paths) == ("failed", errors.SCAN_UNSAFE, [], [])
        assert sorted(tmp_path.iterdir()) == sorted(old)


def test_blocked_item_of_a_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trace = "[download] Got error: MATPICK blocked: 127.0.0.2. Retrying fragment 1\nERROR: fragment 1 not found, unable to continue\n"
    log = _item_of(1, 2) + f"[download] Destination: {tmp_path / 'a.mp4'}\n" + trace + _item_of(2, 2) + _file(tmp_path, "b.mp4", "2")
    Engine(monkeypatch, log)
    (tmp_path / "a.mp4.part").write_text("half")
    (tmp_path / "b.mp4").write_text("whole")
    job, statuses, _done = _job(tmp_path, playlist=True, ticket=f"matpick:gen:{'a' * 12}-2-:{PAGE}")
    assert job.state == "done" and statuses[-1] == "download.status.partial"
    assert job.error_params == {"done": 1, "total": 2, "count": 1} and [f.name for f in tmp_path.iterdir()] == ["b.mp4"]


@pytest.mark.parametrize("text", [
    '  File "a.py", line 1, in extract\nMemoryError\n[PYI-1:ERROR] Failed to execute script', "MemoryError: Out of memory interning",
    "ERROR: [generic] x: Unable to read: MemoryError()", "ERROR: [mat:page] x: MATPICK page: MemoryError",
    "ERROR: unable to start: [WinError 1455] The paging file is too small"])
def test_out_of_memory_is_said(text: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert errors.classify_ytdlp_error(text) == errors.OUT_OF_MEMORY
    Engine(monkeypatch, UNSUPPORTED, text)
    with pytest.raises(dl.MatError) as e:
        dl.probe(PAGE)
    assert e.value.key == errors.OUT_OF_MEMORY and text.splitlines()[0].strip() in e.value.raw_log
    assert errors.classify_ytdlp_error("[info] MemoryError the film\nERROR: Unsupported URL: x") == errors.UNSUPPORTED_URL


@windows
def test_windows_functions_are_loaded_before_the_child_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    """Until it is in the job object, the suspended child is lost when the app dies. Loading takes 80 ms."""
    ready: list[bool] = []

    def popen(*_a, **_k):
        ready.append(dl._WinJob._api is not None)
        raise OSError("stop here")

    monkeypatch.setattr(dl._WinJob, "_api", None)
    monkeypatch.setattr(dl.subprocess, "Popen", popen)
    with pytest.raises(OSError, match="stop here"):
        dl.ProcessTree(["x"])
    assert ready == [True]


# ---- titles and files of other jobs --------------------------------------------------------------


@pytest.mark.parametrize(("printed", "expected"), [
    (r'"a"|"Phim \u1ea1 \"hay\" | 1 \ud83d\ude00"', ("a", 'Phim ạ "hay" | 1 \U0001f600')),
    (r'"a|b"|"x\n[download] Destination: y.mp4\r\n\tz"', ("a|b", "x [download] Destination: y.mp4 z")),
    (r'"a"|"\ud83d x"', ("a", "\ufffd x")), ("NA|NA", ("", "")), ('"a"|null', ("a", "")), ('null|"x"', ("", "x")),
    ('5|"x"', ("", "x")), ("", ("", "")), ("a|b", ("", "")), ('"a"', ("a", "")), ("[" * 100_000, ("", ""))])
def test_id_and_title_are_json(printed: str, expected: tuple[str, str]) -> None:
    assert dl.read_info(printed)[:2] == expected and dl.PRINT_INFO.endswith("%(id)j|%(title)j|%(duration)j")


@pytest.mark.parametrize("when", ["written before the line", "written after the line", "finished before the line"])
@pytest.mark.parametrize("how", ["cancel", "blocked", "picture"])
def test_files_of_another_job_are_never_ours(tmp_path: Path, when: str, how: str) -> None:
    """The title of a page can print any line. It names what another job is just making in the same folder."""
    tr = dl._ProgressTracker()
    bad, good = _started(tmp_path), _started(tmp_path)
    file, part = tmp_path / "Film.mp4", tmp_path / "Film.mp4.part"
    line = f"[info] Writing video thumbnail 0 to: {file}" if how == "picture" else f"[download] Destination: {file}"

    def writes() -> None:
        good._handle_line(f"[download] Destination: {file}", tr)
        part.write_bytes(b"x")
        file.write_bytes(b"x")
        good._handle_line(f"MATFILE|{file}", tr)

    if when == "written after the line":
        bad._handle_line(line, tr)
        writes()
    else:
        writes()
        if when == "finished before the line":
            dl._claims.finish(good._number, {dl._path_key(file)})
            part.unlink()
        bad._handle_line(line, tr)
        assert bad._written == set()
    names = sorted(p.name for p in tmp_path.iterdir())
    assert not bad._own(file)
    if how == "cancel":
        bad._cleanup_after_cancel()
    elif how == "blocked":
        bad._handle_line(f"MATFILE|{file}", tr)
        bad._item_blocked = True
        bad._end_of_item()
    else:
        bad._download = lambda: None
        bad._execute()
    assert sorted(p.name for p in tmp_path.iterdir()) == names


def _junction(link: Path, folder: Path) -> Path:
    import _winapi

    _winapi.CreateJunction(str(folder), str(link))
    return link


def _short(path: Path) -> str:
    """*path* with the short names that Windows made; skips the test where the disk has none."""
    import ctypes

    text = ctypes.create_unicode_buffer(1000)
    ctypes.windll.kernel32.GetShortPathNameW(str(path), text, 1000)
    if "~" not in os.path.basename(text.value):
        pytest.skip("no short names on this disk")
    return text.value


def _other_ways(folder: Path, name: str) -> dict[str, str]:
    """The file *name* of *folder*, written in other ways."""
    file = folder / name
    return {"short name": str(folder / os.path.basename(_short(file))), "stream": f"{file}::$DATA",
            "stream of the short name": f"{folder / os.path.basename(_short(file))}::$DATA",
            "junction": str(folder / "link" / name), "prefix": rf"\\?\{file}", "short prefix": rf"\\?\{folder / os.path.basename(_short(file))}",
            "capitals": str(folder / name.upper())}


WAYS = ("short name", "stream", "stream of the short name", "junction", "prefix", "short prefix", "capitals")


@windows
@pytest.mark.parametrize(("name", "over"), [("Film of another job.mp4", False), ("Film of another job.mp4", True),
                                            ("Film of another job.mp4.part", False)], ids=["running", "over", "half"])
@pytest.mark.parametrize("way", WAYS)
def test_file_of_another_job_under_another_name(tmp_path: Path, way: str, name: str, over: bool) -> None:
    """The line comes first, so nothing is there yet that could be asked."""
    tr, bad, good = dl._ProgressTracker(), _started(tmp_path), _started(tmp_path)
    file = tmp_path / name
    _junction(tmp_path / "link", tmp_path)
    file.write_bytes(b"x")
    told = _other_ways(tmp_path, name)[way]
    file.unlink()
    bad._handle_line(f"[info] Writing video thumbnail 0 to: {told}", tr)
    assert bool(bad._written) is not way.startswith("stream")
    whole = tmp_path / "Film of another job.mp4"
    good._handle_line(f"[download] Destination: {whole}", tr)
    file.write_bytes(b"x")
    if over:
        good._handle_line(f"MATFILE|{whole}", tr)
        dl._claims.finish(good._number, {dl._path_key(whole)})
    assert not bad._own(Path(told))
    bad._cleanup_after_cancel()
    bad._download = lambda: None
    bad._execute()
    assert file.read_bytes() == b"x"


@windows
@pytest.mark.parametrize("way", ["junction", "short name", "prefix"])
@pytest.mark.parametrize("cancelled", ["first", "second"])
def test_two_jobs_write_one_folder_in_two_ways(tmp_path: Path, way: str, cancelled: str) -> None:
    folder = tmp_path / "A long name of a folder"
    folder.mkdir()
    other = {"junction": lambda: _junction(tmp_path / "link", folder), "short name": lambda: _short(folder),
             "prefix": lambda: rf"\\?\{folder}"}[way]()
    jobs = [_started(Path(folder)), _started(Path(other))]
    if cancelled == "second":
        jobs.reverse()
    for job in jobs:
        job._handle_line(f"[download] Destination: {Path(job.options.output_dir) / 'film.mp4'}", dl._ProgressTracker())
    names = ["film.mp4.part", "film.mp4.ytdl", "film.mp4.part-Frag3.part", "film.temp.mp4"]
    for name in names:
        (folder / name).write_bytes(b"x")
    jobs[0]._cleanup_after_cancel()
    assert sorted(p.name for p in folder.iterdir()) == sorted(names)
    dl._claims.finish(jobs[0]._number, set())
    jobs[1]._cleanup_after_cancel()  # nobody else writes them now
    assert list(folder.iterdir()) == []


@windows
def test_one_link_and_one_folder_written_in_two_ways(tmp_path: Path) -> None:
    folder = tmp_path / "A long name of a folder"
    folder.mkdir()
    link = _junction(tmp_path / "link", folder)
    q = dl.DownloadQueue()

    def key(folder: Path | str, url: str = PAGE) -> tuple:
        return q._exclusive_key(dl.DownloadOptions(url=url, output_dir=Path(folder)))

    same = [folder, link, _short(folder), rf"\\?\{folder}", str(folder).upper(), link / ".." / link.name]
    assert len({key(f) for f in same}) == 1
    # also before the folder of the download is there
    assert len({key(Path(f) / "new" / "one") for f in same}) == 1 != len({key(folder / "new"), key(folder / "other")})
    assert len({key(folder), key(folder, "https://y/other")}) == 2 and key(folder) in {key(link): 1}


def test_folders_are_only_looked_at_for_the_same_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The queue lives in the thread of the window, and a folder may be on a computer that is switched off."""
    q = dl.DownloadQueue()
    keys = [q._exclusive_key(dl.DownloadOptions(url=f"https://y/{i}", output_dir=tmp_path / str(i % 2))) for i in range(4)]
    monkeypatch.setattr(os, "stat", lambda *_a, **_k: pytest.fail("the disk is asked"))
    assert len(set(keys)) == 4


# ---- which lines are the own ones of yt-dlp ------------------------------------------------------


def _told(mark: str, *lines: str) -> list[str]:
    own = dl._OwnLines(mark)
    return [text for line in lines if (text := own.read(line))]


def test_files_are_only_named_while_a_video_is_made() -> None:
    names = [n.format("a.mp4") for n in _NAMES_A_FILE.values() if not n.startswith("MAT")] + [
        "[info] Video subtitle vi.vtt is already present"]
    begin, file, end = 'MATINFO|k|"1"|"t"|5', "MATFILE|k|a.mp4", "MATEND|k|"
    said = ['MATINFO|"1"|"t"|5', *names]
    assert _told("k", "[download] Downloading playlist: x", *names, "[download] Downloading item 1 of 2", *names) == [
        "[download] Downloading playlist: x", "[download] Downloading item 1 of 2"]
    assert _told("k", begin, *names) == said
    assert _told("k", begin, *names, file, end, *names) == [*said, "MATFILE|a.mp4", "MATEND|"]
    assert _told("k", begin, "ERROR: x", end, "[download] Finished downloading playlist: x", *names) == [
        said[0], "ERROR: x", "MATEND|", "[download] Finished downloading playlist: x"]
    assert _told("k", begin, "[download] Downloading item 2 of 2", *names) == [said[0], "[download] Downloading item 2 of 2"]
    for last in ("ERROR: Invalid argument", "[download] Finished downloading playlist: x"):  # no after_video before it
        assert _told("k", begin, *names, last, *names) == [*said, last]
        assert _told("k", begin, last, begin, *names) == [said[0], last, *said]  # the next video
    # a page does not know the mark
    assert _told("k", 'MATINFO|"1"|"t"|5', *names, "MATFILE|a.mp4", "MATFILE||a.mp4", "MATFILE|K|a.mp4") == []
    assert _told("k", begin, "MATEND|", "MATEND|x|", "MATFILE|b.mp4", *names) == said


def test_every_run_has_a_mark_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = Engine(monkeypatch, *[_file(tmp_path, "a.mp4", "1") + "MATEND|\n"] * 2)
    marks = set()
    for _ in range(2):
        job, _statuses, _done = _job(tmp_path, ticket="plain")
        assert job.state == "done"
        printed = [a for flag, a in zip(engine.commands[-1], engine.commands[-1][1:]) if flag == "--print"]
        (mark,) = {re.search(r"\|([0-9a-f]{32})\|", a)[1] for a in printed}
        marks.add(mark)
        assert [a.partition(":")[0] for a in printed] == ["video", "after_move", "after_video"]
        assert mark not in job.tail_text() and "MATFILE|" in job.tail_text()
    assert len(marks) == 2


@pytest.mark.parametrize("length", ["5", "NA"])
def test_missing_copy_of_a_video_is_not_missed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, length: str) -> None:
    """Two videos with one name: yt-dlp keeps the first. Equal title and length: nothing is missing."""
    file = tmp_path / "a.mp4"
    log = (_item_of(1, 2) + f'MATINFO|"1"|"t"|{length}\n[download] Destination: {file}\nMATFILE|{file}\n'
           + _item_of(2, 2) + f'MATINFO|"2"|"t"|{length}\n[download] {file} has already been downloaded\nMATFILE|{file}\n')
    Engine(monkeypatch, log)
    job, statuses, _done = _job(tmp_path, playlist=True, ticket="plain")
    assert statuses[-1] == ("download.status.done" if length == "5" else "download.status.partial")


def test_episodes_that_are_all_called_the_same(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "audio.mp3"
    log = "".join(_item_of(i, 3) + f'MATINFO|"audio"|"Episode {i}"|NA\n[download] {file} has already been downloaded\nMATFILE|{file}\n'
                  for i in (1, 2, 3))
    Engine(monkeypatch, log)
    job, statuses, _done = _job(tmp_path, playlist=True, ticket="plain")
    assert statuses[-1] == "download.status.partial" and job.error_params == {"done": 1, "total": 3, "count": 2}


def _title_args(args: list[str]) -> list[str]:
    return [b for a, b in zip(args, args[1:]) if a == "--parse-metadata"]


def _args(folder: Path | str, template: str, **kw) -> list[str]:
    o = dl.DownloadOptions(**{"url": PAGE, "output_dir": Path(folder), "filename_template": template, "pick": PICK, **kw})
    return dl.build_ytdlp_args(o, ytdlp=Path("y"), ffmpeg_dir=Path("f"), deno=Path("d"), run_code=dl.new_run_code() if o.pick else "")


@pytest.mark.parametrize(("template", "kw"), [
    ("", {}), ("%(title).80s [%(id)s].%(ext)s", {}), ("%(title)s.%(ext)s", {"pick": "", "ticket": "plain"}), ("film.%(ext)s", {})])
def test_title_is_only_cut_when_the_app_made_the_name_longer(tmp_path: Path, template: str, kw: dict) -> None:
    args = _args(tmp_path, template, **kw)
    assert _title_args(args) == [] and "mat_title" not in args[args.index("-o") + 1]


def _cut_title(args: list[str], title: str, video: str, rest: str) -> tuple[str, str]:
    """(id, title) as yt-dlp would get them; *rest*: the name without the title."""
    ids, cut, last = (a.partition(":^")[2] for a in _title_args(args))
    m = re.search("^" + ids, video)
    line = re.search("^" + cut, f"{rest}\u241f{title}")["mat_cut"]
    found = re.search("^" + last, line)
    return m["mat_a_id"] + m["mat_b_id"], found["mat_title"] if found else ""


@pytest.mark.parametrize("folder", ["C:/v", "C:/" + "f" * 100])
@pytest.mark.parametrize("letter", ["a", "ế", "e\u0302\u0301", "\U0001f600", "a\U0001f600", "ab\U0001f600c", "\n"])
def test_title_takes_the_room_that_the_name_has(folder: str, letter: str) -> None:
    rest, video = " [0123456789ab] (H.264)", "0123456789ab"
    args = _args(folder, "%(title)s.%(ext)s", prefer_h264=True)
    assert args[args.index("-o") + 1] == "%(mat_title|)s [%(mat_a_id|)s%(mat_b_id|)s] (H.264).%(ext)s"
    title = letter * 300
    got = _cut_title(args, title, video, rest)
    units = len((got[1] + rest).encode("utf-16-le")) // 2
    room = 207 if folder == "C:/v" else 259 - 1 - 103 - 48
    assert got[0] == video and title.startswith(got[1]) and units <= room
    assert units >= (room * 0.7 if "\U0001f600" in letter[1:] else room - 3)  # an odd letter before an emoji counts as two
    for whole in ("Short: name", "Short: names", "Short \U0001f600", "Short\U0001f600x", "S\n", "a\u241fb", ""):
        assert _cut_title(args, whole, video, rest) == (video, whole)


@pytest.mark.parametrize(("video", "name"), [
    ("x" * 80, "x" * 80), ("a" * 40 + "b" * 200 + "c" * 40, "a" * 40 + "c" * 40), ("", ""), ("0" * 41, "0" * 41)])
def test_id_that_is_too_long_for_a_name(video: str, name: str) -> None:
    assert _cut_title(_args("C:/v", "%(title)s.%(ext)s"), "t", video, "")[0] == name


def test_half_files_of_a_video_with_an_error_are_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancelled after the error, before anything else came."""
    file, half = tmp_path / "a.mp4", ["a.mp4.part", "a.mp4.ytdl", "a.mp4.part-Frag2.part"]
    log = f'MATINFO|"1"|"t"|5\n[download] Destination: {file}\nERROR: Invalid argument\n[download] Destination: {tmp_path / "b.mp4"}'
    Engine(monkeypatch, log)
    job = dl.DownloadJob("j", dl.DownloadOptions(url=PAGE, output_dir=tmp_path, ticket="plain", playlist=True))

    def look(line: str) -> None:
        if line.startswith("ERROR"):
            for name in [*half, "b.mp4.part"]:
                (tmp_path / name).write_bytes(b"x")
            job.cancel()

    job.log_line.connect(look)
    job.run()
    assert job.state == "cancelled" and [p.name for p in tmp_path.iterdir()] == ["b.mp4.part"]


@pytest.mark.parametrize(("template", "fields"), [
    ("", []), ("%(title)s [%(id)s].%(ext)s", []), ("C:/Films (2024),3 (x86)/%(title)s.%(ext)s", []), ("%(id)s/%(title)s.%(ext)s", ["id"]), ("D:\\%(id).2s\\%(ext)s.x", ["id"]),
    ("%(uploader,channel|x)s/%(playlist_title)s/%(id)s.%(ext)s", ["uploader", "channel", "playlist_title"])])
def test_fields_that_name_a_folder_are_checked(tmp_path: Path, template: str, fields: list[str]) -> None:
    for kw in ({}, {"pick": ""}):
        checks = [a for a in _title_args(_args(tmp_path, template, **kw)) if a.startswith("_%(")]
        assert [re.match(r"_%\((\w+)\)s:", a)[1] for a in checks] == fields
        for name, check in zip(fields, checks):
            rx = check.partition(":")[2]
            for value, changed in ((".", True), ("..", True), ("..x\ny", True), ("\x01.\x02.", True), ("...", True),
                                   ("\n -..", True), ("\n_..", True), ("\n - ..\n", True), ("-aqz_KE.b", False), ("_bpKQ-x", False), ("-", False), (".net", False), ("a..b", False), ("", False), ("NA", False)):
                m = re.search(rx, f"_{value}")
                assert (m[name] if m else None) == (f"_{value}" if changed else None), value


def test_blocked_copy_of_an_earlier_item(tmp_path: Path) -> None:
    """The second item has the name and the id of the first, and something of it was stopped."""
    job, file, tr = _started(tmp_path, playlist=True), tmp_path / "a.mp4", dl._ProgressTracker()
    for line in ("[download] Downloading item 1 of 2", 'MATINFO|"1"|"t"|5', f"[download] Destination: {file}", f"MATFILE|{file}",
                 "[download] Downloading item 2 of 2", 'MATINFO|"1"|"t"|5', f"[download] {file} has already been downloaded",
                 f"MATFILE|{file}"):
        job._handle_line(line, tr)
        file.write_bytes(b"whole")
    job._item_blocked = True
    job._end_of_item()
    assert file.read_bytes() == b"whole" and set(job.output_paths) == {str(file)} and job._count.done == 1


def test_name_that_is_free_again(tmp_path: Path) -> None:
    """An earlier job made a file of this name and the user has deleted it: the new one belongs to the new job. Windows
    gives it the time of creation of the old one."""
    tr = dl._ProgressTracker()
    first, file = _started(tmp_path), tmp_path / "Film.mp4"
    first._handle_line(f"[download] Destination: {file}", tr)
    file.write_bytes(b"x")
    first.output_paths = [str(file)]
    dl._claims.finish(first._number, {dl._path_key(file)})
    file.unlink()
    job = _started(tmp_path)
    job._started_at = time.time()
    job._handle_line(f"[download] Destination: {file}", tr)
    file.write_bytes(b"x")
    assert job._own(file)
    job._cleanup_after_cancel()
    assert not file.exists()
    dl._claims.finish(job._number, set())
    assert not any(jobs.keys() & {first._number, job._number} for jobs in dl._claims._files.values())


def test_blocked_item_that_was_there_before(tmp_path: Path) -> None:
    """yt-dlp calls it "already downloaded" and something else of the item was stopped: the file is the user's."""
    job, file = _started(tmp_path), _old(tmp_path / "a.mp4")
    for line in (f"[download] {file} has already been downloaded", f"MATFILE|{file}"):
        job._handle_line(line, dl._ProgressTracker())
    job._item_blocked = True
    job._end_of_item()
    assert file.read_bytes() == b"mine" and job.output_paths == [str(file)]


@pytest.mark.parametrize("playlist", [False, True])
def test_blocked_twice(playlist: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A half file must not be there at the second try: yt-dlp would call it "already downloaded"."""
    mine = _old(tmp_path / "mine.mp4")
    trace = "[download] Got error: MATPICK blocked: 127.0.0.2. Retrying fragment 1\n"
    log = f"[download] Destination: {tmp_path / 'a.mp4'}\n{trace}MATFILE|{tmp_path / 'a.mp4'}\n"
    real = dl.DownloadJob._run_ytdlp

    def run(self, args) -> int:
        rc = real(self, args)
        assert not (tmp_path / "a.mp4").exists()
        (tmp_path / "a.mp4").write_text("half")
        return rc

    monkeypatch.setattr(dl.DownloadJob, "_run_ytdlp", run)
    for _ in range(2):
        Engine(monkeypatch, log)
        job, _statuses, done = _job(tmp_path, playlist=playlist, ticket=f"matpick:gen:{'a' * 12}-1-:{PAGE}")
        assert (job.state, job.error_key, done) == ("failed", errors.SCAN_UNSAFE, [])
        assert list(tmp_path.iterdir()) == [mine]
