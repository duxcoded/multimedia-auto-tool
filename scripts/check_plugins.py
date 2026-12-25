r"""Check the yt-dlp plugins inside a packed app: all files of the source tree, nothing else, and yt-dlp loads them.

    python scripts/check_plugins.py <app folder | portable zip> [--ytdlp yt-dlp.exe --deno deno.exe]

The plugins (``src/mat/resources/ytdlp_plugins``) are data for PyInstaller, so it does not notice when one is missing,
and yt-dlp skips a plugin it cannot import without stopping. With ``--ytdlp`` the engine is started with the plugin
folder of the packed app and the command line of the app. The link belongs to a site yt-dlp knows, so the page plugin
answers ``MATPICK dedicated`` before anything is asked: this needs no internet. Used by ``scripts/build.ps1``.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "mat" / "resources" / "ytdlp_plugins"
PACKED = "_internal/resources/ytdlp_plugins"  # below the folder of the exe
LINK = "https://www.youtube.com/watch?v=x"
ANSWER = "MATPICK dedicated"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_files(source: Path = SOURCE) -> dict[str, str]:
    """``{relative path with "/": SHA-256}`` of every plugin file, without the bytecode caches of Python."""
    return {p.relative_to(source).as_posix(): _digest(p.read_bytes()) for p in sorted(source.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"}


def packed_files(app: Path) -> dict[str, str]:
    """The same for *app*: the folder of the exe, or the portable zip (one top folder)."""
    if app.is_dir():
        folder = app / PACKED
        return {p.relative_to(folder).as_posix(): _digest(p.read_bytes()) for p in sorted(folder.rglob("*")) if p.is_file()}
    with zipfile.ZipFile(app) as zf:
        parts = {i: i.filename.split("/", 1)[-1] for i in zf.infolist() if not i.is_dir()}
        return {name.removeprefix(PACKED + "/"): _digest(zf.read(i)) for i, name in parts.items()
                if name.startswith(PACKED + "/")}


def problems(source: dict[str, str], packed: dict[str, str]) -> list[str]:
    """What is wrong with *packed* (empty = OK)."""
    if not source:
        return ["no plugin in the source tree"]
    return ([f"missing: {n}" for n in sorted(source.keys() - packed.keys())]
            + [f"not in the source tree: {n}" for n in sorted(packed.keys() - source.keys())]
            + [f"differs from the source tree: {n}" for n in sorted(source.keys() & packed.keys()) if source[n] != packed[n]])


def extractor_names(folder: Path) -> set[str]:
    """Extractor classes yt-dlp must list: those of the files it loads itself (not ``_*.py``)."""
    files = [p for p in folder.glob("*/yt_dlp_plugins/extractor/*.py") if not p.name.startswith("_")]
    return {n for p in files for n in re.findall(r"^class ([A-Z]\w*IE)\(", p.read_text("utf-8"), re.M)}


def load_problems(output: str, expected: set[str]) -> list[str]:
    """What the *output* of ``yt-dlp -v`` says about the plugins (empty = all loaded)."""
    line = re.search(r"^\[debug\] Extractor Plugins: (.+)$", output, re.M)
    loaded = {re.sub(r"\W.*", "", n.strip()) for n in line[1].split(",")} if line else set()
    found = [f"yt-dlp did not load {n}" for n in sorted(expected - loaded)]
    if ANSWER not in output:
        found.append(f"no {ANSWER!r} in the answer of the page plugin")
    return found


def check_loading(app: Path, ytdlp: Path, deno: Path) -> list[str]:
    """Start *ytdlp* like the app does, with the plugins of *app*."""
    sys.path.insert(0, str(ROOT / "src"))
    from mat.core import downloader

    folder = app / PACKED
    command = downloader.build_scan_args(LINK, downloader.new_run_code(), ytdlp=ytdlp, deno=deno, plugin_dir=folder)
    run = subprocess.run([command[0], "-v", *command[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, timeout=180, check=False)
    output = run.stdout.decode("utf-8", errors="replace").replace("\r", "")
    found = load_problems(output, extractor_names(folder))
    return [*found, "the output of yt-dlp:", output] if found else []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("app", type=Path)
    ap.add_argument("--ytdlp", type=Path)
    ap.add_argument("--deno", type=Path)
    args = ap.parse_args(argv)
    found = []
    if args.ytdlp:
        if not args.app.is_dir() or not args.deno:
            ap.error("--ytdlp needs --deno and an app folder")
        found += check_loading(args.app, args.ytdlp, args.deno)
    source = source_files()
    found += problems(source, packed_files(args.app))  # after the run: yt-dlp must leave nothing in the folder either
    for p in found:
        print(f"check_plugins: {p}", file=sys.stderr)
    if found:
        return 1
    print(f"check_plugins: {len(source)} files as in the source tree{', loaded by yt-dlp' if args.ytdlp else ''}: "
          f"{', '.join(n.rsplit('/', 1)[-1] for n in source)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
