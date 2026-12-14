"""Recognise the platform of a link (pure, no I/O, no Qt).

* :data:`POPULAR` - the well-known platforms that download without trouble (anonymously or with a
  cookies file), in display order (About page, download hints).
* :data:`OTHERS` - recognised by :func:`detect` but not advertised: they failed in the 1.0.2 platform
  matrix for reasons the app cannot fix (Bilibili: CDN 403 from Vietnam; Zing MP3: "VIP only").
* :func:`detect` - ``url -> Platform | None`` by host name. Subdomains (``www.``, ``m.``,
  ``music.``, ``vt.``...) are ignored; short-link hosts (``youtu.be``, ``fb.watch``, ``b23.tv``...)
  map to their platform. Unknown hosts give ``None`` - the link may still work, yt-dlp knows
  far more sites than this list.

``Platform.name`` is the brand name and is never translated. ``needs_login_hint`` marks platforms
that often refuse anonymous downloads (the UI may suggest a cookies file up front).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Platform:
    key: str
    name: str
    domains: tuple[str, ...]
    needs_login_hint: bool


_PINTEREST_TLDS = (
    "com", "at", "ca", "ch", "cl", "co", "co.kr", "co.uk", "com.au", "com.mx", "com.vn", "de", "dk",
    "es", "fr", "ie", "it", "jp", "kr", "mx", "nl", "nz", "ph", "pt", "se", "uk",
)

POPULAR: tuple[Platform, ...] = (
    Platform("youtube", "YouTube", ("youtube.com", "youtu.be", "youtube-nocookie.com"), False),
    Platform("facebook", "Facebook", ("facebook.com", "fb.watch", "fb.com"), True),
    Platform("instagram", "Instagram", ("instagram.com", "instagr.am"), True),
    Platform("threads", "Threads", ("threads.com", "threads.net"), False),
    Platform("tiktok", "TikTok", ("tiktok.com",), False),
    Platform("x", "X (Twitter)", ("x.com", "twitter.com"), False),
    Platform("reddit", "Reddit", ("reddit.com", "redd.it"), True),
    Platform("vimeo", "Vimeo", ("vimeo.com",), True),
    Platform("dailymotion", "Dailymotion", ("dailymotion.com", "dai.ly"), False),
    Platform("soundcloud", "SoundCloud", ("soundcloud.com",), False),
    Platform("twitch", "Twitch", ("twitch.tv",), False),
    Platform("pinterest", "Pinterest", ("pin.it", *(f"pinterest.{t}" for t in _PINTEREST_TLDS)), False),
    Platform("bluesky", "Bluesky", ("bsky.app",), False),
    Platform("linkedin", "LinkedIn", ("linkedin.com", "lnkd.in"), True),
    Platform("douyin", "Douyin", ("douyin.com", "iesdouyin.com"), True),
)

OTHERS: tuple[Platform, ...] = (
    Platform("bilibili", "Bilibili", ("bilibili.com", "b23.tv", "bilibili.tv"), False),
    Platform("zingmp3", "Zing MP3", ("zingmp3.vn", "mp3.zing.vn"), True),
)

_ALL: tuple[Platform, ...] = POPULAR + OTHERS
_BY_DOMAIN: dict[str, Platform] = {d: p for p in _ALL for d in p.domains}
_BY_KEY: dict[str, Platform] = {p.key: p for p in _ALL}


def by_key(key: str) -> Platform | None:
    """Platform with this ``key`` (``"youtube"``...), or ``None``."""
    return _BY_KEY.get(key)


_OTHER_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(?!\d)", re.IGNORECASE)  # "mailto:", not "host:443"


def _host(url: str) -> str:
    text = url.strip()
    if "://" not in text:
        if _OTHER_SCHEME.match(text):
            return ""
        # "youtu.be/abc" or "//youtu.be/abc": treat as a host without scheme
        text = "//" + text.lstrip("/")
    parts = urlsplit(text)
    if parts.scheme and parts.scheme.lower() not in ("http", "https"):
        return ""
    host = (parts.hostname or "").rstrip(".").lower()
    return host


def detect(url: str) -> Platform | None:
    """Platform of *url* by host name (``www.``/``m.``/other subdomains ignored); ``None`` if unknown.

    Never raises: junk input (``None``, numbers, malformed links) gives ``None``.
    """
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        host = _host(url)
    except (ValueError, TypeError):
        return None
    if not host or "." not in host:
        return None
    labels = host.split(".")
    # longest suffix first: "mp3.zing.vn" before "zing.vn", "m.youtube.com" -> "youtube.com"
    for i in range(len(labels) - 1):
        hit = _BY_DOMAIN.get(".".join(labels[i:]))
        if hit is not None:
            return hit
    return None


__all__ = ["OTHERS", "POPULAR", "Platform", "by_key", "detect"]
