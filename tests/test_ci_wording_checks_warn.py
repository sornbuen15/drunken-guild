# mypy: ignore-errors
"""CI blocks a pull request on safety and tests; a wording check only warns.

Each wording step is run here under bash, as the runner would, with its script replaced by one
that fails: the step must still exit 0 and must print a warning a reader sees on the pull request.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = yaml.safe_load(
    (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
)
STEPS = {s["name"]: s for s in WORKFLOW["jobs"]["security"]["steps"] if "name" in s}

WORDING = ["Documentation drift", "Ticket ids in new code", "Branch and commit names"]
SAFETY = [
    "Dependency audit — what ships (uv.lock)",
    "Dependency audit — the dev environment (uv.lock)",
    "Static analysis",
    "Secret scan",
    "Requirement ids",
    "Operator project inventory",
    "Pre-commit hooks",
]


def _bash() -> str:
    """Git Bash on Windows: the ``bash`` on PATH there can be the WSL relay."""
    git = shutil.which("git")
    if os.name == "nt" and git:
        for parent in Path(git).parents:
            candidate = parent / "bin" / "bash.exe"
            if candidate.is_file():
                return str(candidate)
    found = shutil.which("bash")
    if not found:
        pytest.skip("no bash on this machine")
    return found


def _run_step(name: str, script_exit: int) -> subprocess.CompletedProcess[str]:
    fake_python = f"python() {{ echo finding; return {script_exit}; }}\n"
    return subprocess.run(
        [_bash(), "--noprofile", "--norc", "-eo", "pipefail", "-c"]
        + [fake_python + STEPS[name]["run"]],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("name", WORDING)
def test_a_failing_wording_check_warns_and_does_not_block(name: str) -> None:
    result = _run_step(name, script_exit=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "finding" in result.stdout
    assert f"::warning title={name}::" in result.stdout


@pytest.mark.parametrize("name", WORDING)
def test_a_passing_wording_check_prints_no_warning(name: str) -> None:
    result = _run_step(name, script_exit=0)
    assert result.returncode == 0
    assert "::warning" not in result.stdout


@pytest.mark.parametrize("name", SAFETY)
def test_a_safety_check_still_blocks(name: str) -> None:
    step = STEPS[name]
    assert "continue-on-error" not in step
    assert "||" not in step.get("run", "")


def test_the_security_job_itself_can_fail() -> None:
    assert "continue-on-error" not in WORKFLOW["jobs"]["security"]


def test_every_check_in_the_job_is_classified() -> None:
    """A new step is put in one of the two lists on purpose, never by default."""
    other = {"Install", "Skill and agent size report"}
    assert set(STEPS) == set(WORDING) | set(SAFETY) | other
