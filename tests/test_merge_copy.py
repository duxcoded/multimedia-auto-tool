"""Joining without re-encoding (1.1.1): files that cannot be copied one after the other are encoded instead.

The concat demuxer keeps the first file's time base and codec header. Files that differ in one of them used to
give a broken result (lost frames, a picture of 35 s instead of 6 s) that was still reported as done.
The tests with the real ffmpeg look at the result only: frames, pictures, length of every stream, decoder errors.
"""

from __future__ import annotations

import array
import functools
import hashlib
import json
import struct
import subprocess
import time
from dataclasses import replace
from pathlib import Path

import pytest

from mat.core import converter as cv
from mat.core import engines, errors, i18n, paths
from mat.core import merger as mg
from mat.core.converter import FileInfo

SECONDS = 1
RATE = 30
FRAMES = SECONDS * RATE
TIMEBASE, ENCODER, FLAC = "merge.reason.timebase", "merge.reason.encoder", "merge.reason.flac"
CUT = "merge.reason.cut"

needs_ffmpeg = pytest.mark.skipif(
    engines.find("ffmpeg") is None or engines.find("ffprobe") is None, reason="ffmpeg/ffprobe not available"
)


# ---- plan (pure): what ffprobe says -> copy or encode -------------------------------------------


def v_stream(tb: str = "1/15360", header: str = "SHA256:v1", **kw) -> dict:
    return {"codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p", "width": 640,
            "height": 360, "avg_frame_rate": "30/1", "duration": "2.0", "time_base": tb, "extradata_hash": header, **kw}


def a_stream(tb: str = "1/48000", header: str = "SHA256:a1", **kw) -> dict:
    return {"codec_type": "audio", "codec_name": "aac", "profile": "LC", "sample_rate": "48000", "channels": 2,
            "duration": "2.0", "time_base": tb, "extradata_hash": header, **kw}


