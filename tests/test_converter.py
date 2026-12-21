"""Tests for mat.core.converter: command builder for every preset, progress, naming, probe parsing."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from mat.core import converter as cv
from mat.core import engines, errors
from mat.core.hwaccel import HwCaps

FIX = Path(__file__).parent / "fixtures"
FF = Path(r"C:\e\ffmpeg.exe")
IN = Path(r"C:\media\clip.mp4")
OUT = Path(r"C:\out\clip.mp4")


@pytest.fixture(scope="module")
def video_info() -> cv.FileInfo:
    return cv.parse_file_info(json.loads((FIX / "ffprobe_video.json").read_text("utf-8")), IN)


@pytest.fixture(scope="module")
def flac_info() -> cv.FileInfo:
    return cv.parse_file_info(json.loads((FIX / "ffprobe_flac24.json").read_text("utf-8")), Path(r"C:\m\a.flac"))


def build(info: cv.FileInfo | None, caps: HwCaps | None = None, **kw) -> list[str]:
    opts = cv.ConvertOptions(input_path=IN, **kw)
    return cv.build_ffmpeg_args(opts, info, caps, ffmpeg=FF, output_path=OUT)


def after(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def has_seq(args: list[str], *seq: str) -> bool:
    n = len(seq)
    return any(args[i:i + n] == list(seq) for i in range(len(args) - n + 1))


# ---- probe parsing ---------------------------------------------------------------------------


def test_parse_file_info_video(video_info: cv.FileInfo) -> None:
    assert video_info.has_video and video_info.width == 640 and video_info.height == 360
    assert video_info.video is not None and video_info.video.fps == pytest.approx(25, abs=5)
    assert video_info.audio is not None and video_info.audio.codec == "opus"
    assert video_info.is_lossy_audio
    assert video_info.duration == pytest.approx(233, abs=1)


def test_parse_file_info_flac(flac_info: cv.FileInfo) -> None:
    assert not flac_info.has_video
    assert flac_info.codec == "flac" and flac_info.sample_rate == 96000 and flac_info.bit_depth == 24
    assert not flac_info.is_lossy_audio


# ---- common structure ----------------------------------------------------------------------------


@pytest.mark.parametrize("preset", list(cv.PRESETS))
def test_every_preset_builds(preset: str, video_info: cv.FileInfo) -> None:
    kind = cv.PRESETS[preset].kind
    a = build(video_info, preset=preset, kind=kind)
    assert a[0] == str(FF) and a[-1] == str(OUT)
    assert has_seq(a, "-progress", "pipe:1") and "-nostats" in a and "-y" in a and "-hide_banner" in a
    assert after(a, "-i") == str(IN)
    assert has_seq(a, "-map_metadata", "0")
    p = cv.PRESETS[preset]
    if p.vcodec and preset != "gif":
        assert after(a, "-c:v") == p.vcodec
    if p.acodec and preset != "wav":
        assert after(a, "-c:a") == p.acodec
    assert p.i18n_key == f"convert.preset.{preset}"


def test_i18n_has_every_preset(resources: Path) -> None:
    en = json.loads((resources / "i18n" / "en.json").read_text("utf-8"))
    assert [p.i18n_key for p in cv.PRESETS.values() if p.i18n_key not in en] == []


# ---- video presets ---------------------------------------------------------------------------------


def test_h264(video_info) -> None:
    a = build(video_info, preset="mp4_h264")
    assert after(a, "-c:v") == "libx264" and after(a, "-crf") == "23" and after(a, "-preset") == "medium"
    assert after(a, "-c:a") == "aac" and after(a, "-b:a") == "192k"
    assert has_seq(a, "-movflags", "+faststart")
    assert has_seq(a, "-map", "0:V:0") and has_seq(a, "-map", "0:a?")
    assert "-vf" not in a


def test_h265_4k(video_info) -> None:
    a = build(video_info, preset="mp4_h265", resolution="2160", crf=24)
    assert after(a, "-c:v") == "libx265" and after(a, "-crf") == "24"
    assert has_seq(a, "-tag:v", "hvc1")
    assert after(a, "-vf") == "scale='if(gt(iw,ih),-2,2160)':'if(gt(iw,ih),2160,-2)'"


def test_mkv_and_vp9_and_av1(video_info) -> None:
    mkv = build(video_info, preset="mkv")
    assert after(mkv, "-c:v") == "libx264" and "-movflags" not in mkv
    vp9 = build(video_info, preset="webm_vp9")
    assert after(vp9, "-c:v") == "libvpx-vp9" and after(vp9, "-crf") == "30" and has_seq(vp9, "-b:v", "0")
    assert after(vp9, "-c:a") == "libopus"
    av1 = build(video_info, preset="av1")
    assert after(av1, "-c:v") == "libsvtav1" and after(av1, "-crf") == "30" and has_seq(av1, "-preset", "8")


def test_scale_fps_trim(video_info) -> None:
    a = build(video_info, preset="mp4_h264", resolution="720", fps="30", trim_start=10.5, trim_end=20)
    assert after(a, "-vf") == cv.scale_filter(720) + ",fps=30"
    i = a.index("-i")
    assert a.index("-ss") < i and a.index("-to") < i  # input seeking
    assert after(a, "-ss") == "10.5" and after(a, "-to") == "20"


def test_gif_palette_single_command(video_info) -> None:
    a = build(video_info, preset="gif")
    fc = after(a, "-filter_complex")
    assert fc.startswith("[0:V:0]fps=12,") and "palettegen" in fc and "paletteuse" in fc
    assert "-map" not in a and "-an" in a and "-c:a" not in a
    assert "scale='" not in fc  # 360p source: no downscale needed
    b = build(replace(video_info, streams=[replace(video_info.streams[0], height=1080)]), preset="gif", fps="60")
    assert after(b, "-filter_complex").startswith("[0:V:0]fps=15," + cv.scale_filter(480, "lanczos"))


def test_audio_only_video_preset(video_info) -> None:
    a = build(video_info, preset="audio_only")
    assert "-vn" in a and after(a, "-c:a") == "aac" and after(a, "-b:a") == "256k" and "-c:v" not in a


# ---- audio presets --------------------------------------------------------------------------------


def test_mp3_320(video_info) -> None:
    a = build(video_info, kind="audio", preset="mp3_320")
    assert after(a, "-c:a") == "libmp3lame" and after(a, "-b:a") == "320k"
    assert has_seq(a, "-map", "0:a:0") and "-vn" in a and "-c:v" not in a


def test_aac_flac_alac_opus_vorbis(video_info) -> None:
    assert after(build(video_info, kind="audio", preset="aac_256"), "-b:a") == "256k"
    flac = build(video_info, kind="audio", preset="flac")
    assert has_seq(flac, "-c:a", "flac", "-compression_level", "8") or has_seq(flac, "-compression_level", "8")
    assert "-b:a" not in flac
    assert after(build(video_info, kind="audio", preset="alac"), "-c:a") == "alac"
    opus = build(video_info, kind="audio", preset="opus_160")
    assert after(opus, "-b:a") == "160k" and after(opus, "-ar") == "48000"
    assert after(build(video_info, kind="audio", preset="vorbis"), "-q:a") == "6"


@pytest.mark.parametrize(("bits", "codec"), [("16", "pcm_s16le"), ("24", "pcm_s24le"), ("32", "pcm_s32le")])
def test_wav_bit_depth(video_info, bits, codec) -> None:
    assert after(build(video_info, kind="audio", preset="wav", bit_depth=bits), "-c:a") == codec


def test_wav_keep_follows_lossless_source(flac_info, video_info) -> None:
    assert after(build(flac_info, kind="audio", preset="wav"), "-c:a") == "pcm_s24le"
    assert after(build(video_info, kind="audio", preset="wav"), "-c:a") == "pcm_s16le"  # lossy source


def test_flac_24_96(video_info) -> None:
    a = build(video_info, kind="audio", preset="flac", sample_rate="96000", bit_depth="24")
    assert has_seq(a, "-sample_fmt", "s32", "-bits_per_raw_sample", "24")
    assert after(a, "-ar") == "96000"
    assert after(build(video_info, kind="audio", preset="flac", bit_depth="16"), "-sample_fmt") == "s16"


@pytest.mark.parametrize(("bits", "fmt", "raw"), [("16", "s16p", None), ("24", "s32p", "24"), ("32", "s32p", "24")])
def test_alac_bit_depth(video_info, bits, fmt, raw) -> None:
    a = build(video_info, kind="audio", preset="alac", bit_depth=bits)
    assert after(a, "-sample_fmt") == fmt
    if raw:  # ALAC has no 32-bit mode: 32 maps to 24
        assert after(a, "-bits_per_raw_sample") == raw


def test_loudnorm_pins_sample_rate(video_info, flac_info) -> None:
    a = build(video_info, kind="audio", preset="mp3_320", loudnorm=True)
    assert after(a, "-af") == cv.LOUDNORM and after(a, "-ar") == "48000"
    b = build(flac_info, kind="audio", preset="flac", loudnorm=True)
    assert after(b, "-ar") == "96000"
    c = build(video_info, kind="audio", preset="mp3_320", sample_rate="96000")
    assert after(c, "-ar") == "48000"  # mp3 cannot exceed 48 kHz


def test_audio_bitrate_override(video_info) -> None:
    assert after(build(video_info, kind="audio", preset="mp3_320", audio_bitrate="192k"), "-b:a") == "192k"
    assert "-b:a" not in build(video_info, kind="audio", preset="flac", audio_bitrate="192k")


def test_unknown_preset() -> None:
    with pytest.raises(ValueError):
        build(None, preset="nope")


# ---- hardware encoders ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("caps", "preset", "encoder", "quality"),
    [
        (HwCaps(h264_nvenc=True, h264_qsv=True), "mp4_h264", "h264_nvenc", ("-cq", "23")),
        (HwCaps(hevc_nvenc=True), "mp4_h265", "hevc_nvenc", ("-cq", "22")),
        (HwCaps(av1_nvenc=True), "av1", "av1_nvenc", ("-cq", "30")),
        (HwCaps(h264_qsv=True, h264_amf=True), "mkv", "h264_qsv", ("-global_quality:v", "23")),
        (HwCaps(hevc_qsv=True), "mp4_h265", "hevc_qsv", ("-global_quality:v", "22")),
        (HwCaps(h264_amf=True), "mp4_h264", "h264_amf", ("-qp_i", "23")),
        (HwCaps(hevc_amf=True), "mp4_h265", "hevc_amf", ("-qp_p", "22")),
    ],
)
def test_hw_encoder_mapping(video_info, caps, preset, encoder, quality) -> None:
    a = build(video_info, caps, preset=preset)
    assert after(a, "-c:v") == encoder
    assert has_seq(a, *quality)
    assert "-crf" not in a
    if encoder.endswith("_amf"):
        assert has_seq(a, "-rc", "cqp")
    if preset == "mp4_h265":
        assert has_seq(a, "-tag:v", "hvc1")


def test_hw_disabled_or_unsupported(video_info) -> None:
    caps = HwCaps(h264_nvenc=True, hevc_nvenc=True, av1_nvenc=True)
    assert after(build(video_info, caps, preset="mp4_h264", hw_accel=False), "-c:v") == "libx264"
    assert after(build(video_info, caps, preset="webm_vp9"), "-c:v") == "libvpx-vp9"
    assert after(build(video_info, HwCaps(), preset="mp4_h265"), "-c:v") == "libx265"


# ---- naming ------------------------------------------------------------------------------------------


def test_output_path_for_suffixes() -> None:
    taken = {Path(r"C:\o\clip.mp3"), Path(r"C:\o\clip (1).mp3")}
    p = cv.output_path_for(Path(r"C:\in\clip.wav"), Path(r"C:\o"), "mp3", exists=lambda x: x in taken)
    assert p == Path(r"C:\o\clip (2).mp3")
    assert cv.output_path_for(Path(r"C:\in\clip.wav"), None, ".flac", exists=lambda x: False) == Path(r"C:\in\clip.flac")
    # same folder + same extension never targets the input itself
    assert cv.output_path_for(Path(r"C:\in\v.mp4"), None, "mp4", exists=lambda x: False) == Path(r"C:\in\v (1).mp4")


def test_reserve_output_avoids_parallel_collisions(tmp_path: Path) -> None:
    opts = cv.ConvertOptions(input_path=tmp_path / "a.wav", output_dir=tmp_path)
    p1 = cv._reserve_output(opts, "mp3")
    p2 = cv._reserve_output(opts, "mp3")
    try:
        assert p1.name == "a.mp3" and p2.name == "a (1).mp3"
    finally:
        cv._release_output(p1)
        cv._release_output(p2)


# ---- progress ----------------------------------------------------------------------------------------


def blocks(text: str) -> list[dict[str, str]]:
    out, cur = [], {}
    for line in text.splitlines():
        k, sep, v = line.strip().partition("=")
        if not sep:
            continue
        cur[k] = v
        if k == "progress":
            out.append(cur)
            cur = {}
    return out


def test_parse_ffmpeg_progress_fixture() -> None:
    bl = blocks((FIX / "ffmpeg_progress.txt").read_text("utf-8"))
    assert len(bl) > 5
    pct, speed, eta = cv.parse_ffmpeg_progress(bl[0], 3.0)
    assert 0 < pct < 100 and speed.endswith("x") and eta
    assert cv.parse_ffmpeg_progress(bl[-1], 3.0)[0] == 100.0
    assert cv.parse_ffmpeg_progress({"speed": " 0.4x", "out_time_us": "1500000", "progress": "continue"}, 3.0) == (
        50.0, "0.40x", "00:04",
    )


def test_parse_ffmpeg_progress_fallbacks() -> None:
    assert cv.parse_ffmpeg_progress({"out_time_ms": "2000000", "speed": "2x"}, 4.0)[0] == 50.0
    assert cv.parse_ffmpeg_progress({"out_time": "00:00:01.000000"}, 4.0)[0] == 25.0
    assert cv.parse_ffmpeg_progress({"out_time_us": "N/A", "speed": "N/A"}, 4.0) == (0.0, "", "")
    assert cv.parse_ffmpeg_progress({"out_time_us": "1000000"}, None) == (0.0, "", "")


def test_effective_duration(video_info) -> None:
    o = cv.ConvertOptions(input_path=IN)
    assert cv.effective_duration(o, video_info) == pytest.approx(video_info.duration)
    assert cv.effective_duration(replace(o, trim_start=10, trim_end=15), video_info) == 5
    assert cv.effective_duration(replace(o, trim_start=200), video_info) == pytest.approx(video_info.duration - 200)
    assert cv.effective_duration(replace(o, trim_end=5), None) == 5
    assert cv.effective_duration(o, None) is None


@pytest.mark.parametrize(
    ("preset", "q", "crf"),
    [("mp4_h264", 100, 18), ("mp4_h264", 0, 28), ("mp4_h265", 50, 22), ("webm_vp9", 100, 24), ("av1", 0, 38)],
)
def test_crf_for_quality(preset, q, crf) -> None:
    assert cv.crf_for_quality(preset, q) == crf


# ---- warnings / errors ----------------------------------------------------------------------------------


def test_upsample_warning(video_info, flac_info) -> None:
    o = cv.ConvertOptions(input_path=IN, kind="audio", preset="flac")
    assert cv.upsample_warning(replace(o, sample_rate="96000"), video_info) == ("convert.warn_upsample", {"codec": "opus"})
    assert cv.upsample_warning(replace(o, bit_depth="24"), video_info) is not None
    assert cv.upsample_warning(o, video_info) is None
    assert cv.upsample_warning(replace(o, sample_rate="44100"), video_info) is None  # downsample
    assert cv.upsample_warning(replace(o, sample_rate="192000"), flac_info) is None  # lossless source


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("av_interleaved_write_frame(): No space left on device", errors.DISK_FULL),
        ("C:\\out\\x.mp4: Permission denied", errors.OUTPUT_DIR),
        ("C:\\in\\x.mp4: No such file or directory", errors.FILE_NOT_FOUND),
        ("C:\\in\\x.mp4: Invalid data found when processing input", errors.PROBE_FAILED),
        ("[hevc_nvenc @ 0x] OpenEncodeSessionEx failed: unsupported device (2): (no details)", errors.FFMPEG_FAILED),
        ("Conversion failed!", errors.FFMPEG_FAILED),
    ],
)
def test_classify_ffmpeg_error(text, key) -> None:
    assert errors.classify_ffmpeg_error(text) == key


def test_hw_failure_detection() -> None:
    assert errors.looks_like_hw_failure("[h264_nvenc @ 0] No capable devices found")
    assert errors.looks_like_hw_failure("[h264_qsv @ 0] Error initializing an internal MFX session")
    assert not errors.looks_like_hw_failure("Conversion failed!")


# ---- integration with the real ffmpeg (skipped without engines) --------------------------------------

needs_ffmpeg = pytest.mark.skipif(
    engines.find("ffmpeg") is None or engines.find("ffprobe") is None, reason="ffmpeg/ffprobe not available"
)


def _make_clip(path: Path, seconds: int = 2) -> None:
    ff = engines.find("ffmpeg")
    subprocess.run(
        [str(ff), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(path)],
        check=True, capture_output=True, **engines.popen_kwargs(),
    )


@needs_ffmpeg
def test_probe_file_and_convert_job(tmp_path: Path) -> None:
    src = tmp_path / "in put.mp4"
    _make_clip(src)
    info = cv.probe_file(src)
    assert info.width == 320 and info.height == 240 and info.audio and info.audio.sample_rate == 44100
    job = cv.ConvertJob("t", cv.ConvertOptions(src, tmp_path / "o", "audio", "wav", bit_depth="24", sample_rate="96000"))
    res: dict = {}
    statuses: list[str] = []
    pcts: list[float] = []
    job.finished.connect(lambda p: res.setdefault("ok", p))
    job.failed.connect(lambda k, r: res.setdefault("fail", (k, r)))
    job.status_changed.connect(statuses.append)
    job.progress.connect(lambda p, s, e: pcts.append(p))
    job.run()
    assert "ok" in res, res
    out = cv.probe_file(Path(res["ok"]))
    assert out.audio and out.audio.codec == "pcm_s24le" and out.sample_rate == 96000
    assert statuses == ["convert.status.probing", "convert.status.converting", "convert.status.done"]
    assert pcts[-1] == 100.0
    # second run never overwrites
    job2 = cv.ConvertJob("t2", cv.ConvertOptions(src, tmp_path / "o", "audio", "wav"), info=info)
    done = []
    job2.finished.connect(done.append)
    job2.run()
    assert Path(done[0]).name == "in put (1).wav"


@needs_ffmpeg
def test_probe_file_errors(tmp_path: Path) -> None:
    with pytest.raises(cv.ConvertError) as ei:
        cv.probe_file(tmp_path / "missing.mp4")
    assert ei.value.key == errors.FILE_NOT_FOUND
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video at all")
    with pytest.raises(cv.ConvertError) as ei:
        cv.probe_file(bad)
    assert ei.value.key == errors.PROBE_FAILED and ei.value.params == {"name": "bad.mp4"}


@needs_ffmpeg
def test_convert_cancel_removes_partial(tmp_path: Path) -> None:
    src = tmp_path / "long.mp4"
    _make_clip(src, seconds=20)
    opts = cv.ConvertOptions(src, tmp_path / "o", "video", "mp4_h265", resolution="2160", hw_accel=False)
    job = cv.ConvertJob("c", opts)
    got: list[str] = []
    started = threading.Event()
    direct = Qt.ConnectionType.DirectConnection  # job.run() runs in a plain Python thread here
    job.progress.connect(lambda *a: started.set(), direct)
    job.cancelled.connect(lambda: got.append("cancelled"), direct)
    t = threading.Thread(target=job.run)
    t.start()
    assert started.wait(30), "ffmpeg never reported progress"
    job.cancel()
    t.join(30)
    assert got == ["cancelled"]
    assert job.output_path is not None and not job.output_path.exists()
    assert list((tmp_path / "o").iterdir()) == []
    time.sleep(0.2)


# =============================================================================
# Review round 1 regressions
# =============================================================================


@pytest.mark.parametrize(
    ("encoder", "crf", "value"),
    [
        ("av1_amf", 30, 121), ("av1_amf", 63, 255), ("av1_amf", 0, 0),
        ("hevc_amf", 22, 22), ("h264_amf", 60, 51),
        ("av1_qsv", 30, 24), ("av1_qsv", 63, 51), ("hevc_qsv", 22, 22), ("h264_qsv", 0, 1),
        ("av1_nvenc", 30, 30), ("hevc_nvenc", 22, 22),
    ],
)
def test_r1_hw_quality_scales(encoder, crf, value) -> None:
    """#2: av1_amf -qp_* is -1..255 and av1_qsv ICQ 1..51 while AV1 CRF is 0..63."""
    assert cv.hw_quality_value(encoder, crf) == value


