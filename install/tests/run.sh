#!/bin/bash
# The test doubles below are invoked indirectly by the sourced installer code.
# shellcheck disable=SC1091,SC2016,SC2030,SC2031,SC2034,SC2329

set -euo pipefail

TEST_ROOT="$(
  CDPATH=''
  cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
  pwd -P
)"
TESTS_RUN=0
unset T3CODE_HOME
export SKILLSHARE_TEST_REAL_HOME="${SKILLSHARE_TEST_REAL_HOME:-$HOME}"
TEST_SUITE_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/dotfiles suite.XXXXXX")
trap 'rm -rf "$TEST_SUITE_ROOT"' EXIT

# shellcheck source=../lib/common.sh
source "$TEST_ROOT/install/lib/common.sh"
# shellcheck source=../lib/platform.sh
source "$TEST_ROOT/install/lib/platform.sh"
# shellcheck source=../lib/packages.sh
source "$TEST_ROOT/install/lib/packages.sh"
# shellcheck source=../lib/cleanup.sh
source "$TEST_ROOT/install/lib/cleanup.sh"
# shellcheck source=../lib/links.sh
source "$TEST_ROOT/install/lib/links.sh"
# shellcheck source=../lib/skillshare.sh
source "$TEST_ROOT/install/lib/skillshare.sh"
# shellcheck source=../lib/prezto.sh
source "$TEST_ROOT/install/lib/prezto.sh"
# shellcheck source=../lib/login_shell.sh
source "$TEST_ROOT/install/lib/login_shell.sh"

fail() {
  printf 'not ok - %s\n' "$1" >&2
  exit 1
}

assert_true() {
  local message=$1
  shift
  "$@" || fail "$message"
}

assert_false() {
  local message=$1
  shift
  if "$@"; then
    fail "$message"
  fi
}

assert_eq() {
  local expected=$1
  local actual=$2
  local message=$3
  [[ "$expected" == "$actual" ]] || fail "$message (expected '$expected', got '$actual')"
}

new_home() {
  HOME=$(mktemp -d "$TEST_SUITE_ROOT/home.XXXXXX")
  export HOME
  export DOTFILES_ROOT="$TEST_ROOT"
  export XDG_CONFIG_HOME="$HOME/config" XDG_STATE_HOME="$HOME/state"
  export XDG_CACHE_HOME="$HOME/cache" XDG_DATA_HOME="$HOME/data"
  export SKILLSHARE_CONFIG="$XDG_CONFIG_HOME/skillshare/config.yaml"
  unset CLAUDE_CONFIG_DIR CODEX_HOME OPENCODE_CONFIG_DIR PI_CODING_AGENT_DIR GROK_HOME T3CODE_HOME NODE_OPTIONS
  DOTFILES_BACKUP_ROOT="$HOME/backups"
  BACKUP_SESSION_DIR=
  LAST_ARCHIVED_PATH=
}

finish_test() {
  TESTS_RUN=$((TESTS_RUN + 1))
  printf 'ok %d - %s\n' "$TESTS_RUN" "$1"
  rm -rf "$HOME"
}

test_platform_detection() {
  (
    uname() { printf 'Linux\n'; }
    have() { [[ "$1" == apt-get ]]; }
    detect_platform
    assert_eq linux "$PLATFORM" "Linux should be detected"
    assert_eq apt "$PACKAGE_MANAGER" "apt should be selected"
  )

  (
    uname() { printf 'Darwin\n'; }
    detect_platform
    assert_eq macos "$PLATFORM" "macOS should be detected"
    assert_eq brew "$PACKAGE_MANAGER" "Homebrew should be selected"
  )
  finish_test "platform and package-manager detection"
}

test_package_dispatch_without_package_manager() {
  local marker="$HOME/dispatched"

  (
    install_apt_packages() { printf 'apt\n' >> "$marker"; }
    retire_linux_release_installs() { printf 'retire\n' >> "$marker"; }
    install_homebrew_packages() { printf 'homebrew\n' >> "$marker"; }
    PLATFORM=linux
    PACKAGE_MANAGER=apt
    install_packages
  )
  assert_eq $'apt\nretire\nhomebrew' "$(cat "$marker")" \
    "Linux should install the base system, retire release builds, then use Homebrew"
  finish_test "package dispatch uses stubs and no network or root"
}

test_homebrew_formulae_are_shared() {
  local marker="$HOME/brew"
  local PLATFORM
  local formula

  for PLATFORM in linux macos; do
    (
      ensure_homebrew() { :; }
      brew() { printf '%s\n' "$*" >> "$marker.$PLATFORM"; }
      install_homebrew_packages > /dev/null
    )
  done
  assert_eq "install ${HOMEBREW_FORMULAE[*]}" "$(cat "$marker.linux")" \
    "Linux should install the shared formulae without casks"
  assert_eq "install ${HOMEBREW_FORMULAE[*]}"$'\n'"install --cask ${HOMEBREW_CASKS[*]}" \
    "$(cat "$marker.macos")" "macOS should install the shared formulae and casks"
  for formula in coreutils skillshare mise tree-sitter-cli neovim node; do
    [[ " ${HOMEBREW_FORMULAE[*]} " == *" $formula "* ]] || \
      fail "Homebrew formulae should include $formula"
  done
  finish_test "Homebrew installs the same formulae on macOS and Linux"
}

