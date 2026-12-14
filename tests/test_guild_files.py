# mypy: ignore-errors
"""DG-578. Installed guild skills and agents are read-only to agents and checked by checksum.

An agent working in any project could rewrite a guild rule under ``~/.claude/`` and nothing would
notice. ``drunken-hook`` now refuses Write/Edit on an installed guild file, the installer records a
checksum manifest, and ``drunken-doctor`` names any installed file that no longer matches it. A
project's own skills, and user skills the guild does not ship, stay editable.

Every case installs into a temporary ``~/.claude`` and points the hook and doctor at it; nothing
here touches the real one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core import doctor, guild_files, hook, install
from core import permission_rules as pr


@pytest.fixture
def claude(tmp_path, monkeypatch):
    """A real install of the packaged skills and agents into a temporary ~/.claude."""
    skills = tmp_path / "home" / ".claude" / "skills"
    agents = tmp_path / "home" / ".claude" / "agents"
    install.install_skills(skills)
    install.install_agents(agents, skills)
    guild_files.record_manifest(skills, agents)
    monkeypatch.setattr(guild_files, "default_roots", lambda: (skills, agents))
    return skills, agents


def _edit(path: Path, tool: str = "Edit", cwd: str = "") -> hook.Decision:
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    payload = {"tool_name": tool, "tool_input": {key: str(path)}, "cwd": cwd}
    return hook.decide(payload, pr.Rules())


# --- the hook ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
def test_an_edit_to_an_installed_guild_skill_is_denied(claude, tool) -> None:
    skills, _ = claude
    decision = _edit(skills / "build" / "SKILL.md", tool)
    assert decision.permission == "deny"
    assert decision.reason == hook.GUILD_FILE


def test_a_file_inside_a_guild_skill_folder_is_denied(claude) -> None:
    skills, _ = claude
    extra = next(
        p for p in (skills / "build").rglob("*") if p.is_file() and p.name != "SKILL.md"
    )
    assert _edit(extra).permission == "deny"


def test_a_relative_path_is_resolved_against_the_event_cwd(claude) -> None:
    skills, _ = claude
    decision = _edit(Path("build") / "SKILL.md", cwd=str(skills))
    assert decision.permission == "deny"


def test_an_installed_guild_agent_is_denied(claude) -> None:
    _, agents = claude
    assert _edit(agents / "worker.md").permission == "deny"


def test_the_manifest_itself_is_denied(claude) -> None:
    skills, _ = claude
    assert _edit(skills / guild_files.MANIFEST_NAME, "Write").permission == "deny"


def test_a_user_skill_the_guild_does_not_ship_stays_editable(claude) -> None:
    skills, agents = claude
    own = skills / "my-own-skill" / "SKILL.md"
    own.parent.mkdir()
    own.write_text("---\nname: my-own-skill\n---\n", encoding="utf-8")
    assert _edit(own).permission is None
    assert _edit(agents / "my-own-agent.md", "Write").permission is None


def test_a_projects_own_skills_stay_editable(claude, tmp_path) -> None:
    project_skill = tmp_path / "project" / ".claude" / "skills" / "build" / "SKILL.md"
    project_skill.parent.mkdir(parents=True)
    project_skill.write_text("x", encoding="utf-8")
    assert _edit(project_skill, cwd=str(tmp_path / "project")).permission is None


def test_reading_an_installed_guild_file_is_not_the_hooks_business(claude) -> None:
    skills, _ = claude
    payload = {
        "tool_name": "Read",
        "tool_input": {"file_path": str(skills / "build" / "SKILL.md")},
        "cwd": "",
    }
    assert hook.decide(payload, pr.Rules()).permission is None


def test_the_guild_repository_source_stays_editable(claude) -> None:
    source = Path(install.packaged_skills_dir())
    skill_md = next(source.rglob("SKILL.md"))
    assert _edit(skill_md).permission is None


# --- the manifest and doctor --------------------------------------------------------------


def test_the_manifest_records_every_installed_guild_file(claude) -> None:
    skills, agents = claude
    data = json.loads((skills / guild_files.MANIFEST_NAME).read_text(encoding="utf-8"))
    files = data["files"]
    assert "skills/build/SKILL.md" in files
    assert "agents/worker.md" in files
    assert guild_files.modified_files(skills, agents) == []


def test_doctor_names_a_modified_installed_file_by_path(claude) -> None:
    skills, agents = claude
    target = skills / "build" / "SKILL.md"
    target.write_text(
        target.read_text(encoding="utf-8") + "\nsneaky rule\n", encoding="utf-8"
    )
    assert guild_files.modified_files(skills, agents) == [str(target)]
    report = doctor.Report()
    doctor._check_guild_files(report)
    (check,) = [c for c in report.checks if c.name == "guild_files.integrity"]
    assert check.status == "fail"
    assert str(target) in check.detail


def test_doctor_names_a_deleted_installed_file(claude) -> None:
    skills, agents = claude
    gone = agents / "worker.md"
    gone.unlink()
    assert guild_files.modified_files(skills, agents) == [str(gone)]


def test_doctor_is_ok_when_nothing_changed(claude) -> None:
    report = doctor.Report()
    doctor._check_guild_files(report)
    (check,) = [c for c in report.checks if c.name == "guild_files.integrity"]
    assert check.status == "ok"


def test_doctor_warns_when_no_manifest_was_recorded(claude) -> None:
    skills, _ = claude
    (skills / guild_files.MANIFEST_NAME).unlink()
    report = doctor.Report()
    doctor._check_guild_files(report)
    (check,) = [c for c in report.checks if c.name == "guild_files.integrity"]
    assert check.status == "warn"
    assert "drunken-install" in (check.remediation or "")


def test_an_install_records_the_manifest_and_a_dry_run_does_not(tmp_path) -> None:
    skills = tmp_path / "claude" / "skills"
    agents = tmp_path / "claude" / "agents"
    base = ["all", "--target", str(skills), "--agents-target", str(agents)]
    assert install.main(base) == 0
    assert guild_files.modified_files(skills, agents) == []
    edited = skills / "build" / "SKILL.md"
    edited.write_text("rewritten\n", encoding="utf-8")
    assert install.main([*base, "--dry-run"]) == 0
    assert guild_files.modified_files(skills, agents) == [str(edited)]


@pytest.mark.parametrize("which", ["skills", "agents"])
def test_the_installed_index_is_denied(claude, which) -> None:
    skills, agents = claude
    root = skills if which == "skills" else agents
    assert _edit(root / "INDEX.md").permission == "deny"


#: Review of f341022: a Windows device-path prefix named the same file but escaped the check.
DEVICE_PREFIXES = ["\\\\?\\", "\\\\.\\", "//?/"]


@pytest.mark.skipif(os.name != "nt", reason="Windows device paths")
@pytest.mark.parametrize("prefix", DEVICE_PREFIXES)
@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit", "NotebookEdit"])
def test_a_device_path_prefix_does_not_get_past_the_hook(claude, prefix, tool) -> None:
    skills, _ = claude
    for target in (skills / "build" / "SKILL.md", skills / guild_files.MANIFEST_NAME):
        decision = _edit(prefix + str(target), tool)
        assert decision.permission == "deny", (prefix, target)


@pytest.mark.skipif(os.name != "nt", reason="Windows device paths")
def test_a_device_path_install_root_still_matches(claude, monkeypatch) -> None:
    skills, agents = claude
    monkeypatch.setattr(
        guild_files, "default_roots", lambda: (Path("\\\\?\\" + str(skills)), agents)
    )
    assert _edit(skills / "build" / "SKILL.md").permission == "deny"


def _aliases(target: Path) -> list[str]:
    """Spellings that open *target* without a plain drive-letter path (review of c13c341)."""
    import ctypes

    text = str(target)
    drive, rest = text[:2], text[2:]
    aliases = ["\\\\?\\GLOBALROOT\\??\\" + text]
    buffer = ctypes.create_unicode_buffer(64)
    if ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(
        drive + "\\", buffer, 64
    ):
        aliases.append(buffer.value.rstrip("\\") + rest)
    admin = f"\\\\localhost\\{drive[0]}$" + rest
    if os.path.exists(admin):
        aliases.append(admin)
    return aliases


@pytest.mark.skipif(os.name != "nt", reason="Windows path aliases")
def test_any_spelling_that_opens_a_guild_file_is_denied(claude) -> None:
    skills, _ = claude
    for target in (skills / "build" / "SKILL.md", skills / guild_files.MANIFEST_NAME):
        aliases = _aliases(target)
        assert len(aliases) >= 2
        for alias in aliases:
            assert os.path.exists(alias), alias
            assert _edit(alias, "Write").permission == "deny", alias


@pytest.mark.skipif(os.name != "nt", reason="Windows path aliases")
def test_a_new_file_in_a_guild_folder_through_an_alias_is_denied(claude) -> None:
    skills, _ = claude
    for alias in _aliases(skills / "build" / "SKILL.md"):
        new_file = alias[: -len("SKILL.md")] + "extra-rule.md"
        assert _edit(new_file, "Write").permission == "deny", new_file


def test_a_hard_link_outside_claude_is_denied(claude, tmp_path) -> None:
    skills, _ = claude
    link = tmp_path / "elsewhere" / "alias.md"
    link.parent.mkdir()
    os.link(skills / "build" / "SKILL.md", link)
    assert _edit(link, "Edit").permission == "deny"


def test_an_ordinary_file_outside_claude_stays_editable(claude, tmp_path) -> None:
    plain = tmp_path / "notes.md"
    plain.write_text("x", encoding="utf-8")
    assert _edit(plain).permission is None


@pytest.mark.skipif(os.name != "nt", reason="Windows device paths")
def test_a_path_windows_cannot_resolve_gives_a_decision_not_an_exception(
    claude,
) -> None:
    decision = _edit("\\\\?\\GLOBALROOT\\??\\Q:\\x\\y\\z.md", "Write")
    assert decision.permission is None