def probed(name: str, *streams: dict) -> FileInfo:
    data = {"format": {"duration": "2.0", "size": "1000", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
            "streams": [{"index": i, **s} for i, s in enumerate(streams)]}
    return cv.parse_file_info(data, Path("C:/in") / name)


def plan(mode: str, *infos: FileInfo, **kw) -> mg.MergePlan:
    return mg.plan_merge(mg.MergeOptions(mode, tuple(mg.MergeInput(i.path) for i in infos), **kw), list(infos))


@pytest.mark.parametrize("fmt", ["mp4_h264", "mkv", "keep"])
@pytest.mark.parametrize(("other", "reason"), [
    ((v_stream("1/90000"), a_stream()), TIMEBASE),
    ((v_stream(), a_stream("1/1000")), TIMEBASE),
    ((v_stream(header="SHA256:v2"), a_stream()), ENCODER),
    ((v_stream(), a_stream(header="SHA256:a2")), ENCODER),
], ids=["picture-time", "sound-time", "picture-header", "sound-header"])
def test_join_video_that_cannot_be_copied_is_encoded(fmt: str, other: tuple, reason: str) -> None:
    a, b = probed("a.mp4", v_stream(), a_stream()), probed("b.mp4", *other)
    for pair in ((a, b), (b, a), (a, a, b)):
        p = plan("join_video", *pair, video_format=fmt)
        assert p.ok and not p.fast and p.reasons == (reason,)


@pytest.mark.parametrize("fmt", ["mp4_h264", "mkv", "keep"])
def test_join_video_of_one_camera_is_still_copied(fmt: str) -> None:
    clips = [probed(f"{i}.mp4", v_stream("1/600"), a_stream("1/44100", sample_rate="44100")) for i in range(3)]
    assert plan("join_video", *clips, video_format=fmt).fast
    silent = [probed(f"{i}.mp4", v_stream()) for i in range(2)]
    assert plan("join_video", *silent, video_format=fmt).fast


def test_join_video_names_only_the_real_difference() -> None:
    """Another size or frame rate always comes with another header / time base: one reason is enough."""
    a = probed("a.mp4", v_stream(), a_stream())
    size = probed("b.mp4", v_stream("1/600", "SHA256:v2", width=1280), a_stream())
    assert plan("join_video", a, size).reasons == (mg.REASON_SIZE,)
    rate = probed("c.mp4", v_stream(), a_stream("1/44100", "SHA256:a2", sample_rate="44100"))
    assert plan("join_video", a, rate).reasons == (mg.REASON_AUDIO,)


def test_join_video_with_flac_sound_is_copied() -> None:
    """STREAMINFO holds the length and the MD5 of its own file: it differs between any two files."""
    def flac(n: int) -> dict:
        return a_stream("1/1000", f"SHA256:{n}", codec_name="flac", profile="", bits_per_raw_sample="24")

    clips = [probed(f"{i}.mkv", v_stream("1/1000"), flac(i)) for i in range(2)]
    assert plan("join_video", *clips, video_format="keep").fast


@pytest.mark.parametrize(("other", "reason"), [(a_stream("1/1000"), TIMEBASE), (a_stream(header="SHA256:a2"), ENCODER)])
def test_join_audio_that_cannot_be_copied_is_encoded(other: dict, reason: str) -> None:
    a, b = probed("a.m4a", a_stream()), probed("b.m4a", other)
    assert plan("join_audio", a, a, audio_format="keep").fast
    for pair in ((a, b), (b, a)):
        p = plan("join_audio", *pair, audio_format="keep")
        assert p.ok and not p.fast and p.reasons == (reason,)


@pytest.mark.parametrize(("bits", "rate"), [(16, 44100), (24, 96000)])
def test_join_of_flac_is_written_again_as_flac(bits: int, rate: int) -> None:
    song = a_stream(f"1/{rate}", codec_name="flac", profile="", sample_rate=str(rate), bits_per_raw_sample=str(bits))
    infos = [probed("a.flac", song), probed("b.flac", song)]
    for fmt in ("keep", "auto", "flac"):
        p = plan("join_audio", *infos, audio_format=fmt)
        assert p.ok and not p.fast and (p.ext, p.audio_codec, p.reasons) == ("flac", "flac", (FLAC,))
        args = mg.build_merge_args(p, ffmpeg=Path("ffmpeg"), output_path=Path("o.flac"), work_dir=Path("w")).passes[0]
        assert args[args.index("-ar") + 1] == str(rate)
        assert args[args.index("-sample_fmt") + 1] == ("s16" if bits == 16 else "s32")
    assert plan("join_audio", *infos, audio_format="mp3_320").reasons == (mg.REASON_FORMAT,)
    assert plan("join_audio", *infos, audio_format="flac", bit_depth="16", sample_rate="48000").reasons == (
        mg.REASON_FORMAT,)


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_new_texts_exist(resources: Path, lang: str) -> None:
    table = json.loads((resources / "i18n" / f"{lang}.json").read_text("utf-8"))
    assert {TIMEBASE, ENCODER, FLAC, CUT, "error.merge_bad_output"} <= set(table)
    assert "error.merge_bad_output" in errors.MERGE_KEYS


# ---- real files --------------------------------------------------------------------------------


def _run(tool: str, *args: object) -> subprocess.CompletedProcess:
    return subprocess.run([str(engines.find(tool)), "-v", "error", *map(str, args)], capture_output=True,
                          **engines.popen_kwargs())


def _ff(*args: object) -> None:
    r = _run("ffmpeg", "-y", *args)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")


H264 = ("-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-pix_fmt", "yuv420p")
X265 = ("-c:v", "libx265", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-tag:v", "hvc1", "-x265-params")
CLIPS: dict[str, tuple[str, tuple[str, ...]]] = {
    "mp4": (".mp4", H264),
    "tb90000": (".mp4", (*H264, "-video_track_timescale", "90000")),
    "tb600": (".mov", (*H264, "-video_track_timescale", "600")),
    "mkv": (".mkv", H264),
    "other-x264": (".mp4", (*H264, "-x264-params", "ref=1:bframes=0:level=4.1")),
    "hevc": (".mp4", (*X265, "log-level=none")),
    "other-hevc": (".mp4", (*X265, "log-level=none:ref=1:ctu=32:bframes=0:no-sao=1")),
    "mkv-flac": (".mkv", (*H264, "-c:a", "flac")),
}
SONGS: dict[str, tuple[str, tuple[str, ...]]] = {
    "m4a": (".m4a", ("-c:a", "aac")), "aac-mka": (".mka", ("-c:a", "aac")),
    "opus": (".opus", ("-c:a", "libopus")), "opus-webm": (".webm", ("-c:a", "libopus")),
    "mp3": (".mp3", ("-c:a", "libmp3lame")), "mp3-mka": (".mka", ("-c:a", "libmp3lame")),
    "alac": (".m4a", ("-c:a", "alac", "-sample_fmt", "s16p")), "alac-mka": (".mka", ("-c:a", "alac", "-sample_fmt", "s16p")),
    "wav": (".wav", ("-c:a", "pcm_s16le")), "wav-mka": (".mka", ("-c:a", "pcm_s16le")),
    "flac": (".flac", ("-c:a", "flac", "-sample_fmt", "s16")), "flac-mka": (".mka", ("-c:a", "flac", "-sample_fmt", "s16")),
    "flac24": (".flac", ("-ar", "96000", "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24")),
}


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory):
    """``media(name, take)``: the clip or song *name*; another *take* = other content, same settings."""
    root = tmp_path_factory.mktemp("copy")
    made: dict[tuple[str, int], Path] = {}

    def get(name: str, take: int = 0) -> Path:
        if (name, take) not in made:
            freq = 440 + 220 * take
            sound = ("-f", "lavfi", "-i", f"sine={freq}:r=48000:d={SECONDS}")
            if name in CLIPS:
                ext, args = CLIPS[name]
                picture = ("testsrc2", "testsrc")[take]
                path = root / f"{name}-{take}{ext}"
                aac = () if "-c:a" in args else ("-c:a", "aac")
                _ff("-f", "lavfi", "-i", f"{picture}=s=320x180:r={RATE}:d={SECONDS}", *sound, *args, *aac, "-ac", "2", path)
            else:
                ext, args = SONGS[name]
                path = root / f"{name}-{take}{ext}"
                _ff(*sound, "-ac", "2", *args, path)
            made[name, take] = path
        return made[name, take]

    return get


def _join(tmp_path: Path, mode: str, sources: list[Path], **kw) -> tuple[mg.MergeJob, dict]:
    o = mg.MergeOptions(mode, tuple(mg.MergeInput(p) for p in sources), output_dir=tmp_path / "o",  # type: ignore[arg-type]
                        hw_accel=False, **kw)
    job = mg.MergeJob("j" + str(time.monotonic_ns()), o)
    res: dict = {}
    job.finished.connect(lambda p: res.setdefault("ok", Path(p)))
    job.failed.connect(lambda k, r: res.setdefault("fail", (k, r[-1500:])))
    job.run()
    return job, res


@functools.lru_cache(maxsize=64)
def _pictures(path: Path) -> list[bytes]:
    """Every decoded frame, small and grey (no frame added or dropped), and no decoder error."""
    r = _run("ffmpeg", "-i", path, "-map", "0:v:0", "-vf", "scale=32:18:flags=area,format=gray", "-fps_mode",
             "passthrough", "-f", "rawvideo", "-")
    assert not r.stderr, r.stderr.decode("utf-8", "replace")[:600]
    size = 32 * 18
    return [r.stdout[i:i + size] for i in range(0, len(r.stdout), size)]


def _times(path: Path) -> list[float]:
    r = _run("ffprobe", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", path)
    return sorted(float(t.strip().strip(",")) for t in r.stdout.decode().split())


def _samples(path: Path, fmt: str = "s16le") -> bytes:
    r = _run("ffmpeg", "-i", path, "-map", "0:a:0", "-f", fmt, "-")
    assert not r.stderr, r.stderr.decode("utf-8", "replace")[:600]
    return r.stdout


def _check_video(out: Path, sources: list[Path]) -> None:
    got, want = _pictures(out), [f for s in sources for f in _pictures(s)]
    assert len(got) == len(want) == FRAMES * len(sources)
    for i, (g, w) in enumerate(zip(got, want)):
        assert sum(abs(x - y) for x, y in zip(g, w)) / len(g) < 6, f"frame {i} is another picture"
    t = _times(out)
    assert max(b - a for a, b in zip(t, t[1:])) < 2.6 / RATE, "the picture stands still"
    assert t[-1] - t[0] == pytest.approx((len(got) - 1) / RATE, abs=0.12)
    info, total = cv.probe_file(out), SECONDS * len(sources)
    assert info.video is not None and info.audio is not None
    assert mg.video_duration(info) == pytest.approx(total, abs=0.15)
    assert mg.audio_duration(info) == pytest.approx(total, abs=0.15)
    assert len(_samples(out)) / (4 * (info.sample_rate or 1)) == pytest.approx(total, abs=0.15)


def _no_leftovers(tmp_path: Path, count: int) -> None:
    assert len(list((tmp_path / "o").iterdir())) == count
    tmp = paths.temp_dir()
    assert not tmp.exists() or not list(tmp.glob(f"{mg.WORK_DIR_PREFIX}*"))


@needs_ffmpeg
@pytest.mark.parametrize("swap", [False, True], ids=["ab", "ba"])
@pytest.mark.parametrize(("a", "b", "fmt"), [
    ("mp4", "tb90000", "mp4_h264"), ("mp4", "tb600", "mp4_h264"), ("tb90000", "tb600", "mp4_h264"),
    ("mp4", "mkv", "mp4_h264"), ("mp4", "tb90000", "keep"), ("mp4", "mkv", "mkv"),
    ("mp4", "other-x264", "mp4_h264"), ("hevc", "other-hevc", "mp4_h265"), ("hevc", "other-hevc", "keep"),
])
def test_real_join_video_of_different_files(tmp_path: Path, media, a: str, b: str, fmt: str, swap: bool) -> None:
    sources = [media(a, 0), media(b, 1)]
    if swap:
        sources.reverse()
    job, res = _join(tmp_path, "join_video", sources, video_format=fmt)
    assert "ok" in res, res
    _check_video(res["ok"], sources)
    assert job.plan is not None and not job.plan.fast
    _no_leftovers(tmp_path, 1)


@needs_ffmpeg
@pytest.mark.parametrize(("name", "fmt"), [
    ("mp4", "mp4_h264"), ("tb90000", "mp4_h264"), ("tb600", "keep"), ("mkv", "mkv"), ("hevc", "mp4_h265"),
    ("mkv-flac", "keep"),
])
def test_real_join_video_of_one_camera_is_copied(tmp_path: Path, media, name: str, fmt: str) -> None:
    sources = [media(name, 0), media(name, 1), media(name, 0)]
    job, res = _join(tmp_path, "join_video", sources, video_format=fmt)
    assert "ok" in res, res
    assert job.plan is not None and job.plan.fast, job.plan
    _check_video(res["ok"], sources)
    assert _pictures(res["ok"]) == [f for s in sources for f in _pictures(s)]  # not one pixel changed
    _no_leftovers(tmp_path, 1)


@needs_ffmpeg
@pytest.mark.parametrize("swap", [False, True], ids=["ab", "ba"])
@pytest.mark.parametrize(("a", "b"), [("m4a", "aac-mka"), ("opus", "opus-webm"), ("mp3", "mp3-mka"),
                                      ("alac", "alac-mka"), ("wav", "wav-mka"), ("flac", "flac-mka")])
def test_real_join_audio_of_different_files(tmp_path: Path, media, a: str, b: str, swap: bool) -> None:
    sources = [media(a, 0), media(b, 1)]
    if swap:
        sources.reverse()
    job, res = _join(tmp_path, "join_audio", sources, audio_format="keep")
    assert "ok" in res, res
    info = cv.probe_file(res["ok"])
    assert info.audio is not None
    assert mg.audio_duration(info) == pytest.approx(2 * SECONDS, abs=0.1)
    assert len(_samples(res["ok"])) / (4 * (info.sample_rate or 1)) == pytest.approx(2 * SECONDS, abs=0.1)
    assert job.plan is not None and not job.plan.fast
    _no_leftovers(tmp_path, 1)


@needs_ffmpeg
@pytest.mark.parametrize("name", ["m4a", "opus", "mp3", "alac", "wav"])
def test_real_join_audio_of_equal_files_is_copied(tmp_path: Path, media, name: str) -> None:
    sources = [media(name, 0), media(name, 1), media(name, 0)]
    job, res = _join(tmp_path, "join_audio", sources, audio_format="keep")
    assert "ok" in res, res
    assert job.plan is not None and job.plan.fast, job.plan
    info = cv.probe_file(res["ok"])
    assert mg.audio_duration(info) == pytest.approx(3 * SECONDS, abs=0.15)


def _cut(tmp_path: Path, clip: Path, start: float, name: str) -> Path:
    """Cut the start off without encoding: MP4 keeps the frames before the cut and only hides them."""
    out = tmp_path / name
    _ff("-ss", start, "-i", clip, "-c", "copy", out)
    return out


@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["mp4_h264", "keep"])
@pytest.mark.parametrize("order", ["whole+cut", "cut+whole", "cut+cut"])
def test_real_clips_cut_without_encoding(tmp_path: Path, media, order: str, fmt: str) -> None:
    cut = _cut(tmp_path, media("mp4", 0), 0.4, "cut.mp4")
    sources = [cut if part == "cut" else media("mp4", 1) for part in order.split("+")]
    job, res = _join(tmp_path, "join_video", sources, video_format=fmt)
    assert "ok" in res, res
    want = [f for s in sources for f in _pictures(s)]
    got = _pictures(res["ok"])
    assert abs(len(got) - len(want)) <= 1 and len(got) < FRAMES * 2  # the hidden frames stay hidden
    t = _times(res["ok"])
    assert min(b - a for a, b in zip(t, t[1:])) > 0.5 / RATE, "frames piled up at the joint"
    assert job.plan is not None and not job.plan.fast and job.plan.reasons == (CUT,)


def _silent(tmp_path: Path, clip: Path, name: str, start: float = 0) -> Path:
    out = tmp_path / name
    _ff(*(("-ss", start) if start else ()), "-i", clip, "-map", "0:v", "-c", "copy", out)
    return out


def _play_only(clip: Path, seconds: float, start: float = 0) -> Path:
    """Cut like QuickTime does: change the edit list of the only track, keep all frames in the file."""
    data = bytearray(clip.read_bytes())
    head, edit = data.find(b"mvhd"), data.find(b"elst")
    assert data[head + 4] == data[edit + 4] == 0 and struct.unpack(">I", data[edit + 8:edit + 12]) == (1,)
    movie = struct.unpack(">I", data[head + 16:head + 20])[0]
    data[edit + 12:edit + 16] = struct.pack(">I", round(seconds * movie))
    if start:  # in the time scale of the sound
        data[edit + 16:edit + 20] = struct.pack(">i", round(start * 48000))
    clip.write_bytes(data)
    return clip


@needs_ffmpeg
@pytest.mark.parametrize("part", ["start", "end"])
@pytest.mark.parametrize("order", ["whole+cut", "cut+whole", "cut+cut"])
def test_real_silent_clips_cut_without_encoding(tmp_path: Path, media, order: str, part: str) -> None:
    """Without sound only the picture (stream 0) can tell that frames are hidden."""
    if part == "start":
        cut = _silent(tmp_path, media("mp4", 0), "cut.mp4", 0.4)
    else:
        cut = _play_only(_silent(tmp_path, media("mp4", 0), "cut.mp4"), 0.6)
    video = cv.probe_file(cut).video
    assert video is not None and (video.hidden if part == "start" else video.hidden_end) > 0.3
    whole = _silent(tmp_path, media("mp4", 1), "whole.mp4")
    sources = [cut if p == "cut" else whole for p in order.split("+")]
    job, res = _join(tmp_path, "join_video", sources, video_format="keep")
    assert "ok" in res, res
    assert job.plan is not None and not job.plan.fast and job.plan.reasons == (CUT,)
    info = cv.probe_file(res["ok"])
    want = sum(cv.probe_file(s).video.duration for s in sources)  # type: ignore[union-attr, misc]
    assert mg.video_duration(info) == pytest.approx(want, abs=2 / RATE)
    assert len(_pictures(res["ok"])) == pytest.approx(want * RATE, abs=2)


@needs_ffmpeg
@pytest.mark.parametrize("codec", ["mp4", "hevc"])
@pytest.mark.parametrize("probed_by", ["page", "job"])
def test_real_clip_that_ends_in_decoding_order(tmp_path: Path, media, codec: str, probed_by: str) -> None:
    """``-t … -c copy`` with B-frames: the last picture is further back than the length of the file says."""
    whole = media(codec, 1)
    assert not cv.probe_file(whole, tail=True).video.overrun  # type: ignore[union-attr]
    for at in (0.6, 0.7, 0.8):  # some cuts end between two groups of B-frames and are fine
        cut = tmp_path / f"cut{at}.mp4"
        _ff("-i", media(codec, 0), "-t", at, "-c", "copy", cut)
        info = cv.probe_file(cut, tail=True)
        assert info.video is not None and info.duration is not None
        assert info.video.overrun is (_times(cut)[-1] > info.duration - 0.01)
        if info.video.overrun:
            break
    else:
        pytest.fail("no cut with a picture behind the end")
    infos = [info, cv.probe_file(whole, tail=True)]
    assert plan("join_video", *infos, video_format="keep").reasons == (CUT,)
    if probed_by == "job":
        job, res = _join(tmp_path, "join_video", [cut, whole], video_format="keep")
        assert "ok" in res, res
        assert job.plan is not None and job.plan.reasons == (CUT,)
        t = _times(res["ok"])
        assert min(b - a for a, b in zip(t, t[1:])) > 0.5 / RATE, "pictures of both clips at one moment"


@pytest.mark.parametrize(("last", "start", "length", "overrun"), [
    ("1.966667", 0.0, 2.0, False),
    ("2.0", 0.0, 2.0, True),
    ("2.466667", 0.5, 2.0, False),
    ("2.0", 0.0, 2.5, False),  # the sound lasts longer: the next file starts behind the picture
    ("9", 0.0, None, False),
    ("N/A", 0.0, 2.0, False),
], ids=["whole", "behind", "late-start", "longer-sound", "no-length", "no-time"])
def test_last_picture_behind_the_end(last: str, start: float, length: float | None, overrun: bool) -> None:
    clip = replace(probed("a.mp4", v_stream(), a_stream()), start_time=start, duration=length)
    info = cv.parse_probe_tail(clip, json.dumps({"packets": [{"pts_time": last}, {"pts_time": "1.9"}, {}]}).encode())
    assert info.video is not None and info.video.overrun is overrun and len(info.streams) == 2
    assert cv.parse_probe_tail(clip, b"") == cv.parse_probe_tail(clip, b'{"packets": []}') == clip


@needs_ffmpeg
@pytest.mark.parametrize("part", ["start", "end"])
def test_real_songs_cut_without_encoding(tmp_path: Path, media, part: str) -> None:
    cut = tmp_path / "cut.m4a"
    cut.write_bytes(media("m4a", 0).read_bytes())
    _play_only(cut, 0.6, 0.4 if part == "start" else 0)
    sources = [cut, media("m4a", 1)]
    job, res = _join(tmp_path, "join_audio", sources, audio_format="keep")
    assert job.plan is not None and not job.plan.fast and CUT in job.plan.reasons
    assert "ok" in res, res
    want = sum(cv.probe_file(s).audio.duration for s in sources)  # type: ignore[union-attr, misc]
    assert mg.audio_duration(cv.probe_file(res["ok"])) == pytest.approx(want, abs=0.1)


@pytest.mark.parametrize(("profile", "frames", "copied"), [
    ("LC", "95", True), ("LC", "120", False), ("HE-AAC", "48", True), ("ELD", "189", True),
])
def test_sound_hidden_behind_the_end(profile: str, frames: str, copied: bool) -> None:
    song = a_stream(profile=profile, nb_frames=frames)
    assert plan("join_audio", probed("a.m4a", song), probed("b.m4a", song), audio_format="keep").fast is copied


@needs_ffmpeg
@pytest.mark.parametrize("rate", [8000, 16000, 44100])
def test_real_padding_of_the_encoder_is_not_a_cut(tmp_path: Path, rate: int) -> None:
    """The padding of AAC is counted in samples: 0.128 s at 8 kHz (voice recorders), 0.02 s at 48 kHz."""
    song = tmp_path / "voice.m4a"
    _ff("-f", "lavfi", "-i", f"sine=440:r={rate}:d={SECONDS}", "-c:a", "aac", song)
    audio = cv.probe_file(song).audio
    assert audio is not None and audio.hidden == pytest.approx(1024 / rate, abs=0.001)
    job, res = _join(tmp_path, "join_audio", [song] * 8, audio_format="keep")
    assert "ok" in res, res
    assert job.plan is not None and job.plan.fast, job.plan
    assert mg.audio_duration(cv.probe_file(res["ok"])) == pytest.approx(8 * SECONDS, abs=0.5)


# ---- sound and picture that do not start together -----------------------------------------------


def _flash_and_beep(clip: Path) -> tuple[list[float], list[float]]:
    """When the white pictures and the beeps of *clip* begin."""
    raw = _run("ffmpeg", "-i", clip, "-map", "0:v:0", "-vf", "scale=1:1:flags=area,format=gray", "-fps_mode",
               "passthrough", "-f", "rawvideo", "-").stdout
    shown = [t for t, light in zip(_times(clip), raw) if light > 120]
    pcm = array.array("h", _run("ffmpeg", "-i", clip, "-map", "0:a:0", "-af", "aresample=async=1:first_pts=0", "-ac", 1,
                                "-ar", 48000, "-f", "s16le", "-").stdout)
    heard = [i / 48000 for i in range(0, len(pcm) - 48, 48) if max(map(abs, pcm[i:i + 48])) > 1500]
    return tuple([t for i, t in enumerate(ts) if not i or t - ts[i - 1] > 0.3] for ts in (shown, heard))  # type: ignore[return-value]


@pytest.fixture(scope="module")
def late(tmp_path_factory: pytest.TempPathFactory):
    """``late(kind)``: 2 s, flash and beep together at 1.5 s; the sound, the picture or nothing starts 1 s late."""
    root = tmp_path_factory.mktemp("late")
    whole = root / "none.mp4"
    _ff("-f", "lavfi", "-i", f"color=black:s=320x180:r={RATE}:d=2,drawbox=c=white:t=fill:enable='between(n,45,47)'",
        "-f", "lavfi", "-i", "sine=1000:r=48000:d=2,volume='between(t,1.5,1.6)':eval=frame", *H264, "-c:a", "aac",
        "-ac", 2, whole)
    _ff("-ss", 1, "-i", whole, "-vn", "-c:a", "aac", root / "part.m4a")
    _ff("-ss", 1, "-i", whole, "-an", *H264, root / "part.mp4")

    def get(kind: str) -> Path:
        out = root / f"{kind}.mp4"
        if not out.exists():
            streams = (whole, root / "part.m4a") if kind == "sound" else (root / "part.mp4", whole)
            delay = [("-itsoffset", 1) if (kind == "sound") == bool(i) else () for i in range(2)]
            _ff(*delay[0], "-i", streams[0], *delay[1], "-i", streams[1], "-map", "0:v", "-map", "1:a", "-c", "copy", out)
        return out

    return get


@needs_ffmpeg
@pytest.mark.parametrize("how", [{"video_format": "keep"}, {"video_format": "mp4_h265"},
                                 {"transition": "fade", "transition_s": 0.5}], ids=["copy", "encode", "fade"])
@pytest.mark.parametrize("order", ["late+whole", "whole+late", "late+late"])
@pytest.mark.parametrize("kind", ["sound", "picture"])
def test_real_sound_stays_with_the_picture(tmp_path: Path, late, kind: str, order: str, how: dict) -> None:
    sources = [late(kind if part == "late" else "none") for part in order.split("+")]
    job, res = _join(tmp_path, "join_video", sources, **how)
    assert "ok" in res, res
    assert job.plan is not None and job.plan.fast == (how.get("video_format") == "keep")
    flash, beep = _flash_and_beep(res["ok"])
    second = 3.5 - how.get("transition_s", 0.0)
    assert flash == pytest.approx([1.5, second], abs=0.06)
    assert beep == pytest.approx(flash, abs=0.06)
    assert mg.video_duration(cv.probe_file(res["ok"])) is not None
    assert job.plan.duration == pytest.approx(2 + second - 1.5, abs=0.05)


@needs_ffmpeg
def test_real_trim_of_a_clip_with_late_sound(tmp_path: Path, late) -> None:
    o = mg.MergeOptions("join_video", (mg.MergeInput(late("sound"), 0.5, 1.8), mg.MergeInput(late("none"))),
                        output_dir=tmp_path / "o", hw_accel=False)
    job = mg.MergeJob("trim", o)
    done: list[str] = []
    job.finished.connect(done.append)
    job.run()
    flash, beep = _flash_and_beep(Path(done[0]))
    assert flash == pytest.approx([1.0, 2.8], abs=0.04) and beep == pytest.approx(flash, abs=0.04)


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["short-picture", "starts-at-5"])
def test_real_transition_keeps_the_clips_behind_an_mkv_without_lengths(tmp_path: Path, late, kind: str) -> None:
    """No DURATION tag: the length of the picture is unknown, only that of the file."""
    first = tmp_path / "first.mkv"
    cut = ("-ss", 0.6, "-t", 1.4) if kind == "short-picture" else ()
    late_start = ("-output_ts_offset", 5) if kind == "starts-at-5" else ()
    _ff(*cut, "-i", late("none"), "-i", late("none"), "-map", "0:v", "-map", "1:a", *H264, "-c:a", "copy", *late_start, first)
    first.write_bytes(first.read_bytes().replace(b"DURATION", b"DURATIOX"))  # hide the tags from ffprobe
    video = cv.probe_file(first).video
    assert video is not None and video.duration is None
    job, res = _join(tmp_path, "join_video", [first, late("none"), late("none")], transition="fade", transition_s=0.5)
    assert "ok" in res, res
    assert job.plan is not None and job.plan.duration == pytest.approx(5.0, abs=0.1)
    info = cv.probe_file(res["ok"])
    assert mg.video_duration(info) == pytest.approx(job.plan.duration, abs=0.1)
    flash, beep = _flash_and_beep(res["ok"])
    assert flash[-2:] == pytest.approx([3.0, 4.5], abs=0.1) and beep[-2:] == pytest.approx(flash[-2:], abs=0.06)


