"""yt-dlp extractor plugin: videos from Threads posts (threads.com / threads.net).

Shipped with Multimedia Auto Tool and loaded with ``yt-dlp --plugin-dirs <resources>/ytdlp_plugins``
(yt-dlp looks for ``<dir>/<package>/yt_dlp_plugins/extractor/*.py``). yt-dlp itself has no Threads
extractor; if a future yt-dlp release adds one, :meth:`MatThreadsIE.suitable` steps aside so the
official extractor is used instead.

How it works: a post page requested like a normal browser (yt-dlp's default headers) embeds the
post data in ``<script type="application/json">`` blocks. The post is the object whose ``code`` is
the URL shortcode. Formats come from ``video_versions`` (progressive MP4) and, when present,
``video_dash_manifest`` (separate video/audio streams, often a higher resolution).

* one video        -> one video entry
* carousel         -> playlist of the video items only (images are skipped)
* no video at all  -> ``ExtractorError("This Threads post has no video", expected=True)``

The module-level helpers are pure (no network, no yt-dlp calls) so they can be unit-tested.
"""

import json
import re

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError

NO_VIDEO_MESSAGE = "This Threads post has no video"
NOT_FOUND_MESSAGE = "This Threads post does not exist or is not public (it may have been deleted)"
PAGE_CHANGED_MESSAGE = "Unable to extract Threads post data (page format changed)"

MEDIA_IMAGE = 1
MEDIA_VIDEO = 2
MEDIA_CAROUSEL = 8

