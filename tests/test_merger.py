"""Tests for mat.core.merger: plan_merge / build_merge_args for every mode and branch, helpers,
and MergeJob against the real bundled ffmpeg (skipped without engines)."""

from __future__ import annotations

import math
import re
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from mat.core import converter as cv
from mat.core import engines, errors, paths, settings
from mat.core import merger as mg
from mat.core.converter import FileInfo, StreamInfo
from mat.core.hwaccel import HwCaps

FF = Path(r"C:\e\ffmpeg.exe")
WORK = Path(r"C:\w\proc-merge-abc")
OUT = Path(r"C:\out\x - merged.mat-part.mp4")


# ---- builders ----------------------------------------------------------------------------------


def vs(codec: str = "h264", w: int = 1920, h: int = 1080, fps: float | None = 30.0, dur: float | None = 8.0,
       profile: str = "High", pix: str = "yuv420p", rot: int = 0, sar: str = "1:1", trc: str = "",
       index: int = 0) -> StreamInfo:
    return StreamInfo(index, "video", codec, w, h, fps, None, None, None, None, None, False, profile, pix, "",
                      dur, rot, sar, trc)


def aus(codec: str = "aac", sr: int = 48000, ch: int = 2, dur: float | None = 8.0, bits: int | None = None,
        index: int = 1) -> StreamInfo:
    return StreamInfo(index, "audio", codec, None, None, None, sr, ch, bits, None, None, False, "LC", "", "", dur)


def fi(path: str, *streams: StreamInfo, dur: float | None = None) -> FileInfo:
    if dur is None:
        dur = max((s.duration or 0 for s in streams), default=0) or None
    return FileInfo(Path(path), dur, 1000, "mov,mp4,m4a,3gp,3g2,mj2", None, list(streams))


def clip(path: str = r"C:\v\a.mp4", dur: float = 8.0, audio: bool = True, **kw) -> FileInfo:
    streams = [vs(dur=dur, **kw)]
    if audio:
        streams.append(aus(dur=dur))
    return fi(path, *streams)


def song(path: str = r"C:\m\s.mp3", dur: float = 20.0, codec: str = "mp3", sr: int = 44100, ch: int = 2,
         bits: int | None = None) -> FileInfo:
    return fi(path, aus(codec, sr, ch, dur, bits, index=0))


def opts_for(mode: str, infos, **kw) -> mg.MergeOptions:
    inputs = kw.pop("inputs", None) or tuple(mg.MergeInput(i.path) for i in infos)
    return mg.MergeOptions(mode, tuple(inputs), **kw)  # type: ignore[arg-type]


def plan(mode: str, infos, **kw) -> mg.MergePlan:
    return mg.plan_merge(opts_for(mode, infos, **kw), infos)


def build(p: mg.MergePlan, caps: HwCaps | None = None) -> mg.MergeCommand:
    return mg.build_merge_args(p, ffmpeg=FF, output_path=OUT, work_dir=WORK, caps=caps)


def after(args, flag: str, nth: int = 0) -> str:
    idx = [i for i, a in enumerate(args) if a == flag][nth]
    return args[idx + 1]


def has_seq(args, *seq: str) -> bool:
    args = list(args)
    n = len(seq)
    return any(args[i:i + n] == list(seq) for i in range(len(args) - n + 1))


def graph_of(cmd: mg.MergeCommand, i: int = 0) -> str:
    return dict((p.name, t) for p, t in cmd.files)[Path(after(cmd.passes[i], "-/filter_complex")).name]


def keys(items) -> list[str]:
    return [k for k, _ in items]


# =============================================================================
# Small helpers
# =============================================================================


def test_fmt_s() -> None:
    assert [mg.fmt_s(x) for x in (1.5, 2, 0.3333, 0, -1, 12.0004, 0.0004)] == ["1.5", "2", "0.333", "0", "0", "12",
                                                                                 "0"]


def test_joined_duration_and_xfade_offsets() -> None:
    assert mg.joined_duration([6, 5.5, 4, 3], overlap=1) == pytest.approx(15.5)
    assert mg.joined_duration([4, 4, 4], gap=2) == 16
    assert mg.joined_duration([]) == 0
    assert mg.xfade_offsets([6, 5.5, 4, 3], 1) == pytest.approx([5, 9.5, 12.5])
    assert mg.xfade_offsets([2.0], 1) == []


def test_estimate_memory_matches_measurements() -> None:
    """08-merge §6.4: estimate 2499/3922 MB at 2160p x 12, model 600 + 40F + N*k*F."""
    assert mg.estimate_memory_mb(3840, 2160, 12, False) == pytest.approx(2499, abs=3)
    assert mg.estimate_memory_mb(3840, 2160, 12, True) == pytest.approx(3922, abs=3)
    assert mg.estimate_memory_mb(1920, 1080, 50, True) <= mg.MEM_BUDGET_MB


@pytest.mark.parametrize(("w", "h", "trans", "n"), [(3840, 2160, False, 25), (3840, 2160, True, 12),
                                                     (2560, 1440, True, 31)])
def test_max_clips_for(w, h, trans, n) -> None:
    assert mg.max_clips_for(w, h, trans) == n
    assert mg.estimate_memory_mb(w, h, n, trans) <= mg.MEM_BUDGET_MB < mg.estimate_memory_mb(w, h, n + 1, trans)
    assert mg.max_clips_for(1920, 1080, True) >= 50


def test_fps_expr() -> None:
    assert mg.fps_expr(29.97) == "30000/1001"
    assert mg.fps_expr(23.976) == "24000/1001"
    assert mg.fps_expr(59.94) == "60000/1001"
    assert mg.fps_expr(25.0) == "25" and mg.fps_expr(60) == "60"
    assert mg.fps_expr(12.5) == "12.5"
    assert mg.fps_expr(None) == "30" and mg.fps_expr(1000) == "30"


def test_display_size_rotation() -> None:
    assert mg.display_size(vs(w=1280, h=720, rot=90)) == (720, 1280)
    assert mg.display_size(vs(w=1280, h=720, rot=270)) == (720, 1280)
    assert mg.display_size(vs(w=1280, h=720, rot=180)) == (1280, 720)


def test_sanitize_and_default_stem() -> None:
    assert mg.sanitize_stem('a<b>:c"d/e\\f|g?h*i') == "a_b__c_d_e_f_g_h_i"
    assert mg.sanitize_stem("  name. ") == "name"
    assert mg.sanitize_stem("CON") == "_CON"
    assert mg.sanitize_stem("...") == ""
    assert len(mg.sanitize_stem("x" * 400)) == mg.MAX_STEM
    assert mg.default_output_stem(Path(r"C:\v\Phim 'hay' tiếng Việt.mp4")) == "Phim 'hay' tiếng Việt - merged"


def test_merged_output_path_uniqueness_and_sources() -> None:
    taken = {Path(r"C:\o\a - merged.mp4"), Path(r"C:\o\a - merged (1).mp4")}
    p = mg.merged_output_path(Path(r"C:\v\a.mp4"), Path(r"C:\o"), "mp4", exists=lambda q: q in taken)
    assert p == Path(r"C:\o\a - merged (2).mp4")
    assert mg.merged_output_path(Path(r"C:\v\a.mp4"), None, ".mkv", exists=lambda q: False) == Path(
        r"C:\v\a - merged.mkv")
    # a name equal to a source file is never returned (case-insensitive)
    p = mg.merged_output_path(Path(r"C:\v\a.mp4"), None, "mp4", name="B", sources=[Path(r"C:\v\b.MP4")],
                              exists=lambda q: False)
    assert p == Path(r"C:\v\B (1).mp4")
    assert mg.merged_output_path(Path(r"C:\v\a.mp4"), None, "mp4", name="my: mix", exists=lambda q: False).name == \
        "my_ mix.mp4"


def test_concat_quote_unicode_and_apostrophe() -> None:
    p = Path(r"C:\Phim\clip 'một' tiếng Việt.mp4")
    assert mg.concat_quote(p) == "file 'C:\\Phim\\clip '\\''một'\\'' tiếng Việt.mp4'"
    paths_ = [Path(rf"C:\d\{i:02d} l'été.mp4") for i in range(50)]
    text = mg.concat_list_text(paths_)
    lines = text.split("\n")
    assert lines[0] == "ffconcat version 1.0" and len(lines) == 52 and lines[-1] == ""
    assert lines[1] == "file 'C:\\d\\00 l'\\''été.mp4'"


def test_from_settings_defaults_and_overrides(tmp_path: Path) -> None:
    s = settings.Settings()
    inputs = [mg.MergeInput(Path(r"C:\v\a.mp4")), mg.MergeInput(Path(r"C:\m\b.mp3"))]
    o = mg.MergeOptions.from_settings("music", inputs, s)
    assert o.inputs == tuple(inputs) and o.output_dir is None
    assert (o.music_mix, o.orig_volume, o.music_volume, o.music_length, o.music_loop, o.fade_out, o.fade_in) == (
        True, 100, 40, "video", True, 2, 0)
    assert (o.transition, o.transition_s, o.frame, o.fps, o.video_format) == ("none", 1.0, "first", "first", "mp4_h264")
    assert (o.quality, o.hw_accel) == (s.convert_quality, s.hw_accel)
    assert (o.crossfade_s, o.gap_s, o.loudnorm, o.audio_format, o.sample_rate, o.bit_depth) == (
        0, 0, False, "auto", "keep", "keep")
    assert (o.audio_offset, o.mux_length, o.share_mp4) == (0.0, "video", False)
    s2 = settings.Settings(convert_output_dir=str(tmp_path), merge_transition="fade", merge_transition_ms=1500,
                           convert_quality=80, hw_accel=False, merge_audio_format="flac")
    o2 = mg.MergeOptions.from_settings("join_video", inputs, s2, music_start=3.5, output_name="mix",
                                       frame="720")
    assert o2.output_dir == tmp_path and o2.transition == "fade" and o2.transition_s == 1.5
    assert o2.quality == 80 and o2.hw_accel is False and o2.audio_format == "flac"
    assert o2.music_start == 3.5 and o2.output_name == "mix" and o2.frame == "720" and o2.mode == "join_video"


# =============================================================================
# plan_merge: common validation
# =============================================================================


@pytest.mark.parametrize(("mode", "n", "key", "param"), [
    ("music", 1, errors.MERGE_TOO_FEW, {"min": "2"}),
    ("mux", 3, errors.MERGE_TOO_MANY, {"max": "2"}),
    ("join_video", 51, errors.MERGE_TOO_MANY, {"max": "50"}),
    ("join_audio", 101, errors.MERGE_TOO_MANY, {"max": "100"}),
    ("join_audio", 0, errors.MERGE_TOO_FEW, {"min": "2"}),
])
def test_input_count_limits(mode, n, key, param) -> None:
    infos = [clip(rf"C:\v\{i}.mp4") for i in range(n)]
    p = plan(mode, infos)
    assert not p.ok and p.errors[0] == (key, param)


