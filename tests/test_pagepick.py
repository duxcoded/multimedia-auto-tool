"""Videos of a web page: when to scan, what is found, in which order, how it is downloaded (mat.core.pagepick)."""

from __future__ import annotations

import base64
import dataclasses
import importlib
import random
import re
import sys
import time
import types
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from mat.core import errors
from mat.core import pagepick as pp
from mat.core.adhosts import AD_HOSTS, is_ad_host

PAGE = "https://films.example/watch/7"
YT = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
UNSUPPORTED = f"ERROR: [generic] Unsupported URL: {PAGE}"
DRM = "ERROR: [html5] This video is DRM protected"
RUN = "0123456789abcdef" * 2


def key(n: int = 1, strict: str = "n") -> str:
    return f"v1-{n:012x}-{n:012x}-{strict}-{n:012x}-5400000"


def raw(n: int = 1, **kw: Any) -> dict:
    """One ``mat_pick`` of the plugin."""
    return {"key": key(n), "kind": "hls", "title": f"Film {n}", "host": "cdn.films.example", "frame_host": "films.example",
            "file": f"f{n}.m3u8", "duration": 5400.0, "width": 1920, "height": 1080, "size": None, "live": False, "drm": False,
            "twin": False, "many": False, "failed": False, "known": False, "ie": None, "image": None, **kw}


def scan_json(*picks: Any, complete: Any = True, blocked: Any = 0, images: Any = ()) -> dict:
    return {"_type": "playlist", "mat_scan": {"v": 1, "complete": complete, "blocked": blocked}, "mat_images": list(images),
            "entries": [{"_type": "url", "mat_pick": p} for p in picks]}


def scan(*picks: Any, **kw: Any) -> pp.Scan:
    return pp.read_scan(scan_json(*picks, **kw))


def generic(**kw: Any) -> dict:
    return {"id": "7", "title": "Clip", "extractor_key": "Generic", "webpage_url": PAGE, "duration": 15.5,
            "formats": [{"url": "https://films.example/ad.mp4"}], **kw}


def generic_list(n: int, **kw: Any) -> dict:
    return {"_type": "playlist", "id": "7", "extractor_key": "Generic", "webpage_url": PAGE,
            "entries": [{"id": f"7-{i}"} for i in range(n)], **kw}


def youtube(**kw: Any) -> dict:
    return {"id": "aqz-KE-bpKQ", "title": "Trailer", "extractor_key": "Youtube", "webpage_url": YT, "duration": 600,
            "formats": [{"width": 3840, "height": 2160, "vcodec": "av01"}, {"width": 9999, "height": 9999, "vcodec": "none"}], **kw}


def soundcloud(n: int = 6, **kw: Any) -> dict:
    return {"_type": "playlist", "id": "1", "title": "Set", "extractor_key": "SoundcloudPlaylist",
            "webpage_url": "https://api.soundcloud.com/playlists/1", "entries": [{"id": str(i)} for i in range(n)], **kw}


# ---- when to scan ----------------------------------------------------------------------------

M3U8 = "https://films.example/live/stream"


@pytest.mark.parametrize(("link", "data", "error", "platform", "expected"), [
    ("https://www.youtube.com/watch?v=x", youtube(), "", True, (False, "")),
    ("https://films.example/a.m3u8?token=1", generic(), "", False, (False, "")),
    ("https://films.example/a.MP4", None, UNSUPPORTED, False, (False, "")),
    (PAGE, generic(direct=True), "", False, (False, "")),
    (M3U8, generic(webpage_url=M3U8, formats=[{"url": M3U8}]), "", False, (False, "")),
    (M3U8, generic(webpage_url=M3U8, formats=[{"url": "https://x/1", "manifest_url": M3U8}] * 2), "", False, (False, "")),
    ("https://films.example/go", generic(webpage_url=M3U8, formats=[{"url": M3U8}]), "", False, (False, "")),  # redirected
    (M3U8, generic(webpage_url=M3U8, formats=[{"url": M3U8}, {"url": "https://x/1"}]), "", False, (True, "")),
    (PAGE, generic(formats=[]), "", False, (True, "")),
    (PAGE, None, UNSUPPORTED, False, (True, "")),
    (PAGE, generic(), "", False, (True, "")),
    (PAGE, generic(extractor_key="HTML5MediaEmbed"), "", False, (True, "")),
    (PAGE, generic_list(2), "", False, (True, "")),
    (PAGE, None, DRM, False, (True, "")),
    (PAGE, None, "ERROR: [generic] This video is DRM protected", False, (True, "")),
    (PAGE, None, "ERROR: [vimeo] 1: This video is DRM protected", False, (False, "")),
    (PAGE, youtube(webpage_url="https://m.films.example/v/1", extractor_key="Films"), "", False, (False, "")),
    (PAGE, youtube(), "", False, (True, "Youtube:aqz-KE-bpKQ")),
    (PAGE, soundcloud(), "", False, (True, "")),
    *[(PAGE, None, f"ERROR: [generic] Unable to download webpage: {why}", False, (False, "")) for why in (
        "HTTP Error 403: Forbidden", "HTTP Error 404: Not Found", "timed out", "<urlopen error getaddrinfo failed>")],
    (PAGE, None, "ERROR: [films] 1: Login required", False, (False, "")),
    (PAGE, None, "WARNING: Unsupported URL in the title", False, (False, "")),
    ("ftp://films.example/watch", None, UNSUPPORTED, False, (False, "")),
    ("https://[::1/broken", None, UNSUPPORTED, False, (False, "")),
])
def test_needs_scan(link: str, data: dict | None, error: str, platform: bool, expected: tuple[bool, str]) -> None:
    assert pp.needs_scan(link, data, error, platform) == expected


@pytest.mark.parametrize(("link", "expected"), [
    ("https://www.youtube.com/x", "youtube.com"), ("https://a.b.bbc.co.uk/", "bbc.co.uk"), ("https://phim.com.vn/", "phim.com.vn"),
    ("https://www.phim.com.vn/", "phim.com.vn"), ("http://127.0.0.1:8/", "127.0.0.1"), ("http://[::1]/", "::1"),
    ("http://nas/", "nas"), ("https://[broken", ""),
])
def test_site(link: str, expected: str) -> None:
    assert pp.site(link) == expected


@pytest.mark.parametrize("known", ["Youtube:a;run=1", "Youtube:a,Vimeo:1", "Youtube:a\\", "Youtube:a=1", "Youtube:" + "a" * 101,
                                   "Youtube:", ":a", "Youtube", "Youtube:a\n", "Youtube:é", "a b:c"])
def test_known_cannot_add_arguments(known: str) -> None:
    assert pp.extractor_args(RUN, known=known) == ["--extractor-args", f"matpage:run={RUN}"]
    assert pp.extractor_args(RUN, known="Youtube:aqz-KE_bpKQ")[1] == f"matpage:run={RUN};known=Youtube:aqz-KE_bpKQ"


# ---- what the plugin says is checked again -------------------------------------------------------


def test_title_is_cleaned_again() -> None:
    (f,) = scan(raw(title="  A\nMATFILE|C:\\x\t\u202egnp\u200b \x1b[1mfilm\x07  " + "z" * 999, file="a\r\nb" * 99)).found
    assert f.pick.title.startswith("A MATFILE|C:\\x gnp [1mfilm z") and len(f.pick.title) == 300
    assert f.pick.file.isprintable() and len(f.pick.file) == 80