def test_r1_av1_amf_args(video_info) -> None:
    a = build(video_info, HwCaps(av1_amf=True), preset="av1")
    assert after(a, "-c:v") == "av1_amf" and after(a, "-qp_i") == "121" and after(a, "-qp_p") == "121"
    assert "-qp_b" not in a
    q = build(video_info, HwCaps(av1_qsv=True), preset="av1")
    assert after(q, "-global_quality:v") == "24"


def _audio_src(rate: int, codec: str = "flac") -> cv.FileInfo:
    st = cv.StreamInfo(0, "audio", codec, None, None, None, rate, 2, 24, None, None)
    return cv.FileInfo(Path(r"C:\m\hi.flac"), 10.0, 1, "flac", None, [st])


@pytest.mark.parametrize(
    ("preset", "rate", "loudnorm", "sample_rate", "expected"),
    [
        ("aac_256", 192000, True, "keep", "48000"),
        ("aac_256", 176400, True, "keep", "44100"),
        ("aac_256", 88200, True, "keep", "88200"),
        ("aac_256", 96000, False, "192000", "48000"),
        ("aac_256", 192000, False, "keep", "48000"),  # keep but above the aac limit
        ("aac_256", 48000, False, "keep", None),
        ("audio_only", 192000, True, "keep", "48000"),
        ("mp3_320", 88200, True, "keep", "44100"),
        ("mp3_320", 96000, False, "keep", "48000"),
        ("opus_160", 44100, False, "keep", "48000"),
        ("opus_160", 96000, True, "keep", "48000"),
        ("vorbis", 192000, True, "keep", "192000"),
        ("flac", 192000, True, "keep", "192000"),
    ],
)
def test_r1_sample_rate_limits(preset, rate, loudnorm, sample_rate, expected) -> None:
    """#3: never ask an encoder for a sample rate it rejects (aac <= 96k, mp3 <= 48k, opus 48k)."""
    kind = cv.PRESETS[preset].kind
    a = build(_audio_src(rate), preset=preset, kind=kind, loudnorm=loudnorm, sample_rate=sample_rate)
    assert (after(a, "-ar") if "-ar" in a else None) == expected


