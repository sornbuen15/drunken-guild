"""Whether a tool call would show an agent the text of a secret.

``Read`` on a secret file was always refused, but a shell, a search or an
upload reaches the same file another way. Two questions, each answered from
the text of the call alone:

- :func:`command_shows_secret`: does this shell command open a credential
  store, print a ``.env`` file, or ask a credential program for a value?
- :func:`paths_show_secret`: does any other tool (a read, a search, an upload,
  a file server) name such a file in one of its path fields?

A command that hides what it opens is out of reach: a script file, a path
built from pieces, a copy read later. Keeping the value in 1Password, behind
the owner's unlock, is the protection; this is the warning in front of it.
"""

from __future__ import annotations

import re
from typing import Any, Final, Iterator

from . import hook_fences

#: Where credentials are kept, matched on a lower-case path with forward
#: slashes: the guild's own folder, the sign-in files of the tools an agent
#: works beside, and private keys. No tool has a reason to open one.
_SECRET_STORE: Final = re.compile(
    r"(?:^|/)(?:"
    r"\.drunken(?:/|$)"
    r"|age/keys\.txt$"
    r"|\.credentials\.json$"
    r"|\.codex/auth\.json$"
    r"|\.aws/credentials$"
    r"|\.docker/config\.json$"
    r"|(?:gh|github cli)/hosts\.yml$"
    r"|\.git-credentials$"
    r"|[._]netrc$"
    r"|\.ssh/id_[^/.]+$"
    r")"
)

#: ``.env``, ``.env.local``, ``.env*``, ``.envrc``; not ``.environment``.
_ENV_NAME: Final = re.compile(r"^\.env(?:rc)?(?![a-z0-9])")

#: ``$KEY`` or ``${KEY}``, the shell's own variables and ``$?`` left out.
_LOADED_VARIABLE: Final = re.compile(
    r"\$\{?(?!(?:HOME|PWD|OLDPWD|USER|PATH|SHELL)\b)[A-Za-z_]"
)

#: Endings of a ``.env`` template, which holds no secret.
_ENV_TEMPLATE_ENDINGS: Final = (".example", ".sample", ".template", ".dist")

#: A path written inside code or after ``key=``.
_PATH_IN_TEXT: Final = re.compile(r"""[^\s'"`()<>=@,;|]+""")

#: How an argument with spaces begins when it is a path and not a sentence.
_STARTS_LIKE_A_PATH: Final = re.compile(r"^(?:[~$/.]|[A-Za-z]:)")

#: Programs that may be given a credential store: they never show its text.
_NEVER_SHOWS_CONTENT: Final = frozenset(
    {"ls", "dir", "test", "[", "[[", "stat", "icacls", "chmod", "mkdir"}
    | {"test-path", "get-childitem", "gci", "ssh-add", "ssh-keygen"}
    | {"echo", "printf", "write-output", "write-host"}
)

#: Programs that print the files they are given.
_PRINTS_FILES: Final = frozenset(
    {"cat", "type", "less", "more", "head", "tail", "bat", "get-content", "gc"}
    | {"strings", "xxd", "od", "hexdump", "format-hex", "base64", "nl", "tac"}
    | {"sort", "uniq", "cut", "paste", "diff", "comm", "import-csv"}
    | {"fold", "column", "rev", "pr"}
)

#: Programs that send a file elsewhere, named as `@file` or after an option.
_SENDS_FILES: Final = frozenset({"curl", "wget"})

#: ``find`` lists names, unless it is told to run something on each.
_FIND_RUNS: Final = frozenset({"-exec", "-execdir", "-ok", "-okdir"})

#: Programs that search, and answer with less than the text when asked to.
_SEARCHES: Final = frozenset({"grep", "egrep", "fgrep", "rg"})
_SHOWS_NO_TEXT: Final = re.compile(
    r"^(?:-[a-zA-Z]*[qclL][a-zA-Z]*|--quiet|--silent|--count|--files-with\S*)$"
)

