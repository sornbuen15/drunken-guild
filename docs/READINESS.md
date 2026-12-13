# Readiness gate

The guild and its infra are ready for production use when every criterion below passes. Re-run the
whole gate after every merge to `develop` and after every reinstall, and record the run at the end
of this file. A criterion passes on evidence (command, exit code, output tail, `git rev-parse HEAD`),
never on a claim. Every result is one of `pass`, `fail` or `not_run`: a criterion passes only when
every part of it passes, and a check that could not run is `not_run` with the reason.

**Owner**: `agent` — runnable with no install and no credential; `Boss` — needs an install, a
credential or a setting only the Boss can change. An agent may *run* a Boss-owned check that only
reads, and report it; it never performs the install or the setting.

## Criteria

| # | Criterion | Command → expected | Owner | Ticket |
|---|---|---|---|---|
| R1 | Gates green on `develop` | `gh run list --branch develop --limit 1` → `success`; `uv run ruff check src/ tests/ scripts/` and `uv run mypy src` → exit 0 | agent | — |
| R2 | Clean-room install works on every supported OS | `./scripts/verify_clean_install.sh` → exit 0 on Linux **and** Windows | agent | — |
| R3 | Release smoke passes | `uv run python scripts/release_smoke.py` → `OVERALL: PASS` | agent | — |
| R4 | The installed guild is the released guild | `uv tool list` version = `pyproject.toml` version at the latest tag; `drunken-doctor` `deployment.tool_env` → `OK` | Boss | — |
| R5 | Doctor is clean on the real registry | `drunken-doctor` → `0 failed` | Boss | — |
| R6 | The deny floor is registered for every project | `grep -n drunken-hook ~/.claude/settings.json` → a match inside the `PreToolUse` block, written by an installer (not by hand) and reported `OK` by `drunken-doctor` | Boss | — |
| R7 | The installed floor refuses secrets from a bare project | Pipe the payloads in [R7 payloads](#r7-payloads) to the installed `drunken-hook` from a directory with no `.claude/` → each row's expected answer | agent | DG-577 |
| R8 | A fresh worktree is workable | `git worktree add` from `origin/develop`, `uv sync --extra dev`, `uv run pytest -q` → `0 failed` | agent | — |
| R9 | Jira MCP answers without the agent holding a credential | `claude mcp get drunken-jira-mcp` → the launch command is `op run … -- …` or an HTTP URL to its container; **and** R16 passes; **and** a `jira_search_issues` call succeeds | Boss | DG-564, DG-572 |
| R10 | Ticket tools leave the board truthful | `jira_start_task` → ticket In Progress **and** on the active board; `jira_submit_for_review` → In Review | agent | DG-576 |
| R11 | Routing never orders action on a question | `printf '{"prompt":"<question>"}' \| drunken-install route` for an English and a Thai question → no `build`/`worker` suggestion, no `Do this first` | agent | DG-566 |
| R12 | Local CI reports on the PR | `ci status` → up; the PR shows a commit status for its head SHA | Boss | DG-582 |
| R13 | Review evidence is bound to the PR head | a review whose SHA differs from the PR head is rejected | agent | DG-567 |
| R14 | Installed guild files are protected | `Edit` of an installed `SKILL.md` is denied; `drunken-doctor` names a modified installed file | agent | DG-578 |
| R15 | A project CI template enforces the gates | a PR missing coverage or carrying a known vulnerability is blocked | Boss | DG-569 |
| R16 | No plaintext secret file | `test -e ~/.drunken/secrets.json` → absent (existence only; never read it) | Boss | DG-564 |
| R17 | Owner decisions are recorded and pinned | `.ai/DECISIONS.md` exists; removing a decision line fails a test | agent | DG-562, DG-563 |
| R18 | `develop` and `main` do not diverge | after a release, `git rev-list --left-right --count origin/main...origin/develop` → left `0` | Boss | DG-568 |
| R19 | Skills stay within budget and consistent | `uv run python scripts/check_skill_size.py` and `uv run python scripts/check_doc_drift.py` → exit 0; the contradiction test passes | agent | DG-571 |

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

## Ticket map

Open DG-561 tickets with no criterion, because they build something new rather than make the
existing system ready: DG-570, DG-573, DG-574, DG-575, DG-579, DG-580, DG-581.

Criteria with no ticket: R1, R2 (Windows), R3, R4, R5, R6, R8. R1, R3, R4 and R5 are ongoing
checks or Boss actions; R2, R6 and R8 are defects that need a ticket.

## Runs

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
