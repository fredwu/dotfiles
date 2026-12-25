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
            if ch == "#" and arith_depth == 0 and (i == 0 or line[i - 1] in (" ", "\t", ";", "(", "{")):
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
                    if c2 == "#" and (j == i + 2 or body[j - 1] in (" ", "\t", "\n", ";", "(", "{", "|", "&")):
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
            if i == 0 or segment[i - 1] in (" ", "\t", ";", "(", "{"):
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
                    if c2 == "#" and (j == i + 2 or cmd[j - 1] in (" ", "\t", "\n", ";", "(", "{", "|", "&")):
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
                        if c2 == "#" and (j == i + 1 or cmd[j - 1] in (" ", "\t", "\n", ";", "(", "{", "|", "&")):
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
                        if lead_kw in ("if", "then", "elif", "else", "do", "while", "until"):
                            items.append(["cmd", lead_kw, prev_op, None])
                            prev_op = None
                        names_raw = m_func_prefix.group(2) or m_func_prefix.group(3) or ""
                        func_names = tuple(names_raw.split())
                        items.append(["funcdef", (func_names, inner, True), prev_op, None])
                    else:
                        if prefix_str in ("if", "then", "elif", "else", "do", "while", "until"):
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
                        if c2 == "#" and (j == i + 1 or cmd[j - 1] in (" ", "\t", "\n", ";", "(", "{", "|", "&")):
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
                        if lead_kw in ("if", "then", "elif", "else", "do", "while", "until"):
                            items.append(["cmd", lead_kw, prev_op, None])
                            prev_op = None
                        names_raw = m_func_prefix.group(2) or m_func_prefix.group(3) or ""
                        func_names = tuple(names_raw.split())
                        items.append(["funcdef", (func_names, inner, False), prev_op, None])
                    else:
                        if prefix_str in ("if", "then", "elif", "else", "do", "while", "until"):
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


def _rich_redirection_step(rich_tokens, idx):
    """If `rich_tokens[idx]` starts with an unquoted shell redirection operator, return how many tokens it consumes (1 or 2), else 0."""
    rt = rich_tokens[idx]
    if not rt or rt[0][1] != "u":
        return 0
    first_u = rt[0][0]
    if len(rt) == 1 and REDIR_OP_ONLY_RE.match(first_u):
        return 2 if idx + 1 < len(rich_tokens) else 1
    if REDIR_OP_PREFIX_RE.match(first_u):
        return 1
    return 0


def _token_redirection_step(tokens, idx):
    """Plain-token fallback when rich_tokens is unavailable (e.g. after `env -S`)."""
    t = tokens[idx]
    if REDIR_OP_ONLY_RE.match(t):
        return 2 if idx + 1 < len(tokens) else 1
    if REDIR_OP_PREFIX_RE.match(t):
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


def _unwrap_shell_script_tokens(tokens):
    """If `tokens` invokes a shell binary on a script file (not `-c` / stdin), return the script tokens, else None."""
    if not tokens or os.path.basename(tokens[0]) not in SHELL_BINARIES:
        return None
    i = 1
    n = len(tokens)
    reads_stdin = False
    shell_arg_opts = ("-o", "+o", "-O", "+O", "--rcfile", "--init-file")
    while i < n:
        t = tokens[i]
        if t == "--":
            i += 1
            break
        if t in shell_arg_opts:
            i += 2
            continue
        if t == "-c" or (t.startswith("-") and not t.startswith("--") and "c" in t[1:]):
            return None
        if t == "-s" or (t.startswith("-") and not t.startswith("--") and "s" in t[1:]):
            reads_stdin = True
            i += 1
            continue
        if t.startswith("-") or t.startswith("+"):
            i += 1
            continue
        break
    if reads_stdin or i >= n:
        return None
    return tokens[i:]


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
            home = _lookup_shell_var("HOME", cwd, oldpwd, shell_vars)
            if not home or not os.path.isabs(home):
                env_map[key] = set(env_map.get(key, ())) | {None}
                return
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


def unwrap_tokens(tokens, cwd, inherited_wrappers=None, inherited_env=None, oldpwd=None, shell_vars=None, rich_tokens=None):
    """Unwrap env assignments, leading redirections, tracked command-head vars, and exec wrappers.
    Returns (tokens, wrappers_seen, env_map, effective_cwd, err).
    """
    wrappers = set(inherited_wrappers or ())
    expansion_env = {k: set(v) for k, v in (inherited_env or {}).items()}
    env_map = {k: set(v) for k, v in expansion_env.items()}
    eff_cwd = cwd
    tokens = list(tokens)
    idx = 0
    n = len(tokens)
    rts = list(rich_tokens) if (rich_tokens is not None and len(rich_tokens) == n) else None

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
                        return [], wrappers, env_map, eff_cwd, "Cannot determine execution directory for `env -C`."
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
                return ["sh"], wrappers, env_map, eff_cwd, None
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
                        return [], wrappers, env_map, eff_cwd, "Cannot determine execution directory for `mise -C`."
                    mise_cwd = resolved
                    j += 2
                    continue
                if t.startswith("-C="):
                    resolved = _resolve_wrapper_dir(mise_cwd, j, attached_val=t[3:])
                    if not resolved:
                        return [], wrappers, env_map, eff_cwd, "Cannot determine execution directory for `mise -C`."
                    mise_cwd = resolved
                    j += 1
                    continue
                if t.startswith("--cd="):
                    resolved = _resolve_wrapper_dir(mise_cwd, j, attached_val=t[5:])
                    if not resolved:
                        return [], wrappers, env_map, eff_cwd, "Cannot determine execution directory for `mise --cd`."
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
                            return [], wrappers, env_map, eff_cwd, "Cannot determine execution directory for `mise exec -C`."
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

    return tokens[idx:], wrappers, env_map, eff_cwd, None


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