test_retired_linux_release_installs() {
  mkdir -p "$HOME/.local/bin" "$HOME/.local/opt/skillshare/0.26.4" "$HOME/elsewhere"
  printf '#!/bin/sh\n' > "$HOME/.local/opt/skillshare/0.26.4/skillshare"
  ln -s "$HOME/.local/opt/skillshare/0.26.4/skillshare" "$HOME/.local/bin/skillshare"
  ln -s "$HOME/elsewhere" "$HOME/.local/bin/other"

  retire_linux_release_installs > /dev/null
  retire_linux_release_installs > /dev/null

  assert_false "retired release link should be removed" test -L "$HOME/.local/bin/skillshare"
  assert_false "retired release build should be archived" test -e "$HOME/.local/opt/skillshare"
  assert_true "retired release build should be preserved in the backup" \
    test -f "$DOTFILES_BACKUP_ROOT"/*/.local/opt/skillshare/0.26.4/skillshare
  assert_true "unrelated links should remain" test -L "$HOME/.local/bin/other"
  finish_test "retired Linux release builds are archived once"
}

test_apt_missing_required_package_fails() {
  assert_false "apt install should fail when a required package is unavailable" \
    run_apt_with_missing_required_package
  finish_test "apt refuses an incomplete required package set"
}

run_apt_with_missing_required_package() (
  as_root() { "$@"; }
  apt-get() { :; }
  apt_package_exists() { return 1; }
  install_apt_packages
)

test_idempotent_links() {
  local source="$HOME/source"
  local target="$HOME/.example"
  local backup_count

  printf 'source\n' > "$source"
  printf 'original\n' > "$target"
  ensure_symlink "$source" "$target"
  assert_true "target should be a symlink" test -L "$target"
  assert_eq "source" "$(cat "$target")" "symlink should resolve to source"
  backup_count=$(find "$DOTFILES_BACKUP_ROOT" -type f | awk 'END { print NR + 0 }')
  assert_eq 1 "$backup_count" "existing target should be archived once"

  ensure_symlink "$source" "$target"
  assert_eq "$backup_count" "$(find "$DOTFILES_BACKUP_ROOT" -type f | awk 'END { print NR + 0 }')" \
    "second run should not create another backup"
  finish_test "link reconciliation is idempotent"
}

test_dangling_link() {
  local source="$HOME/source"
  local target="$HOME/.example"

  printf 'source\n' > "$source"
  ln -s "$HOME/missing" "$target"
  ensure_symlink "$source" "$target"
  assert_eq "$source" "$(readlink "$target")" "dangling link should be replaced"
  assert_eq 1 "$(find "$DOTFILES_BACKUP_ROOT" -type l | awk 'END { print NR + 0 }')" \
    "dangling link should be archived"
  finish_test "dangling links are archived"
}

test_dotfile_install() {
  local DOTFILES_ROOT=$TEST_ROOT
  local XDG_CONFIG_HOME="$HOME/xdg config"
  export DOTFILES_ROOT XDG_CONFIG_HOME

  install_dotfiles
  install_dotfiles
  assert_true "zshrc should be linked" test -L "$HOME/.zshrc"
  assert_true "SSH config should be linked" test -L "$HOME/.ssh/config"
  assert_true "GPG agent config should be linked" test -L "$HOME/.gnupg/gpg-agent.conf"
  assert_true "Neovim config should be linked" test -L "$XDG_CONFIG_HOME/nvim"
  assert_true "Claude config should be a directory" test -d "$HOME/.claude"
  assert_false "Claude config should not be linked" test -L "$HOME/.claude"
  assert_true "Codex config should be a directory" test -d "$HOME/.codex"
  assert_false "Codex config should not be linked" test -L "$HOME/.codex"
  assert_true "Grok config should be a directory" test -d "$HOME/.grok"
  assert_false "Grok config should not be linked" test -L "$HOME/.grok"
  assert_true "Gemini config should be a directory" test -d "$HOME/.gemini"
  assert_false "Gemini config should not be linked" test -L "$HOME/.gemini"
  assert_eq "$DOTFILES_ROOT/ai/shared/AGENTS.md" "$(readlink "$HOME/.claude/CLAUDE.md")" \
    "Claude instructions should link to shared instructions"
  assert_eq "$DOTFILES_ROOT/ai/shared/AGENTS.md" "$(readlink "$HOME/.codex/AGENTS.md")" \
    "Codex instructions should link to shared instructions"
  assert_eq "$DOTFILES_ROOT/ai/shared/AGENTS.md" "$(readlink "$HOME/.grok/AGENTS.md")" \
    "Grok instructions should link to shared instructions"
  assert_eq "$DOTFILES_ROOT/ai/shared/AGENTS.md" "$(readlink "$HOME/.gemini/GEMINI.md")" \
    "Gemini instructions should link to shared instructions"
  assert_eq "$DOTFILES_ROOT/ai/shared/cua-driver-prefs.md" \
    "$(readlink "$XDG_CONFIG_HOME/ai/cua-driver-prefs.md")" \
    "cua-driver prefs should link under XDG_CONFIG_HOME"
  assert_eq 700 "$(stat -f '%Lp' "$HOME/.ssh" 2>/dev/null || stat -c '%a' "$HOME/.ssh")" \
    "SSH directory should have mode 700"
  assert_eq 0 "$(find "$DOTFILES_BACKUP_ROOT" -type f 2>/dev/null | awk 'END { print NR + 0 }')" \
    "repeat install should create no backups"
  finish_test "dotfiles install twice without touching real HOME"
}

make_skillshare_bootstrap_fixture() {
  export DOTFILES_ROOT="$HOME/repository with spaces"
  export TEST_DEPS_DIR="$TEST_SUITE_ROOT/dependencies"
  mkdir -p "$DOTFILES_ROOT/install/lib" "$DOTFILES_ROOT/install/skillshare-deps" \
    "$DOTFILES_ROOT/scripts" "$HOME/bin"
  cp "$TEST_ROOT/install/lib/skillshare.sh" "$TEST_ROOT/install/lib/skillshare-deps.sh" \
    "$TEST_ROOT/install/lib/common.sh" "$DOTFILES_ROOT/install/lib/"
  cp "$TEST_ROOT/install/skillshare-deps/"package*.json "$DOTFILES_ROOT/install/skillshare-deps/"
  cat > "$HOME/bin/skillshare" <<'SH'
#!/bin/bash
printf 'skillshare %s\n' "$*" >> "$HOME/invocations"
[[ "$*" == --version ]] || exit 91
printf '%s\n' "${FIXTURE_VERSION:-skillshare v0.29.1}"
exit "${FIXTURE_VERSION_EXIT:-0}"
SH
  cat > "$HOME/bin/npm" <<'SH'
#!/bin/bash
set -euo pipefail
printf 'npm %s\n' "$*" >> "$HOME/invocations"
[[ "$*" == 'ci --ignore-scripts --no-audit --no-fund' ]] || exit 92
[[ "$PWD" -ef "$DOTFILES_ROOT/.local/skillshare-node" ]] || exit 93
[[ -z "${NODE_OPTIONS+x}" ]] || exit 94
[[ "${FIXTURE_NPM_FAIL:-0}" == 0 ]] || exit 42
cp -R "$TEST_DEPS_DIR/node_modules" ./
SH
  cat > "$DOTFILES_ROOT/scripts/skillshare-sync" <<'SH'
#!/bin/bash
set -euo pipefail
printf 'bootstrap %s\n' "$*" >> "$HOME/invocations"
[[ "$#" == 1 && "$1" == --bootstrap ]] || exit 95
for key in CLAUDE_CONFIG_DIR CODEX_HOME OPENCODE_CONFIG_DIR PI_CODING_AGENT_DIR GROK_HOME NODE_OPTIONS; do
  [[ -z "${!key+x}" ]] || exit 96
done
node - "$DOTFILES_ROOT" <<'JS'
const assert = require('node:assert/strict');
const path = require('node:path');
const root = process.argv[2];
const deps = path.join(root, '.local/skillshare-node');
const wanted = require(path.join(root, 'install/skillshare-deps/package.json')).dependencies.yaml;
assert.equal(require(path.join(deps, 'node_modules/yaml/package.json')).version, wanted);
assert.equal(require(path.join(deps, 'node_modules/yaml')).parse('ready: true').ready, true);
JS
exit "${FIXTURE_BOOTSTRAP_EXIT:-0}"
SH
  chmod +x "$HOME/bin/skillshare" "$HOME/bin/npm" "$DOTFILES_ROOT/scripts/skillshare-sync"
}

run_skillshare_bootstrap_fixture() {
  PATH="$HOME/bin:$PATH" /bin/bash -c '
    set -euo pipefail
    source "$DOTFILES_ROOT/install/lib/common.sh"
    source "$DOTFILES_ROOT/install/lib/skillshare.sh"
    configure_skillshare
  '
}

test_skillshare_bootstrap_dependencies_and_invocation() {
  make_skillshare_bootstrap_fixture
  (
    export CLAUDE_CONFIG_DIR="$HOME/gamma" CODEX_HOME="$HOME/codex-override"
    export OPENCODE_CONFIG_DIR="$HOME/opencode-override" PI_CODING_AGENT_DIR="$HOME/pi-override" GROK_HOME="$HOME/grok-override"
    export NODE_OPTIONS="--require=$HOME/must-not-load.js"
    run_skillshare_bootstrap_fixture
    run_skillshare_bootstrap_fixture
    assert_eq "$HOME/gamma" "$CLAUDE_CONFIG_DIR" "bootstrap should preserve the caller's Claude override"
    assert_eq "$HOME/codex-override" "$CODEX_HOME" "bootstrap should preserve the caller's Codex override"
    assert_eq "$HOME/opencode-override" "$OPENCODE_CONFIG_DIR" "bootstrap should preserve the caller's OpenCode override"
    assert_eq "$HOME/pi-override" "$PI_CODING_AGENT_DIR" "bootstrap should preserve the caller's Pi override"
    assert_eq "$HOME/grok-override" "$GROK_HOME" "bootstrap should preserve the caller's Grok override"
    assert_eq "--require=$HOME/must-not-load.js" "$NODE_OPTIONS" "bootstrap should preserve the caller's Node options"
  )
  assert_eq $'skillshare --version\nnpm ci --ignore-scripts --no-audit --no-fund\nbootstrap --bootstrap\nskillshare --version\nbootstrap --bootstrap' \
    "$(cat "$HOME/invocations")" "bootstrap should prepare dependencies once and invoke only the managed command"
  assert_false "shell integration should not create an empty agent source" test -e "$XDG_CONFIG_HOME/skillshare/agents"
  assert_false "shell integration should not create extension-install links" test -e "$XDG_CONFIG_HOME/skillshare/extensions"
  assert_false "shell integration should not create a generated-agent manifest" test -e "$XDG_STATE_HOME/dotfiles/skillshare-agents.manifest"
  finish_test "Skillshare bootstrap prepares locked dependencies before the managed command and isolates overrides"
}

test_skillshare_bootstrap_dependency_failure() {
  make_skillshare_bootstrap_fixture
  if FIXTURE_NPM_FAIL=1 run_skillshare_bootstrap_fixture > "$HOME/output" 2>&1; then
    fail "dependency bootstrap failure should stop installer setup"
  fi
  assert_eq $'skillshare --version\nnpm ci --ignore-scripts --no-audit --no-fund' \
    "$(cat "$HOME/invocations")" "dependency failure should stop before the managed command"
  assert_true "dependency failure should report its cause" grep -Fq 'Skillshare dependency bootstrap failed' "$HOME/output"
  assert_false "dependency failure should not write config" test -e "$XDG_CONFIG_HOME"
  assert_false "dependency failure should not write state" test -e "$XDG_STATE_HOME"
  finish_test "Skillshare dependency failure stops before configuration and synchronization"
}

test_skillshare_bootstrap_command_failure() {
  make_skillshare_bootstrap_fixture
  if FIXTURE_BOOTSTRAP_EXIT=23 run_skillshare_bootstrap_fixture > "$HOME/output" 2>&1; then
    fail "managed bootstrap failure should stop installer setup"
  fi
  assert_eq $'skillshare --version\nnpm ci --ignore-scripts --no-audit --no-fund\nbootstrap --bootstrap' \
    "$(cat "$HOME/invocations")" "managed bootstrap failure should not fall back to native synchronization"
  assert_true "managed bootstrap failure should report its cause" grep -Fq 'Managed Skillshare bootstrap failed' "$HOME/output"
  finish_test "Skillshare managed bootstrap failure propagates without a native sync fallback"
}

test_skillshare_bootstrap_preflight() {
  local version
  make_skillshare_bootstrap_fixture
  for version in 'skillshare v0.29.0' 'not a Skillshare version'; do
    if FIXTURE_VERSION="$version" run_skillshare_bootstrap_fixture > "$HOME/output" 2>&1; then
      fail "unsupported or unrecognized Skillshare should fail preflight"
    fi
  done
  if FIXTURE_VERSION_EXIT=7 run_skillshare_bootstrap_fixture > "$HOME/output" 2>&1; then
    fail "a failed version command should fail preflight"
  fi
  chmod -x "$DOTFILES_ROOT/scripts/skillshare-sync"
  if run_skillshare_bootstrap_fixture > "$HOME/output" 2>&1; then
    fail "a nonexecutable managed command should fail preflight"
  fi
  assert_true "missing executable should report the managed command" grep -Fq 'missing or not executable' "$HOME/output"
  rm "$DOTFILES_ROOT/scripts/skillshare-sync"
  if run_skillshare_bootstrap_fixture > "$HOME/output" 2>&1; then
    fail "a missing managed command should fail preflight"
  fi
  assert_false "failed preflight should not prepare dependencies" test -e "$DOTFILES_ROOT/.local"
  assert_false "failed preflight should not write configuration" test -e "$XDG_CONFIG_HOME"
  assert_false "failed preflight should not write state" test -e "$XDG_STATE_HOME"
  assert_false "failed preflight should not call npm or bootstrap" grep -Eq '^(npm|bootstrap) ' "$HOME/invocations"
  finish_test "Skillshare version and managed-command checks fail before writes"
}

test_skillshare_bootstrap_missing_tools() {
  local tool
  make_skillshare_bootstrap_fixture
  ln -s "$(type -P node)" "$HOME/bin/node"
  for tool in skillshare node npm; do
    mv "$HOME/bin/$tool" "$HOME/$tool.saved"
    if PATH="$HOME/bin" /bin/bash -c '
      set -euo pipefail
      source "$DOTFILES_ROOT/install/lib/common.sh"
      source "$DOTFILES_ROOT/install/lib/skillshare.sh"
      configure_skillshare
    ' > "$HOME/output" 2>&1; then
      fail "missing $tool should fail preflight"
    fi
    assert_true "missing $tool should report the required command" \
      grep -Fq "required command not found: $tool" "$HOME/output"
    mv "$HOME/$tool.saved" "$HOME/bin/$tool"
  done
  assert_false "missing tooling should not prepare dependencies" test -e "$DOTFILES_ROOT/.local"
  assert_false "missing tooling should not write configuration" test -e "$XDG_CONFIG_HOME"
  finish_test "Skillshare requires its CLI, Node, and npm before preparation"
}

test_repository_path_with_spaces() {
  local source_root=$TEST_ROOT
  local DOTFILES_ROOT="$HOME/repository with spaces"
  local XDG_CONFIG_HOME="$HOME/config with spaces"
  local installed_template_link link template_name
  export DOTFILES_ROOT XDG_CONFIG_HOME

  mkdir -p "$DOTFILES_ROOT/config/nvim" "$DOTFILES_ROOT/zsh" \
    "$DOTFILES_ROOT/ai/shared" \
    "$DOTFILES_ROOT/ai/hooks" \
    "$DOTFILES_ROOT/ai/skillshare/skills/example"
  printf 'repository skill\n' > "$DOTFILES_ROOT/ai/skillshare/skills/example/SKILL.md"
  printf 'instructions\n' > "$DOTFILES_ROOT/ai/shared/AGENTS.md"
  printf 'cua prefs\n' > "$DOTFILES_ROOT/ai/shared/cua-driver-prefs.md"
  cp "$source_root/ai/shared/agent-env-common.sh" "$source_root/ai/shared/agent-env-editors.sh" "$DOTFILES_ROOT/ai/shared/"
  printf '#!/usr/bin/env python3\n' > "$DOTFILES_ROOT/ai/hooks/pre-tool-guard.sh"
  printf '#!/bin/sh\n' > "$DOTFILES_ROOT/ai/hooks/t3-progress-title-sync.sh"
  cp -R "$source_root/templates" "$DOTFILES_ROOT/"
  cp "$source_root/zsh/custom.example" "$DOTFILES_ROOT/zsh/custom.example"

  install_dotfiles
  installed_template_link=
  for link in "$HOME"/.*; do
    [[ -L "$link" ]] || continue
    case "$(readlink "$link")" in
      "$DOTFILES_ROOT/templates/"*) installed_template_link=$link; break ;;
    esac
  done
  [[ -n "$installed_template_link" ]] || \
    fail "repository paths containing spaces should work for regular templates"
  template_name=${installed_template_link##*/.}
  assert_eq "$DOTFILES_ROOT/templates/$template_name" \
    "$(readlink "$installed_template_link")" \
    "regular template links should preserve repository paths containing spaces"
  assert_eq "$DOTFILES_ROOT/config/nvim" "$(readlink "$XDG_CONFIG_HOME/nvim")" \
    "XDG paths containing spaces should be preserved"
  assert_eq "$DOTFILES_ROOT/ai/shared/AGENTS.md" "$(readlink "$HOME/.codex/AGENTS.md")" \
    "shared instruction links should preserve repository paths containing spaces"
  assert_eq "$DOTFILES_ROOT/ai/shared/AGENTS.md" "$(readlink "$HOME/.gemini/GEMINI.md")" \
    "Gemini instruction link should preserve repository paths containing spaces"
  assert_eq "$DOTFILES_ROOT/ai/shared/cua-driver-prefs.md" \
    "$(readlink "$XDG_CONFIG_HOME/ai/cua-driver-prefs.md")" \
    "cua-driver prefs link should preserve repository and XDG paths containing spaces"
  assert_eq "$DOTFILES_ROOT/ai/hooks/pre-tool-guard.sh" "$(readlink "$HOME/.claude/hooks/pre-tool-guard.sh")" \
    "pre-tool-guard hook link should preserve repository paths containing spaces"
  assert_true "pre-tool-guard hook should be registered in Claude settings with onFailure block" \
    grep -Fq '"onFailure": "block"' "$HOME/.claude/settings.json"
  # Simulate an older registration lacking onFailure and verify in-place upgrade + idempotent second install
  printf '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"%s"}]}]}}\n' \
    "'$HOME/.claude/hooks/pre-tool-guard.sh'" > "$HOME/.claude/settings.json"
  install_dotfiles
  assert_true "reinstalling upgrades existing pre-tool-guard entry to onFailure block" \
    grep -Fq '"onFailure": "block"' "$HOME/.claude/settings.json"
  install_dotfiles
  assert_eq "1" "$(grep -c 'pre-tool-guard.sh' "$HOME/.claude/settings.json")" \
    "second install should not duplicate pre-tool-guard hook entry"
  assert_false "repository skills should not be installed" \
    test -e "$HOME/.codex/skills/example"
  finish_test "repository and HOME paths containing spaces"
}

test_ai_config_directories_preserve_provider_data() {
  local DOTFILES_ROOT=$TEST_ROOT
  local name
  local sibling_prefs
  export DOTFILES_ROOT

  for name in claude codex grok gemini; do
    mkdir -p "$HOME/.$name/skills/provider-owned"
    printf '%s config\n' "$name" > "$HOME/.$name/preserved"
    printf '%s skill\n' "$name" > "$HOME/.$name/skills/provider-owned/SKILL.md"
  done
  printf 'legacy rtk boilerplate\n' > "$HOME/.gemini/GEMINI.md"

  install_dotfiles
  for name in claude codex grok gemini; do
    assert_false "$name config should remain a real directory" test -L "$HOME/.$name"
    assert_true "$name config should be preserved" test -f "$HOME/.$name/preserved"
    assert_true "$name provider skill should be preserved" \
      test -f "$HOME/.$name/skills/provider-owned/SKILL.md"
  done
  assert_eq "$DOTFILES_ROOT/ai/shared/AGENTS.md" "$(readlink "$HOME/.gemini/GEMINI.md")" \
    "pre-existing GEMINI.md should be replaced with shared link"
  assert_eq 1 "$(find "$DOTFILES_BACKUP_ROOT" -path '*/.gemini/GEMINI.md' -type f | awk 'END { print NR + 0 }')" \
    "pre-existing GEMINI.md should be archived to backup"

  # Verify pre-install discovery from outside the checkout when the XDG link is absent
  rm -f "$XDG_CONFIG_HOME/ai/cua-driver-prefs.md"
  sibling_prefs=$(cd /tmp && printf '%s/cua-driver-prefs.md' "$(dirname -- "$(readlink "$HOME/.claude/CLAUDE.md")")")
  assert_true "sibling cua-driver-prefs.md should resolve via provider symlink when XDG link is absent" \
    test -f "$sibling_prefs"

  # Restore XDG link and verify repeat install creates no additional backups
  BACKUP_SESSION_DIR=
  rm -rf "$DOTFILES_BACKUP_ROOT"
  install_dotfiles
  install_dotfiles
  assert_false "repeat install should create no backup" test -e "$DOTFILES_BACKUP_ROOT"
  finish_test "AI config directories, Gemini backup, and cua-driver fallback are preserved"
}

test_legacy_ai_symlink_is_reversed() {
  local DOTFILES_ROOT="$HOME/repository"
  export DOTFILES_ROOT

  mkdir -p "$DOTFILES_ROOT/ai/claude/skills/provider-owned"
  printf 'preserved\n' > "$DOTFILES_ROOT/ai/claude/settings.json"
  printf 'provider skill\n' > "$DOTFILES_ROOT/ai/claude/skills/provider-owned/SKILL.md"
  ln -s "$DOTFILES_ROOT/ai/claude" "$HOME/.claude"

  ensure_ai_directory claude

  assert_true "legacy Claude config should become a real directory" test -d "$HOME/.claude"
  assert_false "legacy Claude config symlink should be removed" test -L "$HOME/.claude"
  assert_true "legacy provider data should be preserved" test -f "$HOME/.claude/settings.json"
  assert_true "legacy provider skills should be preserved" \
    test -f "$HOME/.claude/skills/provider-owned/SKILL.md"
  assert_false "legacy repository directory should be moved" test -e "$DOTFILES_ROOT/ai/claude"
  finish_test "legacy AI config symlink is reversed without losing provider data"
}

