import json
import os
import re
import sys

ACTIVE_HARNESS = None
VALID_HARNESSES = {"claude", "codex", "gemini", "antigravity"}
MAX_COMMAND_CHARS = 65536
GUARD_ALARM_SECONDS = 6
DURATION_RE = re.compile(r"^(?:\d+(?:\.\d+)?|\.\d+)[smhd]?$")
NON_INTERACTIVE_EDITORS = {"false", "true", ":", "/usr/bin/false", "/bin/false", "/usr/bin/true", "/bin/true"}
INTERACTIVE_MODES = {"default", "acceptEdits", "plan", "auto"}

ALWAYS_DATA_COMMANDS = {
    "rg", "grep", "egrep", "fgrep", "ag", "ack",
    "echo", "printf", "cat", "head", "tail", "wc", "ls",
    "cut", "sort", "uniq", "tr", "tee", "bat",
}
GIT_DATA_SUBCOMMANDS = {
    "commit", "log", "diff", "status", "show", "grep", "check-ignore",
    "tag", "branch", "notes", "describe", "rev-parse", "ls-files",
}
GH_DATA_SUBCOMMANDS = {"pr", "issue", "release", "gist"}
SIMPLE_WRAPPERS = {"nohup", "time", "command", "exec", "xargs"}
SHELL_BINARIES = {"sh", "bash", "zsh"}
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
HEREDOC_OP_RE = re.compile(r"<<(-)?\s*(?:'([^']+)'|\"([^\"]+)\"|\\?([A-Za-z_][A-Za-z0-9_-]*))")
ALLOWED_POLICY_KEYS = {"version", "rules"}
ALLOWED_RULE_KEYS = {
    "id", "decision", "cmd_regex", "allow_if_regex",
    "require_wrapper", "reason", "instead", "match_data_commands",
}
ALLOWED_WRAPPER_KEYS = {"wrapper", "commands"}


def emit(decision, reason, harness=None):
    eff = harness or ACTIVE_HARNESS or "claude"
    if eff == "antigravity":
        # Antigravity parses hook stdout with strict protojson; user/workspace PreToolUse
        # hooks fail open on non-zero exit or unknown keys, so emit exact {decision, reason} + exit 0.
        out = {
            "decision": "deny",
            "reason": reason,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        sys.exit(0)
    if eff == "gemini":
        out = {
            "decision": "deny",
            "reason": reason,
            "systemMessage": reason,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        sys.exit(0)
    if eff == "codex" and decision == "ask":
        decision = "deny"
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }
    sys.stdout.write(json.dumps(out) + "\n")
    sys.exit(0)


def emit_allow(harness=None):
    eff = harness or ACTIVE_HARNESS or "claude"
    # Antigravity interprets {"decision":"allow"} as auto-approval bypassing user permission
    # prompts; exit 0 with empty stdout (matching Claude, Codex, and Orca's PreToolUse hook)
    # to defer neutrally to the host's normal approval flow.
    if eff == "gemini":
        sys.stdout.write('{"decision": "allow"}\n')
    sys.exit(0)


def is_positive_duration(val):
    if not val or not DURATION_RE.match(val):
        return False
    try:
        return float(val.rstrip("smhd")) > 0.0
    except ValueError:
        return False


def find_git_root(path):
    if not path:
        return None
    cur = os.path.abspath(path)
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def compile_regex_list(items, label):
    if not isinstance(items, list) or not all(isinstance(x, str) and x for x in items):
        raise ValueError(f"{label} must be a list of non-empty regex strings")
    return [re.compile(x) for x in items]


def load_policy(repo_root, cache):
    if not repo_root:
        return None
    if repo_root in cache:
        return cache[repo_root]
    policy_path = os.path.join(repo_root, ".claude", "guardrails.json")
    if not os.path.exists(policy_path):
        cache[repo_root] = None
        return None
    try:
        with open(policy_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("root must be a JSON object")
        unknown_top = set(data.keys()) - ALLOWED_POLICY_KEYS
        if unknown_top:
            raise ValueError(f"unknown top-level keys: {sorted(unknown_top)}")
        if "rules" not in data or not isinstance(data["rules"], list):
            raise ValueError("'rules' must be a list")

        compiled_rules = []
        for idx, rule in enumerate(data["rules"]):
            if not isinstance(rule, dict):
                raise ValueError(f"rule[{idx}] must be an object")
            unknown_keys = set(rule.keys()) - ALLOWED_RULE_KEYS
            if unknown_keys:
                raise ValueError(f"rule[{idx}] has unknown keys: {sorted(unknown_keys)}")

            decision = rule.get("decision")
            if decision not in ("deny", "ask"):
                raise ValueError(f"rule[{idx}].decision must be 'deny' or 'ask'")

            rid = rule.get("id", f"rule-{idx}")
            reason = rule.get("reason", "Blocked by repository guardrails.")
            instead = rule.get("instead")
            if not isinstance(rid, str) or not isinstance(reason, str):
                raise ValueError(f"rule[{idx}] id/reason must be strings")
            if instead is not None and not isinstance(instead, str):
                raise ValueError(f"rule[{idx}].instead must be a string")

            allow_res = []
            if "allow_if_regex" in rule:
                allow_res = compile_regex_list(rule["allow_if_regex"], f"rule[{idx}].allow_if_regex")

            has_cmd = "cmd_regex" in rule
            has_req = "require_wrapper" in rule
            if has_cmd == has_req:
                raise ValueError(f"rule[{idx}] must define exactly one of 'cmd_regex' or 'require_wrapper'")

            compiled_cmd = None
            req_cfg = None
            if has_cmd:
                pat = rule["cmd_regex"]
                if not isinstance(pat, str) or not pat:
                    raise ValueError(f"rule[{idx}].cmd_regex must be a non-empty string")
                compiled_cmd = re.compile(pat)
            else:
                req = rule["require_wrapper"]
                if not isinstance(req, dict):
                    raise ValueError(f"rule[{idx}].require_wrapper must be an object")
                unknown_req = set(req.keys()) - ALLOWED_WRAPPER_KEYS
                if unknown_req:
                    raise ValueError(f"rule[{idx}].require_wrapper unknown keys: {sorted(unknown_req)}")
                wrapper = req.get("wrapper")
                commands = req.get("commands")
                if not isinstance(wrapper, str) or not wrapper:
                    raise ValueError(f"rule[{idx}].require_wrapper.wrapper must be a non-empty string")
                if not isinstance(commands, list) or not commands or not all(isinstance(c, str) and c for c in commands):
                    raise ValueError(f"rule[{idx}].require_wrapper.commands must be a non-empty list of strings")
                req_cfg = {"wrapper": wrapper, "commands": set(commands)}

            match_data = rule.get("match_data_commands", False)
            if not isinstance(match_data, bool):
                raise ValueError(f"rule[{idx}].match_data_commands must be a boolean")

            compiled_rules.append({
                "id": rid,
                "decision": decision,
                "reason": reason,
                "instead": instead,
                "allow_res": allow_res,
                "cmd_re": compiled_cmd,
                "require_wrapper": req_cfg,
                "match_data_commands": match_data,
            })

        policy = {"rules": compiled_rules}
        cache[repo_root] = policy
        return policy
    except Exception as exc:
        emit("deny", f"Malformed guardrails policy at {policy_path}: {exc}")


def normalize_continuations(cmd):
    """Join backslash-newline continuations outside single quotes and $'...' ANSI-C quotes."""
    out = []
    i = 0
    n = len(cmd)
    in_sq = False
    in_dq = False
    in_ansic = False
    while i < n:
        ch = cmd[i]
        if in_ansic:
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(cmd[i + 1])
                i += 2
                continue
            if ch == "'":
                in_ansic = False
            out.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq and ch == "$" and i + 1 < n and cmd[i + 1] == "'":
            in_ansic = True
            out.append("$'")
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and not in_sq and i + 1 < n:
            if cmd[i + 1] == "\n":
                i += 2
                continue
            if cmd[i + 1] == "\r" and i + 2 < n and cmd[i + 2] == "\n":
                i += 3
                continue
            out.append(ch)
            out.append(cmd[i + 1])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


ANSIC_SIMPLE_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}


def decode_ansic_escape(s, idx):
    """
    Decode one Bash ANSI-C (`$'...'`) escape sequence starting at `idx`
    (the character immediately following `\\`). Returns (decoded_str, next_idx).
    Supports simple escapes, 1-3 digit octal `\\NNN`, 1-2 digit hex `\\xHH`,
    1-4 digit `\\uHHHH`, 1-8 digit `\\UHHHHHHHH`, and `\\cX`.
    """
    n = len(s)
    if idx >= n:
        return "\\", idx
    nxt = s[idx]
    if nxt in ANSIC_SIMPLE_ESCAPES:
        return ANSIC_SIMPLE_ESCAPES[nxt], idx + 1
    if nxt in "01234567":
        j = idx
        while j < n and j - idx < 3 and s[j] in "01234567":
            j += 1
        return chr(int(s[idx:j], 8) & 0xFF), j
    if nxt == "x":
        j = idx + 1
        while j < n and j - (idx + 1) < 2 and s[j] in "0123456789abcdefABCDEF":
            j += 1
        if j > idx + 1:
            return chr(int(s[idx + 1 : j], 16)), j
        return "\\x", idx + 1
    if nxt in ("u", "U"):
        max_len = 4 if nxt == "u" else 8
        j = idx + 1
        while j < n and j - (idx + 1) < max_len and s[j] in "0123456789abcdefABCDEF":
            j += 1
        if j > idx + 1:
            codepoint = int(s[idx + 1 : j], 16)
            if 0 <= codepoint <= 0x10FFFF:
                return chr(codepoint), j
        return "\\" + nxt, idx + 1
    if nxt == "c" and idx + 1 < n:
        ctrl = ord(s[idx + 1].upper()) ^ 0x40
        return chr(ctrl & 0x7F), idx + 2
    return "\\" + nxt, idx + 1


def parse_heredoc_delimiter(line, j):
    """
    Parse a POSIX/Bash heredoc delimiter word starting at `j` with shell
    quote-removal rules (including `$'...'` ANSI-C quotes).
    Returns (delim, quoted_delim, saw_word, next_idx, error_reason).
    """
    n = len(line)
    delim_chars = []
    delim_sq = False
    delim_dq = False
    delim_ansic = False
    delim_esc = False
    quoted_delim = False
    saw_word = False
    meta = (" ", "\t", "\r", ";", "&", "|", "<", ">", "(", ")")
    while j < n:
        ch = line[j]
        if delim_ansic:
            if ch == "\\" and j + 1 < n:
                dec, j = decode_ansic_escape(line, j + 1)
                delim_chars.append(dec)
                saw_word = True
                continue
            if ch == "'":
                delim_ansic = False
                saw_word = True
                j += 1
                continue
            delim_chars.append(ch)
            saw_word = True
            j += 1
            continue
        if delim_esc:
            delim_chars.append(ch)
            delim_esc = False
            saw_word = True
            j += 1
            continue
        if delim_sq:
            if ch == "'":
                delim_sq = False
            else:
                delim_chars.append(ch)
            saw_word = True
            j += 1
            continue
        if delim_dq:
            if ch == '"':
                delim_dq = False
                saw_word = True
                j += 1
                continue
            if ch == "\\" and j + 1 < n and line[j + 1] in ('"', "\\", "$", "`"):
                delim_chars.append(line[j + 1])
                saw_word = True
                j += 2
                continue
            delim_chars.append(ch)
            saw_word = True
            j += 1
            continue
        if ch in meta:
            break
        if ch == "$" and j + 1 < n and line[j + 1] == "'":
            delim_ansic = True
            quoted_delim = True
            saw_word = True
            j += 2
            continue
        if ch == "\\":
            delim_esc = True
            quoted_delim = True
            saw_word = True
            j += 1
            continue
        if ch == "'":
            delim_sq = True
            quoted_delim = True
            saw_word = True
            j += 1
            continue
        if ch == '"':
            delim_dq = True
            quoted_delim = True
            saw_word = True
            j += 1
            continue
        delim_chars.append(ch)
        saw_word = True
        j += 1

    if delim_sq or delim_dq or delim_ansic or delim_esc:
        return None, quoted_delim, saw_word, j, "Unterminated quote in heredoc delimiter; refusing fail-closed."
    return "".join(delim_chars), quoted_delim, saw_word, j, None


def find_heredoc_ops_on_line(line, in_sq=False, in_dq=False, in_ansic=False, arith_depth=0, arith_parens=0):
    """
    Scan a single line carrying quote/arithmetic state across lines, skipping
    single/double/ANSI-C quoted text, unquoted `#` comments, arithmetic `((...))`,
    and here-strings (`<<<`).
    Returns (ops, end_in_sq, end_in_dq, end_in_ansic, end_arith_depth, end_arith_parens, error_reason),
    where each op is (start_idx, end_idx, strip_tabs, delimiter, quoted_delim).
    """
    ops = []
    i = 0
    n = len(line)
    esc = False
    while i < n:
        ch = line[i]
        if in_ansic:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == "'":
                in_ansic = False
            i += 1
            continue
        if esc:
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            esc = True
            i += 1
            continue
        if not in_sq and not in_dq and ch == "$" and i + 1 < n and line[i + 1] == "'":
            in_ansic = True
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if not in_sq and not in_dq:
            if ch == "#" and arith_depth == 0 and (i == 0 or line[i - 1] in (" ", "\t", ";", "(")):
                break
            if ch == "$" and i + 2 < n and line[i + 1 : i + 3] == "((":
                arith_depth += 1
                i += 3
                continue
            if ch == "(" and i + 1 < n and line[i + 1] == "(" and arith_depth == 0:
                arith_depth += 1
                i += 2
                continue
            if arith_depth > 0:
                if ch == "(":
                    arith_parens += 1
                    i += 1
                    continue
                if ch == ")":
                    if arith_parens > 0:
                        arith_parens -= 1
                        i += 1
                        continue
                    if i + 1 < n and line[i + 1] == ")":
                        arith_depth -= 1
                        i += 2
                        continue
                i += 1
                continue
            if ch == "<" and i + 1 < n and line[i + 1] == "<":
                # Skip here-string `<<<`
                if i + 2 < n and line[i + 2] == "<":
                    i += 3
                    continue
                op_start = i
                j = i + 2
                strip_tabs = False
                if j < n and line[j] == "-":
                    strip_tabs = True
                    j += 1
                while j < n and line[j] in (" ", "\t"):
                    j += 1
                if j >= n:
                    i = j
                    continue
                delim, quoted_delim, saw_word, j, err = parse_heredoc_delimiter(line, j)
                if err:
                    return [], in_sq, in_dq, in_ansic, arith_depth, arith_parens, err
                if saw_word:
                    ops.append((op_start, j, strip_tabs, delim, quoted_delim))
                i = j
                continue
        i += 1
    return ops, in_sq, in_dq, in_ansic, arith_depth, arith_parens, None


def strip_heredocs(cmd, token_offset=0):
    """
    Quote- and comment-aware heredoc stripper that preserves multiline quote
    state and replaces each `<<[-]?DELIM` operator in place with a unique
    marker token (`__PRE_TOOL_GUARD_HEREDOC_<N>__`).
    Stores `{"body": body_text, "quoted": quoted_delim}` in `heredoc_map`.
    An unclosed heredoc fails closed (`error_reason`).
    """
    lines = cmd.split("\n")
    out_lines = []
    heredoc_map = {}
    i = 0
    n = len(lines)
    in_sq = False
    in_dq = False
    in_ansic = False
    arith_depth = 0
    arith_parens = 0
    next_id = token_offset
    while i < n:
        line = lines[i]
        ops, in_sq, in_dq, in_ansic, arith_depth, arith_parens, op_err = find_heredoc_ops_on_line(
            line, in_sq, in_dq, in_ansic, arith_depth, arith_parens
        )
        if op_err:
            return "", {}, op_err
        if not ops:
            out_lines.append(line)
            i += 1
            continue

        replacements = []
        for op_start, op_end, strip_tabs, delim, quoted_delim in ops:
            body = []
            found_end = False
            i += 1
            while i < n:
                candidate = lines[i].lstrip("\t") if strip_tabs else lines[i]
                if candidate == delim:
                    found_end = True
                    break
                body.append(lines[i])
                i += 1
            if not found_end:
                return "", {}, f"Unterminated heredoc (missing delimiter `{delim}`); refusing fail-closed."
            token_id = f"__PRE_TOOL_GUARD_HEREDOC_{next_id}__"
            next_id += 1
            heredoc_map[token_id] = {"body": "\n".join(body), "quoted": quoted_delim}
            replacements.append((op_start, op_end, f" {token_id} "))

        rebuilt = []
        cursor = 0
        for op_start, op_end, repl in replacements:
            rebuilt.append(line[cursor:op_start])
            rebuilt.append(repl)
            cursor = op_end
        rebuilt.append(line[cursor:])
        out_lines.append("".join(rebuilt))
        i += 1
    return "\n".join(out_lines), heredoc_map, None


def extract_unquoted_heredoc_substs(body):
    """Extract `$(...)` and backtick command substitutions from an unquoted heredoc body."""
    substs = []
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "$" and i + 1 < n and body[i + 1] == "(":
            # Skip arithmetic $((...))
            if i + 2 < n and body[i + 2] == "(":
                i += 3
                continue
            depth = 1
            j = i + 2
            sub_sq = False
            sub_dq = False
            sub_ansic = False
            sub_esc = False
            while j < n and depth > 0:
                c2 = body[j]
                if sub_ansic:
                    if sub_esc:
                        sub_esc = False
                    elif c2 == "\\":
                        sub_esc = True
                    elif c2 == "'":
                        sub_ansic = False
                elif sub_esc:
                    sub_esc = False
                elif c2 == "\\" and not sub_sq:
                    sub_esc = True
                elif not sub_sq and not sub_dq and c2 == "$" and j + 1 < n and body[j + 1] == "'":
                    sub_ansic = True
                    j += 2
                    continue
                elif c2 == "'" and not sub_dq:
                    sub_sq = not sub_sq
                elif c2 == '"' and not sub_sq:
                    sub_dq = not sub_dq
                elif not sub_sq and not sub_dq:
                    if c2 == "#" and (j == i + 2 or body[j - 1] in (" ", "\t", "\n", ";", "(", "|", "&")):
                        while j < n and body[j] != "\n":
                            j += 1
                        continue
                    if c2 == "(":
                        depth += 1
                    elif c2 == ")":
                        depth -= 1
                j += 1
            inner = body[i + 2 : j - 1].strip() if depth == 0 else body[i + 2 :].strip()
            if inner:
                substs.append(inner)
            i = j
            continue
        if ch == "`":
            j = i + 1
            sub_esc = False
            while j < n:
                c2 = body[j]
                if sub_esc:
                    sub_esc = False
                elif c2 == "\\":
                    sub_esc = True
                elif c2 == "`":
                    break
                j += 1
            inner = body[i + 1 : j].strip()
            if inner:
                substs.append(inner)
            i = min(j + 1, n)
            continue
        i += 1
    return substs


def strip_unquoted_comment(segment):
    """Strip unquoted `#...` comments that start at beginning or after whitespace."""
    out = []
    in_sq = False
    in_dq = False
    in_ansic = False
    esc = False
    i = 0
    n = len(segment)
    while i < n:
        ch = segment[i]
        if in_ansic:
            if esc:
                out.append(ch)
                esc = False
            elif ch == "\\":
                out.append(ch)
                esc = True
            elif ch == "'":
                in_ansic = False
                out.append(ch)
            else:
                out.append(ch)
            i += 1
            continue
        if esc:
            out.append(ch)
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            out.append(ch)
            esc = True
            i += 1
            continue
        if not in_sq and not in_dq and ch == "$" and i + 1 < n and segment[i + 1] == "'":
            in_ansic = True
            out.append("$'")
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq and ch == "#":
            if i == 0 or segment[i - 1] in (" ", "\t", ";", "("):
                break
        out.append(ch)
        i += 1
    return "".join(out).strip()


def split_top_level(cmd):
    """
    Split a shell string into a list of (kind, content, prev_op, next_op) items.
    kind is 'cmd' | 'subshell' | 'group' | 'subst'.
    prev_op / next_op is None | ';' | '&&' | '||' | '|' | '&' | '\\n'.
    """
    items = []
    substs = []
    buf = []
    i = 0
    n = len(cmd)
    in_sq = False
    in_dq = False
    in_ansic = False
    esc = False
    prev_op = None

    def flush(next_op):
        nonlocal prev_op
        s = strip_unquoted_comment("".join(buf).strip())
        buf.clear()
        if s:
            # If the immediately preceding item was a group/subshell followed by
            # trailing redirections (no separator between them), attach `next_op`
            # to that group/subshell as well so pipeline/background scope holds.
            if items and items[-1][0] in ("group", "subshell", "funcdef") and items[-1][3] is None:
                items[-1][3] = next_op
                items.append(["cmd", s, "compound_redir", next_op])
                prev_op = next_op
            else:
                items.append(["cmd", s, prev_op, next_op])
                prev_op = next_op
        else:
            # In Bash, newlines immediately after `|`, `&&`, or `||` continue
            # the pending operator rather than acting as a new list separator.
            if next_op == "\n" and prev_op in ("|", "|&", "&&", "||") and (not items or items[-1][3] is not None):
                return
            if items and items[-1][3] is None:
                items[-1][3] = next_op
            prev_op = next_op

    while i < n:
        ch = cmd[i]
        if in_ansic:
            if esc:
                buf.append(ch)
                esc = False
            elif ch == "\\":
                buf.append(ch)
                esc = True
            elif ch == "'":
                in_ansic = False
                buf.append(ch)
            else:
                buf.append(ch)
            i += 1
            continue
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
        if not in_sq and not in_dq and ch == "$" and i + 1 < n and cmd[i + 1] == "'":
            in_ansic = True
            buf.append("$'")
            i += 2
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

        # Comment to end of line outside quotes
        if not in_sq and not in_dq and ch == "#" and (not buf or buf[-1] in (" ", "\t")):
            while i < n and cmd[i] != "\n":
                i += 1
            continue

        # Command substitution $(...) outside single quotes (skip $((...)) arithmetic)
        if not in_sq and ch == "$" and i + 1 < n and cmd[i + 1] == "(" and not (i + 2 < n and cmd[i + 2] == "("):
            depth = 1
            j = i + 2
            sub_sq = False
            sub_dq = False
            sub_ansic = False
            sub_esc = False
            while j < n and depth > 0:
                c2 = cmd[j]
                if sub_ansic:
                    if sub_esc:
                        sub_esc = False
                    elif c2 == "\\":
                        sub_esc = True
                    elif c2 == "'":
                        sub_ansic = False
                elif sub_esc:
                    sub_esc = False
                elif c2 == "\\" and not sub_sq:
                    sub_esc = True
                elif not sub_sq and not sub_dq and c2 == "$" and j + 1 < n and cmd[j + 1] == "'":
                    sub_ansic = True
                    j += 2
                    continue
                elif c2 == "'" and not sub_dq:
                    sub_sq = not sub_sq
                elif c2 == '"' and not sub_sq:
                    sub_dq = not sub_dq
                elif not sub_sq and not sub_dq:
                    if c2 == "#" and (j == i + 2 or cmd[j - 1] in (" ", "\t", "\n", ";", "(", "|", "&")):
                        while j < n and cmd[j] != "\n":
                            j += 1
                        continue
                    if c2 == "(":
                        depth += 1
                    elif c2 == ")":
                        depth -= 1
                j += 1
            inner = cmd[i + 2 : j - 1].strip() if depth == 0 else cmd[i + 2 :].strip()
            if inner:
                substs.append(inner)
            buf.append(cmd[i:j])
            i = j
            continue

        # Backtick substitution outside single quotes
        if not in_sq and ch == "`":
            j = i + 1
            sub_esc = False
            while j < n:
                c2 = cmd[j]
                if sub_esc:
                    sub_esc = False
                elif c2 == "\\":
                    sub_esc = True
                elif c2 == "`":
                    break
                j += 1
            inner = cmd[i + 1 : j].strip()
            if inner:
                substs.append(inner)
            buf.append(cmd[i : min(j + 1, n)])
            i = min(j + 1, n)
            continue

        if not in_sq and not in_dq:
            prefix_str = "".join(buf).strip()
            coproc_prefix = bool(re.match(r"^coproc(?:\s+[A-Za-z_][A-Za-z0-9_]*)?$", prefix_str))
            m_func_prefix = FUNC_DEF_PREFIX_RE.match(prefix_str) if prefix_str else None
            compound_prefix_ok = (not prefix_str) or coproc_prefix or (prefix_str in SHELL_RESERVED_PREFIXES)

            # Top-level subshell (...) or function with subshell body `f() (...)` / `function f (...)`
            is_func_subshell_open = False
            if ch == "(" and m_func_prefix and not (i + 1 < n and cmd[i + 1] == "("):
                # Distinguish `function f() { ... }` from `function f ( ... )`:
                # if `(` is immediately followed by optional whitespace and `)`, it is `()` on the function header.
                k_peek = i + 1
                while k_peek < n and cmd[k_peek] in (" ", "\t"):
                    k_peek += 1
                if not (k_peek < n and cmd[k_peek] == ")"):
                    is_func_subshell_open = True

            if ch == "(" and (compound_prefix_ok or is_func_subshell_open) and not (i + 1 < n and cmd[i + 1] == "("):
                depth = 1
                j = i + 1
                sub_sq = False
                sub_dq = False
                sub_ansic = False
                sub_esc = False
                while j < n and depth > 0:
                    c2 = cmd[j]
                    if sub_ansic:
                        if sub_esc:
                            sub_esc = False
                        elif c2 == "\\":
                            sub_esc = True
                        elif c2 == "'":
                            sub_ansic = False
                    elif sub_esc:
                        sub_esc = False
                    elif c2 == "\\" and not sub_sq:
                        sub_esc = True
                    elif not sub_sq and not sub_dq and c2 == "$" and j + 1 < n and cmd[j + 1] == "'":
                        sub_ansic = True
                        j += 2
                        continue
                    elif c2 == "'" and not sub_dq:
                        sub_sq = not sub_sq
                    elif c2 == '"' and not sub_sq:
                        sub_dq = not sub_dq
                    elif not sub_sq and not sub_dq:
                        if c2 == "#" and (j == i + 1 or cmd[j - 1] in (" ", "\t", "\n", ";", "(", "|", "&")):
                            while j < n and cmd[j] != "\n":
                                j += 1
                            continue
                        if c2 == "(":
                            depth += 1
                        elif c2 == ")":
                            depth -= 1
                    j += 1
                if depth == 0:
                    inner = cmd[i + 1 : j - 1].strip()
                    buf.clear()
                    if is_func_subshell_open:
                        lead_kw = m_func_prefix.group(1)
                        if lead_kw == "!":
                            items.append(["cmd", "!", prev_op, "negate_prefix"])
                        elif lead_kw in ("if", "then", "elif", "else", "do", "while", "until"):
                            items.append(["cmd", lead_kw, prev_op, None])
                            prev_op = None
                        names_raw = m_func_prefix.group(2) or m_func_prefix.group(3) or ""
                        func_names = tuple(names_raw.split())
                        items.append(["funcdef", (func_names, inner, True), prev_op, None])
                    else:
                        if prefix_str == "!":
                            items.append(["cmd", "!", prev_op, "negate_prefix"])
                        elif prefix_str in ("if", "then", "elif", "else", "do", "while", "until"):
                            items.append(["cmd", prefix_str, prev_op, None])
                            prev_op = None
                        if inner:
                            items.append(["subshell", inner, prev_op, None])
                    i = j
                    continue

            # Top-level brace group { ...; } or function def `f() { ...; }` / `function f { ...; }`
            brace_open_ok = (
                (compound_prefix_ok and (i + 1 < n and cmd[i + 1] in (" ", "\t", "\n")))
                or (m_func_prefix is not None)
            )
            if ch == "{" and brace_open_ok:
                depth = 1
                j = i + 1
                sub_sq = False
                sub_dq = False
                sub_ansic = False
                sub_esc = False
                while j < n and depth > 0:
                    c2 = cmd[j]
                    if sub_ansic:
                        if sub_esc:
                            sub_esc = False
                        elif c2 == "\\":
                            sub_esc = True
                        elif c2 == "'":
                            sub_ansic = False
                    elif sub_esc:
                        sub_esc = False
                    elif c2 == "\\" and not sub_sq:
                        sub_esc = True
                    elif not sub_sq and not sub_dq and c2 == "$" and j + 1 < n and cmd[j + 1] == "'":
                        sub_ansic = True
                        j += 2
                        continue
                    elif c2 == "'" and not sub_dq:
                        sub_sq = not sub_sq
                    elif c2 == '"' and not sub_sq:
                        sub_dq = not sub_dq
                    elif not sub_sq and not sub_dq:
                        if c2 == "#" and cmd[j - 1] in (" ", "\t", "\n", ";", "(", "|", "&"):
                            while j < n and cmd[j] != "\n":
                                j += 1
                            continue
                        if c2 == "{":
                            depth += 1
                        elif c2 == "}":
                            depth -= 1
                    j += 1
                if depth == 0:
                    inner = cmd[i + 1 : j - 1].strip()
                    buf.clear()
                    if m_func_prefix is not None:
                        lead_kw = m_func_prefix.group(1)
                        if lead_kw == "!":
                            items.append(["cmd", "!", prev_op, "negate_prefix"])
                        elif lead_kw in ("if", "then", "elif", "else", "do", "while", "until"):
                            items.append(["cmd", lead_kw, prev_op, None])
                            prev_op = None
                        names_raw = m_func_prefix.group(2) or m_func_prefix.group(3) or ""
                        func_names = tuple(names_raw.split())
                        items.append(["funcdef", (func_names, inner, False), prev_op, None])
                    else:
                        if prefix_str == "!":
                            items.append(["cmd", "!", prev_op, "negate_prefix"])
                        elif prefix_str in ("if", "then", "elif", "else", "do", "while", "until"):
                            items.append(["cmd", prefix_str, prev_op, None])
                            prev_op = None
                        if inner:
                            kind_out = "subshell" if coproc_prefix else "group"
                            items.append([kind_out, inner, prev_op, None])
                    i = j
                    continue

            if ch in (";", "\n"):
                flush(ch)
                i += 1
                continue
            if ch == "&":
                if i + 1 < n and cmd[i + 1] == "&":
                    flush("&&")
                    i += 2
                    continue
                prev_c = cmd[i - 1] if i > 0 else ""
                next_c = cmd[i + 1] if i + 1 < n else ""
                if prev_c in (">", "<") or next_c == ">":
                    buf.append(ch)
                    i += 1
                    continue
                flush("&")
                i += 1
                continue
            if ch == "|":
                if i + 1 < n and cmd[i + 1] == "|":
                    flush("||")
                    i += 2
                elif i + 1 < n and cmd[i + 1] == "&":
                    flush("|&")
                    i += 2
                else:
                    flush("|")
                    i += 1
                continue

        buf.append(ch)
        i += 1

    flush(None)
    for sc in substs:
        items.append(["subst", sc, None, None])
    return [tuple(it) for it in items]


SHELL_RESERVED_PREFIXES = {"!", "if", "then", "elif", "else", "do", "while", "until", "coproc"}
MAX_DIR_STATES = 32
MAX_LOOP_ITERS = 8
MAX_TOTAL_LOOP_REENTRIES = 24
ASSIGN_OP_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\[[^\]]*\])?(\+?=)(.*)$", re.DOTALL)
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
IDENT_SCAN_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")
FUNC_DEF_PREFIX_RE = re.compile(
    r"^(?:(if|then|elif|else|do|while|until|!)\s+)?(?:function\s+([A-Za-z_][A-Za-z0-9_.-]*(?:\s+[A-Za-z_][A-Za-z0-9_.-]*)*)(?:\s*\(\s*\))?|([A-Za-z_][A-Za-z0-9_.-]*)\s*\(\s*\))$"
)
PARAM_ASSIGN_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]]*\])?(?:::=|:=|=)")
ZSH_INDIRECT_PARAM_ASSIGN_RE = re.compile(r"\$\{\([^}]*P[^}]*\)[^}]*=")
REDIR_OP_ONLY_RE = re.compile(r"^(?:(?:[0-9]+|\{[A-Za-z_][A-Za-z0-9_]*\})?(?:<<<|<>|<&|>&|>>|>\||<|>)|&>>|&>)$")
REDIR_OP_PREFIX_RE = re.compile(r"^(?:(?:[0-9]+|\{[A-Za-z_][A-Za-z0-9_]*\})?(?:<<<|<>|<&|>&|>>|>\||<|>)|&>>|&>)")