def extract_subpayloads(tokens, cwd, prev_op, wrappers, attached_heredocs=None, heredoc_map=None, stdin_heredocs=None):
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
        i = 1
        found_c = False
        has_script_file = False
        reads_stdin_flag = False
        shell_arg_opts = ("-o", "+o", "-O", "+O", "--rcfile", "--init-file")
        while i < len(tokens):
            t = tokens[i]
            if t == "--":
                if not reads_stdin_flag and i + 1 < len(tokens):
                    has_script_file = True
                break
            if t in shell_arg_opts:
                i += 2
                continue
            if t == "-c" or (t.startswith("-") and not t.startswith("--") and "c" in t[1:]):
                found_c = True
                if i + 1 < len(tokens):
                    results.append((tokens[i + 1], cwd, shell_wrappers, None, effective_stdin))
                break
            if t == "-s" or (t.startswith("-") and not t.startswith("--") and "s" in t[1:]):
                reads_stdin_flag = True
                i += 1
                continue
            if t.startswith("-") or t.startswith("+"):
                i += 1
                continue
            if not reads_stdin_flag:
                has_script_file = True
            break
        if not found_c and not has_script_file and effective_stdin and heredoc_map:
            for tok in effective_stdin:
                entry = heredoc_map.get(tok)
                body = entry["body"] if isinstance(entry, dict) else (entry or "")
                if body.strip():
                    results.append((body, cwd, shell_wrappers, None, None))
        if not found_c and not has_script_file and not effective_stdin and prev_op in ("|", "|&"):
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


def evaluate_policy(tokens, wrappers, raw_segment, policy, env_map=None, extra_cmd_strs=None):
    """Returns (decision, reason) or None."""
    if not policy or not tokens:
        return None

    unwrapped_str = " ".join(tokens)
    candidate_strs = [unwrapped_str]
    script_toks = _unwrap_shell_script_tokens(tokens)
    if script_toks:
        script_str = " ".join(script_toks)
        if script_str not in candidate_strs:
            candidate_strs.append(script_str)
        base_script_str = f"{os.path.basename(tokens[0])} {script_str}"
        if base_script_str not in candidate_strs:
            candidate_strs.append(base_script_str)
    if extra_cmd_strs:
        for s in extra_cmd_strs:
            if s and s not in candidate_strs:
                candidate_strs.append(s)

    db_env_tokens = []
    for k, vals in (env_map or {}).items():
        if k in DB_SELECTOR_ENV_VARS:
            for v in vals:
                if v:
                    db_env_tokens.extend(v.split())
    clean_raw = strip_unquoted_comment(raw_segment)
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
        if any(rx.search(unwrapped_str) or rx.search(clean_raw) for rx in allow_res):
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


