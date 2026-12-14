# mypy: ignore-errors
"""DG-588: an issue reaches Done only from In Review.

jira-tickets said "Never skip IN REVIEW" in prose. The client now refuses the
move instead, so the rule holds whatever an agent read or skipped. The exit is
a person moving the issue in Jira itself.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.errors import ValidationError
from jira_mcp.jira_client import JiraClient

TRANSITIONS = {
    "transitions": [
        {"id": "11", "to": {"name": "In Progress"}},
        {"id": "21", "to": {"name": "In Review"}},
        {"id": "31", "to": {"name": "Done"}},
    ]
}


@pytest.fixture  # type: ignore[misc]
def client() -> JiraClient:
    ctx = MagicMock()
    ctx.require_jira.return_value.url = "https://example.atlassian.net"
    ctx.require_jira.return_value.email = "someone@example.com"
    ctx.require_jira.return_value.token.reveal.return_value = "token"
    ctx.require_jira.return_value.project_key = "DG"
    return JiraClient(ctx)


def _responses(status: str):
    async def fake(url, method="GET", payload=None, **_kwargs):
        if url.endswith("/transitions") and method == "GET":
            return TRANSITIONS
        if method == "GET":
            return {"fields": {"status": {"name": status}}}
        return {}

    return fake


def _posted(mock_request: AsyncMock) -> list:
    return [c for c in mock_request.await_args_list if c.kwargs.get("method") == "POST"]


@pytest.mark.parametrize("status", ["To Do", "In Progress", "Blocked"])
@pytest.mark.asyncio
@patch("jira_mcp.jira_client.make_request", new_callable=AsyncMock)
async def test_done_from_anywhere_but_in_review_is_refused(
    mock_request: AsyncMock, client: JiraClient, status: str
) -> None:
    mock_request.side_effect = _responses(status)
    with pytest.raises(ValidationError) as caught:
        await client.transition_issue("DG-1", "Done")
    assert "In Review" in str(caught.value)
    assert "ask the Boss" in caught.value.remediation
    assert _posted(mock_request) == []


@pytest.mark.parametrize("target", ["Done", "done", " DONE "])
@pytest.mark.asyncio
@patch("jira_mcp.jira_client.make_request", new_callable=AsyncMock)
async def test_done_from_in_review_goes_through(
    mock_request: AsyncMock, client: JiraClient, target: str
) -> None:
    mock_request.side_effect = _responses("In Review")
    res = await client.transition_issue("DG-1", target)
    assert res["ok"] is True
    assert len(_posted(mock_request)) == 1


@pytest.mark.parametrize("target", ["In Progress", "In Review"])
@pytest.mark.asyncio
@patch("jira_mcp.jira_client.make_request", new_callable=AsyncMock)
async def test_other_moves_do_not_read_the_status(
    mock_request: AsyncMock, client: JiraClient, target: str
) -> None:
    mock_request.side_effect = _responses("To Do")
    res = await client.transition_issue("DG-1", target)
    assert res["ok"] is True
    assert len(_posted(mock_request)) == 1
