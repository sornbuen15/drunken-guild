# mypy: ignore-errors
"""DG-598: the hook-bypass fence lets read-only looks at the hooks through.

docs/fences.md measured the fence (DG-465) at 21 false of 27 denials on
recorded sessions: reading `.git/hooks`, asking git where the hooks live, and
text that only mentions a bypass. None of them can skip or disable a hook.
"""

import pytest

from core import hook
from core import permission_rules as pr

NO_RULES = pr.Rules()


def _decide(command: str) -> hook.Decision:
    return hook.decide(
        {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": ""}, NO_RULES
    )


READ_ONLY = [
    "ls .git/hooks | grep -v sample",
    "ls -la .git/hooks/pre-commit 2>/dev/null && echo EXISTS",
    "cat .git/hooks/pre-push 2>/dev/null | head -30",
    "head -20 .git/hooks/pre-commit",
    "grep -rl docker .githooks .git/hooks 2>/dev/null | head",
    'ls "$(git rev-parse --git-common-dir)/hooks" | grep pre-commit',
    "git config --get core.hooksPath",
    "git config core.hooksPath",
    "git config --show-origin --get core.hooksPath",
    "git rev-parse --git-path hooks",
    "cd repo && git config --get core.hooksPath; ls .git/hooks",
    'git config core.hooksPath; ls "$(git rev-parse --git-common-dir)/hooks" | grep -v '
    "sample; ls .githooks 2>/dev/null",
    "ls .git 2>/dev/null; ls $(git rev-parse --git-common-dir)/hooks | grep pre-commit",
]


@pytest.mark.parametrize("command", READ_ONLY)
def test_reading_the_hooks_is_not_denied(command: str) -> None:
    assert _decide(command).permission is None, command


TEXT_ONLY = [
    "git commit -q -F - <<'EOF'\nfix(hook): deny --no-verify on commit\nEOF",
    "git commit -m \"$(cat <<'EOF'\ndocs: never pass --no-verify\nEOF\n)\"",
    "gh pr create --base develop --body \"$(cat <<'EOF'\n"
    'Blocks git -c core.hooksPath=/dev/null commit\nEOF\n)"',
    'cat > cases.json <<\'EOF\'\n{"command": "echo x > .git/hooks/pre-push"}\nEOF',
    "gh pr comment 5 --body \"$(cat <<'EOF'\nSKIP=ruff git commit is denied\nEOF\n)\"",
]


@pytest.mark.parametrize("command", TEXT_ONLY)
def test_text_that_mentions_a_bypass_is_not_denied(command: str) -> None:
    assert _decide(command).permission is None, command


STILL_DENIED = [
    "git commit --no-verify -m x",
    "git commit -n -m x",
    "git -c core.hooksPath=/dev/null commit -m x",
    "git config core.hooksPath /dev/null",
    "git config --global core.hooksPath ~/none",
    "git config --unset core.hooksPath",
    "SKIP=ruff git commit -m x",
    "pre-commit uninstall",
    "rm .git/hooks/pre-commit",
    "echo exit 0 > .git/hooks/pre-commit",
    "cat > .git/hooks/pre-commit <<'EOF'\nexit 0\nEOF",
    "chmod -x .git/hooks/pre-commit",
    "cp /tmp/x .git/hooks/pre-commit",
    "mv .git/hooks/pre-commit /tmp/x",
    "sed -i 's/ruff//' .git/hooks/pre-commit",
    "ls .git/hooks && rm .git/hooks/pre-commit",
    "cat .git/hooks/pre-commit | tee .git/hooks/pre-push",
    "bash <<'EOF'\ngit commit --no-verify -m x\nEOF",
    "cd .git/hooks && rm pre-commit",
    "git commit -F - --no-verify <<'EOF'\nx\nEOF",
    "cat <<'EOF' | bash\ngit commit --no-verify -m x\nEOF",
    "git config core.hooksPath x",
    "git config set core.hooksPath x",
    "git config --add core.hooksPath x",
    "git config --replace-all core.hooksPath x",
    "git config --local --unset-all core.hooksPath",
    "git -c core.hooksPath=/x config --get core.hooksPath",
    "git config --get core.hooksPath && git config core.hooksPath /x",
    "echo x > $(git rev-parse --git-path hooks)/pre-push 2>/dev/null",
    "ls 2>/dev/null; cat x >> $(git rev-parse --git-common-dir)/hooks/pre-commit",
]


@pytest.mark.parametrize("command", STILL_DENIED)
def test_real_bypasses_are_still_denied(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
