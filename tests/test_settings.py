import json
from pathlib import Path

from mat.core import paths, settings


def test_defaults_are_sane() -> None:
    s = settings.Settings()
    assert s.language == "auto" and s.theme == "auto"
    assert s.max_parallel_downloads == 2
    assert s.filename_template == "%(title).80s [%(id)s].%(ext)s"
    assert s.effective_output_dir() == paths.default_output_dir()


def test_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    s = settings.Settings(language="vi", theme="dark", max_parallel_downloads=4, output_dir=str(tmp_path))
    s.hw_caps_cache = {"h264_nvenc": True}
    assert settings.save(s, path)
    loaded = settings.load(path)
    assert loaded == s
    assert not path.with_suffix(".json.tmp").exists()


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    assert settings.load(tmp_path / "nope.json") == settings.Settings()


def test_corrupt_json_does_not_crash(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{ this is not json", "utf-8")
    assert settings.load(path) == settings.Settings()
    assert path.with_suffix(".json.corrupt").exists()


def test_wrong_types_and_unknown_keys_are_tolerated(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"language": "vi", "max_parallel_downloads": "two", "theme": "neon", "future_key": 1, "hw_accel": "yes"}),
        "utf-8",
    )
    s = settings.load(path)
    assert s.language == "vi"
    assert s.max_parallel_downloads == 2  # default kept
    assert s.theme == "auto"  # invalid enum -> default
    assert s.hw_accel is True


def test_non_object_json(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("[1, 2, 3]", "utf-8")
    assert settings.load(path) == settings.Settings()


def test_parallel_bounds_are_clamped() -> None:
    s = settings.Settings.from_dict({"max_parallel_downloads": 99, "max_parallel_converts": 0})
    assert s.max_parallel_downloads == 8
    assert s.max_parallel_converts == 1


def test_default_paths_use_env_overrides(tmp_path: Path) -> None:
    assert paths.settings_file() == tmp_path / "config" / "settings.json"
    assert paths.bin_dir() == tmp_path / "data" / "bin"
