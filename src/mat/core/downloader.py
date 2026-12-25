r"""Download video/audio with the external ``yt-dlp.exe`` (spec 4.1, contract 01-architecture §3).

Layers
* **Pure functions** (unit-tested, no I/O): :func:`format_selector`, :func:`build_ytdlp_args`,
  :func:`build_probe_args`, :func:`parse_progress_line`, :func:`classify_error`,
  :func:`parse_media_info`, :func:`format_speed`, :func:`format_eta`.
* **Blocking helpers** for worker threads: :func:`probe`.
* :func:`ytdlp_plugin_dir` - the bundled yt-dlp plugins (``resources/ytdlp_plugins``, e.g. the
  Threads extractor), passed to every yt-dlp run with ``--plugin-dirs``.
* **Qt objects**: :class:`ProbeWorker`, :class:`DownloadJob`, :class:`DownloadQueue`.

Shared process infrastructure (also used by ``converter`` and ``hwaccel``):
* :class:`ProcessTree` - ``Popen`` + Windows Job Object (``KILL_ON_JOB_CLOSE``) so the whole
  tree (yt-dlp -> its PyInstaller child -> ffmpeg) dies on cancel *and* if the app crashes;
  ``taskkill /T /F`` + ``proc.kill()`` as fallback.
* :class:`JobQueueBase` - the queue logic (``max_parallel``, one ``QThread`` per job, ADR-006).
"""

from __future__ import annotations

import collections
import contextlib
import itertools
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from PySide6.QtCore import QObject, QThread, Signal, Slot

from mat.core import engines, errors, pagepick, paths, platforms, trust
from mat.core.errors import MatError

if TYPE_CHECKING:  # pragma: no cover
    from mat.core.settings import Settings

log = logging.getLogger("mat.downloader")

Mode = Literal["video", "audio"]
Quality = Literal["best", "2160", "1440", "1080", "720", "480", "360"]
Container = Literal["mp4", "mkv", "webm"]
AudioFormat = Literal["mp3", "m4a", "flac", "wav", "opus"]

QUALITIES: tuple[str, ...] = ("best", "2160", "1440", "1080", "720", "480", "360")
CONTAINERS: tuple[str, ...] = ("mp4", "mkv", "webm")
AUDIO_FORMATS: tuple[str, ...] = ("mp3", "m4a", "flac", "wav", "opus")
THUMBNAIL_AUDIO_FORMATS = frozenset({"mp3", "m4a", "flac", "opus"})
THUMBNAIL_CONTAINERS = frozenset({"mp4", "mkv"})

PROGRESS_TEMPLATE = (
    "download:MAT|%(progress.downloaded_bytes)s"
    "|%(progress.total_bytes,progress.total_bytes_estimate)s"
    "|%(progress.speed)s|%(progress.eta)s|%(progress.status)s"
    "|%(progress.fragment_index)s|%(progress.fragment_count)s"
)
FILE_MARKER = "MATFILE|"
INFO_MARKER = "MATINFO|"
END_MARKER = "MATEND|"
PRINT_FILEPATH = "after_move:" + FILE_MARKER + "%(filepath)s"
PRINT_INFO = "video:" + INFO_MARKER + "%(id)j|%(title)j|%(duration)j"  # JSON: a line break in a title starts no line of its own
PRINT_END = "after_video:" + END_MARKER  # also after an error, but not after one that yt-dlp did not expect

PROBE_TIMEOUT = 60.0
ANALYZE_TIMEOUT = 600.0  # inside a download, which can be cancelled: a long list takes minutes to read
SCAN_TIMEOUT = 60.0  # the plugin stops by itself after 30 s; the rest is for starting yt-dlp
# Committed memory of yt-dlp and everything it starts (deno, ffmpeg). Any site can answer without end, and yt-dlp keeps
# it all. Room for deno on purpose: YouTube takes 420 MB in all, and with less than 400 MB yt-dlp still ends well, only
# with some formats missing.
PROBE_MEMORY = 1 << 30
DOWNLOAD_MEMORY = 2 << 30
END_AFTER_ERROR = 10.0  # seconds from the error of the page plugin to the end of yt-dlp
STATUS_SCANNING = "download.status.scanning"
STATUS_DOWNLOADING = "download.status.downloading"
MAX_ENGINE_OUTPUT = 64 << 20  # bytes of stdout, and of stderr, kept by ProcessTree.communicate
_PLUGIN_FAILED = "ERROR: [mat:page]"  # nothing more comes after this line
PLUGIN_DIR_NAME = "ytdlp_plugins"  # under resources/: <dir>/<package>/yt_dlp_plugins/extractor/*.py
_RATE_LIMIT_RE = re.compile(r"^\d+(\.\d+)?[KMGkmg]?$")
_TEMPLATE_ID_RE = re.compile(r"(?<!%)(?:%%)*%\(id\)s")  # "%%(id)s" is plain text; "%(id).5s" is cut
_URL_RE = re.compile(r"^(https?|ftp)://\S+$", re.IGNORECASE)


def clean_link(url: str) -> str:
    """Pure. *url* without spaces around it, ``http`` in small letters: phones write ``Https://``."""
    scheme, sep, rest = url.strip().partition("://")
    return scheme.lower() + sep + rest if sep else scheme


# =============================================================================
# Options / results
# =============================================================================


@dataclass(frozen=True)
class DownloadOptions:
    url: str
    mode: Mode = "video"
    quality: Quality = "best"  # video: max height
    container: Container = "mp4"  # --merge-output-format
    audio_format: AudioFormat = "mp3"  # -x --audio-format
    playlist: bool = False  # False -> --no-playlist ; True -> --yes-playlist
    subtitles: bool = False  # --write-subs --sub-langs <subtitle_langs> --embed-subs
    subtitle_langs: str = "vi,en"
    embed_thumbnail: bool = False  # --embed-thumbnail
    cookies_file: str = ""  # --cookies <file>
    output_dir: Path = field(default_factory=lambda: Path.home() / "Videos" / "Multimedia Auto Tool")
    filename_template: str = "%(title).80s [%(id)s].%(ext)s"
    rate_limit: str = ""  # --limit-rate 5M ; "" = unlimited
    prefer_h264: bool = False  # video mode only: the result is always MP4 with H.264 + AAC-LC
    # a video chosen from a page (core.pagepick): PickInfo.key and PickInfo.own_url. No subtitles, cover or playlist then
    pick: str = ""
    pick_url: str = ""
    ticket: str = ""  # MediaInfo.ticket of the same link, as it is; "" = not analyzed. Never together with pick

    @property
    def wants_h264(self) -> bool:
        return self.prefer_h264 and self.mode == "video"

    @property
    def names_have_id(self) -> bool:
        """The names have the whole ``%(id)s``: the same file name means the same video."""
        return bool(self.pick) or not self.filename_template or bool(_TEMPLATE_ID_RE.search(self.filename_template))

    @classmethod
    def from_settings(cls, url: str, s: "Settings") -> "DownloadOptions":
        def pick(value: str, allowed: tuple[str, ...], default: str) -> Any:
            return value if value in allowed else default

        return cls(
            url=url.strip(),
            mode="audio" if s.download_mode == "audio" else "video",
            quality=pick(s.download_quality, QUALITIES, "best"),
            container=pick(s.download_container, CONTAINERS, "mp4"),
            audio_format=pick(s.audio_format, AUDIO_FORMATS, "mp3"),
            playlist=bool(s.download_playlist),
            subtitles=bool(s.download_subtitles),
            subtitle_langs=s.subtitle_langs or "vi,en",
            embed_thumbnail=bool(s.embed_thumbnail),
            cookies_file=s.cookies_file,
            output_dir=s.effective_output_dir(),
            filename_template=s.filename_template,
            rate_limit=s.rate_limit,
            prefer_h264=bool(s.prefer_h264),
        )


@dataclass(frozen=True)
class FormatInfo:
    format_id: str
    ext: str
    height: int | None
    fps: float | None
    vcodec: str | None
    acodec: str | None
    filesize: int | None
    note: str
    width: int | None = None


def short_side(width: int | None, height: int | None) -> int | None:
    """The "p" of a video size as the Quality box means it: the short side (720x1280 -> 720)."""
    if width and height:
        return min(width, height)
    return height or None


@dataclass(frozen=True)
class MediaInfo:
    url: str
    title: str
    uploader: str
    duration: float | None  # seconds
    thumbnail_url: str | None
    formats: list[FormatInfo]
    is_playlist: bool
    entries: int  # number of items for a playlist, 1 otherwise
    available_heights: tuple[int, ...]  # descending, from formats that have video
    raw: dict  # original yt-dlp -J JSON
    picks: tuple[pagepick.PickInfo, ...] = ()  # videos found on a page, best first; empty for every other link
    ticket: str = ""  # how to download this link; goes to DownloadOptions.ticket as it is
    notice: str = ""  # i18n key of a warning
    scan_cut: bool = False  # the ticket is there because the scan did not end (pagepick.Outcome.cut)


@dataclass(frozen=True)
class Progress:
    pct: float
    downloaded: int
    total: int | None
    speed: float | None
    eta: int | None
    status: str
    fragment_index: int | None = None
    fragment_count: int | None = None
    valid: bool = True  # False: manifest line / implausible estimate - ignore %, speed, ETA


class DownloadError(MatError):
    """``key`` = i18n ``error.*``; ``params`` fill its placeholders."""

    def __init__(self, key: str, raw_log: str = "", **params: Any) -> None:
        super().__init__(key, raw_log, **params)


# =============================================================================
# Pure functions
# =============================================================================


def format_selector(mode: Mode, quality: Quality, container: Container, prefer_h264: bool = False) -> list[str]:
    """Pure. Format-selection arguments.

    video best  -> ``-f "bv*+ba/b" --merge-output-format <c>``
    video H     -> ``-f "bv*+ba/b" -S "res:H" --merge-output-format <c>``: H is a preference that
                   never makes a download fail. yt-dlp's ``res`` is the *smaller* side of the frame
                   (720p portrait 720x1280 counts as 720) and the sort prefers the largest format
                   with res <= H, else the smallest one above H. Formats without a height
                   (Facebook ``sd``/``hd``) and single-format sites (a Twitch clip) still download.
    (webm: ``bv*[ext=webm]+ba[ext=webm]`` first, then the generic selector; same ``-S``)
    audio       -> ``-f "ba/b" -x --audio-format <fmt> --audio-quality 0`` - for audio the
    *container* argument is the audio format (mp3 uses ``--audio-quality 320K``).

    *prefer_h264* (video) -> ``-S "vcodec:h264,res[:H],acodec:aac"`` and always mp4. Still only a
    sort order: a source without H.264 downloads anyway and is converted afterwards (``core.h264``).
    yt-dlp ranks codecs older than H.264 right below it, above VP9/AV1: :data:`_NOT_OLD_CODEC` takes
    those only when there is nothing else. Codecs MP4 cannot hold are merged into mkv.
    """
    if mode == "audio":
        fmt = str(container)
        quality_arg = "320K" if fmt == "mp3" else "0"
        return ["-f", "ba/b", "-x", "--audio-format", fmt, "--audio-quality", quality_arg]
    generic = "bv*+ba/b"
    if prefer_h264:
        res = "res" if quality == "best" else f"res:{int(quality)}"
        modern = f"bv*{_NOT_OLD_CODEC}+ba/b{_NOT_OLD_CODEC}/{generic}"
        return ["-f", modern, "-S", f"vcodec:h264,{res},acodec:aac", "--merge-output-format", "mp4/mkv"]
    sort = [] if quality == "best" else ["-S", f"res:{int(quality)}"]
    if container == "webm":
        # prefer webm streams; if the site has none (H.264/AAC only) merge into mkv instead of failing
        return ["-f", f"bv*[ext=webm]+ba[ext=webm]/{generic}", *sort, "--merge-output-format", "webm/mkv"]
    return ["-f", generic, *sort, "--merge-output-format", str(container)]


