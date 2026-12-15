# mypy: ignore-errors
"""DG-569. The project CI template enforces every gate the workflow names, read-only.

``templates/ci/project-gates.yml`` is what a project copies. These checks hold it to the ticket:
one job per gate under a stable check name, nothing allowed to fail quietly, read-only
permissions, Linux runners, and a coverage step that runs the gate script with branch coverage.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "templates" / "ci" / "project-gates.yml"
DOC = ROOT / "templates" / "ci" / "project-gates.md"
WORKFLOW = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
JOBS = WORKFLOW["jobs"]
GATES = {"lint", "types", "test", "secrets", "audit", "sast"}
GATE_JOB = "gate"


def _runs(job: str) -> str:
    return "\n".join(step.get("run", "") for step in JOBS[job]["steps"])


def test_one_job_per_gate_named_as_the_ruleset_requires() -> None:
    assert GATES <= set(JOBS)
    assert all(JOBS[name].get("name") == name for name in GATES)


def test_every_gate_job_is_a_dependency_of_gate() -> None:
    """DG-606: the ruleset requires only `gate`, so `gate` must stand in for
    every one of the six jobs above -- a new gate added here with no matching
    entry in `gate`'s `needs` would be enforced by nothing a ruleset can see."""
    assert set(JOBS[GATE_JOB]["needs"]) == GATES


def _gate_job_is_valid(workflow: dict[str, Any], needed: set[str]) -> bool:
    """Mirrors what a ruleset actually depends on `gate` to guarantee: it
    covers every needed job and GitHub can never skip it out from under a
    failed or cancelled dependency."""
    jobs = workflow["jobs"]
    if GATE_JOB not in jobs:
        return False
    gate = jobs[GATE_JOB]
    if set(gate.get("needs", [])) != needed:
        return False
    if gate.get("if") != "always()":
        return False
    return True


def test_gate_job_covers_every_job_and_cannot_be_skipped() -> None:
    assert _gate_job_is_valid(WORKFLOW, GATES)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda jobs: jobs[GATE_JOB]["needs"].remove("audit"),
        lambda jobs: jobs[GATE_JOB].pop("if"),
    ],
    ids=["drops-a-needed-job", "drops-always"],
)
def test_gate_validator_catches_the_mutation_it_exists_to_catch(mutate) -> None:
    """Red-then-green: the validator above must fail on exactly the two
    mistakes DG-606 names -- a job missing from `needs`, or a missing
    `if: always()` -- and the unmutated workflow proves it is not just always
    false."""
    mutated = copy.deepcopy(WORKFLOW)
    mutate(mutated["jobs"])
    assert not _gate_job_is_valid(mutated, GATES)
    assert _gate_job_is_valid(WORKFLOW, GATES)  # the real file still passes


def test_gate_job_fails_on_a_failure_or_cancellation_without_a_third_party_action() -> (
    None
):
    gate = JOBS[GATE_JOB]
    assert gate["name"] == GATE_JOB
    assert not any(step.get("uses") for step in gate["steps"])
    text = _runs(GATE_JOB)
    assert "needs.*.result" in text or "toJson(needs)" in text
    failing_step = next(s for s in gate["steps"] if s.get("run"))
    condition = failing_step.get("if", "")
    assert "failure" in condition
    assert "cancelled" in condition


def test_it_runs_on_every_pull_request() -> None:
    triggers = WORKFLOW.get("on") or WORKFLOW.get(True)
    assert "pull_request" in triggers


def test_permissions_are_read_only() -> None:
    assert WORKFLOW["permissions"] == {"contents": "read"}
    assert not any("permissions" in job for job in JOBS.values())


@pytest.mark.parametrize("job", sorted(GATES | {GATE_JOB}))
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
    for name in GATES | {GATE_JOB}:
        assert f"`{name}`" in text
    assert "ruleset" in text.lower()
    assert "CODEOWNERS" in text
    # DG-606: the doc must send the owner to the required-check setting that
    # actually works -- `gate` -- and say agents do not touch this setting.
    assert "gh api" in text
    assert "agents never change" in text.lower()
