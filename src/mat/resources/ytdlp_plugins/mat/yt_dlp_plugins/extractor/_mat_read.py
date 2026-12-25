"""Pure part of the page plugin (``mat_page.py``): reads pages, playlists and file heads, and names videos.

No network and nothing of yt-dlp, so all of it can be tested alone. Everything read here was written by
a stranger. Two rules keep the work small whatever the text is:

* no expression with a long lazy or nested repeat runs over a whole text; find the place first, then
  look at a window of fixed size;
* every number passes :func:`number` before it is used in a key or shown.
"""

import functools
import hashlib
import html
import itertools
import json
import math
import re
import struct
import time
import unicodedata
import xml.etree.ElementTree as ET
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from . import _mat_guard as net

MAX_URL, MAX_HITS, MAX_ENDINGS = 8000, 400, 5000
MAX_NAMED, MAX_OBJECT = 10, 1500  # links that only a script names; characters of such an object
MAX_SOURCES = 4  # of one video
MAX_TAGS, MAX_TAG = 2000, 256 * 1024  # of one kind on a page; characters of one tag, some carry long JSON
MAX_ATTRS, MAX_TAG_ATTRS = 100_000, 2000  # of a page, of a tag
MAX_BROKEN = 20  # tags of a page that do not close where their quotes say
MAX_SRCDOCS, MAX_SRCDOC = 100, 64 * 1024  # frames written into the page; characters of one
MAX_ENTITIES = 20_000  # different ones on a page
MAX_PARSE = 5.0  # seconds for a page; the largest ones take about one
MAX_VIDEOS_LD, MAX_LD = 30, 512 * 1024
MAX_LINE = 8192  # of a playlist
MAX_HLS_SEGMENTS, MAX_VARIANTS_READ = 100_000, 100
LONG_PRINT = 1000  # segments of a long playlist that make its fingerprint
PIECE = 8192  # bytes of each of two segments that go into it
MAX_DURATION, MAX_SIDE, MAX_FILE = 172_800, 16_384, 2**50
HEAD = 64 * 1024

# DASH: yt-dlp writes one entry per segment, about 1 KB each
MAX_SEGMENTS, MAX_REPRESENTATIONS, MAX_PERIODS = 200_000, 500, 200
MAX_TEMPLATE = 8192


# ---- small things ----------------------------------------------------------------------------


def clean(text, limit=300):
    """One line of plain text: no control, format (text direction) or private characters."""
    text = "".join(" " if ch.isspace() else ch for ch in str(text or "")[: limit * 8])
    return " ".join("".join(ch for ch in text if unicodedata.category(ch)[0] != "C").split())[:limit]


def number(value, low, high, whole=False):
    """*value* inside its limits, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or not low <= value <= high:
        return None
    return int(value) if whole else round(float(value), 3)


def digest(*parts):
    return hashlib.sha256("\n".join(parts).encode("utf-8", "replace")).hexdigest()[:12]


def iso_duration(value):
    m = re.fullmatch(
        r"P(?:([0-9]{1,4})Y)?(?:([0-9]{1,4})M)?(?:([0-9]{1,4})D)?"
        r"(?:T(?:([0-9]{1,5})H)?(?:([0-9]{1,6})M)?(?:([0-9]{1,7}(?:\.[0-9]{1,12})?)S)?)?",
        str(value or "")[:80].strip())
    if not m:
        return None
    return sum(float(g or 0) * k for g, k in zip(m.groups(), (31_536_000, 2_592_000, 86400, 3600, 60, 1))) or None


_MEDIA_RE = re.compile(r"\.(m3u8|mpd|mp4|m4v|mov|webm)(?:;|\Z)", re.I)


def _media_name(path):
    """``name.mp4``, ``name.mp4;v=1`` or ``name.mp4/`` at the end of *path*: the match. Looks at the last part only."""
    end = len(path) - path.endswith("/")
    return _MEDIA_RE.search(path, path.rfind("/", 0, end) + 1, end)


def media_ext(url):
    try:
        m = _media_name(unquote(urlsplit(url).path))
    except ValueError:
        return None
    return m.group(1).lower() if m else None


def plain_link(url):
    """*url* for the app: without a name and password, empty when it is no link or too long."""
    try:
        p = urlsplit(url)
        url = p._replace(netloc=p.netloc.rpartition("@")[2]).geturl()
    except ValueError:
        return ""
    good = p.scheme in ("http", "https") and p.hostname and len(url) <= MAX_URL
    return url if good and not any(ch.isspace() or unicodedata.category(ch)[0] == "C" for ch in url) else ""


# ---- what a download is ----------------------------------------------------------------------

_BOMS = ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"), (b"\xff\xfe", "utf-16"),
         (b"\xfe\xff", "utf-16"), (b"\xef\xbb\xbf", "utf-8-sig"))
_MPD_HEAD = re.compile(rb"(?:<\?xml[^>]{0,200}>\s*)?(?:<!--[^>]{0,2000}-->\s*)?<(?:[\w.-]{1,40}:)?MPD\b")
# decoding with some others ("punycode") takes minutes for a page of 3 MB
_CHARSET_RE = re.compile(
    r"utf-?(?:8|16|32)(?:-?[lb]e)?|us-ascii|ascii|latin-?1|iso-?8859-[0-9]{1,2}|windows-[0-9]{3,4}|cp[0-9]{3,5}|"
    r"gb2312|gbk|gb18030|big5(?:-hkscs)?|euc-(?:jp|kr)|shift[_-]jis|iso-2022-(?:jp|kr)|koi8-[rut]|tis-620|tcvn", re.I)


def head_kind(head):
    """What the first bytes are: ``hls`` ``dash`` ``mp4`` ``webm`` ``page``, or ``None``."""
    if any(head.startswith(b) for b, _n in _BOMS[:4]):
        return "page"
    start = head[:4096].lstrip(b"\xef\xbb\xbf \r\n\t")
    if start.startswith(b"#EXTM3U"):
        return "hls"
    if _MPD_HEAD.match(start):
        return "dash"
    if head[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"styp"):
        return "mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    if start.startswith(b"<"):
        return "page"
    if not start or b"\x00" in start or start.startswith((b"%PDF", b"\xff\xd8", b"GIF8", b"PK")):
        return None
    return "page"  # text without a tag at the start


def decode_page(raw, content_type):
    for bom, name in _BOMS:
        if raw.startswith(bom):
            return raw.decode(name, "replace")
    m = re.search(r'charset=["\']?([\w-]{2,20})', content_type[:200] + " " + raw[:2048].decode("latin-1"), re.I)
    name = m.group(1) if m and _CHARSET_RE.fullmatch(m.group(1)) else "utf-8"
    try:
        return raw.decode(name, "replace")
    except (LookupError, ValueError):
        return raw.decode("utf-8", "replace")


# ---- links written in the text ---------------------------------------------------------------

_ENDING_RE = re.compile(r"\.(?:m3u8|mpd|mp4|m4v|mov|webm)(?![\w-])", re.I)
_LINK_CHARS = re.compile(r"[^\s\"'<>`(){}|^\[\]]*")
_ENTITY_RE = re.compile(r"&(?:#[0-9]{1,7}|#x[0-9a-f]{1,6}|[a-z][a-z0-9]{1,31});", re.I)
_LETTER_RE = re.compile(r"(?<!\\)\\+u([0-9a-f]{4})", re.I)  # as JSON writes any character
_SCHEME_RE = re.compile(r"https?(?:://|(%3A%2F%2F))", re.I)
_WHOLE_RE = re.compile(r"(?:https?:/|\.{0,2})/[^\s]", re.I)
_TYPE_RE = re.compile(r"""\btype["']?\s{0,4}[:=]\s{0,4}["'](?:video/[\w.+-]{1,40}|application/(?:x-mpegurl|vnd\.apple\.mpegurl|dash\+xml)|"""
                      r"""mp4|m4v|mov|webm|hls|m3u8|dash|mpd)["']""", re.I)
