"""Offline test of the nightly processing on a made-up route."""

import csv
import gzip
import json
import math
import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from observatory import process  # noqa: E402

DAY = "2026-12-01"
LAT = 28.6
LON0, LON1 = 77.20, 77.25          # about 4.9 km east-west
KM_PER_DEG = 111.32 * math.cos(math.radians(LAT))


def write(path, header, rows):
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def make_gtfs(d):
    write(os.path.join(d, "agency.txt"), ["agency_id", "agency_name"],
          [["DTC", "Delhi Transport Corporation"]])
    write(os.path.join(d, "routes.txt"),
          ["agency_id", "route_id", "route_long_name", "route_short_name",
           "route_desc", "route_type"],
          [["DTC", "R1", "1UP", "1UP", "West to East", "3"],
           ["DTC", "R9", "9UP", "9UP", "Never runs", "3"]])
    trips, st = [], []
    for k in range(13):                       # every 10 min, 08:00 to 10:00
        h, m = divmod(8 * 60 + 10 * k, 60)
        tid = "R1_FULL_%02d_%02d" % (h, m)
        trips.append(["R1", "1", tid, "East", "", "", "", "shp1"])
        for s in range(5):
            t = (h * 60 + m + 3 * s) * 60
            st.append([tid, "%02d:%02d:00" % (t // 3600, t % 3600 // 60),
                       "%02d:%02d:00" % (t // 3600, t % 3600 // 60),
                       "S%d" % s, str(s)])
    trips.append(["R9", "1", "R9_FULL_08_00", "X", "", "", "", "shp1"])
    write(os.path.join(d, "trips.txt"),
          ["route_id", "service_id", "trip_id", "trip_headsign",
           "trip_short_name", "direction_id", "block_id", "shape_id"], trips)
    write(os.path.join(d, "stop_times.txt"),
          ["trip_id", "arrival_time", "departure_time", "stop_id",
           "stop_sequence"], st)
    write(os.path.join(d, "stops.txt"),
          ["stop_id", "stop_code", "stop_name", "stop_lat", "stop_lon"],
          [["S%d" % s, "", "Stop %d" % s, LAT, LON0 + 0.011 * s + 0.001]
           for s in range(5)] + [["S9", "", "Far stop", 28.7, 77.1]])
    write(os.path.join(d, "shapes.txt"),
          ["shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence",
           "shape_dist_traveled"],
          [["shp1", LAT, LON0 + (LON1 - LON0) * i / 50, i + 1, ""]
           for i in range(51)])


def make_raw(data):
    os.makedirs(os.path.join(data, "raw"))
    d0 = process.day_epoch(DAY)
    rows = []
    buses = [("BUS1", "R1_08_00_1", 8 * 3600), ("BUS2", "R1_08_01_2",
                                                 8 * 3600 + 60),
             ("BUS3", "R1_08_30_3", 8 * 3600 + 1800)]
    for vid, trip, start in buses:
        for k in range(32):                   # 16 minutes at 20 km/h
            t = d0 + start + 30 * k
            km = min(20 / 3600.0 * 30 * k, 4.9)
            lon = LON0 + km / KM_PER_DEG
            rows.append(["", t, vid, vid, trip, "R1", "20261201",
                         "%02d:%02d:00" % (start // 3600,
                                           start % 3600 // 60),
                         "%.6f" % LAT, "%.6f" % lon, "3.0", t])
    with gzip.open(os.path.join(data, "raw", DAY + ".csv.gz"), "wt",
                   newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["fetch_time", "feed_timestamp", "vehicle_id", "label",
                    "trip_id", "route_id", "start_date", "start_time",
                    "latitude", "longitude", "speed", "vehicle_timestamp"])
        w.writerows(rows)


class ProcessTest(unittest.TestCase):
    def test_made_up_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            gtfs = os.path.join(tmp, "gtfs")
            os.makedirs(gtfs)
            make_gtfs(gtfs)
            data = os.path.join(tmp, "data")
            make_raw(data)
            s = process.process_day(data, DAY, gtfs, log=lambda m: None)
            out = os.path.join(data, "processed", DAY)
            self.assertEqual(s["buses_seen"], 3)
            self.assertEqual(s["quality"]["trips_matched_to_shape_pct"],
                             100.0)
            self.assertEqual(s["quality"]["trips_matched_to_timetable_pct"],
                             100.0)
            self.assertEqual(s["stop_passages"], 15)
            self.assertEqual(s["routes_scheduled_not_seen"], 1)
            with open(os.path.join(out, "vehicles.csv")) as fh:
                veh = list(csv.DictReader(fh))
            for v in veh:
                self.assertAlmostEqual(float(v["km"]), 4.9, delta=0.2)
            with open(os.path.join(out, "headway_events.csv")) as fh:
                ev = list(csv.DictReader(fh))
            kinds = [e["type"] for e in ev]
            self.assertEqual(kinds.count("bunching"), 5)   # 1 min apart
            self.assertEqual(kinds.count("big_gap"), 5)    # 29 min vs 10
            with open(os.path.join(out, "routes.csv")) as fh:
                r1 = [r for r in csv.DictReader(fh) if r["route_id"] == "R1"]
            self.assertAlmostEqual(float(r1[0]["mean_speed_kmh"]), 20,
                                   delta=1.5)
            self.assertEqual(r1[0]["scheduled_headway_min"], "10.0")
            # 20 km/h against a timetable of 3 min a km: about 0 to 4 min
            # late across the five stops
            self.assertTrue(0 <= float(r1[0]["median_stop_delay_min"]) <= 4)
            with open(os.path.join(out, "fleet_15min.csv")) as fh:
                fl = {r["slot"]: int(r["buses"]) for r in csv.DictReader(fh)}
            self.assertEqual(fl["08:00"], 2)
            self.assertEqual(fl["08:30"], 1)
            with open(os.path.join(out, "summary.json")) as fh:
                self.assertIn("Open Transit Data", json.load(fh)
                              ["attribution"])


if __name__ == "__main__":
    unittest.main()
