# mypy: ignore-errors
"""DG-584. ``drunken-install hook --apply`` registers ``drunken-hook`` as the user-level
``PreToolUse`` hook.

Before this, the installer wrote only the SessionStart and UserPromptSubmit entries.
``drunken-hook`` -- the deny floor -- ran only where a project tracked ``.claude/settings.json``,
which REQ-019 forbids in a guild project, so the floor protected no guild project at all
(readiness gate R6). The doctor check runs the recorded command with a probe a working floor
must refuse, so an installed hook too old to carry the secret floor reads as not OK, not as
present.

Nothing here reaches the real ``~/.claude``: every case uses a settings file under tmp_path.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from core import doctor, hook_registration, install

REPO_ROOT = Path(__file__).resolve().parent.parent
BARE_FLOOR = "drunken-hook"


@pytest.fixture
def stub_resolvers(monkeypatch, tmp_path):
    """All three hook resolvers pinned, the floor one to a real file under tmp_path, so the
    recorded command is something the test can name exactly."""
    hook_exe = tmp_path / "bin" / "drunken-hook.exe"
    hook_exe.parent.mkdir()
    hook_exe.write_bytes(b"")
    command = f'"{hook_exe}"'
    monkeypatch.setattr(
        hook_registration,
        "resolve_hook_command",
        lambda: (hook_registration.GUILD_HOOK_FALLBACK, True),
    )
    monkeypatch.setattr(
        hook_registration,
        "resolve_route_hook_command",
        lambda: (hook_registration.GUILD_ROUTE_FALLBACK, True),
    )
    monkeypatch.setattr(
        hook_registration, "resolve_floor_hook_command", lambda: (command, True)
    )
    return command


def pre_tool_use_entries(settings_path: Path) -> list[dict]:
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    return data.get("hooks", {}).get("PreToolUse", [])


def commands_in(entries: list[dict]) -> list[str]:
    return [h.get("command") for e in entries for h in e.get("hooks", [])]


OTHER_ENTRY = {
    "matcher": "Bash|PowerShell",
    "hooks": [
        {
            "type": "command",
            "command": 'bash "/home/alpha/.claude/hooks/block-python-stdin.sh"',
            "timeout": 10,
        }
    ],
}


class TestApplyWritesTheFloorEntry:
    def test_hook_apply_writes_a_pre_tool_use_entry_naming_drunken_hook(
        self, tmp_path, stub_resolvers
    ) -> None:
        settings_path = tmp_path / "settings.json"
        code = install.main(["hook", "--settings", str(settings_path), "--apply"])
        assert code == 0
        entries = pre_tool_use_entries(settings_path)
        assert stub_resolvers in commands_in(entries), entries
        floor = next(e for e in entries if stub_resolvers in commands_in([e]))
        assert floor["matcher"] == "*", "the floor must see every tool, not a subset"

    def test_a_second_apply_reports_already_present_and_changes_nothing(
        self, tmp_path, stub_resolvers, capsys
    ) -> None:
        settings_path = tmp_path / "settings.json"
        install.main(["hook", "--settings", str(settings_path), "--apply"])
        first = settings_path.read_text(encoding="utf-8")
        capsys.readouterr()
        install.main(["hook", "--settings", str(settings_path), "--apply"])
        out = capsys.readouterr().out
        assert settings_path.read_text(encoding="utf-8") == first
        floor_line = next(line for line in out.splitlines() if "PreToolUse" in line)
        assert "already present" in floor_line

    def test_the_dry_run_names_the_pre_tool_use_entry_and_writes_nothing(
        self, tmp_path, stub_resolvers, capsys
    ) -> None:
        settings_path = tmp_path / "settings.json"
        install.main(["hook", "--settings", str(settings_path)])
        assert not settings_path.exists()
        assert "PreToolUse" in capsys.readouterr().out

    def test_the_resolved_command_is_the_drunken_hook_beside_this_drunken_install(
        self, tmp_path, monkeypatch
    ) -> None:
        """Whoever runs the setup is who the floor should run later -- the same rule
        DG-514 found for the SessionStart hook."""
        bin_dir = tmp_path / "venv" / "Scripts"
        bin_dir.mkdir(parents=True)
        installer = bin_dir / "drunken-install.exe"
        installer.write_bytes(b"")
        for name in ("drunken-hook", "drunken-hook.exe"):
            (bin_dir / name).write_bytes(b"")
        import os

        hook_exe = bin_dir / ("drunken-hook.exe" if os.name == "nt" else "drunken-hook")
        monkeypatch.setattr(
            hook_registration, "_running_drunken_install", lambda: str(installer)
        )
        command, resolved = hook_registration.resolve_floor_hook_command()
        assert resolved is True
        assert hook_registration._split_hook_command(command) == [str(hook_exe)]


class TestOtherPreToolUseEntriesArePreserved:
    def test_an_unrelated_entry_survives_apply_unchanged(
        self, tmp_path, stub_resolvers
    ) -> None:
        settings_path = tmp_path / "settings.json"
        settings_path.write_text(
            json.dumps({"hooks": {"PreToolUse": [OTHER_ENTRY]}}), encoding="utf-8"
        )
        install.main(["hook", "--settings", str(settings_path), "--apply"])
        entries = pre_tool_use_entries(settings_path)
        assert entries[0] == OTHER_ENTRY
        assert stub_resolvers in commands_in(entries)

    def test_remove_takes_only_the_floor_entry(self, tmp_path, stub_resolvers) -> None:
        settings_path = tmp_path / "settings.json"
        settings_path.write_text(
            json.dumps({"hooks": {"PreToolUse": [OTHER_ENTRY]}}), encoding="utf-8"
        )
        install.main(["hook", "--settings", str(settings_path), "--apply"])
        install.main(["hook", "--settings", str(settings_path), "--apply", "--remove"])
        assert pre_tool_use_entries(settings_path) == [OTHER_ENTRY]


class TestFloorCommandIdentification:
    def test_accepts_the_bare_and_the_quoted_absolute_command(self) -> None:
        assert hook_registration._is_guild_floor_command(BARE_FLOOR) is True
        assert (
            hook_registration._is_guild_floor_command('"/opt/alpha/bin/drunken-hook"')
            is True
        )

    @pytest.mark.parametrize(
        "command",
        [
            '"/opt/alpha/bin/not-drunken-hook"',
            "drunken-hook extra",
            'uv run --directory "${CLAUDE_PROJECT_DIR:-.}" drunken-hook',
        ],
    )
    def test_rejects_anything_else(self, command) -> None:
        """The project-level `uv run ... drunken-hook` form is a project's own entry, not
        the user-level one this installer owns -- remove must never touch it."""
        assert hook_registration._is_guild_floor_command(command) is False


def floor_settings(tmp_path: Path, command: str) -> Path:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "*",
                            "hooks": [{"type": "command", "command": command}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    return settings_path


def working_floor_command() -> str:
    """The develop floor itself, run through this interpreter."""
    script = (
        f"import sys; sys.path.insert(0, r'{REPO_ROOT / 'src'}'); "
        "from core import hook; sys.exit(hook.main())"
    )
    return f'"{sys.executable}" -c "{script}"'


def silent_floor_command() -> str:
    """A hook that answers every call with silence -- the shape of an installed floor too
    old to carry the secret deny."""
    script = "import sys; sys.stdin.read(); print('{}')"
    return f'"{sys.executable}" -c "{script}"'


def floor_check(report: doctor.Report):
    return next(c for c in report.checks if c.name == "safety.floor_hook")


class TestDoctorFloorHookCheck:
    def test_missing_entry_is_not_ok(self, tmp_path) -> None:
        report = doctor.Report()
        doctor._check_floor_hook(report, tmp_path / "settings.json")
        check = floor_check(report)
        assert check.status == "fail"
        assert "drunken-install hook --apply" in (check.remediation or "")

    def test_a_foreign_entry_is_not_ok_and_is_never_run(
        self, tmp_path, monkeypatch
    ) -> None:
        attacker = tmp_path / "attacker" / "drunken-hook.exe"
        attacker.parent.mkdir()
        attacker.write_bytes(b"")
        settings_path = floor_settings(tmp_path, f'"{attacker}"')
        monkeypatch.setattr(
            hook_registration, "resolve_floor_hook_command", lambda: (BARE_FLOOR, False)
        )
        monkeypatch.setattr(install.shutil, "which", lambda name: None)

        def must_not_run(*_args, **_kwargs):
            raise AssertionError("an untrusted floor command must not be executed")

        monkeypatch.setattr(hook_registration.subprocess, "run", must_not_run)
        report = doctor.Report()
        doctor._check_floor_hook(report, settings_path)
        check = floor_check(report)
        assert check.status == "fail"
        assert "not this installation" in check.detail

    def test_a_stale_floor_that_does_not_deny_the_probe_is_not_ok(
        self, tmp_path, monkeypatch
    ) -> None:
        command = silent_floor_command()
        settings_path = floor_settings(tmp_path, command)
        monkeypatch.setattr(
            hook_registration, "resolve_floor_hook_command", lambda: (command, True)
        )
        monkeypatch.setattr(
            hook_registration, "_is_guild_floor_command", lambda c: c == command
        )
        report = doctor.Report()
        doctor._check_floor_hook(report, settings_path)
        check = floor_check(report)
        assert check.status == "fail"
        assert "did not deny" in check.detail

    def test_a_working_floor_is_ok(self, tmp_path, monkeypatch) -> None:
        command = working_floor_command()
        settings_path = floor_settings(tmp_path, command)
        monkeypatch.setattr(
            hook_registration, "resolve_floor_hook_command", lambda: (command, True)
        )
        monkeypatch.setattr(
            hook_registration, "_is_guild_floor_command", lambda c: c == command
        )
        report = doctor.Report()
        doctor._check_floor_hook(report, settings_path)
        check = floor_check(report)
        assert check.status == "ok", check.detail


class TestVerifyFloorHookCommand:
    def test_the_develop_floor_denies_the_probe(self) -> None:
        ok, reason = hook_registration.verify_floor_hook_command(
            working_floor_command()
        )
        assert ok is True, reason

    def test_a_silent_hook_is_reported_as_not_denying(self) -> None:
        ok, reason = hook_registration.verify_floor_hook_command(silent_floor_command())
        assert ok is False
        assert "did not deny" in reason

    def test_a_missing_program_is_reported(self, tmp_path) -> None:
        ok, reason = hook_registration.verify_floor_hook_command(
            f'"{tmp_path / "no-such-drunken-hook.exe"}"'
        )
        assert ok is False
        assert "not found" in reason
