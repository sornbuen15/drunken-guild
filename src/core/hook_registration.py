"""Registering the guild's three hooks in a Claude settings file.

The SessionStart hook (``drunken-install context``), the UserPromptSubmit hook
(``drunken-install route``) and the user-level PreToolUse deny floor (``drunken-hook``) are the
same shape three times over: identify a program and an optional subcommand, resolve this
installation's own copy of it, merge or remove one entry in ``settings.json`` with the same
backup/idempotent/concurrent-edit-aborting safety, and run the recorded command with a probe to
prove it actually works before :mod:`core.doctor` trusts it. :class:`HookSpec` names what is
different about one hook; everything else below is written once and shared by all three.

Moved out of ``core.install`` (DG-one-hook-registration), which still owns ``default_settings_path``
(it needs :func:`core.install.default_target`, a skills concept this module has no reason to
know about) and the CLI wiring that calls the public functions below.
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

from .install import InstallRefusedError, _assert_inside, _is_link


@dataclass(frozen=True)
class HookSpec:
    """One guild hook's identity and how a doctor check proves it works.

    *program_basenames* and *subcommand* (``None`` for the floor, which takes no subcommand) are
    what :func:`_command_matches` checks a recorded command against. *matcher* and *timeout* are
    written into the settings entry when one is added (*timeout* omitted when ``None``).
    *program_name* is the bare name :func:`_is_trusted` falls back to ``shutil.which`` for.
    *probe* builds the stdin a doctor check sends the real program; *check_output* reads its
    stdout; *exit_code_hint* is appended to a non-zero exit's message, empty for none.
    """

    event: str
    matcher: str
    program_basenames: frozenset[str]
    program_name: str
    subcommand: Optional[str]
    timeout: Optional[int]
    exit_code_hint: str
    probe: Callable[[], Optional[str]]
    check_output: Callable[[str], tuple[bool, str]]


@dataclass
class HookPlan:
    """What ``drunken-install hook`` found, and what it would do about it."""

    settings_path: Path
    action: str  # "add" | "already-present" | "remove" | "not-present" | "refused"
    reason: str = ""
    #: The command that would be written (for "add"), or the one already
    #: there (for "already-present"/"remove"). Empty for "not-present"/"refused".
    command: str = ""
    #: False only for "add" when nothing resolved to an absolute path and
    #: *command* is the bare fallback instead (DG-513 item 1) — true
    #: otherwise, including when nothing is being added at all.
    resolved: bool = True


def _quote_path_for_command(path: str) -> str:
    """*path* as one token, always double-quoted.

    Not "only when it has a space": a bare, unquoted Windows path fed back
    through :func:`_split_hook_command`'s ``shlex.split(..., posix=True)``
    has every backslash treated as an escape character and stripped —
    found by the doctor check's own end-to-end test failing on exactly the
    no-spaces-in-the-path case, the common one. Quoting unconditionally
    means parsing it back is the one case already proven to round-trip.
    """
    if os.name == "nt":
        return f'"{path}"'
    return shlex.quote(path)


#: The two basenames a ``drunken-install`` program may legitimately have,
#: compared casefolded — identifies both the SessionStart and the
#: UserPromptSubmit command (they differ only by their trailing subcommand).
_GUILD_PROGRAM_BASENAMES: Final = frozenset({"drunken-install", "drunken-install.exe"})

#: The bare command, used only when nothing resolves to an absolute path
#: (:func:`resolve_hook_command`) — a last resort, not the usual case.
GUILD_HOOK_FALLBACK: Final = "drunken-install context"
#: The ``route`` twin of :data:`GUILD_HOOK_FALLBACK` — see :func:`resolve_route_hook_command`.
GUILD_ROUTE_FALLBACK: Final = "drunken-install route"

#: DG-584: the bare fallback for the user-level ``PreToolUse`` deny floor, and the two
#: basenames its program may legitimately have, compared casefolded.
GUILD_FLOOR_FALLBACK: Final = "drunken-hook"
_FLOOR_PROGRAM_BASENAMES: Final = frozenset({"drunken-hook", "drunken-hook.exe"})

#: Seconds the harness gives the floor per call -- the same as the project-level entry this
#: repository's own ``.claude/settings.json`` has always carried.
_FLOOR_HOOK_TIMEOUT: Final = 30

#: The two basenames a ``drunken-install`` program may legitimately have,
#: compared casefolded — see :func:`_running_drunken_install`.
_DRUNKEN_INSTALL_NAMES: Final = ("drunken-install", "drunken-install.exe")


def _running_drunken_install() -> Optional[str]:
    """``sys.argv[0]``, if this process IS a ``drunken-install`` run (DG-514 blocker B).

    Confirmed by reproduction, both through a plain ``uv tool install`` and through a fresh venv
    built from a release-candidate wheel: a Windows console-script launcher's ``sys.argv[0]`` is
    the path the launcher was actually invoked as — not ``sys.executable`` (that is always the
    venv's own ``python.exe``, embedded in the launcher at install time) — but with the ``.exe``
    suffix stripped relative to the file that is actually on disk. ``os.path.isfile(argv[0])`` is
    therefore False for the bare name and True only once ``.exe`` is appended back; both forms are
    tried here before giving up on this candidate. On a non-Windows launcher argv[0] already
    matches the real file, so the plain form alone succeeds there.

    Deliberately ``os.path``, never ``pathlib.Path``: a test exercising this module's Windows
    formatting monkeypatches ``os.name`` to ``"nt"`` while actually running on POSIX (there is no
    other way to exercise that branch on a POSIX CI runner) — ``pathlib.Path()`` reads ``os.name``
    at *construction* time and raises ``NotImplementedError`` building a ``WindowsPath`` on a real
    POSIX system, while ``os.path`` stays bound to the real platform's implementation, decided
    once when ``os`` itself was imported.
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
            # Absolute: the hook runs later from another cwd (DG-514 review).
            return os.path.abspath(candidate)
    return None


def resolve_hook_command() -> tuple[str, bool]:
    """The command the SessionStart hook should run, and whether it resolved.

    DG-513 item 1: the bare command ``drunken-install context`` fails
    *silently* when the directory running the hook does not have it on
    PATH — exit 127, no context, no visible error, the exact failure mode
    this feature exists to end. An absolute path removes PATH from the
    question entirely.

    Tried in order (DG-514 blocker B changed this order — see
    :func:`_running_drunken_install`'s docstring for the reproduction that found it):

    1. **The installation actually running this call** — confirmed by reproduction to be the one
       that matters: running ``drunken-install hook --apply`` from a venv's own executable
       recorded a DIFFERENT, older installation that merely happened to be first on PATH, because
       ``shutil.which`` used to be tried first. Whoever is running the hook setup is who the hook
       should run later.
    2. **The console script that should sit next to the running interpreter** (covers a venv
       whose ``Scripts``/``bin`` is not on PATH — exactly how a project's own ``.venv`` is
       normally *not* on PATH, and argv[0] does not help there since it is often just the bare
       command name typed on a shell already on PATH).
    3. ``drunken-install`` on PATH (covers a ``uv tool install`` reached some other way — a shim,
       a symlink, anything argv[0]/sys.executable did not already resolve).

    The bare fallback is returned, with ``resolved=False``, only when none of the three exist;
    the caller is responsible for surfacing that.
    """
    return _resolve_drunken_install_command("context", GUILD_HOOK_FALLBACK)


def _resolve_drunken_install_command(
    subcommand: str, fallback: str
) -> tuple[str, bool]:
    """The shared three-tier search behind :func:`resolve_hook_command` and
    :func:`resolve_route_hook_command` (DG-515) — only the trailing subcommand and the bare
    fallback differ between a ``SessionStart`` hook and a ``UserPromptSubmit`` one."""
    found = _running_drunken_install()
    if not found:
        # os.path, not pathlib.Path -- see _running_drunken_install's docstring for why.
        name = "drunken-install.exe" if os.name == "nt" else "drunken-install"
        candidate = os.path.abspath(os.path.join(os.path.dirname(sys.executable), name))
        if os.path.isfile(candidate):
            found = candidate
    if not found:
        found = shutil.which("drunken-install")
    if found:
        return f"{_quote_path_for_command(found)} {subcommand}", True
    return fallback, False


def resolve_route_hook_command() -> tuple[str, bool]:
    """The command the UserPromptSubmit (``route``) hook should run, and whether it resolved.

    The ``route`` twin of :func:`resolve_hook_command` (DG-515) — same reasoning, same
    three-tier search, through :func:`_resolve_drunken_install_command`.
    """
    return _resolve_drunken_install_command("route", GUILD_ROUTE_FALLBACK)


def resolve_floor_hook_command() -> tuple[str, bool]:
    """The command the user-level ``PreToolUse`` deny floor should run, and whether it resolved.

    DG-584: before this, nothing registered ``drunken-hook`` outside a project that tracked
    ``.claude/settings.json`` -- which REQ-019 forbids -- so the floor protected no guild
    project. Same rule as :func:`resolve_hook_command`: whoever runs the setup is who the hook
    runs later, so the ``drunken-hook`` beside the running ``drunken-install`` comes first,
    then the one beside this interpreter, then ``drunken-hook`` on PATH. One token, quoted:
    the floor takes its event on stdin and no subcommand.
    """
    # os.path, not pathlib.Path -- see _running_drunken_install's docstring for why.
    name = "drunken-hook.exe" if os.name == "nt" else "drunken-hook"
    directories = []
    running = _running_drunken_install()
    if running:
        directories.append(os.path.dirname(running))
    directories.append(os.path.dirname(sys.executable))
    for directory in directories:
        candidate = os.path.abspath(os.path.join(directory, name))
        if os.path.isfile(candidate):
            return _quote_path_for_command(candidate), True
    found = shutil.which("drunken-hook")
    if found:
        return _quote_path_for_command(found), True
    return GUILD_FLOOR_FALLBACK, False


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

    ``shlex.split(..., posix=True)`` is used deliberately *always*, even on
    Windows: it strips the double quotes :func:`resolve_hook_command` wraps
    an absolute path in, and a bare backslash in a Windows path (``C:\\Users
    \\...``) is not a POSIX escape character unless it precedes a quote or
    another backslash, so a plain path survives unchanged. ``posix=False``
    was tried first and rejected — it leaves the quote characters inside the
    token, which breaks the quoted-path case this exists for.
    """
    try:
        return shlex.split(command.strip(), posix=True)
    except ValueError:
        # An unterminated quote, say — fall back to the crudest possible
        # split rather than raise out of a doctor check.
        return command.split()


def _command_matches(command: Any, spec: HookSpec) -> bool:
    """Is *command* exactly *spec*'s program with *spec*'s subcommand (or, for the floor, with
    no subcommand at all) -- nothing else?

    Exactly the shape, never a substring/regex match (round 2 of DG-513's review): an unanchored
    pattern accepted ``evil-drunken-install.exe context`` and ``"not-drunken-install.exe"
    context`` as our own entry, and the doctor check would then *execute* whatever that command
    actually was. Identification only; see :func:`_is_trusted` for the second, execution-time
    layer.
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


def _is_guild_command(command: Any) -> bool:
    """Is *command* exactly ``<drunken-install> context`` — nothing else? See
    :func:`_command_matches`."""
    return _command_matches(command, SESSION_HOOK)


def _is_guild_route_command(command: Any) -> bool:
    """The ``UserPromptSubmit`` twin of :func:`_is_guild_command`: exactly
    ``<drunken-install> route`` — nothing else."""
    return _command_matches(command, PROMPT_HOOK)


def _is_guild_floor_command(command: Any) -> bool:
    """Is *command* exactly one token naming ``drunken-hook`` -- nothing else? (DG-584)

    A project's own ``uv run ... drunken-hook`` entry is deliberately *not* ours: it lives in
    that project's settings, and ``--remove`` must never take it.
    """
    return _command_matches(command, FLOOR_HOOK)


def _entry_matches(hook_entry: Any, spec: HookSpec) -> bool:
    if not isinstance(hook_entry, dict):
        return False
    return any(
        isinstance(h, dict) and _command_matches(h.get("command"), spec)
        for h in hook_entry.get("hooks") or []
    )


def _command_in(
    settings: dict[str, Any], event: str, identify: Callable[[Any], bool]
) -> Optional[str]:
    """The command of the guild's own *event* entry, if one is there (matched by *identify*)."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return None
    entries = hooks.get(event)
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for h in entry.get("hooks") or []:
            if isinstance(h, dict) and identify(h.get("command")):
                return str(h.get("command"))
    return None


def _unresolved_warning() -> str:
    return (
        "could not resolve an absolute path to drunken-install; using the bare "
        "command, which fails silently (no context, no visible error) if it is "
        "not on PATH when the hook runs"
    )


def _plan_add(
    settings_path: Path,
    resolver: Callable[[], tuple[str, bool]],
    *,
    file_will_be_created: bool,
) -> HookPlan:
    command, resolved = resolver()
    notes = []
    if file_will_be_created:
        notes.append("the settings file does not exist yet; it would be created")
    if not resolved:
        notes.append(_unresolved_warning())
    return HookPlan(
        settings_path, "add", reason=" ".join(notes), command=command, resolved=resolved
    )


def _plan_hook_generic(
    settings_path: Path,
    spec: HookSpec,
    *,
    remove: bool,
    identify: Callable[[Any], bool],
    resolver: Callable[[], tuple[str, bool]],
) -> HookPlan:
    """Shared shape behind :func:`plan_hook`, :func:`plan_route_hook` and
    :func:`plan_floor_hook` -- plan-first, read-only, for all three hooks."""
    settings_path = Path(settings_path)
    if not settings_path.is_file():
        if remove:
            return HookPlan(settings_path, "not-present")
        return _plan_add(settings_path, resolver, file_will_be_created=True)
    try:
        settings = _load_settings(settings_path)
    except InstallRefusedError as exc:
        return HookPlan(settings_path, "refused", str(exc))
    existing = _command_in(settings, spec.event, identify)
    if remove:
        return HookPlan(
            settings_path,
            "remove" if existing else "not-present",
            command=existing or "",
        )
    if existing:
        return HookPlan(settings_path, "already-present", command=existing)
    return _plan_add(settings_path, resolver, file_will_be_created=False)


def plan_hook(settings_path: Path, *, remove: bool = False) -> HookPlan:
    """What applying (or removing) the guild's SessionStart hook would do. Read-only."""
    return _plan_hook_generic(
        settings_path,
        SESSION_HOOK,
        remove=remove,
        identify=_is_guild_command,
        resolver=resolve_hook_command,
    )


def plan_route_hook(settings_path: Path, *, remove: bool = False) -> HookPlan:
    """What applying (or removing) the guild's UserPromptSubmit (``route``) hook would do.
    Read-only -- the ``route`` twin of :func:`plan_hook` (DG-515)."""
    return _plan_hook_generic(
        settings_path,
        PROMPT_HOOK,
        remove=remove,
        identify=_is_guild_route_command,
        resolver=resolve_route_hook_command,
    )


def plan_floor_hook(settings_path: Path, *, remove: bool = False) -> HookPlan:
    """What applying (or removing) the guild's PreToolUse deny floor would do. Read-only
    (DG-584)."""
    return _plan_hook_generic(
        settings_path,
        FLOOR_HOOK,
        remove=remove,
        identify=_is_guild_floor_command,
        resolver=resolve_floor_hook_command,
    )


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
    _assert_inside(root, path)
    if _is_link(path):
        raise InstallRefusedError(
            f"{path} is a link.", remediation="Nothing was written."
        )
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".drunken-install-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _apply_hook_generic(
    settings_path: Path,
    spec: HookSpec,
    *,
    apply: bool,
    remove: bool,
    identify: Callable[[Any], bool],
    resolver: Callable[[], tuple[str, bool]],
) -> HookPlan:
    """Shared shape behind :func:`apply_hook`, :func:`apply_route_hook` and
    :func:`apply_floor_hook` -- plan first, back up, write atomically, abort on a concurrent
    edit, for all three hooks."""
    settings_path = Path(settings_path)
    plan = _plan_hook_generic(
        settings_path, spec, remove=remove, identify=identify, resolver=resolver
    )
    if plan.action == "refused":
        if apply:
            raise InstallRefusedError(plan.reason, remediation="Nothing was changed.")
        return plan
    if not apply or plan.action in ("already-present", "not-present"):
        return plan

    root = settings_path.parent
    if _is_link(settings_path) or _is_link(root):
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
        else _merge_add(settings, plan.command, spec)
    )
    if existed:
        # DG-513 item 6: re-read immediately before writing, not only once at
        # the top — a second writer between the first read and now must
        # abort rather than have its edit silently overwritten. NTFS ACL
        # entries set directly on this file are not preserved across the
        # atomic replace below; see GETTING_STARTED.md.
        current_bytes = settings_path.read_bytes() if settings_path.is_file() else None
        if current_bytes != original_bytes:
            raise InstallRefusedError(
                f"{settings_path} changed on disk since it was read; "
                "refusing to overwrite a concurrent edit.",
                remediation="Nothing was written. Run this again.",
            )
    _write_json_atomic(settings_path, new_settings, root)
    return plan


