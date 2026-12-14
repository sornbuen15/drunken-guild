"""Fail when a change removes, renumbers or reuses a requirement id (DG-588).

A requirement id is allocated once. A dropped requirement keeps its heading,
struck through, so the id stays visible; a new requirement takes the next
number above the highest one ever used. This compares the PRD at ``--base``
with the PRD in the working tree and reports every id that breaks that.

Usage: python scripts/check_requirement_ids.py --base <rev> [--repo DIR] [--prd PATH]

Exit 0 when every id holds, 1 when one does not, 2 on a usage error. A base
that is all zeros, unknown, or has no PRD is treated as no base: only
duplicate ids are checked then.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HEADING = re.compile(r"^### (?:~~)?REQ-(\d{3,})\b", re.MULTILINE)


def _ids(text: str) -> list[int]:
    return [int(number) for number in HEADING.findall(text)]


def _label(number: int) -> str:
    return f"REQ-{number:03d}"


def problems(base: str | None, head: str) -> list[str]:
    """Every way *head* breaks the ids *base* allocated."""
    found: list[str] = []
    head_ids = _ids(head)
    for number, count in sorted(Counter(head_ids).items()):
        if count > 1:
            found.append(f"{_label(number)} appears twice or more")
    if base is None:
        return found
    base_ids = set(_ids(base))
    for number in sorted(base_ids - set(head_ids)):
        found.append(
            f"{_label(number)} was removed or renumbered; strike it through instead"
        )
    highest = max(base_ids, default=0)
    for number in sorted(set(head_ids) - base_ids):
        if number < highest:
            found.append(
                f"{_label(number)} is reused below the highest id {_label(highest)}; "
                f"use {_label(highest + 1)} or above"
            )
    return found


def _base_text(repo: Path, base: str, prd: str) -> str | None:
    if not base.strip("0"):
        return None
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{base}:{prd}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout if result.returncode == 0 else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="revision the change starts from")
    parser.add_argument("--repo", default=".", help="repository root")
    parser.add_argument("--prd", default=".ai/PRD.md", help="PRD path inside the repo")
    args = parser.parse_args(argv)
    repo = Path(args.repo)
    head_path = repo / args.prd
    if not head_path.is_file():
        print(f"no PRD at {args.prd}; nothing to check")
        return 0
    head = head_path.read_text(encoding="utf-8")
    found = problems(_base_text(repo, args.base, args.prd), head)
    for problem in found:
        print(f"requirement ids: {problem}")
    if not found:
        print(f"requirement ids: {len(set(_ids(head)))} ids hold")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
