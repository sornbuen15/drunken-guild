"""The protected hooks directory: what it is, how it is resolved through git,
and the commands or edits that would change a file inside it.

DG-465/DG-482/DG-476. ``.git/hooks`` (or the linked-worktree shape
``.git/worktrees/<name>/hooks``, DG-288), a ``core.hooksPath`` directory read
from git itself, or a command substitution naming either -- defined once
here and resolved with a bounded, read-only git call so a relative
``core.hooksPath`` spelling and the real absolute directory are compared as
the same place. :mod:`core.hook_bypass` reads this module to decide whether
a call touches that directory; this module has no opinion on ``--no-verify``,
``SKIP=``, an alias or ``pre-commit uninstall`` -- see :mod:`core.hook_bypass`
for those.
"""

from __future__ import annotations

import functools
import os
import re
from pathlib import Path
from typing import Final, Optional, Sequence

from .exclude import GitCommandError, run_git

#: Verbs that overwrite, replace or relocate a file or directory in place,
#: beyond `rm`/`mv`/`chmod`: adversarial review (DG-465 follow-up) found a
#: hook file can be silently defused by any of these too, with `.git/hooks`
#: as the destination rather than an argument `rm` et al. take directly.
#: Round 2 adds the Windows-native verbs (`cmd.exe`'s `del`/`erase`/`rd`/
#: `rmdir`/`ren`/`move`/`copy`/`xcopy`/`mklink`) and the PowerShell cmdlets
#: an operator on this platform would actually reach for -- the first pass
#: only covered POSIX. All compared case-insensitively via `_has_word`, so
#: `Remove-Item` and `remove-item` are the same check.
_HOOKS_DIR_MUTATING_VERBS: Final = (
    "rm",
    "mv",
    "cp",
    "chmod",
    "ln",
    "tee",
    "install",
    "rsync",
    "truncate",
    "del",
    "erase",
    "rd",
    "rmdir",
    "ren",
    "move",
    "copy",
    "xcopy",
    "mklink",
    "remove-item",
    "move-item",
    "rename-item",
    "copy-item",
    "set-content",
    "add-content",
    "out-file",
    "new-item",
    "clear-content",
)

#: Interpreters whose `-c`/one-liner form can rewrite a file without ever
#: naming `rm`/`cp`/etc. Gated on a write-signal token too (below), not on
#: presence alone -- `python -c "print(1+1)"` must stay undenied even though
#: `python` is an interpreter.
_INTERPRETER_WORDS: Final = ("python", "python3", "ruby", "node", "perl", "awk")

#: A write, open-for-write or unlink call inside an interpreter one-liner.
_INTERPRETER_WRITE_SIGNAL: Final = re.compile(
    r"open\s*\([^)]*[\"'][waxWAX]|os\.(remove|unlink)|\.unlink\(|\.write\(|truncate\(",
)

#: `.git/hooks`, `.git\hooks`, or the linked-worktree shape
#: `.git/worktrees/<name>/hooks` (DG-482: every agent works in a linked
#: worktree, per DG-288, where `.git` is a *file* and the shared hooks live
#: in the main repository's git dir), any case, matched in a path or a shell
#: argument. Windows spells the separator with a backslash and is
#: case-insensitive on its filesystem, so both have to be caught here rather
#: than assumed away as "the same thing someone else normalises". This is
#: the *one* definition of the textual shape -- DG-481 round 3's lesson was
#: two regexes for "the hooks dir" drifting apart, so both
#: :data:`_HOOKS_DIR_PATTERN` (substring, anywhere) and
#: :data:`_HOOKS_DIR_TOKEN_PATTERN` (anchored, whole argument) below are
#: built from this one fragment rather than spelling the shape twice.
#: ``(?<!\w)`` keeps a *name* that merely ends in the same letters -- a
#: file called ``my.git/hooks-notes`` has `.git/hooks` as a literal
#: substring too, but is not the hooks dir and must stay allowed. A real
#: `.git` component is always preceded by either nothing (start of the
#: text) or a non-word character (a separator, quote, space, or the start
#: of a path); never another letter or digit the way ``my.git`` has one.
_HOOKS_DIR_CORE: Final = r"(?<!\w)\.git[\\/]+(?:worktrees[\\/]+[^\\/]+[\\/]+)?hooks"

_HOOKS_DIR_PATTERN: Final = re.compile(_HOOKS_DIR_CORE, re.IGNORECASE)

