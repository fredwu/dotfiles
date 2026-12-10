#!/bin/bash

set -euo pipefail

DOTFILES_ROOT="$(
  CDPATH=''
  cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
  pwd -P
)"
export DOTFILES_ROOT

for module in common platform packages cleanup prezto links skillshare neovim login_shell; do
  # shellcheck source=/dev/null
  source "$DOTFILES_ROOT/install/lib/$module.sh"
done

usage() {
  cat <<'EOF'
Usage: ./install.sh [--cleanup] [--links-only] [--help]

Install packages and reconcile this dotfiles setup. Re-running the installer is
safe. Use --cleanup once to archive or remove recognised legacy Vim/spf13 files
before performing the normal installation. Use --links-only to run only
install_dotfiles (reconciling symlinks and harness configs without package,
font, Prezto, Skillshare, Neovim plugin, or login-shell steps).
EOF
}

main() {
  local cleanup=false
  local links_only=false

  while (( $# > 0 )); do
    case "$1" in
      --cleanup) cleanup=true ;;
      --links-only) links_only=true ;;
      --help|-h)
        usage
        return 0
        ;;
      *)
        usage >&2
        die "unknown option: $1"
        ;;
    esac
    shift
  done

  if (( EUID == 0 )); then
    die "run this installer as your regular user, without sudo"
  fi

  if [[ "$links_only" == true ]]; then
    install_dotfiles
    log "Links and harness config reconciliation complete."
    return 0
  fi

  detect_platform
  log "Installing dotfiles on $PLATFORM${PACKAGE_MANAGER:+ ($PACKAGE_MANAGER)}"

  if [[ "$cleanup" == true ]]; then
    cleanup_legacy_v1
  fi

  local dotfiles_status=0
  install_packages
  install_hack_nerd_font
  install_prezto
  install_dotfiles || dotfiles_status=$?
  configure_skillshare
  sync_neovim_plugins
  ensure_zsh_login_shell

  if (( dotfiles_status != 0 )); then
    warn "Installation finished with harness reconciliation warnings; inspect warnings above."
    return "$dotfiles_status"
  fi

  log "Installation complete. Open a new terminal to use the updated environment."
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
