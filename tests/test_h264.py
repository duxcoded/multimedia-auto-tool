"""Tests for the "easy to share (H.264)" option: yt-dlp arguments, decision logic, safe conversion."""

from __future__ import annotations

import dataclasses
import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt

from mat.core import converter as cv
from mat.core import downloader as dl
from mat.core import engines, errors, h264, settings
from mat.core.converter import FileInfo, StreamInfo

EXE, FFDIR, DENO = Path("yt-dlp.exe"), Path("eng"), Path("deno.exe")
URL = "https://example.com/v/1"


def args_for(**kw: Any) -> list[str]:
    opts = dl.DownloadOptions(url=URL, output_dir=Path("out"), **kw)
    return dl.build_ytdlp_args(opts, ytdlp=EXE, ffmpeg_dir=FFDIR, deno=DENO, plugin_dir="plug")


def after(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


# ---- settings + yt-dlp arguments ---------------------------------------------------------------


def test_setting_is_off_by_default_and_round_trips(tmp_path: Path) -> None:
    assert settings.Settings().prefer_h264 is False
    assert settings.Settings.from_dict({"download_mode": "video"}).prefer_h264 is False  # 1.0.2 file
    assert settings.Settings.from_dict({"prefer_h264": "yes"}).prefer_h264 is False
    path = tmp_path / "s.json"
    assert settings.save(settings.Settings(prefer_h264=True), path)
    loaded = settings.load(path)
    assert loaded.prefer_h264 is True
    assert dl.DownloadOptions.from_settings(URL, loaded).prefer_h264 is True
    assert dl.DownloadOptions.from_settings(URL, settings.Settings()).prefer_h264 is False


def test_option_off_command_is_exactly_the_one_of_1_0_2() -> None:
    expected = [
        "yt-dlp.exe", "--compat-options", "no-certifi",  # 1.0.3: the only difference (mat.core.trust)
        "--newline", "--no-colors", "--progress", "--progress-template",
        "download:MAT|%(progress.downloaded_bytes)s|%(progress.total_bytes,progress.total_bytes_estimate)s"
        "|%(progress.speed)s|%(progress.eta)s|%(progress.status)s"
        "|%(progress.fragment_index)s|%(progress.fragment_count)s",
        "--ffmpeg-location", "eng", "--js-runtimes", "deno:deno.exe", "--plugin-dirs", "plug",
        "-P", "out", "-o", "%(title).80s [%(id)s].%(ext)s", "--no-overwrites", "--windows-filenames",
        "--encoding", "utf-8", "--print", "video:MATINFO|%(id)j|%(title)j|%(duration)j",
        "--print", "after_move:MATFILE|%(filepath)s", "--print", "after_video:MATEND|", "--no-quiet", "--no-simulate", "--no-playlist",
    ]
    assert args_for() == [*expected, "-f", "bv*+ba/b", "--merge-output-format", "mp4", "--", URL]
    assert args_for(quality="1080", container="mkv", subtitles=True, embed_thumbnail=True) == [
        *expected, "-f", "bv*+ba/b", "-S", "res:1080", "--merge-output-format", "mkv",
        "--write-subs", "--sub-langs", "vi,en", "--embed-subs", "--embed-thumbnail", "--", URL]
    audio = [*expected, "-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "320K", "--", URL]
    assert args_for(mode="audio") == audio
    assert args_for(mode="audio", prefer_h264=True) == audio  # video mode only


@pytest.mark.parametrize(
    ("quality", "sort"),
    [("best", "vcodec:h264,res,acodec:aac"), ("720", "vcodec:h264,res:720,acodec:aac")],
)
@pytest.mark.parametrize("container", dl.CONTAINERS)
def test_option_on_prefers_h264_without_filtering(quality: str, sort: str, container: str) -> None:
    a = args_for(prefer_h264=True, quality=quality, container=container, embed_thumbnail=True)
    selectors = after(a, "-f").split("/")
    assert selectors[2:] == ["bv*+ba", "b"]  # last resort without a filter: never fails for lack of H.264
    for codec in ("vp8", "vp08", "theora", "h263", "s263", "mp4v"):  # ranked above VP9 by vcodec:h264
        assert all(f"[vcodec!^=?{codec}]" in s for s in selectors[:2])  # "?": unknown codecs stay
    assert after(a, "-S") == sort
    assert after(a, "--merge-output-format") == "mp4/mkv"  # VP8 + Vorbis, WMV... do not fit in mp4
    assert after(a, "-o") == "%(title).80s [%(id)s] (H.264).%(ext)s"
    assert "--no-overwrites" in a
    # the app embeds the picture itself: yt-dlp cannot do it in webm and would rewrite existing files
    assert "--embed-thumbnail" not in a and "--write-thumbnail" in a and "pl_thumbnail:" in a
    assert "--write-thumbnail" not in args_for(prefer_h264=True, quality=quality, container=container)


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("%(title)s.%(ext)s", "%(title)s (H.264).%(ext)s"),
        ("%(uploader)s/%(title).200B.%(ext)s", "%(uploader)s/%(title).200B (H.264).%(ext)s"),
        ("%(ext)s/%(title)s.%(ext)s", "%(ext)s/%(title)s (H.264).%(ext)s"),
        ("%(title)s.%(ext|mp4).4s", "%(title)s (H.264).%(ext|mp4).4s"),
        ("video.mp4", "video (H.264).mp4"),
        ("%(ext)s/%(title)s", "%(ext)s/%(title)s (H.264).%(ext)s"),
        ("%(title)s.%(id)s", "%(title)s.%(id)s (H.264).%(ext)s"),
        ("%(title)s (H.264).%(ext)s", "%(title)s (H.264).%(ext)s"),
    ],
)
def test_filename_suffix(template: str, expected: str) -> None:
    assert dl.h264_template(template) == expected
    assert after(args_for(prefer_h264=True, filename_template=template), "-o") == expected


# ---- decision from ffprobe facts ---------------------------------------------------------------


def video(codec: str = "h264", pix_fmt: str = "yuv420p", w: int = 1280, h: int = 720, tag: str = "avc1",
          index: int = 0, cover: bool = False) -> StreamInfo:
    return StreamInfo(index, "video", codec, w, h, 30.0, None, None, None, None, None, cover,
                      pix_fmt=pix_fmt, codec_tag=tag)


