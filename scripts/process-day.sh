#!/bin/sh
# Rebuilds one day's summary tables: sh scripts/process-day.sh 2026-12-20
. "$(dirname "$0")/common.sh"
[ -n "${1:-}" ] || { echo "Give the day, e.g. sh scripts/process-day.sh 2026-12-20"; exit 2; }
exec "$PY" -m observatory.process --data "$DBO_DATA_DIR" --day "$1" --gtfs "${DBO_GTFS:-}"
