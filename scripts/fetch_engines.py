"""Download the latest yt-dlp / ffmpeg / ffprobe / deno Windows binaries into build/engines/.

Usage:
    python scripts/fetch_engines.py [--dest DIR] [--force] [--only yt-dlp,ffmpeg,deno]

Sources (all GitHub Releases):
    yt-dlp  -> yt-dlp/yt-dlp         releases/latest        asset yt-dlp.exe
    ffmpeg  -> BtbN/FFmpeg-Builds    releases/tags/latest   asset ffmpeg-master-latest-win64-gpl.zip
               (ffmpeg.exe + ffprobe.exe are extracted from <root>/bin/ inside the zip)
    deno    -> denoland/deno         releases/latest        asset deno-x86_64-pc-windows-msvc.zip

NOTE: BtbN publishes a rolling release whose *tag* is literally "latest". The generic
``releases/latest`` endpoint would return a dated autobuild whose asset name does not
match, so we query ``releases/tags/latest`` explicitly.

Writes ``<dest>/versions.json`` describing what was downloaded. A ``GITHUB_TOKEN``
environment variable is used when present to avoid the 60 req/h anonymous limit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

# The script reuses the app's HTTP session factory so it behaves exactly like the in-app
# updater (OS trust store, retries, GITHUB_TOKEN). Make ``src/`` importable when run directly.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import requests  # noqa: E402

from mat.core import net  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DEST = REPO_ROOT / "build" / "engines"
API = "https://api.github.com/repos"
CHUNK = 1024 * 256


@dataclass(frozen=True)
class Source:
    name: str
    repo: str
    release_path: str  # "releases/latest" or "releases/tags/<tag>"
    asset: str
    outputs: tuple[str, ...]  # exe names produced in dest
    zip_members: dict[str, str] | None = None  # output exe -> suffix of member path inside zip


SOURCES: dict[str, Source] = {
    "yt-dlp": Source(
        name="yt-dlp",
        repo="yt-dlp/yt-dlp",
        release_path="releases/latest",
        asset="yt-dlp.exe",
        outputs=("yt-dlp.exe",),
    ),
    "ffmpeg": Source(
        name="ffmpeg",
        repo="BtbN/FFmpeg-Builds",
        release_path="releases/tags/latest",
        asset="ffmpeg-master-latest-win64-gpl.zip",
        outputs=("ffmpeg.exe", "ffprobe.exe"),
        zip_members={"ffmpeg.exe": "/bin/ffmpeg.exe", "ffprobe.exe": "/bin/ffprobe.exe"},
    ),
    "deno": Source(
        name="deno",
        repo="denoland/deno",
        release_path="releases/latest",
        asset="deno-x86_64-pc-windows-msvc.zip",
        outputs=("deno.exe",),
        zip_members={"deno.exe": "deno.exe"},
    ),
}


def _session() -> requests.Session:
    s = net.session(retries=3)
    s.headers["Accept"] = "application/vnd.github+json"
    return s


def _release(session: requests.Session, src: Source) -> dict:
    url = f"{API}/{src.repo}/{src.release_path}"
    last: Exception | None = None
    for attempt in range(1, 4):
        try:
            r = session.get(url, timeout=30)
            r.raise_for_status()
            return r.json()
        except requests.RequestException as exc:
            last = exc
            print(f"    attempt {attempt}/3 failed: {exc}")
            time.sleep(2 * attempt)
    raise SystemExit(f"cannot query {url}: {last}")


def _find_asset(release: dict, name: str) -> dict:
    for a in release.get("assets", []):
        if a.get("name") == name:
            return a
    names = ", ".join(a.get("name", "?") for a in release.get("assets", []))
    raise SystemExit(f"asset {name!r} not found in release {release.get('tag_name')}; have: {names}")


def _fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _download(session: requests.Session, url: str, dest: Path, expected_size: int | None) -> str:
    """Stream *url* into *dest*, printing progress. Returns the SHA-256 hex digest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    sha = hashlib.sha256()
    done = 0
    started = time.monotonic()
    last_print = 0.0
    with session.get(url, stream=True, timeout=60, headers={"Accept": "application/octet-stream"}) as r:
        r.raise_for_status()
        total = expected_size or int(r.headers.get("Content-Length") or 0)
        with open(tmp, "wb") as fh:
            for chunk in r.iter_content(CHUNK):
                if not chunk:
                    continue
                fh.write(chunk)
                sha.update(chunk)
                done += len(chunk)
                now = time.monotonic()
                if now - last_print >= 0.5 or done == total:
                    last_print = now
                    elapsed = max(now - started, 1e-6)
                    speed = done / elapsed
                    pct = f"{done / total * 100:5.1f}%" if total else "  ?  "
                    sys.stdout.write(f"\r    {pct}  {_fmt_size(done)} / {_fmt_size(total)}  {_fmt_size(speed)}/s   ")
                    sys.stdout.flush()
    sys.stdout.write("\n")
    tmp.replace(dest)
    return sha.hexdigest()


