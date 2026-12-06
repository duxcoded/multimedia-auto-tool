r"""Application and engine updates from GitHub Releases (T4).

Two independent flows, both blocking and meant to run on a worker thread
(:class:`AppUpdateWorker` / :class:`EngineUpdateWorker` wrap them for Qt):

App
    ``check_app_update()`` -> GET ``repos/duxcoded/multimedia-auto-tool/releases/latest``, compare
    the tag with :func:`mat.core.version.app_version`, pick the asset
    ``Multimedia-Auto-Tool-Setup-<ver>.exe``. ``download_and_install_app()`` streams it into
    ``paths.temp_dir()``, verifies SHA-256 (``<asset>.sha256`` release asset and/or the
    GitHub ``digest`` field; fail-closed: no obtainable checksum -> ``update.checksum_mismatch``, nothing
    is installed), then starts the installer **detached** with
    ``/SILENT /SUPPRESSMSGBOXES /CLOSEAPPLICATIONS /NORESTART /RELAUNCH``; the caller must
    quit the app right after. A missing repository / no release (HTTP 404) means
    "up to date", never an exception. A portable copy (``portable.txt`` next to the exe,
    :func:`is_portable`) never downloads Setup: ``download_and_install_app()`` raises
    ``update.portable_hint`` with the release page URL (``ReleaseInfo.html_url``) instead.

Engines
    yt-dlp, ffmpeg (+ffprobe from the same zip) and deno. ``check_engine_updates()`` returns
    ``{name: (current, latest)}``; ``engine_update_available()`` decides. ffmpeg master builds
    have no SemVer: we compare the build date (``N-129547-gf9808ae2ce-20261205`` -> ``20261205``)
    with the date of the rolling "latest" release, and treat an identical SHA-256 recorded in
    ``bin/versions.json`` as up to date. Because master is rebuilt daily, ffmpeg only counts as
    outdated when it is at least :data:`FFMPEG_MIN_AGE_DAYS` older than the latest build, unless
    ``force=True`` (manual "update engines"). ``update_engine()`` downloads into a private temp
    folder, extracts, runs ``--version`` on the new binaries, then swaps them into
    ``paths.bin_dir()`` atomically (old -> ``*.old``, new -> place, delete ``*.old``; any
    failure rolls back) and records the install in ``bin/versions.json``.

Every HTTP request goes through :func:`mat.core.net.session` (ADR-004). Errors surface as
:class:`UpdateError` whose ``key`` is an i18n key (``error.*`` / ``update.*``) and whose
``raw_log`` carries the technical detail.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from datetime import date, datetime
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from packaging.version import InvalidVersion, Version
from PySide6.QtCore import QObject, Signal, Slot

from mat.core import engines, net, paths
from mat.core.version import app_version

log = logging.getLogger("mat.updater")

# ---------------------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------------------

GITHUB_REPO = "duxcoded/multimedia-auto-tool"
API = "https://api.github.com/repos"
APP_ASSET_PREFIX = "Multimedia-Auto-Tool-Setup-"
APP_ASSET_TEMPLATE = APP_ASSET_PREFIX + "{version}.exe"
SHA256_SUFFIX = ".sha256"
INSTALLER_ARGS: tuple[str, ...] = ("/SILENT", "/SUPPRESSMSGBOXES", "/CLOSEAPPLICATIONS", "/NORESTART", "/RELAUNCH")
"""``/RELAUNCH`` is our own switch: ``installer/setup.iss`` restarts the app after a silent
update only when it is present (Inno ignores unknown switches)."""
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases/latest"
PORTABLE_MARKER = "portable.txt"
"""Written next to the exe by ``scripts/build.ps1`` in the portable zip only; Setup.exe never installs it."""

ENGINE_SOURCES: dict[str, tuple[str, str, str]] = {
    # name: (repo, release endpoint, asset)
    "yt-dlp": ("yt-dlp/yt-dlp", "releases/latest", "yt-dlp.exe"),
    # Rolling release whose *tag* is literally "latest" (``releases/latest`` returns a dated
    # autobuild with other asset names). Repo moved from BtbN/FFmpeg-Builds; GitHub redirects.
    "ffmpeg": ("FFmpeg-Builds/FFmpeg-Builds", "releases/tags/latest", "ffmpeg-master-latest-win64-gpl.zip"),
    "deno": ("denoland/deno", "releases/latest", "deno-x86_64-pc-windows-msvc.zip"),
}

ENGINE_FILES: dict[str, dict[str, str | None]] = {
    # name: {output exe: suffix of the member inside the zip (None = the asset *is* the exe)}
    "yt-dlp": {"yt-dlp.exe": None},
    "ffmpeg": {"ffmpeg.exe": "/bin/ffmpeg.exe", "ffprobe.exe": "/bin/ffprobe.exe"},
    "deno": {"deno.exe": "deno.exe"},
}

ENGINE_ALIASES: dict[str, str] = {"ffprobe": "ffmpeg"}
"""``ffprobe`` ships inside the ffmpeg zip; updating it means updating ffmpeg."""

UPDATABLE_ENGINES: tuple[str, ...] = tuple(ENGINE_SOURCES)

FFMPEG_MIN_AGE_DAYS = 30
"""ffmpeg master is rebuilt every day: only report it as outdated when the installed build is at
least this many days older than the latest one (``force=True`` ignores the threshold)."""

VERSION_ARGS: dict[str, list[str]] = {
    "yt-dlp": ["--version"],
    "ffmpeg": ["-version"],
    "ffprobe": ["-version"],
    "deno": ["--version"],
}
VERIFY_TIMEOUT = 90.0  # first start of a fresh exe may be slowed down by antivirus scanning
CHUNK = 256 * 1024
PROGRESS_INTERVAL = 0.1  # seconds between progress callbacks

# i18n keys (all exist in en.json / vi.json)
KEY_NETWORK = "error.network"
KEY_TIMEOUT = "error.timeout"
KEY_CANCELLED = "error.cancelled"
KEY_DISK_FULL = "error.disk_full"
KEY_FAILED = "update.failed"
KEY_BUSY = "update.engines_busy"
"""Download / convert jobs are running (asked through *is_busy* before swapping engines)."""
KEY_LOCKED = "update.engine_locked"
"""An engine exe cannot be replaced because another process holds it; params ``{"name": <engine>}``."""
KEY_VERIFY = "update.engine_verify_failed"
"""The downloaded engine does not run (``--version`` fails); params ``{"name": <engine>}``."""
KEY_RATE_LIMITED = "update.rate_limited"
"""GitHub API rate limit; params ``{"time": "HH:MM"}`` = local time when the limit resets."""
KEY_PORTABLE = "update.portable_hint"
KEY_CHECKSUM = "update.checksum_mismatch"
"""App installer could not be verified: SHA-256 differs, or no checksum could be obtained (fail-closed)."""
"""Raised (as :class:`UpdateError`) instead of downloading Setup in a portable copy; its ``raw_log``
holds the release page URL for the UI to open (also :func:`release_page_url`)."""
# Status keys emitted by AppUpdateWorker.status_changed
STATUS_DOWNLOADING = "update.downloading"
STATUS_VERIFYING = "update.verifying"
STATUS_INSTALLING = "update.installing"

ProgressCallback = Callable[[int, int], None]


# ---------------------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------------------


class UpdateError(RuntimeError):
    """Update failure. ``key`` is an i18n key, ``raw_log`` the technical detail, ``params`` the
    placeholder values of *key* (same convention as :class:`mat.core.errors.MatError`), e.g.
    ``update.engine_locked`` -> ``{"name": "ffmpeg"}``, ``update.rate_limited`` -> ``{"time": "14:05"}``.
    """

    def __init__(self, key: str, raw_log: str = "", params: Mapping[str, Any] | None = None) -> None:
        super().__init__(f"{key}: {raw_log}" if raw_log else key)
        self.key = key
        self.raw_log = raw_log
        self.params: dict[str, Any] = dict(params or {})


@dataclass(frozen=True)
class ReleaseInfo:
    """A newer app release that can be installed."""

    version: str
    tag: str
    name: str
    body: str  # Markdown changelog of the release
    published_at: str
    asset_name: str
    asset_url: str
    asset_size: int
    sha256_url: str | None
    sha256: str | None = None  # from the GitHub ``digest`` field when present
    html_url: str = ""


# ---------------------------------------------------------------------------------------
# Pure helpers (unit-tested without network)
# ---------------------------------------------------------------------------------------


def strip_v(tag: str) -> str:
    """``"v1.2.3"`` -> ``"1.2.3"``."""
    tag = (tag or "").strip()
    return tag[1:] if tag[:1] in ("v", "V") and tag[1:2].isdigit() else tag


def _numeric_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v))


def compare_versions(a: str, b: str) -> int:
    """Compare two version strings: -1 if a < b, 0 if equal, 1 if a > b.

    SemVer / PEP 440 via :mod:`packaging` (``"v"`` prefix tolerated; ``2026.12.06`` ==
    ``2026.12.6``). Unparsable strings fall back to comparing their numeric parts.
    """
    a, b = strip_v(a), strip_v(b)
    try:
        va, vb = Version(a), Version(b)
    except InvalidVersion:
        ta, tb = _numeric_tuple(a), _numeric_tuple(b)
        return (ta > tb) - (ta < tb)
    return (va > vb) - (va < vb)


def app_asset_name(version: str) -> str:
    return APP_ASSET_TEMPLATE.format(version=strip_v(version))


def find_asset(release: Mapping[str, Any], name: str) -> dict | None:
    for a in release.get("assets") or []:
        if a.get("name") == name:
            return a
    return None


def asset_digest(asset: Mapping[str, Any] | None) -> str | None:
    """SHA-256 hex from GitHub's ``"digest": "sha256:<hex>"`` asset field, if any."""
    if not asset:
        return None
    digest = asset.get("digest") or ""
    if isinstance(digest, str) and digest.lower().startswith("sha256:"):
        hexpart = digest.split(":", 1)[1].strip().lower()
        if re.fullmatch(r"[0-9a-f]{64}", hexpart):
            return hexpart
    return None


