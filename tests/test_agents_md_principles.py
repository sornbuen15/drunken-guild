# mypy: ignore-errors
"""DG-589. Pins the seven ordered principles in both `AGENTS.md`'s own
`## Principles` section and the copy `drunken-init` writes into every new
project (`src/core/templates/AGENTS.md`): their names, their numbering,
their order, and the sentence that states the conflict order between them --
plus that the two sections read identically, word for word.

Each mutation case below is the same shape as the proof tests already in
`test_agents_md.py` for the guild block (DG-396): build a mutated copy of the
real section text and show the checker used by the positive tests above flags
it. That is the "observe red" evidence for a change nobody should be able to
make silently -- removing a principle, reordering two, renaming one, or
dropping the conflict-order sentence -- in either file.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

#: Both files that must carry the identical `## Principles` section: this
#: repository's own instructions, and the template `drunken-init` writes into
#: a new project (`core.scaffold.agents_md`, DG-392).
ROOT_AGENTS_MD = REPO_ROOT / "AGENTS.md"
TEMPLATE_AGENTS_MD = REPO_ROOT / "src" / "core" / "templates" / "AGENTS.md"
PRINCIPLE_FILES = (ROOT_AGENTS_MD, TEMPLATE_AGENTS_MD)
PRINCIPLE_FILE_IDS = ("root", "template")

#: The seven principle names, in the order they must appear. Each is the bold
#: lead-in of its numbered item, with the trailing period stripped.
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


def _section_of(path: Path) -> str:
    return principles_section(path.read_text(encoding="utf-8"))


def _item_lines(section: str) -> list[str]:
    return [line for line in section.splitlines() if _ITEM_RE.match(line)]


# --- Positive pins, for each file ---------------------------------------


@pytest.mark.parametrize("path", PRINCIPLE_FILES, ids=PRINCIPLE_FILE_IDS)
def test_file_has_a_principles_section(path: Path) -> None:
    assert _HEADING in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("path", PRINCIPLE_FILES, ids=PRINCIPLE_FILE_IDS)
def test_principles_are_present_in_order(path: Path) -> None:
    names = [name for _, name in numbered_principle_items(_section_of(path))]
    assert names == PRINCIPLE_ORDER


@pytest.mark.parametrize("path", PRINCIPLE_FILES, ids=PRINCIPLE_FILE_IDS)
def test_principles_are_numbered_one_through_seven_in_file_order(path: Path) -> None:
    numbers = [n for n, _ in numbered_principle_items(_section_of(path))]
    assert numbers == [1, 2, 3, 4, 5, 6, 7]


@pytest.mark.parametrize("path", PRINCIPLE_FILES, ids=PRINCIPLE_FILE_IDS)
def test_principles_section_states_the_conflict_order(path: Path) -> None:
    assert CONFLICT_SENTENCE in _section_of(path)


@pytest.mark.parametrize("path", PRINCIPLE_FILES, ids=PRINCIPLE_FILE_IDS)
def test_principles_section_has_exactly_seven_items(path: Path) -> None:
    assert len(_item_lines(_section_of(path))) == 7


def test_root_and_template_principles_sections_are_identical() -> None:
    """DG-589 scope extension: the Boss-approved text is carried into the
    template `drunken-init` writes for every new project, word for word --
    not merely a section with the same names, but the same bytes."""
    root_section = _section_of(ROOT_AGENTS_MD)
    template_section = _section_of(TEMPLATE_AGENTS_MD)
    assert template_section == root_section


# --- Mutation proof: each one must flip a check above from green to red,
#     for either file -------------------------------------------------------


@pytest.mark.parametrize("path", PRINCIPLE_FILES, ids=PRINCIPLE_FILE_IDS)
def test_removing_a_principle_is_caught(path: Path) -> None:
    section = _section_of(path)
    lines = _item_lines(section)
    # Drop item 4 ("Ticket and role scope") entirely, as a real edit would.
    mutated = section.replace(lines[3] + "\n", "", 1)

    names = [name for _, name in numbered_principle_items(mutated)]
    assert names != PRINCIPLE_ORDER
    assert len(_item_lines(mutated)) == 6


@pytest.mark.parametrize("path", PRINCIPLE_FILES, ids=PRINCIPLE_FILE_IDS)
def test_reordering_two_principles_is_caught(path: Path) -> None:
    section = _section_of(path)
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


@pytest.mark.parametrize("path", PRINCIPLE_FILES, ids=PRINCIPLE_FILE_IDS)
def test_renaming_a_principle_is_caught(path: Path) -> None:
    section = _section_of(path)
    mutated = section.replace("**Safety.**", "**Security Basics.**", 1)

    names = [name for _, name in numbered_principle_items(mutated)]
    assert names != PRINCIPLE_ORDER
    assert "Safety" not in names
    assert "Security Basics" in names


@pytest.mark.parametrize("path", PRINCIPLE_FILES, ids=PRINCIPLE_FILE_IDS)
def test_deleting_the_conflict_order_sentence_is_caught(path: Path) -> None:
    section = _section_of(path)
    mutated = section.replace(CONFLICT_SENTENCE, "", 1)

    assert CONFLICT_SENTENCE not in mutated


def test_identity_check_catches_a_divergence_between_the_two_files() -> None:
    """Proof for `test_root_and_template_principles_sections_are_identical`:
    a one-word divergence in a scratch copy of the template section must be
    caught, the same way a real edit to only one of the two files would be."""
    root_section = _section_of(ROOT_AGENTS_MD)
    diverged = root_section.replace("**Safety.**", "**Safety Basics.**", 1)
    assert diverged != root_section