def apply_hook(
    settings_path: Path, *, apply: bool = False, remove: bool = False
) -> HookPlan:
    """Plan (``apply=False``) or perform adding/removing the guild's SessionStart hook."""
    return _apply_hook_generic(
        settings_path,
        SESSION_HOOK,
        apply=apply,
        remove=remove,
        identify=_is_guild_command,
        resolver=resolve_hook_command,
    )


def apply_route_hook(
    settings_path: Path, *, apply: bool = False, remove: bool = False
) -> HookPlan:
    """Plan (``apply=False``) or perform adding/removing the guild's UserPromptSubmit
    (``route``) hook. The ``route`` twin of :func:`apply_hook` (DG-515)."""
    return _apply_hook_generic(
        settings_path,
        PROMPT_HOOK,
        apply=apply,
        remove=remove,
        identify=_is_guild_route_command,
        resolver=resolve_route_hook_command,
    )


def apply_floor_hook(
    settings_path: Path, *, apply: bool = False, remove: bool = False
) -> HookPlan:
    """Plan (``apply=False``) or perform adding/removing the guild's PreToolUse deny floor
    (DG-584) -- same plan-first, backup, idempotent, concurrent-edit-aborting merge."""
    return _apply_hook_generic(
        settings_path,
        FLOOR_HOOK,
        apply=apply,
        remove=remove,
        identify=_is_guild_floor_command,
        resolver=resolve_floor_hook_command,
    )


