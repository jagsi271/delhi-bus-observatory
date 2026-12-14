"""Delhi Bus Observatory collector: polls the GTFS-realtime VehiclePositions
feed around the clock and keeps every bus position.

What it writes (all under the data folder, default ./data):
  raw/YYYY-MM-DD.csv.gz   one row per bus position, one file per IST day
  observatory.sqlite      tables: polls (every poll), heartbeats (every minute),
                          alerts (every alert sent)
  state/heartbeat.json    the latest heartbeat, for the watchdog
  state/latest.json       the latest positions (no key, no history), for the
                          live map in phase 3

The API key is read only from the environment variable named in the config
(OTD_API_KEY). It is never written to any file or log.

Run:  python -m observatory.collector [--data DIR] [--minutes N]
"""

import argparse
import csv
import datetime as dt
import gzip
import io
import json
import os
import shutil
import signal
import sqlite3
import sys
import time

from observatory import alerts
from observatory.feed_check import _SECRETS, keyed_fetch, redact
from observatory.gtfsrt import DecodeError, parse_feed

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "..", "config", "source.json")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

RAW_FIELDS = ["fetch_time", "feed_timestamp", "vehicle_id", "label",
              "trip_id", "route_id", "start_date", "start_time",
              "latitude", "longitude", "speed", "vehicle_timestamp"]

DEFAULTS = {
    "poll_interval_seconds": 20,
    "min_poll_interval_seconds": 10,
    "request_timeout_seconds": 30,
    "max_backoff_seconds": 300,
    "stale_after_seconds": 300,
    "alert_after_seconds": 900,
    "alert_repeat_seconds": 3600,
    "low_storage_mb": 2048,
    "save_unchanged_positions": False,
    "latest_json_every_seconds": 300,
}


def load_config(path):
    with open(path) as fh:
        cfg = json.load(fh)
    local = os.path.join(os.path.dirname(path), "local.json")
    if os.path.exists(local):
        with open(local) as fh:
            cfg.update(json.load(fh))
    for k, v in DEFAULTS.items():
        cfg.setdefault(k, v)
    cfg["poll_interval_seconds"] = max(cfg["poll_interval_seconds"],
                                       cfg["min_poll_interval_seconds"])
    return cfg


def ist_now():
    return dt.datetime.now(IST)


def ist_iso(ts=None):
    d = dt.datetime.fromtimestamp(ts, IST) if ts else ist_now()
    return d.strftime("%Y-%m-%dT%H:%M:%S%z")


