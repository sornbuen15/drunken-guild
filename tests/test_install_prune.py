# mypy: ignore-errors
"""``drunken-install skills --prune --prune-apply`` removes only names on
``scripts/install/retired_skills.txt``, so that list must never name a skill
this repository ships."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestRetiredListNamesNoCurrentlyShippedSkill:
    def test_no_name_on_the_real_list_is_a_currently_shipped_skill(self):
        """Mirrors `tests/test_ai_layer_drift.py`'s doctor-side guard: a name
        on `scripts/install/retired_skills.txt` must never also be a skill
        directory under `skills/` — otherwise `--prune-apply` could delete
        something the guild ships today."""
        retired_file = REPO_ROOT / "scripts" / "install" / "retired_skills.txt"
        names = {
            line.strip("\r").strip()
            for line in retired_file.read_text(encoding="utf-8").splitlines()
            if line.strip("\r").strip() and not line.strip().startswith("#")
        }
        shipped = {p.parent.name for p in (REPO_ROOT / "skills").glob("*/*/SKILL.md")}

        overlap = names & shipped
        assert not overlap, (
            f"{sorted(overlap)} are on retired_skills.txt and are also "
            "skills this repository currently ships"
        )
