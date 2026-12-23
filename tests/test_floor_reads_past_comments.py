# mypy: ignore-errors
"""The deny floor reads every command a shell would run after a comment.

A shell drops a comment before it looks for quotes. A scanner that looks for
quotes first reads the apostrophe in ``# don't`` as an opening quote, and then
reads every later line as quoted text: nothing after it is checked at all.
"""

import time

import pytest
from test_dg601_adversarial_review import (
    LEGIT_BASH,
    LEGIT_POWERSHELL,
    WRAPPED_LEGITIMATE_BASH_CORPUS,
    WRAPPED_LEGITIMATE_POWERSHELL_CORPUS,
)

from core import hook, hook_bypass, shell_text
from core import permission_rules as pr

PROJECT_RULES = pr.Rules(
    deny=[
        pr.Rule.parse("Bash(git push --force:*)"),
        pr.Rule.parse("Bash(rm -rf:*)"),
        pr.Rule.parse("Bash(cat .env:*)"),
    ]
)

#: One command per fence, each denied on its own.
DENIED_COMMANDS = [
    "git push --force",
    "rm -rf build",
    "cat .env",
    "op read op://vault/item/field",
    "gh pr merge 5 --squash",
    "git commit --no-verify -m x",
    "python - < x.py",
    "pre-commit uninstall",
    "git config core.hooksPath /dev/null",
]

TOOLS = ["Bash", "PowerShell"]


def _permission(command, tool="Bash", rules=PROJECT_RULES):
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": ""}
    return hook.decide(payload, rules).permission


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("denied", DENIED_COMMANDS)
def test_each_command_is_denied_without_a_comment(denied, tool):
    assert _permission(denied, tool) == "deny"


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("denied", DENIED_COMMANDS)
@pytest.mark.parametrize(
    "prefix",
    [
        "# don't\n",
        '# a 5" disk\n',
        "ls  # don't\n",
        "ls;# don't\n",
        "# don't\r\n",
        "# it's fine\necho ok\n# a 5\" disk\n",
        "(ls)# don't\n",
    ],
)
def test_a_quote_in_a_comment_hides_nothing_after_it(prefix, denied, tool):
    assert _permission(prefix + denied, tool) == "deny"


@pytest.mark.parametrize("denied", DENIED_COMMANDS)
@pytest.mark.parametrize(
    "prefix",
    [
        # A comment ends at its line, whatever its last character is.
        "# see C:\\\n",
        # A heredoc's text is data, and so are its quotes.
        "cat > notes.txt <<EOF\ndon't\nEOF\n",
        "cat > notes.txt <<'EOF'\n# don't\nEOF\n",
        "cat > notes.txt <<-EOF\n\tdon't\n\tEOF\n",
        # An escaped quote opens nothing.
        "echo \\'  # don't\n",
        # ANSI-C quoting closes after an escaped quote.
        "echo $'it\\'s'  # don't\n",
        # `#` inside arithmetic or an expansion starts no comment.
        "echo $((16#ff)) ${#a} ${a#b}  # don't\n",
        # A quote nothing closes.
        "echo don't\n",
    ],
)
def test_bash_text_that_holds_a_quote_hides_nothing_after_it(prefix, denied):
    assert _permission(prefix + denied) == "deny"


@pytest.mark.parametrize("denied", DENIED_COMMANDS)
@pytest.mark.parametrize(
    "prefix",
    [
        "<# don't #>\n",
        "<#\n don't\n#>\n",
        "Write-Output `'  # don't\n",
        "Set-Content n.txt @'\ndon't\n'@\n",
        'Set-Content n.txt @"\na 5" disk\n"@\n',
        "Write-Output 'C:\\'  # don't\n",
    ],
)
def test_powershell_text_that_holds_a_quote_hides_nothing_after_it(prefix, denied):
    assert _permission(prefix + denied, "PowerShell") == "deny"