def audio(codec: str = "aac", profile: str = "LC", rate: int = 44100, channels: int = 2, index: int = 1) -> StreamInfo:
    return StreamInfo(index, "audio", codec, None, None, None, rate, channels, None, None, None, profile=profile)


def test_subtitles_are_embedded_by_the_app_only_with_the_option() -> None:
    on, off = (args_for(prefer_h264=v, subtitles=True) for v in (True, False))
    assert "--write-subs" in on and after(on, "--sub-langs") == "vi,en" and "--embed-subs" not in on
    assert "--embed-subs" in off


def sub(codec: str, index: int) -> StreamInfo:
    return StreamInfo(index, "subtitle", codec, None, None, None, None, None, None, None, "vie")


def media(*streams: StreamInfo, name: str = "a (H.264).mp4", fmt: str = "mov,mp4,m4a,3gp,3g2,mj2") -> FileInfo:
    return FileInfo(Path(name), 10.0, 1000, fmt, None, list(streams))


@pytest.mark.parametrize(
    ("info", "fast", "expected"),
    [
        (media(video(), audio()), True, (True, True, True)),
        (media(video()), True, (True, True, True)),  # no audio is fine
        (media(video(), audio(profile="HE-AAC")), True, (True, False, True)),
        (media(video(), audio(profile="")), True, (True, False, True)),
        (media(video(), audio(), audio("opus", "", index=2)), True, (True, False, True)),
        (media(video("vp9", tag="vp09"), audio("opus", "")), True, (False, False, False)),
        (media(video("hevc", tag="hvc1"), audio()), True, (False, True, False)),
        (media(video(pix_fmt="yuv420p10le"), audio()), True, (False, True, True)),
        (media(video(pix_fmt="yuvj420p"), audio()), True, (False, True, True)),
        (media(video(w=641), audio()), True, (False, True, True)),
        (media(video(), audio()), False, (True, True, False)),
        (media(video(), audio(), name="a.mkv", fmt="matroska,webm"), True, (True, True, False)),
        (media(video(), audio(), fmt="mpegts"), True, (True, True, False)),  # wrong extension
        # the cover picture is neither the main video nor a reason to convert
        (media(video("mjpeg", "yuvj444p", 301, 301, "", 0, True), video(index=1), audio(index=2)), True,
         (True, True, True)),
        (media(audio("opus", ""), video("mjpeg", cover=True, index=1)), True, (True, True, True)),
    ],
)
def test_check(info: FileInfo, fast: bool, expected: tuple[bool, bool, bool]) -> None:
    assert dataclasses.astuple(h264.check(info, fast)) == expected


def ffargs(info: FileInfo, fast: bool = True) -> list[str]:
    return h264.build_args(info, h264.check(info, fast), ffmpeg=Path("ff"), output_path=Path("t.mp4"))


def maps(args: list[str]) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args) if a == "-map"]


def test_args_he_aac_copies_the_picture() -> None:
    a = ffargs(media(video(), audio(profile="HE-AAC")))
    assert after(a, "-c:v:0") == "copy" and after(a, "-c:a") == "aac" and after(a, "-b:a:0") == "192k"
    assert "libx264" not in a and "-filter:v:0" not in a
    assert after(a, "-movflags") == "+faststart" and a[-1] == "t.mp4"


def test_args_vp9_with_good_audio_copies_the_sound() -> None:
    a = ffargs(media(video("vp9", tag="vp09"), audio()))
    assert after(a, "-c:v:0") == "libx264" and after(a, "-c:a") == "copy"
    assert after(a, "-filter:v:0") == "scale=out_range=tv,format=yuv420p"
    assert "-r" not in a and after(a, "-fps_mode:v:0") == "vfr"  # frame rate kept
    assert after(a, "-tag:v:0") == "avc1"


def test_args_odd_size_is_cropped_to_even() -> None:
    a = ffargs(media(video("vp9", w=641, h=361)))
    assert after(a, "-filter:v:0").startswith("crop=trunc(iw/2)*2:trunc(ih/2)*2")
    assert "-c:a" not in a  # no audio


def test_args_index_at_the_end_only_remuxes() -> None:
    a = ffargs(media(video(), audio()), fast=False)
    assert after(a, "-c:v:0") == "copy" and after(a, "-c:a") == "copy"


def test_args_cover_and_subtitles() -> None:
    info = media(video("mjpeg", cover=True, index=0), video("vp9", index=1), audio("opus", "", 48000, index=2),
                 sub("webvtt", 3), sub("hdmv_pgs_subtitle", 4), sub("mov_text", 5),
                 video("webp", cover=True, index=6))
    a = ffargs(info)
    assert maps(a) == ["0:1", "0:0", "0:2", "0:3", "0:5"]  # real video first; no bitmap subs, no webp cover
    assert after(a, "-c:v:0") == "libx264"
    assert after(a, "-c:v:1") == "copy" and after(a, "-disposition:v:1") == "attached_pic"
    assert after(a, "-c:s:0") == "mov_text" and after(a, "-c:s:1") == "copy"


def picture(codec: str = "mjpeg") -> FileInfo:
    return media(video(codec, "", 300, 200, ""), name="pic", fmt="jpeg_pipe")


def test_args_new_cover() -> None:
    info = media(video(), audio(), sub("mov_text", 2))
    ok = h264.Check(True, True, True)
    a = h264.build_args(info, ok, ffmpeg=Path("ff"), output_path=Path("t.mp4"), cover=picture())
    assert [a[i + 1] for i, x in enumerate(a) if x == "-i"] == [info.path.name, "pic"]
    assert maps(a) == ["0:0", "0:1", "0:2", "1:0"]
    assert after(a, "-c:v:0") == after(a, "-c:v:1") == after(a, "-c:a") == "copy"
    assert after(a, "-disposition:v:1") == "attached_pic"
    webp = h264.build_args(info, ok, ffmpeg=Path("ff"), output_path=Path("t.mp4"), cover=picture("webp"))
    assert after(webp, "-c:v:1") == "mjpeg" and after(webp, "-filter:v:1").startswith("select=eq(n\\,0)")
    # a cover already in the file wins
    has = media(video(), audio(), video("png", cover=True, index=2))
    b = h264.build_args(has, ok, ffmpeg=Path("ff"), output_path=Path("t.mp4"), cover=picture())
    assert b.count("-i") == 1 and maps(b) == ["0:0", "0:2", "0:1"]


