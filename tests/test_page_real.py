"""The page plugin with the real yt-dlp: the right film comes out, within its limits (.../mat_page.py).

Local servers only, see ``fixtures/pages/lab.py``. Films are compared picture by picture with their source, requests
are counted by the server.
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import pytest
from fixtures.pages import lab
from fixtures.pages.lab import INSIDE, bench, digest, frames, hls, outcome, page, sample, together, video  # noqa: F401
from test_page_plugin import BOMBS

from mat.core import downloader, pagepick

pytestmark = pytest.mark.skipif(not lab.READY, reason="needs Windows and the engines")
JPEG = b"\xff\xd8\xff" + bytes(200)
TOKENS = ("5f2a9c81b7e34d60aa77", "0c7d1e9f3b8a4526dd11")


def fill(site: lab.Site, films, *body: str) -> str:
    site.files(films)
    site.set("/film.html", page(*body))
    return site.url("/film.html")


def same(run: lab.Run, source) -> None:
    assert run.code == 0 and len(run.files) == 1, run
    assert lab.picture(run.files[0]) == lab.picture(source)


def film_key(site: lab.Site, link: str, name: str) -> tuple[str, lab.Run]:
    r = lab.scan(link)
    assert r.code == 0, r
    keys = [p["key"] for p in r.picks if p["file"] == name]
    assert len(keys) == 1, r
    return keys[0], r


def before_the_film(site: lab.Site) -> list[dict]:
    """The requests of the plugin: all that came before the first whole segment."""
    end = next((i for i, x in enumerate(site.log) if x["path"].partition("?")[0].endswith(".ts") and "range" not in x), len(site.log))
    return site.log[:end]


# ---- the right film --------------------------------------------------------------------------


@together
@pytest.mark.parametrize("name", ["frame", "onlyframe", "two", "js"])
def test_sample_page_gives_its_film(films, tmp, name):
    with lab.Site() as site:
        site.files(films)
        for p in ("frame", "onlyframe", "two", "js", "player"):
            site.set(f"/{p}.html", sample(p))
        site.set("/poster.jpg", JPEG, "image/jpeg")
        link = site.url(f"/{name}.html")
        r = lab.scan(link)
        assert r.code == 0 and r.stats["complete"] is True and r.stats["blocked"] == 0, r
        long = [p for p in r.picks if p["duration"] == 24]
        assert len(long) == 1 and len(r.picks) == (2 if name in ("frame", "two") else 1), r.picks
        assert len(r.data["mat_images"]) == (1 if name in ("frame", "two") else 0)
        same(lab.get(long[0]["key"], link, tmp), films / "film.mp4")


@together
@pytest.mark.parametrize("kind", ["hls", "hls_master", "dash", "mp4", "webm"])
def test_kinds_download(films, tmp, kind):
    name = {"hls": "film.m3u8", "hls_master": "main.m3u8", "dash": "film.mpd", "mp4": "film.mp4", "webm": "film.webm"}[kind]
    with lab.Site() as site:
        link = fill(site, films, video(f"/{name}"))
        site.set("/main.m3u8", lab.master((90, 180), 1, where="/q{}.m3u8", sound="/sound.m3u8"), lab.HLS)
        site.routes["/q180.m3u8"], site.routes["/q90.m3u8"] = site.routes["/mute.m3u8"], site.routes["/small.m3u8"]
        r = lab.scan(link)
        assert r.code == 0, r
        (p,) = r.picks
        seconds = 6 if kind == "webm" else 24
        assert p["kind"] == kind.partition("_")[0] and abs(p["duration"] - seconds) < 0.1 and not p["failed"]
        assert (p["width"], p["height"]) == ((None, None) if kind == "hls" else (320, 180))
        extra = ["--merge-output-format", "webm"] if kind == "webm" else []
        g = lab.get(p["key"], link, tmp, *extra)
        same(g, films / (name if kind == "webm" else "film.mp4"))
        assert lab.kinds(g.files[0]) == {"video", "audio"}


@together
def test_picture_and_sound_are_joined(films, tmp):
    """ffmpeg joins two downloaded files: the guard lets that through."""
    with lab.Site() as site:
        link = fill(site, films, video("/main.m3u8"))
        site.set("/main.m3u8", lab.master((180,), 2, where="/mute.m3u8", sound="/sound.m3u8?{}"), lab.HLS)
        key, _r = film_key(site, link, "main.m3u8")
        g = lab.get(key, link, tmp)
        same(g, films / "film.mp4")
        assert lab.kinds(g.files[0]) == {"video", "audio"} and abs(lab.length(g.files[0]) - 24) < 0.3


@together
@pytest.mark.parametrize("change", ["token", "order", "removed", "episode", "shorter"])
def test_page_changes_before_the_download(films, tmp, change):
    """New tokens and another order: the same film. The film is gone, or another one is in its place: an error."""
    with lab.Site() as site:
        site.files(films)
        for token in TOKENS:
            for name in ("film", "ad"):
                site.set(f"/{token}/{name}/index.m3u8", (films / f"{name}.m3u8").read_bytes().replace(b"\n" + name.encode(), b"\n/" + name.encode()), lab.HLS)
            for n in (1, 2):  # two episodes with the same content
                site.routes[f"/ep{n}/{token}/index.m3u8"] = site.routes[f"/{token}/film/index.m3u8"]
        one = lambda t, name: f"/{t}/{name}/index.m3u8?token={t}&expires=17000000{t[:2]}"
        old = [one(TOKENS[0], "ad"), one(TOKENS[0], "film")]
        new = {"token": [one(TOKENS[1], "ad"), one(TOKENS[1], "film")], "order": [one(TOKENS[1], "film"), one(TOKENS[1], "ad")],
               "removed": [one(TOKENS[1], "ad")], "shorter": old}.get(change)
        if change == "episode":
            old, new = [f"/ep1/{TOKENS[0]}/index.m3u8", f"/ep2/{TOKENS[0]}/index.m3u8"], [f"/ep2/{TOKENS[0]}/index.m3u8"]
        site.set("/film.html", lambda h: (page(video(*(old if h.turn == 1 else new))),))
        link = site.url("/film.html")
        r = lab.scan(link)
        assert r.code == 0 and len(r.picks) == 2, r
        key = next(p["key"] for p in r.picks if p["duration"] == 24)
        if change == "shorter":
            site.routes[f"/{TOKENS[0]}/film/index.m3u8"] = site.routes[f"/{TOKENS[0]}/ad/index.m3u8"]
        g = lab.get(key, link, tmp)
        if change in ("token", "order"):
            same(g, films / "film.mp4")
            assert g.files[0].name.startswith(key[3:15])  # a second download does not make a second file
        else:
            assert g.why == "gone" and not g.files, g


def failing(site: lab.Site, path: str, how: str, times: int) -> dict:
    """The first *times* requests for *path* after each ``["seen"] = 0`` get no good answer."""
    real, state = site.routes[path], {"seen": 0}

    def answer(h):
        with site.lock:
            state["seen"] += 1
            if state["seen"] > times:
                return real(h)
        if how.isdecimal():
            return "no", "text/html", int(how)
        h.close_connection = True
        if how == "half":
            h.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\nContent-Length: 90000\r\n\r\n" + bytes(100))

    site.routes[path] = answer
    return state


@together
@pytest.mark.parametrize("how", ["503", "429", "close", "half"])
@pytest.mark.parametrize("path, name", [("/film.mp4", "film.mp4"), ("/film.m3u8", "film.m3u8"), ("/q180.m3u8", "main.m3u8"), ("/player.html", "film.mp4"), ("/film.html", "film.mp4")])
def test_trouble_that_passes(films, tmp, path, name, how):
    """The first answer is none, in the scan and again at the download."""
    with lab.Site() as site:
        site.files(films)
        site.set("/main.m3u8", lab.master((90, 180), where="/q{}.m3u8"), lab.HLS)
        site.routes["/q180.m3u8"], site.routes["/q90.m3u8"] = site.routes["/film.m3u8"], site.routes["/small.m3u8"]
        site.set("/player.html", page(video(f"/{name}")))
        link = site.url(site.set("/film.html", page(video("/ad.mp4"), frames("/player.html"))))
        state = failing(site, path, how, 1)
        state["seen"] = int(path == "/film.html")  # a page that refuses the scan is tried in another way
        r = lab.scan(link)
        assert r.code == 0 and [(p["file"], p["duration"], p["failed"]) for p in r.picks] == [("ad.mp4", 6, False), (name, 24, False)], r
        assert r.stats["complete"] is True and state["seen"] >= (0 if "q180" in path else 2)  # a scan reads the lowest one
        state["seen"] = 0
        same(lab.get(r.picks[1]["key"], link, tmp), films / "film.mp4")
        assert state["seen"] >= 2


@together
@pytest.mark.parametrize("name", ["film.mp4", "film.m3u8"])
def test_proxy_that_drops_connections(films, tmp, name):
    """yt-dlp uses a connection again that the proxy is about to close: no answer, although everything is there."""
    with lab.Site() as site, lab.Proxy(late=0.3) as proxy:
        site.files(films)
        site.set("/player.html", page(video(f"/{name}")))
        link = site.url(site.set("/film.html", page(video("/ad.mp4"), frames("/player.html"))))
        r = lab.scan(link, "--proxy", proxy.url)
        assert r.code == 0 and [(p["file"], p["duration"]) for p in r.picks] == [("ad.mp4", 6), (name, 24)], r
        g = lab.get(r.picks[1]["key"], link, tmp, "--proxy", proxy.url, "--retries", "10")  # as the app: yt-dlp gets the segments
        same(g, films / "film.mp4")


@together
@pytest.mark.parametrize("path, how, why", [
    ("/film.mp4", "503", "busy"), ("/film.mp4", "429", "busy"), ("/film.mp4", "close", "net"), ("/film.mp4", "half", "net"), ("/film.mp4", "404", "gone"), ("/film.mp4", "410", "gone"),
    ("/film.mp4", "400", "denied"), ("/film.mp4", "401", "denied"), ("/film.mp4", "403", "denied"), ("/player.html", "403", "denied"), ("/player.html", "503", "busy"), ("/player.html", "close", "net"), ("/player.html", "404", "gone"),
    ("/film.html", "503", "busy"), ("/film.html", "429", "busy"), ("/film.html", "close", "net"), ("/film.html", "404", "page"), ("/film.html", "403", "page")])
def test_trouble_that_stays(films, tmp, path, how, why):
    """What the person reads is what is wrong. Only an answer that says so means that the video is gone."""
    with lab.Site() as site:
        site.files(films)
        site.set("/player.html", page(video("/film.mp4")))
        link = site.url(site.set("/film.html", page(video("/ad.mp4"), frames("/player.html"))))
        key, _r = film_key(site, link, "film.mp4")
        state = failing(site, path, how, 99)
        g = lab.get(key, link, tmp)
        assert g.why == why and not g.files and state["seen"] == (3 if why in ("busy", "net") else 1), (state, g)


@together
@pytest.mark.parametrize("how, listed", [("503", True), ("close", True), ("404", False), ("403", False)])
def test_unread_video_stays_in_the_list(films, how, listed):
    """Its link does not say that it is a video. A frame that cannot be opened makes the list incomplete."""
    with lab.Site() as site:
        site.files(films)
        site.set("/play", "x", "video/mp4")
        site.set("/player.html", page(video("/ad.mp4")))
        link = site.url(site.set("/film.html", page(video("/film.mp4", "/play"), frames("/player.html"))))
        for path in ("/play", "/player.html"):
            failing(site, path, how, 99)
        r = lab.scan(link)
        assert r.code == 0 and [(p["file"], p["failed"]) for p in r.picks] == [("film.mp4", False)] + [("play", True)] * listed, r
        assert r.stats["complete"] is not listed


@together
@pytest.mark.parametrize("one, two", [("id=3f2b8c1e-7d4a-4e9b-9c55-1a2b3c4d5e6f", "id=8a7b6c5d-1e2f-4a3b-8c9d-0f1e2d3c4b5a"), ("id=123456789", "id=123456790")])
@pytest.mark.parametrize("what", ["there", "removed", "503", "alone", "alone and new"])
def test_film_with_a_long_number_is_not_another_one(films, tmp, one, two, what):
    """Two films, equally long. The number in the link looks like a token."""
    film = (films / "film.mp4").read_bytes()
    data = {one: film, two: film + (4008).to_bytes(4, "big") + b"free" + bytes(4000)}
    with lab.Site() as site:
        later = []

        def serve(h):
            return ("no", "text/html", 503) if later and what == "503" and h.query == one else (data[h.query], "video/mp4")

        site.set("/get.mp4", serve)
        link = site.url(site.set("/film.html", lambda h: (page(video(*(
            f"/get.mp4?{q}" for q in ([two] if later and what == "removed" else [one] if "alone" in what else [one, two])))),)))
        r = lab.scan(link)
        assert r.code == 0 and len(r.picks) == (1 if "alone" in what else 2), r
        later.append(1)
        if what == "alone and new":
            data[one] = data[two]
        g = lab.get(r.picks[0]["key"], link, tmp)
        if what in ("removed", "503"):
            assert g.why == ("busy" if what == "503" else "gone") and not g.files, g
        else:
            assert g.code == 0 and [f.stat().st_size for f in g.files] == [len(data[one])], g


CHANGING = {  # what a link may carry that is another one at each visit
    "signature": ("st=kQbFhYpLmWsTzRcVnXgJdA&e=1700000000", "st=Zx-VbNmAsDfGhJkLqWeRtY&e=1700000777"), "hex": ("lang=vi&s=0a1b2c", "lang=vi&s=99ffe1"),
    "random": ("a=1&r=0.8392716", "a=1&r=0.1194"), "time": ("a=1&_=1700000000.8392", "a=1&_=1700000777.11")}


def _changing(site: lab.Site, body, form: str, amp: str) -> str:
    """``/film.html`` with new tokens for each visit; those of the first one are not good for the second."""
    def answer(h):
        return page(body(CHANGING[form][min(h.turn, 2) - 1].replace("&", amp))),

    for name in ("film.mp4", "film.m3u8", "ad.mp4"):
        real = site.routes[f"/{name}"]
        site.routes[f"/{name}"] = lambda h, real=real: real(h) if CHANGING[form][min(site.turns["/film.html"], 2) - 1] in h.query else ("no", "text/html", 403)
    return site.url(site.set("/film.html", answer))


@together
@pytest.mark.parametrize("amp", ["&", "&amp;"])
@pytest.mark.parametrize("form", CHANGING)
@pytest.mark.parametrize("name", ["film.mp4", "film.m3u8"])
def test_new_tokens_find_the_film(films, tmp, name, form, amp):
    with lab.Site() as site:
        site.files(films)
        link = _changing(site, lambda t: video(f"/ad.mp4?{t}", f"/{name}?{t}"), form, amp)
        key, _r = film_key(site, link, name)
        same(lab.get(key, link, tmp), films / "film.mp4")


@together
@pytest.mark.parametrize("number", ["id=1", "id=48211", "n=48211"])
def test_three_films_of_one_address(films, tmp, number):
    """New tokens, and only the query tells them apart: each one is itself, and one that is gone is not another one."""
    word, n = number.split("=")
    with lab.Site() as site, ThreadPoolExecutor(4) as pool:
        site.files(films)
        files = {f"{word}={int(n) + i}": f for i, f in enumerate(((films / "film.mp4").read_bytes(), (films / "ad.mp4").read_bytes(), _low(films)))}
        gone = []

        def answer(h):
            token = CHANGING["signature"][min(h.turn, 2) - 1]
            return page(*(video(f"/watch.mp4?{x}&{token}") for x in files if x not in gone)),

        link = site.url(site.set("/film.html", answer))
        site.set("/watch.mp4", lambda h: (files[h.query.partition("&")[0]], "video/mp4"))
        r = lab.scan(link)
        assert r.code == 0 and [(p["duration"], p["height"]) for p in r.picks] == [(24, 180), (6, 90), (24, 90)], r
        runs = pool.map(lambda i: lab.get(r.picks[i]["key"], link, tmp / str(i)), range(3))
        for g, source in zip(runs, (films / "film.mp4", films / "ad.mp4", films / "low.mp4"), strict=True):
            same(g, source)
        for i, x in enumerate(files):
            gone[:] = [x]
            g = lab.get(r.picks[i]["key"], link, tmp / "gone")
            assert g.why == "gone" and not g.files, g


@together
def test_unreadable_head_at_download(films, tmp):
    with lab.Site() as site:
        link = fill(site, films, video("/film.mp4", "/broken.mp4", "/ad.mp4"))
        site.set("/broken.mp4", "no", status=500)
        r = lab.scan(link)
        assert r.code == 0 and [(p["file"], p["failed"]) for p in r.picks] == [("film.mp4", False), ("broken.mp4", True), ("ad.mp4", False)], r
        site.set("/film.mp4", "no", status=403)
        assert lab.get(r.picks[0]["key"], link, tmp).why == "denied"
        assert lab.get(r.picks[1]["key"], link, tmp).why == "busy"


@together
def test_protected_and_live_videos_are_refused(films, tmp):
    with lab.Site() as site:
        link = fill(site, films, video("/drm.m3u8", "/live.m3u8"))
        site.set("/drm.m3u8", hls("/film0.ts", "/film1.ts").replace("#EXTINF", '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x",KEYFORMAT="com.apple.streamingkeydelivery"\n#EXTINF', 1), lab.HLS)
        site.set("/live.m3u8", lambda h: (hls("/film0.ts", "/film1.ts", end=False).replace(
            "DURATION:10", f"DURATION:2\n#EXT-X-MEDIA-SEQUENCE:{h.turn}"), lab.HLS))  # moves on
        r = lab.scan(link)
        assert r.code == 0 and [(p["drm"], p["live"]) for p in r.picks] == [(True, False), (False, True)], r
        assert [lab.get(p["key"], link, tmp).why for p in r.picks] == ["drm", "live"]


@together
def test_what_is_a_page(films):
    """The first bytes tell, not the name that the server gives to them."""
    with lab.Site() as site:
        site.files(films)
        site.set("/odd", page(video("/film.mp4")), "application/octet-stream")
        site.set("/picture", JPEG, "text/html")
        r = lab.scan(site.url("/odd"))
        assert r.code == 0 and len(r.picks) == 1, r
        assert lab.scan(site.url("/picture")).why == "notpage"
        assert lab.scan(site.url("/missing")).why == "page"


@together
def test_rss_is_scanned(films):
    with lab.Site() as site:
        site.files(films)
        items = "".join(f'<item><title>{n}</title><enclosure url="{site.url(f"/{n}.mp4")}" type="video/mp4"/></item>' for n in ("film", "ad"))
        site.set("/feed", f'<?xml version="1.0"?><rss version="2.0"><channel><title>Feed</title>{items}</channel></rss>', "application/rss+xml")
        r = lab.scan(site.url("/feed"))
        assert r.code == 0 and [p["duration"] for p in r.picks] == [24, 6], r


# ---- slow and endless pages --------------------------------------------------------------------


def drip(h):
    h.drip(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<title>x</title>", b" ")


@together
@pytest.mark.parametrize("part", ["body", "header"])
def test_slow_main_page_stops(part):
    with lab.Site() as site:
        site.set("/film.html", drip if part == "body" else lambda h: h.drip(b"HTTP/1.1 200 OK\r\n", b"X-A: b\r\n"))
        r = lab.scan(site.url("/film.html"))
        assert r.why == "slow" and r.after < 10, r


@together
def test_slow_frames_keep_the_film(films):
    with lab.Site() as site:
        link = fill(site, films, video("/film.mp4"), frames(*(f"/slow{i}" for i in range(20))))
        for i in range(20):
            site.set(f"/slow{i}", drip)
        r = lab.scan(link)
        assert r.code == 0 and [p["file"] for p in r.picks] == ["film.mp4"], r
        assert r.stats["collect_s"] < 16 and r.stats["seconds"] < 32 and r.stats["complete"] is False


@together
def test_scan_that_ran_out_is_not_complete():
    with lab.Site() as site:
        site.set("/film.html", page(frames("/slow", "/fast")))
        site.set("/slow", drip)
        site.set("/fast", page("nothing"))
        r = lab.scan(site.url("/film.html"))
        assert r.code == 0 and r.picks == [] and r.stats["complete"] is False, r


@together
def test_many_frames_keep_the_video(films):
    with lab.Site() as site:
        link = fill(site, films, frames(*(f"/none/{i}?{'a-' * 900}" for i in range(1400))), video("/film.mp4"))
        r = lab.scan(link)
        assert r.code == 0 and [p["file"] for p in r.picks] == ["film.mp4"], r
        assert r.stats["matches"] <= 200 and r.stats["frames"] == 12
        assert len(site.log) < 20


@together
@pytest.mark.parametrize("what", ["scan", "get"])
def test_endless_playlist_memory(films, tmp, what):
    with lab.Site() as site:
        link = fill(site, films, video("/endless.m3u8", "/film.mp4"))
        site.set("/endless.m3u8", lambda h: h.flood(lab.HLS, b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n", b"#EXTINF:4,\na.ts\n"))
        site.set("/a.ts", b"x" * 500, "video/mp2t")
        exact = lab.digest(f"film.test:{site.port}", "/endless.m3u8", "")
        r = lab.scan(link) if what == "scan" else lab.get(f"v1-{exact}-{exact}-n-0-", link, tmp)
        assert r.peak < 300, r
        if what == "scan":
            assert [(p["file"], p["failed"], p["duration"]) for p in r.picks] == [("endless.m3u8", False, None), ("film.mp4", False, 24)], r
        else:
            assert r.why == "large" and not r.files, r


@together
def test_long_playlist_is_downloaded(films, tmp):
    """9 MB: more than a scan reads, so its length is unknown there, and the download is the right film."""
    with lab.Site() as site:
        link = fill(site, films, video("/long.m3u8", "/ad.mp4"))
        text = (films / "film.m3u8").read_bytes()
        site.set("/long.m3u8", text.replace(b"#EXTINF", b"#" + b"x" * 999 + b"\n" + b"#EXTINF", 1).replace(
            b"#EXT-X-ENDLIST", (b"#" + b"x" * 999 + b"\n") * 9300 + b"#EXT-X-ENDLIST"), lab.HLS)
        r = lab.scan(link)
        assert r.code == 0 and [(p["file"], p["duration"], p["failed"]) for p in r.picks] == [("long.m3u8", None, False), ("ad.mp4", 6, False)], r
        same(lab.get(r.picks[0]["key"], link, tmp), films / "film.mp4")


@together
@pytest.mark.parametrize("shape", ["one", "qualities"])
def test_ten_hours_with_long_links(films, tmp, shape):
    """9000 segments of 4 s, each link 1000 characters: the download begins, with new tokens in every link."""
    with lab.Site() as site:
        site.files(films)
        began = threading.Event()
        parts = lambda: [x for x in site.log if x["path"].startswith("/seg") and "range" not in x]

        def segment(h):
            if len(parts()) > 20:
                began.set()
            return b"x" * 1000, "video/mp2t"

        for t in TOKENS:
            site.set(f"/{t}/main.m3u8", lab.master(range(90, 810, 90), 2, where=f"/{t}/q{{}}.m3u8", sound=f"/{t}/s{{}}.m3u8"), lab.HLS)
            for name in ["film", *(f"q{h}" for h in range(90, 810, 90)), "s0", "s1"]:
                site.set(f"/{t}/{name}.m3u8", hls(*(f"/seg?n={name}{i}&t={(t * 50)[:980]}" for i in range(9000))), lab.HLS)
        site.set("/seg", segment)
        name = "film" if shape == "one" else "main"
        site.set("/film.html", lambda h: (page(video(f"/{TOKENS[h.turn > 1]}/{name}.m3u8")),))
        link = site.url("/film.html")
        r = lab.scan(link)
        assert r.code == 0 and [(p["duration"], p["failed"]) for p in r.picks] == [(None, False)] and r.peak < 200, r
        site.log.clear()
        began.clear()
        g = lab.get(r.picks[0]["key"], link, tmp, stop=began)
        lists = [x["path"] for x in site.log if x["path"].endswith(".m3u8")]
        assert g.code is None and g.peak < 300 and not g.why, g
        assert len(lists) == (1 if shape == "one" else 5), lists  # the main one, the smallest, the best and both sounds: the fingerprint has them
        assert len(parts()) > 20


@together
def test_unread_playlist_is_not_called_gone(films, tmp):
    with lab.Site() as site:
        link = fill(site, films, video("/film.m3u8"))
        key, _r = film_key(site, link, "film.m3u8")

        def late(h):
            time.sleep(15)
            return "late", lab.HLS

        site.set("/film.m3u8", late)
        g = lab.get(key, link, tmp)
        assert g.why == "slow" and not g.files, g


@together
@pytest.mark.parametrize("way", ["get", "gen", "own"])
def test_link_with_capitals(films, tmp, way):
    """As phones write it: "Https://", and the host in capitals as well."""
    with lab.Site() as site:
        site.files(films)
        site.set("/film.html", page(video(site.url("/film.mp4").replace("http://film", "HTTP://FILM"))))
        link = site.url("/film.html").replace("http://film.test", "HTTP://Film.TEST")
        if way == "get":
            r = lab.scan(link)
            assert r.code == 0 and len(r.picks) == 1 and r.picks[0]["host"] == "film.test", r
            g = lab.get(r.picks[0]["key"], link, tmp)
        elif way == "gen":
            g = lab.generic(link, lab.mark(lab.first(link).data), tmp)
        else:
            link = lab.mediasite(site, site.url("/film.mp4")).replace("http://", "Http://")
            g = lab.own(lab.own_key("Mediasite", link), link, tmp)
        same(g, films / "film.mp4")


@together
def test_stopped_run_leaves_nothing_in_the_shared_temp():
    """A run that is killed while it waits for the page: what yt-dlp.exe had unpacked is in the folder of the test only."""
    with lab.Site() as site:
        asked = threading.Event()

        def answer(h):
            asked.set()
            drip(h)

        site.set("/film.html", answer)
        r = lab.scan(site.url("/film.html"), stop=asked)
        assert r.code is None, r
        unpacked = [x.name for x in r.temp.glob("_MEI*")]
        assert unpacked and not [n for n in unpacked if (Path(tempfile.gettempdir()) / n).exists()]


# ---- DASH ------------------------------------------------------------------------------------


@together
@pytest.mark.parametrize("way", ["first", "get", "own"])
def test_mpd_bombs(films, tmp, way):
    """Every way to ask for hundreds of millions of segments, at each place where yt-dlp reads such a file."""
    with lab.Site() as site:
        names = list(BOMBS)
        for i, name in enumerate(names):
            site.set(f"/{i}.mpd", BOMBS[name], lab.DASH)
            site.set(f"/{i}.html", page(video(f"/{i}.mpd")))

        def one(i: int) -> lab.Run:
            if way == "first":
                return lab.first(site.url(f"/{i}.mpd"))
            if way == "get":
                exact = lab.digest(f"film.test:{site.port}", f"/{i}.mpd", "")
                return lab.get(f"v1-{exact}-{exact}-n-0-", site.url(f"/{i}.html"), tmp)
            with lab.Site() as school:
                link = lab.mediasite(school, site.url(f"/{i}.mpd"))
                return lab.own(lab.own_key("Mediasite", link), link, tmp)

        with ThreadPoolExecutor(len(names)) as pool:
            for name, r in zip(names, pool.map(one, range(len(names)))):
                assert r.code and not r.files and r.peak < 150, f"{name}: {r}"
                assert way == "own" or r.why == "dash", f"{name}: {r}"


@together
def test_mpd_bombs_are_failed_in_the_list(films):
    with lab.Site() as site:
        link = fill(site, films, video(*(f"/{i}.mpd" for i in range(len(BOMBS))), "/film.mpd"))
        for i, text in enumerate(BOMBS.values()):
            site.set(f"/{i}.mpd", text, lab.DASH)
        r = lab.scan(link)
        assert r.code == 0 and r.peak < 150, r
        assert [p["file"] for p in r.picks if not p["failed"]] == ["film.mpd"] and len(r.picks) == len(BOMBS) + 1


# ---- cookies and Referer ---------------------------------------------------------------------


def cookies(folder, *hosts: str):
    path = folder / "cookies.txt"
    path.write_text("# Netscape HTTP Cookie File\n" + "".join(
        f"{h}\t{'TRUE' if h[0] == '.' else 'FALSE'}\t/\tFALSE\t4102444800\tsecret\t{h.strip('.')}\n" for h in hosts), "utf-8")
    return path


@together
@pytest.mark.parametrize("step", ["scan", "get"])
def test_user_cookies_go_only_to_the_typed_host(films, tmp, step):
    dns = {"dns": {**lab.DNS, "sub.film.test": [lab.PUBLIC]}}
    with lab.Site() as site:
        far = site.url("/lead.m3u8", "other.test")
        link = fill(site, films, video(far, "/go.mp4", "/down.mp4", site.url("/ad.mp4", "sub.film.test"), "/ad.m3u8"))
        site.moved("/go.mp4", site.url("/film.mp4", "other.test"))
        site.moved("/down.mp4", site.url("/film.mp4", "sub.film.test"))
        site.set("/lead.m3u8", hls(site.url("/film0.ts", "sub.film.test"), "/film1.ts"), lab.HLS, headers={"Set-Cookie": "own=1; Path=/"})
        jar = cookies(tmp, "film.test", "other.test", ".sub.film.test")
        before = jar.read_text("utf-8")
        r = lab.scan(link, "--cookies", jar, lab=dns)
        assert r.code == 0 and len(r.picks) == 5, r
        if step == "get":
            site.log.clear()
            for name in ("lead.m3u8", "ad.m3u8", "down.mp4"):
                g = lab.get(next(p["key"] for p in r.picks if p["file"] == name), link, tmp, "--cookies", jar, lab=dns)
                assert g.files, g
        with_secret = {x["host"].partition(":")[0] for x in site.log if "secret=" in x.get("cookie", "")}
        assert with_secret == {"film.test"}
        assert all("secret=film.test" in x.get("cookie", "") for x in site.log if x["host"].startswith("film.test"))
        if step == "get":  # what a host has set itself comes back to it
            assert any("own=1" in x.get("cookie", "") for x in site.log if x["host"].startswith("other.test"))
            assert jar.read_text("utf-8") == before


@together
def test_referer_is_only_the_origin(films, tmp):
    with lab.Site() as site:
        site.files(films)
        site.set("/dir/film.html", page(video(site.url("/film.m3u8", "other.test")), frames("/frame")))
        site.set("/frame", page(video(site.url("/ad.mp4", "other.test"))))
        link = site.url("/dir/film.html?token=hidden").replace("http://", "http://name:password@")
        key, _r = film_key(site, link, "film.m3u8")
        g = lab.get(key, link, tmp)
        assert g.files, g
        sent = {x["referer"] for x in site.log if "referer" in x}
        assert sent == {site.url("/")}
        assert not [x for x in site.log if x["host"].startswith("other.test") and "authorization" in x]


@together
def test_content_is_in_the_key(films, tmp):
    """Of every kind: the same at the next visit, another one when a part of the film is another one."""
    (tmp / "whole.mp4").write_bytes((films / "film.mp4").read_bytes())
    (tmp / "whole.mpd").write_text(
        '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT24S"><Period><AdaptationSet mimeType="video/mp4"><Representation id="0" bandwidth="9" '
        'width="320" height="180"><BaseURL>whole.mp4</BaseURL><SegmentBase indexRange="800-900"><Initialization range="0-799"/></SegmentBase></Representation></AdaptationSet></Period></MPD>')
    kinds = ("film.m3u8", "film.mpd", "film.mp4", "film.webm", "whole.mpd")
    with lab.Site() as site:
        site.files(tmp)
        link = fill(site, films, video(*("/" + k for k in kinds)))
        prints = lambda: {p["file"]: p["key"].split("-")[4] for p in lab.scan(link).picks}
        before = prints()
        assert set(before) == set(kinds) and len(set(before.values())) == 5 and "0" not in before.values(), before
        assert prints() == before
        for p in [*films.glob("part*-*.m4s"), films / "film2.ts", tmp / "whole.mp4", films / "film.mp4", films / "film.webm"]:
            data = p.read_bytes()
            site.set("/" + p.name, data[:-1] + bytes([data[-1] ^ 1]) if len(data) < 8000 else data[:7000] + bytes([data[7000] ^ 1]) + data[7001:], "video/mp4")
        after = prints()
        assert set(after) == set(kinds) and not set(after.values()) & set(before.values()), (before, after)
        # one of the two segments that are looked at may be in all episodes
        site.files(films)
        site.set("/film4.ts", b"G" * 9000, "video/mp2t")
        assert prints()["film.m3u8"] not in (before["film.m3u8"], after["film.m3u8"])


@together
def test_damaged_links_in_playlists(films, tmp):
    """What is wrong with one video of a page costs that one only, or no more than its fingerprint."""
    dash = ('<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT24S">{}<Period><AdaptationSet mimeType="video/mp4">'
            '<Representation id="0" bandwidth="9" width="320" height="180">{}</Representation></AdaptationSet></Period></MPD>').format
    places = {"mpd": [
        lambda u: dash("", f'<SegmentTemplate media="{u}" duration="6" timescale="1"/>'), lambda u: dash("", f'<SegmentTemplate initialization="{u}" media="$Number$.ts" duration="6" timescale="1"/>'),
        lambda u: dash(f"<BaseURL>{u}</BaseURL>", '<SegmentTemplate media="$Number$.ts" duration="6" timescale="1"/>'), lambda u: dash("", f"<BaseURL>{u}</BaseURL>"),
        lambda u: dash("", f'<SegmentList duration="6" timescale="1"><Initialization sourceURL="{u}"/>' + f'<SegmentURL media="{u}"/>' * 4 + "</SegmentList>")], "m3u8": [
        lambda u: hls(*[u] * 6), lambda u: hls("/film0.ts", "/film1.ts", "/film2.ts", "/film3.ts", u, "/film5.ts"),
        lambda u: hls(*(f"/film{i}.ts" for i in range(6))).replace("#EXTINF", f'#EXT-X-KEY:METHOD=AES-128,URI="{u}"\n#EXTINF', 1),
        lambda u: f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=9,RESOLUTION=320x180\n{u}\n", lambda u: lab.master((180,), where="/film.m3u8") + f"\n#EXT-X-STREAM-INF:BANDWIDTH=9999999\n{u}\n",
        lambda u: f'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="a",URI="{u}"\n#EXT-X-STREAM-INF:BANDWIDTH=9,AUDIO="a"\n/film.m3u8\n']}
    for bad in ("http://[x/a.ts", "http://film.test:port/a.ts", "http://film.test:99999/a.ts", "//[", "https://", "http://" + "x" * 300 + "/a.ts"):
        with lab.Site() as site:
            names = []
            for end, of_kind in places.items():
                for i, text in enumerate(of_kind):
                    names.append(f"/bad{i}.{end}")
                    site.set(names[-1], text(bad), lab.HLS if end == "m3u8" else "application/dash+xml")
            r = lab.scan(fill(site, films, frames("/ad-frame"), video(*names, "/film.mp4", bad), f'<iframe src="{bad}"></iframe><meta property="og:image" content="{bad}">'))
            assert r.code == 0 and [p["duration"] for p in r.picks if p["file"] == "film.mp4"] == [24.0] and len(r.picks) > 5, (bad, r)


# ---- how many requests -----------------------------------------------------------------------


@together
@pytest.mark.parametrize("limit", ["requests", "room", "bytes"])  # room: the lists need all of them, so none is left to look at a segment
def test_limits_per_scan(films, limit):
    with lab.Site() as site:
        far = [site.url(f"/v{i}.m3u8", "other.test") for i in range(30)]
        big = [] if limit != "bytes" else [f"/page{i}" for i in range(12)]  # 36 MB of pages before 72 MB of playlists
        link = fill(site, films, video(*far), frames(*big))
        for name in big:
            site.set(name, page("<p>" + "x" * (3 << 20)))
        text = lab.master((180,), where="/one.m3u8") if limit != "bytes" else hls(*("a" * 900 + ".ts" for _ in range(4000)))
        for i in range(30):
            site.set(f"/v{i}.m3u8", text, lab.HLS)
        site.set("/one.m3u8", hls("/film0.ts", "/film1.ts"), lab.HLS)
        if limit == "requests":
            site.routes["/two.m3u8"] = site.routes["/one.m3u8"]
            site.moved("/one.m3u8", "/two.m3u8")
        r = lab.scan(link)
        assert r.code == 0 and r.stats["complete"] is (limit == "room"), r
        if limit == "room":
            assert len(r.picks) == 30 and all(p["duration"] and not p["failed"] for p in r.picks), r.picks
        assert len([x for x in site.log if x["host"].startswith("other.test")]) <= 60 and len(site.log) <= 120
        assert len(site.log) == r.stats["requests"]
        assert r.stats["bytes"] <= (64 + 6 * 4) << 20 and r.peak < 400


def big_film(site: lab.Site, films, heights=range(90, 810, 90), sounds: int = 3, host: str = "film.test", codecs: bool = True) -> str:
    """A film in eight qualities and three sounds apart, each with segments of its own name."""
    site.files(films)
    for h in heights:
        site.set(f"/q{h}.m3u8", hls(*(f"/q{h}/{i}.ts" for i in range(6))), lab.HLS)
        for i in range(6):
            site.routes[f"/q{h}/{i}.ts"] = site.routes[f"/mute{i}.ts"]
    for s in range(sounds):
        site.set(f"/s{s}.m3u8", hls(*(f"/s{s}/{i}.ts" for i in range(6))), lab.HLS)
        for i in range(6):
            site.routes[f"/s{s}/{i}.ts"] = site.routes[f"/sound{i}.ts"]
    site.set("/big.m3u8", lab.master(heights, sounds, codecs=codecs), lab.HLS)
    return site.url("/big.m3u8", host)


@together
@pytest.mark.parametrize("load", ["frames", "redirects", "near", "chain200"])
def test_get_request_budget(films, tmp, load):
    with lab.Site() as site:
        far = big_film(site, films, host="other.test")
        inner = {"near": video(*(site.url(f"/{i:020x}abc/big.m3u8", "other.test") for i in range(0x5f2a9c81b7e34d60, 0x5f2a9c81b7e34d60 + 8))),
                 "chain200": video("/hop0.mp4", far)}.get(load, video(far))
        for i in range(0x5f2a9c81b7e34d60, 0x5f2a9c81b7e34d60 + 8):
            site.routes[f"/{i:020x}abc/big.m3u8"] = site.routes["/big.m3u8"]
        for i in range(200):
            site.moved(f"/hop{i}.mp4", f"/hop{i + 1}.mp4")
            site.moved(f"/hop{i}", f"/hop{i + 1}")
        way = "/move{}" if load == "redirects" else "/part{}"
        site.set("/film.html", page(*([frames(*(f"/hop{i}" for i in range(0, 30, 10)))] if load == "chain200" else []), frames(*(way.format(i) for i in range(12)))))
        for i in range(12):
            site.moved(f"/move{i}", f"/part{i}")
            site.set(f"/part{i}", page(inner if i == (8 if load == "chain200" else 11) else "nothing"))
        link = site.url("/film.html")
        r = lab.scan(link)
        assert r.code == 0, r
        keys = [p["key"] for p in r.picks if p["file"] in ("big.m3u8", "hop0.mp4")]
        assert len(keys) == {"near": 8, "chain200": 2}.get(load, 1), r.picks
        for p in [p for p in r.picks if p["key"] in keys][:2]:
            key = p["key"]
            site.log.clear()
            g = lab.get(key, link, tmp, "--force-overwrites")
            asked = before_the_film(site)
            assert len(asked) <= 40 and len([x for x in asked if x["host"].startswith("other.test")]) <= 25, [x["path"] for x in asked]
            assert g.files and lab.kinds(g.files[0]) == {"video", "audio"} or g.why == "gone", g
            if load in ("frames", "redirects") or load == "chain200" and p["file"] == "big.m3u8":
                assert g.files, g


@together
def test_film_on_the_page_itself_opens_no_frame(films, tmp):
    with lab.Site() as site:
        big_film(site, films)
        site.set("/film.html", page(video("/big.m3u8"), frames(*(f"/part{i}" for i in range(12)))))
        link = site.url("/film.html")
        key, _r = film_key(site, link, "big.m3u8")
        site.log.clear()
        assert lab.get(key, link, tmp).files
        asked = [x["path"] for x in before_the_film(site)]
        # 14 before 1.2.0; then two pieces of the picture and the playlists and pieces of the sounds for the fingerprint
        assert len(asked) <= 22 and not [p for p in asked if "part" in p], asked
        assert len(asked) == len(set(asked))  # nothing is read twice


@together
def test_one_other_host_gets_at_most_35(films, tmp):
    with lab.Site() as site:
        far = big_film(site, films, host="other.test")
        site.set("/film.html", page(frames(*(site.url(f"/move{i}", "other.test") for i in range(12)))))
        for i in range(12):
            site.moved(f"/move{i}", f"/part{i}")
            site.set(f"/part{i}", page(video(far) if i == 11 else "nothing"))
        link = site.url("/film.html")
        key, _r = film_key(site, link, "big.m3u8")
        site.log.clear()
        g = lab.get(key, link, tmp)
        assert len([x for x in before_the_film(site) if x["host"].startswith("other.test")]) <= 35  # MAX_GET_PER_HOST, 25 before 1.2.0
        assert g.why == "gone" or lab.kinds(g.files[0]) == {"video", "audio"}, g


@together
def test_connect_is_not_counted(films, tmp):
    """Through a proxy every https connection has a line of its own; 40 requests stay 40."""
    with lab.Site(tls=True) as site, lab.Proxy() as proxy:
        far = big_film(site, films, host="other.test")
        close = {"Connection": "close"}
        for i in range(12):
            site.set(f"/move{i}", "", status=302, headers={"Location": f"/part{i}", **close})
            site.set(f"/part{i}", page(video(far) if i == 11 else "nothing"), headers=close)
        site.set("/film.html", page(frames(*(f"/move{i}" for i in range(12)))), headers=close)
        link, extra = site.url("/film.html"), ["--proxy", proxy.url, "--no-check-certificates"]
        r = lab.scan(link, *extra)
        assert r.code == 0 and len(r.picks) == 1, r
        site.log.clear()
        proxy.log.clear()
        g = lab.get(r.picks[0]["key"], link, tmp, *extra)
        assert g.files and lab.kinds(g.files[0]) == {"video", "audio"}, g
        assert len(before_the_film(site)) + len(proxy.log) > 40 >= len(before_the_film(site))


@together
@pytest.mark.parametrize("codecs", [True, False], ids=["codecs", "no codecs"])
def test_film_never_comes_without_its_sound(films, tmp, codecs):
    with lab.Site() as site:
        far = big_film(site, films, heights=(90, 180), sounds=2, codecs=codecs)
        link = fill(site, films, video(far))
        key, _r = film_key(site, link, "big.m3u8")
        g = lab.get(key, link, tmp, "--force-overwrites")
        assert g.files and lab.kinds(g.files[0]) == {"video", "audio"}, g
        site.set("/s0.m3u8", "no", status=404)
        g = lab.get(key, link, tmp, "--force-overwrites")
        assert g.files and lab.kinds(g.files[0]) == {"video", "audio"}, g  # the other language
        site.set("/s1.m3u8", "no", status=404)
        g = lab.get(key, link, tmp, "--force-overwrites")
        assert g.why == "gone" and not g.files, g


@together
@pytest.mark.parametrize("wish, height", [("res:360", 360), ("res:400", 360), ("", 720)])
def test_chosen_quality_is_kept(films, tmp, wish, height):
    """The frames use up all requests but the three kept back: the wished quality and its sound are read first."""
    with lab.Site() as site:
        big_film(site, films)
        site.set("/film.html", page(video("/big.m3u8"), frames(*(f"/go{i}/0" for i in range(12)))))
        for i in range(12):
            for step in range(5):
                site.moved(f"/go{i}/{step}", f"/go{i}/{step + 1}")
            site.set(f"/go{i}/5", page("nothing"))
        link = site.url("/film.html")
        key, _r = film_key(site, link, "big.m3u8")
        site.routes["/q90/2.ts"] = site.routes["/mute1.ts"]  # looks a little different now, so the frames are searched too
        site.log.clear()
        g = lab.get(key, link, tmp, *(["-S", wish] if wish else []))
        assert g.files and lab.kinds(g.files[0]) == {"video", "audio"}, g
        assert {m[1] for x in site.log if (m := re.match(r"/q(\d+)/", x["path"])) and "range" not in x} == {str(height)}
        assert 38 <= len(before_the_film(site)) <= 40


# ---- one pick, one video ---------------------------------------------------------------------


@together
@pytest.mark.parametrize("way", ["get", "own"])
def test_pick_is_one_video(films, tmp, way):
    """A frame that turns out to be a list of 60 is marked, and never gives more than one video."""
    with lab.Site() as site:
        site.files(films)
        listed = lab.mediasite(site, site.url("/ad.mp4"), videos=60)
        site.set("/film.html", page(frames(listed), video("/film.mp4")))
        link = site.url("/film.html")
        r = lab.scan(link)
        assert r.code == 0, r
        (p,) = [p for p in r.picks if p["kind"] == "embed"]
        assert p["many"] and p["ie"] == "MediasiteCatalog" and sum(x["many"] for x in r.picks) == 1
        g = lab.get(p["key"], link, tmp) if way == "get" else lab.own(lab.own_key("MediasiteCatalog", listed), listed, tmp)
        assert len(g.files) == 1, g
        assert site.paths().count("/ad.mp4") <= 2


@together
def test_lone_list_is_whole(films, tmp):
    with lab.Site() as site:
        site.files(films)
        listed = lab.mediasite(site, site.url("/ad.mp4"), videos=3)
        site.set("/film.html", page(frames(listed)))
        r = lab.scan(site.url("/film.html"))
        assert r.code == 0 and [(p["kind"], p["many"]) for p in r.picks] == [("embed", True)], r
        g = lab.own(lab.own_key("MediasiteCatalog", listed), listed, tmp, items="1:3")
        assert g.code == 0 and len(set(g.files)) == 3, g


@together
def test_ownlist_keeps_its_count(films, tmp):
    with lab.Site() as site:
        site.files(films)
        listed = lab.mediasite(site, site.url("/ad.mp4"), videos=60)
        g = lab.own(lab.own_key("MediasiteCatalog", listed), listed, tmp, items="1:3")
        assert g.code == 0 and len(set(g.files)) == 3, g


@together
def test_embedded_video_of_another_site(films, tmp):
    with lab.Site() as site:
        site.files(films)
        lecture = lab.mediasite(site, site.url("/film.mp4"))
        site.set("/film.html", page(frames(lecture)))
        link = site.url("/film.html")
        r = lab.scan(link)
        assert r.code == 0 and len(r.picks) == 1, r
        p = r.picks[0]
        assert (p["ie"], p["title"], p["duration"], p["many"], p["failed"]) == ("Mediasite", "Lecture", 24, False, False)
        same(lab.get(p["key"], link, tmp), films / "film.mp4")
        known = lab.scan(link, args=f";known=Mediasite:{lecture.rpartition('/')[2]}")
        assert known.code == 0 and known.picks[0]["known"] and known.picks[0]["duration"] is None, known


# ---- when the scan fails: the generic extractor inside the guard ------------------------------------


def about(link: str, seconds: int) -> str:
    """A page that describes its video for search engines."""
    return page('<script type="application/ld+json">' + json.dumps({
        "@context": "https://schema.org", "@type": "VideoObject", "name": "Film", "contentUrl": link, "duration": f"PT{seconds}S"}) + "</script>")


def refusing(how: str, body: str):
    """The page answers the first pass, then the scan gets something else."""
    def answer(h):
        if h.turn == 2:
            if how in ("403", "429"):
                return "no", "text/plain", int(how)
            if how == "slow":
                time.sleep(20)
            if how == "empty":
                return (page("nothing"),)
        return (body,)
    return answer


@together
@pytest.mark.parametrize("how", ["403", "429", "slow", "empty"])
def test_failed_scan_keeps_guard(films, tmp, how):
    with lab.Site() as site:
        site.files(films)
        site.set("/film.html", refusing(how, page(video(site.url("/film.mp4", INSIDE)))))
        link = site.url("/film.html")
        seen = lab.first(link)
        assert seen.code == 0, seen
        r = lab.scan(link)
        assert r.why == {"empty": ""}.get(how, "page") and (how != "empty" or r.stats["complete"] and r.picks == [] and not r.stats["blocked"]), r
        site.log.clear()
        g = lab.generic(link, lab.mark(seen.data), tmp)
        assert not g.files and g.code and "MATPICK blocked" in g.err, g
        assert site.at(INSIDE) == []


@together
def test_page_with_only_an_internal_video_is_unsafe(films):
    with lab.Site() as site:
        r = lab.scan(fill(site, films, video(site.url("/film.mp4", INSIDE))))
        assert r.code == 0 and r.picks == [] and r.stats["blocked"] == 1 and r.stats["complete"], r


@together
def test_generic_with_guard_downloads(films, tmp):
    """Eight pages, one first pass for all of them."""
    ways = ["403", "429", "slow", "empty", "list", "moved", "described", "described playlist"]
    with lab.Site() as site:
        site.files(films)
        links = {}
        for n, how in enumerate(ways):
            body = page(video("/film.mp4", "/ad.mp4") if how == "list" else video("/film.mp4"))
            if how.startswith("described"):
                body = about(site.url("/film.m3u8" if "playlist" in how else "/film.mp4"), 24)
            site.set(f"/{n}.html", body if how == "moved" else refusing(how if how in ("429", "slow", "empty") else "403", body))
            links[how] = site.url(f"/{n}.html")
            if how == "moved":
                links[how] = site.url(site.set("/old.html", page(f'<meta http-equiv="refresh" content="0; url={links[how]}">')))
        first = lab.first(*links.values())
        assert first.code == 0, first
        seen = dict(zip(ways, map(json.loads, first.out.splitlines()), strict=True))

        def one(how):
            link, asked = links[how], f"/{ways.index(how)}.html"
            assert lab.scan(link).code == (0 if how in ("empty", "moved") else 1), how
            before = site.paths().count(asked)
            (tmp / asked[1]).mkdir()
            g = lab.generic(link, lab.mark(seen[how]), tmp / asked[1], items="1:2" if how == "list" else "1")
            if how == "list":
                assert [lab.picture(f) for f in g.files] == [lab.picture(films / f"{n}.mp4") for n in ("film", "ad")], g
            else:
                same(g, films / "film.mp4")
            assert site.paths().count(asked) == before + 1, how

        with ThreadPoolExecutor(len(ways)) as pool:
            list(pool.map(one, ways))


@together
@pytest.mark.parametrize("change", ["count", "id", "duration", "elsewhere"])
def test_generic_other_videos_is_gone(films, tmp, change):
    with lab.Site() as site:
        site.files(films)
        lecture = lab.mediasite(site, site.url("/film.mp4"))
        old = about(site.url("/film.mp4"), 24) if change == "duration" else page(video("/film.mp4"))
        new = {"count": page(video("/film.mp4", "/ad.mp4")), "duration": about(site.url("/film.mp4"), 6), "elsewhere": page(frames(lecture))}.get(change, old)
        site.set("/film.html", lambda h: (old if h.turn == 1 else new,))
        link = site.url("/film.html")
        seen = lab.first(link)
        assert seen.code == 0, seen
        mark = lab.mark(seen.data)
        assert change != "duration" or mark.endswith("-1-24000")
        if change == "id":
            mark = digest("gen", "another") + mark[12:]
        if change == "elsewhere":  # even when the id fits: such a link has the id of the page
            mark = digest("gen", "film") + "-1-"
        site.log.clear()
        g = lab.generic(link, mark, tmp)
        assert g.why == "gone" and not g.files, g
        assert site.paths()[0] == "/film.html" and len(site.paths()) == (2 if change == "duration" else 1)  # its head at most


def _lists(site, tmp, first_pass: list, pages: dict, mark, count: int) -> None:
    """The first pass saw ``pages["same"]``. The other ones have other videos, or the same in another order."""
    seen = lab.first(site.url(pages["same"]), *first_pass)
    assert seen.code == 0 and [bool(e.get("id")) for e in seen.data["entries"]] == [not first_pass] * count, seen

    def one(change):
        (tmp / change).mkdir()
        g = lab.generic(site.url(pages[change]), mark(seen.data), tmp / change, items=f"1:{count}")
        assert (len(set(g.files)) == count and g.code == 0) if change == "same" else (g.why == "gone" and not g.files), (change, g)

    with ThreadPoolExecutor(len(pages)) as pool:
        list(pool.map(one, pages))


@together
@pytest.mark.parametrize("flat", [True, False], ids=["links", "opened"])
def test_generic_list_of_embedded_videos(films, tmp, flat):
    """Entries of the generic extractor are bare links. The first pass shows these, or the ids behind them."""
    with lab.Site() as site:
        site.files(films)
        lab.mediasite(site, site.url("/ad.mp4"), videos=3)
        one, two, three = (site.url(f"/Mediasite/Play/{i:032x}") for i in range(3))
        pages = {name: site.set(f"/{name}.html", page(frames(*links))) for name, links in {
            "same": (one, two), "other": (one, three), "order": (two, one)}.items()}
        _lists(site, tmp, ["--flat-playlist"] if flat else [], pages, lab.mark, 2)


@together
@pytest.mark.parametrize("flat", [True, False], ids=["links", "opened"])
def test_generic_feed_of_two_kinds(films, tmp, flat):
    """A plain file has no id until it is opened, a video of a known site has: the app goes by the link of the first and
    the id of the second."""
    with lab.Site() as site:
        site.files(films)
        lecture = lab.mediasite(site, site.url("/ad.mp4"))
        site.set("/small.mp4", (films / "ad.mp4").read_bytes(), "video/mp4")
        feed = lambda links: '<?xml version="1.0"?><rss version="2.0"><channel><title>Feed</title>' + "".join(
            f"<item><title>Part</title><link>{x if '://' in x else site.url(x)}</link></item>" for x in links) + "</channel></rss>"
        pages = {name: site.set(f"/{name}", feed(links), "application/rss+xml") for name, links in {
            "same": ("/film.mp4", lecture, "/small.mp4"), "other": ("/film.mp4", lecture, "/other.mp4"),
            "order": (lecture, "/film.mp4", "/small.mp4")}.items()}
        _lists(site, tmp, ["--flat-playlist"] if flat else [], pages, pagepick._mark, 3)


LINE = "[info] Writing video thumbnail 1 to: mine.mp4"


@together
@pytest.mark.parametrize("where", ["feed", "page", "moved", "get"])
def test_name_with_a_line_break_is_no_line(films, tmp, where):
    """The app reads what yt-dlp prints line by line, so a page must not write a whole line of it."""
    with lab.Site() as site:
        site.files(films)
        name = f"Film&#10;{LINE}&#13;{LINE}&#8232;{LINE}"
        odd = "/a%0A" + quote(LINE, safe="") + "%0Ab.html"
        if where == "feed":
            items = "".join(f"<item><title>{name}</title><link>{site.url(f'/{n}.mp4')}</link></item>" for n in ("film", "ad"))
            body = f'<?xml version="1.0"?><rss version="2.0"><channel><title>{name}</title>{items}</channel></rss>', "application/rss+xml"
        else:
            body = f'<html><head><meta property="og:title" content="{name}"><title>{name}</title></head><body>{video("/film.mp4", "/ad.mp4")}</body></html>',
        site.set(odd if where == "moved" else "/film.html", lambda h: body)
        if where == "moved":
            site.set("/film.html", page(f'<meta http-equiv="refresh" content="0; url={site.url(odd)}">'))
        link = site.url("/film.html")
        if where == "get":
            r = lab.scan(link)
            g = lab.get(r.picks[0]["key"], link, tmp)
        else:
            seen = lab.first(link)
            assert seen.code == 0, seen
            g = lab.generic(link, pagepick._mark(seen.data), tmp, "--print", "MAT|%(playlist_title)j|%(title)j|%(id)j", "--no-quiet", "--no-simulate", items="1:2")
        assert g.code == 0 and len(set(g.files)) == (1 if where == "get" else 2), g
        lines = (g.out + "\n" + g.err).splitlines()
        assert not [x for x in lines if x.startswith(LINE)], g
        assert where != "moved" or any(LINE in x for x in lines), g  # it was printed
        for x in lines:
            assert not x.startswith("MAT|") or "\\n" not in x and "\\r" not in x and "\\u2028" not in x, x


@together
def test_final_link_of_a_video(films, tmp):
    with lab.Site() as site:
        link = fill(site, films, video("/go.m3u8", "/ad.mp4", "/broken.mp4"))
        site.moved("/go.m3u8", site.url("/film.m3u8?x=1", "other.test"))
        site.set("/broken.mp4", "no", status=500)
        r = lab.scan(link)
        assert r.code == 0 and [(p["file"], p["final_url"], p["duration"]) for p in r.picks] == [
            ("go.m3u8", site.url("/film.m3u8?x=1", "other.test"), 24), ("ad.mp4", site.url("/ad.mp4"), 6),
            ("broken.mp4", site.url("/broken.mp4"), None)], r
        assert r.picks[0]["key"].split("-")[1] == lab.digest(f"film.test:{site.port}", "/go.m3u8", "")
        assert sum("go.m3u8" in x or "film.m3u8" in x for x in site.paths()) == 2  # no request more


@together
def test_generic_needs_the_mark(films, tmp):
    with lab.Site() as site:
        link = fill(site, films, video("/film.mp4"))
        for want in ("", "x", f"{digest('gen', 'film-1')}-0-", f"{digest('gen', 'film-1')}"):
            assert lab.generic(link, want, tmp).why == "key", want
        assert site.log == []


@together
@pytest.mark.parametrize("way", ["get", "gen"])
def test_process_ends_after_the_error(films, tmp, way):
    """A thread that still reads an endless answer does not keep the process alive, nor its memory growing."""
    with lab.Site() as site:
        site.set("/film.html", lambda h: h.drip(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n", b"<p>x</p>" * 3000, every=0.05, seconds=150))
        link = site.url("/film.html")
        r = (lab.get("v1-" + "0" * 12 + "-" + "0" * 12 + "-n-" + "1" * 12 + "-61000", link, tmp) if way == "get"
             else lab.generic(link, f"{digest('gen', 'film-1')}-1-", tmp))
        assert r.why in ("slow", "gone") and r.after < 10 and r.peak < 400, r


# ---- links and pages as they are written ------------------------------------------------------


@together
@pytest.mark.parametrize("proxied", [False, True], ids=["direct", "proxy"])
@pytest.mark.parametrize("tls", [False, True], ids=["http", "https"])
def test_link_that_carries_another_link(films, tmp, tls, proxied):
    """A page, a frame and a video whose links name other links, one of them on this computer: that is only text."""
    with lab.Site(tls=tls) as site, lab.Proxy() as proxy:
        site.files(films)
        inside = site.url("/secret.mp4", INSIDE)
        site.set("/player.html", page(video(f"/film.mp4?from=https://a.example/b&u={inside}", inside)))
        site.set("/film.html", sample("carry", carried=f"url=https://a.example/film&u={inside}", other=site.url("/x", lab.TYPED)))
        link = site.url(f"/film.html?from=https://a.example/x&u={inside}")
        extra = ["--no-check-certificates", *(["--proxy", proxy.url] if proxied else [])]
        r = lab.scan(link, *extra)
        assert r.code == 0 and r.stats["blocked"] == 1, r  # the link that really leads there
        assert sorted((p["file"], p["duration"]) for p in r.picks) == [("ad.mp4", 6), ("film.mp4", 24)], r
        key = next(p["key"] for p in r.picks if p["duration"] == 24)
        same(lab.get(key, link, tmp, *extra), films / "film.mp4")
        assert site.at(INSIDE) == [] and bool(proxy.log) == proxied
        assert not [x for x in proxy.log if x.removeprefix("CONNECT ").removeprefix("http://").startswith(INSIDE)]


ODD = {  # a word for the link -> how the link is written
    "encoded": "{}?url=https%3A%2F%2Fa.example%2Fb", "at": "/@user{}", "semicolon": "/v;v=1{}", "space": "/a b{}", "letters": "/việt{}",
    "slashes": "//x/{}", "dots": "/x/../y/.{}", "through": "/through/https://a.example{}", "long": "{}?t=" + "a1b2" * 1000,
    "signs": "{}?a[0]=1&b={{2}}&c=1|2&d=~!$'*,:&&e", "percent": "/%2B%e1%bb%87{}", "fragment": "{}#t=1", "user": "{}", "dot": "{}", "low line": "{}",
    "country": "{}"}


def _odd(site: lab.Site, form: str, path: str) -> str:
    host = {"dot": "film.test.", "low line": "cdn_1.film.test", "country": "phimhay-việt.test"}.get(form, "film.test")
    return site.url(ODD[form].format(path), host).replace("://", "://me:word@" if form == "user" else "://")


@together
@pytest.mark.parametrize("form, where", [(form, where) for form in ODD for where in (
    ["page", "frame", "video"] if form in ("user", "dot", "low line", "country") else ["page, frame and video"])])
def test_odd_but_good_links(films, tmp, form, where):
    """All three links of a page are odd at once: each has to work, or there is no film. Those with another host one by
    one, so that the page, the frame and the video are also on different ones."""
    from html import escape

    names = {"dns": {**lab.DNS, "film.test.": [lab.PUBLIC], "cdn_1.film.test": [lab.PUBLIC], "xn--phimhay-vit-9q8f.test": [lab.PUBLIC],
                     "phimhay-việt.test".encode("idna").decode(): [lab.PUBLIC]}}
    with lab.Site() as site:
        links = {"page": site.url("/page.html"), "frame": "/frame.html", "video": "/film.mp4"}
        for name, path in {"page": "/page.html", "frame": "/frame.html", "video": "/film.mp4"}.items():
            if name in where:
                links[name] = _odd(site, form, path)
        film = (films / "film.mp4").read_bytes()

        def answer(h):
            path = h.path.partition("?")[0]
            if path.endswith(".mp4"):
                return film, "video/mp4"
            return page(frames(escape(links["frame"])) if path.endswith("page.html") else video(escape(links["video"]))),

        site.routes = type("All", (dict,), {"get": lambda *_: answer})()
        r = lab.scan(links["page"], lab=names)
        assert r.code == 0 and [(p["duration"], p["failed"]) for p in r.picks] == [(24, False)] and r.stats["blocked"] == 0, r
        g = lab.get(r.picks[0]["key"], links["page"], tmp, lab=names)
        same(g, films / "film.mp4")


def _low(films) -> bytes:
    """The film with a smaller picture and the same length, as one file."""
    with _low_lock:
        path = films / "low.mp4"
        if not path.exists():
            lab.ffmpeg("-i", films / "small.m3u8", "-i", films / "film.mp4", "-map", "0:v", "-map", "1:a", "-c", "copy", path, folder=films)
        return path.read_bytes()


_low_lock = threading.Lock()


@together
@pytest.mark.parametrize("wish, dead, name", [
    ([], "", "film.mp4"), (["-S", "res:90"], "", "low.mp4"), ([], "scan", "film.mp4"), ([], "get", "film.mp4"), ([], "both", "film.mp4"),
    (["-S", "res:90"], "best", "low.mp4")])
def test_every_source_of_a_video(films, tmp, wish, dead, name):
    """The best one, or the one that was wished; a source that does not answer in one of the two runs changes nothing."""
    with lab.Site() as site:
        site.files(films)
        low = _low(films)
        now = {"run": "scan"}
        site.set("/low.mp4", lambda h: ("no", "text/html", 404) if dead in (now["run"], "both") else (low, "video/mp4"))
        if dead == "best":
            site.set("/film.mp4", lambda h: ("no", "text/html", 404) if now["run"] == "get" else ((films / "film.mp4").read_bytes(), "video/mp4"))
        link = site.url(site.set("/film.html", sample("sources")))
        r = lab.scan(link)
        assert r.code == 0 and [(p["file"], p["duration"], p["width"], p["height"]) for p in r.picks] == [
            ("film.mp4", 24, 320, 180), ("ad.mp4", 6, 160, 90)], r
        now["run"] = "get"
        same(lab.get(r.picks[0]["key"], link, tmp, *wish), films / name)


@together
@pytest.mark.parametrize("order", ["mp4 first", "webm first"])
@pytest.mark.parametrize("webm, wish, kind", [
    ("large", {}, "mp4"), ("small", {}, "mp4"), ("large", {"container": "webm"}, "webm"), ("small", {"container": "webm"}, "webm"),
    ("large", {"prefer_h264": True}, "mp4"), ("large", {"quality": 90}, "mp4"), ("high", {}, "webm"), ("high", {"quality": 180}, "mp4")])
def test_kind_of_file_that_was_wanted(films, tmp, webm, wish, kind, order):
    """One video as MP4 and WebM. The higher picture goes first; of two equal ones the kind counts, not the size of the file."""
    names = {"large": ("320:180", "900k"), "small": ("320:180", "30k"), "high": ("640:360", "300k")}
    with _low_lock:
        file = films / f"{webm}.webm"
        if not file.exists():
            size, rate = names[webm]
            lab.ffmpeg("-i", films / "film.mp4", "-vf", f"scale={size}", "-c:v", "libvpx", "-b:v", rate, "-minrate", rate if webm == "large" else "0",
                       "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus", "-b:a", "16k", file, folder=films)
    assert (file.stat().st_size > (films / "film.mp4").stat().st_size) == (webm == "large") or webm == "high"
    with lab.Site() as site:
        site.files(films)
        sources = ['<source src="/film.mp4" type="video/mp4">', f'<source src="/{webm}.webm" type="video/webm">']
        link = site.url(site.set("/film.html", page("<video>", *(sources if order == "mp4 first" else sources[::-1]), "</video>")))
        r = lab.scan(link)
        assert r.code == 0 and len(r.picks) == 1, r
        options = {"mode": "video", "quality": "best", "container": "mp4"} | wish
        g = lab.get(r.picks[0]["key"], link, tmp, *downloader.format_selector(**options))
        assert g.code == 0 and [f.suffix for f in g.files] == [f".{kind}"], (r, g)


@together
def test_sources_of_two_videos(films, tmp):
    """A trailer, the film with a small picture, the film: two videos, although they are in one tag. And a playlist has no size of its own."""
    with lab.Site() as site:
        link = fill(site, films, '<video><source src="/ad.mp4"><source src="/small-with-sound.mp4"><source src="/film.m3u8" label="180p"></video>')
        site.set("/small-with-sound.mp4", _low(films), "video/mp4")
        r = lab.scan(link)
        assert r.code == 0 and sorted(p["duration"] for p in r.picks) == [6, 24], r
        same(lab.get(next(p["key"] for p in r.picks if p["duration"] == 24), link, tmp), films / "film.mp4")


@together
@pytest.mark.parametrize("place", ["attribute", "script"])
def test_link_with_words_like_entities(films, tmp, place):
    """"&region=" is no "(R)": the server of the film wants its words back as they were."""
    wanted = {"timestamp": "1", "region": "vn", "params": "x", "section": "2", "copy": "1", "lt": "5", "timestamp2": "3"}
    with lab.Site() as site:
        site.files(films)

        def film(h):
            words = dict(x.partition("=")[::2] for x in h.query.split("&"))
            good = all(words.get(k) == v for k, v in wanted.items())
            name = "film.mp4" if words.get("id") == ("5" if place == "attribute" else "6") else "ad.mp4"
            return ((films / name).read_bytes(), "video/mp4") if good else ("no", "text/plain", 403)

        site.set("/kept/a.mp4", film)
        site.set("/kept/b.mp4", film)
        link = site.url(site.set("/film.html", sample("entities", site=site.url(""))))
        r = lab.scan(link)
        assert r.code == 0 and sorted(p["duration"] for p in r.picks) == [6, 24], r
        same(lab.get(next(p["key"] for p in r.picks if p["duration"] == 24), link, tmp), films / "film.mp4")


@together
@pytest.mark.parametrize("shape", ["one", "qualities"])
def test_playlist_without_its_last_line(films, tmp, shape):
    with lab.Site() as site:
        site.files(films)
        cut = lambda name: re.sub(r"#EXT-X-(?:ENDLIST|PLAYLIST-TYPE:VOD)\n?", "", (films / name).read_text().replace("\r", "")).replace(
            "#EXT-X-TARGETDURATION:4", "#EXT-X-TARGETDURATION:4\n#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:00Z")
        site.set("/noend.m3u8", cut("film.m3u8"), lab.HLS)
        if shape == "qualities":
            site.set("/noend.m3u8", lab.master([90, 180], where="/n{}.m3u8", codecs=False), lab.HLS)
            site.set("/n90.m3u8", cut("small.m3u8"), lab.HLS)
            site.set("/n180.m3u8", cut("film.m3u8"), lab.HLS)
        link = site.url(site.set("/film.html", sample("noend")))
        r = lab.scan(link)
        assert r.code == 0 and [(p["file"], p["duration"], p["live"]) for p in r.picks] == [("noend.m3u8", 24, False), ("ad.mp4", 6, False)], r
        site.log.clear()
        same(lab.get(r.picks[0]["key"], link, tmp), films / "film.mp4")
        assert site.paths().count("/noend.m3u8" if shape == "one" else "/n90.m3u8") == 1  # as long as before: no second look


@together
@pytest.mark.parametrize("kind", ["from the start", "window", "slow window", "unclear"])
def test_live_streams_are_still_seen(films, tmp, kind):
    """One that grows, one that moves on, one whose segments are too long to wait for. Without any sign it can be chosen."""
    with lab.Site() as site:
        site.files(films)
        began, step = time.monotonic(), 2 if "slow" not in kind and kind != "unclear" else 30

        def stream(h):
            n = 0 if kind == "unclear" else int((time.monotonic() - began) / step)
            first = 0 if kind in ("from the start", "unclear") else 500 + n
            names = range(first, 4 + n) if kind == "from the start" else range(first, first + 4)
            return (f"#EXTM3U\n#EXT-X-TARGETDURATION:{step}\n#EXT-X-MEDIA-SEQUENCE:{first}\n" + "".join(
                f"#EXTINF:{step},\n/film{i % 6}.ts?n={i}\n" for i in names), lab.HLS)

        site.set("/noend.m3u8", stream)
        link = site.url(site.set("/film.html", sample("noend")))
        r = lab.scan(link)
        assert r.code == 0 and [(p["duration"], p["live"], p["failed"]) for p in r.picks] == [(None, kind != "unclear", False), (6, False, False)], r
        g = lab.get(r.picks[0]["key"], link, tmp)
        assert (g.why, len(g.files)) == (("", 1) if kind == "unclear" else ("live", 0)), g


NO_ENDING = {
    "og": ('<meta property="og:video" content="/play"><meta property="og:video:type" content="video/mp4">', ""),
    "og frame": ('<meta property="og:video" content="/embed/5"><meta property="og:video:type" content="text/html">'
                 '<meta property="og:video" content="/play"><meta property="og:video:type" content="video/mp4">', ""),
    "og untyped": ('<meta property="og:video" content="/play">', ""),
    "stream": ('<meta name="twitter:player:stream" content="/play">', ""),
    "m4v": ("", '<script>x = {file: "/film.m4v"}</script>'), "mov": ("", '<script>x = {file: "/film.mov"}</script>'),
    "slash": ("", "<script>v = {video_url: '/1234.mp4/?br=900'}</script>"),
    "typed": ("", '<script>x = {sources: [{src: "/play", type: "video/mp4"}]}</script>'),
    "player": ("", '<div id="a"></div><script>jwplayer("a").setup({"file": "\\/play", "image": "/a.jpg"})</script>'),
    "frame": ("", '<iframe src="/play"></iframe>'),
    "source": ("", '<video><source src="/play" type="video/mp4"></video>')}


def _with_an_ad(site: lab.Site, films, tmp, name: str, /, **words) -> None:
    """Both videos are listed, and the film comes out."""
    link = site.url(site.set("/film.html", sample(name, **words)))
    r = lab.scan(link)
    assert r.code == 0 and sorted(p["duration"] or 0 for p in r.picks) == [6, 24], r
    pick = next(p for p in r.picks if p["duration"] == 24)
    same(lab.get(pick["key"], link, tmp), films / "film.mp4")


@together
@pytest.mark.parametrize("how", NO_ENDING)
def test_film_without_a_known_ending(films, tmp, how):
    with lab.Site() as site:
        site.files(films)
        for path in ("/play", "/film.m4v", "/film.mov", "/1234.mp4/"):
            site.set(path, (films / "film.mp4").read_bytes(), "video/mp4")
        head, body = NO_ENDING[how]
        _with_an_ad(site, films, tmp, "noending", head=head, how=body)


@together
@pytest.mark.parametrize("frame", [
    '<iframe title="Film A > B" src="/embed/5" allowfullscreen></iframe>', '<iframe data-litespeed-src="/embed/5" src="about:blank"></iframe>',
    '<iframe src="data:text/html;base64,PGh0bWw+" data-src="/embed/5"></iframe>', '<iframe class=lazy data-lazy-src=\'/embed/5\'></iframe>',
    '<iframe src="/blank.html" data-src="/embed/5"></iframe>', '<iframe title=Film\'s src="/embed/5"></iframe><p title=\'x\'>'],
    ids=["bracket", "litespeed", "data", "lazy", "blank", "apostrophe"])
def test_frame_that_loads_late(films, tmp, frame):
    with lab.Site() as site:
        site.files(films)
        site.set("/embed/5", page(video("/film.mp4")))
        site.set("/blank.html", page())
        _with_an_ad(site, films, tmp, "lazy", how=frame)


@together
def test_link_in_an_attribute(films, tmp):
    with lab.Site() as site:
        site.files(films)
        _with_an_ad(site, films, tmp, "attribute", site=site.url("").replace("/", "\\/"))
        assert "/film.m3u8?a=1&b=2" in site.paths()


@together
@pytest.mark.parametrize("answer", ["404", "page", "slow"])
def test_player_page_when_the_file_is_gone(films, tmp, answer):
    with lab.Site() as site:
        site.files(films)
        site.set("/dead.mp4", {"404": lambda h: ("no", "text/html", 404), "page": lambda h: (page("sorry"),),
                               "slow": lambda h: time.sleep(12)}[answer])
        site.set("/embed/5", page(video("/film.mp4")))
        _with_an_ad(site, films, tmp, "spare")


@together
def test_player_page_stays_closed_when_the_file_is_there(films):
    with lab.Site() as site:
        site.files(films)
        site.set("/dead.mp4", (films / "film.mp4").read_bytes(), "video/mp4")
        r = lab.scan(site.url(site.set("/film.html", sample("spare"))))
        assert sorted(p["duration"] for p in r.picks) == [6, 24] and "/embed/5" not in site.paths(), r


@together
def test_name_with_spaces_and_brackets(films, tmp):
    with lab.Site() as site:
        site.files(films)
        for path in ("/films/Film (2024) part 1.mp4", "/films/Film%20(2024)%20part%201.mp4"):
            site.set(path, (films / "film.mp4").read_bytes(), "video/mp4")
        _with_an_ad(site, films, tmp, "brackets")
