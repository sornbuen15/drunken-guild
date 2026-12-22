"""PreToolUse hook — the deny floor, and nothing else.

This file used to route the harness's permission prompts to Discord: away mode,
a daemon socket, an approval state machine, and a learned-rules writer that
generalised each 👍 into a standing local rule. All of it is retired (DG-355).
Remote Control is where a session is watched now, and Discord is one-way
notification. What is left is the part that was never about asking anyone.

**A deny rule must hold even when no one can be reached.** That was always the
first step of the old order — evaluated before away mode, before
``bypassPermissions``, before anything — precisely because a remote 👍 must not
be able to authorise ``rm -rf``. With the remote half gone, the floor is the
whole file, and it answers the same three questions it always did:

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
   a flag mid-command, so this one is hardcoded here instead. Once a ``cd``
   has put the shell *inside* the hooks dir, the same rule also catches a
   bare redirect or writer with no verb on the list and no ``.git/hooks``
   text left to match (DG-476) — ``echo x > pre-commit`` needs neither once
   cwd is already there. Every agent works in a *linked* worktree (DG-288),
   where ``.git`` is a file and the real hooks dir is the main repository's
   own — DG-482 widens "names the hooks dir" past the literal
   ``.git/hooks`` text to the ``.git/worktrees/<name>/hooks`` shape, the
   repository's actual hooks dir resolved once via git itself (which
   already honours ``core.hooksPath``), ``core.hooksPath`` read directly,
   and a ``$(git rev-parse --git-path hooks)`` substitution named as a
   mutating target, read as text and never evaluated.

Everything else gets **silence**, which is not the same as ``allow``. Exit 0
with no ``permissionDecision`` means "no opinion", and the harness carries on
exactly as it would have. The hook never widens permission: an allowlisted call
gets silence too, because the harness evaluates that same list and a second
authority saying the same thing is only a second thing to disagree.
"""

from __future__ import annotations

import functools
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Optional, Sequence

from . import hook_fences, hook_floor_original_checks, secret_access, shell_text
from . import permission_rules as pr
from .exclude import GitCommandError, run_git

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


#: Git subcommands whose own `--no-verify` flag skips a hook (DG-465). `-n` is
#: only a `--no-verify` synonym for `commit`; on `push` it means dry-run, which
#: must stay undenied, so it gets its own narrower check below.
_HOOK_SKIPPING_SUBCOMMANDS: Final = (
    "commit",
    "push",
    "pull",
    "merge",
    "rebase",
    "cherry-pick",
    "am",
    "revert",
)

#: The shortest prefix of ``--no-verify`` the real git binary resolves without
#: complaint (verified by hand against git on this host, recorded in
#: ``tests/test_hook.py``): ``--no-ver`` is still ambiguous with
#: ``--no-verbose``, ``--no-veri`` is not. Git's own unambiguous-prefix
#: matching means ``--no-verif`` skips the hook exactly like the full
#: spelling, so a settings-shaped exact-string rule could never catch it --
#: this has to walk the same prefix rule git does.
_NO_VERIFY_SHORTEST_PREFIX: Final = "--no-veri"
_NO_VERIFY_FULL: Final = "--no-verify"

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

#: Env vars that make `pre-commit` or the registry guard stand aside for one
#: invocation. Matched only when a `git` command rides along in the same
#: shell segment -- see the module docstring on why that scope is the point.
#: Compared case-insensitively: Windows environment variable names are
#: case-insensitive, so `skip=x` disables the same hook `SKIP=x` does there.
_HOOK_SKIPPING_ENV_VARS: Final = ("SKIP", "DRUNKEN_NO_REGISTERED_PROJECTS")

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

#: `.git/config` (or `.git\config`), any case -- where `core.hooksPath` is
#: actually stored, so an in-place edit of the file is the same bypass as
#: `git config core.hooksPath` without ever naming git.
_GIT_CONFIG_FILE_PATTERN: Final = re.compile(r"\.git[\\/]+config", re.IGNORECASE)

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


def _consume_inside_quotes(
    segment: str, i: int, quote: str, powershell: bool = False
) -> tuple[int, Optional[str], bool]:
    """Advance past one unit of *segment* while inside *quote*, starting at
    *i*. Returns ``(new_i, literal_to_append, quote_just_ended)`` --
    *literal_to_append* is ``None`` for a line continuation or the closing
    quote itself, neither of which becomes part of the token's text.

    Split out of :func:`_tokenize_shell_words` to keep that function's own
    branching under the project's complexity limit; the two line-
    continuation and double-quote-escape checks live here instead of inline.

    A backslash is an escape character inside a double-quoted bash argument,
    but an ordinary path separator in PowerShell, which escapes with a
    backtick instead -- ``"C:\\Program Files\\Git\\cmd\\git.exe"`` must keep
    every one of its backslashes for *powershell*, or the path collapses
    into ``C:Program FilesGitcmdgit.exe``, naming nothing real.
    """
    n = len(segment)
    char = segment[i]
    if quote == '"':
        span = pr.line_continuation_length(segment, i)
        if span:
            return i + span, None, False
        if char == "\\" and i + 1 < n and not powershell:
            return i + 2, segment[i + 1], False
    if char == quote:
        return i + 1, None, True
    return i + 1, char, False


def _consume_quoted_token_char(
    segment: str, i: int, quote: str, current: list[str], powershell: bool = False
) -> tuple[int, Optional[str]]:
    """:func:`_consume_inside_quotes`, applied -- appends to *current* in
    place and returns ``(new_i, still_the_same_quote_or_None)``. Folds that
    function's three-part result into the two things
    :func:`_tokenize_shell_words`'s own loop needs, keeping its branching
    under the project's complexity limit.
    """
    new_i, literal, ended = _consume_inside_quotes(segment, i, quote, powershell)
    if literal is not None:
        current.append(literal)
    return new_i, (None if ended else quote)


def _tokenize_shell_words(segment: str, powershell: bool = False) -> list[str]:
    """Split *segment* into words the way a real shell hands them to argv:
    quotes group characters into one token and are then removed, rather
    than creating a word boundary or disappearing the token altogether.

    DG-465 round 3, twice over. The first version of this masked quoted
    spans to *spaces* for tokenising, which made ``" ".split()`` drop a
    quoted ``-C``/``-c`` argument as a token entirely -- ``git -C "."
    commit --no-verify`` then mis-walked past ``commit`` itself looking for
    the global option's value, and the whole check missed. Masking to a
    non-space filler fixed that, but still could not tell ``"git"`` (quoted,
    but still naming the real git binary) from quoted *content* -- a
    property check (quote every argument of an already-denied command and
    confirm it is still denied) caught that masking can never distinguish
    the two by text alone. Real tokenising does: ``"git"`` becomes the
    token ``git``, exactly as `_git_subcommand` expects, because that is
    exactly what the shell would actually run.

    The one case this must *not* resolve literally is a flag-taking value
    -- ``-m "x -n"`` must keep ``x -n`` as inert text, not a ``-n`` flag.
    That is handled by position, not by quoting: see
    :func:`_tokens_eligible_for_flag_matching`.

    A backslash line continuation
    (:func:`~core.permission_rules.line_continuation_length`) vanishes
    entirely rather than being read as an escaped newline, both unquoted and
    inside double quotes -- ``--no-ver`` + a continuation + ``ify`` is one
    token, ``--no-verify``, split across two physical lines exactly as
    git's own command line would see it. Single quotes are unaffected: a
    backslash has no special meaning there at all, so both the backslash
    and the newline stay in the token literally, inert.
    """
    tokens: list[str] = []
    current: list[str] = []
    in_token = False
    quote: Optional[str] = None
    i = 0
    n = len(segment)
    while i < n:
        char = segment[i]
        if quote is not None:
            i, quote = _consume_quoted_token_char(
                segment, i, quote, current, powershell
            )
            continue
        span = pr.line_continuation_length(segment, i)
        if span:
            i += span
            continue
        if char.isspace():
            if in_token:
                tokens.append("".join(current))
                current = []
                in_token = False
            i += 1
            continue
        if char in ("'", '"'):
            quote = char
            in_token = True
            i += 1
            continue
        if char == "\\" and i + 1 < n and not powershell:
            current.append(segment[i + 1])
            in_token = True
            i += 2
            continue
        current.append(char)
        in_token = True
        i += 1
    if in_token:
        tokens.append("".join(current))
    return tokens


