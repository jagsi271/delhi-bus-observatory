"""Print what a short collector run produced and project it to a month.
Used by the smoke-test workflow. Run: python -m observatory.measure DATA_DIR"""

import glob
import gzip
import os
import sqlite3
import sys


def main(d):
    db = sqlite3.connect(os.path.join(d, "observatory.sqlite"))
    n, t0, t1 = db.execute("SELECT COUNT(*), MIN(fetch_time), "
                           "MAX(fetch_time) FROM polls").fetchone()
    outcomes = db.execute("SELECT outcome, COUNT(*) FROM polls "
                          "GROUP BY 1").fetchall()
    buses = db.execute("SELECT MIN(vehicles), MAX(vehicles), AVG(vehicles), "
                       "SUM(rows_saved), SUM(bytes), AVG(feed_age_seconds), "
                       "MAX(feed_age_seconds) FROM polls").fetchone()
    first = db.execute("SELECT MIN(rowid) FROM polls").fetchone()[0]
    last = db.execute("SELECT MAX(rowid) FROM polls").fetchone()[0]
    import datetime as dt
    span = (dt.datetime.strptime(t1, "%Y-%m-%dT%H:%M:%S%z") -
            dt.datetime.strptime(t0, "%Y-%m-%dT%H:%M:%S%z")).total_seconds()
    raw = sum(os.path.getsize(f) for f in glob.glob(os.path.join(d, "raw",
                                                                 "*.gz")))
    rows = 0
    for f in glob.glob(os.path.join(d, "raw", "*.gz")):
        with gzip.open(f, "rt") as fh:
            rows += sum(1 for _ in fh) - 1
    per_min = raw / max(span / 60.0, 1)
    out = [
        "## Collector test run",
        "",
        "- Window: %s to %s (%.1f min), %d polls" % (t0[11:19], t1[11:19],
                                                       span / 60, n),
        "- Outcomes: " + ", ".join("%s %d" % o for o in outcomes),
        "- Buses per poll: %s to %s (mean %.0f)" % (buses[0], buses[1],
                                                     buses[2] or 0),
        "- Feed age: mean %.0f s, max %s s" % (buses[5] or 0, buses[6]),
        "- Rows saved: %d (%.0f%% of bus reports were new positions)" % (
            rows, 100.0 * rows / max((buses[2] or 1) * n, 1)),
        "- Raw file: %.2f MB gzip, %.0f bytes per row" % (raw / 1e6,
                                                          raw / max(rows, 1)),
        "- Downloaded: %.1f MB" % ((buses[4] or 0) / 1e6),
        "- At this rate: %.0f MB a day, %.1f GB a month of raw files" % (
            per_min * 1440 / 1e6, per_min * 1440 * 30 / 1e9),
        "- Downloads at this rate: %.1f GB a month" % (
            (buses[4] or 0) / max(span / 60.0, 1) * 1440 * 30 / 1e9),
    ]
    print("\n".join(out))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write("\n".join(out) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
