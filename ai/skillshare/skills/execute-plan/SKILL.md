---
name: execute-plan
description: Execute a plan or session scope autonomously with per-phase final-pass, selected internal/external review sequence (including combined panels and parallel two-pass families), and closing final-pass.
metadata:
  origin: custom
---

# Execute Plan

Complete the full plan or resolved scope in one autonomous session, unless the agreed scope or the user sets a session boundary. Check the plan against the originating request. You can adapt stale implementation suggestions with evidence, but keep the agreed architecture, contracts, technical constraints, scope, and acceptance criteria. If evidence conflicts with one of these commitments, resolve it with the governing requirements and user direction before the affected edits, and continue independent work meanwhile.

## Resolve scope

- Use the supplied plan text, path, attachment, or handoff file (`.local/YYMMDD-handoff-*.md`). When resuming from a handoff file, apply [State packet](references/state-packet.md#resume-validation) to preserve pending review stages and re-validate check-evidence state against the current worktree. Otherwise use the current task from session context: the latest applicable plan shown to the user, plus later updates. If no complete plan exists, derive an actionable scope and coherent phases from the user's requirements and accepted decisions, and state that scope briefly before implementation. Do not ask for a saved plan only because none exists.
- Read the full plan, repository instructions, and worktree state before implementation. Apply Resolve plan requirements (`write-plan/references/requirements.md`) to separate requirements from chat noise. Later user instructions win conflicts. Ask only when missing information or competing sources materially change scope, acceptance, or authority and context cannot resolve them.
- In this skill, "plan" and "phase" also mean a resolved session scope and its phases; the same rules apply.
- Track requirements, deviations, acceptance evidence, and remaining work in context. If you revise a saved plan, keep its requirements, provenance, and TL;DR accurate. A missing heading alone does not block execution.

## Select the review sequence

When resuming from a handoff file or [State packet](references/state-packet.md#resume-validation), restore its recorded `Selected review sequence & pending stages` (including explicit models, options, and two-pass families) verbatim and dispatch **only pending stages** from the saved checkpoint rather than re-parsing or replaying completed stages (unless the user explicitly changes the review sequence on resume). Otherwise resolve the execution review sequence under Reviewer selection (`code-review/references/reviewer-selection.md`, loop mode) and Two-pass review (`code-review/references/two-pass-review.md`). State the selected sequence briefly before implementation, and verify skill availability using the harness's available-skills list first (checking disk only if unlisted). Load a review loop's instructions only when its checkpoint starts. An external loop reads `code-review-loop` for shared mechanics; that does not add an internal loop.

Examples: `/execute-plan` (internal), `/execute-plan codex` (Codex), `/execute-plan claude, codex, and grok` (one combined panel), `/execute-plan internal and claude` (internal, then Claude), `/execute-plan claude and codex x 2` (Opus + Astra + Sol combined panel), `/execute-plan gemini x 2` (Neon + Helium combined panel).

## Report progress

Progress reporting is required output for the whole execution, not optional narration. Concise or terse output styles shorten messages but keep the progress marker.

- Before implementation, establish the number of implementation phases `T`. When the plan numbers its phases and gives effort shares, use them as the baseline and correct them against current evidence. Review loops and the closing final-pass are checkpoints, not phases.
- Put a progress marker in **every** user-facing message from the start of execution to the final report: the first message, checkpoint transitions, status updates, replies to user questions, messages after a wake-up or resumed run, and any message that ends a turn while work continues in the background or in a delegated agent. Place the marker as plain text on its own standalone first (or final) line—without headings, bullets, backticks, or prose wrapping—using one of these forms:
  - `Phase N/T: <phase name> · ~P% overall`
  - `Review: <loop or panel name> · ~P% overall` (include the model families for two-pass reviewers, for example `Review: codex (Astra + Sol) review panel · ~P% overall`, `Review: claude + codex + grok review panel · ~P% overall`, or `Review: claude (Opus) + codex (Astra + Sol) review panel · ~P% overall`)
  - `Final-pass · ~P% overall` for the closing final-pass; a phase final-pass keeps its phase marker.
- Write `N/T` exactly, not `N of T`. Combine a completion and the next start on one standalone line, for example `Phase 1/3 complete; starting Phase 2/3: Import validation · ~25% overall`. Emit a concise 1–2 line update at each checkpoint transition (stage, phase, or review round); do not send extra messages solely for minor mid-phase tweaks.
- Estimate `P` across the full execution: implementation, each phase final-pass, every selected review loop, likely repairs, and the closing final-pass. Weight phases by expected effort and reserve a realistic share for review and completion work; finishing the last phase does not mean execution is nearly done. When entered from `ship-plan`, continue its single overall `~P%` estimate without resetting to 0%. Advance `P` at meaningful milestones (stage/phase transitions, major sub-deliverables, entering/leaving verification or review rounds) and keep `P` steady across iterative test-fix retries within the same milestone instead of churning 1–2% per retry.
- Use a single rounded integer percentage `P` (never a range) and keep the calculation internal. If scope, phase count, process, or remaining effort changes materially, update `T` and `P` with a short reason; do not keep a misleading value only so that it increases. Keep `T` and `P` through handoffs, resumed runs, and compaction; keep cached title-sync state (`lastSyncedP` and `<base title>`) across same-thread compaction only, and reset `lastSyncedP` to re-bootstrap from the live thread title when resuming in a fresh thread (see [State packet](references/state-packet.md#resume-validation)).
- **Title/message lockstep (when the active host supports thread-title updates; see [Host runtime adapters](references/host-runtimes/index.md)):** Track `lastSyncedP` (the exact integer currently in the thread title's leading `[P%] ` prefix) and keep the title and accompanying message strictly equal:
  1. **To advance `P`:** Rename the title to `[P%] <base title>` **before** emitting the user-facing message, then write that exact `P` in the message. This explicitly includes text-only yielding turns while waiting on background commands or delegated tasks, blocker replies, and the final `100%` report.
  2. **Fail-safe on routine wait/retry messages:** If you do not update the title before emitting a message, write `lastSyncedP` in the message—never bump `P` in prose without updating the title first.
  3. **No silent renames:** Never rename the title without an accompanying user-facing progress message showing that exact `P` (never pair a title rename only with internal progress/status tools, commits, or file reads).
  Replace any existing leading `[N%] ` prefix in place without duplicating it or altering `<base title>`. Bounded exceptions: (1) a harness that requires commentary before the first tool call—freeze `P` in that opening message and sync `[P%] ` on the first permitted tool call; (2) the active host adapter's one-message new-thread auto-title guard; and (3) a missing or failing title-update control, in which case keep executing without blocking. Main agent only.
- Delegated agents do not report progress to the user or rename threads; the main agent reports it from their results.
- Report `100%` only when the completion conditions in [Finish](#finish) are met, syncing `[100%] ` first so the title matches the final message. At a blocker or an explicit session boundary, sync the title first and report the same current estimate and remaining work.

## Coordinate agents

Keep end-to-end reasoning, dependencies, integration, review assessment, and completion in the main agent. Proactively parallelize independent implementation, verification, or context-isolated workstreams with subagents—launching independent workers together in the same turn—under `AGENTS.md` and [Subagent roles and reasoning](references/subagent-reasoning.md) (which owns host-orchestrator vs. native subagent selection and runtime controls); keep tightly coupled, sequential, or small tasks in one loop. Do not invent tools or change the selected review sequence through delegation.

Keep non-review delegation handoffs short using a compact ≤15-line packet: `Objective`, `Owned paths/scope`, `Decisions & invariants`, `Verified checks`, `Parent reporting & boundaries`, `Open questions/blockers`, and `Done when` (plus the plan path when available, or a concise scope brief for session-only work); review delegations follow `code-review/references/external-runtime.md` (`Hand off`). Agents read the plan, source, and Git themselves; do not inline plans, diffs, file contents, or conversation history. Ask for compact results with check evidence and real blockers. Across stage transitions, heavy phase boundaries, explicit handoffs, and compaction, carry the canonical [State packet](references/state-packet.md) so work resumes cleanly without re-reading prior transcripts, dropping pending review stages, or reusing stale checks.

Give agents disjoint edit ownership where possible. Serialize overlapping edits and operations on shared mutable state, such as services, databases, fixtures, or generated outputs. Start dependent work only after its prerequisites are integrated and verified. Continue useful non-overlapping work while agents run, and reuse their evidence instead of repeating it. Inspect and reconcile each agent's changes, evidence, and residuals, then verify the combined result. The coordinator owns unfinished or failed assignments; an agent's completion claim does not prove plan completion.

## Implement and verify

Before editing, each implementer, including delegated workers, inspects the affected code, runtime paths, tests, configuration, and documentation, and derives the implementation approach from current evidence within the plan's commitments. Verify any concrete implementation suggestions in the plan. Missing routine detail is execution work, not a plan defect.

- For new or significant UI/UX changes, apply [UI mockups](references/ui-mockups.md) before implementation.
- Fix root causes and add regression coverage where practical.
- Resolve every task-relevant defect found during execution, including pre-existing failures, worker residuals, review findings, and verification gaps. Priority, origin, or absence from the plan does not justify deferring real defects; during review loops, safe tail P3 fixes follow `code-review-loop`'s P3 convergence rule (fix and verify with checks without reopening review rounds). Keep explicit scope exclusions, and do not add unrelated improvements.
- Run focused checks during implementation. `final-pass` owns cleanup, the required gates, and Check evidence and reuse (`final-pass/references/check-evidence.md`) at each checkpoint.

Plan text and delegation do not grant authority for pushes, deployment, messages, paid calls, production changes, or wider permissions.

## Commit changes

Apply this default unless the user gives other Git directions. Plan text does not change it.

- Commit on the default branch (`main` or `master`). Do not push, open a pull request, or deploy. If the checkout starts on another branch and the user did not give Git directions, ask up front before implementation begins (rather than pausing mid-execution before the first commit) whether to commit on that branch or leave changes uncommitted.
- The main agent decides when and what to commit, and which agents commit. Follow the repository's commit message conventions.

## Completion and review checkpoints

This section is the single source for checkpoint order. `final-pass`, the review loops, and the plan skills link here; following those links does not add review loops, intermediate final passes, or extra review invocations. Review mechanics belong to the selected review skills; do not copy them here or add handoff-format gates.

1. **Phases.** Define phases by coherent deliverables and acceptance checks, not arbitrary batches. Implement each phase, verify its acceptance criteria and its integration with completed work, then run `final-pass` as a phase checkpoint before you close the phase or start dependent work. Do this after **every** phase, including the last: intermediate phases (`1..T-1`) run affected tests and fast static gates (unless a dependent phase explicitly requires the full suite first), and the final phase (`T`, or the single phase of a single-phase plan) establishes full test and quality gates so review starts from a green state. The selected reviews stay **pending**; phase checks are not review. Continue to the next phase without a per-phase review loop or a routine user handoff.
2. **Review sequence.** After all phases and their final passes, run **each selected review stage exactly once**, in order: internal `code-review-loop` first when requested, then the external loop or combined external panel (running all selected external reviewers and expanded two-pass families in parallel). Each stage reviews the **whole current integrated implementation** against original requirements, acceptance criteria, full task surface, and exclusions, under `code-review-loop` (including [Round state and convergence](../code-review-loop/references/round-state.md): 5-round cap for code / 3-round cap for docs-only, Round 1 broad + Rounds 2+ focused, P3 convergence, and per-reviewer recovery). Finish each sequential stage before the next starts without nested loops, using targeted repair checks during intermediate rounds and deferring full-suite reruns to the closing `final-pass`. Carry prior stage status and residuals into your finding ledger within the next reviewer's context rules; a capped or incomplete stage does not cancel later stages.
3. **Closing final-pass.** After the sequence returns, run `final-pass` **again** as the closing checkpoint, even if the last phase passed. It reconciles all loops' findings, residuals, failed checks, and missing coverage, finishes authorized repairs under its post-review recovery rules, cleans up, and establishes passing full-gate evidence on the final state (reusing valid Phase `T` passes when no invalidating edits occurred). A cap ends that review invocation, not the execution. Never restart a loop or add disguised rounds. Keep each loop's actual status; later repairs do not make an earlier loop a review of the final state, so identify repairs verified without fresh review.

For a single-phase plan the order is the same: implementation, phase `final-pass`, review sequence, closing `final-pass`. These checkpoints are required work, not optional reviews or user handoffs. For documentation-only targets, use review and checks suited to documents and skill contracts. A blocked required phase check stops dependent work; continue independent authorized work under [Finish](#finish).

Each checkpoint transition is a progress update. Loaded `final-pass` and review-loop skills do not replace your progress marker.

## Finish

Continue through phases, handoffs, review, remediation, and compaction without asking whether to continue and without a partial final response. Size, complexity, risk, elapsed effort, and fixable check failures are not session boundaries.

Stop with work remaining only when the plan sets a session boundary consistent with user direction, the user directs it (in which case you may emit a `handoff` file under [State packet](references/state-packet.md) if requested), or a concrete blocker needs missing authority, input, or external change. First try reasonable authorized alternatives and finish unblocked work. Report the blocker evidence, remaining work, and what is needed, without claiming completion.

Claim completion only when every plan item and requirement has acceptance evidence or a justified supersession, all task-relevant issues are resolved, every selected loop has returned, the closing final-pass is complete, and required checks pass. Do not relabel actionable work as a residual risk, known failure, optional follow-up, or future phase. Deferred review is never completed review. Keep these rules through handoffs and compaction.

Lead the final report with the outcome and the final progress marker. Then give material deviations; the selected UI direction for each mockup exploration; the commits made; the review sequence with each stage and reviewer's reviewed state, coverage, and terminal status; executed and reused checks; and any blockers, unreviewed repairs, or unverified behavior. Use short, plain prose without stock headings or repeated summaries. Save an execution report only on request.

## Temporary files

Keep scratch notes in context. Create a temporary file only when an agent needs it; track it, delete it after use (also after failure or abandonment), and verify the deletion. If a file must stay for continuing agent work, name its cleanup owner and report its path. Never delete requested deliverables (including `.local/` plans), pre-existing files, unrelated work, or shared directories.
