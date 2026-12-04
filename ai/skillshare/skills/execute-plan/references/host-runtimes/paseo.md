# Paseo host runtime adapter

Use this adapter when running inside Paseo (verified per capability under [Host runtime adapters](index.md)). Shared review policy lives in [Delegated review runtime](../../../code-review/references/external-runtime.md) and [Reviewer model and effort](../../../code-review/references/reviewer-settings.md); shared non-review delegation rules live in [Subagent roles and reasoning](../subagent-reasoning.md).

## 1. Orchestration & review delegation

### When to use native subagents vs. Paseo delegation

- Use the harness's native subagent controls for same-provider assignments — including internal reviews — when the current session's active model and effort already satisfy the applicable policy and no extra model/effort overrides, separate worktree, or background task are needed.
- Use Paseo delegation (`create_agent` via MCP, or the `paseo` CLI bridge when MCP orchestration tools are filtered) for external reviews, internal reviews whose model or effort must differ from or be explicitly verified against the session, cross-provider assignments, explicit model or effort overrides, worktree isolation, or background tasks.

### Tool transport & CLI bridge

1. **Load deferred tools first:** Some harnesses (such as Claude Code) defer `mcp__paseo__*` tools behind tool search. Load deferred Paseo MCP tools once before classifying MCP as absent or filtered.
2. **Prefer Paseo MCP when registered:** Use `list_providers`, `list_models`, `inspect_provider`, `create_workspace`, `create_agent`, `send_agent_prompt`, `list_agents`, `get_agent_status`, `get_agent_activity`, `list_pending_permissions`, `respond_to_permission`, `cancel_agent`, and `archive_agent`.
3. **CLI bridge when MCP orchestration tools are filtered:** Some provider harnesses (such as `better-paseo-antigravity` in Paseo v0.19.1) omit `create_agent`, `send_agent_prompt`, `create_workspace`, and `inspect_provider` from callable MCP tools even when schemas exist on disk. When `PASEO_AGENT_ID` is set and the `paseo` CLI can reach the daemon, use the full `paseo` CLI surface as the Paseo host bridge (not an ACP fallback):
   - Discovery: `paseo provider ls --json`, `paseo provider models <provider> --thinking --json`, `paseo workspace ls --json`
   - Workspace / worktree: `paseo workspace create` or `paseo run --new-workspace local|worktree ...`
   - Launch & follow-up: `paseo run --no-wait --json --provider <provider>/<model> --thinking <id> --mode <id> --label review-attempt=<marker> ...`, `paseo send <id> ...`
   - Wait, permissions & output: `paseo wait --timeout <sec> <id>`, `paseo permit ls --json`, `paseo permit allow|deny <agent> <req_id>`, `paseo inspect --json <id>`, `paseo logs --filter text <id>`
   - Reconciliation & cleanup: `paseo ls -a -g --label review-attempt=<marker> --json`, `paseo stop <id>`, `paseo archive <id>`
4. **Unreachable daemon or unsupported provider:** If the CLI bridge cannot reach the daemon (for example `DAEMON_STATE_READ_FAILED` or workspace-sandbox `EPERM` on `~/.paseo/`), classify Paseo as unavailable for pre-launch routing and fall back to [ACP fallback](acp-fallback.md) (or report blocked if an uncertain launch cannot be reconciled). Likewise route providers unconfigured, unavailable, or lacking a verified safe review mode in Paseo (such as `grok`) to [ACP fallback](acp-fallback.md). Provider API, capacity, and model errors remain same-round retries, not transport fallback.

### Discovery, provider identity & effort/mode mapping

1. Query `list_providers` (or `paseo provider ls --json`) and `list_models(provider)` (or `paseo provider models <provider> --thinking --json`) once per session and cache across rounds; refresh only after a launch/model error or provider change. Note transport field differences:
   - **MCP `list_providers` / `list_models`:** `enabled: true`, `status: "available"`, `modes: [{ id, ... }]`, `thinkingOptions: [{ id, label }]`, `legacy: true`.
   - **CLI `paseo provider ls --json` / `paseo provider models <provider> --thinking --json`:** `enabled: "Enabled"`, `status: "available"`, `defaultMode` (provider's `defaultModeId`, or the fallback placeholder `"default"` when unset — corroborate `"default"` against the provider's actual mode IDs before passing `--mode default`), `modes` (comma-joined display labels, not mode IDs — use MCP `list_providers` or `AvailableModes[].id` from `paseo inspect --json <id>` for mode IDs), `thinkingOptionIds: [...]` (omits `legacy`).