# "?": a format whose codec is unknown is kept (often H.264, e.g. Facebook "hd")
_NOT_OLD_CODEC = "".join(f"[vcodec!^=?{c}]" for c in ("vp8", "vp08", "theora", "h263", "s263", "mp4v"))
H264_SUFFIX = " (H.264)"
_TEMPLATE_EXT_RE = re.compile(r"\.(?:%\(ext\b[^)]*\)[^A-Za-z\\/]*[A-Za-z]|mp4|m4v|mov|mkv|webm)$", re.IGNORECASE)
_ANY_EXT_RE = re.compile(r"\.(?:%\(ext\b[^)]*\)[^A-Za-z\\/]*[A-Za-z]|[A-Za-z][A-Za-z0-9]{1,4})$")


def h264_template(template: str) -> str:
    """Pure. Put :data:`H264_SUFFIX` before the extension of a yt-dlp output template.

    Without it ``--no-overwrites`` would make yt-dlp keep an earlier VP9 copy of the same name. The
    suffix is outside ``%(title).80s``, so a long title cannot cut it off. A template without an
    extension gets one: the result must be recognisable as MP4.
    """
    m = _TEMPLATE_EXT_RE.search(template)
    stem, ext = (template[: m.start()], m.group(0)) if m else (template, ".%(ext)s")
    return template if stem.endswith(H264_SUFFIX) else f"{stem}{H264_SUFFIX}{ext}"


def id_template(template: str) -> str:
    """Pure. *template* with ``[%(id)s]`` before the extension, unless it has the whole id already.

    For the videos of one page: they often share its title, and ``--no-overwrites`` keeps only the first of a name."""
    if _TEMPLATE_ID_RE.search(template):
        return template
    m = _ANY_EXT_RE.search(template)
    at = m.start() if m else len(template)
    return f"{template[:at]} [%(id)s]{template[at:]}"


_TITLE_RE = re.compile(r"%\((?:full)?title\b[^)]*\)[^A-Za-z%]*[sSB]")
_NAME_MAX, _PATH_MAX = 255, 259  # characters as Windows counts them (UTF-16): of a file name, of a whole path
_TEMP_TAIL = 48  # room for the longest ending of a half file: ".fhls-1080-audio.webm.part-Frag12345.part"
_CUT = "\u241f"  # between the rest of the name and the title; in no name
_BIG, _SMALL = "[\U00010000-\U0010ffff]", "[^\U00010000-\U0010ffff]"  # an emoji counts as two


def fit_title(template: str, folder: str | Path) -> tuple[str, list[str]]:
    """Pure. (*template* whose title is cut to what the rest of the name leaves, the arguments that do so).

    ``%(title).200s`` cannot: it counts an emoji as one, and only yt-dlp knows how long the other fields are. So it first
    writes the rest and then the title in one line, keeps as much of that as a name may have, and takes the title from
    there. The id, which is what makes the name unique, stays; only the middle of one that is over 80 long is left out."""
    ext = _ANY_EXT_RE.search(template)
    stem, end = (template[:ext.start()], ext.group()) if ext else (template, "")
    titles = list(_TITLE_RE.finditer(stem))
    if not titles:
        return template, []
    title = titles[-1]
    head, tail = (part.replace("%(id)s", "%(mat_a_id|)s%(mat_b_id|)s") for part in (stem[:title.start()], stem[title.end():]))
    room = min(_NAME_MAX, _PATH_MAX - 1 - len(os.path.abspath(folder))) - _TEMP_TAIL
    pairs = max(room, 60) // 2  # a folder that is too long by itself is no reason to leave nothing of the title
    line = f"{head}{tail}{_CUT}{title.group()}".replace(":", "\\:")
    args = [r"%(id)s:^(?P<mat_a_id>[\s\S]{0,40})[\s\S]*?(?P<mat_b_id>[\s\S]{0,40})$",
            f"{line}:^(?P<mat_cut>(?:{_SMALL}{{2}}|{_BIG}|{_SMALL}(?={_BIG}|\\Z)){{0,{pairs}}})",
            rf"%(mat_cut)s:^[^{_CUT}]*{_CUT}(?P<mat_title>[\s\S]*)"]
    return f"{head}%(mat_title|)s{tail}{end}", [a for one in args for a in ("--parse-metadata", one)]


def _stay_inside(template: str) -> list[str]:
    """Pure. Arguments that put a ``_`` before a value that is ``.`` or begins with ``..``, for the fields that name a folder
    in *template*: a page with the id ``..`` would have its file one folder higher. yt-dlp lets such a value through."""
    folder = template[:max(template.rfind("/"), template.rfind("\\")) + 1]
    lead, odd = r"[\x00-\x20\x7f_-]*\.", r"[\x00-\x1f\x7f]*\."  # yt-dlp leaves these characters out later
    names = re.findall(r"(?:^|,)([a-z]\w*)", ",".join(re.findall(r"%\(([^)]*)\)", folder)), re.ASCII)
    return [a for name in dict.fromkeys(names)
            for a in ("--parse-metadata", rf"_%({name})s:^(?P<{name}>_{lead}(?:{odd}[\s\S]*)?)$")]


def _valid_rate_limit(value: str) -> bool:
    return bool(_RATE_LIMIT_RE.match(value.strip()))


def ytdlp_plugin_dir() -> Path | None:
    """Bundled yt-dlp plugin folder (``resources/ytdlp_plugins``) or ``None`` if it is missing.

    yt-dlp loads ``<dir>/<package>/yt_dlp_plugins/extractor/*.py`` from it (``--plugin-dirs``).
    Works from source and from the PyInstaller bundle (:func:`paths.resource`).
    """
    d = paths.resource(PLUGIN_DIR_NAME)
    return d if d.is_dir() else None


def _plugin_args(plugin_dir: Path | str | None) -> list[str]:
    return ["--plugin-dirs", str(plugin_dir)] if plugin_dir else []


def _marked(text: str, mark: str) -> str:
    return text.replace("|", f"|{mark}|", 1) if mark else text


def build_ytdlp_args(
    opts: DownloadOptions, *, ytdlp: Path, ffmpeg_dir: Path, deno: Path, plugin_dir: Path | str | None = None,
    run_code: str = "", mark: str = "",
) -> list[str]:
    """Pure. Full yt-dlp command line (``args[0]`` is the executable).

    *plugin_dir* (see :func:`ytdlp_plugin_dir`) adds ``--plugin-dirs <dir>``; ``None`` leaves it out.
    *run_code* (:func:`new_run_code`) is needed for a chosen video or a ticket of the page plugin; ``ValueError`` when it is
    missing, or when ``pick`` / ``ticket`` do not belong to the link.
    *mark* (:func:`new_run_code`) goes into every line that yt-dlp prints for the app, see :class:`_OwnLines`.
    """
    source = pagepick.source(opts.url, opts.pick, opts.pick_url, opts.ticket)
    if opts.pick:
        opts = replace(opts, playlist=False, subtitles=False, embed_thumbnail=False)
    template = opts.filename_template or "%(title).80s [%(id)s].%(ext)s"
    inside = _stay_inside(template)
    named = id_template(template) if opts.pick else template
    longer = named != template
    template = h264_template(named) if opts.wants_h264 else named
    template, fit = fit_title(template, opts.output_dir) if longer else (template, [])
    args: list[str] = [
        str(ytdlp),
        *trust.YTDLP_ARGS,
        "--newline",
        "--no-colors",
        "--progress",
        "--progress-template",
        PROGRESS_TEMPLATE,
        "--ffmpeg-location",
        str(ffmpeg_dir),
        "--js-runtimes",
        f"deno:{deno}",
        *_plugin_args(plugin_dir),
        "-P",
        str(opts.output_dir),
        "-o",
        template,
        *inside,
        *fit,
        "--no-overwrites",
        "--windows-filenames",
        "--encoding",
        "utf-8",
        "--print",
        _marked(PRINT_INFO, mark),
        "--print",
        _marked(PRINT_FILEPATH, mark),
        "--print",
        _marked(PRINT_END, mark),
        # --print implies --quiet/--simulate; restore normal output (status lines) and downloading
        "--no-quiet",
        "--no-simulate",
    ]
    if opts.playlist:
        args += ["--yes-playlist", "--ignore-errors"]
    else:
        args.append("--no-playlist")

    if opts.mode == "audio":
        args += format_selector("audio", "best", opts.audio_format)  # type: ignore[arg-type]
        thumb_ok = opts.audio_format in THUMBNAIL_AUDIO_FORMATS
    else:
        args += format_selector("video", opts.quality, opts.container, opts.wants_h264)
        thumb_ok = opts.container in THUMBNAIL_CONTAINERS
        if opts.subtitles:
            args += ["--write-subs", "--sub-langs", opts.subtitle_langs or "vi,en"]
            if not opts.wants_h264:  # it would rewrite a file that was already there: core.h264 embeds them
                args.append("--embed-subs")

    if opts.embed_thumbnail and opts.wants_h264:
        # Only write the picture; core.h264 embeds it. yt-dlp's --embed-thumbnail fails on webm and
        # rewrites a file that was already there. Empty pl_thumbnail: no picture for the playlist itself.
        args += ["--write-thumbnail", "-o", "pl_thumbnail:"]
    elif opts.embed_thumbnail and thumb_ok:
        args.append("--embed-thumbnail")
    if opts.cookies_file:
        args += ["--cookies", str(opts.cookies_file)]
    if opts.rate_limit and _valid_rate_limit(opts.rate_limit):
        args += ["--limit-rate", opts.rate_limit.strip()]
    if source is None:
        return [*args, "--", opts.url.strip()]
    # yt-dlp leaves out a part it cannot get and calls that a success; the guard may be what refused it
    return [*args, "--abort-on-unavailable-fragments", "--playlist-items", source.items,
            *pagepick.extractor_args(run_code, want=source.want), "--", pagepick.with_run(source.link, run_code)]


def new_run_code() -> str:
    """Proves to the page plugin that the app, and not a page, started it. New for every process, never stored or logged."""
    return secrets.token_hex(16)


def build_scan_args(url: str, run_code: str, *, known: str = "", ytdlp: Path, deno: Path, cookies_file: str = "",
                    plugin_dir: Path | str) -> list[str]:
    """Pure. ``yt-dlp -J`` of the page plugin: the videos of the page *url*. *known*: see :func:`pagepick.needs_scan`."""
    args = build_probe_args("", True, ytdlp=ytdlp, deno=deno, cookies_file=cookies_file, plugin_dir=plugin_dir)[:-2]
    return [*args, *pagepick.extractor_args(run_code, known=known),
            "--", pagepick.with_run(f"matpick:scan:{url.strip()}", run_code)]


def build_probe_args(
    url: str,
    playlist: bool,
    *,
    ytdlp: Path,
    deno: Path,
    cookies_file: str = "",
    plugin_dir: Path | str | None = None,
    flat: bool = False,
) -> list[str]:
    """Pure. ``yt-dlp -J`` command (``--flat-playlist`` for playlists, else ``--no-playlist``; *flat*: both, so that a
    link that is only a list is not opened video by video).

    *plugin_dir* adds ``--plugin-dirs <dir>`` (see :func:`ytdlp_plugin_dir`).
    """
    args = [
        str(ytdlp), *trust.YTDLP_ARGS, "-J", "--no-warnings", "--no-colors", "--encoding", "utf-8",
        "--js-runtimes", f"deno:{deno}",
    ]
    args += _plugin_args(plugin_dir)
    args.append("--flat-playlist" if playlist else "--no-playlist")
    if flat and not playlist:
        args.append("--flat-playlist")
    if cookies_file:
        args += ["--cookies", str(cookies_file)]
    args += ["--", url.strip()]
    return args


