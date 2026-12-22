"""``drunken-install`` puts the guild's skills into ``~/.claude/skills`` from the installed package — DG-499.

REQ-022: a new skill reaches a machine that has the guild installed with one command, no clone and no
model call. The skills travel inside the wheel as ``drunken_skills`` (DG-498); this reads that copy —
or, run from a source checkout, the repository's own ``skills/`` — and makes the target match it.

It is the only installer, and it behaves the same on Windows and POSIX. The shell scripts it
replaced disagreed with each other; ``RETIRED.md`` records them.

* **Install/update:** each skill folder is copied file by file; a file is rewritten only when its
  bytes differ, through a temporary file and an atomic replace, so an interrupted run leaves either
  the old file or the new one.
* **Never through a link.** A target folder or file that is a symlink is refused for that skill and
  named; the target root itself being a link refuses the whole run.
* **Prune is opt-in and narrow.** ``--prune`` lists, ``--prune-apply`` removes, and only names on
  ``scripts/install/retired_skills.txt``; anything else installed but not shipped is reported as
  unrecognised and never removed (a hand-written skill was once deleted by a broader first cut).
* **The target is explicit.** ``--target`` or ``~/.claude/skills``; an unresolvable home refuses
  rather than writing relative to wherever the shell happens to be (DG-359). Tests always pass
  ``--target``, so nothing here is ever run against the real one.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import sysconfig
import tempfile
from dataclasses import dataclass, field
from importlib import resources as importlib_resources
from importlib import util as importlib_util
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Iterator, Optional, Sequence

from .errors import DrunkenError, ValidationError

if TYPE_CHECKING:
    # DG-518: `orphans` is imported lazily at call time everywhere else in
    # this module (`core.doctor` imports `core.install`, so a module-level
    # import here would be circular) -- this branch never runs, it only
    # gives mypy the names used in the type hints below.
    from . import orphans as orphans_types

    # hook_registration imports InstallRefusedError/_is_link/_assert_inside from this module at
    # its own top level; importing it back here for real would cycle, so this name is for mypy
    # only -- `from __future__ import annotations` keeps every annotation below unevaluated.
    from .hook_registration import HookPlan

#: Where a source checkout keeps the skills when ``drunken_skills`` is not importable.
_SOURCE_TREE = Path(__file__).resolve().parent.parent.parent


class InstallRefusedError(ValidationError):
    """The run was refused before it changed anything."""


@dataclass
class SkillAction:
    name: str
    status: str  # "new" | "updated" | "unchanged" | "refused"
    files: list[str] = field(default_factory=list)
    reason: str = ""


@dataclass
class Orphan:
    name: str
    kind: str  # "retired" | "unrecognised"
    note: str = ""


@dataclass
class InstallResult:
    source: Path
    target: Path
    applied: bool
    skills: list[SkillAction] = field(default_factory=list)
    index_updated: bool = False
    orphans: list[Orphan] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)


def _package_dir(name: str) -> Optional[Path]:
    """Where an installed package's files live, found without importing it.

    ``importlib.resources.files`` is not used: ``drunken_skills`` is the repository's ``skills/``
    folder under an importable name and has no ``__init__.py``, so it is a namespace package and
    ``files()`` hands back a multiplexed path that is not a directory (found by installing the
    wheel into a clean venv; tests that run from the source tree never see it).
    """
    try:
        spec = importlib_util.find_spec(name)
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.submodule_search_locations:
        return None
    for location in spec.submodule_search_locations:
        if Path(location).is_dir():
            return Path(location)
    return None


def packaged_skills_dir() -> Path:
    """The skills shipped with this install: the wheel's ``drunken_skills``, else the repo's ``skills/``."""
    root = _package_dir("drunken_skills")
    if root is not None:
        return root
    candidate = _SOURCE_TREE / "skills"
    if candidate.is_dir():
        return candidate
    raise InstallRefusedError(
        "no packaged skills were found, and this is not a source checkout.",
        remediation="Reinstall: uv tool install --force <the guild>.",
    )


def _plain_name(name: str) -> bool:
    """A single path component: no separators, no drive, not '.' or '..', not empty."""
    return (
        bool(name) and name not in (".", "..") and not any(c in name for c in "/\\:\0")
    )


def retired_names() -> frozenset[str]:
    """The only names ``--prune-apply`` may ever remove (``retired_skills.txt``, minus comments)."""
    candidates: list[Path] = []
    scripts = _package_dir("scripts")
    if scripts is not None:
        candidates.append(scripts / "install" / "retired_skills.txt")
    candidates.append(_SOURCE_TREE / "scripts" / "install" / "retired_skills.txt")
    for path in candidates:
        if path.is_file():
            text = path.read_text(encoding="utf-8-sig")
            return frozenset(
                line.strip()
                for line in text.splitlines()
                if line.strip()
                and not line.lstrip().startswith("#")
                and _plain_name(line.strip())
            )
    return frozenset()


def _extras_skill_names() -> frozenset[str]:
    """Skill names the packaged ``drunken-extras`` plugin ships (DG-514).

    A name here must never be reported or removed as retired or unrecognised: these are shipped by
    this very package, through ``drunken-install extras``, not abandoned. Imported lazily — module
    level would be circular, since ``install_extras`` itself imports from this module. Any failure
    to find the packaged extras (none built, or a stripped-down install) is read as "no extras
    names to exclude", never as a reason to fail the caller.
    """
    from . import install_extras

    try:
        return frozenset(install_extras.extras_skill_names())
    except InstallRefusedError:
        return frozenset()


def _extras_agent_names() -> frozenset[str]:
    """Agent adapter names the packaged ``drunken-extras`` plugin ships (DG-514). See
    :func:`_extras_skill_names` — same reasoning, same fallback."""
    from . import install_extras

    try:
        return frozenset(install_extras.extras_agent_names())
    except InstallRefusedError:
        return frozenset()


def _external_names(source: Path) -> frozenset[str]:
    path = source / ".external"
    if not path.is_file():
        return frozenset()
    return frozenset(
        line.strip()
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


def _walk_no_links(root: Path) -> Iterator[Path]:
    """Every path under *root*, depth-first, never descending into a link.

    ``Path.rglob`` does not know a Windows junction from an ordinary folder: a junction is a
    reparse point, but ``Path.is_symlink()`` (and ``os.path.islink``) is False for one — see
    ``_is_link`` below, confirmed on this build. ``rglob`` therefore follows a junction wherever
    it leads, and a folder planted back into its own tree — one junction suffices to go deep,
    two cross-referencing ones make the walk double in size every level — turns the walk
    exponential: measured, two such junctions produced 20000 entries in 6s and kept climbing
    (DG-510). The caller's own ``_is_link`` check still refuses the junction itself; this only
    stops the walk from ever stepping through it.
    """
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            yield entry
            if entry.is_dir() and not _is_link(entry):
                stack.append(entry)


def _skill_folders(source: Path) -> dict[str, Path]:
    """{install name: source folder} for every folder that holds a SKILL.md; duplicates refuse."""
    found: dict[str, Path] = {}
    skill_mds = (p for p in _walk_no_links(source) if p.name == "SKILL.md")
    for skill_md in sorted(skill_mds):
        folder = skill_md.parent
        if folder == source:
            continue
        if folder.name in found:
            raise InstallRefusedError(
                f"two skills share the folder name {folder.name!r}; they would install to the "
                f"same place ({found[folder.name]} and {folder}).",
                remediation="Rename one of them in the source; nothing was changed.",
            )
        found[folder.name] = folder
    return found


def _files_in(folder: Path) -> list[Path]:
    out: list[Path] = []
    for path in sorted(_walk_no_links(folder)):
        if _is_link(path):
            raise InstallRefusedError(
                f"the source skill file {path} is a symlink.",
                remediation="The shipped skills hold real files only; nothing was changed.",
            )
        if path.is_file():
            out.append(path.relative_to(folder))
    return out


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _differs(source: Path, target: Path) -> bool:
    return not target.is_file() or _digest(source) != _digest(target)


#: Windows marks symlinks, junctions and every other reparse point with this attribute bit.
_REPARSE_POINT = 0x400


def _is_link(path: Path) -> bool:
    """True for a symlink, and on Windows for a junction or any other reparse point.

    ``Path.is_symlink()`` is False for a junction (checked on this Windows/Python build), and a
    junction used as the install target was written straight through (review of #186). A reparse
    point is treated as a link here, the conservative direction: the tool refuses and says so.
    """
    if path.is_symlink():
        return True
    try:
        attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & _REPARSE_POINT)


def _behind_a_link(target_root: Path, path: Path) -> Optional[Path]:
    """The first link on the way from *target_root* (exclusive) down to *path*, if any."""
    current = path
    while current != target_root and target_root in current.parents:
        if _is_link(current):
            return current
        current = current.parent
    return None


def _plan_skill(name: str, src: Path, target_root: Path) -> SkillAction:
    dest = target_root / name
    rels = _files_in(src)
    if _is_link(dest):
        return SkillAction(name, "refused", reason=f"{dest} is a link, not touched")
    for rel in rels:
        link = _behind_a_link(target_root, dest / rel)
        if link is not None:
            return SkillAction(name, "refused", reason=f"{link} is a link, not touched")
    changed = [rel.as_posix() for rel in rels if _differs(src / rel, dest / rel)]
    if not dest.exists():
        return SkillAction(name, "new", changed)
    return SkillAction(name, "updated" if changed else "unchanged", changed)


def _assert_inside(root: Path, target: Path) -> None:
    """Refuse to write *target* unless nothing between *root* and it is a link and it stays inside *root*.

    Checked again here, at write time, not only while planning: a link planted between the plan and
    the write (review of #186, reproduced) would otherwise be followed. The root itself counts: a
    link planted AS the root makes every path below it resolve "inside" it.
    """
    if _is_link(root):
        raise InstallRefusedError(
            f"{root} became a link while installing; refusing to write through it.",
            remediation="Nothing more was written; check what changed the target and run this again.",
        )
    link = _behind_a_link(root, target)
    if link is not None:
        raise InstallRefusedError(
            f"{link} became a link while installing; refusing to write through it.",
            remediation="Nothing more was written; check what changed the target and run this again.",
        )
    resolved_root = root.resolve()
    resolved_parent = target.parent.resolve()
    if (
        resolved_root != resolved_parent
        and resolved_root not in resolved_parent.parents
    ):
        raise InstallRefusedError(
            f"{target} resolves outside {root}; refusing to write it.",
            remediation="Nothing more was written.",
        )


def _write_atomic(source: Path, target: Path, root: Path) -> None:
    _assert_inside(root, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    _assert_inside(root, target)
    if _is_link(target):
        raise InstallRefusedError(
            f"{target} is a link.", remediation="Nothing more was written."
        )
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".drunken-install-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(source.read_bytes())
        shutil.copymode(source, tmp_name)
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _apply_skill(action: SkillAction, src: Path, target_root: Path) -> None:
    for rel in action.files:
        _write_atomic(src / rel, target_root / action.name / rel, target_root)


def _installed_names(target_root: Path) -> list[str]:
    if not target_root.is_dir():
        return []
    names = []
    for entry in sorted(target_root.iterdir()):
        if _is_link(entry) or (entry.is_dir() and (entry / "SKILL.md").is_file()):
            names.append(entry.name)
    return names


def _find_orphans(
    target_root: Path,
    ours: set[str],
    external: frozenset[str],
    retired: frozenset[str],
    extras: frozenset[str] = frozenset(),
) -> list[Orphan]:
    """Everything installed under *target_root* that this install did not just write.

    A name the packaged ``drunken-extras`` plugin ships (*extras*) is never reported here at all —
    not "retired", not "unrecognised" — because ``drunken-install extras`` put it there on
    purpose, and a name can be on ``retired_skills.txt`` *and* shipped today under
    ``drunken-extras`` at the same time (DG-514): "currently shipped elsewhere" must win over "on
    the retired list", the same rule ``doctor.py`` applies.
    """
    orphans: list[Orphan] = []
    for name in _installed_names(target_root):
        if name in ours or name in external or name in extras:
            continue
        kind = "retired" if name in retired else "unrecognised"
        note = "link, not touched" if _is_link((target_root / name)) else ""
        orphans.append(Orphan(name, kind, note))
    return orphans


def _prune(target_root: Path, orphans: list[Orphan]) -> list[str]:
    removed: list[str] = []
    for orphan in orphans:
        path = target_root / orphan.name
        if orphan.kind != "retired" or not _plain_name(orphan.name):
            continue
        if _is_link(path) or not path.is_dir():
            continue
        shutil.rmtree(path)
        removed.append(orphan.name)
    return removed


def _sync_index(source: Path, target_root: Path, apply: bool) -> bool:
    src = source / "INDEX.md"
    if not src.is_file():
        return False
    dest = target_root / "INDEX.md"
    if _is_link(dest):
        raise InstallRefusedError(
            f"{dest} is a link.", remediation="Nothing was changed."
        )
    changed = _differs(src, dest)
    if changed and apply:
        _write_atomic(src, dest, target_root)
    return changed


def install_skills(
    target_root: Path,
    *,
    source: Optional[Path] = None,
    apply: bool = True,
    prune: bool = False,
    prune_apply: bool = False,
) -> InstallResult:
    """Plan (``apply=False``) or perform the install of the packaged skills into *target_root*."""
    if prune_apply and not prune:
        raise InstallRefusedError(
            "--prune-apply needs --prune: list what would be removed first.",
            remediation="Run with --prune, read the list, then add --prune-apply.",
        )
    target_root = Path(target_root)
    if _is_link(target_root):
        raise InstallRefusedError(
            f"the target {target_root} is a link.",
            remediation="Point --target at the real folder; nothing was changed.",
        )
    src_root = Path(source) if source is not None else packaged_skills_dir()
    folders = _skill_folders(src_root)
    actions = [
        _plan_skill(name, folder, target_root) for name, folder in folders.items()
    ]

    result = InstallResult(src_root, target_root, applied=apply, skills=actions)
    if apply:
        target_root.mkdir(parents=True, exist_ok=True)
        for action in actions:
            if action.status in ("new", "updated"):
                _apply_skill(action, folders[action.name], target_root)
    result.index_updated = _sync_index(src_root, target_root, apply)
    result.orphans = _find_orphans(
        target_root,
        set(folders),
        _external_names(src_root),
        retired_names(),
        _extras_skill_names(),
    )
    if prune and prune_apply and apply:
        result.pruned = _prune(target_root, result.orphans)
    return result


def packaged_agents_dir() -> Path:
    """The agent adapters shipped with this install: the wheel's ``drunken_agents``, else ``agents/``."""
    root = _package_dir("drunken_agents")
    if root is not None:
        return root
    candidate = _SOURCE_TREE / "agents"
    if candidate.is_dir():
        return candidate
    raise InstallRefusedError(
        "no packaged agents were found, and this is not a source checkout.",
        remediation="Reinstall: uv tool install --force <the guild>.",
    )


@dataclass
class AgentsResult:
    source: Path
    target: Path
    applied: bool
    agents: list[SkillAction] = field(default_factory=list)
    index_updated: bool = False
    orphans: list[str] = field(default_factory=list)


def _manifest_roles(source: Path) -> dict[str, str]:
    """{role: skill it needs} from ``_sources.json``; any malformed entry is a refusal, never a skip."""
    path = source / "_sources.json"
    if not path.is_file():
        raise InstallRefusedError(
            f"{path} is missing, so no role's skill dependency can be verified.",
            remediation="Reinstall the package; no agent was installed.",
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise InstallRefusedError(
            f"{path} cannot be read as JSON: {exc}",
            remediation="No agent was installed.",
        ) from exc
    if not isinstance(data, dict) or not data:
        raise InstallRefusedError(
            f"{path} must be a non-empty JSON object.",
            remediation="No agent was installed.",
        )
    roles: dict[str, str] = {}
    for role, entry in data.items():
        skill = entry.get("skill") if isinstance(entry, dict) else None
        if not isinstance(skill, str) or not skill.strip():
            raise InstallRefusedError(
                f"role {role!r} in {path} names no skill.",
                remediation="No agent was installed.",
            )
        roles[role] = skill.strip()
    return roles


def _adapter_names(source: Path) -> list[str]:
    return sorted(
        p.stem for p in source.glob("*.md") if p.name != "INDEX.md" and p.is_file()
    )


def _agents_problems(
    source: Path, roles: dict[str, str], skills_target: Path
) -> list[str]:
    """Every reason this install must write nothing (all-or-nothing, DG-459)."""
    problems: list[str] = []
    adapters = _adapter_names(source)
    for name in adapters:
        if name not in roles:
            problems.append(f"agent {name!r} has no entry in _sources.json")
    for name in roles:
        if name not in adapters:
            problems.append(
                f"role {name!r} is in _sources.json but has no adapter file"
            )
    for name in adapters:
        skill = roles.get(name)
        if skill is None:
            continue
        skill_md = skills_target / skill / "SKILL.md"
        if not skill_md.is_file():
            problems.append(
                f"agent {name!r} needs the {skill!r} skill, not installed at {skill_md}"
            )
    return problems


def _plan_agent(name: str, src_root: Path, target_root: Path) -> SkillAction:
    dest = target_root / f"{name}.md"
    if dest.is_symlink():
        return SkillAction(name, "refused", reason=f"{dest} is a link")
    if not dest.exists():
        return SkillAction(name, "new", [f"{name}.md"])
    if _differs(src_root / f"{name}.md", dest):
        return SkillAction(name, "updated", [f"{name}.md"])
    return SkillAction(name, "unchanged")


def install_agents(
    target_root: Path,
    skills_target: Path,
    *,
    source: Optional[Path] = None,
    apply: bool = True,
) -> AgentsResult:
    """Plan or perform the install of the packaged agent adapters into *target_root*.

    All-or-nothing: if the manifest is missing or malformed, an adapter and the manifest disagree, or
    a role's skill is not installed under *skills_target*, **nothing is written** and the refusal
    lists every problem (the shell script installed the roles it could and exited 1: DG-459).
    """
    target_root = Path(target_root)
    if target_root.is_symlink():
        raise InstallRefusedError(
            f"the target {target_root} is a link.",
            remediation="Point --agents-target at the real folder; nothing was changed.",
        )
    src_root = Path(source) if source is not None else packaged_agents_dir()
    roles = _manifest_roles(src_root)
    problems = _agents_problems(src_root, roles, Path(skills_target))
    if problems:
        raise InstallRefusedError(
            "refusing to install any agent: " + "; ".join(problems) + ".",
            remediation="Install the skills first (drunken-install skills), then run this again.",
        )

    result = AgentsResult(src_root, target_root, applied=apply)
    result.agents = [
        _plan_agent(n, src_root, target_root) for n in _adapter_names(src_root)
    ]
    if apply:
        target_root.mkdir(parents=True, exist_ok=True)
        for action in result.agents:
            if action.status in ("new", "updated"):
                _write_atomic(
                    src_root / f"{action.name}.md",
                    target_root / f"{action.name}.md",
                    target_root,
                )
    result.index_updated = _sync_index(src_root, target_root, apply)
    # A name the packaged drunken-extras plugin ships as an agent is not "not shipped" (DG-514) —
    # `drunken-install extras` put it here on purpose, same reasoning as `_find_orphans` above.
    ours = set(_adapter_names(src_root)) | _extras_agent_names()
    if target_root.is_dir():
        result.orphans = sorted(
            p.stem
            for p in target_root.glob("*.md")
            if p.name != "INDEX.md" and p.stem not in ours
        )
    return result


@dataclass
class StatusReport:
    skills_changes: list[str] = field(default_factory=list)
    agents_changes: list[str] = field(default_factory=list)
    retired_installed: list[str] = field(default_factory=list)
    changelog_heading: str = ""
    changelog_body: str = ""
    # DG-512: extras is optional, so it is never folded into up_to_date — a missing extra is
    # expected unless the operator has asked for it.
    extras_changes: list[str] = field(default_factory=list)
    #: How many extras exist and how many are not fully missing (installed, partial or differing).
    #: Reviewer round 2: printing all 31 "missing: <name>" lines on a machine with none of them
    #: installed is noise, not status — a count covers that case, and the per-name lines are kept
    #: for when there is actually something to look at (installed, partial, or differing).
    extras_total: int = 0
    extras_installed: int = 0

    @property
    def up_to_date(self) -> bool:
        return not (self.skills_changes or self.agents_changes)


def changelog_text() -> str:
    """The changelog: the installed data file, else the source tree's."""
    for candidate in (
        Path(sysconfig.get_path("data")) / "share" / "drunken-guild" / "CHANGELOG.md",
        _SOURCE_TREE / "CHANGELOG.md",
    ):
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8-sig")
    return ""


def newest_changelog_section(text: str) -> tuple[str, str]:
    """(heading, body) of the first ``## `` section of *text*; a ``## `` inside a code fence is text.

    Empty strings when there is no section.
    """
    heading = ""
    body: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            if heading:
                break
            heading = line[3:].strip()
            continue
        if heading:
            body.append(line)
    return heading, "\n".join(body).strip()


def status(
    skills_target: Path,
    agents_target: Path,
    *,
    skills_source: Optional[Path] = None,
    agents_source: Optional[Path] = None,
) -> StatusReport:
    """What an update would change, by content. Read-only: writes and creates nothing."""
    skills_src = (
        Path(skills_source) if skills_source is not None else packaged_skills_dir()
    )
    agents_src = (
        Path(agents_source) if agents_source is not None else packaged_agents_dir()
    )
    report = StatusReport()
    folders = _skill_folders(skills_src)
    for name, folder in folders.items():
        action = _plan_skill(name, folder, Path(skills_target))
        if action.status in ("new", "updated"):
            report.skills_changes.append(f"{action.status}: {name}")
        elif action.status == "refused":
            report.skills_changes.append(f"refused: {name} ({action.reason})")
    if _sync_index(skills_src, Path(skills_target), apply=False):
        report.skills_changes.append("changed: INDEX.md")
    for name in _adapter_names(agents_src):
        action = _plan_agent(name, agents_src, Path(agents_target))
        if action.status != "unchanged":
            report.agents_changes.append(f"{action.status}: {name}")
    retired = retired_names()
    # A name shipped today under plugins/drunken-extras/skills/ is not "retired, still installed"
    # (DG-514) — `drunken-install extras` put it there on purpose, same exclusion `_find_orphans`
    # applies for `install_skills`'s own prune plan.
    extras_skills = _extras_skill_names()
    report.retired_installed = [
        n
        for n in _installed_names(Path(skills_target))
        if n in retired and n not in folders and n not in extras_skills
    ]
    report.changelog_heading, report.changelog_body = newest_changelog_section(
        changelog_text()
    )
    from . import install_extras

    try:
        report.extras_total, report.extras_installed, report.extras_changes = (
            install_extras.extras_overview(skills_target, agents_target)
        )
    except InstallRefusedError:
        pass
    return report


def default_target() -> Path:
    home = os.environ.get("USERPROFILE") if os.name == "nt" else os.environ.get("HOME")
    if not home or not Path(home).is_absolute():
        try:
            home = str(Path.home())
        except RuntimeError as exc:
            raise InstallRefusedError(
                "the home directory cannot be resolved.",
                remediation="Pass --target <folder>; nothing was changed.",
            ) from exc
    return Path(home) / ".claude" / "skills"


def _print_report(result: InstallResult, *, prune: bool, prune_apply: bool) -> None:
    print(f"source : {result.source}")
    print(f"target : {result.target}")
    labels = {
        "new": "[+] installed",
        "updated": "[*] updated",
        "unchanged": "[=] up to date",
    }
    for action in result.skills:
        if action.status == "refused":
            print(f"[!] refused    : {action.name} — {action.reason}")
        else:
            verb = (
                labels[action.status]
                if result.applied
                else labels[action.status]
                .replace("installed", "would install")
                .replace("updated", "would update")
            )
            print(f"{verb:<16}: {action.name}")
    if result.index_updated:
        print(
            "INDEX.md       : " + ("written" if result.applied else "would be written")
        )
    _print_orphans(result, prune=prune, prune_apply=prune_apply)
    if not result.applied:
        print("dry run        : nothing was written.")


def _print_orphans(result: InstallResult, *, prune: bool, prune_apply: bool) -> None:
    if not result.orphans:
        return
    retired = [o for o in result.orphans if o.kind == "retired"]
    other = [o for o in result.orphans if o.kind != "retired"]
    if prune:
        head = (
            "removed"
            if (prune_apply and result.applied)
            else "would remove (add --prune-apply)"
        )
        print(f"retired, {head}:")
        for orphan in retired:
            print(f"  {result.target / orphan.name} {orphan.note}".rstrip())
        if not retired:
            print("  (none)")
    else:
        print(
            "installed here but not shipped (left in place; --prune lists retired ones):"
        )
        for orphan in result.orphans:
            print(f"  {orphan.name} [{orphan.kind}]")
        return
    if other:
        print("unrecognised, never pruned automatically:")
        for orphan in other:
            print(f"  {orphan.name}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drunken-install",
        description=(
            "Install or update the guild's skills and agents from this package into ~/.claude. "
            "No clone, no model call."
        ),
    )
    sub = parser.add_subparsers(dest="what", required=True)
    for name, help_text in (
        ("skills", "install or update the skills"),
        ("agents", "install or update the agents (needs their skills installed first)"),
        ("all", "skills, then agents — the usual update"),
    ):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--target", help="Skills folder. Default: ~/.claude/skills.")
        cmd.add_argument(
            "--agents-target", help="Agents folder. Default: ~/.claude/agents."
        )
        cmd.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would change; write nothing.",
        )
        if name != "agents":
            cmd.add_argument(
                "--prune",
                action="store_true",
                help="List retired skills still installed.",
            )
            cmd.add_argument(
                "--prune-apply",
                action="store_true",
                help="With --prune: remove them. Only names on retired_skills.txt are ever removed.",
            )
    stat = sub.add_parser(
        "status", help="say what an update would change, without applying it"
    )
    stat.add_argument("--target", help="Skills folder. Default: ~/.claude/skills.")
    stat.add_argument(
        "--agents-target", help="Agents folder. Default: ~/.claude/agents."
    )

    ctx = sub.add_parser(
        "context",
        help="print the SessionStart routing context as one JSON object (for a hook's stdout)",
    )
    ctx.add_argument("--target", help="Skills folder. Default: ~/.claude/skills.")
    ctx.add_argument(
        "--agents-target", help="Agents folder. Default: ~/.claude/agents."
    )

    hook = sub.add_parser(
        "hook",
        help=(
            "manage the SessionStart hook ('drunken-install context'), the "
            "UserPromptSubmit hook ('drunken-install route') and the PreToolUse "
            "deny floor ('drunken-hook'), merged together"
        ),
    )
    hook.add_argument(
        "--settings", help="Claude settings file. Default: ~/.claude/settings.json."
    )
    hook.add_argument(
        "--apply", action="store_true", help="Write the change. Default: plan only."
    )
    hook.add_argument(
        "--remove",
        action="store_true",
        help="Remove the guild's hook entries instead of adding them.",
    )

    # DG-515: a UserPromptSubmit hook, read a prompt from stdin, print which installed
    # skill/agent to call for it (Thai and English) — or nothing, on no match.
    route = sub.add_parser(
        "route",
        help=(
            "read a UserPromptSubmit JSON from stdin, print a routing nudge naming "
            "installed skills/agents (for a hook's stdout; prints nothing on no match)"
        ),
    )
    route.add_argument("--target", help="Skills folder. Default: ~/.claude/skills.")
    route.add_argument(
        "--agents-target", help="Agents folder. Default: ~/.claude/agents."
    )

    # DG-518: list session-leftover processes with a dead parent; --apply terminates exactly
    # those, re-verified immediately before each one. A Boss command -- never run by an agent.
    reap = sub.add_parser(
        "reap",
        help=(
            "list session-leftover processes with a dead parent (plan by default); "
            "--apply terminates exactly those, re-verified first -- a Boss command, "
            "never run by an agent"
        ),
    )
    reap.add_argument(
        "--apply",
        action="store_true",
        help="Terminate the listed processes. Default: plan only, nothing touched.",
    )
    reap.add_argument(
        "--include-held",
        action="store_true",
        help=(
            "With --apply, also terminate lock holders whose parent is alive "
            "(stops a running MCP server until it restarts). Default: leave "
            "those alone."
        ),
    )

    # DG-512: the drunken-extras plugin's optional skills and agents — plan by default, never prunes.
    extras = sub.add_parser(
        "extras",
        help="plan or install the optional drunken-extras skills and agents (plan by default)",
    )
    extras.add_argument("--target", help="Skills folder. Default: ~/.claude/skills.")
    extras.add_argument(
        "--agents-target", help="Agents folder. Default: ~/.claude/agents."
    )
    extras.add_argument(
        "--apply", action="store_true", help="Write the files; the default only plans."
    )
    extras.add_argument(
        "--only", help="Comma-separated names to install; unknown names are refused."
    )
    return parser


def default_agents_target() -> Path:
    return default_target().parent / "agents"


def _targets(args: argparse.Namespace) -> tuple[Path, Path]:
    skills = Path(args.target).expanduser() if args.target else default_target()
    agents = (
        Path(args.agents_target).expanduser()
        if args.agents_target
        else (skills.parent / "agents" if args.target else default_agents_target())
    )
    return skills, agents


def _print_agents(result: AgentsResult) -> None:
    print(f"agents : {result.target}")
    labels = {
        "new": "[+] installed",
        "updated": "[*] updated",
        "unchanged": "[=] up to date",
    }
    for action in result.agents:
        if action.status == "refused":
            print(f"[!] refused    : {action.name} — {action.reason}")
        else:
            print(f"{labels[action.status]:<16}: {action.name}")
    if result.index_updated:
        print(
            "INDEX.md       : " + ("written" if result.applied else "would be written")
        )
    for name in result.orphans:
        print(f"installed here but not shipped (left in place): {name}")
    if not result.applied:
        print("dry run        : nothing was written.")


def _print_status(report: StatusReport) -> None:
    if report.up_to_date:
        print("up to date: the installed skills and agents match this package.")
    else:
        print("an update would change:")
        for line in (*report.skills_changes, *report.agents_changes):
            print(f"  {line}")
        print("apply it with: drunken-install all")
    for name in report.retired_installed:
        print(
            f"retired, still installed: {name} (drunken-install skills --prune lists them)"
        )
    if report.extras_total:
        if report.extras_installed == 0:
            print(
                f"\nextras: {report.extras_total} available, 0 installed "
                "(drunken-install extras --apply)"
            )
        else:
            print("\nextras (optional, drunken-install extras --apply):")
            for line in report.extras_changes:
                print(f"  {line}")
    if report.changelog_heading:
        print(f"\nchangelog — {report.changelog_heading}")
        print(report.changelog_body)
    else:
        print("\nchangelog: not found in this install.")


#: DG-session-routing: a session calls no skill and no agent when nothing at
#: session start tells it to — a project's own ``AGENTS.md`` may be absent (a
#: fresh ``git worktree``), and there is no ``SessionStart`` hook anywhere.
#: ``drunken-install context`` is the fix that depends on neither: it is the
#: command a host's ``SessionStart`` hook runs, and it prints the routing
#: rule plus what this machine actually has installed, so an agent is told
#: once, every session, rather than relying on a file that may not exist or a
#: model that may not remember.
#:
#: It suggests and never orders: the project's AGENTS.md decides what is authorized, and an order
#: here turned a question into a build.
ROUTING_RULE: Final = (
    "Guild routing, a suggestion only: AGENTS.md and the Boss decide what is "
    "authorized. A question, review or plan is answered, not built. When the "
    "work fits, these help: a new project or a requirement that changed -> "
    "/prd, then /clarify, /ddd, /breakdown, in that order. An approved task "
    "ready to build -> /build, in the worker role. A change to review -> the "
    "reviewer role. Planning or breaking work into tickets -> the manager "
    "role. A Jira ticket, if the project uses Jira -> /jira-tickets. Git: "
    "branch, commit, PR, merge strategy -> /git-workflow. End of day or "
    "closing a session -> /audit. Open one with the Skill or Agent tool; skip "
    "them when the work is small or none fits. When the project already has "
    "an example of what is asked, follow it."
)

#: Hard cap on the text handed to a host every single session (REQ/DG-513
#: item 5): the first real measurement on a real machine came to 3,624
#: characters (~900 tokens) with per-item descriptions, and a second plugin's
#: worth of extras would roughly double that. The routing rule itself is
#: never cut; only the installed-names list is, with a marker saying so.
CONTEXT_CHAR_LIMIT: Final = 2500

_SENTENCE_END = re.compile(r"(?<=[.!?])\s")


def _frontmatter(text: str) -> dict[str, str]:
    """``{key: value}`` from a ``SKILL.md``/agent ``.md``'s YAML frontmatter.

    Deliberately not a YAML parser — PyYAML is not a declared runtime
    dependency of this package — just enough to read a flat ``key: value`` or
    a folded (``>``) block scalar, which is every form this repository's own
    files use.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    values: dict[str, str] = {}
    key: Optional[str] = None
    buf: list[str] = []

    def flush() -> None:
        if key is not None:
            values[key] = " ".join(part for part in buf if part).strip()

    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line[:1] not in ("", " ", "\t") and ":" in line:
            flush()
            name, _, rest = line.partition(":")
            key = name.strip()
            rest = rest.strip()
            buf = [rest] if rest not in ("", ">", "|", ">-", "|-") else []
        elif key is not None:
            buf.append(line.strip())
    flush()
    return values


def _truncate_sentence(description: str, limit: int = 160) -> str:
    """The first sentence of *description*, hard-capped at *limit* characters.

    The marker is the ASCII ``...``, not U+2026 — the single-character
    ellipsis is dropped by :func:`_scrub`'s ASCII encode, which made a
    truncated description read as merely cut off with no sign it had been
    (DG-513 item 4: the review that found it, by inspection, not a test).
    """
    description = description.strip()
    if not description:
        return ""
    match = _SENTENCE_END.search(description)
    first = description[: match.start() + 1] if match else description
    if len(first) > limit:
        first = first[: limit - 3].rstrip() + "..."
    return first


def _scrub(text: str) -> str:
    """Force ASCII.

    Round 2 of DG-513's review: this used to also strip anything that
    looked like a per-machine home path, but `render_context` has not
    passed a description through here since item 5 switched to
    names-only — nothing it is ever called on can contain one, so that
    half of the function (and its two tests) was asserting against dead
    code. Names alone could in principle be unusual, which is the only
    reason this still exists at all.
    """
    return text.encode("ascii", "ignore").decode("ascii")


def _skill_entries(skills_target: Path) -> list[tuple[str, str]]:
    """{name: first sentence of its description} for every skill actually installed."""
    out: list[tuple[str, str]] = []
    if not skills_target.is_dir():
        return out
    for entry in sorted(skills_target.iterdir()):
        skill_md = entry / "SKILL.md"
        if not entry.is_dir() or not skill_md.is_file():
            continue
        try:
            text = skill_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        description = _frontmatter(text).get("description", "")
        if description:
            out.append((entry.name, _truncate_sentence(description)))
    return out


def _agent_entries(agents_target: Path) -> list[tuple[str, str]]:
    """{name: first sentence of its description} for every agent actually installed."""
    out: list[tuple[str, str]] = []
    if not agents_target.is_dir():
        return out
    for md in sorted(agents_target.glob("*.md")):
        if md.name == "INDEX.md" or not md.is_file():
            continue
        try:
            text = md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        description = _frontmatter(text).get("description", "")
        if description:
            out.append((md.stem, _truncate_sentence(description)))
    return out


def _routing_names(skills_target: Path, agents_target: Path) -> list[str]:
    """Every installed skill and agent name, deduplicated, sorted.

    Names only, deliberately (DG-513 item 5): a role such as ``worker``
    installs as both a skill folder (``roles/worker``) and an agent adapter,
    and the fixed routing rule above already names every flow skill and role
    with its own short clause — repeating each one's full description here
    is what made the real measurement 3,624 characters for a single
    machine's worth of skills, before a second plugin's extras even enter.
    """
    try:
        skills = [name for name, _ in _skill_entries(Path(skills_target))]
    except OSError:
        skills = []
    try:
        agents = [name for name, _ in _agent_entries(Path(agents_target))]
    except OSError:
        agents = []
    seen: list[str] = []
    for name in (*skills, *agents):
        if name not in seen:
            seen.append(name)
    return sorted(seen)


def render_context(skills_target: Path, agents_target: Path) -> str:
    """The routing rule, which is never cut, plus a capped list of what is installed.

    Never raises. The names list is truncated before :data:`CONTEXT_CHAR_LIMIT`
    is reached, with a marker saying how many more there are — the routing
    rule itself is built first and is always short enough on its own that
    truncating it is never in question.
    """
    try:
        names = _routing_names(Path(skills_target), Path(agents_target))
    except OSError:
        names = []
    text = ROUTING_RULE
    if names:
        prefix = " Installed: "
        # Reserved unconditionally, not only once a marker turns out to be
        # needed: computing "would this list plus a marker still fit?" after
        # already committing to a longer list is how a cap gets missed by a
        # few characters on the one run that is exactly on the edge.
        marker_reserve = len(" (+9999 more, see drunken-install status)")
        budget = (
            CONTEXT_CHAR_LIMIT - len(text) - len(prefix) - len(".") - marker_reserve
        )
        kept: list[str] = []
        used = 0
        for name in names:
            piece = name if not kept else f", {name}"
            if used + len(piece) > budget:
                break
            kept.append(name)
            used += len(piece)
        remaining = len(names) - len(kept)
        marker = (
            f" (+{remaining} more, see drunken-install status)" if remaining else ""
        )
        text = text + prefix + ", ".join(kept) + marker + "."
    return _scrub(text)


def context_json(skills_target: Path, agents_target: Path) -> str:
    """One JSON object on a line, for a ``SessionStart`` hook's stdout.

    Must never raise and must never be slow: on any error this prints the
    minimal routing rule rather than propagate, because a hook that fails
    noisily at every session start is worse than one that says less.
    """
    try:
        text = render_context(skills_target, agents_target)
    except Exception:  # noqa: BLE001 - a hook's stdout must never be a traceback
        text = ROUTING_RULE
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": text,
        }
    }
    try:
        return json.dumps(payload, ensure_ascii=True)
    except (TypeError, ValueError):
        return json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": ROUTING_RULE,
                }
            },
            ensure_ascii=True,
        )


#: DG-515: a ``SessionStart`` hook speaks once, at the top of a session. A later prompt on an
#: existing project — "add a test", "fix this bug", a Thai "make the login page" — gets no routing
#: nudge at all: the FINDING measured 0 Skill calls in 24 runs under the guild block, the
#: ``SessionStart`` hook, installed extras and a wider routing table alone. ``drunken-install
#: route`` is the ``UserPromptSubmit`` hook that reads a prompt and says which skill or agent to
#: call before the model starts the work itself.
#:
#: Hard cap, matching ACCEPTANCE: a short nudge, not a second routing rule's worth of text.
ROUTE_PROMPT_CHAR_LIMIT: Final = 600

#: DG-521 SCOPE item 2: a role name (installed as both a skill and an agent) is called through
#: the Agent tool with its subagent_type; everything else is called through the Skill tool --
#: see :func:`_render_route_text`, which fills in the clause(s) between these two.
_ROUTE_PREFIX: Final = (
    "Guild routing suggestion for this prompt: if it asks for this work, use "
)
#: DG-566: the hook only suggests. It used to end ". Do this first, then follow what it says.",
#: an order that turned a question into a build -- measured right in 16 of 28 prompts.
_ROUTE_SUFFIX: Final = (
    ". Skip it when the prompt does not ask for this work; AGENTS.md and the Boss "
    "decide what is authorized."
)


def _route_table_path() -> Path:
    """Where the keyword table lives: the installed package's own copy, else the source tree's.

    One data file, Thai and English, per SCOPE — never duplicated into the router logic itself,
    so adding a keyword or a language never touches this module.
    """
    packaged = importlib_resources.files("core").joinpath("data/route_keywords.json")
    if Path(str(packaged)).is_file():
        return Path(str(packaged))
    return _SOURCE_TREE / "src" / "core" / "data" / "route_keywords.json"


def _load_route_table() -> list[dict[str, Any]]:
    """The keyword table as ``[{"category", "keywords", "names"}, ...]``.

    Never raises: a missing or malformed table is read as "no rows", the same "say less, not
    wrong" reasoning :func:`context_json` already applies to the SessionStart hook.
    """
    try:
        text = _route_table_path().read_text(encoding="utf-8-sig")
        data = json.loads(text)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def _load_no_action() -> Optional[dict[str, Any]]:
    """``data/route_no_action.json`` (DG-566), or ``None`` when it cannot be read.

    Never raises. ``None`` makes :func:`_reads_as_no_action` answer yes for every prompt, so a
    broken install says less (no build/worker suggestion), never something wrong.
    """
    packaged = importlib_resources.files("core").joinpath("data/route_no_action.json")
    path = Path(str(packaged))
    if not path.is_file():
        path = _SOURCE_TREE / "src" / "core" / "data" / "route_no_action.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _strings(data: dict[str, Any], key: str) -> list[str]:
    raw = data.get(key)
    if not isinstance(raw, list):
        return []
    return [_normalize_for_match(s) for s in raw if isinstance(s, str) and s]


#: Thai vowel signs and tone marks (U+0E31, U+0E34-U+0E3A, U+0E47-U+0E4E). A marker word
#: followed by one is the start of a longer word, not the marker itself: the question particle
#: "mai" (U+0E44 U+0E2B U+0E21) plus a tone mark spells "burnt", as in "the server crashed".
_THAI_COMBINING: Final = "\u0e31\u0e34-\u0e3a\u0e47-\u0e4e"


def _thai_marker_hit(prompt: str, data: dict[str, Any]) -> bool:
    """A Thai question/analysis word in *prompt*, matched as spelled (tone marks kept, unlike
    :func:`_normalize_for_match`), after removing the ``thai_not`` phrases."""
    text = prompt.lower()
    for phrase in data.get("thai_not") or []:
        if isinstance(phrase, str) and phrase:
            text = text.replace(phrase, " ")
    for word in data.get("thai") or []:
        if isinstance(word, str) and word:
            if re.search(re.escape(word) + f"(?![{_THAI_COMBINING}])", text):
                return True
    return False


def _reads_as_no_action(prompt: str, data: Optional[dict[str, Any]]) -> bool:
    """Does *prompt* read as a question, an explanation, an analysis, a review or a plan?

    Such a prompt does not authorize a change (AGENTS.md "Intent and authority"), so it must not
    be routed to the build/worker path. Any ``?``, a Thai question or analysis word anywhere, an
    English phrase anywhere, or an English question/review word opening any sentence.
    """
    if data is None:
        return True
    text = _normalize_for_match(prompt)
    if "?" in text or "？" in text:
        return True
    if _thai_marker_hit(prompt, data):
        return True
    if any(_keyword_hits(phrase, text) for phrase in _strings(data, "phrases")):
        return True
    leading = _strings(data, "leading")
    for sentence in re.split(r"[.!;:\n]+", text):
        words = sentence.strip()
        if words.startswith("please "):
            words = words[len("please ") :].lstrip()
        for lead in leading:
            if words == lead or re.match(re.escape(lead) + r"(?![a-z0-9'])", words):
                return True
    return False


def _no_action_drops(data: Optional[dict[str, Any]]) -> set[str]:
    """The names a no-action prompt never gets -- the file's ``drop`` list, or build and worker
    when the file is unreadable."""
    if data is None:
        return {"build", "worker"}
    raw = data.get("drop")
    if not isinstance(raw, list):
        return {"build", "worker"}
    return {s for s in raw if isinstance(s, str)} | {"build", "worker"}


#: A Latin keyword this short is a real word on its own ("ui", "ux", "api", "pr") and a
#: substring of something unrelated often enough to misfire as a bare `in` check — "build"
#: contains "ui", "required" contains "ui", "rapid" contains "api", "print"/"approve" contain
#: "pr" (DG-515 follow-up, found by the lead running the built exe against real prompts). Above
#: this length a Latin keyword is treated as a phrase and a plain substring check is kept.
_WORD_BOUNDARY_MAX_LEN: Final = 3

#: Thai combining tone marks (U+0E48 to U+0E4B) — stripped from both the keyword table
#: and the prompt before comparing, so a word typed with a tone mark and the same word stored
#: without one compare equal (DG-515 follow-up item 3) instead of silently missing each other.
_THAI_TONE_MARKS: Final = str.maketrans("", "", "\u0e48\u0e49\u0e4a\u0e4b")

_WORD_BOUNDARY_CHARS = "a-z0-9"


def _normalize_for_match(text: str) -> str:
    """Lowercase (so ASCII matching is case-insensitive) with Thai tone marks stripped (so a
    tone-mark spelling variant compares equal) — applied to the prompt once, and to each
    keyword before comparing against it."""
    return text.lower().translate(_THAI_TONE_MARKS)


def _keyword_hits(keyword: str, normalized_prompt: str) -> bool:
    """Does *keyword* appear in *normalized_prompt* (already run through
    :func:`_normalize_for_match`)? A short, bare Latin keyword matches only on a word boundary;
    everything else — a longer Latin phrase, any Thai keyword — stays a plain substring check,
    since Thai has no word-boundary convention to anchor on."""
    normalized_keyword = _normalize_for_match(keyword)
    compact = normalized_keyword.replace(" ", "")
    if (
        compact.isascii()
        and compact.isalnum()
        and len(compact) <= _WORD_BOUNDARY_MAX_LEN
    ):
        pattern = (
            f"(?<![{_WORD_BOUNDARY_CHARS}])"
            + re.escape(normalized_keyword)
            + f"(?![{_WORD_BOUNDARY_CHARS}])"
        )
        return re.search(pattern, normalized_prompt) is not None
    return normalized_keyword in normalized_prompt


#: DG-521 SCOPE item 1: at most two categories and at most five names, so a prompt that happens
#: to brush past several SDLC-step keywords at once (a pasted log, a long chat paragraph) stops
#: nominating a double-digit list of skills -- the FINDING's own measurement was 10.
_MAX_CATEGORIES: Final = 2
_MAX_NAMES: Final = 5

#: DG-521 SCOPE item 1: only the first this many characters of the *cleaned* prompt (after
#: :func:`_strip_noise` has removed fenced code, quoted lines, pasted-content blocks and
#: log-looking lines) are ever considered for matching -- a pasted log or a long paste runs far
#: past this, and nothing beyond it can nominate anything. DG-521 review round 2 (HIGH): this
#: used to be applied to the *raw* prompt before stripping, so a pasted log followed by a real
#: request past character 400 never reached the real text at all -- strip first, then window.
_ROUTE_PROMPT_PREFIX_LEN: Final = 400

#: DG-515 review round 2: an unbounded ``sys.stdin.read()`` loads however much a hook's caller
#: cares to send before ``json.loads`` ever runs — a 50MB stream makes a plain ``.read()`` read
#: all of it. 64KiB comfortably covers a real ``UserPromptSubmit`` payload (Claude Code's own
#: prompts are nowhere near this) while bounding the worst case to a fixed, fast read. DG-521
#: review round 2: also the cap on how much of a *raw* prompt :func:`route_text` will ever run
#: :func:`_strip_noise` over, before windowing down to :data:`_ROUTE_PROMPT_PREFIX_LEN` -- the
#: reviewer measured stripping a full 64KiB at 0.8ms, comfortably fast enough to do on every call
#: rather than only on an already-truncated 400-character slice.
_ROUTE_STDIN_CAP: Final = 65536

_FENCE_LINE_RE = re.compile(r"^\s*(```|~~~)")
_QUOTE_LINE_RE = re.compile(r"^\s*>")
#: DG-600: the harness writes ``<pasted_content id="68d5">``; an opening tag with attributes
#: is still an opening tag, or the pasted text inside it is read as the request.
_PASTED_TAG_OPEN_RE = re.compile(r"^\s*<([a-zA-Z][\w-]*)(?:\s+[^<>]*)?>\s*$")
_PASTED_TAG_CLOSE_RE = re.compile(r"^\s*</([a-zA-Z][\w-]*)>\s*$")

#: DG-521 SCOPE item 1/3: a line that looks like one row of a ``drunken-doctor`` style report --
#: ``core.doctor.render`` prints ``"OK  ", "WARN", "FAIL", "SKIP"`` at the start of a check line
#: and ``"    -> remediation"`` underneath it; the keyword table's own "test", "security",
#: "agent" words show up constantly in such a report's check names and details, which is exactly
#: how a pasted log made the FINDING's hook nominate 10 skills in one run.
_LOG_STATUS_LINE_RE = re.compile(
    r"^\s*\[?(OK|WARN|WARNING|FAIL|FAILED|SKIP|SKIPPED|PASS|ERROR)\]?\b", re.IGNORECASE
)
_LOG_REMEDIATION_LINE_RE = re.compile(r"^\s*->\s")
#: The doctor report's own trailing summary line, e.g. "26 ok, 6 warning, 2 failed, 0 skipped".
_LOG_SUMMARY_LINE_RE = re.compile(
    r"\d+\s*ok,\s*\d+\s*warn(?:ing)?s?,\s*\d+\s*fail(?:ed)?s?,\s*\d+\s*skip(?:ped)?s?",
    re.IGNORECASE,
)
#: Three or more columns separated by two or more spaces -- a pasted report's tabular shape. A
#: real sentence, Thai or English, is not written with runs of multiple spaces between words.
_LOG_TABULAR_LINE_RE = re.compile(r"\S+\s{2,}\S+\s{2,}\S+")


def _is_log_looking_line(line: str) -> bool:
    return bool(
        _LOG_STATUS_LINE_RE.match(line)
        or _LOG_REMEDIATION_LINE_RE.match(line)
        or _LOG_SUMMARY_LINE_RE.search(line)
        or _LOG_TABULAR_LINE_RE.search(line)
    )


#: DG-600: the opening the harness writes when it resumes a session after compaction. The
#: summary that follows restates the whole earlier session, so every step keyword appears in
#: it; 24 of 437 recorded suggestions were made on one (docs/fences.md).
_COMPACTION_SUMMARY_OPENING = "This session is being continued from a previous conversation that ran out of context."


def _is_compaction_summary(prompt: str) -> bool:
    return prompt.lstrip().startswith(_COMPACTION_SUMMARY_OPENING)


def _strip_noise(text: str) -> str:
    """*text* with fenced code, quoted lines (``>``), ``<pasted_content>``-style blocks and
    log-looking lines removed (DG-521 SCOPE item 1) -- what is left is what the keyword table is
    actually matched against. An unterminated fence or tag (the 400-character prefix cut one
    open) stays suppressed through to the end, the conservative direction: better to miss a
    nudge than to route on a stray fragment of a paste.
    """
    kept: list[str] = []
    in_fence = False
    open_tag: Optional[str] = None
    for line in text.splitlines():
        if _FENCE_LINE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if open_tag is not None:
            close = _PASTED_TAG_CLOSE_RE.match(line)
            if close and close.group(1).lower() == open_tag.lower():
                open_tag = None
            continue
        open_match = _PASTED_TAG_OPEN_RE.match(line)
        if open_match and "content" in open_match.group(1).lower():
            open_tag = open_match.group(1)
            continue
        if _QUOTE_LINE_RE.match(line):
            continue
        if _is_log_looking_line(line):
            continue
        kept.append(line)
    return "\n".join(kept)


#: DG-521 review round 2 (LOW but cheap): a candidate Jira-looking key -- at least two letters,
#: a hyphen, then digits, as a word. Checked against the ORIGINAL-case text, not the lowercased
#: one :func:`_normalize_for_match` produces, because case is exactly the signal that tells
#: "ALPHA-12"/"DG-519" apart from a lowercase technical token that merely has the same shape.
_TICKET_KEY_CANDIDATE_RE = re.compile(r"\b([A-Za-z]{2,})-([0-9]+)\b")

#: Lowercase prefix/digit tokens that look exactly like a ticket key but are not one -- found by
#: the reviewer running "fix utf-8 encoding" and "sha-256 hash" through the unmodified regex.
#: Checked case-insensitively; an uppercase prefix (a real project key) never reaches this list
#: at all (see :func:`_contains_ticket_key`).
_TICKET_KEY_STOPLIST: Final = frozenset(
    {
        "utf-8",
        "utf-16",
        "x-86",
        "sha-1",
        "sha-256",
        "iso-8859",
        "win-32",
        "py-3",
    }
)


def _contains_ticket_key(original_text: str) -> bool:
    """Does *original_text* contain something that looks like a real ticket key?

    An uppercase prefix (``ALPHA-12``, ``DG-519`` -- the shape every registered project in this
    guild actually uses) is accepted outright. A lowercase or mixed-case prefix is accepted only
    if it is at least two letters, the digit part is at least one digit (both already guaranteed
    by :data:`_TICKET_KEY_CANDIDATE_RE`), and the whole token is not on the small stoplist of
    lowercase technical tokens that merely have the same shape (``utf-8``, ``sha-256``, ...).
    """
    for match in _TICKET_KEY_CANDIDATE_RE.finditer(original_text):
        prefix, digits = match.group(1), match.group(2)
        if prefix.isupper():
            return True
        token = f"{prefix}-{digits}".lower()
        if token not in _TICKET_KEY_STOPLIST:
            return True
    return False


def _group_matches(group: Any, normalized_prompt: str, original_prompt: str) -> bool:
    """Does *group* match? ``{"type": "ticket_key"}`` runs :func:`_contains_ticket_key` against
    *original_prompt* (case matters there); ``{"type": "regex", ...}`` runs each value as a
    regex search against *normalized_prompt*; anything else (including a missing or
    unrecognised ``type``) falls back to the same substring/word-boundary semantics as a plain
    keyword (:func:`_keyword_hits`) -- DG-521's ``combos`` need a group that can be a ticket-key
    check or a regex alongside one that is a plain keyword list.
    """
    if not isinstance(group, dict):
        return False
    group_type = group.get("type")
    if group_type == "ticket_key":
        return _contains_ticket_key(original_prompt)
    values = group.get("values")
    if not isinstance(values, list):
        return False
    if group_type == "regex":
        for pattern in values:
            if not isinstance(pattern, str):
                continue
            try:
                if re.search(pattern, normalized_prompt):
                    return True
            except re.error:
                continue
        return False
    return any(
        isinstance(v, str) and _keyword_hits(v, normalized_prompt) for v in values
    )


def _combo_satisfied(combo: Any, normalized_prompt: str, original_prompt: str) -> bool:
    """A combo matches only when *every* one of its groups matches -- DG-521 lead follow-up
    SCOPE item 1: a ticket-key-shaped token alone, or a bare "ticket" word alone, must never be
    enough on its own (that is exactly the "what is a ticket" / "I bought a ... ticket" negative
    cases); only the key or the word *together with* an action word nominates anything."""
    if not isinstance(combo, dict):
        return False
    groups = combo.get("all")
    if not isinstance(groups, list) or not groups:
        return False
    return all(
        _group_matches(group, normalized_prompt, original_prompt) for group in groups
    )


def _category_matches(
    prompt: str, table: list[dict[str, Any]]
) -> list[tuple[int, int, str, list[str]]]:
    """``(hit_count, priority, category, names)`` for every category with at least one keyword
    hit or satisfied ``combos`` entry in *prompt*, sorted by the highest hit count first, ties
    broken by the table's own ``priority`` field (lower wins) -- DG-521 SCOPE item 1. A row with
    no ``priority`` of its own falls back to its position in the table, so an older, hand-edited
    copy of the data file still sorts deterministically rather than raising or being skipped.
    """
    normalized_prompt = _normalize_for_match(prompt)
    out: list[tuple[int, int, str, list[str]]] = []
    for index, row in enumerate(table):
        keywords = row.get("keywords")
        row_names = row.get("names")
        if not isinstance(keywords, list) or not isinstance(row_names, list):
            continue
        hit_count = sum(
            1
            for k in keywords
            if isinstance(k, str) and _keyword_hits(k, normalized_prompt)
        )
        combos = row.get("combos")
        if isinstance(combos, list):
            hit_count += sum(
                1
                for combo in combos
                if _combo_satisfied(combo, normalized_prompt, prompt)
            )
        if hit_count == 0:
            continue
        category_raw = row.get("category")
        category = category_raw if isinstance(category_raw, str) else f"row{index}"
        priority_raw = row.get("priority")
        priority = priority_raw if isinstance(priority_raw, int) else index
        names = [n for n in row_names if isinstance(n, str)]
        out.append((hit_count, priority, category, names))
    out.sort(key=lambda m: (-m[0], m[1]))
    return out


def _matched_names(prompt: str, table: list[dict[str, Any]]) -> list[str]:
    """Every candidate skill/agent name from at most the two highest-scoring categories
    (:func:`_category_matches`), deduplicated in that order, capped at :data:`_MAX_NAMES` names
    in total -- before the installed-only filter is applied (DG-521 SCOPE item 1)."""
    names: list[str] = []
    for _hit_count, _priority, _category, row_names in _category_matches(prompt, table)[
        :_MAX_CATEGORIES
    ]:
        for name in row_names:
            if name not in names:
                names.append(name)
            if len(names) >= _MAX_NAMES:
                return names
    return names


def _is_installed_as_skill(name: str, skills_target: Path) -> bool:
    try:
        return (Path(skills_target) / name / "SKILL.md").is_file()
    except OSError:
        return False


def _is_installed_as_agent(name: str, agents_target: Path) -> bool:
    try:
        return (Path(agents_target) / f"{name}.md").is_file()
    except OSError:
        return False


def _is_installed(name: str, skills_target: Path, agents_target: Path) -> bool:
    """Is *name* an installed skill or agent — checked directly, not by enumerating every
    other installed name (DG-515 review round 2: ``route_text`` used to call
    :func:`_routing_names` — a full directory walk and frontmatter parse of *everything*
    installed — on every single prompt, 400 decoy skills alone measured over 1.6s per call).
    A plain file-existence check on just the handful of candidates the keyword table matched
    keeps the same "never names an uninstalled skill" guarantee for a fraction of the cost.
    """
    return _is_installed_as_skill(name, skills_target) or _is_installed_as_agent(
        name, agents_target
    )


def _render_route_text(
    names: list[str], skills_target: Path, agents_target: Path
) -> str:
    """The nudge sentence for exactly *names*, in order, naming a role (installed as an agent —
    DG-521 SCOPE item 2: ``worker``, ``reviewer``, ``manager`` exist as both a skill and an
    agent) through the Agent tool with its ``subagent_type``, and everything else through the
    Skill tool. Kind is looked up from what is actually installed, never guessed from the name.
    """
    agent_names = [n for n in names if _is_installed_as_agent(n, agents_target)]
    skill_names = [n for n in names if n not in agent_names]
    clauses = []
    if skill_names:
        clauses.append("the Skill tool for: " + ", ".join(skill_names))
    if agent_names:
        clauses.append(
            "the Agent tool with subagent_type for: " + ", ".join(agent_names)
        )
    return _ROUTE_PREFIX + "; ".join(clauses) + _ROUTE_SUFFIX


def route_text(prompt: str, skills_target: Path, agents_target: Path) -> str:
    """The short routing nudge for *prompt*, or ``""`` for no match.

    Only ever names a skill or agent actually installed under *skills_target*/*agents_target*
    (ACCEPTANCE: "names of uninstalled skills are never emitted") and is hard-capped at
    :data:`ROUTE_PROMPT_CHAR_LIMIT` characters by trimming names, never by cutting mid-sentence.

    Fenced code, quoted lines, pasted-content blocks and log-looking lines are stripped out of
    *up to* :data:`_ROUTE_STDIN_CAP` characters of the raw prompt **first**; only the first
    :data:`_ROUTE_PROMPT_PREFIX_LEN` characters of what is left after that are ever considered
    for matching (DG-521 review round 2, HIGH: stripping used to run on an already-truncated
    400-character slice of the *raw* prompt, so a pasted log followed by a real request past
    character 400 never reached the real text — a 2.8KB log plus a trailing request nominated
    nothing). This means a real request buried past 400 characters of *real* (non-noise) text is
    still not detected — only noise ahead of it is ever skipped for free; that is intended, not a
    bug the cap is meant to catch.
    """
    if not isinstance(prompt, str) or not prompt:
        return ""
    if _is_compaction_summary(prompt):
        return ""
    cleaned = _strip_noise(prompt[:_ROUTE_STDIN_CAP])[:_ROUTE_PROMPT_PREFIX_LEN]
    if not cleaned.strip():
        return ""
    candidates = _matched_names(cleaned, _load_route_table())
    no_action = _load_no_action()
    if candidates and _reads_as_no_action(cleaned, no_action):
        dropped = _no_action_drops(no_action)
        candidates = [n for n in candidates if n not in dropped]
    if not candidates:
        return ""
    skills_target = Path(skills_target)
    agents_target = Path(agents_target)
    names = [n for n in candidates if _is_installed(n, skills_target, agents_target)]
    if not names:
        return ""
    while names:
        text = _render_route_text(names, skills_target, agents_target)
        if len(text) <= ROUTE_PROMPT_CHAR_LIMIT:
            return text
        names.pop()
    return ""


def route_json(prompt: str, skills_target: Path, agents_target: Path) -> str:
    """One JSON object (the ``UserPromptSubmit`` hook shape), or ``""`` to print nothing.

    Never raises: a hook's stdout must never be a traceback, the same rule :func:`context_json`
    follows for ``SessionStart``.
    """
    try:
        text = route_text(prompt, skills_target, agents_target)
    except Exception:  # noqa: BLE001 - a hook's stdout must never be a traceback
        return ""
    if not text:
        return ""
    try:
        return json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": text,
                }
            },
            ensure_ascii=True,
        )
    except (TypeError, ValueError):
        return ""


def default_settings_path() -> Path:
    """``~/.claude/settings.json`` — the same home resolution as :func:`default_target`."""
    return default_target().parent / "settings.json"


def _print_hook_plan(
    plan: HookPlan,
    *,
    apply: bool,
    event: str,
    fallback: str,
    print_settings_line: bool = True,
) -> None:
    # Lazy, not module-level: `hook_registration` imports from this module at its own top
    # level, so importing it back at install.py's top level would cycle.
    from . import hook_registration

    if print_settings_line:
        print(f"settings : {plan.settings_path}")
    labels = {
        "add": "would add" if not apply else "added",
        "already-present": "already present",
        "remove": "would remove" if not apply else "removed",
        "not-present": "not present (nothing to remove)",
        "refused": f"refused — {plan.reason}",
    }
    command = plan.command or fallback
    print(f"{event} hook ({command}): {labels[plan.action]}")
    if plan.action == "add" and not plan.resolved:
        print(f"  WARNING: {hook_registration._unresolved_warning()}")
    elif plan.action == "add" and plan.reason and not apply:
        print(f"  {plan.reason}")
    if not apply and plan.action in ("add", "remove"):
        print("dry run  : nothing was written. Add --apply to write it.")


def _run_context(args: argparse.Namespace) -> int:
    try:
        skills_target, agents_target = _targets(args)
        print(context_json(skills_target, agents_target))
    except Exception:  # noqa: BLE001 - a hook's stdout must never be a traceback
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "SessionStart",
                        "additionalContext": ROUTING_RULE,
                    }
                },
                ensure_ascii=True,
            )
        )
    return 0


def _run_hook(args: argparse.Namespace) -> int:
    """``drunken-install hook``: the SessionStart hook (``context``), the UserPromptSubmit
    hook (``route``) and the PreToolUse deny floor (``drunken-hook``) are merged together by one
    ``--apply``/``--remove`` — one settings file, the same plan-first/backup/idempotent safety
    for all three (DG-515 SCOPE: "hook --apply also merges the UserPromptSubmit entry";
    DG-584 added the floor)."""
    from . import hook_registration

    settings_path = (
        Path(args.settings).expanduser() if args.settings else default_settings_path()
    )
    session_plan = hook_registration.apply_hook(
        settings_path, apply=args.apply, remove=args.remove
    )
    _print_hook_plan(
        session_plan,
        apply=args.apply,
        event="SessionStart",
        fallback=hook_registration.GUILD_HOOK_FALLBACK,
    )
    route_plan = hook_registration.apply_route_hook(
        settings_path, apply=args.apply, remove=args.remove
    )
    _print_hook_plan(
        route_plan,
        apply=args.apply,
        event="UserPromptSubmit",
        fallback=hook_registration.GUILD_ROUTE_FALLBACK,
        print_settings_line=False,
    )
    # DG-584: the deny floor, user-level, so it holds in every project.
    floor_plan = hook_registration.apply_floor_hook(
        settings_path, apply=args.apply, remove=args.remove
    )
    _print_hook_plan(
        floor_plan,
        apply=args.apply,
        event="PreToolUse",
        fallback=hook_registration.GUILD_FLOOR_FALLBACK,
        print_settings_line=False,
    )
    actions = (session_plan.action, route_plan.action, floor_plan.action)
    return 1 if "refused" in actions else 0


def _prompt_from_stdin() -> str:
    """The ``"prompt"`` field of a UserPromptSubmit JSON payload on stdin, or ``""`` for
    anything that is not exactly that — malformed JSON, no stdin, the wrong shape.

    Reads at most :data:`_ROUTE_STDIN_CAP` characters, never the whole stream, and parses only
    the *leading* JSON value in what was read (``json.JSONDecoder.raw_decode``, not
    ``json.loads``) — a valid, short prompt object followed by megabytes of anything else on
    the same stream still parses, rather than failing on "extra data" the moment the read is
    capped mid-stream.
    """
    try:
        raw = sys.stdin.read(_ROUTE_STDIN_CAP)
    except Exception:  # noqa: BLE001 - a hook's stdout must never be a traceback
        return ""
    if not raw.strip():
        return ""
    try:
        payload_in, _end = json.JSONDecoder().raw_decode(raw)
    except Exception:  # noqa: BLE001 - a hook's stdout must never be a traceback
        return ""
    if not isinstance(payload_in, dict):
        return ""
    candidate = payload_in.get("prompt", "")
    return candidate if isinstance(candidate, str) else ""


def _run_route(args: argparse.Namespace) -> int:
    skills_target, agents_target = _targets(args)
    out = route_json(_prompt_from_stdin(), skills_target, agents_target)
    if out:
        print(out)
    return 0


def _reap_plan(
    table: Sequence["orphans_types.ProcessInfo"], tool_roots: Sequence[str]
) -> tuple[
    list["orphans_types.OrphanProcess"],
    list["orphans_types.LockHolder"],
    list[tuple["orphans_types.ProcessInfo", str]],
]:
    """Split *table* into (orphans, live-held lock holders, protected) for
    ``reap``.

    A dead-parented lock holder is folded into the orphan list -- deduped by
    pid against the plain session-leftover orphans -- since it is reaped
    exactly the same way; only a live-parented one stays a separate case.

    *protected* (DG-518 review, CRITICAL self-protection finding, round 2)
    is this very ``reap`` process, every ancestor of it (its shell, its
    terminal, the Claude session that launched it), and **every descendant
    of any of those** (:func:`core.orphans.protected_pids`) — a real run
    found a protected session's own ``drunken-jira-mcp.exe`` and its python
    children listed as an ordinary, terminable lock holder, because the
    first round only ever walked *up* from the running process. Each entry
    here is paired with its label — :data:`core.orphans.PROTECTED_LABEL` for
    the chain itself, :data:`core.orphans.PROTECTED_DESCENDANT_LABEL` for
    everything under it — and excluded from both lists, at plan time, named
    separately so the plan still shows them. They are excluded *again*,
    independently, inside
    :func:`core.orphans.apply_reap`/:func:`core.orphans.apply_lock_holders`
    immediately before anything is terminated — this filtering is a first
    layer, never the only one.
    """
    from . import orphans  # noqa: PLC0415 - only this subcommand needs it

    ancestors = orphans.protected_ancestors(table)
    protected = orphans.protected_pids(table)
    session_orphans = [o for o in orphans.find_orphans(table) if o.pid not in protected]
    lock_holders = [
        h
        for h in orphans.find_lock_holders(table, tool_roots)
        if h.pid not in protected
    ]
    protected_entries = [
        (
            process,
            orphans.PROTECTED_LABEL
            if process.pid in ancestors
            else orphans.PROTECTED_DESCENDANT_LABEL,
        )
        for process in table
        if process.pid in protected
    ]

    orphan_pids = {o.pid for o in session_orphans}
    dead_lock_holders = [
        h for h in lock_holders if not h.parent_alive and h.pid not in orphan_pids
    ]
    held_live = [h for h in lock_holders if h.parent_alive]
    all_orphans = session_orphans + [
        orphans.OrphanProcess(h.pid, h.ppid, h.start_time, h.command)
        for h in dead_lock_holders
    ]
    return all_orphans, held_live, protected_entries


def _print_reap_plan(
    all_orphans: Sequence["orphans_types.OrphanProcess"],
    held_live: Sequence["orphans_types.LockHolder"],
    protected_entries: Sequence[tuple["orphans_types.ProcessInfo", str]],
) -> None:
    from . import orphans  # noqa: PLC0415 - only this subcommand needs it

    for candidate in all_orphans:
        print(
            f"pid {candidate.pid}  ppid {candidate.ppid}  "
            f"started {orphans.format_start_time(candidate.start_time)}  "
            f"orphan  {candidate.command}"
        )
    for holder in held_live:
        print(
            f"pid {holder.pid}  ppid {holder.ppid}  "
            f"started {orphans.format_start_time(holder.start_time)}  "
            f"{holder.label}  {holder.command}"
        )
    for process, label in protected_entries:
        print(
            f"pid {process.pid}  ppid {process.ppid}  "
            f"started {orphans.format_start_time(process.start_time)}  "
            f"{label}  {process.command}"
        )
    if held_live:
        print(
            f"\n{len(held_live)} lock holder(s) are still held by a live "
            "session. Stopping a held drunken-jira-mcp makes Jira tools "
            "unavailable in that session until it restarts -- terminated "
            "only with --include-held."
        )


def _apply_reap_plan(
    all_orphans: Sequence["orphans_types.OrphanProcess"],
    held_live: Sequence["orphans_types.LockHolder"],
    *,
    include_held: bool,
) -> None:
    from . import orphans  # noqa: PLC0415 - only this subcommand needs it

    outcome = orphans.apply_reap(
        all_orphans,
        apply=True,
        terminate_fn=orphans.terminate_process,
        list_processes_fn=orphans.list_processes,
    )
    for candidate in outcome.terminated:
        print(f"terminated pid {candidate.pid}")
    for candidate, reason in outcome.skipped:
        print(f"skipped pid {candidate.pid}: {reason}")

    if not held_live:
        return
    held_outcome = orphans.apply_lock_holders(
        held_live,
        apply=True,
        include_held=include_held,
        terminate_fn=orphans.terminate_process,
        list_processes_fn=orphans.list_processes,
    )
    for holder in held_outcome.terminated:
        print(
            f"terminated pid {holder.pid} (was held by session "
            f"{holder.ppid}); restart it if it was an MCP server"
        )
    for holder, reason in held_outcome.skipped:
        print(f"skipped pid {holder.pid}: {reason}")


def _run_reap(args: argparse.Namespace) -> int:
    """DG-518: list session-leftover processes with a dead parent, and guild
    tool **lock holders** (a process whose executable sits inside the
    installed guild tool, whatever its parent -- a running ``drunken-jira-mcp``
    the desktop app is still keeping alive counts, even with no window open).

    ``--apply`` re-verifies every orphan (same pid, same start time, parent
    still dead) immediately before terminating it, and terminates orphaned
    lock holders the same way. A lock holder whose parent is alive is left
    alone unless ``--include-held`` is also given -- terminating one stops a
    running MCP server until it restarts, which must be the Boss's explicit
    choice, never the default. Never run by an agent.
    """
    from . import doctor, orphans  # noqa: PLC0415 - only this subcommand needs them

    try:
        table = orphans.list_processes()
    except orphans.ProcessTableUnavailableError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if exc.remediation:
            print(f"  -> {exc.remediation}", file=sys.stderr)
        return 1

    all_orphans, held_live, protected_entries = _reap_plan(
        table, doctor.guild_tool_paths()
    )
    if not all_orphans and not held_live and not protected_entries:
        print("No leftover session processes found.")
        return 0

    _print_reap_plan(all_orphans, held_live, protected_entries)

    if not args.apply:
        print(
            f"\n{len(all_orphans)} orphan(s), {len(held_live)} held lock "
            "holder(s). Nothing was touched. Re-run with --apply to "
            "re-verify each and terminate the orphans; add --include-held "
            "to also terminate the held ones."
        )
        return 0

    _apply_reap_plan(all_orphans, held_live, include_held=args.include_held)
    return 0


def _warn_about_lock_holders() -> None:
    """DG-518 scope addition: one line, printed before an install/update
    proceeds, naming how many guild processes currently hold files inside the
    installed tool -- the reason ``uv tool install --force`` can fail outright
    -- and the exact command to clear them. Never acts; only ``drunken-install
    reap`` ever terminates anything, and only when told to.

    DG-518 review, MEDIUM finding: the *entire* body is wrapped in one broad
    ``except`` that skips quietly, not only the process-table read. This is a
    courtesy before an unrelated operation (installing skills/agents), and
    anything going wrong here -- an unreadable process table, a bug in the
    lock-holder lookup itself, anything at all -- must never fail, delay or
    otherwise affect that operation.
    """
    try:
        from . import doctor, orphans  # noqa: PLC0415 - only this call site needs them

        table = orphans.list_processes()
        holders = orphans.find_lock_holders(table, doctor.guild_tool_paths())
        if not holders:
            return
        print(
            f"note: {len(holders)} guild process(es) currently hold files "
            "inside the installed tool -- `uv tool install --force` can "
            "fail while they do. See `drunken-install reap --include-held "
            "--apply` if an update fails."
        )
    except Exception:  # noqa: BLE001 - a courtesy notice must never fail the update
        return


def _run_extras(
    args: argparse.Namespace, skills_target: Path, agents_target: Path
) -> int:
    from . import install_extras

    only = [n.strip() for n in args.only.split(",") if n.strip()] if args.only else None
    extras_result = install_extras.install_extras(
        skills_target, agents_target, apply=args.apply, only=only
    )
    install_extras.print_report(extras_result)
    if args.apply:
        _record_guild_manifest(skills_target, agents_target)
    return (
        1
        if any(
            a.status == "refused"
            for a in (*extras_result.skills, *extras_result.agents)
        )
        else 0
    )


def _run_update(
    args: argparse.Namespace, skills_target: Path, agents_target: Path
) -> int:
    """``skills`` / ``agents`` / ``all``: the usual update. DG-518: warns once,
    before writing anything, about pre-existing guild tool lock holders."""
    if not args.dry_run:
        _warn_about_lock_holders()
    refused = False
    if args.what in ("skills", "all"):
        result = install_skills(
            skills_target,
            apply=not args.dry_run,
            prune=args.prune,
            prune_apply=args.prune_apply,
        )
        _print_report(result, prune=args.prune, prune_apply=args.prune_apply)
        refused = any(a.status == "refused" for a in result.skills)
    if args.what in ("agents", "all"):
        if args.what == "all":
            print()
        agents = install_agents(agents_target, skills_target, apply=not args.dry_run)
        _print_agents(agents)
        refused = refused or any(a.status == "refused" for a in agents.agents)
    if not args.dry_run:
        _record_guild_manifest(skills_target, agents_target)
    return 1 if refused else 0


def _record_guild_manifest(skills_target: Path, agents_target: Path) -> None:
    """DG-578: checksum every installed guild file, for drunken-doctor to compare against."""
    from . import guild_files

    manifest = guild_files.record_manifest(skills_target, agents_target)
    print(f"manifest : {manifest}")


def _run(args: argparse.Namespace) -> int:
    if args.what == "context":
        return _run_context(args)
    if args.what == "hook":
        return _run_hook(args)
    if args.what == "route":
        return _run_route(args)
    if args.what == "reap":
        return _run_reap(args)
    skills_target, agents_target = _targets(args)
    if args.what == "status":
        _print_status(status(skills_target, agents_target))
        return 0
    if args.what == "extras":
        return _run_extras(args, skills_target, agents_target)
    return _run_update(args, skills_target, agents_target)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except DrunkenError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if exc.remediation:
            print(f"  -> {exc.remediation}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
