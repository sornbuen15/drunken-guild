# Project gates workflow

**What this is:** `project-gates.yml`, in this directory, is a GitHub Actions workflow a project
copies to enforce the workflow's gates on every pull request (DG-569):

| Job (check name) | What fails it |
|---|---|
| `lint` | `ruff check` or `ruff format --check` |
| `types` | `mypy src` |
| `test` | a failing test; domain code below 100% line-and-branch coverage; the project below its floor; a coverage pragma with no reason; an exclusion pattern in the coverage configuration |
| `secrets` | gitleaks finds a secret in the history |
| `audit` | `pip-audit --strict` finds a known vulnerability in the locked dependencies |
| `sast` | bandit finds a medium-or-higher issue |
| `gate` | any of the six above failed or was cancelled (DG-606) |

It is written for a Python project managed with uv. Another stack keeps the six job names and swaps
the commands (for PHP, for example: `phpcs`, `phpstan`, `phpunit --coverage-clover`, `composer
audit`); the job names are what the ruleset requires.

## Copying it into a project

Copying is a pull request the project's owner reviews and merges; the template installs nothing.

1. Copy `project-gates.yml` to `.github/workflows/gates.yml`.
2. Copy `scripts/check_coverage_gate.py` from drunken-guild to the project's `scripts/`. It uses
   the standard library only.
3. Set `DOMAIN_PATH` and `COVERAGE_FLOOR` at the top of the workflow. Domain code is the code that
   holds the business rules; it needs 100% line-and-branch coverage. The floor applies to the
   project total.
4. Give every `# pragma: no cover` and `# pragma: no branch` a reason after it:
   `# pragma: no cover - only reached on Windows`. The gate fails on one without, and on any
   `exclude_lines`, `exclude_also` or `partial_branches` in the coverage configuration, because
   those exclude code with no reason where the code is.

## Settings only the owner can make

These are repository settings, not files, so no pull request can make them. **Agents never change
repository settings** — rulesets, branch protection and `CODEOWNERS` enforcement are the owner's
to run, by hand or by pasting the `gh api` calls below into their own shell.

- **Required checks: require `gate`, never the six job names.** A ruleset cannot require `lint`,
  `types`, `test`, `secrets`, `audit` or `sast` directly and also tolerate a matrix job appearing
  later: a matrix job's *skipped* check reports under the literal, unresolved name
  `<job> (${{ matrix.<key> }})`, a string no ruleset can ever match, so a required check spelled
  that way would wait forever with no bypass actor able to clear it. `gate` (see
  `project-gates.yml`) always runs and fails exactly when something it needs failed or was
  cancelled; require only `gate`.
- **Owner review of workflow changes:** a `CODEOWNERS` line `/.github/workflows/ @<owner>` with
  "Require review from Code Owners" on in the same ruleset, so a change that weakens a gate needs
  the owner's approval.

### Setting up the ruleset — the owner runs this, once per branch

The flow below is `gh api -X PUT` against an existing ruleset's id. Finding that id, and the first
creation of a ruleset if the branch has none yet, both go through `gh api repos/<owner>/<repo>/rulesets`
(`GET` to list, `POST` to create) — see GitHub's REST documentation for `rules` for the full shape;
what follows is the part specific to this template.

1. List the repository's rulesets and find the id for the branch being edited:

   ```bash
   gh api repos/<owner>/<repo>/rulesets --jq '.[] | {id, name, target}'
   ```

2. Write the body to a file — never pipe a literal into `gh api`, so the JSON can be reviewed
   before it is sent. `main` allows a merge commit only; `develop` allows a merge commit or a
   squash; both require a pull request and require `gate`:

   `main-ruleset.json`:
   ```json
   {
     "name": "main",
     "target": "branch",
     "enforcement": "active",
     "conditions": { "ref_name": { "include": ["refs/heads/main"], "exclude": [] } },
     "rules": [
       {
         "type": "pull_request",
         "parameters": {
           "allowed_merge_methods": ["merge"],
           "required_approving_review_count": 1
         }
       },
       {
         "type": "required_status_checks",
         "parameters": {
           "required_status_checks": [{ "context": "gate" }],
           "strict_required_status_checks_policy": true
         }
       }
     ]
   }
   ```

   `develop-ruleset.json`: identical, with `"ref_name"` pointing at `refs/heads/develop` and
   `"allowed_merge_methods": ["merge", "squash"]`.

3. Apply it to the ruleset id found in step 1:

   ```bash
   gh api -X PUT repos/<owner>/<repo>/rulesets/<id> --input main-ruleset.json
   gh api -X PUT repos/<owner>/<repo>/rulesets/<id> --input develop-ruleset.json
   ```

   Placeholders: `<owner>` and `<repo>` are the GitHub owner and repository name; `<id>` is the
   numeric ruleset id from step 1, one per branch. Add the Code Owners review requirement from the
   previous section only once a `CODEOWNERS` file exists in the repository — turning it on with no
   `CODEOWNERS` file blocks every merge.

## Cost

Every job runs on GitHub-hosted Linux, the cheapest runner, and the jobs run in parallel. A
small project stays inside the free monthly Actions minutes; check **Settings → Billing → Usage**
after the first month. Move a job to a self-hosted runner only when the quota is actually
exceeded.
