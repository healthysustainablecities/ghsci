---
loader_class: GtfsLoader
module: ghsci.loaders.builtins.gtfs
integration_role: gtfs
provider: derived
standardized_contract: gtfs_v1
transformation_steps: [derive]
upstream_loaders: [region]
optional_upstream_loaders: []
produces_feature_types: [pt_stop]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: GtfsLoaderParams
parameters_fields:
  [agency_ids, auto_days_year, coverage_model, date_range, extended_route_types, feature_type_id, feed_dates, feed_paths, fetch_cache_catalog_path, fetch_cache_dir, fetch_cache_enabled, fetch_feeds, fetch_link_deadline_s, fetched_paths, headway_model, interpolate_stop_times, legacy_no_direction_split, link_project_id, link_queries, region_record_ref, representative_date, route_types, service_days, source_record_ref_prefix, time_window, transitland_api_key]
expectation_set: GtfsExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# GtfsLoader specification

## 1. Purpose

`GtfsLoader` **derives per-stop headway features from operator-supplied
GTFS feeds**. It reads one or more GTFS `.zip` feeds, computes per-stop
service headway within a time-of-day window via `gtfs-kit`, and emits one
`pt_stop` point feature per GTFS stop carrying the computed headway and
full provenance in `attributes_json`. The GTFS configuration surface is
small enough that no Layer 2 YAML cascade is needed — operator overrides
land on `GtfsLoaderParams` directly, with Layer 1 vocabularies (TCQSM
time windows, GTFS route_types, GTFS weekday names) pinned in
`ghsci.loaders.taxonomies.gtfs_vocab`. That vocabulary holds STANDARDS only —
there is deliberately no frequency-threshold vocabulary in it (see the
`threshold_class` note under *Produced types*).

## 2. Identity

- **Integration role** — `gtfs`
- **Provider** — `derived` (computes `pt_stop` headways from GTFS feeds;
  feeds are operator-supplied uploads, or optionally service-fetched from
  an aggregator via `fetch_feeds` — see §3)
- **Standardized contract** — `gtfs_v1`
- **Required upstreams** — `region` (the region polygon bounds which
  stops are kept)
- **Optional upstreams** — none
- **Produces** — feature type `pt_stop`; no relationships; no
  observations

## 3. Configuration parameters

`GtfsLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `str` | — | always | Pre-registered `feature_type.id` for `pt_stop` (`geometry_family="point"`). |
| `region_record_ref` | `str` | `project_region` | — | Upstream region key whose polygon clips the stop set. |
| `feed_paths` | `list[str]` | `[]` | one of † | Local GTFS `.zip` paths (uploads). Multi-feed regions merge at the feature level via `stop_id` namespacing, not spatial proximity. † At least one of `feed_paths` or `fetch_feeds` must be non-empty. |
| `fetch_feeds` | `list[dict]` | `[]` | one of † | Mode B (service-fetch): per-feed `GtfsFetchSpec` dicts (provider + feed_id) selected from an aggregator. Mobility Database feeds resolve through the server's cached catalogue (`feeds_v2.csv`), Transitland feeds through the onestop id, and only Transitland receives the API key (dropped on a redirect to another host). A pasted link is `provider: "url"` with its `url`: https only, no name or password in it, no other port, fetched from the public internet only (`open_public`). A link is pinned by the run that first reads it (below), so a linked file can never change under a project until "Check for source updates". The project keeps the link without its query string, which may hold its key: the draft's save seals the query in the project's store (`launch/gtfs_link_keys.py`) and the fetch puts it back (`link_queries`, below), so the key is in no config, snapshot, stored run or export. A `download_url` saved by older selectors is ignored. A spec may name a copy: `dataset_id` (a Mobility Database copy, `{feed_id}-{YYYYMMDDHHMM}`, read from its own unchanging URL). Without it the latest copy is used. A spec carries no checksum and no reason for its copy (`sha256` and `pinned_for` are gone; a config or draft that still has them has them dropped before validation): which bytes a project reads is its pin, not its settings. The settings page no longer saves a copy id for a newly added Mobility Database feed, so the pin holds the copy and "Check for source updates" moves it; a feed that already has one stays on that copy until its card's "Use the latest copy" removes the id. The same file listed twice (an upload also added from the catalogue, or a feed inside a zip of feeds also added on its own) is read once, by the SHA-256 of its bytes, with a warning, and refused if the two carry different days (`gtfs_service_day_invalid`); one catalogue feed and copy listed twice is fetched once, and one catalogue feed and copy, or one upload, listed twice with different days (or days and none) is refused when the project is applied, with the same code. Downloads stop at 2 GiB, and every reader (the row check included) refuses a zip that unpacks past 16 GiB, holds a file compressed beyond 100:1, or as a whole unpacks more than 100:1 past 16 MiB. A configured spec contributes only its identity (`provider`, `feed_id`, `dataset_id`, `url`): `force_refetch` is set by the apply's refresh intent alone. A zip of feeds (no `stops.txt` of its own, one GTFS zip per mode inside, as Melbourne's PTV publishes) is read as its feeds (`gtfs_parts`): each inner zip with a `stops.txt` is extracted to a temporary directory, checked like any feed and computed as one (once: an inner feed with the bytes of another feed of the project, or of another inside, is read once); its days are picked from all of them together, and its row's check is made once it is added (range requests cannot read a zip inside a zip). `resolve_runtime_params` downloads each into `fetch_cache_dir` and appends its local path to `feed_paths` before the source is resolved — so `derive` then sees uploads and fetched feeds uniformly. |
| `fetch_cache_dir` | `str \| None` | `None` | when `fetch_feeds` set | Cross-project cache root for fetched feeds, injected by the resolver from `DeploymentConfig.cache.dir_for("gtfs")`. |
| `fetch_cache_catalog_path` | `str \| None` | `None` | no | Resolver-injected shared Tier-1 artifact-catalog (SQLite) path: fetched feed zips land as leased, budgeted artifacts via `get_or_build_cached_at` (identity-addressed by provider + feed id + download URL — a feed re-published at the same URL serves from cache until a refresh; the URL is also recorded in the artifact's input manifest). `None` falls back to the plain filesystem primitive. |
| `fetch_cache_enabled` | `bool` | `True` | no | Resolver-injected mirror of `DeploymentConfig.cache.enabled` for the fetch path, which runs before `LoaderContext` exists. |
| `transitland_api_key` | `str \| None` | `None` | Transitland feeds only | Transitland API key, injected by the resolver from `DeploymentConfig.gtfs.transitland_api_key` only when a feed comes from Transitland. A credential: `_SECRET_PARAMS` (`loaders/_ingestion.py`) keeps it out of the reuse key and out of `ingestion_run.parameters_json`. Mobility Database feeds need none. |
| `link_project_id` | `str \| None` | `None` | links only | The project the run reads its links for, injected by the resolver (`project_backend.project_id`) when a feed is a link. A link another owner's project pins is read from this owner's slot of the cache (`link_cache_scope`, the settings check's slot), never from or over the other owner's copy: a pinned link from the shared slot when that holds the pin, else from the owner's slot held to the pin. With no other owner (one user, or no sign-in) the shared slot, as before. Says which slot, not which copy: in `_EXECUTION_ONLY_PARAMS`. Left out of the dump while `None`. |
| `link_queries` | `dict[str, str] \| None` | `None` | links with a key only | The kept query string (its key) of each pasted link that has one, by `feed_id`, put back on the link's URL for its download only (`fetch_feed(link_query=…)`; the cache is keyed by a digest of that URL, and its manifest records it without the query). Injected by the resolver from the run's keys (`GtfsLinkKeys.for_run`, carried to the worker as `WorkerJob.gtfs_link_queries`), never from the config, whose links have none. A credential like `transitland_api_key`: in `_SECRET_PARAMS`. Left out of the dump while `None`. |
| `fetch_link_deadline_s` | `float \| None` | `None` | links only | How long a pasted link's download may take in all, however steadily its server sends: injected by the resolver from `DeploymentConfig.gtfs.link_download_deadline_s` (600 s by default) when a feed is a link. Says how the file is read, not which: in `_EXECUTION_ONLY_PARAMS`. A catalogue feed's download keeps only its per-read timeout. Left out of the dump while `None`. |
| `fetched_paths` | `list[str] \| None` | `None` | no | Written by `resolve_runtime_params`: the downloads of `fetch_feeds`, in their order, as appended to `feed_paths`. `resolve_source_with_context` reads each feed's copy here, so each feed is its own pinned source part. Not in the reuse key (`key_params`). Left out of the dump while `None`. |
| `representative_date` | `str \| None` | `None` | one of ‡ | `YYYYMMDD` service day for the headway computation. When no stop in the study area is served on the analysed dates, the loader fails loud with `gtfs_no_stops_in_area` rather than emitting an empty layer. ‡ The days come from `representative_date`, `feed_dates`, or `auto_days_year`; at least one must be set. Set whenever `date_range` is (a range without it is refused, `gtfs_service_day_invalid`, not dropped): it is the date each stop record names, bound to the analysed days and inside the range. Dates are exactly 8 digits. (The direction-split probe is NOT single-date — it spans every analysis date.) |
| `date_range` | `tuple[str, str] \| None` | `None` | — | Optional `(start, end)` `YYYYMMDD` window, **end-exclusive**, of at most 366 days, holding `representative_date`. When set, the per-stop headway is the MEAN of the per-date headways across every **weekday** date in the window — the published GHSCI v0 temporal reduction (v0 `get_hlc_stop_frequency` enumerates Mon–Fri dates in `start_date_mmdd`…`end_date_mmdd` and averages per-date headways). `None` keeps the cheaper single-representative-day reduction. Governs WHICH DATES are reduced, not how one date's headway is derived, nor the across-direction reduction. |
| `feed_dates` | `dict[str, FeedDates] \| None` | `None` | one of ‡ | Days of single feeds (`{representative_date, date_range}`), keyed by the feed's path in `feed_paths`, or `fetch:{provider}:{feed_id}` until `resolve_runtime_params` downloads it. The resolver writes it when the project's timetables state different days; the day pick writes it when the timetables share no week. A feed listed here ignores `representative_date` and `date_range`. |
| `auto_days_year` | `int \| None` | `None` | one of ‡ | Pick the days of the feeds that have none from their calendars, around this year (see "Picking the days" below). The resolver sets it to the project's `target_year` when a GTFS entry states no days. |
| `time_window` | `TimeWindow` | `weekday_am_peak` | — | The time-of-day band the headway is measured within: a named TCQSM bucket (TCRP 165) **or** an explicit `{"start": "06:30:00", "end": "20:00:00"}` band for anything TCQSM does not name. The vocabulary holds standards only: a project's own band goes in its config, stated explicitly. Two rules, both enforced at param-validation time because breaking either yields **null headways and 0 % frequent-service access with no error**: (a) times are GTFS `Time`, `HH:MM:SS` (hours of ASCII digits, past 24 allowed; minutes and seconds 00–59; no sign or space): the hours are stored with two digits at least and no leading zero beyond them (`7:00:00`, which GTFS accepts, as `07:00:00`; `010:00:00` as `10:00:00`; `25:30:00` as written) because the legacy counter compares times as text, and anything else (`"7h"`, `"07:00"`, `"+7:00:00"`, `"07:75:00"`, fractional seconds, full-width digits) is REJECTED — gtfs-kit's `int()` parser would have taken several of them; (b) **a band crossing midnight MUST use GTFS `>24h` notation** (`22:00:00` → `30:00:00`, as `weekday_night` does) — a wrap-around (`22:00` → `06:00`) is REJECTED, because `compute_stop_stats` filters `start <= t <= end` and a wrapped band matches nothing. The default above is the loader's; the resolver sends the methodology's band when the project's first feed sets none (`gtfs_default_time_window`: 07:00–19:00 under `legacy_v4_16`, nothing under `legacy_v0` / `v1`). |
| `service_days` | `tuple[DayOfWeek, ...] \| None` | `None` | — | Which weekdays the `date_range` reduction counts. `None` = **the days the `time_window` implies** — a TCQSM bucket is day-scoped by construction (`saturday_daytime` → Saturday, `weekday_*` → Mon–Fri), and an explicit band defaults to Mon–Fri (v0's `dow`). Deriving the default from the window is what stops `saturday_daytime` from silently measuring weekday service. Set explicitly to override. |
| `route_types` | `list[RouteType] \| None` | `None` | — | Filter trips to these GTFS `route_type` codes. `None` applies no filter (under `headway_model: legacy` it means the 10 standard types, the only ones legacy has a mode for; the routes of an extended type it leaves out are counted in a warning). The day pick counts only the trips of the routes these filters keep (`_gtfs_days.RouteFilter`, shared with the loader). |
| `extended_route_types` | `Literal["as_is","base_mode"]` | `as_is` | — | How `route_types` reads an extended route type (100–1700, Google's HVT table; Swiss and German feeds). `as_is`: as its own code, which no `route_types` value names, so a filter leaves it out. `base_mode`: as its base mode (`gtfs_vocab.base_route_type`, by hundreds of Google's extended route types: 100 and 300 rail, 200 and 700 bus, 400, 500 and 600 metro, 800 trolleybus, 900 tram, 1000 and 1200 ferry, 1300 aerial lift, 1400 funicular; 405, the monorail, 12; air, taxi, self drive and miscellaneous none). Resolver-owned from the methodology (`gtfs_extended_route_types`: `base_mode` under `v1`), sent only with a `route_types` filter; left out of the dump while `as_is`. |
| `agency_ids` | `list[str] \| None` | `None` | — | Filter trips to these `agency_id`s. `None` keeps all agencies. A feed whose routes leave `agency_id` out (allowed with one agency) is run by the one agency of its `agency.txt`; with other than one, the filter cannot be applied and the run stops with `gtfs_no_stops_in_area`. |
| `interpolate_stop_times` | `bool` | `False` | — | When `True`, linearly interpolate blank `stop_times` arrival/departure times per trip (GTFS allows them between timepoints). When `False`, a stop inside the study area that every trip leaves untimed has no departure and is left out; the loader counts those stops in a warning and the full check reports them (`untimed_stops_in_area`). The resolver sends the methodology's value when the project's first feed sets none (`gtfs_interpolate_stop_times`: on under `v1`, nothing under `legacy_v0` / `legacy_v4_16`). |
| `headway_model` | `Literal["gtfs_kit","legacy","legacy_corrected"]` | `gtfs_kit` | — | How a stop's headway is worked out. `gtfs_kit`: the mean gap between its consecutive departures in the window (a stop with one departure has none; the window includes its end). `legacy`: legacy GHSCI's counter, per direction, mode and service date `round(window_minutes / departures)` over the departures in `[start, end)` compared as text, averaged over the dates the stop is served, the lowest direction and mode kept; a stop with one departure has the whole window; only the 10 standard route types count; a trip with no `direction_id` is a direction of its own; a `frequencies.txt` entry replaces the count (weighted average of `headway_secs`; an entry whose times are not times weighs nothing, as gtfs-kit's expansion skips it). `legacy_corrected`: that counter with two rules that depend on how the feed is written put right (times are read as seconds, not compared as text; the last stop of a trip and a `pickup_type` of 1 are not departures) and one made visible (a stop with a counted departure from a trip that has no `direction_id` is stored with `split_directions` false and counted in a warning; those trips are still one group, as in legacy). Resolver-owned from the methodology (`gtfs_headway_model`); left out of the dump while `gtfs_kit`. |
| `coverage_model` | `Literal["stop","reported_service"]` | `stop` | — | How a stop's `service_coverage` (the share of the analysed days with a departure in the window) is measured. `stop`: in either direction, over the dates inside the calendar span of the routes the filters keep; 1.0 on a single analysed day. `reported_service`: in the direction whose headway is reported (the lowest; of two as low, the better covered; with the directions pooled, both), over the dates inside the whole timetable's calendar span, read before the `route_types` / `agency_ids` filters; on a single analysed day not measured (`service_coverage` null, `coverage_unmeasured` true). It also stores `coverage_basis_days`. For `headway_model: gtfs_kit` only: refused with a legacy counter, which keeps its own share. Resolver-owned from the methodology (`gtfs_coverage_model`: `reported_service` under `v1`); left out of the dump while `stop`. |
| `legacy_no_direction_split` | `bool` | `False` | — | When `True`, skip the per-direction split + min-across-directions aggregation and pool the directions. Not legacy parity: legacy splits by direction and keeps the lowest too, so pooling reports a shorter headway than legacy on a bidirectional route. |
| `source_record_ref_prefix` | `str` | `pt_stop` | — | Prefix for each emitted feature's `source_record_ref` (`{prefix}_{feed_id}:{stop_id}`). |

`feed_paths` is rejected when empty; `representative_date` is rejected
unless it is exactly 8 digits (`gtfs-kit` consumes the no-separator
`YYYYMMDD` shape). A `date_range` that is malformed, backwards, or contains no
service day is rejected at param-validation time rather than averaging over an
empty set.

**Picking the days** (`_gtfs_days.py`). Legacy GHSCI asks for the dates in the
region configuration and recommends late spring outside school holidays: 5 April
to 5 June in the northern hemisphere, 8 October to 5 December in the southern.
When a project states no days, `resolve_runtime_params` picks them once every
feed is a local file, so the pick is stored with the run:

1. Each feed's trips per date come from `calendar.txt`, `calendar_dates.txt` and
   the number of trips of each `service_id` (`service_profile`), counted only
   within two years of the anchor clamped into the feed's dates (as
   OpenTripPlanner bounds the service it loads): a row to 2099 costs what a year
   costs. Dates are read within 1900–2199 (`EARLIEST`, `LATEST`; a study year is
   1900–2100): a calendar row is cut to them, so one from year 1 to 9999 runs on
   each of them, and a date outside them has no service (a calendar in year 1
   overflowed the date arithmetic, a 500 from the days route).
2. A date is reduced when it has fewer than 0.8 × the usual trips of its
   weekday, or none. Usual is the 0.9 quantile of that weekday's served dates
   (within the profile's two years); days without service are not counted, so a placeholder service to 2099, or a cut-back
   timetable longer than the full one, does not make a few trips usual. This
   catches holidays and cut dates.
3. The pick is the Monday-start week nearest the middle of legacy's window in
   the target year (5 May, or 6 November south of the equator, by the study
   area's centre) in which every analysed day runs in every feed and is reduced
   in none. Of two weeks as near, the one whose analysed days come nearer the
   anchor wins, then the earlier. It becomes `date_range = [Monday,
   Monday + 7)` and `representative_date` = the first analysed day.
4. When the feeds share no such week, each gets its own by the same rule, and a
   feed with no full week gets its nearest analysed day; a feed that runs on none
   of the analysed days is left out.

Milan, 13 Oct 2026: ATM's feed runs about 25,000 weekday trips to 2 October and
about 9,000 after, so the pick is 14–18 September, the first full week the ATM
and Trenord feeds share.

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `GtfsLoaderParams` and read the region
   polygon from the upstream `region` loader's `region_record_ref`
   feature.
2. For each feed in `feed_paths` (`_compute_one_feed`): cut the zip to the
   study area (`_gtfs_slim.area_slim_zip`), read the cut via
   `gtfs_kit.read_feed`; apply the `route_types` / `agency_ids` filters;
   apply the GTFS-spec arrival↔departure fallback fill unconditionally
   (so arrival-only feeds don't produce NaN headways); optionally
   interpolate `stop_times`; expand `frequencies.txt` template trips into one
   trip per departure (`Feed.expand_frequencies`; a template's own times are
   ignored, as GTFS Best Practices say) for the served-stops gate and
   `num_trips` under every model, and for the headways under `gtfs_kit` (the
   `legacy` models keep their own frequency rule: the weighted `headway_secs`,
   with the share of the analysed days the trip runs as its coverage).

   **The area cut.** `stop_times` is streamed (pyarrow, every column as text)
   and only the rows of trips that call at a stop inside the region polygon
   (grown by 1e-6°, so a boundary stop is never lost to float parsing) are
   kept, each trip whole. `trips`, the calendars and every other member are
   copied unchanged, so the feed-wide decisions read the whole feed: whether
   to split by direction, the feed's date span (after the `route_types` /
   `agency_ids` filters, or before them under `coverage_model:
   reported_service`), and the `interpolated` flag (a trip anywhere with an
   untimed row sets it). The stop times kept are written with no leading zero
   beyond two hour digits (`010:00:00` as `10:00:00`, the form the window is
   stored in), so every reader parses one form: gtfs-kit and pandas read both
   alike, and legacy's counter, which compares times as text, read `010:00:00`
   as before `07:00:00`. A one-digit hour (`7:15:00`, which GTFS allows) is left
   as written: legacy GHSCI loses it, and `legacy_corrected` reads it. A time
   with an hour too large for pandas (twenty digits, which `pd.to_timedelta`
   failed on even when told to coerce) is no time to the in-window count, the
   interpolation and `legacy_corrected` (`_gtfs_calendar.feed_time_seconds`).
   gtfs-kit's statistics are handed only the trips with stop times, so a day on
   which only trips outside the area run is a day with no service there (see
   §6). `shapes.txt` is dropped; the loader never reads it. Every per-stop value is unchanged, field by
   field (`tests/unit/test_gtfs_area_slim.py`); a national feed's
   `stop_times` never sits in memory whole (Lisbon's TML feed 9.4 → 6.9 GB
   peak, Belgian SNCB for Ghent 2.6 → 1.6 GB; a city feed such as Rome's keeps
   nearly every trip and gains nothing).
3. Compute per-stop headway with `compute_stop_stats(dates=[representative_date],
   headway_start, headway_end, split_directions=...)`. When the
   per-direction split is on (the v2 default), aggregate to one row per
   stop by taking the **MIN of per-direction `mean_headway`** (Conveyal
   R5 / OpenTripPlanner convention).
4. Compute the in-window trip count per stop independently — `gtfs-kit`'s
   `num_trips` counts all-day trips, so it cannot serve as the
   served-stops gate. Only stops with at least one in-window trip after
   the operator's filters are emitted.
5. Namespace each `stop_id` as `{feed_id}:{stop_id}`, where `feed_id` is the
   first 16 hex digits of the zip's SHA-256 (the same bytes give the same
   feature ids, whatever the file is called; an upload is staged under a new
   random name each apply), and concat across
   feeds (no spatial merge — the indicator's buffer naturally unions
   nearby stops).
6. Emit one `pt_stop` point `FeatureWrite` per served stop intersecting
   the region polygon, with a deterministic UUID5 feature id and an
   `attributes_json` recording `headway_min`, `num_trips` (the in-window
   count), `route_types`, `agency_ids`, `time_window`, `interpolated`, and
   `split_directions` — plus, since the methodology-v1 work,
   `service_coverage` (the share of the requested analysis dates inside the
   feed's calendar span on which the stop has a departure IN the window, under
   every model; `headway_min` alone averages over served dates only, so a stop
   served two days in ten looked exactly as frequent as a daily one),
   `headway_p85` (85th percentile of the per-date mean headways; reported,
   not gated) and `dates_outside_feed_span` (requested dates outside the
   feed's declared calendar span: absence of data, not of service, so they
   are left out of the headways and the share; logged, never an error; a
   feed with no requested date inside its span gives no stops). Under
   `coverage_model: reported_service` (`v1`) the share is that of the
   direction whose headway is reported, its span the whole timetable's (a
   mode whose own calendar ends midweek is not running on the days after),
   and two attributes are added: `coverage_basis_days` (how many dates the
   share is taken over) and `coverage_unmeasured` (one date: the share of one
   day says nothing of the others, so `service_coverage` is null). A stop
   served one way every 10 minutes on Mondays only, and the other way hourly
   every weekday, has a 10-minute headway and a coverage of 0.2 (it was 1.0).
   Under `methodology: v1` the frequent-service predicates
   (`headway_le_{20,30}`) also require `service_coverage >= 0.8`, and count
   no stop with `coverage_unmeasured` (so a `v1` project measured on one day
   has no frequent stop; the loader logs it); a record without the attribute
   (pre-coverage artifact) passes on headway alone until the loader
   re-derives it. The map's stop card says so ("Not counted: measured on one
   day").

   **No frequency cutoff is applied and none is recorded.** Every stop is emitted with
   its measured `headway_min`; the threshold belongs to the consumer. The producers
   that gate on frequency (`sp_distance_pt_gtfs_freq_{20,30}_m`) carry their own
   slug-encoded cutoff, and the map classifies client-side. A `threshold_class` param
   plus `threshold_min` / `passes_threshold` attributes used to exist here; they drove
   no indicator (this doc claimed they "pass the indicator gate" — they did not), so
   they were removed rather than made configurable.

**Tier-2 stats cache.** The expensive part (steps 2–5: `gtfs_kit.read_feed` +
`compute_stop_stats` across all feeds, region-clipped) runs inside the shared
`_artifact_cache.get_or_build`, keyed by `ctx.input_fingerprint` (feed bytes via
the source parts + stats params + region identity) under
`ctx.artifact_dir/stats/<fp16>/stop_records.json`. A rebuild with unchanged
inputs reuses the cached stop records (gtfs-kit is **not** re-run); a changed
feed / param / region → a new fingerprint → recompute; `ctx.force_refresh`
recomputes regardless. The cheap feature emission (step 6) runs from the records
either way.

**Source pins** ([ADR 0024](../../../adr/0024-source-pins.md)). The loader has no
`source_fingerprint`: the feeds' bytes enter the run through its source parts, one
per feed, and the run's identity is a digest over their SHA-256s. The parts:

- a fetched feed: `dataset_id` when the spec names a copy, else `feed_id`
  (`settings.gtfs_links.feed_source`, which the cache's seed of older pins also
  uses). The selector is the provider, the feed id and the copy id (or the URL of
  a link), so it is known before anything is downloaded; the pin's identity is
  the SHA-256 of the file read. `replaced_in_place` is true for a link
  (`provider: "url"`) and for any feed without a `dataset_id` (the catalogue's
  latest copy and Transitland's feed change under the same address), false for a
  named Mobility Database copy.
- an upload: `upload:{i}`, its place in `feed_paths`; the selector is the file's
  bytes (it is staged under a new name on every apply).

A pinned feed whose bytes now differ (the upstream moved after the copy left the
cache) fails alone, as `source_pin_unavailable` ("Transit timetable {feed_id}");
every pin stays, since a failed step never moves one. Removing a feed drops its
pin; adding one resolves it afresh. The prefetch (`source_selector_params`) needs
no runtime params, so the orchestrator finds the pins before any download, and a
pinned feed is served from the cache.

A link's cached copy is held in a slot of its own owner
(`link_cache_scope`, passed as `link_project_id`), so a link that another owner
pinned never serves or overwrites this owner's copy. Known limit: an owner who only
checked a link on the settings page (no pin) can have another owner's run served
the download from the shared slot.

`external_file_reports` (optional runner hook) reports one entry per
configured feed zip (`format="gtfs.zip"`) for the raw-zone
`catalog.file_asset` inventory — the runner hashes + stats each file and
registers the rows at ingest time (see `05_DATA_PIPELINE.md` "Raw-zone
inventory").

## 5. Validation & expectations

`GtfsExpectations` overrides one inherited gate.

- `expected_min_features` — set to `0` because synthetic test fixtures
  may legitimately have zero in-window trips. Real-city applies tighten
  this via project config.
- `expected_min_observations`, `expected_min_relationships` — inherited;
  keep the `ExpectationSet` default of `0` (the loader produces
  neither).

## 6. Error conditions

- `ValueError` — `feed_paths` is empty, or `representative_date` is not
  8 digits (both raised at param-parse time by field validators); a
  `feed_path` is a symlink (rejected when its source is resolved — pass the
  regular-file target); the region feature `region_record_ref` is not
  found in the upstream `region` loader's results.
- `GtfsNoStopsInArea` (`error_code = "gtfs_no_stops_in_area"`, a
  `ValueError`) — no feed has a stop in the study area served in the chosen
  hours on the chosen days, so the layer would be empty. An analysed day on
  which only trips outside the study area run (a weekday line on a Saturday,
  a line that ends partway through the week) gives no stop: gtfs-kit, handed
  only the trips with stop times after the area cut, has no trip for that day
  and skips it, where it used to fail on an empty join (`At least one trip
  direction ID value must be non-NaN`, or `KeyError: 'start_time'` pooled).
  The run's failure screen sends the user to the public transport settings.
- `GtfsFeedUnreadable` (`error_code = "gtfs_feed_unreadable"`, a
  `ValueError`) — `gtfs-kit`'s `compute_stop_stats` still fails on a feed
  for the chosen days, or a feed's files cannot be read as GTFS where the run
  reads them (the day pick, the zip of feeds, the area cut, `gtfs_kit.read_feed`):
  a zip or CSV that does not parse, a field gtfs-kit cannot type (a weekday flag
  `x`), a date or size past what Python holds (`_gtfs_fetch.UNREADABLE`, which
  the settings routes read with too). A refusal that names itself keeps its code;
  `GtfsFeedRefused` (a zip too large, a zip bomb, calendars larger than any real
  feed's) carries this one. The code is the one the settings page gives a
  timetable it cannot read; the run's failure screen sends the user to the
  public transport settings to use another copy or another timetable.
- `GtfsSameFeedTwice` (`error_code = "gtfs_service_day_invalid"`, a
  `ValueError`) — one file listed twice, on its own or inside a zip of feeds,
  with different days. The resolver refuses one catalogue feed and copy, or one
  upload, listed twice with different days before the run, with the same code
  (`UnresolvableConfigError`).
- `FileNotFoundError` — a feed file in `feed_paths` does not exist
  (raised when its source is resolved).

## 7. Finding and checking feeds (settings page)

Two project-scoped GETs feed the settings list. The study area is the draft's
region, buffered as this loader reads it, and the server resolves every feed URL
from its catalogue copy.

- **`/projects/{id}/gtfs/candidates`** (`rank_candidates` in `_gtfs_fetch.py`) names the Mobility Database feeds worth checking for the area, without downloading any. A catalogue box is extracted from every stop of a feed, so one stray stop (at (0, 0), which the canonical validator flags as `point_near_origin`) stretches it across a continent: the box only chooses which feeds to check, and **the settings page lists a feed once its check finds stops inside the area polygon** (as Transitland places a feed by the hull of its stops). The answer also says whether this server can keep a pasted link's key (`link_keys`: `gtfs.link_secret_keys` is set); without it the page refuses a link with a query string before adding it, as the draft's save would (`gtfs_link_key_unkept`). Which feeds:
  - those whose box intersects the area polygon itself, not its bounding box (a box grazing Turin's bounding box from France is no candidate);
  - with `?q=`, up to 50 matches by operator, name or place anywhere. A feed with no box (Melbourne's PTV) is found only this way.

  How they are ordered and grouped:
  - Current feeds come before expired ones (`inactive`, or `deprecated` without a replacement); then by coverage × specificity^0.5 of the box against the area's bounding box; then official first.
  - A box more than 1000× the area, or a broken one (impossible coordinates, or reaching (0, 0) across more than 5°), puts the feed in a separate `wide` list: the page checks it only when the national and international group is opened. The NL aggregate, whose box a stray stop stretches to (0, 0), is Amsterdam's feed this way.

  On the page: a feed is listed when its check finds stops in the area; one whose server cannot be checked before Add (no range requests, a check that failed, stops too large to read) folds into "N more cross your area but can't be checked until added"; one with no stops in the area is left out. A search lists every match with its check.
- **`/projects/{id}/gtfs/feeds/mobilitydatabase/{feed_id}`** (`quick_check` in `_gtfs_check.py`) reads the zip with HTTP range requests (`RangeFile`) and returns:
  - the modes (`routes.txt`);
  - the first and last service date (`calendar*`; a field a row leaves out, or a date not of 8 ASCII digits, is no date);
  - the stops inside the area polygon, as a count and up to 2,000 points for the map;
  - the `stops.txt` CRC, which shows two feeds are the same network;
  - `feed_info`;
  - the dataset id, when it is confirmed (see below).

  Limits: a member over 16 MB compressed is skipped and its fact is null; the deadline is 10 s, four checks run at once, the rate is limited per user, and results are cached 6 h. `stop_times` is never read here.

  Measured on live feeds (2026-10-13): ATM Milan (35 MB) took 4.3 s, and the NL national feed (249 MB) took 7.0 s.

  The confirmed dataset id is `{feed}-{Last-Modified %Y%m%d%H%M}`, kept only when that immutable copy answers with `latest.zip`'s ETag.

- **`POST /projects/{id}/gtfs/downloads`** downloads a catalogue feed when it is added (the copy the row's check confirmed, or the latest), or a pasted link, and returns `202 {id}` at once. A new link is always downloaded afresh, so nobody learns from the cache what someone else fetched; once pinned, its cached copy serves. A link that is not plain https is refused at once (`gtfs_link_refused`), one on a private address when it is fetched; a download stops after 30 minutes (a link's after `gtfs.link_download_deadline_s`, 10 minutes by default, as in a run), with 60 s per read. A link comes as the project keeps it, and the project's kept key is put back for the download; or as pasted, with its key in it, before the page has reloaded the saved draft. Each user may start 30 downloads an hour and 10 new links: a link not yet pinned counts every time, a pinned one once per link. The settings page stores a pasted link as the browser reads it (`new URL(…).href`), and only when the server's rule for a link takes that reading; the two rules are checked on the same cases (`tests/fixtures/gtfs_links.json`), so a link the browser repairs (`https:/host`, `https://@host`) is never saved as typed, which the draft's save would refuse. The id covers the project's days, hours and filters, and whether blank stop times are interpolated (the methodology's choice when the project makes none), as well as the file, so after a change of days or of method the card's check is run again (from the cached file); a card shows the answer for its latest inputs, never a late one for earlier inputs. **`GET …/downloads/{id}`** reports `queued`, `downloading` (bytes so far), `checking`, `ready` or `failed` (with an error code). A timetable whose file has changed since it was pinned is not offered a new copy on its card: the run fails as `source_pin_unavailable` and "Check for source updates" moves every source at once. The card of a feed fixed to a dated Mobility Database copy offers *Use the latest copy* (it removes the `dataset_id` from the draft; save and apply to use it). A settings re-check of a pinned link does not overwrite its cached copy. Days or hours the loader cannot measure (a band that is not `HH:MM:SS` or ends before it starts, a stated day the hours do not cover) are `gtfs_service_day_invalid`: a `422` from `GET …/gtfs/days`, and a failed download's code, never `gtfs_feed_unreadable`; the settings page refuses such hours before saving them, clears every timetable's stated days (shared or its own) the new hours do not measure, and picks days from the hours being set, not from the server's answer for the hours saved before.
  - The download goes into the same Tier-1 cache the run reads, so the run does not download it again.
  - When it is ready, the full check (`full_check` in `_gtfs_check.py`) adds:
    - the file's SHA-256;
    - the quick check's facts, read from the file;
    - the stops the run will measure.

    That last count comes from the loader's own `_compute_one_feed` on the feed alone, over the days the project will use for it (the days its own timetable states, else the pick among the timetables that state none plus this one) and the project's hours, so it cannot differ from the run's. Days of its own that the hours do not measure fail the check with `gtfs_service_day_invalid`, as they fail the run.
  - The registry lives in the API process; a restarted server answers 404, and the client starts the download again from the caches.
