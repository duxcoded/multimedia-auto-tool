"""Videos of a web page that yt-dlp has no extractor of its own for: what to scan, what was found, what to download.

Such a link is read twice. The first pass is the plain ``yt-dlp -J``. When :func:`needs_scan` says so, a second one runs
the bundled plugin (``resources/ytdlp_plugins/mat/.../mat_page.py``), which lists every video of the page and its frames.
:func:`after_the_scan` puts both together: a list of :class:`PickInfo`, or a *ticket* that says how to download the link,
or an error.

Everything here is pure: no Qt, no network, no files. Whatever comes from the page is checked again (:func:`read_scan`,
:func:`own_link`), even what the plugin has checked already.

Links for the plugin are stored without the code of a run, ``matpick:<what>:...``; :func:`with_run` adds it when the
command is built. Tickets are opaque to the rest of the app:

* ``""``: nothing is known yet, or the videos are in ``picks``;
* ``plain``: download the link itself, as for any known site;
* ``matpick:gen:<mark>:<page>``: the generic extractor inside the guard of the plugin. *mark* is what the first pass saw,
  of a longer list the first :data:`MAX_MARKED`. ``matpick:gen:<numbers>:<mark>:<page>``: these videos of the list only,
  such as ``2`` or ``1-3,7``. This one is also the ``own_url`` of videos that only the first pass saw;
* ``matpick:own:<key>:<link>``: one video of a dedicated extractor;
* ``matpick:ownlist:<n>:<key>:<link>``: the first *n* videos of a list of a dedicated extractor.
"""

from __future__ import annotations

import base64
import binascii
import functools
import hashlib
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Container, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from mat.core import errors
from mat.core.adhosts import is_ad_host

MAX_LISTED = 30  # videos shown for one page
MAX_SELECTED = 20  # videos of the list on screen that can be chosen at once
MAX_MARKED = 20  # videos of a list that the plugin compares before the download
KINDS = frozenset({"hls", "dash", "mp4", "webm", "embed"})
KEY_RE = re.compile(r"v1-[0-9a-f]{12}-[0-9a-f]{12}-[xn]-(?:0|[0-9a-f]{12})-[0-9]{0,12}")
LONG = 90.0  # seconds: an ad is hardly longer
LONG_ALONE = 180.0  # the same for the only video of a page when it comes from elsewhere: the film may be there in a way that nobody sees
RATIO = 5.0  # a short video next to one this many times as long may be an ad
MAX_TITLE, MAX_FILE_NAME, MAX_HOST, MAX_LINK, MAX_MEDIA_LINK = 300, 80, 253, 2048, 8000
MAX_DURATION, MAX_SIDE, MAX_SIZE = 172_800.0, 16_384, 1 << 50
MAX_IMAGES, MAX_IMAGE, MAX_IMAGES_TOTAL = 8, 512 * 1024, 3 * 1024 * 1024

PLAIN = "plain"
NOT_SCANNED = "download.notice_not_scanned"
SCHEME = "matpick:"

_GENERIC_KEYS = frozenset({"Generic", "HTML5MediaEmbed"})
_MEDIA_FILE_RE = re.compile(r"\.(?:m3u8|mpd|mp4|m4v|webm|mkv|mov|ts|flv|avi|m4a|mp3|aac|flac|wav|ogg|opus)$", re.IGNORECASE)
_MEDIA_NAME_RE = re.compile(r"\.(?:m3u8|mpd|mp4|m4v|mov|webm)/?$", re.IGNORECASE)
_SOUND_FILE_RE = re.compile(r"\.(?:mp3|m4a|m4b|aac|flac|wav|ogg|oga|opus|wma)$", re.IGNORECASE)
_KNOWN_RE = re.compile(r"[A-Za-z0-9]{1,60}:[A-Za-z0-9_-]{1,100}")
_MARK = r"[0-9a-f]{12}-[0-9]{1,2}-[0-9]{0,12}"
_RANGE = r"[1-9][0-9]{0,4}(?:-[1-9][0-9]{0,4})?"
_GEN_RE = re.compile(rf"matpick:gen:(?:({_RANGE}(?:,{_RANGE}){{0,200}}):)?({_MARK}):((?i:https?)://\S+)")
_OWN_RE = re.compile(rf"matpick:own:({KEY_RE.pattern}):(\S+)")
_OWNLIST_RE = re.compile(rf"matpick:ownlist:([1-9][0-9]{{0,4}}):({KEY_RE.pattern}):(\S+)")
_RUN_RE = re.compile(r"[0-9a-f]{32}")
_TOKEN_NAMES = frozenset({
    "token", "sig", "signature", "sign", "expires", "expire", "exp", "hash", "hmac", "md5", "policy", "key-pair-id",
    "hdnts", "hdnea", "auth", "auth_key", "verify", "nonce", "session"})
# Numbers in these are no tokens, however long.
_ID_NAMES = frozenset({  # the plugin has the same
    "id", "v", "vid", "video", "videoid", "movie", "movieid", "film", "filmid", "ep", "episode", "episodeid", "clip", "clipid", "media",
    "mediaid", "file", "fileid", "f", "item", "itemid", "asset", "assetid", "post", "postid", "p", "uuid", "guid", "slug", "src",
    "url", "name", "title", "path"})
