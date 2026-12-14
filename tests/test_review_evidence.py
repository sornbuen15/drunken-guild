# mypy: ignore-errors
"""DG-567. A review's evidence is re-run at the PR head and reported in one fixed shape.

The worker used to report its own evidence and the reviewer read it without re-running it, so a
review could pass a branch head nobody had checked. A review now carries one ``review-evidence``
block: the PR head it was run at and, for every check, the command, its exit code, the last output
lines and ``git rev-parse HEAD``. ``drunken-doctor --review FILE --head SHA`` rejects a review
whose SHA is not the PR head, or whose checks lack a command or an exit code.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from core import doctor, review_evidence

HEAD = "a" * 40
OTHER = "b" * 40
SKILLS = Path(__file__).resolve().parent.parent / "skills"


def _check(**overrides):
    check = {
        "command": "uv run pytest -q",
        "exit_code": 0,
        "tail": "10 passed",
        "head": HEAD,
    }
    check.update(overrides)
    return check


def _review(checks=None, pr_head=HEAD, prose="## Verdict\nPASS\n") -> str:
    block = {"pr_head": pr_head, "checks": checks if checks is not None else [_check()]}
    return f"{prose}\n```review-evidence\n{json.dumps(block, indent=2)}\n```\n"


def test_a_review_at_the_pr_head_is_accepted() -> None:
    assert review_evidence.problems(_review(), HEAD) == []


def test_a_review_whose_sha_differs_from_the_pr_head_is_rejected() -> None:
    found = review_evidence.problems(_review(pr_head=OTHER), HEAD)
    assert any("PR head" in p for p in found)


def test_a_check_run_at_another_commit_is_rejected() -> None:
    found = review_evidence.problems(_review([_check(), _check(head=OTHER)]), HEAD)
    assert any("check 2" in p and "head" in p for p in found)


@pytest.mark.parametrize("missing", ["command", "exit_code"])
def test_a_check_without_command_or_exit_code_is_rejected(missing) -> None:
    check = _check()
    del check[missing]
    found = review_evidence.problems(_review([check]), HEAD)
    assert any(missing in p for p in found)


@pytest.mark.parametrize(
    "bad",
    [
        {"command": ""},
        {"command": "   "},
        {"exit_code": "0"},
        {"exit_code": True},
        {"exit_code": None},
    ],
)
def test_an_empty_command_or_a_non_integer_exit_code_is_rejected(bad) -> None:
    assert review_evidence.problems(_review([_check(**bad)]), HEAD)


def test_a_check_without_output_or_head_is_rejected() -> None:
    check = _check()
    del check["tail"], check["head"]
    found = review_evidence.problems(_review([check]), HEAD)
    assert any("tail" in p for p in found)
    assert any("head" in p for p in found)


def test_a_review_with_no_checks_is_rejected() -> None:
    assert review_evidence.problems(_review([]), HEAD)


def test_a_review_with_no_evidence_block_is_rejected() -> None:
    found = review_evidence.problems("## Verdict\nPASS, all tests green.\n", HEAD)
    assert any("review-evidence" in p for p in found)


def test_two_evidence_blocks_are_rejected() -> None:
    assert review_evidence.problems(_review() + _review(), HEAD)


def test_a_block_that_is_not_json_is_rejected() -> None:
    text = "```review-evidence\npr_head: abc\n```\n"
    assert review_evidence.problems(text, HEAD)


@pytest.mark.parametrize("head", ["", "abc123", "A" * 40, "g" * 40])
def test_the_head_to_compare_against_must_be_a_full_sha(head) -> None:
    assert review_evidence.problems(_review(), head)


def test_a_short_sha_in_the_review_is_rejected() -> None:
    assert review_evidence.problems(_review(pr_head=HEAD[:7]), HEAD)


def test_doctor_review_exits_0_on_valid_evidence(tmp_path, monkeypatch, capsys) -> None:
    review = tmp_path / "review.md"
    review.write_text(_review(), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["drunken-doctor", "--review", str(review), "--head", HEAD]
    )
    assert doctor.main() == 0


def test_doctor_review_exits_1_and_names_the_problem(
    tmp_path, monkeypatch, capsys
) -> None:
    review = tmp_path / "review.md"
    review.write_text(_review(pr_head=OTHER), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["drunken-doctor", "--review", str(review), "--head", HEAD]
    )
    assert doctor.main() == 1
    assert "PR head" in capsys.readouterr().out


def test_doctor_review_needs_a_head(tmp_path, monkeypatch) -> None:
    review = tmp_path / "review.md"
    review.write_text(_review(), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["drunken-doctor", "--review", str(review)])
    with pytest.raises(SystemExit):
        doctor.main()


# --- the rule is stated once ------------------------------------------------------------------

RULE_FILE = SKILLS / "roles" / "reviewer" / "references" / "evidence.md"


def test_the_evidence_rule_lives_in_one_reference_file() -> None:
    text = RULE_FILE.read_text(encoding="utf-8")
    assert "```review-evidence" in text
    assert "drunken-doctor --review" in text


@pytest.mark.parametrize("skill", ["roles/reviewer/SKILL.md", "roles/worker/SKILL.md"])
def test_worker_and_reviewer_point_at_it_without_restating_it(skill) -> None:
    text = (SKILLS / skill).read_text(encoding="utf-8")
    assert "references/evidence.md" in text
    assert "```review-evidence" not in text
    assert "drunken-doctor --review" not in text


def test_a_block_hidden_in_an_html_comment_does_not_count() -> None:
    hidden = "## Verdict\nPASS\n<!--\n" + _review() + "-->\n"
    found = review_evidence.problems(hidden, HEAD)
    assert any("found 0" in p for p in found)
