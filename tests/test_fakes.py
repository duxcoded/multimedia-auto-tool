"""The fakes of the UI tests against the core: a UI test must not pass with something the core does not have."""

from __future__ import annotations

import dataclasses
import inspect
import json
from pathlib import Path

import pytest
from fakes import FakeBackend, fake_core
from PySide6.QtCore import QMetaMethod

from mat.core import converter, downloader, errors, hwaccel, i18n, merger, pagepick
from mat.ui import download_page
from mat.ui.widgets import job_row, pick_list


def signals(obj) -> set[str]:  # noqa: ANN001
    meta = obj.metaObject()
    methods = [meta.method(i) for i in range(meta.methodCount())]
    return {bytes(m.methodSignature().data()).decode() for m in methods
            if m.methodType() == QMetaMethod.MethodType.Signal}


def parameters(function) -> list[tuple]:  # noqa: ANN001
    return [(p.name, p.kind, p.default) for p in inspect.signature(function).parameters.values()]


def test_options_and_results_are_the_classes_of_the_core() -> None:
    core = {downloader: ("DownloadOptions", "MediaInfo", "DownloadError"), pagepick: ("PickInfo",),
            hwaccel: ("HwCaps",),
            converter: ("ConvertOptions", "FileInfo", "StreamInfo", "ConvertError")}
    for module, names in core.items():
        for name in names:
            assert getattr(fake_core, name) is getattr(module, name)
    backend = FakeBackend()
    for name, real in (("downloader", downloader), ("converter", converter), ("hwaccel", hwaccel)):
        for part, value in vars(backend.module(name)).items():
            if isinstance(value, type) and "Queue" not in part:
                assert value is getattr(real, part)


def test_probe_has_the_same_parameters() -> None:
    assert parameters(FakeBackend().module("downloader").probe) == parameters(downloader.probe)


@pytest.mark.parametrize(("fake", "real"), [
    (fake_core.FakeDownloadQueue, downloader.DownloadQueue), (fake_core.FakeConvertQueue, converter.ConvertQueue),
    (fake_core.FakeMergeQueue, merger.MergeQueue)], ids=["download", "convert", "merge"])
def test_queues_have_the_same_methods_and_signals(fake: type, real: type) -> None:
    a, b = fake(), real()
    assert signals(b) <= signals(a)
    for name in ("add", "cancel", "cancel_all", "retry", "remove", "job", "jobs", "is_busy", "running_count", "shutdown"):
        needed = [p for p in inspect.signature(getattr(b, name)).parameters if p != "kw"]
        assert [p for p in inspect.signature(getattr(a, name)).parameters][:len(needed)] == needed, name
    assert type(b.max_parallel) is type(a.max_parallel)


def test_jobs_have_what_the_rows_read() -> None:
    options = downloader.DownloadOptions(url="https://films.example/1")
    real, fake = downloader.DownloadJob("1", options), fake_core.FakeJob("1", options)
    assert signals(real) <= signals(fake)
    assert FakeBackend().download_queue().__class__ is fake_core.FakeDownloadQueue
    queue = fake_core.FakeDownloadQueue()
    assert queue.job(queue.add(options)).title == real.title == options.url
    for name in ("job_id", "options", "title", "state", "error_params", "conversion_failed"):
        assert hasattr(real, name) and hasattr(fake, name), name


def test_the_page_passes_on_all_that_finds_a_video_again() -> None:
    """A new field of the core must be thought about: the page hands on ``key`` and ``own_url`` only."""
    shown = {"kind", "title", "host", "file", "duration", "width", "height", "size", "live", "drm", "twin", "suspected",
             "image", "many", "count"}
    assert {f.name for f in dataclasses.fields(pagepick.PickInfo)} == {"key", "own_url", "first_pass"} | shown


def test_made_up_videos_are_ones_the_core_accepts() -> None:
    link = "https://films.example/1"
    for pick in (fake_core.make_pick(), fake_core.make_pick(12)):
        assert pick.kind in pagepick.KINDS and pagepick.source(link, pick.key, pick.own_url).items == "1"


def test_keys_that_the_page_knows_by_name() -> None:
    assert download_page.SCANNING == downloader.STATUS_SCANNING
    assert set(job_row.PARTIAL_NOTES) == {downloader.STATUS_PARTIAL, downloader.STATUS_PARTIAL_NOT_SCANNED}
    assert set(job_row.DONE_NOTES) == {*job_row.PARTIAL_NOTES, downloader.STATUS_DONE_NOT_SCANNED}
    assert download_page.NOTICE_ERRORS <= errors.ALL_KEYS
    locks = {pick_list.lock_key(fake_core.make_pick(**{name: True})) for name in ("drm", "live", "many", "twin")}
    needed = {*locks, *errors.PAGE_KEYS, *job_row.DONE_NOTES, download_page.SCANNING, pagepick.NOT_SCANNED}
    assert len(locks) == 4 and "" not in locks
    for file in (Path(i18n.__file__).parents[1] / "resources" / "i18n").glob("*.json"):
        assert needed <= set(json.loads(file.read_text("utf-8"))), file.name