def test_r1_video_preset_aac_rate_capped() -> None:
    v = cv.StreamInfo(0, "video", "h264", 1920, 1080, 25.0, None, None, None, None, None)
    a = cv.StreamInfo(1, "audio", "pcm_s24le", None, None, None, 192000, 2, 24, None, None)
    info = cv.FileInfo(IN, 10.0, 1, "mov", None, [v, a])
    args = build(info, preset="mp4_h264", loudnorm=True)
    assert after(args, "-c:a") == "aac" and after(args, "-ar") == "48000"


def test_r1_fit_sample_rate() -> None:
    assert cv.fit_sample_rate("aac", 192000) == 48000
    assert cv.fit_sample_rate("aac", 176400) == 44100
    assert cv.fit_sample_rate("aac", 96000) == 96000
    assert cv.fit_sample_rate("libmp3lame", 88200) == 44100
    assert cv.fit_sample_rate("libopus", 24000) == 24000
    assert cv.fit_sample_rate("libopus", 44100) == 48000
    assert cv.fit_sample_rate("flac", 384000) == 384000


def test_r1_lossy_keep_bit_depth_is_16(video_info, flac_info) -> None:
    """#6: lossy source + FLAC/ALAC 'keep' -> 16-bit; lossless source keeps its depth."""
    assert after(build(video_info, kind="audio", preset="flac"), "-sample_fmt") == "s16"
    assert after(build(video_info, kind="audio", preset="alac"), "-sample_fmt") == "s16p"
    assert "-sample_fmt" not in build(flac_info, kind="audio", preset="flac")


