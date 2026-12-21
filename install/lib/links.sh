#!/bin/bash

copy_if_missing() {
  local source=$1
  local target=$2

  if [[ -e "$target" || -L "$target" ]]; then
    return 0
  fi

  mkdir -p "$(dirname -- "$target")" || return 1
  cp "$source" "$target" || return 1
  log "Created $target"
}

ensure_ai_directory() {
  local name=$1
  local target="$HOME/.$name"
  local legacy="$DOTFILES_ROOT/ai/$name"

  if [[ -L "$target" && -e "$target" && -e "$legacy" && "$target" -ef "$legacy" ]]; then
    local orig_link
    orig_link=$(readlink "$target") || return 1
    unlink "$target" || return 1
    if ! mv "$legacy" "$target"; then
      ln -s "$orig_link" "$target" 2>/dev/null || true
      return 1
    fi
    log "Moved $legacy to $target"
  elif [[ -L "$target" ]]; then
    die "cannot replace unexpected AI config link: $target -> $(readlink "$target")"
  elif [[ -e "$target" && ! -d "$target" ]]; then
    archive_path "$target" || return 1
  fi

  mkdir -p "$target" || return 1
}

ensure_claude_settings_reconciled() {
  local claude_dir=${1:-"$HOME/.claude"}
  local settings="$claude_dir/settings.json"
  local hook_path="$claude_dir/hooks/pre-tool-guard.sh"
  local progress_hook_path="$claude_dir/hooks/t3-progress-title-sync.sh"
  local common_env="$DOTFILES_ROOT/ai/shared/agent-env-common.sh"

  if ! command -v python3 >/dev/null 2>&1; then
    warn "python3 not found; skipping Claude settings reconciliation at $settings"
    return 2
  fi

  python3 - "$settings" "$hook_path" "$progress_hook_path" "$common_env" <<'PY'
import json, os, re, shlex, stat, sys, tempfile

settings_path, hook_path, progress_hook_path, common_path = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
hook_cmd = f"{shlex.quote(hook_path)} --harness claude"
legacy_cmds = {
    hook_cmd,
    shlex.quote(hook_path),
    f"'{hook_path}'",
    hook_path,
}
progress_cmd = f"{shlex.quote(progress_hook_path)} --harness claude"
progress_legacy_cmds = {
    progress_cmd,
    f"'{progress_hook_path}' --harness claude",
    shlex.quote(progress_hook_path),
    f"'{progress_hook_path}'",
    progress_hook_path,
}

export_re = re.compile(r"^export\s+([A-Z0-9_]+)='([^']*)'\s*$")
managed_env = {}
if os.path.exists(common_path):
    with open(common_path, "r", encoding="utf-8") as f:
        for line in f:
            m = export_re.match(line.strip())
            if m:
                key, val = m.group(1), m.group(2)
                if key in ("EDITOR", "VISUAL", "GIT_SSH_COMMAND"):
                    continue
                managed_env[key] = str(val)

data = {}
if os.path.exists(settings_path):
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            sys.stderr.write(f"[dotfiles] warning: {settings_path} is not a JSON object; skipping Claude settings reconciliation\n")
            sys.exit(2)
        data = loaded
    except Exception as exc:
        sys.stderr.write(f"[dotfiles] warning: could not parse {settings_path} ({exc}); skipping Claude settings reconciliation\n")
        sys.exit(2)

# Validate both hooks and env structures BEFORE mutating or writing anything.
if "hooks" in data:
    hooks = data["hooks"]
    if not isinstance(hooks, dict):
        sys.stderr.write(f"[dotfiles] warning: {settings_path} 'hooks' is not a JSON object; skipping Claude settings reconciliation\n")
        sys.exit(2)
else:
    hooks = None

if hooks is not None and "PreToolUse" in hooks:
    pre_list = hooks["PreToolUse"]
    if not isinstance(pre_list, list):
        sys.stderr.write(f"[dotfiles] warning: {settings_path} 'hooks.PreToolUse' is not a JSON list; skipping Claude settings reconciliation\n")
        sys.exit(2)
    for entry in pre_list:
        if not isinstance(entry, dict) or "hooks" not in entry or not isinstance(entry["hooks"], list):
            sys.stderr.write(f"[dotfiles] warning: {settings_path} 'hooks.PreToolUse' contains an invalid entry; skipping Claude settings reconciliation\n")
            sys.exit(2)
        for h in entry["hooks"]:
            if not isinstance(h, dict):
                sys.stderr.write(f"[dotfiles] warning: {settings_path} 'hooks.PreToolUse[].hooks' contains a non-object handler; skipping Claude settings reconciliation\n")
                sys.exit(2)
else:
    pre_list = None

if hooks is not None and "Stop" in hooks:
    stop_list = hooks["Stop"]
    if not isinstance(stop_list, list):
        sys.stderr.write(f"[dotfiles] warning: {settings_path} 'hooks.Stop' is not a JSON list; skipping Claude settings reconciliation\n")
        sys.exit(2)
    for entry in stop_list:
        if not isinstance(entry, dict) or "hooks" not in entry or not isinstance(entry["hooks"], list):
            sys.stderr.write(f"[dotfiles] warning: {settings_path} 'hooks.Stop' contains an invalid entry; skipping Claude settings reconciliation\n")
            sys.exit(2)
        for h in entry["hooks"]:
            if not isinstance(h, dict):
                sys.stderr.write(f"[dotfiles] warning: {settings_path} 'hooks.Stop[].hooks' contains a non-object handler; skipping Claude settings reconciliation\n")
                sys.exit(2)
else:
    stop_list = None

env_obj = data.get("env")
if env_obj is not None and not isinstance(env_obj, dict):
    sys.stderr.write(f"[dotfiles] warning: {settings_path} 'env' is not a JSON object; skipping Claude settings reconciliation\n")
    sys.exit(2)

changed = False
if hooks is None:
    hooks = {}
    data["hooks"] = hooks
    changed = True
if pre_list is None:
    pre_list = []
    hooks["PreToolUse"] = pre_list
    changed = True
if stop_list is None:
    stop_list = []
    hooks["Stop"] = stop_list
    changed = True

found = False
for entry in pre_list:
    if isinstance(entry, dict) and entry.get("matcher") == "Bash":
        for h in entry.get("hooks", []):
            if isinstance(h, dict) and str(h.get("command", "")).strip() in legacy_cmds:
                found = True
                if h.get("command") != hook_cmd:
                    h["command"] = hook_cmd
                    changed = True
                if h.get("onFailure") != "block":
                    h["onFailure"] = "block"
                    changed = True
                if "timeout" not in h:
                    h["timeout"] = 10
                    changed = True

if not found:
    pre_list.append({
        "matcher": "Bash",
        "hooks": [
            {
                "type": "command",
                "command": hook_cmd,
                "timeout": 10,
                "onFailure": "block",
            }
        ],
    })
    changed = True

progress_found = False
for entry in stop_list:
    if isinstance(entry, dict):
        for h in entry.get("hooks", []):
            if isinstance(h, dict) and str(h.get("command", "")).strip() in progress_legacy_cmds:
                progress_found = True
                if h.get("type") != "command":
                    h["type"] = "command"
                    changed = True
                if h.get("command") != progress_cmd:
                    h["command"] = progress_cmd
                    changed = True
                if "timeout" not in h:
                    h["timeout"] = 10
                    changed = True

if not progress_found:
    stop_list.append({
        "hooks": [
            {
                "type": "command",
                "command": progress_cmd,
                "timeout": 10,
            }
        ],
    })
    changed = True

if managed_env:
    if env_obj is None:
        env_obj = {}
        data["env"] = env_obj
        changed = True
    for key, val in managed_env.items():
        if env_obj.get(key) != val:
            env_obj[key] = val
            changed = True

if changed:
    target_path = os.path.realpath(settings_path) if os.path.islink(settings_path) else settings_path
    parent_dir = os.path.dirname(target_path)
    os.makedirs(parent_dir, exist_ok=True)
    orig_mode = stat.S_IMODE(os.stat(target_path).st_mode) if os.path.exists(target_path) else 0o600
    fd, tmp_path = tempfile.mkstemp(prefix=".settings.json.", suffix=".tmp", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, orig_mode)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
PY
}