#: Flags whose very next token is opaque content, never a flag, regardless
#: of what it contains -- `-m "x -n"` passes the commit message `x -n`, not
#: a `-n` flag, whether or not that message happens to be quoted.
_MESSAGE_VALUE_FLAGS: Final = ("-m", "--message")


def _tokens_eligible_for_flag_matching(tokens: list[str]) -> list[str]:
    """*tokens* with the value following each :data:`_MESSAGE_VALUE_FLAGS`
    flag removed, so it is never read as a flag of its own."""
    eligible: list[str] = []
    skip_next = False
    for tok in tokens:
        if skip_next:
            skip_next = False
            continue
        eligible.append(tok)
        if tok in _MESSAGE_VALUE_FLAGS:
            skip_next = True
    return eligible


#: `git commit` short flags that consume the rest of their own cluster as a
#: value -- `-m`essage, `-F`ile, `-C`ommit (reuse), `-c`ommit (reuse+edit),
#: `-t`emplate. Letters only, case kept exactly as git spells them: `-C`
#: and `-c` are two different flags.
_COMMIT_VALUE_TAKING_LETTERS: Final = frozenset({"m", "F", "C", "c", "t"})


def _short_cluster_denies_no_verify(letters: str) -> bool:
    """Whether a short-flag cluster (the dash already stripped by the
    caller) denies on ``git commit``: an ``n`` appearing before the first
    value-taking letter (:data:`_COMMIT_VALUE_TAKING_LETTERS`, each of
    which consumes the rest of the cluster as its own value, the same way
    a bare ``-m`` consumes a message) means ``-n`` -- ``--no-verify``'s own
    short form -- is one of the flags bundled in.

    A glued value defeats a check that requires the *whole* token to be
    bare letters: ``-nm'wip 1'`` tokenises to one token, ``-nmwip 1``
    (quotes stripped, content joined on), and the space and digit in there
    are not letters, so ``-anm'wip: 1'``, ``-nmwip:1`` and ``-qnm.`` all
    need to be read correctly too, not only a cluster made of nothing but
    letters. Reading the cluster letter by letter avoids that requirement:
    it stops at the first value-taking letter it finds, whatever glued
    value follows that letter.
    """
    for char in letters:
        if char.lower() == "n":
            return True
        if char in _COMMIT_VALUE_TAKING_LETTERS:
            return False
    return False


def _short_dash_token_denies_no_verify(token: str) -> bool:
    """Whether *token* is a single-dash (never ``--``) flag cluster that
    denies via :func:`_short_cluster_denies_no_verify`.

    Git's own argument parsing bundles short flags the same way whatever
    shell invoked it, so this reads a token that follows ``git commit`` the
    same whether the call came from Bash or PowerShell -- a PowerShell
    cmdlet's own multi-letter parameter (``-NoNewWindow``) is never one of
    these tokens in the first place, since it belongs to the wrapper
    running git (``Start-Process``), not to git itself, and command-position
    tracking (:func:`_git_token_at`) is what keeps such a wrapper's own
    arguments from being read as git's.
    """
    return (
        token.startswith("-")
        and not token.startswith("--")
        and _short_cluster_denies_no_verify(token[1:])
    )


#: git's own global options that consume a separate following token --
#: `-C <dir>`, `-c <key=val>`, and the long spellings when given as two
#: words rather than `--opt=value` (which is already one self-contained
#: token and needs no special handling). Needed to walk past them when
#: finding the actual subcommand; see :func:`_git_subcommand`. Without
#: `--config-env`/`--attr-source` listed here too, `git --config-env
#: user.name=HOME commit --no-verify` and `git --attr-source HEAD commit
#: --no-verify` both mis-walk, reading `user.name=HOME`/`HEAD` as the
#: subcommand and never reaching `commit` at all -- both take a separate
#: value the same way `-c`/`--git-dir` already do.
_GIT_GLOBAL_OPTS_WITH_SEPARATE_ARG: Final = (
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--attr-source",
)

#: git's own subcommands -- porcelain and the common plumbing an operator
#: or a script might actually type -- not exhaustive, but every subcommand
#: *not* in this set is read as a possible alias: `git ci --no-verify`,
#: where `alias.ci = commit`, skips a hook exactly the way `git commit
#: --no-verify` does once the alias expands, and nothing in the command
#: line itself says `ci` is not a real git verb.
#: A subcommand this floor does not recognise gets the same
#: `--no-verify`/bare-`-n` check `commit`/`push`/... already get
#: (:func:`_denies_no_verify`), rather than the benefit of the doubt --
#: greedy on purpose, the same trade-off the rest of this module's deny
#: side makes: a false positive on some obscure or very new git subcommand
#: this set has not caught up with costs a prompt, not a lockout.
_GIT_BUILTIN_SUBCOMMANDS: Final = frozenset(
    {
        "add",
        "am",
        "annotate",
        "apply",
        "archive",
        "bisect",
        "blame",
        "branch",
        "bundle",
        "cat-file",
        "check-attr",
        "check-ignore",
        "check-ref-format",
        "checkout",
        "cherry",
        "cherry-pick",
        "citool",
        "clean",
        "clone",
        "column",
        "commit",
        "commit-graph",
        "commit-tree",
        "config",
        "count-objects",
        "credential",
        "describe",
        "diff",
        "diff-files",
        "diff-index",
        "diff-tree",
        "difftool",
        "fast-export",
        "fast-import",
        "fetch",
        "filter-branch",
        "for-each-ref",
        "format-patch",
        "fsck",
        "gc",
        "grep",
        "gui",
        "hash-object",
        "help",
        "index-pack",
        "init",
        "instaweb",
        "lfs",
        "log",
        "ls-files",
        "ls-remote",
        "ls-tree",
        "maintenance",
        "merge",
        "merge-base",
        "merge-file",
        "merge-tree",
        "mergetool",
        "mktree",
        "mv",
        "name-rev",
        "notes",
        "pack-objects",
        "pack-refs",
        "prune",
        "pull",
        "push",
        "range-diff",
        "read-tree",
        "rebase",
        "reflog",
        "remote",
        "repack",
        "replace",
        "request-pull",
        "rerere",
        "reset",
        "restore",
        "rev-list",
        "rev-parse",
        "revert",
        "rm",
        "send-email",
        "shortlog",
        "show",
        "show-branch",
        "show-ref",
        "sparse-checkout",
        "stage",
        "stash",
        "status",
        "stripspace",
        "submodule",
        "subtree",
        "switch",
        "symbolic-ref",
        "tag",
        "unpack-objects",
        "update-index",
        "update-ref",
        "update-server-info",
        "var",
        "verify-commit",
        "verify-pack",
        "verify-tag",
        "version",
        "whatchanged",
        "worktree",
    }
)


def _program_basename(token: str) -> str:
    """*token* read as a program name: its directory stripped and a
    trailing ``.exe`` removed, lower-cased -- so ``git``, ``git.exe``,
    ``/usr/bin/git`` and a quoted ``"C:/Program Files/Git/cmd/git.exe"``
    (quotes already removed by the caller's own tokeniser) all read as the
    same program."""
    return os.path.basename(token.replace("\\", "/")).lower().removesuffix(".exe")


def _is_git_token(token: str) -> bool:
    return _program_basename(token) == "git"