def test_args_audio_rate_and_surround() -> None:
    a = ffargs(media(video(), audio("flac", "", 192000), audio("opus", "", 48000, 6, index=2)))
    assert after(a, "-ar:a:0") == "48000" and "-ar:a:1" not in a
    assert after(a, "-b:a:1") == "384k"


def _box(name: bytes, size: int = 16) -> bytes:
    return size.to_bytes(4, "big") + name + b"\0" * (size - 8)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (_box(b"ftyp") + _box(b"moov") + _box(b"mdat"), True),
        (_box(b"ftyp") + _box(b"moov") + _box(b"mdat", 8).replace(b"\0\0\0\x08", b"\0\0\0\0"), True),  # to EOF
        (_box(b"moov") + b"\0\0\0\x01mdat" + (24).to_bytes(8, "big") + b"\0" * 8, True),  # 64-bit size
        (_box(b"ftyp") + _box(b"mdat") + _box(b"moov"), False),
        (_box(b"moov") + _box(b"moof") + _box(b"mdat"), False),  # fragmented
        (b"\x1aE\xdf\xa3 not an mp4 file", False),
        (b"", False),
    ],
)
def test_is_fast_start(tmp_path: Path, data: bytes, expected: bool) -> None:
    f = tmp_path / "x.mp4"
    f.write_bytes(data)
    assert h264.is_fast_start(f) is expected
    assert h264.is_fast_start(tmp_path / "missing.mp4") is False


# ---- make_shareable / DownloadJob without engines ------------------------------------------------

GOOD = (video(), audio())
BAD = (video("vp9", tag="vp09"), audio("opus", ""))


