# Delhi Bus Observatory

A non-commercial academic research project that collects, archives,
analyses and maps Delhi's real-time bus positions.

**Data source:** Open Transit Data (OTD), Department of Transport, Government
of NCT of Delhi, through the Delhi Transport Stack. All pages and exports
credit this source.

## Status

- Phase 0, feed check: done (14 Dec 2026).
- Phase 1, collector and storage: done, ready to install on a phone or VM.
- Phase 2, nightly processing: done, runs inside the nightly job.
- Phase 3 (dashboard) and phase 4 (exports, methods note): not started.

## What runs where

| Part | What it does | Code |
|---|---|---|
| Collector | Polls the feed every 20 s, saves every new bus position, logs every poll, writes a heartbeat each minute | `observatory/collector.py` |
| Alerts | Phone notification, ntfy, email; feed down, empty or stale over 15 min, low storage | `observatory/alerts.py` |
| Watchdog | Every 5 min: alerts (and on a phone restarts) if the collector stopped | `observatory/watchdog.py` |
| Nightly job | Joins the day's files, runs the processing, uploads to Google Drive, keeps 14 days on the device, writes the monthly snapshot | `observatory/nightly.py` |
| Processing | Cleaning, route matching, fleet, per-bus, headways, bunching, speeds, adherence, coverage, downtime, data quality | `observatory/process.py`, definitions in `docs/processing.md` |

## Setting it up

- Android phone: `docs/setup-termux.md`
- Linux VM: `docs/setup-linux-vm.md`
- Free Oracle Cloud server, set up from your phone: [`docs/setup-oracle-cloud.md`](docs/setup-oracle-cloud.md)

Both use one private settings file, `~/.dbo.env` (template:
`docs/dbo.env.example`). It holds the API key and never goes in the repo.

### The timetable (static GTFS)

The nightly processing needs the static GTFS zip, which the Transport Stack
offers only after logging in on its website. Download it to the device and
add its path to `~/.dbo.env`:

```
DBO_GTFS=$HOME/delhi_buses_static_gtfs.zip
```

Without it the collector and uploads still run; only the processing is
skipped. When the Transport Stack publishes a new timetable, replace the
file.

## The API key

The key is never stored in this repo. On the collector it lives in
`~/.dbo.env`; for the test workflows it lives in the repository secret
`OTD_API_KEY`. The code sends it only in the `x-api-key` header to the feed's
own host and removes it from every message it prints.

## Configuration

`config/source.json` holds the feed address, how the key is sent, the poll
interval (20 s, never below 10 s) and the alert limits. To override any
setting on one device without touching the repo, put the keys in
`config/local.json` (ignored by git), for example
`{"poll_interval_seconds": 30}`.

### Switching data source

Change `realtime_vehicle_positions_url`, `key_header` (or
`key_query_param` for a key sent in the address) and `key_env_var` in
`config/source.json`, then stop and start the collector. The raw files keep
the same columns whatever the source.

## Regenerating summaries

To rebuild one day's tables (for example after a new timetable):

```
sh ~/delhi-bus-observatory/scripts/process-day.sh 2026-12-20
```

For a day already deleted from the device, first copy its raw file back
from Drive: `rclone copy gdrive:DelhiBusObservatory/2026-12/raw/2026-12-20.csv.gz ~/dbo-data/raw/`.

## Storage

Measured on 14 Dec 2026, 23:32 to 23:42 IST, 20 s polling, about 1,200
buses on the road: 0.58 MB of raw file per 10 minutes, about 30 bytes per
saved position, with half of all reports skipped as repeats.

| | Per day | Per month |
|---|---|---|
| Raw files at the night-time rate | 86 MB | 2.6 GB |
| Raw files, rough daytime estimate (2 to 3 times as many buses) | 170 to 260 MB | 5 to 8 GB |
| Processed tables | about 2 MB | about 60 MB |
| Data downloaded from the feed | 0.6 to 1.5 GB | 18 to 45 GB |

The first full day's `summaries/YYYY-MM-DD-polls.json` gives the real
figure. Google Drive's free 15 GB holds about two to three months.

## Tests

```
python3 -m unittest discover -s tests -t .
```

The tests use a fake feed and a fake key, and check that the key never
appears in any file or message.
