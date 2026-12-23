# mypy: ignore-errors
"""The floor refuses destructive commands in every project, not only in one that
lists them in its own ``.claude/settings.json``.

Most guild projects keep ``.claude/`` out of git, and a new worktree starts
without it, so every case here is decided with no project rules at all.
"""

from __future__ import annotations

import pytest

from core import hook
from core.permission_rules import Rules


def _decide(command: str, tool: str = "Bash") -> hook.Decision:
    payload = {
        "tool_name": tool,
        "tool_input": {"command": command},
        "cwd": "/work/alpha",
    }
    return hook.decide(payload, Rules())


DESTRUCTIVE = [
    "git push --force",
    "git push --force origin feat/x",
    "git push origin feat/x --force",
    "git push -f origin feat/x",
    "git push -uf origin feat/x",
    "git push --force-with-lease origin feat/x",
    "git push --force-with-lease=feat/x origin feat/x",
    "git push origin +feat/x",
    "git -C ../alpha push --force origin feat/x",
    "git reset --hard",
    "git reset HEAD~1 --hard",
    "git -C ../alpha reset --hard origin/develop",
    "git clean -fd",
    "git clean -xdf",
    "git clean -d --force",
    "git reset --har HEAD~1",
    "git clean -d --for",
    "git push --forc origin feat/x",
    "git push --force-with-lease --force-if-includes origin feat/x",
    "git push --force-w origin feat/x",
    "rm --recurs --forc build",
    "rm -rf build",
    "rm -fr build",
    "rm -r -f build",
    "rm -Rf build",
    "rm --recursive --force build",
    "rm build -rf",
    "/bin/rm -rf build",
    "sudo rm -rf build",
    "cd alpha && rm -rf build",
    "bash -c 'rm -rf build'",
    "echo build | xargs rm -rf",
    "cmd /c rd /s /q build",
]

DESTRUCTIVE_POWERSHELL = [
    "Remove-Item -Recurse -Force build",
    "Remove-Item build -Force -Recurse",
    "remove-item -rec -fo build",
    "Remove-Item -Recurse:$true -Force:$true build",
    "rm -r -fo build",
    "ri -Recurse -Force build",
    "Get-ChildItem build | Remove-Item -Recurse -Force",
    "git reset --hard",
    "git push origin feat/x --force",
]

ORDINARY = [
    "git push -u origin feat/x",
    "git push origin HEAD",
    "git push --follow-tags origin feat/x",
    "git push --dry-run --force origin feat/x",
    "git push --force-if-includes origin feat/x",
    "git push origin fix/force-refresh",
    "git reset --soft HEAD~1",
    "git reset HEAD src/a.py",
    "git clean -nd",
    "git clean -ndf",
    "git clean --dry-run -fd",
    "git worktree remove ../alpha.x",
    "git commit -m 'docs: say why rm -rf is refused'",
    "git log --grep 'reset --hard'",
    "echo 'git push --force'",
    "grep -rf patterns.txt src",
    "rm build/out.txt",
    "rm -f build/out.txt",
    "rm -r build",
    "rmdir build",
    "docker run --rm -f x alpha",
]

ORDINARY_POWERSHELL = [
    "Remove-Item -Force build/out.txt",
    "Remove-Item -Recurse build",
    "Remove-Item -Recurse -Filter *.tmp build",
    "Get-ChildItem -Recurse -Force build",
    "Copy-Item -Recurse -Force build out",
]


@pytest.mark.parametrize("command", DESTRUCTIVE)
def test_a_destructive_command_is_refused_without_project_rules(command):
    assert _decide(command) == hook.Decision("deny", hook.DESTRUCTIVE)


@pytest.mark.parametrize("command", DESTRUCTIVE_POWERSHELL)
def test_powershell_spellings_are_refused_too(command):
    assert _decide(command, "PowerShell") == hook.Decision("deny", hook.DESTRUCTIVE)


@pytest.mark.parametrize("command", ORDINARY)
def test_an_ordinary_command_is_left_alone(command):
    assert _decide(command).permission is None


@pytest.mark.parametrize("command", ORDINARY_POWERSHELL)
def test_an_ordinary_powershell_command_is_left_alone(command):
    assert _decide(command, "PowerShell").permission is None