def tokenize(segment):
    """POSIX + Bash ANSI-C ($'...') aware shell word tokenizer."""
    return [_rich_text(rt) for rt in tokenize_rich(segment)]


def strip_shell_prefixes(tokens):
    """Strip leading shell reserved words, `time`, and `case ... in pat)` prefixes."""
    return [_rich_text(rt) for rt in _strip_shell_prefixes_rich([[(t, "u")] for t in tokens])]


def tokenize_rich(segment):
    """Quote-aware shell word tokenizer returning list of [(text, qmode), ...] per word.
    qmode is 'u' (unquoted), 'd' (double-quoted), or 's' (single-quoted / ANSI-C / escaped literal).
    """
    tokens = []
    parts = []
    has_token = False
    i = 0
    n = len(segment)
    in_sq = False
    in_dq = False
    in_ansic = False

    def push(text, qmode):
        if not text:
            return
        if parts and parts[-1][1] == qmode:
            parts[-1] = (parts[-1][0] + text, qmode)
        else:
            parts.append((text, qmode))

    while i < n:
        ch = segment[i]
        if in_ansic:
            if ch == "\\" and i + 1 < n:
                dec, i = decode_ansic_escape(segment, i + 1)
                push(dec, "s")
                continue
            if ch == "'":
                in_ansic = False
                i += 1
                continue
            push(ch, "s")
            i += 1
            continue
        if in_sq:
            if ch == "'":
                in_sq = False
            else:
                push(ch, "s")
            i += 1
            continue
        if in_dq:
            if ch == '"':
                in_dq = False
                i += 1
                continue
            if ch == "\\" and i + 1 < n and segment[i + 1] in ('"', "\\", "$", "`"):
                push(segment[i + 1], "s")
                i += 2
                continue
            push(ch, "d")
            i += 1
            continue
        if ch in (" ", "\t", "\r", "\n"):
            if has_token:
                tokens.append(parts)
                parts = []
                has_token = False
            i += 1
            continue
        if ch == "$" and i + 1 < n and segment[i + 1] == "'":
            in_ansic = True
            has_token = True
            i += 2
            continue
        if ch == "'":
            in_sq = True
            has_token = True
            i += 1
            continue
        if ch == '"':
            in_dq = True
            has_token = True
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            push(segment[i + 1], "s")
            has_token = True
            i += 2
            continue
        push(ch, "u")
        has_token = True
        i += 1

    if has_token:
        tokens.append(parts)
    return tokens


def _rich_text(rt):
    return "".join(t for t, _m in rt)


def _rich_has_expandable_dollar_or_bt(rt):
    for t, m in rt:
        if m in ("u", "d") and ("$" in t or "`" in t):
            return True
    return False


def _rich_slice_after_eq(rt):
    """For a rich token representing NAME=RHS, return the rich parts of RHS."""
    out = []
    seen_eq = False
    for t, m in rt:
        if seen_eq:
            out.append((t, m))
        else:
            pos = t.find("=")
            if pos >= 0:
                seen_eq = True
                tail = t[pos + 1 :]
                if tail:
                    out.append((tail, m))
    return out


def _lookup_shell_var(name, cwd, oldpwd, shell_vars):
    if name == "OLDPWD":
        # Never read OLDPWD from hook os.environ; only trust tracked shell state.
        if shell_vars is not None and "OLDPWD" in shell_vars:
            return shell_vars["OLDPWD"]
        return oldpwd
    if name == "PWD":
        if shell_vars is not None and "PWD" in shell_vars:
            return shell_vars["PWD"]
        return cwd
    if shell_vars is not None and name in shell_vars:
        return shell_vars[name]
    return os.environ.get(name)


def _expand_chunk(chunk, qmode, cwd, oldpwd, shell_vars, for_dir):
    if "`" in chunk:
        return None
    if for_dir and qmode == "u" and any(g in chunk for g in ("*", "?", "[")):
        return None
    out = []
    i = 0
    n = len(chunk)
    while i < n:
        ch = chunk[i]
        if ch != "$":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            if for_dir:
                return None
            out.append("$")
            i += 1
            continue
        nxt = chunk[i + 1]
        if nxt == "(":
            return None
        if nxt == "{":
            close = chunk.find("}", i + 2)
            if close < 0:
                return None
            name = chunk[i + 2 : close]
            if not IDENT_RE.match(name):
                return None
            val = _lookup_shell_var(name, cwd, oldpwd, shell_vars)
            if val is None:
                return None
            if qmode == "u" and any(c in val for c in (" ", "\t", "\n", "*", "?", "[", "]")):
                return None
            out.append(val)
            i = close + 1
            continue
        if nxt.isalpha() or nxt == "_":
            j = i + 2
            while j < n and (chunk[j].isalnum() or chunk[j] == "_"):
                j += 1
            name = chunk[i + 1 : j]
            val = _lookup_shell_var(name, cwd, oldpwd, shell_vars)
            if val is None:
                return None
            if qmode == "u" and any(c in val for c in (" ", "\t", "\n", "*", "?", "[", "]")):
                return None
            out.append(val)
            i = j
            continue
        if nxt in "0123456789@#?-$!*\"'":
            return None
        if for_dir:
            return None
        out.append("$")
        i += 1
    return "".join(out)


def expand_rich_token(rt, cwd, oldpwd=None, shell_vars=None, for_dir=False, expand_tilde=False):
    """Soundly expand a RichToken to a concrete literal string, or None if dynamic/ambiguous."""
    if not rt:
        return ""
    out = []
    for chunk, qmode in rt:
        if qmode == "s":
            out.append(chunk)
        else:
            exp = _expand_chunk(chunk, qmode, cwd, oldpwd, shell_vars, for_dir=for_dir)
            if exp is None:
                return None
            out.append(exp)
    result = "".join(out)
    if (for_dir or expand_tilde) and rt and rt[0][1] == "u" and rt[0][0].startswith("~"):
        first_u = rt[0][0]
        if first_u.startswith("~/") or (first_u == "~" and len(rt) == 1):
            home = _lookup_shell_var("HOME", cwd, oldpwd, shell_vars)
            if not home or not os.path.isabs(home):
                return None
            result = home + result[1:]
        else:
            # Zsh directory-stack / named-dir / mixed-quote tilde forms (`~-`, `~+`, `~1`, `~user`): fail closed.
            return None
    return result


def resolve_dir_rich(base_cwd, oldpwd, shell_vars, rt):
    """Resolve a RichToken cd/pushd target path or return None if dynamic/ambiguous."""
    expanded = expand_rich_token(rt, base_cwd, oldpwd=oldpwd, shell_vars=shell_vars, for_dir=True)
    if not expanded:
        return None
    if not os.path.isabs(expanded):
        cdpath = _lookup_shell_var("CDPATH", base_cwd, oldpwd, shell_vars)
        if cdpath is not None and cdpath != "":
            return None
        if shell_vars is not None and "CDPATH" in shell_vars and shell_vars["CDPATH"] is None:
            return None
    return os.path.abspath(os.path.join(base_cwd, expanded))


def resolve_dir_arg(base_cwd, target, oldpwd=None, shell_vars=None):
    """Resolve a cd/pushd/wrapper target path or return None if dynamic/unresolvable."""
    if target is None:
        home = _lookup_shell_var("HOME", base_cwd, oldpwd, shell_vars)
        if not home or not os.path.isabs(home):
            return None
        return os.path.abspath(home)
    if target == "-" or not target:
        return None
    if target.startswith("~"):
        if target == "~" or target.startswith("~/"):
            home = _lookup_shell_var("HOME", base_cwd, oldpwd, shell_vars)
            if not home or not os.path.isabs(home):
                return None
            expanded = home + target[1:]
        else:
            return None
    else:
        expanded = target
    if "$" in expanded or "`" in expanded:
        expanded = _expand_chunk(expanded, "d", base_cwd, oldpwd, shell_vars, for_dir=True)
        if not expanded:
            return None
    if not os.path.isabs(expanded):
        cdpath = _lookup_shell_var("CDPATH", base_cwd, oldpwd, shell_vars)
        if cdpath is not None and cdpath != "":
            return None
        if shell_vars is not None and "CDPATH" in shell_vars and shell_vars["CDPATH"] is None:
            return None
    return os.path.abspath(os.path.join(base_cwd, expanded))


def _merge_vars(vars_a, vars_b):
    """Conservative merge of two tracked shell variable maps across control-flow branches."""
    merged = {}
    for k in set(vars_a.keys()) | set(vars_b.keys()):
        if k in vars_a and k in vars_b and vars_a[k] is not None and vars_a[k] == vars_b[k]:
            merged[k] = vars_a[k]
        else:
            merged[k] = None
    return merged


def _merge_vars_list(var_maps):
    if not var_maps:
        return {}
    acc = dict(var_maps[0])
    for vm in var_maps[1:]:
        acc = _merge_vars(acc, vm)
    return acc


def _invalidate_all_vars(var_map):
    for k in list(var_map.keys()):
        var_map[k] = None


def _invalidate_oldpwd_and_stack(states, clear_oldpwd=False, clear_stack=False):
    out = set()
    for cwd, oldpwd, stack in states:
        out.add((cwd, None if clear_oldpwd else oldpwd, None if clear_stack else stack))
    return out


def resolve_tmux_pane_cwd(target, server_opts):
    override = os.environ.get("PRE_TOOL_GUARD_TMUX_PANE_PATH")
    if override is not None:
        return override if override.strip() else None
    import subprocess
    cmd = ["tmux"] + list(server_opts) + ["display-message", "-p"]
    if target:
        cmd.extend(["-t", target])
    cmd.append("#{pane_current_path}")
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1.0)
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except TimeoutError:
        raise
    except Exception:
        pass
    return None


DB_SELECTOR_ENV_VARS = {"PGDATABASE", "DATABASE_URL", "PGSERVICE"}
SIMPLE_VAR_REF_RE = re.compile(r"^\$(?:([A-Za-z_][A-Za-z0-9_]*)|\{([A-Za-z_][A-Za-z0-9_]*)\})$")


def _starts_with_unquoted_proc_subst(rt):
    return bool(rt and rt[0][1] == "u" and (rt[0][0].startswith(">(") or rt[0][0].startswith("<(")))


def _has_unquoted_proc_subst(rt):
    return bool(rt and any(qmode == "u" and ("<(" in chunk or ">(" in chunk) for chunk, qmode in rt))


def _consume_proc_subst_end(rich_tokens, idx):
    """Consume a word containing one or more unquoted process substitutions (`>(...)` / `<(...)`)
    starting at `rich_tokens[idx]`, potentially spanning multiple tokens.
    Returns `(end_idx, balanced)`.
    """
    depth = 0
    seen_open = False
    n = len(rich_tokens)
    for j in range(idx, n):
        rt = rich_tokens[j]
        for chunk, qmode in rt:
            if qmode != "u":
                continue
            c_i = 0
            c_n = len(chunk)
            while c_i < c_n:
                if depth == 0:
                    if c_i + 1 < c_n and chunk[c_i] in ("<", ">") and chunk[c_i + 1] == "(":
                        depth = 1
                        seen_open = True
                        c_i += 2
                        continue
                    c_i += 1
                    continue
                ch = chunk[c_i]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                c_i += 1
        if seen_open and depth <= 0:
            return j + 1, (depth == 0)
    return n, False


HARMLESS_FD_DUP_OPS = frozenset({">&", "1>&", "2>&"})
HARMLESS_DEVNULL_OUT_OPS = frozenset({">", "1>", "2>", "&>", ">>", "1>>", "2>>", "&>>", ">|", "1>|", "2>|"})


def _rich_redirection_step_checked(rich_tokens, idx):
    """If `rich_tokens[idx]` starts with an unquoted shell redirection operator,
    return `(tokens_consumed, balanced)`, else `(0, True)`.
    Standalone process substitutions (`<(...)` / `>(...)`) are positional arguments, NOT redirections.
    """
    rt = rich_tokens[idx]
    if not rt or rt[0][1] != "u":
        return 0, True
    first_u = rt[0][0]
    if _starts_with_unquoted_proc_subst(rt):
        return 0, True
    if len(rt) == 1 and REDIR_OP_ONLY_RE.match(first_u):
        if idx + 1 < len(rich_tokens):
            if _has_unquoted_proc_subst(rich_tokens[idx + 1]):
                end_idx, balanced = _consume_proc_subst_end(rich_tokens, idx + 1)
                return end_idx - idx, balanced
            return 2, True
        return 1, True
    m_pref = REDIR_OP_PREFIX_RE.match(first_u)
    if m_pref:
        rest_u = first_u[m_pref.end() :]
        synthetic_head = ([(rest_u, "u")] if rest_u else []) + rt[1:]
        if _has_unquoted_proc_subst(synthetic_head):
            end_idx, balanced = _consume_proc_subst_end([synthetic_head] + rich_tokens[idx + 1 :], 0)
            return end_idx, balanced
        return 1, True
    return 0, True


def _rich_redirection_step(rich_tokens, idx):
    """If `rich_tokens[idx]` starts with an unquoted shell redirection operator, return how many tokens it consumes, else 0."""
    step, _balanced = _rich_redirection_step_checked(rich_tokens, idx)
    return step


def _is_failable_redirection(rich_tokens, idx, step):
    """Return True if the redirection starting at `rich_tokens[idx]` (consuming `step` tokens) can fail at runtime.
    Only pure standard-descriptor duplications (`>&2`, `1>&2`, `2>&1`, `>&1`, etc.) and output redirections
    to literal `/dev/null` (`>/dev/null`, `1>/dev/null`, `2>/dev/null`, `&>/dev/null`, `>>/dev/null`, `2>>/dev/null`, etc.)
    are treated as non-failable.
    """
    if step <= 0 or step > 2:
        return True
    rt = rich_tokens[idx]
    if not rt or rt[0][1] != "u":
        return True
    first_u = rt[0][0]
    if step == 2:
        if len(rt) != 1 or not REDIR_OP_ONLY_RE.match(first_u) or idx + 1 >= len(rich_tokens):
            return True
        op_str = first_u
        target_rt = rich_tokens[idx + 1]
    else:
        if len(rt) == 1 and REDIR_OP_ONLY_RE.match(first_u):
            # Dangling operator with no target.
            return True
        m_pref = REDIR_OP_PREFIX_RE.match(first_u)
        if not m_pref:
            return True
        op_str = m_pref.group(0)
        tail_u = first_u[m_pref.end() :]
        target_rt = ([(tail_u, "u")] if tail_u else []) + rt[1:]
    if not target_rt:
        return True
    if _has_unquoted_proc_subst(target_rt) or _rich_has_expandable_dollar_or_bt(target_rt):
        return True
    target_txt = _rich_text(target_rt)
    if op_str in HARMLESS_FD_DUP_OPS and target_txt in ("1", "2"):
        return False
    if op_str in HARMLESS_DEVNULL_OUT_OPS and target_txt == "/dev/null":
        return False
    return True


def _segment_has_failable_redirection(rich_tokens, attached_heredocs=None):
    """Return True if a command segment has any attached heredoc, process substitution, or failable redirection."""
    if attached_heredocs:
        return True
    i = 0
    n = len(rich_tokens)
    while i < n:
        if _has_unquoted_proc_subst(rich_tokens[i]):
            return True
        step, balanced = _rich_redirection_step_checked(rich_tokens, i)
        if step > 0:
            if not balanced or _is_failable_redirection(rich_tokens, i, step):
                return True
            i += step
            continue
        i += 1
    return False


def _compound_redir_is_failable(content, merged_heredocs=None):
    """Return True if a compound command's trailing redirection segment (`compound_redir`) can fail."""
    rts = tokenize_rich(strip_unquoted_comment(content))
    if not rts:
        return False
    hd_map = merged_heredocs or {}
    i = 0
    n = len(rts)
    while i < n:
        txt = _rich_text(rts[i])
        if txt in hd_map or (txt.startswith("__PRE_TOOL_GUARD_HEREDOC_") and txt.endswith("__")):
            return True
        if _has_unquoted_proc_subst(rts[i]):
            return True
        step, balanced = _rich_redirection_step_checked(rts, i)
        if step <= 0 or not balanced or _is_failable_redirection(rts, i, step):
            return True
        i += step
    return False


def _token_redirection_step(tokens, idx):
    """Plain-token fallback when rich_tokens is unavailable (e.g. after `env -S`)."""
    t = tokens[idx]
    if t.startswith("<(") or t.startswith(">("):
        return 0
    if REDIR_OP_ONLY_RE.match(t):
        if idx + 1 < len(tokens) and ("<(" in tokens[idx + 1] or ">(" in tokens[idx + 1]):
            end_idx, _bal = _consume_proc_subst_end([[(tok, "u")] for tok in tokens], idx + 1)
            return end_idx - idx
        return 2 if idx + 1 < len(tokens) else 1
    m_pref = REDIR_OP_PREFIX_RE.match(t)
    if m_pref:
        rest = t[m_pref.end() :]
        if "<(" in rest or ">(" in rest:
            synth = [[(rest, "u")]] + [[(tok, "u")] for tok in tokens[idx + 1 :]]
            end_idx, _bal = _consume_proc_subst_end(synth, 0)
            return end_idx
        return 1
    return 0


def _expand_cmd_head_rich(rt, cwd, oldpwd, shell_vars):
    """Expand a command-head RichToken using tracked vars/HOME/PWD/OLDPWD.
    Returns a list of concrete token strings, or None if unresolvable/unchanged.
    """
    if not rt or not _rich_has_expandable_dollar_or_bt(rt):
        return None
    # Unquoted single simple var ref (e.g. `CMD="az group"; $CMD delete`) may word-split.
    if len(rt) == 1 and rt[0][1] == "u":
        m = SIMPLE_VAR_REF_RE.match(rt[0][0])
        if m:
            ref = m.group(1) or m.group(2)
            val = _lookup_shell_var(ref, cwd, oldpwd, shell_vars)
            if val is None or any(g in val for g in ("*", "?", "[", "]")):
                return None
            parts = val.split()
            return parts if parts else None
    exp = expand_rich_token(rt, cwd, oldpwd=oldpwd, shell_vars=shell_vars, for_dir=False)
    if not exp:
        return None
    return [exp]


def _strip_redirections_from_tokens(tokens, rich_tokens=None):
    """Return a copy of `tokens` with unquoted shell redirections removed.
    Words containing unquoted process substitutions (`<(...)` / `>(...)`, standalone or embedded)
    are preserved as single positional arguments.
    """
    n = len(tokens)
    rts = rich_tokens if (rich_tokens is not None and len(rich_tokens) == n) else None
    out = []
    i = 0
    while i < n:
        rstep = _rich_redirection_step(rts, i) if rts is not None else _token_redirection_step(tokens, i)
        if rstep:
            i += rstep
            continue
        if rts is not None and _has_unquoted_proc_subst(rts[i]):
            end_idx, _bal = _consume_proc_subst_end(rts, i)
            out.append(" ".join(tokens[i:end_idx]))
            i = end_idx
            continue
        if rts is None and ("<(" in tokens[i] or ">(" in tokens[i]):
            end_idx, _bal = _consume_proc_subst_end([[(tok, "u")] for tok in tokens], i)
            out.append(" ".join(tokens[i:end_idx]))
            i = end_idx
            continue
        out.append(tokens[i])
        i += 1
    return out


def _parse_shell_invocation(tokens, rich_tokens=None):
    """Parse `sh`/`bash`/`zsh` invocation after stripping unquoted redirections.
    Returns dict `{mode: 'script'|'c'|'stdin', script_tokens, c_cmd}` or None if not a shell binary.
    """
    if not tokens or os.path.basename(tokens[0]) not in SHELL_BINARIES:
        return None
    clean = [tokens[0]] + _strip_redirections_from_tokens(
        tokens[1:], rich_tokens=(rich_tokens[1:] if (rich_tokens is not None and len(rich_tokens) == len(tokens)) else None)
    )
    i = 1
    n = len(clean)
    reads_stdin = False
    while i < n:
        t = clean[i]
        if t in ("--", "-", "+"):
            i += 1
            break
        if t in ("--rcfile", "--init-file"):
            i += 2
            continue
        if t.startswith("--"):
            i += 1
            continue
        if (t.startswith("-") or t.startswith("+")) and len(t) > 1:
            flags = t[1:]
            o_count = sum(1 for ch in flags if ch in ("o", "O"))
            if t.startswith("-") and "c" in flags:
                c_idx = i + 1 + o_count
                return {
                    "mode": "c",
                    "script_tokens": None,
                    "c_cmd": clean[c_idx] if c_idx < n else None,
                }
            if t.startswith("-") and "s" in flags:
                reads_stdin = True
            i += 1 + o_count
            continue
        break
    if reads_stdin or i >= n:
        return {"mode": "stdin", "script_tokens": None, "c_cmd": None}
    return {"mode": "script", "script_tokens": clean[i:], "c_cmd": None}


def _unwrap_shell_script_tokens(tokens, rich_tokens=None):
    """If `tokens` invokes a shell binary on a script file (not `-c` / stdin), return the script tokens, else None."""
    parsed = _parse_shell_invocation(tokens, rich_tokens=rich_tokens)
    if not parsed or parsed["mode"] != "script":
        return None
    return parsed["script_tokens"]


def _record_env_assign(env_map, token, expansion_env, rich_token=None, cwd=None, oldpwd=None, shell_vars=None):
    if "=" not in token:
        return
    key, val = token.split("=", 1)
    rhs_rt = _rich_slice_after_eq(rich_token) if rich_token is not None else None
    if rhs_rt is not None:
        leading_tilde = bool(rhs_rt and rhs_rt[0][1] == "u" and rhs_rt[0][0].startswith("~"))
        is_home_tilde = leading_tilde and (
            rhs_rt[0][0].startswith("~/") or (rhs_rt[0][0] == "~" and len(rhs_rt) == 1)
        )
    else:
        leading_tilde = val.startswith("~")
        is_home_tilde = val == "~" or val.startswith("~/")

    if leading_tilde:
        if is_home_tilde:
            # Handle Bash (ambient HOME) vs Zsh (preceding prefix HOME) divergence soundly.
            homes = set()
            amb_home = _lookup_shell_var("HOME", cwd, oldpwd, shell_vars)
            homes.add(amb_home if (amb_home and os.path.isabs(amb_home)) else None)
            if expansion_env and "HOME" in expansion_env:
                for h in expansion_env["HOME"]:
                    homes.add(h if (h and os.path.isabs(h)) else None)
            if None in homes or len(homes) != 1:
                env_map[key] = set(env_map.get(key, ())) | {None}
                return
            home = next(iter(homes))
            val = home + val[1:]
        else:
            # Other unquoted tilde forms (`~user/...`, `~-`, `~+`, `~1`): unknown/fail-closed.
            env_map[key] = set(env_map.get(key, ())) | {None}
            return

    if rhs_rt is not None and not _rich_has_expandable_dollar_or_bt(rhs_rt):
        env_map[key] = {val}
        return

    m = SIMPLE_VAR_REF_RE.match(val)
    if m:
        ref = m.group(1) or m.group(2)
        if ref in expansion_env:
            env_map[key] = set(expansion_env[ref])
            return
        if shell_vars is not None and ref in shell_vars and shell_vars[ref] is not None:
            env_map[key] = {shell_vars[ref]}
            return
        # Unresolved reference: retain any prior known candidate values
        env_map[key] = set(env_map.get(key, ())) | {val}
        return
    if "$" in val or "`" in val:
        # Try sound tracked expansion when rich_token is available (e.g. `S=~/$SUB` with known SUB).
        if rhs_rt is not None and shell_vars is not None:
            exp = expand_rich_token(rhs_rt, cwd, oldpwd=oldpwd, shell_vars=shell_vars, for_dir=False, expand_tilde=True)
            if exp is not None:
                env_map[key] = {exp}
                return
        # Unresolved shell expansion: keep prior candidates so known targets are never erased
        env_map[key] = set(env_map.get(key, ())) | {val}
        return
    env_map[key] = {val}


