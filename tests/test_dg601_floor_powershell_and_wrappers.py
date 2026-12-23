# mypy: ignore-errors
"""The PowerShell tool and a wrapped command get the same hook-bypass floor
Bash already has.

An independent read-only audit of develop found several gaps, all reached
by ``hook.decide()`` directly, no settings file or mode involved:

- the project deny list, the built-in secret floor, and the hook-bypass
  fence all gated on the tool name ``"Bash"`` exactly, so the same call
  through the ``PowerShell`` tool read as silence.
- the hook-bypass fence never unwrapped a wrapper (``eval``, ``xargs``,
  ``bash -c``/``-lc``, ``sh -c``, ``cmd /c``, ``powershell -Command``, a
  pipe into a bare shell or ``xargs``) or decoded ``$'...'`` ANSI-C quoting
  before reading for ``--no-verify``/``SKIP=``/``pre-commit uninstall``/
  ``core.hooksPath``.
- ``GIT_CONFIG_*`` env-var config injection, a bypass alias definition, and
  several shapes of carrying an assignment past ``env``/``uv run``/
  ``export``/``declare -x``/``typeset -x``/``set -a`` were not read at all.
- ``pre-commit uninstall`` was matched as raw text, defeated by quoting, a
  backslash-split word, or an intervening option with its own value.
- ``git pull --no-verify`` was not on the list of hook-skipping
  subcommands.
"""

import pytest

from core import hook, hook_bypass
from core import permission_rules as pr

NO_RULES = pr.Rules()


def _decide(
    command: str, tool: str = "Bash", rules: pr.Rules = NO_RULES
) -> hook.Decision:
    return hook.decide(
        {"tool_name": tool, "tool_input": {"command": command}, "cwd": ""}, rules
    )


# --- The deny list, the secret floor and the hook-bypass fence all read a
# PowerShell call the same way they already read a Bash one. --------------

POWERSHELL_FLOOR_AND_FENCE_DENIALS = [
    "git commit --no-verify -m x",
    "git commit -n -m x",
    "$env:SKIP='ruff'; git commit -m x",
    "git -c core.hooksPath=NUL commit -m x",
    "pre-commit uninstall",
    "Remove-Item .git/hooks/pre-commit",
    "op read op://a/b",
]


@pytest.mark.parametrize("command", POWERSHELL_FLOOR_AND_FENCE_DENIALS)
def test_powershell_tool_gets_the_same_floor_as_bash(command: str) -> None:
    decision = _decide(command, tool="PowerShell")
    assert decision.permission == "deny", command


#: The project deny list (``.claude/settings.json``-shaped rules) is a
#: separate mechanism from the hardcoded hook-bypass fence above -- modelled
#: here with its own small rule set rather than depending on this
#: repository's own settings file, which a later change could edit.
PROJECT_DENY_RULES = pr.Rules(
    deny=[
        pr.Rule.parse("Bash(git push --force:*)"),
        pr.Rule.parse("Bash(git reset --hard:*)"),
        pr.Rule.parse("Bash(rm -rf:*)"),
    ]
)


@pytest.mark.parametrize(
    "command", ["git push --force", "git reset --hard", "rm -rf build"]
)
def test_powershell_tool_matches_a_bash_written_deny_rule(command: str) -> None:
    decision = _decide(command, tool="PowerShell", rules=PROJECT_DENY_RULES)
    assert decision.permission == "deny", command
    assert decision.reason == hook.DENIED_BY_RULE


def test_a_bash_written_allow_rule_does_not_widen_to_powershell() -> None:
    """The deny side is greedy on purpose; the allow side must not follow it
    -- :func:`core.permission_rules.is_allowed` is deliberately unchanged."""
    rules = [pr.Rule.parse("Bash(git status:*)")]
    assert pr.is_allowed("PowerShell", {"command": "git status"}, rules) is False
    assert pr.is_allowed("Bash", {"command": "git status"}, rules) is True


# --- B2: a bypass hidden behind a wrapper, or ANSI-C quoted, is read the
# same as one typed on its own. -------------------------------------------

