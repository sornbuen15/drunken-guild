"""Installed guild files: which paths they are, and whether they still match the install (DG-578).

The skills and agents the guild installs under ``~/.claude/`` carry its rules. Any agent in any
project runs as the same user and could rewrite them, so:

* :func:`is_guild_file` tells ``drunken-hook`` that a Write/Edit targets one, and the hook denies it;
* :func:`record_manifest` stores a SHA-256 of every installed guild file after an install;
* :func:`modified_files` lists every recorded file that changed or disappeared, for
  ``drunken-doctor``.

A guild file is a file inside an installed folder named like a skill the guild ships, an agent
adapter named like one it ships, either ``INDEX.md``, or the manifest itself. Anything else under
``~/.claude/`` -- a user's own skill, a project's ``.claude/skills`` -- stays editable.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Final, Optional

MANIFEST_NAME: Final = ".drunken-guild-manifest.json"
INDEX_NAME: Final = "INDEX.md"


def default_roots() -> tuple[Path, Path]:
    """The install's default skills and agents folders (``~/.claude/skills``, ``~/.claude/agents``)."""
    from . import install

    return install.default_target(), install.default_agents_target()


def guild_names() -> tuple[frozenset[str], frozenset[str]]:
    """(skill folder names, agent adapter names) the guild ships, extras included."""
    from . import install

    skills = set(install._skill_folders(install.packaged_skills_dir()))
    agents = set(install._adapter_names(install.packaged_agents_dir()))
    return (
        frozenset(skills | install._extras_skill_names()),
        frozenset(agents | install._extras_agent_names()),
    )


#: Windows device-path prefixes that name the same file as the plain path: ``\\?\C:\x``,
#: ``\\.\C:\x`` and ``\\?\UNC\server\share`` (= ``\\server\share``). Review of f341022: a
#: ``\\?\``-prefixed path walked past the containment check onto an installed guild file.
_DEVICE_PREFIXES: Final = ("\\\\?\\unc\\", "\\\\.\\unc\\", "\\\\?\\", "\\\\.\\")


def _strip_device_prefix(text: str) -> str:
    """*text* (already normcased) without a Windows device-path prefix."""
    lowered = text.lower()
    for prefix in _DEVICE_PREFIXES:
        if lowered.startswith(prefix):
            rest = text[len(prefix) :]
            return "\\\\" + rest if "unc" in prefix else rest
    return text


def _canonical(path: Path) -> str:
    """One comparable spelling: absolute, links followed, case-folded where the OS folds case,
    forward slashes as separators and no device-path prefix -- applied to both sides."""
    text = os.path.normcase(str(path))
    if os.name == "nt":
        text = _strip_device_prefix(text.replace("/", "\\"))
    resolved = os.path.normcase(str(Path(text).resolve(strict=False)))
    if os.name == "nt":
        resolved = _strip_device_prefix(resolved)
    return resolved


def _relative_parts(path: Path, root: Path) -> Optional[tuple[str, ...]]:
    """*path*'s parts below *root*, compared case-insensitively where the OS is, or ``None``."""
    child, parent = _canonical(path), _canonical(root)
    if not child.startswith(parent.rstrip(os.sep) + os.sep):
        return None
    return tuple(Path(child[len(parent) :].lstrip(os.sep)).parts)


def _may_be_guild_file(path: Path) -> bool:
    """False only when *path* certainly is not a guild file: not under a `.claude` folder and not
    a file with a second hard link. A path Windows cannot even resolve is not one either."""
    try:
        if ".claude" in {os.path.normcase(p) for p in path.resolve(strict=False).parts}:
            return True
        return os.stat(path).st_nlink > 1
    except (OSError, ValueError):
        return False