def test_probe_failed_for_missing_info() -> None:
    a, b = clip(r"C:\v\a.mp4"), clip(r"C:\v\b.mp4")
    o = opts_for("join_video", [a, b])
    p = mg.plan_merge(o, [a, None])
    assert p.errors == ((errors.PROBE_FAILED, {"name": "b.mp4"}),)
    p = mg.plan_merge(o, [a])  # list still being probed: missing entries are not ready
    assert keys(p.errors) == [errors.PROBE_FAILED]


def test_bad_output_name() -> None:
    infos = [clip(r"C:\v\a.mp4"), clip(r"C:\v\b.mp4")]
    assert plan("join_video", infos, output_name="...").errors[-1] == (errors.MERGE_BAD_NAME, {})
    assert plan("join_video", infos, output_name="ok name").ok


def test_unknown_mode_and_build_with_errors_raise() -> None:
    with pytest.raises(ValueError):
        mg.plan_merge(mg.MergeOptions("nope"), [])  # type: ignore[arg-type]
    p = plan("music", [clip()])
    with pytest.raises(ValueError):
        build(p)


# =============================================================================
# A: music
# =============================================================================


def music_plan(v: FileInfo | None = None, m: FileInfo | None = None, **kw) -> mg.MergePlan:
    v = v or clip(r"C:\v\vid.mp4", dur=60.0)
    m = m or song(dur=20.0)
    return plan("music", [v, m], **kw)


def test_music_default_loop_mix_fade() -> None:
    p = music_plan()
    assert p.ok and not p.fast and p.video_copy and p.reasons == ()
    assert p.duration == 60 and p.ext == "mp4" and p.audio_codec == "aac" and p.video_preset is None
    cmd = build(p)
    a = cmd.passes[0]
    assert a[:7] == (str(FF), "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1", "-y")
    assert after(a, "-i") == r"C:\v\vid.mp4" and after(a, "-i", 1) == r"C:\m\s.mp3"
    assert "-ss" not in a and "-stream_loop" not in a
    assert after(a, "-/filter_complex") == str(WORK / "music.fg.txt")
    assert has_seq(a, "-map", "0:V:0", "-c:v", "copy") and has_seq(a, "-map", "[aout]", "-c:a", "aac", "-b:a", "256k")
    assert after(a, "-t") == "60" and has_seq(a, "-map_metadata", "0") and has_seq(a, "-movflags", "+faststart")
    assert a[-1] == str(OUT)
    g = graph_of(cmd)
    assert g.startswith("[1:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"aloop=loop=-1:size={math.ceil(21 * 48000)},volume=0.4,afade=t=out:st=58:d=2,"
                        "apad=whole_dur=60,atrim=end=60[m];\n")
    assert "[0:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume=1,apad=whole_dur=60," \
           "atrim=end=60[o]" in g
    assert f"[o][m]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,{mg.LIMITER}[aout]" in g
    assert "tpad" not in g and str(Path("C:/")) not in g  # never a path inside the graph
    assert cmd.durations == (60,) and cmd.weights == (1.0,) and cmd.encoder is None and not cmd.is_hw


def test_music_replace_volume_start_at_fade_in_no_loop() -> None:
    p = music_plan(music_mix=False, music_volume=200, music_start=3, music_at=5, fade_in=2, fade_out=0,
                   music_loop=False)
    a = build(p).passes[0]
    g = graph_of(build(p))
    assert has_seq(a, "-ss", "3", "-i", r"C:\m\s.mp3")
    assert "aloop" not in g and "[0:a:0]" not in g and "amix" not in g
    assert "afade=t=in:st=0:d=2,volume=2,adelay=delays=5000:all=1,apad=whole_dur=60" in g
    assert f"[m]{mg.LIMITER}[aout]" in g
    assert p.segments[1] == mg.Segment(1, 3.0, 17.0, False, True)


def test_music_limiter_per_output_codec() -> None:
    """QA v1.1.0 Q3: lossy outputs get the band-limited -2.5 dBFS limiter, FLAC keeps -1 dBFS full band."""
    assert "alimiter=limit=0.75" in mg.LIMITER and mg.LIMITER.startswith("lowpass=f=18000")
    assert mg.LIMITER_LOSSLESS == "alimiter=limit=0.891:level=0:latency=1"
    webm = fi(r"C:\v\a.webm", vs("vp9", profile="Profile 0", dur=60), aus("opus", dur=60))
    g = graph_of(build(music_plan(webm, song(r"C:\m\s.mp3"))))
    assert f"{mg.LIMITER}[aout]" in g
    mkv = fi(r"C:\v\a.mkv", vs(dur=60), aus(dur=60))
    p = music_plan(mkv, song(r"C:\m\s.flac", codec="flac", bits=16))
    a, g = build(p).passes[0], graph_of(build(p))
    assert has_seq(a, "-c:a", "flac") and f"normalize=0,{mg.LIMITER_LOSSLESS}[aout]" in g and "lowpass" not in g


def test_music_fade_out_where_music_stops() -> None:
    g = graph_of(build(music_plan(music_loop=False, music_at=3)))  # music 3..23 s inside a 60 s video
    assert "afade=t=out:st=21:d=2" in g


@pytest.mark.parametrize(("length", "v", "m", "at", "expected", "extend"), [
    ("video", 60, 20, 0, 60, False),
    ("video", 8, 20, 0, 8, False),  # music longer than the video: cut
    ("music", 8, 20, 0, 20, True),  # video shorter: last frame held
    ("music", 60, 20, 0, 20, False),  # video longer: cut to the music
    ("shorter", 60, 20, 5, 25, False),
    ("shorter", 8, 20, 0, 8, False),
])
def test_music_length(length, v, m, at, expected, extend) -> None:
    p = music_plan(clip(r"C:\v\vid.mp4", dur=v), song(dur=m), music_length=length, music_at=at)
    assert p.ok and p.duration == expected and (p.reasons == (mg.REASON_EXTEND_VIDEO,)) == extend
    assert p.video_copy == (not extend)
    assert after(build(p).passes[0], "-t") == mg.fmt_s(expected)


def test_music_extend_video_reencodes_with_convert_encoder() -> None:
    p = music_plan(clip(r"C:\v\vid.mp4", dur=8), song(dur=20), music_length="music", quality=50)
    assert p.video_preset == "mp4_h264"
    cmd = build(p)
    a, g = cmd.passes[0], graph_of(cmd)
    assert "[0:V:0]tpad=stop_mode=clone:stop_duration=12.1,trim=end=20[vout]" in g
    assert has_seq(a, "-map", "[vout]", "-c:v", "libx264", "-crf", "23", "-preset", "medium", "-pix_fmt", "yuv420p")
    assert "-c:v" in a and "copy" not in a[a.index("-c:v") + 1]
    assert cmd.encoder == "libx264" and not cmd.is_hw
    hw = build(p, HwCaps(h264_nvenc=True))
    assert hw.encoder == "h264_nvenc" and hw.is_hw and has_seq(hw.passes[0], "-c:v", "h264_nvenc")
    assert build(replace(p, options=replace(p.options, hw_accel=False)), HwCaps(h264_nvenc=True)).encoder == "libx264"


def test_music_extend_presets_follow_container() -> None:
    def preset(path, vcodec="h264"):
        v = fi(path, vs(codec=vcodec, dur=8), aus(dur=8))
        return music_plan(v, song(dur=20), music_length="music").video_preset

    assert preset(r"C:\v\a.mp4", "hevc") == "mp4_h265"
    assert preset(r"C:\v\a.webm", "vp9") == "webm_vp9"
    assert preset(r"C:\v\a.mkv") == "mkv"
    p = music_plan(fi(r"C:\v\a.mp4", vs(codec="hevc", dur=8)), song(dur=20), music_length="music")
    assert has_seq(build(p).passes[0], "-tag:v", "hvc1")


@pytest.mark.parametrize(("path", "music", "ext", "acodec", "br"), [
    (r"C:\v\a.mp4", song(), "mp4", "aac", "256k"),
    (r"C:\v\a.MOV", song(), "mov", "aac", "256k"),
    (r"C:\v\a.m4v", song(), "m4v", "aac", "256k"),
    (r"C:\v\a.webm", song(), "webm", "libopus", "192k"),
    (r"C:\v\a.mkv", song(), "mkv", "aac", "256k"),
    (r"C:\v\a.mkv", song(codec="flac", bits=24), "mkv", "flac", None),
    (r"C:\v\a.mkv", song(codec="pcm_s16le"), "mkv", "flac", None),
    (r"C:\v\a.avi", song(), "mkv", "aac", "256k"),
])
def test_music_container_and_audio_codec(path, music, ext, acodec, br) -> None:
    p = music_plan(clip(path, dur=10), music)
    assert p.ext == ext and p.audio_codec == acodec
    a = build(p).passes[0]
    assert after(a, "-c:a") == acodec and (after(a, "-b:a") if "-b:a" in a else None) == br
    assert ("-movflags" in a) == (ext in ("mp4", "mov", "m4v"))


def test_music_hevc_copy_gets_hvc1_tag() -> None:
    p = music_plan(fi(r"C:\v\a.mp4", vs(codec="hevc", dur=10), aus(dur=10)), song())
    assert has_seq(build(p).passes[0], "-c:v", "copy", "-tag:v", "hvc1")


def test_music_long_track_uses_stream_loop() -> None:
    p = music_plan(clip(r"C:\v\vid.mp4", dur=3600), song(dur=1500), music_start=10)
    cmd = build(p)
    # review #5: the skipped intro must not come back each round -> cut the usable part first, loop that
    assert len(cmd.passes) == 2 and cmd.weights == mg.MUSIC_PREPASS_WEIGHTS
    pre, main = cmd.passes
    trimmed = str(WORK / "music.flac")
    assert has_seq(pre, "-ss", "10", "-i", r"C:\m\s.mp3", "-map", "0:a:0")
    assert pre[-1] == trimmed and has_seq(pre, "-c:a", "flac")
    assert has_seq(main, "-stream_loop", "-1", "-i", trimmed)
    assert r"C:\m\s.mp3" not in main and "-ss" not in main
    assert cmd.durations == (1490.0, 3600.0)
    assert "aloop" not in graph_of(cmd, 1)


def test_music_long_track_without_skip_still_cuts_once() -> None:
    cmd = build(music_plan(clip(r"C:\v\vid.mp4", dur=3600), song(dur=1500)))
    assert len(cmd.passes) == 2 and "-ss" not in cmd.passes[0]


def test_music_short_loop_stays_single_pass() -> None:
    cmd = build(music_plan(clip(r"C:\v\vid.mp4", dur=600), song(dur=100), music_start=10))
    assert len(cmd.passes) == 1 and "aloop" in graph_of(cmd)