#: Single words that hand control straight to the command that follows,
#: with no argument of their own that a later word could be mistaken for --
#: ``time``/``nohup``/``sudo``/``command``/``npx``/``uvx``/``nice``/``exec``/
#: ``env``/``builtin``/``eval`` each just run whatever comes next (an
#: ``env``/``exec`` flag taking its own value, or a leading ``NAME=value``
#: ``env`` assignment, is read by the very next step of the same walk --
#: see :func:`_advance_past_one_prefix_layer` -- rather than modelled here).
_TRANSPARENT_PREFIX_WORDS: Final = frozenset(
    {
        "time",
        "nohup",
        "sudo",
        "command",
        "npx",
        "uvx",
        "nice",
        "exec",
        "env",
        "builtin",
        "eval",
    }
)

#: Words that run the rest of the line but first consume one option of
#: their own with a value -- `timeout 60 <command>`.
_TRANSPARENT_PREFIX_WORDS_WITH_ARG: Final = frozenset({"timeout"})


def _skip_dash_prefixed(tokens: list[str], i: int) -> int:
    """*i*, advanced past every immediately-following token that starts
    with ``-`` -- a generic, conservative skip over a wrapper's own flags
    (``xargs -I{}``, ``uv run --no-project``) good enough to find where its
    command argument starts, without modelling each flag's own arity."""
    while i < len(tokens) and tokens[i].startswith("-"):
        i += 1
    return i


def _advance_past_one_prefix_layer(tokens: list[str], i: int) -> Optional[int]:
    """One step of :func:`_git_token_at`'s walk from *i*: past a leading
    ``NAME=value`` assignment, or a transparent prefix word and its own
    flags, to the position of the command it hands off to. ``None`` when
    *i* is not any of these, so the walk has reached the real program."""
    if i >= len(tokens):
        return None
    token = tokens[i]
    lowered = token.lower()
    if token in _GROUPING_KEYWORDS:
        return i + 1
    if _ASSIGNMENT_TOKEN.match(token):
        return i + 1
    if lowered in _TRANSPARENT_PREFIX_WORDS or lowered == "xargs":
        return _skip_dash_prefixed(tokens, i + 1)
    if lowered in _TRANSPARENT_PREFIX_WORDS_WITH_ARG:
        j = i + 1
        if j < len(tokens) and not tokens[j].startswith("-"):
            j += 1
        return _skip_dash_prefixed(tokens, j)
    if lowered == "uv" and i + 1 < len(tokens) and tokens[i + 1].lower() == "run":
        return _skip_dash_prefixed(tokens, i + 2)
    return None


def _bare_git_word(token: str) -> bool:
    """Whether *token* is exactly ``git``/``git.exe`` (any case), with no
    directory part at all. A path argument whose last component merely
    happens to be spelled that way (``vendor/git``, ``tests/git``,
    ``~/src/git``) always has a ``/`` or ``\\`` in it and never matches --
    unlike :func:`_is_git_token`, which strips a directory part off first
    and would wrongly match such a path too; this is the narrower check a
    scan that cannot confirm command position is safe to use anywhere."""
    lowered = token.lower()
    return lowered in ("git", "git.exe")


def _git_token_at(tokens: list[str]) -> Optional[int]:
    """The index of the token *tokens* actually runs as the ``git`` program,
    found only in *command position* -- ``tokens[0]``, or reached from
    there through nothing but a leading assignment or a transparent prefix
    word's own flags (:func:`_advance_past_one_prefix_layer`, looped for
    ``nohup env git ...``-style stacking) -- never by scanning every token
    for one that merely *names* git somewhere in its text.

    A path argument that happens to end in a component called ``git``
    (``vendor/git``, ``~/src/git``, ``tests/git`` in ``uv run pytest -n
    auto tests/git``) is not in command position and must not be read as
    if it invoked git at all -- the walk above stops the moment it reaches
    a word that is neither an assignment nor a recognised prefix, rather
    than falling through to a search that would find such a path anywhere
    in the rest of the line.

    ``find ... -exec git ... \\;`` is the one shape this does not reach by
    walking from position 0 at all (``find``'s own leading options vary too
    much to model here) -- checked separately: the token right after a
    literal ``-exec``/``-execdir``, wherever one appears, is also a
    candidate.

    A wrapper word this walk does not know by name (``strace``, ``runuser
    -u u --``, a package runner like ``pipx run``, ...) must not read as "no
    git here at all" either -- the line could still really invoke git right
    behind it. Once the bounded walk above stops making progress, this
    falls back to the one shape that is always safe to find anywhere,
    wrapper or no wrapper: the bare word ``git``/``git.exe`` itself, with no
    directory part at all (:func:`_bare_git_word`) -- never a path argument
    whose last component only happens to be spelled that way, which the
    basename check above already excludes from command position on
    purpose.
    """
    i = 0
    while True:
        if i < len(tokens) and _is_git_token(tokens[i]):
            return i
        nxt = _advance_past_one_prefix_layer(tokens, i)
        if nxt is None or nxt == i:
            break
        i = nxt
    for idx, tok in enumerate(tokens):
        if tok in ("-exec", "-execdir") and idx + 1 < len(tokens):
            if _is_git_token(tokens[idx + 1]):
                return idx + 1
    for idx, tok in enumerate(tokens):
        if _bare_git_word(tok):
            return idx
    return None


def _git_subcommand(tokens: list[str]) -> Optional[str]:
    """The git subcommand *tokens* actually invokes -- the first non-option
    token after ``git`` and git's own global options.

    DG-465 round 2: matching ``commit`` or ``-n`` anywhere in the segment
    denied ``git log --grep=commit -n 1``, an ordinary read-only log command
    that only happens to mention the word "commit" and take a `-n` count.
    Deny rules cannot be overridden, so a false positive here is not a
    prompt -- it is a lockout, and this is the fix: find the real
    subcommand rather than scanning the whole segment for the word.

    A git global option not in :data:`_GIT_GLOBAL_OPTS_WITH_SEPARATE_ARG`
    (``--no-pager``, or even a nonsense one) is assumed to take no separate
    argument and is skipped on its own -- greedy on purpose, same as the
    rest of this module: skipping too much costs a missed subcommand
    (silence), skipping too little costs a prompt.

    The program itself is found by basename (:func:`_is_git_token`), not by
    the literal text ``git``: ``git.exe``, ``/usr/bin/git`` and
    PowerShell's ``& git.exe ...`` all name the same binary.
    """
    idx = _git_token_at(tokens)
    if idx is None:
        return None
    i = idx + 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in _GIT_GLOBAL_OPTS_WITH_SEPARATE_ARG:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok
    return None


def _is_no_verify_long_flag(token: str) -> bool:
    """Whether *token* is ``--no-verify`` or an unambiguous prefix of it that
    the real git binary accepts (see :data:`_NO_VERIFY_SHORTEST_PREFIX`)."""
    lowered = token.lower()
    if len(lowered) < len(_NO_VERIFY_SHORTEST_PREFIX):
        return False
    return _NO_VERIFY_FULL.startswith(lowered)


def _start_process_argument_words(value: str) -> list[str]:
    """``-ArgumentList``'s own value split into the words it hands to the
    program it starts -- a comma-separated list of discrete arguments
    (``'commit','--no-verify'``) and a single space-separated string
    (``'commit --no-verify'``, passed through for the started program's
    own command-line parser to split) both."""
    value = value.strip()
    if "," in value:
        parts = [p.strip().strip("'\"") for p in value.split(",")]
        return [p for p in parts if p]
    return value.strip("'\"").split()


def _start_process_git_tokens(tokens: list[str]) -> Optional[list[str]]:
    """``git``'s own effective token list for a PowerShell ``Start-Process``/
    ``saps`` line starting git -- its ``-FilePath``/first positional
    argument, and whatever ``-ArgumentList``/the next positional argument
    names, the only parts of such a line actually passed to the program it
    starts. ``Start-Process``'s *own* other flags (``-NoNewWindow``,
    ``-Wait``, ...) are never part of that, and must not be read as if they
    were git's.

    ``None`` when *tokens* is not this shape at all, or does not start
    git -- the caller falls back to the tokens as given either way.
    """
    if not tokens or tokens[0].lower() not in ("start-process", "saps"):
        return None
    filepath: Optional[str] = None
    arglist_value: Optional[str] = None
    positionals: list[str] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        lowered = tok.lower()
        if lowered == "-filepath" and i + 1 < len(tokens):
            filepath = tokens[i + 1]
            i += 2
            continue
        if lowered == "-argumentlist" and i + 1 < len(tokens):
            arglist_value = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        positionals.append(tok)
        i += 1
    if filepath is None and positionals:
        filepath, *positionals = positionals
    if arglist_value is None and positionals:
        arglist_value = positionals[0]
    if filepath is None or not _is_git_token(filepath):
        return None
    args = _start_process_argument_words(arglist_value) if arglist_value else []
    return [filepath, *args]


