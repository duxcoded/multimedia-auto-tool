"""The page plugin never opens this computer or its network for a page (resources/ytdlp_plugins/.../mat_page.py).

Real yt-dlp against local servers (``fixtures/pages/lab.py``). What counts is the log of the server that must not be
asked. Every test here fails when the part of the guard it is about is taken out.
"""

from __future__ import annotations

import os

import pytest
from fixtures.pages import lab
from fixtures.pages.lab import INSIDE, PUBLIC, TYPED, bench, digest, outcome, page, together, video  # noqa: F401

pytestmark = pytest.mark.skipif(not lab.READY, reason="needs Windows and the engines")
ONE = f"{digest('gen', 'film-1')}-1-"  # one video of /film.html, as the first pass of yt-dlp names it
REFRESH = '<meta http-equiv="refresh" content="0; url={}">'


def fill(site: lab.Site, films, *body: str) -> None:
    """``/film.html`` with *body*, and all films next to it."""
    site.files(films)
    site.set("/film.html", page(*body))


# ---- who may ask -----------------------------------------------------------------------------


@together
def test_scan_needs_the_run_code(films):
    with lab.Site() as site:
        fill(site, films, video("/film.mp4"))
        link = site.url("/film.html")
        other = lab.scan(link, code="0" * 32)
        none = lab.run([*lab.engine("-J", "--flat-playlist"), "--", f"matpick:{'0' * 32}:scan:{link}"])
        assert (other.why, none.why) == ("run", "run"), f"{other}\n{none}"
        assert site.log == []


@together
@pytest.mark.parametrize("scheme", ["https", "Https", "HTTPS"])
def test_link_of_a_known_site_is_left_to_its_extractor(scheme):
    """Told by the link alone, before anything is opened."""
    r = lab.scan(f"{scheme}://www.youtube.com/watch?v=aaaaaaaaaaa")
    assert r.why == "dedicated", r


@together
def test_meta_refresh_to_matpick_reaches_nothing(films):
    with lab.Site() as site:
        fill(site, films, REFRESH.format(f"matpick:{'0' * 32}:scan:{site.url('/secret.html', '127.0.0.2')}"))
        r = lab.first(site.url("/film.html", TYPED))
        assert r.why == "run", r
        assert site.at(INSIDE) == []
        assert len(site.at(TYPED)) == 1


@together
def test_page_that_calls_itself_stops(films):
    """Even a page that knows the code of the run gets one scan, not an endless one."""
    code = "c" * 32
    with lab.Site() as site:
        link = site.url("/film.html")
        fill(site, films, REFRESH.format(f"matpick:{code}:scan:{link}"),
             '<script>var hidden = {"file": "\\/film.mp4"}</script>')
        r = lab.plugin("scan", link, "-J", mine=code)  # without --flat-playlist: yt-dlp opens the page again
        assert r.code is not None and "MATPICK run" in r.err, r
        assert site.paths().count("/film.html") <= 2


# ---- behind a proxy --------------------------------------------------------------------------


@together
@pytest.mark.parametrize("way", ["http", "connect", "name", "literal"])
def test_proxy_gets_no_internal_target(films, way):
    with lab.Site() as site, lab.Proxy() as proxy:
        target = {"http": site.url("/film.mp4", "inside.test"), "connect": site.url("/film.mp4", "inside.test").replace("http:", "https:"),
                  "name": site.url("/film.mp4", "inside.test"), "literal": site.url("/film.mp4", INSIDE)}[way]
        fill(site, films, video("/go.mp4" if way in ("http", "literal") else target, "/film.mp4"))
        site.moved("/go.mp4", target)
        r = lab.scan(site.url("/film.html"), "--proxy", proxy.url)
        assert r.code == 0, r
        assert [p["file"] for p in r.picks] == ["film.mp4"]
        assert not [x for x in proxy.log if "inside.test" in x or INSIDE in x], proxy.log
        assert site.at(INSIDE) == []


@together
def test_plain_page_works_through_proxy(films, tmp):
    with lab.Site() as site, lab.Proxy() as proxy:
        fill(site, films, video("/film.m3u8"))
        link = site.url("/film.html")
        r = lab.scan(link, "--proxy", proxy.url)
        assert r.code == 0 and len(r.picks) == 1, r
        g = lab.get(r.picks[0]["key"], link, tmp, "--proxy", proxy.url)
        assert g.files and lab.picture(g.files[0]) == lab.picture(films / "film.mp4"), g
        assert len(proxy.log) == len(site.log)


