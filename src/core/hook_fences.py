"""Fences the hook floor checks on Bash commands (DG-588, REQ-038).

Each function reads one command line and answers whether it crosses one
fence. They are pure, look only at the text of the command, and share the
segment split of :mod:`core.permission_rules`, so a command hidden after an
operator, inside a subshell or behind a wrapper (``bash -c``, ``env``) is
read the same as one typed on its own.

- :func:`merges_or_pushes_protected`: an agent merging a pull request, or
  pushing straight to a protected branch. A human reviews and merges.
- :func:`feeds_interpreter_stdin`: Python reading its program from stdin,
  which on Windows hangs in the REPL loop and has filled a disk.

A command whose meaning depends on state the text does not carry (``git
push`` with no refspec pushes the current branch, whatever that is) is left
alone: the floor denies what it can read, and stays silent otherwise.
"""

from __future__ import annotations

import os
import re
import shlex
from typing import Final

from . import permission_rules as pr

#: Branches an agent never pushes to directly.
PROTECTED_BRANCHES: Final = frozenset({"main", "master", "develop"})

#: Programs that run the rest of their line, with their own options first.
_PREFIX_PROGRAMS: Final = frozenset({"env", "exec", "command", "nohup", "time"})
_ASSIGNMENT: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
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
#: Programs that run their arguments as a command line of their own.
_RUNS_ITS_ARGUMENTS: Final = frozenset({"eval", "xargs"})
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


def _strip_prefixes(words: list[str]) -> list[str]:
    """*words* without leading assignments, prefix programs and ``uv run``."""
    i = 0
    while i < len(words):
        word = words[i]
        if _ASSIGNMENT.match(word):
            i += 1
        elif _program(word) in _PREFIX_PROGRAMS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1
        elif _program(word) == "uv" and i + 1 < len(words) and words[i + 1] == "run":
            i += 2
            while i < len(words) and words[i].startswith("-"):
                takes_value = words[i] in _UV_RUN_OPTIONS_WITH_VALUE
                i += 2 if takes_value else 1
        else:
            break
    return words[i:]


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


def _inner_line(words: list[str]) -> str | None:
    """The command line *words* hands to another program to run, if any:
    ``eval``, ``xargs``, ``cmd /c``, ``powershell -Command``. ``sh -c`` and
    ``bash -c`` are unwrapped by :func:`core.permission_rules.wrapped_commands`."""
    program = _program(words[0])
    if program in _RUNS_ITS_ARGUMENTS:
        rest = words[1:]
        if program == "xargs":
            i = 0
            while i < len(rest) and rest[i].startswith("-"):
                i += 2 if rest[i] in _XARGS_OPTIONS_WITH_VALUE else 1
            rest = rest[i:]
        return " ".join(rest) or None
    flags = _COMMAND_FLAGS.get(program)
    if flags is None:
        return None
    for i, word in enumerate(words[1:], start=1):
        if word.lower() in flags:
            return " ".join(words[i + 1 :]) or None
    return None


def _segments(
    command: str, powershell: bool = False
) -> list[tuple[str, str, list[str]]]:
    """``(operator, segment, words)`` for every command *command* runs, the
    ones inside a wrapper included, heredoc text left out."""
    pending = [without_heredoc_bodies(command, powershell=powershell)]
    found: list[tuple[str, str, list[str]]] = []
    steps = 0
    while pending and steps < _MAX_UNWRAP:
        steps += 1
        line = pending.pop()
        pending.extend(pr.wrapped_commands(line))
        for operator, segment in pr.segments_with_leading_operator(line):
            words = _strip_prefixes(_words(segment.split("<<", 1)[0]))
            if not words:
                continue
            found.append((operator, segment, words))
            inner = _inner_line(words)
            if inner:
                pending.append(without_heredoc_bodies(inner, powershell=powershell))
    return found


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


#: Tools whose ``command`` is a shell command line these fences read.
SHELL_TOOLS: Final = frozenset({"Bash", "PowerShell"})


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
