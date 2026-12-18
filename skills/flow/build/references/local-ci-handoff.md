# Local CI before a pull request

Local CI is optional: an early check on your own machine. It is not a condition for opening a pull request; the project's required checks on the pull request decide. A project that requires it says so in its own `AGENTS.md`, and that rule wins.

When you run it:

1. Merge the latest PR base branch (e.g. `develop`) into the feature branch.
2. Commit and push the branch. Local CI fetches from GitHub, so unpushed commits cannot be checked.
3. Run `ci check --profile full` on the pushed head SHA and inspect `report.json`.
4. If `overall` is not `pass`, fix the cause and run it again, or name the failing check in the pull request.
5. Once `overall=pass`, run `ci verify <report.json> --json` and confirm the report SHA equals the current branch head. A report for another SHA is stale: run it again or report it as stale.
6. Record the result in the pull request, with every `skipped` or `not_run` check, using `skills/documents/concise-docs/references/pull-request.md`.

When you do not run it, or it is unavailable, write `not_run` with the reason and open the pull request as usual. Local tests are not a CI pass; report them as local tests.