def test_music_silent_video_warns_and_replaces() -> None:
    p = music_plan(fi(r"C:\v\silent.mp4", vs(dur=4)), song(dur=20))
    assert p.ok and p.warnings == ((mg.WARN_NO_ORIG_AUDIO, {}),)
    assert "[0:a:0]" not in graph_of(build(p))


def test_music_errors() -> None:
    no_video = song(r"C:\m\only.mp3")
    p = music_plan(no_video, song())
    assert p.errors == ((errors.MERGE_NEED_VIDEO, {"name": "only.mp3"}),)
    p = music_plan(clip(), fi(r"C:\v\mute.mp4", vs()))
    assert p.errors == ((errors.MERGE_NEED_AUDIO, {"name": "mute.mp4"}),)
    p = music_plan(music_start=19.6)
    assert p.errors == ((errors.MERGE_MUSIC_START, {"name": "s.mp3"}),)
    assert music_plan(music_at=60).errors == ((errors.MERGE_MUSIC_AT, {}),)
    assert music_plan(music_at=60, music_length="shorter").errors == ((errors.MERGE_MUSIC_AT, {}),)
    assert music_plan(music_at=60, music_length="music").ok  # video is extended up to the music


def test_music_uses_video_stream_duration() -> None:
    v = fi(r"C:\v\a.mp4", vs(dur=9.5), aus(dur=10.0), dur=10.0)
    assert music_plan(v, song()).duration == 9.5
    v2 = fi(r"C:\v\a.mkv", vs(dur=None), aus(dur=None), dur=12.0)  # no stream duration -> container
    assert music_plan(v2, song()).duration == 12.0


def test_music_video_file_as_music_source() -> None:
    p = music_plan(clip(r"C:\v\vid.mp4", dur=10), clip(r"C:\v\other.mp4", dur=30))
    assert p.ok and "[1:a:0]" in graph_of(build(p))


# =============================================================================
# D: mux
# =============================================================================


def mux_plan(vcodec="vp9", acodec="opus", vdur=10.0, adur=10.0, vpath=r"C:\y\v.webm", apath=r"C:\y\a.webm",
             **kw) -> mg.MergePlan:
    v = fi(vpath, vs(codec=vcodec, dur=vdur))
    a = fi(apath, aus(codec=acodec, dur=adur, index=0))
    return plan("mux", [v, a], **kw)