_SETUP_RE = re.compile(r"\bjwplayer\s{0,4}\([^()]{0,100}\)\s{0,9}\.\s{0,9}setup\s{0,4}\(")
_FILE_RE = re.compile(r"""\b(?:file|src|url)["']?\s{0,4}[:=]\s{0,4}(["'])((?:https?:)?(?:\\{0,3}/|\.{1,2}/)[^"'<>\s]{1,2000})\1""", re.I)


class _Left:
    """What may still be read of a page, together with the frames that are written into it."""

    def __init__(self, until=None):
        self.attrs, self.broken, self.endings, self.srcdocs = MAX_ATTRS, MAX_BROKEN, MAX_ENDINGS, MAX_SRCDOCS
        self.until, self.late = until or time.monotonic() + MAX_PARSE, False

    def over(self):
        """Asked between all steps. What was found so far counts."""
        self.late = self.late or time.monotonic() > self.until
        return self.late


class _Characters(dict):
    """What an entity stands for. Each one is worked out once: a page may be made of them."""

    def __missing__(self, entity):
        if len(self) >= MAX_ENTITIES:
            return entity
        self[entity] = char = html.unescape(entity)
        return char


_characters = _Characters()


def plain(text):
    """Entities as a browser reads them in an attribute, but only those with their ";": "&region=" is no "(R)"."""
    return _ENTITY_RE.sub(lambda m: _characters[m[0]], text) if "&" in text else text


def _letters(text):
    text = _LETTER_RE.sub(lambda m: m.group() if m.group(1)[0] in "dD" and m.group(1)[1] in "89abcdefABCDEF" else chr(int(m.group(1), 16)), text)
    return re.sub(r"(?<!\\)\\+/", "/", text).replace("&amp;", "&")


def _in_quotes(page, m, other):
    """``(link, its end)`` when a whole string between quotes is one link, spaces and brackets included. *other* keeps the
    last string that was none: it may have thousands of endings."""
    before = page[max(0, m.start() - MAX_URL):m.start()]
    at = max(before.rfind(q) for q in "\"'`")
    stop = page.find(before[at], m.end(), m.end() + MAX_URL) if at >= 0 else -1
    where = m.start() - len(before) + at, stop
    if stop < 0 or where in other:
        return None
    other[:] = [where]
    text = before[at + 1:] + page[m.start():stop]
    if before[at] in text or re.search(r"[<>\r\n]", text):
        return None
    link = _letters(text).strip().rstrip("\\")
    if not _WHOLE_RE.match(link) or len(_SCHEME_RE.findall(link)) > 1 or not media_ext(link):
        return None
    return link, stop


def _one_link(text):
    """The media link in *text*, which may be inside another link or carry one."""
    starts = list(_SCHEME_RE.finditer(text))
    if not starts:
        if text.lower().startswith(("blob:", "data:")):
            return None
        link = text.rpartition("=")[2] if "=" in text and "?" not in text else text
        return link if media_ext(link) else None
    for i in range(len(starts) - 1, max(-1, len(starts) - 6), -1):
        at, link = starts[i].start(), text[starts[i].start():]
        if starts[i].group(1):
            link = unquote(link.partition("&")[0])
        elif i and "?" not in link.partition("&")[0]:
            link = link.partition("&")[0]  # the next word of the outer link
        if media_ext(link):
            # "https://a.example/through/https://b.example/x.mp4" is one link, "?url=https://b.example/x.mp4" is not
            outer = text[starts[i - 1].start():] if i else ""
            return outer if media_ext(outer) and not re.search(r"[?#=]", text[starts[i - 1].end():at]) else link
    return None


def text_links(page, left=None):
    """Media links anywhere in the text. The endings are looked for first, then the text on both
    sides of each one: at most ``MAX_ENDINGS`` windows of ``MAX_URL`` characters."""
    found, last, budget, other = {}, 0, left or _Left(), []
    for m in _ENDING_RE.finditer(page):
        if budget.endings <= 0 or len(found) >= MAX_HITS or budget.over():
            break
        budget.endings -= 1
        if m.end() <= last:
            continue
        if whole := _in_quotes(page, m, other):
            links, last = [whole[0]], whole[1]
        else:
            left = _LINK_CHARS.match(page[max(0, m.start() - MAX_URL):m.start()][::-1]).end()
            last = _LINK_CHARS.match(page, m.end(), m.end() + MAX_URL).end()
            if left >= MAX_URL:
                continue
            text = _letters(page[m.start() - left:last]).rstrip("\\,;")
            links = [_one_link(part.rstrip(",;")) for part in re.split(r"(?<=[,;])(?=https?://)", text)[:MAX_HITS]]
        for link in links:
            if link and len(link) <= MAX_URL:
                found.setdefault(link)
    return list(found)