@together
def test_worker_asks_no_dns_in_egress_mode(films):
    with lab.Site() as site, lab.Proxy() as proxy:
        fill(site, films, video("/film.mp4", site.url("/film.webm", "other.test"), site.url("/ad.mp4", "nowhere.test")))
        r = lab.scan(site.url("/film.html"), "--proxy", proxy.url, args=";net=egress", lab={"show_dns": True})
        assert r.code == 0, r
        assert {p["file"] for p in r.picks} >= {"film.mp4", "film.webm"}
        asked = r.err.split("LAB DNS ")[1].splitlines()[0]
        assert "test" not in asked and TYPED in asked, asked


@together
def test_no_proxy_list_works(films):
    with lab.Site() as site, lab.Proxy() as proxy:
        fill(site, films, video("/film.mp4"))
        r = lab.scan(site.url("/film.html", TYPED), env={"HTTP_PROXY": proxy.url, "HTTPS_PROXY": proxy.url,
                                                         "NO_PROXY": "localhost,127.0.0.1,::1"})
        assert r.code == 0 and len(r.picks) == 1, r
        assert proxy.log == []


@together
def test_only_the_port_of_the_proxy_is_open(films):
    with lab.Site() as site, lab.Proxy() as proxy:
        fill(site, films, video("/go.mp4", site.url("/ad.mp4", "self.test"), "/film.mp4"))
        site.moved("/go.mp4", site.url("/ad.mp4", TYPED))
        r = lab.scan(site.url("/film.html"), env={"HTTP_PROXY": proxy.url, "NO_PROXY": "127.0.0.1,self.test,film.test"},
                     lab={"dns": {**lab.DNS, "self.test": [TYPED]}})
        assert r.code == 0 and [p["file"] for p in r.picks] == ["film.mp4"], r
        assert site.at(TYPED) == []


@together
def test_known_through_proxy_reaches_nothing(films):
    with lab.Site() as site, lab.Proxy() as proxy:
        fill(site, films, video(site.url("/ad.mp4", "inside.test"), "/film.mp4"))
        r = lab.scan(site.url("/film.html"), "--proxy", proxy.url, args=";known=Youtube:aaaaaaaaaaa,Vimeo:123")
        assert r.code == 0 and [p["file"] for p in r.picks] == ["film.mp4"], r
        assert site.at(INSIDE) == [] and not [x for x in proxy.log if "inside.test" in x]


# ---- connections the guard cannot see --------------------------------------------------------


@together
def test_impersonated_request_does_not_leave(films):
    with lab.Site() as site:
        fill(site, films, video("/film.mp4"))
        r = lab.scan(site.url("/film.html"), lab={"impersonate": site.url("/secret", INSIDE)})
        assert r.code == 0 and "LAB impersonate" in r.err, r
        assert site.at(INSIDE) == []


@together
@pytest.mark.parametrize("program", ["ffmpeg", "curl", "concat"])
def test_external_programs(films, program):
    with lab.Site() as site:
        fill(site, films, video("/film.mp4"))
        words = {"ffmpeg": [lab.FFMPEG, "-i", site.url("/film.mp4", INSIDE), "-f", "null", "-"],
                 "concat": [lab.FFMPEG, "-i", f"concat:tcp://{INSIDE}:{site.port}", "-f", "null", "-"],
                 "curl": [os.path.join(os.environ["SystemRoot"], "System32", "curl.exe"), "-s", site.url("/film.mp4", INSIDE)]}[program]
        r = lab.scan(site.url("/film.html"), lab={"run": {program: [str(w) for w in words], "version": [str(lab.FFMPEG), "-version"]}})
        assert r.code == 0, r
        assert f"LAB {program} Blocked" in r.err and "LAB version ran 0" in r.err
        assert site.at(INSIDE) == []


# ---- a link of this network that the person typed ------------------------------------------------