ensure_gemini_pre_tool_guard_registered() {
  local settings="$HOME/.gemini/settings.json"
  local hook_path="$HOME/.gemini/hooks/pre-tool-guard.sh"

  if ! command -v python3 >/dev/null 2>&1; then
    warn "python3 not found; skipping Gemini hook registration at $settings"
    return 2
  fi

  python3 - "$settings" "$hook_path" <<'PY'
import json, os, shlex, stat, sys, tempfile

settings_path, hook_path = sys.argv[1], sys.argv[2]
hook_cmd = f"{shlex.quote(hook_path)} --harness gemini"
legacy_cmds = {
    hook_cmd,
    shlex.quote(hook_path),
    f"'{hook_path}'",
    f"'{hook_path}' --harness gemini",
    hook_path,
}

data = {}
if os.path.exists(settings_path):
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            sys.stderr.write(f"[dotfiles] warning: {settings_path} is not a JSON object; skipping Gemini pre-tool-guard hook registration\n")
            sys.exit(2)
        data = loaded
    except Exception as exc:
        sys.stderr.write(f"[dotfiles] warning: could not parse {settings_path} ({exc}); skipping Gemini pre-tool-guard hook registration\n")
        sys.exit(2)

hooks = data.get("hooks")
if hooks is not None and not isinstance(hooks, dict):
    sys.stderr.write(f"[dotfiles] warning: {settings_path} 'hooks' is not a JSON object; skipping Gemini pre-tool-guard hook registration\n")
    sys.exit(2)
before_list = hooks.get("BeforeTool") if isinstance(hooks, dict) else None
if before_list is not None and not isinstance(before_list, list):
    sys.stderr.write(f"[dotfiles] warning: {settings_path} 'hooks.BeforeTool' is not a JSON list; skipping Gemini pre-tool-guard hook registration\n")
    sys.exit(2)

changed = False
if hooks is None:
    hooks = {}
    data["hooks"] = hooks
    changed = True
if before_list is None:
    before_list = []
    hooks["BeforeTool"] = before_list
    changed = True

# Gemini CLI hook timeouts are in milliseconds (10000 ms = 10s).
GEMINI_TIMEOUT_MS = 10000
found = False
for entry in before_list:
    if isinstance(entry, dict) and entry.get("matcher") == "run_shell_command":
        for h in entry.get("hooks", []):
            if isinstance(h, dict) and str(h.get("command", "")).strip() in legacy_cmds:
                found = True
                if h.get("command") != hook_cmd:
                    h["command"] = hook_cmd
                    changed = True
                cur_to = h.get("timeout")
                if not isinstance(cur_to, int) or isinstance(cur_to, bool) or cur_to < 1000:
                    h["timeout"] = GEMINI_TIMEOUT_MS
                    changed = True

if not found:
    before_list.append({
        "matcher": "run_shell_command",
        "hooks": [
            {
                "type": "command",
                "command": hook_cmd,
                "timeout": GEMINI_TIMEOUT_MS,
            }
        ],
    })
    changed = True

if changed:
    target_path = os.path.realpath(settings_path) if os.path.islink(settings_path) else settings_path
    parent_dir = os.path.dirname(target_path)
    os.makedirs(parent_dir, exist_ok=True)
    orig_mode = stat.S_IMODE(os.stat(target_path).st_mode) if os.path.exists(target_path) else 0o600
    fd, tmp_path = tempfile.mkstemp(prefix=".settings.json.", suffix=".tmp", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, orig_mode)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
PY
}