def _num(value: str) -> float | None:
    value = value.strip()
    if not value or value in ("NA", "None", "none", "nan"):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def parse_progress_line(line: str) -> Progress | None:
    """Pure. Parse ``MAT|downloaded|total|speed|eta|status[|frag_index|frag_count]``.

    ``NA`` fields become ``None``.

    * Fragmented downloads (HLS/DASH, ``frag_count`` known): the byte total is only an estimate
      that swings wildly (712 B on the manifest line, then 14 KB .. 60 MB), so the percentage is
      ``(frag_index - 1) / frag_count`` (``frag_index`` is the 1-based fragment in progress).
      Lines of fragment 0 (manifest / init) are ``valid=False``.
    * Plain downloads: ``downloaded / total``; a "downloading" line with ``downloaded >= total``
      is an implausible estimate -> ``valid=False``.

    Callers skip ``valid=False`` lines entirely (percentage, speed and ETA).
    """
    line = line.strip()
    if not line.startswith("MAT|"):
        return None
    parts = line.split("|")
    if len(parts) < 6:
        return None
    downloaded_f = _num(parts[1])
    total_f = _num(parts[2])
    speed = _num(parts[3])
    eta_f = _num(parts[4])
    status = parts[5].strip() or "downloading"
    downloaded = int(downloaded_f or 0)
    total = int(total_f) if total_f else None
    fi = _num(parts[6]) if len(parts) > 6 else None
    fc = _num(parts[7]) if len(parts) > 7 else None
    frag_index = int(fi) if fi is not None else None
    frag_count = int(fc) if fc else None
    valid = True
    if status == "finished":
        pct = 100.0
    elif frag_count and frag_index is not None:
        pct = max(0.0, min(100.0, (frag_index - 1) * 100.0 / frag_count))
        valid = frag_index >= 1
    elif total:
        pct = max(0.0, min(100.0, downloaded * 100.0 / total))
        valid = downloaded < total
    else:
        pct = 0.0
    eta = int(eta_f) if eta_f is not None else None
    return Progress(pct=pct, downloaded=downloaded, total=total, speed=speed, eta=eta, status=status,
                    fragment_index=frag_index, fragment_count=frag_count, valid=valid)


def classify_error(stderr: str) -> str:
    """Pure. yt-dlp output -> i18n key (``error.login_required`` ... ``error.generic``)."""
    return errors.classify_ytdlp_error(stderr)


def format_speed(bps: float | None) -> str:
    """Pure. Bytes/second -> ``"2.3 MB/s"`` (1024 base); ``""`` when unknown."""
    if bps is None or bps <= 0:
        return ""
    units = ("B/s", "KB/s", "MB/s", "GB/s")
    value = float(bps)
    i = 0
    while value >= 1024 and i < len(units) - 1:
        value /= 1024
        i += 1
    return f"{value:.0f} {units[i]}" if i == 0 else f"{value:.1f} {units[i]}"


def format_eta(seconds: float | int | None) -> str:
    """Pure. Seconds -> ``"00:42"`` / ``"1:02:03"``; ``""`` when unknown."""
    if seconds is None or seconds < 0:
        return ""
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def _int_or_none(v: Any) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _float_or_none(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def parse_media_info(data: dict, url: str = "") -> MediaInfo:
    """Pure. ``yt-dlp -J`` JSON -> :class:`MediaInfo`."""
    is_playlist = data.get("_type") in ("playlist", "multi_video")
    formats: list[FormatInfo] = []
    for f in data.get("formats") or []:
        vcodec = f.get("vcodec")
        acodec = f.get("acodec")
        formats.append(
            FormatInfo(
                format_id=str(f.get("format_id", "")),
                ext=str(f.get("ext", "")),
                height=_int_or_none(f.get("height")),
                fps=_float_or_none(f.get("fps")),
                vcodec=vcodec,
                acodec=acodec,
                filesize=_int_or_none(f.get("filesize") or f.get("filesize_approx")),
                note=str(f.get("format_note") or f.get("format") or ""),
                width=_int_or_none(f.get("width")),
            )
        )
    # short side, like the Quality box (portrait 720x1280 is "720p"); vcodec None = unknown codec
    # but sized, so video; "none" = audio-only / storyboard
    heights = sorted(
        {s for f in formats if f.vcodec != "none" and (s := short_side(f.width, f.height))},
        reverse=True,
    )
    thumb = data.get("thumbnail")
    if not thumb and data.get("thumbnails"):
        thumb = (data["thumbnails"][-1] or {}).get("url")
    entries = data.get("entries") or []
    return MediaInfo(
        url=url or str(data.get("webpage_url") or data.get("original_url") or ""),
        title=str(data.get("title") or data.get("id") or ""),
        uploader=str(data.get("uploader") or data.get("channel") or data.get("uploader_id") or ""),
        duration=_float_or_none(data.get("duration")),
        thumbnail_url=thumb,
        formats=formats,
        is_playlist=is_playlist,
        entries=(data.get("playlist_count") or len(entries) or 0) if is_playlist else 1,
        available_heights=tuple(heights),
        raw=data,
    )


def is_valid_url(url: str) -> bool:
    return bool(_URL_RE.match(url.strip()))


# =============================================================================
# Process tree management (Windows Job Object + taskkill fallback)
# =============================================================================


class _WinJob:
    """Thin ctypes wrapper around a Windows Job Object with ``KILL_ON_JOB_CLOSE``."""

    _api: Any = None

    @classmethod
    def _load(cls) -> Any:
        if cls._api is not None:
            return cls._api
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class EXTENDED(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC),
                ("IoInfo", IO),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.TerminateJobObject.restype = wintypes.BOOL
        k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        cls._api = (ctypes, k32, EXTENDED)
        return cls._api

    def __init__(self, handle: int) -> None:
        self.handle = handle
        self._lock = threading.Lock()

    @classmethod
    def for_process(cls, proc: subprocess.Popen, memory: int = 0) -> "_WinJob | None":
        """*memory*: bytes all processes of the job may commit together, 0 = no limit."""
        if sys.platform != "win32":
            return None
        try:
            ctypes, k32, EXTENDED = cls._load()
            h = k32.CreateJobObjectW(None, None)
            if not h:
                return None
            info = EXTENDED()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if memory:
                info.BasicLimitInformation.LimitFlags |= 0x200  # JOB_OBJECT_LIMIT_JOB_MEMORY
                info.JobMemoryLimit = memory
            if not k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(h)
                return None
            if not k32.AssignProcessToJobObject(h, int(proc._handle)):  # type: ignore[attr-defined]
                log.debug("AssignProcessToJobObject failed: %s", ctypes.get_last_error())
                k32.CloseHandle(h)
                return None
            return cls(h)
        except Exception:  # noqa: BLE001 - best effort, taskkill fallback remains
            log.debug("job object unavailable", exc_info=True)
            return None

    def terminate(self) -> bool:
        """Kill every process in the job. True if the OS accepted the request."""
        with self._lock:
            if self.handle:
                _, k32, _ = self._load()
                return bool(k32.TerminateJobObject(self.handle, 1))
            return False

    def close(self) -> None:
        with self._lock:
            if self.handle:
                _, k32, _ = self._load()
                k32.CloseHandle(self.handle)
                self.handle = 0


PROC_TMP_PREFIX = "proc-"
COVER_TMP_PREFIX = "cover-"  # core.h264


def _private_tmp() -> Path | None:
    """A fresh ``<temp_dir>/proc-<id>`` folder, or None (then the child inherits %TEMP%)."""
    try:
        d = paths.temp_dir() / f"{PROC_TMP_PREFIX}{uuid.uuid4().hex[:12]}"
        d.mkdir(parents=True, exist_ok=False)
        return d
    except OSError:
        log.debug("private TEMP unavailable", exc_info=True)
        return None


def _remove_private_tmp(tmp: Path) -> None:
    """Delete a private TEMP folder; files still locked by a dying process get a few short retries."""
    for delay in (0.0, 0.1, 0.3, 0.6):
        if delay:
            time.sleep(delay)
        shutil.rmtree(tmp, ignore_errors=True)
        if not tmp.exists():
            return
    log.debug("private TEMP left behind (cleaned at next start): %s", tmp)


def cleanup_stale_tmp(max_age_s: float = 12 * 3600) -> int:
    """Start-up housekeeping: delete ``proc-*`` folders and ``cover-*`` files older than *max_age_s*
    (left by a crash). Never raises."""
    removed = 0
    try:
        now = time.time()
        for d in paths.temp_dir().glob(f"{PROC_TMP_PREFIX}*"):
            try:
                if d.is_dir() and now - d.stat().st_mtime > max_age_s:
                    shutil.rmtree(d, ignore_errors=True)
                    removed += not d.exists()
            except OSError:
                pass
        for f in paths.temp_dir().glob(f"{COVER_TMP_PREFIX}*"):
            try:
                if f.is_file() and now - f.stat().st_mtime > max_age_s:
                    f.unlink()
                    removed += 1
            except OSError:
                pass
    except Exception:  # noqa: BLE001
        log.debug("cleanup_stale_tmp failed", exc_info=True)
    return removed


def _resume_process(proc: subprocess.Popen) -> None:
    """Resume a process created with ``CREATE_SUSPENDED`` (``NtResumeProcess``; kills it if that fails)."""
    try:
        import ctypes

        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.restype = ctypes.c_long
        ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
        status = ntdll.NtResumeProcess(ctypes.c_void_p(int(proc._handle)))  # type: ignore[attr-defined]
        if status == 0:
            return
        log.error("NtResumeProcess failed: 0x%08x", status & 0xFFFFFFFF)
    except Exception:  # noqa: BLE001
        log.exception("could not resume child process")
    try:
        proc.kill()  # never leave a frozen child behind
    except OSError:
        pass


def kill_process_tree(proc: subprocess.Popen) -> None:
    """``taskkill /PID <pid> /T /F`` then ``proc.kill()`` (fallback when no job object)."""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                **engines.popen_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired):
            log.warning("taskkill failed for pid %s", proc.pid, exc_info=True)
    try:
        proc.kill()
    except OSError:
        pass