def unwrap_tokens(tokens, cwd, inherited_wrappers=None, inherited_env=None, oldpwd=None, shell_vars=None, rich_tokens=None, return_rts=False):
    """Unwrap env assignments, leading redirections, tracked command-head vars, and exec wrappers.
    Returns (tokens, wrappers_seen, env_map, effective_cwd, err) or 6-tuple with remaining rich_tokens when return_rts=True.
    """
    wrappers = set(inherited_wrappers or ())
    expansion_env = {k: set(v) for k, v in (inherited_env or {}).items()}
    env_map = {k: set(v) for k, v in expansion_env.items()}
    eff_cwd = cwd
    tokens = list(tokens)
    idx = 0
    n = len(tokens)
    rts = list(rich_tokens) if (rich_tokens is not None and len(rich_tokens) == n) else None

    def _ret_u(toks_out, err_out=None, rts_out=None):
        if return_rts:
            return toks_out, wrappers, env_map, eff_cwd, err_out, rts_out
        return toks_out, wrappers, env_map, eff_cwd, err_out

    def _resolve_wrapper_dir(base_dir, arg_idx, attached_val=None):
        if attached_val is not None:
            if rts is not None and arg_idx < len(rts):
                return resolve_dir_rich(base_dir, oldpwd, shell_vars, _rich_slice_after_eq(rts[arg_idx]))
            return resolve_dir_arg(base_dir, attached_val, oldpwd=oldpwd, shell_vars=shell_vars)
        if rts is not None and arg_idx < len(rts):
            return resolve_dir_rich(base_dir, oldpwd, shell_vars, rts[arg_idx])
        return resolve_dir_arg(base_dir, tokens[arg_idx], oldpwd=oldpwd, shell_vars=shell_vars)

    while idx < n:
        rstep = _rich_redirection_step(rts, idx) if (rts is not None and idx < len(rts)) else _token_redirection_step(tokens, idx)
        if rstep:
            idx += rstep
            continue

        tok = tokens[idx]
        if ENV_ASSIGN_RE.match(tok) and (rts is None or (rts[idx] and rts[idx][0][1] == "u" and "=" in rts[idx][0][0])):
            # Shell prefix assignments evaluate left-to-right against prior prefix assignments.
            _record_env_assign(
                env_map,
                tok,
                env_map,
                rich_token=(rts[idx] if rts is not None and idx < len(rts) else None),
                cwd=eff_cwd,
                oldpwd=oldpwd,
                shell_vars=shell_vars,
            )
            idx += 1
            continue

        if rts is not None and idx < len(rts) and _rich_has_expandable_dollar_or_bt(rts[idx]):
            expanded_head = _expand_cmd_head_rich(rts[idx], eff_cwd, oldpwd, shell_vars)
            if expanded_head:
                tokens = tokens[:idx] + expanded_head + tokens[idx + 1 :]
                rts = rts[:idx] + [[(t_exp, "s")] for t_exp in expanded_head] + rts[idx + 1 :]
                n = len(tokens)
                continue

        base = os.path.basename(tok)

        if base == "env":
            wrappers.add("env")
            idx += 1
            while idx < n:
                t = tokens[idx]
                if t == "--":
                    idx += 1
                    break
                if t in ("-i", "--ignore-environment", "-"):
                    env_map.clear()
                    idx += 1
                    continue
                if t in ("-u", "--unset") and idx + 1 < n:
                    env_map.pop(tokens[idx + 1], None)
                    idx += 2
                    continue
                if t.startswith("-u") and len(t) > 2:
                    env_map.pop(t[2:], None)
                    idx += 1
                    continue
                if t.startswith("--unset="):
                    env_map.pop(t.split("=", 1)[1], None)
                    idx += 1
                    continue
                if t == "-C" and idx + 1 < n:
                    resolved = _resolve_wrapper_dir(eff_cwd, idx + 1)
                    if not resolved:
                        return _ret_u([], "Cannot determine execution directory for `env -C`.")
                    eff_cwd = resolved
                    idx += 2
                    continue
                if t == "-S" and idx + 1 < n:
                    # Splice split string tokens back into token stream
                    spliced = tokenize(tokens[idx + 1])
                    tokens = tokens[:idx] + spliced + tokens[idx + 2 :]
                    n = len(tokens)
                    rts = None
                    break
                if ENV_ASSIGN_RE.match(t):
                    _record_env_assign(
                        env_map,
                        t,
                        expansion_env,
                        rich_token=(rts[idx] if rts is not None and idx < len(rts) else None),
                        cwd=eff_cwd,
                        oldpwd=oldpwd,
                        shell_vars=shell_vars,
                    )
                    idx += 1
                    continue
                if t.startswith("-"):
                    idx += 1
                    continue
                break
            continue

        if base == "command":
            # `command -v` / `command -V` inspects PATH only, does not execute
            look = idx + 1
            is_query = False
            while look < n and tokens[look].startswith("-") and tokens[look] != "--":
                if "v" in tokens[look][1:] or "V" in tokens[look][1:]:
                    is_query = True
                    break
                look += 1
            if is_query:
                break
            wrappers.add("command")
            idx += 1
            while idx < n:
                t = tokens[idx]
                if t == "--":
                    idx += 1
                    break
                if t.startswith("-"):
                    idx += 1
                    continue
                break
            continue

        if base in ("timeout", "gtimeout"):
            wrappers.add("timeout")
            idx += 1
            kill_after_val = None
            signal_val = None
            duration_val = None
            has_foreground = False
            after_double_dash = False
            while idx < n:
                t = tokens[idx]
                if not after_double_dash and t == "--":
                    after_double_dash = True
                    idx += 1
                    continue
                if not after_double_dash:
                    if t == "--foreground":
                        has_foreground = True
                        idx += 1
                        continue
                    if t in ("-k", "--kill-after") and idx + 1 < n:
                        kill_after_val = tokens[idx + 1]
                        idx += 2
                        continue
                    if t.startswith("--kill-after="):
                        kill_after_val = t.split("=", 1)[1]
                        idx += 1
                        continue
                    if t.startswith("-k") and len(t) > 2:
                        kill_after_val = t[2:]
                        idx += 1
                        continue
                    if t in ("-s", "--signal") and idx + 1 < n:
                        signal_val = tokens[idx + 1]
                        idx += 2
                        continue
                    if t.startswith("--signal="):
                        signal_val = t.split("=", 1)[1]
                        idx += 1
                        continue
                    if t.startswith("-s") and len(t) > 2:
                        signal_val = t[2:]
                        idx += 1
                        continue
                    if t.startswith("-"):
                        idx += 1
                        continue
                # First positional argument to timeout/gtimeout is duration
                duration_val = t
                idx += 1
                break
            kill_sig_ok = (signal_val or "").upper() in ("KILL", "SIGKILL", "9")
            if not has_foreground and is_positive_duration(duration_val):
                if kill_sig_ok:
                    wrappers.add("timeout_kill")
                    wrappers.add("timeout_kill_group")
                elif is_positive_duration(kill_after_val):
                    wrappers.add("timeout_kill")
            continue

        if base == "nice":
            wrappers.add("nice")
            idx += 1
            while idx < n:
                t = tokens[idx]
                if t == "--":
                    idx += 1
                    break
                if t in ("-n", "--adjustment"):
                    idx += 2
                    continue
                if t.startswith("-"):
                    idx += 1
                    continue
                break
            continue

        if base == "caffeinate":
            wrappers.add("caffeinate")
            idx += 1
            while idx < n:
                t = tokens[idx]
                if t == "--":
                    idx += 1
                    break
                if t in ("-t", "-w"):
                    idx += 2
                    continue
                if t.startswith("-"):
                    idx += 1
                    continue
                break
            continue

        if base in ("sudo", "doas"):
            wrappers.add(base)
            idx += 1
            sudo_shell = False
            arg_flags = ("-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-T", "-U") if base == "sudo" else ("-u", "-C")
            while idx < n:
                t = tokens[idx]
                if t == "--":
                    idx += 1
                    break
                if t in arg_flags:
                    idx += 2
                    continue
                if base == "sudo" and (
                    t in ("-s", "-i", "--shell", "--login")
                    or (t.startswith("-") and not t.startswith("--") and ("s" in t[1:] or "i" in t[1:]))
                ):
                    sudo_shell = True
                    idx += 1
                    continue
                if ENV_ASSIGN_RE.match(t):
                    _record_env_assign(
                        env_map,
                        t,
                        expansion_env,
                        rich_token=(rts[idx] if rts is not None and idx < len(rts) else None),
                        cwd=eff_cwd,
                        oldpwd=oldpwd,
                        shell_vars=shell_vars,
                    )
                    idx += 1
                    continue
                if t.startswith("-"):
                    idx += 1
                    continue
                break
            if sudo_shell and idx >= n:
                return _ret_u(["sh"], None, [[("sh", "u")]])
            continue

        if base in SIMPLE_WRAPPERS:
            wrappers.add(base)
            idx += 1
            while idx < n:
                t = tokens[idx]
                if t == "--":
                    idx += 1
                    break
                if base == "exec" and t == "-a":
                    idx += 2
                    continue
                if base == "xargs" and t in ("-I", "-n", "-P", "-L", "-d", "-E", "-s", "-J", "-R"):
                    idx += 2
                    continue
                if t.startswith("-"):
                    idx += 1
                    continue
                break
            continue

        if base == "mise":
            # Support global flags before exec/x, e.g. `mise -C /path exec -- mix test`
            j = idx + 1
            mise_cwd = eff_cwd
            while j < n:
                t = tokens[j]
                if t in ("-C", "--cd") and j + 1 < n:
                    resolved = _resolve_wrapper_dir(mise_cwd, j + 1)
                    if not resolved:
                        return _ret_u([], "Cannot determine execution directory for `mise -C`.")
                    mise_cwd = resolved
                    j += 2
                    continue
                if t.startswith("-C="):
                    resolved = _resolve_wrapper_dir(mise_cwd, j, attached_val=t[3:])
                    if not resolved:
                        return _ret_u([], "Cannot determine execution directory for `mise -C`.")
                    mise_cwd = resolved
                    j += 1
                    continue
                if t.startswith("--cd="):
                    resolved = _resolve_wrapper_dir(mise_cwd, j, attached_val=t[5:])
                    if not resolved:
                        return _ret_u([], "Cannot determine execution directory for `mise --cd`.")
                    mise_cwd = resolved
                    j += 1
                    continue
                if t in ("-E", "--env", "--profile") and j + 1 < n:
                    j += 2
                    continue
                if t.startswith("-"):
                    j += 1
                    continue
                break
            if j < n and tokens[j] in ("exec", "x"):
                wrappers.add("mise")
                eff_cwd = mise_cwd
                idx = j + 1
                while idx < n:
                    t = tokens[idx]
                    if t == "--":
                        idx += 1
                        break
                    if t in ("-C", "--cd") and idx + 1 < n:
                        resolved = _resolve_wrapper_dir(eff_cwd, idx + 1)
                        if not resolved:
                            return _ret_u([], "Cannot determine execution directory for `mise exec -C`.")
                        eff_cwd = resolved
                        idx += 2
                        continue
                    if t.startswith("-"):
                        idx += 1
                        continue
                    if "@" in t and "--" in tokens[idx:]:
                        idx += 1
                        continue
                    break
                continue

        if base == "direnv" and idx + 2 < n and tokens[idx + 1] == "exec":
            # direnv exec <dir> <cmd> loads env from <dir> but executes <cmd> in caller's cwd!
            wrappers.add("direnv")
            idx += 3
            continue

        break

    return _ret_u(tokens[idx:], None, (rts[idx:] if rts is not None else None))


def is_data_command(tokens):
    if not tokens:
        return True
    base = os.path.basename(tokens[0])
    if base in ALWAYS_DATA_COMMANDS:
        return True
    if base == "command":
        # Reaches here only for `command -v` / `command -V`
        return True
    if base == "find":
        return not any(t in ("-exec", "-execdir", "-ok", "-okdir") for t in tokens[1:])
    if base == "awk":
        joined = " ".join(tokens[1:])
        return "system(" not in joined and "|" not in joined
    if base == "sed":
        return not any(re.search(r"(^|[^a-zA-Z])e($|\s|;)", t) for t in tokens[1:] if not t.startswith("-"))
    if base == "git":
        i = 1
        while i < len(tokens):
            t = tokens[i]
            if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
                i += 2
                continue
            if t.startswith("-"):
                i += 1
                continue
            return t in GIT_DATA_SUBCOMMANDS
    if base == "gh" and len(tokens) > 1:
        return tokens[1] in GH_DATA_SUBCOMMANDS
    return False


def parse_tmux_subcommand(tokens):
    """Parse global tmux options before subcommand. Returns (sub, rest_tokens, server_opts)."""
    server_opts = []
    i = 1
    n = len(tokens)
    while i < n:
        t = tokens[i]
        if t in ("-L", "-S") and i + 1 < n:
            server_opts.extend([t, tokens[i + 1]])
            i += 2
            continue
        if t in ("-f", "-c", "-T") and i + 1 < n:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        return t, tokens[i + 1 :], server_opts
    return None, [], server_opts


def split_tmux_send_keys(args):
    """
    Parse `tmux send-keys` arguments.
    Returns (target, commands_list, error_reason).
    Splits on embedded or trailing Enter/C-m/KPEnter/C-j/newline into separate submitted commands.
    """
    target = None
    keys = []
    i = 0
    n = len(args)
    while i < n:
        t = args[i]
        if t == "--":
            keys.extend(args[i + 1 :])
            break
        if t == "-H":
            return target, [], "Refusing `tmux send-keys -H` (hex key bytes cannot be verified by guardrails)."
        if t in ("-t", "-N") and i + 1 < n:
            if t == "-t":
                target = args[i + 1]
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        keys.append(t)
        i += 1

    # Split key stream into submitted command lines on Enter tokens or embedded newlines
    lines = []
    cur = []
    enter_tokens = {"Enter", "C-m", "KPEnter", "C-j", "KP_Enter"}
    for k in keys:
        if k in enter_tokens:
            if cur:
                lines.append(" ".join(cur))
                cur = []
        elif "\n" in k or "\r" in k:
            parts = re.split(r"[\r\n]+", k)
            for idx_p, part in enumerate(parts):
                if part:
                    cur.append(part)
                if idx_p < len(parts) - 1 and cur:
                    lines.append(" ".join(cur))
                    cur = []
        else:
            cur.append(k)
    if cur:
        lines.append(" ".join(cur))
    return target, lines, None


def extract_subpayloads(tokens, cwd, prev_op, wrappers, attached_heredocs=None, heredoc_map=None, stdin_heredocs=None, rich_tokens=None):
    """Extract list of (payload_cmd, payload_cwd, inherited_wrappers, error_reason, child_stdin_heredocs)."""
    if not tokens:
        return []
    base = os.path.basename(tokens[0])
    results = []
    effective_stdin = list(attached_heredocs or []) or list(stdin_heredocs or [])

    if base in SHELL_BINARIES:
        # For shell wrappers that can spawn descendants, GNU `timeout -k` exits early if the wrapper
        # dies on SIGTERM before grace elapses; only `-s KILL` (`timeout_kill_group`) survives into child shells.
        shell_wrappers = {w for w in wrappers if w != "timeout_kill"}
        if "timeout_kill_group" in shell_wrappers:
            shell_wrappers.add("timeout_kill")
        parsed_shell = _parse_shell_invocation(tokens, rich_tokens=rich_tokens)
        mode = parsed_shell["mode"] if parsed_shell else "stdin"
        if mode == "c":
            if parsed_shell["c_cmd"] is not None:
                results.append((parsed_shell["c_cmd"], cwd, shell_wrappers, None, effective_stdin))
        elif mode == "stdin":
            if effective_stdin and heredoc_map:
                for tok in effective_stdin:
                    entry = heredoc_map.get(tok)
                    body = entry["body"] if isinstance(entry, dict) else (entry or "")
                    if body.strip():
                        results.append((body, cwd, shell_wrappers, None, None))
            elif not effective_stdin and prev_op in ("|", "|&"):
                # Piped input into sh/bash/zsh cannot be safely inspected in a guarded repo
                if load_policy(find_git_root(cwd), {}):
                    results.append(
                        (None, None, None, f"Piping commands into `{base}` is blocked in guarded repositories.", None)
                    )
        return results

    if base == "eval" and len(tokens) > 1:
        eval_wrappers = {w for w in wrappers if w != "timeout_kill"}
        if "timeout_kill_group" in eval_wrappers:
            eval_wrappers.add("timeout_kill")
        results.append((" ".join(tokens[1:]), cwd, eval_wrappers, None, effective_stdin))
        return results

    if base in ("source", ".") and effective_stdin and heredoc_map:
        if any("/dev/stdin" in t or "/dev/fd/0" in t for t in tokens[1:]):
            for tok in effective_stdin:
                entry = heredoc_map.get(tok)
                body = entry["body"] if isinstance(entry, dict) else (entry or "")
                if body.strip():
                    results.append((body, cwd, wrappers, None, None))
            return results

    if base == "find":
        i = 1
        while i < len(tokens):
            if tokens[i] in ("-exec", "-execdir", "-ok", "-okdir"):
                sub = []
                j = i + 1
                while j < len(tokens) and tokens[j] not in (";", "+"):
                    sub.append(tokens[j])
                    j += 1
                if sub:
                    results.append((" ".join(sub), cwd, wrappers, None))
                i = j + 1
                continue
            i += 1
        return results

    if base == "awk":
        joined = " ".join(tokens[1:])
        if "system(" in joined:
            if load_policy(find_git_root(cwd), {}):
                results.append((None, None, None, "`awk` calling `system(...)` is blocked in guarded repositories."))
        return results

    if base == "tmux" and len(tokens) > 1:
        sub, rest, server_opts = parse_tmux_subcommand(tokens)
        if sub in ("new-session", "new"):
            i = 0
            pos = []
            sess_cwd = cwd
            detached = False
            tmux_val_opts = ("-s", "-n", "-t", "-c", "-x", "-y", "-e", "-F", "-f")
            while i < len(rest):
                t = rest[i]
                if t == "--":
                    pos.extend(rest[i + 1 :])
                    break
                if t.startswith("-") and not t.startswith("--") and len(t) > 1:
                    consumed_next = False
                    for idx_o, ch_o in enumerate(t[1:]):
                        if ch_o == "d":
                            detached = True
                        if f"-{ch_o}" in tmux_val_opts:
                            attached_val = t[idx_o + 2 :]
                            if attached_val:
                                opt_val = attached_val
                            elif i + 1 < len(rest):
                                opt_val = rest[i + 1]
                                consumed_next = True
                            else:
                                opt_val = None
                            if ch_o == "c" and opt_val is not None:
                                resolved = resolve_dir_arg(sess_cwd, opt_val)
                                if not resolved:
                                    results.append((None, None, None, "Cannot resolve `-c` directory for `tmux new-session`.", None, False))
                                    return results
                                sess_cwd = resolved
                            break
                    i += 2 if consumed_next else 1
                    continue
                if t.startswith("--"):
                    i += 1
                    continue
                # Stop parsing tmux options at the first shell-command argument so command flags stay intact!
                pos.extend(rest[i:])
                break
            if pos:
                # Only detached (`-d`) tmux sessions detach from tool stdio; attached sessions stay foreground.
                results.append((" ".join(pos), sess_cwd, wrappers, None, None, not detached))
        elif sub == "send-keys":
            target, lines, err = split_tmux_send_keys(rest)
            if err:
                results.append((None, None, None, err, None, False))
                return results
            if lines:
                pane_cwd = resolve_tmux_pane_cwd(target, server_opts)
                if not pane_cwd:
                    results.append((
                        None,
                        None,
                        None,
                        f"Cannot resolve target tmux pane working directory for `tmux send-keys` (target={target or 'current'}); refusing fail-closed.",
                        None,
                        False,
                    ))
                else:
                    # Join submitted lines with `\n` so sequential `cd` / `pushd`
                    # commands across tmux submissions propagate cwd forward.
                    results.append(("\n".join(lines), pane_cwd, set(), None, None, False))
    return results


def scan_stdio_redirections(segment, initial_stdout="tool", initial_stderr="tool"):
    """
    Quote-aware, left-to-right shell file-descriptor tracker across stdout, stderr, and any
    duplicated fds (e.g. `3>&1`). Resolves `/dev/stdout`, `/dev/stderr`, `/dev/fd/N`, and
    `/proc/self/fd/N` aliases against live fd states.
    Returns (stdout_state, stderr_state, fds_dict) where states are 'tool' | 'pipe' | 'tty' | 'file' | 'closed'.
    """
    s = strip_unquoted_comment(segment)
    n = len(s)
    i = 0
    in_sq = False
    in_dq = False
    in_ansic = False
    esc = False
    fds = {0: "stdin", 1: initial_stdout, 2: initial_stderr}
    latest_named = {}
    named_seq = 0

    def read_target(pos):
        while pos < n and s[pos] in (" ", "\t"):
            pos += 1
        t_sq = False
        t_dq = False
        t_esc = False
        chars = []
        while pos < n:
            c = s[pos]
            if t_esc:
                chars.append(c)
                t_esc = False
                pos += 1
                continue
            if c == "\\" and not t_sq:
                t_esc = True
                pos += 1
                continue
            if c == "'" and not t_dq:
                t_sq = not t_sq
                pos += 1
                continue
            if c == '"' and not t_sq:
                t_dq = not t_dq
                pos += 1
                continue
            if not t_sq and not t_dq and c in (" ", "\t", ";", "&", "|", "<", ">", "(", ")", "\n"):
                break
            chars.append(c)
            pos += 1
        return "".join(chars), pos

    def resolve_target(target):
        if not target:
            return "tool"
        if target in ("/dev/tty", "/dev/console"):
            return "tty"
        if target in ("/dev/stdout", "/dev/fd/1", "/proc/self/fd/1"):
            return fds.get(1, "tool")
        if target in ("/dev/stderr", "/dev/fd/2", "/proc/self/fd/2"):
            return fds.get(2, "tool")
        m_fd = re.match(r"^/(?:dev|proc/self)/fd/([0-9]+)$", target)
        if m_fd:
            return fds.get(int(m_fd.group(1)), "tool")
        return "file"

    def apply_dup(dst_fd, target):
        if target == "-":
            fds[dst_fd] = "closed"
        elif target.isdigit():
            fds[dst_fd] = fds.get(int(target), "tool")
        else:
            fds[dst_fd] = "tool"

    while i < n:
        ch = s[i]
        if in_ansic:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == "'":
                in_ansic = False
            i += 1
            continue
        if esc:
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            esc = True
            i += 1
            continue
        if not in_sq and not in_dq and ch == "$" and i + 1 < n and s[i + 1] == "'":
            in_ansic = True
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if not in_sq and not in_dq:
            # `&>` / `&>>` redirects both stdout and stderr
            if ch == "&" and i + 1 < n and s[i + 1] == ">":
                j = i + 2
                if j < n and s[j] in (">", "|"):
                    j += 1
                target, i = read_target(j)
                dest = resolve_target(target)
                fds[1] = dest
                fds[2] = dest
                continue
            # Named-fd redirection `{var}>...` / `{var}<&...` / `{var}<>...` at token boundary.
            # Each opening allocation creates a new fd (earlier ones survive reassignment);
            # `{var}>&-` / `{var}<&-` closes only the latest allocation stored in `var`.
            if ch == "{" and (i == 0 or s[i - 1] in (" ", "\t", ";", "(", "{", "|", "&")):
                m_nfd = re.match(r"^\{([A-Za-z_][A-Za-z0-9_]*)\}(<>|<&|>[>|&]?)", s[i:])
                if m_nfd:
                    var_name = m_nfd.group(1)
                    op_n = m_nfd.group(2)
                    j = i + len(m_nfd.group(0))
                    if op_n in (">&", "<&"):
                        target, i = read_target(j)
                        if target == "-":
                            prev_key = latest_named.get(var_name)
                            if prev_key is not None:
                                fds[prev_key] = "closed"
                        else:
                            named_seq += 1
                            fd_key = f"named:{var_name}#{named_seq}"
                            latest_named[var_name] = fd_key
                            apply_dup(fd_key, target)
                    else:
                        target, i = read_target(j)
                        named_seq += 1
                        fd_key = f"named:{var_name}#{named_seq}"
                        latest_named[var_name] = fd_key
                        fds[fd_key] = resolve_target(target)
                    continue
            # Explicit numeric fd `<digits>>`, `<digits><&`, or `<digits><>` at token boundary
            if ch.isdigit() and (i == 0 or s[i - 1] in (" ", "\t", ";", "(", "{", "|", "&")):
                k = i
                while k < n and s[k].isdigit():
                    k += 1
                if k < n and s[k] == ">":
                    fd_num = int(s[i:k])
                    j = k + 1
                    if j < n and s[j] in (">", "|"):
                        j += 1
                    if j < n and s[j] == "&":
                        target, i = read_target(j + 1)
                        apply_dup(fd_num, target)
                        continue
                    target, i = read_target(j)
                    fds[fd_num] = resolve_target(target)
                    continue
                if k + 1 < n and s[k] == "<" and s[k + 1] == "&":
                    fd_num = int(s[i:k])
                    target, i = read_target(k + 2)
                    apply_dup(fd_num, target)
                    continue
                if k + 1 < n and s[k] == "<" and s[k + 1] == ">":
                    fd_num = int(s[i:k])
                    target, i = read_target(k + 2)
                    fds[fd_num] = resolve_target(target)
                    continue
            # Bare `<>` opens fd 0 read-write (never stdout fd 1)
            if ch == "<" and i + 1 < n and s[i + 1] == ">":
                target, i = read_target(i + 2)
                fds[0] = resolve_target(target)
                continue
            if ch == ">":
                j = i + 1
                if j < n and s[j] in (">", "|"):
                    j += 1
                if j < n and s[j] == "&":
                    target, i = read_target(j + 1)
                    if target == "-":
                        fds[1] = "closed"
                    elif target.isdigit():
                        fds[1] = fds.get(int(target), "tool")
                    elif target:
                        dest = resolve_target(target)
                        fds[1] = dest
                        fds[2] = dest
                    else:
                        fds[1] = "tool"
                    continue
                target, i = read_target(j)
                fds[1] = resolve_target(target)
                continue
        i += 1

    return fds[1], fds[2], fds


def _is_redirection_only(segment):
    toks = tokenize(strip_unquoted_comment(segment))
    if not toks:
        return False
    # If every token is a redirection operator or target, strip_shell_prefixes returns empty
    i = 0
    while i < len(toks):
        t = toks[i]
        if re.match(r"^(?:\d*[<>]+&?-?|&>>?)$", t):
            i += 2 if not t.endswith("-") else 1
            continue
        if re.match(r"^(?:\d*[<>]+&?\S+|&>>?\S+)$", t):
            i += 1
            continue
        return False
    return True


def _has_positive_int(val):
    return bool(val and val.isdigit() and int(val) > 0)


def _nvim_has_all_window_exit(args):
    all_quit_cmds = {"qa", "qa!", "qall", "qall!"}
    i = 0
    n = len(args)
    while i < n:
        t = args[i]
        if t in ("+qa", "+qa!", "+qall", "+qall!"):
            return True
        if t.startswith("+"):
            body = t[1:].strip()
            parts = [p.strip() for p in re.split(r"[|\n]+", body) if p.strip()]
            if parts and parts[-1] in all_quit_cmds:
                return True
        if t in ("-c", "--cmd") and i + 1 < n:
            body = args[i + 1].strip()
            parts = [p.strip() for p in re.split(r"[|\n]+", body) if p.strip()]
            if parts and parts[-1] in all_quit_cmds:
                return True
            i += 2
            continue
        i += 1
    return False


def _git_parse_subcommand(tokens):
    """Return (subcmd, subargs, inline_editor_override)."""
    i = 1
    n = len(tokens)
    inline_editor = None
    while i < n:
        t = tokens[i]
        if t == "-c" and i + 1 < n:
            kv = tokens[i + 1]
            if kv.lower().startswith("core.editor="):
                inline_editor = kv.split("=", 1)[1].strip()
            i += 2
            continue
        if t in ("-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env") and i + 1 < n:
            i += 2
            continue
        if t.startswith("-"):
            if t.lower().startswith("--config-env="):
                pass
            i += 1
            continue
        return t, tokens[i + 1 :], inline_editor
    return None, [], inline_editor


def _extract_positional_args(args, value_opts):
    """Return positional arguments skipping options and their values, stopping option parsing at `--`."""
    pos = []
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--":
            pos.extend(args[i + 1 :])
            break
        if a in value_opts and i + 1 < n:
            i += 2
            continue
        if a.startswith("--") and "=" in a:
            i += 1
            continue
        # Handle attached single-letter value options like `-ndefault` or `-fcompose.yml`
        if a.startswith("-") and not a.startswith("--") and len(a) > 2 and a[:2] in value_opts:
            i += 1
            continue
        if a.startswith("-"):
            i += 1
            continue
        pos.append(a)
        i += 1
    return pos


def _has_flag_before_ddash(args, long_flags, short_chars, value_opts=(), bool_false_ok=False, opt_attached_opts=()):
    """Check if any long flag or short-option character appears before `--`, skipping value-option operands."""
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--":
            break
        if a in long_flags:
            return True
        matched_eq = False
        for lf in long_flags:
            if lf.startswith("--") and a.startswith(lf + "="):
                val = a.split("=", 1)[1].strip().lower()
                if bool_false_ok and val in ("false", "0", "no"):
                    matched_eq = True
                    break
                return True
        if matched_eq:
            i += 1
            continue
        if a in value_opts and i + 1 < n:
            i += 2
            continue
        if a.startswith("-") and not a.startswith("--"):
            if len(a) >= 4 and a[2] == "=" and a[1] in short_chars:
                val = a[3:].strip().lower()
                if bool_false_ok and val in ("false", "0", "no"):
                    i += 1
                    continue
                return True
            if len(a) > 2 and a[:2] in value_opts:
                i += 1
                continue
            for idx_c, ch in enumerate(a[1:]):
                if ch in short_chars:
                    return True
                if f"-{ch}" in opt_attached_opts:
                    # Optional attached value (e.g. `git rebase -Skid`): stop scanning this token, do NOT consume next token.
                    break
                if f"-{ch}" in value_opts:
                    if idx_c == len(a) - 2 and i + 1 < n:
                        i += 1
                    break
        i += 1
    return False


def _extract_positional_before_ddash(args, value_opts):
    """Return positional arguments that appear BEFORE `--` (so pathspecs after `--` are not subcommands)."""
    pos = []
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--":
            break
        if a in value_opts and i + 1 < n:
            i += 2
            continue
        if a.startswith("--") and "=" in a:
            i += 1
            continue
        if a.startswith("-") and not a.startswith("--") and len(a) > 2 and a[:2] in value_opts:
            i += 1
            continue
        if a.startswith("-"):
            i += 1
            continue
        pos.append(a)
        i += 1
    return pos