_CHANGING_NAMES = frozenset({"t", "ts", "_", "s", "r", "rnd", "rand", "random", "cb", "cache", "nocache"})  # the same
_SHORT_RE = re.compile(r"[0-9]{0,4}|[A-Za-z]{0,4}")
_SWITCH_RE = re.compile(r"(?<=[a-z])(?=[A-Z0-9])|(?<=[A-Z])(?=[a-z0-9])|(?<=[0-9])(?=[A-Za-z])")
_HOST_RE = re.compile(r"[A-Za-z0-9._:\[\]-]{1,253}")
_SITE_BLOCKS_RE = re.compile(r"http error (?:403|429|5\d\d)\b", re.IGNORECASE)


@dataclass(frozen=True)
class PickInfo:
    """One video found on a page. ``key`` finds it again at the download."""

    key: str
    kind: str  # KINDS
    title: str
    host: str
    file: str
    duration: float | None
    width: int | None
    height: int | None
    size: int | None
    live: bool
    drm: bool
    twin: bool  # cannot be told from another one
    suspected: bool  # may be an ad
    image: bytes | None
    own_url: str = ""  # how to download what the first pass alone saw: a link for a dedicated extractor, or a ticket
    many: bool = False  # a whole list of videos: shown, never downloaded
    count: int = 1  # videos that it stands for and that are downloaded together
    first_pass: str = ""  # only the generic extractor saw it. "all": the scan saw nothing that it saw, "rest": some of it


# =============================================================================
# Values that come from a page
# =============================================================================


def clean(text: Any, limit: int = MAX_TITLE) -> str:
    """One line of plain text: no control characters, none that turn the direction of the text."""
    if not isinstance(text, str):
        return ""
    text = "".join(" " if ch.isspace() else ch for ch in text[: limit * 8])
    return " ".join("".join(ch for ch in text if unicodedata.category(ch)[0] != "C").split())[:limit]


def _number(value: Any, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value) if low <= value <= high else None


def _whole(value: Any, high: int) -> int | None:
    n = _number(value, 1, high)
    return None if n is None else int(n)


def _duration(value: Any) -> float | None:
    return _number(value, 0.001, MAX_DURATION)


def _host_name(host: Any) -> str:
    return host if isinstance(host, str) and _HOST_RE.fullmatch(host) else ""


def _host_of(link: str) -> str:
    try:
        return (urlsplit(link).hostname or "").lower()
    except ValueError:
        return ""


def site(link: str) -> str:
    """The last two names of a host, three for names such as ``co.uk``: enough to see that a page embeds another site."""
    host = _host_of(link)
    parts = host.split(".")
    if re.fullmatch(r"[0-9.]+|.*:.*", host) or len(parts) < 3:
        return host
    return ".".join(parts[-3 if len(parts[-1]) == 2 and len(parts[-2]) <= 3 else -2:])


def own_link(link: Any) -> bool:
    """*link* may be given to a dedicated extractor. It is data of the page, not something the user typed."""
    if not isinstance(link, str) or len(link) > MAX_LINK or "__youtubedl_smuggle" in link:
        return False
    if any(ch.isspace() or unicodedata.category(ch)[0] == "C" for ch in link):
        return False
    try:
        parts = urlsplit(link)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc and parts.port != 0
    except ValueError:
        return False


def _digest(*parts: str) -> str:  # the plugin computes the same
    return hashlib.sha256("\n".join(parts).encode("utf-8", "replace")).hexdigest()[:12]


def _tokenish(text: str) -> bool:  # the plugin has the same
    """Looks like a time stamp or a signature: may be another one at the next visit."""
    text = _MEDIA_NAME_RE.sub("", text)
    if re.fullmatch(r"[0-9]{9,}", text):
        return True
    if len(text) < 16 or not re.fullmatch(r"[\w=~+%.,*-]+", text):
        return False
    return "=" in text or len(re.findall(r"(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])", text)) >= 3


def _mixed(part: str) -> bool:  # the plugin has the same
    """May be a signature too: one in base64 may have few digits."""
    return len(part) >= 16 and bool(re.fullmatch(r"[\w=~+%.,*-]+", part)) and len(_SWITCH_RE.findall(part)) >= 6


def _names_it(name: str) -> bool:  # the plugin has the same
    return re.sub(r"[_-]", "", name.lower()) in _ID_NAMES


def _steady(name: str, value: str) -> bool:  # the plugin has the same
    """A number of an episode, a quality: not a token, whatever the name."""
    if name.lower() in _CHANGING_NAMES:
        return bool(re.fullmatch(r"[0-9]{0,3}", value))
    return bool(_SHORT_RE.fullmatch(value) or _names_it(name) and re.fullmatch(r"[0-9]{1,8}", value))


@functools.lru_cache(maxsize=256)  # it is asked for each pair of videos, as :func:`_spot`
def identity(link: str) -> tuple[str, str]:  # the plugin has the same
    """The two digests in the key of a video. The first is without tokens in the query, but with all that names a video. The first half of the second is also
    without those in the path and without the numbers in the name of the host, its other half without all that may be a token:
    for that one the plugin compares the content too, so in here only whole digests are compared. Empty for a damaged link."""
    try:
        p = urlsplit(link)
        port = "" if p.port in (None, {"http": 80, "https": 443}.get(p.scheme)) else f":{p.port}"
        host = (p.hostname or "").lower()
        pairs = [(k, v) for k, v in sorted(parse_qsl(p.query, keep_blank_values=True))
                 if k.lower() not in _TOKEN_NAMES and not k.lower().startswith("x-amz")]
    except ValueError:
        return "", ""
    query = "&".join(f"{k}={v}" for k, v in pairs if _names_it(k) or not _tokenish(v))
    path, hosts = unquote(p.path), re.sub(r"[0-9]+", "#", host) + port
    parts = ["*" if _tokenish(part) else part for part in path.split("/")]
    loose, looser = "/".join(parts), "/".join("*" if _mixed(part) else part for part in parts)
    names = "&".join(sorted(f"{k}={v if _steady(k, v) else '*'}" for k, v in pairs))
    return _digest(host + port, path, query), _digest(hosts, loose, query)[:6] + _digest(hosts, looser, names)[:6]


