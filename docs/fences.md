# Fences

A fence is a rule a machine checks: a hook, CI, a permission or a test (REQ-038). The prose that
used to carry the rule keeps one line pointing at its check. Every fence has an exit: when the
fenced action genuinely has to happen, the Boss runs it or lifts it. No fence widens what an agent
may do; silence from a fence is not permission.

**The `drunken-hook` fences run in Claude Code only.** `drunken-install hook --apply` registers them
in `~/.claude/settings.json`, which Codex and other agents do not read. An agent elsewhere has the
rules in `AGENTS.md`, its own sandbox and approval prompts, CI, and GitHub branch protection. Run it
in a sandbox that cannot write outside the project, and do not turn its approval prompts off.

## The fences

| Fence | Rule it carries | Checked by | Exit |
|---|---|---|---|
| Secret floor | no tool shows an agent the text of a secret: a `.env` file, `~/.drunken`, a tool's sign-in file, a private key, or a value asked of `op`, `gh`, `sops` and the like. `Read`, `Edit`, `Grep`, uploads, the shells, `Monitor` and the app's terminal are all read | `drunken-hook`, built in, `src/core/secret_access.py` | the Boss handles the secret |
| Settings deny | what one project adds in its own deny list, such as release CI or secret tooling; a project without the file, or a new worktree that has not received it, has no such list | `drunken-hook` reading `.claude/settings.json` | the Boss runs it |
| Destroying work | no force push, `git reset --hard`, forced `git clean`, or recursive forced delete, in any project, whatever its own settings say and wherever the options stand in the line | `drunken-hook`, built in, `src/core/hook_fences.py` | the Boss runs it |
| Unreadable call | a call with no command or path is not waved through | `drunken-hook` (DG-321) | resend the call with its command or path |
| Hook bypass | git hooks are not skipped or disabled, from the `Bash` tool or the `PowerShell` one, typed directly or hidden behind a wrapper | `drunken-hook` (DG-465, widened to `PowerShell` and wrappers by DG-601) | the Boss runs it |
| Guild files | installed guild skills and agents are not edited in place | `drunken-hook` (DG-578) | change the guild repository and reinstall |
| Guild checkout | a session of another project does not edit the guild's source; a bug found there is reported for a guild ticket | `drunken-hook`, from `CLAUDE_PROJECT_DIR`; file edits only, a shell write is not seen | the Boss opens a session in the guild repository |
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

Measured again on 2026-12-18, after the PowerShell, wrapper, comment and `.env` changes: 50,289 tool
calls.

| Fence | Denials | False | What the false ones were |
|---|---|---|---|
| Secret floor | 53 | 28 | 20 templates through `Read`, `Edit` or `Write`; 7 texts that named a secret command; 1 `cat .env` piped into a byte count |
| Settings deny | 170 | not judged again | 160 hold `rm -rf` |
| Unreadable call | 18 | 0 | — |
| Hook bypass | 24 | 16 | 7 test scripts written through a heredoc; 8 searches or looks at files, among them `grep -n "git" <file>`; 1 `printf` of a bypass |
| Agent merge | 10 | 6 | pushes to a throwaway or local remote |
| Python on stdin | 688 | not judged again | — |

Hook bypass went from 2 false denials of 10 to 16 of 24: the wider checks that keep a wrapper from
hiding a bypass also read text that only names one.

The secret floor was widened later the same day to the ordinary programs and tools that show a
secret (`src/core/secret_access.py`). Over 50,357 calls that added 92 denials, 75 of them different.
Most printed a real `.env` file. About 20 showed no secret: searches of a `.env.demo` template, and
code or text in this repository that only names `~/.drunken`.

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
  now read too (below).
- **`Bash` and `PowerShell` are read the same way, wrappers included (2026-12-16).** `eval`,
  `xargs`, `bash -c`, `cmd /c`, `powershell -Command` and `$'…'` quoting are unwrapped. The plain
  text checks that came first still run beside the precise ones, and a call is denied if either
  denies it. A command longer than 64 KiB, or wrapped too deeply to finish reading, is denied.
  Tested in `tests/test_dg601_adversarial_review.py`; measured again above.
- **A quote in a comment or a heredoc no longer hides the lines after it (2026-12-18).** The
  scanners read the apostrophe in `# don't` as an opening quote, so no fence saw any later line.
  A shell command is now checked twice: as typed, and as a shell reads it, with comments and
  heredoc text left out (`src/core/shell_text.py`). The second check can only add a denial. When a
  quote is never closed, each line is also checked on its own. Tested in
  `tests/test_floor_reads_past_comments.py`. On 26,496 recorded shell calls it added 3 denials,
  none false.