- **`/projects/{id}/gtfs/feeds/mobilitydatabase/{feed_id}/datasets`** (`_mdb_api.py`) lists a feed's earlier copies, when the deployment has a Mobility Database refresh token (`gtfs.mobilitydatabase_refresh_token`). The settings page no longer calls it (the "Use the {year} copy" offer is gone: a copy newer or older than the latest is reached by the pin and the update check); the route stays. Without a token it answers `available: false` and asks nothing. Every reply of the API is read through a model, so one of another shape is `gtfs_catalogue_unavailable`, and the client's one-request-a-second wait is spent outside its lock.
- **`/projects/{id}/gtfs/days`** returns the hours (the first timetable's, or the methodology's default ones) and the days `pick_days` gives for the draft's timetables, `per_feed` in their order. A link with a key is read with it put back. A fetched feed's three calendar members are read with range requests (10 s at most, the zip directory checked like a downloaded zip's) and its trips per date cached 6 h; a pinned one is read from the copy that was added (its trips per date are kept by SHA-256 when its download is checked); an uploaded one is read from its file. A timetable that cannot be read here (a Transitland feed, which needs the key; a server without range support; calendars over 16 MB compressed; a zip or calendar that does not parse) is left out of the pick on its own, with `null` in `per_feed`; the others' days are still picked.

No settings route answers a timetable it cannot read with a 500 (`tests/unit/test_gtfs_input_hardening.py` runs random calendars through the days route and the quick check): what reading a GTFS file that is not one raises (`_gtfs_fetch.UNREADABLE`) is `gtfs_feed_unreadable` (422) from the quick check, a timetable left out by the days route, and a failed download's code.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`11_INDICATOR_CATALOG.md`](../../11_INDICATOR_CATALOG.md) — the transit-access indicators that consume `pt_stop` headway
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