def evaluate_hang_guardrails(tokens, wrappers, raw_segment, prev_op, next_op, harness, env_map=None):
    """Conservative built-in hang prevention for foreground tool-attached commands."""
    if not tokens:
        return None

    base = os.path.basename(tokens[0])
    args = tokens[1:]
    has_kill_timeout = "timeout_kill" in wrappers
    platform = os.environ.get("PRE_TOOL_GUARD_PLATFORM") or sys.platform

    # Rule 1a: Interactive editors (check finite flags ONLY before `--`; `-v` on vim/nano is interactive!)
    if base in ("vim", "vi"):
        if has_kill_timeout or _has_flag_before_ddash(args, ("--version", "--help"), {"h"}, ("-u", "-i", "-c", "-S", "-s", "-w", "-W", "-T")):
            return None
        return (
            "deny",
            f"[hang-interactive-editor] `{base}` waits indefinitely on terminal input in agent shells. "
            "Use instead: file editing tools or non-interactive scripting.",
        )

    if base == "nano":
        if has_kill_timeout or _has_flag_before_ddash(args, ("--version", "--help"), {"V", "h"}, ("-f", "-o", "-Q", "-r", "-s", "-T", "-C", "-Y")):
            return None
        return (
            "deny",
            "[hang-interactive-editor] `nano` waits indefinitely on terminal input in agent shells. "
            "Use instead: file editing tools or non-interactive scripting.",
        )

    if base == "nvim":
        if has_kill_timeout or _has_flag_before_ddash(args, ("--version", "--help"), {"v", "h"}, ("-u", "-i", "-c", "--cmd", "-S", "-s", "-w", "-W", "-l")):
            return None
        if _has_flag_before_ddash(args, ("--headless",), set(), ("-u", "-i", "-c", "--cmd", "-S")) and _nvim_has_all_window_exit(args):
            return None
        return (
            "deny",
            "[hang-interactive-editor] `nvim` without `--headless` + all-window exit (`+qa`) or a kill-enforced `timeout -k` hangs in agent shells. "
            "Use instead: file editing tools, `nvim --headless ... +qa`, or wrap with `timeout -k 5 30`.",
        )

    # Rule 1b: Interactive monitors
    if base == "htop":
        if has_kill_timeout or _has_flag_before_ddash(args, ("--version", "--help"), {"V", "h"}, ("-d", "-u", "-p", "-s", "-F")):
            return None
        return (
            "deny",
            "[hang-interactive-monitor] `htop` runs interactively until quit. "
            "Use instead: `ps aux` or `top -l 1` (macOS) / `top -bn1` (Linux).",
        )

    if base == "top":
        if has_kill_timeout or _has_flag_before_ddash(args, ("--help", "--version"), {"h", "v"}):
            return None
        finite_top = False
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--":
                break
            if platform == "darwin":
                if a == "-l" and i + 1 < len(args) and _has_positive_int(args[i + 1]):
                    finite_top = True
                    break
                if a.startswith("-l") and len(a) > 2 and _has_positive_int(a[2:]):
                    finite_top = True
                    break
            else:
                if a in ("-n", "--iterations") and i + 1 < len(args) and _has_positive_int(args[i + 1]):
                    finite_top = True
                    break
                if a.startswith("-n") and len(a) > 2 and _has_positive_int(a[2:]):
                    finite_top = True
                    break
                if a.startswith("--iterations=") and _has_positive_int(a.split("=", 1)[1]):
                    finite_top = True
                    break
                if a.startswith("-") and not a.startswith("--") and "n" in a[1:]:
                    idx_n = a.find("n", 1)
                    rest_n = a[idx_n + 1 :]
                    if rest_n and _has_positive_int(rest_n):
                        finite_top = True
                        break
                    if not rest_n and i + 1 < len(args) and _has_positive_int(args[i + 1]):
                        finite_top = True
                        break
            i += 1
        if finite_top:
            return None
        hint = "`top -l 1`" if platform == "darwin" else "`top -bn1`"
        return (
            "deny",
            f"[hang-interactive-monitor] `top` without a platform-valid finite sample limit runs indefinitely. "
            f"Use instead: {hint} or `ps aux`.",
        )

    # Rule 1c: Interactive pagers (exempt only when final stdout goes to a pipe or non-terminal file)
    if base in ("less", "more", "man"):
        if has_kill_timeout or _has_flag_before_ddash(args, ("--version", "--help"), {"V", "h"}):
            return None
        # `|&` applies implicit `2>&1` AFTER explicit redirections, so scan with initial_stderr="tool".
        init_out = "pipe" if next_op in ("|", "|&") else "tool"
        stdout_state, _stderr_state, _fds = scan_stdio_redirections(
            raw_segment, initial_stdout=init_out, initial_stderr="tool"
        )
        if stdout_state in ("pipe", "file"):
            return None
        alt = "`cat` / `head` / `tail`" if base in ("less", "more") else "`man <page> | col -b`"
        return (
            "deny",
            f"[hang-interactive-pager] `{base}` with terminal stdout waits for interactive input. "
            f"Use instead: {alt} or pipe/redirect stdout to a non-terminal destination.",
        )

    # Rule 1d: Git interactive modes (+ Gemini non-Zsh commit fallback)
    if base == "git":
        subcmd, subargs, inline_editor = _git_parse_subcommand(tokens)
        if subcmd and not has_kill_timeout:
            if subcmd == "rebase":
                # Note: `--rebase-merges`, `--empty`, `-S`, and `-C` take optional/attached values, NOT a separate next token.
                rebase_val_opts = ("-X", "--strategy-option", "-s", "--strategy", "--onto", "-x", "--exec")
                if _has_flag_before_ddash(subargs, ("--interactive",), {"i"}, rebase_val_opts, opt_attached_opts=("-S", "-C")):
                    return (
                        "deny",
                        "[hang-interactive-git] `git rebase -i` launches an interactive editor. "
                        "Use instead: non-interactive Git commands (`git rebase`, `git cherry-pick`, `git reset`).",
                    )
            elif subcmd in ("add", "checkout", "reset", "restore"):
                git_val_opts = ("-b", "-B", "--orphan", "-s", "--source", "--conflict", "--pathspec-from-file", "--chmod")
                if _has_flag_before_ddash(subargs, ("--patch", "--interactive"), {"p", "i"}, git_val_opts):
                    return (
                        "deny",
                        f"[hang-interactive-git] `git {subcmd}` with `-p`/`-i` waits for interactive hunks. "
                        "Use instead: pass explicit file paths or non-interactive flags.",
                    )
            elif subcmd == "stash":
                # Only args BEFORE `--` can name a stash subcommand; `git stash -p -- file` is implicit `push`.
                stash_pos = _extract_positional_before_ddash(subargs, ("-m", "--message", "--pathspec-from-file"))
                stash_action = stash_pos[0] if stash_pos else None
                if stash_action in (None, "push", "save"):
                    if _has_flag_before_ddash(subargs, ("--patch", "--interactive"), {"p", "i"}, ("-m", "--message", "--pathspec-from-file")):
                        return (
                            "deny",
                            "[hang-interactive-git] `git stash` with `-p`/`-i` waits for interactive hunks. "
                            "Use instead: pass explicit file paths or non-interactive flags.",
                        )
            elif harness == "gemini" and subcmd == "commit":
                # Note: `-u` takes an optional attached value (`-uno`), NOT a separate next token.
                commit_sep_val_opts = ("-c", "--reedit-message", "--author", "--date", "-t", "--template", "--cleanup", "--pathspec-from-file", "--squash")
                has_msg = False
                has_fixup_no_edit = False
                has_help = False
                explicit_edit = None  # True for `-e`/`--edit`, False for `--no-edit` (last wins)
                ci = 0
                while ci < len(subargs):
                    ca = subargs[ci]
                    if ca == "--":
                        break
                    if ca in ("--help", "-h"):
                        has_help = True
                    elif ca in ("--edit",):
                        explicit_edit = True
                    elif ca == "--no-edit":
                        explicit_edit = False
                    elif ca in ("--message", "--file", "--reuse-message"):
                        has_msg = True
                        if ci + 1 < len(subargs):
                            ci += 2
                            continue
                    elif ca.startswith(("--message=", "--file=", "--reuse-message=")):
                        has_msg = True
                    elif ca == "--fixup":
                        if ci + 1 < len(subargs):
                            fval = subargs[ci + 1]
                            if not fval.startswith(("amend:", "reword:")):
                                has_fixup_no_edit = True
                            ci += 2
                            continue
                    elif ca.startswith("--fixup="):
                        fval = ca.split("=", 1)[1]
                        if not fval.startswith(("amend:", "reword:")):
                            has_fixup_no_edit = True
                    elif ca in commit_sep_val_opts and ci + 1 < len(subargs):
                        ci += 2
                        continue
                    elif ca.startswith("-") and not ca.startswith("--") and len(ca) > 1:
                        consumed_next_c = False
                        for idx_c, ch_c in enumerate(ca[1:]):
                            if ch_c == "h":
                                has_help = True
                            elif ch_c == "e":
                                explicit_edit = True
                            elif ch_c in ("m", "F", "C"):
                                has_msg = True
                                if idx_c == len(ca) - 2 and ci + 1 < len(subargs):
                                    consumed_next_c = True
                                break
                            elif f"-{ch_c}" in ("-c", "-t"):
                                if idx_c == len(ca) - 2 and ci + 1 < len(subargs):
                                    consumed_next_c = True
                                break
                            elif ch_c in ("u", "S"):
                                # `-u` (`-uno`) and `-S` (`-S<keyid>`) take optional attached values, never a separate next token.
                                break
                        ci += 2 if consumed_next_c else 1
                        continue
                    ci += 1

                if has_help or explicit_edit is False or ((has_msg or has_fixup_no_edit) and explicit_edit is not True):
                    return None

                # Resolve Git's effective editor in exact `git var GIT_EDITOR` precedence:
                # 1) GIT_EDITOR (inline or env), 2) `-c core.editor=...`,
                # 3) VISUAL (skipped by Git when effective TERM == "dumb"), 4) EDITOR.
                def _env_var_state(var_name):
                    if env_map and var_name in env_map:
                        vals = [v for v in env_map[var_name] if v]
                        if vals:
                            return True, all(v in NON_INTERACTIVE_EDITORS for v in vals)
                    ev = os.environ.get(var_name, "")
                    if ev:
                        return True, ev in NON_INTERACTIVE_EDITORS
                    return False, False

                # Git skips VISUAL when TERM is unset or equals "dumb" (but NOT when TERM="" explicitly).
                # If an inline assignment leaves multiple candidate TERM values, treat TERM as
                # possibly both dumb and non-dumb so neither VISUAL nor EDITOR can fail open.
                term_can_be_dumb = False
                term_can_be_non_dumb = False
                if env_map and "TERM" in env_map:
                    tvals = env_map["TERM"]
                    if not tvals:
                        term_can_be_dumb = True
                        term_can_be_non_dumb = True
                    else:
                        term_can_be_dumb = any(v == "dumb" for v in tvals)
                        term_can_be_non_dumb = any(v != "dumb" for v in tvals)
                elif "TERM" not in os.environ:
                    term_can_be_dumb = True
                elif os.environ["TERM"] == "dumb":
                    term_can_be_dumb = True
                else:
                    term_can_be_non_dumb = True

                def _resolve_editor_for_term(skip_visual):
                    for source_kind in ("GIT_EDITOR", "core.editor", "VISUAL", "EDITOR"):
                        if source_kind == "VISUAL" and skip_visual:
                            continue
                        if source_kind == "core.editor":
                            if inline_editor is not None and inline_editor != "":
                                return inline_editor in NON_INTERACTIVE_EDITORS
                        else:
                            is_set, is_safe = _env_var_state(source_kind)
                            if is_set:
                                return is_safe
                    return False

                checks = []
                if term_can_be_dumb:
                    checks.append(_resolve_editor_for_term(skip_visual=True))
                if term_can_be_non_dumb:
                    checks.append(_resolve_editor_for_term(skip_visual=False))
                non_interactive_ed = bool(checks) and all(checks)

                if not non_interactive_ed:
                    return (
                        "deny",
                        "[hang-interactive-git] `git commit` without `-m`/`-F`/`--no-edit` (or with `--edit`) may open an interactive editor under Gemini CLI. "
                        'Use instead: `git commit -m "<message>"` or `git commit --no-edit`.',
                    )
        return None

    # Rule 2: Unbounded follow / watch commands
    if base == "tail":
        if _has_flag_before_ddash(args, ("--follow",), {"f", "F"}, ("-n", "--lines", "-c", "--bytes", "-s", "--sleep-interval", "--pid")) and not has_kill_timeout:
            return (
                "deny",
                "[hang-unbounded-watch] `tail -f`/`-F` runs indefinitely without a kill-enforced deadline. "
                "Use instead: `tail -n 100 <file>` or `timeout -k 5 60 tail -f <file>`.",
            )
        return None

    if base == "gh":
        gh_pos = _extract_positional_args(args, ("-R", "--repo", "--hostname"))
        if len(gh_pos) >= 2 and gh_pos[0] == "run" and gh_pos[1] == "watch" and not has_kill_timeout:
            return (
                "deny",
                "[hang-unbounded-watch] `gh run watch` has no built-in timeout and can hang indefinitely on queued or approval-gated runs. "
                "Use instead: non-blocking `gh run view <id>` / `gh run list --limit 5` checks (or a short bounded `timeout -k 10 60 gh run watch <id> --exit-status` only if brief blocking wait is required).",
            )
        return None

    if base in ("docker", "podman"):
        docker_val_opts = (
            "-c", "--context", "-H", "--host", "--config", "-l", "--log-level",
            "--tlscacert", "--tlscert", "--tlskey",
            "-f", "--file", "-p", "--project-name", "--env-file", "--profile", "--project-directory",
            "--since", "--until", "-n", "--tail",
        )
        d_pos = _extract_positional_args(args, docker_val_opts)
        is_logs = (len(d_pos) >= 1 and d_pos[0] == "logs") or (
            len(d_pos) >= 2 and d_pos[0] in ("compose", "container") and d_pos[1] == "logs"
        )
        if is_logs:
            logs_idx = next((idx_a for idx_a, tok in enumerate(args) if tok == "logs"), -1)
            after_logs = args[logs_idx + 1 :] if logs_idx >= 0 else []
            if _has_flag_before_ddash(after_logs, ("--follow",), {"f"}, ("--since", "--until", "-n", "--tail"), bool_false_ok=True) and not has_kill_timeout:
                return (
                    "deny",
                    f"[hang-unbounded-watch] `{base} logs -f` streams indefinitely without a kill-enforced deadline. "
                    f"Use instead: `{base} logs --tail 200` or `timeout -k 5 60 {base} logs -f ...`.",
                )
        return None

    if base == "kubectl":
        k_val_opts = (
            "-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user",
            "-s", "--server", "--as", "--as-group", "--token", "--request-timeout",
            "-o", "--output", "-l", "--selector", "-c", "--container", "--since", "--since-time", "--tail",
        )
        k_pos = _extract_positional_args(args, k_val_opts)
        k_sub = k_pos[0] if k_pos else None
        if k_sub == "logs" and _has_flag_before_ddash(args, ("--follow",), {"f"}, k_val_opts, bool_false_ok=True) and not has_kill_timeout:
            return (
                "deny",
                "[hang-unbounded-watch] `kubectl logs -f` streams indefinitely without a kill-enforced deadline. "
                "Use instead: drop `-f` or wrap with `timeout -k 5 60 kubectl logs -f ...`.",
            )
        if k_sub == "get" and _has_flag_before_ddash(args, ("--watch", "--watch-only"), {"w"}, k_val_opts, bool_false_ok=True) and not has_kill_timeout:
            return (
                "deny",
                "[hang-unbounded-watch] `kubectl get -w/--watch` runs indefinitely without a kill-enforced deadline. "
                "Use instead: drop `-w`/`--watch` or wrap with `timeout -k 5 60 kubectl get ...`.",
            )
        return None

    return None


def evaluate_policy(tokens, wrappers, raw_segment, policy, env_map=None, extra_cmd_strs=None, rich_tokens=None):
    """Returns (decision, reason) or None."""
    if not policy or not tokens:
        return None

    unwrapped_str = " ".join(tokens)
    candidate_strs = [unwrapped_str]
    allow_candidates = [unwrapped_str]
    script_toks = _unwrap_shell_script_tokens(tokens, rich_tokens=rich_tokens)
    if script_toks:
        script_str = " ".join(script_toks)
        if script_str not in candidate_strs:
            candidate_strs.append(script_str)
        if script_str not in allow_candidates:
            allow_candidates.append(script_str)
        base_script_str = f"{os.path.basename(tokens[0])} {script_str}"
        if base_script_str not in candidate_strs:
            candidate_strs.append(base_script_str)
        if base_script_str not in allow_candidates:
            allow_candidates.append(base_script_str)
    if extra_cmd_strs:
        for s in extra_cmd_strs:
            if s and s not in candidate_strs:
                candidate_strs.append(s)
            if s and s not in allow_candidates:
                allow_candidates.append(s)

    db_env_tokens = []
    for k, vals in (env_map or {}).items():
        if k in DB_SELECTOR_ENV_VARS:
            for v in vals:
                if v:
                    db_env_tokens.extend(v.split())
    clean_raw = strip_unquoted_comment(raw_segment)
    if clean_raw and clean_raw not in allow_candidates:
        allow_candidates.append(clean_raw)
    data_cmd = is_data_command(tokens)
    best = None

    def record(decision, reason):
        nonlocal best
        if decision == "deny":
            best = ("deny", reason)
        elif decision == "ask" and best is None:
            best = ("ask", reason)

    for rule in policy["rules"]:
        allow_res = rule["allow_res"]
        if any(rx.search(cand) for rx in allow_res for cand in allow_candidates):
            continue

        matched = False
        req = rule["require_wrapper"]
        if req:
            if os.path.basename(tokens[0]) in req["commands"] and req["wrapper"] not in wrappers:
                matched = True
        else:
            if data_cmd and not rule["match_data_commands"]:
                continue
            if any(rule["cmd_re"].search(cand) for cand in candidate_strs) or any(
                rule["cmd_re"].search(tok) for tok in db_env_tokens
            ):
                matched = True

        if matched:
            msg = f"[{rule['id']}] {rule['reason']}"
            if rule["instead"]:
                msg += f" Use instead: {rule['instead']}"
            record(rule["decision"], msg)
            if best and best[0] == "deny":
                return best

    return best


def merge_decisions(worst, res):
    if not res:
        return worst
    if res[0] == "deny":
        return res
    if res[0] == "ask" and worst is None:
        return res
    return worst


def _find_case_arm_rparen(text):
    """Return index of an unmatched case-arm `)` terminator in `text`, or -1 if none.
    Tracks `$(...)` / `$((...))` nesting so `S=$(pwd)` is never mistaken for a case pattern.
    """
    if not text or ")" not in text or text.endswith("()"):
        return -1
    n = len(text)
    i = 0
    # Optional POSIX leading `(` in case patterns like `(a)` or `(a)cmd` (not `((` or `()`).
    if text[0] == "(" and not text.startswith("((") and not text.startswith("()"):
        i = 1
    depth = 0
    while i < n:
        ch = text[i]
        if ch == "$" and i + 1 < n and text[i + 1] == "(":
            depth += 1
            i += 2
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            if depth == 0:
                return i
            depth -= 1
            i += 1
            continue
        i += 1
    return -1


def _rich_slice_after_idx(rt, cut_idx):
    """Return the RichToken slice strictly after character index `cut_idx`."""
    out = []
    pos = 0
    target = cut_idx + 1
    for t, m in rt:
        end = pos + len(t)
        if end > target:
            start_in_t = max(0, target - pos)
            tail = t[start_in_t:]
            if tail:
                out.append((tail, m))
        pos = end
    return out


def _find_param_assign_vars(rich_tokens):
    """Find variable names mutated by `${NAME=...}`, `${NAME:=...}`, `${NAME::=...}` in unquoted/double-quoted chunks.
    Returns `(var_names: set[str], invalidate_all: bool)`.
    """
    mutated = set()
    inv_all = False
    for rt in rich_tokens:
        for chunk, qmode in rt:
            if qmode == "s" or "${" not in chunk:
                continue
            if ZSH_INDIRECT_PARAM_ASSIGN_RE.search(chunk):
                inv_all = True
            for m in PARAM_ASSIGN_RE.finditer(chunk):
                mutated.add(m.group(1))
    return mutated, inv_all


def _strip_shell_prefixes_rich(rich_tokens, in_case=False):
    """Parallel to strip_shell_prefixes, preserving RichToken quote modes.
    Only strips case-arm patterns inside an active `case` context (`in_case=True` or after `case ... in`).
    """
    toks = list(rich_tokens)
    local_in_case = in_case
    while toks:
        head = _rich_text(toks[0])
        if head in SHELL_RESERVED_PREFIXES:
            toks = toks[1:]
            continue
        if head == "time":
            toks = toks[1:]
            while toks and _rich_text(toks[0]) in ("-p", "--"):
                toks = toks[1:]
            continue
        if head == "case":
            texts = [_rich_text(rt) for rt in toks]
            if "in" in texts[1:]:
                in_idx = texts.index("in", 1)
                rest = toks[in_idx + 1 :]
                found_arm = False
                for k, rt in enumerate(rest):
                    t = _rich_text(rt)
                    rp = _find_case_arm_rparen(t)
                    if rp >= 0:
                        after_rt = _rich_slice_after_idx(rt, rp)
                        toks = ([after_rt] if after_rt else []) + rest[k + 1 :]
                        found_arm = True
                        local_in_case = False
                        break
                    if t == ")":
                        toks = rest[k + 1 :]
                        found_arm = True
                        local_in_case = False
                        break
                if found_arm:
                    continue
            break
        if local_in_case:
            rp = _find_case_arm_rparen(head)
            if rp >= 0:
                after_rt = _rich_slice_after_idx(toks[0], rp)
                toks = ([after_rt] if after_rt else []) + toks[1:]
                local_in_case = False
                continue
            if len(toks) >= 2 and _rich_text(toks[1]) == ")" and not ASSIGN_OP_RE.match(head):
                toks = toks[2:]
                local_in_case = False
                continue
        break
    return toks


def _split_leading_assigns_rich(rich_tokens):
    """Split leading VAR=val / VAR+=val / VAR[k]=val rich tokens (skipping interleaved leading redirections)
    from remaining command tokens.
    """
    assigns = []
    idx = 0
    n = len(rich_tokens)
    while idx < n:
        rstep = _rich_redirection_step(rich_tokens, idx)
        if rstep:
            idx += rstep
            continue
        rt = rich_tokens[idx]
        txt = _rich_text(rt)
        # Only treat as assignment if the variable name + '=' prefix is unquoted.
        if ASSIGN_OP_RE.match(txt) and rt and rt[0][1] == "u" and "=" in rt[0][0]:
            assigns.append(rt)
            idx += 1
            continue
        break
    return assigns, rich_tokens[idx:]


def _strip_builtin_prefixes_rich(rich_tokens):
    """Strip leading `builtin`, `nocorrect`, `noglob`, and execution `command` prefixes.
    Returns (remaining_rich_tokens, is_command_lookup).
    """
    toks = list(rich_tokens)
    while toks:
        head = _rich_text(toks[0])
        if head in ("nocorrect", "noglob"):
            toks = toks[1:]
            continue
        if head == "builtin":
            toks = toks[1:]
            if toks and _rich_text(toks[0]) == "--":
                toks = toks[1:]
            continue
        if head == "command":
            j = 1
            is_lookup = False
            while j < len(toks):
                arg = _rich_text(toks[j])
                if arg == "--":
                    j += 1
                    break
                if arg in ("-v", "-V"):
                    is_lookup = True
                    j += 1
                    continue
                if arg == "-p":
                    j += 1
                    continue
                if arg.startswith("-") and len(arg) > 1 and set(arg[1:]) <= {"p", "v", "V"}:
                    if "v" in arg[1:] or "V" in arg[1:]:
                        is_lookup = True
                    j += 1
                    continue
                break
            if is_lookup:
                return toks, True
            toks = toks[j:]
            continue
        break
    return toks, False


def _apply_var_assignments(assign_rts, states, var_map, exported_vars=None, mark_export=False, invalidate_only=False):
    """Apply rich assignment tokens to `(states, var_map)` in-place; returns updated `states`."""
    cur_states = states
    for rt in assign_rts:
        txt = _rich_text(rt)
        m = ASSIGN_OP_RE.match(txt)
        if not m:
            continue
        var_name, subscript, op = m.group(1), m.group(2), m.group(3)
        if mark_export and exported_vars is not None:
            exported_vars.add(var_name)
        if invalidate_only or subscript or op == "+=":
            var_map[var_name] = None
            if var_name == "OLDPWD":
                cur_states = _invalidate_oldpwd_and_stack(cur_states, clear_oldpwd=True)
            continue
        rhs_rt = _rich_slice_after_eq(rt)
        vals = set()
        failed = False
        for cwd, oldpwd, _stack in cur_states:
            exp = expand_rich_token(rhs_rt, cwd, oldpwd=oldpwd, shell_vars=var_map, for_dir=False, expand_tilde=True)
            if exp is None:
                failed = True
                break
            vals.add(exp)
        if failed or len(vals) != 1:
            var_map[var_name] = None
            if var_name == "OLDPWD":
                cur_states = _invalidate_oldpwd_and_stack(cur_states, clear_oldpwd=True)
        else:
            val = next(iter(vals))
            if var_name == "OLDPWD":
                var_map.pop("OLDPWD", None)
                new_states = set()
                for cwd, _old, stack in cur_states:
                    new_states.add((cwd, val, stack))
                cur_states = new_states
            else:
                var_map[var_name] = val
    return cur_states


def _record_builtin_var_mutation(cmd_rts, states, var_map, exported_vars, invalidate_only=False, defined_funcs=None):
    """Handle variable-mutating builtins (`export`, `local`, `typeset`, `declare`, `readonly`,
    `unset`, `read`, `vared`, `mapfile`, `readarray`, `getopts`, `printf -v`, `let`, `((...))`).
    Returns `(handled_no_external_cmd: bool, updated_states)`.
    """
    if not cmd_rts:
        return False, states
    head = os.path.basename(_rich_text(cmd_rts[0]))
    args_rts = cmd_rts[1:]
    args = [_rich_text(rt) for rt in args_rts]

    if head in ("export", "local", "typeset", "declare", "readonly"):
        has_flag = False
        has_nameref = False
        idx = 0
        while idx < len(args):
            a = args[idx]
            if a == "--":
                idx += 1
                break
            if a.startswith("-") or a.startswith("+"):
                if "n" in a[1:] and head in ("local", "typeset", "declare"):
                    has_nameref = True
                has_flag = True
                idx += 1
                continue
            break
        if has_nameref:
            _invalidate_all_vars(var_map)
            states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
        for rt, a in zip(args_rts[idx:], args[idx:]):
            if _rich_has_expandable_dollar_or_bt(rt) and "=" not in a:
                _invalidate_all_vars(var_map)
                states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                continue
            m = ASSIGN_OP_RE.match(a)
            if m:
                if has_flag or invalidate_only:
                    vname = m.group(1)
                    var_map[vname] = None
                    if vname == "OLDPWD":
                        states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                    if head == "export":
                        exported_vars.add(vname)
                else:
                    states = _apply_var_assignments(
                        [rt], states, var_map, exported_vars=exported_vars, mark_export=(head == "export"), invalidate_only=False
                    )
            elif IDENT_RE.match(a):
                if head == "export":
                    exported_vars.add(a)
                if head in ("local", "typeset", "declare") or has_flag or invalidate_only:
                    var_map[a] = None
                    if a == "OLDPWD":
                        states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
        return True, states

    if head == "unset":
        idx = 0
        unset_func = False
        unset_var = False
        while idx < len(args):
            a = args[idx]
            if a == "--":
                idx += 1
                break
            if a.startswith("-") and len(a) > 1:
                if "f" in a[1:]:
                    unset_func = True
                if "v" in a[1:]:
                    unset_var = True
                idx += 1
                continue
            break
        if unset_func and not unset_var:
            if defined_funcs is not None:
                for rt, a in zip(args_rts[idx:], args[idx:]):
                    if _rich_has_expandable_dollar_or_bt(rt):
                        for fn_k in defined_funcs:
                            defined_funcs[fn_k]["maybe"] = True
                    elif a in defined_funcs:
                        if invalidate_only:
                            defined_funcs[a]["maybe"] = True
                        else:
                            defined_funcs.pop(a, None)
        else:
            for rt, a in zip(args_rts[idx:], args[idx:]):
                if _rich_has_expandable_dollar_or_bt(rt) or not IDENT_RE.match(a):
                    _invalidate_all_vars(var_map)
                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                    if not unset_var and defined_funcs is not None:
                        for fn_k in defined_funcs:
                            defined_funcs[fn_k]["maybe"] = True
                else:
                    var_map[a] = None
                    if a == "OLDPWD":
                        states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                    if not unset_var and defined_funcs is not None and a in defined_funcs:
                        defined_funcs[a]["maybe"] = True
        return True, states

    if head in ("read", "vared", "mapfile", "readarray", "getopts"):
        idx = 0
        has_explicit_target = False
        saw_dynamic_target = False

        def _invalidate_cand(cand_rt, cand_txt, explicit=False):
            nonlocal states, has_explicit_target, saw_dynamic_target
            cand = cand_txt.split("?", 1)[0]
            if _rich_has_expandable_dollar_or_bt(cand_rt):
                _invalidate_all_vars(var_map)
                states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                saw_dynamic_target = True
            elif IDENT_RE.match(cand):
                var_map[cand] = None
                if cand == "OLDPWD":
                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                if explicit:
                    has_explicit_target = True

        if head == "getopts":
            # `getopts optstring varname [args...]`
            if len(args) >= 2:
                v = args[1]
                if _rich_has_expandable_dollar_or_bt(args_rts[1]) or not IDENT_RE.match(v):
                    _invalidate_all_vars(var_map)
                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                else:
                    var_map[v] = None
                    if v == "OLDPWD":
                        states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                var_map["OPTARG"] = None
                var_map["OPTIND"] = None
            return True, states

        if head == "read":
            # Distinguish Bash+Zsh no-arg flags (`-r`, `-s`, `-e`, `-E`, `-q`, `-z`, `-A`) from
            # unambiguous arg-taking flags (`-d`, `-u`, `-N`, `-i`) and `-a array`.
            # For Bash/Zsh divergent or optional-arg or unknown flags (`-p`, `-k`, `-t`, `-n`, etc.),
            # conservatively invalidate any following identifier token too WITHOUT counting it as an
            # explicit target (so implicit `REPLY` is still invalidated when Bash treats it as a prompt/opt-arg).
            strict_arg_chars = {"d", "u", "N", "i"}
            no_arg_chars = {"r", "s", "e", "E", "q", "z", "A"}
            while idx < len(args):
                a = args[idx]
                if a == "--":
                    idx += 1
                    break
                if a.startswith("-") and len(a) > 1 and not a.startswith("--"):
                    flags = a[1:]
                    consumed_next = False
                    ambiguous = False
                    for fi, ch in enumerate(flags):
                        if ch in no_arg_chars:
                            continue
                        if ch == "a":
                            rest_flag = flags[fi + 1 :]
                            if rest_flag:
                                if IDENT_RE.match(rest_flag):
                                    var_map[rest_flag] = None
                                    if rest_flag == "OLDPWD":
                                        states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                                    has_explicit_target = True
                                else:
                                    _invalidate_all_vars(var_map)
                                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                                    saw_dynamic_target = True
                            elif idx + 1 < len(args):
                                _invalidate_cand(args_rts[idx + 1], args[idx + 1], explicit=True)
                                consumed_next = True
                            break
                        if ch in strict_arg_chars:
                            if fi == len(flags) - 1 and idx + 1 < len(args):
                                consumed_next = True
                            break
                        # Ambiguous/optional-arg/unknown flag (e.g. `-p`, `-k`, `-t`, `-n`, `-X`).
                        if fi == len(flags) - 1:
                            ambiguous = True
                        break
                    if ambiguous and idx + 1 < len(args) and not args[idx + 1].startswith("-"):
                        _invalidate_cand(args_rts[idx + 1], args[idx + 1], explicit=False)
                        idx += 2
                    else:
                        idx += 2 if consumed_next else 1
                    continue
                if a.startswith("--"):
                    if idx + 1 < len(args) and not args[idx + 1].startswith("-"):
                        _invalidate_cand(args_rts[idx + 1], args[idx + 1], explicit=False)
                        idx += 2
                    else:
                        idx += 1
                    continue
                break
        else:
            # `mapfile`, `readarray`, `vared`
            skip_val_opts = (
                {"-d", "-n", "-O", "-s", "-u", "-C", "-c"}
                if head in ("mapfile", "readarray")
                else {"-p", "-r", "-M", "-m", "-i", "-f"}
            )
            while idx < len(args):
                a = args[idx]
                if a == "--":
                    idx += 1
                    break
                if a in skip_val_opts and idx + 1 < len(args):
                    idx += 2
                    continue
                if a.startswith("-") and len(a) > 1:
                    idx += 1
                    continue
                break

        for rt, a in zip(args_rts[idx:], args[idx:]):
            _invalidate_cand(rt, a, explicit=True)
        if not has_explicit_target or saw_dynamic_target:
            var_map["MAPFILE" if head in ("mapfile", "readarray") else "REPLY"] = None
        return True, states

    if head == "printf":
        idx = 0
        while idx < len(args):
            a = args[idx]
            if a == "--":
                break
            if a == "-v" and idx + 1 < len(args):
                v = args[idx + 1]
                if _rich_has_expandable_dollar_or_bt(args_rts[idx + 1]) or not IDENT_RE.match(v):
                    _invalidate_all_vars(var_map)
                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                else:
                    var_map[v] = None
                    if v == "OLDPWD":
                        states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                break
            if a.startswith("-v") and len(a) > 2:
                v = a[2:]
                if IDENT_RE.match(v):
                    var_map[v] = None
                    if v == "OLDPWD":
                        states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                else:
                    _invalidate_all_vars(var_map)
                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                break
            idx += 1
        return False, states

    if head == "let" or _rich_text(cmd_rts[0]).startswith("(("):
        full_txt = " ".join(_rich_text(rt) for rt in cmd_rts)
        for ident in IDENT_SCAN_RE.findall(full_txt):
            if ident in var_map or ident == "OLDPWD":
                var_map[ident] = None
                if ident == "OLDPWD":
                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
        return True, states

    return False, states


def _collect_loop_mutations(items, start_idx, known_funcs=None):
    """Pre-scan items from a loop opener (`for`/`select`/`while`/`until`) through its matching `done`
    to find all variables mutated or directories changed across loop iterations.
    Returns `(mutated_vars: set[str], invalidate_all: bool, has_dir_change: bool)`.
    """
    mutated = set()
    invalidate_all = False
    has_dir_change = False
    depth = 0
    local_funcs = set(known_funcs or ())

    def scan_items(item_list, s_idx, track_depth):
        nonlocal invalidate_all, has_dir_change, depth
        case_depth = 0
        for k in range(s_idx, len(item_list)):
            kind, content, _p, _n = item_list[k]
            if kind == "funcdef":
                fnames, _fbody, _fsub = content
                local_funcs.update(fnames)
                continue
            if kind == "group":
                scan_items(split_top_level(content), 0, False)
                continue
            if kind != "cmd":
                continue
            rts = tokenize_rich(content)
            if not rts:
                continue
            pvars, pinv = _find_param_assign_vars(rts)
            if pinv:
                invalidate_all = True
            mutated.update(pvars)

            raw_head = _rich_text(rts[0])
            if raw_head == "case" or (
                raw_head in ("then", "else", "do", "if", "elif", "while", "until", "!", "time")
                and len(rts) >= 2
                and _rich_text(rts[1]) == "case"
            ):
                case_depth += 1
            elif raw_head == "esac" and case_depth > 0:
                case_depth -= 1
            if track_depth:
                if raw_head in ("for", "select", "while", "until"):
                    depth += 1
                elif raw_head in ("then", "else", "do") and len(rts) >= 2 and _rich_text(rts[1]) in ("for", "select", "while", "until"):
                    depth += 1
                elif raw_head == "done":
                    depth -= 1
                    if depth <= 0:
                        return
            loop_kw_idx = 0
            if raw_head in ("then", "else", "do") and len(rts) >= 2 and _rich_text(rts[1]) in ("for", "select"):
                loop_kw_idx = 1
            if _rich_text(rts[loop_kw_idx]) in ("for", "select"):
                # Collect loop variable name(s): `for V in ...`, zsh `for A B in ...`, or `for (( ... ))`
                if len(rts) >= loop_kw_idx + 2 and _rich_text(rts[loop_kw_idx + 1]).startswith("(("):
                    for ident in IDENT_SCAN_RE.findall(" ".join(_rich_text(rt) for rt in rts[loop_kw_idx + 1 :])):
                        mutated.add(ident)
                else:
                    for rt in rts[loop_kw_idx + 1 :]:
                        w = _rich_text(rt)
                        if w == "in" or w == ";":
                            break
                        if IDENT_RE.match(w):
                            mutated.add(w)
                continue
            stripped = _strip_shell_prefixes_rich(rts, in_case=(case_depth > 0))
            if not stripped:
                continue
            assigns, rest = _split_leading_assigns_rich(stripped)
            if not rest:
                for rt in assigns:
                    m = ASSIGN_OP_RE.match(_rich_text(rt))
                    if m:
                        mutated.add(m.group(1))
                continue
            cmd_rts, is_lookup = _strip_builtin_prefixes_rich(rest)
            if is_lookup or not cmd_rts:
                continue
            c_head = os.path.basename(_rich_text(cmd_rts[0]))
            if c_head in ("cd", "pushd", "popd", "dirs"):
                has_dir_change = True
            elif c_head in ("eval", "source", ".") or c_head in local_funcs:
                invalidate_all = True
                has_dir_change = True
            elif c_head in ("export", "local", "typeset", "declare", "readonly", "unset", "read", "vared", "mapfile", "readarray", "getopts", "printf", "let") or _rich_text(cmd_rts[0]).startswith("(("):
                tmp_vars = {}
                tmp_exp = set()
                _record_builtin_var_mutation(cmd_rts, {("/", None, ())}, tmp_vars, tmp_exp, invalidate_only=True)
                mutated.update(tmp_vars.keys())
                for a_rt in cmd_rts[1:]:
                    a = _rich_text(a_rt)
                    if c_head in ("local", "typeset", "declare") and a.startswith("-") and "n" in a[1:]:
                        invalidate_all = True
                    if c_head in ("unset", "read", "vared", "mapfile", "readarray", "getopts") and _rich_has_expandable_dollar_or_bt(a_rt):
                        invalidate_all = True

    scan_items(items, start_idx, True)
    return mutated, invalidate_all, has_dir_change


