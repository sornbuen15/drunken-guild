# mypy: ignore-errors
"""DG-563. Pins the Boss's decision on D1 (approved in chat, 2026-12-15): an
agent may open a pull request into `develop`, and into `main` for a release
after telling the Boss first; an agent never pushes to or merges into either
branch; a human reviews and merges; a release merges `develop` into `main`
with a merge commit, the version bump landing on `develop` first.

The previous, forbidding wording ("never open a pull request targeting
`main`") was rewritten unnoticed inside a 27-file commit (2f029d3,
2026-10-13). This test is what stops a repeat: it fails if AGENTS.md or the
git-workflow skill goes back to forbidding a PR into `main`, and it fails if
either file drops a key claim of the real rule.

DG-562 will move D1 (and D2-D9) into one pinned source, `.ai/DECISIONS.md`;
until that lands, AGENTS.md and the git-workflow skill each carry D1 directly
in their own words, and this test pins both copies independently.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
AGENTS_MD = ROOT / "AGENTS.md"
GIT_WORKFLOW = ROOT / "skills" / "workflow" / "git-workflow" / "SKILL.md"

# The sentence(s) that forbade the thing the Boss just approved. Either one
# landing back in a file is the regression DG-563 exists to catch.
OLD_RULE_PATTERNS = (
    "open a pull request targeting, or merge into `main`",
    "never open a pull request targeting",
)

# Key claims of the real rule, in each file's own words. Not identical
# phrasing between the two files on purpose -- AGENTS.md is the pointer-sized
# summary, the skill is the fuller policy -- but both must carry every claim.
AGENTS_MD_CLAIMS = (
    "pull request into `develop`",
    "into `main` for a release after telling\n  the Boss first",
    "never pushes to or merges into either branch",
    "merge commit, the version bump landing on\n  `develop` first",
)

GIT_WORKFLOW_CLAIMS = (
    "request targets `develop`",
    "pull request targeting `main` waits for the Boss's explicit go-ahead",
    "fenced by `drunken-hook` (Agent merge)",
    "version bump lands on `develop` through its own pull request",
)


def _normalize(text: str) -> str:
    """Collapses markdown's soft line wraps to single spaces so a claim
    written as one sentence still matches when the source wraps it across
    two lines."""
    return " ".join(text.split())


def _assert_rule_intact(text: str, claims: tuple[str, ...], label: str) -> None:
    normalized = _normalize(text)
    for old in OLD_RULE_PATTERNS:
        assert _normalize(old) not in normalized, (
            f"{label} forbids opening a pull request into `main` -- that is "
            f"the rule the Boss overturned on 2026-12-15: {old!r}"
        )
    for claim in claims:
        assert _normalize(claim) in normalized, (
            f"{label} is missing a key claim of the Boss's pull-request-into-main "
            f"rule: {claim!r}"
        )


def test_agents_md_states_the_pr_into_main_rule() -> None:
    _assert_rule_intact(
        AGENTS_MD.read_text(encoding="utf-8"), AGENTS_MD_CLAIMS, "AGENTS.md"
    )


def test_git_workflow_skill_states_the_pr_into_main_rule() -> None:
    _assert_rule_intact(
        GIT_WORKFLOW.read_text(encoding="utf-8"),
        GIT_WORKFLOW_CLAIMS,
        "git-workflow/SKILL.md",
    )


# --- red-then-green proof: the same assertion, run against a mutated copy,
# never against the real files on disk. -------------------------------------


def test_restoring_the_old_sentence_is_caught() -> None:
    """Red: splicing the overturned sentence back into a copy of AGENTS.md
    must fail the same check that passes against the real file."""
    text = AGENTS_MD.read_text(encoding="utf-8")
    mutated = (
        text + "\n\nNever push, open a pull request targeting, or merge into `main`.\n"
    )
    with pytest.raises(AssertionError):
        _assert_rule_intact(mutated, AGENTS_MD_CLAIMS, "AGENTS.md (mutated)")


def test_deleting_the_rule_is_caught() -> None:
    """Red: dropping the bullet that carries D1 out of a copy of AGENTS.md
    must fail the claims check -- the rule going missing is as much a
    regression as the old sentence coming back."""
    text = AGENTS_MD.read_text(encoding="utf-8")
    bullet_start = text.index("- **An agent may open a pull request into `develop`")
    bullet_end = text.index("\n- Do not commit, push, or open a pull request")
    mutated = text[:bullet_start] + text[bullet_end + 1 :]
    with pytest.raises(AssertionError):
        _assert_rule_intact(mutated, AGENTS_MD_CLAIMS, "AGENTS.md (mutated)")


def test_green_proof_the_real_files_pass() -> None:
    """The real files, unmutated, pass both checks -- the positive half of
    red-then-green, so a change to the assertion helper itself cannot drift
    silently from what is actually on disk."""
    _assert_rule_intact(
        AGENTS_MD.read_text(encoding="utf-8"), AGENTS_MD_CLAIMS, "AGENTS.md"
    )
    _assert_rule_intact(
        GIT_WORKFLOW.read_text(encoding="utf-8"),
        GIT_WORKFLOW_CLAIMS,
        "git-workflow/SKILL.md",
    )
