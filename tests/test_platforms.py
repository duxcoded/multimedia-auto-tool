"""mat.core.platforms: recognise the platform of a link by host name."""

from __future__ import annotations

import dataclasses

import pytest

from mat.core import platforms
from mat.core.platforms import OTHERS, POPULAR, Platform, detect

DISPLAY_ORDER = [
    "YouTube", "Facebook", "Instagram", "Threads", "TikTok", "X (Twitter)", "Reddit", "Vimeo",
    "Dailymotion", "SoundCloud", "Twitch", "Pinterest", "Bluesky", "LinkedIn", "Douyin",
]


def test_popular_order_and_names() -> None:
    assert [p.name for p in POPULAR] == DISPLAY_ORDER


def test_failing_platforms_are_not_advertised() -> None:
    # 1.0.2 platform matrix: Bilibili (CDN 403) and Zing MP3 (VIP only) fail without login
    assert {p.key for p in POPULAR}.isdisjoint({"bilibili", "zingmp3"})
    assert {p.key for p in OTHERS} == {"bilibili", "zingmp3"}


def test_login_hints() -> None:
    hinted = {p.key for p in POPULAR if p.needs_login_hint}
    assert {"instagram", "vimeo", "douyin", "facebook", "reddit"} <= hinted  # reddit: QA n10
    assert "youtube" not in hinted and "threads" not in hinted


def test_popular_is_well_formed() -> None:
    every = POPULAR + OTHERS
    keys = [p.key for p in every]
    assert len(keys) == len(set(keys))
    all_domains = [d for p in every for d in p.domains]
    assert len(all_domains) == len(set(all_domains)), "a domain belongs to two platforms"
    for p in every:
        assert isinstance(p, Platform) and p.domains and isinstance(p.needs_login_hint, bool)
        assert all(d == d.lower() and not d.startswith(("www.", "http")) for d in p.domains)
        assert platforms.by_key(p.key) is p
    assert platforms.by_key("nope") is None


def test_platform_is_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        POPULAR[0].name = "x"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://www.youtube.com/watch?v=dM9oozHmNPc", "youtube"),
        ("https://m.youtube.com/watch?v=1", "youtube"),
        ("https://music.youtube.com/watch?v=1&list=2", "youtube"),
        ("https://youtu.be/dM9oozHmNPc?t=3", "youtube"),
        ("https://www.youtube-nocookie.com/embed/x", "youtube"),
        ("https://www.facebook.com/reel/999999999999999", "facebook"),
        ("https://m.facebook.com/watch/?v=1", "facebook"),
        ("https://fb.watch/abcDEF/", "facebook"),
        ("https://www.instagram.com/reel/Cx/", "instagram"),
        ("https://www.threads.com/@lacasaigon.vn/post/DguR8MeEh5p/media?xmt=AQF0", "threads"),
        ("https://threads.net/t/DguR8MeEh5p", "threads"),
        ("https://www.tiktok.com/@u/video/123", "tiktok"),
        ("https://vt.tiktok.com/ZSabc/", "tiktok"),
        ("https://vm.tiktok.com/ZMabc/", "tiktok"),
        ("https://x.com/u/status/1", "x"),
        ("https://twitter.com/u/status/1", "x"),
        ("https://mobile.twitter.com/u/status/1", "x"),
        ("https://www.reddit.com/r/videos/comments/abc/", "reddit"),
        ("https://old.reddit.com/r/x", "reddit"),
        ("https://redd.it/abc", "reddit"),
        ("https://www.bilibili.com/video/BV1xx", "bilibili"),
        ("https://b23.tv/abc", "bilibili"),
        ("https://vimeo.com/123", "vimeo"),
        ("https://player.vimeo.com/video/123", "vimeo"),
        ("https://www.dailymotion.com/video/x8", "dailymotion"),
        ("https://dai.ly/x8", "dailymotion"),
        ("https://soundcloud.com/a/b", "soundcloud"),
        ("https://on.soundcloud.com/abc", "soundcloud"),
        ("https://www.twitch.tv/videos/1", "twitch"),
        ("https://clips.twitch.tv/abc", "twitch"),
        ("https://www.pinterest.com/pin/1/", "pinterest"),
        ("https://pin.it/abc", "pinterest"),
        ("https://www.pinterest.co.uk/pin/1/", "pinterest"),
        ("https://bsky.app/profile/a.bsky.social/post/3k", "bluesky"),
        ("https://www.linkedin.com/posts/x", "linkedin"),
        ("https://www.douyin.com/video/1", "douyin"),
        ("https://v.douyin.com/abc/", "douyin"),
        ("https://zingmp3.vn/bai-hat/x.html", "zingmp3"),
        ("https://mp3.zing.vn/bai-hat/x.html", "zingmp3"),
    ],
)
def test_detect_known(url: str, key: str) -> None:
    p = detect(url)
    assert p is not None and p.key == key


@pytest.mark.parametrize(
    "url",
    [
        "WWW.YOUTUBE.COM/watch?v=1",  # no scheme, upper case
        "youtu.be/abc",
        "  https://youtu.be/abc  ",
        "https://youtube.com./watch?v=1",  # trailing dot
        "https://user:pw@www.youtube.com:443/watch?v=1",
        "//youtu.be/abc",
    ],
)
def test_detect_tolerates_odd_but_valid_forms(url: str) -> None:
    p = detect(url)
    assert p is not None and p.key == "youtube"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/video.mp4",
        "https://notyoutube.com/watch?v=1",
        "https://youtube.com.evil.example/watch",
        "https://news.zing.vn/x",  # zing.vn news, not Zing MP3
        "https://fakex.com/u/status/1",
        "ftp://youtube.com/a",
        "file:///C:/videos/a.mp4",
        "mailto:someone@youtube.com",
        "not a link",
        "localhost",
        "https://",
        "http://[::1/",  # malformed IPv6 -> ValueError inside urlsplit
        "http://[::1]/x",
        "",
        "   ",
    ],
)
def test_detect_unknown_or_junk_is_none(url: str) -> None:
    assert detect(url) is None


@pytest.mark.parametrize("junk", [None, 42, 3.5, b"https://youtu.be/x", ["https://youtu.be/x"], object()])
def test_detect_never_raises_on_non_strings(junk) -> None:
    assert detect(junk) is None  # type: ignore[arg-type]
