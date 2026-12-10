---
name: ship-it
description: Commit remaining changes, push, monitor CI (fixing failures at the root cause), and deploy (explicit requests only).
metadata:
  origin: custom
---

# Ship It

Commit any remaining task changes, push the branch, monitor CI until green (fixing failures at the root cause), and deploy. Explicit invocation authorizes these steps in order; never run this skill implicitly.

## 1. Commit (if needed)

Inspect `git status`, `git diff`, and the current branch. If uncommitted changes belong to the current task, stage and commit them following the repository's commit conventions while leaving unrelated dirty or untracked work untouched. If all task changes are already committed, skip straight to push. Do not amend or rewrite already-pushed commits unless explicitly asked.

## 2. Push

Push the current branch to its tracking remote (setting upstream if none is configured). Never force-push unless explicitly instructed; if the remote has diverged unexpectedly, stop and report instead of overwriting history.

## 3. Monitor CI and fix failures

Locate the CI runs or checks for the pushed commit (using host PR/CI tools when a PR is active, `gh run list`, or the project's configured CI CLI). If the repository has no CI configured, note that and proceed to deploy.

Wait for CI to complete without unbounded foreground waits or aggressive polling:

- Prefer reactive host PR/CI watch tools when active (following the host runtime's wait controls).
- Otherwise bound CLI watch calls with `timeout -k <grace> <duration>` (for example `timeout -k 10 300 gh run watch <run-id> --exit-status`). When a bounded watch expires, inspect run status (such as `gh run view <run-id>`) for queued, stuck, or approval-gated jobs before starting another bounded wait; stop and report with evidence if a run is waiting on manual approval or remains stalled.

When a check fails:

- Read the failure logs and diagnose the root cause. Do not mask symptoms, weaken checks, or blindly retry—only rerun without code changes when logs confirm a transient infrastructure flake.
- Fix the root cause locally, add a focused regression test when practical, verify the affected checks locally, commit the fix, and push again.
- Continue monitoring until all required CI checks pass. Stop and report with evidence if blocked by permissions, missing credentials, or repeated failures after reassessing the root cause.

## 4. Deploy

Once CI passes (or is confirmed absent), find and run the project's documented deployment process (from repository instructions such as `AGENTS.md`, `README.md`, project scripts, CI/CD workflows, or platform configuration).

- If deployment triggers automatically from the push or green CI, monitor that deployment to completion instead of running a duplicate deploy.
- Verify the deployment succeeds and passes any defined post-deploy health check.
- If no deployment target is configured, or multiple targets/environments exist and the intended target is ambiguous, ask the user before deploying rather than guessing.

## Report

Report concisely in plain prose: commits pushed, CI result (including any root-cause fixes), deployment outcome, and any blockers or unverified steps.
