"""One-off look at the Delhi Transport Stack web app, to find how its
Delhi Buses GTFS / GTFS-RT datasets are served. Sends no key. Prints short
text snippets from the site's public JavaScript and the public dataset list."""

import json
import re
import urllib.request

BASE = "https://delhi.transportstack.in"
UA = {"User-Agent": "delhi-bus-observatory-explore/0.1 (non-commercial research)"}
WORDS = re.compile(r"gtfs|realtime|vehicleposition|\.pb|api[_-]?key|x-api-key|apikey|token=|key=|/feed|download", re.I)


def get(url):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return None, str(e).encode()


html = get(BASE + "/")[1].decode("utf-8", "replace")
for src in re.findall(r"<script[^>]+src=[\"']([^\"']+)", html):
    st, js = get(BASE + src if src.startswith("/") else src)
    js = js.decode("utf-8", "replace")
    print("== script", src, st, len(js))
    seen = 0
    for m in WORDS.finditer(js):
        s = js[max(0, m.start() - 120): m.end() + 120].replace("\n", " ")
        print("  ...", s)
        seen += 1
        if seen >= 60:
            break

for path in ["/api/dataset/list", "/api/dataset/list?page=1&limit=50",
             "/api/serviceset/list"]:
    st, body = get(BASE + path)
    text = body.decode("utf-8", "replace")
    print("== GET", path, st, len(body))
    try:
        print(json.dumps(json.loads(text), indent=1)[:4000])
    except Exception:
        print(text[:600])
