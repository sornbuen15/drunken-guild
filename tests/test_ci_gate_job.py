# mypy: ignore-errors
"""`gate` in `.github/workflows/test.yml` is the one check a ruleset can require.

A ruleset cannot require `test (py3.12)` / `test (py3.13)`: on a docs-only change that matrix job
is skipped by its own `if:`, and GitHub reports the skipped check under the literal, unresolved
name `test (py${{ matrix.python-version }})`, a string no ruleset can ever match. `gate` exists to
be the one check a ruleset requires instead: it `needs` every gate that actually decides whether a
change is safe, always runs regardless of what they did, and fails when any of them failed or was
cancelled.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "test.yml"
WORKFLOW = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
JOBS = WORKFLOW["jobs"]
GATE_JOB = "gate"
# The jobs that decide whether a change is safe. `notify` is deliberately excluded: it only ever
# reports that the others passed, so making `gate` depend on it would be circular.
NEEDED = {"changes", "test", "clean-install", "security"}


def _gate_job_is_valid(workflow: dict[str, Any], needed: set[str]) -> bool:
    jobs = workflow["jobs"]
    if GATE_JOB not in jobs:
        return False
    gate = jobs[GATE_JOB]
    if set(gate.get("needs", [])) != needed:
        return False
    if gate.get("if") != "always()":
        return False
    return True


def test_gate_job_exists_and_is_named_gate() -> None:
    assert GATE_JOB in JOBS
    assert JOBS[GATE_JOB]["name"] == GATE_JOB


def test_gate_job_needs_every_decision_making_job() -> None:
    assert set(JOBS[GATE_JOB]["needs"]) == NEEDED


def test_gate_job_always_runs_so_it_can_never_be_skipped_with_its_dependencies() -> (
    None
):
    assert JOBS[GATE_JOB]["if"] == "always()"


def test_gate_job_is_structurally_valid() -> None:
    assert _gate_job_is_valid(WORKFLOW, NEEDED)


def test_gate_job_fails_on_failure_or_cancellation_without_a_third_party_action() -> (
    None
):
    gate = JOBS[GATE_JOB]
    assert not any(step.get("uses") for step in gate["steps"])
    failing_step = next(s for s in gate["steps"] if s.get("run"))
    condition = failing_step.get("if", "")
    assert "failure" in condition
    assert "cancelled" in condition
    assert "needs.*.result" in condition


def test_gate_job_is_never_itself_skipped_on_linux_with_no_quiet_failure() -> None:
    gate = JOBS[GATE_JOB]
    assert gate["runs-on"] == "ubuntu-latest"
    assert "continue-on-error" not in gate
    assert not any(step.get("continue-on-error") for step in gate["steps"])
    assert not any("|| true" in step.get("run", "") for step in gate["steps"])


def test_existing_jobs_keep_the_names_a_ruleset_already_requires() -> None:
    """Renaming or removing one of these would silently stop a ruleset from
    enforcing anything, since a ruleset matches on the check name alone."""
    assert {
        "changes",
        "test",
        "security",
        "clean-install",
        "notify",
        GATE_JOB,
    } == set(JOBS)


def test_notify_job_is_unchanged_by_gate() -> None:
    notify = JOBS["notify"]
    assert set(notify["needs"]) == {"changes", "test", "security", "clean-install"}


# --- Red-then-green: the validator above must catch a job dropped from `needs` ---
# --- and a missing `if: always()`, the two mistakes that would make it lie. ---


def _mutation_drops_a_needed_job(jobs: dict[str, Any]) -> None:
    jobs[GATE_JOB]["needs"].remove("security")


def _mutation_drops_always(jobs: dict[str, Any]) -> None:
    del jobs[GATE_JOB]["if"]


def test_validator_catches_a_needed_job_dropped_from_needs() -> None:
    mutated = copy.deepcopy(WORKFLOW)
    _mutation_drops_a_needed_job(mutated["jobs"])
    assert not _gate_job_is_valid(mutated, NEEDED)


def test_validator_catches_a_missing_always() -> None:
    mutated = copy.deepcopy(WORKFLOW)
    _mutation_drops_always(mutated["jobs"])
    assert not _gate_job_is_valid(mutated, NEEDED)


def test_validator_still_passes_the_real_unmutated_workflow() -> None:
    """Proves the two tests above fail because of the mutation, not because the
    validator is unconditionally false."""
    assert _gate_job_is_valid(WORKFLOW, NEEDED)
