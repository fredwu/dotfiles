# T3 Code host runtime adapter

Use this adapter when running inside T3 Code (verified per capability under [Host runtime adapters](index.md)). Shared review policy lives in [Delegated review runtime](../../../code-review/references/external-runtime.md) and [Reviewer model and effort](../../../code-review/references/reviewer-settings.md); shared non-review delegation rules live in [Subagent roles and reasoning](../subagent-reasoning.md).

## 1. Orchestration & review delegation

### When to use native subagents vs. `delegate_task`

- Use the harness's native subagent controls for same-provider assignments — including internal reviews — when the current session's active model and effort already satisfy the applicable policy and no extra model/effort overrides, separate worktree, or background task are needed.
- Use `delegate_task` with live provider and model IDs and supported options for external reviews, internal reviews whose model or effort must differ from or be explicitly verified against the session, cross-provider assignments, explicit model or effort overrides, worktree isolation, or background tasks.

### Discovery, model resolution & effort mapping

1. Call `orchestrator_capabilities` once per thread before the first `delegate_task` for live provider, model, and option IDs, and reuse that result across rounds and passes. Re-read only after a launch or model error, a user-named provider change, or with `search` set to the family or requested model name when the cached short list has no match (for example when `omittedModels` is nonzero) before declaring a model unavailable.
2. Filter to enabled providers with `canRunChildTask: true` that support the required effort option. For an internal delegated review, target the current session's provider (`inheritedProviderInstanceId`).
3. Set `target.providerInstanceId`, `target.model`, and the effort option in `target.options` explicitly — provider defaults differ and parent effort does not carry across providers or models, so never omit the effort option:
   - **Codex and Grok:** `reasoningEffort`
   - **Claude:** `effort`
   - **Gemini (Antigravity):** `thought_level` — select the enabled provider that exposes the Gemini model and supports `thought_level` (such as `antigravity`), rather than an ACP proxy that lacks `thought_level`.
4. Do not change the main session or ambient configuration.

### Launch, isolation & idempotency

1. Call `delegate_task` with the brief, `role: "review"` for reviews (or `role: "research"` for read-only investigations; `role` labels purpose and does not load a configured role), `interactionMode: "default"`, and normally `isolation: "shared"`.
2. A worktree starts from the parent commit without uncommitted edits, so use `isolation: "worktree"` only when the target is fully committed.
3. Use a fresh `delegate_task` for each reviewer in each round, with a distinct `clientRequestId` per reviewer launch that stays the same across retries of that launch. Keep each `taskId`. Do not use top-level thread tools, and do not send review prompts to a task's `childThreadId`.
4. If a launch response is uncertain, retry with the same `clientRequestId` and inspect the task before assuming failure. A replacement for a confirmed failed or stopped task needs a fresh task and launch key in the same round under [Recover failed attempts](../../../code-review-loop/references/failure-recovery.md).

### Wait, verification & assessment

- **Host-orchestrated delegate waits (T3 runtime wins):** Use async completion delivery or a yielding wait on the same task, following the task's returned `next` instructions. Do not poll a running task with `task_status` before completion wakes you or on an ordinary wait timeout; call `task_status` only after completion delivery or when reconciling an interrupted or uncertain launch. A wait timeout does not cancel the task, and a task that waits for its children is still active. Cancel only owned work, and confirm it stopped before launching a replacement.
- **Shell & background command waits (distinct from delegates):** Delegate wait rules above do not replace command deadlines. Bound non-daemon shell and background commands with a process-terminating tool timeout or `timeout -k <grace> <duration>` (without `--foreground`, or `timeout -s KILL <duration>` for shell pipelines/subshells that spawn children), pairing wakeup-only timers such as `NotificationTimeoutSeconds` with `timeout -k` / `-s KILL` so stalled commands terminate cleanly.
- Answer child questions from existing authority and scope; do not add routine approval handoffs.
- Read the completed `summary` of the original task, not progress output or another run. Verify the returned provider, model, and effort against the selection. T3 completion alone does not prove the target is clean. Read-only scope is an assignment, not a filesystem sandbox — apply the shared pre/post target fingerprint check in `external-runtime.md` and report independence and limits accurately.

