"""Shared fixtures: isolate every test from the real user profile."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "src" / "mat" / "resources"


@pytest.fixture(autouse=True)
def _isolated_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MAT_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("MAT_BIN_DIR", raising=False)


@pytest.fixture
def resources() -> Path:
    return RESOURCES
