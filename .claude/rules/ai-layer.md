---
paths:
  - "skills/**/*.md"
  - "agents/**/*.md"
  - "templates/**"
  - "examples/**/*.md"
  - "plugins/**/*.md"
---

# Authoring the AI layer

This half has no compiler, so its structure is the only thing keeping it consistent.

<!-- Moved out of CLAUDE.md in DG-360. It applies only while a skill, agent or
     template is being written, which is what `paths:` above says, so it costs
     nothing on every other turn. The floor that must hold whatever is being
     touched stayed in AGENTS.md (CLAUDE.md is only the `@AGENTS.md` adapter,
     since DG-391). -->

## Skill files

Every `SKILL.md` lives at `skills/<category>/<skill-name>/SKILL.md` and follows this shape:

1. YAML frontmatter delimited by `---`, containing `name:` (kebab-case) and `description:`.
   **The description carries the activation triggers** — state when to apply the skill and end with
   the slash command. There is no separate `**Trigger/Keywords:**` line.
2. `# Skill: <Title>`
3. `**Version:**` — optional SemVer.
4. `**Description:**` — one line.
5. `---`
6. A `<system_prompt>` block. `<role>`, `<constraints>` and `<output_format>` are always required;
   `<core_instructions>` or `<execution_rules>` and domain-specific blocks are optional.

**A skill that calls an MCP tool must name the server it requires in `<constraints>`**, so a project
without that server learns why the skill will not run.

**The description is the trigger, and it is the only one.** Nothing matches keywords: the
`description` of every installed skill is loaded at startup and the model decides from it, so a
skill whose description does not say *when* it applies is a skill that never fires. Write it as an
activity trigger — "Use when …" — and keep it **at most 400 characters**. Claude Code itself cuts
one skill's `description` plus `when_to_use` at 1,536 characters in the listing (a per-skill cap,
not a total: https://code.claude.com/docs/en/skills); 400 is this repository's tighter limit. The
description costs on every turn, of every session, so `tests/test_skill_description_budget.py`
measures every skill's length in CI, and the total across core and extras skills against a stated
**11,500 characters** (a ratchet: lower it as descriptions shrink).

**A `SKILL.md` body stays at most 120 lines** (DG-516) — light, not long, so it is read rather than
skimmed; detail beyond that moves to a `references/` file the body names and that loads only when
read. The body costs nothing until the skill is used, which is why its limit is looser than the
description's. `scripts/check_skill_size.py` enforces this, with a checked-in ratchet
(`scripts/skill_size_baseline.json`) for the files that were already over the limit when the check
was added — grandfathered at the line count each was measured at, never allowed to grow past it.
A new or newly-grown file gets no such slack.

`paths:` frontmatter narrows auto-activation to files matching a glob, the same field this rule file
uses. Reach for it when a skill only makes sense in one part of a tree.

## Agent files

Every agent is `agents/<agent-name>.md` with frontmatter carrying `name`, `description`, `model` and
`tools`, then the same `<system_prompt>` block. **An agent file stays at most 100 lines** (DG-516) —
the same standard as a skill's body, tighter because an agent has no `references/` to defer detail
to. `scripts/check_skill_size.py` checks this file shape too, under the same ratchet.

## Rules that apply to both

- **English only.** Every description, trigger, instruction, constraint and output format.
- **Never silently delete or overwrite existing logic** when modifying a skill or agent. Preserve
  what is there unless told to remove it.
- **Read the index before loading a skill.** `skills/INDEX.md` and `agents/INDEX.md` list every name
  and path. Do not guess paths from memory. Both are **generated**:
  rebuild them with `scripts/install/build_indexes.py`, never hand-edit. Note what the index is
  *not*: nothing in the harness reads it when deciding what to load. It is for a human
  or an agent browsing this repository.
- **Never run an interpreter that reads its script from stdin** (`python -`, a heredoc piped into
  `python -`) — a tool timeout moving that call to the background leaves it waiting on stdin
  forever, with no parent once the session ends (DG-518). Pass a file or `-c` instead. A background
  command is tracked and stopped by whoever started it; any process left running at the end of a
  session goes in the final report.
- `skills/.external` lists skills this repo ships but did not author. **An empty file is a claim
  that there are none, made to everyone who installs a public MIT-licensed repository — not a
  default.** It has been wrong in both directions: it once declared four skills third-party whose
  source was the sibling repo, and the merge then "corrected" it by declaring four *genuinely*
  third-party skills first-party. Read the file; the open question is recorded in it (DG-263).

## Installing is the operator's job

The prohibition is in `AGENTS.md` because it has to hold whatever you are touching. What belongs
here is the detail:

```
drunken-install all                  → ~/.claude/skills/ and ~/.claude/agents/
scripts/install/install_mcp.sh       → prints or writes the MCP config (the same for every project)
```

`skills/INDEX.md`, `agents/INDEX.md` and `agents/<role>.md` are generated *and* committed, so they go
stale on any change to a skill's name or description. Rebuild them with
**`python3 scripts/install/build_indexes.py`** and commit the result: it writes only inside this
repository, so an agent may run it. `tests/test_build_indexes.py` fails while they are stale.

**An install removes nothing by itself** (DG-359). After a retirement the retired skill stays
installed beside the new one, still advertised in every session on that machine.
`drunken-install skills --prune` lists those. Say so when handing over the command.

**The rename blocks a reinstall until the old package is uninstalled.** `uv tool install .` fails
with *"Executables already exist"* while `drunken-team` still owns those names, and `--force` is
the wrong answer: it repoints the symlinks and leaves the old environment installed, still shipping
a server this package has since retired (`RETIRED.md`). `uv tool uninstall drunken-team` first.

`install_mcp.sh` prints a constant, and there is no generator behind it any more (DG-356). The
config carries no project — every tool takes it as an argument (DG-341) — so it is identical for
every project. Merging into a host application's own file is a different operation, and it belongs
to `scripts/onboard_project.py --merge-mcp-config`, which reads what is already there and prunes
only the servers this project owns.

## Four layers reach a project, from three places

A skill that does not say which layer it needs gets installed into a project that cannot run it.

1. **Skills** — authored here, installed to `~/.claude/skills/`.
2. **Agents** — authored here, installed to `~/.claude/agents/`.
3. **MCP servers** — also here, in `src/`, declared per project in that project's `.mcp.json`.
4. **Project instructions** — each project's own `AGENTS.md`, with `CLAUDE.md` as its one-line
   adapter (REQ-015), and the rules beside it.

**Layers 1 and 2 stand on their own.** Most skills need no MCP server at all. Only the coordination
skills do.

`src/core/templates/AGENTS.md` is a different document from this repository's own `AGENTS.md`: it
is the file `drunken-init` writes into **other projects**. This one adds the authoring rules, which
apply nowhere else. When a coordination rule changes, change it in both.

The root `templates/CLAUDE.md` this paragraph used to point at instead is retired (DG-427) <!-- drift-ok: recording the retirement, not pointing a reader at it -->
— a project's own rules live in its `AGENTS.md` now, never restated in a per-tool file.