def test_length_of_a_clip_whose_picture_starts_late() -> None:
    from mat.ui import merge_logic

    clip = probed("a.mp4", v_stream(start_time="1.0"), a_stream(start_time="0.0"))
    assert mg.picture_end(clip) == merge_logic.media_duration(clip) == 3.0
    shifted = replace(clip, start_time=1.0)  # both start at 1 s: ffmpeg takes that off
    assert mg.picture_end(shifted) == merge_logic.media_duration(shifted) == 2.0
    untagged = replace(probed("a.mkv", v_stream(duration="N/A")), format_name="matroska,webm", duration=7.0, start_time=5.0)
    assert mg.picture_end(untagged) == merge_logic.media_duration(untagged) == 2.0


def test_sound_cut_a_little_is_not_padding() -> None:
    """0.083 s of sound in front of the start (Video + audio with a negative offset) would come out too late."""
    def song(packets: int) -> FileInfo:
        info = probed("a.mp4", v_stream(), a_stream())
        assert info.audio is not None
        return replace(info, streams=[replace(s, hidden=packets * 1024 / 48000) if s is info.audio else s
                                      for s in info.streams])

    assert plan("join_video", song(1), song(2), video_format="keep").fast
    assert plan("join_video", song(1), song(4), video_format="keep").reasons == (CUT,)