class ProcessTree:
    """A child process and every process it spawns.

    The child is put in a Job Object with ``KILL_ON_JOB_CLOSE``: :meth:`kill` terminates the
    whole tree, and if this app dies the OS closes the handle and kills the tree as well.
    """

    def __init__(self, args: list[str], *, stdout: Any = subprocess.PIPE, stderr: Any = subprocess.STDOUT,
                 cwd: str | os.PathLike[str] | None = None, ca_bundle: bool = False, memory: int = 0) -> None:
        """*ca_bundle*: for yt-dlp, see :mod:`mat.core.trust`; *args* must then hold absolute paths only.
        *memory*: limit in bytes for the whole tree (:data:`PROBE_MEMORY`), 0 = none."""
        self.args = args
        kw = engines.popen_kwargs()
        # Private TEMP per process tree: yt-dlp.exe is a PyInstaller onefile exe that unpacks ~30 MB into
        # %TEMP%\_MEI*; a killed tree (Cancel) cannot clean that up, so close() deletes the whole folder.
        self._tmp = _private_tmp()
        if self._tmp is not None:
            env = dict(os.environ)
            env["TMP"] = env["TEMP"] = str(self._tmp)
            kw["env"] = env
            name = trust.write_bundle(self._tmp) if ca_bundle else None
            if name is not None:
                env[trust.ENV_VAR] = name
                cwd, ca_bundle = self._tmp, False
        if ca_bundle:  # no bundle: yt-dlp's own certifi is safer than the Windows store alone
            self.args = args = trust.without_ytdlp_args(args)
        suspended = sys.platform == "win32"
        if suspended:
            with contextlib.suppress(Exception):
                _WinJob._load()  # takes 80 ms the first time: if the app died then, the suspended child would stay forever
            # Start suspended, join the job, then resume: otherwise a fast child (the PyInstaller bootloader
            # of yt-dlp.exe) can spawn its own child before it is in the job, and that one would survive kill().
            kw["creationflags"] = kw.get("creationflags", 0) | 0x00000004  # CREATE_SUSPENDED
        try:
            self.proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                cwd=cwd,
                **kw,
            )
        except OSError:  # not a program, blocked by antivirus...: nobody will call close()
            if self._tmp is not None:
                _remove_private_tmp(self._tmp)
            raise
        try:
            self._job = _WinJob.for_process(self.proc, memory)
        finally:
            if suspended:
                _resume_process(self.proc)
        self.killed = False

    @property
    def pid(self) -> int:
        return self.proc.pid

    def kill(self) -> None:
        """Non-blocking: safe to call from the GUI thread.

        ``TerminateJobObject`` kills the whole tree synchronously and cheaply. Only when no job
        object is available (or it failed) does ``taskkill /T /F`` run - on a background thread,
        because it can take seconds.
        """
        self.killed = True
        if self._job is not None:
            try:
                if self._job.terminate():
                    return
            except Exception:  # noqa: BLE001
                log.debug("TerminateJobObject failed", exc_info=True)
        threading.Thread(target=kill_process_tree, args=(self.proc,), daemon=True, name="taskkill").start()

    def wait(self, timeout: float | None = None) -> int:
        return self.proc.wait(timeout)

    def close(self) -> None:
        """Release the job handle (kills any straggler still inside the job) and delete the private TEMP."""
        if self._job is not None:
            self._job.close()
            self._job = None
        tmp, self._tmp = getattr(self, "_tmp", None), None
        if tmp is not None:
            _remove_private_tmp(tmp)

    def communicate(self, timeout: float, *, cancel: threading.Event | None = None,
                    last_words: bytes = b"") -> tuple[bytes, bytes]:
        """Like ``Popen.communicate``, but kills the whole tree on timeout (then re-raises), when *cancel* is set
        (:class:`MatError` ``error.cancelled``) and when it prints more than :data:`MAX_ENGINE_OUTPUT` (``error.generic``).

        *last_words*: a process that prints this has failed and must end within :data:`END_AFTER_ERROR`."""
        deadline = time.monotonic() + timeout
        kept: tuple[bytearray, bytearray] = (bytearray(), bytearray())
        too_much, failing = threading.Event(), threading.Event()

        def read(stream: Any, text: bytearray) -> None:
            with contextlib.suppress(OSError, ValueError):
                while chunk := stream.read1(1 << 16):
                    if len(text) + len(chunk) > MAX_ENGINE_OUTPUT:
                        too_much.set()
                        self.kill()
                        return
                    text += chunk
                    if last_words and last_words in text[-len(chunk) - len(last_words):]:
                        failing.set()

        pairs = [(s, k) for s, k in zip((self.proc.stdout, self.proc.stderr), kept) if s is not None]
        readers = [threading.Thread(target=read, args=pair, daemon=True) for pair in pairs]
        for t in readers:
            t.start()
        hurried = False
        try:
            while self.proc.poll() is None or any(t.is_alive() for t in readers):
                if cancel is not None and cancel.is_set():
                    raise MatError(errors.CANCELLED)
                if failing.is_set() and not hurried:
                    hurried, deadline = True, min(deadline, time.monotonic() + END_AFTER_ERROR)
                if time.monotonic() >= deadline:
                    if not hurried:
                        raise subprocess.TimeoutExpired(self.args, timeout)
                    break
                busy = next((t for t in readers if t.is_alive()), None)
                if busy is not None:
                    busy.join(0.05)
                else:
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        self.proc.wait(0.05)
        finally:
            if self.proc.poll() is None or any(t.is_alive() for t in readers):
                self.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.proc.wait(10)
                for t in readers:
                    t.join(1)
            self.close()
            for t, (stream, _text) in zip(readers, pairs):
                if not t.is_alive():
                    stream.close()
        if too_much.is_set():
            raise MatError(errors.GENERIC, f"{Path(self.args[0]).name} printed more than {MAX_ENGINE_OUTPUT >> 20} MB")
        return bytes(kept[0]), bytes(kept[1])


def run_engine(args: list[str], timeout: float, *, ca_bundle: bool = False, memory: int = 0,
               cancel: threading.Event | None = None, last_words: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    """Run an engine to completion (stdout/stderr captured), killing the tree on timeout. See :class:`ProcessTree`."""
    pt = ProcessTree(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, ca_bundle=ca_bundle, memory=memory)
    out, err = pt.communicate(timeout, cancel=cancel, last_words=last_words)
    return subprocess.CompletedProcess(args, pt.proc.returncode, out, err)


def _decode(b: bytes) -> str:
    return b.decode("utf-8", errors="replace")


def private_cookies_copy(cookies_file: str) -> Path | None:
    """Copy the user's cookies file to a private temp file (yt-dlp rewrites the file it is given).

    Returns ``None`` when *cookies_file* is empty. Raises :class:`DownloadError`
    ``error.file_not_found`` if it cannot be read. The caller deletes the copy.
    """
    if not cookies_file:
        return None
    import shutil
    import tempfile

    from mat.core import paths

    src = Path(cookies_file)
    if not src.is_file():
        raise DownloadError(errors.FILE_NOT_FOUND, f"cookies file not found: {src}", path=str(src))
    folder = paths.temp_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="cookies-", suffix=".txt", dir=folder)
        os.close(fd)
        shutil.copyfile(src, name)
    except OSError as exc:
        raise DownloadError(errors.FILE_NOT_FOUND, str(exc), path=str(src)) from exc
    return Path(name)


def _drop_file(path: Path | None) -> None:
    if path is not None:
        try:
            path.unlink()
        except OSError:
            log.debug("cannot delete %s", path, exc_info=True)


# =============================================================================
# Probe
# =============================================================================


def _engine_paths() -> tuple[Path, Path, Path]:
    """(yt-dlp, ffmpeg dir, deno) or raise :class:`DownloadError` ``error.engine_missing``."""
    found: dict[str, Path] = {}
    for name in ("yt-dlp", "ffmpeg", "deno"):
        p = engines.find(name)
        if p is None:
            raise DownloadError(errors.ENGINE_MISSING, f"engine not found: {name}", name=name)
        found[name] = p.absolute()  # yt-dlp runs in another folder (ProcessTree, ca_bundle)
    return found["yt-dlp"], found["ffmpeg"].parent, found["deno"]


def _hide(text: str, run_code: str) -> str:
    return text.replace(run_code, "*") if run_code else text


def _read_json(args: list[str], timeout: float, cancel: threading.Event | None, run_code: str = "") -> tuple[dict | None, str]:
    """``(result, "")`` or ``(None, what yt-dlp said)`` of a ``yt-dlp -J`` command."""
    import json

    try:
        res = run_engine(args, timeout, ca_bundle=True, memory=PROBE_MEMORY, cancel=cancel,
                         last_words=_PLUGIN_FAILED.encode() if run_code else b"")
    except subprocess.TimeoutExpired as exc:
        raise DownloadError(errors.TIMEOUT, f"yt-dlp -J timed out after {timeout:.0f}s") from exc
    except OSError as exc:
        raise DownloadError(errors.ENGINE_MISSING, str(exc), name="yt-dlp") from exc
    out, err = _decode(res.stdout), _hide(_decode(res.stderr), run_code)
    if res.returncode != 0 or not out.strip():
        return None, (err or out[-4000:]).strip()
    try:
        data = json.loads(out)
    except (ValueError, RecursionError) as exc:
        raise DownloadError(errors.GENERIC, _hide(out[-4000:], run_code) + "\n" + err) from exc
    if not isinstance(data, dict):
        raise DownloadError(errors.GENERIC, out[-4000:] + "\n" + err)
    return data, ""


def _scan(url: str, known: str, cookies: str, cancel: threading.Event | None) -> tuple[pagepick.Scan, str]:
    """Second pass: the videos of the page, and what yt-dlp said when it failed. Raises only when cancelled."""
    ytdlp, _ffdir, deno = _engine_paths()
    plugins = ytdlp_plugin_dir()
    if plugins is None:
        return pagepick.failed_scan(""), "the page plugin is missing"
    code = new_run_code()
    args = build_scan_args(url, code, known=known, ytdlp=ytdlp, deno=deno, cookies_file=cookies, plugin_dir=plugins)
    try:
        data, raw = _read_json(args, SCAN_TIMEOUT, cancel, code)
    except MatError as exc:
        if exc.key == errors.CANCELLED:
            raise
        slow = exc.key == errors.TIMEOUT
        return pagepick.Scan(code="slow") if slow else pagepick.failed_scan(""), exc.raw_log
    return (pagepick.failed_scan(raw), raw) if data is None else (pagepick.read_scan(data), "")


def probe(url: str, playlist: bool = False, cookies_file: str = "", timeout: float = PROBE_TIMEOUT,
          status_cb: Callable[[str], None] | None = None, cancel: threading.Event | None = None,
          flat: bool = False) -> MediaInfo:
    """Blocking ``yt-dlp -J``; call only from a worker thread. Raises :class:`DownloadError`.

    A page of an unknown site is then scanned for all its videos (:mod:`mat.core.pagepick`): ``MediaInfo.picks``, or the
    result of the first pass with a ``ticket`` and maybe a ``notice``. *status_cb* gets ``download.status.scanning`` when that
    starts. Setting *cancel* ends yt-dlp and all it has started; raises ``error.cancelled``. *flat*: see
    :func:`build_probe_args`.
    """
    url = clean_link(url)
    if not is_valid_url(url):
        raise DownloadError(errors.INVALID_URL, url, url=url)
    ytdlp, _ffdir, deno = _engine_paths()
    cookies = private_cookies_copy(cookies_file)
    log.info("probe: %s", url)
    try:
        args = build_probe_args(
            url, playlist, ytdlp=ytdlp, deno=deno, cookies_file=str(cookies or ""), plugin_dir=ytdlp_plugin_dir(),
            flat=flat,
        )
        data, raw = _read_json(args, timeout, cancel)
        scan_it, known = pagepick.needs_scan(url, data, raw, platforms.detect(url) is not None)
        if scan_it:
            if status_cb is not None:
                status_cb(STATUS_SCANNING)
            scan, scan_raw = _scan(url, known, str(cookies or ""), cancel)
    finally:
        _drop_file(cookies)
    if not scan_it:
        if data is None:
            key, params = errors.classify_ytdlp_failure(raw, url)
            raise DownloadError(key, raw, **params)
        return replace(parse_media_info(data, url), ticket=pagepick.PLAIN)
    result = pagepick.after_the_scan(url, data, raw, scan)
    log.info("scan: %d videos, complete=%s, blocked=%d, code=%s -> %s", len(scan.found), scan.complete, scan.blocked,
             scan.code or "-", result.error or result.ticket.split(":")[1:2] or len(result.picks))
    if result.error:
        if result.error == errors.GENERIC and errors.classify_ytdlp_error(scan_raw) == errors.OUT_OF_MEMORY:
            raise DownloadError(errors.OUT_OF_MEMORY, scan_raw)
        raise DownloadError(result.error, "\n".join(t for t in (raw, scan_raw) if t))
    info = parse_media_info(data or {}, url)
    if result.picks:
        return replace(info, title=info.title or result.picks[0].title, thumbnail_url=None, picks=result.picks, ticket="",
                       entries=info.entries if result.items is None else result.items)
    if result.ticket == pagepick.PLAIN:
        return replace(info, ticket=pagepick.PLAIN)
    # the picture would be fetched outside the guard
    return replace(info, thumbnail_url=None, ticket=result.ticket, notice=result.notice, scan_cut=result.cut,
                   entries=info.entries if result.items is None else result.items)