def named_links(page, left=None):
    """Links without an ending that a script gives to its player: ``{file: "/play", type: "mp4"}``."""
    found, left = {}, left or _Left()
    for n, m in enumerate(_TYPE_RE.finditer(page)):
        if n >= MAX_NAMED or left.over():
            break
        before, after = page[max(0, m.start() - MAX_OBJECT):m.start()], page[m.end():m.end() + MAX_OBJECT]
        around = before[before.rfind("{") + 1:] + " " + after.partition("}")[0]
        if link := _FILE_RE.search(around):
            found.setdefault(_letters(link.group(2)))
    for n, m in enumerate(_SETUP_RE.finditer(page)):
        if n >= MAX_NAMED or left.over():
            break
        if link := _FILE_RE.search(page, m.end(), m.end() + MAX_OBJECT):
            found.setdefault(_letters(link.group(2)))
    return list(found)[:MAX_NAMED]


# ---- tags ------------------------------------------------------------------------------------

_TAG_RE = re.compile(r"<(?:(!--)|(/?(?:video|audio)|source|iframe|frame|embed|meta|base|title|script)\b)", re.I)
_SCRIPT_END = re.compile(r"</script", re.I)
_ATTR_RE = re.compile(r"""([a-zA-Z_:][\w:.-]*)(?:\s{0,8}=\s{0,8}("[^"]*"|'[^']*'|[^\s"'>]+))?""")
_VALUE_OR_END = re.compile(r"""=\s{0,8}(["'])|>""")


_WANTED = {"src", "poster", "title", "aria-label", "href", "srcdoc", "property", "name", "content", "type", "allow",
           "allowfullscreen", "size", "res", "label", "quality", "data-res", "data-quality"}
_LAZY_RE = re.compile(r"data-(?:[\w-]{0,30}-)?(?:src|url|original|lazy)")


def _tag_end(page, pos, first, left):
    """Where the tag closes: a ">" between quotes does not. *first* is the next ">" after *pos*, and the answer when the
    quotes make no sense."""
    if left.broken <= 0 or page.find('"', pos, first) < 0 and page.find("'", pos, first) < 0:
        return first
    at, stop = pos, pos + MAX_TAG
    for _ in range(MAX_TAG_ATTRS):
        m = _VALUE_OR_END.search(page, at, stop)
        if not m:
            break
        if not m.group(1):
            return m.start()
        at = page.find(m.group(1), m.end(), stop) + 1
        if not at:
            break  # the quote stays open
    left.broken -= 1  # this text is read again for the next tag
    return first


def tags(page, scripts, left):
    """``(name, attributes, end of the tag, end of its script)``. Comments and the text of scripts are stepped over, as a
    browser does. Where the scripts are goes into *scripts*. Every part of the page is looked at a fixed number of times."""
    seen, pos, close = {}, 0, -1
    while (m := _TAG_RE.search(page, pos)) and not left.over():
        pos = m.end()
        if m.group(1):
            pos = page.find("-->", pos)
            if pos < 0:
                return
            continue
        name = m.group(2).lower()
        count = seen[name] = seen.get(name, 0) + 1
        if count > MAX_TAGS and name != "script":
            continue
        if close < pos:
            close = page.find(">", pos)
            if close < 0:
                return
        if close - pos > MAX_TAG:
            pos = close
            continue
        end = _tag_end(page, pos, close, left)
        start, pos, stop = pos, end + 1, None
        if name == "script":
            stop = _SCRIPT_END.search(page, pos)
            if stop is None:
                return
            scripts.append((pos, stop.start()))
            pos = stop.end()
            if count > MAX_TAGS:
                continue
        attrs = {}
        for a in itertools.islice(_ATTR_RE.finditer(page, start, end), min(left.attrs, MAX_TAG_ATTRS)):
            left.attrs -= 1
            word = a.group(1).lower()
            if word in attrs or word not in _WANTED and not (word.startswith("data-") and _LAZY_RE.fullmatch(word)):
                continue
            value = a.group(2) or ""
            attrs[word] = plain(value[1:-1] if value[:1] in ("'", '"') else value).strip()
        yield name, attrs, end + 1, stop.start() if stop else None


def _searched(page, scripts):
    """The page for :func:`text_links`: entities are read outside of scripts, where they mean something."""
    out, pos = [], 0
    for start, stop in scripts:
        out += [plain(page[pos:start]), page[start:stop]]
        pos = stop
    return "".join([*out, plain(page[pos:])])


# ---- pages -----------------------------------------------------------------------------------

_NOT_A_PAGE = re.compile(r"\.(?:swf|pdf|svg|gif|png|jpe?g)$", re.I)
_PLAYER_WORD = re.compile(r"player|embed|video|watch|play\b", re.I)


class _Links:
    """Makes links absolute; keeps those that lead into the private network apart."""

    def __init__(self, url):
        self.base, self.home, self.inside = url, net.ascii_host(urlsplit(url).hostname), set()

    def __call__(self, link, picture=False):
        link = (link or "").strip().replace(" ", "%20")
        if not link or len(link) > MAX_URL or link[:11].lower().startswith(("blob:", "data:", "javascript:")):
            return None
        try:
            link = urljoin(self.base, link)
            p = urlsplit(link)
            host = net.ascii_host(p.hostname)
            if p.scheme not in ("http", "https") or not host or len(link) > MAX_URL or p.port == 0:
                return None
            link = p.scheme + link[len(p.scheme):]  # "HTTPS://" is fine, but not for everybody who gets the link
            if host != self.home and net.leads_inside(host):
                if not picture:
                    self.inside.add(link)
                return None
            if ":" not in host and host != p.hostname:
                link = p._replace(netloc=host + (f":{p.port}" if p.port else "")).geturl()
            return link
        except ValueError:
            return None


