"""From the link of a page to the right file: ``probe`` and ``DownloadJob`` with the real yt-dlp and the page plugin.

Local servers only, see ``fixtures/pages/lab.py``. What the plugin itself does is tested in ``test_page_*.py``.
"""

from __future__ import annotations

import html
import json
import re
import subprocess
import threading
import time
from array import array
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fixtures.pages import lab
from fixtures.pages.lab import INSIDE, frames, page, sample, together, video

from mat.core import downloader as dl
from mat.core import errors
from mat.core import pagepick as pp

pytestmark = pytest.mark.skipif(not lab.READY, reason="needs Windows and the engines")
NOTICE = "download.notice_not_scanned"
bench, outcome = lab.bench, lab.outcome


@pytest.fixture(scope="module", autouse=True)
def _engines(tmp_path_factory: pytest.TempPathFactory):
    """For the whole file: its tests run beside each other, also between the setup of two of them."""
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("MAT_DATA_DIR", str(tmp_path_factory.mktemp("data")))
    monkeypatch.setenv("MAT_CONFIG_DIR", str(tmp_path_factory.mktemp("config")))
    monkeypatch.setenv("PAGE_LAB", json.dumps({"dns": lab.DNS, "public": [lab.PUBLIC]}))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(dl, "_engine_paths", lambda: (lab.YTDLP, lab.FFMPEG.parent, lab.DENO))
    monkeypatch.setattr(dl, "_plugin_args", lambda d: ["--plugin-dirs", str(lab.HERE / "plugins"), "--plugin-dirs", str(d)])
    yield
    monkeypatch.undo()


def probe(url: str, **kw) -> dl.MediaInfo:
    with lab._slots:  # yt-dlp has a time limit there, and must not wait for twenty others
        return dl.probe(url, **kw)


def download(url: str, folder: Path, **kw) -> tuple[dl.DownloadJob, list[str]]:
    kw = {"filename_template": "%(id)s-%(playlist_index|0)s.%(ext)s"} | kw
    job = dl.DownloadJob("j", dl.DownloadOptions(url=url, output_dir=folder, **kw))
    statuses: list[str] = []
    job.status_changed.connect(statuses.append)
    with lab._slots:
        job.run()
    return job, statuses


def saved(folder: Path) -> list[str]:
    """What is in the folder, whatever the job says."""
    return sorted(lab.picture(p) if p.suffix == ".mp4" else p.name for p in folder.iterdir())


def slowly(site: lab.Site, name: str, data: bytes, seconds: float = 6.0) -> None:
    """The whole file only comes after a while, so that two downloads of it can meet."""
    site.set(name, data, "video/mp4")
    real = site.routes[name]

    def answer(h):
        if h.headers.get("Range") in (None, "bytes=0-"):
            time.sleep(seconds)
        return real(h)

    site.routes[name] = answer


def files(job: dl.DownloadJob) -> list[str]:
    assert job.state == "done", (job.error_key, job.raw_log)
    return [lab.picture(Path(p)) for p in job.output_paths]


@pytest.mark.parametrize("analyzed", [True, False])
@together
def test_the_film_and_not_the_ad(analyzed: bool, films: Path, tmp: Path) -> None:
    """The four sample pages, with the list on screen and without. The sample film is 24 seconds long: alone in a frame
    it may be an ad next to a film that nobody sees (K13), so without the list the app asks, and with it, it is marked
    but can be chosen."""
    with lab.Site() as site:
        site.files(films)
        for p in ("frame", "onlyframe", "two", "js", "player"):
            site.set(f"/{p}.html", sample(p))
        site.set("/poster.jpg", b"\xff\xd8\xff" + bytes(200), "image/jpeg")

        def one(name: str) -> None:
            url = site.url(f"/{name}.html")
            kw = {}
            if analyzed:
                info = probe(url)
                film = info.picks[0]
                assert (film.duration, film.suspected, info.ticket) == (24, name == "onlyframe", ""), info.picks
                assert len(info.picks) == (2 if name in ("frame", "two") else 1)
                kw = {"pick": film.key, "pick_url": film.own_url}
            job, statuses = download(url, tmp / name, **kw)
            if name == "onlyframe" and not analyzed:
                assert (job.state, job.error_key, saved(tmp / name) if (tmp / name).exists() else []) == ("failed", errors.PICK_REQUIRED, [])
                return
            assert files(job) == [lab.picture(films / "film.mp4")]
            assert statuses[-1] == "download.status.done" and ("download.status.scanning" in statuses) is not analyzed

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, ("frame", "onlyframe", "two", "js")))


@together
def test_page_that_refuses_the_scan(films: Path, tmp: Path) -> None:
    with lab.Site() as site:
        site.files(films)
        one = page(video("/film.mp4"))
        for path in ("/a.html", "/b.html"):  # the third visit, of the download, is answered again
            site.set(path, lambda h: ("no", "text/html", 403) if h.turn == 2 else (one,))
        site.set("/list.html", lambda h: ("no", "text/html", 403) if h.turn == 2 else (page(video("/film.mp4", "/ad.mp4")),))
        site.set("/inside.html", lambda h: ("no", "text/html", 403) if h.turn == 2 else (page(video(site.url("/film.mp4", INSIDE))),))
        film, ad = (lab.picture(films / f"{n}.mp4") for n in ("film", "ad"))

        info = probe(site.url("/a.html"))
        assert info.ticket.startswith("matpick:gen:") and (info.notice, info.entries, info.thumbnail_url) == (NOTICE, 1, None)
        site.log.clear()
        job, statuses = download(site.url("/a.html"), tmp / "a", ticket=info.ticket)
        assert files(job) == [film] and statuses[-1] == "download.status.done"
        assert site.paths().count("/a.html") == 1  # opened once

        job, statuses = download(site.url("/b.html"), tmp / "b")
        assert files(job) == [film] and statuses[-1] == "download.status.done_not_scanned"

        info = probe(site.url("/list.html"))
        assert info.entries == 2
        job, _ = download(site.url("/list.html"), tmp / "list", ticket=info.ticket)
        assert files(job) == [film, ad]

        site.log.clear()
        job, _ = download(site.url("/inside.html"), tmp / "in")
        before = len(site.at(INSIDE))  # only the download is looked at here
        assert (job.state, job.error_key) == ("failed", errors.SCAN_UNSAFE), job.raw_log
        ticket = "matpick:gen:" + lab.mark({"id": "inside-1"}) + ":" + site.url("/inside.html")
        site.log.clear()
        job, _ = download(site.url("/inside.html"), tmp / "in", ticket=ticket)
        assert job.error_key == errors.SCAN_UNSAFE and site.at(INSIDE) == [], before


@together
def test_what_a_page_without_a_video_says(films: Path, tmp: Path) -> None:
    with lab.Site() as site:
        site.files(films)
        site.set("/none.html", page("<p>words</p>"))
        site.set("/inside.html", page(video(site.url("/film.mp4", INSIDE))))
        site.set("/lock.m3u8", (films / "film.m3u8").read_text().replace(
            "#EXTINF", '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x",KEYFORMAT="com.apple.streamingkeydelivery"\n#EXTINF', 1), lab.HLS)
        site.set("/drm.html", page(video("/lock.m3u8")))
        site.set("/bot.html", "x", status=403, headers={"cf-mitigated": "challenge", "Server": "cloudflare"})
        want = {"none": errors.NO_VIDEO_ON_PAGE, "inside": errors.SCAN_UNSAFE, "drm": errors.DRM_PROTECTED, "bot": errors.BOT_CHECK_PAGE}

        def one(name: str) -> str:
            try:
                return repr(probe(site.url(f"/{name}.html")).picks)
            except dl.MatError as exc:
                return exc.key

        with ThreadPoolExecutor(4) as pool:
            assert dict(zip(want, pool.map(one, want))) == want


