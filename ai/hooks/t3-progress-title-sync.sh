#!/bin/sh
# Self-healing Stop hook for T3 Code thread title `[P%] <base title>` sync.
# Keeps the current top-level T3 Code thread title aligned with the canonical
# plan-progress marker emitted in the turn's final assistant message.
#
# Fail-open by design: always emits valid harness JSON and exits 0 so it never
# blocks or interrupts agent execution.

set -u

HARNESS="claude"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --harness)
      shift
      if [ "$#" -gt 0 ]; then
        HARNESS="$1"
        shift
      fi
      ;;
    *)
      shift
      ;;
  esac
done

_emit_allow() {
  if [ "$HARNESS" = "antigravity" ]; then
    printf '%s\n' '{"decision":""}'
  else
    printf '%s\n' '{}'
  fi
}

_drain_stdin() {
  if [ ! -t 0 ]; then
    { command -p cat 2>/dev/null || cat; } >/dev/null 2>&1 || :
  fi
}

# Zero-Python/Node fast path when disabled, outside a T3 Code ACP-bridged
# session, or inside a native Antigravity subagent.
if [ "${T3_PROGRESS_TITLE_SYNC_DISABLE:-0}" = "1" ] \
  || [ -z "${T3CODE_THREAD_ID:-}" ] \
  || [ -z "${T3_ACP_MCP_NODE:-}" ]; then
  _drain_stdin
  _emit_allow
  exit 0
fi

if [ -n "${ANTIGRAVITY_CONVERSATION_ID:-}" ] \
  && [ -n "${ANTIGRAVITY_ROOT_CONVERSATION_ID:-}" ] \
  && [ "${ANTIGRAVITY_CONVERSATION_ID}" != "${ANTIGRAVITY_ROOT_CONVERSATION_ID}" ]; then
  _drain_stdin
  _emit_allow
  exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
  _drain_stdin
  _emit_allow
  exit 0
fi

python3 - "$HARNESS" 3<&0 <<'PY' || { _emit_allow; exit 0; }
import json
import os
import re
import subprocess
import sys
import time

HARNESS = sys.argv[1] if len(sys.argv) > 1 else "claude"

FENCE_RE = re.compile(r"^\s*(```|~~~)")
TITLE_PREFIX_RE = re.compile(r"^\[(\d{1,3})%\]\s*(.*)$")

# Bounded, non-backtracking label and percentage patterns (evaluated after
# partitioning on `·`, never with overlapping wildcard/whitespace quantifiers).
TIER1_LABEL_RE = re.compile(
    r"^(?:"
    r"Plan preparation(?:\b.*)?$"
    r"|Plan review:\s*\S.*$"
    r"|Plan final-pass(?:\b.*)?$"
    r"|Phase\s+\d+/\d+(?:[^a-zA-Z0-9].*)?$"
    r"|Review:\s*\S.*$"
    r"|Final-pass(?:\b.*)?$"
    r")"
)
TIER1_PCT_RE = re.compile(r"^~?(\d{1,3})%\s+overall(?:\s*[.)]*)?$")

INLINE_LABEL_RE = re.compile(
    r"(?:Plan preparation|Plan review:|Plan final-pass|Phase\s+\d+/\d+|Review:|Final-pass)"
)
INLINE_PCT_RE = re.compile(r"^\s*~?(\d{1,3})%\s+overall\b")

MAX_STANDALONE_LINE_LEN = 400
MAX_INLINE_LOOKBACK = 220
MAX_INLINE_LOOKAHEAD = 36


def emit_allow() -> None:
    if HARNESS == "antigravity":
        sys.stdout.write('{"decision":""}\n')
    else:
        sys.stdout.write("{}\n")
    sys.stdout.flush()


HEADING_PREFIX_RE = re.compile(r"^#{1,6}\s+")


def strip_emphasis_wrappers(line: str) -> str:
    """Strip optional heading prefix and outer bold/italic wrappers; never strip backticks."""
    s = line.strip()
    s = HEADING_PREFIX_RE.sub("", s, count=1).strip()
    changed = True
    while changed and len(s) >= 2:
        changed = False
        for wrap in ("**", "__", "*"):
            if s.startswith(wrap) and s.endswith(wrap) and len(s) > 2 * len(wrap):
                s = s[len(wrap) : -len(wrap)].strip()
                changed = True
                break
    return s


def match_standalone_marker(line: str):
    """Return int pct if `line` is a bare/emphasized standalone progress line."""
    if len(line) > MAX_STANDALONE_LINE_LEN or "·" not in line or "overall" not in line:
        return None
    cleaned = strip_emphasis_wrappers(line)
    if not cleaned or cleaned.startswith("`") or cleaned.endswith("`"):
        return None
    left, sep, right = cleaned.rpartition("·")
    if not sep:
        return None
    m_pct = TIER1_PCT_RE.match(right.strip())
    if not m_pct:
        return None
    if not TIER1_LABEL_RE.match(left.strip()):
        return None
    pct = int(m_pct.group(1))
    return pct if 0 <= pct <= 100 else None


