#!/bin/sh
# Sends one test alert through every channel you set up.
. "$(dirname "$0")/common.sh"
"$PY" -m observatory.alerts "Test alert: if you can read this, alerts work."
