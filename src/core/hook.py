"""PreToolUse hook — the deny floor's entry point, and nothing else.

This file used to route the harness's permission prompts to Discord: away mode,
a daemon socket, an approval state machine, and a learned-rules writer that
generalised each 👍 into a standing local rule. All of it is retired (DG-355).
Remote Control is where a session is watched now, and Discord is one-way
notification. What is left is the part that was never about asking anyone.

**A deny rule must hold even when no one can be reached.** That was always the
first step of the old order — evaluated before away mode, before
``bypassPermissions``, before anything — precisely because a remote 👍 must not
be able to authorise ``rm -rf``. With the remote half gone, the floor is the
whole of this package, and it answers the same three questions it always did:

1. Does a deny rule match this call? Then ``deny``, whatever the mode. The
   secret floor (credential files and the commands that print a secret,
   :mod:`core.secret_access`) is built in and checked first, so it holds in a project
   with no ``.claude/settings.json`` and no project rule can remove it
   (DG-577).
2. Can this call be read at all? A ``Bash`` with no command and a ``Read`` with
   no path match *no* rule — deny rules included — so they are refused rather
   than waved past the floor they were meant to hit (DG-321).
3. Would this call skip or disable the git hooks themselves (DG-465) —
   ``--no-verify`` and its ``-n`` spelling on commit, ``git -c
   core.hooksPath=…`` or ``git config core.hooksPath``, ``SKIP=`` /
   ``DRUNKEN_NO_REGISTERED_PROJECTS=`` on a git command, ``pre-commit
   uninstall``, or removing, moving, chmod-ing or editing ``.git/hooks``
   directly? A settings.json rule matches a command by prefix and never sees
   a flag mid-command, so this one is hardcoded instead, in
   :mod:`core.hook_bypass` — everything that reads ``--no-verify``, ``SKIP=``,
   ``core.hooksPath``, a bypassing alias, ``pre-commit uninstall`` and an
   ``export`` that outlives its own segment, and the ``_bypasses_hook_floor*``
   functions this file calls into. Once a ``cd`` has put the shell *inside*
   the hooks dir, the same rule also catches a bare redirect or writer with no
   verb on the list and no ``.git/hooks`` text left to match (DG-476) —
   ``echo x > pre-commit`` needs neither once cwd is already there. Every
   agent works in a *linked* worktree (DG-288), where ``.git`` is a file and
   the real hooks dir is the main repository's own — DG-482 widens "names the
   hooks dir" past the literal ``.git/hooks`` text to the
   ``.git/worktrees/<name>/hooks`` shape, the repository's actual hooks dir
   resolved once via git itself (which already honours ``core.hooksPath``),
   ``core.hooksPath`` read directly, and a ``$(git rev-parse --git-path
   hooks)`` substitution named as a mutating target, read as text and never
   evaluated. What that directory *is*, and how it is resolved through git,
   is :mod:`core.hooks_dir`'s own — :mod:`core.hook_bypass` asks it whether a
   given command or edit touches it.

Everything else gets **silence**, which is not the same as ``allow``. Exit 0
with no ``permissionDecision`` means "no opinion", and the harness carries on
exactly as it would have. The hook never widens permission: an allowlisted call
gets silence too, because the harness evaluates that same list and a second
authority saying the same thing is only a second thing to disagree.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from typing import Any, Final, Optional

from . import hook_bypass, hook_fences, secret_access, shell_text
from . import permission_rules as pr

#: The tool families that are meaningless without one input key. A ``Bash``
#: with no command and a ``Read`` with no path are not calls this hook can
#: judge -- they are calls it failed to read.
#:
#: Keyed on :func:`~core.permission_rules.canonical_tool`'s output, not on a
#: tool's own spelling. DG-334: the write side was once guarded under ``Write``
#: and stopped being guarded the day the name it arrived under became ``Edit``,
#: because the guard was keyed on a spelling rather than on the family.
UNREADABLE_KEYS: Final = {
    "Bash": ("command",),
    "Read": pr.PATH_KEYS,
    pr.EDIT_TOOL_CANONICAL: pr.PATH_KEYS,
}

DENIED_BY_RULE = (
    "Blocked by a deny rule in .claude/settings.json. Nothing overrides this "
    "one — if it genuinely needs to happen, raise it with the Boss directly."
)

DENIED_BY_FLOOR = (
    "Blocked by the secret floor built into drunken-hook: this call would show "
    "the text of a secret (a .env file, ~/.drunken, a credential file, a private "
    "key, or a value from op, gh, sops and the like). To check a key exists, use "
    "grep -c or grep -q; to use a secret, let the program read it itself or run "
    "it under op run. No project rule can lift this — raise it with the Boss."
)

UNREADABLE = (
    "This call carried no command or path, so no rule could be evaluated "
    "against it — including the deny rules. Refused rather than waved through: "
    "a call the hook cannot read is the one case where silence is the most "
    "dangerous answer it could give."
)

AGENT_MERGE = (
    "Blocked by drunken-hook: agents do not merge pull requests or push to a "
    "protected branch (main, master, develop); a human reviews and merges "
    "(DG-588). Push your own branch and open a pull request. If this genuinely "
    "has to happen, ask the Boss to run it."
)

DESTRUCTIVE = (
    "Blocked by drunken-hook: a force push, git reset --hard, git clean -f and a "
    "recursive forced delete destroy work that cannot be brought back. This holds in "
    "every project. Use a way that keeps the work (a new commit, git stash, git "
    "worktree remove), or give the Boss the exact command to run."
)

STDIN_INTERPRETER = (
    "Blocked by drunken-hook: Python reading its program from stdin (python -, "
    "a heredoc or a pipe into python) hangs in the REPL loop on Windows and has "
    "filled a disk (DG-588). Write the code to a file and run python -I <file>. "
    "If stdin is genuinely needed, ask the Boss."
)

GUILD_FILE = (
    "Blocked by drunken-hook: this file is an installed guild skill or agent under "
    "~/.claude/ (DG-578). Guild rules change in the drunken-guild repository and "
    "reach this machine by reinstalling, never by editing the installed copy."
)

HOOK_FLOOR_BYPASS = (
    "Blocked by the hook floor itself, not by a settings.json rule: this call "
    "would skip or disable the git hooks (--no-verify, SKIP=, core.hooksPath, "
    "pre-commit uninstall, or removing/editing .git/hooks). Nothing overrides "
    "this one — raise it with the Boss directly if it genuinely needs to happen."
)

#: Distinct from :data:`HOOK_FLOOR_BYPASS`: this command was not read down
#: to its innermost layer at all, so the floor has no opinion on whether it
#: actually skips a hook -- only that it could not finish checking in the
#: room it allows itself, and a partial read that found nothing denying is
#: not the same thing as one that denies nothing.
UNWRAP_BUDGET_EXCEEDED = (
    "Blocked by the hook floor itself, not by a settings.json rule: this "
    "command is nested behind more wrapper layers than the floor unwraps "
    "before giving up, so its innermost command was never actually read. "
    "Nothing overrides this one — raise it with the Boss directly if it "
    "genuinely needs this many layers, or rewrite it with fewer."
)

#: The largest Bash/PowerShell command text this floor scans in full.
#: Measured, not guessed: a 64 KiB command built from many short segments
#: or one long one still completes in a couple of seconds; several of this
#: file's worst-case shapes pass 1 MiB well past a minute, some past
#: three. A command longer than this is denied outright instead
#: (:data:`COMMAND_TOO_LONG`) -- never scanned, so it can never slip past
#: a check this floor would otherwise have run on it.
_MAX_SCANNED_COMMAND_LENGTH: Final = 65536

COMMAND_TOO_LONG = (
    "Blocked by the hook floor itself: this command's text is longer than "
    "the floor scans in full, so it is refused rather than read partially "
    "or left to a worst-case scan that can take minutes. Split it into "
    "smaller calls, or write the long part to a file and run a command "
    "that only names the file."
)


def _exceeds_scan_length_cap(tool_name: str, tool_input: dict[str, Any]) -> bool:
    """Whether *tool_input*'s own command text, for a shell tool, is longer
    than :data:`_MAX_SCANNED_COMMAND_LENGTH`. Denying on ``True`` here is
    always a safe overflow outcome: it can never let through a command
    that a full scan would otherwise have denied, only ever add a denial
    on a shape every check below would have had to read in full to judge
    at all.

    Checked on both the character count and the UTF-8 encoded byte count:
    Python's own ``len`` counts code points, so 65,536 four-byte characters
    (256 KiB of actual UTF-8 text) would otherwise read as "at the cap" and
    pass through to a full scan sized for a quarter of that. Either one
    past the cap is enough to deny; this only ever adds a denial next to
    the character-count one, never removes it.
    """
    if tool_name not in hook_fences.SHELL_TOOLS:
        return False
    command_text = str(tool_input.get("command", ""))
    if len(command_text) > _MAX_SCANNED_COMMAND_LENGTH:
        return True
    return (
        len(command_text.encode("utf-8", errors="surrogatepass"))
        > _MAX_SCANNED_COMMAND_LENGTH
    )


def _edits_guild_file(tool_name: str, tool_input: dict[str, Any], cwd: str) -> bool:
    """DG-578: a Write/Edit/MultiEdit/NotebookEdit call on an installed guild file."""
    if pr.canonical_tool(tool_name) != pr.EDIT_TOOL_CANONICAL:
        return False
    from . import guild_files

    return any(
        guild_files.is_guild_file(tool_input[key], cwd)
        for key in pr.PATH_KEYS
        if isinstance(tool_input.get(key), str) and tool_input[key]
    )


@dataclass(frozen=True)
class Decision:
    """``None`` means "no opinion" — the harness carries on as usual."""

    permission: Optional[str]
    reason: str = ""


def _is_unreadable(tool_name: str, tool_input: dict[str, Any]) -> bool:
    """Whether a call arrived without the one field that gives it meaning.

    DG-321. A call whose command or path is missing is not just noise:
    ``.get(name, "")`` yields an empty string, and an empty string matches no
    rule at all. Deny rules are rules. ``is_denied("Bash", {"command": ""},
    rules.deny)`` is ``False``, so the call would fall straight past the floor
    it was meant to hit.

    Narrow on purpose. Only the three tool families in :data:`UNREADABLE_KEYS`
    are checked; a tool that legitimately carries neither a command nor a path
    is not the hook's business, and denying it would break every session to
    close a hole that is not there.
    """
    keys = UNREADABLE_KEYS.get(pr.canonical_tool(tool_name))
    if keys is None:
        return False
    return not any(str(tool_input.get(key, "")).strip() for key in keys)


#: How many lines inside wrappers are read again without their comments. Past
#: it the call is denied, the same as one nested too deeply to unwrap.
_MAX_READINGS: Final = 64


#: Tools that run a shell command under another name, and the shells that may
#: read it: the app's terminal is PowerShell on Windows and a POSIX shell
#: elsewhere.
_SHELLS_BEHIND: Final = {
    "Monitor": ("Bash",),
    "mcp__terminal__run_in_terminal": ("PowerShell", "Bash"),
}


def decide(payload: dict[str, Any], rules: pr.Rules) -> Decision:
    """Resolve one tool call. Pure.

    A tool that runs a shell command under another name is decided as that
    shell; every other call as itself.
    """
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict) and tool_input.get("command"):
        for shell in _SHELLS_BEHIND.get(str(payload.get("tool_name", "")), ()):
            decision = _decide_call({**payload, "tool_name": shell}, rules)
            if decision.permission is not None:
                return decision
    return _decide_call(payload, rules)


def _decide_call(payload: dict[str, Any], rules: pr.Rules) -> Decision:
    """Resolve one tool call under its own name.

    The text as typed is decided first. A shell command it leaves undecided is
    then decided again the way a shell reads it, comments and heredoc text left
    out (:mod:`core.shell_text`): a quote inside either would otherwise hide
    every later line. The first denial is the answer, so a second reading only
    ever adds one.
    """
    decision = _decide_one(payload, rules)
    tool_name = str(payload.get("tool_name", ""))
    tool_input = payload.get("tool_input")
    if (
        decision.permission is not None
        or tool_name not in hook_fences.SHELL_TOOLS
        or not isinstance(tool_input, dict)
    ):
        return decision

    try:
        return _decide_other_readings(payload, rules, tool_name, tool_input)
    except shell_text.TooDeep:
        return Decision("deny", UNWRAP_BUDGET_EXCEEDED)


def _decide_other_readings(
    payload: dict[str, Any],
    rules: pr.Rules,
    tool_name: str,
    tool_input: dict[str, Any],
) -> Decision:
    """The first denial among the other ways to read a shell command that the
    text as typed left undecided, or no decision."""
    powershell = tool_name == "PowerShell"
    pending = [str(tool_input.get("command", ""))]
    read = set(pending)
    while pending:
        command = pending.pop()
        for text in shell_text.other_readings(command, powershell=powershell):
            if text in read:
                continue
            if len(read) > _MAX_READINGS:
                return Decision("deny", UNWRAP_BUDGET_EXCEEDED)
            read.add(text)
            pending.append(text)
            other = _decide_one(
                {**payload, "tool_input": {**tool_input, "command": text}}, rules
            )
            if other.permission is not None:
                return other
        # A wrapper's own argument is a command with comments of its own.
        for line in hook_fences.inner_lines(command, powershell):
            if line not in read:
                read.add(line)
                pending.append(line)
    return Decision(None)


def _decide_one(payload: dict[str, Any], rules: pr.Rules) -> Decision:
    """Resolve one tool call from its text exactly as given.

    Order matters and is asserted in the tests: the floor first, then silence.
    """
    tool_name = str(payload.get("tool_name", ""))
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    # DG-482: the hook event's own ``cwd``, or ``""`` when the payload does
    # not carry one -- never `os.getcwd()`. `decide()` is documented `Pure`
    # and tested as such; falling back to the *process's* cwd would make
    # the same payload answer differently depending on where this process
    # happened to be started, which is exactly what "pure" rules out. A
    # missing cwd degrades to the textual patterns alone (see
    # :func:`_resolve_dynamic_hooks_dirs`), not a crash and not a widened
    # permission.
    cwd = str(payload.get("cwd") or "")

    # 0. A command past this length is refused outright rather than scanned
    # (see :func:`_exceeds_scan_length_cap`): several of the checks below
    # are worst-case quadratic in the length of the text they read, so a
    # long enough command turns "scan it" into "hang the tool call for
    # tens of seconds" well before it turns into a wrong answer.
    if _exceeds_scan_length_cap(tool_name, tool_input):
        return Decision("deny", COMMAND_TOO_LONG)

    # 1. Deny, before anything else and regardless of mode. The built-in
    # secret floor first (DG-577): it is not read from `rules`, so no project
    # settings file -- present, absent or permissive -- can remove it.
    if pr.is_denied_by_builtin_floor(tool_name, tool_input, cwd) or _shows_secret(
        tool_name, tool_input
    ):
        return Decision("deny", DENIED_BY_FLOOR)
    if pr.is_denied(tool_name, tool_input, rules.deny):
        return Decision("deny", DENIED_BY_RULE)

    # 2. A call that cannot be read cannot have been checked against the deny
    # list above, so it gets the same treatment rather than the benefit of the
    # doubt. Before `bypassPermissions` for the same reason step 1 is: that mode
    # turns off prompting, not the floor.
    if _is_unreadable(tool_name, tool_input):
        return Decision("deny", UNREADABLE)

    # 3. DG-465: the floor's own rule, not a settings.json one. Disabling the
    # gate is exactly the one thing a settings rule cannot be trusted to deny
    # for itself -- it matches by prefix and never sees a flag mid-command.
    hook_floor_bypass_reason = hook_bypass._bypasses_hook_floor(
        tool_name, tool_input, cwd
    )
    if hook_floor_bypass_reason is not None:
        return Decision("deny", hook_floor_bypass_reason)

    # 4. DG-578: installed guild skills and agents are read-only to agents; the
    # rules they carry change in the guild repository and arrive by reinstall.
    if _edits_guild_file(tool_name, tool_input, cwd):
        return Decision("deny", GUILD_FILE)

    # 5. Fences on what a shell command does: an agent merging or pushing to a
    # protected branch, a command that destroys work, and Python fed its
    # program on stdin.
    shell_fence_reason = _shell_fence_reason(tool_name, tool_input)
    if shell_fence_reason is not None:
        return Decision("deny", shell_fence_reason)

    # 6. Everything else is the harness's own business. Silence, not `allow`:
    # the hook has a floor to enforce and no authority to widen anything.
    return Decision(None)


def _shows_secret(tool_name: str, tool_input: dict[str, Any]) -> bool:
    """Whether a call that is not a plain ``Read`` or ``Edit`` of a secret file
    would show its text all the same."""
    if tool_name in hook_fences.SHELL_TOOLS:
        return secret_access.command_shows_secret(
            str(tool_input.get("command", "")), tool_name == "PowerShell"
        )
    return secret_access.paths_show_secret(tool_name, tool_input)


def _shell_fence_reason(tool_name: str, tool_input: dict[str, Any]) -> Optional[str]:
    """The shell-command fences beyond the hook-bypass one: merging a pull
    request or pushing to a protected branch, destroying work, and Python fed
    its program on stdin. ``None`` when *tool_name* is not a shell tool or no
    fence fires."""
    if tool_name not in hook_fences.SHELL_TOOLS:
        return None
    command = str(tool_input.get("command", ""))
    powershell = tool_name == "PowerShell"
    if hook_fences.merges_or_pushes_protected(command, powershell):
        return AGENT_MERGE
    if hook_fences.destroys_work(command, powershell):
        return DESTRUCTIVE
    if hook_fences.feeds_interpreter_stdin(command, powershell):
        return STDIN_INTERPRETER
    return None


def render(decision: Decision) -> str:
    """Serialise to the documented PreToolUse output shape.

    A ``permissionDecision`` of ``null`` is not silence -- it is an opinion
    the harness has to interpret. When there is no decision the key is absent
    entirely, and only the reason rides along as a system message.
    """
    specific: dict[str, Any] = {"hookEventName": "PreToolUse"}
    if decision.permission is not None:
        specific["permissionDecision"] = decision.permission
        specific["permissionDecisionReason"] = decision.reason
    claude_out: dict[str, Any] = {"hookSpecificOutput": specific}
    if decision.permission is None and decision.reason:
        claude_out["systemMessage"] = decision.reason
    return json.dumps(claude_out)


def main(stdin_text: Optional[str] = None) -> int:
    """Read one hook event, print at most one decision, always exit 0.

    Exit 0 even on failure, deliberately. Exit 2 would block the tool call, and
    a hook that crashes on an input it did not expect must not take an
    unrelated tool call down with it -- principle 8, in the place where
    failing loudly would be worst. Anything this function cannot understand
    becomes silence, and the harness prompts exactly as it did before.
    """
    try:
        raw = sys.stdin.read() if stdin_text is None else stdin_text
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("hook payload was not a JSON object")

        cwd = payload.get("cwd") or os.getcwd()
        decision = decide(payload, pr.load_layered_rules(cwd))
    except Exception as exc:  # noqa: BLE001 - see docstring
        decision = Decision(None, f"permission hook stood aside: {exc}")

    print(render(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
