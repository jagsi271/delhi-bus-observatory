"""Print a short health report. Run: sh scripts/status.sh"""

import argparse
import json
import os
import sqlite3
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.environ.get("DBO_DATA_DIR", "data"))
    a = ap.parse_args()
    try:
        with open(os.path.join(a.data, "state", "heartbeat.json")) as fh:
            hb = json.load(fh)
        age = time.time() - hb["epoch"]
        print("Last heartbeat: %d s ago (%s)" % (age, hb["time"]))
        print("Running: %s" % ("yes" if age < 180 else "NO, check the log"))
        print("Free space: %s MB; today's file: %.1f MB" % (
            hb["free_mb"], hb["raw_today_bytes"] / 1e6))
    except (OSError, ValueError, KeyError):
        print("No heartbeat yet: the collector has not run.")
    db_path = os.path.join(a.data, "observatory.sqlite")
    if os.path.exists(db_path):
        db = sqlite3.connect(db_path)
        print("\nLast 5 polls:")
        for r in db.execute("SELECT fetch_time, outcome, vehicles, rows_saved,"
                            " feed_age_seconds FROM polls ORDER BY rowid DESC"
                            " LIMIT 5"):
            print("  %s  %-13s buses=%s saved=%s feed_age=%ss" % r)
        print("\nLast 3 alerts:")
        rows = db.execute("SELECT time, kind, message FROM alerts "
                          "ORDER BY rowid DESC LIMIT 3").fetchall()
        for r in rows:
            print("  %s  %s: %s" % r)
        if not rows:
            print("  none")


if __name__ == "__main__":
    main()
