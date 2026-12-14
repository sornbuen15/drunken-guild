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


_HEREDOC: Final = re.compile(r"<<(-?)\s*\\?(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
_HERE_STRING_OPEN: Final = re.compile(r"@['\"]\s*$")
_SHELLS: Final = frozenset({"sh", "bash", "zsh", "dash", "ksh"})


#: A program anywhere on a heredoc's opening line that would run its text as
#: commands: piped into a shell, evaluated, or sourced. Then the text is kept.
_RUNS_TEXT: Final = re.compile(
    r"(?:^|[\s|;&(])(?:sh|bash|zsh|dash|ksh|eval|source|pwsh|powershell|cmd)(?:\.exe)?\b",
    re.IGNORECASE,
)


def _feeds_a_shell(line: str) -> bool:
    return bool(_RUNS_TEXT.search(line))


def without_heredoc_bodies(command: str) -> str:
    """*command* with the text of every heredoc and PowerShell here-string
    removed: that text is data handed to a program, not a command, unless the
    program is itself a shell, whose heredoc body is kept and read."""
    kept: list[str] = []
    end: str | None = None
    strip_tabs = False
    for line in command.split("\n"):
        if end is not None:
            if (line.lstrip("\t") if strip_tabs else line).rstrip("\r") == end:
                end = None
            continue
        kept.append(line)
        heredoc = _HEREDOC.search(line)
        if heredoc and not _feeds_a_shell(line):
            end, strip_tabs = heredoc.group(3), heredoc.group(1) == "-"
        elif _HERE_STRING_OPEN.search(line):
            # The opening quote goes with its body, or the rest of the
            # command would read as one unterminated quoted string.
            end, strip_tabs = line.rstrip()[-1] + "@", False
            kept[-1] = line.rstrip()[:-2]
    return "\n".join(kept)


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


def _segments(command: str) -> list[tuple[str, str, list[str]]]:
    """``(operator, segment, words)`` for every command *command* runs, the
    ones inside a wrapper included, heredoc text left out."""
    pending = [without_heredoc_bodies(command)]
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
                pending.append(without_heredoc_bodies(inner))
    return found


def _commands(command: str) -> list[tuple[str, list[str]]]:
    """``(operator, words)`` for every command *command* runs, wrappers included."""
    return [(operator, words) for operator, _segment, words in _segments(command)]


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


def merges_or_pushes_protected(command: str) -> bool:
    """Whether *command* merges a pull request or pushes to a protected branch."""
    for _operator, words in _commands(command):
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


def feeds_interpreter_stdin(command: str) -> bool:
    """Whether *command* starts Python reading its program from stdin:
    ``python -``, a heredoc into ``python``, or a pipe into a bare ``python``."""
    for operator, segment, words in _segments(command):
        if not _PYTHON.match(_program(words[0])):
            continue
        if _python_reads_stdin(words, "<<" in segment, operator == "|"):
            return True
    return False