def test_r1_scale_uses_short_side(video_info) -> None:
    """#11: portrait sources scale the width (short side)."""
    assert cv.scale_filter(720) == "scale='if(gt(iw,ih),-2,720)':'if(gt(iw,ih),720,-2)'"
    portrait = replace(video_info, streams=[replace(video_info.streams[0], width=1080, height=1920)])
    gif = after(build(portrait, preset="gif"), "-filter_complex")
    assert cv.scale_filter(480, "lanczos") in gif  # short side 1080 > 480


def test_r1_maps_real_video_not_cover_art(video_info) -> None:
    """#12: 0:V:0 / [0:V:0] skip attached pictures."""
    assert has_seq(build(video_info, preset="mkv"), "-map", "0:V:0")
    assert after(build(video_info, preset="gif"), "-filter_complex").startswith("[0:V:0]")


@needs_ffmpeg
def test_r1_real_portrait_scale_and_aac_192k(tmp_path: Path) -> None:
    ff = engines.find("ffmpeg")
    src = tmp_path / "portrait.mov"
    subprocess.run(
        [str(ff), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=size=360x640:rate=25:duration=1",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=192000:duration=1",
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "pcm_s24le", "-shortest", str(src)],
        check=True, capture_output=True, **engines.popen_kwargs(),
    )
    job = cv.ConvertJob("p", cv.ConvertOptions(src, tmp_path / "o", "video", "mp4_h264", resolution="240",
                                               loudnorm=True, hw_accel=False))
    res: dict = {}
    job.finished.connect(lambda p: res.setdefault("ok", p))
    job.failed.connect(lambda k, r: res.setdefault("fail", (k, r[-800:])))
    job.run()
    assert "ok" in res, res
    out = cv.probe_file(Path(res["ok"]))
    assert (out.width, out.height) == (240, 426)
    assert out.audio and out.audio.codec == "aac" and out.sample_rate == 48000


