"""The floor's original checks for `--no-verify`, `core.hooksPath`, `SKIP=`
and `pre-commit uninstall`, kept exactly as plain text/regex matches and run
unconditionally alongside whatever newer, more position-aware logic lives in
`hook.py`.

Five adversarial review rounds on the newer logic each ended the same way: a
rewrite made one of those four checks more precise -- aware of which word
sits in command position, of an allow-listed "this program only reads text",
of a bounded unwrap depth -- and each time, the added precision bought some
unmodelled wrapper (`su -c '...'`, `watch '...'`, a chain of `nice`/`time`/
`exec`) a way to make the check miss what it used to catch. Rewriting a sixth
time does not fix a pattern; it continues it.

The functions below are not an improvement on that newer logic and are not
trying to be. They are copies of the plain checks this floor ran before any
of that rewriting began: no tokeniser walking a bounded number of wrapper
layers, no notion of which program is "in command position", no allow list
of readers to trust. A pure substring or anchored-prefix match on the
segment's own text, the same whether it arrives bare, quoted into a runner
this floor has never heard of, or chained behind ten layers of `sudo nice
time`. Two things follow from that: a wrapper this module does not
recognise can no longer hide a denial (there is no recognising to fool), and
a commit message, log line or echoed sentence that merely *contains* one of
these four shapes can trip a check that the newer, position-aware logic
would have let through. That tradeoff is accepted here on purpose -- see the
module that calls this one for how the two combine.
"""

from __future__ import annotations

import re
from typing import Final, Optional

from . import permission_rules as pr

#: `SKIP=` / `DRUNKEN_NO_REGISTERED_PROJECTS=` -- the two environment
#: variables that make `pre-commit` or the registry guard stand aside for one
#: invocation. Compared case-insensitively below: Windows environment
#: variable names are, so `skip=x` disables the same hook `SKIP=x` does
#: there.
_HOOK_SKIPPING_ENV_VARS: Final = ("SKIP", "DRUNKEN_NO_REGISTERED_PROJECTS")

#: Git subcommands whose own `--no-verify` flag skips a hook. `-n` is only a
#: `--no-verify` synonym for `commit`; on `push` it means dry-run, which must
#: stay undenied, so it is handled separately below.
_HOOK_SKIPPING_SUBCOMMANDS: Final = (
    "commit",
    "push",
    "merge",
    "rebase",
    "cherry-pick",
    "am",
    "revert",
)

#: The shortest prefix of `--no-verify` the real git binary resolves without
#: complaint: `--no-ver` is still ambiguous with `--no-verbose`, `--no-veri`
#: is not.
_NO_VERIFY_SHORTEST_PREFIX: Final = "--no-veri"
_NO_VERIFY_FULL: Final = "--no-verify"

#: A short-flag cluster: one dash, then only letters -- `-an`, `-nm`, `-am`.
_SHORT_FLAG_CLUSTER: Final = re.compile(r"^-[A-Za-z]+$")

#: Flags whose very next token is opaque content, never a flag -- `-m "x -n"`
#: passes the commit message `x -n`, not a `-n` flag.
_MESSAGE_VALUE_FLAGS: Final = ("-m", "--message")

#: git's own global options that consume a separate following token, needed
#: to walk past them when finding the actual subcommand.
_GIT_GLOBAL_OPTS_WITH_SEPARATE_ARG: Final = (
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
)

#: `.git/config` (or `.git\config`), any case -- where `core.hooksPath` is
#: actually stored, so an in-place edit of the file is the same bypass as
#: `git config core.hooksPath` without ever naming git.
_GIT_CONFIG_FILE_PATTERN: Final = re.compile(r"\.git[\\/]+config", re.IGNORECASE)

#: `git config` options that only choose where or how to read.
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

#: Matches the run of `VAR=value` assignments a shell allows before the
#: command they apply to. Anchored to the start of the segment on purpose: a
#: commit message that happens to contain the text `SKIP=` is not a bypass
#: attempt, and matching the whole segment indiscriminately would deny it.
_ENV_ASSIGNMENT_PREFIX: Final = re.compile(
    r"^(?:(?:env|export)\s+)?"
    r"(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S*)\s+)*"
)


def _has_word(segment: str, word: str) -> bool:
    """Whether *word* appears in *segment* as its own token."""
    pattern = rf"(?<![\w-]){re.escape(word)}(?![\w-])"
    return re.search(pattern, segment, re.IGNORECASE) is not None


def _consume_quoted_char(
    segment: str, i: int, quote: str, current: list[str]
) -> tuple[int, Optional[str]]:
    """Advance past one character of *segment* while inside *quote*,
    appending to *current* in place. Returns ``(new_i, quote_or_None)``,
    split out of :func:`_tokenize_shell_words` to keep its own branching
    under the project's complexity limit, the same reason this split
    exists in the newer tokenizer this module stands apart from."""
    n = len(segment)
    char = segment[i]
    if quote == '"':
        span = pr.line_continuation_length(segment, i)
        if span:
            return i + span, quote
        if char == "\\" and i + 1 < n:
            current.append(segment[i + 1])
            return i + 2, quote
    if char == quote:
        return i + 1, None
    current.append(char)
    return i + 1, quote


