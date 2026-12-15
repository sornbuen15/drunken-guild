# mypy: ignore-errors
"""DG-589. Pins the seven ordered principles in `AGENTS.md`'s `## Principles`
section: their names, their numbering, their order, and the sentence that
states the conflict order between them.

Each mutation case below is the same shape as the proof tests already in
`test_agents_md.py` for the guild block (DG-396): build a mutated copy of the
real section text and show the checker used by the positive tests above flags
it. That is the "observe red" evidence for a change nobody should be able to
make silently -- removing a principle, reordering two, renaming one, or
dropping the conflict-order sentence.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The seven principle names, in the order they must appear. Each is the bold
#: lead-in of its numbered item in `AGENTS.md`, with the trailing period
#: stripped.
PRINCIPLE_ORDER = [
    "Safety",
    "Owner's instruction",
    "Evidence",
    "Ticket and role scope",
    "Correct first, then fast",
    "Report for a decision",
    "Own it from start to finish",
]

#: The sentence stating how the first five principles resolve a conflict, and
#: that items 6 and 7 are practice rather than ranked against the other five.
CONFLICT_SENTENCE = (
    "Order when they conflict: 1 > 2 > 3 > 4 > 5. Items 6 and 7 are practice, "
    "not in conflict."
)

_HEADING = "## Principles"
_ITEM_RE = re.compile(r"^(\d+)\.\s+\*\*([^*]+)\.\*\*", re.MULTILINE)


def principles_section(text: str) -> str:
    """The body of the `## Principles` section: from just after its heading
    up to the next `## ` heading or `---` separator, whichever comes first.

    Raises ``ValueError`` (via ``str.index``) when the heading is missing --
    deleting the whole section is a mutation too, and should fail loudly
    rather than return an empty section that then "has no principles" for
    reasons that look unrelated.
    """
    start = text.index(_HEADING) + len(_HEADING)
    rest = text[start:]
    end = len(rest)
    for marker in ("\n## ", "\n---"):
        idx = rest.find(marker)
        if idx != -1 and idx < end:
            end = idx
    return rest[:end]


def numbered_principle_items(section: str) -> list[tuple[int, str]]:
    """``(number, name)`` for each numbered item, in file order -- not
    re-sorted by number, so a reordered pair of items is visible as a name
    list that no longer matches :data:`PRINCIPLE_ORDER`, independently of
    whatever numbers now label them."""
    return [(int(m.group(1)), m.group(2)) for m in _ITEM_RE.finditer(section)]


def _real_section() -> str:
    text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    return principles_section(text)


def _item_lines(section: str) -> list[str]:
    return [line for line in section.splitlines() if _ITEM_RE.match(line)]


# --- Positive pins -----------------------------------------------------


def test_agents_md_has_a_principles_section() -> None:
    text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert _HEADING in text


def test_principles_are_present_in_order() -> None:
    names = [name for _, name in numbered_principle_items(_real_section())]
    assert names == PRINCIPLE_ORDER


def test_principles_are_numbered_one_through_seven_in_file_order() -> None:
    numbers = [n for n, _ in numbered_principle_items(_real_section())]
    assert numbers == [1, 2, 3, 4, 5, 6, 7]


def test_principles_section_states_the_conflict_order() -> None:
    assert CONFLICT_SENTENCE in _real_section()


def test_principles_section_has_exactly_seven_items() -> None:
    assert len(_item_lines(_real_section())) == 7


# --- Mutation proof: each one must flip a check above from green to red ---


def test_removing_a_principle_is_caught() -> None:
    section = _real_section()
    lines = _item_lines(section)
    # Drop item 4 ("Ticket and role scope") entirely, as a real edit would.
    mutated = section.replace(lines[3] + "\n", "", 1)

    names = [name for _, name in numbered_principle_items(mutated)]
    assert names != PRINCIPLE_ORDER
    assert len(_item_lines(mutated)) == 6


def test_reordering_two_principles_is_caught() -> None:
    section = _real_section()
    lines = _item_lines(section)
    first, second = lines[0], lines[1]
    placeholder = "\x00SWAP\x00"
    mutated = (
        section.replace(first, placeholder, 1)
        .replace(second, first, 1)
        .replace(placeholder, second, 1)
    )

    names = [name for _, name in numbered_principle_items(mutated)]
    assert names != PRINCIPLE_ORDER
    assert names[0] == PRINCIPLE_ORDER[1]
    assert names[1] == PRINCIPLE_ORDER[0]


def test_renaming_a_principle_is_caught() -> None:
    section = _real_section()
    mutated = section.replace("**Safety.**", "**Security Basics.**", 1)

    names = [name for _, name in numbered_principle_items(mutated)]
    assert names != PRINCIPLE_ORDER
    assert "Safety" not in names
    assert "Security Basics" in names


def test_deleting_the_conflict_order_sentence_is_caught() -> None:
    section = _real_section()
    mutated = section.replace(CONFLICT_SENTENCE, "", 1)

    assert CONFLICT_SENTENCE not in mutated