ensure_antigravity_pre_tool_guard_registered() {
  local hooks_file="$HOME/.gemini/config/hooks.json"
  local hook_path="$HOME/.gemini/hooks/pre-tool-guard.sh"
  local progress_hook_path="$HOME/.gemini/hooks/t3-progress-title-sync.sh"

  if ! command -v python3 >/dev/null 2>&1; then
    warn "python3 not found; skipping Antigravity hook registration at $hooks_file"
    return 2
  fi

  python3 - "$hooks_file" "$hook_path" "$progress_hook_path" <<'PY'
import json, os, re, shlex, stat, sys, tempfile

hooks_path, hook_path, progress_hook_path = sys.argv[1], sys.argv[2], sys.argv[3]
hook_cmd = f"{shlex.quote(hook_path)} --harness antigravity"
managed_cmds = {
    hook_cmd,
    f"'{hook_path}' --harness antigravity",
    shlex.quote(hook_path),
    f"'{hook_path}'",
    hook_path,
}
progress_cmd = f"{shlex.quote(progress_hook_path)} --harness antigravity"
progress_managed_cmds = {
    progress_cmd,
    f"'{progress_hook_path}' --harness antigravity",
    shlex.quote(progress_hook_path),
    f"'{progress_hook_path}'",
    progress_hook_path,
}

data = {}
if os.path.exists(hooks_path):
    try:
        with open(hooks_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} is not a JSON object; skipping Antigravity pre-tool-guard hook registration\n")
            sys.exit(2)
        data = loaded
    except Exception as exc:
        sys.stderr.write(f"[dotfiles] warning: could not parse {hooks_path} ({exc}); skipping Antigravity pre-tool-guard hook registration\n")
        sys.exit(2)

# Validate existing "pre-tool-guard" schema strictly before mutating or writing.
if "pre-tool-guard" in data:
    guard_entry = data["pre-tool-guard"]
    if not isinstance(guard_entry, dict):
        sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'pre-tool-guard' is not a JSON object; skipping Antigravity pre-tool-guard hook registration\n")
        sys.exit(2)
else:
    guard_entry = None

if guard_entry is not None and "enabled" in guard_entry and not isinstance(guard_entry["enabled"], bool):
    sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'pre-tool-guard.enabled' is not a boolean; skipping Antigravity pre-tool-guard hook registration\n")
    sys.exit(2)

if guard_entry is not None and "PreToolUse" in guard_entry:
    pre_list = guard_entry["PreToolUse"]
    if not isinstance(pre_list, list):
        sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'pre-tool-guard.PreToolUse' is not a JSON list; skipping Antigravity pre-tool-guard hook registration\n")
        sys.exit(2)
    for entry in pre_list:
        if not isinstance(entry, dict):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'pre-tool-guard.PreToolUse' contains a non-object entry; skipping Antigravity pre-tool-guard hook registration\n")
            sys.exit(2)
        if "matcher" in entry and not isinstance(entry["matcher"], str):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'pre-tool-guard.PreToolUse[].matcher' is not a string; skipping Antigravity pre-tool-guard hook registration\n")
            sys.exit(2)
        if "hooks" not in entry or not isinstance(entry["hooks"], list):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'pre-tool-guard.PreToolUse[].hooks' is not a JSON list; skipping Antigravity pre-tool-guard hook registration\n")
            sys.exit(2)
        for h in entry["hooks"]:
            if not isinstance(h, dict):
                sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'pre-tool-guard.PreToolUse[].hooks' contains a non-object handler; skipping Antigravity pre-tool-guard hook registration\n")
                sys.exit(2)
else:
    pre_list = None

# Validate existing "t3-progress-title-sync" schema strictly before mutating or writing.
if "t3-progress-title-sync" in data:
    sync_entry = data["t3-progress-title-sync"]
    if not isinstance(sync_entry, dict):
        sys.stderr.write(f"[dotfiles] warning: {hooks_path} 't3-progress-title-sync' is not a JSON object; skipping Antigravity hook registration\n")
        sys.exit(2)
else:
    sync_entry = None

if sync_entry is not None and "enabled" in sync_entry and not isinstance(sync_entry["enabled"], bool):
    sys.stderr.write(f"[dotfiles] warning: {hooks_path} 't3-progress-title-sync.enabled' is not a boolean; skipping Antigravity hook registration\n")
    sys.exit(2)

if sync_entry is not None and "Stop" in sync_entry:
    sync_stop_list = sync_entry["Stop"]
    if not isinstance(sync_stop_list, list):
        sys.stderr.write(f"[dotfiles] warning: {hooks_path} 't3-progress-title-sync.Stop' is not a JSON list; skipping Antigravity hook registration\n")
        sys.exit(2)
    for h in sync_stop_list:
        if not isinstance(h, dict):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} 't3-progress-title-sync.Stop' contains a non-object handler; skipping Antigravity hook registration\n")
            sys.exit(2)
else:
    sync_stop_list = None

changed = False
if guard_entry is None:
    guard_entry = {}
    data["pre-tool-guard"] = guard_entry
    changed = True
if pre_list is None:
    pre_list = []
    guard_entry["PreToolUse"] = pre_list
    changed = True
if sync_entry is None:
    sync_entry = {}
    data["t3-progress-title-sync"] = sync_entry
    changed = True
if sync_stop_list is None:
    sync_stop_list = []
    sync_entry["Stop"] = sync_stop_list
    changed = True

# Antigravity hook timeouts are in seconds (default 30s); keep >= 10s so the 7s guard
# supervisor always fires and emits strict deny JSON before the host times out fail-open.
AGY_TIMEOUT_SEC = 10