2. **Preserve selected provider identity first:**
   - For internal delegated reviews, target the current session's provider (read via `get_agent_status("$PASEO_AGENT_ID")` / `paseo inspect --json "$PASEO_AGENT_ID"`).
   - For an explicitly named provider or provider instance, constrain discovery to that provider.
   - When a logical provider's built-in integration is disabled and replaced by an enabled plugin for that same provider family (for example `better-paseo-antigravity` for Gemini when built-in `antigravity` is disabled), match only enabled, available integrations belonging to that provider family — never cross-match a `claude` review onto an Antigravity proxy that also advertises Claude models.
3. Filter to enabled, available providers whose models expose thinking options (`thinkingOptions` in MCP; `thinkingOptionIds` in CLI). Exclude `legacy: true` (preferring MCP `list_models` when callable so `legacy` status is preserved; if CLI-only output cannot distinguish legacy from current standard candidates of the same family, report the selection unverifiable rather than guessing) and orchestrator/router variants, preferring standard variants matching the requested model family. Do not let `list_profiles` defaults silently override `reviewer-settings.md` unless the user explicitly names a Paseo profile.
4. **Explicit effort & mode parameters:** Always pass effort via `settings.thinkingOptionId` (MCP) / `--thinking <id>` (CLI) and mode via `settings.modeId` (MCP) / `--mode <id>` (CLI). Never pass top-level `modeId` on `create_agent`.

### Safe-per-provider review modes & read-only enforcement

Inspect live modes via `list_providers` / `inspect_provider` and apply verified safe-per-provider modes for read-only reviews (never `full-access` or `bypassPermissions`):

