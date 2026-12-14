"""Nightly job: summarise yesterday, upload it to Google Drive with rclone,
check the upload, and keep only the last 14 days on the device.

Drive layout (one folder per month is the monthly snapshot):
  <remote>/YYYY-MM/raw/YYYY-MM-DD.csv.gz
  <remote>/YYYY-MM/summaries/YYYY-MM-DD-polls.json
  <remote>/YYYY-MM/processed/...            (from phase 2)
  <remote>/YYYY-MM/README.md, MANIFEST.md5  (written on the 1st for the
                                             month before)

Settings (environment): DBO_RCLONE_REMOTE, e.g. gdrive:DelhiBusObservatory
Run:  python -m observatory.nightly [--day YYYY-MM-DD] [--month YYYY-MM]
      [--keep-days 14] [--no-upload]
"""

import argparse
import datetime as dt
import glob
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys

from observatory import alerts

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HERE = os.path.dirname(os.path.abspath(__file__))


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rclone(*args, capture=True):
    return subprocess.run(["rclone"] + list(args), check=True, text=True,
                          capture_output=capture, timeout=3600).stdout


def remote_md5(remote_path):
    out = rclone("lsjson", "--hash", remote_path)
    items = json.loads(out or "[]")
    if not items:
        return None
    return (items[0].get("Hashes") or {}).get("md5")


def upload(local, remote_path):
    """Copy one file and confirm Drive holds the same bytes."""
    rclone("copyto", local, remote_path)
    got = remote_md5(remote_path)
    if got and got != md5(local):
        raise RuntimeError("checksum differs after upload: %s" %
                           os.path.basename(local))
    return True


def day_summary(data_dir, day):
    """Poll outcomes and row counts for one IST day."""
    db = sqlite3.connect(os.path.join(data_dir, "observatory.sqlite"))
    q = db.execute
    out = {"day": day, "outcomes": dict(q(
        "SELECT outcome, COUNT(*) FROM polls WHERE ist_date=? GROUP BY 1",
        (day,)).fetchall())}
    row = q("SELECT COUNT(*), MAX(vehicles), AVG(vehicles), SUM(rows_saved),"
            " SUM(bytes), MIN(fetch_time), MAX(fetch_time)"
            " FROM polls WHERE ist_date=?", (day,)).fetchone()
    out.update(polls=row[0], max_buses=row[1],
               mean_buses=round(row[2], 1) if row[2] else None,
               rows_saved=row[3], bytes_downloaded=row[4],
               first_poll=row[5], last_poll=row[6])
    ok = out["outcomes"].get("ok", 0)
    out["ok_share_pct"] = round(100.0 * ok / row[0], 1) if row[0] else 0
    # gaps: minutes of the day with no ok poll
    mins = {r[0] for r in q("SELECT substr(fetch_time,12,5) FROM polls "
                            "WHERE ist_date=? AND outcome='ok'", (day,))}
    out["minutes_without_good_data"] = 1440 - len(mins)
    raw = os.path.join(data_dir, "raw", "%s.csv.gz" % day)
    out["raw_file_bytes"] = os.path.getsize(raw) if os.path.exists(raw) else 0
    out["alerts"] = [list(r) for r in q(
        "SELECT time, kind, message FROM alerts WHERE substr(time,1,10)=?",
        (day,))]
    return out


def read_gzip_tolerant(path):
    """Return the text of a gzip file, keeping everything before any damage
    (a part cut short by a crash). Returns (text, damaged)."""
    import zlib
    data = open(path, "rb").read()
    out = []
    damaged = False
    while data:
        d = zlib.decompressobj(31)
        try:
            out.append(d.decompress(data))
        except zlib.error:
            damaged = True
            break
        if not d.eof:
            damaged = True
            break
        data = d.unused_data
    text = b"".join(out).decode("utf-8", "replace")
    if damaged and not text.endswith("\n"):
        text = text[:text.rfind("\n") + 1]
    return text, damaged


