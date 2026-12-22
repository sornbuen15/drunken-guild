# mypy: ignore-errors
"""DG-571. The local-CI hand-off rule is stated once, in the build skill's reference.

The audit found it restated in six places, each a little differently: when a report is current,
which profile runs, what to do when local CI is unavailable. Now
``skills/flow/build/references/local-ci-handoff.md`` states it and the others point there, so a
change to the rule happens in one file.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOME = ROOT / "skills" / "flow" / "build" / "references" / "local-ci-handoff.md"
SOURCES = [ROOT / "skills", ROOT / "agents", ROOT / "plugins" / "drunken-extras"]

#: Wording that only the rule itself uses: the profile it runs, the pass condition, the SHA field.
RULE_WORDS = [r"--profile full", r"overall=pass", r"revision\.sha", r"\bci verify\b"]

POINTERS = [
    "skills/documents/concise-docs/references/pull-request.md",
    "skills/flow/audit/SKILL.md",
    "skills/flow/build/SKILL.md",
    "skills/roles/reviewer/SKILL.md",
    "skills/workflow/git-workflow/SKILL.md",
]


def test_the_rule_is_in_its_home() -> None:
    text = HOME.read_text(encoding="utf-8")
    for pattern in (r"--profile full", r"overall=pass", r"\bci verify\b"):
        assert re.search(pattern, text), pattern


@pytest.mark.parametrize("pattern", RULE_WORDS)
def test_no_other_document_restates_it(pattern) -> None:
    found = [
        str(p.relative_to(ROOT))
        for root in SOURCES
        for p in root.rglob("*.md")
        if p != HOME and re.search(pattern, p.read_text(encoding="utf-8"))
    ]
    assert not found, f"{pattern!r} restated in {found}"


@pytest.mark.parametrize("rel", POINTERS)
def test_the_others_point_at_it(rel) -> None:
    assert "local-ci-handoff.md" in (ROOT / rel).read_text(encoding="utf-8")