def _denies_no_verify(segment: str, powershell: bool = False) -> bool:
    """``--no-verify`` (or its unambiguous prefix) on commit/push/merge/
    rebase/cherry-pick/am/revert, or `-n` -- alone or bundled into a short-
    flag cluster like ``-an``/``-nm``/``-anm`` -- on ``commit`` specifically,
    or either flag on a subcommand this floor does not recognise as one of
    git's own (see :data:`_GIT_BUILTIN_SUBCOMMANDS`) -- a possible alias,
    which might expand to ``commit`` and skip a hook exactly the way the
    real spelling does.

    Gated on the *actual* git subcommand (see :func:`_git_subcommand`), not
    on the word appearing anywhere in the segment -- `git tag -n`, `git
    branch -n` and `git log -n 3` all take a `-n` that has nothing to do
    with `--no-verify` and must stay undenied -- but only once the
    subcommand is a *recognised* git builtin; an alias this floor has never
    heard of gets no such benefit of the doubt. Tokenised the way a real
    shell would (:func:`_tokenize_shell_words`), so quoting any argument --
    including the word ``git`` itself -- changes nothing; the one value
    this must not read literally, a `-m` message, is excluded by position
    rather than by quoting (:func:`_tokens_eligible_for_flag_matching`), so
    `-m "x -n"` stays an ordinary commit either way.
    """
    tokens = _tokenize_shell_words(segment, powershell)
    if powershell:
        narrowed = _start_process_git_tokens(tokens)
        if narrowed is not None:
            tokens = narrowed
    subcommand = _git_subcommand(tokens)
    if subcommand is None:
        return False
    subcommand_lower = subcommand.lower()
    is_builtin = subcommand_lower in _GIT_BUILTIN_SUBCOMMANDS
    if is_builtin and subcommand_lower not in _HOOK_SKIPPING_SUBCOMMANDS:
        return False

    scan_tokens = _tokens_eligible_for_flag_matching(tokens)
    if any(_is_no_verify_long_flag(tok) for tok in scan_tokens):
        return True
    if is_builtin and subcommand_lower != "commit":
        return False
    return any(_short_dash_token_denies_no_verify(tok) for tok in scan_tokens)


def _denies_hooks_path_config(segment: str, powershell: bool = False) -> bool:
    """``git -c core.hooksPath=…`` or ``git config [--global] core.hooksPath``,
    or editing ``core.hooksPath`` out of ``.git/config`` directly -- a ``sed
    -i`` targeting the file never has to spell ``core.``, so a bare
    ``hooksPath`` is enough when the same segment targets ``.git/config``.

    DG-598: reading the setting (``git config --get core.hooksPath``, or
    the key alone) can skip nothing, and was most of the fence's measured
    false denials, so it passes; any form that writes, unsets or overrides
    the setting is still denied.
    """
    lowered = segment.lower()
    # A commit message (`-m "..."`) is text: naming the setting there sets
    # nothing. Unless it holds a command substitution, which runs even inside
    # double quotes (DG-598 adversarial review, round 4): then nothing is skipped.
    runs_code = "$(" in segment or "`" in segment
    outside_messages = (
        lowered
        if runs_code
        else " ".join(
            _tokens_eligible_for_flag_matching(
                _tokenize_shell_words(segment, powershell)
            )
        ).lower()
    )
    if "core.hookspath" in outside_messages and _has_word(segment, "git"):
        return not _reads_hooks_path_only(segment, powershell)
    return "hookspath" in lowered and bool(_GIT_CONFIG_FILE_PATTERN.search(segment))


#: ``git config`` options that only choose where or how to read.
_GIT_CONFIG_READ_OPTIONS: Final = frozenset(
    {
        "--get",
        "--get-all",
        "--show-origin",
        "--show-scope",
        "--global",
        "--local",
        "--system",
        "--worktree",
        "--null",
        "-z",
        "--includes",
        "--no-includes",
        "--type=path",
        "--path",
    }
)
_GIT_CONFIG_READ_SUBCOMMANDS: Final = frozenset({"get"})


def _reads_hooks_path_only(segment: str, powershell: bool = False) -> bool:
    """Whether *segment* is ``git config`` reading ``core.hooksPath`` and
    nothing else: no ``-c`` override, no value, no write option."""
    tokens = _tokenize_shell_words(segment, powershell)
    if _git_subcommand(tokens) != "config":
        return False
    git_at = _git_token_at(tokens)
    if git_at is None:
        return False
    config_at = tokens.index("config", git_at)
    if any(
        tok.lower().startswith("core.hookspath") for tok in tokens[git_at:config_at]
    ):
        return False
    args = tokens[config_at + 1 :]
    if args and args[0] in _GIT_CONFIG_READ_SUBCOMMANDS:
        args = args[1:]
    positional = [arg for arg in args if not arg.startswith("-")]
    options = [arg for arg in args if arg.startswith("-")]
    return (
        len(positional) == 1
        and positional[0].lower() == "core.hookspath"
        and all(option in _GIT_CONFIG_READ_OPTIONS for option in options)
    )


#: ``NAME=value`` on its own, for walking a word list and finding which of
#: them are assignments at all -- the same shape
#: :data:`core.hook_fences._ASSIGNMENT` matches, kept as its own constant
#: here since this module tokenises with its own quote-aware tokeniser
#: (:func:`_tokenize_shell_words`), not :mod:`core.hook_fences`'s.
_ASSIGNMENT_TOKEN: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

#: ``GIT_CONFIG_KEY_<n>``, git's own env-var escape hatch for setting an
#: arbitrary config value without ``-c`` -- paired with a same-numbered
#: ``GIT_CONFIG_VALUE_<n>`` that carries the value itself, so only the key
#: needs to name ``core.hooksPath`` for this to count.
_GIT_CONFIG_ENV_KEY: Final = re.compile(r"^git_config_key_\d+$")

#: ``GIT_CONFIG_GLOBAL``, which points git at a *different* global config
#: file altogether instead of the operator's own -- wherever that file's
#: ``core.hooksPath`` (or anything else in it) ends up pointing is never
#: read here; the redirection itself is the bypass.
_GIT_CONFIG_GLOBAL_VAR: Final = "git_config_global"


def _assignment_bypasses_hooks(token: str) -> bool:
    """Whether one ``NAME=value`` token sets a var that skips a hook or
    redirects git's own config: :data:`_HOOK_SKIPPING_ENV_VARS`
    (``SKIP``/``DRUNKEN_NO_REGISTERED_PROJECTS``), ``GIT_CONFIG_GLOBAL``, or
    ``GIT_CONFIG_KEY_<n>=core.hooksPath`` -- all compared case-insensitively,
    since Windows environment variable names are."""
    name, sep, value = token.partition("=")
    if not sep:
        return False
    lowered = name.lower()
    if lowered in (var.lower() for var in _HOOK_SKIPPING_ENV_VARS):
        return True
    if lowered == _GIT_CONFIG_GLOBAL_VAR:
        return True
    if not _GIT_CONFIG_ENV_KEY.match(lowered):
        return False
    return value.strip("'\"").lower() == "core.hookspath"


