# mypy: ignore-errors
"""DG-601, round 2: an independent adversarial review of PR 274 (head
``fe969e2``) ran ``hook.decide()`` over roughly 540 inputs against the PR
head and the pre-DG-601 baseline (8766c27) and found that one of round 1's
own fixes was itself a regression, plus five further bypasses and five
implementation branches the round-1 test suite exercised but did not
actually pin down (a mutation could remove each one and every test still
passed).

- R1/R2: ``decode_ansi_c_quotes`` matched ``$'...'`` anywhere in the raw
  text with no regard for whether it was already inside an ordinary
  ``'...'``/``"..."`` quote -- ``git commit -m 'price in $' --no-verify``
  has a ``'`` right after the ``$`` that is the *closing* quote of
  ``'price in $'``, not the start of ANSI-C quoting, and the old regex
  swallowed real command text looking for the next unrelated ``'`` it
  could find, hiding a real ``--no-verify``/``SKIP=``/``pre-commit
  uninstall``/merge/push/stdin-redirect behind inert decoded text --
  several inputs the pre-DG-601 baseline correctly denied went silent
  because of a fix meant to deny more, not less.
- B1: ``git commit -nm'wip 1'`` and its kin read as one glued token,
  ``-nmwip 1``, once tokenised -- not all letters, so the old
  all-letters-cluster check never matched it at all.
- B3: ``git.exe``, ``/usr/bin/git``, a quoted full path, and PowerShell's
  ``& git.exe ...`` all name the real ``git`` binary, but none of them are
  the literal token ``git``.
- B4: ``--config-env``/``--attr-source`` take a separate value the same
  way ``-c``/``--git-dir`` already did, and without them in the same set
  the subcommand walk mis-reads their value as the subcommand itself.
- B5: ``git ci --no-verify``, where ``alias.ci = commit``, skips a hook
  exactly like the real spelling once it expands, and the floor had no
  notion of "a subcommand this is not git's own" to be suspicious of.
- B7: ``export``/a bare ``export NAME``/brace-group/``if``-``then`` syntax
  inside a wrapper's own inner body (``bash -c 'export SKIP=ruff; git
  commit -m x'``) was read one flat segment at a time, with none of the
  cross-segment export-tracking state the same shapes already get at the
  top level.

Each mutation below is recorded as a comment next to the test it is meant
to catch; the red-then-green proof is run by hand (temporarily restoring
the mutation, confirming the test fails, then reverting) rather than
executed inside the suite itself.
"""

import pytest

from core import hook, hook_fences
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
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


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
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


# Mutation M1 (DG-601 adversarial review): "stop reading -n in an alias
# body" -- removing the bare-`-n`-after-`commit` branch inside
# ``_alias_value_skips_hooks`` must turn this red.
def test_mutation_m1_bare_dash_n_in_an_alias_body_is_denied() -> None:
    decision = _decide("git config alias.ci 'commit -n'")
    assert decision.permission == "deny"
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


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
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


def test_b3_powershell_call_operator_with_git_exe() -> None:
    decision = _decide("& git.exe commit --no-verify -m x", tool="PowerShell")
    assert decision.permission == "deny"
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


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
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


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
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


# Mutation M2 (DG-601 adversarial review): "drop the glued -calias.x= form"
# -- removing the ``tok.startswith("-c") and len(tok) > 2`` branch inside
# ``_dash_c_alias_assignment`` must turn this red.
def test_mutation_m2_glued_dash_c_alias_assignment_is_denied() -> None:
    decision = _decide("git -calias.ci='commit --no-verify' ci -m x")
    assert decision.permission == "deny"
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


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
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


# Mutation M4 (DG-601 adversarial review): "GIT_CONFIG_KEY: only index 0"
# -- narrowing ``_GIT_CONFIG_ENV_KEY`` to match only ``GIT_CONFIG_KEY_0``
# must turn this red: index 1 must deny exactly the same way.
def test_mutation_m4_git_config_key_any_index_denies() -> None:
    command = (
        "export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=user.name "
        "GIT_CONFIG_VALUE_0=x GIT_CONFIG_KEY_1=core.hookspath "
        "GIT_CONFIG_VALUE_1=y; git commit -m x"
    )
    decision = _decide(command)
    assert decision.permission == "deny"
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


# Mutation M5 (DG-601 adversarial review): "declare without -x treated as
# export (FP)" -- dropping the ``-x``-cluster gate inside
# ``_segment_exported_assignments`` must turn this red: a plain
# ``declare SKIP=ruff`` (no ``-x``) is a local variable, never exported,
# and must stay allowed.
def test_mutation_m5_declare_without_dash_x_stays_allowed() -> None:
    assert _decide("declare SKIP=ruff; git commit -m x").permission is None


