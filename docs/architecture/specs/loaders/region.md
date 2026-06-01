---
loader_class: RegionLoader
module: ghsci.loaders.builtins.region
integration_role: region
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: []
optional_upstream_loaders: []
produces_feature_types: [region]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: RegionLoaderParams
parameters_fields:
  [
    bounds,
    buffer_crs,
    feature_type_id,
    file,
    geojson,
    kind,
    place,
    region_buffer_m,
    wkt,
  ]
expectation_set: RegionExpectations
expectation_fields:
  [
    expected_min_features,
    expected_min_observations,
    expected_min_relationships,
    suite_failure_threshold,
  ]
---

# RegionLoader specification

> **Status note.** The YAML front matter above describes the **shipped**
> code and is enforced by `tests/unit/test_loader_spec_parity.py`. The
> `bounds`, `file`, `place`, `wkt`, and `geojson` modes are all shipped.
> This spec also describes remaining **planned** behavior — broader
> file-format support for the `file` mode — in the prose below, tagged
> `Planned`; planned parameters are intentionally absent from the front
> matter until they ship. See §10.

## 1. Purpose

`RegionLoader` is the **root derived loader**: it consumes the project's
region intent (from `ProjectConfig`, passed in `ctx.params`) and writes a
single `region` feature to `curated.feature`. The region is the spatial
anchor every downstream loader (grid, raster grid, network, …) reads to
bound its work. It has no upstream loader — it reads project config, not
another loader's output.

A project region can be acquired five ways, selected by `kind`:

- **`bounds`** — a rectangular bounding box. *Implemented.*
- **`file`** — a polygon read from a standard geometry file. *Implemented*
  for `geopandas.read_file` formats; GeoParquet / GeoArrow support is
  *Planned* (§9, §10).
- **`place`** — a place-name string geocoded into an administrative-
  boundary polygon via the `GeocodingService` port (OSM Nominatim by
  default). *Implemented* (§9).
- **`wkt`** — an inline WKT polygon string. *Implemented.*
- **`geojson`** — an inline GeoJSON geometry, Feature, or FeatureCollection
  in EPSG:4326. *Implemented.*

All modes produce the **same output** — one `region` feature in the
`vector_v1` contract. They differ only in how the polygon is *acquired*.

## 2. Identity

- **Integration role** — `region`
- **Provider** — `derived` (no external fetch; consumes project intent —
  this holds for the `place` mode too, see §9)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — none (root derived loader)
- **Optional upstreams** — none
- **Produces** — feature type `region`; no relationships; no observations

## 3. Configuration parameters

`RegionLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The **Status**
column marks whether a field is shipped or planned; planned fields are
described here but are not yet on the model or in the front matter.

| Field | Type | Default | Required when | Status | Semantics |
| ----- | ---- | ------- | ------------- | ------ | --------- |
| `kind` | `str` | `bounds` | always | Implemented (`bounds`, `file`, `place`, `wkt`, `geojson`) | Selects the acquisition strategy. |
| `bbox` | `tuple[float,float,float,float] \| None` | `None` | `kind="bounds"` | Implemented | `(lon_min, lat_min, lon_max, lat_max)` in `crs`. |
| `crs` | `str` | `EPSG:4326` | `kind="bounds"` only | Implemented | The bbox CRS for `kind="bounds"` — must be EPSG:4326 (stored geometry is always EPSG:4326). It is **bounds-only**: every other kind carries its own CRS on its spec (`region_file.source_crs` is used only for CRS-less files; `region_wkt.crs` for inline WKT), so a non-default top-level `crs` on a non-`bounds` kind is **rejected** (it would otherwise be silently ignored). |
| `region_file` | `ghsci.roi.FileSpec \| None` | `None` | `kind="file"` | Implemented | Polygon read from disk — `path`, optional `layer`, optional pandas `where` filter, optional `source_crs` fallback for files without embedded CRS metadata. Production uploads mode accepts single-file vector formats (`.gpkg`, `.geojson`, `.json`, `.fgb`); convert Shapefile sidecar datasets to GeoPackage before upload. To reproduce legacy urban-intersection, point this at the urban-centre polygon with a `where` filter. |
| `feature_type_id` | `str` | — | always | Implemented | The pre-registered `feature_type.id` for `region`, stamped on the feature row. |
| `region_buffer_m` | `float` | `0.0` | optional | Implemented | Edge-effect-mitigation buffer (metres) for **data acquisition**. `0` emits only the analysis `project_region`. When `> 0`, `derive` also emits a second `project_region_buffered` feature — the analysis region buffered by this distance in `buffer_crs` — which acquisition loaders (network / POIs / open-space / sample-points) select via their `region_record_ref`. The analysis region (population grid, indicators, area, reporting) stays unbuffered. Legacy `study_buffer` ≈ `1600`. |
| `buffer_crs` | `str \| None` | `None` | optional | Implemented | Metric CRS the buffer is computed in (the resolver passes the project's `metric_crs`). `None` auto-picks the UTM zone from the region centroid. |
| `region_place` | `ghsci.roi.PlaceSpec \| None` | `None` | `kind="place"` | Implemented | The geocoding request: a `query` place-name string, optional `country_code` (ISO 3166-1 alpha-2 bias), `which_result` (1-based disambiguation index, osmnx convention), and `osm_type` + `osm_id` (pin an exact OSM boundary for reproducible re-resolution — both or neither). Mirrors `RegionFromPlace` in `src/ghsci/settings/region.py`. |
| `region_wkt` | `ghsci.roi.WKTSpec \| None` | `None` | `kind="wkt"` | Implemented | Inline WKT geometry with optional source `crs`; resolved and reprojected to EPSG:4326. |
| `region_geojson` | `ghsci.roi.GeoJSONSpec \| None` | `None` | `kind="geojson"` | Implemented | Inline GeoJSON geometry, Feature, or FeatureCollection. GeoJSON is interpreted as EPSG:4326 per RFC 7946. |

The `kind`-consistency model validator enforces the combinations: `bounds`
requires `bbox`; `file` requires `region_file`; `place` requires
`region_place`; `wkt` requires `region_wkt`; and `geojson` requires
`region_geojson`. Each kind rejects every other source field, and any kind
other than `bounds` rejects a non-default top-level `crs` (it would otherwise
be silently ignored — put the source CRS on the spec instead). Bounds
also reject a non-4326 `crs`; place requires `osm_type` + `osm_id` together or
not at all, and project apply requires that pin for reproducibility.
Every resolved ROI is validated to final EPSG:4326 lon/lat bounds within
`[-180,180]` / `[-90,90]`.

## 4. Behavior

`derive` is a dispatch over five **acquisition strategies** (one
`RegionSource` per `kind`); all converge on the same feature-emission tail:

1. Validate `ctx.params` into `RegionLoaderParams`.
2. Acquire the base polygon via the strategy selected by `kind`:
   - **`bounds`** (`BoundsRegionSource`) — `shapely.geometry.box(*bbox)`.
   - **`file`** (`FileRegionSource`) — `_read_polygon_from_file()`:
     geopandas read, optional `layer` + `where` filter, reproject to
     EPSG:4326, union all rows into one (Multi)Polygon. If the file has
     embedded CRS metadata, that declared CRS wins; `source_crs` is recorded
     only when it is used as the fallback for a CRS-less file. Attributes
     distinguish `region_file_declared_crs`, `region_file_source_crs`, and
     `region_file_source_crs_used`. When the API is running with an
     uploads sandbox, the file is staged before apply/preview and must be a
     single-file vector format (`.gpkg`, `.geojson`, `.json`, `.fgb`);
     Shapefile sidecar uploads are rejected with guidance to convert to
     GeoPackage. *Planned:* dispatch
     on file extension so GeoParquet (`.parquet`) and GeoArrow / Feather
     (`.arrow`, `.feather`) are read via `read_parquet` / `read_feather`
     instead of `read_file` (§9).
   - **`place`** — `_geocode_region_polygon()`: geocode `region_place`
     via the `GeocodingService` port (§9). The adapter selects the first
     **areal** (Polygon/MultiPolygon) result — Nominatim returns points for
     many places, which are rejected — or validates the explicit
     `which_result`. The raw response is cached in the content-addressed Raw
     zone (ToS-mandated client-side caching + audit trail); the geometry is
     already EPSG:4326. Provenance + ODbL attribution (`place_query`,
     `geocoder_display_name`, `osm_type`, `osm_id`, `source`, `licence`) is
     recorded in `attributes_json`, and the resolved `osm_type`/`osm_id` is
     logged so operators can pin it for reproducible re-resolution. Production
     project apply requires that pin.
   - **`wkt`** — parse `region_wkt` through `ghsci.roi.WKTSpec`, reproject
     from its `crs` to EPSG:4326, and retain the WKT string in feature
     attributes for lineage.
   - **`geojson`** — parse `region_geojson` through `ghsci.roi.GeoJSONSpec`;
     GeoJSON is treated as EPSG:4326 and the GeoJSON `type` is retained in
     feature attributes for lineage.
3. WKB-encode the polygon and emit one `region` `FeatureWrite` with
   `valid_from = ctx.started_at`, an `attributes_json` recording `crs`,
   `kind`, and the bbox / file / place / WKT / GeoJSON provenance, and the
   fixed `source_record_ref` `"project_region"` (the module constant
   `REGION_SOURCE_RECORD_REF` — downstream loaders join to the region on
   this value; v1 has one region per project so it is not configurable).
4. When `region_buffer_m > 0`, also emit a second `region` `FeatureWrite`
   whose geometry is the analysis polygon buffered by `region_buffer_m`
   metres (in `buffer_crs`, or an auto-picked UTM zone) via
   `ghsci.roi.buffer_polygon`, stamped with `source_record_ref`
   `"project_region_buffered"` (the constant `REGION_BUFFERED_SOURCE_RECORD_REF`)
   and an `attributes_json` recording `buffered_from`, `region_buffer_m`, and
   `buffer_crs`. The two features coexist because current-row uniqueness is on
   `(feature_type_id, source_id, source_record_ref)`. This is the
   edge-effect-mitigation buffer: acquisition loaders select the buffered
   region; the analysis region stays unbuffered.
5. Return a `CuratedWriteBatch` with one feature (no buffer) or two
   (buffer configured).

## 5. Validation & expectations

`RegionExpectations` sets `expected_min_features = 1` — a v1 region
project has at least one region feature (the analysis region), plus a
second buffered region when `region_buffer_m > 0`. The floor of `1` is a
backstop: `derive` either returns that feature (or two) or raises before
this check.
`expected_min_observations`, `expected_min_relationships`, and
`suite_failure_threshold` keep their `ExpectationSet` defaults (`0`, `0`,
`0.2`).

## 6. Error conditions

All raised as `ValueError` (the runner re-raises uniformly as a loader
registry error):

- Invalid `kind`, or a `kind` / `bbox` / `region_file` combination the
  model validator rejects.
- `bbox` out of lon/lat range or with reversed bounds.
- A polygon file that reprojects to EPSG:4326 bounds outside valid lon/lat
  ranges — typically a CRS-less file whose coordinates are not in the
  configured `source_crs`; fail loud rather than emit a garbage AOI.
- Any resolved WKT, GeoJSON, file, bounds, or place geometry whose final
  EPSG:4326 bounds fall outside valid lon/lat ranges.
- A `where` filter matching zero rows in the polygon file.
- An intersection or file union that yields no polygonal area (empty, or
  only lines/points) — typically a wrong polygon file or `where` filter,
  or two polygons that only touch at their boundary.

`place`-mode geocoding errors are raised from the `GeocodingService` adapter
(subclasses of `GeocodingError` in `ghsci.loaders.geocoding`):

- `GeocodingNotFound` — the geocoder returns **zero matches**, **no areal
  boundary** (only points/lines; the candidate names are listed), or an
  explicit `which_result` that is out of range or non-areal.
- `GeocodingUnavailable` — the service **times out** or keeps returning
  `429` / `5xx` after the configured retries/backoff, or returns a
  non-JSON / unexpected payload.

*Planned* error condition for the `file` mode:

- An unsupported / unrecognised file extension once extension-based format
  dispatch lands.

## 7. Legacy parity

Legacy GHSCI v0's `urban_intersection: true` (the study region clipped to a
GHS Urban Centres Database polygon) is reproduced **without a separate clip
step**: point `kind="file"` at the urban-centre polygon with a `where` filter
— the urban polygon IS the region. For Las Palmas this is the urban ~333,051
(vs the full-municipal ~401,346). Equivalent because the urban centre is
contained in the municipal boundary; the `where` field mirrors legacy
`urban_query`.

Legacy v0 defined the study region from a **static polygon file** (the `file`
mode), never by geocoding a place name. The `place` mode is a modern v2
convenience with no legacy analogue.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`19_POPULATION_VERTICAL_SLICE.md`](../../19_POPULATION_VERTICAL_SLICE.md) — curated features and the population workflow
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
- `src/ghsci/settings/region.py` — the `RegionDefinition` tagged union (`RegionFromBounds` / `RegionFromFile` / `RegionFromPlace`)

## 9. Design rationale & modularity

> **Delegation to `ghsci.roi`.** The spec→polygon work (the bounds / file /
> place strategies, the geometry helpers, the geocoder dispatch) lives in the
> **reusable, GHSCI-decoupled `ghsci.roi`** module (`resolve_roi(spec) ->
> ROI`). `RegionLoader` is a thin adapter: it maps
> `RegionLoaderParams` to an `ghsci.roi` spec, calls `resolve_roi`, and wraps
> the polygon into a `FeatureWrite` (keeping the GHSCI-only concerns —
> `source_fingerprint`, Raw-zone caching, the `DeploymentConfig`-aware geocoder
> factory). The "strategies" below describe `ghsci.roi`'s internal shape.

### One loader, five strategies — not five loaders

The five region-definition modes are implemented as **one `RegionLoader`
with internal acquisition strategies**, not as separate loader classes.
This is a deliberate decision:

- **The orchestration model allows exactly one loader per role.** The
  loader registry keys on `(provider, integration_role)`, and the DAG
  builder raises if more than one loader fills a role
  (`src/ghsci/loaders/dag.py`). Every downstream loader declares
  `upstream_loaders=["region"]` — a single role. Three loaders sharing the
  `region` role would either collide in the registry or force the resolver
  to disambiguate, which the architecture does not support.
- **The output contract is identical across modes.** Every mode produces
  one `region` feature in the `vector_v1` contract. The modes differ only
  in *how the polygon is acquired*. When components share an output
  contract and vary only in one step, the industry-standard structure is
  the **Strategy pattern** — pluggable strategy objects behind one stable
  interface — not a class per variant (which would be class explosion).
- **There is precedent in the codebase.** `RasterGridLoader` already uses
  this shape: one loader, a `grid_method` switch selecting one of three
  internal grid-construction strategies.

The recommended internal shape: a small `RegionSource` protocol with
`BoundsRegionSource`, `FileRegionSource`, and `PlaceRegionSource`
implementations, each independently unit-testable, dispatched by `kind` in
`derive`. The loader contract — role, provider, produced feature,
expectations — stays single and stable regardless of mode.

### The `place` mode and the network-fetch question

`place` is the one mode that touches the network (geocoding). The data
pipeline normally associates an external fetch with `provider != "derived"`
and a `raw_fetch` transformation step. The recommendation here is to
**keep `RegionLoader` `provider="derived"`**: the region is project
*intent*, and geocoding is an internal resolution detail, not a managed
external data source the catalog tracks. To keep this honest and
reproducible:

- Geocoding is encapsulated behind a small **`GeocodingService` port**
  (`ghsci.loaders.geocoding`) — a narrow `Protocol` with one real adapter
  (`NominatimGeocoder`) and a fake injected in tests. This makes the `place`
  mode **offline-testable** (Tier 1–3) and lets the backend be swapped (a
  self-hosted Nominatim, or a future offline gazetteer) without touching the
  loader. The loader reaches it through the module-level `_make_geocoder()`
  seam, which tests monkeypatch (mirroring `OsmLoader._resolve_auto_extract`).
- **Backend:** OSM **Nominatim** via a thin **custom `httpx` adapter**
  (`nominatim.py`), not `osmnx.geocode_to_gdf`. The custom adapter is the
  same shape as `OsmLoader`'s network code and gives full control of the
  three things the public-endpoint usage policy makes binding: a descriptive
  **User-Agent**, a **≤1 req/s throttle**, and **retry/backoff** on
  `429`/`5xx` (honouring `Retry-After`), plus a configurable `endpoint` for
  self-hosting. It also selects the first **areal** result (Nominatim returns
  points for many places) and supports an `osm_id` **pin** (`/lookup`) for
  deterministic re-resolution. `osmnx` stays for network extraction; it is
  not used here because its global caching / User-Agent state makes the
  endpoint, ToS-compliant UA, and Raw-zone caching harder to control.
- **Cache the geocoder response.** The raw response is written to the
  content-addressed Raw zone — Nominatim's policy requires client-side
  caching, and it gives an audit trail of the resolved boundary.

### File-format support for the `file` mode

Today `_read_polygon_from_file` calls `geopandas.read_file`, which (via
GDAL / pyogrio) covers GeoJSON, GeoPackage, Shapefile, FlatGeobuf, GML,
KML, and similar. **GeoParquet and GeoArrow / Feather are not read by
`read_file`** — geopandas reads those through `read_parquet` /
`read_feather`. The planned extension is **extension-based dispatch** in
`_read_polygon_from_file`: `.parquet` → `read_parquet`, `.arrow` /
`.feather` → `read_feather`, everything else → `read_file`. `pyarrow` is
already a dependency, so no new package is required.

When the HTTP API runs in production uploads mode, region-file previews and
applies stage one file into the uploads sandbox before reading it. That mode
therefore accepts only single-file vector formats (`.gpkg`, `.geojson`,
`.json`, `.fgb`). Shapefile sidecar datasets remain readable in trusted
dev/direct-loader mode, but API uploads should be converted to GeoPackage.

### `source_fingerprint`

`RegionLoader.source_fingerprint` hashes the bytes of the `kind="file"`
`region_file.path` via the shared
`ghsci.loaders._fingerprint.sha256_files` helper. `kind="bounds"` reads no
files, so its fingerprint is a stable SHA-256 over the region-defining params
(`kind`, `bbox`, `crs`). The method never returns `None`, per the runner
contract: a missing file raises rather than collapsing the idempotency key to
params-only.

Every kind also folds `region_buffer_m` + `buffer_crs` into the hashed
material, so changing the buffer invalidates the prior ingestion (the buffered
feature it emits changes) rather than silently reusing a stale run.

`kind="place"` is geocoded at run time, and `source_fingerprint` is a
classmethod the runner calls **before** the fetch — it has no access to the
response, so it cannot hash the resolved geometry. Its fingerprint is the
**request identity** (`query` + `country_code` + `which_result` + `osm_type`
+ `osm_id`), which is stable across re-applies of the same place. Re-applies still re-geocode (one call) per the
runner's documented data-path-on-reuse behaviour; cross-apply determinism of
the stored boundary relies on Nominatim stability or an explicit `osm_id`
pin. A request-identity fingerprint means a changed upstream OSM boundary at
the *same* query is **not** auto-detected — pin `osm_id` (or use `file` mode)
when that matters.

### Alternatives rejected

- **Three separate loader classes** (`BoundsRegionLoader`, …) — rejected:
  breaks the one-loader-per-role registry/DAG model (above).
- **Distinct integration roles** (`region_bounds`, `region_file`, …) —
  rejected: every downstream loader hard-codes `upstream_loaders=["region"]`;
  splitting the role would cascade through the whole loader graph.
- **`place` as an external-provider loader** (`provider="Nominatim"`,
  `raw_fetch` step) — rejected: it would split the `region` role across two
  providers and surface geocoding as a catalog-tracked data source. The
  `GeocodingService` port achieves the reproducibility benefit without the
  structural cost.

## 10. Status & roadmap

| Capability | Status | Notes |
| ---------- | ------ | ----- |
| `kind="bounds"` | **Shipped** | Bounding box; modern v2 default. |
| `kind="file"` | **Shipped** | `geopandas.read_file` formats in direct/dev mode; production API uploads are limited to single-file vector formats (`.gpkg`, `.geojson`, `.json`, `.fgb`). |
| `file` GeoParquet / GeoArrow | **Planned** | Extension-based dispatch to `read_parquet` / `read_feather` (§9). |
| `kind="place"` | **Shipped** | Geocoding via the `GeocodingService` port; custom-httpx Nominatim adapter (§9). |
| `region_place` parameter | **Shipped** | `ghsci.roi.PlaceSpec` on `RegionLoaderParams`; settings-layer `RegionFromPlace` (`query`, `country_code`, `which_result`, `osm_type`, `osm_id`). |
| `kind="wkt"` / `kind="geojson"` | **Shipped** | Inline region geometries via `ghsci.roi.WKTSpec` and `ghsci.roi.GeoJSONSpec`. |
| `RegionLoader.source_fingerprint` | **Shipped** | Hashes `region_file` bytes (shared `sha256_files`); params-hash for `bounds`, `wkt`, and `geojson`; request-identity hash for `place` (the classmethod runs pre-fetch, so it cannot hash the response — cross-apply determinism relies on Nominatim stability or an `osm_id` pin). |
| Resolver `place` / inline gates | **Shipped** | `validate_static_apply_config` accepts `kind in {bounds, file, place, wkt, geojson}`; `resolve_apply_args` maps `RegionFromPlace` → `region_place`, `RegionFromWKT` → `region_wkt`, and `RegionFromGeoJSON` → `region_geojson` params. |

When a `Planned` row ships, move it to **Shipped**, update the prose, and —
if it adds a parameter — add the field to `RegionLoaderParams` **and** to
this spec's front matter (`parameters_fields`) in the same PR, so
`test_loader_spec_parity.py` stays green.