class Rig:
    """Fake engines: a file's content decides what ffprobe "sees"; ffmpeg writes ``result``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
        self.folder = folder
        self.result: bytes | None = b"good"
        self.rc = 0
        self.stderr: list[str] = []
        self.ran: list[list[str]] = []
        self.during: Any = None  # called while "ffmpeg" runs
        monkeypatch.setattr(engines, "find", lambda name: Path(f"{name}.exe"))
        monkeypatch.setattr(dl, "_engine_paths", lambda: (EXE, FFDIR, DENO))
        monkeypatch.setattr(h264, "probe_in_job", self.probe)
        monkeypatch.setattr(h264, "run_ffmpeg_in_job", self.ffmpeg)
        monkeypatch.setattr(h264, "is_fast_start", lambda p: True)

    def probe(self, job: dl.JobBase, path: Path) -> FileInfo:
        data = path.read_bytes()
        if data == b"jpeg":
            return FileInfo(path, None, 4, "jpeg_pipe", None, [video("mjpeg", "", 300, 200, "")])
        if data.startswith(b"WEBVTT"):
            return FileInfo(path, 2.0, len(data), "webvtt", None, [sub("webvtt", 0)])
        if data == b"broken":
            raise cv.ConvertError(errors.PROBE_FAILED, "bad", name=path.name)
        streams = GOOD if data.startswith(b"good") else BAD
        fmt = "mov,mp4,m4a,3gp,3g2,mj2" if path.suffix == ".mp4" else "matroska,webm"
        streams = tuple(dataclasses.replace(s, duration=1.0 if data == b"good short" else 10.0) for s in streams)
        if data.startswith(b"good other size"):
            streams = (dataclasses.replace(streams[0], width=640, height=360), *streams[1:])
        return FileInfo(path, 10.0, len(data), fmt, None, list(streams))

    def ffmpeg(self, job: dl.JobBase, args: list[str], duration: float | None, on_progress: Any,
               interval: float = 0.2) -> int:
        self.ran.append(args)
        job._emit_log("$ ffmpeg")
        for line in self.stderr:
            job._emit_log(line)
        on_progress(50.0, "2x", "00:05")
        if self.result is not None:
            Path(args[-1]).write_bytes(self.result)
        if self.during:
            self.during(job)
        return self.rc

    def job(self, monkeypatch: pytest.MonkeyPatch, lines: list[str], rc: int = 0, **kw: Any) -> "Outcome":
        def fake_run(job: dl.DownloadJob, args: list[str]) -> int:
            tracker = dl._ProgressTracker()
            for line in lines:
                job._emit_log(line)
                job._handle_line(line, tracker)
            return rc

        monkeypatch.setattr(dl.DownloadJob, "_run_ytdlp", fake_run)
        kw.setdefault("prefer_h264", True)
        kw.setdefault("ticket", "plain")
        return Outcome(dl.DownloadJob("j", dl.DownloadOptions(url=URL, output_dir=self.folder, **kw)))

    def names(self) -> list[str]:
        return sorted(p.name for p in self.folder.iterdir())


class Outcome:
    def __init__(self, job: dl.DownloadJob) -> None:
        self.job = job
        self.done: list[str] = []
        self.statuses: list[str] = []
        self.pct: list[float] = []
        self.cancelled: list[bool] = []
        job.finished.connect(self.done.append)
        job.status_changed.connect(self.statuses.append)
        job.progress.connect(lambda p, s, e: self.pct.append(p))
        job.cancelled.connect(lambda: self.cancelled.append(True))
        job.run()


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Rig:
    folder = tmp_path / "out"
    folder.mkdir()
    return Rig(monkeypatch, folder)


def written(path: Path, data: bytes = b"vp9") -> list[str]:
    """Log lines of a file this job downloads."""
    path.write_bytes(data)
    return [f"[download] Destination: {path}", f"MATFILE|{path}"]


def existing(path: Path, data: bytes = b"vp9") -> list[str]:
    path.write_bytes(data)
    return [f"[download] {path} has already been downloaded", f"MATFILE|{path}"]


def test_job_converts_in_place(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    f = rig.folder / "A (H.264).mp4"
    o = rig.job(monkeypatch, written(f))
    assert o.done == [str(f)] and f.read_bytes() == b"good" and rig.names() == [f.name]
    assert o.statuses[-2:] == ["download.status.converting_h264", "download.status.done"]
    assert o.pct == [87.5, 100.0]  # after the download share: never back to 0


def test_job_leaves_a_good_file_alone(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    f = rig.folder / "A (H.264).mp4"
    o = rig.job(monkeypatch, written(f, b"good original"))
    assert o.done == [str(f)] and f.read_bytes() == b"good original" and not rig.ran
    assert "download.status.converting_h264" not in o.statuses


def test_option_off_never_probes_or_converts(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    for kw in ({"prefer_h264": False}, {"prefer_h264": True, "mode": "audio"}):
        f = rig.folder / "A.mp4"
        o = rig.job(monkeypatch, written(f), **kw)
        assert o.done == [str(f)] and f.read_bytes() == b"vp9" and not rig.ran and o.pct == [100.0]
        assert o.job._download_share == 1.0


def test_job_merged_and_relative_names_count_as_written(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    f = rig.folder / "A (H.264).mp4"
    f.write_bytes(b"vp9")
    lines = [f"[download] {rig.folder / 'A (H.264).f137.mp4'} has already been downloaded",
             f'[Merger] Merging formats into "{f.name}"', f"MATFILE|{f}"]
    o = rig.job(monkeypatch, lines)
    assert o.done == [str(f)] and f.read_bytes() == b"good"


def test_a_title_cannot_name_files_outside_the_folder(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """yt-dlp prints titles as they are: with line breaks in it, one can look like lines about finished files."""
    other = rig.folder.parent / "mine"
    other.mkdir()
    lines = written(rig.folder / "A (H.264).webm")
    for name in ("holiday.mp4", "holiday.webm"):  # would be replaced / converted, then removed
        lines += written(other / name)
    (other / "photo.jpg").write_bytes(b"photo")  # would be removed at the end, as a cover picture
    lines.append(f"[info] Writing video thumbnail 0 to: {other / 'photo.jpg'}")
    o = rig.job(monkeypatch, lines, embed_thumbnail=True)
    assert {p.name: p.read_bytes() for p in other.iterdir()} == {
        "holiday.mp4": b"vp9", "holiday.webm": b"vp9", "photo.jpg": b"photo"}
    assert o.done == [str(rig.folder / "A (H.264).mp4")] and rig.names() == ["A (H.264).mp4"]
    assert not any(str(other) in a for args in rig.ran for a in args)


def test_job_webm_becomes_mp4(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    o = rig.job(monkeypatch, written(rig.folder / "A (H.264).webm"))
    assert o.done == [str(rig.folder / "A (H.264).mp4")] and rig.names() == ["A (H.264).mp4"]


def test_job_webm_never_overwrites_an_older_mp4(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    (rig.folder / "A (H.264).mp4").write_bytes(b"older")
    o = rig.job(monkeypatch, written(rig.folder / "A (H.264).webm"))
    assert o.done == [str(rig.folder / "A (H.264) (1).mp4")]
    assert (rig.folder / "A (H.264).mp4").read_bytes() == b"older"


def test_existing_file_is_never_changed(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    f = rig.folder / "A (H.264).mp4"
    o = rig.job(monkeypatch, existing(f))
    assert f.read_bytes() == b"vp9" and o.done == [str(rig.folder / "A (H.264) (1).mp4")]
    assert rig.names() == ["A (H.264) (1).mp4", "A (H.264).mp4"]
    # an existing file that is already fine is simply reported
    g = rig.folder / "B (H.264).mp4"
    assert rig.job(monkeypatch, existing(g, b"good old")).done == [str(g)] and g.read_bytes() == b"good old"


def test_existing_file_survives_a_failure(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.rc = 1
    f = rig.folder / "A (H.264).mp4"
    o = rig.job(monkeypatch, existing(f))
    assert o.job.state == "failed" and rig.names() == [f.name] and f.read_bytes() == b"vp9"


@pytest.mark.parametrize(
    ("rc", "result", "stderr", "key"),
    [
        (1, b"half", ["Error while decoding"], errors.H264_FAILED),
        (1, b"half", ["No space left on device"], errors.DISK_FULL),
        (0, None, [], errors.H264_FAILED),
        (0, b"vp9 again", [], errors.H264_FAILED),  # ffmpeg "succeeded" but the result is wrong
        (0, b"good short", [], errors.H264_FAILED),  # truncated
        (0, b"broken", [], errors.H264_FAILED),  # result cannot even be read
    ],
)
def test_failure_keeps_the_download(rig: Rig, monkeypatch: pytest.MonkeyPatch, rc: int, result: bytes | None,
                                    stderr: list[str], key: str) -> None:
    rig.rc, rig.result, rig.stderr = rc, result, stderr
    f = rig.folder / "A (H.264).mp4"
    # a yt-dlp line must not be mistaken for the reason ffmpeg failed
    o = rig.job(monkeypatch, ["WARNING: no space left on device (old)", *written(f)])
    assert o.job.state == "failed" and not o.done
    assert f.read_bytes() == b"vp9" and rig.names() == [f.name]
    assert o.job.error_key == key
    if key == errors.H264_FAILED:
        assert o.job.error_params == {"name": f.name}


def thumb_line(path: Path, data: bytes = b"jpeg") -> str:
    path.write_bytes(data)
    return f"[info] Writing video thumbnail 0 to: {path}"


def test_cover_is_embedded_and_picture_removed(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    f, g = rig.folder / "A (H.264).webm", rig.folder / "B (H.264).mp4"
    lines = [thumb_line(rig.folder / "A (H.264).jpg"), *written(f),
             "[download] Downloading item 2 of 2", *written(g, b"good b")]  # B has no picture
    o = rig.job(monkeypatch, lines, embed_thumbnail=True)
    assert o.job.state == "done" and rig.names() == ["A (H.264).mp4", "B (H.264).mp4"]
    assert len(rig.ran) == 1 and rig.ran[0].count("-i") == 2
    assert not list((dl.paths.temp_dir()).glob("cover-*"))


def test_cover_alone_is_a_reason_to_remux_but_only_our_file(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    f, g = rig.folder / "A (H.264).mp4", rig.folder / "B (H.264).mp4"
    rig.job(monkeypatch, [thumb_line(rig.folder / "A (H.264).jpg"), *written(f, b"good a")], embed_thumbnail=True)
    assert len(rig.ran) == 1 and f.read_bytes() == b"good"
    o = rig.job(monkeypatch, [thumb_line(rig.folder / "B (H.264).jpg"), *existing(g, b"good old")], embed_thumbnail=True)
    assert len(rig.ran) == 1 and g.read_bytes() == b"good old" and o.done == [str(g)]
    assert rig.names() == [f.name, g.name]


def test_unusable_picture_does_not_fail_the_download(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    f = rig.folder / "A (H.264).mp4"
    o = rig.job(monkeypatch, [thumb_line(rig.folder / "A.jpg", b"broken"), *written(f, b"good a")], embed_thumbnail=True)
    assert o.done == [str(f)] and f.read_bytes() == b"good a" and not rig.ran and rig.names() == [f.name]


@pytest.mark.parametrize("content", [b"vp9", b"good"])
def test_forged_lines_do_not_touch_older_files(rig: Rig, monkeypatch: pytest.MonkeyPatch, content: bytes) -> None:
    """A title with line breaks can print any line. The files it names were in the folder before the download."""
    film, holiday, photo = (rig.folder / n for n in ("Film.mp4", "holiday.mp4", "photo.jpg"))
    holiday.write_bytes(content)
    photo.write_bytes(b"jpeg")

    def fake_run(job: dl.DownloadJob, args: list[str]) -> int:
        job._started_at = time.time() + 0.2  # everything above is older
        tracker = dl._ProgressTracker()
        for line in (f"[download] Destination: {holiday}", f"[info] Writing video thumbnail 0 to: {photo}",
                     f'[Merger] Merging formats into "{holiday}"', f"MATFILE|{holiday}", f"[download] Destination: {film}"):
            job._handle_line(line, tracker)
        film.write_bytes(b"vp9")
        job._handle_line(f"MATFILE|{film}", tracker)
        return 0

    monkeypatch.setattr(dl.DownloadJob, "_run_ytdlp", fake_run)
    job = Outcome(dl.DownloadJob("j", dl.DownloadOptions(url=URL, output_dir=rig.folder, prefer_h264=True, ticket="plain"))).job
    assert (holiday.read_bytes(), photo.read_bytes(), film.read_bytes()) == (content, b"jpeg", b"good")
    # at most it gets a copy that can be shared, next to it
    copies = [n for n in rig.names() if n not in ("Film.mp4", "holiday.mp4", "photo.jpg")]
    assert job.state == "done" and len(copies) == (content == b"vp9") and str(film) in job.output_paths


def test_picture_that_was_already_there_is_kept(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    mine = rig.folder / "A (H.264).jpg"
    mine.write_bytes(b"jpeg")
    o = rig.job(monkeypatch, ["[info] Video thumbnail 0 is already present", *written(rig.folder / "A (H.264).mp4")],
                embed_thumbnail=True)
    assert o.job.state == "done" and mine.read_bytes() == b"jpeg"


@pytest.mark.parametrize("how", ["cancel", "fail"])
def test_pictures_removed_after_cancel_or_failure(rig: Rig, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    if how == "cancel":
        rig.during = lambda job: job.cancel()
    else:
        rig.rc = 1
    f = rig.folder / "A (H.264).mp4"
    rig.job(monkeypatch, [thumb_line(rig.folder / "A (H.264).jpg"), *written(f)], embed_thumbnail=True)
    assert rig.names() == [f.name] and f.read_bytes() == b"vp9"
    assert not list((dl.paths.temp_dir()).glob("cover-*"))


def test_file_open_in_a_player_keeps_the_result_under_a_new_name(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(h264.time, "sleep", lambda s: None)

    def locked(src: object, dst: object) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(h264.os, "replace", locked)
    f = rig.folder / "A (H.264).mp4"
    o = rig.job(monkeypatch, written(f))
    new = rig.folder / "A (H.264) (1).mp4"
    assert o.done == [str(new)] and o.job.output_paths == [str(new)]
    assert f.read_bytes() == b"vp9" and new.read_bytes() == b"good" and rig.names() == [new.name, f.name]
    # next time the finished copy is found, nothing is encoded again
    assert rig.job(monkeypatch, existing(f)).done == [str(new)] and len(rig.ran) == 1


def test_name_taken_while_encoding(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    taken = rig.folder / "A (H.264).mp4"
    rig.during = lambda job: taken.write_bytes(b"someone else")
    o = rig.job(monkeypatch, written(rig.folder / "A (H.264).webm"))
    assert o.done == [str(rig.folder / "A (H.264) (1).mp4")] and taken.read_bytes() == b"someone else"
    assert rig.names() == ["A (H.264) (1).mp4", "A (H.264).mp4"] and not cv._reserved


def test_earlier_result_is_reused(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    ready = rig.folder / "A (H.264).mp4"
    # WebM / MKV source downloaded again: the copy is dropped like after a conversion
    for ext in ("webm", "mkv"):
        o = rig.job(monkeypatch, written(rig.folder / f"A (H.264).{ext}"))
        assert o.done == [str(ready)] and rig.names() == [ready.name]
    assert len(rig.ran) == 1
    old = rig.folder / "B (H.264).mp4"  # a file from before the job
    for _ in range(3):
        o = rig.job(monkeypatch, existing(old))
    assert o.done == [str(rig.folder / "B (H.264) (1).mp4")] and len(rig.ran) == 2
    assert rig.names() == [ready.name, "B (H.264) (1).mp4", old.name] and old.read_bytes() == b"vp9"


@pytest.mark.parametrize(("template", "has_id"), [
    ("", True), ("%(title).80s [%(id)s].%(ext)s", True), ("%(id)s/%(title)s.%(ext)s", True),
    ("%(title)s.%(ext)s", False), ("%(title)s %%(id)s.%(ext)s", False), ("%(title)s %(id).5s.%(ext)s", False),
])
def test_same_name_is_the_same_video_only_with_the_id(rig: Rig, monkeypatch: pytest.MonkeyPatch, template: str,
                                                      has_id: bool) -> None:
    first, second = rig.folder / "A (H.264).mp4", rig.folder / "A (H.264) (1).mp4"
    for _ in range(2):  # without the id the second one may be another video of the same size and length
        o = rig.job(monkeypatch, written(rig.folder / "A (H.264).webm"), filename_template=template)
    assert o.done == [str(first if has_id else second)] and len(rig.ran) == (1 if has_id else 2)
    assert rig.names() == sorted([first.name] if has_id else [first.name, second.name])


@pytest.mark.parametrize("data", [b"vp9", b"good short", b"good other size", b"broken"])
def test_a_different_earlier_file_is_not_reused(rig: Rig, monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    other = rig.folder / "A (H.264).mp4"
    other.write_bytes(data)
    o = rig.job(monkeypatch, written(rig.folder / "A (H.264).webm"))
    assert o.done == [str(rig.folder / "A (H.264) (1).mp4")] and other.read_bytes() == data and len(rig.ran) == 1


def subs_line(path: Path) -> str:
    path.write_bytes(b"WEBVTT")
    return f"[info] Writing video subtitles to: {path}"


def test_subtitles_go_only_into_files_of_this_job(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    f, g = rig.folder / "A (H.264).mp4", rig.folder / "B (H.264).mp4"
    (rig.folder / "A (H.264).en-US.vtt").write_bytes(b"WEBVTT")
    bad = rig.folder / "A (H.264).fr.json3"
    lines = [subs_line(rig.folder / "A (H.264).vi.vtt"), "[info] Video subtitle en-US.vtt is already present",
             f"[info] Writing video subtitles to: {bad}", *written(f, b"good a")]
    bad.write_bytes(b"broken")
    o = rig.job(monkeypatch, [*lines, subs_line(rig.folder / "B (H.264).vi.vtt"), *existing(g, b"good old")],
                subtitles=True)
    assert o.job.state == "done" and g.read_bytes() == b"good old" and f.read_bytes() == b"good"
    assert len(rig.ran) == 1
    a = rig.ran[0]
    assert maps(a) == ["0:0", "0:1", "1:0", "2:0"] and after(a, "-c:v:0") == "copy"
    assert after(a, "-metadata:s:s:0") == "language=vie" and after(a, "-metadata:s:s:1") == "language=eng"
    # the files stay next to the video, as without the option
    assert len([n for n in rig.names() if not n.endswith(".mp4")]) == 4


def test_engine_that_cannot_start_fails_one_file_only(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b, c = (rig.folder / f"{n} (H.264).mp4" for n in "ABC")
    probe, ffmpeg = rig.probe, rig.ffmpeg

    def no_probe(job: dl.JobBase, path: Path) -> FileInfo:
        if path == a:
            raise OSError(5, "access denied")
        return probe(job, path)

    def no_ffmpeg(job: dl.JobBase, args: list[str], *rest: Any) -> int:
        if str(b) in args:
            raise OSError(5, "access denied")
        return ffmpeg(job, args, *rest)

    monkeypatch.setattr(h264, "probe_in_job", no_probe)
    monkeypatch.setattr(h264, "run_ffmpeg_in_job", no_ffmpeg)
    o = rig.job(monkeypatch, [*written(a), *written(b), *written(c)], playlist=True)
    assert c.read_bytes() == b"good" and a.read_bytes() == b.read_bytes() == b"vp9"
    assert o.job.error_key == errors.H264_FAILED and o.job.error_params == {"name": f"{a.name} (+1)"}
    assert o.job.conversion_failed


def test_missing_engine_name_gets_no_count(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    f, g = rig.folder / "A (H.264).mp4", rig.folder / "B (H.264).mp4"
    lines = [*written(f), *written(g)]
    monkeypatch.setattr(engines, "find", lambda name: None if name == "ffmpeg" else Path(name))
    o = rig.job(monkeypatch, lines, playlist=True)
    assert o.job.error_key == errors.ENGINE_MISSING and o.job.error_params == {"name": "ffmpeg"}


def test_conversion_failed_flag(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tells the UI that the download is there whatever the error key says."""
    f = rig.folder / "A (H.264).mp4"
    rig.rc, rig.stderr = 1, ["No space left on device"]
    o = rig.job(monkeypatch, written(f))
    assert o.job.error_key == errors.DISK_FULL and o.job.conversion_failed and o.job.output_path == f
    o = rig.job(monkeypatch, ["ERROR: [x] 1: This video is private"], rc=1)
    assert o.job.state == "failed" and not o.job.conversion_failed


