# Changelog

A change to **how the flow itself works** is a minor or major release and has an entry here
(REQ-022). `drunken-install status` quotes the newest entry before an update is applied.

The top heading is the version this tree declares in `pyproject.toml`; `Unreleased` stands in
while a release is being prepared, and is renamed to the version when it is tagged
(`tests/test_install_agents.py::TestTheChangelog`).

## Unreleased

### Fixed
- The guild block no longer names `skills/...` paths, which exist only in the guild's own repository.
- The guild block no longer calls Jira optional. Each project's own rules decide.
- `drunken-init` no longer resets the permissions of an existing `~/.drunken`. Only a new folder is
  made owner-only; `drunken-doctor` still warns when other users can read it.
- `drunken-init --migrate-ai-layer --path <checkout>` works on a project that is not registered yet,
  and the refusal to register a project that tracks `AGENTS.md`/`CLAUDE.md` prints that command.
  Before, each of the two asked for the other to run first.
- The content scan no longer reads an escaped regex such as `\\(sys.stdin\\)` as a network share,
  so `drunken-doctor` stops failing on such a Claude permission rule. A network share is still found.

### Added
- A session of another project may no longer edit the guild's repository. A bug or gap found there is
  reported to the owner for a guild ticket; the guild block and the session hint say so.

**In a project under the guild:** run `drunken-init --guild-block` to refresh its block.

## 2.3.0 — 2026-12-28

### Added
- `drunken-jira-mcp --shared` keeps one Jira server for every session on the machine, so 1Password
  asks for a fingerprint once and not in every session. `--stop-shared` ends it. It is optional; how to
  turn it on is in `src/jira_mcp/README.md`.

### Fixed
- `drunken-init --guild-block` refreshes the guild block of a project that keeps `AGENTS.md` in its
  own Git. It used to refuse, so those projects kept an old table.

### Removed
- `templates/claude-session-hook.md`. `drunken-install hook --apply` registers the session hook for
  every project, and the old one made each answer end with a list of skills that were not used.

**In a project that copied the old hook:** remove the `SessionStart` entry that starts with
`Work as the guild` from its `.claude/settings.json`.

**After updating:** run `drunken-install all`, then `drunken-install hook --apply`. To share one Jira
server, register it again with `--shared`:

```bash
claude mcp remove --scope user drunken-jira-mcp
claude mcp add --scope user drunken-jira-mcp -- <path to drunken-jira-mcp> --shared
```

## 2.2.1 — 2026-12-23

### Fixed
- The floor refuses a force push, a hard reset, a forced clean and a recursive forced delete in every
  project. It used to refuse them only in a project that listed them in its own
  `.claude/settings.json`, which most projects and new worktrees do not have.
- The worker role brings the untracked `AGENTS.md` and `.claude/` into a new worktree before it edits.

### Changed
- The documents say that the deny floor runs in Claude Code only.
- `drunken-doctor` reads the common ways to write `default_install_hook_types`, and says how to
  rewrite a form it cannot read.
- The installer, doctor and hook code is split into smaller files. No fence was removed.

**After updating:** run `drunken-install all`, then `drunken-install hook --apply`.

## 2.2.0 — 2026-12-22

### Changed
- The session and prompt hooks suggest a skill or an agent instead of ordering one. `AGENTS.md` and
  the person you work for decide what is authorized.
- A pull request is blocked by safety checks and tests only. Documentation drift, ticket ids in new
  code, and branch and commit names print a warning and leave it mergeable.
- Local CI is an optional early check in `/build`. A missing or failed report no longer holds a
  pull request back.
- The readiness list holds the five safety criteria, run before a release and after a reinstall.
- `jira_start_task` and `jira_submit_for_review` also move the issue from the backlog to the board.
- `drunken-install` is the only installer. The shell scripts `install_skills` and `install_agents`
  are retired; `scripts/install/build_indexes.py` rebuilds the committed indexes.

### Added
- `drunken-install` registers the deny floor as a user-level hook, so it holds in every project on
  the machine.
- The floor refuses a merge or a push to `main`, `master` or `develop`, Python reading its program
  from stdin, and an edit of an installed guild file.
- A CI template for a project that wants the workflow's gates.

### Security
- The secret floor is built in: a project's settings cannot remove it.
- The secret floor refuses the ordinary ways to show a secret, not only `Read`: `cat` or `grep` on a
  `.env` file, anything that opens `~/.drunken`, a tool's sign-in file or a private key, and commands
  such as `gh auth token` or `op read`. Use `grep -c` to see whether a key is set. Templates such as
  `.env.example` stay readable through the shell.
