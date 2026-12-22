# Fences

A fence is a rule a machine checks: a hook, CI, a permission or a test (REQ-038). The prose that
used to carry the rule keeps one line pointing at its check. Every fence has an exit: when the
fenced action genuinely has to happen, the Boss runs it or lifts it. No fence widens what an agent
may do; silence from a fence is not permission.

## The fences

| Fence | Rule it carries | Checked by | Exit |
|---|---|---|---|
| Secret floor | no tool shows an agent the text of a secret: a `.env` file, `~/.drunken`, a tool's sign-in file, a private key, or a value asked of `op`, `gh`, `sops` and the like. `Read`, `Edit`, `Grep`, uploads, the shells, `Monitor` and the app's terminal are all read | `drunken-hook`, built in, `src/core/secret_access.py` | the Boss handles the secret |
| Settings deny | the project's own deny list: force push, hard reset, `git clean -fd`, `rm -rf`, release CI, secret tooling | `drunken-hook` reading `.claude/settings.json` | the Boss runs it |
| Unreadable call | a call with no command or path is not waved through | `drunken-hook` (DG-321) | resend the call with its command or path |
| Hook bypass | git hooks are not skipped or disabled, from the `Bash` tool or the `PowerShell` one, typed directly or hidden behind a wrapper | `drunken-hook` (DG-465, widened to `PowerShell` and wrappers by DG-601) | the Boss runs it |
| Guild files | installed guild skills and agents are not edited in place | `drunken-hook` (DG-578) | change the guild repository and reinstall |
| Agent merge | agents do not merge a pull request or push to `main`, `master` or `develop` | `drunken-hook`, `src/core/hook_fences.py` (DG-588) | the Boss merges or pushes |
| Python on stdin | Python does not read its program from stdin (`python -`, a heredoc, a pipe) | `drunken-hook`, `src/core/hook_fences.py` (DG-588) | write the code to a file; the Boss allows stdin |
| Done needs review | a Jira issue reaches Done only from In Review | `jira_transition_issue` (DG-588) | the Boss moves the issue in Jira |
| Requirement ids | a requirement id is never removed, renumbered or reused | CI, `scripts/check_requirement_ids.py` (DG-588) | the Boss merges over the failing check |
| Git names | a branch is `<type>/<KEY->?<kebab>`; a commit subject is `<type>(<scope>): …` and should stay within 72 characters | CI on pull requests, `scripts/check_git_names.py` (DG-588); it warns and does not block | rename the branch or reword the commit, or merge as it is |
| English only | Thai appears in this repository only as runtime match data and its tests | `tests/test_repo_fences.py` (DG-588) | add the file to the allow list with its reason, in review |
| Handoff note | `SESSION_CHECKPOINT.md` stays out of git | `.gitignore`, `tests/test_repo_fences.py` (DG-588) | none needed: it is local state |
| Secrets in commits | no credential enters a commit | CI secret scan (gitleaks), full history | the Boss rotates the secret |
| Ticket ids in new code | a line a pull request ADDS in `src/`, `tests/`, `scripts/`, `templates/` or `.github/` never cites a ticket or requirement id; existing references stay (a ratchet) | CI, `scripts/check_ticket_refs.py`; it warns and does not block | mark the line `ticket-ref-ok: <reason>` when it genuinely must hold the id, with a real reason |
| Local gates in CI | every hook `.pre-commit-config.yaml` installs locally also runs on every push and pull request, not only on a machine that has it installed | CI, `pre-commit run --all-files` in the `security` job | fix the violation; a hook that cannot run in CI is named below instead |

## Where a secret is kept

A fence reads the text of a call; it cannot stop a script that opens a file. What protects a secret
is that no readable copy of it is on the disk. Choose the first row that fits.

