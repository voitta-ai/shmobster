#!/bin/bash
# Out-of-process liveness check (#66 follow-up). Restarts the shmobster service
# when its heartbeat file goes stale -- which catches a whole-interpreter freeze
# the in-process watchdog cannot, because that watchdog is itself a Python thread
# that freezes with everything else (seen live 2026-10-03: 46 minutes deaf, the
# watchdog neither firing nor logging).
#
# Run it from launchd on a short interval (see ai.shmobster.healthcheck.plist.sample).
# It reads the SAME heartbeat path the agent writes (config agent.heartbeat_path,
# default $TMPDIR/shmobster-heartbeat); pass the path as $1 to override.
#
# Deliberately dumb: file mtime vs a staleness window. No parsing, no network.
#
# A machine that has just woken has an old heartbeat and a healthy agent (#676):
# the agent stamps the file every 15s and did not run either. So a stale file is
# read again after a wait, and what counts then is whether it changed, not its
# age, because the machine can fall asleep during the wait too.
set -u

HEARTBEAT="${1:-${TMPDIR:-/tmp}/shmobster-heartbeat}"
STALE_SEC="${SHMOBSTER_HEARTBEAT_STALE_SEC:-180}"
RECHECK_SEC=45
SERVICE_SH="$(cd "$(dirname "$0")" && pwd)/service.sh"

now=$(date +%s)

if [ ! -f "$HEARTBEAT" ]; then
  # No heartbeat yet: the agent may be mid-boot. Do nothing rather than fight a
  # restart loop with the supervisor; the next tick will see it.
  echo "health-check: no heartbeat at $HEARTBEAT yet; skipping"
  exit 0
fi

# GNU first: GNU `stat -f` is --file-system, so `stat -f %m` prints the file
# system report on stdout before failing on "%m", and that text would land in
# $mtime. BSD `stat -c` fails with nothing on stdout, so this order is clean.
stamped() { stat -c %Y "$HEARTBEAT" 2>/dev/null || stat -f %m "$HEARTBEAT" 2>/dev/null; }
mtime=$(stamped)
age=$(( now - mtime ))

if [ "$age" -gt "$STALE_SEC" ]; then
  sleep "$RECHECK_SEC"
  if [ "$(stamped)" != "$mtime" ]; then
    echo "health-check: heartbeat was ${age}s old and is being written again (the machine slept?); healthy"
    exit 0
  fi
  echo "health-check: heartbeat was ${age}s old (> ${STALE_SEC}s) and not written in the next ${RECHECK_SEC}s -- the interpreter looks frozen; restarting"
  "$SERVICE_SH" restart
else
  echo "health-check: heartbeat ${age}s old, healthy"
fi
