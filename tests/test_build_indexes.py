# mypy: ignore-errors
"""``scripts/install/build_indexes.py`` writes the committed indexes and role
agents, and nothing else.

A generated file that is also committed has to come out the same for whoever
generates it, and the commit hooks must have nothing left to change in it.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "install" / "build_indexes.py"

sys.path.insert(0, str(SCRIPT.parent))
import build_indexes  # noqa: E402

GENERATED = [
    "agents/INDEX.md",
    "agents/manager.md",
    "agents/reviewer.md",
    "agents/worker.md",
    "skills/INDEX.md",
]


@pytest.fixture
def repo(tmp_path):
    copy = tmp_path / "repo"
    for name in ("skills", "agents"):
        shutil.copytree(REPO_ROOT / name, copy / name)
    return copy


def _tree(root):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }


def test_the_committed_files_are_what_the_script_writes():
    stale = build_indexes.out_of_date(build_indexes.build(REPO_ROOT))
    assert not stale, f"run python3 scripts/install/build_indexes.py: {stale}"


def test_it_builds_exactly_the_generated_files():
    built = build_indexes.build(REPO_ROOT)
    assert sorted(p.relative_to(REPO_ROOT).as_posix() for p in built) == GENERATED


@pytest.mark.parametrize("name", GENERATED)
def test_a_commit_hook_has_nothing_to_change(name):
    content = build_indexes.build(REPO_ROOT)[REPO_ROOT / name]
    assert content.endswith("\n") and not content.endswith("\n\n")
    assert "\r" not in content
    assert [line for line in content.splitlines() if line != line.rstrip()] == []


def test_a_changed_description_reaches_the_index_and_the_role_agent(repo):
    skill = repo / "skills" / "roles" / "worker" / "SKILL.md"
    text = skill.read_text(encoding="utf-8")
    old = build_indexes.adapters.skill_description(skill)
    skill.write_text(
        text.replace(old[:20], "Changed words here. ", 1), encoding="utf-8"
    )
    before = _tree(repo)

    assert build_indexes.main(["--check"], repo) == 1
    assert _tree(repo) == before, "--check must write nothing"

    assert build_indexes.main([], repo) == 0
    for name in ("skills/INDEX.md", "agents/INDEX.md", "agents/worker.md"):
        assert "Changed words here." in (repo / name).read_text(encoding="utf-8")
    assert build_indexes.main(["--check"], repo) == 0


def test_only_the_generated_files_change(repo):
    for name in GENERATED:
        (repo / name).unlink()
    before = _tree(repo)
    assert build_indexes.main([], repo) == 0
    after = _tree(repo)
    assert sorted(set(after) - set(before)) == GENERATED
    assert {name: after[name] for name in before} == before


def test_two_skills_with_one_directory_name_are_refused(repo, capsys):
    twin = repo / "skills" / "other" / "build"
    twin.mkdir(parents=True)
    (twin / "SKILL.md").write_text(
        "---\nname: build\ndescription: x\n---\n", encoding="utf-8"
    )
    before = _tree(repo)
    assert build_indexes.main([], repo) == 1
    assert "build" in capsys.readouterr().err
    assert _tree(repo) == before


def test_a_skill_without_a_description_is_refused(repo, capsys):
    blank = repo / "skills" / "other" / "blank"
    blank.mkdir(parents=True)
    (blank / "SKILL.md").write_text("---\nname: blank\n---\n", encoding="utf-8")
    assert build_indexes.main([], repo) == 1
    assert "no description" in capsys.readouterr().err


def test_the_command_is_the_one_after_trigger_on(repo):
    skill = repo / "skills" / "other" / "sample"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: sample\ndescription: A simpler/more direct way. Trigger on "
        "/sample.\n---\n",
        encoding="utf-8",
    )
    assert "- `sample` (`/sample`) — " in build_indexes.skills_index(repo / "skills")


def test_truncation_counts_characters_and_leaves_no_trailing_space():
    assert build_indexes.truncate("—" * 9, 5) == "—" * 5
    assert build_indexes.truncate("word next", 5) == "word"
    assert build_indexes.truncate("short", 160) == "short"


def test_it_runs_from_any_directory_without_the_project_environment(tmp_path):
    done = subprocess.run(
        [sys.executable, "-E", "-S", "-X", "utf8=0", str(SCRIPT), "--check"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