#: Programs whose first argument is a pattern or a script, the rest files.
_PATTERN_THEN_FILES: Final = _SEARCHES | {
    "sed",
    "awk",
    "gawk",
    "jq",
    "select-string",
    "sls",
    "findstr",
}
#: Their options that give the pattern, so that every argument is a file.
_PATTERN_OPTIONS: Final = frozenset(
    {"-e", "-f", "--regexp", "--file", "--expression", "-pattern"}
)
_SEARCH_OPTIONS_WITH_VALUE: Final = frozenset({"-A", "-B", "-C", "-m"})
_AWK_OPTIONS_WITH_VALUE: Final = frozenset({"-F", "-v"})

#: Options after which an interpreter takes its program from the command line.
_INLINE_CODE: Final = re.compile(r"^(?:-[a-zA-Z]?[cerpE]|--eval|--print|-[Cc]ommand)$")
_INTERPRETER: Final = re.compile(
    r"^(?:python[\d.]*w?|py|node|deno|bun|perl|ruby|php|pwsh|powershell)$"
)

#: Code that opens a file or starts another program, rather than only naming
#: or copying the file.
_CODE_READS: Final = re.compile(
    r"open\(|read|get_?contents|parse_ini|highlight_file"
    r"|system|subprocess|exec|spawn|`",
    re.IGNORECASE,
)

#: PowerShell that reads the file named in the parentheses after it.
_READS_WHAT_FOLLOWS: Final = re.compile(
    r"(?:::(?:read|open)\w*|^get-content|^gc|^cat|^type|-path|-raw)$", re.IGNORECASE
)

#: How many ``"$( "$( ... )" )"`` layers are read before the call is denied.
_MAX_QUOTED_LEVELS: Final = 16

#: ``git`` commands that print a file of the repository.
_GIT_PRINTS: Final = frozenset({"show", "diff", "cat-file", "blame"})

#: Words that, side by side, make a credential program print a value.
_PRINTS_CREDENTIAL: Final = {
    "op": (("read",), ("item", "get"), ("document", "get"), ("inject",)),
    "gh": (("auth", "token"),),
    "git": (("credential", "fill"), ("credential-manager", "get")),
    "sops": (("decrypt",),),
    "keyring": (("get",),),
    "aws": (
        ("configure", "export-credentials"),
        ("configure", "get", "aws_secret_access_key"),
        ("secretsmanager", "get-secret-value"),
    ),
}
#: Options that do the same, whatever the command.
_PRINTS_CREDENTIAL_OPTIONS: Final = {
    "op": frozenset({"--no-masking", "--reveal", "--raw"}),
    "gh": frozenset({"--show-token"}),
    "sops": frozenset({"-d", "--decrypt"}),
    "age": frozenset({"-d", "--decrypt"}),
    "security": frozenset({"-w", "-g"}),
}

#: Fields in which a tool that is not a shell names files.
_PATH_FIELDS: Final = frozenset(
    {"path", "paths", "file_path", "file_paths", "notebook_path", "files"}
    | {"uri", "glob"}
)


def _normalized(path: str) -> str:
    return path.strip().strip("'\"").replace("\\", "/").lower()


def _is_secret_store(path: str) -> bool:
    return bool(_SECRET_STORE.search(_normalized(path)))


def _is_env_file(path: str) -> bool:
    name = re.split(r"[/:]", _normalized(path))[-1]
    return bool(_ENV_NAME.match(name)) and not name.endswith(_ENV_TEMPLATE_ENDINGS)


def _inline_code(program: str, arguments: list[str]) -> list[str]:
    """The code *program* is given on its command line."""
    if not _INTERPRETER.match(program):
        return []
    return [
        word
        for before, word in zip(arguments, arguments[1:], strict=False)
        if _INLINE_CODE.match(before)
    ]