test_private_directories_replace_files_safely() {
  printf 'not a directory\n' > "$HOME/.ssh"
  ensure_private_directory "$HOME/.ssh"
  assert_true "SSH path should become a directory" test -d "$HOME/.ssh"
  assert_eq 1 "$(find "$DOTFILES_BACKUP_ROOT" -path '*/.ssh' -type f | awk 'END { print NR + 0 }')" \
    "non-directory SSH path should be archived"
  finish_test "private-directory reconciliation archives conflicts"
}

make_git_repository() {
  local directory=$1
  local remote=$2

  mkdir -p "$directory"
  git -C "$directory" init -q
  git -C "$directory" remote add origin "$remote"
  printf 'fixture\n' > "$directory/tracked"
  git -C "$directory" add tracked
  git -C "$directory" -c user.name=Test -c user.email=test@example.com commit -qm fixture
}

test_existing_git_checkout_is_idempotent() {
  local checkout="$HOME/checkout"
  local remote=https://example.com/fixture.git

  make_git_repository "$checkout" "$remote"
  install_git_checkout Fixture "$remote" "$checkout"
  install_git_checkout Fixture "$remote" "$checkout"
  assert_true "expected checkout should remain" test -d "$checkout/.git"
  assert_false "expected checkout should not be archived" test -e "$DOTFILES_BACKUP_ROOT"
  finish_test "existing expected Git checkout is reused"
}

test_cleanup_known_legacy_state() {
  local DOTFILES_ROOT=$TEST_ROOT
  local font="$HOME/.local/share/fonts/Droid Sans Mono for Powerline Nerd Font Complete.otf"
  export DOTFILES_ROOT
  PLATFORM=linux

  make_git_repository "$HOME/.spf13-vim-3" "$SPF13_URL"
  mkdir -p "$HOME/.vim/bundle/vundle/.git" "$HOME/.vim/bundle/nerdtree" \
    "$HOME/.vim/bundle/syntastic" "$HOME/.vim/bundle/vim-rails"
  ln -s "$HOME/.spf13-vim-3/.vimrc" "$HOME/.vimrc"
  ln -s "$DOTFILES_ROOT/templates/vimrc.before" "$HOME/.vimrc.before"
  ln -s templates/vimrc.after "$HOME/.vimrc.after"
  : > "$HOME/.vimrc.local"
  mkdir -p "$(dirname -- "$font")" "$HOME/.gnupg"
  printf 'legacy font\n' > "$font"
  printf 'personal-option\nuse-agent\n' > "$HOME/.gnupg/gpg.conf"
  printf 'keep\n' > "$HOME/.old.backup.123"

  cleanup_legacy_v1
  cleanup_legacy_v1
  assert_false "spf13 checkout should be removed" test -e "$HOME/.spf13-vim-3"
  assert_false "known Vundle tree should move out of the way" test -e "$HOME/.vim"
  assert_eq 1 "$(find "$DOTFILES_BACKUP_ROOT" -path '*/.vim/bundle/vim-rails' -type d | awk 'END { print NR + 0 }')" \
    "Vundle tree should be archived even when its layout is recognised"
  assert_false "known Vim symlink should be removed" test -L "$HOME/.vimrc"
  assert_false "known relative Vim symlink should be removed" test -L "$HOME/.vimrc.after"
  assert_false "empty vimrc.local should be removed" test -e "$HOME/.vimrc.local"
  assert_false "legacy font should move out of the way" test -e "$font"
  assert_eq 1 "$(find "$DOTFILES_BACKUP_ROOT" -name 'Droid Sans Mono for Powerline Nerd Font Complete.otf' -type f | awk 'END { print NR + 0 }')" \
    "legacy font should be archived"
  assert_false "active use-agent should be removed" grep -Eq '^[[:space:]]*use-agent' "$HOME/.gnupg/gpg.conf"
  assert_true "other GPG settings should remain" grep -Fq personal-option "$HOME/.gnupg/gpg.conf"
  assert_true "historical backups should remain" test -f "$HOME/.old.backup.123"
  assert_eq 1 "$(find "$DOTFILES_BACKUP_ROOT" -path '*/.gnupg/gpg.conf' -type f | awk 'END { print NR + 0 }')" \
    "GPG file should be backed up only once"
  finish_test "cleanup removes only recognised legacy state and is repeatable"
}

test_cleanup_archives_ambiguous_state() {
  local DOTFILES_ROOT=$TEST_ROOT
  export DOTFILES_ROOT
  PLATFORM=linux

  mkdir -p "$HOME/.vim"
  printf 'custom\n' > "$HOME/.vim/custom.vim"
  printf 'custom\n' > "$HOME/.vimrc.local"
  cleanup_legacy_v1
  assert_false "ambiguous .vim should move out of the way" test -e "$HOME/.vim"
  assert_eq 1 "$(find "$DOTFILES_BACKUP_ROOT" -path '*/.vim/custom.vim' -type f | awk 'END { print NR + 0 }')" \
    "ambiguous Vim data should be archived"
  assert_eq 1 "$(find "$DOTFILES_BACKUP_ROOT" -path '*/.vimrc.local' -type f | awk 'END { print NR + 0 }')" \
    "custom vimrc.local should be archived"
  finish_test "cleanup archives ambiguous Vim data"
}

test_cleanup_archives_uncertain_spf13_state() {
  local checkout="$HOME/.spf13-vim-3"

  make_git_repository "$checkout" "$SPF13_URL"
  printf 'ignored-local\n' > "$checkout/.gitignore"
  git -C "$checkout" add .gitignore
  git -C "$checkout" -c user.name=Test -c user.email=test@example.com commit -qm ignore-fixture
  printf 'personal\n' > "$checkout/ignored-local"

  cleanup_spf13_checkout
  assert_false "spf13 checkout with ignored data should move out of the way" test -e "$checkout"
  assert_eq 1 "$(find "$DOTFILES_BACKUP_ROOT" -path '*/.spf13-vim-3/ignored-local' -type f | awk 'END { print NR + 0 }')" \
    "ignored spf13 data should be archived"

  BACKUP_SESSION_DIR=
  make_git_repository "$checkout" "$SPF13_URL"
  (
    git() {
      if [[ "$*" == *status* ]]; then
        return 1
      fi
      command git "$@"
    }
    cleanup_spf13_checkout
  )
  assert_false "spf13 checkout should be archived when Git status fails" test -e "$checkout"
  assert_eq 2 "$(find "$DOTFILES_BACKUP_ROOT" -path '*/.spf13-vim-3/tracked' -type f | awk 'END { print NR + 0 }')" \
    "both uncertain spf13 checkouts should be archived"
  finish_test "cleanup preserves spf13 data when verification is uncertain"
}

test_cleanup_preserves_vim_when_brew_query_fails() {
  PLATFORM=macos

  brew() {
    case "$1 ${2:-}" in
      "list --formula") return 0 ;;
      "leaves ") printf 'vim\n' ;;
      "uses --installed") return 1 ;;
      "uninstall vim") : > "$HOME/uninstalled" ;;
      *) return 1 ;;
    esac
  }

  cleanup_homebrew_vim
  assert_false "Vim should not be uninstalled after a failed dependency query" test -e "$HOME/uninstalled"
  finish_test "cleanup fails closed when Homebrew dependency checks fail"
}

test_login_shell_reconciliation() {
  local bin_dir="$HOME/bin"

  mkdir -p "$bin_dir"
  printf '#!/bin/sh\nexit 0\n' > "$bin_dir/zsh"
  printf '#!/bin/sh\nprintf "%%s\\n" "$*" > "$HOME/chsh.log"\n' > "$bin_dir/chsh"
  chmod +x "$bin_dir/zsh" "$bin_dir/chsh"

  (
    PATH="$bin_dir:$PATH"
    USER=tester
    PLATFORM=linux
    configured_login_shell() { printf '/bin/bash\n'; }
    ensure_zsh_is_allowed() { printf '%s\n' "$1" > "$HOME/allowed-shell"; }
    ensure_zsh_login_shell
  )

  assert_eq "$bin_dir/zsh" "$(cat "$HOME/allowed-shell")" "Zsh should be allowed before chsh"
  assert_eq "-s $bin_dir/zsh tester" "$(cat "$HOME/chsh.log")" "chsh should receive the resolved Zsh path"

  rm "$HOME/chsh.log"
  (
    PATH="$bin_dir:$PATH"
    USER=tester
    PLATFORM=linux
    configured_login_shell() { printf '%s\n' "$bin_dir/zsh"; }
    ensure_zsh_is_allowed() { fail "allowed-shell check should be skipped"; }
    ensure_zsh_login_shell
  )
  assert_false "chsh should not run when Zsh is already configured" test -e "$HOME/chsh.log"
  finish_test "login-shell change is idempotent and stubbed"
}

test_agent_zsh_env_and_startup_safety() {
  local DOTFILES_ROOT=$TEST_ROOT
  local XDG_CONFIG_HOME="$HOME/xdg"
  local stub_brew="$HOME/stub-brew/bin"
  local stub_mise="$HOME/stub-mise/bin"
  local stub_ssh="$HOME/stub-ssh/bin"
  local insecure_comp="$HOME/insecure-completions"
  export DOTFILES_ROOT XDG_CONFIG_HOME

  install_dotfiles >/dev/null
  mkdir -p "$stub_brew" "$stub_mise" "$stub_ssh" "$insecure_comp"
  printf '#!/bin/sh\necho stub-timeout\n' > "$stub_brew/timeout"
  chmod +x "$stub_brew/timeout"
  printf '#!/bin/sh\necho ssh-agent-invoked >> "%s/ssh-agent.log"\n' "$HOME" > "$stub_ssh/ssh-agent"
  chmod +x "$stub_ssh/ssh-agent"
  chmod 777 "$insecure_comp"

  python3 - "$HOME" "$TEST_ROOT" "$stub_brew" "$stub_mise" "$stub_ssh" "$insecure_comp" <<'PY'
import json, os, pty, select, shlex, subprocess, sys, time

home, root, stub_brew, stub_mise, stub_ssh, insecure_comp = sys.argv[1:7]

BASE_CLEAN = {
    "HOME": home,
    "ZDOTDIR": home,
    "USER": os.environ.get("USER", "tester"),
    "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
    "TERM": "xterm-256color",
    "DOTFILES_HOMEBREW_BIN_DIRS": stub_brew,
}

DUMP_CMD = (
    'python3 -c \'import json, os; '
    'keys = ["EDITOR","VISUAL","PAGER","GIT_PAGER","MANPAGER","GH_PAGER","AWS_PAGER","PSQL_PAGER",'
    '"GIT_TERMINAL_PROMPT","GIT_MERGE_AUTOEDIT","GH_PROMPT_DISABLED","SSH_ASKPASS_REQUIRE",'
    '"GIT_EDITOR","HOMEBREW_NO_AUTO_UPDATE","HOMEBREW_NO_ENV_HINTS","GIT_SSH_COMMAND",'
    '"DOTFILES_AGENT_SET_GIT_SSH_COMMAND","PATH"]; '
    'print("__ENV_JSON__" + json.dumps({k: os.environ.get(k) for k in keys}))\''
)

def run_zsh(args, extra_env=None, use_pty=False, cmd=DUMP_CMD):
    env = dict(BASE_CLEAN)
    if extra_env:
        env.update(extra_env)
    argv = ["zsh", *args, "-c", cmd]
    if not use_pty:
        p = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=15)
        out = p.stdout + "\n" + p.stderr
    else:
        master, slave = pty.openpty()
        proc = subprocess.Popen(argv, env=env, stdin=slave, stdout=slave, stderr=slave, close_fds=True)
        os.close(slave)
        chunks = []
        deadline = time.monotonic() + 15.0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                os.close(master)
                raise AssertionError(f"PTY zsh timed out: {argv}")
            r, _, _ = select.select([master], [], [], min(0.2, remaining))
            if r:
                try:
                    data = os.read(master, 4096)
                    if not data:
                        break
                    chunks.append(data)
                except OSError:
                    break
            elif proc.poll() is not None:
                break
        os.close(master)
        proc.wait(timeout=5)
        out = b"".join(chunks).decode("utf-8", errors="replace")
    for line in out.splitlines():
        if "__ENV_JSON__" in line:
            return json.loads(line.split("__ENV_JSON__", 1)[1])
    raise AssertionError(f"No env JSON found in output for {argv}:\n{out}")

# 1. Human login, marker-free TERM=dumb, human T3 terminal, and plain Orca user shell keep interactive defaults
for label, extra in [
    ("human-login", {}),
    ("human-dumb", {"TERM": "dumb"}),
    ("human-t3-terminal", {"T3CODE_THREAD_ID": "th-human-1"}),
    ("orca-user-tab", {"ORCA_TERMINAL_HANDLE": "1", "ORCA_PANE_KEY": "pane-1"}),
]:
    d = run_zsh(["-l"], extra)
    assert d["EDITOR"] == "nvim", (label, d)
    assert d["VISUAL"] == "nvim", (label, d)
    assert d["PAGER"] == "less", (label, d)
    assert d["GIT_EDITOR"] is None, (label, d)
    assert d["GIT_TERMINAL_PROMPT"] is None, (label, d)

# 2. Positive agent markers enforce full canonical set across SHLVL=1, SHLVL=2, login, and cold-cache PTY interactive
expected_agent = {
    "PAGER": "cat",
    "GIT_PAGER": "cat",
    "MANPAGER": "cat",
    "GH_PAGER": "cat",
    "AWS_PAGER": "",
    "PSQL_PAGER": "",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_MERGE_AUTOEDIT": "no",
    "GH_PROMPT_DISABLED": "1",
    "SSH_ASKPASS_REQUIRE": "never",
    "GIT_EDITOR": "false",
    "EDITOR": "false",
    "VISUAL": "false",
    "HOMEBREW_NO_AUTO_UPDATE": "1",
    "HOMEBREW_NO_ENV_HINTS": "1",
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
}
for marker in [
    {"ANTIGRAVITY_AGENT": "1"},
    {"CLAUDECODE": "1"},
    {"CODEX_THREAD_ID": "t-1"},
    {"ORCA_AGENT_SESSION_ID": "s-1"},
    {"PASEO_AGENT_ID": "p-1"},
]:
    d1 = run_zsh([], {**marker, "SHLVL": "0"})
    for k, v in expected_agent.items():
        assert d1[k] == v, (marker, k, d1[k], v)
    assert stub_brew in d1["PATH"].split(":"), (marker, d1["PATH"])

