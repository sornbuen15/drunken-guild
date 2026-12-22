"""Registering the guild's three hooks in a Claude settings file.

The SessionStart hook (``drunken-install context``), the UserPromptSubmit hook
(``drunken-install route``) and the user-level PreToolUse deny floor (``drunken-hook``) are the
same shape three times over. :class:`HookSpec` names what is different about one hook; one
``plan``/``apply``/``is_trusted``/``verify``/``is_ours``/``resolve_command`` function each,
taking the hook as its first argument, does the rest for all three: identify a program and an
optional subcommand, resolve this installation's own copy of it, merge or remove one entry with
backup/idempotent/concurrent-edit-aborting safety, and run the recorded command with a probe to
prove it works before :mod:`core.doctor` trusts it.

``core.install`` still owns ``default_settings_path`` (needs a skills concept this module has
no reason to know about) and the CLI wiring that calls the public functions below.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess  # nosec B404 - every argv run through here is fixed and self-generated
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Final, Optional

from .fs_safety import InstallRefusedError, atomic_write, is_link


@dataclass(frozen=True)
class HookSpec:
    """One guild hook's identity, and how a doctor check proves it works.

    *program_basenames*/*subcommand* (``None`` for the floor) are the shape :func:`is_ours`
    checks a command against. *matcher*/*timeout* go into the settings entry when one is added.
    *program_name* is the ``shutil.which`` fallback for :func:`resolve_command`/:func:`is_trusted`.
    *fallback* is the bare command used when nothing resolves; *verify_timeout* is
    :func:`verify`'s default. *probe*/*check_output* are the only code here, and no test patches
    either, so they stay data rather than three more free functions.
    """

    event: str
    matcher: str
    program_basenames: frozenset[str]
    program_name: str
    subcommand: Optional[str]
    timeout: Optional[int]
    verify_timeout: float
    exit_code_hint: str
    fallback: str
    probe: Callable[[], Optional[str]]
    check_output: Callable[[str], tuple[bool, str]]


@dataclass
class HookPlan:
    """What ``drunken-install hook`` found, and what it would do about it."""

    settings_path: Path
    action: str  # "add" | "already-present" | "remove" | "not-present" | "refused"
    reason: str = ""
    #: The written/found command; empty for "not-present"/"refused".
    command: str = ""
    #: False only for "add" when nothing resolved and *command* is the bare fallback instead.
    resolved: bool = True


def _quote_path_for_command(path: str) -> str:
    """*path* as one token, always double-quoted -- not only when it has a space: a bare,
    unquoted Windows path fed back through :func:`_split_hook_command`'s
    ``shlex.split(..., posix=True)`` has every backslash treated as an escape character and
    stripped. Quoting unconditionally is the one case already proven to round-trip.
    """
    if os.name == "nt":
        return f'"{path}"'
    return shlex.quote(path)


#: Casefolded basenames, by program: identifies the SessionStart/UserPromptSubmit command
#: (they differ only by trailing subcommand) and, separately, the floor.
_GUILD_PROGRAM_BASENAMES: Final = frozenset({"drunken-install", "drunken-install.exe"})
_FLOOR_PROGRAM_BASENAMES: Final = frozenset({"drunken-hook", "drunken-hook.exe"})
_DRUNKEN_INSTALL_NAMES: Final = ("drunken-install", "drunken-install.exe")

#: The bare fallback commands, used only when nothing resolves to an absolute path.
GUILD_HOOK_FALLBACK: Final = "drunken-install context"
GUILD_ROUTE_FALLBACK: Final = "drunken-install route"
GUILD_FLOOR_FALLBACK: Final = "drunken-hook"

#: Seconds the harness gives the floor per call -- the same as a project-level entry.
_FLOOR_HOOK_TIMEOUT: Final = 30


def _running_drunken_install() -> Optional[str]:
    """``sys.argv[0]``, if this process IS a ``drunken-install`` run.

    A Windows console-script launcher's ``argv[0]`` is the path it was invoked as -- never
    ``sys.executable`` -- but with the ``.exe`` suffix stripped relative to the file actually on
    disk, so both forms are tried. A non-Windows launcher's argv[0] already matches the real file.

    Deliberately ``os.path``, never ``pathlib.Path``: a test exercises the Windows branch above
    by monkeypatching ``os.name`` to ``"nt"`` while actually running on POSIX, and
    ``pathlib.Path()`` reads ``os.name`` at *construction* time, raising ``NotImplementedError``
    for a ``WindowsPath`` built on a real POSIX system -- ``os.path`` stays bound to the real
    platform, decided once when ``os`` itself was imported.
    """
    if not sys.argv or not sys.argv[0]:
        return None
    raw = sys.argv[0]
    candidates = [raw]
    if os.name == "nt" and not raw.casefold().endswith(".exe"):
        candidates.append(raw + ".exe")
    for candidate in candidates:
        basename = os.path.basename(candidate).casefold()
        if basename in _DRUNKEN_INSTALL_NAMES and os.path.isfile(candidate):
            # Absolute: the hook runs later from another cwd.
            return os.path.abspath(candidate)
    return None


def resolve_command(spec: HookSpec) -> tuple[str, bool]:
    """The command *spec*'s hook should run, and whether it resolved to an absolute path.

    The bare command fails *silently* when the hook's directory does not have it on PATH --
    exit 127, no visible error -- so an absolute path removes PATH from the question entirely.

    A hook with a subcommand (SessionStart, UserPromptSubmit) resolves to *this very
    installation*, tried in order: the installation actually running this call; the console
    script beside the running interpreter (covers a venv whose ``Scripts``/``bin`` is not on
    PATH); ``drunken-install`` on PATH. The floor has no subcommand and resolves to a *sibling*
    program instead: ``drunken-hook`` beside whichever ``drunken-install`` is running, then
    beside this interpreter, then on PATH.

    The bare fallback is returned, with ``resolved=False``, only when none of these exist; the
    caller is responsible for surfacing that.
    """
    name = f"{spec.program_name}.exe" if os.name == "nt" else spec.program_name
    if spec.subcommand is not None:
        found = _running_drunken_install()
        if not found:
            candidate = os.path.abspath(
                os.path.join(os.path.dirname(sys.executable), name)
            )
            if os.path.isfile(candidate):
                found = candidate
        if not found:
            found = shutil.which(spec.program_name)
        if found:
            return f"{_quote_path_for_command(found)} {spec.subcommand}", True
        return spec.fallback, False

    directories = []
    running = _running_drunken_install()
    if running:
        directories.append(os.path.dirname(running))
    directories.append(os.path.dirname(sys.executable))
    for directory in directories:
        candidate = os.path.abspath(os.path.join(directory, name))
        if os.path.isfile(candidate):
            return _quote_path_for_command(candidate), True
    found = shutil.which(spec.program_name)
    if found:
        return _quote_path_for_command(found), True
    return spec.fallback, False


def _load_settings(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise InstallRefusedError(
            f"{path} is not valid JSON: {exc}",
            remediation="Fix the file by hand; nothing here was changed.",
        ) from exc
    if not isinstance(data, dict):
        raise InstallRefusedError(
            f"{path} must contain a JSON object at the top level.",
            remediation="Nothing here was changed.",
        )
    hooks = data.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        raise InstallRefusedError(
            f"{path}: 'hooks' is not an object.",
            remediation="Fix 'hooks' by hand; nothing here was changed.",
        )
    return data


def _split_hook_command(command: str) -> list[str]:
    """``[program, *args]`` for a command this tool itself generated.

    ``shlex.split(..., posix=True)``, always, even on Windows: it strips the double quotes
    :func:`resolve_command` wraps an absolute path in, and a bare backslash in a Windows path is
    not a POSIX escape character unless it precedes a quote or another backslash, so a plain
    path survives unchanged -- ``posix=False`` would leave the quotes in the token instead.
    """
    try:
        return shlex.split(command.strip(), posix=True)
    except ValueError:
        # An unterminated quote, say -- fall back to the crudest possible
        # split rather than raise out of a doctor check.
        return command.split()


def is_ours(spec: HookSpec, command: Any) -> bool:
    """Is *command* exactly *spec*'s program with *spec*'s subcommand (none at all, for the
    floor) -- nothing else, never a substring/regex match: an unanchored pattern would accept
    ``evil-drunken-install.exe context`` as our own entry, and a doctor check would then
    *execute* whatever that command actually was. Identification only, by name -- a name alone
    is never trusted to run; see :func:`is_trusted` for the execution-time layer.
    """
    if not isinstance(command, str):
        return False
    try:
        argv = _split_hook_command(command)
    except ValueError:
        return False
    if spec.subcommand is None:
        if len(argv) != 1:
            return False
    elif len(argv) != 2 or argv[1] != spec.subcommand:
        return False
    return Path(argv[0]).name.casefold() in spec.program_basenames


def _entry_matches(hook_entry: Any, spec: HookSpec) -> bool:
    if not isinstance(hook_entry, dict):
        return False
    return any(
        isinstance(h, dict) and is_ours(spec, h.get("command"))
        for h in hook_entry.get("hooks") or []
    )


def _command_in(settings: dict[str, Any], spec: HookSpec) -> Optional[str]:
    """The command of the guild's own *spec* entry, if one is there."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return None
    entries = hooks.get(spec.event)
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for h in entry.get("hooks") or []:
            if isinstance(h, dict) and is_ours(spec, h.get("command")):
                return str(h.get("command"))
    return None


