"""Read the static GTFS (zip or unpacked folder) with the standard library
only, keeping memory small enough for a phone.

Only what the nightly processing needs is kept:
  routes   route_id -> (agency_id, short_name, desc)
  trips    trip_id -> (route_id, shape_id, direction_id, headsign)
  stops    stop_id -> (name, lat, lon)
  shapes   loaded on demand, as local x/y metres
  stop_times for chosen trips: trip_id -> [(seq, stop_id, arrival_s)]
  scheduled times by (route_id, stop_id): sorted seconds after midnight
"""

import array
import csv
import io
import math
import os
import zipfile

LAT0, LON0 = 28.6, 77.2
KX = 111320.0 * math.cos(math.radians(LAT0))
KY = 110540.0


def to_xy(lat, lon):
    return (lon - LON0) * KX, (lat - LAT0) * KY


def hms(s):
    """'25:10:00' -> seconds; GTFS times can pass 24:00."""
    try:
        h, m, x = s.split(":")
        return int(h) * 3600 + int(m) * 60 + int(x)
    except (ValueError, AttributeError):
        return None


class GTFS:
    def __init__(self, path):
        self.path = path
        self._zip = zipfile.ZipFile(path) if path.endswith(".zip") else None
        self.agency_names = {}
        for r in self._rows("agency.txt"):
            self.agency_names[r.get("agency_id", "")] = r.get("agency_name",
                                                              "")
        self.routes = {}
        for r in self._rows("routes.txt"):
            self.routes[r["route_id"]] = (r.get("agency_id", ""),
                                          r.get("route_short_name") or
                                          r.get("route_long_name", ""),
                                          r.get("route_desc", ""))
        self.trips = {}
        self.trips_by_route = {}
        for r in self._rows("trips.txt"):
            self.trips[r["trip_id"]] = (r["route_id"], r.get("shape_id", ""),
                                        r.get("direction_id", ""),
                                        r.get("trip_headsign", ""))
            self.trips_by_route.setdefault(r["route_id"], []).append(
                r["trip_id"])
        self.stops = {}
        for r in self._rows("stops.txt"):
            try:
                self.stops[r["stop_id"]] = (r.get("stop_name", ""),
                                            float(r["stop_lat"]),
                                            float(r["stop_lon"]))
            except (KeyError, ValueError):
                pass
        self._shape_cache = {}
        self.feed_version = ""
        for r in self._rows("feed_info.txt"):
            self.feed_version = r.get("feed_version", "")

    def _open(self, name):
        if self._zip:
            for n in self._zip.namelist():
                if n.split("/")[-1] == name and not n.startswith("__MACOSX"):
                    return io.TextIOWrapper(self._zip.open(n),
                                            encoding="utf-8-sig")
            return None
        p = os.path.join(self.path, name)
        return open(p, encoding="utf-8-sig") if os.path.exists(p) else None

    def _rows(self, name):
        fh = self._open(name)
        if fh is None:
            return
        with fh:
            for r in csv.DictReader(fh):
                yield r

    def load_shapes(self, shape_ids):
        """Shape points as (array x, array y, array cumulative metres)."""
        want = set(shape_ids) - set(self._shape_cache)
        if not want:
            return
        pts = {}
        for r in self._rows("shapes.txt"):
            sid = r["shape_id"]
            if sid in want:
                pts.setdefault(sid, []).append(
                    (int(r["shape_pt_sequence"]), float(r["shape_pt_lat"]),
                     float(r["shape_pt_lon"])))
        for sid, p in pts.items():
            p.sort()
            xs, ys, cum = array.array("d"), array.array("d"), \
                array.array("d")
            total = 0.0
            for i, (_, la, lo) in enumerate(p):
                x, y = to_xy(la, lo)
                if i:
                    total += math.hypot(x - xs[-1], y - ys[-1])
                xs.append(x)
                ys.append(y)
                cum.append(total)
            self._shape_cache[sid] = (xs, ys, cum)

    def shape(self, sid):
        return self._shape_cache.get(sid)

    def stop_times(self, trip_ids, routes=None, with_stop_counts=False):
        """trip_id -> list of (seq, stop_id, arrival_seconds) for the chosen
        trips; (route_id, stop_id) -> sorted array of scheduled seconds for
        every trip of the chosen routes (for scheduled headways); and, if
        asked, how many scheduled visits each stop has in the whole
        timetable."""
        import collections
        trip_ids = set(trip_ids)
        if routes is None:
            routes = {self.trips[t][0] for t in trip_ids if t in self.trips}
        routes = set(routes)
        route_of = self.trips
        per_trip = {}
        sched = {}
        stop_count = collections.Counter()
        for r in self._rows("stop_times.txt"):
            tid = r["trip_id"]
            sid = r["stop_id"]
            if with_stop_counts:
                stop_count[sid] += 1
            info = route_of.get(tid)
            if info is None or info[0] not in routes:
                continue
            t = hms(r.get("arrival_time") or r.get("departure_time"))
            if t is None:
                continue
            key = (info[0], sid)
            a = sched.get(key)
            if a is None:
                a = sched[key] = array.array("i")
            a.append(t)
            if tid in trip_ids:
                per_trip.setdefault(tid, []).append(
                    (int(r["stop_sequence"]), sid, t))
        for v in per_trip.values():
            v.sort()
        for k in sched:
            sched[k] = array.array("i", sorted(sched[k]))
        if with_stop_counts:
            return per_trip, sched, stop_count
        return per_trip, sched


def project(shape, x, y, lo=0, hi=None):
    """Nearest point on the shape polyline between segments lo..hi.
    Returns (distance along shape in m, distance from shape in m, segment)."""
    xs, ys, cum = shape
    n = len(xs)
    if n < 2:
        return 0.0, float("inf"), 0
    hi = n - 1 if hi is None else min(hi, n - 1)
    lo = max(0, lo)
    best = (float("inf"), 0.0, lo)
    for i in range(lo, hi):
        ax, ay, bx, by = xs[i], ys[i], xs[i + 1], ys[i + 1]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        f = 0.0 if L2 == 0 else max(0.0, min(1.0, ((x - ax) * dx +
                                                    (y - ay) * dy) / L2))
        px, py = ax + f * dx, ay + f * dy
        d2 = (x - px) ** 2 + (y - py) ** 2
        if d2 < best[0]:
            best = (d2, cum[i] + f * math.sqrt(L2), i)
    return best[1], math.sqrt(best[0]), best[2]