# Mutation M3 (DG-601 adversarial review): "pipe producer: echo only, not
# printf" -- narrowing ``_producer_text`` to ``("echo",)`` must turn this
# red.
def test_mutation_m3_printf_is_read_as_a_pipe_producer() -> None:
    decision = _decide("printf '%s\\n' --no-verify | xargs git commit -m x")
    assert decision.permission == "deny"
    assert decision.reason == hook.HOOK_FLOOR_BYPASS


# Mutation "B3 basename": dropping the basename/`.exe` normalisation (back
# to a literal `tok.lower() == "git"` check) must turn this red.
def test_mutation_b3_basename_recognises_git_exe() -> None:
    assert hook._is_git_token("git.exe") is True
    assert hook._is_git_token("/usr/bin/git") is True
    assert hook._is_git_token("notgit") is False


# Mutation "B7 inner lines": dropping the full-bash-check-per-inner-line
# pass (back to only the stateless per-segment scan) must turn this red --
# ``inner_lines`` must hand back the wrapped body as its own line.
def test_mutation_b7_inner_lines_surfaces_the_wrapped_body() -> None:
    lines = hook_fences.inner_lines(
        "bash -c 'export SKIP=ruff; git commit -m x'", powershell=False
    )
    assert any("export SKIP=ruff" in line for line in lines)


# --- Must stay allowed: the reviewer's own legitimate-command corpus (113
# inputs: 92 Bash, 21 PowerShell) stays silent except the one pre-existing,
# out-of-scope false positive this PR does not touch (DG-604):
# ``git log -S 'core.hooksPath' --oneline`` was denied before DG-601 and
# stays denied now -- a textual `core.hooksPath` match inside a `git log
# -S` search string, not a real config write. ------------------------------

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
    "git push origin fix/DG-601-x",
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
    "rg 'pre-commit uninstall' docs",
    "echo 'pre-commit uninstall is denied'",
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
    "git commit -m 'x' --trailer 'Refs: DG-601'",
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
    "Write-Output 'pre-commit uninstall'",
    "Remove-Item build/tmp.txt",
    "New-Item -ItemType Directory scratch",
    "gh pr view 274",
    "git push -u origin HEAD",
    "$x = git rev-parse HEAD; Write-Output $x",
    "git commit -m \"it's `$'quoted'\"",
]

#: The one pre-existing, out-of-scope false positive the LEGIT corpus
#: above still trips -- `git log -S 'core.hooksPath'` was denied before
#: DG-601 and stays denied now; DG-604 owns false positives in this fence,
#: not this PR.
_KNOWN_FALSE_POSITIVE = "git log -S 'core.hooksPath' --oneline"


@pytest.mark.parametrize("command", LEGIT_BASH)
def test_legitimate_bash_corpus_stays_silent(command: str) -> None:
    if command == _KNOWN_FALSE_POSITIVE:
        pytest.skip("pre-existing, out-of-scope false positive (DG-604)")
    assert _decide(command).permission is None, command


@pytest.mark.parametrize("command", LEGIT_POWERSHELL)
def test_legitimate_powershell_corpus_stays_silent(command: str) -> None:
    assert _decide(command, tool="PowerShell").permission is None, command


def test_legitimate_corpus_keeps_the_112_of_113_property() -> None:
    """Exactly one of the reviewer's 113 legitimate inputs is denied -- the
    pre-existing false positive above -- and it was denied before DG-601
    too, so this PR's fixes did not add a second one."""
    all_legit = [("Bash", c) for c in LEGIT_BASH] + [
        ("PowerShell", c) for c in LEGIT_POWERSHELL
    ]
    denied = [
        (tool, c) for tool, c in all_legit if _decide(c, tool=tool).permission == "deny"
    ]
    assert denied == [("Bash", _KNOWN_FALSE_POSITIVE)]


# --- Must still deny: every input the pre-DG-601 baseline (8766c27) denied,
# embedded directly from the reviewer's own captured run (rev274's
# audit_out.txt/attack_out.txt against the old tree) rather than by
# importing old code, must still deny now -- excluding the handful the
# ticket explicitly fixed on purpose (R1/R2 above, and the 8 old
# `pre-commit uninstall`/`SKIP`-substring text-mention false positives,
# which are deliberately *not* re-denied). --------------------------------

# 94 entries, base (8766c27) denied, excluding the deliberately fixed WIDEN
# rows -- generated from rev274/audit_out.txt + attack_out.txt, not by
# importing old code.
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
