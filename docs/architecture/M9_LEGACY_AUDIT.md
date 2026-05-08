# M9 — Legacy Audit: GTFS / Public Transport Ingestion

Per CLAUDE.md "Per-milestone legacy audit" rule. M9 ships `GtfsLoader` —
the per-stop frequency derivation that drives the WHO Healthy Cities
*"share of population within 400m walking of a public transport stop
with headway ≤ 20 min during weekday morning peak"* indicator.

**Reference repo:** https://github.com/healthysustainablecities/global-indicators (legacy v0).

This is a **concept inventory**, not a file-by-file copy. The v2 loader
lands the same WHO-aligned headway semantics through a much smaller
pipeline (gtfs-kit replaces ~600 LOC of custom urbanaccess wrapping).

## Sourcing & configuration

**Acquisition.** Legacy does NOT auto-fetch GTFS feeds. Operators
pre-position one or more `.zip` files under
`process/data/transit_feeds/<folder>/`. Per-region YAML lists each
feed:

```yaml
gtfs_feeds:
  - name: guaguas
    file: gtfs_es_las_palmas_de_gran_canaria_guaguas_20230222.zip
    representative_date: 20230222
    interpolate_stop_times: false
```

**Per-feed config knobs**:
- `representative_date` (yyyymmdd) — single calendar date used to filter
  active services.
- `interpolate_stop_times` — opt-in linear interpolation when
  `stop_times.txt` has nulls (legacy fallback for older LATAM/SEA feeds).
- `agency_ids` and `route_types` filters per feed.

## Headway computation

**Library**: `urbanaccess` (UDST). Effectively unmaintained since 2021;
pandas-2 incompatibilities. Replace with `gtfs-kit` in v2.

**Algorithm** (`process/subprocesses/_gtfs_utils.py:342-580`,
~240 LOC for one function):
1. Filter `routes` by `route_type` and `agency_id`.
2. Filter `trips` to those routes.
3. Filter `stop_times` to those trips, plus the configured time window
   (default `07:00:00`–`10:00:00` weekday).
4. Cross-join with each active service date in the window.
5. Group by `(stop_id, date, direction_id)`, take consecutive
   departure-time deltas → `headway` in minutes.
6. Average over dates per `(stop_id, direction_id)` then **take min
   across directions per stop**.

**Frequency-table integration** (`get_hlc_stop_frequency` lines 539-580):
when a feed publishes `frequencies.txt` (the GTFS-spec exact-times mode),
those entries override the stop_times-derived headway for the same stop.
Legacy implements this; v2 must too (gtfs-kit handles it natively).

**Output**: `pt_stops_headway` PostGIS table, one row per stop:
`stop_id, headway_min, route_types, agency_ids, geom`.

## Service-day handling

**Calendar parsing** (`_gtfs_utils.py:81-176`): unions `calendar.txt`
(weekly schedule) with `calendar_dates.txt` (date-specific exceptions)
to produce a `(date, service_id)` table. Legacy then picks ONE
representative date — typically a midweek weekday with the most active
services — for the headway computation.

**Weekly-extract heuristic** (`_gtfs_utils.py:203-308`): when no
`representative_date` is supplied, scan calendar_dates for a
"typical" Wednesday in the busiest service week. Adds complexity;
v2 should expose `representative_date` as required (operator chooses)
rather than auto-pick.

## Mode filter

**GTFS spec route_type values** used by legacy (`_10_gtfs_analysis.py`):
- `0` Tram / Light Rail / Streetcar
- `1` Subway / Metro
- `2` Rail (intercity, commuter)
- `3` Bus
- `4` Ferry
- `5` Cable Tram
- `6` Aerial Lift
- `7` Funicular
- `11` Trolleybus
- `12` Monorail

Legacy treats all 10 as eligible by default. v2 keeps the same
default but exposes per-loader override via
`GtfsLoaderParams.route_types`.

## Stop-times interpolation

**Legacy heuristic** (`_10_gtfs_analysis.py:73-92`): linear
interpolation of `arrival_time` and `departure_time` against
`stop_sequence` within each `trip_id`, when nulls are present.
Operator must opt-in via `interpolate_stop_times: true` in the
feed config or the loader exits with a warning telling them to
either enable interpolation or fix the feed.

**Bug in legacy**: interpolates even when only ONE of arrival/departure
is null; the GTFS spec defines them as equivalent fallbacks for each
other (`arrival_time = departure_time` when one is missing). v2 lets
gtfs-kit handle it correctly.

## Multi-feed regions

**Legacy approach** (`_10_gtfs_analysis.py:185-280`): each feed is
analyzed independently → per-feed `pt_stops_headway_<feed_id>` tables
→ unioned at SQL level for the indicator query. No
spatial-proximity-merge across feeds.

**Stop-id collision risk**: legacy doesn't namespace `stop_id` across
feeds. Two agencies in the same region using overlapping numeric
`stop_id` ranges produce ambiguous unioned tables. v2 adopts the
Conveyal R5 / OpenTripPlanner convention: namespace as
`{feed_id}:{stop_id}`.

## Indicator threshold

**Legacy** (Boeing & Higgs, *Lancet Planet Health* Nov 2022): `≤ 30 min`
for "frequent service" cutoff. Defensible at publication time but
post-2022 NACTO (https://nacto.org/publication/transit-street-design-guide/)
"Service Frequency" chapter defines `≤ 15 min` as "frequent" and
`≤ 10 min` as "very frequent". WHO Healthy Cities urban-mobility
guidance leans toward `≤ 20 min`.

v2 ships **default `≤ 20 min`** and exposes named thresholds
(`frequent_15`, `frequent_20`, `frequent_30`) so cross-study
comparison stays possible. Legacy parity = pick `frequent_30`.

## Per-direction split

**Legacy** does NOT split by `direction_id` before averaging.
Bidirectional rail (where the AM peak fills one direction but not the
other) under-reports headway. The v2 correction adds the per-direction
split + min-across-directions aggregation. This is a methodological
fix, not a config knob — but operators wanting v0 parity can opt out
via `GtfsLoaderParams.legacy_no_direction_split=True`.

## What v2 ports

| Legacy concept | v2 surface |
|---|---|
| `urbanaccess` feed loading | `gtfs-kit.read_feed` (replaces dep) |
| `_gtfs_utils.get_hlc_stop_frequency` (240 LOC) | `gtfs-kit.compute_stop_stats` (one call) |
| `interpolate_stop_times` heuristic | gtfs-kit native; operator opt-in via param |
| Per-feed `route_type` / `agency_id` filter | `GtfsLoaderParams.route_types` + `agency_ids` |
| Mode-filter default (all 10 route_types) | unchanged |
| Time-window default (07:00–10:00) | unchanged; named `weekday_am_peak` per TCQSM |
| Frequency threshold | default `frequent_20` (NACTO); legacy parity via `frequent_30` |
| Per-direction split | new in v2; legacy parity via opt-out flag |
| Multi-feed handling | namespaced stop_ids (`{feed_id}:{stop_id}`); R5/OTP convention |
| Output table | one `pt_stop` point feature per stop in `curated.feature` |

## What v2 explicitly does NOT port

- The 100-LOC weekly-extract heuristic for picking a "typical Wednesday".
  v2 requires `representative_date` from the operator config; eliminates
  legacy's hidden auto-pick logic.
- Direct PostGIS table emission. v2 emits canonical
  `curated.feature` rows; downstream serving views materialize the
  indicator-input shape.
- Per-feed separate output tables. One uniform feature table; the
  `feed_id` lives in `attributes_json`.
