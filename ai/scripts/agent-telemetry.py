#!/usr/bin/env python3
"""Read-only cross-provider agent telemetry CLI over T3 statev2.sqlite.

Reads projection_projects, orchestration_v2_projection_threads,
orchestration_v2_projection_runs, and orchestration_v2_projection_turn_items
strictly read-only (URI mode=ro + PRAGMA query_only = ON) with indexed
date-window filtering and sequential rowid reads.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

DEFAULT_DB_PATH = "~/.t3/userdata/statev2.sqlite"
DEFAULT_DAYS = 30
DEFAULT_PROJECTS = "inspiria,hourbun"

FAILURE_CLASSES = (
    ("pre_tool_guard", "pre-tool-guard"),
    ("zsh_nomatch", "zsh NOMATCH"),
    ("postgres_pool", "PG 53300/pool"),
    ("eaddrinuse", ":eaddrinuse"),
    ("build_lock", "_build lock"),
    ("playwright_mise", "pw mise err"),
)

COMMAND_CATEGORIES = (
    "scripts/verify",
    "mix test",
    "gh",
    "mix credo",
    "mix dialyzer",
    "mix sobelow",
)

SCOPE_NOTE = (
    "Scope note: SQLite-only scan excludes disjoint standalone/subagent "
    "~/.claude/projects/ JSONLs (~5% of Claude commands)."
)

# Max single-command wall-clock duration (seconds) included in timing sums so
# abandoned/long-lived daemons do not distort aggregate timings.
MAX_WALL_CLOCK_SECONDS = 3600.0

RE_SCRIPTS_VERIFY = re.compile(r"(?:^|[\s'\"./])scripts/verify\b")
RE_MIX_DIALYZE = re.compile(r"\bmix\s+dialyzer\b")
RE_MIX_CREDO = re.compile(r"\bmix\s+credo\b")
RE_MIX_SOBELOW = re.compile(r"\bmix\s+sobelow\b")
RE_MIX_TEST = re.compile(r"\bmix\s+test\b")
RE_GH = re.compile(r"(?:^|[\s;&|('\"])gh(?:\s|$)")

ANSI_PREFIX = r"(?:\x1b\[[0-9;]*m)*"
RE_PRE_TOOL_HOOK = re.compile(
    rf"(?m)^\s*{ANSI_PREFIX}(?:Error:\s*)?(?:PreToolUse(?::[A-Za-z0-9_-]+)?\s+hook(?:\s+error)?|BeforeTool(?::[A-Za-z0-9_-]+)?\s+hook\s+error)\b",
    re.IGNORECASE,
)
RE_GUARD_LINE = re.compile(
    rf"(?m)^\s*{ANSI_PREFIX}(?:Error:\s*)?(?:Cannot determine target directory for\b|BLOCKED:\s*pattern kill|Blocked by (?:guardrail|pre-tool-guard)|\[(?:hang|ask|require|deny|block)-[a-z0-9-]+\])",
    re.IGNORECASE,
)
RE_ZSH_NOMATCH = re.compile(
    rf"(?m)^\s*{ANSI_PREFIX}(?:[^\s'\"`#:]*zsh(?::\d+)?|\(eval\)(?::\d+)?):\s*(?:\d+:\s*)?no matches found:",
    re.IGNORECASE,
)
RE_PG_POOL = re.compile(
    r"(?:connection not available|checkout timeout|too many clients|pool_size[^\n]*timeout)",
    re.IGNORECASE,
)
RE_PG_53300 = re.compile(r"\b53300\b")
RE_BUILD_LOCK = re.compile(
    rf"(?m)^\s*{ANSI_PREFIX}Waiting for lock on the build directory\b",
    re.IGNORECASE,
)
RE_MISE_ERROR = re.compile(
    rf"(?m)^\s*{ANSI_PREFIX}(?:Error:\s*)?mise\s+ERROR\b",
    re.IGNORECASE,
)

SOURCE_INSPECT_SIMPLE_CMDS = frozenset(
    {
        "cat",
        "head",
        "bat",
        "less",
        "more",
        "nl",
        "rg",
        "grep",
        "egrep",
        "fgrep",
        "ag",
        "ack",
        "wc",
        "cut",
        "sort",
        "uniq",
        "tr",
        "diff",
        "comm",
        "column",
        "fold",
        "rev",
        "strings",
        "file",
        "stat",
        "ls",
    }
)
SOURCE_INSPECT_GIT_SUBCMDS = frozenset(
    {
        "diff",
        "show",
        "log",
        "grep",
        "blame",
        "status",
        "ls-files",
        "rev-parse",
        "branch",
        "tag",
    }
)
RE_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _split_shell_segments(cmd: str) -> list[str]:
    """Quote-aware shell splitter respecting '...', "...", and \\ escapes.
    Splits on unquoted \\n, ;, &&, ||, |&, |, and background & (preserving >& / <& / &>).
    """
    segments: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(cmd)
    in_sq = False
    in_dq = False
    esc = False

    def flush() -> None:
        seg = "".join(buf).strip()
        buf.clear()
        if seg:
            segments.append(seg)

    while i < n:
        ch = cmd[i]
        if esc:
            buf.append(ch)
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            buf.append(ch)
            esc = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            buf.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq:
            if ch in ("\n", ";"):
                flush()
                i += 1
                continue
            if ch == "&":
                if i + 1 < n and cmd[i + 1] == "&":
                    flush()
                    i += 2
                    continue
                prev_c = cmd[i - 1] if i > 0 else ""
                next_c = cmd[i + 1] if i + 1 < n else ""
                if prev_c in (">", "<") or next_c == ">":
                    buf.append(ch)
                    i += 1
                    continue
                flush()
                i += 1
                continue
            if ch == "|":
                flush()
                if i + 1 < n and cmd[i + 1] in ("|", "&"):
                    i += 2
                else:
                    i += 1
                continue
        buf.append(ch)
        i += 1
    flush()
    return segments


def _unwrap_shell_cmd_input(cmd_input: str) -> str:
    """Unwrap common runner shells like `/bin/zsh -lc '...'` or `bash -c '...'`."""
    s = cmd_input.strip()
    if not s:
        return ""
    try:
        toks = shlex.split(s)
    except ValueError:
        return s
    if not toks:
        return s
    base = os.path.basename(toks[0])
    if base in ("sh", "bash", "zsh"):
        i = 1
        while i < len(toks):
            t = toks[i]
            if t == "-c" or (t.startswith("-") and not t.startswith("--") and "c" in t[1:]):
                if i + 1 < len(toks):
                    return toks[i + 1].strip()
                break
            if t in ("-o", "+o", "-O", "+O"):
                i += 2
                continue
            if t.startswith("-") or t.startswith("+"):
                i += 1
                continue
            break
    return s


def _is_source_inspect_segment(seg: str) -> bool:
    s = seg.strip()
    if not s:
        return True
    try:
        toks = shlex.split(s)
    except ValueError:
        toks = s.split()
    idx = 0
    while idx < len(toks) and RE_ENV_ASSIGN.match(toks[idx]):
        idx += 1
    if idx >= len(toks):
        return True
    base = os.path.basename(toks[idx])
    args = toks[idx + 1 :]
    if base == "cd":
        return True
    if base in SOURCE_INSPECT_SIMPLE_CMDS:
        return True
    if base == "tail":
        for a in args:
            if a == "--":
                break
            if a == "--follow" or (a.startswith("-") and not a.startswith("--") and ("f" in a[1:] or "F" in a[1:])):
                return False
        return True
    if base == "sed":
        for a in args:
            if a == "--":
                break
            if a == "--in-place" or a.startswith("--in-place=") or (a.startswith("-") and not a.startswith("--") and "i" in a[1:]):
                return False
        return True
    if base == "awk":
        return "system(" not in s
    if base == "find":
        return not any(a in ("-exec", "-execdir", "-ok", "-okdir", "-delete") for a in args)
    if base == "git":
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
                i += 2
                continue
            if a.startswith("-"):
                i += 1
                continue
            return a in SOURCE_INSPECT_GIT_SUBCMDS
        return False
    return False


def is_source_inspection_command(cmd_input: str) -> bool:
    """Return True if `cmd_input` consists solely of read-only file/source/git inspection commands."""
    inner = _unwrap_shell_cmd_input(cmd_input)
    if not inner:
        return False
    segments = _split_shell_segments(inner)
    if not segments:
        return False
    saw_non_cd = False
    for seg in segments:
        if not _is_source_inspect_segment(seg):
            return False
        head = seg.strip().split(None, 1)[0]
        if os.path.basename(head) != "cd":
            saw_non_cd = True
    return saw_non_cd


def parse_iso_utc(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    utc = dt.astimezone(timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def extract_compact_json_str(payload: bytes, marker: bytes) -> bytes | None:
    """Fast extraction for compact JSON string fields (`\"key\":\"...\"`)."""
    idx = payload.find(marker)
    if idx < 0:
        return None
    start = idx + len(marker)
    pos = start
    while True:
        end = payload.find(b'"', pos)
        if end < 0:
            return None
        backslashes = 0
        scan = end - 1
        while scan >= start and payload[scan] == 92:
            backslashes += 1
            scan -= 1
        if backslashes % 2 == 0:
            return payload[start:end]
        pos = end + 1


def classify_command_category(cmd: str) -> str | None:
    if not cmd:
        return None
    if "scripts/verify" in cmd and RE_SCRIPTS_VERIFY.search(cmd):
        return "scripts/verify"
    if "mix" in cmd:
        if "dialyzer" in cmd and RE_MIX_DIALYZE.search(cmd):
            return "mix dialyzer"
        if "credo" in cmd and RE_MIX_CREDO.search(cmd):
            return "mix credo"
        if "sobelow" in cmd and RE_MIX_SOBELOW.search(cmd):
            return "mix sobelow"
        if "test" in cmd and RE_MIX_TEST.search(cmd):
            return "mix test"
    if "gh" in cmd and RE_GH.search(cmd):
        return "gh"
    return None


def classify_failures(
    status: str,
    exit_code: Any,
    cmd_input: str,
    output: str,
) -> list[str]:
    if not output:
        return []
    out_lower = output.lower()
    is_failed = status == "failed" or (isinstance(exit_code, int) and exit_code != 0)
    explicit_success = status == "completed" and exit_code == 0
    source_inspect = is_source_inspection_command(cmd_input)
    hits: list[str] = []

    is_guard = False
    if not explicit_success:
        if RE_PRE_TOOL_HOOK.search(output) is not None:
            is_guard = True
        elif is_failed and (
            RE_GUARD_LINE.search(output) is not None
            or (not source_inspect and "pre-tool-guard" in out_lower)
        ):
            is_guard = True
    if is_guard:
        hits.append("pre_tool_guard")

    if not (source_inspect and explicit_success) and RE_ZSH_NOMATCH.search(output) is not None:
        hits.append("zsh_nomatch")

    if not source_inspect:
        if (
            RE_PG_POOL.search(output) is not None
            or (
                RE_PG_53300.search(output) is not None
                and (
                    is_failed
                    or "postgrex" in out_lower
                    or "fatal" in out_lower
                    or "error" in out_lower
                    or "sqlstate" in out_lower
                )
            )
        ):
            hits.append("postgres_pool")

        if "eaddrinuse" in out_lower:
            hits.append("eaddrinuse")

        if RE_BUILD_LOCK.search(output) is not None:
            hits.append("build_lock")

        if RE_MISE_ERROR.search(output) is not None and (
            "playwright" in out_lower or "playwright" in cmd_input.lower()
        ):
            hits.append("playwright_mise")

    return hits


def _payload_exit_kind(status: bytes, payload: bytes) -> str:
    """Return 'failed', 'success', or 'unknown' without JSON-parsing the full payload."""
    if status == b"failed":
        return "failed"
    idx = payload.rfind(b'"exitCode":')
    if idx < 0:
        return "unknown"
    rest = payload[idx + 11 : idx + 20].lstrip()
    if rest.startswith(b"0") and (len(rest) == 1 or rest[1:2] in (b",", b"}", b" ", b"\n")):
        return "success" if status == b"completed" else "unknown"
    if rest.startswith(b"null"):
        return "unknown"
    return "failed"


def has_failure_candidate(status: bytes, payload: bytes) -> bool:
    """Fast case-insensitive bytes pre-filter aligned 1:1 with every failure pattern in `classify_failures`."""
    pl = payload.lower()
    if (
        b"no matches found:" in pl
        or b"53300" in pl
        or b"too many clients" in pl
        or b"connection not available" in pl
        or b"checkout timeout" in pl
        or b"pool_size" in pl
        or b"eaddrinuse" in pl
        or b"waiting for lock on the build directory" in pl
        or b"mise error" in pl
    ):
        return True
    ec_kind = _payload_exit_kind(status, payload)
    if ec_kind == "success":
        return False
    if b"pretooluse" in pl or b"beforetool" in pl:
        return True
    if ec_kind == "failed" and (
        b"cannot determine target directory" in pl
        or b"blocked:" in pl
        or b"blocked by " in pl
        or b"pre-tool-guard" in pl
        or b"[hang-" in pl
        or b"[ask-" in pl
        or b"[require-" in pl
        or b"[deny-" in pl
        or b"[block-" in pl
    ):
        return True
    return False


def open_readonly_sqlite(db_path: str) -> sqlite3.Connection:
    abs_path = os.path.abspath(os.path.expanduser(db_path))
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(f"SQLite database not found: {abs_path}")
    uri = f"file:{quote(abs_path, safe='/')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA cache_size = -131072")
    conn.execute("PRAGMA temp_store = MEMORY")
    return conn


def compute_duration_seconds(status: str, started_at: str | None, completed_at: str | None) -> float:
    if status not in ("completed", "failed") or not started_at or not completed_at:
        return 0.0
    # Fast path for same-day UTC ISO-8601 timestamps: YYYY-MM-DDTHH:MM:SS.sssZ
    if (
        len(started_at) == 24
        and len(completed_at) == 24
        and started_at[23] == "Z"
        and completed_at[23] == "Z"
        and started_at[:11] == completed_at[:11]
    ):
        try:
            s_sec = (
                int(started_at[11:13]) * 3600
                + int(started_at[14:16]) * 60
                + int(started_at[17:19])
                + int(started_at[20:23]) * 0.001
            )
            c_sec = (
                int(completed_at[11:13]) * 3600
                + int(completed_at[14:16]) * 60
                + int(completed_at[17:19])
                + int(completed_at[20:23]) * 0.001
            )
            dur = c_sec - s_sec
            return dur if 0.0 <= dur <= MAX_WALL_CLOCK_SECONDS else 0.0
        except ValueError:
            pass
    try:
        dur = (parse_iso_utc(completed_at) - parse_iso_utc(started_at)).total_seconds()
    except ValueError:
        return 0.0
    if 0.0 <= dur <= MAX_WALL_CLOCK_SECONDS:
        return dur
    return 0.0


def new_bucket() -> dict[str, Any]:
    return {
        "runs": 0,
        "commands": 0,
        "wall_clock_seconds": 0.0,
        "failures": {key: 0 for key, _ in FAILURE_CLASSES},
    }


def collect_telemetry(
    db_path: str,
    days: int,
    projects_filter: list[str] | None,
    providers_filter: set[str] | None,
    now_utc: datetime,
) -> dict[str, Any]:
    cutoff_utc = now_utc - timedelta(days=days)
    cutoff_iso = format_iso_utc(cutoff_utc)
    now_iso = format_iso_utc(now_utc)

    conn = open_readonly_sqlite(db_path)
    try:
        proj_rows = conn.execute(
            """
            SELECT project_id, title
            FROM projection_projects
            WHERE deleted_at IS NULL
            ORDER BY lower(title), project_id
            """
        ).fetchall()

        wanted_lower = {p.lower() for p in projects_filter} if projects_filter is not None else None
        target_projects: dict[str, str] = {}
        for project_id, title in proj_rows:
            if wanted_lower is None or title.lower() in wanted_lower:
                target_projects[project_id] = title

        buckets: dict[tuple[str, str], dict[str, Any]] = {}
        categories: dict[str, dict[str, Any]] = {
            cat: {"count": 0, "wall_clock_seconds": 0.0} for cat in COMMAND_CATEGORIES
        }

        if target_projects:
            project_ids = list(target_projects.keys())
            placeholders = ",".join("?" * len(project_ids))

            run_sql = f"""
                SELECT
                    p.title AS project,
                    r.provider AS provider,
                    COUNT(*) AS run_count
                FROM orchestration_v2_projection_threads t
                JOIN projection_projects p
                  ON p.project_id = t.project_id
                JOIN orchestration_v2_projection_runs r
                  ON r.thread_id = t.thread_id
                WHERE t.project_id IN ({placeholders})
                  AND t.updated_at >= ?
                  AND r.requested_at >= ?
                  AND r.requested_at <= ?
                GROUP BY 1, 2
            """
            for project, provider, run_count in conn.execute(
                run_sql, project_ids + [cutoff_iso, cutoff_iso, now_iso]
            ):
                if providers_filter is not None and provider not in providers_filter:
                    continue
                bucket = buckets.setdefault((project, provider), new_bucket())
                bucket["runs"] += int(run_count)

            # Use bytes text_factory for the bulk turn_items stream to avoid
            # decoding gigabytes of JSON payloads that contain no failure markers.
            conn.text_factory = bytes
            item_sql = f"""
                WITH target_threads AS (
                    SELECT t.thread_id, p.title AS project, t.default_provider
                    FROM orchestration_v2_projection_threads t
                    JOIN projection_projects p
                      ON p.project_id = t.project_id
                    WHERE t.project_id IN ({placeholders})
                      AND t.updated_at >= ?
                ),
                target_rowids AS (
                    SELECT ti.rowid AS rid, tt.project, tt.default_provider
                    FROM target_threads tt
                    CROSS JOIN orchestration_v2_projection_turn_items ti
                      ON ti.thread_id = tt.thread_id
                     AND ti.type = 'command_execution'
                    ORDER BY ti.rowid
                )
                SELECT
                    tr.project,
                    COALESCE(r.provider, tr.default_provider) AS provider,
                    ti.status,
                    ti.payload_json
                FROM target_rowids tr
                JOIN orchestration_v2_projection_turn_items ti
                  ON ti.rowid = tr.rid
                LEFT JOIN orchestration_v2_projection_runs r
                  ON r.run_id = ti.run_id
                WHERE ti.updated_at >= ?
                  AND ti.updated_at <= ?
            """

            for proj_b, prov_b, status_b, payload_b in conn.execute(
                item_sql, project_ids + [cutoff_iso, cutoff_iso, now_iso]
            ):
                provider = prov_b.decode("utf-8", "replace")
                if providers_filter is not None and provider not in providers_filter:
                    continue
                project = proj_b.decode("utf-8", "replace")
                status = status_b.decode("utf-8", "replace")

                bucket = buckets.setdefault((project, provider), new_bucket())
                bucket["commands"] += 1

                if not payload_b:
                    continue

                parsed: dict[str, Any] | None = None
                if has_failure_candidate(status_b, payload_b):
                    try:
                        parsed = json.loads(payload_b)
                    except (ValueError, UnicodeDecodeError):
                        parsed = None

                if parsed is not None:
                    cmd_input = parsed.get("input") or ""
                    output = parsed.get("output") or ""
                    started_at = parsed.get("startedAt")
                    completed_at = parsed.get("completedAt")
                    exit_code = parsed.get("exitCode")
                    if isinstance(cmd_input, str) and isinstance(output, str):
                        for fail_key in classify_failures(status, exit_code, cmd_input, output):
                            bucket["failures"][fail_key] += 1
                    else:
                        cmd_input = str(cmd_input) if cmd_input else ""
                else:
                    sa_b = extract_compact_json_str(payload_b, b'"startedAt":"')
                    ca_b = extract_compact_json_str(payload_b, b'"completedAt":"')
                    inp_b = extract_compact_json_str(payload_b, b'"input":"')
                    if sa_b is None and ca_b is None and inp_b is None and b":" in payload_b:
                        # Fallback for non-compact JSON (e.g., whitespace after colons).
                        try:
                            parsed = json.loads(payload_b)
                        except (ValueError, UnicodeDecodeError):
                            parsed = None
                        if isinstance(parsed, dict):
                            cmd_input = str(parsed.get("input") or "")
                            started_at = parsed.get("startedAt")
                            completed_at = parsed.get("completedAt")
                        else:
                            cmd_input, started_at, completed_at = "", None, None
                    else:
                        started_at = sa_b.decode("ascii", "ignore") if sa_b else None
                        completed_at = ca_b.decode("ascii", "ignore") if ca_b else None
                        cmd_input = inp_b.decode("utf-8", "ignore") if inp_b else ""

                dur = compute_duration_seconds(status, started_at, completed_at)
                bucket["wall_clock_seconds"] += dur

                category = classify_command_category(cmd_input)
                if category is not None:
                    categories[category]["count"] += 1
                    categories[category]["wall_clock_seconds"] += dur
    finally:
        conn.close()

    # Build deterministic summaries grouped by project and provider.
    project_totals: dict[str, dict[str, Any]] = {}
    provider_totals: dict[str, dict[str, Any]] = {}
    grand_total = new_bucket()

    def add_into(dst: dict[str, Any], src: dict[str, Any]) -> None:
        dst["runs"] += src["runs"]
        dst["commands"] += src["commands"]
        dst["wall_clock_seconds"] += src["wall_clock_seconds"]
        for key, _ in FAILURE_CLASSES:
            dst["failures"][key] += src["failures"][key]

    breakdown: list[dict[str, Any]] = []
    for project, provider in sorted(buckets.keys(), key=lambda x: (x[0].lower(), x[1].lower())):
        b = buckets[(project, provider)]
        breakdown.append(
            {
                "project": project,
                "provider": provider,
                "runs": b["runs"],
                "commands": b["commands"],
                "wall_clock_seconds": round(b["wall_clock_seconds"], 2),
                "failures": dict(b["failures"]),
            }
        )
        add_into(project_totals.setdefault(project, new_bucket()), b)
        add_into(provider_totals.setdefault(provider, new_bucket()), b)
        add_into(grand_total, b)

    sorted_categories = [
        {
            "category": cat,
            "count": stats["count"],
            "wall_clock_seconds": round(stats["wall_clock_seconds"], 2),
        }
        for cat, stats in sorted(
            categories.items(),
            key=lambda kv: (-kv[1]["wall_clock_seconds"], -kv[1]["count"], kv[0]),
        )
    ]

    return {
        "db_path": os.path.abspath(os.path.expanduser(db_path)),
        "window": {
            "days": days,
            "start_utc": cutoff_iso,
            "end_utc": now_iso,
        },
        "projects_requested": projects_filter if projects_filter is not None else ["all"],
        "projects_matched": sorted(target_projects.values(), key=str.lower),
        "providers_filter": sorted(providers_filter) if providers_filter is not None else ["all"],
        "scope_note": SCOPE_NOTE,
        "totals": {
            "runs": grand_total["runs"],
            "commands": grand_total["commands"],
            "wall_clock_seconds": round(grand_total["wall_clock_seconds"], 2),
            "failures": dict(grand_total["failures"]),
        },
        "by_project": {
            proj: {
                "runs": b["runs"],
                "commands": b["commands"],
                "wall_clock_seconds": round(b["wall_clock_seconds"], 2),
                "failures": dict(b["failures"]),
            }
            for proj, b in sorted(project_totals.items(), key=lambda kv: kv[0].lower())
        },
        "by_provider": {
            prov: {
                "runs": b["runs"],
                "commands": b["commands"],
                "wall_clock_seconds": round(b["wall_clock_seconds"], 2),
                "failures": dict(b["failures"]),
            }
            for prov, b in sorted(provider_totals.items(), key=lambda kv: kv[0].lower())
        },
        "by_project_provider": breakdown,
        "top_command_categories": sorted_categories,
    }


def fmt_hours(seconds: float) -> str:
    return f"{seconds / 3600.0:.2f}h"


def render_table(headers: list[str], rows: list[list[str]], right_align_from: int = 1) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt_row(cells: list[str]) -> str:
        parts = []
        for idx, cell in enumerate(cells):
            if idx >= right_align_from:
                parts.append(cell.rjust(widths[idx]))
            else:
                parts.append(cell.ljust(widths[idx]))
        return "  ".join(parts)

    lines = [fmt_row(headers), fmt_row(["-" * w for w in widths])]
    for row in rows:
        lines.append(fmt_row(row))
    return "\n".join(lines)


def render_text(report: dict[str, Any]) -> str:
    lines: list[str] = []
    win = report["window"]
    lines.append(
        f"Agent Telemetry ({win['days']}d: {win['start_utc']} .. {win['end_utc']})"
    )
    lines.append(f"Database: {report['db_path']} (read-only)")
    matched = ", ".join(report["projects_matched"]) if report["projects_matched"] else "(none)"
    lines.append(f"Projects: {matched}")
    lines.append(report["scope_note"])
    lines.append("")

    fail_headers = [label for _, label in FAILURE_CLASSES]

    # Per-project & per-provider breakdown
    lines.append("=== Failure Classes & Volume by Project / Provider ===")
    pp_headers = ["Project", "Provider", "Runs", "Commands", "Wall"] + fail_headers
    pp_rows: list[list[str]] = []
    for entry in report["by_project_provider"]:
        f = entry["failures"]
        pp_rows.append(
            [
                entry["project"],
                entry["provider"],
                str(entry["runs"]),
                str(entry["commands"]),
                fmt_hours(entry["wall_clock_seconds"]),
            ]
            + [str(f[k]) for k, _ in FAILURE_CLASSES]
        )
    tot = report["totals"]
    pp_rows.append(
        [
            "TOTAL",
            "all",
            str(tot["runs"]),
            str(tot["commands"]),
            fmt_hours(tot["wall_clock_seconds"]),
        ]
        + [str(tot["failures"][k]) for k, _ in FAILURE_CLASSES]
    )
    lines.append(render_table(pp_headers, pp_rows, right_align_from=2))
    lines.append("")

    # Per-project totals
    lines.append("=== Totals by Project ===")
    p_headers = ["Project", "Runs", "Commands", "Wall"] + fail_headers
    p_rows = []
    for proj, data in report["by_project"].items():
        p_rows.append(
            [proj, str(data["runs"]), str(data["commands"]), fmt_hours(data["wall_clock_seconds"])]
            + [str(data["failures"][k]) for k, _ in FAILURE_CLASSES]
        )
    lines.append(render_table(p_headers, p_rows, right_align_from=1))
    lines.append("")

    # Per-provider totals
    lines.append("=== Totals by Provider ===")
    pr_headers = ["Provider", "Runs", "Commands", "Wall"] + fail_headers
    pr_rows = []
    for prov, data in report["by_provider"].items():
        pr_rows.append(
            [prov, str(data["runs"]), str(data["commands"]), fmt_hours(data["wall_clock_seconds"])]
            + [str(data["failures"][k]) for k, _ in FAILURE_CLASSES]
        )
    lines.append(render_table(pr_headers, pr_rows, right_align_from=1))
    lines.append("")

    # Top wall-clock command categories
    lines.append("=== Top Wall-Clock Command Categories ===")
    c_headers = ["Category", "Count", "Wall", "Avg(s)"]
    c_rows = []
    for item in report["top_command_categories"]:
        cnt = item["count"]
        sec = item["wall_clock_seconds"]
        avg = f"{sec / cnt:.1f}" if cnt > 0 else "0.0"
        c_rows.append([item["category"], str(cnt), fmt_hours(sec), avg])
    lines.append(render_table(c_headers, c_rows, right_align_from=1))

    return "\n".join(lines)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only cross-provider agent telemetry over T3 statev2.sqlite."
    )
    parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"Path to statev2.sqlite (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS,
        help=f"Lookback window in days (default: {DEFAULT_DAYS})",
    )
    parser.add_argument(
        "--projects",
        default=DEFAULT_PROJECTS,
        help=f"Comma-separated project titles or 'all' (default: {DEFAULT_PROJECTS})",
    )
    parser.add_argument(
        "--providers",
        default="all",
        help=(
            "Comma-separated providers (e.g. codex,claudeAgent,antigravity,grok) "
            "or 'all' (default: all)"
        ),
    )
    parser.add_argument(
        "--now",
        default=None,
        help="Optional UTC ISO-8601 reference timestamp for deterministic windowing",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output deterministic JSON instead of formatted tables",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.days <= 0:
        print("Error: --days must be a positive integer", file=sys.stderr)
        return 2

    now_utc = parse_iso_utc(args.now) if args.now else datetime.now(timezone.utc)

    raw_projects = [p.strip() for p in args.projects.split(",") if p.strip()]
    if not raw_projects or any(p.lower() == "all" for p in raw_projects):
        projects_filter = None
    else:
        projects_filter = raw_projects

    raw_providers = [p.strip() for p in args.providers.split(",") if p.strip()]
    if not raw_providers or any(p.lower() == "all" for p in raw_providers):
        providers_filter = None
    else:
        providers_filter = set(raw_providers)

    try:
        report = collect_telemetry(
            db_path=args.db,
            days=args.days,
            projects_filter=projects_filter,
            providers_filter=providers_filter,
            now_utc=now_utc,
        )
    except (FileNotFoundError, sqlite3.Error, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