@pytest.mark.parametrize(("name", "bad"), [
    *[("duration", v) for v in (0, -1, 172_801, float("inf"), float("nan"), "15", True)],
    *[("width", v) for v in (0, 16_385, -1, "1", True)], *[("height", v) for v in (0, 16_385)],
    *[("size", v) for v in (0, (1 << 50) + 1, None)], *[("image", v) for v in (-1, 1, True, "0", None, 0.0)],
])
def test_numbers_outside_their_limits_are_unknown(name: str, bad: Any) -> None:
    picture = base64.b64encode(b"\xff\xd8\xffjpeg").decode()
    (f,) = scan(raw(**{name: bad}), images=[picture]).found
    assert getattr(f.pick, name) is None
    assert scan(raw(image=0), images=[picture]).found[0].pick.image == b"\xff\xd8\xffjpeg"


@pytest.mark.parametrize("bad", [
    raw(key="v1-x"), raw(key=key() + "\n"), raw(key=None), raw(key=f"{key()}:https://x/"), raw(kind="exe"), raw(kind=["hls"]), None, 7, []])
def test_damaged_items_are_dropped(bad: Any) -> None:
    assert [f.pick.key for f in scan(bad, raw(2)).found] == [key(2)]


def test_odd_answers_are_no_crash() -> None:
    for data in (None, [], {}, {"mat_scan": 1}, {"entries": [{"mat_pick": raw()}]}):
        assert pp.read_scan(data).code == "?"
    s = pp.read_scan({"mat_scan": {}, "entries": 5, "mat_images": {}})
    assert (s.found, s.complete, s.blocked, s.code) == ((), False, 1, "")
    assert scan(complete="yes").complete is False and scan(blocked="0").blocked == 1 and scan(blocked=True).blocked == 1
    assert scan(raw(host="a b", frame_host="ex\u00e4mple.com")).found[0].pick.host == ""


def test_limits_of_the_list_and_pictures() -> None:
    assert len(scan(*(raw(i) for i in range(1, 50))).found) == 30
    big, half = (base64.b64encode(bytes(n)).decode() for n in (512 * 1024 + 1, 512 * 1024))
    picks = [raw(i + 1, image=i) for i in range(9)]
    got = [f.pick.image for f in scan(*picks, images=[big, "%%", *[half] * 7]).found]
    assert [x is not None for x in got] == [False, False, *[True] * 6, False]  # 8 pictures, 3 MB together


def test_the_same_key_twice_is_locked() -> None:
    assert [pp.lock(f.pick) for f in scan(raw(1), raw(1), raw(2)).found] == ["twin", "twin", ""]


# ---- links for a dedicated extractor ---------------------------------------------------------------


@pytest.mark.parametrize("bad", [
    "file:///C:/Windows/win.ini", "ftp://youtube.com/x", "matpick:x", "//youtube.com/x", "https://youtube.com/" + "a" * 2048,
    "https://youtube.com/\x00", "https://youtube.com/a\nb", "https://youtube.com/a b", "https://youtube.com/\u202ea",
    "https://me:secret@youtube.com/", "https://me@youtube.com/", "https://youtube.com/x#__youtubedl_smuggle=%7B%7D",
    "https:///x", "https://youtube.com:0/", "https://[youtube.com/", None, 7], ids=lambda x: str(x)[:20])
def test_own_url_checked(bad: Any) -> None:
    assert not pp.own_link(bad)
    assert pp.own_link(YT)
    result = pp.after_the_scan(PAGE, youtube(webpage_url=bad), "", scan(raw()))
    assert [p.own_url for p in result.picks] == [""]
    assert pp.after_the_scan(PAGE, youtube(webpage_url=bad), "", scan()).ticket == ""
    if bad:
        k = pp.own_key("Youtube", str(bad))
        for args in ({"pick": k, "pick_url": bad}, {"ticket": f"matpick:own:{k}:{bad}"}, {"ticket": f"matpick:ownlist:3:{k}:{bad}"}):
            with pytest.raises(ValueError):
                pp.source(PAGE, **args)


# ---- both passes together ------------------------------------------------------------------------

OWN = pp.own_key("Youtube", YT)
LIST = soundcloud()["webpage_url"]
OWN_LIST = pp.own_key("SoundcloudPlaylist", LIST)
EMPTY, CUT, INSIDE = scan(), scan(complete=False), scan(blocked=1)
EMBED = raw(5, kind="embed", ie="SoundcloudEmbed", host="w.soundcloud.com", many=True)


def failed(code: str, text: str = "") -> pp.Scan:
    return pp.failed_scan(f"ERROR: [mat:page] {PAGE}: MATPICK {code}: {text}")


GEN = r"matpick:gen:[0-9a-f]{12}-1-15500:" + re.escape(PAGE)
GEN_LIST = r"matpick:gen:[0-9a-f]{12}-3-:" + re.escape(PAGE)
OWN_TICKET, LIST_TICKET = (re.escape(x) for x in (f"matpick:own:{OWN}:{YT}", f"matpick:ownlist:6:{OWN_LIST}:{LIST}"))


