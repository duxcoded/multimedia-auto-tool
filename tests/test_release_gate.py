"""No release without the update test: scripts/test_upgrade.ps1 runs in release.yml before anything is published."""

from __future__ import annotations

import re
from pathlib import Path

from mat.core import updater

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/release.yml").read_text("utf-8")
SCRIPT = (ROOT / "scripts/test_upgrade.ps1").read_bytes()


def _steps() -> list[str]:
    return re.split(r"\n      - ", WORKFLOW.split("\n    steps:\n", 1)[1])


def _index(text: str) -> int:
    found = [i for i, step in enumerate(_steps()) if text in step]
    assert len(found) == 1, f"{text!r} is in steps {found}"
    return found[0]


def test_update_test_runs_between_build_and_publication() -> None:
    test = _index("test_upgrade.ps1 `")
    assert _index("scripts/build.ps1 -ISCC") < test < _index("gh release create")
    step = _steps()[test]
    assert "shell: powershell " in step  # the script is written for 5.1
    assert "$LASTEXITCODE -ne 0) { throw" in step
    assert "continue-on-error" not in WORKFLOW
    assert not re.search(r"^\s*if:", step, re.M)


def test_published_setup_is_pinned_by_checksum() -> None:
    assert re.search(r'^      UPDATE_FROM: "\d+\.\d+\.\d+"', WORKFLOW, re.M)
    assert re.search(r"^      UPDATE_FROM_SHA256: [0-9a-f]{64}$", WORKFLOW, re.M)
    assert "-OldSha256 $env:UPDATE_FROM_SHA256" in WORKFLOW


def test_script_uses_the_command_of_the_updater() -> None:
    text = SCRIPT.decode("ascii")  # Windows PowerShell 5.1 reads a file without BOM as ANSI
    args = re.search(r"^\$UpdateArgs = @?\(?(.+?)\)?$", text, re.M)
    assert args
    assert tuple(re.findall(r'"([^"]+)"', args[1])) == updater.INSTALLER_ARGS


def test_script_refuses_to_run_on_a_normal_pc() -> None:
    text = SCRIPT.decode("ascii")
    guard = text.index("Refusing to run")
    assert guard < text.index("[Diagnostics.Process]::Start(")
    assert guard < text.index("Remove-Item")