def _unresolved_warning() -> str:
    return (
        "could not resolve an absolute path to drunken-install; using the bare "
        "command, which fails silently (no context, no visible error) if it is "
        "not on PATH when the hook runs"
    )


def _plan_add(
    settings_path: Path, spec: HookSpec, *, file_will_be_created: bool
) -> HookPlan:
    command, resolved = resolve_command(spec)
    notes = []
    if file_will_be_created:
        notes.append("the settings file does not exist yet; it would be created")
    if not resolved:
        notes.append(_unresolved_warning())
    return HookPlan(
        settings_path, "add", reason=" ".join(notes), command=command, resolved=resolved
    )


def plan(spec: HookSpec, settings_path: Path, *, remove: bool = False) -> HookPlan:
    """What applying (or removing) *spec*'s hook would do. Read-only."""
    settings_path = Path(settings_path)
    if not settings_path.is_file():
        if remove:
            return HookPlan(settings_path, "not-present")
        return _plan_add(settings_path, spec, file_will_be_created=True)
    try:
        settings = _load_settings(settings_path)
    except InstallRefusedError as exc:
        return HookPlan(settings_path, "refused", str(exc))
    existing = _command_in(settings, spec)
    if remove:
        return HookPlan(
            settings_path,
            "remove" if existing else "not-present",
            command=existing or "",
        )
    if existing:
        return HookPlan(settings_path, "already-present", command=existing)
    return _plan_add(settings_path, spec, file_will_be_created=False)