def _real_path(raw: str) -> str:
    """A path's canonical form for comparing two commands' programs.

    ``os.path.normcase`` lower-cases on Windows (filesystem paths there are
    case-insensitive) and is a no-op on POSIX; ``os.path.realpath`` resolves
    ``..``/symlinks. Comparing this, not the raw strings, is what makes two
    different-looking paths to the same file compare equal — and two
    same-named files in different directories compare *unequal*, which is
    the whole point.
    """
    return os.path.normcase(os.path.realpath(raw))


def _is_trusted(
    command: str, resolver: Callable[[], tuple[str, bool]], which_name: str
) -> bool:
    """Does *command*'s program resolve to **this installation's own** copy of it -- not merely
    a file of the right name?

    DG-513 round 2, layer (b): identification (:func:`_command_matches`) only checks the
    *shape* of the command -- a program named exactly right, sitting in an attacker-controlled
    directory, passes it. This is the check a doctor runs before actually executing anything:
    the program must resolve to the same file *resolver* would produce right now, or to
    ``shutil.which(which_name)`` -- both describe *this machine's* real installation, never the
    command recorded in a settings file.
    """
    argv = _split_hook_command(command)
    if not argv:
        return False
    candidate = _real_path(argv[0])

    current_command, resolved = resolver()
    if resolved:
        current_argv = _split_hook_command(current_command)
        if current_argv and _real_path(current_argv[0]) == candidate:
            return True

    found = shutil.which(which_name)
    if found and _real_path(found) == candidate:
        return True
    return False