def own_key(extractor: str, link: str) -> str:
    """Key of a video that only a dedicated extractor can read."""
    d = _digest("embed", extractor, link)
    return f"v1-{d}-{d}-x-0-"


# =============================================================================
# Before the scan
# =============================================================================


def may_be_page(link: str, platform: bool) -> bool:
    """False for links that are never scanned, whatever the first pass says. *platform*: a site the app knows."""
    try:
        parts = urlsplit(link)
    except ValueError:
        return False
    return not platform and parts.scheme.lower() in ("http", "https") and not _MEDIA_FILE_RE.search(parts.path)


def _is_generic(data: dict) -> bool:
    return data.get("extractor_key") in _GENERIC_KEYS


def _is_list(data: dict) -> bool:
    return data.get("_type") in ("playlist", "multi_video")


def _items(data: dict) -> list[dict]:
    """The videos of a result of yt-dlp."""
    return [e if isinstance(e, dict) else {} for e in data.get("entries") or []] if _is_list(data) else [data]


def _is_live(data: dict) -> bool:
    return bool(data.get("is_live")) or data.get("live_status") in ("is_live", "is_upcoming")


def _is_playlist_file(data: dict) -> bool:
    """The link has no telling name, but it is itself an HLS or DASH playlist."""
    formats = data.get("formats")
    link = data.get("webpage_url")
    return bool(link and isinstance(formats, list) and formats) and all(
        isinstance(f, dict) and (f.get("manifest_url") or f.get("url")) == link for f in formats)


def needs_scan(link: str, data: dict | None, error: str = "", platform: bool = False) -> tuple[bool, str]:
    """After the first pass: ``(scan the page?, "<extractor>:<id>" of a video that need not be asked for again)``.

    *data*: its result, ``None`` when it failed with *error*."""
    if not may_be_page(link, platform):
        return False, ""
    if data is None:
        lines = "\n".join(ln for ln in error.splitlines() if ln.startswith("ERROR:"))
        generic = re.search(r"^ERROR: \[(?:generic|html5)\]", lines, re.IGNORECASE | re.MULTILINE)
        return bool(re.search(r"unsupported url", lines, re.IGNORECASE)
                    or generic and re.search(r"\bdrm\b", lines, re.IGNORECASE)), ""
    if data.get("direct"):
        return False, ""
    if _is_generic(data):
        return _is_list(data) or not _is_playlist_file(data), ""
    if site(link) == site(str(data.get("webpage_url") or link)):
        return False, ""
    # only a video of another site was found: it may be the trailer next to the film
    return True, "" if _is_list(data) else f"{data.get('extractor_key')}:{data.get('id')}"


# =============================================================================
# Commands
# =============================================================================


@dataclass(frozen=True)
class Source:
    """What yt-dlp is told to open. ``link`` has no run code yet."""

    link: str
    count: int  # videos to take from there
    want: str = ""
    numbers: str = ""  # which ones, "" = the first ones

    @property
    def items(self) -> str:  # --playlist-items
        return self.numbers or ("1" if self.count == 1 else f"1:{self.count}")


def with_run(link: str, run: str) -> str:
    """``matpick:get:...`` -> ``matpick:<run>:get:...``; right before the start of the process, never stored."""
    if not _RUN_RE.fullmatch(run) or not link.startswith(SCHEME):
        raise ValueError("not a link of the page plugin, or no run code")
    return f"{SCHEME}{run}:{link[len(SCHEME):]}"


def extractor_args(run: str, *, known: str = "", want: str = "") -> list[str]:
    """``--extractor-args`` of the plugin. An odd *known* (it comes from the page) is left out: that only costs a request."""
    if not _RUN_RE.fullmatch(run) or want and not re.fullmatch(_MARK, want):
        raise ValueError("no run code, or a damaged mark")
    text = f"matpage:run={run}"
    if _KNOWN_RE.fullmatch(known):
        text += f";known={known}"
    return ["--extractor-args", text + (f";want={want}" if want else "")]


def _gen(ticket: str, page: str) -> Source:
    m = _GEN_RE.fullmatch(ticket)
    if m is None:
        raise ValueError("damaged ticket")
    numbers, mark = m.group(1) or "", m.group(2)
    marked = int(mark.split("-")[1])
    ranges = [[int(n) for n in part.split("-")] for part in numbers.split(",")] if numbers else [[1, marked]]
    ends = [n for r in ranges for n in (r[0], r[-1] + 1)]
    if m.group(3) != page or not 1 <= marked <= MAX_MARKED or ends != sorted(ends) or any(r[0] > r[-1] for r in ranges) \
            or ends[-1] - 1 > marked < MAX_MARKED:
        raise ValueError("the ticket of another link")
    return Source(f"{SCHEME}gen:{page}", sum(r[-1] - r[0] + 1 for r in ranges), mark, numbers)