def _denies_env_skip(segment: str) -> bool:
    """A leading ``NAME=value`` assignment -- plain, or past ``env``/``uv
    run env`` and their own options (:func:`hook_fences.leading_assignments`
    walks exactly the shapes :func:`hook_fences._strip_prefixes` already
    does) -- that skips a hook or redirects git's own config
    (:func:`_assignment_bypasses_hooks`), on a segment that also runs
    ``git``."""
    if not _has_word(segment, "git"):
        return False
    tokens = _tokenize_shell_words(segment)
    assignments = hook_fences.leading_assignments(tokens)
    return any(_assignment_bypasses_hooks(tok) for tok in assignments)


def _alias_value_skips_hooks(value: str) -> bool:
    """Whether *value* -- the body of a ``git config alias.<name> <value>``
    definition, or of an inline ``-c alias.<name>=<value>`` -- itself skips
    a hook once the alias runs: ``--no-verify`` (or its unambiguous prefix)
    anywhere in it, or a bare ``-n``-bearing short cluster directly after
    ``commit``. A *simple* alias body (``commit --no-verify``)
    never contains the word ``git`` at all, so this reads it as its own
    small command line rather than reusing :func:`_git_subcommand`, which
    requires one."""
    tokens = _tokenize_shell_words(value)
    if any(_is_no_verify_long_flag(tok) for tok in tokens):
        return True
    for i, tok in enumerate(tokens):
        if tok.lower() != "commit":
            continue
        rest = tokens[i + 1 :]
        if any(_is_no_verify_long_flag(t) for t in rest):
            return True
        if any(_short_dash_token_denies_no_verify(t) for t in rest):
            return True
    return False


def _denies_git_config_alias_definition(segment: str, powershell: bool = False) -> bool:
    """``git config alias.<name> <value>``, where *value* itself skips a
    hook -- ``git config alias.ci 'commit --no-verify'`` never reaches
    :func:`_denies_no_verify` at all, since nothing in this segment invokes
    the alias yet."""
    tokens = _tokenize_shell_words(segment, powershell)
    if _git_subcommand(tokens) != "config":
        return False
    git_at = _git_token_at(tokens)
    if git_at is None:
        return False
    try:
        config_at = tokens.index("config", git_at)
    except ValueError:
        return False
    args = [tok for tok in tokens[config_at + 1 :] if not tok.startswith("-")]
    if len(args) < 2 or not args[0].lower().startswith("alias."):
        return False
    return _alias_value_skips_hooks(args[1])


def _dash_c_alias_assignments(tokens: list[str]) -> list[tuple[str, str]]:
    """Every ``(name, value)`` an inline ``-c alias.<name>=<value>`` sets
    among *tokens* (starting from ``git``) -- the two-word form (``-c
    alias.ci=...``) and the glued form (``-calias.ci=...``) both, and every
    one of them, not only the first: ``git -c alias.x=status -c
    alias.ci='commit --no-verify' ci`` defines two aliases on the same
    command line, and the second, not the first, is the one actually
    invoked."""
    found: list[tuple[str, str]] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "-c" and i + 1 < len(tokens):
            name, sep, value = tokens[i + 1].partition("=")
            if sep and name.lower().startswith("alias."):
                found.append((name[len("alias.") :].lower(), value))
            i += 2
            continue
        if tok.startswith("-c") and len(tok) > 2:
            name, sep, value = tok[2:].partition("=")
            if sep and name.lower().startswith("alias."):
                found.append((name[len("alias.") :].lower(), value))
            i += 1
            continue
        if tok in _GIT_GLOBAL_OPTS_WITH_SEPARATE_ARG:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        break
    return found


def _denies_inline_alias_bypass(segment: str, powershell: bool = False) -> bool:
    """``git -c alias.<name>=<value> ...``, where *value* itself skips a
    hook -- denied whether or not the same command line also invokes the
    alias it just defined, and whichever ``-c alias....`` assignment on the
    line is the one that skips a hook, not only the first."""
    tokens = _tokenize_shell_words(segment, powershell)
    git_at = _git_token_at(tokens)
    if git_at is None:
        return False
    assignments = _dash_c_alias_assignments(tokens[git_at:])
    return any(_alias_value_skips_hooks(value) for _name, value in assignments)


def _config_env_alias_assignments(tokens: list[str]) -> list[tuple[str, str]]:
    """Every ``(name, envvar)`` an inline ``--config-env[=]alias.<name>=
    <ENVVAR>`` names among *tokens* (starting from ``git``) -- the two-word
    form (``--config-env alias.ci=X``) and the glued one
    (``--config-env=alias.ci=X``) both, and every one of them, not only the
    first."""
    found: list[tuple[str, str]] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        value: Optional[str] = None
        consumed = 1
        if tok == "--config-env" and i + 1 < len(tokens):
            value = tokens[i + 1]
            consumed = 2
        elif tok.startswith("--config-env="):
            value = tok[len("--config-env=") :]
        if value is not None:
            name, sep, envvar = value.partition("=")
            if sep and name.lower().startswith("alias."):
                found.append((name[len("alias.") :].lower(), envvar))
            i += consumed
            continue
        if tok in _GIT_GLOBAL_OPTS_WITH_SEPARATE_ARG:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        break
    return found


def _denies_config_env_alias_bypass(segment: str, powershell: bool = False) -> bool:
    """``X='commit --no-verify' git --config-env=alias.ci=X ci``:
    ``--config-env`` sets a config key -- here, ``alias.ci`` -- from the
    *environment variable* it names, rather than
    from a value given directly on the command line, so the bypass text
    never appears as a literal argument to ``ci`` at all. Resolved by
    reading the same environment variable's value off a leading assignment
    in this same segment (:func:`hook_fences.leading_assignments`) and
    checking *that* the way :func:`_alias_value_skips_hooks` already checks
    an ordinary alias body -- for every ``--config-env`` assignment on the
    line, not only the first."""
    tokens = _tokenize_shell_words(segment, powershell)
    git_at = _git_token_at(tokens)
    if git_at is None:
        return False
    assignments = _config_env_alias_assignments(tokens[git_at:])
    if not assignments:
        return False
    leading = hook_fences.leading_assignments(tokens[:git_at])
    for _name, envvar in assignments:
        for tok in leading:
            var_name, sep, value = tok.partition("=")
            if sep and var_name == envvar and _alias_value_skips_hooks(value):
                return True
    return False


def _denies_alias_bypass(segment: str, powershell: bool = False) -> bool:
    """Any shape of a git alias defined to itself skip a hook:
    :func:`_denies_git_config_alias_definition`,
    :func:`_denies_inline_alias_bypass` or
    :func:`_denies_config_env_alias_bypass`."""
    return (
        _denies_git_config_alias_definition(segment, powershell)
        or _denies_inline_alias_bypass(segment, powershell)
        or _denies_config_env_alias_bypass(segment, powershell)
    )


#: ``pre-commit``'s own options that take a separate value -- walked past
#: when finding its first positional argument, the same way
#: :func:`_git_subcommand` walks past git's own global options.
_PRECOMMIT_OPTIONS_WITH_VALUE: Final = frozenset({"-c", "--config", "--color"})


def _precommit_subcommand_at(tokens: list[str], i: int) -> Optional[str]:
    """The subcommand pre-commit would read if its own program -- ``pre-
    commit``/``pre_commit``, or ``python -m pre_commit`` -- started at
    *i* in *tokens*: the first positional word after it and its own
    options, walked the way pre-commit's own argument parser would
    (:data:`_PRECOMMIT_OPTIONS_WITH_VALUE`). ``None`` when *i* is not one
    of those program spellings at all, or when none follows."""
    n = len(tokens)
    program = os.path.basename(tokens[i].replace("\\", "/")).lower()
    program = program.removesuffix(".exe")
    if program in ("pre-commit", "pre_commit"):
        start = i + 1
    elif re.match(r"^(python[0-9.]*|py)$", program) and i + 1 < n:
        nxt = tokens[i + 1]
        if nxt == "-m" and i + 2 < n and tokens[i + 2] in ("pre_commit", "pre-commit"):
            start = i + 3
        elif (
            nxt.startswith("-m")
            and len(nxt) > 2
            and nxt[2:] in ("pre_commit", "pre-commit")
        ):
            start = i + 2
        else:
            return None
    else:
        return None
    j = start
    while j < n:
        tok = tokens[j]
        if tok in _PRECOMMIT_OPTIONS_WITH_VALUE:
            j += 2
            continue
        if tok.startswith("-"):
            j += 1
            continue
        return tok.lower()
    return None