def is_guild_file(path_text: str, cwd: str = "") -> bool:
    """Is *path_text* (relative to *cwd* when not absolute) an installed guild file?"""
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        if not cwd:
            return False
        path = Path(cwd) / path
    # Cheap first: guild files live under a `.claude` folder, and the hook runs on every Edit --
    # importing the installer to find the roots costs ~120ms a call (measured). A hard link is the
    # one way to reach a guild file from a path outside `.claude` (review of 79c71e5), so a file
    # with more than one link always goes on to the identity check.
    if not _may_be_guild_file(path):
        return False
    skills_root, agents_root = default_roots()
    in_skills = _relative_parts(path, skills_root)
    in_agents = _relative_parts(path, agents_root)
    skill_names, agent_names = guild_names()
    if _is_guild_skill_part(in_skills, skill_names) or _is_guild_agent_part(
        in_agents, agent_names
    ):
        return True
    return _is_guild_by_identity(
        path, skills_root, agents_root, skill_names, agent_names
    )


def _checkout_of(path: Path) -> Optional[Path]:
    """The git checkout or linked worktree that holds *path*, if any."""
    return next((d for d in (path, *path.parents) if (d / ".git").exists()), None)


def _is_guild_checkout(root: Path) -> bool:
    try:
        text = (root / "pyproject.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return re.search(r'^name\s*=\s*"drunken-guild"', text, re.MULTILINE) is not None


def edits_another_guild_checkout(path_text: str, cwd: str, project_dir: str) -> bool:
    """Is *path_text* guild source, edited by a session of some other project?

    A session with no project, or one outside any repository, is not another
    project's: there is nothing to say whose it is.
    """
    if not project_dir:
        return False
    own = _checkout_of(Path(os.path.abspath(project_dir)))
    if own is None or _is_guild_checkout(own):
        return False
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        if not cwd:
            return False
        path = Path(cwd) / path
    target = _checkout_of(Path(os.path.realpath(path)))
    return target is not None and _is_guild_checkout(target)


_Identity = tuple[int, int]


def _identity(path: Path) -> Optional[_Identity]:
    """(volume, file id) of what *path* opens, or ``None`` when it cannot be stat'ed."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino)


def _guild_identities(
    skills_root: Path,
    agents_root: Path,
    skill_names: frozenset[str],
    agent_names: frozenset[str],
) -> tuple[set[_Identity], set[_Identity]]:
    """(identities of every guild file, identities of every guild skill folder and subfolder)."""
    files: set[_Identity] = set()
    folders: set[_Identity] = set()
    for name in skill_names:
        folder = skills_root / name
        if not folder.is_dir():
            continue
        for entry in [folder, *folder.rglob("*")]:
            ident = _identity(entry)
            if ident is not None:
                (folders if entry.is_dir() else files).add(ident)
    singles = [
        skills_root / MANIFEST_NAME,
        skills_root / INDEX_NAME,
        agents_root / INDEX_NAME,
    ]
    singles += [agents_root / f"{name}.md" for name in agent_names]
    files.update(i for i in map(_identity, singles) if i is not None)
    return files, folders


def _is_guild_by_identity(
    path: Path,
    skills_root: Path,
    agents_root: Path,
    skill_names: frozenset[str],
    agent_names: frozenset[str],
) -> bool:
    """The same question asked of the file system, not the spelling: does *path* open a guild
    file, or would writing it create one? Review of c13c341: a GLOBALROOT path, a volume-GUID
    path and the localhost administrative share all opened an installed guild file while spelling
    it in a way no string comparison recognised."""
    existing = path
    below: list[str] = []
    while _identity(existing) is None:
        if existing.parent == existing:
            return False
        below.insert(0, os.path.normcase(existing.name))
        existing = existing.parent
    files, folders = _guild_identities(
        skills_root, agents_root, skill_names, agent_names
    )
    ident = _identity(existing)
    if not below:
        return ident in files or ident in folders
    if ident in folders:
        return True
    if ident == _identity(skills_root):
        return _is_guild_skill_part(tuple(below), skill_names)
    if ident == _identity(agents_root):
        return _is_guild_agent_part(tuple(below), agent_names)
    return False


def _named(names: frozenset[str]) -> set[str]:
    return {os.path.normcase(n) for n in names}


def _is_guild_skill_part(
    parts: Optional[tuple[str, ...]], names: frozenset[str]
) -> bool:
    """*parts* (already normcased, below the skills root) name the manifest, INDEX.md, or a file
    inside a guild skill's folder."""
    if not parts:
        return False
    if len(parts) == 1:
        return parts[0] in _named(frozenset({MANIFEST_NAME, INDEX_NAME}))
    return parts[0] in _named(names)


def _is_guild_agent_part(
    parts: Optional[tuple[str, ...]], names: frozenset[str]
) -> bool:
    """*parts* (already normcased, below the agents root) name INDEX.md or a guild agent's file."""
    if not parts or len(parts) != 1:
        return False
    stem, suffix = os.path.splitext(parts[0])
    if parts[0] == os.path.normcase(INDEX_NAME):
        return True
    return suffix.lower() == ".md" and stem in _named(names)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _installed_guild_files(skills_root: Path, agents_root: Path) -> dict[str, Path]:
    """{manifest key: installed path} for every guild file present now."""
    skill_names, agent_names = guild_names()
    found: dict[str, Path] = {}
    for name in sorted(skill_names):
        folder = skills_root / name
        if folder.is_dir() and not folder.is_symlink():
            for file in sorted(folder.rglob("*")):
                if file.is_file() and not file.is_symlink():
                    found["skills/" + file.relative_to(skills_root).as_posix()] = file
    if (skills_root / INDEX_NAME).is_file():
        found["skills/" + INDEX_NAME] = skills_root / INDEX_NAME
    for name in sorted(agent_names):
        file = agents_root / f"{name}.md"
        if file.is_file() and not file.is_symlink():
            found[f"agents/{name}.md"] = file
    if (agents_root / INDEX_NAME).is_file():
        found["agents/" + INDEX_NAME] = agents_root / INDEX_NAME
    return found


def _package_version() -> str:
    # Imported here, not at module level: the hook imports this module on every Edit, and
    # importlib.metadata alone costs it tens of milliseconds.
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("drunken-guild")
    except PackageNotFoundError:
        return ""


def record_manifest(skills_root: Path, agents_root: Path) -> Path:
    """Write the checksum of every installed guild file to the manifest; return its path."""
    skills_root, agents_root = Path(skills_root), Path(agents_root)
    files = _installed_guild_files(skills_root, agents_root)
    data: dict[str, Any] = {
        "version": _package_version(),
        "skills_root": str(skills_root),
        "agents_root": str(agents_root),
        "files": {key: _digest(path) for key, path in files.items()},
    }
    manifest = skills_root / MANIFEST_NAME
    skills_root.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def load_manifest(skills_root: Path) -> Optional[dict[str, str]]:
    """The recorded {key: sha256}, or ``None`` when no readable manifest exists."""
    try:
        data = json.loads(
            (Path(skills_root) / MANIFEST_NAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return None
    return {str(k): str(v) for k, v in files.items()}


def _path_for(key: str, skills_root: Path, agents_root: Path) -> Path:
    kind, _, rel = key.partition("/")
    root = skills_root if kind == "skills" else agents_root
    return root.joinpath(*rel.split("/"))


def modified_files(skills_root: Path, agents_root: Path) -> Optional[list[str]]:
    """Every recorded guild file that changed or is gone, as a path; ``None`` without a manifest."""
    skills_root, agents_root = Path(skills_root), Path(agents_root)
    recorded = load_manifest(skills_root)
    if recorded is None:
        return None
    changed: list[str] = []
    for key, digest in sorted(recorded.items()):
        path = _path_for(key, skills_root, agents_root)
        if not path.is_file() or _digest(path) != digest:
            changed.append(str(path))
    return changed