#: `$(git rev-parse --git-path hooks)` (or `--git-path <anything>/hooks`),
#: or the backtick spelling -- the substitution's own argument names
#: "hooks" explicitly, so no other text is required for this one to count.
_GIT_PATH_HOOKS_SUBSTITUTION_PATTERN: Final = re.compile(
    r"(?:\$\(|`)\s*git\s+rev-parse\s+--git-path\s+\S*hooks\S*",
    re.IGNORECASE,
)

#: `--git-dir`, `--absolute-git-dir`, `--git-common-dir`, or
#: `--show-toplevel` -- DG-482 review round 2: none of these *name* hooks on
#: its own (each resolves to the git dir or the working-tree root, which a
#: perfectly ordinary command can use for anything), so this alone is not
#: enough to deny on -- paired below with "hooks" appearing anywhere else in
#: the same text, the way a real bypass actually spells one of these:
#: `$(git rev-parse --git-dir)/hooks/pre-push` or
#: `$(git rev-parse --show-toplevel)/.git/hooks`.
_GIT_DIR_SUBSTITUTION_PATTERN: Final = re.compile(
    r"(?:\$\(|`)\s*git\s+rev-parse\s+"
    r"(?:--absolute-git-dir|--git-common-dir|--git-dir|--show-toplevel)\b",
    re.IGNORECASE,
)


def _mentions_hooks_path_substitution(text: str) -> bool:
    """Whether *text* contains a command substitution that names the hooks
    dir -- DG-482 (4), widened in review round 2: `$(git rev-parse
    --git-path hooks)` (or the backtick spelling, or `--git-path
    <anything>/hooks`) always counts; `--git-dir`, `--absolute-git-dir`,
    `--git-common-dir` and `--show-toplevel` count only when "hooks" also
    appears somewhere else in *text* -- round 1 covered only `--git-path
    hooks` and `--git-common-dir`, missing every other `git rev-parse` form
    that resolves to a path under the git dir. No shell is invoked to find
    out what any of this actually expands to; the one thing this module is
    permitted to do with a substitution is read the characters that spell
    it.
    """
    if _GIT_PATH_HOOKS_SUBSTITUTION_PATTERN.search(text):
        return True
    return bool(_GIT_DIR_SUBSTITUTION_PATTERN.search(text)) and bool(
        re.search(r"hooks", text, re.IGNORECASE)
    )


#: The per-process cap on how long resolving the repository's real hooks
#: dir (below) may block *this* call before the fail-safe path takes over.
#: Short on purpose -- a hook that cannot answer within a handful of seconds
#: must fall back to the textual patterns alone, not hang the tool call it
#: is meant to be judging.
_GIT_RESOLUTION_TIMEOUT_SECONDS: Final = 5.0


def _normalise_path_for_match(text: str) -> str:
    """Lower-cased, forward-slash-only, no trailing separator.

    Used to compare a resolved filesystem directory against raw command or
    path text that may spell the same location with the other separator
    style, another case, or a trailing slash -- not :func:`os.path.normpath`,
    which is for a real path, not a slice of an arbitrary shell command that
    may contain `..` sequences with no filesystem meaning at all.
    """
    return text.replace("\\", "/").rstrip("/").lower()


def _canonicalise_path_text(path_text: str, cwd: str) -> str:
    """Best-effort canonical form of *path_text* for comparing against a
    resolved hooks dir (DG-482 review round 2): joined against *cwd* if
    relative, `..`/`.` collapsed and symlinks/junctions resolved via
    :func:`os.path.realpath`, then folded through
    :func:`_normalise_path_for_match` for the case/separator-insensitive
    comparison the rest of this module already relies on.

    A *relative* `core.hooksPath` resolves the same way a real git hook
    actually sees it: relative to wherever the git call that reported it
    ran from -- verified against a real `pre-commit` hook (it runs with
    `cwd` at the repository's working-tree top level) and against
    `git rev-parse --git-path hooks` run from a subdirectory (it answers
    relative to *that* subdirectory, not the top level) -- which is *cwd*
    here, the same directory :func:`_resolve_dynamic_hooks_dirs` ran its
    own git calls in and :func:`decide` resolves a command's own relative
    arguments against. Round 1 joined the two without collapsing `..` at
    all, so neither the same relative spelling nor the real absolute path
    ever matched the stored, uncollapsed text.

    Falls back to a merely slash/case-folded (never `..`-collapsed) form on
    any resolution error -- a symlink loop, a path too long, a permission
    error -- rather than raising: this must never crash or hang the hook
    call it is judging.
    """
    text = path_text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1]
    if not text:
        return ""
    joined = text if (os.path.isabs(text) or not cwd) else os.path.join(cwd, text)
    try:
        resolved = os.path.realpath(joined)
    except (OSError, ValueError):
        resolved = os.path.normpath(joined)
    return _normalise_path_for_match(resolved)