def _gen_ticket(mark: str, page: str, numbers: Sequence[int] = ()) -> str:
    """*numbers*: of the videos in the list, ascending; none = all that *mark* covers."""
    ranges: list[list[int]] = []
    for n in numbers:
        if ranges and n == ranges[-1][1] + 1:
            ranges[-1][1] = n
        else:
            ranges.append([n, n])
    text = ",".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges)
    return f"{SCHEME}gen:{text and text + ':'}{mark}:{page}"


def source(url: str, pick: str = "", pick_url: str = "", ticket: str = "") -> Source | None:
    """What to open for a download of *url*, ``None`` for the link itself. ``ValueError`` for anything damaged: a chosen
    video is never replaced by whatever the link gives."""
    page = url.strip()
    if pick and ticket:
        raise ValueError("a chosen video and a ticket")
    if pick and KEY_RE.fullmatch(pick) and str(pick_url).startswith(f"{SCHEME}gen:"):
        return _gen(pick_url, page)
    if pick:
        if not KEY_RE.fullmatch(pick) or pick_url and not own_link(pick_url):
            raise ValueError("damaged key or link")
        return Source(f"{SCHEME}own:{pick}:{pick_url}" if pick_url else f"{SCHEME}get:{pick}:{page}", 1)
    if ticket in ("", PLAIN):
        return None
    if ticket.startswith(f"{SCHEME}gen:"):
        return _gen(ticket, page)
    if (m := _OWN_RE.fullmatch(ticket)) and own_link(m.group(2)):
        return Source(ticket, 1)
    if (m := _OWNLIST_RE.fullmatch(ticket)) and own_link(m.group(3)):
        return Source(f"{SCHEME}own:{m.group(2)}:{m.group(3)}", int(m.group(1)))
    raise ValueError("damaged ticket")


# =============================================================================
# The result of the scan
# =============================================================================


@dataclass(frozen=True)
class Found:
    """A video with what only this module needs."""

    pick: PickInfo
    frame_host: str = ""
    extractor: str = ""
    known: bool = False
    framed: bool = False  # it is not on the page itself
    link: str = field(default="", repr=False)  # where its file is after all redirects; not for the screen


@dataclass(frozen=True)
class Scan:
    found: tuple[Found, ...] = ()
    complete: bool = False
    blocked: int = 0
    code: str = ""  # of an error of the plugin; "?" for any other failure
    text: str = field(default="", repr=False)  # what follows the code


def _pictures(data: Any) -> list[bytes | None]:
    out: list[bytes | None] = []
    total = 0
    for text in data[:MAX_IMAGES] if isinstance(data, list) else []:
        picture = None
        if isinstance(text, str) and len(text) <= MAX_IMAGE * 4 // 3 + 4:
            try:
                picture = base64.b64decode(text, validate=True)
            except (binascii.Error, ValueError):
                picture = None
        if picture is not None and (len(picture) > MAX_IMAGE or total + len(picture) > MAX_IMAGES_TOTAL):
            picture = None
        total += len(picture or b"")
        out.append(picture)
    return out


def _read_pick(raw: Any, pictures: Sequence[bytes | None]) -> Found | None:
    if not isinstance(raw, dict):
        return None
    key, kind, image = raw.get("key"), raw.get("kind"), raw.get("image")
    if not isinstance(key, str) or not KEY_RE.fullmatch(key) or not isinstance(kind, str) or kind not in KINDS:
        return None
    at = image if isinstance(image, int) and not isinstance(image, bool) and 0 <= image < len(pictures) else None
    pick = PickInfo(
        key=key, kind=kind, title=clean(raw.get("title")), host=_host_name(raw.get("host")),
        file=clean(raw.get("file"), MAX_FILE_NAME), duration=_duration(raw.get("duration")),
        width=_whole(raw.get("width"), MAX_SIDE), height=_whole(raw.get("height"), MAX_SIDE),
        size=_whole(raw.get("size"), MAX_SIZE), live=raw.get("live") is True, drm=raw.get("drm") is True,
        twin=raw.get("twin") is True, suspected=False, image=None if at is None else pictures[at],
        many=raw.get("many") is True)
    extractor, link = raw.get("ie"), raw.get("final_url")
    return Found(pick, _host_name(raw.get("frame_host")), extractor if isinstance(extractor, str) else "",
                 raw.get("known") is True, raw.get("framed") is True, link if isinstance(link, str) and len(link) <= MAX_MEDIA_LINK else "")


def read_scan(data: Any) -> Scan:
    """The JSON of the second pass. Whatever is not as it should be is left out."""
    if not isinstance(data, dict) or not isinstance(data.get("mat_scan"), dict):
        return Scan(code="?")
    stats, pictures = data["mat_scan"], _pictures(data.get("mat_images"))
    entries = data.get("entries")
    found = [f for e in (entries if isinstance(entries, list) else [])
             if isinstance(e, dict) and (f := _read_pick(e.get("mat_pick"), pictures))][:MAX_LISTED]
    keys = Counter(f.pick.key for f in found)
    found = [f if keys[f.pick.key] == 1 else replace(f, pick=replace(f.pick, twin=True)) for f in found]
    blocked = stats.get("blocked")
    # a number that cannot be read counts as "something was blocked"
    return Scan(tuple(found), stats.get("complete") is True,
                blocked if isinstance(blocked, int) and not isinstance(blocked, bool) and blocked >= 0 else 1)


