"""Tests for mat.core.downloader (pure functions, queue logic, cleanup, process-tree kill)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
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
            monkeypatch.setattr(dl._WinJob, "for_process", classmethod(lambda cls, proc: None))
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
                                                 cookies_file=str(user)))
    job.run()
    assert seen["exists"] is True and seen["path"] != user
    assert not Path(seen["path"]).exists()  # copy deleted
    assert user.read_text("utf-8") == "# Netscape HTTP Cookie File\n"
    missing = dl.DownloadJob("m", dl.DownloadOptions(url="https://a.b/c", output_dir=tmp_path / "o",
                                                     cookies_file=str(tmp_path / "nope.txt")))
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
    job = dl.DownloadJob("p", dl.DownloadOptions(url="https://y/list", output_dir=tmp_path, playlist=playlist))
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
    assert job.error_params == {"count": 2, "total": 4}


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
    job = dl.DownloadJob("j", dl.DownloadOptions(url=url, output_dir=tmp_path))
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