def _rewrapped_whitespace_tokens(
    tokens: list[str], powershell: bool, depth: int = 2
) -> list[str]:
    """Every extra token found by re-tokenizing an argument that itself
    contains whitespace, down to *depth* levels -- the shape a whole
    command line takes once it is handed, quoted, to a runner this floor
    does not unwrap by name (``su -c 'pre-commit uninstall'`` tokenizes to
    a single argument, ``pre-commit uninstall``, that reads as one word
    to the outer line's own tokenizer and needs tokenizing again, on its
    own, to be read as two). A token that fails to tokenize on its own
    (an unbalanced quote that is only valid as part of the outer line) is
    skipped rather than raising."""
    discovered: list[str] = []
    pending = [tok for tok in tokens if " " in tok or "\t" in tok]
    for _ in range(depth):
        if not pending:
            break
        next_pending: list[str] = []
        for arg in pending:
            try:
                sub = _tokenize_shell_words(arg, powershell)
            except ValueError:
                continue
            discovered.extend(sub)
            next_pending.extend(
                tok for tok in sub if tok != arg and (" " in tok or "\t" in tok)
            )
        pending = next_pending
    return discovered


def _denies_precommit_uninstall(segment: str, powershell: bool = False) -> bool:
    """``pre-commit uninstall``, or ``python -m pre_commit uninstall``,
    however it is reached.

    Matching the literal text ``pre-commit uninstall`` against the raw,
    unquoted segment would miss a quoted argument (``pre-commit
    'uninstall'``), a backslash-split one (``pre-commit unins\\tall``, a
    literal backslash-t, not a tab -- outside quotes that is just the
    letter ``t`` with the backslash dropped, the same rule
    :func:`_tokenize_shell_words` already applies) and an intervening
    option with its own value (``pre-commit --color never uninstall``),
    none of which contain that exact substring.

    A package name passed as the *value* of an earlier wrapper's own flag
    reads exactly like the real program otherwise: ``uvx --from pre-commit
    pre-commit uninstall``, ``uv run --with pre-commit pre-commit
    uninstall``, ``uv tool run --from pre-commit pre-commit uninstall``,
    ``pipx run --spec pre-commit pre-commit uninstall`` and ``npx -p
    pre-commit pre-commit uninstall`` each name ``pre-commit`` twice -- once
    as the value a flag takes, once as the program actually run -- so every
    position in the line where a pre-commit program spelling appears is
    tried as a possible starting point, and this denies if *any* of them
    reaches ``uninstall``, not only the first.

    A whole command line can also be handed, quoted, to a runner this
    floor does not unwrap by name (``su -c 'pre-commit uninstall'``,
    ``ssh host 'pre-commit uninstall'``, ``watch 'pre-commit
    uninstall'``) -- one argument to the outer line's own tokenizer,
    never matching any of the spellings above on its own. Read
    unconditionally rather than gated on which program sits in command
    position (a gate like that is itself a way for an unmodelled runner
    to slip past): every argument containing whitespace is tokenized
    again (:func:`_rewrapped_whitespace_tokens`) and checked the same
    way, regardless of what the segment's own command position names.
    """
    tokens = _tokenize_shell_words(segment, powershell)
    if any(
        _precommit_subcommand_at(tokens, i) == "uninstall" for i in range(len(tokens))
    ):
        return True
    extra = _rewrapped_whitespace_tokens(tokens, powershell)
    return any(
        _precommit_subcommand_at(extra, i) == "uninstall" for i in range(len(extra))
    )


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


#: ``export``, and bash's own ``declare``/``typeset`` with a flag cluster
#: that includes ``-x`` ("mark for export") -- the three ways a later, bare
#: assignment segment's variable outlives the `;` that follows it, rather
#: than applying only to the one command that shares its segment.
#: `export SKIP=ruff; git commit` is two segments once
#: `segments_with_leading_operator` sees the `;` -- the assignment outlives
#: it in a real shell, so this is tracked across segments rather than
#: within one, the same as it already was for plain ``export``.
_EXPORT_LIKE_PROGRAMS: Final = frozenset({"export", "declare", "typeset"})

#: A short-flag cluster that includes `x` -- `declare`/`typeset`'s own
#: "export" flag, possibly bundled with others (`-gx`, `-xg`). Without one,
#: `declare SKIP=ruff` is a local shell variable, not exported, and must
#: stay undenied.
_DECLARE_EXPORT_CLUSTER: Final = re.compile(r"^-[A-Za-z]*x[A-Za-z]*$")

#: `set -a` / `set -o allexport` -- every plain assignment from here on,
#: with no `export` keyword at all, is auto-exported until a matching
#: `set +a` / `set +o allexport` turns it back off. `set -a; SKIP=ruff;
#: git commit` is three segments, none of which says `export`, yet the
#: assignment is exported all the same.
_SET_ALLEXPORT_ON: Final = re.compile(
    r"^set\s+(?:-a\b|-o\s+allexport\b)", re.IGNORECASE
)
_SET_ALLEXPORT_OFF: Final = re.compile(
    r"^set\s+(?:\+a\b|\+o\s+allexport\b)", re.IGNORECASE
)

#: Inert grouping or control-flow syntax that can lead a segment without
#: changing what runs inside it -- a brace *group* (`{ ... ; }`, same
#: shell, no fork), a subshell (`( ... )`), or `then`/`do` from an
#: `if`/`while`/`for` this floor does not otherwise model the structure of:
#: stripped before reading the leading word so `{ export SKIP=ruff; }`,
#: `if ...; then export SKIP=ruff; fi` and
#: `(export SKIP=ruff; ...)` all still read as `export ...`, the word this
#: check is looking for. A subshell's own export does not really outlive
#: it in a real shell the way a brace group's does -- treating the two the
#: same here is deliberately over-inclusive, like every state this module
#: already carries across segments (the module docstring's own note on
#: `export` outliving the `;` that follows it): a false positive costs a
#: prompt, a false negative costs the floor.
_GROUPING_KEYWORDS: Final = frozenset(
    {"{", "(", "then", "do", "!", "else", "elif", "coproc"}
)


def _strip_leading_grouping_keywords(tokens: list[str]) -> list[str]:
    while tokens and tokens[0] in _GROUPING_KEYWORDS:
        tokens = tokens[1:]
    return tokens


def _bare_name_bypasses_hooks(token: str) -> bool:
    """Whether a *bare* name (no ``=``) exported on its own --
    ``export SKIP`` after an earlier, plain ``SKIP=ruff`` -- is one of
    :data:`_HOOK_SKIPPING_ENV_VARS`. Compared case-insensitively, same as
    :func:`_assignment_bypasses_hooks`: the mere act of exporting one of
    these names is the bypass, whatever it was last set to, so no value
    needs tracing back to an earlier segment."""
    return token.lower() in (var.lower() for var in _HOOK_SKIPPING_ENV_VARS)


def _export_candidate_bypasses_hooks(token: str) -> bool:
    """:func:`_assignment_bypasses_hooks` for a ``NAME=value`` token,
    :func:`_bare_name_bypasses_hooks` for a bare ``NAME`` -- the two shapes
    :func:`_segment_exported_assignments` can hand back."""
    if "=" in token:
        return _assignment_bypasses_hooks(token)
    return _bare_name_bypasses_hooks(token)