| Secret | Keep it | What an agent can reach |
|---|---|---|
| A token one program needs: Jira, a webhook, an API | in 1Password; the registry or the `.env` file holds `op://vault/item/field`, and `op run` or the guild's own resolver hands over the value | the reference, not the value, until the owner unlocks 1Password |
| A value that only works on this machine: a local database, a development `APP_KEY` | in the project's `.env`, ignored by Git, never the production value | the floor refuses printing it; assume a script could read it |
| A tool's own sign-in: `gh`, `aws`, Claude Code, Codex | where the tool keeps it, in the system's credential store when it offers one | the floor refuses opening the file or asking for the token |
| A private key: SSH, age | an agent that holds the key, such as 1Password's for SSH; otherwise a file only the owner can read | using the key, not its text |

Rules for both people and agents:

- To see whether a key is set, use `grep -c '^KEY=' .env`. To use a secret, start the program that
  needs it; do not print it first.
- A value that reached a conversation, a log or a commit is no longer secret. Replace it at its
  source, then remove the copy.
- A plain-text secret file, such as `~/.drunken/secrets.json`, is a step on the way to the first
  row. Delete it once nothing refers to it.

## Ticket ids and local gates in CI

A comment, docstring or test description should say what the code does and why; a tracker
reference names a record a reader may not even be able to open, and tells them nothing on its
own. `scripts/check_ticket_refs.py` reads only the lines a pull request's diff ADDS, inside
`src/`, `tests/`, `scripts/`, `templates/` and `.github/` — docs, skills and agents are prose
written for a different kind of reading, and stay out of scope. The ids already in this repository
stay (a ratchet); only a newly added one is reported, and a line that genuinely must hold one
on purpose carries `ticket-ref-ok: <reason>`, with a real reason.

**What blocks and what warns.** The `gate` check blocks on safety and tests. The wording checks
(documentation drift, ticket ids in new code, branch and commit names) print a warning on the pull
request and leave it mergeable.

CI used to check only what the workflow spelled out by hand; the hooks `.pre-commit-config.yaml`
installs locally never ran there at all, so a clone that never ran the installer, or a commit made
with a hook skipped, could reach `develop` with none of them having run anywhere. The `security`
job now also runs `pre-commit run --all-files`, covering every local hook in CI too, including the
ones that only matter on a contributor's own machine.

**What a text fence cannot see:** both of the above, like every other check in this file that reads
a diff or a tree, read the text a change leaves behind — never a script, a shell alias, or a
one-liner that calls `git` to produce that text in the first place. A `Makefile` target, a `git`
alias, or a wrapper script run on someone's behalf is invisible to all of them; only an actual run
of the hooks, or GitHub's own branch protection, catches what the diff itself never shows.

## False denials

Measured on 2026-12-14 by replaying every session Claude Code recorded on the Boss's machine through
today's floor and route hook: `python scripts/measure_fence_denials.py --samples <local dir>`.
A denial is false when the call would not have done the harm the fence exists to prevent. That is a
judgement made by reading each denial (or, for the route hook, a fixed random sample); the samples
hold real commands and prompts, so they stay on the machine.

Replayed: 45,916 tool calls and 1,450 typed prompts.

| Fence | Denials | False | What the false ones were |
|---|---|---|---|
| Secret floor | 38 | 26 | 20 reads or edits of `.env.example`, `.env.template` and similar templates; 6 commits whose message mentioned a secret command |
| Settings deny | 164 | 146 | 145 `rm -rf` of a scratch directory, build cache, virtualenv or throwaway clone the agent had made; 1 review note whose text mentioned a denied command. True by the rule (agents do not delete), harmless in effect |
| Unreadable call | 16 | 0 | every one was a malformed call the harness could not parse either |
| Hook bypass | 27 → 10 after DG-598 | 21 → 2 | before: 15 read-only looks at `.git/hooks` or `core.hooksPath`, 5 texts that only mentioned a bypass, 1 `core.hooksPath` pointed at `.git/hooks`. After: a command with both `cp` and a `$(git rev-parse …)/hooks` substitution (the greedy shape DG-482 chose), and a `grep` whose pattern spelled a `git config core.hooksPath` command. Of the 8 left, 7 skip or disable hooks for real; the 8th points `core.hooksPath` at `.git/hooks` inside a worktree, where that path does not exist, so the hooks do not run |
| Guild files | 0 | 0 | — |
| Agent merge | 9 | 5 | pushes to `main` in throwaway repositories with a local bare remote, made to reproduce a bug |
| Python on stdin | 673 | 0 | every one starts Python reading stdin; most fed it a heredoc, which does not hang, but the rule names the shape, and the Boss's own user-level hook has denied the same shape since 2026-11-02 |