def find_inline_markers(line: str):
    """Yield int pcts for inline progress markers on `line` in bounded O(N) time."""
    if "·" not in line or "overall" not in line:
        return
    start = 0
    while True:
        idx = line.find("·", start)
        if idx < 0:
            break
        start = idx + 1
        after = line[idx + 1 : idx + 1 + MAX_INLINE_LOOKAHEAD]
        m_pct = INLINE_PCT_RE.match(after)
        if not m_pct:
            continue
        before = line[max(0, idx - MAX_INLINE_LOOKBACK) : idx]
        if not INLINE_LABEL_RE.search(before):
            continue
        pct = int(m_pct.group(1))
        if 0 <= pct <= 100:
            yield pct


def extract_progress(text: str, allow_end_edge: bool = True):
    """Return (pct: int, tier: int) or (None, None) from assistant text.

    Tier 1: standalone progress line on the first or (when untruncated) last
    non-empty line of the message (safe to create an initial `[P%] ` prefix).
    Tier 2: standalone marker on an interior line, or inline marker (only used
    on threads that already have a `[N%] ` prefix with N < 100).
    """
    if not text or "overall" not in text or "·" not in text:
        return None, None

    in_fence = None
    visible_lines = []
    for raw_line in text.splitlines():
        fm = FENCE_RE.match(raw_line)
        if fm:
            marker = fm.group(1)
            if in_fence is None:
                in_fence = marker
            elif in_fence == marker:
                in_fence = None
            continue
        if in_fence is not None:
            continue
        if raw_line.lstrip().startswith(">"):
            continue
        if raw_line.strip():
            visible_lines.append(raw_line)

    if not visible_lines:
        return None, None

    # Tier 1: check first and (unless truncated) last non-empty visible lines.
    tier1_pct = None
    edge_indices = [0]
    if allow_end_edge and len(visible_lines) > 1:
        edge_indices.append(len(visible_lines) - 1)
    for idx in edge_indices:
        pct = match_standalone_marker(visible_lines[idx])
        if pct is not None:
            tier1_pct = pct
    if tier1_pct is not None:
        return tier1_pct, 1

    # Tier 2: interior standalone line or inline marker (only for already-prefixed active plans).
    tier2_pct = None
    for raw_line in visible_lines:
        pct = match_standalone_marker(raw_line)
        if pct is not None:
            tier2_pct = pct
            continue
        for inline_pct in find_inline_markers(raw_line):
            tier2_pct = inline_pct

    if tier2_pct is not None:
        return tier2_pct, 2
    return None, None


def read_tail_lines(path: str, max_bytes: int = 524288):
    if not path or not os.path.isfile(path):
        return []
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
            data = f.read()
            nl = data.find(b"\n")
            if nl >= 0:
                data = data[nl + 1 :]
        else:
            data = f.read()
    return data.decode("utf-8", errors="replace").splitlines()


def lookup_full_transcript_content(transcript_path: str, step_index: int):
    full_path = os.path.join(os.path.dirname(transcript_path), "transcript_full.jsonl")
    if not os.path.isfile(full_path):
        return None
    for line in reversed(read_tail_lines(full_path, max_bytes=2097152)):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if obj.get("step_index") == step_index and isinstance(obj.get("content"), str):
            return obj["content"]
    return None


def extract_antigravity_message(payload: dict):
    reason = payload.get("terminationReason")
    if reason and reason != "NO_TOOL_CALL":
        return None, None, False

    tpath = payload.get("transcriptPath")
    if not isinstance(tpath, str) or not tpath:
        return None, None, False

    for line in reversed(read_tail_lines(tpath)):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        typ = obj.get("type")
        if typ == "USER_INPUT":
            return None, None, False
        if typ == "PLANNER_RESPONSE":
            content = obj.get("content")
            if isinstance(content, str) and content.strip():
                truncated = obj.get("truncated_fields")
                is_truncated = isinstance(truncated, list) and "content" in truncated
                step_idx = obj.get("step_index")
                full_lookup = None
                if is_truncated and isinstance(step_idx, int) and not isinstance(step_idx, bool):
                    full_lookup = (tpath, step_idx)
                return content, full_lookup, is_truncated
            # Stop at a tool-only model step so we never read an older turn's text.
            return None, None, False
    return None, None, False


