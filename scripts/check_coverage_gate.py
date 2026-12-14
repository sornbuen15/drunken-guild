"""The coverage gate a project's CI runs from ``templates/ci/project-gates.yml`` (DG-569).

Reads the JSON ``coverage json`` writes (run with branch coverage on) and fails when:

* any file under a ``--domain`` path is below 100% (lines and branches together);
* the project total is below ``--floor``;
* branch coverage was not measured, so 100% would mean lines only;
* no file under a ``--domain`` path is in the report (a gate that checks nothing);
* a ``pragma: no cover`` under ``--source`` gives no reason after it (``- why`` or ``: why``).

Standard library only, so a project copies this one file and nothing else.

    python scripts/check_coverage_gate.py coverage.json --domain src/app/domain --floor 80 \\
        --source src
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

_PRAGMA = re.compile(r"#\s*pragma:\s*no\s+cover\b(?P<rest>.*)$", re.I)
_REASON = re.compile(r"^\s*[-:]\s*\S")


def _posix(name: str) -> str:
    return name.replace("\\", "/").removeprefix("./")


def _coverage_problems(
    report: dict[str, Any], domains: list[str], floor: float
) -> list[str]:
    problems: list[str] = []
    totals = report.get("totals", {})
    if (
        not report.get("meta", {}).get("branch_coverage")
        or "num_branches" not in totals
    ):
        problems.append("branch coverage was not measured: run coverage with --branch")
    prefixes = [_posix(d).rstrip("/") + "/" for d in domains]
    in_domain = 0
    for name, data in sorted(report.get("files", {}).items()):
        path = _posix(name)
        if not any(path.startswith(p) for p in prefixes):
            continue
        in_domain += 1
        pct = float(data.get("summary", {}).get("percent_covered", 0.0))
        if pct < 100.0:
            problems.append(
                f"{path}: domain code at {pct:.2f}%, needs 100% lines and branches"
            )
    if domains and in_domain == 0:
        problems.append(f"no file under {', '.join(domains)} is in the report")
    total = float(totals.get("percent_covered", 0.0))
    if total < floor:
        problems.append(f"project total {total:.2f}% is below the floor of {floor:g}%")
    return problems


def _pragma_problems(source: Path) -> list[str]:
    problems: list[str] = []
    for file in sorted(source.rglob("*.py")):
        for number, line in enumerate(
            file.read_text(encoding="utf-8").splitlines(), start=1
        ):
            match = _PRAGMA.search(line)
            if match and not _REASON.match(match.group("rest")):
                problems.append(f"{file}:{number}: pragma: no cover without a reason")
    return problems


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", help="coverage json output")
    parser.add_argument(
        "--domain",
        action="append",
        default=[],
        help="Domain path; 100% required. Repeatable.",
    )
    parser.add_argument(
        "--floor", type=float, default=80.0, help="Minimum project total, percent."
    )
    parser.add_argument(
        "--source", help="Source tree to check pragma: no cover reasons in."
    )
    args = parser.parse_args(argv)

    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    problems = _coverage_problems(report, args.domain, args.floor)
    if args.source:
        problems += _pragma_problems(Path(args.source))
    for problem in problems:
        print(f"FAIL  {problem}")
    if not problems:
        print("OK    coverage gate passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