def _path_is_dir_or_under(candidate: str, directory: str) -> bool:
    """Whether *candidate* (already :func:`_normalise_path_for_match`-ed)
    *is* *directory* or names a path underneath it -- boundary-aware, not a
    bare substring: `.../customhooksX` must not match `.../customhooks`."""
    return candidate == directory or candidate.startswith(directory + "/")


@functools.lru_cache(maxsize=256)
def _resolve_dynamic_hooks_dirs(cwd: str) -> frozenset[str]:
    """The repository's *real* hooks dir(s) for *cwd*, normalised for text
    matching -- DG-482 (2) and (3).

    Two git calls, each read-only and run through
    :func:`core.exclude.run_git` (``GIT_*`` stripped, a bounded timeout, no
    inherited environment redirecting which repository answers):

    - ``git rev-parse --git-path hooks``: the shared hooks dir git itself
      would use from *cwd*, common dir resolved -- correct from a linked
      worktree (DG-288) and already honours ``core.hooksPath`` if one is
      configured.
    - ``git config --get core.hooksPath``: read again, directly, as its own
      entry -- belt and suspenders with the line above, and the one this
      module's own text can point at without saying "git" again.

    **Fails safe.** Not a git repository, git missing, a timeout, or any
    other error -- including one this function did not anticipate -- all
    return the same thing: an empty set, so the caller falls back to the
    textual patterns alone. This never raises and never blocks past
    :data:`_GIT_RESOLUTION_TIMEOUT_SECONDS` per git call; it does not crash
    the hook and does not hang the tool call it is judging.

    Cached per *cwd* for the life of this process (DG-482 performance:
    `decide()` must stay fast across many calls in the same repository) --
    cleared with ``.cache_clear()``, which the tests use between cases that
    reuse the same scratch path under a different git state.
    """
    if not cwd:
        return frozenset()
    repo_root = Path(cwd)
    try:
        if not repo_root.exists():
            return frozenset()
    except OSError:
        return frozenset()

    dirs: set[str] = set()
    for args in (
        ("rev-parse", "--git-path", "hooks"),
        ("config", "--get", "core.hooksPath"),
    ):
        try:
            result = run_git(
                list(args), repo_root, timeout=_GIT_RESOLUTION_TIMEOUT_SECONDS
            )
        except GitCommandError:
            continue
        except Exception:  # noqa: BLE001 - fail safe, never crash the hook
            continue
        if result.returncode != 0:
            continue
        raw = result.stdout.strip()
        if not raw:
            continue
        canon = _canonicalise_path_text(raw, str(repo_root))
        if canon:
            dirs.add(canon)
    return frozenset(dirs)


def _might_reference_protected_dir(text: str) -> bool:
    """Cheap pre-check before paying for :func:`_resolve_dynamic_hooks_dirs`'s
    git subprocesses (DG-482 performance): true only when *text* carries a
    path separator at all. `git status`, `ls`, an ordinary commit message --
    the overwhelming majority of calls -- can never name a hooks dir by any
    of the shapes this module recognises and are skipped before git ever
    runs."""
    return bool(re.search(r"[\\/]", text))


def _mentions_resolved_dir(
    candidates: Sequence[str], resolved_dirs: frozenset[str], cwd: str
) -> bool:
    """Whether any of *candidates* -- each a path-shaped bit of text found
    in a command or a tool-call path -- canonicalises to one of
    *resolved_dirs* or a path underneath it: the dynamic half of the
    hooks-dir check, for a ``core.hooksPath`` target whose name carries no
    `.git`/`hooks` text at all.

    DG-482 review round 2: a plain substring check on the raw text (round
    1's version) never matches a *relative* spelling
    (`../customhooks/pre-push`) against the resolved absolute directory --
    the two share no substring at all even though they name the same
    location. Each candidate is canonicalised against *cwd*
    (:func:`_canonicalise_path_text`) the same way *resolved_dirs* already
    were, so the comparison is between two resolved, collapsed, real paths
    rather than two arbitrarily-spelled strings.
    """
    if not resolved_dirs:
        return False
    for candidate in candidates:
        canon = _canonicalise_path_text(candidate, cwd)
        if canon and any(
            _path_is_dir_or_under(canon, directory) for directory in resolved_dirs
        ):
            return True
    return False