def failed_scan(text: str) -> Scan:
    """The second pass ended with an error."""
    code, rest = errors.plugin_error(text)
    return Scan(code=code or "?", text=rest)


# =============================================================================
# Order and choice
# =============================================================================


def lock(pick: PickInfo) -> str:
    """Why a video is shown but cannot be downloaded: ``drm``, ``live``, ``many``, ``twin``, or ``""``."""
    return next((name for name in ("drm", "live", "many", "twin") if getattr(pick, name)), "")


def _longest(found: Iterable[Found]) -> float:
    return max((f.pick.duration or 0.0 for f in found), default=0.0)


def _suspected(f: Found, longest: float, alone: bool = False) -> bool:
    d = f.pick.duration
    hosts = {f.pick.host, _host_of(f.link)} - {""}  # where the link was written, and where it went (F61)
    elsewhere = f.framed or bool(f.frame_host) and any(site("//" + h) != site("//" + f.frame_host) for h in hosts)
    if alone and elsewhere and f.pick.kind != "embed" and not f.pick.live and (d or 0.0) < LONG_ALONE:
        return True
    return any(is_ad_host(h) for h in hosts) or is_ad_host(f.frame_host) or bool(d and d < LONG and longest >= RATIO * d)


def order(found: Iterable[Found]) -> tuple[PickInfo, ...]:
    """Best first: long or live, unknown length, short, suspected; protected ones last. The same length: the sharper one,
    then as on the page. Sets ``suspected``."""
    everything = list(found)
    longest = _longest(everything)

    def rank(p: PickInfo) -> tuple:
        d = p.duration or 0.0
        group = 3 if p.suspected else 0 if d >= LONG or p.live else 1 if not d else 2
        sides = [x for x in (p.width, p.height) if x]
        return p.drm, group, -round(d), -min(sides, default=0)

    return tuple(sorted((replace(f.pick, suspected=_suspected(f, longest, len(everything) == 1)) for f in everything), key=rank))


def preset(picks: Sequence[PickInfo]) -> PickInfo | None:
    """The first video that can be downloaded."""
    return next((p for p in picks if not lock(p)), None)


def needs_list(picks: Sequence[PickInfo]) -> bool:
    """False for a single video that can be downloaded and is not suspected: nothing to choose."""
    return bool(picks) and not (len(picks) == 1 and not picks[0].suspected and not lock(picks[0]))


def choose(picks: Sequence[PickInfo]) -> tuple[PickInfo | None, str]:
    """For a download nobody looked at: ``(video, "")`` or ``(None, error key)``."""
    if picks and all(p.drm for p in picks):
        return None, errors.DRM_PROTECTED
    if picks and all(p.live for p in picks):
        return None, errors.PICK_LIVE
    free = [p for p in picks if not p.suspected and not lock(p)]
    if not free:
        return None, errors.PICK_REQUIRED
    best = free[0]
    if not best.duration and any(not p.duration for p in free[1:]):
        return None, errors.PICK_REQUIRED  # two or more of unknown length, maybe because the scan was slow: which is the film? (K14)
    if odd := next((p for p in free if p.first_pass and not p.duration), None):
        # it may be the film, and nothing tells how long it is: next to a long video, or another one like it, ask
        others = [p.duration or LONG for p in free if p is not odd]
        sure = max(others, default=0.0) < LONG if odd.first_pass == "all" else not others or (best.duration or 0.0) >= LONG
        if not sure:
            return None, errors.PICK_REQUIRED
    return best, ""


def blind_ticket(page: str, ticket: str, cut: bool, playlist: bool) -> str:
    """For a download nobody looked at, by a ticket of the first pass alone because the scan did not end (``Outcome.cut``):
    the error key when that would take two videos or more, one of which may be an ad; else ``""``. Not when the whole list
    was asked for (K14)."""
    if playlist or not cut or not ticket.startswith(f"{SCHEME}gen:"):
        return ""
    try:
        src = source(page, ticket=ticket)
    except ValueError:
        return ""  # the download says so (error.pick_gone)
    return errors.PICK_REQUIRED if src is not None and src.count > 1 else ""


# =============================================================================
# Both passes together
# =============================================================================


@dataclass(frozen=True)
class Outcome:
    """``error``, or ``picks``, or ``ticket`` (then the first pass is what the user sees)."""

    error: str = ""
    picks: tuple[PickInfo, ...] = ()
    ticket: str = ""
    notice: str = ""
    items: int | None = None  # how many videos there are, when that is not what the first pass says
    cut: bool = False  # the ticket is there because the scan did not end: nothing says which video is the film (K14)


def _mark(data: dict) -> str:
    """What the generic extractor saw: the plugin compares it before the download. Empty when a video has no name at all.

    The items of a feed have no id, only a link. One that was opened has got an id from that, so its link is taken too:
    the plugin does not open them."""
    videos = _items(data)[:MAX_MARKED]
    length = None if _is_list(data) else _duration(data.get("duration"))

    def name(v: dict) -> str:
        link = v.get("original_url")
        opened = _is_list(data) and v.get("extractor_key") == "Generic" and link and link != data.get("original_url")
        return str((link if opened else v.get("id") or v.get("url")) or "")

    ids = [name(v) for v in videos]
    if not all(ids):
        return ""
    return f"{_digest('gen', *ids)}-{len(videos)}-{round(length * 1000) if length else ''}"


