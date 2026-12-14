#!/bin/sh
# One-screen health check: is it running, last polls, today's file size.
. "$(dirname "$0")/common.sh"
exec "$PY" -m observatory.status --data "$DBO_DATA_DIR"