POS_ARG_REF_RE = re.compile(r"\$(?:[@*1-9]|\{(?:[@*]|[1-9][0-9]*)(?:[^A-Za-z0-9_]|$))")


def _sh_quote(s):
    if not s:
        return "''"
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", s):
        return s
    return "'" + s.replace("'", "'\"'\"'") + "'"


def _dq_escape(s):
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")


MAX_SHIFT_OFFSETS = 6
MAX_SHIFT_PATHS = 12
EXIT_INT_RE = re.compile(r"^[+-]?[0-9]+$")
BARE_FD_RE = re.compile(r"^(?:[0-9]+|\{[A-Za-z_][A-Za-z0-9_]*\})$")


def _extract_exit_or_return_args(cmd_rts):
    """Extract non-redirection positional argument rich tokens of `exit`/`return`."""
    args = []
    i = 1
    n = len(cmd_rts)
    while i < n:
        rstep = _rich_redirection_step(cmd_rts, i)
        if rstep:
            i += rstep
            continue
        args.append(cmd_rts[i])
        i += 1
    return args


def _is_valid_exit_or_return_args(cmd_rts):
    """Return True iff `exit`/`return` has 0 arguments or 1 literal integer argument (ignoring redirections)."""
    args = _extract_exit_or_return_args(cmd_rts)
    if len(args) == 0:
        return True
    if len(args) == 1:
        return bool(EXIT_INT_RE.match(_rich_text(args[0])))
    return False


def _classify_return_status(cmd_rts):
    """Classify a `return` command's exit status channel:
    literal `0` -> `'true'`; literal `1..255` -> `'false'`; no arg / dynamic / unknown -> `'both'`.
    """
    args = _extract_exit_or_return_args(cmd_rts)
    if len(args) != 1:
        return "both"
    txt = _rich_text(args[0])
    if not EXIT_INT_RE.match(txt):
        return "both"
    val = int(txt)
    if val == 0:
        return "true"
    if 1 <= val <= 255:
        return "false"
    return "both"


def _substitute_func_pos_args(body, call_args):
    """Substitute positional arguments (`$@`, `$*`, `$1`..`$N`, `${@:K}`) into a function body
    at a fixed argument slice, handling single/double quotes and unquoted `#` comments.
    """
    cur_args = list(call_args)
    out = []
    i = 0
    n = len(body)
    in_sq = False
    in_dq = False
    in_ansic = False
    esc = False

    def _resolve_pos(star_or_at, num_str, off_str, len_str, quoted_standalone, inside_dq):
        if star_or_at:
            start = max(0, int(off_str) - 1) if off_str else 0
            sliced = cur_args[start : start + int(len_str)] if len_str else cur_args[start:]
            if inside_dq:
                return _dq_escape(" ".join(sliced))
            if quoted_standalone:
                if star_or_at == "@":
                    return " ".join(_sh_quote(a) for a in sliced)
                return _sh_quote(" ".join(sliced))
            words = [w for a in sliced for w in a.split()]
            return " ".join(_sh_quote(w) for w in words)
        idx_num = int(num_str) - 1
        val = cur_args[idx_num] if 0 <= idx_num < len(cur_args) else ""
        if inside_dq:
            return _dq_escape(val)
        if quoted_standalone:
            return _sh_quote(val)
        words = val.split()
        return " ".join(_sh_quote(w) for w in words)

    re_dq_standalone = re.compile(
        r'^"\$(?:([@*])|([1-9])|\{(?:([@*])|([1-9][0-9]*))(?::([0-9]+)(?::([0-9]+))?)?\})"'
    )
    re_pos_ref = re.compile(
        r'^\$(?:([@*])|([1-9])|\{(?:([@*])|([1-9][0-9]*))(?::([0-9]+)(?::([0-9]+))?)?\})'
    )

    while i < n:
        ch = body[i]
        if in_ansic:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == "'":
                in_ansic = False
            out.append(ch)
            i += 1
            continue
        if esc:
            esc = False
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and not in_sq:
            esc = True
            out.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq and ch == "$" and i + 1 < n and body[i + 1] == "'":
            in_ansic = True
            out.append("$'")
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq and ch == "#" and (i == 0 or body[i - 1] in " \t\r\n;|&("):
            j_c = i
            while j_c < n and body[j_c] != "\n":
                j_c += 1
            out.append(body[i:j_c])
            i = j_c
            continue
        if not in_sq and not in_dq and ch == '"':
            m_st = re_dq_standalone.match(body[i:])
            if m_st:
                sa = m_st.group(1) or m_st.group(3)
                ns = m_st.group(2) or m_st.group(4)
                out.append(_resolve_pos(sa, ns, m_st.group(5), m_st.group(6), True, False))
                i += m_st.end()
                continue
            in_dq = True
            out.append(ch)
            i += 1
            continue
        if ch == '"' and in_dq:
            in_dq = False
            out.append(ch)
            i += 1
            continue
        if not in_sq and ch == "$":
            m_pr = re_pos_ref.match(body[i:])
            if m_pr:
                sa = m_pr.group(1) or m_pr.group(3)
                ns = m_pr.group(2) or m_pr.group(4)
                out.append(_resolve_pos(sa, ns, m_pr.group(5), m_pr.group(6), False, in_dq))
                i += m_pr.end()
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_shift_spec(rts, in_case=False):
    """If `rts` represents a real `shift` command, return `(step_or_None, has_failable_redir)`, else None."""
    if not rts:
        return None
    stripped = _strip_shell_prefixes_rich(rts, in_case=in_case)
    if not stripped:
        return None
    _assigns, rest = _split_leading_assigns_rich(stripped)
    if not rest:
        return None
    cmd_rts, is_lookup = _strip_builtin_prefixes_rich(rest)
    if is_lookup or not cmd_rts or _rich_text(cmd_rts[0]) != "shift":
        return None
    s_args = []
    si = 1
    while si < len(cmd_rts):
        rstep = _rich_redirection_step(cmd_rts, si)
        if rstep:
            si += rstep
            continue
        if _has_unquoted_proc_subst(cmd_rts[si]):
            end_idx, _bal = _consume_proc_subst_end(cmd_rts, si)
            s_args.append(cmd_rts[si])
            si = end_idx
            continue
        s_args.append(cmd_rts[si])
        si += 1
    if not s_args:
        step = 1
    elif len(s_args) == 1 and not _rich_has_expandable_dollar_or_bt(s_args[0]) and _rich_text(s_args[0]).isdigit():
        step = int(_rich_text(s_args[0]))
    else:
        step = None
    hd_tokens = [
        _rich_text(r)
        for r in rts
        if _rich_text(r).startswith("__PRE_TOOL_GUARD_HEREDOC_") and _rich_text(r).endswith("__")
    ]
    has_fail_redir = _segment_has_failable_redirection(rts, hd_tokens)
    return step, has_fail_redir


def _apply_shift_to_offset(off, step, has_fail_redir, num_args):
    """Apply `shift [step]` to a single offset `off`. Returns `(true_offs, false_offs)` allowing `k == num_args`."""
    if step is None:
        return set(range(off, num_args + 1)), {off}
    if off + step <= num_args:
        return {off + step}, ({off} if has_fail_redir else set())
    return set(), {off}


def _find_matching_done_idx(items, start_idx):
    """Find the index of the `done` closing the loop opened at `items[start_idx]`."""
    depth = 0
    for k in range(start_idx, len(items)):
        kind, content, _p, _n = items[k]
        if kind != "cmd":
            continue
        toks = tokenize(strip_unquoted_comment(content))
        if not toks:
            continue
        raw_head = toks[0]
        if raw_head in ("for", "select", "while", "until"):
            depth += 1
        elif raw_head in ("if", "then", "elif", "else", "do", "!", "time"):
            j = 1
            while j < len(toks) and toks[j] in ("!", "time", "-p"):
                j += 1
            if j < len(toks) and toks[j] in ("for", "select", "while", "until"):
                depth += 1
        elif raw_head == "done":
            depth -= 1
            if depth <= 0:
                return k
    return len(items) - 1


def _collect_loop_shift_specs(loop_items, sdepth=0):
    """Collect `(step_or_None, has_failable_redir)` for all current-shell `shift` commands inside a loop slice."""
    if sdepth > 6:
        return [(None, True)]
    specs = []
    case_depth = 0
    for kind, content, _p, next_op in loop_items:
        if kind == "group":
            if case_depth == 0 and next_op in ("|", "|&", "&"):
                continue
            specs.extend(_collect_loop_shift_specs(split_top_level(content), sdepth + 1))
            continue
        if kind != "cmd":
            continue
        rts = tokenize_rich(strip_unquoted_comment(content))
        if not rts:
            continue
        raw_head = _rich_text(rts[0])
        if raw_head == "case" or (
            raw_head in ("if", "then", "elif", "else", "do", "!", "time")
            and len(rts) >= 2
            and _rich_text(rts[1]) == "case"
        ):
            case_depth += 1
        elif raw_head == "esac":
            case_depth = max(0, case_depth - 1)
            continue
        if case_depth == 0 and next_op in ("|", "|&", "&"):
            continue
        sp = _extract_shift_spec(rts, in_case=(case_depth > 0))
        if sp is not None:
            specs.append(sp)
    return specs


def _compute_loop_reachable_offsets(entry_offs, specs, num_args, max_offsets):
    """Compute fixed-point reachable shift offsets for a loop, flagging overflow if cap is exceeded."""
    offs = set(entry_offs)
    ovf = False
    if any(step is None for step, _fr in specs):
        min_k = min(offs) if offs else 0
        all_offs = set(range(min_k, num_args + 1))
        if len(all_offs) > max_offsets:
            return set(sorted(all_offs)[:max_offsets]), True
        return all_offs, False
    changed = True
    while changed:
        changed = False
        new_offs = set()
        for o in offs:
            for step, _fr in specs:
                if step > 0 and o + step <= num_args and (o + step) not in offs:
                    new_offs.add(o + step)
        if new_offs:
            offs |= new_offs
            if len(offs) > max_offsets:
                ovf = True
                offs = set(sorted(offs)[:max_offsets])
                break
            changed = True
    return offs, ovf


def _expand_func_body_with_shifts(fbody, call_args, max_offsets=MAX_SHIFT_OFFSETS, max_paths=MAX_SHIFT_PATHS):
    """Per-position shift-offset expansion of a function body.
    Tracks active positional-argument offsets at each position across unconditional `shift`,
    `&&`/`||` chains, `if`/`elif`/`else`/`fi`, `case`/`esac`, brace groups, subshells, and loops.
    Allows fully shifted offset `k == len(call_args)` (where `"$@"` expands to empty).
    Returns `(expanded_bodies: list[str], overflow: bool)` where `overflow=True` indicates reachable
    offsets or paths exceeded the exploration cap and callers must fail closed if no explored body denies.
    """
    if "shift" not in fbody:
        return [_substitute_func_pos_args(fbody, call_args)], False

    num_args = len(call_args)
    overflow = False

    def _op_sep(next_op, has_more):
        if next_op == "negate_prefix":
            return " "
        if next_op is None:
            return " " if has_more else ""
        if next_op == "\n":
            return "\n"
        return f" {next_op} "

    def _cap_paths(path_list):
        nonlocal overflow
        dedup = []
        seen = set()
        for ch, off in path_list:
            key = ("".join(ch), off)
            if key not in seen:
                seen.add(key)
                dedup.append((ch, off))
        distinct_offs = sorted({off for _ch, off in dedup})
        if len(distinct_offs) > max_offsets:
            overflow = True
            allowed = set(distinct_offs[:max_offsets])
            dedup = [(ch, off) for ch, off in dedup if off in allowed]
        if len(dedup) > max_paths:
            overflow = True
            # Preserve at least one path per distinct offset first, then fill up to max_paths.
            by_off = {}
            for item in dedup:
                by_off.setdefault(item[1], []).append(item)
            kept = []
            for o in sorted(by_off.keys()):
                if by_off[o] and len(kept) < max_paths:
                    kept.append(by_off[o].pop(0))
            for o in sorted(by_off.keys()):
                for item in by_off[o]:
                    if len(kept) >= max_paths:
                        break
                    kept.append(item)
            dedup = kept
        return dedup

    def _cap_cpaths(cpath_list):
        nonlocal overflow
        dedup = []
        seen = set()
        all_offs = set()
        for ch, t_offs, f_offs in cpath_list:
            t_set = set(t_offs)
            f_set = set(f_offs)
            union_o = sorted(t_set | f_set)
            if len(union_o) > max_offsets:
                overflow = True
                allowed_u = set(union_o[:max_offsets])
                t_set &= allowed_u
                f_set &= allowed_u
            key = ("".join(ch), frozenset(t_set), frozenset(f_set))
            if key not in seen:
                seen.add(key)
                dedup.append((ch, frozenset(t_set), frozenset(f_set)))
                all_offs |= t_set | f_set
        if len(all_offs) > max_offsets:
            overflow = True
            allowed_all = set(sorted(all_offs)[:max_offsets])
            trimmed = []
            for ch, t_o, f_o in dedup:
                nt = frozenset(t_o & allowed_all)
                nf = frozenset(f_o & allowed_all)
                if nt or nf:
                    trimmed.append((ch, nt, nf))
            dedup = trimmed
        if len(dedup) > max_paths:
            overflow = True
            dedup = dedup[:max_paths]
        return dedup

    def _expand_seq(seq_items, entry_paths, allow_loop_expand=True, depth=0):
        nonlocal overflow
        if depth > 6:
            overflow = True
            return entry_paths
        seq = [it for it in seq_items if it[0] != "subst"]
        paths = _cap_paths(entry_paths)
        cpaths = None
        in_cond = False
        pipe_prev_op = None
        pipe_negated = False
        cf_stack = []

        def _append_dormant(txt):
            if not txt:
                return
            for fr in cf_stack:
                if fr["kind"] == "if":
                    if fr["cond_paths"] is not None:
                        fr["cond_paths"] = [(ch + [txt], o) for ch, o in fr["cond_paths"]]
                    fr["exit_paths"] = [(ch + [txt], o) for ch, o in fr["exit_paths"]]
                elif fr["kind"] == "case":
                    fr["pre_paths"] = [(ch + [txt], o) for ch, o in fr["pre_paths"]]
                    fr["exit_paths"] = [(ch + [txt], o) for ch, o in fr["exit_paths"]]

        def _flush_cond():
            nonlocal paths, cpaths, in_cond
            if not in_cond:
                return
            out_p = []
            for ch, t_o, f_o in cpaths:
                for k in sorted(t_o | f_o):
                    out_p.append((ch, k))
            paths = _cap_paths(out_p)
            cpaths = None
            in_cond = False

        def _push_nested_cf_openers(toks_tail):
            j_o = 0
            while j_o < len(toks_tail):
                w_o = toks_tail[j_o]
                if w_o in ("!", "time", "-p", "--"):
                    j_o += 1
                    continue
                if w_o == "if":
                    _flush_cond()
                    cf_stack.append({"kind": "if", "cond_paths": None, "exit_paths": [], "has_else": False})
                    _push_nested_cf_openers(toks_tail[j_o + 1 :])
                elif w_o == "case":
                    _flush_cond()
                    cf_stack.append({"kind": "case", "pre_paths": list(paths), "exit_paths": []})
                    if "in" in toks_tail[j_o + 1 :]:
                        in_k = toks_tail.index("in", j_o + 1) + 1
                        for k_c in range(in_k, len(toks_tail)):
                            rp_c = _find_case_arm_rparen(toks_tail[k_c])
                            if rp_c >= 0:
                                aft = toks_tail[k_c][rp_c + 1 :]
                                _push_nested_cf_openers(([aft] if aft else []) + toks_tail[k_c + 1 :])
                                break
                            if (
                                k_c + 1 < len(toks_tail)
                                and toks_tail[k_c + 1] == ")"
                                and not ASSIGN_OP_RE.match(toks_tail[k_c])
                            ):
                                _push_nested_cf_openers(toks_tail[k_c + 2 :])
                                break
                break

        idx = 0
        n_seq = len(seq)
        while idx < n_seq:
            cur_idx = idx
            idx += 1
            kind, content, prev_op, next_op = seq[cur_idx]

            if kind == "cmd" and next_op == "negate_prefix" and content.strip() == "!":
                pipe_negated = not pipe_negated
                if in_cond:
                    cpaths = [(ch + ["! "], t_o, f_o) for ch, t_o, f_o in cpaths]
                else:
                    paths = [(ch + ["! "], o) for ch, o in paths]
                _append_dormant("! ")
                continue

            if prev_op == "compound_redir":
                continue

            is_pipe_cont = prev_op in ("|", "|&")
            if not is_pipe_cont:
                if prev_op in (";", "\n", "&"):
                    _flush_cond()
                pipe_prev_op = prev_op

            # Handle compound items (`group`, `subshell`, `funcdef`) with optional trailing `compound_redir`.
            if kind in ("group", "subshell", "funcdef"):
                redir_content = None
                eff_next_op = next_op
                if idx < n_seq and seq[idx][0] == "cmd" and seq[idx][2] == "compound_redir":
                    redir_content = seq[idx][1]
                    eff_next_op = seq[idx][3]
                    idx += 1
                has_more = idx < n_seq
                sep = _op_sep(eff_next_op, has_more)
                strictly_child = eff_next_op in ("|", "|&", "&")
                is_last_pipe = is_pipe_cont and not strictly_child
                next_is_andor = eff_next_op in ("&&", "||")
                seg_negated = pipe_negated
                if eff_next_op not in ("|", "|&"):
                    pipe_negated = False
                eff_prev = pipe_prev_op if is_pipe_cont else prev_op
                redir_suffix = f" {redir_content}" if redir_content else ""
                redir_failable = bool(redir_content and _compound_redir_is_failable(redir_content))

                def _expand_compound_at(off):
                    if kind == "funcdef":
                        fnames, inner, is_sub = content
                        body_wrap = f"( {inner} )" if is_sub else f"{{ {inner}; }}"
                        return [(f"function {' '.join(fnames)} {body_wrap}{redir_suffix}{sep}", {off}, {off})]
                    sub_items = split_top_level(content)
                    res_paths = _expand_seq(sub_items, [([], off)], allow_loop_expand=allow_loop_expand, depth=depth + 1)
                    out_variants = []
                    for r_ch, r_off in res_paths:
                        r_txt = "".join(r_ch).strip()
                        if kind == "subshell":
                            wrapped = f"( {r_txt} ){redir_suffix}{sep}"
                            out_variants.append((wrapped, {off}, {off}))
                        else:
                            wrapped = f"{{ {r_txt}; }}{redir_suffix}{sep}"
                            if strictly_child:
                                out_variants.append((wrapped, {off}, {off}))
                            else:
                                o_set = {r_off}
                                if is_last_pipe or redir_failable:
                                    o_set |= {off}
                                out_variants.append((wrapped, o_set, o_set))
                    return out_variants

                rep_txt = None
                if not in_cond:
                    if next_is_andor:
                        new_cp = []
                        for ch, off in paths:
                            for txt_v, t_v, f_v in _expand_compound_at(off):
                                if rep_txt is None:
                                    rep_txt = txt_v
                                new_cp.append((ch + [txt_v], frozenset(t_v), frozenset(f_v)))
                        cpaths = _cap_cpaths(new_cp)
                        in_cond = True
                    else:
                        new_p = []
                        for ch, off in paths:
                            for txt_v, t_v, f_v in _expand_compound_at(off):
                                if rep_txt is None:
                                    rep_txt = txt_v
                                for no in sorted(t_v | f_v):
                                    new_p.append((ch + [txt_v], no))
                        paths = _cap_paths(new_p)
                else:
                    new_cp = []
                    for ch, t_o, f_o in cpaths:
                        act = t_o if eff_prev == "&&" else (f_o if eff_prev == "||" else (t_o | f_o))
                        if not act:
                            fallback_off = min(t_o | f_o) if (t_o | f_o) else 0
                            fb_txt = _expand_compound_at(fallback_off)[0][0]
                            if rep_txt is None:
                                rep_txt = fb_txt
                            new_cp.append((ch + [fb_txt], t_o, f_o))
                            continue
                        for off in sorted(act):
                            for txt_v, t_v, f_v in _expand_compound_at(off):
                                if rep_txt is None:
                                    rep_txt = txt_v
                                if eff_prev == "&&":
                                    nt, nf = frozenset(t_v), frozenset(f_o | f_v)
                                elif eff_prev == "||":
                                    nt, nf = frozenset(t_o | t_v), frozenset(f_v)
                                else:
                                    nt, nf = frozenset(t_v), frozenset(f_v)
                                new_cp.append((ch + [txt_v], nt, nf))
                    cpaths = _cap_cpaths(new_cp)
                    if not next_is_andor and eff_next_op not in ("|", "|&"):
                        _flush_cond()
                _append_dormant(rep_txt)
                continue

            # `kind == "cmd"`
            clean_seg = strip_unquoted_comment(content)
            raw_toks = tokenize(clean_seg)
            raw_head = raw_toks[0] if raw_toks else ""
            has_more = idx < n_seq
            sep = _op_sep(next_op, has_more)

            # Control-flow frame transitions (`if`/`then`/`elif`/`else`/`fi`, `case`/`esac`).
            if raw_head in ("if", "case"):
                _push_nested_cf_openers(raw_toks)
            elif raw_head == "then" and cf_stack and cf_stack[-1]["kind"] == "if":
                _flush_cond()
                cf_stack[-1]["cond_paths"] = list(paths)
                _push_nested_cf_openers(raw_toks[1:])
            elif raw_head == "elif" and cf_stack and cf_stack[-1]["kind"] == "if":
                _flush_cond()
                fr = cf_stack[-1]
                fr["exit_paths"].extend(paths)
                paths = list(fr["cond_paths"]) if fr["cond_paths"] is not None else list(paths)
                _push_nested_cf_openers(raw_toks[1:])
            elif raw_head == "else" and cf_stack and cf_stack[-1]["kind"] == "if":
                _flush_cond()
                fr = cf_stack[-1]
                fr["exit_paths"].extend(paths)
                fr["has_else"] = True
                paths = list(fr["cond_paths"]) if fr["cond_paths"] is not None else list(paths)
                _push_nested_cf_openers(raw_toks[1:])
            elif raw_head == "fi":
                _flush_cond()
                fi_txt = f"{content}{sep}"
                paths = [(ch + [fi_txt], o) for ch, o in paths]
                if cf_stack and cf_stack[-1]["kind"] == "if":
                    fr = cf_stack.pop()
                    merged_p = [(ch + [fi_txt], o) for ch, o in fr["exit_paths"]] + paths
                    if not fr["has_else"] and fr["cond_paths"] is not None:
                        merged_p.extend([(ch + [fi_txt], o) for ch, o in fr["cond_paths"]])
                    paths = _cap_paths(merged_p)
                _append_dormant(fi_txt)
                continue
            elif raw_head == "esac":
                _flush_cond()
                esac_txt = f"{content}{sep}"
                paths = [(ch + [esac_txt], o) for ch, o in paths]
                if cf_stack and cf_stack[-1]["kind"] == "case":
                    fr = cf_stack.pop()
                    merged_p = (
                        [(ch + [esac_txt], o) for ch, o in fr["pre_paths"]]
                        + [(ch + [esac_txt], o) for ch, o in fr["exit_paths"]]
                        + paths
                    )
                    paths = _cap_paths(merged_p)
                _append_dormant(esac_txt)
                continue
            elif raw_head in ("do", "while", "until", "!", "time"):
                _push_nested_cf_openers(raw_toks[1:])
            elif cf_stack and cf_stack[-1]["kind"] == "case" and raw_head:
                rp_arm = _find_case_arm_rparen(raw_head)
                if rp_arm >= 0 or (
                    len(raw_toks) >= 2 and raw_toks[1] == ")" and not ASSIGN_OP_RE.match(raw_head)
                ):
                    _flush_cond()
                    fr = cf_stack[-1]
                    fr["exit_paths"].extend(paths)
                    paths = _cap_paths(paths + list(fr["pre_paths"]))
                    if rp_arm >= 0:
                        aft = raw_head[rp_arm + 1 :]
                        _push_nested_cf_openers(([aft] if aft else []) + raw_toks[1:])
                    else:
                        _push_nested_cf_openers(raw_toks[2:])

            # Loop detection (`for`/`select`/`while`/`until`, including after `then`/`elif`/`else`/`do`/`!`/`time`).
            is_loop_opener = raw_head in ("for", "select", "while", "until")
            if not is_loop_opener and raw_head in ("if", "then", "elif", "else", "do", "!", "time"):
                j_l = 1
                while j_l < len(raw_toks) and raw_toks[j_l] in ("!", "time", "-p"):
                    j_l += 1
                if j_l < len(raw_toks) and raw_toks[j_l] in ("for", "select", "while", "until"):
                    is_loop_opener = True

            if is_loop_opener and allow_loop_expand:
                done_idx = _find_matching_done_idx(seq, cur_idx)
                loop_slice = seq[cur_idx : done_idx + 1]
                loop_specs = _collect_loop_shift_specs(loop_slice)
                if loop_specs:
                    done_next_op = seq[done_idx][3]
                    done_has_more = (done_idx + 1) < n_seq
                    done_sep = _op_sep(done_next_op, done_has_more)
                    done_next_is_andor = done_next_op in ("&&", "||")
                    eff_prev = pipe_prev_op if is_pipe_cont else prev_op
                    # Strip trailing operator on `done` inside slice so we control separator cleanly.
                    inner_slice = list(loop_slice)
                    d_k, d_c, d_p, _d_n = inner_slice[-1]
                    inner_slice[-1] = (d_k, d_c, d_p, None)
                    rep_loop_txt = None

                    def _expand_loop_iter(start_off):
                        exp_iter = _expand_seq(inner_slice, [([], start_off)], allow_loop_expand=False, depth=depth + 1)
                        if not exp_iter:
                            return [(done_sep, start_off)]
                        variants = []
                        seen_v = set()
                        for e_ch, e_off in exp_iter:
                            txt = "".join(e_ch) + done_sep
                            key = (txt, e_off)
                            if key not in seen_v:
                                seen_v.add(key)
                                variants.append((txt, e_off))
                        return variants

                    if not in_cond:
                        if done_next_is_andor:
                            new_cp = []
                            for ch, entry_off in paths:
                                loop_offs, loop_ovf = _compute_loop_reachable_offsets(
                                    {entry_off}, loop_specs, num_args, max_offsets
                                )
                                if loop_ovf:
                                    overflow = True
                                for k_off in sorted(loop_offs):
                                    for iter_txt, e_off in _expand_loop_iter(k_off):
                                        if rep_loop_txt is None:
                                            rep_loop_txt = iter_txt
                                        out_offs = frozenset({e_off, entry_off} if k_off == entry_off else {e_off})
                                        new_cp.append((ch + [iter_txt], out_offs, out_offs))
                            cpaths = _cap_cpaths(new_cp)
                            in_cond = True
                        else:
                            new_p = []
                            for ch, entry_off in paths:
                                loop_offs, loop_ovf = _compute_loop_reachable_offsets(
                                    {entry_off}, loop_specs, num_args, max_offsets
                                )
                                if loop_ovf:
                                    overflow = True
                                for k_off in sorted(loop_offs):
                                    variants = _expand_loop_iter(k_off)
                                    has_entry_exit = False
                                    for iter_txt, e_off in variants:
                                        if rep_loop_txt is None:
                                            rep_loop_txt = iter_txt
                                        new_p.append((ch + [iter_txt], e_off))
                                        if e_off == entry_off:
                                            has_entry_exit = True
                                    if k_off == entry_off and not has_entry_exit and variants:
                                        new_p.append((ch + [variants[0][0]], entry_off))
                            paths = _cap_paths(new_p)
                    else:
                        new_cp = []
                        for ch, t_o, f_o in cpaths:
                            act = t_o if eff_prev == "&&" else (f_o if eff_prev == "||" else (t_o | f_o))
                            if not act:
                                fb_off = min(t_o | f_o) if (t_o | f_o) else 0
                                seen_fb = set()
                                for iter_txt, _e_off in _expand_loop_iter(fb_off):
                                    if iter_txt in seen_fb:
                                        continue
                                    seen_fb.add(iter_txt)
                                    if rep_loop_txt is None:
                                        rep_loop_txt = iter_txt
                                    new_cp.append((ch + [iter_txt], t_o, f_o))
                                continue
                            loop_offs, loop_ovf = _compute_loop_reachable_offsets(
                                act, loop_specs, num_args, max_offsets
                            )
                            if loop_ovf:
                                overflow = True
                            for k_off in sorted(loop_offs):
                                for iter_txt, e_off in _expand_loop_iter(k_off):
                                    if rep_loop_txt is None:
                                        rep_loop_txt = iter_txt
                                    out_offs = {e_off, k_off} if k_off in act else {e_off}
                                    if eff_prev == "&&":
                                        nt, nf = frozenset(out_offs), frozenset(f_o | out_offs)
                                    elif eff_prev == "||":
                                        nt, nf = frozenset(t_o | out_offs), frozenset(out_offs)
                                    else:
                                        nt, nf = frozenset(out_offs), frozenset(out_offs)
                                    new_cp.append((ch + [iter_txt], nt, nf))
                        cpaths = _cap_cpaths(new_cp)
                        if not done_next_is_andor and done_next_op not in ("|", "|&"):
                            _flush_cond()
                    _append_dormant(rep_loop_txt)
                    idx = done_idx + 1
                    continue

            # Regular command segment expansion + per-position shift handling.
            in_case_ctx = bool(cf_stack and cf_stack[-1]["kind"] == "case")
            strictly_child = (not in_case_ctx) and (next_op in ("|", "|&", "&"))
            is_last_pipe = (not in_case_ctx) and is_pipe_cont and (not strictly_child)
            next_is_andor = next_op in ("&&", "||")
            seg_negated = pipe_negated ^ _leading_negation_parity(raw_toks)
            if next_op not in ("|", "|&"):
                pipe_negated = False
            eff_prev = pipe_prev_op if is_pipe_cont else prev_op

            def _eval_cmd_at(off):
                sub_txt = _substitute_func_pos_args(content, call_args[off:])
                sub_rts = tokenize_rich(strip_unquoted_comment(sub_txt))
                sp = None if strictly_child else _extract_shift_spec(sub_rts, in_case=in_case_ctx)
                if sp is not None:
                    step, has_fail_redir = sp
                    t_o, f_o = _apply_shift_to_offset(off, step, has_fail_redir, num_args)
                    if is_last_pipe:
                        t_o = t_o | {off}
                        f_o = f_o | {off}
                    if seg_negated:
                        t_o, f_o = f_o, t_o
                else:
                    t_o, f_o = {off}, {off}
                return sub_txt + sep, t_o, f_o

            rep_txt = None
            if not in_cond:
                if next_is_andor:
                    new_cp = []
                    for ch, off in paths:
                        txt_v, t_v, f_v = _eval_cmd_at(off)
                        if rep_txt is None:
                            rep_txt = txt_v
                        new_cp.append((ch + [txt_v], frozenset(t_v), frozenset(f_v)))
                    cpaths = _cap_cpaths(new_cp)
                    in_cond = True
                else:
                    new_p = []
                    for ch, off in paths:
                        txt_v, t_v, f_v = _eval_cmd_at(off)
                        if rep_txt is None:
                            rep_txt = txt_v
                        for no in sorted(t_v | f_v):
                            new_p.append((ch + [txt_v], no))
                    paths = _cap_paths(new_p)
            else:
                new_cp = []
                for ch, t_o, f_o in cpaths:
                    act = t_o if eff_prev == "&&" else (f_o if eff_prev == "||" else (t_o | f_o))
                    if not act:
                        fb_off = min(t_o | f_o) if (t_o | f_o) else 0
                        fb_txt = _substitute_func_pos_args(content, call_args[fb_off:]) + sep
                        if rep_txt is None:
                            rep_txt = fb_txt
                        new_cp.append((ch + [fb_txt], t_o, f_o))
                        continue
                    for off in sorted(act):
                        txt_v, t_v, f_v = _eval_cmd_at(off)
                        if rep_txt is None:
                            rep_txt = txt_v
                        if eff_prev == "&&":
                            nt, nf = frozenset(t_v), frozenset(f_o | f_v)
                        elif eff_prev == "||":
                            nt, nf = frozenset(t_o | t_v), frozenset(f_v)
                        else:
                            nt, nf = frozenset(t_v), frozenset(f_v)
                        new_cp.append((ch + [txt_v], nt, nf))
                cpaths = _cap_cpaths(new_cp)
                if not next_is_andor and next_op not in ("|", "|&"):
                    _flush_cond()
            _append_dormant(rep_txt)

        _flush_cond()
        return paths

    final_paths = _expand_seq(split_top_level(fbody), [([], 0)], allow_loop_expand=True, depth=0)
    bodies = []
    seen_bodies = set()
    for ch, _off in final_paths:
        rendered = "".join(ch).strip()
        if rendered not in seen_bodies:
            seen_bodies.add(rendered)
            bodies.append(rendered)
    return bodies, overflow