@pytest.mark.parametrize(("stream", "copied"), [
    (v_stream(nb_frames="60"), True),
    (v_stream(nb_frames="61"), True),  # one frame may be rounding
    (v_stream(nb_frames="72"), False),
    (v_stream(nb_frames="0"), True),  # fragmented MP4: unknown
    (v_stream(nb_frames="72", avg_frame_rate="0/0"), True),
    (v_stream(nb_frames="1200", duration="40.0"), True),
], ids=["whole", "one-more", "cut", "fragmented", "no-rate", "longer"])
def test_frames_hidden_behind_the_end(stream: dict, copied: bool) -> None:
    assert plan("join_video", probed("a.mp4", stream), probed("b.mp4", stream), video_format="keep").fast is copied


@needs_ffmpeg
@pytest.mark.parametrize("order", ["ab", "ba"])
def test_real_mkv_that_does_not_start_at_zero(tmp_path: Path, media, order: str) -> None:
    late = tmp_path / "late.mkv"
    _ff("-i", media("mkv", 0), "-c", "copy", "-output_ts_offset", "5", late)
    sources = [late, media("mkv", 1)]
    if order == "ba":
        sources.reverse()
    job, res = _join(tmp_path, "join_video", sources, video_format="keep")
    assert "ok" in res, res
    _check_video(res["ok"], sources)
    assert job.plan is not None and job.plan.reasons == (CUT,)


