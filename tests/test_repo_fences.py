"""DG-588: rules about this repository's own content, checked instead of restated.

- English only: Thai appears only where it is runtime match data, or the test
  data that exercises that matching.
- The local handoff note stays out of git.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
THAI = re.compile("[\u0e00-\u0e7f]")

#: Where Thai is data, not prose. Each entry says why.
THAI_ALLOWED = {
    "src/core/data/route_keywords.json": "route match data",
    "src/core/data/route_no_action.json": "route match data",
    "tests/routing/scenarios.json": "route test prompts",
    "tests/test_install_route.py": "route test prompts",
    "tests/test_route_no_action.py": "route test prompts",
    "tests/test_jira_start_placement.py": "a non-ASCII ticket summary",
    "plugins/drunken-extras/skills/acronym-namer/SKILL.md": "retires with DG-597",
}


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True
    ).stdout
    return [name for name in out.decode("utf-8").split("\0") if name]


def _thai_files() -> list[str]:
    found = []
    for name in _tracked():
        try:
            text = (ROOT / name).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if THAI.search(text):
            found.append(name)
    return found


def test_thai_appears_only_as_match_data() -> None:
    stray = [name for name in _thai_files() if name not in THAI_ALLOWED]
    assert stray == [], f"Thai outside match data (English only): {stray}"


def test_the_allow_list_has_no_stale_entry() -> None:
    present = set(_thai_files())
    stale = [name for name in THAI_ALLOWED if name not in present]
    assert stale == [], f"remove from THAI_ALLOWED, no Thai left: {stale}"


def test_the_session_checkpoint_is_ignored() -> None:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "check-ignore", "-q", "SESSION_CHECKPOINT.md"]
    )
    assert result.returncode == 0, "SESSION_CHECKPOINT.md must stay out of git"
    assert "SESSION_CHECKPOINT.md" not in _tracked()