# SHLVL=2 nested non-login with stripped PATH still appends Homebrew bin dir (and finds stub timeout)
d_nested = run_zsh([], {"ANTIGRAVITY_AGENT": "1", "SHLVL": "2"})
assert stub_brew in d_nested["PATH"].split(":"), d_nested["PATH"]
assert d_nested["EDITOR"] == "false" and d_nested["PSQL_PAGER"] == ""

# SHLVL=2 with pre-populated PATH preserves mise ahead of Homebrew (no prepend/reordering)
pre_path = f"{stub_mise}:{stub_brew}:/usr/bin:/bin"
d_order = run_zsh([], {"ANTIGRAVITY_AGENT": "1", "SHLVL": "2", "PATH": pre_path})
parts = d_order["PATH"].split(":")
assert parts.index(stub_mise) < parts.index(stub_brew), parts

# Intel /usr/local/bin Homebrew lookup in nested stripped-PATH check
if os.path.isdir("/usr/local/bin"):
    d_intel = run_zsh([], {"ANTIGRAVITY_AGENT": "1", "SHLVL": "2", "DOTFILES_HOMEBREW_BIN_DIRS": ""})
    assert "/usr/local/bin" in d_intel["PATH"].split(":"), d_intel["PATH"]

# Cold-cache interactive PTY with insecure completion path skips ssh-agent, compinit prompts, and preserves mise PATH order
d_pty = run_zsh(
    ["-i"],
    {
        "ANTIGRAVITY_AGENT": "1",
        "SHLVL": "1",
        "PATH": f"{stub_mise}:{stub_ssh}:/usr/bin:/bin:/usr/sbin:/sbin",
        "FPATH": insecure_comp,
    },
    use_pty=True,
)
assert d_pty["EDITOR"] == "false" and d_pty["PAGER"] == "cat" and d_pty["GIT_EDITOR"] == "false", d_pty
pty_parts = d_pty["PATH"].split(":")
assert pty_parts.index(stub_mise) < pty_parts.index(stub_brew), pty_parts
assert "/opt/homebrew/opt/python/libexec/bin" in pty_parts, pty_parts
if "/usr/local/bin" in pty_parts:
    assert pty_parts.index(stub_mise) < pty_parts.index("/usr/local/bin"), pty_parts
assert not os.path.exists(os.path.join(home, "ssh-agent.log")), "ssh-agent should not run in agent shells"

# Preset GIT_SSH_COMMAND (including explicitly empty "") survives agent startup and opt-out
d_preset = run_zsh([], {"ANTIGRAVITY_AGENT": "1", "GIT_SSH_COMMAND": "ssh -i /custom/key"})
assert d_preset["GIT_SSH_COMMAND"] == "ssh -i /custom/key", d_preset
assert d_preset["DOTFILES_AGENT_SET_GIT_SSH_COMMAND"] is None, d_preset
d_empty_ssh = run_zsh([], {"ANTIGRAVITY_AGENT": "1", "GIT_SSH_COMMAND": ""})
assert d_empty_ssh["GIT_SSH_COMMAND"] == "", d_empty_ssh
assert d_empty_ssh["DOTFILES_AGENT_SET_GIT_SSH_COMMAND"] is None, d_empty_ssh

# 3. Opt-out in direct and nested SHLVL=2 restores interactive defaults, clearing agent-set GIT_SSH_COMMAND
#    while preserving both pre-existing and post-startup user-replaced GIT_SSH_COMMAND.
d_opt_direct = run_zsh(
    [],
    {
        "ANTIGRAVITY_AGENT": "1",
        "DOTFILES_KEEP_INTERACTIVE_ENV": "1",
        "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
        "DOTFILES_AGENT_SET_GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
        "GIT_EDITOR": "false",
        "PAGER": "cat",
    },
)
assert d_opt_direct["EDITOR"] == "nvim" and d_opt_direct["PAGER"] == "less", d_opt_direct
assert d_opt_direct["GIT_EDITOR"] is None and d_opt_direct["GIT_SSH_COMMAND"] is None, d_opt_direct

# Nested SHLVL=2 opt-out after user replaced GIT_SSH_COMMAND keeps user replacement
nested_opt_cmd = (
    'export GIT_SSH_COMMAND="ssh -i /user-replaced"; '
    'DOTFILES_KEEP_INTERACTIVE_ENV=1 zsh -c ' + shlex.quote(DUMP_CMD)
)
d_opt_replaced = run_zsh([], {"ANTIGRAVITY_AGENT": "1", "SHLVL": "0"}, cmd=nested_opt_cmd)
assert d_opt_replaced["EDITOR"] == "nvim" and d_opt_replaced["GIT_SSH_COMMAND"] == "ssh -i /user-replaced", d_opt_replaced

# Nested SHLVL=2 opt-out without user replacement clears agent-set GIT_SSH_COMMAND
nested_opt_clear_cmd = 'DOTFILES_KEEP_INTERACTIVE_ENV=1 zsh -c ' + shlex.quote(DUMP_CMD)
d_opt_cleared = run_zsh([], {"ANTIGRAVITY_AGENT": "1", "SHLVL": "0"}, cmd=nested_opt_clear_cmd)
assert d_opt_cleared["EDITOR"] == "nvim" and d_opt_cleared["GIT_SSH_COMMAND"] is None, d_opt_cleared

# 4. Agent-only `setopt nonomatch` vs human / opt-out `setopt nomatch`
def run_zsh_raw(args, extra_env=None, cmd="", use_pty=False):
    env = dict(BASE_CLEAN)
    if extra_env:
        env.update(extra_env)
    argv = ["zsh", *args, "-c", cmd]
    if not use_pty:
        p = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=15)
        return p.returncode, p.stdout, p.stderr
    master, slave = pty.openpty()
    proc = subprocess.Popen(argv, env=env, stdin=slave, stdout=slave, stderr=slave, close_fds=True)
    os.close(slave)
    chunks = []
    deadline = time.monotonic() + 15.0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            proc.kill()
            os.close(master)
            raise AssertionError(f"PTY zsh timed out: {argv}")
        r, _, _ = select.select([master], [], [], min(0.2, remaining))
        if r:
            try:
                data = os.read(master, 4096)
                if not data:
                    break
                chunks.append(data)
            except OSError:
                break
        elif proc.poll() is not None:
            break
    os.close(master)
    rc = proc.wait(timeout=5)
    out = b"".join(chunks).decode("utf-8", errors="replace")
    return rc, out, ""

glob_cmd = "echo /nonexistent_dotfiles_glob_*"
for marker in [{"CLAUDECODE": "1"}, {"CODEX_THREAD_ID": "t-1"}, {"ANTIGRAVITY_AGENT": "1"}]:
    rc, out, err = run_zsh_raw([], marker, cmd=glob_cmd)
    assert rc == 0 and out.strip() == "/nonexistent_dotfiles_glob_*", (marker, rc, out, err)

# Marker-free human shell and DOTFILES_KEEP_INTERACTIVE_ENV=1 opt-out keep zsh `nomatch` error
for label, extra in [
    ("human-nomatch", {}),
    ("opt-out-direct-nomatch", {"CLAUDECODE": "1", "DOTFILES_KEEP_INTERACTIVE_ENV": "1"}),
]:
    rc, out, err = run_zsh_raw([], extra, cmd=glob_cmd)
    assert rc != 0 and "no matches found" in err, (label, rc, out, err)

rc_nested_opt, out_nested_opt, err_nested_opt = run_zsh_raw(
    [],
    {"CLAUDECODE": "1", "SHLVL": "0"},
    cmd="DOTFILES_KEEP_INTERACTIVE_ENV=1 zsh -c " + shlex.quote(glob_cmd),
)
assert rc_nested_opt != 0 and "no matches found" in err_nested_opt, (rc_nested_opt, out_nested_opt, err_nested_opt)

# 5. Neutralizing conflicting single-letter aliases (q/p/r) for agent shells & marker-free snapshots
#    while keeping human interactive aliases untouched.
prezto_dir = os.path.join(home, ".zprezto")
os.makedirs(prezto_dir, exist_ok=True)
with open(os.path.join(prezto_dir, "init.zsh"), "w", encoding="utf-8") as f:
    f.write("alias p='${(z)PAGER}'\n")

# Interactive agent shell (`CLAUDECODE=1 zsh -i`) defines and invokes q/p/r functions cleanly
fn_cmd = "q() { echo ok-q; }; p() { echo ok-p; }; r() { echo ok-r; }; printf '__FN__%s,%s,%s\\n' \"$(q)\" \"$(p)\" \"$(r)\""
rc_ag_i, out_ag_i, _ = run_zsh_raw(["-i"], {"CLAUDECODE": "1"}, cmd=fn_cmd, use_pty=True)
assert rc_ag_i == 0 and "__FN__ok-q,ok-p,ok-r" in out_ag_i, (rc_ag_i, out_ag_i)

# Interactive human shell (`zsh -i`, marker-free) keeps q/p/r aliases intact
human_alias_cmd = "printf '__ALIASES__q=%s|p=%s|r=%s\\n' \"${aliases[q]:-}\" \"${aliases[p]:-}\" \"${aliases[r]:-}\""
rc_hu_i, out_hu_i, _ = run_zsh_raw(["-i"], {}, cmd=human_alias_cmd, use_pty=True)
assert rc_hu_i == 0, (rc_hu_i, out_hu_i)
assert "q=bundle exec rake quality" in out_hu_i and "p=${(z)PAGER}" in out_hu_i and "r=bundle exec rails" in out_hu_i, out_hu_i

# Marker-free snapshot fixture (simulates Codex/Claude snapshot captured without agent env markers)
snapshot_path = os.path.join(home, "marker-free-snapshot.sh")
with open(snapshot_path, "w", encoding="utf-8") as f:
    f.write(
        "# Snapshot file captured in marker-free interactive human shell\n"
        "unalias -a 2>/dev/null || true\n"
        "setopt autopushd\n"
        "setopt pushdignoredups\n"
        "setopt pushdtohome\n"
        "alias -- g='git'\n"
        "alias -- p='${(z)PAGER}'\n"
        "alias -- q='bundle exec rake quality'\n"
        "alias -- r='bundle exec rails'\n"
    )

snap_agent_cmd = (
    f"source {shlex.quote(snapshot_path)}\n"
    "q() { echo snap-q; }\n"
    "p() { echo snap-p; }\n"
    "r() { echo snap-r; }\n"
    "printf '__SNAP__%s,%s,%s|g=%s|glob=%s\\n' \"$(q)\" \"$(p)\" \"$(r)\" \"${aliases[g]:-}\" \"$(echo /nonexistent_snap_glob_*)\"\n"
)
for marker in [{"CODEX_THREAD_ID": "t-snap"}, {"CLAUDECODE": "1"}]:
    rc_s, out_s, err_s = run_zsh_raw([], marker, cmd=snap_agent_cmd)
    assert rc_s == 0, (marker, rc_s, out_s, err_s)
    assert "__SNAP__snap-q,snap-p,snap-r|g=git|glob=/nonexistent_snap_glob_*" in out_s, (marker, out_s, err_s)

# Marker-free human shell restoring the same snapshot retains q/p/r aliases and nomatch
snap_human_cmd = (
    f"source {shlex.quote(snapshot_path)}\n"
    "printf '__HSNAP__q=%s|p=%s|r=%s\\n' \"${aliases[q]:-}\" \"${aliases[p]:-}\" \"${aliases[r]:-}\"\n"
)
rc_hs, out_hs, err_hs = run_zsh_raw([], {}, cmd=snap_human_cmd)
assert rc_hs == 0 and "q=bundle exec rake quality|p=${(z)PAGER}|r=bundle exec rails" in out_hs, (rc_hs, out_hs, err_hs)
PY
  finish_test "agent Zsh env, PATH, startup safety, nonomatch, alias neutralization, and opt-out boundaries"
}

test_timeout_kill_grace_terminates_descendants() {
  local timeout_bin=""
  if command -v timeout >/dev/null 2>&1; then
    timeout_bin="timeout"
  elif command -v gtimeout >/dev/null 2>&1; then
    timeout_bin="gtimeout"
  else
    fail "timeout or gtimeout must be available to verify kill-grace termination"
  fi

  python3 - "$timeout_bin" <<'PY'
import subprocess, sys, time

tbin = sys.argv[1]

# 1. Silent hang
t0 = time.monotonic()
r1 = subprocess.run([tbin, "-k", "1", "1", "sh", "-c", "sleep 30"], capture_output=True, text=True, timeout=10)
assert r1.returncode != 0 and (time.monotonic() - t0) < 6, (r1.returncode, time.monotonic() - t0)

# 2. Periodic-output SIGTERM-ignoring process
t0 = time.monotonic()
r2 = subprocess.run(
    [tbin, "-k", "1", "1", "sh", "-c", 'trap "" TERM; while :; do echo tick; sleep 0.2; done'],
    capture_output=True,
    text=True,
    timeout=10,
)
assert r2.returncode != 0 and "tick" in r2.stdout and (time.monotonic() - t0) < 6, (r2.returncode, time.monotonic() - t0)

# 3. Wrapper shell exits on TERM while SIGTERM-ignoring descendant retains stdout:
#    GNU `timeout -k` exits once the direct child dies on TERM, so `-s KILL` is required
#    to kill the entire process group atomically and close tool stdout.
t0 = time.monotonic()
r3 = subprocess.run(
    [tbin, "-s", "KILL", "1", "sh", "-c", 'sh -c \'trap "" TERM; echo child; sleep 30\' & wait'],
    capture_output=True,
    text=True,
    timeout=10,
)
assert r3.returncode != 0 and "child" in r3.stdout and (time.monotonic() - t0) < 6, (r3.returncode, time.monotonic() - t0)
PY
  finish_test "timeout -k / -s KILL terminates silent, SIGTERM-ignoring, and descendant-stdio processes"
}

