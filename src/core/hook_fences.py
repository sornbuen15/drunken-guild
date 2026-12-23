"""Fences the hook floor checks on Bash commands (DG-588, REQ-038).

Each function reads one command line and answers whether it crosses one
fence. They are pure, look only at the text of the command, and share the
segment split of :mod:`core.permission_rules`, so a command hidden after an
operator, inside a subshell or behind a wrapper (``bash -c``, ``env``) is
read the same as one typed on its own.

- :func:`merges_or_pushes_protected`: an agent merging a pull request, or
  pushing straight to a protected branch. A human reviews and merges.
- :func:`destroys_work`: a force push, a hard reset, a forced clean, or a
  recursive forced delete.
- :func:`feeds_interpreter_stdin`: Python reading its program from stdin,
  which on Windows hangs in the REPL loop and has filled a disk.

A command whose meaning depends on state the text does not carry (``git
push`` with no refspec pushes the current branch, whatever that is) is left
alone: the floor denies what it can read, and stays silent otherwise.
"""

from __future__ import annotations

import functools
import os
import re
import shlex
from typing import Final

from . import permission_rules as pr

#: Branches an agent never pushes to directly.
PROTECTED_BRANCHES: Final = frozenset({"main", "master", "develop"})

#: Programs that run the rest of their line, with their own options first.
#: ``eval`` is deliberately not one of these: it needs
#: :func:`_inner_line`'s own handling (re-joining its arguments into a new
#: command line to scan, not simply dropped as a no-op prefix), which a
#: generic prefix strip here would otherwise pre-empt, taking the word away
#: before that check ever sees it.
_PREFIX_PROGRAMS: Final = frozenset(
    {"env", "exec", "command", "nohup", "time", "sudo", "nice", "builtin"}
)
#: Inert grouping or control-flow syntax that can lead a line without
#: changing what runs inside it, the same shapes :mod:`core.hook`'s own
#: ``_GROUPING_KEYWORDS`` strips before reading a leading word -- kept as
#: its own copy here since this module walks its own prefix list
#: (:func:`_walk_prefixes`), not :mod:`core.hook`'s.
_GROUPING_KEYWORDS: Final = frozenset(
    {"{", "(", "then", "do", "!", "else", "elif", "coproc"}
)
_ASSIGNMENT: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
#: Each prefix program's own options that take a separate following word --
#: walked past the same way, so the *value* (``sudo -u root``'s ``root``)
#: is never mistaken for the command that follows. A program not listed
#: here is assumed to take none, the same as before this was a dict.
_PREFIX_OPTIONS_WITH_VALUE: Final = {
    "sudo": frozenset({"-u", "-g", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-h"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "exec": frozenset({"-a", "-c"}),
}


def _options_with_value_for(program: str) -> frozenset[str]:
    if program == "env":
        return pr.ENV_OPTIONS_WITH_VALUE
    return _PREFIX_OPTIONS_WITH_VALUE.get(program, frozenset())


#: ``uv run`` options that consume the next word, so it is not the program.
_UV_RUN_OPTIONS_WITH_VALUE: Final = frozenset(
    {
        "--with",
        "-w",
        "--with-editable",
        "--with-requirements",
        "--python",
        "-p",
        "--project",
        "--directory",
        "--package",
        "--env-file",
        "--extra",
        "--group",
        "--index",
        "--default-index",
        "--from",
    }
)
#: ``xargs`` options that consume the next word.
_XARGS_OPTIONS_WITH_VALUE: Final = frozenset(
    {"-I", "-n", "-L", "-d", "-P", "-s", "-E", "-a", "--max-args", "--delimiter"}
)
#: Windows shells and the flag after which the rest of the line is a command.
_COMMAND_FLAGS: Final = {
    "cmd": frozenset({"/c", "/k", "/r"}),
    "powershell": frozenset({"-command", "-c", "-commandwithargs", "-cwa"}),
    "pwsh": frozenset({"-command", "-c", "-commandwithargs", "-cwa"}),
}
#: Ceiling on unwrap steps, so a pathological command cannot stall the hook.
_MAX_UNWRAP: Final = 32

#: ``git push`` options that consume the next word as their value.
_PUSH_OPTIONS_WITH_VALUE: Final = frozenset(
    {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
)
#: ``git push`` options that push every branch, the protected ones included.
_PUSH_EVERYTHING: Final = frozenset({"--all", "--mirror", "--branches"})
_GIT_GLOBAL_OPTS_WITH_VALUE: Final = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
)
_GH_GLOBAL_OPTS_WITH_VALUE: Final = frozenset({"-R", "--repo", "--hostname"})

_PYTHON: Final = re.compile(r"^(python[0-9.]*|py)$")
#: Python options that consume the next word, so it is not the script.
_PYTHON_OPTIONS_WITH_VALUE: Final = frozenset({"-W", "-X", "--check-hash-based-pycs"})
#: Python options after which the program does not come from stdin.
_PYTHON_PROGRAM_OPTIONS: Final = frozenset({"-c", "-m"})
_PYTHON_INFO_OPTIONS: Final = frozenset({"-V", "--version", "-h", "--help", "-?"})
#: A cluster of short flags, ``-Ic``: only its last flag can take a value.
_SHORT_CLUSTER: Final = re.compile(r"^-[A-Za-z]{2,}$")


def _program(token: str) -> str:
    return os.path.basename(token.replace("\\", "/")).lower().removesuffix(".exe")


def _words(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def _walk_prefixes(words: list[str]) -> tuple[list[str], int]:
    """Every leading ``NAME=value`` assignment in *words*, and the index of
    the first word that is neither inert grouping syntax, an assignment,
    nor a prefix program (:data:`_PREFIX_PROGRAMS`, or ``uv run``) walked
    past along the way.

    Split out of :func:`_strip_prefixes` so :func:`leading_assignments`
    can read the very same walk and collect what it finds, rather than a
    second copy of this loop deciding on its own what counts as a prefix
    -- each prefix program's own options that take a separate value
    (:func:`_options_with_value_for`) are skipped with that value too,
    rather than read as the next word in line (``env -u FOO SKIP=ruff git
    commit``'s ``FOO``, ``sudo -u root SKIP=ruff git commit``'s ``root``,
    neither the command name).
    """
    assignments: list[str] = []
    i = 0
    while i < len(words):
        word = words[i]
        if word in _GROUPING_KEYWORDS:
            i += 1
        elif _ASSIGNMENT.match(word):
            assignments.append(word)
            i += 1
        elif _program(word) in _PREFIX_PROGRAMS:
            options_with_value = _options_with_value_for(_program(word))
            i += 1
            while i < len(words) and words[i].startswith("-"):
                takes_value = words[i] in options_with_value
                i += 2 if takes_value else 1
        elif _program(word) == "uv" and i + 1 < len(words) and words[i + 1] == "run":
            i += 2
            while i < len(words) and words[i].startswith("-"):
                takes_value = words[i] in _UV_RUN_OPTIONS_WITH_VALUE
                i += 2 if takes_value else 1
        else:
            break
    return assignments, i


def _strip_prefixes(words: list[str]) -> list[str]:
    """*words* without leading assignments, prefix programs and ``uv run``."""
    _assignments, i = _walk_prefixes(words)
    return words[i:]


def leading_assignments(words: list[str]) -> list[str]:
    """Every ``NAME=value`` token *words* assigns before the command it
    runs, walked past a prefix program exactly the way :func:`_strip_prefixes`
    is: ``env -u FOO SKIP=ruff git commit`` and ``uv run env SKIP=ruff git
    commit`` both carry their assignment past the prefix programs in front
    of it this way, the same as a bare ``SKIP=ruff git commit`` with no
    prefix at all.
    """
    assignments, _i = _walk_prefixes(words)
    return assignments


#: A heredoc operator at a known position: ``<<WORD``, ``<<-WORD``, ``<<'WORD'``,
#: ``<<"WORD"`` or ``<<\\WORD``. Only matched where the shell would read an
#: operator, never inside quotes or a comment (DG-598 adversarial review). A
#: delimiter spelled in pieces (``<<"E"OF``) is captured short; its terminator
#: is then never found, and the command keeps all its text.
_HEREDOC_AT: Final = re.compile(r"<<(-?)[ \t]*\\?(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")

#: Shapes the scanner does not model. A command holding any of them keeps all
#: its text: misreading one could hide a real command, and keeping text can
#: only cost an extra denial (DG-598 adversarial review, rounds 2 and 3). Every
#: place `<<` can mean something other than a heredoc is listed: arithmetic
#: (`$((`, `$[`, `((`) and parameter expansion (`${`); and so are ANSI-C quotes
#: (`$'`) and line continuations, which shift where a quote ends.
_UNMODELLED: Final = re.compile(r"\$\(\(|\$\[|\(\(|\$\{|\$'|\\\r?\n")

#: A program anywhere on a heredoc's opening line that would run its text as
#: commands: piped into a shell, evaluated, or sourced. Then the text is kept.
#: Read without regard to quotes on purpose: a false match keeps more text to
#: scan, never less.
_RUNS_TEXT: Final = re.compile(
    r"(?:^|[\s|;&(])(?:sh|bash|zsh|dash|ksh|eval|source|pwsh|powershell|cmd)(?:\.exe)?\b",
    re.IGNORECASE,
)


def _feeds_a_shell(line: str) -> bool:
    return bool(_RUNS_TEXT.search(line))


class _Scan:
    """Where the shell is while reading a command: inside which quotes and
    substitutions. Carried from line to line, because a quoted string can
    span lines and a heredoc marker inside it is only text."""

    def __init__(self) -> None:
        self.stack: list[str] = []
        self.heredocs: list[tuple[str, bool]] = []
        self.here_string_end: str | None = None

    def _top(self) -> str:
        return self.stack[-1] if self.stack else ""

    def _in_single(self, char: str) -> int:
        if char == "'":
            self.stack.pop()
        return 1

    def _in_double(self, line: str, j: int) -> int:
        char = line[j]
        if char == '"':
            self.stack.pop()
        elif line.startswith("$(", j):
            self.stack.append("$(")
            return 2
        elif char == "`":
            self.stack.append("`")
        return 1

    def _heredoc(self, line: str, j: int) -> int:
        match = _HEREDOC_AT.match(line, j)
        if match is None:
            return 2
        self.heredocs.append((match.group(3), match.group(1) == "-"))
        return match.end() - j

    def _in_code(self, line: str, j: int) -> int:
        """One step where the shell reads code; 0 ends the line."""
        char, top = line[j], self._top()
        if char == "#" and (j == 0 or line[j - 1] in " \t;&|("):
            return 0
        if char in "'\"":
            self.stack.append(char)
        elif line.startswith("$(", j):
            self.stack.append("$(")
            return 2
        elif char == "(" and top in ("$(", "("):
            self.stack.append("(")
        elif char == ")" and top in ("$(", "("):
            self.stack.pop()
        elif char == "`":
            self.stack.pop() if top == "`" else self.stack.append("`")
        elif line.startswith("<<", j) and not line.startswith("<<<", j):
            return self._heredoc(line, j)
        return 1

    def line(self, line: str) -> tuple[list[tuple[str, bool]], str | None]:
        """The heredocs *line* opens, as ``(delimiter, strip_tabs)``, and the
        closing marker of a PowerShell here-string it opens, if any."""
        self.heredocs, self.here_string_end = [], None
        j = 0
        while j < len(line):
            top = self._top()
            if top == "'":
                step = self._in_single(line[j])
            elif line[j] == "\\":
                step = 2
            elif top == '"':
                step = self._in_double(line, j)
            else:
                step = self._in_code(line, j)
                if step == 0:
                    break
            j += step
        return self.heredocs, self.here_string_end


def _heredoc_text_removed(command: str) -> str | None:
    """*command* without its heredoc bodies, or ``None`` when one of them has
    no terminator: then the scanner has misread something, and nothing is
    removed."""
    lines = command.split("\n")
    kept: list[str] = []
    scan = _Scan()
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        kept.append(line)
        heredocs, _here_string_end = scan.line(line)
        keep_body = bool(heredocs) and _feeds_a_shell(line)
        for delimiter, strip_tabs in heredocs:
            while True:
                if i >= len(lines):
                    return None
                body = lines[i]
                i += 1
                if keep_body:
                    kept.append(body)
                closing = body.lstrip("\t") if strip_tabs else body
                if closing.rstrip("\r") == delimiter:
                    break
    return "\n".join(kept)


_HERE_STRING_OPEN: Final = re.compile(r"@['\"]\s*$")


def _here_string_text_removed(command: str) -> str:
    """*command* without the bodies of its PowerShell here-strings: ``@'`` or
    ``@"`` closing a line, up to ``'@`` or ``"@`` opening one. A here-string
    with no closing line keeps all its text."""
    lines = command.split("\n")
    kept: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        opening = _HERE_STRING_OPEN.search(line)
        if opening is None:
            kept.append(line)
            continue
        closing = line.rstrip()[-1] + "@"
        end = next(
            (
                k
                for k in range(i, len(lines))
                if lines[k].rstrip("\r").startswith(closing)
            ),
            None,
        )
        if end is None:
            return command
        # The opening quote goes with its body, or the rest of the command
        # would read as one unterminated quoted string.
        kept.append(
            line[: opening.start()] + "$here_string" + lines[end].rstrip("\r")[2:]
        )
        i = end + 1
    return "\n".join(kept)


#: ANSI-C quoting: ``$'...'``, backslash escapes included (``\n``, ``\t``,
#: ``\xHH``, ...). A plain text scan never reads ``$'--no-verify'`` as the
#: argument ``--no-verify`` -- the leading ``$`` is not an ordinary
#: character the way it is outside this quoting, it is dropped once the
#: quote is resolved, and a naive tokeniser that does not know that reads
#: the `$` and the quoted text as two pieces of one broken token instead.


def _ansi_c_quote_end(command: str, start: int) -> int | None:
    """The index of the ``'`` closing an ANSI-C quote whose body starts at
    *start*, or ``None`` if the command has no closing ``'`` at all (then
    nothing is decoded there -- the text is kept, not swallowed)."""
    j = start
    n = len(command)
    while j < n:
        char = command[j]
        if char == "\\" and j + 1 < n:
            j += 2
            continue
        if char == "'":
            return j
        j += 1
    return None


def _ansi_c_quote_replacement(body: str) -> str:
    try:
        decoded = body.encode("latin-1", "backslashreplace").decode("unicode_escape")
    except (UnicodeDecodeError, UnicodeEncodeError):
        decoded = body
    escaped = decoded.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + escaped + '"'


def decode_ansi_c_quotes(command: str) -> str:
    """*command* with every *unquoted* ``$'...'`` replaced by an equivalent
    ``"..."`` carrying the same, already-decoded characters -- so every
    tokeniser this module (and :mod:`core.hook`) already has for an
    ordinary double-quoted argument reads it correctly, with no separate
    ANSI-C-aware path of its own. A backslash or double quote inside the
    decoded text is doubled/escaped first, so it still reads as inert
    literal text once re-quoted, not as this tokeniser's own escape syntax.

    Only a ``$'`` reached with no quote currently open starts ANSI-C
    quoting. ``git commit -m 'price in $' --no-verify -m "it's"`` has a
    ``'`` right after the ``$`` that is the *closing* quote of
    ``'price in $'``, not the start of a new one; reading it as an opening
    quote anyway would swallow every character up to the next unrelated
    ``'`` (the apostrophe inside the later ``"it's"``), hiding the real
    ``--no-verify`` inside the inert text that produces. This walks the
    string tracking which quote, if any, is open, the same shape
    :func:`core.permission_rules.segments_with_leading_operator` already
    tracks, and only reads ``$'`` as ANSI-C quoting where no quote is open
    at that position -- exactly where a real shell would read one. Public:
    :func:`core.hook_bypass._bypasses_hook_floor` and this module's own
    :func:`_segments`/:func:`inner_lines` run it, each checking the raw
    text and this decoded form *both* and denying if either does: a decode
    this function does not yet model is a no-op, never a reason to stop
    reading what was actually typed.
    """
    out: list[str] = []
    i = 0
    n = len(command)
    quote: str | None = None
    while i < n:
        char = command[i]
        if quote == "'":
            out.append(char)
            if char == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            out.append(char)
            if char == "\\" and i + 1 < n:
                out.append(command[i + 1])
                i += 2
                continue
            if char == '"':
                quote = None
            i += 1
            continue
        i, quote = _decode_at_unquoted_position(command, i, out)
    return "".join(out)


def _decode_at_unquoted_position(
    command: str, i: int, out: list[str]
) -> tuple[int, str | None]:
    """One step of :func:`decode_ansi_c_quotes`'s walk while no quote is
    open, appending to *out* in place -- split out to keep that function's
    own branching under the project's complexity limit. A bare backslash
    escapes the next character (never opens a quote), a bare quote opens
    one, and ``$'`` opens ANSI-C quoting -- checked in that order so a
    ``$`` immediately before an escaped quote (``\\'``) is never misread as
    starting one."""
    n = len(command)
    char = command[i]
    if char == "\\" and i + 1 < n:
        out.append(char)
        out.append(command[i + 1])
        return i + 2, None
    if char == "$" and i + 1 < n and command[i + 1] == "'":
        end = _ansi_c_quote_end(command, i + 2)
        if end is not None:
            out.append(_ansi_c_quote_replacement(command[i + 2 : end]))
            return end + 1, None
        out.append(char)
        return i + 1, None
    quote = char if char in ("'", '"') else None
    out.append(char)
    return i + 1, quote


#: PowerShell's own environment-variable assignment: ``$env:NAME = value``.
#: Always process-wide -- there is no non-exported form the way a bare bash
#: ``NAME=value`` (no ``export``) is -- so it is rewritten to ``export
#: NAME=value`` here, which lets the floor's existing bash-oriented
#: export-tracking (:mod:`core.hook`) pick it up the same way it already
#: reads a real ``export``: ``$env:SKIP='ruff'; git commit -m x`` carries a
#: process-wide assignment just as much as a bash ``export`` does, and must
#: be tracked the same way.
_POWERSHELL_ENV_ASSIGN: Final = re.compile(
    r"\$env:([A-Za-z_][A-Za-z0-9_]*)\s*=\s*", re.IGNORECASE
)


def normalize_powershell_env_assignments(command: str) -> str:
    """*command* with every ``$env:NAME = value`` rewritten to ``export
    NAME=value``."""
    return _POWERSHELL_ENV_ASSIGN.sub(lambda m: f"export {m.group(1)}=", command)


def without_heredoc_bodies(command: str, *, powershell: bool = False) -> str:
    """*command* with the text of its heredocs (bash) or here-strings
    (PowerShell) removed: that text is data handed to a program, not a
    command, unless the program is itself a shell, whose heredoc is kept.

    Removing text is the risky direction: a misread would hide a real command.
    So a marker counts only where the shell reads code (not in quotes, not in a
    comment), a delimiter must be one plain word, and a command holding a shape
    the scanner does not model, or a heredoc with no terminator, keeps all its
    text (DG-598 adversarial review, rounds 1 and 2).
    """
    if powershell:
        return _here_string_text_removed(command)
    if _UNMODELLED.search(command):
        return command
    removed = _heredoc_text_removed(command)
    return command if removed is None else removed


#: Bare shells whose stdin becomes the commands they run when nothing on
#: their own command line already supplied one. ``bash <<< '...'`` (a
#: here-string) and ``echo '...' | bash`` (a pipe) both hand *text*, not an
#: argument, to one of these -- unlike ``bash -c '...'``, already unwrapped
#: by :func:`core.permission_rules.wrapped_commands`.
_BARE_SHELL_PROGRAMS: Final = frozenset({"sh", "bash", "zsh", "dash", "ksh"})

#: A POSIX here-string operator (``<<<``) and whatever follows it on the
#: same line, read directly off the raw segment text -- the ``<<``-based
#: truncation below (kept for heredoc delimiters, which are noise once a
#: body is already removed) would otherwise cut a here-string's operand off
#: along with it, since ``<<<`` starts with the same two characters.
_POSIX_HERE_STRING_AT: Final = re.compile(r"<<<\s*(.+)$")


def _here_string_operand(segment: str) -> str | None:
    match = _POSIX_HERE_STRING_AT.search(segment)
    if match is None:
        return None
    operand = match.group(1).strip()
    if len(operand) >= 2 and operand[0] == operand[-1] and operand[0] in ("'", '"'):
        operand = operand[1:-1]
    return operand or None


def _producer_text(words: list[str]) -> str | None:
    """The literal text *words* writes to its own stdout, when *words* is
    ``echo`` or ``printf`` -- the two ways a bypass is typically piped into
    a bare shell or ``xargs`` (``echo '...' | bash``, ``echo --no-verify |
    xargs git commit -m x``). ``None`` for anything else: a pipe's left
    side is otherwise left unread."""
    program = _program(words[0])
    if program not in ("echo", "printf"):
        return None
    args = [w for w in words[1:] if w not in ("-n", "-e", "-E", "--")]
    return " ".join(args) or None


def _xargs_command(words: list[str], operand: str | None) -> str | None:
    """The command ``xargs`` (``words``) runs, *operand* -- text piped or
    here-string'd into it -- appended as the trailing argument xargs would
    itself append from stdin by default: ``echo --no-verify | xargs git
    commit -m x`` runs as ``git commit -m x --no-verify``, so the piped
    text has to be read as part of the command, not ignored."""
    rest = words[1:]
    i = 0
    while i < len(rest) and rest[i].startswith("-"):
        i += 2 if rest[i] in _XARGS_OPTIONS_WITH_VALUE else 1
    rest = rest[i:]
    if not rest:
        return None
    return " ".join([*rest, operand]) if operand else " ".join(rest)


def _inner_line(words: list[str], operand: str | None = None) -> str | None:
    """The command line *words* hands to another program to run, if any:
    ``eval``, PowerShell's own ``Invoke-Expression``/``iex``, ``xargs``,
    ``cmd /c``, ``powershell -Command``, or a bare shell fed by a
    here-string/pipe (*operand*). ``sh -c`` and ``bash -c`` (with or
    without other short flags bundled in, ``bash -lc``) are unwrapped by
    :func:`core.permission_rules.wrapped_commands` instead."""
    program = _program(words[0])
    if program in ("eval", "invoke-expression", "iex"):
        return " ".join(words[1:]) or None
    if program == "xargs":
        return _xargs_command(words, operand)
    if program in _BARE_SHELL_PROGRAMS:
        return operand
    flags = _COMMAND_FLAGS.get(program)
    if flags is None:
        return None
    for i, word in enumerate(words[1:], start=1):
        if word.lower() in flags:
            return " ".join(words[i + 1 :]) or None
    return None


#: Every fence walks the same command, so the last few walks are kept. Callers
#: read the lists and never change them.
@functools.lru_cache(maxsize=16)
def _scan_variant(
    command: str, powershell: bool, max_steps: int
) -> tuple[list[tuple[str, str, list[str]]], list[str], bool]:
    """``(operator, segment, words)`` for every command *command* runs, the
    ones inside a wrapper included, heredoc text left out -- and, side by
    side, every distinct *line* this walk looked at (the top-level text and
    each wrapper's own inner body, unflattened): one entry per line, not
    per segment, for a caller that needs to re-run a check with state that
    cannot be carried across a flat per-segment scan (see :func:`inner_
    lines`). *command* is read exactly as given -- no ANSI-C decoding here;
    that is :func:`_segments`/:func:`inner_lines`'s own job, so this is the
    one place the raw and the decoded text run the *same* walk.

    The third value is whether *max_steps* ran out before every
    wrapped command still waiting to be examined was: a command nested
    behind enough wrapper layers to hit that ceiling has not actually been
    read in full, and :func:`unwrap_budget_exceeded` is how a caller finds
    out, so it can refuse the call outright rather than trust whatever a
    partial read happened to find.
    """
    pending = [without_heredoc_bodies(command, powershell=powershell)]
    found: list[tuple[str, str, list[str]]] = []
    lines: list[str] = []
    steps = 0
    while pending and steps < max_steps:
        steps += 1
        line = pending.pop()
        lines.append(line)
        pending.extend(pr.wrapped_commands(line))
        previous_words: list[str] | None = None
        for operator, segment in pr.segments_with_leading_operator(line):
            words = _strip_prefixes(_words(segment.split("<<", 1)[0]))
            if not words:
                previous_words = None
                continue
            found.append((operator, segment, words))
            operand = _here_string_operand(segment)
            if operand is None and operator == "|" and previous_words:
                operand = _producer_text(previous_words)
            inner = _inner_line(words, operand)
            if inner:
                pending.append(without_heredoc_bodies(inner, powershell=powershell))
            previous_words = words
    return found, lines, bool(pending)


def _variants(command: str, powershell: bool) -> list[str]:
    """*command*, and -- for a bash-family tool only -- the same text with
    its *unquoted* ``$'...'`` ANSI-C quoting also decoded, when decoding
    changes anything at all: PowerShell has no such quoting (``$'`` means
    nothing there, so it is never decoded for one), and a bash command with
    no ``$'`` in it decodes to itself. Both :func:`_segments` and
    :func:`inner_lines` scan every
    variant this returns and union what they find, rather than only the
    decoded text -- a decode :func:`decode_ansi_c_quotes` does not yet
    model for some input is then a no-op, never a reason for every check
    downstream to stop reading what was actually typed."""
    if powershell:
        return [command]
    decoded = decode_ansi_c_quotes(command)
    return [command] if decoded == command else [command, decoded]


def _segments(
    command: str, powershell: bool = False
) -> list[tuple[str, str, list[str]]]:
    """``(operator, segment, words)`` for every command *command* runs, the
    ones inside a wrapper included, heredoc text left out, ANSI-C quoting
    (``$'...'``) decoded -- the raw text scanned too, unioned with the
    decoded one (see :func:`_variants`)."""
    found: list[tuple[str, str, list[str]]] = []
    for variant in _variants(command, powershell):
        variant_found, _lines, _exhausted = _scan_variant(
            variant, powershell, _MAX_UNWRAP
        )
        found.extend(variant_found)
    return found


def unwrap_budget_exceeded(command: str, powershell: bool = False) -> bool:
    """Whether reading every command *command* runs, wrapper layers
    included, would need more than :data:`_MAX_UNWRAP` steps for any
    raw-or-decoded variant (see :func:`_variants`) -- true for a command
    nested behind enough wrapper layers (``eval 'eval 'eval ... 'git commit
    --no-verify'...'``) that :func:`_segments`/:func:`inner_lines` never
    actually reach the innermost one at all. :func:`core.hook.
    _bypasses_hook_floor` denies outright when this is true, rather than
    trusting whatever the partial read those two found."""
    return any(
        _scan_variant(variant, powershell, _MAX_UNWRAP)[2]
        for variant in _variants(command, powershell)
    )


def segments(
    command: str, powershell: bool = False
) -> list[tuple[str, str, list[str]]]:
    """Public wrapper around :func:`_segments`, for :mod:`core.hook`'s own
    pass over every command a wrapper might be hiding -- the other two
    public functions of this module (:func:`merges_or_pushes_protected`,
    :func:`feeds_interpreter_stdin`) already read the same scan; this is
    the one place a caller outside this module gets it too.
    """
    return _segments(command, powershell)


def program_name(word: str) -> str:
    """The program *word* starts, without its folder or ``.exe``."""
    return _program(word)


def command_words(segment: str) -> list[str]:
    """The words of *segment*, from the program it runs."""
    return _strip_prefixes(_words(segment))


def words_as_typed(command: str, powershell: bool = False) -> list[list[str]]:
    """The words of each command *command* runs, with the assignments and
    prefix programs (``env``, ``sudo``) that :func:`segments` leaves out."""
    return [
        _words(segment)
        for line in inner_lines(command, powershell)
        for _operator, segment in pr.segments_with_leading_operator(line)
    ]


def inner_lines(command: str, powershell: bool = False) -> list[str]:
    """Every distinct command line a wrapper (or the top level) runs for
    *command* -- the top-level text and each wrapper's own inner body, on
    its own, unflattened to segments -- raw and ANSI-C-decoded both (see
    :func:`_variants`).

    For a caller in :mod:`core.hook` that needs to re-run a *stateful*,
    cross-segment check -- export/``declare -x``/``set -a``
    tracking -- on each line a wrapper hides, not only the flat per-segment
    scan :func:`_segments` already gives every caller: that state cannot be
    carried across lines a flat ``(operator, segment, words)`` list has
    already lost track of which original line each one came from
    (``bash -c 'export SKIP=ruff; git commit -m x'`` -- the inner body is
    one line this function hands back whole, for the full check to walk the
    same way it would a top-level command).
    """
    lines: list[str] = []
    for variant in _variants(command, powershell):
        _found, variant_lines, _exhausted = _scan_variant(
            variant, powershell, _MAX_UNWRAP
        )
        lines.extend(variant_lines)
    return lines


def _commands(command: str, powershell: bool = False) -> list[tuple[str, list[str]]]:
    """``(operator, words)`` for every command *command* runs, wrappers included."""
    return [(op, words) for op, _segment, words in _segments(command, powershell)]


def _after_options(words: list[str], with_value: frozenset[str]) -> list[str]:
    """The positional words of *words*, options and their values skipped."""
    positional: list[str] = []
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word in with_value:
            skip = True
        elif not word.startswith("-"):
            positional.append(word)
    return positional


def _subcommand(words: list[str], with_value: frozenset[str]) -> tuple[str, list[str]]:
    """The first positional word after the program and its global options,
    and the words that follow it."""
    i = 1
    while i < len(words):
        if words[i] in with_value:
            i += 2
        elif words[i].startswith("-"):
            i += 1
        else:
            return words[i].lower(), words[i + 1 :]
    return "", []


def _destination(refspec: str) -> str:
    target = refspec.lstrip("+").rsplit(":", 1)[-1]
    return target.removeprefix("refs/heads/").lower()


def _pushes_protected(args: list[str]) -> bool:
    if "--dry-run" in args or "-n" in args:
        return False
    if any(arg in _PUSH_EVERYTHING for arg in args):
        return True
    refspecs = _after_options(args, _PUSH_OPTIONS_WITH_VALUE)[1:]
    return any(_destination(spec) in PROTECTED_BRANCHES for spec in refspecs)


def _merges_pull_request(words: list[str]) -> bool:
    sub, rest = _subcommand(words, _GH_GLOBAL_OPTS_WITH_VALUE)
    if sub == "pr":
        positional = _after_options(rest, _GH_GLOBAL_OPTS_WITH_VALUE)
        return bool(positional) and positional[0].lower() == "merge"
    if sub == "api":
        return any(
            re.search(r"/pulls/[^/\s]+/merge\b", word)
            or "mergepullrequest" in word.lower()
            for word in rest
        )
    return False


#: Tools whose ``command`` is a shell command line these fences read. The one
#: definition is :data:`core.permission_rules.SHELL_TOOLS`; kept importable
#: from here too since :mod:`core.hook` already reads it as
#: ``hook_fences.SHELL_TOOLS``. Two separately-maintained copies of "which
#: tools carry a shell command" would drift apart the moment a new shell
#: tool is added to only one of them.
SHELL_TOOLS: Final = pr.SHELL_TOOLS


def merges_or_pushes_protected(command: str, powershell: bool = False) -> bool:
    """Whether *command* merges a pull request or pushes to a protected branch.
    *powershell* says the command is PowerShell, whose here-strings are text."""
    for _operator, words in _commands(command, powershell):
        program = _program(words[0])
        if program == "gh" and _merges_pull_request(words):
            return True
        if program == "git":
            sub, rest = _subcommand(words, _GIT_GLOBAL_OPTS_WITH_VALUE)
            if sub == "push" and _pushes_protected(rest):
                return True
    return False


#: Programs that delete files: the POSIX one, and the PowerShell and ``cmd`` names.
_DELETE_PROGRAMS: Final = frozenset(
    {"rm", "remove-item", "ri", "del", "erase", "rd", "rmdir"}
)
#: ``rm``'s own short options, alone or bundled: ``-rf``, ``-fr``, ``-Rf``.
_RM_SHORT_OPTIONS: Final = re.compile(r"^-[dfirv]+$")


def _short_option(args: list[str], letter: str) -> bool:
    """Whether *letter* is set among *args*, alone (``-f``) or bundled (``-uf``)."""
    return any(re.match(r"^-[A-Za-z]+$", arg) and letter in arg for arg in args)


def _long_option(args: list[str], option: str) -> bool:
    """Whether *option* is among *args*, in full or shortened: ``git`` and
    ``rm`` both read ``--har`` as ``--hard``."""
    return any(len(arg) > 2 and option.startswith(arg) for arg in args)


def _deletes_recursively_by_force(args: list[str]) -> bool:
    """Whether a delete program's *args* ask for both recursion and force, in
    ``rm``, PowerShell (any unambiguous abbreviation) or ``cmd`` spelling."""
    recursive = _long_option(args, "--recursive")
    force = _long_option(args, "--force")
    for arg in args:
        option = arg.lower().split(":", 1)[0]
        bundled = bool(_RM_SHORT_OPTIONS.match(option))
        if option == "/s" or (bundled and "r" in option):
            recursive = True
        if option == "/q" or (bundled and "f" in option):
            force = True
        if len(option) > 2 and "-recurse".startswith(option):
            recursive = True
        if len(option) > 2 and "-force".startswith(option):
            force = True
    return recursive and force


def _git_discards_work(subcommand: str, args: list[str]) -> bool:
    """Whether a git command overwrites published history or throws away
    uncommitted work: a force push, a hard reset, a forced clean."""
    if subcommand == "reset":
        return _long_option(args, "--hard")
    if "--dry-run" in args or _short_option(args, "n"):
        return False
    if subcommand == "clean":
        return _long_option(args, "--force") or _short_option(args, "f")
    if subcommand == "push":
        refspecs = _after_options(args, _PUSH_OPTIONS_WITH_VALUE)[1:]
        return (
            _long_option(args, "--force")
            or any(arg.startswith("--force-w") for arg in args)
            or _short_option(args, "f")
            or any(spec.startswith("+") for spec in refspecs)
        )
    return False


def destroys_work(command: str, powershell: bool = False) -> bool:
    """Whether *command* force pushes, hard resets, force cleans, or deletes
    recursively by force, wherever its options stand in the line."""
    for _operator, words in _commands(command, powershell):
        program = _program(words[0])
        if program in _DELETE_PROGRAMS and _deletes_recursively_by_force(words[1:]):
            return True
        if program == "git":
            subcommand, args = _subcommand(words, _GIT_GLOBAL_OPTS_WITH_VALUE)
            if _git_discards_work(subcommand, args):
                return True
    return False


def _python_reads_stdin(
    words: list[str], segment_has_heredoc: bool, piped: bool
) -> bool:
    """Whether the Python command *words* takes its program from stdin.

    The first word that is not an option names the program: ``-`` is stdin,
    anything else is a script file. ``-c`` and ``-m`` supply the program
    themselves. With no program word at all, Python reads stdin, which only
    matters when something feeds it: a heredoc or a pipe.
    """
    skip = False
    for word in words[1:]:
        if skip:
            skip = False
        elif word == "-":
            return True
        elif word in _PYTHON_PROGRAM_OPTIONS or word in _PYTHON_INFO_OPTIONS:
            return False
        elif _SHORT_CLUSTER.match(word) and word[-1] in "cm":
            return False
        elif word in _PYTHON_OPTIONS_WITH_VALUE:
            skip = True
        elif not word.startswith("-"):
            return False
    return segment_has_heredoc or piped


def feeds_interpreter_stdin(command: str, powershell: bool = False) -> bool:
    """Whether *command* starts Python reading its program from stdin:
    ``python -``, a heredoc into ``python``, or a pipe into a bare ``python``."""
    for operator, segment, words in _segments(command, powershell):
        if not _PYTHON.match(_program(words[0])):
            continue
        if _python_reads_stdin(words, "<<" in segment, operator == "|"):
            return True
    return False