@needs_ffmpeg
def test_real_mkv_without_duration_tags_is_copied(tmp_path: Path) -> None:
    """Such files are fine: the shorter stream must not be taken for a broken one."""
    clips = []
    for i in range(2):
        full = tmp_path / f"full{i}.mkv"
        _ff("-f", "lavfi", "-i", f"testsrc2=s=320x180:r={RATE}:d=1", "-f", "lavfi", "-i", "sine=440:r=48000:d=2.5",
            *H264, "-c:a", "aac", full)
        data = full.read_bytes()
        assert data.count(b"DURATION") == 2
        clips.append(tmp_path / f"{i}.mkv")
        clips[-1].write_bytes(data.replace(b"DURATION", b"XURATION"))
    job, res = _join(tmp_path, "join_video", clips, video_format="keep")
    assert "ok" in res, res
    assert job.plan is not None and job.plan.fast
    assert _pictures(res["ok"]) == [f for c in clips for f in _pictures(c)]


@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["keep", "auto"])
@pytest.mark.parametrize(("samples", "layout"), [((30011, 30000, 44123), "stereo"), ((48000, 30011), "5.1")])
def test_real_flac_keeps_every_sample_and_channel(tmp_path: Path, samples: tuple, layout: str, fmt: str) -> None:
    """Songs of any length (not a whole number of milliseconds) and surround sound."""
    sources = []
    for i, n in enumerate(samples):
        path = tmp_path / f"{i}.flac"
        channels = "|".join(f"0.5*sin({300 + 90 * i + 40 * c}*2*PI*t)" for c in range(6 if layout == "5.1" else 2))
        _ff("-f", "lavfi", "-i", f"aevalsrc={channels}:c={layout}:s=44100", "-af", f"atrim=end_sample={n}", "-c:a", "flac",
            "-sample_fmt", "s16", path)
        sources.append(path)
    _job, res = _join(tmp_path, "join_audio", sources, audio_format=fmt)
    assert "ok" in res, res
    info = cv.probe_file(res["ok"])
    assert info.audio is not None and info.audio.channels == (6 if layout == "5.1" else 2)
    got, want = _samples(res["ok"]), b"".join(_samples(s) for s in sources)
    assert len(got) == len(want) == sum(samples) * 2 * info.audio.channels
    assert hashlib.sha256(got).digest() == hashlib.sha256(want).digest()
    assert info.duration == pytest.approx(sum(samples) / 44100, abs=0.0001)