test_harness_env_reconciliation_and_links_only() {
  local DOTFILES_ROOT=$TEST_ROOT
  local XDG_CONFIG_HOME="$HOME/xdg"
  export DOTFILES_ROOT XDG_CONFIG_HOME

  # Seed pre-existing Claude settings (with custom timeout, conflicting managed env, & Orca hook),
  # Codex config.toml (CRLF, multiline string containing fake table header, [features], [hooks.state], conflicting EDITOR) + hooks.json,
  # and Gemini settings.json (with rtk-hook-gemini.sh and legacy 10ms timeout)
  mkdir -p "$HOME/.claude" "$HOME/.codex" "$HOME/.gemini"
  cat > "$HOME/.claude/settings.json" <<'JSON'
{
  "env": {
    "BASH_DEFAULT_TIMEOUT_MS": "90000",
    "GIT_EDITOR": "vim",
    "GIT_TERMINAL_PROMPT": "1"
  },
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "*",
        "hooks": [{"type": "command", "command": "echo orca", "timeout": 10}]
      }
    ]
  }
}
JSON
  cat > "$HOME/.codex/hooks.json" <<'JSON'
{
  "hooks": {
    "PreToolUse": [
      {
        "hooks": [{"type": "command", "command": "echo orca-codex", "timeout": 10}]
      },
      {
        "matcher": "Edit",
        "hooks": [{"type": "command", "command": "my-wrapper pre-tool-guard.sh", "timeout": 10}]
      }
    ]
  }
}
JSON
  cat > "$HOME/.gemini/settings.json" <<JSON
{
  "hooks": {
    "BeforeTool": [
      {
        "matcher": "run_shell_command",
        "hooks": [
          {"type": "command", "command": "/Users/tester/.gemini/hooks/rtk-hook-gemini.sh"},
          {"type": "command", "command": "'$HOME/.gemini/hooks/pre-tool-guard.sh' --harness gemini", "timeout": 10}
        ]
      }
    ]
  }
}
JSON
  mkdir -p "$HOME/.gemini/config"
  cat > "$HOME/.gemini/config/hooks.json" <<'JSON'
{
  "orca-status": {
    "PreToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {"type": "command", "command": "echo orca-agy", "timeout": 10}
        ]
      }
    ]
  }
}
JSON
  python3 - "$HOME/.codex/config.toml" <<'PY'
import sys
content = (
    "# Top comment preserved\r\n"
    "[features]\r\n"
    "hooks = true\r\n"
    "\r\n"
    "[notes]\r\n"
    'doc = """\r\n'
    "[shell_environment_policy.set]\r\n"
    'fake = "value"\r\n'
    '"""\r\n'
    "\r\n"
    "[hooks.state]\r\n"
    '[hooks.state."/Users/tester/.codex/hooks.json:pre_tool_use:0:0"]\r\n'
    'trusted_hash = "sha256:deadbeef"\r\n'
    "\r\n"
    "[shell_environment_policy.set]\r\n"
    'NODE_REPL_TRUSTED_BROWSER_CLIENT_SHA256S = "abc123"\r\n'
    'MULTILINE_NOTE = """\r\n'
    'PAGER = "inside-string"\r\n'
    '"""" # " """ in a comment\r\n'
    '"EDIT\\u004FR" = """\r\n'
    "nvim\r\n"
    '""" # keep comment\r\n'
    'PAGER = "less" # keep pager comment\r\n'
    "\r\n"
    "[tui]\r\n"
    "screen_reader_detection_done = true\r\n"
)
with open(sys.argv[1], "w", encoding="utf-8", newline="") as f:
    f.write(content)
PY

  install_dotfiles >/dev/null
  assert_false "absent ~/.claude-gamma should not be created" test -e "$HOME/.claude-gamma"

  # Snapshot bytes after first run and verify second run is byte-identical with zero backups
  cp "$HOME/.claude/settings.json" "$HOME/claude.after1"
  cp "$HOME/.codex/config.toml" "$HOME/codex.after1"
  cp "$HOME/.codex/hooks.json" "$HOME/codex-hooks.after1"
  cp "$HOME/.gemini/settings.json" "$HOME/gemini.after1"
  cp "$HOME/.gemini/config/hooks.json" "$HOME/agy-hooks.after1"
  install_dotfiles >/dev/null
  cmp -s "$HOME/claude.after1" "$HOME/.claude/settings.json" || fail "second install should not rewrite Claude settings.json"
  cmp -s "$HOME/codex.after1" "$HOME/.codex/config.toml" || fail "second install should not rewrite Codex config.toml"
  cmp -s "$HOME/codex-hooks.after1" "$HOME/.codex/hooks.json" || fail "second install should not rewrite Codex hooks.json"
  cmp -s "$HOME/gemini.after1" "$HOME/.gemini/settings.json" || fail "second install should not rewrite Gemini settings.json"
  cmp -s "$HOME/agy-hooks.after1" "$HOME/.gemini/config/hooks.json" || fail "second install should not rewrite Antigravity hooks.json"
  assert_eq 0 "$(find "$DOTFILES_BACKUP_ROOT" -type f 2>/dev/null | awk 'END { print NR + 0 }')" \
    "repeat install should create zero backups"

  # Verify strict parity, exclusions, preserved custom timeout/hooks, and byte-stable [hooks.state]
  python3 - "$TEST_ROOT" "$HOME" <<'PY'
import json, os, re, sys, tomllib

root, home = sys.argv[1], sys.argv[2]
export_re = re.compile(r"^export\s+([A-Z0-9_]+)='([^']*)'\s*$")
def load_sh(rel):
    out = {}
    with open(os.path.join(root, rel), "r", encoding="utf-8") as f:
        for line in f:
            m = export_re.match(line.strip())
            if m:
                out[m.group(1)] = m.group(2)
    return out

common = load_sh("ai/shared/agent-env-common.sh")
editors = load_sh("ai/shared/agent-env-editors.sh")

with open(os.path.join(home, ".claude/settings.json"), "r", encoding="utf-8") as f:
    claude = json.load(f)
c_env = claude["env"]
assert c_env["BASH_DEFAULT_TIMEOUT_MS"] == "90000", c_env
assert "EDITOR" not in c_env and "VISUAL" not in c_env and "GIT_SSH_COMMAND" not in c_env, c_env
for k, v in common.items():
    assert c_env[k] == v and isinstance(c_env[k], str), (k, c_env.get(k))
# Orca hook preserved alongside pre-tool-guard --harness claude and Stop t3-progress-title-sync
matchers = [e.get("matcher") for e in claude["hooks"]["PreToolUse"]]
assert "*" in matchers and "Bash" in matchers, matchers
claude_guard_cmds = [h.get("command", "") for e in claude["hooks"]["PreToolUse"] for h in e.get("hooks", []) if "pre-tool-guard.sh" in h.get("command", "")]
assert len(claude_guard_cmds) == 1 and "--harness claude" in claude_guard_cmds[0], claude_guard_cmds
claude_stop_cmds = [h.get("command", "") for e in claude["hooks"]["Stop"] for h in e.get("hooks", []) if "t3-progress-title-sync.sh" in h.get("command", "")]
assert len(claude_stop_cmds) == 1 and "--harness claude" in claude_stop_cmds[0], claude_stop_cmds
assert os.path.islink(os.path.join(home, ".claude/hooks/t3-progress-title-sync.sh"))

# Gemini hook preserves rtk-hook-gemini.sh, migrates 10ms -> 10000ms, and adds --harness gemini
with open(os.path.join(home, ".gemini/settings.json"), "r", encoding="utf-8") as f:
    gemini = json.load(f)
gem_hooks = [h for e in gemini["hooks"]["BeforeTool"] for h in e.get("hooks", [])]
assert any("rtk-hook-gemini.sh" in h.get("command", "") for h in gem_hooks), gem_hooks
gem_guard = [h for h in gem_hooks if "pre-tool-guard.sh" in h.get("command", "") and "--harness gemini" in h.get("command", "")]
assert len(gem_guard) == 1 and gem_guard[0]["timeout"] == 10000, gem_guard
assert os.path.islink(os.path.join(home, ".gemini/hooks/pre-tool-guard.sh"))

# Antigravity hooks.json preserves orca-status and adds named pre-tool-guard + t3-progress-title-sync with seconds timeout
with open(os.path.join(home, ".gemini/config/hooks.json"), "r", encoding="utf-8") as f:
    agy_hooks = json.load(f)
assert agy_hooks["orca-status"]["PreToolUse"][0]["hooks"][0]["command"] == "echo orca-agy", agy_hooks
agy_pre = agy_hooks["pre-tool-guard"]["PreToolUse"]
assert len(agy_pre) == 1 and agy_pre[0]["matcher"] == "run_command", agy_pre
agy_cmd = agy_pre[0]["hooks"][0]
assert agy_cmd["type"] == "command" and "--harness antigravity" in agy_cmd["command"] and agy_cmd["timeout"] == 10, agy_cmd
agy_sync = agy_hooks["t3-progress-title-sync"]["Stop"]
assert len(agy_sync) == 1 and agy_sync[0]["type"] == "command" and "--harness antigravity" in agy_sync[0]["command"] and agy_sync[0]["timeout"] == 10, agy_sync
assert os.path.islink(os.path.join(home, ".gemini/hooks/t3-progress-title-sync.sh"))

# Codex hooks.json keeps Orca at index 0, preserves unrelated Edit wrapper at index 1, appends Bash guard at trailing index 2, and adds Stop progress sync
with open(os.path.join(home, ".codex/hooks.json"), "r", encoding="utf-8") as f:
    codex_hooks = json.load(f)
cpre = codex_hooks["hooks"]["PreToolUse"]
assert len(cpre) == 3, cpre
assert cpre[0]["hooks"][0]["command"] == "echo orca-codex", cpre[0]
assert cpre[1]["matcher"] == "Edit" and cpre[1]["hooks"][0]["command"] == "my-wrapper pre-tool-guard.sh", cpre[1]
assert cpre[2]["matcher"] == "Bash" and "--harness codex" in cpre[2]["hooks"][0]["command"], cpre[2]
cstop = [h.get("command", "") for e in codex_hooks["hooks"]["Stop"] for h in e.get("hooks", []) if "t3-progress-title-sync.sh" in h.get("command", "")]
assert len(cstop) == 1 and "--harness codex" in cstop[0], cstop
assert os.path.islink(os.path.join(home, ".codex/hooks/pre-tool-guard.sh"))
assert os.path.islink(os.path.join(home, ".codex/hooks/t3-progress-title-sync.sh"))

codex_text = open(os.path.join(home, ".codex/config.toml"), "r", encoding="utf-8", newline="").read()
assert "# Top comment preserved\r\n" in codex_text
assert '[hooks.state."/Users/tester/.codex/hooks.json:pre_tool_use:0:0"]\r\ntrusted_hash = "sha256:deadbeef"\r\n' in codex_text
assert "[features]\r\nhooks = true\r\n" in codex_text
codex = tomllib.loads(codex_text)
assert "[shell_environment_policy.set]" in codex["notes"]["doc"] and 'fake = "value"' in codex["notes"]["doc"]
x_env = codex["shell_environment_policy"]["set"]
assert x_env["NODE_REPL_TRUSTED_BROWSER_CLIENT_SHA256S"] == "abc123"
assert x_env["EDITOR"] == "false"
assert "# keep comment" in codex_text and "# keep pager comment" in codex_text
assert "GIT_SSH_COMMAND" not in x_env
for k, v in {**common, **editors}.items():
    assert x_env[k] == v, (k, x_env.get(k))
