"""No release without the tests: all of them in release.yml, then scripts/test_upgrade.ps1 before anything is published."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from packaging.version import Version

from mat.core import engines, updater

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/release.yml").read_text("utf-8")
SCRIPT = (ROOT / "scripts/test_upgrade.ps1").read_bytes()


def _jobs() -> dict[str, str]:
    parts = re.split(r"^  ([a-z-]+):\n", WORKFLOW.split("\njobs:\n", 1)[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _steps(job: str) -> list[str]:
    return re.split(r"\n      - ", _jobs()[job].split("\n    steps:", 1)[1])


def _index(job: str, text: str) -> int:
    found = [i for i, step in enumerate(_steps(job)) if text in step]
    assert len(found) == 1, f"{text!r} is in steps {found}"
    return found[0]


# ---- the order: build and test, update test, publication ---------------------------------------------


def test_update_test_runs_between_build_and_publication() -> None:
    jobs = _jobs()
    assert list(jobs) == ["build", "update-test", "publish"]
    assert re.search(r"^    needs: build$", jobs["update-test"], re.M)
    assert re.search(r"^    needs: \[build, update-test\]$", jobs["publish"], re.M)
    # a condition with always() or failure() would publish in spite of a failed job
    assert re.findall(r"^    if: (.+)$", WORKFLOW, re.M) == ["startsWith(github.ref, 'refs/tags/v')"]
    assert "continue-on-error" not in WORKFLOW
    assert WORKFLOW.count("gh release create") == 1 and "gh release create" in jobs["publish"]
    assert _index("build", "pytest") < _index("build", "scripts/build.ps1 -ISCC") < _index("build", "dist/Multimedia-Auto-Tool-*")


def test_update_test_can_stop_the_release() -> None:
    step = _steps("update-test")[_index("update-test", "test_upgrade.ps1 `")]
    assert "shell: powershell " in step  # the script is written for 5.1
    assert "$LASTEXITCODE -ne 0) { throw" in step
    assert not re.search(r"^\s*if:", step, re.M)
    assert '-OldSha256 "${{ matrix.sha256 }}"' in step
    assert '-NewSetup "dist\\Multimedia-Auto-Tool-Setup-$env:VERSION.exe"' in step


def test_update_starts_from_the_old_name_and_from_the_last_release() -> None:
    old = re.findall(r'^          - from: "(\d+\.\d+\.\d+)"\n            sha256: "[0-9a-f]{64}"$', WORKFLOW, re.M)
    assert len(old) == WORKFLOW.count("- from:") == len(set(old))
    assert "1.0.3" in old  # last version named "Multimedia Auto Tool"
    current = Version((ROOT / "VERSION").read_text("utf-8").strip())
    released = [Version(v) for v in re.findall(r"^## \[(\d\S*)\]", (ROOT / "CHANGELOG.md").read_text("utf-8"), re.M)]
    before = max(v for v in released if v < current)
    assert max(map(Version, old)) >= before, f"add {before} to the update test in release.yml"


# ---- --require-engines (conftest.py) -----------------------------------------------------------------


def test_release_runs_every_test() -> None:
    step = _steps("build")[_index("build", "pytest")]
    assert re.search(r"^        run: python -m pytest -q --require-engines$", step, re.M)
    assert not re.search(r"^\s*if:", step, re.M)
    assert _index("build", "fetch_engines.py") < _index("build", "pytest")


def _pytest(folder: Path, body: str, *args: str, missing: str = "") -> subprocess.CompletedProcess[str]:
    """pytest in *folder* with our conftest, a test file and engines that are only empty files."""
    tests, bin_dir = folder / "tests", folder / "bin"
    tests.mkdir()
    bin_dir.mkdir()
    shutil.copy(ROOT / "tests" / "conftest.py", tests)
    (tests / "test_it.py").write_text(f"import pytest\n\n{body}\n", "utf-8")
    (folder / "pytest.ini").write_text("[pytest]\n", "utf-8")
    # on a developer's computer the engines of build/engines would be found too
    (folder / "only_bin.py").write_text("from mat.core import paths\npaths.dev_engines_dir = lambda: None\n", "utf-8")
    for name in engines.ENGINES:
        if name != missing:
            (bin_dir / engines.exe_name(name)).write_bytes(b"")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), str(folder))), "MAT_BIN_DIR": str(bin_dir)}
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "only_bin", *args, "tests"],
                          cwd=folder, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)


@pytest.mark.parametrize("reason", ["ffmpeg/ffprobe not available", "ffmpeg not fetched", "needs Windows and the engines",
                                    "yt-dlp is missing"])
def test_skip_for_want_of_an_engine_fails(tmp_path: Path, reason: str) -> None:
    body = f"@pytest.mark.skipif(True, reason={reason!r})\ndef test_a(): pass"
    r = _pytest(tmp_path, body, "--require-engines")
    assert r.returncode == 1 and f"--require-engines: {reason}" in r.stdout, r.stdout


@pytest.mark.parametrize("name", engines.ENGINES)
def test_missing_engine_stops_before_the_first_test(tmp_path: Path, name: str) -> None:
    """Whatever the reason of a skip says: without all engines there is no run at all."""
    r = _pytest(tmp_path, "def test_a(): pass", "--require-engines", missing=name)
    assert r.returncode == pytest.ExitCode.USAGE_ERROR and f"not found: {name}" in r.stderr, r.stdout + r.stderr


def test_other_skips_are_allowed(tmp_path: Path) -> None:
    body = """@pytest.mark.skipif(True, reason="Windows job object")
def test_a(): pass


def test_b(): pytest.skip("no symlinks here")


@pytest.mark.xfail(reason="ffmpeg cannot do this yet")
def test_c(): assert False


def test_d(): pass"""
    r = _pytest(tmp_path, body, "--require-engines")
    assert r.returncode == 0 and "1 passed, 2 skipped, 1 xfailed" in r.stdout, r.stdout


def test_without_the_option_nothing_changes(tmp_path: Path) -> None:
    r = _pytest(tmp_path, "@pytest.mark.skipif(True, reason='ffmpeg not fetched')\ndef test_a(): pass")
    assert r.returncode == 0 and "1 skipped" in r.stdout, r.stdout


# ---- the script of the update test -------------------------------------------------------------------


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
