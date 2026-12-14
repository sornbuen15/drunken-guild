# mypy: ignore-errors
"""DG-568. The git-workflow skill states the release merge rule in one table that renders, and its
examples name only skills that exist.

The merge-strategy table had two header rows run together (three columns, then two), so it
rendered as one broken table, and the commit examples named skills retired long ago. A squash
merge of develop into main is what made the two branches diverge, so the table now says which
strategy each target takes.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "workflow" / "git-workflow" / "SKILL.md"
TEXT = SKILL.read_text(encoding="utf-8")


def _tables(text: str) -> list[list[list[str]]]:
    """Every run of consecutive `|` lines, split into trimmed cells."""
    tables, current = [], []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            current.append([c.strip() for c in stripped.strip("|").split("|")])
        elif current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    return tables


def _section(name: str) -> str:
    match = re.search(rf"<{name}>(.*?)</{name}>", TEXT, re.S)
    assert match, name
    return match.group(1)


def test_the_merge_strategy_section_holds_exactly_one_table() -> None:
    assert len(_tables(_section("merge_strategy"))) == 1


def test_every_table_in_the_skill_is_well_formed() -> None:
    for table in _tables(TEXT):
        header, separator, *rows = table
        assert all(re.fullmatch(r":?-{3,}:?", cell) for cell in separator), table
        assert len(separator) == len(header), table
        for row in rows:
            assert len(row) == len(header), row
            assert not all(re.fullmatch(r":?-{3,}:?", c) for c in row), (
                "second separator"
            )


def test_a_release_into_main_is_a_merge_commit_never_a_squash() -> None:
    (table,) = _tables(_section("merge_strategy"))
    rows = [r for r in table[2:] if "main" in r[0].lower()]
    assert rows, "no row for merging into main"
    assert "merge commit" in rows[0][1].lower()
    assert "squash" in rows[0][1].lower()  # named, as the thing not to do


def test_the_version_bump_lands_on_develop_first() -> None:
    release = _section("release_flow").lower()
    assert "bump" in release and "develop" in release


def _live_names() -> set[str]:
    skills = {p.parent.name for p in (ROOT / "skills").rglob("SKILL.md")}
    agents = {p.stem for p in (ROOT / "agents").glob("*.md")}
    return skills | agents


def _retired() -> set[str]:
    path = ROOT / "scripts" / "install" / "retired_skills.txt"
    return {
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }


EXAMPLES = re.findall(
    r"^\s+(?:feat|fix|refactor|docs|chore|test)\(([a-z0-9-]+)\):",
    _section("commit_conventions"),
    re.M,
)


def test_there_are_commit_examples() -> None:
    assert len(EXAMPLES) >= 2


@pytest.mark.parametrize("scope", EXAMPLES)
def test_a_commit_example_names_a_live_skill_agent_or_scripts(scope) -> None:
    assert scope not in _retired()
    assert scope in _live_names() | {"scripts"}, scope
