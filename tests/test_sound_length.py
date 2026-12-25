"""Sound files that do not store their length: bare .aac, .ac3, .mp3 without a Xing header.

ffprobe guesses the length of such a file from the bit rate of its first seconds. Joins used to trust that guess:
silence between the songs when it was too long, songs without their end when it was too short, and "done" either way.
The tests with the real ffmpeg decode the result and look at the sound itself.
"""

from __future__ import annotations

import dataclasses
import array
import cmath
import json
import subprocess
import time
from pathlib import Path

import pytest

from mat.core import converter as cv
from mat.core import engines, errors
from mat.core import merger as mg

needs_ffmpeg = pytest.mark.skipif(
    engines.find("ffmpeg") is None or engines.find("ffprobe") is None, reason="ffmpeg/ffprobe not available"
)
RATE = 16000
WINDOW = RATE // 50  # 20 ms
MARK = 0.3  # seconds of the beep that ends every song
FRAME = 0.05  # one packet of a lossy codec, rounded up

AAC = (".aac", ("-c:a", "aac", "-q:a", "2"))
MP3 = (".mp3", ("-c:a", "libmp3lame", "-q:a", "2", "-write_xing", "0", "-id3v2_version", "0"))
FORMATS = {"aac": AAC, "mp3-no-header": MP3, "ac3": (".ac3", ("-c:a", "ac3")), "eac3": (".eac3", ("-c:a", "eac3"))}


def _run(tool: str, *args: object) -> bytes:
    r = subprocess.run([str(engines.find(tool)), "-v", "error", *map(str, args)], capture_output=True, timeout=300)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    return r.stdout


@pytest.fixture(scope="module")
def song(tmp_path_factory: pytest.TempPathFactory):
    """``song(kind, seconds, loud)``: a soft tone and noise that is *loud* "first" (guess too short) or "last" (guess
    too long); a beep of 3 kHz at the very end."""
    root = tmp_path_factory.mktemp("songs")

    def make(kind: str, seconds: int, loud: str) -> Path:
        ext, codec = FORMATS[kind]
        path = root / f"{kind}-{seconds}-{loud}{ext}"
        if not path.exists():
            noise = "lt(t,2)" if loud == "first" else "gt(t,2)"
            sound = (f"0.1*sin(2*PI*440*t)+(0.5*random(0)-0.25)*{noise}*lt(t,{seconds - MARK})"
                     f"+0.6*sin(2*PI*3000*t)*gt(t,{seconds - MARK})")
            _run("ffmpeg", "-y", "-f", "lavfi", "-i", f"aevalsrc='{sound}':s=44100:d={seconds}", "-ac", 2, *codec, path)
        return path

    return make


def _guess(path: Path) -> float:
    return float(json.loads(_run("ffprobe", "-show_entries", "format=duration", "-of", "json", path))["format"]["duration"])


def _sound(path: Path) -> array.array:
    """Decoded sound on the timeline of the file: a hole in the timestamps becomes silence, as in a player."""
    out = _run("ffmpeg", "-i", path, "-map", "0:a:0", "-af", "aresample=async=1:first_pts=0", "-ac", 1, "-ar", RATE,
               "-f", "s16le", "-")
    return array.array("h", out)


def _seconds(path: Path) -> float:
    return len(_sound(path)) / RATE


def _silences(pcm: array.array) -> list[tuple[float, float]]:
    """(start, length) of every part of at least 40 ms without sound."""
    found: list[tuple[float, float]] = []
    start: int | None = None
    count = len(pcm) // WINDOW
    for i in range(count + 1):
        quiet = i < count and max(map(abs, pcm[i * WINDOW:(i + 1) * WINDOW])) < 100
        if quiet and start is None:
            start = i
        elif not quiet and start is not None:
            if i - start >= 2:
                found.append((start * WINDOW / RATE, (i - start) * WINDOW / RATE))
            start = None
    return found


def _beeps(pcm: array.array) -> list[float]:
    """Where every beep of 3 kHz ends."""
    turn = [cmath.exp(-2j * cmath.pi * 3000 * i / RATE) for i in range(WINDOW)]
    loud = [abs(sum(x * w for x, w in zip(pcm[i:i + WINDOW], turn))) / WINDOW > 3000
            for i in range(0, len(pcm) - WINDOW + 1, WINDOW)]
    return [i * WINDOW / RATE for i in range(1, len(loud) + 1) if loud[i - 1] and (i == len(loud) or not loud[i])]


