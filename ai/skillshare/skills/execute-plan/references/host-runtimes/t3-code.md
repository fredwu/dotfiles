# T3 Code host runtime adapter

Use this adapter when running inside T3 Code (verified per capability under [Host runtime adapters](index.md)). Shared review policy lives in [Delegated review runtime](../../../code-review/references/external-runtime.md) and [Reviewer model and effort](../../../code-review/references/reviewer-settings.md); shared non-review delegation rules live in [Subagent roles and reasoning](../subagent-reasoning.md).

## 1. Orchestration & review delegation

### When to use native subagents vs. `delegate_task`

- Use the harness's native subagent controls for same-provider assignments — including internal reviews — when the current session's active model and effort already satisfy the applicable policy and no extra model/effort overrides, separate worktree, or background task are needed.
- Use `delegate_task` with live provider and model IDs and supported options for external reviews, internal reviews whose model or effort must differ from or be explicitly verified against the session, cross-provider assignments, explicit model or effort overrides, worktree isolation, or background tasks.

### Discovery, model resolution & effort mapping

1. Call `orchestrator_capabilities` once per thread before the first `delegate_task` for live provider, model, and option IDs, and reuse that result across rounds and passes. Re-read only after a launch or model error, a user-named provider change, or with `search` set to the family or requested model name when the cached short list has no match (for example when `omittedModels` is nonzero) before declaring a model unavailable.
2. Filter to enabled providers with `canRunChildTask: true` that support the required effort option (or, under `reviewer-settings.md`'s Gemini no-effort-option exception, the enabled native Gemini provider when no candidate for the resolved Gemini family exposes an effort option). For an internal delegated review, target the current session's provider (`inheritedProviderInstanceId`).
3. Set `target.providerInstanceId`, `target.model`, and the effort option in `target.options` explicitly — provider defaults differ and parent effort does not carry across providers or models, so never omit the effort option whenever the resolved model exposes one:
   - **Codex and Grok:** `reasoningEffort`
   - **Claude:** `effort`
   - **Gemini (Antigravity):** `thought_level` — select the enabled native Gemini provider (such as `antigravity`) that supports `thought_level` rather than an ACP proxy that lacks it. For default review effort (not an explicit user-requested effort option), if the resolved Gemini model on that provider exposes no effort option in `orchestrator_capabilities` (such as `gemini-helium`), omit `thought_level`, verify provider and model, and report effort as `not exposed` per `reviewer-settings.md`.
4. Do not change the main session or ambient configuration.

### Launch, isolation & idempotency

1. Call `delegate_task` with the brief, `role: "review"` (for reviews; labels purpose and does not load a configured role), `interactionMode: "default"`, and normally `isolation: "shared"`.
2. A worktree starts from the parent commit without uncommitted edits, so use `isolation: "worktree"` only when the target is fully committed.
3. Use a fresh `delegate_task` for each reviewer in each round, with a distinct `clientRequestId` per reviewer launch that stays the same across retries of that launch. Keep each `taskId`. Do not use top-level thread tools, and do not send review prompts to a task's `childThreadId`.
4. If a launch response is uncertain, retry with the same `clientRequestId` and inspect the task before assuming failure. A replacement for a confirmed failed or stopped task needs a fresh task and launch key in the same round under [Recover failed attempts](../../../code-review-loop/references/failure-recovery.md).

### Wait, verification & assessment

- **Host-orchestrated delegate waits (T3 runtime wins):** Use async completion delivery or a yielding wait on the same task, following the task's returned `next` instructions. Do not poll a running task with `task_status` before completion wakes you or on an ordinary wait timeout; call `task_status` only after completion delivery or when reconciling an interrupted or uncertain launch. A wait timeout does not cancel the task, and a task that waits for its children is still active. Cancel only owned work, and confirm it stopped before launching a replacement.
- **Shell & background command waits (distinct from delegates):** Delegate wait rules above do not replace command deadlines. Bound non-daemon shell and background commands with a process-terminating tool timeout or `timeout -k <grace> <duration>` (without `--foreground`, or `timeout -s KILL <duration>` for shell pipelines/subshells that spawn children), pairing wakeup-only timers such as `NotificationTimeoutSeconds` with `timeout -k` / `-s KILL` so stalled commands terminate cleanly.
- Answer child questions from existing authority and scope; do not add routine approval handoffs.
- Read the completed `summary` of the original task, not progress output or another run. Verify the returned provider, model, and effort (or report effort as `not exposed` when omitted under `reviewer-settings.md`'s Gemini exception) against the selection. T3 completion alone does not prove the target is clean. Read-only scope is an assignment, not a filesystem sandbox — apply the shared pre/post target fingerprint check in `external-runtime.md` and report independence and limits accurately.

### Tool transport & bridge

If T3 tools are not listed, try `orchestrator_capabilities` once, loading deferred tools first where tools are deferred. If tools are hidden, use the host's supported T3 bridge when one exists (the bridge calls T3 tools; it is not an ACP review). If T3 stays unavailable, fall back to [ACP fallback](acp-fallback.md). Provider and model errors are same-round retries, not a reason for transport fallback.

## 2. Static HTML & browser visual verification

- **Static HTML / mockups:** Use `html_preview` (returns a PNG without opening a shared tab; do not call `html_render` or `preview_*` unless browser work was requested).
- **Unasked web UI / CSS / JS motion self-verification:** Do not call `preview_*` or `preview_recording_*` unasked; use an isolated browser tool such as Playwright CLI so no unasked shared tab is opened.
- **Requested browser tasks:** Use `preview_open`, `preview_snapshot`, `preview_act`, `preview_evaluate` (and `preview_recording_*` for motion) when available, closing any tab you opened for verification when done:
  - Use the `default` profile when the user's logged-in sessions are needed; ask the user to sign in in that profile rather than an automation browser, and never restart or close a browser in which the user signed in.
  - Use the `incognito` profile when repository instructions require cookie isolation (such as local apps sharing localhost session cookie names) and `preview_resize` for responsive widths.
  - Fall back to `chrome-devtools` or Playwright when requested, when an isolated profile is needed, or when preview tools lack a required capability (performance traces, Lighthouse, request interception, full headers).

## 3. Session fork & handoff

- **Parallel track (session fork):** Use `t3_thread_transfer` with `action: "fork"`.
- **Resume syntax:** Use `/<skill>` slash syntax in T3 Code / Claude resume prompts (or `$<skill>` in Codex).

## 4. Scheduled tasks

- Recurring draft-only routines run via T3 Code `/schedule` using local wall-clock cron expressions.

## 5. Thread title progress prefix

- **Tool:** Call `t3_thread_update` with `action: "rename"` and `title: "[P%] <base title>"` (omit `threadId` to target the current thread; load deferred T3 tools via `tool_search`/`tool_call` or the T3 host bridge as needed).
- **Discover thread ID & reconcile live title:** Discover `currentThreadId` once via `t3_thread_list` (for example `statuses: ["running"], limit: 1`; re-discover after compaction or resume if not in context). Before deciding whether a progress message needs a rename, read the live `title` and `titleRegeneration` state via `t3_thread_read` (`threadId: currentThreadId, limit: 1`, since `t3_thread_list` does not expose `titleRegeneration`). Extract any observed leading `^\[\d{1,3}%\]\s*` prefix and strip it to obtain the current `<base title>`—keeping `<base title>` and `[P%]` accurate even if auto-title regeneration or a user rename changed the title since the last update.
- **New-thread auto-title guard (one-message exception):** On the opening progress message only, if the live title is empty, a default placeholder (such as `"New thread"`), or `titleRegeneration` is active, defer renaming for that opening message so the placeholder is not locked. On the next progress message, re-read via `t3_thread_read`: if a non-placeholder title has landed (with `titleRegeneration` inactive), use it as `<base title>`; otherwise use a concise task-derived `<base title>` and rename immediately. If T3's auto-title finishes later, the subsequent progress message's live `t3_thread_read` picks up the regenerated `<base title>` and re-applies `[P%] `.
- **Lockstep update discipline:** For each user-facing progress message, freeze one rounded integer `P` first. Unless deferred by the opening-message auto-title guard above, compare `P` against the live title's observed prefix from `t3_thread_read`: whenever the prefix is missing or differs from `P`, call `t3_thread_update` with `title: "[P%] <base title>"` **before** emitting the message (or in the same tool-call batch as an inline status message)—especially before any text-only yielding turn, blocker reply, or final `100%` report—then write that exact same `P` in the message without re-estimating. If harness ordering requires opening commentary before the first tool call, freeze `P` in that opening message and reconcile/sync `[P%] ` on the very first permitted tool call (subject to the same opening-message auto-title guard). Never rename the title independently between messages or to a `P` other than the accompanying message's frozen `P`, and always replace any previous `[N%] ` prefix in place (never stack prefixes like `[45%] [60%] ...`).
- **Scope & resilience:** Main agent only—delegated children and subagents must never rename threads for progress. If `t3_thread_list`, `t3_thread_read`, or `t3_thread_update` is unavailable or fails, skip the rename (do not rename using a stale cached `<base title>`), keep executing with in-message progress markers, and retry live reconciliation at the next progress message.

## 6. Known limits

- `delegate_task` and `task_status` return provider, model, and effort options, but do not expose a separate effective-mode field; verify returned provider, model, and effort against the selection.
- Read-only review scope is an assignment rather than an enforced filesystem sandbox; rely on the shared pre/post target fingerprint check in `code-review/SKILL.md` and `external-runtime.md`.
- `ai/hooks/pre-tool-guard.sh` permits interactive `"ask"` prompts in T3 Code only when `CLAUDE_CODE_ENTRYPOINT=t3-code` and `CLAUDE_CODE_SESSION_ATTENDED=1` (denying unattended and child sessions).