def _record_builtin_var_mutation(cmd_rts, states, var_map, exported_vars, invalidate_only=False):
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
        while idx < len(args):
            a = args[idx]
            if a == "--":
                idx += 1
                break
            if a.startswith("-") and len(a) > 1:
                if "f" in a[1:] and "v" not in a[1:]:
                    unset_func = True
                idx += 1
                continue
            break
        if not unset_func:
            for rt, a in zip(args_rts[idx:], args[idx:]):
                if _rich_has_expandable_dollar_or_bt(rt) or not IDENT_RE.match(a):
                    _invalidate_all_vars(var_map)
                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                else:
                    var_map[a] = None
                    if a == "OLDPWD":
                        states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
        return True, states

    if head in ("read", "vared", "mapfile", "readarray", "getopts"):
        idx = 0
        mutated_any = False

        def _invalidate_cand(cand_rt, cand_txt):
            nonlocal states, mutated_any
            cand = cand_txt.split("?", 1)[0]
            if _rich_has_expandable_dollar_or_bt(cand_rt):
                _invalidate_all_vars(var_map)
                states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                mutated_any = True
            elif IDENT_RE.match(cand):
                var_map[cand] = None
                if cand == "OLDPWD":
                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                mutated_any = True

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
            # conservatively invalidate any following identifier token too.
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
                                else:
                                    _invalidate_all_vars(var_map)
                                    states = _invalidate_oldpwd_and_stack(states, clear_oldpwd=True)
                                mutated_any = True
                            elif idx + 1 < len(args):
                                _invalidate_cand(args_rts[idx + 1], args[idx + 1])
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
                        _invalidate_cand(args_rts[idx + 1], args[idx + 1])
                        idx += 2
                    else:
                        idx += 2 if consumed_next else 1
                    continue
                if a.startswith("--"):
                    if idx + 1 < len(args) and not args[idx + 1].startswith("-"):
                        _invalidate_cand(args_rts[idx + 1], args[idx + 1])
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
            _invalidate_cand(rt, a)
        if not mutated_any:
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
            if raw_head == "case":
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
):
    """Evaluate `cmd` and return `(worst_decision_or_None, final_active_states, final_shell_vars)`."""
    if start_states is not None:
        active_states = set(start_states)
    elif isinstance(start_cwds, str):
        active_states = {(start_cwds, None, ())}
    else:
        active_states = {(c, None, ()) for c in start_cwds}

    active_vars = dict(shell_vars) if shell_vars is not None else {}
    cur_exported = set(exported_vars) if exported_vars is not None else set()
    cur_funcs = dict(defined_funcs) if defined_funcs is not None else {}

    if depth > 6:
        return ("deny", "Command nesting depth exceeded guardrail inspection limit."), active_states, active_vars

    cond_true_states = None
    cond_true_vars = None
    cond_false_states = None
    cond_false_vars = None
    in_conditional = False
    list_start_states = set(active_states)
    list_start_vars = dict(active_vars)
    list_start_exported = set(cur_exported)
    cf_stack = []
    worst = None
    total_loop_reentries = 0

    norm = normalize_continuations(cmd)
    existing_heredocs = dict(heredoc_map or {})
    cleaned, local_heredocs, hd_err = strip_heredocs(norm, token_offset=len(existing_heredocs))
    if hd_err:
        return ("deny", hd_err), active_states, active_vars

    merged_heredocs = existing_heredocs
    merged_heredocs.update(local_heredocs)

    items = split_top_level(cleaned)

    def _active_cwds_set():
        return {s[0] for s in active_states}

    def _flush_conditional():
        nonlocal active_states, active_vars, cond_true_states, cond_true_vars, cond_false_states, cond_false_vars, in_conditional
        if in_conditional:
            active_states = cond_true_states | cond_false_states
            active_vars = _merge_vars(cond_true_vars, cond_false_vars)
            cond_true_states = None
            cond_true_vars = None
            cond_false_states = None
            cond_false_vars = None
            in_conditional = False

    def _reset_after_bg():
        nonlocal active_states, active_vars, cur_exported, cond_true_states, cond_true_vars, cond_false_states, cond_false_vars, in_conditional
        active_states = set(list_start_states)
        active_vars = dict(list_start_vars)
        cur_exported = set(list_start_exported)
        cond_true_states = None
        cond_true_vars = None
        cond_false_states = None
        cond_false_vars = None
        in_conditional = False

    def _finish_segment(seg_prev_op, seg_next_op, pre_st, pre_vr, fail_mode="post"):
        nonlocal cond_true_states, cond_true_vars, cond_false_states, cond_false_vars, in_conditional
        if seg_next_op == "&":
            _reset_after_bg()
            return
        if seg_next_op in ("&&", "||") or in_conditional:
            post_st = set(active_states)
            post_vr = dict(active_vars)
            if fail_mode == "pre":
                fail_st = set(pre_st)
                fail_vr = dict(pre_vr)
            elif fail_mode == "both":
                fail_st = set(pre_st) | post_st
                fail_vr = _merge_vars(pre_vr, post_vr)
            else:
                fail_st = post_st
                fail_vr = post_vr
            if not in_conditional:
                cond_true_states = post_st
                cond_true_vars = post_vr
                cond_false_states = fail_st
                cond_false_vars = fail_vr
                in_conditional = True
            elif seg_prev_op == "&&":
                cond_true_states = post_st
                cond_true_vars = post_vr
                cond_false_states = cond_false_states | fail_st
                cond_false_vars = _merge_vars(cond_false_vars, fail_vr)
            elif seg_prev_op == "||":
                cond_true_states = cond_true_states | post_st
                cond_true_vars = _merge_vars(cond_true_vars, post_vr)
                cond_false_states = fail_st
                cond_false_vars = fail_vr
            else:
                # Defensive fallback if prev_op was not &&/||
                cond_true_states = post_st
                cond_true_vars = post_vr
                cond_false_states = fail_st
                cond_false_vars = fail_vr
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
            "has_dir": loop_has_dir,
            "iters": 0,
        })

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

    item_idx = 0
    reentering_loop_idx = None
    while item_idx < len(items):
        cur_idx = item_idx
        item_idx += 1
        kind, content, prev_op, next_op = items[cur_idx]
        is_reentering = (reentering_loop_idx == cur_idx)
        reentering_loop_idx = None

        if not is_reentering:
            if prev_op == "&&":
                if in_conditional:
                    active_states = set(cond_true_states)
                    active_vars = dict(cond_true_vars)
            elif prev_op == "||":
                if in_conditional:
                    active_states = set(cond_false_states)
                    active_vars = dict(cond_false_vars)
            elif prev_op in (";", "\n", "&"):
                _flush_conditional()
                list_start_states = set(active_states)
                list_start_vars = dict(active_vars)
                list_start_exported = set(cur_exported)

        seg_pre_states = set(active_states)
        seg_pre_vars = dict(active_vars)

        if len(active_states) > MAX_DIR_STATES:
            return (
                "deny",
                "Too many ambiguous directory states to verify repository guardrails; simplify directory switching.",
            ), active_states, active_vars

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
                return (
                    "deny",
                    "[hang-unredirected-bg] Backgrounding a compound `&&`/`||` list with `&` leaves the background subshell holding tool stdout/stderr open. "
                    "Use instead: wrap and redirect the whole list, e.g. `( cmd1 && cmd2 ) </dev/null >/tmp/cmd.log 2>&1 &`, or join unconditionally with `wait`.",
                ), active_states, active_vars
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
                    return (
                        "deny",
                        "[hang-unredirected-bg] Backgrounding a command with `&` without redirecting all tool output descriptors away from the tool pipe can hang waiting for EOF. "
                        "Use instead: redirect stdin/stdout/stderr (e.g. </dev/null >/tmp/cmd.log 2>&1 &) or join unconditionally with `wait`.",
                    ), active_states, active_vars

        if kind == "funcdef":
            fnames, fbody, fsub = content
            if not strictly_child_shell:
                for fn in fnames:
                    cur_funcs[fn] = {"body": fbody, "subshell": fsub}
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
            continue

        if kind in ("subshell", "subst"):
            sub_wrappers = {w for w in (inherited_wrappers or set()) if w != "timeout_kill"}
            if "timeout_kill_group" in sub_wrappers:
                sub_wrappers.add("timeout_kill")
            # Subshell / command substitution inherits a copy of dir states and vars, never leaking changes out.
            if kind == "subst" and stdin_heredocs and re.search(r"\bcat\b", content):
                for tok in stdin_heredocs:
                    entry = merged_heredocs.get(tok)
                    body = entry["body"] if isinstance(entry, dict) else (entry or "")
                    if body.strip():
                        res, _ss, _sv = _eval_command(
                            body, _active_cwds_set(), policy_cache, depth + 1, sub_wrappers, merged_heredocs, None, inherited_env, seg_foreground, harness,
                            start_states=set(active_states), shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=dict(cur_funcs),
                        )
                        worst = merge_decisions(worst, res)
                        if worst and worst[0] == "deny":
                            return worst, active_states, active_vars
            res, _sub_states, _sub_vars = _eval_command(
                content, _active_cwds_set(), policy_cache, depth + 1, sub_wrappers, merged_heredocs, stdin_heredocs, inherited_env, seg_foreground, harness,
                start_states=set(active_states), shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=dict(cur_funcs),
            )
            worst = merge_decisions(worst, res)
            if worst and worst[0] == "deny":
                return worst, active_states, active_vars
            if kind == "subshell":
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
            continue

        if kind == "group":
            # Brace group runs in parent shell unless piped/backgrounded (and in Zsh also when last pipe stage).
            res, group_states, group_vars = _eval_command(
                content, _active_cwds_set(), policy_cache, depth + 1, inherited_wrappers, merged_heredocs, stdin_heredocs, inherited_env, seg_foreground, harness,
                start_states=set(active_states), shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=dict(cur_funcs),
            )
            worst = merge_decisions(worst, res)
            if is_last_pipe_stage:
                active_states = active_states | group_states
                active_vars = _merge_vars(active_vars, group_vars)
            elif not strictly_child_shell:
                active_states = group_states
                active_vars = group_vars
            if worst and worst[0] == "deny":
                return worst, active_states, active_vars
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="both")
            continue

        rich_tokens = tokenize_rich(content)
        tokens = [_rich_text(rt) for rt in rich_tokens]
        if not tokens:
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
            continue

        # Track shell control-flow structures (`if`/`elif`/`else`/`fi`, `case`/`esac`, loops) for sound
        # directory and variable merging across branches and iterations.
        raw_head = tokens[0]
        if raw_head == "if":
            cf_stack.append({
                "kind": "if",
                "pre_states": set(active_states),
                "pre_vars": dict(active_vars),
                "cond_states": None,
                "cond_vars": None,
                "exit_states": [],
                "exit_vars": [],
                "has_else": False,
            })
        elif raw_head == "then" and cf_stack and cf_stack[-1]["kind"] == "if":
            if cf_stack[-1]["cond_states"] is None:
                cf_stack[-1]["cond_states"] = set(active_states)
                cf_stack[-1]["cond_vars"] = dict(active_vars)
            if not is_reentering and len(tokens) >= 2 and tokens[1] in ("for", "select", "while", "until"):
                _enter_loop(cur_idx, tokens[1])
        elif raw_head == "elif" and cf_stack and cf_stack[-1]["kind"] == "if":
            _flush_conditional()
            frame = cf_stack[-1]
            frame["exit_states"].append(set(active_states))
            frame["exit_vars"].append(dict(active_vars))
            active_states = set(frame["cond_states"] if frame["cond_states"] is not None else frame["pre_states"])
            active_vars = dict(frame["cond_vars"] if frame["cond_vars"] is not None else frame["pre_vars"])
        elif raw_head == "else" and cf_stack and cf_stack[-1]["kind"] == "if":
            _flush_conditional()
            frame = cf_stack[-1]
            frame["exit_states"].append(set(active_states))
            frame["exit_vars"].append(dict(active_vars))
            frame["has_else"] = True
            active_states = set(frame["cond_states"] if frame["cond_states"] is not None else frame["pre_states"])
            active_vars = dict(frame["cond_vars"] if frame["cond_vars"] is not None else frame["pre_vars"])
            if not is_reentering and len(tokens) >= 2 and tokens[1] in ("for", "select", "while", "until"):
                _enter_loop(cur_idx, tokens[1])
        elif raw_head == "fi":
            _flush_conditional()
            if cf_stack and cf_stack[-1]["kind"] == "if":
                frame = cf_stack.pop()
                exit_states_list = frame["exit_states"] + [set(active_states)]
                exit_vars_list = frame["exit_vars"] + [dict(active_vars)]
                if not frame["has_else"]:
                    exit_states_list.append(set(frame["cond_states"] if frame["cond_states"] is not None else frame["pre_states"]))
                    exit_vars_list.append(dict(frame["cond_vars"] if frame["cond_vars"] is not None else frame["pre_vars"]))
                merged_st = set()
                for st_set in exit_states_list:
                    merged_st |= st_set
                active_states = merged_st
                active_vars = _merge_vars_list(exit_vars_list)
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
            continue
        elif raw_head == "case":
            cf_stack.append({
                "kind": "case",
                "pre_states": set(active_states),
                "pre_vars": dict(active_vars),
                "exit_states": [],
                "exit_vars": [],
            })
        elif raw_head == "esac":
            _flush_conditional()
            if cf_stack and cf_stack[-1]["kind"] == "case":
                frame = cf_stack.pop()
                exit_states_list = [frame["pre_states"]] + frame["exit_states"] + [set(active_states)]
                exit_vars_list = [frame["pre_vars"]] + frame["exit_vars"] + [dict(active_vars)]
                merged_st = set()
                for st_set in exit_states_list:
                    merged_st |= st_set
                active_states = merged_st
                active_vars = _merge_vars_list(exit_vars_list)
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
            continue
        elif raw_head in ("for", "select", "while", "until"):
            if not is_reentering:
                _enter_loop(cur_idx, raw_head)
        elif raw_head == "do":
            if not is_reentering and len(tokens) >= 2 and tokens[1] in ("for", "select", "while", "until"):
                _enter_loop(cur_idx, tokens[1])
        elif raw_head == "done":
            _flush_conditional()
            if cf_stack and cf_stack[-1]["kind"] == "loop":
                frame = cf_stack[-1]
                if frame["has_dir"]:
                    norm_post = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True, clear_stack=True)
                    next_entry_states = frame["entry_states"] | norm_post
                    next_entry_vars = _merge_vars(frame["entry_vars"], active_vars)
                    if next_entry_states != frame["entry_states"] or next_entry_vars != frame["entry_vars"]:
                        if (
                            len(next_entry_states) > MAX_DIR_STATES
                            or frame["iters"] >= MAX_LOOP_ITERS
                            or total_loop_reentries >= MAX_TOTAL_LOOP_REENTRIES
                        ):
                            return (
                                "deny",
                                "Too many or unbounded directory transitions inside loop; simplify directory switching or use a subshell so repository guardrails can be verified.",
                            ), active_states, active_vars
                        frame["entry_states"] = next_entry_states
                        frame["entry_vars"] = next_entry_vars
                        frame["iters"] += 1
                        total_loop_reentries += 1
                        active_states = set(next_entry_states)
                        active_vars = dict(next_entry_vars)
                        if frame["is_cond_loop"]:
                            reentering_loop_idx = frame["start_idx"]
                            item_idx = frame["start_idx"]
                        else:
                            item_idx = frame["start_idx"] + 1
                        continue
                cf_stack.pop()
                active_states = active_states | frame["entry_states"]
                active_vars = _merge_vars(active_vars, frame["entry_vars"])
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
            continue
        elif cf_stack and cf_stack[-1]["kind"] == "case":
            # Inside a case block, a new arm pattern starts fresh from pre_states/pre_vars (also retaining
            # prior arm state in exit_states/exit_vars).
            if _find_case_arm_rparen(raw_head) >= 0 or (
                len(tokens) >= 2 and tokens[1] == ")" and not ASSIGN_OP_RE.match(raw_head)
            ):
                frame = cf_stack[-1]
                frame["exit_states"].append(set(active_states))
                frame["exit_vars"].append(dict(active_vars))
                active_states = active_states | frame["pre_states"]
                active_vars = _merge_vars(active_vars, frame["pre_vars"])

        in_case_ctx = bool(cf_stack and cf_stack[-1]["kind"] == "case")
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
                    for subst_cmd in extract_unquoted_heredoc_substs(entry.get("body", "")):
                        res, _ss, _sv = _eval_command(
                            subst_cmd, _active_cwds_set(), policy_cache, depth + 1, inherited_wrappers, merged_heredocs, None, inherited_env, seg_foreground, harness,
                            start_states=set(active_states), shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=dict(cur_funcs),
                        )
                        worst = merge_decisions(worst, res)
                        if worst and worst[0] == "deny":
                            return worst, active_states, active_vars
        if not tokens:
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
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
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
            continue

        # Single-command function definitions without brace/subshell body (e.g. `f() cd /tmp` or `function f cd /tmp`).
        post_head_txt = _rich_text(post_assign_rts[0])
        if (
            not prefix_assign_rts
            and post_head_txt.endswith("()")
            and IDENT_RE.match(post_head_txt[:-2])
        ):
            if not strictly_child_shell:
                cur_funcs[post_head_txt[:-2]] = {
                    "body": " ".join(_rich_text(rt) for rt in post_assign_rts[1:]),
                    "subshell": False,
                }
            _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
            continue
        if (
            not prefix_assign_rts
            and post_head_txt == "function"
            and len(post_assign_rts) >= 2
        ):
            fn_cand = _rich_text(post_assign_rts[1]).rstrip("()")
            if IDENT_RE.match(fn_cand):
                if not strictly_child_shell:
                    cur_funcs[fn_cand] = {
                        "body": " ".join(_rich_text(rt) for rt in post_assign_rts[2:]),
                        "subshell": False,
                    }
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
                continue

        used_command_bypass = post_head_txt in ("command", "builtin")
        cmd_rts, is_cmd_lookup = _strip_builtin_prefixes_rich(post_assign_rts)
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

            first_base = os.path.basename(_rich_text(cmd_rts[0]))

            # Recorded shell function invocation (unless bypassed with `command` or `builtin`).
            if not used_command_bypass and first_base in cur_funcs:
                finfo = cur_funcs[first_base]
                if finfo["body"].strip():
                    f_res, f_states, _f_vars = _eval_command(
                        finfo["body"], _active_cwds_set(), policy_cache, depth + 1, inherited_wrappers,
                        merged_heredocs, stdin_heredocs, inherited_env, seg_foreground, harness,
                        start_states=set(active_states), shell_vars=dict(active_vars),
                        exported_vars=set(cur_exported), defined_funcs=dict(cur_funcs),
                    )
                    worst = merge_decisions(worst, f_res)
                    if worst and worst[0] == "deny":
                        return worst, active_states, active_vars
                else:
                    f_states = set(active_states)
                if not finfo["subshell"] and not strictly_child_shell:
                    if f_states:
                        if is_last_pipe_stage:
                            active_states = active_states | f_states
                        else:
                            active_states = f_states
                    _invalidate_all_vars(active_vars)
                    active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True, clear_stack=True)
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="both")
                continue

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
                            return (
                                "deny",
                                f"Cannot determine target directory for `cd {a_txt}`; unsupported option or stack index. Use an explicit `cd <path>` so repository guardrails can be verified.",
                            ), active_states, active_vars
                    pos_rts.append(a_rt)
                if len(pos_rts) > 1:
                    return (
                        "deny",
                        "Cannot determine target directory for multi-argument `cd`; use an explicit `cd <path>` so repository guardrails can be verified.",
                    ), active_states, active_vars
                next_states = set()
                if len(pos_rts) == 0:
                    for c, oldp, _stk in cmd_states:
                        home = _lookup_shell_var("HOME", c, oldp, cmd_vars)
                        if not home or not os.path.isabs(home):
                            return (
                                "deny",
                                "Cannot determine target directory for `cd` (HOME is unknown). Use an explicit path so repository guardrails can be verified.",
                            ), active_states, active_vars
                        next_states.add((os.path.abspath(home), c, None))
                else:
                    target_rt = pos_rts[0]
                    target_txt = _rich_text(target_rt)
                    for c, oldp, _stk in cmd_states:
                        expanded = expand_rich_token(target_rt, c, oldpwd=oldp, shell_vars=cmd_vars, for_dir=True)
                        if not expanded:
                            return (
                                "deny",
                                f"Cannot determine target directory for `cd {target_txt}`. Use an explicit path so repository guardrails can be verified.",
                            ), active_states, active_vars
                        # Interpret `-` as OLDPWD after variable expansion (`X=-; cd "$X"`) AND after `--` (`cd -- -`).
                        if expanded == "-":
                            prev_dir = cmd_vars["OLDPWD"] if "OLDPWD" in cmd_vars else oldp
                            if not prev_dir or not os.path.isabs(prev_dir):
                                return (
                                    "deny",
                                    "Cannot determine target directory for `cd -`; previous directory is unknown. Use an explicit path so repository guardrails can be verified.",
                                ), active_states, active_vars
                            next_states.add((os.path.abspath(prev_dir), c, None))
                            continue
                        if not after_ddash and (expanded.startswith("-") or expanded.startswith("+")) and len(expanded) > 1:
                            return (
                                "deny",
                                f"Cannot determine target directory for `cd {target_txt}`; expanded value `{expanded}` is an option or stack index. Use an explicit `cd <path>` so repository guardrails can be verified.",
                            ), active_states, active_vars
                        if not os.path.isabs(expanded):
                            cdpath = _lookup_shell_var("CDPATH", c, oldp, cmd_vars)
                            if (cdpath is not None and cdpath != "") or (
                                cmd_vars is not None and "CDPATH" in cmd_vars and cmd_vars["CDPATH"] is None
                            ):
                                return (
                                    "deny",
                                    f"Cannot determine target directory for `cd {target_txt}` (CDPATH is set). Use an explicit path so repository guardrails can be verified.",
                                ), active_states, active_vars
                        resolved = os.path.abspath(os.path.join(c, expanded))
                        # Mark stack=None because Zsh AUTO_PUSHD pushes old cwd while Bash leaves stack untouched.
                        next_states.add((resolved, c, None))
                if len(next_states) > MAX_DIR_STATES:
                    return (
                        "deny",
                        "Too many ambiguous directory states after `cd`; use an explicit path so repository guardrails can be verified.",
                    ), active_states, active_vars
                if is_last_pipe_stage:
                    active_states = active_states | next_states
                    active_vars["OLDPWD"] = None
                    active_vars["PWD"] = None
                elif not strictly_child_shell:
                    active_states = next_states
                    active_vars.pop("OLDPWD", None)
                    active_vars.pop("PWD", None)
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="pre")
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
                            return (
                                "deny",
                                f"Cannot determine target directory for `pushd {a_txt}`; unsupported option or stack index. Use an explicit `pushd <path>` so repository guardrails can be verified.",
                            ), active_states, active_vars
                    pos_rts.append(a_rt)
                if len(pos_rts) > 1:
                    return (
                        "deny",
                        "Cannot determine target directory for multi-argument `pushd`; use an explicit `pushd <path>` so repository guardrails can be verified.",
                    ), active_states, active_vars
                next_states = set()
                if len(pos_rts) == 0:
                    # Bare `pushd`: requires >=2 known stack entries (cwd + >=1 saved).
                    # Under Zsh PUSHD_TO_HOME it moves to $HOME; under Bash it swaps top 2 entries.
                    for c, oldp, stk in cmd_states:
                        if stk is None or len(stk) < 1:
                            return (
                                "deny",
                                "Cannot determine target directory for bare `pushd` without at least 2 known directory stack entries. Use an explicit path so repository guardrails can be verified.",
                            ), active_states, active_vars
                        home = _lookup_shell_var("HOME", c, oldp, cmd_vars)
                        if not home or not os.path.isabs(home):
                            return (
                                "deny",
                                "Cannot determine target directory for bare `pushd` (HOME is unknown). Use an explicit path so repository guardrails can be verified.",
                            ), active_states, active_vars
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
                            return (
                                "deny",
                                f"Cannot determine target directory for `pushd {target_txt}`. Use an explicit path so repository guardrails can be verified.",
                            ), active_states, active_vars
                        if not os.path.isabs(expanded):
                            cdpath = _lookup_shell_var("CDPATH", c, oldp, cmd_vars)
                            if (cdpath is not None and cdpath != "") or (
                                cmd_vars is not None and "CDPATH" in cmd_vars and cmd_vars["CDPATH"] is None
                            ):
                                return (
                                    "deny",
                                    f"Cannot determine target directory for `pushd {target_txt}` (CDPATH is set). Use an explicit path so repository guardrails can be verified.",
                                ), active_states, active_vars
                        resolved = os.path.abspath(os.path.join(c, expanded))
                        if stk is None or resolved == c or resolved in stk or c in stk:
                            # Duplicate entries diverge between Bash and Zsh PUSHD_IGNORE_DUPS: fail closed on later popd.
                            new_stk = None
                        else:
                            new_stk = (c,) + stk
                        next_states.add((resolved, c, new_stk))
                if len(next_states) > MAX_DIR_STATES:
                    return (
                        "deny",
                        "Too many ambiguous directory states after `pushd`; use an explicit path so repository guardrails can be verified.",
                    ), active_states, active_vars
                if is_last_pipe_stage:
                    active_states = active_states | next_states
                    active_vars["OLDPWD"] = None
                    active_vars["PWD"] = None
                elif not strictly_child_shell:
                    active_states = next_states
                    active_vars.pop("OLDPWD", None)
                    active_vars.pop("PWD", None)
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="pre")
                continue

            if first_base == "popd":
                pop_args = [_rich_text(rt) for rt in cmd_rts[1:]]
                # Allow only bare `popd` or `popd --` with no flags/indices.
                if pop_args and pop_args != ["--"]:
                    return (
                        "deny",
                        f"Cannot determine target directory for `popd {' '.join(pop_args)}`; unsupported option or stack index. Use plain `popd` after `pushd <path>` or an explicit `cd <path>`.",
                    ), active_states, active_vars
                next_states = set()
                for c, _oldp, stk in cmd_states:
                    if stk is None or len(stk) == 0:
                        return (
                            "deny",
                            "Cannot determine target directory for `popd`; directory stack is empty or ambiguous. Use an explicit `cd <path>` so repository guardrails can be verified.",
                        ), active_states, active_vars
                    next_states.add((stk[0], c, stk[1:]))
                if is_last_pipe_stage:
                    active_states = active_states | next_states
                    active_vars["OLDPWD"] = None
                    active_vars["PWD"] = None
                elif not strictly_child_shell:
                    active_states = next_states
                    active_vars.pop("OLDPWD", None)
                    active_vars.pop("PWD", None)
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="pre")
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
                _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
                continue

            if not strictly_child_shell:
                handled_var_builtin, active_states = _record_builtin_var_mutation(
                    cmd_rts,
                    active_states,
                    active_vars,
                    cur_exported,
                    invalidate_only=is_last_pipe_stage,
                )
                if handled_var_builtin:
                    _finish_segment(prev_op, next_op, seg_pre_states, seg_pre_vars, fail_mode="post")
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
        did_eval_in_shell = False
        did_opaque_source = False

        # Sort states deterministically (None sorts before str/tuple via helper key).
        for c, oldp, stk in sorted(active_states, key=lambda s: (s[0], s[1] or "", s[2] or ())):
            unwrapped, wrappers, env_assigns, seg_cwd, unwrap_err = unwrap_tokens(
                tokens, c, inherited_wrappers, seg_inherited_env, oldpwd=oldp, shell_vars=active_vars, rich_tokens=rich_tokens
            )
            if unwrap_err:
                return ("deny", unwrap_err), active_states, active_vars
            if not unwrapped:
                continue

            subpayloads = extract_subpayloads(
                unwrapped, seg_cwd, prev_op, wrappers, attached_heredocs, merged_heredocs, stdin_heredocs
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
                        return ("deny", p_err), active_states, active_vars
                    if p_cmd:
                        if is_eval_or_source:
                            res, p_states, p_vars = _eval_command(
                                p_cmd, p_cwd, policy_cache, depth + 1, p_wrappers, merged_heredocs, p_stdin, env_assigns, p_fg, harness,
                                start_states={(p_cwd, oldp, stk)}, shell_vars=dict(active_vars), exported_vars=set(cur_exported), defined_funcs=dict(cur_funcs),
                            )
                            if eval_is_dynamic:
                                _invalidate_all_vars(p_vars)
                                p_states = _invalidate_oldpwd_and_stack(p_states, clear_oldpwd=True, clear_stack=True)
                            eval_out_states |= p_states
                            eval_out_vars_list.append(p_vars)
                            did_eval_in_shell = True
                        else:
                            res, _p_states, _p_vars = _eval_command(
                                p_cmd, p_cwd, policy_cache, depth + 1, p_wrappers, merged_heredocs, p_stdin, env_assigns, p_fg, harness,
                                start_states={(p_cwd, None, ())}, shell_vars=child_shell_vars, exported_vars=set(child_shell_vars.keys()),
                            )
                        worst = merge_decisions(worst, res)
                        if worst and worst[0] == "deny":
                            return worst, active_states, active_vars
                continue

            if seg_foreground:
                hang_res = evaluate_hang_guardrails(unwrapped, wrappers, content, prev_op, next_op, harness, env_assigns)
                worst = merge_decisions(worst, hang_res)
                if worst and worst[0] == "deny":
                    return worst, active_states, active_vars

            repo_root = find_git_root(seg_cwd)
            policy = load_policy(repo_root, policy_cache)
            extra_strs = _build_tracked_extra_strs(unwrapped, seg_cwd, oldp) if policy else None
            worst = merge_decisions(
                worst, evaluate_policy(unwrapped, wrappers, content, policy, env_assigns, extra_cmd_strs=extra_strs)
            )
            if worst and worst[0] == "deny":
                return worst, active_states, active_vars

        if did_eval_in_shell and not strictly_child_shell and eval_out_states:
            merged_eval_vars = _merge_vars_list(eval_out_vars_list)
            if is_last_pipe_stage:
                active_states = active_states | eval_out_states
                active_vars = _merge_vars(active_vars, merged_eval_vars)
            else:
                active_states = eval_out_states
                active_vars = merged_eval_vars
        elif did_opaque_source and not strictly_child_shell:
            _invalidate_all_vars(active_vars)
            active_states = _invalidate_oldpwd_and_stack(active_states, clear_oldpwd=True, clear_stack=True)

        _finish_segment(
            prev_op,
            next_op,
            seg_pre_states,
            seg_pre_vars,
            fail_mode=("both" if (did_eval_in_shell or did_opaque_source) else "post"),
        )

    _flush_conditional()
    return worst, active_states, active_vars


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
    worst, final_states, _final_vars = _eval_command(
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