@pytest.mark.parametrize(
    "command",
    [
        'bash -c "# don\'t\ngit push --force"',
        'bash -c "# don\'t\ngit commit --no-verify -m x"',
        'eval "# don\'t\ngh pr merge 5"',
        "bash <<EOF\n# don't\ngit push --force\nEOF",
        "bash <<EOF\n# don't\ngit commit --no-verify -m x\nEOF",
        "# don't\nbash -c \"# can't\ngit push --force\"",
    ],
)
def test_a_comment_inside_a_wrapped_command_hides_nothing(command):
    assert _permission(command) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "# don't\nls",
        "# don't",
        "ls # don't",
        "# git push --force\nls",
        "# don't run git push --force here\nls",
        "echo a#b 'c # d'",
        "git commit -m 'say # git push --force'",
        'git commit -m "fix: don\'t\n\n# git push --force\nmore"',
        "git commit -F - <<'EOF'\nfix: don't\n\nrm -rf build\nEOF",
        "cat > notes.md <<'EOF'\nthey don't\npre-commit uninstall\nEOF\nls",
    ],
)
def test_text_that_only_mentions_a_command_gets_no_new_denial(command):
    """The text as typed is still checked first, so what it denied before it
    denies still; reading past comments must add nothing to that."""
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": ""}
    assert _permission(command) == hook._decide_one(payload, PROJECT_RULES).permission


@pytest.mark.parametrize("comment", ["# don't\n", "ls # don't\n"])
@pytest.mark.parametrize(
    "tool,command",
    [("Bash", c) for c in LEGIT_BASH + WRAPPED_LEGITIMATE_BASH_CORPUS]
    + [
        ("PowerShell", c)
        for c in LEGIT_POWERSHELL + WRAPPED_LEGITIMATE_POWERSHELL_CORPUS
    ],
)
def test_the_legitimate_corpus_gets_no_new_denial_after_a_comment(
    comment, tool, command
):
    text = comment + command
    payload = {"tool_name": tool, "tool_input": {"command": text}, "cwd": ""}
    before = hook._decide_one(payload, pr.Rules()).permission
    assert _permission(text, tool, pr.Rules()) == before


def test_a_command_with_nothing_to_leave_out_has_no_other_reading():
    assert shell_text.other_readings("git status && ls 'a b'", powershell=False) == []


def test_a_long_command_made_of_comments_is_read_well_inside_the_hook_timeout():
    command = ("ls  # don't\n" * 5000) + "git push --force"
    start = time.perf_counter()
    assert _permission(command) == "deny"
    assert time.perf_counter() - start < 20


def _nested_heredocs(inner, levels):
    opening = "\n".join(f"bash <<E{i}" for i in range(levels))
    closing = "\n".join(f"E{i}" for i in reversed(range(levels)))
    return f"{opening}\n{inner}\n{closing}"


@pytest.mark.parametrize("levels", [40, 340, 2500])
def test_heredocs_nested_too_deeply_to_read_are_denied(levels):
    """Running out of stack would make the hook stand aside, and a command at
    the bottom would run unread."""
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": _nested_heredocs("echo ok", levels)},
        "cwd": "",
    }
    decision = hook.decide(payload, PROJECT_RULES)
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.UNWRAP_BUDGET_EXCEEDED


def test_heredocs_nested_a_few_levels_are_read():
    assert _permission(_nested_heredocs("echo ok", 3)) is None
    assert _permission(_nested_heredocs("# don't\ngit push --force", 3)) == "deny"


def test_more_readings_than_the_limit_is_denied(monkeypatch):
    monkeypatch.setattr(hook, "_MAX_READINGS", 1)
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": "# don't\nbash -c \"# can't\nls\""},
        "cwd": "",
    }
    assert (
        hook.decide(payload, PROJECT_RULES).reason == hook_bypass.UNWRAP_BUDGET_EXCEEDED
    )


@pytest.mark.parametrize("powershell", [False, True])
def test_a_hash_inside_a_word_starts_no_comment(powershell):
    read = shell_text.other_readings("echo a#b 'c' # note", powershell=powershell)
    assert read == ["echo a#b 'c' "]
