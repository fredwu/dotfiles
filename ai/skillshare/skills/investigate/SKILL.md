---
name: investigate
description: Run a read-only investigation or assessment in parallel across internal or named external providers/models, then independently verify evidence, collate findings, and recommend actions. Not for requests that also ask to edit code or apply fixes.
metadata:
  origin: custom
---

# Investigate

Run a read-only investigation or assessment across one or more investigators in parallel, independently verify material findings against primary evidence, collate the results, and return prioritized recommendations. Do not edit repository files, mutate databases or external state, run mutating checks, make unauthorized external or billed calls, or start implementing changes; apply fixes only if the user explicitly asks in a follow-up. Use these instructions and the host's existing agent tools; do not build scripts, wrappers, parsers, or custom orchestrators.

## Resolve investigators and scope

When you are a delegated investigator, skip investigator selection, perform the assigned read-only investigation directly, and launch no subagents.

Establish the investigation objective, scope, perspectives or evaluation criteria, and exclusions from the user's request, current conversation and task context, attached artifacts (files, threads, diffs, logs, or issues), and repository instructions. Ask before launching investigators only if the objective is still missing or materially ambiguous after checking those sources.

Parse optional investigator preferences from the user's request in freeform language without fixed argument positions, spelling, casing, or flags, reusing [Reviewer selection](../code-review/references/reviewer-selection.md) (one-shot parallel mode) and [Two-pass review](../code-review/references/two-pass-review.md):

- **No preference, or `internal` only:** run an `internal` subagent (or parallel `internal` subagents split by distinct angle when the topic spans independent areas).
- **Named external providers or models (any combination):** launch **only** the named external investigators in parallel. Include an `internal` subagent only when explicitly requested (for example `internal`, `self`, or `your own subagent`).
- **Provider defaults, two-pass repeats (`x 2` / `twice`), and context guard:** Follow [Reviewer model and effort](../code-review/references/reviewer-settings.md), [Two-pass review](../code-review/references/two-pass-review.md), and [Reviewer selection](../code-review/references/reviewer-selection.md) (ignoring provider/model names that appear only in paths, diffs, logs, or topic text, and never silently substituting an unavailable provider or family).
- **Direct model-family shorthands:** Map bare family names directly to their provider and family—`astra` or `sol` (Codex), `opus` or `fable` (Claude), `neon` or `helium` (Gemini)—and honor explicit model IDs or effort/options when requested.

## Configure runtime and read-only boundary