@needs_ffmpeg
def test_r1_cancel_during_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#4: the probing step is killable by cancel()."""
    import sys

    src = tmp_path / "x.mp4"
    src.write_bytes(b"x")
    monkeypatch.setattr(cv, "probe_args", lambda path: [sys.executable, "-c", "import time; time.sleep(30)"])
    job = cv.ConvertJob("p", cv.ConvertOptions(src, tmp_path, "audio", "mp3_320"))
    got: list[str] = []
    direct = Qt.ConnectionType.DirectConnection
    job.cancelled.connect(lambda: got.append("cancelled"), direct)
    job.status_changed.connect(lambda k: got.append(k), direct)
    t = threading.Thread(target=job.run)
    t.start()
    end = time.monotonic() + 10
    while job._proc is None and time.monotonic() < end:  # noqa: SLF001
        time.sleep(0.02)
    t0 = time.monotonic()
    job.cancel()
    t.join(10)
    assert not t.is_alive() and time.monotonic() - t0 < 5
    assert got == ["convert.status.probing", "cancelled"]


def test_r1_job_never_detects_hardware(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, video_info) -> None:
    """#4: caps None -> CPU encoder, no hwaccel.detect() inside the job."""
    from mat.core import hwaccel

    monkeypatch.setattr(hwaccel, "detect", lambda *a, **k: pytest.fail("job must not detect hardware"))
    job = cv.ConvertJob("h", cv.ConvertOptions(IN, tmp_path, "video", "mp4_h264", hw_accel=True), info=video_info)
    captured: dict = {}

    def fake_run(self, ffmpeg, opts, caps):
        captured["caps"] = caps
        self.partial_path.write_bytes(b"x")
        return 0, False

    monkeypatch.setattr(engines, "find", lambda name: Path(r"C:\e\ffmpeg.exe"))
    monkeypatch.setattr(cv.ConvertJob, "_run_ffmpeg", fake_run)
    job.run()
    assert captured["caps"] is None and job.state == "done"


