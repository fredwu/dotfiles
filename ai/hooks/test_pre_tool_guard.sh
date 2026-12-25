#!/usr/bin/env bash
set -euo pipefail

HOOK="$(cd "$(dirname "$0")" && pwd)/pre-tool-guard.sh"
TMPDIR_BASE="$(mktemp -d)"
trap 'rm -rf "$TMPDIR_BASE"' EXIT

# Create synthetic repos:
# - repo_a: strict guardrails (deny, ask, allowlist, require_wrapper)
# - repo_b: unguarded git repo (no .claude/guardrails.json)
# - repo_bad_json: malformed JSON
# - repo_bad_schema: valid JSON but bad rule schema / regex / string allow_if_regex
REPO_A="$TMPDIR_BASE/repo_a"
REPO_B="$TMPDIR_BASE/repo_b"
REPO_BAD="$TMPDIR_BASE/repo_bad"
mkdir -p "$REPO_A/.git" "$REPO_A/.claude" "$REPO_B/.git" "$REPO_BAD/.git" "$REPO_BAD/.claude"

cat >"$REPO_A/.claude/guardrails.json" <<'JSON'
{
  "rules": [
    {
      "id": "no-ecto-drop",
      "decision": "deny",
      "cmd_regex": "(^|\\s)mix\\s+(do\\s+)?([^;|&]*[\\s,+])?ecto\\.(drop|reset)(\\s|$)",
      "reason": "Never drop or reset the dev database.",
      "instead": "mise exec -- mix drop_test_db"
    },
    {
      "id": "no-raw-pg-dump",
      "decision": "deny",
      "cmd_regex": "(^|\\s)(pg_dump|pg_restore)(\\s|$)",
      "allow_if_regex": ["^docker\\s+compose\\s+exec\\s+-T\\s+db\\s+pg_dump\\b"],
      "reason": "Use the backup Mix task instead of raw pg_dump/pg_restore."
    },
    {
      "id": "require-mise",
      "decision": "deny",
      "require_wrapper": {
        "wrapper": "mise",
        "commands": ["mix", "iex"]
      },
      "reason": "Run Elixir commands through mise exec --."
    },
    {
      "id": "ask-restore",
      "decision": "ask",
      "cmd_regex": "(^|\\s)mix\\s+(do\\s+)?([^;|&]*[\\s,+])?hourbun\\.restore(\\s|$)",
      "reason": "Restore replaces the dev database and requires explicit user approval."
    },
    {
      "id": "ask-fly",
      "decision": "ask",
      "cmd_regex": "(^|\\s)(fly|flyctl)\\s+([^;|&]*\\s)?(deploy|secrets|ssh|postgres|pg|proxy)(\\s|$)",
      "reason": "Fly production command requires explicit user approval."
    },
    {
      "id": "no-az-delete",
      "decision": "deny",
      "cmd_regex": "^az\\s+group\\s+delete\\b",
      "reason": "Never delete Azure resource groups."
    },
    {
      "id": "no-azure-staging-reset",
      "decision": "deny",
      "cmd_regex": "^(\\./)?scripts/azure-staging\\s+reset-demo\\b",
      "reason": "Never reset the staging demo environment without approval."
    },
    {
      "id": "ask-azure-staging",
      "decision": "ask",
      "cmd_regex": "(^|\\s)(\\./)?scripts/azure-staging\\b",
      "allow_if_regex": ["^(\\./)?scripts/azure-staging\\s+(deploy|status)\\b"],
      "reason": "Staging script mutations require approval."
    }
  ]
}
JSON

printf '{bad json' >"$REPO_BAD/.claude/guardrails.json"

python3 - "$HOOK" "$REPO_A" "$REPO_B" "$REPO_BAD" "$TMPDIR_BASE" <<'PY'
import json
import os
import subprocess
import sys
import time

hook, repo_a, repo_b, repo_bad, tmp_base = sys.argv[1:6]
passed = 0
failed = 0