- Every shell fence now reads the `Monitor` tool and the Claude app's terminal too.
- `docs/fences.md` says where each kind of secret belongs, 1Password first.
- The floor reads the `PowerShell` tool and commands inside a wrapper, such as `bash -c`.
- A quote in a comment or a heredoc no longer hides the lines after it from the floor.
- `docs/fences.md` lists what the floor does not stop. Read it before relying on the floor.

### Fixed
- The prompt hook stays quiet on pasted text, compaction summaries and questions.
- The clean-install check passes on Windows.

**After updating:** install the new version, run `drunken-install all`, then
`drunken-install hook --apply`. The hooks already on a machine keep their old text until then.

## 2.1.3 — 2026-12-07

### Changed
- `/build` hands a pull request off through `references/local-ci-handoff.md` when a project has
  selected local CI: the report must pass and verify against the pushed head SHA before the pull
  request is opened as ready. Projects without local CI keep their normal workflow.

### Security
- The development lockfile moves `filelock` from 4.2.4 to 4.3.3, clearing 30 known advisories
  reported by `pip-audit`. `filelock` is a development-only dependency and is not installed with
  the package.

### Fixed
- `uv.lock` on `main` recorded the project as 2.1.0; it now matches `pyproject.toml`.
- Install instructions pin the current tag instead of `v2.1.0`.

## 2.1.2 — 2026-11-15

### Fixed
- Retired local material under `_not_used/` is excluded from worktree-layer inspection, so
  `drunken-doctor` no longer descends into inaccessible pytest temporary directories there.

## 2.1.1 — 2026-11-15

The documentation now has one canonical workflow path, with setup, operator, integration and
reference material clearly separated.

### Changed
- Added the concise seven-step workflow guide with its evidence and local-CI boundary.
- Clarified which document owns each user-facing explanation and removed navigation ambiguity.

## 2.1.0 — 2026-10-14

Skills-first SDLC workflows work from project context, keep Jira optional, and leave important
scope and release decisions with the project owner. Security and session handoff practices are
available as optional skills.

### Added
- The core workflow skills can start from existing project context, handle small work directly,
  and continue without Jira; Jira-backed planning remains available when registered.
- Skills and documentation for optional security assessment, release preparation, deployment
  preparation and machine-local session checkpoints.
- Skill routing and compatibility guidance for deciding when a skill or agent fits the requested
  work, with documented limits instead of universal agent claims.

- `deployment-preparation` prepares a target-specific preflight, verification and recovery plan.
  It does not deploy, and is available with the other optional extras.
- `/session-checkpoint` carries optional handoff context in an ignored, machine-local file; only its
  blank template is tracked.
- `docs/OPTIONAL-SDLC-PRACTICES.md` maps optional security, release and deployment practices to
  the skills and checks already available in the repository.

### Changed
- `secure-by-design` now offers optional risk assessment, threat modeling, development checks,
  focused review and configuration assessment. The reviewer role offers a focused security review
  when requested or required by project guidance; it does not impose a default gate.
- `release-notes-writer` prepares release notes and a project-specific readiness summary. It does
  not impose a version scheme or tag policy, and release preparation stays separate from deployment.
- Skill routing distinguishes release preparation, deployment preparation and deployment requests
  instead of treating the word "release" as a deployment action.
- Jira-backed planning can move selected backlog work to the active board when the owner delegates
  a same-day assessment and immediate start; other backlog moves still need the owner's decision.

## 2.0.3 — 2026-10-12

The per-prompt routing hook stops over-triggering and sends build work to the worker agent.

### Fixed
- `drunken-install route` no longer over-triggers on a pasted log, a quoted block or fenced
  code: it now considers only the first 400 characters of a prompt, strips log-looking lines,
  quoted lines and `<pasted_content>`-style blocks before matching, and caps a nudge at the two
  highest-scoring categories and five names in total — a pasted `drunken-doctor` log used to
  nominate as many as 10 skills in one run. It also tells a role (`worker`, `reviewer`,
  `manager` — installed as both a skill and an agent) apart from a plain skill: a role is named
  through the Agent tool with its `subagent_type`, everything else through the Skill tool
  (DG-521).
- A Thai or English ticket hand-off (a Thai "do ticket ALPHA-12", "implement ticket ALPHA-12")
  routes to `build` and the `worker` agent; a ticket key needs a Jira-looking shape (`utf-8` is not
  one), and bare "plan" or "architecture" without a work word no longer nominates anything. A real
  request after a pasted log is still found (noise is stripped before the 400-character window).

### Changed
- The documents tell one story: README (what and install), GETTING_STARTED (first project), a 150-line
  operator guide that opens with the same product description, and CONTRIBUTING for the clone path.
  The guide no longer tells a tag-install user to `git clone`, no longer asks for a `.mcp.json` in
  every checkout (declare the MCP server once per machine), shows PowerShell beside bash, and points
  at `drunken-doctor` instead of listing its checks. Stale cross-references and references to the
  retired board and approval servers are gone. `docs/REFERENCE.md` keeps the long detail word for
  word (DG-517, DG-522).
