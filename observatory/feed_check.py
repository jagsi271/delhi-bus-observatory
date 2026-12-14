"""Phase 0 feed check for the Delhi Bus Observatory.

Fetches the GTFS-realtime VehiclePositions feed a few times, tries the static
GTFS download, and writes a short report. The API key is read only from an
environment variable. It is never printed, written to a file or put in the
report: every address in the output is shown without its query string, and any
text that might hold the key is passed through redact() first.

Usage:  python -m observatory.feed_check [--polls 5] [--gap 30] [--out report]
"""

import argparse
import datetime as dt
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from observatory.gtfsrt import DecodeError, parse_feed

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "..", "config", "source.json")
USER_AGENT = "delhi-bus-observatory-feed-check/0.1 (non-commercial research)"
NCR_BOX = {"lat_min": 28.2, "lat_max": 29.0, "lon_min": 76.8, "lon_max": 77.6}
FIELDS = ["vehicle_id", "label", "license_plate", "trip_id", "route_id",
          "start_date", "start_time", "latitude", "longitude", "speed",
          "bearing", "odometer", "timestamp", "stop_id",
          "current_stop_sequence", "current_status", "occupancy_status"]

_SECRETS = []


def redact(text):
    if text is None:
        return None
    text = str(text)
    for s in _SECRETS:
        if s:
            text = text.replace(s, "***")
    return text


def safe_url(url):
    """Scheme, host and path only. Never the query string."""
    p = urllib.parse.urlsplit(url)
    return redact("%s://%s%s" % (p.scheme, p.netloc, p.path))


def with_key(url, param, key):
    p = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
    q = [(k, v) for k, v in q if k != param] + [(param, key)]
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path,
                                    urllib.parse.urlencode(q), p.fragment))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def fetch(url, timeout, key_param=None, max_hops=6, key_header=None,
          key=None):
    """GET url, following redirects by hand so each hop can be recorded.

    Returns dict: hops (list of {status, url}), status, final_url, bytes,
    content_type, body (bytes or None), error (str or None),
    key_kept_on_redirect (bool or None).
    """
    hops = []
    out = {"hops": hops, "status": None, "final_url": safe_url(url),
           "bytes": 0, "content_type": None, "body": None, "error": None,
           "key_kept_on_redirect": None, "seconds": None}
    t0 = time.time()
    current = url
    origin_host = urllib.parse.urlsplit(url).netloc
    for _ in range(max_hops):
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
        # The key header goes only to the host we were asked to call, never
        # to a host a redirect points at.
        if key_header and key and \
                urllib.parse.urlsplit(current).netloc == origin_host:
            headers[key_header] = key
        req = urllib.request.Request(current, headers=headers)
        try:
            resp = _OPENER.open(req, timeout=timeout)
            status = resp.status
            body = resp.read()
            headers = resp.headers
        except urllib.error.HTTPError as e:
            status = e.code
            headers = e.headers
            try:
                body = e.read()
            except Exception:
                body = b""
        except Exception as e:  # DNS, TLS, timeout, refused
            out["error"] = redact("%s: %s" % (type(e).__name__, e))
            out["seconds"] = round(time.time() - t0, 2)
            return out
        hops.append({"status": status, "url": safe_url(current)})
        if status in (301, 302, 303, 307, 308) and headers.get("Location"):
            nxt = urllib.parse.urljoin(current, headers["Location"])
            if key_param:
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(nxt).query)
                out["key_kept_on_redirect"] = key_param in q
            elif key_header:
                out["key_kept_on_redirect"] = (
                    urllib.parse.urlsplit(nxt).netloc == origin_host)
            current = nxt
            continue
        out.update(status=status, final_url=safe_url(current), bytes=len(body),
                   content_type=headers.get("Content-Type"), body=body)
        out["seconds"] = round(time.time() - t0, 2)
        return out
    out["error"] = "too many redirects"
    out["seconds"] = round(time.time() - t0, 2)
    return out


