import re
from pathlib import Path

import pytest

from mat.core import theme

VAR_TOKEN = re.compile(r"@[A-Za-z_][\w-]*")


def test_parse_variables() -> None:
    variables, rest = theme.parse_variables("@bg: #fff;\n@fg : rgb(1, 2, 3) ;\nQWidget { color: @fg; }\n")
    assert variables == {"bg": "#fff", "fg": "rgb(1, 2, 3)"}
    assert "@bg:" not in rest and "QWidget" in rest


def test_substitute_unknown_variable_is_kept_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="mat.theme"):
        out = theme.substitute("a: @known; b: @unknown;", {"known": "1"})
    assert out == "a: 1; b: @unknown;"
    assert "unknown variable" in caplog.text


@pytest.mark.parametrize("effective", ["light", "dark"])
def test_build_stylesheet_has_no_unresolved_tokens(resources: Path, effective: str) -> None:
    sheet, variables = theme.build_stylesheet(effective, resources / "styles")
    assert len(variables) >= 20
    assert "accent" in variables and "sidebar_bg" in variables
    leftovers = sorted(set(VAR_TOKEN.findall(sheet)))
    assert not leftovers, f"unresolved: {leftovers}"
    assert "QPushButton" in sheet and "#navList" in sheet


def test_light_and_dark_define_same_variables(resources: Path) -> None:
    light, _ = theme.parse_variables((resources / "styles" / "light.qss").read_text("utf-8"))
    dark, _ = theme.parse_variables((resources / "styles" / "dark.qss").read_text("utf-8"))
    assert set(light) == set(dark), set(light) ^ set(dark)
