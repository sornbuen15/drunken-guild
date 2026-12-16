# mypy: ignore-errors
"""A comment, docstring or test description should say what code does and
why -- not which tracker record it came from. ``check_ticket_refs.py`` is
the guard, reading only the lines a diff adds so the history this repo
already carries can stay while new instances are refused.

This file never writes a literal tracker-shaped id itself: every id a test
needs is built at run time from separate pieces, so the fence this file
tests never trips on the file testing it.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _an_id(family: str, number: str) -> str:
    """Builds a tracker-shaped id without the literal ever appearing in source."""
    return family + "-" + number


@pytest.fixture(scope="module")  # type: ignore[misc]
def guard():
    spec = importlib.util.spec_from_file_location(
        "check_ticket_refs", REPO_ROOT / "scripts" / "check_ticket_refs.py"
    )
    module = importlib.util.module_from_spec(spec)
    # Registered before exec so the module's own dataclass can resolve its
    # string annotations against a real entry in sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout


def _commit(repo: Path, message: str) -> str:
    _run_git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-m",
        message,
    )
    return _run_git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    git_dir = tmp_path / "work"
    git_dir.mkdir()
    _run_git(git_dir, "init", "-q")
    (git_dir / "src").mkdir()
    (git_dir / "docs").mkdir()
    return git_dir


# -- added_lines(): what counts as "added" at all -----------------------


def test_context_and_removed_lines_are_ignored(guard) -> None:
    """A line a diff removes, or shows as unchanged context, never made it
    into the new file -- only a ``+`` line did."""
    identifier = _an_id("DG", "111")
    diff_text = (
        "diff --git a/src/foo.py b/src/foo.py\n"
        "--- a/src/foo.py\n"
        "+++ b/src/foo.py\n"
        "@@ -1,2 +1,1 @@\n"
        f"-# {identifier} removed\n"
        " # unrelated context line\n"
        "+# plain line\n"
    )
    lines = guard.added_lines(diff_text)
    assert [line.text for line in lines] == ["# plain line"]


def test_a_deleted_file_adds_nothing(guard) -> None:
    """Deleting a file that happened to hold an id adds no new line at
    all -- there is nothing here for the rule to flag."""
    identifier = _an_id("DG", "222")
    diff_text = (
        "diff --git a/src/gone.py b/src/gone.py\n"
        "deleted file mode 100644\n"
        "--- a/src/gone.py\n"
        "+++ /dev/null\n"
        "@@ -1,1 +0,0 @@\n"
        f"-# {identifier}\n"
    )
    assert guard.added_lines(diff_text) == []


def test_a_renamed_file_is_read_at_its_new_path(guard) -> None:
    """A rename that also changes content lands the added line under the
    new path, not the old one."""
    identifier = _an_id("DG", "333")
    diff_text = (
        "diff --git a/src/old_name.py b/src/new_name.py\n"
        "similarity index 90%\n"
        "rename from src/old_name.py\n"
        "rename to src/new_name.py\n"
        "--- a/src/old_name.py\n"
        "+++ b/src/new_name.py\n"
        "@@ -1,0 +2,1 @@\n"
        f"+# {identifier}\n"
    )
    lines = guard.added_lines(diff_text)
    assert len(lines) == 1
    assert lines[0].path == "src/new_name.py"
    assert lines[0].line_no == 2


def test_a_binary_file_contributes_nothing(guard) -> None:
    """A binary file's changed bytes never appear in a unified diff -- only
    the marker line does -- so there is no text here to read at all."""
    diff_text = (
        "diff --git a/src/blob.bin b/src/blob.bin\n"
        "new file mode 100644\n"
        "Binary files /dev/null and b/src/blob.bin differ\n"
    )
    assert guard.added_lines(diff_text) == []


# -- violations(): the marker escape and the scoped directories ----------


def test_an_added_line_with_an_id_is_a_violation(guard) -> None:
    identifier = _an_id("DG", "444")
    line = guard.AddedLine("src/foo.py", 5, f"# {identifier} explains nothing")
    found = guard.violations([line])
    assert len(found) == 1
    assert "src/foo.py:5" in found[0]


def test_the_same_line_marked_with_a_reason_passes(guard) -> None:
    identifier = _an_id("REQ", "555")
    line = guard.AddedLine(
        "src/foo.py", 5, f"# {identifier} ticket-ref-ok: fixture needs a real-shaped id"
    )
    assert guard.violations([line]) == []


def test_a_marker_with_an_empty_reason_still_fails(guard) -> None:
    identifier = _an_id("DG", "666")
    line = guard.AddedLine("src/foo.py", 5, f"# {identifier} ticket-ref-ok:")
    found = guard.violations([line])
    assert len(found) == 1


def test_docs_is_out_of_scope(guard) -> None:
    identifier = _an_id("DG", "777")
    line = guard.AddedLine("docs/fences.md", 1, f"# {identifier} mentioned in prose")
    assert guard.violations([line]) == []


def test_a_line_with_no_id_at_all_passes(guard) -> None:
    line = guard.AddedLine("src/foo.py", 1, "# nothing to see here")
    assert guard.violations([line]) == []


# -- main(): the real git plumbing end to end -----------------------------


def test_main_fails_when_a_pull_request_adds_an_id(guard, repo, capsys) -> None:
    identifier = _an_id("DG", "888")
    (repo / "src" / "foo.py").write_text("x = 1\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    base = _commit(repo, "base")

    (repo / "src" / "foo.py").write_text(f"x = 1\n# {identifier}\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _commit(repo, "head")

    code = guard.main(["--base", base, "--repo", str(repo)])
    out = capsys.readouterr().out
    assert code == 1
    assert "src/foo.py" in out


def test_main_passes_when_the_added_id_is_marked(guard, repo, capsys) -> None:
    identifier = _an_id("REQ", "999")
    (repo / "src" / "foo.py").write_text("x = 1\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    base = _commit(repo, "base")

    (repo / "src" / "foo.py").write_text(
        f"x = 1\n# {identifier} ticket-ref-ok: fixture data for the checker's own test\n",
        encoding="utf-8",
    )
    _run_git(repo, "add", ".")
    _commit(repo, "head")

    code = guard.main(["--base", base, "--repo", str(repo)])
    assert code == 0


def test_main_passes_with_no_base_to_compare_against(guard, repo) -> None:
    """A brand-new branch has nothing earlier to diff against; this is not
    the check that decides whether that is a real range."""
    code = guard.main(["--base", "0" * 40, "--repo", str(repo)])
    assert code == 0