# =============================================================================
# QA round 1 (m8): write <stem>.mat-part.<ext>, rename on success
# =============================================================================


def test_qa_partial_path_for() -> None:
    assert cv.partial_path_for(Path(r"C:\o\clip (1).mp4")) == Path(r"C:\o\clip (1).mat-part.mp4")
    assert cv.partial_path_for(Path(r"C:\o\a.b.m4a")).name == "a.b.mat-part.m4a"


@needs_ffmpeg
def test_qa_convert_writes_partial_then_renames(tmp_path: Path) -> None:
    src = tmp_path / "clip.mp4"
    _make_clip(src, seconds=4)
    out = tmp_path / "o"
    job = cv.ConvertJob("p", cv.ConvertOptions(src, out, "video", "mp4_h264", resolution="480", hw_accel=False))
    during: list[list[str]] = []
    direct = Qt.ConnectionType.DirectConnection
    job.progress.connect(lambda *a: during.append(sorted(p.name for p in out.iterdir())), direct)
    res: dict = {}
    job.finished.connect(lambda p: res.setdefault("ok", p), direct)
    job.run()
    assert res["ok"] == str(out / "clip.mp4")
    mid = [names for names in during if names and names != ["clip.mp4"]]
    assert mid and all(names == ["clip.mat-part.mp4"] for names in mid)  # final name never seen mid-run
    assert sorted(p.name for p in out.iterdir()) == ["clip.mp4"]
    assert cv.probe_file(out / "clip.mp4").has_video