def matcher_covers_run_command(matcher):
    if matcher in ("", "*", "run_command"):
        return True
    try:
        return re.fullmatch(matcher, "run_command") is not None
    except re.error:
        return False

found = False
for entry in pre_list:
    covers_shell = matcher_covers_run_command(entry.get("matcher", ""))
    for h in entry["hooks"]:
        if str(h.get("command", "")).strip() in managed_cmds:
            if covers_shell:
                found = True
            if h.get("type") != "command":
                h["type"] = "command"
                changed = True
            if h.get("command") != hook_cmd:
                h["command"] = hook_cmd
                changed = True
            cur_to = h.get("timeout")
            if not isinstance(cur_to, int) or isinstance(cur_to, bool) or cur_to < AGY_TIMEOUT_SEC:
                h["timeout"] = AGY_TIMEOUT_SEC
                changed = True

if not found:
    pre_list.append({
        "matcher": "run_command",
        "hooks": [
            {
                "type": "command",
                "command": hook_cmd,
                "timeout": AGY_TIMEOUT_SEC,
            }
        ],
    })
    changed = True

sync_found = False
for h in sync_stop_list:
    if str(h.get("command", "")).strip() in progress_managed_cmds:
        sync_found = True
        if h.get("type") != "command":
            h["type"] = "command"
            changed = True
        if h.get("command") != progress_cmd:
            h["command"] = progress_cmd
            changed = True
        cur_to = h.get("timeout")
        if not isinstance(cur_to, int) or isinstance(cur_to, bool) or cur_to < AGY_TIMEOUT_SEC:
            h["timeout"] = AGY_TIMEOUT_SEC
            changed = True

if not sync_found:
    sync_stop_list.append({
        "type": "command",
        "command": progress_cmd,
        "timeout": AGY_TIMEOUT_SEC,
    })
    changed = True

if changed:
    target_path = os.path.realpath(hooks_path) if os.path.islink(hooks_path) else hooks_path
    parent_dir = os.path.dirname(target_path)
    os.makedirs(parent_dir, exist_ok=True)
    orig_mode = stat.S_IMODE(os.stat(target_path).st_mode) if os.path.exists(target_path) else 0o600
    fd, tmp_path = tempfile.mkstemp(prefix=".hooks.json.", suffix=".tmp", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, orig_mode)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
PY
}