def extract_generic_message(payload: dict):
    msg = payload.get("last_assistant_message")
    if isinstance(msg, str) and msg.strip():
        return msg

    tpath = payload.get("transcript_path") or payload.get("transcriptPath")
    if not isinstance(tpath, str) or not tpath:
        return None

    for line in reversed(read_tail_lines(tpath)):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        role = obj.get("role") or (obj.get("message") or {}).get("role")
        if role == "user":
            return None
        if role == "assistant":
            content = obj.get("content")
            if content is None and isinstance(obj.get("message"), dict):
                content = obj["message"].get("content")
            if isinstance(content, str) and content.strip():
                return content
            if isinstance(content, list):
                parts = []
                for part in content:
                    if isinstance(part, dict) and part.get("type") in ("text", "output_text"):
                        txt = part.get("text")
                        if isinstance(txt, str):
                            parts.append(txt)
                joined = "\n".join(parts).strip()
                if joined:
                    return joined
            return None
    return None


def acp_mcp_call(tool_name: str, args: dict, deadline: float):
    remaining = deadline - time.monotonic()
    if remaining <= 0.1:
        return None
    node = os.environ.get("T3_ACP_MCP_NODE", "")
    entry = os.environ.get("T3_ACP_MCP_ENTRYPOINT", "")
    if not node:
        return None
    cmd = [node]
    if entry:
        cmd.append(entry)
    cmd.extend(["acp-mcp-call", tool_name, json.dumps(args, separators=(",", ":"))])

    env = os.environ.copy()
    env["ELECTRON_RUN_AS_NODE"] = "1"

    proc = subprocess.run(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=remaining,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return json.loads(proc.stdout)


def extract_thread_obj(resp: dict):
    if not isinstance(resp, dict):
        return None
    sc = resp.get("structuredContent")
    if isinstance(sc, dict) and isinstance(sc.get("thread"), dict):
        return sc["thread"]
    if isinstance(resp.get("thread"), dict):
        return resp["thread"]
    content = resp.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                try:
                    parsed = json.loads(item["text"])
                except Exception:
                    continue
                if isinstance(parsed, dict) and isinstance(parsed.get("thread"), dict):
                    return parsed["thread"]
    return None


def main() -> None:
    with os.fdopen(3, "r", encoding="utf-8", errors="replace") as f_in:
        raw = f_in.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        return
    if not isinstance(payload, dict):
        return

    full_lookup = None
    is_truncated = False
    if HARNESS == "antigravity":
        text, full_lookup, is_truncated = extract_antigravity_message(payload)
    else:
        text = extract_generic_message(payload)

    # When Antigravity truncated `content`, prefer `transcript_full.jsonl` first
    # so neither a truncated ending nor an earlier inline mention overrides the
    # real message edges; whenever full content cannot be recovered (including
    # missing/non-integer step_index), never treat the truncated tail as an edge.
    allow_end_edge = True
    if is_truncated:
        full_text = lookup_full_transcript_content(*full_lookup) if full_lookup is not None else None
        if full_text is not None:
            text = full_text
        else:
            allow_end_edge = False

    pct, tier = extract_progress(text or "", allow_end_edge=allow_end_edge)

    if pct is None:
        return

    thread_id = os.environ.get("T3CODE_THREAD_ID", "").strip()
    if not thread_id:
        return

    # Single shared deadline across read + update, strictly below the 10s hook timeout.
    try:
        total_budget = float(os.environ.get("T3_PROGRESS_TITLE_SYNC_TIMEOUT_SEC", "4"))
    except ValueError:
        total_budget = 4.0
    total_budget = max(0.5, min(total_budget, 7.0))
    deadline = time.monotonic() + total_budget

    read_resp = acp_mcp_call("t3_thread_read", {"threadId": thread_id, "limit": 1}, deadline)
    thread = extract_thread_obj(read_resp)
    if not isinstance(thread, dict):
        return

    # Never rename delegated child threads or interrupt active auto-title regeneration.
    if thread.get("parentThreadId"):
        return
    if thread.get("titleRegeneration"):
        return

    raw_title = (thread.get("title") or "").strip()
    m = TITLE_PREFIX_RE.match(raw_title)
    if m is None and tier != 1:
        return

    existing_pct = int(m.group(1)) if m else None
    # Once completed at [100%], require an explicit Tier-1 edge marker so
    # follow-up discussion referencing earlier phases never regresses the title.
    if existing_pct == 100 and tier != 1:
        return

    base_title = (m.group(2) if m else raw_title).strip()
    if not base_title or base_title.lower() == "new thread":
        return

    if existing_pct == pct:
        return

    acp_mcp_call(
        "t3_thread_update",
        {
            "action": "rename",
            "threadId": thread_id,
            "title": f"[{pct}%] {base_title}",
        },
        deadline,
    )


try:
    main()
except Exception:
    pass
finally:
    emit_allow()
PY
exit 0