def keyed_fetch(cfg, url, key, timeout):
    """Fetch url sending the key the way config says: header or query."""
    if cfg.get("key_header"):
        return fetch(url, timeout, key_header=cfg["key_header"], key=key)
    return fetch(with_key(url, cfg["key_query_param"], key), timeout,
                 key_param=cfg["key_query_param"])


def text_snippet(body, n=240):
    if not body:
        return None
    head = body[:n]
    printable = sum(32 <= b < 127 or b in (9, 10, 13) for b in head)
    if printable < 0.9 * len(head):
        return None
    return redact(re.sub(r"\s+", " ", head.decode("utf-8", "replace")).strip())


def iso(ts):
    if not ts:
        return None
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone(
        dt.timezone(dt.timedelta(hours=5, minutes=30))).strftime(
        "%Y-%m-%d %H:%M:%S IST")


def poll_once(cfg, key, timeout):
    t_fetch = time.time()
    r = keyed_fetch(cfg, cfg["realtime_vehicle_positions_url"], key, timeout)
    rec = {"fetched_at": iso(t_fetch), "status": r["status"],
           "hops": r["hops"], "final_url": r["final_url"],
           "bytes": r["bytes"], "content_type": r["content_type"],
           "seconds": r["seconds"], "error": r["error"],
           "key_kept_on_redirect": r["key_kept_on_redirect"],
           "decoded": False}
    vehicles = []
    if r["body"] and r["status"] == 200:
        try:
            header, vehicles, counts = parse_feed(r["body"])
            ts = [v["timestamp"] for v in vehicles if v.get("timestamp")]
            rec.update(decoded=True, gtfs_rt_version=header.get(
                "gtfs_realtime_version"), header_timestamp=header.get(
                "timestamp"), header_time=iso(header.get("timestamp")),
                entities=counts["entities"], vehicles=len(vehicles),
                trip_updates=counts["trip_updates"], alerts=counts["alerts"],
                newest_vehicle_time=iso(max(ts)) if ts else None,
                oldest_vehicle_time=iso(min(ts)) if ts else None,
                feed_age_seconds=(round(t_fetch - header["timestamp"])
                                  if header.get("timestamp") else None),
                newest_bus_age_seconds=(round(t_fetch - max(ts))
                                        if ts else None),
                share_bus_older_than_10_min_pct=(round(100.0 * sum(
                    1 for x in ts if t_fetch - x > 600) / len(ts), 1)
                    if ts else None))
        except DecodeError as e:
            rec["decode_error"] = str(e)
    if not rec["decoded"]:
        rec["body_starts_with"] = text_snippet(r["body"])
    rec["final_url"] = rec["final_url"] + (
        _query_hint(cfg["realtime_vehicle_positions_url"])
        if cfg.get("key_header") else "")
    return rec, vehicles


