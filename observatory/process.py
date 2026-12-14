"""Nightly processing (phase 2): turn one day of raw positions into small
summary tables for the dashboard. Standard library only, so it runs on a
phone. Definitions are in docs/methods.md.

Run:  python -m observatory.process --day YYYY-MM-DD
          [--data DIR] [--gtfs PATH_TO_GTFS_ZIP_OR_FOLDER]
Writes data/processed/YYYY-MM-DD/ (see docs/methods.md for every file).
"""

import argparse
import array
import bisect
import collections
import csv
import datetime as dt
import glob
import json
import math
import os
import re
import sqlite3
import statistics
import sys
import time

from observatory.gtfs_static import GTFS, project, to_xy

IST_OFFSET = 19800
NCR = {"lat_min": 28.0, "lat_max": 29.2, "lon_min": 76.6, "lon_max": 77.8}
MAX_SPEED_MS = 25.0          # 90 km/h: faster jumps are GPS errors
SILENCE_S = 600              # a bus quiet for 10 min while others report
ACTIVE_GAP_S = 600           # gaps longer than this do not count as active
SHAPE_MAX_M = 150            # a position this close to its route counts
BUNCH_S = 120                # two buses at a stop within 2 min = bunching
SLOT_S = 900                 # 15-minute slots
PEAKS = ((8 * 3600, 11 * 3600), (17 * 3600, 20 * 3600))
ON_TIME = (-60, 300)         # 1 min early to 5 min late counts as on time
TRIP_RE = re.compile(r"_(\d\d)_(\d\d)$")
ATTRIBUTION = ("Data: Open Transit Data (OTD), Department of Transport, "
               "Government of NCT of Delhi.")


def day_epoch(day):
    """Unix time of IST midnight starting `day`."""
    d = dt.date.fromisoformat(day)
    return int(dt.datetime(d.year, d.month, d.day,
                           tzinfo=dt.timezone.utc).timestamp()) - IST_OFFSET