| Route hook | Prompts | With a suggestion | Wrong in a sample of 60 |
|---|---|---|---|
| `drunken-install route` | 1,450 | 437 | 19 (32%) |
| after DG-600 | 1,453 | 406 | 14 (23%), a new sample of 60 |

A route suggestion is wrong when the prompt did not ask for the suggested work. The 19 were: a
pushed branch or a pull request routed to `reviewer` instead of `git-workflow` (4); a discussion or
question or plan routed to the wrong skill or role (9); a compaction summary or pasted text read as a
prompt (4); a replan routed to `/prd` (1); a security reminder routed to a security review (1).

DG-600 stops the route hook on a compaction summary and recognises a pasted block that carries
attributes (`<pasted_content id="…">`), which it used to read as the request: 32 fewer suggestions,
none left on either. The 14 wrong in the new sample are questions or remarks routed to work, and
pull-request requests routed to `reviewer`; a long paste with no tags is still read as a prompt.

## What the numbers say

- **Hook bypass was the noisiest fence for its size:** 21 of 27 denials were false, mostly read-only
  looks at the hooks. DG-598 lets reading the setting, heredoc text and redirects to the null device
  through; 2 false denials are left. Removing text is the risky direction, so the heredoc reader
  fails safe: a marker counts only outside quotes and comments, a heredoc with no terminator, or a
  command holding arithmetic, parameter expansion, ANSI-C quotes or a line continuation, keeps all
  its text, and a heredoc piped into a shell, `eval`ed or sourced is still read. Five rounds of
  adversarial review drove this; the first found that a quoted `<<EOF` decoy hid any command from
  the fences merged in DG-588, which this change closes. `eval "<command>"` and `$'…'` quoting are
  now read too (DG-601, below) -- neither was before that.
- **DG-601 (2026-12-15): the floor now reads the `PowerShell` tool and a wrapped command the same
  way it already read `Bash`.** An independent audit of develop at `8766c27` found the project deny
  list, the built-in secret floor and the hook-bypass fence each compared the tool name to the
  literal string `"Bash"`, so the identical call through the `PowerShell` tool read as silence; a
  Bash call hidden behind `eval`, `xargs`, `bash -c`/`-lc`, `sh -c`, `zsh -c`, `cmd /c`,
  `powershell -Command`, a pipe into a bare shell or into `xargs`, or `$'...'` ANSI-C quoting was
  never unwrapped before the `--no-verify`/`SKIP=`/`pre-commit uninstall`/`core.hooksPath` checks
  ran over it; `GIT_CONFIG_KEY_<n>=core.hooksPath`, `GIT_CONFIG_GLOBAL=`, a bypass alias
  (`git config alias.ci 'commit --no-verify'`, `git -c alias.ci=... ci`), an assignment carried
  past `env`/`uv run`/`export`/`declare -x`/`typeset -x`/`set -a`, `pre-commit uninstall` hidden by
  quoting or a backslash-split word, and `git pull --no-verify` were not read at all. All of these
  are fixed and tested (`tests/test_dg601_floor_powershell_and_wrappers.py`); not re-measured
  against recorded sessions -- this worktree has none to replay, so the false-denial table above
  still reflects DG-598's measurement, not this change.
