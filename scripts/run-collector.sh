#!/bin/sh
# Starts the collector unless it is already running. Safe to run again.
. "$(dirname "$0")/common.sh"
PIDFILE="$DBO_DATA_DIR/state/collector.pid"
if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "Collector already running (pid $(cat "$PIDFILE"))."
  exit 0
fi
if [ "${1:-}" = "--foreground" ]; then
  # used by systemd on a Linux VM
  echo $$ > "$PIDFILE"
  exec "$PY" -m observatory.collector --data "$DBO_DATA_DIR" >> "$DBO_DATA_DIR/logs/collector.log" 2>&1
fi
nohup "$PY" -m observatory.collector --data "$DBO_DATA_DIR" >> "$DBO_DATA_DIR/logs/collector.log" 2>&1 &
echo $! > "$PIDFILE"
echo "Collector started (pid $!). Log: $DBO_DATA_DIR/logs/collector.log"
