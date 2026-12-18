# mypy: ignore-errors
"""The secret floor refuses a shell command that prints a ``.env`` file.

``Read`` on ``.env`` was already refused, but ``cat .env`` showed an agent the
same text.
"""

import pytest

from core import hook
from core import permission_rules as pr


def _decide(command, tool="Bash"):
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": ""}
    return hook.decide(payload, pr.Rules())


DENIED = [
    "cat .env",
    "cat ./.env",
    "cat -n app/.env",
    "cat /srv/app/.env.production",
    "cat README.md .env",
    'cat ".env.local"',
    "cat .env*",
    "cat < .env",
    "cat <.env",
    "cat .env>out.txt",
    "cat .env> out.txt",
    "cat .env 2>/dev/null",
    "cat 2>/dev/null .env",
    "less .env",
    "more .env",
    "head -n 5 .env",
    "tail -f .env",
    "bat .env",
    "type .env",
    "/bin/cat .env",
    "sudo cat .env",
    "cd app && cat .env",
    "cat .env | head -1",
    "echo $(cat .env)",
    "bash -c 'cat .env'",
    "# don't\ncat .env",
    "for f in a; do cat .env; done",
]

DENIED_POWERSHELL = [
    "Get-Content .env",
    "get-content -Path .env -Raw",
    "gc .env",
    "cat .env",
    "type .env",
    r"Get-Content C:\work\app\.env",
    r"Get-Content .\.env.local",
    "Get-Content .env,README.md",
    "$text = Get-Content .env",
    "foreach ($l in Get-Content .env) { $l }",
    "(Get-Content .env) -split '='",
]

ALLOWED = [
    # A template holds no secret.
    "cat .env.example",
    "cat app/.env.sample",
    "cat .env.template",
    "head .env.dist",
    "cat .env.local.example",
    # Writing one from a template shows nothing.
    "cat .env.example > .env",
    "cat .env.example >> .env",
    "cat .env.example >.env",
    "cat .env.example>.env",
    "cat .env.example> .env",
    "cat .env.example>>log.txt",
    "cat README.md 2>.env",
    "cp .env.example .env",
    # Text that names the file reads nothing.
    "echo 'cat .env'",
    "git commit -m 'docs: never cat .env'",
    "git commit -F - <<'EOF'\ncat .env\nEOF",
    "grep -rn '.env' docs",
    "ls -la .env",
    "test -f .env",
    # Another file.
    "cat env.md",
    "cat docs/env",
    "cat my.env.md",
]


@pytest.mark.parametrize("command", DENIED)
def test_bash_cannot_print_an_env_file(command):
    decision = _decide(command)
    assert decision.permission == "deny"
    assert decision.reason == hook.DENIED_BY_FLOOR


@pytest.mark.parametrize("command", DENIED_POWERSHELL)
def test_powershell_cannot_print_an_env_file(command):
    decision = _decide(command, "PowerShell")
    assert decision.permission == "deny"
    assert decision.reason == hook.DENIED_BY_FLOOR


@pytest.mark.parametrize("command", ALLOWED)
def test_bash_commands_that_print_no_secret_stay_allowed(command):
    assert _decide(command).permission is None


@pytest.mark.parametrize(
    "command",
    [
        "Get-Content .env.example",
        r"Get-Content .\app\.env.template",
        "Get-Content .env.example | Set-Content .env",
        "Get-Content .env.example>.env",
        "Test-Path .env",
        "Write-Output 'Get-Content .env'",
    ],
)
def test_powershell_commands_that_print_no_secret_stay_allowed(command):
    assert _decide(command, "PowerShell").permission is None


def test_no_settings_rule_can_lift_it():
    rules = pr.Rules(allow=[pr.Rule.parse("Bash(cat:*)")])
    payload = {"tool_name": "Bash", "tool_input": {"command": "cat .env"}}
    assert hook.decide(payload, rules).permission == "deny"