def _only_sound(data: dict) -> bool:
    """Every item is music or speech, as in the feed of a podcast: no video, so nothing that could be an ad instead."""

    def sound(v: dict) -> bool:
        formats = v.get("formats")
        if isinstance(formats, list) and formats:
            return all(isinstance(f, dict) and f.get("vcodec") == "none" for f in formats)
        try:
            return bool(_SOUND_FILE_RE.search(urlsplit(str(v.get("url") or "")).path))
        except ValueError:
            return False

    return bool(_items(data)) and all(map(sound, _items(data)))


def _formats(data: dict) -> list[dict]:
    formats = data.get("formats")
    return [f for f in formats if isinstance(f, dict)] if isinstance(formats, list) else []


def _links(v: dict, data: dict) -> list[str]:
    """Where the files of the video *v* of *data* are, the best one last."""
    pages = {data.get("webpage_url"), data.get("original_url")}
    links = [v.get(k) for k in ("original_url", "webpage_url")]
    links += [f.get(k) for f in _formats(v) for k in ("manifest_url", "url")] + [v.get("url")]
    return list(dict.fromkeys(x for x in links if isinstance(x, str) and x not in pages and "://" in x[:9]))


def _file_of(link: str) -> str:
    try:
        return clean(unquote(urlsplit(link).path.rstrip("/").rpartition("/")[2]), MAX_FILE_NAME)
    except ValueError:
        return ""


@functools.lru_cache(maxsize=256)
def _spot(link: str) -> tuple[str, str] | None:
    """Where the file is, without the query and without tokens in the path: the same for ``/play?id=1`` and ``?id=2``."""
    try:
        p = urlsplit(link)
        return p.netloc.lower(), "/".join("*" if _tokenish(part) else part for part in unquote(p.path).split("/"))
    except ValueError:
        return None


def _once(spots: Iterable[set]) -> set:
    """The spots that only one of the videos has."""
    count = Counter(s for of_one in spots for s in of_one if s)
    return {s for s, n in count.items() if n == 1}


def _seen(v: dict, links: Sequence[str], found: Sequence[Found], lone: Container = ()) -> bool:
    """The scan has the video *v* of the first pass too. In doubt it does not: better twice in the list than not at all.

    *lone*: the spots (:func:`_spot`) where the first pass and the scan have one video each. Such a pair is one video when
    both are equally long, whatever the query says; without the lengths it may be an ad and the film."""
    exact, loose = (set(x) for x in zip(*map(identity, links), strict=True)) if links else (set(), set())
    names = {(_host_of(x), _file_of(x)) for x in links}
    spots = {s for x in links if (s := _spot(x)) in lone}
    extractor, length = v.get("extractor_key") or v.get("ie_key"), _duration(v.get("duration"))
    sound = _only_sound(v)
    for f in found:
        p = f.pick
        if sound and f.link not in links and not ((p.host.lower(), p.file) in names and _MEDIA_FILE_RE.search(p.file)):
            continue  # the scan looks for films: a song is hardly the clip that has an address like it
        _v1, full, short = p.key.split("-")[:3]
        full_end, short_end = identity(f.link) if f.link else (full, short)
        if full in exact or full_end in exact:
            return True
        if (short in loose or short_end in loose) and (p.duration or LONG) >= LONG and any(_same_site(x, f) for x in links):
            return True  # another token in the path; not for an ad
        if length and p.duration and abs(length - p.duration) <= 2.0 and f.link and (at := _spot(f.link)) in spots and any(
                _spot(x) == at and _same_numbers(x, f.link) for x in links):
            return True
        if length and p.duration and abs(length - p.duration) <= 1.0 and (p.host.lower(), p.file) in names:
            return True
        if p.kind == "embed" and extractor not in (None, *_GENERIC_KEYS) and (
                extractor == f.extractor or any(site(x) == site("//" + p.host) for x in links)):
            return True
    return False


def _same_site(link: str, f: Found) -> bool:
    return site(link) in (site(f.link), site("//" + f.pick.host))


def _same_numbers(link: str, other: str, inside: bool = False) -> bool:
    """False when the name of the video, or a plain number, in the query of *link* is another one in *other*: that may be
    another video, not a token. ``v`` with a long number is the time of the file."""
    try:
        a, b = (dict(parse_qsl(urlsplit(x).query, keep_blank_values=True)) for x in (link, other))
    except ValueError:
        return False
    def same(x: str, y: str) -> bool:  # a link inside the link may have a token of its own
        return x == y or not inside and x.partition("?")[0] == y.partition("?")[0] and _same_numbers(x, y, inside=True)

    times = {k for k, v in a.items() if k.lower() == "v" and re.fullmatch(r"[0-9]{9,}", v)}
    return all(k in b and same(b[k], v) if _names_it(k) else k.lower() in _TOKEN_NAMES | _CHANGING_NAMES or k in b and (
        b[k] == v or not re.fullmatch(r"[0-9]+", b[k]))
        for k, v in a.items() if k not in times and (_names_it(k) or re.fullmatch(r"[0-9]{5,8}", v)))


