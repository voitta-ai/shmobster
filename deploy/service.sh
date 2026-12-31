#!/usr/bin/env bash
# Manage the Shmobster launchd service (macOS).
# Usage: deploy/service.sh {install|update|upgrade|restart|status|logs|secrets|uninstall}
#
# First time:
#   cp deploy/ai.shmobster.plist.sample deploy/ai.shmobster.plist
#   # edit deploy/ai.shmobster.plist -- replace /Users/CHANGE_ME/path/to/shmobster
#   deploy/service.sh install
#
# install  -- copy your (gitignored) deploy/ai.shmobster.plist into
#             ~/Library/LaunchAgents and start it.
# update   -- re-copy the plist (after editing it) and restart.
# upgrade  -- take this checkout to the latest release (or `upgrade --master`),
#             install its locked dependencies, run selfcheck, and restart --
#             refusing while a card is open or a turn is running (#585).
#             `--force` restarts anyway and says what that costs.
# restart  -- restart the service, to load the code in this checkout (`upgrade`
#             restarts on its own).
# status   -- pid / state.
# logs     -- tail the error log.
# secrets  -- ask, with hidden input, for every ${VAR} the two config files
#             reference (the files SHMOBSTER_CONFIG and SHMOBSTER_POLICIES name,
#             or the defaults) that launchd does not have yet, and give it to launchd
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


PY="$REPO/.venv/bin/python"

# A variable as the running service has it: from the loaded job's own
# environment (launchctl print), which a later setenv or plist edit does not
# change. When the service is not loaded: its plist, else launchd's setenv.
svc_env() {
  local _v=""
  if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
    _v=$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null | sed -n "s/^[[:space:]]*$1 => //p" | head -1 || true)
  else
    [ -f "$DST" ] && _v=$(/usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:$1" "$DST" 2>/dev/null || true)
    [ -n "$_v" ] || _v=$(launchctl getenv "$1" 2>/dev/null || true)
  fi
  echo "$_v"
}

