#!/data/data/ai.antigem/files/usr/bin/env bash
# Ensure the colab-relay watchdog is running; start it if dead/missing.
# watchdog.sh itself supervises the agent (restart if down) and refreshes
# the preview URL at age >=20h. Invoked by the jarvis-relay-watchdog-guard
# automation every 30 minutes and manually after boots/crashes.
set -u
export PATH="$HOME/.local/bin:/data/user/0/ai.antigem/files/usr/bin:$PATH"
DIR="$HOME/colab-relay"
PIDFILE="$DIR/watchdog.pid"
pid=""
if [ -f "$PIDFILE" ]; then
  pid="$(cat "$PIDFILE" 2>/dev/null || true)"
fi
case "${pid:-}" in
  ''|*[!0-9]*) pid="" ;;
esac
if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
  echo "watchdog alive pid=$pid"
  exit 0
fi
nohup bash "$DIR/watchdog.sh" >>"$DIR/watchdog.log" 2>&1 &
echo "watchdog started pid=$!"
exit 0
