"""Offline tests: a fake feed server, a hand-built GTFS-rt message, and a check
that a fake key never appears in any output. Run: python -m unittest -v"""

import http.server
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from observatory.gtfsrt import parse_feed  # noqa: E402

FAKE_KEY = "FAKEKEY_abc123_XYZ"


def _v(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def _tag(f, w):
    return _v((f << 3) | w)


def _ld(f, payload):
    return _tag(f, 2) + _v(len(payload)) + payload


def _s(f, s):
    return _ld(f, s.encode())


def _f32(f, x):
    return _tag(f, 5) + struct.pack("<f", x)


def _u(f, n):
    return _tag(f, 0) + _v(n)


def build_feed(ts, n=3, with_trip=True):
    msg = _ld(1, _s(1, "2.0") + _u(2, 0) + _u(3, ts))
    for i in range(n):
        trip = _ld(1, _s(1, "T%d" % i) + _s(5, "R%d" % (i % 2))) if with_trip else b""
        pos = _ld(2, _f32(1, 28.6 + i * 0.01) + _f32(2, 77.2) + _f32(5, 5.5))
        veh = _ld(8, _s(1, "V%d" % i) + _s(2, "DL1PC%04d" % i))
        vp = trip + pos + _u(5, ts - i) + veh
        msg += _ld(2, _s(1, "e%d" % i) + _ld(4, vp))
    return msg


def make_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("routes.txt", "route_id,route_short_name\nR0,1\nR1,2\n")
        z.writestr("stops.txt", "stop_id,stop_name\nS1,A\n")
    return buf.getvalue()


class Handler(http.server.BaseHTTPRequestHandler):
    counter = [1797000000]

    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path
        if p.startswith("/old/VehiclePositions.pb"):
            self.send_response(302)
            self.send_header("Location", "/new/VehiclePositions.pb?" + p.split("?", 1)[-1])
            self.end_headers()
            return
        if p.startswith("/new/VehiclePositions.pb"):
            if ("key=" + FAKE_KEY) not in p:
                body = ("Invalid key " + p).encode()
                self.send_response(401)
                self.end_headers()
                self.wfile.write(body)
                return
            Handler.counter[0] += 20
            body = build_feed(Handler.counter[0])
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            self.wfile.write(body)
            return
        if p.startswith("/hdr/get-file"):
            if self.headers.get("x-api-key") != FAKE_KEY:
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"message":"Invalid API key"}')
                return
            if "realtime" in p:
                Handler.counter[0] += 20
                body = build_feed(Handler.counter[0])
            elif "category=static_gtfs" in p:
                body = make_zip()
            else:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b'{"message":"File not found"}')
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
            return
        if p.startswith("/static/GTFS.zip"):
            body = make_zip()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
            return
        if p.startswith("/bad.pb"):
            body = ("<html>Error: key " + FAKE_KEY + " is not valid</html>").encode()
            self.send_response(403)
            self.end_headers()
            self.wfile.write(body)
            return
        body = b"<html><script src='/app.js'></script></html>"
        if p == "/app.js":
            body = b'fetch("/api/realtime/VehiclePositions.pb?key="+k);x="https://example.org/gtfs/static.zip"'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)


class FeedCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def run_check(self, realtime_path, key=FAKE_KEY, header=False):
        cfg = {
            "source_name": "test", "attribution": "Data: test",
            "key_env_var": "OTD_API_KEY", "key_query_param": "key",
            "realtime_vehicle_positions_url": self.base + realtime_path,
            "static_gtfs_urls": [self.base + "/static/GTFS.zip"],
            "reachability_urls": [self.base + "/"],
            "discovery_pages": [self.base + "/"],
            "request_timeout_seconds": 5,
        }
        if header:
            cfg["key_header"] = "x-api-key"
            cfg["key_query_param"] = None
            cfg["static_gtfs_urls"] = [
                self.base + "/hdr/get-file?agency=x&category=gtfs&filename=GTFS.zip",
                self.base + "/hdr/get-file?agency=x&category=static_gtfs&filename=GTFS.zip"]
        d = tempfile.mkdtemp()
        cpath = os.path.join(d, "cfg.json")
        with open(cpath, "w") as fh:
            json.dump(cfg, fh)
        env = dict(os.environ, OTD_API_KEY=key, NO_PROXY="127.0.0.1",
                   no_proxy="127.0.0.1")
        env.pop("GITHUB_STEP_SUMMARY", None)
        env.pop("GITHUB_ACTIONS", None)
        out = os.path.join(d, "out")
        p = subprocess.run([sys.executable, "-m", "observatory.feed_check",
                            "--polls", "3", "--gap", "0.1", "--out", out,
                            "--config", cpath], cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=60)
        files = []
        for f in os.listdir(out):
            with open(os.path.join(out, f)) as fh:
                files.append(fh.read())
        return p, files

    def test_parse(self):
        h, v, c = parse_feed(build_feed(1797000000, n=4))
        self.assertEqual(h["timestamp"], 1797000000)
        self.assertEqual(len(v), 4)
        self.assertEqual(v[1]["route_id"], "R1")
        self.assertAlmostEqual(v[0]["latitude"], 28.6, places=4)
        self.assertEqual(v[2]["label"], "DL1PC0002")

    def test_good_key_and_no_leak(self):
        p, files = self.run_check("/old/VehiclePositions.pb")
        self.assertEqual(p.returncode, 0, p.stderr)
        everything = p.stdout + p.stderr + "".join(files)
        self.assertNotIn(FAKE_KEY, everything)
        self.assertIn("KEY WORKS", p.stdout)
        self.assertIn("Feed timestamps advance between tries: True", p.stdout)
        self.assertIn("routes.txt 2 rows", p.stdout)
        self.assertIn("/api/realtime/VehiclePositions.pb", p.stdout)

    def test_refused_key_body_is_redacted(self):
        p, files = self.run_check("/bad.pb")
        everything = p.stdout + p.stderr + "".join(files)
        self.assertNotIn(FAKE_KEY, everything)
        self.assertIn("KEY REFUSED OR BLOCKED", p.stdout)
        self.assertIn("***", p.stdout)

    def test_wrong_key(self):
        p, files = self.run_check("/old/VehiclePositions.pb", key="wrong")
        self.assertIn("KEY REFUSED OR BLOCKED", p.stdout)
        self.assertNotIn("key=wrong", p.stdout + "".join(files))

    def test_header_key(self):
        p, files = self.run_check(
            "/hdr/get-file?agency=x&category=realtime_gtfs&filename=VehiclePositions.pb",
            header=True)
        everything = p.stdout + p.stderr + "".join(files)
        self.assertNotIn(FAKE_KEY, everything)
        self.assertIn("KEY WORKS", p.stdout)
        self.assertIn("category=realtime_gtfs", p.stdout)
        self.assertIn("routes.txt 2 rows", p.stdout)
        self.assertIn("median_seconds_between_bus_updates: 20", p.stdout)

    def test_header_wrong_key(self):
        p, files = self.run_check(
            "/hdr/get-file?agency=x&category=realtime_gtfs&filename=VehiclePositions.pb",
            key="nope", header=True)
        self.assertIn("KEY REFUSED OR BLOCKED", p.stdout)
        self.assertIn("Invalid API key", p.stdout)

    def test_no_key(self):
        p, files = self.run_check("/old/VehiclePositions.pb", key="")
        self.assertIn("NO KEY", p.stdout)


if __name__ == "__main__":
    unittest.main()