PY

  # Verify optional ~/.claude-gamma is reconciled when present (both env and hook)
  mkdir -p "$HOME/.claude-gamma"
  install_dotfiles >/dev/null
  assert_true "existing ~/.claude-gamma settings.json should receive managed env" \
    grep -Fq '"GIT_TERMINAL_PROMPT": "0"' "$HOME/.claude-gamma/settings.json"
  assert_true "existing ~/.claude-gamma should symlink and register pre-tool-guard --harness claude" \
    grep -Fq -- '--harness claude' "$HOME/.claude-gamma/settings.json"
  assert_true "existing ~/.claude-gamma hook symlink should exist" test -L "$HOME/.claude-gamma/hooks/pre-tool-guard.sh"
  assert_false "~/.claude-gamma settings.json must not include EDITOR" \
    grep -Fq '"EDITOR"' "$HOME/.claude-gamma/settings.json"

  # Verify atomic Claude validation: malformed env must not partially write hooks
  printf '{"env": []}\n' > "$HOME/.claude/settings.json"
  if install_dotfiles > "$HOME/bad-env.out" 2>&1; then
    fail "install_dotfiles should fail on malformed Claude env"
  fi
  assert_eq '{"env": []}' "$(cat "$HOME/.claude/settings.json")" "malformed Claude env must not be partially modified with hooks"

  # Verify malformed configs are preserved untouched and cause non-zero status
  printf '{broken json\n' > "$HOME/.claude/settings.json"
  printf '[broken toml\n' > "$HOME/.codex/config.toml"
  if install_dotfiles > "$HOME/bad.out" 2>&1; then
    fail "install_dotfiles should return non-zero when live harness config is malformed"
  fi
  assert_eq '{broken json' "$(cat "$HOME/.claude/settings.json")" "malformed Claude settings must stay untouched"
  assert_eq '[broken toml' "$(cat "$HOME/.codex/config.toml")" "malformed Codex config must stay untouched"
  assert_true "malformed warning should name Claude settings" grep -Fq 'settings.json' "$HOME/bad.out"
  assert_true "malformed warning should name Codex config" grep -Fq 'config.toml' "$HOME/bad.out"

  # Verify ensure_ai_directory propagates mv failure, restores legacy symlink, and install_ai_links does not write through it (claude, claude-gamma alias, codex, gemini)
  local ai_fail_home="$TEST_SUITE_ROOT/ai-fail-home"
  local fake_root="$TEST_SUITE_ROOT/ai-fail-root"
  mkdir -p "$ai_fail_home" "$fake_root/ai/claude" "$fake_root/ai/codex" "$fake_root/ai/gemini" "$fake_root/ai/shared" "$fake_root/ai/hooks"
  printf '# shared\n' > "$fake_root/ai/shared/AGENTS.md"
  printf '# prefs\n' > "$fake_root/ai/shared/cua-driver-prefs.md"
  printf '#!/bin/sh\n' > "$fake_root/ai/hooks/pre-tool-guard.sh"
  printf '#!/bin/sh\n' > "$fake_root/ai/hooks/t3-progress-title-sync.sh"
  ln -s "$fake_root/ai/claude" "$ai_fail_home/.claude"
  ln -s "$ai_fail_home/.claude" "$ai_fail_home/.claude-gamma"
  ln -s "$fake_root/ai/codex" "$ai_fail_home/.codex"
  ln -s "$fake_root/ai/gemini" "$ai_fail_home/.gemini"
  if (
    HOME="$ai_fail_home"
    XDG_CONFIG_HOME="$ai_fail_home/xdg"
    DOTFILES_ROOT="$fake_root"
    mv() { return 1; }
    install_ai_links >/dev/null 2>&1
  ); then
    fail "install_ai_links should return non-zero when legacy mv fails"
  fi
  assert_true "ensure_ai_directory should restore legacy claude symlink on mv failure" test -L "$ai_fail_home/.claude"
  assert_true "ensure_ai_directory should restore legacy codex symlink on mv failure" test -L "$ai_fail_home/.codex"
  assert_true "ensure_ai_directory should restore legacy gemini symlink on mv failure" test -L "$ai_fail_home/.gemini"
  assert_false "install_ai_links must not write settings.json through restored legacy claude or gamma symlink" test -e "$fake_root/ai/claude/settings.json"
  assert_false "install_ai_links must not write hooks through restored legacy claude symlink" test -e "$fake_root/ai/claude/hooks/pre-tool-guard.sh"
  assert_false "install_ai_links must not write hooks.json through restored legacy codex symlink" test -e "$fake_root/ai/codex/hooks.json"
  assert_false "install_ai_links must not write config.toml through restored legacy codex symlink" test -e "$fake_root/ai/codex/config.toml"
  assert_false "install_ai_links must not write settings.json through restored legacy gemini symlink" test -e "$fake_root/ai/gemini/settings.json"
  assert_false "install_ai_links must not write config/hooks.json through restored legacy gemini symlink" test -e "$fake_root/ai/gemini/config/hooks.json"
  rm -rf "$ai_fail_home" "$fake_root"

  # Verify malformed JSON and invalid-schema Antigravity hooks.json fail independently in a clean HOME and stay untouched
  local agy_home="$TEST_SUITE_ROOT/agy-isolated-home"
  mkdir -p "$agy_home/.gemini/config"
  mkdir -p "$agy_home/.t3/userdata/providers/antigravity/profile-a/config" \
           "$agy_home/.t3/userdata/providers/antigravity/profile-b/config"
  cat > "$agy_home/.t3/userdata/providers/antigravity/profile-a/config/hooks.json" <<'JSON'
{
  "custom-hook": {
    "Stop": [
      {"type": "command", "command": "echo custom-t3-profile", "timeout": 10}
    ]
  }
}
JSON
  chmod 600 "$agy_home/.t3/userdata/providers/antigravity/profile-a/config/hooks.json"
  (
    HOME="$agy_home"
    XDG_CONFIG_HOME="$agy_home/xdg"
    export HOME XDG_CONFIG_HOME

    # 1. Invalid JSON syntax
    printf '{broken agy json\n' > "$HOME/.gemini/config/hooks.json"
    if install_dotfiles > "$HOME/bad-agy-json.out" 2>&1; then
      fail "install_dotfiles should return non-zero when Antigravity hooks.json has invalid JSON"
    fi
    assert_eq '{broken agy json' "$(cat "$HOME/.gemini/config/hooks.json")" "malformed Antigravity hooks.json must stay untouched"
    assert_true "malformed warning should name .gemini/config/hooks.json" grep -Fq '.gemini/config/hooks.json' "$HOME/bad-agy-json.out"

    # 2. Valid JSON with invalid schema: explicit null guard entry
    printf '{"pre-tool-guard": null}\n' > "$HOME/.gemini/config/hooks.json"
    if install_dotfiles > "$HOME/bad-agy-null.out" 2>&1; then
      fail "install_dotfiles should return non-zero when pre-tool-guard is null"
    fi
    assert_eq '{"pre-tool-guard": null}' "$(cat "$HOME/.gemini/config/hooks.json")" "null pre-tool-guard must stay untouched"

    # 3. Valid JSON with invalid schema variants: non-object root, non-object item, non-bool enabled, non-list PreToolUse, non-string matcher, missing hooks, non-list hooks, non-object handler
    for bad_payload in \
      '[]' \
      '{"pre-tool-guard": {"PreToolUse": [false]}}' \
      '{"pre-tool-guard": {"enabled": "no", "PreToolUse": []}}' \
      '{"pre-tool-guard": {"PreToolUse": {}}}' \
      '{"pre-tool-guard": {"PreToolUse": [{"matcher": 123, "hooks": []}]}}' \
      '{"pre-tool-guard": {"PreToolUse": [{"matcher": "run_command"}]}}' \
      '{"pre-tool-guard": {"PreToolUse": [{"matcher": "run_command", "hooks": "bad"}]}}' \
      '{"pre-tool-guard": {"PreToolUse": [{"matcher": "run_command", "hooks": [123]}]}}' \
      '{"t3-progress-title-sync": null}' \
      '{"t3-progress-title-sync": {"enabled": "no", "Stop": []}}' \
      '{"t3-progress-title-sync": {"Stop": {}}}' \
      '{"t3-progress-title-sync": {"Stop": [123]}}'; do
      printf '%s\n' "$bad_payload" > "$HOME/.gemini/config/hooks.json"
      if install_dotfiles > "$HOME/bad-agy-schema.out" 2>&1; then
        fail "install_dotfiles should return non-zero for invalid Antigravity schema: $bad_payload"
      fi
      assert_eq "$bad_payload" "$(cat "$HOME/.gemini/config/hooks.json")" "schema-invalid Antigravity hooks.json must stay untouched: $bad_payload"
    done

    # 4. Preserve user enabled=false, existing '*' matcher without duplicating, raise short timeout (<10s -> 10s), keep >=10s (15s), and preserve 0600 permissions
    cat > "$HOME/.gemini/config/hooks.json" <<JSON
{
  "pre-tool-guard": {
    "enabled": false,
    "PreToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {"type": "command", "command": "$HOME/.gemini/hooks/pre-tool-guard.sh", "timeout": 15}
        ]
      }
    ]
  }
}
JSON
    chmod 600 "$HOME/.gemini/config/hooks.json"
    install_dotfiles >/dev/null
    python3 - "$HOME/.gemini/config/hooks.json" "$HOME/.t3/userdata/providers/antigravity/profile-a/config/hooks.json" "$HOME/.t3/userdata/providers/antigravity/profile-b/config/hooks.json" <<'PY'
import json, os, stat, sys
p, pa, pb = sys.argv[1], sys.argv[2], sys.argv[3]
assert stat.S_IMODE(os.stat(p).st_mode) == 0o600, oct(os.stat(p).st_mode)
d = json.load(open(p))
g = d["pre-tool-guard"]
assert g["enabled"] is False, g
assert len(g["PreToolUse"]) == 1 and g["PreToolUse"][0]["matcher"] == "*", g
h = g["PreToolUse"][0]["hooks"][0]
assert "--harness antigravity" in h["command"] and h["timeout"] == 15, h

# Isolated T3 Antigravity profiles receive t3-progress-title-sync without pre-tool-guard and preserve custom hooks + 0600 perms
for prof_path, expect_custom in ((pa, True), (pb, False)):
    assert stat.S_IMODE(os.stat(prof_path).st_mode) == 0o600, (prof_path, oct(os.stat(prof_path).st_mode))
    pd = json.load(open(prof_path))
    assert "pre-tool-guard" not in pd, (prof_path, pd)
    if expect_custom:
        assert pd["custom-hook"]["Stop"][0]["command"] == "echo custom-t3-profile", pd
    sync_stop = pd["t3-progress-title-sync"]["Stop"]
    assert len(sync_stop) == 1 and "--harness antigravity" in sync_stop[0]["command"] and sync_stop[0]["timeout"] == 10, sync_stop
PY
    # Idempotency on T3 profile hooks.json
    cp "$HOME/.t3/userdata/providers/antigravity/profile-a/config/hooks.json" "$HOME/t3-profile-a.after1"
    install_dotfiles >/dev/null
    cmp -s "$HOME/t3-profile-a.after1" "$HOME/.t3/userdata/providers/antigravity/profile-a/config/hooks.json" \
      || fail "second install should not rewrite T3 Antigravity profile hooks.json"

    # Malformed T3 profile hooks.json must fail non-zero and remain untouched
    printf '{"t3-progress-title-sync": null}\n' > "$HOME/.t3/userdata/providers/antigravity/profile-b/config/hooks.json"
    if install_dotfiles > "$HOME/bad-t3-profile.out" 2>&1; then
      fail "install_dotfiles should return non-zero when T3 Antigravity profile hooks.json has invalid schema"
    fi
    assert_eq '{"t3-progress-title-sync": null}' "$(cat "$HOME/.t3/userdata/providers/antigravity/profile-b/config/hooks.json")" \
      "invalid T3 profile hooks.json must stay untouched"
    rm -f "$HOME/.t3/userdata/providers/antigravity/profile-b/config/hooks.json"

    # Explicit T3CODE_HOME override targets only the override directory without touching $HOME/.t3
    local custom_t3="$HOME/custom-t3-home"
    mkdir -p "$custom_t3/userdata/providers/antigravity/override-prof/config"
    (
      export T3CODE_HOME="$custom_t3"
      install_dotfiles >/dev/null
    )
    python3 - "$custom_t3/userdata/providers/antigravity/override-prof/config/hooks.json" <<'PY'
import json, sys
pd = json.load(open(sys.argv[1]))
assert "pre-tool-guard" not in pd, pd
sync_stop = pd["t3-progress-title-sync"]["Stop"]
assert len(sync_stop) == 1 and "--harness antigravity" in sync_stop[0]["command"], sync_stop
PY
    assert_false "T3CODE_HOME override should not recreate deleted $HOME/.t3 profile hooks.json" \
      test -e "$HOME/.t3/userdata/providers/antigravity/profile-b/config/hooks.json"

    # Malformed nested hooks.Stop in Claude settings.json and Codex hooks.json must fail non-zero and stay untouched
    for bad_stop in \
      '{"hooks": {"Stop": null}}' \
      '{"hooks": {"Stop": [null]}}' \
      '{"hooks": {"Stop": [{"hooks": "bad"}]}}' \
      '{"hooks": {"Stop": [{"hooks": [123]}]}}'; do
      printf '%s\n' "$bad_stop" > "$HOME/.claude/settings.json"
      if install_dotfiles > "$HOME/bad-claude-stop.out" 2>&1; then
        fail "install_dotfiles should reject invalid Claude hooks.Stop: $bad_stop"
      fi
      assert_eq "$bad_stop" "$(cat "$HOME/.claude/settings.json")" "invalid Claude settings.json must stay untouched: $bad_stop"
    done
    rm -f "$HOME/.claude/settings.json"

    for bad_stop in \
      '{"hooks": {"Stop": null}}' \
      '{"hooks": {"Stop": [null]}}' \
      '{"hooks": {"Stop": [{"hooks": "bad"}]}}' \
      '{"hooks": {"Stop": [{"hooks": [123]}]}}'; do
      printf '%s\n' "$bad_stop" > "$HOME/.codex/hooks.json"
      if install_dotfiles > "$HOME/bad-codex-stop.out" 2>&1; then
        fail "install_dotfiles should reject invalid Codex hooks.Stop: $bad_stop"
      fi
      assert_eq "$bad_stop" "$(cat "$HOME/.codex/hooks.json")" "invalid Codex hooks.json must stay untouched: $bad_stop"
    done
    rm -f "$HOME/.codex/hooks.json"

    # 5. Short timeout (<10s) raised to 10s; non-matching matcher ('read_file') still appends run_command group
    cat > "$HOME/.gemini/config/hooks.json" <<JSON
{
  "pre-tool-guard": {
    "PreToolUse": [
      {
        "matcher": "read_file",
        "hooks": [
          {"type": "command", "command": "$HOME/.gemini/hooks/pre-tool-guard.sh", "timeout": 5}
        ]
      }
    ]
  }
}
JSON
    install_dotfiles >/dev/null
    python3 - "$HOME/.gemini/config/hooks.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
