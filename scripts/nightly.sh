#!/bin/sh
# Run once a night (02:30 IST): summary, Drive upload, 14-day clean-up.
# From phase 2 on it also runs the nightly processing.
. "$(dirname "$0")/common.sh"
{
  echo "=== nightly $(date) ==="
  "$PY" -m observatory.nightly --data "$DBO_DATA_DIR" "$@"
} >> "$DBO_DATA_DIR/logs/nightly.log" 2>&1
