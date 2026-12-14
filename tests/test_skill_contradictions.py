# mypy: ignore-errors
"""DG-571. No two skills or agents state contradicting rules from a pinned list.

The 2026-12-07 audit found the same rule stated two ways: Jira optional in AGENTS.md and the worker
role, yet "the only coordination surface" in jira-tickets, the only record in ask-boss and the
roadmap in prd; and test-first absolute in one line of the worker role, "where practical" five
lines earlier. Each pinned entry names a rule and the wording that contradicts it. The test fails
when any shipped skill, reference or agent uses that wording, so a contradiction cannot come back
by an edit to one file.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [
    ROOT / "skills",
    ROOT / "agents",
    ROOT / "plugins" / "drunken-extras",
    ROOT / "docs",
    ROOT / "src" / "core" / "templates",
]

#: (rule id, the rule as AGENTS.md states it, wording that contradicts it).
PINNED = [
    (
        "jira-optional",
        "Work tracking is optional; Jira's absence must not block the SDLC flow.",
        [
            r"Jira is the only coordination surface",
            r"the roadmap is Jira",
            r"Jira's status and assignee are the only record",
        ],
    ),
    (
        "test-first",
        "A test for the acceptance exists before the implementation; it is run failing first "
        "when practical, otherwise the report says it was not observed failing.",
        [
            r"Never write implementation before a failing test",
        ],
    ),
    (
        "security-review-is-advice",
        "secure-by-design: an assessment is advice, not an approval gate, unless the project's "
        "instructions make a check mandatory.",
        [
            r"security review is not optional",
            r"Never approve an auth or data-handling change without",
        ],
    ),
]


def _documents() -> list[Path]:
    return sorted(p for root in SOURCES for p in root.rglob("*.md"))


def test_the_sources_exist() -> None:
    assert len(_documents()) > 50


@pytest.mark.parametrize(
    ("rule", "statement", "contradictions"), PINNED, ids=[p[0] for p in PINNED]
)
def test_no_document_contradicts_a_pinned_rule(rule, statement, contradictions) -> None:
    found = []
    for path in _documents():
        text = " ".join(path.read_text(encoding="utf-8").split())
        for pattern in contradictions:
            if re.search(pattern, text, re.I):
                found.append(f"{path}: {pattern!r}")
    assert not found, f"{rule} ({statement}) is contradicted by: {found}"


def test_the_check_would_catch_a_reintroduced_contradiction(tmp_path) -> None:
    skill = tmp_path / "skills" / "x" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Jira is the only\ncoordination surface.\n", encoding="utf-8")
    global SOURCES
    saved = SOURCES
    SOURCES = [tmp_path / "skills"]
    try:
        with pytest.raises(AssertionError):
            test_no_document_contradicts_a_pinned_rule(*PINNED[0])
    finally:
        SOURCES = saved


#: Agents whose prompt calls a tool must be allowed to call it (principal-engineer named seven
#: jira_* tools with none in its `tools:` list).
AGENTS = sorted(
    [
        *(ROOT / "agents").glob("*.md"),
        *(ROOT / "plugins" / "drunken-extras" / "agents").glob("*.md"),
    ]
)
JIRA_CALL = re.compile(r"\b(jira_[a-z_]+)\(")


@pytest.mark.parametrize("agent", AGENTS, ids=lambda p: p.stem)
def test_an_agent_may_call_every_jira_tool_it_calls(agent) -> None:
    text = agent.read_text(encoding="utf-8")
    tools_line = re.search(r"^tools:(.*)$", text, re.M)
    allowed = tools_line.group(1) if tools_line else ""
    missing = sorted({n for n in JIRA_CALL.findall(text) if n not in allowed})
    assert not missing, f"{agent.name} calls {missing} without them in tools:"