def parse_page(page, url, until=None, left=None):
    """``{"title", "image", "media": [...], "frames": [links, players first], "inside": {links}, "late"}``.

    ``media`` items: ``via``, ``urls`` (the sources of one video), ``image``, ``title``, maybe ``duration``, ``framed``: in a frame.
    ``inside``: links to the private network, which are left out. ``late``: the time was over before the end of the page.
    """
    link = _Links(url)
    title, media, frames, meta, group, ld, spare, posted = "", [], [], {}, None, 0, [], []
    scripts = []
    if left is None:
        left = _Left(until)
        _characters.clear()  # another page may have used it up
    for name, a, end, stop in tags(page, scripts, left):
        if name == "base":
            link.base = link(a.get("href"), picture=True) or link.base
        elif name == "title" and not title:
            stop = page.find("<", end, end + 1000)
            title = html.unescape(page[end:stop if stop > 0 else end])
        elif name == "video":
            group = {"via": "video", "urls": [], "image": link(a.get("poster"), picture=True),
                     "title": clean(a.get("title") or a.get("aria-label"))}
            media.append(group)
            _add_source(group, link(_real_src(a)[0]), a)
        elif name in ("/video", "/audio", "audio"):
            group = None
        elif name == "source" and group is not None:
            _add_source(group, link(_real_src(a)[0]), a)
        elif name in ("iframe", "frame", "embed"):
            for u in dict.fromkeys(map(link, _real_src(a)[:2])):
                if u and name != "embed" and media_ext(u):
                    media.append({"via": "frame", "urls": [u], "image": None, "title": "", "framed": True})
                if not u or _NOT_A_PAGE.search(urlsplit(u).path):
                    continue
                player = "allowfullscreen" in a or any(w in a.get("allow", "") for w in ("fullscreen", "encrypted-media"))
                frames.append((-(2 * player + bool(_PLAYER_WORD.search(u))), len(frames), u))
            if name == "iframe" and a.get("srcdoc") and left.srcdocs > 0:
                left.srcdocs -= 1
                inner = parse_page(a["srcdoc"][:MAX_SRCDOC].replace("srcdoc", "x-srcdoc"), link.base, left=left)
                media += [{**m, "framed": True} for m in inner["media"]]
                frames += [(0, len(frames) + i, u) for i, u in enumerate(inner["frames"])]
                link.inside |= inner["inside"]
        elif name == "meta":
            word, value = (a.get("property") or a.get("name") or "").lower(), a.get("content") or ""
            meta.setdefault(word, value)
            if word in _OG_VIDEO and value and len(posted) < 20:
                if not posted or word in posted[-1]:
                    posted.append({})  # the next video of the page
                posted[-1][word] = value
        elif name == "script" and "ld+json" in a.get("type", "").lower() and ld < 20:
            ld += 1
            for v in ld_videos(page[end:stop] if stop - end <= MAX_LD else ""):
                inner = link(v["embed"])
                if u := link(v["url"]):
                    if inner:
                        spare.append((u, inner))  # opened when the file is not there
                    media.append({"via": "jsonld", "urls": [u], "image": link(v["image"], picture=True),
                                  "title": v["title"], "duration": v["duration"]})
                elif inner:
                    frames.append((-3, len(frames), inner))
    image = link(meta.get("og:image") or meta.get("twitter:image"), picture=True)
    for item in posted[:5]:
        if u := next(filter(None, (link(item.get(k)) for k in _OG_VIDEO[1:])), None):
            kind = item.get("og:video:type", "").lower()
            if "html" not in kind and (media_ext(u) or _VIDEO_TYPE.match(kind)):
                media.append({"via": "og", "urls": [u], "image": image, "title": ""})
            else:
                frames.append((-3, len(frames), u))
    if u := link(meta.get("twitter:player:stream")):
        media.append({"via": "og", "urls": [u], "image": image, "title": ""})
    text = "" if left.over() else _searched(page, scripts)
    for via, links in (("text", text_links(text, left)), ("script", named_links(text, left))):
        media += [{"via": via, "urls": [u], "image": None, "title": ""} for u in map(link, links) if u]
    return {"title": clean(meta.get("og:title") or title), "image": image, "media": [m for m in media if m["urls"]],
            "frames": [u for _p, _n, u in sorted(frames)], "inside": link.inside, "spare": spare,
            "late": left.late}


_OG_VIDEO = ("og:video:type", "og:video:secure_url", "og:video:url", "og:video")
_VIDEO_TYPE = re.compile(r"video/|application/(?:x-mpegurl|vnd\.apple\.mpegurl|dash\+xml)")


def _real_src(a):
    """The links of a tag that loads late, the real one first: ``src`` may be empty or a picture of nothing until then."""
    src = a.get("src") or ""
    late = [v for k, v in a.items() if v and _LAZY_RE.fullmatch(k)]
    late.sort(key=lambda v: "/" not in v)
    return [*late, src][:3] if src[:6].lower() in ("", "about:", "data:t", "data:i", "javas") or not late else [src, *late]


def _add_source(group, link, a):
    """Each source with the height that the page gives it, 0 when it does not."""
    if not link or link in group["urls"] or len(group["urls"]) >= 50:
        return
    words = " ".join(a.get(k, "")[:40] for k in ("size", "res", "label", "title", "data-res", "data-quality", "quality"))
    m = re.search(r"(?<![0-9])([1-9][0-9]{1,3})(?=p|\s|$)", words, re.I)
    high = int(m.group(1)) if m else 2160 if re.search(r"\b4k\b", words, re.I) else 0
    group["urls"].append(link)
    group.setdefault("heights", {})[link] = high if 90 <= high <= 4320 else 0


def few_sources(urls, heights):
    """At most ``MAX_SOURCES`` of a video, in their order: the highest ones, or without a word about it both ends."""
    if len(urls) > MAX_SOURCES:
        half = MAX_SOURCES // 2
        best = sorted(urls, key=lambda u: -heights.get(u, 0))[:MAX_SOURCES] if any(heights.values()) else urls[:half] + urls[-half:]
        urls = [u for u in urls if u in best]
    return urls