- `scripts/check_doc_drift.py` now fails on a broken relative link or anchor, a `§` reference to a
  section that does not exist, a gap in numbered headings, and a claim that the registry can be
  committed (DG-522).

### Measured
Scratch runs of `claude -p` on a Thai build ticket with edits allowed, four runs per side and the
same 53 skills and 24 agents available: without the hook the `worker` agent ran in 1 of 4 and the
test skills in 0 of 4; with it, 4 of 4 and 4 of 4. The `reviewer` agent ran in 0 of 4 both ways.
Cost per run rose from about $0.21 to $0.43 on average (range $0.13 to $0.68), because the work now
runs in an agent. Small samples on one small task: a direction, not a price.

## 2.0.2 — 2026-10-12

Makes the guild's skills and agents reach a session, brings the older ones back, and fixes what
the installed 2.0.1 showed on real projects. Delivery is proven; whether the model then follows
the routing is measured below (scratch runs, three per cell, so a direction, not a proof).

### Added
- `drunken-install context` prints the routing rule and the skills and agents actually installed
  (names only, at most 2,500 characters, never raises), and `drunken-install hook` (plan by
  default, `--apply`, `--remove`) puts it into the user Claude settings as a SessionStart hook, so
  every session gets it with or without a project `AGENTS.md`. The hook records the absolute path
  of the executable, backs up `settings.json` first, refuses invalid JSON, never touches other
  keys, and `drunken-doctor` (`routes.session_hook`) runs the recorded command to prove it works
  (DG-513). `scripts/measure_routing.py` measures which Skill and Agent tools a session really calls.
- `drunken-install extras` installs the 16 older skills (including `universal-ui`,
  `universal-ux`) and 15 specialist agents (including `laravel-developer`, `qa-engineer`,
  `security-engineer`) that lived in `plugins/drunken-extras` and were installed nowhere. Plan by
  default, `--apply` writes, `--only` picks names, nothing is removed or overwritten. Retired items
  (local-board kanban skills, unlicensed packs) are not restored (DG-512).

- `drunken-install route` is a `UserPromptSubmit` hook: it matches the prompt against a Thai and
  English keyword table (one data file, `src/core/data/route_keywords.json`) and names the installed
  skills or agents to call, at most 600 characters, nothing for a prompt that matches nothing, never
  echoing the prompt. `hook --apply` and `--remove` now manage both hooks; `drunken-doctor` checks
  `routes.prompt_hook` (DG-515).
- `scripts/release_smoke.py` builds the wheel, installs it into a throwaway venv under a temp home and
  checks install, extras, prune, both hooks, the doctor and that the real settings are untouched; it
  is step 0 of the release checklist in CONTRIBUTING.md (DG-514).
- `scripts/check_skill_size.py` keeps skills (120 lines) and agents (100 lines) light: a new file over
  the limit fails and a file already over may only shrink (DG-516).
- `drunken-doctor`'s `processes.orphans` check lists leftover session processes with a dead
  parent and a known-leftover command line (a shell snapshot, a stdin interpreter, `uv run`,
  `drunken-jira-mcp`), and **lock holders** — a process whose executable sits inside the installed
  guild tool, whatever its parent, labeled `orphan` or `held by session <ppid>`. `drunken-install
  reap` plans the same list; `--apply` re-verifies every id (same pid, same start time, parent
  state unchanged) immediately before terminating it, terminates orphans unconditionally, and
  terminates a held lock holder only with `--include-held` — stopping one can make Jira tools
  unavailable until the session restarts it. Nothing is ever killed by inference, and an unreadable
  process table refuses rather than reporting a clean, unchecked list. `drunken-install
  skills`/`agents`/`all` print a one-line warning, before writing anything, naming how many lock
  holders exist and the exact command to clear them (DG-518).
- README.md is now 54 lines with the seven-command flow diagram and a five-command install, GETTING_STARTED.md is 100 lines, and everything they used to carry moved word for word into `docs/REFERENCE.md` and `REPOSITORY_MAP.md`; the new `concise-docs` skill covers guides, test cases, status reports, release notes, tickets and chat summaries (DG-517).

### Fixed
- After `extras --apply`, `status` called all 16 extras "retired" and `skills --prune --prune-apply`
  would have deleted them; the retired list no longer names them. The hook recorded the first
  `drunken-install` on PATH instead of the one running; it now records the running executable, as an
  absolute path (DG-514).
- `drunken-doctor` no longer warns forever about `~/.drunken` permissions on Windows: it reads the
  ACL from `icacls` instead of a synthesized mode, and an ACL that still grants another account
  warns (DG-509).
