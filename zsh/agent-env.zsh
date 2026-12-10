# Agent-scoped non-interactive environment defaults for Zsh.
# Pure Zsh (zero forks on the human shell fast path) and set -u safe.

dotfiles_keep_interactive_env() {
  [[ -n "${DOTFILES_KEEP_INTERACTIVE_ENV:-}" && "${DOTFILES_KEEP_INTERACTIVE_ENV:-}" != "0" ]]
}

dotfiles_is_agent_shell() {
  if dotfiles_keep_interactive_env; then
    return 1
  fi
  [[ -n "${ANTIGRAVITY_AGENT:-}" \
    || -n "${CLAUDECODE:-}" \
    || -n "${CLAUDE_CODE_ENTRYPOINT:-}" \
    || -n "${CODEX_THREAD_ID:-}" \
    || -n "${CODEX_SANDBOX:-}" \
    || -n "${CODEX_CI:-}" \
    || -n "${GEMINI_CLI:-}" \
    || -n "${GROK_CLI:-}" \
    || -n "${GROK_AGENT:-}" \
    || -n "${PASEO_AGENT_ID:-}" \
    || -n "${ORCA_STRUCTURED_SESSION:-}" \
    || -n "${ORCA_AGENT_SESSION_ID:-}" \
    || -n "${ORCA_AGENT_LAUNCH:-}" \
    || -n "${ORCA_AGENT_LAUNCH_TOKEN:-}" ]]
}

dotfiles_append_homebrew_path() {
  local -a brew_dirs
  local dir

  if [[ -n "${DOTFILES_HOMEBREW_BIN_DIRS:-}" ]]; then
    brew_dirs=(${(s/:/)DOTFILES_HOMEBREW_BIN_DIRS})
  else
    brew_dirs=(/opt/homebrew/bin /usr/local/bin /home/linuxbrew/.linuxbrew/bin)
  fi

  for dir in "${brew_dirs[@]}"; do
    [[ -n "$dir" && -d "$dir" ]] || continue
    case ":${PATH:-}:" in
      *":$dir:"*) ;;
      *) PATH="${PATH:+${PATH}:}$dir" ;;
    esac
  done
  export PATH
}

dotfiles_apply_agent_env() {
  local root="${1:-}"
  if [[ -z "$root" || ! -f "$root/ai/shared/agent-env-common.sh" ]]; then
    root="$HOME/.dotfiles"
  fi

  if dotfiles_keep_interactive_env; then
    export EDITOR='nvim'
    export VISUAL='nvim'
    export PAGER='less'
    unset GIT_PAGER MANPAGER GH_PAGER AWS_PAGER PSQL_PAGER \
      GIT_TERMINAL_PROMPT GIT_MERGE_AUTOEDIT GH_PROMPT_DISABLED \
      SSH_ASKPASS_REQUIRE GIT_EDITOR HOMEBREW_NO_AUTO_UPDATE HOMEBREW_NO_ENV_HINTS
    if [[ -n "${DOTFILES_AGENT_SET_GIT_SSH_COMMAND:-}" \
      && "${GIT_SSH_COMMAND:-}" == "${DOTFILES_AGENT_SET_GIT_SSH_COMMAND:-}" ]]; then
      unset GIT_SSH_COMMAND
    fi
    unset DOTFILES_AGENT_SET_GIT_SSH_COMMAND
    return 0
  fi

  if ! dotfiles_is_agent_shell; then
    return 0
  fi

  dotfiles_append_homebrew_path

  if [[ -f "$root/ai/shared/agent-env-common.sh" ]]; then
    source "$root/ai/shared/agent-env-common.sh"
  fi
  if [[ -f "$root/ai/shared/agent-env-editors.sh" ]]; then
    source "$root/ai/shared/agent-env-editors.sh"
  fi

  if [[ -z "${GIT_SSH_COMMAND+x}" ]]; then
    export GIT_SSH_COMMAND='ssh -o BatchMode=yes'
    export DOTFILES_AGENT_SET_GIT_SSH_COMMAND="$GIT_SSH_COMMAND"
  fi
}

_dotfiles_agent_env_root="${${(%):-%N}:A:h:h}"
dotfiles_apply_agent_env "$_dotfiles_agent_env_root"
unset _dotfiles_agent_env_root
