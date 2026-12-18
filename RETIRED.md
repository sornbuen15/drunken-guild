# Retired — the index

What this project has withdrawn, why, and what took its place. **This file is the record;
the content itself is not tracked.**

Retiring a tracked file means removing it with Git in an authorized change and adding a row here in
the same change; history keeps the content. Older rows went through `_not_used/`, a directory that
stopped being committed (DG-291) and is no longer used for new retirements. Every path below is
reachable from the commit named beside it.

## Why the content is not published

The rule "an agent does not delete" exists so work is not lost. It is not a rule to publish, and
the two had been conflated: `_not_used/` was tracked because `.gitignore` never mentioned it, not
because anyone decided it should be. Sixty-seven files of withdrawn code sat on a public MIT
repository, and it cost more than disk:

- **A drifted duplicate was being published beside the real file.**
  `skills-superseded-by-toolkit/git-workflow/SKILL.md` is 73 lines against the live file's 196.
  Those are the exact numbers `CLAUDE.md` cites as this project's founding disaster. The repository
  that exists to eliminate that duplicate was shipping it where anyone could copy the wrong one.
- **It generated real work.** Dependabot raised three alerts against a retired lockfile for a
  package version nothing installs, crowding a genuine `cryptography` alert; then opened
  [#23](https://github.com/sornbuen15/drunken-guild/pull/23) to bump it, which was merged, and which
  conflicted with the pull request retiring that very file.
- **It was a second archive.** Git history is the first. Keeping a parallel copy of withdrawn code
  in the tree is the two-surfaces failure this repository was built to cure, turned on itself.

## What is here

| what | why it went | replaced by | recover from |
|---|---|---|---|
| `board-mcp/` — `src/board_mcp/` and three test modules | a board beside Jira is a second surface that can disagree with the first (DG-250). The project's own board held three cards last touched 2026-07-22, using a prefix retired in DG-244, while every real ticket went through Jira | Jira, via `drunken-jira-mcp` | `ed42b6c` |
| `skills/` — `agentic-kanban`, `kanban-io`, `next-task`, `squad-workflow` | all four read or wrote the local board | nothing; the board is gone | `abe5df1` |
| `scripts/` — `scripts/kanban/`, `scripts/mcp/` | the local board's implementation, including `kanban-server.js` | `drunken-jira-mcp` | `abe5df1` |
| `examples/` — `04-next-task`, `05-agentic-kanban`, `pre-jira-fixtures/` | recorded output of skills that no longer exist, and the last `board/<lane>/` fixtures | nothing | `abe5df1` |
| `skills-superseded-by-toolkit/` — the losing half of five name collisions | authored in four places; in every collision the kept copy was newer, longer, or identical — never worse | the same-named skills under `skills/<category>/` | `abe5df1` |
| `agent-layer-stubs/` — eight stubs from `.agents/skills/` | each was a thinner copy of something richer, or a persona written before the roster settled. Assessed one at a time, because "it looks like a duplicate" is how real content gets lost | `agents/`, now the single source Antigravity reads | `b72b433` |
| `requirements/` — `requirements.txt` | 113 lines adrift from `pyproject.toml`, and nothing read it | `uv.lock`, exported on demand | `4c4c97c` |
| `templates/mcp-settings.json` | superseded by generated MCP configuration | `drunken-config` | `abe5df1` |
| `vendored-skills-unlicensed/` — `debug-mantra`, `post-mortem`, `scrutinize`, `management-talk` | never authored here. All four are byte-identical to the `9arm-skills` pack, which carries no licence file and no reachable upstream, so this repository could not redistribute them under its own MIT licence (DG-263). What a session actually loaded was never this copy — the installed files are symlinks into that pack | nothing. `think-analyze-isolate` covers the running-things half of `debug-mantra`; the rest have no replacement here | `d41d99d`, at their original `skills/` paths |
| `guild-templates/` — the whole `.guild_templates/` set: `CLAUDE.md`, `.cursorrules`, `CONVENTIONS.md`, `.aider.conf.yml`, `SESSION_CHECKPOINT.md` | a second template set beside `templates/`, and the stale one — it told agents to shell out to the Jira bridge script, parked work with a retired `board_*` tool, gave three commit formats none of which is `git-workflow`'s, and its Aider config loaded a path that exists in no project it was copied into. It was still the set `Integration-Guide.md` sent new projects to (DG-337) | `templates/`, where the Cursor, Aider and checkpoint files were rewritten to defer to the project's `CLAUDE.md` rather than restate it. `check_doc_drift.py` fails any document that names the old set | `ba6077c`, at `.guild_templates/` |
| `scripts/` — `clean_host_config.py`, `migrate_env_to_registry.py`, and `tests/test_clean_host_config.py` | first step of the 2.0.0 re-scope (DG-348, group 8). No file referenced `clean_host_config.py`: `drunken-config --kind host` already prunes this project's retired servers on every regeneration (DG-286). `migrate_env_to_registry.py` was a one-off `.env` migration that had done its job, and its only live mention was a remediation message pointing new users at it (DG-351) | `drunken-config --kind host` for host config; `scripts/set_secret.py` for putting a credential into `secrets.json`, which the onboarding error now names | `195c9ea`, at their original `scripts/` and `tests/` paths |
| `antigravity-plumbing/` — `.agents/AGENTS.md`, `.agents/hooks.json`, `templates/AGENTS.md`, `scripts/install/install_host_docs.sh`, `scripts/check_worktree_isolation.py`, `scripts/sync_customizations.py`, their tests; and, edited out in place, the `toolCall` branch of `approval_hook.py` (payload mapping, its own `render`, the payload debug log and `paths.antigravity_payload_debug_path`), `doctor`'s `~/.gemini` roots, and the Antigravity trees of both install scripts | Antigravity had been "supported, not recommended" since DG-301, and this was plumbing only it used — including a copy of `CLAUDE.md` that put the deny list in a file the hook never reads (DG-340). Inventory group 6 of the 2.0.0 re-scope, approved by the Boss 2026-09-11 (DG-349). Another agent is not banned: it follows the same rules as Claude, with its own name in the author and the `agent:` label | **Update, DG-390:** the vendor-neutral target arrived — the root `AGENTS.md`, not a reuse of this row's `templates/AGENTS.md` path, which stays retired; `git-workflow`'s One Working Tree rule, now vendor-neutral, for what `check_worktree_isolation` enforced | `195c9ea`, at their original paths |
| `skills-no-flow/` — skills `python-quality-gates`, `project-hygiene`, `confluence-sync`, `zero-defect-mindset`, `ai-output`; `scripts/confluence_bridge.py` and `tests/test_confluence_bridge.py` | none serves a step of the 2.0.0 flow (/prd → /clarify → /ddd → /breakdown → /build → /audit). `python-quality-gates` hard-coded this repo's layout into a skill installed everywhere (DG-347); `project-hygiene` already deferred every rule to `git-workflow`; `confluence-sync` could not run outside this repo and hard-coded one project's ADRs (DG-346); the two mindset skills restated what the build step does. Groups 2 and 3 of the re-scope, approved by the Boss 2026-09-11 (DG-352). The fifteen general skills that moved in the same change are *not* retired — they live unchanged in `plugins/drunken-extras/skills/` | a project's own build/test/lint commands in its `AGENTS.md`; `git-workflow`; the `/build` step | `fcc52de`, at their original `skills/` and `scripts/` paths || `scripts/` — `setup_git_hooks.py` | it installed a local `pre-push` hook refusing a push to `main` or `develop`. The GitHub rulesets on both branches already require a pull request and passing checks, block force-push and deletion, and list **no bypass actors** — the server refuses the push whatever the local hook does. It duplicated a control that cannot be bypassed with one that can, by not being installed. `pre-commit install` is a different thing and is still required (DG-354) | the rulesets on `main` and `develop`; `pre-commit install` for the local gates | `3451136`, at `scripts/setup_git_hooks.py` |
| `skills-superseded-by-the-flow/` — `spec-to-backlog`, `backlog-refinement`, `task-estimation`, `issue-intake`, `audit-to-backlog`, `local-progress-reporter`, `project-audit-reviewer`, `test-report-generator`, `core-engineering`, `anti-regression` | the 2.0.0 flow was one command per step — six at the time, seven since DG-386 added `/replan` — and these ten were built around four that no longer exist — `/init-project`, `/refine`, `/estimate`, `/report` — plus four mindset skills that restated what a build step does. Nothing in them is lost: the backlog generation, the urgency-from-MoSCoW mapping, the sequence-what-shares-files rule, the two-axes rule, the estimate-lives-nowhere rule, the blast-radius check, the debugging mantra and the seen-failing-first rule are all carried into the six. What changed is that they are now **one file per step of a flow** instead of ten skills that each had to be discovered (DG-353) | `skills/flow/` — `prd`, `clarify`, `ddd`, `breakdown`, `build`, `audit` | `3451136`, at their original `skills/` paths |

| `discord-machinery/` — `src/service/` (listener, router, runner, utils, approval manager, daemon client), `src/discord_mcp/`, `src/core/away.py`, `scripts/jira_bridge.py`, `scripts/qa_automation.py`, `scripts/setup_daemon_service.py`, `scripts/check_pending_approval.py`, and sixteen test modules; and, edited down in place, `approval_hook.py` → `src/core/hook.py` | about 3,000 lines existed to carry one question to a phone and one answer back. The 2.0.0 target answers it differently: Remote Control is where a Claude session is watched, Jira and pull requests are the shared screen for everything else, and Discord becomes one-way notification — a line and a link for a PR being ready, today's MVP, audit gaps, or an agent needing a decision. What the hook keeps is the half that was never about asking anyone: the deny floor, which refuses what `.claude/settings.json` denies and refuses a call it cannot read, and is silent otherwise. Group 5 of the 2.0.0 re-scope, approved by the Boss 2026-09-12 (DG-355). `promote_permissions.py` is deliberately kept: it is usable by hand | `src/core/notify.py` for notifications; `src/core/hook.py` (`drunken-hook`) for the floor; asking the Boss in the conversation for approval; the `drunken-jira-mcp` tools for what the bridge script did; `/audit` for the QA gate | `7d5b9d1` for `approval_hook.py` and its tests, at their original paths; `37e711b` for everything else |
| `cli-shrink/` — `src/core/status.py` and `tests/test_core_status.py`; and, edited out in place, `config_gen`'s whole CLI (`build_parser`, `main`, `_emit_install`) | ten console scripts shipped once, and group 7 of the re-scope brings it to four an operator types plus two pieces of plumbing nobody does (DG-356). `drunken-status` re-derived what `/audit` reports, from the same sources, with a second opinion about what "where things stand" means. `drunken-config` had three jobs and lost one outright: the MCP configuration it generated is now a constant, because the project moved into every tool call (DG-341), and a constant needs no generator. The other two were moved rather than dropped — merging into a host's own config file, and the pinned install line that `uv tool install` needs because it ignores `uv.lock` | `/audit`, which gained the state-of-the-work step and the rule that "could not ask" is not an empty answer; `scripts/install/install_mcp.sh`, which prints the constant; `onboard_project.py --merge-mcp-config` for the host merge; `drunken-doctor --requirements` for the pins, so the tool that reports the drift is the one that prints the remedy. The `config_gen` module itself stays as the library all of that calls | `472f299`, at `src/core/status.py` and `tests/test_core_status.py` |
| `.claude-plugin/plugin.json` — the repository's own plugin manifest | **0 bytes from the commit that created it** (`9b4aca6`, 2026-08-22) and never edited since, with no `marketplace.json` anywhere in the tree: the plugin route was never built, not broken (DG-379). Nothing referenced it — no document, script, test or CI job — and no document ever claimed drunken-guild installs as a plugin, so removing it deletes no promise. A second install surface beside the installer scripts is the failure this repository exists to cure. `plugins/drunken-extras/.claude-plugin/plugin.json` is a real 519-byte manifest describing the optional extras bundle and **stays** — this row is about the root file only | `scripts/install/install_skills.sh` and `install_agents.sh`, the only install route that has ever worked | `9b4aca6`, at its original `.claude-plugin/plugin.json` path |


| `templates/CLAUDE.md` | a 211-line rulebook that predated REQ-015's one-line `CLAUDE.md` adapter and restated coordination rules inline — the Jira lifecycle, the approval protocol, git, what must never be deleted. Those rules now live in a project's own `AGENTS.md`, written once by `drunken-init`, and nothing else restates them. `templates/CONVENTIONS.md`, `.cursorrules` and `.aider.conf.yml` pointed at this file as "the authority"; all three now point at `AGENTS.md` instead (DG-427) | a project's own `AGENTS.md` (REQ-015), via `drunken-init` | `git log --follow -- templates/CLAUDE.md`, its last commit before this retirement, at its original path |

| `skills/documents/task-answers/` | answered only questions about ongoing technical work, leaving ordinary conversation outside its scope; the owner asked for one general response standard | `skills/documents/clear-responses/SKILL.md` | `f37c8b6`, at its original path |
| `hub-and-session-monitoring/` — `drunken-hub`, Dashboard/control assets, live-session discovery, session metadata storage, Codex child observation, their documentation and tests | the owner reviewed the shipped product and found that provider-limited observations did not deliver the machine-wide agent, session, subagent, task and ticket visibility needed to justify operating it; task dispatch was secondary and did not make the product valuable | nothing; project resources, workflow, registry, Jira integration and reusable worktree support remain | the parent commit of the retirement change, at the original paths |
| `scripts/verify_dg517_headings.py`, `scripts/verify_dg522_headings.py` | one-time proofs that two documentation rewrites lost no heading; they compare against a branch point that is long merged, and nothing runs them | nothing; the rewrites are merged | `ecfefa0`, at their original paths |
| `scripts/promote_permissions.py` | copied every local allow rule into the tracked settings in one go and emptied the local file; nothing runs, tests or documents it, and widening permissions in bulk is the opposite of reviewing each rule | edit `.claude/settings.json` by hand, in review | `ecfefa0`, at its original path |

## Recovering one

```bash
git show <commit>:_not_used/<path>
git checkout <commit> -- _not_used/<path>
```

Rows whose last column names an original path are the exception: those things were never inside
`_not_used/` in git. They were removed straight from where they lived, so recover them from there
instead — `git show d41d99d:skills/workflow/debug-mantra/SKILL.md`,
`git show ba6077c:.guild_templates/CLAUDE.md`, `git show 195c9ea:scripts/migrate_env_to_registry.py`,
`git show 195c9ea:.agents/AGENTS.md`.

Each retired directory kept its own `RETIRED.md` with the long reasoning; those are in the same
commits.

## Adding to this list

Remove the file with `git rm` and add a row here in the same change: what went, why, what replaced
it, and a commit to recover it from. The row has to carry the reason on its own; the content is
only in history.
