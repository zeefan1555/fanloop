---
status: accepted
date: 2026-11-30
---

# Exact-head CI-controlled maintenance merge

Fanloop maintenance delivery needs an Actions-owned squash merge after independent
acceptance. Adding approval must reuse candidate CI, not restart the full test suite.

## Decision

`maintenance-merge.yml` is a separate `pull_request` workflow. Only a newly added
`maintenance-auto-merge` label starts its merge job. The event approves its exact
head and base; it is not permission to merge a future revision. The PR must be open,
non-draft, same-repository, and target `main`. The label actor must currently have
repository write, maintain or admin permission; triage does not qualify.

The approved head is the sole code source: checkout its SHA, not a mutable branch.
Complete CI and non-author acceptance precede labeling. The gate's first PR follows
this same reviewed-candidate process; there is no special bootstrap bypass or
fallback to another script. The current base must be an ancestor of that head.

PR-scoped workflow concurrency cancels the previous execution on watched PR events,
including label changes, synchronization, edits, closure, reopening and draft changes.
Only the latest merge-workflow run for this PR may act, and only its first attempt.
Rerunning an old approval or leaving the label on a changed head does not approve it.

The gate snapshots the latest native label-addition event's ID, timestamp and actor.
That addition must predate or coincide with this run's creation; same-second related
transitions fail closed. Known lifecycle invalidations after addition also reject.
Before merge, it rereads PR, main, labels, actor permissions, current execution and
event epoch. A removal/re-addition after run creation or a changed epoch rejects the
old execution. A fresh approval requires removing and re-adding the label, not rerun.
There is no new approval ledger or dependency on PR `updated_at` semantics.

## Existing CI evidence

The gate runs the existing complete-Git-diff classifier from the approved checkout.
It selects the latest `ci.yml` pull-request run for this PR and head before inspecting
status; another PR, old base, newer failing run or incomplete run cannot supply a pass.
Run-associated PR number, identity, base/head repository, refs and SHAs must match.

For code changes, `changes`, `test (ubuntu-latest)`, `test (macos-latest)`,
`requirement-e2e`, `install-doctor` and `governance` must all complete successfully.
Configuration-only diffs may instead skip all code jobs, with either the matrix jobs
or GitHub's single skipped `test` placeholder. Missing jobs, partial skips and unknown
job shapes reject. Skips alone never establish that a diff is configuration-only.

Runs, issue events, labels and jobs are fully paginated. Jobs come from the exact
latest run attempt, which is reread after inspection. A partial rerun that omits
required jobs is insufficient: rerun all CI jobs before fresh approval. Waiting for
an already pending CI run is bounded; approval does not trigger another CI run.

## Merge and limits

Only Actions invokes `gh pr merge --squash --match-head-commit <approved SHA>`.
It does not use `--admin`, local manual merge, direct push or deferred `--auto`.
Source commit trailers are preserved, with exactly one final
`Co-Authored-By: Aiden` trailer. The gate rereads the merged PR before reporting success.

GitHub atomically guards the head SHA, not a combined label/base/CI transaction.
Final rereads and cancellation narrow, but cannot eliminate, withdrawal or external
state changes between the last read and GitHub's merge. The webhook does not expose
a unique label-addition event ID: a delayed older delivery created after a genuine
new approval of the same SHA by the same actor cannot always be distinguished.
This gate does not claim to remove that narrow delivery-order race. It is a reviewed
same-repository maintenance mechanism, not a sandbox for hostile workflow authors.

## Verification

The offline unittest is part of `tests/run-unit` through its existing `run_check`.
Positive and negative tests cover code/config jobs, exact attempts and pagination,
actor authority, changed head/base, revoked label epochs, old executions, lifecycle
events, final readbacks, wait timeout and trailer preservation. Actions/YAML validation,
candidate-bound full unit verification and isolated public Release smoke precede PR
handoff. Live Actions execution and merge readback remain delivery evidence, not an
offline-test claim.

## References

- [GitHub workflow concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
- [Issue event identities and timestamps](https://docs.github.com/en/rest/using-the-rest-api/issue-event-types)
- [Workflow runs](https://docs.github.com/en/rest/actions/workflow-runs)
- [Exact-attempt workflow jobs](https://docs.github.com/en/rest/actions/workflow-jobs)
- [Repository collaborator permissions](https://docs.github.com/en/rest/collaborators/collaborators)
- [Head-matched CLI merge](https://cli.github.com/manual/gh_pr_merge)
