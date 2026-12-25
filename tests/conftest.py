"""Shared fixtures: isolate every test from the real user profile."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "src" / "mat" / "resources"
ENGINE_WORDS = re.compile(r"\b(engines?|ffmpeg|ffprobe|yt-dlp|deno)\b", re.I)


# ---- --require-engines: a release must not go out with tests left out because an engine is missing ----


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--require-engines", action="store_true",
                     help="stop without yt-dlp, ffmpeg, ffprobe and deno; a test skipped for want of one fails")


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("--require-engines"):
        from mat.core import engines

        missing = [name for name in engines.ENGINES if engines.find(name) is None]
        if missing:
            raise pytest.UsageError(f"--require-engines: not found: {', '.join(missing)}")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    report = yield
    if item.config.getoption("--require-engines") and report.skipped and not hasattr(report, "wasxfail"):
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
        if ENGINE_WORDS.search(reason):
            report.outcome = "failed"
            report.longrepr = f"--require-engines: {reason.removeprefix('Skipped: ')}"
    return report


# ---- fixtures ----------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MAT_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("MAT_BIN_DIR", raising=False)
    # Path.home(): the download page creates the default folder in Videos
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))


@pytest.fixture
def resources() -> Path:
    return RESOURCES
