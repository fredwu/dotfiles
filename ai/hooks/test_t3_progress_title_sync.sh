#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
HOOK="$ROOT/t3-progress-title-sync.sh"

python3 - "$HOOK" <<'PY'
import json
import os
import stat
import subprocess
import sys
import tempfile
import time

HOOK = sys.argv[1]
passed = 0
failed = 0


def make_mock_node(tmpdir: str, thread_state: dict, delay_sec: float = 0.0, fail_mode: str = ""):
    log_path = os.path.join(tmpdir, "mcp_calls.jsonl")
    script_path = os.path.join(tmpdir, "mock_node.sh")
    state_path = os.path.join(tmpdir, "thread_state.json")
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(thread_state, f)
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(
            f"""#!/usr/bin/env python3
import json, os, sys, time
if {delay_sec!r} > 0:
    time.sleep({delay_sec!r})
if {fail_mode!r} == "crash":
    sys.stderr.write("boom\\n")
    sys.exit(1)
if {fail_mode!r} == "badjson":
    sys.stdout.write("not-json\\n")
    sys.exit(0)
args = sys.argv[1:]
# Strip optional entrypoint path before 'acp-mcp-call'
idx = args.index("acp-mcp-call")
tool = args[idx + 1]
params = json.loads(args[idx + 2])
with open({log_path!r}, "a", encoding="utf-8") as lf:
    lf.write(json.dumps({{"tool": tool, "params": params, "as_node": os.environ.get("ELECTRON_RUN_AS_NODE")}}) + "\\n")
with open({state_path!r}, "r", encoding="utf-8") as sf:
    thread = json.load(sf)
if tool == "t3_thread_read":
    sys.stdout.write(json.dumps({{"content": [], "structuredContent": {{"thread": thread}}}}))
elif tool == "t3_thread_update":
    thread["title"] = params["title"]
    with open({state_path!r}, "w", encoding="utf-8") as sf:
        json.dump(thread, sf)
    sys.stdout.write(json.dumps({{"content": [], "structuredContent": {{"title": thread["title"]}}}}))
"""
        )
    os.chmod(script_path, stat.S_IRWXU)
    return script_path, log_path, state_path


def read_calls(log_path: str):
    if not os.path.exists(log_path):
        return []
    with open(log_path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def run_hook(harness: str, payload: dict, env_extra: dict):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    env.update(env_extra)
    proc = subprocess.run(
        [HOOK, "--harness", harness],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
        timeout=10,
    )
    return proc


def check(name: str, cond: bool, detail: str = ""):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS: {name}")
    else:
        failed += 1
        print(f"FAIL: {name}" + (f" ({detail})" if detail else ""))


def write_agy_transcript(tmpdir: str, entries: list, full_entries=None):
    tpath = os.path.join(tmpdir, "transcript.jsonl")
    with open(tpath, "w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e) + "\n")
    if full_entries is not None:
        fpath = os.path.join(tmpdir, "transcript_full.jsonl")
        with open(fpath, "w", encoding="utf-8") as f:
            for e in full_entries:
                f.write(json.dumps(e) + "\n")
    return tpath


# 1. Antigravity standalone marker updates stale [52%] -> [65%]
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t1", "title": "[52%] Opening and closing workflows", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "USER_INPUT", "content": "$ship-plan"},
        {"step_index": 2, "type": "PLANNER_RESPONSE", "content": "\n\nPhase 4/5: Legacy Form Purge, Seed Re-Homing & Dead `form_facts` Removal · ~65% overall\n\nRunning `./scripts/verify changed`."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node, "ANTIGRAVITY_CONVERSATION_ID": "c1", "ANTIGRAVITY_ROOT_CONVERSATION_ID": "c1",
    })
    calls = read_calls(log)
    check(
        "antigravity standalone sync 52% -> 65%",
        r.returncode == 0
        and r.stdout.strip() == '{"decision":""}'
        and len(calls) == 2
        and calls[0]["as_node"] == "1"
        and calls[1]["tool"] == "t3_thread_update"
        and calls[1]["params"] == {"action": "rename", "threadId": "t1", "title": "[65%] Opening and closing workflows"},
        f"rc={r.returncode} out={r.stdout!r} calls={calls}",
    )

# 2. Already in lockstep -> reads once, zero t3_thread_update calls
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t1", "title": "[65%] Opening and closing workflows", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Phase 4/5: Legacy Form Purge · ~65% overall\n\nWaiting on verify."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("already synced skips rename", r.returncode == 0 and len(calls) == 1 and calls[0]["tool"] == "t3_thread_read", f"calls={calls}")

# 3. Inline marker fallback works when thread already has [N%] prefix (replays pos=382..689 pattern)
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t1", "title": "[10%] Opening and closing workflows", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Running `./scripts/verify changed` for Phase 1/5 (`Platform Primitives, Schema & Opening/Closing Domain Engine · ~20% overall`) after fixing tests."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check(
        "inline marker syncs already-prefixed thread",
        len(calls) == 2 and calls[1]["params"]["title"] == "[20%] Opening and closing workflows",
        f"calls={calls}",
    )

# 4. Inline mention on non-prefixed chat thread MUST NOT rename (no false positives)
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t2", "title": "Thread progress reporting consistency", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "In the other thread, the message said Phase 4/5 (`Legacy Form Purge · ~65% overall`) while the title stayed stuck."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t2", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("inline mention on non-plan thread does not rename", len(calls) == 1, f"calls={calls}")

# 5. Fenced code block & blockquote markers ignored completely (zero MCP calls)
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t2", "title": "[50%] Something", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Example:\n```text\nPhase 4/5: Demo · ~65% overall\n```\n> Phase 4/5: Quoted · ~70% overall\n"},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t2", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("fenced code block and blockquote ignored", len(calls) == 0, f"calls={calls}")

