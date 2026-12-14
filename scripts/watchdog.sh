#!/bin/sh
# Run every 5 minutes. Alerts if the collector stopped; on Termux, restarts it.
. "$(dirname "$0")/common.sh"
if [ -n "${PREFIX:-}" ] && echo "$PREFIX" | grep -q com.termux; then
  RESTART="sh $DBO_HOME/scripts/run-collector.sh"
  exec "$PY" -m observatory.watchdog --data "$DBO_DATA_DIR" --restart "$RESTART" >> "$DBO_DATA_DIR/logs/watchdog.log" 2>&1
fi
exec "$PY" -m observatory.watchdog --data "$DBO_DATA_DIR" >> "$DBO_DATA_DIR/logs/watchdog.log" 2>&1