def _clone_funcs(funcs):
    if not funcs:
        return {}
    return {
        k: {"defs": list(v["defs"]), "maybe": bool(v["maybe"])}
        for k, v in funcs.items()
    }


def _merge_funcs(fa, fb):
    merged = {}
    for k in set(fa.keys()) | set(fb.keys()):
        in_a = k in fa
        in_b = k in fb
        if in_a and in_b:
            defs = list(dict.fromkeys(fa[k]["defs"] + fb[k]["defs"]))
            merged[k] = {"defs": defs, "maybe": bool(fa[k]["maybe"] or fb[k]["maybe"])}
        elif in_a:
            merged[k] = {"defs": list(fa[k]["defs"]), "maybe": True}
        else:
            merged[k] = {"defs": list(fb[k]["defs"]), "maybe": True}
    return merged


def _merge_funcs_list(funcs_list):
    if not funcs_list:
        return {}
    acc = _clone_funcs(funcs_list[0])
    for fn in funcs_list[1:]:
        acc = _merge_funcs(acc, fn)
    return acc


def _merge_branches(branches):
    """Merge `(states, vars, funcs)` tuples across control-flow branches.
    Unconditionally exited branches (`states == set()`) do not poison live branches.
    """
    live = [(st, vr, fn) for st, vr, fn in branches if st]
    if not live:
        if branches:
            return set(), dict(branches[0][1]), _clone_funcs(branches[0][2])
        return set(), {}, {}
    merged_st = set()
    for st, _vr, _fn in live:
        merged_st |= st
    merged_vr = _merge_vars_list([vr for _st, vr, _fn in live])
    merged_fn = _merge_funcs_list([fn for _st, _vr, fn in live])
    return merged_st, merged_vr, merged_fn


def _leading_negation_parity(tokens, in_case=False):
    """Return True if an odd number of leading `!` negation keywords precede the command."""
    neg = False
    toks = list(tokens)
    local_in_case = in_case
    i = 0
    while i < len(toks):
        w = toks[i]
        if w == "!":
            neg = not neg
            i += 1
            continue
        if w in ("if", "then", "elif", "else", "do", "while", "until"):
            i += 1
            continue
        if w == "time":
            i += 1
            while i < len(toks) and toks[i] in ("-p", "--"):
                i += 1
            continue
        if w == "case" and "in" in toks[i + 1 :]:
            i = toks.index("in", i + 1) + 1
            local_in_case = True
            continue
        if local_in_case:
            rp = _find_case_arm_rparen(w)
            if rp >= 0:
                after = w[rp + 1 :]
                if after:
                    toks[i] = after
                else:
                    i += 1
                local_in_case = False
                continue
            if i + 1 < len(toks) and toks[i + 1] == ")" and not ASSIGN_OP_RE.match(w):
                i += 2
                local_in_case = False
                continue
        break
    return neg


def _body_may_change_dir(body, known_funcs=None, depth=0, visited_funcs=None):
    """Return True if `body` contains a `cd`, `pushd`, or `popd` command (directly or via a known function)."""
    if depth > 6:
        return True
    seen_fns = visited_funcs if visited_funcs is not None else set()
    case_depth = 0
    for kind, content, _p, _n in split_top_level(body):
        if kind in ("group", "subshell", "subst"):
            if _body_may_change_dir(content, known_funcs, depth + 1, seen_fns):
                return True
            continue
        if kind != "cmd":
            continue
        rts = tokenize_rich(strip_unquoted_comment(content))
        if not rts:
            continue
        raw_head = _rich_text(rts[0])
        if raw_head == "case" or (
            raw_head in ("then", "else", "do", "if", "elif", "while", "until", "!", "time")
            and len(rts) >= 2
            and _rich_text(rts[1]) == "case"
        ):
            case_depth += 1
        elif raw_head == "esac" and case_depth > 0:
            case_depth -= 1
        stripped = _strip_shell_prefixes_rich(rts, in_case=(case_depth > 0))
        if not stripped:
            continue
        _assigns, rest = _split_leading_assigns_rich(stripped)
        if not rest:
            continue
        cmd_rts, is_lookup = _strip_builtin_prefixes_rich(rest)
        if is_lookup or not cmd_rts:
            continue
        c_raw = _rich_text(cmd_rts[0])
        if os.path.basename(c_raw) in ("cd", "pushd", "popd"):
            return True
        if known_funcs and "/" not in c_raw and c_raw in known_funcs and c_raw not in seen_fns:
            seen_fns.add(c_raw)
            for sub_body, _sub_is_sub, _sub_redir in known_funcs[c_raw]["defs"]:
                if _body_may_change_dir(sub_body, known_funcs, depth + 1, seen_fns):
                    return True
    return False


def _exec_has_command(cmd_rts, has_heredocs=False):
    """Return True if `exec ...` unambiguously invokes a command (replacing the shell)
    rather than redirections-only, process substitutions, heredocs, or uncertain syntax.
    """
    i = 1
    n = len(cmd_rts)
    after_ddash = False
    while i < n:
        if _has_unquoted_proc_subst(cmd_rts[i]):
            return False
        rstep, balanced = _rich_redirection_step_checked(cmd_rts, i)
        if not balanced:
            return False
        if rstep:
            i += rstep
            continue
        t = _rich_text(cmd_rts[i])
        if t.startswith("__PRE_TOOL_GUARD_HEREDOC_") and t.endswith("__"):
            i += 1
            continue
        if has_heredocs and BARE_FD_RE.match(t):
            i += 1
            continue
        if not after_ddash:
            if t == "--":
                after_ddash = True
                i += 1
                continue
            if t == "-a":
                if i + 1 >= n:
                    return False
                i += 2
                continue
            if t in ("-c", "-l") or (t.startswith("-") and not t.startswith("--") and len(t) > 1 and set(t[1:]) <= {"c", "l"}):
                i += 1
                continue
            if t.startswith("-") and len(t) > 1:
                return False
        if _rich_has_expandable_dollar_or_bt(cmd_rts[i]):
            return False
        return True
    return False