def ld_videos(text):
    """The ``VideoObject`` items of a JSON-LD block, however deep."""
    try:
        text = text.replace("<![CDATA[", "").replace("]]>", "")
        start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=0)
        stack = [json.loads(text[start:max(text.rfind("}"), text.rfind("]")) + 1], strict=False)]
    except (ValueError, RecursionError):
        return []
    found, steps = [], 0
    while stack and steps < 5000 and len(found) < MAX_VIDEOS_LD:
        steps += 1
        item = stack.pop()
        if isinstance(item, list):
            stack.extend(reversed(item))
        elif isinstance(item, dict):
            if "VideoObject" in str(item.get("@type"))[:200]:
                picture = item.get("thumbnailUrl") or item.get("thumbnail")
                picture = next((x for x in picture if x), None) if isinstance(picture, list) else picture
                picture = picture.get("url") if isinstance(picture, dict) else picture
                words = {k: item[k] if isinstance(item.get(k), str) else "" for k in ("contentUrl", "embedUrl", "name")}
                found.append({"url": words["contentUrl"], "embed": words["embedUrl"], "title": clean(words["name"]),
                              "image": picture if isinstance(picture, str) else "",
                              "duration": iso_duration(item.get("duration"))})
            stack.extend(v for v in item.values() if isinstance(v, (dict, list)))
    return found


# ---- which video it is -----------------------------------------------------------------------

_TOKEN_NAMES = {
    "token", "sig", "signature", "sign", "expires", "expire", "exp", "hash", "hmac", "md5", "policy", "key-pair-id",
    "hdnts", "hdnea", "auth", "auth_key", "verify", "nonce", "session"}
# These say which video it is, however long the value (without "_" and "-"). Not here: "sid", "cid", "mid", also the names of a
# session, a visitor or a machine; and "key", "code", "s", "e", "t", often a signature or a time.
_ID_NAMES = {
    "id", "v", "vid", "video", "videoid", "movie", "movieid", "film", "filmid", "ep", "episode", "episodeid", "clip", "clipid", "media",
    "mediaid", "file", "fileid", "f", "item", "itemid", "asset", "assetid", "post", "postid", "p", "uuid", "guid", "slug", "src",
    "url", "name", "title", "path"}
_CHANGING_NAMES = {"t", "ts", "_", "s", "r", "rnd", "rand", "random", "cb", "cache", "nocache"}  # a time or a random number, but "t=12" is a number of an episode
_SHORT_RE = re.compile(r"[0-9]{0,4}|[A-Za-z]{0,4}")
_SWITCH_RE = re.compile(r"(?<=[a-z])(?=[A-Z0-9])|(?<=[A-Z])(?=[a-z0-9])|(?<=[0-9])(?=[A-Za-z])")
KEY_RE = re.compile(r"v1-([0-9a-f]{12})-([0-9a-f]{12})-([xn])-(0|[0-9a-f]{12})-([0-9]{0,12})")


def tokenish(text):
    """Looks like a time stamp or a signature: may be another one at the next visit."""
    text = text[:m.start()] if (m := _media_name(text)) else text
    if re.fullmatch(r"[0-9]{9,}", text):
        return True
    if len(text) < 16 or not re.fullmatch(r"[\w=~+%.,*-]+", text):
        return False
    return "=" in text or len(re.findall(r"(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])", text)) >= 3


def _mixed(part):
    """May be a signature too: one in base64 may have few digits."""
    return len(part) >= 16 and bool(re.fullmatch(r"[\w=~+%.,*-]+", part)) and len(_SWITCH_RE.findall(part)) >= 6


def _names_it(name):
    return re.sub(r"[_-]", "", name.lower()) in _ID_NAMES


def _steady(name, value):
    """A number of an episode, a quality: not a token, whatever the name."""
    if name.lower() in _CHANGING_NAMES:
        return bool(re.fullmatch(r"[0-9]{0,3}", value))
    return bool(_SHORT_RE.fullmatch(value) or _names_it(name) and re.fullmatch(r"[0-9]{1,8}", value))


def identity(url):
    """``(exact, loose)``: *exact* leaves out tokens of the query, never what has the name of a video. The first half of
    *loose* leaves out those of the path too, and the numbers in the name of the host. Its second half leaves out all that may
    be a token, whatever its name: only together with the content it tells which video it is."""
    p = urlsplit(url)
    port = "" if p.port in (None, {"http": 80, "https": 443}.get(p.scheme)) else f":{p.port}"
    host = (p.hostname or "").lower()
    pairs = [(k, v) for k, v in sorted(parse_qsl(p.query, keep_blank_values=True))
             if k.lower() not in _TOKEN_NAMES and not k.lower().startswith("x-amz")]
    query = "&".join(f"{k}={v}" for k, v in pairs if _names_it(k) or not tokenish(v))
    path, hosts = unquote(p.path), re.sub(r"[0-9]+", "#", host) + port
    parts = ["*" if tokenish(part) else part for part in path.split("/")]
    loose, looser = "/".join(parts), "/".join("*" if _mixed(part) else part for part in parts)
    names = "&".join(sorted(f"{k}={v if _steady(k, v) else '*'}" for k, v in pairs))
    return digest(host + port, path, query), digest(hosts, loose, query)[:6] + digest(hosts, looser, names)[:6]


def alike(a, b):
    """Two *loose* ones that may be the same address with other tokens."""
    return a[:6] == b[:6] or a[6:] == b[6:]


def _whole(url):
    """Nothing of the query was left out as a token: two such links with one *exact* are the same link."""
    return not any(tokenish(v) and not _names_it(k) or k.lower() in _TOKEN_NAMES or k.lower().startswith("x-amz")
                   for k, v in parse_qsl(urlsplit(url).query, keep_blank_values=True))


@functools.lru_cache(maxsize=256)  # it is asked for each pair of videos
def place(url):
    """Which video the link says it is, on whatever machine, once the tokens are left out."""
    p = urlsplit(url)
    return identity(p._replace(scheme="https", netloc="x").geturl())[0]


def only_signed(url):
    """What is left out of the name of the link is a signature or a time by its own name: it does not tell a film."""
    return _whole(url) or all(
        k.lower() in _TOKEN_NAMES | _CHANGING_NAMES | {"st", "e", "md"} or k.lower().startswith("x-amz") or _names_it(k) or not tokenish(v)
        for k, v in parse_qsl(urlsplit(url).query, keep_blank_values=True))