@pytest.mark.parametrize(("data", "error", "second", "outcome", "notice"), [
    # 1
    *[pytest.param(d, e, failed(c), errors.SCAN_UNSAFE, False, id=f"1-{c}-{i}") for c in ("guard", "blocked")
      for i, (d, e) in enumerate([(generic(), ""), (youtube(), ""), (None, UNSUPPORTED), (None, DRM)])],
    # 2
    pytest.param(youtube(), "", failed("dedicated", "Films"), "plain", False, id="2"),
    pytest.param(generic(), "", failed("dedicated", "Films"), GEN, True, id="2-generic"),  # the two answers differ: stay guarded
    pytest.param(None, DRM, failed("dedicated", "Films"), errors.DRM_PROTECTED, False, id="2-error"),
    # 3
    *[pytest.param(d, e, s, [key(1)], False, id=f"3-{i}") for i, (d, e, s) in enumerate([
        (generic(), "", scan(raw())), (None, UNSUPPORTED, scan(raw())), (None, DRM, scan(raw())),
        (generic_list(3), "", scan(raw(), complete=False)), (generic(), "", scan(raw(), blocked=2))])],
    pytest.param(youtube(), "", scan(raw()), [key(1), OWN], False, id="3-own"),
    pytest.param(None, UNSUPPORTED, scan(raw(drm=True)), errors.DRM_PROTECTED, False, id="3-all-drm"),
    # 4
    pytest.param(generic(), "", EMPTY, GEN, True, id="4"),
    pytest.param(generic_list(3), "", EMPTY, GEN_LIST, True, id="4-list"),
    pytest.param(generic(is_live=True), "", EMPTY, errors.PICK_LIVE, False, id="4-live"),
    # 5
    pytest.param(youtube(), "", EMPTY, OWN_TICKET, False, id="5-nothing"),
    *[pytest.param(youtube(), "", s, OWN_TICKET, True, id=f"5-{i}") for i, s in enumerate([
        CUT, INSIDE, failed("slow"), failed("page", "HTTP Error 403: Forbidden"), failed("page", "HTTP Error 404: Not Found"),
        failed("notpage"), failed("run"), pp.failed_scan("ERROR: "), pp.read_scan({})])],
    # 6
    pytest.param(soundcloud(), "", scan(EMBED), LIST_TICKET, False, id="6-only-thing"),
    pytest.param(soundcloud(), "", EMPTY, LIST_TICKET, False, id="6-nothing"),
    pytest.param(soundcloud(), "", failed("slow"), LIST_TICKET, True, id="6-slow"),
    pytest.param(soundcloud(), "", scan(raw(5, kind="embed", ie="Youtube", host="www.youtube.com")), [key(5), OWN_LIST], False,
                 id="6-another-embed"),
    # 7
    *[pytest.param(d, e, s, errors.SCAN_UNSAFE, False, id=f"7-{i}") for i, (d, e, s) in enumerate([
        (generic(), "", INSIDE), (generic(), "", scan(complete=False, blocked=1)), (None, UNSUPPORTED, INSIDE), (None, DRM, INSIDE)])],
    # 8
    *[pytest.param(generic(), "", s, GEN, True, id=f"8-{i}") for i, s in enumerate([
        CUT, failed("slow"), failed("page", "HTTP Error 429: Too Many"), failed("page", "HTTP Error 403: Forbidden"),
        failed("page", "HTTP Error 503: Busy"), failed("page", "The read operation timed out"), failed("page", "Connection reset")])],
    pytest.param(generic(is_live=True), "", failed("slow"), errors.PICK_LIVE, False, id="8-live"),
    # 9
    pytest.param(None, UNSUPPORTED, CUT, errors.TIMEOUT, False, id="9-cut"),
    pytest.param(None, UNSUPPORTED, failed("slow"), errors.TIMEOUT, False, id="9-slow"),
    pytest.param(None, UNSUPPORTED, failed("page", "HTTP Error 403: Forbidden"), errors.HTTP_FORBIDDEN, False, id="9-403"),
    pytest.param(generic(), "", failed("page", "HTTP Error 404: Not Found"), errors.VIDEO_UNAVAILABLE, False, id="9-404"),
    pytest.param(generic(), "", failed("page", "HTTP Error 410: Gone"), errors.GENERIC, False, id="9-410"),
    # 10
    pytest.param(None, UNSUPPORTED, EMPTY, errors.NO_VIDEO_ON_PAGE, False, id="10"),
    pytest.param(generic(), "", failed("notpage"), errors.NO_VIDEO_ON_PAGE, False, id="10-notpage"),
    # 11
    pytest.param(None, DRM, EMPTY, errors.DRM_PROTECTED, False, id="11"),
    # 12
    *[pytest.param(d, "" if d else UNSUPPORTED, s, errors.GENERIC, False, id=f"12-{i}") for i, (d, s) in enumerate([
        (generic(), pp.failed_scan("ERROR: ")), (None, pp.failed_scan("MemoryError")), (generic(), pp.read_scan({})),
        (generic(), failed("run")), (None, failed("key")), (generic(), failed("something"))])],
])
def test_after_the_scan(data: dict | None, error: str, second: pp.Scan, outcome: Any, notice: bool) -> None:
    r = pp.after_the_scan(PAGE, data, error, second)
    if isinstance(outcome, list):
        other = [p for p in r.picks if p.first_pass]  # what the generic extractor saw is never lost
        assert ([p.key for p in r.picks if not p.first_pass], r.error, r.ticket) == (outcome, "", "")
        n = len(pp._items(data)) if data and data["extractor_key"] == "Generic" else 0
        assert sum(p.count for p in other) == n and r.items == (len(r.picks) if n else None)
    elif outcome in errors.ALL_KEYS:
        assert (r.error, r.picks, r.ticket) == (outcome, (), "")
    else:
        assert re.fullmatch(outcome, r.ticket) and (r.error, r.picks) == ("", ())
    assert r.notice == ("download.notice_not_scanned" if notice else "")
    if r.ticket.startswith("matpick:"):
        assert pp.source(PAGE, ticket=r.ticket)  # what is written can be read


def test_generic_list_is_downloaded_whole() -> None:
    marks = {}
    for n in (1, 19, 20, 21, 500):
        r = pp.after_the_scan(PAGE, generic_list(n), "", EMPTY)
        src = pp.source(PAGE, ticket=r.ticket)
        assert r.items == n and src and src.count == n and src.link == f"matpick:gen:{PAGE}"
        assert src.items == (f"1-{n}" if n > 20 else f"1:{n}" if n > 1 else "1")
        marks[n] = src.want
    assert marks[20] == marks[21] == marks[500] != marks[19]  # only the first twenty are compared


def test_music_is_not_called_an_ad() -> None:
    """The feed of a podcast has no picture and no length: nothing there says "ad"."""
    songs = [{"_type": "url_transparent", "url": f"https://a.example/{n}.MP3?x=1", "title": str(n)} for n in range(3)]
    opened = {"formats": [{"url": "https://a.example/get", "vcodec": "none"}], "id": "1"}
    film = {"_type": "url", "url": "https://a.example/a.mp4"}
    for second in (EMPTY, failed("slow"), CUT):
        for videos, notice in ((songs, ""), ([opened], ""), ([*songs, film], pp.NOT_SCANNED), ([film], pp.NOT_SCANNED),
                               ([{"id": "1", "url": "http://["}], pp.NOT_SCANNED)):
            r = pp.after_the_scan(PAGE, generic_list(0, entries=videos), "", second)
            assert r.ticket and r.notice == notice


def test_same_video_twice_counts_once() -> None:
    a, b = ({"id": f"p-{n}", "formats": [{"url": f"https://a.example/{n}.mp4"}]} for n in "ab")
    r = pp.after_the_scan(PAGE, generic_list(0, entries=[a, {**a, "id": "p-3"}, b, {"id": "p-4"}]), "", scan(raw()))
    assert [(p.count, p.own_url.split(":")[2]) for p in r.picks if p.first_pass] == [(3, "1,3-4")]


def test_flat_lists_are_compared_by_link() -> None:
    """``--flat-playlist`` gives the embeds of a page without an id."""

    def ticket(*videos: dict, second: pp.Scan = EMPTY) -> str:
        r = pp.after_the_scan(PAGE, generic_list(0, entries=list(videos)), "", second)
        assert bool(r.ticket) is not bool(r.error)
        return r.ticket or r.error

    a, b, c = ({"_type": "url", "ie_key": "Mediasite", "url": f"https://other.example/{n}"} for n in "abc")
    digest = pp._digest("gen", a["url"], b["url"])
    assert ticket(a, b) == ticket(a, {**b, "id": None}) == f"matpick:gen:{digest}-2-:{PAGE}"
    assert len({ticket(a, b), ticket(a, c), ticket(b, a), ticket(a, {**b, "id": "b"})}) == 4
    # nothing to compare: two such items would look the same, so nothing is downloaded unseen
    for second, error in ((EMPTY, errors.GENERIC), (failed("slow"), errors.TIMEOUT), (CUT, errors.TIMEOUT),
                          (failed("page", "HTTP Error 403: Forbidden"), errors.HTTP_FORBIDDEN)):
        assert ticket(a, {"_type": "url"}, second=second) == error


def test_video_of_the_first_pass_is_not_listed_twice() -> None:
    link = "https://api.soundcloud.com/playlists/1"
    r = pp.after_the_scan(PAGE, soundcloud(), "", scan(raw(), {**EMBED}))
    assert [p.key for p in r.picks] == [key(1), key(5)] and pp.own_key("SoundcloudPlaylist", link) not in {p.key for p in r.picks}
    # a video whose extractor was not asked again: another host of the same site, the facts come from the first pass
    known = raw(5, kind="embed", ie="Youtube", host="www.youtube-nocookie.com", known=True, title="Page", duration=None,
                width=None, height=None)
    (p,) = pp.after_the_scan(PAGE, youtube(), "", scan(known)).picks
    assert (p.key, p.title, p.duration, p.width, p.height, p.own_url, p.image) == (key(5), "Trailer", 600, 3840, 2160, "", None)