def _merge_add(
    settings: dict[str, Any], command: str, spec: HookSpec
) -> dict[str, Any]:
    """Append *spec*'s entry to its event's array, after every entry already there."""
    new_settings = dict(settings)
    hooks = dict(settings.get("hooks") or {})
    entries = list(hooks.get(spec.event) or [])
    hook_entry: dict[str, Any] = {"type": "command", "command": command}
    if spec.timeout is not None:
        hook_entry["timeout"] = spec.timeout
    entries.append({"matcher": spec.matcher, "hooks": [hook_entry]})
    hooks[spec.event] = entries
    new_settings["hooks"] = hooks
    return new_settings


def _merge_remove(settings: dict[str, Any], spec: HookSpec) -> dict[str, Any]:
    """Drop every entry of *spec*'s event that is *spec*'s own command; every other entry, in
    this event or any other, stays untouched."""
    new_settings = dict(settings)
    hooks = dict(settings.get("hooks") or {})
    entries = [e for e in (hooks.get(spec.event) or []) if not _entry_matches(e, spec)]
    if entries:
        hooks[spec.event] = entries
    else:
        hooks.pop(spec.event, None)
    if hooks:
        new_settings["hooks"] = hooks
    else:
        new_settings.pop("hooks", None)
    return new_settings


