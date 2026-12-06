r"""Stage the ``licenses`` folder shipped next to the exe (Setup.exe and portable zip).

    python scripts/gen_notices.py --out <dir> [--engines build\engines] [--ffmpeg-source <tarball name>]

Copies ``installer/licenses`` to *out*, overwrites ``LICENSE`` with the repo-root one, and renders
``THIRD-PARTY-NOTICES.md``:

* ``{{app}}``, ``{{python}}`` and ``{{<distribution>}}`` placeholders get the versions of the
  interpreter running this script (the one PyInstaller bundles) - CI may use a newer 3.13.x;
* the ``<!-- ENGINE-VERSIONS ... -->`` marker plus the line after it become a table of the engines
  in *engines* (``versions.json`` written by ``fetch_engines.py``; ffmpeg's exact commit comes from
  ``ffmpeg -version``);
* ``--ffmpeg-source NAME`` (release builds, ``build.ps1 -WithFfmpegSource``) adds a note that the
  FFmpeg source tarball *NAME* is attached to the same GitHub Release (GPL-3.0 section 6).

Exit code 1 if a required file is missing or a placeholder is left. Run by ``scripts/build.ps1``.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mat.core import engines, updater  # noqa: E402

SOURCE = ROOT / "installer" / "licenses"
NOTICES = "THIRD-PARTY-NOTICES.md"
REQUIRED = (
    "LICENSE",
    "GPL-3.0.txt",
    "LGPL-3.0.txt",
    "yt-dlp-UNLICENSE.txt",
    "deno-MIT.txt",
    NOTICES,
)
DISTRIBUTIONS = (
    "PySide6", "shiboken6", "requests", "urllib3", "certifi", "idna",
    "charset-normalizer", "packaging", "pyinstaller",
)
MARKER = re.compile(r"^<!-- ENGINE-VERSIONS.*?-->\n[^\n]*\n", re.MULTILINE)
PLACEHOLDER = re.compile(r"\{\{[^}]+\}\}")
FFMPEG_COMMIT = re.compile(r"-g([0-9a-f]{7,40})(?:-|$)")


def runtime_versions() -> dict[str, str]:
    v = {"app": (ROOT / "VERSION").read_text("utf-8").strip(), "python": sys.version.split()[0]}
    for dist in DISTRIBUTIONS:
        try:
            v[dist] = metadata.version(dist)
        except metadata.PackageNotFoundError:
            v[dist] = "(not installed)"
    return v


def ffmpeg_version(engines_dir: Path) -> str | None:
    exe = engines_dir / engines.exe_name("ffmpeg")
    if not exe.is_file():
        return None
    try:
        proc = subprocess.run([str(exe), "-hide_banner", "-version"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60, **engines.popen_kwargs())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return engines.parse_version_output("ffmpeg", proc.stdout + proc.stderr)


def ffmpeg_source_note(asset: str, app_version: str) -> str:
    release = f"https://github.com/{updater.GITHUB_REPO}/releases/tag/v{app_version}"
    return (f"\n**FFmpeg source code (GPL-3.0):** the complete source of the exact FFmpeg commit above is attached "
            f"to the same GitHub Release as this program, as `{asset}` (+ `{asset}.sha256`): {release}\n")


def engine_table(engines_dir: Path | None, ffmpeg_source: str | None = None, app_version: str = "") -> str:
    data: dict = {}
    if engines_dir is not None and (engines_dir / "versions.json").is_file():
        data = json.loads((engines_dir / "versions.json").read_text("utf-8"))
    rows = ["| Engine | Version | Release / source |", "|---|---|---|"]
    for name in ("yt-dlp", "ffmpeg", "deno"):
        rec = data.get(name) or {}
        repo = updater.ENGINE_SOURCES[name][0]
        tag = str(rec.get("tag") or "")
        if name == "ffmpeg":
            ver = (ffmpeg_version(engines_dir) if engines_dir else None) or str(rec.get("release_name") or "unknown")
            m = FFMPEG_COMMIT.search(ver)
            src = f"https://github.com/FFmpeg/FFmpeg/commit/{m.group(1)}" if m else "https://github.com/FFmpeg/FFmpeg"
            rel = f"https://github.com/{repo}/releases/tag/{tag or 'latest'}"
            built = f" ({rec['release_name']})" if rec.get("release_name") else ""
            rows.append(f"| FFmpeg (`ffmpeg.exe`, `ffprobe.exe`) | `{ver}`{built} | source {src} - binaries {rel} |")
        else:
            ver = updater.strip_v(tag) if tag else "unknown"
            rel = f"https://github.com/{repo}/releases/tag/{tag}" if tag else f"https://github.com/{repo}/releases"
            rows.append(f"| {name} (`{name}.exe`) | `{ver}` | {rel} |")
    if not data:
        rows.append("")
        rows.append("(No `versions.json` found at build time: versions unknown.)")
    text = "\n".join(rows) + "\n"
    if ffmpeg_source:
        text += ffmpeg_source_note(ffmpeg_source, app_version)
    return text


def render(text: str, versions: dict[str, str], engines_dir: Path | None, ffmpeg_source: str | None = None) -> str:
    text = MARKER.sub(lambda _m: engine_table(engines_dir, ffmpeg_source, versions.get("app", "")), text, count=1)
    return PLACEHOLDER.sub(lambda m: versions.get(m.group(0)[2:-2], m.group(0)), text)


def stage(out: Path, engines_dir: Path | None, ffmpeg_source: str | None = None) -> list[str]:
    """Build *out*; returns a list of problems (empty = OK)."""
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(SOURCE, out)
    shutil.copy2(ROOT / "LICENSE", out / "LICENSE")
    notices = out / NOTICES
    rendered = render(notices.read_text("utf-8"), runtime_versions(), engines_dir, ffmpeg_source)
    notices.write_text(rendered, encoding="utf-8", newline="\n")
    problems = [f"missing {name}" for name in REQUIRED if not (out / name).is_file()]
    left = sorted(set(PLACEHOLDER.findall(rendered)))
    if left:
        problems.append(f"unresolved placeholders: {', '.join(left)}")
    if MARKER.search(rendered) or "ENGINE-VERSIONS" in rendered:
        problems.append("engine table not rendered")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--engines", type=Path, default=ROOT / "build" / "engines")
    ap.add_argument("--ffmpeg-source", default="", help="FFmpeg source tarball attached to the same Release")
    args = ap.parse_args(argv)
    problems = stage(args.out, args.engines if args.engines.is_dir() else None, args.ffmpeg_source or None)
    for p in problems:
        print(f"gen_notices: {p}", file=sys.stderr)
    if problems:
        return 1
    print(f"gen_notices: staged {sum(1 for _ in args.out.rglob('*') if _.is_file())} files in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