def test_list_with_another_video_is_locked() -> None:
    r = pp.after_the_scan(PAGE, soundcloud(title="Set\nMATFILE|x"), "", scan(raw()))
    film, whole = r.picks
    assert film.key == key(1) and pp.lock(film) == ""
    assert whole.many and pp.lock(whole) == "many" and whole.own_url == LIST and whole.title == "Set MATFILE|x"
    assert pp.preset([whole]) is None and pp.needs_list([whole])


# ---- tickets and links for the plugin ----------------------------------------------------------------


def test_source() -> None:
    k = key()
    assert pp.source(PAGE) is None and pp.source(PAGE, ticket="plain") is None
    assert pp.source(f" {PAGE} ", pick=k) == pp.Source(f"matpick:get:{k}:{PAGE}", 1)
    assert pp.source(PAGE, pick=OWN, pick_url=YT) == pp.Source(f"matpick:own:{OWN}:{YT}", 1)
    assert pp.source(PAGE, ticket=f"matpick:own:{OWN}:{YT}") == pp.Source(f"matpick:own:{OWN}:{YT}", 1)
    many = f"matpick:ownlist:7:{OWN}:{YT}"
    assert pp.source(PAGE, ticket=many) == pp.Source(f"matpick:own:{OWN}:{YT}", 7)
    assert [pp.Source("", n).items for n in (1, 7)] == ["1", "1:7"]
    loud = PAGE.replace("https", "HTTPS")
    assert pp.source(loud, ticket=f"matpick:gen:{'0' * 12}-1-:{loud}") == pp.Source(f"matpick:gen:{loud}", 1, f"{'0' * 12}-1-")
    assert pp.with_run(f"matpick:get:{k}:{PAGE}", RUN) == f"matpick:{RUN}:get:{k}:{PAGE}"
    for link, run in ((PAGE, RUN), ("matpick:scan:x", ""), ("matpick:scan:x", RUN[:-1])):
        with pytest.raises(ValueError):
            pp.with_run(link, run)


@pytest.mark.parametrize("bad", [
    {"pick": "x"}, {"pick": key() + " "}, {"pick": key(), "ticket": "plain"}, {"ticket": "matpick:"}, {"ticket": "other"},
    {"ticket": f"matpick:get:{key()}:{PAGE}"}, {"ticket": f"matpick:gen::{PAGE}"}, {"ticket": f"matpick:gen:{'0' * 12}-0-:{PAGE}"},
    {"ticket": f"matpick:gen:{'0' * 12}-21-:{PAGE}"},
    {"ticket": f"matpick:gen:25:{'0' * 12}-19-:{PAGE}"}, {"ticket": f"matpick:gen:3:{'0' * 12}-2-:{PAGE}"},
    *({"ticket": f"matpick:gen:{n}:{'0' * 12}-9-:{PAGE}"} for n in ("0", "2,1", "1,1", "3-2", "1-3,3", "1,", "1:2", "1-", "1-10", "a")),
    {"pick": key(), "pick_url": f"matpick:gen:1:{'0' * 12}-1-:{PAGE}x"}, {"pick": key(), "pick_url": "matpick:gen:"},
    {"pick": "x", "pick_url": f"matpick:gen:1:{'0' * 12}-1-:{PAGE}"}, {"pick": key(), "pick_url": f"matpick:get:{key()}:{PAGE}"},
    {"ticket": f"matpick:gen:100000:{'0' * 12}-20-:{PAGE}"},
    {"ticket": f"matpick:gen:{'0' * 12}-1-:{PAGE}x"},
    {"ticket": f"matpick:gen:{'0' * 12}-1-;run=1:{PAGE}"}, {"ticket": f"matpick:ownlist:0:{OWN}:{YT}"}, {"ticket": f"plain\n"}])
def test_damaged_tickets_are_refused(bad: dict) -> None:
    with pytest.raises(ValueError):
        pp.source(PAGE, **bad)


# ---- order and labels ------------------------------------------------------------------------------


def _v(name: str, duration: float | None, **kw: Any) -> tuple[str, dict]:
    return name, {"duration": duration, "width": 1280, "height": 720, **kw}


@pytest.mark.parametrize(("videos", "expected", "listed", "chosen"), [
    ([_v("ad", 15), _v("film", 5400)], "film ad*", True, "film"),
    ([_v("film", 300)], "film", False, "film"),
    ([_v("clip", 60)], "clip", False, "clip"),
    ([_v("30", 30), _v("60", 60)], "60 30", True, "60"),
    ([_v("15", 15), _v("75", 75)], "75 15*", True, "75"),
    ([_v("15", 15), _v("74", 74)], "74 15", True, "74"),
    ([_v("89", 89), _v("445", 445)], "445 89*", True, "445"),
    ([_v("90", 90), _v("900", 900)], "900 90", True, "900"),
    ([_v("15", 15), _v("?", None), _v("600", 600)], "600 ? 15*", True, "600"),
    ([_v("60", 60), _v("?", None)], "? 60", True, "?"),
    ([_v("ad", 600, host="v.exoclick.com"), _v("film", 300)], "film ad*", True, "film"),
    ([_v("ad", None, frame_host="ads.doubleclick.net"), _v("film", 300)], "film ad*", True, "film"),
    ([_v("clip", 60, host="notexoclick.com", frame_host="notexoclick.com")], "clip", False, "clip"),
    ([_v("ad", 60, host="exoclick.com")], "ad*", True, "error.pick_required"),
    ([_v("480", 300, width=854, height=480), _v("1080", 300, width=1920, height=1080)], "1080 480", True, "1080"),
    ([_v("480", 300.4, width=854, height=480), _v("1080", 300.0, width=1920, height=1080)], "1080 480", True, "1080"),
    ([_v("film", 5400, drm=True), _v("clip", 120)], "clip film", True, "clip"),
    ([_v("live", None, live=True), _v("?", None)], "live ?", True, "?"),
    ([_v("wide", 300), _v("tall", 300, width=1080, height=1920)], "tall wide", True, "tall"),
    ([_v("a", 300, twin=True), _v("b", 300, twin=True), _v("clip", 100)], "a b clip", True, "clip"),
    ([], "", False, "error.pick_required"),
    ([_v("film", 5400, drm=True)], "film", True, "error.drm_protected"),
    ([_v("live", None, live=True)], "live", True, "error.pick_live"),
    ([_v("film", 5400, drm=True), _v("ad", 15)], "ad* film", True, "error.pick_required"),  # never the ad in its place
    ([_v("list", None, many=True), _v("live", None, live=True)], "live list", True, "error.pick_required"),
])
def test_order(videos: list, expected: str, listed: bool, chosen: str) -> None:
    names = {key(i): name for i, (name, _kw) in enumerate(videos, 1)}
    picks = pp.order(scan(*(raw(i, **kw) for i, (_n, kw) in enumerate(videos, 1))).found)
    assert " ".join(names[p.key] + "*" * p.suspected for p in picks) == expected
    assert pp.needs_list(picks) is listed
    pick, error = pp.choose(picks)
    assert (names[pick.key] if pick else error) == chosen


def test_ad_hosts() -> None:
    assert 40 <= len(AD_HOSTS) <= 60 and all(re.fullmatch(r"[a-z0-9-]+(\.[a-z]+)+", h) for h in AD_HOSTS)
    for host, expected in {"exoclick.com": True, "cdn.ExoClick.com.": True, "notexoclick.com": False, "exoclick.com.evil.net": False,
                           "com": False, "": False}.items():
        assert is_ad_host(host) is expected, host


