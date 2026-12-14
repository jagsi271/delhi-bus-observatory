#!/bin/sh
# Stops the collector cleanly (it finishes the current poll first).
. "$(dirname "$0")/common.sh"
PIDFILE="$DBO_DATA_DIR/state/collector.pid"
if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  kill "$(cat "$PIDFILE")" && echo "Collector stopped."
else
  echo "Collector is not running."
fi
rm -f "$PIDFILE"
