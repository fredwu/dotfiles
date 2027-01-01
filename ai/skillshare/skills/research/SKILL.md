---
name: research
description: Use only on explicit `/research` invocation. Run independent parallel multi-model research, verify primary sources and links, and return a concise verdict.
metadata:
  origin: custom
---

# Research

Run the same independent research brief in parallel across multiple agents, verify material claims and links against primary sources, collate the findings, and deliver a concise final verdict and recommendation. Keep the workflow topic-agnostic—it applies equally to products, services, local businesses, technologies, regulations, concepts, comparisons, or general decisions, with or without a repository. Do not edit repository or user files, mutate external state, make unauthorized external or billed calls, or start implementing follow-up actions unless the user explicitly asks afterward. Use these instructions and the host's existing agent and inspection tools; do not build scripts, wrappers, parsers, or custom orchestrators.

## Resolve scope and pre-launch clarification

When you are a delegated researcher, skip panel resolution, clarification, and delegation; perform the assigned read-only research directly and launch no subagents.

Establish the research question, user context, evaluation criteria, constraints, and exclusions from the user's request, active conversation, and attached artifacts (files, threads, links, or local context).

- **Clarification gate:** Launch immediately when the request has enough context to produce a solid verdict. Pause first to ask **1–3 brief, high-leverage questions** only when missing context would materially skew the research or recommendation (for example: region or jurisdiction for local availability, pricing, or rules; hard budget or compatibility constraints; or existing ecosystem dependencies). Do not ask routine or low-impact questions.

## Resolve the research panel and overrides

Parse optional panel overrides from the user's request in freeform language without fixed argument positions, spelling, casing, or flags, reusing [Reviewer selection](../code-review/references/reviewer-selection.md) (one-shot parallel mode), [Two-pass review](../code-review/references/two-pass-review.md), and [Reviewer model and effort](../code-review/references/reviewer-settings.md):

- **Default panel (no override):** Launch all **six** model families in parallel on the full scope: **Neon** and **Helium** (Gemini), **Astra** and **Sol** (Codex), and **Opus** and **Fable** (Claude) — equivalent to `gemini x 2, codex x 2, claude x 2`.
- **Replace the default panel:** Naming specific providers, model families, explicit model IDs, or `internal` replaces the default six-agent panel with **only** those named agents in parallel. Include an `internal` subagent alongside external agents only when explicitly requested (for example `internal`, `self`, or `your own subagent`).
- **Modify the default panel:** Explicit additive or subtractive phrasing modifies the six-agent default (for example `+grok` / `also grok` / `plus internal` adds members; `without helium` / `exclude sol` / `no claude` removes members).
- **Direct model-family shorthands:** Map bare family names directly to their provider and family—`astra` or `sol` (Codex), `opus` or `fable` (Claude), `neon` or `helium` (Gemini)—and honor explicit model IDs or effort/options when requested.
- **Provider defaults, two-pass repeats (`x 2` / `twice`), and context guard:** Follow [Reviewer model and effort](../code-review/references/reviewer-settings.md), [Two-pass review](../code-review/references/two-pass-review.md), and [Reviewer selection](../code-review/references/reviewer-selection.md). Ignore provider or model names that appear only as part of the research topic, URLs, paths, or quoted context rather than as panel overrides, and never silently substitute an unavailable provider or family. Ask before launch only when an override is genuinely unclear (such as an ambiguous alternative `"claude or codex"`, unsupported repeat count, or ambiguous explicit model assignment).

## Configure runtime and read-only boundary