def _opens_store(program: str, arguments: list[str]) -> bool:
    """Whether a program that might show it is given a credential store."""
    if program in _NEVER_SHOWS_CONTENT:
        return False
    if program == "find" and not _FIND_RUNS & set(arguments):
        return False
    if program in _PATTERN_THEN_FILES:
        arguments = _files_after_pattern(program, arguments)
    code = _inline_code(program, arguments)
    for before, word in zip(["", *arguments], arguments, strict=False):
        if before == "-i":
            # An identity file: `ssh -i ~/.ssh/id_ed25519 host` uses the key.
            continue
        if "file://" in word and program not in ("curl", "wget"):
            # How the registry refers to a secret without holding it.
            continue
        if word in code or not re.search(r"\s", word):
            paths = [word, *_PATH_IN_TEXT.findall(word)]
        else:
            paths = [word] if _STARTS_LIKE_A_PATH.match(word) else []
        if any(_is_secret_store(path) for path in paths):
            return True
    return False


def _prints_credential(program: str, arguments: list[str]) -> bool:
    """Whether a credential program is asked for a value in the clear."""
    if "--" in arguments:
        # What follows is another program's command, read on its own.
        arguments = arguments[: arguments.index("--")]
    if _PRINTS_CREDENTIAL_OPTIONS.get(program, frozenset()) & set(arguments):
        return True
    if program == "gh" and arguments[:2] == ["auth", "status"] and "-t" in arguments:
        return True
    return any(
        tuple(arguments[i : i + len(wanted)]) == wanted
        for wanted in _PRINTS_CREDENTIAL.get(program, ())
        for i in range(len(arguments))
    )


def _input_files(words: list[str]) -> list[str]:
    """Files fed in with ``<``, with or without a space after it."""
    glued = [word[1:] for word in words if re.match(r"<[^<(]", word)]
    spaced = [
        word for before, word in zip(words, words[1:], strict=False) if before == "<"
    ]
    return glued + spaced


def _without_output_files(arguments: list[str]) -> list[str]:
    """*arguments* without the target of a ``>``, spaces around it or not."""
    return [
        word.split(">", 1)[0]
        for before, word in zip(["", *arguments], arguments, strict=False)
        if not before.endswith(">")
    ]


def _files_after_pattern(program: str, arguments: list[str]) -> list[str]:
    """The files a search or a stream editor reads: every argument after its
    pattern, and the value of an ``--include=`` style option."""
    with_value = (
        _AWK_OPTIONS_WITH_VALUE if "awk" in program else _SEARCH_OPTIONS_WITH_VALUE
    )
    pattern_seen = any(word.lower() in _PATTERN_OPTIONS for word in arguments)
    files: list[str] = []
    skip = False
    for word in arguments:
        if skip:
            skip = False
        elif word.startswith("-"):
            skip = word in with_value or word.lower() in _PATTERN_OPTIONS
            files.append(word.partition("=")[2])
        elif pattern_seen:
            files.append(word)
        else:
            pattern_seen = True
    return files


def _printed_files(program: str, arguments: list[str]) -> list[str]:
    """The files *program* prints."""
    arguments = _without_output_files(arguments)
    if program in _PRINTS_FILES:
        return arguments
    if program in _PATTERN_THEN_FILES:
        if program in _SEARCHES and any(map(_SHOWS_NO_TEXT.match, arguments)):
            return []
        return _files_after_pattern(program, arguments)
    if program in _SENDS_FILES:
        return [
            path
            for word in arguments
            if "file://" in word or not re.search(r"\s|://", word)
            for path in _PATH_IN_TEXT.findall(word)
        ]
    if program == "gh" and arguments[:1] == ["gist"]:
        return arguments
    if program == "git" and _GIT_PRINTS & set(arguments):
        return arguments
    if program == "find" and _FIND_RUNS & set(arguments):
        return arguments
    return [
        path
        for code in _inline_code(program, arguments)
        if _CODE_READS.search(code)
        for path in _PATH_IN_TEXT.findall(code)
    ]


def _prints_piped_files(before: list[str], words: list[str]) -> bool:
    """Whether *words* prints the files whose names *before* pipes to it:
    ``find . -name .env | xargs cat``, ``gci .env | Get-Content``."""
    program = hook_fences.program_name(words[0])
    if program == "xargs":
        names = {hook_fences.program_name(word) for word in words[1:]}
        if not names & (_PRINTS_FILES | _PATTERN_THEN_FILES):
            return False
    elif program not in ("get-content", "gc"):
        return False
    return any(_is_env_file(word) or _is_secret_store(word) for word in before[1:])