# 6. Delegated child thread (parentThreadId != null) never renamed
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "child1", "title": "Plan Review R1", "titleRegeneration": None, "parentThreadId": "parent1"})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Plan review: codex · ~4% overall\n\nNo findings."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "child1", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("delegated child thread skipped", len(calls) == 1, f"calls={calls}")

# 7. Native Antigravity subagent skipped in fast-path (zero MCP calls)
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t1", "title": "Main", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Phase 1/3: Subagent · ~30% overall"},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node, "ANTIGRAVITY_CONVERSATION_ID": "sub1", "ANTIGRAVITY_ROOT_CONVERSATION_ID": "root1",
    })
    calls = read_calls(log)
    check("native subagent skipped before MCP", r.stdout.strip() == '{"decision":""}' and len(calls) == 0, f"calls={calls}")

# 8. Active titleRegeneration or "New thread" placeholder not locked
for label, tstate in [
    ("titleRegeneration active", {"threadId": "t1", "title": "Opening", "titleRegeneration": {"status": "running"}, "parentThreadId": None}),
    ("New thread placeholder", {"threadId": "t1", "title": "New thread", "titleRegeneration": None, "parentThreadId": None}),
]:
    with tempfile.TemporaryDirectory() as td:
        node, log, _ = make_mock_node(td, tstate)
        tpath = write_agy_transcript(td, [
            {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Plan preparation · ~4% overall"},
        ])
        r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
            "T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node,
        })
        calls = read_calls(log)
        check(f"{label} skipped", len(calls) == 1, f"calls={calls}")

# 9. Preserves manual user rename of base title and handles 100% completion
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t1", "title": "Custom user title", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Final-pass · 100% overall\n\nAll checks green."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check(
        "preserves user base title on 100% completion",
        len(calls) == 2 and calls[1]["params"]["title"] == "[100%] Custom user title",
        f"calls={calls}",
    )

# 10. USER_CANCELED skipped; tool-only PLANNER_RESPONSE does not read older turn's marker
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t1", "title": "[50%] Task", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Phase 4/5: Old · ~60% overall"},
        {"step_index": 2, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file"}]},
    ])
    r1 = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node,
    })
    r2 = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "USER_CANCELED", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("tool-only step and USER_CANCELED do not sync stale marker", r1.returncode == 0 and r2.returncode == 0 and len(calls) == 0, f"calls={calls}")

# 11. Truncated transcript content falls back to transcript_full.jsonl
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t1", "title": "[40%] Workflows", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(
        td,
        [{"step_index": 99, "type": "PLANNER_RESPONSE", "content": "Long prefix truncated...", "truncated_fields": ["content"]}],
        full_entries=[{"step_index": 99, "type": "PLANNER_RESPONSE", "content": "Long prefix...\n\nPhase 3/5: Kiosk · ~50% overall"}],
    )
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("truncated_fields falls back to transcript_full.jsonl", len(calls) == 2 and calls[1]["params"]["title"] == "[50%] Workflows", f"calls={calls}")

