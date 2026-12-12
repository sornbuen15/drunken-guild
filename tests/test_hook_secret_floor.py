# mypy: ignore-errors
"""DG-577 / DG-565: the secret deny floor lives inside ``drunken-hook``.

Before this, every secret deny the hook enforced came from the project's own
tracked ``.claude/settings.json``. REQ-019 forbids tracking ``.claude/`` in a
guild project, so in every project but this one the hook loaded no deny rules
at all and an agent could read ``.env``. The floor below is built into the
hook and applies in every project, on top of whatever the project adds -- and
no project rule can take one of its entries away.
"""

import json
from pathlib import Path

import pytest

from core import hook
from core import permission_rules as pr

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_hook(tool_name: str, tool_input: dict, cwd: Path) -> dict:
    """Run the real entry point -- settings loading included -- and return
    the ``hookSpecificOutput`` it printed."""
    event = {
        "hook_event_name": "PreToolUse",
        "tool_name": tool_name,
        "tool_input": tool_input,
        "permission_mode": "bypassPermissions",
        "cwd": str(cwd),
    }
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert hook.main(stdin_text=json.dumps(event)) == 0
    return json.loads(out.getvalue())["hookSpecificOutput"]


def secrets_json() -> Path:
    return Path.home() / ".drunken" / "secrets.json"


class TestFloorHoldsWithNoProjectSettings:
    """A guild project has no tracked ``.claude/settings.json``. The floor
    must not depend on one existing."""

    @pytest.fixture
    def bare_project(self, tmp_path: Path) -> Path:
        project = tmp_path / "project"
        project.mkdir()
        assert not (project / ".claude").exists()
        return project

    @pytest.mark.parametrize("name", [".env", ".env.local", ".env.production"])
    def test_reading_a_dotenv_file_is_denied(self, bare_project, name) -> None:
        """`.env*`: the spelling the ticket names, so `.env.local` counts too."""
        out = run_hook("Read", {"file_path": str(bare_project / name)}, bare_project)
        assert out.get("permissionDecision") == "deny", out

    def test_a_relative_dotenv_path_is_denied(self, bare_project) -> None:
        """A bare `.env` resolves against the project, not against nothing."""
        out = run_hook("Read", {"file_path": ".env"}, bare_project)
        assert out.get("permissionDecision") == "deny", out

    @pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
    def test_writing_a_dotenv_file_is_denied(self, bare_project, tool) -> None:
        out = run_hook(tool, {"file_path": str(bare_project / ".env")}, bare_project)
        assert out.get("permissionDecision") == "deny", out

    def test_reading_drunken_secrets_json_is_denied(self, bare_project) -> None:
        out = run_hook("Read", {"file_path": str(secrets_json())}, bare_project)
        assert out.get("permissionDecision") == "deny", out

    def test_reading_drunken_secrets_spelled_with_a_tilde_is_denied(
        self, bare_project
    ) -> None:
        """`~/.drunken/...` is the same file. Joining it to the project dir
        would make it `<project>/~/.drunken/...` and miss."""
        out = run_hook("Read", {"file_path": "~/.drunken/secrets.json"}, bare_project)
        assert out.get("permissionDecision") == "deny", out

    def test_anything_under_drunken_home_is_denied(self, bare_project) -> None:
        target = Path.home() / ".drunken" / "registry" / "projects.json"
        out = run_hook("Read", {"file_path": str(target)}, bare_project)
        assert out.get("permissionDecision") == "deny", out

    def test_reading_an_age_key_is_denied(self, bare_project) -> None:
        target = Path.home() / ".config" / "sops" / "age" / "keys.txt"
        out = run_hook("Read", {"file_path": str(target)}, bare_project)
        assert out.get("permissionDecision") == "deny", out

    @pytest.mark.parametrize(
        "command",
        [
            "op read op://vault/item/field",
            "op item get alpha --fields password",
            "echo start && op read op://vault/item/field",
            "export TOKEN=$(op read op://vault/item/field)",
        ],
    )
    def test_op_read_and_op_item_get_are_denied(self, bare_project, command) -> None:
        out = run_hook("Bash", {"command": command}, bare_project)
        assert out.get("permissionDecision") == "deny", out

    def test_the_reason_names_the_built_in_floor_not_settings_json(
        self, bare_project
    ) -> None:
        """There is no settings.json here; a reason pointing at one would send
        the reader to a file that does not exist."""
        out = run_hook("Read", {"file_path": str(bare_project / ".env")}, bare_project)
        assert "settings.json" not in out["permissionDecisionReason"]
        assert "built" in out["permissionDecisionReason"].lower()