class Store:
    def __init__(self, data_dir):
        self.dir = data_dir
        for sub in ("raw", "state", "logs"):
            os.makedirs(os.path.join(data_dir, sub), exist_ok=True)
        self.db = sqlite3.connect(os.path.join(data_dir, "observatory.sqlite"))
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS polls (
                fetch_time TEXT, ist_date TEXT, outcome TEXT, http_status INT,
                bytes INT, seconds REAL, vehicles INT, rows_saved INT,
                feed_timestamp INT, feed_age_seconds INT, error TEXT);
            CREATE INDEX IF NOT EXISTS polls_date ON polls(ist_date);
            CREATE TABLE IF NOT EXISTS heartbeats (
                time TEXT, ist_date TEXT, uptime_seconds INT,
                polls_last_minute INT, ok_last_minute INT,
                free_mb INT, raw_today_bytes INT);
            CREATE INDEX IF NOT EXISTS hb_date ON heartbeats(ist_date);
            CREATE TABLE IF NOT EXISTS alerts (
                time TEXT, kind TEXT, message TEXT, channels TEXT);
        """)
        self.db.commit()
        self._day = None
        self._fh = None
        self._writer = None

    def raw_path(self, day):
        """The finished day file, made by the nightly job from the parts."""
        return os.path.join(self.dir, "raw", "%s.csv.gz" % day)

    def day_bytes(self, day):
        import glob
        return sum(os.path.getsize(f) for f in glob.glob(
            os.path.join(self.dir, "raw", "%s*.csv.gz" % day)))

    def _open_day(self, day):
        if self._day == day:
            return
        self.close_raw()
        # Each start (and each new day) gets its own part file, so a file
        # cut short by a crash or power loss never spoils later rows. The
        # nightly job joins the parts into raw/YYYY-MM-DD.csv.gz.
        stamp = ist_now().strftime("%H%M%S")
        path = os.path.join(self.dir, "raw", "%s_part%s.csv.gz" % (day, stamp))
        self._fh = gzip.open(path, "wt", newline="", compresslevel=6)
        self._writer = csv.writer(self._fh)
        self._writer.writerow(RAW_FIELDS)
        self._day = day

    def write_rows(self, day, rows):
        self._open_day(day)
        self._writer.writerows(rows)
        self._fh.flush()

    def close_raw(self):
        if self._fh:
            self._fh.close()
        self._fh = self._writer = self._day = None

    def log_poll(self, **kw):
        self.db.execute(
            "INSERT INTO polls VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (kw["fetch_time"], kw["ist_date"], kw["outcome"],
             kw.get("http_status"), kw.get("bytes"), kw.get("seconds"),
             kw.get("vehicles"), kw.get("rows_saved"),
             kw.get("feed_timestamp"), kw.get("feed_age_seconds"),
             kw.get("error")))
        self.db.commit()

    def log_heartbeat(self, **kw):
        self.db.execute(
            "INSERT INTO heartbeats VALUES (?,?,?,?,?,?,?)",
            (kw["time"], kw["ist_date"], kw["uptime_seconds"],
             kw["polls_last_minute"], kw["ok_last_minute"], kw["free_mb"],
             kw["raw_today_bytes"]))
        self.db.commit()
        write_json_atomic(os.path.join(self.dir, "state", "heartbeat.json"),
                          dict(kw, epoch=int(time.time()), pid=os.getpid()))

    def log_alert(self, kind, message, channels):
        self.db.execute("INSERT INTO alerts VALUES (?,?,?,?)",
                        (ist_iso(), kind, message, ",".join(channels)))
        self.db.commit()


def write_json_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh, separators=(",", ":"))
    os.replace(tmp, path)


def free_mb(path):
    try:
        return int(shutil.disk_usage(path).free / 1e6)
    except OSError:
        return -1


def fmt(x, nd):
    return "" if x is None else ("%.*f" % (nd, x))


class Collector:
    def __init__(self, cfg, data_dir, key, log=print):
        self.cfg = cfg
        self.key = key
        self.store = Store(data_dir)
        self.data_dir = data_dir
        self.log = log
        self.started = time.time()
        self.last_ts = {}            # vehicle -> last saved vehicle timestamp
        self.minute_polls = []       # (time, ok)
        self.last_good = time.time()  # last poll with fresh, non-empty data
        self.last_feed_ts = None
        self.last_feed_ts_change = time.time()
        self.problem_since = None
        self.last_alert = 0
        self.alerted = False
        self.last_latest = 0
        self.last_storage_alert = 0
        self.stop = False
        self.failures = 0

    # ---- one poll -------------------------------------------------------
    def poll(self):
        t = time.time()
        day = dt.datetime.fromtimestamp(t, IST).strftime("%Y-%m-%d")
        rec = {"fetch_time": ist_iso(t), "ist_date": day}
        r = keyed_fetch(self.cfg, self.cfg["realtime_vehicle_positions_url"],
                        self.key, self.cfg["request_timeout_seconds"])
        rec.update(http_status=r["status"], bytes=r["bytes"],
                   seconds=r["seconds"])
        if r["error"]:
            rec.update(outcome="network_error", error=r["error"])
            return self._finish(rec, ok=False)
        if r["status"] != 200:
            snippet = (r["body"] or b"")[:200].decode("utf-8", "replace")
            rec.update(outcome="http_error", error=redact(snippet))
            return self._finish(rec, ok=False)
        try:
            header, vehicles, _ = parse_feed(r["body"])
        except DecodeError as e:
            rec.update(outcome="decode_error", error=str(e))
            return self._finish(rec, ok=False)
        fts = header.get("timestamp")
        rec.update(vehicles=len(vehicles), feed_timestamp=fts,
                   feed_age_seconds=int(t - fts) if fts else None)
        if fts != self.last_feed_ts:
            self.last_feed_ts = fts
            self.last_feed_ts_change = t
        rows = []
        fetch_iso = ist_iso(t)
        save_all = self.cfg["save_unchanged_positions"]
        for v in vehicles:
            vid = v.get("vehicle_id") or v.get("entity_id") or v.get("label")
            vts = v.get("timestamp")
            if not save_all and vts is not None and \
                    self.last_ts.get(vid) == vts:
                continue
            self.last_ts[vid] = vts
            rows.append([fetch_iso, fts or "", vid or "", v.get("label", ""),
                         v.get("trip_id", ""), v.get("route_id", ""),
                         v.get("start_date", ""), v.get("start_time", ""),
                         fmt(v.get("latitude"), 6), fmt(v.get("longitude"), 6),
                         fmt(v.get("speed"), 2), vts or ""])
        if rows:
            self.store.write_rows(day, rows)
        rec["rows_saved"] = len(rows)
        if not vehicles:
            rec["outcome"] = "empty"
            ok = False
        elif t - self.last_feed_ts_change > self.cfg["stale_after_seconds"] \
                or (fts and t - fts > self.cfg["stale_after_seconds"]):
            rec["outcome"] = "stale"
            ok = False
        else:
            rec["outcome"] = "ok"
            ok = True
        if t - self.last_latest >= self.cfg["latest_json_every_seconds"] \
                and vehicles:
            self._write_latest(t, fts, vehicles)
        return self._finish(rec, ok=ok)

    def _write_latest(self, t, fts, vehicles):
        out = {"generated": ist_iso(t), "feed_timestamp": fts,
               "attribution": self.cfg["attribution"],
               "vehicles": [[v.get("label") or v.get("vehicle_id"),
                             v.get("route_id"),
                             round(v["latitude"], 5), round(v["longitude"], 5),
                             round(v.get("speed", 0), 1), v.get("timestamp")]
                            for v in vehicles if "latitude" in v],
               "columns": ["label", "route_id", "lat", "lon", "speed",
                           "timestamp"]}
        write_json_atomic(os.path.join(self.data_dir, "state", "latest.json"),
                          out)
        self.last_latest = t

    def _finish(self, rec, ok):
        self.store.log_poll(**rec)
        now = time.time()
        self.minute_polls.append((now, ok))
        if ok:
            self.last_good = now
            self.failures = 0
            if self.alerted:
                self._alert("recovered", "Bus feed is back: %s buses at %s." %
                            (rec.get("vehicles"), rec["fetch_time"][11:16]))
                self.alerted = False
        else:
            self.failures += 1
        self.log(redact("%s %s http=%s buses=%s saved=%s age=%s %s" % (
            rec["fetch_time"][11:19], rec["outcome"], rec.get("http_status"),
            rec.get("vehicles", "-"), rec.get("rows_saved", "-"),
            rec.get("feed_age_seconds", "-"), rec.get("error") or "")))
        self._check_alerts(rec)
        return rec

    # ---- alerts ---------------------------------------------------------
    def _alert(self, kind, message):
        channels = alerts.send(self.cfg, kind, message, log=self.log)
        self.store.log_alert(kind, message, channels)
        self.last_alert = time.time()

    def _check_alerts(self, rec):
        now = time.time()
        down_for = now - self.last_good
        if down_for >= self.cfg["alert_after_seconds"]:
            if not self.alerted or \
                    now - self.last_alert >= self.cfg["alert_repeat_seconds"]:
                self._alert("feed_down", (
                    "Bus feed problem for %d min: last poll was '%s' (HTTP %s)."
                    " The collector itself is running." % (
                        down_for // 60, rec["outcome"], rec.get("http_status"))))
                self.alerted = True

    # ---- heartbeat ------------------------------------------------------
    def heartbeat(self):
        now = time.time()
        self.minute_polls = [p for p in self.minute_polls if now - p[0] <= 60]
        day = ist_now().strftime("%Y-%m-%d")
        fm = free_mb(self.data_dir)
        hb = {"time": ist_iso(now), "ist_date": day,
              "uptime_seconds": int(now - self.started),
              "polls_last_minute": len(self.minute_polls),
              "ok_last_minute": sum(1 for p in self.minute_polls if p[1]),
              "free_mb": fm,
              "raw_today_bytes": self.store.day_bytes(day)}
        self.store.log_heartbeat(**hb)
        if 0 <= fm < self.cfg["low_storage_mb"] and \
                now - self.last_storage_alert > 6 * 3600:
            self._alert("low_storage", "Low storage on the collector: %d MB "
                        "free. Uploads and the 14-day clean-up free space "
                        "each night." % fm)
            self.last_storage_alert = now

    # ---- main loop ------------------------------------------------------
    def run(self, minutes=None):
        end = time.time() + minutes * 60 if minutes else None
        next_hb = time.time()
        if not minutes:
            self._alert("started", "Bus collector started, polling every "
                        "%d s." % self.cfg["poll_interval_seconds"])
        while not self.stop and (end is None or time.time() < end):
            t0 = time.time()
            if t0 >= next_hb:
                self.heartbeat()
                next_hb = t0 + 60
            rec = self.poll()
            if rec["outcome"] in ("ok", "empty", "stale"):
                wait = self.cfg["poll_interval_seconds"]
            else:
                # back off on errors: 20, 40, 80 ... up to the cap
                wait = min(self.cfg["poll_interval_seconds"] *
                           2 ** min(self.failures, 8),
                           self.cfg["max_backoff_seconds"])
                if rec.get("http_status") == 429:
                    wait = max(wait, 120)
            sleep_until = t0 + wait
            while not self.stop and time.time() < sleep_until:
                if end and time.time() >= end:
                    break
                if time.time() >= next_hb:
                    self.heartbeat()
                    next_hb = time.time() + 60
                time.sleep(min(1.0, max(0, sleep_until - time.time())))
        self.heartbeat()
        self.store.close_raw()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--data", default=os.environ.get("DBO_DATA_DIR", "data"))
    ap.add_argument("--minutes", type=float, default=None,
                    help="stop after this many minutes (for tests)")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    key = os.environ.get(cfg["key_env_var"], "").strip()
    if not key:
        print("No API key: set %s in your settings file (see README)." %
              cfg["key_env_var"], file=sys.stderr)
        return 2
    import urllib.parse
    _SECRETS.extend({key, urllib.parse.quote(key, safe=""),
                     urllib.parse.quote_plus(key)})
    c = Collector(cfg, args.data, key,
                  log=lambda s: print(s, flush=True))

    def _stop(*_):
        c.stop = True
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    c.run(minutes=args.minutes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