pre = d["pre-tool-guard"]["PreToolUse"]
assert len(pre) == 2, pre
assert pre[0]["matcher"] == "read_file" and pre[0]["hooks"][0]["timeout"] == 10, pre[0]
assert pre[1]["matcher"] == "run_command" and pre[1]["hooks"][0]["timeout"] == 10 and "--harness antigravity" in pre[1]["hooks"][0]["command"], pre[1]
PY
  )
  rm -rf "$agy_home"

  # Verify HOME containing an apostrophe generates valid shell-quoted hook commands
  local apos_home="$TEST_SUITE_ROOT/o'brien"
  mkdir -p "$apos_home"
  (
    HOME="$apos_home"
    XDG_CONFIG_HOME="$apos_home/xdg"
    export HOME XDG_CONFIG_HOME
    install_dotfiles >/dev/null
    python3 - "$apos_home" <<'PY'
import json, os, shlex, sys
h = sys.argv[1]
for rel, ev, flag in [
    (".claude/settings.json", "PreToolUse", "claude"),
    (".claude/settings.json", "Stop", "claude"),
    (".gemini/settings.json", "BeforeTool", "gemini"),
    (".codex/hooks.json", "PreToolUse", "codex"),
    (".codex/hooks.json", "Stop", "codex"),
]:
    d = json.load(open(os.path.join(h, rel)))
    cmds = [x["command"] for g in d["hooks"][ev] for x in g["hooks"] if f"--harness {flag}" in x["command"]]
    assert len(cmds) == 1, (rel, ev, cmds)
    parsed = shlex.split(cmds[0])
    assert parsed[1:] == ["--harness", flag] and os.path.exists(parsed[0]), parsed
agy_d = json.load(open(os.path.join(h, ".gemini/config/hooks.json")))
agy_cmds = [x["command"] for g in agy_d["pre-tool-guard"]["PreToolUse"] for x in g["hooks"] if "--harness antigravity" in x["command"]]
assert len(agy_cmds) == 1, agy_cmds
agy_parsed = shlex.split(agy_cmds[0])
assert agy_parsed[1:] == ["--harness", "antigravity"] and os.path.exists(agy_parsed[0]), agy_parsed
agy_sync_cmds = [x["command"] for x in agy_d["t3-progress-title-sync"]["Stop"] if "--harness antigravity" in x["command"]]
assert len(agy_sync_cmds) == 1, agy_sync_cmds
agy_sync_parsed = shlex.split(agy_sync_cmds[0])
assert agy_sync_parsed[1:] == ["--harness", "antigravity"] and os.path.exists(agy_sync_parsed[0]), agy_sync_parsed
PY
  )
  rm -rf "$apos_home"

  # Verify ./install.sh --links-only invokes ONLY install_dotfiles, and full mode continues past reconcile warnings
  local calls_log="$HOME/links-only.calls"
  (
    # shellcheck source=../../install.sh
    source "$TEST_ROOT/install.sh"
    detect_platform() { printf 'detect_platform\n' >> "$calls_log"; }
    install_packages() { printf 'install_packages\n' >> "$calls_log"; }
    install_hack_nerd_font() { printf 'install_hack_nerd_font\n' >> "$calls_log"; }
    install_prezto() { printf 'install_prezto\n' >> "$calls_log"; }
    install_dotfiles() { printf 'install_dotfiles\n' >> "$calls_log"; }
    configure_skillshare() { printf 'configure_skillshare\n' >> "$calls_log"; }
    sync_neovim_plugins() { printf 'sync_neovim_plugins\n' >> "$calls_log"; }
    ensure_zsh_login_shell() { printf 'ensure_zsh_login_shell\n' >> "$calls_log"; }
    main --links-only >/dev/null
  )
  assert_eq "install_dotfiles" "$(cat "$calls_log")" "--links-only must call only install_dotfiles"

  local full_calls="$HOME/full.calls"
  (
    # shellcheck source=../../install.sh
    source "$TEST_ROOT/install.sh"
    detect_platform() { PLATFORM=macos; PACKAGE_MANAGER=brew; }
    install_packages() { printf 'install_packages\n' >> "$full_calls"; }
    install_hack_nerd_font() { printf 'install_hack_nerd_font\n' >> "$full_calls"; }
    install_prezto() { printf 'install_prezto\n' >> "$full_calls"; }
    install_dotfiles() { printf 'install_dotfiles\n' >> "$full_calls"; return 1; }
    configure_skillshare() { printf 'configure_skillshare\n' >> "$full_calls"; }
    sync_neovim_plugins() { printf 'sync_neovim_plugins\n' >> "$full_calls"; }
    ensure_zsh_login_shell() { printf 'ensure_zsh_login_shell\n' >> "$full_calls"; }
    if main >/dev/null 2>&1; then
      exit 1
    fi
    exit 0
  ) || fail "full install should continue remaining steps then return non-zero on dotfiles warning"
  assert_true "full install should still run configure_skillshare after dotfiles warning" grep -Fq 'configure_skillshare' "$full_calls"
  assert_true "full install should still run ensure_zsh_login_shell after dotfiles warning" grep -Fq 'ensure_zsh_login_shell' "$full_calls"

  # Verify a failing non-AI template link propagates non-zero even when install_dotfiles is called under `||`
  local fail_link_home="$TEST_SUITE_ROOT/fail-link-home"
  mkdir -p "$fail_link_home"
  (
    HOME="$fail_link_home"
    XDG_CONFIG_HOME="$fail_link_home/xdg"
    export HOME XDG_CONFIG_HOME
    ensure_symlink() {
      if [[ "$2" == "$HOME/.zshrc" ]]; then
        return 1
      fi
      command true
    }
    local st=0
    install_dotfiles >/dev/null 2>&1 || st=$?
    [[ "$st" -ne 0 ]] || exit 1
  ) || fail "failing template link must propagate non-zero through install_dotfiles under ||"
  rm -rf "$fail_link_home"

  finish_test "harness env reconciliation, parity, malformed fail-safe, and --links-only"
}

