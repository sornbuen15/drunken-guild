# mypy: ignore-errors
"""A session that belongs to another project does not change the guild's code."""

import json

import pytest

from core import hook
from core import permission_rules as pr


@pytest.fixture
def repos(tmp_path):
    guild = tmp_path / "guild"
    other = tmp_path / "alpha"
    loose = tmp_path / "scratch"
    for root in (guild, other, loose):
        root.mkdir()
    for root in (guild, other):
        (root / ".git").mkdir()
    (guild / "pyproject.toml").write_text(
        '[project]\nname = "drunken-guild"\n', encoding="utf-8"
    )
    (other / "pyproject.toml").write_text(
        '[project]\nname = "alpha"\n', encoding="utf-8"
    )
    return {"guild": guild, "other": other, "loose": loose}


def _decide(project, path, tool="Edit", key="file_path"):
    payload = {
        "tool_name": tool,
        "tool_input": {key: str(path)},
        "cwd": str(path.parent),
        "project_dir": str(project),
    }
    return hook.decide(payload, pr.Rules())


@pytest.mark.parametrize(
    ("tool", "key"),
    [("Edit", "file_path"), ("Write", "file_path"), ("NotebookEdit", "notebook_path")],
)
def test_another_projects_session_cannot_edit_the_guild(repos, tool, key) -> None:
    decision = _decide(repos["other"], repos["guild"] / "src" / "new.py", tool, key)

    assert decision.permission == "deny"
    assert "report" in decision.reason


@pytest.mark.parametrize(
    ("project", "target"),
    [("guild", "guild"), ("other", "other"), ("loose", "guild")],
)
def test_the_fence_leaves_other_edits_alone(repos, project, target) -> None:
    """The guild's own sessions, a project's own files, and a session that
    belongs to no repository."""
    assert _decide(repos[project], repos[target] / "a.py").permission is None


def test_reading_the_guild_is_allowed(repos) -> None:
    path = repos["guild"] / "src" / "a.py"

    assert _decide(repos["other"], path, "Read").permission is None


def test_the_hook_takes_the_sessions_project_from_the_environment(
    repos, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repos["other"]))
    event = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(repos["guild"] / "a.py")},
        # The session has moved into the guild; it still belongs to the other project.
        "cwd": str(repos["guild"]),
    }

    hook.main(json.dumps(event))

    assert '"deny"' in capsys.readouterr().out