@together
def test_a_part_inside_the_network_fails(films: Path, tmp: Path) -> None:
    """One segment out of six: yt-dlp alone would leave it out and call that a success."""
    with lab.Site() as site:
        site.files(films)
        lines = (films / "film.m3u8").read_text().replace("film3.ts", site.url("/film3.ts", INSIDE))
        site.set("/mixed.m3u8", lines, lab.HLS)
        site.set("/p.html", page(video("/mixed.m3u8")))
        info = probe(site.url("/p.html"))
        assert len(info.picks) == 1 and not pp.needs_list(info.picks)
        job, _ = download(site.url("/p.html"), tmp / "o", pick=info.picks[0].key)
        assert (job.state, job.error_key) == ("failed", errors.SCAN_UNSAFE), job.raw_log
        assert site.at(INSIDE) == []


@together
def test_video_of_a_dedicated_extractor(films: Path, tmp: Path) -> None:
    with lab.Site() as site:
        site.files(films)
        site.set("/p.html", page(frames(lab.mediasite(site, site.url("/film.mp4"), "other.test"))))
        info = probe(site.url("/p.html"))
        assert len(info.picks) == 1 and info.picks[0].kind == "embed", info
        job, _ = download(site.url("/p.html"), tmp, pick=info.picks[0].key, pick_url=info.picks[0].own_url)
        assert files(job) == [lab.picture(films / "film.mp4")]


@together
def test_embedded_list(films: Path, tmp: Path) -> None:
    """As many as the user has seen, although the list is longer now. Without the first pass the list stays locked."""
    with lab.Site() as site:
        site.files(films)
        link = lab.mediasite(site, site.url("/ad.mp4"), "other.test", 5)
        site.set("/p.html", page(frames(link)))  # yt-dlp does not know lists of this site as embeds, only the plugin does
        info = probe(site.url("/p.html"), playlist=True)
        assert [pp.lock(p) for p in info.picks] == ["many"], info
        ticket = f"matpick:ownlist:3:{pp.own_key('MediasiteCatalog', link)}:{link}"
        job, _ = download(site.url("/p.html"), tmp, playlist=True, ticket=ticket)
        assert files(job) == [lab.picture(films / "ad.mp4")] * 3


@together
def test_embeds_of_a_page_that_refuses_the_scan(films: Path, tmp: Path) -> None:
    """The first pass of a playlist gives them without an id. The page is compared all the same."""
    with lab.Site() as site:
        site.files(films)
        lab.mediasite(site, site.url("/ad.mp4"), "other.test", 5)
        links = [site.url(f"/Mediasite/Play/{i:032x}", "other.test") for i in range(5)]
        later = {"same": links[:3], "another": [*links[:2], links[4]], "order": [links[1], links[0], links[2]], "more": links[:4],
                 "fewer": links[:2]}

        def one(name: str) -> str:
            url = site.url(site.set(f"/{name}.html", lambda h: ("no", "text/html", 403) if h.turn == 2 else (
                page(frames(*(links[:3] if h.turn == 1 else later[name]))),)))
            info = probe(url, playlist=True)
            assert info.ticket.startswith("matpick:gen:") and (info.entries, info.notice) == (3, NOTICE), info
            job, _ = download(url, tmp / name, playlist=True, ticket=info.ticket)
            return f"{len(files(job))} files" if job.state == "done" else job.error_key

        with ThreadPoolExecutor(5) as pool:
            got = dict(zip(later, pool.map(one, later)))
        assert got == {**dict.fromkeys(later, errors.PICK_GONE), "same": "3 files"}


# ---- as many files as there should be -------------------------------------------------------------


@together
def test_videos_with_the_same_title(films: Path, tmp: Path) -> None:
    """A page with two videos that both have its title, and names without an id."""
    with lab.Site() as site:
        site.files(films)
        url = site.url(site.set("/two.html", page(video("/film.mp4", "/ad.mp4"), title="Same")))
        both = sorted(lab.picture(films / f"{n}.mp4") for n in ("film", "ad"))
        picks = probe(url).picks
        assert [p.title for p in picks] == ["Same", "Same"]

        def one(folder: str, pick: pp.PickInfo, **kw) -> dl.DownloadJob:
            job = dl.DownloadJob("j", dl.DownloadOptions(url=url, output_dir=tmp / folder, pick=pick.key, pick_url=pick.own_url,
                                                         filename_template="%(title)s.%(ext)s", **kw))
            with lab._slots:
                job.run()
            return job

        jobs = [one("after", p) for p in picks]
        assert [files(j) for j in jobs] == [[lab.picture(films / "film.mp4")], [lab.picture(films / "ad.mp4")]]
        assert saved(tmp / "after") == both
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda p: one("beside", p, prefer_h264=True), picks))
        assert saved(tmp / "beside") == both and all("(H.264)" in f.name for f in (tmp / "beside").iterdir())


@together
def test_whole_page_without_a_look_at_it(films: Path, tmp: Path) -> None:
    """``playlist`` and no analysis: all the videos, not only the best one."""
    with lab.Site() as site:
        site.files(films)
        url = site.url(site.set("/three.html", page(video("/film.mp4", "/ad.mp4", "/film.webm"), title="Same")))
        for name, playlist, n in (("all", True, 3), ("one", False, 1)):
            job = dl.DownloadJob("j", dl.DownloadOptions(url=url, output_dir=tmp / name, playlist=playlist,
                                                         filename_template="%(title)s.%(ext)s"))
            statuses: list[str] = []
            job.status_changed.connect(statuses.append)
            with lab._slots:
                job.run()
            assert len(files(job)) == n == len(set(saved(tmp / name))) and statuses[-1] == "download.status.done"


@pytest.mark.parametrize("playlist", [True, False])
@together
def test_feed_of_a_podcast(playlist: bool, films: Path, tmp: Path) -> None:
    """More than the plugin compares. Every episode comes, and nobody calls it an ad."""
    with lab.Site() as site:
        lab.ffmpeg("-f", "lavfi", "-i", "sine=440:d=1", "-b:a", "32k", tmp / "a.mp3", folder=tmp)
        items = "".join(f'<item><title>Ep {i}</title><link>{site.url(f"/ep/{i}.html")}</link>'
                        f'<enclosure url="{site.url(f"/ep{i}.mp3")}" type="audio/mpeg" length="1"/></item>' for i in range(25))
        site.set("/feed", f'<?xml version="1.0"?><rss version="2.0"><channel><title>Pod</title>{items}</channel></rss>',
                 "application/rss+xml")
        for i in range(25):
            site.set(f"/ep{i}.mp3", (tmp / "a.mp3").read_bytes(), "audio/mpeg")
        job, statuses = download(site.url("/feed"), tmp / "o", playlist=playlist)
        assert job.state == "done", job.raw_log
        assert len(list((tmp / "o").iterdir())) == 25 == len(job.output_paths) and statuses[-1] == "download.status.done"
        info = probe(site.url("/feed"), playlist=playlist)
        assert (info.entries, info.notice) == (25, "")
        for box in (True, False):  # the box may be changed after the analysis
            job, _ = download(site.url("/feed"), tmp / f"o{box}", playlist=box, ticket=info.ticket)
            assert job.state == "done" and len(list((tmp / f"o{box}").iterdir())) == 25, job.raw_log


