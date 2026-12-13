#!/usr/bin/env bash
# Phone-side dead-man guard v2 for the Daytona Jarvis control plane.
# Singleton via flock (~/jarvis-phone/jarvis-guard.lock); a second instance
# logs and exits 0 without disturbing the holder.
# check() = heartbeat fresh AND watchdog daemon probe RUNNING.
#   probe is via jarvis-cloud exec reading the watchdog pidfile on
#   jarvis-host and verifying pid identity: kill -0 AND
#   tr '\0' ' ' </proc/$pid/cmdline | grep -q jarvis-ctl
#   (never a bare kill-0 or a process-name search).
# Heal order:
#   1) jarvis-cloud keepalive (starts jarvis-host if stopped + watchdog tick)
#   2) probe; restart the watchdog daemon if NOTRUNNING or unknown
#   3) poll check() up to GUARD_POLLS times
# Exit 0 = heartbeat fresh + daemon running (possibly after heal); 1 = still bad.
# Env overrides (testing): JARVIS_CLOUD_BIN, GUARD_SETTLE_SEC (5), GUARD_POLL_SEC (10), GUARD_POLLS (6)
set -u
JC="${JARVIS_CLOUD_BIN:-jarvis-cloud}"
LOG="$HOME/jarvis-phone/jarvis-guard.log"
LOCK="$HOME/jarvis-phone/jarvis-guard.lock"
SETTLE="${GUARD_SETTLE_SEC:-5}"
POLL="${GUARD_POLL_SEC:-10}"
POLLS="${GUARD_POLLS:-6}"
mkdir -p "$(dirname "$LOG")"
ts() { date +%Y-%m-%dT%H:%M:%SZ; }
log() { echo "$(ts) $*" >>"$LOG"; }

# --- flock singleton (non-blocking) ---
if command -v flock >/dev/null 2>&1; then
  exec 9>"$LOCK"
  if ! flock -n 9; then
    log "another jarvis-guard instance holds the flock; exiting 0"
    exit 0
  fi
fi

probe() {
  local out
  out=$("$JC" exec sh -c "PID=\$(cat \"\$HOME/jarvis/state/watchdog.pid\" 2>/dev/null); if [ -n \"\$PID\" ] && kill -0 \"\$PID\" 2>/dev/null && tr '\0' ' ' < \"/proc/\$PID/cmdline\" 2>/dev/null | grep -q jarvis-ctl; then echo RUNNING; else echo NOTRUNNING; fi" 2>/dev/null | grep -Eo 'NOTRUNNING|RUNNING' | head -1)
  printf %s "${out:-unknown}"
}

check() {
  timeout 120 "$JC" heartbeat --check >/dev/null 2>&1 || return 1
  [ "$(probe)" = "RUNNING" ]
}

if check; then
  log "heartbeat OK and watchdog RUNNING"
  exit 0
fi
log "check FAILED (heartbeat stale/unreachable or watchdog not running) -> keepalive heal attempt"
timeout 180 "$JC" keepalive >>"$LOG" 2>&1 || true
sleep "$SETTLE"
if check; then
  log "recovered after keepalive"
  exit 0
fi
WD=$(probe)
log "watchdog state on jarvis-host: ${WD:-unknown}"
if [ "$WD" != "RUNNING" ]; then
  "$JC" exec sh -c 'nohup $HOME/jarvis/bin/jarvis-ctl watchdog --daemon >> $HOME/jarvis/logs/watchdog.log 2>&1 & sleep 2; echo WD_STARTED' >>"$LOG" 2>&1 || true
  log "watchdog restart issued (probe was ${WD:-unknown})"
fi
i=0
while [ "$i" -lt "$POLLS" ]; do
  if check; then
    log "recovered after watchdog heal (poll $i)"
    exit 0
  fi
  i=$((i + 1))
  sleep "$POLL"
done
log "STILL BAD after heal attempts (heartbeat/watchdog)"
exit 1
