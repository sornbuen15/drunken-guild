# Drunken Jira MCP Server

This is a Model Context Protocol (MCP) server for integrating Jira into AI Agent workflows. It exposes tools and resources that allow AI agents to securely query, create, and transition Jira issues.

## Prerequisites

- Python 3.12+
- A Jira Cloud account with an API Token.

## Installation

If you are using this within the `drunken-guild` project, the dependencies are already managed via `pyproject.toml`.
To install the server and its command-line shortcut into your environment:

```bash
pip install -e .
```

This will make the `drunken-jira-mcp` command available in your terminal.

## Configuration

The server reads its Jira connection from the **project registry** under `$DRUNKEN_HOME`, selected
by the project id **each tool call names** — the server itself is started with no project at all
(DG-341). It reads no `.env` and no per-project JSON file. Register a project once with
`drunken-init`; the credential is a reference (`file://…#key`, `env://VAR`, …), never the token
itself:

```bash
drunken-init --project my-project --jira-url https://your-domain.atlassian.net \
  --jira-email you@example.com --jira-project-key XYZ \
  --jira-credential 'file://~/.drunken/secrets.json#jira.default'
uv run python scripts/set_secret.py jira.default     # the token, at a hidden prompt
drunken-doctor --project my-project                   # proves it authenticates
```

