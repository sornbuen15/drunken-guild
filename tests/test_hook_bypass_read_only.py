# mypy: ignore-errors
"""DG-598: the hook-bypass fence lets read-only looks at the hooks through.

docs/fences.md measured the fence (DG-465) at 21 false of 27 denials on
recorded sessions: reading `.git/hooks`, asking git where the hooks live, and
text that only mentions a bypass. None of them can skip or disable a hook.
"""

import pytest

from core import hook, hook_bypass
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
    'git add -A && git commit -q -m "fix(hook): read core.hooksPath without a prompt"',
    "git commit -m 'docs: core.hooksPath is fenced' -m 'second paragraph'",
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
    'git -c core.hooksPath=/x commit -m "core.hooksPath"',
    "GIT_CONFIG_PARAMETERS=\"'core.hooksPath=/x'\" git commit -m x",
    "git commit -m x -c core.hooksPath=/x",
    'git commit -m "$(git config core.hooksPath /tmp/evil)"',
    'git commit -m "`git config core.hooksPath /tmp/evil`"',
    "echo x > $(git rev-parse --git-path hooks)/pre-push 2>/dev/null",
    "ls 2>/dev/null; cat x >> $(git rev-parse --git-common-dir)/hooks/pre-commit",
]


@pytest.mark.parametrize("command", STILL_DENIED)
def test_real_bypasses_are_still_denied(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command


#: DG-598 adversarial review (BLOCK): a quoted "<<EOF" is not a heredoc, so the
#: lines after it are commands and must be read. Each decoy hides one command.
DECOYS = [
    ('echo "x <<EOF"\ngit commit --no-verify -m x\nEOF', hook_bypass.HOOK_FLOOR_BYPASS),
    (
        "echo 'a <<EOF'\ngit config core.hooksPath /tmp/evil\nEOF",
        hook_bypass.HOOK_FLOOR_BYPASS,
    ),
    ('echo "<<EOF"\nSKIP=ruff git commit -m x\nEOF', hook_bypass.HOOK_FLOOR_BYPASS),
    ('echo "<<EOF"\npre-commit uninstall\nEOF', hook_bypass.HOOK_FLOOR_BYPASS),
    ('echo "<<EOF"\nrm .git/hooks/pre-commit\nEOF', hook_bypass.HOOK_FLOOR_BYPASS),
    (
        'echo "<<EOF"\ncat evil > .git/hooks/pre-commit\nEOF',
        hook_bypass.HOOK_FLOOR_BYPASS,
    ),
    (
        'git commit -m "two\nlines <<EOF"\ngit commit --no-verify -m y\nEOF',
        hook_bypass.HOOK_FLOOR_BYPASS,
    ),
    ('echo "x <<EOF"\ngit push origin main\nEOF', hook.AGENT_MERGE),
    ('echo "x <<EOF"\npython -\nEOF', hook.STDIN_INTERPRETER),
    ("echo x # <<EOF\ngit push origin main\nEOF", hook.AGENT_MERGE),
]


@pytest.mark.parametrize(("command", "reason"), DECOYS)
def test_a_quoted_heredoc_marker_hides_nothing(command: str, reason: str) -> None:
    assert _decide(command).reason == reason, command


#: Real heredocs inside a command substitution are still recognised, quoted or not.
REAL_HEREDOC_TEXT = [
    "git commit -m \"$(cat <<'EOF'\nfix: never pass --no-verify\nEOF\n)\"",
    "gh pr create --body \"$(cat <<'EOF'\ngit push origin main\nEOF\n)\"",
    "x=$(cat <<EOF\npython -\nEOF\n)",
    # An escaped quote is a literal character, so this is a real heredoc for echo.
    'echo \\"<<EOF\ngit push origin main\nEOF',
]


@pytest.mark.parametrize("command", REAL_HEREDOC_TEXT)
def test_a_heredoc_inside_a_substitution_is_still_text(command: str) -> None:
    assert _decide(command).permission is None, command


#: DG-598 adversarial review, round 2: shapes the scanner could misread. When
#: in doubt the text is kept and read, so each hidden command is still seen.
DECOYS_ROUND_2 = [
    "echo @'\ndecoy\n';git commit --no-verify -m x\n'@",
    'cat <<"E"OF\nbody\nEOF\ngit commit --no-verify -m x',
    "echo $((x<<EOF))\ngit commit --no-verify -m x\nEOF",
    "echo $[x<<EOF]\ngit commit --no-verify -m x\nEOF",
    "((x<<EOF))\ngit commit --no-verify -m x\nEOF",
    "echo ${x/<<EOF/y}\ngit commit --no-verify -m x\nEOF",
    "bash \\\n<<EOF\ngit commit --no-verify -m x\nEOF",
    "cat <<EOF\nno terminator follows\ngit commit --no-verify -m x",
    # The escaped quote inside `$'a\'b <<EOF'` must be read as part of the
    # ANSI-C quote's own body, not as its closing quote -- reading it as
    # the closing quote instead would swallow the rest of the command,
    # newlines included, into one inert quoted blob.
    "echo $'a\\'b <<EOF'\ngit commit --no-verify -m x\nEOF",
]


@pytest.mark.parametrize("command", DECOYS_ROUND_2)
def test_a_misread_heredoc_hides_nothing(command: str) -> None:
    assert _decide(command).reason == hook_bypass.HOOK_FLOOR_BYPASS, command


def test_a_powershell_here_string_is_text_only_in_powershell() -> None:
    # The apostrophe would end a bash quote; in a PowerShell here-string it is text.
    command = "$t = @'\nit's done\ngit push origin main\n'@\nWrite-Output $t"
    decision = hook.decide(
        {"tool_name": "PowerShell", "tool_input": {"command": command}, "cwd": ""},
        NO_RULES,
    )
    assert decision.permission is None
