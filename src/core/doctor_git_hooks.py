"""`guard.git_hooks`: for the source tree and every registered project whose
`.pre-commit-config.yaml` runs DG-317's operator-inventory guard, confirm
the hooks that guard depends on are actually installed, plus the native
`pre-push` privacy scan DG-479 moved off pre-commit's own stage.

Split out of `doctor.py` so that file stays a size a person can read in one
sitting; this module owns everything only these checks use.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Final, Optional, Sequence

from .doctor_report import Report
from .errors import DrunkenError, ValidationError
from .exclude import GitTimedOutError, NotAGitRepositoryError, run_git
from .registry import ProjectRegistry

#: The substring proving a `.pre-commit-config.yaml` actually runs DG-317's
#: operator-inventory guard, rather than merely declaring hook types a
#: *different* set of hooks would use. Matched as a raw substring over the
#: whole file rather than parsed hook-by-hook: the hook's `entry` line and
#: its `id` spell the same guard two different ways, and a substring
#: catches either without this file growing a second, hook-shape YAML
#: parser it does not otherwise need.
_OPERATOR_INVENTORY_GUARD_MARKER: Final = "check_operator_inventory"

#: What `pre-commit install` wires when a config declares no
#: `default_install_hook_types` of its own — pre-commit's own documented
#: default, not this project's invention.
_DEFAULT_HOOK_TYPES_WHEN_UNDECLARED: Final = ("pre-commit",)


def runs_operator_inventory_guard(config_text: str) -> bool:
    """Whether *config_text* (a `.pre-commit-config.yaml`'s contents) runs
    DG-317's operator-inventory guard at all.

    A repository whose config does not run this guard is not this check's
    business — see :func:`_check_git_hooks_for_root`, which reads this as
    "nothing to verify here" rather than a defect.
    """
    return _OPERATOR_INVENTORY_GUARD_MARKER in config_text


class UnparseableHookTypesError(ValidationError):
    """`default_install_hook_types` is present but not in one of the two
    plain shapes this reader follows.

    Deliberately **not** read the same as the key being absent: a config
    that runs the operator-inventory guard and declares hook types in a
    shape this reader cannot follow must fail loud and name that it could
    not read the declaration, not quietly narrow scope to pre-commit's
    bare default and risk reporting a declared ``commit-msg`` or
    ``pre-push`` hook as never checked at all.
    """

    code = "unparseable_hook_types"


_UNREADABLE = (
    "default_install_hook_types is present but not in either plain shape "
    "this reader follows: a flow list closed on one line "
    "(`default_install_hook_types: [a, b]`), or a block list of `- a` "
    "lines, each a bare or simply quoted hook type name."
)

#: One line declaring the key: optional leading whitespace (an indented or
#: nested occurrence, never the real top-level declaration), an optional
#: matching quote around the key (a quoted key, also not accepted), then
#: the colon and whatever follows it on the same line.
_KEY_LINE: Final = re.compile(
    r"^(?P<indent>\s*)(?P<quote>['\"]?)default_install_hook_types(?P=quote)"
    r"(?P<space>\s*):(?P<tail>.*)$"
)

#: A ``key: "value`` that opens a quote and never closes it on this line —
#: the one shape that would make the *next* line the fold of a different
#: key's multi-line quoted scalar rather than a real mapping key (such a
#: scalar may continue with no indentation at all, reading exactly like a
#: clean declaration to a line-based scanner).
_OPEN_SCALAR: Final = re.compile(r"^[^:]*:\s*([\"'])(?:(?!\1).)*$")

#: A plain hook type name: pre-commit's own stage names are lowercase
#: words joined by hyphens, nothing else.
_HOOK_TYPE: Final = re.compile(r"^[a-z-]+$")

#: Drop a trailing ``# comment``. A hook type name is only ``[a-z-]+``, so
#: it never itself contains ``#``, and a ``#`` starts a YAML comment only
#: at the very start of a line or after whitespace.
_COMMENT: Final = re.compile(r"(?:^|\s)#.*$")


def _strip_comment(line: str) -> str:
    return _COMMENT.sub("", line, count=1)


def _hook_type(item: str) -> str:
    """One flow or block item, simply unquoted: a bare or quoted
    ``[a-z-]+`` name. Anything else — an escape, a nested collection, an
    empty or non-matching value — is not a shape this reader follows."""
    item = item.strip()
    if len(item) >= 2 and item[0] == item[-1] and item[0] in "'\"":
        item = item[1:-1]
    if not _HOOK_TYPE.match(item):
        raise UnparseableHookTypesError(_UNREADABLE)
    return item


def _find_hook_types_declaration(lines: list[str]) -> Optional[tuple[int, str]]:
    """The one line declaring the key at column 0, unquoted, unspaced --
    as ``(index, text after the colon)`` -- or ``None`` if the key is
    genuinely absent. Raises :class:`UnparseableHookTypesError` for any
    other mention: indented, quoted, spaced, duplicated, or the fold of a
    different key's still-open multi-line quoted scalar.
    """
    found: Optional[tuple[int, str]] = None
    for index, raw_line in enumerate(lines):
        line = _strip_comment(raw_line)
        match = _KEY_LINE.match(line)
        if match is None:
            continue
        previous = _strip_comment(lines[index - 1]) if index > 0 else ""
        if _OPEN_SCALAR.match(previous):
            raise UnparseableHookTypesError(_UNREADABLE)
        indent, quote, space, tail = match.group("indent", "quote", "space", "tail")
        if indent or quote or space or found is not None:
            raise UnparseableHookTypesError(_UNREADABLE)
        found = (index, tail.strip())
    return found


def declared_hook_types(config_text: str) -> list[str]:
    """`default_install_hook_types` as plainly written in a
    `.pre-commit-config.yaml`: a flow list closed on one line (`[a, b]`)
    or a block list of `- a` lines, each a bare or simply quoted name,
    with an optional trailing comment.

    The key genuinely absent is the only case that falls back to
    pre-commit's own default of `("pre-commit",)`. Anything else the
    key's text appears in but this reader does not understand — an
    anchor, an escape, a nested or multi-line flow list, a quoted or
    duplicated key, the key only indented under something else, or an
    empty list — raises :class:`UnparseableHookTypesError` rather than
    silently falling back: a declared hook type must never be read as
    undeclared.
    """
    lines = config_text.lstrip("\ufeff").splitlines()
    found = _find_hook_types_declaration(lines)
    if found is None:
        return list(_DEFAULT_HOOK_TYPES_WHEN_UNDECLARED)
    declaration_index, tail = found

    if tail.startswith("["):
        if not tail.endswith("]"):
            raise UnparseableHookTypesError(_UNREADABLE)
        body = tail[1:-1].strip()
        if not body:
            raise UnparseableHookTypesError(_UNREADABLE)
        return [_hook_type(item) for item in body.split(",")]
    if tail:
        raise UnparseableHookTypesError(_UNREADABLE)

    types: list[str] = []
    for line in lines[declaration_index + 1 :]:
        item = _strip_comment(line).strip()
        if not item:
            continue
        if not item.startswith("-"):
            break
        types.append(_hook_type(item[1:]))
    if not types:
        raise UnparseableHookTypesError(_UNREADABLE)
    return types


def hooks_dir(git_root: Path) -> Optional[Path]:
    """Where git itself says *git_root*'s hooks live, or ``None`` if git
    could not answer at all.

    Resolved with ``git rev-parse --git-path hooks`` rather than assumed as
    ``<git_root>/.git/hooks`` — the same reasoning as
    :func:`core.exclude.resolve_info_exclude_path`, and verified directly:
    this honours ``core.hooksPath`` when a repository sets one, and in a
    `git worktree` it resolves to the *main* checkout's shared
    ``.git/hooks`` even though the worktree's own ``.git`` is a file, not a
    directory — exactly the "a linked worktree is judged by the shared
    hooks" requirement, satisfied by git's own resolution rather than a
    second, hand-rolled worktree-detection path here.

    Routed through :func:`core.exclude.run_git` (DG-451) rather than a raw
    ``subprocess.run(["git", ...])`` — this module's own git calls
    already learned that lesson: a process with
    ``GIT_DIR``/``GIT_WORK_TREE`` leaked into its environment (a git hook,
    among others) can redirect an unstripped call onto a completely
    different repository, silently. ``None`` covers both ways
    :func:`run_git` can fail to answer at all —
    :class:`NotAGitRepositoryError` and :class:`GitTimedOutError`.
    """
    try:
        result = run_git(["rev-parse", "--git-path", "hooks"], git_root, timeout=30)
    except (NotAGitRepositoryError, GitTimedOutError):
        return None
    if result.returncode != 0:
        return None
    raw: str = str(result.stdout).strip()
    if not raw:
        return None
    return (git_root / raw).resolve()


def missing_hook_types(hooks_dir_path: Path, hook_types: Sequence[str]) -> list[str]:
    """Which of *hook_types* have no usable hook file in *hooks_dir_path*.

    "Usable" means present *and*, on a platform where the bit means
    anything, executable: ``git`` invokes a hook file directly rather than
    through an interpreter it chooses, so a `pre-commit install`-written
    hook that lost its execute bit — a careless ``chmod``, an archive that
    does not preserve permissions — is silently never run, which is the
    same failure as the file not existing at all. Skipped on Windows,
    where ``os.access(..., os.X_OK)`` reports every file executable
    regardless of any real permission bit, so checking it there would only
    ever read "fine" and prove nothing.
    """
    missing: list[str] = []
    for hook_type in hook_types:
        hook_file = hooks_dir_path / hook_type
        if not hook_file.is_file():
            missing.append(hook_type)
            continue
        if sys.platform != "win32" and not os.access(hook_file, os.X_OK):
            missing.append(hook_type)
    return missing


def _native_pre_push_status(hooks_dir_path: Path) -> tuple[bool, str]:
    """Whether DG-479's native ``pre-push`` hook is correctly installed in
    *hooks_dir_path*, and a one-line reason either way.

    Checked independently of :func:`declared_hook_types`/:func:`missing_
    hook_types`, which read ``default_install_hook_types`` — and the
    DG-479 decision takes ``pre-push`` out of that list entirely, so the
    native hook is the sole owner of the stage and pre-commit's own
    pre-push stage is never installed alongside it. A declared-types check
    alone would therefore now report nothing wrong even with no push-time
    scan installed at all — exactly the silent regression this exists to
    catch, every time this check runs.

    A local import of :mod:`core.git_hooks` — that module imports
    :func:`hooks_dir` from here at its own top level, so importing it back
    at this module's top level would be a cycle; by the time this function
    actually runs, this module has long finished executing and the import
    resolves normally.
    """
    from . import git_hooks

    legacy = hooks_dir_path / f"{git_hooks.HOOK_FILENAME}{git_hooks.LEGACY_SUFFIX}"
    if legacy.is_file():
        return False, (
            f"{legacy} exists — `pre-commit install --hook-type pre-push` "
            "demoted the native privacy-scan hook to .legacy, which does "
            "not run on this platform (DG-479_DECISION.md: the pre-commit "
            "shim hands _run_legacy an MSYS-style path on Windows, so "
            "os.access reports it not executable and it is silently "
            "skipped). The push-time privacy scan is not actually running."
        )

    target = hooks_dir_path / git_hooks.HOOK_FILENAME
    if not target.is_file():
        return False, (
            f"No native pre-push hook at {target} — the push-time privacy "
            "scan (DG-479) is not installed."
        )

    if not git_hooks.is_ours(target):
        return False, (
            f"{target} exists but was not written by drunken-init — it "
            "does not carry the drunken-guild marker, so the push-time "
            "privacy scan is not confirmed to be running."
        )

    # Reviewer round 2, gap B: git invokes a hook file directly rather than
    # through an interpreter it chooses, exactly like `missing_hook_types`
    # already reasons for pre-commit/commit-msg -- a present-but-not-
    # executable file never runs at all, the same failure as it not
    # existing. Skipped on Windows, where `os.access(..., X_OK)` reports
    # every file executable regardless of any real permission bit.
    if sys.platform != "win32" and not os.access(target, os.X_OK):
        return False, (
            f"{target} carries the drunken-guild marker but is not "
            "executable — git invokes a hook file directly, so this "
            "never actually runs."
        )

    # Reviewer round 2, gap A: the marker alone only proves drunken-init
    # wrote this file *once* -- it says nothing about whether the body
    # still matches the shipped template. A human (or anything else)
    # appending a line after the marker, or truncating the body, leaves
    # the marker intact while the push-time scan silently stops doing
    # anything at all. `Path.read_text()` already applies universal-
    # newline translation on both sides, so a CRLF-converted copy that is
    # otherwise byte-identical is never misread as tampering.
    try:
        installed = target.read_text(encoding="utf-8", errors="replace")
        template = git_hooks._read_template()  # noqa: SLF001
    except git_hooks.GitHooksTemplateMissingError:
        # No source tree to read the template from at all (an installed
        # `drunken-doctor`, not a dev checkout) -- cannot verify content,
        # but the marker and the execute bit are still real signal.
        return True, f"the native pre-push hook is installed at {target}"

    if installed != template:
        return False, (
            f"{target} carries the drunken-guild marker but its content "
            "does not match the shipped template — stale or hand-edited. "
            "`drunken-init --install-git-hooks` replaces a stale hook of "
            "ours in place (identified by the marker); it never touches a "
            "foreign one."
        )

    return True, f"the native pre-push hook is installed at {target}"


def _check_git_hooks_for_root(report: Report, name: str, git_root: Path) -> None:
    """`guard.git_hooks`: see :func:`declared_hook_types` and
    :func:`hooks_dir` for the two questions this answers in turn — what the
    config declares, and what git itself reports as installed — plus
    :func:`_native_pre_push_status` for the native ``pre-push`` hook
    DG-479 moved out of that declared-types question altogether.

    A config that does not exist, or exists but never runs the
    operator-inventory guard, is a **skip**: this check's whole premise is
    "a repository that runs this guard also needs the hooks that run it
    installed", and a repository with no stake in that guard is not this
    check's business at all (SCOPE: "a repository without the guard is not
    checked").
    """
    config_path = git_root / ".pre-commit-config.yaml"
    try:
        config_text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        report.add(
            name,
            "skip",
            f"No readable .pre-commit-config.yaml at {config_path}.",
        )
        return

    if not runs_operator_inventory_guard(config_text):
        report.add(
            name,
            "skip",
            f"{config_path} does not run check_operator_inventory, so this "
            "checkout carries no guard for this check to verify.",
        )
        return

    resolved_hooks_dir = hooks_dir(git_root)
    if resolved_hooks_dir is None:
        report.add(
            name,
            "skip",
            f"`git rev-parse --git-path hooks` could not be answered for {git_root}.",
        )
        return

    try:
        hook_types = declared_hook_types(config_text)
    except UnparseableHookTypesError as exc:
        report.add_error(name, exc)
        return

    missing = missing_hook_types(resolved_hooks_dir, hook_types)
    native_ok, native_detail = _native_pre_push_status(resolved_hooks_dir)

    if missing and not native_ok:
        report.add(
            name,
            "fail",
            f"{', '.join(missing)} hook(s) declared in default_install_hook_types "
            f"({', '.join(hook_types)}) are missing from {resolved_hooks_dir} — "
            "a checkout that runs check_operator_inventory but never installed "
            f"the hooks that run it is not actually guarded. Also: {native_detail}",
            remediation=(
                "pre-commit install; and drunken-init --install-git-hooks "
                "for the native pre-push scan"
            ),
        )
        return

    if missing:
        report.add(
            name,
            "fail",
            f"{', '.join(missing)} hook(s) declared in default_install_hook_types "
            f"({', '.join(hook_types)}) are missing from {resolved_hooks_dir} — "
            "a checkout that runs check_operator_inventory but never installed "
            "the hooks that run it is not actually guarded.",
            remediation="pre-commit install",
        )
        return

    if not native_ok:
        report.add(
            name,
            "fail",
            native_detail,
            remediation="drunken-init --install-git-hooks",
        )
        return

    report.add(
        name,
        "ok",
        f"all {len(hook_types)} declared hook type(s) ({', '.join(hook_types)}) "
        f"present in {resolved_hooks_dir}; {native_detail}",
    )


def _check_git_hooks(
    report: Report,
    project_ids: Sequence[str],
    registry: ProjectRegistry,
    repo_root: Optional[Path],
) -> None:
    """DG-466: for the source tree and every registered project whose
    ``.pre-commit-config.yaml`` runs DG-317's operator-inventory guard,
    confirm the hooks that guard depends on are actually installed.

    Checking registered roots matters on its own, independent of the
    source-tree check above: an *installed* ``drunken-doctor`` has no
    source tree at all (:func:`core.doctor.source_tree_root` returns
    ``None``), so a check that only ever looked at the source tree would
    always skip for exactly the deployment this check most needs to
    answer about.

    Imports :func:`core.doctor.describe_missing_git_root` and
    :func:`core.doctor._same_checkout` locally: ``doctor.py`` imports this
    module's :func:`_check_git_hooks` at its own top level, so importing
    ``doctor`` back at this module's top level would be a cycle.
    """
    from .doctor import _same_checkout, describe_missing_git_root  # noqa: PLC0415

    if repo_root is not None:
        _check_git_hooks_for_root(report, "guard.git_hooks", repo_root)
    else:
        report.add(
            "guard.git_hooks",
            "skip",
            "Running from an installed package, so there is no source tree "
            "to check hooks against.",
        )

    for project_id in project_ids:
        name = f"guard.git_hooks.{project_id}"
        try:
            config = registry.get_project_config(project_id)
        except DrunkenError as exc:
            report.add_error(name, exc)
            continue

        if not config.path:
            report.add(
                name,
                "skip",
                "No path declared, so there is no checkout to inspect.",
            )
            continue

        # Same expanduser-through-resolved_path() as every other per-project
        # check in this module (DG-445) — a registered "~/checkout" must be
        # inspected, not silently skipped as a checkout that "does not
        # exist" under its literal "~" name.
        root = config.resolved_path("this operation")
        git_root = root / config.git_root if config.git_root else root

        if repo_root is not None and _same_checkout(git_root, repo_root):
            report.add(
                name,
                "skip",
                f"{git_root} is this repository's own checkout, already "
                "checked as guard.git_hooks.",
            )
            continue

        if not git_root.is_dir() or not (git_root / ".git").exists():
            report.add(name, "skip", describe_missing_git_root(git_root))
            continue

        _check_git_hooks_for_root(report, name, git_root)
