# mypy: ignore-errors
"""DG-569. The coverage gate a project's CI runs from the template.

``scripts/check_coverage_gate.py`` reads ``coverage json`` output and fails when domain code is
below 100% line-and-branch coverage, when the whole project is below its floor, when branch
coverage was not measured at all, or when a ``pragma: no cover`` gives no reason.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_coverage_gate as gate  # noqa: E402


def _report(tmp_path, files, totals=None, branch=True):
    def summary(pct):
        data = {"percent_covered": pct, "covered_lines": 10, "num_statements": 10}
        if branch:
            data.update({"num_branches": 4, "covered_branches": 4})
        return data

    report = {
        "meta": {"branch_coverage": branch},
        "files": {name: {"summary": summary(pct)} for name, pct in files.items()},
        "totals": summary(totals if totals is not None else min(files.values())),
    }
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


def _run(tmp_path, report, *extra):
    return gate.main(
        [str(report), "--domain", "src/app/domain", "--floor", "80", *extra]
    )


def test_a_fully_covered_domain_above_the_floor_passes(tmp_path) -> None:
    report = _report(
        tmp_path,
        {"src/app/domain/order.py": 100.0, "src/app/web/views.py": 85.0},
        totals=90.0,
    )
    assert _run(tmp_path, report) == 0


def test_domain_code_below_100_fails(tmp_path, capsys) -> None:
    report = _report(tmp_path, {"src/app/domain/order.py": 99.5}, totals=99.5)
    assert _run(tmp_path, report) == 1
    assert "src/app/domain/order.py" in capsys.readouterr().out


def test_a_project_below_its_floor_fails(tmp_path, capsys) -> None:
    report = _report(
        tmp_path,
        {"src/app/domain/order.py": 100.0, "src/app/web/views.py": 40.0},
        totals=70.0,
    )
    assert _run(tmp_path, report) == 1
    assert "floor" in capsys.readouterr().out


def test_coverage_without_branch_data_fails(tmp_path, capsys) -> None:
    report = _report(tmp_path, {"src/app/domain/order.py": 100.0}, branch=False)
    assert _run(tmp_path, report) == 1
    assert "branch" in capsys.readouterr().out


def test_no_domain_file_in_the_report_fails(tmp_path, capsys) -> None:
    report = _report(tmp_path, {"src/app/web/views.py": 100.0})
    assert _run(tmp_path, report) == 1
    assert "no file" in capsys.readouterr().out


def test_windows_separators_in_the_report_still_match_the_domain(tmp_path) -> None:
    report = _report(tmp_path, {"src\\app\\domain\\order.py": 99.0}, totals=99.0)
    assert _run(tmp_path, report) == 1


@pytest.mark.parametrize(
    ("line", "ok"),
    [
        ("    pass  # pragma: no cover - only reached on Windows", True),
        ("    pass  # pragma: no cover: the platform guard above excludes it", True),
        ("    pass  # pragma: no cover", False),
        ("    pass  # pragma: no cover -   ", False),
        ("    pass  # PRAGMA: NO COVER", False),
    ],
)
def test_every_exclusion_needs_a_reason(tmp_path, capsys, line, ok) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "mod.py").write_text(f"def f():\n{line}\n", encoding="utf-8")
    report = _report(tmp_path, {"src/app/domain/order.py": 100.0}, totals=100.0)
    assert _run(tmp_path, report, "--source", str(source)) == (0 if ok else 1)
    if not ok:
        assert "mod.py:2" in capsys.readouterr().out


def test_a_no_branch_pragma_needs_a_reason_too(tmp_path, capsys) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "mod.py").write_text(
        "if x:  # pragma: no branch\n    pass\n", encoding="utf-8"
    )
    report = _report(tmp_path, {"src/app/domain/order.py": 100.0}, totals=100.0)
    assert _run(tmp_path, report, "--source", str(source)) == 1
    assert "mod.py:1" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("pyproject.toml", '[tool.coverage.report]\nexclude_also = ["def __repr__"]\n'),
        (
            "pyproject.toml",
            '[tool.coverage.report]\nexclude_lines = ["raise NotImplementedError"]\n',
        ),
        (
            "pyproject.toml",
            '[tool.coverage.report]\npartial_branches = ["while True:"]\n',
        ),
        ("pyproject.toml", '[tool.coverage.run]\nomit = ["src/app/domain/*"]\n'),
        (".coveragerc", "[report]\nexclude_also =\n    def __repr__\n"),
        (".coveragerc", "[run]\nomit = src/app/domain/legacy.py\n"),
    ],
)
def test_an_exclusion_in_the_coverage_config_fails(
    tmp_path, capsys, name, text
) -> None:
    config = tmp_path / name
    config.write_text(text, encoding="utf-8")
    report = _report(tmp_path, {"src/app/domain/order.py": 100.0}, totals=100.0)
    assert _run(tmp_path, report, "--config", str(config)) == 1
    assert name in capsys.readouterr().out


@pytest.mark.parametrize(
    ("name", "text"),
    [
        (
            "pyproject.toml",
            '[tool.coverage.run]\nbranch = true\nomit = ["tests/*", "src/app/migrations/*"]\n',
        ),
        (".coveragerc", "[run]\nbranch = True\n"),
    ],
)
def test_a_config_that_excludes_nothing_from_the_domain_passes(
    tmp_path, name, text
) -> None:
    config = tmp_path / name
    config.write_text(text, encoding="utf-8")
    report = _report(tmp_path, {"src/app/domain/order.py": 100.0}, totals=100.0)
    assert _run(tmp_path, report, "--config", str(config)) == 0


def test_a_missing_config_file_is_not_an_error(tmp_path) -> None:
    report = _report(tmp_path, {"src/app/domain/order.py": 100.0}, totals=100.0)
    assert _run(tmp_path, report, "--config", str(tmp_path / ".coveragerc")) == 0
