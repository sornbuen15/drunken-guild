# mypy: ignore-errors
"""DG-588 (REQ-038): every never/must line in the AI layer is classified, and no
skill or agent restates a rule a fence already checks.

`docs/rule-classification.md` lists each line as written. A line classified
`fence` or `delete` must be gone from its file (the fence keeps one pointer
line instead); `principle`, `retire` and `not a rule` lines must still be there,
word for word, so the table never describes a file that has moved on.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TABLE = ROOT / "docs" / "rule-classification.md"
SCANNED = ("skills", "agents", "plugins/drunken-extras")
RULE_WORD = re.compile(r"\b(never|must|Never|Must|NEVER|MUST)\b")
STAYS = {"principle", "retire", "not a rule"}
GOES = {"fence", "delete"}
ROW = re.compile(r"^\| `(?P<file>[^`]+)` \| (?P<text>.*) \| (?P<cls>[a-z ]+) \| .* \|$")
CELL_PIPE = re.compile(r"\\\|")


def _rows() -> list[tuple[str, str, str]]:
    rows = []
    for line in TABLE.read_text(encoding="utf-8").splitlines():
        match = ROW.match(line)
        if match:
            text = html.unescape(CELL_PIPE.sub("|", match["text"]))
            rows.append((match["file"], text, match["cls"]))
    return rows


def _rule_lines() -> list[tuple[str, str]]:
    found = []
    for folder in SCANNED:
        for path in sorted((ROOT / folder).rglob("*.md")):
            rel = path.relative_to(ROOT).as_posix()
            for line in path.read_text(encoding="utf-8").splitlines():
                if RULE_WORD.search(line):
                    found.append((rel, line.strip()))
    return found


def test_the_table_uses_only_the_five_classes() -> None:
    rows = _rows()
    assert len(rows) > 300
    assert {cls for _f, _t, cls in rows} <= STAYS | GOES


def test_every_rule_line_is_classified_as_staying() -> None:
    classes = {(f, t): cls for f, t, cls in _rows()}
    unclassified = [line for line in _rule_lines() if line not in classes]
    restated = [line for line in _rule_lines() if classes.get(line) in GOES]
    assert unclassified == [], (
        "a never/must line not in docs/rule-classification.md; classify it as a fence, "
        f"a principle or delete it: {unclassified[:5]}"
    )
    assert restated == [], (
        f"classified as fence or delete, still in the file: {restated[:5]}"
    )


def test_no_row_describes_a_line_that_is_gone() -> None:
    present = set(_rule_lines())
    stale = [(f, t) for f, t, cls in _rows() if cls in STAYS and (f, t) not in present]
    assert stale == [], (
        f"update docs/rule-classification.md, the line changed: {stale[:5]}"
    )


#: The rule each fence checks, in the words a skill would use to restate it. A
#: pointer line ("... fenced by ...") names the fence and is allowed.
RESTATEMENTS = {
    "Agent merge": r"\b(never|do not|don't|must not)\s+(merge|push)\b|agents never merge",
    "Python on stdin": r"reads? (its|the) (script|program) from stdin|python -[`\s]",
    "Done needs review": r"skip\s+in review",
    "Requirement ids": r"\b(renumber|reuse)\b.{0,30}\bid",
    "Git names": r"(?-i:\bMUST follow\b|NEVER use:)",
    "Secrets in commits": r"never commit (a |api )?(secret|key|token|credential)",
    "Handoff note": r"never add it to git",
}
POINTER = re.compile(r"fenced by", re.IGNORECASE)


def _skill_and_agent_lines() -> list[tuple[str, str]]:
    found = []
    for folder in ("skills", "agents"):
        for path in sorted((ROOT / folder).rglob("*.md")):
            rel = path.relative_to(ROOT).as_posix()
            found.extend(
                (rel, line) for line in path.read_text(encoding="utf-8").splitlines()
            )
    return found


@pytest.mark.parametrize("fence", sorted(RESTATEMENTS))
def test_no_skill_or_agent_restates_a_fence(fence: str) -> None:
    pattern = re.compile(RESTATEMENTS[fence], re.IGNORECASE)
    restating = [
        f"{rel}: {line.strip()}"
        for rel, line in _skill_and_agent_lines()
        if pattern.search(line) and not POINTER.search(line)
    ]
    assert restating == [], (
        f"{fence} is fenced; point at its check instead: {restating[:5]}"
    )


def test_every_fence_named_in_a_pointer_exists() -> None:
    fences = (ROOT / "docs" / "fences.md").read_text(encoding="utf-8")
    named = set()
    for _rel, line in _skill_and_agent_lines():
        if POINTER.search(line):
            named.update(re.findall(r"\(([A-Z][a-z]+(?: [a-z]+)*)\)", line))
    missing = [name for name in sorted(named) if f"| {name} |" not in fences]
    assert named, "no pointer line found"
    assert missing == [], (
        f"pointer names a fence docs/fences.md does not list: {missing}"
    )
