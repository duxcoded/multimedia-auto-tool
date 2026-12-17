"""Make a downloaded file "easy to share": MP4 with H.264 (8-bit 4:2:0) video and AAC-LC audio.

Used by :class:`mat.core.downloader.DownloadJob` when ``DownloadOptions.prefer_h264`` is on. The
decision is always made from ffprobe of the finished file, never from the site's metadata, which
can leave the codec out.

* **Pure**: :func:`check`, :func:`build_args`.
* **Blocking** (worker threads only): :func:`is_fast_start`, :func:`make_shareable`.

This module imports ``converter`` (which imports ``downloader``), so ``downloader`` imports it
inside a function, not at module level.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Sequence

from mat.core import engines, errors, paths
from mat.core.converter import (
    PARTIAL_MARK,
    ConvertError,
    ConvertOptions,
    FileInfo,
    StreamInfo,
    _release_output,
    _reserve_output,
    fit_sample_rate,
    probe_in_job,
    run_ffmpeg_in_job,
)
from mat.core.downloader import COVER_TMP_PREFIX, JobBase, _path_key, _remove_with_retry
from mat.core.errors import MatError

log = logging.getLogger("mat.h264")

CRF = 20  # visually close to the source; the converter's presets use 23
AUDIO_BITRATE = "192k"
SURROUND_BITRATE = "384k"
TEXT_SUBTITLES = frozenset({"mov_text", "subrip", "srt", "webvtt", "ass", "ssa", "text"})
COVER_CODECS = frozenset({"mjpeg", "png"})  # cover pictures the MP4 muxer accepts


@dataclass(frozen=True)
class Check:
    """What is already right in a file. ``ok`` = nothing to do."""

    video: bool
    audio: bool  # True as well when there is no audio
    container: bool  # .mp4, "avc1", index (moov) first, not fragmented

    @property
    def ok(self) -> bool:
        return self.video and self.audio and self.container


def check(info: FileInfo, fast_start: bool) -> Check:
    """Pure. Compare *info* with the target. Files without a real video stream need nothing."""
    v = info.video  # skips attached cover pictures
    if v is None:
        return Check(True, True, True)
    even = not ((v.width or 0) % 2 or (v.height or 0) % 2)
    return Check(
        video=v.codec == "h264" and v.pix_fmt == "yuv420p" and even,
        # HE-AAC has codec "aac" too: only the profile tells. Unknown profile -> re-encode to be sure.
        audio=all(a.codec == "aac" and a.profile == "LC" for a in _of_kind(info, "audio")),
        container=(
            info.path.suffix.lower() == ".mp4"
            and "mp4" in info.format_name.split(",")
            and v.codec_tag == "avc1"
            and fast_start
        ),
    )


def _of_kind(info: FileInfo, kind: str) -> list[StreamInfo]:
    return [s for s in info.streams if s.kind == kind]


def is_fast_start(path: Path) -> bool:
    """True if the MP4 index (``moov``) comes before the media data and the file is not fragmented."""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            pos, seen_moov = 0, False
            while pos + 8 <= size:
                f.seek(pos)
                head = f.read(16)
                length, box = int.from_bytes(head[:4], "big"), head[4:8]
                if length == 1:
                    length = int.from_bytes(head[8:16], "big")
                elif length == 0:  # box runs to the end of the file
                    length = size - pos
                if box == b"moof" or length < 8:
                    return False
                if box == b"mdat" and not seen_moov:
                    return False
                seen_moov = seen_moov or box == b"moov"
                pos += length
            return seen_moov
    except OSError:
        return False


def build_args(info: FileInfo, state: Check, *, ffmpeg: Path, output_path: Path,
               cover: FileInfo | None = None, subtitles: Sequence[tuple[Path, str]] = ()) -> list[str]:
    """Pure. ffmpeg command that fixes only what *state* says is wrong and copies the rest.

    *cover*: picture file to add as cover art, unless the source already carries one.
    *subtitles*: ``(file, ISO 639-2 language)`` to add after the source's own.
    """
    video = info.video
    assert video is not None
    audio = _of_kind(info, "audio")
    subs = [s for s in _of_kind(info, "subtitle") if s.codec in TEXT_SUBTITLES]
    covers = [s for s in info.streams if s.attached_pic and s.codec in COVER_CODECS]
    new_cover = cover.streams[0] if cover is not None and not covers else None

    args = [str(ffmpeg), "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1", "-y", "-i", str(info.path)]
    if cover is not None and new_cover is not None:
        args += ["-i", str(cover.path)]
    first_sub = args.count("-i")
    for file, _lang in subtitles:
        args += ["-i", str(file)]
    for s in (video, *covers, *audio, *subs):  # main video first: players and WhatsApp take that one
        args += ["-map", f"0:{s.index}"]
    if new_cover is not None:
        args += ["-map", f"1:{new_cover.index}"]
    for i in range(len(subtitles)):
        args += ["-map", f"{first_sub + i}:0"]

    if state.video:
        args += ["-c:v:0", "copy"]
    else:
        # ffmpeg applies rotation metadata before the filters. out_range=tv: full-range 8-bit video would
        # be "yuvj420p". crop only drops the odd last row / column, so nothing is resampled.
        vf = "scale=out_range=tv,format=yuv420p"
        if (video.width or 0) % 2 or (video.height or 0) % 2:
            vf = "crop=trunc(iw/2)*2:trunc(ih/2)*2:0:0:exact=1," + vf
        args += ["-c:v:0", "libx264", "-preset", "medium", "-crf", str(CRF), "-filter:v:0", vf]
        # keep the source's own timestamps (variable frame rate)
        args += ["-fps_mode:v:0", "vfr", "-enc_time_base:v:0", "demux"]
    args += ["-tag:v:0", "avc1"]
    for i in range(1, len(covers) + 1):
        args += [f"-c:v:{i}", "copy", f"-disposition:v:{i}", "attached_pic"]
    if new_cover is not None:
        if new_cover.codec in COVER_CODECS:
            args += ["-c:v:1", "copy"]
        else:  # webp, gif...: first frame as jpeg (not "-frames:v:1 1", which cuts the whole file short)
            args += ["-c:v:1", "mjpeg", "-q:v:1", "2", "-filter:v:1", "select=eq(n\\,0),format=yuvj420p"]
        args += ["-disposition:v:1", "attached_pic"]

    if audio and state.audio:
        args += ["-c:a", "copy"]
    elif audio:
        args += ["-c:a", "aac"]
        for i, a in enumerate(audio):
            args += [f"-b:a:{i}", SURROUND_BITRATE if (a.channels or 2) > 2 else AUDIO_BITRATE]
            if a.sample_rate and fit_sample_rate("aac", a.sample_rate) != a.sample_rate:
                args += [f"-ar:a:{i}", str(fit_sample_rate("aac", a.sample_rate))]
    for i, s in enumerate(subs):
        args += [f"-c:s:{i}", "copy" if s.codec == "mov_text" else "mov_text"]
    for i, (_file, lang) in enumerate(subtitles, len(subs)):
        args += [f"-c:s:{i}", "mov_text", f"-metadata:s:s:{i}", f"language={lang}"]

    return args + ["-map_metadata", "0", "-map_chapters", "0", "-movflags", "+faststart", "-f", "mp4", str(output_path)]


def _length(info: FileInfo) -> float:
    """Seconds of picture; without stream facts, of the whole file minus a late start."""
    own = info.video.duration if info.video is not None else None
    return own or max(0.0, (info.duration or 0.0) - info.start_time)


def _too_short(before: FileInfo, after: FileInfo) -> bool:
    """True if the picture or a sound track lost its end. Subtitles may end later than both."""

    def lost(old: float | None, new: float | None) -> bool:
        return bool(old) and (new or 0.0) < old - max(1.0, old * 0.02)  # type: ignore[operator]

    if before.video is None or after.video is None or not before.video.duration:
        return lost(_length(before), after.duration)  # the container does not say more
    pairs = [(before.video, after.video), *zip(_of_kind(before, "audio"), _of_kind(after, "audio"))]
    return any(lost(old.duration, new.duration) for old, new in pairs)


def _probe(job: JobBase, path: Path, source: Path) -> FileInfo:
    try:
        info = probe_in_job(job, path)
    except MatError as exc:
        if exc.key in (errors.PROBE_FAILED, errors.TIMEOUT) and not job.is_cancelled:
            raise _failed(source, exc.raw_log) from exc  # tells the user the download was kept
        raise
    if info is None:
        raise MatError(errors.CANCELLED)
    return info


def _load_cover(job: JobBase, cover: Path) -> FileInfo | None:
    """Private copy of *cover* that ffmpeg can read, or ``None``: a bad picture never fails a download.

    The copy has a neutral name without extension: ffmpeg then looks at the content (sites serve webp
    as ``.jpg``) and cannot take a ``%03d`` from the video title for an image sequence.
    """
    folder = paths.temp_dir()
    copy = folder / f"{COVER_TMP_PREFIX}{uuid.uuid4().hex}"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cover, copy)
        info = probe_in_job(job, copy)
        if info is not None and info.streams[0].kind == "video" and info.streams[0].width:
            return info
    except (OSError, MatError) as exc:
        if job.is_cancelled:
            _remove_with_retry(copy)
            raise MatError(errors.CANCELLED) from exc
    log.warning("cover picture not usable: %s", cover)
    _remove_with_retry(copy)
    return None


def _load_subtitles(job: JobBase, info: FileInfo, files: Sequence[Path]) -> list[tuple[Path, str]]:
    """``(file, ISO 639-2 language)`` of the *files* that can go into an MP4 and are not in *info* yet."""
    from PySide6.QtCore import QLocale

    known = {s.language for s in _of_kind(info, "subtitle")}
    result: list[tuple[Path, str]] = []
    for file in files:
        code = file.stem.rpartition(".")[2]  # "<title>.en-US.vtt"
        lang = QLocale.languageToCode(
            QLocale.codeToLanguage(re.split(r"[-_]", code)[0]), QLocale.LanguageCodeType.ISO639Part2T
        ) or "und"
        if lang != "und" and lang in known:
            continue
        try:
            sub = probe_in_job(job, file)
        except (OSError, MatError) as exc:
            if job.is_cancelled:
                raise MatError(errors.CANCELLED) from exc
            sub = None
        if job.is_cancelled:
            raise MatError(errors.CANCELLED)
        if sub is not None and sub.streams[0].codec in TEXT_SUBTITLES:
            result.append((file, lang))
        else:
            log.warning("subtitles not usable, left next to the video: %s", file)
    return result


_busy_lock = threading.Lock()
_busy: set[str] = set()  # _path_key of files a job is working on
_moved: dict[str, Path] = {}  # source that no longer exists -> what it became


@contextlib.contextmanager
def _exclusive(job: JobBase, path: Path) -> Iterator[None]:
    """One job at a time per file: two downloads of the same video end with the same file name."""
    key = _path_key(path)
    while True:
        if job.is_cancelled:
            raise MatError(errors.CANCELLED)
        with _busy_lock:
            if key not in _busy:
                _busy.add(key)
                break
        time.sleep(0.1)
    try:
        yield
    finally:
        with _busy_lock:
            _busy.discard(key)


def _earlier_result(job: JobBase, info: FileInfo, *, cover: bool, subtitles: bool) -> Path | None:
    """A ready ``<stem>.mp4`` / ``<stem> (N).mp4`` of the same video from an earlier download."""
    path, video = info.path, info.video
    assert video is not None
    name = re.compile(re.escape(path.stem) + r"(?: \((\d+)\))?\.mp4", re.IGNORECASE)
    found: list[tuple[int, Path]] = []
    for f in path.parent.iterdir():
        m = name.fullmatch(f.name)
        if m and _path_key(f) != _path_key(path):
            found.append((int(m.group(1) or 0), f))

    def facts(i: FileInfo) -> tuple[float, list[int]]:
        v = i.video
        assert v is not None
        # even sizes, any order: converting crops odd ones and applies a rotation
        return _length(i), sorted((n or 0) // 2 * 2 for n in (v.width, v.height))

    length, size = facts(info)
    for _n, f in sorted(found):
        try:
            other = probe_in_job(job, f)
        except (OSError, MatError):
            other = None
        if job.is_cancelled:
            raise MatError(errors.CANCELLED)
        if other is None or other.video is None or not check(other, is_fast_start(f)).ok:
            continue
        if not length or abs(facts(other)[0] - length) > 0.5 or facts(other)[1] != size:
            continue
        if len(_of_kind(other, "audio")) != len(_of_kind(info, "audio")):
            continue
        if (cover and not _has_cover(other)) or (subtitles and not _of_kind(other, "subtitle")):
            continue
        return f
    return None


def _has_cover(info: FileInfo) -> bool:
    return any(s.attached_pic and s.codec in COVER_CODECS for s in info.streams)


def make_shareable(job: JobBase, path: Path, *, created_by_job: bool,
                   on_progress: Callable[[float, str, str], None], cover: Path | None = None,
                   subtitles: Sequence[Path] = (), reuse_earlier: bool = False) -> Path:
    """Bring *path* to MP4 / H.264 / AAC-LC if needed; return the file to hand to the user.

    * Nothing to do -> *path*, untouched. A *cover* or *subtitles* (``<stem>.<lang>.<ext>``) to embed
      are something to do, but only for a file of this job.
    * *reuse_earlier*: a finished file of an earlier download with the same name is returned instead of
      encoding again. Only for names that contain the video id: else it may be another video.
    * File made by this job: an ``.mp4`` is replaced in place, another extension becomes
      ``<stem>.mp4`` (a free name if taken) and the downloaded file is removed. If the ``.mp4`` is in
      use (open in a player) it stays and the result gets a free name.
    * File that existed before the job: never changed; the result goes to a new, free name.

    ffmpeg writes a temporary file; the swap happens only after it succeeded and the result passed
    :func:`check`. On failure or cancel the temporary file is removed and *path* is left as it was.
    Jobs with the same *path* take turns. Raises :class:`MatError` (``error.cancelled`` after a cancel).
    """
    try:
        with _exclusive(job, path):
            done = _moved.get(_path_key(path))
            if done is not None and done.is_file() and not path.exists():
                return done  # another job converted (and removed) it while this one waited
            result = _convert(job, path, created_by_job, on_progress, cover, subtitles, reuse_earlier)
            if result != path and not path.exists():
                _moved[_path_key(path)] = result
            return result
    except OSError as exc:  # ffmpeg / ffprobe could not start, folder not readable...
        full = exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) == 112
        raise _failed(path, f"{exc}\n{job.tail_text()}", disk_full=full) from exc


def _convert(job: JobBase, path: Path, created_by_job: bool, on_progress: Callable[[float, str, str], None],
             cover: Path | None, subtitles: Sequence[Path], reuse_earlier: bool) -> Path:
    info = _probe(job, path, path)
    if info.video is None:
        return path
    state = check(info, is_fast_start(path))
    if not created_by_job or _has_cover(info):
        cover = None
    subs = _load_subtitles(job, info, subtitles) if created_by_job else []
    if state.ok and cover is None and not subs:
        return path
    in_place = created_by_job and path.suffix.lower() == ".mp4"
    if reuse_earlier and not in_place:
        earlier = _earlier_result(job, info, cover=cover is not None, subtitles=bool(subs))
        if earlier is not None:
            if created_by_job:
                _remove_source(path)
            return earlier
    ffmpeg = engines.find("ffmpeg")
    if ffmpeg is None:
        raise ConvertError(errors.ENGINE_MISSING, "ffmpeg not found", name="ffmpeg")

    cover_info = _load_cover(job, cover) if cover is not None else None
    if state.ok and cover_info is None and not subs:
        return path
    target = path if in_place else _reserve(path)
    tmp = target.with_name(f"{target.stem}{PARTIAL_MARK}-{uuid.uuid4().hex[:8]}.mp4")
    try:
        args = build_args(info, state, ffmpeg=ffmpeg, output_path=tmp, cover=cover_info, subtitles=subs)
        rc = run_ffmpeg_in_job(job, args, info.duration, on_progress)
        if job.is_cancelled:
            raise MatError(errors.CANCELLED)
        if rc != 0 or not tmp.is_file():
            raw = job.tail_text()
            ffmpeg_part = raw.rsplit("\n$ ", 1)[-1]  # without the yt-dlp output before it
            full = errors.classify_ffmpeg_error(ffmpeg_part) == errors.DISK_FULL
            raise _failed(path, raw, disk_full=full)
        result = _probe(job, tmp, path)
        if result.video is None or not check(result, is_fast_start(tmp)).ok or _too_short(info, result):
            raise _failed(path, f"converted file did not pass the check: {result}\n{job.tail_text()}")
        if in_place:
            try:
                _retry(os.replace, tmp, path)
                return path
            except PermissionError:
                log.warning("%s is in use: the converted file gets another name", path)
                target = _reserve(path)
        while True:
            try:
                _retry(os.rename, tmp, target)  # Windows: fails if the target exists
                break
            except FileExistsError:  # taken while ffmpeg was running
                taken, target = target, _reserve(path)
                _release_output(taken)
        if created_by_job and not in_place:
            _remove_source(path)
        return target
    finally:
        if target != path:
            _release_output(target)
        if tmp.exists():
            _remove_with_retry(tmp)
        if cover_info is not None:
            _remove_with_retry(cover_info.path)


def _reserve(path: Path) -> Path:
    return _reserve_output(ConvertOptions(input_path=path), "mp4")


def _remove_source(path: Path) -> None:
    if not _remove_with_retry(path):
        log.warning("could not remove %s after converting it", path)


def _failed(path: Path, raw: str, disk_full: bool = False) -> ConvertError:
    if disk_full:
        return ConvertError(errors.DISK_FULL, raw)
    return ConvertError(errors.H264_FAILED, raw, name=path.name)


def _retry(move: Callable[[Path, Path], None], src: Path, dst: Path) -> None:
    """Rename, retrying while antivirus / indexer / a player holds a file for a moment."""
    for delay in (0.1, 0.2, 0.4, 0.8, 1.5):
        try:
            move(src, dst)
            return
        except FileExistsError:
            raise
        except PermissionError:
            time.sleep(delay)
    move(src, dst)


__all__ = ["Check", "build_args", "check", "is_fast_start", "make_shareable"]
