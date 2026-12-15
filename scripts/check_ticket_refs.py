#!/usr/bin/env python3
"""Fail a pull request when a line it ADDS cites a ticket or requirement id.

A comment, docstring or test description should say what the code does and
why, in words anyone can read without opening a tracker. A tracker reference
is neither: it names a record that may be private, renamed, or simply gone,
and it tells a reader nothing on its own. This repo already carries a large
number of these from before the rule existed; a ratchet lets that history
stay while refusing to grow it. Only lines a diff ADDS are read -- a removed
or unchanged line, and a line that merely moved because a file was renamed,
is never new, so it is never flagged.

The check reads a unified diff between two revisions, restricted to the
directories where this rule applies (``src/``, ``tests/``, ``scripts/``,
``templates/``, ``.github/`` -- any file type under them). A line within
that scope is flagged when it names a record from either of this repo's two
trackers -- a short letter prefix, a hyphen, then digits -- unless the same
line also carries the marker ``ticket-ref-ok: <reason>``
(in any comment syntax a language allows) with a non-empty reason -- the
escape for a fixture or a data file that must hold an id on purpose.

Usage: python scripts/check_ticket_refs.py --base <rev> [--head <rev>] [--repo DIR]

Exit 0 when nothing added cites an id, 1 when something does, 2 on a usage
error. A base that cannot be resolved -- a brand-new branch, an all-zero
revision -- means there is no range to read added lines from, so nothing is
flagged; that is a question for whatever check decides the range is real in
the first place, not this one.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass

#: The two tracker prefixes this rule fences, each followed by a hyphen and
#: digits. Word-bounded so a longer word carrying either prefix, or digits
#: trailing into more letters, never matches.
ID_RE = re.compile(r"\b(?:DG|REQ)-\d+\b")

#: The escape. Matched anywhere on the line, in any comment syntax -- the
#: text before and after it is never inspected, only what follows the colon.
MARKER_RE = re.compile(r"ticket-ref-ok:\s*(.*)")

#: Where this rule applies. Everything else -- docs, skills, agents,
#: README, CONTRIBUTING -- is prose that explains a decision, not code a
#: reviewer is reading under time pressure; it stays out of scope on
#: purpose.
SCOPE_PREFIXES = ("src/", "tests/", "scripts/", "templates/", ".github/")

_DIFF_GIT = re.compile(r"^diff --git a/.* b/(?P<path>.*)$")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<new_start>\d+)(?:,\d+)? @@")
_BINARY_MARKER = re.compile(r"^Binary files\b.*\bdiffer$")


@dataclass(frozen=True)
class AddedLine:
    """One line a diff adds, and where it lands in the new file."""

    path: str
    line_no: int
    text: str


def in_scope(path: str) -> bool:
    return path.startswith(SCOPE_PREFIXES)


def _marker_reason(line: str) -> str | None:
    """The text after ``ticket-ref-ok:``, or ``None`` when the line has no
    marker at all. An empty or whitespace-only reason is returned as ``""``,
    not ``None`` -- the caller decides that an empty reason does not grant
    the escape, which is a different thing from there being no marker."""
    match = MARKER_RE.search(line)
    if match is None:
        return None
    return match.group(1).strip()


def added_lines(diff_text: str) -> list[AddedLine]:
    """Every line *diff_text* (a ``git diff --unified=0`` unified diff)
    adds, paired with the path and line number it lands at in the new
    file.

    A binary file's changed bytes never appear in a unified diff -- git
    prints only the "Binary files ... differ" marker line -- so there is
    nothing to read there and it is skipped outright. A rename with no
    content change carries no hunk at all and so contributes nothing either
    way, which is already the rule this needs: nothing was added.
    """
    out: list[AddedLine] = []
    path: str | None = None
    new_line = 0
    binary = False
    for raw in diff_text.split("\n"):
        header = _DIFF_GIT.match(raw)
        if header is not None:
            path = header.group("path")
            binary = False
            continue
        if _BINARY_MARKER.match(raw):
            binary = True
            continue
        hunk = _HUNK.match(raw)
        if hunk is not None:
            new_line = int(hunk.group("new_start"))
            continue
        if path is None or binary:
            continue
        if raw.startswith("+++") or raw.startswith("---"):
            continue
        if raw.startswith("+"):
            out.append(AddedLine(path, new_line, raw[1:]))
            new_line += 1
    return out


def violations(lines: list[AddedLine]) -> list[str]:
    """One message per added line, in scope, that cites an id without a
    marked, non-empty reason to."""
    found: list[str] = []
    for line in lines:
        if not in_scope(line.path):
            continue
        if ID_RE.search(line.text) is None:
            continue
        reason = _marker_reason(line.text)
        if reason:
            continue
        found.append(
            f"{line.path}:{line.line_no}: cites a ticket or requirement id -- "
            "say what and why instead, not which record. Mark the line "
            "'ticket-ref-ok: <reason>' if it genuinely must hold the id."
        )
    return found


def diff_between(repo: str, base: str, head: str) -> str | None:
    """The unified, rename-aware, zero-context diff from *base* to *head*
    inside *repo*, or ``None`` when *base* cannot be resolved there at
    all."""
    result = subprocess.run(
        ["git", "-C", repo, "diff", "--no-color", "-M", "--unified=0", base, head],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout if result.returncode == 0 else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="revision the change starts from")
    parser.add_argument("--head", default="HEAD", help="revision the change ends at")
    parser.add_argument("--repo", default=".", help="repository root")
    args = parser.parse_args(argv)

    if not args.base.strip("0"):
        print("ticket refs: no base to compare against; nothing to check")
        return 0

    diff_text = diff_between(args.repo, args.base, args.head)
    if diff_text is None:
        print("ticket refs: base does not resolve here; nothing to check")
        return 0

    found = violations(added_lines(diff_text))
    for problem in found:
        print(f"ticket refs: {problem}")
    if not found:
        print("ticket refs: no added line cites a ticket or requirement id")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