### Tool transport & bridge

If T3 tools are not listed, try `orchestrator_capabilities` once, loading deferred tools first where tools are deferred. If tools are hidden, use the host's supported T3 bridge when one exists (the bridge calls T3 tools; it is not an ACP review). If T3 stays unavailable, fall back to [ACP fallback](acp-fallback.md). Provider and model errors are same-round retries, not a reason for transport fallback.

## 2. Static HTML & browser visual verification

- **Static HTML / mockups (local only per `AGENTS.md`):**
  - **Agent self-inspection (unasked):** Use `html_preview` (returns a PNG without starting a server, opening a shared tab, or posting an unasked inline render; do not call `html_render` or `preview_*`).
  - **User-facing display (when the user asks for or wants to review mockups/visuals):** Preview with `html_preview` first, then render inline inside T3 Code with `html_render`, clamping `height` to `80..2000` (using `html_preview`'s `contentHeight`, capped at `2000`; the frame still grows to fit content). Because `html_render` fixes width to the reply column (`728px` desktop, ~`360px` phone), when a desktop layout depends on breakpoints wider than `728px`, also render a local `.png` file at the intended width (for example via Playwright CLI) and embed it by absolute path. Never start a server or open `preview_*` just to show a static mockup.
- **Unasked web UI / CSS / JS motion self-verification:** Do not call `preview_*` or `preview_recording_*` unasked; use **headless** Playwright CLI per `AGENTS.md` (closing the session when done) so no unasked shared tab or visible external browser window is opened.
- **Requested browser tasks:** Always use T3 Code's built-in browser (`preview_status` first, then `preview_open` only if no usable tab exists—passing `target: { kind: "environment-port", port }` for local dev servers or `open: false` for background tabs—then `preview_navigate`, `preview_snapshot`, `preview_act`, `preview_evaluate`, `preview_resize`, and `preview_recording_*` for motion), closing any tab you opened for verification with `t3_preview_close` when done:
  - `preview_open` reuses the current tab by default (`reuseExistingTab: true`), and `profileId` applies only to **new** tabs. Inspect existing tabs and `profiles` in `preview_status`: reuse a matching controllable tab, or open a new tab with `reuseExistingTab: false` and the required `profileId` (user's `default` profile for logged-in sessions—ask the user to sign in there rather than an automation browser and never restart or close a signed-in browser—or an isolated/`incognito` profile from `preview_status` when cookie isolation is needed, such as local apps sharing localhost session cookie names). Parallel subagents in one session must each pass `reuseExistingTab: false`, and all subsequent calls must pin the returned `tabId`.
  - Follow T3 Code's active runtime switch-browser rule: switch away from `preview_*` only if the tools are absent, `preview_open` says unsupported, the user explicitly asks, or two preview calls fail on one step (quote the error), then follow `AGENTS.md`'s fallback order. If a requested task requires a capability `preview_*` does not expose (such as performance traces, Lighthouse, heap snapshots, request interception, full headers, or an isolated profile absent from `preview_status`) and none of those switch conditions apply, report the unsupported capability and ask before switching browsers.

## 3. Session fork & handoff

- **Parallel track (session fork):** Use `t3_thread_transfer` with `action: "fork"`.
- **Resume syntax:** Use `/<skill>` slash syntax in T3 Code / Claude resume prompts (or `$<skill>` in Codex).

## 4. Scheduled tasks

- Recurring draft-only routines run via T3 Code `/schedule` using local wall-clock cron expressions.

## 5. Thread title progress prefix

- **Tool:** Call `t3_thread_update` with `action: "rename"` and `title: "[P%] <base title>"` (always include `action: "rename"`; omit `threadId` to target the current thread; load deferred T3 tools via `tool_search`/`tool_call` or the T3 host bridge as needed).
- **Bootstrap `<base title>` once, then update in a single call:** Before the **first** rename—and again only after opening-guard deferral, at major stage boundaries (such as Stage 2 → Stage 4 or implementation → review sequence), after compaction/resume, or after a rename failure—read the live `title` and `titleRegeneration` via `t3_thread_read` (`limit: 1`; use `$T3CODE_THREAD_ID` when known or discover once via `t3_thread_list` with `statuses: ["running"], limit: 1`). Strip any leading `^\[\d{1,3}%\]\s*` prefix to cache `<base title>` and `lastSyncedP` in context (and record both in the `State packet` `Progress` field); whenever any subsequent `t3_thread_read` or `t3_thread_update` response shows a different base title, refresh the cached `<base title>` immediately. Once a non-placeholder `<base title>` with `titleRegeneration: null` is cached, subsequent mid-stage updates require **only one `t3_thread_update` call** (no preceding `t3_thread_read`).
- **New-thread auto-title guard (one-message exception):** On the opening progress message only, if the live title is empty, a default placeholder (such as `"New thread"`), or `titleRegeneration` is active, defer renaming for that opening message so the placeholder is not locked. On the next progress message, re-read via `t3_thread_read`: if a non-placeholder title has landed (with `titleRegeneration` inactive), cache it as `<base title>`; otherwise use a concise task-derived `<base title>` and rename immediately.
- **Lockstep update discipline:** Keep the message's `P` and the title's `[P%] ` strictly equal:
  - **Before yielding on background commands or delegates:** If you want a new `P ≠ lastSyncedP` in a text-only yielding turn (such as waiting on a background `run_command` or `delegate_task`), a blocker reply, or the final `100%` report, call `t3_thread_update(action: "rename", title: "[P%] <base title>")` **first**, then emit that message with that exact `P`. If you skip renaming on a routine wait/retry message, keep `P = lastSyncedP` in the message—never bump `P` in prose without updating the title first.
  - **No silent renames:** Never call `t3_thread_update` silently alongside `update_steps`, commits, or file reads without emitting an accompanying user-facing progress message showing that exact `P` on a standalone line. Always replace any previous `[N%] ` prefix in place (never stack prefixes like `[45%] [60%] ...`).
  - If harness ordering requires opening commentary before the first tool call, freeze `P` in that opening message and reconcile/sync `[P%] ` on the first permitted tool call (subject to the opening-message auto-title guard).
- **Scope, resilience & automated safety net:** Main agent only—delegated children and subagents must never rename threads for progress. If `t3_thread_read` or `t3_thread_update` is unavailable or fails, keep executing with in-message progress markers and retry live reconciliation at the next milestone. When the dotfiles `Stop` hook (`ai/hooks/t3-progress-title-sync.sh`) is installed in the active T3 Code ACP profile (`${T3CODE_HOME:-$HOME/.t3}/userdata/providers/antigravity/<profile>/config/hooks.json`, installed by `./install.sh --links-only`), it reconciles missed `[P%] ` title updates automatically from the turn's canonical progress line on stop/yield; still follow the lockstep rules above so non-ACP providers, freshly created profiles, and remote hosts stay consistent.

## 6. Known limits

- `delegate_task` and `task_status` return provider, model, and effort options, but do not expose a separate effective-mode field; verify returned provider, model, and effort against the selection.
- Read-only review scope is an assignment rather than an enforced filesystem sandbox; rely on the shared pre/post target fingerprint check in `code-review/SKILL.md` and `external-runtime.md`.
- `ai/hooks/pre-tool-guard.sh` permits interactive `"ask"` prompts in T3 Code only when `CLAUDE_CODE_ENTRYPOINT=t3-code` and `CLAUDE_CODE_SESSION_ATTENDED=1` (denying unattended and child sessions).
- `t3_thread_update` has no conditional/ETag rename and T3 Code pushes no manual-rename notification, so single-call cached updates can overwrite a manual user rename made between `t3_thread_read` checkpoints (re-read at major stage boundaries, compaction/resume, or rename errors).
- `ai/hooks/t3-progress-title-sync.sh` relies on `T3_ACP_MCP_NODE` and `T3CODE_THREAD_ID` (present on ACP-bridged providers such as Antigravity, whose T3 profiles live under `${T3CODE_HOME:-$HOME/.t3}/userdata/providers/antigravity/<profile>/config/hooks.json`); native Claude Code and Codex T3 sessions currently omit `T3_ACP_MCP_*` and rely on the lockstep skill rules directly.