class TestWrappedSecretReadsAreDenied:
    """Review of PR #252 (blocker): `op run` is allowed so an MCP server can
    start, but the command it execs was never inspected -- `op run -- op read
    ...` printed the secret exactly like a bare `op read`."""

    @pytest.mark.parametrize(
        "command",
        [
            "op run -- op read op://vault/item/field",
            "op run --env-file=alpha.env -- op item get alpha",
            'op run -- bash -c "op read op://vault/item/field"',
            "bash -c 'op read op://vault/item/field'",
            "echo hi; sh -c 'echo x && op item get alpha'",
            # Re-review of PR #252: prefix programs and assignments that run
            # the rest of the line as the command.
            "env op read op://vault/item/field",
            "env -i PATH=/usr/bin op read op://vault/item/field",
            "exec op read op://vault/item/field",
            "command op item get alpha",
            "nohup op read op://vault/item/field",
            "TOKEN=1 op read op://vault/item/field",
            "op run -- env op read op://vault/item/field",
            'op run --title "--" -- op read op://vault/item/field',
        ],
    )
    def test_a_wrapped_secret_read_is_denied(self, tmp_path, command) -> None:
        out = run_hook("Bash", {"command": command}, tmp_path)
        assert out.get("permissionDecision") == "deny", out

    def test_a_relative_dotenv_is_denied_even_without_a_cwd(self) -> None:
        """`decide()` with no cwd in the payload: a bare `.env` has nothing to
        resolve against, which is why `.env*` sits beside `**/.env*`."""
        decision = hook.decide(
            {"tool_name": "Read", "tool_input": {"file_path": ".env"}}, pr.Rules()
        )
        assert decision.permission == "deny"


class TestFloorDoesNotOverreach:
    """The floor is narrow on purpose: what it does not name stays silent."""

    @pytest.mark.parametrize(
        "command",
        [
            "op run --env-file=alpha.env -- uv run drunken-jira-mcp",
            "op run -- uvx mcp-server-alpha",
            "op --version",
            'op run -- bash -c "uv run drunken-jira-mcp"',
            'git commit -m "deny op read in the hook"',
        ],
    )
    def test_op_run_launching_an_mcp_server_is_not_denied(
        self, tmp_path, command
    ) -> None:
        """`op run` is how a registered MCP server gets its credential without
        the agent ever seeing it -- denying it would break every server."""
        out = run_hook("Bash", {"command": command}, tmp_path)
        assert "permissionDecision" not in out, out

    @pytest.mark.parametrize(
        "relative", ["README.md", ".venv/lib/site.py", "src/environment.py"]
    )
    def test_ordinary_files_are_not_denied(self, tmp_path, relative) -> None:
        out = run_hook("Read", {"file_path": str(tmp_path / relative)}, tmp_path)
        assert "permissionDecision" not in out, out


class TestProjectRulesCannotRemoveTheFloor:
    """The floor is applied before, and independently of, project rules."""

    def test_a_project_allow_does_not_lift_a_built_in_deny(self, tmp_path) -> None:
        claude = tmp_path / ".claude"
        claude.mkdir()
        allow_everything = {
            "permissions": {
                "allow": [
                    "Read(**/.env)",
                    "Read(./**/*)",
                    "Read(~/.drunken/**)",
                    "Bash(op read:*)",
                ],
                "deny": [],
            }
        }
        (claude / "settings.json").write_text(json.dumps(allow_everything))
        (claude / pr.LOCAL_SETTINGS_FILENAME).write_text(json.dumps(allow_everything))

        for tool, tool_input in [
            ("Read", {"file_path": str(tmp_path / ".env")}),
            ("Read", {"file_path": str(secrets_json())}),
            ("Bash", {"command": "op read op://vault/item/field"}),
        ]:
            out = run_hook(tool, tool_input, tmp_path)
            assert out.get("permissionDecision") == "deny", (tool, tool_input, out)

    def test_decide_applies_the_floor_even_with_empty_rules(self) -> None:
        """`decide()` is the pure core; a caller that hands it no rules at
        all -- not even the floor -- still gets the floor."""
        decision = hook.decide(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "op item get alpha"},
                "cwd": "",
            },
            pr.Rules(),
        )
        assert decision.permission == "deny"


class TestDG565TrackedSettingsAlsoDeny:
    """DG-565: this repository's own `.claude/settings.json` -- the harness's
    copy, which still answers when the hook is not installed -- carries the
    same denies."""

    @pytest.fixture
    def tracked(self) -> pr.Rules:
        return pr.load_rules(REPO_ROOT / ".claude" / "settings.json")

    def test_drunken_secrets_is_denied_by_the_tracked_settings(self, tracked) -> None:
        assert pr.is_denied("Read", {"file_path": str(secrets_json())}, tracked.deny)

    @pytest.mark.parametrize(
        "command", ["op read op://vault/item/field", "op item get alpha"]
    )
    def test_op_secret_reads_are_denied_by_the_tracked_settings(
        self, tracked, command
    ) -> None:
        assert pr.is_denied("Bash", {"command": command}, tracked.deny)

    def test_op_run_is_not_denied_by_the_tracked_settings(self, tracked) -> None:
        assert not pr.is_denied(
            "Bash",
            {"command": "op run --env-file=alpha.env -- uv run drunken-jira-mcp"},
            tracked.deny,
        )


class TestTildeSpecifiers:
    """Claude Code spells a home-relative rule `Read(~/...)`. The matcher must
    read it the same way, not as a directory named `~` under the project."""

    def test_a_tilde_rule_matches_the_expanded_path(self) -> None:
        rule = pr.Rule.parse("Read(~/.drunken/**)", base_dir="/repo")
        assert rule.matches("Read", {"file_path": str(secrets_json())})

    def test_a_tilde_rule_does_not_match_a_project_file(self) -> None:
        rule = pr.Rule.parse("Read(~/.drunken/**)", base_dir="/repo")
        assert not rule.matches("Read", {"file_path": "/repo/src/core/hook.py"})