def _extract(zip_path: Path, members: dict[str, str], dest: Path) -> None:
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        for out_name, suffix in members.items():
            match = [n for n in names if n.endswith(suffix) and not n.endswith("/")]
            if not match:
                raise SystemExit(f"{suffix!r} not found inside {zip_path.name}")
            member = sorted(match, key=len)[0]
            target = dest / out_name
            with zf.open(member) as src_fh, open(target, "wb") as dst_fh:
                shutil.copyfileobj(src_fh, dst_fh, CHUNK)
            print(f"    extracted {member} -> {target.name} ({_fmt_size(target.stat().st_size)})")


def fetch(src: Source, dest: Path, force: bool, session: requests.Session) -> dict:
    present = all((dest / o).exists() for o in src.outputs)
    if present and not force:
        print(f"[{src.name}] already present ({', '.join(src.outputs)}), skipping (use --force to re-download)")
        return {"skipped": True}

    print(f"[{src.name}] querying {src.repo} {src.release_path} ...")
    rel = _release(session, src)
    asset = _find_asset(rel, src.asset)
    print(f"[{src.name}] {rel.get('tag_name')} published {rel.get('published_at')} -> {asset['name']} ({_fmt_size(asset.get('size', 0))})")

    info = {
        "repo": src.repo,
        "tag": rel.get("tag_name"),
        "release_name": rel.get("name"),
        "published_at": rel.get("published_at"),
        "asset": asset["name"],
        "asset_url": asset["browser_download_url"],
        "files": list(src.outputs),
    }

    if src.zip_members is None:
        target = dest / src.outputs[0]
        info["sha256"] = _download(session, asset["browser_download_url"], target, asset.get("size"))
    else:
        with tempfile.TemporaryDirectory(prefix="mat-engines-") as td:
            zip_path = Path(td) / asset["name"]
            info["sha256"] = _download(session, asset["browser_download_url"], zip_path, asset.get("size"))
            _extract(zip_path, src.zip_members, dest)
    return info


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST, help=f"output directory (default {DEFAULT_DEST})")
    ap.add_argument("--force", action="store_true", help="re-download even if files exist")
    ap.add_argument("--only", default="", help="comma-separated subset of: " + ",".join(SOURCES))
    args = ap.parse_args(argv)

    wanted = [n.strip() for n in args.only.split(",") if n.strip()] or list(SOURCES)
    unknown = [n for n in wanted if n not in SOURCES]
    if unknown:
        ap.error(f"unknown engine(s): {unknown}")

    dest: Path = args.dest
    dest.mkdir(parents=True, exist_ok=True)
    versions_path = dest / "versions.json"
    versions: dict = {}
    if versions_path.exists():
        try:
            versions = json.loads(versions_path.read_text("utf-8"))
        except (OSError, ValueError):
            versions = {}

    session = _session()
    for name in wanted:
        info = fetch(SOURCES[name], dest, args.force, session)
        if not info.get("skipped"):
            versions[name] = info

    versions["_generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    versions_path.write_text(json.dumps(versions, indent=2, ensure_ascii=False) + "\n", "utf-8")
    print(f"\nwrote {versions_path}")
    for n in wanted:
        for out in SOURCES[n].outputs:
            p = dest / out
            print(f"  {out:14s} {'OK  ' if p.exists() else 'MISSING'} {_fmt_size(p.stat().st_size) if p.exists() else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