def quality(url):
    """The name of one quality of a video among the videos of the page: the whole link when a part of it was left out."""
    return identity(url)[0] if _whole(url) else url


def make_key(c):
    """The key of a video. Only a length that was read from the video itself goes in, not what the page says. ``x``: another
    one with a similar address has the same content. A zero before the length (``crowd``): only the content tells it from
    another one with a similar address."""
    length = ("0" if c.get("crowd") else "") + (str(round(c["duration"] * 1000)) if c.get("duration") else "")
    return f"v1-{c['exact']}-{c['loose']}-{'x' if c.get('strict') else 'n'}-{c.get('print') or 0}-{length}"


def read_key(key):
    """What :func:`make_key` wrote, by name. ``length`` in seconds or ``None``, ``print`` ``None`` when it is not known."""
    exact, loose, strict, print_, length = KEY_RE.fullmatch(key).groups()
    return {"exact": exact, "loose": loose, "strict": strict == "x", "print": None if print_ == "0" else print_,
            "crowd": strict == "x" or length.startswith("0"), "length": int(length or 0) / 1000 or None}


def same_length(c, key):
    length = read_key(key)["length"]
    return not length or not c.get("duration") or abs(c["duration"] - length) <= 1.0


def same_video(c, key, alone=True):
    """*c* has the address of the key. When others have one that is as good, only the content tells which one it is. That may
    be missing when the link has nothing that may be a token. A video that is *alone* may have been encoded again, unless its
    link has a part that may be the name of another film."""
    k = read_key(key)
    known = k["print"] and c.get("print")
    if known and c["print"] != k["print"] and not only_signed(c["urls"][0]):
        return False
    if (k["crowd"] or not alone) and (c["print"] != k["print"] if known else not _whole(c["urls"][0])):
        return False
    return same_length(c, key)


def choose(key, candidates, alone=True):
    """``(candidate, why)``. ``None`` when it is not there for certain: never another video instead. *alone*: no other video
    of the page has a similar address, those that could not be read included."""
    k = read_key(key)
    same = [c for c in candidates if c["exact"] == k["exact"]]
    if k["print"]:
        if hit := next((c for c in same if c.get("print") == k["print"]), None):
            return (hit, "exact") if same_video(hit, key) else (None, "other length")
        near = [] if k["strict"] else [c for c in candidates if alike(c["loose"], k["loose"]) and c.get("print") == k["print"]]
        near = {c["exact"]: c for c in [c for c in near if c["loose"][:6] == k["loose"][:6]] or near}
        if near:
            return (next(iter(near.values())), "loose") if len(near) == 1 else (None, "ambiguous")
    if len(same) != 1:  # the links differ only in what looks like a token
        return None, "ambiguous" if same else "gone"
    return (same[0], "exact") if same_video(same[0], key, alone) else (None, "another video")


# ---- HLS -------------------------------------------------------------------------------------

_DRM_WORDS = ("skd://", "com.apple.streamingkeydelivery", "com.microsoft.playready", "edef8ba9-79d6-4ace",
              "method=sample-aes")
_DRM_RE = re.compile("|".join(map(re.escape, _DRM_WORDS)), re.I)
_PAIR_RE = re.compile(r'([A-Z0-9-]{1,40})=("[^"]{0,2048}"|[^",\s]{0,2048})')
_KEPT_MEDIA = ("TYPE", "GROUP-ID", "NAME", "LANGUAGE", "DEFAULT", "AUTOSELECT", "URI")
_KEPT_STREAM = ("BANDWIDTH", "AVERAGE-BANDWIDTH", "RESOLUTION", "FRAME-RATE", "CODECS", "AUDIO", "VIDEO")


def _pairs(line):
    return {m.group(1): m.group(2).strip('"') for m in _PAIR_RE.finditer(line)}


def _lines(text):
    """One by one: a list of 16 million empty lines takes more memory than the text."""
    return (m.group() for m in re.finditer(r"[^\r\n]+", text))


class TooLong(ValueError):
    """More than is read of a playlist: the video is there, but not for this plugin."""


