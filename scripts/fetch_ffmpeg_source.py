r"""Download the FFmpeg source tarball matching the bundled ``ffmpeg.exe`` (GPL-3.0 corresponding source).

    python scripts/fetch_ffmpeg_source.py --engines <dir with ffmpeg.exe> --out <dir>

1. ``ffmpeg -version`` -> ``N-129547-gf9808ae2ce-20261205`` -> commit ``f9808ae2ce``;
2. GitHub API resolves it to the full SHA (``repos/FFmpeg/FFmpeg/commits/<commit>``);
3. downloads ``https://github.com/FFmpeg/FFmpeg/archive/<full sha>.tar.gz`` to
   ``<out>/ffmpeg-source-<commit>.tar.gz`` (+ ``.sha256``), checks it is a gzip tarball whose top
   folder is ``FFmpeg-<full sha>/``. Other ``ffmpeg-source-*`` files in *out* are removed; an
   existing valid tarball for the same commit is reused.

All HTTP goes through ``mat.core.net.session()`` (it sends ``GITHUB_TOKEN`` when set, as in CI).
Exit code 1 on any failure. Used by ``scripts/build.ps1 -WithFfmpegSource`` (always in release.yml).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gen_notices import FFMPEG_COMMIT, ffmpeg_version  # noqa: E402
from mat.core import net, updater  # noqa: E402

API_COMMIT = "https://api.github.com/repos/FFmpeg/FFmpeg/commits/{commit}"
ARCHIVE = "https://github.com/FFmpeg/FFmpeg/archive/{sha}.tar.gz"
PREFIX = "ffmpeg-source-"


def asset_name(commit: str) -> str:
    return f"{PREFIX}{commit}.tar.gz"


def commit_from_version(version: str | None) -> str | None:
    m = FFMPEG_COMMIT.search(version or "")
    return m.group(1) if m else None


def _session():
    return net.session()  # OS trust store, retries, GITHUB_TOKEN bearer (CI)


def resolve_full_sha(session, commit: str) -> str:
    r = session.get(API_COMMIT.format(commit=commit), timeout=net.DEFAULT_TIMEOUT,
                    headers={"Accept": "application/vnd.github+json"})
    if r.status_code >= 400:
        raise SystemExit(f"cannot resolve FFmpeg commit {commit}: HTTP {r.status_code}")
    sha = str((r.json() or {}).get("sha") or "")
    if len(sha) != 40 or not sha.startswith(commit):
        raise SystemExit(f"unexpected answer resolving FFmpeg commit {commit}: {sha!r}")
    return sha


def check_tarball(path: Path, full_sha: str) -> None:
    try:
        with tarfile.open(path, "r:gz") as tf:
            first = tf.next()
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise SystemExit(f"{path.name} is not a valid .tar.gz: {exc}") from exc
    top = (first.name if first else "").split("/")[0]
    if top != f"FFmpeg-{full_sha}":
        raise SystemExit(f"{path.name}: unexpected top folder {top!r} (want FFmpeg-{full_sha})")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(engines_dir: Path, out: Path, session=None) -> Path:
    version = ffmpeg_version(engines_dir)
    commit = commit_from_version(version)
    if not commit:
        raise SystemExit(f"cannot find the FFmpeg commit in {engines_dir} (ffmpeg -version: {version!r})")
    out.mkdir(parents=True, exist_ok=True)
    dest = out / asset_name(commit)
    for p in out.glob(f"{PREFIX}*"):
        if p.name not in (dest.name, dest.name + ".sha256"):
            p.unlink()
    s = session or _session()
    full = resolve_full_sha(s, commit)
    if dest.is_file():
        try:
            check_tarball(dest, full)
            print(f"fetch_ffmpeg_source: reusing {dest}")
        except SystemExit:
            dest.unlink()
    if not dest.is_file():
        try:
            updater._download(s, ARCHIVE.format(sha=full), dest)
        except updater.UpdateError as exc:
            raise SystemExit(f"downloading FFmpeg source failed: {exc}") from exc
        check_tarball(dest, full)
    digest = sha256_of(dest)
    dest.with_name(dest.name + ".sha256").write_text(f"{digest}  {dest.name}\n", encoding="ascii", newline="\n")
    print(f"fetch_ffmpeg_source: {dest} ({dest.stat().st_size / 1e6:.1f} MB) = FFmpeg {full} for ffmpeg {version}")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--engines", type=Path, default=ROOT / "build" / "engines")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    fetch(args.engines, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
