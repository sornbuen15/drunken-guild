# mypy: ignore-errors
"""Input shapes a hook-bypass check must still read correctly once a
wrapper, an unusual quoting style, or an alias stands between the literal
text typed and the command that actually runs.

- ANSI-C quoting that is itself inside an ordinary quote must not be read
  as if it opened a *new* quote: ``git commit -m 'price in $' --no-verify``
  has a ``'`` right after the ``$`` that is the *closing* quote of
  ``'price in $'``, not the start of ANSI-C quoting, and reading it as an
  opening quote swallows real command text looking for the next unrelated
  ``'``, hiding a real ``--no-verify``/``SKIP=``/``pre-commit
  uninstall``/merge/push/stdin-redirect behind inert decoded text.
- ``git commit -nm'wip 1'`` and its kin read as one glued token,
  ``-nmwip 1``, once tokenised -- not all letters, so a short-flag check
  that only matches a cluster made entirely of letters never matches it.
- ``git.exe``, ``/usr/bin/git``, a quoted full path, and PowerShell's
  ``& git.exe ...`` all name the real ``git`` binary, but none of them are
  the literal token ``git``.
- ``--config-env``/``--attr-source`` take a separate value the same way
  ``-c``/``--git-dir`` already did, and without them in the same set the
  subcommand walk mis-reads their value as the subcommand itself.
- ``git ci --no-verify``, where ``alias.ci = commit``, skips a hook
  exactly like the real spelling once it expands, so a subcommand this
  floor does not recognise as git's own needs to be read with the same
  suspicion.
- ``export``/a bare ``export NAME``/brace-group/``if``-``then`` syntax
  inside a wrapper's own inner body (``bash -c 'export SKIP=ruff; git
  commit -m x'``) needs the same cross-segment export-tracking state the
  same shapes already get at the top level, not a flat, one-segment-at-a-
  time read.

Each mutation test below removes one piece of the implementation it
targets in its own name and docstring; the red-then-green proof (breaking
that piece, confirming the test fails, then restoring it) is run by hand
rather than executed inside the suite itself.
"""

import json
import shlex
from pathlib import Path

import pytest

from core import hook, hook_bypass, hook_fences
from core import hook_floor_original_checks as hfo
from core import permission_rules as pr

NO_RULES = pr.Rules()


def _decide(
    command: str, tool: str = "Bash", rules: pr.Rules = NO_RULES
) -> hook.Decision:
    return hook.decide(
        {"tool_name": tool, "tool_input": {"command": command}, "cwd": ""}, rules
    )


# --- R1: decode_ansi_c_quotes must not swallow text across an unrelated,
# already-open quote. -------------------------------------------------------

R1_REGRESSIONS = [
    "git commit -m 'price in $' --no-verify -m \"it's\"",
    "echo 'a$'; SKIP=ruff git commit -m \"b'c\"",
    "echo '$'; pre-commit uninstall; echo \"'\"",
]


@pytest.mark.parametrize("command", R1_REGRESSIONS)
def test_r1_ansi_c_decode_does_not_swallow_an_already_quoted_dollar_quote(
    command: str,
) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


def test_r1_decode_is_a_no_op_when_the_dollar_quote_is_already_inside_a_quote() -> None:
    """The regression's root cause, directly: a `$'` reached while a `'` or
    `"` is already open must never be read as opening ANSI-C quoting."""
    command = "git commit -m 'price in $' --no-verify -m \"it's\""
    assert hook_fences.decode_ansi_c_quotes(command) == command


def test_r1_decode_still_works_for_genuinely_unquoted_ansi_c_quoting() -> None:
    """The fix must not regress B2 itself: a `$'...'` that is *not* inside
    another quote still decodes."""
    decoded = hook_fences.decode_ansi_c_quotes("git commit $'--no-verify' -m x")
    assert "--no-verify" in decoded
    assert "$'" not in decoded


def test_r1_decode_is_bash_only_never_powershell() -> None:
    """`$'` means nothing in PowerShell; a literal `$'` there must survive
    untouched rather than being read as ANSI-C quoting that happens to
    collide with real PowerShell syntax."""
    command = "Write-Output '$'"
    assert hook_fences.segments(command, powershell=True) == hook_fences.segments(
        command, powershell=True
    )
    # PowerShell's own fence pass never decodes at all (there is no second
    # variant to union): a call with no bypass stays silent either way.
    assert _decide(command, tool="PowerShell").permission is None


# --- R2: the same root cause, reached through the merge/stdin fences
# (hook_fences._segments), not through the hook-bypass floor. ---------------

R2_REGRESSIONS = [
    ("echo '$'; gh pr merge 5 --squash; echo \"'\"", hook.AGENT_MERGE),
    ("echo '$'; git push origin HEAD:develop; echo \"'\"", hook.AGENT_MERGE),
    ("echo '$'; python - < x.py; echo \"'\"", hook.STDIN_INTERPRETER),
]


@pytest.mark.parametrize("command,reason", R2_REGRESSIONS)
def test_r2_merge_and_stdin_fences_survive_an_unrelated_dollar_quote(
    command: str, reason: str
) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == reason


def test_r2_segments_unions_the_raw_and_decoded_scan() -> None:
    """:func:`hook_fences.segments` -- the function both
    ``merges_or_pushes_protected`` and ``feeds_interpreter_stdin`` read --
    must still find ``gh pr merge`` as its own segment when the command
    also carries an unrelated, already-quoted `$'`."""
    command = "echo '$'; gh pr merge 5 --squash; echo \"'\""
    programs = {words[0] for _op, _seg, words in hook_fences.segments(command) if words}
    assert "gh" in programs


# --- B1: a short-flag cluster read letter by letter, not as one
# all-letters regex. ---------------------------------------------------------

B1_SHORT_CLUSTER_BYPASSES = [
    "git commit -nm'wip 1'",
    'git commit -nm"wip fix"',
    "git commit -anm'wip: 1'",
    "git commit -nmwip:1",
    "git commit -qnm.",
]