def _has_word(segment: str, word: str) -> bool:
    """Whether *word* appears in *segment* as its own token.

    Greedy on purpose, matching the module's own deny philosophy: a prefix
    or suffix of word/hyphen characters would make this a different word
    (``push`` inside ``pushing``, ``-n`` inside ``-name``), so those are
    excluded; everything else -- quotes, surrounding punctuation, position in
    the string -- is not, because a false positive here costs a prompt and a
    false negative costs the floor.
    """
    pattern = rf"(?<![\w-]){re.escape(word)}(?![\w-])"
    return re.search(pattern, segment, re.IGNORECASE) is not None


def _writing_redirect_targets(segment: str) -> list[str]:
    """Every real write target a redirect operator in *segment* points at --
    the text immediately following it, leading whitespace and one optional
    quote character stripped away.

    DG-476 round 3 (adversarial): the direct-path check
    (:data:`_HOOKS_DIR_PATTERN`'s caller) and the cwd-scoped check used two
    separately-built regexes for "what is a writing redirect operator",
    both grown out of a single, loosely-anchored `>{1,2}` pattern that let
    the engine *backtrack* -- give back part of a multi-character operator
    (`>>`, `>|`) to satisfy a check later in the same pattern. That is
    exactly how a space before the target (`>| .git/hooks/x`, denied only
    without the space) and an absolute-path exclusion (`cd .git/hooks &&
    echo x >>/tmp/out`, wrongly denied once the engine gave back one `>` to
    dodge the exclusion) kept being defeated across rounds. This function
    is the one place both checks read the grammar from now, walked forward
    character by character with no backtracking possible at all:

    - `>`, `>>`, `>|`, `<>`, each optionally preceded by a leading fd number
      (`2>`) or a literal `&` (`&>`, `&>>`) -- not examined here, since it
      changes nothing about where the operator *ends*.
    - Immediately followed by `&` (`2>&1`, `>&2`, `&>&1`) is true file
      descriptor duplication, not a write, and is skipped entirely.
    - Everything else is a write; its target is what comes after, with any
      run of spaces/tabs and one leading quote character removed -- found
      by slicing forward from a known position, not by a regex that could
      stop short of it.
    """
    targets: list[str] = []
    i = 0
    n = len(segment)
    while i < n:
        char = segment[i]
        if char not in (">", "<"):
            i += 1
            continue

        if char == "<":
            if i + 1 < n and segment[i + 1] == ">":
                end = i + 2
            else:
                i += 1
                continue
        elif i + 1 < n and segment[i + 1] in (">", "|"):
            end = i + 2
        else:
            end = i + 1

        if end < n and segment[end] == "&":
            i = end + 1  # True fd duplication (2>&1, >&2, &>&1) -- no write.
            continue

        rest = segment[end:].lstrip(" \t")
        if rest and rest[0] in ("'", '"'):
            rest = rest[1:]
        targets.append(rest)
        i = end
    return targets


#: `dd of=...` -- not part of the `>`/`<` grammar above, so tracked on its
#: own; no `.git/hooks` text required for the cwd-scoped half, just a target
#: that is not itself an absolute path.
_DD_OF_PATTERN: Final = re.compile(r"\bof=[\"']?(\S*)", re.IGNORECASE)


def _dd_of_targets(segment: str) -> list[str]:
    """Every `dd of=...` target in *segment*, quote-blind like the rest of
    this module -- `dd` is not a redirect operator, so it is not part of
    :func:`_writing_redirect_targets`, but a bypass through it needs the
    same relative/absolute and `.git/hooks` checks the other writers get."""
    return [m.group(1) for m in _DD_OF_PATTERN.finditer(segment)]


def _is_relative_target(target: str) -> bool:
    """Whether *target* is a relative path -- not `/...`, `~/...` or
    `C:\\...`, which write somewhere outside the hooks dir even while cwd is
    inside it."""
    if not target:
        return False
    if target[0] in ("/", "~"):
        return False
    return not re.match(r"[A-Za-z]:[\\/]", target)


