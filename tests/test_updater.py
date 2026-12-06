"""Updater tests - no real network: a fake ``requests.Session`` serves canned GitHub JSON."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import requests

from mat.core import engines, paths, updater
from mat.core.updater import UpdateError

API = updater.API


# ---------------------------------------------------------------------------------------
# Fake HTTP
# ---------------------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status: int = 200, json_data: Any = None, content: bytes = b"", headers: dict | None = None) -> None:
        self.status_code = status
        self._json = json_data
        self.content = content if json_data is None else json.dumps(json_data).encode()
        self.headers = {"Content-Length": str(len(self.content))} | (headers or {})

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self) -> Any:
        if self._json is None:
            raise ValueError("not json")
        return self._json

    def iter_content(self, size: int):
        for i in range(0, len(self.content), max(1, size // 64)):  # many small chunks
            yield self.content[i : i + max(1, size // 64)]

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeSession:
    def __init__(self, routes: dict[str, FakeResponse | Exception]) -> None:
        self.routes = routes
        self.calls: list[str] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **_: Any) -> FakeResponse:
        self.calls.append(url)
        if url not in self.routes:
            return FakeResponse(404, {"message": "Not Found"})
        r = self.routes[url]
        if isinstance(r, Exception):
            raise r
        return r


def _asset(name: str, data: bytes = b"", *, digest: bool = False, url: str | None = None) -> dict:
    a = {
        "name": name,
        "size": len(data),
        "browser_download_url": url or f"https://example.invalid/dl/{name}",
    }
    if digest:
        a["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
    return a


def _app_release(tag: str, assets: list[dict], **extra: Any) -> dict:
    return {"tag_name": tag, "name": tag, "body": "## Changes\n- stuff", "published_at": "2026-12-20T00:00:00Z",
            "html_url": f"https://github.com/{updater.GITHUB_REPO}/releases/tag/{tag}", "assets": assets, **extra}


LATEST_APP = f"{API}/{updater.GITHUB_REPO}/releases/latest"


# ---------------------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("1.0.0", "1.0.0", 0),
        ("1.0.1", "1.0.0", 1),
        ("1.0.0", "1.0.1", -1),
        ("v1.2.0", "1.10.0", -1),
        ("1.10.0", "1.9.9", 1),
        ("2.0.0", "2.0.0-rc.1", 1),  # release > pre-release
        ("1.0.0-beta", "1.0.0-alpha", 1),
        ("2026.12.06", "2026.12.6", 0),
        ("2026.12.06", "2026.11.30", 1),
        ("2026.12.06.123456", "2026.12.06", 1),  # yt-dlp nightly
        ("v2.9.8", "2.10.0", -1),
        ("N-1-gabc-20261205", "N-1-gabc-20261206", -1),  # unparsable -> numeric fallback
    ],
)
def test_compare_versions(a: str, b: str, expected: int) -> None:
    assert updater.compare_versions(a, b) == expected


def test_strip_v_and_asset_name() -> None:
    assert updater.strip_v("v1.2.3") == "1.2.3"
    assert updater.strip_v("version") == "version"
    assert updater.app_asset_name("v1.2.3") == "Multimedia-Auto-Tool-Setup-1.2.3.exe"


@pytest.mark.parametrize(
    ("text", "filename", "expected"),
    [
        ("A" * 64 + "  Multimedia-Auto-Tool-Setup-1.1.0.exe\n", None, "a" * 64),
        ("b" * 64 + "\n", "x.exe", "b" * 64),
        ("c" * 64 + " *other.zip\n" + "d" * 64 + "  x.exe\n", "x.exe", "d" * 64),
        ("not a hash", None, None),
        ("", None, None),
    ],
)
def test_parse_sha256_text(text: str, filename: str | None, expected: str | None) -> None:
    assert updater.parse_sha256_text(text, filename) == expected


def test_asset_digest() -> None:
    assert updater.asset_digest({"digest": "sha256:" + "AB" * 32}) == "ab" * 32
    assert updater.asset_digest({"digest": "sha1:abc"}) is None
    assert updater.asset_digest({}) is None
    assert updater.asset_digest(None) is None


def test_release_info_picks_installer_asset_among_decoys() -> None:
    rel = _app_release(
        "v1.1.0",
        [
            _asset("Multimedia-Auto-Tool-1.1.0-portable.zip"),
            _asset("Multimedia-Auto-Tool-1.1.0-portable.zip.sha256"),
            _asset("Multimedia-Auto-Tool-Setup-1.0.0.exe"),  # stale asset name
            _asset("Multimedia-Auto-Tool-Setup-1.1.0.exe", b"setup", digest=True),
            _asset("Multimedia-Auto-Tool-Setup-1.1.0.exe.sha256"),
        ],
    )
    info = updater.release_info_from_json(rel)
    assert info is not None
    assert info.version == "1.1.0" and info.tag == "v1.1.0"
    assert info.asset_name == "Multimedia-Auto-Tool-Setup-1.1.0.exe"
    assert info.asset_url.endswith("/Multimedia-Auto-Tool-Setup-1.1.0.exe")
    assert info.sha256_url is not None and info.sha256_url.endswith(".exe.sha256")
    assert info.sha256 == hashlib.sha256(b"setup").hexdigest()
    assert info.body.startswith("## Changes")


def test_release_info_none_without_installer() -> None:
    assert updater.release_info_from_json(_app_release("v1.1.0", [_asset("Multimedia-Auto-Tool-1.1.0-portable.zip")])) is None


# ---------------------------------------------------------------------------------------
# check_app_update
# ---------------------------------------------------------------------------------------


def _rel_with_setup(tag: str) -> dict:
    v = updater.strip_v(tag)
    return _app_release(tag, [_asset(f"Multimedia-Auto-Tool-Setup-{v}.exe", b"x")])


def test_check_app_update_newer() -> None:
    s = FakeSession({LATEST_APP: FakeResponse(json_data=_rel_with_setup("v1.2.0"))})
    info = updater.check_app_update("1.0.0", session=s)
    assert info is not None and info.version == "1.2.0"


@pytest.mark.parametrize("tag", ["v1.0.0", "v0.9.9", "1.0.0"])
def test_check_app_update_not_newer(tag: str) -> None:
    s = FakeSession({LATEST_APP: FakeResponse(json_data=_rel_with_setup(tag))})
    assert updater.check_app_update("1.0.0", session=s) is None


def test_check_app_update_repo_missing_is_up_to_date() -> None:
    s = FakeSession({})  # every URL 404
    assert updater.check_app_update("1.0.0", session=s) is None


def test_check_app_update_release_without_asset_is_up_to_date() -> None:
    s = FakeSession({LATEST_APP: FakeResponse(json_data=_app_release("v9.0.0", []))})
    assert updater.check_app_update("1.0.0", session=s) is None


def test_check_app_update_skips_prerelease() -> None:
    rel = _rel_with_setup("v9.0.0") | {"prerelease": True}
    assert updater.check_app_update("1.0.0", session=FakeSession({LATEST_APP: FakeResponse(json_data=rel)})) is None


def test_check_app_update_network_error() -> None:
    s = FakeSession({LATEST_APP: requests.ConnectionError("no route")})
    with pytest.raises(UpdateError) as ei:
        updater.check_app_update("1.0.0", session=s)
    assert ei.value.key == "error.network"
    assert "no route" in ei.value.raw_log


def test_check_app_update_timeout() -> None:
    s = FakeSession({LATEST_APP: requests.ReadTimeout("slow")})
    with pytest.raises(UpdateError) as ei:
        updater.check_app_update("1.0.0", session=s)
    assert ei.value.key == "error.timeout"


def test_check_app_update_rate_limited() -> None:
    reset = int(datetime.now().timestamp()) + 900  # 15 min ahead (far-off values fall back to +1 h)
    s = FakeSession({LATEST_APP: FakeResponse(403, {"message": "rate"},
                                              headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)})})
    with pytest.raises(UpdateError) as ei:
        updater.check_app_update("1.0.0", session=s)
    assert ei.value.key == "update.rate_limited" == updater.KEY_RATE_LIMITED
    assert "rate limit" in ei.value.raw_log
    assert ei.value.params == {"time": datetime.fromtimestamp(reset).strftime("%H:%M")}


def test_rate_limit_429_without_headers_uses_retry_after_or_one_hour() -> None:
    s = FakeSession({LATEST_APP: FakeResponse(429, {"message": "slow down"}, headers={"Retry-After": "120"})})
    with pytest.raises(UpdateError) as ei:
        updater.check_app_update("1.0.0", session=s)
    assert ei.value.key == "update.rate_limited"
    now = 1_800_000_000.0
    assert updater.rate_limit_reset_time({"Retry-After": "120"}, now) == datetime.fromtimestamp(now + 120).strftime("%H:%M")
    assert updater.rate_limit_reset_time({}, now) == datetime.fromtimestamp(now + 3600).strftime("%H:%M")
    assert updater.rate_limit_reset_time({"X-RateLimit-Reset": "garbage"}, now) == datetime.fromtimestamp(now + 3600).strftime("%H:%M")


def test_403_without_rate_limit_headers_is_not_rate_limited() -> None:
    s = FakeSession({LATEST_APP: FakeResponse(403, {"message": "forbidden"}, headers={"X-RateLimit-Remaining": "12"})})
    with pytest.raises(UpdateError) as ei:
        updater.check_app_update("1.0.0", session=s)
    assert ei.value.key == "error.network" and ei.value.params == {}


def test_update_error_params_default() -> None:
    e = UpdateError("update.failed", "x")
    assert e.params == {} and e.raw_log == "x"
    assert UpdateError("update.engine_locked", "y", {"name": "deno"}).params == {"name": "deno"}


def test_check_app_update_server_error() -> None:
    s = FakeSession({LATEST_APP: FakeResponse(502, {"message": "bad gateway"})})
    with pytest.raises(UpdateError) as ei:
        updater.check_app_update("1.0.0", session=s)
    assert ei.value.key == "error.network"


# ---------------------------------------------------------------------------------------
# download_and_install_app
# ---------------------------------------------------------------------------------------


SETUP_BYTES = b"MZ" + b"\x00" * 300_000


_AUTO = "auto"


def _info(sha_url: str | None = None, digest: str | None = _AUTO, data: bytes = SETUP_BYTES) -> updater.ReleaseInfo:
    """Release info; *digest* defaults to the correct GitHub digest of *data* (``None`` = no digest)."""
    if digest == _AUTO:
        digest = hashlib.sha256(data).hexdigest()
    return updater.ReleaseInfo(
        version="1.1.0", tag="v1.1.0", name="v1.1.0", body="", published_at="",
        asset_name="Multimedia-Auto-Tool-Setup-1.1.0.exe", asset_url="https://example.invalid/setup.exe",
        asset_size=len(data), sha256_url=sha_url, sha256=digest,
    )


def test_download_app_verifies_sha256_file() -> None:
    sha = hashlib.sha256(SETUP_BYTES).hexdigest()
    s = FakeSession({
        "https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES),
        "https://example.invalid/setup.exe.sha256": FakeResponse(content=f"{sha}  Multimedia-Auto-Tool-Setup-1.1.0.exe\n".encode()),
    })
    seen: list[tuple[int, int]] = []
    statuses: list[str] = []
    path = updater.download_and_install_app(
        _info("https://example.invalid/setup.exe.sha256"), lambda d, t: seen.append((d, t)), threading.Event(),
        launch=False, status_cb=statuses.append, session=s,
    )
    assert path == paths.temp_dir() / "Multimedia-Auto-Tool-Setup-1.1.0.exe"
    assert path.read_bytes() == SETUP_BYTES
    assert not path.with_name(path.name + ".part").exists()
    assert seen[0] == (0, len(SETUP_BYTES)) and seen[-1] == (len(SETUP_BYTES), len(SETUP_BYTES))
    assert [d for d, _ in seen] == sorted(d for d, _ in seen)
    assert statuses == ["update.downloading", "update.verifying"]


def test_download_app_rejects_bad_sha256() -> None:
    s = FakeSession({
        "https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES),
        "https://example.invalid/setup.exe.sha256": FakeResponse(content=("0" * 64 + "  x.exe\n").encode()),
    })
    launched: list[Any] = []
    with pytest.raises(UpdateError) as ei:
        updater.download_and_install_app(_info("https://example.invalid/setup.exe.sha256"), session=s)
    assert ei.value.key == "update.checksum_mismatch" == updater.KEY_CHECKSUM
    assert "SHA-256 mismatch" in ei.value.raw_log
    assert not (paths.temp_dir() / "Multimedia-Auto-Tool-Setup-1.1.0.exe").exists()
    assert not launched


def test_download_app_rejects_bad_digest_when_no_sha_file() -> None:
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    with pytest.raises(UpdateError) as ei:
        updater.download_and_install_app(_info(digest="f" * 64), launch=False, session=s)
    assert ei.value.key == "update.checksum_mismatch"
    assert "SHA-256 mismatch" in ei.value.raw_log
    assert list(paths.temp_dir().iterdir()) == []


def test_download_app_cancel_leaves_no_partial_file() -> None:
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    cancel = threading.Event()

    def cb(done: int, total: int) -> None:
        if done > 0:
            cancel.set()

    with pytest.raises(UpdateError) as ei:
        updater.download_and_install_app(_info(), cb, cancel, launch=False, session=s)
    assert ei.value.key == "error.cancelled"
    assert list(paths.temp_dir().iterdir()) == []


def test_download_app_launches_detached_installer(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict]] = []

    class P:
        pid = 4242

    def fake_popen(args: list[str], **kw: Any) -> P:
        calls.append((args, kw))
        return P()

    monkeypatch.setattr(updater.subprocess, "Popen", fake_popen)
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    path = updater.download_and_install_app(_info(digest=hashlib.sha256(SETUP_BYTES).hexdigest()), session=s)
    (args, kw), = calls
    assert args == [str(path), "/SILENT", "/SUPPRESSMSGBOXES", "/CLOSEAPPLICATIONS", "/NORESTART", "/RELAUNCH"]
    if sys.platform == "win32":
        assert kw["creationflags"] & subprocess.DETACHED_PROCESS


def test_download_removes_old_installers() -> None:
    tmp = paths.temp_dir()
    tmp.mkdir(parents=True)
    (tmp / "Multimedia-Auto-Tool-Setup-1.0.5.exe").write_bytes(b"old")
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    updater.download_and_install_app(_info(), launch=False, session=s)
    assert sorted(p.name for p in tmp.iterdir()) == ["Multimedia-Auto-Tool-Setup-1.1.0.exe"]


# ---------------------------------------------------------------------------------------
# Engine versions
# ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "release", "expected"),
    [
        ("yt-dlp", {"tag_name": "2026.12.06"}, "2026.12.06"),
        ("deno", {"tag_name": "v2.9.8"}, "2.9.8"),
        ("ffmpeg", {"name": "Latest Auto-Build (2026-12-05 12:43)", "published_at": "2026-12-06T00:10:00Z"}, "20261205"),
        ("ffmpeg", {"name": "Latest", "published_at": "2026-12-07T13:49:52Z"}, "20261207"),
        ("ffprobe", {"name": "Latest Auto-Build (2026-01-02 00:00)"}, "20260102"),
    ],
)
def test_engine_latest_version(name: str, release: dict, expected: str) -> None:
    assert updater.engine_latest_version(name, release) == expected


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("N-129547-gf9808ae2ce-20261205", "20261205"),
        ("7.1.1-full_build-www.gyan.dev", None),
        ("", None),
        (None, None),
    ],
)
def test_ffmpeg_build_date(version: str | None, expected: str | None) -> None:
    assert updater.ffmpeg_build_date(version) == expected


@pytest.mark.parametrize(
    ("name", "current", "latest", "expected"),
    [
        ("yt-dlp", "2026.12.06", "2026.12.06", False),
        ("yt-dlp", "2026.11.30", "2026.12.06", True),
        ("yt-dlp", "2026.12.06.235959", "2026.12.06", False),  # nightly newer than stable
        ("deno", "2.9.8", "2.10.0", True),
        ("deno", "2.10.0", "2.9.8", False),
        ("ffmpeg", "N-129547-gf9808ae2ce-20261205", "20261205", False),
        ("ffmpeg", "N-129547-gf9808ae2ce-20261205", "20261207", False),  # 2 days: daily rebuild, ignore
        ("ffmpeg", "N-129547-gf9808ae2ce-20261205", "20270103", False),  # 29 days
        ("ffmpeg", "N-129547-gf9808ae2ce-20261205", "20270104", True),   # 30 days = threshold
        ("ffmpeg", "20261205", "20270301", True),  # already normalised by check_engine_updates
        ("ffmpeg", "20261205", "20261201", False),  # installed is newer
        ("ffmpeg", "7.1.1-full_build-www.gyan.dev", "20261207", True),  # foreign build -> offer switch
        ("ffmpeg", None, "20261207", True),  # missing
        ("ffmpeg", "20261205", "", False),
        ("deno", "2.9.8", "", False),
    ],
)
def test_engine_update_available(name: str, current: str | None, latest: str, expected: bool) -> None:
    assert updater.engine_update_available(name, current, latest) is expected


@pytest.mark.parametrize(
    ("name", "current", "latest", "expected"),
    [
        ("ffmpeg", "N-129547-gf9808ae2ce-20261205", "20261206", True),  # 1 day newer: manual update allowed
        ("ffmpeg", "20261205", "20261205", False),  # same build: nothing to do even when forced
        ("ffmpeg", "20261205", "20261201", False),
        ("yt-dlp", "2026.12.06", "2026.12.06", False),  # force does not change yt-dlp / deno
        ("deno", "2.9.8", "2.10.0", True),
    ],
)
def test_engine_update_available_forced(name: str, current: str, latest: str, expected: bool) -> None:
    assert updater.engine_update_available(name, current, latest, force=True) is expected


def test_ffmpeg_threshold_constant() -> None:
    assert updater.FFMPEG_MIN_AGE_DAYS == 30
    assert updater.ffmpeg_age_days("N-1-gabc-20261205", "20270104") == 30
    assert updater.ffmpeg_age_days("7.1.1-full_build", "20270104") is None


def test_updates_available() -> None:
    res = {"yt-dlp": ("2026.12.06", "2026.12.06"), "ffmpeg": ("20261201", "20261205"), "deno": (None, "2.9.8")}
    assert updater.updates_available(res) == ["deno"]
    assert updater.updates_available(res, force=True) == ["ffmpeg", "deno"]
    old = {"ffmpeg": ("20261001", "20261205")}
    assert updater.updates_available(old) == ["ffmpeg"]


# ---------------------------------------------------------------------------------------
# Engine download / staging / atomic swap
# ---------------------------------------------------------------------------------------


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


FFMPEG_ZIP = _zip({
    "ffmpeg-master-latest-win64-gpl/": b"",
    "ffmpeg-master-latest-win64-gpl/bin/ffmpeg.exe": b"NEW-FFMPEG",
    "ffmpeg-master-latest-win64-gpl/bin/ffprobe.exe": b"NEW-FFPROBE",
    "ffmpeg-master-latest-win64-gpl/bin/ffplay.exe": b"ignored",
    "ffmpeg-master-latest-win64-gpl/doc/ffmpeg.exe.txt": b"decoy",
})
DENO_ZIP = _zip({"deno.exe": b"NEW-DENO"})
YTDLP_EXE = b"NEW-YTDLP"


def _engine_routes(digest: bool = True) -> dict[str, FakeResponse]:
    ff = _asset("ffmpeg-master-latest-win64-gpl.zip", FFMPEG_ZIP, digest=digest, url="https://example.invalid/ff.zip")
    dn = _asset("deno-x86_64-pc-windows-msvc.zip", DENO_ZIP, digest=digest, url="https://example.invalid/deno.zip")
    yt = _asset("yt-dlp.exe", YTDLP_EXE, digest=digest, url="https://example.invalid/yt-dlp.exe")
    return {
        f"{API}/yt-dlp/yt-dlp/releases/latest": FakeResponse(json_data={"tag_name": "2026.12.20", "assets": [_asset("yt-dlp_linux"), yt]}),
        f"{API}/FFmpeg-Builds/FFmpeg-Builds/releases/tags/latest": FakeResponse(json_data={
            "tag_name": "latest", "name": "Latest Auto-Build (2026-12-19 12:43)", "published_at": "2026-12-19T13:49:52Z",
            "assets": [_asset("ffmpeg-master-latest-win64-lgpl.zip"), ff]}),
        f"{API}/denoland/deno/releases/latest": FakeResponse(json_data={"tag_name": "v2.10.0", "assets": [dn]}),
        "https://example.invalid/ff.zip": FakeResponse(content=FFMPEG_ZIP),
        "https://example.invalid/deno.zip": FakeResponse(content=DENO_ZIP),
        "https://example.invalid/yt-dlp.exe": FakeResponse(content=YTDLP_EXE),
    }


@pytest.fixture
def fake_verify(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Path]]:
    """Pretend every staged binary runs and reports a version derived from its content."""
    seen: list[tuple[str, Path]] = []
    versions = {"yt-dlp": "2026.12.20", "ffmpeg": "N-130000-gabc-20261219", "ffprobe": "N-130000-gabc-20261219", "deno": "2.10.0"}

    def verify(engine: str, exe: Path, timeout: float = 0) -> str | None:
        seen.append((engine, exe))
        assert exe.read_bytes().startswith(b"NEW-"), "verify must run on the staged file, not the installed one"
        return versions[engine]

    monkeypatch.setattr(updater, "verify_engine_binary", verify)
    return seen


def test_stage_engine_files_ffmpeg_zip(tmp_path: Path) -> None:
    archive = tmp_path / "ff.zip"
    archive.write_bytes(FFMPEG_ZIP)
    out = updater.stage_engine_files("ffmpeg", archive, tmp_path / "staged")
    assert sorted(out) == ["ffmpeg.exe", "ffprobe.exe"]
    assert out["ffmpeg.exe"].read_bytes() == b"NEW-FFMPEG"
    assert out["ffprobe.exe"].read_bytes() == b"NEW-FFPROBE"


def test_stage_engine_files_corrupt_zip(tmp_path: Path) -> None:
    archive = tmp_path / "deno.zip"
    archive.write_bytes(b"not a zip")
    with pytest.raises(UpdateError) as ei:
        updater.stage_engine_files("deno", archive, tmp_path / "staged")
    assert ei.value.key == "update.failed"


@pytest.mark.parametrize(("name", "expected_files", "expected_version"), [
    ("ffmpeg", {"ffmpeg.exe": b"NEW-FFMPEG", "ffprobe.exe": b"NEW-FFPROBE"}, "N-130000-gabc-20261219"),
    ("ffprobe", {"ffmpeg.exe": b"NEW-FFMPEG", "ffprobe.exe": b"NEW-FFPROBE"}, "N-130000-gabc-20261219"),
    ("deno", {"deno.exe": b"NEW-DENO"}, "2.10.0"),
    ("yt-dlp", {"yt-dlp.exe": b"NEW-YTDLP"}, "2026.12.20"),
])
def test_update_engine_replaces_binaries(name: str, expected_files: dict[str, bytes], expected_version: str,
                                         fake_verify: list) -> None:
    bin_dir = paths.bin_dir()
    bin_dir.mkdir(parents=True)
    for exe in expected_files:
        (bin_dir / exe).write_bytes(b"OLD")
    progress: list[tuple[int, int]] = []
    version = updater.update_engine(name, lambda d, t: progress.append((d, t)), threading.Event(), lambda: False,
                                    session=FakeSession(_engine_routes()))
    assert version == expected_version
    for exe, data in expected_files.items():
        assert (bin_dir / exe).read_bytes() == data
    assert not list(bin_dir.glob("*.old")) and not list(bin_dir.glob("*.new"))
    assert progress and progress[-1][0] == progress[-1][1] > 0
    record = json.loads((bin_dir / "versions.json").read_text("utf-8"))[updater.ENGINE_ALIASES.get(name, name)]
    assert record["version"] == expected_version and len(record["sha256"]) == 64
    assert list(paths.temp_dir().iterdir()) == []  # work dir cleaned


def test_update_engine_refuses_when_busy(fake_verify: list) -> None:
    bin_dir = paths.bin_dir()
    bin_dir.mkdir(parents=True)
    (bin_dir / "deno.exe").write_bytes(b"OLD")
    with pytest.raises(UpdateError) as ei:
        updater.update_engine("deno", None, None, lambda: True, session=FakeSession(_engine_routes()))
    assert ei.value.key == "update.engines_busy"
    assert (bin_dir / "deno.exe").read_bytes() == b"OLD"
    assert not (bin_dir / "versions.json").exists()


def test_update_engine_rejects_unrunnable_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updater, "verify_engine_binary", lambda engine, exe, timeout=0: None)
    bin_dir = paths.bin_dir()
    bin_dir.mkdir(parents=True)
    (bin_dir / "yt-dlp.exe").write_bytes(b"OLD")
    with pytest.raises(UpdateError) as ei:
        updater.update_engine("yt-dlp", session=FakeSession(_engine_routes()))
    assert ei.value.key == "update.engine_verify_failed" == updater.KEY_VERIFY and "does not run" in ei.value.raw_log
    assert ei.value.params == {"name": "yt-dlp"}
    assert (bin_dir / "yt-dlp.exe").read_bytes() == b"OLD"


def test_update_engine_rejects_digest_mismatch(fake_verify: list) -> None:
    routes = _engine_routes()
    routes["https://example.invalid/deno.zip"] = FakeResponse(content=_zip({"deno.exe": b"NEW-DENX"}))  # same size, other bytes
    with pytest.raises(UpdateError) as ei:
        updater.update_engine("deno", session=FakeSession(routes))
    assert "SHA-256 mismatch" in ei.value.raw_log
    assert not fake_verify  # never executed the tampered binary


def test_update_engine_missing_asset() -> None:
    routes = _engine_routes()
    routes[f"{API}/denoland/deno/releases/latest"] = FakeResponse(json_data={"tag_name": "v2.10.0", "assets": []})
    with pytest.raises(UpdateError) as ei:
        updater.update_engine("deno", session=FakeSession(routes))
    assert ei.value.key == "update.failed" and "not found" in ei.value.raw_log


def test_update_engine_unknown_name() -> None:
    with pytest.raises(ValueError):
        updater.update_engine("vlc")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file locking semantics")
def test_replace_files_atomic_rolls_back_when_locked(tmp_path: Path) -> None:
    """ffmpeg.exe swaps fine but ffprobe.exe is open by another process -> both stay old."""
    bin_dir = tmp_path / "bin"
    staged = tmp_path / "staged"
    bin_dir.mkdir()
    staged.mkdir()
    for exe in ("ffmpeg.exe", "ffprobe.exe"):
        (bin_dir / exe).write_bytes(b"OLD-" + exe.encode())
        (staged / exe).write_bytes(b"NEW-" + exe.encode())
    with open(bin_dir / "ffprobe.exe", "rb"):  # CRT open: no FILE_SHARE_DELETE -> rename fails
        with pytest.raises(UpdateError) as ei:
            updater.replace_files_atomic({staged / "ffmpeg.exe": bin_dir / "ffmpeg.exe",
                                          staged / "ffprobe.exe": bin_dir / "ffprobe.exe"})
    assert ei.value.key == "update.engine_locked" == updater.KEY_LOCKED
    assert ei.value.params == {"name": "ffprobe"}
    assert "in use" in ei.value.raw_log
    assert (bin_dir / "ffmpeg.exe").read_bytes() == b"OLD-ffmpeg.exe"
    assert (bin_dir / "ffprobe.exe").read_bytes() == b"OLD-ffprobe.exe"
    assert sorted(p.name for p in bin_dir.iterdir()) == ["ffmpeg.exe", "ffprobe.exe"]


def test_replace_files_atomic_into_empty_dir(tmp_path: Path) -> None:
    (tmp_path / "s").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "s" / "deno.exe").write_bytes(b"NEW")
    updater.replace_files_atomic({tmp_path / "s" / "deno.exe": tmp_path / "b" / "deno.exe"})
    assert (tmp_path / "b" / "deno.exe").read_bytes() == b"NEW"


def test_check_engine_updates(monkeypatch: pytest.MonkeyPatch) -> None:
    installed = {"yt-dlp": "2026.12.06", "ffmpeg": "N-129547-gf9808ae2ce-20261205", "deno": None}
    monkeypatch.setattr(engines, "version", lambda name, *a, **k: installed[name])
    res = updater.check_engine_updates(session=FakeSession(_engine_routes()))
    assert res == {"yt-dlp": ("2026.12.06", "2026.12.20"), "ffmpeg": ("20261205", "20261219"), "deno": (None, "2.10.0")}
    assert updater.updates_available(res) == ["yt-dlp", "deno"]  # ffmpeg only 14 days behind
    assert updater.updates_available(res, force=True) == ["yt-dlp", "ffmpeg", "deno"]


def test_check_engine_updates_ffmpeg_same_sha_is_current(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engines, "version", lambda name, *a, **k: {"ffmpeg": "N-1-gabc-20261218"}.get(name, "9999.1.1"))
    paths.bin_dir().mkdir(parents=True)
    updater.versions_file().write_text(json.dumps({"ffmpeg": {"sha256": hashlib.sha256(FFMPEG_ZIP).hexdigest()}}), "utf-8")
    res = updater.check_engine_updates(session=FakeSession(_engine_routes()))
    assert res["ffmpeg"] == ("20261218", "20261218")
    assert "ffmpeg" not in updater.updates_available(res)


def test_check_engine_updates_network_error() -> None:
    s = FakeSession({f"{API}/yt-dlp/yt-dlp/releases/latest": requests.ConnectionError("offline")})
    with pytest.raises(UpdateError) as ei:
        updater.check_engine_updates(session=s)
    assert ei.value.key == "error.network"


# ---------------------------------------------------------------------------------------
# Qt workers (run synchronously in the test thread)
# ---------------------------------------------------------------------------------------


def test_app_worker_check_emits_checked_then_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updater, "check_app_update", lambda current=None: None)
    w = updater.AppUpdateWorker()
    events: list[Any] = []
    w.checked.connect(lambda r: events.append(("checked", r)))
    w.finished.connect(lambda: events.append("finished"))
    w.failed.connect(lambda k, d, p: events.append(("failed", k)))
    w.run()
    assert events == [("checked", None), "finished"]


def test_app_worker_failure_does_not_emit_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(current: str | None = None) -> None:
        raise UpdateError("error.network", "offline")

    monkeypatch.setattr(updater, "check_app_update", boom)
    w = updater.AppUpdateWorker()
    events: list[Any] = []
    w.finished.connect(lambda: events.append("finished"))
    w.failed.connect(lambda k, d, p: events.append((k, d)))
    w.run()
    assert events == [("error.network", "offline")]


def test_app_worker_unexpected_exception_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updater, "check_app_update", lambda current=None: 1 / 0)
    w = updater.AppUpdateWorker()
    events: list[Any] = []
    w.failed.connect(lambda k, d, p: events.append((k, d)))
    w.run()
    assert events and events[0][0] == "update.failed" and "ZeroDivisionError" in events[0][1]


def test_engine_worker_updates_each_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_update(name: str, cb, cancel, is_busy) -> str:
        cb(5, 10)
        return f"v-{name}"

    monkeypatch.setattr(updater, "update_engine", fake_update)
    w = updater.EngineUpdateWorker(["yt-dlp", "ffprobe", "ffmpeg"], is_busy=lambda: False)
    events: list[Any] = []
    w.progress.connect(lambda n, d, t: events.append(("progress", n, d, t)))
    w.engine_done.connect(lambda n, v: events.append(("done", n, v)))
    w.finished.connect(lambda: events.append("finished"))
    w.run()
    assert events == [
        ("progress", "yt-dlp", 5, 10), ("done", "yt-dlp", "v-yt-dlp"),
        ("progress", "ffmpeg", 5, 10), ("done", "ffmpeg", "v-ffmpeg"),  # ffprobe/ffmpeg deduplicated
        "finished",
    ]


def test_engine_worker_check_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    result = {"yt-dlp": ("2026.12.06", "2026.12.06"), "ffmpeg": (None, "20261205"), "deno": ("2.9.8", "2.9.8")}
    monkeypatch.setattr(updater, "check_engine_updates", lambda: result)
    w = updater.EngineUpdateWorker()
    got: list[dict] = []
    w.checked.connect(got.append)
    w.run()
    assert got and {k: tuple(v) for k, v in got[0].items()} == result


def test_engine_worker_forwards_params(monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(name: str, cb, cancel, is_busy) -> str:
        raise UpdateError("update.engine_locked", "ffmpeg.exe is in use", {"name": "ffmpeg"})

    monkeypatch.setattr(updater, "update_engine", locked)
    w = updater.EngineUpdateWorker(["ffmpeg"])
    events: list[Any] = []
    w.failed.connect(lambda k, d, p: events.append((k, d, p)))
    w.run()
    assert events == [("update.engine_locked", "ffmpeg: ffmpeg.exe is in use", {"name": "ffmpeg"})]


def test_app_worker_forwards_rate_limit_params(monkeypatch: pytest.MonkeyPatch) -> None:
    def limited(current: str | None = None) -> None:
        raise UpdateError("update.rate_limited", "limit", {"time": "14:05"})

    monkeypatch.setattr(updater, "check_app_update", limited)
    w = updater.AppUpdateWorker()
    events: list[Any] = []
    w.failed.connect(lambda k, d, p: events.append((k, p)))
    w.run()
    assert events == [("update.rate_limited", {"time": "14:05"})]


def test_engine_worker_busy_reports_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def busy(name: str, cb, cancel, is_busy) -> str:
        raise UpdateError("update.engines_busy", "jobs running")

    monkeypatch.setattr(updater, "update_engine", busy)
    w = updater.EngineUpdateWorker(["deno"])
    events: list[Any] = []
    w.failed.connect(lambda k, d, p: events.append((k, d)))
    w.finished.connect(lambda: events.append("finished"))
    w.run()
    assert events == [("update.engines_busy", "deno: jobs running")]


# ---------------------------------------------------------------------------------------
# Portable zip: engines next to the frozen exe are used in place (no second copy)
# ---------------------------------------------------------------------------------------


def _fake_portable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    app_dir = tmp_path / "app"
    (app_dir / "engines").mkdir(parents=True)
    (app_dir / "engines" / engines.exe_name("yt-dlp")).write_bytes(b"portable")
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "resource", lambda rel: tmp_path / "missing" / rel)
    monkeypatch.setattr(sys, "executable", str(app_dir / "MultimediaAutoTool.exe"))
    return app_dir


def test_portable_engines_used_in_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app_dir = _fake_portable(tmp_path, monkeypatch)
    assert engines.portable_engines_dir() == app_dir / "engines"
    assert engines.find("yt-dlp") == app_dir / "engines" / engines.exe_name("yt-dlp")
    assert engines.bootstrap_from_bundle() == []  # nothing copied -> one copy only
    assert not (paths.bin_dir() / engines.exe_name("yt-dlp")).exists()


def test_updated_engine_in_bin_wins_over_portable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_portable(tmp_path, monkeypatch)
    paths.bin_dir().mkdir(parents=True)
    (paths.bin_dir() / engines.exe_name("yt-dlp")).write_bytes(b"updated")
    assert engines.find("yt-dlp") == paths.bin_dir() / engines.exe_name("yt-dlp")


def test_no_portable_dir_when_running_from_source() -> None:
    assert engines.portable_engines_dir() is None


# ---------------------------------------------------------------------------------------
# Portable mode: "Download & install" opens the release page instead of running Setup
# ---------------------------------------------------------------------------------------


def _frozen_app_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, marker: bool) -> Path:
    app_dir = tmp_path / "Multimedia Auto Tool"
    app_dir.mkdir()
    if marker:
        (app_dir / updater.PORTABLE_MARKER).write_text("portable\n", encoding="utf-8")
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", str(app_dir / "MultimediaAutoTool.exe"))
    return app_dir


def test_is_portable_with_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app_dir = _frozen_app_dir(tmp_path, monkeypatch, marker=True)
    assert updater.portable_marker_path() == (app_dir / "portable.txt").resolve()
    assert updater.is_portable() is True


def test_installed_copy_is_not_portable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _frozen_app_dir(tmp_path, monkeypatch, marker=False)
    assert updater.is_portable() is False


def test_source_run_is_never_portable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Marker present next to python.exe but not frozen -> still not portable.
    _frozen_app_dir(tmp_path, monkeypatch, marker=True)
    monkeypatch.setattr(paths, "is_frozen", lambda: False)
    assert updater.is_portable() is False


def test_marker_directory_does_not_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app_dir = _frozen_app_dir(tmp_path, monkeypatch, marker=False)
    (app_dir / updater.PORTABLE_MARKER).mkdir()
    assert updater.is_portable() is False


def test_release_page_url() -> None:
    tagged = "https://github.com/duxcoded/multimedia-auto-tool/releases/tag/v1.1.0"
    assert updater.release_page_url(None) == "https://github.com/duxcoded/multimedia-auto-tool/releases/latest"
    assert updater.release_page_url(_info()) == updater.RELEASES_PAGE  # no html_url
    info = updater.ReleaseInfo(**{**_info().__dict__, "html_url": tagged})
    assert updater.release_page_url(info) == tagged
    bad = updater.ReleaseInfo(**{**_info().__dict__, "html_url": "javascript:alert(1)"})
    assert updater.release_page_url(bad) == updater.RELEASES_PAGE


def test_check_app_update_keeps_html_url() -> None:
    s = FakeSession({LATEST_APP: FakeResponse(json_data=_rel_with_setup("v1.2.0"))})
    info = updater.check_app_update("1.0.0", session=s)
    assert info is not None
    assert info.html_url == f"https://github.com/{updater.GITHUB_REPO}/releases/tag/v1.2.0"


def test_portable_download_raises_hint_without_any_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _frozen_app_dir(tmp_path, monkeypatch, marker=True)
    launched: list[Any] = []
    monkeypatch.setattr(updater, "launch_installer", lambda *a, **k: launched.append(a))
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    tagged = f"https://github.com/{updater.GITHUB_REPO}/releases/tag/v1.1.0"
    info = updater.ReleaseInfo(**{**_info().__dict__, "html_url": tagged})
    with pytest.raises(UpdateError) as ei:
        updater.download_and_install_app(info, session=s)
    assert ei.value.key == "update.portable_hint" == updater.KEY_PORTABLE
    assert ei.value.raw_log == tagged
    assert s.calls == [] and launched == []
    assert not paths.temp_dir().exists() or not any(paths.temp_dir().iterdir())


def test_installed_copy_still_downloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _frozen_app_dir(tmp_path, monkeypatch, marker=False)
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    path = updater.download_and_install_app(_info(), launch=False, session=s)
    assert path.read_bytes() == SETUP_BYTES


def test_app_worker_portable_emits_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _frozen_app_dir(tmp_path, monkeypatch, marker=True)
    monkeypatch.setattr(updater, "_session", lambda: pytest.fail("no HTTP in portable mode"))
    w = updater.AppUpdateWorker(_info())
    events: list[Any] = []
    w.finished.connect(lambda: events.append("finished"))
    w.failed.connect(lambda k, d, p: events.append((k, d)))
    w.run()
    assert events == [("update.portable_hint", updater.RELEASES_PAGE)]
    assert w.installer_path is None


# ---------------------------------------------------------------------------------------
# Round 2: fail-closed checksum, temp cleanup, interrupted swaps
# ---------------------------------------------------------------------------------------

SHA_URL = "https://example.invalid/setup.exe.sha256"


def test_listed_sha_file_unreachable_and_no_digest_refuses_before_download() -> None:
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})  # .sha256 -> 404
    with pytest.raises(UpdateError) as ei:
        updater.download_and_install_app(_info(SHA_URL, digest=None), launch=False, session=s)
    assert ei.value.key == "update.checksum_mismatch"
    assert "HTTP 404" in ei.value.raw_log
    assert "https://example.invalid/setup.exe" not in s.calls  # nothing downloaded
    assert not paths.temp_dir().exists() or list(paths.temp_dir().iterdir()) == []


def test_sha_file_without_hash_and_no_digest_refuses() -> None:
    s = FakeSession({SHA_URL: FakeResponse(content=b"nothing useful here\n"),
                     "https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    with pytest.raises(UpdateError) as ei:
        updater.download_and_install_app(_info(SHA_URL, digest=None), launch=False, session=s)
    assert ei.value.key == "update.checksum_mismatch" and "does not contain" in ei.value.raw_log


def test_no_checksum_at_all_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    launched: list[Any] = []
    monkeypatch.setattr(updater, "launch_installer", lambda *a, **k: launched.append(a))
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    with pytest.raises(UpdateError) as ei:
        updater.download_and_install_app(_info(None, digest=None), session=s)
    assert ei.value.key == "update.checksum_mismatch" and "publishes no checksum" in ei.value.raw_log
    assert s.calls == [] and launched == []


def test_unreachable_sha_file_falls_back_to_github_digest() -> None:
    s = FakeSession({SHA_URL: requests.ConnectionError("reset"),
                     "https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    path = updater.download_and_install_app(_info(SHA_URL), launch=False, session=s)
    assert path.read_bytes() == SETUP_BYTES


def test_installer_removed_when_launch_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise UpdateError(updater.KEY_FAILED, "cannot start")

    monkeypatch.setattr(updater, "launch_installer", boom)
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    with pytest.raises(UpdateError):
        updater.download_and_install_app(_info(), session=s)
    assert list(paths.temp_dir().iterdir()) == []


def test_installer_removed_when_cancelled_after_download() -> None:
    cancel = threading.Event()
    s = FakeSession({"https://example.invalid/setup.exe": FakeResponse(content=SETUP_BYTES)})
    statuses: list[str] = []

    def status(key: str) -> None:
        statuses.append(key)
        if key == "update.verifying":
            cancel.set()

    with pytest.raises(UpdateError) as ei:
        updater.download_and_install_app(_info(), None, cancel, launch=False, status_cb=status, session=s)
    assert ei.value.key == "error.cancelled"
    assert list(paths.temp_dir().iterdir()) == []


def test_review_verify_script_scenario() -> None:
    """Code Reviewer's repro: .sha256 listed but 404, no digest -> must not leave an installer."""
    s = FakeSession({"https://x/setup.exe": FakeResponse(content=b"MZ-evil")})
    info = updater.ReleaseInfo("9.9.9", "v9.9.9", "n", "", "", "Multimedia-Auto-Tool-Setup-9.9.9.exe",
                               "https://x/setup.exe", 7, "https://x/setup.exe.sha256", None)
    with pytest.raises(UpdateError):
        updater.download_and_install_app(info, launch=False, session=s)
    assert not (paths.temp_dir() / "Multimedia-Auto-Tool-Setup-9.9.9.exe").exists()


