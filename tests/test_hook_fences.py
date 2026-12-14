# mypy: ignore-errors
"""DG-588: the hook floor fences agent merges, protected pushes and Python on stdin."""

import pytest

from core import hook
from core import permission_rules as pr

NO_RULES = pr.Rules()


def _decide(command: str, tool: str = "Bash") -> hook.Decision:
    return hook.decide(
        {"tool_name": tool, "tool_input": {"command": command}}, NO_RULES
    )


MERGES_OR_PROTECTED_PUSHES = [
    "gh pr merge 12 --squash",
    "gh pr merge",
    "gh -R alpha/beta pr merge 3 --merge",
    "gh api -X PUT repos/alpha/beta/pulls/7/merge",
    "git push origin main",
    "git push origin develop",
    "git push origin HEAD:develop",
    "git push origin feat/x:refs/heads/main",
    "git push origin +master",
    "git push --all origin",
    "git push --mirror origin",
    "git -C repo push origin develop",
    "git push -o ci.skip origin main",
    "cd repo && git push origin main",
    "bash -c 'git push origin main'",
    "env GIT_TRACE=1 git push origin main",
]


@pytest.mark.parametrize("command", MERGES_OR_PROTECTED_PUSHES)
def test_merge_and_protected_push_are_denied(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook.AGENT_MERGE


def test_powershell_tool_is_fenced_too() -> None:
    assert _decide("git push origin main", tool="PowerShell").reason == hook.AGENT_MERGE


ORDINARY_GIT = [
    "git push -u origin feat/DG-588-fences",
    "git push origin feat/main-menu",
    "git push",
    "git push origin",
    "git fetch origin develop",
    "git merge origin/develop",
    "git log --oneline origin/main",
    "git checkout -b fix/x origin/develop",
    "gh pr view 12 --json state",
    "gh pr create --base develop --title 'merge main docs'",
    "gh pr list --search 'gh pr merge'",
    "gh api repos/alpha/beta/pulls/7",
    "echo 'git push origin main'",
    "git commit -m 'never git push origin main'",
]


@pytest.mark.parametrize("command", ORDINARY_GIT)
def test_ordinary_git_is_left_alone(command: str) -> None:
    assert _decide(command).permission is None, command


STDIN_PYTHON = [
    "python -",
    "python3 - <<'EOF'\nprint(1)\nEOF",
    "python <<EOF\nprint(1)\nEOF",
    "cat x.py | python",
    "cat x.py | python3 -I",
    "uv run python - <<'EOF'\nprint(1)\nEOF",
    "py -",
    "python.exe -",
    "C:/Python313/python.exe -I -",
    "echo 'print(1)' | env python",
]


@pytest.mark.parametrize("command", STDIN_PYTHON)
def test_python_reading_stdin_is_denied(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook.STDIN_INTERPRETER


ORDINARY_PYTHON = [
    "python -I script.py",
    "python script.py -",
    "python -c 'print(1)'",
    "python -Ic 'print(1)'",
    "python -m pytest -q",
    "python --version",
    "uv run python -I scripts/check.py",
    "python -W ignore script.py",
    "python < input.py",
    "cat data.txt | python tool.py",
    "grep python - < notes.txt",
    "echo 'python -'",
    "cat > x.py <<'EOF'\nprint(1)\nEOF",
]


@pytest.mark.parametrize("command", ORDINARY_PYTHON)
def test_ordinary_python_is_left_alone(command: str) -> None:
    assert _decide(command).permission is None, command


def test_new_fences_come_after_the_secret_floor() -> None:
    decision = hook.decide(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "op read x && git push origin main"},
        },
        NO_RULES,
    )
    assert decision.reason == hook.DENIED_BY_FLOOR


@pytest.mark.parametrize("reason", ["AGENT_MERGE", "STDIN_INTERPRETER"])
def test_every_new_fence_names_its_exit(reason: str) -> None:
    assert "ask the Boss" in getattr(hook, reason)


#: Measured on recorded sessions (docs/fences.md): text inside a heredoc or a
#: PowerShell here-string is data written to a file or a message, not a command.
HEREDOC_TEXT = [
    "cat > x.sh <<'EOF'\ngit push origin main\nEOF",
    "git commit -F - <<'EOF'\nfix: an agent never runs gh pr merge\nEOF",
    "cat > t.py <<'PYEOF'\nimport sys\nrun('cat a | python')\nPYEOF\nuv run pytest -q",
    "cat <<-EOF\n\tpython -\n\tEOF",
    "$t = @'\npython -\ngit push origin main\n'@\nWrite-Output $t",
]


@pytest.mark.parametrize("command", HEREDOC_TEXT)
def test_heredoc_text_is_not_read_as_a_command(command: str) -> None:
    assert _decide(command).permission is None, command


SHELL_HEREDOC_OR_AFTER_TEXT = [
    ("bash <<'EOF'\ngit push origin main\nEOF", hook.AGENT_MERGE),
    ("cat > x <<'EOF'\nhello\nEOF\ngit push origin develop", hook.AGENT_MERGE),
    ("$py = @'\nprint(1)\n'@\n$py | python -", hook.STDIN_INTERPRETER),
]


@pytest.mark.parametrize(("command", "reason"), SHELL_HEREDOC_OR_AFTER_TEXT)
def test_commands_around_heredocs_are_still_read(command: str, reason: str) -> None:
    assert _decide(command).reason == reason, command


#: Found by the adversarial review of DG-588: command lines another program runs.
WRAPPED = [
    ('cmd /c "git push origin main"', hook.AGENT_MERGE),
    ('powershell -Command "git push origin main"', hook.AGENT_MERGE),
    ('pwsh -c "gh pr merge 5"', hook.AGENT_MERGE),
    ('eval "git push origin main"', hook.AGENT_MERGE),
    ("echo x | xargs git push origin main", hook.AGENT_MERGE),
    ("xargs -I {} git push origin {}:develop", hook.AGENT_MERGE),
    (
        "gh api graphql -f query='mutation{mergePullRequest(input:{})}'",
        hook.AGENT_MERGE,
    ),
    ("cmd /c python -", hook.STDIN_INTERPRETER),
    ('powershell -Command "python -"', hook.STDIN_INTERPRETER),
    ("uv run --with requests python -", hook.STDIN_INTERPRETER),
    ("uv run -p 3.13 --with x python - <<'EOF'\nprint(1)\nEOF", hook.STDIN_INTERPRETER),
]


@pytest.mark.parametrize(("command", "reason"), WRAPPED)
def test_wrapped_commands_are_read(command: str, reason: str) -> None:
    assert _decide(command).reason == reason, command


@pytest.mark.parametrize(
    "command",
    [
        "cat <<\\EOF\ngit push origin main\nEOF",
        "git push --dry-run origin main",
        "git push -n origin develop",
        "uv run --with requests python script.py",
        "cmd /c dir",
        "echo a b | xargs echo",
    ],
)
def test_reviewed_ordinary_commands_are_left_alone(command: str) -> None:
    assert _decide(command).permission is None, command
