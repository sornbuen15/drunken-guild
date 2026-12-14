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

These are repository settings, not files, so no pull request can make them:

- **Required checks:** a ruleset on the integration branch (and `main`) requiring `lint`, `types`,
  `test`, `secrets`, `audit` and `sast`, so a pull request that fails one cannot be merged.
- **Owner review of workflow changes:** a `CODEOWNERS` line `/.github/workflows/ @<owner>` with
  "Require review from Code Owners" on in the same ruleset, so a change that weakens a gate needs
  the owner's approval.

## Cost

Every job runs on GitHub-hosted Linux, the cheapest runner, and the jobs run in parallel. A
small project stays inside the free monthly Actions minutes; check **Settings → Billing → Usage**
after the first month. Move a job to a self-hosted runner only when the quota is actually
exceeded.