@pytest.mark.parametrize("playlist", [True, False])
@together
def test_feed_of_files_and_a_known_site(playlist: bool, films: Path, tmp: Path) -> None:
    """An episode may be a plain file or a page of a site that has its own extractor."""
    with lab.Site() as site:
        site.files(films)
        lab.ffmpeg("-f", "lavfi", "-i", "sine=440:d=1", "-b:a", "32k", tmp / "a.mp3", folder=tmp)
        links = [site.url("/ep0.mp3"), lab.mediasite(site, site.url("/film.mp4")), site.url("/ep2.mp3")]
        site.set("/feed", '<?xml version="1.0"?><rss version="2.0"><channel><title>Pod</title>' + "".join(
            f"<item><title>Ep {i}</title><link>{x}</link></item>" for i, x in enumerate(links)) + "</channel></rss>", "application/rss+xml")
        for i in (0, 2):
            site.set(f"/ep{i}.mp3", (tmp / "a.mp3").read_bytes(), "audio/mpeg")
        info = probe(site.url("/feed"), playlist=playlist)
        for n, (box, ticket) in enumerate(((playlist, ""), (True, info.ticket), (False, info.ticket))):
            job, statuses = download(site.url("/feed"), tmp / f"o{n}", playlist=box, **({"ticket": ticket} if ticket else {}))
            assert job.state == "done", (n, info, job.error_key, job.raw_log)
            assert len(list((tmp / f"o{n}").iterdir())) == 3 == len(job.output_paths), (n, info, job.raw_log)


@together
def test_blocked_part_in_a_list(films: Path, tmp: Path) -> None:
    """The page refused the scan, and one segment of the first video lies in the network at home."""
    with lab.Site() as site:
        site.files(films)
        site.set("/mixed.m3u8", (films / "film.m3u8").read_text().replace("film3.ts", site.url("/film3.ts", INSIDE)), lab.HLS)
        two = page(video("/mixed.m3u8", "/ad.mp4"))
        url = site.url(site.set("/p.html", lambda h: ("no", "text/html", 403) if h.turn == 2 else (two,)))
        job, statuses = download(url, tmp / "o", playlist=True)
        assert files(job) == [lab.picture(films / "ad.mp4")] == saved(tmp / "o")  # no half film that looks whole
        assert statuses[-1] == "download.status.partial_not_scanned" and site.at(INSIDE) == []
        assert job.error_params == {"done": 1, "total": 2, "count": 1}


@pytest.mark.parametrize("h264", [False, True])
@together
def test_blocked_part_leaves_no_file(h264: bool, films: Path, tmp: Path) -> None:
    with lab.Site() as site:
        site.files(films)
        site.set("/mixed.m3u8", (films / "film.m3u8").read_text().replace("film3.ts", site.url("/film3.ts", INSIDE)), lab.HLS)
        url = site.url(site.set("/p.html", page(video("/mixed.m3u8"))))
        (tmp / "o").mkdir()
        (tmp / "o" / "mine.txt").write_text("x")
        for _ in range(2):  # the second time nothing may be there that yt-dlp calls "already downloaded"
            job, statuses = download(url, tmp / "o", prefer_h264=h264)
            assert (job.state, job.error_key) == ("failed", errors.SCAN_UNSAFE), job.raw_log
            assert saved(tmp / "o") == ["mine.txt"] and "download.status.converting_h264" not in statuses


@together
def test_missing_part_is_not_a_whole_film(films: Path, tmp: Path) -> None:
    """The server has lost one segment. Nothing was blocked, yt-dlp alone would leave it out and call that a success."""
    with lab.Site() as site:
        site.files(films)
        site.set("/hole.m3u8", (films / "film.m3u8").read_text().replace("film3.ts", "lost.ts"), lab.HLS)
        site.set("/lost.ts", "gone", status=404)
        url = site.url(site.set("/p.html", page(video("/hole.m3u8", "/ad.mp4"))))
        pick = next(p for p in probe(url).picks if p.file == "hole.m3u8")
        for _ in range(2):
            job, _ = download(url, tmp / "one", pick=pick.key)
            assert job.state == "failed" and job.output_paths == [], job.raw_log
            assert not list((tmp / "one").glob("*.mp4"))
        job, statuses = download(url, tmp / "all", playlist=True)
        assert files(job) == [lab.picture(films / "ad.mp4")] and statuses[-1] == "download.status.partial"
        assert job.error_params == {"done": 1, "total": 2, "count": 1}


@together
def test_long_list_is_not_opened_twice(films: Path, tmp: Path) -> None:
    """A list of a dedicated extractor, on a server that needs a second for every video."""
    with lab.Site() as site:
        site.files(films)
        link = lab.mediasite(site, site.url("/ad.mp4"), "other.test", 8)
        opened: list[int] = []
        for i in range(8):
            real = site.routes[f"/Mediasite/Play/{i:032x}"]
            site.routes[f"/Mediasite/Play/{i:032x}"] = lambda h, i=i, real=real: (opened.append(i), real(h))[1]
        job, statuses = download(link, tmp / "o")
        assert len(files(job)) == 8 and statuses[-1] == "download.status.done" and opened == list(range(8))


@together
def test_link_with_a_capital_letter(films: Path, tmp: Path) -> None:
    with lab.Site() as site:
        site.files(films)
        url = site.url(site.set("/one.html", page(video("/film.mp4")))).replace("http", "Http", 1)
        info = probe(url)
        job, _ = download(url, tmp / "a", pick=info.picks[0].key)
        assert files(job) == [lab.picture(films / "film.mp4")]
        job, _ = download(url, tmp / "b")
        assert files(job) == [lab.picture(films / "film.mp4")]


