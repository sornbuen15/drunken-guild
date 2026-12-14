# mypy: ignore-errors
"""DG-569. The project CI template enforces every gate the workflow names, read-only.

``templates/ci/project-gates.yml`` is what a project copies. These checks hold it to the ticket:
one job per gate under a stable check name, nothing allowed to fail quietly, read-only
permissions, Linux runners, and a coverage step that runs the gate script with branch coverage.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "templates" / "ci" / "project-gates.yml"
DOC = ROOT / "templates" / "ci" / "project-gates.md"
WORKFLOW = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
JOBS = WORKFLOW["jobs"]
GATES = {"lint", "types", "test", "secrets", "audit", "sast"}


def _runs(job: str) -> str:
    return "\n".join(step.get("run", "") for step in JOBS[job]["steps"])


def test_one_job_per_gate_named_as_the_ruleset_requires() -> None:
    assert set(JOBS) == GATES
    assert all(JOBS[name].get("name") == name for name in GATES)


def test_it_runs_on_every_pull_request() -> None:
    triggers = WORKFLOW.get("on") or WORKFLOW.get(True)
    assert "pull_request" in triggers


def test_permissions_are_read_only() -> None:
    assert WORKFLOW["permissions"] == {"contents": "read"}
    assert not any("permissions" in job for job in JOBS.values())


@pytest.mark.parametrize("job", sorted(GATES))
def test_every_job_runs_on_linux_with_a_timeout_and_cannot_fail_quietly(job) -> None:
    spec = JOBS[job]
    assert spec["runs-on"] == "ubuntu-latest"
    assert spec.get("timeout-minutes")
    assert "continue-on-error" not in spec
    assert not any(step.get("continue-on-error") for step in spec["steps"])
    assert "|| true" not in _runs(job)


def test_the_coverage_gate_runs_with_branch_coverage() -> None:
    runs = _runs("test")
    assert "--cov-branch" in runs
    assert "scripts/check_coverage_gate.py" in runs
    assert "--domain" in runs and "--floor" in runs and "--source" in runs


def test_the_gate_script_it_names_exists() -> None:
    assert (ROOT / "scripts" / "check_coverage_gate.py").is_file()


@pytest.mark.parametrize(
    ("job", "tool"),
    [
        ("audit", "pip-audit --strict"),
        ("sast", "bandit"),
        ("lint", "ruff check"),
        ("types", "mypy"),
    ],
)
def test_each_gate_runs_its_tool(job, tool) -> None:
    assert tool in _runs(job)


def test_the_secret_scan_reads_full_history() -> None:
    steps = JOBS["secrets"]["steps"]
    assert steps[0]["with"]["fetch-depth"] == 0
    assert any("gitleaks" in step.get("uses", "") for step in steps)


def test_the_doc_names_every_check_and_the_owner_settings() -> None:
    text = DOC.read_text(encoding="utf-8")
    for name in GATES:
        assert f"`{name}`" in text
    assert "ruleset" in text.lower()
    assert "CODEOWNERS" in text
