"""Reading part of the page plugin (resources/ytdlp_plugins/.../mat_page.py and its two helpers), without yt-dlp and
without a network. All pages are made up."""

from __future__ import annotations

import base64
import collections
import html
import importlib
import json
import os
import random
import re
import struct
import subprocess
import sys
import threading
import time
import types
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = Path(os.environ.get("MAT_TEST_PLUGINS") or ROOT / "src" / "mat" / "resources" / "ytdlp_plugins")
FOLDER = PLUGINS / "mat" / "yt_dlp_plugins" / "extractor"
PAGES = Path(__file__).parent / "fixtures" / "pages"
HERE = "https://site.example/a/b.html"


class _RequestError(Exception):
    """As yt-dlp has it: ``status`` when the server gave an answer."""

    def __init__(self, msg="", status=None):
        super().__init__(msg)
        if status:
            self.status, self.response = status, types.SimpleNamespace(headers={})


class _ExtractorError(Exception):
    def __init__(self, msg, expected=False, **_more):
        super().__init__(msg)
        self.expected = expected


def _parse_duration(text):
    """The forms of yt-dlp that the tests use."""
    if not text:
        return None
    if m := re.fullmatch(r"(?:([0-9]+):)?([0-9]+):([0-9]+)", text):
        return int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3])
    if m := re.fullmatch(r"PT(?:([0-9.]+)H)?(?:([0-9.]+)M)?(?:([0-9.]+)S)?", text):
        return sum(float(g or 0) * k for g, k in zip(m.groups(), (3600, 60, 1)))
    return None


@pytest.fixture(scope="module")
def plugin():
    """The three modules of the plugin, on a stand-in for the names of yt-dlp that they import."""
    class InfoExtractor:
        def _parse_mpd_periods(self, mpd_doc, *_args, **_kwargs):
            return "read"

    stubs = {n: types.ModuleType(n) for n in ("yt_dlp", "yt_dlp.extractor", "yt_dlp.extractor.common", "yt_dlp.utils", "yt_dlp.networking", "yt_dlp.networking.exceptions")}
    stubs["yt_dlp.networking.exceptions"].RequestError = _RequestError
    stubs["yt_dlp.extractor.common"].InfoExtractor = InfoExtractor
    stubs["yt_dlp.utils"].ExtractorError, stubs["yt_dlp.utils"].parse_duration = _ExtractorError, _parse_duration
    stubs["yt_dlp.utils"].sanitize_url = lambda url: url and ("https:" + url if url.startswith("//") else url)
    package = types.ModuleType("page_plugin_under_test")
    package.__path__ = [str(FOLDER)]
    stubs[package.__name__] = package
    before, bytecode = {n: sys.modules.get(n) for n in stubs}, sys.dont_write_bytecode
    sys.modules.update(stubs)
    sys.dont_write_bytecode = True  # no __pycache__ in the resources of the app
    try:
        main = importlib.import_module(package.__name__ + ".mat_page")
        yield types.SimpleNamespace(main=main, guard=main.net, read=main.rd, error=_ExtractorError, extractor=InfoExtractor)
    finally:
        sys.dont_write_bytecode = bytecode
        for n in [n for n in sys.modules if n.startswith(package.__name__)]:
            del sys.modules[n]
        for n, m in before.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


@pytest.fixture(scope="module")
def rd(plugin):
    return plugin.read


def links(parsed: dict) -> list[str]:
    return [u for m in parsed["media"] for u in m["urls"]]


# ---- the file itself -------------------------------------------------------------------------


def test_plugin_is_where_yt_dlp_looks(plugin):
    assert not list(PLUGINS.rglob("__init__.py")) and not list(PLUGINS.rglob("__pycache__"))
    classes = [n for n in vars(plugin.main) if n.endswith("IE")]
    assert classes == ["MatPageIE"]
    for name in ("mat_page.py", "_mat_guard.py", "_mat_read.py"):
        source = (FOLDER / name).read_text("utf-8")
        assert "import mat\n" not in source and "from mat" not in source


def test_scheme(plugin):
    valid = re.compile(plugin.main.MatPageIE._VALID_URL)
    run, key = "a" * 32, "v1-" + "0" * 12 + "-" + "1" * 12 + "-n-" + "2" * 12 + "-61000"
    for what in ("scan", "gen", f"get:{key}", f"own:{key}"):
        assert valid.fullmatch(f"matpick:{run}:{what}:{HERE}").group("id") == HERE
        for scheme in ("HTTP", "Https", "hTTp"):
            assert valid.fullmatch(f"matpick:{run}:{what}:{scheme}://A.Example/")
        for scheme in ("FTP", "File", "httpx", "xhttp", "HTTP:x", "javascript", "MATPICK", "HTTP:/x", ""):
            assert not valid.fullmatch(f"matpick:{run}:{what}:{scheme}://A.Example/"), scheme
    assert not valid.fullmatch(f"MATPICK:{run}:scan:{HERE}") and not valid.fullmatch(f"matpick:{run}:SCAN:{HERE}")
    for bad in (HERE, f"matpick:scan:{HERE}", f"matpick:{run}:get:{HERE}", f"matpick:{run}:scan:file:///c:/x", f"matpick:{run[1:]}:scan:{HERE}",
                f"matpick:{run}:gen:matpick:{run}:gen:{HERE}"):
        assert not valid.fullmatch(bad), bad


# ---- addresses -------------------------------------------------------------------------------


def test_address_table(plugin):
    closed = """0.0.0.0 0.1.2.3 10.0.0.1 10.255.255.255 100.64.0.1 100.127.255.255 127.0.0.1 127.255.255.254 169.254.169.254
        172.16.0.1 172.31.255.255 192.0.0.1 192.0.0.192 192.0.2.1 192.88.99.1 192.168.0.1 192.168.255.255 198.18.0.1
        198.19.255.255 198.51.100.7 203.0.113.9 224.0.0.1 239.255.255.250 240.0.0.1 255.255.255.255 :: ::1 ::ffff:127.0.0.1
        ::ffff:8.8.8.8 ::127.0.0.1 64:ff9b::7f00:1 64:ff9b:1::1 100::1 2001::1 2001:db8::1 2002:7f00:1::1 3fff::1 5f00::1
        fc00::1 fd12:3456::1 fe80::1 fe80::1%3 fec0::1 ff02::1"""
    is_open = """1.1.1.1 8.8.8.8 9.255.255.255 11.0.0.0 100.63.255.255 100.128.0.0 126.255.255.255 128.0.0.1 169.253.255.255
        169.255.0.0 172.15.255.255 172.32.0.0 192.0.1.1 192.0.3.1 192.167.255.255 192.169.0.0 198.17.255.255 198.20.0.0
        198.51.101.1 203.0.112.255 223.255.255.255 2001:4860:4860::8888 2606:4700::1111 2a00:1450::1 2400:cb00::1"""
    guard = plugin.guard
    assert [a for a in closed.split() if guard.public_address(a)] == []
    assert [a for a in is_open.split() if not guard.public_address(a)] == []
    with pytest.raises(ValueError):
        guard.public_address("site.example")


@pytest.mark.parametrize("host", ["2130706434", "0x7f000001", "127.1", "0x7f.1", "10.0.0.1", "[::1]", "localhost", "router", "nas.local",
                                  "a.localhost", "pc.lan", "x.home.arpa", "db.internal", "017700000001", "a.0x7f"])
def test_links_that_lead_inside_are_known_by_their_text(plugin, host):
    assert plugin.guard.leads_inside(plugin.guard.ascii_host(host))


def test_wide_digits_and_dots_are_read_as_plain_ones(plugin):
    assert plugin.guard.ascii_host("\uff11\uff12\uff17\u30020\u30020\u30021") == "127.0.0.1"
    assert plugin.guard.ascii_host("b\u00fccher.example") == "xn--bcher-kva.example"
    assert not plugin.guard.leads_inside("site.example")


def test_budget_counts_each_host(plugin):
    b = plugin.guard.Budget(10, 4, "home.example", reserve=3)
    for _ in range(4):
        b.take("other.example")
    with pytest.raises(plugin.guard.Spent):
        b.take("other.example")
    for _ in range(3):
        b.take("home.example")
    with pytest.raises(plugin.guard.Spent):
        b.take("home.example")
    b.release()
    for _ in range(3):
        b.take("home.example")
    with pytest.raises(plugin.guard.Spent):
        b.take("home.example")
    assert b.used == 10 and b.hit


# ---- pages -----------------------------------------------------------------------------------


@pytest.mark.parametrize("name, media, frames", [
    ("frame", ["ad.mp4"], ["player.html"]), ("onlyframe", [], ["player.html"]),
    ("two", ["ad.mp4", "film.mp4"], []), ("js", ["film.m3u8"], []), ("player", ["film.m3u8"], [])])
def test_sample_pages(rd, name, media, frames):
    parsed = rd.parse_page((PAGES / f"{name}.html").read_text("utf-8"), "https://site.example/x.html")
    assert list(dict.fromkeys(links(parsed))) == [f"https://site.example/{m}" for m in media]
    assert parsed["frames"] == [f"https://site.example/{f}" for f in frames]


@pytest.mark.parametrize("body, found", [
    ('<video><source src="x.webm"><source src="x.mp4"></video>', ["https://site.example/a/x.webm", "https://site.example/a/x.mp4"]),
    ('<video data-src="/v.mp4"></video>', ["https://site.example/v.mp4"]),
    ("<VIDEO SRC='/v.mp4'></VIDEO>", ["https://site.example/v.mp4"]),
    ("<video src=/v.mp4 controls></video>", ["https://site.example/v.mp4"]),
    ('<video src="/plain"></video>', ["https://site.example/plain"]),
    ('<base href="https://cdn.example/d/"><video src="v.mp4"></video>', ["https://cdn.example/d/v.mp4"]),
    ('<iframe srcdoc="&lt;video src=&quot;/v.mp4&quot;&gt;"></iframe>', ["https://site.example/v.mp4"]),
    ('<meta property="og:video" content="https://cdn.example/v.mp4?a=1&amp;b=2">', ["https://cdn.example/v.mp4?a=1&b=2"]),
    (r'<script>x={"u":"https:\/\/cdn.example\/v.m3u8?a=1\u0026b=2"}</script>', ["https://cdn.example/v.m3u8?a=1&b=2"]),
    ("<script>x='https://cdn.example/v.mpd'</script>", ["https://cdn.example/v.mpd"]),
    ('<a href="/play?file=https://cdn.example/v.mp4">x</a>', ["https://cdn.example/v.mp4"]),
    ("<enclosure url=\"https://cdn.example/one.mp4\"/><enclosure url=\"https://cdn.example/two.mp4\"/>",
     ["https://cdn.example/one.mp4", "https://cdn.example/two.mp4"]),
    ('<!-- <video src="/plain"></video> -->', []),
    ('<script>"<video src=/plain>"</script>', []),
    ('<video src="blob:https://site.example/1"></video><video src="data:video/mp4;base64,AA"></video>', []),
    ('<video src="javascript:x.mp4"></video><video src="ftp://cdn.example/v"></video>', []),
    ("<script>a='v.mp4x'; b='v.mp4-old'</script>", []),
])
def test_links_of_a_page(rd, body, found):
    assert list(dict.fromkeys(links(rd.parse_page(body, HERE)))) == found


def test_json_ld(rd):
    data = {"@graph": [{"@type": "WebPage", "mainEntity": {"@type": ["VideoObject"], "name": "Deep\nname", "contentUrl": "/deep.mp4",
                                                          "duration": "PT1H2M3S", "thumbnailUrl": ["/t.jpg"]}},
                       {"@type": "VideoObject", "embedUrl": "https://player.example/1"}]}
    parsed = rd.parse_page(f'<script type="application/ld+json">{json.dumps(data)}</script>', HERE)
    item = next(m for m in parsed["media"] if m["via"] == "jsonld")
    assert item["urls"] == ["https://site.example/deep.mp4"] and item["duration"] == 3723
    assert (item["title"], item["image"]) == ("Deep name", "https://site.example/t.jpg")
    assert parsed["frames"] == ["https://player.example/1"]
    assert rd.ld_videos("[" * 100_000) == [] and rd.ld_videos("{bad") == []


