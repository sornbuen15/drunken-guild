# mypy: ignore-errors
"""DG-566. The route hook may only suggest, and never suggests ``build`` or ``worker`` for a
question, an analysis, a review or a plan.

Measured 2026-12-05: the hook's suggestion was right in 16 of 28 prompts, and every miss that
mattered was a question routed to ``build``/``worker`` with an order attached (". Do this first,
then follow what it says."). These tests run the repository's own routing data --
``tests/routing/intent-authorization.json`` and ``tests/routing/scenarios.json`` -- through the
real matcher, with every name the keyword table can emit installed, so no case passes just
because a skill was missing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from core import install

ROUTING = Path(__file__).resolve().parent / "routing"
ROLES = {"worker", "reviewer", "manager"}
ACTION = re.compile(r"\b(build|worker)\b")


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    """Every name the keyword table can emit, installed; roles as both skill and agent."""
    root = tmp_path_factory.mktemp("route")
    skills, agents = root / "skills", root / "agents"
    agents.mkdir(parents=True)
    names = {n for row in install._load_route_table() for n in row.get("names", [])}
    assert {"build", "worker"} <= names
    for name in names:
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(
            f"---\nname: {name}\n---\n", encoding="utf-8"
        )
        if name in ROLES:
            (agents / f"{name}.md").write_text(
                f"---\nname: {name}\n---\n", encoding="utf-8"
            )
    return skills, agents


def _scenarios(file: str) -> list[dict]:
    return json.loads((ROUTING / file).read_text(encoding="utf-8"))["scenarios"]


NO_AUTHORITY = [
    s
    for s in _scenarios("intent-authorization.json")
    if s["authorizes_state_change"] is False
]
NOT_BUILD = [
    s
    for s in _scenarios("scenarios.json")
    if s["expect"].get("name") not in ("build", "worker")
]


def test_the_data_still_has_cases_to_check() -> None:
    assert len(NO_AUTHORITY) >= 6
    assert len(NOT_BUILD) >= 30


@pytest.mark.parametrize("scenario", NO_AUTHORITY, ids=lambda s: s["id"])
def test_no_authority_gets_no_build_or_worker(installed, scenario) -> None:
    text = install.route_text(scenario["request"], *installed)
    assert not ACTION.search(text), f"{scenario['id']}: {text!r}"


@pytest.mark.parametrize("scenario", NOT_BUILD, ids=lambda s: s["request"][:40])
def test_a_scenario_routed_elsewhere_gets_no_build_or_worker(
    installed, scenario
) -> None:
    text = install.route_text(scenario["request"], *installed)
    assert not ACTION.search(text), f"{scenario['request']!r}: {text!r}"


QUESTIONS = [
    "Why does the login page crash after a password reset?",
    "How would you fix this bug?",
    "Is DG-12 worth fixing before the release",
    "Explain why this test is broken.",
    "Review the fix for DG-12 and tell me what is wrong; do not edit anything.",
    "บั๊กนี้แก้ยังไง",
    "ทำไม test นี้ถึงพัง",
    "ควรแก้ DG-12 ก่อนไหม",
    "ช่วยวิเคราะห์ก่อนว่าต้องแก้ DG-12 หรือเปล่า",
    "ที่เราแก้ไปมีปัญหาอะไรไหม",
]


@pytest.mark.parametrize("prompt", QUESTIONS)
def test_a_question_or_analysis_gets_no_build_or_worker(installed, prompt) -> None:
    text = install.route_text(prompt, *installed)
    assert not ACTION.search(text), f"{prompt!r}: {text!r}"


REQUESTS = [
    ("Please implement this new feature.", "build"),
    ("Fix the bug in the login page.", "build"),
    ("ช่วยพัฒนาฟีเจอร์นี้ให้หน่อย", "build"),
    ("ทำ DG-12 ให้เสร็จ", "worker"),
]


@pytest.mark.parametrize(("prompt", "name"), REQUESTS)
def test_a_plain_request_still_gets_build(installed, prompt, name) -> None:
    assert name in install.route_text(prompt, *installed)


@pytest.mark.parametrize("prompt", [p for p, _ in REQUESTS] + QUESTIONS)
def test_the_hook_output_never_orders(installed, prompt) -> None:
    out = install.route_json(prompt, *installed)
    assert "Do this first" not in out
    assert "follow what it says" not in out


def test_the_suggestion_says_it_is_one(installed) -> None:
    text = install.route_text("Please implement this new feature.", *installed)
    assert "suggestion" in text.lower()
    assert len(text) <= install.ROUTE_PROMPT_CHAR_LIMIT


def test_a_question_mark_alone_is_a_question(installed) -> None:
    prompt = "This bug in the login page, still broken after DG-12?"
    assert not ACTION.search(install.route_text(prompt, *installed))


def test_an_unreadable_marker_file_says_less(installed, monkeypatch) -> None:
    monkeypatch.setattr(install, "_load_no_action", lambda: None)
    assert not ACTION.search(
        install.route_text("Please implement this new feature.", *installed)
    )


def test_build_and_worker_are_dropped_even_if_the_file_forgets_one(
    installed, monkeypatch
) -> None:
    data = install._load_no_action()
    assert data is not None
    monkeypatch.setattr(install, "_load_no_action", lambda: {**data, "drop": []})
    assert not ACTION.search(
        install.route_text("How would you fix this bug?", *installed)
    )


#: Review finding on e14b43c: action requests that a substring or leading-word marker wrongly
#: read as questions. Each must keep its build/worker suggestion.
NOT_QUESTIONS = [
    "เซิร์ฟเวอร์ไหม้ แก้บั๊กด่วนให้หน่อย",
    "ทำอะไรก็ได้ที่จะแก้ DG-12 ให้เสร็จวันนี้",
    "สมควรรีบแก้ DG-12 เดี๋ยวนี้เลย",
    "ไหนลองแก้ DG-12 ดูหน่อย",
    "When you can, implement DG-12.",
]


@pytest.mark.parametrize("prompt", NOT_QUESTIONS)
def test_an_action_request_is_not_read_as_a_question(installed, prompt) -> None:
    assert ACTION.search(install.route_text(prompt, *installed)), prompt


@pytest.mark.parametrize("prompt", ["แก้ DG-12 ได้มั๊ย", "บั๊กนี้แก้ได้มัย"])
def test_spelling_variants_of_the_thai_particle_are_questions(
    installed, prompt
) -> None:
    assert not ACTION.search(install.route_text(prompt, *installed))