def test_field_order_is_the_contract_of_the_list() -> None:
    assert [f.name for f in dataclasses.fields(pp.PickInfo)] == [
        "key", "kind", "title", "host", "file", "duration", "width", "height", "size", "live", "drm", "twin", "suspected", "image",
        "own_url", "many", "count", "first_pass"]


# ---- what only the first pass saw ---------------------------------------------------------------------

CDN = "https://cdn.films.example"


def at(link: str, duration: float | None = 24, **kw: Any) -> dict:
    """The video of the scan with this link."""
    exact, loose = pp.identity(link)
    parts = urlsplit(link)
    return raw(**{"key": f"v1-{exact}-{loose}-n-0-", "host": parts.hostname, "file": parts.path.rpartition("/")[2],
                  "duration": duration, **kw})


def first(*links: str, **kw: Any) -> dict:
    """What the generic extractor says about a page with one video, or with several."""
    if len(links) == 1:
        return generic(duration=None, title="Phim", formats=[{"url": links[0], "protocol": "https", "ext": "mp4"}], url=links[0], **kw)
    return generic_list(0, title="Phim", entries=[
        {"id": f"7-{i}", "title": f"Phim ({i})", "url": x, "formats": [{"url": x}], "extractor_key": "HTML5MediaEmbed"}
        for i, x in enumerate(links, 1)], **kw)


def together(data: dict, *picks: dict) -> tuple[list[str], str]:
    """The list as "file" or "file+n", "!" = suspected, and what is downloaded when nobody looks."""
    r = pp.after_the_scan(PAGE, data, "", scan(*picks))
    assert pp.needs_list(r.picks) or len(picks) == 1 == len(r.picks)
    best, error = pp.choose(r.picks)

    def name(p: pp.PickInfo) -> str:
        return p.file + (f"+{p.count}" if p.count > 1 else "")

    return [name(p) + "!" * p.suspected for p in r.picks], name(best) if best else error


FILM, AD, ASK = f"{CDN}/film.mp4", "https://b.example/ad.mp4", errors.PICK_REQUIRED


@pytest.mark.parametrize(("data", "picks", "listed", "chosen"), [
    # the film that only the first pass saw, next to what may be an ad
    (first(f"{CDN}/play"), [at(AD, 6)], ["play", "ad.mp4"], "play"),
    (first(f"{CDN}/1234.mp4/"), [at(AD, 6)], ["1234.mp4", "ad.mp4"], "1234.mp4"),
    (first(f"{CDN}/a.mp3"), [at(AD, 6)], ["a.mp3", "ad.mp4"], "a.mp3"),
    (first(FILM), [at(AD, 120)], ["ad.mp4", "film.mp4"], ASK),  # the long one may be the ad
    (first(FILM), [at(AD, None)], ["ad.mp4", "film.mp4"], ASK),
    (first(FILM), [at(AD, 5400, host="a.exoclick.com")], ["film.mp4", "ad.mp4!"], "film.mp4"),
    (first(FILM), [at(AD, 5400, drm=True)], ["film.mp4", "ad.mp4"], "film.mp4"),
    ({**first(FILM), "duration": 24.0}, [at(AD, 6)], ["film.mp4", "ad.mp4"], "film.mp4"),
    ({**first(FILM), "duration": 24.0}, [at(AD, 5400)], ["ad.mp4", "film.mp4!"], "ad.mp4"),
    (first("https://a.exoclick.com/x.mp4"), [at(FILM)], ["film.mp4", "x.mp4!"], "film.mp4"),
    ({**first(FILM), "is_live": True}, [at(AD, 6)], ["film.mp4", "ad.mp4"], "ad.mp4"),
    # both passes saw it: once in the list
    (first(FILM), [at(FILM), at(AD, 6)], ["film.mp4", "ad.mp4"], "film.mp4"),
    (first(FILM), [at(FILM, 6)], ["film.mp4"], "film.mp4"),
    (first(f"{FILM}?token=1&id=2"), [at(f"{FILM}?id=2&token=5"), at(AD, 6)], ["film.mp4", "ad.mp4"], "film.mp4"),
    (first(f"{FILM}?x=1"), [at(f"{FILM}?x=2")], ["film.mp4", "film.mp4"], "film.mp4"),  # maybe two films
    ({**first(f"{FILM}?x=1"), "duration": 24.5}, [at(f"{FILM}?x=2")], ["film.mp4"], "film.mp4"),
    (first(f"{CDN}/1700000000/film.mp4"), [at(f"{CDN}/1700009999/film.mp4", 5400)], ["film.mp4"], "film.mp4"),
    (first(f"{CDN}/1700000000/film.mp4"), [at(f"{CDN}/1700009999/film.mp4", 6)], ["film.mp4"], "film.mp4"),
    # a list: only what is not there yet
    (first(FILM, AD), [at(AD, 6)], ["film.mp4", "ad.mp4"], ASK),
    (first(f"{CDN}/a.mp3", FILM), [at(FILM, 5400), at(AD, 6)], ["film.mp4", "a.mp3", "ad.mp4!"], "film.mp4"),
    (first(FILM, AD), [at(AD, 5400, host="a.exoclick.com")], ["film.mp4", "ad.mp4!"], "film.mp4"),
    (first(f"{CDN}/1.mp4", FILM, f"{CDN}/2.mp4"), [at(FILM)], ["1.mp4+2", "film.mp4"], ASK),
    (first(f"{CDN}/1.mp4", "https://a.exoclick.com/x.mp4", f"{CDN}/2.mp4"), [at(AD, 6)], ["1.mp4+2", "ad.mp4", "x.mp4!"], "1.mp4+2"),
])
def test_what_only_the_first_pass_saw(data: dict, picks: list[dict], listed: list[str], chosen: str) -> None:
    assert together(data, *picks) == (listed, chosen)


_CODE = ("a81bc81b-dead-4e5d-abff-90865d1e13b1", "7c9e6679-7425-40de-944b-e07fc1f90ae7")


