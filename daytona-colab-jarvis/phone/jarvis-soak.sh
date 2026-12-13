#!/usr/bin/env bash
# jarvis-soak.sh - hourly synthetic end-to-end soak (dispatch jobs/soak.py).
# Intended caller: the 5m jarvis-guard automation (or an hourly automation);
# throttles itself to one attempt per JARVIS_SOAK_INTERVAL_SEC (default 3600)
# via a stamp file, so frequent guard ticks only dispatch hourly. The stamp
# updates on attempt (success OR failure) to keep the hourly cadence; the
# outcome is appended to the soak log either way. Deployed copies live in
# ~/jarvis-phone/ alongside the other guard scripts.
# Env overrides (testing): JARVIS_CLOUD_BIN, SOAK_SCRIPT, JARVIS_SOAK_STAMP,
# JARVIS_SOAK_LOG, JARVIS_SOAK_INTERVAL_SEC, JARVIS_REPO_DIR.
set -u
export PATH="$HOME/.local/bin:/data/user/0/ai.antigem/files/usr/bin:$PATH"
REPO_DIR="${JARVIS_REPO_DIR:-$HOME/projects/ARTEX/daytona-colab-jarvis}"
SOAK_SCRIPT="${SOAK_SCRIPT:-$REPO_DIR/jobs/soak.py}"
STAMP_FILE="${JARVIS_SOAK_STAMP:-$HOME/jarvis-phone/soak-last-run.epoch}"
LOG="${JARVIS_SOAK_LOG:-$HOME/jarvis-phone/soak.log}"
INTERVAL="${JARVIS_SOAK_INTERVAL_SEC:-3600}"
CLOUD_BIN="${JARVIS_CLOUD_BIN:-jarvis-cloud}"
mkdir -p "$(dirname "$STAMP_FILE")" "$(dirname "$LOG")"
ts() { date +%Y-%m-%dT%H:%M:%SZ; }
log() {
  local line size
  line="$(ts) $*"
  echo "$line"
  if [ -f "$LOG" ]; then
    size="$(wc -c <"$LOG" 2>/dev/null | tr -d ' ')"
    case "$size" in ''|*[!0-9]*) size=0 ;; esac
    if [ "$size" -gt 1000000 ]; then mv -f "$LOG" "$LOG.1" 2>/dev/null || true; fi
  fi
  echo "$line" >>"$LOG"
}

LOCK="${STAMP_FILE}.lock"
if command -v flock >/dev/null 2>&1; then
  exec 9>"$LOCK"
  if ! flock -n 9; then
    log "soak: another instance holds the flock; skipping"
    exit 0
  fi
fi

now="$(date +%s)"
last=0
if [ -f "$STAMP_FILE" ]; then
  last="$(cat "$STAMP_FILE" 2>/dev/null || true)"
  case "$last" in ''|*[!0-9-]*) last=0 ;; esac
fi
if [ "$((now - last))" -lt "$INTERVAL" ]; then
  log "soak: skip (last run ${last}, interval ${INTERVAL}s)"
  exit 0
fi

job_id="soak-$now"
log "soak: dispatch $SOAK_SCRIPT as $job_id"
"$CLOUD_BIN" dispatch "$SOAK_SCRIPT" --workload cpu --job-id "$job_id" >>"$LOG" 2>&1
rc=$?
printf %s "$now" >"$STAMP_FILE"
if [ "$rc" -eq 0 ]; then
  log "soak: OK ($job_id)"
else
  log "soak: FAIL rc=$rc ($job_id); see dispatch output above in log"
fi
exit "$rc"
