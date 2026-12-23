# Pre-Check-Gated Scheduled Task Templates

Draft-only templates for optional recurring scheduled tasks (use the active host scheduler, local-time timezone handling, and draft-retention settings in `execute-plan/references/host-runtimes/index.md`). None are enabled automatically; activate only the ones you want, and delete any routine whose output you did not act on over the last month.

Every scheduled routine must follow three rules:
1. **Deterministic pre-check first:** compare a cheap signal (git HEAD, `mix hex.audit`, outdated deps count, CI status) against stored state; if unchanged or clean, log `no_change` and stop immediately without exploring. When wiring a pre-check into a host-native pre-check flag (such as Orca's `--precheck`, which launches the agent on exit `0` and skips on non-zero), make sure the command exits `0` only on confirmed actionable findings—do not use blanket shell negation (`! (...)`), which turns missing executables or transient network/registry failures into exit `0`; check command availability and distinguish confirmed advisories/changes from execution errors.
2. **Draft-only stop:** unattended runs cannot answer interactive approvals; stop at a saved `.local/` report or issue draft—never push, deploy, migrate, or send external messages.
3. **Silent when nothing changed:** report only actionable changes.

## 1. Weekly Dependency & Security Audit (Hourbun / Inspiria)
- **Suggested cadence:** Weekly (e.g. `0 9 * * 1`, Monday 09:00 local).
- **Pre-check:** Run `mise exec -- mix hex.audit && npm audit --prefix assets --audit-level=moderate` (Hourbun) or `direnv exec . mix hex.audit && npm audit --prefix assets --audit-level=moderate` (Inspiria).
- **Stop rule:** If both commands exit 0 with no advisories, log `no_change` and stop immediately. Do not open source files or take a quick look around.
- **Draft output:** When advisories appear, save a short summary to `.local/YYMMDD-dep-audit-report.md` listing package, severity, and recommended action.

## 2. Weekly Hygiene & Drift Check (Hourbun / Inspiria)
- **Suggested cadence:** Weekly (e.g. `0 8 * * 5`, Friday 08:00 local).
- **Pre-check:** Check two signals independently: (a) whether any `.local/*-plan*.md` file is older than 30 days, and (b) whether `git rev-parse HEAD` differs from `.local/.last-hygiene-sha`. If no plan file exceeds 30 days AND HEAD is unchanged, log `no_change` and stop immediately. Do not explore.
- **Draft output:** When HEAD changed, record the new SHA and run `scripts/verify full` (read-only); whenever `scripts/verify full` fails or any `.local/*-plan*.md` file exceeds 30 days, write a ≤15-line summary of findings without editing code or deleting files.

## 3. Monthly AI Discoverability Prompt Check (Hourbun)
- **Suggested cadence:** Monthly (e.g. `0 9 1 * *`, 1st of the month).
- **Pre-check:** Check both `docs/operations/discoverability.md` (last recorded run date) and the persistent checkout's `.local/` state (whether `.local/YYMM*-discoverability-check.md` for the current calendar month or `.local/.last-discoverability-month` matching `YYYY-MM` already exists); if either covers the current calendar month, log `no_change` and stop immediately.
- **Draft output:** Save the draft findings to `.local/YYMMDD-discoverability-check.md` and record the current `YYYY-MM` in `.local/.last-discoverability-month` (in the same persistent checkout the pre-check reads) for owner review; never publish or submit external directory forms automatically.
