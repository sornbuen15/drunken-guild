# mypy: ignore-errors
"""DG-588: requirement ids are allocated once and never renumbered or reused.

prd, clarify and replan each said so in prose. CI now compares the PRD a
change starts from with the PRD it ends with, so the rule holds without being
restated.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_requirement_ids.py"
_spec = importlib.util.spec_from_file_location("check_requirement_ids", SCRIPT)
assert _spec and _spec.loader
ids = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ids)

BASE = """# PRD
### REQ-001 — Alpha
**Class:** Must
### REQ-002 — Beta
**Class:** Should
### ~~REQ-003 — Gamma~~
Dropped: replaced by REQ-002.
"""


def test_unchanged_and_appended_ids_pass() -> None:
    assert ids.problems(BASE, BASE) == []
    assert ids.problems(BASE, BASE + "### REQ-004 — Delta\n") == []


def test_amended_text_passes() -> None:
    head = BASE.replace("**Class:** Should", "**Class:** Must\n**Amended:** today")
    assert ids.problems(BASE, head) == []


def test_dropping_an_id_by_strikethrough_passes() -> None:
    head = BASE.replace("### REQ-002 — Beta", "### ~~REQ-002 — Beta~~")
    assert ids.problems(BASE, head) == []


def test_a_removed_id_fails() -> None:
    head = BASE.replace("### REQ-002 — Beta\n", "")
    assert any("REQ-002" in p and "removed" in p for p in ids.problems(BASE, head))


def test_a_removed_dropped_id_fails() -> None:
    head = BASE.replace("### ~~REQ-003 — Gamma~~\n", "")
    assert any("REQ-003" in p for p in ids.problems(BASE, head))


def test_a_duplicate_id_fails() -> None:
    head = BASE + "### REQ-002 — Beta again\n"
    assert any("REQ-002" in p and "twice" in p for p in ids.problems(BASE, head))


def test_renumbering_fails() -> None:
    head = BASE.replace("REQ-002 — Beta", "REQ-005 — Beta")
    found = ids.problems(BASE, head)
    assert any("REQ-002" in p for p in found)


def test_filling_a_gap_below_the_highest_id_fails() -> None:
    base = BASE.replace("### REQ-002 — Beta\n**Class:** Should\n", "")
    head = base + "### REQ-002 — New\n"
    assert any("REQ-002" in p and "reused" in p for p in ids.problems(base, head))


def test_no_base_checks_duplicates_only() -> None:
    assert ids.problems(None, BASE) == []
    assert ids.problems(None, BASE + "### REQ-001 — Again\n") != []


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "alpha@example.invalid")
    _git(tmp_path, "config", "user.name", "alpha")
    (tmp_path / ".ai").mkdir()
    (tmp_path / ".ai" / "PRD.md").write_text(BASE, encoding="utf-8", newline="")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def _run(repo: Path, base: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--base", base, "--repo", str(repo)],
        capture_output=True,
        text=True,
    )


def test_cli_passes_an_unchanged_prd(repo: Path) -> None:
    result = _run(repo, _git(repo, "rev-parse", "HEAD"))
    assert result.returncode == 0, result.stdout + result.stderr


def test_cli_fails_a_removed_id(repo: Path) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    prd = repo / ".ai" / "PRD.md"
    prd.write_text(
        BASE.replace("### REQ-001 — Alpha\n", ""), encoding="utf-8", newline=""
    )
    result = _run(repo, base)
    assert result.returncode == 1
    assert "REQ-001" in result.stdout


def test_cli_treats_a_missing_base_as_no_base(repo: Path) -> None:
    result = _run(repo, "0" * 40)
    assert result.returncode == 0, result.stdout + result.stderr
