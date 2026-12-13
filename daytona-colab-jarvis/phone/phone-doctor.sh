#!/usr/bin/env bash
# phone-doctor.sh - phone prerequisite checks (report-only, one auto-fix).
# Checks:
#   1) root: su id reports uid=0
#   2) shizuku: shizuku_server process running (pidof, ps fallback)
#   3) deviceidle whitelist contains ai.antigem
#   4) accessibility: enabled-list setting contains the AntiGem component
#      AND dumpsys shows the "AntiGem Android Automation" service bound.
#   5) relay agent drift (WARN-only): deployed ~/colab-relay/phone_relay.py
#      sha256 vs the repo copy relay/phone_relay.py; mismatch/missing warns.
# Auto-fix ONLY the accessibility setting when it is missing/incomplete:
# appends the component preserving any existing entries, sets
# accessibility_enabled=1, then re-verifies the setting by exact-member
# match. The bound check greps the component string (or the AntiGem
# service label) in dumpsys output and is report-only: a bound-miss right
# after a fix this run is a deferred
# WARN (the service may need a moment to bind), not a failure.
# Singleton via flock -n (~/jarvis-phone/phone-doctor.lock); a second
# instance logs and skips with exit 0. Log rotates to .1 at 1MB.
# Log: ~/jarvis-phone/phone-doctor.log
# Exit: number of unfixed failures (0 = all pass).
# Env overrides (testing): SU_BIN (default absolute su on this device),
# REPO_RELAY_FILE / DEPLOYED_RELAY_FILE (relay drift check paths).
set -u
LOG="$HOME/jarvis-phone/phone-doctor.log"
COMPONENT="ai.antigem/ai.antigem.data.automation.AutomationAccessibilityService"
mkdir -p "$(dirname "$LOG")"
ts() { date +%Y-%m-%dT%H:%M:%SZ; }
log() {
  local line size
  line="$(ts) $*"
  echo "$line"
  if [ -f "$LOG" ]; then
    size="$(wc -c <"$LOG" 2>/dev/null | tr -d ' ')"
    case "$size" in
      ''|*[!0-9]*) size=0 ;;
    esac
    if [ "$size" -gt 1000000 ]; then
      mv -f "$LOG" "$LOG.1" 2>/dev/null || true
    fi
  fi
  echo "$line" >>"$LOG"
}

# --- flock singleton (non-blocking; skip-with-log if held) ---
LOCK="$HOME/jarvis-phone/phone-doctor.lock"
if command -v flock >/dev/null 2>&1; then
  exec 9>"$LOCK"
  if ! flock -n 9; then
    log "another phone-doctor instance holds the flock; skipping"
    exit 0
  fi
fi

SU="${SU_BIN:-/data/user/0/ai.antigem/files/usr/bin/su}"
if [ ! -x "$SU" ]; then
  if [ -x /data/data/com.termux/files/usr/bin/su ]; then
    SU="/data/data/com.termux/files/usr/bin/su"
  elif command -v su >/dev/null 2>&1; then
    SU="$(command -v su)"
  else
    SU=""
  fi
fi

run_su() {
  if [ -n "$SU" ] && [ -x "$SU" ]; then
    "$SU" -c "$1" 2>/dev/null
  else
    return 1
  fi
}

# Exact-member match: the enabled-services value is a delimited list
# (':' on Android, ',' tolerated); a substring/prefix match must not pass.
setting_contains_component() {
  local val="$1" member
  local -a members
  IFS=':,' read -ra members <<<"$val"
  for member in "${members[@]}"; do
    member="$(printf %s "$member" | tr -d ' \r\t')"
    if [ "$member" = "$COMPONENT" ]; then
      return 0
    fi
  done
  return 1
}

failures=0
FIXED_THIS_RUN=0

# 1) root
ROOT_OK=0
ROOT_OUT="$(run_su id)"
if printf %s "$ROOT_OUT" | grep -q 'uid=0'; then
  ROOT_OK=1
  log "PASS root: su id = $ROOT_OUT"
else
  log "FAIL root: su id did not report uid=0 (got: ${ROOT_OUT:-empty}; su=$SU)"
  failures=$((failures + 1))
fi

# 2) shizuku running (pidof shizuku_server, ps fallback)
SHIZUKU_OUT="$(run_su 'pidof shizuku_server')"
if [ -z "$SHIZUKU_OUT" ]; then
  SHIZUKU_OUT="$(pidof shizuku_server 2>/dev/null || true)"
fi
if [ -z "$SHIZUKU_OUT" ]; then
  SHIZUKU_OUT="$(run_su 'ps -A 2>/dev/null || ps' | grep shizuku_server || true)"
fi
if [ -z "$SHIZUKU_OUT" ]; then
  SHIZUKU_OUT="$(ps -A 2>/dev/null || ps 2>/dev/null || true)" 
  SHIZUKU_OUT="$(printf %s "$SHIZUKU_OUT" | grep shizuku_server || true)"
fi
if [ -n "$SHIZUKU_OUT" ]; then
  log "PASS shizuku: running ($SHIZUKU_OUT)"
