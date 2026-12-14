# Delhi Bus Observatory

A non-commercial academic research project that collects, archives,
analyses and maps Delhi's real-time bus positions.

**Data source:** Open Transit Data (OTD), Department of Transport, Government
of NCT of Delhi. All pages and exports credit this source.

## Status

Phase 0, feed check. The repo holds a small script that asks the OTD feed for
live bus positions five times, 30 seconds apart, and reports what came back.
Later phases (collector, nightly processing, dashboard, exports and a methods
note) come after the feed check is reviewed.

## The API key

The key is never stored in this repo. It lives only in the repository secret
`OTD_API_KEY` (Settings > Secrets and variables > Actions). The scripts read it
from that environment variable and strip it from every address and message
they print. To change the key, edit that secret; no code changes are needed.

## Running the feed check

Actions tab > **Feed check (phase 0)** > **Run workflow**. The result shows on
the run's summary page and as a downloadable `feed-check-report`.

## Switching data source

Feed addresses live in `config/source.json`. To move to the Delhi Transport
Stack, change the addresses there.
