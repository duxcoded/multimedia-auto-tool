r"""Zip the portable folder with POSIX ("/") entry names.

    python scripts/make_portable_zip.py <folder> <zip> [--require rel/path ...]

Every file under *folder* is stored as ``<folder name>/<relative path with "/">`` (ZIP APPNOTE
4.4.17: forward slashes only). Windows PowerShell 5.1's ``Compress-Archive`` /
``ZipFile.CreateFromDirectory`` (.NET Framework) write ``\`` instead, which some unzip tools turn
into file names containing backslashes. After writing, the archive is re-read and the script fails
(exit 1) if any entry contains ``\`` or a ``--require`` path (relative to the top folder) is missing.
Used by ``scripts/build.ps1``.
"""

from __future__ import annotations

import argparse
import os
import sys
import zipfile
from pathlib import Path


def make_zip(folder: Path, dest: Path, compresslevel: int = 6) -> int:
    """Write *dest*; returns the number of files stored."""
    folder = folder.resolve()
    top = folder.name
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    tmp = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compresslevel,
                             allowZip64=True) as zf:
            for p in files:
                arc = top + "/" + p.relative_to(folder).as_posix()
                zf.write(p, arc)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return len(files)


def check_zip(dest: Path, require: list[str]) -> list[str]:
    """Problems found in *dest* (empty = OK)."""
    with zipfile.ZipFile(dest) as zf:
        # orig_filename = name as stored: on Windows zipfile turns "\\" into "/" in .filename /
        # namelist() (and in "python -m zipfile -l"), which would hide the problem.
        raw = [i.orig_filename for i in zf.infolist()]
        names = zf.namelist()
        bad = zf.testzip()
    problems = [f"entry with backslash: {n}" for n in raw if "\\" in n][:10]
    if bad:
        problems.append(f"corrupt entry: {bad}")
    tops = {n.split("/", 1)[0] for n in names}
    if len(tops) != 1:
        problems.append(f"expected one top folder, found {sorted(tops)}")
    top = next(iter(tops), "")
    have = set(names)
    problems += [f"missing {top}/{r}" for r in require if f"{top}/{r}" not in have]
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder", type=Path)
    ap.add_argument("zip", type=Path)
    ap.add_argument("--require", nargs="*", default=[], help="paths (relative to the top folder) that must exist")
    args = ap.parse_args(argv)
    if not args.folder.is_dir():
        print(f"make_portable_zip: {args.folder} is not a folder", file=sys.stderr)
        return 1
    n = make_zip(args.folder, args.zip)
    problems = check_zip(args.zip, args.require)
    for p in problems:
        print(f"make_portable_zip: {p}", file=sys.stderr)
    if problems:
        return 1
    print(f"make_portable_zip: {n} files -> {args.zip} ({args.zip.stat().st_size / 1e6:.1f} MB), entry names use '/'")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
