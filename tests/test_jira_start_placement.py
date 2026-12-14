# mypy: ignore-errors
"""DG-576. Starting or submitting a ticket puts it where the board shows work.

`jira_start_task` and `jira_submit_for_review` used to change status only, so
work that had been started stayed hidden in the backlog. Where the issue goes is
decided by the probed board profile -- never by the board's type name:

1. no board (a business-type project) -> status only, and say why
2. a board without a backlog          -> status only
3. a backlog, no sprints              -> move onto the board first; a failed
                                         move changes nothing
4. sprints on                         -> add to the one active sprint; none (or
                                         several) active -> stop, change nothing
5. profile unknown                    -> stop, do not guess

Jira is mocked at the client boundary: each case hands the tool a
`BoardProfile` and fake agile replies, and asserts what was -- and what was
not -- asked of Jira, in which order.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jira_mcp import server
from jira_mcp.jira_client import BoardProfile, JiraClient, JiraHTTPError

NO_BOARD = BoardProfile(known=True)
NO_BACKLOG = BoardProfile(id=7, type="kanban", backlog=False, sprints=False)
BACKLOG_ONLY = BoardProfile(id=7, type="simple", backlog=True, sprints=False)
SPRINTS = BoardProfile(id=7, type="simple", backlog=True, sprints=True)

UNKNOWN_PROFILES = {
    "lookup-failed": BoardProfile(known=False),
    "backlog-unanswered": BoardProfile(id=7, backlog=None, sprints=False),
    "sprints-unanswered": BoardProfile(id=7, backlog=True, sprints=None),
}


def _fake_client(profile: BoardProfile) -> MagicMock:
    """A client whose every Jira-touching call is recorded on one manager, so
    the order of calls can be asserted, not only that they happened."""
    fake = MagicMock()
    fake.project_key = "DG"
    fake.board_profile = AsyncMock(return_value=profile)
    fake.move_to_board = AsyncMock(return_value={"ok": True, "moved": ["DG-1"]})
    fake.active_sprints = AsyncMock(return_value=[{"id": 5, "name": "Sprint 5"}])
    fake.add_to_sprint = AsyncMock(return_value={"ok": True, "moved": ["DG-1"]})
    fake.transition_issue = AsyncMock(return_value={"ok": True})
    fake.add_comment = AsyncMock(return_value={"ok": True, "id": "1"})
    fake.get_issue = AsyncMock(
        return_value={
            "key": "DG-1",
            "fields": {
                "summary": "Make the clean-install script pass on Windows!",
                "issuetype": {"name": "Task"},
            },
        }
    )
    return fake


async def _start(fake: MagicMock) -> dict[str, Any]:
    with patch.object(server, "get_client", return_value=fake):
        return json.loads(await server.jira_start_task("drunken-guild", "DG-1"))


async def _submit(fake: MagicMock) -> dict[str, Any]:
    with patch.object(server, "get_client", return_value=fake):
        return json.loads(
            await server.jira_submit_for_review(
                "drunken-guild", "DG-1", "https://example/pr/1", "src/x.py"
            )
        )


TOOLS = [
    pytest.param(_start, "In Progress", id="start_task"),
    pytest.param(_submit, "In Review", id="submit_for_review"),
]


def _jira_calls(fake: MagicMock) -> list[str]:
    """Names of the write calls made, in order."""
    writes = {"move_to_board", "add_to_sprint", "transition_issue", "add_comment"}
    return [name for name, *_ in fake.mock_calls if name in writes]


def _assert_status_unchanged(fake: MagicMock) -> None:
    fake.transition_issue.assert_not_awaited()
    fake.add_comment.assert_not_awaited()


def _assert_nothing_changed(fake: MagicMock) -> None:
    _assert_status_unchanged(fake)
    fake.move_to_board.assert_not_awaited()
    fake.add_to_sprint.assert_not_awaited()


# --- case 1: no board -------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
async def test_no_board_changes_status_only_and_says_why(tool, status) -> None:
    fake = _fake_client(NO_BOARD)
    result = await tool(fake)

    fake.transition_issue.assert_awaited_once_with("DG-1", status)
    fake.move_to_board.assert_not_awaited()
    fake.add_to_sprint.assert_not_awaited()
    assert result["status"] == status
    assert "no agile board" in result["placement"]


# --- case 2: board without backlog -----------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
async def test_board_without_backlog_changes_status_only(tool, status) -> None:
    fake = _fake_client(NO_BACKLOG)
    result = await tool(fake)

    fake.transition_issue.assert_awaited_once_with("DG-1", status)
    fake.move_to_board.assert_not_awaited()
    fake.add_to_sprint.assert_not_awaited()
    assert "no backlog" in result["placement"]


# --- case 3: backlog, no sprints -------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
async def test_backlog_board_moves_onto_the_board_before_the_status(
    tool, status
) -> None:
    fake = _fake_client(BACKLOG_ONLY)
    result = await tool(fake)

    fake.move_to_board.assert_awaited_once_with(7, ["DG-1"])
    fake.transition_issue.assert_awaited_once_with("DG-1", status)
    calls = _jira_calls(fake)
    assert calls.index("move_to_board") < calls.index("transition_issue")
    assert "board" in result["placement"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
async def test_a_refused_move_leaves_the_status_unchanged(tool, status) -> None:
    """Jira answered 207: the move did not happen, so neither does anything else."""
    fake = _fake_client(BACKLOG_ONLY)
    fake.move_to_board.return_value = {
        "ok": False,
        "requested": ["DG-1"],
        "entries": [{"issueKey": "DG-1", "status": 403, "errors": ["no"]}],
    }
    result = await tool(fake)

    fake.move_to_board.assert_awaited_once_with(7, ["DG-1"])
    _assert_status_unchanged(fake)
    assert result["ok"] is False
    assert result["error"]["remediation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
async def test_a_failed_move_request_leaves_the_status_unchanged(tool, status) -> None:
    fake = _fake_client(BACKLOG_ONLY)
    fake.move_to_board.side_effect = JiraHTTPError(500, "Jira API Error 500: boom")
    result = await tool(fake)

    _assert_status_unchanged(fake)
    assert result["ok"] is False


# --- case 4: sprints on ------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
async def test_sprint_board_adds_to_the_active_sprint_before_the_status(
    tool, status
) -> None:
    fake = _fake_client(SPRINTS)
    result = await tool(fake)

    fake.active_sprints.assert_awaited_once_with(7)
    fake.add_to_sprint.assert_awaited_once_with(5, ["DG-1"])
    fake.move_to_board.assert_not_awaited()
    calls = _jira_calls(fake)
    assert calls.index("add_to_sprint") < calls.index("transition_issue")
    assert "Sprint 5" in result["placement"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
async def test_no_active_sprint_stops_and_tells_the_human(tool, status) -> None:
    fake = _fake_client(SPRINTS)
    fake.active_sprints.return_value = []
    result = await tool(fake)

    _assert_nothing_changed(fake)
    assert result["ok"] is False
    assert "active sprint" in result["error"]["message"]
    assert result["error"]["remediation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
async def test_several_active_sprints_stop_rather_than_pick_one(tool, status) -> None:
    fake = _fake_client(SPRINTS)
    fake.active_sprints.return_value = [
        {"id": 5, "name": "Sprint 5"},
        {"id": 6, "name": "Sprint 6"},
    ]
    result = await tool(fake)

    _assert_nothing_changed(fake)
    assert result["ok"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
async def test_a_refused_sprint_add_leaves_the_status_unchanged(tool, status) -> None:
    fake = _fake_client(SPRINTS)
    fake.add_to_sprint.return_value = {
        "ok": False,
        "requested": ["DG-1"],
        "entries": [{"issueKey": "DG-1", "status": 400, "errors": ["no"]}],
    }
    result = await tool(fake)

    _assert_status_unchanged(fake)
    assert result["ok"] is False


# --- case 5: profile unknown -----------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, status", TOOLS)
@pytest.mark.parametrize(
    "profile", list(UNKNOWN_PROFILES.values()), ids=list(UNKNOWN_PROFILES)
)
async def test_an_unknown_profile_stops_without_guessing(tool, status, profile) -> None:
    fake = _fake_client(profile)
    result = await tool(fake)

    _assert_nothing_changed(fake)
    assert result["ok"] is False
    assert result["error"]["remediation"]


# --- the returned git command (DG-288) --------------------------------------


@pytest.mark.asyncio
async def test_start_returns_a_worktree_command_with_a_descriptive_branch() -> None:
    fake = _fake_client(BACKLOG_ONLY)
    result = await _start(fake)

    command = result["git_command"]
    assert command.startswith("git worktree add ")
    assert "checkout -b" not in command
    assert "feature/DG-1" not in command
    assert "feat/DG-1-make-the-clean-install-script-pass-on-windows" in command
    assert command in result["instruction"]


@pytest.mark.asyncio
async def test_a_bug_gets_a_fix_branch() -> None:
    fake = _fake_client(BACKLOG_ONLY)
    fake.get_issue.return_value = {
        "key": "DG-1",
        "fields": {"summary": "Crash on start", "issuetype": {"name": "Bug"}},
    }
    result = await _start(fake)

    assert "fix/DG-1-crash-on-start" in result["git_command"]


@pytest.mark.asyncio
async def test_an_unreadable_summary_still_gives_a_usable_branch() -> None:
    """The summary only names the branch; failing to read it must not undo a
    start that already happened."""
    fake = _fake_client(BACKLOG_ONLY)
    fake.get_issue.side_effect = RuntimeError("Jira down")
    result = await _start(fake)

    fake.transition_issue.assert_awaited_once()
    assert "feat/DG-1" in result["git_command"]


@pytest.mark.parametrize(
    "summary, slug",
    [
        ("Hello, World!", "hello-world"),
        ("[Install] Make X pass", "install-make-x-pass"),
        ("   ", ""),
        ("ไทย only", "only"),
        ("a" * 80, "a" * 50),
        ("one two " * 10, "one-two-one-two-one-two-one-two-one-two-one-two"),
    ],
)
def test_branch_slug(summary: str, slug: str) -> None:
    assert server._branch_slug(summary) == slug


# --- the sprint probe --------------------------------------------------------


class _ProbeClient(JiraClient):
    """JiraClient with no credentials; only the HTTP layer is replaced."""

    def __init__(self) -> None:
        self.base_url = "https://x.atlassian.net"
        self.email = "e@x"
        self.token = "t"  # noqa: S105
        self.project_key = "DG"
        self._profile = None
        self._fields = None


@pytest.mark.asyncio
async def test_sprint_probe_reads_jiras_refusal_as_no_sprints() -> None:
    error = JiraHTTPError(
        400,
        'Jira API Error 400: {"errorMessages":["The board does not support sprints"]}',
    )
    with patch("jira_mcp.jira_client.make_request", AsyncMock(side_effect=error)):
        assert await _ProbeClient()._probe_sprints(7) is False


@pytest.mark.asyncio
async def test_sprint_probe_success_means_sprints() -> None:
    with patch(
        "jira_mcp.jira_client.make_request", AsyncMock(return_value={"values": []})
    ):
        assert await _ProbeClient()._probe_sprints(7) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        JiraHTTPError(400, "Jira API Error 400: something else"),
        JiraHTTPError(500, "Jira API Error 500"),
        TimeoutError(),
    ],
    ids=["other-400", "500", "timeout"],
)
async def test_a_failed_sprint_probe_is_unknown_not_no(error) -> None:
    with patch("jira_mcp.jira_client.make_request", AsyncMock(side_effect=error)):
        assert await _ProbeClient()._probe_sprints(7) is None


@pytest.mark.asyncio
async def test_active_sprints_asks_for_active_ones_only() -> None:
    request = AsyncMock(return_value={"values": [{"id": 5, "name": "Sprint 5"}]})
    with patch("jira_mcp.jira_client.make_request", request):
        sprints = await _ProbeClient().active_sprints(7)

    assert sprints == [{"id": 5, "name": "Sprint 5"}]
    assert "/board/7/sprint" in request.await_args.args[0]
    assert "state=active" in request.await_args.args[0]


@pytest.mark.asyncio
async def test_add_to_sprint_posts_to_the_sprint() -> None:
    request = AsyncMock(return_value={})
    with patch("jira_mcp.jira_client.make_request", request):
        result = await _ProbeClient().add_to_sprint(5, ["DG-1"])

    assert result == {"ok": True, "moved": ["DG-1"]}
    assert request.await_args.args[0].endswith("/rest/agile/1.0/sprint/5/issue")
    assert request.await_args.kwargs["method"] == "POST"


@pytest.mark.asyncio
async def test_the_profile_carries_the_sprint_probe() -> None:
    client = _ProbeClient()
    client._fetch_boards = AsyncMock(return_value=[{"id": 7, "type": "simple"}])
    client._probe_backlog = AsyncMock(return_value=True)
    client._probe_sprints = AsyncMock(return_value=False)

    profile = await client.board_profile()

    assert profile.sprints is False
    client._probe_sprints.assert_awaited_once_with(7)


# --- jira_board_info reports the probe, not a constant ----------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("sprints", [True, False, None])
async def test_board_info_reports_the_probed_sprints(sprints) -> None:
    fake = _fake_client(BoardProfile(id=7, backlog=True, sprints=sprints))
    fake.issue_types = AsyncMock(return_value=["Task"])
    fake.settable_fields = AsyncMock(return_value={})
    with patch.object(server, "get_client", return_value=fake):
        info = json.loads(await server.jira_board_info("drunken-guild"))

    assert info["sprints"] is sprints
