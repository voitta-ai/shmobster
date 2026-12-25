#!/usr/bin/env bash
# Manage the Shmobster launchd service (macOS).
# Usage: deploy/service.sh {install|update|restart|status|logs|secrets|uninstall}
#
# First time:
#   cp deploy/ai.shmobster.plist.sample deploy/ai.shmobster.plist
#   # edit deploy/ai.shmobster.plist -- replace /Users/CHANGE_ME/path/to/shmobster
#   deploy/service.sh install
#
# install  -- copy your (gitignored) deploy/ai.shmobster.plist into
#             ~/Library/LaunchAgents and start it.
# update   -- re-copy the plist (after editing it) and restart.
# restart  -- restart the service (use after `git pull` to load new code).
# status   -- pid / state.
# logs     -- tail the error log.
# secrets  -- ask, with hidden input, for every ${VAR} the two config files
#             reference that launchd does not have yet, and give it to launchd
#             (launchctl setenv). Values are never echoed. Lasts until logout
#             or reboot: see docs/NEW-MACHINE.md for making it permanent.
# uninstall-- stop and remove.
set -euo pipefail

LABEL="ai.shmobster.agent"

# bootout returns before teardown finishes (#92): an immediate bootstrap can
# fail "Bootstrap failed: 5: Input/output error" and leave the service DOWN --
# observed live more than once, including during a release deploy. So: wait
# for the old instance to actually leave the domain, then retry the bootstrap
# a few times instead of trusting the first attempt.
wait_gone() {
  for _i in $(seq 1 20); do
    launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || return 0
    sleep 0.5
  done
  echo "warning: $LABEL still loaded after bootout; trying bootstrap anyway" >&2
}

bootstrap_retry() {
  # Keep each attempt's stderr: the retries exist for the transient I/O race,
  # but a malformed plist or a domain problem fails all three the same way,
  # and the one thing recovery needs then is launchctl's actual words.
  local _err=""
  for _i in 1 2 3; do
    if _err=$(launchctl bootstrap "$DOMAIN" "$DST" 2>&1); then
      return 0
    fi
    echo "bootstrap attempt $_i failed: $_err" >&2
    sleep 2
  done
  echo "bootstrap failed three times; service is NOT running. Last error above. Retry with:" >&2
  echo "  launchctl bootstrap $DOMAIN $DST" >&2
  exit 1
}
REPO="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$REPO/deploy/ai.shmobster.plist"
DST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

need_src() {
  [ -f "$SRC" ] || {
    echo "missing $SRC"
    echo "  cp deploy/ai.shmobster.plist.sample deploy/ai.shmobster.plist"
    echo "  then edit it (replace /Users/CHANGE_ME/path/to/shmobster)"
    exit 1
  }
}

case "${1:-}" in
  install)
    need_src
    mkdir -p "$REPO/logs" "$HOME/Library/LaunchAgents"
    cp "$SRC" "$DST"
    launchctl bootstrap "$DOMAIN" "$DST"
    echo "installed + started $LABEL"
    ;;
  update)
    # Full reload, not kickstart: kickstart -k restarts the running process but
    # reuses the service definition already loaded in the domain, so a freshly
    # copied plist (new EnvironmentVariables / KeepAlive / paths) is NOT re-read.
    # bootout + bootstrap actually reloads the file. (#56)
    need_src
    cp "$SRC" "$DST"
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    wait_gone
    bootstrap_retry
    echo "re-copied plist + reloaded $LABEL"
    ;;
  restart)
    launchctl kickstart -k "$DOMAIN/$LABEL"
    echo "restarted $LABEL"
    ;;
  status)
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E "state =|pid =" || echo "$LABEL not loaded"
    ;;
  logs)
    tail -n 50 -f "$REPO/logs/shmobster.err.log"
    ;;
  secrets)
    # The names come from the configs themselves, so this asks for exactly
    # what startup will look for. launchctl getenv exits 0 for an unset name,
    # so presence is the length of its output, not its exit code.
    # Tracing would print every value below, the ones already set included.
    set +x
    [ -r "$REPO/shmobster-config.json" ] || { echo "cannot read $REPO/shmobster-config.json"; exit 1; }
    # The policy file is optional: scan it only when it is there.
    _files=("$REPO/shmobster-config.json")
    [ -e "$REPO/shmobster-policies.json" ] && _files+=("$REPO/shmobster-policies.json")
    # grep exits 1 for no match, which is fine, and 2 for a file it could not
    # read, which would leave that file's names unasked.
    _refs=$(grep -ohE '\$\{[A-Za-z_][A-Za-z0-9_]*\}' "${_files[@]}") || {
      [ $? -eq 1 ] || { echo "could not read ${_files[*]}"; exit 1; }
    }
    _names=$(printf '%s\n' "$_refs" | tr -d '${}' | sort -u)
    [ -n "$_names" ] || { echo "no \${VAR} references found in ${_files[*]}"; exit 1; }
    _set=0
    for _n in $_names; do
      if [ -n "$(launchctl getenv "$_n")" ]; then
        echo "$_n: already set for launchd"
        continue
      fi
      printf '%s (input hidden, empty to skip): ' "$_n"
      IFS= read -rs _v </dev/tty || _v=""
      echo
      if [ -z "$_v" ]; then
        echo "$_n: skipped -- startup stops while it is unset, unless you remove what references it"
        continue
      fi
      launchctl setenv "$_n" "$_v"
      echo "$_n: set (${#_v} characters)"
      _set=$((_set + 1))
      _v=""
    done
    # restart (kickstart) keeps the environment launchd gave the service when
    # it was bootstrapped, so a value set now reaches it only through a reload.
    if [ "$_set" -gt 0 ]; then
      if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
        echo "now run: $0 update   (restart would keep the old environment)"
      else
        echo "now run: $0 install"
      fi
    fi
    ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$DST"
    echo "uninstalled $LABEL"
    ;;
  *)
    echo "usage: $0 {install|update|restart|status|logs|secrets|uninstall}"
    exit 1
    ;;
esac
