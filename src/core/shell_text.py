"""What a shell reads as code in a command's text: comments and heredoc
bodies left out.

The floor's scanners track quotes and know nothing of comments, so the
apostrophe in ``# don't`` opened a quote for them that never closed, and every
later line was read as quoted text and never checked. :func:`other_readings`
hands the floor the same command without the text a shell ignores.

A reading made here is only ever checked *as well as* the text as typed, never
instead of it. A misread in this module can therefore cost an extra denial; it
cannot let through a command that was denied without it.
"""

from __future__ import annotations

import re
from typing import Final

#: A ``#`` starts a comment only as the first character of a word: at the
#: start of the text, or after one of these.
_BEFORE_A_BASH_WORD: Final = " \t\r\n;&|()<>`"
_BEFORE_A_POWERSHELL_WORD: Final = " \t\r\n;&|(){},"

_HEREDOC: Final = re.compile(
    r"<<(-?)[ \t]*(?:\\?([\w.+-]+)|'([^'\n]+)'|\"([^\"\n]+)\")"
)
_HERE_STRING: Final = re.compile(r"@(['\"])[ \t]*\r?\n")
_ESCAPED_NEWLINE: Final = re.compile(r".\r?\n", re.DOTALL)

#: A program on a heredoc's opening line that runs the body as commands.
_RUNS_ITS_INPUT: Final = re.compile(
    r"(?:^|[\s|;&(/])(?:sh|bash|zsh|dash|ksh|fish|eval|source|pwsh|powershell|cmd)"
    r"(?:\.exe)?\b",
    re.IGNORECASE,
)

#: The brackets that hold code, each with what closes it.
_CLOSES: Final = {"$((": "))", "((": "))", "$(": ")", "(": ")", "${": "}", "`": "`"}
#: Inside these a ``#`` or ``<<`` is an operator, not a comment or a heredoc.
_ARITHMETIC: Final = ("$((", "((")

_BASH_OPENINGS: Final = ("$((", "((", "$(", "(", "${", "$'", "'", '"', "`")
_POWERSHELL_OPENINGS: Final = ("$(", "(", "'", '"')


#: How many shells may each read the next one's heredoc before reading stops.
_MAX_DEPTH: Final = 16


class TooDeep(Exception):
    """Heredocs are nested past :data:`_MAX_DEPTH`, so the innermost text was
    not read. The caller has to refuse: nothing was found because nothing was
    looked at."""


