# mypy: ignore-errors
"""DG-571. Skill descriptions stay within the stated budget, measured in CI.

Every installed skill's ``description`` is loaded into every session, so its length is a cost paid
on every turn. ``.claude/rules/ai-layer.md`` sets the budget: at most 400 characters per skill
(Claude Code's own cap is 1,536 per skill, description plus ``when_to_use``). The total across
core and extras skills is measured too, so its growth shows in CI output and stays under the sum
of the per-skill budgets.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PER_SKILL = 400
#: The stated total across core and extras skills (.claude/rules/ai-layer.md). Lower it as
#: descriptions shrink; raising it is a decision, not a fix.
TOTAL_BUDGET = 11_500
SKILLS = sorted(
    [
        *(ROOT / "skills").rglob("SKILL.md"),
        *(ROOT / "plugins" / "drunken-extras" / "skills").rglob("SKILL.md"),
    ]
)


def _frontmatter_field(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"---\n(.*?)\n---", text, re.S)
    assert match, f"{path}: no frontmatter"
    field = re.search(
        rf"^{name}:[ \t]*(?:[>|]-?)?[ \t]*\n?(.*?)(?=^[A-Za-z_][\w-]*:|\Z)",
        match.group(1),
        re.S | re.M,
    )
    return " ".join(field.group(1).split()) if field else ""


def _cost(path: Path) -> int:
    return len(_frontmatter_field(path, "description")) + len(
        _frontmatter_field(path, "when_to_use")
    )


def test_there_are_skills_to_measure() -> None:
    assert len(SKILLS) >= 30


@pytest.mark.parametrize("path", SKILLS, ids=lambda p: p.parent.name)
def test_each_description_is_within_the_per_skill_budget(path) -> None:
    cost = _cost(path)
    assert 0 < cost <= PER_SKILL, (
        f"{path.relative_to(ROOT)}: {cost} characters > {PER_SKILL}"
    )


def test_the_total_is_measured_and_within_budget(capsys) -> None:
    total = sum(_cost(p) for p in SKILLS)
    with capsys.disabled():
        print(
            f"\n[skill descriptions] {len(SKILLS)} skills, {total} characters in total"
        )
    assert total <= TOTAL_BUDGET, (
        f"{total} characters > the stated total of {TOTAL_BUDGET}"
    )


def test_the_measure_reads_a_folded_description(tmp_path) -> None:
    skill = tmp_path / "SKILL.md"
    skill.write_text(
        "---\nname: x\ndescription: >\n  one two\n  three\n---\nbody\n",
        encoding="utf-8",
    )
    assert _cost(skill) == len("one two three")