# 12. Claude & Codex payloads using last_assistant_message
for harness in ("claude", "codex"):
    with tempfile.TemporaryDirectory() as td:
        node, log, _ = make_mock_node(td, {"threadId": "t3", "title": "[25%] Refactor", "titleRegeneration": None, "parentThreadId": None})
        r = run_hook(harness, {"hook_event_name": "Stop", "last_assistant_message": "Phase 2/4: Core refactor · ~45% overall\n\nRunning tests."}, {
            "T3CODE_THREAD_ID": "t3", "T3_ACP_MCP_NODE": node,
        })
        calls = read_calls(log)
        check(
            f"{harness} Stop payload syncs title",
            r.returncode == 0 and r.stdout.strip() == "{}" and len(calls) == 2 and calls[1]["params"]["title"] == "[45%] Refactor",
            f"out={r.stdout!r} calls={calls}",
        )

# 13. Missing T3 env vars -> fast-path no-op
r = run_hook("antigravity", {"hookEventName": "Stop"}, {})
check("no T3 env fast-path antigravity", r.returncode == 0 and r.stdout.strip() == '{"decision":""}', f"out={r.stdout!r}")
r = run_hook("claude", {"hook_event_name": "Stop"}, {})
check("no T3 env fast-path claude", r.returncode == 0 and r.stdout.strip() == "{}", f"out={r.stdout!r}")

# 14. Fail-open on MCP crash, bad JSON, and timeout
for mode, extra in [("crash", {}), ("badjson", {}), ("", {"T3_PROGRESS_TITLE_SYNC_TIMEOUT_SEC": "0.5"})]:
    with tempfile.TemporaryDirectory() as td:
        delay = 1.5 if mode == "" else 0.0
        node, _, _ = make_mock_node(td, {"threadId": "t1", "title": "[10%] X", "titleRegeneration": None, "parentThreadId": None}, delay_sec=delay, fail_mode=mode)
        tpath = write_agy_transcript(td, [{"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Phase 2/3: Next · ~40% overall"}])
        env = {"T3CODE_THREAD_ID": "t1", "T3_ACP_MCP_NODE": node}
        env.update(extra)
        r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, env)
        check(f"fail-open on {mode or 'timeout'}", r.returncode == 0 and r.stdout.strip() == '{"decision":""}', f"rc={r.returncode} out={r.stdout!r}")

# 15. Backtick-wrapped standalone example on unprefixed thread does NOT rename
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t4", "title": "Edit progress docs", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "`Phase 1/3 complete; starting Phase 2/3: Import validation · ~25% overall`"},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t4", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("backticked standalone example on unprefixed thread does not rename", r.returncode == 0 and len(calls) <= 1, f"calls={calls}")

# 16. Interior bare example line on unprefixed thread does NOT rename
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t5", "title": "Discuss formatting", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Here is an example format:\nPhase 2/3: Demo · ~60% overall\nLet me know if you prefer that."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t5", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("interior standalone example on unprefixed thread does not rename", r.returncode == 0 and len(calls) == 1, f"calls={calls}")

# 17. Follow-up discussion on completed [100%] thread with Tier-2 mention does NOT regress
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t6", "title": "[100%] Opening and closing workflows", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Looking back, Phase 2/4 (Core refactor · ~45% overall) drifted because of background yields."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t6", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("[100%] follow-up discussion does not regress on Tier-2 match", r.returncode == 0 and len(calls) == 1, f"calls={calls}")

# 18. New plan explicitly starting on a [100%] thread with Tier-1 first-line marker updates
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t6", "title": "[100%] Opening and closing workflows", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Plan preparation · ~4% overall\n\nStarting follow-up plan."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t6", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("[100%] thread accepts explicit Tier-1 edge marker for new plan", len(calls) == 2 and calls[1]["params"]["title"] == "[4%] Opening and closing workflows", f"calls={calls}")

# 19. ReDoS / long whitespace resilience finishes well below 1s
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t7", "title": "Normal thread", "titleRegeneration": None, "parentThreadId": None})
    evil = "Plan preparation" + (" " * 20000) + " · invalid\nPhase 1/5" + (" " * 20000) + " · ~50% overall"
    tpath = write_agy_transcript(td, [{"step_index": 1, "type": "PLANNER_RESPONSE", "content": evil}])
    t0 = time.monotonic()
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t7", "T3_ACP_MCP_NODE": node,
    })
    elapsed = time.monotonic() - t0
    check("adversarial whitespace completes fast without ReDoS", r.returncode == 0 and r.stdout.strip() == '{"decision":""}' and elapsed < 1.0, f"elapsed={elapsed:.3f}s")