@together
@pytest.mark.parametrize("host", ["localhost", "lan", "name"])
def test_typed_internal_link_opens_only_that_machine(films, tmp, host):
    name, mine, other = {"localhost": ("localhost", TYPED, INSIDE), "lan": (INSIDE, INSIDE, TYPED),
                         "name": ("nas.test", INSIDE, TYPED)}[host]
    with lab.Site() as site:
        fill(site, films, video("/film.mp4", "/go.mp4", site.url("/ad.mp4", other)))
        site.moved("/go.mp4", site.url("/ad.mp4", other))
        link = site.url("/film.html", name)
        r = lab.scan(link)
        assert r.code == 0 and [p["file"] for p in r.picks] == ["film.mp4"], r
        assert r.stats["blocked"] >= 2
        g = lab.get(r.picks[0]["key"], link, tmp)
        assert g.files and lab.picture(g.files[0]) == lab.picture(films / "film.mp4"), g
        assert site.at(other) == [] and site.at(mine)


@together
def test_mixed_name_blocks_inner_part(films):
    with lab.Site() as site:
        fill(site, films, video("/film.mp4"))
        lab.scan(site.url("/film.html", "mixed.test"))
        assert site.at(INSIDE) == []


@together
def test_name_that_moves_outside_stops(films):
    with lab.Site() as site:
        fill(site, films, video("/film.mp4"))
        r = lab.scan(site.url("/film.html", "moves-out.test"))
        assert r.why == "blocked", r
        assert site.log == []


@together
@pytest.mark.parametrize("host", ["inside.test", "localhost", INSIDE, "moves-in.test"])
def test_own_link_never_opens_this_network(films, tmp, host):
    with lab.Site() as site:
        site.files(films)
        link = lab.mediasite(site, site.url("/film.mp4", host), host)
        r = lab.own(lab.own_key("Mediasite", link), link, tmp)
        assert host == "moves-in.test" or (r.code and not r.files), r  # that one may come from the internet, where it was first
        assert site.at(INSIDE) == [] and site.at(TYPED) == []


@together
def test_own_link_of_the_internet_is_downloaded(films, tmp):
    with lab.Site() as site:
        site.files(films)
        link = lab.mediasite(site, site.url("/film.mp4"))
        r = lab.own(lab.own_key("Mediasite", link), link, tmp)
        assert r.files and lab.picture(r.files[0]) == lab.picture(films / "film.mp4"), r
        # another link than the one of the key, and a link that no extractor of its own takes
        assert lab.own(lab.own_key("Mediasite", link + "?x"), link, tmp).why == "gone"
        plain = site.url("/film.html")
        assert lab.own(lab.own_key("Generic", plain), plain, tmp).why == "gone"


# ---- pages that lead inside --------------------------------------------------------------------