def test_waiting_for_the_same_file_can_be_cancelled(rig: Rig) -> None:
    import threading

    f = rig.folder / "A (H.264).mp4"
    f.write_bytes(b"vp9")
    waiting = dl.JobBase("w", None)
    seen: list[str] = []

    def wait() -> None:
        try:
            h264.make_shareable(waiting, f, created_by_job=True, on_progress=lambda *a: None)
        except errors.MatError as exc:
            seen.append(exc.key)

    with h264._exclusive(dl.JobBase("x", None), Path(str(f).upper())):  # same file, other spelling
        t = threading.Thread(target=wait)
        t.start()
        t.join(0.5)
        assert t.is_alive() and not rig.ran
        waiting.cancel()
        t.join(5)
    assert seen == [errors.CANCELLED] and f.read_bytes() == b"vp9"


@pytest.mark.parametrize(("before", "after_", "short"), [
    ((10, 10, 30), (10, 10, 10), False),  # only the subtitles ran longer
    ((10, 10, 10), (7, 10, 10), True),
    ((10, 10, 10), (10, 7, 10), True),
    ((None, None, 10), (10, 10, 10), False),
    ((None, None, 10), (7, 7, 7), True),
])
def test_too_short_looks_at_picture_and_sound(before: tuple, after_: tuple, short: bool) -> None:
    def info(v: float | None, a: float | None, total: float) -> FileInfo:
        m = media(dataclasses.replace(video(), duration=v), dataclasses.replace(audio(), duration=a), sub("mov_text", 2))
        return dataclasses.replace(m, duration=float(total))

    assert h264._too_short(info(*before), info(*after_)) is short