@pytest.mark.parametrize(("data", "picks", "listed"), [
    # the link of the page leads to another one: the first pass names the last, the scan both
    (first(f"{CDN}/film.m3u8"), [at(f"{CDN}/go.m3u8", final_url=f"{CDN}/film.m3u8")], 1),
    (first(f"{CDN}/film.m3u8"), [at(f"{CDN}/go.m3u8", None, final_url=f"{CDN}/film.m3u8")], 1),
    (first(f"{CDN}/{_CODE[0]}/film.m3u8"), [at(f"{CDN}/go", 5400, final_url=f"{CDN}/{_CODE[1]}/film.m3u8")], 1),
    (first(f"{CDN}/film.m3u8"), [at(f"{CDN}/go.m3u8", final_url=f"{CDN}/ad.m3u8")], 2),
    # a random number in the query
    ({**first(f"{CDN}/play?r=0.123"), "duration": 24.0}, [at(f"{CDN}/play?r=0.9", 25.9, final_url=f"{CDN}/play?r=0.9")], 1),
    ({**first(f"{CDN}/play?r=0.123"), "duration": 24.0}, [at(f"{CDN}/play?r=0.9", 26.1, final_url=f"{CDN}/play?r=0.9")], 2),
    (first(f"{CDN}/play?r=0.123"), [at(f"{CDN}/play?r=0.9", final_url=f"{CDN}/play?r=0.9")], 1),
    # a short clip with another code in the path at each visit
    ({**first(f"{CDN}/{_CODE[0]}/x.mp4"), "duration": 30.0},
     [at(f"{CDN}/{_CODE[1]}/x.mp4", 31.5, final_url=f"{CDN}/{_CODE[1]}/x.mp4")], 1),
    (first(f"{CDN}/{_CODE[0]}/x.mp4"), [at(f"{CDN}/{_CODE[1]}/x.mp4", 31.5, final_url=f"{CDN}/{_CODE[1]}/x.mp4")], 1),
    # a token that does not look like one
    (first(f"{CDN}/x.mp4?st=kQbFhYpLmWsTzRcVnXgJdA"), [at(f"{CDN}/x.mp4?st=WsTzRcVnXgJdAkQbFhYpLm", 5400)], 1),
    ({**first(f"{CDN}/x.mp4?s=0a1b2c"), "duration": 5400.0}, [at(f"{CDN}/x.mp4?s=99ffe1", 5400, final_url=f"{CDN}/x.mp4?s=99ffe1")], 1),
    # an ad and the film under one address
    (first(f"{CDN}/play?id=2"), [at(f"{CDN}/play?id=1", 6, final_url=f"{CDN}/play?id=1")], 2),
    ({**first(f"{CDN}/play?id=2"), "duration": 5400.0}, [at(f"{CDN}/play?id=1", 6, final_url=f"{CDN}/play?id=1")], 2),
    # two of them on one side: which one is it?
    ({**first(f"{CDN}/play?id=3"), "duration": 24.0},
     [at(f"{CDN}/play?id={i}", 25.5, final_url=f"{CDN}/play?id={i}") for i in (1, 2)], 3),
    (first(f"{CDN}/play?id=3", f"{CDN}/play?id=4", AD) | {"entries": [
        {"url": f"{CDN}/play?id={i}", "formats": [{"url": f"{CDN}/play?id={i}"}], "duration": 24.0} for i in (3, 4)]},
     [at(f"{CDN}/play?id=1", 25.5, final_url=f"{CDN}/play?id=1")], 3),
])
def test_one_film_is_listed_once(data: dict, picks: list[dict], listed: int) -> None:
    assert sum(p.count for p in pp.after_the_scan(PAGE, data, "", scan(*picks)).picks) == listed


def _now(link: str, duration: float | None = 24, **kw: Any) -> dict:
    return at(link, duration, final_url=link, **kw)


def _long(data: dict, *lengths: float | None) -> dict:
    if "entries" not in data:
        return data | {"duration": lengths[0]}
    return data | {"entries": [{**v, "duration": x} for v, x in zip(data["entries"], lengths, strict=True)]}


_X = f"{CDN}/x.mp4?"


@pytest.mark.parametrize("token", ["s=0a1b{}c", "r=0.12345678{}", "_=1700000000.12{}", "t=a{}b2", "st=kQbFhYpLmWsTzRcVnXgJd{}&e=170000000{}"])
@pytest.mark.parametrize("known", [False, True])
def test_new_tokens_are_the_same_videos(token: str, known: bool) -> None:
    """As many videos under one address in both passes, and nothing says that they are others."""
    a, b, c, x, y, z = (_X + token.format(i, i) for i in range(1, 7))
    for lengths in ((5400,), (30,), (5400, 30), (600, 30, 5400)):
        data = _long(first(*(a, b, c)[:len(lengths)], AD), *(lengths[::-1] if known else [None] * len(lengths)), None)
        picks = pp.after_the_scan(PAGE, data, "", scan(*(_now(u, n) for u, n in zip((x, y, z), lengths)), at(AD, 6))).picks
        assert len(picks) == len(lengths) + 1 and not any(p.first_pass for p in picks), lengths


@pytest.mark.parametrize(("data", "picks", "complete", "more"), [
    (first(_X + "s=1a", _X + "s=2a"), [_now(_X + "s=3a")], True, 2),  # which one is it?
    (first(_X + "s=1a"), [_now(_X + "s=3a"), _now(_X + "s=4a", 6)], True, 1),
    (first(_X + "s=1a", _X + "s=1a"), [_now(_X + "s=3a")], True, 0),  # one file, twice on the page
    (_long(first(_X + "s=1a"), 5400), [_now(_X + "s=3a", 30)], True, 1),  # another length
    (_long(first(_X + "s=1a", _X + "s=2a"), 5400, 600), [_now(_X + "s=3a", 5401), _now(_X + "s=4a", 900)], True, 1),
    (_long(first(_X + "s=1a", _X + "s=2a"), None, 600), [_now(_X + "s=3a", 600), _now(_X + "s=4a", 900)], True, 0),
    # a short one may be an ad, when the scan had no time to find the film
    (first(_X + "s=1a"), [_now(_X + "s=3a", 30)], False, 1), (first(_X + "s=1a"), [_now(_X + "s=3a", 5400)], False, 0),
    (first(_X + "s=1a"), [_now(_X + "s=3a", None)], False, 0), (_long(first(_X + "s=1a"), 30), [_now(_X + "s=3a", 30)], False, 0),
    # numbers of videos, with or without a token
    (first(_X + "id=1&s=1a"), [_now(_X + "id=2&s=3a")], True, 1), (first(_X + "f=1&s=1a"), [_now(_X + "f=2&s=3a")], True, 1),
    (first(_X + "n=48211"), [_now(_X + "n=48212")], True, 1), (first(_X + "n=48211&s=1a"), [_now(_X + "n=48211&s=3a")], True, 0),
    (first(_X + "n=48211"), [at(_X + "n=48212")], True, 1), (first(_X + "s=48211"), [_now(_X + "s=3a482")], True, 0),
    (first(_X + "n=48211&s=1a", _X + "n=48212&s=2a"), [_now(_X + f"n={n}&s=3a") for n in (48212, 48213)], True, 2),
    (first(_X + "n=48211&s=1a", _X + "n=48212&s=2a"), [_now(_X + f"n={n}&s=3a") for n in (48212, 48211)], True, 0),
    # another file, another name of the token
    (first(f"{CDN}/film.mp4?s=1a"), [_now(f"{CDN}/ad.mp4?s=3a")], True, 1), (first(_X + "s=1a"), [_now(_X + "u=3a")], True, 1),
])
def test_new_token_or_another_video(data: dict, picks: list[dict], complete: bool, more: int) -> None:
    got = pp.after_the_scan(PAGE, data, "", scan(*picks, complete=complete)).picks
    assert sum(p.count for p in got if p.first_pass) == more and len([p for p in got if not p.first_pass]) == len(picks)


_A, _B = "3f2b8c1e-7d4a-4e9b-9c55-1a2b3c4d5e6f", "8a7b6c5d-1e2f-4a3b-8c9d-0f1e2d3c4b5a"


@pytest.mark.parametrize(("one", "two", "same"), [
    # the name of the video is another one: that film would be lost, however long the two are
    (f"id={_A}", f"id={_B}", False), (f"video-id={_A}", f"video-id={_B}", False), ("movie=1234567890", "movie=1234567891", False),
    (f"id={_A}&s=1a", f"id={_B}&s=3a", False), (f"id={_A}&s=1a", f"id={_A}&s=3a", True), (f"id={_A}&s=1a", "s=3a", False),
    ("v=1700000000", "v=1700000009", True), (f"v={_A}", f"v={_B}", False),  # a number of that kind is the time of the file
    ("t=4821", "t=9f3a", True), (f"id={_A}&s=000010", f"id={_A}&s=000021", True), ("t=12", "t=13", False),
    ("url=https%3A%2F%2Fc.test%2Fa.mp4%3Fs%3D1a", "url=https%3A%2F%2Fc.test%2Fa.mp4%3Fs%3D3a", True),
    ("url=https%3A%2F%2Fc.test%2Fa.mp4%3Fs%3D1a", "url=https%3A%2F%2Fc.test%2Fb.mp4%3Fs%3D3a", False),
    ("url=" + "%3Furl%3D" * 800, "url=" + "%3Furl%3D" * 800 + "1", False)])
