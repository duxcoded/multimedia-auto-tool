"""Threads yt-dlp plugin (resources/ytdlp_plugins/.../mat_threads.py), tested without yt-dlp.

The app does not depend on the yt_dlp package (it runs the external yt-dlp.exe), so the plugin is
loaded here by file path against a tiny stand-in for the two yt-dlp names it imports.
The page fixture is synthetic: same JSON layout as a real Threads post page, fake data.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import types
from pathlib import Path

import pytest

from mat.core import downloader as dl
from mat.core import errors

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = ROOT / "src" / "mat" / "resources" / "ytdlp_plugins"
PLUGIN = PLUGIN_ROOT / "mat" / "yt_dlp_plugins" / "extractor" / "mat_threads.py"
PAGE = Path(__file__).parent / "fixtures" / "threads_post.html"
CODE = "TESTvid0001"


class _StubExtractorError(Exception):
    def __init__(self, msg, tb=None, expected=False, cause=None, video_id=None, ie=None):
        super().__init__(msg)
        self.msg = msg
        self.expected = expected
        self.video_id = video_id


class _StubInfoExtractor:
    _VALID_URL = None

    def __init__(self, downloader=None):
        self.warnings: list[str] = []

    @classmethod
    def _match_valid_url(cls, url):
        return re.match(cls._VALID_URL, url)

    @classmethod
    def suitable(cls, url):
        return cls._match_valid_url(url) is not None

    def report_warning(self, msg, video_id=None, *args, **kwargs):
        self.warnings.append(msg)

    def raise_login_required(self, msg="This video is only available for registered users",
                             metadata_available=False, method=None):
        # what yt-dlp appends for method="cookies"
        raise _StubExtractorError(
            msg + ". Use --cookies-from-browser or --cookies for the authentication.", expected=True)


def _stub_modules(extractors_attrs: dict | None = None) -> dict[str, types.ModuleType]:
    yt = types.ModuleType("yt_dlp")
    ex = types.ModuleType("yt_dlp.extractor")
    common = types.ModuleType("yt_dlp.extractor.common")
    utils = types.ModuleType("yt_dlp.utils")
    common.InfoExtractor = _StubInfoExtractor
    utils.ExtractorError = _StubExtractorError
    mods = {"yt_dlp": yt, "yt_dlp.extractor": ex, "yt_dlp.extractor.common": common, "yt_dlp.utils": utils}
    if extractors_attrs is not None:
        reg = types.ModuleType("yt_dlp.extractor.extractors")
        for k, v in extractors_attrs.items():
            setattr(reg, k, v)
        ex.extractors = reg
        mods["yt_dlp.extractor.extractors"] = reg
    return mods


@pytest.fixture(scope="module")
def th():
    with pytest.MonkeyPatch.context() as mp:
        for name, mod in _stub_modules().items():
            mp.setitem(sys.modules, name, mod)
        mp.setattr(sys, "dont_write_bytecode", True)  # no __pycache__ inside src/mat/resources
        spec = importlib.util.spec_from_file_location("mat_threads_under_test", PLUGIN)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def page() -> str:
    return PAGE.read_text("utf-8")


def _post(th, page: str) -> dict:
    post = th.find_post(th.json_blobs(page), CODE)
    assert post is not None
    return post


def _fake_mpd(calls: list):
    def parse(manifest, video_id):
        calls.append((manifest, video_id))
        return [{"format_id": "dash-11v", "url": "https://cdn.example.invalid/v/1080.mp4", "ext": "mp4",
                 "width": 1080, "height": 1920, "vcodec": "vp09.00.40.08", "acodec": "none"}]
    return parse


# ---- layout / packaging ---------------------------------------------------------------------


def test_plugin_layout_is_what_ytdlp_plugin_dirs_expects() -> None:
    # yt-dlp --plugin-dirs DIR loads DIR/<package>/yt_dlp_plugins/extractor/*.py (namespace packages)
    assert PLUGIN.is_file()
    assert dl.ytdlp_plugin_dir() == PLUGIN_ROOT
    for ns in (PLUGIN_ROOT / "mat" / "yt_dlp_plugins", PLUGIN.parent):
        assert not (ns / "__init__.py").exists(), f"{ns} must stay a namespace package"


def test_plugin_is_standalone() -> None:
    src = PLUGIN.read_text("utf-8")
    assert not re.search(r"^\s*(from|import)\s+mat\b", src, re.M), "plugin runs inside yt-dlp.exe, not the app"


# ---- URL pattern -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://www.threads.com/@lacasaigon.vn/post/DguR8MeEh5p",
        "https://www.threads.com/@lacasaigon.vn/post/DguR8MeEh5p/media?xmt=AQF0abc",
        "https://threads.com/@user_1/post/Ab-_9/",
        "https://www.threads.net/@user/post/DguR8MeEh5p",
        "http://threads.net/t/DguR8MeEh5p",
        "https://www.threads.com/t/DguR8MeEh5p?igshid=1",
    ],
)
def test_valid_url_matches(th, url: str) -> None:
    th.MatThreadsIE._official_present = False
    assert th.MatThreadsIE.suitable(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.threads.com/@lacasaigon.vn",
        "https://www.threads.com/@user/post/",
        "https://www.instagram.com/p/DguR8MeEh5p/",
        "https://notthreads.com/@u/post/abc",
        "https://www.threads.org/@u/post/abc",
    ],
)
def test_valid_url_rejects(th, url: str) -> None:
    th.MatThreadsIE._official_present = False
    assert not th.MatThreadsIE.suitable(url)


def test_url_id_and_user(th) -> None:
    m = th.MatThreadsIE._match_valid_url("https://www.threads.com/@a.b/post/XyZ_1-2/media?xmt=1")
    assert m.group("id") == "XyZ_1-2" and m.group("user") == "a.b"
    assert th.canonical_url("XyZ", "a.b") == "https://www.threads.com/@a.b/post/XyZ"
    assert th.canonical_url("XyZ") == "https://www.threads.com/t/XyZ"


def test_steps_aside_for_an_official_threads_extractor(th, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://www.threads.com/@u/post/abc"
    try:
        for name, mod in _stub_modules({"ThreadsIE": object, "YoutubeIE": object}).items():
            monkeypatch.setitem(sys.modules, name, mod)
        th.MatThreadsIE._official_present = None
        assert not th.MatThreadsIE.suitable(url)
        for name, mod in _stub_modules({"YoutubeIE": object, "MatThreadsIE": object}).items():
            monkeypatch.setitem(sys.modules, name, mod)
        th.MatThreadsIE._official_present = None
        assert th.MatThreadsIE.suitable(url)
    finally:
        th.MatThreadsIE._official_present = None


# ---- page parsing ----------------------------------------------------------------------------


def test_json_blobs_skips_broken_and_filters(th, page: str) -> None:
    all_blobs = th.json_blobs(page)
    assert len(all_blobs) == 4  # 5 JSON scripts, one is broken; the text/javascript one is ignored
    assert len(th.json_blobs(page, needle=CODE)) == 3
    assert th.json_blobs("") == [] and th.json_blobs(None) == []


def test_find_post_picks_the_post_not_a_quoted_copy(th, page: str) -> None:
    post = _post(th, page)
    # the related post that quotes ours comes first in the page, but its copy has no DASH manifest
    assert post["pk"] == "9000000000000000001" and post["video_dash_manifest"]
    assert th.find_post(th.json_blobs(page), "nope") is None
    assert th.find_post([], CODE) is None


def test_find_post_uses_nested_copy_when_alone(th) -> None:
    inner = {"code": "C1", "media_type": 2, "video_versions": [{"url": "https://x.invalid/1.mp4"}]}
    outer = {"code": "OTHER", "media_type": 2, "quoted_post": inner}
    assert th.find_post([[outer]], "C1") is inner


# ---- info dict -------------------------------------------------------------------------------


def test_single_video_info(th, page: str) -> None:
    calls: list = []
    post = _post(th, page)
    info = th.build_info(post, CODE, "https://www.threads.com/@example.user/post/" + CODE, _fake_mpd(calls))
    assert "_type" not in info
    assert info["id"] == CODE and info["display_id"] == "9000000000000000001"
    assert info["title"] == "First line of a synthetic test caption #test"
    assert info["description"].startswith("First line") and "Second line" in info["description"]
    assert info["uploader"] == "example.user" == info["channel"]
    assert info["uploader_id"] == "1000001" == info["channel_id"]
    assert info["uploader_url"] == "https://www.threads.com/@example.user"
    assert info["timestamp"] == 1796809270 and info["like_count"] == 42
    assert info["duration"] == pytest.approx(38.5)
    assert info["width"] == 1080 and info["height"] == 1920
    assert info["webpage_url"].endswith("/post/" + CODE)
    assert [t["width"] for t in info["thumbnails"]] == [640, 480]
    # three video_versions with the same URL -> one progressive format, plus the DASH ones
    prog = [f for f in info["formats"] if f["format_id"].startswith("mp4-")]
    assert len(prog) == 1 and prog[0]["format_id"] == "mp4-101"
    assert prog[0]["width"] == 720 and prog[0]["height"] == 1280 and prog[0]["ext"] == "mp4"
    assert "acodec" not in prog[0]  # has_audio True: let yt-dlp treat it as audio+video
    assert any(f["height"] == 1920 for f in info["formats"])
    assert len(calls) == 1 and calls[0][1] == CODE and "<MPD" in calls[0][0]


def test_single_video_without_mpd_parser(th, page: str) -> None:
    info = th.build_info(_post(th, page), CODE, "u")
    assert [f["format_id"] for f in info["formats"]] == ["mp4-101"]


def test_silent_video_marks_no_audio(th) -> None:
    post = {"code": "S", "media_type": 2, "has_audio": False,
            "video_versions": [{"type": 101, "url": "https://x.invalid/a.mp4", "width": 720, "height": 1280}]}
    info = th.build_info(post, "S", "u")
    assert info["formats"][0]["acodec"] == "none"
    assert info["title"] == "Threads post"


@pytest.mark.parametrize(
    ("post", "title"),
    [
        ({"caption": {"text": "x" * 200}, "user": {"username": "u"}}, "x" * 79 + "…"),
        ({"caption": {"text": "\n\n   spaced    out   line  \nnext"}}, "spaced out line"),
        ({"caption": None, "user": {"username": "someone"}}, "Threads post by @someone"),
        ({"caption": {"text": "   "}, "user": {"username": "someone"}}, "Threads post by @someone"),
        ({"caption": None, "text_post_app_info": {"text_fragments": {"fragments": [
            {"plaintext": "From "}, {"plaintext": "fragments"}, {"mention_fragment": {}}]}}}, "From fragments"),
    ],
)
def test_make_title(th, post: dict, title: str) -> None:
    got = th.make_title(post)
    assert got == title and len(got) <= th.TITLE_MAX


def _carousel(*kinds: str) -> dict:
    items = []
    for i, kind in enumerate(kinds, 1):
        item = {"pk": str(i), "media_type": 2 if kind == "v" else 1,
                "image_versions2": {"candidates": [{"url": f"https://x.invalid/{i}.jpg", "width": 1, "height": 1}]}}
        if kind == "v":
            item["video_versions"] = [{"type": 101, "url": f"https://x.invalid/{i}.mp4", "width": 720, "height": 1280}]
        items.append(item)
    return {"code": "CAR", "media_type": 8, "carousel_media": items, "caption": {"text": "Trip"},
            "user": {"username": "u", "pk": "7"}, "taken_at": 100}


def test_carousel_is_a_playlist_of_videos_only(th) -> None:
    info = th.build_info(_carousel("v", "i", "v"), "CAR", "https://www.threads.com/@u/post/CAR")
    assert info["_type"] == "playlist" and info["id"] == "CAR" and info["title"] == "Trip"
    assert info["uploader"] == "u"
    ids = [e["id"] for e in info["entries"]]
    assert ids == ["CAR-1", "CAR-3"]  # position in the carousel, the image (2) is skipped
    assert [e["title"] for e in info["entries"]] == ["Trip (1 of 2)", "Trip (2 of 2)"]
    assert all(e["formats"][0]["url"].endswith(".mp4") for e in info["entries"])
    assert all(e["timestamp"] == 100 and e["webpage_url"].endswith("/CAR") for e in info["entries"])


def test_carousel_with_one_video_gives_that_video(th) -> None:
    info = th.build_info(_carousel("i", "v", "i"), "CAR", "u")
    assert "_type" not in info and info["id"] == "CAR-2" and info["title"] == "Trip"


@pytest.mark.parametrize("post", [
    {"code": "IMG", "media_type": 1, "image_versions2": {"candidates": [{"url": "https://x.invalid/a.jpg"}]}},
    {"code": "TXT", "media_type": 19, "caption": {"text": "just words"}},
    {"code": "CAR", "media_type": 8, "carousel_media": [{"media_type": 1}, {"media_type": 1}]},
    {"code": "BAD", "media_type": 2, "video_versions": []},
])
def test_no_video_is_a_clear_expected_error(th, post: dict) -> None:
    with pytest.raises(_StubExtractorError) as ei:
        th.build_info(post, post["code"], "u")
    assert ei.value.expected and str(ei.value) == th.NO_VIDEO_MESSAGE
    line = f"ERROR: [mat:threads] {post['code']}: {ei.value}"
    assert dl.classify_error(line) == errors.NO_VIDEO


def test_iso_duration(th) -> None:
    assert th.iso_duration("PT38.218594S") == pytest.approx(38.218594)
    assert th.iso_duration("PT1H2M3S") == 3723
    assert th.iso_duration("P1D") == 86400
    assert th.iso_duration("") is None and th.iso_duration("PT") is None and th.iso_duration("junk") is None


# ---- _real_extract with a fake network -------------------------------------------------------


class _Urlh:
    def __init__(self, url: str, status: int = 200) -> None:
        self.url = url
        self.status = status


def _extractor(th, html: str, final_url: str | None = None, status: int = 200, mpd_ok: bool = True):
    ie = th.MatThreadsIE()
    ie.requested: list[str] = []

    def download(url, video_id, *a, **kw):
        ie.requested.append(url)
        return html, _Urlh(final_url or url, status)

    def parse_xml(xml, video_id):
        if not mpd_ok:
            raise ValueError("bad xml")
        return xml

    ie._download_webpage_handle = download
    ie._parse_xml = parse_xml
    ie._parse_mpd_formats = lambda doc, mpd_id=None: [{"format_id": f"{mpd_id}-v", "url": "https://x.invalid/d",
                                                       "height": 1920, "width": 1080}]
    return ie


def test_real_extract_fetches_the_canonical_post_page(th, page: str) -> None:
    ie = _extractor(th, page)
    info = ie._real_extract(f"https://www.threads.net/@example.user/post/{CODE}/media?xmt=AQF0")
    assert ie.requested == [f"https://www.threads.com/@example.user/post/{CODE}"]
    assert info["id"] == CODE and {f["format_id"] for f in info["formats"]} == {"mp4-101", "dash-v"}
    assert info["webpage_url"] == f"https://www.threads.com/@example.user/post/{CODE}"


def test_real_extract_short_link_uses_username_from_page(th, page: str) -> None:
    ie = _extractor(th, page)
    info = ie._real_extract(f"https://www.threads.com/t/{CODE}")
    assert ie.requested == [f"https://www.threads.com/t/{CODE}"]
    assert info["webpage_url"] == f"https://www.threads.com/@example.user/post/{CODE}"


def test_real_extract_bad_dash_keeps_progressive(th, page: str) -> None:
    ie = _extractor(th, page, mpd_ok=False)
    info = ie._real_extract(f"https://www.threads.com/t/{CODE}")
    assert [f["format_id"] for f in info["formats"]] == ["mp4-101"]
    assert ie.warnings and "DASH" in ie.warnings[0]


def test_real_extract_login_wall_maps_to_platform_login_error(th) -> None:
    ie = _extractor(th, "<html>login</html>", final_url="https://www.threads.com/login?next=%2Ft%2FX")
    url = "https://www.threads.com/@u/post/X"
    with pytest.raises(_StubExtractorError) as ei:
        ie._real_extract(url)
    line = f"ERROR: [mat:threads] X: {ei.value}"
    assert errors.classify_ytdlp_failure(line, url) == (errors.LOGIN_REQUIRED_PLATFORM, {"platform": "Threads"})


@pytest.mark.parametrize("html", [
    "<html><body>Sorry, this page isn't available.</body></html>",
    '<script type="application/json">{"media": {"code": "X", "media_type": 2, "video_versions": [{"url":'
    ' "https://x.invalid/a.mp4"}], "text_post_app_info": {"is_post_unavailable": true}}}</script>',
])
def test_real_extract_missing_post_is_unavailable(th, html: str) -> None:
    ie = _extractor(th, html, status=404)
    with pytest.raises(_StubExtractorError) as ei:
        ie._real_extract("https://www.threads.com/@u/post/X")
    assert ei.value.expected and str(ei.value) == th.NOT_FOUND_MESSAGE
    assert dl.classify_error(f"ERROR: [mat:threads] X: {ei.value}") == errors.VIDEO_UNAVAILABLE


def test_carousel_titles_keep_the_counter_within_80_chars(th) -> None:
    post = _carousel("v", "v")
    post["caption"] = {"text": "word " * 40}
    titles = [e["title"] for e in th.build_info(post, "CAR", "u")["entries"]]
    assert [t[-9:] for t in titles] == [" (1 of 2)", " (2 of 2)"]
    assert all(len(t) <= th.TITLE_MAX for t in titles)  # the app names files "%(title).80s [%(id)s]"


# ---- review fixes -----------------------------------------------------------------------------------------


def test_valid_url_ignores_case(th) -> None:
    th.MatThreadsIE._official_present = False
    assert th.MatThreadsIE.suitable("HTTPS://WWW.THREADS.NET/@u/post/X")
    assert th.MatThreadsIE.suitable("https://Threads.Com/T/AbC")


@pytest.mark.parametrize("post", [
    {"code": "W", "media_type": 2, "video_versions": 5},  # truthy non-list
    {"code": "W", "media_type": 2, "video_versions": [{"url": "https://x.invalid/a.mp4", "width": "wide"}],
     "user": "not-a-dict"},
    {"code": "W", "media_type": 8, "carousel_media": [{"video_versions": True}]},
])
def test_unexpected_json_shapes_give_page_changed(th, post: dict) -> None:
    html = '<script type="application/json">' + __import__("json").dumps({"media": post}) + "</script>"
    ie = _extractor(th, html)
    try:
        info = ie._real_extract("https://www.threads.com/@u/post/W")
    except _StubExtractorError as exc:
        assert exc.expected and str(exc) in (th.PAGE_CHANGED_MESSAGE, th.NO_VIDEO_MESSAGE)
        if str(exc) == th.PAGE_CHANGED_MESSAGE:
            assert dl.classify_error(f"ERROR: [mat:threads] W: {exc}") == errors.SITE_CHANGED
    else:  # shapes that are merely odd may still give a usable result, but never a crash
        assert info["id"].startswith("W")


def test_page_changed_for_a_truthy_non_list(th) -> None:
    html = '<script type="application/json">{"media": {"code": "W", "media_type": 2, "video_versions": 5}}</script>'
    with pytest.raises(_StubExtractorError) as ei:
        _extractor(th, html)._real_extract("https://www.threads.com/@u/post/W")
    assert str(ei.value) == th.PAGE_CHANGED_MESSAGE and ei.value.expected


def test_empty_carousel_list_is_a_single_video(th) -> None:
    post = {"code": "E", "media_type": 2, "carousel_media": [],
            "video_versions": [{"type": 101, "url": "https://x.invalid/a.mp4", "width": 720, "height": 1280}]}
    info = th.build_info(post, "E", "u")
    assert "_type" not in info and info["id"] == "E"
    assert th.is_carousel(post) is False and th.is_carousel(_carousel("v", "v")) is True


def test_find_post_prefers_the_top_level_copy_with_video(th) -> None:
    stub = {"code": "P", "media_type": 2, "caption": {"text": "stub without media"}}
    full = {"code": "P", "media_type": 2, "video_versions": [{"url": "https://x.invalid/a.mp4"}]}
    assert th.find_post([[stub], [full]], "P") is full
    assert th.find_post([[stub]], "P") is stub