def _prints_loaded_variables(command: str, powershell: bool) -> bool:
    """Whether *command* loads a ``.env`` file and then prints variables:
    ``source .env && env``."""
    loaded = False
    for words in hook_fences.words_as_typed(command, powershell):
        if len(words) > 1 and words[0] in ("source", "."):
            loaded = loaded or _is_env_file(words[1])
        elif loaded and words:
            prints_all = words in (["env"], ["set"], ["export"], ["declare"])
            prints_some = words[0] == "printenv" or (
                words[0] in ("export", "declare") and "-p" in words
            )
            echoes_one = words[0] in ("echo", "printf") and any(
                map(_LOADED_VARIABLE.search, words)
            )
            if prints_all or prints_some or echoes_one:
                return True
    return False


def _shows_secret(words: list[str]) -> bool:
    """Whether the one command *words*, its program first, shows a secret."""
    program, arguments = hook_fences.program_name(words[0]), words[1:]
    if _opens_store(program, arguments) or _prints_credential(program, arguments):
        return True
    files = [*_printed_files(program, arguments), *_input_files(words)]
    return any(_is_env_file(part) for file in files for part in file.split(","))


def _powershell_expression_shows_secret(before: list[str], words: list[str]) -> bool:
    """The two PowerShell shapes that hide the program from its first word:
    ``$text = Get-Content .env``, and a file named in the parentheses after it,
    ``[IO.File]::ReadAllText('.env')`` or ``gc (Join-Path . '.env')``."""
    names = [hook_fences.program_name(word) for word in words]
    if "get-content" in names and _shows_secret(words[names.index("get-content") :]):
        return True
    reads_next = bool(before) and bool(_READS_WHAT_FOLLOWS.search(before[-1]))
    return reads_next and any(map(_is_env_file, words))


def _line_shows_secret(command: str, powershell: bool) -> bool:
    """Whether a command of *command* shows a secret, text inside quotes left
    unread."""
    if _prints_loaded_variables(command, powershell):
        return True
    before: list[str] = []
    for operator, segment, words in hook_fences.segments(command, powershell):
        if powershell:
            # A backslash is a path separator there, not an escape.
            words = hook_fences.command_words(segment.replace("\\", "/"))
        if not words:
            continue
        if _shows_secret(words):
            return True
        if operator == "|" and before and _prints_piped_files(before, words):
            return True
        if powershell and _powershell_expression_shows_secret(before, words):
            return True
        before = words
    return False


def command_shows_secret(command: str, powershell: bool = False) -> bool:
    """Whether the shell command *command* would show the text of a secret."""
    level = [command]
    for _depth in range(_MAX_QUOTED_LEVELS):
        if any(_line_shows_secret(text, powershell) for text in level):
            return True
        # `"$(...)"` inside a quoted word is a command of its own.
        deeper = [
            inner
            for text in level
            for words in hook_fences.words_as_typed(text, powershell)
            for inner in (word.partition("$(")[2] for word in words if "$(" in word)
        ]
        if not deeper:
            return False
        level = list(dict.fromkeys(deeper))
    # Nested past anything a person writes, so it was not read to the end.
    return True


def _path_values(value: Any, field: str = "") -> Iterator[str]:
    """Every string *value* holds in a field that names files."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from _path_values(inner, str(key).lower())
    elif isinstance(value, list):
        for inner in value:
            yield from _path_values(inner, field)
    elif isinstance(value, str) and field in _PATH_FIELDS:
        yield value


def paths_show_secret(tool_name: str, tool_input: dict[str, Any]) -> bool:
    """Whether a tool that is not a shell names a secret file. ``Glob`` is left
    out: it lists names and shows no text."""
    if tool_name == "Glob":
        return False
    return any(
        _is_secret_store(path) or _is_env_file(path)
        for path in _path_values(tool_input)
    )