def tracking(poll_vehicles):
    """How positions change for the same bus between tries."""
    adv, moved, same_ts, gaps, n = 0, 0, 0, [], 0
    for a, b in zip(poll_vehicles, poll_vehicles[1:]):
        ia = {v.get("vehicle_id") or v.get("entity_id"): v for v in a}
        for v in b:
            k = v.get("vehicle_id") or v.get("entity_id")
            if k not in ia:
                continue
            n += 1
            p = ia[k]
            if v.get("timestamp") and p.get("timestamp"):
                if v["timestamp"] > p["timestamp"]:
                    adv += 1
                    gaps.append(v["timestamp"] - p["timestamp"])
                else:
                    same_ts += 1
            if (v.get("latitude"), v.get("longitude")) != (
                    p.get("latitude"), p.get("longitude")):
                moved += 1
    if not n:
        return None
    gaps.sort()
    return {"bus_pairs_compared": n,
            "share_with_newer_timestamp_pct": round(100.0 * adv / n, 1),
            "share_with_new_position_pct": round(100.0 * moved / n, 1),
            "median_seconds_between_bus_updates": gaps[len(gaps) // 2]
            if gaps else None}


def field_population(vehicles):
    n = len(vehicles) or 1
    return {f: round(100.0 * sum(1 for v in vehicles
                                 if v.get(f) not in (None, "")) / n, 1)
            for f in FIELDS}


def describe_vehicles(vehicles):
    out = {"vehicles": len(vehicles)}
    if not vehicles:
        return out
    ids = [v.get("vehicle_id") or v.get("entity_id") for v in vehicles]
    out["distinct_vehicle_ids"] = len(set(ids))
    lats = [v["latitude"] for v in vehicles if "latitude" in v]
    lons = [v["longitude"] for v in vehicles if "longitude" in v]
    inside = sum(1 for v in vehicles if "latitude" in v and
                 NCR_BOX["lat_min"] <= v["latitude"] <= NCR_BOX["lat_max"] and
                 NCR_BOX["lon_min"] <= v["longitude"] <= NCR_BOX["lon_max"])
    out["share_inside_delhi_box_pct"] = round(100.0 * inside / len(vehicles), 1)
    if lats:
        out["lat_range"] = [round(min(lats), 3), round(max(lats), 3)]
        out["lon_range"] = [round(min(lons), 3), round(max(lons), 3)]
    speeds = sorted(v["speed"] for v in vehicles if "speed" in v)
    if speeds:
        out["speed_median"] = round(speeds[len(speeds) // 2], 2)
        out["speed_max"] = round(speeds[-1], 2)
        out["share_speed_zero_pct"] = round(
            100.0 * sum(1 for s in speeds if s == 0) / len(speeds), 1)
    routes = {v["route_id"] for v in vehicles if v.get("route_id")}
    trips = {v["trip_id"] for v in vehicles if v.get("trip_id")}
    out["distinct_route_ids"] = len(routes)
    out["distinct_trip_ids"] = len(trips)
    if routes:
        out["route_id_examples"] = sorted(routes)[:5]
    labels = [v.get("label") or v.get("license_plate") for v in vehicles
              if v.get("label") or v.get("license_plate")]
    if labels:
        out["label_examples"] = sorted(set(labels))[:3]
    return out


def check_static(cfg, key, timeout):
    results = []
    for url in cfg.get("static_gtfs_urls", []):
        for use_key in (True, False):
            r = keyed_fetch(cfg, url, key, timeout) if use_key else \
                fetch(url, timeout)
            rec = {"url": safe_url(url) + _query_hint(url),
                   "with_key": use_key,
                   "status": r["status"], "hops": r["hops"],
                   "bytes": r["bytes"], "content_type": r["content_type"],
                   "error": r["error"]}
            body = r["body"]
            if body and body[:2] == b"PK":
                try:
                    z = zipfile.ZipFile(io.BytesIO(body))
                    files = {}
                    for name in z.namelist():
                        if name.endswith(".txt"):
                            with z.open(name) as fh:
                                files[name] = max(sum(1 for _ in fh) - 1, 0)
                    rec["gtfs_files_rows"] = files
                except zipfile.BadZipFile:
                    rec["zip_error"] = "not a valid zip"
            elif body:
                rec["body_starts_with"] = text_snippet(body)
            results.append(rec)
            if rec.get("gtfs_files_rows") or use_key and rec["status"] in (
                    200, 401, 403, 404):
                break
        if any(x.get("gtfs_files_rows") for x in results):
            break
    return results


def _query_hint(url):
    """Show a query string only when the key is not sent in it."""
    q = urllib.parse.urlsplit(url).query
    return redact("?" + q) if q else ""


URL_RE = re.compile(r"""["'`]((?:https?://|/)[A-Za-z0-9_\-./{}:%]{3,200})(?:[?#][^"'`\s]{0,200})?["'`]""")
HINT_RE = re.compile(r"gtfs|realtime|vehicle|\.pb\b|\.zip|static|feed|api/", re.I)


def discover(cfg, timeout):
    """List feed-like addresses mentioned by the Transport Stack web app.

    Reads only the public page and the scripts it loads from the same site.
    Sends no key. Returns addresses without query strings.
    """
    found = {}
    for page in cfg.get("discovery_pages", []):
        r = fetch(page, timeout)
        entry = {"status": r["status"], "error": r["error"], "addresses": []}
        found[safe_url(page)] = entry
        if not r["body"]:
            continue
        html = r["body"].decode("utf-8", "replace")
        host = urllib.parse.urlsplit(page).netloc
        scripts = re.findall(r"<script[^>]+src=[\"']([^\"']+)", html)
        texts = [html]
        for s in scripts[:15]:
            su = urllib.parse.urljoin(page, s)
            if urllib.parse.urlsplit(su).netloc != host:
                continue
            sr = fetch(su, timeout)
            if sr["body"]:
                texts.append(sr["body"].decode("utf-8", "replace"))
        seen = set()
        for t in texts:
            for m in URL_RE.findall(t):
                if not HINT_RE.search(m):
                    continue
                clean = m.split("?")[0].split("#")[0]
                if clean.startswith("/"):
                    clean = "https://%s%s" % (host, clean)
                if clean not in seen and len(seen) < 60:
                    seen.add(clean)
        entry["addresses"] = sorted(redact(a) for a in seen)
    return found


def verdict(key_present, reach, polls):
    if not key_present:
        return ("NO KEY", "The OTD_API_KEY secret is not set in this repo, "
                "so the feed was not called.")
    ok = [p for p in polls if p["decoded"] and p.get("vehicles")]
    if ok:
        return ("KEY WORKS", "The API accepted the key and returned live bus "
                "positions in %d of %d tries." % (len(ok), len(polls)))
    decoded = [p for p in polls if p["decoded"]]
    if decoded:
        return ("KEY ACCEPTED, FEED EMPTY", "The API accepted the key but the "
                "feed held no buses at the time of the check.")
    statuses = [p["status"] for p in polls]
    errors = [p["error"] for p in polls if p["error"]]
    reachable = [r for r in reach if r["status"]]
    if not reachable and len(errors) == len(polls):
        return ("CAN'T REACH THE SITE", "None of the sites answered from "
                "GitHub's servers, so nothing can be said about the key yet.")
    if any(s in (401, 403) for s in statuses):
        return ("KEY REFUSED OR BLOCKED", "The site answered but refused the "
                "feed request (HTTP %s). The text it sent back, below, says "
                "whether it is the key." % sorted(set(s for s in statuses
                                                       if s)))
    if any(s == 404 for s in statuses):
        return ("OLD ADDRESS GONE", "The site answered, but the old feed "
                "address no longer exists (HTTP 404). The key can only be "
                "tested once the new address is known.")
    return ("UNCLEAR", "The site answered but sent no bus feed. Details "
            "below.")


def render(report):
    L = []
    a = L.append
    a("# Delhi Bus Observatory: feed check")
    a("")
    a("Run at %s. %s" % (report["run_at"], report["attribution"]))
    a("")
    a("## Result: %s" % report["verdict"][0])
    a("")
    a(report["verdict"][1])
    a("")
    a("## Can GitHub's servers reach the sites (no key sent)?")
    a("")
    for r in report["reachability"]:
        a("- %s: %s" % (r["url"], r["status"] or r["error"]))
    a("")
    a("## Realtime feed, %d tries" % len(report["polls"]))
    a("")
    a("| # | time | HTTP | bytes | buses | feed timestamp | feed age (s) | buses silent >10 min |")
    a("|---|---|---|---|---|---|---|---|")
    for i, p in enumerate(report["polls"], 1):
        a("| %d | %s | %s | %s | %s | %s | %s | %s |" % (
            i, p["fetched_at"], p["status"] or p["error"], p["bytes"],
            p.get("vehicles", "-"), p.get("header_time", "-"),
            p.get("feed_age_seconds", "-"),
            ("%s%%" % p["share_bus_older_than_10_min_pct"])
            if p.get("share_bus_older_than_10_min_pct") is not None else "-"))
    a("")
    first = report["polls"][0] if report["polls"] else {}
    if first.get("final_url"):
        a("Feed address: %s" % first["final_url"])
        a("")
    if first.get("hops") and len(first["hops"]) > 1:
        a("Redirects: " + " -> ".join("%s (%s)" % (h["url"], h["status"])
                                      for h in first["hops"]))
        if first.get("key_kept_on_redirect") is not None:
            a("Key still attached after redirect: %s" %
              first["key_kept_on_redirect"])
        a("")
    for p in report["polls"]:
        if p.get("body_starts_with"):
            a("The site's reply began: `%s`" % p["body_starts_with"])
            a("")
            break
    a("Feed timestamps advance between tries: %s" %
      report.get("timestamps_advance"))
    a("")
    if report.get("fields"):
        a("## Fields filled (share of buses, last good try)")
        a("")
        for f, pct in report["fields"].items():
            a("- %s: %s%%" % (f, pct))
        a("")
        a("## About the buses")
        a("")
        for k, v in report["vehicle_summary"].items():
            a("- %s: %s" % (k, v))
        a("")
        if report.get("tracking"):
            a("## Same bus across tries")
            a("")
            for k, v in report["tracking"].items():
                a("- %s: %s" % (k, v))
            a("")
    a("## Static GTFS download")
    a("")
    for s in report["static"]:
        line = "- %s (%s): %s, %s bytes" % (
            s["url"], "with key" if s["with_key"] else "no key",
            s["status"] or s["error"], s["bytes"])
        if s.get("gtfs_files_rows"):
            line += ", files: " + ", ".join(
                "%s %d rows" % kv for kv in sorted(s["gtfs_files_rows"].items()))
        a(line)
        if s.get("body_starts_with"):
            a("  - reply began: `%s`" % s["body_starts_with"])
    a("")
    if report["discovery"]:
        a("## Feed-like addresses mentioned by the Transport Stack site")
        a("")
    for page, d in report["discovery"].items():
        a("- %s: %s" % (page, d["status"] or d["error"]))
        for addr in d["addresses"]:
            a("  - %s" % addr)
    a("")
    return redact("\n".join(L))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--polls", type=int, default=5)
    ap.add_argument("--gap", type=float, default=30)
    ap.add_argument("--out", default="feed-check-report")
    ap.add_argument("--config", default=CONFIG)
    args = ap.parse_args(argv)

    with open(args.config) as fh:
        cfg = json.load(fh)
    key = os.environ.get(cfg["key_env_var"], "").strip()
    if key:
        _SECRETS.extend({key, urllib.parse.quote(key, safe=""),
                         urllib.parse.quote_plus(key)})
        if os.environ.get("GITHUB_ACTIONS"):
            for s in _SECRETS:
                if s != key:
                    print("::add-mask::%s" % s)
    timeout = cfg.get("request_timeout_seconds", 30)

    reach = []
    for u in cfg.get("reachability_urls", []):
        r = fetch(u, timeout)
        reach.append({"url": safe_url(u), "status": r["status"],
                      "error": r["error"],
                      "final_url": r["final_url"]})

    polls, vehicles_last, per_poll = [], [], []
    if key:
        for i in range(args.polls):
            if i:
                time.sleep(args.gap)
            rec, vehicles = poll_once(cfg, key, timeout)
            polls.append(rec)
            if vehicles:
                vehicles_last = vehicles
            per_poll.append(vehicles)
            print(redact("try %d: HTTP %s, %s bytes, %s buses" % (
                i + 1, rec["status"] or rec["error"], rec["bytes"],
                rec.get("vehicles", "-"))), flush=True)

    hts = [p.get("header_timestamp") for p in polls if p.get("header_timestamp")]
    report = {
        "run_at": iso(time.time()),
        "source_name": cfg["source_name"],
        "attribution": cfg["attribution"],
        "key_present": bool(key),
        "reachability": reach,
        "polls": polls,
        "timestamps_advance": (len(set(hts)) > 1) if len(hts) > 1 else None,
        "fields": field_population(vehicles_last) if vehicles_last else None,
        "vehicle_summary": describe_vehicles(vehicles_last),
        "tracking": tracking([v for v in per_poll if v]),
        "static": check_static(cfg, key, timeout) if key else [],
        "discovery": discover(cfg, timeout),
    }
    report["verdict"] = verdict(bool(key), reach, polls)

    md = render(report)
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "report.md"), "w") as fh:
        fh.write(md)
    with open(os.path.join(args.out, "report.json"), "w") as fh:
        fh.write(redact(json.dumps(report, indent=2)))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