def _update_export_tracking(
    stripped: str,
    exported_skip_var: bool,
    auto_export: bool,
    powershell: bool = False,
) -> tuple[bool, bool]:
    """The next ``(exported_skip_var, auto_export)`` state for one segment
    *stripped* -- split out of :func:`_bypasses_hook_floor_bash` to keep
    that function's own branching under the project's complexity limit.
    ``export``/``declare -x``/
    ``typeset -x`` (whatever assignment or bare name they carry, not only
    one that leads immediately, so ``export A=1 SKIP=ruff`` and
    ``export SKIP`` after an earlier ``SKIP=ruff`` are both read the same as
    ``export SKIP=ruff``), or a bare assignment while ``set -a``'s
    auto-export is in effect, each turn *exported_skip_var* on for the rest
    of the scan; it is never turned back off, the same as the single flag
    this replaced."""
    tokens = _tokenize_shell_words(stripped, powershell)
    exported_now = _segment_exported_assignments(tokens)
    if exported_now:
        if any(_export_candidate_bypasses_hooks(tok) for tok in exported_now):
            exported_skip_var = True
    elif (
        auto_export
        and tokens
        and all(_ASSIGNMENT_TOKEN.match(tok) for tok in tokens)
        and any(_assignment_bypasses_hooks(tok) for tok in tokens)
    ):
        exported_skip_var = True
    if _SET_ALLEXPORT_ON.match(stripped):
        auto_export = True
    elif _SET_ALLEXPORT_OFF.match(stripped):
        auto_export = False
    return exported_skip_var, auto_export


def _segment_exported_assignments(tokens: list[str]) -> list[str]:
    """The ``NAME=value`` and bare-``NAME`` tokens *tokens* (an already-
    tokenised segment, leading grouping syntax stripped) exports, if its
    leading word is ``export``, or
    ``declare``/``typeset`` with an ``-x``-bearing flag cluster -- ``[]``
    otherwise, including for a plain ``declare SKIP=ruff`` (no ``-x``: a
    local variable, not exported)."""
    tokens = _strip_leading_grouping_keywords(tokens)
    if not tokens:
        return []
    program = tokens[0].lower()
    if program not in _EXPORT_LIKE_PROGRAMS:
        return []
    rest = tokens[1:]
    if program in ("declare", "typeset") and not any(
        tok.startswith("-") and _DECLARE_EXPORT_CLUSTER.match(tok) for tok in rest
    ):
        return []
    return [tok for tok in rest if not tok.startswith("-")]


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


def _resolved_dirs_for_command(command: str, cwd: str) -> frozenset[str]:
    """:func:`_resolve_dynamic_hooks_dirs` for *cwd*, but only when *command*
    could plausibly need it (:func:`_might_reference_protected_dir`) and a
    *cwd* is actually known -- split out of :func:`_bypasses_hook_floor_bash`
    purely to keep that function's own branching under the project's
    complexity limit."""
    if cwd and _might_reference_protected_dir(command):
        return _resolve_dynamic_hooks_dirs(cwd)
    return frozenset()


def _bypasses_hook_floor_bash(command: str, cwd: str, powershell: bool = False) -> bool:
    """Scan every segment a Bash -- or a wrapper's own inner body, bash or
    PowerShell -- call will actually run.

    :func:`~core.permission_rules.segments_with_leading_operator` is
    quote-aware and splits on ``&&``, ``;``, ``|``, ``(``/``)`` and command
    substitution, same as :func:`~core.permission_rules.is_denied` relies on
    -- so a bypass hidden after an operator or inside a subshell is scanned
    the same as one typed on its own. DG-474: this used to be a second copy
    of that same scan, kept here only because this check needs the operator
    that joined each segment and the shared module's public shape used to
    throw it away -- the operator now rides along in the one, shared
    function instead of a second implementation of the scan itself.

    Three kinds of state are carried *across* segments rather than found in
    one, each scoped no wider than the real shell semantics it is standing
    in for:

    - An ``export`` outlives the `;` that follows it (unscoped -- a real
      shell carries it for the rest of the session, not just one segment).
    - A `cd` (or `pushd`/`popd`/`Set-Location`/`sl`/`chdir` -- DG-476 round 2;
      see :data:`_DIR_CHANGING_COMMANDS`) into the hooks dir changes the
      working directory for every later segment *until the next one of
      those* -- so `cwd_is_hooks_dir` is reset, not just set, by any of them
      that does not itself land back in the hooks dir (DG-465 round 3: it
      previously was never reset, so `cd .git/hooks && cd .. && mv a b` --
      which never touches the hooks dir at all -- was wrongly denied).
    - A hooks-dir path echoed into a pipe only reaches the *next* segment,
      not every later one -- `echo .git/hooks | xargs rm -rf` is a real
      bypass, but `cat .git/hooks/pre-commit; find . | xargs mv x y` is an
      unrelated read followed by an unrelated pipe, and round 3's first
      version denied it anyway because the flag was never scoped to the
      `|` that actually carries the value forward.

    A true variable indirection (``H=.git/hooks; mv $H /tmp/``) is not
    attempted here -- see the PR body's out-of-scope list.

    *cwd* is the real working directory the call would run in (the hook
    event's own ``cwd``, or ``""`` when the caller does not know one) --
    resolved to the repository's actual hooks dir(s) at most once per call
    (DG-482), and only when :func:`_might_reference_protected_dir` finds a
    path-like token in *command* at all, so the git subprocess is skipped
    entirely for the ordinary commands that could never need it.
    """
    resolved_dirs = _resolved_dirs_for_command(command, cwd)
    segment_pairs = pr.segments_with_leading_operator(command) or [("", command)]
    exported_skip_var = False
    auto_export = False
    cwd_is_hooks_dir = False
    pending_hooks_path = False
    for operator, segment in segment_pairs:
        stripped = segment.strip()
        piped_from_hooks_path = pending_hooks_path and operator == "|"
        pending_hooks_path = False

        # DG-476 round 3 (adversarial): `(cd .git/hooks && ls)` is a real
        # subshell -- a child process with its own copy of cwd -- so cwd
        # reverts the moment it closes, before whatever comes next even
        # runs. `)` only ever reaches here as (part of) the *leading*
        # operator of the segment right after it (DG-476 round 3's other
        # fix, in permission_rules._push_or_merge_operator, is what keeps a
        # `)` that abuts another operator from being silently dropped
        # before it gets here at all) -- so finding one anywhere in
        # *operator* means this segment is outside that subshell, and
        # `cwd_is_hooks_dir` must not still answer for what happened inside
        # it.
        if ")" in operator:
            cwd_is_hooks_dir = False

        # `export`/`declare -x`/`typeset -x`, or `set -a`'s
        # auto-export -- see :func:`_update_export_tracking`.
        exported_skip_var, auto_export = _update_export_tracking(
            stripped, exported_skip_var, auto_export, powershell
        )

        if (
            _denies_no_verify(segment, powershell)
            or _denies_hooks_path_config(segment, powershell)
            or _denies_env_skip(segment)
            or (exported_skip_var and _has_word(segment, "git"))
            or _denies_precommit_uninstall(segment, powershell)
            or _denies_alias_bypass(segment, powershell)
            or _denies_hooks_dir_mutation(segment, resolved_dirs, cwd)
        ):
            return True
        if cwd_is_hooks_dir and _denies_write_while_in_hooks_dir(segment):
            return True
        if (
            piped_from_hooks_path
            and _has_word(segment, "xargs")
            and any(_has_word(segment, verb) for verb in _HOOKS_DIR_MUTATING_VERBS)
        ):
            return True

        leading_tokens = _split_cd_arguments(stripped)
        # `{ cd .git/hooks; ... ; }` is a brace *group*, not a subshell --
        # it runs in this same shell, so a leading `{` is inert grouping
        # syntax around the command, not part of its name. Skipped here so
        # `cd` is still the word this check sees, the same as it would be
        # without the group at all.
        if leading_tokens and leading_tokens[0] == "{":
            leading_tokens = leading_tokens[1:]
        leading_word = leading_tokens[0].lower() if leading_tokens else ""
        if leading_word in _DIR_CHANGING_COMMANDS:
            cwd_is_hooks_dir = leading_word not in _DIR_RESTORING_COMMANDS and (
                _targets_hooks_dir(leading_tokens[1:], resolved_dirs, cwd)
            )
        if _mentions_hooks_dir_anywhere_in_segment(segment, resolved_dirs, cwd):
            pending_hooks_path = True
    return False