def test_qa_commit_when_final_name_got_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, video_info) -> None:
    job = cv.ConvertJob("t", cv.ConvertOptions(IN, tmp_path, "video", "mp4_h264", hw_accel=False), info=video_info)

    def fake_run(self, ffmpeg, opts, caps):
        self.partial_path.write_bytes(b"new")
        self.output_path.write_bytes(b"someone else")  # another program grabbed the name meanwhile
        return 0, False

    monkeypatch.setattr(engines, "find", lambda name: Path(r"C:\e\ffmpeg.exe"))
    monkeypatch.setattr(cv.ConvertJob, "_run_ffmpeg", fake_run)
    got: list[str] = []
    job.finished.connect(got.append)
    job.run()
    assert got == [str(tmp_path / "clip (1).mp4")]
    assert (tmp_path / "clip.mp4").read_bytes() == b"someone else"
    assert (tmp_path / "clip (1).mp4").read_bytes() == b"new"
    assert not list(tmp_path.glob("*.mat-part.*"))


def test_qa_failed_convert_removes_partial_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, video_info) -> None:
    job = cv.ConvertJob("f", cv.ConvertOptions(IN, tmp_path, "video", "mp4_h264", hw_accel=False), info=video_info)

    def fake_run(self, ffmpeg, opts, caps):
        self.partial_path.write_bytes(b"half")
        self._emit_log("Conversion failed!")
        return 1, False

    monkeypatch.setattr(engines, "find", lambda name: Path(r"C:\e\ffmpeg.exe"))
    monkeypatch.setattr(cv.ConvertJob, "_run_ffmpeg", fake_run)
    job.run()
    assert job.state == "failed" and list(tmp_path.iterdir()) == []


# =============================================================================
# QA round 1 (m12): AAC in video presets really gets -b:a (QSV leaked -global_quality to aac)
# =============================================================================

_HW_CASES = [(f"{c}_{v}", preset) for c, preset in (("h264", "mp4_h264"), ("hevc", "mp4_h265"), ("av1", "av1"))
             for v in ("nvenc", "qsv", "amf")]


@pytest.mark.parametrize(("encoder", "preset"), _HW_CASES)
def test_qa_hw_args_never_leak_generic_options_to_audio(video_info, encoder, preset) -> None:
    caps = HwCaps(**{encoder: True})
    a = build(video_info, caps, preset=preset)
    generic = {"-global_quality", "-q", "-qscale", "-b", "-maxrate", "-bufsize", "-compression_level"}
    assert not generic & set(a), a
    assert after(a, "-c:a") == "aac" and after(a, "-b:a") == "192k"


def _qsv_ok() -> bool:
    ff = engines.find("ffmpeg")
    if ff is None:
        return False
    from mat.core import hwaccel

    return hwaccel.test_encoder(ff, "hevc_qsv", timeout=20)


