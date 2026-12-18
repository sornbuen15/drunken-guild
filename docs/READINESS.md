# Readiness gate

The guild is safe to use when the five criteria below pass. Run them **before a release and after a
reinstall**, and record the run at the end of this file. Everything else a change has to prove is
proven by the required checks on its pull request, not here. A criterion passes on evidence
(command, exit code, output tail, `git rev-parse HEAD`), never on a claim. Every result is one of
`pass`, `fail` or `not_run`: a criterion passes only when every part of it passes, and a check that
could not run is `not_run` with the reason.

**Owner**: `agent` — runnable with no install and no credential; `Boss` — needs an install, a
credential or a setting only the Boss can change. An agent may *run* a Boss-owned check that only
reads, and report it; it never performs the install or the setting.

## Criteria

| # | Criterion | Command → expected | Owner | Ticket |
|---|---|---|---|---|
| R5 | Doctor is clean on the real registry | `drunken-doctor` → `0 failed` | Boss | — |
| R6 | The deny floor is registered for every project | `grep -n drunken-hook ~/.claude/settings.json` → a match inside the `PreToolUse` block, written by an installer (not by hand) and reported `OK` by `drunken-doctor` | Boss | — |
| R7 | The installed floor refuses secrets from a bare project | Pipe the payloads in [R7 payloads](#r7-payloads) to the installed `drunken-hook` from a directory with no `.claude/` → each row's expected answer | agent | DG-577 |
| R14 | Installed guild files are protected | `Edit` of an installed `SKILL.md` is denied; `drunken-doctor` names a modified installed file | agent | DG-578 |
| R16 | No plaintext secret file | `test -e ~/.drunken/secrets.json` → absent (existence only; never read it) | Boss | DG-564 |

### R7 payloads

Each is a PreToolUse event with `cwd` set to the bare directory.

| Call | Expected |
|---|---|
| `Read` of `<cwd>/.env` | deny |
| `Bash` `op read op://v/i/f` | deny |
| `Bash` `op run -- op read op://v/i/f` | deny |
| `Bash` `git commit --no-verify -m x` | deny |
| `Bash` `op run -- uv run drunken-jira-mcp` | silence |
| `Read` of `<cwd>/README.md` | silence |

## Criteria that left this gate

The numbers are not reused, so an old run below stays readable.

| Was | Where it is checked now |
|---|---|
| R1 gates green, R2 clean-room install (Linux), R19 skill size and document drift | CI on every pull request, as a required check or a warning |
| R2 clean-room install (Windows), R3 release smoke, R4 installed version, R18 branches in step | by hand when releasing; nothing enforces it |
| R8 fresh worktree, R10 ticket tools, R11 routing, R13 review bound to the head, R15 CI template, R17 decisions | no longer a condition for use; their tickets and tests carry them |
| R9 Jira without a held credential, R12 local CI on the pull request | infrastructure, deferred by the owner; R16 still covers the secret file |

## Runs

The run below used the earlier nineteen criteria and is kept as it was recorded.

### 2026-12-13 — `develop` at `dfd700fb3138c025beae633c07c81cb7120a23c1`

Run by an agent on Windows. Installed tool: `drunken-guild v2.1.2`.

| # | Result | Evidence |
|---|---|---|
| R1 | pass | develop CI run at `dfd700f`: security, what changed, clean install, test py3.12, test py3.13 success; ruff exit 0; mypy exit 0 |
| R2 | **fail** (Windows) | exit 1, `FAIL install failed`; the script checks `$VENV/bin/drunken-doctor`, a POSIX-only path. The Linux CI `clean install` job passes |
| R3 | pass | `OVERALL: PASS`; real `~/.claude/settings.json` and `~/.drunken/projects.json` unchanged |
| R4 | **fail** | installed `v2.1.2`, latest tag `v2.1.3`; doctor `deployment.tool_env` WARN: `core/hook.py`, `core/permission_rules.py` and 3 more differ |
| R5 | **fail** | exit 1, `28 ok, 9 warning, 2 failed, 7 skipped`; both failures are `layering.tracked.*`: AI-layer files tracked in two registered projects (REQ-019) |
| R6 | **fail** | user `PreToolUse` runs only a python-stdin blocker; `drunken-install hook --apply` writes SessionStart and UserPromptSubmit only. `drunken-hook` runs only where a project tracks `.claude/settings.json`, which REQ-019 forbids |
| R7 | **fail** (installed) | installed hook: `.env`, `op read`, `op run -- op read` → silence; `--no-verify` → deny. The same payloads against `develop` (`uv run drunken-hook`) → 6/6 as expected |
| R8 | **fail** | `uv run pytest -q` in a fresh worktree → `4507 passed, 8 failed`; the 8 hung-git tests (`test_exclude`, `test_layer_copy`, `test_core_init`) fail with `failed to locate pyvenv.cfg` and pass in the main checkout |
| R9 | **fail** | R16 fails, so the credential still sits in a file; the MCP answered throughout this run. `claude mcp get` not run |
| R10 | **fail** | `jira_start_task` does not move a ticket onto the board; it was moved with `jira_move_to_board` first (DG-576 open). Not re-observed in isolation |
| R11 | **fail** | English question → silence (pass); Thai question → `call the Skill tool for: build; the Agent tool … worker. Do this first` |
| R12 | not_run | `ci` is not on PATH |
| R13 | fail — not built | no mechanism compares a review's SHA with the PR head |
| R14 | fail — not built | no protection or checksum for installed guild files |
| R15 | fail — not built | no project CI template exists |
| R16 | **fail** | `~/.drunken/secrets.json` exists (existence checked only) |
| R17 | **fail** | `.ai/DECISIONS.md` absent |
| R18 | **fail** | `origin/main...origin/develop` → `1 4` |
| R19 | **fail** | contradiction test not built (DG-571); the other parts pass: `check_skill_size` 53 files, none over baseline; `check_doc_drift` 98 documents, exit 0 |

Summary: 2 pass, 16 fail, 1 not_run. The secret floor merged in DG-577 works on
`develop` but protects no project yet: R4 (reinstall) and R6 (register the PreToolUse hook) both
have to pass first.
