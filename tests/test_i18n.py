import json
import re
from pathlib import Path

import pytest

from mat.core import i18n

PLACEHOLDER = re.compile(r"\{(\w+)\}")
PREFIXES = ("app.", "nav.", "common.", "download.", "convert.", "merge.", "settings.", "about.", "update.", "error.")


def _load(resources: Path, lang: str) -> dict[str, str]:
    data = json.loads((resources / "i18n" / f"{lang}.json").read_text("utf-8"))
    assert isinstance(data, dict)
    return data


def test_catalogs_have_identical_key_sets(resources: Path) -> None:
    en, vi = _load(resources, "en"), _load(resources, "vi")
    only_en = sorted(set(en) - set(vi))
    only_vi = sorted(set(vi) - set(en))
    assert not only_en and not only_vi, f"only in en: {only_en}\nonly in vi: {only_vi}"


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_no_empty_values_and_known_prefixes(resources: Path, lang: str) -> None:
    data = _load(resources, lang)
    assert data, "catalog is empty"
    empty = [k for k, v in data.items() if not isinstance(v, str) or not v.strip()]
    assert not empty, f"empty values: {empty}"
    bad_prefix = [k for k in data if not k.startswith(PREFIXES)]
    assert not bad_prefix, f"keys with unknown prefix: {bad_prefix}"


def test_placeholders_match_between_languages(resources: Path) -> None:
    en, vi = _load(resources, "en"), _load(resources, "vi")
    mismatched = [k for k in en if set(PLACEHOLDER.findall(en[k])) != set(PLACEHOLDER.findall(vi.get(k, "")))]
    assert not mismatched, f"placeholder mismatch: {mismatched}"


def test_tr_fallback_and_missing_key(resources: Path, caplog: pytest.LogCaptureFixture) -> None:
    t = i18n.Translator()
    t.load("vi", root=resources / "i18n")
    assert t.language == "vi"
    assert t.tr("nav.download") == "Tải xuống"
    assert t.tr("common.version", version="1.2.3") == "Phiên bản 1.2.3"
    with caplog.at_level("WARNING", logger="mat.i18n"):
        assert t.tr("does.not.exist") == "does.not.exist"
    assert "missing key" in caplog.text


def test_language_changed_signal(resources: Path) -> None:
    t = i18n.Translator()
    seen: list[str] = []
    t.languageChanged.connect(seen.append)
    t.load("en", root=resources / "i18n")
    t.load("vi", root=resources / "i18n")
    assert seen == ["en", "vi"]


def test_unsupported_language_falls_back_to_english(resources: Path) -> None:
    t = i18n.Translator()
    t.load("xx", root=resources / "i18n")
    assert t.language == "en"
    assert t.tr("nav.about") == "About"


@pytest.mark.parametrize(
    ("setting", "expected"),
    [("en", "en"), ("vi", "vi")],
)
def test_resolve_language_explicit(setting: str, expected: str) -> None:
    assert i18n.resolve_language(setting) == expected