def is_trusted_hook_command(command: str) -> bool:
    """Does *command*'s program resolve to this installation's own ``drunken-install``? See
    :func:`_is_trusted`."""
    return _is_trusted(command, resolve_hook_command, "drunken-install")


def is_trusted_route_hook_command(command: str) -> bool:
    """The ``route`` twin of :func:`is_trusted_hook_command` (DG-515)."""
    return _is_trusted(command, resolve_route_hook_command, "drunken-install")


def is_trusted_floor_hook_command(command: str) -> bool:
    """The floor twin of :func:`is_trusted_hook_command` (DG-584): the recorded program must
    resolve to this installation's own ``drunken-hook``."""
    return _is_trusted(command, resolve_floor_hook_command, "drunken-hook")


def _verify(command: str, spec: HookSpec, *, timeout: float) -> tuple[bool, str]:
    """The subprocess part shared by :func:`verify_hook_command`,
    :func:`verify_route_hook_command` and :func:`verify_floor_hook_command`: run the recorded
    program with *spec*'s probe on stdin and let *spec*'s own check interpret stdout. Presence
    of an entry in ``settings.json`` is not the same as it working -- the recorded program can
    be missing, moved, or too old to carry the subcommand/behaviour at all, and that fails
    *silently* wherever the hook runs. So this runs the real command, briefly, rather than
    trust the file.
    """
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