test_agent_telemetry_readonly_fixture() {
  local script="$TEST_ROOT/ai/scripts/agent-telemetry.py"
  assert_true "agent-telemetry.py should be executable" test -x "$script"

  python3 - "$script" "$HOME" <<'PY'
import json
import os
import sqlite3
import subprocess
import sys

script, home = sys.argv[1], sys.argv[2]
db_path = os.path.join(home, "telemetry fixture.sqlite")

conn = sqlite3.connect(db_path)
conn.executescript(
    """
    CREATE TABLE projection_projects (
      project_id TEXT PRIMARY KEY,
      title TEXT NOT NULL,
      workspace_root TEXT NOT NULL,
      scripts_json TEXT NOT NULL DEFAULT '[]',
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      deleted_at TEXT
    );
    CREATE TABLE orchestration_v2_projection_threads (
      thread_id TEXT PRIMARY KEY,
      project_id TEXT NOT NULL,
      title TEXT NOT NULL,
      default_provider TEXT NOT NULL,
      runtime_mode TEXT NOT NULL DEFAULT 'full-access',
      interaction_mode TEXT NOT NULL DEFAULT 'default',
      active_provider_thread_id TEXT,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      archived_at TEXT,
      deleted_at TEXT,
      payload_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX orchestration_v2_projection_threads_project_updated_idx
      ON orchestration_v2_projection_threads(project_id, updated_at);
    CREATE TABLE orchestration_v2_projection_runs (
      run_id TEXT PRIMARY KEY,
      thread_id TEXT NOT NULL,
      ordinal INTEGER NOT NULL,
      provider TEXT NOT NULL,
      provider_thread_id TEXT,
      status TEXT NOT NULL,
      requested_at TEXT NOT NULL,
      completed_at TEXT,
      payload_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE orchestration_v2_projection_turn_items (
      turn_item_id TEXT PRIMARY KEY,
      thread_id TEXT NOT NULL,
      run_id TEXT,
      node_id TEXT,
      provider_thread_id TEXT,
      provider_turn_id TEXT,
      parent_item_id TEXT,
      ordinal INTEGER NOT NULL,
      type TEXT NOT NULL,
      status TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      payload_json TEXT NOT NULL
    );
    CREATE INDEX orchestration_v2_projection_turn_items_thread_type_idx
      ON orchestration_v2_projection_turn_items(thread_id, type, status);
    """
)

# Projects: inspiria, hourbun, unrelated 'other', plus deleted inspiria
conn.executemany(
    "INSERT INTO projection_projects(project_id, title, workspace_root, created_at, updated_at, deleted_at) VALUES (?,?,?,?,?,?)",
    [
        ("p-insp", "inspiria", "/tmp/inspiria", "2026-10-01T00:00:00.000Z", "2026-12-20T00:00:00.000Z", None),
        ("p-hour", "hourbun", "/tmp/hourbun", "2026-10-01T00:00:00.000Z", "2026-12-20T00:00:00.000Z", None),
        ("p-other", "other", "/tmp/other", "2026-10-01T00:00:00.000Z", "2026-12-20T00:00:00.000Z", None),
        ("p-del", "inspiria", "/tmp/old-insp", "2026-10-01T00:00:00.000Z", "2026-12-20T00:00:00.000Z", "2026-12-01T00:00:00.000Z"),
    ],
)

conn.executemany(
    "INSERT INTO orchestration_v2_projection_threads(thread_id, project_id, title, default_provider, created_at, updated_at) VALUES (?,?,?,?,?,?)",
    [
        ("t-insp-1", "p-insp", "Insp Thread", "claudeAgent", "2026-12-01T00:00:00.000Z", "2026-12-24T12:00:00.000Z"),
        ("t-hour-1", "p-hour", "Hour Thread", "codex", "2026-12-01T00:00:00.000Z", "2026-12-24T12:00:00.000Z"),
        ("t-hour-old", "p-hour", "Old Thread", "codex", "2026-10-01T00:00:00.000Z", "2026-10-10T00:00:00.000Z"),
        ("t-other-1", "p-other", "Other Thread", "antigravity", "2026-12-01T00:00:00.000Z", "2026-12-24T12:00:00.000Z"),
    ],
)

conn.executemany(
    "INSERT INTO orchestration_v2_projection_runs(run_id, thread_id, ordinal, provider, status, requested_at, completed_at) VALUES (?,?,?,?,?,?,?)",
    [
        ("r-insp-claude", "t-insp-1", 1, "claudeAgent", "completed", "2026-12-20T10:00:00.000Z", "2026-12-20T10:10:00.000Z"),
        ("r-insp-agy", "t-insp-1", 2, "antigravity", "completed", "2026-12-21T10:00:00.000Z", "2026-12-21T10:10:00.000Z"),
        ("r-hour-codex", "t-hour-1", 1, "codex", "completed", "2026-12-22T10:00:00.000Z", "2026-12-22T10:10:00.000Z"),
        ("r-hour-grok", "t-hour-1", 2, "grok", "completed", "2026-12-23T10:00:00.000Z", "2026-12-23T10:10:00.000Z"),
        ("r-hour-old", "t-hour-old", 1, "codex", "completed", "2026-10-10T10:00:00.000Z", "2026-10-10T10:10:00.000Z"),
        ("r-other-agy", "t-other-1", 1, "antigravity", "completed", "2026-12-22T10:00:00.000Z", "2026-12-22T10:10:00.000Z"),
    ],
)

def make_payload(cmd, output, started, completed, exit_code=0):
    return json.dumps(
        {
            "input": cmd,
            "output": output,
            "startedAt": started,
            "completedAt": completed,
            "exitCode": exit_code,
        },
        separators=(",", ":"),
    )

items = [
    # inspiria / claudeAgent: pre-tool-guard denial + zsh NOMATCH + scripts/verify (120s)
    (
        "i-1", "t-insp-1", "r-insp-claude", 1, "command_execution", "failed", "2026-12-20T10:00:05.000Z",
        make_payload("cd $S && mix test", "Error: PreToolUse:Bash hook error: Cannot determine target directory for `cd $S`.", "2026-12-20T10:00:00.000Z", "2026-12-20T10:00:05.000Z", None),
    ),
    (
        "i-2", "t-insp-1", "r-insp-claude", 2, "command_execution", "completed", "2026-12-20T10:01:10.000Z",
        make_payload("grep foo lib/**/*.ex", "zsh:1: no matches found: lib/**/*.ex", "2026-12-20T10:01:00.000Z", "2026-12-20T10:01:10.000Z", None),
    ),
    (
        "i-3", "t-insp-1", "r-insp-claude", 3, "command_execution", "completed", "2026-12-20T10:04:00.000Z",
        make_payload("./scripts/verify full", "All checks passed", "2026-12-20T10:02:00.000Z", "2026-12-20T10:04:00.000Z", None),
    ),
    # inspiria / antigravity: PG 53300 + :eaddrinuse + pw mise error + interrupted outlier (ignored wall-clock)
    (
        "i-4", "t-insp-1", "r-insp-agy", 4, "command_execution", "failed", "2026-12-21T10:01:00.000Z",
        make_payload("mix test test/foo_test.exs", "** (Postgrex.Error) FATAL 53300 (too_many_connections): sorry, too many clients already", "2026-12-21T10:00:00.000Z", "2026-12-21T10:01:00.000Z", 1),
    ),
    (
        "i-5", "t-insp-1", "r-insp-agy", 5, "command_execution", "completed", "2026-12-21T10:02:30.000Z",
        make_payload("mix phx.server", "Failed to start Ranch listener: {:error, :eaddrinuse}", "2026-12-21T10:02:00.000Z", "2026-12-21T10:02:30.000Z", 1),
    ),
    (
        "i-6", "t-insp-1", "r-insp-agy", 6, "command_execution", "failed", "2026-12-21T10:03:20.000Z",
        make_payload("playwright-cli open http://localhost:4000", "mise ERROR failed to execute playwright-cli", "2026-12-21T10:03:00.000Z", "2026-12-21T10:03:20.000Z", 1),
    ),
    (
        "i-7", "t-insp-1", "r-insp-agy", 7, "command_execution", "interrupted", "2026-12-21T15:00:00.000Z",
        make_payload("mix test", "interrupted later", "2026-12-21T10:05:00.000Z", "2026-12-21T15:00:00.000Z", None),
    ),
    # hourbun / codex: pre-tool-guard denial + false-positive control (completed cat) + _build lock + mix credo (40s) + gh (90s)
    (
        "h-1", "t-hour-1", "r-hour-codex", 1, "command_execution", "failed", "2026-12-22T10:00:02.000Z",
        make_payload("/bin/zsh -lc 'gh run watch 123'", "[hang-unbounded-watch] gh run watch has no built-in timeout", "2026-12-22T10:00:00.000Z", "2026-12-22T10:00:02.000Z", 2),
    ),
    (
        "h-2", "t-hour-1", "r-hour-codex", 2, "command_execution", "completed", "2026-12-22T10:00:10.000Z",
        make_payload("cat ai/hooks/pre-tool-guard.sh", "PreToolUse hook script source code", "2026-12-22T10:00:05.000Z", "2026-12-22T10:00:10.000Z", 0),
    ),
    (
        "h-3", "t-hour-1", "r-hour-codex", 3, "command_execution", "completed", "2026-12-22T10:01:40.000Z",
        make_payload("/bin/zsh -lc 'mix credo --strict'", "Waiting for lock on the build directory\nAll checks passed", "2026-12-22T10:01:00.000Z", "2026-12-22T10:01:40.000Z", 0),
    ),
    (
        "h-4", "t-hour-1", "r-hour-codex", 4, "command_execution", "completed", "2026-12-22T10:03:30.000Z",
        make_payload("/bin/zsh -lc 'gh run view 456'", "completed success", "2026-12-22T10:02:00.000Z", "2026-12-22T10:03:30.000Z", 0),
    ),
    # hourbun / grok: PG pool timeout + pool_size/timeout pre-filter alignment + mix dialyzer (50s) + mix sobelow (15s)
    (
        "h-5", "t-hour-1", "r-hour-grok", 5, "command_execution", "failed", "2026-12-23T10:00:50.000Z",
        make_payload("mix dialyzer", "DBConnection.ConnectionError: connection not available and request was dropped from queue", "2026-12-23T10:00:00.000Z", "2026-12-23T10:00:50.000Z", 1),
    ),
    (
        "h-5b", "t-hour-1", "r-hour-grok", 6, "command_execution", "failed", "2026-12-23T10:01:00.000Z",
        make_payload("mix test test/pool_test.exs", "** (DBConnection.ConnectionError) client timed out; increase :pool_size or :timeout", "2026-12-23T10:00:55.000Z", "2026-12-23T10:01:00.000Z", 1),
    ),
    (
        "h-6", "t-hour-1", "r-hour-grok", 7, "command_execution", "completed", "2026-12-23T10:01:15.000Z",
        make_payload("mix sobelow --config", "No findings", "2026-12-23T10:01:00.000Z", "2026-12-23T10:01:15.000Z", 0),
    ),
    # Source-inspection false-positive controls: `cat ai/scripts/agent-telemetry.py` and `rg` containing all 6 signatures in code MUST contribute 0
    (
        "h-7", "t-hour-1", "r-hour-codex", 8, "command_execution", "completed", "2026-12-22T10:03:40.000Z",
        make_payload(
            "cat ai/scripts/agent-telemetry.py",
            "\n".join([
                'if "pretooluse:bash hook error" in out_lower:',
                '    # [hang-unbounded-watch]',
                'if "no matches found:" in out_lower:',
                '    # zsh:1: no matches found: example',
                'RE_PG_POOL = re.compile(r"connection not available|checkout timeout|too many clients|pool_size.*timeout")',
                '# FATAL 53300 Postgrex.Error',
                'if "eaddrinuse" in out_lower:',
                'if "waiting for lock on the build directory" in out_lower:',
                '    b"mise ERROR" in payload  # playwright',
            ]),
            "2026-12-22T10:03:35.000Z",
            "2026-12-22T10:03:40.000Z",
            0,
        ),
    ),
    (
        "h-8", "t-hour-1", "r-hour-codex", 9, "command_execution", "completed", "2026-12-22T10:03:45.000Z",
        make_payload(
            '/bin/zsh -lc \'rg "too many clients" ai/scripts/agent-telemetry.py\'',
            'ai/scripts/agent-telemetry.py:60:    r"connection not available|checkout timeout|too many clients|pool_size.*timeout"',
            "2026-12-22T10:03:42.000Z",
            "2026-12-22T10:03:45.000Z",
            0,
        ),
    ),
    # R2-8: Quote-aware splitting for regex alternation inside quotes (0 failures), newline-separated non-inspect cmd (real failure), uppercase [DENY-...] pre-filter
    (
        "h-9", "t-hour-1", "r-hour-codex", 10, "command_execution", "completed", "2026-12-22T10:03:47.000Z",
        make_payload(
            'rg "too many clients|checkout timeout" lib',
            'lib/db.ex:12: # handle too many clients or checkout timeout',
            "2026-12-22T10:03:45.000Z",
            "2026-12-22T10:03:47.000Z",
            0,
        ),
    ),
    (
        "h-10", "t-hour-1", "r-hour-codex", 11, "command_execution", "completed", "2026-12-22T10:03:49.000Z",
        make_payload(
            "rg 'eaddrinuse|foo'",
            'lib/server.ex:40: {:error, :eaddrinuse}',
            "2026-12-22T10:03:47.000Z",
            "2026-12-22T10:03:49.000Z",
            0,
        ),
    ),
    (
        "h-11", "t-hour-1", "r-hour-grok", 12, "command_execution", "failed", "2026-12-23T10:01:30.000Z",
        make_payload(
            "cd /tmp/hourbun && cat README.md\nmix test test/app_test.exs",
            "Failed to start Ranch listener: {:error, :eaddrinuse}",
            "2026-12-23T10:01:20.000Z",
            "2026-12-23T10:01:30.000Z",
            1,
        ),
    ),
    (
        "h-12", "t-hour-1", "r-hour-grok", 13, "command_execution", "failed", "2026-12-23T10:01:35.000Z",
        make_payload(
            "mix ecto.drop",
            "[DENY-RULE] Destructive database drop refused",
            "2026-12-23T10:01:34.000Z",
            "2026-12-23T10:01:35.000Z",
            2,
        ),
    ),
    # Non-command item (must be ignored), old window item (must be excluded), other project item (must be excluded)
    (
        "h-noncmd", "t-hour-1", "r-hour-grok", 14, "assistant_message", "completed", "2026-12-23T10:02:00.000Z",
        make_payload("mix test", "no matches found: ignored", "2026-12-23T10:01:50.000Z", "2026-12-23T10:02:00.000Z", 0),
    ),
    (
        "h-old", "t-hour-old", "r-hour-old", 1, "command_execution", "failed", "2026-10-10T10:00:10.000Z",
        make_payload("mix test", "zsh:1: no matches found: old", "2026-10-10T10:00:00.000Z", "2026-10-10T10:00:10.000Z", 1),
    ),
    (
        "o-1", "t-other-1", "r-other-agy", 1, "command_execution", "failed", "2026-12-22T10:00:10.000Z",
        make_payload("mix test", "zsh:1: no matches found: other", "2026-12-22T10:00:00.000Z", "2026-12-22T10:00:10.000Z", 1),
    ),
]
conn.executemany(
    "INSERT INTO orchestration_v2_projection_turn_items(turn_item_id, thread_id, run_id, ordinal, type, status, updated_at, payload_json) VALUES (?,?,?,?,?,?,?,?)",
    items,
)
conn.commit()
conn.close()

def stat_sig(path):
    st = os.stat(path)
    return (st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

before_stat = stat_sig(db_path)
before_files = sorted(os.listdir(home))

now_ts = "2026-12-25T12:00:00.000Z"
res_json = subprocess.run(
    [script, "--db", db_path, "--days", "30", "--now", now_ts, "--json"],
    capture_output=True,
    text=True,
    check=True,
)
res_text = subprocess.run(
    [script, "--db", db_path, "--days", "30", "--now", now_ts],
    capture_output=True,
    text=True,
    check=True,
)

after_stat = stat_sig(db_path)
after_files = sorted(os.listdir(home))
assert before_stat == after_stat, f"DB stat mutated: before={before_stat} after={after_stat}"
assert before_files == after_files, f"Unexpected sidecar files created: before={before_files} after={after_files}"

data = json.loads(res_json.stdout)
assert data["projects_matched"] == ["hourbun", "inspiria"], data["projects_matched"]
assert "~/.claude/projects/" in data["scope_note"], data["scope_note"]

# Exact grand totals: 4 runs, 20 commands (7 inspiria + 13 hourbun)
assert data["totals"] == {
    "runs": 4,
    "commands": 20,
    "wall_clock_seconds": 475.0,
    "failures": {
        "pre_tool_guard": 3,
        "zsh_nomatch": 1,
        "postgres_pool": 3,
        "eaddrinuse": 2,
        "build_lock": 1,
        "playwright_mise": 1,
    },
}, data["totals"]

# Exact per-project totals
assert data["by_project"]["inspiria"] == {
    "runs": 2,
    "commands": 7,
    "wall_clock_seconds": 245.0,
    "failures": {
        "pre_tool_guard": 1,
        "zsh_nomatch": 1,
        "postgres_pool": 1,
        "eaddrinuse": 1,
        "build_lock": 0,
        "playwright_mise": 1,
    },
}, data["by_project"]["inspiria"]

assert data["by_project"]["hourbun"] == {
    "runs": 2,
    "commands": 13,
    "wall_clock_seconds": 230.0,
    "failures": {
        "pre_tool_guard": 2,
        "zsh_nomatch": 0,
        "postgres_pool": 2,
        "eaddrinuse": 1,
        "build_lock": 1,
        "playwright_mise": 0,
    },
}, data["by_project"]["hourbun"]

# All 4 providers accounted for deterministically
assert sorted(data["by_provider"].keys()) == ["antigravity", "claudeAgent", "codex", "grok"], data["by_provider"]
assert data["by_provider"]["claudeAgent"]["failures"]["pre_tool_guard"] == 1
assert data["by_provider"]["codex"]["failures"] == {
    "pre_tool_guard": 1,
    "zsh_nomatch": 0,
    "postgres_pool": 0,
    "eaddrinuse": 0,
    "build_lock": 1,
    "playwright_mise": 0,
}, data["by_provider"]["codex"]["failures"]
assert data["by_provider"]["antigravity"]["failures"]["eaddrinuse"] == 1
assert data["by_provider"]["antigravity"]["failures"]["playwright_mise"] == 1
assert data["by_provider"]["grok"]["failures"] == {
    "pre_tool_guard": 1,
    "zsh_nomatch": 0,
    "postgres_pool": 2,
    "eaddrinuse": 1,
    "build_lock": 0,
    "playwright_mise": 0,
}, data["by_provider"]["grok"]["failures"]

# Exact top wall-clock command categories ordering and totals
assert data["top_command_categories"] == [
    {"category": "scripts/verify", "count": 1, "wall_clock_seconds": 120.0},
    {"category": "gh", "count": 2, "wall_clock_seconds": 92.0},
    {"category": "mix test", "count": 5, "wall_clock_seconds": 80.0},
    {"category": "mix dialyzer", "count": 1, "wall_clock_seconds": 50.0},
    {"category": "mix credo", "count": 1, "wall_clock_seconds": 40.0},
    {"category": "mix sobelow", "count": 1, "wall_clock_seconds": 15.0},
], data["top_command_categories"]

# Text output checks
assert "Scope note: SQLite-only scan excludes disjoint standalone/subagent ~/.claude/projects/ JSONLs" in res_text.stdout
assert "=== Top Wall-Clock Command Categories ===" in res_text.stdout
assert "grok" in res_text.stdout

# Missing DB fails cleanly with non-zero exit code
missing = subprocess.run(
    [script, "--db", os.path.join(home, "does-not-exist.sqlite")],
    capture_output=True,
    text=True,
)
assert missing.returncode != 0 and "not found" in missing.stderr.lower(), (missing.returncode, missing.stderr)
PY
  finish_test "agent-telemetry CLI reports exact fixture counts with zero SQLite mutation"
}

# All native CLI checks use a disposable home and explicit config/state roots.
new_home
require_command skillshare
require_command node
require_command npm
require_supported_skillshare
# shellcheck source=../lib/skillshare-deps.sh
source "$TEST_ROOT/install/lib/skillshare-deps.sh"
ensure_skillshare_node_dependencies "$TEST_ROOT" "$TEST_SUITE_ROOT/dependencies" >/dev/null
rm -rf "$HOME"

new_home; test_platform_detection
new_home; test_package_dispatch_without_package_manager
new_home; test_homebrew_formulae_are_shared
new_home; test_retired_linux_release_installs
new_home; test_apt_missing_required_package_fails
new_home; test_idempotent_links
new_home; test_dangling_link
new_home; test_dotfile_install
new_home; test_skillshare_bootstrap_dependencies_and_invocation
new_home; test_skillshare_bootstrap_dependency_failure
new_home; test_skillshare_bootstrap_command_failure
new_home; test_skillshare_bootstrap_preflight
new_home; test_skillshare_bootstrap_missing_tools
new_home; test_repository_path_with_spaces
new_home; test_ai_config_directories_preserve_provider_data
new_home; test_legacy_ai_symlink_is_reversed
new_home; test_private_directories_replace_files_safely
new_home; test_existing_git_checkout_is_idempotent
new_home; test_cleanup_known_legacy_state
new_home; test_cleanup_archives_ambiguous_state
new_home; test_cleanup_archives_uncertain_spf13_state
new_home; test_cleanup_preserves_vim_when_brew_query_fails
new_home; test_login_shell_reconciliation
new_home; test_agent_zsh_env_and_startup_safety
new_home; test_timeout_kill_grace_terminates_descendants
new_home; test_harness_env_reconciliation_and_links_only
new_home; test_agent_telemetry_readonly_fixture

printf '1..%d\n' "$TESTS_RUN"

new_home
suite_status=0
bash "$TEST_ROOT/ai/hooks/test_pre_tool_guard.sh" || suite_status=1
bash "$TEST_ROOT/install/tests/skillshare-phase1.sh" || suite_status=1
for suite in home-guard runtime sync plugin; do
  suite_files=("$TEST_ROOT/install/tests/skillshare-$suite"*.test.js)
  if [[ ! -f "${suite_files[0]}" ]]; then
    printf 'not ok - required Skillshare %s tests are missing\n' "$suite" >&2
    suite_status=1
    continue
  fi
  SKILLSHARE_TEST_DEPS="$TEST_SUITE_ROOT/dependencies" node --test "${suite_files[@]}" || suite_status=1
done
exit "$suite_status"