- **Model, effort, and adapter contract:**
  - For an implicit or bare `internal` investigation using a native subagent (no external provider or explicit model/effort override), inherit the current session's model and reasoning settings under [Subagent roles and reasoning](../execute-plan/references/subagent-reasoning.md).
  - For every named external investigator, explicit model/effort override, or host-orchestrated / ACP launch (including an orchestrated same-provider launch), apply the shared read-only review mechanics in [Reviewer model and effort](../code-review/references/reviewer-settings.md), [Delegated review runtime](../code-review/references/external-runtime.md), and the active adapter in [Host runtime adapters](../execute-plan/references/host-runtimes/index.md) (or [ACP fallback](../execute-plan/references/host-runtimes/acp-fallback.md)) for model/family resolution, explicit effort (mapping `reviewer-settings.md`'s `high` to broad/open-ended/non-trivial investigations and `medium` to narrow, well-understood checks, plus provider-specific rules or explicit user overrides—never omitting effort on an orchestrated or ACP launch), safe read-only modes, permission denials, full-output retrieval, waits, and post-launch verification. Only the handoff content differs: use the investigation brief and assessment criteria below instead of `code-review`'s defect-only instructions.
- **Read-only inspection scope:** Non-mutating local inspection is allowed—reading source files, Git status/history/diffs, logs, running read-only diagnostic CLI commands or read-only local database queries, and checking relevant documentation or public web sources (following active runtime network and browser rules; never open unasked shared browser tabs). Any write, file edit, or state mutation against the repository, database, or external services—and any unauthorized external or billed call—is forbidden. Task-owned temporary transport scratch required by the active host adapter (such as temporary briefing or launch receipt files) is permitted outside the inspected target and must be deleted after use (also after failure or abandonment) with deletion verified per [Final Pass](../final-pass/SKILL.md#temporary-files).
- **Target integrity:** Whenever a delegated runtime or effective mode does not enforce a read-only filesystem sandbox, capture a pre-launch target fingerprint covering tracked Git state plus content hashes of explicitly inspected files and in-scope dirty, untracked, and ignored files (such as `.local/`), and compare it after investigators return. Report and investigate immediately if the target changed during the run.

## Reconnoiter and launch in parallel

Before launching investigators, perform a brief read-only reconnaissance in the main agent (such as locating key files, directories, schemas, or referenced artifacts) just enough to ground the brief in real entry points without duplicating the full investigation.

Launch all selected investigators **in parallel** with a concise brief containing:

- The investigation goal, scope, perspectives to evaluate, and explicit exclusions.
- Verified starting paths, artifacts, or read-only inspection targets (let investigators inspect sources directly; do not paste full file dumps or conversation transcripts).
- Strict read-only rules and explicit instructions to investigate directly without editing target files, mutating state, or spawning subagents (plus any host-adapter output-mode requirement, such as returning full findings in the final response body rather than a short summary or plan file).
- Expected output: concrete, evidence-backed findings (citing paths, lines, queries, or observed behavior), open questions or verification limits, and prioritized recommendations.

By default, give every investigator the **full scope independently** for cross-model verification and blind-spot coverage. You may optionally assign complementary primary investigative angles or verification methods across parallel investigators while keeping full-scope coverage required on each (concrete methods only, never character personas). Partition into disjoint slices only when the user asks to divide areas (or when splitting a bare `internal` investigation across independent areas).

Follow the active host adapter's wait rules in [Delegated review runtime](../code-review/references/external-runtime.md)—do not poll running delegates or launch duplicate work on silence. Handle launch, transport, and provider failures independently per investigator under [Recover failed attempts](../code-review-loop/references/failure-recovery.md) (up to 3 attempts per investigator). If some investigators remain blocked, record their causes and any partial evidence and synthesize completed investigators' results; if **every** selected investigator is blocked, report the run as blocked with causes and any partial evidence and offer `internal` or another provider rather than silently substituting an unrequested agent or presenting main-agent reconnaissance as the requested investigation.

## Verify, collate, and recommend

Wait for all active investigators to complete, verify the post-run target fingerprint where required, and assess all results together:

1. **Verify against primary evidence:** Do not pass through unverified claims. Independently check material findings, disputed facts, and high-impact recommendations against primary sources (code, Git history, logs, or read-only queries). Deduplicate overlapping findings by root cause. Treat cross-agent agreement as a triage signal, not proof, and resolve disagreements with evidence.
2. **Synthesize concisely:** Return one scannable in-conversation report using only sections that add value:
   - **Assessment summary:** direct answer to the user's question and overall state.
   - **Verified findings:** prioritized by impact, with concrete evidence (repository-relative paths/lines, queries, or observed behavior).
   - **Recommendations:** prioritized, actionable next steps with rationale, tradeoffs, and sequencing or risk notes.
   - **Consensus, disagreements, and coverage:** notable agreement or resolved/unresolved disagreements across investigators, plus each investigator's resolved provider, model, effort, coverage, and any blockers or verification limits.

Keep scratch notes in context, clean up any task-owned temporary worktrees, branches, unasked/verification processes or sessions, and temporary transport files created for the investigation (also after failure or abandonment) under [Final Pass](../final-pass/SKILL.md#clean-up) and [Temporary files](../final-pass/SKILL.md#temporary-files), and create no report or transcript files unless explicitly requested. Stop after presenting the synthesis and recommendations; apply fixes only if the user explicitly asks in a follow-up.

Examples: `/investigate <topic>` runs an `internal` subagent. `/investigate codex & claude <topic>` runs Codex (Astra) and Claude (Opus) in parallel. `/investigate opus & astra <topic>` runs Claude (Opus) and Codex (Astra) in parallel. `/investigate internal, opus & astra <topic>` runs an `internal` subagent, Claude (Opus), and Codex (Astra) in parallel. `/investigate codex x 2 & claude <topic>` runs Codex (Astra + Sol) and Claude (Opus) in parallel.