@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["keep", "auto"])
@pytest.mark.parametrize(("name", "bits", "rate"), [("flac", 16, 48000), ("flac24", 24, 96000)])
def test_real_join_of_flac_loses_nothing(tmp_path: Path, media, name: str, bits: int, rate: int, fmt: str) -> None:
    sources = [media(name, 0), media(name, 1), media(name, 0)]
    _job, res = _join(tmp_path, "join_audio", sources, audio_format=fmt)
    assert "ok" in res, res
    info = cv.probe_file(res["ok"])
    assert info.audio is not None and info.audio.codec == "flac"
    assert (info.bit_depth, info.sample_rate) == (bits, rate)
    assert info.duration == pytest.approx(3 * SECONDS, abs=0.001)
    assert mg.audio_duration(info) == pytest.approx(3 * SECONDS, abs=0.001)
    want = b"".join(_samples(s, "s32le") for s in sources)
    assert len(set(array.array("i", want))) > 1000  # a real signal, not silence
    assert hashlib.sha256(_samples(res["ok"], "s32le")).digest() == hashlib.sha256(want).digest()


def test_length_of_a_copy_is_judged_per_stream() -> None:
    a = probed("a.mp4", v_stream(), a_stream(duration="1.5"))  # the sound ends earlier than the picture
    p = plan("join_video", a, a, a)

    def judge(picture: str | None, sound: str | None) -> list[str]:
        streams = [v_stream(duration=picture)] if picture else []
        return mg.copied_stream_errors(p, probed("o.mp4", *streams, *([a_stream(duration=sound)] if sound else [])))

    assert p.fast and judge("6.0", "6.02") == judge("5.9", "5.5") == judge("6.6", "4.5") == []
    assert len(judge("2.0", "6.0")) == len(judge("6.0", "3.5")) == len(judge("34.8", "6.0")) == 1
    assert judge(None, "6.0") == ["video: missing"] and judge("6.0", None) == ["audio: missing"]
    assert len(judge("0.1", "0.1")) == 2


