# Nightly processing: what each number means

`observatory/process.py` turns one day (IST midnight to midnight) of raw
positions into small tables in `processed/YYYY-MM-DD/`. All speeds are
worked out from positions and times: the feed's own speed field does not
rise with how fast buses actually move (checked on 14 Dec 2026, it fell
slightly as the speed worked out from positions rose), so it is kept in the
raw files but not used.

## Cleaning

- Repeated reports of the same bus at the same time are dropped.
- Positions outside a box around Delhi NCR (latitude 28.0 to 29.2,
  longitude 76.6 to 77.8) are flagged and left out of all measures.
- GPS jumps are dropped: a point more than 300 m from both neighbours and
  reached faster than 90 km/h while the neighbours agree with each other,
  and any later point reached faster than 135 km/h.

## Matching to the timetable

- **Route**: the live `route_id` is looked up in the timetable's
  `routes.txt` (operator DTC or DIMTS comes from there).
- **Route shape**: each trip is compared with every drawn path of its
  route; the closest path is used if the trip's median distance from it is
  150 m or less. Single positions more than 150 m off the path are not used
  for stop and speed measures.
- **Scheduled trip**: live trip codes (`route_HH_MM_n`) differ from the
  timetable's (`route_FULL_HH_MM`), so each live trip is matched to the
  scheduled trip on the same route whose start time is nearest to the live
  start time, within 30 minutes.

## Measures

| Measure | Definition |
|---|---|
| Fleet in a 15-minute slot | Buses with at least one kept position in that slot, in total, by operator and by route |
| Peak / off-peak / night | Mean fleet over 08:00 to 11:00 and 17:00 to 20:00 / 06:00 to 08:00, 11:00 to 17:00, 20:00 to 22:00 / 22:00 to 06:00 |
| Bus-km | Straight-line distance between consecutive kept positions, summed over gaps of 10 minutes or less |
| Active hours | Time between consecutive kept positions, summed over gaps of 10 minutes or less |
| Idle hours | Part of active time in which the bus moved less than 30 m |
| Stop passage | Time a bus passes a stop, interpolated along the route path between the two positions either side of the stop (at most 5 minutes apart) |
| Headway | Time between passages of two different buses of the same route at the same stop |
| Scheduled headway | Median gap between scheduled times of that route at that stop, within 30 minutes either side |
| Bunching | A headway under 2 minutes |
| Big gap | A headway over twice the scheduled headway |
| Start offset | Live trip start minus the matched scheduled start |
| Stop delay | Passage time minus the matched trip's scheduled time at that stop; on time means 1 minute early to 5 minutes late |
| Segment speed | Path distance between two consecutive stops divided by the time between the passages, by hour; slowest segments use 06:00 to 22:00 and need 5 or more passages |
| Speed grid | Median speed between consecutive positions 30 m or more apart and at most 90 s apart, by 500 m cell and hour; cells with 5 or more readings |
| Bus silence | A bus quiet for over 10 minutes between two of its own reports while at least 90% of polls in that time were fine |
| Feed downtime | Runs of polls that were not fine (HTTP error, empty, stale or unreadable) lasting a minute or more |
| Collector downtime | Gaps of more than 150 s between heartbeats |

## Files

| File | Holds |
|---|---|
| `summary.json` | The day in one page: buses, peak fleet, bus-km, routes and stops seen, bunching, gaps, punctuality, downtime, data quality |
| `fleet_15min.csv` | Fleet per 15-minute slot, total and by operator |
| `fleet_route_15min.csv` | Fleet per route per slot |
| `vehicles.csv` | One row per bus: operator, first and last seen, km, active and idle hours, trips, routes, silences |
| `routes.csv` | One row per route: scheduled and observed trips, buses, headways, bunching, big gaps, speed, start offset, stop delay, share on time |
| `stops.csv` | One row per stop: scheduled visits in the timetable, observed passages, routes seen |
| `segments_hourly.csv` | Speed between consecutive stops by hour |
| `slow_segments.csv` | The 50 slowest stop-to-stop segments in the day |
| `headway_events.csv` | Every bunching and big-gap event with route, stop, time and size |
| `speed_grid_hourly.csv` | Median speed by 500 m cell and hour |
| `downtime.json` | Feed and collector outages, bus silences by hour, longest silences |
| `coverage.json` | Routes scheduled but never seen, live routes missing from the timetable, stops with no bus seen |