def test_inner_links_are_left_out_and_counted(rd):
    body = ('<video src="http://127.0.0.1/a.mp4"></video><video src="http://router/b.mp4"></video><iframe src="http://10.0.0.1/"></iframe>'
            '<video src="http://nas.local/c.mp4" poster="http://10.0.0.2/p.jpg"></video><video src="/ok.mp4"></video>')
    parsed = rd.parse_page(body, HERE)
    assert set(links(parsed)) == {"https://site.example/ok.mp4"} and parsed["frames"] == []
    assert len(parsed["inside"]) == 4  # the picture is not one of them
    # on a machine of this network, its own links stay
    assert links(rd.parse_page('<video src="/a.mp4"></video>', "http://127.0.0.1:81/x"))[0] == "http://127.0.0.1:81/a.mp4"


def test_players_come_before_other_frames(rd):
    body = ('<iframe src="/ad1"></iframe><iframe src="/ad2"></iframe><iframe src="/player/1"></iframe>'
            '<iframe src="/x" allowfullscreen></iframe><iframe src="/banner.gif"></iframe>')
    assert [u.rpartition("example")[2] for u in rd.parse_page(body, HERE)["frames"]] == ["/x", "/player/1", "/ad1", "/ad2"]


def test_title_is_one_line(rd):
    parsed = rd.parse_page("<title>One\r\nERROR: [x] two\u202egnp.exe\x00\u2028three</title>", HERE)
    assert parsed["title"] == "One ERROR: [x] twognp.exe three"
    assert len(rd.clean("x" * 5000)) == 300
    video = '<video title="abc&#10;FILE|C:\\x&#10;ERROR: boo" src="/f.mp4"></video>'
    assert rd.parse_page(video, HERE)["media"][0]["title"] == "abc FILE|C:\\x ERROR: boo"