class _Reader:
    """One pass over a command, collecting the part a shell reads as code."""

    def __init__(self, text: str, powershell: bool, depth: int = 0) -> None:
        if depth > _MAX_DEPTH:
            raise TooDeep
        self.depth = depth
        self.text = text
        self.powershell = powershell
        self.escape = "`" if powershell else "\\"
        self.openings = _POWERSHELL_OPENINGS if powershell else _BASH_OPENINGS
        self.before_a_word = (
            _BEFORE_A_POWERSHELL_WORD if powershell else _BEFORE_A_BASH_WORD
        )
        self.out: list[str] = []
        self.stack: list[str] = []
        self.heredocs: list[tuple[str, bool]] = []
        self.line_start = 0
        self.unfinished = False
        self.i = 0

    def read(self) -> str:
        while self.i < len(self.text):
            top = self.stack[-1] if self.stack else ""
            if top in ("'", "$'"):
                self._inside_single(top)
            elif top == '"':
                self._inside_double()
            else:
                self._inside_code(top)
        if self.heredocs or any(opened in ("'", "$'", '"') for opened in self.stack):
            self.unfinished = True
        return "".join(self.out)

    def _keep(self, length: int) -> None:
        self.out.append(self.text[self.i : self.i + length])
        self.i += length

    def _open(self, opening: str) -> None:
        self.stack.append(opening)
        self._keep(len(opening))

    def _close(self, closing: str) -> None:
        self.stack.pop()
        self._keep(len(closing))

    def _inside_single(self, opened: str) -> None:
        char = self.text[self.i]
        if char == "'":
            self._close(char)
        else:
            self._keep(2 if opened == "$'" and char == "\\" else 1)

    def _inside_double(self) -> None:
        char = self.text[self.i]
        if char == self.escape:
            self._keep(2)
        elif char == '"':
            self._close(char)
        elif self.text.startswith("$(", self.i) or char == "`":
            self._open(self._opening())
        else:
            self._keep(1)

    def _opening(self) -> str:
        return next((o for o in self.openings if self.text.startswith(o, self.i)), "")

    def _inside_code(self, top: str) -> None:
        char = self.text[self.i]
        closing = _CLOSES.get(top, "")
        if closing and self.text.startswith(closing, self.i):
            self._close(closing)
        elif char == self.escape:
            self._escaped()
        elif char == "\n":
            self._keep(1)
            self._heredoc_bodies()
            self.line_start = self.i
        elif not (self._skipped_comment(top) or self._skipped_document(top)):
            opening = self._opening()
            if opening:
                self._open(opening)
            else:
                self._keep(1)

    def _escaped(self) -> None:
        """An escaped newline joins two lines; any other escaped character is
        kept with its escape."""
        match = _ESCAPED_NEWLINE.match(self.text, self.i)
        if match is None:
            self._keep(2)
        else:
            self.i = match.end()

    def _skipped_comment(self, top: str) -> bool:
        if self.powershell and self.text.startswith("<#", self.i):
            end = self.text.find("#>", self.i + 2)
            self.unfinished = self.unfinished or end < 0
            self.i = len(self.text) if end < 0 else end + 2
            self.out.append(" ")
            return True
        if self.text[self.i] != "#" or top == "${" or top in _ARITHMETIC:
            return False
        if self.out and self.out[-1][-1:] not in self.before_a_word:
            return False
        end = self.text.find("\n", self.i)
        self.i = len(self.text) if end < 0 else end
        return True

    def _skipped_document(self, top: str) -> bool:
        """A heredoc's operator (its body goes when its line ends), or a whole
        PowerShell here-string."""
        if self.powershell:
            return self._skipped_here_string()
        if top in _ARITHMETIC or not self.text.startswith("<<", self.i):
            return False
        if self.text.startswith("<<<", self.i):
            self._keep(3)
            return True
        match = _HEREDOC.match(self.text, self.i)
        if match is None:
            return False
        delimiter = match.group(2) or match.group(3) or match.group(4)
        self.heredocs.append((delimiter, match.group(1) == "-"))
        self._keep(match.end() - self.i)
        return True

    def _skipped_here_string(self) -> bool:
        match = _HERE_STRING.match(self.text, self.i)
        if match is None:
            return False
        end = self.text.find("\n" + match.group(1) + "@", match.end() - 1)
        if end < 0:
            return False
        self.out.append("$here_string")
        self.i = end + 3
        return True

    def _heredoc_bodies(self) -> None:
        """Leave out the bodies of the heredocs the line just read opened. A
        body that a shell runs is code: it is read as code, and kept."""
        if not self.heredocs:
            return
        runs = _RUNS_ITS_INPUT.search(self.text[self.line_start : self.i])
        while self.heredocs:
            delimiter, strip_tabs = self.heredocs[0]
            body = self._heredoc_body(delimiter, strip_tabs)
            if body is None:
                self.heredocs.clear()
                self.unfinished = True
                return
            self.heredocs.pop(0)
            if runs:
                self.out.append(_Reader(body, False, self.depth + 1).read() + "\n")

    def _heredoc_body(self, delimiter: str, strip_tabs: bool) -> str | None:
        """The text up to the line that is *delimiter*, read past; ``None``,
        and nothing read past, when there is no such line."""
        at = self.i
        while at < len(self.text):
            end = self.text.find("\n", at)
            end = len(self.text) if end < 0 else end
            line = self.text[at:end].rstrip("\r")
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                body = self.text[self.i : at]
                self.i = min(end + 1, len(self.text))
                return body
            at = end + 1
        return None


def _without_unclosed_quotes(text: str) -> str:
    """*text* with every quote that its own line does not close removed, so
    that a quote nothing closes hides no line but its own."""
    lines: list[str] = []
    for line in text.split("\n"):
        kept: list[str] = []
        i = 0
        while i < len(line):
            end = line.find(line[i], i + 1) if line[i] in "'\"" else i
            if end >= 0:
                kept.append(line[i : end + 1])
            i = max(i, end) + 1
        lines.append("".join(kept))
    return "\n".join(lines)


def other_readings(command: str, *, powershell: bool) -> list[str]:
    """*command* as a shell reads it, when that differs from the text as typed.

    When a quote or a heredoc is never closed, where the code is cannot be
    known, so the text is also returned with each line standing on its own.

    Raises :class:`TooDeep` when heredocs are nested too deeply to read.
    """
    reader = _Reader(command, powershell)
    found = [reader.read()]
    if reader.unfinished:
        found.append(_without_unclosed_quotes(command))
    return [text for text in dict.fromkeys(found) if text.strip() and text != command]