def _edits_file_in_place(segment: str) -> bool:
    """``sed -i``, ``perl -pi`` or ``awk -i inplace`` -- rewrites a file
    where it already sits rather than naming a new target, so unlike the
    other verbs here there is no second path argument for a path-anchored
    check to find. Split out of :func:`_denies_hooks_dir_mutation` so
    :func:`_denies_write_while_in_hooks_dir` (DG-476) can reuse exactly the
    same verb check without also requiring `.git/hooks` text in the segment
    -- cwd being the hooks dir already means the same thing."""
    if _has_word(segment, "sed") and re.search(r"-i\b", segment):
        return True
    if _has_word(segment, "perl") and re.search(r"-\w*i\b", segment):
        return True
    return bool(_has_word(segment, "awk") and _has_word(segment, "inplace"))


def _mentions_hooks_dir_in_target(
    text: str, resolved_dirs: frozenset[str], cwd: str
) -> bool:
    """Whether a single, already-isolated path-shaped *text* -- a redirect
    target, a `cd` argument, an Edit/Write path -- names the hooks dir: the
    static patterns (`.git/hooks`, the worktrees shape), a command
    substitution naming it (DG-482 (4)), or (DG-482 (2)/(3), review round 2)
    canonicalising to one of *resolved_dirs* or a path under it."""
    if _HOOKS_DIR_PATTERN.search(text) or _mentions_hooks_path_substitution(text):
        return True
    return _mentions_resolved_dir([text], resolved_dirs, cwd)


def _mentions_hooks_dir_anywhere_in_segment(
    segment: str, resolved_dirs: frozenset[str], cwd: str
) -> bool:
    """Whether *segment* -- a whole scanned command, not yet isolated to one
    argument -- names the hooks dir anywhere in it: the static patterns or
    a substitution, checked against the whole text (a bare adjacency, the
    same greedy trade-off the rest of this module's deny side makes
    everywhere else), or a resolved directory named by any whitespace-
    separated argument once tokenised and canonicalised against *cwd*
    (DG-482 review round 2) -- a `core.hooksPath` directory whose own name
    carries no `.git`/`hooks` text at all, reached with a *relative*
    spelling that shares no substring with the resolved path.

    Tokenised with :func:`_split_cd_arguments`, not
    :func:`_tokenize_shell_words`: the latter treats a backslash as a POSIX
    escape, which mangles a bare, unquoted Windows path
    (`C:\\repo\\customhooks` loses its backslashes and becomes
    `C:repocustomhooks`) -- exactly the reason :func:`_split_cd_arguments`
    was written as a separate, simpler tokeniser in the first place.
    """
    if _HOOKS_DIR_PATTERN.search(segment) or _mentions_hooks_path_substitution(segment):
        return True
    if not resolved_dirs:
        return False
    candidates = [
        *_writing_redirect_targets(segment),
        *_dd_of_targets(segment),
        *_split_cd_arguments(segment),
    ]
    return _mentions_resolved_dir(candidates, resolved_dirs, cwd)


def _denies_hooks_dir_mutation(
    segment: str, resolved_dirs: frozenset[str], cwd: str
) -> bool:
    """Any shape that overwrites, relocates or defuses `.git/hooks` (or a
    linked worktree's shared hooks dir, or a `core.hooksPath` directory, or
    a file in any of them): the verbs in :data:`_HOOKS_DIR_MUTATING_VERBS`
    (POSIX, Windows-native, and PowerShell) with the path as an argument --
    including inside a `powershell -Command "..."`/`pwsh -c`/`cmd /c "..."`
    wrapper, since this check is deliberately quote-blind -- output
    redirected (`>`, `>>`, `dd of=`) into it, `sed -i`/`perl -pi`/`awk -i
    inplace` editing a file under it in place, or an interpreter one-liner
    (`python -c "..."`) that opens, writes or unlinks a path under it. A
    read -- `cat .git/hooks/pre-commit`, `ls .git/hooks`, `Get-Content
    .git/hooks/pre-commit`, `type .git\\hooks\\pre-commit` -- matches none
    of these and stays undenied.

    *resolved_dirs* is :func:`_resolve_dynamic_hooks_dirs`'s output for the
    real cwd, or the empty set when that resolution did not run or found
    nothing -- either way this degrades to the textual patterns alone.
    """
    targets = [*_writing_redirect_targets(segment), *_dd_of_targets(segment)]
    if any(_mentions_hooks_dir_in_target(t, resolved_dirs, cwd) for t in targets):
        return True
    if not _mentions_hooks_dir_anywhere_in_segment(segment, resolved_dirs, cwd):
        return False
    if _edits_file_in_place(segment):
        return True
    if any(_has_word(segment, word) for word in _INTERPRETER_WORDS) and (
        _INTERPRETER_WRITE_SIGNAL.search(segment)
    ):
        return True
    return any(_has_word(segment, verb) for verb in _HOOKS_DIR_MUTATING_VERBS)