def _bypasses_hook_floor_edit(tool_input: dict[str, Any], cwd: str) -> bool:
    """A Write/Edit/MultiEdit/NotebookEdit call targeting `.git/hooks` (or
    the worktrees shape, or a resolved `core.hooksPath` directory, DG-482)."""
    paths = [
        tool_input[key] for key in pr.PATH_KEYS if isinstance(tool_input.get(key), str)
    ]
    if any(_HOOKS_DIR_PATTERN.search(p) for p in paths):
        return True
    if (
        not paths
        or not cwd
        or not any(_might_reference_protected_dir(p) for p in paths)
    ):
        return False
    resolved_dirs = _resolve_dynamic_hooks_dirs(cwd)
    return any(_mentions_resolved_dir([p], resolved_dirs, cwd) for p in paths)


def _denies_floor_fences(segment: str, powershell: bool = False) -> bool:
    """The fences that read one already-unwrapped segment entirely on its
    own, with no cross-segment state: ``--no-verify``, ``SKIP=``/
    ``DRUNKEN_NO_REGISTERED_PROJECTS=``/``GIT_CONFIG_*``, ``pre-commit
    uninstall``, the ``core.hooksPath`` config check, and a bypass alias
    definition.

    Run over every segment :func:`hook_fences._segments` finds, wrapper or
    no wrapper, so a bypass hidden inside ``eval``, ``xargs``, ``bash
    -c``/``-lc``, ``sh -c``, ``cmd /c``, ``powershell -Command``, a pipe
    into a bare shell or ``xargs``, or a ``$'...'``-quoted flag is read the
    same as one typed on its own. Deliberately narrower than
    :func:`_bypasses_hook_floor_bash`'s own per-segment check list: the
    hooks-dir-mutation and cwd-tracking checks need state this generic,
    wrapper-unwrapping scan does not carry (see the PR body's out-of-scope
    list), so they stay on the direct, top-level scan only.
    """
    return (
        _denies_no_verify(segment, powershell)
        or _denies_env_skip(segment)
        or _denies_precommit_uninstall(segment, powershell)
        or _denies_hooks_path_config(segment, powershell)
        or _denies_alias_bypass(segment, powershell)
    )


def _bypasses_hook_floor_via_wrappers(command: str, powershell: bool) -> bool:
    """Whether any command *command* runs, the ones inside a wrapper
    included (:func:`hook_fences.segments`, which unions the raw text and
    its ANSI-C-decoded form itself), crosses one of
    :func:`_denies_floor_fences`."""
    return any(
        _denies_floor_fences(segment, powershell)
        for _operator, segment, _words in hook_fences.segments(command, powershell)
    )


def _bypasses_hook_floor_via_inner_lines(
    command: str, powershell: bool, cwd: str
) -> bool:
    """The *full* bash-shaped check (:func:`_bypasses_hook_floor_bash`,
    cross-segment export/``declare -x``/``set -a`` tracking included), run
    once per line :func:`hook_fences.inner_lines` finds -- the top-level
    text and every wrapper's own inner body, each on its own.

    :func:`_bypasses_hook_floor_via_wrappers` above already runs the
    *stateless* :func:`_denies_floor_fences` over every wrapper-unwrapped
    segment, but a segment on its own cannot carry the export-tracking
    state a wrapper's inner body needs: ``bash -c 'export SKIP=ruff; git
    commit -m x'`` is two segments once its inner body is itself split on
    the ``;``, and ``export SKIP=ruff`` alone says nothing about ``git``.
    Running the whole per-line state machine here, once per line, reads
    that inner body exactly the way it would read a top-level command.
    """
    return any(
        _bypasses_hook_floor_bash(line, cwd, powershell)
        for line in hook_fences.inner_lines(command, powershell)
    )


def _bypasses_hook_floor(
    tool_name: str, tool_input: dict[str, Any], cwd: str
) -> Optional[str]:
    """DG-465, the floor's third rule: the shapes that disable a hook rather
    than going around it honestly. Hardcoded here, not read from
    ``settings.json`` -- a settings rule matches a command by prefix and
    cannot see a flag mid-command, which is exactly the shape every one of
    these takes.

    Returns the specific deny reason, or ``None`` when nothing here fires --
    almost always :data:`HOOK_FLOOR_BYPASS`, except for the one case that is
    not actually a finding of "this skips a hook": a command this floor gave
    up unwrapping before reaching its innermost layer, which gets its own,
    narrower :data:`UNWRAP_BUDGET_EXCEEDED` instead, since the floor has no
    opinion on what it never finished reading.

    Reads ``Bash`` and ``PowerShell`` the same way: :data:`hook_fences.
    SHELL_TOOLS` is the one list of tools whose ``command`` this floor
    reads, and the text-based checks below do not care which shell
    actually runs it.

    ANSI-C ``$'...'`` decoding is read by :func:`hook_fences.inner_lines`/
    :func:`hook_fences.segments` themselves, each unioning the raw text
    with its decoded form and bash-only (never for PowerShell, where
    ``$'`` means nothing) -- :func:`_command_names_hooks_dir_as_target`,
    the one check here that does not go through either of those, does its
    own raw-and-decoded check instead, below.

    A command nested behind enough wrapper layers to run past
    :func:`hook_fences.unwrap_budget_exceeded`'s own ceiling is denied
    outright, checked first: the two checks below only ever see as much of
    such a command as the ceiling let them unwrap, and a partial read that
    found nothing denying is not the same thing as a command that denies
    nothing.

    :mod:`core.hook_floor_original_checks` runs first and unconditionally,
    on the same command text, for Bash and PowerShell alike. Its four
    checks are plain text/regex matches, with no notion of which program is
    "in command position" and no allow-listed reader to trust -- so no
    wrapper this file's own, more position-aware logic does not model can
    make them miss anything they used to catch. Everything from here down
    only ever adds a denial on top of that; it never removes one.
    """
    if tool_name in hook_fences.SHELL_TOOLS:
        powershell = tool_name == "PowerShell"
        raw = str(tool_input.get("command", ""))
        if powershell:
            raw = hook_fences.normalize_powershell_env_assignments(raw)
        # DG-598: heredoc text (a commit message, a PR body, a file being
        # written) is data, not a command; a heredoc fed to a shell is kept.
        command = hook_fences.without_heredoc_bodies(raw, powershell=powershell)
        if hook_floor_original_checks.denies_by_original_checks(command):
            return HOOK_FLOOR_BYPASS
        if hook_fences.unwrap_budget_exceeded(command, powershell):
            return UNWRAP_BUDGET_EXCEEDED
        if _bypasses_hook_floor_via_wrappers(
            command, powershell
        ) or _bypasses_hook_floor_via_inner_lines(command, powershell, cwd):
            return HOOK_FLOOR_BYPASS
        if _command_names_hooks_dir_as_target(command):
            return HOOK_FLOOR_BYPASS
        if _bypasses_hook_floor_via_ansi_c_decode(raw, command, powershell):
            return HOOK_FLOOR_BYPASS
        return None
    if pr.canonical_tool(tool_name) == pr.EDIT_TOOL_CANONICAL:
        if _bypasses_hook_floor_edit(tool_input, cwd):
            return HOOK_FLOOR_BYPASS
        return None
    return None


def _bypasses_hook_floor_via_ansi_c_decode(
    raw: str, command: str, powershell: bool
) -> bool:
    """Whether decoding *raw*'s own ANSI-C ``$'...'`` quoting (bash only --
    PowerShell gives ``$'`` no special meaning) reveals a hooks-dir target
    that the already-decoded *command* did not already carry literally."""
    if powershell:
        return False
    decoded_raw = hook_fences.decode_ansi_c_quotes(raw)
    if decoded_raw == raw:
        return False
    decoded = hook_fences.without_heredoc_bodies(decoded_raw, powershell=False)
    return decoded != command and _command_names_hooks_dir_as_target(decoded)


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
    hook_floor_bypass_reason = _bypasses_hook_floor(tool_name, tool_input, cwd)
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
