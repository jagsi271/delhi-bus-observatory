"""Offline tests for the collector, watchdog and nightly job."""

import gzip
import http.server
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tests.test_feed_check import FAKE_KEY, Handler  # noqa: E402
from observatory import collector, nightly, watchdog  # noqa: E402


def all_text(folder):
    out = []
    for dp, _, files in os.walk(folder):
        for f in files:
            p = os.path.join(dp, f)
            data = open(p, "rb").read()
            if p.endswith(".gz"):
                data = gzip.decompress(data)
            out.append(data)
    return b"\n".join(out)


def _load(p):
    with open(p) as fh:
        return json.load(fh)


class CollectorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_port

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def cfg(self, **kw):
        c = dict(collector.DEFAULTS)
        c.update(key_header="x-api-key", key_env_var="OTD_API_KEY",
                 attribution="test",
                 realtime_vehicle_positions_url=self.base +
                 "/hdr/get-file?category=realtime_gtfs",
                 poll_interval_seconds=0.2, min_poll_interval_seconds=0,
                 latest_json_every_seconds=0, stale_after_seconds=1e12)
        c.update(kw)
        return c

    def test_collects_and_never_writes_key(self):
        with tempfile.TemporaryDirectory() as d:
            lines = []
            c = collector.Collector(self.cfg(), d, FAKE_KEY, log=lines.append)
            c.run(minutes=0.03)
            db = sqlite3.connect(os.path.join(d, "observatory.sqlite"))
            outcomes = [r[0] for r in db.execute("SELECT outcome FROM polls")]
            self.assertGreaterEqual(len(outcomes), 3)
            self.assertEqual(set(outcomes), {"ok"})
            self.assertGreaterEqual(db.execute(
                "SELECT COUNT(*) FROM heartbeats").fetchone()[0], 1)
            raws = os.listdir(os.path.join(d, "raw"))
            self.assertEqual(len(raws), 1)
            rows = gzip.open(os.path.join(d, "raw", raws[0]),
                             "rt").read().splitlines()
            self.assertEqual(rows[0].split(",")[:3],
                             ["fetch_time", "feed_timestamp", "vehicle_id"])
            self.assertEqual(len(rows) - 1, 3 * len(outcomes))
            self.assertTrue(os.path.exists(os.path.join(d, "state",
                                                        "latest.json")))
            self.assertNotIn(FAKE_KEY.encode(), all_text(d))
            self.assertNotIn(FAKE_KEY, "\n".join(lines))

    def test_skips_repeated_reports(self):
        with tempfile.TemporaryDirectory() as d:
            c = collector.Collector(self.cfg(), d, FAKE_KEY, log=lambda s: 0)
            c.poll()
            Handler.counter[0] -= 20  # next poll returns the same timestamps
            rec = c.poll()
            self.assertEqual(rec["rows_saved"], 0)
            c.store.close_raw()

    def test_wrong_key_alerts_and_backs_off(self):
        with tempfile.TemporaryDirectory() as d:
            lines = []
            c = collector.Collector(self.cfg(alert_after_seconds=0.1), d,
                                    "WRONG", log=lines.append)
            c.last_good -= 1
            rec = c.poll()
            self.assertEqual(rec["outcome"], "http_error")
            self.assertEqual(rec["http_status"], 401)
            db = sqlite3.connect(os.path.join(d, "observatory.sqlite"))
            kinds = [r[0] for r in db.execute("SELECT kind FROM alerts")]
            self.assertEqual(kinds, ["feed_down"])
            c.poll()  # no second alert within the hour
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM alerts").fetchone()[0], 1)
            c.store.close_raw()

    def test_watchdog_flags_missing_heartbeat(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "state"))
            json.dump({"epoch": time.time() - 900, "pid": os.getpid()},
                      open(os.path.join(d, "state", "heartbeat.json"), "w"))
            watchdog.main(["--data", d])
            wd = _load(os.path.join(d, "state", "watchdog.json"))
            self.assertIn("down_since", wd)
            json.dump({"epoch": time.time(), "pid": os.getpid()},
                      open(os.path.join(d, "state", "heartbeat.json"), "w"))
            watchdog.main(["--data", d])
            wd = _load(os.path.join(d, "state", "watchdog.json"))
            self.assertEqual(wd, {})

    def test_nightly_summary_without_upload(self):
        with tempfile.TemporaryDirectory() as d:
            c = collector.Collector(self.cfg(), d, FAKE_KEY, log=lambda s: 0)
            c.poll()
            c.poll()
            c.store.close_raw()
            day = collector.ist_now().strftime("%Y-%m-%d")
            rc = nightly.main(["--data", d, "--day", day, "--no-upload"])
            self.assertEqual(rc, 0)
            s = json.load(open(os.path.join(d, "summaries",
                                            day + "-polls.json")))
            self.assertEqual(s["polls"], 2)
            self.assertEqual(s["raw_rows"], 6)


    def test_nightly_keeps_rows_before_a_crash(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "raw"))
            day = "2026-12-01"
            good = gzip.compress(b"fetch_time,x\na,1\nb,2\n")
            with open(os.path.join(d, "raw", day + "_part010000.csv.gz"),
                      "wb") as fh:
                fh.write(good)
            # a part cut short in the middle of the stream
            body = b"fetch_time,x\n" + b"".join(b"r%d,%d\n" % (i, i)
                                                 for i in range(5000))
            cut = gzip.compress(body)
            with open(os.path.join(d, "raw", day + "_part020000.csv.gz"),
                      "wb") as fh:
                fh.write(cut[:len(cut) // 2])
            rows, notes = nightly.join_parts(d, day, lambda s: 0)
            self.assertEqual(len(notes), 1)
            self.assertGreater(rows, 2)
            text = gzip.open(os.path.join(d, "raw", day + ".csv.gz"),
                             "rt").read()
            self.assertEqual(text.count("fetch_time"), 1)
            self.assertTrue(text.endswith("\n"))
            last = text.splitlines()[-1]
            n = int(last.split(",")[1])
            self.assertEqual(last, "r%d,%d" % (n, n))
            self.assertEqual(os.listdir(os.path.join(d, "raw")),
                             [day + ".csv.gz"])


if __name__ == "__main__":
    unittest.main()