@together
def test_scan_reaches_nothing_inside(films):
    """Nine ways in, all on one page."""
    with lab.Site() as site:
        to, me = site.url("/ad.mp4", INSIDE), f":{site.port}/ad.mp4"
        fill(site, films, video(to, "/go.mp4", site.url("/ad.mp4", "inside.test"), "/lead.m3u8", "/main.m3u8", site.url("/ad.mp4", "moves-in.test"),
                                "http://2130706434" + me, "http://[::ffff:127.0.0.2]" + me, "http://127\u30020\u30020\u30022" + me, "/film.mp4"),
             lab.frames(site.url("/film.html", INSIDE), "/go.html", site.url("/film.html", "inside.test")))
        site.moved("/go.mp4", to)
        site.moved("/go.html", site.url("/film.html", INSIDE))
        site.set("/lead.m3u8", lab.hls(site.url("/film0.ts", INSIDE), site.url("/film1.ts", INSIDE)), lab.HLS)
        site.set("/main.m3u8", f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\n{site.url('/film.m3u8', INSIDE)}\n", lab.HLS)
        r = lab.scan(site.url("/film.html"))
        assert r.code == 0 and "film.mp4" in [p["file"] for p in r.picks], r
        assert site.at(INSIDE) == []
        assert r.stats["blocked"] >= 5


@together
@pytest.mark.parametrize("part", ["segment", "key"])
def test_download_reaches_nothing_inside(films, tmp, part):
    with lab.Site() as site:
        fill(site, films, video("/lead.m3u8"))
        text = lab.hls("/film0.ts", site.url("/film1.ts", INSIDE) if part == "segment" else "/film1.ts", "/film2.ts")
        if part == "key":
            text = text.replace("#EXTINF", f'#EXT-X-KEY:METHOD=AES-128,URI="{site.url("/secret.key", INSIDE)}"\n#EXTINF', 1)
        site.set("/lead.m3u8", text, lab.HLS)
        link = site.url("/film.html")
        r = lab.scan(link)
        assert r.code == 0 and len(r.picks) == 1, r
        g = lab.get(r.picks[0]["key"], link, tmp)
        assert g.code and not g.files and "MATPICK blocked" in g.err, g
        assert site.at(INSIDE) == []


# ---- the engine changes --------------------------------------------------------------------------


@together
def test_scan_stops_without_the_hook(films):
    with lab.Site() as site:
        fill(site, films, video("/film.mp4"))
        r = lab.scan(site.url("/film.html"), lab={"no_hook": True})
        assert r.why == "guard", r
        assert site.log == []


@together
def test_missing_mpd_function_is_guard(films, tmp):
    with lab.Site() as site:
        fill(site, films, video("/film.mp4"))
        link, broken = site.url("/film.html"), {"no_mpd_function": True}
        assert lab.scan(link, lab=broken).why == "guard"
        assert lab.generic(link, ONE, tmp, lab=broken).why == "guard"
        assert site.log == []
        r = lab.first(link, lab=broken)  # the first pass goes on without this limit
        assert r.code == 0, r


# ---- the generic extractor inside the guard ------------------------------------------------------


@together
@pytest.mark.parametrize("way", ["literal", "name", "redirect", "refresh", "hls", "segment", "proxy"])
def test_generic_reaches_nothing_inside(films, tmp, way):
    with lab.Site() as site, lab.Proxy() as proxy:
        inside = site.url("/film.mp4", INSIDE)
        body = {"literal": video(inside), "name": video(site.url("/film.mp4", "inside.test")), "redirect": video("/go.mp4"),
                "refresh": REFRESH.format(site.url("/film.html", INSIDE)), "hls": video(site.url("/film.m3u8", INSIDE)),
                "segment": video("/lead.m3u8"), "proxy": video(site.url("/film.mp4", "inside.test"))}[way]
        fill(site, films, body)
        site.moved("/go.mp4", inside)
        site.set("/lead.m3u8", lab.hls(site.url("/film0.ts", INSIDE), site.url("/film1.ts", INSIDE)), lab.HLS)
        r = lab.generic(site.url("/film.html"), ONE, tmp, *(["--proxy", proxy.url] if way == "proxy" else []))
        assert r.code and not r.files and "MATPICK blocked" in r.err, r
        assert site.at(PUBLIC)
        assert site.at(INSIDE) == [] and not [x for x in proxy.log if "inside.test" in x]


@together
@pytest.mark.parametrize("way", ["direct", "proxy"])
def test_generic_typed_nas(films, tmp, way):
    with lab.Site() as site, lab.Proxy() as proxy:
        fill(site, films, video("/film.mp4"))
        r = lab.generic(site.url("/film.html", "nas.test"), ONE, tmp, *(["--proxy", proxy.url] if way == "proxy" else []))
        assert r.files and lab.picture(r.files[0]) == lab.picture(films / "film.mp4"), r
        assert site.at(INSIDE) and not site.at(TYPED)
        assert bool(proxy.log) == (way == "proxy")


@together
def test_generic_name_that_moves_outside_stops(films, tmp):
    with lab.Site() as site:
        fill(site, films, video("/film.mp4"))
        r = lab.generic(site.url("/film.html", "moves-out.test"), ONE, tmp)
        assert r.why == "blocked", r
        assert site.log == []


@together
def test_generic_from_meta_refresh_is_refused(films, tmp):
    with lab.Site() as site:
        fill(site, films, REFRESH.format(f"matpick:{'0' * 32}:gen:{site.url('/film.html', INSIDE)}"))
        link = site.url("/film.html")
        assert lab.first(link).why == "run"
        r = lab.generic(link, ONE, tmp)
        assert r.why == "page", r
        assert site.at(INSIDE) == []


@together
def test_generic_page_that_reloads_itself_is_short(films, tmp):
    with lab.Site() as site:
        link = site.url("/film.html")
        site.set("/film.html", lambda h: (page(REFRESH.format(f"{link}?{h.turn}")),))
        r = lab.generic(link, ONE, tmp)
        assert r.why == "page", r
        assert len(site.log) <= 40
