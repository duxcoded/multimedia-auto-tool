"""The app is shown as "Download"; everything that installed copies, user data and updates rely on keeps its old name."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from fakes import FakeBackend
from mat import app as mat_app
from mat.core import downloader, i18n, net, paths, settings, updater
from mat.ui.backend import set_backend

ROOT = Path(__file__).resolve().parents[1]
NAME = "Download"
OLD_NAME = "Multimedia Auto Tool"
_QAPP = QApplication.instance() or QApplication(["pytest"])


def _read(rel: str) -> str:
    return (ROOT / rel).read_text("utf-8-sig")


@pytest.fixture(scope="module")
def iss() -> str:
    """setup.iss without comment lines, the #define texts filled in."""
    text = "\n".join(line for line in _read("installer/setup.iss").splitlines() if not line.startswith(";"))
    for key, value in re.findall(r'^#define (\w+) "([^"]*)"$', text, re.M):
        text = text.replace("{#" + key + "}", value)
    return text


# ---- display name ------------------------------------------------------------------
@pytest.fixture
def win() -> Iterator:
    set_backend(FakeBackend())
    mat_app.create_app(["pytest"])
    settings.current().check_updates_on_start = False
    from mat.ui.main_window import MainWindow

    w = MainWindow()
    w.show()
    yield w
    w.close()
    w.deleteLater()
    i18n.translator().load("en")
    set_backend(None)


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_window_shows_the_new_name(win, lang: str) -> None:  # noqa: ANN001
    i18n.translator().load(lang)
    assert win.windowTitle() == win.app_title.text() == win.about_page.app_name.text() == NAME
    assert QApplication.applicationDisplayName() == paths.APP_NAME == NAME
    # the page and the app must not look like the same thing in the sidebar
    assert win.nav.item(0).text() == {"en": "Downloads", "vi": "Tải xuống"}[lang]


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_old_name_is_gone_from_the_texts(resources: Path, lang: str) -> None:
    catalog = json.loads((resources / "i18n" / f"{lang}.json").read_text("utf-8"))
    assert [k for k, v in catalog.items() if OLD_NAME in v] == []


def test_display_name_in_exe_setup_and_release(iss: str) -> None:
    spec = _read("installer/mat.spec")
    assert re.search(rf'^APP_NAME = "{NAME}"', spec, re.M)
    assert 'StringStruct("FileDescription", APP_NAME)' in spec and 'StringStruct("ProductName", APP_NAME)' in spec
    for line in (f"AppName={NAME}", f"AppVerName={NAME} {{#AppVersion}}", f"UninstallDisplayName={NAME}",
                 f"VersionInfoProductName={NAME}", f"VersionInfoDescription={NAME} Setup"):
        assert line in iss.splitlines()
    assert f'--title "{NAME} ({OLD_NAME}) $env:VERSION"' in _read(".github/workflows/release.yml")


def test_setup_replaces_the_old_shortcuts(iss: str) -> None:
    for folder in ("autoprograms", "autodesktop"):
        assert f"KeepOneShortcut(ExpandConstant('{{{folder}}}'), AppExe);" in iss
        assert f"RemoveOurShortcuts(ExpandConstant('{{{folder}}}'), AppExe, '', True);" in iss  # uninstaller
    assert f"0: Result := '{NAME}';" in iss and f"1: Result := '{NAME} (dunx)';" in iss
    assert f"Result := '{OLD_NAME}';" in iss
    icons = re.search(r"^\[Icons\]\n(.+?)^\[", iss, re.M | re.S)
    assert icons
    lines = icons[1].strip().splitlines()
    assert len(lines) == 2 and all(r'Filename: "{app}\MultimediaAutoTool.exe"' in line for line in lines)
    # the uninstaller checks the target itself; without the flag it would delete a foreign file of that name
    assert all("Flags: uninsneveruninstall;" in line for line in lines)
    assert lines[0].endswith("Check: WantStartMenuIcon") and lines[1].endswith("Check: WantDesktopIcon")


# ---- identifiers that must never change -------------------------------------------------
def test_user_folders_keep_their_names(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for var in ("MAT_DATA_DIR", "MAT_CONFIG_DIR", "MAT_BIN_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert paths.data_dir() == tmp_path / "Local" / "MultimediaAutoTool"
    assert paths.bin_dir() == tmp_path / "Local" / "MultimediaAutoTool" / "bin"
    assert paths.log_file() == tmp_path / "Local" / "MultimediaAutoTool" / "logs" / "app.log"
    assert paths.settings_file() == tmp_path / "Roaming" / "MultimediaAutoTool" / "settings.json"
    videos = Path.home() / "Videos" / OLD_NAME
    assert paths.default_output_dir() == videos == downloader.DownloadOptions(url="https://example.com").output_dir


def test_updater_keeps_looking_for_the_same_files() -> None:
    assert updater.GITHUB_REPO == "duxcoded/multimedia-auto-tool"
    assert updater.app_asset_name("1.0.4") == "Multimedia-Auto-Tool-Setup-1.0.4.exe"
    assert updater.PORTABLE_MARKER == "portable.txt"
    assert updater.INSTALLER_ARGS == ("/SILENT", "/SUPPRESSMSGBOXES", "/CLOSEAPPLICATIONS", "/NORESTART", "/RELAUNCH")
    assert net.USER_AGENT.startswith("MultimediaAutoTool/")


def test_setup_keeps_its_identity(iss: str) -> None:
    for line in ("AppId={{B1179B64-22A0-4702-B6F5-065888F4015D}",
                 rf"DefaultDirName={{localappdata}}\Programs\{OLD_NAME}", "UsePreviousAppDir=yes",
                 "OutputBaseFilename=Multimedia-Auto-Tool-Setup-{#AppVersion}",
                 r"UninstallDisplayIcon={app}\MultimediaAutoTool.exe"):
        assert line in iss.splitlines()
    assert '#define AppDataFolder "MultimediaAutoTool"' in iss
    assert "'/RELAUNCH'" in iss and "'/PURGE'" in iss


def test_build_keeps_file_and_folder_names() -> None:
    assert re.search(r'^EXE_NAME = "MultimediaAutoTool"', _read("installer/mat.spec"), re.M)
    build = _read("scripts/build.ps1")
    assert '$SetupName = "Multimedia-Auto-Tool-Setup-$Version.exe"' in build
    assert '$ZipName = "Multimedia-Auto-Tool-$Version-portable.zip"' in build
    assert re.search(r'^\$AppFolder = "MultimediaAutoTool"', build, re.M)
    assert re.search(rf'^\$PortableFolder = "{OLD_NAME}"', build, re.M)
    assert '"Multimedia-Auto-Tool-*"' in _read(".github/workflows/release.yml")