# A path the service resolves against its directory (the repo).
in_repo() {
  case "$1" in /*) echo "$1" ;; "") echo "" ;; *) echo "$REPO/$1" ;; esac
}

# The files the service uses: SHMOBSTER_STATE / SHMOBSTER_CONFIG, else defaults.
state_path() {
  local _p; _p=$(svc_env SHMOBSTER_STATE); in_repo "${_p:-shmobster-state.json}"
}
config_path() {
  local _p; _p=$(svc_env SHMOBSTER_CONFIG); in_repo "${_p:-shmobster-config.json}"
}

# One key of the service's config, by dotted path; empty when absent.
config_get() {
  "$PY" -c 'import json,sys
v = json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."):
    v = v.get(k) if isinstance(v, dict) else None
print(v if isinstance(v, str) else "")' "$(config_path)" "$1" 2>/dev/null || true
}

# Where the service logs: the config's logging.path, else launchd's stderr file.
log_path() {
  local _p=""
  _p=$(config_get logging.path)
  [ -n "$_p" ] || _p=$(/usr/libexec/PlistBuddy -c "Print :StandardErrorPath" "$DST" 2>/dev/null || true)
  case "$_p" in /*) echo "$_p" ;; "") echo "" ;; *) echo "$REPO/$_p" ;; esac
}

# One top-level field of the loaded job (launchctl print), e.g. pid; empty
# when the job is not loaded or has none.
job_field() {
  launchctl print "$DOMAIN/$LABEL" 2>/dev/null | sed -n "s/^	$1 = //p" | head -1 || true
}

# Open cards and running turns, from the process's own record (#585). Prints
# them; exit 1 when there is any, 2 when the record cannot be read.
busy() {
  (cd "$REPO" && "$PY" -m shmobster.busy "$(state_path)")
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
  upgrade)
    shift
    _force=0; _to=release
    for _a in "$@"; do
      case "$_a" in
        --force) _force=1 ;;
        --master) _to=master ;;
        *) echo "usage: $0 upgrade [--master] [--force]"; exit 1 ;;
      esac
    done
    [ -x "$PY" ] || { echo "no $PY: install first (README, New instance setup)"; exit 1; }
    cd "$REPO"
    # The loaded job must be this checkout's: run from another clone or a
    # worktree, the checks would read that copy while kickstart hits the live job.
    _wd=$(job_field "working directory")
    if [ -z "$_wd" ]; then
      echo "not upgrading: $LABEL is not loaded, so there is no service to upgrade here. Nothing was changed." >&2
      echo "Start it with $0 install (or update)." >&2
      exit 1
    fi
    if [ "$(cd "$_wd" 2>/dev/null && pwd -P)" != "$(pwd -P)" ]; then
      echo "not upgrading: the loaded $LABEL runs from another directory, not this checkout ($REPO)." >&2
      echo "Run the upgrade from the service's own checkout. Nothing was changed." >&2
      exit 1
    fi
    # 1. Nothing is touched while the service is busy.
    if ! _busy=$(busy); then
      echo "$_busy"
      if [ "$_force" -eq 0 ]; then
        echo "not upgrading: a restart now would cost the work above. Nothing was changed."
        echo "Answer or withdraw the cards and let the turns finish, then run: $0 upgrade"
        exit 1
      fi
    fi
    # 2. Fast-forward only, and never over local changes.
    if ! git diff --quiet || ! git diff --cached --quiet; then
      echo "not upgrading: this checkout has local changes (git status). Nothing was changed."
      exit 1
    fi
    git fetch -q --tags origin || {
      echo "not upgrading: could not fetch from origin. Nothing was changed (still at $(git rev-parse --short HEAD))." >&2
      exit 1; }
    if [ "$_to" = master ]; then
      _ref=origin/master
    else
      # Not `git tag | head -1`: head closes the pipe, git dies of SIGPIPE, and
      # pipefail with set -e ends the script here without a word (exit 141).
      _ref=$(git for-each-ref --count=1 --sort=-v:refname --format='%(refname:short)' 'refs/tags/v[0-9]*')
      [ -n "$_ref" ] || { echo "no release tag found on origin"; exit 1; }
    fi
    _before=$(git rev-parse HEAD)
    _log=$(log_path)
    _plist_changed=0
    if [ "$(git rev-parse "$_ref^{commit}")" = "$_before" ] || git merge-base --is-ancestor "$_ref" HEAD; then
      # At the target already: done only if the service runs this build. A
      # run that stopped after the fast-forward (a failed install) is finished.
      _build=$("$PY" -c 'import shmobster; print(shmobster.build())')
      _running=""
      [ -n "$_log" ] && [ -f "$_log" ] && _running=$(grep -o -- '-- shmobster [^ ]*' "$_log" 2>/dev/null | tail -1 | cut -d' ' -f3 || true)
      if [ "$_running" = "$_build" ] && [ -n "$(job_field pid)" ]; then
        echo "already at $_ref or newer, and the service runs it ($_build); nothing to do"
        exit 0
      fi
      echo "the checkout is at $_ref already, but the service runs ${_running:-a build I cannot read}: finishing the upgrade"
    else
      git diff --quiet "$_before" "$_ref" -- deploy/ai.shmobster.plist.sample || _plist_changed=1
      # Never over an ignored file the release starts tracking.
      git merge -q --ff-only --no-overwrite-ignore "$_ref" || {
        echo "not upgrading: $_ref is not a clean fast-forward of this checkout (git said why above). Nothing was changed."
        exit 1; }
      echo "checkout: $(git rev-parse --short "$_before") -> $(git rev-parse --short HEAD) ($_ref)"
    fi
    # 3. The locked dependencies, with what this venv has.
    _installed=1
    if "$PY" -m pip --version >/dev/null 2>&1; then
      "$PY" -m pip install -q --require-hashes -r requirements.txt || _installed=0
    elif command -v uv >/dev/null 2>&1; then
      uv pip install -q --python "$PY" -r requirements.txt || _installed=0
    else
      echo "the venv has no pip and uv is not on PATH." >&2
      _installed=0
    fi
    if [ "$_installed" -eq 0 ]; then
      echo "the dependencies were not installed: not restarting. The old process is still serving;" >&2
      echo "the checkout is now $_ref. To go back to where it was: git reset --keep $_before" >&2
      exit 1
    fi
    # 4. The yolt checkout this release pins (yolt_gate.YOLT_PIN) moves by hand:
    # it is the operator's clone, and a boot on the wrong tag refuses to serve.
    _pin=$(sed -n 's/^YOLT_PIN = "\(.*\)"$/\1/p' shmobster/yolt_gate.py)
    _cls=$(config_get exec.yolt_classifier)
    case "$_cls" in
      '${'*'}') _cls=$(svc_env "$(echo "$_cls" | sed 's/^\${\(.*\)}$/\1/')") ;;   # as the service expands it
    esac
    if [ -n "$_pin" ] && { [ -z "$_cls" ] || [ ! -e "$_cls" ]; }; then
      echo "cannot find the yolt classifier the service loads (exec.yolt_classifier in $(config_path)), so" >&2
      echo "its pin ($_pin) cannot be checked. Not restarting. The old process is still serving; the checkout is now $_ref." >&2
      exit 1
    fi
    if [ -n "$_pin" ]; then
      _cls=$(in_repo "$_cls")
      _ydir=$(git -C "$(dirname "$_cls")" rev-parse --show-toplevel 2>/dev/null || dirname "$_cls")
      _ytag=$(git -C "$_ydir" describe --tags --exact-match HEAD 2>/dev/null || true)
      if [ "$_ytag" != "$_pin" ]; then
        echo "voitta-yolt in $_ydir is at ${_ytag:-an untagged commit}; this release needs $_pin. Not restarting." >&2
        echo "The old process is still serving; the checkout is now $_ref. Move yolt, then run $0 restart:" >&2
        echo "  git -C $_ydir fetch --tags && git -C $_ydir checkout --detach $_pin" >&2
        exit 1
      fi
    fi
    # 5. Selfcheck before the restart; a failure leaves the old process serving.
    mkdir -p "$REPO/logs"
    if ! "$PY" selfcheck.py >/dev/null 2>"$REPO/logs/upgrade-selfcheck.err"; then
      echo "selfcheck failed (logs/upgrade-selfcheck.err): not restarting. The old process is still serving;" >&2
      echo "the checkout is now $_ref. To go back to where it was: git reset --keep $_before" >&2
      exit 1
    fi
    # 6. Busy again? The install took a while. Wait up to 10 minutes. Everything
    # the restart needs is worked out first, so that the last check is the step
    # just before it.
    _build=$("$PY" -c 'import shmobster; print(shmobster.build())')
    _off=0
    [ -n "$_log" ] && [ -f "$_log" ] && _off=$(wc -c < "$_log" | tr -d ' ')
    # An edited plist needs a reload, which kickstart does not do (#56), and its
    # environment is not the one checked above: that is `update`, by hand.
    if [ -f "$SRC" ] && ! cmp -s "$SRC" "$DST"; then
      echo "deploy/ai.shmobster.plist differs from the loaded one. Not restarting: the new code is installed," >&2
      echo "and the old process is still serving. Check the plist, then run $0 update once the service is idle." >&2
      exit 1
    fi
    for _i in $(seq 1 40); do
      _busy=$(busy) && break
      [ "$_force" -eq 1 ] && break
      [ "$_i" -eq 1 ] && { echo "$_busy"; echo "waiting up to 10 minutes for the above to finish..."; }
      sleep 15
    done
    if ! _busy=$(busy); then
      echo "$_busy"
      if [ "$_force" -eq 0 ]; then
        echo "not restarting: still busy. The new code is installed; run $0 restart once it is idle." >&2
        exit 1
      fi
      echo "--force: restarting anyway. The running turns above are killed; the open cards are re-issued" >&2
      echo "after the restart if they are younger than approval_reissue_max_age_sec, else they expire." >&2
    fi
    # 7. Restart, and wait for the new build's boot banner.
    launchctl kickstart -k "$DOMAIN/$LABEL" || {
      echo "kickstart failed (launchctl's words above). The checkout is at $_ref with the new code installed;" >&2
      echo "check $0 status, then run $0 restart." >&2
      exit 1; }
    if [ -z "$_log" ]; then
      echo "restarted; no log path found, so check the boot banner yourself for shmobster $_build"
    else
      _seen=0
      for _i in $(seq 1 60); do
        _size=$(wc -c < "$_log" 2>/dev/null | tr -d ' ' || echo 0)
        [ "${_size:-0}" -lt "$_off" ] && _off=0      # rotated
        if tail -c +"$((_off + 1))" "$_log" 2>/dev/null | grep -qF -- "-- shmobster $_build"; then
          _seen=1; break
        fi
        sleep 2
      done
      if [ "$_seen" -eq 1 ]; then
        echo "upgraded: the service booted shmobster $_build"
      else
        echo "restarted, but no boot banner for shmobster $_build within 2 minutes: check $_log" >&2
        exit 1
      fi
    fi
    if [ "$_plist_changed" -eq 1 ]; then
      echo "NOTE: deploy/ai.shmobster.plist.sample changed in this upgrade. Compare it with your" >&2
      echo "deploy/ai.shmobster.plist, carry the change over, then run: $0 update" >&2
    fi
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
    # The files startup reads: SHMOBSTER_CONFIG / SHMOBSTER_POLICIES from this
    # shell, else from the service, else the defaults. A relative path is the
    # checkout's, as the service resolves it.
    _p=${SHMOBSTER_CONFIG:-$(svc_env SHMOBSTER_CONFIG)}
    _cfg=$(in_repo "${_p:-shmobster-config.json}")
    _p=${SHMOBSTER_POLICIES:-$(svc_env SHMOBSTER_POLICIES)}
    _pol=$(in_repo "${_p:-shmobster-policies.json}")
    [ -r "$_cfg" ] || { echo "cannot read $_cfg"; exit 1; }
    # The policy file is optional: scan it only when it is there.
    _files=("$_cfg")
    [ -e "$_pol" ] && _files+=("$_pol")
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
    echo "usage: $0 {install|update|upgrade|restart|status|logs|secrets|uninstall}"
    exit 1
    ;;
esac