def _denies_write_while_in_hooks_dir(segment: str) -> bool:
    """DG-476: every writer :func:`_denies_hooks_dir_mutation` already denies
    when it names `.git/hooks` directly, found again here with no path
    requirement at all -- valid only while the hooks dir is already `cwd`
    (tracked by the caller, :func:`_bypasses_hook_floor_bash`). A read
    (`cat pre-commit`, `ls`) matches none of these and stays undenied. A
    redirect or `dd of=` to an *absolute* path is not denied either -- it
    writes wherever it names, same as from any other cwd, even while this
    segment's cwd happens to be the hooks dir.
    """
    if any(_is_relative_target(t) for t in _writing_redirect_targets(segment)):
        return True
    if any(_is_relative_target(t) for t in _dd_of_targets(segment)):
        return True
    if _edits_file_in_place(segment):
        return True
    return any(_has_word(segment, verb) for verb in _HOOKS_DIR_MUTATING_VERBS)


#: Every word that changes (or restores, or is merely a spelling of) the
#: shell's working directory -- `cd`'s own flags (`-P`, `-L`, `--`) do not
#: change what the command does, so they are stripped as arguments rather
#: than read for meaning. `pushd`/`popd` additionally remember the old
#: directory on a stack, which matters for *resetting* `cwd_is_hooks_dir`
#: (see :data:`_DIR_RESTORING_COMMANDS` below) but not for recognising one
#: of these as a directory-change segment in the first place.
_DIR_CHANGING_COMMANDS: Final = frozenset(
    {"cd", "pushd", "popd", "set-location", "sl", "chdir"}
)

#: `popd` alone restores a previous directory rather than naming a new one
#: -- it can never itself be "into the hooks dir", so it always resets
#: `cwd_is_hooks_dir` to ``False`` the same way leaving to any other
#: directory does (DG-465 round 3's reset rule, unchanged).
_DIR_RESTORING_COMMANDS: Final = frozenset({"popd"})

#: `.git/hooks` (or the Windows-path spelling, or the linked-worktree
#: shape), anchored at both ends and allowing a trailing separator -- the
#: point of this pattern specifically is that the *whole* argument names the
#: hooks dir itself, not some unrelated path that merely contains that text.
#: Built from :data:`_HOOKS_DIR_CORE`, the one shared definition, rather
#: than spelling the shape a second time (DG-481 round 3's lesson).
_HOOKS_DIR_TOKEN_PATTERN: Final = re.compile(
    rf"^\S*{_HOOKS_DIR_CORE}[\\/]?$", re.IGNORECASE
)


def _split_cd_arguments(segment: str) -> list[str]:
    """Split *segment* on whitespace, quotes stripped, backslash left alone.

    Deliberately not :func:`_tokenize_shell_words`: that one treats a
    backslash as a POSIX escape (so `.git\\hooks` loses the backslash and
    becomes `.githooks`), which is right for parsing a git command line but
    wrong here -- a bare, unquoted backslash in a `cd` argument is this
    repo's own Windows path separator (`cd .git\\hooks`, no quotes, still has
    to resolve to the hooks dir), not an escape character. This tokenizer
    only knows about whitespace and quotes, so that path survives whole.
    """
    tokens: list[str] = []
    current: list[str] = []
    in_token = False
    quote: Optional[str] = None
    for char in segment:
        if quote is not None:
            if char == quote:
                quote = None
            else:
                current.append(char)
            continue
        if char.isspace():
            if in_token:
                tokens.append("".join(current))
                current = []
                in_token = False
            continue
        if char in ("'", '"'):
            quote = char
            in_token = True
            continue
        current.append(char)
        in_token = True
    if in_token:
        tokens.append("".join(current))
    return tokens


