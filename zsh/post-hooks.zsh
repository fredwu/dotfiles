unsetopt correct
unsetopt correct_all

if ! { typeset -f dotfiles_is_agent_shell >/dev/null 2>&1 && dotfiles_is_agent_shell; }; then
  for brew_binary in /opt/homebrew/bin/brew /home/linuxbrew/.linuxbrew/bin/brew; do
    if [[ -x "$brew_binary" ]]; then
      eval "$("$brew_binary" shellenv)"
      break
    fi
  done
  unset brew_binary
fi

if command -v direnv >/dev/null; then
  eval "$(direnv hook zsh)"
fi

if command -v mise >/dev/null; then
  eval "$(mise activate zsh)"
fi

if command -v fzf >/dev/null; then
  source <(fzf --zsh)
fi

if command -v zoxide >/dev/null; then
  eval "$(zoxide init zsh)"
fi

if ! { typeset -f dotfiles_is_agent_shell >/dev/null 2>&1 && dotfiles_is_agent_shell; } && command -v ssh-agent >/dev/null; then
  eval "$(ssh-agent -s)" &>/dev/null
  grep -slR "PRIVATE" ~/.ssh | xargs ssh-add &>/dev/null
fi

# The following lines have been added by Docker Desktop to enable Docker CLI completions.
fpath=(/Users/fredwu/.docker/completions $fpath)
if ! { typeset -f dotfiles_is_agent_shell >/dev/null 2>&1 && dotfiles_is_agent_shell; }; then
  autoload -Uz compinit
  compinit
fi
# End of Docker CLI completions