class ProbeWorker(QObject):
    """Run :func:`probe` in a QThread: ``worker.moveToThread(t); t.started.connect(worker.run)``."""

    finished = Signal(object)  # MediaInfo
    failed = Signal(str, str)  # (i18n key, raw)

    def __init__(self, url: str, playlist: bool, cookies_file: str = "", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.url = url
        self.playlist = playlist
        self.cookies_file = cookies_file
        self.error_params: dict[str, Any] = {}

    def run(self) -> None:
        try:
            info = probe(self.url, self.playlist, self.cookies_file)
        except MatError as exc:
            self.error_params = exc.params
            self.failed.emit(exc.key, exc.raw_log)
        except Exception:  # noqa: BLE001
            log.exception("probe crashed")
            self.failed.emit(errors.GENERIC, traceback.format_exc())
        else:
            self.finished.emit(info)


# =============================================================================
# Job base + queue base (shared with converter)
# =============================================================================

JobState = Literal["queued", "running", "done", "failed", "cancelled"]


class JobBase(QObject):
    """Common signals/state for Download/Convert jobs. Subclasses implement :meth:`_execute`."""

    progress = Signal(float, str, str)  # pct 0..100, speed, eta
    status_changed = Signal(str)  # i18n key
    finished = Signal(str)  # absolute output path
    failed = Signal(str, str)  # (i18n error.*, raw_log)
    cancelled = Signal()
    log_line = Signal(str)

    LOG_TAIL = 400

    def __init__(self, job_id: str, options: Any, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.job_id = job_id
        self.options = options
        self.state: JobState = "queued"
        self.error_key: str = ""
        self.error_params: dict[str, Any] = {}
        self.raw_log: str = ""
        self.output_path: Path | None = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._proc: ProcessTree | None = None
        self._tail: collections.deque[str] = collections.deque(maxlen=self.LOG_TAIL)
        self._status = ""

    # ---- called from the job's thread -------------------------------------------

    def run(self) -> None:
        self.state = "running"
        try:
            if self._cancel.is_set():
                self._finish_cancelled()
                return
            self._execute()
        except MatError as exc:
            if self._cancel.is_set():
                self._finish_cancelled()
            else:
                self._finish_failed(exc.key, exc.raw_log or self.tail_text(), **exc.params)
        except Exception:  # noqa: BLE001
            log.exception("%s %s crashed", type(self).__name__, self.job_id)
            self._finish_failed(errors.GENERIC, traceback.format_exc() + "\n" + self.tail_text())

    def _execute(self) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def _set_status(self, key: str) -> None:
        if key != self._status:
            self._status = key
            self.status_changed.emit(key)

    def _emit_log(self, line: str) -> None:
        self._tail.append(line)
        self.log_line.emit(line)

    def tail_text(self) -> str:
        return "\n".join(self._tail)

    def _start_process(self, args: list[str], **kw: Any) -> ProcessTree:
        with self._lock:
            if self._cancel.is_set():
                raise MatError(errors.CANCELLED)
            self._emit_log("$ " + self._for_log(subprocess.list2cmdline(args)))
            self._proc = ProcessTree(args, **kw)
            return self._proc

    def _for_log(self, line: str) -> str:
        return line

    def _end_process(self) -> None:
        with self._lock:
            if self._proc is not None:
                self._proc.close()
                self._proc = None

    def _finish_done(self, out_path: str) -> None:
        self.state = "done"
        self.finished.emit(out_path)

    def _finish_failed(self, key: str, raw: str, **params: Any) -> None:
        self.state = "failed"
        self.error_key = key
        self.error_params = params
        self.raw_log = raw
        log.warning("%s %s failed: %s %s", type(self).__name__, self.job_id, key, params)
        self.failed.emit(key, raw)

    def _finish_cancelled(self) -> None:
        self.state = "cancelled"
        try:
            self._cleanup_after_cancel()
        except Exception:  # noqa: BLE001
            log.warning("cleanup after cancel failed", exc_info=True)
        self.cancelled.emit()

    def _cleanup_after_cancel(self) -> None:
        """Delete partial files. Overridden by subclasses."""

    # ---- thread-safe ---------------------------------------------------------------

    @property
    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self) -> None:
        """Thread-safe. Kill the process tree; :meth:`run` then cleans up and emits ``cancelled``."""
        self._cancel.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            proc.kill()


def _remove_with_retry(path: Path, attempts: int = 10, delay: float = 0.2) -> bool:
    """Delete a file, retrying while Windows still holds a handle from the killed process."""
    for _ in range(attempts):
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return True
        except PermissionError:
            time.sleep(delay)
        except OSError:
            log.debug("cannot delete %s", path, exc_info=True)
            return False
    return False


_ORPHANS: list[tuple[QThread, Any]] = []


def _forget_orphan(thread: QThread) -> None:
    _ORPHANS[:] = [(t, j) for t, j in _ORPHANS if t is not thread]


class JobQueueBase(QObject):
    """FIFO queue running up to ``max_parallel`` jobs, each in its own ``QThread`` (ADR-006).

    Lives in the main (GUI) thread. Job signals arrive here as queued connections, so a
    running Qt event loop is required (the app has one; scripts use ``QCoreApplication``).
    """

    job_added = Signal(str, object)  # (job_id, job)
    job_started = Signal(str)
    job_finished = Signal(str, str)  # (job_id, state) state in done|failed|cancelled
    queue_idle = Signal()

    def __init__(self, max_parallel: int = 2, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._max_parallel = max(1, int(max_parallel))
        self._jobs: dict[str, JobBase] = {}
        self._order: list[str] = []
        self._pending: collections.deque[str] = collections.deque()
        self._threads: dict[str, QThread] = {}
        self._held: dict[str, Any] = {}  # _exclusive_key of every job in _threads, also after remove()
        self._running: set[str] = set()

    # ---- to implement -----------------------------------------------------------------

    def _create_job(self, job_id: str, options: Any, **kw: Any) -> JobBase:  # pragma: no cover
        raise NotImplementedError

    def _exclusive_key(self, options: Any) -> Any:
        """Jobs with the same key never run at the same time; ``None`` = no restriction."""
        return None

    # ---- API ------------------------------------------------------------------------

    @property
    def max_parallel(self) -> int:
        return self._max_parallel

    @max_parallel.setter
    def max_parallel(self, value: int) -> None:
        self._max_parallel = max(1, min(8, int(value)))
        self._schedule()

    def add(self, options: Any, **kw: Any) -> str:
        job_id = uuid.uuid4().hex
        job = self._create_job(job_id, options, **kw)
        self._jobs[job_id] = job
        self._order.append(job_id)
        self._pending.append(job_id)
        self.job_added.emit(job_id, job)
        self._schedule()
        return job_id

    def cancel(self, job_id: str) -> None:
        job = self._jobs.get(job_id)
        if job is None or job.state in ("done", "failed", "cancelled"):
            return
        if job_id in self._pending:
            self._pending.remove(job_id)
            job.state = "cancelled"
            job.cancelled.emit()
            self.job_finished.emit(job_id, "cancelled")
            self._check_idle()
            return
        job.cancel()

    def cancel_all(self) -> None:
        for job_id in list(self._pending):
            self.cancel(job_id)
        for job_id in list(self._running):
            self.cancel(job_id)

    def retry(self, job_id: str) -> str:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return self.add(job.options)

    def remove(self, job_id: str) -> None:
        if job_id in self._running:
            return
        if job_id in self._pending:
            self._pending.remove(job_id)
        job = self._jobs.pop(job_id, None)
        if job_id in self._order:
            self._order.remove(job_id)
        if job is not None:
            job.deleteLater()

    def job(self, job_id: str) -> JobBase | None:
        return self._jobs.get(job_id)

    def jobs(self) -> list[JobBase]:
        return [self._jobs[j] for j in self._order if j in self._jobs]

    def is_busy(self) -> bool:
        return bool(self._running or self._pending)

    def running_count(self) -> int:
        return len(self._running)

    def shutdown(self, timeout_ms: int = 10000) -> None:
        """Cancel everything and wait for worker threads (call from ``closeEvent``).

        A thread still running after *timeout_ms* is kept alive (with its job) in a module-level
        list so Python never destroys a running ``QThread`` ("Destroyed while thread is still running").
        """
        self.cancel_all()
        deadline = time.monotonic() + timeout_ms / 1000
        for job_id, thread in list(self._threads.items()):
            remaining = max(0, int((deadline - time.monotonic()) * 1000))
            thread.quit()
            if not thread.wait(remaining):
                log.warning("job %s did not stop within %d ms; keeping its thread alive", job_id, timeout_ms)
                _ORPHANS.append((thread, self._jobs.get(job_id)))
                thread.finished.connect(lambda t=thread: _forget_orphan(t))

    # ---- internals ----------------------------------------------------------------

    def _schedule(self) -> None:
        while len(self._running) < self._max_parallel:
            # A job that has to wait for another one stays queued and lets the next job pass. Keys are held
            # until the thread ends: a job still cleans up for a moment after its terminal signal.
            busy = set(self._held.values()) - {None}
            job_id = next((j for j in self._pending if self._key_of(self._jobs[j]) not in busy), None)
            if job_id is None:
                return
            self._pending.remove(job_id)
            self._start(self._jobs[job_id])

    def _key_of(self, job: JobBase) -> Any:
        try:
            return self._exclusive_key(job.options)
        except Exception:  # noqa: BLE001 - one odd job must not stop the queue; it fails on its own
            log.warning("no exclusive key for job %s", job.job_id, exc_info=True)
            return None

    def _start(self, job: JobBase) -> None:
        job_id = job.job_id
        thread = QThread()
        thread.setObjectName(f"job-{job_id[:8]}")
        job.moveToThread(thread)
        thread.started.connect(job.run)
        # bound slots of this (main-thread) QObject -> queued connections, run in the GUI thread
        job.finished.connect(self._on_job_finished_sig)
        job.failed.connect(self._on_job_failed_sig)
        job.cancelled.connect(self._on_job_cancelled_sig)
        # quit the thread's event loop once a terminal signal is emitted (quit is thread-safe)
        job.finished.connect(thread.quit)
        job.failed.connect(thread.quit)
        job.cancelled.connect(thread.quit)
        thread.finished.connect(self._on_thread_finished_sig)
        self._threads[job_id] = thread
        self._held[job_id] = self._key_of(job)
        self._running.add(job_id)
        job.state = "running"
        thread.start()
        self.job_started.emit(job_id)

    def _on_job_end(self, job_id: str, state: str) -> None:
        if job_id not in self._running:
            return
        self._running.discard(job_id)
        self.job_finished.emit(job_id, state)
        self._schedule()
        self._check_idle()

    @Slot(str)
    def _on_job_finished_sig(self, _path: str) -> None:
        self._on_sender_end("done")

    @Slot(str, str)
    def _on_job_failed_sig(self, _key: str, _raw: str) -> None:
        self._on_sender_end("failed")

    @Slot()
    def _on_job_cancelled_sig(self) -> None:
        self._on_sender_end("cancelled")

    def _on_sender_end(self, state: str) -> None:
        job = self.sender()
        if isinstance(job, JobBase):
            self._on_job_end(job.job_id, state)

    @Slot()
    def _on_thread_finished_sig(self) -> None:
        thread = self.sender()
        job_id = next((j for j, t in self._threads.items() if t is thread), None)
        if job_id is None:
            return
        self._threads.pop(job_id, None)
        self._held.pop(job_id, None)
        if isinstance(thread, QThread):
            thread.deleteLater()
        if job_id in self._running:  # job ended without a terminal signal (should not happen)
            self._on_job_end(job_id, "failed")
        else:
            self._schedule()  # a job may have been waiting for this thread

    def _check_idle(self) -> None:
        if not self._running and not self._pending:
            self.queue_idle.emit()


# =============================================================================
# Download job
# =============================================================================

_RE_DEST = re.compile(r"^\[(?:download|ExtractAudio|VideoConvertor|VideoRemuxer)\] Destination: (.+)$")
_RE_MERGE = re.compile(r'^\[Merger\] Merging formats into "(.+)"$')
_RE_THUMB = re.compile(r"^\[info\] Writing video thumbnail \S+ to: (.+)$")
_RE_SUBS = re.compile(r"^\[info\] Writing video subtitles to: (.+)$")
_RE_SUBS_PRESENT = re.compile(r"^\[info\] Video subtitle (\S+) is already present$")
_NAMES_FILE = (_RE_DEST, _RE_MERGE, _RE_THUMB, _RE_SUBS)  # not _RE_ALREADY: pre-existing file
_RE_ALREADY = re.compile(r"^\[download\] (.+) has already been downloaded")
_RE_FORMATS = re.compile(r"^\[info\] \S+: Downloading (\d+) format\(s\): (\S+)")
STATUS_PARTIAL = "download.status.partial"
STATUS_DONE_NOT_SCANNED = "download.status.done_not_scanned"
STATUS_PARTIAL_NOT_SCANNED = "download.status.partial_not_scanned"
STATUS_CONVERTING_H264 = "download.status.converting_h264"
_RE_ITEM = re.compile(r"^\[download\] Downloading item (\d+) of (\d+)")
_RE_LIST = re.compile(r"^\[download\] Downloading (?:playlist|multi_video): ")
_SUB_EXTS = (".vtt", ".srt", ".ass", ".ssa", ".ttml", ".json3", ".srv1", ".srv2", ".srv3", ".lrc")
_FORMAT_ID_RE = re.compile(r"\.f(\d+|hls-[\w.-]+|dash-[\w.-]+|http-[\w.-]+)(-[\w]+)?$")
_THUMB_EXTS = (".webp", ".jpg", ".jpeg", ".png")
_JUNK_RE = re.compile(r"(\.part(-Frag\d+)?(\.part)?|\.ytdl|\.part\.tmp)$|\.temp\.[^.]+$", re.IGNORECASE)

STATUS_PREFIXES: tuple[tuple[str, str], ...] = (
    ("[Merger]", "download.status.merging"),
    ("[ExtractAudio]", "download.status.converting"),
    ("[VideoConvertor]", "download.status.converting"),
    ("[EmbedThumbnail]", "download.status.postprocess"),
    ("[ThumbnailsConvertor]", "download.status.postprocess"),
    ("[Metadata]", "download.status.postprocess"),
    ("[EmbedSubtitle]", "download.status.postprocess"),
    ("[FixupM3u8]", "download.status.postprocess"),
    ("[FixupM4a]", "download.status.postprocess"),
    ("[FixupStretched]", "download.status.postprocess"),
    ("[FixupDuplicateMoov]", "download.status.postprocess"),
    ("[FixupTimestamp]", "download.status.postprocess"),
    ("[MoveFiles]", "download.status.postprocess"),
)


def status_for_line(line: str) -> str | None:
    """Pure. yt-dlp output line -> ``download.status.*`` key or ``None``."""
    for prefix, key in STATUS_PREFIXES:
        if line.startswith(prefix):
            return key
    if line.startswith("[download] Destination:") or line.startswith("MAT|"):
        return "download.status.downloading"
    return None


def file_base(path: str) -> str:
    """Pure. ``"X [id].f396.mp4"`` -> ``"X [id]"``; ``"X [id].mp4.part"`` -> ``"X [id]"``."""
    name = Path(path).name
    name = _JUNK_RE.sub("", name)
    stem, dot, _ext = name.rpartition(".")
    if not dot:
        return name
    stem = _FORMAT_ID_RE.sub("", stem)
    return stem


class _OwnLines:
    """Tells the lines yt-dlp prints about a file of its own from those that only look like it.

    yt-dlp prints the title of a list as it is, line breaks included, so a page can make it print any line. That is always
    before the first video, between two videos or after the last one. While it works on a video, from the ``video`` to the
    ``after_video`` line, it names nothing but files, with every odd character replaced. Those lines, and the one with
    the finished file, carry the *mark* of this run, which no page knows. An error ends the video too: after some of them
    there is no ``after_video``."""

    def __init__(self, mark: str) -> None:
        self._mark = mark + "|" if mark else ""
        self._open = False

    def read(self, line: str) -> str:
        """*line* without the mark, or ``""`` when it says something about files and yt-dlp has not said it by itself."""
        for marker in (INFO_MARKER, FILE_MARKER, END_MARKER):
            if line.startswith(marker):
                if not line.startswith(marker + self._mark):
                    return ""
                self._open = marker != END_MARKER
                return marker + line[len(marker + self._mark):]
        if _RE_ITEM.match(line) or line.startswith(("ERROR:", "[download] Finished downloading ")):
            self._open = False
        return line if self._open or not any(rx.match(line) for rx in (*_NAMES_FILE, _RE_SUBS_PRESENT)) else ""


class _ProgressTracker:
    """Combine per-file progress (video part, audio part, playlist item) into one percentage."""

    def __init__(self) -> None:
        self.parts = 1
        self.part_idx = -1
        self.item = 1
        self.items = 1
        self.skipping = False  # current download is a subtitle / thumbnail, not a media part
        self.best = 0.0  # never go backwards within an item

    def on_line(self, line: str) -> None:
        m = _RE_ITEM.match(line)
        if m:
            self.item, self.items = int(m.group(1)), max(1, int(m.group(2)))
            self.part_idx = -1
            self.parts = 1
            self.skipping = False
            self.best = (self.item - 1) * 100.0 / self.items
            return
        m = _RE_FORMATS.match(line)
        if m:
            self.parts = max(1, int(m.group(1)), m.group(2).count("+") + 1)
            self.part_idx = -1
            return
        if _RE_SUBS.match(line) or _RE_THUMB.match(line):
            self.skipping = True
            return
        m = _RE_DEST.match(line)
        if m and line.startswith("[download]"):
            if m.group(1).lower().endswith(_SUB_EXTS + _THUMB_EXTS):
                self.skipping = True
            else:
                self.skipping = False
                self.part_idx = min(self.part_idx + 1, self.parts - 1)

    # Our selectors put the video first ("bv*+ba"). The video stream is usually ~95 % of the bytes, so an even
    # split made the bar crawl to 50 % and then jump to 100 % during the short audio part (QA round 2, n1).
    FIRST_PART_WEIGHT = 0.9

    def _part_span(self, idx: int) -> tuple[float, float]:
        """(start, width) of part ``idx`` inside one item, as fractions of the item."""
        if self.parts <= 1:
            return 0.0, 1.0
        rest = (1.0 - self.FIRST_PART_WEIGHT) / (self.parts - 1)
        if idx == 0:
            return 0.0, self.FIRST_PART_WEIGHT
        return self.FIRST_PART_WEIGHT + rest * (idx - 1), rest

    def overall(self, part_pct: float) -> float:
        """Overall % for a progress line. Lines of a subtitle/thumbnail download do not move it."""
        if self.skipping:
            return self.best
        start, width = self._part_span(max(0, self.part_idx))
        in_item = start + width * part_pct / 100.0
        value = max(0.0, min(100.0, ((self.item - 1) + in_item) * 100.0 / self.items))
        self.best = max(self.best, value)
        return self.best


class _ItemCount:
    """How many videos one run of yt-dlp has to give, going by its own lines, and how many came."""

    def __init__(self) -> None:
        self.total = 0  # 0: no list
        self.done = 0
        self.nested = False
        self._open = False  # an item that has given nothing yet

    def item(self, number: int, of: int) -> None:
        if number == 1:
            self.total += of
        self._open = True

    def list_starts(self) -> None:
        if self._open:  # the item is itself a list, for example a tab of a channel
            self.total -= 1
            self.nested, self._open = True, False

    def file(self) -> bool:
        """False: this item, or the only video, has given its file already."""
        if not self._open and (self.total or self.done):
            return False
        self.done += 1
        self._open = False
        return True


def _path_key(path: str | Path) -> str:
    text = str(path)
    if text[:8].upper() == "\\\\?\\UNC\\":
        text = "\\\\" + text[8:]
    elif text[:4] == "\\\\?\\" and text[5:7] == ":\\":
        text = text[4:]
    return os.path.normcase(os.path.abspath(text))


def _place(folder: str | Path) -> tuple:
    """What *folder* is on the disk, however it is written (short name, junction, drive of ``subst``): volume and number
    of the nearest folder that exists, and the names below it."""
    path, below = _path_key(folder), ()
    while True:
        try:
            found = os.stat(path)
            return (found.st_dev, found.st_ino, *below) if found.st_ino else (os.path.normcase(os.path.realpath(path)), *below)
        except OSError:
            parent, name = os.path.split(path)
            if not name:
                return path, *below
            path, below = parent, (name, *below)


def _same_folder(a: str | Path, b: str | Path) -> bool:
    return _path_key(a) == _path_key(b) or _place(a) == _place(b)


class _Folder:
    """A folder as a part of a key: equal however it is written. The disk is only asked when the rest is equal."""

    def __init__(self, path: str | Path) -> None:
        self._path = path

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Folder) and _same_folder(self._path, other._path)

    def __hash__(self) -> int:
        return 0


def read_info(text: str) -> tuple[str, str, float | None]:
    """Pure. Id, title and length as :data:`PRINT_INFO` prints them, id and title each on one line; ``""`` / ``None`` for
    what is not known."""
    values: list[str] = []
    length = _float_or_none(text.rpartition("|")[2])
    for _ in range(2):
        try:
            value, end = json.JSONDecoder().raw_decode(text)
        except (ValueError, RecursionError):
            value, end = "", len(text.partition("|")[0])
        value = value if isinstance(value, str) and value != "NA" else ""
        # half of a surrogate pair can be neither shown nor logged
        values.append(" ".join(value.encode("utf-16", "surrogatepass").decode("utf-16", "replace").split()))
        text = text[end + 1:]
    return values[0], values[1], length


def _long_name(path: str | Path) -> str:
    """The name of the file, also when *path* has the short one that Windows made for it (``FILMOF~1.MP4``)."""
    name = os.path.basename(_path_key(path))
    return os.path.basename(_path_key(os.path.realpath(path))) if "~" in name else name


class _Claims:
    """Which download is writing, or has written, which file. One for all jobs of the app.

    A line of yt-dlp may come from a title (see :meth:`DownloadJob._is_ours`) and name a file of another job. A file that
    two jobs call theirs is never deleted or replaced."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._files: dict[str, dict[int, bool]] = {}  # _path_key -> number of the job -> is the job over?

    def add(self, key: str, job: int, there: bool) -> None:
        """*there*: the file exists. If not, what earlier jobs made under this name is gone."""
        with self._lock:
            jobs = self._files.setdefault(key, {})
            if not there:
                for other in [j for j, over in jobs.items() if over]:
                    del jobs[other]
            jobs[job] = False

    def finish(self, job: int, results: set[str]) -> None:
        """The job is over: only its results stay its own."""
        with self._lock:
            for key in [k for k, jobs in self._files.items() if job in jobs and k not in results]:
                del self._files[key][job]
                if not self._files[key]:
                    del self._files[key]
            for key in results:
                self._files.setdefault(key, {})[job] = True

    def another(self, path: Path, job: int) -> bool:
        """Another job has named *path*, or the file that *path* is a part of, in whatever way each of them wrote it."""
        with self._lock:
            others = [key for key, jobs in self._files.items() if jobs.keys() - {job}]
        folder, name = os.path.split(_path_key(path))
        names, folders = {name, _long_name(path)}, {folder: True}
        for key in others:
            there, other = os.path.split(key)
            if any(junk_kind(n, o) for n in names for o in {other, _long_name(key)}):
                if there not in folders:
                    folders[there] = _same_folder(there, folder)
                if folders[there]:
                    return True
        return False


_claims = _Claims()
_job_numbers = itertools.count(1)


def _is_below(path: str | Path, folder: str | Path) -> bool:
    """Pure. *path* lies in *folder*, going by the names alone.

    The disk is never asked: a hostile path may name another computer (``\\\\server\\share``), and Windows would log in
    there just to look. Links need no care either, since yt-dlp prints the folder the way it was given to it."""
    return _path_key(path).startswith(_path_key(folder).rstrip("\\/") + os.sep)


def _subtitle_tail(path: str) -> str:
    return ".".join(path.rsplit(".", 2)[1:])  # "<stem>.<lang>.<ext>" -> "<lang>.<ext>"


class DownloadJob(JobBase):
    """One link. Signals: see :class:`JobBase`; ``finished`` carries the final file path.

    Fewer files than there should be are never plain "done": the last status is then :data:`STATUS_PARTIAL` or
    :data:`STATUS_PARTIAL_NOT_SCANNED`, with ``error_params = {"done", "total", "count"}`` (*count*: how many are missing).

    With ``options.prefer_h264`` every downloaded file is then checked and, if needed, converted
    (:func:`mat.core.h264.make_shareable`, status ``download.status.converting_h264``).

    A link of an unknown site that nobody has analyzed (no ``pick``, no ``ticket``) is analyzed first, like in :func:`probe`,
    and the best video is taken, or with ``playlist`` every video that does not look like an ad, one yt-dlp run each.
    ``error.pick_required`` when the choice is not clear.
    """

    PROGRESS_INTERVAL = 0.1  # seconds between progress emits
    H264_DOWNLOAD_SHARE = 0.75  # prefer_h264: the download fills this part of the bar, converting the rest

    def __init__(self, job_id: str, options: DownloadOptions, parent: QObject | None = None) -> None:
        super().__init__(job_id, options, parent)
        self.options: DownloadOptions = options
        self.title: str = options.url
        self.video_id: str = ""
        self._length: float | None = None  # of the item in progress, seconds
        self.output_paths: list[str] = []
        self._seen_paths: list[str] = []  # files of the item in progress (reset after each MATFILE)
        self._started_at = 0.0
        self.skipped_count = 0  # videos that should have come and did not
        self._total = self._done = 0  # videos of all runs that are over
        self._count = _ItemCount()  # of the run in progress
        self._run_no, self._runs = 0, 1
        self._owners: dict[str, tuple[str, str, float | None]] = {}  # _path_key(file) -> id, title and length of its video
        self._outside = False  # a file was left alone because of _is_ours
        self._item_no: int | None = None
        self._failed_items: set[object] = set()
        self._written: set[str] = set()  # files yt-dlp said it was writing in this job (_path_key)
        self._number = next(_job_numbers)  # in _claims
        # prefer_h264 + embed_thumbnail: pictures written by this job, embedded by us, then deleted
        self._thumbs: list[Path] = []
        self._item_thumb: Path | None = None  # of the item in progress
        self._covers: dict[str, Path] = {}  # _path_key(video) -> picture
        # prefer_h264 + subtitles: "vi.vtt" = what follows "<video stem>." in the file name
        self._item_subs: list[str] = []
        self._subs: dict[str, list[Path]] = {}  # _path_key(video) -> subtitle files, embedded but never deleted
        #: True when the download itself succeeded and only the H.264 conversion failed, whatever
        #: ``error_key`` says (disk full...). The files are in ``output_paths``.
        self.conversion_failed = False
        self._download_share = self.H264_DOWNLOAD_SHARE if options.wants_h264 else 1.0
        self._playlist = options.playlist and not options.pick
        self._not_scanned = False  # downloaded without anybody having seen the warning of the analysis
        self._run_code = ""  # of the process that runs, for the page plugin
        self._mark = ""  # the same for _OwnLines
        self._blocked = False  # the guard of the page plugin stopped something
        self._item_blocked = False  # the same for the item in progress
        self._item_file = ""  # what the item in progress has given
        self._names_have_id = options.names_have_id

    def _execute(self) -> None:
        try:
            self._download()
        finally:
            for thumb in self._thumbs:
                self._remove_own(thumb)
            _claims.finish(self._number, {_path_key(p) for p in self.output_paths})

    def _download(self) -> None:
        url = clean_link(self.options.url)
        opts = replace(self.options, url=url)
        if not is_valid_url(url):
            raise DownloadError(errors.INVALID_URL, url, url=url)
        ytdlp, ffdir, deno = _engine_paths()
        if opts.wants_h264 and engines.find("ffprobe") is None:  # say so now, not after the download
            raise DownloadError(errors.ENGINE_MISSING, "engine not found: ffprobe", name="ffprobe")
        out_dir = Path(opts.output_dir)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DownloadError(errors.OUTPUT_DIR, str(exc), path=str(out_dir)) from exc

        if not (opts.pick or opts.ticket) and pagepick.may_be_page(url, platforms.detect(url) is not None):
            runs = self._analyze(opts)
            if self._cancel.is_set():
                self._finish_cancelled()
                return
        else:
            runs = [opts]
        self._runs, self._names_have_id = len(runs), all(o.names_have_id for o in runs)

        rc = 0
        cookies = private_cookies_copy(opts.cookies_file)
        try:
            for self._run_no, one in enumerate(runs):
                run_opts = replace(one, output_dir=out_dir.absolute(), cookies_file=str(cookies or ""))
                guarded = one.ticket not in ("", pagepick.PLAIN) or bool(one.pick)
                self._run_code, self._mark = new_run_code() if guarded else "", new_run_code()
                try:
                    args = build_ytdlp_args(run_opts, ytdlp=ytdlp, ffmpeg_dir=ffdir, deno=deno, plugin_dir=ytdlp_plugin_dir(),
                                            run_code=self._run_code, mark=self._mark)
                    source = pagepick.source(one.url, one.pick, one.pick_url, one.ticket)
                except ValueError as exc:
                    raise DownloadError(errors.PICK_GONE, str(exc)) from exc
                self._playlist |= source is not None and source.count > 1  # one video that fails is not the end of all
                self._count, self._item_no = _ItemCount(), None
                rc = self._run_ytdlp(args) or rc
                if self._cancel.is_set():
                    self._finish_cancelled()
                    return
                self._end_of_run(source.count if source else 0)
        finally:
            _drop_file(cookies)

        raw = self.tail_text()  # yt-dlp's own output: converting adds ffmpeg lines to the log
        if self._blocked and not (self.output_paths and self._playlist):
            self._finish_failed(errors.SCAN_UNSAFE, raw)
            return
        h264_error = self._convert_to_h264() if opts.wants_h264 else None
        if self._cancel.is_set():
            self._finish_cancelled()
            return
        if self.output_paths and (rc == 0 or self._playlist):
            self.output_path = Path(self.output_paths[-1])
            if h264_error is not None:
                self.conversion_failed = True
                self._finish_failed(h264_error.key, h264_error.raw_log, **h264_error.params)
                return
            self.progress.emit(100.0, "", "")
            self._set_final_status()
            self._finish_done(self.output_paths[-1])
            return
        if rc == 0 and self._outside:  # there is a file, only not where it was expected: report the folder
            self._set_final_status()
            self._finish_done(str(out_dir))
            return
        if rc == 0:  # an empty list
            self._finish_failed(errors.NO_VIDEO, raw)
            return
        # "sign in required" names the platform of the link (error.login_required_platform)
        key, params = errors.classify_ytdlp_failure(raw, url)
        if key == errors.ENGINE_MISSING:
            params = {"name": "ffmpeg"}
        self._finish_failed(key, raw, **params)

    def _analyze(self, opts: DownloadOptions) -> list[DownloadOptions]:
        """What to download, with the videos or the ticket that :func:`probe` finds for the link."""
        self._set_status("download.status.preparing")
        info = probe(opts.url, opts.playlist, opts.cookies_file, ANALYZE_TIMEOUT, status_cb=self._set_status,
                     cancel=self._cancel, flat=True)
        self._set_status(STATUS_DOWNLOADING)
        if not info.picks:
            if error := pagepick.blind_ticket(opts.url, info.ticket, info.scan_cut, opts.playlist):
                raise DownloadError(error, self.tail_text())
            self._not_scanned = bool(info.notice)
            return [replace(opts, ticket=info.ticket)]
        for p in info.picks:
            if why := pagepick.lock(p) or ("may be an ad" if p.suspected else ""):
                self._emit_log(f"left out: {p.title} ({p.host}): {why}")
        wanted = [p for p in info.picks if not p.suspected]
        free = [p for p in wanted if not pagepick.lock(p)]
        if not (opts.playlist and free):
            pick, error = pagepick.choose(info.picks)
            if pick is None:
                raise DownloadError(error, self.tail_text())
            free = [pick]
        else:  # locked videos, and those of the first pass that are not in the list
            self._total += sum(p.count for p in wanted) - sum(p.count for p in free) + max(0, info.entries - len(info.picks))
        return [replace(opts, pick=p.key, pick_url=p.own_url) for p in free]

    def _end_of_item(self) -> None:
        """Before the next item, and at the end of a run. A blocked item leaves nothing that looks like a video."""
        blocked, file = self._item_blocked, self._item_file
        self._item_blocked, self._item_file = False, ""
        if not blocked:
            return
        self._cleanup_after_cancel()
        self._seen_paths = []
        if not file:
            return
        self._count.done -= 1
        if [_path_key(p) for p in self.output_paths].count(_path_key(file)) > 1:  # an earlier item has given it
            return
        if self._remove_own(Path(file)):
            self.output_paths.remove(file)

    def _own(self, path: Path) -> bool:
        """This job made the file *path* and no other job says so too. Only such a file is deleted, or replaced by its
        H.264 copy."""
        return _path_key(path) in self._written and not _claims.another(path, self._number)

    def _remove_own(self, path: Path) -> bool:
        return self._own(path) and _remove_with_retry(path)

    def _end_of_run(self, asked: int) -> None:
        """*asked*: how many videos yt-dlp was told to take, 0 = unknown."""
        self._end_of_item()
        count = self._count
        self._total += max(1, count.total, 0 if count.nested else asked)
        self._done += count.done

    def _convert_to_h264(self) -> MatError | None:
        """Make every file of this job MP4 / H.264 / AAC-LC and update ``output_paths``.

        One file that cannot be converted does not stop the others. Returns the first error (its
        ``name`` gets " (+N)" when N more files failed) or ``None``; raises ``error.cancelled``.
        """
        from mat.core import h264  # imports converter, which imports this module

        files = {_path_key(p): p for p in self.output_paths}  # a playlist can list a video twice
        results: dict[str, str] = {}
        failures: list[MatError] = []
        start, width = self._download_share * 100.0, (1.0 - self._download_share) * 100.0 / max(1, len(files))
        for i, (key, path) in enumerate(files.items()):

            def on_progress(pct: float, speed: str, eta: str, base: float = start + width * i) -> None:
                self._set_status(STATUS_CONVERTING_H264)
                # the ETA is for this file only: hide it when others follow
                self.progress.emit(base + width * pct / 100.0, speed, eta if len(files) == 1 else "")

            try:
                done = h264.make_shareable(
                    self, Path(path), created_by_job=self._own(Path(path)), on_progress=on_progress,
                    cover=self._covers.get(key), subtitles=self._subs.get(key, ()),
                    reuse_earlier=self._names_have_id,
                )
                results[key] = path if done == Path(path) else str(done)
            except MatError as exc:
                if self._cancel.is_set():
                    raise
                log.warning("h264: %s kept as downloaded: %s", path, exc.key)
                failures.append(exc)
        self.output_paths = [results.get(_path_key(p), p) for p in self.output_paths]
        if not failures:
            return None
        first = failures[0]
        if len(failures) > 1 and first.key == errors.H264_FAILED:  # elsewhere "name" is not a file
            first.params["name"] = f"{first.params['name']} (+{len(failures) - 1})"
        return first

    def _set_final_status(self) -> None:
        """Partial when fewer videos came than there should be, whatever the reason; "not scanned" when the page could not
        be scanned and nobody was told before. See the class for ``error_params``."""
        self.skipped_count = max(len(self._failed_items), self._total - self._done)
        if self.skipped_count:
            self.error_params = {"done": self._done, "total": self._done + self.skipped_count, "count": self.skipped_count}
            self._set_status(STATUS_PARTIAL_NOT_SCANNED if self._not_scanned else STATUS_PARTIAL)
        else:
            self._set_status(STATUS_DONE_NOT_SCANNED if self._not_scanned else "download.status.done")

    def _note_item_error(self, line: str) -> None:
        if not self._playlist or not line.startswith("ERROR:"):
            return
        # one failed item may print several ERROR lines: count items, not lines
        lone = self._item_no is None and self._runs == 1
        self._failed_items.add(("line", len(self._failed_items)) if lone else (self._run_no, self._item_no))

    def _run_ytdlp(self, args: list[str]) -> int:
        if self._status != STATUS_DOWNLOADING:  # else: analyzed by this job
            self._set_status("download.status.preparing")
        self._started_at = self._started_at or time.time()  # of the first run
        tracker, own_lines = _ProgressTracker(), _OwnLines(self._mark)
        proc = self._start_process(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, ca_bundle=True,
                                   memory=DOWNLOAD_MEMORY)
        hurry = threading.Timer(END_AFTER_ERROR, proc.kill)  # the plugin has failed: yt-dlp must not hang on
        hurry.daemon = True
        last_emit = 0.0
        try:
            assert proc.proc.stdout is not None
            for raw in iter(proc.proc.stdout.readline, b""):
                line = _hide(_decode(raw).rstrip("\r\n"), self._run_code)
                if not line:
                    continue
                if line.startswith("MAT|"):
                    p = parse_progress_line(line)
                    if p is None:
                        continue
                    self._set_status("download.status.downloading")
                    if tracker.skipping:  # subtitle / thumbnail download: keep the bar where it is
                        continue
                    if not p.valid:  # manifest line / implausible byte estimate: no %, speed or ETA
                        continue
                    overall = tracker.overall(p.pct)
                    now = time.monotonic()
                    if p.status == "finished" or now - last_emit >= self.PROGRESS_INTERVAL:
                        last_emit = now
                        overall = (self._run_no * 100.0 + overall) / self._runs
                        self.progress.emit(overall * self._download_share, format_speed(p.speed), format_eta(p.eta))
                    continue
                own = own_lines.read(line)
                if line.startswith(END_MARKER):
                    continue
                self._emit_log(own or line)
                if own:
                    self._handle_line(own, tracker)
                if self._run_code and line.startswith(_PLUGIN_FAILED) and not hurry.ident:
                    hurry.start()
            rc = proc.wait()
        finally:
            hurry.cancel()
            self._end_process()
        return rc

    def _for_log(self, line: str) -> str:
        return _hide(_hide(line, self._run_code), self._mark)

    def _is_ours(self, path: str | Path) -> bool:
        """False for a file this job cannot have written, because it is not in the download folder.

        yt-dlp prints titles as they are. A line break in one can imitate any line, for example "this file is
        finished", and the files named there are converted, replaced or deleted."""
        folder = Path(self.options.output_dir)
        # a file name template may start with a folder of its own, also outside ("D:\\Music\\%(title)s", "~/Music/...")
        own = os.path.expandvars(os.path.expanduser(os.path.dirname(self.options.filename_template.split("%(")[0])))
        stream = ":" in _path_key(path)[2:]  # "a.mp4::$DATA" is a.mp4, and yt-dlp never writes such a name
        if os.path.isabs(path) and not stream and any(_is_below(path, f) for f in (folder, folder / own)):
            return True
        log.warning("download %s: a path outside the download folder was ignored", self.job_id)
        return False

    def _was_there(self, path: Path) -> bool | None:
        """A file that is older than this job, or of another job: whatever a line says, this job did not make it, so it is
        never converted in place, replaced or deleted. ``None``: there is no such file yet.

        Asks about this one name only (the folder may hold thousands, on another machine). In doubt, for example when a
        resumed file is finished before its line is read, the answer is yes: the old file stays, the result gets a name of
        its own."""
        if _path_key(path) in self._written:
            return False
        try:
            made = path.stat()
        except OSError:
            return None
        return (getattr(made, "st_birthtime", made.st_ctime) < self._started_at - 0.1
                or _claims.another(path, self._number))

    def _handle_line(self, line: str, tracker: _ProgressTracker) -> None:
        if line.startswith(FILE_MARKER):
            path = line[len(FILE_MARKER):].strip()
            if path and path != "NA":
                if not self._is_ours(path):
                    self._outside = True
                    self._count.file()
                    return
                video = (self.video_id, self.title, self._length)
                owner = self._owners.setdefault(_path_key(path), video)
                if owner[1:] != video[1:] or owner[0] != video[0] and not self._length:
                    # yt-dlp has kept the first one and says "already downloaded". The id alone does not tell: every episode
                    # of a feed may be called audio.mp3
                    self._emit_log(f"not saved: another video has the name {Path(path).name}")
                elif self._count.file():
                    self._item_file = path
                self.output_paths.append(path)
                if self._item_thumb is not None:
                    self._covers[_path_key(path)] = self._item_thumb
                if self._item_subs:
                    stem = os.path.splitext(path)[0]
                    subs = [Path(f"{stem}.{s}") for s in dict.fromkeys(self._item_subs)]
                    self._subs[_path_key(path)] = [s for s in subs if self._is_ours(s)]
            self._item_thumb = None
            self._item_subs = []
            self._seen_paths = []  # this item is complete: its files are never cleaned up
            return
        if line.startswith(INFO_MARKER):
            self.video_id, title, self._length = read_info(line[len(INFO_MARKER):])
            self.title = title or self.title
            return
        if self._run_code and "MATPICK blocked" in line:  # maybe the only trace when it was a part of a video
            self._blocked = self._item_blocked = True
        if _RE_LIST.match(line):
            self._count.list_starts()
        tracker.on_line(line)
        m = _RE_ITEM.match(line)
        if m:
            self._end_of_item()
            self._item_no = int(m.group(1))
            self._count.item(self._item_no, int(m.group(2)))
            self._item_thumb = None
            self._item_subs = []
        self._note_item_error(line)
        present = _RE_SUBS_PRESENT.match(line)
        if present:
            self._item_subs.append(present.group(1))
        for rx in _NAMES_FILE:
            m = rx.match(line)
            if m:
                announced = m.group(1).strip().strip('"')
                target = Path(self.options.output_dir).absolute() / announced
                if not self._is_ours(target):
                    break
                there = self._was_there(target)
                if there:
                    log.warning("download %s: %s was there before, it stays as it is", self.job_id, target.name)
                    if rx is _RE_SUBS:  # still useful: subtitles are only read
                        self._item_subs.append(_subtitle_tail(announced))
                    break
                self._seen_paths.append(announced)
                self._written.add(_path_key(target))
                _claims.add(_path_key(target), self._number, there is not None)
                if rx is _RE_THUMB and self.options.wants_h264:
                    self._item_thumb = Path(self.options.output_dir) / announced
                    self._thumbs.append(self._item_thumb)
                elif rx is _RE_SUBS:
                    self._item_subs.append(_subtitle_tail(announced))
                break
        status = status_for_line(line)
        if status and status != "download.status.downloading":
            self._set_status(status)

    def _cleanup_after_cancel(self) -> None:
        """Delete only files this job was writing for the item in progress.

        Targets are the exact paths yt-dlp announced in *this* job's log since the last finished
        item (Destination / Merger / thumbnail / subtitles) plus their temp variants
        (``.part``, ``.part-FragN[.part]``, ``.ytdl``, ``<stem>.temp.<ext>``). Files reported via
        ``MATFILE|`` (finished items), files that existed before the job started and files of other jobs are never touched.
        """
        protected = {_path_key(p) for p in self.output_paths}
        cutoff = self._started_at - 2.0
        removed: list[str] = []
        for raw in dict.fromkeys(self._seen_paths):
            target = Path(raw)
            if not target.is_absolute():
                target = Path(self.options.output_dir) / target
            folder = target.parent
            try:
                entries = [f for f in folder.iterdir() if f.is_file()]
            except OSError:
                continue
            for f in entries:
                kind = junk_kind(f.name, target.name)
                if kind is None:
                    continue
                if _path_key(f) in protected or _claims.another(f, self._number):
                    continue
                try:
                    if f.stat().st_mtime < cutoff:
                        continue  # existed before this job, which has not written to it
                except OSError:
                    continue
                if _remove_with_retry(f):
                    removed.append(f.name)
        if removed:
            log.info("download %s stopped, removed: %s", self.job_id, removed)
            self._emit_log("cleanup: removed " + ", ".join(removed))


_PART_TAIL_RE = re.compile(r"^(-Frag\d+)?(\.part)?$", re.IGNORECASE)


def junk_kind(name: str, target: str) -> str | None:
    """Pure. How file *name* relates to a file *target* that yt-dlp was writing.

    ``"exact"`` (same name), ``"temp"`` (``.part``/``.part-FragN``/``.ytdl``/``.temp.<ext>``
    variant of that exact name) or ``None`` (unrelated - never deleted).
    """
    n, t = name.lower(), target.lower()
    if n == t:
        return "exact"
    if n == t + ".ytdl" or n == t + ".part.tmp":
        return "temp"
    if n.startswith(t + ".part") and _PART_TAIL_RE.match(n[len(t) + 5:]):
        return "temp"
    stem, dot, ext = t.rpartition(".")
    if dot and n == f"{stem}.temp.{ext}":
        return "temp"
    return None


class DownloadQueue(JobQueueBase):
    """Download queue (``max_parallel`` from ``settings.max_parallel_downloads``).

    Downloads of the same link into the same folder (a double click, several videos of one page) run one after the
    other: two yt-dlp processes would write the same ``.part`` file, and both could fail or mix their data.
    """

    def _exclusive_key(self, options: DownloadOptions) -> tuple[str, _Folder]:
        # Only what cannot be a different page: no guessing about query parameters or short links. Without the chosen
        # video: a job that has none yet may choose the same one.
        return clean_link(options.url).partition("#")[0], _Folder(options.output_dir)

    def _create_job(self, job_id: str, options: DownloadOptions, **kw: Any) -> DownloadJob:
        return DownloadJob(job_id, options)

    def add(self, options: DownloadOptions) -> str:  # type: ignore[override]
        return super().add(options)

    def job(self, job_id: str) -> DownloadJob | None:  # type: ignore[override]
        return self._jobs.get(job_id)  # type: ignore[return-value]


__all__ = [
    "AUDIO_FORMATS",
    "CONTAINERS",
    "PROGRESS_TEMPLATE",
    "QUALITIES",
    "DownloadError",
    "DownloadJob",
    "DownloadOptions",
    "DownloadQueue",
    "FormatInfo",
    "JobBase",
    "JobQueueBase",
    "MediaInfo",
    "ProbeWorker",
    "ProcessTree",
    "Progress",
    "build_probe_args",
    "build_scan_args",
    "build_ytdlp_args",
    "classify_error",
    "file_base",
    "format_eta",
    "format_selector",
    "h264_template",
    "format_speed",
    "kill_process_tree",
    "parse_media_info",
    "parse_progress_line",
    "probe",
    "run_engine",
    "status_for_line",
    "short_side",
    "ytdlp_plugin_dir",
]

