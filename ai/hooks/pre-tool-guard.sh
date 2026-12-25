#!/bin/sh
""":"
_is_agy=0
_prev=""
for _a in "$@"; do
  case "$_a" in
    --harness=[aA][nN][tT][iI][gG][rR][aA][vV][iI][tT][yY])
      _is_agy=1
      ;;
    [aA][nN][tT][iI][gG][rR][aA][vV][iI][tT][yY])
      if [ "$_prev" = "--harness" ]; then
        _is_agy=1
      fi
      ;;
  esac
  _prev="$_a"
done

_agy_deny() {
  printf '{"decision":"deny","reason":"%s"}\n' "$1"
  exit 0
}

_td=""
_to=""
_cat=""
_rm=""
_child_pid=""
_deadline=7
case "${PRE_TOOL_GUARD_DEADLINE_SEC:-}" in
  [1-7]) _deadline="$PRE_TOOL_GUARD_DEADLINE_SEC" ;;
esac

_agy_interrupt() {
  if [ -n "$_child_pid" ]; then
    kill -TERM "$_child_pid" 2>/dev/null || true
    kill -KILL -- "-$_child_pid" 2>/dev/null || true
  fi
  _agy_deny "pre-tool-guard: interrupted; blocking command fail-closed."
}

if [ "$_is_agy" -eq 1 ]; then
  trap '_agy_interrupt' HUP INT TERM
  _mktemp=""
  for _c in mktemp /usr/bin/mktemp /bin/mktemp; do
    if command -v "$_c" >/dev/null 2>&1; then _mktemp="$_c"; break; fi
    if [ -x "$_c" ]; then _mktemp="$_c"; break; fi
  done
  for _c in cat /bin/cat /usr/bin/cat; do
    if command -v "$_c" >/dev/null 2>&1; then _cat="$_c"; break; fi
    if [ -x "$_c" ]; then _cat="$_c"; break; fi
  done
  for _c in rm /bin/rm /usr/bin/rm; do
    if command -v "$_c" >/dev/null 2>&1; then _rm="$_c"; break; fi
    if [ -x "$_c" ]; then _rm="$_c"; break; fi
  done
  if [ -z "${PRE_TOOL_GUARD_NO_TIMEOUT_SUPERVISOR:-}" ]; then
    for _c in timeout /opt/homebrew/bin/timeout /usr/local/bin/timeout /usr/bin/timeout gtimeout /opt/homebrew/bin/gtimeout; do
      if command -v "$_c" >/dev/null 2>&1; then _to="$_c"; break; fi
      if [ -x "$_c" ]; then _to="$_c"; break; fi
    done
  fi
  if [ -z "$_mktemp" ] || [ -z "$_cat" ] || [ -z "$_rm" ]; then
    _agy_deny "pre-tool-guard: required shell utilities unavailable; blocking command fail-closed."
  fi
  if [ -z "$_to" ]; then
    _agy_deny "pre-tool-guard: timeout supervisor unavailable; blocking command fail-closed."
  fi
  _td=$("$_mktemp" -d "${TMPDIR:-/tmp}/pre-tool-guard.XXXXXX" 2>/dev/null) || _agy_deny "pre-tool-guard: could not allocate scratch buffer; blocking command fail-closed."
  trap '[ -n "$_td" ] && "$_rm" -rf "$_td"' EXIT

  # Supervise stdin buffering and all Python attempts under ONE monotonic hard-kill timeout
  # in a backgrounded job (duplicating stdin via fd 3 so POSIX `&` does not replace stdin with
  # /dev/null) so `wait` remains immediately interruptible by HUP/INT/TERM.
  command exec 3<&0 2>/dev/null || _agy_deny "pre-tool-guard: failed reading hook input; blocking command fail-closed."
  PRE_TOOL_GUARD_TD="$_td" PRE_TOOL_GUARD_CAT="$_cat" "$_to" -s KILL "$_deadline" /bin/sh -c '
    _script="$1"
    shift
    ("$PRE_TOOL_GUARD_CAT" >"$PRE_TOOL_GUARD_TD/in") 2>/dev/null || exit 3
    if command -v python3 >/dev/null 2>&1; then
      (python3 "$_script" "$@" <"$PRE_TOOL_GUARD_TD/in" >"$PRE_TOOL_GUARD_TD/out") 2>/dev/null && exit 0
    fi
    if [ -z "${PRE_TOOL_GUARD_NO_PYTHON_FALLBACK:-}" ]; then
      for _py in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
        if [ -x "$_py" ]; then
          ("$_py" "$_script" "$@" <"$PRE_TOOL_GUARD_TD/in" >"$PRE_TOOL_GUARD_TD/out") 2>/dev/null && exit 0
        fi
      done
    fi
    exit 4
  ' _ "$0" "$@" <&3 >/dev/null 2>&1 &
  _child_pid=$!
  exec 3<&-
  wait "$_child_pid"
  _rc=$?
  _child_pid=""
  if [ "$_rc" -eq 0 ]; then
    trap '' HUP INT TERM
    "$_cat" "$_td/out" || _agy_deny "pre-tool-guard: failed to emit hook output; blocking command fail-closed."
    exit 0
  fi
  if [ "$_rc" -eq 124 ] || [ "$_rc" -eq 137 ]; then
    _agy_deny "pre-tool-guard: inspection exceeded hard deadline; blocking command fail-closed."
  fi
  if [ "$_rc" -eq 3 ]; then
    _agy_deny "pre-tool-guard: failed reading hook input; blocking command fail-closed."
  fi
  _agy_deny "pre-tool-guard: python3 unavailable or failed to start; blocking command fail-closed."
fi

if command -v python3 >/dev/null 2>&1; then
  exec python3 "$0" "$@"
fi
if [ -z "${PRE_TOOL_GUARD_NO_PYTHON_FALLBACK:-}" ]; then
  for _py in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    if [ -x "$_py" ]; then
      exec "$_py" "$0" "$@"
    fi
  done
fi
printf 'pre-tool-guard: python3 not found; blocking command fail-closed.\n' >&2
exit 2
"""
import os
import sys

_hook_dir = os.path.dirname(os.path.realpath(__file__))
if _hook_dir not in sys.path:
    sys.path.insert(0, _hook_dir)

import guard_core

if __name__ == "__main__":
    guard_core.run_main()