def _tokenize_shell_words(segment: str) -> list[str]:
    """Split *segment* into words the way a real shell hands them to argv:
    quotes group characters into one token and are then removed."""
    tokens: list[str] = []
    current: list[str] = []
    in_token = False
    quote: Optional[str] = None
    i = 0
    n = len(segment)
    while i < n:
        char = segment[i]
        if quote is not None:
            i, quote = _consume_quoted_char(segment, i, quote, current)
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
        if char == "\\" and i + 1 < n:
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


def _tokens_eligible_for_flag_matching(tokens: list[str]) -> list[str]:
    """*tokens* with the value following each message-value flag removed, so
    it is never read as a flag of its own."""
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


def _git_subcommand(tokens: list[str]) -> Optional[str]:
    """The git subcommand *tokens* actually invokes -- the first non-option
    token after a literal, unquoted `git` word and git's own global
    options."""
    try:
        idx = next(i for i, tok in enumerate(tokens) if tok.lower() == "git")
    except StopIteration:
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
    """Whether *token* is `--no-verify` or an unambiguous prefix of it that
    the real git binary accepts."""
    lowered = token.lower()
    if len(lowered) < len(_NO_VERIFY_SHORTEST_PREFIX):
        return False
    return _NO_VERIFY_FULL.startswith(lowered)


def denies_no_verify(segment: str) -> bool:
    """`--no-verify` (or its unambiguous prefix) on commit/push/merge/
    rebase/cherry-pick/am/revert, or `-n` -- alone or bundled into a short-
    flag cluster like `-an`/`-nm`/`-anm` -- on `commit` specifically."""
    tokens = _tokenize_shell_words(segment)
    subcommand = _git_subcommand(tokens)
    if subcommand is None:
        return False
    subcommand_lower = subcommand.lower()
    if subcommand_lower not in _HOOK_SKIPPING_SUBCOMMANDS:
        return False

    scan_tokens = _tokens_eligible_for_flag_matching(tokens)
    if any(_is_no_verify_long_flag(tok) for tok in scan_tokens):
        return True
    if subcommand_lower != "commit":
        return False
    return any(
        _SHORT_FLAG_CLUSTER.match(tok) and "n" in tok[1:].lower() for tok in scan_tokens
    )


def _reads_hooks_path_only(segment: str) -> bool:
    """Whether *segment* is `git config` reading `core.hooksPath` and
    nothing else: no `-c` override, no value, no write option."""
    tokens = _tokenize_shell_words(segment)
    if _git_subcommand(tokens) != "config":
        return False
    try:
        git_at = next(i for i, tok in enumerate(tokens) if tok.lower() == "git")
    except StopIteration:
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


def denies_hooks_path_config(segment: str) -> bool:
    """`git -c core.hooksPath=...` or `git config [--global] core.hooksPath`,
    or editing `core.hooksPath` out of `.git/config` directly."""
    lowered = segment.lower()
    runs_code = "$(" in segment or "`" in segment
    outside_messages = (
        lowered
        if runs_code
        else " ".join(
            _tokens_eligible_for_flag_matching(_tokenize_shell_words(segment))
        ).lower()
    )
    if "core.hookspath" in outside_messages and _has_word(segment, "git"):
        return not _reads_hooks_path_only(segment)
    return "hookspath" in lowered and bool(_GIT_CONFIG_FILE_PATTERN.search(segment))


def denies_env_skip(segment: str) -> bool:
    """`SKIP=` or `DRUNKEN_NO_REGISTERED_PROJECTS=` on a git command, plain,
    via `env`, or via a leading `export`."""
    if not _has_word(segment, "git"):
        return False
    prefix = _ENV_ASSIGNMENT_PREFIX.match(segment)
    leading = (prefix.group(0) if prefix else "").lower()
    return any(f"{var.lower()}=" in leading for var in _HOOK_SKIPPING_ENV_VARS)


def denies_precommit_uninstall(segment: str) -> bool:
    """`pre-commit uninstall` anywhere in the segment's own text, found by a
    plain substring search."""
    return re.search(r"pre-commit\s+uninstall", segment, re.IGNORECASE) is not None


def denies_by_original_checks(command: str) -> bool:
    """Whether any segment of *command* trips one of the four checks above.

    Splits on the same operators (`&&`, `;`, `|`, subshells, command
    substitutions) the rest of this floor already uses
    (:func:`~core.permission_rules.segments_with_leading_operator`), so a
    bypass after an operator is scanned the same as one typed on its own.
    Called on the raw command text for both Bash and PowerShell alike (the
    PowerShell tool never ran any version of these checks before this
    module existed), in addition to -- never instead of -- whatever newer
    logic also runs.
    """
    pairs = pr.segments_with_leading_operator(command) or [("", command)]
    for _operator, segment in pairs:
        if (
            denies_no_verify(segment)
            or denies_hooks_path_config(segment)
            or denies_env_skip(segment)
            or denies_precommit_uninstall(segment)
        ):
            return True
    return False