def two_of(segments):
    """The segments that are looked at to tell two films with the same lengths apart. Many begin and end with the same pictures,
    and some have the same advertisement in the middle."""
    return [segments[len(segments) * n // 3] for n in (1, 2)] if segments else []


def read_hls(text, long=False, cut=False):
    """Facts of a playlist, line by line, each cut at ``MAX_LINE``. *long*: more than a scan reads, so the fingerprint
    is made of its start, the same in a scan and at the download. *cut*: this is the start only, the length is not known.

    ``kind`` is ``master`` (``streams``: ``(attributes, link)``, ``sounds``: attributes, ``sizes``, ``drm``) or
    ``media`` (``duration``, ``live``, ``drm``, ``print``, ``pieces``: see :func:`two_of`).
    """
    streams, sounds, sizes, lengths, links, ranges = [], [], [], [], [], []
    drm = end = False
    last = waiting = None
    target = sequence = 0
    for line in _lines(text):
        line = line[:MAX_LINE].strip()
        if not line:
            continue
        if line[0] != "#":
            if waiting is not None:
                streams.append((waiting, line))
            elif len(links) < LONG_PRINT:
                links.append(line)
            waiting, last = None, line
        elif line.startswith("#EXTINF:"):
            m = re.match(r"\s*([0-9]{1,8}(?:\.[0-9]{1,12})?)", line[8:40])
            lengths.append(float(m.group(1)) if m else 0.0)
            if len(lengths) > MAX_HLS_SEGMENTS:
                if cut:
                    break
                raise TooLong("too many segments")
        elif line.startswith("#EXT-X-BYTERANGE:"):  # all segments are parts of one file
            if len(ranges) < LONG_PRINT:
                ranges.append(line[17:60])
        elif line.startswith("#EXT-X-STREAM-INF:"):
            if len(streams) >= MAX_VARIANTS_READ:
                continue
            waiting = _pairs(line[18:])
            if m := re.match(r"([0-9]{1,5})x([0-9]{1,5})", waiting.get("RESOLUTION", ""), re.I):
                sizes.append((int(m.group(1)), int(m.group(2))))
        elif line.startswith(("#EXT-X-TARGETDURATION:", "#EXT-X-MEDIA-SEQUENCE:")):
            value = int(m.group()) if (m := re.search(r"[0-9]{1,18}", line)) else 0
            target, sequence = (value, sequence) if line[7] == "T" else (target, value)
        elif line.startswith("#EXT-X-MEDIA:"):
            if len(sounds) < MAX_VARIANTS_READ and (a := _pairs(line[13:])).get("TYPE") == "AUDIO":
                sounds.append(a)
        elif line.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:", "#EXT-X-FAXS-CM:")):
            drm = drm or line.startswith("#EXT-X-FAXS-CM:") or bool(_DRM_RE.search(line))
        elif line.startswith(("#EXT-X-ENDLIST", "#EXT-X-PLAYLIST-TYPE:VOD")):
            end = True
    if streams:
        return {"kind": "master", "streams": streams, "sounds": sounds, "sizes": sizes, "drm": drm}
    if cut and not lengths:
        raise ValueError("not a playlist")
    count, total = len(lengths), sum(lengths)
    known = bool(end and lengths and not cut)
    duration, live = total if known else None, bool(lengths) and not end and not cut
    if long:
        lengths, known = lengths[:LONG_PRINT], count >= LONG_PRINT
    name = f"{'long' if long else count}:{','.join(map(str, lengths))}" + "|".join(["", *ranges])
    # for a playlist without an end: is it the same a little later?
    later = {"total": total, "name": name, "target": target, "sequence": sequence, "count": count,
             "last": (last or "").partition("?")[0]}
    return {**later, "kind": "media", "duration": duration, "live": live, "drm": drm,
            "print": name if known and not live else None, "pieces": two_of(links), "sizes": []}


def bandwidth(attrs):
    word = attrs.get("BANDWIDTH", "")
    return int(word) if re.fullmatch(r"[0-9]{1,12}", word) else 0


def write_master(facts):
    """The master playlist again, from what :func:`read_hls` took out of it: yt-dlp gets no line of the page."""
    def line(tag, attrs, kept):
        pairs = ((k, attrs[k] if k == "URI" else clean(attrs[k], 120)) for k in kept if attrs.get(k))
        return tag + ",".join(f'{k}="{v}"' if k not in ("BANDWIDTH", "AVERAGE-BANDWIDTH", "RESOLUTION") else f"{k}={v}"
                              for k, v in pairs)
    out = ["#EXTM3U"] + [line("#EXT-X-MEDIA:", a, _KEPT_MEDIA) for a in facts["sounds"]]
    for attrs, link in facts["streams"]:
        out += [line("#EXT-X-STREAM-INF:", attrs, _KEPT_STREAM), link]
    return "\n".join(out) + "\n"


def check_playlist(text):
    """Refuse what makes the expressions of yt-dlp itself run for minutes: a tag inside a line, and long rows
    of capital letters in a tag. No real playlist has either."""
    cost = 0
    for line in _lines(text):
        if line.startswith("#") and "#EXT-X-" in line[1:]:
            raise ValueError("odd playlist")
        if len(line) > 64 and line.startswith(("#EXT-X-KEY:", "#EXT-X-MAP:", "#EXT-X-SESSION-KEY:")):
            cost += sum(len(row) ** 2 for row in re.findall(r"[A-Z0-9-]{64,}", line))
            if cost > 50_000_000:
                raise ValueError("odd playlist")


# ---- DASH ------------------------------------------------------------------------------------


def read_xml(text):
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("entities")
    try:
        return ET.fromstring(text.encode("utf-8", "replace"))
    except ET.ParseError as exc:
        raise ValueError("not XML") from exc


def _local(element):
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


def _namespaced(doc):
    m = re.match(r"(?i)\{([^}]+)\}MPD$", doc.tag)  # as yt-dlp finds it
    return lambda name: f"{{{m.group(1)}}}{name}" if m else name


def _seconds(element, name, parse_duration):
    word = element.get(name)
    if not word:
        return 0
    value = parse_duration(word)
    if value is None or not math.isfinite(value) or value < 0:
        raise ValueError("odd length")
    return value


def _template(text, name_length):
    """Length of one name made from *text*; refuses number formats that would write megabytes."""
    if len(text) > MAX_TEMPLATE:
        raise ValueError("long names")
    for fmt in re.findall(r"\$(?:Number|Time|Bandwidth)%([^$]*)\$", text):
        if not re.fullmatch(r"0?[0-9]{0,2}[a-zA-Z]", fmt):
            raise ValueError("odd names")
    return len(text) + text.count("$RepresentationID$") * name_length


def mpd_segments(doc, parse_duration):
    """How many segments yt-dlp would write out for this manifest, never fewer. Raises ``ValueError`` over the limits
    and for values that cannot be read.

    Same steps as ``InfoExtractor._parse_mpd_periods``: what a ``Period`` says holds for its ``AdaptationSet``
    and ``Representation`` unless they say it again. A name longer than 1000 characters counts more than once.
    """
    q = _namespaced(doc)
    names = [_local(e) for e in doc.iter()]
    if names.count("Period") > MAX_PERIODS or names.count("Representation") > MAX_REPRESENTATIONS:
        raise ValueError("too many streams")

    def read(element, parent):
        info = dict(parent)
        base = element.find(q("BaseURL"))
        if base is not None and len(base.text or "") > MAX_TEMPLATE:
            raise ValueError("long names")
        source = element.find(q("SegmentList"))
        is_list = source is not None
        if not is_list:
            source = element.find(q("SegmentTemplate"))
            if source is None:
                return info
        timeline = source.find(q("SegmentTimeline"))
        rows = [(int(s.get("d")), max(0, int(s.get("r", 0)))) for s in timeline.findall(q("S"))] if timeline is not None else []
        if rows:
            info["rows"], info["ticks"] = sum(1 + r for _d, r in rows), sum(max(0, d) * (1 + r) for d, r in rows)
        if source.get("timescale"):
            info["timescale"] = int(source.get("timescale"))
        if source.get("duration"):
            info["duration"] = float(source.get("duration"))
        if not info["timescale"] > 0 or not 0 < info.get("duration", 1) < math.inf:
            raise ValueError("odd length")
        if is_list:
            info["links"] = len(source.findall(q("SegmentURL"))) or info.get("links", 0)
        else:
            info.update({k: source.get(k) for k in ("media", "initialization") if source.get(k)})
        return info

    read(doc, {"timescale": 1})
    whole = _seconds(doc, "mediaPresentationDuration", parse_duration)
    total = 0.0
    for period in doc.findall(q("Period")):
        length = _seconds(period, "duration", parse_duration) or whole
        learned = 0.0  # without a length yt-dlp takes the one of the first stream
        top = read(period, {"timescale": 1})
        for group in period.findall(q("AdaptationSet")):
            middle = read(group, top)
            for stream in group.findall(q("Representation")):
                info = read(stream, middle)
                name = len(stream.get("id") or group.get("id") or "")
                if name > 2048:
                    raise ValueError("long names")
                size = max(_template(info.get("media", ""), name), _template(info.get("initialization", ""), name))
                step = info.get("duration", 0) / info["timescale"]
                count = max(info.get("rows", 0), info.get("links", 0))
                if not info.get("rows") and step:
                    count = max(count, (length or learned) / step)
                total += (count + 1) * max(1, size / 1000)
                if total > MAX_SEGMENTS + MAX_REPRESENTATIONS:
                    raise ValueError("too many segments")
                learned = max(learned, info.get("ticks", 0) / info["timescale"], info.get("links", 0) * step)
    return int(total)


def read_dash(doc):
    """Facts of a manifest that :func:`mpd_segments` has let through."""
    q = _namespaced(doc)
    length = iso_duration(doc.get("mediaPresentationDuration"))
    length = length or sum(iso_duration(p.get("duration")) or 0 for p in doc.findall(q("Period"))) or None
    sizes, drm, segments = [], False, 0
    for e in doc.iter():
        name = _local(e)
        drm = drm or name == "ContentProtection"
        segments += name in ("S", "SegmentURL")
        side = [e.get(k) or "" for k in ("width", "height")] if name in ("Representation", "AdaptationSet") else []
        if side and all(re.fullmatch(r"[0-9]{1,5}", s) for s in side):
            sizes.append((int(side[0]), int(side[1])))
    return {"duration": length, "live": doc.get("type") == "dynamic", "drm": drm, "sizes": sizes,
            "print": f"{length}|{sorted(sizes)}|{segments}"}


# ---- MP4 and WebM ----------------------------------------------------------------------------


def read_mp4(read, size):
    """Walks over the boxes to ``moov``. *read(offset, length)* -> bytes; at most 5 calls."""
    facts, calls, data, start = {"sizes": []}, 0, b"", 0

    def need(offset, n):
        nonlocal calls, data, start
        if not (start <= offset and offset + n <= start + len(data)):
            if calls >= 5:
                raise EOFError
            calls += 1
            data, start = read(offset, HEAD) or b"", offset
            if len(data) < n:
                raise EOFError
        return data[offset - start:offset - start + n]

    def box(offset):
        n, name = struct.unpack(">I4s", need(offset, 8))
        if n == 1:
            return struct.unpack(">Q", need(offset + 8, 8))[0], name, 16
        return n or (size or 0) - offset, name, 8

    def moov(offset, stop):
        scale = 0
        for _ in range(40):
            if offset + 8 > stop:
                return
            n, name, head = box(offset)
            if n < head:
                return
            body = offset + head
            if name == b"mvhd":
                v = need(body, 32)
                scale, length = struct.unpack(">IQ", v[20:32]) if v[0] == 1 else struct.unpack(">II", v[12:20])
                if scale and length and length not in (0xFFFFFFFF, 2**64 - 1):
                    facts["duration"] = length / scale
            elif name == b"mvex" and not facts.get("duration"):
                _n, inner, h = box(body)
                if inner == b"mehd" and scale:
                    v = need(body + h, 12)
                    facts["duration"] = (struct.unpack(">Q", v[4:12]) if v[0] else struct.unpack(">I", v[4:8]))[0] / scale
            elif name == b"trak":
                k, inner, h = box(body)
                if inner == b"tkhd" and 84 <= k <= 200:
                    w, hh = struct.unpack(">II", need(body + h, k - h)[-8:])
                    if w >> 16 and hh >> 16:
                        facts["sizes"].append((w >> 16, hh >> 16))
            if facts.get("duration") and facts["sizes"]:
                return
            offset += n

    try:
        pos = 0
        for _ in range(60):
            n, name, head = box(pos)
            if n < head:
                break
            if name == b"moov":
                moov(pos + head, pos + n)
                break
            pos += n
            if size and pos >= size:
                break
    except (EOFError, struct.error, OSError):
        pass
    return facts


def _webm_part(head, name, size):
    """Where the element is, not where the index at the start of the file mentions it."""
    for m in re.finditer(re.escape(name), head):
        if head[m.start() - 3:m.start()] != b"\x53\xab\x84":
            return head[m.start():m.start() + size]
    return b""


def read_webm(head):
    """Length and frame size from the first 64 KB, searched as bytes: enough for a header."""
    facts = {"sizes": []}
    try:
        if info := _webm_part(head, b"\x15\x49\xa9\x66", 1024):
            s, d = info.find(b"\x2a\xd7\xb1"), info.find(b"\x44\x89")
            scale = int.from_bytes(info[s + 4:s + 4 + (info[s + 3] & 0x7F)], "big") if s > 0 else 1_000_000
            if d > 0 and info[d + 2] in (0x84, 0x88):
                kind, n = (">f", 4) if info[d + 2] == 0x84 else (">d", 8)
                value = struct.unpack(kind, info[d + 3:d + 3 + n])[0]
                facts["duration"] = value * scale / 1e9 if 0 < value < 1e15 else None
        tracks = _webm_part(head, b"\x16\x54\xae\x6b", 8192)
        if m := re.search(rb"\xb0(?:\x81(.)|\x82(..))\xba(?:\x81(.)|\x82(..))", tracks, re.DOTALL):
            facts["sizes"] = [tuple(int.from_bytes(x or y, "big") for x, y in (m.group(1, 2), m.group(3, 4)))]
    except (IndexError, struct.error, OverflowError):
        pass
    return facts