_SHA_LINE = re.compile(r"^\s*([0-9a-fA-F]{64})(?:\s+\*?(.+?))?\s*$")


def parse_sha256_text(text: str, filename: str | None = None) -> str | None:
    """Parse ``sha256sum`` style text (``<hex>  <file>`` or a bare hex) -> lowercase hex.

    With *filename*, a line naming that file wins; otherwise the first hash is returned.
    """
    first: str | None = None
    for line in (text or "").splitlines():
        m = _SHA_LINE.match(line)
        if not m:
            continue
        hexpart, fname = m.group(1).lower(), (m.group(2) or "").strip()
        if filename and fname and Path(fname).name == filename:
            return hexpart
        if first is None:
            first = hexpart
    return first


def release_info_from_json(release: Mapping[str, Any]) -> ReleaseInfo | None:
    """Build :class:`ReleaseInfo` from a GitHub release JSON; ``None`` if the installer asset is absent."""
    tag = str(release.get("tag_name") or "")
    version = strip_v(tag)
    if not version:
        return None
    asset = find_asset(release, app_asset_name(version))
    if asset is None:
        return None
    sha_asset = find_asset(release, asset["name"] + SHA256_SUFFIX)
    return ReleaseInfo(
        version=version,
        tag=tag,
        name=str(release.get("name") or tag),
        body=str(release.get("body") or ""),
        published_at=str(release.get("published_at") or ""),
        asset_name=asset["name"],
        asset_url=asset["browser_download_url"],
        asset_size=int(asset.get("size") or 0),
        sha256_url=sha_asset["browser_download_url"] if sha_asset else None,
        sha256=asset_digest(asset),
        html_url=str(release.get("html_url") or ""),
    )


