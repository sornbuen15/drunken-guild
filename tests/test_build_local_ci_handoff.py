"""Local CI is an optional early check; a result that is reported must be a true one."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "skills" / "flow" / "build" / "SKILL.md"
HANDOFF = BUILD.parent / "references" / "local-ci-handoff.md"
GIT_WORKFLOW = ROOT / "skills" / "workflow" / "git-workflow" / "SKILL.md"
REVIEWER = ROOT / "skills" / "roles" / "reviewer" / "SKILL.md"


def _flat(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").lower().split())


def test_a_pull_request_does_not_wait_for_local_ci() -> None:
    text = _flat(HANDOFF)

    assert "local ci is optional" in text
    assert "not a condition for opening a pull request" in text
    assert "required checks on the pull request decide" in text
    for old_requirement in (
        "never open a pr",
        "do not open the pr",
        "only after verification, open a pr",
    ):
        assert old_requirement not in text


def test_a_project_can_still_require_it() -> None:
    assert "a project that requires it says so in its own `agents.md`" in _flat(HANDOFF)


def test_the_documents_that_point_here_call_it_optional() -> None:
    assert "local ci is optional" in _flat(BUILD)
    assert "if local ci was run" in _flat(GIT_WORKFLOW)
    assert "the project's ci run" in _flat(REVIEWER)


def test_a_reported_result_is_tied_to_the_pushed_head() -> None:
    text = _flat(HANDOFF)

    steps = (
        "merge the latest pr base branch",
        "push the branch",
        "ci check --profile full",
        "ci verify <report.json> --json",
    )
    positions = [text.index(step) for step in steps]
    assert positions == sorted(positions)
    assert "report sha equals the current branch head" in text
    assert "a report for another sha is stale" in text


def test_a_check_that_did_not_run_is_never_reported_as_a_pass() -> None:
    text = _flat(HANDOFF)

    assert "`not_run`" in text and "reason" in text
    assert "local tests are not a ci pass" in text