def _targets_hooks_dir(
    tokens: list[str], resolved_dirs: frozenset[str], cwd: str
) -> bool:
    """Whether the (already-tokenised, so quote-stripped) arguments after a
    directory-changing command name the hooks dir and nothing else -- the
    static shape, or one of *resolved_dirs* (DG-482: a `core.hooksPath`
    directory whose name carries no `.git`/`hooks` text at all still has to
    be recognised once ``cd``'d into, the same as the static shapes are).

    DG-476 round 2 (adversarial): the previous check matched the whole
    segment's raw text against one regex, so `cd -P .git/hooks` (a real,
    ordinary flag) and `cd "./.git/hooks"` (a quoted path, which a regex
    without real tokenising cannot reliably tell from quoted *content*) both
    missed. Tokenising first and filtering out option flags -- anything
    starting with `-`, except a bare `-` itself, which is `cd`'s own
    "previous directory" argument rather than a flag -- means the one
    argument left is compared on its own, the same way
    :func:`_git_subcommand` already finds the real subcommand past `-C`/`-c`.
    """
    args = [tok for tok in tokens if tok == "-" or not tok.startswith("-")]
    if len(args) != 1:
        return False
    return bool(_HOOKS_DIR_TOKEN_PATTERN.match(args[0])) or _mentions_resolved_dir(
        [args[0]], resolved_dirs, cwd
    )


def _command_names_hooks_dir_as_target(command: str) -> bool:
    """DG-482 (4), widened in review round 2: a command substitution naming
    the hooks dir -- `$(git rev-parse --git-path hooks)`, the backtick
    spelling, or `--git-dir`/`--absolute-git-dir`/`--git-common-dir`/
    `--show-toplevel` paired with "hooks" elsewhere in the text -- used as
    the argument a mutating verb or a writing redirect targets. Denied as
    text, without ever running the substitution to find out what it
    expands to.

    Checked against the *raw*, unsplit *command* rather than one scanned
    segment: :func:`~core.permission_rules.segments_with_leading_operator`
    treats an unquoted `$(`/`)` pair, and each backtick, as operators and
    puts a substitution's own contents -- and whatever trails its closing
    paren or backtick -- into separate segments (the same mechanism that
    already lets a real bypass hidden inside a substitution be scanned on
    its own, e.g. `echo $(rm -rf /)`) -- so a shape like `echo x >
    $(git rev-parse --git-dir)/hooks/pre-push` is never whole within any
    one unquoted segment the rest of this module's per-segment checks see:
    the redirect target text trails the substitution's closing paren into
    a *different* segment than the `>` that points at it. A quoted form
    (`rm -rf "$(git rev-parse --show-toplevel)/.git/hooks"`) does not need
    this check at all -- quotes keep `$(`/`)` from being read as operators
    in the first place, so the per-segment checks already see it whole.

    Deliberately narrower than "any mutating verb or redirect anywhere in
    the command" would be: :data:`_HOOKS_DIR_PATTERN` (plain `.git/hooks`
    text) is *not* one of the triggers here, only the substitution is --
    `cd .git/hooks && echo bad > C:\\tmp\\out` would otherwise match on the
    `.git/hooks` text in the unrelated `cd` and the unrelated `>` in the
    same raw command, despite neither naming the other. Greedy, matching
    the rest of this module's deny side: any mutating verb or writing-
    redirect operator anywhere in a command that also contains the
    substitution is denied, rather than attempting to prove the two are
    positionally connected -- a false positive here costs a prompt, not a
    lockout; that trade-off is still bounded by requiring the rarer
    substitution shape, not the common plain-text one.
    """
    if not _mentions_hooks_path_substitution(command):
        return False
    if any(_has_word(command, verb) for verb in _HOOKS_DIR_MUTATING_VERBS):
        return True
    # DG-598: a redirect into the null device (`2>/dev/null`) writes nothing;
    # it was what denied read-only looks like `ls "$(git rev-parse
    # --git-common-dir)/hooks" 2>/dev/null` on recorded sessions.
    writes = [t for t in _writing_redirect_targets(command) if not _is_null_device(t)]
    if writes or _dd_of_targets(command):
        return True
    return _edits_file_in_place(command)


_NULL_DEVICES: Final = frozenset({"/dev/null", "nul", "$null"})

_REDIRECT_WORD: Final = re.compile(r"[^\s;|&)]+")


def _is_null_device(target: str) -> bool:
    word = _REDIRECT_WORD.match(target)
    if word is None:
        return False
    return word.group(0).strip("'\"").lower() in _NULL_DEVICES