def _eval_command(
    cmd,
    start_cwds,
    policy_cache,
    depth=0,
    inherited_wrappers=None,
    heredoc_map=None,
    stdin_heredocs=None,
    inherited_env=None,
    is_foreground=True,
    harness="claude",
    start_states=None,
    shell_vars=None,
    exported_vars=None,
    defined_funcs=None,
    outer_loops=None,
    func_return_collector=None,
):
    """Evaluate `cmd` and return `(worst_decision_or_None, final_active_states, final_shell_vars, final_funcs)`."""
    if start_states is not None:
        active_states = set(start_states)
    elif isinstance(start_cwds, str):
        active_states = {(start_cwds, None, ())}
    else:
        active_states = {(c, None, ()) for c in start_cwds}

    active_vars = dict(shell_vars) if shell_vars is not None else {}
    cur_exported = set(exported_vars) if exported_vars is not None else set()
    cur_funcs = _clone_funcs(defined_funcs)

    def _ret(dec):
        return dec, active_states, active_vars, cur_funcs

    if depth > 6:
        return _ret(("deny", "Command nesting depth exceeded guardrail inspection limit."))

    cond_true_states = None
    cond_true_vars = None
    cond_true_funcs = None
    cond_false_states = None
    cond_false_vars = None
    cond_false_funcs = None
    in_conditional = False
    list_start_states = set(active_states)
    list_start_vars = dict(active_vars)
    list_start_exported = set(cur_exported)
    list_start_funcs = _clone_funcs(cur_funcs)
    all_seen_states = set(active_states)
    pipe_prev_op = None
    pipe_pre_states = set(active_states)
    pipe_pre_vars = dict(active_vars)
    pipe_pre_funcs = _clone_funcs(cur_funcs)
    pipeline_negated = False
    cf_stack = []
    worst = None
    total_loop_reentries = 0

    norm = normalize_continuations(cmd)
    existing_heredocs = dict(heredoc_map or {})
    cleaned, local_heredocs, hd_err = strip_heredocs(norm, token_offset=len(existing_heredocs))
    if hd_err:
        return _ret(("deny", hd_err))

    merged_heredocs = existing_heredocs
    merged_heredocs.update(local_heredocs)

    items = split_top_level(cleaned)

    def _active_cwds_set():
        return {s[0] for s in active_states}

    def _flush_conditional():
        nonlocal active_states, active_vars, cur_funcs
        nonlocal cond_true_states, cond_true_vars, cond_true_funcs
        nonlocal cond_false_states, cond_false_vars, cond_false_funcs, in_conditional
        if in_conditional:
            active_states, active_vars, cur_funcs = _merge_branches([
                (cond_true_states, cond_true_vars, cond_true_funcs),
                (cond_false_states, cond_false_vars, cond_false_funcs),
            ])
            cond_true_states = None
            cond_true_vars = None
            cond_true_funcs = None
            cond_false_states = None
            cond_false_vars = None
            cond_false_funcs = None
            in_conditional = False

    def _reset_after_bg():
        nonlocal active_states, active_vars, cur_exported, cur_funcs
        nonlocal cond_true_states, cond_true_vars, cond_true_funcs
        nonlocal cond_false_states, cond_false_vars, cond_false_funcs, in_conditional
        active_states = set(list_start_states)
        active_vars = dict(list_start_vars)
        cur_exported = set(list_start_exported)
        cur_funcs = _clone_funcs(list_start_funcs)
        cond_true_states = None
        cond_true_vars = None
        cond_true_funcs = None
        cond_false_states = None
        cond_false_vars = None
        cond_false_funcs = None
        in_conditional = False

    def _finish_segment(seg_prev_op, seg_next_op, pre_st, pre_vr, pre_fn, fail_mode="post", explicit_true=None, explicit_false=None):
        nonlocal cond_true_states, cond_true_vars, cond_true_funcs
        nonlocal cond_false_states, cond_false_vars, cond_false_funcs, in_conditional
        nonlocal pipeline_negated
        if seg_prev_op == "compound_redir":
            return
        # Treat an entire pipeline as a single AND-OR operand: do not flush or merge mid-pipeline.
        if seg_next_op in ("|", "|&"):
            return
        negated = pipeline_negated
        pipeline_negated = False
        if seg_next_op == "&":
            _reset_after_bg()
            return
        eff_prev = pipe_prev_op if seg_prev_op in ("|", "|&") else seg_prev_op
        eff_pre_st = pipe_pre_states if seg_prev_op in ("|", "|&") else pre_st
        eff_pre_vr = pipe_pre_vars if seg_prev_op in ("|", "|&") else pre_vr
        eff_pre_fn = pipe_pre_funcs if seg_prev_op in ("|", "|&") else pre_fn
        if seg_next_op in ("&&", "||") or in_conditional:
            if explicit_true is not None and explicit_false is not None:
                post_st, post_vr, post_fn = explicit_true
                fail_st, fail_vr, fail_fn = explicit_false
            else:
                post_st = set(active_states)
                post_vr = dict(active_vars)
                post_fn = _clone_funcs(cur_funcs)
                if fail_mode == "pre":
                    fail_st = set(eff_pre_st)
                    fail_vr = dict(eff_pre_vr)
                    fail_fn = _clone_funcs(eff_pre_fn)
                elif fail_mode == "both":
                    fail_st, fail_vr, fail_fn = _merge_branches([
                        (eff_pre_st, eff_pre_vr, eff_pre_fn),
                        (post_st, post_vr, post_fn),
                    ])
                else:
                    fail_st = post_st
                    fail_vr = post_vr
                    fail_fn = post_fn
            if negated:
                eff_true_st, eff_true_vr, eff_true_fn = fail_st, fail_vr, fail_fn
                eff_false_st, eff_false_vr, eff_false_fn = post_st, post_vr, post_fn
            else:
                eff_true_st, eff_true_vr, eff_true_fn = post_st, post_vr, post_fn
                eff_false_st, eff_false_vr, eff_false_fn = fail_st, fail_vr, fail_fn
            if not in_conditional:
                cond_true_states = eff_true_st
                cond_true_vars = eff_true_vr
                cond_true_funcs = eff_true_fn
                cond_false_states = eff_false_st
                cond_false_vars = eff_false_vr
                cond_false_funcs = eff_false_fn
                in_conditional = True
            elif eff_prev == "&&":
                cond_true_states = eff_true_st
                cond_true_vars = eff_true_vr
                cond_true_funcs = eff_true_fn
                cond_false_states, cond_false_vars, cond_false_funcs = _merge_branches([
                    (cond_false_states, cond_false_vars, cond_false_funcs),
                    (eff_false_st, eff_false_vr, eff_false_fn),
                ])
            elif eff_prev == "||":
                cond_true_states, cond_true_vars, cond_true_funcs = _merge_branches([
                    (cond_true_states, cond_true_vars, cond_true_funcs),
                    (eff_true_st, eff_true_vr, eff_true_fn),
                ])
                cond_false_states = eff_false_st
                cond_false_vars = eff_false_vr
                cond_false_funcs = eff_false_fn
            else:
                cond_true_states = eff_true_st
                cond_true_vars = eff_true_vr
                cond_true_funcs = eff_true_fn
                cond_false_states = eff_false_st
                cond_false_vars = eff_false_vr
                cond_false_funcs = eff_false_fn
            if seg_next_op not in ("&&", "||"):
                _flush_conditional()

    def _segment_compound_delta_and_exit(raw_toks, in_case=False):
        """Return (opened_kinds, closed_count, may_exit) for a single `cmd` segment."""
        opened_kinds = []
        closed_count = 0
        may_exit = False
        local_in_case = in_case
        idx_t = 0
        nt = len(raw_toks)
        while idx_t < nt:
            w = raw_toks[idx_t]
            if w in ("if", "while", "until"):
                opened_kinds.append(w)
                idx_t += 1
                continue
            if w in ("for", "select"):
                opened_kinds.append(w)
                return opened_kinds, closed_count, may_exit
            if w == "case":
                opened_kinds.append("case")
                local_in_case = True
                if "in" in raw_toks[idx_t + 1 :]:
                    idx_t = raw_toks.index("in", idx_t + 1) + 1
                    continue
                return opened_kinds, closed_count, may_exit
            if w in ("then", "elif", "else", "do", "time", "!", "coproc", "{"):
                idx_t += 1
                continue
            if w in ("fi", "done", "esac"):
                closed_count += 1
                if w == "esac":
                    local_in_case = False
                idx_t += 1
                continue
            if local_in_case:
                if w == "in":
                    idx_t += 1
                    continue
                # Skip `case` arm pattern like `x)`, `(x)`, or `x )`.
                rp_w = _find_case_arm_rparen(w)
                if rp_w >= 0:
                    after = w[rp_w + 1 :]
                    if after:
                        raw_toks = list(raw_toks)
                        raw_toks[idx_t] = after
                    else:
                        idx_t += 1
                    local_in_case = False
                    continue
                if idx_t + 1 < nt and raw_toks[idx_t + 1] == ")" and not ASSIGN_OP_RE.match(w):
                    idx_t += 2
                    local_in_case = False
                    continue
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w):
                idx_t += 1
                continue
            # Skip leading redirections (e.g. `> /dev/null exit` or `2>&1 exit`).
            if re.match(r"^(?:[0-9]+|\{[A-Za-z_][A-Za-z0-9_]*\})?(?:<>|<&|>&|>>|>\||&>>|&>|<|>)$", w):
                idx_t += 2
                continue
            if re.match(r"^(?:[0-9]+|\{[A-Za-z_][A-Za-z0-9_]*\})?(?:<>|<&|>&|>>|>\||&>>|&>|<|>).+$", w):
                idx_t += 1
                continue
            if w == "builtin":
                idx_t += 1
                if idx_t < nt and raw_toks[idx_t] == "--":
                    idx_t += 1
                continue
            if w == "command":
                idx_t += 1
                is_lookup = False
                while idx_t < nt and raw_toks[idx_t] in ("-p", "-v", "-V", "--"):
                    if raw_toks[idx_t] in ("-v", "-V"):
                        is_lookup = True
                    if raw_toks[idx_t] == "--":
                        idx_t += 1
                        break
                    idx_t += 1
                if is_lookup:
                    return opened_kinds, closed_count, False
                continue
            if os.path.basename(w) in ("exit", "return", "exec", "logout"):
                may_exit = True
            break
        return opened_kinds, closed_count, may_exit

    def _group_may_exit(body, gdepth=0):
        """Return True if a brace group `{ ...; }` (current shell) can invoke exit/return/exec."""
        if gdepth > 6:
            return True
        g_stack = []
        for gk, gc, gprev, gnext in split_top_level(body):
            g_in_case = bool(g_stack and g_stack[-1] == "case")
            if gk == "cmd":
                gtoks = tokenize(strip_unquoted_comment(gc))
                if gtoks:
                    opened, closed, g_exit = _segment_compound_delta_and_exit(gtoks, in_case=g_in_case)
                    if g_exit and (g_in_case or (gprev not in ("|", "|&") and gnext not in ("|", "|&", "&"))):
                        return True
                    g_stack.extend(opened)
                    for _ in range(closed):
                        if g_stack:
                            g_stack.pop()
            elif gk == "group":
                if not g_in_case and (gprev in ("|", "|&") or gnext in ("|", "|&", "&")):
                    continue
                if _group_may_exit(gc, gdepth + 1):
                    return True
        return False

    def has_later_wait(start_idx):
        saw_later_bg = False
        block_stack = []
        for future_kind, future_content, fprev, fnext in items[start_idx + 1 :]:
            in_case = bool(block_stack and block_stack[-1] == "case")
            if future_kind == "group":
                # Brace groups execute in the current shell; an `exit`/`return`/`exec` inside can exit early.
                if fprev not in ("|", "|&") and fnext not in ("|", "|&", "&") and _group_may_exit(future_content):
                    return False
                if fnext == "&":
                    saw_later_bg = True
                continue
            if future_kind == "cmd":
                clean_seg = strip_unquoted_comment(future_content).strip()
                raw_toks = tokenize(clean_seg)
                if raw_toks:
                    opened, closed, may_exit = _segment_compound_delta_and_exit(raw_toks, in_case=in_case)
                    # Any reachable or conditional exit/return/exec in the owning shell can skip later waits.
                    # Inside `case`, `|` separates arm patterns rather than forming a pipeline.
                    if may_exit and (in_case or (fprev not in ("|", "|&") and fnext not in ("|", "|&", "&"))):
                        return False
                    # Only a literal unquoted top-level `wait` outside compound blocks, not conditional,
                    # not piped, not backgrounded, and joining either all jobs (`wait`) or the immediately
                    # preceding unquoted/double-quoted `$!` joins the job.
                    if (
                        not block_stack
                        and not opened
                        and closed == 0
                        and raw_toks[0] == "wait"
                        and fprev not in ("&&", "||", "|", "|&")
                        and fnext not in ("|", "|&", "&")
                    ):
                        # Require an exact unquoted `wait` match so `"wait" '$!'` / `'wait' '$!'` are NOT misread.
                        m_wait = re.match(r"^wait(?:\s+(.*))?$", clean_seg)
                        if m_wait:
                            tail = (m_wait.group(1) or "").strip()
                            if tail == "--":
                                tail = ""
                            elif tail.startswith("-- "):
                                tail = tail[3:].strip()
                            if not tail:
                                return True
                            if not saw_later_bg and tail in ("$!", '"$!"', "${!}", '"${!}"'):
                                return True
                    block_stack.extend(opened)
                    for _ in range(closed):
                        if block_stack:
                            block_stack.pop()
            if fnext == "&" and fprev != "compound_redir":
                saw_later_bg = True
        return False

    def is_in_background_unit(idx):
        """Return (in_bg, bg_end_idx, has_and_or) for the pipeline or &&/|| list containing `idx`."""
        has_and_or = False
        j = idx
        while j < len(items):
            if (
                items[j][0] in ("group", "subshell")
                and j + 1 < len(items)
                and items[j + 1][0] == "cmd"
                and items[j + 1][2] == "compound_redir"
                and _is_redirection_only(items[j + 1][1])
            ):
                j += 1
                continue
            op = items[j][3]
            if op == "&":
                return True, j, has_and_or
            if op in ("|", "|&"):
                j += 1
                continue
            if op in ("&&", "||"):
                has_and_or = True
                j += 1
                continue
            return False, j, False
        return False, idx, False

    def _enter_loop(loop_start_idx, loop_kw):
        nonlocal active_states
        mut_vars, inv_all, loop_has_dir = _collect_loop_mutations(items, loop_start_idx, cur_funcs)
        if inv_all:
            _invalidate_all_vars(active_vars)
            active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True, clear_stack=True)
        else:
            for mv in mut_vars:
                active_vars[mv] = None
                if mv == "OLDPWD":
                    active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True)
        if loop_has_dir:
            active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True, clear_stack=True)
        cf_stack.append({
            "kind": "loop",
            "start_idx": loop_start_idx,
            "is_cond_loop": loop_kw in ("while", "until"),
            "entry_states": set(active_states),
            "entry_vars": dict(active_vars),
            "entry_funcs": _clone_funcs(cur_funcs),
            "break_branches": [],
            "continue_branches": [],
            "has_dir": loop_has_dir,
            "iters": 0,
        })

    def _push_if_frame():
        cf_stack.append({
            "kind": "if",
            "pre_states": set(active_states),
            "pre_vars": dict(active_vars),
            "pre_funcs": _clone_funcs(cur_funcs),
            "cond_states": None,
            "cond_vars": None,
            "cond_funcs": None,
            "exit_states": [],
            "exit_vars": [],
            "exit_funcs": [],
            "has_else": False,
        })

    def _push_case_frame():
        cf_stack.append({
            "kind": "case",
            "pre_states": set(active_states),
            "pre_vars": dict(active_vars),
            "pre_funcs": _clone_funcs(cur_funcs),
            "exit_states": [],
            "exit_vars": [],
            "exit_funcs": [],
        })

    def _handle_nested_openers(toks_tail, is_reentering_flag, seg_idx):
        j_o = 0
        while j_o < len(toks_tail):
            w_o = toks_tail[j_o]
            if w_o in ("!", "time", "-p"):
                j_o += 1
                continue
            if w_o == "case":
                _push_case_frame()
            elif w_o == "if":
                _push_if_frame()
                _handle_nested_openers(toks_tail[j_o + 1 :], is_reentering_flag, seg_idx)
            elif w_o in ("for", "select", "while", "until"):
                if not is_reentering_flag:
                    _enter_loop(seg_idx, w_o)
            break

    def _build_tracked_extra_strs(unwrapped_toks, c_dir, oldp_dir):
        """Build extra candidate strings with tracked literal variables expanded (for repo rule matching)."""
        tracked_only = {k: v for k, v in active_vars.items() if v is not None}
        if not tracked_only:
            return []
        expanded_toks = []
        changed = False
        for t in unwrapped_toks:
            if "$" in t and "`" not in t:
                exp = _expand_chunk(t, "d", c_dir, oldp_dir, tracked_only, for_dir=False)
                if exp is not None and exp != t:
                    expanded_toks.append(exp)
                    changed = True
                    continue
            expanded_toks.append(t)
        if not changed:
            return []
        extras = [" ".join(expanded_toks)]
        s_toks = _unwrap_shell_script_tokens(expanded_toks)
        if s_toks:
            s_str = " ".join(s_toks)
            extras.append(s_str)
            extras.append(f"{os.path.basename(expanded_toks[0])} {s_str}")
        return extras

    def _record_func_defs(fnames, fbody, fsub, child_only, last_pipe, fdef_failable_redir=False):
        if child_only:
            return
        entry = (fbody, fsub, bool(fdef_failable_redir))
        for fn in fnames:
            if last_pipe:
                if fn in cur_funcs:
                    defs = list(dict.fromkeys(cur_funcs[fn]["defs"] + [entry]))
                    cur_funcs[fn] = {"defs": defs, "maybe": True}
                else:
                    cur_funcs[fn] = {"defs": [entry], "maybe": True}
            else:
                cur_funcs[fn] = {"defs": [entry], "maybe": False}

    def _all_enclosing_loops():
        return list(outer_loops or ()) + [fr for fr in cf_stack if fr["kind"] == "loop"]

    item_idx = 0
    reentering_loop_idx = None
    while item_idx < len(items):
        cur_idx = item_idx
        item_idx += 1
        kind, content, prev_op, next_op = items[cur_idx]
        is_reentering = (reentering_loop_idx == cur_idx)
        reentering_loop_idx = None

        # Negation prefix token emitted before `{ ... }` / `( ... )` / `f() { ... }`
        if kind == "cmd" and next_op == "negate_prefix" and content.strip() == "!":
            pipeline_negated = not pipeline_negated
            continue

        # Trailing redirections on a preceding group/subshell/funcdef are transparent to conditional channels.
        if prev_op == "compound_redir":
            cr_tokens = tokenize(content)
            cr_heredocs = [t for t in cr_tokens if t in merged_heredocs]
            if cr_heredocs:
                for tok in cr_heredocs:
                    entry = merged_heredocs.get(tok)
                    if isinstance(entry, dict) and not entry.get("quoted", True):
                        st_hd = set(active_states) if active_states else set(all_seen_states)
                        for subst_cmd in extract_unquoted_heredoc_substs(entry.get("body", "")):
                            res, _ss, _sv, _sf = _eval_command(
                                subst_cmd, {s[0] for s in st_hd}, policy_cache, depth + 1, inherited_wrappers, merged_heredocs, None, inherited_env, is_foreground, harness,
                                start_states=st_hd, shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=_clone_funcs(cur_funcs),
                            )
                            worst = merge_decisions(worst, res)
                            if worst and worst[0] == "deny":
                                return _ret(worst)
            continue

        if not is_reentering and kind != "subst":
            if prev_op not in ("|", "|&"):
                if prev_op == "&&":
                    if in_conditional:
                        active_states = set(cond_true_states)
                        active_vars = dict(cond_true_vars)
                        cur_funcs = _clone_funcs(cond_true_funcs)
                elif prev_op == "||":
                    if in_conditional:
                        active_states = set(cond_false_states)
                        active_vars = dict(cond_false_vars)
                        cur_funcs = _clone_funcs(cond_false_funcs)
                elif prev_op in (";", "\n", "&"):
                    _flush_conditional()
                    list_start_states = set(active_states)
                    list_start_vars = dict(active_vars)
                    list_start_exported = set(cur_exported)
                    list_start_funcs = _clone_funcs(cur_funcs)
                pipe_prev_op = prev_op
                pipe_pre_states = set(active_states)
                pipe_pre_vars = dict(active_vars)
                pipe_pre_funcs = _clone_funcs(cur_funcs)

        if active_states:
            all_seen_states |= active_states

        seg_pre_states = set(active_states)
        seg_pre_vars = dict(active_vars)
        seg_pre_funcs = _clone_funcs(cur_funcs)

        if len(active_states) > MAX_DIR_STATES:
            return _ret((
                "deny",
                "Too many ambiguous directory states to verify repository guardrails; simplify directory switching.",
            ))

        # In Zsh, the final pipeline stage runs in the parent shell (whereas Bash runs it in a child subshell).
        # Left/middle pipeline stages and backgrounded commands run in a child shell in both Bash and Zsh.
        strictly_child_shell = next_op in ("|", "|&", "&")
        is_last_pipe_stage = prev_op in ("|", "|&") and not strictly_child_shell
        in_bg_unit, bg_end_idx, bg_has_and_or = is_in_background_unit(cur_idx)
        bg_joined_by_wait = in_bg_unit and has_later_wait(bg_end_idx)
        seg_foreground = is_foreground and (not in_bg_unit or bg_joined_by_wait)

        # Rule 3: Unredirected shell backgrounding (`&`), covering simple commands, full pipelines,
        # compound groups/subshells, and backgrounded `&&`/`||` lists unless joined unconditionally by `wait`.
        if is_foreground and in_bg_unit and kind in ("cmd", "group", "subshell") and not bg_joined_by_wait:
            if bg_has_and_or or prev_op in ("&&", "||"):
                return _ret((
                    "deny",
                    "[hang-unredirected-bg] Backgrounding a compound `&&`/`||` list with `&` leaves the background subshell holding tool stdout/stderr open. "
                    "Use instead: wrap and redirect the whole list, e.g. `( cmd1 && cmd2 ) </dev/null >/tmp/cmd.log 2>&1 &`, or join unconditionally with `wait`.",
                ))
            eff_next_op = next_op
            redir_seg = content
            if kind in ("group", "subshell"):
                redir_seg = ""
                if cur_idx + 1 < len(items):
                    nxt_kind, nxt_content, nxt_prev, nxt_next = items[cur_idx + 1]
                    if nxt_kind == "cmd" and nxt_prev == "compound_redir" and _is_redirection_only(nxt_content):
                        redir_seg = nxt_content
                        eff_next_op = nxt_next
                if not redir_seg and kind == "subshell":
                    inner_items = split_top_level(content)
                    if len(inner_items) == 1 and inner_items[0][0] == "cmd":
                        redir_seg = inner_items[0][1]
            if kind != "cmd" or not _is_redirection_only(content):
                init_out = "pipe" if eff_next_op in ("|", "|&") else "tool"
                _out_st, _err_st, fds = scan_stdio_redirections(
                    redir_seg, initial_stdout=init_out, initial_stderr="tool"
                )
                if eff_next_op == "|&":
                    fds[2] = fds[1]
                if eff_next_op in ("|", "|&"):
                    pipe_ok = all(st in ("pipe", "file", "closed", "stdin") for st in fds.values())
                else:
                    pipe_ok = all(st in ("file", "closed", "stdin") for st in fds.values())
                if not pipe_ok:
                    return _ret((
                        "deny",
                        "[hang-unredirected-bg] Backgrounding a command with `&` without redirecting all tool output descriptors away from the tool pipe can hang waiting for EOF. "
                        "Use instead: redirect stdin/stdout/stderr (e.g. </dev/null >/tmp/cmd.log 2>&1 &) or join unconditionally with `wait`.",
                    ))

        if kind == "funcdef":
            fnames, fbody, fsub = content
            fdef_has_failable_redir = (
                cur_idx + 1 < len(items)
                and items[cur_idx + 1][0] == "cmd"
                and items[cur_idx + 1][2] == "compound_redir"
                and _compound_redir_is_failable(items[cur_idx + 1][1], merged_heredocs)
            )
            _record_func_defs(
                fnames, fbody, fsub, strictly_child_shell, is_last_pipe_stage,
                fdef_failable_redir=fdef_has_failable_redir,
            )
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
            continue

        if kind in ("subshell", "subst"):
            sub_wrappers = {w for w in (inherited_wrappers or set()) if w != "timeout_kill"}
            if "timeout_kill_group" in sub_wrappers:
                sub_wrappers.add("timeout_kill")
            eval_sub_states = set(active_states) if active_states else set(all_seen_states)
            eval_sub_cwds = {s[0] for s in eval_sub_states}
            # Subshell / command substitution inherits a copy of dir states and vars, never leaking changes out.
            if kind == "subst" and stdin_heredocs and re.search(r"\bcat\b", content):
                for tok in stdin_heredocs:
                    entry = merged_heredocs.get(tok)
                    body = entry["body"] if isinstance(entry, dict) else (entry or "")
                    if body.strip():
                        res, _ss, _sv, _sf = _eval_command(
                            body, eval_sub_cwds, policy_cache, depth + 1, sub_wrappers, merged_heredocs, None, inherited_env, seg_foreground, harness,
                            start_states=set(eval_sub_states), shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=_clone_funcs(cur_funcs),
                        )
                        worst = merge_decisions(worst, res)
                        if worst and worst[0] == "deny":
                            return _ret(worst)
            res, _sub_states, _sub_vars, _sub_funcs = _eval_command(
                content, eval_sub_cwds, policy_cache, depth + 1, sub_wrappers, merged_heredocs, stdin_heredocs, inherited_env, seg_foreground, harness,
                start_states=set(eval_sub_states), shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=_clone_funcs(cur_funcs),
            )
            worst = merge_decisions(worst, res)
            if worst and worst[0] == "deny":
                return _ret(worst)
            if kind == "subshell":
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
            continue

        if kind == "group":
            # Brace group runs in parent shell unless piped/backgrounded (and in Zsh also when last pipe stage).
            pass_loops = _all_enclosing_loops() if (not strictly_child_shell and not is_last_pipe_stage) else None
            pass_returns = func_return_collector if not strictly_child_shell else None
            group_negated_returns = [] if (pass_returns is not None and pipeline_negated) else None
            has_group_redir = (
                cur_idx + 1 < len(items)
                and items[cur_idx + 1][0] == "cmd"
                and items[cur_idx + 1][2] == "compound_redir"
                and _compound_redir_is_failable(items[cur_idx + 1][1], merged_heredocs)
            )
            res, group_states, group_vars, group_funcs = _eval_command(
                content, _active_cwds_set(), policy_cache, depth + 1, inherited_wrappers, merged_heredocs, stdin_heredocs, inherited_env, seg_foreground, harness,
                start_states=set(active_states), shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=_clone_funcs(cur_funcs),
                outer_loops=pass_loops,
                func_return_collector=(group_negated_returns if group_negated_returns is not None else pass_returns),
            )
            if group_negated_returns:
                for _rtag, rst, rvr, rfn in group_negated_returns:
                    pass_returns.append(("both", rst, rvr, rfn))
            worst = merge_decisions(worst, res)
            if is_last_pipe_stage or (has_group_redir and not strictly_child_shell):
                active_states, active_vars, cur_funcs = _merge_branches([
                    (active_states, active_vars, cur_funcs),
                    (group_states, group_vars, group_funcs),
                ])
            elif not strictly_child_shell:
                active_states = group_states
                active_vars = group_vars
                cur_funcs = group_funcs
            if worst and worst[0] == "deny":
                return _ret(worst)
            # If a non-child brace group without redirections unconditionally exited (empty group_states), it cannot fall through.
            grp_fail_mode = "post" if (not strictly_child_shell and not is_last_pipe_stage and not has_group_redir and not active_states) else "both"
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode=grp_fail_mode)
            continue

        rich_tokens = tokenize_rich(content)
        tokens = [_rich_text(rt) for rt in rich_tokens]
        if not tokens:
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
            continue

        # Track shell control-flow structures (`if`/`elif`/`else`/`fi`, `case`/`esac`, loops) for sound
        # directory, variable, and function merging across branches and iterations.
        raw_head = tokens[0]
        if raw_head == "if":
            _push_if_frame()
            _handle_nested_openers(tokens[1:], is_reentering, cur_idx)
        elif raw_head == "then" and cf_stack and cf_stack[-1]["kind"] == "if":
            if cf_stack[-1]["cond_states"] is None:
                cf_stack[-1]["cond_states"] = set(active_states)
                cf_stack[-1]["cond_vars"] = dict(active_vars)
                cf_stack[-1]["cond_funcs"] = _clone_funcs(cur_funcs)
            _handle_nested_openers(tokens[1:], is_reentering, cur_idx)
        elif raw_head == "elif" and cf_stack and cf_stack[-1]["kind"] == "if":
            _flush_conditional()
            frame = cf_stack[-1]
            frame["exit_states"].append(set(active_states))
            frame["exit_vars"].append(dict(active_vars))
            frame["exit_funcs"].append(_clone_funcs(cur_funcs))
            active_states = set(frame["cond_states"] if frame["cond_states"] is not None else frame["pre_states"])
            active_vars = dict(frame["cond_vars"] if frame["cond_vars"] is not None else frame["pre_vars"])
            cur_funcs = _clone_funcs(frame["cond_funcs"] if frame["cond_funcs"] is not None else frame["pre_funcs"])
            _handle_nested_openers(tokens[1:], is_reentering, cur_idx)
        elif raw_head == "else" and cf_stack and cf_stack[-1]["kind"] == "if":
            _flush_conditional()
            frame = cf_stack[-1]
            frame["exit_states"].append(set(active_states))
            frame["exit_vars"].append(dict(active_vars))
            frame["exit_funcs"].append(_clone_funcs(cur_funcs))
            frame["has_else"] = True
            active_states = set(frame["cond_states"] if frame["cond_states"] is not None else frame["pre_states"])
            active_vars = dict(frame["cond_vars"] if frame["cond_vars"] is not None else frame["pre_vars"])
            cur_funcs = _clone_funcs(frame["cond_funcs"] if frame["cond_funcs"] is not None else frame["pre_funcs"])
            _handle_nested_openers(tokens[1:], is_reentering, cur_idx)
        elif raw_head == "fi":
            _flush_conditional()
            if cf_stack and cf_stack[-1]["kind"] == "if":
                frame = cf_stack.pop()
                branches = list(zip(frame["exit_states"], frame["exit_vars"], frame["exit_funcs"]))
                branches.append((set(active_states), dict(active_vars), _clone_funcs(cur_funcs)))
                if not frame["has_else"]:
                    branches.append((
                        set(frame["cond_states"] if frame["cond_states"] is not None else frame["pre_states"]),
                        dict(frame["cond_vars"] if frame["cond_vars"] is not None else frame["pre_vars"]),
                        _clone_funcs(frame["cond_funcs"] if frame["cond_funcs"] is not None else frame["pre_funcs"]),
                    ))
                active_states, active_vars, cur_funcs = _merge_branches(branches)
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
            continue
        elif raw_head == "case":
            _push_case_frame()
        elif raw_head == "esac":
            _flush_conditional()
            if cf_stack and cf_stack[-1]["kind"] == "case":
                frame = cf_stack.pop()
                branches = [(frame["pre_states"], frame["pre_vars"], frame["pre_funcs"])]
                branches.extend(zip(frame["exit_states"], frame["exit_vars"], frame["exit_funcs"]))
                branches.append((set(active_states), dict(active_vars), _clone_funcs(cur_funcs)))
                active_states, active_vars, cur_funcs = _merge_branches(branches)
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
            continue
        elif raw_head in ("for", "select", "while", "until"):
            if not is_reentering:
                _enter_loop(cur_idx, raw_head)
            if raw_head in ("while", "until"):
                _handle_nested_openers(tokens[1:], is_reentering, cur_idx)
        elif raw_head == "do":
            _handle_nested_openers(tokens[1:], is_reentering, cur_idx)
        elif raw_head == "done":
            _flush_conditional()
            if cf_stack and cf_stack[-1]["kind"] == "loop":
                frame = cf_stack[-1]
                iter_branches = [(set(active_states), dict(active_vars), _clone_funcs(cur_funcs))] + list(frame["continue_branches"])
                iter_st, iter_vr, iter_fn = _merge_branches(iter_branches)
                if frame["has_dir"] or frame["continue_branches"]:
                    norm_post = _invalidate_oldpwd_and_stack(iter_st, clear_oldpwd=True, clear_stack=True)
                    next_entry_states, next_entry_vars, next_entry_funcs = _merge_branches([
                        (frame["entry_states"], frame["entry_vars"], frame["entry_funcs"]),
                        (norm_post, iter_vr, iter_fn),
                    ])
                    if (
                        next_entry_states != frame["entry_states"]
                        or next_entry_vars != frame["entry_vars"]
                        or next_entry_funcs != frame["entry_funcs"]
                    ):
                        if (
                            len(next_entry_states) > MAX_DIR_STATES
                            or frame["iters"] >= MAX_LOOP_ITERS
                            or total_loop_reentries >= MAX_TOTAL_LOOP_REENTRIES
                        ):
                            return _ret((
                                "deny",
                                "Too many or unbounded directory transitions inside loop; simplify directory switching or use a subshell so repository guardrails can be verified.",
                            ))
                        frame["entry_states"] = next_entry_states
                        frame["entry_vars"] = next_entry_vars
                        frame["entry_funcs"] = next_entry_funcs
                        frame["iters"] += 1
                        total_loop_reentries += 1
                        active_states = set(next_entry_states)
                        active_vars = dict(next_entry_vars)
                        cur_funcs = _clone_funcs(next_entry_funcs)
                        if frame["is_cond_loop"]:
                            reentering_loop_idx = frame["start_idx"]
                            item_idx = frame["start_idx"]
                        else:
                            item_idx = frame["start_idx"] + 1
                        continue
                cf_stack.pop()
                exit_branches = [
                    (set(active_states), dict(active_vars), _clone_funcs(cur_funcs)),
                    (frame["entry_states"], frame["entry_vars"], frame["entry_funcs"]),
                ] + list(frame["break_branches"])
                active_states, active_vars, cur_funcs = _merge_branches(exit_branches)
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
            continue
        elif raw_head in ("!", "time"):
            _handle_nested_openers(tokens[1:], is_reentering, cur_idx)
        elif cf_stack and cf_stack[-1]["kind"] == "case":
            # Inside a case block, a new arm pattern starts fresh from pre_states/pre_vars (also retaining
            # prior arm state in exit_states/exit_vars).
            if _find_case_arm_rparen(raw_head) >= 0 or (
                len(tokens) >= 2 and tokens[1] == ")" and not ASSIGN_OP_RE.match(raw_head)
            ):
                frame = cf_stack[-1]
                frame["exit_states"].append(set(active_states))
                frame["exit_vars"].append(dict(active_vars))
                frame["exit_funcs"].append(_clone_funcs(cur_funcs))
                active_states, active_vars, cur_funcs = _merge_branches([
                    (active_states, active_vars, cur_funcs),
                    (frame["pre_states"], frame["pre_vars"], frame["pre_funcs"]),
                ])
                # Case arm alternation `a|b)` is not a shell pipeline continuation.
                if prev_op == "|":
                    is_last_pipe_stage = False
                    pipe_prev_op = None
                    pipeline_negated = False

        in_case_ctx = bool(cf_stack and cf_stack[-1]["kind"] == "case")
        if _leading_negation_parity(tokens, in_case=in_case_ctx):
            pipeline_negated = not pipeline_negated
        attached_heredocs = [t for t in tokens if t in merged_heredocs]
        rich_tokens = [rt for rt, t in zip(rich_tokens, tokens) if t not in merged_heredocs]
        rich_tokens = _strip_shell_prefixes_rich(rich_tokens, in_case=in_case_ctx)
        tokens = [_rich_text(rt) for rt in rich_tokens]
        # Unquoted heredoc bodies still expand `$(...)` and backticks in Bash
        # even when attached to non-shell commands (e.g. `cat <<EOF`).
        if attached_heredocs:
            for tok in attached_heredocs:
                entry = merged_heredocs.get(tok)
                if isinstance(entry, dict) and not entry.get("quoted", True):
                    st_hd = set(active_states) if active_states else set(all_seen_states)
                    for subst_cmd in extract_unquoted_heredoc_substs(entry.get("body", "")):
                        res, _ss, _sv, _sf = _eval_command(
                            subst_cmd, {s[0] for s in st_hd}, policy_cache, depth + 1, inherited_wrappers, merged_heredocs, None, inherited_env, seg_foreground, harness,
                            start_states=st_hd, shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=_clone_funcs(cur_funcs),
                        )
                        worst = merge_decisions(worst, res)
                        if worst and worst[0] == "deny":
                            return _ret(worst)
        if not tokens:
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
            continue

        # Invalidate any variables mutated via parameter-expansion assignments (`${NAME::=...}`, `${NAME:=...}`, `${NAME=...}`).
        param_mut_vars, param_inv_all = _find_param_assign_vars(rich_tokens)
        if not strictly_child_shell and (param_mut_vars or param_inv_all):
            if param_inv_all:
                _invalidate_all_vars(active_vars)
                active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True)
            else:
                for pv in param_mut_vars:
                    active_vars[pv] = None
                    if pv == "OLDPWD":
                        active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True)

        # Handle standalone variable assignments and shell builtins (cd/pushd/popd/dirs/export/unset/read/etc.).
        prefix_assign_rts, post_assign_rts = _split_leading_assigns_rich(rich_tokens)
        if not post_assign_rts:
            if not strictly_child_shell:
                active_states = _apply_var_assignments(
                    prefix_assign_rts,
                    active_states,
                    active_vars,
                    invalidate_only=is_last_pipe_stage,
                )
                # Re-apply parameter-expansion assignment invalidation if a later RHS mutated an earlier var.
                if param_inv_all:
                    _invalidate_all_vars(active_vars)
                    active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True)
                else:
                    for pv in param_mut_vars:
                        active_vars[pv] = None
                        if pv == "OLDPWD":
                            active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True)
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
            continue

        # Single-command function definitions without brace/subshell body (e.g. `f() cd /tmp` or `function f cd /tmp`).
        post_head_txt = _rich_text(post_assign_rts[0])
        if (
            not prefix_assign_rts
            and post_head_txt.endswith("()")
            and IDENT_RE.match(post_head_txt[:-2])
        ):
            _record_func_defs(
                (post_head_txt[:-2],),
                " ".join(_rich_text(rt) for rt in post_assign_rts[1:]),
                False,
                strictly_child_shell,
                is_last_pipe_stage,
                fdef_failable_redir=bool(attached_heredocs),
            )
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
            continue
        if (
            not prefix_assign_rts
            and post_head_txt == "function"
            and len(post_assign_rts) >= 2
        ):
            fn_cand = _rich_text(post_assign_rts[1]).rstrip("()")
            if IDENT_RE.match(fn_cand):
                _record_func_defs(
                    (fn_cand,),
                    " ".join(_rich_text(rt) for rt in post_assign_rts[2:]),
                    False,
                    strictly_child_shell,
                    is_last_pipe_stage,
                    fdef_failable_redir=bool(attached_heredocs),
                )
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
                continue

        used_command_bypass = post_head_txt in ("command", "builtin")
        cmd_rts, is_cmd_lookup = _strip_builtin_prefixes_rich(post_assign_rts)
        did_func_call = False
        func_maybe = False
        func_has_in_shell = False
        func_has_failable_redir = False
        func_post_states = set()
        func_true_states = set()
        func_false_states = set()
        func_written_vars = set()
        func_post_funcs_list = []
        func_true_funcs_list = []
        func_false_funcs_list = []
        exec_replaces_shell = False

        if not is_cmd_lookup and cmd_rts:
            # Expand tracked literal command-head variables before builtin/function dispatch when unambiguous.
            if _rich_has_expandable_dollar_or_bt(cmd_rts[0]):
                head_cands = set()
                for c_h, oldp_h, _stk_h in active_states:
                    eh = _expand_cmd_head_rich(cmd_rts[0], c_h, oldp_h, active_vars)
                    if not eh:
                        head_cands = set()
                        break
                    head_cands.add(tuple(eh))
                if len(head_cands) == 1:
                    eh_only = next(iter(head_cands))
                    cmd_rts = [[(t_e, "s")] for t_e in eh_only] + cmd_rts[1:]

            first_raw = _rich_text(cmd_rts[0])
            first_base = os.path.basename(first_raw)
            is_bare_name = "/" not in first_raw

            # Recorded shell function invocation: strictly bare names only (never `/usr/bin/mix` or `./f`).
            # Do NOT `continue`: literal call tokens are ALWAYS also evaluated below so a function
            # definition (or conditional/unset definition) can never mask a guarded command.
            if not used_command_bypass and is_bare_name and first_raw in cur_funcs:
                did_func_call = True
                finfo = cur_funcs[first_raw]
                func_maybe = bool(finfo["maybe"])
                func_call_has_failable_redir = _segment_has_failable_redirection(rich_tokens, attached_heredocs)

                # Extract & expand concrete call arguments in caller scope BEFORE applying command-scoped
                # prefix assignments (`A=az; A=echo run "$A" ...` passes `az`, not `echo`).
                # Standalone process substitutions (`<(...)` / `>(...)`) are single positional arguments.
                call_args = []
                arg_i = 1
                while arg_i < len(cmd_rts):
                    rstep = _rich_redirection_step(cmd_rts, arg_i)
                    if rstep:
                        arg_i += rstep
                        continue
                    if _has_unquoted_proc_subst(cmd_rts[arg_i]):
                        end_ps, _bal_ps = _consume_proc_subst_end(cmd_rts, arg_i)
                        call_args.append(" ".join(_rich_text(rt) for rt in cmd_rts[arg_i:end_ps]))
                        arg_i = end_ps
                        continue
                    a_rt = cmd_rts[arg_i]
                    a_txt = _rich_text(a_rt)
                    if _rich_has_expandable_dollar_or_bt(a_rt) and active_states:
                        exp_vals = set()
                        for c_a, oldp_a, _stk_a in active_states:
                            ev = expand_rich_token(a_rt, c_a, oldpwd=oldp_a, shell_vars=active_vars, for_dir=False)
                            if ev is None:
                                exp_vals = set()
                                break
                            exp_vals.add(ev)
                        call_args.append(next(iter(exp_vals)) if len(exp_vals) == 1 else a_txt)
                    else:
                        call_args.append(a_txt)
                    arg_i += 1

                f_call_vars = dict(active_vars)
                f_call_states = set(active_states)
                f_call_exported = set(cur_exported)
                f_call_env = {k: set(v) for k, v in (inherited_env or {}).items()}
                for k_v, v_v in active_vars.items():
                    if v_v is None:
                        f_call_env.pop(k_v, None)
                    elif k_v in cur_exported:
                        f_call_env[k_v] = {v_v}
                if prefix_assign_rts:
                    f_call_states = _apply_var_assignments(
                        prefix_assign_rts,
                        f_call_states,
                        f_call_vars,
                        exported_vars=f_call_exported,
                        mark_export=True,
                    )
                    for p_rt in prefix_assign_rts:
                        p_txt = _rich_text(p_rt)
                        m_pa = ASSIGN_OP_RE.match(p_txt)
                        if m_pa:
                            func_written_vars.add(m_pa.group(1))
                        _record_env_assign(
                            f_call_env,
                            p_txt,
                            f_call_env,
                            rich_token=p_rt,
                            cwd=(next(iter(active_states))[0] if active_states else None),
                            oldpwd=(next(iter(active_states))[1] if active_states else None),
                            shell_vars=active_vars,
                        )

                if func_maybe or is_last_pipe_stage or func_call_has_failable_redir:
                    if func_call_has_failable_redir:
                        func_has_failable_redir = True
                    func_true_states |= active_states
                    func_false_states |= active_states
                    func_post_states |= active_states
                    func_true_funcs_list.append(cur_funcs)
                    func_false_funcs_list.append(cur_funcs)
                    func_post_funcs_list.append(cur_funcs)

                for fbody, fsub, fdef_failable_redir in finfo["defs"]:
                    if fdef_failable_redir:
                        func_has_failable_redir = True
                        func_true_states |= active_states
                        func_false_states |= active_states
                        func_post_states |= active_states
                        func_true_funcs_list.append(cur_funcs)
                        func_false_funcs_list.append(cur_funcs)
                        func_post_funcs_list.append(cur_funcs)

                    shift_overflow = False
                    if fbody.strip() and POS_ARG_REF_RE.search(fbody):
                        eval_bodies, shift_overflow = _expand_func_body_with_shifts(fbody, call_args)
                    else:
                        eval_bodies = [fbody]

                    def_seen_cwds = {s[0] for s in f_call_states}
                    for eval_body in eval_bodies:
                        if eval_body.strip():
                            f_returns = []
                            f_res, f_st, f_vr, f_fn = _eval_command(
                                eval_body, {s[0] for s in f_call_states}, policy_cache, depth + 1, inherited_wrappers,
                                merged_heredocs, stdin_heredocs, f_call_env, seg_foreground, harness,
                                start_states=set(f_call_states), shell_vars=dict(f_call_vars),
                                exported_vars=set(f_call_exported), defined_funcs=_clone_funcs(cur_funcs),
                                func_return_collector=f_returns,
                            )
                            worst = merge_decisions(worst, f_res)
                            if worst and worst[0] == "deny":
                                return _ret(worst)
                            f_true_st = set(f_st)
                            f_false_st = set(f_st)
                            f_true_fns = [f_fn] if f_st else []
                            f_false_fns = [f_fn] if f_st else []
                            if f_returns:
                                for rtag, rst, rvr, rfn in f_returns:
                                    func_written_vars.update(rvr.keys())
                                    if rtag in ("true", "both"):
                                        f_true_st |= rst
                                        f_true_fns.append(rfn)
                                    if rtag in ("false", "both"):
                                        f_false_st |= rst
                                        f_false_fns.append(rfn)
                        else:
                            f_true_st = set(f_call_states)
                            f_false_st = set(f_call_states)
                            f_vr = {}
                            f_true_fns = [_clone_funcs(cur_funcs)]
                            f_false_fns = [_clone_funcs(cur_funcs)]
                        def_seen_cwds |= {s[0] for s in f_true_st} | {s[0] for s in f_false_st}
                        if not fsub and not strictly_child_shell:
                            func_has_in_shell = True
                            func_true_states |= f_true_st
                            func_false_states |= f_false_st
                            func_post_states |= f_true_st | f_false_st
                            func_written_vars.update(f_vr.keys())
                            func_true_funcs_list.extend(f_true_fns)
                            func_false_funcs_list.extend(f_false_fns)
                            func_post_funcs_list.extend(f_true_fns)
                            func_post_funcs_list.extend(f_false_fns)
                        elif fsub and not strictly_child_shell:
                            func_true_states |= active_states
                            func_false_states |= active_states
                            func_post_states |= active_states
                            func_true_funcs_list.append(cur_funcs)
                            func_false_funcs_list.append(cur_funcs)
                            func_post_funcs_list.append(cur_funcs)

                    if shift_overflow:
                        ovf_cwds = def_seen_cwds | {s[0] for s in func_post_states}
                        has_applicable_policy = any(
                            load_policy(find_git_root(d), policy_cache) is not None for d in ovf_cwds
                        )
                        if has_applicable_policy or _body_may_change_dir(fbody, cur_funcs):
                            return _ret((
                                "deny",
                                "Function shift exploration limit exceeded; simplify positional argument shifting so repository guardrails can be verified.",
                            ))

            # Control-transfer builtins in the current shell: `exit`, `return`, `break`, `continue`, `exec <cmd>`.
            if not did_func_call and is_bare_name and first_raw == "exit":
                if (
                    not strictly_child_shell
                    and not is_last_pipe_stage
                    and not prefix_assign_rts
                    and not _segment_has_failable_redirection(rich_tokens, attached_heredocs)
                    and _is_valid_exit_or_return_args(cmd_rts)
                ):
                    active_states = set()
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
                continue

            if not did_func_call and is_bare_name and first_raw == "return":
                if func_return_collector is not None and not strictly_child_shell:
                    ret_has_failable_redir = _segment_has_failable_redirection(rich_tokens, attached_heredocs)
                    ret_valid_args = _is_valid_exit_or_return_args(cmd_rts)
                    ret_tag = (
                        _classify_return_status(cmd_rts)
                        if (
                            not is_last_pipe_stage
                            and not prefix_assign_rts
                            and not ret_has_failable_redir
                            and ret_valid_args
                            and not pipeline_negated
                        )
                        else "both"
                    )
                    if active_states:
                        func_return_collector.append(
                            (ret_tag, set(active_states), dict(active_vars), _clone_funcs(cur_funcs))
                        )
                    if (
                        not is_last_pipe_stage
                        and not prefix_assign_rts
                        and not ret_has_failable_redir
                        and ret_valid_args
                    ):
                        active_states = set()
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
                continue

            if not did_func_call and is_bare_name and first_raw in ("break", "continue"):
                enclosing_loops = _all_enclosing_loops()
                if enclosing_loops and not strictly_child_shell:
                    b_args = [_rich_text(rt) for rt in cmd_rts[1:]]
                    if not b_args:
                        targets = [enclosing_loops[-1]]
                    elif len(b_args) == 1 and b_args[0].isdigit() and int(b_args[0]) >= 1:
                        lvl = int(b_args[0])
                        targets = [enclosing_loops[max(0, len(enclosing_loops) - lvl)]]
                    else:
                        targets = enclosing_loops
                    branch_snap = (set(active_states), dict(active_vars), _clone_funcs(cur_funcs))
                    key_b = "break_branches" if first_raw == "break" else "continue_branches"
                    for t_fr in targets:
                        t_fr[key_b].append(branch_snap)
                    if not is_last_pipe_stage:
                        active_states = set()
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode="post")
                continue

            if not did_func_call and is_bare_name and first_raw == "exec":
                if (
                    not strictly_child_shell
                    and not is_last_pipe_stage
                    and not prefix_assign_rts
                    and not _segment_has_failable_redirection(rich_tokens, attached_heredocs)
                    and _exec_has_command(cmd_rts, has_heredocs=bool(attached_heredocs))
                ):
                    exec_replaces_shell = True

            if not did_func_call or func_maybe:
                # Compute temporary command-scoped state/vars if prefix assignments precede a builtin.
                if prefix_assign_rts and first_base in ("cd", "pushd", "popd", "dirs"):
                    cmd_vars = dict(active_vars)
                    cmd_states = _apply_var_assignments(prefix_assign_rts, set(active_states), cmd_vars)
                else:
                    cmd_vars = active_vars
                    cmd_states = active_states

                if first_base == "cd":
                    cd_args_rts = cmd_rts[1:]
                    pos_rts = []
                    after_ddash = False
                    for a_rt in cd_args_rts:
                        a_txt = _rich_text(a_rt)
                        if not after_ddash:
                            if a_txt == "--":
                                after_ddash = True
                                continue
                            if a_txt in ("-L", "-P"):
                                continue
                            if a_txt == "-":
                                pos_rts.append(a_rt)
                                continue
                            if (a_txt.startswith("-") or a_txt.startswith("+")) and len(a_txt) > 1:
                                return _ret((
                                    "deny",
                                    f"Cannot determine target directory for `cd {a_txt}`; unsupported option or stack index. Use an explicit `cd <path>` so repository guardrails can be verified.",
                                ))
                        pos_rts.append(a_rt)
                    if len(pos_rts) > 1:
                        return _ret((
                            "deny",
                            "Cannot determine target directory for multi-argument `cd`; use an explicit `cd <path>` so repository guardrails can be verified.",
                        ))
                    next_states = set()
                    if len(pos_rts) == 0:
                        for c, oldp, _stk in cmd_states:
                            home = _lookup_shell_var("HOME", c, oldp, cmd_vars)
                            if not home or not os.path.isabs(home):
                                return _ret((
                                    "deny",
                                    "Cannot determine target directory for `cd` (HOME is unknown). Use an explicit path so repository guardrails can be verified.",
                                ))
                            next_states.add((os.path.abspath(home), c, None))
                    else:
                        target_rt = pos_rts[0]
                        target_txt = _rich_text(target_rt)
                        for c, oldp, _stk in cmd_states:
                            expanded = expand_rich_token(target_rt, c, oldpwd=oldp, shell_vars=cmd_vars, for_dir=True)
                            if not expanded:
                                return _ret((
                                    "deny",
                                    f"Cannot determine target directory for `cd {target_txt}`. Use an explicit path so repository guardrails can be verified.",
                                ))
                            # Interpret `-` as OLDPWD after variable expansion (`X=-; cd "$X"`) AND after `--` (`cd -- -`).
                            if expanded == "-":
                                prev_dir = cmd_vars["OLDPWD"] if "OLDPWD" in cmd_vars else oldp
                                if not prev_dir or not os.path.isabs(prev_dir):
                                    return _ret((
                                        "deny",
                                        "Cannot determine target directory for `cd -`; previous directory is unknown. Use an explicit path so repository guardrails can be verified.",
                                    ))
                                next_states.add((os.path.abspath(prev_dir), c, None))
                                continue
                            if not after_ddash and (expanded.startswith("-") or expanded.startswith("+")) and len(expanded) > 1:
                                return _ret((
                                    "deny",
                                    f"Cannot determine target directory for `cd {target_txt}`; expanded value `{expanded}` is an option or stack index. Use an explicit `cd <path>` so repository guardrails can be verified.",
                                ))
                            if not os.path.isabs(expanded):
                                cdpath = _lookup_shell_var("CDPATH", c, oldp, cmd_vars)
                                if (cdpath is not None and cdpath != "") or (
                                    cmd_vars is not None and "CDPATH" in cmd_vars and cmd_vars["CDPATH"] is None
                                ):
                                    return _ret((
                                        "deny",
                                        f"Cannot determine target directory for `cd {target_txt}` (CDPATH is set). Use an explicit path so repository guardrails can be verified.",
                                    ))
                            resolved = os.path.abspath(os.path.join(c, expanded))
                            # Mark stack=None because Zsh AUTO_PUSHD pushes old cwd while Bash leaves stack untouched.
                            next_states.add((resolved, c, None))
                    if len(next_states) > MAX_DIR_STATES:
                        return _ret((
                            "deny",
                            "Too many ambiguous directory states after `cd`; use an explicit path so repository guardrails can be verified.",
                        ))
                    if is_last_pipe_stage:
                        active_states = active_states | next_states
                        active_vars["OLDPWD"] = None
                        active_vars["PWD"] = None
                    elif not strictly_child_shell:
                        active_states = next_states
                        active_vars.pop("OLDPWD", None)
                        active_vars.pop("PWD", None)
                    if did_func_call and func_has_in_shell:
                        active_states = active_states | func_post_states
                        for k_fv in func_written_vars:
                            active_vars[k_fv] = None
                        _invalidate_all_vars(active_vars)
                    _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode=("both" if did_func_call else "pre"))
                    continue

                if first_base == "pushd":
                    p_args_rts = cmd_rts[1:]
                    pos_rts = []
                    after_ddash = False
                    for a_rt in p_args_rts:
                        a_txt = _rich_text(a_rt)
                        if not after_ddash:
                            if a_txt == "--":
                                after_ddash = True
                                continue
                            if a_txt.startswith("-") or a_txt.startswith("+"):
                                return _ret((
                                    "deny",
                                    f"Cannot determine target directory for `pushd {a_txt}`; unsupported option or stack index. Use an explicit `pushd <path>` so repository guardrails can be verified.",
                                ))
                        pos_rts.append(a_rt)
                    if len(pos_rts) > 1:
                        return _ret((
                            "deny",
                            "Cannot determine target directory for multi-argument `pushd`; use an explicit `pushd <path>` so repository guardrails can be verified.",
                        ))
                    next_states = set()
                    if len(pos_rts) == 0:
                        # Bare `pushd`: requires >=2 known stack entries (cwd + >=1 saved).
                        # Under Zsh PUSHD_TO_HOME it moves to $HOME; under Bash it swaps top 2 entries.
                        for c, oldp, stk in cmd_states:
                            if stk is None or len(stk) < 1:
                                return _ret((
                                    "deny",
                                    "Cannot determine target directory for bare `pushd` without at least 2 known directory stack entries. Use an explicit path so repository guardrails can be verified.",
                                ))
                            home = _lookup_shell_var("HOME", c, oldp, cmd_vars)
                            if not home or not os.path.isabs(home):
                                return _ret((
                                    "deny",
                                    "Cannot determine target directory for bare `pushd` (HOME is unknown). Use an explicit path so repository guardrails can be verified.",
                                ))
                            # Union both Bash (swap to stk[0]) and Zsh PUSHD_TO_HOME ($HOME), poisoning stack
                            # so any subsequent popd/bare pushd fails closed.
                            next_states.add((stk[0], c, None))
                            next_states.add((os.path.abspath(home), c, None))
                    else:
                        target_rt = pos_rts[0]
                        target_txt = _rich_text(target_rt)
                        for c, oldp, stk in cmd_states:
                            expanded = expand_rich_token(target_rt, c, oldpwd=oldp, shell_vars=cmd_vars, for_dir=True)
                            if not expanded or expanded == "-" or (
                                not after_ddash and (expanded.startswith("-") or expanded.startswith("+"))
                            ):
                                return _ret((
                                    "deny",
                                    f"Cannot determine target directory for `pushd {target_txt}`. Use an explicit path so repository guardrails can be verified.",
                                ))
                            if not os.path.isabs(expanded):
                                cdpath = _lookup_shell_var("CDPATH", c, oldp, cmd_vars)
                                if (cdpath is not None and cdpath != "") or (
                                    cmd_vars is not None and "CDPATH" in cmd_vars and cmd_vars["CDPATH"] is None
                                ):
                                    return _ret((
                                        "deny",
                                        f"Cannot determine target directory for `pushd {target_txt}` (CDPATH is set). Use an explicit path so repository guardrails can be verified.",
                                    ))
                            resolved = os.path.abspath(os.path.join(c, expanded))
                            if stk is None or resolved == c or resolved in stk or c in stk:
                                # Duplicate entries diverge between Bash and Zsh PUSHD_IGNORE_DUPS: fail closed on later popd.
                                new_stk = None
                            else:
                                new_stk = (c,) + stk
                            next_states.add((resolved, c, new_stk))
                    if len(next_states) > MAX_DIR_STATES:
                        return _ret((
                            "deny",
                            "Too many ambiguous directory states after `pushd`; use an explicit path so repository guardrails can be verified.",
                        ))
                    if is_last_pipe_stage:
                        active_states = active_states | next_states
                        active_vars["OLDPWD"] = None
                        active_vars["PWD"] = None
                    elif not strictly_child_shell:
                        active_states = next_states
                        active_vars.pop("OLDPWD", None)
                        active_vars.pop("PWD", None)
                    if did_func_call and func_has_in_shell:
                        active_states = active_states | func_post_states
                        for k_fv in func_written_vars:
                            active_vars[k_fv] = None
                        _invalidate_all_vars(active_vars)
                    _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode=("both" if did_func_call else "pre"))
                    continue

                if first_base == "popd":
                    pop_args = [_rich_text(rt) for rt in cmd_rts[1:]]
                    # Allow only bare `popd` or `popd --` with no flags/indices.
                    if pop_args and pop_args != ["--"]:
                        return _ret((
                            "deny",
                            f"Cannot determine target directory for `popd {' '.join(pop_args)}`; unsupported option or stack index. Use plain `popd` after `pushd <path>` or an explicit `cd <path>`.",
                        ))
                    next_states = set()
                    for c, _oldp, stk in cmd_states:
                        if stk is None or len(stk) == 0:
                            return _ret((
                                "deny",
                                "Cannot determine target directory for `popd`; directory stack is empty or ambiguous. Use an explicit `cd <path>` so repository guardrails can be verified.",
                            ))
                        next_states.add((stk[0], c, stk[1:]))
                    if is_last_pipe_stage:
                        active_states = active_states | next_states
                        active_vars["OLDPWD"] = None
                        active_vars["PWD"] = None
                    elif not strictly_child_shell:
                        active_states = next_states
                        active_vars.pop("OLDPWD", None)
                        active_vars.pop("PWD", None)
                    if did_func_call and func_has_in_shell:
                        active_states = active_states | func_post_states
                        for k_fv in func_written_vars:
                            active_vars[k_fv] = None
                        _invalidate_all_vars(active_vars)
                    _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode=("both" if did_func_call else "pre"))
                    continue

                if first_base == "dirs":
                    d_args = [_rich_text(rt) for rt in cmd_rts[1:]]
                    mutates_stack = False
                    clears_stack = False
                    after_ddash_d = False
                    for a in d_args:
                        if not after_ddash_d and a == "--":
                            after_ddash_d = True
                            continue
                        if not after_ddash_d and a.startswith("-") and not a.startswith("--") and len(a) > 1:
                            flag_chars = set(a[1:])
                            if "c" in flag_chars:
                                clears_stack = True
                            if not (flag_chars <= {"p", "v", "l", "c"}):
                                mutates_stack = True
                            continue
                        if not after_ddash_d and re.match(r"^[+-]\d+$", a):
                            continue
                        # Positional directory argument (`dirs /foo /bar`) replaces the stack in zsh/bash.
                        mutates_stack = True
                    if mutates_stack or clears_stack:
                        if not strictly_child_shell:
                            if mutates_stack or is_last_pipe_stage:
                                active_states = _invalidate_oldpwd_and_stack(active_states, clear_stack=True)
                            else:
                                active_states = {(c, oldp, ()) for c, oldp, _stk in active_states}
                    if did_func_call and func_has_in_shell:
                        active_states = active_states | func_post_states
                        for k_fv in func_written_vars:
                            active_vars[k_fv] = None
                        _invalidate_all_vars(active_vars)
                    _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode=("both" if did_func_call else "post"))
                    continue

                if not strictly_child_shell:
                    handled_var_builtin, active_states = _record_builtin_var_mutation(
                        cmd_rts,
                        active_states,
                        active_vars,
                        cur_exported,
                        invalidate_only=is_last_pipe_stage,
                        defined_funcs=cur_funcs,
                    )
                    if handled_var_builtin:
                        if did_func_call and func_has_in_shell:
                            active_states = active_states | func_post_states
                            for k_fv in func_written_vars:
                                active_vars[k_fv] = None
                            _invalidate_all_vars(active_vars)
                        _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, seg_pre_funcs, fail_mode=("both" if did_func_call else "post"))
                        continue

        # Build exported env view for unwrap_tokens / child subpayloads.
        seg_inherited_env = {k: set(v) for k, v in (inherited_env or {}).items()}
        for k_v, v_v in active_vars.items():
            if v_v is None:
                seg_inherited_env.pop(k_v, None)
            elif k_v in cur_exported:
                seg_inherited_env[k_v] = {v_v}

        eval_out_states = set()
        eval_out_vars_list = []
        eval_out_funcs_list = []
        did_eval_in_shell = False
        did_opaque_source = False

        # Sort states deterministically (None sorts before str/tuple via helper key).
        for c, oldp, stk in sorted(active_states, key=lambda s: (s[0], s[1] or "", s[2] or ())):
            unwrapped, wrappers, env_assigns, seg_cwd, unwrap_err, unwrapped_rts = unwrap_tokens(
                tokens, c, inherited_wrappers, seg_inherited_env, oldpwd=oldp, shell_vars=active_vars, rich_tokens=rich_tokens, return_rts=True
            )
            if unwrap_err:
                return _ret(("deny", unwrap_err))
            if not unwrapped:
                continue

            subpayloads = extract_subpayloads(
                unwrapped, seg_cwd, prev_op, wrappers, attached_heredocs, merged_heredocs, stdin_heredocs, rich_tokens=unwrapped_rts
            )
            unwrapped_base = os.path.basename(unwrapped[0])
            if unwrapped_base in ("source", ".") and not subpayloads:
                did_opaque_source = True
            if subpayloads:
                is_eval_or_source = unwrapped_base in ("eval", "source", ".")
                eval_is_dynamic = unwrapped_base == "eval" and any(
                    _rich_has_expandable_dollar_or_bt(rt) for rt in rich_tokens[1:]
                )
                # Child shells (`bash -c`, `sh -c`, `zsh -c`) only see explicitly exported / prefixed vars.
                child_shell_vars = {}
                for k_e, v_set in env_assigns.items():
                    if len(v_set) == 1:
                        v_only = next(iter(v_set))
                        if v_only is not None and "$" not in v_only and "`" not in v_only:
                            child_shell_vars[k_e] = v_only
                        else:
                            child_shell_vars[k_e] = None
                    else:
                        child_shell_vars[k_e] = None
                for entry in subpayloads:
                    if len(entry) == 6:
                        p_cmd, p_cwd, p_wrappers, p_err, p_stdin, p_fg = entry
                        p_fg = seg_foreground and p_fg
                    elif len(entry) == 5:
                        p_cmd, p_cwd, p_wrappers, p_err, p_stdin = entry
                        p_fg = seg_foreground
                    else:
                        p_cmd, p_cwd, p_wrappers, p_err = entry
                        p_stdin = None
                        p_fg = seg_foreground
                    if p_err:
                        return _ret(("deny", p_err))
                    if p_cmd:
                        if is_eval_or_source:
                            pass_loops_eval = _all_enclosing_loops() if (not strictly_child_shell and not is_last_pipe_stage) else None
                            is_source_cmd = unwrapped_base in ("source", ".")
                            src_returns = [] if is_source_cmd else None
                            pass_returns_eval = src_returns if is_source_cmd else (func_return_collector if not strictly_child_shell else None)
                            res, p_states, p_vars, p_funcs = _eval_command(
                                p_cmd, p_cwd, policy_cache, depth + 1, p_wrappers, merged_heredocs, p_stdin, env_assigns, p_fg, harness,
                                start_states={(p_cwd, oldp, stk)}, shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=_clone_funcs(cur_funcs),
                                outer_loops=pass_loops_eval,
                                func_return_collector=pass_returns_eval,
                            )
                            if is_source_cmd and src_returns:
                                p_states, p_vars, p_funcs = _merge_branches(
                                    [(p_states, p_vars, p_funcs)] + [(rst, rvr, rfn) for _rtag, rst, rvr, rfn in src_returns]
                                )
                            if eval_is_dynamic:
                                _invalidate_all_vars(p_vars)
                                p_states = _invalidate_oldpwd_and_stack(p_states, clear_oldpwd=True, clear_stack=True)
                            eval_out_states |= p_states
                            eval_out_vars_list.append(p_vars)
                            eval_out_funcs_list.append(p_funcs)
                            did_eval_in_shell = True
                        else:
                            res, _p_states, _p_vars, _p_funcs = _eval_command(
                                p_cmd, p_cwd, policy_cache, depth + 1, p_wrappers, merged_heredocs, p_stdin, env_assigns, p_fg, harness,
                                start_states={(p_cwd, None, ())}, shell_vars=child_shell_vars, exported_vars=set(child_shell_vars.keys()),
                            )
                        worst = merge_decisions(worst, res)
                        if worst and worst[0] == "deny":
                            return _ret(worst)
                continue

            if seg_foreground:
                hang_res = evaluate_hang_guardrails(unwrapped, wrappers, content, prev_op, next_op, harness, env_assigns)
                worst = merge_decisions(worst, hang_res)
                if worst and worst[0] == "deny":
                    return _ret(worst)

            repo_root = find_git_root(seg_cwd)
            policy = load_policy(repo_root, policy_cache)
            extra_strs = _build_tracked_extra_strs(unwrapped, seg_cwd, oldp) if policy else None
            worst = merge_decisions(
                worst, evaluate_policy(unwrapped, wrappers, content, policy, env_assigns, extra_cmd_strs=extra_strs, rich_tokens=unwrapped_rts)
            )
            if worst and worst[0] == "deny":
                return _ret(worst)

        func_explicit_true = None
        func_explicit_false = None
        if did_func_call and func_has_in_shell:
            if is_last_pipe_stage or func_maybe or func_has_failable_redir:
                func_true_states = active_states | func_true_states
                func_false_states = active_states | func_false_states
                active_states = active_states | func_post_states
            else:
                active_states = func_post_states
            for k_fv in func_written_vars:
                active_vars[k_fv] = None
            _invalidate_all_vars(active_vars)
            active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True, clear_stack=True)
            norm_true_st = _invalidate_oldpwd_and_stack(func_true_states, clear_oldpwd=True, clear_stack=True)
            norm_false_st = _invalidate_oldpwd_and_stack(func_false_states, clear_oldpwd=True, clear_stack=True)
            if func_post_funcs_list:
                cur_funcs = _merge_funcs_list(func_post_funcs_list)
            true_fn = _merge_funcs_list(func_true_funcs_list) if func_true_funcs_list else _clone_funcs(cur_funcs)
            false_fn = _merge_funcs_list(func_false_funcs_list) if func_false_funcs_list else _clone_funcs(cur_funcs)
            func_explicit_true = (norm_true_st, dict(active_vars), true_fn)
            func_explicit_false = (norm_false_st, dict(active_vars), false_fn)

        if did_eval_in_shell and not strictly_child_shell and eval_out_states:
            merged_eval_vars = _merge_vars_list(eval_out_vars_list)
            merged_eval_funcs = _merge_funcs_list(eval_out_funcs_list)
            if is_last_pipe_stage or did_func_call:
                active_states = active_states | eval_out_states
                active_vars = _merge_vars(active_vars, merged_eval_vars)
                cur_funcs = _merge_funcs(cur_funcs, merged_eval_funcs)
            else:
                active_states = eval_out_states
                active_vars = merged_eval_vars
                cur_funcs = merged_eval_funcs
            func_explicit_true = None
            func_explicit_false = None
        elif did_opaque_source and not strictly_child_shell:
            _invalidate_all_vars(active_vars)
            active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True, clear_stack=True)
            func_explicit_true = None
            func_explicit_false = None

        if exec_replaces_shell:
            active_states = set()
            seg_fail_mode = "post"
            func_explicit_true = None
            func_explicit_false = None
        elif did_func_call and func_has_in_shell and not func_maybe and not is_last_pipe_stage and not func_has_failable_redir and not active_states:
            seg_fail_mode = "post"
        elif did_eval_in_shell or did_opaque_source or did_func_call:
            seg_fail_mode = "both"
        else:
            seg_fail_mode = "post"

        _finish_segment(
            prev_op,
            next_op,
            seg_pre_states,
            seg_pre_vars,
            seg_pre_funcs,
            fail_mode=seg_fail_mode,
            explicit_true=func_explicit_true,
            explicit_false=func_explicit_false,
        )

    _flush_conditional()
    return _ret(worst)


