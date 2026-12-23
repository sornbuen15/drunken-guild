# mypy: ignore-errors
"""DG-600: the route hook suggests nothing for a compaction summary or pasted text.

docs/fences.md replayed every recorded prompt through the route hook: 24 of 437
suggestions were made on a compaction summary the harness sends after
/compact, and pasted blocks carrying an ``id`` attribute
(``<pasted_content id="68d5">``) were not recognised as pasted at all, so a
pasted error log was routed like a request.
"""

from pathlib import Path

import pytest

from core import routing


def _install(root: Path) -> tuple[Path, Path]:
    skills, agents = root / "skills", root / "agents"
    for name in (
        "build",
        "prd",
        "clarify",
        "breakdown",
        "git-workflow",
        "clear-responses",
    ):
        folder = skills / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: A skill.\n---\n", encoding="utf-8"
        )
    agents.mkdir(parents=True)
    for name in ("worker", "reviewer", "manager"):
        (agents / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: An agent.\n---\n", encoding="utf-8"
        )
    return skills, agents


SUMMARY = (
    "This session is being continued from a previous conversation that ran out of "
    "context. The summary below covers the earlier portion of the conversation.\n\n"
    "1. Primary Request and Intent: implement the feature, fix the bug, open a pull "
    "request and review it; write the PRD and break it down into tickets.\n"
)


def test_a_compaction_summary_gets_no_suggestion(tmp_path: Path) -> None:
    skills, agents = _install(tmp_path)
    assert routing.route_text(SUMMARY, skills, agents) == ""


def test_a_summary_with_leading_whitespace_gets_no_suggestion(tmp_path: Path) -> None:
    skills, agents = _install(tmp_path)
    assert routing.route_text("\n  " + SUMMARY, skills, agents) == ""


PASTED = [
    '<pasted_content id="68d5">\nfix the bug, implement the feature, review the pull '
    "request\nerror: build failed\n</pasted_content>",
    "\n\n<pasted_content id='8cda' source=\"terminal\">\nimplement ticket ALPHA-12 and "
    "open a pull request\n</pasted_content>\n",
]


@pytest.mark.parametrize("prompt", PASTED)
def test_a_pasted_block_with_attributes_gets_no_suggestion(
    tmp_path: Path, prompt: str
) -> None:
    skills, agents = _install(tmp_path)
    assert routing.route_text(prompt, skills, agents) == ""


def test_a_request_after_a_pasted_block_is_still_routed(tmp_path: Path) -> None:
    skills, agents = _install(tmp_path)
    prompt = (
        '<pasted_content id="68d5">\nerror: build failed\n</pasted_content>\n'
        "fix this bug in pricing.py and add a test"
    )
    assert "build" in routing.route_text(prompt, skills, agents)


def test_a_request_that_mentions_a_session_is_still_routed(tmp_path: Path) -> None:
    skills, agents = _install(tmp_path)
    prompt = "fix the bug where this session is being continued twice"
    assert "build" in routing.route_text(prompt, skills, agents)