def hostile_pages(mb: int = 3 * 1024 * 1024) -> dict[str, Callable[[], str]]:
    """Each one is made only when its test runs: 3 MB, as much as is read of a page."""
    fill = lambda s: (s * (mb // len(s) + 1))[:mb]
    return {
        "endings": lambda: fill(".mp4"), "endings and quotes": lambda: fill('.mp4"'), "slashes": lambda: fill("/"), "http": lambda: fill("http://"), "one word": lambda: fill("a"),
        "long link": lambda: "https://x.example/" + fill("a/") + ".mp4", "video": lambda: fill("<video "), "video closed": lambda: fill("<video src=x>"),
        "iframe": lambda: fill("<iframe src=/x>"), "iframe open": lambda: fill("<iframe "), "source": lambda: fill("<source src='"), "script": lambda: fill("<script>"),
        "script open": lambda: fill("<script"), "comment": lambda: fill("<!--"), "attributes": lambda: fill("<video " + "a=b " * 1500 + ">"), "equals": lambda: "<video " + fill("="),
        "spaces": lambda: "<video src" + fill(" ") + "=x>", "quotes": lambda: fill('<iframe src="'), "entities": lambda: fill("&amp;"),
        "title": lambda: fill("<title>"), "meta": lambda: fill('<meta property="og:video" content="/x">'), "base": lambda: fill('<base href="/x/">'),
        "srcdoc": lambda: fill('<iframe srcdoc="<iframe srcdoc=\'x\'>">'), "json-ld": lambda: fill('<script type="application/ld+json">[[[[</script>'),
        "escapes": lambda: fill("\\/\\u0026.m3u8"),
        "open quote": lambda: fill("<iframe a=\">"), "one quote": lambda: fill("<iframe a='x' b=>")[:mb // 2] + '<iframe c="' + fill("<iframe>")[:mb // 2], "types": lambda: fill("type:'mp4' "),
        "setups": lambda: fill('jwplayer("a").setup({'), "files": lambda: fill("{file:'/x',type:'mp4'"), "ands": lambda: fill("&a"), "numbers": lambda: fill("&#1;"),
        "spaces and endings": lambda: fill('"/x y.mp4" '), "endings and spaces": lambda: fill(" .mp4"), "links in links": lambda: fill("https://a.mp4/"),
        "encoded links": lambda: fill("https%3A%2F%2Fa.mp4%2F"), "commas": lambda: fill("https://a.example/b.mp4,"), "backslashes": lambda: fill("\\") + ".mp4", "letters": lambda: fill("\\u00e1.mp4"),
        "scripts": lambda: fill("<script></script>"), "lazy": lambda: fill("<iframe " + "data-a-src=/x " * 500 + ">"), "og": lambda: fill('<meta property="og:video:url" content="/x">'),
        "semicolons": lambda: fill("https://a.example/b.mp4;"), "cdata": lambda: '<script type="application/ld+json">' + fill("<![CDATA[")[:500_000] + "</script>",
        "quoted ends": lambda: fill("<iframe a='>' "), "quoted ends of many tags": lambda: fill("".join(f"<{t} a='>' " for t in "video audio source iframe frame embed meta base title script".split())),
        "quoted ends in srcdoc": lambda: fill('<iframe srcdoc="' + "<iframe a='>' " * 600 + '">'), "endings in srcdoc": lambda: fill('<iframe srcdoc="' + ".mp4'" * 1600 + '">'),
        "endings in long srcdoc": lambda: fill('<iframe srcdoc="' + " .mp4" * 13000 + '">'), "small srcdoc": lambda: fill('<iframe srcdoc="x">'),
        "rows of backslashes": lambda: fill('"' + "\\" * 3000 + '/x.mp4"'), "backslashes and u": lambda: fill('"/' + "\\" * 7000 + 'u.mp4"'), "names and parameters": lambda: fill('"/' + ".mp4;" * 1500 + '/x" '),
        "letters in quotes": lambda: fill('"/' + "\\u0041.mp4" * 700 + 'x" '), "long hosts": lambda: fill('<video src="//' + "\u00e9" * 7900 + '/x.mp4">'), "dots": lambda: fill('<video src="/' + "../" * 2500 + 'x.mp4">'),
        "different entities": lambda: "".join(f"&#{i};" for i in range(mb // 9)), "tags of attributes": lambda: fill("<source " + "a=b " * 200 + ">"),
        "script far open": lambda: fill("<script") + ">", "tag far open": lambda: fill("<iframe ") + ">", "long values": lambda: fill("<iframe a='" + "x" * 200_000 + "'>"),
        "long pairs": lambda: fill("<iframe " + "a='x' " * 40_000 + ">"), "quote far": lambda: fill("<iframe src=>") + '"', "equal signs": lambda: "<video a" + fill("=") + "'>",
    }


@pytest.mark.parametrize("name", hostile_pages())
def test_hostile_page_is_fast(rd, name):
    """The slowest one takes less than a second here, and twice the text no more than about twice the time."""
    def seconds(mb: float) -> float:
        text = hostile_pages(int(mb * 1024 * 1024))[name]()
        start = time.process_time()
        assert not rd.parse_page(text, HERE)["late"]
        return time.process_time() - start

    whole = seconds(3)
    assert whole < 2
    for _ in range(3):  # a busy computer may be slow once, a bad expression always is
        if whole < 3 * max(seconds(1.5), 0.15):
            return
        whole = seconds(3)
    pytest.fail(f"{whole:.2f} s, and less than a third of it for half of the page")


def test_long_names_are_fast(rd):
    """The links of a page of 3 MB, each as long as a link may be."""
    def seconds() -> float:
        start = time.process_time()
        for row, end in ((".mp4;", "/x"), (".mp4", "/x"), (".mp4/", "x"), ("/", ".mp4;"), ("a1", "/x.mp4"), (";", ".mp4/")):
            link = "https://a.example/" + row * (7900 // len(row)) + end
            for _ in range(60):
                rd.media_ext(link), rd.identity(link), rd.plain_link(link)
        return time.process_time() - start

    assert any(seconds() < 2.5 for _ in range(3))  # a busy computer may be slow once, a bad expression always is


def test_long_links_are_compared_fast(plugin):
    """Each video of the page with each other one."""
    def seconds(turn) -> float:
        videos = [candidate(plugin.read, u := f"https://cdn.example/{turn}" + "/a" * 3700 + f"?n={10**6 + i}", content=None, urls=[u]) for i in range(30)]
        start = time.process_time()
        assert len(plugin.main.MatPageIE._tidy(videos)) == 30
        return time.process_time() - start

    assert any(seconds(turn) < 1.5 for turn in range(3))


def test_reading_a_page_has_an_end(plugin, rd):
    """Whatever takes long some day: between two steps the clock is looked at, and what was found until then counts."""
    body = '<video src="/film.mp4"></video>' + "<iframe src=/x>" * 1000 + '"/late.mp4"'
    assert not rd.parse_page(body, HERE)["late"]
    real, clock = rd._real_src, [0.0]
    rd.time, keep = types.SimpleNamespace(monotonic=lambda: clock[0]), rd.time
    rd._real_src = lambda a: clock.__setitem__(0, clock[0] + 1) or real(a)
    try:
        parsed = rd.parse_page(body, HERE, 3.5)
    finally:
        rd.time, rd._real_src = keep, real
    assert parsed["late"] and links(parsed) == ["https://site.example/film.mp4"] and clock[0] == 4
    page = object.__new__(plugin.main.MatPageIE)
    for end, late in ((time.monotonic() + 9, False), (time.monotonic() - 9, False)):  # a small page is read in any case
        page._end, page._cut = end, False
        assert page._parsed(body, HERE)["media"] and page._cut is late
    keep, rd.MAX_PARSE = rd.MAX_PARSE, -1
    try:
        assert page._parsed(body, HERE)["late"] and page._cut  # the scan is not complete then
    finally:
        rd.MAX_PARSE = keep


def test_link_for_the_app(rd):
    good = "https://a.example/x.mp4?token=1&a=%20b"
    assert rd.plain_link(good) == good == rd.plain_link(good.replace("a.ex", "me:word@a.ex"))
    for bad in ("ftp://a.example/x", "x.mp4", "https:///x", "https://a.example/a b", "https://a.example/a\u202eb", "https://a.example/" + "x" * 8000, "https://[x/"):
        assert rd.plain_link(bad) == "", bad


def test_names_stay_on_one_line(plugin):
    said = []
    downloader = types.SimpleNamespace(to_screen=lambda m, *a, **k: said.append((m, a, k)), to_stderr=lambda m: said.append(m))
    plugin.main._one_line_each(downloader)
    downloader.to_screen("[x] a\r\n[info] b\x85c\u2028d", True, quiet=False)
    downloader.to_stderr("WARNING: a\nMAT|b")
    assert said == [("[x] a [info] b c d", (True,), {"quiet": False}), "WARNING: a MAT|b"]


def test_heavy_page_keeps_its_film(rd):
    """What large sites really send: megabytes of JSON, some of it in the attributes of the tags that count."""
    state = json.dumps({"items": [{"id": i, "name": f"Film {i} > <b>", "link": f"/w/{i}?a=1&b=2"} for i in range(2000)]})
    held = html.escape(state)  # 200 KB
    page = "".join((f"<div data-state='{held}'><p>&nbsp;Phim &#7885;&agrave;</p></div>" * 6, f"<script>window.x = {state}</script>" * 6,
                    f'<iframe data-more="{held}" title="a > b" src="/embed/1" allowfullscreen></iframe>', "<meta name=x content=y>" * 1900,
                    f'<video data-setup="{held}" poster="/p.jpg"><source {"data-n=1 " * 100} src="/play" size="720"></video>',
                    f'<div data-item="{html.escape(json.dumps({"state": state, "src": "https://cdn.example/f.m3u8?a=1&b=2"}))}"></div>'))
    assert len(page) > 2_500_000
    parsed = rd.parse_page(page, HERE)
    assert parsed["frames"] == ["https://site.example/embed/1"]
    assert set(links(parsed)) == {"https://site.example/play", "https://cdn.example/f.m3u8?a=1&b=2"}


# ---- what the first bytes are ----------------------------------------------------------------


@pytest.mark.parametrize("head, kind", [
    (b"#EXTM3U\n", "hls"), (b"\xef\xbb\xbf\r\n#EXTM3U", "hls"), (b'<?xml version="1.0"?>\n<MPD xmlns="x">', "dash"),
    (b"<?xml version='1.0'?><!-- a --><MPD>", "dash"), (b'<?xml version="1.0"?><rss version="2.0">', "page"), (b"<!doctype html>", "page"),
    (b"  \n<html>", "page"), (b"plain words", "page"), ("<html>".encode("utf-16"), "page"), (b"\x00\x00\x00\x18ftypisom", "mp4"),
    (b"\x1a\x45\xdf\xa3\x01", "webm"), (b"%PDF-1.7", None), (b"\xff\xd8\xff\xe0", None), (b"", None), (b"PK\x03\x04", None)])
def test_first_bytes(rd, head, kind):
    assert rd.head_kind(head) == kind


def test_page_encodings(rd):
    text = "<title>Phim hay \u1ea5</title>"
    assert rd.decode_page(text.encode("utf-16"), "") == text
    assert rd.decode_page(text.encode(), "text/html; charset=utf-8") == text
    assert rd.decode_page("<meta charset=windows-1252>\u00e9".encode("cp1252"), "") == "<meta charset=windows-1252>\u00e9"
    assert rd.decode_page(b"<p>x", "text/html; charset=punycode") == "<p>x"  # takes minutes for a large page


# ---- playlists -------------------------------------------------------------------------------


def test_hls_facts(rd):
    media = "#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:4.5,\na.ts\n#EXTINF:3,x\nb.ts\n#EXT-X-ENDLIST"
    f = rd.read_hls(media)
    assert (f["kind"], f["duration"], f["live"], f["drm"], f["pieces"]) == ("media", 7.5, False, False, ["a.ts", "b.ts"])
    assert rd.read_hls(media.replace("#EXT-X-ENDLIST", ""))["live"]
    for line in ('#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x"', '#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,KEYFORMAT="com.microsoft.playready"',
                 '#EXT-X-SESSION-KEY:METHOD=AES-128,KEYFORMAT="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"', "#EXT-X-FAXS-CM:x"):
        assert rd.read_hls(media + "\n" + line)["drm"], line
    assert not rd.read_hls(media + '\n#EXT-X-KEY:METHOD=AES-128,URI="k"')["drm"]
    with pytest.raises(ValueError):
        rd.read_hls("#EXTINF:1,\na\n" * 100_001)


def test_two_segments_are_looked_at(rd):
    """Neither the first and the last nor the middle one: these are often the same in all episodes."""
    assert [rd.two_of(range(n)) for n in (0, 1, 2, 3, 6, 11)] == [[], [0, 0], [0, 1], [1, 2], [2, 4], [3, 7]]


def test_parts_of_one_file_are_in_the_print(rd):
    text = lambda n: f"#EXTM3U\n#EXTINF:4,\n#EXT-X-BYTERANGE:900@0\na.ts\n#EXTINF:4,\n#EXT-X-BYTERANGE:{n}@900\na.ts\n#EXT-X-ENDLIST"
    one, two = rd.read_hls(text(700)), rd.read_hls(text(701))
    assert one["duration"] == two["duration"] == 8 and one["print"] != two["print"] and one["print"] == rd.read_hls(text(700))["print"]


def test_long_playlist_has_the_same_print_in_part(rd):
    """A scan sees its start, the download all of it. Too little of it is no fingerprint."""
    text = "#EXTM3U\n" + "".join(f"#EXTINF:{3 + n % 3},\n{n}.ts\n" for n in range(5000)) + "#EXT-X-ENDLIST\n"
    part, whole = rd.read_hls(text[:len(text) // 2], True, True), rd.read_hls(text, True)
    assert part["print"] == whole["print"] is not None and whole["duration"] == 19999 and part["duration"] is None
    assert not part["live"] and not whole["live"] and part["kind"] == "media"
    assert rd.read_hls(text.replace("#EXTINF:3", "#EXTINF:6"), True)["print"] != whole["print"]
    assert rd.read_hls("#EXTINF:4,\na\n" * 999, True, True)["print"] is None
    with pytest.raises(ValueError):
        rd.read_hls("#EXTM3U\n" + "\n" * 9000, True, True)


@pytest.mark.parametrize("text, found", [
    ("https://cdn.example/f.m3u8?ref=https://a.example/", ["https://cdn.example/f.m3u8?ref=https://a.example/"]),
    ("https://p.example/?url=https://cdn.example/f.m3u8", ["https://cdn.example/f.m3u8"]),
    ("https://p.example/?url=https://cdn.example/f.m3u8&title=x", ["https://cdn.example/f.m3u8"]),
    ("https://p.example/?url=https%3A%2F%2Fcdn.example%2Ff.m3u8%3Fa%3D1&x=1", ["https://cdn.example/f.m3u8?a=1"]),
    ("https://p.example/through/https://cdn.example/f.m3u8", ["https://p.example/through/https://cdn.example/f.m3u8"]),
    ("https://a.example/a.mp4,https://b.example/b.mp4", ["https://a.example/a.mp4", "https://b.example/b.mp4"]),
    ("[360p]https://a.example/a.mp4,[720p]https://b.example/b.mp4", ["https://a.example/a.mp4", "https://b.example/b.mp4"]),
    ("https://a.example/a.mp4 or https://b.example/b.mp4", ["https://a.example/a.mp4", "https://b.example/b.mp4"]),
    (r"https:\\/\\/cdn.example\/f\u002em3u8 https:\\/\\/cdn.example\/phim-vi\u1ec7t.m3u8", ["https://cdn.example/phim-việt.m3u8"]),
    ("/films/Film (2024) 1.mp4", ["/films/Film (2024) 1.mp4"]), ("see /films/Film (2024) 1.mp4", ["1.mp4"]),
    ("https://cdn.example/f.mp4?t=" + "a1" * 2000, ["https://cdn.example/f.mp4?t=" + "a1" * 2000]),
    ("https://[2606:4700::1111]:8443/f.m3u8", None), ("https://cdn.example/f;v=1/a.m3u8;s=2", ["https://cdn.example/f;v=1/a.m3u8;s=2"]),
])
def test_links_in_a_script(rd, text, found):
    if found is None:
        found = [text]
    assert rd.text_links(f'<script>x = "{text}"</script>') == found


def test_public_ipv6_is_a_link(rd):
    p = rd.parse_page('<video src="https://[2606:4700::1111]:8443/f.mp4"></video><iframe src="http://[2606:4700::1111]/x"></iframe>'
                      '<video src="http://[fd00::1]/f.mp4"></video>', HERE)
    assert set(links(p)) == {"https://[2606:4700::1111]:8443/f.mp4"} and p["frames"] == ["http://[2606:4700::1111]/x"] and len(p["inside"]) == 1


@pytest.mark.parametrize("urls, heights, kept", [
    ("abcd", {}, "abcd"), ("abcdef", {}, "abef"), ("abcde", {"a": 240, "b": 360, "c": 480, "d": 720, "e": 1080}, "bcde")])
def test_few_sources(rd, urls, heights, kept):
    assert "".join(rd.few_sources(list(urls), heights)) == kept


@pytest.mark.parametrize("line, host, tls, good", [
    ("GET /player.html?url=https://a.example/x HTTP/1.1", "film.example", False, True),
    ("GET /player.html?url=https://a.example/x HTTP/1.1", "film.example", True, True),
    ("GET /p?u=http://127.0.0.1/ HTTP/1.1", "film.example", False, True), ("GET /through/http://127.0.0.1/ HTTP/1.1", "film.example", False, True),
    ("GET //127.0.0.1/x HTTP/1.1", "film.example", False, True),  # a path of film.example, whatever it looks like
    ("GET /p?u=https://film.example/ HTTP/1.1", "127.0.0.1", False, False), ("GET /p?u=https://film.example/ HTTP/1.1", "router", True, False),
    ("GET //film.example/ HTTP/1.1", "10.0.0.1", False, False), ("GET / HTTP/1.1", "[::1]:80", False, False),
    ("GET http://film.example/p?u=http://127.0.0.1/ HTTP/1.1", "film.example", False, True),
    ("GET HTTP://FILM.example:8443/ HTTP/1.1", "film.example", False, True),
    ("GET http://127.0.0.1/p?u=https://film.example/ HTTP/1.1", "film.example", False, False),
    ("GET HTTP://127.0.0.1/ HTTP/1.1", "film.example", False, False), ("GET http://film.example@10.0.0.1/ HTTP/1.1", "film.example", False, False),
    ("GET http:/127.0.0.1/ HTTP/1.1", "film.example", False, False), ("GET http:127.0.0.1 HTTP/1.1", "film.example", False, False),
    ("GET 127.0.0.1:80 HTTP/1.1", "film.example", False, False), ("GET router/x HTTP/1.1", "film.example", False, False),
    ("GET ?u=https://film.example/ HTTP/1.1", "film.example", False, False),
    ("CONNECT film.example:443 HTTP/1.1", "x", False, True), ("CONNECT 127.0.0.1:443 HTTP/1.1", "film.example", False, False),
    ("CONNECT [::1]:443 HTTP/1.1", "film.example", False, False), ("CONNECT router:443 HTTP/1.1", "film.example", False, False),
    ("OPTIONS * HTTP/1.1", "film.example", False, True), ("OPTIONS * HTTP/1.1", "127.0.0.1", False, False),
    ("GET  HTTP/1.1", "film.example", False, True), ("GET  HTTP/1.1", "127.0.0.1", False, False), ("GET / HTTP/1.1", "", False, False),
])
def test_host_of_a_request(plugin, line, host, tls, good):
    """What is in the path or the query is text; the host is the one that the request goes to."""
    guard = plugin.guard.Guard
    connection = types.SimpleNamespace(sock=types.SimpleNamespace(**({"getpeercert": None} if tls else {})))
    data = (line + "\r\n" + (f"Host: {host}\r\n" if host else "") + "\r\n").encode()
    kept, guard.blocked = guard.blocked, []
    try:
        if good:
            guard._request(connection, data)
        else:
            with pytest.raises(plugin.guard.Blocked):
                guard._request(connection, data)
        assert bool(guard.blocked) != good
    finally:
        guard.blocked = kept


@pytest.mark.parametrize("event", ["subprocess.Popen", "os.posix_spawn"])
@pytest.mark.parametrize("path, words, good", [
    ("/usr/bin/ffmpeg", ["ffmpeg", "-y", "-i", "file:/tmp/a.mp4", "/tmp/b.m4a"], True), ("/usr/bin/ffprobe", ["ffprobe", "-show_streams", "/tmp/a.mp4"], True),
    (b"/usr/bin/ffmpeg", (b"ffmpeg", b"-i", b"/tmp/a.mp4"), True), ("ffmpeg", ["ffmpeg", "-version"], True), (Path("/opt/deno"), ["deno", "run", "-"], True),
    ("/bin/sh", ["ffmpeg", "-c", "id"], False), ("/bin/sh", ["/bin/sh", "-c", "ffmpeg -version"], False), (b"/usr/bin/curl", [b"ffmpeg"], False),
    ("/usr/bin/ffmpeg", ["ffmpeg", "-i", "http://10.0.0.1/a.mp4", "x.mp4"], False), ("/usr/bin/ffmpeg", ["ffmpeg", "-i", "tcp:10.0.0.1:80"], False),
    ("/usr/bin/ffprobe", ["ffprobe", "https://a.example/a.mp4"], False), ("/tmp/ffmpeg/run", ["ffmpeg"], False), ("", ["wget", "x"], False)])
def test_programs_that_may_start(plugin, event, path, words, good):
    """Whatever way it is started: what counts is the file that runs, not what it is told to be called."""
    guard = plugin.guard.Guard
    kept, guard.on, guard.blocked = (guard.on, guard.blocked), True, []
    try:
        guard.hook("subprocess.Popen", ("/usr/bin/ffmpeg", ["ffmpeg", "-version"], None, None))  # one that was fine changes nothing
        if good:
            guard.hook(event, (path, words, {}))
        else:
            with pytest.raises(plugin.guard.Blocked):
                guard.hook(event, (path, words, {}))
        for other in ("os.system", "os.exec", "os.fork", "os.forkpty", "os.spawn", "os.startfile", "pty.spawn"):
            with pytest.raises(plugin.guard.Blocked):
                guard.hook(other, (path, words, {}))
    finally:
        guard.on, guard.blocked = kept


REAL_STARTS = """
import importlib.util, os, subprocess, sys
spec = importlib.util.spec_from_file_location("guard", sys.argv[1])
g = importlib.util.module_from_spec(spec); spec.loader.exec_module(g)
events = []
sys.addaudithook(lambda event, args: events.append(event) if event in ("subprocess.Popen", "os.posix_spawn") else None)
sys.addaudithook(g.Guard.hook)
g.Guard.on = True
own = sys.argv[2]  # a program with a name that is allowed
run = lambda words, **more: subprocess.run(words, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=False, **more).returncode
assert run([own, "-version"]) == 0 and events == ["subprocess.Popen", "os.posix_spawn"], events
assert run([os.fsencode(own), b"-version"]) == 0 and run(["x", "-version"], executable=own) == 0 and not g.Guard.blocked, g.Guard.blocked
def refused(start):
    n = len(g.Guard.blocked)
    try:
        start()
    except g.Blocked:
        return len(g.Guard.blocked) == n + 1
assert refused(lambda: run([own, "-i", "http://10.0.0.1/a.mp4"])) and refused(lambda: run(["/bin/true"])) and refused(lambda: run("true", shell=True))
assert refused(lambda: os.posix_spawn("/bin/true", [own], os.environ)) and refused(lambda: os.posix_spawnp("true", ["true"], os.environ))
assert refused(os.fork) and refused(lambda: os.system("true")) and refused(lambda: os.execv("/bin/true", ["true"]))
assert refused(lambda: os.spawnv(os.P_WAIT, "/bin/true", ["true"]))
print("fine")
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only there a program is started with posix_spawn")
def test_programs_that_really_start(tmp_path):
    """In a process of its own: a hook stays until its end."""
    own = tmp_path / "ffmpeg"
    own.symlink_to("/bin/true")
    r = subprocess.run([sys.executable, "-c", REAL_STARTS, str(FOLDER / "_mat_guard.py"), str(own)], capture_output=True, text=True)
    assert r.stdout == "fine\n", r.stderr


def test_links_with_capitals(rd):
    page = """<video src="HTTPS://CDN.example/a.mp4"></video><iframe src="Http://player.example/x"></iframe>
        <video src="FTP://cdn.example/b.mp4"></video><video src="FILE:///c:/c.mp4"></video><script>x="u=HTTPS://c3.cdn.example/d.m3u8"</script>"""
    p = rd.parse_page(page, HERE)
    assert {u for m in p["media"] for u in m["urls"]} == {"https://CDN.example/a.mp4", "https://c3.cdn.example/d.m3u8"}
    assert p["frames"] == ["http://player.example/x"]


def test_links_are_written_out(rd):
    """What the plugin asks for, and what it gives away, has no spaces and an ASCII host."""
    p = rd.parse_page("""<video src=" /a b/film one.mp4 "></video><video src="https://phimhay-vi\u1ec7t.test:8443/x.mp4?a=1"></video>
        <iframe src="//PLAYER.phimhay-vi\u1ec7t.test/e m"></iframe>""", HERE)
    host = "phimhay-vi\u1ec7t.test".encode("idna").decode()
    assert {u for m in p["media"] for u in m["urls"]} == {"https://site.example/a%20b/film%20one.mp4", f"https://{host}:8443/x.mp4?a=1"}
    assert p["frames"] == [f"https://player.{host}/e%20m"]


def test_hls_master(rd):
    text = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="s",NAME="English",DEFAULT=YES,URI="s.m3u8"\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="t",NAME="x",URI="t.m3u8"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=2000,RESOLUTION=1280x720,CODECS="avc1.64001f,mp4a.40.2",AUDIO="s"\nhi.m3u8\n'
            "#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=640x360\nlo.m3u8\n")
    f = rd.read_hls(text)
    assert (f["kind"], [u for _a, u in f["streams"]], f["sizes"]) == ("master", ["hi.m3u8", "lo.m3u8"], [(1280, 720), (640, 360)])
    assert [s["URI"] for s in f["sounds"]] == ["s.m3u8"]
    again = rd.read_hls(rd.write_master(f))
    assert again["streams"][0][0]["CODECS"] == "avc1.64001f,mp4a.40.2" and again["sounds"] == f["sounds"] and again["sizes"] == f["sizes"]


def hostile_playlists(mb: int = 16 * 1024 * 1024) -> dict[str, Callable[[], str]]:
    """As much as a download may read."""
    fill = lambda s: (s * (mb // len(s) + 1))[:mb]
    return {
        "key": lambda: "#EXTM3U\n" + fill("#EXT-X-KEY:"), "key lines": lambda: fill("#EXT-X-KEY:METHOD=X\n"), "inf": lambda: fill("#EXTINF:"), "inf lines": lambda: fill("#EXTINF:1,\na\n"),
        "stream": lambda: fill("#EXT-X-STREAM-INF:"), "stream lines": lambda: fill("#EXT-X-STREAM-INF:BANDWIDTH=1\na\n"), "media": lambda: fill('#EXT-X-MEDIA:TYPE=AUDIO,URI="\n'),
        "capitals": lambda: "#EXT-X-STREAM-INF:" + fill("A"), "quotes": lambda: "#EXT-X-MEDIA:" + fill('A="'), "empty": lambda: fill("\n"), "attributes": lambda: "#EXT-X-KEY:" + fill("A=,")}


@pytest.mark.parametrize("name", hostile_playlists())
def test_hostile_playlist_is_fast(rd, name):
    text = hostile_playlists()[name]()
    start = time.process_time()
    for read in (rd.check_playlist, rd.read_hls):
        try:
            read(text)
        except ValueError:
            pass
    assert time.process_time() - start < 6  # half of it here


# ---- DASH ------------------------------------------------------------------------------------

NS = 'xmlns="urn:mpeg:dash:schema:mpd:2011"'
MANY = "900000000"


def mpd(segments: str, streams: int = 1, length: str = "PT60S", periods: int = 1, before: str = "", ns: str = NS) -> str:
    each = "".join(f'<Representation id="v{i}" bandwidth="{1000 + i}" width="640" height="360"/>' for i in range(streams))
    period = f'<Period>{before}<AdaptationSet mimeType="video/mp4">{segments}{each}</AdaptationSet></Period>'
    return f'<MPD {ns} type="static" mediaPresentationDuration="{length}">{period * periods}</MPD>'


def timeline(rows: str) -> str:
    return f'<SegmentTemplate timescale="1000" initialization="i.mp4" media="s$Number$.m4s"><SegmentTimeline>{rows}</SegmentTimeline></SegmentTemplate>'


def numbered(**attrs) -> str:
    return "<SegmentTemplate " + " ".join(f'{k}="{v}"' for k, v in attrs.items()) + ' media="s$Number$.m4s"/>'


BOMBS = {
    "base": mpd(timeline(f'<S t="0" d="1" r="{MANY}"/>')),
    "single quotes": mpd(timeline(f"<S t='0' d='1' r='{MANY}'/>")),
    "13 digits": mpd(timeline('<S t="0" d="1" r="9000000000000"/>')),
    "space": mpd(timeline(f'<S t="0" d="1" r=" {MANY}"/>')),
    "underscores": mpd(timeline('<S t="0" d="1" r="900_000_000"/>')),
    "far away": mpd(timeline(f'<S t="{"0" * 320}" d="1" r="{MANY}"/>')),
    "prefix": mpd(timeline(f'<m:S t="0" d="1" r="{MANY}"/>'), ns=NS + ' xmlns:m="urn:mpeg:dash:schema:mpd:2011"'),
    "many streams": mpd(timeline('<S t="0" d="1" r="99000"/>'), streams=2000),
    "short segments": mpd("<SegmentTemplate timescale='1000000' duration='1' media='s$Number$.m4s'/>"),
    "scale of the period": mpd(numbered(duration=2), before='<SegmentTemplate timescale="1000000"/>', length="PT24H"),
    "length with colons": mpd(numbered(timescale=1000000, duration=1), length="99:00:00"),
    "many numbered streams": mpd(numbered(timescale=1000, duration=1000), length="PT27H", streams=2000),
    "many periods": mpd(numbered(timescale=1000, duration=1000), length="PT27H", periods=2000),
    # not among the ways that were found first
    "length from the stream before": (f'<MPD {NS}><Period><AdaptationSet mimeType="video/mp4"><Representation id="a"><SegmentTemplate media="$Number$"><SegmentTimeline><S d="900000000"/></SegmentTimeline></SegmentTemplate></Representation>'
                                      '<Representation id="b"><SegmentTemplate media="$Number$" duration="1"/></Representation></AdaptationSet></Period></MPD>'),
    "wide numbers": mpd('<SegmentTemplate media="s$Number%0300000000d$.m4s" duration="60"/>'),
    "long names": mpd(f'<SegmentTemplate media="s$Number${"a" * 9000}.m4s" duration="1"/>'),
    "odd length": mpd(numbered(duration=1), length="soon"),
    "no scale": mpd(numbered(timescale=0, duration=1)),
    "minus": mpd(numbered(timescale=-1, duration=1)),
    "not a number": mpd(numbered(timescale=1, duration="nan")),
}


@pytest.mark.parametrize("name", BOMBS)
def test_segments_are_counted_on_the_tree(plugin, name):
    doc = ET.fromstring(BOMBS[name])
    start = time.process_time()
    with pytest.raises(plugin.error, match="MATPICK dash: ") as caught:
        plugin.extractor()._parse_mpd_periods(doc)
    assert caught.value.expected and time.process_time() - start < 2


@pytest.mark.parametrize("text, count", [
    (mpd(timeline('<S t="0" d="4000" r="14"/>')), 15),
    (mpd(timeline('<S t="0" d="4000" r="-1"/>')), 1),
    (mpd(timeline('<S t="0" d="4000" r="-1"/>'), periods=3), 3),
    (mpd(timeline('<S t="0" d="4000" r="99"/><S d="2000"/>'), streams=6, periods=20), 12120),
    (mpd(numbered(timescale=1000, duration=4000), length="PT4H", streams=8), 28800),
    (mpd(numbered(timescale=1000, duration=4000), length="PT0S"), 0),
    ("<MPD><Period><AdaptationSet mimeType='video/mp4'><Representation id='1'><BaseURL>film.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>", 0),
    ("<MPD><Period><AdaptationSet mimeType='video/mp4'><Representation><SegmentList duration='4'>" + "<SegmentURL media='a'/>" * 30
     + "</SegmentList></Representation></AdaptationSet></Period></MPD>", 30),
], ids=["timeline", "r=-1", "r=-1 in several periods", "several periods", "film of four hours", "no length", "one file", "list"])
def test_normal_mpd_is_not_refused(plugin, text, count):
    doc = ET.fromstring(text)
    assert plugin.extractor()._parse_mpd_periods(doc) == "read"
    assert count <= plugin.read.mpd_segments(doc, _parse_duration) <= count + 200


def test_dash_facts(rd):
    doc = rd.read_xml('<?xml version="1.0" encoding="utf-8"?>' + mpd(timeline('<S d="4000" r="14"/>'), streams=2))
    f = rd.read_dash(doc)
    assert (f["duration"], f["live"], f["drm"], f["sizes"]) == (60, False, False, [(640, 360)] * 2)
    assert rd.read_dash(ET.fromstring('<MPD type="dynamic"/>'))["live"]
    assert rd.read_dash(ET.fromstring('<m:MPD xmlns:m="x"><m:Period><m:AdaptationSet><m:ContentProtection/></m:AdaptationSet></m:Period></m:MPD>'))["drm"]
    for text in ('<!DOCTYPE MPD [<!ENTITY a "b">]><MPD/>', "<MPD", ""):
        with pytest.raises(ValueError):
            rd.read_xml(text)


# ---- files -----------------------------------------------------------------------------------


def box(name: bytes, body: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(body), name) + body


def mp4(seconds: int = 61, size=(1280, 720), version: int = 0) -> bytes:
    times = struct.pack(">QQIQ", 0, 0, 1000, seconds * 1000) if version else struct.pack(">IIII", 0, 0, 1000, seconds * 1000)
    header = bytes([version, 0, 0, 0]) + times + bytes(80)
    track = box(b"trak", box(b"tkhd", bytes(76) + struct.pack(">II", size[0] << 16, size[1] << 16)))
    return box(b"moov", box(b"mvhd", header) + track)


def reader(data: bytes, calls: list | None = None):
    def read(offset, length):
        if calls is not None:
            calls.append(offset)
        return data[offset:offset + length]
    return read


@pytest.mark.parametrize("version", [0, 1])
def test_mp4_facts(rd, version):
    head, body = box(b"ftyp", b"isom" * 4), box(b"mdat", bytes(300_000))
    for data in (head + mp4(version=version) + body, head + body + mp4(version=version)):
        calls = []
        f = rd.read_mp4(reader(data, calls), len(data))
        assert (f["duration"], f["sizes"]) == (61, [(1280, 720)]) and len(calls) <= 3


@pytest.mark.parametrize("data", [
    b"", box(b"ftyp"), (box(b"ftyp") + mp4())[:36], struct.pack(">I4s", 3, b"moov") + bytes(50), struct.pack(">I4sQ", 1, b"mdat", 2**63) + bytes(50),
    struct.pack(">I4s", 0xFFFFFFFF, b"mdat"), box(b"free") * 5000, box(b"moov", box(b"mvhd", bytes(100))), b"\x00\x00\x00\x01moov" + bytes(8),
    box(b"moov", struct.pack(">I4s", 0, b"trak") + bytes(40))],
    ids=["empty", "no moov", "cut", "box of 3 bytes", "box of 2^63", "box past the end", "5000 boxes", "zeros", "box of 1", "no track"])
def test_broken_or_lying_mp4(rd, data):
    calls = []
    f = rd.read_mp4(reader(data, calls), len(data))
    assert not f.get("duration") and f["sizes"] == [] and len(calls) <= 5


def test_webm_facts(rd):
    info = b"\x15\x49\xa9\x66\x90" + b"\x2a\xd7\xb1\x83" + (1_000_000).to_bytes(3, "big") + b"\x44\x89\x88" + struct.pack(">d", 61_500.0)
    tracks = b"\x16\x54\xae\x6b\x90" + b"\xb0\x82" + (1280).to_bytes(2, "big") + b"\xba\x82" + (720).to_bytes(2, "big")
    index = b"\x53\xab\x84\x16\x54\xae\x6b\x53\xac\x82\x01\xb0\xba\x81\x07"
    f = rd.read_webm(b"\x1a\x45\xdf\xa3" + index + info + tracks)
    assert (f["duration"], f["sizes"]) == (61.5, [(1280, 720)])
    for cut in range(0, len(info), 3):
        rd.read_webm(b"\x1a\x45\xdf\xa3" + info[:cut])
    assert rd.read_webm(b"\x16\x54\xae\x6b\xb0") == {"sizes": []}


# ---- the generic extractor saw the same videos -----------------------------------------------------


def _seen(plugin, videos, names, count=None):
    """"" when the videos of now go with the *names* of the first pass, else the code of the error."""
    page = object.__new__(plugin.main.MatPageIE)
    link = types.SimpleNamespace(ie_key=lambda: "Films", get_temp_id=lambda url: url.rpartition("=")[2])
    page._dedicated = lambda url: link if url.startswith("https://films.example/") else None
    page._downloader = types.SimpleNamespace(get_info_extractor=lambda key: link)
    want = re.fullmatch(r"([0-9a-f]{12})-([0-9]{1,2})-([0-9]{0,12})",
                        f"{plugin.read.digest('gen', *names)}-{len(names) if count is None else count}-")
    try:
        page._compare({"_type": "playlist", "entries": videos}, want)
    except _ExtractorError as exc:
        return re.search(r"MATPICK ([a-z]+)", str(exc))[1]
    return ""


A, B, C = ({"_type": "url", "url": f"https://films.example/?v={n}"} for n in "abc")


@pytest.mark.parametrize("now, names, why", [
    ([A, B], ["a", "b"], ""),  # the first pass opened them
    ([A, B], [A["url"], B["url"]], ""),  # it listed their links only
    ([{"id": "x"}, B], ["x", B["url"]], ""), ([{**A, "id": "x"}, B], ["x", B["url"]], ""),
    ([{"_type": "url", "url": "//films.example/?v=a"}], [A["url"]], ""),  # yt-dlp completes the link
    ([A, C], [A["url"], B["url"]], "gone"), ([A, C], ["a", "b"], "gone"),
    ([B, A], [A["url"], B["url"]], "gone"), ([B, A], ["a", "b"], "gone"),
    ([A], [A["url"], B["url"]], "gone"), ([A, B, C], [A["url"], B["url"]], "gone"),
    ([{**A, "id": "x"}, B], [A["url"], B["url"]], "gone"),  # a link counts only where there is no id
    ([A, {}], [A["url"], ""], "gone"), ([{}], [""], "gone"), ([{"_type": "url", "url": ""}], [""], "gone"),
    ([{"_type": "url", "url": "https://else.example/"}], [""], "gone")])
def test_first_pass_is_compared_place_by_place(plugin, now, names, why):
    assert _seen(plugin, now, names) == why


# ---- keys ------------------------------------------------------------------------------------


def candidate(rd, url: str, length: float | None = 61.0, content: str | None = "same", **more) -> dict:
    exact, loose = rd.identity(url)
    return {"exact": exact, "loose": loose, "duration": length, "print": rd.digest(content) if content else None, **more}


TOKENS = ("https://c1.cdn.example/v/5f2a9c81b7e34d60aa/film.m3u8?token=aaa&expires=1700000000", "https://c2.cdn.example/v/0c7d1e9f3b8a4526dd/film.m3u8?token=bbb&expires=1800000000")


def test_identity(rd):
    a = "https://cdn.example/film.mp4"
    assert rd.identity(a) == rd.identity(a + "?token=1&sig=2") == rd.identity("https://cdn.example:443/film.mp4")
    assert rd.identity(a)[0] == rd.identity(a + "?e=1700000000")[0] and rd.alike(rd.identity(a)[1], rd.identity(a + "?e=1700000000")[1])
    assert rd.identity(a + "?t=1") != rd.identity(a + "?t=2")
    assert rd.identity(a + "?a=1&b=2") == rd.identity(a + "?b=2&a=1")
    one, two = map(rd.identity, TOKENS)
    assert one[0] != two[0] and one[1] == two[1]
    assert rd.identity("https://cdn.example/s01e01/film.mp4")[1] != rd.identity("https://cdn.example/s01e02/film.mp4")[1]


def signatures(n: int = 200) -> list[str]:
    """MD5 in base64 for a link, as web servers check it."""
    some = random.Random(20261223)
    return [base64.urlsafe_b64encode(some.randbytes(16)).decode().rstrip("=") for _ in range(n)]


@pytest.mark.parametrize("form", ["film.mp4?st={}&e=1700000000", "film.mp4?e=1700000000&lang=vi&id=48213&md={}", "{}/1700000000/film.mp4", "v/{}/index.m3u8?q=720"])
def test_new_signature_is_the_same_video(rd, form):
    first, *others = ("https://cdn.example/" + form.format(s).replace("1700000000", str(1700000000 + i)) for i, s in enumerate(signatures()))
    key, found = rd.make_key(candidate(rd, first)), [candidate(rd, x) for x in others]
    missed = [c for c in found if rd.choose(key, [c])[0] is not c]
    assert len(missed) <= (0 if "={}" in form else 2)  # in a path one of some hundred looks like a name
    assert not [c for c in others if rd.choose(key, [candidate(rd, c, content="other")])[0]]


@pytest.mark.parametrize("one, two", [("s=0a1b2c", "s=99ffe1"), ("r=0.8392716", "r=0.11"), ("_=1700000000.123", "_=1700000777.9"), ("st=abc+def/ghi", "st=x/yz+w"), ("cache=12345", "cache=99999"), ("t=4821", "t=9f3a"), ("t=abcd", "t=1234"), ("s=12ab", "s=abcd")])
def test_new_random_number_is_the_same_video(rd, one, two):
    a, b, ad = (candidate(rd, "https://cdn.example/film.mp4?" + q, content=c) for q, c in ((one, "film"), (two, "film"), (two + "9", "ad")))
    assert a["exact"] != b["exact"] and rd.choose(rd.make_key(a), [ad, b]) == (b, "loose")
    assert rd.choose(rd.make_key(a), [ad]) == (None, "gone")
    assert rd.choose(rd.make_key({**a, "print": None}), [b]) == (None, "gone")


@pytest.mark.parametrize("one, two", [("id=1", "id=2"), ("s=1&e=5", "s=2&e=5"), ("q=720", "q=1080"), ("v=48213", "v=48214"), ("t=12", "t=13"), ("lang=vi", "lang=en"), ("a=1", "b=1"), ("a=1", "a=1&b=1")])
def test_another_number_is_another_video(rd, one, two):
    """Whatever the content says: two episodes may be equally long."""
    a, b = (candidate(rd, f"https://cdn.example/film.m3u8?{q}&st={s}") for q, s in zip((one, two), signatures(2)))
    assert not rd.alike(a["loose"], b["loose"]) and rd.choose(rd.make_key(a), [b]) == (None, "gone")


def test_equal_videos_with_long_numbers(plugin):
    """Nobody can say whether ``n`` is a token: with the same content only the address counts, with another one that decides."""
    rd = plugin.read
    links = [f"https://cdn.example/film.mp4?n={n}" for n in (48211, 48212, 48213)]
    kept = plugin.main.MatPageIE._tidy([candidate(rd, x, content=c, urls=[x]) for x, c in zip(links, ("one", "one", "two"))])
    assert [c["strict"] for c in kept] == [True, True, False]
    assert rd.choose(rd.make_key(kept[0]), kept[1:]) == (None, "gone") and rd.choose(rd.make_key(kept[2]), kept)[0] is kept[2]


@pytest.mark.parametrize("token, count, asked, good", [("kQbFhYpLmWsTzRcVnXgJdA", 8, 8, True), ("kQbFhYpLmWsTzRcVnXgJdA", 9, 0, False), ("0c7d1e9f3b8a4526dd", 20, 1, True)])
def test_how_many_are_read_again(plugin, token, count, asked, good):
    """Up to eight that may be the one; of more than that only those where nothing but a known kind of token has changed."""
    rd, main, read = plugin.read, plugin.main.MatPageIE, []
    page = lambda t: [candidate(rd, u := f"https://cdn.example/{t}/f.mp4?n={48211 + i}", content=str(i), urls=[u], high=0) for i in range(count)]
    videos = page(token)
    for c in videos:
        c["of"] = c

    def facts(c, _key):
        read.append(c)
        c["kind"] = "mp4"
        return c

    me = types.SimpleNamespace(_known={}, _parallel=lambda jobs: [job() for job in jobs], _facts=facts, _look=lambda _videos, _key=None: [], _again=lambda job: job(), _together=main._together, _summary=main._summary)
    chosen, _why = main._match(me, rd.make_key(page("5f2a9c81b7e34d60aa")[3]), videos, stop=False)
    assert len(read) == asked and (chosen and chosen["exact"]) == (videos[3]["exact"] if good else None)


def _odd_tokens(r: random.Random) -> list:
    """Makers of a random part of a link: some of these look like a token every time, some only now and then, some never."""
    text = lambda letters, n: "".join(r.choice(letters) for _ in range(n))
    low = "abcdefghijkmnpqrstuvwxyz"
    return [lambda: "r=" + text(low + low.upper() + "0123456789", 22), lambda: "r=" + text(low + "0123456789", 16), lambda: "s=" + text("0123456789abcdef", 6),
            lambda: "r=0." + text("0123456789", 15), lambda: "_=" + text("0123456789", r.choice((8, 9, 10))), lambda: "token=" + text(low, 9), lambda: ""]


def test_never_another_film(plugin):
    """Pages with several films whose names look like tokens, all equally long, next to real tokens. The chosen one is gone,
    or not answering, or still there: another one never comes."""
    rd, main, r = plugin.read, plugin.main.MatPageIE, random.Random(20)
    names = [lambda: "id=" + str(uuid.UUID(int=r.getrandbits(128))), lambda: f"id={r.randrange(10**8, 10**10)}", lambda: f"film={r.randrange(10**4, 10**8)}",
             lambda: f"k={r.getrandbits(96):x}", lambda: f"id={r.randrange(1, 99)}"]
    count = collections.Counter()
    for turn in range(1000):
        name, token, host = r.choice(names), r.choice(_odd_tokens(r)), r.choice(("https://cdn.example/get.mp4", "https://cdn.example/{:x}/get.mp4"))
        films = [name() for _ in range(r.randint(1, 6))]
        told = r.random() < 0.85  # the server says how large its files are
        cased = r.choice(("there", "gone", "busy"))

        def visit(which):
            out = []
            for f in which:
                url = host.format(r.getrandbits(128)) + "?" + "&".join(filter(None, (f, token())))
                out.append(candidate(rd, url, content=f if told else None, urls=[url], film=f, high=0, page="", title=""))
            for c in out:
                c["of"] = c
            return out

        listed = main._tidy(visit(films))
        chosen = r.choice(listed)
        if chosen["twin"]:
            continue  # shown, but it cannot be chosen
        now = visit([f for f in films if cased != "gone" or f != chosen["film"]])
        r.shuffle(now)

        def facts(c, _key):
            if cased == "busy" and c["film"] == chosen["film"]:
                raise _RequestError("HTTP Error 503: x", 503)
            c["kind"] = "mp4"
            return c

        def run(jobs):
            out = []
            for job in jobs:
                try:
                    out.append(job())
                except _RequestError as exc:
                    out.append(exc)
            return out

        def stop(results, _text):
            raise _ExtractorError(",".join(plugin.main._why_unread(x) for x in results))

        me = types.SimpleNamespace(_known={}, _parallel=run, _facts=facts, _look=lambda _videos, _key=None: [], _again=lambda job: job(), _together=main._together, _summary=main._summary, _stop_unread=stop)
        try:
            got = main._match(me, rd.make_key(chosen), now)[0]
            why = got and got["film"]
        except _ExtractorError as exc:
            got, why = None, str(exc)
        assert got is None or got["film"] == chosen["film"] and cased == "there", (turn, cased, chosen, got)
        alone = len(films) == 1
        count[cased, "alone" if alone else "told" if told else "untold", bool(got)] += 1
        if cased == "there" and told:
            assert got, (turn, chosen, now, why)
    assert count["there", "told", True] > 100 and count["gone", "told", False] > 100 and count["busy", "told", False] > 100, count


@pytest.mark.parametrize("one, two", [("k=3f2b8c1e-7d4a-4e9b-9c55-1a2b3c4d5e6f", "k=8a7b6c5d-1e2f-4a3b-8c9d-0f1e2d3c4b5a"), ("n=123456789", "n=123456790")])
def test_long_number_of_a_film(plugin, one, two):
    rd = plugin.read
    a, b = plugin.main.MatPageIE._tidy([candidate(rd, f"https://cdn.example/f.mp4?{q}", content=q, urls=[f"https://cdn.example/f.mp4?{q}"]) for q in (one, two)])
    assert a["exact"] == b["exact"] and rd.KEY_RE.fullmatch(key := rd.make_key(a)) and rd.read_key(key)["length"] == 61
    assert rd.choose(key, [b, a]) == (a, "exact") and rd.choose(key, [b]) == (None, "another video") == rd.choose(key, [{**b, "print": None}])
    for query, good in ((one, False), ("e=1700000000", True), (f"token={one[2:]}&id=7", True), ("", True)):
        only = candidate(rd, u := "https://cdn.example/f.mp4?" + query, content="old", urls=[u])
        plugin.main.MatPageIE._tidy([only])  # the only film of the page may have been encoded again
        changed = {**only, "print": rd.digest("new")}
        assert rd.choose(rd.make_key(only), [changed])[0] is (changed if good else None) and rd.choose(rd.make_key(only), [only])[0] is only
        assert rd.choose(rd.make_key(only), [changed], alone=False)[0] is None
    # nothing in the link that may be a token: it is the same one without its content
    c, d = plugin.main.MatPageIE._tidy([candidate(rd, u := f"https://cdn.example/f.mp4?n={n}", content=None, urls=[u]) for n in (48211, 48212)])
    assert rd.choose(rd.make_key(c), [d, c]) == (c, "exact") and rd.choose(rd.make_key(c), [d])[0] is None


@pytest.mark.parametrize("links, good", [
    (("https://cdn.example/{}/get.mp4?expires=1700000{}", "https://cdn.example/{}/get.mp4?expires=1700000{}"), True), (("https://cdn.example/get.mp4?film=1234{}&st=kQbFhYpLmWsTzRcVn1gJ{}",) * 2, True),
    # the name of the film may be what was left out, or the other one may come from this machine the next time
    (("https://cdn.example/get.mp4?k=3f2b8c1e-7d4a-4e9b-9c55-1a2b3c4d{}&e=1700000{}", "https://cdn.example/get.mp4?k=a-film-of-the-sea-{1}&e=1700000{1}"), False),
    (("https://cdn1.example/get.mp4?token=a{}&e=1700000{}", "https://cdn2.example/get.mp4?token=b{}&e=1700000{}"), False)])
def test_film_of_unknown_content(plugin, links, good):
    """Of two films with similar links, on a server that does not say how large they are."""
    rd = plugin.read
    a, b = (candidate(rd, u := x.format(*n), content=None, urls=[u]) for x, n in zip(links, (("0c7d1e9f3b8a4526dd", 111), ("5f2a9c81b7e34d60aa", 222))))
    assert rd.alike(a["loose"], b["loose"]) and a["exact"] != b["exact"]
    plugin.main.MatPageIE._tidy([a, b])
    assert not a["twin"] and rd.choose(rd.make_key(a), [b, a])[0] is (a if good else None) and rd.choose(rd.make_key(a), [b])[0] is None


@pytest.mark.parametrize("name, good", [("k=3f2b8c1e-7d4a-4e9b-9c55-1a2b3c4d5e6{}", False), ("id=3f2b8c1e-7d4a-4e9b-9c55-1a2b3c4d5e6{}", True), ("n=4821{}", True)])
def test_other_source_of_another_film(plugin, name, good):
    """Two films with two sources each. The first source of both is gone: does the other one belong to the chosen film?"""
    rd, main = plugin.read, plugin.main.MatPageIE
    film = lambda i: [candidate(rd, u, content=u, urls=[u], high=0, page="", title="") for u in (
        f"https://cdn.example/f.mp4?{name.format(i)}", f"https://cdn.example/{i}.webm")]
    videos = film(1) + film(2)
    for i, c in enumerate(videos):
        c["of"] = videos[i // 2 * 2]
    key = rd.make_key(main._tidy([{**videos[0]}, {**videos[2]}])[0])

    def facts(c, _key):
        c["kind"] = "mp4"
        return c if ".webm" in c["urls"][0] else None

    me = types.SimpleNamespace(_known={}, _parallel=lambda jobs: [job() for job in jobs], _facts=facts, _look=lambda _videos, _key=None: [], _again=lambda job: job(), _together=main._together, _summary=main._summary)
    for order in (videos, videos[2:] + videos[:2]):
        for c in order:
            c.pop("kind", None)
        me._known.clear()
        got = main._match(me, key, order, stop=False)[0]
        assert (got and got["urls"]) == (["https://cdn.example/1.webm"] if good else None)


NAMED = ("id", "v", "Video_ID", "movie", "film-id", "ep", "file", "uuid", "slug")


@pytest.mark.parametrize("name", NAMED)
@pytest.mark.parametrize("one, two", [("3f2b8c1e-7d4a-4e9b-9c55-1a2b3c4d5e6f", "8a7b6c5d-1e2f-4a3b-8c9d-0f1e2d3c4b5a"), ("1234567890", "1234567891"), ("QwErTyUi12OpAs34DfGh", "ZxCvBn56MaSd78FgHjKl")])
def test_what_names_a_video_is_no_token(rd, name, one, two):
    a, b = (candidate(rd, u := f"https://cdn.example/v.m3u8?{name}={x}&e=1700000000", content="one", urls=[u]) for x in (one, two))
    assert a["exact"] != b["exact"] and rd.identity(a["urls"][0]) == rd.identity(a["urls"][0].replace("1700000000", "1700009999"))
    assert rd.choose(rd.make_key(a), [b, a]) == (a, "exact")
    # is it another one at each visit after all? Then the content still tells
    assert rd.choose(rd.make_key(a), [b]) == (b, "loose") and rd.choose(rd.make_key({**a, "print": None}), [b]) == (None, "gone")


def test_another_film_is_not_a_quality(plugin):
    """What the main playlist of one film names is no line of the list, but a film with a long name in the same place is."""
    rd, link = plugin.read, "https://cdn.example/v.m3u8?k={}".format
    main, low, other, second = (candidate(rd, u, content=u, urls=[u]) for u in map(link, (uuid.UUID(int=n * 7**40) for n in (1, 2, 3, 4))))
    for c in (main, second):
        c |= {"master": {}, "variants": {rd.quality(low["urls"][0]), rd.quality(second["urls"][0])}}
    assert main["exact"] == low["exact"] == other["exact"]
    assert plugin.main.MatPageIE._tidy([main, low, other, second]) == [main, other, second]


class _Answer:
    def __init__(self, url, data, asked, told):
        self.url, self.status, self.headers, self._data = url, 200, {}, data
        if m := re.fullmatch(r"bytes=([0-9]+)-([0-9]+)", asked or ""):
            self.status, self._data = 206, data[int(m[1]):int(m[2]) + 1]
            self.headers = {"Content-Range": f"bytes {m[1]}-{int(m[1]) + len(self._data) - 1}/{len(data) if told else '*'}"}
        elif told:
            self.headers = {"Content-Length": str(len(data))}

    def read(self, n):
        out, self._data = self._data[:n], self._data[n:]
        return out

    def close(self):
        pass


def _box(name: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", len(body) + 8, name) + body


class _Films:
    """A page with some films, as the plugin meets it at each visit: other tokens, other films. Its files come from memory."""

    def __init__(self, plugin, r: random.Random):
        self.plugin, self.r, self.files, self.told = plugin, r, {}, True
        films = self

        class Reader(plugin.main.MatPageIE):
            def _open(self, url, parent=None, tries=None, patient=True, **headers):
                films.asked += 1
                plugin.guard.Guard.budget.take(plugin.guard.ascii_host(url.split("/")[2]))
                got = films.files.get(url.partition("&again=")[0], 404)
                if isinstance(got, int):
                    raise _RequestError(f"HTTP Error {got}: x", got)
                return _Answer(url, got, headers.get("Range"), films.told)

            def _parallel(self, jobs):
                out = []
                for job in jobs:
                    try:
                        out.append(job())
                    except Exception as exc:  # noqa: BLE001 - as the real one
                        out.append(exc)
                return out

            def _parse_mpd_formats_and_subtitles(self, doc, mpd_base_url=None, **_more):
                return [{"tbr": 9 - i, "format_id": "a", "fragment_base_url": mpd_base_url, "vcodec": "none" if i else "avc1",
                         "fragments": [{"path": t.get("media").replace("$Number$", str(n))} for n in range(1, 11)]} for i, t in enumerate(doc.findall(".//{*}SegmentTemplate"))], {}

            _again = lambda self, job, *_a, **_k: job()
            _dedicated = lambda self, _url: None
            _main_page = lambda self, page: (page, self._parsed(films.page, page))
            _parsed = lambda self, text, url: plugin.read.parse_page(text, url)
            _frames = lambda self, *_a: ([], [])
            _images = lambda self, _videos: []
            _configuration_arg = lambda self, *_a, **_k: []
            _hand_over_cookies = lambda self: None
            _all_formats = lambda self, sources, _headers: [{"url": s["urls"][0]} for s in sources]

        self.Reader = Reader

    def reader(self, what):
        me = object.__new__(self.Reader)
        me._started = time.monotonic()
        me._end, me._lock, me._bytes, me._cut = me._started + 60, threading.Lock(), 0, False
        me._matched, me._inside, me._stats, me._known, me._unread = {}, [], {}, {}, []
        me._what, me._host, me._tries, me._longest = what, "site.example", 1, self.plugin.main.MAX_PLAYLIST
        self.asked = 0
        return me

    def film(self, n: int, kind: str, length: int, size: int, shared: str) -> None:
        """Film *n* in ``/s/<n>/``. *shared*: which part of it is the same in all the others. A ``dub`` has the
        picture of all others and a sound of its own, apart from it, a ``dash sub`` the other way round."""
        r, base = random.Random(n), f"https://media.example/s/{n}/"
        kind, dub, apart = kind.partition(" ")[0].replace("dub", "master"), kind.endswith("dub"), kind.endswith(("dub", "sub"))
        picture, sound = [f"https://media.example/same/{length}/", base][::1 if dub else -1]
        if kind == "mp4":
            moov = _box(b"moov", _box(b"mvhd", bytes(12) + struct.pack(">II", 1000, length * 1000) + bytes(80)))
            self.body = _box(b"ftyp", b"isom" + bytes(8)) + moov + _box(b"mdat", r.randbytes(size))
            return
        parts = [6] * (length // 6) + ([length % 6] if length % 6 else [])
        many, start = (10, 1) if kind == "dash" else (len(parts), 0)
        same = {"no": (), "start": (0,), "middle": (0, 1, many // 2, many // 2 - 1 + start, many - 1), "third": (0, many // 3), "second third": (many * 2 // 3, many - 1)}[shared]
        for i in range(many):
            self.files[f"{base}{i + start}.ts"] = b"G" * 9000 if i in same else r.randbytes(size + (0 if i else 8))
            if apart:
                self.files[f"https://media.example/same/{length}/{i + start}.ts"] = random.Random(i).randbytes(9000)
        if kind == "dash":
            self.body = (f'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT{length}S"><Period><AdaptationSet mimeType="video/mp4">'
                         f'<SegmentTemplate media="{picture}$Number$.ts" duration="6" timescale="1"/><Representation id="a" bandwidth="1" width="320" height="180"/></AdaptationSet>'
                         + (f'<AdaptationSet mimeType="audio/mp4"><SegmentTemplate media="{sound}$Number$.ts" duration="6" timescale="1"/><Representation id="b" bandwidth="1"/></AdaptationSet>' if apart else "")
                         + "</Period></MPD>").encode()
            return
        text = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n" + "".join(f"#EXTINF:{s},\n{base}{i}.ts\n" for i, s in enumerate(parts)) + "#EXT-X-ENDLIST\n"
        if kind == "hls":
            self.body = text.encode()
        else:
            self.files[base + "low.m3u8"] = text.encode()
            self.files[picture + "low.m3u8"] = text.replace(base, picture).encode()
            media = f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="a",DEFAULT=YES,URI="{base}low.m3u8"\n' if dub else ""
            self.body = f"#EXTM3U\n{media}#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=320x180{',AUDIO=' + chr(34) + 'a' + chr(34) if dub else ''}\n{picture}low.m3u8\n".encode()


def _pages_of_films(plugin, seed: int, count: int):
    """Each page: ``(site, films, visit, about)``. *visit* writes the page anew and tells which film each link is."""
    r, ends = random.Random(seed), {"mp4": "mp4", "dash": "mpd", "hls": "m3u8", "master": "m3u8", "dub": "m3u8", "dash dub": "mpd", "dash sub": "mpd"}
    word = lambda n: "".join(r.choice("abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ0123456789") for _ in range(n))
    names = {"short": lambda n: f"id={n % 90 + 1}", "number": lambda n: f"{r.choice(NAMED)}={r.randrange(10**9, 10**10)}", "uuid": lambda n: f"{r.choice(NAMED)}={uuid.UUID(int=r.getrandbits(128))}",
             "odd": lambda n: f"k={uuid.UUID(int=r.getrandbits(128))}", "odd number": lambda n: f"n={r.randrange(10**5, 10**10)}", "path": lambda n: f"/{uuid.UUID(int=r.getrandbits(128))}/", "file": lambda n: f"/film{n}/"}
    tokens = {"none": lambda: ("", ""), "st": lambda: ("", f"st={word(22)}&e={r.randrange(17 * 10**8, 18 * 10**8)}"), "s": lambda: ("", f"s={r.getrandbits(24):06x}"),
              "_": lambda: ("", f"_={r.randrange(10**12, 10**13)}"), "r": lambda: ("", f"r={r.random()}"), "path": lambda: (f"{r.getrandbits(128):032x}/", ""), "token": lambda: ("", f"token={word(9)}")}
    numbers = iter(range(1, 10**9))
    for _ in range(count):
        site = _Films(plugin, r)
        about = {"kind": r.choice([*ends, "mixed"]), "name": r.choice([*names]), "token": r.choice([*tokens]), "lengths": r.choice(("equal", "near", "other")),
                 "size": r.choice(("equal", "other")), "shared": r.choice(("no", "start", "middle", "third", "second third")), "told": r.random() < 0.7, "hosts": r.choice((1, 1, 2))}
        site.told, films = about["told"], {}
        # with a new one eight, and not more than that are read again; each one with a sound apart takes six requests
        for i in range(r.randint(1, 3 if about["kind"].endswith(("dub", "sub")) else 7)):
            n = next(numbers)
            kind = r.choice([k for k in ends if not k.endswith(("dub", "sub"))]) if about["kind"] == "mixed" else about["kind"]
            site.film(n, kind, 62 + {"equal": 0, "near": i % 2, "other": 7 * i}[about["lengths"]], 9000 + (0 if about["size"] == "equal" else 11 * i), about["shared"])
            films[n] = (names[about["name"]](n), ends[kind], site.body)

        def visit(which, site=site, films=films, about=about, last=[()]):  # noqa: B006
            for link in last[0]:
                site.files.pop(link, None)
            links = {}
            for n in which:
                name, end, body = films[n]
                folder, query = tokens[about["token"]]()
                where, name = (name, "") if name[0] == "/" else ("/", name)
                query = "&".join(filter(None, (name, query)))
                link = f"https://cdn{r.randint(1, about['hosts'])}.example{where}{folder}v.{end}" + ("?" + query if query else "")
                links[link] = n
                site.files[link] = body
            last[0] = (*links,)
            site.page = "<title>Films</title>" + "".join(f'<video src="{u.replace("&", "&amp;")}" title="{n}"></video>' for u, n in links.items())
            return links

        yield r, site, films, visit, about


PAGE = "https://site.example/p.html"


@pytest.mark.parametrize("sounds, streams, wanted", [
    ("", "", []), ("a1", "a", ["a1"]), ("a1 a2 b1", "ab", ["a1", "a2", "b1"]), ("a1 a2 b1 b2", "ab", ["a1", "a2"]), ("a1 a2 a3 a4", "a", []),
    ("a1 b1 b2 b3", "x", None), ("a[ a2", "a", None), ("a- a2", "a", ["a2"])])
def test_sounds_that_are_looked_at(plugin, sounds, streams, wanted):
    """Of all groups, or of that of the smallest picture; with too many, none, and the picture alone is the
    fingerprint. ``-``: a sound inside the picture, ``[``: a damaged link: no fingerprint."""
    links = {"-": None, "[": "http://[x/a.m3u8"}
    master = {"sounds": [{"GROUP-ID": x[0], "URI": links.get(x[1], x + ".m3u8")} for x in sounds.split()], "streams": [({"AUDIO": s}, s) for s in streams or "x"]}
    got = plugin.main.MatPageIE._sounds("https://cdn.example/f/v.m3u8", master, 0)
    assert got == (None if wanted is None else [f"https://cdn.example/f/{x}.m3u8" for x in wanted])


def test_video_in_a_frame_is_marked(plugin):
    """Not when the page itself has it too. A text of the page may only repeat the address of its frame."""
    site, inner, guard = _Films(plugin, random.Random(1)), '<video src="https://cdn.example/v.mp4"></video>', plugin.guard.Guard
    site.film(1, "mp4", 62, 9000, "no")
    site.files["https://cdn.example/v.mp4"] = site.body
    site.Reader._frames = lambda self, *_a: ([("https://frame.example/", self._parsed(site.inner, "https://frame.example/"))] if site.inner else [], [])
    try:
        for page, site.inner, framed in (
                (inner, "", False), ("", inner, True), (inner, inner, False), ('<iframe src="https://cdn.example/v.mp4"></iframe>', "", True), (f"<iframe srcdoc='{inner}'></iframe>", "", True),
                (f"<iframe srcdoc='{inner}'></iframe>{inner}", "", False), ('<embed src="https://cdn.example/v.mp4">', "", False), ('<script>play("https://cdn.example/v.mp4")</script>', inner, False)):
            site.page = page
            assert [e["mat_pick"]["framed"] for e in site.reader("scan")._scan(PAGE)["entries"]] == [framed], (page, site.inner)
    finally:
        guard.budget = None


def test_requests_for_the_content_of_alike_films(plugin):
    """Eight series episodes as main playlists on one machine, all links new: one of them is found again within its limit."""
    site, guard = _Films(plugin, random.Random(5)), plugin.guard.Guard
    visit = lambda: [f"https://media.example/v.m3u8?k={uuid.UUID(int=site.r.getrandbits(128))}" for _ in range(8)]
    bodies = []
    for n in range(8):
        site.film(n, "master", 62, 9000, "no")
        bodies.append(site.body)

    def show():
        links = visit()
        site.files.update(zip(links, bodies))
        site.page = "".join(f'<video src="{u}" title="{i}"></video>' for i, u in enumerate(links))
        return links

    try:
        show()
        key = next(e["mat_pick"]["key"] for e in site.reader("scan")._scan(PAGE)["entries"] if e["mat_pick"]["title"] == "5")
        links = show()
        assert [f["url"] for f in site.reader("get")._get(key, PAGE)["formats"]] == [links[5]]
        assert site.asked == 8 * 2 + 8 + 1 <= plugin.main.MAX_GET_PER_HOST  # the second piece of one only
    finally:
        guard.budget = None


def test_only_the_chosen_film_ever_comes(plugin):
    """Whatever the films of a page are called and however alike they are: the scan lists every one of them once, and a
    download gives the chosen one or an error. It may be gone, or its link or its pieces may not answer now. Some servers do
    not say how large their files are, and some film may not have answered the scan."""
    rd, place = plugin.read, plugin.read.place
    guard, seen = plugin.guard.Guard, collections.Counter()
    try:
        for turn, (r, site, films, visit, about) in enumerate(_pages_of_films(plugin, 11, 700)):
            links = visit(films)
            sick = r.choice([*links]) if r.random() < 0.25 else None
            if sick:
                well, site.files[sick] = site.files[sick], 503
            picks = [e["mat_pick"] for e in site.reader("scan")._scan(PAGE)["entries"]]
            assert sorted(int(p["title"]) for p in picks) == sorted(films), (turn, about, picks)
            assert all(links[p["final_url"]] == int(p["title"]) for p in picks) and site.asked <= 120
            if sick:
                site.files[sick] = well
            free, first = [p for p in picks if not p["twin"]], {n: u for u, n in links.items()}
            alone = {n for n, u in first.items() if [*map(place, links)].count(place(u)) == 1}
            for p in r.sample(free, min(2, len(free))):
                n, case = int(p["title"]), r.choice(("there", "there", "gone", "404", "busy", "pieces"))
                now = [m for m in films if case != "gone" or m != n]
                r.shuffle(now)
                if case == "gone" and r.random() < 0.3 and not re.search(r"-0-(?!0)[0-9]*$", p["key"]):  # a new one takes its place
                    site.film(10**9 + turn, "hls", 62, 9000, about["shared"])
                    films = {**films, 10**9 + turn: (films[n][0][:-3] + "987", "m3u8", site.body)}
                    now.append(10**9 + turn)
                links, held = visit(now, films=films), {}
                broken = [u for u, m in links.items() if m == n and case in ("404", "busy")]
                broken += [u for u in site.files if f"/s/{n}/" in u and u.endswith(".ts") and case == "pieces"]
                for u in broken:
                    held[u], site.files[u] = site.files[u], 404 if case == "404" else 503
                try:
                    got = {links[f["url"]] for f in site.reader("get")._get(p["key"], PAGE)["formats"]}
                    why = ""
                except _ExtractorError as exc:
                    got, why = set(), re.match(r"MATPICK ([a-z]+):", str(exc))[1]
                site.files.update(held)
                assert got <= {n}, (turn, about, case, n, got)
                assert not got or case in ("there", "pieces"), (turn, about, case, n)
                assert site.asked <= plugin.main.MAX_GET_REQUESTS
                kind = "told" if about["told"] else "untold"
                seen[case, kind, why] += 1
                link = next((u for u, m in links.items() if m == n), "https://x.example/")
                # else nothing is known of it but its link, and that has changed or is as good as another one
                if p["key"].split("-")[4] != "0" or n in alone and rd.only_signed(link) and rd.identity(link)[0] == rd.identity(first[n])[0]:
                    seen["by its link"] += p["key"].split("-")[4] == "0" and bool(got)
                    assert got or case != "there", (turn, about, why)
                    assert why == "busy" or case != "busy" and (got or case != "pieces"), (turn, about, why)
    finally:
        guard.budget = None
    assert seen.pop("by its link") > 20 and all(sum(v for k, v in seen.items() if k[0] == case) > 100 for case in ("there", "gone", "404", "busy", "pieces")), seen


@pytest.mark.parametrize("exc, why", [
    *[(_RequestError(f"HTTP Error {n}: x", n), "busy") for n in (408, 425, 429, 500, 502, 503, 504)],
    *[(_RequestError(f"HTTP Error {n}: x", n), "denied") for n in (400, 401, 403, 451)], *[(_RequestError(f"HTTP Error {n}: x", n), "gone") for n in (404, 410)],
    (_RequestError("('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))"), "net"),
    (_RequestError("100 bytes read, 900 more expected"), "net"), (ConnectionResetError(10054, "reset"), "net"), (OSError("getaddrinfo failed"), "net"),
    (_RequestError("Tunnel connection failed: 502 Refused"), "net"), (_RequestError("Tunnel connection failed: 403 Refused"), "gone"),
    (_RequestError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"), "page"), (_RequestError("Read timed out."), "slow"), (TimeoutError("no time left"), "slow"), (None, "slow"),
    (_RequestError("('Connection aborted.', Blocked('MATPICK blocked: 10.0.0.1'))"), "gone"), (_RequestError("('Connection aborted.', Spent('no requests left'))"), "gone"),
    (ValueError("not a playlist"), "gone")])
def test_what_an_error_means(plugin, exc, why):
    assert plugin.main._why_unread(exc) == why


def test_gate_that_is_busy_is_no_refusal(plugin):
    """The gate of a server marks all its own answers. Only a "no" means that the link is not wanted."""
    def answer(status):
        exc = _RequestError(f"HTTP Error {status}: Refused", status)
        exc.response.headers["X-Egress-Refused"] = "x"
        return exc

    refused = plugin.main.MatPageIE._refused
    assert [bool(refused(answer(n))) for n in (403, 400, 502, 503)] == [True, True, False, False]


@pytest.mark.parametrize("patient, exc, tries", [
    (False, _RequestError("x", 503), 3), (True, _RequestError("x", 404), 1), (False, _RequestError("Read timed out."), 1), (True, _RequestError("Read timed out."), 3),
    (False, _RequestError("Failed to resolve 'x'"), 1), (True, _RequestError("Failed to resolve 'x'"), 3), (True, OSError("no requests left"), 1)])
@pytest.mark.parametrize("left", [60, 1])
def test_how_often_it_is_tried(plugin, monkeypatch, patient, exc, tries, left):
    main, done, slept = plugin.main, [], []
    monkeypatch.setattr(main.time, "sleep", slept.append)
    me, end = types.SimpleNamespace(_tries=2, _until=lambda: end, _new_connections=lambda: None), time.monotonic() + left

    def job():
        done.append(1)
        raise exc

    with pytest.raises(type(exc)):
        main.MatPageIE._again(me, job, patient)
    assert len(done) == (tries if left == 60 else 1) and slept == list(main.WAITS[:len(done) - 1])


def test_known_tokens_go_before_doubtful_ones(rd):
    one, two = ("https://cdn.example/{}/film.mp4?n={}".format(t, n) for t, n in (("5f2a9c81b7e34d60aa", 48211), ("0c7d1e9f3b8a4526dd", 48211)))
    other = candidate(rd, two.replace("48211", "48212"))
    assert rd.choose(rd.make_key(candidate(rd, one)), [other, moved := candidate(rd, two)]) == (moved, "loose")


def test_ports_make_two_videos(rd):
    a, b = rd.identity("http://cdn.example:8080/f.mp4"), rd.identity("http://cdn.example:8081/f.mp4")
    assert a[0] != b[0] and a[1] != b[1]


def test_numbers_are_limited_before_the_key(plugin):
    rd, keep = plugin.read, plugin.main.MatPageIE._keep
    for bad in (float("inf"), float("nan"), 1e300, -5, 0, 172_801, "61", True, None):
        c = candidate(rd, TOKENS[0])
        keep(c, {"duration": bad, "sizes": [(99_999, 720)]}, "x")
        assert c["duration"] is None and c["width"] is None
        assert rd.KEY_RE.fullmatch(rd.make_key(c)), rd.make_key(c)
    c = candidate(rd, TOKENS[0], 172_800.0)
    assert rd.KEY_RE.fullmatch(rd.make_key(c)) and len(rd.make_key(c)) <= 100


@pytest.mark.parametrize("key", ["", "v1", "v2-" + "0" * 12 + "-" + "1" * 12 + "-n-0-", "v1-" + "0" * 12 + "-" + "1" * 12 + "-n-0-\u0661\u0662",
                                 "v1-" + "G" * 12 + "-" + "1" * 12 + "-n-0-", "v1-" + "0" * 12 + "-" + "1" * 12 + "-n-0-" + "9" * 13])
def test_bad_keys(rd, key):
    assert not rd.KEY_RE.fullmatch(key)


def test_choice(rd):
    film, ad = candidate(rd, TOKENS[0]), candidate(rd, "https://ads.example/x.mp4", 15.0, "ad")
    key, moved = rd.make_key(film), candidate(rd, TOKENS[1])
    assert rd.choose(key, [ad, film]) == (film, "exact")
    assert rd.choose(key, [ad, moved]) == (moved, "loose")  # new tokens, the same content
    assert rd.choose(key, [ad]) == (None, "gone")
    assert rd.choose(key, []) == (None, "gone")
    assert rd.choose(key, [{**film, "duration": 61.9}])[0] and rd.choose(key, [{**film, "duration": 63.0}]) == (None, "other length")
    assert rd.choose(key, [candidate(rd, TOKENS[1], content="other")]) == (None, "gone")
    assert rd.choose(key, [candidate(rd, TOKENS[1], content=None)]) == (None, "gone")


def test_choice_between_equal_videos(rd):
    a, b = (candidate(rd, f"https://cdn.example/f.mp4?token={t}", content=c) for t, c in (("1", "one"), ("2", "two")))
    assert a["exact"] == b["exact"]
    assert rd.choose(rd.make_key(b), [a, b]) == (b, "exact")
    assert rd.choose(rd.make_key({**a, "print": None}), [a, b]) == (None, "ambiguous")
    twin = candidate(rd, TOKENS[1])
    other = candidate(rd, TOKENS[1].replace("0c7d1e9f3b8a4526dd", "9a8b7c6d5e4f3a2b1c"))
    assert rd.choose(rd.make_key(candidate(rd, TOKENS[0])), [twin, other]) == (None, "ambiguous")
    strict = rd.make_key({**candidate(rd, TOKENS[0]), "strict": True})  # two episodes of the same length: only this address
    assert rd.choose(strict, [twin]) == (None, "gone")



@pytest.mark.parametrize("sounds, languages, kept", [(1, 1, 1), (3, 3, 3), (4, 4, 0), (6, 2, 2), (4, 0, 0)])
def test_many_sounds_keep_the_picture_print(plugin, monkeypatch, sounds: int, languages: int, kept: int) -> None:
    """A film with more sound tracks than a fingerprint holds is known by its picture, as before 1.2.0, and not left
    without a fingerprint. The bitrates of one language count once; sounds without a language each count."""
    me = _Films(plugin, random.Random(1)).reader("scan")
    track = lambda name, **more: {"format_id": name, "url": f"https://m.example/{name}/", "tbr": len(name),
                                  "fragments": [{"path": f"{i}.ts"} for i in range(10)], **more}
    formats = [track("v", vcodec="avc1")] + [track(f"a{i}", vcodec="none", **({"language": f"l{i % languages}"} if languages else {}))
                                            for i in range(sounds)]
    monkeypatch.setattr(me, "_parse_mpd_formats_and_subtitles", lambda *a, **k: (formats, {}))
    got = me._dash_pieces("https://m.example/x.mpd", None)
    assert got is not None and len(got["picture"]) == 2 and all("/v/" in u for u in got["picture"]) and len(got["sound"]) == 2 * kept
    master = {"sounds": [{"GROUP-ID": "a", "URI": f"s{i}.m3u8"} for i in range(sounds)], "streams": [({"AUDIO": "a"}, "v.m3u8")]}
    assert len(plugin.main.MatPageIE._sounds("https://m.example/x.m3u8", master, 0)) == (sounds if sounds <= 3 else 0)


def _episodes(plugin, count: int, tracks: int):
    """*count* episodes of one length as main playlists on one machine, each with *tracks* sound playlists of its own (CMAF
    HLS). ``(site, show)``: *show* writes the page anew, all links new, and gives them in the order of the episodes."""
    site, bodies = _Films(plugin, random.Random(5)), []
    for n in range(count):
        site.film(n, "master", 62, 9000, "no")
        base, media = f"https://media.example/s/{n}/", ""
        for t in range(tracks):
            site.files[f"{base}snd{t}.m3u8"] = ("#EXTM3U\n#EXT-X-TARGETDURATION:6\n" + "".join(f"#EXTINF:6,\n{base}a{t}-{i}.ts\n" for i in range(11))
                                                + "#EXT-X-ENDLIST\n").encode()
            for i in range(11):
                site.files[f"{base}a{t}-{i}.ts"] = random.Random(n * 1000 + t * 100 + i).randbytes(9000)
            media += f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="l{t}",URI="{base}snd{t}.m3u8"\n'
        bodies.append(site.body.decode().replace("#EXTM3U\n", "#EXTM3U\n" + media).replace("RESOLUTION=320x180", 'RESOLUTION=320x180,AUDIO="a"').encode())

    def show():
        links = [f"https://media.example/v.m3u8?k={uuid.UUID(int=site.r.getrandbits(128))}" for _ in range(count)]
        site.files.update(zip(links, bodies))
        site.page = "".join(f'<video src="{u}" title="{i}"></video>' for i, u in enumerate(links))
        return links

    return site, show


@pytest.mark.parametrize("count, tracks", [(6, 1), (7, 1), (8, 1), (8, 2), (7, 2), (6, 3), (5, 3), (4, 3), (8, 3)])
def test_alike_episodes_with_sounds_of_their_own(plugin, count, tracks):
    """P2-1, P2-3: like test_requests_for_the_content_of_alike_films, but each episode has one to three sounds of its own.
    When a scan has no room left for the sounds of an episode, its picture alone is its fingerprint, as with too many sounds:
    every episode keeps one, and the first and the last episode are found again within the limits of a download."""
    main, guard = plugin.main, plugin.guard.Guard
    site, show = _episodes(plugin, count, tracks)
    try:
        show()
        keys = {int(e["mat_pick"]["title"]): e["mat_pick"]["key"] for e in site.reader("scan")._scan(PAGE)["entries"]}
        prints = [k.split("-")[4] for k in keys.values()]
        assert sorted(keys) == list(range(count)) and "0" not in prints and len(set(prints)) == count
        assert site.asked <= main.MAX_SCAN_PER_HOST
        for n in (0, count - 1):
            links = show()
            assert [f["url"] for f in site.reader("get")._get(keys[n], PAGE)["formats"]] == [links[n]]
            assert site.asked <= main.MAX_GET_PER_HOST
    finally:
        guard.budget = None


@pytest.mark.parametrize("room", [True, False])
def test_dubs_known_by_their_picture_alone_are_refused(plugin, monkeypatch, room):
    """Two dubs of one film: the same picture, a sound of their own, links that differ only in a token. A scan with room tells
    them apart by their sounds (K12b), and each one comes. Without room for the sounds their fingerprint is that of the picture,
    the same for both: the scan shows them as one, and a download does not guess which one it is."""
    main, guard = plugin.main, plugin.guard.Guard
    site, bodies = _Films(plugin, random.Random(3)), []
    for n in (1, 2):
        site.film(n, "dub", 62, 9000, "no")
        bodies.append(site.body)
    if not room:  # the main and picture playlists of both, two pieces of their picture each; not a sound
        monkeypatch.setattr(main, "MAX_SCAN_PER_HOST", 2 * 2 + 2 * 2 + 2)

    def show():
        links = [f"https://media.example/v.m3u8?k={uuid.UUID(int=site.r.getrandbits(128))}" for _ in bodies]
        site.files.update(zip(links, bodies))
        site.page = "".join(f'<video src="{u}" title="{i}"></video>' for i, u in enumerate(links))
        return links

    try:
        show()
        keys = [e["mat_pick"]["key"] for e in site.reader("scan")._scan(PAGE)["entries"]]
        assert "0" not in [k.split("-")[4] for k in keys] and len(keys) == (2 if room else 1)
        for n, key in enumerate(keys):
            links = show()
            if room:
                assert [f["url"] for f in site.reader("get")._get(key, PAGE)["formats"]] == [links[n]]
            else:
                with pytest.raises(_ExtractorError, match=r"MATPICK gone: .*\(ambiguous\)"):
                    site.reader("get")._get(key, PAGE)
            assert site.asked <= main.MAX_GET_PER_HOST
    finally:
        guard.budget = None