def test_update_engine_removes_work_dir_on_failure(fake_verify: list) -> None:
    routes = _engine_routes()
    routes["https://example.invalid/deno.zip"] = FakeResponse(content=_zip({"deno.exe": b"NEW-DENX"}))
    with pytest.raises(UpdateError) as ei:
        updater.update_engine("deno", session=FakeSession(routes))
    assert ei.value.key == "update.checksum_mismatch"
    assert not list(paths.temp_dir().glob("engine-*"))


def test_update_engine_removes_work_dir_on_cancel(fake_verify: list) -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(UpdateError) as ei:
        updater.update_engine("deno", None, cancel, session=FakeSession(_engine_routes()))
    assert ei.value.key == "error.cancelled"
    assert not list(paths.temp_dir().glob("engine-*"))


def _temp_files(names: list[str]) -> Path:
    tmp = paths.temp_dir()
    tmp.mkdir(parents=True, exist_ok=True)
    for n in names:
        (tmp / n).write_bytes(b"x")
    return tmp


def test_cleanup_temp_removes_applied_installers_and_engine_dirs() -> None:
    tmp = _temp_files([
        "Multimedia-Auto-Tool-Setup-0.9.0.exe",
        "Multimedia-Auto-Tool-Setup-1.0.0.exe",
        "Multimedia-Auto-Tool-Setup-1.0.0.exe.sha256",
        "Multimedia-Auto-Tool-Setup-1.1.0.exe",          # newer than running app: kept
        "Multimedia-Auto-Tool-Setup-1.1.0.exe.part",     # partial: always removed
        "Multimedia-Auto-Tool-Setup-1.1.0-rc.1.exe",     # 1.1.0-rc.1 > 1.0.0: kept
        "unrelated.txt",
    ])
    (tmp / "engine-deno-abc123" / "staged").mkdir(parents=True)
    (tmp / "engine-deno-abc123" / "staged" / "deno.exe").write_bytes(b"x")
    updater.cleanup_temp("1.0.0")
    assert sorted(p.name for p in tmp.iterdir()) == [
        "Multimedia-Auto-Tool-Setup-1.1.0-rc.1.exe",
        "Multimedia-Auto-Tool-Setup-1.1.0.exe",
        "unrelated.txt",
    ]