def test_stream_duration_from_matroska_tag() -> None:
    info = cv.parse_file_info({"streams": [
        {"codec_type": "video", "tags": {"DURATION": "00:01:02.500000000"}}, {"codec_type": "audio", "duration": "3.5"},
        {"codec_type": "audio", "tags": {"DURATION": "x"}},
        # the tag is the end of the track, not its length
        {"codec_type": "audio", "start_time": "2.5", "tags": {"DURATION": "00:00:12.500000000"}},
        {"codec_type": "audio", "start_time": "-0.007", "tags": {"DURATION": "00:00:10.000000000"}}],
        "format": {"start_time": "2.5", "duration": "12.5"}}, Path("a.mkv"))
    assert [s.duration for s in info.streams] == [62.5, 3.5, None, 10.0, 10.0]
    assert (info.duration, info.start_time) == (12.5, 2.5)


def test_cancel_while_converting(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.during = lambda job: job.cancel()
    f = rig.folder / "A (H.264).mp4"
    o = rig.job(monkeypatch, written(f))
    assert o.job.state == "cancelled" and o.cancelled == [True] and not o.done
    assert rig.names() == [f.name] and f.read_bytes() == b"vp9"


def test_playlist_converts_every_file_once(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b, c = (rig.folder / f"{n} (H.264).mp4" for n in "ABC")
    lines = [*written(a), *written(b, b"good b"), *written(c),
             f"[download] {a} has already been downloaded", f"MATFILE|{a}"]  # same video listed twice
    o = rig.job(monkeypatch, lines, playlist=True)
    assert len(rig.ran) == 2 and [p.read_bytes() for p in (a, b, c)] == [b"good", b"good b", b"good"]
    assert o.job.output_paths == [str(a), str(b), str(c), str(a)] and o.done == [str(a)]
    assert o.pct == sorted(o.pct) and 75.0 < o.pct[0] < o.pct[-1] == 100.0


def test_playlist_failure_converts_the_rest_and_is_reported(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b, c = (rig.folder / f"{n} (H.264).mp4" for n in "ABC")
    o = rig.job(monkeypatch, [*written(a, b"broken"), *written(b), *written(c, b"broken")], playlist=True)
    assert b.read_bytes() == b"good" and a.read_bytes() == c.read_bytes() == b"broken"
    assert o.job.state == "failed" and o.job.error_key == errors.H264_FAILED
    assert o.job.error_params == {"name": f"{a.name} (+1)"}


def test_download_error_is_reported_before_a_conversion_error(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A post with several videos: one failed to download, the others are still converted."""
    f = rig.folder / "A (H.264).mp4"
    o = rig.job(monkeypatch, [*written(f), "ERROR: [x] 2: This video is private"], rc=1)
    assert f.read_bytes() == b"good" and o.job.error_key == errors.PRIVATE_VIDEO


def test_missing_ffprobe_is_reported_before_the_download(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engines, "find", lambda name: None)
    o = rig.job(monkeypatch, written(rig.folder / "A.mp4"))
    assert o.job.error_key == errors.ENGINE_MISSING and o.job.error_params == {"name": "ffprobe"}
    assert not o.job.output_paths


def test_download_part_of_the_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    class Tree:
        def __init__(self, args: list[str], **kw: Any) -> None:
            self.proc = type("P", (), {"stdout": io.BytesIO(b"MAT|50|100|1|1|downloading\nMAT|100|100|1|0|finished\n")})()

        def wait(self) -> int:
            return 0

        def close(self) -> None:
            pass

        kill = close

    monkeypatch.setattr(dl, "ProcessTree", Tree)
    for on, expected in ((False, [50.0, 100.0]), (True, [37.5, 75.0])):
        job = dl.DownloadJob("p", dl.DownloadOptions(url=URL, prefer_h264=on))
        job.PROGRESS_INTERVAL = 0
        seen: list[float] = []
        job.progress.connect(lambda p, s, e: seen.append(p))
        job._run_ytdlp(["x"])
        assert seen == expected


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_texts(resources: Path, lang: str) -> None:
    texts = json.loads((resources / "i18n" / f"{lang}.json").read_text("utf-8"))
    assert "H.264" in texts[dl.STATUS_CONVERTING_H264]
    assert "{name}" in texts[errors.H264_FAILED]


# ---- real ffmpeg (skipped without engines) --------------------------------------------------------

needs_ffmpeg = pytest.mark.skipif(
    engines.find("ffmpeg") is None or engines.find("ffprobe") is None, reason="ffmpeg/ffprobe not available"
)


def _clip(out: Path, *args: str) -> Path:
    subprocess.run(
        [str(engines.find("ffmpeg")), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=2",
         "-f", "lavfi", "-i", "sine=440:d=2", *args, str(out)],
        check=True, capture_output=True, **engines.popen_kwargs(),
    )
    return out


@needs_ffmpeg
def test_real_vp9_odd_size_webm(tmp_path: Path) -> None:
    src = _clip(tmp_path / "v (H.264).webm", "-vf", "scale=321:181,format=yuv420p", "-c:v", "libvpx-vp9", "-deadline", "realtime",
                "-cpu-used", "8", "-c:a", "libopus")
    source = cv.probe_file(src)
    assert (source.width, source.height) == (321, 181)  # testsrc2 itself rounds odd sizes
    pct: list[float] = []
    out = h264.make_shareable(dl.JobBase("r", None), src, created_by_job=True, on_progress=lambda p, s, e: pct.append(p))
    info = cv.probe_file(out)
    assert out == tmp_path / "v (H.264).mp4" and not src.exists() and not list(tmp_path.glob("*mat-part*"))
    assert h264.check(info, h264.is_fast_start(out)).ok
    assert (info.width, info.height, info.video and info.video.fps) == (320, 180, 25.0)
    assert info.duration is not None and abs(info.duration - 2.0) < 0.2 and pct[-1] == 100.0


@needs_ffmpeg
def test_real_wrong_audio_keeps_every_video_packet(tmp_path: Path) -> None:
    src = _clip(tmp_path / "v.mp4", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset",
                "ultrafast", "-c:a", "libopus", "-movflags", "+faststart")

    def packets(p: Path) -> bytes:
        return subprocess.run(
            [str(engines.find("ffmpeg")), "-v", "error", "-i", str(p), "-map", "0:v", "-c", "copy", "-f", "md5", "-"],
            check=True, capture_output=True, **engines.popen_kwargs()).stdout

    before = packets(src)
    assert h264.make_shareable(dl.JobBase("r", None), src, created_by_job=True, on_progress=lambda *a: None) == src
    assert packets(src) == before
    assert h264.check(cv.probe_file(src), h264.is_fast_start(src)).ok


@needs_ffmpeg
@pytest.mark.parametrize("ext", ["jpg", "webp", "gif"])
@pytest.mark.parametrize("compliant", [True, False])
def test_real_cover(tmp_path: Path, ext: str, compliant: bool) -> None:
    codecs = (["-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-movflags", "+faststart"] if compliant else
              ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus"])
    src = _clip(tmp_path / f"v 100%03d (H.264).{'mp4' if compliant else 'webm'}", "-pix_fmt", "yuv420p", *codecs)
    made = _clip(tmp_path / f"p.{ext}", "-map", "0:v", "-t", "0.2" if ext == "gif" else "0.04")  # gif: 5 frames
    # sites also serve webp as .jpg
    pic = made.rename(tmp_path / f"v 100%03d (H.264).{'jpg' if ext == 'webp' else ext}")
    out = h264.make_shareable(dl.JobBase("r", None), src, created_by_job=True, on_progress=lambda *a: None, cover=pic)
    info = cv.probe_file(out)
    assert h264.check(info, h264.is_fast_start(out)).ok and info.duration is not None and abs(info.duration - 2) < 0.2
    assert [(s.codec, s.width, s.height) for s in info.streams if s.attached_pic] == [("mjpeg", 320, 180)]
    assert not list(dl.paths.temp_dir().glob("cover-*"))


@needs_ffmpeg
@pytest.mark.parametrize("delay", [0.0, 0.8])
@pytest.mark.parametrize("ext", ["mp4", "webm"])
def test_real_two_jobs_on_one_file(tmp_path: Path, delay: float, ext: str) -> None:
    import threading
    import time

    src = _clip(tmp_path / f"v (H.264).{ext}", "-vf", "scale=1280:720,format=yuv420p", "-c:v", "libvpx-vp9", "-deadline",
                "realtime", "-cpu-used", "8", "-c:a", "libopus")
    results: list[object] = []
    encodes: list[str] = []

    def work(wait: float) -> None:
        time.sleep(wait)
        job = dl.JobBase("r", None)
        job.log_line.connect(lambda line: encodes.append(line) if "libx264" in line and line.startswith("$") else None,
                             Qt.ConnectionType.DirectConnection)
        try:
            results.append(h264.make_shareable(job, src, created_by_job=True, on_progress=lambda *a: None))
        except Exception as exc:  # noqa: BLE001
            results.append(exc)

    threads = [threading.Thread(target=work, args=(d,)) for d in (0.0, delay)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    out = tmp_path / "v (H.264).mp4"
    assert results == [out, out] and len(encodes) == 1
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == [out.name]
    assert h264.check(cv.probe_file(out), h264.is_fast_start(out)).ok


@needs_ffmpeg
def test_real_subtitles_longer_than_the_video(tmp_path: Path) -> None:
    src = _clip(tmp_path / "v (H.264).mkv", "-pix_fmt", "yuv420p", "-c:v", "libvpx", "-deadline", "realtime",
                "-cpu-used", "8", "-c:a", "libvorbis")
    vtt = tmp_path / "v (H.264).vi.vtt"
    vtt.write_text("WEBVTT\n\n00:00.500 --> 00:01.000\nXin chào\n\n00:08.000 --> 00:09.000\nhết\n", "utf-8")
    out = h264.make_shareable(dl.JobBase("r", None), src, created_by_job=True, on_progress=lambda *a: None,
                              subtitles=[vtt])
    info = cv.probe_file(out)
    assert h264.check(info, h264.is_fast_start(out)).ok and vtt.exists() and not src.exists()
    assert [(s.codec, s.language) for s in info.streams if s.kind == "subtitle"] == [("mov_text", "vie")]
    # the file now has subtitles that end after the picture: converting such a file is fine as well
    again = tmp_path / "w.mkv"
    subprocess.run([str(engines.find("ffmpeg")), "-v", "error", "-i", str(out), "-map", "0", "-c", "copy", "-c:s", "srt",
                    str(again)], check=True, capture_output=True, **engines.popen_kwargs())
    assert h264.make_shareable(dl.JobBase("r", None), again, created_by_job=True,
                               on_progress=lambda *a: None).name == "w.mp4"


def _late(tmp_path: Path, ext: str, video_at: int, audio_at: int) -> Path:
    """VP9 + Opus of 4 s each, starting *video_at* / *audio_at* seconds into the file."""
    base = tmp_path / "base.webm"
    if not base.exists():
        _clip(base, "-vf", "loop=1:50,trim=duration=4,format=yuv420p", "-af", "apad=whole_dur=4", "-c:v", "libvpx-vp9",
              "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus")
    out = tmp_path / f"v{video_at}a{audio_at} (H.264).{ext}"
    subprocess.run(
        [str(engines.find("ffmpeg")), "-v", "error", "-y", "-itsoffset", str(video_at), "-i", str(base), "-itsoffset",
         str(audio_at), "-i", str(base), "-map", "0:v", "-map", "1:a", "-c", "copy", "-copyts",
         "-avoid_negative_ts", "disabled", str(out)],
        check=True, capture_output=True, **engines.popen_kwargs())
    return out


@needs_ffmpeg
@pytest.mark.parametrize(("video_at", "audio_at"), [(0, 2), (2, 0), (5, 0), (5, 5)])
@pytest.mark.parametrize("ext", ["mkv", "webm"])
def test_real_late_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ext: str, video_at: int, audio_at: int) -> None:
    src = _late(tmp_path, ext, video_at, audio_at)
    before = cv.probe_file(src)
    assert before.duration is not None and before.duration > 5.5  # the file really starts late
    run = h264.run_ffmpeg_in_job

    def cut(job: dl.JobBase, args: list[str], *rest: Any) -> int:  # ffmpeg "succeeds" but stops too early
        return run(job, [*args[:-1], "-t", str(max(video_at, audio_at) - min(video_at, audio_at) + 2), args[-1]], *rest)

    monkeypatch.setattr(h264, "run_ffmpeg_in_job", cut)
    with pytest.raises(errors.MatError) as ei:
        h264.make_shareable(dl.JobBase("r", None), src, created_by_job=True, on_progress=lambda *a: None)
    assert ei.value.key == errors.H264_FAILED and "did not pass" in ei.value.raw_log and src.exists()
    monkeypatch.setattr(h264, "run_ffmpeg_in_job", run)
    out = h264.make_shareable(dl.JobBase("r", None), src, created_by_job=True, on_progress=lambda *a: None)
    info = cv.probe_file(out)
    assert h264.check(info, h264.is_fast_start(out)).ok
    assert all(s.duration is not None and abs(s.duration - 4) < 0.2 for s in info.streams)
