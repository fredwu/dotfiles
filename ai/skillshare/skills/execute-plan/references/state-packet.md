# State packet

Single canonical schema for session handoffs (`handoff`), stage transitions (`ship-plan`), and compaction continuity (`execute-plan`). Keep every field concise; reference file paths rather than pasting plans, diffs, source dumps, or transcripts.

## Canonical fields

1. **`Goal / Plan path or scope`:** Objective plus saved plan path (or concise session scope).
2. **`Progress`:** Current `N/T` phase, `~P% overall` estimate, and (for same-thread compaction only, when the active host syncs thread titles) `lastSyncedP` plus cached `<base title>` (when executing a plan or `ship-plan`).
3. **`Selected review sequence & pending stages`:** Exact resolved reviewers, explicit model IDs and effort/options (when user-specified or already resolved), model families (including two-pass pairs), and exact completed vs. pending stages (for example `claude (Opus) + codex (Astra + Sol) panel (pending)` or `internal done, codex (Astra + Sol) panel (pending)`; in `ship-plan`, track Stage 2 plan-review stages and Stage 4 execution-review stages separately so plan completion never marks execution reviews done).
4. **`Active file paths`:** Exact paths actively edited, under investigation, or needed immediately on resume.
5. **`Decisions & invariants`:** Accepted user decisions, architectural boundaries, authority limits, and scope exclusions.
6. **`Verified checks`:** Each passing/failed/reused gate bound to its exact checked state: command, result, commit (`HEAD`), and **content identities** (such as file hashes or diff digests) for relevant dirty and untracked inputs under [Check evidence and reuse](../../final-pass/references/check-evidence.md).
7. **`Review-stage & finding-ledger status`:** Rounds used, per-reviewer coverage/terminal status, and any open findings or objections (when applicable).
8. **`Open blockers`:** Missing authority, external dependencies, or unresolved questions (`None` if clear).
9. **`Pending task-owned resources`:** Any active task-owned worktrees (path, branch/`HEAD` SHA, and host workspace/task ID when host-managed), temporary branches (name and tip SHA), temporary files, unasked/verification background processes or servers (identity/command), agent-opened browser tabs/Playwright sessions (excluding tabs/browsers the user requested, is actively using, or signed in to; an agent-opened tab that only inherits an existing profile session remains task-owned), or unasked device panels still pending integration or cleanup, with their cleanup owner (`None` if clear).
10. **`Next checkpoint`:** Immediate next action or resume entry point (and resume pointer `execute-plan/references/state-packet.md#resume-validation`).

## Resume validation

When resuming work from a state packet or `.local/YYMMDD-handoff-*.md` file in a fresh session (or after compaction):

- **Preserve review selection and pending stages:** Restore `Selected review sequence & pending stages` (including explicit models, options, and two-pass families) verbatim, and dispatch **only pending stages** from the saved checkpoint. Never revert to the internal review default when external reviewers are pending, and never replay completed stages.
- **Reset thread-title sync on fresh threads:** Carry `T` and `P` from `Progress`, but when resuming in a new thread, discard any prior `lastSyncedP` and cached `<base title>` and re-bootstrap from the new thread's live title per the active host adapter in [Host runtime adapters](host-runtimes/index.md).
- **Re-validate check evidence by content identity:** Compare each recorded check's `HEAD` and content identities (hashes or diff digests of relevant dirty/untracked inputs) against the current worktree under `check-evidence.md`. A matching `HEAD` and dirty path list alone does not prove unchanged content; rerun whenever content identity is missing, differs, or cannot be verified.
- **Re-open active files directly:** Read listed `Active file paths` and the plan path rather than reconstructing details from memory.
- **Adopt and re-verify pending task-owned resources:** Take cleanup ownership of any entries listed under `Pending task-owned resources` only after re-verifying that each still exists and matches its full recorded ownership identity (for worktrees: path plus branch/`HEAD` SHA and host workspace/task ID when applicable; for branches: name and tip SHA; for processes/sessions/tabs/panels: live handle/identity) before integrating or cleaning it up under `final-pass` (`Clean up` and `Temporary files`); if an entry's ownership or identity cannot be confirmed, leave it intact and report it instead.
