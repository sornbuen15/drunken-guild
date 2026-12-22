"""DG-465: the one fence that is not a deny rule -- git hooks are not skipped
or disabled, from the ``Bash`` tool or the ``PowerShell`` one, typed directly
or hidden behind a wrapper.

Every shape this floor recognises: ``--no-verify`` (and its unambiguous
prefix) on commit/push/merge/rebase/cherry-pick/am/revert, a bare ``-n`` on
commit, ``SKIP=``/``DRUNKEN_NO_REGISTERED_PROJECTS=`` on a git command
(plainly, exported, or auto-exported by ``set -a``), ``git config
core.hooksPath`` read, written or edited directly in ``.git/config``, a git
alias defined to itself skip a hook (``git config alias.…``, inline ``-c
alias.…=``, or ``--config-env``), ``pre-commit uninstall`` however it is
reached, and a write, redirect or mutating verb that targets the hooks
directory itself (:mod:`core.hooks_dir` owns what that directory *is* and how
it is resolved; this module only asks it whether a given command touches it).
:func:`_bypasses_hook_floor` is the single entry point :mod:`core.hook` calls;
everything else here is read by it, directly or through one of the
``_bypasses_hook_floor_*`` helpers.
"""

from __future__ import annotations

import os
import re
from typing import Any, Final, Optional

from . import hook_fences, hook_floor_original_checks, hooks_dir
from . import permission_rules as pr

#: The same text as :data:`core.hook.HOOK_FLOOR_BYPASS` -- :func:`_bypasses_hook_floor`
#: is the one place that decides between this and :data:`UNWRAP_BUDGET_EXCEEDED`, and
#: :mod:`core.hook` also returns this literal text on its own (unwrap-depth-independent)
#: path, so a shared import would run in a circle: :mod:`core.hook` already imports this
#: module for :func:`_bypasses_hook_floor` itself. Kept identical by hand; a change to one
#: without the other changes what a caller sees for the same denial.
HOOK_FLOOR_BYPASS = (
    "Blocked by the hook floor itself, not by a settings.json rule: this call "
    "would skip or disable the git hooks (--no-verify, SKIP=, core.hooksPath, "
    "pre-commit uninstall, or removing/editing .git/hooks). Nothing overrides "
    "this one — raise it with the Boss directly if it genuinely needs to happen."
)

#: The same text as :data:`core.hook.UNWRAP_BUDGET_EXCEEDED` -- see the note on
#: :data:`HOOK_FLOOR_BYPASS` above; :mod:`core.hook` needs its own copy of this one too,
#: for the wrapper-depth check in :func:`core.hook._decide_other_readings`.
UNWRAP_BUDGET_EXCEEDED = (
    "Blocked by the hook floor itself, not by a settings.json rule: this "
    "command is nested behind more wrapper layers than the floor unwraps "
    "before giving up, so its innermost command was never actually read. "
    "Nothing overrides this one — raise it with the Boss directly if it "
    "genuinely needs this many layers, or rewrite it with fewer."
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

#: Env vars that make `pre-commit` or the registry guard stand aside for one
#: invocation. Matched only when a `git` command rides along in the same
#: shell segment -- see the module docstring on why that scope is the point.
#: Compared case-insensitively: Windows environment variable names are
#: case-insensitive, so `skip=x` disables the same hook `SKIP=x` does there.
_HOOK_SKIPPING_ENV_VARS: Final = ("SKIP", "DRUNKEN_NO_REGISTERED_PROJECTS")

#: `.git/config` (or `.git\config`), any case -- where `core.hooksPath` is
#: actually stored, so an in-place edit of the file is the same bypass as
#: `git config core.hooksPath` without ever naming git.
_GIT_CONFIG_FILE_PATTERN: Final = re.compile(r"\.git[\\/]+config", re.IGNORECASE)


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
    if "core.hookspath" in outside_messages and hooks_dir._has_word(segment, "git"):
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
    if not hooks_dir._has_word(segment, "git"):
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


def _resolved_dirs_for_command(command: str, cwd: str) -> frozenset[str]:
    """:func:`_resolve_dynamic_hooks_dirs` for *cwd*, but only when *command*
    could plausibly need it (:func:`_might_reference_protected_dir`) and a
    *cwd* is actually known -- split out of :func:`_bypasses_hook_floor_bash`
    purely to keep that function's own branching under the project's
    complexity limit."""
    if cwd and hooks_dir._might_reference_protected_dir(command):
        return hooks_dir._resolve_dynamic_hooks_dirs(cwd)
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
            or (exported_skip_var and hooks_dir._has_word(segment, "git"))
            or _denies_precommit_uninstall(segment, powershell)
            or _denies_alias_bypass(segment, powershell)
            or hooks_dir._denies_hooks_dir_mutation(segment, resolved_dirs, cwd)
        ):
            return True
        if cwd_is_hooks_dir and hooks_dir._denies_write_while_in_hooks_dir(segment):
            return True
        if (
            piped_from_hooks_path
            and hooks_dir._has_word(segment, "xargs")
            and any(
                hooks_dir._has_word(segment, verb)
                for verb in hooks_dir._HOOKS_DIR_MUTATING_VERBS
            )
        ):
            return True

        leading_tokens = hooks_dir._split_cd_arguments(stripped)
        # `{ cd .git/hooks; ... ; }` is a brace *group*, not a subshell --
        # it runs in this same shell, so a leading `{` is inert grouping
        # syntax around the command, not part of its name. Skipped here so
        # `cd` is still the word this check sees, the same as it would be
        # without the group at all.
        if leading_tokens and leading_tokens[0] == "{":
            leading_tokens = leading_tokens[1:]
        leading_word = leading_tokens[0].lower() if leading_tokens else ""
        if leading_word in hooks_dir._DIR_CHANGING_COMMANDS:
            cwd_is_hooks_dir = (
                leading_word not in hooks_dir._DIR_RESTORING_COMMANDS
                and (
                    hooks_dir._targets_hooks_dir(leading_tokens[1:], resolved_dirs, cwd)
                )
            )
        if hooks_dir._mentions_hooks_dir_anywhere_in_segment(
            segment, resolved_dirs, cwd
        ):
            pending_hooks_path = True
    return False


def _bypasses_hook_floor_edit(tool_input: dict[str, Any], cwd: str) -> bool:
    """A Write/Edit/MultiEdit/NotebookEdit call targeting `.git/hooks` (or
    the worktrees shape, or a resolved `core.hooksPath` directory, DG-482)."""
    paths = [
        tool_input[key] for key in pr.PATH_KEYS if isinstance(tool_input.get(key), str)
    ]
    if any(hooks_dir._HOOKS_DIR_PATTERN.search(p) for p in paths):
        return True
    if (
        not paths
        or not cwd
        or not any(hooks_dir._might_reference_protected_dir(p) for p in paths)
    ):
        return False
    resolved_dirs = hooks_dir._resolve_dynamic_hooks_dirs(cwd)
    return any(hooks_dir._mentions_resolved_dir([p], resolved_dirs, cwd) for p in paths)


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
        if hooks_dir._command_names_hooks_dir_as_target(command):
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
    return decoded != command and hooks_dir._command_names_hooks_dir_as_target(decoded)