elif [ "$ROOT_OK" = "1" ]; then
  # Root supersedes Shizuku for automation on this device (android
  # automation is root-configured); absence is degraded, not a failure.
  log "WARN shizuku: shizuku_server process not found (pidof/ps); root available, continuing"
else
  log "FAIL shizuku: shizuku_server process not found (pidof/ps) and no root"
  failures=$((failures + 1))
fi

# 3) deviceidle whitelist contains ai.antigem
if run_su 'dumpsys deviceidle whitelist' | grep -q ',ai.antigem,'; then
  log "PASS whitelist: deviceidle whitelist contains ,ai.antigem,"
else
  log "FAIL whitelist: deviceidle whitelist does not contain ,ai.antigem,"
  failures=$((failures + 1))
fi

# 4) accessibility setting + bound service (fix setting only)
SETTING_VAL="$(run_su 'settings get secure enabled_accessibility_services' | tr -d '\r\n')"
ENABLED_VAL="$(run_su 'settings get secure accessibility_enabled' | tr -d '\r\n')"
if setting_contains_component "$SETTING_VAL"; then SETTING_OK=1; else SETTING_OK=0; fi
if [ "$SETTING_OK" -ne 1 ] || [ "$ENABLED_VAL" != "1" ]; then
  FIXED_THIS_RUN=1
  log "accessibility setting missing/incomplete (component present=$SETTING_OK enabled=$ENABLED_VAL) -> fixing setting only"
  if [ -z "$SETTING_VAL" ] || [ "$SETTING_VAL" = "null" ]; then
    NEW_VAL="$COMPONENT"
  elif setting_contains_component "$SETTING_VAL"; then
    NEW_VAL="$SETTING_VAL"
  else
    NEW_VAL="$SETTING_VAL:$COMPONENT"
  fi
  run_su "settings put secure enabled_accessibility_services '$NEW_VAL'" >/dev/null || true
  run_su 'settings put secure accessibility_enabled 1' >/dev/null || true
  SETTING_VAL="$(run_su 'settings get secure enabled_accessibility_services' | tr -d '\r\n')"
  ENABLED_VAL="$(run_su 'settings get secure accessibility_enabled' | tr -d '\r\n')"
  if setting_contains_component "$SETTING_VAL"; then SETTING_OK=1; else SETTING_OK=0; fi
  log "accessibility setting after fix: component present=$SETTING_OK enabled=$ENABLED_VAL value=$SETTING_VAL"
fi

BOUND_OK=0
DUMPSYS_OUT="$(run_su 'dumpsys accessibility')"
if printf %s "$DUMPSYS_OUT" | grep -Fq "$COMPONENT" || printf %s "$DUMPSYS_OUT" | grep -q 'AntiGem Android Automation'; then
  BOUND_OK=1
fi
if [ "$SETTING_OK" -eq 1 ] && [ "$ENABLED_VAL" = "1" ] && [ "$BOUND_OK" -eq 1 ]; then
  log "PASS accessibility: setting contains $COMPONENT and component is bound (dumpsys)"
elif [ "$SETTING_OK" -eq 1 ] && [ "$ENABLED_VAL" = "1" ] && [ "$BOUND_OK" -ne 1 ] && [ "$FIXED_THIS_RUN" -eq 1 ]; then
  log "WARN accessibility: setting fixed this run but service not bound yet (deferred); bound check deferred until the service binds"
else
  log "FAIL accessibility: setting_ok=$SETTING_OK enabled=$ENABLED_VAL bound=$BOUND_OK (expected exact component member in setting + component bound in dumpsys)"
  failures=$((failures + 1))
fi

# 5) relay agent drift: deployed agent vs repo copy (WARN-only, never a failure)
REPO_RELAY="${REPO_RELAY_FILE:-$HOME/projects/ARTEX/daytona-colab-jarvis/relay/phone_relay.py}"
DEPLOYED_RELAY="${DEPLOYED_RELAY_FILE:-$HOME/colab-relay/phone_relay.py}"
relay_hash12() { sha256sum "$1" 2>/dev/null | cut -c1-12; }
if [ -f "$DEPLOYED_RELAY" ] && [ -f "$REPO_RELAY" ]; then
  _dh="$(relay_hash12 "$DEPLOYED_RELAY")"; _rh="$(relay_hash12 "$REPO_RELAY")"
  if [ -n "$_dh" ] && [ "$_dh" = "$_rh" ]; then
    log "PASS relay: deployed phone_relay.py matches repo copy (sha256:$_dh)"
  else
    log "WARN relay: deployed phone_relay.py differs from repo copy (deployed=$_dh repo=$_rh); redeploy from relay/phone_relay.py if unintended"
  fi
elif [ -f "$DEPLOYED_RELAY" ]; then
  log "WARN relay: repo phone_relay.py not found at $REPO_RELAY (drift check skipped)"
else
  log "WARN relay: deployed phone_relay.py not found at $DEPLOYED_RELAY (tunnel agent not installed); repo copy: $REPO_RELAY"
fi

log "phone-doctor done: unfixed_failures=$failures"
exit "$failures"