- An empty, BOM-prefixed or truncated `projects.json` gives a typed error naming the file instead of a
  traceback, and a registry with a `version` but no `projects` object is refused (DG-507).
- `content_scan` reads `.claude`/`.gemini` at any depth, a differently cased `.Claude`, and a
  nested `.mcp.json`; a real `.venv`, `node_modules` or `vendor` install is still stepped over
  (DG-508).
- The install documents pinned `v2.0.0`, left out `extras` and `hook`, did not say to close every Claude window before `uv tool install --force` on Windows, and taught moving a project's AI layer out of git without saying that a new git worktree then has no `AGENTS.md` (DG-511); README and GETTING_STARTED now say all four.
- The installer no longer explodes on two Windows junctions that point at each other: it walks
  without entering a link and still refuses it (DG-510).

### Known and open
- Routing, measured with `claude -p` in scratch projects: on an existing project the session-start
  text alone made 0 of 24 UI and test runs call a skill; with the prompt hook, UI, test and security
  prompts called the matching skill in 12 of 12 runs, and a bug-fix prompt in 1 of 3. A new-project
  prompt called `/prd` in about 10 of 12 runs with or without a hook. Agents (`worker`, `reviewer`)
  were not measured. The keyword table is the weak spot: a prompt it does not match gets no help.
- A project's AI layer is absent in a new git worktree when it is untracked (DG-511).
- The hang first reported for one installer test on Windows did not reproduce and is not explained
  (DG-510); locale-dependent `icacls` parsing and a real domain-joined machine are unverified (DG-509).
- The server-side registry reader still silently drops a version-2-looking file without `projects`.

## 2.0.1 — 2026-10-11

Found by the first `drunken-doctor` run of the installed 2.0.0 on real projects.

### Fixed
- `drunken-doctor` no longer fails this repository's own checkout when it runs from the installed
  package, and the exemption needs the registry id `drunken-guild` as well as the checkout's own
  pyproject (a pyproject alone is a string any project controls) (DG-503).
- `content_scan` no longer reads a third-party package's `CLAUDE.md` inside a project's `.venv`,
  `node_modules` or Composer `vendor` as the project's own AI layer. A directory is stepped over only
  by a marker the installer writes, never by name, and never when it is `.claude`/`.gemini` at the
  root, directly holds an instruction file, or has a git-tracked one below it (DG-505).

### Added
- `drunken-init --remove-project <id>` removes a registry entry after copying the whole registry to
  `projects.json.bak-<UTC time>`; it refuses an unknown or empty id, writes through a symlinked
  registry, swaps the file atomically, and cannot be combined with another action (DG-506).

### Known and open
- An unreadable or empty registry still raises a traceback (DG-507); `.claude`, `.mcp.json` nested or
  in another case are not read by `content_scan` (DG-508); a pyproject line scan can be fooled by a
  multiline string (DG-504); DG-490, DG-491, DG-496 as in 2.0.0.

## 2.0.0 — 2026-10-11

The flow is one standard that an agent can run on any project.

### The flow (REQ-001, REQ-004, REQ-012, REQ-021, REQ-024)
- Seven steps: `/prd` → `/clarify` → `/ddd` → `/breakdown` → `/build` → `/audit`, and `/replan`.
- Every step starts from what a project already has — a new folder, code with no PRD, requirements
  in another shape, a Jira backlog someone else cut, or a single task or bug — and finishes fast when
  it has nothing to change. No step stops at "no PRD.md".
- `/breakdown` searches Jira first and binds an existing ticket instead of creating a duplicate.
- `/prd` reads `.md`, `.txt` and `.pdf` drafts as data: it cites the page, sends the unclear to
  Inferred, and never copies a draft.
- Every step ends by naming the next one.

### A project stays clean (REQ-019, REQ-020)
- A project's AI layer comes from one private config repo (`drunken-init --config-repo`).
- `drunken-init --migrate-ai-layer` moves a layer a project already committed out of its git: back up,
  exclude, untrack (staged; you commit it).
- A project carries no `.mcp.json`; `drunken-jira-mcp` is declared once per machine at user scope.
- Jira credentials live in no git repository.

### Safety (REQ-023)
- A native `pre-push` hook scans every push, including a solo tag and a push of deletions only; "already
  public" is asked of the push target itself.
- The hook floor covers linked worktrees and `core.hooksPath`.
- Known limits: DG-490, DG-491, DG-496.

### Install and update (REQ-022, REQ-008)
- The skills, roles and agent adapters ship inside the package. `drunken-install` installs and updates
  them with one command on Windows and POSIX, and `drunken-install status` says what an update would
  change before it is applied.

### Not in 2.0.0
- Antigravity, Aider and Gemini CLI (2.1).