TITLE_MAX = 80
_JSON_SCRIPT_RE = re.compile(r'<script\b[^>]*\btype="application/json"[^>]*>(.*?)</script>', re.S | re.I)
_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<d>\d+(?:\.\d+)?)D)?(?:T(?:(?P<h>\d+(?:\.\d+)?)H)?(?:(?P<m>\d+(?:\.\d+)?)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)
_MPD_DURATION_RE = re.compile(r'\bmediaPresentationDuration="([^"]+)"')


# ---- pure helpers ----------------------------------------------------------------------------


def json_blobs(webpage, needle=None):
    """Parsed ``<script type="application/json">`` blocks of *webpage* (bad JSON is skipped).

    With *needle*, only blocks whose raw text contains it are parsed (cheap pre-filter).
    """
    out = []
    for raw in _JSON_SCRIPT_RE.findall(webpage or ""):
        if needle and needle not in raw:
            continue
        try:
            out.append(json.loads(raw))
        except ValueError:
            continue
    return out


def _looks_like_post(obj):
    return isinstance(obj, dict) and isinstance(obj.get("code"), str) and (
        "media_type" in obj or "video_versions" in obj or "carousel_media" in obj
    )


def find_post(blobs, code):
    """The media post whose ``code`` is *code*, or ``None``.

    The page also holds other posts (recommendations) that may quote or repost this one; a copy
    nested inside another post is only used when the post appears nowhere on its own. Among
    several top-level copies, the first one that carries video wins (then simply the first).
    """
    top, nested_copy = None, None
    stack = [(obj, False) for obj in reversed(blobs or [])]
    while stack:
        obj, nested = stack.pop()
        if isinstance(obj, dict):
            if _looks_like_post(obj):
                if obj["code"] == code:
                    if not nested:
                        if _carries_video(obj):
                            return obj
                        top = top or obj
                    else:
                        nested_copy = nested_copy or obj
                    continue
                nested = True  # everything below belongs to another post
            stack.extend((v, nested) for v in reversed(list(obj.values())))
        elif isinstance(obj, list):
            stack.extend((v, nested) for v in reversed(obj))
    return top or nested_copy


def _carries_video(post):
    carousel = post.get("carousel_media")
    items = carousel if isinstance(carousel, list) and carousel else [post]
    return any(isinstance(i, dict) and has_video(i) for i in items)


def is_carousel(post):
    """Only a non-empty ``carousel_media`` list makes a carousel (``[]`` / ``None`` = single media)."""
    carousel = post.get("carousel_media")
    return isinstance(carousel, list) and bool(carousel)


def _dict(value):
    return value if isinstance(value, dict) else {}


def _int(value):
    try:
        return int(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def caption_text(post):
    """Full caption of *post* ('' when there is none)."""
    text = _dict(post.get("caption")).get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    fragments = _dict(_dict(post.get("text_post_app_info")).get("text_fragments")).get("fragments")
    parts = [f.get("plaintext") for f in fragments or [] if isinstance(f, dict) and isinstance(f.get("plaintext"), str)]
    return "".join(parts).strip()


def username(post):
    name = _dict(post.get("user")).get("username")
    return name if isinstance(name, str) else ""


def make_title(post, limit=TITLE_MAX):
    """First non-empty caption line, shortened to *limit* characters; else ``Threads post by @user``."""
    for line in caption_text(post).splitlines():
        line = " ".join(line.split())
        if line:
            if len(line) > limit:
                line = line[: limit - 1].rstrip() + "…"
            return line
    user = username(post)
    return f"Threads post by @{user}" if user else "Threads post"


def iso_duration(value):
    """``PT38.21S`` -> 38.21 (None when unparseable)."""
    m = _ISO_DURATION_RE.match((value or "").strip())
    if not m or not any(m.groupdict().values()):
        return None
    d, h, mi, s = (float(m.group(k) or 0) for k in ("d", "h", "m", "s"))
    return d * 86400 + h * 3600 + mi * 60 + s


def has_video(item):
    return bool(item.get("video_versions")) or bool(item.get("video_dash_manifest"))


def video_items(post):
    """``[(position, item)]`` of the media items with video; position is 1-based in the carousel."""
    if is_carousel(post):
        carousel = post["carousel_media"]
        return [(i, item) for i, item in enumerate(carousel, 1) if isinstance(item, dict) and has_video(item)]
    return [(1, post)] if has_video(post) else []


def progressive_formats(item, has_audio=None):
    """Formats from ``video_versions`` (duplicate URLs dropped)."""
    formats, seen = [], set()
    for v in item.get("video_versions") or []:
        if not isinstance(v, dict):
            continue
        url = v.get("url")
        if not isinstance(url, str) or not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        f = {
            "format_id": f"mp4-{v.get('type')}" if v.get("type") is not None else f"mp4-{len(formats)}",
            "url": url,
            "ext": "mp4",
            "width": _int(v.get("width")),
            "height": _int(v.get("height")),
        }
        if has_audio is False:
            f["acodec"] = "none"
        formats.append(f)
    return formats


def thumbnails(item):
    out = []
    for c in _dict(item.get("image_versions2")).get("candidates") or []:
        if isinstance(c, dict) and isinstance(c.get("url"), str):
            out.append({"url": c["url"], "width": _int(c.get("width")), "height": _int(c.get("height"))})
    return out


def _entry(item, post, video_id, title, mpd_parser):
    has_audio = item.get("has_audio", post.get("has_audio"))
    formats = progressive_formats(item, has_audio if isinstance(has_audio, bool) else None)
    manifest = item.get("video_dash_manifest")
    duration = None
    if isinstance(manifest, str) and manifest.strip():
        m = _MPD_DURATION_RE.search(manifest)
        duration = iso_duration(m.group(1)) if m else None
        if mpd_parser is not None:
            formats.extend(mpd_parser(manifest, video_id) or [])
    entry = {
        "id": video_id,
        "title": title,
        "formats": formats,
        "thumbnails": thumbnails(item) or thumbnails(post),
        "duration": duration,
        "width": _int(item.get("original_width")),
        "height": _int(item.get("original_height")),
    }
    return {k: v for k, v in entry.items() if v is not None}


def build_info(post, code, webpage_url, mpd_parser=None):
    """yt-dlp info dict for *post*: one video, or a playlist of the carousel videos.

    *mpd_parser(manifest_xml, video_id) -> list[format]* adds the DASH formats (optional).
    Raises :class:`ExtractorError` (expected) when the post has no video.
    """
    items = video_items(post)
    if not items:
        raise ExtractorError(NO_VIDEO_MESSAGE, expected=True, video_id=code)

    user = username(post)
    user_obj = _dict(post.get("user"))
    user_id = user_obj.get("pk") or user_obj.get("id")
    title = make_title(post)
    common = {
        "description": caption_text(post) or None,
        "uploader": user or None,
        "uploader_id": str(user_id) if user_id else None,
        "uploader_url": f"https://www.threads.com/@{user}" if user else None,
        "channel": user or None,
        "channel_id": str(user_id) if user_id else None,
        "timestamp": _int(post.get("taken_at")),
        "like_count": _int(post.get("like_count")),
        "webpage_url": webpage_url,
    }
    common = {k: v for k, v in common.items() if v is not None}

    if not is_carousel(post):
        info = _entry(items[0][1], post, code, title, mpd_parser)
        info.update(common)
        info["display_id"] = str(post.get("pk") or code)
        return info

    entries = []
    for n, (pos, item) in enumerate(items, 1):
        # keep "title (n/m)" within TITLE_MAX: file names are cut at 80 characters
        suffix = f" ({n} of {len(items)})" if len(items) > 1 else ""  # no "/": not allowed in file names
        item_title = make_title(post, TITLE_MAX - len(suffix)) + suffix
        e = _entry(item, post, f"{code}-{pos}", item_title, mpd_parser)
        e.update(common)
        entries.append(e)
    if len(entries) == 1:  # carousel with a single video among images: just that video
        return entries[0]
    return {
        "_type": "playlist",
        "id": code,
        "title": title,
        "entries": entries,
        **{k: v for k, v in common.items() if k != "webpage_url"},
    }


def canonical_url(code, user=None):
    return f"https://www.threads.com/@{user}/post/{code}" if user else f"https://www.threads.com/t/{code}"


def _official_threads_ie_present():
    """True when this yt-dlp has its own Threads extractor (then this plugin steps aside)."""
    try:
        from yt_dlp.extractor import extractors
    except Exception:  # noqa: BLE001
        return False
    for name in dir(extractors):
        if name.endswith("IE") and name.lower().startswith("threads"):
            return True
    return False


# ---- extractor -------------------------------------------------------------------------------


class MatThreadsIE(InfoExtractor):
    IE_NAME = "mat:threads"
    IE_DESC = "Threads posts with video (Multimedia Auto Tool plugin)"
    _VALID_URL = (
        r"(?i)https?://(?:www\.)?threads\.(?:com|net)/"
        r"(?:@(?P<user>[\w.]+)/post|t)/(?P<id>[A-Za-z0-9_-]+)"
    )
    _official_present = None

    @classmethod
    def suitable(cls, url):
        if cls._official_present is None:
            cls._official_present = _official_threads_ie_present()
        return not cls._official_present and super().suitable(url)

    def _parse_dash(self, manifest, video_id):
        try:
            return self._parse_mpd_formats(self._parse_xml(manifest, video_id), mpd_id="dash")
        except Exception as exc:  # noqa: BLE001 - progressive formats still work
            self.report_warning(f"Cannot parse the DASH manifest: {exc}", video_id)
            return []

    def _real_extract(self, url):
        mobj = self._match_valid_url(url)
        code, user = mobj.group("id"), mobj.group("user")
        page_url = canonical_url(code, user)
        webpage, urlh = self._download_webpage_handle(page_url, code, expected_status=404)
        final_url = getattr(urlh, "url", "") or ""

        try:
            return self._mat_extract_post(webpage, final_url, code, user)
        except (TypeError, AttributeError, KeyError, ValueError, IndexError) as exc:
            # unexpected JSON shapes: say so plainly instead of a "please report" traceback
            raise ExtractorError(PAGE_CHANGED_MESSAGE, expected=True, cause=exc, video_id=code) from exc

    def _mat_extract_post(self, webpage, final_url, code, user):
        post = find_post(json_blobs(webpage, needle=code), code)
        if post is None:
            if "/login" in final_url:  # redirected to the sign-in page
                self.raise_login_required("Threads asks to sign in to see this post", method="cookies")
            # 404 page, deleted post, or a private profile seen without cookies
            raise ExtractorError(NOT_FOUND_MESSAGE, expected=True, video_id=code)
        if _dict(post.get("text_post_app_info")).get("is_post_unavailable"):
            raise ExtractorError(NOT_FOUND_MESSAGE, expected=True, video_id=code)

        return build_info(post, code, canonical_url(code, username(post) or user), self._parse_dash)