def clock(sec_of_day):
    s = int(sec_of_day)
    return "%02d:%02d" % (s // 3600, (s % 3600) // 60)


def med(xs):
    return statistics.median(xs) if xs else None


def r1(x, nd=1):
    return None if x is None else round(x, nd)


def dist(ax, ay, bx, by):
    return math.hypot(bx - ax, by - ay)


# --------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------

class Day:
    """All positions of one day, per vehicle, in compact arrays."""

    def __init__(self):
        self.vehicles = {}     # vid -> dict of arrays
        self.trip_names = []
        self.trip_idx = {}
        self.route_names = []
        self.route_idx = {}
        self.label = {}
        self.start_time = {}   # trip index -> (start_date, start_time)
        self.counts = collections.Counter()

    def _intern(self, names, idx, s):
        i = idx.get(s)
        if i is None:
            i = idx[s] = len(names)
            names.append(s)
        return i

    def add(self, r):
        try:
            t = int(r["vehicle_timestamp"] or r["feed_timestamp"])
            lat = float(r["latitude"])
            lon = float(r["longitude"])
        except (ValueError, TypeError, KeyError):
            self.counts["unreadable"] += 1
            return
        if lat == 0 or lon == 0:
            self.counts["zero_position"] += 1
            return
        vid = r.get("vehicle_id") or r.get("label")
        v = self.vehicles.get(vid)
        if v is None:
            v = self.vehicles[vid] = {
                "t": array.array("q"), "lat": array.array("d"),
                "lon": array.array("d"), "trip": array.array("i"),
                "route": array.array("i")}
            self.label[vid] = r.get("label") or vid
        ti = self._intern(self.trip_names, self.trip_idx, r.get("trip_id", ""))
        ri = self._intern(self.route_names, self.route_idx,
                          r.get("route_id", ""))
        if ti not in self.start_time:
            self.start_time[ti] = (r.get("start_date", ""),
                                   r.get("start_time", ""))
        v["t"].append(t)
        v["lat"].append(lat)
        v["lon"].append(lon)
        v["trip"].append(ti)
        v["route"].append(ri)
        self.counts["rows"] += 1


def read_day(data_dir, day, d0, d1):
    from observatory.nightly import read_gzip_tolerant
    files = sorted(glob.glob(os.path.join(data_dir, "raw",
                                          "%s*.csv.gz" % day)))
    nxt = (dt.date.fromisoformat(day) + dt.timedelta(1)).isoformat()
    # a part started just before midnight may hold the first minutes
    files += sorted(glob.glob(os.path.join(data_dir, "raw",
                                           "%s*.csv.gz" % nxt)))
    D = Day()
    for f in files:
        text, damaged = read_gzip_tolerant(f)
        if damaged:
            D.counts["damaged_files"] += 1
        for r in csv.DictReader(text.splitlines()):
            try:
                t = int(r.get("vehicle_timestamp") or 0)
            except ValueError:
                t = 0
            if d0 <= t < d1 or not t:
                D.add(r)
    return D


# --------------------------------------------------------------------------
# cleaning
# --------------------------------------------------------------------------

def clean(D):
    """Sort, de-duplicate, drop GPS jumps, flag positions outside NCR.
    Adds x, y arrays and a keep mask to each vehicle."""
    c = D.counts
    for vid, v in D.vehicles.items():
        order = sorted(range(len(v["t"])), key=v["t"].__getitem__)
        for k in ("t", "lat", "lon", "trip", "route"):
            a = v[k]
            v[k] = type(a)(a.typecode, (a[i] for i in order))
        n = len(v["t"])
        keep = bytearray(b"\x01") * n
        xs, ys = array.array("d"), array.array("d")
        for i in range(n):
            x, y = to_xy(v["lat"][i], v["lon"][i])
            xs.append(x)
            ys.append(y)
            if i and v["t"][i] == v["t"][i - 1]:
                keep[i] = 0
                c["duplicate"] += 1
                continue
            la, lo = v["lat"][i], v["lon"][i]
            if not (NCR["lat_min"] <= la <= NCR["lat_max"] and
                    NCR["lon_min"] <= lo <= NCR["lon_max"]):
                keep[i] = 0
                c["outside_ncr"] += 1
        # spikes: a point far from both neighbours that agree with each other
        idx = [i for i in range(n) if keep[i]]
        for a, b, cc in zip(idx, idx[1:], idx[2:]):
            def spd(p, q):
                dtt = v["t"][q] - v["t"][p]
                d = dist(xs[p], ys[p], xs[q], ys[q])
                return d / dtt if dtt > 0 else (0 if d < 1 else 1e9), d
            s1, d1 = spd(a, b)
            s2, d2 = spd(b, cc)
            s3, _ = spd(a, cc)
            if s1 > MAX_SPEED_MS and s2 > MAX_SPEED_MS and d1 > 300 and \
                    s3 <= MAX_SPEED_MS:
                keep[b] = 0
                c["gps_jump"] += 1
        # whatever still moves impossibly fast after a kept point
        last = None
        for i in range(n):
            if not keep[i]:
                continue
            if last is not None:
                dtt = v["t"][i] - v["t"][last]
                d = dist(xs[last], ys[last], xs[i], ys[i])
                if dtt > 0 and d > 300 and d / dtt > MAX_SPEED_MS * 1.5:
                    keep[i] = 0
                    c["gps_jump"] += 1
                    continue
            last = i
        v["x"], v["y"], v["keep"] = xs, ys, keep
        c["kept"] += sum(keep)


# --------------------------------------------------------------------------
# fleet, vehicles, speed grid
# --------------------------------------------------------------------------

def operator_of(g, route):
    a = g.routes.get(route)
    return a[0] if a else "unknown"


def fleet_and_vehicles(D, g, d0, feed_ok_at):
    slots = collections.defaultdict(set)
    by_op = collections.defaultdict(lambda: collections.defaultdict(set))
    by_route = collections.defaultdict(set)
    vehicles = []
    grid = collections.defaultdict(list)       # (cell, hour) -> speeds km/h
    silences = []
    for vid, v in D.vehicles.items():
        keep = v["keep"]
        idx = [i for i in range(len(keep)) if keep[i]]
        if not idx:
            continue
        ops = collections.Counter()
        routes = collections.Counter()
        trips = set()
        km = active = idle = 0.0
        prev = None
        for i in idx:
            t = v["t"][i]
            sod = t - d0
            slot = int(sod // SLOT_S)
            route = D.route_names[v["route"][i]]
            op = operator_of(g, route)
            ops[op] += 1
            routes[route] += 1
            trips.add(v["trip"][i])
            slots[slot].add(vid)
            by_op[slot][op].add(vid)
            by_route[(route, slot)].add(vid)
            if prev is not None:
                dtt = t - v["t"][prev]
                d = dist(v["x"][prev], v["y"][prev], v["x"][i], v["y"][i])
                if 0 < dtt <= ACTIVE_GAP_S:
                    active += dtt
                    km += d / 1000.0
                    if d < 30:
                        idle += dtt
                    if dtt <= 90 and d >= 30:
                        cell = (round(v["lat"][i] / 0.005) * 0.005,
                                round(v["lon"][i] / 0.005) * 0.005)
                        grid[(cell, int(sod // 3600))].append(d / dtt * 3.6)
                elif dtt > SILENCE_S:
                    a, b = v["t"][prev], t
                    if feed_ok_at(a, b) >= 0.9:
                        silences.append((vid, a - d0, b - d0))
            prev = i
        op = ops.most_common(1)[0][0]
        first, last = v["t"][idx[0]] - d0, v["t"][idx[-1]] - d0
        vehicles.append({
            "vehicle": D.label.get(vid, vid), "operator": op,
            "first_seen": clock(first), "last_seen": clock(last),
            "km": r1(km), "active_hours": r1(active / 3600, 2),
            "idle_hours": r1(idle / 3600, 2), "reports": len(idx),
            "trips": len(trips),
            "routes": " ".join(g.routes.get(r, ("", r))[1] or r
                               for r, _ in routes.most_common(3)),
            "silences_over_10_min": sum(1 for s in silences if s[0] == vid)})
    return slots, by_op, by_route, vehicles, grid, silences


# --------------------------------------------------------------------------
# route matching, stop passages
# --------------------------------------------------------------------------

def runs_of(D):
    """Split each vehicle's kept points into runs of one trip_id."""
    for vid, v in D.vehicles.items():
        keep = v["keep"]
        cur, pts = None, []
        for i in range(len(keep)):
            if not keep[i]:
                continue
            tr = v["trip"][i]
            if tr != cur or (pts and v["t"][i] - v["t"][pts[-1]] > 1200):
                if pts:
                    yield vid, cur, pts
                cur, pts = tr, []
            pts.append(i)
        if pts:
            yield vid, cur, pts


_COARSE = {}


def coarse(g, sid, step=4):
    """Every 4th point of a path: good enough to choose between paths."""
    c = _COARSE.get(sid)
    if c is None:
        shp = g.shape(sid)
        if not shp:
            return None
        xs, ys, cum = shp
        keep = list(range(0, len(xs), step))
        if keep[-1] != len(xs) - 1:
            keep.append(len(xs) - 1)
        c = _COARSE[sid] = (array.array("d", (xs[i] for i in keep)),
                            array.array("d", (ys[i] for i in keep)),
                            array.array("d", (cum[i] for i in keep)))
    return c


def schedule_index(g):
    """route_id -> sorted [(start seconds, trip_id)] from GTFS trip ids."""
    idx = collections.defaultdict(list)
    for tid, (rid, _, _, _) in g.trips.items():
        m = TRIP_RE.search(tid)
        if m:
            idx[rid].append((int(m.group(1)) * 3600 + int(m.group(2)) * 60,
                             tid))
    for v in idx.values():
        v.sort()
    return idx


def nearest_trip(sched, rid, start_s, window=1800):
    lst = sched.get(rid)
    if not lst:
        return None, None
    i = bisect.bisect_left(lst, (start_s, ""))
    best = None
    for j in (i - 1, i):
        if 0 <= j < len(lst):
            off = start_s - lst[j][0]
            if abs(off) <= window and (best is None or abs(off) <
                                       abs(best[1])):
                best = (lst[j][1], off)
    return best if best else (None, None)


def hms_s(s):
    try:
        h, m, x = s.split(":")
        return int(h) * 3600 + int(m) * 60 + int(x)
    except (ValueError, AttributeError):
        return None


def match_and_pass(D, g, d0, counts, log):
    shapes_by_route = collections.defaultdict(collections.Counter)
    rep_trip = {}
    for tid, (rid, sh, _, _) in g.trips.items():
        if sh:
            shapes_by_route[rid][sh] += 1
            rep_trip.setdefault(sh, tid)
    sched = schedule_index(g)
    runs = list(runs_of(D))
    counts["runs"] = len(runs)
    used_routes = {D.route_names[D.vehicles[v]["route"][p[0]]]
                   for v, _, p in runs}
    need_shapes = {s for r in used_routes for s in shapes_by_route.get(r, ())}
    t0 = time.time()
    g.load_shapes(need_shapes)
    log("loaded %d shapes in %.0f s" % (len(need_shapes), time.time() - t0))

    # pick a shape and a scheduled trip for every run
    plan = []
    for vid, tr, pts in runs:
        v = D.vehicles[vid]
        rid = D.route_names[v["route"][pts[0]]]
        counts["run_rows"] += len(pts)
        if rid not in g.routes:
            plan.append((vid, tr, pts, rid, None, None, None))
            continue
        counts["route_rows"] += len(pts)
        sample = pts[::max(1, len(pts) // 7)][:7]
        best = None
        for sh in shapes_by_route.get(rid, ()):
            shp = coarse(g, sh)
            if not shp:
                continue
            ds = sorted(project(shp, v["x"][i], v["y"][i])[1]
                        for i in sample)
            m = ds[len(ds) // 2]
            if best is None or m < best[1]:
                best = (sh, m)
        sh = best[0] if best and best[1] <= SHAPE_MAX_M + 30 else None
        sd, st = D.start_time.get(tr, ("", ""))
        start_s = hms_s(st)
        sched_trip, offset = (None, None)
        if start_s is not None:
            sched_trip, offset = nearest_trip(sched, rid, start_s)
        plan.append((vid, tr, pts, rid, sh, sched_trip, offset))

    trips_needed = {p[5] for p in plan if p[5]} | \
        {rep_trip[p[4]] for p in plan if p[4] in rep_trip}
    t0 = time.time()
    stop_times, sched_at, stop_sched_count = g.stop_times(
        trips_needed, routes={r for r in used_routes if r in g.routes},
        with_stop_counts=True)
    log("read stop times for %d trips in %.0f s" % (len(trips_needed),
                                                    time.time() - t0))

    # where each stop sits along each shape (in stop order)
    stop_pos = {}
    for sh in {p[4] for p in plan if p[4]}:
        tid = rep_trip.get(sh)
        sts = stop_times.get(tid, [])
        shp = g.shape(sh)
        seg = 0
        out = []
        for seq, sid, _ in sts:
            s = g.stops.get(sid)
            if not s:
                continue
            x, y = to_xy(s[1], s[2])
            along, d, seg2 = project(shp, x, y, seg, seg + 400)
            if d > 200:      # look along the whole shape once
                along, d, seg2 = project(shp, x, y)
            if d <= 200 and (not out or along >= out[-1][1] - 5):
                out.append((sid, along, seq))
                seg = seg2
        stop_pos[sh] = out

    passages = []      # (route, stop, t, vid, run_no, delay or None, along)
    starts = []        # (route, offset seconds)
    for run_no, (vid, tr, pts, rid, sh, stid, offset) in enumerate(plan):
        if not sh:
            continue
        counts["shape_runs"] += 1
        if stid:
            counts["schedule_runs"] += 1
            starts.append((rid, offset))
        v = D.vehicles[vid]
        shp = g.shape(sh)
        seg = None
        obs = []
        best_s = -1e9
        misses = 0
        for i in pts:
            x, y = v["x"][i], v["y"][i]
            if seg is None:
                along, d, seg = project(shp, x, y)
            else:
                along, d, s2 = project(shp, x, y, seg - 2, seg + 14)
                if d > SHAPE_MAX_M:
                    along, d, s2 = project(shp, x, y, seg - 20, seg + 80)
                if d > SHAPE_MAX_M and misses % 5 == 0:
                    # look along the whole path now and then, not every time
                    along, d, s2 = project(shp, x, y)
                if d <= SHAPE_MAX_M:
                    seg = s2
                    misses = 0
                else:
                    misses += 1
            if d > SHAPE_MAX_M:
                continue
            counts["shape_rows"] += 1
            if along < best_s - 50:
                continue           # GPS drifted backwards
            best_s = max(best_s, along)
            obs.append((v["t"][i], along))
        if len(obs) < 2:
            continue
        sched_times = {}
        if stid:
            base = None
            sd = D.start_time.get(tr, ("", ""))[0]
            try:
                base = day_epoch("%s-%s-%s" % (sd[:4], sd[4:6], sd[6:8]))
            except ValueError:
                base = d0
            for seq, sid, t in stop_times.get(stid, []):
                sched_times.setdefault(sid, base + t)
        j = 0
        for sid, s_k, seq in stop_pos.get(sh, []):
            if s_k < obs[0][1] or s_k > obs[-1][1]:
                continue
            while j + 1 < len(obs) and obs[j + 1][1] < s_k:
                j += 1
            if j + 1 >= len(obs):
                break
            (ta, sa), (tb, sb) = obs[j], obs[j + 1]
            if tb - ta > 300 or sb <= sa:
                continue
            t = ta + (s_k - sa) / (sb - sa) * (tb - ta)
            st = sched_times.get(sid)
            passages.append((rid, sid, t, vid, run_no,
                             None if st is None else t - st, s_k))
    return passages, starts, sched_at, stop_sched_count, plan


# --------------------------------------------------------------------------
# headways, segments, coverage
# --------------------------------------------------------------------------

def sched_headway(times, sod, window=1800):
    """Median gap between scheduled times within +-window of sod."""
    if not times:
        return None
    lo = bisect.bisect_left(times, sod - window)
    hi = bisect.bisect_right(times, sod + window)
    w = times[lo:hi]
    gaps = [b - a for a, b in zip(w, w[1:]) if b > a]
    return med(gaps) if gaps else None


def headways(passages, sched_at, d0, g):
    by = collections.defaultdict(list)
    for rid, sid, t, vid, run, delay, _ in passages:
        by[(rid, sid)].append((t, vid))
    route_stats = collections.defaultdict(lambda: {
        "headways": [], "sched_headways": [], "bunching": 0, "big_gaps": 0,
        "stop_visits": 0})
    events = []
    for (rid, sid), lst in by.items():
        lst.sort()
        rs = route_stats[rid]
        rs["stop_visits"] += len(lst)
        times = sched_at.get((rid, sid))
        for (ta, va), (tb, vb) in zip(lst, lst[1:]):
            if va == vb:
                continue
            gap = tb - ta
            sod = (ta + tb) / 2 - d0
            sh = sched_headway(times, sod) if times else None
            rs["headways"].append(gap)
            if sh:
                rs["sched_headways"].append(sh)
            kind = None
            if gap < BUNCH_S:
                rs["bunching"] += 1
                kind = "bunching"
            elif sh and gap > 2 * sh:
                rs["big_gaps"] += 1
                kind = "big_gap"
            if kind:
                s = g.stops.get(sid, ("", None, None))
                events.append({"type": kind, "route_id": rid,
                               "route": g.routes.get(rid, ("", rid))[1],
                               "stop_id": sid, "stop": s[0],
                               "lat": s[1], "lon": s[2],
                               "time": clock(ta - d0),
                               "gap_min": r1(gap / 60),
                               "scheduled_min": r1(sh / 60) if sh else None})
    return route_stats, events


def segments(passages, d0, g):
    by_run = collections.defaultdict(list)
    for rid, sid, t, vid, run, delay, along in passages:
        by_run[run].append((t, along, sid, rid))
    seg = collections.defaultdict(list)
    seg_len = {}
    seg_routes = collections.defaultdict(set)
    for lst in by_run.values():
        lst.sort()
        for (ta, sa, a, rid), (tb, sb, b, _) in zip(lst, lst[1:]):
            d = sb - sa
            if tb <= ta or d < 50:
                continue
            kmh = d / (tb - ta) * 3.6
            if kmh > 80:
                continue
            hour = int((ta - d0) // 3600)
            seg[(a, b, hour)].append(kmh)
            seg_len[(a, b)] = d
            seg_routes[(a, b)].add(rid)
    hourly = []
    overall = collections.defaultdict(list)
    for (a, b, h), v in seg.items():
        hourly.append({"from_stop": a, "to_stop": b, "hour": h, "n": len(v),
                       "median_kmh": r1(med(v)),
                       "length_m": int(seg_len[(a, b)])})
        if 6 <= h < 22:
            overall[(a, b)].extend(v)
    slow = []
    for (a, b), v in overall.items():
        if len(v) >= 5:
            sa, sb = g.stops.get(a), g.stops.get(b)
            slow.append({"from_stop": a, "from_name": sa[0] if sa else "",
                         "to_stop": b, "to_name": sb[0] if sb else "",
                         "n": len(v), "median_kmh": r1(med(v)),
                         "length_m": int(seg_len[(a, b)]),
                         "routes": len(seg_routes[(a, b)]),
                         "lat": sa[1] if sa else None,
                         "lon": sa[2] if sa else None,
                         "lat2": sb[1] if sb else None,
                         "lon2": sb[2] if sb else None})
    slow.sort(key=lambda r: r["median_kmh"])
    return hourly, slow[:50]


# --------------------------------------------------------------------------
# downtime and the poll log
# --------------------------------------------------------------------------

def load_log(data_dir, day, d0, d1):
    db_path = os.path.join(data_dir, "observatory.sqlite")
    polls, beats = [], []
    if os.path.exists(db_path):
        db = sqlite3.connect(db_path)
        for ft, oc, nveh in db.execute(
                "SELECT fetch_time, outcome, vehicles FROM polls "
                "WHERE ist_date=? ORDER BY rowid", (day,)):
            polls.append((iso_to_epoch(ft), oc, nveh))
        for (ft,) in db.execute("SELECT time FROM heartbeats WHERE "
                                "ist_date=? ORDER BY rowid", (day,)):
            beats.append(iso_to_epoch(ft))
    return polls, beats


def iso_to_epoch(s):
    return int(dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z").timestamp())


def intervals(points, bad, d0, min_gap):
    """Merge consecutive bad polls into intervals (start, end in seconds of
    day); points is a sorted list of (t, is_bad)."""
    out = []
    start = None
    for t, b in points:
        if b and start is None:
            start = t
        elif not b and start is not None:
            if t - start >= min_gap:
                out.append((start - d0, t - d0))
            start = None
    if start is not None and points and points[-1][0] - start >= min_gap:
        out.append((start - d0, points[-1][0] - d0))
    return out


def downtime(polls, beats, d0, d1, silences):
    feed = intervals([(t, oc != "ok") for t, oc, _ in polls], True, d0, 60)
    collector = []
    prev = d0
    for t in beats + [min(d1, int(time.time()))]:
        if t - prev > 150:
            collector.append((prev - d0, t - d0))
        prev = t
    by_hour = collections.Counter(int(a // 3600) for _, a, _ in silences)
    return {
        "feed": [{"from": clock(a), "to": clock(b), "minutes": r1((b - a) /
                                                                  60)}
                 for a, b in feed],
        "feed_minutes": r1(sum(b - a for a, b in feed) / 60),
        "collector": [{"from": clock(a), "to": clock(b),
                       "minutes": r1((b - a) / 60)} for a, b in collector],
        "collector_minutes": r1(sum(b - a for a, b in collector) / 60),
        "bus_silences_over_10_min": len(silences),
        "bus_silences_by_hour": [by_hour.get(h, 0) for h in range(24)],
    }


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def write_csv(path, rows, fields=None):
    if not rows:
        fields = fields or ["empty"]
    fields = fields or list(rows[0].keys())
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def process_day(data_dir, day, gtfs_path, log=print):
    T0 = time.time()
    d0 = day_epoch(day)
    d1 = d0 + 86400
    out_dir = os.path.join(data_dir, "processed", day)
    os.makedirs(out_dir, exist_ok=True)
    g = GTFS(gtfs_path)
    polls, beats = load_log(data_dir, day, d0, d1)
    ok_times = [t for t, oc, _ in polls if oc == "ok"]
    poll_times = [t for t, _, _ in polls]

    def feed_ok_at(a, b):
        """Share of polls between a and b that were ok (1 if no log)."""
        n = bisect.bisect_right(poll_times, b) - \
            bisect.bisect_left(poll_times, a)
        if n == 0:
            return 1.0 if not polls else 0.0
        k = bisect.bisect_right(ok_times, b) - bisect.bisect_left(ok_times, a)
        return k / n

    D = read_day(data_dir, day, d0, d1)
    log("read %d rows for %d buses in %.0f s" % (
        D.counts["rows"], len(D.vehicles), time.time() - T0))
    clean(D)
    slots, by_op, by_route, vehicles, grid, silences = \
        fleet_and_vehicles(D, g, d0, feed_ok_at)
    counts = collections.Counter()
    passages, starts, sched_at, stop_sched_count, plan = match_and_pass(
        D, g, d0, counts, log)
    route_stats, events = headways(passages, sched_at, d0, g)
    seg_hourly, slow = segments(passages, d0, g)

    # ---- fleet tables
    ops = sorted({o for s in by_op.values() for o in s})
    fleet = []
    for s in range(96):
        row = {"slot": clock(s * SLOT_S), "buses": len(slots.get(s, ()))}
        for o in ops:
            row[o] = len(by_op.get(s, {}).get(o, ()))
        fleet.append(row)
    write_csv(os.path.join(out_dir, "fleet_15min.csv"), fleet,
              ["slot", "buses"] + ops)
    fr = [{"route_id": r, "route": g.routes.get(r, ("", r))[1],
           "slot": clock(s * SLOT_S), "buses": len(v)}
          for (r, s), v in sorted(by_route.items())]
    write_csv(os.path.join(out_dir, "fleet_route_15min.csv"), fr,
              ["route_id", "route", "slot", "buses"])

    def mean_fleet(ranges):
        v = [len(slots.get(s, ())) for s in range(96)
             if any(a <= s * SLOT_S < b for a, b in ranges)]
        return r1(sum(v) / len(v)) if v else None
    peak = mean_fleet(PEAKS)
    offpeak = mean_fleet([(6 * 3600, 8 * 3600), (11 * 3600, 17 * 3600),
                          (20 * 3600, 22 * 3600)])
    night = mean_fleet([(0, 6 * 3600), (22 * 3600, 24 * 3600)])

    # ---- vehicles
    vehicles.sort(key=lambda r: -r["km"])
    write_csv(os.path.join(out_dir, "vehicles.csv"), vehicles)

    # ---- routes
    observed_routes = collections.Counter()
    obs_trips = collections.defaultdict(set)
    for vid, tr, pts, rid, sh, stid, off in plan:
        observed_routes[rid] += 1
        obs_trips[rid].add(tr)
    start_off = collections.defaultdict(list)
    for rid, off in starts:
        start_off[rid].append(off)
    delays = collections.defaultdict(list)
    run_km = collections.defaultdict(lambda: [0.0, 0.0])
    by_run = collections.defaultdict(list)
    for rid, sid, t, vid, run, delay, along in passages:
        if delay is not None and abs(delay) < 3 * 3600:
            delays[rid].append(delay)
        by_run[(rid, run)].append((t, along))
    for (rid, run), lst in by_run.items():
        lst.sort()
        if len(lst) >= 2 and lst[-1][0] > lst[0][0]:
            run_km[rid][0] += max(0, lst[-1][1] - lst[0][1])
            run_km[rid][1] += lst[-1][0] - lst[0][0]
    routes = []
    for rid in sorted(set(g.routes) | set(observed_routes),
                      key=lambda r: (r not in observed_routes, r)):
        info = g.routes.get(rid)
        rs = route_stats.get(rid, {})
        d = delays.get(rid, [])
        so = start_off.get(rid, [])
        dist_m, secs = run_km.get(rid, (0, 0))
        hw = rs.get("headways", [])
        routes.append({
            "route_id": rid, "route": info[1] if info else "",
            "operator": info[0] if info else "unknown",
            "description": info[2] if info else "",
            "in_timetable": bool(info),
            "scheduled_trips": len(g.trips_by_route.get(rid, ())),
            "observed_trips": len(obs_trips.get(rid, ())),
            "buses": len({v for (r, s), vs in by_route.items() if r == rid
                          for v in vs}),
            "median_headway_min": r1(med(hw) / 60) if hw else None,
            "scheduled_headway_min": r1(med(rs["sched_headways"]) / 60)
            if rs.get("sched_headways") else None,
            "bunching": rs.get("bunching", 0),
            "big_gaps": rs.get("big_gaps", 0),
            "bunching_per_100_headways": r1(100.0 * rs["bunching"] / len(hw))
            if hw else None,
            "mean_speed_kmh": r1(dist_m / secs * 3.6) if secs > 600 else None,
            "median_start_offset_min": r1(med(so) / 60) if so else None,
            "median_stop_delay_min": r1(med(d) / 60) if d else None,
            "on_time_pct": r1(100.0 * sum(ON_TIME[0] <= x <= ON_TIME[1]
                                          for x in d) / len(d)) if d else None,
        })
    write_csv(os.path.join(out_dir, "routes.csv"), routes)

    # ---- stops and coverage
    stop_visits = collections.Counter(p[1] for p in passages)
    stop_routes = collections.defaultdict(set)
    for p in passages:
        stop_routes[p[1]].add(p[0])
    stops = []
    for sid, (name, la, lo) in g.stops.items():
        stops.append({"stop_id": sid, "name": name, "lat": la, "lon": lo,
                      "scheduled_visits": stop_sched_count.get(sid, 0),
                      "observed_visits": stop_visits.get(sid, 0),
                      "routes_seen": len(stop_routes.get(sid, ()))})
    write_csv(os.path.join(out_dir, "stops.csv"), stops)
    sched_routes = {r for r in g.routes if g.trips_by_route.get(r)}
    never = sorted(r for r in sched_routes if r not in observed_routes)
    unserved = [s for s in stops if s["scheduled_visits"] and
                not s["observed_visits"]]

    # ---- segments, events, speed grid
    write_csv(os.path.join(out_dir, "segments_hourly.csv"), seg_hourly,
              ["from_stop", "to_stop", "hour", "n", "median_kmh", "length_m"])
    write_csv(os.path.join(out_dir, "slow_segments.csv"), slow)
    write_csv(os.path.join(out_dir, "headway_events.csv"), events,
              ["type", "route_id", "route", "stop_id", "stop", "lat", "lon",
               "time", "gap_min", "scheduled_min"])
    grid_rows = [{"lat": r1(c[0], 3), "lon": r1(c[1], 3), "hour": h,
                  "n": len(v), "median_kmh": r1(med(v))}
                 for (c, h), v in grid.items() if len(v) >= 5]
    write_csv(os.path.join(out_dir, "speed_grid_hourly.csv"), grid_rows,
              ["lat", "lon", "hour", "n", "median_kmh"])

    # ---- downtime
    dtm = downtime(polls, beats, d0, d1, silences)
    sil = sorted(silences, key=lambda s: s[1] - s[2])[:200]
    dtm["longest_bus_silences"] = [
        {"vehicle": D.label.get(v, v), "from": clock(a), "to": clock(b),
         "minutes": r1((b - a) / 60)} for v, a, b in sil]
    with open(os.path.join(out_dir, "downtime.json"), "w") as fh:
        json.dump(dtm, fh, indent=1)

    # ---- quality and summary
    c = D.counts
    n_polls = len(polls)
    allstarts = [o for _, o in starts]
    alldelays = [x for d in delays.values() for x in d]
    quality = {
        "polls": n_polls,
        "polls_ok_pct": r1(100.0 * sum(1 for p in polls if p[1] == "ok") /
                           n_polls) if n_polls else None,
        "poll_outcomes": dict(collections.Counter(p[1] for p in polls)),
        "rows_read": c["rows"], "rows_kept": c["kept"],
        "dropped": {"duplicate": c["duplicate"], "gps_jump": c["gps_jump"],
                    "outside_ncr": c["outside_ncr"],
                    "unreadable": c["unreadable"],
                    "zero_position": c["zero_position"]},
        "damaged_raw_files": c["damaged_files"],
        "rows_with_route_in_timetable_pct":
            r1(100.0 * counts["route_rows"] / counts["run_rows"])
            if counts["run_rows"] else None,
        "rows_on_route_shape_pct":
            r1(100.0 * counts["shape_rows"] / counts["run_rows"])
            if counts["run_rows"] else None,
        "trips": counts["runs"],
        "trips_matched_to_shape_pct":
            r1(100.0 * counts["shape_runs"] / counts["runs"])
            if counts["runs"] else None,
        "trips_matched_to_timetable_pct":
            r1(100.0 * counts["schedule_runs"] / counts["runs"])
            if counts["runs"] else None,
        "trip_id_note": "Live trip ids (route_HH_MM_n) differ from the "
                        "timetable's (route_FULL_HH_MM); trips are matched to "
                        "the nearest scheduled start on the same route "
                        "within 30 minutes.",
        "speed_note": "The feed's own speed field does not track movement, so "
                      "all speeds here come from positions and times.",
    }
    km = sum(v["km"] for v in vehicles)
    peak_slot = max(range(96), key=lambda s: len(slots.get(s, ())))
    summary = {
        "day": day, "generated": dt.datetime.now(
            dt.timezone(dt.timedelta(seconds=IST_OFFSET))).isoformat(
            timespec="seconds"),
        "attribution": ATTRIBUTION,
        "timetable_version": g.feed_version,
        "buses_seen": len(vehicles),
        "buses_by_operator": dict(collections.Counter(v["operator"]
                                                      for v in vehicles)),
        "peak_buses": len(slots.get(peak_slot, ())),
        "peak_slot": clock(peak_slot * SLOT_S),
        "mean_buses_peak": peak, "mean_buses_offpeak": offpeak,
        "mean_buses_night": night,
        "bus_km": round(km),
        "median_km_per_bus": r1(med([v["km"] for v in vehicles])),
        "median_active_hours": r1(med([v["active_hours"] for v in vehicles]),
                                  2),
        "routes_observed": len([r for r in observed_routes
                                if r in g.routes]),
        "routes_scheduled": len(sched_routes),
        "routes_scheduled_not_seen": len(never),
        "live_routes_not_in_timetable": len([r for r in observed_routes
                                             if r not in g.routes]),
        "stops_scheduled": sum(1 for s in stops if s["scheduled_visits"]),
        "stops_with_no_bus_seen": len(unserved),
        "stop_passages": len(passages),
        "bunching_events": sum(1 for e in events if e["type"] == "bunching"),
        "big_gaps": sum(1 for e in events if e["type"] == "big_gap"),
        "median_start_offset_min": r1(med(allstarts) / 60)
        if allstarts else None,
        "median_stop_delay_min": r1(med(alldelays) / 60)
        if alldelays else None,
        "on_time_pct": r1(100.0 * sum(ON_TIME[0] <= x <= ON_TIME[1]
                                      for x in alldelays) / len(alldelays))
        if alldelays else None,
        "downtime": {k: dtm[k] for k in ("feed_minutes", "collector_minutes",
                                         "bus_silences_over_10_min")},
        "quality": quality,
        "processing_seconds": round(time.time() - T0),
    }
    with open(os.path.join(out_dir, "coverage.json"), "w") as fh:
        json.dump({"routes_scheduled_not_seen": [
            {"route_id": r, "route": g.routes[r][1],
             "description": g.routes[r][2]} for r in never],
            "live_routes_not_in_timetable": sorted(
                r for r in observed_routes if r not in g.routes),
            "stops_with_no_bus_seen": [
                {k: s[k] for k in ("stop_id", "name", "lat", "lon",
                                   "scheduled_visits")} for s in unserved]},
            fh, indent=1)
    with open(os.path.join(out_dir, "summary.json"), "w") as fh:
        json.dump(summary, fh, indent=1)
    log("processed %s in %d s: %d buses, %d stop passages" % (
        day, summary["processing_seconds"], len(vehicles), len(passages)))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.environ.get("DBO_DATA_DIR", "data"))
    ap.add_argument("--day", required=True)
    ap.add_argument("--gtfs", default=os.environ.get("DBO_GTFS"),
                    help="static GTFS zip or folder (or set DBO_GTFS)")
    a = ap.parse_args(argv)
    if not a.gtfs:
        print("Set DBO_GTFS to the static GTFS zip (see README).",
              file=sys.stderr)
        return 2
    process_day(a.data, a.day, a.gtfs, log=lambda s: print(s, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