@pytest.mark.parametrize(("v", "a", "ext"), [
    ("vp9", "opus", "webm"), ("vp8", "vorbis", "webm"), ("av1", "opus", "mp4"), ("h264", "aac", "mp4"),
    ("hevc", "mp3", "mp4"), ("h264", "flac", "mp4"), ("h264", "alac", "mp4"), ("vp9", "aac", "mkv"),
    ("h264", "pcm_s16le", "mkv"), ("mpeg4", "aac", "mkv"), ("h264", "vorbis", "mkv"),
])
def test_mux_auto_container(v, a, ext) -> None:
    p = mux_plan(v, a)
    assert p.ok and p.fast and p.video_copy and p.ext == ext and p.audio_codec == "copy"
    args = build(p).passes[0]
    assert has_seq(args, "-map", "0:V:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "copy")
    assert has_seq(args, "-map_metadata", "0") and ("-movflags" in args) == (ext == "mp4")
    assert ("-tag:v" in args) == (v == "hevc" and ext == "mp4")


def test_mux_share_mp4() -> None:
    p = mux_plan("vp9", "opus", share_mp4=True)
    assert p.ok and not p.fast and p.video_copy and p.ext == "mp4" and p.reasons == (mg.REASON_SHARE_AUDIO,)
    assert has_seq(build(p).passes[0], "-c:v", "copy", "-c:a", "aac", "-b:a", "256k")
    p2 = mux_plan("h264", "aac", share_mp4=True)
    assert p2.fast and p2.audio_codec == "copy" and p2.ext == "mp4"
    p3 = mux_plan("mpeg4", "aac", share_mp4=True)
    assert p3.errors == ((errors.MERGE_SHARE_MP4_VIDEO, {"codec": "mpeg4"}),)


def test_mux_offsets() -> None:
    plus = build(mux_plan(audio_offset=0.5)).passes[0]
    assert has_seq(plus, "-itsoffset", "0.5", "-i", r"C:\y\a.webm")
    minus = build(mux_plan(audio_offset=-0.5)).passes[0]
    assert has_seq(minus, "-seek2any", "1", "-ss", "0.5", "-i", r"C:\y\a.webm")
    assert "-itsoffset" not in minus
    zero = build(mux_plan()).passes[0]
    assert "-itsoffset" not in zero and "-ss" not in zero
    assert mux_plan(audio_offset=-0.5).segments[1] == mg.Segment(1, 0.5, 9.5, False, True)


def test_mux_length_and_offset_errors() -> None:
    assert mux_plan(vdur=10, adur=12).duration == 10
    assert mux_plan(vdur=10, adur=12, mux_length="shorter").duration == 10
    assert mux_plan(vdur=10, adur=6, mux_length="shorter").duration == 6
    assert mux_plan(vdur=10, adur=6, mux_length="shorter", audio_offset=1).duration == 7
    assert mux_plan(vdur=10, adur=6, mux_length="shorter", audio_offset=-1).duration == 5
    assert after(build(mux_plan(vdur=10, adur=6, mux_length="shorter")).passes[0], "-t") == "6"
    assert mux_plan(audio_offset=10.5).errors == ((errors.MERGE_OFFSET, {}),)
    assert mux_plan(adur=3, audio_offset=-2.6).errors == ((errors.MERGE_OFFSET, {}),)
    assert mux_plan(audio_offset=-10).ok is False  # 10 s file shifted 10 s earlier: nothing left
    assert mux_plan(adur=30, audio_offset=-10).ok


def test_mux_need_streams() -> None:
    v = fi(r"C:\y\a.m4a", aus(index=0))
    a = fi(r"C:\y\v.mp4", vs())
    assert keys(plan("mux", [v, a]).errors) == [errors.MERGE_NEED_VIDEO, errors.MERGE_NEED_AUDIO]


# =============================================================================
# B: join_video
# =============================================================================


def three(**kw) -> list[FileInfo]:
    return [clip(rf"C:\v\c{i}.mp4", dur=d, **kw) for i, d in enumerate((8.0, 5.0, 8.0))]


def test_join_video_fast_path() -> None:
    infos = three()
    p = plan("join_video", infos)
    assert p.ok and p.fast and p.video_copy and p.reasons == () and p.ext == "mp4"
    assert p.duration == 21 and p.audio_codec == "copy" and p.video_preset is None and not p.two_pass
    cmd = build(p)
    a = cmd.passes[0]
    assert has_seq(a, "-f", "concat", "-safe", "0", "-i", str(WORK / "list.txt"))
    assert has_seq(a, "-map", "0:0", "-map", "0:1", "-c", "copy", "-map_metadata", "-1")
    assert has_seq(a, "-movflags", "+faststart") and a[-1] == str(OUT)
    assert cmd.files == ((WORK / "list.txt", mg.concat_list_text([i.path for i in infos])),)


def test_join_video_fast_formats() -> None:
    assert plan("join_video", three(), video_format="mkv").ext == "mkv"
    hevc = three(codec="hevc", profile="Main")
    assert not plan("join_video", hevc).fast
    p = plan("join_video", hevc, video_format="mp4_h265")
    assert p.fast and has_seq(build(p).passes[0], "-tag:v", "hvc1")
    vp9 = [fi(rf"C:\v\c{i}.webm", vs(codec="vp9", profile="Profile 0", dur=4), aus("opus", dur=4)) for i in range(2)]
    assert plan("join_video", vp9).reasons == (mg.REASON_FORMAT,)
    keep = plan("join_video", vp9, video_format="keep")
    assert keep.fast and keep.ext == "webm"
    avi = [fi(rf"C:\v\c{i}.avi", vs(codec="mpeg4", dur=4), aus("mp3", dur=4)) for i in range(2)]
    assert plan("join_video", avi, video_format="keep").ext == "mkv"
    no_audio = [clip(rf"C:\v\s{i}.mp4", audio=False) for i in range(2)]
    pa = plan("join_video", no_audio)
    assert pa.fast and pa.audio_codec == "" and "0:1" not in build(pa).passes[0]


@pytest.mark.parametrize(("change", "reason"), [
    (dict(codec="hevc"), mg.REASON_CODEC),
    (dict(profile="Main"), mg.REASON_CODEC),
    (dict(pix="yuv420p10le"), mg.REASON_CODEC),
    (dict(w=1280, h=720), mg.REASON_SIZE),
    (dict(sar="4:3"), mg.REASON_SIZE),
    (dict(fps=60.0), mg.REASON_FPS),
    (dict(rot=90), mg.REASON_ROTATION),
])
def test_join_video_reencode_reasons_video(change, reason) -> None:
    infos = [clip(r"C:\v\a.mp4"), clip(r"C:\v\b.mp4", **change)]
    p = plan("join_video", infos)
    assert not p.fast and reason in p.reasons and p.video_preset == "mp4_h264"


def test_join_video_explicit_frame_or_fps_needs_reencode() -> None:
    infos = three()  # 1920x1080 30 fps, identical
    assert plan("join_video", infos, frame="1080", fps="30").fast
    assert plan("join_video", infos, frame="720").reasons == (mg.REASON_SIZE,)
    assert plan("join_video", infos, fps="60").reasons == (mg.REASON_FPS,)
    assert plan("join_video", infos, frame="largest").fast
    rotated = [clip(rf"C:\v\r{i}.mp4", rot=90) for i in range(2)]  # shown as 1080x1920
    assert plan("join_video", rotated, frame="1080").fast


def test_join_video_fps_tolerance_and_sar_default() -> None:
    infos = [clip(r"C:\v\a.mp4", fps=29.97), clip(r"C:\v\b.mp4", fps=29.975, sar="")]
    assert plan("join_video", infos).fast


def test_join_video_reasons_audio_trim_transition() -> None:
    a, b = clip(r"C:\v\a.mp4"), clip(r"C:\v\b.mp4", audio=False)
    assert plan("join_video", [a, b]).reasons == (mg.REASON_MIXED_AUDIO,)
    c = fi(r"C:\v\c.mp4", vs(), aus(sr=44100))
    assert plan("join_video", [a, c]).reasons == (mg.REASON_AUDIO,)
    d = fi(r"C:\v\d.mp4", vs(), aus(codec="opus"))
    assert mg.REASON_AUDIO in plan("join_video", [a, d]).reasons
    trimmed = opts_for("join_video", [a, a], inputs=(mg.MergeInput(a.path, 1.0), mg.MergeInput(a.path)))
    assert mg.plan_merge(trimmed, [a, a]).reasons == (mg.REASON_TRIM,)
    assert plan("join_video", [a, a], transition="fade").reasons == (mg.REASON_TRANSITION,)
    # a trim end equal to the file end is "no trim"
    same = opts_for("join_video", [a, a], inputs=(mg.MergeInput(a.path, 0, 8.0), mg.MergeInput(a.path, None, 7.99)))
    assert mg.plan_merge(same, [a, a]).fast


def test_join_video_reencode_single_pass_command() -> None:
    land = clip(r"C:\v\land.mp4", dur=8.0)
    portrait = fi(r"C:\v\portrait 'q' tiếng Việt.mp4", vs(w=720, h=1280, dur=6.0), aus(sr=44100, ch=1, dur=6.0))
    silent = fi(r"C:\v\silent60.mp4", vs(w=1280, h=720, fps=60.0, dur=4.0))
    rotated = fi(r"C:\v\rot.mp4", vs(w=1280, h=720, rot=90, dur=3.0), aus(dur=3.0))
    infos = [land, portrait, silent, rotated]
    inputs = (mg.MergeInput(land.path, 1, 7), mg.MergeInput(portrait.path, 0.5), mg.MergeInput(silent.path),
              mg.MergeInput(rotated.path))
    p = mg.plan_merge(opts_for("join_video", infos, inputs=inputs), infos)
    assert p.ok and not p.fast and (p.width, p.height, p.fps) == (1920, 1080, 30)
    assert p.duration == pytest.approx(18.5) and p.audio_codec == "aac" and not p.two_pass
    assert set(p.reasons) >= {mg.REASON_SIZE, mg.REASON_FPS, mg.REASON_ROTATION, mg.REASON_MIXED_AUDIO,
                              mg.REASON_TRIM}
    cmd = build(p)
    a = cmd.passes[0]
    assert has_seq(a, "-ss", "1", "-t", "6", "-i", str(land.path))
    assert has_seq(a, "-ss", "0.5", "-t", "5.5", "-i", str(portrait.path))
    assert has_seq(a, "-t", "4", "-i", str(silent.path)) and has_seq(a, "-t", "3", "-i", str(rotated.path))
    assert has_seq(a, "-map", "[vout]", "-map", "[aout]", "-c:v", "libx264")
    assert has_seq(a, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-map_metadata", "-1")
    g = graph_of(cmd)
    assert ("[0:V:0]fps=30:start_time=0,scale=1920:1080:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p,"
            "tpad=stop_mode=clone:stop_duration=6,trim=duration=6,setpts=PTS-STARTPTS[v0]") in g
    assert "[1:a:0]aresample=async=1:first_pts=0:osr=48000,aformat=sample_fmts=fltp:channel_layouts=stereo," \
           "apad=whole_dur=5.5," \
           "atrim=duration=5.5,asetpts=PTS-STARTPTS[a1]" in g
    assert "anullsrc=r=48000:cl=stereo,atrim=duration=4[a2]" in g
    assert "[v0][a0][v1][a1][v2][a2][v3][a3]concat=n=4:v=1:a=1[vc][aout];\n[vc]format=yuv420p[vout]" in g
    assert "tiếng" not in g and "C:" not in g


def test_join_video_frames_and_fps() -> None:
    a = clip(r"C:\v\a.mp4", w=1280, h=720, fps=29.97)
    b = clip(r"C:\v\b.mp4", w=1920, h=1080)
    port = clip(r"C:\v\p.mp4", w=720, h=1280)
    rot = clip(r"C:\v\r.mp4", w=1281, h=721, rot=90)
    assert (plan("join_video", [a, b]).width, plan("join_video", [a, b]).height) == (1280, 720)
    p = plan("join_video", [a, b], frame="largest")
    assert (p.width, p.height) == (1920, 1080)
    assert (plan("join_video", [rot, b]).width, plan("join_video", [rot, b]).height) == (720, 1280)  # even, rotated
    p = plan("join_video", [port, b], frame="2160")
    assert (p.width, p.height) == (2160, 3840)
    p = plan("join_video", [a, b], frame="720")
    assert (p.width, p.height) == (1280, 720)
    p = plan("join_video", [a, b])
    assert p.fps == 30 and "fps=30000/1001:" in graph_of(build(p))
    p = plan("join_video", [a, b], fps="60")
    assert p.fps == 60 and "fps=60:" in graph_of(build(p))


def test_join_video_transition_two_passes() -> None:
    infos = [clip(rf"C:\v\c{i}.mp4", dur=d) for i, d in enumerate((6.0, 5.5, 4.0, 3.0))]
    infos[2] = fi(infos[2].path, vs(dur=4.0))  # one clip without sound
    p = plan("join_video", infos, transition="fadeblack", transition_s=1.0)
    assert p.ok and p.two_pass and p.duration == pytest.approx(15.5)
    cmd = build(p)
    assert len(cmd.passes) == 2 and cmd.weights == (0.1, 0.9) and cmd.durations == (15.5, 15.5)
    p1, p2 = cmd.passes
    audio = str(WORK / "audio.m4a")
    assert has_seq(p1, "-map", "[aout]", "-c:a", "aac", "-b:a", "192k", audio) and p1[-1] == audio
    assert "-c:v" not in p1
    assert has_seq(p2, "-i", audio, "-/filter_complex", str(WORK / "video.fg.txt"))
    assert has_seq(p2, "-map", "[vout]", "-map", "4:a:0") and has_seq(p2, "-c:a", "copy", "-shortest")
    assert p2[-1] == str(OUT)
    g1, g2 = graph_of(cmd, 0), graph_of(cmd, 1)
    assert "[a0][a1]acrossfade=d=1:c1=tri:c2=tri[ax1]" in g1 and "[ax2][a3]acrossfade=d=1:c1=tri:c2=tri[aout]" in g1
    assert "anullsrc=r=48000:cl=stereo,atrim=duration=4[a2]" in g1 and "[0:V:0]" not in g1
    assert "[v0][v1]xfade=transition=fadeblack:duration=1:offset=5[vx1]" in g2
    assert "[vx1][v2]xfade=transition=fadeblack:duration=1:offset=9.5[vx2]" in g2
    assert "[vx2][v3]xfade=transition=fadeblack:duration=1:offset=12.5[vx]" in g2
    assert g2.endswith("[vx]format=yuv420p[vout]\n") and "acrossfade" not in g2
    assert {f.name for f, _ in cmd.files} == {"audio.fg.txt", "video.fg.txt"}


def test_join_video_transition_without_audio_is_one_pass() -> None:
    infos = [fi(rf"C:\v\s{i}.mp4", vs(dur=4.0)) for i in range(3)]
    p = plan("join_video", infos, transition="slideleft", transition_s=0.5)
    assert p.ok and not p.two_pass and p.audio_codec == "" and p.duration == pytest.approx(11)
    cmd = build(p)
    assert len(cmd.passes) == 1 and "[aout]" not in cmd.passes[0]
    assert "xfade=transition=slideleft:duration=0.5:offset=3.5" in graph_of(cmd)
    p2 = plan("join_video", infos, transition="none", frame="720")
    assert p2.reasons == (mg.REASON_SIZE,)
    g = graph_of(build(p2))
    assert "[v0][v1][v2]concat=n=3:v=1:a=0[vc]" in g and "anullsrc" not in g


def test_join_video_transition_range_is_clamped() -> None:
    infos = three()
    assert plan("join_video", infos, transition="fade", transition_s=5).duration == pytest.approx(21 - 4)
    assert plan("join_video", infos, transition="fade", transition_s=0.1).duration == pytest.approx(21 - 1)


def test_join_video_segment_vs_transition() -> None:
    infos = [clip(r"C:\v\a.mp4", dur=8), clip(r"C:\v\mid.mp4", dur=2.0), clip(r"C:\v\c.mp4", dur=8)]
    p = plan("join_video", infos, transition="fade", transition_s=1.0)
    assert p.errors == ((errors.MERGE_SEGMENT_VS_TRANSITION, {"name": "mid.mp4"}),)
    infos2 = [clip(r"C:\v\first.mp4", dur=1.0), clip(r"C:\v\b.mp4", dur=8)]
    p2 = plan("join_video", infos2, transition="fade", transition_s=1.0)
    assert p2.errors == ((errors.MERGE_SEGMENT_VS_TRANSITION, {"name": "first.mp4"}),)


def test_join_video_trim_errors() -> None:
    a, b = clip(r"C:\v\a.mp4", dur=8), clip(r"C:\v\b.mp4", dur=8)

    def errs(*inputs):
        return mg.plan_merge(opts_for("join_video", [a, b], inputs=inputs), [a, b]).errors

    assert errs(mg.MergeInput(a.path, 5, 4), mg.MergeInput(b.path)) == ((errors.MERGE_TRIM_ORDER, {"name": "a.mp4"}),)
    assert errs(mg.MergeInput(a.path, 9), mg.MergeInput(b.path)) == ((errors.MERGE_TRIM_RANGE, {"name": "a.mp4"}),)
    assert errs(mg.MergeInput(a.path), mg.MergeInput(b.path, None, 9)) == (
        (errors.MERGE_TRIM_RANGE, {"name": "b.mp4"}),)
    assert errs(mg.MergeInput(a.path, -1), mg.MergeInput(b.path)) == ((errors.MERGE_TRIM_RANGE, {"name": "a.mp4"}),)
    assert errs(mg.MergeInput(a.path, 2, 2.3), mg.MergeInput(b.path)) == (
        (errors.MERGE_SEGMENT_SHORT, {"name": "a.mp4"}),)
    tiny = clip(r"C:\v\tiny.mp4", dur=0.3)
    assert plan("join_video", [tiny, b]).errors == ((errors.MERGE_SEGMENT_SHORT, {"name": "tiny.mp4"}),)
    # invalid trims still give a usable total (whole file) for the page
    p = mg.plan_merge(opts_for("join_video", [a, b], inputs=(mg.MergeInput(a.path, 5, 4), mg.MergeInput(b.path))),
                      [a, b])
    assert p.duration == 16


def test_join_video_need_video() -> None:
    p = plan("join_video", [clip(r"C:\v\a.mp4"), song(r"C:\m\x.mp3")])
    assert p.errors == ((errors.MERGE_NEED_VIDEO, {"name": "x.mp3"}),)


def test_join_video_too_heavy_and_hdr() -> None:
    uhd = [clip(rf"C:\v\u{i}.mp4", w=3840, h=2160, dur=4, audio=i % 2 == 0) for i in range(13)]
    p = plan("join_video", uhd, transition="fade")
    assert (errors.MERGE_TOO_HEAVY, {"max": "12"}) in p.errors and p.mem_estimate_mb > mg.MEM_BUDGET_MB
    assert plan("join_video", uhd[:12], transition="fade").ok
    p = plan("join_video", uhd * 2)
    assert (errors.MERGE_TOO_HEAVY, {"max": "25"}) in p.errors
    hdr = [clip(r"C:\v\hdr.mp4", pix="yuv420p10le", trc="smpte2084"), clip(r"C:\v\sdr.mp4", w=1280, h=720),
           clip(r"C:\v\hlg.mp4", trc="arib-std-b67")]
    p = plan("join_video", hdr)
    assert p.warnings == ((mg.WARN_HDR, {"name": "hdr.mp4"}), (mg.WARN_HDR, {"name": "hlg.mp4"}))


def test_join_video_keep_falls_back_and_formats() -> None:
    a, b = clip(r"C:\v\a.mov"), clip(r"C:\v\b.mov", w=1280, h=720)
    p = plan("join_video", [a, b], video_format="keep")
    assert not p.fast and p.video_preset == "mp4_h264" and p.ext == "mp4"
    p = plan("join_video", [a, b], video_format="mp4_h265")
    a265 = build(p).passes[0]
    assert p.ext == "mp4" and has_seq(a265, "-c:v", "libx265") and has_seq(a265, "-tag:v", "hvc1")
    p = plan("join_video", [a, b], video_format="mkv")
    assert p.ext == "mkv" and "-movflags" not in build(p).passes[0]


def test_join_video_hw_encoder_and_quality() -> None:
    p = plan("join_video", [clip(r"C:\v\a.mp4"), clip(r"C:\v\b.mp4", w=1280, h=720)], quality=100)
    cpu = build(p).passes[0]
    assert has_seq(cpu, "-c:v", "libx264", "-crf", "18")
    qsv = build(p, HwCaps(h264_qsv=True))
    assert qsv.is_hw and qsv.encoder == "h264_qsv"
    assert has_seq(qsv.passes[0], "-global_quality:v", "18") and has_seq(qsv.passes[0], "-pix_fmt", "nv12")


def test_join_video_50_unicode_paths_fit_the_command_line() -> None:
    long_dir = "C:\\Người dùng\\Video 'tuyển tập' " + "rất dài " * 10
    infos = [clip(f"{long_dir}\\{i:02d} - clip 'một' tiếng Việt có dấu.mp4", dur=2.0, w=1280 + 2 * (i % 2))
             for i in range(50)]
    p = plan("join_video", infos, transition="fade", transition_s=0.5)
    assert p.ok and p.two_pass and p.duration == pytest.approx(100 - 49 * 0.5)
    cmd = build(p)
    for args in cmd.passes:
        assert len(subprocess.list2cmdline(list(args))) < mg.CMDLINE_LIMIT
    fast = plan("join_video", [clip(i.path, dur=2.0) for i in infos])
    assert fast.fast and len(subprocess.list2cmdline(list(build(fast).passes[0]))) < 1000


def test_command_too_long_raises() -> None:
    long_dir = "C:\\" + "x" * 240
    infos = [clip(f"{long_dir}\\{'y' * 400}{i}.mp4", dur=2.0, w=1280 + 2 * (i % 2)) for i in range(50)]
    p = plan("join_video", infos)
    assert p.ok
    with pytest.raises(mg.CommandTooLongError):
        build(p)
    assert issubclass(mg.CommandTooLongError, ValueError)


# =============================================================================
# C: join_audio
# =============================================================================


@pytest.mark.parametrize(("codec", "ext"), [("mp3", "mp3"), ("aac", "m4a"), ("alac", "m4a"),
                                            ("opus", "opus"), ("pcm_s16le", "wav"), ("pcm_s24le", "wav")])
def test_join_audio_fast(codec, ext) -> None:
    infos = [song(rf"C:\m\{i}.x", 4.0, codec=codec) for i in range(3)]
    p = plan("join_audio", infos, audio_format="keep", output_name="Mix 'A'")
    assert p.ok and p.fast and p.ext == ext and p.duration == 12 and p.audio_codec == "copy"
    cmd = build(p)
    a = cmd.passes[0]
    assert has_seq(a, "-f", "concat", "-safe", "0", "-i", str(WORK / "list.txt"), "-map", "0:0", "-c", "copy")
    assert has_seq(a, "-map_metadata", "-1", "-metadata", "title=Mix 'A'")
    assert ("-movflags" in a) == (ext == "m4a")
    assert has_seq(a, "-rf64", "auto") == (ext == "wav")


def test_join_audio_fast_needs_known_codec_and_keep() -> None:
    infos = [song(rf"C:\m\{i}.wma", 4.0, codec="wmav2") for i in range(2)]
    assert plan("join_audio", infos, audio_format="keep").reasons == (mg.REASON_FORMAT,)
    mp3 = [song(rf"C:\m\{i}.mp3", 4.0) for i in range(2)]
    assert plan("join_audio", mp3).reasons == (mg.REASON_FORMAT,)  # auto -> re-encode
    title = build(plan("join_audio", mp3, audio_format="keep")).passes[0]
    assert after(title, "-metadata") == "title=0 - merged"


@pytest.mark.parametrize(("kw", "reason"), [
    (dict(crossfade_s=3), mg.REASON_CROSSFADE), (dict(gap_s=2), mg.REASON_GAP), (dict(loudnorm=True), mg.REASON_LOUDNORM),
])
def test_join_audio_option_reasons(kw, reason) -> None:
    infos = [song(rf"C:\m\{i}.mp3", 10.0) for i in range(2)]
    assert plan("join_audio", infos, audio_format="keep", **kw).reasons == (reason,)


def test_join_audio_param_reasons() -> None:
    a = song(r"C:\m\a.mp3", 10.0)
    assert plan("join_audio", [a, song(r"C:\m\b.flac", 10, codec="flac")], audio_format="keep").reasons[0] == \
        mg.REASON_CODEC
    assert plan("join_audio", [a, song(r"C:\m\b.mp3", 10, sr=48000)], audio_format="keep").reasons == (
        mg.REASON_SAMPLE_RATE,)
    assert plan("join_audio", [a, song(r"C:\m\b.mp3", 10, ch=1)], audio_format="keep").reasons == (mg.REASON_AUDIO,)


def test_join_audio_reencode_crossfade_flac_hi_res() -> None:
    a = song(r"C:\m\a.mp3", 20.0, sr=44100)
    b = song(r"C:\m\b.flac", 15.0, codec="flac", sr=96000, bits=24)
    c = song(r"C:\m\c.mp3", 10.0)
    infos = [a, b, c]
    inputs = (mg.MergeInput(a.path, 2, 15), mg.MergeInput(b.path, 1), mg.MergeInput(c.path))
    p = mg.plan_merge(opts_for("join_audio", infos, inputs=inputs, crossfade_s=3, audio_format="flac"), infos)
    assert p.ok and not p.fast and p.ext == "flac" and p.audio_codec == "flac"
    assert p.duration == pytest.approx(13 + 14 + 10 - 2 * 3)
    assert p.warnings == ((mg.WARN_LOSSY_TO_LOSSLESS, {}),)
    cmd = build(p)
    args = cmd.passes[0]
    assert has_seq(args, "-ss", "2", "-t", "13", "-i", str(a.path)) and has_seq(args, "-ss", "1", "-t", "14")
    assert has_seq(args, "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24")
    assert has_seq(args, "-compression_level", "8", "-ar", "96000", "-map_metadata", "-1")
    g = graph_of(cmd)
    assert "[0:a:0]aresample=96000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad=whole_dur=13," \
           "atrim=duration=13,asetpts=PTS-STARTPTS[a0]" in g
    assert "[a0][a1]acrossfade=d=3:c1=tri:c2=tri[x1];\n[x1][a2]acrossfade=d=3:c1=tri:c2=tri[aout]" in g


def test_join_audio_gap_loudnorm_mp3() -> None:
    infos = [song(rf"C:\m\{i}.mp3", 4.0) for i in range(3)]
    p = plan("join_audio", infos, gap_s=2, loudnorm=True, audio_format="mp3_320")
    assert p.duration == 16 and p.ext == "mp3"
    cmd = build(p)
    g = graph_of(cmd)
    assert g.startswith(f"[0:a:0]{cv.LOUDNORM},aresample=44100,")
    assert "anullsrc=r=44100:cl=stereo,atrim=duration=2[g0]" in g and "[g2]" not in g
    assert "[a0][g0][a1][g1][a2]concat=n=5:v=0:a=1[aout]" in g
    args = cmd.passes[0]
    assert has_seq(args, "-c:a", "libmp3lame", "-b:a", "320k", "-id3v2_version", "3", "-ar", "44100")
    # crossfade wins over gap
    assert plan("join_audio", infos, gap_s=2, crossfade_s=1).duration == 10


@pytest.mark.parametrize(("sources", "fmt", "rate", "bits", "codec_args"), [
    ([("mp3", 44100, None), ("aac", 48000, None)], "auto", "44100", "keep", ["-c:a", "libmp3lame"]),
    ([("flac", 96000, 24), ("pcm_s16le", 44100, 16)], "auto", "keep", "keep",
     ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"]),
    ([("flac", 44100, 16), ("flac", 48000, 16)], "wav", "keep", "keep", ["-c:a", "pcm_s16le"]),
    ([("flac", 192000, 24), ("mp3", 44100, None)], "wav", "keep", "keep", ["-c:a", "pcm_s24le"]),
    ([("mp3", 44100, None), ("mp3", 44100, None)], "flac", "keep", "keep", ["-c:a", "flac", "-sample_fmt", "s16"]),
    ([("pcm_s32le", 48000, 32), ("flac", 48000, 24)], "alac", "keep", "keep",
     ["-c:a", "alac", "-sample_fmt", "s32p", "-bits_per_raw_sample", "24"]),
    ([("flac", 48000, 16), ("flac", 48000, 16)], "flac", "keep", "32",
     ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"]),
    ([("pcm_s32le", 48000, 32), ("flac", 48000, 24)], "auto", "keep", "keep",
     ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"]),
    ([("pcm_s32le", 48000, 32), ("flac", 48000, 24)], "wav", "keep", "keep", ["-c:a", "pcm_s32le"]),
    ([("flac", 96000, 24), ("flac", 96000, 24)], "opus_160", "keep", "keep", ["-c:a", "libopus", "-b:a", "160k"]),
    ([("flac", 96000, 24), ("flac", 96000, 24)], "vorbis", "keep", "keep", ["-c:a", "libvorbis", "-q:a", "6"]),
    ([("flac", 192000, 24), ("flac", 96000, 24)], "aac_256", "keep", "keep", ["-c:a", "aac", "-b:a", "256k"]),
])
def test_join_audio_targets(sources, fmt, rate, bits, codec_args) -> None:
    infos = [song(rf"C:\m\{i}.x", 5.0, codec=c, sr=sr, bits=b) for i, (c, sr, b) in enumerate(sources)]
    p = plan("join_audio", infos, audio_format=fmt, sample_rate=rate, bit_depth=bits, crossfade_s=1)
    args = build(p).passes[0]
    assert has_seq(args, *codec_args)
    if fmt == "auto":
        assert p.ext == ("flac" if all(c not in cv.LOSSY_AUDIO_CODECS for c, _, _ in sources) else "mp3")
    wanted = int(rate) if rate != "keep" else max(sr for _, sr, _ in sources)
    assert after(args, "-ar") == str(cv.fit_sample_rate(p.audio_codec, wanted))
    preset = fmt if fmt != "auto" else ("flac" if p.ext == "flac" else "mp3_320")
    if cv.PRESETS[preset].lossless:
        assert "-b:a" not in args


def test_join_audio_mono_and_video_sources() -> None:
    infos = [song(rf"C:\m\{i}.mp3", 4.0, ch=1) for i in range(2)]
    g = graph_of(build(plan("join_audio", infos)))
    assert "channel_layouts=mono" in g
    vids = [clip(r"C:\v\a.mp4", dur=5), fi(r"C:\v\b.mp4", vs(dur=7), aus(sr=44100, ch=1, dur=7))]
    p = plan("join_audio", vids, audio_format="opus_160")
    assert p.ok and p.ext == "opus" and p.duration == 12 and p.segments[0].has_video
    a = build(p).passes[0]
    assert after(a, "-ar") == "48000" and "channel_layouts=stereo" in graph_of(build(p))


def test_join_audio_errors() -> None:
    a, b = song(r"C:\m\a.mp3", 10), song(r"C:\m\b.mp3", 4)
    assert plan("join_audio", [a, fi(r"C:\v\mute.mp4", vs())]).errors == (
        (errors.MERGE_NEED_AUDIO, {"name": "mute.mp4"}),)
    assert plan("join_audio", [a, b], crossfade_s=4).errors == (
        (errors.MERGE_SEGMENT_VS_TRANSITION, {"name": "b.mp3"}),)
    assert plan("join_audio", [a, b], crossfade_s=3).ok
    mid = [a, b, a]
    assert plan("join_audio", mid, crossfade_s=2).errors == ((errors.MERGE_SEGMENT_VS_TRANSITION, {"name": "b.mp3"}),)


def test_join_audio_100_tracks() -> None:
    infos = [song(rf"C:\Nhạc\Album 'hay'\{i:03d} bài hát tiếng Việt.mp3", 3.0) for i in range(100)]
    p = plan("join_audio", infos, audio_format="mp3_320")
    assert p.ok and p.duration == 300
    args = build(p).passes[0]
    assert len(subprocess.list2cmdline(list(args))) < mg.CMDLINE_LIMIT
    assert "concat=n=100:v=0:a=1[aout]" in graph_of(build(p))
    assert plan("join_audio", infos, audio_format="keep").fast


# =============================================================================
# i18n: every key the core can return exists in both languages
# =============================================================================


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_every_merge_key_is_translated(resources: Path, lang: str) -> None:
    import json

    table = json.loads((resources / "i18n" / f"{lang}.json").read_text("utf-8"))
    flat = set(table) if all(isinstance(v, str) for v in table.values()) else set()
    if not flat:  # nested layout
        def walk(node, prefix=""):
            for k, v in node.items():
                key = f"{prefix}.{k}" if prefix else k
                if isinstance(v, dict):
                    yield from walk(v, key)
                else:
                    yield key
        flat = set(walk(table))
    wanted = set(errors.MERGE_KEYS) | {v for k, v in vars(mg).items()
                                       if k.startswith(("REASON_", "WARN_", "STATUS_")) and isinstance(v, str)}
    assert not sorted(wanted - flat)


# =============================================================================
# converter: new StreamInfo fields are parsed
# =============================================================================


def test_new_stream_fields_default() -> None:
    s = vs()
    assert (s.rotation, s.sar, s.color_transfer) == (0, "1:1", "")
    assert StreamInfo(0, "audio", "aac", None, None, None, 48000, 2, None, None, None).rotation == 0


# =============================================================================
# Integration with the real ffmpeg (skipped without engines)
# =============================================================================

needs_ffmpeg = pytest.mark.skipif(
    engines.find("ffmpeg") is None or engines.find("ffprobe") is None, reason="ffmpeg/ffprobe not available"
)


def _ff(*args: str) -> None:
    ff = engines.find("ffmpeg")
    subprocess.run([str(ff), "-hide_banner", "-loglevel", "error", "-y", *args], check=True, capture_output=True,
                   **engines.popen_kwargs())


def make_video(path: Path, seconds: float, size: str = "320x240", rate: int = 25, audio: bool = True,
               freq: int = 440) -> Path:
    args = ["-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}:duration={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={seconds}"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "25"]
    if audio:
        args += ["-c:a", "aac", "-ac", "2", "-shortest"]
    _ff(*args, str(path))
    return path


def make_audio(path: Path, seconds: float, codec: list[str], rate: int = 44100, freq: int = 330) -> Path:
    _ff("-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate={rate}:duration={seconds}", "-ac", "2", *codec,
        str(path))
    return path


def run_job(o: mg.MergeOptions, infos=None) -> tuple[mg.MergeJob, dict, list[str], list[float]]:
    job = mg.MergeJob("j" + str(time.monotonic_ns()), o, infos=infos)
    res: dict = {}
    statuses: list[str] = []
    pcts: list[float] = []
    job.finished.connect(lambda p: res.setdefault("ok", p))
    job.failed.connect(lambda k, r: res.setdefault("fail", (k, r[-1500:])))
    job.status_changed.connect(statuses.append)
    job.progress.connect(lambda p, s, e: pcts.append(p))
    job.run()
    return job, res, statuses, pcts


def _no_temp_left() -> None:
    tmp = paths.temp_dir()
    assert not list(tmp.glob(f"{mg.WORK_DIR_PREFIX}*")) if tmp.exists() else True


@needs_ffmpeg
def test_real_music_mix_loop(tmp_path: Path) -> None:
    v = make_video(tmp_path / "vid.mp4", 4)
    m = make_audio(tmp_path / "nhạc 'intro'.mp3", 1.5, ["-c:a", "libmp3lame"])
    o = mg.MergeOptions("music", (mg.MergeInput(v), mg.MergeInput(m)), output_dir=tmp_path / "o", fade_out=1)
    job, res, statuses, pcts = run_job(o)
    assert "ok" in res, res
    out = Path(res["ok"])
    assert out.name == "vid - merged.mp4" and statuses == [mg.STATUS_PROBING, mg.STATUS_MERGING, mg.STATUS_DONE]
    assert pcts[-1] == 100.0 and pcts == sorted(pcts)
    info, src = cv.probe_file(out), cv.probe_file(v)
    assert info.duration == pytest.approx(4.0, abs=0.1)
    assert info.video and info.video.codec == "h264" and info.audio and info.audio.codec == "aac"
    assert info.audio.sample_rate == 48000 and info.audio.channels == 2
    assert src.video is not None and info.video.duration == pytest.approx(src.video.duration, abs=0.05)
    assert sorted(p.name for p in (tmp_path / "o").iterdir()) == ["vid - merged.mp4"]
    _no_temp_left()


@needs_ffmpeg
def test_real_join_video_fast_unicode_names(tmp_path: Path) -> None:
    src = make_video(tmp_path / "base.mp4", 2)
    clips = []
    for name in ("01 clip 'một' tiếng Việt.mp4", "02 l'été.mp4", "03 plain.mp4"):
        dst = tmp_path / name
        dst.write_bytes(src.read_bytes())
        clips.append(dst)
    infos = [cv.probe_file(c) for c in clips]
    o = mg.MergeOptions("join_video", tuple(mg.MergeInput(c) for c in clips), output_dir=tmp_path / "o")
    p = mg.plan_merge(o, infos)
    assert p.fast, p.reasons
    hashes = [c.read_bytes() for c in clips]
    job, res, statuses, _ = run_job(o, infos)
    assert "ok" in res, res
    assert statuses == [mg.STATUS_MERGING, mg.STATUS_DONE]
    out = cv.probe_file(Path(res["ok"]))
    assert out.duration == pytest.approx(6.0, abs=0.1) and out.video and out.video.codec == "h264"
    assert [c.read_bytes() for c in clips] == hashes  # sources untouched
    _no_temp_left()


@needs_ffmpeg
def test_real_join_video_reencode_transition_two_pass(tmp_path: Path) -> None:
    a = make_video(tmp_path / "land.mp4", 3, "320x240", 25)
    b = make_video(tmp_path / "portrait.mp4", 2.5, "240x320", 30, freq=880)
    c = make_video(tmp_path / "silent.mp4", 2, "320x180", 50, audio=False)
    o = mg.MergeOptions("join_video", (mg.MergeInput(a, 0.5), mg.MergeInput(b), mg.MergeInput(c)),
                        output_dir=tmp_path / "o", transition="fade", transition_s=0.5, hw_accel=False, quality=0)
    job, res, statuses, pcts = run_job(o)
    assert "ok" in res, res
    plan_ = job.plan
    assert plan_ is not None and plan_.two_pass and plan_.duration == pytest.approx(2.5 + 2.5 + 2 - 1.0)
    assert statuses == [mg.STATUS_PROBING, mg.STATUS_MERGING_AUDIO, mg.STATUS_MERGING, mg.STATUS_DONE]
    assert pcts == sorted(pcts) and pcts[-1] == 100.0
    assert any(10.0 < x < 100.0 for x in pcts) or len(pcts) >= 2
    info = cv.probe_file(Path(res["ok"]))
    assert info.duration == pytest.approx(plan_.duration, abs=0.1)
    assert info.video and (info.video.width, info.video.height) == (320, 240) and info.video.pix_fmt == "yuv420p"
    assert info.audio and info.audio.codec == "aac" and job.used_encoder == "libx264"
    _no_temp_left()


@needs_ffmpeg
def test_real_join_audio_crossfade_to_flac(tmp_path: Path) -> None:
    a = make_audio(tmp_path / "a.mp3", 4, ["-c:a", "libmp3lame"])
    b = make_audio(tmp_path / "b.flac", 3, ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"],
                   rate=96000, freq=500)
    o = mg.MergeOptions("join_audio", (mg.MergeInput(a, 0.5), mg.MergeInput(b)), output_dir=tmp_path / "o",
                        crossfade_s=1, audio_format="flac", output_name="Album mix")
    job, res, _, _ = run_job(o)
    assert "ok" in res, res
    out = Path(res["ok"])
    assert out.name == "Album mix.flac"
    info = cv.probe_file(out)
    assert info.audio and info.audio.codec == "flac" and info.sample_rate == 96000 and info.bit_depth == 24
    assert info.duration == pytest.approx(3.5 + 3 - 1, abs=0.1)
    _no_temp_left()


@needs_ffmpeg
def test_real_mux_with_offset(tmp_path: Path) -> None:
    v = make_video(tmp_path / "picture.mp4", 4, audio=False)
    a = make_audio(tmp_path / "sound.m4a", 4, ["-c:a", "aac"])
    o = mg.MergeOptions("mux", (mg.MergeInput(v), mg.MergeInput(a)), output_dir=tmp_path / "o", audio_offset=0.5)
    job, res, _, _ = run_job(o)
    assert "ok" in res, res
    info = cv.probe_file(Path(res["ok"]))
    assert Path(res["ok"]).suffix == ".mp4" and job.plan is not None and job.plan.fast
    assert info.video and info.video.codec == "h264" and info.audio and info.audio.codec == "aac"
    assert info.duration == pytest.approx(4.0, abs=0.1)
    _no_temp_left()


@needs_ffmpeg
def test_real_failure_reports_error_and_cleans_up(tmp_path: Path) -> None:
    v = make_video(tmp_path / "v.mp4", 2)
    m = make_audio(tmp_path / "m.mp3", 2, ["-c:a", "libmp3lame"])
    infos = [cv.probe_file(v), cv.probe_file(m)]
    m.unlink()  # gone after probing
    o = mg.MergeOptions("music", (mg.MergeInput(v), mg.MergeInput(m)), output_dir=tmp_path / "o")
    job, res, _, _ = run_job(o, infos)
    assert res["fail"][0] == errors.FILE_NOT_FOUND and job.error_params == {"path": str(m)}
    assert not (tmp_path / "o").exists() or not list((tmp_path / "o").iterdir())


def _pid_alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                         **engines.popen_kwargs()).stdout
    return str(pid) in out


@needs_ffmpeg
def test_real_cancel_cleans_everything(tmp_path: Path) -> None:
    a = make_video(tmp_path / "a.mp4", 20, "640x360")
    b = make_video(tmp_path / "b.mp4", 20, "640x360", freq=660)
    o = mg.MergeOptions("join_video", (mg.MergeInput(a), mg.MergeInput(b)), output_dir=tmp_path / "o",
                        transition="fade", frame="2160", video_format="mp4_h265", hw_accel=False, quality=100)
    job = mg.MergeJob("cancel-test-0001", o)
    got: list[str] = []
    pids: list[int] = []
    saw_work: list[bool] = []
    started = threading.Event()
    direct = Qt.ConnectionType.DirectConnection  # job.run() runs in a plain Python thread here

    def on_status(key: str) -> None:
        if key == mg.STATUS_MERGING:  # second pass (video) is running
            started.set()

    def on_progress(*_a) -> None:
        proc = job._proc  # noqa: SLF001
        if proc is not None:
            pids.append(proc.pid)
        if job.work_dir is not None:
            saw_work.append(job.work_dir.exists())

    job.status_changed.connect(on_status, direct)
    job.progress.connect(on_progress, direct)
    job.cancelled.connect(lambda: got.append("cancelled"), direct)
    t = threading.Thread(target=job.run)
    t.start()
    assert started.wait(60), "video pass never started"
    end = time.monotonic() + 30
    while not pids and time.monotonic() < end:
        time.sleep(0.05)
    time.sleep(0.3)
    job.cancel()
    t.join(30)
    assert not t.is_alive() and got == ["cancelled"]
    assert saw_work and all(saw_work)  # the work dir existed while running...
    assert job.work_dir is not None and not job.work_dir.exists()  # ...and is gone now
    assert job.partial_path is not None and not job.partial_path.exists()
    assert not (tmp_path / "o").exists() or list((tmp_path / "o").iterdir()) == []
    time.sleep(0.3)
    assert pids and not any(_pid_alive(p) for p in set(pids))
    _no_temp_left()


# ---- review v1.1.0 regressions -----------------------------------------------------------------


def _av_clip(path: str, **kw) -> FileInfo:
    """A clip whose sound is stream 0 and picture stream 1 (some editors / phones write this order)."""
    return fi(path, aus(index=0), vs(index=1, **kw))


def test_review1_join_video_stream_order_forces_reencode() -> None:
    p = plan("join_video", [clip(r"C:\v\va.mp4"), _av_clip(r"C:\v\av.mp4")])
    assert not p.fast and mg.REASON_CODEC in p.reasons
    # same order everywhere (even an unusual one) stays fast and maps the first file's stream indexes
    p = plan("join_video", [_av_clip(r"C:\v\a1.mp4"), _av_clip(r"C:\v\a2.mp4")])
    assert p.fast
    assert has_seq(build(p).passes[0], "-map", "0:1", "-map", "0:0", "-c", "copy")


def test_review1_join_audio_mixed_containers_force_reencode() -> None:
    m4a = fi(r"C:\m\song.m4a", aus("aac", 48000, 2, 8.0, index=0))
    p = plan("join_audio", [m4a, clip(r"C:\v\clip.mp4")], audio_format="keep")
    assert not p.fast and mg.REASON_CODEC in p.reasons
    # sound at the same index in every file: fast, mapped by that index
    p = plan("join_audio", [clip(r"C:\v\a.mp4"), clip(r"C:\v\b.mp4")], audio_format="keep")
    assert p.fast and p.ext == "m4a"
    assert has_seq(build(p).passes[0], "-map", "0:1", "-c", "copy")


def test_review1_stream_layout_helper() -> None:
    assert not mg.stream_layout_differs([clip(), clip()], "video")
    assert mg.stream_layout_differs([clip(), _av_clip(r"C:\v\x.mp4")], "video")
    assert mg.stream_layout_differs([clip(), _av_clip(r"C:\v\x.mp4")], "audio")
    assert not mg.stream_layout_differs([clip(), clip(audio=False)], "video")


@pytest.mark.parametrize("codec", ["flac", "alac", "pcm_s24le"])
def test_review2_lossless_bit_depth_must_match(codec: str) -> None:
    ext = {"flac": "flac", "alac": "m4a", "pcm_s24le": "wav"}[codec]
    a = song(rf"C:\m\a.{ext}", codec=codec, bits=16)
    b = song(rf"C:\m\b.{ext}", codec=codec, bits=24)
    p = plan("join_audio", [a, b], audio_format="keep")
    assert not p.fast and p.reasons[0] == mg.REASON_AUDIO
    if codec != "flac":  # FLAC is never copied (test_merge_copy.py)
        assert p.reasons == (mg.REASON_AUDIO,)
        assert plan("join_audio", [a, replace(a, path=Path(rf"C:\m\c.{ext}"))], audio_format="keep").fast


def test_review2_aac_profile_must_match() -> None:
    lc = fi(r"C:\m\lc.m4a", aus("aac", 48000, 2, 8.0, index=0))
    he = fi(r"C:\m\he.m4a", replace(aus("aac", 48000, 2, 8.0, index=0), profile="HE-AAC"))
    p = plan("join_audio", [lc, he], audio_format="keep")
    assert not p.fast and p.reasons == (mg.REASON_AUDIO,)
    # the sound of a video join too
    v_he = fi(r"C:\v\he.mp4", vs(), replace(aus(), profile="HE-AAC"))
    p = plan("join_video", [clip(r"C:\v\lc.mp4"), v_he])
    assert not p.fast and p.reasons == (mg.REASON_AUDIO,)
    assert mg.audio_header_differs(he.audio, lc.audio) and not mg.audio_header_differs(lc.audio, lc.audio)
    assert not mg.audio_header_differs(song(codec="mp3").audio, song(codec="mp3", bits=24).audio)


def test_review2_vorbis_is_never_copied() -> None:
    a = song(r"C:\m\a.ogg", codec="vorbis")
    p = plan("join_audio", [a, replace(a, path=Path(r"C:\m\b.ogg"))], audio_format="keep")
    assert not p.fast and mg.REASON_FORMAT in p.reasons
    webm = [fi(rf"C:\v\{n}.webm", vs("vp9", profile="Profile 0"), aus("vorbis")) for n in "ab"]
    p = plan("join_video", webm, video_format="keep")
    assert not p.fast and mg.REASON_AUDIO in p.reasons


def test_review3_memory_counts_source_decode() -> None:
    """Measured peaks, 2160p HEVC sources -> 1080p (review v1.1.0 #3 and the re-measure after the fix):
    concat 12 / 24 / 50 clips = 2050 / 3084 / 5296 MB, xfade 12 / 24 = 2432 / 3552 MB."""
    uhd = (3840, 2160)
    for n, trans, measured in ((12, False, 2050), (24, False, 3084), (50, False, 5296),
                               (12, True, 2432), (24, True, 3552)):
        est = mg.estimate_memory_mb(1920, 1080, n, trans, [uhd] * n)
        assert measured * 0.99 <= est <= measured * 1.12, (n, trans, est)
    # sources at or below the target frame cost nothing extra (old model unchanged)
    assert mg.estimate_memory_mb(1920, 1080, 50, True, [(1280, 720)] * 50) == mg.estimate_memory_mb(1920, 1080, 50,
                                                                                                    True)
    assert mg.estimate_memory_mb(3840, 2160, 12, False, [uhd] * 12) == mg.estimate_memory_mb(3840, 2160, 12, False)


def test_review3_4k_sources_to_1080_are_limited() -> None:
    limit = mg.max_clips_for(1920, 1080, False, (3840, 2160))
    assert 24 <= limit < 50
    clips = [clip(rf"C:\v\u{i}.mp4", w=3840, h=2160, dur=4, codec="hevc", profile="Main") for i in range(50)]
    p = plan("join_video", clips, frame="1080")
    assert (errors.MERGE_TOO_HEAVY, {"max": str(limit)}) in p.errors and p.mem_estimate_mb > mg.MEM_BUDGET_MB
    p = plan("join_video", clips[:limit], frame="1080")
    assert p.ok and p.mem_estimate_mb <= mg.MEM_BUDGET_MB
    assert mg.max_clips_for(1920, 1080, True) == mg.max_clips_for(1920, 1080, True, (1920, 1080))


def test_review7_keep_never_gives_32bit_flac() -> None:
    w32 = song(r"C:\m\a.wav", codec="pcm_s32le", bits=32, sr=48000)
    p = plan("join_audio", [w32, replace(w32, path=Path(r"C:\m\b.wav"))], audio_format="flac")
    a = build(p).passes[0]
    assert has_seq(a, "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24")
    assert "experimental" not in a
    p = plan("join_audio", [w32, replace(w32, path=Path(r"C:\m\b.wav"))], audio_format="flac", bit_depth="32")
    assert "experimental" not in build(p).passes[0]


def test_review8_wav_output_allows_rf64() -> None:
    a, b = song(r"C:\m\a.mp3"), song(r"C:\m\b.mp3", dur=5)
    p = plan("join_audio", [a, b], audio_format="wav", crossfade_s=1)
    assert not p.fast and p.ext == "wav" and has_seq(build(p).passes[0], "-rf64", "auto")
    p = plan("join_audio", [a, b], audio_format="flac")
    assert "-rf64" not in build(p).passes[0]


def test_review11_audio_pass_failure_is_not_retried_on_cpu(tmp_path: Path, monkeypatch) -> None:
    files = []
    for n in ("a.mp4", "b.mp4"):
        f = tmp_path / n
        f.write_bytes(b"x")
        files.append(f)
    infos = [clip(str(f), dur=6) for f in files]
    o = mg.MergeOptions("join_video", tuple(mg.MergeInput(f) for f in files), output_dir=tmp_path / "o",
                        transition="fade", hw_accel=True)
    hw_cmd = mg.MergeCommand(passes=(("pass0",), ("pass1",)), durations=(11.0, 11.0), weights=mg.TWO_PASS_WEIGHTS,
                             files=(), encoder="h264_nvenc", is_hw=True)
    calls: list[str] = []
    builds: list[object] = []
    monkeypatch.setattr(engines, "find", lambda name: tmp_path / "ffmpeg.exe")

    def fake_build(self, ffmpeg, plan_, caps):
        builds.append(caps)
        return hw_cmd

    def fake_run(job, args, duration, on_progress, interval=0.2):
        calls.append(args[0])
        job._emit_log("Error while decoding stream #0:1: Invalid data found when processing input")
        return 1

    monkeypatch.setattr(mg.MergeJob, "_build", fake_build)
    monkeypatch.setattr(cv, "run_ffmpeg_in_job", fake_run)
    job = mg.MergeJob("hw-audio-fail", o, infos=infos, caps=HwCaps(h264_nvenc=True))
    logs: list[str] = []
    res: dict = {}
    job.log_line.connect(logs.append)
    job.failed.connect(lambda k, r: res.setdefault("fail", k))
    job.run()
    assert calls == ["pass0"] and len(builds) == 1  # no CPU rebuild, no second attempt
    assert errors.HW_ENCODER_FAILED not in logs and "fail" in res

    # the video pass failing on the HW encoder is still retried once on the CPU
    calls.clear()
    builds.clear()
    outcomes = iter([0, 1, 0])

    def fake_run2(job, args, duration, on_progress, interval=0.2):
        calls.append(args[0])
        return next(outcomes)

    monkeypatch.setattr(cv, "run_ffmpeg_in_job", fake_run2)
    job = mg.MergeJob("hw-video-fail", o, infos=infos, caps=HwCaps(h264_nvenc=True))
    logs.clear()
    job.log_line.connect(logs.append)
    job.run()
    assert calls == ["pass0", "pass1", "pass1"] and builds[1] is None and errors.HW_ENCODER_FAILED in logs


# ---- review regressions with the real engine ---------------------------------------------------


def _decode_errors(path: Path) -> list[str]:
    ff = engines.find("ffmpeg")
    r = subprocess.run([str(ff), "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True,
                       **engines.popen_kwargs())
    return r.stderr.decode("utf-8", "replace").strip().splitlines()


@needs_ffmpeg
def test_real_review1_stream_order_join_video(tmp_path: Path) -> None:
    va = make_video(tmp_path / "va.mp4", 2)
    av = tmp_path / "av.mp4"
    _ff("-i", str(make_video(tmp_path / "src.mp4", 2, freq=880)), "-map", "0:a", "-map", "0:v", "-c", "copy", str(av))
    o = mg.MergeOptions("join_video", (mg.MergeInput(va), mg.MergeInput(av)), output_dir=tmp_path / "o",
                        hw_accel=False)
    job, res, _, _ = run_job(o)
    assert "ok" in res, res
    assert job.plan is not None and not job.plan.fast
    out = Path(res["ok"])
    info = cv.probe_file(out)
    assert info.video and info.audio and info.duration == pytest.approx(4.0, abs=0.15)
    assert _decode_errors(out) == []
    _no_temp_left()


@needs_ffmpeg
def test_real_review1_join_audio_m4a_plus_video(tmp_path: Path) -> None:
    m4a = make_audio(tmp_path / "song.m4a", 2, ["-c:a", "aac", "-ar", "48000"], rate=48000)
    vid = make_video(tmp_path / "clip.mp4", 2)
    o = mg.MergeOptions("join_audio", (mg.MergeInput(m4a), mg.MergeInput(vid)), output_dir=tmp_path / "o",
                        audio_format="keep")
    job, res, _, _ = run_job(o)
    assert "ok" in res, res
    assert job.plan is not None and not job.plan.fast
    out = Path(res["ok"])
    info = cv.probe_file(out)
    assert info.audio and not info.has_video and info.duration == pytest.approx(4.0, abs=0.15)
    assert _decode_errors(out) == []
    _no_temp_left()


@needs_ffmpeg
def test_real_review2_flac_16_and_24_bit(tmp_path: Path) -> None:
    a = make_audio(tmp_path / "a16.flac", 2, ["-c:a", "flac", "-sample_fmt", "s16"])
    b = make_audio(tmp_path / "a24.flac", 2, ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"],
                   freq=550)
    o = mg.MergeOptions("join_audio", (mg.MergeInput(a), mg.MergeInput(b)), output_dir=tmp_path / "o",
                        audio_format="keep")
    job, res, _, _ = run_job(o)
    assert "ok" in res, res
    assert job.plan is not None and not job.plan.fast
    out = Path(res["ok"])
    info = cv.probe_file(out)
    assert info.audio and info.audio.codec == "flac" and info.bit_depth == 24
    assert info.duration == pytest.approx(4.0, abs=0.1) and _decode_errors(out) == []
    _no_temp_left()


@needs_ffmpeg
def test_real_review2_vorbis_different_quality(tmp_path: Path) -> None:
    a = make_audio(tmp_path / "v1.ogg", 2, ["-c:a", "libvorbis", "-q:a", "1"])
    b = make_audio(tmp_path / "v9.ogg", 2, ["-c:a", "libvorbis", "-q:a", "9"], freq=550)
    o = mg.MergeOptions("join_audio", (mg.MergeInput(a), mg.MergeInput(b)), output_dir=tmp_path / "o",
                        audio_format="keep")
    job, res, _, _ = run_job(o)
    assert "ok" in res, res
    assert job.plan is not None and not job.plan.fast
    out = Path(res["ok"])
    assert cv.probe_file(out).duration == pytest.approx(4.0, abs=0.15) and _decode_errors(out) == []
    _no_temp_left()


@needs_ffmpeg
def test_real_review5_long_loop_skips_intro_every_round(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(mg, "MUSIC_ALOOP_MAX_S", 1)  # take the long-music path with a short file
    v = make_video(tmp_path / "vid.mp4", 9, audio=False)
    music = tmp_path / "intro.flac"  # 1 s of silence (the intro to skip), then 2 s of tone
    _ff("-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=1", "-f", "lavfi",
        "-i", "sine=frequency=440:sample_rate=44100:duration=2", "-filter_complex",
        "[1:a]aformat=channel_layouts=stereo[t];[0:a][t]concat=n=2:v=0:a=1", "-c:a", "flac", str(music))
    o = mg.MergeOptions("music", (mg.MergeInput(v), mg.MergeInput(music)), output_dir=tmp_path / "o",
                        music_start=1, music_loop=True, fade_in=0, fade_out=0)
    job, res, statuses, pcts = run_job(o)
    assert "ok" in res, res
    assert statuses[-1] == mg.STATUS_DONE and pcts == sorted(pcts) and pcts[-1] == 100.0
    out = Path(res["ok"])
    ff = engines.find("ffmpeg")
    r = subprocess.run([str(ff), "-hide_banner", "-nostdin", "-i", str(out), "-map", "0:a",
                        "-af", "silencedetect=n=-50dB:d=0.1", "-f", "null", "-"], capture_output=True,
                       **engines.popen_kwargs())
    log = r.stderr.decode("utf-8", "replace")
    assert "silence_start" not in log, log[-800:]
    assert cv.probe_file(out).duration == pytest.approx(9.0, abs=0.15)
    _no_temp_left()


@needs_ffmpeg
def test_real_review7_wav32_keep_to_flac_is_24_bit(tmp_path: Path) -> None:
    a = make_audio(tmp_path / "a.wav", 2, ["-c:a", "pcm_s32le"], rate=48000)
    b = make_audio(tmp_path / "b.wav", 2, ["-c:a", "pcm_s32le"], rate=48000, freq=550)
    o = mg.MergeOptions("join_audio", (mg.MergeInput(a), mg.MergeInput(b)), output_dir=tmp_path / "o",
                        audio_format="flac", crossfade_s=1)
    job, res, _, _ = run_job(o)
    assert "ok" in res, res
    info = cv.probe_file(Path(res["ok"]))
    assert info.audio and info.audio.codec == "flac" and info.bit_depth == 24
    _no_temp_left()


def _peak_dbfs(path: Path) -> float:
    ff = engines.find("ffmpeg")
    r = subprocess.run([str(ff), "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a", "-af",
                        "astats=measure_overall=Peak_level:measure_perchannel=none", "-f", "null", "-"],
                       capture_output=True, **engines.popen_kwargs())
    return float(re.findall(r"Peak level dB: (-?[\d.]+)", r.stderr.decode("utf-8", "replace"))[-1])


@needs_ffmpeg
@pytest.mark.parametrize(("ext", "mix", "limit_db"), [("mp4", False, -0.5), ("mp4", True, -0.5), ("webm", False, -0.5),
                                                     ("mkv", False, -0.99)])
def test_real_qa_q3_full_scale_square_at_200_never_clips(tmp_path: Path, ext: str, mix: bool,
                                                         limit_db: float) -> None:
    """QA v1.1.0 Q3: a 0.999 square wave at 200 % (music and original sound) used to decode at +0.95 dBFS from AAC.
    The encoded file's sample peak must stay below full scale (FLAC: below the -1 dBFS ceiling)."""
    square = "aevalsrc=0.999*sgn(sin(2*PI*{f}*t)):s=48000:d=4"
    v = tmp_path / f"loud.{ext}"
    acodec = {"mp4": ["-c:a", "aac"], "webm": ["-c:a", "libopus"], "mkv": ["-c:a", "flac"]}[ext]
    vcodec = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8"] if ext == "webm" else \
        ["-c:v", "libx264", "-preset", "ultrafast"]
    _ff("-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=4", "-f", "lavfi", "-i", square.format(f=220),
        *vcodec, *acodec, "-ac", "2", "-shortest", str(v))
    m = tmp_path / "loud.wav"
    _ff("-f", "lavfi", "-i", square.format(f=660), "-ac", "2", "-c:a", "pcm_s16le", str(m))
    o = mg.MergeOptions("music", (mg.MergeInput(v), mg.MergeInput(m)), output_dir=tmp_path / "o", music_volume=200,
                        orig_volume=200, fade_out=0, music_mix=mix)
    job, res, _, _ = run_job(o)
    assert "ok" in res, res
    out = Path(res["ok"])
    expected = {"mp4": "aac", "webm": "opus", "mkv": "flac"}[ext]
    info = cv.probe_file(out)
    assert info.audio is not None and info.audio.codec == expected
    peak = _peak_dbfs(out)
    assert peak <= limit_db, f"{expected}: sample peak {peak:+.2f} dBFS"
    _no_temp_left()