WRAPPED_OR_QUOTED_BYPASSES = [
    'eval "git commit --no-verify -m x"',
    "git commit $'--no-verify' -m x",
    "git commit $'\\x2d-no-verify' -m x",
    'powershell -Command "git commit --no-verify -m x"',
    'bash -c "git commit --no-verify -m x"',
    'bash -lc "git commit --no-verify -m x"',
    "sh -c 'git commit -n -m x'",
    'zsh -c "git commit --no-verify -m x"',
    'cmd /c "git commit --no-verify -m x"',
    "bash -c 'SKIP=ruff git commit -m x'",
    "echo 'git commit --no-verify -m x' | bash",
    "echo 'git commit --no-verify -m x' | sh",
    "bash <<< 'git commit --no-verify -m x'",
    "echo --no-verify | xargs git commit -m x",
]


@pytest.mark.parametrize("command", WRAPPED_OR_QUOTED_BYPASSES)
def test_wrapped_or_ansi_c_quoted_bypasses_are_denied(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- B7: GIT_CONFIG_* env-var config injection and a bypass alias
# definition. ---------------------------------------------------------------

GIT_CONFIG_AND_ALIAS_BYPASSES = [
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hookspath "
    "GIT_CONFIG_VALUE_0=x; git commit -m x",
    "GIT_CONFIG_GLOBAL=/tmp/g git commit -m x",
    "git config alias.ci 'commit --no-verify'",
    "git -c alias.ci='commit --no-verify' ci -m x",
]


@pytest.mark.parametrize("command", GIT_CONFIG_AND_ALIAS_BYPASSES)
def test_git_config_env_and_alias_bypasses_are_denied(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- B8: an assignment carried past env/uv run/export/declare/typeset/set
# -a, not only a bare prefix on the same line as the command. --------------

ASSIGNMENT_WALKING_BYPASSES = [
    "env -u FOO SKIP=ruff git commit -m x",
    "uv run env SKIP=ruff git commit -m x",
    "export A=1 SKIP=ruff; git commit -m x",
    "declare -x SKIP=ruff; git commit -m x",
    "typeset -x SKIP=ruff; git commit -m x",
    "set -a; SKIP=ruff; git commit -m x",
]


@pytest.mark.parametrize("command", ASSIGNMENT_WALKING_BYPASSES)
def test_assignment_is_read_past_every_prefix_shape(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- B9: pre-commit uninstall, tokenised rather than matched as raw text. -

PRECOMMIT_UNINSTALL_SHAPES = [
    "pre-commit 'uninstall'",
    "pre-commit unins\\tall",
    "pre-commit --color never uninstall",
    "pre-commit -c x.yaml uninstall",
    "python -m pre_commit uninstall",
]


@pytest.mark.parametrize("command", PRECOMMIT_UNINSTALL_SHAPES)
def test_precommit_uninstall_is_read_past_quoting_and_options(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- B10: git pull --no-verify. --------------------------------------------


@pytest.mark.parametrize(
    "command", ["git pull --no-verify", "git pull --rebase --no-verify"]
)
def test_git_pull_no_verify_is_denied(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- Must stay allowed: the fences above must not start catching these. ---

MUST_STAY_ALLOWED = [
    'git commit -m "docs: explain --no-verify"',
    "git log --grep=commit -n 1",
    "bash -c 'git status'",
]


@pytest.mark.parametrize("command", MUST_STAY_ALLOWED)
def test_legitimate_commands_stay_allowed(command: str) -> None:
    assert _decide(command).permission is None, command


class TestStillNotDeniedPowerShell:
    """The PowerShell widening above must not start catching an ordinary
    PowerShell call that never touches a hook or a secret."""

    def test_an_ordinary_git_status_is_not_denied(self) -> None:
        assert _decide("git status", tool="PowerShell").permission is None

    def test_reading_a_hook_file_is_not_denied(self) -> None:
        assert (
            _decide("Get-Content .git/hooks/pre-commit", tool="PowerShell").permission
            is None
        )