def _pairs(data: dict, found: Sequence[Found], complete: bool) -> dict[int, Found]:
    """Which video of the scan each video of the first pass is (counted from 1), when only something that may be a token tells
    them apart. Under one address both passes must have the same number of videos, and each of them its own partner. When both
    lengths are known they are equal; a short one without that may be an ad, and the film is missing if the scan was cut."""
    videos = _items(data)
    links = [_links(v, data) for v in videos]
    before: dict[str, dict[tuple, list[int]]] = {}  # address: {its links: its numbers}, the same video may be there twice
    for i, some in enumerate(links):
        for d in {identity(x)[1][6:] for x in some}:
            before.setdefault(d, {}).setdefault(tuple(some), []).append(i)  # two languages have one picture
    now: dict[str, list[Found]] = {}
    for f in found:
        if f.pick.kind != "embed":
            for d in {f.pick.key.split("-")[2][6:], identity(f.link)[1][6:]}:
                now.setdefault(d, []).append(f)

    def fits(i: int, f: Found, d: str) -> bool:
        if _only_sound(videos[i]):
            return False
        a, b = _duration(videos[i].get("duration")), f.pick.duration
        if abs(a - b) > 2.0 if a and b else not complete and (b or LONG) < LONG:
            return False
        return any(identity(x)[1][6:] == d and _same_numbers(x, f.link) and _same_site(x, f) for x in links[i])

    out: dict[int, Found] = {}
    for d, files in before.items():
        there = now.get(d, []) if d else []
        if len(files) != len(there):
            continue
        may = {name: [n for n, f in enumerate(there) if fits(numbers[0], f, d)] for name, numbers in files.items()}
        owner: dict[int, tuple] = {}

        def place(name: tuple, tried: set[int]) -> bool:
            for n in may[name]:  # noqa: B023 - used in this round only
                if n not in tried:
                    tried.add(n)
                    if n not in owner or place(owner[n], tried):  # noqa: B023
                        owner[n] = name  # noqa: B023
                        return True
            return False

        if all(place(name, set()) for name in files):
            out.update({i + 1: there[n] for n, name in owner.items() for i in files[name]})
    return out


def _kind(v: dict, link: str) -> str:
    text = " ".join(str(v.get(k) or "") for k in ("protocol", "ext")) + " " + _file_of(link).lower()
    return next((kind for sign, kind in (("m3u8", "hls"), ("dash", "dash"), (".mpd", "dash"), ("webm", "webm")) if sign in text),
                "mp4")


def _first_pass_only(data: dict, mark: str, page: str, found: Sequence[Found], pairs: dict[int, Found]) -> list[Found]:
    """What the generic extractor saw and the scan did not, as one item of the list. What may be an ad, or is live, is an
    item of its own. *pairs*: see :func:`_pairs`."""
    videos: list[tuple[int, Found]] = []
    known: set[tuple] = set()
    some_seen = False
    lone = (_once({_spot(x) for x in _links(v, data)} for v in _items(data))
            & _once({_spot(f.link)} for f in found if f.link))
    for n, v in enumerate(_items(data), 1):
        links = _links(v, data)
        if pairs.get(n) in found or _seen(v, links, found, lone):
            some_seen = True
        elif not links or tuple(links) not in known:  # the same video may be there twice
            known.add(tuple(links))
            link = links[-1] if links else ""
            width, height = _largest(v)
            videos.append((n, Found(PickInfo(
                key="", kind=_kind(v, link), title=clean(v.get("title")), host=_host_of(link), file=_file_of(link),
                duration=_duration(v.get("duration")), width=width, height=height, size=None, live=_is_live(v), drm=False,
                twin=False, suspected=False, image=None))))
    longest = _longest([*found, *(f for _n, f in videos)])
    groups: dict[tuple[bool, bool], list[tuple[int, Found]]] = {}
    for n, f in videos:
        groups.setdefault((_suspected(f, longest), f.pick.live), []).append((n, f))
    out = []
    for group in groups.values():
        lead = max((f for _n, f in group), key=lambda f: f.pick.duration or 0.0).pick
        ticket = _gen_ticket(mark, page, [n for n, _f in group] if _is_list(data) else ())
        d = _digest("gen", ticket)
        out.append(Found(replace(
            lead, key=f"v1-{d}-{d}-x-0-", title=lead.title if len(group) == 1 else clean(data.get("title")) or lead.title,
            own_url=ticket, count=len(group), first_pass="rest" if some_seen else "all")))
    return out


def _count(data: dict) -> int:
    if not _is_list(data):
        return 1
    known = data.get("playlist_count")
    return min(max(known if isinstance(known, int) else 0, len(_items(data))), 99_999)


def _largest(data: dict) -> tuple[int | None, int | None]:
    sizes = [(w, h) for f in _formats(data) if f.get("vcodec") != "none"
             and (w := _whole(f.get("width"), MAX_SIDE)) and (h := _whole(f.get("height"), MAX_SIDE))]
    return max(sizes, key=lambda x: x[0] * x[1], default=(None, None))


def _own(data: dict) -> Found | None:
    """The result of a dedicated extractor as an item of the list."""
    extractor, link = data.get("extractor_key"), data.get("webpage_url")
    if not isinstance(extractor, str) or not extractor or not own_link(link) or not _items(data):
        return None
    width, height = _largest(data)
    pick = PickInfo(key=own_key(extractor, link), kind="embed", title=clean(data.get("title")), host=_host_of(link), file="",
                    duration=_duration(data.get("duration")), width=width, height=height, size=None, live=_is_live(data),
                    drm=False, twin=False, suspected=False, image=None, own_url=link, many=_is_list(data))
    return Found(pick, extractor=extractor)