def run_hook(payload, env_extra=None, cli_args=None, protocol="claude"):
    # Clean ambient Claude/T3/Paseo/Orca and agent-editor env so tests control interactivity deterministically
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CLAUDE_")
        and not k.startswith("PRE_TOOL_GUARD_")
        and not k.startswith("PASEO_")
        and not k.startswith("ORCA_")
        and k not in ("GIT_EDITOR", "VISUAL", "EDITOR", "TERM")
    }
    if env_extra:
        env.update(env_extra)
    t0 = time.perf_counter()
    proc = subprocess.run(
        [hook, *(cli_args or [])],
        input=payload if isinstance(payload, str) else json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    out = proc.stdout.strip()
    decision = "allow"
    reason = ""
    if out:
        parsed = json.loads(out)
        if protocol == "antigravity":
            # Antigravity parses stdout with strict protojson; pass-through must stay silent
            # (never emit {"decision":"allow"}, which would bypass user permission prompts).
            assert set(parsed.keys()) <= {"decision", "reason"}, f"unexpected Antigravity keys: {parsed}"
            assert parsed["decision"] != "allow", f"Antigravity pass-through must not auto-approve: {parsed}"
            decision = parsed["decision"]
            reason = parsed.get("reason", "")
        elif protocol == "gemini":
            decision = parsed["decision"]
            reason = parsed.get("reason", "")
        else:
            hso = parsed["hookSpecificOutput"]
            decision = hso["permissionDecision"]
            reason = hso.get("permissionDecisionReason", "")
    return proc.returncode, decision, reason, elapsed_ms, proc.stderr

def check(name, expected_decision, payload, env_extra=None, reason_substr=None, cli_args=None, protocol="claude"):
    global passed, failed
    rc, decision, reason, ms, stderr = run_hook(payload, env_extra, cli_args=cli_args, protocol=protocol)
    ok = rc == 0 and decision == expected_decision
    if ok and reason_substr:
        ok = reason_substr in reason
    if ok:
        passed += 1
    else:
        failed += 1
        print(f"FAIL [{name}]: expected={expected_decision!r} got={decision!r} rc={rc} reason={reason!r} stderr={stderr!r}")
    return ms

INTERACTIVE_CLI = {"CLAUDE_CODE_ENTRYPOINT": "cli"}

def mk(cmd, cwd=repo_a, mode="default", extra=None):
    d = {
        "tool_name": "Bash",
        "cwd": cwd,
        "permission_mode": mode,
        "tool_input": {"command": cmd},
    }
    if extra:
        d.update(extra)
    return d

# 1. Basic deny / allow / wrapper / mix do
check("deny ecto.drop", "deny", mk("mise exec -- mix ecto.drop"), INTERACTIVE_CLI)
check("deny ecto.reset", "deny", mk("mise exec -- mix ecto.reset"), INTERACTIVE_CLI)
check("deny mix do ecto.drop", "deny", mk("mise exec -- mix do compile + ecto.drop"), INTERACTIVE_CLI)
check("deny unprefixed mix", "deny", mk("mix test"), INTERACTIVE_CLI, "require-mise")
check("deny timeout unprefixed mix", "deny", mk("timeout 60 mix test"), INTERACTIVE_CLI, "require-mise")
check("deny brace group unprefixed mix", "deny", mk("{ mix test; }"), INTERACTIVE_CLI, "require-mise")
check("allow mise wrapped mix", "allow", mk("mise exec -- mix test"), INTERACTIVE_CLI)
check("allow env var + mise", "allow", mk("PW_BROWSER=firefox mise exec -- mix test.browser"), INTERACTIVE_CLI)
check("allow mise exec bash -c mix test", "allow", mk("mise exec -- bash -c 'mix test'"), INTERACTIVE_CLI)
check("allow command -v mix", "allow", mk("command -v mix"), INTERACTIVE_CLI)
check("allow unguarded repo", "allow", mk("mix ecto.reset", cwd=repo_b), INTERACTIVE_CLI)

# 2. Wrappers, continuations, nested shells, exec-capable utilities
check("deny bash -c ecto.drop", "deny", mk("bash -c 'mise exec -- mix ecto.drop'"), INTERACTIVE_CLI)
check("deny nohup unprefixed mix", "deny", mk("nohup mix setup"), INTERACTIVE_CLI)
check("deny env -S mix ecto.drop", "deny", mk("env -S 'mise exec -- mix ecto.drop'"), INTERACTIVE_CLI)
check("deny eval ecto.reset", "deny", mk("eval 'mise exec -- mix ecto.reset'"), INTERACTIVE_CLI)
check("deny backslash-newline continuation", "deny", mk("mix \\\ntest"), INTERACTIVE_CLI)
check("deny find -exec ecto.reset", "deny", mk("find . -exec mise exec -- mix ecto.reset \\;"), INTERACTIVE_CLI)
check("deny awk system()", "deny", mk("awk 'BEGIN{system(\"mise exec -- mix ecto.drop\")}'"), INTERACTIVE_CLI)
check("deny pipe into sh", "deny", mk("echo 'mise exec -- mix ecto.drop' | sh"), INTERACTIVE_CLI)
check("deny bash heredoc", "deny", mk("bash <<'EOF'\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny quoted <<EOF does not hide next line", "deny", mk("echo \"<<EOF\"\nmix test"), INTERACTIVE_CLI)
check("deny here-string <<< does not hide next line", "deny", mk("grep foo <<<bar\nmise exec -- mix ecto.drop"), INTERACTIVE_CLI)
check("deny unterminated heredoc fails closed", "deny", mk("cat <<'EOF'\nnever closed"), INTERACTIVE_CLI)
check("deny cd + bash heredoc uses active cwd", "deny", mk(f"cd {repo_a} && bash <<'EOF'\nmise exec -- mix ecto.drop\nEOF", cwd=repo_b), INTERACTIVE_CLI)
check("deny newline cd + bash -s heredoc uses active cwd", "deny", mk(f"cd {repo_a}\nbash -s <<'EOF'\nmise exec -- mix ecto.drop\nEOF", cwd=repo_b), INTERACTIVE_CLI)
check("deny brace group cd propagates out", "deny", mk(f"{{ cd {repo_a}; }}; mix test", cwd=repo_b), INTERACTIVE_CLI)
check("deny tmux send-keys sequential cd propagates", "deny", mk(f"tmux send-keys -t dev 'cd {repo_a}' Enter 'mix test' Enter", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_TMUX_PANE_PATH": repo_b})

# 3. Shell scope, cd, pushd, popd, conditional chains, mise -C, direnv exec
check("deny cross-repo cd into repo_a", "deny", mk(f"cd {repo_a} && mise exec -- mix ecto.drop", cwd=repo_b), INTERACTIVE_CLI)
check("deny cross-repo pushd into repo_a", "deny", mk(f"pushd {repo_a} && mise exec -- mix ecto.drop", cwd=repo_b), INTERACTIVE_CLI)
check("deny dynamic cd $UNKNOWN", "deny", mk("cd \"$UNKNOWN_DIR\" && mix test", cwd=repo_b), INTERACTIVE_CLI)
check("deny dynamic cd $UNKNOWN even for read-only git status (no read-only exemption)", "deny", mk("cd \"$UNKNOWN_DIR\" && git status", cwd=repo_b), INTERACTIVE_CLI)
check("deny popd unknown cwd", "deny", mk("popd && mix test", cwd=repo_b), INTERACTIVE_CLI)
check("deny popd empty stack even for ls (no read-only exemption)", "deny", mk("popd && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny cd - unknown cwd", "deny", mk("cd - && mix test", cwd=repo_a), INTERACTIVE_CLI)
check("deny subshell cd does not leak out", "deny", mk(f"(cd {repo_b}) ; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("deny skipped conditional cd still enforces original repo", "deny", mk(f"false && cd {repo_b}; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("deny mise -C repo_a exec mix ecto.drop", "deny", mk(f"mise -C {repo_a} exec -- mix ecto.drop", cwd=repo_b), INTERACTIVE_CLI)
check("deny direnv exec repo_b does not escape repo_a cwd", "deny", mk(f"direnv exec {repo_b} mix test", cwd=repo_a), INTERACTIVE_CLI)

# 3b. Sound shell-local dir variables, cd -, pushd/popd stacks, and fail-closed zsh soundness regressions
# Positive: literal shell-local var assignments, chained expansions, cd -, and distinct pushd/popd stacks
check("allow literal shell var cd into repo_b", "allow", mk(f'S="{repo_b}"; cd "$S" && git status', cwd="/tmp"), INTERACTIVE_CLI)
check("allow literal shell var && cd into repo_b", "allow", mk(f'S={repo_b} && cd "$S" && git status', cwd="/tmp"), INTERACTIVE_CLI)
check("allow chained shell var expansion cd", "allow", mk(f'BASE="{tmp_base}"; SUB="$BASE/repo_b"; cd "${{SUB}}" && git status', cwd="/tmp"), INTERACTIVE_CLI)
check("allow unquoted simple shell var cd", "allow", mk(f"S={repo_b}; cd $S && git status", cwd="/tmp"), INTERACTIVE_CLI)
check("allow shell var cd into repo_a with mise wrapper", "allow", mk(f'S="{repo_a}"; cd "$S" && mise exec -- mix test', cwd=repo_b), INTERACTIVE_CLI)
check("allow exported shell var into bash -c", "allow", mk(f'export S="{repo_b}"; bash -c \'cd "$S" && git status\'', cwd="/tmp"), INTERACTIVE_CLI)
check("allow shell var with env -C and mise -C", "allow", mk(f'S="{repo_b}"; env -C "$S" ls && mise -C "$S" exec -- echo ok', cwd="/tmp"), INTERACTIVE_CLI)
check("allow cd into repo_a then cd - back to repo_b", "allow", mk(f"cd {repo_a} && git status && cd - && mix test", cwd=repo_b), INTERACTIVE_CLI)
check("allow cd into repo_a then cd $OLDPWD back to repo_b", "allow", mk(f'cd {repo_a} && git status && cd "$OLDPWD" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("allow pushd into repo_a then popd back to repo_b", "allow", mk(f"pushd {repo_a} && git status && popd && mix test", cwd=repo_b), INTERACTIVE_CLI)
check("allow nested distinct pushd/popd stack", "allow", mk(f"pushd /tmp && pushd {repo_a} && git status && popd && popd && mix test", cwd=repo_b), INTERACTIVE_CLI)

# Negative cross-repo enforcement via shell-local vars, cd -, pushd/popd, eval, and wrappers
check("deny shell var cd into repo_a unprefixed mix", "deny", mk(f'S="{repo_a}"; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny shell var cd into repo_a ecto.drop", "deny", mk(f'S="{repo_a}"; cd "$S" && mise exec -- mix ecto.drop', cwd=repo_b), INTERACTIVE_CLI, "[no-ecto-drop]")
check("deny cd /tmp then cd - back into repo_a", "deny", mk("cd /tmp && git status && cd - && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("deny pushd /tmp then popd back into repo_a", "deny", mk("pushd /tmp && git status && popd && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("deny shell var env -C into repo_a", "deny", mk(f'S="{repo_a}"; env -C "$S" mix test', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny shell var mise -C into repo_a ecto.drop", "deny", mk(f'S="{repo_a}"; mise -C "$S" exec -- mix ecto.drop', cwd=repo_b), INTERACTIVE_CLI, "[no-ecto-drop]")
check("deny single-quoted cd '$S' does not escape repo_a", "deny", mk("S=/tmp; cd '$S' && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("deny single-quoted env -C '$S' does not escape repo_a", "deny", mk("S=/tmp; env -C '$S' mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("deny exported shell var bash -c into repo_a", "deny", mk(f'export S="{repo_a}"; bash -c \'cd "$S" && mix test\'', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny unexported shell var inside bash -c fails closed", "deny", mk(f'S="{repo_b}"; bash -c \'cd "$S" && ls\'', cwd="/tmp"), INTERACTIVE_CLI)
check("deny eval cd into repo_a propagates to parent", "deny", mk(f"eval 'cd {repo_a}'; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny eval var mutation into repo_a propagates to parent", "deny", mk(f'S=/tmp; eval \'S="{repo_a}"\'; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")

# Zsh last-pipeline-stage parent shell mutations (fail closed / union both Bash and Zsh semantics)
check("deny zsh last-pipe cd into repo_a", "deny", mk(f"echo hi | cd {repo_a}; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny zsh last-pipe brace group cd into repo_a", "deny", mk(f"echo hi | {{ cd {repo_a}; }}; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny zsh last-pipe var assignment invalidates var", "deny", mk(f'S=/tmp; echo hi | S="{repo_a}"; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("deny zsh last-pipe read S invalidates var", "deny", mk(f'S=/tmp; echo "{repo_a}" | read S; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("deny zsh last-pipe popd back into repo_a", "deny", mk("pushd /tmp; echo hi | popd; mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("deny bash last-pipe popd stays in repo_a", "deny", mk(f"pushd {repo_a}; echo hi | popd; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")

# AUTO_PUSHD, PUSHD_IGNORE_DUPS, PUSHD_TO_HOME, unmodeled flags/indices, and empty popd
check("deny AUTO_PUSHD cd followed by popd", "deny", mk(f"cd {repo_a} && popd && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny AUTO_PUSHD pushd + cd + popd ambiguity", "deny", mk(f"pushd {repo_a} && cd /tmp && popd && mix test", cwd=repo_b), INTERACTIVE_CLI)
check("deny PUSHD_IGNORE_DUPS duplicate pushd + popd", "deny", mk(f"pushd {repo_a} && pushd /tmp && pushd {repo_a} && popd && mix test", cwd=repo_b), INTERACTIVE_CLI)
check("deny PUSHD_IGNORE_DUPS self-duplicate pushd + popd", "deny", mk("pushd /tmp && pushd /tmp && popd && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny bare pushd without >=2 stack entries", "deny", mk("pushd && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny bare pushd from repo_a swaps back to repo_a under Bash", "deny", mk("pushd /tmp && pushd && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("deny bare pushd + popd ambiguity under PUSHD_TO_HOME", "deny", mk("pushd /tmp && pushd && popd && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny unmodeled popd +1", "deny", mk("pushd /tmp && popd +1 && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny unmodeled popd -n", "deny", mk("pushd /tmp && popd -n && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny unmodeled pushd -n", "deny", mk("pushd -n /tmp && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny unmodeled pushd +1", "deny", mk("pushd /tmp && pushd +1 && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny unmodeled pushd -", "deny", mk("pushd /tmp && pushd - && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny unmodeled cd +1 stack index", "deny", mk("cd +1 && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny unmodeled cd -1 stack index", "deny", mk("cd -1 && ls", cwd=repo_b), INTERACTIVE_CLI)
check("deny zsh 2-arg cd old new", "deny", mk("cd repo_b repo_a && mix test", cwd=repo_b), INTERACTIVE_CLI)
check("deny zsh ~- tilde OLDPWD form", "deny", mk("cd ~- && ls", cwd=repo_a), INTERACTIVE_CLI)
check("deny zsh ~1 tilde dir-stack form", "deny", mk("cd ~1 && ls", cwd=repo_a), INTERACTIVE_CLI)

# Never read OLDPWD from hook os.environ
check("deny cd - ignores hook env OLDPWD", "deny", mk("cd - && mix test", cwd=repo_a), {**INTERACTIVE_CLI, "OLDPWD": repo_b})
check("deny cd $OLDPWD ignores hook env OLDPWD", "deny", mk('cd "$OLDPWD" && mix test', cwd=repo_a), {**INTERACTIVE_CLI, "OLDPWD": repo_b})
check("deny var=$OLDPWD ignores hook env OLDPWD", "deny", mk('S="$OLDPWD"; cd "$S" && mix test', cwd=repo_a), {**INTERACTIVE_CLI, "OLDPWD": repo_b})
check("deny env -C $OLDPWD ignores hook env OLDPWD", "deny", mk('env -C "$OLDPWD" mix test', cwd=repo_a), {**INTERACTIVE_CLI, "OLDPWD": repo_b})

# Subshell isolation for vars, OLDPWD, and dir stack
check("deny subshell var override does not leak out", "deny", mk(f'S="{repo_a}"; (S=/tmp); cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny subshell var assignment does not leak out", "deny", mk('(S=/tmp; cd "$S"); cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny subshell cd does not clobber parent OLDPWD", "deny", mk(f"cd /tmp; (cd {repo_b}); cd - && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("deny subshell popd does not pop parent dir stack", "deny", mk("pushd /tmp; (popd); popd && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")

# Conditional, dynamic, unset, append, and loop invalidation
check("deny conditional && var reassignment", "deny", mk(f'S=/tmp; false && S="{repo_a}"; cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny conditional && first var assignment", "deny", mk('false && S=/tmp; cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny conditional || then && var assignment", "deny", mk(f'S=/tmp; true || S="{repo_a}" && cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny if-then var reassignment", "deny", mk(f'S=/tmp; if true; then S="{repo_a}"; fi; cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny if-then var without else", "deny", mk('if true; then S=/tmp; fi; cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny if-else differing var values", "deny", mk(f'if true; then S=/tmp; else S="{repo_b}"; fi; cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny if-else brace group cd into repo_a", "deny", mk(f"if true; then {{ cd {repo_a}; }}; else {{ cd /tmp; }}; fi; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny dynamic command-subst var assignment", "deny", mk('S=$(pwd); cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny unset var invalidation", "deny", mk('S=/tmp; unset S; cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny += append var invalidation", "deny", mk('S=/tmp; S+=/sub; cd "$S" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny for-loop var invalidation", "deny", mk(f'S=/tmp; for S in /tmp "{repo_a}"; do cd "$S" && mix test; done', cwd=repo_b), INTERACTIVE_CLI)
check("deny loop-body var reassignment invalidation", "deny", mk(f'S=/tmp; for i in 1 2; do cd "$S" && mix test; S="{repo_a}"; done', cwd=repo_b), INTERACTIVE_CLI)
check("deny unquoted shell var containing whitespace", "deny", mk('S="/tmp/a /tmp/b"; cd $S && ls', cwd=repo_b), INTERACTIVE_CLI)

# 3c. Round 1 review soundness & policy-matching regressions
home_env = {**INTERACTIVE_CLI, "HOME": tmp_base}
# A1: Tilde expansion in variable assignments (`;`, `&&`, `export`, `mise -C`, `env -C`, `bash -c`, quoted literal, `~user`)
check("allow tilde assign ; cd into repo_b", "allow", mk('S=~/repo_b; cd "$S" && git status', cwd="/tmp"), home_env)
check("allow tilde assign && cd into repo_b", "allow", mk('S=~/repo_b && cd "$S" && git status', cwd="/tmp"), home_env)
check("allow export tilde assign into bash -c repo_b", "allow", mk('export S=~/repo_b; bash -c \'cd "$S" && git status\'', cwd="/tmp"), home_env)
check("allow tilde assign with mise -C and env -C repo_b", "allow", mk('S=~/repo_b; env -C "$S" ls && mise -C "$S" exec -- echo ok', cwd="/tmp"), home_env)
check("allow quoted tilde assign stays literal (not expanded to repo_a)", "allow", mk('S="~/repo_a"; cd "$S" && mix test', cwd=repo_b), home_env)
check("allow single-quoted tilde assign stays literal", "allow", mk("S='~/repo_a'; cd \"$S\" && mix test", cwd=repo_b), home_env)
check("deny tilde assign ; cd into repo_a ecto.drop", "deny", mk('S=~/repo_a; cd "$S" && mise exec -- mix ecto.drop', cwd=repo_b), home_env, "[no-ecto-drop]")
check("deny tilde assign && cd into repo_a mix test", "deny", mk('S=~/repo_a && cd "$S" && mix test', cwd=repo_b), home_env, "[require-mise]")
check("deny export tilde assign bash -c into repo_a", "deny", mk('export S=~/repo_a; bash -c \'cd "$S" && mix test\'', cwd=repo_b), home_env, "[require-mise]")
check("deny prefix tilde assign bash -c into repo_a", "deny", mk('S=~/repo_a bash -c \'cd "$S" && mix test\'', cwd=repo_b), home_env, "[require-mise]")
check("deny tilde assign mise -C into repo_a ecto.drop", "deny", mk('S=~/repo_a; mise -C "$S" exec -- mix ecto.drop', cwd=repo_b), home_env, "[no-ecto-drop]")
check("deny tilde assign env -C into repo_a mix test", "deny", mk('S=~/repo_a; env -C "$S" mix test', cwd=repo_b), home_env, "[require-mise]")
check("deny ~user tilde assign fails closed", "deny", mk('S=~nobody/repo_a; cd "$S" && ls', cwd=repo_b), home_env)
check("deny prefix ~user tilde assign bash -c fails closed", "deny", mk('S=~nobody/repo_a bash -c \'cd "$S" && ls\'', cwd=repo_b), home_env)

# A2: Case-pattern parser must not discard `S=$(pwd)` outside `case` (or inside a case arm body)
check("deny S=/tmp; S=$(pwd) outside case invalidates S", "deny", mk('S=/tmp; S=$(pwd); cd "$S" && mix test', cwd=repo_a), INTERACTIVE_CLI)
check("deny S=/tmp; S=$(pwd) inside case arm invalidates S", "deny", mk('case x in a) S=/tmp; S=$(pwd); cd "$S" && mix test;; esac', cwd=repo_a), INTERACTIVE_CLI)

# A3: Conditional merging preserves every reachable short-circuit exit state across && and || chains
check("deny intermediate && short-circuit var assignment", "deny", mk(f'S=/tmp; true && S="{repo_a}" && false && S=/tmp; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("deny intermediate && short-circuit cd into repo_a", "deny", mk(f"cd /tmp; true && cd {repo_a} && false && cd /tmp; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny intermediate || short-circuit var assignment", "deny", mk(f'S=/tmp; false || S="{repo_a}" || true || S=/tmp; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)

# A4: Loops that mutate working directory run bounded fixed-point over entry cwd states
check("deny loop 2nd iteration runs guarded command after body cd", "deny", mk(f"for i in 1 2; do mix test; cd {repo_a}; done", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny while loop 2nd iteration runs guarded command after body cd", "deny", mk(f"while test -f /tmp/x; do mix test; cd {repo_a}; done", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny diverging relative cd inside loop fails closed", "deny", mk("for i in 1 2; do cd sub; done", cwd=repo_b), INTERACTIVE_CLI)
check("allow convergent loop cd with harmless command", "allow", mk(f"for i in 1 2; do git status; cd {repo_a}; done", cwd=repo_b), INTERACTIVE_CLI)

# A5: `read` option parsing (`-s`, `-rs`, `-k`, `-p`)
check("deny zsh last-pipe read -s S invalidates var", "deny", mk(f'S=/tmp; echo "{repo_a}" | read -s S; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("deny zsh last-pipe read -rs S invalidates var", "deny", mk(f'S=/tmp; echo "{repo_a}" | read -rs S; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("deny zsh last-pipe read -k S invalidates var", "deny", mk(f'S=/tmp; echo "{repo_a}" | read -k S; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("deny zsh last-pipe read -p S invalidates var", "deny", mk(f'S=/tmp; echo "{repo_a}" | read -p S; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)

# A6: Expanded `-`, `cd -- -`, positional `dirs` stack replacement, and `dirs -c`
check("deny expanded X=-; cd $X with unknown OLDPWD", "deny", mk('X=-; cd "$X" && ls', cwd=repo_b), INTERACTIVE_CLI)
check("deny expanded X=-; cd $X back into repo_a", "deny", mk('cd /tmp && X=- && cd "$X" && mix test', cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("deny cd -- - with unknown OLDPWD", "deny", mk("cd -- - && ls", cwd=repo_a), INTERACTIVE_CLI)
check("deny cd -- - back into repo_a", "deny", mk("cd /tmp && cd -- - && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("deny positional dirs /guarded invalidates stack", "deny", mk(f"pushd /tmp && dirs {repo_a} && popd && mix test", cwd=repo_b), INTERACTIVE_CLI)
check("deny dirs -c clears stack before popd", "deny", mk("pushd /tmp && dirs -c && popd && ls", cwd=repo_b), INTERACTIVE_CLI)
check("allow read-only dirs -v preserves stack", "allow", mk(f"pushd {repo_a} && dirs -v && popd && mix test", cwd=repo_b), INTERACTIVE_CLI)

# A7: Shell function calls & zsh `${NAME::=...}` / `${NAME:=...}`
check("deny shell function f() mutating S invalidates S", "deny", mk(f'f() {{ S="{repo_a}"; }}; S=/tmp; f; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("deny shell function keyword mutating S invalidates S", "deny", mk(f'function f {{ S="{repo_a}"; }}; S=/tmp; f; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("deny shell function changing cwd into repo_a", "deny", mk(f'f() {{ cd "{repo_a}"; }}; f; mix test', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("deny zsh ${S::=...} parameter-expansion assignment invalidates S", "deny", mk(f'S=/tmp; : ${{S::="{repo_a}"}}; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("deny ${S:=...} parameter-expansion assignment invalidates S", "deny", mk(f'S=/tmp; : ${{S:="{repo_a}"}}; cd "$S" && mix test', cwd=repo_b), INTERACTIVE_CLI)

# A8: Policy matching normalization (leading redirections, shell interpreter options, tracked executable vars)
check("deny leading redirection before anchored az rule", "deny", mk("</dev/null az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("deny multiple leading redirections before anchored az rule", "deny", mk("2>/dev/null </dev/null az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("deny leading redirection before require-mise mix", "deny", mk("</dev/null mix test"), INTERACTIVE_CLI, "[require-mise]")
check("deny sh -o errexit before anchored staging script rule", "deny", mk("sh -o errexit scripts/azure-staging reset-demo"), INTERACTIVE_CLI, "[no-azure-staging-reset]")
check("deny bash -o pipefail before anchored staging script rule", "deny", mk("bash -o pipefail ./scripts/azure-staging reset-demo"), INTERACTIVE_CLI, "[no-azure-staging-reset]")
check("deny tracked literal executable var before anchored az rule", "deny", mk('AZ_BIN=az; "$AZ_BIN" group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("deny tracked literal executable var before require-mise mix", "deny", mk('MIX_BIN=mix; "$MIX_BIN" test'), INTERACTIVE_CLI, "[require-mise]")
check("allow leading redirection before allowlisted docker compose pg_dump", "allow", mk("</dev/null docker compose exec -T db pg_dump -U postgres hourbun_dev > /tmp/x"), INTERACTIVE_CLI)

# 3d. Round 2 review soundness & policy-matching regressions
# R2-1: Clustered -o/-O options, redirections before script, and allow_if_regex alignment
check("r2-1: deny bash -euo pipefail scripts/azure-staging reset-demo", "deny", mk("bash -euo pipefail scripts/azure-staging reset-demo"), INTERACTIVE_CLI, "[no-azure-staging-reset]")
check("r2-1: deny bash -eo pipefail scripts/azure-staging reset-demo", "deny", mk("bash -eo pipefail scripts/azure-staging reset-demo"), INTERACTIVE_CLI, "[no-azure-staging-reset]")
check("r2-1: deny bash +o errexit scripts/azure-staging reset-demo", "deny", mk("bash +o errexit scripts/azure-staging reset-demo"), INTERACTIVE_CLI, "[no-azure-staging-reset]")
check("r2-1: deny bash -euoO pipefail extglob scripts/azure-staging reset-demo", "deny", mk("bash -euoO pipefail extglob scripts/azure-staging reset-demo"), INTERACTIVE_CLI, "[no-azure-staging-reset]")
check("r2-1: deny bash </dev/null scripts/azure-staging reset-demo", "deny", mk("bash </dev/null scripts/azure-staging reset-demo"), INTERACTIVE_CLI, "[no-azure-staging-reset]")
check("r2-1: ask bash -euo pipefail scripts/azure-staging destroy", "ask", mk("bash -euo pipefail scripts/azure-staging destroy"), INTERACTIVE_CLI, "[ask-azure-staging]")
check("r2-1: allow bash -o errexit scripts/azure-staging deploy", "allow", mk("bash -o errexit scripts/azure-staging deploy"), INTERACTIVE_CLI)
check("r2-1: allow bash -euo pipefail scripts/azure-staging deploy", "allow", mk("bash -euo pipefail scripts/azure-staging deploy"), INTERACTIVE_CLI)
check("r2-1: allow bash -euo pipefail </dev/null scripts/azure-staging deploy", "allow", mk("bash -euo pipefail </dev/null scripts/azure-staging deploy"), INTERACTIVE_CLI)

# R2-2: Function definition & call soundness
check("r2-2: deny conditional shadowed mix() still evaluates literal mix ecto.drop", "deny", mk("false && mix() { :; }; mix ecto.drop"), INTERACTIVE_CLI, "[no-ecto-drop]")
check("r2-2: deny unset -f mix still evaluates literal mix ecto.drop", "deny", mk("mix() { :; }; unset -f mix; mix ecto.drop"), INTERACTIVE_CLI, "[no-ecto-drop]")
check("r2-2: deny path-qualified /usr/bin/mix does not match function mix()", "deny", mk("mix() { :; }; /usr/bin/mix test"), INTERACTIVE_CLI, "[require-mise]")
check("r2-2: deny path-qualified ./f does not match function f()", "deny", mk("f() { cd /tmp; }; ./f; mix test"), INTERACTIVE_CLI, "[require-mise]")
check("r2-2: deny unset -f f removes cd function", "deny", mk("f() { cd /tmp; }; unset -f f; f; mix test"), INTERACTIVE_CLI, "[require-mise]")
check("r2-2: deny conditional func def keeps original repo_a", "deny", mk("false && f() { cd /tmp; }; f; mix test"), INTERACTIVE_CLI, "[require-mise]")
check("r2-2: deny brace group func def escapes to parent", "deny", mk(f"{{ f() {{ cd {repo_a}; }}; }}; f; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r2-2: deny eval func def escapes to parent", "deny", mk(f"eval 'f() {{ cd {repo_a}; }}'; f; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r2-2: deny prefix env assign S=<repo_a> bound into func call", "deny", mk(f'f() {{ cd "$S"; }}; S="{repo_a}" f; mix test', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r2-2: deny func executing positional args run mix ecto.drop", "deny", mk('run() { "$@"; }; run mix ecto.drop'), INTERACTIVE_CLI, "[no-ecto-drop]")
check("r2-2: deny func executing positional args run az group delete", "deny", mk('run() { "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r2-2: deny func executing $1 $2 args", "deny", mk("run() { $1 $2; }; run mix ecto.drop"), INTERACTIVE_CLI, "[no-ecto-drop]")
check("r2-2: deny func executing shift + $@ args", "deny", mk('run() { shift; "$@"; }; run tag az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r2-2: deny func mutating ambient TMPDIR invalidates TMPDIR", "deny", mk(f'f() {{ TMPDIR="{repo_a}"; }}; f; cd "$TMPDIR" && mix test', cwd=repo_b), {**INTERACTIVE_CLI, "TMPDIR": "/tmp"})

# R2-3: AND-OR conditional merging (compound_redir, ! negation, exit/return/exec, full pipeline operand)
check("r2-3: deny compound_redir transparent to conditional channels", "deny", mk("false && { cd /tmp; } >/dev/null || true; mix test"), INTERACTIVE_CLI, "[require-mise]")
check("r2-3: deny leading ! swaps conditional channels (! cd repo_a || mix test)", "deny", mk(f"! cd {repo_a} || mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r2-3: deny leading ! on brace group swaps channels", "deny", mk(f"! {{ cd {repo_a}; }} || mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r2-3: deny leading ! on cd repo_b && mix test from repo_a", "deny", mk(f"! cd {repo_b} && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r2-3: allow cd repo_b || exit 1; mix test from repo_a", "allow", mk(f"cd {repo_b} || exit 1; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r2-3: deny top-level cd repo_b || return 1; mix test from repo_a (bash falls through)", "deny", mk(f"cd {repo_b} || return 1; mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r2-3: allow func-local cd repo_b || return 1; mix test from repo_a", "allow", mk(f"f() {{ cd {repo_b} || return 1; mix test; }}; f", cwd=repo_a), INTERACTIVE_CLI)
check("r2-3: allow cd repo_b || { echo no; exit 1; }; mix test from repo_a", "allow", mk(f"cd {repo_b} || {{ echo no; exit 1; }}; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r2-3: allow cd repo_b || exec echo fail; mix test from repo_a", "allow", mk(f"cd {repo_b} || exec echo fail; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r2-3: deny cd repo_b || exec >/dev/null; mix test (redir-only exec falls through)", "deny", mk(f"cd {repo_b} || exec >/dev/null; mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r2-3: deny cd repo_b || exec mix test (exec target checked)", "deny", mk(f"cd {repo_b} || exec mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r2-3: deny cd repo_b || ( exit 1 ); mix test (subshell does not exit parent)", "deny", mk(f"cd {repo_b} || ( exit 1 ); mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r2-3: deny exit $(mix ecto.drop) still checks subst", "deny", mk("exit $(mix ecto.drop)", cwd=repo_a), INTERACTIVE_CLI, "[no-ecto-drop]")
check("r2-3: allow cd repo_b && yes | mix test from repo_a", "allow", mk(f"cd {repo_b} && yes | mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r2-3: allow cd repo_b && echo hi | cat && mix test from repo_a", "allow", mk(f"cd {repo_b} && echo hi | cat && mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r2-3: deny cd repo_a && yes | mix test from repo_b", "deny", mk(f"cd {repo_a} && yes | mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")

# R2-4: Loop break and continue transfer states
check("r2-4: deny loop break accumulates repo_a into loop exit states", "deny", mk(f"while true; do cd {repo_a}; test -f x && break; cd /tmp; done; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r2-4: deny loop break inside brace group accumulates repo_a", "deny", mk(f"while true; do cd {repo_a}; test -f x && {{ echo hi; break; }}; cd /tmp; done; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r2-4: deny loop continue checks 2nd iteration in repo_a", "deny", mk(f"while test -f /tmp/x; do mix test; cd {repo_a}; test -f y && continue; cd /tmp; done", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r2-4: deny loop continue propagates repo_a to post-loop mix test", "deny", mk(f"while test -f /tmp/x; do cd {repo_a}; test -f y && continue; cd /tmp; done; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")

# R2-5: then case / else case / do case openers
check("r2-5: deny then case arm matches anchored az rule", "deny", mk("if true; then case x in a) echo ok;; b) az group delete -n rg;; esac; fi"), INTERACTIVE_CLI, "[no-az-delete]")
check("r2-5: deny else case arm matches anchored az rule", "deny", mk("if false; then echo ok; else case x in a) echo ok;; b) az group delete -n rg;; esac; fi"), INTERACTIVE_CLI, "[no-az-delete]")
check("r2-5: deny do case arm matches anchored az rule", "deny", mk("for i in 1; do case x in a) echo ok;; b) az group delete -n rg;; esac; done"), INTERACTIVE_CLI, "[no-az-delete]")

# R2-6: read -p prompt implicit REPLY invalidation
check("r2-6: deny read -p prompt invalidates implicit REPLY", "deny", mk('REPLY=/tmp; read -p prompt; cd "$REPLY" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("r2-6: deny piped read -p prompt invalidates implicit REPLY", "deny", mk(f'REPLY=/tmp; echo "{repo_a}" | read -p prompt; cd "$REPLY" && mix test', cwd=repo_b), INTERACTIVE_CLI)
check("r2-6: deny read -t 5 invalidates implicit REPLY", "deny", mk('REPLY=/tmp; read -t 5; cd "$REPLY" && mix test', cwd=repo_b), INTERACTIVE_CLI)

# R2-7: Preceding temporary HOME=<guarded> S=~ in prefix assignments
check("r2-7: deny HOME=<repo_a> S=~ bash -c fails closed", "deny", mk(f'HOME="{repo_a}" S=~ bash -c \'cd "$S" && mix test\'', cwd=repo_b), home_env)
check("r2-7: deny HOME=<repo_a> S=~/sub bash -c fails closed", "deny", mk(f'HOME="{repo_a}" S=~/sub bash -c \'cd "$S" && mix test\'', cwd=repo_b), home_env)

# 3e. Round 3 review soundness regressions ("Never Discard Reachable Execution State")
# R3-1: return inside vs outside functions
check("r3-1: deny func with return 0 still returns to caller (f; az group delete)", "deny", mk("f() { echo hi; return 0; }; f; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-1: deny func with return 1 still reaches || branch (f || az group delete)", "deny", mk("f() { return 1; }; f || az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-1: deny func with return in if condition reaches then branch", "deny", mk("f() { return 0; }; if f; then az group delete -n rg; fi"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-1: deny func with return 1 in if condition reaches then branch", "deny", mk("f() { return 1; }; if f; then az group delete -n rg; fi"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-1: deny func cd <repo_a> + return propagates repo_a to caller", "deny", mk(f"f() {{ cd {repo_a}; return; }}; cd {repo_b}; f; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r3-1: deny func brace-group cd <repo_a> + return propagates repo_a to caller", "deny", mk(f"f() {{ {{ cd {repo_a}; return; }}; cd {repo_b}; }}; cd {repo_b}; f; mix test", cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r3-1: deny func cd repo_b || return 1 still propagates repo_a to caller after f", "deny", mk(f"f() {{ cd {repo_b} || return 1; }}; f; mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r3-1: allow func cd repo_b || { echo no; return 1; }; mix test inside f", "allow", mk(f"f() {{ cd {repo_b} || {{ echo no; return 1; }}; mix test; }}; f", cwd=repo_a), INTERACTIVE_CLI)
check("r3-1: deny top-level return 0 2>/dev/null falls through to az group delete", "deny", mk("return 0 2>/dev/null; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-1: deny bash -c top-level return falls through to az group delete", "deny", mk("bash -c 'return; az group delete -n rg'"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-1: deny func return with failing redir falls through inside func", "deny", mk("f() { return 0 </dev/null/missing; az group delete -n rg; }; f"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-1: deny func return with extra arg falls through inside func", "deny", mk("f() { return 1 2; az group delete -n rg; }; f"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-1: deny nested func return only returns from inner func", "deny", mk("f() { g() { return 0; }; g; az group delete -n rg; }; f"), INTERACTIVE_CLI, "[no-az-delete]")

# R3-2: exit with redirections or invalid/extra args
check("r3-2: deny exit 1 </dev/null/missing falls through to az group delete", "deny", mk("exit 1 </dev/null/missing; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-2: deny leading redir </dev/null/missing exit 1 falls through", "deny", mk("</dev/null/missing exit 1; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-2: deny exit 1 2 (extra arg) falls through to az group delete", "deny", mk("exit 1 2; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-2: deny exit foo (non-integer) falls through to az group delete", "deny", mk("exit foo; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-2: deny exit with heredoc falls through to az group delete", "deny", mk("exit 1 <<EOF\nhi\nEOF\naz group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-2: deny brace-group exit with failing group redir falls through", "deny", mk("{ exit 1; } </dev/null/missing; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-2: allow cd repo_b || exit 1; mix test from repo_a", "allow", mk(f"cd {repo_b} || exit 1; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r3-2: allow cd repo_b || { echo no; exit 1; }; mix test from repo_a", "allow", mk(f"cd {repo_b} || {{ echo no; exit 1; }}; mix test", cwd=repo_a), INTERACTIVE_CLI)

# R3-3: exec with process substitutions, heredocs, or redirections
check("r3-3: deny exec > >(tee log) 2>&1 falls through to az group delete", "deny", mk("exec > >(tee log) 2>&1; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-3: deny exec 3<<EOF heredoc falls through to az group delete", "deny", mk("exec 3<<EOF\nhi\nEOF\naz group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-3: deny exec < <(echo hi) falls through to az group delete", "deny", mk("exec < <(echo hi); az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-3: deny exec cmd with failing redir falls through to az group delete", "deny", mk("exec echo ok </dev/null/missing; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-3: deny leading redir before exec cmd falls through to az group delete", "deny", mk("</dev/null/missing exec echo ok; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-3: deny exec with expandable empty var falls through to az group delete", "deny", mk("EMPTY=''; exec $EMPTY; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")

# R3-4: Function argument expansion in caller scope before prefix assignments
check("r3-4: deny prefix assign A=echo does not override caller A=az in func args", "deny", mk('run() { "$@"; }; A=az; A=echo run "$A" group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-4: deny prefix assign S=/tmp does not override caller S=<repo_a> in func args", "deny", mk(f'f() {{ cd "$1"; }}; S="{repo_a}"; S=/tmp f "$S"; mix test', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")

# R3-5: Conservative shift + # comments in _substitute_func_pos_args
check("r3-5: deny apostrophe in # comment before $@ does not disable substitution", "deny", mk("run() {\n  # it's a wrapper\n  \"$@\"\n}\nrun az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny false && shift does not discard leading arg", "deny", mk('run() { false && shift; "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny [ \"$1\" = -v ] && shift without -v does not discard arg", "deny", mk('run() { [ "$1" = -v ] && shift; "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny [ \"$1\" = -v ] && shift with -v still shifts and catches arg", "deny", mk('run() { [ "$1" = -v ] && shift; "$@"; }; run -v az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny if [ \"$1\" = -v ]; then shift; fi without -v", "deny", mk('run() { if [ "$1" = -v ]; then shift; fi; "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny if [ \"$1\" = -v ]; then shift; fi with -v", "deny", mk('run() { if [ "$1" = -v ]; then shift; fi; "$@"; }; run -v az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny echo shift does not discard leading arg", "deny", mk('run() { echo shift; "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny subshell ( shift ) does not discard leading arg", "deny", mk('run() { ( shift ); "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny out-of-range shift 9 does not discard args", "deny", mk('run() { shift 9; "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny cmd=$1; shift; \"$cmd\" \"$@\" sequential shift pattern", "deny", mk('run() { cmd=$1; shift; "$cmd" "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: deny while loop shift catches multi-flag prefix", "deny", mk('run() { while [ "$1" = -v ]; do shift; done; "$@"; }; run -v -v az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r3-5: allow benign wrapper with conditional shift", "allow", mk('run() { [ "$1" = -v ] && shift; "$@"; }; run -v echo hello', cwd=repo_a), INTERACTIVE_CLI)

# 3f. Round 4 review regressions
# R4-1: Standalone process substitutions are positional arguments (while redirected ones are stripped)
check("r4-1: deny standalone <(echo hi) as $1 with guarded $2 (mix)", "deny", mk('run() { "$2"; }; run <(echo hi) mix'), INTERACTIVE_CLI, "[require-mise]")
check("r4-1: deny standalone <(echo hi) with shift + $@ (az group delete)", "deny", mk('run() { shift; "$@"; }; run <(echo hi) az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-1: deny standalone >(cat) as $1 with guarded $2", "deny", mk('run() { "$2"; }; run >(cat) mix'), INTERACTIVE_CLI, "[require-mise]")
check("r4-1: deny redirected > >(tee log) is still stripped before $1", "deny", mk('run() { "$1"; }; run > >(tee log) mix'), INTERACTIVE_CLI, "[require-mise]")
check("r4-1: deny standalone <(echo \"hi ) there\") quoted paren stays one arg", "deny", mk('run() { "$2"; }; run <(echo "hi ) there") mix'), INTERACTIVE_CLI, "[require-mise]")
check("r4-1: allow standalone <(echo hi) with benign $2", "allow", mk('run() { "$2"; }; run <(echo hi) echo ok'), INTERACTIVE_CLI)

# R4-2: Per-position shift-offset tracking, k == len(args), and fail-closed shift exploration cap
check("r4-2: allow in_dir local d=$1; shift; (cd $d && $@) into repo_b", "allow", mk(f'in_dir() {{ local d=$1; shift; (cd "$d" && "$@"); }}; in_dir {repo_b} mix test', cwd=repo_a), INTERACTIVE_CLI)
check("r4-2: allow cd $1 && shift && $@ into repo_b", "allow", mk(f'run() {{ cd "$1" && shift && "$@"; }}; run {repo_b} mix test', cwd=repo_a), INTERACTIVE_CLI)
check("r4-2: deny cd $1 && shift && $@ into repo_a from repo_b", "deny", mk(f'run() {{ cd "$1" && shift && "$@"; }}; run {repo_a} mix test', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r4-2: deny fully shifted k == len(args) expands $@ to empty before marker", "deny", mk('run() { shift; "$@" mix; }; run echo'), INTERACTIVE_CLI, "[require-mise]")
check("r4-2: deny fully shifted k == len(args) expands $@ to empty before az group delete", "deny", mk('run() { shift; "$@" az group delete -n rg; }; run echo'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-2: deny mixed unconditional + conditional shift single arg", "deny", mk('run() { local a=$1; shift; [ "$1" = -v ] && shift; "$a" "$@"; }; run mix'), INTERACTIVE_CLI, "[require-mise]")
check("r4-2: deny mixed unconditional + conditional shift multi arg", "deny", mk('run() { local a=$1; shift; [ "$1" = -v ] && shift; "$a" "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-2: deny mixed unconditional + conditional shift with -v flag", "deny", mk('run() { local a=$1; shift; [ "$1" = -v ] && shift; "$a" "$@"; }; run az -v group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-2: deny while shift with 6 -v args fails closed on shift limit", "deny", mk('run() { while [ "$1" = -v ]; do shift; done; "$@"; }; run -v -v -v -v -v -v az group delete -n rg'), INTERACTIVE_CLI, "shift exploration limit")
check("r4-2: deny while != -- with 8 args before -- fails closed on shift limit", "deny", mk('run() { while [ "$1" != -- ]; do shift; done; shift; "$@"; }; run a b c d e f g h -- az group delete -n rg'), INTERACTIVE_CLI, "shift exploration limit")
check("r4-2: allow while shift benign small args within cap", "allow", mk('run() { while [ "$1" = -v ]; do shift; done; "$@"; }; run -v echo hi'), INTERACTIVE_CLI)
check("r4-2: deny zero-arg $@ before guarded command", "deny", mk('run() { "$@" az group delete -n rg; }; run'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-2: deny while body invoking $1 before shift", "deny", mk('run() { while [ $# -gt 0 ]; do "$1"; shift; done; }; run echo mix'), INTERACTIVE_CLI, "[require-mise]")
check("r4-2: deny case arm alternation shift", "deny", mk('run() { case "$1" in -v|-q) shift ;; esac; "$@"; }; run -q az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")

# R4-3: Failable redirections on function calls and function definitions
check("r4-3: deny f() { exit 1; }; f </dev/null/missing; az group delete", "deny", mk("f() { exit 1; }; f </dev/null/missing; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-3: deny f() { exit 1; }; f </dev/null/missing || az group delete", "deny", mk("f() { exit 1; }; f </dev/null/missing || az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-3: deny f() { exit 1; } </dev/null/missing; f; az group delete", "deny", mk("f() { exit 1; } </dev/null/missing; f; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-3: deny f() { cd repo_b; }; f </dev/null/missing; mix test from repo_a", "deny", mk(f"f() {{ cd {repo_b}; }}; f </dev/null/missing; mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r4-3: allow f() { cd repo_b; } >&2; f >&2; mix test from repo_a", "allow", mk(f"f() {{ cd {repo_b}; }} >&2; f >&2; mix test", cwd=repo_a), INTERACTIVE_CLI)

# R4-4: Exempt harmless std-fd & literal /dev/null output redirections from failable checks
check("r4-4: allow cd repo_b || { echo no; exit 1; } >&2; mix test", "allow", mk(f"cd {repo_b} || {{ echo no; exit 1; }} >&2; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r4-4: allow cd repo_b || exit 1 2>/dev/null; mix test", "allow", mk(f"cd {repo_b} || exit 1 2>/dev/null; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r4-4: allow cd repo_b || exec echo no >&2; mix test", "allow", mk(f"cd {repo_b} || exec echo no >&2; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r4-4: allow cd repo_b || { echo no; exit 1; } >/dev/null 2>&1; mix test", "allow", mk(f"cd {repo_b} || {{ echo no; exit 1; }} >/dev/null 2>&1; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r4-4: allow cd repo_b || exit 1 &>/dev/null; mix test", "allow", mk(f"cd {repo_b} || exit 1 &>/dev/null; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r4-4: allow cd repo_b || exit 1 2>>/dev/null; mix test", "allow", mk(f"cd {repo_b} || exit 1 2>>/dev/null; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r4-4: deny exit 1 </dev/null/missing falls through to az group delete", "deny", mk("exit 1 </dev/null/missing; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-4: deny exit 1 </dev/null input redir stays failable", "deny", mk("exit 1 </dev/null; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-4: deny exit 1 >$f dynamic redir stays failable", "deny", mk('exit 1 >$f; az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-4: deny exec > >(tee log) 2>&1 proc subst redir stays failable", "deny", mk("exec > >(tee log) 2>&1; az group delete -n rg"), INTERACTIVE_CLI, "[no-az-delete]")

# R4-5: Return-status separation in func_return_collector
check("r4-5: allow f() { cd repo_b || return 1; }; f && mix test from repo_a", "allow", mk(f"f() {{ cd {repo_b} || return 1; }}; f && mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r4-5: allow f() { cd repo_b || return 1; }; f || exit 1; mix test from repo_a", "allow", mk(f"f() {{ cd {repo_b} || return 1; }}; f || exit 1; mix test", cwd=repo_a), INTERACTIVE_CLI)
check("r4-5: deny f() { cd repo_b || return 1; }; f; mix test stays denied", "deny", mk(f"f() {{ cd {repo_b} || return 1; }}; f; mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r4-5: deny f() { cd repo_b || return; }; f && mix test (no-arg return -> both)", "deny", mk(f"f() {{ cd {repo_b} || return; }}; f && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r4-5: deny f() { cd repo_b || return 0; }; f && mix test (return 0 -> true)", "deny", mk(f"f() {{ cd {repo_b} || return 0; }}; f && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r4-5: deny f() { cd repo_b || return 256; }; f && mix test (256 wraps to 0)", "deny", mk(f"f() {{ cd {repo_b} || return 256; }}; f && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r4-5: deny ! f && mix test swaps channels", "deny", mk(f"f() {{ cd {repo_b} || return 1; }}; ! f && mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("r4-5: allow ! f || mix test swaps channels", "allow", mk(f"f() {{ cd {repo_b} || return 1; }}; ! f || mix test", cwd=repo_a), INTERACTIVE_CLI)

# R4-6: {# parameter-length is never a shell comment
check("r4-6: deny run() { n=${#1}; \"$@\"; }; run az group delete", "deny", mk('run() { n=${#1}; "$@"; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-6: deny run() { n=${#1}; \"$@\"; }; run mix", "deny", mk('run() { n=${#1}; "$@"; }; run mix'), INTERACTIVE_CLI, "[require-mise]")
check("r4-6: deny { n=${#x}; az group delete; } brace group", "deny", mk('{ n=${#x}; az group delete -n rg; }'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-6: deny ( n=${#x}; az group delete ) subshell", "deny", mk('( n=${#x}; az group delete -n rg )'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-6: deny $(n=${#x}; az group delete) command substitution", "deny", mk('echo $(n=${#x}; az group delete -n rg)'), INTERACTIVE_CLI, "[no-az-delete]")
check("r4-6: allow run() { n=${#1}; \"$@\"; }; run echo ok", "allow", mk('run() { n=${#1}; "$@"; }; run echo ok'), INTERACTIVE_CLI)

# 3g. Round 5 review regressions
# R5-1: Loop expansion emits every reachable path (not just exp_iter[0][0])
check("r5-1: deny while true + if false shift + $1", "deny", mk('run() { while true; do if false; then shift; fi; "$1"; break; done; }; run mix echo'), INTERACTIVE_CLI, "[require-mise]")
check("r5-1: deny while : + case -v shift / * $@ break", "deny", mk('run() { while :; do case "$1" in -v) shift;; *) "$@"; break;; esac; done; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-1: deny while $# -gt 0 + case -v shift / * $@ return", "deny", mk('run() { while [ $# -gt 0 ]; do case "$1" in -v) shift ;; *) "$@"; return ;; esac; done; }; run mix test'), INTERACTIVE_CLI, "[require-mise]")
check("r5-1: deny while : + if -v shift continue + $@ break", "deny", mk('run() { while :; do if [ "$1" = -v ]; then shift; continue; fi; "$@"; break; done; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-1: deny for loop + if -v shift + $@", "deny", mk('run() { for i in 1 2; do if [ "$1" = -v ]; then shift; fi; "$@"; done; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-1: deny while cd $1; shift; break; done; $@ into repo_a from repo_b", "deny", mk(f'run() {{ while true; do cd "$1"; shift; break; done; "$@"; }}; run {repo_a} mix test', cwd=repo_b), INTERACTIVE_CLI, "[require-mise]")
check("r5-1: deny && while case shift / * $@", "deny", mk('run() { true && while :; do case "$1" in -v) shift;; *) "$@"; break;; esac; done; }; run az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-1: allow benign while case -v shift / * $@ return", "allow", mk('run() { while [ $# -gt 0 ]; do case "$1" in -v) shift ;; *) "$@"; return ;; esac; done; }; run -v echo ok'), INTERACTIVE_CLI)

# R5-2: Refresh cond_paths at every then in if/elif/else
check("r5-2: deny elif shift && false carries into else $@", "deny", mk('run() { if false; then :; elif shift && false; then :; else "$@"; fi; }; run echo az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-2: deny elif shift; [ $1 = b ] carries into else $@", "deny", mk('run() { if [ "$1" = a ]; then :; elif shift; [ "$1" = b ]; then :; else "$@"; fi; }; run x mix test'), INTERACTIVE_CLI, "[require-mise]")
check("r5-2: deny chained elif shift && false carries cumulatively into else $@", "deny", mk('run() { if false; then :; elif shift && false; then :; elif shift && false; then :; else "$@"; fi; }; run a b mix test'), INTERACTIVE_CLI, "[require-mise]")
check("r5-2: allow elif shift && false shifts past mix to benign else $@", "allow", mk('run() { if false; then :; elif shift && false; then :; else "$@"; fi; }; run mix echo ok'), INTERACTIVE_CLI)

# R5-3: Scope shift-overflow denial to guarded repos / directory-changing bodies
check("r5-3: allow overflow while shift loop in unguarded repo_b without dir change", "allow", mk('run() { while [ $# -gt 0 ]; do echo "$1"; shift; done; }; run a b c d e f g', cwd=repo_b), INTERACTIVE_CLI)
check("r5-3: deny overflow while shift loop in guarded repo_a", "deny", mk('run() { while [ $# -gt 0 ]; do echo "$1"; shift; done; }; run a b c d e f g', cwd=repo_a), INTERACTIVE_CLI, "shift exploration limit")
check("r5-3: deny overflow while shift loop with cd in unguarded repo_b", "deny", mk(f'run() {{ while [ "$1" = skip ]; do shift; done; cd "$1"; shift; "$@"; }}; run skip skip skip skip skip skip {repo_a} mix test', cwd=repo_b), INTERACTIVE_CLI, "shift exploration limit")
check("r5-3: deny overflow while shift loop with pushd in unguarded repo_b", "deny", mk(f'run() {{ while [ "$1" = skip ]; do shift; done; pushd "$1"; shift; "$@"; }}; run skip skip skip skip skip skip {repo_a} mix test', cwd=repo_b), INTERACTIVE_CLI, "shift exploration limit")

# R5-4: Negated ! return status channel (Zsh returns 0, Bash returns 1 -> 'both')
check("r5-4: deny f() { ! return 1; }; f && az group delete", "deny", mk('f() { ! return 1; }; f && az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-4: deny f() { ! return 0; }; f || az group delete", "deny", mk('f() { ! return 0; }; f || az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-4: deny f() { ! { return 1; }; }; f && az group delete", "deny", mk('f() { ! { return 1; }; }; f && az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-4: deny f() { case x in x) ! return 1;; esac; }; f && az group delete", "deny", mk('f() { case x in x) ! return 1;; esac; }; f && az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-4: allow f() { cd repo_b || ! ! return 1; }; f && mix test from repo_a", "allow", mk(f'f() {{ cd {repo_b} || ! ! return 1; }}; f && mix test', cwd=repo_a), INTERACTIVE_CLI)

# R5-5: Embedded process substitution inside an unquoted word
check("r5-5: deny shift + $@ after --vars=<(echo b)", "deny", mk('run() { shift; "$@"; }; run --vars=<(echo b) az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-5: deny shift + $@ after --log=>(cat)", "deny", mk('run() { shift; "$@"; }; run --log=>(cat) mix test'), INTERACTIVE_CLI, "[require-mise]")
check("r5-5: deny shift + $@ after mixed-quote \"--vars=\"<(echo b)", "deny", mk('run() { shift; "$@"; }; run "--vars="<(echo b) mix test'), INTERACTIVE_CLI, "[require-mise]")
check("r5-5: deny shift + $@ after double embedded --vars=<(echo a)<(echo b)", "deny", mk('run() { shift; "$@"; }; run --vars=<(echo a)<(echo b) az group delete -n rg'), INTERACTIVE_CLI, "[no-az-delete]")
check("r5-5: deny $2 after embedded --vars=<(echo \"hi ) there\")", "deny", mk('run() { "$2"; }; run --vars=<(echo "hi ) there") mix'), INTERACTIVE_CLI, "[require-mise]")
check("r5-5: allow shift + $@ after --vars=<(echo b) with benign cmd", "allow", mk('run() { shift; "$@"; }; run --vars=<(echo b) echo ok'), INTERACTIVE_CLI)

# 4. Data commands, heredocs, comment stripping, allowlists
check("allow rg mention", "allow", mk("rg 'mix ecto.drop' docs/"), INTERACTIVE_CLI)
check("allow git commit -m", "allow", mk("git commit -m 'never run mix ecto.drop'"), INTERACTIVE_CLI)
check("allow git commit heredoc", "allow", mk("git commit -m \"$(cat <<'EOF'\nUpdate rules\n\nmix ecto.drop is blocked\nEOF\n)\""), INTERACTIVE_CLI)
check("allow cat heredoc to file", "allow", mk("cat > notes.md <<'EOF'\nmix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("allow gh pr create body mention", "allow", mk("gh pr create --title 'docs' --body 'never run mix ecto.drop'"), INTERACTIVE_CLI)
check("allow anchored allowlist pg_dump", "allow", mk("docker compose exec -T db pg_dump -U postgres hourbun_dev > /tmp/x"), INTERACTIVE_CLI)
check("deny raw pg_dump", "deny", mk("pg_dump hourbun_dev > /tmp/x"), INTERACTIVE_CLI)
check("deny comment spoofing allow_if_regex", "deny", mk("pg_dump hourbun_dev # docker compose exec -T db pg_dump"), INTERACTIVE_CLI)

# 4b. Round 3 heredoc & child-shell brace group regressions
check("deny shell heredoc with trailing comment", "deny", mk("bash <<'EOF' # comment\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny shell heredoc followed by cd on same line", "deny", mk("bash <<'EOF'; cd /tmp\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny leading heredoc redirection before bash and cd", "deny", mk("<<'EOF' bash; cd /tmp\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("allow heredoc inside brace group", "allow", mk("{\n  cat <<'EOF'\nhello\nEOF\n}"), INTERACTIVE_CLI)
check("deny shell heredoc inside subshell after cd", "deny", mk(f"( cd {repo_a} && bash <<'EOF'\nmix test\nEOF\n)", cwd="/tmp"), INTERACTIVE_CLI)
check("allow harmless shell heredoc inside brace group after cd", "allow", mk("cd /tmp && { bash <<'EOF'\necho ok\nEOF\n}"), INTERACTIVE_CLI)
check("deny after piped brace group cd (left of pipe)", "deny", mk("{ cd /tmp; } | cat; mix test"), INTERACTIVE_CLI)
check("deny after piped brace group cd (right of pipe)", "deny", mk("echo hi | { cd /tmp; }; mix test"), INTERACTIVE_CLI)
check("deny after redirected piped brace group cd", "deny", mk("{ cd /tmp; } 2>/dev/null | cat; mix test"), INTERACTIVE_CLI)
check("deny after backgrounded brace group cd", "deny", mk("{ cd /tmp; } & mix test"), INTERACTIVE_CLI)
check("deny after backgrounded list cd", "deny", mk("cd /tmp && echo ok & mix test"), INTERACTIVE_CLI)
check("allow dotted heredoc delimiter", "allow", mk("cat <<END.1\nhello\nEND.1"), INTERACTIVE_CLI)
check("allow mixed-quote dotted heredoc delimiter", "allow", mk("cat <<E'N'D.1\nhello\nEND.1"), INTERACTIVE_CLI)
check("allow << inside multiline double-quoted string", "allow", mk('echo "line 1\nnot a <<EOF heredoc\nline 3"'), INTERACTIVE_CLI)
check("allow << inside multiline single-quoted string", "allow", mk("echo 'line 1\nnot a <<EOF heredoc\nline 3'"), INTERACTIVE_CLI)

# 4c. Round 4 regressions (reserved words, ANSI-C quoting, unquoted heredoc subst, arithmetic, continuations, delimiters, bash -c stdin)
check("deny shell heredoc under if/then", "deny", mk("if true; then bash <<EOF\nmise exec -- mix ecto.drop\nEOF\nfi"), INTERACTIVE_CLI)
check("deny shell heredoc under for/do", "deny", mk("for i in 1; do bash <<EOF\nmise exec -- mix ecto.drop\nEOF\ndone"), INTERACTIVE_CLI)
check("deny shell heredoc under case pattern", "deny", mk("case x in x) bash <<EOF\nmise exec -- mix ecto.drop\nEOF\n;; esac"), INTERACTIVE_CLI)
check("deny shell heredoc under negation !", "deny", mk("! bash <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny shell heredoc under sudo", "deny", mk("sudo bash <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny unwrapped mix test under if/then", "deny", mk("if true; then mix test; fi"), INTERACTIVE_CLI)
check("deny command after ANSI-C quote with escaped apostrophe", "deny", mk("echo $'it\\'s'; mise exec -- mix ecto.drop"), INTERACTIVE_CLI)
check("deny heredoc on line after ANSI-C quote", "deny", mk("echo $'a\\'b'\nbash <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny command substitution inside unquoted heredoc", "deny", mk("cat <<EOF\n$(mise exec -- mix ecto.drop)\nEOF"), INTERACTIVE_CLI)
check("allow command substitution text inside quoted heredoc", "allow", mk("cat <<'EOF'\n$(mise exec -- mix ecto.drop)\nEOF"), INTERACTIVE_CLI)
check("allow arithmetic bitshift $((1<<2))", "allow", mk("echo $((1<<2))"), INTERACTIVE_CLI)
check("allow arithmetic command ((1 << 3))", "allow", mk("x=$((1 << 3))"), INTERACTIVE_CLI)
check("deny after pipe-newline-continued brace group cd", "deny", mk("printf hi |\n{ cd /tmp; }; mix test"), INTERACTIVE_CLI)
check("deny after &&-newline-continued background list cd", "deny", mk("cd /tmp &&\ntrue & wait; mix test"), INTERACTIVE_CLI)
check("allow double-quoted heredoc delimiter with escaped $", "allow", mk('cat <<"END\\$X"\nhello\nEND$X'), INTERACTIVE_CLI)
check("allow empty quoted heredoc delimiter", "allow", mk("cat <<''\nmise exec -- mix ecto.drop\n"), INTERACTIVE_CLI)
check("allow bash -c with non-code heredoc containing <<MISSING", "allow", mk("bash -c true <<'EOF'\n<<MISSING\nEOF"), INTERACTIVE_CLI)

# 4d. Round 5 regressions (bash -c nested stdin, shell option operands, ANSI-C escapes/delims, comments in subst, compact case, coproc, sudo -s)
check("deny bash -c nested shell reading heredoc", "deny", mk("bash -c 'bash' <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny bash -c exec bash -s reading heredoc", "deny", mk("bash -c 'exec bash -s' <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny bash -c $(cat) reading heredoc", "deny", mk("bash -c 'eval \"$(cat)\"' <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny bash -o pipefail reading heredoc", "deny", mk("bash -o pipefail <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny bash -o nounset reading heredoc", "deny", mk("bash -o nounset <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny bash +o history reading heredoc", "deny", mk("bash +o history <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny bash --rcfile /dev/null reading heredoc", "deny", mk("bash --rcfile /dev/null <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny piped bash -o pipefail", "deny", mk("printf 'mix ecto.drop\n' | bash -o pipefail"), INTERACTIVE_CLI)
check("deny octal ANSI-C encoded mix command", "deny", mk("$'\\155'ix test"), INTERACTIVE_CLI)
check("deny unicode ANSI-C encoded mix command", "deny", mk("$'\\u006d'ix test"), INTERACTIVE_CLI)
check("deny octal ANSI-C encoded ecto.drop arg", "deny", mk("mise exec -- mix $'\\145'cto.drop"), INTERACTIVE_CLI)
check("allow ANSI-C quoted heredoc delimiter", "allow", mk("cat <<$'END'\nhello\nEND"), INTERACTIVE_CLI)
check("deny command after comment-paren inside unquoted heredoc subst", "deny", mk("cat <<EOF\n$(true # )\nmise exec -- mix ecto.drop\n)\nEOF"), INTERACTIVE_CLI)
check("deny compact case arm without space after )", "deny", mk("case x in x)mix test;; esac"), INTERACTIVE_CLI)
check("deny coproc named brace group", "deny", mk("coproc NAME { mix test; }"), INTERACTIVE_CLI)
check("deny coproc unnamed brace group", "deny", mk("coproc { mix test; }"), INTERACTIVE_CLI)
check("deny sudo -s reading heredoc", "deny", mk("sudo -s <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)
check("deny sudo -i reading heredoc", "deny", mk("sudo -i <<EOF\nmise exec -- mix ecto.drop\nEOF"), INTERACTIVE_CLI)

# 5. tmux global options, multi-line send-keys, pane resolution
check("deny tmux send-keys into repo_a pane", "deny", mk("tmux send-keys -t dev 'mise exec -- mix ecto.drop' Enter", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_TMUX_PANE_PATH": repo_a})
check("deny tmux -L sock send-keys with embedded Enter", "deny", mk("tmux -L alt send-keys -t dev 'echo ok' Enter 'mise exec -- mix ecto.drop' Enter", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_TMUX_PANE_PATH": repo_a})
check("deny tmux send-keys -H hex", "deny", mk("tmux send-keys -H 6d 69 78", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_TMUX_PANE_PATH": repo_a})
check("deny tmux send-keys unknown pane fails closed", "deny", mk("tmux send-keys -t missing 'mix test' Enter", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_TMUX_PANE_PATH": ""})
check("allow tmux send-keys into repo_b pane", "allow", mk("tmux send-keys -t dev 'mix ecto.reset' Enter", cwd=repo_a), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_TMUX_PANE_PATH": repo_b})

# 6. Interactivity & permission_mode fail-closed matrix
for mode in ("default", "acceptEdits", "plan", "auto"):
    check(f"ask in interactive CLI {mode}", "ask", mk("mise exec -- mix hourbun.restore a.dump", mode=mode), INTERACTIVE_CLI)

check("ask in attended T3 session", "ask", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"CLAUDE_CODE_ENTRYPOINT": "t3-code", "CLAUDE_CODE_SESSION_ATTENDED": "1"})
check("deny in unattended T3 session", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"CLAUDE_CODE_ENTRYPOINT": "t3-code", "CLAUDE_CODE_SESSION_ATTENDED": "0"})
check("deny in T3 child session", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"CLAUDE_CODE_ENTRYPOINT": "t3-code", "CLAUDE_CODE_CHILD_SESSION": "1"})
check("deny detached default mode with no entrypoint", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {})
check("deny in bypassPermissions", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="bypassPermissions"), INTERACTIVE_CLI)
check("deny in dontAsk", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="dontAsk"), INTERACTIVE_CLI)
check("deny with unknown mode", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="mystery"), INTERACTIVE_CLI)
check("deny with agent_id", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default", extra={"agent_id": "sub-1"}), INTERACTIVE_CLI)
check("deny with agent_type", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default", extra={"agent_type": "Explore"}), INTERACTIVE_CLI)
check("deny with sdk-cli entrypoint", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
check("deny in Paseo session with bare PASEO_AGENT_ID", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"PASEO_AGENT_ID": "agent-123"})
check("deny in Paseo session with sdk-cli entrypoint", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"PASEO_AGENT_ID": "agent-123", "CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
check("deny in Paseo session even with cli entrypoint", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"PASEO_AGENT_ID": "agent-123", "CLAUDE_CODE_ENTRYPOINT": "cli"})
check("deny in Paseo child session", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"PASEO_AGENT_ID": "agent-123", "CLAUDE_CODE_ENTRYPOINT": "sdk-cli", "CLAUDE_CODE_CHILD_SESSION": "1", "CLAUDE_CODE_SESSION_ATTENDED": "0"})
check("deny in Orca structured chat with orca entrypoint", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"ORCA_STRUCTURED_SESSION": "1", "ORCA_AGENT_SESSION_ID": "sess-123", "CLAUDE_CODE_ENTRYPOINT": "orca"})
check("deny in Orca structured session even with cli entrypoint", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"ORCA_STRUCTURED_SESSION": "1", "CLAUDE_CODE_ENTRYPOINT": "cli"})
check("deny in Orca session with bare ORCA_AGENT_SESSION_ID", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"ORCA_AGENT_SESSION_ID": "sess-123", "CLAUDE_CODE_ENTRYPOINT": "cli"})
check("deny in Orca terminal agent launch (scrub-safe ORCA_AGENT_LAUNCH)", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"ORCA_TERMINAL_HANDLE": "term_123", "ORCA_AGENT_LAUNCH": "tok-123", "CLAUDE_CODE_ENTRYPOINT": "cli"})
check("deny in Orca terminal agent launch (ORCA_AGENT_LAUNCH_TOKEN)", "deny", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"ORCA_TERMINAL_HANDLE": "term_123", "ORCA_AGENT_LAUNCH_TOKEN": "tok-123", "CLAUDE_CODE_ENTRYPOINT": "cli"})
check("ask in plain Orca user shell tab with interactive CLI", "ask", mk("mise exec -- mix hourbun.restore a.dump", mode="default"), {"ORCA_TERMINAL_HANDLE": "term_123", "ORCA_PANE_KEY": "tab-1:leaf-1", "ORCA_WORKTREE_ID": "repo::/tmp/repo", "ORCA_CLI_COMMAND": "/Applications/Orca.app/Contents/Resources/bin/orca", "CLAUDE_CODE_ENTRYPOINT": "cli"})

# 7. Malformed policy / bad schema / malformed hook payload fail closed
check("deny malformed JSON policy", "deny", mk("ls", cwd=repo_bad), INTERACTIVE_CLI, "Malformed guardrails policy")
for bad_name, bad_content in [
    ("bad regex", {"rules": [{"id": "r", "decision": "deny", "cmd_regex": "(unclosed"}]}),
    ("non-dict rule", {"rules": ["oops"]}),
    ("string allow_if_regex", {"rules": [{"id": "r", "decision": "deny", "cmd_regex": "mix", "allow_if_regex": "db"}]}),
    ("typo key", {"rules": [{"id": "r", "decision": "deny", "cmd_rgx": "mix"}]}),
    ("missing rules", {"version": 1}),
    ("bad require_wrapper", {"rules": [{"id": "r", "decision": "deny", "require_wrapper": ["mix"]}]}),
]:
    bad_dir = os.path.join(tmp_base, f"bad_{bad_name.replace(' ', '_')}")
    os.makedirs(os.path.join(bad_dir, ".git"), exist_ok=True)
    os.makedirs(os.path.join(bad_dir, ".claude"), exist_ok=True)
    with open(os.path.join(bad_dir, ".claude", "guardrails.json"), "w") as f:
        json.dump(bad_content, f)
    check(f"deny schema error ({bad_name})", "deny", mk("ls", cwd=bad_dir), INTERACTIVE_CLI, "Malformed guardrails policy")

check("deny non-dict hook payload", "deny", "[1, 2, 3]", INTERACTIVE_CLI)
check("deny non-dict tool_input", "deny", json.dumps({"tool_input": "x"}), INTERACTIVE_CLI)

# 8. Real repository policy acceptance tests (when repos exist locally)
hourbun = "/Users/fredwu/Code/Wuit/hourbun"
if os.path.exists(os.path.join(hourbun, ".claude", "guardrails.json")):
    check("hourbun: deny ecto.drop", "deny", mk("mise exec -- mix ecto.drop", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny mix do ecto.reset", "deny", mk("mise exec -- mix do compile, ecto.reset", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny mix do ecto.drop, ecto.create", "deny", mk("mise exec -- mix do ecto.drop, ecto.create", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny mix do ecto.rollback, ecto.migrate", "deny", mk("mise exec -- mix do ecto.rollback, ecto.migrate", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny mix do setup, test", "deny", mk("mise exec -- mix do setup, test", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: allow documented container pg_dump", "allow", mk("docker compose exec -T db pg_dump --username postgres --format custom hourbun_dev > backups/x.partial", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny arbitrary container pg_dump", "deny", mk("docker compose exec -T db pg_dump -h otherhost otherdb", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny rollback --to", "deny", mk("mise exec -- mix ecto.rollback --to 20261008102253", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny rollback --step 1 --all", "deny", mk("mise exec -- mix ecto.rollback --step 1 --all", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny rollback --step 1 --to", "deny", mk("mise exec -- mix ecto.rollback --step 1 --to 20261008102253", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: ask exact rollback --step 1", "ask", mk("mise exec -- mix ecto.rollback --step 1", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny docker-compose down -v", "deny", mk("docker-compose down -v", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny docker compose -f down --volumes", "deny", mk("docker compose -f docker-compose.yaml down --volumes", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: deny docker volume rm hourbun_db", "deny", mk("docker volume rm hourbun_db", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: ask docker volume rm other", "ask", mk("docker volume rm old_pg15_vol", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: allow flyctl -a hourbun deploy", "allow", mk("flyctl -a hourbun deploy", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: ask fly pg connect", "ask", mk("fly pg connect", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: allow hourbun.backup", "allow", mk("mise exec -- mix hourbun.backup", cwd=hourbun), INTERACTIVE_CLI)
    check("hourbun: allow scripts/verify changed", "allow", mk("./scripts/verify changed", cwd=hourbun), INTERACTIVE_CLI)

inspiria = "/Users/fredwu/Code/Clients/Inspire/inspiria"
if os.path.exists(os.path.join(inspiria, ".claude", "guardrails.json")):
    check("inspiria: deny mix phx.gen.live", "deny", mk("mix phx.gen.live Blog Post posts title:string", cwd=inspiria), INTERACTIVE_CLI)
    check("inspiria: deny mix do phx.gen.html", "deny", mk("mix do compile + phx.gen.html Accounts User users", cwd=inspiria), INTERACTIVE_CLI)
    check("inspiria: deny comment spoof phx.gen.secret", "deny", mk("mix phx.gen.live A B cs # mix phx.gen.secret", cwd=inspiria), INTERACTIVE_CLI)
    check("inspiria: allow mix phx.gen.secret", "allow", mk("mix phx.gen.secret", cwd=inspiria), INTERACTIVE_CLI)
    check("inspiria: allow mix phx.gen.secret 32", "allow", mk("mix phx.gen.secret 32", cwd=inspiria), INTERACTIVE_CLI)
    check("inspiria: allow direnv mix phx.gen.secret 32", "allow", mk("direnv exec . mix phx.gen.secret 32", cwd=inspiria), INTERACTIVE_CLI)
    check("inspiria: allow mix ecto.reset", "allow", mk("mix ecto.reset", cwd=inspiria), INTERACTIVE_CLI)
    check("inspiria: allow flyctl deploy", "allow", mk("flyctl deploy", cwd=inspiria), INTERACTIVE_CLI)
    check("inspiria: ask fly -a inspiria pg connect", "ask", mk("fly -a inspiria pg connect", cwd=inspiria), INTERACTIVE_CLI)

def require_policy(repo_path, label):
    global passed, failed
    policy_path = os.path.join(repo_path, ".claude", "guardrails.json")
    if not os.path.exists(policy_path):
        failed += 1
        print(f"FAIL [{label}]: missing required guardrails policy at {policy_path}")
        return False
    passed += 1
    return True

keeper = "/Users/fredwu/Code/Wuit/keeper"
if require_policy(keeper, "keeper policy exists"):
    check("keeper: ask rm Godot userdata", "ask", mk('rm -rf "$HOME/Library/Application Support/Godot/app_userdata/Keeper"', cwd=keeper), INTERACTIVE_CLI, "[ask-delete-godot-userdata]")
    check("keeper: ask godot --export-release", "ask", mk("godot --headless --export-release macOS build/keeper.dmg", cwd=keeper), INTERACTIVE_CLI, "[ask-godot-export]")
    check("keeper: ask macOS Godot.app --export-release", "ask", mk("/Applications/Godot.app/Contents/MacOS/Godot --headless --export-release macOS build/keeper.dmg", cwd=keeper), INTERACTIVE_CLI, "[ask-godot-export]")
    check("keeper: allow documented Android --export-debug", "allow", mk("python3 tools/gate/run_checked.py --timeout 540 godot --headless --path . --export-debug Android .local/audit-package/keeper-debug.apk", cwd=keeper), INTERACTIVE_CLI)
    check("keeper: allow documented Android --export-pack", "allow", mk("python3 tools/gate/run_checked.py --timeout 540 godot --headless --path . --export-pack Android .local/audit-package/keeper.pck", cwd=keeper), INTERACTIVE_CLI)
    check("keeper: allow tools/run_gate.sh headless", "allow", mk("bash tools/run_gate.sh headless", cwd=keeper), INTERACTIVE_CLI)

feedbun = "/Users/fredwu/Code/Wuit/feedbun"
if require_policy(feedbun, "feedbun policy exists"):
    check("feedbun: deny mix phx.gen.live", "deny", mk("mix phx.gen.live Blog Post posts title:string", cwd=feedbun), INTERACTIVE_CLI, "[no-phx-gen]")
    check("feedbun: allow mix phx.gen.secret 32", "allow", mk("mix phx.gen.secret 32", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: deny wrong app db hourbun_dev", "deny", mk("psql -d hourbun_dev -c 'select 1'", cwd=feedbun), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("feedbun: deny inline PGDATABASE=hourbun_dev psql", "deny", mk("PGDATABASE=hourbun_dev psql", cwd=feedbun), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("feedbun: deny env PGDATABASE=rizzfarm_dev psql", "deny", mk("env PGDATABASE=rizzfarm_dev psql", cwd=feedbun), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("feedbun: allow overridden PGDATABASE to feedbun_dev", "allow", mk("PGDATABASE=hourbun_dev env PGDATABASE=feedbun_dev psql", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow unset PGDATABASE", "allow", mk("PGDATABASE=hourbun_dev env -u PGDATABASE psql", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow attached -uPGDATABASE and --unset PGDATABASE", "allow", mk("PGDATABASE=hourbun_dev env -uPGDATABASE psql && PGDATABASE=hourbun_dev env --unset PGDATABASE psql", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: deny self-reassigned PGDATABASE in nested shell", "deny", mk("PGDATABASE=hourbun_dev bash -c 'PGDATABASE=$PGDATABASE true'", cwd=feedbun), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("feedbun: deny unresolved expansion retaining PGDATABASE", "deny", mk("PGDATABASE=hourbun_dev bash -c 'PGDATABASE=${UNKNOWN:-$PGDATABASE} psql'", cwd=feedbun), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("feedbun: deny conninfo DATABASE_URL with wrong db", "deny", mk("DATABASE_URL='host=localhost dbname=hourbun_dev' psql", cwd=feedbun), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("feedbun: allow NOTE='mix ecto.reset' true", "allow", mk("NOTE='mix ecto.reset' true", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow PGOPTIONS with command text", "allow", mk("PGOPTIONS='-c application_name=mix ecto.reset' true", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow PGDATABASE with non-db command words", "allow", mk("PGDATABASE='mix ecto.reset' true", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow expansion using caller scope not temporary cmd assign", "allow", mk('DB_NAME=feedbun_dev; DB_NAME=hourbun_dev env PGDATABASE="$DB_NAME" psql --version', cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow left-to-right shell prefix assignment override", "allow", mk("DB_NAME=hourbun_dev zsh -c 'DB_NAME=feedbun_dev PGDATABASE=$DB_NAME printenv PGDATABASE'", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: deny caller-scope expansion into env inside nested shell", "deny", mk("PGDATABASE=hourbun_dev bash -c 'PGDATABASE=feedbun_dev env PGDATABASE=$PGDATABASE psql'", cwd=feedbun), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("feedbun: ask mix ecto.drop", "ask", mk("mix ecto.drop", cwd=feedbun), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("feedbun: ask mix ecto.reset", "ask", mk("mix ecto.reset", cwd=feedbun), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("feedbun: ask mix ecto.setup", "ask", mk("mix ecto.setup", cwd=feedbun), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("feedbun: ask mix setup", "ask", mk("mix setup", cwd=feedbun), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("feedbun: ask mix seed", "ask", mk("mix seed", cwd=feedbun), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("feedbun: allow mix do deps.get, assets.setup", "allow", mk("mix do deps.get, assets.setup", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: ask mix run priv/repo/seeds.exs", "ask", mk("mix run priv/repo/seeds.exs", cwd=feedbun), INTERACTIVE_CLI, "[ask-direct-seeds-script]")
    check("feedbun: ask PetalPro.Seeds.Development", "ask", mk("mix run -e 'PetalPro.Seeds.Development.run()'", cwd=feedbun), INTERACTIVE_CLI, "[ask-direct-seeds-script]")
    check("feedbun: ask feedbun.reset_item_data confirm", "ask", mk("mix feedbun.reset_item_data --confirm yes", cwd=feedbun), INTERACTIVE_CLI, "[ask-reset-item-data]")
    check("feedbun: ask feedbun.reset_item_data preview+confirm", "ask", mk("mix feedbun.reset_item_data --preview --confirm yes", cwd=feedbun), INTERACTIVE_CLI, "[ask-reset-item-data]")
    check("feedbun: allow feedbun.reset_item_data --preview", "allow", mk("mix feedbun.reset_item_data --preview", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: ask bare mix feedbun.llm_smoke", "ask", mk("mix feedbun.llm_smoke", cwd=feedbun), INTERACTIVE_CLI, "[ask-paid-llm-tasks]")
    check("feedbun: ask mix feedbun.llm_smoke --dry-run --no-dry-run", "ask", mk("mix feedbun.llm_smoke --dry-run --no-dry-run", cwd=feedbun), INTERACTIVE_CLI, "[ask-paid-llm-tasks]")
    check("feedbun: ask mix feedbun.llm_rank --mode dev", "ask", mk("mix feedbun.llm_rank --mode dev", cwd=feedbun), INTERACTIVE_CLI, "[ask-paid-llm-tasks]")
    check("feedbun: allow mix feedbun.llm_rank --dry-run --mode live", "allow", mk("mix feedbun.llm_rank --dry-run --mode live", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow mix feedbun.llm_smoke --dry-run --mode live", "allow", mk("mix feedbun.llm_smoke --dry-run --mode live", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow mix feedbun.llm_smoke --help", "allow", mk("mix feedbun.llm_smoke --help", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow mix feedbun.workflow_smoke -h", "allow", mk("mix feedbun.workflow_smoke -h", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: ask mix feedbun.workflow_smoke", "ask", mk("mix feedbun.workflow_smoke --base-url http://127.0.0.1:4002", cwd=feedbun), INTERACTIVE_CLI, "[ask-paid-llm-tasks]")
    check("feedbun: ask mix feedbun.ingredient_research_smoke", "ask", mk("mix feedbun.ingredient_research_smoke --ingredient-id 123", cwd=feedbun), INTERACTIVE_CLI, "[ask-paid-llm-tasks]")
    check("feedbun: ask mix feedbun.embedding_eval --execute", "ask", mk("mix feedbun.embedding_eval --execute", cwd=feedbun), INTERACTIVE_CLI, "[ask-embedding-eval-execute]")
    check("feedbun: allow provisional mix feedbun.embedding_eval", "allow", mk("mix feedbun.embedding_eval", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: ask mix feedbun.launch_smoke --queue-extractions", "ask", mk("mix feedbun.launch_smoke --base-url https://feedbun.com --queue-extractions", cwd=feedbun), INTERACTIVE_CLI, "[ask-launch-smoke-queue]")
    check("feedbun: allow read-only mix feedbun.launch_smoke", "allow", mk("mix feedbun.launch_smoke --base-url https://feedbun.com", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: ask mix feedbun.rebuild_knowledge_embeddings --execute", "ask", mk("mix feedbun.rebuild_knowledge_embeddings --scope ingredients --execute", cwd=feedbun), INTERACTIVE_CLI, "[ask-rebuild-embeddings-execute]")
    check("feedbun: ask mix feedbun.rebuild_knowledge_embeddings --resume", "ask", mk("mix feedbun.rebuild_knowledge_embeddings --resume 42", cwd=feedbun), INTERACTIVE_CLI, "[ask-rebuild-embeddings-execute]")
    check("feedbun: allow preview mix feedbun.rebuild_knowledge_embeddings", "allow", mk("mix feedbun.rebuild_knowledge_embeddings --scope ingredients", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: ask extension smoke:api with inherited env", "ask", mk("export FEEDBUN_SMOKE_SUBMIT_EXTRACTION=true && npm run smoke:api --prefix browser_extension", cwd=feedbun), INTERACTIVE_CLI, "[ask-extension-api-smoke]")
    check("feedbun: ask extension smoke:api --submit-extraction", "ask", mk("npm run smoke:api --prefix browser_extension -- --require-token --submit-extraction", cwd=feedbun), INTERACTIVE_CLI, "[ask-extension-api-smoke]")
    check("feedbun: ask extension run-script smoke:api", "ask", mk("npm --prefix browser_extension run-script smoke:api", cwd=feedbun), INTERACTIVE_CLI, "[ask-extension-api-smoke]")
    check("feedbun: ask extension smoke:api even with --help token", "ask", mk("npm run smoke:api --prefix browser_extension -- --base-url --help", cwd=feedbun), INTERACTIVE_CLI, "[ask-extension-api-smoke]")
    check("feedbun: ask fly deploy", "ask", mk("fly deploy", cwd=feedbun), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("feedbun: ask fly --app=feedbun deploy", "ask", mk("fly --app=feedbun deploy", cwd=feedbun), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("feedbun: ask fly machine --app=feedbun destroy", "ask", mk("fly machine --app=feedbun destroy abc", cwd=feedbun), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("feedbun: ask fly m destroy", "ask", mk("fly m destroy abc", cwd=feedbun), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("feedbun: ask fly secrets set", "ask", mk("fly secrets set FOO=bar", cwd=feedbun), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("feedbun: ask docker compose down -v", "ask", mk("docker compose down -v", cwd=feedbun), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("feedbun: ask docker --context default compose down -v", "ask", mk("docker --context default compose down -v", cwd=feedbun), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("feedbun: ask docker -H=unix socket compose down -v", "ask", mk("docker -H=unix:///var/run/docker.sock compose down -v", cwd=feedbun), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("feedbun: ask docker -Hunix attached compose down -v", "ask", mk("docker -Hunix:///var/run/docker.sock compose down -v", cwd=feedbun), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("feedbun: ask docker compose -f path with space down -v", "ask", mk('docker compose -f "my file.yml" down -v', cwd=feedbun), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("feedbun: allow docker -Hunix compose exec grep --regexp=down -v", "allow", mk("docker -Hunix:///var/run/docker.sock compose exec db grep --regexp=down -v /etc/hosts", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: ask docker volume prune", "ask", mk("docker volume prune -f", cwd=feedbun), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("feedbun: allow docker compose down without -v", "allow", mk("docker compose down", cwd=feedbun), INTERACTIVE_CLI)
    check("feedbun: allow ./scripts/verify changed", "allow", mk("./scripts/verify changed", cwd=feedbun), INTERACTIVE_CLI)

feedbun_mobile = "/Users/fredwu/Code/Wuit/feedbun-mobile"
if require_policy(feedbun_mobile, "feedbun-mobile policy exists"):
    check("feedbun-mobile: deny npm audit fix --force", "deny", mk("npm audit fix --force", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-npm-audit-force]")
    check("feedbun-mobile: deny npm audit fix -f", "deny", mk("npm audit fix -f", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-npm-audit-force]")
    check("feedbun-mobile: deny open Insta360 Link Controller", "deny", mk('open -a "Insta360 Link Controller"', cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-insta360-controller]")
    check("feedbun-mobile: allow Finder reveal open -R Insta360", "allow", mk('open -R "/Applications/Insta360 Link Controller.app"', cwd=feedbun_mobile), INTERACTIVE_CLI)
    check("feedbun-mobile: deny rm -rf patches", "deny", mk("rm -rf patches", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf patches/", "deny", mk("rm -rf patches/", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf patches//", "deny", mk("rm -rf patches//", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf patches/*", "deny", mk("rm -rf patches/*", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf patches/*.patch", "deny", mk("rm -rf patches/*.patch", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf ./patches/*", "deny", mk("rm -rf ./patches/*", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -fr patches", "deny", mk("rm -fr patches", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -Rf ./patches/", "deny", mk("rm -Rf ./patches/", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -r -f abs patches", "deny", mk("rm -r -f /Users/fredwu/Code/Wuit/feedbun-mobile/patches/", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf project root", "deny", mk("rm -rf .", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf *", "deny", mk("rm -rf *", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf ../feedbun-mobile", "deny", mk("rm -rf ../feedbun-mobile", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf ~/Code/Wuit/feedbun-mobile", "deny", mk("rm -rf ~/Code/Wuit/feedbun-mobile", cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: deny rm -rf $PWD", "deny", mk('rm -rf "$PWD"', cwd=feedbun_mobile), INTERACTIVE_CLI, "[no-rm-patches-or-root]")
    check("feedbun-mobile: allow rm single patch file", "allow", mk("rm patches/expo+58.0.0.patch", cwd=feedbun_mobile), INTERACTIVE_CLI)
    check("feedbun-mobile: ask expo prebuild --clean", "ask", mk("npx expo prebuild --clean", cwd=feedbun_mobile), INTERACTIVE_CLI, "[ask-expo-prebuild-clean]")
    check("feedbun-mobile: ask eas build", "ask", mk("eas build --platform ios", cwd=feedbun_mobile), INTERACTIVE_CLI, "[ask-eas-release]")
    check("feedbun-mobile: ask npx eas-cli build", "ask", mk("npx eas-cli build -p ios", cwd=feedbun_mobile), INTERACTIVE_CLI, "[ask-eas-release]")
    check("feedbun-mobile: ask npx eas-cli@latest build", "ask", mk("npx eas-cli@latest build -p ios", cwd=feedbun_mobile), INTERACTIVE_CLI, "[ask-eas-release]")
    check("feedbun-mobile: ask npx -y eas-cli@16.0.0 submit", "ask", mk("npx -y eas-cli@16.0.0 submit", cwd=feedbun_mobile), INTERACTIVE_CLI, "[ask-eas-release]")
    check("feedbun-mobile: ask eas submit", "ask", mk("eas submit --platform ios", cwd=feedbun_mobile), INTERACTIVE_CLI, "[ask-eas-release]")
    check("feedbun-mobile: ask eas update", "ask", mk("eas update --branch preview", cwd=feedbun_mobile), INTERACTIVE_CLI, "[ask-eas-release]")
    check("feedbun-mobile: allow npm run quality.check", "allow", mk("npm run quality.check", cwd=feedbun_mobile), INTERACTIVE_CLI)

rizzfarm = "/Users/fredwu/Code/Wuit/rizzfarm"
if require_policy(rizzfarm, "rizzfarm policy exists"):
    check("rizzfarm: deny wrong app db hourbun_dev", "deny", mk("psql -d hourbun_dev", cwd=rizzfarm), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("rizzfarm: deny inline PGDATABASE=persumi_dev psql", "deny", mk("PGDATABASE=persumi_dev psql", cwd=rizzfarm), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("rizzfarm: ask mix ecto.drop", "ask", mk("mix ecto.drop", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("rizzfarm: ask mix ecto.reset", "ask", mk("mix ecto.reset", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("rizzfarm: ask mix ecto.setup", "ask", mk("mix ecto.setup", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("rizzfarm: ask mix setup", "ask", mk("mix setup", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("rizzfarm: ask mix seed", "ask", mk("mix seed", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("rizzfarm: allow mix do deps.get, assets.setup", "allow", mk("mix do deps.get, assets.setup", cwd=rizzfarm), INTERACTIVE_CLI)
    check("rizzfarm: ask mix run priv/repo/seeds.exs", "ask", mk("mix run priv/repo/seeds.exs", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-direct-seeds-script]")
    check("rizzfarm: ask fly deploy", "ask", mk("fly deploy", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("rizzfarm: ask fly --app=rizzfarm deploy", "ask", mk("fly --app=rizzfarm deploy", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("rizzfarm: ask fly machine --app rizzfarm destroy", "ask", mk("fly machine --app rizzfarm destroy abc", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("rizzfarm: ask docker --context default compose down -v", "ask", mk("docker --context default compose down -v", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("rizzfarm: ask docker -H=unix compose down -v", "ask", mk("docker -H=unix:///var/run/docker.sock compose down -v", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("rizzfarm: ask docker -Hunix compose down -v", "ask", mk("docker -Hunix:///var/run/docker.sock compose down -v", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("rizzfarm: ask docker volume rm", "ask", mk("docker volume rm db_pg17", cwd=rizzfarm), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("rizzfarm: allow mix phx.gen.context", "allow", mk("mix phx.gen.context Analytics Event events type:string", cwd=rizzfarm), INTERACTIVE_CLI)

persumi = "/Users/fredwu/Code/Wuit/persumi"
if require_policy(persumi, "persumi policy exists"):
    check("persumi: deny wrong app db rizzfarm_dev", "deny", mk("psql -d rizzfarm_dev", cwd=persumi), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("persumi: deny inline PGDATABASE=rizzfarm_dev psql", "deny", mk("PGDATABASE=rizzfarm_dev psql", cwd=persumi), INTERACTIVE_CLI, "[no-wrong-app-db]")
    check("persumi: ask mix ecto.drop", "ask", mk("mix ecto.drop", cwd=persumi), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("persumi: ask mix ecto.reset", "ask", mk("mix ecto.reset", cwd=persumi), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("persumi: ask mix ecto.setup", "ask", mk("mix ecto.setup", cwd=persumi), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("persumi: ask mix setup", "ask", mk("mix setup", cwd=persumi), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("persumi: ask mix seed", "ask", mk("mix seed", cwd=persumi), INTERACTIVE_CLI, "[ask-db-reset-and-seeds]")
    check("persumi: allow mix do deps.get, assets.setup", "allow", mk("mix do deps.get, assets.setup", cwd=persumi), INTERACTIVE_CLI)
    check("persumi: ask mix run priv/repo/seeds.exs", "ask", mk("mix run priv/repo/seeds.exs", cwd=persumi), INTERACTIVE_CLI, "[ask-direct-seeds-script]")
    check("persumi: ask fly deploy", "ask", mk("fly deploy", cwd=persumi), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("persumi: ask fly --app=persumi deploy", "ask", mk("fly --app=persumi deploy", cwd=persumi), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("persumi: ask fly machine destroy", "ask", mk("fly machine destroy 123 --app persumi --force", cwd=persumi), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("persumi: ask fly machine --app=persumi destroy", "ask", mk("fly machine --app=persumi destroy 123", cwd=persumi), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("persumi: ask fly m destroy", "ask", mk("fly m destroy 123", cwd=persumi), INTERACTIVE_CLI, "[ask-fly-prod]")
    check("persumi: ask docker --context default compose down -v", "ask", mk("docker --context default compose down -v", cwd=persumi), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("persumi: ask docker -H=unix compose down -v", "ask", mk("docker -H=unix:///var/run/docker.sock compose down -v", cwd=persumi), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("persumi: ask docker -Hunix compose down -v", "ask", mk("docker -Hunix:///var/run/docker.sock compose down -v", cwd=persumi), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("persumi: ask docker system prune --volumes", "ask", mk("docker system prune --volumes -f", cwd=persumi), INTERACTIVE_CLI, "[ask-docker-volume-destruction]")
    check("persumi: allow mix test --exclude ci_skip", "allow", mk("mix test --exclude ci_skip", cwd=persumi), INTERACTIVE_CLI)

# 8b. Built-in hang guardrails & multi-harness protocol tests
# Rule 1: Interactive editors, monitors, pagers, Git modes (even in unguarded repo_b)
check("hang: deny vim in unguarded repo", "deny", mk("vim foo.txt", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-editor]")
check("hang: deny vim -v (Vi mode)", "deny", mk("vim -v notes.txt", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-editor]")
check("hang: deny vim -V (verbose interactive)", "deny", mk("vim -V notes.txt", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-editor]")
check("hang: deny vim -- --version", "deny", mk("vim -- --version", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-editor]")
check("hang: deny vim -- --help", "deny", mk("vim -- --help", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-editor]")
check("hang: deny nano -v (view interactive)", "deny", mk("nano -v notes.txt", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-editor]")
check("hang: allow nano -V (version)", "allow", mk("nano -V", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny bare nvim", "deny", mk("nvim foo.txt", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-editor]")
check("hang: deny bare nvim --headless", "deny", mk("nvim --headless foo.txt", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-editor]")
check("hang: deny single-window nvim --headless +q", "deny", mk("nvim --headless -o a b +q", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-editor]")
check("hang: allow nvim --version", "allow", mk("nvim --version", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow nvim --headless +qa", "allow", mk("nvim --headless '+Lazy! restore' +qa", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow vim --version", "allow", mk("vim --version", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny htop", "deny", mk("htop", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-monitor]")
check("hang: deny top on darwin", "deny", mk("top", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_PLATFORM": "darwin"}, "[hang-interactive-monitor]")
check("hang: deny top -n 1 on darwin", "deny", mk("top -n 1", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_PLATFORM": "darwin"}, "[hang-interactive-monitor]")
check("hang: deny top -l 0 on darwin", "deny", mk("top -l 0", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_PLATFORM": "darwin"}, "[hang-interactive-monitor]")
check("hang: allow top -l 1 on darwin", "allow", mk("top -l 1", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_PLATFORM": "darwin"})
check("hang: allow top -bn1 on linux", "allow", mk("top -bn1", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_PLATFORM": "linux"})
check("hang: deny bare less", "deny", mk("less README.md", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-pager]")
check("hang: deny producer | less", "deny", mk("cat README.md | less", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-pager]")
check("hang: deny less >/dev/tty", "deny", mk("less /etc/services >/dev/tty", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-pager]")
check("hang: deny less >/dev/tty | cat", "deny", mk("less /etc/services >/dev/tty | cat", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-pager]")
check("hang: allow man ls | col -b", "allow", mk("man ls | col -b", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow man ls >/tmp/ls.txt", "allow", mk("man ls >/tmp/ls.txt", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow double-quoted man arg >/tmp/ls.txt", "allow", mk('man "ls" >/tmp/ls.txt', cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny git rebase -i", "deny", mk("git rebase -i HEAD~3", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-git]")
check("hang: deny git rebase --rebase-merges -i", "deny", mk("git rebase --rebase-merges -i HEAD~2", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-git]")
check("hang: allow git rebase -Xignore-space-change main", "allow", mk("git rebase -Xignore-space-change main", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny git add -p", "deny", mk("git add -p", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-git]")
check("hang: deny git add -vp -- file", "deny", mk("git add -vp -- file", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-git]")
check("hang: allow git stash show -p", "allow", mk("git stash show -p", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow git stash list -p", "allow", mk("git stash list -p", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny git stash push -p", "deny", mk("git stash push -p", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-git]")
check("hang: deny git stash -p -- src/foo", "deny", mk("git stash -p -- src/foo", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-git]")
check("hang: allow git add file", "allow", mk("git add foo.txt", cwd=repo_b), INTERACTIVE_CLI)

# Rule 2: Unbounded follow/watch vs kill-enforced timeout/gtimeout (including global opts and --foreground/shell wrappers)
check("hang: deny tail -f", "deny", mk("tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: allow tail -n 50", "allow", mk("tail -n 50 /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny timeout 0 tail -f", "deny", mk("timeout 0 tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny timeout 10 tail -f without -k", "deny", mk("timeout 10 tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny timeout -k 0 60 tail -f", "deny", mk("timeout -k 0 60 tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny timeout --foreground -k 5 60 tail -f", "deny", mk("timeout --foreground -k 5 60 tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny timeout -k 5 60 sh -c tail -f (shell wrapper needs -s KILL)", "deny", mk("timeout -k 5 60 sh -c 'tail -f /tmp/app.log'", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: allow timeout -s KILL 60 sh -c tail -f", "allow", mk("timeout -s KILL 60 sh -c 'tail -f /tmp/app.log'", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny gtimeout --kill-after=0s 60 gh run watch", "deny", mk("gtimeout --kill-after=0s 60 gh run watch 123", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny gh run watch hint prefers non-blocking gh run view", "deny", mk("gh run watch 123", cwd=repo_b), INTERACTIVE_CLI, "non-blocking `gh run view <id>`")
check("hang: deny gh run -R o/r watch 1", "deny", mk("gh run -R o/r watch 1", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: allow timeout -k 5 60 tail -f", "allow", mk("timeout -k 5 60 tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow timeout -s KILL 30 tail -f", "allow", mk("timeout -s KILL 30 tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow gtimeout -k 5 60 gh run watch", "allow", mk("gtimeout -k 5 60 gh run watch 123", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny gtimeout unprefixed mix in repo_a", "deny", mk("gtimeout -k 5 60 mix test", cwd=repo_a), INTERACTIVE_CLI, "require-mise")
check("hang: deny docker logs -f", "deny", mk("docker logs -f web", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny docker --context default logs -f web", "deny", mk("docker --context default logs -f web", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny docker container logs -f web", "deny", mk("docker container logs -f web", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny docker compose -f dc.yml logs -f", "deny", mk("docker compose -f dc.yml logs -f", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: allow docker compose -f dc.yml logs --tail 50", "allow", mk("docker compose -f dc.yml logs --tail 50", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny kubectl logs -f", "deny", mk("kubectl logs -f pod/web", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny kubectl -n default logs -f pod/web", "deny", mk("kubectl -n default logs -f pod/web", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny kubectl --context prod get pods -w", "deny", mk("kubectl --context prod get pods -w", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: allow kubectl get pods --watch=false", "allow", mk("kubectl get pods --watch=false", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow kubectl get pods -w=false", "allow", mk("kubectl get pods -w=false", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny git rebase -S -i main", "deny", mk("git rebase -S -i main", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-git]")
check("hang: allow git rebase -Skid main (optional attached keyid)", "allow", mk("git rebase -Skid main", cwd=repo_b), INTERACTIVE_CLI)

# Rule 3: Unredirected shell backgrounding (`&`), order-dependent fds, pipelines, &&/|| lists, quotes, and reachable wait
check("hang: deny unredirected background &", "deny", mk("sleep 10 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny stdout-only redirected background &", "deny", mk("sleep 10 >/tmp/s.log &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny wrong-order 2>&1 >/dev/null &", "deny", mk("sleep 2 2>&1 >/dev/null &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny fd3 3>/dev/null 2>/dev/null & (stdout open)", "deny", mk("sleep 30 3>/dev/null 2>/dev/null &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny read-write fd2 2<>/dev/null 2>&1 & (stdout open)", "deny", mk("sleep 30 2<>/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny named-fd {fd}>&1 >/dev/null 2>&1 &", "deny", mk("sleep 5 {fd}>&1 >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny reassigned named-fd {fd}>&1 {fd}>/dev/null >/dev/null 2>&1 &", "deny", mk("sleep 2 {fd}>&1 {fd}>/dev/null >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: allow named-fd duplicating stdin {fd}<&0 >/dev/null 2>&1 &", "allow", mk("sleep 2 {fd}<&0 >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny duplicated fd3 3>&1 >/dev/null 2>&1 & (fd3 keeps tool pipe)", "deny", mk("sleep 30 3>&1 >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: allow closed duplicated fd3 3>&1 >/dev/null 2>&1 3>&- &", "allow", mk("sleep 30 3>&1 >/dev/null 2>&1 3>&- &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny fd3 re-dup 3>&1 >/dev/null 2>/dev/null 2>&3 &", "deny", mk("sleep 30 3>&1 >/dev/null 2>/dev/null 2>&3 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny cross-fd device alias 1>/dev/stderr 2>/dev/null &", "deny", mk("sleep 30 1>/dev/stderr 2>/dev/null &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny cross-fd device alias >/dev/fd/2 2>/dev/null &", "deny", mk("sleep 30 >/dev/fd/2 2>/dev/null &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny cross-fd device alias 2>/dev/stdout >/dev/null &", "deny", mk("sleep 30 2>/dev/stdout >/dev/null &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny cross-fd proc alias >/proc/self/fd/1 2>&1 &", "deny", mk("sleep 30 >/proc/self/fd/1 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny background pipeline with unredirected stage1 stderr", "deny", mk("server | cat >/tmp/x 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny background pipeline stage1 1>&2 2>/dev/null (stdout to tool stderr)", "deny", mk("sleep 30 1>&2 2>/dev/null | cat >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: allow background pipeline stage1 2>&1 | cat >/dev/null 2>&1 &", "allow", mk("sleep 30 2>&1 | cat >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow background |& pipeline redirected at final stage", "allow", mk("server |& cat >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny |& with 3>&2 (explicit redir runs before implicit 2>&1)", "deny", mk("sleep 30 3>&2 |& cat >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny |& with 1>&2 (stdout copies tool stderr before implicit 2>&1)", "deny", mk("sleep 30 1>&2 |& cat >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: allow background pipeline with all stderr redirected", "allow", mk("server 2>/tmp/err | cat >/tmp/x 2>&1 &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny backgrounded && list without outer redirect", "deny", mk("cd /tmp && sleep 3 >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny brace group with inner-only redirect (holds pipe in bash)", "deny", mk("{ sleep 100 >/dev/null 2>&1; } &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: allow brace group with outer redirect after semicolon", "allow", mk("echo hi; { sleep 100; } >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow subshell with outer redirect after newline", "allow", mk("echo hi\n( sleep 100; echo x ) >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny subshell with only first inner cmd redirected", "deny", mk("( sleep 1 >/dev/null 2>&1; sleep 100 ) &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny brace group with only first inner cmd redirected", "deny", mk("{ sleep 1 >/dev/null 2>&1; sleep 100; } &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny subshell && chain with only inner redirect", "deny", mk("( cd app && npm install >/dev/null 2>&1 && npm run dev ) &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny subshell with inner redirect + tail -f", "deny", mk("( echo hi >/dev/null 2>&1; tail -f x ) &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny subshell redirected to /dev/tty &", "deny", mk("( sleep 100 ) >/dev/tty &", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: allow wrapped redirected backgrounded && list", "allow", mk("( cd /tmp && sleep 3 ) </dev/null >/dev/null 2>&1 &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow single-cmd redirected subshell &", "allow", mk("( sleep 100 >/dev/null 2>&1 ) &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow fully redirected background &", "allow", mk("sleep 10 </dev/null >/tmp/s.log 2>&1 &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow double-quoted redirected background &", "allow", mk('nohup ./server "arg" </dev/null >/tmp/s.log 2>&1 &', cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow fully redirected background tail -f", "allow", mk("tail -f /tmp/app.log </dev/null >/tmp/out 2>&1 &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow &>/tmp/s.log background &", "allow", mk("sleep 10 &>/tmp/s.log &", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow self-joining background batch with bare wait", "allow", mk("echo a & echo b & wait", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow single background job with double-quoted wait \"$!\"", "allow", mk('sleep 1 & wait "$!"', cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny single background job with single-quoted wait '$!'", "deny", mk("sleep 30 & wait '$!'", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny quoted command \"wait\" '$!'", "deny", mk('sleep 30 & "wait" \'$!\'', cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny quoted command 'wait' '$!'", "deny", mk("sleep 30 & 'wait' '$!'", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny case-arm exit before wait (single line)", "deny", mk("sleep 5 & case x in x) exit;; esac; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny case-arm exit before wait (multiline)", "deny", mk("sleep 5 & case x in\nx) exit ;;\nesac\nwait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny case-arm parenthesized return before wait", "deny", mk("sleep 5 & case x in a) echo;; (x) return 1;; esac; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny case-arm inside brace group with alternation exit before wait", "deny", mk("sleep 2 & { case x in a|x) exit;; esac; }; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny case-arm brace group exit before wait", "deny", mk("sleep 2 & case x in x) { exit; };; esac; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny case-arm leading redirect exit before wait", "deny", mk("sleep 2 & case x in x) > /dev/null exit;; esac; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny case with newline in before exit and wait", "deny", mk("sleep 2 & case x\nin x) exit;; esac; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny builtin exit before wait", "deny", mk("sleep 5 & builtin exit; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: allow command -v exit before wait (lookup only)", "allow", mk("sleep 2 & command -v exit; wait", cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow case without exit before wait", "allow", mk("sleep 5 & case x in x) echo hi;; esac; wait", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny two-job batch with wait $! (only joins second job)", "deny", mk("echo a & echo b & wait $!", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny wait -n in two-job batch", "deny", mk("sleep 30 & sleep 1 & wait -n", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny conditional wait after false && wait", "deny", mk("sleep 5 & false && wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny unreachable wait after exit 0", "deny", mk("sleep 30 & exit 0; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny conditional exit before wait (true && exit)", "deny", mk("sleep 30 & true && exit; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny conditional exit before wait (test || exit 1)", "deny", mk("sleep 5 & test -f x || exit 1; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny if-block exit before wait", "deny", mk("sleep 5 & if true; then exit; fi; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny brace-group exit before wait", "deny", mk("sleep 5 & { exit; }; wait", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny piped wait (child shell)", "deny", mk("sleep 30 & wait | cat", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny wait inside if false", "deny", mk("sleep 100 & if false; then wait; fi", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny multi-stmt wait inside if false", "deny", mk("sleep 30 & if false; then echo started; wait; fi", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: deny multiline wait inside if false", "deny", mk("sleep 30 & if false; then\nwait\nfi", cwd=repo_b), INTERACTIVE_CLI, "[hang-unredirected-bg]")
check("hang: allow wait after closed if block", "allow", mk("sleep 5 & if true; then echo hi; fi; wait", cwd=repo_b), INTERACTIVE_CLI)

# Foreground-only exemptions (detached tmux, tmux send-keys, run_in_background, Gemini is_background) while still enforcing repo guardrails
check("hang: allow tmux new-session -d tail -f", "allow", mk("tmux new-session -d 'tail -f /tmp/app.log'", cwd=repo_b), INTERACTIVE_CLI)
check("hang: deny attached tmux new-session -sdev tail -f", "deny", mk("tmux new-session -sdev 'tail -f /tmp/app.log'", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny attached tmux new-session -As dev tail -f", "deny", mk("tmux new-session -As dev tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny attached tmux new-session -f active tail -f", "deny", mk("tmux new-session -f active tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: tmux new-session -ds x still enforces repo_a policy", "deny", mk("tmux new-session -ds x mix test", cwd=repo_a), INTERACTIVE_CLI, "[require-mise]")
check("hang: deny attached tmux new-session unquoted tail -f", "deny", mk("tmux new-session tail -f /tmp/app.log", cwd=repo_b), INTERACTIVE_CLI, "[hang-unbounded-watch]")
check("hang: deny attached tmux new-session top", "deny", mk("tmux new-session 'top'", cwd=repo_b), INTERACTIVE_CLI, "[hang-interactive-monitor]")
check("hang: allow tmux send-keys nvim", "allow", mk("tmux send-keys -t dev 'nvim foo.txt' Enter", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_TMUX_PANE_PATH": repo_b})
check("hang: tmux send-keys still enforces repo_a policy", "deny", mk("tmux send-keys -t dev 'mise exec -- mix ecto.drop' Enter", cwd=repo_b), {**INTERACTIVE_CLI, "PRE_TOOL_GUARD_TMUX_PANE_PATH": repo_a}, "[no-ecto-drop]")
bg_tail = {"tool_name": "Bash", "cwd": repo_b, "permission_mode": "default", "tool_input": {"command": "tail -f /tmp/app.log", "run_in_background": True}}
check("hang: allow run_in_background tail -f", "allow", bg_tail, INTERACTIVE_CLI)
bg_drop = {"tool_name": "Bash", "cwd": repo_a, "permission_mode": "default", "tool_input": {"command": "mise exec -- mix ecto.drop", "run_in_background": True}}
check("hang: run_in_background still enforces repo_a policy", "deny", bg_drop, INTERACTIVE_CLI, "[no-ecto-drop]")

# Data commands & quoted heredocs do not false-trigger hang rules
check("hang: allow rg mentioning tail -f", "allow", mk('rg "tail -f" README.md', cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow echo mentioning vim", "allow", mk('echo "vim && gh run watch"', cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow git commit -m mentioning less", "allow", mk('git commit -m "avoid less and tail -f"', cwd=repo_b), INTERACTIVE_CLI)
check("hang: allow cat quoted heredoc mentioning nvim", "allow", mk("cat <<'EOF'\nnvim foo\ntail -f bar\nEOF", cwd=repo_b), INTERACTIVE_CLI)

# Multi-harness protocol tests: Gemini BeforeTool + dir_path + is_background, Codex PreToolUse + fail-closed ask/malformed, launch errors
def mk_gemini(cmd, cwd=repo_b, dir_path=None, is_background=False):
    ti = {"command": cmd}
    if dir_path is not None:
        ti["dir_path"] = dir_path
    if is_background:
        ti["is_background"] = True
    return {"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "cwd": cwd, "tool_input": ti}

check("gemini: allow harmless command", "allow", mk_gemini("ls -la", cwd=repo_b), {}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow is_background tail -f", "allow", mk_gemini("tail -f /tmp/x", cwd=repo_b, is_background=True), {}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny built-in hang tail -f", "deny", mk_gemini("tail -f /tmp/x", cwd=repo_b), {}, "[hang-unbounded-watch]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: dir_path resolves guarded repo_a policy", "deny", mk_gemini("mix test", cwd=repo_b, dir_path=repo_a), {}, "[require-mise]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: ask fails closed to deny even with inherited Claude CLI env", "deny", mk_gemini("mise exec -- mix hourbun.restore a.dump", cwd=repo_a), INTERACTIVE_CLI, "[ask-restore]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny bare git commit without GIT_EDITOR", "deny", mk_gemini("git commit", cwd=repo_b), {"GIT_EDITOR": ""}, "[hang-interactive-git]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow git commit -m", "allow", mk_gemini('git commit -m "ok"', cwd=repo_b), {"GIT_EDITOR": ""}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow git commit -u -m", "allow", mk_gemini('git commit -u -m "ok"', cwd=repo_b), {"GIT_EDITOR": ""}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow git commit -am", "allow", mk_gemini('git commit -am "ok"', cwd=repo_b), {"GIT_EDITOR": ""}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny GIT_EDITOR=vim git commit -m msg --edit", "deny", mk_gemini("GIT_EDITOR=vim git commit -m msg --edit", cwd=repo_b), {"GIT_EDITOR": ""}, "[hang-interactive-git]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow GIT_EDITOR=vim git commit -m msg --edit --no-edit", "allow", mk_gemini("GIT_EDITOR=vim git commit -m msg --edit --no-edit", cwd=repo_b), {"GIT_EDITOR": ""}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny GIT_EDITOR=vim git -c core.editor=true commit (GIT_EDITOR beats core.editor)", "deny", mk_gemini("GIT_EDITOR=vim git -c core.editor=true commit", cwd=repo_b), {"GIT_EDITOR": ""}, "[hang-interactive-git]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow git -c core.editor=true commit when GIT_EDITOR unset", "allow", mk_gemini("git -c core.editor=true commit", cwd=repo_b), {"GIT_EDITOR": ""}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny git commit --squash HEAD without --no-edit", "deny", mk_gemini("git commit --squash HEAD", cwd=repo_b), {"GIT_EDITOR": ""}, "[hang-interactive-git]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny GIT_EDITOR=vim git commit -S0xCAFEBABE (signing key not -C/-F)", "deny", mk_gemini("GIT_EDITOR=vim git commit -S0xCAFEBABE", cwd=repo_b), {"GIT_EDITOR": ""}, "[hang-interactive-git]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny git commit -Smykey (signing key not -m)", "deny", mk_gemini("git commit -Smykey", cwd=repo_b), {"GIT_EDITOR": ""}, "[hang-interactive-git]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow git commit -Srelease --no-edit (signing key not -e)", "allow", mk_gemini("git commit -Srelease --no-edit", cwd=repo_b), {"GIT_EDITOR": ""}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny git commit under TERM=dumb with VISUAL=true EDITOR=vim", "deny", mk_gemini("git commit", cwd=repo_b), {"GIT_EDITOR": "", "TERM": "dumb", "VISUAL": "true", "EDITOR": "vim"}, "[hang-interactive-git]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny git commit under unset TERM with VISUAL=true EDITOR=vim", "deny", mk_gemini("git commit", cwd=repo_b), {"GIT_EDITOR": "", "VISUAL": "true", "EDITOR": "vim"}, "[hang-interactive-git]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow git commit under empty TERM='' with VISUAL=true EDITOR=vim", "allow", mk_gemini("git commit", cwd=repo_b), {"GIT_EDITOR": "", "TERM": "", "VISUAL": "true", "EDITOR": "vim"}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: deny git commit under ambiguous TERM=dumb TERM=$FOO with VISUAL=vim EDITOR=true", "deny", mk_gemini("TERM=dumb TERM=$FOO git commit", cwd=repo_b), {"GIT_EDITOR": "", "TERM": "xterm", "VISUAL": "vim", "EDITOR": "true"}, "[hang-interactive-git]", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow inline GIT_EDITOR=true git commit -m ok", "allow", mk_gemini("GIT_EDITOR=true git commit -m ok", cwd=repo_b), {"GIT_EDITOR": ""}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: allow inline GIT_EDITOR=true git commit", "allow", mk_gemini("GIT_EDITOR=true git commit", cwd=repo_b), {"GIT_EDITOR": ""}, cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: malformed JSON emits Gemini deny JSON", "deny", "{not valid json", {}, "malformed", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: empty input fails closed", "deny", "", {}, "empty", cli_args=["--harness", "gemini"], protocol="gemini")
check("gemini: blank command fails closed with --harness gemini", "deny", mk_gemini("   ", cwd=repo_b), {}, "blank", cli_args=["--harness", "gemini"], protocol="gemini")

t3_attended_env = {"CLAUDE_CODE_ENTRYPOINT": "t3-code", "CLAUDE_CODE_SESSION_ATTENDED": "1"}
check("codex: ask fails closed to deny even under inherited Claude+T3 attended env", "deny", mk("mise exec -- mix hourbun.restore a.dump", cwd=repo_a, mode="default"), t3_attended_env, "[ask-restore]", cli_args=["--harness", "codex"], protocol="codex")
check("codex: enforce repo_a deny & require-mise", "deny", mk("mix test", cwd=repo_a), t3_attended_env, "[require-mise]", cli_args=["--harness", "codex"], protocol="codex")
check("codex: deny built-in hang tail -f", "deny", mk("tail -f /tmp/x", cwd=repo_b), t3_attended_env, "[hang-unbounded-watch]", cli_args=["--harness", "codex"], protocol="codex")
check("codex: non-string command fails closed", "deny", {"tool_name": "Bash", "cwd": repo_b, "tool_input": {"command": 42}}, t3_attended_env, "string", cli_args=["--harness", "codex"], protocol="codex")
check("claude: missing tool_input fails closed with --harness claude", "deny", {"tool_name": "Bash", "cwd": repo_b}, INTERACTIVE_CLI, "tool_input", cli_args=["--harness", "claude"], protocol="claude")

# Antigravity PreToolUse protocol tests (camelCase toolCall.args.CommandLine, strict protojson output, IsDaemon, Cwd, workspacePaths)
def mk_agy(cmd, cwd=repo_b, tool_name="run_command", is_daemon=None, args_cwd=None, workspace_paths=None):
    args = {"CommandLine": cmd}
    if is_daemon is not None:
        args["IsDaemon"] = is_daemon
    if args_cwd is not None:
        args["Cwd"] = args_cwd
    p = {
        "hookEventName": "PreToolUse",
        "toolCall": {"id": "toolu_01", "name": tool_name, "args": args},
    }
    if cwd is not None:
        p["cwd"] = cwd
    if workspace_paths is not None:
        p["workspacePaths"] = workspace_paths
    return p

check("antigravity: allow harmless run_command (neutral empty stdout)", "allow", mk_agy("ls -la", cwd=repo_b), {}, cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: auto-detect payload without --harness", "deny", mk_agy("tail -f /tmp/x", cwd=repo_b), {}, "[hang-unbounded-watch]", protocol="antigravity")
check("antigravity: auto-detect PreToolUse missing toolCall fails closed", "deny", {"hookEventName": "PreToolUse", "cwd": repo_b}, {}, "toolCall", protocol="antigravity")
check("antigravity: deny built-in hang tail -f", "deny", mk_agy("tail -f /tmp/x", cwd=repo_b), {}, "[hang-unbounded-watch]", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: allow IsDaemon=True tail -f", "allow", mk_agy("tail -f /tmp/x", cwd=repo_b, is_daemon=True), {}, cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: deny non-boolean IsDaemon='true' tail -f", "deny", mk_agy("tail -f /tmp/x", cwd=repo_b, is_daemon="true"), {}, "[hang-unbounded-watch]", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: IsDaemon=True still enforces repo_a policy", "deny", mk_agy("mise exec -- mix ecto.drop", cwd=repo_a, is_daemon=True), {}, "[no-ecto-drop]", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: enforce repo_a require-mise", "deny", mk_agy("mix test", cwd=repo_a), {}, "[require-mise]", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: args.Cwd resolves guarded repo_a policy", "deny", mk_agy("mix test", cwd=repo_b, args_cwd=repo_a), {}, "[require-mise]", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: absolute args.Cwd works when payload cwd/workspacePaths omitted", "deny", mk_agy("mix test", cwd=None, args_cwd=repo_a), {}, "[require-mise]", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: missing cwd and workspacePaths fails closed (no os.getcwd fallback)", "deny", mk_agy("ls -la", cwd=None), {}, "execution directory", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: relative payload cwd fails closed", "deny", mk_agy("ls -la", cwd="rel/dir"), {}, "absolute", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: tilde payload cwd fails closed", "deny", mk_agy("ls -la", cwd="~/project"), {}, "absolute", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: tilde workspacePaths[0] fails closed", "deny", mk_agy("ls -la", cwd=None, workspace_paths=["~/project"]), {}, "execution directory", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: URI args.Cwd fails closed", "deny", mk_agy("ls -la", cwd=repo_b, args_cwd="file:///tmp"), {}, "Cannot resolve", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: env-var args.Cwd fails closed", "deny", mk_agy("ls -la", cwd=repo_b, args_cwd="/tmp/$HOME"), {}, "Cannot resolve", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: non-absolute workspacePaths[0] URI fails closed", "deny", mk_agy("ls -la", cwd=None, workspace_paths=["file:///tmp/x"]), {}, "execution directory", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: workspacePaths fallback resolves repo_a policy when cwd omitted", "deny", mk_agy("mix test", cwd=None, workspace_paths=[repo_a]), {}, "[require-mise]", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: ask fails closed to deny even with inherited Claude+T3 attended env", "deny", mk_agy("mise exec -- mix hourbun.restore a.dump", cwd=repo_a), t3_attended_env, "[ask-restore]", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: allow non-shell tool without CommandLine when matcher is broad", "allow", {"hookEventName": "PreToolUse", "cwd": repo_a, "toolCall": {"id": "toolu_02", "name": "read_file", "args": {"Path": "/tmp/a"}}}, {}, cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: evaluate non-run_command tool when CommandLine is present", "deny", mk_agy("mix test", cwd=repo_a, tool_name="run_terminal_cmd"), {}, "[require-mise]", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: deny oversized padded CommandLine before hook timeout", "deny", mk_agy("echo " + ("a " * 35000) + "; mix ecto.drop", cwd=repo_a), {}, "size limit", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("claude: large 70KB heredoc is not blocked by Antigravity-only size cap", "allow", mk("cat <<'EOF'\n" + ("x" * 70000) + "\nEOF", cwd=repo_b), INTERACTIVE_CLI, cli_args=["--harness", "claude"], protocol="claude")
check("antigravity: malformed JSON emits strict Antigravity deny JSON", "deny", "{not valid json", {}, "malformed", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: empty input fails closed", "deny", "", {}, "empty", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: missing toolCall fails closed", "deny", {"hookEventName": "PreToolUse", "cwd": repo_b}, {}, "toolCall", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: blank CommandLine fails closed", "deny", mk_agy("   ", cwd=repo_b), {}, "blank", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: non-string CommandLine fails closed", "deny", mk_agy(123, cwd=repo_b), {}, "string", cli_args=["--harness", "antigravity"], protocol="antigravity")
check("antigravity: unknown CLI flag emits strict Antigravity deny JSON", "deny", mk_agy("ls", cwd=repo_b), {}, "unrecognized CLI argument", cli_args=["--harness", "antigravity", "--verbose"], protocol="antigravity")

# Fail-closed exit code 2 on missing python3 (non-Antigravity) and strict JSON exit-0 deny on Antigravity (including noisy stdin-draining shim, missing timeout supervisor, SIGTERM interruption, and cumulative deadline)
for label, args_l in [
    ("missing python3 --harness antigravity", ["--harness", "antigravity"]),
    ("missing python3 --harness=Antigravity", ["--harness=Antigravity"]),
]:
    rc_miss_agy = subprocess.run([hook, *args_l], input="{}", text=True, capture_output=True, env={"PATH": "/nonexistent", "PRE_TOOL_GUARD_NO_PYTHON_FALLBACK": "1"})
    try:
        agy_miss_json = json.loads(rc_miss_agy.stdout.strip())
    except Exception:
        agy_miss_json = {}
    if rc_miss_agy.returncode == 0 and agy_miss_json.get("decision") == "deny" and "python3" in agy_miss_json.get("reason", "") and set(agy_miss_json.keys()) == {"decision", "reason"}:
        passed += 1
    else:
        failed += 1
        print(f"FAIL [{label}]: rc={rc_miss_agy.returncode} stdout={rc_miss_agy.stdout!r} stderr={rc_miss_agy.stderr!r}")

# Missing timeout supervisor fails closed with strict deny JSON
rc_no_to = subprocess.run([hook, "--harness", "antigravity"], input="{}", text=True, capture_output=True, env={"PATH": os.environ.get("PATH", ""), "PRE_TOOL_GUARD_NO_TIMEOUT_SUPERVISOR": "1"})
try:
    no_to_json = json.loads(rc_no_to.stdout.strip())
except Exception:
    no_to_json = {}
if rc_no_to.returncode == 0 and no_to_json.get("decision") == "deny" and "timeout supervisor" in no_to_json.get("reason", "") and set(no_to_json.keys()) == {"decision", "reason"}:
    passed += 1
else:
    failed += 1
    print(f"FAIL [antigravity missing timeout supervisor fail-closed]: rc={rc_no_to.returncode} stdout={rc_no_to.stdout!r}")

shim_dir = os.path.join(tmp_base, "broken_py_shim")
os.makedirs(shim_dir, exist_ok=True)
shim_py = os.path.join(shim_dir, "python3")
with open(shim_py, "w", encoding="utf-8") as f:
    f.write("#!/bin/sh\n/bin/cat >/dev/null\necho 'partial-garbage-from-shim'\nexit 1\n")
os.chmod(shim_py, 0o755)
# 1) Noisy stdin-draining broken shim with no fallback: stdout must be pure strict deny JSON
rc_shim = subprocess.run([hook, "--harness", "antigravity"], input="{}", text=True, capture_output=True, env={"PATH": shim_dir, "PRE_TOOL_GUARD_NO_PYTHON_FALLBACK": "1"})
try:
    shim_json = json.loads(rc_shim.stdout.strip())
except Exception:
    shim_json = {}
if rc_shim.returncode == 0 and shim_json.get("decision") == "deny" and set(shim_json.keys()) == {"decision", "reason"}:
    passed += 1
else:
    failed += 1
    print(f"FAIL [antigravity noisy broken shim fail-closed]: rc={rc_shim.returncode} stdout={rc_shim.stdout!r} stderr={rc_shim.stderr!r}")

# 2) Noisy stdin-draining broken shim followed by real fallback interpreter: fallback must receive full replayed stdin and emit pure strict deny JSON
rc_shim_fb = subprocess.run([hook, "--harness", "antigravity"], input=json.dumps(mk_agy("tail -f /tmp/x", cwd=repo_b)), text=True, capture_output=True, env={"PATH": shim_dir})
try:
    shim_fb_json = json.loads(rc_shim_fb.stdout.strip())
except Exception:
    shim_fb_json = {}
if rc_shim_fb.returncode == 0 and shim_fb_json.get("decision") == "deny" and "[hang-unbounded-watch]" in shim_fb_json.get("reason", "") and set(shim_fb_json.keys()) == {"decision", "reason"}:
    passed += 1
else:
    failed += 1
    print(f"FAIL [antigravity noisy shim fallback preserves stdin/stdout]: rc={rc_shim_fb.returncode} stdout={rc_shim_fb.stdout!r} stderr={rc_shim_fb.stderr!r}")

# 3) Hard supervisor deadline on hanging interpreter: must emit pure strict deny JSON with exit 0
hang_dir = os.path.join(tmp_base, "hang_py_shim")
os.makedirs(hang_dir, exist_ok=True)
hang_py = os.path.join(hang_dir, "python3")
with open(hang_py, "w", encoding="utf-8") as f:
    f.write("#!/bin/sh\ntrap '' TERM\n/bin/sleep 10\n")
os.chmod(hang_py, 0o755)
rc_hang = subprocess.run([hook, "--harness", "antigravity"], input="{}", text=True, capture_output=True, env={"PATH": f"{hang_dir}:{os.environ.get('PATH', '')}", "PRE_TOOL_GUARD_DEADLINE_SEC": "1", "PRE_TOOL_GUARD_NO_PYTHON_FALLBACK": "1"})
try:
    hang_json = json.loads(rc_hang.stdout.strip())
except Exception:
    hang_json = {}
if rc_hang.returncode == 0 and hang_json.get("decision") == "deny" and "deadline" in hang_json.get("reason", "") and set(hang_json.keys()) == {"decision", "reason"}:
    passed += 1
else:
    failed += 1
    print(f"FAIL [antigravity hard deadline supervisor]: rc={rc_hang.returncode} stdout={rc_hang.stdout!r} stderr={rc_hang.stderr!r}")

# 4) Cumulative monotonic deadline across stdin buffering (1.0s) + interpreter (1.5s) under 2s shared budget:
#    Stage 1 finishes inside 2s, Stage 2 starts (writes marker) and would finish inside a fresh 2s budget,
#    but ONE shared 2s supervisor kills it and emits strict deny JSON.
cum_dir = os.path.join(tmp_base, "cum_shim")
os.makedirs(cum_dir, exist_ok=True)
cum_marker = os.path.join(tmp_base, "cum_stage2_started")
cum_py = os.path.join(cum_dir, "python3")
with open(cum_py, "w", encoding="utf-8") as f:
    f.write(f"#!/bin/sh\n/usr/bin/touch '{cum_marker}'\n/bin/sleep 1.8\nexit 0\n")
os.chmod(cum_py, 0o755)
cum_proc = subprocess.Popen(
    [hook, "--harness", "antigravity"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
    env={"PATH": f"{cum_dir}:{os.environ.get('PATH', '')}", "PRE_TOOL_GUARD_DEADLINE_SEC": "2", "PRE_TOOL_GUARD_NO_PYTHON_FALLBACK": "1"},
)
time.sleep(1.0)
try:
    cum_proc.stdin.write("{}")
    cum_proc.stdin.close()
except BrokenPipeError:
    pass
cum_proc.stdin = None
try:
    cum_out, cum_err = cum_proc.communicate(timeout=4)
    cum_json = json.loads(cum_out.strip()) if cum_out.strip() else {}
except Exception as exc:
    cum_out, cum_err, cum_json = "", str(exc), {}
if cum_proc.returncode == 0 and os.path.exists(cum_marker) and cum_json.get("decision") == "deny" and "deadline" in cum_json.get("reason", "") and set(cum_json.keys()) == {"decision", "reason"}:
    passed += 1
else:
    failed += 1
    print(f"FAIL [antigravity shared cumulative deadline]: rc={cum_proc.returncode} marker={os.path.exists(cum_marker)} stdout={cum_out!r} stderr={cum_err!r}")

# 5) Leading-zero / zero / out-of-range PRE_TOOL_GUARD_DEADLINE_SEC ('08', '0', '99') must clamp to default 7s
spy_dir = os.path.join(tmp_base, "spy_timeout")
os.makedirs(spy_dir, exist_ok=True)
spy_log = os.path.join(tmp_base, "spy_timeout.log")
real_to = next(p for p in ("/opt/homebrew/bin/timeout", "/usr/local/bin/timeout", "/usr/bin/timeout") if os.path.exists(p))
spy_to = os.path.join(spy_dir, "timeout")
with open(spy_to, "w", encoding="utf-8") as f:
    f.write(f"#!/bin/sh\necho \"$1 $2 $3\" > '{spy_log}'\nexec '{real_to}' \"$@\"\n")
os.chmod(spy_to, 0o755)
for bad_dl in ("08", "0", "99"):
    if os.path.exists(spy_log):
        os.unlink(spy_log)
    rc_oct = subprocess.run([hook, "--harness", "antigravity"], input=json.dumps(mk_agy("tail -f /tmp/x", cwd=repo_b)), text=True, capture_output=True, env={"PATH": f"{spy_dir}:{os.environ.get('PATH', '')}", "PRE_TOOL_GUARD_DEADLINE_SEC": bad_dl})
    try:
        oct_json = json.loads(rc_oct.stdout.strip())
    except Exception:
        oct_json = {}
    logged_args = open(spy_log, encoding="utf-8").read().strip() if os.path.exists(spy_log) else ""
    if rc_oct.returncode == 0 and logged_args == "-s KILL 7" and oct_json.get("decision") == "deny" and "[hang-unbounded-watch]" in oct_json.get("reason", "") and set(oct_json.keys()) == {"decision", "reason"}:
        passed += 1
    else:
        failed += 1
        print(f"FAIL [antigravity invalid deadline {bad_dl!r}]: rc={rc_oct.returncode} logged={logged_args!r} stdout={rc_oct.stdout!r}")

# 6) SIGTERM delivered to launcher mid-run must interrupt promptly (< 2s vs 5s deadline), emit strict deny JSON, AND kill worker process group
worker_pid_file = os.path.join(tmp_base, "sig_worker.pid")
sig_dir = os.path.join(tmp_base, "sig_hang_shim")
os.makedirs(sig_dir, exist_ok=True)
sig_py = os.path.join(sig_dir, "python3")
with open(sig_py, "w", encoding="utf-8") as f:
    f.write(f"#!/bin/sh\necho $$ > '{worker_pid_file}'\ntrap '' TERM\n/bin/sleep 10\n")
os.chmod(sig_py, 0o755)
t_sig0 = time.perf_counter()
sig_proc = subprocess.Popen([hook, "--harness", "antigravity"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={"PATH": f"{sig_dir}:{os.environ.get('PATH', '')}", "PRE_TOOL_GUARD_DEADLINE_SEC": "5", "PRE_TOOL_GUARD_NO_PYTHON_FALLBACK": "1"})
sig_proc.stdin.write(json.dumps(mk_agy("tail -f /tmp/x", cwd=repo_b)))
sig_proc.stdin.close()
sig_proc.stdin = None
for _ in range(30):
    if os.path.exists(worker_pid_file) and open(worker_pid_file).read().strip().isdigit():
        break
    time.sleep(0.05)
sig_proc.terminate()
try:
    sig_out, sig_err = sig_proc.communicate(timeout=3)
    sig_elapsed = time.perf_counter() - t_sig0
    sig_json = json.loads(sig_out.strip()) if sig_out.strip() else {}
except subprocess.TimeoutExpired:
    sig_proc.kill()
    sig_proc.communicate()
    sig_out, sig_err, sig_elapsed, sig_json = "", "TimeoutExpired", 99.0, {}
except Exception as exc:
    sig_out, sig_err, sig_elapsed, sig_json = "", str(exc), 99.0, {}
time.sleep(0.1)
worker_dead = False
if os.path.exists(worker_pid_file):
    wpid = int(open(worker_pid_file).read().strip())
    try:
        os.kill(wpid, 0)
        os.kill(wpid, 9)
    except ProcessLookupError:
        worker_dead = True
if sig_proc.returncode == 0 and sig_elapsed < 2.0 and worker_dead and sig_json.get("decision") == "deny" and "interrupted" in sig_json.get("reason", "") and set(sig_json.keys()) == {"decision", "reason"}:
    passed += 1
else:
    failed += 1
    print(f"FAIL [antigravity prompt SIGTERM fail-closed]: rc={sig_proc.returncode} elapsed={sig_elapsed:.2f}s worker_dead={worker_dead} stdout={sig_out!r} stderr={sig_err!r}")

rc_miss = subprocess.run([hook, "--harness", "gemini"], input="{}", text=True, capture_output=True, env={"PATH": "/nonexistent", "PRE_TOOL_GUARD_NO_PYTHON_FALLBACK": "1"})
if rc_miss.returncode == 2 and "python3 not found" in rc_miss.stderr:
    passed += 1
else:
    failed += 1
    print(f"FAIL [missing python3 fail-closed]: rc={rc_miss.returncode} stderr={rc_miss.stderr!r}")

rc_bad_h = subprocess.run([hook, "--harness", "unknown"], input="{}", text=True, capture_output=True)
if rc_bad_h.returncode == 2:
    passed += 1
else:
    failed += 1
    print(f"FAIL [invalid --harness fail-closed]: rc={rc_bad_h.returncode} stderr={rc_bad_h.stderr!r}")

# 9. Latency budget (< 50ms average across 5 ordinary runs)
times = [check(f"latency run {i}", "allow", mk("mise exec -- mix test"), INTERACTIVE_CLI) for i in range(5)]
avg_ms = sum(times) / len(times)
if avg_ms >= 50.0:
    failed += 1
    print(f"FAIL [latency]: avg {avg_ms:.1f}ms exceeded 50ms budget")
else:
    passed += 1

print(f"pre-tool-guard tests: {passed} passed, {failed} failed (avg {avg_ms:.1f}ms)")
sys.exit(0 if failed == 0 else 1)
PY