- **The secret floor blocks templates:** `.env.example` and `.env.template` hold no secret by
  convention, and they were 20 of the 26 false denials. It stays so (Known limits).
- **`rm -rf` is denied by policy, not by harm:** 145 of 154 were throwaway directories. The rule
  stands (agents do not delete); the cost is a list handed to the Boss.
- **About a third of the route hook's suggestions were wrong** (19 of 60 sampled); after DG-600,
  14 of a new 60. What is left is questions and remarks read as requests.
- **The new fences were measured before they shipped:** the first stdin fence read heredoc text
  as commands; it now strips heredoc and here-string bodies, and the
  adversarial review's wrapper findings (`cmd /c`, `powershell -Command`, `eval`, `xargs`,
  `uv run --with`, GraphQL merge) are fenced and tested.

## Known limits

The floor reads the text of a command. It stops an agent's ordinary mistake; it does not stop
someone who sets out to get past it. Adding a rule for each new spelling never finished, so the
gaps below are accepted: no spelling rule is added for them. Measured on 2026-12-18 with
`core.hook.decide`.

| Not denied | Example | What still guards it |
|---|---|---|
| A secret read by a route the text does not show | a script that opens the file, `f=.env; cat $f`, `cp .env x` then `cat x`, `cd ~/.aws && cat credentials`, `grep -r KEY .`, a running program's own settings (`docker compose config`, `docker exec app env`) | 1Password: a file that holds references has nothing to show. Otherwise the harness's own prompt, unless the project allows the program |
| A credential program not on the list | `vault kv get`, `kubectl get secret`, `gcloud auth print-access-token`; a variable printed by `printenv` when the shell already holds it | the harness's own prompt; keep no secret in the shell's own variables |
| Work destroyed by another command | `find -delete`, `find -exec rm -rf {} +`, `rm -r`, `git checkout -- .`, `git branch -D`, `git push --delete`, a script that deletes | the harness's own prompt, unless the project allows the program; GitHub branch protection for a protected branch |
| A project's own settings rule with its flags in another order | a rule for `ci check --profile release` and the call `ci check --verbose --profile release` | the harness's own prompt |
| A merge or destroyed work, started another way | `Start-Process git -ArgumentList 'reset','--hard'`, `git -c alias.x='reset --hard' x` | the harness's own prompt; GitHub branch protection |
| A merge by another route | `gh api …/merges`, `timeout 5 gh pr merge 5` | the harness's own prompt; GitHub branch protection |
| A git config file edited directly | `Edit` on `.git/config` or `~/.gitconfig` | CI runs the local hooks again |
| A hooks path not spelled out | `rm .git/hook?/pre-commit`, `unlink`, `find .git/hooks -delete`, a chain of `cd` | CI runs the local hooks again |
| A hook bypass in an unusual wrapper | `bash -euxc`, `bash -c --`, `env -S`, `fish -c`, `busybox sh -c`, `-EncodedCommand`, `git rebase -x`, `git bisect run`, `git submodule foreach`, `python -c` starting `git` | CI runs the local hooks again |
| `SKIP` or an alias set another way | `Set-Item env:SKIP`, `cmd /c "set SKIP=…"`, `local SKIP=…`, `make commit SKIP=…`, `git config set alias.…` | CI runs the local hooks again |
| A command built while it runs | a variable, an alias, brace expansion, `$"…"`, a hook bypass or a merge in a command substitution in a heredoc's text, a script or `Makefile` that holds the command | the harness's own prompt; CI; GitHub branch protection |

The Jira fence recognises the status name `Done` only.

Denied although harmless, and kept so:

- a commit, a search or an `echo` whose text holds `pre-commit uninstall`, and a search for the
  word `git` with `-n`;
- `git commit -uno`, `NOSKIP=1 git status`, and a `grep` for `hooksPath` in `.git/config`;
- reading or editing a template such as `.env.example`, and printing one with another ending, such
  as `.env.demo`;
- printing one harmless value from a `.env` file, such as `grep APP_ENV .env`: the floor cannot tell
  which values are secret.

The harness's own prompt guards nothing in `bypassPermissions` mode, or for a command the project
already allows. There, only the floor, CI and GitHub stand between an agent and these commands.