def test_cleanup_temp_defaults_to_running_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updater, "app_version", lambda: "2.0.0")
    tmp = _temp_files(["Multimedia-Auto-Tool-Setup-2.0.0.exe", "Multimedia-Auto-Tool-Setup-2.0.1.exe"])
    updater.cleanup_temp()
    assert [p.name for p in tmp.iterdir()] == ["Multimedia-Auto-Tool-Setup-2.0.1.exe"]


def test_cleanup_temp_missing_folder_and_locked_file(monkeypatch: pytest.MonkeyPatch) -> None:
    updater.cleanup_temp("1.0.0")  # no temp dir yet: no error
    tmp = _temp_files(["Multimedia-Auto-Tool-Setup-1.0.0.exe"])
    real_unlink = Path.unlink

    def locked(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".exe"):
            raise PermissionError(32, "in use")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", locked)
    updater.cleanup_temp("1.0.0")  # must not raise
    assert (tmp / "Multimedia-Auto-Tool-Setup-1.0.0.exe").exists()


def test_cleanup_stale_backups_deletes_old_when_main_exists() -> None:
    b = paths.bin_dir()
    b.mkdir(parents=True)
    (b / "deno.exe").write_bytes(b"NEW")
    (b / "deno.exe.1733000000000.old").write_bytes(b"OLD")
    (b / "ffmpeg.exe.new").write_bytes(b"half")
    updater.cleanup_stale_backups(b)
    assert sorted(p.name for p in b.iterdir()) == ["deno.exe"]
    assert (b / "deno.exe").read_bytes() == b"NEW"


def test_cleanup_stale_backups_restores_old_when_main_missing() -> None:
    b = paths.bin_dir()
    b.mkdir(parents=True)
    (b / "ffmpeg.exe.1733000000000.old").write_bytes(b"OLDER")
    (b / "ffmpeg.exe.1733000000999.old").write_bytes(b"NEWEST-BACKUP")
    (b / "yt-dlp.exe.old").write_bytes(b"YT")
    updater.cleanup_stale_backups(b)
    assert sorted(p.name for p in b.iterdir()) == ["ffmpeg.exe", "yt-dlp.exe"]
    assert (b / "ffmpeg.exe").read_bytes() == b"NEWEST-BACKUP"
    assert (b / "yt-dlp.exe").read_bytes() == b"YT"


def test_cleanup_temp_restores_interrupted_engine_swap() -> None:
    b = paths.bin_dir()
    b.mkdir(parents=True)
    (b / "deno.exe.1733000000000.old").write_bytes(b"OLD")
    updater.cleanup_temp("1.0.0")
    assert (b / "deno.exe").read_bytes() == b"OLD"
