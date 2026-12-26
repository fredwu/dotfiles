# Host runtime adapters

Single source of truth for IDE-specific tools, parameters, and transport mechanics. Custom skills and shared policies (`ai/shared/`) express rules in capability terms and route here for host-specific details.

Load only the adapter that matches the active host for the capability you need.

## Detect per capability

Resolve support and fallback **independently per requested capability** (orchestration, browser/HTML/device preview, session fork/handoff, schedules, PR/CI watch, secrets, thread title sync). A visible tool for one capability (such as a browser preview tool) does not prove another capability (such as orchestration) is available.

Before classifying a host orchestrator as absent or unavailable:

1. For MCP-backed hosts, check listed tools and load/probe deferred MCP tools once where the harness defers tools (for example via tool search or a capabilities probe). For CLI-native hosts (or when MCP orchestration tools remain hidden or filtered), run the matching adapter's CLI/bridge reachability check and verify caller, daemon/runtime, and target reachability.
2. If no host orchestrator can reach, run, and satisfy the required review/safety constraints for the requested provider, use native harness subagent controls (for eligible same-provider work) or [ACP fallback](acp-fallback.md) (for cross-provider reviews). Do not substitute providers.

## Adapter matrix

| Host | Detection signals | Orchestration | Static HTML / Browser | Fork / Handoff | Schedules | Thread title | Adapter |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **T3 Code** | `orchestrator_capabilities` / `delegate_task` (or T3 host bridge), `html_preview` / `preview_*` / `device_*`, `t3_thread_transfer` / `t3_thread_update` | `delegate_task` + `orchestrator_capabilities` + `task_cancel` | `html_preview` (headless PNG), `html_preview` + `html_render` (inline mockup/visual display; plus wide PNG if >728px); `preview_*` / `preview_recording_*` (`default` / `incognito`, in-host default for browser-requiring tasks & requested browser work); `device_*` panel → bound `agent-device`; headless Playwright for unasked local edit checks | `t3_thread_transfer` (`action: "fork"`) | `schedule_task` (`bindToCurrentThread: false`, `enabled: false`) / `/schedule`; PR/CI `pull_request_*` & `watch_pull_request`; `request_secret` | `t3_thread_update` (`action: "rename"`) | [t3-code.md](t3-code.md) |
| **Paseo** | `mcp__paseo__*` / `mcp_paseo_*` (after loading deferred tools), or `PASEO_AGENT_ID` + reachable `paseo` CLI | `create_agent` + `list_providers`/`list_models` (or `paseo` CLI bridge) | Headless Playwright for static HTML self-inspection / unasked local edit checks; optional Progress plugin deliverable preview (or local PNG/file links) for user-facing mockup display; optional `browser_*` when enabled for browser-requiring tasks & requested browser work | User `/side` (no agent fork tool); durable state packet vs. `paseo-handoff` | `create_schedule` / `paseo schedule create` (explicit local `timezone` + `archiveOnFinish: false`); PR watch `subscribe_change_request` | None | [paseo.md](paseo.md) |
| **Orca** | `ORCA_CLI_COMMAND`, `ORCA_STRUCTURED_SESSION=1`, or `ORCA_TERMINAL_HANDLE` + reachable `orca status --environment local --json` | `orca orchestration worker-start --environment local` + `agent installed`/`agent models` (`--environment local`, CLI-native, async wake) | Headless Playwright for static HTML self-inspection / unasked local edit checks; `orca-chat-visuals` (chat scratch folder + `::orca-visual`) for user-facing mockup/visual display; `orca` embedded browser CLI (`default` / named `--profile`) for browser-requiring tasks & requested browser work | UI-only fork (no agent fork CLI); durable state packet vs. `orca-cli` full handoff | `orca automations create --environment local` (`--precheck`, host local clock or explicit `--timezone`) | None | [orca.md](orca.md) |
| **No host orchestrator / Fallback** | No active host supports the requested capability or provider | Native harness subagents; [ACP fallback](acp-fallback.md) for cross-provider reviews | Local HTML + headless Playwright CLI first per `AGENTS.md` (PNG screenshots or local file paths for user-facing mockup display); external/headed browsers only under `AGENTS.md` conditions | Harness fork control or `.local/YYMMDD-handoff-*.md` | Host cron / scheduler | None | [acp-fallback.md](acp-fallback.md) |

## Adding a new IDE

To add another agent IDE later without editing custom `SKILL.md` files:

1. Add `<ide>.md` in this directory covering the capability slots: orchestration & review delegation, static HTML, browser & device verification (when supported), session fork & handoff, scheduled tasks, PR/CI watch (when supported), secret prompts (when supported), thread title sync (when supported), and known limits.
2. Add one row to the adapter matrix above.
3. If Claude Code runs inside that IDE with `ai/hooks/pre-tool-guard.sh`, verify its interactive vs. child/scheduled environment variables before updating `can_prompt_interactively` and `ai/hooks/test_pre_tool_guard.sh`.
