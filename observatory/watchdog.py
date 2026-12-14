"""Check that the collector is alive. Run every 5 minutes (cron or timer).

Reads data/state/heartbeat.json, which the collector rewrites every minute.
If it is older than the limit, or its process is gone, sends a
'collector stopped' alert (at most once an hour) and, with --restart,
starts the collector again (for Termux; on a Linux VM systemd restarts it).
"""

import argparse
import json
import os
import subprocess
import sys
import time

from observatory import alerts


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.environ.get("DBO_DATA_DIR", "data"))
    ap.add_argument("--max-age", type=int, default=300,
                    help="seconds without a heartbeat before alerting")
    ap.add_argument("--restart", default=None,
                    help="command to start the collector again")
    args = ap.parse_args(argv)
    state = os.path.join(args.data, "state")
    os.makedirs(state, exist_ok=True)
    hb_path = os.path.join(state, "heartbeat.json")
    wd_path = os.path.join(state, "watchdog.json")
    try:
        with open(wd_path) as fh:
            wd = json.load(fh)
    except (OSError, ValueError):
        wd = {}
    now = time.time()
    problem = None
    try:
        with open(hb_path) as fh:
            hb = json.load(fh)
        age = now - hb.get("epoch", 0)
        if age > args.max_age:
            problem = "no heartbeat for %d min" % (age // 60)
        elif not pid_alive(hb.get("pid")):
            problem = "collector process has ended"
    except (OSError, ValueError):
        problem = "no heartbeat file yet"
    if problem is None:
        ping = os.environ.get("DBO_PING_URL", "").strip()
        if ping:
            # Optional outside check (for example healthchecks.io): if these
            # pings stop because the phone died, that service emails you.
            try:
                import urllib.request
                urllib.request.urlopen(ping, timeout=15).read()
            except Exception as e:
                print("ping failed: %s" % type(e).__name__)
        if wd.get("down_since"):
            alerts.send({}, "collector_back", "Bus collector is running again.")
        wd = {}
    else:
        wd.setdefault("down_since", now)
        if now - wd.get("last_alert", 0) >= 3600:
            alerts.send({}, "collector_stopped",
                        "Bus collector stopped: %s." % problem +
                        (" Restarting it now." if args.restart else ""))
            wd["last_alert"] = now
        if args.restart:
            subprocess.Popen(args.restart, shell=True,
                             start_new_session=True,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    with open(wd_path, "w") as fh:
        json.dump(wd, fh)
    print("watchdog: %s" % (problem or "ok"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
