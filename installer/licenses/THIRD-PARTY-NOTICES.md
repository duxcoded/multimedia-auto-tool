# Multimedia Auto Tool {{app}} - Third-party notices

Multimedia Auto Tool is © 2026 dunx and released under the MIT License (`LICENSE`).
It ships with, or downloads on request, the third-party components listed below. Each component
stays under its own license; the full license texts are in this `licenses` folder.

## 1. Application runtime (inside `_internal\`)

| Component | Version | License | License file | Source code |
|---|---|---|---|---|
| Python (CPython runtime) | {{python}} | PSF-2.0 (and the licenses of its bundled parts, listed in the file) | `python\Python-LICENSE.txt` | https://github.com/python/cpython/tree/v{{python}} - https://www.python.org/downloads/source/ |
| Qt for Python: PySide6, Shiboken6 | {{PySide6}} | LGPL-3.0-only | `LGPL-3.0.txt` (+ `GPL-3.0.txt`, which the LGPL builds on) | https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v{{PySide6}} - https://download.qt.io/official_releases/QtForPython/ |
| Qt 6 libraries (Qt6Core, Qt6Gui, Qt6Widgets, Qt6Svg, Qt6Network, ...) | {{PySide6}} | LGPL-3.0-only; Qt's own third-party parts: https://doc.qt.io/qt-6/licenses-used-in-qt.html | `LGPL-3.0.txt`, `GPL-3.0.txt` | https://download.qt.io/official_releases/qt/ - https://code.qt.io/ |
| requests | {{requests}} | Apache-2.0 | `python\requests-LICENSE.txt`, `python\requests-NOTICE.txt` | https://github.com/psf/requests |
| urllib3 | {{urllib3}} | MIT | `python\urllib3-LICENSE.txt` | https://github.com/urllib3/urllib3 |
| certifi (CA bundle) | {{certifi}} | MPL-2.0 | `python\certifi-LICENSE.txt` | https://github.com/certifi/python-certifi |
| idna | {{idna}} | BSD-3-Clause | `python\idna-LICENSE.md` | https://github.com/kjd/idna |
| charset-normalizer | {{charset-normalizer}} | MIT | `python\charset_normalizer-LICENSE.txt` | https://github.com/jawah/charset_normalizer |
| packaging | {{packaging}} | Apache-2.0 OR BSD-2-Clause | `python\packaging-LICENSE*.txt` | https://github.com/pypa/packaging |
| PyInstaller bootloader | {{pyinstaller}} | GPL-2.0-or-later with the Bootloader Exception (allows distributing the built program under any license) | `python\PyInstaller-COPYING.txt` | https://github.com/pyinstaller/pyinstaller |

Qt / PySide6 are linked dynamically: the Qt DLLs and PySide6 modules are separate files in
`_internal\PySide6\` and `_internal\shiboken6\`, which you may replace with your own build of the same
version (LGPL-3.0 section 4). Multimedia Auto Tool itself is open source:
https://github.com/duxcoded/multimedia-auto-tool

## 2. Engines (separate programs, run as external processes)

The engines live in `%LOCALAPPDATA%\MultimediaAutoTool\bin\` (installed copy) or in the `engines\`
folder next to the program (portable zip). They are independent programs started as subprocesses;
they are not linked into Multimedia Auto Tool. The in-app updater may replace them with newer builds
from the same projects, under the same licenses.

| Component | Files | License | License file | Source code / binaries |
|---|---|---|---|---|
| yt-dlp | `yt-dlp.exe` | The Unlicense (public domain); the exe bundles Python and libraries under their own licenses: https://github.com/yt-dlp/yt-dlp/blob/master/THIRD_PARTY_LICENSES.txt | `yt-dlp-UNLICENSE.txt` | https://github.com/yt-dlp/yt-dlp - releases: https://github.com/yt-dlp/yt-dlp/releases |
| FFmpeg (gpl build) | `ffmpeg.exe`, `ffprobe.exe` | GPL-3.0-or-later (built with `--enable-gpl --enable-version3`; includes GPL/LGPL libraries such as x264, x265, libvpx, dav1d, SVT-AV1, libass) | `GPL-3.0.txt` | FFmpeg source: https://github.com/FFmpeg/FFmpeg - https://ffmpeg.org/download.html#get-sources. Build scripts (all bundled libraries and their versions) and binaries: FFmpeg-Builds (formerly BtbN/FFmpeg-Builds) https://github.com/FFmpeg-Builds/FFmpeg-Builds - release: https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/latest |
| Deno | `deno.exe` | MIT (embeds V8, BSD-3-Clause, and Rust crates under their own licenses) | `deno-MIT.txt` | https://github.com/denoland/deno - releases: https://github.com/denoland/deno/releases |

The FFmpeg version string (`ffmpeg -version`, for example `N-129547-gf9808ae2ce-20261205`) names the
exact FFmpeg commit after `-g`: https://github.com/FFmpeg/FFmpeg/commit/f9808ae2ce. If a source link
no longer works, ask for the corresponding source at
https://github.com/duxcoded/multimedia-auto-tool/issues.

## 3. Engine builds shipped with this release

<!-- ENGINE-VERSIONS: replaced by scripts/gen_notices.py at build time -->
(Filled in at build time from `build\engines\versions.json`.)