def test_stream_of_unknown_length_has_no_lower_limit() -> None:
    """MKV without DURATION tags: only the length of the whole file is known, and the sound may end earlier."""
    a = probed("a.mkv", v_stream(duration="N/A"), a_stream(duration="N/A"))
    p = plan("join_video", a, a, video_format="keep")
    assert p.fast
    assert mg.copied_stream_errors(p, probed("o.mkv", v_stream(duration="2.6"), a_stream(duration="4.0"))) == []
    assert len(mg.copied_stream_errors(p, probed("o.mkv", v_stream(duration="34"), a_stream(duration="4.0")))) == 1


def test_estimated_lengths_are_not_judged() -> None:
    """ffprobe guesses the length of a bare .aac / .mp3 from the bitrate: it proves nothing about the result."""
    raw = replace(probed("a.aac", a_stream("1/28224000")), format_name="aac")
    p = plan("join_audio", raw, raw, audio_format="keep")
    assert p.fast and mg.copied_stream_errors(p, probed("o.m4a", a_stream(duration="9.0"))) == []


@pytest.mark.parametrize(("key", "kept"), [(errors.TIMEOUT, True), (errors.ENGINE_MISSING, True),
                                           (errors.PROBE_FAILED, False)])
@needs_ffmpeg
def test_real_copy_that_cannot_be_read_back(tmp_path: Path, media, monkeypatch, key: str, kept: bool) -> None:
    real = cv.probe_in_job

    def probe(job, path: Path, **kw):
        if ".mat-part" in path.name:
            raise cv.ConvertError(key, "no answer", name=path.name)
        return real(job, path, **kw)

    monkeypatch.setattr(cv, "probe_in_job", probe)
    _job, res = _join(tmp_path, "join_video", [media("mp4", 0), media("mp4", 1)])
    assert ("ok" in res) == kept, res
    assert kept or res["fail"][0] == "error.merge_bad_output"
    _no_leftovers(tmp_path, int(kept))


@needs_ffmpeg
def test_real_cancel_while_the_copy_is_checked(tmp_path: Path, media, monkeypatch) -> None:
    real = cv.probe_in_job

    def probe(job, path: Path, **kw):
        if ".mat-part" in path.name:
            job.cancel()
            return None
        return real(job, path, **kw)

    monkeypatch.setattr(cv, "probe_in_job", probe)
    job, res = _join(tmp_path, "join_video", [media("mp4", 0), media("mp4", 1)])
    assert job.state == "cancelled" and not res
    _no_leftovers(tmp_path, 0)


@needs_ffmpeg
@pytest.mark.parametrize("pair", [("mp4", "tb90000"), ("tb90000", "mp4"), ("mp4", "tb600"), ("mp4", "mkv")])
def test_real_broken_copy_is_never_reported_as_done(tmp_path: Path, media, monkeypatch, pair: tuple[str, str]) -> None:
    """The second net: were such files copied after all, the length of each stream gives it away."""
    monkeypatch.setattr(mg, "time_base_differs", lambda a, b: False)
    job, res = _join(tmp_path, "join_video", [media(pair[0], 0), media(pair[1], 1)])
    assert job.plan is not None and job.plan.fast
    assert res.get("fail", ("",))[0] == "error.merge_bad_output", res
    _no_leftovers(tmp_path, 0)


# ---- a copied picture whose first frames are hidden ----------------------------------------------


@needs_ffmpeg
@pytest.mark.parametrize(("sound", "ext", "copied"), [
    ("wav", "mov", True), ("ogg", "mov", False), ("opus", "mp4", True), ("m4a", "mp4", True), ("flac", "mp4", True)])