ensure_t3_antigravity_progress_sync_registered() {
  local t3_home="${T3CODE_HOME:-$HOME/.t3}"
  local agy_profiles_dir="$t3_home/userdata/providers/antigravity"
  local progress_hook_path="$HOME/.gemini/hooks/t3-progress-title-sync.sh"
  local status=0
  local cfg_dir

  if [[ ! -d "$agy_profiles_dir" ]]; then
    return 0
  fi

  if ! command -v python3 >/dev/null 2>&1; then
    warn "python3 not found; skipping T3 Antigravity profile hook registration under $agy_profiles_dir"
    return 2
  fi

  for cfg_dir in "$agy_profiles_dir"/*/config; do
    [[ -d "$cfg_dir" ]] || continue
    python3 - "$cfg_dir/hooks.json" "$progress_hook_path" <<'PY' || status=1
import json, os, shlex, stat, sys, tempfile

hooks_path, progress_hook_path = sys.argv[1], sys.argv[2]
progress_cmd = f"{shlex.quote(progress_hook_path)} --harness antigravity"
progress_managed_cmds = {
    progress_cmd,
    f"'{progress_hook_path}' --harness antigravity",
    shlex.quote(progress_hook_path),
    f"'{progress_hook_path}'",
    progress_hook_path,
}
AGY_TIMEOUT_SEC = 10

data = {}
if os.path.exists(hooks_path):
    try:
        with open(hooks_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} is not a JSON object; skipping T3 Antigravity hook registration\n")
            sys.exit(2)
        data = loaded
    except Exception as exc:
        sys.stderr.write(f"[dotfiles] warning: could not parse {hooks_path} ({exc}); skipping T3 Antigravity hook registration\n")
        sys.exit(2)

if "t3-progress-title-sync" in data:
    sync_entry = data["t3-progress-title-sync"]
    if not isinstance(sync_entry, dict):
        sys.stderr.write(f"[dotfiles] warning: {hooks_path} 't3-progress-title-sync' is not a JSON object; skipping T3 Antigravity hook registration\n")
        sys.exit(2)
else:
    sync_entry = None

if sync_entry is not None and "enabled" in sync_entry and not isinstance(sync_entry["enabled"], bool):
    sys.stderr.write(f"[dotfiles] warning: {hooks_path} 't3-progress-title-sync.enabled' is not a boolean; skipping T3 Antigravity hook registration\n")
    sys.exit(2)

if sync_entry is not None and "Stop" in sync_entry:
    sync_stop_list = sync_entry["Stop"]
    if not isinstance(sync_stop_list, list):
        sys.stderr.write(f"[dotfiles] warning: {hooks_path} 't3-progress-title-sync.Stop' is not a JSON list; skipping T3 Antigravity hook registration\n")
        sys.exit(2)
    for h in sync_stop_list:
        if not isinstance(h, dict):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} 't3-progress-title-sync.Stop' contains a non-object handler; skipping T3 Antigravity hook registration\n")
            sys.exit(2)
else:
    sync_stop_list = None

changed = False
if sync_entry is None:
    sync_entry = {}
    data["t3-progress-title-sync"] = sync_entry
    changed = True
if sync_stop_list is None:
    sync_stop_list = []
    sync_entry["Stop"] = sync_stop_list
    changed = True

sync_found = False
for h in sync_stop_list:
    if str(h.get("command", "")).strip() in progress_managed_cmds:
        sync_found = True
        if h.get("type") != "command":
            h["type"] = "command"
            changed = True
        if h.get("command") != progress_cmd:
            h["command"] = progress_cmd
            changed = True
        cur_to = h.get("timeout")
        if not isinstance(cur_to, int) or isinstance(cur_to, bool) or cur_to < AGY_TIMEOUT_SEC:
            h["timeout"] = AGY_TIMEOUT_SEC
            changed = True

if not sync_found:
    sync_stop_list.append({
        "type": "command",
        "command": progress_cmd,
        "timeout": AGY_TIMEOUT_SEC,
    })
    changed = True

if changed:
    target_path = os.path.realpath(hooks_path) if os.path.islink(hooks_path) else hooks_path
    parent_dir = os.path.dirname(target_path)
    os.makedirs(parent_dir, exist_ok=True)
    orig_mode = stat.S_IMODE(os.stat(target_path).st_mode) if os.path.exists(target_path) else 0o600
    fd, tmp_path = tempfile.mkstemp(prefix=".hooks.json.", suffix=".tmp", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, orig_mode)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
PY
  done

  return "$status"
}

ensure_codex_pre_tool_guard_registered() {
  local hooks_path="$HOME/.codex/hooks.json"
  local hook_path="$HOME/.codex/hooks/pre-tool-guard.sh"
  local progress_hook_path="$HOME/.codex/hooks/t3-progress-title-sync.sh"

  if ! command -v python3 >/dev/null 2>&1; then
    warn "python3 not found; skipping Codex hook registration at $hooks_path"
    return 2
  fi

  python3 - "$hooks_path" "$hook_path" "$progress_hook_path" <<'PY'
import json, os, shlex, stat, sys, tempfile

hooks_path, hook_path, progress_hook_path = sys.argv[1], sys.argv[2], sys.argv[3]
hook_cmd = f"{shlex.quote(hook_path)} --harness codex"
managed_cmds = {
    hook_cmd,
    f"'{hook_path}' --harness codex",
}
progress_cmd = f"{shlex.quote(progress_hook_path)} --harness codex"
progress_managed_cmds = {
    progress_cmd,
    f"'{progress_hook_path}' --harness codex",
    shlex.quote(progress_hook_path),
    f"'{progress_hook_path}'",
    progress_hook_path,
}

data = {}
if os.path.exists(hooks_path):
    try:
        with open(hooks_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} is not a JSON object; skipping Codex pre-tool-guard hook registration\n")
            sys.exit(2)
        data = loaded
    except Exception as exc:
        sys.stderr.write(f"[dotfiles] warning: could not parse {hooks_path} ({exc}); skipping Codex pre-tool-guard hook registration\n")
        sys.exit(2)

if "hooks" in data:
    hooks = data["hooks"]
    if not isinstance(hooks, dict):
        sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'hooks' is not a JSON object; skipping Codex pre-tool-guard hook registration\n")
        sys.exit(2)
else:
    hooks = None

if hooks is not None and "PreToolUse" in hooks:
    pre_list = hooks["PreToolUse"]
    if not isinstance(pre_list, list):
        sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'hooks.PreToolUse' is not a JSON list; skipping Codex pre-tool-guard hook registration\n")
        sys.exit(2)
    for entry in pre_list:
        if not isinstance(entry, dict) or "hooks" not in entry or not isinstance(entry["hooks"], list):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'hooks.PreToolUse' contains an invalid entry; skipping Codex hook registration\n")
            sys.exit(2)
        for h in entry["hooks"]:
            if not isinstance(h, dict):
                sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'hooks.PreToolUse[].hooks' contains a non-object handler; skipping Codex hook registration\n")
                sys.exit(2)
else:
    pre_list = None

if hooks is not None and "Stop" in hooks:
    stop_list = hooks["Stop"]
    if not isinstance(stop_list, list):
        sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'hooks.Stop' is not a JSON list; skipping Codex hook registration\n")
        sys.exit(2)
    for entry in stop_list:
        if not isinstance(entry, dict) or "hooks" not in entry or not isinstance(entry["hooks"], list):
            sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'hooks.Stop' contains an invalid entry; skipping Codex hook registration\n")
            sys.exit(2)
        for h in entry["hooks"]:
            if not isinstance(h, dict):
                sys.stderr.write(f"[dotfiles] warning: {hooks_path} 'hooks.Stop[].hooks' contains a non-object handler; skipping Codex hook registration\n")
                sys.exit(2)
else:
    stop_list = None

changed = False
if hooks is None:
    hooks = {}
    data["hooks"] = hooks
    changed = True
if pre_list is None:
    pre_list = []
    hooks["PreToolUse"] = pre_list
    changed = True
if stop_list is None:
    stop_list = []
    hooks["Stop"] = stop_list
    changed = True

found = False
for entry in pre_list:
    if isinstance(entry, dict) and entry.get("matcher") == "Bash":
        for h in entry.get("hooks", []):
            if isinstance(h, dict) and str(h.get("command", "")).strip() in managed_cmds:
                found = True
                if h.get("command") != hook_cmd:
                    h["command"] = hook_cmd
                    changed = True
                if "timeout" not in h:
                    h["timeout"] = 10
                    changed = True

if not found:
    # Append strictly as a trailing group so existing positional [hooks.state] indices never shift.
    pre_list.append({
        "matcher": "Bash",
        "hooks": [
            {
                "type": "command",
                "command": hook_cmd,
                "timeout": 10,
            }
        ],
    })
    changed = True

progress_found = False
for entry in stop_list:
    if isinstance(entry, dict):
        for h in entry.get("hooks", []):
            if isinstance(h, dict) and str(h.get("command", "")).strip() in progress_managed_cmds:
                progress_found = True
                if h.get("type") != "command":
                    h["type"] = "command"
                    changed = True
                if h.get("command") != progress_cmd:
                    h["command"] = progress_cmd
                    changed = True
                if "timeout" not in h:
                    h["timeout"] = 10
                    changed = True

if not progress_found:
    stop_list.append({
        "hooks": [
            {
                "type": "command",
                "command": progress_cmd,
                "timeout": 10,
            }
        ],
    })
    changed = True

if changed:
    target_path = os.path.realpath(hooks_path) if os.path.islink(hooks_path) else hooks_path
    parent_dir = os.path.dirname(target_path)
    os.makedirs(parent_dir, exist_ok=True)
    orig_mode = stat.S_IMODE(os.stat(target_path).st_mode) if os.path.exists(target_path) else 0o600
    fd, tmp_path = tempfile.mkstemp(prefix=".hooks.json.", suffix=".tmp", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, orig_mode)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
PY
}

ensure_codex_agent_env_configured() {
  local config_path="$HOME/.codex/config.toml"
  local common_env="$DOTFILES_ROOT/ai/shared/agent-env-common.sh"
  local editors_env="$DOTFILES_ROOT/ai/shared/agent-env-editors.sh"

  if ! command -v python3 >/dev/null 2>&1; then
    warn "python3 not found; skipping Codex env reconciliation at $config_path"
    return 2
  fi
  if [[ ! -f "$common_env" ]]; then
    return 0
  fi

  python3 - "$config_path" "$common_env" "$editors_env" <<'PY'
import copy, json, os, re, sys

config_path, common_path, editors_path = sys.argv[1], sys.argv[2], sys.argv[3]
export_re = re.compile(r"^export\s+([A-Z0-9_]+)='([^']*)'\s*$")
managed_env = {}
for path in (common_path, editors_path):
    if not os.path.exists(path):
        continue
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            m = export_re.match(line.strip())
            if m:
                key, val = m.group(1), m.group(2)
                if key == "GIT_SSH_COMMAND":
                    continue
                managed_env[key] = val

original = ""
if os.path.exists(config_path):
    with open(config_path, "r", encoding="utf-8", newline="") as f:
        original = f.read()

# Absent or whitespace-only file can be created cleanly without tomllib (supports Python < 3.11 on fresh macOS).
if not original.strip():
    nl = "\r\n" if "\r\n" in original else "\n"
    add_lines = [f"{k} = {json.dumps(v)}{nl}" for k, v in managed_env.items()]
    updated = f"[shell_environment_policy.set]{nl}" + "".join(add_lines)
    os.makedirs(os.path.dirname(config_path), exist_ok=True)
    with open(config_path, "w", encoding="utf-8", newline="") as f:
        f.write(updated)
    sys.exit(0)

try:
    import tomllib
except ImportError:
    sys.stderr.write("[dotfiles] warning: python3 tomllib unavailable (Python < 3.11); skipping Codex config.toml env reconciliation\n")
    sys.exit(2)

try:
    parsed = tomllib.loads(original)
except Exception as exc:
    sys.stderr.write(f"[dotfiles] warning: could not parse {config_path} ({exc}); skipping Codex env reconciliation\n")
    sys.exit(2)

policy = parsed.get("shell_environment_policy")
if policy is not None and not isinstance(policy, dict):
    sys.stderr.write(f"[dotfiles] warning: {config_path} 'shell_environment_policy' is not a table; skipping Codex env reconciliation\n")
    sys.exit(2)
existing_set = policy.get("set") if isinstance(policy, dict) else None
if existing_set is not None and not isinstance(existing_set, dict):
    sys.stderr.write(f"[dotfiles] warning: {config_path} 'shell_environment_policy.set' is not a table; skipping Codex env reconciliation\n")
    sys.exit(2)
existing_set = dict(existing_set) if isinstance(existing_set, dict) else {}

to_update = {k: v for k, v in managed_env.items() if k in existing_set and existing_set[k] != v}
to_add = [(k, v) for k, v in managed_env.items() if k not in existing_set]
if not to_update and not to_add:
    sys.exit(0)

nl = "\r\n" if "\r\n" in original else "\n"

def scan_toml_lines_outside_multiline(raw_lines):
    """Yield (idx, line, in_multiline_delim_at_start) tracking TOML multiline strings."""
    in_ml = None  # '"""' or "'''"
    for idx, line in enumerate(raw_lines):
        yield idx, line, in_ml
        i = 0
        n = len(line)
        in_sq = False
        in_dq = False
        esc = False
        while i < n:
            if in_ml is not None:
                if in_ml == '"""' and line[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if line[i : i + 3] == in_ml:
                    # TOML allows 3..5 consecutive quotes to close a multiline string.
                    qch = in_ml[0]
                    run_end = i + 3
                    while run_end < n and run_end - i < 5 and line[run_end] == qch:
                        run_end += 1
                    in_ml = None
                    i = run_end
                    continue
                i += 1
                continue
            ch = line[i]
            if in_dq:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_dq = False
                i += 1
                continue
            if in_sq:
                if ch == "'":
                    in_sq = False
                i += 1
                continue
            if ch == "#":
                break
            if line[i : i + 3] in ('"""', "'''"):
                in_ml = line[i : i + 3]
                i += 3
                continue
            if ch == '"':
                in_dq = True
            elif ch == "'":
                in_sq = True
            i += 1

def parse_toml_key_assignment(stripped_nl):
    """Parse a top-level single-key assignment line, decoding basic/literal quoted keys."""
    n = len(stripped_nl)
    i = 0
    while i < n and stripped_nl[i] in (" ", "\t"):
        i += 1
    indent = stripped_nl[:i]
    if i >= n or stripped_nl[i] in ("#", "["):
        return None
    if stripped_nl[i] == '"':
        j = i + 1
        esc = False
        while j < n:
            c = stripped_nl[j]
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                break
            j += 1
        if j >= n or stripped_nl[j] != '"':
            return None
        raw_key = stripped_nl[i : j + 1]
        try:
            decoded_key = next(iter(tomllib.loads(f"{raw_key} = 1").keys()))
        except Exception:
            return None
        pos = j + 1
    elif stripped_nl[i] == "'":
        j = stripped_nl.find("'", i + 1)
        if j < 0:
            return None
        raw_key = stripped_nl[i : j + 1]
        decoded_key = stripped_nl[i + 1 : j]
        pos = j + 1
    else:
        j = i
        while j < n and (stripped_nl[j].isalnum() or stripped_nl[j] in ("_", "-")):
            j += 1
        if j == i:
            return None
        raw_key = stripped_nl[i:j]
        decoded_key = raw_key
        pos = j
    while pos < n and stripped_nl[pos] in (" ", "\t"):
        pos += 1
    if pos >= n or stripped_nl[pos] != "=":
        return None
    pos += 1
    while pos < n and stripped_nl[pos] in (" ", "\t"):
        pos += 1
    return indent, raw_key, decoded_key, pos

def extract_trailing_toml_comment(line_no_nl, start_pos, start_in_ml):
    """Return any trailing `# ...` comment (with one leading space) after the value on `line_no_nl`."""
    in_ml = start_in_ml
    in_dq = False
    in_sq = False
    esc = False
    i = start_pos
    n = len(line_no_nl)
    while i < n:
        if in_ml is not None:
            if in_ml == '"""' and line_no_nl[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if line_no_nl[i : i + 3] == in_ml:
                qch = in_ml[0]
                run_end = i + 3
                while run_end < n and run_end - i < 5 and line_no_nl[run_end] == qch:
                    run_end += 1
                in_ml = None
                i = run_end
                continue
            i += 1
            continue
        ch = line_no_nl[i]
        if in_dq:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_dq = False
            i += 1
            continue
        if in_sq:
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if ch == "#":
            return " " + line_no_nl[i:]
        if line_no_nl[i : i + 3] in ('"""', "'''"):
            in_ml = line_no_nl[i : i + 3]
            i += 3
            continue
        if ch == '"':
            in_dq = True
        elif ch == "'":
            in_sq = True
        i += 1
    return ""

section_re = re.compile(r"^\s*\[shell_environment_policy\.set\]\s*(?:#.*)?$")
any_table_re = re.compile(r"^\s*\[")

raw_lines = original.splitlines(keepends=True)
line_states = list(scan_toml_lines_outside_multiline(raw_lines))
header_idx = None
section_end = None
for idx, line, in_ml in line_states:
    if in_ml is not None:
        continue
    stripped_nl = line.rstrip("\r\n")
    if header_idx is None:
        if section_re.match(stripped_nl):
            header_idx = idx
    else:
        if any_table_re.match(stripped_nl):
            section_end = idx
            break

if header_idx is not None:
    if section_end is None:
        section_end = len(raw_lines)
    new_lines = []
    updated_keys = set()
    new_lines.extend(raw_lines[: header_idx + 1])
    idx = header_idx + 1
    while idx < section_end:
        _i, cur_line, in_ml = line_states[idx]
        if in_ml is not None:
            new_lines.append(cur_line)
            idx += 1
            continue
        stripped_nl = cur_line.rstrip("\r\n")
        line_nl = cur_line[len(stripped_nl):] or nl
        parsed_key = parse_toml_key_assignment(stripped_nl)
        k = parsed_key[2] if parsed_key else None
        if parsed_key and k in to_update:
            indent, _raw_key, _decoded, val_start = parsed_key
            # Consume full value span when line `idx` opens a multiline string.
            end_idx = idx
            while end_idx + 1 < section_end and line_states[end_idx + 1][2] is not None:
                end_idx += 1
            end_stripped = raw_lines[end_idx].rstrip("\r\n")
            end_nl = raw_lines[end_idx][len(end_stripped):] or line_nl
            comment_suffix = extract_trailing_toml_comment(
                end_stripped,
                val_start if end_idx == idx else 0,
                None if end_idx == idx else line_states[end_idx][2],
            )
            new_lines.append(f"{indent}{k} = {json.dumps(to_update[k])}{comment_suffix}{end_nl}")
            updated_keys.add(k)
            idx = end_idx + 1
            continue
        new_lines.append(cur_line)
        idx += 1
    remaining_updates = [(k, v) for k, v in to_update.items() if k not in updated_keys]
    if remaining_updates:
        sys.stderr.write(f"[dotfiles] warning: could not locate inline key(s) {[k for k, _ in remaining_updates]} in {config_path}; skipping Codex env reconciliation\n")
        sys.exit(2)
    add_lines = [f"{k} = {json.dumps(v)}{nl}" for k, v in to_add]
    insert_idx = len(new_lines)
    while insert_idx > header_idx + 1 and new_lines[insert_idx - 1].strip() == "":
        insert_idx -= 1
    if add_lines:
        if insert_idx > 0 and not new_lines[insert_idx - 1].endswith(("\n", "\r")):
            new_lines[insert_idx - 1] += nl
        new_lines = new_lines[:insert_idx] + add_lines + new_lines[insert_idx:]
    new_lines.extend(raw_lines[section_end:])
    updated = "".join(new_lines)
else:
    if to_update:
        sys.stderr.write(f"[dotfiles] warning: [shell_environment_policy.set] defined via inline table in {config_path}; skipping Codex env reconciliation\n")
        sys.exit(2)
    add_lines = [f"{k} = {json.dumps(v)}{nl}" for k, v in to_add]
    prefix = original
    if prefix and not prefix.endswith(("\n", "\r")):
        prefix += nl
    if prefix and not prefix.endswith(nl + nl):
        prefix += nl
    updated = prefix + f"[shell_environment_policy.set]{nl}" + "".join(add_lines)

# Semantic verification: new TOML must parse cleanly and change ONLY shell_environment_policy.set managed keys.
try:
    new_parsed = tomllib.loads(updated)
except Exception as exc:
    sys.stderr.write(f"[dotfiles] warning: refusing to write invalid TOML to {config_path} ({exc})\n")
    sys.exit(2)

expected_parsed = copy.deepcopy(parsed)
expected_policy = expected_parsed.setdefault("shell_environment_policy", {})
expected_set = expected_policy.setdefault("set", {})
for k, v in managed_env.items():
    expected_set[k] = v

if new_parsed != expected_parsed:
    sys.stderr.write(f"[dotfiles] warning: semantic TOML verification failed for {config_path}; refusing to write\n")
    sys.exit(2)

os.makedirs(os.path.dirname(config_path), exist_ok=True)
with open(config_path, "w", encoding="utf-8", newline="") as f:
    f.write(updated)
PY
}

install_ai_links() {
  local config_home="${XDG_CONFIG_HOME:-$HOME/.config}"
  local name
  local instructions
  local reconcile_status=0
  local claude_ok=0
  local codex_ok=0
  local gemini_ok=0

  for name in claude codex grok gemini; do
    if ! ensure_ai_directory "$name"; then
      reconcile_status=1
      continue
    fi
    case "$name" in
      claude) claude_ok=1; instructions=CLAUDE.md ;;
      codex) codex_ok=1; instructions=AGENTS.md ;;
      gemini) gemini_ok=1; instructions=GEMINI.md ;;
      *) instructions=AGENTS.md ;;
    esac
    ensure_symlink "$DOTFILES_ROOT/ai/shared/AGENTS.md" "$HOME/.$name/$instructions" || reconcile_status=1
  done
  ensure_symlink "$DOTFILES_ROOT/ai/shared/cua-driver-prefs.md" "$config_home/ai/cua-driver-prefs.md" || reconcile_status=1

  if [[ "$claude_ok" -eq 1 ]]; then
    if ensure_symlink "$DOTFILES_ROOT/ai/hooks/pre-tool-guard.sh" "$HOME/.claude/hooks/pre-tool-guard.sh" \
      && ensure_symlink "$DOTFILES_ROOT/ai/hooks/t3-progress-title-sync.sh" "$HOME/.claude/hooks/t3-progress-title-sync.sh"; then
      ensure_claude_settings_reconciled "$HOME/.claude" || reconcile_status=1
    else
      reconcile_status=1
    fi
  fi

  if [[ -d "$HOME/.claude-gamma" ]]; then
    if [[ "$claude_ok" -eq 0 && "$HOME/.claude-gamma" -ef "$HOME/.claude" ]]; then
      reconcile_status=1
    elif ensure_symlink "$DOTFILES_ROOT/ai/hooks/pre-tool-guard.sh" "$HOME/.claude-gamma/hooks/pre-tool-guard.sh" \
      && ensure_symlink "$DOTFILES_ROOT/ai/hooks/t3-progress-title-sync.sh" "$HOME/.claude-gamma/hooks/t3-progress-title-sync.sh"; then
      ensure_claude_settings_reconciled "$HOME/.claude-gamma" || reconcile_status=1
    else
      reconcile_status=1
    fi
  fi

  if [[ "$gemini_ok" -eq 1 ]]; then
    if ensure_symlink "$DOTFILES_ROOT/ai/hooks/pre-tool-guard.sh" "$HOME/.gemini/hooks/pre-tool-guard.sh" \
      && ensure_symlink "$DOTFILES_ROOT/ai/hooks/t3-progress-title-sync.sh" "$HOME/.gemini/hooks/t3-progress-title-sync.sh"; then
      ensure_gemini_pre_tool_guard_registered || reconcile_status=1
      ensure_antigravity_pre_tool_guard_registered || reconcile_status=1
      ensure_t3_antigravity_progress_sync_registered || reconcile_status=1
    else
      reconcile_status=1
    fi
  fi

  if [[ "$codex_ok" -eq 1 ]]; then
    if ensure_symlink "$DOTFILES_ROOT/ai/hooks/pre-tool-guard.sh" "$HOME/.codex/hooks/pre-tool-guard.sh" \
      && ensure_symlink "$DOTFILES_ROOT/ai/hooks/t3-progress-title-sync.sh" "$HOME/.codex/hooks/t3-progress-title-sync.sh"; then
      ensure_codex_pre_tool_guard_registered || reconcile_status=1
    else
      reconcile_status=1
    fi
    ensure_codex_agent_env_configured || reconcile_status=1
  fi
  return "$reconcile_status"
}

install_dotfiles() {
  local template
  local config_home="${XDG_CONFIG_HOME:-$HOME/.config}"
  local -a templates
  local status=0

  templates=(
    ackrc gemrc gitconfig gitignore_global railsrc zlogin zpreztorc zprofile
    zshenv zshrc
  )

  for name in "${templates[@]}"; do
    template="$DOTFILES_ROOT/templates/$name"
    ensure_symlink "$template" "$HOME/.$name" || status=1
  done

  ensure_private_directory "$HOME/.ssh" || status=1
  ensure_private_directory "$HOME/.gnupg" || status=1
  ensure_symlink "$DOTFILES_ROOT/templates/ssh/config" "$HOME/.ssh/config" || status=1
  ensure_symlink "$DOTFILES_ROOT/templates/gnupg/gpg-agent.conf" "$HOME/.gnupg/gpg-agent.conf" || status=1
  ensure_symlink "$DOTFILES_ROOT/config/nvim" "$config_home/nvim" || status=1
  install_ai_links || status=1

  copy_if_missing "$DOTFILES_ROOT/zsh/custom.example" "$HOME/.zsh_custom" || status=1
  if [[ ! -e "$HOME/.zsh_pre_custom" && ! -L "$HOME/.zsh_pre_custom" ]]; then
    if touch "$HOME/.zsh_pre_custom"; then
      log "Created $HOME/.zsh_pre_custom"
    else
      status=1
    fi
  fi
  return "$status"
}