def _merge(tmp_path: Path, mode: str, sources: list, **kw) -> tuple[Path, mg.MergePlan]:
    inputs = tuple(s if isinstance(s, mg.MergeInput) else mg.MergeInput(s) for s in sources)
    job = mg.MergeJob("j" + str(time.monotonic_ns()),
                      mg.MergeOptions(mode, inputs, output_dir=tmp_path / "o", hw_accel=False, **kw))  # type: ignore[arg-type]
    job.run()
    assert job.state == "done", (job.error_key, job.raw_log[-1500:])
    assert job.output_path is not None and job.plan is not None
    return job.output_path, job.plan


def _check_join(out: Path, plan: mg.MergePlan, sources: list[Path], total: float) -> None:
    pcm, slack = _sound(out), FRAME * len(sources)
    assert len(pcm) / RATE == pytest.approx(total, abs=slack)
    assert plan.duration == pytest.approx(len(pcm) / RATE, abs=0.1)
    assert _silences(pcm) == []


def _all(song, kind: str) -> list[Path]:
    return [song(kind, 8, "last"), song(kind, 6, "first"), song(kind, 10, "last"), song(kind, 7, "first")]


# ---- the length itself ---------------------------------------------------------------------------


@needs_ffmpeg
@pytest.mark.parametrize("loud", ["first", "last"])
@pytest.mark.parametrize("kind", FORMATS)
def test_length_is_that_of_the_sound(song, kind: str, loud: str) -> None:
    path = song(kind, 8, loud)
    if kind in ("aac", "mp3-no-header"):  # else this file proves nothing
        assert (_guess(path) - 8) * (1 if loud == "last" else -1) > 1
    info = cv.probe_file(path, tail=True)
    assert info.counted and info.audio is not None
    assert info.duration == info.audio.duration == pytest.approx(_seconds(path), abs=0.02)


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["aac", "mp3-no-header"])
def test_convert_does_not_read_the_whole_file(song, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str) -> None:
    """The guess is enough for a progress bar, and counting reads every byte: slow for a folder on a network drive."""
    path = song(kind, 8, "last")
    monkeypatch.setattr(cv, "count_length", lambda *_a, **_k: pytest.fail("counted"))
    info = cv.probe_file(path)
    assert info.duration == pytest.approx(_guess(path)) and not info.counted
    job = cv.ConvertJob("c", cv.ConvertOptions(path, tmp_path, kind="audio", preset="mp3_320"))
    job.run()
    assert job.state == "done", job.raw_log
    assert _seconds(job.output_path) == pytest.approx(8, abs=0.1)  # all of it, whatever the guess was


