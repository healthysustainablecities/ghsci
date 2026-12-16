# Data Pipeline

For shipped dispatch, identity, reuse, artifact recovery and error ordering, see
the normative [loader runtime contract](LOADER_RUNTIME.md). The zone model below
does not mean every derived loader implements external-fetch stages.

The data pipeline converts validated project intent and raw sources into canonical project state. Configuration can come from YAML, web forms, CLI, or API calls, but every path must produce the same normalized config model before ingestion starts.

## Quick reference

**Four zones (Raw → Standardized → Curated → Serving)** with explicit contracts at each boundary. **Loaders** are the unit of code that produces canonical features, observations or grid layers; they chain via `upstream_loaders` (required) and `optional_upstream_loaders` (read when the project's plan has them) to form a DAG. There is no separate "feature deriver" abstraction — derivation is a loader whose first step reads upstream loaders' outputs.

**Architectural rules at a glance:**

- **Raw is content-addressed.** Every Raw asset has a `sha256` in its path; re-fetching identical content is a no-op.
- **Standardized has a typed contract per data-family** (`raster_v1`, `vector_v1`, `network_v1`, `tabular_v1`, `gtfs_v1`). All vector / network features are EPSG:4326; rasters may keep source CRS if recorded; GTFS Schedule feeds reference the [gtfs.org spec](https://gtfs.org/schedule/reference/) directly rather than restating it.
- **Reprojection happens at exactly one step** per data path (loader's `standardize` for vectors; the zonal-stats step for rasters). Indicator kernels never reproject.
- **The validation gate sits between Standardized and Curated.** Each loader declares a Pydantic `ExpectationSet`; suite-level failures fail the run, while loaders that can isolate bad records route those records to `catalog.ingestion_quarantine`.
- **Apply is snapshot-pinned.** Re-applying a 6-month-old config snapshot uses the source versions recorded in that snapshot, not whatever is currently upstream.
- **Idempotency at the loader-run level.** Logically, loader work is identified by transformation steps and upstream/source fingerprints. In current v1, one `ingestion_run` is opened per loader invocation and carries the loader's declared `transformation_steps`; the deterministic `idempotency_key` prevents stale reuse when params, upstream loader outputs, source bytes, or code identity change.
- **Loader chaining for derivation.** `upstream_loaders=["..."]` + `provider="derived"` is the pattern for grid generation, sample point generation, OSM-derived features, accessibility observations. `optional_upstream_loaders=["..."]` names roles a loader reads only when the project's plan includes them: one that is absent, or fails on this attempt, is not passed to the loader, blocks nothing, and adds nothing to its reuse key. `ghsci.loaders.dag.upstream_roles` is that rule, and every reader that follows upstreams (the DAG order, the runner, the task plan, the asset graph) asks it.
- **Vector loaders are predicate-pushed, vectorized, and bounded.** New or
  materially changed vector loaders follow
  [`23_VECTORIZED_LOADER_ARCHITECTURE.md`](23_VECTORIZED_LOADER_ARCHITECTURE.md):
  selective source SQL, bounded Arrow batches, native/binary geometry, bulk
  indexed candidates plus exact predicates, early filters, and set-based atomic
  publication.
- **Network-derived metrics are computed by accessibility *indicators*, not a loader.** `direct` producer indicators (`sp_distance_<dest>_m`, `sp_local_nh_avg_pop_density`, `sp_local_nh_avg_intersection_density`) read `FeatureInput(network/sample_point/destination)` + `ObservationInput(population_total)` and run the Dijkstra in-kernel at compute time; the Family-1 `sp_access_<x>_score` slugs are `composite` consumers reading those producers.
- **OpenLineage events** at run-level by default; per-`ingestion_run` events are a reserved v1.x slice (not yet implemented). When built, `run.runId = ingestion_run.id` and a `parentRun` facet points at the run-level event.

**v1 builtin loader set:** `RegionLoader`, `RasterGridLoader` (general-purpose raster→cells; default population pipeline), `OsmLoader`, `NetworkLoader`, `SamplePointLoader`, `GtfsLoader`, `OpenSpaceLoader`, `PoiLoader`, `NdviYearLoader` (a layer loader: it keeps the year's NDVI raster and emits one feature that points to it), `GreennessLoader` (measures that layer), `CustomAreasLoader`, `LandsatHotSeasonLoader` and `S2HotSeasonLoader` (layer loaders: the hot season's two composites), `UrbanHeatLoader` (measures those two layers).

Each builtin loader has a per-component **specification document** under
[`specs/loaders/`](specs/loaders/) (`<integration_role>.md`). This doc is
the loader *contract*; the spec files are the per-loader normative
descriptions, kept in sync with code by `tests/unit/test_loader_spec_parity.py`.
See [`specs/README.md`](specs/README.md).

GHSCI follows a four-zone medallion architecture using **geospatial-native naming**: `Raw`, `Standardized`, `Curated`, `Serving`. The concept maps directly to lakehouse "Bronze/Silver/Gold/Serving" but the vocabulary is chosen to match peer GIS / Earth-observation tooling and to avoid Databricks-specific marketing terms (see `01_TERMINOLOGY.md`). The *architecture* is identical to medallion; the *labels* are self-explanatory.

## Tooling and library choices

Every geospatial operation in the pipeline binds to a named, well-maintained library. Choices below match current geospatial-Python best practice (the OSGeo / Pangeo / Mapbox stack as of 2026) and are deliberately conservative — every library named is mature, actively maintained, and widely cited.

| Operation | Library | Why this one |
|---|---|---|
| Raster I/O | **rasterio** | Mapbox/USGS-derived stack; the de facto Python raster library. GDAL-backed. |
| COG production + validation | **rio-cogeo** | Reference COG creator/validator (used by NASA, Planet, USGS); enforces COG spec conformance. |
| Vector I/O | **pyogrio** | 5–10× faster than fiona; default backend in geopandas ≥ 1.0. OGR-backed. |
| GeoDataFrames | **geopandas ≥ 1.0** | Standard tabular-spatial Python interface. |
| Geometry algebra | **shapely 2.x** | Vectorized GEOS operations; Python spatial-algebra standard. |
| GeoParquet write/read | **geopandas + pyarrow** (WKB encoding per GeoParquet 1.0/1.1 default) | GeoParquet 1.1 (OGC, May 2024) is the columnar geospatial standard. WKB is the universally-supported encoding; GeoArrow encoding is opt-in for 1.1-aware readers and remains a v2 option once ecosystem support is uniform. |
| CRS transforms | **pyproj** | PROJ-bindings; the Python CRS library. |
| OSM network reading | **osmium-tool** for consumer-complete buffered-AOI extraction (pyosmium fallback) + **OSMnx** for graph semantics | Native extraction completes ways and QuackOSM geometry relations without expanding unrelated route/super-relation graphs; OSMnx remains the single graph-normalization engine. |
| Network analysis | **rustworkx** | Rust-backed graph algorithms; ~10–50× faster than NetworkX for shortest-path ops. Apache 2.0; IBM/Qiskit-maintained. |
| Zonal statistics | **exactextract** | Pixel-area-weighted overlap; the geospatial standard for accurate raster-vector aggregation (used by WorldPop, UN OCHA, USGS). Avoids the centroid-only / pixel-count errors of naïve approaches. |
| GTFS parsing + validation | **gtfs-kit** | See [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md#multi-step-external-loader-gtfsloader). |
| Vector tile generation (materialization) | **PMTiles** via `tippecanoe` (Mapbox-derived) | PMTiles (Protomaps) is the modern serverless tile format; tippecanoe is the standard MVT generator from large vector inputs. |
| Geometry validity repair | **shapely.make_valid** (GEOS 3.10+ MakeValid) | Standard topology repair. |
| Spatial indexing | Shapely **STRtree** / SciPy **cKDTree** for transient arrays; DuckDB spatial joins/indexes where the query shape is supported | Candidate generation is indexed, followed by exact methodology predicates. DuckDB's persistent R-tree is not assumed to accelerate every spatial join. |

**Stability constraint.** No library named above ships in v1 unless it is actively maintained and has a published v1+ release. If any of these reach EOL during v1 lifetime, the architecture is **not** invalidated — replacement is a localized loader-internal change, since indicator kernels never see these libraries.

**Large-raster reading pattern.** Global rasters (GHS-POP at 100 m is ~50 GB uncompressed) must not be loaded into memory whole. Loaders fetch only the windows that intersect the project region using `rasterio.windows.from_bounds(...)` against the COG's per-tile structure (HTTP range requests when the asset is remote *and* the server honours `Range`; local seek when it's on disk). This is the standard rasterio + COG pattern; combined with the COG's internal tiling and overviews, it keeps memory bounded regardless of the source asset size. **Caveat (verified):** not every provider supports range — WorldPop's data server returns the full file for a `Range` GET, so the population auto-fetch downloads the whole per-country file once (content-addressed cache, shared across projects) and windows the AOI from the local copy; GHSL's 100 m World Mollweide product is a grid of 1,000 km tiles, so the covering tile(s) are downloaded whole. See `specs/loaders/raster_grid.md` §4 and `_population_fetch.py`.

## Lifecycle

```mermaid
sequenceDiagram
    participant Config as Config surfaces
    participant Snapshot as Config Snapshot
    participant Pipeline as Ingestion Pipeline
    participant Raw as Raw Files (content-addressed)
    participant Standardized as Standardized Assets
    participant Catalog as catalog schema
    participant Curated as curated schema
    participant Serving as serving views
    participant Indicator as Indicator Worker

    Config->>Snapshot: validate + normalize + freeze
    Snapshot->>Pipeline: declare desired source
    Pipeline->>Catalog: register data_source
    Pipeline->>Catalog: start ingestion_run (with idempotency_key)
    Pipeline->>Raw: land immutable raw file (sha256-addressed)
    Pipeline->>Standardized: normalize/convert + validate Standardized contract
    Pipeline->>Catalog: register file_asset (raw zone wired; other zones target)
    Pipeline->>Curated: validate expectations + write feature/observation rows
    Pipeline->>Catalog: complete ingestion_run
    Curated->>Serving: expose stable read views
    Serving->>Indicator: provide canonical inputs
    Indicator->>Curated: write the result: rows, or a raster file on the grid
```

## Configuration as intent

YAML and web forms declare desired state:

- Region definition.
- Data source choices.
- Service parameters.
- Indicator preferences.

They do not prove that data has been loaded. A config becomes operational only after validation, normalization, and snapshotting. The project spatial DB then records actual loaded state through sources, ingestion runs, assets, features, observations, and indicator results.

See `04_CONFIGURATION_MANAGEMENT.md` for the full YAML/web form workflow.

## Save vs apply

Saving configuration updates current project intent. It should not silently download data, mutate curated tables, or recompute indicators.

Applying configuration creates a config snapshot and starts the work needed to make actual project state match desired intent. Apply operations produce ingestion runs, jobs, catalog rows, observations, and results.

This distinction is required so the web UI can support safe editing, validation, review, and reproducible execution.

### Snapshot-pinned apply (reproducibility-first)

Applying a config snapshot is **snapshot-pinned**: the apply must use the exact source versions recorded in the snapshot.

- If a snapshot pins `population.source.version = "GHS-POP-2023A"`, the apply re-fetches that exact version. If the version is no longer retrievable upstream, the apply fails — it does not silently fall back to the latest.
- Refreshing to the latest upstream version is an **explicit user action** that creates a *new* config snapshot.
- This guarantees `indicator_result_set.config_snapshot_id` round-trips to the same data on re-execution; otherwise reproducibility is a lie.

Always-latest behaviour (re-fetching whatever is currently upstream when running a 6-month-old snapshot) is rejected explicitly: it makes indicator results un-reproducible.

## Raw

Raw is the immutable landing zone — exactly what arrived from upstream, preserved bit-for-bit.

Rules:

- **Content-addressed.** Every Raw write computes a `content_sha256` and records it on the `file_asset`. The Raw path includes the hash so that the same upstream content lands at the same path on re-fetch:

  ```text
  projects/<project>/data/raw/<source_id>/<sha256-prefix>/<original_name>
  ```

Re-fetching identical content is a no-op; a new hash means a new asset. There is no "overwrite the bad file" path; any "fix" goes through a new ingestion run that records its own raw hash.
- Never edit Raw files in place. Filesystems are configured read-only on Raw paths where the backend supports it; otherwise repository code enforces.
- Preserve original filenames or source identifiers in metadata.
- Associate every Raw write with an ingestion run.

### Raw-zone inventory

`catalog.file_asset` **raw-zone registration is wired**: at ingest time the
loader runner (`RawAssetRecorder.record`, `loaders/_ingestion.py`) registers one raw-zone row
per external file the loader read or fetched — sha256, size, format,
`source_id`, `ingestion_run_id`, and the original filename in
`metadata_json.original_name`. Two recording paths, matching the loader
taxonomy:

- **External-fetch loaders** (OsmLoader): the `RawAsset` returned by
  `fetch_raw` is registered directly, reusing the fetch's sha256.
- **Derived loaders that read external files** (RasterGridLoader, GtfsLoader,
  RegionLoader `kind="file"`): the optional classmethod
  `external_file_reports(params) -> list[ExternalFileReport]` (same
  optional-hook pattern as `resolve_runtime_params` / `source_fingerprint`)
  declares the files; the runner streams a sha256 and stats each one. The
  hook is called with the post-`resolve_runtime_params` params, so a Mode-B
  population fetch reports the downloaded clip it actually vectorised.

Registration happens only on a fresh ingestion run (`reused=False`) and is
idempotent on `storage_uri`, so durable cache paths dedupe across applies.
`GET /api/v1/projects/{id}/assets?zone=raw` serves the inventory (each row
joined with its `catalog.data_source` citation block) and the web "Data"
page renders it. The inventory is **provenance metadata**: rows may outlive
their `storage_uri` (staged upload copies are TTL-cleaned), which is
accepted — the name/sha256/size/license record is the deliverable, not the
bytes. Standardized/serving/report-zone registration remains a target-design
follow-up.

Satellite scenes are read by window from their provider and no file is kept,
so they have no row in this inventory. The same route lists them as `reads`:
one per layer loader with a current feature (dataset, provider, licence, the
period read and the scenes found), built from that feature, its ingestion run
and the table that names each layer's dataset; nothing is stored for it. The
Data page groups the reads by dataset, one card each. The composite a layer
builds from the scenes is a processed product and is not listed.

Urban heat's chain is `heat_season` (MODIS: the hot season's window, year and
metric CRS, decided once), then the two hot-season composites on that window, then
`urban_heat`, under the project's `urban_heat.method` (`legacy_ee` or
`legacy_open`). The other data it uses is listed the same way, since it is fetched
inside the steps, where the file recorder does not see it: MODIS as the read of
`heat_season`, and the map of local climate zones, WorldPop's age structure, GRDI
or the GUHVI assets, and the water polygons as reads of `urban_heat`, each when
the run's `inputs` say it was read.

Raw-zone rows also carry the STAC-aligned footprint keys (`crs`, `bbox`,
`gsd`, `resolution`) on `metadata_json` where the loader can read them —
RasterGridLoader opens the raster in `external_file_reports`, OsmLoader's
auto-fetch path records `aoi_bbox`. The typed `file_asset.crs` /
`resolution` / `bounds_json` **columns** stay empty for raw-zone rows: the
footprint lives in `metadata_json` per "Per-asset metadata (STAC alignment)"
below, and writing both would be duplication. The columns are used by the
serving-zone PMTiles builder; the assets API reads either.

## Reprojection policy

Spatial sources arrive in many CRSs (GHS-POP in Mollweide, custom uploads in arbitrary local projections, OSM in EPSG:4326). Canonical state is always EPSG:4326 (see `06_CANONICAL_DATA_MODEL.md`, "Spatial reference system (CRS) invariant"). Reprojection therefore happens at **exactly one place** per data path:

| Data class | Reprojection point |
|---|---|
| Vector features | The loader's `standardize` step. The Standardized GeoParquet asset is EPSG:4326. The Curated `feature` row inherits EPSG:4326 from the Standardized asset; the loader's `to_curated` step does no further reprojection. |
| Raster assets | The Standardized COG **may remain in its source CRS** if it is more efficient for downstream raster ops (e.g. native-resolution zonal statistics on a Mollweide population grid). The asset's `metadata_json.crs` records the actual CRS. Reprojection-to-EPSG:4326 happens at the moment values cross into `curated.observation`: the zonal-stats step that writes per-feature observations does the projection of either the raster or the feature geometries (loader's choice based on what's cheaper) and produces canonical observations. |
| Network (sentinel + GeoParquet) | `NetworkLoader` emits a single `network` sentinel feature (EPSG:4326 bbox) plus nodes/edges GeoParquet written in the project's metric `target_crs` (referenced from `attributes_json`). Routing operates on the metric graph for distance accuracy; the metric internals are not surfaced as per-edge/node Curated features. |

Rules:

- **No reprojection in indicator kernels.** Kernels assume canonical CRS for everything they read.
- **No reprojection in repository read methods.** Repositories return rows in canonical CRS; transforming on read would hide the policy and break caching.
- **Loaders must record the source CRS** on `file_asset.metadata_json` (Standardized) so reprojection decisions are auditable.
- **Loaders write resolved `DatasetMetadata` to `catalog.data_source` typed columns** at first apply (title, citations, attribution, license, coverage_*, upstream_version, retrieved_at, source_url, etc.). Preset values flow from `catalog.dataset_preset.metadata`; user-supplied values flow from `SourceSelection.metadata` (which overrides preset fields field-by-field when both are present). The merged value is frozen into the snapshot so re-applies use exactly the metadata the original apply saw. See [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), `DatasetMetadata` and the resolution rule.
- **Cross-CRS analyses** (e.g. distance computations on geographic coordinates)
  must project internally in the loader/indicator step that needs metres, then
  convert results to metres. `ProjectConfig.metric_crs` is an operation CRS for
  these workflows, not a source-data CRS. Indicator areas should use geodesic
  WGS84 area where possible; projection-based area workflows should use an
  equal-area CRS. Recommended choices when the user has no preference:
  **EPSG:8857** (Equal Earth, Patterson 2018) for general global aggregations,
  or **EPSG:6933** (NSIDC EASE-Grid 2.0 Global, Lambert cylindrical equal-area)
  when interoperating with NASA / cryosphere stacks; a country/region-specific
  equal-area CRS otherwise (e.g. EPSG:5070 for North America Albers; ESRI:54009
  Mollweide as a fallback for global rasters that arrive in it). Do not use Web
  Mercator for area-sensitive calculations. The static `crs` lookup is shipped
  via `GET /api/v1/catalog/enums` (key `crs`). These are for areas, never for
  `metric_crs`: equal area is not equal distance, and a world CRS used there is
  refused wherever it measures the region more than 0.5 % off true scale (see
  `metric_crs` in [`CONFIGURATION_REFERENCE.md`](CONFIGURATION_REFERENCE.md)).

### Antimeridian (180° longitude) handling

Geometries that cross the antimeridian (Pacific-spanning regions: Fiji, Russia, Alaska, New Zealand) are a common geospatial source of bugs. Standardize step rules:

- Detect crossing: any geometry whose bounding box has `lon_max - lon_min > 180`.
- Standardized representation: **split at the antimeridian into two polygons** (one per hemisphere). This is the GeoJSON RFC 7946 §3.1.9 recommendation and is the convention every standard map renderer (MapLibre, deck.gl, QGIS, Leaflet) expects when reading the WKB or GeoJSON downstream.
- `shapely.ops.transform` does not split automatically; use `pyproj.Transformer` with `densify_pts` followed by an explicit split, or `antimeridian` (PyPI package) when geometry sets are large.
- Loaders **must not** persist raw 0–360° longitude geometries. Standardized assets are EPSG:4326 (-180, +180]; the standardize step normalizes.

### Geometry validity

The standardize step **must** produce topologically valid geometries (OGC Simple Features compliance). Rules:

- Apply `shapely.make_valid` to every input geometry; record the per-feature outcome in `ExpectationSummary`.
- Records that fail validity (cannot be repaired without losing meaningful area) route to `catalog.ingestion_quarantine` with `error_code = "geometry_invalid"`.
- Empty geometries after `make_valid` (the input was degenerate) → quarantine with `error_code = "geometry_empty"`.
- Self-intersections, ring orientation, and polygon-closure issues are silently repaired by `make_valid`; loaders do not need to handle these manually.

### Coordinate precision

Standardized vector geometries use **7 decimal degrees** (~1.1 cm at the equator) coordinate precision, snapped via `shapely.set_precision(geom, grid_size=1e-7, mode="valid_output")`. Higher precision wastes storage with no analytical benefit at city scale; lower precision risks topology breaks. Tile materializations may downsample further per zoom level (handled by the materializer).

## Standardized

Standardized is the analysis-ready zone. Files here pass a declared **Standardized contract** per geometry-family before they can be promoted.

### Standardized contracts

Every loader declares which Standardized contract its outputs satisfy. Sync-time validation rejects loaders whose outputs do not conform.

| Geometry family | Format | CRS | Required columns / metadata |
|---|---|---|---|
| Raster | COG (Cloud-Optimized GeoTIFF) | EPSG:4326 unless explicitly documented otherwise on the asset | Bounds + resolution + nodata + per-band metadata recorded on `file_asset.metadata_json`; single-band or banded with `band_metadata_json`. |
| Vector | GeoParquet | EPSG:4326 | `feature_id` (stable), `source_record_ref`, `geometry` (validity = 100%); per-source extras under `attributes_json`. |
| Network | GeoParquet (edges + nodes split) | EPSG:4326 | Stable `node_id` / `edge_id`, length on edges, optional class/type. |
| Tabular | Parquet | n/a | Schema declared in `metadata_json`; explicit dtypes; no string-typed numerics. |
| GTFS Schedule | GTFS feed (zip or directory of `.txt` files conforming to the [GTFS specification](https://gtfs.org/schedule/reference/)) — kept verbatim under Standardized; per-table parquet sidecars optional for fast access | EPSG:4326 (stop coordinates per GTFS spec) | Required tables: `stops.txt`, `routes.txt`, `trips.txt`, `stop_times.txt`, plus one of `calendar.txt` / `calendar_dates.txt`. Required columns per the GTFS spec. Referential integrity (`trip_id` in `stop_times` → `trips`; `stop_id` in `stop_times` → `stops`; `route_id` in `trips` → `routes`). Validation is **Python-only**: `gtfs-kit` for structural / type / referential checks at runtime, plus a domain-specific Pydantic `GtfsExpectations` for the things our consumer use case actually cares about (calendar coverage, headway plausibility, mode-filter coverage). No JVM dependency in CI or runtime. |

Rules:

- **Durable, content-addressed, reused.** The Standardized artifact lands under
  a durable root (the per-project `artifact_dir`, surviving scratch cleanup) in
  a directory keyed by a content hash of everything that determines its bytes,
  so re-runs never silently overwrite **and** an unchanged input skips the
  conversion entirely. Before GeoParquet conversion, `OsmLoader` also publishes
  one consumer-complete prepared PBF for large inputs. Its identity depends
  only on the raw bytes, exact acquisition bbox, and extractor version, so a tag
  change can rebuild GeoParquet without repeating geographic extraction:

  ```text
  <artifact_dir>/prepared/<key16>/prepared.osm.pbf
  <artifact_dir>/prepared/<key16>/prepared-osm.json
  <artifact_dir>/standardized/<key16>/osm.parquet
  ```

  The contract retains complete ways intersecting the buffered AOI and completes
  `boundary` / `multipolygon` relations, which are the only relation geometries
  QuackOSM reads. Native osmium is used when at least 6 GiB is available;
  pyosmium produces a safe legacy superset otherwise. The prepared manifest
  records raw/prepared SHA-256, exact requested and source bounds, snapshot
  timestamp, completeness strategy, extractor version, and byte counts. Both
  QuackOSM and `NetworkLoader` consume that same validated PBF.
  Corrupt, mismatched, or missing prepared artifacts fail closed. There is no
  raw-PBF compatibility path: every `NetworkLoader` run consumes the typed
  `prepared_osm` contract. When the GeoParquet exists, QuackOSM is not re-run.
  A scratch fallback applies when no durable root is plumbed.
- `catalog.file_asset` registration of **Standardized** files is part of the
  target design but **not yet wired** in v1 (see the `CuratedWriteBatch` status
  note below) — the durable on-disk content-addressing above is what provides
  reuse and reproducibility today. (**Raw**-zone registration IS wired — see
  "Raw-zone inventory" above.)
- Contract violations are **not** allowed to be promoted; they go to quarantine (see below).

### COG production parameters (raster_v1)

Loaders producing rasters via `rio-cogeo` use these defaults; deviations must be recorded on the asset and justified:

| Parameter | Value | Rationale |
|---|---|---|
| Internal tiling | `512×512` | rio-cogeo default; balances HTTP range-request size and overview lookups. |
| Compression | `DEFLATE` (lossless integer) / `LERC_DEFLATE` (lossless float, ~50% smaller) | Lossless required — population values must round-trip. |
| `predictor` | `2` for integer / `3` for float | GDAL DEFLATE predictor improves ratio. |
| Block size on overviews | `512×512` | Same as base. |
| Overview levels | factors `2, 4, 8, 16` (resampling = `average` for population, `nearest` for class rasters) | Standard pyramid; ensures sub-second tile reads at any zoom. |
| Validation | `rio_cogeo.cog_validate(...)` must pass before promotion. | Gate against malformed COGs. |
| `BIGTIFF` | `IF_SAFER` | GDAL standard; avoids 4 GB cliff for large rasters. |
| NoData | preserved from source; recorded on `file_asset.metadata_json.bands[*].nodata_value` | Indicators must distinguish "no data" from `0`. |

### GeoParquet conventions (vector_v1, network_v1)

Loaders producing vectors use **GeoParquet 1.1** (OGC standard, May 2024) via geopandas' `to_parquet(... compression="zstd")`. Conventions:

| Parameter | Value | Rationale |
|---|---|---|
| Encoding | **WKB** (GeoParquet 1.0/1.1 default) | Universally supported by every Parquet+geo reader. GeoArrow encoding (zero-copy with Arrow) is a 1.1 option deferred until ecosystem reader support is uniform. |
| CRS | `EPSG:4326` declared in the file's `geo` metadata | Canonical CRS. |
| Primary geometry column | `geometry` | GeoParquet convention. |
| Bounding box | `bbox` (4-tuple) recorded per row group as a Parquet statistic | Enables predicate pushdown for spatial filters. |
| Row-group size | 100 000 features (or ~64 MB, whichever first) | Standard chunk for parallel reads with pyarrow. |
| Compression | `zstd` level 3 | Best balance of ratio vs. read speed; replaces deprecated `snappy`. |
| Stable identifier columns | `feature_id` (UUIDv7) + `source_record_ref` (free text) | `feature_id` is stable across re-ingestions; `source_record_ref` is the original upstream key (OSM `way/123`, GTFS `stop_id`, etc.). |
| Per-source extras | nested under `attributes_json` (a Parquet-native `STRUCT` column) | Avoids column-explosion across heterogeneous sources. |

For the `network_v1` contract, edges and nodes are written to **two separate GeoParquet files** sharing the same Standardized directory: `nodes.parquet` (point geometries, `node_id`) and `edges.parquet` (line geometries, `edge_id`, `from_node_id`, `to_node_id`, `length_m`). Edges declare `length_m` in metres computed in the project's `metric_crs` to avoid recomputation downstream.

### Per-asset metadata (STAC alignment)

`file_asset.metadata_json` for raster + vector Standardized assets is structured to mirror **STAC** (SpatioTemporal Asset Catalog, OGC standard) item properties so that future export of the project's catalog as STAC items is mechanical, not a redesign:

| `metadata_json` key | STAC equivalent | Required for |
|---|---|---|
| `datetime` (RFC 3339) | `properties.datetime` | All assets |
| `start_datetime` / `end_datetime` | `properties.start_datetime` / `end_datetime` | Assets describing a period |
| `geometry` (GeoJSON) | `geometry` | All assets |
| `bbox` (4-tuple) | `bbox` | All assets |
| `crs` (EPSG/ESRI code) | `proj:epsg` (STAC `proj` extension) | Rasters not in EPSG:4326 |
| `bands` (list of band metadata) | `eo:bands` / `raster:bands` | Multi-band rasters |
| `gsd` (ground sample distance, metres) | `gsd` | Rasters |
| `resolution` (text, e.g. "100m") | derived from `gsd` | Display only |

Aligning with STAC now means a v2 "publish project as STAC catalog" capability is a serializer, not an ingestion redesign. We do not implement a STAC API in v1 — only the metadata template alignment.

### Ingestion phases (Build → Filter → Validate → Persist)

Every loader runs the same named phases in `loaders/runner.py:run_one`:
**Resolve → Acquire → Build → Filter → Validate → Persist**. Two adjacent steps are
easy to confuse, so the line between them is explicit:

- **Build** produces the `CuratedWriteBatch` and rejects **invalid** data — nodata/NaN
  pixels, empty geometry. *Data hygiene, not policy.*
- **Filter** *(optional)* drops **features** that fail the layer's **configured** filters.
  *Policy, not hygiene.* It runs over the built batch (cascading each dropped feature's
  observations, relationships and grid values) before Validate/Persist.

The Filter phase is one mechanism (Pipeline stage + Strategy), `loaders/filters.py`:
a loader declares its filters via an optional `build_filters(params) -> list[FeatureFilter]`
classmethod; the runner applies them with `apply_filters`. The only concrete filter,
`ThresholdFilter(attribute, Threshold, round_value=False)`, keeps a feature iff its value
meets a minimum: the batch's grid layer of that key, else the value **stamped on the
feature's `attributes_json` during Build** — so the phase is generic (no per-layer filter
code). Filterable layers today: `population_total`
(RasterGrid, off by default → complete grid), `area_ha` (OpenSpace, off), `cell_population`
(SamplePoint origins, on @ 1 — don't sample walkability where habitation is uncertain).
A new filter kind is a new `FeatureFilter`; a new filterable layer is one value + one
`Threshold` config field. Validity checks (nodata/NaN) stay in Build; structural transforms
that shape an artifact rather than drop features (e.g. NetworkLoader's component prune) also
stay in Build.

### Validation gate (Standardized → Curated)

Each loader declares a Pydantic-modelled `ExpectationSet` for the Standardized → Curated promote step. Expectations are evaluated before any Curated row is written.

Suite contents (typical):

- Row-count thresholds (min/max/expected).
- NOT-NULL columns.
- Geometry-validity ratio (e.g. ≥ 99.9%).
- Value-range bounds for numeric attributes.
- Cardinality bounds (unique-key columns are unique).
- CRS match.

Logical outcomes:

- **Pass** → record promotes to `curated.feature` / `curated.observation`.
- **Fail (record-level)** → when the loader can isolate the bad record, it writes that record to `catalog.ingestion_quarantine` with a reason and the original payload.
- **Fail (suite-level, e.g. 80% of rows invalid)** → the ingestion run is marked `failed`; no curated rows are written; a typed `ExpectationSuiteFailed` error is recorded on the run.

The suite-level failure threshold is per-loader policy. Current v1 centralizes the generic minimum-count checks in the loader runner and leaves domain-specific per-record quarantine to the loaders that need it. Quarantine is inspectable through API and UI; replays from quarantine are an explicit user action.

#### `error_code` vocabulary on `ingestion_quarantine`

Closed enum (extensible per minor version; v1 set):

| `error_code` | Triggered by |
|---|---|
| `geometry_invalid` | `shapely.make_valid` could not repair without losing the feature. |
| `geometry_empty` | Feature is empty after repair (degenerate input). |
| `geometry_off_region` | Feature falls entirely outside the project region buffer (per loader policy). |
| `crs_mismatch` | Feature CRS does not match the Standardized contract and reprojection failed. |
| `null_required_field` | A column listed in `not_null_columns` has a null value. |
| `value_out_of_range` | A column value falls outside its declared `value_ranges`. |
| `unique_violation` | A row violates a declared `unique_columns` tuple. |
| `referential_integrity_violation` | GTFS-style cross-table FK violation (e.g. `stop_times.stop_id` not in `stops.stop_id`). |
| `schema_mismatch` | Required column missing or wrong dtype. |
| `parse_error` | Input bytes could not be parsed (malformed GeoJSON, corrupt PBF, broken CSV row). |
| `loader_specific` | Catch-all; the specific reason is in `details_json.message`. |

Adding a new `error_code` is additive (no DB migration); removing or renaming one is a breaking change to the API.

## Curated

Curated is the canonical project database state.

Rules:

- Spatial objects go to `curated.feature`.
- Measurements go to `curated.observation`; values on the project grid go to raster files, one layer per key, with a row each in `curated.grid_input` ([ADR 0028](../adr/0028-grid-values-are-stored-as-raster-files.md)).
- Indicator metadata goes to `curated.indicator_definition` (synced from the Python registry).
- Published computed metrics go to `curated.indicator_result`; those on the project grid go to raster files, each named by its `curated.indicator_result_set` ([ADR 0028](../adr/0028-grid-values-are-stored-as-raster-files.md)).
- Curated tables do not depend on source filenames for identity.
- Current-row replacement is atomic and enforced by the repository layer (see `06_CANONICAL_DATA_MODEL.md`, "Current-row uniqueness").
- **Spatial indexing.** `curated.feature.geometry` is indexed by an R-tree via the **DuckDB spatial extension** (`INSTALL spatial; LOAD spatial;`); the migration that creates the column also creates `CREATE INDEX feature_geom_idx ON curated.feature USING RTREE (geometry)` (or the backend-equivalent). Use it for supported index-scan shapes such as a column predicate against a constant geometry. Do not assume it accelerates arbitrary many-to-many spatial joins: DuckDB's R-tree index scan currently requires a constant geometry. Those paths use DuckDB's native spatial-join operators where supported, or explicit bulk candidate generation with STRtree/cKDTree followed by the exact predicate. PostgreSQL/PostGIS adapters use GiST instead — the migration template differs but the contract is identical: every queryable geometry column is spatially indexed.
- **Geometry storage.** Geometries are stored as **WKB** (Well-Known Binary); DuckDB's spatial extension and PostGIS both accept WKB natively. Avoid WKT in storage (parsing overhead, larger size).

Scenario boundary: **ingestion writes baseline only.** Scenario deltas flow through `ScenarioRepository` (see `14_SCENARIO_ARCHITECTURE.md`), never through ingestion. The pipeline does not branch on `scenario_id`.

## Serving

Serving views are stable read contracts.

Rules:

- APIs and workers should prefer `serving` views over raw curated tables.
- Serving views may denormalize common joins.
- Serving views are read-only from application code.
- Serving views protect clients from curated schema evolution.

## Loader contract

A **loader** is a unit of code that produces canonical features (or observations, or grid layers). External fetching is **one kind** of first step; reading upstream loaders' outputs is another. Both are normal. This is the **asset-centric / DAG-of-typed-transformations** pattern used by Dagster software-defined assets, dbt models, and Kedro nodes — every materialized output is a node that declares its typed inputs and a typed output. There is no separate concept for "feature derivers" in GHSCI; derivation is just a loader whose inputs are upstream loaders.

Loaders are typed Pydantic-modelled units, analogous to indicator decorators (see `08_INDICATOR_AUTHORING.md`, "Indicator IDL").

### External-fetch loader (declares an external source)

```text
@source_loader(
    provider="OpenStreetMap",
    integration_role="osm",
    transformation_steps=["raw_fetch", "standardize_to_geoparquet"],
    standardized_contract="vector_v1",
    expectation_set=OsmExpectations,                 # Pydantic model
)
class OsmLoader:
    def fetch_raw(self, ctx, source_decl) -> RawAsset: ...
    def standardize(self, ctx, raw_asset) -> StandardizedAsset: ...
    def to_curated(self, ctx, standardized_asset) -> CuratedWriteBatch: ...
```

### Derivation loader (reads upstream loaders, no external fetch)

A loader with `upstream_loaders` declared and `provider="derived"` skips the `raw_fetch` step entirely. Its inputs are the curated outputs of the named upstream loaders, plus those of each `optional_upstream_loaders` role that ran in this plan (`upstreams` has no key for an optional upstream that is absent or failed; the loader checks `"role" in upstreams`).

```text
@source_loader(
    provider="derived",
    integration_role="grid_cells",
    upstream_loaders=["region"],                   # consumes region features (AOI clip)
    transformation_steps=["rasterize_pixels"],
    standardized_contract="vector_v1",
    expectation_set=GridCellExpectations,
    produces_feature_types=["grid_cell"],          # advertised for the loader DAG
)
class RasterGridLoader:
    def derive(self, ctx, upstreams) -> CuratedWriteBatch:
        region = upstreams["region"]
        cells = vectorise_pixels(region.geometry, params=ctx.params)
        return CuratedWriteBatch(features=cells)
```

A loader with **multiple upstreams** is identical in shape:

```text
@source_loader(
    provider="derived",
    integration_role="sample_points",
    upstream_loaders=["region", "network", "raster_grid"],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["sample_point"],
    produces_relationship_kinds=["spatial_containment"],
    parameters=SamplePointLoaderParams,
    expectation_set=SamplePointExpectations,
)
class SamplePointLoader:
    def derive(self, ctx, upstreams) -> CuratedWriteBatch:
        region = upstreams["region"]
        network = upstreams["network"]
        grid = upstreams["raster_grid"]
        points = sample_along_edges(network.edges, region.geometry,
                                    spacing_m=ctx.params["spacing_m"])
        # Spatial containment: each point's containing grid cell.
        containment = spatial_join_within(children=points, parents=grid)
        return CuratedWriteBatch(
            features=points,
            relationships=[
                FeatureRelationshipRow(
                    parent_feature_id=parent_id,
                    child_feature_id=child_id,
                    relationship_kind="spatial_containment",
                    metadata_json={"join_method": "ST_Within"},
                )
                for child_id, parent_id in containment
            ],
        )
```

### Decomposed OSM pipeline (one role per feature type)

The OSM-derived pipeline is **decomposed across loaders**, not a single monolith: `OsmLoader` fetches the PBF and standardizes it to GeoParquet (producing a standardized artifact, **no curated features**); each downstream loader then derives exactly one feature type from that artifact, wired by `integration_role` upstreams. This keeps each loader independently testable, fingerprinted, and re-derivable.

```text
@source_loader(provider="OpenStreetMap", integration_role="osm",
    transformation_steps=["raw_fetch", "standardize_to_geoparquet", "to_curated"],
    standardized_contract="vector_v1", produces_feature_types=[])      # artifact only
class OsmLoader: ...

@source_loader(provider="derived", integration_role="network",
    upstream_loaders=["region", "osm"], transformation_steps=["derive"],
    produces_feature_types=["network"])         # ONE sentinel feature carrying
class NetworkLoader: ...                         # nodes/edges GeoParquet paths

@source_loader(provider="derived", integration_role="poi",
    upstream_loaders=["region", "osm"], transformation_steps=["derive"],
    produces_feature_types=["poi"])
class PoiLoader: ...

@source_loader(provider="derived", integration_role="open_space",
    upstream_loaders=["region", "osm"], transformation_steps=["derive"],
    produces_feature_types=["open_space"])
class OpenSpaceLoader: ...
```

The routable network is **not** stored as per-node/per-edge `feature` rows: `NetworkLoader` emits a single `network` sentinel feature whose `attributes_json` carries the nodes + edges GeoParquet paths (and `target_crs`). `SamplePointLoader` rebuilds an in-memory graph from those parquet files at compute time, and the accessibility producer indicators do the same in their kernels (see `indicators/builtins/accessibility.py`).

Tag-rule / overlay files (the packaged `who_destinations.yaml` + per-project POI `layer2_overlay_path`) are loader-config assets. They are **fingerprinted** by the loader's `source_fingerprint` (so a re-apply re-derives when a rule file changes) and snapshot-pinned through the project config. (Open space's definition is fixed in code — `_open_space_def.py` — and likewise fingerprinted via `source_fingerprint`, not a file asset.) (`catalog.file_asset` registration with `role='loader_config'` is part of the target design but not yet wired — see the `FileAssetRegistration` status note.)

#### `osm_destination_definitions.csv` format

Pipe-separated `|` (avoids CSV-quoting issues with OSM tag values that contain commas) with a header row. One row per destination category:

```text
category|osm_filter|geometry_kinds|min_area_m2|notes
fresh_food_market|shop=greengrocer OR shop=supermarket OR shop=marketplace|point,polygon||
convenience|shop=convenience OR shop=variety_store|point,polygon||
public_transport|highway=bus_stop OR railway=station OR public_transport=stop_position|point||"OSM-tagged stops; GTFS feeds add to pt_stop separately"
public_open_space|leisure=park OR landuse=recreation_ground OR leisure=garden|polygon|500|"polygons only; ≥500 m²"
```

| Column | Type | Notes |
|---|---|---|
| `category` | str | Snake_case category slug; becomes `<category>` in observation keys (`distance_to_nearest_<category>_m`). Validated against the `produces_observation_keys` declaration. |
| `osm_filter` | str | Overpass-QL-style tag filter used by the applicable OSM feature loader. Network filters are versioned profiles, not free-form reader overrides. |
| `geometry_kinds` | csv list | Subset of `point,line,polygon`; rows whose geometry kind is not listed are dropped. |
| `min_area_m2` | float | Polygons below this area are dropped (computed in the project's `metric_crs`). Empty = no minimum. |
| `notes` | str | Free text; not consumed by code. |

Public open space has no such table: its definition is fixed legacy GHSCI and lives in code (`loaders/builtins/_open_space_def.py`), not in a loader-config asset.

### Multi-step external loader: `GtfsLoader`

GTFS Schedule feeds (transit timetables) feed the GTFS-aware accessibility indicators. The architecture **adopts existing maintained libraries** rather than re-implementing GTFS parsing:

- **gtfs-kit** ([github.com/mrcagney/gtfs_kit](https://github.com/mrcagney/gtfs_kit), MIT, actively maintained as of v14.x) — Python-native GTFS parsing, validation (structural + type + referential integrity), and schedule analysis. The pandas-friendly de facto standard.
- **`GtfsExpectations`** Pydantic model — domain-specific consumer-side checks (calendar coverage on `representative_date`; non-empty `stop_times`; headway distribution plausibility; `route_types` matches at least one route; stops within project region bounds). Implemented under the loader; runs as the validation gate per `05_DATA_PIPELINE.md` "Validation gate".

**No JVM dependency.** GHSCI's deployment posture is Python-only (per `16_SECURITY_AND_DEPLOYMENT.md`) and the testing posture is Python-only (per `15_TESTING.md`). The official MobilityData/gtfs-validator (Java) is **not** used — we don't need full GTFS-publisher conformance certification for our consumer use case (computing stop locations and headways), and adding a JVM to the runtime contradicts the architecture. (CI's one JVM is veraPDF, in the `python` job: the reference PDF/UA and PDF/A validator, which has no Python equivalent. It checks report files and ships nowhere.) If a non-conformant feed slips past gtfs-kit + our `GtfsExpectations`, it's caught either at indicator-compute time (zero stops in the expected range fails the expectation suite) or by the per-record quarantine routing.

Both live inside the loader; **indicator code never imports either**. This is the same pattern used elsewhere in the architecture: domain libraries (osmnx, rasterio, rustworkx, gtfs-kit) live inside loaders; indicator kernels read canonical observations.

```text
@source_loader(
    provider="GTFS",
    integration_role="gtfs",
    upstream_loaders=["region"],
    transformation_steps=["derive"],         # single step: read zip → pt_stop
                                             # features + per-stop headway observations
    standardized_contract="gtfs_v1",
    expectation_set=GtfsExpectations,        # Pydantic ExpectationSet
    produces_feature_types=["pt_stop"],
    produces_relationship_kinds=["spatial_containment"],   # pt_stop → grid_cell
    produces_observation_keys=[
        "pt_stop_median_headway_min_<period_slug>",
        "pt_stop_service_modes",
    ],
)
class GtfsLoader:
    def fetch_raw(self, ctx, source_decl) -> RawAsset: ...

    def standardize(self, ctx, raw_asset) -> StandardizedAsset:
        feed = gtfs_kit.read_feed(raw_asset.path, dist_units="km")
        feed.validate()                          # gtfs-kit's structural + referential checks
        # Persist normalized parquet sidecars for the tables we'll use.
        ...

    def derive_pt_stops(self, ctx, std, upstreams) -> CuratedWriteBatch:
        # stops.txt rows → pt_stop features (EPSG:4326 per GTFS spec).
        # Spatial join against upstreams["grid_cells"] for containment.
        ...

    def compute_headway(self, ctx, std, params) -> CuratedWriteBatch:
        # For each stop, compute median inter-arrival time on
        # params.representative_date within params.time_window across
        # trips matching params.route_types / params.agency_ids. Use
        # gtfs-kit's underlying stop_times table; we own the
        # ~30-line median-inter-arrival computation.
        ...
```

Loader parameters (Pydantic-modeled, declared on `@source_loader` via `parameters=`):

```text
class GtfsLoaderParams(BaseModel):
    feed_paths: list[str] = []               # uploaded feed zips (Mode A)
    fetch_feeds: list[dict] = []             # service-fetch specs (Mode B)
    fetch_cache_dir: str | None = None       # where fetched feeds are cached
    representative_date: str                 # "YYYYMMDD" service day
    time_window: TimeWindow = "weekday_am_peak"   # TCQSM bucket OR {"start","end"}
    date_range: tuple[str, str] | None = None    # end-exclusive YYYYMMDD span
    service_days: tuple[DayOfWeek, ...] | None = None  # None = what time_window implies
    route_types: list[RouteType] | None = None   # None = all modes
    agency_ids: list[str] | None = None          # None = all agencies
    interpolate_stop_times: bool = False
    legacy_no_direction_split: bool = False  # pool the directions (not legacy parity)
```

These parameters are snapshot-pinned through the project config snapshot, like every other loader parameter set. The `_at_least_one_feed` validator requires either uploaded `feed_paths` or `fetch_feeds` (both empty is rejected).

**Mode A / Mode B (mirrors `RasterGridLoader`).** *Mode A* consumes uploaded feed zips (`feed_paths`). *Mode B* is service-fetch: `fetch_feeds` entries download feeds from the Mobility Database (keyless CSV catalog) or Transitland (REST API) via `loaders/builtins/_gtfs_fetch.py`, resolved by `GtfsLoader.resolve_runtime_params` (which runs before `source_fingerprint`) — each fetched feed is cached into `fetch_cache_dir` and appended to `feed_paths`, so the byte-hash fingerprint over the local feeds works unchanged.

Observation key naming convention for GTFS:

- `pt_stop_median_headway_min_07_19` — median headway in minutes for the 07:00–19:00 analysis period. The period slug encodes start/end hour to keep keys self-describing.
- `pt_stop_service_modes` — JSON array of mode names (`["Bus","Tram"]`) the stop is served by, after the `route_types` filter is applied.
- Multiple analysis periods produce multiple keys (e.g. `…_07_09`, `…_17_19` for AM/PM peaks); each is a separate observation.

Indicator side: generic `pct_access_500m_pt_gtfs_freq_30_score` / `pct_access_500m_pt_gtfs_freq_20_score` are direct grid indicators that read these `pt_stop_*` features and fuse bounded routing with scoring. The specialised pedestrian chain also computes per-sample-point distances for published walkability composites (see `08_INDICATOR_AUTHORING.md`, "Example 1 — direct").

GTFS-Realtime feeds (vehicle positions, real-time delays) are **out of v1 scope.** A `GtfsRealtimeLoader` could be added later behind the same loader contract using `MobilityData/gtfs-realtime-bindings` (Apache-2.0, actively maintained). Not addressed in v1 because the reference catalog's indicators all read from static schedules.

### Network-derived metrics are computed by accessibility *indicators*, not a loader

Network-derived metrics are **not** produced by a loader — there is no `AccessibilityLoader`. Generic accessibility is computed directly for every AOI grid cell in [`indicators/builtins/grid_accessibility.py`](../../src/ghsci/indicators/builtins/grid_accessibility.py), without population or persisted sample-point inputs. The specialised published walkability chain computes distances and neighbourhood densities on pedestrian samples in [`indicators/builtins/accessibility.py`](../../src/ghsci/indicators/builtins/accessibility.py). The full roster and execution contract live in `11_INDICATOR_CATALOG.md` and `10_INDICATOR_EXECUTION.md`.

- **Grid accessibility producers** (8 `pct_access_500m_<destination>_score` slugs, `computation_kind="direct"`): read the network, grid, analysis region, and destinations; derive all AOI origins in memory and fuse routing with scoring.
- **Pedestrian distance producers** (8 `sp_distance_<destination>_m` slugs, `computation_kind="direct"`): read the network, specialised `sample_point` support, and destinations, and emit one result per pedestrian sample for downstream walkability composites.
- **Density producers** (2: `sp_local_nh_avg_pop_density`, `sp_local_nh_avg_intersection_density`, `direct`): additionally read `FeatureInput("grid_cell")` + `ObservationInput("population_total")` for the neighbourhood population/intersection densities.
- **Access scores** (the Family-1 `sp_access_<x>_score` slugs, `computation_kind="composite"`): read the matching distance producer via `IndicatorResultInput` and apply soft-threshold scoring (see `08_INDICATOR_AUTHORING.md`).

Because the Dijkstra is an indicator, its reuse is governed by the indicator result-set fingerprint (a re-ingest → new `ingestion_run_id` → recompute), not by a loader's `source_fingerprint`. The ~10 sibling producers in one compute run share a memoized graph load so the osmnx graph is rebuilt once.

#### Network-graph implementation specifics (in the producer indicators)

- Graph: **rustworkx** `PyGraph` (undirected for pedestrian network; switch to `PyDiGraph` for one-way bicycle/car networks if added later).
- Edge weight: `length_m` (precomputed when the network sentinel is built, in `metric_crs`).
- Shortest-path algorithm: rustworkx `dijkstra_shortest_path_lengths` with a per-source upper bound to short-circuit. Multi-source Dijkstra (`dijkstra_search` with seed set) used for population-density-within-radius computations.
- Sample-point snapping: each `sample_point` is snapped to its nearest graph **node** via a `scipy.spatial.KDTree` over node coordinates (a single batched query for all origins), then routing runs from the snapped node.
- Index persistence: the in-memory graph is **not persisted** between runs in v1; it's rebuilt from the `network` sentinel's GeoParquet at the start of the compute run. Build cost is ~5–15 s for a city-scale pedestrian network and amortizes across the per-category producers via the shared memoized load.

#### Zonal statistics: `exactextract`

The density producer indicators aggregate `population_total` raster values within sample-point network buffers using **exactextract** (Python bindings: `exactextract`, MIT license, ISciences-maintained). Why exactextract is the geospatial standard for this:

- **Pixel-area-weighted**: when a buffer polygon partially overlaps a raster cell, the cell contributes proportionally to its area inside the polygon. Naïve approaches (centroid-only, all-cells-touching) systematically over- or under-count.
- **Vectorized over all polygons in one pass**: scales linearly with raster size, not with `polygons × cells`.
- **Used by**: WorldPop publications, UN OCHA HDX, USGS, the GHSL/GHS-POP team itself for validation reports.

Inputs: a `rasterio` dataset and an iterable of `shapely` geometries. Outputs: per-polygon weighted-sum + count of contributing cells.

#### Intersection density (no separate `feature_type`)

Intersections are not a distinct `feature_type` in v1. The "intersection density" metric per sample point is computed *inside* the `sp_local_nh_avg_intersection_density` producer from the network's node table (read from the `network` sentinel's GeoParquet; there are no per-node feature rows): by default the centroids of OSMnx `consolidate_intersections` clusters at `intersection_count_tolerance_m` (12 m, published GHSCI), or every node of degree ≥ 3 when the tolerance is unset; the methodology's `intersection_candidates` rule decides which nodes are candidates. Adding a typed `intersection` feature_type would be additive in v2 if a downstream consumer ever needs the per-intersection geometry as a first-class object.

Per-project accessibility tuning (reference distances, neighbourhood buffer, graph cutoff) flows through the config→indicator param channel (`indicators.overrides`, keyed by indicator slug), not loader params — see `11_INDICATOR_CATALOG.md` and `04_CONFIGURATION_MANAGEMENT.md`.

### Rules

- Each loader handles exactly one `(provider, integration_role)` pair. Sync rejects collisions.
- The loader's declared `standardized_contract` must be one of the registered contracts (`raster_v1`, `vector_v1`, `network_v1`, `tabular_v1`, `gtfs_v1`).
- `produces_feature_types` advertises every `feature_type_slug` the loader writes across its steps. The orchestrator uses this for the loader DAG and to validate `upstream_loaders` references.
- `produces_observation_keys` (optional) advertises every `attribute_key` a loader writes, as observations or as grid layers — useful for any loader whose primary output is values rather than features (e.g. `GreennessLoader`).
- `produces_relationship_kinds` (optional) advertises every `relationship_kind` a loader writes to `curated.feature_relationship`. When a loader produces features whose `feature_type.parent_type_slug` is set, sync warns at startup if the loader does not also declare the expected relationship kind — catching the common drift case ("you forgot to write the containment rows") at sync time instead of at indicator-run time. Relationship rows ride along with feature rows in the same `CuratedWriteBatch` so the pipeline writes them atomically.
- `upstream_loaders` references must resolve to other registered loaders. Cycles are rejected at sync time, mirroring indicator dependency cycle rejection in `09_INDICATOR_LIFECYCLE.md`.
- A derivation loader (`provider="derived"`) reads project intent and/or upstream loader outputs. Most derived loaders declare at least one `upstream_loaders` entry; root derived loaders such as `RegionLoader` may declare an empty list because they derive directly from project configuration.
- Current v1 opens one `ingestion_run` per loader invocation, not one row per declared `transformation_step`. The row records the loader's ordered `transformation_steps`, params, source fingerprint, and upstream `ingestion_run.id` values so reruns against unchanged inputs reuse the same logical loader-run identity via the duplicate-run guard (see `06_CANONICAL_DATA_MODEL.md`, "Ingestion idempotency"). Per-step `ingestion_run` rows remain a compatible finer-grained future split.
- Loaders never write directly to `curated.*`. They produce a typed `CuratedWriteBatch` and the pipeline calls `FeatureRepository.bulk_insert_features(...)` / `ObservationRepository.write_current_observations(...)` (see `03_STORAGE_ABSTRACTION.md`).
- Loaders are scenario-blind. They write baseline only.
- Adding a loader is one Python module + the typed declaration above; no schema migration required.

### Loader validation surfaces

Mirrors the indicator surfaces in [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md), "Validation surfaces". Bad loaders fail at the earliest possible point.

| # | Surface | Triggered by | Rejects |
|---|---|---|---|
| 1 | Decorator-time | Python import of the loader module | Type errors on `@source_loader` arguments; non-snake-case slug; unknown `standardized_contract`; `produces_feature_types` referencing undeclared types. Raises `LoaderDefinitionError`; the import fails; the server fails to start. |
| 2 | Sync-time | Catalog sync at startup / project init | `(provider, integration_role)` collision; `upstream_loaders` references that do not resolve; `upstream_loaders` cycle; `produces_feature_types` includes a slug whose `parent_type_slug` requires a relationship_kind not declared in `produces_relationship_kinds`. Raises `LoaderDefinitionError`; sync aborts; catalog stays at its previous valid state. |
| 3 | Plan-time | Orchestrator builds the run DAG for a request | Required upstream loader has not produced its `ingestion_run` for the active scenario; required `data_source` not registered. Returns a planner-error response; no `ingestion_run` is created. |
| 4 | Run-time | Worker executes a loader invocation | Source unreachable; Standardized contract validation failed; `ExpectationSet` failure rate exceeds the loader's threshold. Records the failure on the `ingestion_run` row; loader-isolated per-record violations route to `catalog.ingestion_quarantine`. |

### Concrete schemas (loader IDL)

Pydantic v2 models. Naming conventions per `04_CONFIGURATION_MANAGEMENT.md`, "Naming conventions (canonical reference for all schemas)".

#### `LoaderSpec` — the `@source_loader` accepted argument shape

```text
LoaderSpec  (validated when `@source_loader(...)` is invoked)

  # ---- Identity ----
  provider                          str               # e.g. "GHS-POP", "OpenStreetMap",
                                                      #      "GTFS", "derived"
  integration_role                  str               # e.g. "raster_grid", "osm",
                                                      #      "network", "gtfs",
                                                      #      "grid_cells", "sample_points"

  # ---- Pipeline shape ----
  transformation_steps              list[str]         # ordered step names; most
                                                      # derive-only loaders use
                                                      # ["derive"] (OsmLoader uses
                                                      # ["raw_fetch",
                                                      #  "standardize_to_geoparquet",
                                                      #  "to_curated"])
  upstream_loaders                  list[str]         = []
                                                      # integration_role strings, e.g.
                                                      # ["region", "network",
                                                      #  "raster_grid"]
  optional_upstream_loaders         list[str]         = []
                                                      # roles read only when the plan
                                                      # has them; see
                                                      # dag.upstream_roles
                                                      # (the two lists are disjoint
                                                      # and neither names the loader
                                                      # itself: _upstreams_consistency,
                                                      # LoaderDefinitionError)
  standardized_contract             Literal["raster_v1", "vector_v1",
                                            "network_v1", "tabular_v1",
                                            "gtfs_v1"]
  expectation_set                   type[BaseModel]   # Pydantic ExpectationSet class

  # ---- What the loader produces (advertised for the loader DAG) ----
  produces_feature_types            list[str]         = []
                                                      # feature_type slugs
  produces_observation_keys         list[str]         = []
                                                      # attribute_keys
  produces_relationship_kinds       list[Literal["spatial_containment",
                                                 "network_proximity",
                                                 "euclidean_proximity"]] = []

  # ---- Operational metadata ----
  worker_profile                    Literal["io", "cpu"]      = "io"
                                                      # asyncio vs ProcessPool
                                                      # (see 12_ORCHESTRATION.md)

  # ---- Parameters ----
  parameters                        type[BaseModel] | None    = None
                                                      # Pydantic model class

  # ---- Implementation reference (set by the decorator) ----
  implementation_ref                str               # dotted path to the loader class
```

#### `ExpectationSet` — Pydantic suite for the validation gate

A Pydantic model the author writes per loader. Each field is an expectation evaluated during the Standardized → Curated promote step. Suite-level outcomes fail the run; loaders with record-level diagnostics may additionally route bad records to `ingestion_quarantine`, per `05_DATA_PIPELINE.md`'s "Validation gate".

```text
ExpectationSet  (loader-author writes a subclass)

  # All fields optional; only the ones the author cares about are populated.

  min_record_count                  int | None        = None
  max_record_count                  int | None        = None
  expected_record_count             int | None        = None
                                                      # exact, with tolerance
  record_count_tolerance_pct        float             = 5.0

  required_columns                  list[str]         = []
  not_null_columns                  list[str]         = []

  geometry_validity_min_ratio       float | None      = None    # in [0.0, 1.0]
  geometry_kind                     Literal["point", "line", "polygon",
                                            "multipoint", "multiline",
                                            "multipolygon"] | None = None

  value_ranges                      dict[str, ValueRange] = {}
                                                      # column -> {min, max}
  unique_columns                    list[list[str]]   = []
                                                      # each inner list is a
                                                      # composite-unique tuple

  expected_crs                      str | None        = None    # e.g. "EPSG:4326"

  suite_failure_threshold_pct       float             = 1.0
                                                      # if >X% of records fail
                                                      # any expectation, the
                                                      # run is failed; otherwise
                                                      # bad records → quarantine

ValueRange
  min                               float | None      = None
  max                               float | None      = None
```

**Implementation status.** The sketch above is the target shape; the shipped
`ExpectationSet` (`src/ghsci/loaders/types.py`) carries only the three
`expected_min_*` count floors, which is all `LoaderRunner._evaluate_expectations`
checks. `suite_failure_threshold_pct` is **not implemented** and has no shipped
counterpart: it presupposes per-record quarantine routing, and nothing writes
`ingestion_quarantine` rows yet. A `suite_failure_threshold` field did once exist
on the base class with no reader; it was removed rather than left standing, since
an unread threshold on a validation gate reads as a safety net that is not there.
Reintroduce it alongside the code that honours it.

What the runner *does* report beyond the floors: a loader whose batch is
completely empty emits a WARNING (`event="loader_empty_batch"`) regardless of its
declared minimums — several loaders legitimately declare `expected_min_features=0`
(a GTFS `route_types` filter with no matching service, an AOI with no open space),
which skips the check entirely and would otherwise make "produced nothing"
indistinguishable from "produced thousands".

GTFS loader's `ExpectationSet` is `GtfsExpectations` (per the GTFS section above): calendar coverage, headway plausibility, mode-filter coverage, stops within region. The base type is the same; the fields differ per loader.

#### `CuratedWriteBatch` — what loaders return from each step

```text
CuratedWriteBatch                   # what `derive(...)`, `to_curated(...)`
                                    # etc. return (src/ghsci/loaders/types.py)

  features                          list[FeatureWrite]        = []
  observations                      list[ObservationWrite]    = []
  relationships                     list[RelationshipWrite]   = []
  lattice                           Lattice | None            = None
  grid_layers                       list[GridLayerWrite]      = []
  retired_grid_layers               list[str]                 = []
  retired_observation_scopes        list[tuple[str, str]]     = []
```

The pipeline applies the batch atomically: features, observations, relationships and grid layers in one repository transaction (`apply_curated_write_batch`).

> **Status (v1).** The v1 `CuratedWriteBatch` carries no more curated writes than those.
> Two fields from the target design are **not** on the model yet:
> - `asset_registrations` — **raw-zone** registration is wired outside the
>   batch (the runner's `RawAssetRecorder`, see "Raw-zone inventory"); a
>   batch-carried `asset_registrations` field for Standardized/serving files
>   remains deferred until a consumer reads those zones. (Durable Standardized
>   artifacts are still content-addressed and reused on disk — see
>   "Standardized zone" below — just not catalogued.)
> - `expectation_summary` — expectation results are raised inline by the runner
>   (`_evaluate_expectations` → `ExpectationSuiteFailed`), not returned on the
>   batch.

#### `FeatureRelationshipRow` — what loaders write to relationships

```text
FeatureRelationshipRow

  parent_feature_id                 UUID
  child_feature_id                  UUID
  relationship_kind                 Literal["spatial_containment",
                                            "network_proximity",
                                            "euclidean_proximity"]
  relationship_metric               str | None        = None
                                                      # for proximity kinds:
                                                      # "network_walking",
                                                      # "euclidean", etc.
  distance_m                        float | None      = None
                                                      # for proximity kinds
  metadata                          dict[str, Any]    = {}
                                                      # e.g. {"join_method":
                                                      #       "ST_Within"}
```

Loaders write only base `feature_relationship` rows — transitive descendants/ancestors are recomputed on read by the `FeatureRelationshipRepository`, not materialized (per `06_CANONICAL_DATA_MODEL.md`, "Transitive containment reads").

#### `FileAssetRegistration` — what loaders register for newly-produced files

> **Status (v1): partially wired.** Raw-zone registration ships (the runner's
> `RawAssetRecorder` + the `external_file_reports` loader hook — see
> "Raw-zone inventory"; consumed by `GET …/assets` and the web Data page).
> A batch-carried `asset_registrations` field for **Standardized/serving**
> files is still target design — deferred until a consumer reads those zones.
> Durable Standardized reuse is provided by on-disk content-addressing today
> (see "Standardized zone").

```text
FileAssetRegistration

  storage_uri                       str               # final storage URI
                                                      # (e.g. file://… or s3://…)
  format                            str               # "cog", "geoparquet",
                                                      # "csv", "pbf", "gtfs_zip"
  zone                              Literal["raw", "standardized",
                                            "materialization", "report"]
  role                              str               # e.g. "raw_source",
                                                      # "standardized",
                                                      # "loader_config",
                                                      # "materialization"
  content_sha256                    str | None        = None
                                                      # required for `raw` zone
  crs                               str | None        = None
                                                      # native CRS if non-WGS84
  bounds                            tuple[float, float,
                                          float, float] | None = None
                                                      # lon_min, lat_min,
                                                      # lon_max, lat_max
  resolution                        str | None        = None
                                                      # e.g. "100m", "9 arcsec"
  band_metadata                     list[BandMetadata] | None = None
                                                      # for rasters
  partition                         dict[str, Any]    = {}
                                                      # e.g. {"year": 2020}
  metadata                          dict[str, Any]    = {}

BandMetadata
  band                              int
  description                       str | None        = None
  nodata_value                      float | int | None = None
```

#### `ExpectationSummary` — per-run validation outcome (lineage)

```text
ExpectationSummary

  records_evaluated                 int
  records_passed                    int
  records_quarantined               int
  records_failed_suite              int               # rows that triggered
                                                      # suite-level failure
  failures_by_code                  dict[str, int]    # error_code -> count
                                                      # (vocabulary from
                                                      # ingestion_quarantine)
  suite_outcome                     Literal["pass", "warn", "fail"]
```

Stored on `ingestion_run.details_json`; emitted as a custom facet on the OpenLineage event for the run.

### Loader DAG

The orchestrator (see `12_ORCHESTRATION.md`) computes a DAG from `upstream_loaders` and indicator `IndicatorResultInput` declarations. In current v1, `data_preparation` runs are ingest-only: each selected loader is executed as a loader-step task that opens one `ingestion_run` for the loader invocation and runs the loader's declared `transformation_steps` in order. Indicator computation is launched separately as an `indicator_computation` run against already-ingested state. A loader task is "ready" when all tasks for its declared upstream loaders have completed successfully.

The DAG is reusable across projects: each project apply triggers only the subset of loaders relevant to its config (e.g. a project that does not use GTFS does not run the GTFS loader).

V1 builtin loaders (8; integration_role → produced feature type):

- `region` (RegionLoader → `region`; bbox or boundary file).
- `raster_grid` (RasterGridLoader → `grid_cell`; the default population pipeline).
- `osm` (OsmLoader; fetches + standardizes the PBF, produces no curated features) feeding `network` (NetworkLoader → `network` sentinel), `poi` (PoiLoader → `poi`), and `open_space` (OpenSpaceLoader → `open_space`).
- `sample_points` (SamplePointLoader → `sample_point`; upstream: region + network + raster_grid).
- `gtfs` (GtfsLoader → `pt_stop`; derived headway observations).

(The per-sample-point distance + neighbourhood-density metrics are **not** loaders — they are `direct`/`composite` accessibility *indicators* that run in the compute run; see `11_INDICATOR_CATALOG.md`.)

Additional providers and derivations are added as new loader modules.

## Failure and retry semantics

- Failed ingestion runs stay visible with error details.
- Retrying an ingestion creates a new ingestion run **unless the idempotency key matches a still-`running` or `succeeded` run** (see `06_CANONICAL_DATA_MODEL.md`, "Ingestion idempotency").
- Retrying may reuse an existing `data_source` if provider, name, and version match.
- Curated current-row replacement must retire or supersede old rows explicitly; it must not silently overwrite lineage.
- If a failure happens after partial file work, the ingestion run records the failure and cleanup is a separate best-effort concern.

### Retry posture (v1)

V1 ships **no automatic retries** — failed and cancelled ingestion runs are re-requestable manually only. The duplicate-run guard (`ingestion_idempotency_key` partial uniqueness, see `06_CANONICAL_DATA_MODEL.md`) prevents retry storms when the same request is replayed.

Automatic retry policies (per-source backoff, max-attempts, circuit breaker) are on the v2 line. Until then, integrators must not assume "the pipeline will eventually succeed if I just keep waiting."

### Concurrency control during ingestion

| Concern | v1 limit | Where set |
|---|---|---|
| Concurrent `transformation_step` tasks per run | bounded by orchestrator pools (`cpu_workers=cpu_count-1`); each task picks the right pool via the loader's `worker_profile` | `DeploymentConfig.executor` (per [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md)). |
| Concurrent HTTP fetches inside one `raw_fetch` | **4** (per loader instance); use `httpx.AsyncClient(limits=httpx.Limits(max_connections=4))` for per-host politeness | Loader implementation; not configurable in v1. |
| Concurrent file writes to one Standardized directory | **1** (serialized) — avoids partial-write races | Repository layer. |
| Per-loader request rate against public services | exponential backoff with jitter on HTTP 429/503; max 3 retries; honor `Retry-After` headers | `httpx-retries` or equivalent middleware; per-loader. |

### HTTP-fetch caching

Loaders that fetch from HTTP services (Overpass, GHS-POP, Geofabrik, GTFS publishers) must:

- Send `If-None-Match: <etag>` and/or `If-Modified-Since: <last-modified>` headers when the upstream version on `data_source.last_known_upstream_version` is set; treat `304 Not Modified` as "no new content" → record an `ingestion_run` with `status='succeeded'` referencing the existing Raw asset (via the duplicate-run guard).
- Record the response `ETag` and `Last-Modified` headers on `data_source.last_known_upstream_version` for next time.
- Respect `Retry-After` on 429 and 503; respect upstream `Cache-Control: max-age` to avoid hammering services.

This is standard HTTP-conditional-request behavior (RFC 9111); it makes re-applies cheap and keeps GHSCI a polite citizen of public-service ecosystems (Overpass in particular has documented usage policies).

## Lineage events

Per-`ingestion_run` OpenLineage events are a **reserved v1.x slice** (not yet implemented); the run-level event from [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md) is always emitted. When per-task emission lands, every `ingestion_run` state transition will emit an OpenLineage-compatible event so external tooling (lineage UIs, audit dashboards, alerting) can observe ingestion at task granularity.

Events emitted (when per-task emission is enabled):

| Event | Trigger | OpenLineage `eventType` |
|---|---|---|
| `START` | Worker has opened the ingestion_run with `status='running'`. | `START` |
| `COMPLETE` | Run completed successfully (`status='succeeded'`). | `COMPLETE` |
| `FAIL` | Run transitioned to `failed` or `cancelled`. | `FAIL` (`ABORT` for cancellations) |

Each event carries:

- `run.runId` = `ingestion_run.id`.
- `job.namespace` = the project ID; `job.name` = `<provider>.<transformation_step>`.
- `inputs` = upstream Raw assets (with content hashes) and the prior `ingestion_run.id` for chained transformation steps.
- `outputs` = produced Standardized assets and Curated row counts.
- Custom facets: - `ghsci.idempotencyKey` - `ghsci.codeVersion` - `ghsci.configSnapshotId` - `ghsci.expectationSummary` (counts of pass / quarantine / suite-fail)

This mirrors the indicator observability story (`10_INDICATOR_EXECUTION.md`, "Observability and lineage events"). The transport (file emitter / HTTP collector) is configured at the storage manager, not the worker.

## Source registration

A source record should answer:

- What provider produced this data?
- What version or capture time is represented?
- Is the data vector, raster, network, table, or service-derived?
- Does it define features, enrich features, or support indicator computation?
- Where is the durable source or canonical asset?
- What is the expected update cadence (annual, monthly, static)?

The `expected_update_frequency` and `last_known_upstream_version` columns on `catalog.data_source` (see `06_CANONICAL_DATA_MODEL.md`) drive the UI freshness indicator.

## Asset registration

An asset record should answer:

- Which source and ingestion run created it?
- Which zone is this asset in (`raw` | `standardized` | `materialization` | `report`)?
- Where is the file?
- What is the file format and Standardized contract version (if any)?
- What CRS and spatial extent does it have?
- What resolution, banding, or schema metadata matters for computation?
- What is the content `sha256`?
- What partition does this asset cover (if applicable)?

Partition hints are recorded on `file_asset.metadata_json`, e.g. `{"partition": {"year": 2020}}`. v1 does not enforce partition semantics (DuckDB has no native partition predicate pushdown for file-system layouts the way Iceberg does); the convention is recorded now so a v2 lift to Iceberg / Delta is a metadata change rather than a restructure.

## Materialization formats

Indicator `materializations` (declared on `@indicator`, lazy on first request — see [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md)) and report renderings produce file_assets with `zone='materialization'` or `zone='report'`. Format choices:

| Materialization kind | Format | Producer | Notes |
|---|---|---|---|
| `cog` (raster indicator results) | COG (Cloud-Optimized GeoTIFF) | `rio-cogeo` per the COG production parameters above | Single asset per `(indicator, scenario, run)`. |
| `geoparquet` (vector indicator results) | GeoParquet 1.1 per the conventions above | `geopandas.to_parquet` | Single asset per `(indicator, scenario, run)`. |
| `mvt` (vector tile pyramid) | **PMTiles v3** (Protomaps; single-file tile archive) | DuckDB streams EPSG:4326 FlatGeobuf; **tippecanoe** builds and atomically publishes PMTiles | One PMTiles file per `(project, successful apply generation, layer, revision)` under the durable artifact root, registered as a `serving` file asset: `<layer>.<revision>.pmtiles`, named for a digest of what it is built from (the layer's input generations and the tile plan), so changed inputs are a new file at a new `?r=` URL and no archive's bytes ever change under its immutable URL; `<layer>.revision` names the current one, and the one it replaced is kept for clients still holding the old manifest. A new generation whose layer is unchanged hard-links the archive an earlier generation built instead of running tippecanoe again. The API exposes immutable HTTP byte ranges and MapLibre reads the archive through the Protomaps protocol; no DuckDB query runs per viewport tile. Dynamic DuckDB MVT remains a fail-open fallback when materialization or tippecanoe is unavailable. |
| `geojson` (small vector indicator results, debug / preview) | GeoJSON (RFC 7946) | direct write | For datasets ≤ 10 MB; larger results must use GeoParquet. |
| `csv` (tabular export) | UTF-8 CSV with quoted strings | `pandas.to_csv` | One row per feature; geometry encoded as WKT in a `geometry_wkt` column. |
| `pdf` / `html` / `png` / `svg` (reports) | per [`13_REPORTS.md`](13_REPORTS.md) | report kernel + renderer | **Not built, and no renderer is installed** — the library choice belongs to the PR that implements reports. See [`13_REPORTS.md`](13_REPORTS.md). |

Materialization paths follow the same content-addressed pattern as Standardized:

```text
projects/<project>/data/materializations/<indicator_slug>/<scenario_id-or-baseline>/<run_id>/<filename>
```

Stale materializations (whose result_set has been superseded) are not auto-deleted in v1; cleanup is a manual operator action. v2 adds a retention policy keyed on `superseded_at`.

## Curated loading

Curated loading must be explicit:

- Region inputs produce region features.
- Generated grids produce grid-cell features.
- POI extraction produces POI features.
- Raster zonal stats produce grid layers on the project grid, observations elsewhere.
- Indicator workers produce indicator results.

Loading goes through repository ports only. No loader writes SQL against `curated.*` directly.

## Code version

`ingestion_run.code_version` is computed by a single helper at process start as `<git-sha-short>[-dirty]/<package-version>`, e.g. `a1b2c3d-dirty/0.1.0`. All loaders use the same value so runs are comparable across the project.

## v1 / v2 line (deferred items)

These are recognized but out of scope for v1. The v1 architecture is shaped so they remain *addable* without forklift change.

| Deferred item | v1 posture | v2 note |
|---|---|---|
| Streaming / continuous ingestion (live OSM diffs, sensor feeds) | Batch only. Each apply produces a discrete ingestion run. | Add a streaming loader contract once a real streaming source appears. |
| Cross-project shared raw zone (one OSM/GHS-POP fetch reused across projects) | Raw paths are project-scoped. The Raw location is a property of the source's `storage_uri`, not of the project, so a v2 shared raw zone can switch the prefix without schema change. | Move to a global content-addressed raw zone keyed by `(provider, version, content_sha256)` once cost or cross-project reproducibility justify it. |
| Iceberg / Delta Lake table format | File-on-disk + DuckDB. Partition hints are recorded but not enforced. | Lift Standardized assets to Iceberg/Delta when multi-region or large-team workflows arrive; the file_asset metadata already carries enough lineage. |
| Source data contracts (Whatnot / GoCardless style declarative producer-side contracts) | First-party loaders only; loader-declared expectation suites are sufficient. | Add producer-side contracts when third-party data contributors appear. |
| Per-run cost / resource accounting (bytes downloaded, wall time, peak memory) | Not collected in v1. | Add when ops dashboards justify it; the ingestion_run table can grow the columns additively. |
| Automatic retry policies (per-source backoff, max-attempts, circuit breaker) | Manual re-request only. Idempotency guard prevents storms. | Add with a richer scheduler. |
| STAC catalog publication (expose project assets as a STAC API) | `file_asset.metadata_json` is STAC-aligned (see "Per-asset metadata"). No STAC API endpoint shipped. | Add `pystac` + `stac-fastapi` once a real catalog-consumer integration justifies it; the metadata is already shaped for serialization. |
| OGC API - Features endpoint over `serving` views | Not v1; serving views are read via internal API. | Add when external GIS-tool interoperability is requested. |
| GTFS-Realtime feeds (vehicle positions, real-time delays) | Not v1; static schedules only. | Add a `GtfsRealtimeLoader` behind the same loader contract using `MobilityData/gtfs-realtime-bindings` (Apache-2.0). |
| Materialization retention policy (auto-delete superseded materializations) | Manual cleanup only; superseded materializations remain on disk. | Add a retention column on `file_asset` and a periodic GC task. |

Reviewers may re-open any item by editing this section and the corresponding companion doc.
