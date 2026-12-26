---
name: ship-it
description: Commit remaining changes, push, monitor CI (fixing failures at the root cause), and deploy (explicit requests only).
metadata:
  origin: custom
---

# Ship It

Commit any remaining task changes, push the branch, monitor CI until green (fixing failures at the root cause), and deploy. Explicit invocation authorizes these steps in order; never run this skill implicitly. Proactively use repository env/config files (`.env`, `.envrc`), installed CLIs, 1Password (`op`), and the active host's built-in browser (per `AGENTS.md` and [Host runtime adapters](../execute-plan/references/host-runtimes/index.md)) to complete required deploy, post-deploy verification, and reversible non-production or explicitly targeted web-UI/local-deliverable steps rather than handing back avoidable manual checklists; before pushing, inspect documented CI workflows, automatic deployment triggers, and requested post-deploy steps and ask once up front (if not already authorized) before destructive or high-blast-radius production/DB changes, spending money, IAM/security/auth changes, or external communications/public uploads.

## 1. Commit (if needed)

Inspect `git status`, `git diff`, and the current branch. If uncommitted changes belong to the current task, stage and commit them following the repository's commit conventions while leaving unrelated dirty or untracked work untouched. If all task changes are already committed, skip straight to push. Do not amend or rewrite already-pushed commits unless explicitly asked.

## 2. Pre-flight & Push

Before pushing, inspect the repository's documented CI workflows, deployment configuration, automatic push/CI deploy triggers, and any additional requested post-deploy steps: if pushing or deploying will foreseeably trigger unauthorized high-risk side effects under `AGENTS.md` (such as destructive migrations or production/DB changes, high-blast-radius live config changes beyond the requested deploy, billed API calls, IAM/security/auth changes, or external communications/public uploads), or if multiple deployment targets exist and the intended target is ambiguous, ask once up front in a single pre-flight batch before pushing.

Push the current branch to its tracking remote (setting upstream if none is configured). Never force-push unless explicitly instructed; if the remote has diverged unexpectedly, stop and report instead of overwriting history.

## 3. Monitor CI and fix failures

Locate all CI runs and checks for the pushed commit SHA (confirming whether CI is configured in the repository—for example `.github/workflows/` or configured external checks—before treating empty results from any route as "no CI"):

- **When a PR is active for the pushed commit:** Prefer the active host's PR/CI tools first (loading deferred host tools when applicable—see [Host runtime adapters](../execute-plan/references/host-runtimes/index.md), such as T3 Code's `pull_request_*`/`ci_logs`/`ci_rerun`/`watch_pull_request` or Paseo's `subscribe_change_request`), verifying that the PR's fresh `headSha` matches the pushed commit before accepting green checks.
- **When no PR is active (including direct default-branch pushes), or when host PR/CI tools are unavailable:** Use the project's configured CI CLI or `gh` with SHA-scoped queries as authoritative (`gh run list --commit <sha>` and commit check-runs/statuses, or an atomic PR query such as `gh pr view --json headRefOid,statusCheckRollup` verifying `headRefOid` equals the pushed commit SHA from the same response so a concurrent push cannot substitute another commit's checks), allowing a brief bounded wait for newly pushed runs to register. If the repository genuinely has no CI configured, note that and proceed to deploy.

Wait for all required CI runs and checks for the pushed commit to complete without unbounded foreground waits or aggressive polling:

- Prefer reactive host PR/CI watch tools when active for a PR matching the pushed commit (following the host runtime's wait controls; unwatch before handback where required).
- Otherwise bound CLI watch calls with `timeout -k <grace> <duration>` and close stdin (for example `timeout -k 10 300 gh run watch <run-id> --exit-status --compact -i 15 </dev/null`), watching every required run/check for the pushed commit rather than only one workflow ID. If `gh run watch` is unsupported (such as fine-grained PAT auth) or a bounded watch expires, inspect status with `gh run view`, commit check-runs/statuses, or an atomic `gh pr view --json headRefOid,statusCheckRollup` check matching the pushed commit SHA for queued, stuck, or approval-gated jobs before continuing; stop and report with evidence if a run is waiting on manual approval or remains stalled.

When a check fails:

- Read the failure logs and diagnose the root cause. Do not mask symptoms, weaken checks, or blindly retry—only rerun without code changes when logs confirm a transient infrastructure flake.
- Fix the root cause locally, add a focused regression test when practical, verify the affected checks locally, commit the fix, and push again.
- Continue monitoring until all required CI checks pass. Stop and report with evidence if blocked by permissions, missing credentials, or repeated failures after reassessing the root cause.

## 4. Deploy

Once CI passes (or is confirmed absent), find and run the project's documented deployment process (from repository instructions such as `AGENTS.md`, `README.md`, project scripts, CI/CD workflows, or platform configuration).

- If deployment triggers automatically from the push or green CI, monitor that deployment to completion instead of running a duplicate deploy.
- Verify the deployment succeeds and passes any defined post-deploy health check.
- Complete any remaining authorized reversible post-deploy configuration, web-UI steps, or local deliverables requested alongside shipping under `AGENTS.md` (checking env files, CLIs, 1Password, and the active host's built-in browser before treating any step as manual).
- If no deployment target is configured, or multiple targets/environments exist and the intended target is ambiguous, ask the user before deploying rather than guessing.

## Report

Report concisely in plain prose: commits pushed, CI result (including any root-cause fixes), deployment outcome, and any blockers or unverified steps.