def test_name_of_a_video_is_no_token(one: str, two: str, same: bool) -> None:
    picks = pp.after_the_scan(PAGE, first(_X + one), "", scan(_now(_X + two, 5400))).picks
    assert [bool(p.first_pass) for p in picks].count(True) == (0 if same else 1) and len(picks) == (1 if same else 2)


@pytest.mark.parametrize("length", [5400, 60])
def test_ad_of_another_site_does_not_hide_the_film(length: float) -> None:
    """The scan does not find the film. An ad elsewhere has the same digest in its key, which its owner can look for."""
    film = f"{CDN}/film.mp4?s=1a2b3c"
    ad = at("https://ads.test/ad.mp4", length)
    loose = pp.identity(film)[1]
    for key in (loose, "0" * 6 + loose[6:]):
        ad["key"] = f"v1-{'a' * 12}-{key}-n-{'b' * 12}-{length * 1000}"
        for link in ("https://ads.test/ad.mp4", ""):
            picks = pp.after_the_scan(PAGE, first(film), "", scan({**ad, "final_url": link})).picks
            assert [p.file for p in picks if p.first_pass] == ["film.mp4"], (key, link)


def test_song_next_to_a_clip_stays() -> None:
    """The scan lists films only. A clip with an address like that of the song is not the song, whatever the names are."""
    r = random.Random(13)
    word = lambda n: "".join(r.choice("abcdefghijkmnopqrstuvwxyz") for _ in range(n))
    value = {"word": lambda: word(8), "uuid": lambda: str(uuid.UUID(int=r.getrandbits(128))), "number": lambda: str(r.randrange(10**4, 10**11)), "hex": lambda: f"{r.getrandbits(24):06x}"}
    for turn in range(600):
        name, make, end = r.choice((word(r.randint(1, 7)), "file", "id", "s", "t", "token", "k", "v")), value[r.choice([*value])], r.choice(("", ".mp3"))
        folder = r.choice(("/dl.php?", "/{}/play?"))
        link = lambda tail="": CDN + folder.format(make()) + f"{name}={make()}{tail}"
        songs = [{"url": u, "id": u, "duration": r.choice((None, 6, 200)), "formats": [{"url": u, "vcodec": "none", "ext": "mp3"}]} for u in (link(end) for _ in range(r.randint(1, 2)))]
        clips = [link() for _ in range(r.randint(1, 2))]
        seen = [{"url": u, "id": u, "duration": None, "formats": [{"url": u}]} for u in clips if r.random() < 0.5]
        data = generic_list(0, title="Phim", entries=[*songs, *seen]) if len(songs + seen) > 1 else generic(title="Phim", **songs[0])
        picks = pp.after_the_scan(PAGE, data, "", scan(*(_now(u, r.choice((6, 200, 5400))) for u in clips))).picks
        assert sum(p.count for p in picks if p.first_pass) >= len(songs) and len([p for p in picks if not p.first_pass]) == len(clips), (turn, data, clips, picks)


@pytest.mark.parametrize("more, asked", [
    ({"duration": 6}, True), ({"duration": 6, "framed": False, "host": "cdn.other.example.net"}, True), ({"duration": None, "framed": False, "host": "other.test"}, True), ({"duration": 180, "framed": False, "host": "other.test"}, False), ({"duration": 6, "framed": False, "host": "other.test", "frame_host": ""}, False), ({"duration": 6, "framed": False, "host": "other.test", "kind": "embed", "ie": "Vimeo"}, False), ({"duration": 179.9}, True), ({"duration": None}, True), ({"duration": 180}, False), ({"duration": 5400}, False), ({"duration": 6, "framed": False}, False),
    ({"duration": 6, "framed": False, "host": "films.example", "final_url": "https://other.test/clip.mp4"}, True),
    ({"duration": 6, "framed": False, "host": "films.example", "final_url": "https://cdn.films.example/clip.mp4"}, False),
    ({"duration": 6, "framed": "yes"}, False), ({"duration": 6, "kind": "embed", "ie": "Youtube"}, False), ({"duration": None, "live": True}, False)])
def test_only_video_of_a_page_from_elsewhere(more: dict, asked: bool) -> None:
    """In a frame, or of another site. A short one may be an ad next to a film that nobody sees. With another video in the list nothing changes."""
    picks = pp.after_the_scan(PAGE, None, "Unsupported URL", scan(raw(**{"framed": True, **more}))).picks
    assert picks[0].suspected is asked and pp.needs_list(picks) is (asked or bool(more.get("live")))
    assert (pp.choose(picks)[1] == errors.PICK_REQUIRED) is asked and pp.preset(picks) is (None if more.get("live") else picks[0])
    two = pp.after_the_scan(PAGE, None, "Unsupported URL", scan(raw(**{"framed": True, **more}), raw(2, framed=True, duration=more["duration"]))).picks
    assert not any(p.suspected for p in two)


@pytest.mark.parametrize("scanned", [2, 0])
def test_two_languages_have_one_picture(scanned: int) -> None:
    """The last link of both is that of the picture, and only their main playlists tell them apart."""
    main = [f"{CDN}/v.m3u8?ma={uuid.UUID(int=n * 7**40)}&st=1a2b3c4d5e6f7a8b9c0d{n}" for n in range(4)]
    data = generic_list(0, title="Phim", entries=[{"id": u, "duration": None, "url": f"{CDN}/picture.m3u8", "formats": [
        {"url": f"{CDN}/sound{n}.m3u8", "manifest_url": u, "vcodec": "none"}, {"url": f"{CDN}/picture.m3u8", "manifest_url": u}]} for n, u in enumerate(main[:2])])
    picks = pp.after_the_scan(PAGE, data, "", scan(*(_now(u, 5400) for u in main[2:2 + scanned]))).picks if scanned else ()
    if scanned:
        assert len(picks) == 2 and not any(p.first_pass for p in picks), picks
    else:
        (p,) = pp.after_the_scan(PAGE, data, "", scan(at(AD, 6))).picks[:1]
        assert p.first_pass and p.count == 2


def test_many_long_links_are_compared_fast() -> None:
    def seconds(turn: int) -> float:
        link = lambda i: f"{CDN}/{turn}" + "/a" * 1000 + f"?k={uuid.UUID(int=i * 7**40 + 1)}&s={i}"
        data, second = first(*map(link, range(200))), scan(*(_now(link(i + 300), 5400) for i in range(30)))
        start = time.process_time()
        assert pp.after_the_scan(PAGE, data, "", second).picks
        return time.process_time() - start

    assert any(seconds(turn) < 2 for turn in range(3))


def test_full_list_with_new_tokens() -> None:
    """What does not fit into the list of the scan is still there."""
    old, new = ([f"{_X}s={i}{c}" for i in range(30)] for c in "ab")
    r = pp.after_the_scan(PAGE, first(*old, AD), "", scan(*map(_now, new)))
    assert len(r.picks) <= pp.MAX_LISTED and sum(p.count for p in r.picks) == 31


@pytest.mark.parametrize("bad", [None, 5, ["x"], "https://x/" + "a" * 8000, "http://[x", ""])
def test_last_link_that_is_missing_or_damaged(bad: Any) -> None:
    (found,) = scan(at(FILM, final_url=bad)).found
    assert found.link in ("", bad)
    assert together(first(FILM), at(FILM, final_url=bad)) == (["film.mp4"], "film.mp4")