@needs_ffmpeg
def test_qa_aac_bitrate_with_hw_args(tmp_path: Path) -> None:
    """Real ffmpeg: AAC 192k stays ~192k next to the HW quality option (QSV when present, else the
    same generic-option situation reproduced on the CPU)."""
    ff = engines.find("ffmpeg")
    src = tmp_path / "s.mkv"
    subprocess.run(
        [str(ff), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=6",
         "-f", "lavfi", "-i", "anoisesrc=color=pink:sample_rate=48000:duration=6:amplitude=0.3",
         "-ac", "2", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "flac", "-shortest", str(src)],
        check=True, capture_output=True, **engines.popen_kwargs(),
    )
    caps = HwCaps(hevc_qsv=True) if _qsv_ok() else None
    info = cv.probe_file(src)
    out = tmp_path / "o.mp4"
    args = cv.build_ffmpeg_args(cv.ConvertOptions(src, tmp_path, "video", "mp4_h265", hw_accel=caps is not None),
                                info, caps, ffmpeg=ff, output_path=out)
    if caps is None:  # no QSV: put the same scoped option on the CPU encoder to keep the check meaningful
        i = args.index("-c:a")
        args[i:i] = ["-global_quality:v", "22"]
    subprocess.run(args, check=True, capture_output=True, **engines.popen_kwargs())
    probe = subprocess.run(
        [str(ff.with_name("ffprobe.exe")), "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=bit_rate", "-of", "csv=p=0", str(out)], capture_output=True, text=True, check=True)
    assert int(probe.stdout.strip()) > 170_000, probe.stdout


# =============================================================================
# Merge (08-merge §2.4): rotation, sample aspect ratio, colour transfer
# =============================================================================


def _probe_video(**extra) -> dict:
    stream = {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720,
              "avg_frame_rate": "30/1", "pix_fmt": "yuv420p"}
    stream.update(extra)
    return {"format": {"duration": "3.0"}, "streams": [stream, {"index": 1, "codec_type": "audio",
                                                                "codec_name": "aac", "sample_rate": "48000"}]}


@pytest.mark.parametrize(
    ("extra", "rotation"),
    [
        ({}, 0),
        ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": -90}]}, 270),
        ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 90}]}, 90),
        ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 180}]}, 180),
        ({"side_data_list": [{"side_data_type": "Display Matrix", "rotation": -180}]}, 180),
        ({"tags": {"rotate": "90"}}, 90),
        ({"tags": {"rotate": "270"}}, 270),
        ({"side_data_list": [{"side_data_type": "CPB"}], "tags": {"rotate": "-90"}}, 270),
        ({"tags": {"rotate": "oops"}}, 0),
    ],
)
def test_merge_rotation_parsed(extra, rotation) -> None:
    info = cv.parse_file_info(_probe_video(**extra), IN)
    assert info.video is not None and info.video.rotation == rotation
    assert info.audio is not None and info.audio.rotation == 0


@pytest.mark.parametrize(("sar", "expected"), [("1:1", "1:1"), ("0:1", "1:1"), ("4:3", "4:3"), ("N/A", ""),
                                               (None, "")])
def test_merge_sar_parsed(sar, expected) -> None:
    extra = {} if sar is None else {"sample_aspect_ratio": sar}
    info = cv.parse_file_info(_probe_video(**extra), IN)
    assert info.video is not None and info.video.sar == expected


def test_merge_color_transfer_parsed() -> None:
    info = cv.parse_file_info(_probe_video(color_transfer="smpte2084", pix_fmt="yuv420p10le"), IN)
    assert info.video is not None and info.video.color_transfer == "smpte2084"
    assert cv.parse_file_info(_probe_video(), IN).video.color_transfer == ""  # type: ignore[union-attr]
    audio_only = cv.parse_file_info({"format": {}, "streams": [{"index": 0, "codec_type": "audio", "codec_name": "aac",
                                                                "sample_aspect_ratio": "1:1"}]}, IN)
    assert audio_only.audio is not None and audio_only.audio.sar == "" and audio_only.audio.color_transfer == ""


@needs_ffmpeg
def test_merge_real_rotation_and_sar(tmp_path: Path) -> None:
    ff = engines.find("ffmpeg")
    src = tmp_path / "flat.mp4"
    _make_clip(src, seconds=1)
    rotated = tmp_path / "rot.mp4"
    subprocess.run([str(ff), "-hide_banner", "-loglevel", "error", "-y", "-display_rotation", "90", "-i", str(src),
                    "-c", "copy", str(rotated)], check=True, capture_output=True, **engines.popen_kwargs())
    info = cv.probe_file(rotated)
    assert info.video is not None and info.video.rotation in (90, 270) and info.video.sar == "1:1"
    assert cv.probe_file(src).video.rotation == 0  # type: ignore[union-attr]
