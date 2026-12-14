# mypy: ignore-errors
"""DG-588: branch and commit names are checked by CI, not restated in prose."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_git_names.py"
_spec = importlib.util.spec_from_file_location("check_git_names", SCRIPT)
assert _spec and _spec.loader
names = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(names)


@pytest.mark.parametrize(
    "branch",
    [
        "feat/DG-588-fences",
        "feature/DG-123-retire-local-board",
        "fix/sync-aborts-on-frontmatter",
        "docs/update-skill-index",
        "bugfix/ALPHA-7-x",
        "release/2.2.0",
        "chore/bump-1.2",
        "dependabot/pip/requests-2.32.0",
    ],
)
def test_good_branches_pass(branch: str) -> None:
    assert names.branch_problems(branch) == []


@pytest.mark.parametrize(
    "branch",
    ["alpha/my-work", "my-feature", "feat/My_Feature", "feat/", "wip/DG-1-x", "Feat/x"],
)
def test_bad_branches_fail(branch: str) -> None:
    assert names.branch_problems(branch) != []


@pytest.mark.parametrize(
    "subject",
    [
        "feat(build): hand the pull request off",
        "fix(git-workflow): state one merge strategy",
        "test: cover the empty case",
        "docs(prd): fences over rules (DG-571)",
        "chore(scripts): check skill sizes",
        "refactor(core)!: drop the old flag",
    ],
)
def test_good_subjects_pass(subject: str) -> None:
    assert names.subject_problems([("alpha", subject)]) == []


@pytest.mark.parametrize(
    "subject",
    ["WIP", "misc", "updates", "Add local CI boundary", "feat:no space", "ci: x"],
)
def test_bad_subjects_fail(subject: str) -> None:
    assert names.subject_problems([("alpha", subject)]) != []


def test_bot_commits_are_skipped() -> None:
    assert names.subject_problems([("dependabot[bot]", "Bump x from 1 to 2")]) == []


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_cli_reads_the_range_and_skips_merges(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "develop")
    _git(tmp_path, "config", "user.email", "alpha@example.invalid")
    _git(tmp_path, "config", "user.name", "alpha")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "chore: base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "checkout", "-q", "-b", "feat/x")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "feat(x): good")
    _git(tmp_path, "checkout", "-q", "develop")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "chore: other")
    _git(tmp_path, "checkout", "-q", "feat/x")
    _git(tmp_path, "merge", "-q", "--no-ff", "--no-edit", "develop")

    def run() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRIPT),
                "--branch",
                "feat/x",
                "--commits",
                f"{base}..HEAD",
                "--repo",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
        )

    assert run().returncode == 0, run().stdout
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "WIP")
    result = run()
    assert result.returncode == 1
    assert "'WIP'" in result.stdout


def test_a_long_subject_warns_and_does_not_fail() -> None:
    """The Boss, 2026-12-14: a subject should stay within 72 characters, not must."""
    long_subject = "feat(build): " + "x" * 70
    assert names.subject_problems([("alpha", long_subject)]) == []
    assert names.subject_warnings([("alpha", long_subject)]) != []
    assert names.subject_warnings([("alpha", "feat(build): short")]) == []
    assert names.subject_warnings([("dependabot[bot]", long_subject)]) == []


def test_cli_prints_the_warning_and_exits_zero(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "develop")
    _git(tmp_path, "config", "user.email", "alpha@example.invalid")
    _git(tmp_path, "config", "user.name", "alpha")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "chore: base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "feat(x): " + "y" * 80)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            "--branch",
            "feat/x",
            "--commits",
            f"{base}..HEAD",
            "--repo",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout
    assert "warning" in result.stdout and "72" in result.stdout