def test_download_of_what_only_the_first_pass_saw() -> None:
    def pick(data: dict, *picks: dict) -> pp.PickInfo:
        r = pp.after_the_scan(PAGE, data, "", scan(*picks))
        (one,) = (p for p in r.picks if p.first_pass)
        assert pp.KEY_RE.fullmatch(one.key) and one.image is None
        return one

    one = pick(first(f"{CDN}/film.m3u8"), at(AD, 6))
    src = pp.source(PAGE, pick=one.key, pick_url=one.own_url)
    ticket = pp.after_the_scan(PAGE, first(f"{CDN}/film.m3u8"), "", EMPTY).ticket
    assert src and src == pp.source(PAGE, ticket=ticket) and (src.items, src.link) == ("1", f"matpick:gen:{PAGE}")
    assert (one.title, one.kind, one.host, one.first_pass) == ("Phim", "hls", "cdn.films.example", "all")
    links = [f"{CDN}/{i}.mp4" for i in range(1, 41)]
    one = pick(first(*links), *(at(links[i - 1]) for i in (3, 4, 40)))
    src = pp.source(PAGE, pick=one.key, pick_url=one.own_url)
    assert src and (src.items, src.count, one.count, one.first_pass, one.title) == ("1-2,5-39", 37, 37, "rest", "Phim")
    one = pick(first(*links[:3]), at(links[0]), at(links[2]))
    src = pp.source(PAGE, pick=one.key, pick_url=one.own_url)
    assert src and (src.items, src.count, one.title) == ("2", 1, "Phim (2)")
    assert one.key != pick(first(*links[:3]), at(links[0]), at(links[1])).key


def test_full_list_has_room_for_the_first_pass() -> None:
    links = [f"{CDN}/{i}.mp4" for i in range(40)]
    r = pp.after_the_scan(PAGE, first(*links), "", scan(*(at(x) for x in links)))
    assert len(r.picks) <= pp.MAX_LISTED and sum(p.count for p in r.picks) == 40


def test_embed_of_both_passes_is_there_once() -> None:
    data = generic_list(0, entries=[{"id": "a", "extractor_key": "Youtube", "webpage_url": YT}, {"_type": "url", "ie_key": "Youtube", "url": YT}])
    for kw in ({"ie": "Youtube", "host": "x.example"}, {"ie": "Other", "host": "youtube.com"}):
        assert not [p for p in pp.after_the_scan(PAGE, data, "", scan(raw(kind="embed", **kw))).picks if p.first_pass]


def test_feed_has_one_mark() -> None:
    """Opened by the first pass or not: the plugin sees links only."""
    links = [f"https://films.example/ep{i}.mp3" for i in range(3)]
    flat = generic_list(0, original_url=PAGE, entries=[{"_type": "url_transparent", "url": x} for x in links])
    opened = generic_list(0, original_url=PAGE, entries=[
        {"id": f"ep{i}", "extractor_key": "Generic", "url": x, "original_url": x, "webpage_url": x} for i, x in enumerate(links)])
    assert pp._mark(flat) == pp._mark(opened) == f"{pp._digest('gen', *links)}-3-"
    inside = generic_list(0, original_url=PAGE, entries=[{"id": "7-1", "extractor_key": "Generic", "url": links[0], "original_url": PAGE}])
    assert pp._mark(inside) == f"{pp._digest('gen', '7-1')}-1-"


def test_identity_is_the_one_of_the_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    package = types.ModuleType("mat_plugin_for_test")
    package.__path__ = [str(Path(pp.__file__).parents[1] / "resources/ytdlp_plugins/mat/yt_dlp_plugins/extractor")]
    monkeypatch.setitem(sys.modules, package.__name__, package)
    plugin = importlib.import_module(f"{package.__name__}._mat_read")
    links = [FILM, f"{FILM}?token=a&id=5&X-Amz-Date=1&sig=9", f"{CDN}:443/a", f"{CDN}:8443/a?b=", f"{CDN}/1700000000/a.m3u8",
             f"{CDN}/a1b2c3d4e5f6g7h8i9/Phim%20hay.mp4?e=1700000000", "HTTPS://CDN1.films.example/123456789012.m4v/", f"{CDN}/x.mov?a=b=c",
             f"{CDN}/1234567890123.mp4", f"{CDN}/p?v=abcd1efgh2ijkl3mnop4&t=YWJjZGVmZ2hpamts=",
             f"{CDN}/a?id=48213&n=48213&q=720&lang=vi&r=0.1&s=0a1b2c&E=&st=kQbFhYpLmWsTzRcVnXgJdA", f"{CDN}/kQbFhYpLmWsTzRcVnXgJdA/a.mp4"]
    for link in links:
        assert pp.identity(link) == plugin.identity(link), link
    assert pp.identity("https://a:b/") == pp.identity("http://[") == ("", "")


# ---- K14: a download nobody looked at, when the scan of it was slow -------------------------------------


def test_videos_of_unknown_length_are_not_chosen() -> None:
    """The scan read none of the files in time, so none has a length: the first on the page may be the ad."""
    picks = pp.order(scan(*(raw(n, duration=None) for n in (1, 2, 3))).found)
    assert pp.needs_list(picks) and pp.choose(picks) == (None, errors.PICK_REQUIRED)
    picks = pp.order(scan(raw(1, duration=None), raw(2, duration=60.0)).found)
    assert pp.choose(picks) == (picks[0], "")  # next to a clip known to be short: as before
    picks = pp.order(scan(raw(1, duration=None), raw(2, duration=None, live=True)).found)
    assert pp.choose(picks) == (next(p for p in picks if not p.live), "")  # the other one cannot be downloaded


@pytest.mark.parametrize("second, cut", [(failed("slow"), True), (failed("page", "timed out"), True), (CUT, True), (EMPTY, False)],
                         ids=["slow", "page", "cut", "empty"])
def test_list_of_the_first_pass_alone_is_not_downloaded_blind(second: pp.Scan, cut: bool) -> None:
    """The scan did not end, so nothing tells which of the videos is the film: all of them would come, the ad too. One of a
    list ("playlist") takes them all as before, and so do a scan that ended (a feed), songs, a single video and the tickets
    of dedicated extractors."""
    videos = [{"_type": "url", "url": f"https://films.example/v.mp4?st={n}", "title": str(n)} for n in range(3)]
    r = pp.after_the_scan(PAGE, generic_list(0, entries=videos), "", second)
    assert (r.notice, r.cut, pp.source(PAGE, ticket=r.ticket).count) == (pp.NOT_SCANNED, cut, 3)
    assert pp.blind_ticket(PAGE, r.ticket, r.cut, playlist=False) == (errors.PICK_REQUIRED if cut else "")
    assert pp.blind_ticket(PAGE, r.ticket, r.cut, playlist=True) == ""
    one = pp.after_the_scan(PAGE, generic(), "", second)
    assert one.notice == pp.NOT_SCANNED and pp.blind_ticket(PAGE, one.ticket, one.cut, playlist=False) == ""
    songs = pp.after_the_scan(PAGE, generic_list(0, entries=[{"_type": "url", "url": f"https://a.example/{n}.mp3"} for n in range(3)]), "", second)
    assert (songs.notice, songs.cut) == ("", False) and pp.blind_ticket(PAGE, songs.ticket, songs.cut, playlist=False) == ""
    assert pp.blind_ticket(PAGE, f"matpick:ownlist:6:{OWN_LIST}:{LIST}", True, playlist=False) == ""
    assert pp.blind_ticket(PAGE, "matpick:gen:damaged", True, playlist=False) == ""  # the download says pick_gone