- **`claude`:** `settings.modeId: "plan"` / `--mode plan`. Because Claude Code's `plan` mode prompts for a plan file, `ExitPlanMode`, and subagents, the review brief must explicitly require returning findings as the final text message with no plan file, no `ExitPlanMode`, and no subagents.
- **`codex`:** `settings.modeId: "auto"` / `--mode auto` by default (routing `on-request` approvals to the parent rather than Codex's auto-reviewer subagent; use `"auto-review"` only on explicit request, noting its auto-reviewer delegation limit). Codex exposes only `auto`, `auto-review`, and `full-access` and rejects unlisted read-only presets. Keep read-only scope enforced in the brief.
- **`better-paseo-antigravity` / `antigravity`:** `settings.modeId: "default"` / `--mode default` only when the effective Antigravity launch permission policy is confirmed to gate writes and mutating commands via ACP `session/request_permission` (ambient `allow` rules in Antigravity CLI permissions can approve writes before Paseo receives a prompt; `plan` is a planning-prompt mode without a verified read-only sandbox). If write-gating cannot be established, route to a verified read-only ACP route or report the review blocked (never use `full-access`).
- **Other providers:** Inspect live modes and select a verified read-only or parent-gated write-prompting mode; if none meets the read-only boundary, route to [ACP fallback](acp-fallback.md) or report blocked.

**Permission boundary (MCP & CLI):** Before approving any pending permission, match the owned `agentId` and `request.id` and inspect the **full request payload** (`input` / `detail` via `list_pending_permissions` when callable). Note that `paseo permit ls --json` omits request inputs and details (`description: "-"`), so never blindly approve an opaque CLI summary — if full inputs cannot be verified as an in-scope read-only operation, deny the request or report the review blocked. Approve only verified in-scope read-only requests via `respond_to_permission` or `paseo permit allow`. **Deny** every request from a read-only reviewer that raises mode (`ExitPlanMode`), writes/edits/deletes files, runs mutating commands, or makes unauthorized network/external calls. If a `plan`-mode reviewer delivers complete findings alongside a pending `ExitPlanMode` request, read the findings and deny/cancel the request rather than approving it.

**Pre/post target fingerprint:** Always capture the shared pre-launch target fingerprint (tracked git state plus content hashes of explicitly reviewed and in-scope untracked/ignored files such as `.local/`, per `code-review/SKILL.md` and `external-runtime.md`) before launch, and compare after review before accepting findings.

### Target-checkout binding, isolation & duplicate reconciliation

1. **Verify caller workspace before omitting `workspaceId`:** Confirm agent-scoped context (`PASEO_AGENT_ID` / `PASEO_WORKSPACE_ID`) and check that the caller workspace's `cwd` matches the requested repository root before omitting `workspaceId`. Note that an agent-scoped `paseo run` inherits `PASEO_WORKSPACE_ID` even if `--cwd` differs, while a top-level `create_agent` without `workspaceId` creates a new local workspace (and has no `paseo.parent-agent-id` label or `notifyOnFinish` callback).
2. **Bind the exact target checkout:**
   - For checkout-scoped reviews (dirty/untracked targets) when the target repository differs from the caller workspace: reuse an existing workspace whose `cwd` equals the target repository root, create a local workspace at that path (`create_workspace({ isolation: "local", path })` / `paseo run --new-workspace local --cwd <path>`), or pass explicit absolute target paths when staying in the caller workspace is explicitly intended and read access is verified — always checking the spawned agent's `cwd` immediately after launch.
   - For authorized isolated worktree reviews of a committed revision (`isolation: "worktree"` / `--new-workspace worktree`): pin the target `baseBranch` / `--base` ref and verify the checked-out commit (`HEAD`) in the new worktree before accepting findings.
3. **Unique launch marker & at-most-one live attempt:** Paseo has no idempotent launch key (unlike T3's `clientRequestId`). Stamp every launch with a unique attempt marker in `title` and `labels` (for example `--label review-attempt=<round>-<reviewer>-<attempt>`). If a launch response is lost or timed out:
   - First confirm the original launch request has settled (not still in flight).
   - Query the explicit destination with full visibility: via CLI use `paseo ls -a -g --label review-attempt=<marker> --json` (never bare `paseo ls --json`, which omits background/archived agents and other directories); via MCP use `list_agents` with destination `cwd`, `includeBackground: true`, `includeArchived: true`, and `sinceHours` covering the attempt window, verify the returned count did not hit the default 50-item cap, and confirm `workspaceId` via `get_agent_status` when workspaces share a checkout path (since compact `list_agents` rows omit `workspaceId`). Match by `paseo.parent-agent-id` (in agent-scoped sessions) plus destination workspace and unique marker.
   - If the original child is found, reattach to it rather than spawning a second agent.
   - Allow a replacement launch or ACP fallback **only** after confirming the prior launch is absent (with settled request and complete listing coverage) or stopped (`cancel_agent` / `paseo stop`). If request settlement, daemon coverage, or reachability cannot establish absence or termination, report the attempt blocked instead of spawning a duplicate.

### Immediate post-launch check, wait, output & cleanup

1. **Immediate post-launch verification:** Right after launch, inspect the raw snapshot via `get_agent_status(agentId)` when callable (`snapshot.{provider, model, cwd, currentModeId, effectiveThinkingOptionId}`), or `paseo inspect --json <id>` (`Provider`, `Model`, `Cwd`, `Mode`, `Thinking`) when only CLI is available. Because `paseo inspect --json` prints display `"default"` even when `currentModeId` is unset, an observed raw `currentModeId` from `get_agent_status` (or an equivalent runtime signal) is required to verify `"default"`; if unavailable for an ambiguous CLI `"default"` result, treat mode verification as blocked. On either a setting mismatch or blocked/unverifiable mode verification, immediately stop the owned child (`cancel_agent` / `paseo stop`), confirm it has stopped, and archive it (`archive_agent` / `paseo archive`) before reporting the block, trying another route, or replacing it under the same-round retry budget.
2. **Wait & permission loop:**
   - Over agent-scoped MCP (`PASEO_AGENT_ID` set): rely on `notifyOnFinish: true` (default) without tight polling; resolve verified in-scope read-only permission notifications via `respond_to_permission` (denying mode escalations and writes).
   - Over top-level (non-agent-scoped, no `PASEO_AGENT_ID`) MCP launches: callback registration requires a caller agent ID even though the schema accepts `notifyOnFinish`, so always use an explicit, permission-aware wait (and reconcile by destination workspace + unique attempt marker) rather than waiting on a callback.
   - Over CLI: run `paseo wait --timeout <sec> <id>` (in parallel background tasks for multi-reviewer panels). Because `paseo wait` returns immediately with `STATUS: permission` whenever a child requests approval, inspect the full payload (`list_pending_permissions` when callable; deny/block opaque requests), resolve each specific request with `paseo permit allow|deny`, and resume `paseo wait` on the same agent until `status` is `idle` (or terminal error).
3. **Complete output retrieval:** Never treat `paseo wait`'s short activity tail as the complete review. Retrieve the full final response via `get_agent_activity` / `paseo logs --filter text <id>`, verify the post-review target fingerprint, and then assess findings.
4. **Cleanup:** Keep completed review subagents visible in the subagents track during the session for inspection. Stop and archive (`archive_agent` / `paseo archive`) only failed, cancelled, or misconfigured replacement children.

## 2. Static HTML & browser visual verification

- **Static HTML / mockups:** Paseo has no headless HTML-to-PNG self-inspection tool (its Progress panel renders HTML for users, not agent PNG capture). Use an isolated browser/screenshot tool such as Playwright CLI.
- **Unasked web UI / CSS / JS motion self-verification:** Use Playwright CLI (screenshots, state-transition captures, or video) without opening unasked tabs in a user-visible browser.
- **Requested browser tasks:** When Paseo's optional `browser_*` MCP tools (`daemon.tools.groups.browser`: `browser_list_tabs`, `browser_new_tab`, `browser_close_tab`, `browser_resize`, `browser_snapshot`, `browser_screenshot`, `browser_logs`, `browser_click`, etc.) are enabled, prefer them for requested browser tasks (closing tabs you opened for verification when done). Paseo's Shared Browser maintains a per-workspace private browser profile separate from personal browser profiles; ask the user to sign in there rather than an automation browser and never restart or close a signed-in browser. When `browser_*` tools are disabled/unavailable, or when traces, Lighthouse, request interception, full headers, or explicit tool preference apply, fall back to `chrome-devtools` or Playwright.

## 3. Session fork & handoff

- **Parallel track (session fork):** Paseo has no agent-callable thread-fork MCP tool; conversation forking is the user-invoked `/side` command in Paseo's composer. Recommend `/side` when the user wants an inline forked side chat, or spawn a fresh subagent / write a durable handoff file.
- **Durable state packet vs. `paseo-handoff`:** Custom `handoff` writes a portable `.local/YYMMDD-handoff-<topic>.md` state packet (required for `execute-plan` / `ship-plan` resume validation and cross-IDE continuity). Paseo's built-in `paseo-handoff` skill launches a live zero-context subagent via `create_agent`. Keep both distinct and complementary.
- **Resume syntax:** Use the active provider's invocation syntax (`/<skill>` in Claude/Antigravity, `$<skill>` in Codex).

## 4. Scheduled tasks

- Recurring draft-only routines run via Paseo `create_schedule` (MCP) or `paseo schedule create` (CLI), or `create_heartbeat` / `paseo heartbeat create` for same-session checks.
- **Required flags for draft-only local-time schedules:**
  - Always pass an explicit local IANA `timezone` / `--timezone` (for example `Australia/Melbourne` or `America/New_York`) because Paseo defaults cron schedules to `UTC`.
  - Pass `archiveOnFinish: false` / `--no-archive-on-finish` when the user needs to inspect the run's workspace or draft output afterward (Paseo defaults to archiving finished runs).

## 5. Known limits

- **Hook interactivity (`ai/hooks/pre-tool-guard.sh`):** Observed Paseo environment variables include `PASEO_AGENT_ID`, `PASEO_AGENT_CWD`, `PASEO_WORKSPACE_ID`, `PASEO_CLI`, and `PASEO_HOME` (and Paseo-spawned Claude child sessions additionally showed `CLAUDE_CODE_ENTRYPOINT=sdk-cli`, `CLAUDE_CODE_CHILD_SESSION=1`, and `CLAUDE_CODE_SESSION_ATTENDED=0`). `@getpaseo/server` (`agentIdentityEnv`) injects `PASEO_AGENT_ID`/`PASEO_AGENT_CWD`/`PASEO_WORKSPACE_ID` across agent types without a Paseo-owned attended-session env marker, and attended top-level and scheduled Claude runtimes have not been measured live. `can_prompt_interactively` in `ai/hooks/pre-tool-guard.sh` therefore fails closed (`deny`) whenever `PASEO_AGENT_ID` is set (checked before `CLAUDE_CODE_ENTRYPOINT == "cli"`). Run guarded commands (such as database restores/drops) directly in a local terminal unless a verified attended-session marker is later established.
- **MCP filtering in `better-paseo-antigravity`:** Some Paseo MCP orchestration tools are omitted from Antigravity's callable list in Paseo v0.19.1; use the `paseo` CLI bridge when reachable, and note that `paseo wait` requires parallel background tasks for multi-reviewer panels.
- **Unconfigured providers:** Providers not configured in Paseo (such as `grok`) route to [ACP fallback](acp-fallback.md).