def verify_hook_command(command: str, *, timeout: float = 5.0) -> tuple[bool, str]:
    """Actually run *command* and check it behaves like our own SessionStart hook
    (DG-513 item 1)."""
    return _verify(command, SESSION_HOOK, timeout=timeout)


#: A prompt guaranteed to match the ``git`` row of the shipped keyword table (DG-515): any
#: core install always ships the `git-workflow` skill, so a working ``route`` command must
#: print the UserPromptSubmit JSON naming it for this prompt — "no match" would mean broken,
#: not quiet, for this specific probe.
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


def verify_route_hook_command(
    command: str, *, timeout: float = 5.0
) -> tuple[bool, str]:
    """Actually run *command* with a known-to-match prompt on stdin and check it behaves like
    our own ``route`` hook (the ``route`` twin of :func:`verify_hook_command`, DG-515)."""
    return _verify(command, PROMPT_HOOK, timeout=timeout)


def _floor_probe_input() -> str:
    """A ``Read`` of ``.env`` in the temp directory -- denied by the secret floor built into
    ``drunken-hook`` since DG-577, in every project, with no settings file. Nothing is read;
    the hook only judges the call."""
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


def verify_floor_hook_command(
    command: str, *, timeout: float = 10.0
) -> tuple[bool, str]:
    """Run *command* with a probe a working floor must refuse, and check that it does (DG-584).

    Present is not the same as protecting: an installed floor older than the built-in secret
    floor answers silence, and this is the check that tells the two apart.
    """
    return _verify(command, FLOOR_HOOK, timeout=timeout)


#: The three guild hooks. Each is a frozen description, not behaviour -- the generic plan/apply/
#: is_trusted/verify functions above read these fields; nothing here is itself executable except
#: the small probe/check callables, which differ enough (what is sent, what counts as working)
#: that writing them out per hook stays clearer than forcing one shape over all three.
SESSION_HOOK: Final = HookSpec(
    event="SessionStart",
    matcher="",
    program_basenames=_GUILD_PROGRAM_BASENAMES,
    program_name="drunken-install",
    subcommand="context",
    timeout=None,
    exit_code_hint="an older drunken-install without 'context', perhaps",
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
    exit_code_hint="an older drunken-install without 'route', perhaps",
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
    exit_code_hint="",
    probe=_floor_probe_input,
    check_output=_check_floor_output,
)