The full walk-through, including why a reference and not a token, is
[Drunken-Guild-Guide.md §2](../../Drunken-Guild-Guide.md#2-registry-credentials-and-the-mcp-server).

### API token and scopes

Create a token **with scopes** for the **Jira** app, not "Atlassian MCP": this server calls the
Jira REST API itself. One scoped token covers one app, and it expires after 1 to 365 days.

| scope | used for |
|---|---|
| `read:jira-work` | search, read issues, comments, projects, fields and transitions |
| `write:jira-work` | create and edit issues, labels, assignee, status and comments |
| `read:jira-user` | identify the token's account and find people to assign |
| `read:board-scope:jira-software` | read the board and its backlog |
| `read:project:jira` | find the project's board, together with the board scope |
| `read:issue-details:jira` | read the board's backlog, together with the board scope |
| `write:board-scope:jira-software` | move issues between board and backlog |
| `read:sprint:jira-software` | find the active sprint |
| `write:sprint:jira-software` | add an issue to the active sprint |

- **A scoped token needs a different URL.** Set the project's Jira `url` in the registry to
  `https://api.atlassian.com/ex/jira/<cloudId>`; the site URL works only for tokens without scopes.
  `https://your-domain.atlassian.net/_edge/tenant_info` shows the `cloudId`.
- **Leave out** every `manage:*`, `delete:*` and `*.admin:*` scope; no tool needs one.
- **`write:jira-work` also allows deleting issues.** No tool here deletes, but the token can. To
  prevent it, remove the account's Delete Issues permission in Jira.
- **Scopes never add permissions.** The account still needs Edit Issues and Assign Issues in the
  project, and an assignee needs Assignable User.
- **Where this comes from.** Atlassian's OpenAPI specs
  ([Jira](https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json),
  [Jira Software](https://developer.atlassian.com/cloud/jira/software/swagger.v3.json)) name the
  scopes of each endpoint this server calls, and of the delete endpoint it does not call. With a live
  scoped token, search and the board read worked; the write tools have not been tried with one yet.

When replacing a token, change the URL and the token together, then run `drunken-doctor`, a search,
a board read, a comment and a move on a test issue. Revoke the old token only after all of them work.

### Assigning work to an AI agent

The assignee must be a real Jira account, so it names the accountable person. A label names the agent:

1. `jira_assign` with `me`, which means the account that owns the token.
2. `jira_edit_labels` to add `agent:claude`, or `agent:<name>` for another agent.
3. Filter in Jira with `labels = "agent:claude"`.

Jira history shows the token owner for every change. If an agent needs its own history or tighter
permissions, give it its own Jira account and create the token from that account.

## How to Run & Test (Human Developer)

You can test the MCP server visually using the official MCP Inspector.

**If you have installed the package (`pip install -e .`):**
```bash
npx @modelcontextprotocol/inspector drunken-jira-mcp
```

**If you want to run it directly without installing:**
```bash
PYTHONPATH=src npx @modelcontextprotocol/inspector python -m jira_mcp.server
```

Once the inspector starts, open the provided localhost URL in your browser, click "Connect", and you will be able to test the Jira tools and resources interactively.

## Connecting to an AI Agent

To use this server with an AI assistant (Claude Code, Claude Desktop, Cursor, …), add it to that assistant's MCP configuration file (e.g., `.mcp.json` or `claude_desktop_config.json`).

Example configuration:
```json
{
  "mcpServers": {
    "drunken-jira-mcp": { "command": "drunken-jira-mcp" }
  }
}
```

**The same entry works for every project, and that is deliberate.** Each tool takes the registry
project id as its first argument, so nothing here decides which Jira is reached. It used to: a
config carrying `--project` registered at *user* scope reached every session on the machine and gave
them all one project's board while reporting success (DG-341). A missing or unknown id is refused
with the registered ids named, never guessed.

## One server for every session

An agent starts its own server for each session. With an `op://` credential, 1Password then asks for
your fingerprint in every new session. Add `--shared` and the machine keeps one server instead: it
asks once, holds the token in memory, and answers every session.

```bash
claude mcp remove --scope user drunken-jira-mcp
claude mcp add --scope user drunken-jira-mcp -- <path to drunken-jira-mcp> --shared
```

| You want to | Do this |
|---|---|
| Start it | nothing; the first session that needs it starts it |
| Use a new token, or an edited registry | `drunken-jira-mcp --stop-shared`; the next call starts a new one |
| Update the guild | the same command first, because Windows locks the files of a running program |
| Go back to one server per session | remove `--shared` from the configuration |

- **The token stays in the server's memory.** It is not written to a file, and neither the agent nor
  the process the agent starts receives it.
- **It listens on 127.0.0.1 only.** Each request needs an access key, kept in
  `~/.drunken/jira-shared.json`, a file only you can read.
- **Locking 1Password does not stop it.** Until you stop the server or restart the machine, a program
  that runs under your account and reads the key file can use Jira through it, but cannot read the token.
- **An `env://` credential comes from the session that started the server.** Use the default mode
  when sessions need different values.

## Available Features for Agents

Once connected, the AI Agent will automatically discover the following capabilities:

### Tools (Actions)
- `jira_search_issues`: Query issues dynamically using JQL.
- `jira_create_issue`: Create new tickets on the board.
- `jira_transition_issue`: Move a ticket's status (e.g., 'To Do' -> 'In Progress').
- `jira_add_comment`: Add a comment to an existing ticket.
- `jira_edit_labels`: Add and/or remove labels on one ticket, leaving the others. Sent as add/remove operations, never as a replacement set, so two agents cannot drop each other's label (DG-368).
- `jira_edit_issue`: Correct the summary and/or description of one ticket. Only the fields passed are sent; an empty argument is left unchanged, never cleared (DG-367).
- `jira_start_task`: Put an issue where the board shows active work, then 'In Progress', and return a `git worktree add` command on a descriptive branch. Placement follows the probed board profile (DG-576): no board or no backlog changes status only; a backlog moves it onto the board; sprints add it to the one active sprint. An unknown profile, no single active sprint or a failed move stops with nothing changed.
- `jira_submit_for_review`: The same placement, then 'In Review' and a comment with the PR link.
- `jira_assign`: Set or clear an issue's assignee. With the local board retired (DG-250), this is how an agent says "this one is mine".
- `jira_board_info`: What this project's board is and what it can do -- id, name, type, and whether it has a backlog. Capability is **probed, not inferred from type**: a `kanban` board may have no backlog while a team-managed `simple` board has one.
- `jira_move_to_backlog`: Move active issues off the board and into its backlog.
- `jira_move_to_board`: The way back out of the backlog.

The two move tools accept several keys at once (comma- or space-separated, at
most 50 per call, which is Jira's limit) and refuse a key from any other
project before sending anything -- the underlying `/rest/agile/1.0` endpoints
take any key from any project and would move it without complaint.

**Neither move changes status.** An issue parked in the backlog keeps the
status it had; only where it appears changes. Use `jira_transition_issue` for
status.

### Resources (Context Reading)
- `jira://board`: Instantly fetches the active board (To Do, In Progress, In Review) for the configured default project.
- `jira://issue/{issue_key}`: Fetches deep JSON details of a specific ticket.
- `jira://project/{project_key}/board`: Same as `jira://board`, but for a specific project key instead of the configured default.

### Prompts

Each prompt names the skill that owns its process and says to stop if that skill is not
installed. None of them describes the process itself — that was five more places for a rule to be
written differently, and they were (DG-339). `tests/test_jira_mcp_prompts.py` holds every prompt to
it, including any added later.

| prompt | owned by |
|---|---|
| `jira_daily_standup` | `audit` (`/audit`) |
| `init_project` | `prd` (`/prd`), the first step of the flow |
| `refinement` | `jira-tickets` — which tickets move onto the board is the Boss's decision, not a skill's |
| `sprint_planning` | `breakdown` (`/breakdown`) |
| `review_retro` | `audit` (`/audit`) |
