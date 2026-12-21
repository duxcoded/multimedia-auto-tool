"""Fake core services for UI tests and ``scripts/screenshot_ui.py`` (no engines, no network)."""

from .fake_core import (
    FakeBackend,
    FakeConvertQueue,
    FakeDownloadQueue,
    FakeJob,
    FakeMergeQueue,
    FakeUpdater,
    make_file_info,
    make_info,
    make_media_info,
)

__all__ = [
    "FakeBackend",
    "FakeConvertQueue",
    "FakeDownloadQueue",
    "FakeJob",
    "FakeMergeQueue",
    "FakeUpdater",
    "make_file_info",
    "make_info",
    "make_media_info",
]
