---
loader_class: OsmLoader
module: ghsci.loaders.builtins.osm
integration_role: osm
provider: OpenStreetMap
standardized_contract: vector_v1
transformation_steps: [raw_fetch, standardize_to_geoparquet, to_curated]
upstream_loaders: [region]
optional_upstream_loaders: []
produces_feature_types: []
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: OsmLoaderParams
parameters_fields:
  [aoi_bbox, fetch_timeout_seconds, keep_all_tags, osm_extract_source, require_network_coverage, reuse_cached_extract_max_age_days, sidecar_timeout_seconds, source_path, tags_filter]
expectation_set: OsmExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_records, expected_min_relationships, expected_source_crs]
---

# OsmLoader specification

## 1. Purpose

`OsmLoader` is the **multi-step external loader for OpenStreetMap PBF
input**: it lands a `*.osm.pbf` file into a Standardized GeoParquet asset
via QuackOSM (DuckDB-spatial-native). It is the single OSM ingest that
the OSM derivation loaders — `PoiLoader`, `NetworkLoader`,
`OpenSpaceLoader` — all read to derive their curated features: one
ingest, many derivations, matching the medallion zones in
`05_DATA_PIPELINE.md`. `OsmLoader` itself emits no curated rows — the
Standardized parquet *is* its deliverable.

## 2. Identity

- **Integration role** — `osm`
- **Provider** — `OpenStreetMap` (external fetch; not `derived`)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `region` (the project AOI bounds the ingest)
- **Optional upstreams** — none
- **Produces** — no feature types, no relationships, no observations.
  The deliverable is a Standardized GeoParquet asset consumed by the
  downstream OSM derivation loaders.

## 3. Configuration parameters

`OsmLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `require_network_coverage` | `bool` | `False` | Resolver only | The legacy network workflow rejects a passthrough PBF without declared bounds before conversion. The network loader still checks the exact buffered extent. Source presets cannot override this flag. |
| `source_path` | `str \| None` | `None` | Mode A | Local path to a `*.osm.pbf` file. When set, takes precedence over auto-fetch. When `None`, Mode B auto-fetch runs; `aoi_bbox` is then required but is normally supplied by the runtime region-derivation hook (see `aoi_bbox`) rather than the operator. |
| `tags_filter` | `dict[str,Any] \| None` | `None` | — | Tag-filter passed to QuackOSM at standardize time so operators can avoid persisting OSM objects they don't need. `None` keeps all tags. |
| `keep_all_tags` | `bool` | `True` | — | When `tags_filter` is set, whether QuackOSM keeps OTHER tags on a matched object. Default keeps everything (downstream loaders may need adjacent tags). |
| `aoi_bbox` | `tuple[float,float,float,float] \| None` | `None` | Mode B | `(min_lon, min_lat, max_lon, max_lat)` in EPSG:4326. `standardize` clips the PBF to this bbox; auto-fetch uses it to discover the smallest containing extract. **Not set by the resolver** — when absent, `OsmLoader.resolve_runtime_params` (a runner hook) derives it from the resolved region geometry (the buffered acquisition region when a buffer is configured) for *every* region kind, since `place`/`file` bounds are only known at run time. Operator-supplied `aoi_bbox` always wins. |
| `osm_extract_source` | `str` | `Geofabrik` | — | Mode B extract provider — `"Geofabrik"`, `"BBBike"`, `"OSMfr"`, or `"any"` (smallest covering extract across all providers). Default `"Geofabrik"` for reproducibility (daily snapshots with MD5 sidecars); `"OSMfr"` often downloads less in Europe (finer granularity) but has no MD5 sidecar; `"any"` is byte-optimal but provider-nondeterministic. |
| `fetch_timeout_seconds` | `float` | `600.0` | — | HTTP timeout for the auto-fetch PBF download (10 minutes). |
| `sidecar_timeout_seconds` | `float` | `30.0` | — | HTTP timeout for the lightweight `.md5` sidecar GET + HEAD fallback used by auto-fetch fingerprinting. |
| `reuse_cached_extract_max_age_days` | `float` | `15.0` | `>= 0` | Auto-fetch: when a new AOI resolves to an extract already in the cache (downloaded for another project), reuse that snapshot if it was downloaded at most this many days ago instead of downloading the provider's current one. `0` disables. Ignored by "check for updates" and "Refresh sources". |

The loader has two fetch modes. **Mode A** (operator-supplied): set
`source_path` to a local PBF (e.g. an uploaded extract). **Mode B** (AOI
auto-fetch): leave `source_path` as `None` — the loader resolves the
smallest containing Geofabrik / BBBike / OSMfr extract and downloads it.
In both modes `aoi_bbox` (the clip / extract-discovery AOI) is normally
**derived at run time from the resolved region** by the runner hook
`OsmLoader.resolve_runtime_params`, so neither the operator nor the
resolver must pre-compute it; an explicit `aoi_bbox` in params overrides
the derivation.

## 4. Behavior

Three transformation steps, executed in order.

1. **`raw_fetch`** — validate `ctx.params` into `OsmLoaderParams` and
   land the source PBF. Mode A (`_fetch_raw_operator`) streams the
   operator-supplied file into the per-run Raw zone. Mode B
   (`_fetch_raw_auto`) resolves the AOI to an extract URL via QuackOSM's
   auto-region API and lands the extract in the **durable cross-project
   Tier-1 cache** (`cache.dir/osm/<key>`, via the shared
   `_artifact_cache.get_or_build`), keyed by the extract identity
   (`extract_id` + typed validator kind/value) — all known *before* download. A
   rebuild, or a sibling project in the same region, **reuses** the cached
   extract instead of re-downloading; a new Geofabrik publication (changed
   upstream md5) is a new key → a fresh download; `ctx.force_refresh`
   re-downloads regardless. The download verifies the bytes against the
   upstream `.md5` sidecar (ETag and Last-Modified remain opaque validators and
   are never inferred to be MD5 from their shape). Transport failures and
   retryable HTTP statuses use bounded jittered retry. Partial downloads resume
   only when an ETag/Last-Modified `If-Range` request receives a matching HTTP
   206 `Content-Range`; an ignored Range response safely restarts the file.
   a mismatch raises inside the staging build, so a corrupt PBF never lands
   as a cache hit. Cache-disabled runs land in per-run scratch without reuse.
   **Pinned snapshots** ([ADR 0024](../../../adr/0024-source-pins.md)). The loader's one source part (`""`) has the selector the AOI bbox plus the extract provider (or an operator file's path), so a new region re-resolves without an update check. The pin is `replaced_in_place`: the provider overwrites the extract daily. A successful run pins the project to its extract: the
   pin (`cache_project_sources`) records the extract identity and the raw
   SHA-256 of the bytes it resolved to, and its `ResolvedSource` as JSON. On an
   ordinary rerun (`use_available`) the project's own pin is the extract it
   reads: the loader rebuilds the URL and validator from it and never resolves
   again, so another project's update check, which moves the shared
   `cache_sources` selection, never moves this one. The source prefetch is
   handed the same pin. Resolution reads that SHA-256 back for
   the identity (`ResolvedSource.content_sha256`), and a download for a pinned
   identity must reproduce those bytes: anything else the URL serves is refused
   before it lands. Geofabrik replaces each region's file under the same URL
   daily, so once the pinned extract is gone the URL holds only a newer one. The
   cache's LRU budget never evicts it (see `CACHING.md`); it can still be lost
   outside the app. While the clipped PBF cut from the pinned bytes is
   still kept, `fetch_raw` does not download: it returns a `RawAsset` with the
   pinned SHA-256 at the extract's cache location, now empty
   (`metadata_json["raw_evicted"] = true`), and `standardize` reads the clip and
   the GeoParquet parsed from it. The clip is accepted by its recorded digests,
   not its path or name: the catalog's member digest is the one its manifest
   states, its manifest names the pinned raw SHA-256 it was cut from, and its
   bytes are hashed once against that digest. The source prefetch skips a
   pinned extract that has left the cache and leaves it to `fetch_raw`. An
   extract below `_osm_clip.MIN_CLIP_BYTES` is never clipped (the raw is read in
   place), so once evicted it has nothing to rerun from; neither has a project
   whose region changed, since the clip is cut to the old one.
2. **`standardize_to_geoparquet`** — run QuackOSM `convert_pbf_to_parquet`
   with optional AOI clipping (`geometry_filter` from `aoi_bbox`) and the
   `tags_filter` / `keep_all_tags` passthrough. The standardized
   GeoParquet keeps OSM's native EPSG:4326 (the single-reprojection-step
   invariant — downstream loaders reproject to project metric CRS). The
   parquet's `geo` metadata is parsed for the PROJJSON CRS block; when
   `expected_source_crs` is set and the parquet's CRS disagrees, the step
   raises `ExpectationSuiteFailed`.
   **Durable + reusable landing (Tier-2 artifact cache).** The parquet lands
   via `_artifact_cache.get_or_build` in `<artifact_dir>/standardized/<key16>/
   osm.parquet`, keyed by everything that determines its bytes (raw PBF content
   hash, `tags_filter`, `keep_all_tags`, `aoi_bbox`). The runner re-invokes the
   whole chain on every apply (the `reused` ingestion_run flag governs status,
   not the data path), so this reuse-skip lives inside `standardize`: when the
   keyed parquet already exists, QuackOSM is **not** re-invoked — the prior
   parse is reused (avoiding the "PBF tax"); `ctx.force_refresh` re-parses
   regardless. The helper stages in scratch and atomically promotes, so a crash
   mid-parse never leaves a half-landed parquet. When no durable `artifact_dir`
   is plumbed (legacy callers / tests), it falls back under the scratch
   `standardized_dir` — degrading to re-parse-each-run rather than failing.
   **AOI pre-clip (internal).** QuackOSM reads the whole file
   (`ST_READOSM`) and applies `geometry_filter` in SQL from there: the filter
   streams, so intermediate disk stays bounded, but every element is still
   decoded. A city inside a large national extract therefore pays for the whole
   country — Ljubljana inside `slovenia-latest` (311 MB, 41.9 M nodes, 5.3% in
   the AOI) measured **5,724 s**. So when the raw PBF exceeds
   `_osm_clip.MIN_CLIP_BYTES` (32 MB), `standardize` first publishes a durable,
   consumer-complete PBF for the buffered acquisition bbox. The accelerated
   backend runs native `osmium extract --strategy smart` and completes ways plus
   `type=multipolygon` / `type=boundary` relations—the only relation kinds
   QuackOSM materializes as geometries. It deliberately does not expand route,
   restriction, or administrative super-relation graphs. Turin's 586 MB source
   measured 104.33 s / 18.22 MB through the legacy pyosmium selector versus
   1.7–1.9 s / 13.41 MB through this contract; both produced the exact same
   363,323 standardized feature ids, tags, and geometry bytes. Native extraction
   is admitted only with at least 6 GiB available memory (3.81 GiB measured peak)
   and falls back to the slower pyosmium superset when the binary or memory is
   unavailable. The `geometry_filter` is still passed, so geographic filtering
   remains enforced by QuackOSM too. The prepared-PBF cache key includes its
   contract version; a contract change cannot silently reuse a legacy extract.
3. **`to_curated`** — emits an **empty `CuratedWriteBatch`** (the
   Standardized parquet is the deliverable). Validates the
   `expected_min_records` gate inline, since the runner's expectation
   evaluation only checks counts against the empty batch and would
   otherwise always pass.

Source resolution folds source-content identity into the ingestion idempotency
key: Mode A hashes the file bytes (SHA-256); Mode B returns
`sha256("<extract_id>|<validator_kind>|<validator_value>")`. Keeping the
validator kind explicit prevents a 32-character ETag from being mistaken for
an MD5 checksum.

As an external-fetch loader, the `RawAsset` returned by `fetch_raw` (the
PBF — staged upload or downloaded extract) is registered by the runner as a
raw-zone `catalog.file_asset` row at ingest time, reusing the fetch's
sha256 (see `05_DATA_PIPELINE.md` "Raw-zone inventory").

## 5. Validation & expectations

`OsmExpectations` extends `ExpectationSet` with two OSM-specific fields
on top of the four inherited gates.

- `expected_min_records` — default `1`. The standardized GeoParquet must
  carry at least this many OSM objects after AOI clipping. Empty-AOI
  runs (water-only, miscoded bbox, Antarctica) fail the gate loud in
  `to_curated`.
- `expected_source_crs` — default `"EPSG:4326"`. OSM is canonically
  EPSG:4326; pinned so a future fetcher that produced a reprojected file
  fails loud in `standardize`. Set `None` to disable the CRS gate.
- `expected_min_features`, `expected_min_observations`,
  `expected_min_relationships` — inherited; keep their `ExpectationSet`
  default of `0` (the loader produces none of these).

## 6. Error conditions

- `FileNotFoundError` — Mode A `source_path` does not exist (raised in
  both `source_fingerprint` and `fetch_raw`).
- `ValueError` — Mode B `aoi_bbox` is `None`; no extract source covers
  the AOI bbox; the upstream exposes neither a `.md5` sidecar nor an
  ETag / Last-Modified header (cannot pin a fingerprint); the MD5
  sidecar host is unreachable; a downloaded PBF's MD5 does not match the
  upstream and the sidecar, read again, does not name the MD5 that arrived
  (damaged in transit — the staging dir is torn down and the operator reruns
  the apply).
- `SourcePinUnavailable` (a `ValueError` from `ghsci.loaders.pins`, `error_code`
  `source_pin_unavailable`, `dataset` "OpenStreetMap extract") — the
  extract the source is pinned to is no longer cached, nothing of it is left to
  rerun from, and the URL now serves a newer one: the downloaded MD5 is the one
  the sidecar names now, or the bytes are not the pinned SHA-256. Rerunning
  cannot help; a source update check moves the project to the newer extract,
  and its results change. The newer bytes never land under the pinned key.
- `FileNotFoundError` — `standardize` was handed a pinned extract that has left
  the cache and its clip went too in between.
- `ExpectationSuiteFailed` — the standardized parquet's CRS disagrees
  with `expected_source_crs`; the record count is below
  `expected_min_records`; the expectation set fails to construct.

## 7. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract and the four medallion zones
- [`19_POPULATION_VERTICAL_SLICE.md`](../../19_POPULATION_VERTICAL_SLICE.md) — Standardized-asset claim 11
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