def join_parts(data_dir, day, log):
    """Join raw/DAY_part*.csv.gz into raw/DAY.csv.gz. Returns rows, notes."""
    raw_dir = os.path.join(data_dir, "raw")
    parts = sorted(glob.glob(os.path.join(raw_dir, "%s_part*.csv.gz" % day)))
    final = os.path.join(raw_dir, "%s.csv.gz" % day)
    if os.path.exists(final):
        parts = [final] + parts
    if not parts:
        return None, []
    notes = []
    tmp = final + ".tmp"
    rows = 0
    header_done = False
    with gzip.open(tmp, "wt", compresslevel=6) as out:
        for p in parts:
            text, damaged = read_gzip_tolerant(p)
            if damaged:
                notes.append("%s was cut short; kept the rows before the cut"
                             % os.path.basename(p))
            lines = text.splitlines(True)
            if lines and lines[0].startswith("fetch_time,"):
                if not header_done:
                    out.write(lines[0])
                    header_done = True
                lines = lines[1:]
            out.writelines(lines)
            rows += len(lines)
    os.replace(tmp, final)
    for p in parts:
        if p != final:
            os.remove(p)
    log("joined %d part(s) for %s: %d rows" % (len(parts), day, rows))
    return rows, notes


README = """# Delhi Bus Observatory, {month}

Bus positions from the Delhi Buses GTFS-realtime feed, collected every
{interval} seconds by the Delhi Bus Observatory collector.

Data: Open Transit Data (OTD), Department of Transport, Government of NCT
of Delhi, through the Delhi Transport Stack. Credit them in any use.

## Folders
- raw/YYYY-MM-DD.csv.gz: one row each time a bus reported a new position
  (repeats of the same report are skipped). Times are IST. Columns:
  fetch_time, feed_timestamp, vehicle_id, label, trip_id, route_id,
  start_date, start_time, latitude, longitude, speed, vehicle_timestamp
  (timestamps are Unix seconds).
- summaries/YYYY-MM-DD-polls.json: how the feed behaved that day (polls,
  outcomes, minutes without good data, alerts).
- processed/: nightly tables from phase 2, when present.
- MANIFEST.md5: an MD5 checksum for every file, to check a download.

## This month
Days present: {present} of {days}. Missing: {missing}.
"""


