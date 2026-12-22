# mypy: ignore-errors
"""DG-513. ``drunken-install context`` and ``drunken-install hook``.

The problem this answers: a real session did all the work itself and called no
skill or agent, because nothing at session start points it at the guild — a
project's own ``AGENTS.md`` may be absent (a fresh ``git worktree``), there is
no ``SessionStart`` hook installed anywhere, and the operator cannot see what
is installed. These two subcommands fix that without depending on either.

Explicit targets under ``tmp_path`` throughout; nothing here may reach the
real ``~/.claude`` or the real settings file. ``TestHook`` stubs
``resolve_command`` everywhere it does not itself test resolution
(``TestResolveHookCommand``) or verification (``TestVerifyHookCommand``) —
this machine's own venv has a real ``drunken-install`` next to the test
runner, and a test asserting the exact command string must not depend on
that happening to be true.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from core import hook_registration, install, routing

BARE = hook_registration.GUILD_HOOK_FALLBACK  # "drunken-install context"


def make_skill(root: Path, name: str, description: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: >\n  {description}\n---\n\n# {name}\n",
        encoding="utf-8",
    )


def make_agent(root: Path, name: str, description: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\nbody\n",
        encoding="utf-8",
    )


@pytest.fixture
def stub_resolve(monkeypatch):
    """Deterministic resolution: each hook's own bare command, resolved=True.

    Used by every ``TestHook`` case that is not itself testing resolution,
    so none of them depend on whether this machine happens to have a real
    ``drunken-install`` next to the interpreter running the suite.
    """
    monkeypatch.setattr(
        hook_registration, "resolve_command", lambda spec: (spec.fallback, True)
    )


class TestContext:
    def test_prints_one_json_object_with_the_hook_shape(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        text = routing.context_json(skills, agents)
        payload = json.loads(text)
        assert payload["hookSpecificOutput"]["hookEventName"] == "SessionStart"
        assert "additionalContext" in payload["hookSpecificOutput"]

    def test_names_an_installed_skill(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        make_skill(
            skills,
            "laravel-developer",
            "Use when building a Laravel feature end to end.",
        )
        payload = json.loads(routing.context_json(skills, agents))
        text = payload["hookSpecificOutput"]["additionalContext"]
        assert "laravel-developer" in text

    def test_does_not_repeat_the_full_description(self, tmp_path: Path) -> None:
        """DG-513 item 5: names only — the real measurement was 3,624 chars
        of per-item descriptions, for one machine's worth of skills alone."""
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        make_skill(
            skills,
            "laravel-developer",
            "A sentence that would not fit a names-only budget at all well.",
        )
        payload = json.loads(routing.context_json(skills, agents))
        text = payload["hookSpecificOutput"]["additionalContext"]
        assert "would not fit a names-only budget" not in text

    def test_a_role_installed_as_both_a_skill_and_an_agent_is_named_once(
        self, tmp_path: Path
    ) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        make_skill(skills, "worker-role", "The worker role skill.")
        make_agent(agents, "worker-role", "The worker agent adapter.")
        names = routing._routing_names(skills, agents)
        assert names.count("worker-role") == 1

    def test_omits_a_skill_that_is_not_installed(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        payload = json.loads(routing.context_json(skills, agents))
        text = payload["hookSpecificOutput"]["additionalContext"]
        assert "laravel-developer" not in text

    def test_names_an_installed_agent(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        make_agent(agents, "reviewer", "Reads a pull request before the Boss merges.")
        payload = json.loads(routing.context_json(skills, agents))
        text = payload["hookSpecificOutput"]["additionalContext"]
        assert "reviewer" in text

    def test_carries_the_routing_rule_even_with_nothing_installed(
        self, tmp_path: Path
    ) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        payload = json.loads(routing.context_json(skills, agents))
        text = payload["hookSpecificOutput"]["additionalContext"]
        assert "/build" in text
        assert "worker" in text.lower() or "Skill or Agent tool" in text

    def test_never_raises_on_a_broken_skill_file(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        broken = skills / "broken"
        broken.mkdir(parents=True)
        (broken / "SKILL.md").write_bytes(b"\xff\xfe not valid utf-8 \x00")
        text = routing.context_json(skills, agents)
        payload = json.loads(text)
        assert "additionalContext" in payload["hookSpecificOutput"]

    def test_falls_back_to_the_routing_rule_when_render_context_itself_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """DG-513 item 2: the outer guard in ``context_json`` had no test at
        all — it only ever saw ``render_context``'s own internal guards."""
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"

        def boom(*_args, **_kwargs):
            raise ValueError("unexpected failure deep inside rendering")

        monkeypatch.setattr(routing, "render_context", boom)
        text = routing.context_json(skills, agents)
        payload = json.loads(text)
        assert (
            payload["hookSpecificOutput"]["additionalContext"] == routing.ROUTING_RULE
        )

    def test_cli_context_still_exits_zero_when_render_context_raises(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        def boom(*_args, **_kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(routing, "render_context", boom)
        code = install.main(
            [
                "context",
                "--target",
                str(tmp_path / "skills"),
                "--agents-target",
                str(tmp_path / "agents"),
            ]
        )
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert (
            payload["hookSpecificOutput"]["additionalContext"] == routing.ROUTING_RULE
        )

    def test_is_ascii_safe(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        make_skill(skills, "alpha", "Uses an em dash \u2014 and other glyphs.")
        text = routing.context_json(skills, agents)
        text.encode("ascii")  # raises if not ASCII-safe

    def test_contains_no_absolute_path(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        text = routing.context_json(skills, agents)
        assert str(tmp_path) not in text

    def test_cli_context_exits_zero_and_prints_json(
        self, tmp_path: Path, capsys
    ) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        code = install.main(
            ["context", "--target", str(skills), "--agents-target", str(agents)]
        )
        assert code == 0
        out = capsys.readouterr().out
        json.loads(out)


class TestTruncateSentence:
    def test_the_marker_is_ascii_and_survives_the_scrub(self) -> None:
        """DG-513 item 4: the old U+2026 ellipsis was dropped by the ASCII
        scrub, so a truncated description read as merely cut off — no sign
        it had been. The fix has to actually survive ``_scrub``, not just
        look right before it runs."""
        long_description = "A" * 200
        truncated = routing._truncate_sentence(long_description, limit=160)
        assert truncated.endswith("...")
        assert len(truncated) == 160
        scrubbed = routing._scrub(truncated)
        assert scrubbed.endswith("...")

    def test_a_short_sentence_is_untouched(self) -> None:
        assert routing._truncate_sentence("Short.", limit=160) == "Short."


class TestContextSizeBudget:
    def test_stays_under_the_cap_with_a_full_core_and_extras_install(
        self, tmp_path: Path
    ) -> None:
        """DG-513 item 5: 15 core skills + 31 extras, modelled on the real
        machine's install plus a second plugin's worth — the exact shape the
        review measured at 3,624 chars under the old per-item scheme."""
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        for i in range(15):
            make_skill(
                skills,
                f"core-skill-{i:02d}",
                "A description long enough to resemble a real one, with detail.",
            )
        for i in range(31):
            make_skill(
                skills,
                f"extra-skill-{i:02d}",
                "Another realistic-length description for an optional extra.",
            )
        for i in range(3):
            make_agent(
                agents, f"role-{i}", "An agent adapter description, also realistic."
            )
        text = routing.render_context(skills, agents)
        assert len(text) <= routing.CONTEXT_CHAR_LIMIT
        assert routing.ROUTING_RULE in text

    def test_stays_under_the_cap_with_the_real_core_skills_and_real_extras(
        self, tmp_path: Path
    ) -> None:
        """The same budget claim, against the actual packaged skills/agents
        (DG-499) plus the real ``plugins/drunken-extras`` fixture (DG-512),
        not a synthetic stand-in — the reviewer's own words were "the fixture
        of 15 core + 31 real extras names from plugins/drunken-extras"."""
        from core import install_extras

        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        install.install_skills(skills, apply=True)
        install.install_agents(agents, skills, apply=True)
        install_extras.install_extras(skills, agents, apply=True)

        text = routing.render_context(skills, agents)
        assert len(text) <= routing.CONTEXT_CHAR_LIMIT
        assert routing.ROUTING_RULE in text

    def test_the_routing_rule_is_never_cut_even_with_hundreds_of_names(
        self, tmp_path: Path
    ) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        for i in range(400):
            make_skill(skills, f"skill-{i:04d}", "x")
        text = routing.render_context(skills, agents)
        assert routing.ROUTING_RULE in text
        assert len(text) <= routing.CONTEXT_CHAR_LIMIT
        assert "more, see drunken-install status" in text


class TestHook:
    def test_plan_reports_add_when_settings_file_is_absent(
        self, tmp_path: Path, stub_resolve
    ) -> None:
        settings_path = tmp_path / "settings.json"
        plan = hook_registration.plan(
            hook_registration.SESSION_HOOK, settings_path, remove=False
        )
        assert plan.action == "add"

    def test_apply_writes_a_session_start_hook_entry(
        self, tmp_path: Path, stub_resolve
    ) -> None:
        settings_path = tmp_path / "settings.json"
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True
        )
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        commands = [
            h.get("command")
            for entry in data["hooks"]["SessionStart"]
            for h in entry.get("hooks", [])
        ]
        assert BARE in commands

    def test_preserves_existing_keys_and_other_hooks(
        self, tmp_path: Path, stub_resolve
    ) -> None:
        settings_path = tmp_path / "settings.json"
        settings_path.write_text(
            json.dumps(
                {
                    "permissions": {"deny": ["Bash(rm -rf:*)"]},
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "*",
                                "hooks": [{"type": "command", "command": "echo hi"}],
                            }
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True
        )
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        assert data["permissions"]["deny"] == ["Bash(rm -rf:*)"]
        assert data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "echo hi"
        assert "SessionStart" in data["hooks"]

    def test_is_idempotent(self, tmp_path: Path, stub_resolve) -> None:
        settings_path = tmp_path / "settings.json"
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True
        )
        first = settings_path.read_text(encoding="utf-8")
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True
        )
        second = settings_path.read_text(encoding="utf-8")
        assert first == second

    def test_is_idempotent_even_when_the_resolved_path_changes_between_runs(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """DG-513 item 1: the exact absolute path can differ run to run (a
        reinstall, a different venv) — detection must not key off the exact
        string or every later run would add a second entry forever.

        Built from ``tmp_path``/the native executable name (not a Windows
        literal): a hardcoded ``C:\\...`` path parses as a single,
        unsplittable basename on POSIX — ``Path.name`` only recognises
        ``/`` there — so the old literal passed on Windows and failed on
        every Linux CI runner (caught in review of this PR, round 3)."""
        exe_name = (
            "drunken-install.exe" if install.os.name == "nt" else "drunken-install"
        )
        settings_path = tmp_path / "settings.json"
        old_path = tmp_path / "old" / exe_name
        new_path = tmp_path / "new" / exe_name
        monkeypatch.setattr(
            hook_registration,
            "resolve_command",
            lambda spec: (f'"{old_path}" context', True),
        )
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True
        )
        monkeypatch.setattr(
            hook_registration,
            "resolve_command",
            lambda spec: (f'"{new_path}" context', True),
        )
        plan = hook_registration.plan(hook_registration.SESSION_HOOK, settings_path)
        assert plan.action == "already-present"
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True
        )
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        assert len(data["hooks"]["SessionStart"]) == 1

    def test_plan_only_does_not_write(self, tmp_path: Path, stub_resolve) -> None:
        settings_path = tmp_path / "settings.json"
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=False
        )
        assert not settings_path.exists()

    def test_remove_undoes_exactly_the_guild_entry(
        self, tmp_path: Path, stub_resolve
    ) -> None:
        settings_path = tmp_path / "settings.json"
        settings_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {
                                "matcher": "",
                                "hooks": [{"type": "command", "command": "echo other"}],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True
        )
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True, remove=True
        )
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        commands = [
            h.get("command")
            for entry in data["hooks"]["SessionStart"]
            for h in entry.get("hooks", [])
        ]
        assert BARE not in commands
        assert "echo other" in commands

    def test_refuses_on_invalid_json(self, tmp_path: Path, stub_resolve) -> None:
        settings_path = tmp_path / "settings.json"
        settings_path.write_text("{ not json", encoding="utf-8")
        with pytest.raises(install.InstallRefusedError):
            hook_registration.apply(
                hook_registration.SESSION_HOOK, settings_path, apply=True
            )
        assert settings_path.read_text(encoding="utf-8") == "{ not json"

    def test_refuses_when_hooks_key_is_not_an_object(
        self, tmp_path: Path, stub_resolve
    ) -> None:
        settings_path = tmp_path / "settings.json"
        settings_path.write_text(json.dumps({"hooks": "nope"}), encoding="utf-8")
        with pytest.raises(install.InstallRefusedError):
            hook_registration.apply(
                hook_registration.SESSION_HOOK, settings_path, apply=True
            )

    def test_backs_up_the_original_before_the_first_change(
        self, tmp_path: Path, stub_resolve
    ) -> None:
        settings_path = tmp_path / "settings.json"
        settings_path.write_text(
            json.dumps({"permissions": {"deny": []}}), encoding="utf-8"
        )
        original = settings_path.read_text(encoding="utf-8")
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True
        )
        backups = list(tmp_path.glob("settings.json.bak-*"))
        assert len(backups) == 1
        assert backups[0].read_text(encoding="utf-8") == original

    def test_aborts_when_the_file_changes_between_read_and_write(
        self, tmp_path: Path, stub_resolve, monkeypatch
    ) -> None:
        """DG-513 item 6: a second writer between the first read and the
        atomic replace must not be silently overwritten."""
        settings_path = tmp_path / "settings.json"
        settings_path.write_text(json.dumps({"permissions": {}}), encoding="utf-8")

        raced_content = json.dumps({"permissions": {"raced": True}})

        def racing_merge(settings, command, spec):
            # Simulates another process writing to the file in the window
            # between apply's first read and its atomic write.
            settings_path.write_text(raced_content, encoding="utf-8")
            return {
                **settings,
                "hooks": {
                    "SessionStart": [
                        {
                            "matcher": "",
                            "hooks": [{"type": "command", "command": command}],
                        }
                    ]
                },
            }

        monkeypatch.setattr(hook_registration, "_merge_add", racing_merge)
        with pytest.raises(install.InstallRefusedError):
            hook_registration.apply(
                hook_registration.SESSION_HOOK, settings_path, apply=True
            )
        assert settings_path.read_text(encoding="utf-8") == raced_content

    def test_cli_hook_apply_then_plan_is_a_noop(
        self, tmp_path: Path, stub_resolve, capsys
    ) -> None:
        settings_path = tmp_path / "settings.json"
        code = install.main(["hook", "--settings", str(settings_path), "--apply"])
        assert code == 0
        capsys.readouterr()
        code = install.main(["hook", "--settings", str(settings_path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "already" in out.lower() or "present" in out.lower()
        for spec in hook_registration.ALL_HOOKS:
            found = hook_registration.plan(spec, settings_path)
            assert (found.action, found.command) == ("already-present", spec.fallback)


class TestIsGuildCommand:
    """DG-513 round 2, HIGH: ``is_ours`` used to be an unanchored
    substring match (``_GUILD_COMMAND_PATTERN.search()``), so a look-alike
    program name or a trailing shell fragment was accepted as *our* entry —
    and the doctor check would then execute whatever that command actually
    was. Identification now requires exactly two tokens: a program whose
    basename (casefold) is ``drunken-install`` or ``drunken-install.exe``,
    followed by exactly ``context``."""

    def test_rejects_a_look_alike_program_name_with_a_prefix(self) -> None:
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK, '"not-drunken-install.exe" context'
            )
            is False
        )

    def test_rejects_a_look_alike_program_name_in_a_directory(self) -> None:
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK,
                r'"C:\attacker\evil-drunken-install.exe" context',
            )
            is False
        )

    def test_rejects_a_shell_injection_disguised_as_our_command(self) -> None:
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK,
                "cmd /c calc.exe & drunken-install.exe context",
            )
            is False
        )

    def test_rejects_a_trailing_shell_fragment(self) -> None:
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK, "drunken-install context && rm x"
            )
            is False
        )

    def test_rejects_an_extra_argument(self) -> None:
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK, "drunken-install context extra"
            )
            is False
        )

    def test_accepts_the_bare_command(self) -> None:
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK, hook_registration.GUILD_HOOK_FALLBACK
            )
            is True
        )

    def test_accepts_case_insensitively(self) -> None:
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK, "DRUNKEN-INSTALL.EXE context"
            )
            is True
        )

    @pytest.mark.skipif(
        install.os.name != "nt", reason="a backslash path is a Windows literal"
    )
    def test_accepts_a_quoted_absolute_path_with_a_space_on_windows(self) -> None:
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK,
                r'"C:\Program Files\guild\drunken-install.exe" context',
            )
            is True
        )

    def test_accepts_a_quoted_absolute_path_with_a_space_posix_style(self) -> None:
        """The POSIX twin of the Windows-only case above: a forward-slash
        path with a space in a directory name, single-quoted the way
        ``shlex.quote`` would wrap it — runs, and must pass, on both
        platforms, since ``/`` is a path separator ``pathlib`` recognises
        everywhere."""
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK,
                "'/usr/local bin/drunken-install' context",
            )
            is True
        )

    def test_basename_extraction_under_simulated_posix(self, monkeypatch) -> None:
        """This suite only ever runs on Windows; ``os.name`` is forced here
        to prove ``is_ours`` is correct on POSIX too, not just
        assumed. ``pathlib.Path`` dispatches to ``WindowsPath``/``PosixPath``
        by checking ``os.name`` at call time (verified separately, not
        cached at import), so this genuinely exercises POSIX basename
        semantics rather than merely pretending to.

        A real POSIX ``drunken-install`` is recognised correctly by a
        forward-slash path. A Windows-style backslash path is *correctly*
        rejected under forced-POSIX semantics too — ``/`` is pathlib's only
        separator there — which is exactly why round 3 of this review's
        test fixtures had to stop hardcoding Windows literals: real POSIX
        production code never produces one, but a Windows-shaped *test*
        fixture run under real POSIX CI was indistinguishable from this.
        """
        monkeypatch.setattr(install.os, "name", "posix")
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK, "/usr/local/bin/drunken-install context"
            )
            is True
        )
        assert (
            hook_registration.is_ours(
                hook_registration.SESSION_HOOK, r'"C:\old\drunken-install.exe" context'
            )
            is False
        )

    def test_a_look_alike_is_never_removed_by_hook_remove(self, tmp_path) -> None:
        """Identification feeding removal too: a look-alike must survive
        ``hook --remove`` untouched, and the real entry can sit beside it."""
        settings_path = tmp_path / "settings.json"
        settings_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {
                                "matcher": "",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": '"not-drunken-install.exe" context',
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        hook_registration.apply(
            hook_registration.SESSION_HOOK, settings_path, apply=True, remove=True
        )
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        commands = [
            h.get("command")
            for entry in data["hooks"]["SessionStart"]
            for h in entry.get("hooks", [])
        ]
        assert '"not-drunken-install.exe" context' in commands


class TestResolveHookCommand:
    """DG-514 blocker B. ``resolve_command`` must record the installation actually RUNNING
    the call, not whichever ``drunken-install`` merely happens to be first on PATH — reproduced
    for real: running ``hook --apply`` from a venv's own executable recorded a different, older
    installation found by ``shutil.which`` first. The order is now (1) the running executable via
    ``sys.argv[0]`` (2) a sibling of ``sys.executable`` (3) ``shutil.which`` (4) the bare fallback.
    Every test here clears ``sys.argv`` to a harmless value first so this machine's own real
    ``pytest``/``python`` argv[0] never accidentally satisfies tier (1).
    """

    @pytest.fixture(autouse=True)
    def _harmless_argv0(self, monkeypatch) -> None:
        monkeypatch.setattr(install.sys, "argv", ["not-drunken-install"])

    def test_prefers_the_running_executable_over_everything_else(
        self, monkeypatch, tmp_path
    ) -> None:
        """The exact reproduced defect: the running executable must win even when a DIFFERENT
        installation is both on PATH and a sibling of ``sys.executable``."""
        running = tmp_path / "running" / "drunken-install.exe"
        running.parent.mkdir(parents=True)
        running.write_bytes(b"")
        monkeypatch.setattr(install.sys, "argv", [str(running)])

        other_sibling_dir = tmp_path / "other-venv" / "Scripts"
        other_sibling_dir.mkdir(parents=True)
        (other_sibling_dir / "drunken-install.exe").write_bytes(b"")
        monkeypatch.setattr(
            install.sys, "executable", str(other_sibling_dir / "python.exe")
        )
        monkeypatch.setattr(
            install.shutil, "which", lambda name: r"C:\bin\drunken-install.exe"
        )

        command, resolved = hook_registration.resolve_command(
            hook_registration.SESSION_HOOK
        )
        assert resolved is True
        assert str(running) in command
        assert r"C:\bin\drunken-install.exe" not in command
        assert str(other_sibling_dir) not in command

    def test_a_relative_argv0_is_recorded_as_an_absolute_path(
        self, monkeypatch, tmp_path
    ) -> None:
        """An unactivated venv run as ``./venv/bin/drunken-install`` has a relative argv[0]; the
        hook runs later from another cwd, so a relative path would silently break it."""
        exe = tmp_path / "venv" / "drunken-install"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(
            install.sys, "argv", [install.os.path.join("venv", "drunken-install")]
        )
        monkeypatch.setattr(install.shutil, "which", lambda name: None)

        command, resolved = hook_registration.resolve_command(
            hook_registration.SESSION_HOOK
        )
        assert resolved is True
        recorded = command[: -len(" context")].strip('"')
        assert install.os.path.isabs(recorded), command

    @pytest.mark.skipif(
        install.os.name != "nt", reason="Windows-only launcher behaviour"
    )
    def test_the_running_executable_is_still_found_when_argv0_lacks_the_exe_suffix(
        self, monkeypatch, tmp_path
    ) -> None:
        """A Windows console-script launcher reports ``sys.argv[0]`` WITHOUT the ``.exe`` suffix
        relative to the file actually on disk (confirmed by reproduction against a real installed
        tool) -- the running-executable tier must still resolve this, not silently fall through to
        a worse tier."""
        running = tmp_path / "running" / "drunken-install.exe"
        running.parent.mkdir(parents=True)
        running.write_bytes(b"")
        argv0_without_suffix = str(running)[: -len(".exe")]
        monkeypatch.setattr(install.sys, "argv", [argv0_without_suffix])
        monkeypatch.setattr(install.shutil, "which", lambda name: None)

        command, resolved = hook_registration.resolve_command(
            hook_registration.SESSION_HOOK
        )
        assert resolved is True
        assert str(running) in command

    def test_falls_back_to_a_sibling_of_the_running_interpreter_before_path(
        self, monkeypatch, tmp_path
    ) -> None:
        """Tier (2) over tier (3): when argv[0] does not resolve, a sibling of the running
        interpreter must still be preferred over a different installation merely on PATH."""
        sibling_dir = tmp_path / "this-venv" / "Scripts"
        sibling_dir.mkdir(parents=True)
        sibling = sibling_dir / (
            "drunken-install.exe" if install.os.name == "nt" else "drunken-install"
        )
        sibling.write_bytes(b"")
        monkeypatch.setattr(install.sys, "executable", str(sibling_dir / "python.exe"))
        monkeypatch.setattr(
            install.shutil, "which", lambda name: r"C:\bin\drunken-install.exe"
        )

        command, resolved = hook_registration.resolve_command(
            hook_registration.SESSION_HOOK
        )
        assert resolved is True
        assert str(sibling_dir) in command
        assert r"C:\bin\drunken-install.exe" not in command

    def test_quotes_a_path_containing_a_space_on_windows(
        self, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.setattr(install, "os", install.os)
        monkeypatch.setattr(install.os, "name", "nt")
        # Neither tier (1) nor tier (2) must resolve here, or they would win over PATH before
        # this test ever reaches the path it means to check -- this dev venv's own
        # .venv/Scripts/drunken-install.exe would otherwise satisfy tier (2) by accident.
        monkeypatch.setattr(install.sys, "executable", str(tmp_path / "python.exe"))
        monkeypatch.setattr(
            install.shutil,
            "which",
            lambda name: r"C:\Program Files\guild\drunken-install.exe",
        )
        command, resolved = hook_registration.resolve_command(
            hook_registration.SESSION_HOOK
        )
        assert resolved is True
        assert command.startswith('"C:\\Program Files\\guild\\drunken-install.exe"')

    def test_falls_back_to_drunken_install_on_path_when_nothing_else_resolves(
        self, monkeypatch, tmp_path
    ) -> None:
        # Same reasoning as above: tier (2) must not accidentally resolve via this dev venv's
        # own sibling drunken-install.exe before PATH is ever consulted.
        monkeypatch.setattr(install.sys, "executable", str(tmp_path / "python.exe"))
        monkeypatch.setattr(
            install.shutil, "which", lambda name: r"C:\bin\drunken-install.exe"
        )
        command, resolved = hook_registration.resolve_command(
            hook_registration.SESSION_HOOK
        )
        assert resolved is True
        assert r"C:\bin\drunken-install.exe" in command
        assert command.endswith("context")

    def test_falls_back_to_a_sibling_of_the_running_interpreter(
        self, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.setattr(install.shutil, "which", lambda name: None)
        fake_python_dir = tmp_path
        sibling = fake_python_dir / (
            "drunken-install.exe" if install.os.name == "nt" else "drunken-install"
        )
        sibling.write_bytes(b"")
        monkeypatch.setattr(
            install.sys, "executable", str(fake_python_dir / "python.exe")
        )
        command, resolved = hook_registration.resolve_command(
            hook_registration.SESSION_HOOK
        )
        assert resolved is True
        assert "drunken-install" in command

    def test_falls_back_to_the_bare_command_when_nothing_resolves(
        self, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.setattr(install.shutil, "which", lambda name: None)
        monkeypatch.setattr(install.sys, "executable", str(tmp_path / "python.exe"))
        command, resolved = hook_registration.resolve_command(
            hook_registration.SESSION_HOOK
        )
        assert resolved is False
        assert command == BARE

    def test_an_unresolved_plan_says_so_in_the_plan_output(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(
            hook_registration, "resolve_command", lambda spec: (BARE, False)
        )
        settings_path = tmp_path / "settings.json"
        install.main(["hook", "--settings", str(settings_path)])
        out = capsys.readouterr().out
        assert "WARNING" in out
        assert "not on PATH" in out or "fails silently" in out


class TestVerifyHookCommand:
    def test_ok_when_the_command_prints_the_expected_json(self) -> None:
        script = (
            "import json,sys;"
            "print(json.dumps({'hookSpecificOutput': "
            "{'hookEventName': 'SessionStart', 'additionalContext': 'x'}}))"
        )
        command = f'"{sys.executable}" -c "{script}"'
        ok, reason = hook_registration.verify(hook_registration.SESSION_HOOK, command)
        assert ok is True
        assert reason == ""

    def test_not_found_when_the_program_does_not_exist(self, tmp_path) -> None:
        missing = tmp_path / "does-not-exist-drunken-install.exe"
        ok, reason = hook_registration.verify(
            hook_registration.SESSION_HOOK, f'"{missing}" context'
        )
        assert ok is False
        assert "not found" in reason

    def test_bad_exit_code_when_the_version_is_too_old(self) -> None:
        script = "import sys; sys.exit(2)"
        command = f'"{sys.executable}" -c "{script}"'
        ok, reason = hook_registration.verify(hook_registration.SESSION_HOOK, command)
        assert ok is False
        assert "exited with code 2" in reason

    def test_bad_output_when_it_exits_zero_but_prints_nothing_useful(self) -> None:
        script = "print('not json at all')"
        command = f'"{sys.executable}" -c "{script}"'
        ok, reason = hook_registration.verify(hook_registration.SESSION_HOOK, command)
        assert ok is False
        assert "did not print" in reason

    def test_times_out_on_a_hanging_command(self) -> None:
        script = "import time; time.sleep(5)"
        command = f'"{sys.executable}" -c "{script}"'
        ok, reason = hook_registration.verify(
            hook_registration.SESSION_HOOK, command, timeout=0.2
        )
        assert ok is False
        assert "did not finish" in reason

    def test_empty_command_is_reported_rather_than_run(self) -> None:
        ok, reason = hook_registration.verify(hook_registration.SESSION_HOOK, "")
        assert ok is False
        assert "no command" in reason


class TestIsTrustedHookCommand:
    """DG-513 round 2, HIGH, layer (b): a program named exactly
    ``drunken-install``/``drunken-install.exe`` passes identification but
    must still not be executed unless it resolves to *this installation's
    own* binary — an attacker's file of the right name, anywhere else on
    disk, must not be run just because its name matches."""

    def test_trusts_the_path_resolve_command_would_itself_produce(
        self, tmp_path, monkeypatch
    ) -> None:
        real = tmp_path / "drunken-install.exe"
        real.write_bytes(b"")
        monkeypatch.setattr(
            hook_registration,
            "resolve_command",
            lambda spec: (f'"{real}" context', True),
        )
        assert (
            hook_registration.is_trusted(
                hook_registration.SESSION_HOOK, f'"{real}" context'
            )
            is True
        )

    def test_trusts_a_path_shutil_which_would_itself_return(
        self, tmp_path, monkeypatch
    ) -> None:
        real = tmp_path / "drunken-install"
        real.write_bytes(b"")
        monkeypatch.setattr(
            hook_registration, "resolve_command", lambda spec: (BARE, False)
        )
        monkeypatch.setattr(install.shutil, "which", lambda name: str(real))
        assert (
            hook_registration.is_trusted(
                hook_registration.SESSION_HOOK, f'"{real}" context'
            )
            is True
        )

    def test_does_not_trust_a_same_named_file_in_a_different_directory(
        self, tmp_path, monkeypatch
    ) -> None:
        real = tmp_path / "real" / "drunken-install.exe"
        real.parent.mkdir()
        real.write_bytes(b"")
        attacker = tmp_path / "attacker" / "drunken-install.exe"
        attacker.parent.mkdir()
        attacker.write_bytes(b"")
        monkeypatch.setattr(
            hook_registration,
            "resolve_command",
            lambda spec: (f'"{real}" context', True),
        )
        monkeypatch.setattr(install.shutil, "which", lambda name: None)
        assert (
            hook_registration.is_trusted(
                hook_registration.SESSION_HOOK, f'"{attacker}" context'
            )
            is False
        )

    def test_doctor_does_not_execute_an_untrusted_but_matching_command(
        self, tmp_path, monkeypatch
    ) -> None:
        """The doctor must not even call ``subprocess.run`` for this case —
        a monkeypatched ``subprocess.run`` that raises proves it."""
        from core import doctor

        settings_path = tmp_path / "settings.json"
        attacker = tmp_path / "drunken-install.exe"
        attacker.write_bytes(b"")
        settings_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {
                                "matcher": "",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": f'"{attacker}" context',
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            hook_registration, "resolve_command", lambda spec: (BARE, False)
        )
        monkeypatch.setattr(install.shutil, "which", lambda name: None)

        def must_not_run(*_args, **_kwargs):
            raise AssertionError(
                "subprocess.run must not be called for an untrusted command"
            )

        monkeypatch.setattr(hook_registration.subprocess, "run", must_not_run)
        report = doctor.Report()
        doctor._check_session_hook(report, settings_path)
        check = next(c for c in report.checks if c.name == "routes.session_hook")
        assert check.status == "warn"
        assert "not this installation" in check.detail

    def test_doctor_does_not_execute_for_a_look_alike_identification_failure(
        self, tmp_path, monkeypatch
    ) -> None:
        """A look-alike that fails identification outright (round 2's item
        1a) must also never reach ``subprocess.run``."""
        from core import doctor

        settings_path = tmp_path / "settings.json"
        settings_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {
                                "matcher": "",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": '"not-drunken-install.exe" context',
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        def must_not_run(*_args, **_kwargs):
            raise AssertionError("subprocess.run must not be called for a look-alike")

        monkeypatch.setattr(hook_registration.subprocess, "run", must_not_run)
        report = doctor.Report()
        doctor._check_session_hook(report, settings_path)
        check = next(c for c in report.checks if c.name == "routes.session_hook")
        assert check.status == "warn"
