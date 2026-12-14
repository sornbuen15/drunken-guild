"""Fail a pull request whose branch or commit subjects break git-workflow (DG-588).

The branch is ``<type>/<optional TICKET-KEY->kebab-description>``; each commit
subject is ``<type>(<scope>): <description>``. The types are the ones
``skills/workflow/git-workflow/SKILL.md`` lists. Merge commits and commits by
a bot are not the author's own subject, so they are skipped.

Usage: python scripts/check_git_names.py --branch NAME [--commits BASE..HEAD] [--repo DIR]

Exit 0 when every name holds, 1 when one does not.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

BRANCH_TYPES = (
    "feat",
    "feature",
    "fix",
    "bugfix",
    "refactor",
    "docs",
    "chore",
    "release",
)
#: Branches a bot opens; their names are the bot's, not the author's.
BOT_BRANCH_PREFIXES = ("dependabot/",)
COMMIT_TYPES = ("feat", "fix", "refactor", "docs", "chore", "test")

BRANCH = re.compile(
    rf"^(?:{'|'.join(BRANCH_TYPES)})/(?:[A-Z][A-Z0-9]*-\d+-)?[a-z0-9]+(?:[.-][a-z0-9]+)*$"
)
SUBJECT = re.compile(rf"^(?:{'|'.join(COMMIT_TYPES)})(?:\([a-z0-9._/-]+\))?!?: \S")


def branch_problems(branch: str) -> list[str]:
    if branch.startswith(BOT_BRANCH_PREFIXES) or BRANCH.match(branch):
        return []
    return [
        f"branch {branch!r} is not <type>/<TICKET-KEY->?<kebab-description>, "
        f"type one of {', '.join(BRANCH_TYPES)}"
    ]


#: A subject should stay within this many characters; past it CI warns, and
#: does not fail (the Boss, 2026-12-14: "should not exceed", not "must not").
SUBJECT_SOFT_LIMIT = 72


def subject_warnings(subjects: list[tuple[str, str]]) -> list[str]:
    """*subjects* is ``(author, subject)`` per commit."""
    return [
        f"commit {subject!r} is {len(subject)} characters; "
        f"keep it within {SUBJECT_SOFT_LIMIT}"
        for author, subject in subjects
        if not author.endswith("[bot]") and len(subject) > SUBJECT_SOFT_LIMIT
    ]


def subject_problems(subjects: list[tuple[str, str]]) -> list[str]:
    """*subjects* is ``(author, subject)`` per commit."""
    return [
        f"commit {subject!r} is not <type>(<scope>): <description>, "
        f"type one of {', '.join(COMMIT_TYPES)}"
        for author, subject in subjects
        if not author.endswith("[bot]") and not SUBJECT.match(subject)
    ]


def _subjects(repo: str, commits: str) -> list[tuple[str, str]]:
    out = subprocess.run(
        ["git", "-C", repo, "log", "--no-merges", "--format=%an%x00%s", commits],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    return [tuple(line.split("\0", 1)) for line in out.splitlines() if "\0" in line]  # type: ignore[misc]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--branch", required=True)
    parser.add_argument("--commits", help="a BASE..HEAD range to check")
    parser.add_argument("--repo", default=".")
    args = parser.parse_args(argv)
    found = branch_problems(args.branch)
    if args.commits:
        subjects = _subjects(args.repo, args.commits)
        found += subject_problems(subjects)
        for warning in subject_warnings(subjects):
            print(f"git names: warning: {warning}")
    for problem in found:
        print(f"git names: {problem}")
    if not found:
        print("git names: branch and commit subjects hold")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