# 20. Shared deadline across read + update (0.60s per call under 0.95s total budget:
# read succeeds, update cannot get a fresh 0.95s budget so total stays bounded and title stays unchanged)
with tempfile.TemporaryDirectory() as td:
    node, log, state_path = make_mock_node(td, {"threadId": "t8", "title": "[10%] Budget test", "titleRegeneration": None, "parentThreadId": None}, delay_sec=0.60)
    tpath = write_agy_transcript(td, [{"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Phase 2/3: Next · ~40% overall"}])
    t0 = time.monotonic()
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t8", "T3_ACP_MCP_NODE": node, "T3_PROGRESS_TITLE_SYNC_TIMEOUT_SEC": "0.95",
    })
    elapsed = time.monotonic() - t0
    calls = read_calls(log)
    with open(state_path, "r", encoding="utf-8") as sf:
        final_title = json.load(sf)["title"]
    check(
        "shared deadline bounds read + update within single budget",
        r.returncode == 0
        and r.stdout.strip() == '{"decision":""}'
        and len(calls) == 1
        and calls[0]["tool"] == "t3_thread_read"
        and final_title == "[10%] Budget test"
        and elapsed < 1.25,
        f"elapsed={elapsed:.3f}s calls={calls} title={final_title!r}",
    )

# 21. Truncated content prefers transcript_full.jsonl even if compact prefix has an inline mention
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t9", "title": "[40%] Workflows", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(
        td,
        [{"step_index": 101, "type": "PLANNER_RESPONSE", "content": "Earlier Phase 2/5 (Old · ~30% overall) notes...", "truncated_fields": ["content"]}],
        full_entries=[{"step_index": 101, "type": "PLANNER_RESPONSE", "content": "Earlier Phase 2/5 (Old · ~30% overall) notes...\n\nPhase 4/5: Legacy purge · ~65% overall"}],
    )
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t9", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check(
        "truncated content prefers full transcript over earlier inline mention",
        len(calls) == 2 and calls[1]["params"]["title"] == "[65%] Workflows",
        f"calls={calls}",
    )

# 22. Truncated content without recoverable full transcript (including missing step_index)
# never treats the cut ending as a Tier-1 edge
for label, entry in [
    ("missing full transcript", {"step_index": 102, "type": "PLANNER_RESPONSE", "content": "Here is an example:\nPhase 2/3: Cut at truncation boundary · ~60% overall", "truncated_fields": ["content"]}),
    ("missing step_index", {"type": "PLANNER_RESPONSE", "content": "Here is an example:\nPhase 2/3: Cut at truncation boundary · ~60% overall", "truncated_fields": ["content"]}),
]:
    with tempfile.TemporaryDirectory() as td:
        node, log, _ = make_mock_node(td, {"threadId": "t10", "title": "Non-plan discussion", "titleRegeneration": None, "parentThreadId": None})
        tpath = write_agy_transcript(td, [entry])
        r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
            "T3CODE_THREAD_ID": "t10", "T3_ACP_MCP_NODE": node,
        })
        calls = read_calls(log)
        check(
            f"truncated ending ({label}) cannot create initial prefix",
            r.returncode == 0 and len(calls) == 1,
            f"calls={calls}",
        )

# 23. Markdown heading Tier-1 line works on unprefixed thread; bulleted prose does not
with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t11", "title": "Feature work", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "## Phase 1/3: Setup · ~15% overall\n\nStarting work."},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t11", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("heading-formatted Tier-1 line creates initial prefix", len(calls) == 2 and calls[1]["params"]["title"] == "[15%] Feature work", f"calls={calls}")

with tempfile.TemporaryDirectory() as td:
    node, log, _ = make_mock_node(td, {"threadId": "t12", "title": "Notes thread", "titleRegeneration": None, "parentThreadId": None})
    tpath = write_agy_transcript(td, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "- Phase 1/3: Example bullet · ~15% overall"},
    ])
    r = run_hook("antigravity", {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": tpath}, {
        "T3CODE_THREAD_ID": "t12", "T3_ACP_MCP_NODE": node,
    })
    calls = read_calls(log)
    check("bulleted example line does not create initial prefix", r.returncode == 0 and len(calls) == 1, f"calls={calls}")

print(f"\nSummary: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
PY
