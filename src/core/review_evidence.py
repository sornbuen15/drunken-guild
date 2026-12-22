"""Check a review's evidence block against the pull request head (DG-567).

A review carries exactly one fenced ``review-evidence`` block holding JSON::

    {"pr_head": "<40-hex SHA>",
     "checks": [{"command": "...", "exit_code": 0, "tail": "...", "head": "<40-hex SHA>"}]}

:func:`problems` lists every reason the block does not prove the checks were re-run at the PR head.
``drunken-doctor --review FILE --head SHA`` prints them and exits 1 when there are any. The rule
itself, for people and agents, is ``skills/roles/reviewer/references/evidence.md``.
"""

from __future__ import annotations

import json
import re
from typing import Any, Final

_BLOCK: Final = re.compile(r"^```review-evidence[ \t]*\n(.*?)^```[ \t]*$", re.M | re.S)
_FULL_SHA: Final = re.compile(r"[0-9a-f]{40}")
#: A block inside an HTML comment does not render, so a reader would see no evidence at all.
_HTML_COMMENT: Final = re.compile(r"<!--.*?-->", re.S)


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and _FULL_SHA.fullmatch(value) is not None


def _check_problems(index: int, check: Any, pr_head: str) -> list[str]:
    label = f"check {index}"
    if not isinstance(check, dict):
        return [f"{label} is not an object"]
    found: list[str] = []
    command = check.get("command")
    if not isinstance(command, str) or not command.strip():
        found.append(f"{label} has no command")
    exit_code = check.get("exit_code")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        found.append(f"{label} has no integer exit_code")
    tail = check.get("tail")
    if not isinstance(tail, str) or not tail.strip():
        found.append(f"{label} has no tail (the last output lines)")
    head = check.get("head")
    if not _is_sha(head):
        found.append(f"{label} has no full head SHA (git rev-parse HEAD)")
    elif head != pr_head:
        found.append(f"{label} ran at head {head}, not the PR head {pr_head}")
    return found


def problems(review_text: str, pr_head: str) -> list[str]:
    """Every reason *review_text*'s evidence does not show checks re-run at *pr_head*."""
    if not _is_sha(pr_head):
        return [
            f"the PR head to compare against must be a full lowercase SHA, got {pr_head!r}"
        ]
    blocks = _BLOCK.findall(_HTML_COMMENT.sub("", review_text))
    if len(blocks) != 1:
        return [f"expected exactly one ```review-evidence block, found {len(blocks)}"]
    try:
        data = json.loads(blocks[0])
    except ValueError as exc:
        return [f"the review-evidence block is not JSON: {exc}"]
    if not isinstance(data, dict):
        return ["the review-evidence block must be a JSON object"]
    found: list[str] = []
    reviewed = data.get("pr_head")
    if not _is_sha(reviewed):
        found.append("pr_head is not a full SHA")
    elif reviewed != pr_head:
        found.append(f"the review was run at {reviewed}, not the PR head {pr_head}")
    checks = data.get("checks")
    if not isinstance(checks, list) or not checks:
        found.append("checks is empty: a review re-runs at least one check")
        return found
    for index, check in enumerate(checks, start=1):
        found.extend(_check_problems(index, check, pr_head))
    return found
