# Pull request description

Use this shape for one focused task. Keep each section short and make the task identifiable at a glance.

## What

Task: DG-XXX — <short task title>

<What changed, in one paragraph.>

## Why

<The user or project problem this change addresses, in one paragraph.>

## Checklist

- [ ] <Check run> — <actual result>
- [ ] <Relevant check not run> — <reason>
- [ ] No unrelated changes; no install, deploy or merge performed unless explicitly authorized.

## Evidence

For a local CI report, record:

- Profile and run ID.
- Report SHA and `overall` result.
- The actual verify outcome.

When a report counts as current, and what to write when Local CI is unavailable, is stated once in the build skill's `references/local-ci-handoff.md`.

| Check | Status | Summary |
|---|---|---|
| <check id> | <pass/fail/timeout/skipped/not_run> | <actual report summary or reason> |

List every `skipped` and `not_run` check and any failed optional check. If verification was not run or did not confirm the current SHA, say so plainly; do not present the report as a passing PR gate.
