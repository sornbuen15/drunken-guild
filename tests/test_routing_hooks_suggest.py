# mypy: ignore-errors
"""Both routing hooks suggest a skill or role; neither orders one.

The project's AGENTS.md decides what is authorized: a question is answered, not built. A hook
that says "do this instead of doing the work yourself" contradicts that and turns a question
into a build, so the text of each hook is checked for orders here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from core import routing

ORDERS = re.compile(
    r"instead of doing|before doing the work|do this first|do not ask|\bmust\b|\balways\b",
    re.IGNORECASE,
)


def _route_text(tmp_path: Path) -> str:
    skill = tmp_path / "skills" / "git-workflow"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: git-workflow\ndescription: Git.\n---\n", encoding="utf-8"
    )
    text = routing.route_text(
        "please help with this git commit and open a pull request",
        tmp_path / "skills",
        tmp_path / "agents",
    )
    assert "git-workflow" in text
    return text


@pytest.fixture(params=["session", "prompt"])
def hook_text(request, tmp_path: Path) -> str:
    if request.param == "prompt":
        return _route_text(tmp_path)
    return routing.render_context(tmp_path / "skills", tmp_path / "agents")


def test_a_hook_gives_no_order(hook_text: str) -> None:
    assert ORDERS.findall(hook_text) == []


def test_a_hook_says_it_is_a_suggestion_and_who_decides(hook_text: str) -> None:
    assert "suggestion" in hook_text
    assert "AGENTS.md" in hook_text
    assert "the Boss" in hook_text


def test_the_session_hook_says_a_question_is_answered_not_built() -> None:
    assert "A question, review or plan is answered, not built" in routing.ROUTING_RULE


@pytest.mark.parametrize(
    "name",
    [
        *("/prd", "/clarify", "/ddd", "/breakdown", "/build", "/audit"),
        *("/git-workflow", "/jira-tickets", "worker", "reviewer", "manager"),
    ],
)
def test_the_session_hook_still_names_every_route(name: str) -> None:
    assert name in routing.ROUTING_RULE