def snapshot(remote, month, interval, log):
    """Write README and MANIFEST for a finished month on Drive."""
    first = dt.date.fromisoformat(month + "-01")
    nxt = (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    days = [(first + dt.timedelta(d)).isoformat()
            for d in range((nxt - first).days)]
    base = "%s/%s" % (remote, month)
    items = json.loads(rclone("lsjson", "-R", "--hash", "--files-only",
                              base) or "[]")
    present = sorted({i["Path"][4:14] for i in items
                      if i["Path"].startswith("raw/")})
    missing = [d for d in days if d not in present]
    tmp = os.path.join(os.environ.get("TMPDIR", "/tmp"), "dbo-snap-" + month)
    os.makedirs(tmp, exist_ok=True)
    with open(os.path.join(tmp, "README.md"), "w") as fh:
        fh.write(README.format(month=month, interval=interval,
                               present=len(present), days=len(days),
                               missing=", ".join(missing) or "none"))
    with open(os.path.join(tmp, "MANIFEST.md5"), "w") as fh:
        for i in sorted(items, key=lambda i: i["Path"]):
            if i["Path"] in ("README.md", "MANIFEST.md5"):
                continue
            fh.write("%s  %s\n" % ((i.get("Hashes") or {}).get("md5", "?"),
                                   i["Path"]))
    for name in ("README.md", "MANIFEST.md5"):
        upload(os.path.join(tmp, name), "%s/%s" % (base, name))
    shutil.rmtree(tmp, ignore_errors=True)
    log("snapshot %s: %d of %d days" % (month, len(present), len(days)))
    return missing


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.environ.get("DBO_DATA_DIR", "data"))
    ap.add_argument("--remote", default=os.environ.get("DBO_RCLONE_REMOTE"))
    ap.add_argument("--day", help="IST day to process (default: yesterday)")
    ap.add_argument("--month", help="also write the snapshot for YYYY-MM")
    ap.add_argument("--keep-days", type=int, default=14)
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--skip-processing", action="store_true")
    args = ap.parse_args(argv)
    log = lambda s: print(s, flush=True)
    today = dt.datetime.now(IST).date()
    day = args.day or (today - dt.timedelta(days=1)).isoformat()
    month = day[:7]
    with open(os.path.join(HERE, "..", "config", "source.json")) as fh:
        interval = json.load(fh).get("poll_interval_seconds", 20)

    summ_dir = os.path.join(args.data, "summaries")
    os.makedirs(summ_dir, exist_ok=True)
    s = day_summary(args.data, day)
    raw = os.path.join(args.data, "raw", "%s.csv.gz" % day)
    problems = []
    rows, notes = join_parts(args.data, day, log)
    if rows is None:
        problems.append("no raw file for %s" % day)
    else:
        s["raw_rows"] = rows
        s["raw_file_bytes"] = os.path.getsize(raw)
        s["notes"] = notes
    summ = os.path.join(summ_dir, "%s-polls.json" % day)
    with open(summ, "w") as fh:
        json.dump(s, fh, indent=1)

    # phase 2: the day's summary tables, if the timetable is set up
    gtfs = os.environ.get("DBO_GTFS", "").strip()
    if rows and gtfs and not args.skip_processing:
        try:
            from observatory.process import process_day
            process_day(args.data, day, gtfs, log=log)
        except Exception as e:
            problems.append("processing of %s failed (%s: %s)" %
                            (day, type(e).__name__, str(e)[:120]))
    elif rows and not gtfs:
        log("DBO_GTFS not set: skipping the nightly processing")
    log("summary %s: %s polls, %s%% ok, %s rows, %.1f MB raw" % (
        day, s["polls"], s["ok_share_pct"], s.get("raw_rows"),
        s["raw_file_bytes"] / 1e6))

    uploaded = set()
    if not args.no_upload:
        if not args.remote:
            problems.append("no Drive remote set (DBO_RCLONE_REMOTE)")
        else:
            # upload yesterday plus any earlier day not yet confirmed
            done_path = os.path.join(args.data, "state", "uploaded.json")
            try:
                with open(done_path) as fh:
                    done = set(json.load(fh))
            except (OSError, ValueError):
                done = set()
            for f in sorted(glob.glob(os.path.join(args.data, "raw",
                                                   "*.csv.gz"))):
                d = os.path.basename(f)[:10]
                if "_part" in f:
                    continue
                if d >= today.isoformat() or (d in done and d != day):
                    continue
                try:
                    upload(f, "%s/%s/raw/%s" % (args.remote, d[:7],
                                                os.path.basename(f)))
                    sf = os.path.join(summ_dir, "%s-polls.json" % d)
                    if os.path.exists(sf):
                        upload(sf, "%s/%s/summaries/%s" % (
                            args.remote, d[:7], os.path.basename(sf)))
                    pdir = os.path.join(args.data, "processed", d)
                    for pf in sorted(glob.glob(os.path.join(pdir, "*"))):
                        upload(pf, "%s/%s/processed/%s/%s" % (
                            args.remote, d[:7], d, os.path.basename(pf)))
                    done.add(d)
                    log("uploaded %s" % d)
                except Exception as e:
                    problems.append("upload of %s failed (%s)" %
                                    (d, type(e).__name__))
            os.makedirs(os.path.dirname(done_path), exist_ok=True)
            with open(done_path, "w") as fh:
                json.dump(sorted(done), fh)
            uploaded = done
            snap_month = args.month
            if not snap_month and today.day == 1:
                snap_month = month
            if snap_month:
                try:
                    missing = snapshot(args.remote, snap_month, interval, log)
                    if missing:
                        problems.append("%s snapshot is missing %d days" %
                                        (snap_month, len(missing)))
                except Exception as e:
                    problems.append("snapshot failed (%s)" % type(e).__name__)

    # keep the last N days on the device, but only delete what Drive holds
    cutoff = (today - dt.timedelta(days=args.keep_days)).isoformat()
    for f in glob.glob(os.path.join(args.data, "raw", "*.csv.gz")):
        d = os.path.basename(f)[:10]
        if "_part" in f:
            continue
        if d < cutoff and not args.no_upload and d in uploaded:
            os.remove(f)
            log("removed local %s (safe on Drive)" % d)

    # rotate the collector's text log
    lg = os.path.join(args.data, "logs", "collector.log")
    if os.path.exists(lg) and os.path.getsize(lg) > 0:
        with open(lg, "rb") as src, gzip.open(
                os.path.join(args.data, "logs", "collector-%s.log.gz" % day),
                "wb") as dst:
            shutil.copyfileobj(src, dst)
        open(lg, "w").close()
        for old in sorted(glob.glob(os.path.join(args.data, "logs",
                                                 "collector-*.log.gz")))[:-14]:
            os.remove(old)

    if problems:
        alerts.send({}, "nightly_problem", "Nightly job: " +
                    "; ".join(problems) + ".", log=log)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
