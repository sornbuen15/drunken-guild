# Review evidence

The one statement of how a change's checks are evidenced. The worker's hand-off and the
reviewer's verdict both follow it; neither skill restates it.

## The rule

1. **Re-run, do not read.** The reviewer re-runs every check the worker stated, on a checkout at
   the PR head: `gh pr view <n> --json headRefOid -q .headRefOid`. Evidence copied from the
   worker's hand-off is not evidence.
2. **One shape per check:** the command, its exit code, the last output lines, and
   `git rev-parse HEAD` in the checkout where it ran.
3. **A finding is kept only when re-running it reproduces the failure.** State the command that
   reproduces it. A finding that does not reproduce is dropped or marked unconfirmed.
4. **A check that could not run** is not left out: give the command, a non-zero exit code or the
   reason it could not start, and say `not_run` in the tail.

## The block

End the review with exactly one fenced block, JSON inside, where a reader sees it (a block inside an
HTML comment does not count):

```review-evidence
{
  "pr_head": "<40-character SHA of the PR head>",
  "checks": [
    {
      "command": "uv run pytest -q",
      "exit_code": 0,
      "tail": "4686 passed, 13 skipped",
      "head": "<git rev-parse HEAD where it ran>"
    }
  ]
}
```

Before giving the verdict, validate it against the live head:

```
drunken-doctor --review review.md --head "$(gh pr view <n> --json headRefOid -q .headRefOid)"
```

It exits 1 and names the problem when `pr_head` or any check's `head` is not the PR head, or when
a check has no command, no integer exit code, no tail or no full SHA. A review that fails this is
not a verdict: re-run at the new head and write it again. When the head moves after the review,
the review no longer covers it.