def test_real_cut_picture_keeps_its_frames_hidden(tmp_path: Path, media, sound: str, ext: str, copied: bool) -> None:
    """MKV cannot hide them: it would play 0.4 s that were cut off, with the new sound over them."""
    cut, song = _cut(tmp_path, media("mp4", 0), 0.4, "cut.mp4"), tmp_path / f"song.{sound}"
    codec = {"ogg": ("-c:a", "libvorbis"), "opus": ("-c:a", "libopus")}.get(sound, ())
    _ff("-f", "lavfi", "-i", "sine=500:r=48000:d=1", "-ac", 2, *codec, song)
    job, res = _join(tmp_path, "mux", [cut, song])
    assert "ok" in res and job.plan is not None, res
    out = res["ok"]
    assert (out.suffix, job.plan.video_copy, job.plan.fast) == (f".{ext}", True, copied)
    assert _pictures(out) == _pictures(cut)
    length = cv.probe_file(cut).video.duration  # type: ignore[union-attr]
    assert mg.video_duration(cv.probe_file(out)) == pytest.approx(length, abs=0.5 / RATE)


@needs_ffmpeg
def test_real_music_for_a_cut_clip_with_another_name(tmp_path: Path, media) -> None:
    cut, song = tmp_path / "cut.3gp", tmp_path / "song.wav"
    cut.write_bytes(_cut(tmp_path, media("mp4", 0), 0.4, "cut.mp4").read_bytes())
    _ff("-f", "lavfi", "-i", "sine=500:r=48000:d=1", "-ac", 2, song)
    job, res = _join(tmp_path, "music", [cut, song])
    assert "ok" in res and job.plan is not None and job.plan.video_copy, res
    assert res["ok"].suffix == ".mov" and _pictures(res["ok"]) == _pictures(cut)


def _hiding(name: str, codec: str = "h264", fmt: str = "mov,mp4,m4a,3gp,3g2,mj2", **kw) -> FileInfo:
    info = probed(name, v_stream(codec_name=codec), a_stream())
    streams = [replace(s, **kw) if s.kind == "video" else s for s in info.streams]
    return replace(info, streams=streams, format_name=fmt)


@pytest.mark.parametrize(("codec", "sound", "ext", "copied"), [
    ("h264", "pcm_s16le", "mov", True), ("h264", "eac3", "mov", True), ("h264", "vorbis", "mov", False),
    ("mpeg4", "opus", "mov", False), ("mpeg4", "aac", "mov", True), ("h264", "aac", "mp4", True), ("vp9", "opus", "mp4", True),
    ("vp9", "vorbis", "mp4", False), ("av1", "pcm_s16le", "mp4", False)])
def test_container_for_a_picture_with_hidden_frames(codec: str, sound: str, ext: str, copied: bool) -> None:
    song = probed("song.mka", a_stream(codec_name=sound))
    for hides in ({"hidden": 0.4}, {"hidden_end": 0.4}):  # the second: 32 packets of sound come first in the file
        p = plan("mux", _hiding("a.mp4", codec, **hides), song)
        assert (p.ext, p.fast, p.video_copy) == (ext, copied, True)
        assert p.reasons == (() if copied else (mg.REASON_SHARE_AUDIO,))


@pytest.mark.parametrize(("video", "ext"), [
    (_hiding("a.mp4"), "mkv"), (_hiding("a.mp4", hidden_end=0.03), "mkv"),  # nothing hidden, or only rounding
    (_hiding("a.mkv", fmt="matroska,webm", hidden=0.4), "mkv"),  # it cannot hide any, so a copy shows no more than before
    (_hiding("a.mp4", "vp9"), "mkv"), (_hiding("a.mp4", hidden=0.4), "mov")])
def test_other_pictures_keep_their_container(video: FileInfo, ext: str) -> None:
    assert plan("mux", video, probed("s.wav", a_stream(codec_name="pcm_s16le"))).ext == ext


@pytest.mark.parametrize(("name", "hides", "ext"), [
    ("a.3gp", {}, "mkv"), ("a.3gp", {"hidden": 0.4}, "mov"), ("a.mp4", {"hidden": 0.4}, "mp4"), ("a.mov", {"hidden": 0.4}, "mov"),
    ("a.mkv", {"hidden": 0.4, "fmt": "matroska,webm"}, "mkv")])
def test_container_of_a_clip_with_music(name: str, hides: dict, ext: str) -> None:
    assert plan("music", _hiding(name, **hides), probed("s.wav", a_stream(codec_name="pcm_s16le"))).ext == ext


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["sound", "picture"])
@pytest.mark.parametrize("order", ["late+whole", "whole+late", "late+late"])
def test_real_mkv_with_a_late_stream_is_copied_in_step(tmp_path: Path, late, kind: str, order: str) -> None:
    clips = {}
    for name, source in (("late", late(kind)), ("whole", late("none"))):
        clips[name] = tmp_path / f"{name}.mkv"
        _ff("-i", source, "-c", "copy", clips[name])
    job, res = _join(tmp_path, "join_video", [clips[c] for c in order.split("+")], video_format="keep")
    assert "ok" in res and job.plan is not None and job.plan.fast, (res, job.plan and job.plan.reasons)
    shown, heard = _flash_and_beep(res["ok"])
    assert len(shown) == len(heard) == 2 and [b - a for a, b in zip(shown, heard)] == pytest.approx([0, 0], abs=0.04)


def test_every_reason_has_its_own_sentence() -> None:
    """Every reason has its own sentence in both languages."""
    t = i18n.Translator()
    for lang in ("en", "vi"):
        t.load(lang)
        texts = {t.tr(k) for k in (TIMEBASE, ENCODER, FLAC, CUT, mg.REASON_CODEC, mg.REASON_FORMAT, mg.REASON_AUDIO)}
        assert len(texts) == 7 and not any("merge.reason" in x for x in texts)