def eval_command(
    cmd,
    start_cwds,
    policy_cache,
    depth=0,
    inherited_wrappers=None,
    heredoc_map=None,
    stdin_heredocs=None,
    inherited_env=None,
    is_foreground=True,
    harness="claude",
):
    """Evaluate `cmd` and return `(worst_decision_or_None, final_active_cwds)`."""
    worst, final_states, _final_vars, _final_funcs = _eval_command(
        cmd,
        start_cwds,
        policy_cache,
        depth=depth,
        inherited_wrappers=inherited_wrappers,
        heredoc_map=heredoc_map,
        stdin_heredocs=stdin_heredocs,
        inherited_env=inherited_env,
        is_foreground=is_foreground,
        harness=harness,
    )
    return worst, {s[0] for s in final_states}


def check_command(cmd, start_cwds, policy_cache, depth=0, inherited_wrappers=None, is_foreground=True, harness="claude"):
    res, _cwds = eval_command(
        cmd, start_cwds, policy_cache, depth, inherited_wrappers, is_foreground=is_foreground, harness=harness
    )
    return res


def can_prompt_interactively(payload, harness="claude"):
    if harness != "claude":
        return False
    mode = payload.get("permission_mode")
    if mode not in INTERACTIVE_MODES:
        return False
    if payload.get("agent_id") or payload.get("agent_type"):
        return False
    if payload.get("non_interactive") is True:
        return False
    if os.environ.get("CLAUDE_NONINTERACTIVE") in ("1", "true", "TRUE", "yes"):
        return False
    if os.environ.get("CLAUDE_CODE_CHILD_SESSION") == "1":
        return False
    if os.environ.get("CLAUDE_CODE_SESSION_ATTENDED") == "0":
        return False
    # Paseo sets PASEO_AGENT_ID identically on attended, child, and scheduled runs without a
    # distinguishing attended-session marker; fail closed before checking CLAUDE_CODE_ENTRYPOINT.
    if os.environ.get("PASEO_AGENT_ID"):
        return False
    # Orca injects structured-session and agent-launch markers identically on attended agent runs,
    # orchestrated workers, and scheduled automations without an attended-session marker (and
    # terminal-mode agent launches retain CLAUDE_CODE_ENTRYPOINT=cli); fail closed before checking
    # CLAUDE_CODE_ENTRYPOINT. Plain user shell tabs in Orca set ORCA_TERMINAL_HANDLE / ORCA_PANE_KEY
    # without agent-launch or structured-session markers.
    if any(
        os.environ.get(var)
        for var in (
            "ORCA_STRUCTURED_SESSION",
            "ORCA_AGENT_SESSION_ID",
            "ORCA_AGENT_LAUNCH",
            "ORCA_AGENT_LAUNCH_TOKEN",
        )
    ):
        return False

    # Require positive evidence that an interactive human session can receive the prompt.
    entrypoint = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "")
    if entrypoint == "cli":
        return True
    if entrypoint == "t3-code" and os.environ.get("CLAUDE_CODE_SESSION_ATTENDED") == "1":
        return True
    return False


def _argv_wants_antigravity(argv):
    prev = ""
    for arg in argv:
        low = arg.strip().lower()
        if low == "--harness=antigravity":
            return True
        if prev == "--harness" and low == "antigravity":
            return True
        prev = arg
    return False


def parse_cli_harness(argv):
    wants_agy = _argv_wants_antigravity(argv)
    harness = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--harness" and i + 1 < len(argv):
            harness = argv[i + 1].strip().lower()
            i += 2
            continue
        if arg.startswith("--harness="):
            harness = arg.split("=", 1)[1].strip().lower()
            i += 1
            continue
        msg = f"pre-tool-guard: unrecognized CLI argument `{arg}`; refusing fail-closed."
        if wants_agy:
            emit("deny", msg, harness="antigravity")
        sys.stderr.write(msg + "\n")
        sys.exit(2)
    if harness is not None and harness not in VALID_HARNESSES:
        msg = f"pre-tool-guard: unsupported harness `{harness}`; refusing fail-closed."
        if wants_agy:
            emit("deny", msg, harness="antigravity")
        sys.stderr.write(msg + "\n")
        sys.exit(2)
    return harness


def _on_guard_alarm(_signum, _frame):
    raise TimeoutError(f"pre-tool-guard inspection exceeded {GUARD_ALARM_SECONDS}s deadline")


def _arm_antigravity_alarm():
    import signal
    if hasattr(signal, "SIGALRM"):
        alarm_sec = GUARD_ALARM_SECONDS
        env_dl = os.environ.get("PRE_TOOL_GUARD_DEADLINE_SEC", "")
        if env_dl in ("1", "2", "3", "4", "5", "6", "7"):
            dl_i = int(env_dl)
            alarm_sec = min(alarm_sec, max(1, dl_i - 1)) if dl_i > 1 else 1
        signal.signal(signal.SIGALRM, _on_guard_alarm)
        signal.alarm(alarm_sec)


def main():
    global ACTIVE_HARNESS
    cli_harness = parse_cli_harness(sys.argv[1:])
    if cli_harness:
        ACTIVE_HARNESS = cli_harness

    if ACTIVE_HARNESS == "antigravity":
        _arm_antigravity_alarm()

    raw = sys.stdin.read()
    if not raw.strip():
        if cli_harness:
            emit("deny", "pre-tool-guard received empty hook input payload; refusing fail-closed.")
        emit_allow()
    try:
        payload = json.loads(raw)
    except Exception as exc:
        emit("deny", f"pre-tool-guard received malformed hook input JSON: {exc}")

    if not isinstance(payload, dict):
        emit("deny", "pre-tool-guard expected a JSON object hook payload.")

    if ACTIVE_HARNESS is None:
        if "toolCall" in payload or "hookEventName" in payload:
            ACTIVE_HARNESS = "antigravity"
            _arm_antigravity_alarm()
        elif payload.get("hook_event_name") == "BeforeTool" or payload.get("tool_name") == "run_shell_command":
            ACTIVE_HARNESS = "gemini"
        else:
            ACTIVE_HARNESS = "claude"

    if ACTIVE_HARNESS == "antigravity":
        event_name = payload.get("hookEventName")
        if event_name is not None and not isinstance(event_name, str):
            emit("deny", "pre-tool-guard expected string 'hookEventName' in Antigravity hook payload.")

        tool_call = payload.get("toolCall")
        if tool_call is None:
            if cli_harness or not event_name or event_name == "PreToolUse":
                emit("deny", "pre-tool-guard expected 'toolCall' in Antigravity PreToolUse payload; refusing fail-closed.")
            emit_allow()
        if not isinstance(tool_call, dict):
            emit("deny", "pre-tool-guard expected 'toolCall' to be a JSON object.")

        tool_name = tool_call.get("name")
        if tool_name is not None and not isinstance(tool_name, str):
            emit("deny", "pre-tool-guard expected string 'toolCall.name'; refusing fail-closed.")

        tool_args = tool_call.get("args")
        has_cmdline = isinstance(tool_args, dict) and "CommandLine" in tool_args
        if isinstance(tool_name, str) and tool_name and tool_name != "run_command" and not has_cmdline:
            emit_allow()

        if tool_args is None:
            emit("deny", "pre-tool-guard expected 'toolCall.args' in Antigravity run_command payload; refusing fail-closed.")
        if not isinstance(tool_args, dict):
            emit("deny", "pre-tool-guard expected 'toolCall.args' to be a JSON object.")

        cmd = tool_args.get("CommandLine")
        if not isinstance(cmd, str):
            emit("deny", "pre-tool-guard expected string 'toolCall.args.CommandLine'; refusing fail-closed.")
        if not cmd.strip():
            emit("deny", "pre-tool-guard received blank 'toolCall.args.CommandLine'; refusing fail-closed.")

        # Antigravity runs hooks with process cwd set to the directory containing hooks.json
        # (~/.gemini/config), so require a literal absolute payload directory (no `~`, `$`, or URIs)
        # and never fall back to os.getcwd().
        def _valid_abs_dir(val):
            if not isinstance(val, str) or not val.strip():
                return None
            if "$" in val or "`" in val or "://" in val or not os.path.isabs(val):
                return None
            return os.path.abspath(val)

        base_cwd = None
        if "cwd" in payload and payload["cwd"] is not None:
            base_cwd = _valid_abs_dir(payload["cwd"])
            if base_cwd is None:
                emit("deny", "pre-tool-guard requires a literal absolute 'cwd' in Antigravity hook payload; refusing fail-closed.")
        else:
            ws = payload.get("workspacePaths")
            if isinstance(ws, list) and ws:
                base_cwd = _valid_abs_dir(ws[0])

        dir_override = tool_args.get("Cwd") if "Cwd" in tool_args else tool_args.get("cwd")
        if dir_override is not None:
            if not isinstance(dir_override, str) or not dir_override.strip():
                emit("deny", "pre-tool-guard received invalid execution directory override in Antigravity hook payload.")
            if "$" in dir_override or "`" in dir_override or "://" in dir_override or dir_override.startswith("~"):
                emit("deny", f"Cannot resolve execution directory `{dir_override}`; refusing fail-closed.")
            abs_override = _valid_abs_dir(dir_override)
            if abs_override is not None:
                cwd = abs_override
            elif base_cwd is not None:
                resolved_dir = resolve_dir_arg(base_cwd, dir_override)
                if not resolved_dir:
                    emit("deny", f"Cannot resolve execution directory `{dir_override}`; refusing fail-closed.")
                cwd = resolved_dir
            else:
                emit("deny", "pre-tool-guard received relative execution directory without an absolute payload 'cwd' or 'workspacePaths'; refusing fail-closed.")
        elif base_cwd is not None:
            cwd = base_cwd
        else:
            emit("deny", "pre-tool-guard received no usable absolute execution directory ('cwd' or 'workspacePaths') in Antigravity payload; refusing fail-closed.")

        is_foreground = tool_args.get("IsDaemon") is not True
    else:
        tool_input = payload.get("tool_input")
        if tool_input is None:
            if cli_harness:
                emit("deny", "pre-tool-guard expected 'tool_input' in shell hook payload; refusing fail-closed.")
            emit_allow()
        if not isinstance(tool_input, dict):
            emit("deny", "pre-tool-guard expected 'tool_input' to be a JSON object.")

        cmd = tool_input.get("command")
        if not isinstance(cmd, str):
            if cli_harness or cmd is not None:
                emit("deny", "pre-tool-guard expected string 'tool_input.command'; refusing fail-closed.")
            emit_allow()
        if not cmd.strip():
            if cli_harness:
                emit("deny", "pre-tool-guard received blank 'tool_input.command'; refusing fail-closed.")
            emit_allow()

        cwd = payload.get("cwd") or os.getcwd()
        if not isinstance(cwd, str) or not cwd.strip():
            emit("deny", "pre-tool-guard received invalid 'cwd' in hook payload.")

        if ACTIVE_HARNESS == "gemini" or payload.get("hook_event_name") == "BeforeTool":
            dir_override = tool_input.get("dir_path") if "dir_path" in tool_input else tool_input.get("directory")
            if dir_override is not None:
                if not isinstance(dir_override, str) or not dir_override.strip():
                    emit("deny", "pre-tool-guard received invalid execution directory override in hook payload.")
                resolved_dir = resolve_dir_arg(cwd, dir_override)
                if not resolved_dir:
                    emit("deny", f"Cannot resolve execution directory `{dir_override}`; refusing fail-closed.")
                cwd = resolved_dir

        is_foreground = not (tool_input.get("run_in_background") is True or tool_input.get("is_background") is True)

    # Antigravity user hooks fail open on timeout (10s), so bound CommandLine size on Antigravity.
    if ACTIVE_HARNESS == "antigravity" and len(cmd) > MAX_COMMAND_CHARS:
        emit("deny", f"Command exceeds pre-tool-guard inspection size limit ({MAX_COMMAND_CHARS} chars); refusing fail-closed.")

    policy_cache = {}
    res = check_command(cmd, cwd, policy_cache, is_foreground=is_foreground, harness=ACTIVE_HARNESS)
    if not res:
        emit_allow()

    decision, reason = res
    if decision == "ask" and not can_prompt_interactively(payload, ACTIVE_HARNESS):
        emit(
            "deny",
            f"{reason} (Cannot prompt interactively in current mode/session; ask the user to run this command directly.)",
        )
    emit(decision, reason)



def run_main():
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        if ACTIVE_HARNESS in VALID_HARNESSES:
            emit("deny", f"pre-tool-guard internal error (fail closed): {exc}")
        sys.stderr.write(f"pre-tool-guard internal error (fail closed): {exc}\n")
        sys.exit(2)


if __name__ == "__main__":
    run_main()