- **Known limits DG-601 leaves standing, each a later ticket's scope:** the force-push/hard-reset/
  `rm -rf`/merge shapes read by this floor still come from the project's own `.claude/settings.json`
  deny list, not a hardcoded fence the way `--no-verify` is (DG-602); a config file edited directly
  and a heredoc feeding a wrapper are not unwrapped the same way a `-c`/`-Command` argument is
  (DG-603); the globs and false positives measured for `Bash` are not re-measured for `PowerShell`
  or for a wrapped command (DG-604); an alias or a script defined *elsewhere* (a shell rc file, a
  committed `Makefile`, a `.gitconfig` this repository does not track) is never read, only one
  spelled out in the command line itself; `core.hooksPath` read through `$env:` indirection or a
  PowerShell profile is not read either.
- **DG-601, round 2 (2026-12-15): an adversarial review ran `decide()` over roughly 540 inputs
  against the PR head and the pre-DG-601 baseline and found the ANSI-C decode above was itself a
  regression, plus five further bypasses.** `decode_ansi_c_quotes` matched `$'...'` anywhere in the
  raw text with no regard for whether it was already inside an ordinary `'...'`/`"..."` quote --
  `git commit -m 'price in $' --no-verify -m "it's"` has a `'` right after the `$` that is the
  *closing* quote of `'price in $'`, not the start of ANSI-C quoting, and the old regex swallowed
  real command text looking for the next unrelated `'`, hiding a `--no-verify`/`SKIP=`/
  `pre-commit uninstall` (via the hook-bypass fence) or a merge/push/stdin redirect (via the same
  decode inside `hook_fences._segments`) that the pre-DG-601 baseline correctly denied. Fixed by
  making the decode itself track which quote, if any, is open (only `$'` reached with none open
  starts ANSI-C quoting), restricting it to bash-family tools (PowerShell's `$'` means nothing and
  is never decoded), and running every affected check over the raw text *and* the decoded text,
  denying if either does, rather than only the decoded one.
  Also fixed: a `git commit` short-flag cluster is now read letter by letter, so a glued value
  (`-nm'wip 1'` -> `-nmwip 1` once tokenised) no longer hides a bundled `-n`; the `git` program is
  found by basename, not the literal token `git`, so `git.exe`, `/usr/bin/git`, a quoted full path
  and PowerShell's `& git.exe ...` all read as the same binary; `--config-env`/`--attr-source` are
  read as git global options that take a separate value, the same as `-c`/`--git-dir`; a git
  subcommand this floor does not recognise as one of git's own (a frozen, non-exhaustive list of
  git's porcelain and common plumbing) gets the same `--no-verify`/bare-`-n` check a real
  `commit`/`push`/... already gets, since it might be a custom alias that expands to one; and the
  full, stateful bash check (not only the flat per-segment scan) now runs on every line a wrapper
  hides, so `bash -c 'export SKIP=ruff; git commit -m x'`, a bare `export SKIP` after an earlier
  plain assignment, and `export`/`declare -x` inside a brace group or an `if`/`then` are all read
  the way the top-level command already was. All fixed and tested
  (`tests/test_dg601_adversarial_review.py`), each with a mutation (a piece of the fix temporarily
  removed, confirmed red, then restored) proving the test actually depends on it.
- **DG-607 (not fixed in DG-601, by design -- a follow-up ticket's scope):** `git commit -F -m
  --no-verify`/`--file`; `git config set alias...`; `bash -c --`, `-euxc`, `env -S`, busybox/fish,
  `powershell -Comm`/a positional script argument/`-EncodedCommand`; PowerShell backtick escapes,
  `Set-Item env:`/`New-Item -Path Env:`/`[Environment]::
  SetEnvironmentVariable`, `$env:` read inside a `powershell -Command` argument rather than at the
  top level, `Set-Alias`/`& (gcm git)`; command substitution, a bare shell variable
  (`$a`), brace expansion, `$"..."` locale quoting; a length cap now exists (round 6 below) --
  `include.path`/`HOME`/`XDG_CONFIG_HOME`/`GIT_CONFIG_SYSTEM` indirection, `python -c
  "import subprocess; ..."`, `cmd /c set SKIP=...`, and `make commit SKIP=ruff`. `iex`/
  `Invoke-Expression` and `Start-Process` (read, written up as fixed, below) are no longer on this
  list.
- **DG-601, round 3 (2026-12-15): a third adversarial review found a regression and five further
  bypasses, plus seven new false positives round 2's own fixes introduced.** The regression:
  `pre-commit uninstall` behind an earlier wrapper flag's own value (`uvx --from pre-commit
  pre-commit uninstall`, `uv run --with pre-commit pre-commit uninstall`, `uv tool run --from
  pre-commit pre-commit uninstall`, `pipx run --spec pre-commit pre-commit uninstall`, `npx -p
  pre-commit pre-commit uninstall`) stopped at the *first* word spelled `pre-commit` in the line,
  which was the flag's value, not the program actually run -- fixed by trying every position where
  a `pre-commit`/`pre_commit`/`python -m pre_commit` spelling appears, denying if any of them
  reaches `uninstall`. Also fixed: a PowerShell path to `git.exe` (`& "C:\Program Files\Git\cmd\
  git.exe" commit --no-verify`, `.\git.exe commit --no-verify`, an 8.3 short name) was silent
  because the tokeniser dropped every backslash as a bash-style escape -- PowerShell's own escape
  character is the backtick, not the backslash, so a backslash there is kept as an ordinary path
  character now, for the `PowerShell` tool only; a second `-c alias....=` assignment on the same
  `git` command line (`git -c alias.x=status -c alias.ci='commit --no-verify' ci`) was never
  checked, only the first -- every assignment on the line is checked now, the inline and the
  `--config-env` form both; and `git` is read as the program actually being run only when it is in
  *command position* (`tokens[0]`, or reached from there through nothing but a leading assignment
  or a short, fixed set of transparent wrapper words and their own flags, plus `find ...
  -exec`/`-execdir` as a separate case) -- not by finding a token that merely names "git" anywhere
  in the line, which had been misreading a path argument ending in a component called `git`
  (`vendor/git`, `tests/git`, `~/src/git`) as if it invoked git, and a git subcommand missing from
  this floor's own list (`format-patch`, `check-ignore`, `lfs`, and others) as a possible custom
  alias, each denying on an unrelated `-n` nearby; a PowerShell cmdlet's own multi-letter parameter
  (`Start-Process git -ArgumentList ... -NoNewWindow`) was, for the same reason, briefly misread as
  a bundled `-n` too, before the command-position fix above made the check never reach it at all.
  All fixed and tested (`tests/test_dg601_adversarial_review.py`), the mutation proof included for
  the raw-and-decoded union inside `hook_fences` (a case needing only the decoded half, and a case
  needing only the raw one -- a misreading that still lands on denying rather than missing a real
  bypass), `--attr-source`'s separate value, the decoded form of the `.git/hooks`-substitution
  check, and `python -m pre_commit`'s glued (`-mpre_commit`) spelling.
- **Known limits DG-601 round 3 leaves standing, each a later ticket's scope:**
  an alias body that itself runs a `!`-prefixed shell command, or names a second alias, is not
  followed through; `builtin`/`command`/`!`/`else`/`function`/`local`/`+=`/`set -ea` export
  tracking is not read the way a plain `export`/`declare -x` already is;
  `git submodule foreach`, `git rebase -x`, and `git bisect run` each hand a command to a shell of
  their own that this floor does not read inside; `$"..."` locale quoting and `${env:SKIP}`
  indirection are not decoded; `cmd /c "set SKIP=..."` is not read as setting an environment
  variable the way a bash `export`/PowerShell `$env:` assignment already is.
- **DG-601, round 4 (2026-12-15): a fourth adversarial review found that round 3's own
  command-position fix had reintroduced silence for every wrapper word it did not model by
  name.** Stopping the position walk the instant it met an unrecognised word correctly read a path
  argument merely ending in `git` as not invoking git, but it read a real wrapper this floor had
  simply never heard of (`nice`, `strace`, `runuser -u u --`, `doas`, a package runner, every
  shell-grouping keyword `{ ( ! then do else elif coproc`, and dozens more) the same way, hiding
  `--no-verify`/`SKIP=`/an alias/`core.hooksPath` behind any of them again. Fixed fail-closed: once
  the bounded walk cannot place the program precisely, it now falls back to the one shape that is
  always safe to find anywhere, wrapper or no wrapper -- the bare word `git`/`git.exe` itself, with
  no directory part at all, never a path argument whose last component only happens to be spelled
  that way (the same distinction the bounded walk already drew on purpose, so none of round 3's own
  false-positive fixes came back). The same grouping keywords are also stripped from the front of
  the env-assignment fence's own, separate prefix walk in `hook_fences`, and `nice`/`exec`/`env`/
  `builtin`/`eval` were added to both walks' transparent-word lists, each with its own options that
  take a separate value (`sudo -u`, `nice -n`, `exec -a`) read rather than mistaken for the command
  name. An unwrap budget running out before the real, deeply nested command is reached now denies
  outright (`hook_fences.unwrap_budget_exceeded`) rather than silently trusting whatever partial
  read it managed in the steps it had. `bash -c bash -c ... 'X'` -- noise built entirely out of
  repeated `bash -c` pairs -- now finds the *last* `-c` in one step instead of the first, which
  only ever found the next `bash -c` pair and needed as many steps as there were pairs to reach the
  real command. `Invoke-Expression`/`iex` are now unwrapped as PowerShell's own `eval`. PowerShell's
  `Start-Process`/`saps` now gets its own shape read (`-FilePath`/`-ArgumentList`, named or
  positional, the `-ArgumentList` value split on comma or on whitespace) rather than its own flags
  (`-NoNewWindow`, `-Wait`, ...) being scanned as if they were the started program's -- both the
  regression the fail-closed fallback would otherwise have reintroduced (`-NoNewWindow` misread as
  a bundled `-n`) and several `Start-Process`/`saps` shapes the position walk could not reach at
  all before this. PowerShell's own grouping syntax (`if ($true) { git ... }`, `try { } catch { }`,
  `& { }`, `$null = git`, `foreach`, `Measure-Command { }`, `Invoke-Command { }`, `. git`) turned
  out to need no separate fix at all: the same bare-word fallback already finds `git` inside every
  one of them, for free. All fixed and tested (`tests/test_dg601_adversarial_review.py`), including
  a parametrized hard gate pinning the base-denied corpus and the new bypasses this round fixes as
  still denied, the pre-existing legitimate corpus as still silent, direct membership tests on both
  modules' transparent-prefix-word lists and the shared grouping-keyword set (so removing any one
  word turns its own test red on its own, independent of the fallback above rescuing the same
  input anyway), and a mutation proof for the grouping-keyword strip, the bare-word fallback, and
  the unwrap-budget-exceeded denial.
- **Known limits DG-601 round 4 leaves standing, each a later ticket's scope:** `sudo bash -c
  'eval ...'`-style chains mixing several *different* wrapper kinds more than a couple of layers
  deep are read correctly as far as this round tested them, but a genuinely nested, quoted chain
  many layers deep is exponential in character count to construct at all (not a realistic input);
  a real-world command anywhere near that long would hit the still-missing length cap (DG-607)
  first. PowerShell's own grouping syntax is covered only because the fallback happens to find a
  bare `git` token inside it, not because this round added anything that reads PowerShell's control
  flow on purpose -- a shape that hid the word itself (for instance behind a variable this floor
  does not resolve) would still be silent, same as DG-607's own open items above.
- **DG-601, round 5 (2026-12-16): a fourth adversarial review found `pre-commit uninstall`
  silent behind a runner this floor does not unwrap by name, the whole payload passed as one
  quoted argument.** `su -c 'pre-commit uninstall'`, `su root -c '...'`, `su - root -c '...'`,
  `runuser [-u u] -c '...'`, `script -qc '...'`, `ssh host '...'`, `watch '...'`, `flock
  /tmp/l -c '...'`, `tmux new-session '...'`, `fish -c '...'`, `busybox sh -c '...'`, `env -S
  '...'`, `sudo -s '...'`, `sudo -i '...'`, `parallel ::: '...'`, `at now <<< '...'`, and the
  same wrapped in `nohup`/`sudo`/`doas`/`nice`/`strace -f`/`time` -- 25 shapes, both
  `pre-commit uninstall` and `uvx pre-commit uninstall`, 50 inputs the pre-DG-601 baseline
  correctly denied by matching the raw text, which a token-by-token walk never reads as the
  program spelling it looks for: the whole payload is one token to the outer line's own
  tokenizer, not two. Fixed the same fail-closed way the bare-word fallback above already is:
  once the command-position program is not already known to only read, print or search its own
  argument rather than run it (`echo`, `printf`, `rg`, `grep`, `git`, `gh`, `cat`, `head`,
  `tail`, `less`, `awk`, `ls`, `wc`, `diff`, `sed -n`, `find` without `-exec`/`-execdir`, `uv
  run pytest`, `python -I -c` on a plain `print(...)`, and PowerShell's own `Write-Output`/
  `Write-Host`/`Get-Content`/`Select-String`), every argument containing whitespace is
  tokenized again, down to two levels, and checked the same way. `su` is deliberately never on
  that reader list -- it is exactly the program the regression hides a real command behind.
  Text-only mentions (`rg 'pre-commit uninstall' docs`, `echo '...'`, `git commit -m '...'`,
  `gh pr create --body '...'`, `uv run pytest -k '...'`) and the `NOSKIP=1`/`PRE_COMMIT_SKIP=1`/
  `MY_SKIP=1` family stay silent, since the program at command position there only reads its
  argument. All fixed and tested (`tests/test_dg601_adversarial_review.py`), including a direct
  unit test of the grouping-keyword branch itself (a test gap the third review found: dropping
  it survived every test, since the bare-word fallback rescued every case that went through
  it end to end) and three further mutations for this round's own fix. A 64 KB command runs
  2-5x slower on this head than on the pre-DG-601 baseline -- measured as unchanged by this
  round's own fix specifically (the same commands time within noise of the previous round's
  head); the slowdown traces to the env-assignment fence's own prefix walk, widened in the
  previous round to walk the same transparent-word chain `hook`'s own walker already does
  rather than stopping at the first word it does not recognise. No cheap fix found without
  restructuring how many fence functions each re-tokenize the same segment; tracked in the
  length-cap ticket (DG-607) rather than fixed here.
- **DG-601, round 6 (2026-12-16): five review rounds in a row ended the same way -- a rewrite
  that made one of the four checks (`--no-verify`, `core.hooksPath`, `SKIP=`, `pre-commit
  uninstall`) more precise bought some unmodelled wrapper a way to make it miss what it used to
  catch.** Rather than a sixth rewrite, the plain checks this file ran for those four shapes
  before any of that rewriting began are now kept as they were, in
  `core.hook_floor_original_checks`, and run unconditionally on the command text for `Bash` and
  `PowerShell` alike, in addition to -- never instead of -- everything the rounds above already
  fixed: the final decision denies if either side does. The inert-reader allow list and the
  command-position gate it placed around `pre-commit uninstall`'s own re-tokenize pass are
  dropped, now that the plain check beside it can no longer be the only thing standing between a
  bypass and a denial. A corpus gate test pins 524 inputs -- pulled from this file's own
  parametrized cases and every adversarial reviewer input gathered across the five rounds above,
  kept only where the pre-DG-601 baseline actually denies them -- as still denied by this head;
  demonstrated failing first (temporarily skipping the reintroduced check) and then passing.
  Bringing the plain checks back for real also brings back several of their own old false
  positives, on purpose (a text-only mention of `pre-commit uninstall`, or a leading `NOSKIP=`/
  `PRE_COMMIT_SKIP=`/`MY_SKIP=` assignment whose name merely *contains* `skip=`): accepted and
  pinned rather than fixed, including the new ones `PowerShell`'s own `Write-Output` now gets for
  the first time, since these checks never ran against it before. A length cap now exists
  (`_MAX_SCANNED_COMMAND_LENGTH`, 64 KiB): a command past it is denied outright before any of the
  slower, worst-case-quadratic scans run on it at all, rather than left to the length-dependent
  slowdown DG-607 measured. Against the pre-DG-601 baseline at 1 MiB, this head is now faster, not
  slower, for every shape measured (instant denial instead of 8-150 s); at 64 KiB, under the cap,
  this head still runs the full scan at roughly the same 2-5x-slower rate round 5 measured and did
  not change. All fixed and tested (`tests/test_dg601_adversarial_review.py`).
- **DG-601, round 7 (2026-12-16): an independent reviewer found round 6's own `bash -c`/`sh -c`
  handling read the *last* `-c`-shaped token in a line, not the first one a real shell actually
  runs, so a later, inert positional argument that merely looked like `-c` could make the one real
  `-c` argument -- the secret floor, a protected-branch push, or Python fed its program on stdin --
  never get read at all.** Fixed by reading the token after *every* `-c`-shaped cluster, not only
  one of them: over-inclusive on purpose, the same way the rest of this floor already is -- scanning
  one token too many costs nothing, missing the one real command costs everything. Five inputs the
  reviewer found and four siblings are pinned, confirmed failing on the pre-fix head first. Six
  mutations the reviewer found no test caught are now each pinned and shown failing by hand against
  the one piece of code they remove: the original checks module's own call running for the
  `PowerShell` tool too, the exact 64 KiB length-cap number, the `env`/`export` branch of the
  env-skip prefix, `push` in the original `--no-verify` subcommand list, the fixture's own
  `PowerShell` entries, and reading only the first `-c`-shaped cluster rather than every one. Two
  smaller fixes rode along: the length cap now also checks the UTF-8 *byte* length, not only
  Python's own character count, since 65,536 four-byte characters is 256 KiB of actual text at
  exactly the character cap; and a command denied only because this floor ran out of its own
  bounded budget to keep unwrapping now says so, rather than reusing the hook-bypass wording, since
  the floor never actually finished reading it either way. All fixed and tested
  (`tests/test_dg601_adversarial_review.py`).
- **A quote in a comment or a heredoc no longer hides the lines after it (2026-12-18).** The
  scanners read the apostrophe in `# don't` as an opening quote, so no fence saw any later line.
  A shell command is now checked twice: as typed, and as a shell reads it, with comments and
  heredoc text left out (`src/core/shell_text.py`). The second check can only add a denial. When a
  quote is never closed, each line is also checked on its own. Not read: a command substitution
  inside a heredoc's text. Tested in `tests/test_floor_reads_past_comments.py`; not re-measured
  against recorded sessions.
- **The secret floor blocks templates:** `.env.example` and `.env.template` hold no secret by
  convention, and they were 20 of the 26 false denials. A template carve-out is a follow-up.
- **`rm -rf` is denied by policy, not by harm:** 145 of 154 were throwaway directories. The rule
  stands (agents do not delete); the cost is a list handed to the Boss.
- **About a third of the route hook's suggestions were wrong** (19 of 60 sampled); after DG-600,
  14 of a new 60. What is left is questions and remarks read as requests.
- **The new fences were measured before they shipped:** the first stdin fence read heredoc text
  as commands; it now strips heredoc and here-string bodies, and the
  adversarial review's wrapper findings (`cmd /c`, `powershell -Command`, `eval`, `xargs`,
  `uv run --with`, GraphQL merge) are fenced and tested.
- **Known limits:** a command whose meaning lives in a variable or an alias (`git push origin $B`,
  a `gh` alias) is not read; GitHub branch protection remains the real guard on merges. The Jira
  fence recognises the status name `Done` only.