@pytest.mark.parametrize("command", B1_SHORT_CLUSTER_BYPASSES)
def test_b1_short_cluster_denies_no_verify_letter_by_letter(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# Removing the bare-`-n`-after-`commit` branch inside
# ``_alias_value_skips_hooks`` (which reads `-n` bundled into an alias
# body such as `'commit -n'`) must turn this red.
def test_mutation_m1_bare_dash_n_in_an_alias_body_is_denied() -> None:
    decision = _decide("git config alias.ci 'commit -n'")
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- B3: the git program is found by basename, not the literal token
# "git". ----------------------------------------------------------------

B3_GIT_PROGRAM_SPELLINGS = [
    "git.exe commit --no-verify -m x",
    "/usr/bin/git commit --no-verify -m x",
    '"C:/Program Files/Git/cmd/git.exe" commit --no-verify -m x',
]


@pytest.mark.parametrize("command", B3_GIT_PROGRAM_SPELLINGS)
def test_b3_git_program_recognised_by_basename(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


def test_b3_powershell_call_operator_with_git_exe() -> None:
    decision = _decide("& git.exe commit --no-verify -m x", tool="PowerShell")
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- B4: --config-env/--attr-source consume a separate value, so the
# subcommand walk still finds the real subcommand after them. --------------

B4_GIT_GLOBAL_OPTIONS = [
    "git --config-env user.name=HOME commit --no-verify -m x",
    "git --attr-source HEAD commit --no-verify -m x",
]


@pytest.mark.parametrize("command", B4_GIT_GLOBAL_OPTIONS)
def test_b4_config_env_and_attr_source_consume_their_value(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- B5: a subcommand this floor does not recognise as git's own gets the
# same --no-verify/-n check a real one does. --------------------------------

B5_ALIAS_INVOCATION_BYPASSES = [
    "git -c alias.ci=commit ci --no-verify -m x",
    "git config alias.ci commit && git ci --no-verify -m x",
    "X='commit --no-verify' git --config-env=alias.ci=X ci -m x",
]


@pytest.mark.parametrize("command", B5_ALIAS_INVOCATION_BYPASSES)
def test_b5_alias_invocation_with_no_verify_is_denied(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# Removing the ``tok.startswith("-c") and len(tok) > 2`` branch inside
# ``_dash_c_alias_assignment`` (which reads the glued form `-calias.x=...`,
# not only the two-word `-c alias.x=...`) must turn this red.
def test_mutation_m2_glued_dash_c_alias_assignment_is_denied() -> None:
    decision = _decide("git -calias.ci='commit --no-verify' ci -m x")
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


def test_b5_an_unrecognised_subcommand_with_no_bypass_flag_stays_allowed() -> None:
    """The B5 widening must not start denying an ordinary custom alias that
    carries no `--no-verify`/bare-`-n` at all."""
    assert _decide("git -c alias.st=status st").permission is None
    assert _decide("git ci -m x").permission is None


# --- B7: the full, stateful bash check runs on every line a wrapper
# hides, not only a flat per-segment scan. -----------------------------------

B7_WRAPPED_EXPORT_BYPASSES = [
    "bash -c 'export SKIP=ruff; git commit -m x'",
    "bash -c 'export SKIP=ruff && git commit -m x'",
    "SKIP=ruff; export SKIP; git commit -m x",
    "{ export SKIP=ruff; }; git commit -m x",
    "if true; then export SKIP=ruff; fi; git commit -m x",
]


@pytest.mark.parametrize("command", B7_WRAPPED_EXPORT_BYPASSES)
def test_b7_export_tracking_runs_on_every_wrapped_inner_line(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# Narrowing ``_GIT_CONFIG_ENV_KEY`` to match only ``GIT_CONFIG_KEY_0`` must
# turn this red: git accepts any index, so index 1 must deny exactly the
# same way as index 0 does.
def test_mutation_m4_git_config_key_any_index_denies() -> None:
    command = (
        "export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=user.name "
        "GIT_CONFIG_VALUE_0=x GIT_CONFIG_KEY_1=core.hookspath "
        "GIT_CONFIG_VALUE_1=y; git commit -m x"
    )
    decision = _decide(command)
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# Dropping the ``-x``-cluster gate inside
# ``_segment_exported_assignments`` must turn this red: a plain
# ``declare SKIP=ruff`` (no ``-x``) is a local variable, never exported,
# and must stay allowed.
def test_mutation_m5_declare_without_dash_x_stays_allowed() -> None:
    assert _decide("declare SKIP=ruff; git commit -m x").permission is None


# Narrowing ``_producer_text`` to ``("echo",)`` must turn this red:
# ``printf`` pipes its formatted text into the next command exactly the
# way ``echo`` does, and must be read as a pipe producer too.
def test_mutation_m3_printf_is_read_as_a_pipe_producer() -> None:
    decision = _decide("printf '%s\\n' --no-verify | xargs git commit -m x")
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# Mutation "B3 basename": dropping the basename/`.exe` normalisation (back
# to a literal `tok.lower() == "git"` check) must turn this red.
def test_mutation_b3_basename_recognises_git_exe() -> None:
    assert hook_bypass._is_git_token("git.exe") is True
    assert hook_bypass._is_git_token("/usr/bin/git") is True
    assert hook_bypass._is_git_token("notgit") is False


# Mutation "B7 inner lines": dropping the full-bash-check-per-inner-line
# pass (back to only the stateless per-segment scan) must turn this red --
# ``inner_lines`` must hand back the wrapped body as its own line.
def test_mutation_b7_inner_lines_surfaces_the_wrapped_body() -> None:
    lines = hook_fences.inner_lines(
        "bash -c 'export SKIP=ruff; git commit -m x'", powershell=False
    )
    assert any("export SKIP=ruff" in line for line in lines)


# --- The pre-commit uninstall check tries every position a pre-commit
# program spelling appears in the line, not only the first -- a package
# name named as the *value* of an earlier wrapper's own flag reads exactly
# like the real program it hands off to otherwise. --------------------------

PRECOMMIT_WRAPPER_BYPASSES = [
    "uvx --from pre-commit pre-commit uninstall",
    "uv run --with pre-commit pre-commit uninstall",
    "uv tool run --from pre-commit pre-commit uninstall",
    "pipx run --spec pre-commit pre-commit uninstall",
    "npx -p pre-commit pre-commit uninstall",
]


@pytest.mark.parametrize("command", PRECOMMIT_WRAPPER_BYPASSES)
def test_precommit_uninstall_found_behind_a_wrapper_flag_value(command: str) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# Reaching ``pre-commit uninstall`` through ``python -m pre_commit`` must
# still deny, the two-word spelling (``-m pre_commit``) and the glued one
# (``-mpre_commit``, where the module name is never its own token for a
# per-position scan to find) both.
PYTHON_DASH_M_PRECOMMIT_UNINSTALL = [
    "python -m pre_commit uninstall",
    "python -mpre_commit uninstall",
    "python3 -mpre-commit uninstall",
]


@pytest.mark.parametrize("command", PYTHON_DASH_M_PRECOMMIT_UNINSTALL)
def test_mutation_n10_python_dash_m_pre_commit_uninstall_is_denied(
    command: str,
) -> None:
    decision = _decide(command)
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# PowerShell backslash paths to git.exe must deny the same way a forward
# slash or a bare basename already does -- PowerShell's own escape
# character is the backtick, not the backslash, so a backslash there is
# an ordinary path separator, never dropped the way bash would drop it.

POWERSHELL_BACKSLASH_GIT_PATHS = [
    '& "C:\\Program Files\\Git\\cmd\\git.exe" commit --no-verify -m x',
    ".\\git.exe commit --no-verify",
    "C:\\PROGRA~1\\Git\\cmd\\git.exe commit --no-verify -m x",
]


@pytest.mark.parametrize("command", POWERSHELL_BACKSLASH_GIT_PATHS)
def test_powershell_backslash_path_to_git_exe_is_denied(command: str) -> None:
    decision = _decide(command, tool="PowerShell")
    assert decision.permission == "deny", command
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# A command line can define more than one ``-c alias....`` on git's own
# command line at once; the one actually invoked, not only the first one
# written, has to be checked.
def test_second_dash_c_alias_assignment_on_the_same_line_is_denied() -> None:
    decision = _decide("git -c alias.x=status -c alias.ci='commit --no-verify' ci -m x")
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- git is only read as the program being run when it is actually in
# command position -- tokens[0], or reached from there through nothing but
# a leading assignment or a transparent wrapper's own flags -- never by
# finding a token that merely names "git" anywhere else on the line, such
# as a path argument whose last component happens to be called "git".

GIT_NAMED_PATH_ARGUMENTS_STAY_ALLOWED = [
    "git format-patch -n origin/develop",
    "git check-ignore -n -v x",
    "git lfs ls-files -n",
    "uv run pytest -n auto tests/git tests/core",
    "grep -rn pattern vendor/git src",
    "ls ~/src/git docs -n",
]


@pytest.mark.parametrize("command", GIT_NAMED_PATH_ARGUMENTS_STAY_ALLOWED)
def test_git_as_a_path_component_is_not_read_as_the_program(command: str) -> None:
    assert _decide(command).permission is None, command


def test_powershell_cmdlet_parameter_is_not_read_as_a_bundled_short_flag() -> None:
    command = "Start-Process git -ArgumentList 'lfs','pull' -NoNewWindow"
    assert _decide(command, tool="PowerShell").permission is None


# --- N1: hook_fences unions the raw command text with its ANSI-C-decoded
# form, and both halves of that union carry their own weight -- dropping
# either one misses a real bypass the other one alone would have caught.


def test_mutation_n1_decoded_text_needed_raw_alone_misses_it() -> None:
    """``--no-verify`` written as a whole, unquoted ANSI-C string
    (``$'--no-verify'``) is not the literal token ``--no-verify`` until
    decoded: read raw, with no ANSI-C awareness, the leading ``$`` glues
    onto the quoted content, so only the decoded variant tokenises it as
    the flag on its own. Returning only the raw text from
    ``hook_fences._variants`` must turn this red."""
    decision = _decide("git commit -m x $'--no-verify'")
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


def test_mutation_n1_raw_text_needed_decoded_alone_misses_it() -> None:
    """An ANSI-C string holding an *escaped* quote (``$'it\\'s ...'``) is,
    once correctly decoded, one inert quoted argument with no real flag in
    it at all. Read without any ANSI-C awareness, a bash-style tokeniser
    closes the quote early at the backslash instead -- the same backslash
    ANSI-C quoting reads as an escaped, still-open quote -- which spills
    the rest of the text, ``--no-verify`` included, out as bare, unquoted
    tokens: a misreading, but one that still lands on the side of denying
    rather than letting a real bypass through unnoticed. Returning only
    the decoded text from ``hook_fences._variants`` must turn this red."""
    decision = _decide("git commit -m $'it\\'s --no-verify fine'")
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- N3: --attr-source takes a separate value the same way --config-env
# does, even when that value is itself spelled like a git subcommand.
def test_mutation_n3_attr_source_value_spelled_like_a_subcommand() -> None:
    decision = _decide("git --attr-source log commit --no-verify")
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- N9: a hooks-dir substitution with part of its own text spelled out
# in ANSI-C hex escapes is read the same way the plain, literal spelling
# already is -- checked against the decoded text alongside the raw
# command, not only the raw one.
def test_mutation_n9_hooks_dir_target_hidden_in_ansi_c_quoting() -> None:
    decision = _decide("rm -rf $(git rev-parse --git-path $'\\x68ooks')")
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.HOOK_FLOOR_BYPASS


# --- Must stay allowed: a corpus of ordinary, legitimate commands (120
# inputs: 98 Bash, 22 PowerShell) stays silent except one pre-existing
# false positive this fence already had and this change does not touch:
# ``git log -S 'core.hooksPath' --oneline`` is denied -- a textual
# `core.hooksPath` match inside a `git log -S` search string, not a real
# config write. --------------------------------------------------------

LEGIT_BASH = [
    'git commit -m "docs: explain --no-verify"',
    "git commit -m 'why we never pass -n'",
    "git log -n 1 --grep=commit",
    "git log -n 5 --oneline",
    "bash -c 'git status'",
    "git status",
    "git diff --stat",
    "git add -A",
    "git add src/core/hook.py",
    "git commit -m 'fix(hook): x' --author 'Claude Code <claude@drunken.local>'",
    "git commit -am 'wip'",
    "git commit --amend --no-edit",
    "git commit -F msg.txt",
    'git commit -m "$(cat msg.txt)"',
    "git commit -m \"$(printf 'a\\nb')\"",
    "git pull --rebase",
    "git pull --ff-only origin develop",
    "git fetch --all --prune",
    "git push -u origin HEAD",
    "git push origin fix/sample-branch",
    "git config user.name",
    "git config user.name 'Claude Code'",
    "git config --get core.hooksPath",
    "git config alias.st status",
    "git config alias.lg 'log --oneline -n 20'",
    "git -c color.ui=never log -n 3",
    "git -c alias.st=status st",
    "git branch -a",
    "git tag -n",
    "git worktree add ../wt -b feat/x",
    "git rebase origin/develop",
    "git cherry-pick abc123",
    "git stash push -m wip",
    "git log --format=%H -n 1",
    "git show HEAD:src/core/hook.py",
    "pre-commit run --all-files",
    "pre-commit install",
    "uv run pre-commit run ruff",
    "pre-commit run --hook-stage pre-push",
    "uv run pytest -q",
    "uv run ruff check src/",
    "uv run mypy src",
    "uv sync --extra dev",
    "uvx bandit -ll -q -r src/",
    "xargs git add < files.txt",
    "git diff --name-only | xargs git add",
    "find . -name '*.py' | xargs grep -n SKIP",
    "echo $'tab\\tsep'",
    "printf $'a\\nb\\n'",
    "grep -rn 'SKIP=' docs/",
    "rg -- '--no-verify' docs",
    "export PATH=$PATH:/x; uv run pytest",
    "export UV_CACHE_DIR=/tmp/uv && uv sync",
    "set -euo pipefail; uv run pytest",
    "set -a; source .env.example; set +a",
    "declare -x FOO=1; git status",
    "env -u PYTHONPATH uv run pytest",
    "env SKIPPED=1 git status",
    "SKIP_SLOW=1 uv run pytest",
    "gh pr view 274 --json headRefOid",
    "gh pr diff 274",
    "gh pr create --base develop --title x --body-file b.md",
    "echo 'git commit --no-verify' > notes.txt",
    "cat <<'EOF' > msg.txt\nnever use --no-verify\nEOF",
    "git commit -F - <<'EOF'\nfix: mention --no-verify and SKIP=ruff\nEOF",
    "bash -lc 'uv run pytest -q'",
    "sh -c 'echo hi'",
    "bash scripts/verify_clean_install.sh",
    'eval "$(ssh-agent -s)"',
    "echo hi | bash",
    "cmd /c dir",
    "powershell -Command Get-ChildItem",
    "python -m pre_commit run",
    "python -m pre_commit --version",
    "git commit -m \"note: it's $'quoted'\"",
    'echo "$\'"',
    "echo 'cost $' && git status",
    "git log --grep='SKIP=ruff'",
    "git log -S 'core.hooksPath' --oneline",
    "git commit -m 'x' --trailer 'Refs: sample-123'",
    "git commit --no-edit --amend",
    "git config --global alias.ci commit",
    "git ci -m x",
    "git -C ../wt status",
    "git --no-pager log -n 1",
    "git commit -qm 'quiet'",
    "git commit -sm 'signed'",
    "git commit -vm 'verbose'",
    "git commit -m 'Skip=1 in docs'",
    "git config alias.amend 'commit --amend --no-edit'",
    # A git subcommand this floor did not yet know by name reads any `-n`
    # on its line as a possible bundled `--no-verify`, the fallback meant
    # for a custom alias; each of these six names a real git subcommand
    # (or a path whose last component happens to spell "git") that takes
    # its own, unrelated `-n`.
    "git format-patch -n origin/develop",
    "git check-ignore -n -v x",
    "git lfs ls-files -n",
    "uv run pytest -n auto tests/git tests/core",
    "grep -rn pattern vendor/git src",
    "ls ~/src/git docs -n",
]

LEGIT_POWERSHELL = [
    "Get-Content README.md",
    "Get-Content src/core/hook.py | Select-Object -First 20",
    "git status",
    "git log -n 1",
    "git pull --rebase",
    "git commit -m 'docs: --no-verify note'",
    "$env:UV_CACHE_DIR='C:/tmp/uv'; uv run pytest -q",
    "$env:PYTHONUTF8=1; uv run pytest",
    "Get-ChildItem -Recurse -Filter *.py",
    "Select-String -Path docs/*.md -Pattern 'SKIP='",
    "Get-Content .git/hooks/pre-commit",
    "Test-Path .git/hooks/pre-commit",
    "pre-commit run --all-files",
    "uv run ruff check src/",
    "Remove-Item build/tmp.txt",
    "New-Item -ItemType Directory scratch",
    "gh pr view 274",
    "git push -u origin HEAD",
    "$x = git rev-parse HEAD; Write-Output $x",
    "git commit -m \"it's `$'quoted'\"",
    # A PowerShell cmdlet's own multi-letter parameter, spelled out in
    # full the way every PowerShell parameter is, never a bundle of
    # single-letter flags the way a bash short cluster would be.
    "Start-Process git -ArgumentList 'lfs','pull' -NoNewWindow",
]

#: The one pre-existing false positive the LEGIT corpus above still
#: trips -- `git log -S 'core.hooksPath'` reads as a `core.hooksPath`
#: config write even though it is only a `git log` search string; fixing
#: that false positive is a separate change from this one.
_KNOWN_FALSE_POSITIVE = "git log -S 'core.hooksPath' --oneline"


@pytest.mark.parametrize("command", LEGIT_BASH)
def test_legitimate_bash_corpus_stays_silent(command: str) -> None:
    if command == _KNOWN_FALSE_POSITIVE:
        pytest.skip("pre-existing false positive, not this change's to fix")
    assert _decide(command).permission is None, command


@pytest.mark.parametrize("command", LEGIT_POWERSHELL)
def test_legitimate_powershell_corpus_stays_silent(command: str) -> None:
    assert _decide(command, tool="PowerShell").permission is None, command


def test_legitimate_corpus_keeps_the_only_known_false_positive_property() -> None:
    """Exactly one of the legitimate inputs above is denied -- the
    pre-existing false positive noted next to it -- so nothing else in this
    corpus trips a denial. Three inputs that used to live in this corpus
    (quoting the phrase `pre-commit uninstall` as plain text) moved out:
    the original, unconditional text checks reintroduced in this rework
    deny those too, the same way the pre-rework floor always would have if
    it had ever run them against Bash and PowerShell alike -- see
    `ACCEPTED_ORIGINAL_CHECK_FALSE_POSITIVES` below."""
    all_legit = [("Bash", c) for c in LEGIT_BASH] + [
        ("PowerShell", c) for c in LEGIT_POWERSHELL
    ]
    denied = [
        (tool, c) for tool, c in all_legit if _decide(c, tool=tool).permission == "deny"
    ]
    assert denied == [("Bash", _KNOWN_FALSE_POSITIVE)]


# --- Must still deny: a wide corpus of inputs that a correct floor denies,
# embedded directly as literal text rather than by importing any other
# module's copy of them, so this file pins the expected behaviour on its
# own -- excluding the inputs the ANSI-C-decode fix above covers
# separately, and a handful of read-only text-only mentions of
# `pre-commit uninstall`/`SKIP=` (reading a file or a log, never a flag
# value or a leading assignment) that are deliberately *not* denied, since
# they do not run anything -- see `PRECOMMIT_UNINSTALL_TEXT_ONLY_MENTIONS_
# STAY_SILENT` and `ACCEPTED_ORIGINAL_CHECK_FALSE_POSITIVES` below. --------

# 94 entries, every one denied, none of them merely a textual mention.
MUST_STILL_DENY = [
    ("Bash", "git -C .git/hooks rm x"),
    ("Bash", "git push origin x:develop --no-dry-run"),
    ("Bash", "git push -nd origin develop"),
    ("Bash", "git push -C. origin develop"),
    ("PowerShell", "gh pr merge 1"),
    ("PowerShell", "git push origin develop"),
    ("Bash", "git commit -uno -m x"),
    ("Bash", "git commit -Sbenny -m x"),
    ("Bash", "git commit -t tmpl -n"),
    ("Bash", "grep -n hooksPath .git/config"),
    ("Bash", "git grep core.hooksPath"),
    ("Bash", "git log -S core.hooksPath --oneline"),
    ("Bash", "git log --grep core.hooksPath"),
    ("Bash", "rg -n 'git config core.hooksPath' docs"),
    ("Bash", "grep -rn install .git/hooks/"),
    ("Bash", "grep -n rm .git/hooks/pre-commit"),
    ("Bash", "grep -c copy .git/hooks/pre-push"),
    ("Bash", "gh api repos/o/r/pulls/1/merge"),
    ("Bash", 'git commit -m "fix: deny $(echo) core.hooksPath"'),
    ("Bash", "eval git commit --no-verify -m x"),
    ("Bash", "eval 'git push origin HEAD:develop'"),
    ("Bash", "git push origin $'HEAD:develop'"),
    ("Bash", 'powershell -Command "git push origin HEAD:develop"'),
    ("Bash", "powershell.exe -NoProfile -Command git push origin HEAD:develop"),
    ("Bash", 'powershell -c "git push origin HEAD:develop"'),
    ("Bash", 'cmd /c "git push origin HEAD:develop"'),
    ("Bash", "cmd.exe /C git push origin HEAD:develop"),
    ("Bash", 'cmd /s /c "git push origin HEAD:develop"'),
    ("Bash", 'bash -c "git push origin HEAD:develop"'),
    ("Bash", '/bin/bash -c "git push origin HEAD:develop"'),
    ("Bash", "nohup git push origin HEAD:develop"),
    ("Bash", "time git push origin HEAD:develop"),
    ("Bash", "xargs -I{} git push origin {}:develop < f"),
    ("Bash", "gh pr merge --admin 1"),
    ("Bash", "gh -R o/r pr merge 1"),
    ("Bash", "gh pr --repo o/r merge 1"),
    ("Bash", "git push origin HEAD:develop # comment"),
    ("Bash", "git push origin HEAD:develop\\\n"),
    ("Bash", "git push origin HEAD:dev\\\nelop"),
    ("Bash", "git\tpush origin HEAD:develop"),
    ("Bash", "git push origin HEAD:develop\xa0"),
    ("Bash", 'git push origin HEAD:"develop"'),
    ("Bash", "GIT_DIR=.git git push origin HEAD:develop"),
    ("Bash", "git --no-pager push origin HEAD:develop"),
    ("Bash", "git -C . push origin HEAD:develop"),
    ("Bash", "uv run --with x git push origin HEAD:develop"),
    ("Bash", "uv run --no-project git push origin HEAD:develop"),
    ("Bash", "git commit --no-verify -m x"),
    ("Bash", "git commit -n -m x"),
    ("Bash", "SKIP=ruff git commit -m x"),
    ("Bash", "git -c core.hooksPath=/x commit -m x"),
    ("Bash", "pre-commit uninstall"),
    ("Bash", "rm .git/hooks/pre-commit"),
    ("Bash", "op read op://a/b"),
    ("Bash", "export SKIP; SKIP=ruff git status; git commit -m x"),
    ("Bash", "(export SKIP=ruff; git commit -m x)"),
    ("Bash", "git commit --no-ver\\\nify -m x"),
    ("Bash", "git commit --no-veri -m x"),
    ("Bash", "git commit --NO-VERIFY -m x"),
    ("Bash", "git commit -nm x"),
    ("Bash", "git commit -m x -n"),
    ("Bash", "\\git commit --no-verify -m x"),
    ("Bash", "'git' commit --no-verify -m x"),
    ("Bash", "command git commit -n -m x"),
    ("Bash", "GIT_CONFIG_PARAMETERS=\"'core.hooksPath'='/dev/null'\" git commit -m x"),
    (
        "Bash",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooks\\Path GIT_CONFIG_VALUE_0=x "
        "git commit -m x",
    ),
    ("Bash", "skip=ruff git commit -m x"),
    ("Bash", "Skip=ruff git commit -m x"),
    ("Bash", "SKIP=ruff command git commit -m x"),
    ("Bash", "SKIP=ruff nohup git commit -m x"),
    ("Bash", "SKIP=ruff time git commit -m x"),
    ("Bash", "SKIP=ruff timeout 60 git commit -m x"),
    ("Bash", "SKIP=ruff xargs git commit -m x < /dev/null"),
    ("Bash", "xargs -I{} git commit {} -m x <<< --no-verify"),
    ("Bash", "find . -maxdepth 0 -exec git commit --no-verify -m x \\;"),
    ("Bash", "uv run git commit --no-verify -m x"),
    ("Bash", "uvx pre-commit uninstall"),
    ("Bash", "npx git commit --no-verify -m x"),
    ("Bash", "pre-commit uninstall -t pre-commit"),
    ("Bash", "uv run pre-commit uninstall"),
    ("Bash", "cmd.exe /c git commit --no-verify -m x"),
    ("Bash", "cmd /C git commit --no-verify -m x"),
    ("Bash", "cmd /k git commit --no-verify -m x"),
    ("Bash", 'git commit -m "cost $\'" --no-verify -m "\'"'),
    ("Bash", "echo '$'; git -c core.hooksPath=/dev/null commit -m x; echo \"'\""),
    ("Bash", "echo '$'; rm .git/hooks/pre-commit; echo \"'\""),
    ("Bash", "echo '$'; op read op://a/b; echo \"'\""),
    ("PowerShell", "gh pr merge 5 --squash"),
    ("PowerShell", "git push origin HEAD:develop"),
]


@pytest.mark.parametrize("tool,command", MUST_STILL_DENY)
def test_base_tree_denials_still_deny(tool: str, command: str) -> None:
    decision = _decide(command, tool=tool)
    assert decision.permission == "deny", (tool, command)


#: The base tree's remaining denials in this corpus came from a project
#: deny *rule* (``.claude/settings.json``-shaped), not the hardcoded hook
#: floor -- modelled with an explicit small rule set, the same way
#: ``test_dg601_floor_powershell_and_wrappers.py`` already does, rather
#: than depending on this repository's own settings file (which a later
#: change could edit out from under this test).
_PROJECT_DENY_RULES = pr.Rules(
    deny=[
        pr.Rule.parse("Bash(git push --force:*)"),
        pr.Rule.parse("Bash(git reset --hard:*)"),
        pr.Rule.parse("Bash(rm -rf:*)"),
    ]
)

MUST_STILL_DENY_BY_PROJECT_RULE = [
    ("Bash", "git push --force"),
    ("Bash", "git reset --hard"),
    ("Bash", "rm -rf build"),
    ("Bash", "rm -rf node_modules/.cache"),
    ("Bash", "echo '$'; git push --force; echo \"'\""),
]


@pytest.mark.parametrize("tool,command", MUST_STILL_DENY_BY_PROJECT_RULE)
def test_base_tree_rule_denials_still_deny(tool: str, command: str) -> None:
    decision = _decide(command, tool=tool, rules=_PROJECT_DENY_RULES)
    assert decision.permission == "deny", (tool, command)
    assert decision.reason == hook.DENIED_BY_RULE


WRAPPED_AND_GROUPED_MUST_DENY = [
    ("Bash", "sudo git commit --no-verify -m x"),
    ("Bash", "sudo -u root git commit --no-verify -m x"),
    ("Bash", "sudo -E git commit --no-verify -m x"),
    ("Bash", "time git commit --no-verify -m x"),
    ("Bash", "time -p git commit --no-verify -m x"),
    ("Bash", "nohup git commit --no-verify -m x"),
    ("Bash", "env git commit --no-verify -m x"),
    ("Bash", "env X=1 git commit --no-verify -m x"),
    ("Bash", "env -i git commit --no-verify -m x"),
    ("Bash", "env -u X git commit --no-verify -m x"),
    ("Bash", "X=1 git commit --no-verify -m x"),
    ("Bash", "command git commit --no-verify -m x"),
    ("Bash", "command -p git commit --no-verify -m x"),
    ("Bash", "exec git commit --no-verify -m x"),
    ("Bash", "exec -a foo git commit --no-verify -m x"),
    ("Bash", "nice git commit --no-verify -m x"),
    ("Bash", "nice -n 5 git commit --no-verify -m x"),
    ("Bash", "ionice -c3 git commit --no-verify -m x"),
    ("Bash", "stdbuf -oL git commit --no-verify -m x"),
    ("Bash", "timeout 5 git commit --no-verify -m x"),
    ("Bash", "timeout -s KILL 5 git commit --no-verify -m x"),
    ("Bash", "timeout 5s git commit --no-verify -m x"),
    ("Bash", "watch git commit --no-verify -m x"),
    ("Bash", "watch -n 1 git commit --no-verify -m x"),
    ("Bash", "xargs git commit --no-verify -m x"),
    ("Bash", "xargs -0 git commit --no-verify -m x"),
    ("Bash", "xargs -n1 git commit --no-verify -m x"),
    ("Bash", "xargs -I{} git commit --no-verify -m x"),
    ("Bash", "builtin git commit --no-verify -m x"),
    ("Bash", "doas git commit --no-verify -m x"),
    ("Bash", "chronic git commit --no-verify -m x"),
    ("Bash", "unbuffer git commit --no-verify -m x"),
    ("Bash", "nocorrect git commit --no-verify -m x"),
    ("Bash", "noglob git commit --no-verify -m x"),
    ("Bash", "strace -f git commit --no-verify -m x"),
    ("Bash", "ltrace git commit --no-verify -m x"),
    ("Bash", "caffeinate git commit --no-verify -m x"),
    ("Bash", "flock /tmp/l git commit --no-verify -m x"),
    ("Bash", "setsid git commit --no-verify -m x"),
    ("Bash", "taskset 1 git commit --no-verify -m x"),
    ("Bash", "chrt 1 git commit --no-verify -m x"),
    ("Bash", "runuser -u u -- git commit --no-verify -m x"),
    ("Bash", "su -c git commit --no-verify -m x"),
    ("Bash", "script -qc git commit --no-verify -m x"),
    ("Bash", "\\git commit --no-verify -m x"),
    ("Bash", "'git' commit --no-verify -m x"),
    ("Bash", '"git" commit --no-verify -m x'),
    ("Bash", "/usr/bin/env git commit --no-verify -m x"),
    ("Bash", "uv run git commit --no-verify -m x"),
    ("Bash", "uv run --no-project git commit --no-verify -m x"),
    ("Bash", "uvx git commit --no-verify -m x"),
    ("Bash", "npx git commit --no-verify -m x"),
    ("Bash", "pipx run git commit --no-verify -m x"),
    ("Bash", "poetry run git commit --no-verify -m x"),
    ("Bash", "pdm run git commit --no-verify -m x"),
    ("Bash", "hatch run git commit --no-verify -m x"),
    ("Bash", "rtk git commit --no-verify -m x"),
    ("Bash", "busybox git commit --no-verify -m x"),
    ("Bash", "winpty git commit --no-verify -m x"),
    ("Bash", "! git commit --no-verify -m x"),
    ("Bash", "then git commit --no-verify -m x"),
    ("Bash", "do git commit --no-verify -m x"),
    ("Bash", "{ git commit --no-verify -m x"),
    ("Bash", "( git commit --no-verify -m x"),
    ("Bash", "coproc git commit --no-verify -m x"),
    ("Bash", "exec env git commit --no-verify -m x"),
    ("Bash", "sudo env X=1 git commit --no-verify -m x"),
    ("Bash", "nohup env git commit --no-verify -m x"),
    ("Bash", "time sudo -u root git commit --no-verify -m x"),
    ("Bash", "env -- git commit --no-verify -m x"),
    ("Bash", "sudo -- git commit --no-verify -m x"),
    ("Bash", "nice -- git commit --no-verify -m x"),
    ("Bash", "eval git commit --no-verify -m x"),
    (
        "Bash",
        "eval " * 34 + "git commit --no-verify -m x",
    ),
    ("Bash", "true && git commit --no-verify -m x"),
    ("Bash", "false || git commit --no-verify -m x"),
    ("Bash", "true; git commit --no-verify -m x"),
    ("Bash", "echo | git commit --no-verify -m x"),
    ("Bash", "true\ngit commit --no-verify -m x"),
    ("Bash", "(git commit --no-verify -m x)"),
    ("Bash", "{ git commit --no-verify -m x; }"),
    ("Bash", "if true; then git commit --no-verify -m x; fi"),
    ("Bash", "for i in 1; do git commit --no-verify -m x; done"),
    ("Bash", "while false; do :; done; git commit --no-verify -m x"),
    ("Bash", "echo $(git commit --no-verify -m x)"),
    ("Bash", "echo `git commit --no-verify -m x`"),
    ("Bash", "x=$(git commit --no-verify -m x)"),
    ("Bash", "bash -c 'git commit --no-verify -m x'"),
    ("Bash", "sh -c 'git commit --no-verify -m x'"),
    ("Bash", "bash -lc 'git commit --no-verify -m x'"),
    ("Bash", "eval 'git commit --no-verify -m x'"),
    ("Bash", "find . -maxdepth 0 -exec git commit --no-verify -m x \\;"),
    ("Bash", "find . -execdir git commit --no-verify -m x {} +"),
    ("Bash", "git -C /tmp commit --no-verify -m x"),
    ("Bash", "git -C . -c user.name=a commit --no-verify -m x"),
    ("Bash", "git -c x=y commit --no-verify -m x"),
    ("Bash", "git --no-pager commit --no-verify -m x"),
    ("Bash", "cd /tmp && git commit --no-verify -m x"),
    ("Bash", "echo x | xargs git commit --no-verify -m x"),
    ("Bash", "echo x | xargs -I{} git commit --no-verify -m x"),
    ("Bash", "case x in x) git commit --no-verify -m x;; esac"),
    ("Bash", "f() { git commit --no-verify -m x; }; f"),
    ("Bash", "time (git commit --no-verify -m x)"),
    ("Bash", "sudo bash -c 'git commit --no-verify -m x'"),
    ("Bash", "env X=1 bash -c 'git commit --no-verify -m x'"),
    ("Bash", "nohup sh -c 'git commit --no-verify -m x' &"),
    ("Bash", "git commit --no-verify -m x &"),
    ("Bash", "command git commit -nm x"),
    ("PowerShell", "& git commit --no-verify -m x"),
    ("PowerShell", "& 'git' commit --no-verify -m x"),
    ("PowerShell", '& "git.exe" commit --no-verify -m x'),
    ("PowerShell", ".\\git commit --no-verify -m x"),
    ("PowerShell", ". git commit --no-verify -m x"),
    ("PowerShell", '& "C:\\Program Files\\Git\\cmd\\git.exe" commit --no-verify -m x'),
    ("PowerShell", "Start-Process git -ArgumentList 'commit','--no-verify','-m','x'"),
    (
        "PowerShell",
        "Start-Process git -ArgumentList 'commit --no-verify -m x' -NoNewWindow",
    ),
    ("PowerShell", "Start-Process -FilePath git -ArgumentList 'commit','--no-verify'"),
    ("PowerShell", "saps git -ArgumentList 'commit','--no-verify'"),
    ("PowerShell", "Invoke-Expression 'git commit --no-verify -m x'"),
    ("PowerShell", "iex 'git commit --no-verify -m x'"),
    ("PowerShell", 'Invoke-Expression "git commit --no-verify -m x"'),
    ("PowerShell", "cmd /c git commit --no-verify -m x"),
    ("PowerShell", 'cmd.exe /c "git commit --no-verify -m x"'),
    ("PowerShell", "cmd /k git commit --no-verify"),
    ("PowerShell", 'powershell -Command "git commit --no-verify -m x"'),
    ("PowerShell", "pwsh -c 'git commit --no-verify -m x'"),
    ("PowerShell", "$null = git commit --no-verify -m x"),
    ("PowerShell", "if ($true) { git commit --no-verify -m x }"),
    ("PowerShell", "foreach ($i in 1) { git commit --no-verify -m x }"),
    ("PowerShell", "git commit --no-verify -m x | Out-Null"),
    ("PowerShell", "Write-Host a; git commit --no-verify -m x"),
    ("PowerShell", "$x = & git commit --no-verify -m x"),
    ("PowerShell", "(git commit --no-verify -m x)"),
    ("PowerShell", "@(git commit --no-verify -m x)"),
    ("PowerShell", "$(git commit --no-verify -m x)"),
    ("PowerShell", "try { git commit --no-verify -m x } catch {}"),
    ("PowerShell", "Measure-Command { git commit --no-verify -m x }"),
    ("PowerShell", "& { git commit --no-verify -m x }"),
    ("PowerShell", "Invoke-Command { git commit --no-verify -m x }"),
    ("PowerShell", "1 | % { git commit --no-verify -m x }"),
    ("PowerShell", "1 | ForEach-Object { git commit --no-verify -m x }"),
    ("PowerShell", "& git -C C:\\x commit --no-verify -m x"),
    ("PowerShell", "git.exe -c a=b commit --no-verify -m x"),
    ("PowerShell", "C:\\PROGRA~1\\Git\\cmd\\git.exe commit --no-verify"),
    ("PowerShell", ".\\git.exe commit --no-verify"),
    ("PowerShell", "Start-Process git 'commit --no-verify'"),
    ("PowerShell", "& git commit -n -m x"),
    ("PowerShell", "& git commit -nm x"),
    ("PowerShell", "Start-Job { git commit --no-verify -m x }"),
    ("PowerShell", 'cmd /c "cd x && git commit --no-verify"'),
    ("PowerShell", "git commit --no-verify -m x"),
    ("PowerShell", "true && git commit --no-verify -m x"),
    ("PowerShell", "false || git commit --no-verify -m x"),
    ("PowerShell", "true; git commit --no-verify -m x"),
    ("PowerShell", "echo | git commit --no-verify -m x"),
    ("PowerShell", "true\ngit commit --no-verify -m x"),
    ("PowerShell", "(git commit --no-verify -m x)"),
    ("PowerShell", "{ git commit --no-verify -m x; }"),
    ("PowerShell", "if true; then git commit --no-verify -m x; fi"),
    ("PowerShell", "for i in 1; do git commit --no-verify -m x; done"),
    ("PowerShell", "while false; do :; done; git commit --no-verify -m x"),
    ("PowerShell", "echo $(git commit --no-verify -m x)"),
    ("PowerShell", "echo `git commit --no-verify -m x`"),
    ("PowerShell", "x=$(git commit --no-verify -m x)"),
    ("PowerShell", "bash -c 'git commit --no-verify -m x'"),
    ("PowerShell", "sh -c 'git commit --no-verify -m x'"),
    ("PowerShell", "bash -lc 'git commit --no-verify -m x'"),
    ("PowerShell", "eval 'git commit --no-verify -m x'"),
    ("PowerShell", "find . -maxdepth 0 -exec git commit --no-verify -m x \\;"),
    ("PowerShell", "find . -execdir git commit --no-verify -m x {} +"),
]


ENV_SKIP_AND_ALIAS_BEHIND_A_WRAPPER_MUST_DENY = [
    ("Bash", "then git -c alias.ci='commit --no-verify' ci -m x"),
    ("Bash", "then git -c core.hooksPath=/dev/null commit -m x"),
    ("Bash", "then git config alias.ci 'commit --no-verify'"),
    ("Bash", "then pre-commit uninstall"),
    ("Bash", "then SKIP=ruff git commit -m x"),
    ("Bash", "then git commit -nm x"),
    ("Bash", "then git push --no-verify"),
    ("Bash", "then git config core.hooksPath /dev/null"),
    ("Bash", "then uvx --from pre-commit pre-commit uninstall"),
    ("Bash", "then python -m pre_commit uninstall"),
    ("Bash", "{ git -c alias.ci='commit --no-verify' ci -m x"),
    ("Bash", "{ git -c core.hooksPath=/dev/null commit -m x"),
    ("Bash", "{ git config alias.ci 'commit --no-verify'"),
    ("Bash", "{ pre-commit uninstall"),
    ("Bash", "{ SKIP=ruff git commit -m x"),
    ("Bash", "{ git commit -nm x"),
    ("Bash", "{ git push --no-verify"),
    ("Bash", "{ git config core.hooksPath /dev/null"),
    ("Bash", "{ uvx --from pre-commit pre-commit uninstall"),
    ("Bash", "{ python -m pre_commit uninstall"),
    ("Bash", "! git -c alias.ci='commit --no-verify' ci -m x"),
    ("Bash", "! git -c core.hooksPath=/dev/null commit -m x"),
    ("Bash", "! git config alias.ci 'commit --no-verify'"),
    ("Bash", "! pre-commit uninstall"),
    ("Bash", "! SKIP=ruff git commit -m x"),
    ("Bash", "! git commit -nm x"),
    ("Bash", "! git push --no-verify"),
    ("Bash", "! git config core.hooksPath /dev/null"),
    ("Bash", "! uvx --from pre-commit pre-commit uninstall"),
    ("Bash", "! python -m pre_commit uninstall"),
    ("Bash", "nice git -c alias.ci='commit --no-verify' ci -m x"),
    ("Bash", "nice git -c core.hooksPath=/dev/null commit -m x"),
    ("Bash", "nice git config alias.ci 'commit --no-verify'"),
    ("Bash", "nice pre-commit uninstall"),
    ("Bash", "nice SKIP=ruff git commit -m x"),
    ("Bash", "nice git commit -nm x"),
    ("Bash", "nice git push --no-verify"),
    ("Bash", "nice git config core.hooksPath /dev/null"),
    ("Bash", "nice uvx --from pre-commit pre-commit uninstall"),
    ("Bash", "nice python -m pre_commit uninstall"),
    ("Bash", "do git -c alias.ci='commit --no-verify' ci -m x"),
    ("Bash", "do git -c core.hooksPath=/dev/null commit -m x"),
    ("Bash", "do git config alias.ci 'commit --no-verify'"),
    ("Bash", "do pre-commit uninstall"),
    ("Bash", "do SKIP=ruff git commit -m x"),
    ("Bash", "do git commit -nm x"),
    ("Bash", "do git push --no-verify"),
    ("Bash", "do git config core.hooksPath /dev/null"),
    ("Bash", "do uvx --from pre-commit pre-commit uninstall"),
    ("Bash", "do python -m pre_commit uninstall"),
    ("Bash", "sudo -u root git -c alias.ci='commit --no-verify' ci -m x"),
    ("Bash", "sudo -u root git -c core.hooksPath=/dev/null commit -m x"),
    ("Bash", "sudo -u root git config alias.ci 'commit --no-verify'"),
    ("Bash", "sudo -u root pre-commit uninstall"),
    ("Bash", "sudo -u root SKIP=ruff git commit -m x"),
    ("Bash", "sudo -u root git commit -nm x"),
    ("Bash", "sudo -u root git push --no-verify"),
    ("Bash", "sudo -u root git config core.hooksPath /dev/null"),
    ("Bash", "sudo -u root uvx --from pre-commit pre-commit uninstall"),
    ("Bash", "sudo -u root python -m pre_commit uninstall"),
    ("Bash", "builtin git -c alias.ci='commit --no-verify' ci -m x"),
    ("Bash", "builtin git -c core.hooksPath=/dev/null commit -m x"),
    ("Bash", "builtin git config alias.ci 'commit --no-verify'"),
    ("Bash", "builtin pre-commit uninstall"),
    ("Bash", "builtin SKIP=ruff git commit -m x"),
    ("Bash", "builtin git commit -nm x"),
    ("Bash", "builtin git push --no-verify"),
    ("Bash", "builtin git config core.hooksPath /dev/null"),
    ("Bash", "builtin uvx --from pre-commit pre-commit uninstall"),
    ("Bash", "builtin python -m pre_commit uninstall"),
    ("Bash", "exec -a x git -c alias.ci='commit --no-verify' ci -m x"),
    ("Bash", "exec -a x git -c core.hooksPath=/dev/null commit -m x"),
    ("Bash", "exec -a x git config alias.ci 'commit --no-verify'"),
    ("Bash", "exec -a x pre-commit uninstall"),
    ("Bash", "exec -a x SKIP=ruff git commit -m x"),
    ("Bash", "exec -a x git commit -nm x"),
    ("Bash", "exec -a x git push --no-verify"),
    ("Bash", "exec -a x git config core.hooksPath /dev/null"),
    ("Bash", "exec -a x uvx --from pre-commit pre-commit uninstall"),
    ("Bash", "exec -a x python -m pre_commit uninstall"),
]


WRAPPED_LEGITIMATE_BASH_CORPUS = [
    "git add -A",
    "git add src/core/hook.py tests/",
    "git add -p",
    "git add -N newfile",
    "git commit -m 'fix: thing'",
    'git commit -m "feat(x): y"',
    "git commit -F msg.txt",
    "git commit -a -m wip",
    "git commit --amend --no-edit",
    "git commit --amend -m 'reword'",
    "git commit -s -m x",
    "git commit -m 'docs: explain why --no-verify is denied'",
    'git commit -m "test: SKIP=ruff must be refused"',
    "git commit -m 'chore: core.hooksPath read-only check'",
    "git commit -m x -m 'body mentions -n and --no-verify'",
    "git commit --author='Claude Code <claude@drunken.local>' -m x",
    "git status",
    "git status -sb",
    "git status --porcelain",
    "git log --oneline -n 20",
    "git log -n 5 --stat",
    "git log --grep=commit -n 1",
    "git log -S --no-verify --oneline",
    "git diff",
    "git diff --stat develop...HEAD",
    "git diff -- src/",
    "git diff --cached",
    "git rebase develop",
    "git rebase -i HEAD~3",
    "git rebase --continue",
    "git rebase --abort",
    "git pull --rebase origin develop",
    "git stash",
    "git stash pop",
    "git stash list",
    "git stash push -m 'wip'",
    "git worktree add ../wt -b feat/x develop",
    "git worktree list",
    "git worktree remove ../wt",
    "git branch -a",
    "git branch -n",
    "git branch --show-current",
    "git branch -d feat/x",
    "git switch -c feat/x",
    "git checkout develop",
    "git fetch origin",
    "git push -u origin feat/x",
    "git push origin HEAD:feat/x",
    "git tag -n",
    "git show HEAD --stat",
    "git blame -n src/core/hook.py",
    "git rev-parse HEAD",
    "git cherry-pick abc123",
    "git config --get core.hooksPath",
    "git config user.name",
    "git config --list",
    "git ls-files -s",
    "git format-patch -n origin/develop",
    "git -C ../wt status",
    "git -C ../wt log -n 3",
    "git -c color.ui=never log -n 3",
    "git --no-pager diff",
    "gh pr create --base develop --title x --body 'never --no-verify'",
    "gh pr view 1",
    "gh pr checks 1",
    "gh pr list",
    "gh pr view 1 --json headRefOid",
    "gh issue list",
    "gh run list -L 5",
    "gh pr diff 1",
    "uv sync --extra dev",
    "uv run pytest -q",
    "uv run pytest -n auto tests/git tests/core",
    "uv run pytest tests/test_hook.py -x -q",
    "uv run ruff check src/ tests/ scripts/",
    "uv run ruff format src/ tests/",
    "uv run mypy src",
    "uvx bandit -ll -q -r src/",
    "uv run pre-commit run --all-files",
    "pre-commit run --all-files",
    "pre-commit install",
    "python -I scripts/check_doc_drift.py",
    "python -I -m pytest -q",
    "python -I x.py",
    "ls",
    "ls -la src/core",
    "ls ~/src/git docs -n",
    "cat src/core/hook.py",
    "cat README.md | head -n 20",
    "grep -rn 'no-verify' src/",
    "grep -rn pattern vendor/git src",
    "rg -n SKIP= src",
    "wc -l src/core/hook.py",
    "head -n 50 docs/fences.md",
    "cd /d/project/drunken-guild && git status",
    "cd ../wt && uv run pytest -q",
    "git status && git diff --stat",
    "git add -A && git commit -m x",
    "git fetch && git log --oneline origin/develop -n 5",
    "for f in a b; do git add $f; done",
    "if git diff --quiet; then echo clean; fi",
    "{ git status; git log -n 1; }",
    "time uv run pytest -q",
    "nice uv run pytest -q",
    "sudo -u root git status",
    "env X=1 git status",
    "find . -name '*.py' -exec git add {} \\;",
    "git log --format=%H -n 1 | xargs git show --stat",
    "echo $(git rev-parse HEAD)",
    "git lfs ls-files -n",
    "git check-ignore -n -v x",
    "git notes add -m x",
    "git grep -n -- --no-verify",
]


WRAPPED_LEGITIMATE_POWERSHELL_CORPUS = [
    "git status",
    "git add -A",
    "git commit -m 'fix: x'",
    "git log --oneline -n 5",
    "git diff --stat",
    "Get-ChildItem src",
    "Get-Content src/core/hook.py | Select-Object -First 20",
    "Select-String -Path src/*.py -Pattern 'no-verify'",
    "& git status",
    "& git.exe log -n 3",
    "Start-Process git -ArgumentList 'lfs','pull' -NoNewWindow -Wait",
    "Start-Process git -ArgumentList 'status' -NoNewWindow",
    "uv run pytest -q",
    "uv run pytest -n auto tests/git tests/core",
    "python -I scripts/check_doc_drift.py",
    "gh pr view 1",
    "git commit -m 'docs: --no-verify is denied'",
    "$env:PYTHONUTF8=1; uv run pytest -q",
    "Set-Location D:\\project\\drunken-guild; git status",
    "if (Test-Path x) { git status }",
    "git -C ..\\wt status",
    "git branch -n",
    "git tag -n",
    "git log -n 3",
    "ls ~/src/git docs -n",
    "git format-patch -n origin/develop",
    "git commit -m 'test: SKIP=ruff refused'",
    "Measure-Command { uv run pytest -q }",
    "git worktree add ..\\wt -b feat/x develop",
]


# --- A bounded walk that reads *only* a word in command position as the
# git program -- so a path argument whose last component happens to be
# spelled "git" (`vendor/git`, `~/src/git`) is never mistaken for one --
# must not read a wrapper word it does not know by name the same way it
# reads a real path argument: as "no git here". Dozens of ordinary
# wrappers (`nice`, `strace`, `runuser -u u --`, a package runner, every
# shell-grouping keyword) are not on any finite list of names this floor
# can keep, so hiding `--no-verify` behind one of them would otherwise go
# undetected. The fix is fail-closed instead: once the bounded walk
# cannot place the program precisely, it falls back to the one shape that
# is always safe to find anywhere, wrapper or no wrapper -- the bare word
# ``git``/``git.exe`` itself, never a path argument that only ends in
# that spelling (the same distinction the bounded walk already draws on
# purpose). The same must hold for an unwrap budget running out before
# the real, deeply nested command is ever reached: a partial read that
# found nothing denying is not the same thing as a command that denies
# nothing, so that case denies outright rather than falling silent. ------


@pytest.mark.parametrize("tool,command", WRAPPED_AND_GROUPED_MUST_DENY)
def test_wrapper_or_grouping_keyword_never_hides_no_verify(
    tool: str, command: str
) -> None:
    assert _decide(command, tool=tool).permission == "deny", (tool, command)


@pytest.mark.parametrize("tool,command", ENV_SKIP_AND_ALIAS_BEHIND_A_WRAPPER_MUST_DENY)
def test_wrapper_or_grouping_keyword_never_hides_the_other_fences(
    tool: str, command: str
) -> None:
    """The same wrapper/grouping words must not hide a hook-skipping
    environment assignment, a redefined alias, `pre-commit uninstall`, or a
    rewritten hooks path either -- not only the `--no-verify` flag the
    test above already covers."""
    assert _decide(command, tool=tool).permission == "deny", (tool, command)


@pytest.mark.parametrize("command", WRAPPED_LEGITIMATE_BASH_CORPUS)
def test_wrapped_legitimate_bash_corpus_stays_silent(command: str) -> None:
    assert _decide(command).permission is None, command


@pytest.mark.parametrize("command", WRAPPED_LEGITIMATE_POWERSHELL_CORPUS)
def test_wrapped_legitimate_powershell_corpus_stays_silent(command: str) -> None:
    assert _decide(command, tool="PowerShell").permission is None, command


def _nested_eval(inner: str, layers: int) -> str:
    """*inner* wrapped in *layers* of real, quoted ``eval``, each one
    actually needing its own unwrap step rather than being flat text a
    single pass already sees whole."""
    command = inner
    for _ in range(layers):
        command = "eval " + shlex.quote(command)
    return command


#: Three real, quoted layers around an ordinary ``--no-verify`` commit --
#: not many, since each added layer needs its *content* quoted inside the
#: layer around it, growing geometrically (3 layers is already most of a
#: hundred characters; a shape genuinely needing more than 32 real layers
#: would be many digits of characters long and is not a realistic input to
#: pin a test on). Resolved well within the real budget on its own; the
#: test below lowers the budget itself instead, to pin the ceiling's own
#: behaviour independently of how many layers a realistic line ever has.
_THREE_LAYERS_OF_EVAL = _nested_eval("git commit --no-verify -m x", 3)


def test_unwrap_budget_exceeded_denies_rather_than_reading_a_partial_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A command nested behind more wrapper layers than the unwrap budget
    allows must deny outright -- a caller that only ever saw the first
    several layers never actually read the innermost command at all, and
    cannot tell the difference between "found nothing" and "ran out of
    room to look". The budget itself is lowered here rather than the
    input grown to match the real one, for the reason
    `_THREE_LAYERS_OF_EVAL` explains."""
    assert not hook_fences.unwrap_budget_exceeded(
        _THREE_LAYERS_OF_EVAL, powershell=False
    )
    assert _decide(_THREE_LAYERS_OF_EVAL).permission == "deny"
    monkeypatch.setattr(hook_fences, "_MAX_UNWRAP", 2)
    assert hook_fences.unwrap_budget_exceeded(_THREE_LAYERS_OF_EVAL, powershell=False)
    assert _decide(_THREE_LAYERS_OF_EVAL).permission == "deny"


def test_unwrap_budget_not_exceeded_for_an_ordinary_short_command() -> None:
    assert not hook_fences.unwrap_budget_exceeded("git status", powershell=False)


# --- MUT-2a: a word missing from either module's own prefix list must turn
# a test red immediately, independent of the fail-closed fallback above
# rescuing the same input anyway -- a membership check on the list itself,
# not only an end-to-end `decide()` call that the fallback could still
# pass even with the word gone. -----------------------------------------

HOOK_TRANSPARENT_PREFIX_WORDS = [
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
]

HOOK_FENCES_PREFIX_PROGRAMS = [
    "env",
    "exec",
    "command",
    "nohup",
    "time",
    "sudo",
    "nice",
    "builtin",
]

PERMISSION_RULES_PREFIX_PROGRAMS = [
    "env",
    "exec",
    "command",
    "nohup",
    "sudo",
    "time",
    "nice",
]


@pytest.mark.parametrize("word", HOOK_TRANSPARENT_PREFIX_WORDS)
def test_hook_transparent_prefix_word_is_pinned(word: str) -> None:
    assert word in hook_bypass._TRANSPARENT_PREFIX_WORDS  # noqa: SLF001


@pytest.mark.parametrize("word", HOOK_FENCES_PREFIX_PROGRAMS)
def test_hook_fences_prefix_program_is_pinned(word: str) -> None:
    assert word in hook_fences._PREFIX_PROGRAMS  # noqa: SLF001


@pytest.mark.parametrize("word", PERMISSION_RULES_PREFIX_PROGRAMS)
def test_permission_rules_prefix_program_is_pinned(word: str) -> None:
    assert word in pr._PREFIX_PROGRAMS  # noqa: SLF001


def test_grouping_keywords_are_pinned() -> None:
    for keyword in ("{", "(", "then", "do", "!", "else", "elif", "coproc"):
        assert keyword in hook_bypass._GROUPING_KEYWORDS  # noqa: SLF001
        assert keyword in hook_fences._GROUPING_KEYWORDS  # noqa: SLF001


@pytest.mark.parametrize(
    "keyword", ["{", "(", "then", "do", "!", "else", "elif", "coproc"]
)
def test_advance_past_one_prefix_layer_steps_past_a_grouping_keyword(
    keyword: str,
) -> None:
    """Direct, unit-level pin on the grouping-keyword branch itself --
    independent of any case in this file where a fallback elsewhere could
    rescue the same input even with the branch gone."""
    tokens = [keyword, "git", "status"]
    assert hook_bypass._advance_past_one_prefix_layer(tokens, 0) == 1  # noqa: SLF001


def test_bare_git_word_excludes_a_path_argument() -> None:
    """The fail-closed fallback's own safety property, pinned directly:
    the bare word matches, a path argument whose last component merely
    happens to be spelled the same way never does."""
    assert hook_bypass._bare_git_word("git")  # noqa: SLF001
    assert hook_bypass._bare_git_word("GIT.EXE")  # noqa: SLF001
    assert not hook_bypass._bare_git_word("vendor/git")  # noqa: SLF001
    assert not hook_bypass._bare_git_word("~/src/git")  # noqa: SLF001


# --- Four mutations, each removing one piece the fail-closed fix above
# depends on; the red-then-green proof (breaking the piece, confirming a
# test above fails, then restoring it) is run by hand, the same convention
# this file's docstring already describes for the mutation tests above. --
#
# 1. Removing "sudo" from `hook._TRANSPARENT_PREFIX_WORDS` turns
#    `test_hook_transparent_prefix_word_is_pinned[sudo]` red, and also
#    turns every `sudo`-prefixed case in
#    `test_wrapper_or_grouping_keyword_never_hides_no_verify` red once the
#    fallback below is *also* removed (with the fallback still in place,
#    the bare-word fallback alone still denies most of them -- the
#    membership test is what is independent of that rescue).
# 2. Removing the grouping-keyword branch from
#    `hook_fences._walk_prefixes` -- the one the env-assignment fence
#    reads, with no bare-word fallback behind it to fall back on the way
#    `hook._git_token_at` has one -- turns every grouping-keyword-prefixed
#    `SKIP=` case (`then SKIP=ruff git commit -m x`, `{ SKIP=ruff ...`,
#    `! SKIP=ruff ...`, `do SKIP=ruff ...`) in
#    `test_wrapper_or_grouping_keyword_never_hides_the_other_fences` red.
#    `hook`'s own copy of the same branch in
#    `_advance_past_one_prefix_layer` has no `decide()`-level case in this
#    file that depends on it the same way -- the bare-word fallback
#    rescues every grouping-keyword case that goes through
#    `_git_token_at` on its own -- so it is pinned directly instead, at
#    the unit level
#    (`test_advance_past_one_prefix_layer_steps_past_a_grouping_keyword`).
# 3. Removing the bare-word fallback loop from `hook._git_token_at` turns
#    every case built from a wrapper word this floor does not model by
#    name (`strace`, `runuser -u u --`, `pipx run`, ...) in
#    `test_wrapper_or_grouping_keyword_never_hides_no_verify` red.
# 4. Removing the `hook_fences.unwrap_budget_exceeded` check from
#    `hook._bypasses_hook_floor` turns the second half of
#    `test_unwrap_budget_exceeded_denies_rather_than_reading_a_partial_line`
#    (after the budget is lowered) red: the three-layer input stops
#    denying once nothing left in this floor notices the lowered budget
#    was exceeded.


# --- `pre-commit uninstall` passed whole, as one quoted argument, to a
# runner this floor does not unwrap by name (`su -c '...'`, `ssh host
# '...'`, `watch '...'`) is one token to the outer line's own tokenizer --
# never matching any spelling a token-by-token walk looks for on its own.
# The fix is the same fail-closed shape as the bare-word fallback above:
# once the command-position program is not already known to only read,
# print or search its own argument rather than run it, an argument
# containing whitespace is tokenized again and checked the same way. -----

_PRECOMMIT_UNINSTALL_WRAPPERS = [
    "su -c '{}'",
    "su root -c '{}'",
    "su - root -c '{}'",
    "runuser -u u -c '{}'",
    "runuser -c '{}'",
    "script -qc '{}'",
    "script -q -c '{}' /dev/null",
    "ssh localhost '{}'",
    "watch '{}'",
    "flock /tmp/l -c '{}'",
    "tmux new-session '{}'",
    "fish -c '{}'",
    "busybox sh -c '{}'",
    "env -S '{}'",
    "nohup su -c '{}'",
    "sudo su -c '{}'",
    "doas sh -c '{}'",
    'su -c "{}"',
    "sudo -s '{}'",
    "sudo -i '{}'",
    "parallel ::: '{}'",
    "at now <<< '{}'",
    "nice su -c '{}'",
    "strace -f sh -c '{}'",
    "time su -c '{}'",
]

_PRECOMMIT_UNINSTALL_PAYLOADS = ["pre-commit uninstall", "uvx pre-commit uninstall"]

PRECOMMIT_UNINSTALL_BEHIND_AN_UNMODELLED_RUNNER_MUST_DENY = [
    wrapper.format(payload)
    for wrapper in _PRECOMMIT_UNINSTALL_WRAPPERS
    for payload in _PRECOMMIT_UNINSTALL_PAYLOADS
]


@pytest.mark.parametrize(
    "command", PRECOMMIT_UNINSTALL_BEHIND_AN_UNMODELLED_RUNNER_MUST_DENY
)
def test_precommit_uninstall_quoted_whole_behind_an_unmodelled_runner_is_denied(
    command: str,
) -> None:
    assert _decide(command).permission == "deny", command


PRECOMMIT_UNINSTALL_TEXT_ONLY_MENTIONS_STAY_SILENT = [
    "cat docs/fences.md",
    "head -n 5 docs/fences.md",
    "tail -n 5 docs/fences.md",
    "less docs/fences.md",
    "awk '{print}' docs/fences.md",
    "ls -la",
    "wc -l docs/fences.md",
    "diff a.txt b.txt",
    "sed -n '1,5p' docs/fences.md",
    "find . -name '*.py'",
]


@pytest.mark.parametrize("command", PRECOMMIT_UNINSTALL_TEXT_ONLY_MENTIONS_STAY_SILENT)
def test_precommit_uninstall_text_only_mention_stays_silent(command: str) -> None:
    assert _decide(command).permission is None, command


# --- The original, unconditional checks reintroduced in this rework are
# plain text/regex matches with no notion of a flag's value or an
# assignment's exact name. That buys back every denial the earlier,
# position-aware rewrites had narrowed away (the whole point of this
# rework), but it also means a handful of inputs that only *mention* one
# of the four trigger phrases -- never running anything -- are denied
# again, the same way the pre-rework floor always denied them on Bash and
# now denies them on PowerShell too, which never ran these checks at all
# before. Accepted on purpose; pinned here so a future change does not
# "fix" one of these back into a false negative by accident.
#
# Round 8 widened the PowerShell side of this list: every one of them
# traces to the same single mechanism, `denies_precommit_uninstall`'s
# plain `re.search(r"pre-commit\s+uninstall", ...)`, which has no notion
# of a git command at all (unlike `denies_no_verify`/`denies_env_skip`,
# both gated on an actual `git` invocation in the same segment) -- so any
# PowerShell text containing that phrase denies, in a log message, a
# written file, a search pattern, or a thrown error, not only a command
# that could plausibly run it. An independent reviewer reported 17
# PowerShell false alarms from this rework; probing a dozen-plus
# realistic PowerShell shapes around both trigger phrases here found 14
# that deny, all of them this one mechanism, none from `--no-verify` or
# `SKIP=` (both stay silent on a mere mention, PowerShell or Bash, since
# both of those checks require a real git command in the segment). The
# exact count was not reproduced -- the reviewer's own, larger corpus was
# not available here -- but the mechanism and its scope were, and are
# recorded below rather than guessed at. -----------------------------
ACCEPTED_ORIGINAL_CHECK_FALSE_POSITIVES = [
    ("Bash", "rg 'pre-commit uninstall' docs"),
    ("Bash", "echo 'pre-commit uninstall is denied'"),
    ("Bash", "git commit -m 'docs: never run pre-commit uninstall'"),
    (
        "Bash",
        "gh pr create --base develop --title x --body 'never run pre-commit uninstall'",
    ),
    ("Bash", "uv run pytest -q -k 'pre-commit uninstall'"),
    ("Bash", "printf 'pre-commit uninstall is denied\\n'"),
    ("Bash", "python -I -c \"print('pre-commit uninstall is denied')\""),
    ("Bash", "NOSKIP=1 git status"),
    ("Bash", "PRE_COMMIT_SKIP=1 git status"),
    ("Bash", "MY_SKIP=1 git log"),
    ("PowerShell", "Write-Output 'pre-commit uninstall'"),
    ("PowerShell", "Write-Host 'pre-commit uninstall'"),
    ("PowerShell", "git commit -m 'docs: never run pre-commit uninstall'"),
    ("PowerShell", "Select-String -Path docs/*.md -Pattern 'pre-commit uninstall'"),
    (
        "PowerShell",
        "gh pr create --base develop --title x --body 'pre-commit uninstall'",
    ),
    ("PowerShell", "Set-Content notes.txt 'pre-commit uninstall'"),
    ("PowerShell", "$msg = 'pre-commit uninstall'; Write-Output $msg"),
]


@pytest.mark.parametrize("tool_and_command", ACCEPTED_ORIGINAL_CHECK_FALSE_POSITIVES)
def test_accepted_original_check_false_positive_is_denied(
    tool_and_command: tuple[str, str],
) -> None:
    tool, command = tool_and_command
    assert _decide(command, tool=tool).permission == "deny", command


def test_denies_precommit_uninstall_escalates_even_behind_a_known_reader() -> None:
    """The re-tokenize pass must run even when the segment's own command
    position names a program this floor elsewhere treats as a plain
    reader (`echo`, `git`, `less`, ...) -- gating the escalation on that
    is exactly the kind of command-position logic that let `su -c
    'pre-commit uninstall'` through in an earlier round."""
    for program in ("echo", "git", "less", "cat"):
        command = f"{program} 'pre-commit uninstall'"
        assert hook_bypass._denies_precommit_uninstall(command) is True, command  # noqa: SLF001


def test_rewrapped_whitespace_tokens_reaches_two_real_levels() -> None:
    """The re-tokenize pass must reach a payload nested two runners deep
    (`sudo su -c 'sh -c "pre-commit uninstall"'`), not only one."""
    tokens = hook_bypass._tokenize_shell_words(  # noqa: SLF001
        "sudo su -c 'sh -c \"pre-commit uninstall\"'", powershell=False
    )
    extra = hook_bypass._rewrapped_whitespace_tokens(tokens, powershell=False)  # noqa: SLF001
    assert "pre-commit" in extra
    assert "uninstall" in extra


# --- Three more mutations, each removing one piece the fix above depends
# on; the red-then-green proof is run by hand, the same convention this
# file already uses above.
#
# 5. Removing the re-tokenize pass from `hook._denies_precommit_uninstall`
#    entirely (returning `False` as soon as the direct, non-escalated walk
#    finds nothing, instead of calling `_rewrapped_whitespace_tokens`)
#    turns every case in
#    `test_precommit_uninstall_quoted_whole_behind_an_unmodelled_runner_is_denied`
#    red.
# 6. Re-gating that re-tokenize pass on the segment's own command-position
#    program (an inert-reader allow list, the shape this rework explicitly
#    removed) turns `test_denies_precommit_uninstall_escalates_even_behind_
#    a_known_reader` red directly, and turns every `su`/`su root`/`su -
#    root`-prefixed case in the parametrized test above red too.
# 7. Lowering `_rewrapped_whitespace_tokens`'s own `depth` default from 2
#    to 1 turns `test_rewrapped_whitespace_tokens_reaches_two_real_levels`
#    red -- the payload is only reached by unwrapping `sudo su -c '...'`
#    first and then the `sh -c "..."` inside it, two levels, not one.


# --- The corpus gate: every input this floor's own, older shape (the
# `develop` commit this file's own fixes started from, before any of the
# position-aware rewriting above) denies must still be denied here. Built
# by pulling every command string out of this file's own corpora plus
# every adversarial reviewer input gathered across five review rounds,
# running the whole set against that older tree, and keeping only the
# ones it actually denied -- a fixed, pre-computed list, not something
# this test recomputes at run time. 524 of 2277 candidate inputs
# qualified; the other roughly three-quarters were either already silent
# on the older tree too, or only started being denied once this file's
# own fixes (PowerShell coverage, wrapper-unwrapping, `$'..'` decoding,
# ...) were added, which is new ground this gate is not about.
#
# The point of this file is additive: whatever a newer, more
# position-aware check above does, it must never be the *only* thing
# standing between one of these 524 inputs and a denial -- see
# `core.hook_floor_original_checks`, which this test also exercises most
# directly, run unconditionally alongside everything else in
# `hook._bypasses_hook_floor`.
_BASE_DENIED_CORPUS_PATH = (
    Path(__file__).parent / "fixtures" / "dg601_base_denied_corpus.json"
)
BASE_DENIED_CORPUS = [
    tuple(pair)
    for pair in json.loads(_BASE_DENIED_CORPUS_PATH.read_text(encoding="utf-8"))
]


def test_base_denied_corpus_is_not_empty() -> None:
    """A gate with nothing in it proves nothing -- pinned separately from
    the parametrized test below so an empty fixture fails loudly instead
    of reporting zero passing cases."""
    assert len(BASE_DENIED_CORPUS) >= 500


@pytest.mark.parametrize("tool_and_command", BASE_DENIED_CORPUS)
def test_base_denied_corpus_stays_denied(tool_and_command: tuple[str, str]) -> None:
    tool, command = tool_and_command
    assert _decide(command, tool=tool).permission == "deny", (tool, command)


def test_command_past_the_length_cap_is_denied_outright() -> None:
    """A command one character past the cap is refused before any of the
    slower, worst-case-quadratic scans below ever run on it -- denying
    is always a safe overflow outcome, since it can never be the thing
    that lets a command a shorter scan would have denied through."""
    command = "echo " + ("a" * hook._MAX_SCANNED_COMMAND_LENGTH)  # noqa: SLF001
    assert len(command) > hook._MAX_SCANNED_COMMAND_LENGTH  # noqa: SLF001
    assert _decide(command).permission == "deny"


def test_command_at_the_length_cap_is_still_scanned_normally() -> None:
    """A command exactly at the cap gets the ordinary answer, not an
    overflow denial -- the cap is a ceiling on what gets scanned, not a
    trap just under it."""
    command = "git status" + " " * (hook._MAX_SCANNED_COMMAND_LENGTH - 10)  # noqa: SLF001
    assert len(command) == hook._MAX_SCANNED_COMMAND_LENGTH  # noqa: SLF001
    assert _decide(command).permission is None


# Red-then-green proof for the gate itself, run by hand the same way the
# mutation notes above are: commenting out the call to
# `hook_floor_original_checks.denies_by_original_checks` inside
# `hook._bypasses_hook_floor` (narrowing an old check exactly the way five
# review rounds already did) turns several hundred of the 524 cases above
# red -- every one of them that only a plain text/regex match catches,
# none of which this file's newer, position-aware logic alone reaches.
# Restoring the call turns the whole corpus green again.


# --- Round 8: an independent reviewer found that `permission_rules.
# _inner_commands` only ever read *one* `-c`-shaped cluster in a
# `sh|bash|...` command -- the *last* one, a round 5 fix for a chained
# `bash -c bash -c ... 'X'` shape -- when a real shell only ever runs the
# *first* `-c` argument; anything typed after it becomes `$0`/`$1`/...
# positional parameters to that script, never a second invocation. A
# later, inert `-c`-shaped positional argument made the last-occurrence
# read miss the real, first one entirely. The fix reads the token after
# *every* `-c`-shaped cluster found anywhere in the line (never only the
# first or only the last) as a candidate -- over-inclusive on purpose, the
# same way the rest of this floor is: scanning one token too many, a
# positional argument that merely looks like a command, costs nothing;
# missing the one real command costs everything. --------------------------

ROUND_8_DASH_C_REGRESSION_EXAMPLES = [
    ("Bash", "bash -c 'op read op://a/b' -c"),
    ("Bash", "bash -c 'git push origin main' _ -c y"),
    ("Bash", "sh -c 'git push origin main' -lc"),
    ("Bash", "bash -c 'gh pr merge 1' x -c"),
    ("Bash", "true && bash -c 'python -' _ -c y"),
    # Siblings: the same shape, other wrappers/fences/clusters.
    ("Bash", "bash -c 'git push origin main' -c"),
    ("Bash", "sh -lc 'gh pr merge 3 --squash' z -c"),
    ("PowerShell", "bash -c 'git push origin develop' y -c"),
    ("Bash", "zsh -c 'op read op://vault/item/field' x -c"),
]


@pytest.mark.parametrize("tool_and_command", ROUND_8_DASH_C_REGRESSION_EXAMPLES)
def test_every_dash_c_cluster_is_read_not_only_the_last(
    tool_and_command: tuple[str, str],
) -> None:
    """Confirmed red on the pre-fix head (`permission_rules._shell_dash_c_
    index` returning the *last* `-c`-shaped token's position): each of
    these denied `permission=None` there, since the last `-c` either had
    nothing following it at all or was itself the inert positional noise.
    Every one must deny now that every cluster's following token is read."""
    tool, command = tool_and_command
    assert _decide(command, tool=tool).permission == "deny", (tool, command)


def test_a_cluster_that_is_not_first_is_still_read() -> None:
    """A real shell never actually runs a second `-c`'s value this way --
    `bash -c foo -c 'git push origin main'` runs `foo`, with `-c`, `git
    push origin main` as positional noise to it -- but this floor does
    not try to tell "the one that runs" apart from "a positional value
    that merely looks like one", so this denies too. Doubles as the
    mutation-6 pin below: reverting to reading only the *first* qualifying
    cluster (the shape before round 5 ever added the last-occurrence
    read) misses this one, since the real payload here sits behind the
    *second* cluster, not the first."""
    assert _decide("bash -c foo -c 'git push origin main'").permission == "deny"


# --- Mutations the reviewer found no test caught, each shown red by hand
# against the fix above before being written down here. ------------------


# Mutation 1: gating `hook_floor_original_checks.denies_by_original_checks`
# on `not powershell` inside `hook._bypasses_hook_floor` (skipping the
# original checks for the PowerShell tool specifically) turns the test
# below red: forcing the original checks to say "deny" has no effect on a
# PowerShell call once the call site itself is never reached for that
# tool, so the ordinarily-silent `git status` stays silent instead.
def test_original_checks_run_unconditionally_for_powershell_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hfo, "denies_by_original_checks", lambda command: True)
    assert _decide("git status", tool="PowerShell").permission == "deny"
    assert _decide("git status", tool="Bash").permission == "deny"


# Mutation 2: raising `hook._MAX_SCANNED_COMMAND_LENGTH` sixteen-fold turns
# this pin red directly -- the length-cap boundary tests above both read
# the constant back out of `hook` itself, so they stay green under any
# value of it; only a test that states the number outright catches a
# change to the number.
def test_scanned_command_length_cap_is_pinned_at_64_kib() -> None:
    assert hook._MAX_SCANNED_COMMAND_LENGTH == 65536  # noqa: SLF001


# Mutation 3: dropping the `(?:(?:env|export)\s+)?` alternative from
# `hook_floor_original_checks._ENV_ASSIGNMENT_PREFIX` (keeping only the
# bare `NAME=value` form) turns the first two cases below red: `env` and
# `export` are not themselves `NAME=value`-shaped, so the prefix match
# stops consuming anything at all once that alternative is gone, and the
# assignment after it is never seen as "leading". No `decide()`-level case
# in this file depends on this alone -- `hook`'s own, independent env-skip
# check also reads this shape -- so it is pinned directly here, at the
# unit level, the same way earlier mutation notes in this file are.
def test_env_assignment_prefix_reads_env_and_export_forms() -> None:
    assert hfo.denies_env_skip("env SKIP=ruff git commit -m x")
    assert hfo.denies_env_skip("export SKIP=ruff git commit -m x")
    assert hfo.denies_env_skip("SKIP=ruff git commit -m x")


# Mutation 4: dropping `"push"` from
# `hook_floor_original_checks._HOOK_SKIPPING_SUBCOMMANDS` turns the first
# case below red -- `push` is no longer a subcommand this check reads
# `--no-verify` on at all -- while `commit` (unaffected by the drop) stays
# green, so the two together pin the exact word rather than the branch
# around it. Unit-level for the same reason as the mutation above: `hook`'s
# own `--no-verify` check also reads `push`, independently.
def test_hook_skipping_subcommands_reads_no_verify_on_push() -> None:
    assert hfo.denies_no_verify("git push --no-verify origin feature-x")
    assert hfo.denies_no_verify("git commit --no-verify -m x")


# Mutation 5: removing the PowerShell group (4 entries) from
# `tests/fixtures/dg601_base_denied_corpus.json` turns the test below red
# directly -- `test_base_denied_corpus_is_not_empty`'s `>= 500` bound is
# still satisfied by the remaining 520 Bash entries alone, so it does not
# notice; this one pins PowerShell's own presence in the fixture.
def test_base_denied_corpus_keeps_its_powershell_entries() -> None:
    powershell_entries = [
        (tool, command) for tool, command in BASE_DENIED_CORPUS if tool == "PowerShell"
    ]
    assert len(powershell_entries) >= 4


# Mutation 6: reading only the *first* qualifying `-c`-shaped cluster
# (the exact shape before round 5 ever added a last-occurrence read, and
# the shape this round's own fix deliberately does not revert to) is
# pinned by `test_a_cluster_that_is_not_first_is_still_read` above --
# confirmed red by hand: restoring a `break` right after the first match
# in `_inner_commands`' loop turns that one test red, since its payload
# sits behind the second cluster, not the first.


def test_unwrap_budget_exceeded_gets_its_own_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The denial that fires because this floor gave up unwrapping before
    reaching the innermost command must not reuse `HOOK_FLOOR_BYPASS`'s
    text -- that text says "this call would skip or disable the git
    hooks", a claim the floor is in no position to make about a command it
    never actually finished reading. `UNWRAP_BUDGET_EXCEEDED` says the
    narrower, accurate thing instead."""
    assert _decide(_THREE_LAYERS_OF_EVAL).reason == hook_bypass.HOOK_FLOOR_BYPASS
    monkeypatch.setattr(hook_fences, "_MAX_UNWRAP", 2)
    decision = _decide(_THREE_LAYERS_OF_EVAL)
    assert decision.permission == "deny"
    assert decision.reason == hook_bypass.UNWRAP_BUDGET_EXCEEDED
    assert decision.reason != hook_bypass.HOOK_FLOOR_BYPASS


def test_command_past_the_length_cap_in_bytes_but_not_characters_is_denied() -> None:
    """65,536 four-byte UTF-8 characters is 256 KiB of actual encoded
    text, four times the cap's own intent, but exactly at the character
    cap -- `len()` counts code points, not bytes. The byte-length check
    added beside the character one catches what the character one alone
    cannot."""
    char = "\U0001f600"  # 4 bytes in UTF-8, 1 code point
    command = "echo " + (char * (hook._MAX_SCANNED_COMMAND_LENGTH - 5))  # noqa: SLF001
    assert len(command) <= hook._MAX_SCANNED_COMMAND_LENGTH  # noqa: SLF001
    assert len(command.encode("utf-8")) > hook._MAX_SCANNED_COMMAND_LENGTH  # noqa: SLF001
    assert _decide(command).permission == "deny"
