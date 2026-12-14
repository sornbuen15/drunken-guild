"""The coverage gate a project's CI runs from ``templates/ci/project-gates.yml`` (DG-569).

Reads the JSON ``coverage json`` writes (run with branch coverage on) and fails when:

* any file under a ``--domain`` path is below 100% (lines and branches together);
* the project total is below ``--floor``;
* branch coverage was not measured, so 100% would mean lines only;
* no file under a ``--domain`` path is in the report (a gate that checks nothing);
* a ``pragma: no cover`` or ``pragma: no branch`` under ``--source`` gives no reason after it
  (``- why`` or ``: why``);
* the project's coverage configuration (``--config``: ``pyproject.toml`` or ``.coveragerc``)
  excludes code by its own pattern -- ``exclude_lines``, ``exclude_also`` or
  ``partial_branches`` -- since such an exclusion carries no reason where the code is.

Standard library only, so a project copies this one file and nothing else.

    python scripts/check_coverage_gate.py coverage.json --domain src/app/domain --floor 80 \\
        --source src
"""

from __future__ import annotations

import argparse
import configparser
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

_PRAGMA = re.compile(r"#\s*pragma:\s*no\s+(?:cover|branch)\b(?P<rest>.*)$", re.I)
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
                problems.append(f"{file}:{number}: coverage pragma without a reason")
    return problems


_EXCLUSION_KEYS = ("exclude_lines", "exclude_also", "partial_branches", "omit")


def _config_exclusions(config: Path) -> dict[str, Any]:
    """{key: value} for every exclusion key set in a coverage configuration file."""
    if config.suffix == ".toml":
        import tomllib

        data = tomllib.loads(config.read_text(encoding="utf-8"))
        tool = data.get("tool", {}).get("coverage", {})
        sections = [tool.get("report", {}), tool.get("run", {})]
        return {k: s[k] for s in sections for k in _EXCLUSION_KEYS if k in s}
    parser = configparser.ConfigParser()
    parser.read(config, encoding="utf-8")
    found: dict[str, Any] = {}
    for section in ("run", "report", "coverage:run", "coverage:report"):
        if parser.has_section(section):
            for key in _EXCLUSION_KEYS:
                if parser.has_option(section, key):
                    found[key] = parser.get(section, key)
    return found


def _omits_domain(value: Any, domains: list[str]) -> bool:
    """Would an ``omit`` value drop a file under a domain path from the report?"""
    import fnmatch

    patterns = value if isinstance(value, list) else str(value).split()
    prefixes = [_posix(d).rstrip("/") + "/" for d in domains]
    probes = [p + "probe.py" for p in prefixes]
    for pattern in (_posix(str(p)).strip() for p in patterns):
        if any(pattern.startswith(prefix) for prefix in prefixes):
            return True
        if any(fnmatch.fnmatch(probe, pattern) for probe in probes):
            return True
    return False


def _config_problems(config: Path, domains: list[str]) -> list[str]:
    """Exclusions that need a reason: every line/branch pattern, and an ``omit`` that reaches
    domain code (omitting tests or migrations elsewhere is fine)."""
    problems = []
    for key, value in _config_exclusions(config).items():
        if key == "omit" and not _omits_domain(value, domains):
            continue
        problems.append(
            f"{config}: {key} excludes code with no reason where it is; use a commented pragma"
        )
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
    parser.add_argument(
        "--config",
        action="append",
        default=[],
        help="Coverage configuration to check for exclusions (pyproject.toml, .coveragerc).",
    )
    args = parser.parse_args(argv)

    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    problems = _coverage_problems(report, args.domain, args.floor)
    if args.source:
        problems += _pragma_problems(Path(args.source))
    for config in args.config:
        if Path(config).is_file():
            problems += _config_problems(Path(config), args.domain)
    for problem in problems:
        print(f"FAIL  {problem}")
    if not problems:
        print("OK    coverage gate passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
