# Reviewer model and effort

Apply this policy to every review, internal or external, including each loop round. It sets review settings only. It does not change the main session's user-selected settings or non-review assignments. If a direct review in the main session would use an effort this policy does not allow, delegate the review.

## Select

- **Model:** use the requested model. For an internal delegated review, target the current session's provider (as resolved by the active host adapter in [Host runtime adapters](../../execute-plan/references/host-runtimes/index.md)) and resolve its model and effort under this policy. For Codex, Claude, Grok, and Gemini, resolve a [model family](#resolve-a-model-family): in a [two-pass review](two-pass-review.md), the pass's family; in a single pass, Astra for Codex, Opus for Claude, Grok for Grok (which has no separate families), and Neon for Gemini. For other providers, choose an appropriate model from the live model list (preferring the current session model when targeting the same provider) and state material limits.
- **Codex and Claude effort:** `medium` or `high` only. Use `high` for Round 1 broad reviews of non-trivial targets, uncertain behavior, structural refactors, or consequential security, concurrency, data-integrity, or architectural interactions. Use `medium` for narrow, well-understood targets with limited interactions and for **focused repair-verification rounds (Rounds 2+)** in a review loop when edits are localized and straightforward. Judge risk and uncertainty, not file count. If unsure on a broad or high-risk pass, use `high`.
- **Grok effort:** always `xhigh`.
- **Gemini effort:** always `high`.

### Resolve a model family

The family name selects the model; do not fix version numbers. Read the live provider/model catalog through the active host orchestrator (cached per session/thread and refreshed only on launch/model error, provider change, or a missing-model search per [Host runtime adapters](../../execute-plan/references/host-runtimes/index.md); for ACP fallback, read the ACP client's live model list before each launch). Preserve selected provider identity first, filter to enabled, available child-capable providers that support the required effort option, and select the newest non-legacy standard model whose ID contains the family name, case-insensitive (falling back to display name only if no ID matches). Exclude orchestrator and router variants, and prefer the standard variant over mini, fast, preview, or extended-context variants when both exist. Record the resolved model ID. Run any host-supported search/full-list lookup before declaring a family unavailable. If no model of the family is available, the review is blocked: report it, and do not substitute another family or provider.

Record the selection and a short reason in context. A new round can reassess complexity; retries keep the round's model and effort.

## Apply and verify

- **Host orchestrator:** read the live descriptors and set the provider, model, review mode, and explicit effort parameter defined by the active host adapter in [Host runtime adapters](../../execute-plan/references/host-runtimes/index.md). Provider defaults differ and parent effort does not carry across providers or models, so never omit the effort option.
- **ACP or native controls:** apply effort through supported settings and verify the effective value. A native role with a fixed effort must satisfy this policy; otherwise use another supported control.

Check the returned provider, model, effort, and (where the active runtime exposes it, per the active host adapter) effective mode against the selection, verifying immediately after launch when supported and before accepting results. Empty or mismatched options do not verify effort. Stop and join a wrongly configured task, replace it under the same-round retry rules, and do not accept its result. If a runtime cannot apply or verify the selection, report that limit. Do not accept defaults silently, substitute another effort, or change ambient configuration. Prompt wording does not set effort.
