---
loader_class: GtfsLoader
module: ghsci.loaders.builtins.gtfs
integration_role: gtfs
provider: derived
standardized_contract: gtfs_v1
transformation_steps: [derive]
upstream_loaders: [region]
produces_feature_types: [pt_stop]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: GtfsLoaderParams
parameters_fields:
  [agency_ids, feature_type_id, feed_paths, fetch_cache_dir, fetch_feeds, interpolate_stop_times, legacy_no_direction_split, region_record_ref, representative_date, route_types, source_record_ref_prefix, threshold_class, time_window, transitland_api_key]
expectation_set: GtfsExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships, suite_failure_threshold]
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
time windows, NACTO frequency thresholds, GTFS route_types) pinned in
`ghsci.loaders.taxonomies.gtfs_vocab`.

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
| `fetch_feeds` | `list[dict]` | `[]` | one of † | Mode B (service-fetch): per-feed `GtfsFetchSpec` dicts (provider + feed_id + download_url) selected from an aggregator. `resolve_runtime_params` downloads each into `fetch_cache_dir` and appends its local path to `feed_paths` before `source_fingerprint` runs — so `derive` then sees uploads and fetched feeds uniformly. |
| `fetch_cache_dir` | `str \| None` | `None` | when `fetch_feeds` set | Cross-project cache root for fetched feeds, injected by the resolver from `DeploymentConfig.cache.dir_for("gtfs")`. |
| `transitland_api_key` | `str \| None` | `None` | Transitland feeds only | Transitland API key, injected by the resolver from `DeploymentConfig.gtfs.transitland_api_key` (the single config source). Mobility Database feeds need none. |
| `representative_date` | `str` | — | always | `YYYYMMDD` service day for the headway computation. No auto-pick — the loader fails loud if the feed doesn't run on this date. |
| `time_window` | `TCQSMTimeWindow` | `weekday_am_peak` | — | TCQSM time-of-day bucket. Default matches the legacy GHSCI v0 paper window (weekday AM peak 07:00-10:00). |
| `threshold_class` | `NACTOFrequencyClass` | `frequent_20` | — | NACTO frequency-class threshold; stops with `headway_min` ≤ this pass the indicator gate. `frequent_30` gives bit-exact Boeing & Higgs (2022) parity. |
| `route_types` | `list[RouteType] \| None` | `None` | — | Filter trips to these GTFS `route_type` codes. `None` keeps all 10 supported types. |
| `agency_ids` | `list[str] \| None` | `None` | — | Filter trips to these `agency_id`s. `None` keeps all agencies. |
| `interpolate_stop_times` | `bool` | `False` | — | When `True`, linearly interpolate null `stop_times` arrival/departure times per trip. Opt-in for older feeds; clean post-2018 feeds don't need it. |
| `legacy_no_direction_split` | `bool` | `False` | — | When `True`, skip the per-direction split + min-across-directions aggregation, restoring bit-exact GHSCI v0 paper parity. |
| `source_record_ref_prefix` | `str` | `pt_stop` | — | Prefix for each emitted feature's `source_record_ref` (`{prefix}_{feed_id}:{stop_id}`). |

`feed_paths` is rejected when empty; `representative_date` is rejected
unless it is exactly 8 digits (`gtfs-kit` consumes the no-separator
`YYYYMMDD` shape).

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `GtfsLoaderParams` and read the region
   polygon from the upstream `region` loader's `region_record_ref`
   feature.
2. For each feed in `feed_paths` (`_compute_one_feed`): read via
   `gtfs_kit.read_feed`; apply the `route_types` / `agency_ids` filters;
   apply the GTFS-spec arrival↔departure fallback fill unconditionally
   (so arrival-only feeds don't produce NaN headways); optionally
   interpolate `stop_times`.
3. Compute per-stop headway with `compute_stop_stats(dates=[representative_date],
   headway_start, headway_end, split_directions=...)`. When the
   per-direction split is on (the v2 default), aggregate to one row per
   stop by taking the **MIN of per-direction `mean_headway`** (Conveyal
   R5 / OpenTripPlanner convention).
4. Compute the in-window trip count per stop independently — `gtfs-kit`'s
   `num_trips` counts all-day trips, so it cannot serve as the
   served-stops gate. Only stops with at least one in-window trip after
   the operator's filters are emitted.
5. Namespace each `stop_id` as `{feed_id}:{stop_id}` and concat across
   feeds (no spatial merge — the indicator's buffer naturally unions
   nearby stops).
6. Emit one `pt_stop` point `FeatureWrite` per served stop intersecting
   the region polygon, with a deterministic UUID5 feature id and an
   `attributes_json` recording `headway_min`, `num_trips` (the in-window
   count), `route_types`, `agency_ids`, `time_window`, `threshold_class`
   / `threshold_min`, `passes_threshold`, `interpolated`, and
   `split_directions`.

**Tier-2 stats cache.** The expensive part (steps 2–5: `gtfs_kit.read_feed` +
`compute_stop_stats` across all feeds, region-clipped) runs inside the shared
`_artifact_cache.get_or_build`, keyed by `ctx.input_fingerprint` (feed bytes via
`source_fingerprint` + stats params + region identity) under
`ctx.artifact_dir/stats/<fp16>/stop_records.json`. A rebuild with unchanged
inputs reuses the cached stop records (gtfs-kit is **not** re-run); a changed
feed / param / region → a new fingerprint → recompute; `ctx.force_refresh`
recomputes regardless. The cheap feature emission (step 6) runs from the records
either way.

`source_fingerprint` SHA-256-hashes the bytes of every feed (order
significant; symlinks rejected) so a monthly feed refresh at the same
path forces a fresh ingestion run.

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
- `suite_failure_threshold` — inherited; default `0.2`.

## 6. Error conditions

- `ValueError` — `feed_paths` is empty, or `representative_date` is not
  8 digits (both raised at param-parse time by field validators); a
  `feed_path` is a symlink (rejected in `source_fingerprint` — pass the
  regular-file target); the region feature `region_record_ref` is not
  found in the upstream `region` loader's results; `gtfs-kit`'s
  `compute_stop_stats` fails on a feed for the chosen date.
- `FileNotFoundError` — a feed file in `feed_paths` does not exist
  (raised in `source_fingerprint`).

## 7. Legacy parity

The default workflow follows the Conveyal R5 / OpenTripPlanner
convention (per-direction split, then MIN headway). Two knobs restore
GHSCI v0 paper parity: `legacy_no_direction_split=True` uses the
un-split `mean_headway` directly (the legacy formula under-reported
headway on bidirectional rail), and `threshold_class="frequent_30"`
matches Boeing & Higgs (2022). v2 deliberately deletes the legacy
`get_weekly_extract_start_date` heuristic (~100 LOC of magic) —
`representative_date` is required with no auto-pick.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`11_INDICATOR_CATALOG.md`](../../11_INDICATOR_CATALOG.md) — the transit-access indicators that consume `pt_stop` headway
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