def _backup(path: Path) -> Path:
    """Copy *path* to a sibling ``<name>.bak-<UTC stamp>``, created exclusively."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = 0
    while True:
        name = f"{path.name}.bak-{stamp}" + (f"-{suffix}" if suffix else "")
        candidate = path.with_name(name)
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            suffix += 1
            continue
        break
    with os.fdopen(fd, "wb") as handle:
        handle.write(path.read_bytes())
    return candidate


def _write_json_atomic(path: Path, data: dict[str, Any], root: Path) -> None:
    def write(tmp_path: Path) -> None:
        tmp_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    atomic_write(path, root, write)


def apply(
    spec: HookSpec, settings_path: Path, *, apply: bool = False, remove: bool = False
) -> HookPlan:
    """Plan (``apply=False``) or perform adding/removing *spec*'s hook -- plan first, back up,
    write atomically, abort on a concurrent edit."""
    settings_path = Path(settings_path)
    result = plan(spec, settings_path, remove=remove)
    if result.action == "refused":
        if apply:
            raise InstallRefusedError(result.reason, remediation="Nothing was changed.")
        return result
    if not apply or result.action in ("already-present", "not-present"):
        return result

    root = settings_path.parent
    if is_link(settings_path) or is_link(root):
        raise InstallRefusedError(
            f"{settings_path} sits behind a link.",
            remediation="Nothing was changed.",
        )
    existed = settings_path.is_file()
    original_bytes = settings_path.read_bytes() if existed else None
    settings = _load_settings(settings_path) if existed else {}
    root.mkdir(parents=True, exist_ok=True)
    if existed:
        _backup(settings_path)
    new_settings = (
        _merge_remove(settings, spec)
        if remove
        else _merge_add(settings, result.command, spec)
    )
    if existed:
        # Re-read immediately before writing, not only once at the top -- a second writer
        # between the first read and now must abort rather than have its edit silently
        # overwritten. NTFS ACL entries set directly on this file are not preserved across
        # the atomic replace below; see GETTING_STARTED.md.
        current_bytes = settings_path.read_bytes() if settings_path.is_file() else None
        if current_bytes != original_bytes:
            raise InstallRefusedError(
                f"{settings_path} changed on disk since it was read; "
                "refusing to overwrite a concurrent edit.",
                remediation="Nothing was written. Run this again.",
            )
    _write_json_atomic(settings_path, new_settings, root)
    return result


def _real_path(raw: str) -> str:
    """A path's canonical form for comparing two commands' programs: ``normcase`` (case-folds
    on Windows, a no-op on POSIX) of ``realpath`` (resolves ``..``/symlinks). Two different-
    looking paths to the same file compare equal; two same-named files in different
    directories compare *unequal* -- the point of comparing this, not the raw strings.
    """
    return os.path.normcase(os.path.realpath(raw))


def is_trusted(spec: HookSpec, command: str) -> bool:
    """Does *command*'s program resolve to **this installation's own** copy of it -- not merely
    a file of the right name? :func:`is_ours` only checks the command's *shape*; a program
    named exactly right, sitting in an attacker-controlled directory, passes that. This is the
    check a doctor runs before actually executing anything: the program must resolve to the
    same file :func:`resolve_command` would produce right now, or to
    ``shutil.which(spec.program_name)`` -- both describe *this machine's* real installation,
    never the command merely recorded in a settings file.
    """
    argv = _split_hook_command(command)
    if not argv:
        return False
    candidate = _real_path(argv[0])

    current_command, resolved = resolve_command(spec)
    if resolved:
        current_argv = _split_hook_command(current_command)
        if current_argv and _real_path(current_argv[0]) == candidate:
            return True

    found = shutil.which(spec.program_name)
    if found and _real_path(found) == candidate:
        return True
    return False


def verify(
    spec: HookSpec, command: str, *, timeout: Optional[float] = None
) -> tuple[bool, str]:
    """Actually run *command* with *spec*'s probe on stdin, and let *spec*'s own check interpret
    stdout. Presence of an entry in ``settings.json`` is not the same as it working -- the
    recorded program can be missing, moved, or too old for the subcommand, and that fails
    *silently* wherever the hook runs; this runs the real command, briefly, rather than trust
    the file. *timeout* defaults to *spec*'s own :attr:`HookSpec.verify_timeout`.
    """
    if timeout is None:
        timeout = spec.verify_timeout
    if not command:
        return False, "no command is configured"
    argv = _split_hook_command(command)
    if not argv or not argv[0]:
        return False, "the configured command has no program to run"
    try:
        proc = subprocess.run(  # nosec B603 - no shell, argv built above, fixed probe
            argv,
            input=spec.probe(),
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            check=False,
        )
    except FileNotFoundError:
        return (
            False,
            f"{argv[0]!r} was not found (not on PATH, or moved since it was recorded)",
        )
    except subprocess.TimeoutExpired:
        return False, f"did not finish within {timeout}s"
    except OSError as exc:
        return False, f"could not be run: {exc}"
    if proc.returncode != 0:
        hint = f" ({spec.exit_code_hint})" if spec.exit_code_hint else ""
        return False, f"exited with code {proc.returncode}{hint}"
    return spec.check_output(proc.stdout)


def _no_stdin() -> Optional[str]:
    return None


def _check_session_output(stdout: str) -> tuple[bool, str]:
    try:
        payload = json.loads(stdout)
        event = payload["hookSpecificOutput"]["hookEventName"]
    except (ValueError, KeyError, TypeError):
        return False, "ran, but did not print the expected SessionStart JSON"
    if event != "SessionStart":
        return False, "ran, but hookEventName was not 'SessionStart'"
    return True, ""


#: A prompt guaranteed to match the ``git`` row of the shipped keyword table: any core install
#: always ships the `git-workflow` skill, so a working ``route`` command must print the
#: UserPromptSubmit JSON naming it for this prompt -- "no match" would mean broken, not quiet.
_ROUTE_PROBE_PROMPT: Final = "please help with this git commit and open a pull request"


def _route_probe_input() -> str:
    return json.dumps({"prompt": _ROUTE_PROBE_PROMPT})


def _check_route_output(stdout: str) -> tuple[bool, str]:
    out = stdout.strip()
    if not out:
        return (
            False,
            "ran, but printed nothing for a prompt the shipped table always matches",
        )
    try:
        payload = json.loads(out)
        event = payload["hookSpecificOutput"]["hookEventName"]
    except (ValueError, KeyError, TypeError):
        return False, "ran, but did not print the expected UserPromptSubmit JSON"
    if event != "UserPromptSubmit":
        return False, "ran, but hookEventName was not 'UserPromptSubmit'"
    return True, ""


def _floor_probe_input() -> str:
    """A ``Read`` of ``.env`` in the temp directory, denied by the built-in secret floor in
    every project with no settings file. Nothing is read; the hook only judges the call."""
    probe_dir = tempfile.gettempdir()
    return json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Read",
            "tool_input": {"file_path": os.path.join(probe_dir, ".env")},
            "cwd": probe_dir,
        }
    )


def _check_floor_output(stdout: str) -> tuple[bool, str]:
    try:
        decision = json.loads(stdout)["hookSpecificOutput"].get("permissionDecision")
    except (ValueError, KeyError, TypeError, AttributeError):
        decision = None
    if decision != "deny":
        return False, (
            "ran, but did not deny a Read of .env (an installed floor older than the "
            "built-in secret floor, perhaps)"
        )
    return True, ""


#: The three guild hooks. Each is a frozen description, not behaviour -- the generic
#: plan/apply/is_trusted/verify/resolve_command functions above read these fields; nothing here
#: is itself executable except the small probe/check_output callables, which differ enough (what
#: is sent, what counts as working) that writing them out per hook stays clearer than forcing
#: one shape over all three.
SESSION_HOOK: Final = HookSpec(
    event="SessionStart",
    matcher="",
    program_basenames=_GUILD_PROGRAM_BASENAMES,
    program_name="drunken-install",
    subcommand="context",
    timeout=None,
    verify_timeout=5.0,
    exit_code_hint="an older drunken-install without 'context', perhaps",
    fallback=GUILD_HOOK_FALLBACK,
    probe=_no_stdin,
    check_output=_check_session_output,
)

PROMPT_HOOK: Final = HookSpec(
    event="UserPromptSubmit",
    matcher="",
    program_basenames=_GUILD_PROGRAM_BASENAMES,
    program_name="drunken-install",
    subcommand="route",
    timeout=None,
    verify_timeout=5.0,
    exit_code_hint="an older drunken-install without 'route', perhaps",
    fallback=GUILD_ROUTE_FALLBACK,
    probe=_route_probe_input,
    check_output=_check_route_output,
)

FLOOR_HOOK: Final = HookSpec(
    event="PreToolUse",
    matcher="*",
    program_basenames=_FLOOR_PROGRAM_BASENAMES,
    program_name="drunken-hook",
    subcommand=None,
    timeout=_FLOOR_HOOK_TIMEOUT,
    verify_timeout=10.0,
    exit_code_hint="",
    fallback=GUILD_FLOOR_FALLBACK,
    probe=_floor_probe_input,
    check_output=_check_floor_output,
)

#: All three, in the order ``drunken-install hook`` plans/applies/prints them.
ALL_HOOKS: Final = (SESSION_HOOK, PROMPT_HOOK, FLOOR_HOOK)