_FFMPEG_DATE = re.compile(r"(?:^|-)(\d{8})$")
_RELEASE_NAME_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def ffmpeg_build_date(version: str | None) -> str | None:
    """``"N-129547-gf9808ae2ce-20261205"`` -> ``"20261205"``; ``None`` if no date suffix."""
    if not version:
        return None
    m = _FFMPEG_DATE.search(version.strip())
    return m.group(1) if m else None


def engine_latest_version(name: str, release: Mapping[str, Any]) -> str:
    """Comparable "latest" version string of an engine release.

    yt-dlp: tag (``2026.12.06``); deno: tag without ``v``; ffmpeg: build date ``YYYYMMDD``
    taken from the release name ``"Latest Auto-Build (2026-12-05 12:43)"`` or ``published_at``.
    """
    name = ENGINE_ALIASES.get(name, name)
    if name == "ffmpeg":
        for field in ("name", "published_at"):
            m = _RELEASE_NAME_DATE.search(str(release.get(field) or ""))
            if m:
                return "".join(m.groups())
        return ""
    return strip_v(str(release.get("tag_name") or ""))


def comparable_current(name: str, current: str | None) -> str | None:
    """Normalise the installed version for display/comparison (ffmpeg -> build date)."""
    if current is None:
        return None
    if ENGINE_ALIASES.get(name, name) == "ffmpeg":
        return ffmpeg_build_date(current) or current
    return current


