from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL = REPO_ROOT / "skills" / "documents" / "concise-docs" / "SKILL.md"
REFERENCE = (
    REPO_ROOT
    / "skills"
    / "documents"
    / "concise-docs"
    / "references"
    / "pull-request.md"
)
HANDOFF = REPO_ROOT / "skills" / "flow" / "build" / "references" / "local-ci-handoff.md"


def test_concise_docs_routes_pull_request_descriptions_to_reference() -> None:
    text = " ".join(SKILL.read_text(encoding="utf-8").split()).lower()

    assert "pull-request.md" in text
    assert "pull request" in text


def test_pull_request_reference_separates_task_change_reason_and_checks() -> None:
    assert REFERENCE.is_file(), "concise-docs must provide the referenced PR shape"
    text = REFERENCE.read_text(encoding="utf-8").lower()

    assert "## what" in text
    assert "## why" in text
    assert "## checklist" in text
    assert "task:" in text
    assert "actual result" in text
    assert "- [ ] <check run>" in text
    assert "- [x] <" not in text


def test_pull_request_reference_records_verified_ci_evidence() -> None:
    """The PR shape records the local-CI evidence; the rule for when that evidence is current
    lives once in the build skill's local-ci-handoff reference (DG-571), so its details are
    checked there rather than restated here."""
    assert REFERENCE.is_file(), "concise-docs must provide the referenced PR shape"
    text = REFERENCE.read_text(encoding="utf-8").lower()

    assert "## evidence" in text
    for required_detail in (
        "profile and run id",
        "report sha and `overall` result",
        "verify outcome",
        "local-ci-handoff.md",
    ):
        assert required_detail in text

    rule = HANDOFF.read_text(encoding="utf-8").lower()
    for required_detail in (
        "ci verify",
        "sha equals the current branch head",
        "overall=pass",
        "skipped",
        "not_run",
        "selected local ci is unavailable",
        "project has not selected local ci, follow its normal pr workflow",
    ):
        assert required_detail in rule