- **Model, effort, and adapter contract:**
  - For any `internal` panel member run as a native subagent without an explicit model or effort override (whether standalone or alongside external members), inherit the current session's model and reasoning settings under [Subagent roles and reasoning](../execute-plan/references/subagent-reasoning.md).
  - For every external panel member (including every member of the default six-model panel), explicit model/effort override, or host-orchestrated / ACP launch (including an orchestrated same-provider launch), treat each resolved panel member as an **explicit model and effort selection** for host-adapter launch and post-launch verification—never omitting model or effort as an unpinned non-review default. Apply the shared read-only delegation mechanics in [Reviewer model and effort](../code-review/references/reviewer-settings.md), [Delegated review runtime](../code-review/references/external-runtime.md), and the active adapter in [Host runtime adapters](../execute-plan/references/host-runtimes/index.md) (or [ACP fallback](../execute-plan/references/host-runtimes/acp-fallback.md)) for live model/family resolution, explicit effort (mapping `reviewer-settings.md`'s `high` to broad/open-ended/non-trivial research and `medium` to narrow, well-understood lookups on Codex and Claude; Gemini always `high`; Grok always `xhigh`; or explicit user override—never omitting effort on an orchestrated or ACP launch), safe read-only role/mode (`role: "research"` where supported), permission denials, full-output retrieval, waits, and post-launch verification. Only the handoff content differs: use the research brief and assessment criteria below instead of `code-review`'s defect-only instructions.
- **Read-only research scope:** Public web search/fetch and non-mutating inspection of relevant local files or attached artifacts are allowed, following active runtime network and browser rules (prefer web search/fetch for public pages; never open unasked visible or shared browser tabs). Any write, file edit, or state mutation against a workspace, database, or external service—and any unauthorized external or billed call—is forbidden. Task-owned temporary transport scratch required by the active host adapter is permitted outside any inspected workspace and must be deleted after use (also after failure or abandonment) with deletion verified per [Final Pass](../final-pass/SKILL.md#temporary-files).
- **Workspace and target integrity:** Whenever a delegated runtime does not enforce a read-only filesystem sandbox, capture a pre-launch fingerprint covering: (1) the active working directory or repository whenever it is non-empty (tracked Git state plus content hashes of existing dirty, untracked, and in-scope ignored files such as `.local/`), and (2) content hashes of any explicitly supplied or inspected local files (even outside the working directory or when the working directory is empty). Compare the fingerprint after researchers return, and report and investigate immediately if anything changed. Skip fingerprinting only when the runtime enforces a read-only filesystem sandbox, or when the working directory is empty/non-workspace scratch **and** no local files are supplied or inspected.

## Ground and launch in parallel

Perform at most light read-only grounding in the main agent when needed (for example reading an attached file or thread, or confirming an ambiguous entity name) without duplicating the full research.

Launch all resolved researchers **in parallel** with the **same independent full-scope brief** (do not partition the topic across models unless the user explicitly asks to split areas, and never assign character personas):

- The research objective, user context, evaluation criteria, constraints, and explicit exclusions.
- Source-rigor and anti-marketing guidance: look past SEO landing pages, promotional copy, affiliate listicles, and inflated aggregate star ratings; cross-check official specifications, rules/regulations, primary documentation, and independent user/community reviews or critical discussions where relevant to the topic.
- Link requirement: provide direct, working URLs for every recommended item and key primary source whenever linkable (products, services, shops, tools, repos, docs, papers, regulations, or authoritative discussions), preferring official/canonical pages and region-appropriate sources when relevant, and never inventing URLs.
- Strict read-only rules and explicit instructions to research directly without editing files, mutating state, opening unasked shared browser tabs, or spawning subagents (plus any host-adapter output-mode requirement, such as returning full findings, citations/URLs, caveats, and recommendations directly in the final response body rather than a short summary or file).

Follow the active host adapter's wait rules in [Delegated review runtime](../code-review/references/external-runtime.md)—do not poll running delegates or launch duplicate work on silence. Handle launch, transport, and provider failures independently per researcher under [Recover failed attempts](../code-review-loop/references/failure-recovery.md) (up to 3 attempts per researcher). If one or more researchers are unavailable in the live catalog or remain blocked after retries, do not silently substitute another model: record their causes and any partial evidence and synthesize completed researchers' results. If **every** selected researcher is unavailable or blocked, report the run as blocked with causes and offer an alternative panel (or `internal`) rather than silently substituting an unrequested agent or presenting main-agent grounding as the requested multi-agent run.

## Verify, collate, and recommend

Wait for all active researchers to complete, verify the post-run workspace fingerprint when captured, and assess all reports together:

1. **Verify claims and links against primary sources:** Do not pass through unverified claims or unchecked URLs. Treat cross-agent agreement as a triage signal, not proof. Independently verify disputed facts, high-stakes details (specs, pricing, rules/compliance, compatibility, or availability), and **every clickable link** included in the final verdict via primary sources (web search/fetch or local inspection). Prefer canonical/official URLs (and region-appropriate pages when relevant) and add primary-source links when they substantiate a key claim. Never fabricate or guess a URL—omit or explicitly flag any link that cannot be verified or no longer resolves.
2. **Deliver a concise final verdict:** Return one tight, scannable in-conversation response using only sections that add value for the topic:
   - **Final verdict & top recommendation(s):** Lead with the direct decision and ranked picks (when comparing options). Format every linkable recommended item as a clickable Markdown link (`[Name](url)`); leave purely conceptual or unlinkable items unlinked rather than forcing filler URLs.
   - **Key tradeoffs & comparison:** Compact table or bullets highlighting the deciding factors, realistic caveats or traps to avoid, and key primary-source links where helpful.
   - **Consensus, disagreements & panel coverage:** Brief note on unanimous vs. split views (and how key disagreements were resolved), plus each researcher's resolved provider, model, effort, and any unavailable/blocked agents or verification limits.

Keep scratch notes in context, clean up any task-owned temporary worktrees, branches, unasked/verification processes or sessions, and temporary transport files created for the run (also after failure or abandonment) under [Final Pass](../final-pass/SKILL.md#clean-up) and [Temporary files](../final-pass/SKILL.md#temporary-files), and create no report or transcript files unless explicitly requested. Stop after presenting the verdict; take follow-up actions only if the user explicitly asks.

Examples: `/research <topic>` runs Neon, Helium, Astra, Sol, Opus, and Fable in parallel. `/research opus & astra <topic>` replaces the default with Claude (Opus) and Codex (Astra) in parallel. `/research codex & claude <topic>` replaces the default with Codex (Astra) and Claude (Opus) in parallel. `/research +grok <topic>` runs the default six-agent panel plus Grok in parallel. `/research without helium, sol <topic>` runs Neon, Astra, Opus, and Fable in parallel. `/research internal <topic>` runs an `internal` subagent only.