def _parse_ymd(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except (TypeError, ValueError):
        return None


def ffmpeg_age_days(current: str | None, latest: str | None) -> int | None:
    """Days between the installed ffmpeg build and the latest one (``None`` if a date is unknown)."""
    cur = ffmpeg_build_date(current) if current else None
    if cur is None and current and re.fullmatch(r"\d{8}", current):
        cur = current
    d_cur, d_latest = _parse_ymd(cur or ""), _parse_ymd(latest or "")
    if d_cur is None or d_latest is None:
        return None
    return (d_latest - d_cur).days


def engine_update_available(name: str, current: str | None, latest: str | None, *, force: bool = False) -> bool:
    """True when *latest* should replace *current* (missing engine = always True).

    yt-dlp / deno: plain version comparison. ffmpeg (daily master builds): only when the installed
    build is >= :data:`FFMPEG_MIN_AGE_DAYS` older than *latest*; with ``force=True`` (the user
    explicitly asked to update) any newer build counts.
    """
    if not current:
        return True
    if not latest:
        return False
    if ENGINE_ALIASES.get(name, name) == "ffmpeg":
        if ffmpeg_build_date(current) is None and not re.fullmatch(r"\d{8}", current):
            return True  # not a dated master build (e.g. a release build): offer the switch
        age = ffmpeg_age_days(current, latest)
        if age is None:
            return False
        return age > 0 if force else age >= FFMPEG_MIN_AGE_DAYS
    return compare_versions(latest, current) > 0


def updates_available(result: Mapping[str, tuple[str | None, str]], *, force: bool = False) -> list[str]:
    """Names from a :func:`check_engine_updates` result that have an update."""
    return [n for n, (cur, latest) in result.items() if engine_update_available(n, cur, latest, force=force)]


# ---------------------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------------------


def _session() -> requests.Session:
    s = net.session()
    s.headers["Accept"] = "application/vnd.github+json"
    s.headers["X-GitHub-Api-Version"] = "2022-11-28"
    return s


def _request_error(exc: Exception, url: str) -> UpdateError:
    if isinstance(exc, requests.Timeout):
        return UpdateError(KEY_TIMEOUT, f"{url}: {exc}")
    return UpdateError(KEY_NETWORK, f"{url}: {exc}")


def _api_get(url: str, session: requests.Session | None = None, allow_404: bool = False) -> Any:
    """GET a GitHub API URL -> JSON. ``None`` on 404 when *allow_404*."""
    s = session or _session()
    try:
        r = s.get(url, timeout=net.DEFAULT_TIMEOUT)
    except requests.RequestException as exc:
        raise _request_error(exc, url) from exc
    if r.status_code == 404 and allow_404:
        return None
    if r.status_code == 429 or (r.status_code == 403 and r.headers.get("X-RateLimit-Remaining") == "0"):
        raise rate_limit_error(r.headers, url)
    if r.status_code >= 400:
        raise UpdateError(KEY_NETWORK, f"HTTP {r.status_code} for {url}: {r.text[:300]}")
    try:
        return r.json()
    except ValueError as exc:
        raise UpdateError(KEY_FAILED, f"invalid JSON from {url}: {exc}") from exc


def rate_limit_reset_time(headers: Mapping[str, str], now: float | None = None) -> str:
    """Local ``HH:MM`` when GitHub lifts the rate limit.

    ``X-RateLimit-Reset`` (epoch seconds) first, then ``Retry-After`` (seconds), else one hour from
    now (GitHub's primary limit window).
    """
    now = time.time() if now is None else now
    when: float | None = None
    try:
        when = float(headers.get("X-RateLimit-Reset") or "")
    except ValueError:
        try:
            when = now + float(headers.get("Retry-After") or "")
        except ValueError:
            when = None
    if when is None or when < now - 86400 or when > now + 7 * 86400:
        when = now + 3600
    return datetime.fromtimestamp(when).strftime("%H:%M")


def rate_limit_error(headers: Mapping[str, str], url: str = "") -> UpdateError:
    at = rate_limit_reset_time(headers)
    detail = (f"GitHub API rate limit exceeded for {url} (X-RateLimit-Reset={headers.get('X-RateLimit-Reset')!s}, "
              f"Retry-After={headers.get('Retry-After')!s}; resets ~{at} local); set GITHUB_TOKEN or retry later")
    return UpdateError(KEY_RATE_LIMITED, detail, {"time": at})


def _os_error(exc: OSError, what: str) -> UpdateError:
    if exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in (39, 112):  # disk full
        return UpdateError(KEY_DISK_FULL, f"{what}: {exc}")
    return UpdateError(KEY_FAILED, f"{what}: {exc}")


def _download(
    session: requests.Session,
    url: str,
    dest: Path,
    progress_cb: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    expected_size: int | None = None,
) -> str:
    """Stream *url* to *dest* (via ``<dest>.part``). Returns the SHA-256 hex digest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    sha = hashlib.sha256()
    done = 0
    last = 0.0
    try:
        with session.get(url, stream=True, timeout=net.DEFAULT_TIMEOUT, headers={"Accept": "application/octet-stream"}) as r:
            if r.status_code >= 400:
                raise UpdateError(KEY_NETWORK, f"HTTP {r.status_code} downloading {url}")
            total = int(expected_size or 0) or int(r.headers.get("Content-Length") or 0)
            if progress_cb:
                progress_cb(0, total)
            with open(part, "wb") as fh:
                for chunk in r.iter_content(CHUNK):
                    if cancel is not None and cancel.is_set():
                        raise UpdateError(KEY_CANCELLED, "cancelled by user")
                    if not chunk:
                        continue
                    fh.write(chunk)
                    sha.update(chunk)
                    done += len(chunk)
                    now = time.monotonic()
                    if progress_cb and (now - last >= PROGRESS_INTERVAL or done == total):
                        last = now
                        progress_cb(done, total)
        if expected_size and done != expected_size:
            raise UpdateError(KEY_NETWORK, f"incomplete download of {url}: {done} of {expected_size} bytes")
        if progress_cb:
            progress_cb(done, total or done)
        os.replace(part, dest)
    except requests.RequestException as exc:
        raise _request_error(exc, url) from exc
    except OSError as exc:
        raise _os_error(exc, f"writing {dest}") from exc
    finally:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
    return sha.hexdigest()


def _fetch_text(session: requests.Session, url: str) -> str:
    try:
        r = session.get(url, timeout=net.DEFAULT_TIMEOUT, headers={"Accept": "application/octet-stream"})
    except requests.RequestException as exc:
        raise _request_error(exc, url) from exc
    if r.status_code >= 400:
        raise UpdateError(KEY_NETWORK, f"HTTP {r.status_code} for {url}")
    return r.text


# ---------------------------------------------------------------------------------------
# App update
# ---------------------------------------------------------------------------------------


def check_app_update(current: str | None = None, session: requests.Session | None = None) -> ReleaseInfo | None:
    """Return the newer release, or ``None`` when up to date / no release / repo missing.

    Raises :class:`UpdateError` (``error.network`` / ``error.timeout`` / ``update.rate_limited`` / ``update.failed``)
    for real failures such as no connectivity or rate limiting.
    """
    current = current or app_version()
    url = f"{API}/{GITHUB_REPO}/releases/latest"
    data = _api_get(url, session=session, allow_404=True)
    if data is None:
        log.info("updater: no published release at %s (404) -> treating as up to date", GITHUB_REPO)
        return None
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    info = release_info_from_json(data)
    if info is None:
        log.warning("updater: release %s has no asset %s", data.get("tag_name"), app_asset_name(strip_v(str(data.get("tag_name") or ""))))
        return None
    if compare_versions(info.version, current) <= 0:
        log.info("updater: app up to date (current %s, latest %s)", current, info.version)
        return None
    log.info("updater: app update available %s -> %s", current, info.version)
    return info


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:  # locked (antivirus scan, still running): next cleanup_temp() retries
        log.info("updater: cannot delete %s: %s", path, exc)


def _cleanup_old_installers(folder: Path, keep: str) -> None:
    for p in folder.glob(f"{APP_ASSET_PREFIX}*.exe*"):
        if p.name != keep:
            _unlink_quietly(p)


_INSTALLER_FILE = re.compile(
    re.escape(APP_ASSET_PREFIX) + r"(?P<ver>.+?)\.exe(?P<suffix>\.sha256|\.part|\.sha256\.part)?$", re.IGNORECASE
)


def cleanup_temp(current_version: str | None = None) -> None:
    """Remove updater leftovers; call once at start-up (before any update runs). Never raises.

    In ``paths.temp_dir()``: every ``engine-*`` work folder (an interrupted engine update),
    every ``*.part`` download, and ``Multimedia-Auto-Tool-Setup-<ver>.exe`` (+ ``.sha256``) whose
    version is <= *current_version* (default: the running app's version) - i.e. installers that
    have already been applied. Newer installers are kept. Files that are locked are skipped.
    Also runs :func:`cleanup_stale_backups` on ``paths.bin_dir()`` (restores an engine whose
    swap was interrupted), and deletes ``proc-*`` private TEMP folders older than 12 h.
    """
    try:
        current = current_version or app_version()
        folder = paths.temp_dir()
        if folder.is_dir():
            for p in folder.glob("engine-*"):
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    _unlink_quietly(p)
            for p in folder.glob(f"{APP_ASSET_PREFIX}*"):
                m = _INSTALLER_FILE.match(p.name)
                if not m or not p.is_file():
                    continue
                partial = (m.group("suffix") or "").endswith(".part")
                if partial or compare_versions(m.group("ver"), current) <= 0:
                    _unlink_quietly(p)
        bin_dir = paths.bin_dir()
        if bin_dir.is_dir():
            cleanup_stale_backups(bin_dir)
        from mat.core import downloader  # noqa: PLC0415 - lazy: keep the updater importable on its own

        downloader.cleanup_stale_tmp()  # private TEMP folders of engine runs a crash left behind
    except Exception:  # noqa: BLE001 - housekeeping must never break start-up
        log.exception("updater: cleanup_temp failed")


def expected_app_sha256(info: ReleaseInfo, session: requests.Session) -> str:
    """SHA-256 the installer must have: the ``.sha256`` asset (preferred) or GitHub's ``digest``.

    Fail-closed: raises ``UpdateError("update.checksum_mismatch")`` when no checksum can be
    obtained - the ``.sha256`` asset is listed but cannot be fetched / parsed and the release has
    no ``digest``, or the release publishes neither. An unverified Setup.exe is never installed.
    """
    problems: list[str] = []
    if info.sha256_url:
        try:
            parsed = parse_sha256_text(_fetch_text(session, info.sha256_url), info.asset_name)
            if parsed:
                return parsed
            problems.append(f"{info.sha256_url} does not contain a SHA-256 for {info.asset_name}")
        except UpdateError as exc:
            problems.append(f"cannot fetch {info.sha256_url}: {exc.raw_log or exc.key}")
    if info.sha256:
        if problems:
            log.warning("updater: %s; using the GitHub digest instead", "; ".join(problems))
        return info.sha256
    if not problems:
        problems.append(f"release {info.tag} publishes no checksum (.sha256 asset or GitHub digest)")
    raise UpdateError(KEY_CHECKSUM, "refusing to install an unverified installer: " + "; ".join(problems))


def portable_marker_path() -> Path:
    """``<exe dir>/portable.txt`` (only meaningful in a frozen build)."""
    return Path(sys.executable).resolve().parent / PORTABLE_MARKER


def is_portable() -> bool:
    """True when running from the portable zip (frozen and ``portable.txt`` next to the exe).

    A portable copy must not download and run Setup.exe (that would create a second, installed
    copy); :func:`download_and_install_app` raises ``update.portable_hint`` instead and the UI
    opens :func:`release_page_url` in the browser. Running from source is never portable.
    """
    if not paths.is_frozen():
        return False
    try:
        return portable_marker_path().is_file()
    except OSError:
        return False


def release_page_url(info: ReleaseInfo | None = None) -> str:
    """Release page to open in the browser: the release's own page, else ``releases/latest``."""
    url = (info.html_url if info is not None else "") or ""
    return url if url.startswith("https://") else RELEASES_PAGE


def launch_installer(installer: Path, args: Sequence[str] = INSTALLER_ARGS) -> subprocess.Popen:
    """Start the installer detached from this process so it survives the app quitting."""
    kw: dict[str, Any] = {"close_fds": True, "cwd": str(installer.parent)}
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        proc = subprocess.Popen([str(installer), *args], **kw)  # noqa: S603 - path we just verified
    except OSError as exc:
        raise UpdateError(KEY_FAILED, f"cannot start installer {installer}: {exc}") from exc
    log.info("updater: installer started pid=%s %s %s", proc.pid, installer, " ".join(args))
    return proc


def download_and_install_app(
    info: ReleaseInfo,
    progress_cb: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    *,
    launch: bool = True,
    status_cb: Callable[[str], None] | None = None,
    session: requests.Session | None = None,
) -> Path:
    """Download the installer to ``paths.temp_dir()``, verify, and (if *launch*) start it.

    Returns the installer path. The caller quits the application right after.
    In a portable copy (:func:`is_portable`) nothing is downloaded: raises
    ``UpdateError("update.portable_hint", <release page URL>)`` so the UI opens the page instead.
    """
    if is_portable():
        url = release_page_url(info)
        log.info("updater: portable copy, not downloading Setup; release page %s", url)
        raise UpdateError(KEY_PORTABLE, url)
    s = session or _session()
    folder = paths.temp_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _os_error(exc, f"creating {folder}") from exc
    _cleanup_old_installers(folder, keep=info.asset_name)
    dest = folder / info.asset_name

    expected = expected_app_sha256(info, s)  # before downloading: no checksum -> no download
    try:
        if status_cb:
            status_cb(STATUS_DOWNLOADING)
        actual = _download(s, info.asset_url, dest, progress_cb, cancel, info.asset_size or None)

        if status_cb:
            status_cb(STATUS_VERIFYING)
        if actual.lower() != expected.lower():
            raise UpdateError(KEY_CHECKSUM, f"SHA-256 mismatch for {info.asset_name}: expected {expected}, got {actual}")
        if cancel is not None and cancel.is_set():
            raise UpdateError(KEY_CANCELLED, "cancelled by user")

        if launch:
            if status_cb:
                status_cb(STATUS_INSTALLING)
            launch_installer(dest)
    except BaseException:
        # Error / cancel: never leave a (possibly unverified) installer behind.
        _unlink_quietly(dest)
        raise
    return dest


# ---------------------------------------------------------------------------------------
# Engine update
# ---------------------------------------------------------------------------------------


def _canonical(name: str) -> str:
    name = ENGINE_ALIASES.get(name, name)
    if name not in ENGINE_SOURCES:
        raise ValueError(f"unknown engine {name!r}; expected one of {', '.join(ENGINE_SOURCES)}")
    return name


def _engine_release(name: str, session: requests.Session | None = None) -> dict:
    repo, endpoint, _ = ENGINE_SOURCES[_canonical(name)]
    data = _api_get(f"{API}/{repo}/{endpoint}", session=session)
    if not isinstance(data, dict):
        raise UpdateError(KEY_FAILED, f"unexpected response for {repo}")
    return data


def _engine_asset(name: str, release: Mapping[str, Any]) -> dict:
    asset_name = ENGINE_SOURCES[_canonical(name)][2]
    asset = find_asset(release, asset_name)
    if asset is None:
        have = ", ".join(a.get("name", "?") for a in release.get("assets") or [])
        raise UpdateError(KEY_FAILED, f"asset {asset_name!r} not found in {release.get('tag_name')}; have: {have}")
    return asset


def engine_latest(name: str, session: requests.Session | None = None) -> tuple[str, str, int]:
    """``(latest_version, asset_url, size)`` for an engine (see :func:`engine_latest_version`)."""
    rel = _engine_release(name, session)
    asset = _engine_asset(name, rel)
    return engine_latest_version(name, rel), asset["browser_download_url"], int(asset.get("size") or 0)


def versions_file() -> Path:
    """``bin/versions.json``: what the updater installed (asset, tag, sha256, date)."""
    return paths.bin_dir() / "versions.json"


def read_installed_versions() -> dict:
    try:
        data = json.loads(versions_file().read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_installed_record(name: str, record: dict) -> None:
    data = read_installed_versions()
    data[name] = record
    data["_updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    target = versions_file()
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
        os.replace(tmp, target)
    except OSError as exc:  # bookkeeping only - never fail an update for it
        log.warning("updater: cannot write %s: %s", target, exc)


def check_engine_updates(session: requests.Session | None = None) -> dict[str, tuple[str | None, str]]:
    """``{"yt-dlp"|"ffmpeg"|"deno": (current, latest)}``.

    ``current`` is ``None`` when the engine is missing. For ffmpeg both values are build
    dates ``YYYYMMDD``. Use :func:`engine_update_available` / :func:`updates_available`.
    """
    s = session or _session()
    installed = read_installed_versions()
    result: dict[str, tuple[str | None, str]] = {}
    for name in ENGINE_SOURCES:
        rel = _engine_release(name, s)
        latest = engine_latest_version(name, rel)
        current = comparable_current(name, engines.version(name))
        if name == "ffmpeg" and current:
            rec = installed.get(name) or {}
            digest = asset_digest(find_asset(rel, ENGINE_SOURCES[name][2]))
            if digest and rec.get("sha256") == digest:
                latest = current  # same asset we installed -> up to date whatever the dates say
        result[name] = (current, latest)
    log.info("updater: engines %s", result)
    return result


def verify_engine_binary(engine: str, exe: Path, timeout: float = VERIFY_TIMEOUT) -> str | None:
    """Run ``<exe> --version`` (``-version`` for ff*) and parse it; ``None`` if it does not run."""
    try:
        proc = subprocess.run(
            [str(exe), *VERSION_ARGS[engine]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **engines.popen_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("updater: %s does not run: %s", exe, exc)
        return None
    if proc.returncode != 0:
        log.warning("updater: %s exited %s: %s", exe, proc.returncode, (proc.stderr or "")[:300])
        return None
    return engines.parse_version_output(engine, (proc.stdout or "") + (proc.stderr or ""))


def stage_engine_files(name: str, archive: Path, staged: Path) -> dict[str, Path]:
    """Put the engine executables from the downloaded *archive* into *staged*; ``{exe: path}``."""
    name = _canonical(name)
    staged.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    members = ENGINE_FILES[name]
    if list(members.values()) == [None]:
        exe = next(iter(members))
        target = staged / exe
        shutil.move(str(archive), target)
        return {exe: target}
    try:
        with zipfile.ZipFile(archive) as zf:
            names = zf.namelist()
            for exe, suffix in members.items():
                assert suffix is not None
                match = [n for n in names if (n == suffix or n.endswith("/" + suffix.lstrip("/"))) and not n.endswith("/")]
                if not match:
                    raise UpdateError(KEY_FAILED, f"{suffix!r} not found inside {archive.name}")
                member = sorted(match, key=len)[0]
                target = staged / exe  # fixed name: no zip-slip possible
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, CHUNK)
                out[exe] = target
    except zipfile.BadZipFile as exc:
        raise UpdateError(KEY_FAILED, f"corrupt archive {archive.name}: {exc}") from exc
    except OSError as exc:
        raise _os_error(exc, f"extracting {archive.name}") from exc
    return out


def _move_into(src: Path, dst: Path) -> None:
    """Move *src* to *dst*; atomic rename when on the same volume, copy + rename otherwise."""
    if src.drive.lower() == dst.drive.lower():
        os.replace(src, dst)
        return
    tmp = dst.with_name(dst.name + ".new")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


_BACKUP_FILE = re.compile(r"^(?P<main>.+?)(?:\.(?P<stamp>\d+))?\.old$")


def cleanup_stale_backups(folder: Path | None = None) -> None:
    """Tidy ``*.old`` / ``*.new`` leftovers of an earlier swap in *folder* (default ``bin_dir``).

    ``<exe>.<stamp>.old`` is deleted only when ``<exe>`` exists; if the main file is missing
    (swap interrupted between the two renames) the newest backup is renamed back to ``<exe>``
    instead. ``*.new`` (half-finished cross-volume copy) is always deleted. Locked files are
    skipped and retried next time.
    """
    folder = folder or paths.bin_dir()
    olds: list[tuple[int, Path, Path]] = []
    for p in folder.glob("*.old"):
        m = _BACKUP_FILE.match(p.name)
        if m:
            olds.append((int(m.group("stamp") or 0), p, folder / m.group("main")))
    for _stamp, backup, main in sorted(olds, key=lambda x: x[0], reverse=True):  # newest first
        if not main.exists():
            try:
                os.replace(backup, main)
                log.warning("updater: restored %s from interrupted swap (%s)", main.name, backup.name)
                engines.invalidate_cache()
            except OSError as exc:
                log.error("updater: cannot restore %s from %s: %s", main, backup, exc)
            continue
        _unlink_quietly(backup)
    for p in folder.glob("*.new"):
        _unlink_quietly(p)


def replace_files_atomic(pairs: Mapping[Path, Path]) -> None:
    """Swap every ``src -> dst`` as one unit.

    For each pair: rename ``dst`` to ``dst.<ts>.old``, move ``src`` into ``dst``. If any step
    fails (typically ``PermissionError`` because the exe is open by another process), every
    pair already processed is rolled back and :class:`UpdateError` is raised
    (``update.engine_locked`` + ``{"name": ...}`` for locked files). Backups are deleted at the end; a backup
    that is still locked (old exe still running) is left for :func:`cleanup_stale_backups`.
    """
    stamp = f"{int(time.time() * 1000)}"
    backups: list[tuple[Path, Path]] = []  # (dst, backup)
    placed: list[Path] = []
    current_dst: Path | None = None
    try:
        for src, dst in pairs.items():
            current_dst = dst
            if dst.exists():
                backup = dst.with_name(f"{dst.name}.{stamp}.old")
                os.replace(dst, backup)
                backups.append((dst, backup))
            _move_into(src, dst)
            placed.append(dst)
    except OSError as exc:
        for dst in placed:
            try:
                dst.unlink()
            except OSError:
                log.error("updater: rollback cannot remove %s", dst)
        for dst, backup in reversed(backups):
            try:
                os.replace(backup, dst)
            except OSError:
                log.error("updater: rollback cannot restore %s from %s", dst, backup)
        if isinstance(exc, PermissionError):
            name = current_dst.name.removesuffix(".exe") if current_dst is not None else "?"
            raise UpdateError(
                KEY_LOCKED,
                f"{current_dst} is in use by another process (close running jobs / antivirus scan): {exc}",
                {"name": name},
            ) from exc
        raise _os_error(exc, f"replacing {current_dst}") from exc
    for _, backup in backups:
        try:
            backup.unlink()
        except OSError:
            log.info("updater: %s still locked, will be removed later", backup)


def update_engine(
    name: str,
    progress_cb: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    is_busy: Callable[[], bool] | None = None,
    session: requests.Session | None = None,
) -> str:
    """Download, verify and install the latest *name* (``ffprobe`` = ``ffmpeg``). Returns the new version.

    *is_busy* is asked right before the swap; ``True`` -> ``UpdateError("update.engines_busy")``
    and the installed engines are untouched.
    """
    name = _canonical(name)
    s = session or _session()
    rel = _engine_release(name, s)
    asset = _engine_asset(name, rel)

    tmp_root = paths.temp_dir()
    try:
        tmp_root.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=f"engine-{name}-", dir=tmp_root))
    except OSError as exc:
        raise _os_error(exc, f"creating temp folder in {tmp_root}") from exc
    try:
        archive = work / asset["name"]
        sha = _download(s, asset["browser_download_url"], archive, progress_cb, cancel, int(asset.get("size") or 0) or None)
        expected = asset_digest(asset)
        if expected and sha != expected:
            raise UpdateError(KEY_CHECKSUM, f"SHA-256 mismatch for {asset['name']}: expected {expected}, got {sha}")

        files = stage_engine_files(name, archive, work / "staged")
        if cancel is not None and cancel.is_set():
            raise UpdateError(KEY_CANCELLED, "cancelled by user")

        versions: dict[str, str] = {}
        for exe, path in files.items():
            engine = exe.removesuffix(".exe")
            v = verify_engine_binary(engine, path)
            if not v:
                raise UpdateError(KEY_VERIFY, f"downloaded {exe} does not run ({path})", {"name": engine})
            versions[engine] = v
        new_version = versions[name]

        if is_busy is not None and is_busy():
            raise UpdateError(KEY_BUSY, "download/convert jobs are running")
        if cancel is not None and cancel.is_set():
            raise UpdateError(KEY_CANCELLED, "cancelled by user")

        bin_dir = paths.bin_dir()
        try:
            bin_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise _os_error(exc, f"creating {bin_dir}") from exc
        cleanup_stale_backups(bin_dir)
        replace_files_atomic({path: bin_dir / exe for exe, path in files.items()})
        engines.invalidate_cache()

        _write_installed_record(
            name,
            {
                "repo": ENGINE_SOURCES[name][0],
                "tag": rel.get("tag_name"),
                "release_name": rel.get("name"),
                "published_at": rel.get("published_at"),
                "asset": asset["name"],
                "asset_url": asset["browser_download_url"],
                "sha256": sha,
                "files": list(files),
                "version": new_version,
                "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
        )
        log.info("updater: %s updated to %s", name, new_version)
        return new_version
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------------------
# Qt workers (move to a QThread; connect thread.started -> worker.run)
# ---------------------------------------------------------------------------------------


def _unexpected(exc: BaseException) -> tuple[str, str]:
    log.exception("updater: unexpected error")
    return KEY_FAILED, "".join(traceback.format_exception(exc)).strip()


class AppUpdateWorker(QObject):
    """Check for (``info=None``) or download & install (``info=ReleaseInfo``) an app update.

    Signals: ``checked(ReleaseInfo | None)`` (check mode only), ``progress(done, total)``
    bytes, ``status_changed(key)`` (``update.downloading|verifying|installing``),
    ``finished()`` on success only, ``failed(key, detail, params)`` on error. In install mode
    ``finished`` means the installer is running: the UI must quit the app now.
    Portable copy: install mode emits ``failed("update.portable_hint", url, {})`` without
    downloading; the UI shows the hint and opens *url* (better: check :func:`is_portable`
    first and call ``QDesktopServices.openUrl(release_page_url(info))`` directly).
    Connect ``thread.quit`` to both ``finished`` and ``failed``.
    """

    checked = Signal(object)
    progress = Signal(int, int)
    status_changed = Signal(str)
    finished = Signal()
    failed = Signal(str, str, object)  # (i18n key, raw log, placeholder params dict) - as mat.ui.workers

    def __init__(self, info: ReleaseInfo | None = None, current: str | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._info = info
        self._current = current
        self._cancel = threading.Event()
        self.installer_path: Path | None = None

    def cancel(self) -> None:
        """Thread-safe; aborts the download at the next chunk."""
        self._cancel.set()

    @Slot()
    def run(self) -> None:
        try:
            if self._info is None:
                self.checked.emit(check_app_update(self._current))
            else:
                self.installer_path = download_and_install_app(
                    self._info, self.progress.emit, self._cancel, status_cb=self.status_changed.emit
                )
        except UpdateError as exc:
            log.warning("updater: app update failed: %s", exc)
            self.failed.emit(exc.key, exc.raw_log, dict(exc.params))
            return
        except Exception as exc:  # noqa: BLE001 - never let an exception reach Qt
            self.failed.emit(*_unexpected(exc), {})
            return
        self.finished.emit()


class EngineUpdateWorker(QObject):
    """Check (``names=None``) or update the given engines one after another.

    Signals: ``checked(dict)`` = :func:`check_engine_updates` result (check mode),
    ``progress(name, done, total)``, ``engine_done(name, new_version)``, ``finished()``
    on success only, ``failed(key, detail, params)`` (stops at the first failing engine).
    *is_busy* should return ``DownloadQueue.is_busy() or ConvertQueue.is_busy()``.
    """

    checked = Signal(dict)
    progress = Signal(str, int, int)
    engine_done = Signal(str, str)
    finished = Signal()
    failed = Signal(str, str, object)  # (i18n key, raw log, placeholder params dict) - as mat.ui.workers

    def __init__(
        self,
        names: Sequence[str] | None = None,
        is_busy: Callable[[], bool] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._names = None if names is None else list(dict.fromkeys(ENGINE_ALIASES.get(n, n) for n in names))
        self._is_busy = is_busy
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @Slot()
    def run(self) -> None:
        current = ""
        try:
            if self._names is None:
                self.checked.emit(check_engine_updates())
            else:
                for name in self._names:
                    current = name
                    version = update_engine(
                        name,
                        lambda done, total, n=name: self.progress.emit(n, done, total),
                        self._cancel,
                        self._is_busy,
                    )
                    self.engine_done.emit(name, version)
        except UpdateError as exc:
            log.warning("updater: engine update failed (%s): %s", current or "check", exc)
            self.failed.emit(exc.key, f"{current}: {exc.raw_log}" if current else exc.raw_log, dict(exc.params))
            return
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(*_unexpected(exc), {})
            return
        self.finished.emit()