def _put_together(scan: Scan, own: Found | None) -> tuple[PickInfo, ...]:
    """The videos of the scan, and the one that only the first pass saw."""
    found = list(scan.found)
    if own is not None:
        same = [f for f in found if f.pick.kind == "embed" and (
            f.known or f.extractor == own.extractor or site("//" + f.pick.host) == site(own.pick.own_url))]
        if not same:
            found.append(own)
        for f in same:
            if f.known:  # its extractor was not asked again
                facts = {name: getattr(own.pick, name) for name in ("duration", "width", "height", "live")}
                found[found.index(f)] = replace(f, pick=replace(f.pick, title=own.pick.title or f.pick.title, **facts))
    return order(found)[:MAX_LISTED]


def _site_blocks(scan: Scan) -> bool:
    """The page was there for the first pass, but not for the second."""
    return scan.code == "slow" or scan.code == "page" and bool(
        _SITE_BLOCKS_RE.search(scan.text)
        or errors.classify_ytdlp_error(scan.text) in (errors.NETWORK, errors.TIMEOUT, errors.CERTIFICATE))


def after_the_scan(link: str, data: dict | None, error: str, scan: Scan) -> Outcome:
    """*data* or *error* of the first pass and the scan -> what happens. The first rule that fits decides.

    A page that cannot be scanned, or where the scan finds nothing, is never downloaded outside the guard: it may have
    answered the first pass in one way and the scan in another."""
    page = link.strip()
    mark = _mark(data) if data is not None and _is_generic(data) and _items(data) else ""
    generic = bool(mark)
    own = _own(data) if data is not None and not _is_generic(data) else None
    ended = not scan.code
    empty = ended and not scan.found
    clean_end = ended and scan.complete and not scan.blocked

    if scan.code in ("guard", "blocked"):
        return Outcome(error=errors.SCAN_UNSAFE)
    if scan.code == "dedicated":
        if data is None:
            return Outcome(error=errors.classify_ytdlp_failure(error, link)[0])
        if not _is_generic(data):
            return Outcome(ticket=PLAIN)

    lone_list = (own is not None and own.pick.many and len(scan.found) == 1 and scan.found[0].pick.kind == "embed"
                 and site("//" + scan.found[0].pick.host) == site(own.pick.own_url))
    if scan.found and not lone_list:
        if generic and data is not None:
            found, pairs = scan.found, _pairs(data, scan.found, scan.complete)
            if (more := _first_pass_only(data, mark, page, found, pairs)) and len(found) + len(more) > MAX_LISTED:
                found = found[:MAX_LISTED - 4]  # room for every item that can come of it
                more = _first_pass_only(data, mark, page, found, pairs)
            picks = order([*more, *found])
        else:
            picks = _put_together(scan, own)
        return Outcome(error=errors.DRM_PROTECTED) if all(p.drm for p in picks) else Outcome(
            picks=picks, items=len(picks) if generic else None)

    def generic_again(cut: bool = False) -> Outcome:
        assert data is not None
        if _is_live(data):
            return Outcome(error=errors.PICK_LIVE)
        n, sound = min(len(_items(data)), 99_999), _only_sound(data)
        return Outcome(ticket=_gen_ticket(mark, page, range(1, n + 1) if n > MAX_MARKED else ()),
                       notice="" if sound else NOT_SCANNED, items=n, cut=cut and not sound)

    if generic and empty and clean_end:
        return generic_again()
    if own is not None:
        notice = "" if lone_list or clean_end else NOT_SCANNED
        key, target = own.pick.key, own.pick.own_url
        if own.pick.many:
            assert data is not None
            return Outcome(ticket=f"{SCHEME}ownlist:{_count(data)}:{key}:{target}", notice=notice)
        return Outcome(ticket=f"{SCHEME}own:{key}:{target}", notice=notice)
    if empty and scan.blocked:
        return Outcome(error=errors.SCAN_UNSAFE)
    if generic and (_site_blocks(scan) or empty or scan.code == "dedicated"):  # empty: it ran out of time or requests
        return generic_again(cut=True)
    if scan.code == "slow" or empty and not scan.complete:
        return Outcome(error=errors.TIMEOUT)
    if scan.code == "page":
        return Outcome(error=errors.classify_page_error(scan.text))
    first = errors.classify_ytdlp_error(error) if data is None else ""
    if scan.code == "notpage" or empty and first == errors.UNSUPPORTED_URL:
        return Outcome(error=errors.NO_VIDEO_ON_PAGE)
    if empty and first == errors.DRM_PROTECTED:
        return Outcome(error=errors.DRM_PROTECTED)
    return Outcome(error=errors.GENERIC)


__all__ = [
    "KEY_RE", "MAX_LISTED", "MAX_MARKED", "MAX_SELECTED", "NOT_SCANNED", "PLAIN", "Found", "Outcome", "PickInfo", "Scan", "Source",
    "after_the_scan", "blind_ticket", "choose", "clean", "extractor_args", "failed_scan", "lock", "may_be_page", "needs_list",
    "needs_scan", "order", "own_key", "own_link", "preset", "read_scan", "site", "source", "with_run",
]