def test_the_same_video_chosen_and_not_chosen(bench, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Two jobs of the queue would write one file: the second one waits, and finds it there."""
    from PySide6.QtCore import QCoreApplication

    app = QCoreApplication.instance() or QCoreApplication([])
    films = tmp_path_factory.getbasetemp() / "page-films"
    with lab.Site() as site:
        slowly(site, "/film.mp4", (films / "film.mp4").read_bytes())
        url = site.url(site.set("/one.html", page(video("/film.mp4"))))
        pick = dl.probe(url).picks[0]
        q, idle, most = dl.DownloadQueue(2), threading.Event(), []
        q.queue_idle.connect(idle.set)
        q.job_started.connect(lambda _id: most.append(len(q._running)))
        for key in (pick.key, ""):
            q.add(dl.DownloadOptions(url=url, output_dir=tmp_path / "o", pick=key))
        end = time.monotonic() + 300
        while not idle.is_set() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.02)
        assert [j.state for j in q.jobs()] == ["done", "done"] and most == [1, 1]
        (file,) = (tmp_path / "o").iterdir()
        assert lab.picture(file) == lab.picture(films / "film.mp4")


# ---- what only the first pass saw ------------------------------------------------------------------


@pytest.mark.parametrize("name", ["type", "m4v", "slash", "sound"])
@together
def test_film_of_the_first_pass_next_to_an_ad(name: str, films: Path, tmp: Path) -> None:
    """The page plays the film in a way of its own, and a frame has an ad. Never the ad, and the film only once."""
    with lab.Site() as site:
        site.files(films)
        film = (films / "film.mp4").read_bytes()
        for path in ("/play", "/film.m4v", "/1234.mp4/"):
            site.set(path, film, "video/mp4")
        lab.ffmpeg("-f", "lavfi", "-i", "sine=440:d=3", "-b:a", "32k", tmp / "a.mp3", folder=tmp)
        site.set("/a.mp3", (tmp / "a.mp3").read_bytes(), "audio/mpeg")
        player = "<script>jwplayer('a').setup({file:'%s'%s})</script>"
        shown = {"type": player % (site.url("/play"), ",type:'mp4'"), "m4v": player % (site.url("/film.m4v"), ""),
                 "slash": player % (site.url("/1234.mp4/"), ""), "sound": '<audio src="/a.mp3"></audio>'}[name]
        site.set("/ad.html", page(video("/ad.mp4"), title="Ad"))
        url = site.url(site.set("/p.html", page(shown, frames("/ad.html"))))
        info = probe(url)
        assert len(info.picks) == 2 and pp.needs_list(info.picks) and info.picks[1].file == "ad.mp4", info.picks
        first = info.picks[0]
        assert name != "sound" or first.first_pass == "all"
        for folder, kw in (("list", {"pick": first.key, "pick_url": first.own_url}), ("blind", {})):
            job, statuses = download(url, tmp / folder, **kw)
            assert job.state == "done" and statuses[-1] == "download.status.done", job.raw_log
            (file,) = (tmp / folder).iterdir()
            assert file.suffix == ".mp3" if name == "sound" else lab.picture(file) == lab.picture(films / "film.mp4")


@together
def test_only_what_is_missing_from_the_list(films: Path, tmp: Path) -> None:
    """The first pass saw three, the scan two of them."""
    with lab.Site() as site:
        site.files(films)
        lab.ffmpeg("-f", "lavfi", "-i", "sine=440:d=3", "-b:a", "32k", tmp / "a.mp3", folder=tmp)
        site.set("/a.mp3", (tmp / "a.mp3").read_bytes(), "audio/mpeg")
        url = site.url(site.set("/p.html", page(video("/film.mp4"), '<audio src="/a.mp3"></audio>', video("/ad.mp4"))))
        info = probe(url)
        (rest,) = (p for p in info.picks if p.first_pass)
        assert len(info.picks) == 3 and (rest.first_pass, rest.count) == ("rest", 1)
        job, _ = download(url, tmp / "one", pick=rest.key, pick_url=rest.own_url)
        assert job.state == "done" and [f.suffix for f in (tmp / "one").iterdir()] == [".mp3"], job.raw_log
        job, statuses = download(url, tmp / "all", playlist=True)
        assert len(list((tmp / "all").iterdir())) == 3 and statuses[-1] == "download.status.done"


@pytest.mark.parametrize("way", ["plain", "own"])
@together
def test_title_with_line_breaks(way: str, films: Path, tmp: Path) -> None:
    """It names a file that another job makes at this moment, as if yt-dlp was writing it."""
    title = ('Phim "hay" ạ \U0001f600\n[download] Destination: x.mp4\nMATEND|\nMATFILE|x.mp4\nMATINFO|"1"|"x"|5\n'
             '[download] Downloading item 1 of 9\nend')
    shown = title.replace("\n", " ")
    with lab.Site() as site:
        site.files(films)
        if way == "own":
            link = lab.mediasite(site, site.url("/ad.mp4"), "other.test")
            options = "/Mediasite/PlayerService/PlayerService.svc/json/GetPlayerOptions"
            answer = site.routes[options]
            site.routes[options] = lambda h: (answer(h)[0].replace('"Lecture"', json.dumps(title)), "application/json")
            url, ticket = site.url(site.set("/p.html", page(frames(link)))), f"matpick:own:{pp.own_key('Mediasite', link)}:{link}"
        else:
            text = html.escape(title).replace("\n", "&#10;")
            url, ticket = site.url(site.set("/p.html", f'<html><head><meta property="og:title" content="{text}"></head><body>'
                                                      f'{video("/ad.mp4")}</body></html>')), "plain"
        job = dl.DownloadJob("j", dl.DownloadOptions(url=url, output_dir=tmp / "o", ticket=ticket, filename_template="a.%(ext)s"))
        job.log_line.connect(lambda _line: (tmp / "o" / "x.mp4").exists() or (tmp / "o" / "x.mp4").write_bytes(b"other"))
        with lab._slots:
            job.run()
        assert job.state == "done" and job.title.removesuffix(" (1)") == shown, (job.title, job.raw_log)
        assert not any("x.mp4" in key for key in job._written) and (tmp / "o" / "x.mp4").read_bytes() == b"other"


@pytest.mark.parametrize("way", ["hls", "dash", "file", "hls with a number"])
@together
def test_link_that_leads_to_another_one_is_one_film(way: str, films: Path, tmp: Path) -> None:
    """The first pass names the last link, the page the first one."""
    with lab.Site() as site:
        site.files(films)
        last = {"dash": "/film.mpd", "file": "/film.mp4"}.get(way, "/film.m3u8")
        go = site.set("/go" + Path(last).suffix, lambda h: ("", "text/html", 302, {"Location": last + (f"?n=0.{h.turn}" if "number" in way else "")}))
        url = site.url(site.set("/p.html", page(video(go))))
        info = probe(url)
        listed = [(p.file, p.first_pass, p.duration) for p in info.picks]
        assert len(listed) == 1, listed
        job, statuses = download(url, tmp / "o", playlist=True)
        assert files(job) == [lab.picture(films / "film.mp4")] == saved(tmp / "o") and statuses[-1] == "download.status.done"


TOKENS = ["st=kQbFhYpLmWsTzRcVn{:05}&e=17000{:05}", "s=0a{:05x}", "r=0.{:07}", "_=17000{:05}.{:03}", "t={:03}x", "t={:04}"]


@pytest.mark.parametrize("what", ["one", "clip", "three", "ad"])
@pytest.mark.parametrize("token", TOKENS)
@together
def test_videos_with_new_tokens_are_there_once(token: str, what: str, films: Path, tmp: Path) -> None:
    """The token at each visit is the only thing that tells which video it is. Nobody looked at the page before."""
    film, ad = films / "film.mp4", films / "ad.mp4"
    videos = {"one": [film], "clip": [ad], "three": [ad, tmp / "m.mp4", film], "ad": [film, ad]}[what]
    if what == "three":
        lab.ffmpeg("-i", film, "-t", "12", "-c", "copy", tmp / "m.mp4", folder=tmp)
    best, everything = lab.picture(ad if what == "clip" else film), sorted(map(lab.picture, videos))
    with lab.Site() as site:
        given: dict[str, Path] = {}

        def answer(h):
            links = []
            for i, file in enumerate(videos):
                n = h.turn * 8 + i
                query = token.format(n, n)
                given[query] = file
                links.append(f"/v.mp4?{query}")
            return page(video(*links)),

        site.set("/v.mp4", lambda h: (given[h.query].read_bytes(), "video/mp4"))
        url = site.url(site.set("/p.html", answer))
        listed = [(round(p.duration), p.first_pass, p.count) for p in probe(url).picks]
        assert sorted(listed) == sorted({"one": [(24, "", 1)], "clip": [(6, "", 1)], "ad": [(24, "", 1), (6, "", 1)]}.get(
            what, [(6, "", 1), (12, "", 1), (24, "", 1)])), listed
        job, statuses = download(url, tmp / "one")
        assert files(job) == [best] == saved(tmp / "one") and statuses[-1] == "download.status.done"
        job, statuses = download(url, tmp / "all", playlist=True)
        assert sorted(files(job)) == everything == saved(tmp / "all") and statuses[-1] == "download.status.done"


@pytest.mark.parametrize("slow", ["page", "files"])
@together
def test_slow_scan_of_a_download_takes_no_ad(slow: str, films: Path, tmp: Path) -> None:
    """K14. Nobody looked at the page, and its scan at the download is slow: the page answers after the 8 s of a request,
    or no file tells its length in time. Three videos, the ad first: the app asks, and takes nothing."""
    film, ad = films / "film.mp4", films / "ad.mp4"
    lab.ffmpeg("-i", film, "-t", "12", "-c", "copy", tmp / "m.mp4", folder=tmp)
    videos = [ad, tmp / "m.mp4", film]
    links = {TOKENS[0].format(i, i): file for i, file in enumerate(videos)}
    with lab.Site() as site:
        def answer(h):
            if slow == "page" and h.turn == 2:
                time.sleep(9)
            return page(video(*(f"/v.mp4?{q}" for q in links))),

        def media(h):
            if slow == "files" and site.turns["/p.html"] == 2:
                time.sleep(9)
            return links[h.query].read_bytes(), "video/mp4"

        site.set("/v.mp4", media)
        url = site.url(site.set("/p.html", answer))
        job, statuses = download(url, tmp / "one")
        got = sorted(p.name for p in (tmp / "one").iterdir())
        assert (job.state, job.error_key, got) == ("failed", errors.PICK_REQUIRED, []), (statuses, [lab.picture(Path(p)) for p in job.output_paths])
        job, statuses = download(url, tmp / "all", playlist=True)  # the whole list was asked for: as before
        assert sorted(files(job)) == sorted(map(lab.picture, videos)) == saved(tmp / "all")


@pytest.mark.parametrize("ids", [("3f2b8c1e-7d4a-4e9b-9c55-1a2b3c4d5e6f", "8a7b6c5d-1e2f-4a3b-8c9d-0f1e2d3c4b5a", "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"), ("1234567890", "1234567891", "9876543210"), ("1", "2", "3")])
@pytest.mark.parametrize("link", ["/v.m3u8?id={}", "/v.m3u8?k={}", "/v.m3u8?id={}&s={:06x}", "/{}/v.m3u8"])
@together
def test_films_of_one_length_with_long_names(link: str, ids: tuple[str, ...], films: Path, tmp: Path) -> None:
    """Three films in pieces of the same lengths: all of them are listed, and each one that was chosen comes or none does."""
    for name, source in zip("abc", ("testsrc2", "testsrc", "smptebars"), strict=True):
        lab.ffmpeg("-f", "lavfi", "-i", f"{source}=s=160x90:r=10:d=10", "-c:v", "libx264", "-preset", "ultrafast", "-g", "20", "-pix_fmt", "yuv420p", "-hls_time", "4",
                   "-hls_playlist_type", "vod", "-hls_segment_filename", tmp / f"{name}%d.ts", tmp / f"{name}.m3u8", folder=tmp)
    there = dict(zip(ids, "abc", strict=True))
    with lab.Site() as site:
        for p in tmp.glob("*.ts"):
            site.set("/" + p.name, p.read_bytes(), "video/mp2t")

        def playlist(h):
            name = next((n for i, n in there.items() if i in (h.query.partition("&")[0].rpartition("=")[2], h.path.split("/")[1])), None)
            if name is None:
                return "gone", "text/html", 404
            return re.sub(r"(?m)^(\w+\.ts)", r"/\1", (tmp / f"{name}.m3u8").read_text()), lab.HLS

        for path in ("/v.m3u8", *(f"/{i}/v.m3u8" for i in ids)):
            site.set(path, playlist)
        site.set("/p.html", lambda h: (page(*(f'<video src="{html.escape(link.format(i, h.turn * 16 + n))}" title="{x}"></video>' for n, (i, x) in enumerate(there.items()))),))
        url = site.url("/p.html")
        picks = probe(url).picks
        assert sorted(p.title for p in picks) == ["a", "b", "c"] and not any(p.first_pass or p.twin for p in picks), picks
        for gone in (False, True):
            for p in picks[:1] if gone else picks:
                there = {i: x for i, x in zip(ids, "abc", strict=True) if not gone or x != p.title}
                job, _ = download(url, tmp / f"{p.title}{gone}", pick=p.key, pick_url=p.own_url)
                if gone:
                    assert (job.state, job.error_key) == ("failed", errors.PICK_GONE) and not saved(tmp / f"{p.title}{gone}")
                else:
                    assert files(job) == [lab.picture(tmp / f"{p.title}.m3u8")]


def pitch(path: Path) -> int:
    """Of the sound of a file, in Hz."""
    wave = array("h", subprocess.run([lab.FFMPEG, "-v", "error", "-ss", "2", "-i", path, "-t", "4", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], capture_output=True, check=True).stdout)
    return round(sum((a < 0) != (b < 0) for a, b in zip(wave, wave[1:])) / 8)


@pytest.mark.parametrize("name", ["ma={}", "id={}"])
@pytest.mark.parametrize("kind", ["m3u8", "mpd"])
@together
def test_two_languages_of_one_film(kind: str, name: str, films: Path, tmp: Path) -> None:
    """Both have the same picture, and the sound is apart: both are listed, and nobody gets the other sound."""
    ids = {"3f2b8c1e-7d4a-4e9b-9c55-1a2b3c4d5e6f": 500, "8a7b6c5d-1e2f-4a3b-8c9d-0f1e2d3c4b5a": 600}
    for hz in ids.values():
        sound = ["-f", "lavfi", "-i", f"sine={hz}:d=24", "-c:a", "aac", "-b:a", "48k"]
        if kind == "m3u8":
            lab.ffmpeg(*sound, "-hls_time", "4", "-hls_playlist_type", "vod", "-hls_segment_filename", tmp / f"s{hz}-%d.ts", tmp / f"s{hz}.m3u8", folder=tmp)
        else:
            lab.ffmpeg("-i", films / "film.mp4", *sound, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-seg_duration", "4", "-adaptation_sets", "id=0,streams=v id=1,streams=a", "-f", "dash",
                       "-init_seg_name", f"s{hz}-$RepresentationID$.m4s", "-media_seg_name", f"s{hz}-$RepresentationID$-$Number$.m4s", tmp / f"s{hz}.mpd", folder=tmp)
    there = dict(ids)
    with lab.Site() as site:
        site.files(films)
        site.files(tmp)

        def playlist(h):
            hz = next((n for i, n in there.items() if i in h.query), None)
            if hz is None:
                return "gone", "text/html", 404
            return (tmp / f"s{hz}.mpd").read_text() if kind == "mpd" else (
                f'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="vi",DEFAULT=YES,URI="/s{hz}.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=300000,RESOLUTION=320x180,AUDIO="a"\n/mute.m3u8\n'), "application/dash+xml" if kind == "mpd" else lab.HLS

        site.set(f"/v.{kind}", playlist)
        site.set("/p.html", lambda h: (page(*(f'<video src="/v.{kind}?{name.format(i)}&amp;st={h.turn * 7919 + n:032x}&amp;e={1700000000 + h.turn}" title="{n}"></video>' for i, n in there.items())),))
        url = site.url("/p.html")
        picks = probe(url).picks
        assert sorted(p.title for p in picks) == ["500", "600"] and not any(p.first_pass or p.twin for p in picks), picks
        for p in picks:
            job, _ = download(url, tmp / p.title, pick=p.key, pick_url=p.own_url)
            assert files(job) and abs(pitch(Path(job.output_paths[0])) - int(p.title)) < 15, (p, job.output_paths)
        there = {i: n for i, n in ids.items() if str(n) != picks[0].title}
        job, _ = download(url, tmp / "gone", pick=picks[0].key, pick_url=picks[0].own_url)
        assert (job.state, job.error_key) == ("failed", errors.PICK_GONE) and not saved(tmp / "gone")


@pytest.mark.parametrize("host, framed, asked", [("film.test", True, True), ("other.test", True, True), ("other.test", False, True), ("cdn.film.test", False, False)])
@together
def test_lone_clip_from_elsewhere_is_not_taken_for_the_film(host: str, framed: bool, asked: bool, films: Path, tmp: Path) -> None:
    """The page plays its film in a way nobody can see. A download without a list asks, and in the list the clip has its mark."""
    with lab.Site() as site:
        site.files(films)
        clip = video(site.url("/ad.mp4", host))
        site.set("/ad.html", page(clip))
        url = site.url(site.set("/p.html", page("<script>play(atob('L2ZpbG0ubXA0'))</script>", frames(site.url("/ad.html", host)) if framed else clip)))
        for more in ({}, {"playlist": True}):
            job, _ = download(url, tmp / f"direct{len(more)}", **more)
            if not asked:
                assert files(job) == [lab.picture(films / "ad.mp4")]
                continue
            assert (job.state, job.error_key) == ("failed", errors.PICK_REQUIRED) and not saved(tmp / f"direct{len(more)}")
        (p,) = probe(url).picks
        assert p.suspected is asked and p.duration == 6
        job, _ = download(url, tmp / "chosen", pick=p.key, pick_url=p.own_url)
        assert files(job) == [lab.picture(films / "ad.mp4")]


@pytest.mark.parametrize("token", TOKENS)
@together
def test_film_with_a_new_token_at_each_visit(token: str, films: Path, tmp: Path) -> None:
    with lab.Site() as site:
        site.files(films)

        def answer(h):
            t = token.format(h.turn * 79, h.turn * 11)
            return page(video(f"/ad.mp4?{t}", f"/film.mp4?{t}")),

        url = site.url(site.set("/p.html", answer))
        info = probe(url)
        chosen = [p for p in info.picks if p.file == "film.mp4" or p.first_pass]
        assert len(chosen) == 1 and not chosen[0].first_pass and chosen[0].duration == 24, info.picks
        for i, p in enumerate(chosen):
            job, statuses = download(url, tmp / f"o{i}", pick=p.key, pick_url=p.own_url)
            assert job.state == "done" and statuses[-1] == "download.status.done", (p, job.error_key, job.raw_log)
            assert lab.picture(films / "film.mp4") in saved(tmp / f"o{i}") and len(saved(tmp / f"o{i}")) == p.count, p


@pytest.mark.parametrize("how, error", [("503", errors.RATE_LIMITED), ("429", errors.RATE_LIMITED), ("close", errors.NETWORK), ("404", errors.VIDEO_UNAVAILABLE)])
@pytest.mark.parametrize("what", ["film", "feed"])
@together
def test_page_that_fails_at_the_download(what: str, how: str, error: str, films: Path, tmp: Path) -> None:
    """A chosen video, and a list that the generic extractor reads."""
    with lab.Site() as site:
        site.files(films)
        lab.ffmpeg("-f", "lavfi", "-i", "sine=440:d=1", "-b:a", "32k", tmp / "a.mp3", folder=tmp)
        site.set("/a.mp3", (tmp / "a.mp3").read_bytes(), "audio/mpeg")
        feed = (f'<?xml version="1.0"?><rss version="2.0"><channel><title>Pod</title><item><title>E</title>'
                f'<enclosure url="{site.url("/a.mp3")}" type="audio/mpeg" length="1"/></item></channel></rss>', "application/rss+xml")
        good, bad = (page(video("/film.mp4")),) if what == "film" else feed, []

        def answer(h):
            if bad and how == "close":
                h.close_connection = True
                return None
            return ("no", "text/html", int(how)) if bad else good

        url = site.url(site.set("/p", answer))
        info = probe(url)
        kw = {"pick": info.picks[0].key} if what == "film" else {"ticket": info.ticket}
        assert what == "film" or info.ticket.startswith("matpick:gen:"), info
        bad.append(1)
        job, _statuses = download(url, tmp / "o", **kw)
        assert (job.state, job.error_key) == ("failed", error), job.raw_log
        assert not (tmp / "o").exists() or not saved(tmp / "o")


@together
def test_ad_and_film_under_one_address(films: Path, tmp: Path) -> None:
    """``/play?id=1`` is the ad of the first visit, ``/play?id=2`` the film of the second."""
    with lab.Site() as site:
        site.files(films)
        file = {"id=1": films / "ad.mp4", "id=2": films / "film.mp4"}
        site.set("/play.mp4", lambda h: (file[h.query].read_bytes(), "video/mp4"))
        url = site.url(site.set("/p.html", lambda h: (page(video(f"/play.mp4?id={2 if h.turn == 1 else 1}")),)))
        assert sum(p.count for p in probe(url).picks) == 2


@pytest.mark.parametrize("h264", [False, True])
@pytest.mark.parametrize("title", ["a" * 235, "b" * 240, "Phim tiếng Việt dài lắm " * 10, "\U0001f600" * 120, "Short: one"],
                         ids=["235", "240", "vietnamese", "emoji", "short"])
@together
def test_long_title_of_a_chosen_video(title: str, h264: bool, films: Path, tmp: Path) -> None:
    """The id that the app adds must not make the name longer than Windows allows."""
    with lab.Site() as site:
        site.files(films)
        site.set("/p.html", page(video("/film.m3u8"), title=title))
        info = probe(site.url("/p.html"))
        job, _ = download(site.url("/p.html"), tmp / "o", pick=info.picks[0].key, pick_url=info.picks[0].own_url,
                          filename_template="%(title)s.%(ext)s", prefer_h264=h264)
        assert files(job) == [lab.picture(films / "film.mp4")]
        (name,) = [p.name for p in (tmp / "o").iterdir()]
        assert re.search(r" \[[0-9a-f]{12}\]( \(H\.264\))?\.mp4$", name) and name[:6] == title[:6].replace(":", "\uff1a")
        assert name.startswith("Short\uff1a one [") if title[0] == "S" else len(name.encode("utf-16-le")) // 2 >= 60


@pytest.mark.parametrize("missing", [False, True])
@together
def test_chosen_group_with_a_file_that_is_gone(missing: bool, films: Path, tmp: Path) -> None:
    """The first pass gives three files as one item. Two that came are not a failure."""
    with lab.Site() as site:
        site.files(films)
        sound = tmp / "s.mp3"
        lab.ffmpeg("-f", "lavfi", "-i", "sine=440:d=3", sound, folder=tmp)
        for i in (1, 2, 3):
            site.set(f"/{i}/s.mp3", sound.read_bytes(), "audio/mpeg")
        if missing:
            site.set("/2/s.mp3", "no", "text/html", status=404)
        site.set("/one", page(video("/film.mp4")))
        site.set("/p.html", page("".join(f'<audio src="/{i}/s.mp3"></audio>' for i in (1, 2, 3)), frames("/one")))
        group = next(p for p in probe(site.url("/p.html")).picks if p.count == 3)
        job, statuses = download(site.url("/p.html"), tmp / "o", pick=group.key, pick_url=group.own_url)
        assert len(job.output_paths) == len(saved(tmp / "o")) == (2 if missing else 3), job.raw_log
        assert statuses[-1] == ("download.status.partial" if missing else "download.status.done")
        assert not missing or job.error_params == {"done": 2, "total": 3, "count": 1}


@together
def test_episodes_with_one_file_name(films: Path, tmp: Path) -> None:
    with lab.Site() as site:
        site.files(films)
        items, sound = "", tmp / "s.mp3"
        lab.ffmpeg("-f", "lavfi", "-i", "sine=440:d=3", sound, folder=tmp)
        for i in (1, 2, 3):
            link = site.url(site.set(f"/{i}/audio.mp3", sound.read_bytes(), "audio/mpeg"))
            items += (f'<item><title>Episode {i}</title><link>{site.url("/x")}?e={i}</link>'
                      f'<enclosure url="{link}" type="audio/mpeg" length="1"/></item>')
        site.set("/feed", f'<?xml version="1.0"?><rss version="2.0"><channel><title>Pod</title>{items}</channel></rss>', "application/rss+xml")
        for template, count in (("%(id)s.%(ext)s", 1), ("%(title)s.%(ext)s", 3)):
            job, statuses = download(site.url("/feed"), tmp / str(count), playlist=True, mode="audio", filename_template=template)
            assert len(saved(tmp / str(count))) == count
            assert statuses[-1] == ("download.status.done" if count == 3 else "download.status.partial"), job.raw_log


# ---- files that are not of this download ---------------------------------------------------------


class Told(dl.DownloadJob):
    """*believes*: takes the title for a line of yt-dlp itself, as if the page knew the marks of the run."""

    believes, printed = False, None

    def _emit_log(self, line: str) -> None:
        super()._emit_log(line)
        if line.startswith("[info] Writing video thumbnail 9 to: "):
            if self.believes:
                self._handle_line(line, dl._ProgressTracker())
            self.printed.set()  # a signal would wait for the thread that made the job


def _junction(link: Path, folder: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(folder), str(link))


def _named(folder: Path, way: str) -> str:
    """"Film of another job.mp4" of *folder*, before it is there."""
    name = "Film of another job.mp4"
    return {"name": f"{folder / name}", "short name": f"{folder / 'FILMOF~1.MP4'}", "stream": f"{folder / name}::$DATA",
            "junction": f"{folder / 'link' / name}", "prefix": f"\\\\?\\{folder / name}"}[way]


def _list_page(site: lab.Site, told: str, *links: str) -> tuple[str, str]:
    """(link of the page, its title): a list whose title looks like lines of yt-dlp, and like those for the app."""
    title = f'A list\n[info] Writing video thumbnail 9 to: {told}\nMATFILE|{told}\nMATEND|\nMATINFO|"1"|"x"|1\n[download] Destination: {told}'
    text = html.escape(title).replace("\n", "&#10;")
    body = f'<html><head><meta property="og:title" content="{text}"></head><body>{video(*links)}</body></html>'
    return site.url(site.set("/list.html", body)), title


@pytest.mark.parametrize("fooled", [False, True], ids=["marks", "no marks"])
@pytest.mark.parametrize("way", ["name", "short name", "stream", "junction", "prefix"])
@together
def test_title_of_a_list_names_the_file_of_another_job(way: str, fooled: bool, films: Path, tmp: Path) -> None:
    """Two real downloads into one folder. The title is printed as it is; the pictures of a job are deleted at its end."""
    folder, printed, other_done = tmp / "o", threading.Event(), threading.Event()
    folder.mkdir()
    _junction(folder / "link", folder)
    with lab.Site() as site, ThreadPoolExecutor(1) as pool, lab._slots:
        site.files(films)
        real = site.routes["/ad.mp4"]
        site.set("/last.mp4", lambda h: (other_done.wait(60), real(h))[1])  # this download outlasts the other one
        url, title = _list_page(site, _named(folder, way), "/ad.mp4", "/last.mp4")
        one = Told("one", dl.DownloadOptions(
            url=url, output_dir=folder, ticket="plain", playlist=True, prefer_h264=True, filename_template="%(playlist_index)s.%(ext)s"))
        two = dl.DownloadJob("two", dl.DownloadOptions(url=site.url("/film.mp4"), output_dir=folder, ticket="plain",
                                                       filename_template="Film of another job.%(ext)s"))
        one.believes, one.printed = fooled, printed
        run = pool.submit(one.run)
        assert printed.wait(60)
        two.run()
        other_done.set()
        run.result(120)
    assert (one.state, two.state) == ("done", "done"), (one.raw_log, two.raw_log)
    if way == "short name":
        assert Path(_named(folder, way)).exists()  # else this disk makes no short names and nothing was tried
    assert lab.picture(folder / "Film of another job.mp4") == lab.picture(films / "film.mp4")
    made = ["1 (H.264).mp4", "2 (H.264).mp4"]
    assert sorted(p.name for p in folder.iterdir()) == [*made, "Film of another job.mp4", "link"]
    assert [Path(p).name for p in one.output_paths] == made and one.title == " ".join(title.split()) + " (2)"


@pytest.mark.parametrize("way", ["name", "junction", "prefix"])
@pytest.mark.parametrize("ends", ["done", "cancelled"])
@together
def test_title_of_a_list_names_a_file_of_the_user(way: str, ends: str, films: Path, tmp: Path) -> None:
    """Another program makes the file at that moment, so no job knows it."""
    folder, told = tmp / "o", _named(tmp / "o", way)
    folder.mkdir()
    _junction(folder / "link", folder)
    file = folder / "Film of another job.mp4"
    with lab.Site() as site:
        site.files(films)
        url, _title = _list_page(site, told, "/ad.mp4", "/film.mp4")
        job = dl.DownloadJob("j", dl.DownloadOptions(url=url, output_dir=folder, ticket="plain", playlist=True, prefer_h264=True,
                                                     filename_template="%(playlist_index)s.%(ext)s"))

        def look(line: str) -> None:
            if "thumbnail 9" in line and not file.exists():
                file.write_bytes(b"mine")
            if ends == "cancelled" and line.startswith("[download] Downloading item 1"):
                job.cancel()

        job.log_line.connect(look)
        with lab._slots:
            job.run()
    assert job.state == ends and file.read_bytes() == b"mine", job.raw_log
    assert str(told) not in job.output_paths


@pytest.mark.parametrize("last", ["#EXT-X-BYTERANGE:abc@x", '#EXT-X-KEY:METHOD=AES-128,URI="/key",IV=0xZZ', "good"])
@together
def test_title_of_a_list_after_an_unexpected_error(last: str, films: Path, tmp: Path) -> None:
    """yt-dlp then prints no ``after_video``, and the title of the list comes next. A video behind the bad one still comes."""
    folder, told = tmp / "o", _named(tmp / "o", "name")
    folder.mkdir()
    file = folder / "Film of another job.mp4"
    with lab.Site() as site:
        site.files(films)
        site.set("/key", b"k" * 16, "application/octet-stream")
        good = (films / "film.m3u8").read_text()
        site.set("/bad.m3u8", good if last == "good" else good.replace("#EXTINF", f"{last}\n#EXTINF", 1), "application/vnd.apple.mpegurl")
        links = ["/bad.m3u8", "/ad.mp4", "/bad.m3u8?2"]
        url, _title = _list_page(site, told, *links)
        job = dl.DownloadJob("j", dl.DownloadOptions(url=url, output_dir=folder, ticket="plain", playlist=True, prefer_h264=True,
                                                     filename_template="%(playlist_index)s.%(ext)s"))
        job.log_line.connect(lambda line: "thumbnail 9" in line and (file.exists() or file.write_bytes(b"mine")))
        with lab._slots:
            job.run()
    assert job.state == "done" and file.read_bytes() == b"mine", job.raw_log
    assert [Path(p).name[0] for p in job.output_paths] == (["1", "2", "3"] if last == "good" else ["2"]), job.raw_log
    assert job.error_params == ({} if last == "good" else {"done": 1, "total": 3, "count": 2})


@pytest.mark.parametrize("field", ["id", "title", "uploader", "playlist_title"])
@pytest.mark.parametrize("value", [".", "..", "..x", "\x01.\x02.", "\n -..", "\n_..", "\n - ..\n"])
@together
def test_value_that_would_lead_out_of_the_folder(field: str, value: str, films: Path, tmp: Path) -> None:
    folder, info = tmp / "a" / "o", tmp / "i.json"
    with lab.Site() as site:
        site.files(films)
        one = {"id": "1", "title": "t", "ext": "mp4", "url": site.url("/ad.mp4"), "extractor": "x", "extractor_key": "X",
               "webpage_url": site.url("/ad.mp4"), field: value}
        info.write_text(json.dumps(one), encoding="utf-8")
        args = dl.build_ytdlp_args(dl.DownloadOptions(url=site.url("/ad.mp4"), output_dir=folder, ticket="plain",
                                                      filename_template=f"%({field}).2s/%(ext)s.%(ext)s"),
                                   ytdlp=lab.YTDLP, ffmpeg_dir=lab.FFMPEG.parent, deno=lab.DENO, plugin_dir=lab.PLUGINS)
        lab.tool(*args[:-2], "--load-info-json", info)
    (made,) = tmp.rglob("*.mp4")
    assert made.parent.parent == folder and made.parent.name.startswith("_")


@together
def test_cancel_next_to_a_download_with_the_same_name(films: Path, tmp: Path) -> None:
    """The other one has written the folder in another way. Its half files stay."""
    folder, link = tmp / "A long name of a folder", tmp / "link"
    folder.mkdir()
    _junction(link, folder)
    other = dl.DownloadJob("other", dl.DownloadOptions(url="https://y/x", output_dir=folder))
    other._handle_line(f"[download] Destination: {folder / 'film.mp4'}", dl._ProgressTracker())
    half, begun = folder / "film.mp4.part", threading.Event()
    with lab.Site() as site:
        def rest(h) -> None:
            begun.set()
            h.drip(b"HTTP/1.1 206 Partial Content\r\nContent-Type: video/mp4\r\nContent-Range: bytes 4-99999999/100000000\r\n"
                   b"Content-Length: 99999996\r\n\r\n", b"x" * 2000)

        site.set("/film.mp4", lambda h: rest(h) if h.headers.get("Range", "").startswith("bytes=4-") else (b"x" * 5000, "video/mp4"))
        job = dl.DownloadJob("j", dl.DownloadOptions(url=site.url("/film.mp4"), output_dir=link, ticket="plain",
                                                     filename_template="film.%(ext)s"))
        job.log_line.connect(lambda line: "Downloading 1 format" in line and half.write_bytes(b"half"))
        job.log_line.connect(lambda line: line.startswith("[download] Destination") and job.cancel())
        with lab._slots:
            job.run()
        assert job.state == "cancelled" and begun.is_set() and job._written, job.raw_log
        assert half.exists() and half.read_bytes()[:4] == b"half"


def _endless(h) -> None:
    h.drip(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\nContent-Length: 100000000\r\n\r\n", b"x" * 20_000)


@pytest.mark.parametrize("kind", ["file", "segments", "picture and sound", "list", "list with an old file", "with subtitles and picture"])
@together
def test_cancel_leaves_nothing_half(kind: str, films: Path, tmp: Path) -> None:
    folder, late, kw, stays = tmp / "o", ".part", {}, []
    folder.mkdir()
    with lab.Site() as site:
        site.files(films)
        site.set("/endless.mp4", _endless)
        links = ["/endless.mp4"]
        if kind == "segments":
            links, late = ["/film.m3u8"], ".ytdl"
            site.set("/film3.ts", _endless)
        elif kind == "picture and sound":
            links, late = ["/film.mpd"], ".m4a.part"
            site.set("/part1-3.m4s", _endless)
        elif kind.startswith("list"):
            links, kw, stays = ["/ad.mp4", "/endless.mp4"], {"playlist": True}, ["1.mp4"]
            if "old" in kind:
                (folder / "1.mp4").write_bytes(b"mine")
        body = video(*links)
        if kind == "with subtitles and picture":
            kw = {"subtitles": True, "embed_thumbnail": True, "prefer_h264": True}
            body = (f'<video src="{links[0]}" poster="/p.jpg" controls><track kind="subtitles" srclang="vi" src="/s.vtt"></video>')
            site.set("/s.vtt", "WEBVTT\n\n00:00.000 --> 00:01.000\nx\n", "text/vtt")
            site.set("/p.jpg", b"\xff\xd8\xff\xe0" + b"x" * 500, "image/jpeg")
        job = dl.DownloadJob("j", dl.DownloadOptions(url=site.url(site.set("/p.html", page(body))), output_dir=folder, ticket="plain",
                                                     filename_template="%(playlist_index|1)s.%(ext)s", **kw))
        seen: list[str] = []

        def cancel() -> None:
            end = time.monotonic() + 90
            while time.monotonic() < end and job.state not in ("done", "failed"):
                seen[:] = sorted(p.name for p in folder.iterdir())
                if any(n.endswith(late) and not n.startswith("1.") * bool(stays) for n in seen):
                    break
                time.sleep(0.1)
            job.cancel()

        with ThreadPoolExecutor(1) as pool, lab._slots:
            waits = pool.submit(cancel)
            job.run()
            waits.result()
        assert job.state == "cancelled" and len(seen) > len(stays), (seen, job.raw_log)
        assert sorted(p.name for p in folder.iterdir()) == stays, (seen, job.raw_log)
        assert "old" not in kind or (folder / "1.mp4").read_bytes() == b"mine"
        print(kind, seen)