@needs_ffmpeg
def test_no_second_look_at_files_that_store_their_length(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    real = cv.run_engine
    monkeypatch.setattr(cv, "run_engine", lambda args, timeout: (calls.append(args), real(args, timeout))[1])
    for name, codec in (("a.mp3", "libmp3lame"), ("a.m4a", "aac"), ("a.opus", "libopus"), ("a.wav", "pcm_s16le"),
                        ("a.flac", "flac")):
        _run("ffmpeg", "-y", "-f", "lavfi", "-i", "sine=d=2", "-c:a", codec, tmp_path / name)
        calls.clear()
        info = cv.probe_file(tmp_path / name, tail=True)
        assert len(calls) == 1 and not info.counted and info.duration == pytest.approx(2, abs=0.06), name


def _guessed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *answers: object) -> Path:
    """A file whose first ffprobe says 9 s, with a warning; *answers*: what the next ones print or raise."""
    data = {"format": {"duration": "9.0", "size": "100", "format_name": "aac"},
            "streams": [{"index": 0, "codec_type": "audio", "codec_name": "aac", "duration": "9.0"}]}
    warning = b"[aac @ 0001] Estimating duration from bitrate, this may be inaccurate\n"
    left: list[object] = [json.dumps(data).encode(), *answers]

    def run(args: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return subprocess.CompletedProcess(args, 0, answer, warning)

    monkeypatch.setattr(cv, "run_engine", run)
    monkeypatch.setattr(cv.engines, "find", lambda name: tmp_path / name)
    (tmp_path / "a.aac").write_bytes(b"x")
    return tmp_path / "a.aac"


def test_formats_without_times_at_the_end_are_listed_whole(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _guessed(monkeypatch, tmp_path, b"N/A,N/A\r\n", b"0.000000,0.032000\r\n4.968000,0.032000,\r\n\r\n")
    info = cv.probe_file(path, tail=True)
    assert info.duration == pytest.approx(5.0) and info.counted


@pytest.mark.parametrize(("answers", "key"), [
    ((b"", b""), errors.PROBE_FAILED), ((subprocess.TimeoutExpired("ffprobe", 1),), errors.TIMEOUT),
    ((b"N/A,N/A", OSError("gone")), errors.PROBE_FAILED),
])
def test_a_join_refuses_a_guess(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: tuple, key: str) -> None:
    with pytest.raises(cv.ConvertError) as err:
        cv.probe_file(_guessed(monkeypatch, tmp_path, *answers), tail=True)
    assert err.value.key == key and err.value.params == {"name": "a.aac"}


def test_one_time_limit_for_both_ways_to_count(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _guessed(monkeypatch, tmp_path, b"N/A,N/A", b"4.968000,0.032000")
    now, limits, answer = [100.0], [], cv.run_engine

    def run(args: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
        limits.append(timeout)
        now[0] += 50
        return answer(args, timeout)

    monkeypatch.setattr(cv.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(cv, "run_engine", run)
    assert cv.probe_file(path, tail=True).duration == pytest.approx(5.0)
    assert limits[1:] == [cv.COUNT_TIMEOUT, cv.COUNT_TIMEOUT - 50]


@needs_ffmpeg
def test_cancel_while_the_length_is_counted(song, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    job = mg.MergeJob("j", mg.MergeOptions("join_audio", (mg.MergeInput(song("aac", 8, "last")),) * 2, tmp_path / "o"))
    real = cv.count_length

    def stopped(info, run):
        def killed(args: list[str], timeout: float) -> bytes:
            job.cancel()
            return b""

        return real(info, killed)

    monkeypatch.setattr(cv, "count_length", stopped)
    job.run()
    assert job.state == "cancelled" and not (tmp_path / "o").exists()


# ---- joins ---------------------------------------------------------------------------------------


@needs_ffmpeg
@pytest.mark.parametrize("crossfade", [0, 2])
@pytest.mark.parametrize("fmt", ["auto", "keep"])
@pytest.mark.parametrize("kind", ["aac", "mp3-no-header"])
def test_real_join(tmp_path: Path, song, kind: str, fmt: str, crossfade: int) -> None:
    sources = _all(song, kind)
    out, plan = _merge(tmp_path, "join_audio", sources, audio_format=fmt, crossfade_s=crossfade)
    assert plan.fast == (fmt == "keep" and not crossfade)
    lengths = [_seconds(s) for s in sources]
    _check_join(out, plan, sources, sum(lengths) - 3 * crossfade)
    ends = [sum(lengths[: k + 1]) for k in range(4)]
    beeps = _beeps(_sound(out))
    if crossfade:  # the beeps at the joints are faded out
        assert beeps[-1] == pytest.approx(ends[-1] - 3 * crossfade, abs=0.2)
    else:  # every song is there to its end, and ends where it should
        assert beeps == pytest.approx(ends, abs=0.2)


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["ac3", "eac3"])
def test_real_join_of_other_formats(tmp_path: Path, song, kind: str) -> None:
    sources = _all(song, kind)
    out, plan = _merge(tmp_path, "join_audio", sources)
    _check_join(out, plan, sources, sum(map(_seconds, sources)))


@needs_ffmpeg
def test_real_join_with_trims_and_gaps(tmp_path: Path, song) -> None:
    """The start, the end, or both cut off; an end close to the real end, far behind the guessed one."""
    a, b, c, d = _all(song, "aac")
    inputs = [mg.MergeInput(a, 3.0, None), mg.MergeInput(b, None, 5.9), mg.MergeInput(c, 2.0, 9.0), mg.MergeInput(d)]
    out, plan = _merge(tmp_path, "join_audio", inputs, gap_s=1)
    pcm = _sound(out)
    assert len(pcm) / RATE == pytest.approx(5 + 5.9 + 7 + 7 + 3, abs=0.15)
    assert plan.duration == pytest.approx(len(pcm) / RATE, abs=0.1)
    gaps = _silences(pcm)
    assert [s for s, _ in gaps] == pytest.approx([5, 11.9, 19.9], abs=0.15)
    assert [n for _, n in gaps] == pytest.approx([1, 1, 1], abs=0.1)
    assert _beeps(pcm)[-1] == pytest.approx(27.9, abs=0.2)


@needs_ffmpeg
def test_a_damaged_file_is_read_to_its_end(tmp_path: Path, song) -> None:
    """Rubbish in the middle can count as packets that hold no sound."""
    data = song("aac", 8, "last").read_bytes()
    broken = tmp_path / "broken.aac"
    broken.write_bytes(data[:60000] + bytes(range(256)) * 40 + data[60000:])
    out, _plan = _merge(tmp_path, "join_audio", [broken, song("aac", 6, "first")])
    assert _silences(_sound(out)) == [] and len(_beeps(_sound(out))) == 2


@needs_ffmpeg
@pytest.mark.parametrize("loud", ["first", "last"])
def test_joined_file_is_measured_not_guessed(song, loud: str) -> None:
    """Without a count a good file would be thrown away, and joined again by encoding it."""
    joined = song("aac", 8, loud)
    half = dataclasses.replace(cv.probe_file(joined, tail=True), duration=4.0)
    half = dataclasses.replace(half, streams=[dataclasses.replace(s, duration=4.0) for s in half.streams])
    opts = mg.MergeOptions("join_audio", (mg.MergeInput(joined),) * 2, audio_format="keep")
    job = mg.MergeJob("j", opts)
    job.partial_path = joined
    plan = mg.plan_merge(opts, [half, half])
    assert plan.fast and job._check_copy(plan) == []


def test_length_of_a_copy_is_checked_when_the_lengths_were_counted() -> None:
    def info(seconds: float, counted: bool) -> cv.FileInfo:
        stream = cv.StreamInfo(0, "audio", "aac", None, None, None, 44100, 2, None, None, None, duration=seconds)
        return cv.FileInfo(Path("a.aac"), seconds, 1, "aac", None, [stream], counted=counted)

    for counted, wrong in ((True, 1), (False, 0)):
        opts = mg.MergeOptions("join_audio", (mg.MergeInput(Path("a.aac")),) * 2, audio_format="keep")
        plan = mg.plan_merge(opts, [info(10, counted)] * 2)
        assert plan.fast
        assert len(mg.copied_stream_errors(plan, info(27, False))) == wrong
        assert mg.copied_stream_errors(plan, info(20, False)) == []


# ---- music and video + audio ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("clip") / "v.mp4"
    _run("ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=10:d=16", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", path)
    return path


@needs_ffmpeg
@pytest.mark.parametrize("loud", ["first", "last"])
def test_real_add_music(tmp_path: Path, song, clip: Path, loud: str) -> None:
    music = song("aac", 7, loud)
    quiet = dict(music_mix=False, fade_out=0, music_volume=100)
    out, plan = _merge(tmp_path, "music", [clip, music], music_length="shorter", **quiet)
    pcm = _sound(out)
    assert plan.duration == pytest.approx(7, abs=FRAME) and len(pcm) / RATE == pytest.approx(7, abs=0.1)
    assert _silences(pcm) == [] and _beeps(pcm) == pytest.approx([7], abs=0.1)
    out, _plan = _merge(tmp_path, "music", [clip, music], **quiet)  # loops over 16 s
    pcm = _sound(out)
    assert _silences(pcm) == [] and _beeps(pcm) == pytest.approx([7, 14], abs=0.2)
    out, plan = _merge(tmp_path, "music", [clip, music], music_length="music", music_at=12.0, music_start=1.0, **quiet)
    pcm = _sound(out)  # the last picture is held until the music ends
    assert plan.duration == pytest.approx(18, abs=FRAME) and _beeps(pcm) == pytest.approx([18], abs=0.1)
    assert [n for _, n in _silences(pcm)] == pytest.approx([12], abs=0.1)


@needs_ffmpeg
@pytest.mark.parametrize("loud", ["first", "last"])
def test_real_video_and_audio(tmp_path: Path, song, clip: Path, loud: str) -> None:
    """The length of the picture shows it: it has to stop with the sound."""
    out, plan = _merge(tmp_path, "mux", [clip, song("aac", 7, loud)], mux_length="shorter")
    info = cv.probe_file(out)
    assert plan.duration == pytest.approx(7, abs=FRAME) and mg.video_duration(info) == pytest.approx(7, abs=0.15)
    assert _beeps(_sound(out)) == pytest.approx([7], abs=0.1)
