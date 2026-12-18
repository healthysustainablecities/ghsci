# Configuration Reference

**Exhaustive reference for every user-facing configuration field in GHSCI v2.**

This document is the source-of-truth for all Pydantic configuration models exposed
to operators, frontends, and YAML/JSON callers. Every field is listed with its
type, default, validators, and a complete explanation. Sourced directly from the
Pydantic v2 models in `src/ghsci/settings/` and `src/ghsci/loaders/builtins/`.

> **All models use `extra="forbid"`.** Unknown keys cause `ValidationError`.
> If a field is not listed here, it is not accepted.

Companion documents:
- [`LOADER_CONFIGURATION.md`](LOADER_CONFIGURATION.md) — recipe-oriented loader cookbook
- [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md) — architecture overview

---

## Table of contents

1. [Configuration layers](#1-configuration-layers)
2. [Layer B: `ProjectConfig` (user intent)](#2-layer-b-projectconfig-user-intent)
   - 2.1 [`ProjectConfig` top-level](#21-projectconfig-top-level)
   - 2.2 [`RegionDefinition` (discriminated union)](#22-regiondefinition-discriminated-union)
   - 2.3 [`CRSReference`](#23-crsreference)
   - 2.4 [`CountryReference`](#24-countryreference)
   - 2.5 [`ProjectDocumentation`](#25-projectdocumentation)
   - 2.8 [`ReportingConfig`](#28-reportingconfig)
3. [`ProjectSources` and `SourceSelection`](#3-projectsources-and-sourceselection)
   - 3.1 [`ProjectSources`](#31-projectsources)
   - 3.2 [`SourceSelection`](#32-sourceselection)
   - 3.3 [`DatasetMetadata`](#33-datasetmetadata)
   - 3.4 [`DateRange`](#34-daterange)
4. [Layer A: `DeploymentConfig` (operator knobs)](#4-layer-a-deploymentconfig-operator-knobs)
   - 4.1 [`DeploymentConfig` top-level](#41-deploymentconfig-top-level)
   - 4.2 [`StorageSettings`](#42-storagesettings)
   - 4.3 [`ExecutorSettings`](#43-executorsettings)
   - 4.4 [`ServerSettings`](#44-serversettings)
   - 4.5 [`CorsSettings`](#45-corssettings)
   - 4.6 [`LineageSettings`](#46-lineagesettings)
   - 4.7 [`GeocodingSettings`](#47-geocodingsettings)
5. [Loader parameter models](#5-loader-parameter-models)
   - 5.1 [`RegionLoaderParams`](#51-regionloaderparams)
   - 5.2 [`RasterGridLoaderParams`](#52-rastergridloaderparams)
   - 5.3 [`NetworkLoaderParams`](#53-networkloaderparams)
   - 5.4 [`OsmLoaderParams`](#54-osmloaderparams)
   - 5.5 [`GtfsLoaderParams`](#55-gtfsloaderparams)
   - 5.6 [Accessibility is now indicators, not a loader](#56-accessibilityloaderparams)
   - 5.7 [`PoiLoaderParams`](#57-poiloaderparams)
   - 5.8 [`SamplePointLoaderParams`](#58-samplepointloaderparams)
   - 5.9 [`OpenSpaceLoaderParams`](#59-openspaceloaderparams)
6. [Indicator parameters](#6-indicator-parameters)
7. [API and pagination configuration](#7-api-and-pagination-configuration)
8. [Environment-variable mapping](#8-environment-variable-mapping)
9. [End-to-end YAML example](#9-end-to-end-yaml-example)

---

## 1. Configuration layers

GHSCI splits configuration into two independent layers, each with one root
Pydantic model:

| Layer | Model | Concern | Source | Mutability |
|---|---|---|---|---|
| **A — Deployment** | `DeploymentConfig` | Operator infrastructure: backend, ports, CORS, lineage, auth | `pydantic-settings` from env vars (prefix `GHSCI_`) or `.env` | Per-deploy |
| **B — Project** | `ProjectConfig` | User intent: region, target year, data sources, indicators | YAML / API POST | Per-project; snapshotted to global DB on apply |

The two never reach into each other. Operators do not set per-project sources via
env vars; users do not change ports via YAML.

> **Pattern (per `04_CONFIGURATION_MANAGEMENT.md`):** Layer A defines the
> machine; Layer B defines the analysis. Layer B is hashed into an
> immutable `project_config_snapshot` row at apply-time so lineage stays
> reproducible even when the user edits the YAML later.

---

## 2. Layer B: `ProjectConfig` (user intent)

`src/ghsci/settings/project_config.py`

### 2.1 `ProjectConfig` top-level

The user-facing project definition. Everything the analyst chooses lives here.

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | `str` (min 1) | required | Human-readable project name shown in UI and reports. |
| `codename` | `str` | required | Lowercase machine slug; validated against `^[a-z][a-z0-9_-]*[a-z0-9]$\|^[a-z]$`. Must start with a letter, contain only `[a-z0-9_-]`, end with letter or digit. Used in file paths (`data/projects/<codename>/project.duckdb`), URL routes (`/projects/<codename>`), and as the partition key in the global DB. **Immutable after first apply.** |
| `description` | `str \| None` | `None` | Optional long-form narrative. Surfaces in reports' methodology section. |
| `methodology` | `Literal["legacy_v0","v1","legacy_v4_16"]` | `"legacy_v0"` | Science version for every derived layer and indicator. `legacy_v4_16` (opt-in for parity, the default from 2026-10-08 to 2026-11-08; in the UI the grid carries it: Settings › Aggregation's Standard grid (`legacy_grid`) writes `legacy_v4_16`, any other grid `legacy_v0`, and `v1` is kept on every grid) reproduces legacy GHSCI (global-indicators 4.16) rule by rule, starting from `legacy_v0` (so far: a destination or intersection on the edge of two grid cells is counted as legacy's SQL counts it, `ST_Intersects` for destinations and `ST_Contains` for intersections, `grid_point_ownership`; the region's population counts border cells whole, `population_border_cells`, and its density is a whole number, `population_density_integer`; the buffer around the study region is drawn with PostGIS's 8 segments per quarter circle instead of 16, `region_buffer_quad_segs`; the street network is built the way legacy built it, a directed OSMnx read folded into one edge per street with dead ends shorter than half the sample-point interval dropped, `network_construction` and `network_dangle_prune_fraction`; a node is an intersection candidate when at least two streets are left at it after that fold and prune, not by the street count OSMnx stored before them, `intersection_candidates`; and the walking sample points are placed as legacy places them, one where several streets meet, `dedup_junctions`, none on a street whose OSM `highway` is exactly `trunk` or `trunk_link`, `origin_excluded_highways`, each one's distances to its two end nodes whole metres, `origin_integer_offsets`, and, where the project keeps sample points out of open space, out of every area of open space legacy builds, public or not, `origin_open_space_surface`; destinations can attach to a street that starts and ends at one node, `snap_to_self_loops`; the distance to the nearest destination is measured as legacy measures it, a 500 m limit on the walk along the network with whole-metre offsets and node distances, `destination_leg_cap_m`; and a destination is made from OSM as legacy's import presents it, nodes and areas only, an area at the centroid of each outer ring in the metric CRS, `destination_osm_model`; an area of open space too: one polygon per outer ring, 192-sided bounding circles, clusters joined within 1 mm, and large meaning over 1.5 ha, `destination_osm_model` and `large_open_space_strict`; a transit stop's headway counted as legacy counts it, `round(window_minutes / departures)` per direction, mode and day with the end of the window excluded, `gtfs_headway_model`; a sample-point access score that is NaN, not 0, for a category no sample point reaches, `absent_category_score`; grid access that is 100 × the mean of the access scores of the cell's sample points, not one routed point per cell, `grid_access_from_sample_points`; a project that chooses no GTFS window is measured over 07:00–19:00, not the 07:00–10:00 AM peak, `gtfs_default_time_window`; and a grid cell with less than a tenth of its planar area inside the study region carries no grid indicator and no weight in a regional figure, `grid_cell_min_inside`; and a regional figure weighs each cell by all its people, not the share inside the region (`population_border_cells`), and counts the people of a cell with no value in its total, `regional_mean_missing_cells`; and a cell's area is the planar one in the grid's CRS, exactly 0.01 km² for a 100 m cell, `cell_area`; and a node, an intersection or a sample point is put in a cell by the cell's exact outline, `cell_bounds`; and the study region's area is the planar one in the project's metric CRS, as legacy measures it, `region_area`; and its intersection count is the sum of the counts of the grid cells that touch it, each whole, `region_intersections`; and its sample-point count is the sum of the counts of the cells the analysis keeps, `region_sample_points`); `legacy_v0` ("GHSCI method", the default; ADR 0021) reproduces the pre-review pipeline apart from ADR 0021's point and share rules, under which every grid value counts toward a boundary by the share of the cell inside it; `v1` enables the reviewed corrections — symmetric charged connectors with a 500 m snap cap, offset unit scaling, small-component retention (`component_min_nodes=20`), edge-intersection AOI truncation, junction dedup, GTFS service-coverage gating (on the coverage of the direction whose headway is reported, over the whole timetable's calendar, and not on a single day, `gtfs_coverage_model`), blank GTFS stop times interpolated (`gtfs_interpolate_stop_times`), extended GTFS route types read as their base mode by a `route_types` filter (`gtfs_extended_route_types`), all-origins grid support (the entrance-first open-space model is built and tested but off in every version). Every version but `legacy_v0` is stamped into result-set `parameters_json`, so changing it mints new result sets and supersedes old ones. Drafts saved before a default moved keep what they ran on: `legacy_v0` (storage migration `global/0003`, Postgres `0018`) or `legacy_v4_16` (`global/0004`, Postgres `0025`). Resolved to per-behavior switches in `ghsci.indicators.methodology`. |
| `region` | `RegionDefinition` | required | Discriminated union — see §2.2. Defines the analysis polygon. |
| `metric_crs` | `CRSReference \| None` | `None` | Operator-declared **projected (metric)** CRS the project measures in (§2.3; Settings › Region › Map projection). Legacy GHSCI's 100 m population grid is built in it (`aggregation.resample_m`), and it is the street network's `target_crs` (graph projection + consolidation tolerances in metres) and the region-buffer CRS — so apply **rejects a geographic CRS** (e.g. EPSG:4326) via `pyproj.CRS(...).is_projected`, naming the study area's UTM zone when the region is in the config (bounds, WKT, GeoJSON). Every loader that projects into it then checks it against the region (`resolve_metric_crs`): metres on both axes, a declared area of use holding the region's centroid, and **true scale** — unless that area of use is regional and holds the whole region (a UTM zone, a national grid, EPSG:5635 for Las Palmas), `pyproj.Proj.get_factors` at the region's corners and centroid must give a meridional and a parallel scale within 0.5 % of 1 and an angular distortion within 0.57°. A world CRS fails that away from the equator — Web Mercator measures London 1.61 and Bergen 2.02 times too long, Equal Earth London 0.889 / 1.125 — and the run is refused (`metric_crs_invalid`) with the region's UTM zone as the CRS to use. `None`: the local UTM zone, picked from the study area. Legacy GHSCI names one per study region (EPSG:5635 for Las Palmas). Areas stay geodesic (`pyproj.Geod` on EPSG:4326), and it is **not** used to interpret source files. |
| `default_source_crs` | `CRSReference \| None` | `None` | Optional fallback CRS for source files that carry no embedded CRS metadata. Explicit source-level CRS wins, and embedded file metadata wins over both. This is not a project CRS. |
| `target_year` | `int` (1900–2100) | required | Temporal scope. Used to: (a) tag indicator runs in lineage, (b) drive the population auto-fetch year (`RasterGridLoader` Mode B). Curated population is the fixed observation key `population_total` (no year suffix). |
| `country` | `CountryReference \| None` | `None` | ISO 3166-1 alpha-2 (§2.4). Reports use this to pull country-level baselines for relative scoring. |
| `sources` | `ProjectSources` | required | Data source bindings — see §3.1. |
| `aggregation` | `AggregationConfig` (discriminated union on `method`) | `CanonicalGridAggregation(method="canonical")` | The project's aggregation support — the analysis lattice every grid-grain result reports on. Default: the canonical grid (Settings › Aggregation › Custom; ADR 0021); legacy GHSCI's 100 m population grid (Standard) is opt-in for parity. Drafts saved before a default moved keep what they ran on: the canonical grid (`global/0003`, Postgres `0018`) or legacy GHSCI's grid (`global/0004`, Postgres `0025`). Variants: `legacy_grid` (`cell_size_m`, default 100: the population raster resampled with GDAL's `sum` onto squares of that size in `metric_crs`, stored as whole people — threaded as `raster_pixels` with `resample_m` and `round_value: true`), `canonical` (Settings › Aggregation › Custom: `active_grid_name` — the `g1` Mollweide resolution ladder, `g1_mollweide_100m` (default) to `g1_mollweide_1000m` in 100 m steps per ADR 0009, listed by `GET /api/v1/catalog/grids`; the system of record), `metric_regular` (fishnet: `grid_size_m`, default 100 m; optional `grid_crs`; shown in the UI only to a project already on it), `raster_pixels` (the population product's own pixel lattice, shown in the UI only to a project already on it; optional `resample_m` is `legacy_grid`'s loader-level form). Threaded to `RasterGridLoaderParams` by the resolver (`method` → `grid_method`). |
| `population` | `PopulationConfig` | `PopulationConfig()` | Population value knobs: `round_value` (plain `raster_pixels` only; `legacy_grid` always stores whole people) + `threshold` (map display filter, never threaded to the loader). The dataset itself is `sources.population`; the lattice is `aggregation`. |
| `street_network` | `StreetNetworkConfig` | `StreetNetworkConfig()` | How the routable street network is built from OSM (travel-mode profile, origin model, topology, construction backend) — see §2.6. Replaces the former `sources.network_overrides`. |
| `sample_points` | `SamplePointsConfig` | `SamplePointsConfig()` | Origin sampling along the network (§2.7). Replaces `sources.sample_points_overrides`. |
| `indicators` | `IndicatorSettings` | `IndicatorSettings()` | Per-indicator method/parameter configuration: `overrides` (per-slug param overrides — routing radius, density buffer, sample-point snap, access-score thresholds) + `disabled` (variant selection) — see §6. |
| `poi` | `PoiConfig` | `PoiConfig()` | Per-project POI (destination) taxonomy overlays (§2.7). Replaces `sources.poi_overrides`. |
| `green_space` | `GreenSpaceConfig` | `GreenSpaceConfig()` | Green space from Sentinel-2 imagery (ADR 0019; Settings › Green space), measured for every project: `method`, who builds the year's NDVI layer (`ndvi_year`): `legacy_ee`, the default, "Legacy (Earth Engine)", legacy's expression with its `QA60` cloud mask, which reads the unbuffered region on a 50 m grid in `metric_crs`; `legacy_ee_scl`, "Legacy, better cloud mask (Earth Engine)", the same with the scene classification as the mask; or `reviewed`, "Open data (no Google)" (ADR 0023; the two Earth Engine choices need the server's credential, `deployment.earth_engine`, §4.10b), `year` (empty: the target year, or the year before while it has not ended), `ndvi_threshold` (0.2) and `max_scene_cloud_pct` (90). |
| `custom_areas` | `CustomAreasConfig \| None` | `None` | One uploaded file of polygons reported area by area (ADR 0020; Settings › Aggregation, Results by): `path`, `original_filename` (display only), `name_column` (empty: areas are numbered), `report_by_areas` (false: the file's `custom_area` indicators are computed but the results and the report stay by grid; true: the Analysis page opens on the areas and the report's maps colour each area), `layer` (empty: the file's only layer; a file with several needs one named), `where` (a filter on the file's rows, e.g. `kind == 'district'`; empty: every row) and `source_crs` (the coordinate system of a file that states none; empty: `default_source_crs`, then EPSG:4326). Set, `CustomAreasLoader` runs and the `custom_area` indicators are scheduled. The file needs polygons that cover the study region; the Aggregation page previews them with the options the run reads them with. |
| `urban_heat` | `UrbanHeatConfig` | `UrbanHeatConfig()` | The urban heat vulnerability index (ADR 0019; Settings › Urban heat), measured for every project with legacy's method (ADR 0025): `method` (`legacy_ee`, the default, "Legacy method on Earth Engine", which needs the server's credential, `deployment.earth_engine`; or `legacy_open`, "Legacy method on open data") and `year` (empty: the latest hot season that has ended, up to the target year; `heat_season` finds it and keeps it until the sources are checked for updates). `HeatSeasonLoader` decides the season, its year and the metric CRS (the project's, else the region's UTM zone); the two composites and `UrbanHeatLoader` read all three from it. They run for every project and the heat indicators are scheduled; without a deployment's GRDI copy, those that need SHDI and IMR are not. |
| `documentation` | `ProjectDocumentation` | `ProjectDocumentation()` | Author and contact info — see §2.5. |
| `reporting` | `ReportingConfig` | `ReportingConfig()` | Which reports to render, in which languages, and the project's own report text — see §2.8. Never part of the analysis fingerprints. |

**Validators:**
- `codename`: regex enforcement (`project_config.py:96-104`).

### 2.2 `RegionDefinition` (discriminated union)

`src/ghsci/settings/region.py`

Three concrete variants discriminated by `kind`. Pick exactly one per project.

#### `RegionFromBounds` (`kind="bounds"`)

Define the analysis area by a bounding box.

| Field | Type | Default | Description |
|---|---|---|---|
| `kind` | `Literal["bounds"]` | `"bounds"` | Discriminator. |
| `bbox` | `tuple[float, float, float, float]` | required | `(lon_min, lat_min, lon_max, lat_max)` in **EPSG:4326**. Validator enforces `lon_min < lon_max and lat_min < lat_max`. |

A bounds region is always EPSG:4326 (the v1 geometry invariant) — there is no `crs` field. For a region in another CRS, use `RegionFromFile`, which auto-reprojects.

**When to use:** quick exploratory projects, synthetic regions, test fixtures.

#### `RegionFromFile` (`kind="file"`)

Define the analysis area by a polygon read from disk.

| Field | Type | Default | Description |
|---|---|---|---|
| `kind` | `Literal["file"]` | `"file"` | Discriminator. |
| `path` | `Path` | required | File path to a vector dataset readable by `geopandas.read_file`. In production uploads mode (`DeploymentConfig.storage.uploads_dir` set), region files must be single-file vector formats (`.gpkg`, `.geojson`, `.json`, `.fgb`); convert Shapefile sidecar datasets to GeoPackage before upload. |
| `layer` | `str \| None` | `None` | Layer name (required for multi-layer formats: GeoPackage, FileGDB). |
| `where` | `str \| None` | `None` | Pandas-style query filter (e.g. `"name == 'Las Palmas de Gran Canaria'"`). Applied after read. |
| `source_crs` | `str \| None` | `None` | CRS used only when the file has no embedded CRS metadata. Explicit file metadata wins; if omitted, `ProjectConfig.default_source_crs` may fill it before the EPSG:4326 fallback. |

To reproduce legacy v0's `urban_intersection: true` (clip the region to a GHS-UCDB urban centre), point `kind="file"` at the urban-centre polygon with a `where` filter — the urban polygon IS the region. There is no separate clip step.

**When to use:** production projects with administrative or study-area polygons.

#### `RegionFromPlace` (`kind="place"`)

Geocoded place-name query. ROI utilities may resolve exploratory unpinned
queries, but project apply requires an explicit `osm_type` + `osm_id` pin so
the production boundary is reproducible.

| Field | Type | Default | Description |
|---|---|---|---|
| `kind` | `Literal["place"]` | `"place"` | Discriminator. |
| `query` | `str` | required | Place-name string for geocoder. |
| `country_code` | `str \| None` | `None` | Optional ISO 3166-1 alpha-2 search bias. |
| `which_result` | `int \| None` | `None` | Optional exploration disambiguator. Not sufficient for project apply reproducibility. |
| `osm_type` | `Literal["node","way","relation"] \| None` | `None` | OSM object type. Required with `osm_id` for project apply. |
| `osm_id` | `int \| None` | `None` | OSM object id. Required with `osm_type` for project apply. |

### 2.3 `CRSReference`

`src/ghsci/settings/project_config.py:24-36`

| Field | Type | Default | Description |
|---|---|---|---|
| `id` | `str` | required | Authority code, e.g. `"EPSG:5635"`. Validator enforces `"AUTHORITY:CODE"` format with non-empty code. |

### 2.4 `CountryReference`

`src/ghsci/settings/project_config.py:39-51`

| Field | Type | Default | Description |
|---|---|---|---|
| `code` | `str` (length 2) | required | ISO 3166-1 alpha-2 country code. Validator enforces uppercase alpha (e.g. `"ES"`, `"AU"`, `"BR"`). |

### 2.5 `ProjectDocumentation`

`src/ghsci/settings/project_config.py:54-61`

Author/contact metadata for reports.

| Field | Type | Default | Description |
|---|---|---|---|
| `authors` | `list[str]` | `[]` | The project's authors; the report cites them. |
| `contact_name` | `str \| None` | `None` | Primary contact full name. |
| `contact_email` | `EmailStr \| None` | `None` | Primary contact email (Pydantic `EmailStr` validation). |
| `contact_position` | `str \| None` | `None` | Job title or institutional position. |
| `project_url` | `AnyUrl \| None` | `None` | Project / organisation website URL. |

### 2.6 `StreetNetworkConfig`

`src/ghsci/settings/street_network.py`

How the routable street network is built from OSM. A typed, first-class section
(`extra="forbid"`) — these are settings *in* the process, not "overrides".
Omitting it = published GHSCI pedestrian defaults. The resolver maps
this into `NetworkLoaderParams` (§5.3), supplying identity + `target_crs` itself.

| Field | Type | Default | Description |
|---|---|---|---|
| `profile` | `Literal["ghsci_pedestrian","walking","cycling","driving"]` | `"ghsci_pedestrian"` | Versioned travel-mode profile used to select OSM ways and set directionality. Changing it invalidates prepared data and downstream results. |
| `pedestrian_sample_model` | `Literal["network","grid"]` | `"network"` | Spatial support for pedestrian walkability metrics. Generic accessibility always derives origins from all analysis-grid cells. |
| `simplify` | `bool` | `True` | Run `osmnx.simplify_graph` (collapse degree-2 chain nodes into edge geometry) — the standard routable graph. `False` for raw shape-vertex topology. |
| `builder_backend` | `Literal["legacy_osmnx_xml","columnar_v1"]` | `"columnar_v1"` | Construction backend. The certified graph-free builder is the default; legacy remains an explicit rollback. `methodology: legacy_v4_16` builds legacy GHSCI's folded network, which only the legacy (OSMnx) builder can do, and uses it whatever is set here. |
| `fallback_to_legacy_on_compatibility_error` | `bool` | `False` | If explicitly enabled, retry legacy only when the columnar runtime/dependency is unavailable. Scientific, source, projection, and resource failures never fall back. |
| `retain_all` | `bool` | `False` | `False` keeps only the largest weakly-connected component; `True` keeps every island. |
| `connection_threshold` | `PositiveInt \| None` | `None` | Drop weakly-connected components below this node count. |

Under `methodology: v1` the resolver additionally sets the loader-side shape
policies from the version, not from this section: every weakly-connected
component with at least 20 nodes is retained at the final stage (in place of
the second largest-only pass; `connection_threshold` still applies afterwards),
AOI truncation keeps edges whose geometry intersects the region with their
outside endpoints as boundary nodes, and coincident junction sample points are
deduplicated. `legacy_v0` keeps the documented behaviour above bit-for-bit.

Under `methodology: legacy_v4_16` the resolver asks for the network legacy GHSCI
builds (`legacy_fold`, §5.3): a directed OSMnx read folded into one edge per street,
with dead ends shorter than half the sample-point interval dropped. It uses the OSMnx
builder whatever `builder_backend` says. Legacy's own network is the fold with the
default street network settings; the fold takes the project's `profile`, `simplify` and
`connection_threshold` too, so a project that changes them computes a different network.

The concrete mode-specific edge rules live in the declarative profile registry
`ghsci.loaders.builtins.network_profiles.NETWORK_PROFILES`. Network construction
always consumes OsmLoader's prepared PBF. Both builders preserve the certified
OSMnx scientific operation order and publish the same `network_v1` contract.

### 2.7 Accessibility-pipeline sections

`src/ghsci/settings/accessibility.py`

Three typed top-level sections configure the OSM-derived accessibility pipeline:
`sample_points` and `poi` (below) plus `street_network` (§2.6). They replace the
former `ProjectSources.*_overrides` dicts (same defaults, now validated). Each
holds **only operator-facing** knobs; resolver-owned identity (`feature_type_id`,
`region_record_ref`, CRS pins, `target_year`, internal sample model) is wired by the
resolver and structurally absent from these models (`extra="forbid"`).

The accessibility *indicator* knobs (routing radius `accessibility_distance_m`,
density buffer `density_buffer_m`,
`intersection_count_tolerance_m`, `sample_point_snap`, access-score thresholds)
are **not** here — they are per-indicator and live under
`project_config.indicators.overrides[<slug>]` (§6), validated against each
indicator's parameter schema.

**`sample_points: SamplePointsConfig`** — origin sampling (only when
`street_network.pedestrian_sample_model="network"`).

| Field | Type | Default | Description |
|---|---|---|---|
| `interval_m` | `PositiveFloat` | `30.0` | Spacing between sample points along each edge (m). Legacy = 30. |
| `clip_to_grid_cells` | `bool` | `False` | Drop sample points outside every grid cell — pair with `region.buffer_m` to keep origins inside the analysis area. |

**`poi: PoiConfig`** — per-project redefinition of which OSM features are
destinations (overlay files fingerprinted → re-apply re-derives on change).

| Field | Type | Default | Description |
|---|---|---|---|
| `who_destinations_path` | `str \| None` | `None` | Replace the packaged WHO base taxonomy outright. |
| `layer2_overlay_path` | `str \| None` | `None` | Additive destination-category overlay (id-keyed merge, `MatchExpression` grammar). |
| `id_presets_dir` | `str \| None` | `None` | Vendored iD-tagging-schema presets for `select_preset` rules. |

> **Open space has no per-project config section.** `OpenSpaceLoader` uses a
> fixed legacy GHSCI v0 definition (`loaders/builtins/_open_space_def.py`); it
> takes only the resolver-wired `metric_crs` (from `ProjectConfig.metric_crs`).
> To change the definition, edit `_open_space_def.py` — the change is
> fingerprinted, so a re-apply re-derives open space.

---

### 2.8 `ReportingConfig`

`src/ghsci/settings/reporting.py`

The project's reports and the text only the project can supply. It mirrors the
`reporting:` block of a legacy GHSCI region configuration; the report phrases
come from the shipped catalogue (`ghsci.i18n`). Editing it re-renders reports
and never makes the analysis stale.

| Field | Type | Default | Description |
|---|---|---|---|
| `templates` | `list["spatial"]` | `["spatial"]` | Reports to render. `spatial` = legacy GHSCI's 12-page spatial indicators report; `[]` renders none. |
| `languages` | `dict[str, ReportLanguage]` | `{"en": {}}` | Languages to render, keyed by tag (one of `ghsci.i18n.SHIPPED`), each with the project's text in it. |
| `publication_ready` | `bool` | `False` | Until true, every page is marked "DRAFT ONLY". |
| `example` | `bool` | `False` | Cites the report as an example. |
| `doi` | `str \| None` | `None` | The report's DOI; default: the report series' DOI. |
| `cover_image`, `introduction_image` | `ReportImage \| None` | `None` | Photographs (`path` from a `report_image` upload, `credit`, `description` = alternative text). |
| `boundary_citation` | `str` | `""` | Citation of the study-region boundary when no boundary layers are given. |
| `boundary_layers` | `dict["administrative" \| "urban", BoundaryLayer]` | `{}` | Boundaries drawn on the study-region map for context (`path`, `where`, `source` for the legend, `citation`). `where` is the region file's filter (e.g. `"name == 'Las Palmas'"`), evaluated as a region file's is, after read; it is never handed to GDAL as SQL, nor to pandas' `query`. It is refused as a region file's is, and the report then fails with the reason: outside the grammar (before the file is read), a part that is not a true/false condition (a bare number or text column, or one as an operand of `and`/`or`/`not`), `x in [col]` with one column (write `x == col`), a column the file does not have, or a filter that matches no feature. A missing value matches no comparison but `!=`. A filter in GDAL's comparison grammar (`=`, `<>`, `AND`, `OR`, `NOT`, `IN`, `'…'` strings), as legacy configs wrote them for `ogr2ogr -where`, is respelled into it; anything else in GDAL's grammar is refused. |

`ReportLanguage` fields, all optional (a missing one falls back to the catalogue's
wording for that language): `name`, `country`, `summary_spatial`, `city_context`,
`demographics_and_health_equity`, `environmental_disaster_context`,
`additional_context`.

## 3. `ProjectSources` and `SourceSelection`

### 3.1 `ProjectSources`

`src/ghsci/settings/sources.py:60-141`

Container for all data sources a project consumes. Slots are typed by role
(population, OSM, GTFS, etc.). `ProjectSources` now carries **only source
selections** — loader processing knobs live in typed top-level sections (§2.6,
§2.7), not in dict overrides.

| Field | Type | Default | Description |
|---|---|---|---|
| `population` | `SourceSelection` | required | Population raster source. Drives `RasterGridLoader`. Typically GHS-POP, WorldPop, or a national gridded census product. |
| `osm` | `SourceSelection` | required | OpenStreetMap source. **Mandatory** (no default) — nearly every indicator needs a pedestrian network, POIs, or something derived from them, so there is no population-only product mode; a config omitting `osm` is rejected at `ProjectConfig` construction. |
| `gtfs` | `list[SourceSelection]` | `[]` | Zero or more GTFS feeds. When non-empty, `GtfsLoader` runs and PT-related indicators activate. |
| `custom_data` | `list[SourceSelection]` | `[]` | Reserved for custom user-provided datasets (M11+). Accepted in drafts/saved configs, but **apply rejects a non-empty list** (`UnresolvableConfigError`) until a loader is wired — never silently ignored. |

> **Breaking change (fast-follow):** the former `sample_points_overrides` /
> `accessibility_overrides` / `poi_overrides` / `open_space_overrides` dicts on
> `ProjectSources` are **removed**. Their knobs are now typed sections —
> `sample_points`, `poi` (§2.7) — exactly like `street_network` (§2.6) replaced
> `network_overrides`. (Open space has no config section — its definition is
> fixed in code. The former `accessibility_overrides` knobs are now per-indicator
> overrides under `project_config.indicators`, §6 — accessibility is an indicator,
> not a loader.) A stale config carrying
> the old keys is rejected by `extra="forbid"`. These loaders derive from
> upstream loader output (not external data), so they were never full
> `SourceSelection` rows; the typed sections give them validation,
> attribute-docstring schema, and form generation without synthetic source rows.

### 3.2 `SourceSelection`

`src/ghsci/settings/sources.py:26-55`

Uniform shape for every populated source slot.

| Field | Type | Default | Description |
|---|---|---|---|
| `loader` | `str` | required | Loader name (e.g. `"RasterGridLoader"`, `"GtfsLoader"`). Must match a registered `@source_loader`. |
| `preset` | `str \| None` | `None` | Catalog dataset preset ID (e.g. `"ghs_pop_2023a"`, `"worldpop_r2025a"`, `"ghsl_ghs_pop_r2023a"`). When set, `params` and `metadata` are pre-filled from the preset and may be overridden field-by-field. When `None`, this is a **custom** selection. |
| `params` | `dict[str, Any]` | `{}` | Loader-specific parameters. Validated by the loader's `*LoaderParams` model at apply time. |
| `metadata` | `DatasetMetadata \| None` | `None` | Citation, attribution, licence — see §3.3. **Required** for custom sources (no preset). |

**Validator (`_custom_requires_metadata`):** when `preset is None`, `metadata` must
be present AND have non-empty `title`, `attribution`, `license`, and at least one
`citations` entry. Anonymous custom uploads are rejected at validation time.

### 3.3 `DatasetMetadata`

`src/ghsci/settings/metadata.py:49-77`

DCAT-aligned dataset metadata.

| Field | Type | Default | Description |
|---|---|---|---|
| `title` | `str \| None` | `None` | Dataset name. **Required** for custom sources. |
| `short_name` | `str \| None` | `None` | Abbreviated name for UI. |
| `citations` | `list[str]` | `[]` | Bibliographic citations. **Required non-empty** for custom sources. |
| `attribution` | `str \| None` | `None` | Data provider / copyright string. **Required** for custom sources. |
| `license` | `str \| None` | `None` | License identifier or text. **Required** for custom sources. |
| `methodology_url` | `HttpUrl \| None` | `None` | URL to methodology documentation. |
| `coverage_temporal` | `DateRange \| None` | `None` | Temporal extent. |
| `coverage_spatial` | `str \| None` | `None` | Free-text spatial coverage description. |
| `upstream_version` | `str \| None` | `None` | Upstream dataset version string. |
| `retrieved_at` | `datetime \| None` | `None` | When the data was fetched. |
| `source_url` | `HttpUrl \| None` | `None` | Canonical URL of upstream dataset. |
| `update_frequency` | `UpdateFrequency \| None` | `None` | DCAT `accrualPeriodicity`: `"continuous"`, `"daily"`, `"weekly"`, `"monthly"`, `"annual"`, `"irregular"`, `"static"`. |
| `notes` | `str \| None` | `None` | Operator notes. |

### 3.4 `DateRange`

`src/ghsci/settings/metadata.py:27-46`

| Field | Type | Default | Description |
|---|---|---|---|
| `from_` (alias `"from"`) | `date` | required | Start date. |
| `to` | `date` | required | End date. Validator enforces `to >= from_`. |

---

## 4. Layer A: `DeploymentConfig` (operator knobs)

`src/ghsci/settings/deployment.py`

Operator-level deployment configuration. Driven by `pydantic-settings`:
environment variables prefixed `GHSCI_` with `__` for nested keys.

> Example: `GHSCI_STORAGE__DATA_DIR=/var/lib/ghsci` sets
> `DeploymentConfig.storage.data_dir`.

> **A misspelled section name does not warn — it does nothing.** `extra="forbid"`
> rejects an unknown *field* inside a known section (startup fails, which is what
> you want), but an unknown top-level section is silently ignored. So
> `GHSCI_LOG__LEVEL` — a plausible-looking guess at §4.8, whose section is
> `logging` — sets nothing at all and reports no error. Take the section names
> below literally.

### 4.1 `DeploymentConfig` top-level

| Field | Type | Default | Description |
|---|---|---|---|
| `storage` | `StorageSettings` | `StorageSettings()` | Backend choice, data directories, uploads sandbox. §4.2 |
| `executor` | `ExecutorSettings` | `ExecutorSettings()` | Worker concurrency, run timeout, subprocess isolation, admission barrier. §4.3 |
| `server` | `ServerSettings` | `ServerSettings()` | Timeouts, body size, DB-gate admission, docs toggle, frontend mount. §4.4 |
| `cors` | `CorsSettings` | `CorsSettings()` | CORS allowed origins, credentials. §4.5 |
| `lineage` | `LineageSettings` | `LineageSettings()` | OpenLineage emission. §4.6 |
| `logging` | `LoggingSettings` | `LoggingSettings()` | Log format and level. §4.7 |
| `geocoding` | `GeocodingSettings` | `GeocodingSettings()` | Nominatim client for `region.kind="place"`. §4.8 |
| `cache` | `CacheSettings` | `CacheSettings()` | Server-side caching (cachelib; `file`/`memory`) — global kill-switch + per-namespace policy. `dir` derives from `storage.data_dir` unless set. §4.9, and see `CACHING.md`. |
| `gtfs` | `GtfsSettings` | `GtfsSettings()` | Public-transport (GTFS) service-fetch keys. §4.10 |
| `earth_engine` | `EarthEngineSettings` | `EarthEngineSettings()` | The Google Earth Engine credential of the green index's two Earth Engine methods. §4.10b |
| `spatial_serving` | `SpatialServingSettings` | `SpatialServingSettings()` | Build-once PMTiles materialization and analytics snapshots. §4.11 |
| `reporting` | `ReportingSettings` | `ReportingSettings()` | The PDF reports' map imagery. §4.12 |
| `privacy` | `PrivacySettings` | `PrivacySettings()` | What the privacy notice says about whoever runs this deployment. §4.12b |

### 4.2 `StorageSettings`

| Field | Type | Default | Description |
|---|---|---|---|
| `backend` | `Literal["duckdb"]` | `"duckdb"` | Backend type. Only DuckDB supported in v1; PostgreSQL/PostGIS is a forward constraint via the repository ports. |
| `data_dir` | `Path` | `Path("data")` | Root data directory. |
| `global_db_path` | `Path` | `Path("data/global.duckdb")` | Path to the global DuckDB (layers manifest only; projects live in the control plane's `global.sqlite`, ADR 0026). Derived as `data_dir/global.duckdb` unless set explicitly. |
| `project_db_dir` | `Path` | `Path("data/projects")` | Directory holding per-project DuckDB files. Derived as `data_dir/projects` unless set explicitly. |
| `reference_dir` | `Path` | `Path("/opt/ghsci/reference")` | Files an operator keeps by hand, because a run cannot fetch them: GRDI, in `grdi/` ([`DEPLOY.md`](../DEPLOY.md)). Outside `data_dir`, so no reset takes them. |
| `uploads_dir` | `Path \| None` | `None` | **Sandbox root** for client-supplied file paths (population, OSM, and file-based regions). When set, the resolver rejects paths outside this root, symlinks leaving the root, and files exceeding `uploads_max_size_bytes`. File-based regions additionally accept only single-file vector formats (`.gpkg`, `.geojson`, `.json`, `.fgb`) in uploads mode. When `None`, no restriction — full filesystem access. **Production deployments MUST set this** unless `allow_unrestricted_uploads=True`. |
| `uploads_max_size_bytes` | `int` | `1_073_741_824` (1 GiB) | Per-file size cap when `uploads_dir` is set. |
| `uploads_quota_bytes` | `int \| None` | `21_474_836_480` (20 GiB) | The most one account's uploads may hold together; `None` for no limit. In `disabled` auth mode the deployment is the one account. An upload that would pass it is refused as it arrives (`413 upload_quota_exceeded`). Nothing deletes an upload yet, so an account at its quota stays there until this is raised or files are removed by hand. |
| `uploads_reserve_bytes` | `int` | `5_368_709_120` (5 GiB) | Free space an upload must leave on the uploads volume, which the projects, caches and identity database usually share. An upload that would take it is refused as it arrives (`507 upload_storage_full`). |
| `uploads_per_hour` | `int >= 1` | `60` | Uploads one account (one address in `disabled` mode) may start per hour; the next gets `429` with `Retry-After`. Process-local. |
| `allow_unrestricted_uploads` | `bool` | `False` | Explicit operator opt-in to "no source-path sandbox". The factory `create_app_from_deployment` refuses to start unless either `uploads_dir` is set or this is `True`. Dev-only. |
| `geometry_shredding_min_rows` | `int` | `-1` | DuckDB's `geometry_minimum_shredding_size` — the row-group size at which GEOMETRY shredding starts. `-1` disables it (DuckDB's documented "off"), `30000` is DuckDB's own default, `0` always shreds. Off because shredding is the suspected trigger for the 1.5.3 fatal that invalidates a project DB mid-apply. Belt-and-braces today: shredding is only written when `storage_compatibility_version` is ≥ v1.5.0 and GHSCI never raises it from the v0.10.2 default. |

### 4.3 `ExecutorSettings`

| Field | Type | Default | Description |
|---|---|---|---|
| `cpu_workers` | `int` | `max(1, (os.cpu_count() or 2) - 1)` | Worker thread count. |
| `max_concurrent_applies` | `int >= 1` | `3` | Operator ceiling on simultaneous apply subprocesses. RAM-derived capacity may reduce this; excess phases remain queued. |
| `indicator_workers` | `int` | `1` | Max indicator kernels computed concurrently within one indicator run. Sequential is the measured optimum **on the embedded DuckDB edition**, whose process-wide write lock dominates. A server backend has no such lock: London measures 1.24x at 4 workers (n=4, identical digests, `db_wait` 0.11 s -> 2.74 s, RSS +7.3%), and 8 is worse than 4 because the single-flight shared artifacts are the floor. Default stays 1 for the embedded edition; set 4 per deployment. |
| `run_timeout_s` | `int` | `7200` | Wall-clock ceiling on one data-preparation subprocess; `0` disables. Two hours is a crude outer bound, not an expected duration — a full chain is ~15 min on a city-sized region, and a slow-but-progressing large region must not be killed for being slow. Without it, a loader wedged on a socket with no read deadline hangs its run forever. |
| `statement_timeout_s` | `int >= 0` | `1800` | Server-side ceiling on one SQL statement inside an apply worker; `0` disables. Without it a single runaway statement holds its run until the two-hour run ceiling (a London re-run spent 98 min in one query, 2026-10-01). Production's slowest statement that day was 23 s, so 30 min leaves metro-scale writes ample room. The API pool keeps `storage.pool.statement_timeout_s`. |
| `worker_memory_limit_bytes` | `int >= 0` | `25769803776` | Hard 24 GiB RSS ceiling for the complete apply process tree. Exceeding it terminates the process group and records the measured/allowed bytes. Deliberately loose — it bounds a runaway process rather than certifying that a city fits. `0` disables enforcement. |
| `host_memory_reserve_bytes` | `int >= 0` | `2147483648` | RAM withheld for the API, readers, and OS. Effective apply capacity is `min(max_concurrent_applies, floor((installed RAM - reserve) / worker limit))`. |
| `worker_scratch_limit_bytes` | `int >= 0` | `42949672960` | Hard 40 GiB ceiling on allocated scratch growth during one worker. Sparse logical bytes do not count; symlinks are not followed. Free space also derives a stricter live worker-slot limit, so a worker is not admitted when its full allowance cannot fit. `0` disables both enforcement and disk-derived admission. |
| `resource_poll_interval_s` | `float` (0.25–60) | `2.0` | Parent-side memory and scratch sampling interval. |
| `network_backend_rollout_mode` | `configured \| legacy_osmnx_xml \| columnar_v1` | `configured` | Execution-time deployment override. `configured` respects project intent; the named modes force the box (the emergency rollback). |
| `legacy_fold_engine` | `auto \| oracle` | `oracle` | Builder of the street network of a project whose methodology folds it the legacy way (`legacy_v4_16`). `auto` builds it on arrays and hands OSMnx the networks the arrays cannot promise an equal result for; `oracle` builds it with OSMnx and networkx. Changing it is the way back to OSMnx and touches no other project; a project whose `street_network.builder_backend` is `legacy_osmnx_xml` gets OSMnx either way. |
| `reconcile_orphaned_at_startup` | `bool` | `True` | Run orphan reconciliation pass during app construction. **Set `False`** for multi-worker uvicorn deployments to avoid split-brain. |
| `apply_in_subprocess` | `bool` | `True` | Run each apply in a separate OS process rather than a thread in the API process. The apply loads a heavy native stack (DuckDB-spatial, GDAL, GEOS, PROJ, osmium/OSMnx, rasterio, Arrow); in-process alongside concurrent reads it caused native heap corruption that crashed the server. The worker owns the project DB exclusively for the run (DuckDB is single-writer per file), so Explore for that project is briefly unavailable. `False` is for tests that stub the loader chain in-process. |
| `admission_marker_path` | `Path \| None` | `None` | Deploy-time drain barrier. While this file exists the API refuses **new** mutating work with `503` while existing leases drain to zero; reads are unaffected. Unset (default) the barrier is inert. Production sets `/opt/ghsci/.apply-blocked` — deliberately **outside** `data_dir`, so a factory reset cannot clear it. Assumes single-worker uvicorn (the lease count lives in one process's memory). See `docs/DEPLOY.md`. |

### 4.4 `ServerSettings`

| Field | Type | Default | Description |
|---|---|---|---|
| `body_size_limit_mb` | `int` | `10` | Request body size cap for every route but file uploads, which stream to disk under their profile's limit (`POST /api/v1/uploads` is exempt). Keep it at 10: raising it lets any JSON route buffer that much in memory. nginx's `client_max_body_size` matches it at server scope. |
| `db_max_pending_requests` | `int` | `16` | Max DB requests admitted and queued at the execution gate; excess gets `503` immediately rather than queueing. |
| `db_admission_timeout_s` | `float` | `2.0` | Bounded wait for an execution slot; exceeded before starting ⇒ `503`. |
| `db_max_concurrent_execution` | `int` | `8` | Worker threads the gate runs DB callables in. A resource cap, not the DuckDB serializer (that is a per-statement global lock). `>1` so one slow handler cannot hold the only slot and starve concurrent requests into `503`s. Must be ≤ `db_max_pending_requests`. |
| `enable_docs` | `bool` | `True` | Serve `/docs`, `/redoc` and the Swagger OAuth2 redirect. **Set `False` on any reachable host:** Swagger's "Try it out" issues real mutating requests from the visitor's browser and v1 ships no authentication, making it a control panel rather than a reference page. `/openapi.json` is unaffected. |
| `frontend_dir` | `Path \| None` | `None` | Directory holding the built SPA (`adapter-static` output — a flat tree with `index.html` at its root). Unset means no frontend is mounted, which is how every test and any API-only deployment runs. |
| `serve_frontend` | `bool` | `False` | Assertion that the frontend really is being served: when `True`, a missing or unreadable `frontend_dir` is a **startup failure** instead of a healthy API with no UI behind it — a difference no health check can otherwise detect. |

### 4.5 `CorsSettings`

| Field | Type | Default | Description |
|---|---|---|---|
| `allow_origins` | `list[str]` | `[]` (empty) | Allowed CORS origins. Empty by default because FastAPI serves the SPA itself, so the browser is same-origin and needs no grant at all. The previous `["*"]` default let any web origin call the mutating API in every deployment that never set this. **Not a CSRF control** — CORS governs what another origin's JavaScript may *read* from a response, not whether the request was made. Set only for a genuinely split-origin deployment. |
| `allow_credentials` | `bool` | `False` | Whether to allow credentials in cross-origin requests. |
| `max_age_s` | `int` | `86400` | CORS preflight cache max-age (24 h). |

### 4.6 `LineageSettings`

| Field | Type | Default | Description |
|---|---|---|---|
| `transport` | `Literal["file", "http"]` | `"file"` | Where OpenLineage events go. |
| `file_path` | `Path \| None` | `<storage.data_dir>/logs/openlineage` | Lineage log path for file transport. It follows `storage.data_dir` unless explicitly configured, so relocating the application data tree also relocates lineage output. |

### 4.7 `LoggingSettings`

Section name is `logging` — env vars are `GHSCI_LOGGING__*`. See `ghsci.observability`.

| Field | Type | Default | Description |
|---|---|---|---|
| `format` | `Literal["json", "text"]` | `"json"` | `json` emits one structured object per record with correlation ids inline (request / trace / run / project / task / worker_pid) for log aggregation. `text` is the human-readable dev format. |
| `level` | `Literal["DEBUG","INFO","WARNING","ERROR","CRITICAL"]` | `"INFO"` | Root log level. |

### 4.8 `GeocodingSettings`

Nominatim client for `RegionLoader`'s `kind="place"` mode. Defaults keep an
out-of-the-box deployment compliant with Nominatim's usage policy.

| Field | Type | Default | Description |
|---|---|---|---|
| `provider` | `Literal["nominatim"]` | `"nominatim"` | Geocoding backend. |
| `endpoint` | `str` | `"https://nominatim.openstreetmap.org"` | Nominatim base URL (override for a self-hosted instance). |
| `user_agent` | `str` | `"ghsci/2 (+…)"` | Descriptive UA (ToS requires non-empty; add a contact for production). |
| `timeout_s` | `int` | `30` | Per-request timeout. |
| `max_results` | `int` | `10` | Max candidate results. |
| `min_interval_s` | `float` | `1.0` | Min seconds between requests (public-endpoint cap is 1 req/s). |
| `max_retries` | `int` | `3` | Retries with backoff on 429 / 503 / 5xx. |

### 4.9 `CacheSettings`

Server-side caching, backed by `cachelib` — no Redis in v1 — except `map_tiles`,
whose `file` backend is one SQLite database. The cache is an optimization and
fails open: a fault degrades to the source. See `CACHING.md`.

| Field | Type | Default | Description |
|---|---|---|---|
| `enabled` | `bool` | `True` | Global kill-switch; `False` disables all caching (debugging). |
| `dir` | `Path` | `<data_dir>/cache` | Root for `file` backends. **Derived from `storage.data_dir`** unless set explicitly. Must be persistent (not `/tmp`), but is disposable. |
| `loader_max_bytes` | `int` | `21474836480` (20 GiB) | Startup and periodic physical-byte LRU budget for catalog-managed shared loader payloads such as OSM PBF extracts. Minimum 512 MiB. Does not evict per-project derived artifacts, nor a payload a project pin names (`cache_retained_artifacts`), so the cache can stay above it while pins hold more. |
| `geocoding` | `CacheNamespacePolicy` | `file`, 7 days | Persisted to disk so a restart serves a previously-resolved boundary without re-hitting Nominatim — whose usage policy *requires* result caching. |
| `region_preview` | `CacheNamespacePolicy` | `file`, 30 days | Region preview geometry. |
| `gtfs_check` | `CacheNamespacePolicy` | `file`, 6 hours, `threshold=4096` | One GTFS feed's facts for one study area (stops inside it, dates, modes), from `GET /projects/{id}/gtfs/feeds/…`, a feed's trips per date, from `GET /projects/{id}/gtfs/days`, and an added feed's full check. The catalogue's hosted copies refresh about daily. |
| `map_tiles` | `MapTileCachePolicy` | `file`, 7 days, `threshold=1024`, `max_bytes=536870912` (512 MiB) | Version-keyed baseline MVT responses, one per tile and result set; one build generation is immutable for seven days. **`file` here is a SQLite database**, `cache.dir/map_tiles/tiles.sqlite`, not cachelib's file per entry: `threshold` is its tile cap (0 for none) and `max_bytes` its byte budget, and a write past either evicts the least recently used tiles, a read counting as a use (cachelib's prune removed the oldest written). `memory` is cachelib's, as before, without a byte budget. The store's first open deletes the files cachelib left in that directory. |
| `default` | `CacheNamespacePolicy` | `memory`, 1 hour | Fallback for any namespace without an explicit entry. |

**`CacheNamespacePolicy`**

| Field | Type | Default | Description |
|---|---|---|---|
| `backend` | `Literal["file","memory"]` | `"file"` | Where entries live. |
| `ttl_s` | `int` | `604800` (7 days) | Entry lifetime. |
| `threshold` | `int` | `2048` | Max entries before LRU pruning — bounds on-disk/in-memory size. |

**`MapTileCachePolicy`** — `CacheNamespacePolicy` plus:

| Field | Type | Default | Description |
|---|---|---|---|
| `max_bytes` | `int` | `536870912` (512 MiB) | Bytes of tiles the `file` backend keeps, enforced with `threshold` — whichever is reached first evicts. Minimum 1 MiB. Ignored by `memory`. At the measured mean tiles (57–223 KB) the 1024-tile cap binds first; this caps the metro case, whose largest overview tiles would otherwise reach ~1.4 GB. |

### 4.10 `GtfsSettings`

| Field | Type | Default | Description |
|---|---|---|---|
| `transitland_api_key` | secret `str \| None` | `None` | Downloads the feeds of projects that already fetch from Transitland; the settings list offers Mobility Database only. Masked in every dump except the worker transport, sent to `api.transit.land` only, and never stored with a run or hashed into its reuse key. The Mobility Database provider is keyless and needs nothing here. |
| `mobilitydatabase_refresh_token` | secret `str \| None` | `None` | Optional, free with a Mobility Database account. With it, the public transport settings offer a feed's earlier copy for a study of an earlier year (`GET /projects/{id}/gtfs/feeds/mobilitydatabase/{feed_id}/datasets`); without it nothing else changes. Used by the API process only: masked in every dump, the worker transport included, and exchanged at `api.mobilitydatabase.org/v1/tokens` for an access token reused 50 minutes. |
| `link_secret_keys` | secret `str \| None` | `None` | Key ring for the key a pasted timetable link carries in its query string (`?api_key=…`): `v1:<b64-32>,v2:…`, the TOTP ring's format, the FIRST entry seals and the rest only open. The project keeps the link without its query; the query is sealed (AES-256-GCM, bound to the project, the link and the key version) in the control plane's `project_secret` table and put back only on the request that fetches the file. Without it, a link with a query string is refused when it is added (`gtfs_link_key_unkept`), and one saved with its key before this setting existed stays as it was until it is set (each start names those projects). A ring of its own, not `auth.totp_encryption_keys`, so rotating either leaves the other's secrets alone. To rotate, put a new key first and restart: the start re-seals every kept key, after which the old key can go. Used by the API process only: masked in every dump, the worker transport included. An unreadable ring stops the start. |
| `link_download_deadline_s` | `float` (> 0) | `600` | How long a pasted link's download may take in all, in a run and on the settings page, however steadily its server sends; each read keeps its own timeout besides. Catalogue feeds are not affected. |

### 4.10b `EarthEngineSettings`

The server's credential for `green_space.method` `legacy_ee` and `legacy_ee_scl` (ADR 0023). Never per user. Both fields are
needed; with either missing, the green NDVI layer's step fails naming the cause and does not fall back to open data.

| Field | Type | Default | Description |
|---|---|---|---|
| `project` | `str \| None` | `None` | The Google Cloud project Earth Engine bills and authorises the requests to. Env: `GHSCI_EARTH_ENGINE__PROJECT`. |
| `service_account_key_file` | `Path \| None` | `None` | Path to the service account's JSON key, registered for Earth Engine in that project. Only the path is held here, never the key's contents; the key is never logged, stored in a run's details or sent to the browser. Env: `GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE`. |

### 4.10c `UsgsSettings`

An optional USGS account for urban heat's open route (`legacy_open`, not yet selectable). Never per user. With both
fields the route reads from USGS the Landsat 8 scenes Planetary Computer lacks and legacy's top-of-atmosphere albedo;
with either missing it names those scenes and uses surface-reflectance albedo.

| Field | Type | Default | Description |
|---|---|---|---|
| `username` | `str \| None` | `None` | The account's user name. Env: `GHSCI_USGS__USERNAME`. |
| `m2m_token` | secret `str \| None` | `None` | An application token with the Machine-to-Machine scope. Masked in every dump but the worker transport. Env: `GHSCI_USGS__M2M_TOKEN`. |

### 4.11 `SpatialServingSettings`

Build-once spatial serving artifacts, materialized after a successful apply:
PMTiles archives for the map, and GeoParquet snapshots for the analytics lane.

| Field | Type | Default | Description |
|---|---|---|---|
| `pmtiles_enabled` | `bool` | `True` | Build versioned PMTiles for heavy vector layers. With it off — or with `tippecanoe` missing — applies stay correct but maps use the slower dynamic-MVT fallback. |
| `tippecanoe_path` | `str` | `"tippecanoe"` | Resolved on `PATH` by default; override only for a non-standard install. |
| `materialization_timeout_s` | `int` (≥1) | `600` | Ceiling on one materialization. |
| `snapshots_enabled` | `bool` | `True` | Write per-generation GeoParquet snapshots for the analytics lane (`25_ANALYTICS_SNAPSHOTS.md`). Nothing in the request path reads one, so turning this off changes build time and disk, never serving. Measured cost at 200k cells: ~0.5 s and ~8 MB per generation. |
| `snapshot_retention` | `int` (≥0) | `2` | Superseded generations' snapshots to keep. `0` disables pruning, for a deployment doing longitudinal work across generations. |

### 4.12 `ReportingSettings`

The imagery under the report's maps. It is fetched once per map window (a
later generation drawing the same window links it rather than fetching again),
warped to the project's CRS over each map's window and frozen with the report
(`ghsci.reports.basemap`); rendering never touches the network.

| Field | Type | Default | Description |
|---|---|---|---|
| `basemap` | `BasemapSource \| None` | Copernicus Sentinel-2 (Earth Search) | `url`: an XYZ tile template (`{z}`, `{x}`, `{y}`, Web Mercator), any raster GDAL reads (a COG as `/vsicurl/https://…`, a file), or a STAC API; `stac_collection`: with a STAC API, a collection of scenes with a true-colour `visual` asset, of which the maps draw one clear day (scenes under 1% cloud and the highest sun first, then checked over the map's window by the scenes' own cloud classification; one day for the whole report); `attribution`: the credit printed on the maps (`{year}` and `{date}` become the scenes' for a STAC source); `licence`: its SPDX identifier or `other`; `licence_url`: where the licence is written; `max_zoom` (17): the deepest tile level requested. `null` draws the maps on white. The default searches the last year of Sentinel-2 level 2A on AWS through Earth Search (no account), credited "Contains modified Copernicus Sentinel data {year}"; Copernicus data is free and open, commercial use included. Env: `GHSCI_REPORTING__BASEMAP='{"url": …, "attribution": …, "licence": …}'` or `GHSCI_REPORTING__BASEMAP=null`. |
| `basemap_timeout_s` | `int` | `30` | Seconds per imagery request before the report goes ahead without a basemap. A connection not made within 5 s gives up sooner, and after one failure the report's other maps don't try again. |
| `fonts_dir` | `Path \| None` | `None` | Fonts the reports use beside the shipped ones: Noto Sans SC / TC / JP for `zh`, `zh-Hant` and `ja`, installed by `deploy/install-report-fonts.sh`. A release sets it to its own `report-fonts/` (`release.env`). Without them a report in those languages is refused. Env: `GHSCI_REPORTING__FONTS_DIR`. |

### 4.12a `i18n` — the app's languages (`I18nSettings`)

Which languages the app offers. The list and each language's status live in
`src/ghsci/i18n/languages.json`: `stable` and `beta` languages are always
offered; a `preview` one, whose translations nobody has reviewed yet, only where
this setting lists it.

| Field | Type | Default | Description |
|---|---|---|---|
| `preview_languages` | `list[str]` | `[]` | Preview languages this deployment offers anyway, for development and review. Only tags marked `preview` are accepted. Empty in production. Env: `GHSCI_I18N__PREVIEW_LANGUAGES='["es"]'`. |

### 4.12b `privacy` — the privacy notice (`PrivacySettings`)

What the privacy notice (`/privacy`, `GET /api/v1/privacy`) says about whoever
runs this deployment. What the application does is stated from the code and the
settings it enforces; these are the facts only the operator knows, and they
differ per deployment because GHSCI is open source. Every field left `None` is
rendered as "the operator of this deployment has not stated …" — the notice
never guesses. Free text, shown as text. docs/DEPLOY.md, "Privacy", is the
owner's checklist.

| Field | Type | Default | Description |
|---|---|---|---|
| `controller_name` | `str \| None` | `None` | Who decides why and how personal data is processed here (GDPR Art. 13(1)(a)). |
| `controller_contact` | `str \| None` | `None` | How to reach the controller; where requests about personal data go. |
| `dpo_contact` | `str \| None` | `None` | The data protection officer, where there is one (Art. 13(1)(b)). |
| `legal_basis` | `str \| None` | `None` | The legal basis for the processing (Art. 13(1)(c)) — the operator's to state, not the application's. |
| `hosting_provider` | `str \| None` | `None` | Who hosts the server. |
| `third_country_transfers` | `str \| None` | `None` | Whether data leaves the EEA, and on what safeguards (Art. 13(1)(f)). |
| `supervisory_authority` | `str \| None` | `None` | The authority a person may complain to (Art. 13(2)(d)). |
| `log_retention_days` | `int \| None` | `None` | How long the host keeps the system journal and nginx's logs. Host configuration: set it to what `deploy/journald/ghsci-retention.conf` and `deploy/logrotate/nginx` enforce once installed (14). |
| `access_log_addresses` | `"network" \| "full" \| None` | `None` | What nginx's access log keeps of a visitor's address: `network` once `deploy/nginx/ghsci-privacy-http.conf` is installed and the vhost logs with `ghsci_privacy`, `full` with the distro's format. |
| `backup_retention_days` | `int \| None` | `None` | The longest any backup keeps account or project data. An erased account stays in older backups until they age out; the account-deletion confirmation states this number. |

### 4.13 `auth` — multi-user authentication (`AuthSettings`)

`21_MULTI_USER.md`. Ships **disabled** by default; a deployment reaches
`enforced` only through `python -m ghsci.auth.activate`, never by editing this
section (see the mode table below).

| Field | Type | Default | Notes |
|---|---|---|---|
| `mode` | `"disabled" \| "bootstrap" \| "enforced"` | `"disabled"` | Tristate, not a boolean. `disabled` = pre-auth shared behaviour; `bootstrap` = auth routes mounted, project APIs `503`, used only during the cutover window; `enforced` = owner-scoped. |
| `allow_unauthenticated_network_access` | `bool` | `False` | Explicit opt-in for `disabled` serving other machines. Off, a request whose client address is not loopback gets `403 unauthenticated_network_access_refused`. `compose.yaml` sets it together with a loopback-only port, because inside a container every request comes from Docker's network. Ignored once auth is on. |
| `secret_key` | `str \| None` | `None` | ≥32 bytes; required when `mode != "disabled"`. Rotating it signs nobody out of the browser, and ends every personal access token. |
| `totp_encryption_keys` | `str \| None` | `None` | Key ring for the TOTP secret AEAD: `v1:<base64>,v2:<base64>`, first entry writes, the rest decrypt. Separate from `secret_key` so the two rotate independently. |
| `sentinel_path` | `Path` | `/opt/ghsci/.auth-enforced` | The activation marker. **Outside `data_dir`**, so it survives a factory reset and a database restore — a restored pre-activation backup can never re-expose the deployment. |
| `cookie_name` | `str` | `"ghsci_session"` | `__Host-`-prefixed in production. |
| `cookie_secure` | `bool` | `True` | Off only for a plain-HTTP local box. |
| `session_idle_ttl_s` / `session_absolute_ttl_s` | `int` | `7d` / `30d` | Members. |
| `admin_session_idle_ttl_s` / `admin_session_absolute_ttl_s` | `int` | `12h` / `7d` | Administrators, deliberately shorter. |
| `recent_mfa_window_s` | `int` | `3600` | How recently an admin must have verified TOTP for a sensitive mutation. |
| `catastrophic_recent_mfa_window_s` | `int` | `600` | Stricter MFA freshness required for every mutating `/system/*` operation. |
| `invite_ttl_s` | `int` | `7d` | |
| `public_base_url` | `AnyUrl \| None` | `None` | Canonical HTTP(S) origin, with no path/query/fragment. Required for OAuth or SMTP. Outside loopback it must be HTTPS. |
| `google_client_id` / `google_client_secret` | `str \| None` | `None` | A provider configured **partially** fails startup rather than half-appearing. |
| `github_client_id` / `github_client_secret` | `str \| None` | `None` | |
| `allowed_email_domains` | `list[str]` | `[]` | Empty = no restriction. |
| `login_rate_limit_account_attempts` | `int` | `10` | Per account, per window. |
| `login_rate_limit_source_attempts` | `int` | `50` | Per source address, per window. |
| `login_rate_limit_window_s` | `int` | `900` | |
| `argon2_max_concurrency` | `int` | `3` | Permits on the process-wide Argon2 semaphore; each verify costs ~46 MB. |
| `access_token_default_ttl_days` | `int` | `90` | A personal access token's lifetime when none is asked for (`21_MULTI_USER.md` §4.10). Must not exceed the maximum. |
| `access_token_max_ttl_days` | `int` (1–365) | `365` | The longest a token may be given. Every token expires; this can be lowered, not raised past a year. |
| `access_token_rate_limit_per_minute` | `int` | `600` | Requests a minute for each token. |
| `access_token_user_rate_limit_per_minute` | `int` | `1200` | Requests a minute for all of one account's tokens together, so another token buys no other budget. Browser sessions are not counted. |
| `access_token_create_max_per_hour` | `int` | `20` | Tokens one account may create an hour, charged before the password check. |
| `data_export_max_per_account_per_hour` / `data_export_max_per_hour` | `int` | `5` / `100` | How often one account may download its own data (`GET /api/v1/auth/me/export`), and how many downloads the deployment serves an hour. Counts requests, not failures. |

The mode and the sentinel are checked **against each other** at startup, in both
directions:

| Mode | Sentinel absent | Sentinel present |
|---|---|---|
| `disabled` | start | **refuse** |
| `bootstrap` | start | **refuse** |
| `enforced` | **refuse** | start |

The symmetry is the point: an operator cannot reach enforcement by editing an
env var (skipping the cutover validations), and cannot fall back to pre-auth
semantics after real multi-user data exists (exposing every project).

---

## 5. Loader parameter models

All loader params share these conventions:
- `extra="forbid"`, `frozen=True`.
- Passed in via `SourceSelection.params` (for ingestion loaders) or mapped by
  the resolver from typed config sections — `street_network` (§2.6) and the
  accessibility-pipeline sections `sample_points` / `poi` (§2.7) — for
  derive-only loaders. (`OpenSpaceLoader` has no config section;
  the resolver wires only its `feature_type_id` / `region_record_ref` /
  `metric_crs`.)
- Validated at apply-time. Errors surface as RFC 9457 problem responses on the
  API.

### 5.1 `RegionLoaderParams`

`src/ghsci/loaders/builtins/region.py:106-211`

Defines the **project's analysis region** as one feature row of type `region`.

| Field | Type | Default | Description |
|---|---|---|---|
| `kind` | `str` | `"bounds"` | `"bounds"`, `"file"`, `"place"`, `"wkt"`, or `"geojson"`. Selects which source field is required. |
| `bounds` | `ghsci.roi.BoundsSpec \| None` | `None` | Required when `kind="bounds"`. Carries `bbox` = `(lon_min, lat_min, lon_max, lat_max)` and `crs` (default/only `EPSG:4326`; non-4326 rejected). There is no top-level `bbox`/`crs` param. |
| `file` | `ghsci.roi.FileSpec \| None` | `None` | Required when `kind="file"`. |
| `place` | `ghsci.roi.PlaceSpec \| None` | `None` | Required when `kind="place"`. |
| `wkt` | `ghsci.roi.WKTSpec \| None` | `None` | Required when `kind="wkt"`. Inline WKT with optional `crs`; defaults to EPSG:4326 and reprojects to storage CRS. |
| `geojson` | `ghsci.roi.GeoJSONSpec \| None` | `None` | Required when `kind="geojson"`. GeoJSON geometry, Feature, or FeatureCollection interpreted as EPSG:4326 per RFC 7946. |
| `feature_type_id` | `str` | required | Pre-registered `feature_type.id` for `region`. |
| `buffer_m` | `float` | `1600.0` | Edge-effect-mitigation buffer (metres) for **data acquisition** (default `1600`, the legacy `study_buffer`; set `0` to disable). Sourced from `region.buffer_m`. `0` emits only the analysis `project_region`; `> 0` also emits a `project_region_buffered` feature that acquisition loaders (network / POI / open-space / sample-points) select via their `region_record_ref`. |
| `buffer_crs` | `str \| None` | `None` | Metric CRS the buffer (and, with `planar_area`, the region's area) is computed in (the resolver passes the project `metric_crs`). `None` auto-picks the UTM zone from the region centroid. |
| `buffer_quad_segs` | `int` | `16` | Segments per quarter circle of the buffer's rounded corners (`>= 1`). 16 is shapely's default; PostGIS's `ST_Buffer`, which legacy GHSCI used, draws 8, which is what the `legacy_v4_16` methodology asks for (`region_buffer_quad_segs`). Left out of the stored parameters while it is the default, so projects that do not set it keep their stored parameters and fingerprint. |
| `planar_area` | `bool` | `False` | Stamp the analysis region with its area in the metric CRS (`buffer_crs`, else an auto-picked UTM zone), `planar_area_km2` and `planar_area_crs`: the area legacy GHSCI takes of its study region (`ST_Area(geom) / 10^6`), which the `legacy_v4_16` methodology asks for (`region_area`). Left out of the stored parameters while it is off. |

**`ghsci.roi.FileSpec`**

| Field | Type | Default | Description |
|---|---|---|---|
| `path` | `str` | required | Path to GeoJSON/GPKG/SHP. |
| `layer` | `str \| None` | `None` | Layer name. |
| `where` | `str \| None` | `None` | Pandas-style attribute filter. To reproduce legacy urban-intersection, point `path` at the urban-centre polygon and filter to it here. |
| `source_crs` | `str` | `"EPSG:4326"` | CRS used only when the file carries no CRS metadata; embedded file CRS metadata wins. The resolver fills this from `RegionFromFile.source_crs`, then `ProjectConfig.default_source_crs`, then EPSG:4326. |

### 5.2 `RasterGridLoaderParams`

`src/ghsci/loaders/builtins/raster_grid.py`

Allocates a raster (typically population) to the selected grid representation and stores
the cells' values as one grid layer. The population raster is either uploaded (`source_path`)
or auto-fetched for the AOI (`fetch`) — see `LOADER_CONFIGURATION.md` "Population
source modes".

| Field | Type | Default | Description |
|---|---|---|---|
| `source_path` | `str \| None` | `None` | Path to a rasterio-readable raster (single file). One of `source_path` / `fetch` is required. |
| `fetch` | `PopulationFetchSpec \| None` | `None` | Auto-download spec: `provider` (`worldpop`/`ghsl`), `year` (resolver-injected from `target_year`), `variant` (`constrained`/`unconstrained`, WorldPop), `force_refetch`, `timeout_s`. `resolve_runtime_params` downloads the AOI raster and injects `source_path`. |
| `fetch_cache_dir` | `str \| None` | `None` | Resolver-injected cache dir for fetched rasters (`DeploymentConfig.cache.dir / population`). |
| `fetch_country_alpha2` | `str \| None` | `None` | Resolver-injected ISO 3166-1 alpha-2; WorldPop selects its per-country raster by this. |
| `feature_type_id` | `str` | required | Pre-registered `feature_type.id` for `grid_cell`. |
| `region_record_ref` | `str` | `"project_region"` | Upstream RegionLoader feature whose polygon clips the raster. |
| `band` | `int` | `1` | 1-indexed band. |
| `attribute_key` | `str` | `"raster_value"` | The grid layer's `attribute_key`. Use `"population_total"` for GHS-POP, `"elevation_m"` for DEMs, etc. |
| `unit` | `str` | `"raster_unit"` | The grid layer's `unit`. |
| `nodata` | `float \| None` | `None` | Override raster's embedded NoData. `None` honours metadata. Emission follows `nodata_policy`; participating cells are never silently dropped. |
| `pixel_inclusion` | `Literal["intersect","centroid"]` | `"intersect"` | `"intersect"`: every pixel whose geometry touches the region (modern). `"centroid"`: only pixels whose centroid is inside (faster; legacy GHSCI 4.16 keeps every cell that intersects the region, as `"intersect"` does). |
| `min_intersection_pct` | `float \| None` | `None` | Drop pixels whose **acquisition**-region coverage < this fraction (0–1). An acquisition-side filter — *not* a boundary-weighting rule. Analytical boundary treatment is fractional and automatic: every cell carries `attributes_json.analysis_region_overlap_fraction` and contributes its population in proportion to it. The old all-or-nothing 10 % membership test is gone. |
| `nodata_policy` | `Literal["zero","error","missing"]` | `error` | What the source product's NoData *means*: `zero` (unpopulated — ocean/outside the modelled extent; only where the product documents it, as the shipped population presets do), `error` (safe default — refuse to guess), `missing` (unknown; the cell is emitted with a null observation and the regional aggregate refuses). |
| `threshold` | `Threshold` | `{enabled:false}` | Drop cells whose value (after optional rounding) is below `value`, in the ingestion Filter phase. Off by default (grid built complete). Set `{enabled:true, value:1.0}` to drop sub-1-person cells. |
| `round_value` | `bool` | `False` | Store whole people. Threaded from `population.round_value`; `true` for `legacy_grid`. Allocated grids reject it because rounding breaks count conservation. |
| `resample_m` | `float \| None` | `None` | `raster_pixels` only, counts only: before its pixels become cells, the raster is clipped to the buffered region's bounds (whole source pixels, as `gdal.Translate(projWin=…)`) and resampled with GDAL's `sum` onto a lattice of this cell size in `resample_crs`, as legacy GHSCI does. Threaded from `aggregation.resample_m`, or from `legacy_grid`'s `cell_size_m`. The run's `details_json.resample` records the window, lattice and totals. |
| `resample_crs` | `str \| None` | `None` | Resolver-injected from the project's `metric_crs`; unset, the region's local UTM CRS (the CRS the buffer is built in). |
| `analysis_planar_fraction` | `bool` | `False` | Resolver-owned from the methodology (`grid_cell_min_inside`): stamp each cell with `analysis_region_planar_fraction`, the share of its planar area, in the CRS the grid is built in, inside the analysis region. Left out of the dump while `False`. |
| `planar_cell_area` | `bool` | `False` | Resolver-owned from the methodology (`cell_area`): stamp `area_km2` with the planar area of the lattice cell, in the CRS the grid is built in. Left out of the dump while `False`. |
| `exact_cell_bounds` | `bool` | `False` | Resolver-owned from the methodology (`cell_bounds`): stamp each cell with `cell_bounds_m` and `cell_bounds_crs`, its exact box in the CRS the grid is built in. Raster pixels only. Left out of the dump while `False`. |
| `grid_method` | `Literal["raster_pixels","metric_regular","canonical"]` | threaded from `aggregation.method` (`legacy_grid` threads as `"raster_pixels"`) | Grid construction strategy. See table below. |
| `active_grid_name` | `str \| None` | `None` | Required by canonical mode; immutable grid-registry name such as `g1_mollweide_100m`. |
| `dataset_id` | `str \| None` | `None` | Required by canonical mode; certified dataset identity, or `custom:<lowercase SHA-256>` for an operator declaration bound to the source bytes. |
| `value_semantics` | `Literal["count","density"] \| None` | `None` | Metric and canonical allocation accept only explicit `count`; never inferred from filename or unit. |
| `grid_size_m` | `float \| None` | `100.0` | Fishnet cell size in metres for `grid_method="metric_regular"`. |
| `grid_crs` | `str \| None` | `None` | Projected, metre-based CRS for `metric_regular`; geographic and non-metre CRSs are rejected. When unset, the region selects its local UTM CRS. |
| `validate_as_cog` | `bool` | `True` | Run `rio-cogeo` COG-validation before reading. Set `False` for dev workflows with plain GeoTIFFs. |
| `stac_metadata` | `dict \| None` | `None` | Optional authoritative STAC asset metadata; canonical mode validates Projection/Raster extension fields against the opened raster and records absence as a provenance warning. |

**`grid_method` comparison:**

| Method | What it does | Use when |
|---|---|---|
| `"raster_pixels"` | One `grid_cell` per raster pixel in the raster's native CRS (typically Mollweide for GHS-POP); with `resample_m`, per pixel of the raster resampled as legacy GHSCI does | Legacy GHSCI's grid (with `resample_m`, as `legacy_grid` threads it); legacy v0 parity without it. Fastest. |
| `"metric_regular"` | Tessellate a project-local fishnet in `grid_crs` at `grid_size_m`; area-weight pixels into cells | Uniform metric grid within a project; not legacy's grid (different origin, exact weights, no rounding) |
| `"canonical"` | Allocate certified population counts to a registered, content-addressed equal-area lattice; enforce local and global conservation | The canonical grid: stable scientific cell identity and governed population accounting |

### 5.3 `NetworkLoaderParams`

`src/ghsci/loaders/builtins/network.py:141-334`

Builds the routable network as one `network` sentinel feature with edge
geometries stored in `attributes_json`. The loader's params are populated by the
resolver from the typed `ProjectConfig.street_network` section (§2.6) — users
configure `street_network`, not this model directly.

| Field | Type | Default | Description |
|---|---|---|---|
| `feature_type_id` | `str` | required | `feature_type.id` for `network` (resolver-owned). |
| `region_record_ref` | `str` | `"project_region"` | Upstream region (bbox bounds the extraction; resolver-owned). |
| `profile` | `Literal["ghsci_pedestrian","walking","cycling","driving"]` | `"ghsci_pedestrian"` | Versioned tag/direction profile. From `street_network.profile`. |
| `retain_all` | `bool` | `False` | `False`: keep largest weakly-connected component (default). `True`: keep every island. |
| `connection_threshold` | `int \| None` | `None` | Drop weakly-connected components below this node count. |
| `component_min_nodes` | `PositiveInt \| None` | `None` | Methodology v1 (resolver-owned): retain every weak component with at least this many nodes at the final stage instead of the largest only. Requires `builder_backend="columnar_v1"`. |
| `edge_intersection_truncation` | `bool` | `False` | Methodology v1 (resolver-owned): AOI truncation keeps edges whose geometry intersects the region, with boundary nodes, instead of both-endpoints-inside. Requires `builder_backend="columnar_v1"`. |
| `target_crs` | `str \| None` | `None` (normally resolver-set) | Metric CRS for the graph; inferred from the region when omitted. |
| `apply_osmnx_simplify` | `bool` | `True` | Run `osmnx.simplify_graph` before projection, collapsing degree-2 chain nodes into edge geometry — the standard routable graph. |
| `builder_backend` | `Literal["legacy_osmnx_xml","columnar_v1"]` | `"columnar_v1"` | Explicit construction backend selector. `methodology: legacy_v4_16` uses `legacy_osmnx_xml` whatever is set here (see `legacy_fold`). |
| `fallback_to_legacy_on_compatibility_error` | `bool` | `False` | Narrow opt-in fallback for classified columnar compatibility failures only. |
| `legacy_fold` | `LegacyFoldSpec \| None` | `None` | Resolver-owned, set by a methodology whose `network_construction` is `legacy_directed_fold` (`legacy_v4_16`): build the network the way legacy GHSCI does, a directed OSMnx read folded into an undirected graph (one edge per street, stored in the direction networkx visited it) and short dead ends dropped (`dangle_prune_m`, half the sample-point interval in legacy). Requires `builder_backend="legacy_osmnx_xml"`; takes any `profile`, `apply_osmnx_simplify` and `connection_threshold` (legacy's network is the fold with the defaults). Left out of the dump while unset. |

### 5.4 `OsmLoaderParams`

`src/ghsci/loaders/builtins/osm.py:173-232`

Ingests an OSM PBF (local file or auto-fetched from extract mirror).

| Field | Type | Default | Description |
|---|---|---|---|
| `source_path` | `str \| None` | `None` | Local `*.osm.pbf` path. Takes precedence over auto-fetch. |
| `tags_filter` | `dict[str,Any] \| None` | `None` | Tag-filter passed to QuackOSM at standardise time. Lets you avoid persisting OSM objects you don't need (e.g. `{"amenity": True, "highway": True}`). `None` keeps everything. |
| `keep_all_tags` | `bool` | `True` | When `tags_filter` is set, controls whether QuackOSM keeps **other** tags on matched objects (`True`) or drops them (`False`). |
| `aoi_bbox` | `tuple[float,float,float,float] \| None` | `None` | EPSG:4326 bbox to clip the PBF (standardise) or pick the smallest containing extract (auto-fetch). Usually wired by the resolver from `RegionLoader.params.bbox`. |
| `osm_extract_source` | `str` | `"any"` | Auto-fetch provider. Field type is plain `str`; QuackOSM accepts `"any"`, `"Geofabrik"`, `"BBBike"`, `"OSMfr"` by convention but no Pydantic `Literal` constraint is applied. `"Geofabrik"` recommended for reproducibility. |
| `fetch_timeout_seconds` | `float` | `600.0` | HTTP timeout for auto-fetch PBF download. |
| `sidecar_timeout_seconds` | `float` | `30.0` | HTTP timeout for `.md5` sidecar GET/HEAD. |
| `reuse_cached_extract_max_age_days` | `float` | `15.0` | Reuse a cached download of the same extract up to this age (days) instead of re-downloading; `0` disables. |

### 5.5 `GtfsLoaderParams`

`src/ghsci/loaders/builtins/gtfs.py:64-138`

Parses one or more GTFS feeds into `pt_stop` features with headway observations.

| Field | Type | Default | Description |
|---|---|---|---|
| `feature_type_id` | `str` | required | `feature_type.id` for `pt_stop`. |
| `region_record_ref` | `str` | `"project_region"` | Upstream region. |
| `feed_paths` | `list[str]` | required (≥1) | One or more GTFS `.zip` paths. Multi-feed regions merge at feature level via `stop_id` namespacing. |
| `representative_date` | `str` | required | `YYYYMMDD` date used for headway computation. Loader fails loud if the feed doesn't run on that date. |
| `time_window` | `TimeWindow` | `"weekday_am_peak"` | The time-of-day band: a named TCQSM bucket **or** an explicit `{"start": "06:30:00", "end": "20:00:00"}` band for anything TCQSM does not name. A band crossing midnight uses GTFS `>24h` notation (`22:00:00` → `30:00:00`); a wrap-around is rejected. The loader's own default is the AM peak, but a project whose first feed sets no window is given its methodology's: 07:00–19:00 under `legacy_v4_16` (`gtfs_default_time_window`, legacy GHSCI's `analysis_period`), none under `legacy_v0` / `v1`. A window the project sets is used as set. |
| `date_range` | `tuple[str, str] \| None` | `None` | Optional end-exclusive `YYYYMMDD` span. When set, headway is the MEAN of the per-date headways across the span's service days (the published v0 temporal reduction). |
| `service_days` | `tuple[DayOfWeek, ...] \| None` | `None` | Which weekdays `date_range` counts. `None` = the days the `time_window` implies (`saturday_daytime` → Saturday; an explicit band → Mon–Fri). |
| `route_types` | `list[RouteType] \| None` | `None` | GTFS route_type filter (codes 0/1/2/3/4/5/6/7/11/12). `None` keeps all (under the legacy headway model, the ten standard types). Under `v1` an extended route type (100–1700, Google's HVT table) is read as its base mode, so `[3]` keeps the 700s too (`gtfs_extended_route_types`); under `legacy_v0` / `legacy_v4_16` a filter leaves extended types out. The day pick counts only the trips of the routes kept. |
| `agency_ids` | `list[str] \| None` | `None` | Agency-id filter. A feed whose routes leave `agency_id` out (allowed with one agency) is run by the one agency of its `agency.txt`; with other than one, the run stops (`gtfs_no_stops_in_area`). |
| `interpolate_stop_times` | `bool` | `False` | Fill blank `arrival_time` / `departure_time` (GTFS allows them between timepoints) linearly between the trip's timed stops. Without it a stop every trip leaves untimed is left out (counted in a warning). A project whose first feed leaves it unset is given its methodology's: on under `v1` (`gtfs_interpolate_stop_times`), off under `legacy_v0` / `legacy_v4_16`. A value the project sets is used as set. |
| `legacy_no_direction_split` | `bool` | `False` | Skip per-direction split + min-across-directions aggregation and pool the directions. Not legacy parity: legacy splits by direction and keeps the lowest too, so pooling reports a shorter headway than legacy on a bidirectional route. |
| `source_record_ref_prefix` | `str` | `"pt_stop"` | Record-ref prefix. |

> **Accessibility is no longer a loader.** The former `AccessibilityLoader`
> (nearest-destination distances + neighbourhood densities) was reclassified as
> scalar `direct` indicators in `src/ghsci/indicators/builtins/accessibility.py`.
> Its knobs (`accessibility_distance_m`, `density_buffer_m`,
> `intersection_count_tolerance_m`, `sample_point_snap`) are now per-indicator
> parameters set via `project_config.indicators.overrides[<slug>]` — see §6 and
> the producer parameter models `DistanceProducerParams` /
> `DensityProducerParams`.

### 5.7 `PoiLoaderParams`

`src/ghsci/loaders/builtins/poi.py:127-160`

Extracts points-of-interest from OSM using the WHO destinations taxonomy.

| Field | Type | Default | Description |
|---|---|---|---|
| `feature_type_id` | `str` | required | `feature_type.id` for `poi`. |
| `region_record_ref` | `str` | `"project_region"` | Upstream region. |
| `who_destinations_path` | `str \| None` | `None` | Override packaged Layer 2 destination YAML. Rarely used. |
| `layer2_overlay_path` | `str \| None` | `None` | Operator overlay YAML appended to packaged Layer 2. Same kind-id → replaces; new id → extends. |
| `id_presets_dir` | `str \| None` | `None` | Path to vendored `openstreetmap/id-tagging-schema` release. Required only if any rule uses `select_preset`. |
| `source_record_ref_prefix` | `str` | `"poi"` | Record-ref prefix. OSM element type+id appended (`poi_node_12345`). |

### 5.8 `SamplePointLoaderParams`

`src/ghsci/loaders/builtins/sample_point.py:73-140`

Generates regularly-spaced sample points along the network edges.

| Field | Type | Default | Description |
|---|---|---|---|
| `feature_type_id` | `str` | required | `feature_type.id` for `sample_point`. |
| `region_record_ref` | `str` | `"project_region"` | Upstream region. |
| `interval_m` | `float` | `30.0` | Spacing along each network edge. Legacy / Higgs et al. 2019: 30 m. |
| `grid_crs` | `str` | required | CRS of upstream grid_cell features. **No default** — must be set explicitly. v1: `"EPSG:4326"`. |
| `source_record_ref_prefix` | `str` | `"sp"` | Record-ref prefix. |
| `clip_to_grid_cells` | `bool` | `False` | When `True`, drop sample points that don't fall inside any upstream `grid_cell`. **Use when `region.buffer_m` is set** — without clipping, suburban points along buffered edges corrupt within-city z-scores. |

### 5.9 `OpenSpaceLoaderParams`

`src/ghsci/loaders/builtins/open_space.py`

Derives public Areas of Open Space from OSM via the legacy GHSCI v0 algorithm
(definition fixed in `_open_space_def.py`).

| Field | Type | Default | Description |
|---|---|---|---|
| `feature_type_id` | `str` | required | `feature_type.id` for `open_space`. |
| `region_record_ref` | `str` | `"project_region"` | Upstream region. |
| `metric_crs` | `str \| None` | `None` | Projected CRS for the legacy geometry math; `None` auto-picks the region's local UTM. |
| `source_record_ref_prefix` | `str` | `"open_space"` | Record-ref prefix (representative AOS element appended). |

---

## 6. Indicator parameters

Per `08_INDICATOR_AUTHORING.md`, the `@indicator` decorator accepts an optional
`parameters_model: type[BaseModel]`. Kernels read params through the typed model.

**Of the 55 registered slugs, 31 declare a `parameters_model`** and 24 take no
parameters. You set them per slug under `project_config.indicators.overrides`,
validated against that slug's model:

```yaml
indicators:
  overrides:
    sp_distance_fresh_food_market_m:
      accessibility_distance_m: 1500.0
    sp_local_nh_avg_pop_density:
      density_buffer_m: 1000.0
  disabled: []          # slugs to skip computing
```

Seven models cover all 31. Each is `extra="forbid"`, so an unknown key is a
validation error rather than a silently ignored one.

### `DistanceProducerParams` — 8 slugs (`sp_distance_*`)

`src/ghsci/indicators/builtins/_accessibility_config.py`

| Field | Type | Default | Description |
|---|---|---|---|
| `accessibility_distance_m` | `float` | `1500.0` | Network routing radius from each sample point. Beyond it a destination counts as unreachable. |
| `sample_point_snap` | `Literal["nearest_node","two_node_interpolation"]` | `"two_node_interpolation"` | How a sample point attaches to the graph. Interpolation between the edge's two nodes is the published method; `nearest_node` is cheaper and coarser. |

### `DensityProducerParams` — 2 slugs (`sp_local_nh_avg_pop_density`, `sp_local_nh_avg_intersection_density`)

| Field | Type | Default | Description |
|---|---|---|---|
| `density_buffer_m` | `float` | `1000.0` | Local-neighbourhood buffer the density is averaged over. |
| `intersection_count_tolerance_m` | `float > 0 \| None` | `12.0` | Cluster tolerance for counting intersections — a buffer of this radius is drawn round every junction node and touching buffers merge, so nodes up to twice this distance apart (24 m at 12 m) count as one intersection and a dual-carriageway junction is not counted four times. `None` disables clustering. |
| `sample_point_snap` | `Literal["nearest_node","two_node_interpolation"]` | `"two_node_interpolation"` | As above. |

### `AccessScoreParams` — 5 slugs (`sp_access_*_score`)

`src/ghsci/indicators/builtins/_params.py`

| Field | Type | Default | Description |
|---|---|---|---|
| `scoring` | `Literal["binary","soft_threshold"]` | `"binary"` | `binary` is in-or-out at `threshold_m`. `soft_threshold` applies a logistic decay, so a destination just past the line is not scored identically to one kilometres away. |
| `threshold_m` | `int` | `500` | The access threshold. |
| `slope` | `float` | `5.0` | Steepness of the logistic decay; `soft_threshold` only. |

### `GridDistanceParams` — 16 slugs (`grid_distance_*_m`)

`src/ghsci/indicators/builtins/_params.py`

| Field | Type | Default | Description |
|---|---|---|---|
| `accessibility_distance_m` | `float > 0` | `1500.0` | The search horizon of the walking distance per grid square. A square whose search reaches no destination within it has no value, never a zero. Shared with the destination's grid access score (`pct_access_500m_*_score`), whose search it reads: an override on either is seeded into the other, and two different overrides are refused. It is also the largest threshold an access view can ask for. |

### `IntersectionCountParams` — 2 slugs (`intersection_count`, `grid_intersection_count`)

`src/ghsci/indicators/builtins/city_profile.py`. The two intersection densities
(`intersections_per_sqkm`, `grid_intersections_per_sqkm`) divide these counts and
take no parameters of their own.

| Field | Type | Default | Description |
|---|---|---|---|
| `intersection_count_tolerance_m` | `float > 0 \| None` | `12.0` | As above. |

### `DailyLivingParams` — 1 slug (`sp_daily_living_score`)

| Field | Type | Default | Description |
|---|---|---|---|
| `formula` | `Literal["sum","weighted_mean"]` | `"sum"` | How component access scores combine. `sum` is the published method. |
| `weights` | `dict[str, float]` | required | Per-component weights; used by `weighted_mean`. |

### `WalkabilityParams` — 1 slug (`sp_walkability_index`)

| Field | Type | Default | Description |
|---|---|---|---|
| `reference` | `Literal["within_city","benchmark"]` | `"within_city"` | What the component z-scores are standardised against. `within_city` compares a location to its own city; `benchmark` compares against a fixed external reference, which is what makes values comparable *between* cities. |
| `component_aliases` | `dict[str, str]` | required | Maps component names to the slugs supplying them. |

---

## 7. API and pagination configuration

### `PageEnvelope[T]`

`src/ghsci/api/pagination.py:57-71`

| Field | Type | Default | Description |
|---|---|---|---|
| `items` | `list[T]` | required | Page items. |
| `next_page_token` | `str \| None` | `None` | Opaque cursor: base64url-encoded JSON dict prefixed `v1.`. Pass back as `?page_token=` to fetch the next page. |
| `total_estimate` | `int \| None` | `None` | Optional total count hint. Frontends must treat as estimate, not contract. |

Other API knobs (Idempotency TTL, body size, rate limits) live in
`DeploymentConfig` — see §4.

---

## 8. Environment-variable mapping

`DeploymentConfig` uses `pydantic-settings` with prefix `GHSCI_` and nested
delimiter `__`. A selection per section — except `auth` and `mail`, which are
listed in full below because a half-configured identity or mail server is a
startup failure rather than a default, and `privacy`, listed in full in §8.2.

| Env var | Sets |
|---|---|
| `GHSCI_STORAGE__DATA_DIR` | `storage.data_dir` — the one knob that relocates the whole tree |
| `GHSCI_STORAGE__GLOBAL_DB_PATH` | `storage.global_db_path` (derived from `data_dir` if unset) |
| `GHSCI_STORAGE__REFERENCE_DIR` | `storage.reference_dir` |
| `GHSCI_STORAGE__UPLOADS_DIR` | `storage.uploads_dir` |
| `GHSCI_STORAGE__UPLOADS_QUOTA_BYTES` | `storage.uploads_quota_bytes` |
| `GHSCI_STORAGE__UPLOADS_RESERVE_BYTES` | `storage.uploads_reserve_bytes` |
| `GHSCI_STORAGE__UPLOADS_PER_HOUR` | `storage.uploads_per_hour` |
| `GHSCI_STORAGE__ALLOW_UNRESTRICTED_UPLOADS` | `storage.allow_unrestricted_uploads` |
| `GHSCI_EXECUTOR__CPU_WORKERS` | `executor.cpu_workers` |
| `GHSCI_EXECUTOR__INDICATOR_WORKERS` | `executor.indicator_workers` |
| `GHSCI_EXECUTOR__MAX_CONCURRENT_APPLIES` | `executor.max_concurrent_applies` |
| `GHSCI_EXECUTOR__RUN_TIMEOUT_S` | `executor.run_timeout_s` |
| `GHSCI_EXECUTOR__STATEMENT_TIMEOUT_S` | `executor.statement_timeout_s` |
| `GHSCI_EXECUTOR__WORKER_MEMORY_LIMIT_BYTES` | `executor.worker_memory_limit_bytes` |
| `GHSCI_EXECUTOR__HOST_MEMORY_RESERVE_BYTES` | `executor.host_memory_reserve_bytes` |
| `GHSCI_EXECUTOR__WORKER_SCRATCH_LIMIT_BYTES` | `executor.worker_scratch_limit_bytes` |
| `GHSCI_EXECUTOR__RESOURCE_POLL_INTERVAL_S` | `executor.resource_poll_interval_s` |
| `GHSCI_EXECUTOR__NETWORK_BACKEND_ROLLOUT_MODE` | `executor.network_backend_rollout_mode` |
| `GHSCI_EXECUTOR__LEGACY_FOLD_ENGINE` | `executor.legacy_fold_engine` |
| `GHSCI_MAIL__MODE` | `mail.mode` (`manual` \| `smtp`) |
| `GHSCI_MAIL__TRANSPORT` | `mail.transport` (`tls` \| `starttls` \| `plain_dev`) |
| `GHSCI_MAIL__HOST` | `mail.host` |
| `GHSCI_MAIL__PORT` | `mail.port` |
| `GHSCI_MAIL__USERNAME` | `mail.username` |
| `GHSCI_MAIL__PASSWORD` | `mail.password` (secret) |
| `GHSCI_MAIL__FROM_ADDRESS` | `mail.from_address` |
| `GHSCI_MAIL__TIMEOUT_SECONDS` | `mail.timeout_seconds` |
| `GHSCI_MAIL__ALLOW_PLAIN_DEV` | `mail.allow_plain_dev` |
| `GHSCI_EXECUTOR__ADMISSION_MARKER_PATH` | `executor.admission_marker_path` (deploy drain barrier) |
| `GHSCI_SERVER__BODY_SIZE_LIMIT_MB` | `server.body_size_limit_mb` |
| `GHSCI_SERVER__ENABLE_DOCS` | `server.enable_docs` |
| `GHSCI_SERVER__FRONTEND_DIR` | `server.frontend_dir` |
| `GHSCI_SERVER__SERVE_FRONTEND` | `server.serve_frontend` |
| `GHSCI_CORS__ALLOW_ORIGINS` | `cors.allow_origins` (JSON list, e.g. `["https://example.org"]`) |
| `GHSCI_LINEAGE__TRANSPORT` | `lineage.transport` (`file` \| `http`) |
| `GHSCI_LINEAGE__FILE_PATH` | `lineage.file_path` (derived from `data_dir` if unset) |
| `GHSCI_LOGGING__LEVEL` | `logging.level` |
| `GHSCI_LOGGING__FORMAT` | `logging.format` |
| `GHSCI_GEOCODING__USER_AGENT` | `geocoding.user_agent` |
| `GHSCI_CACHE__ENABLED` | `cache.enabled` |
| `GHSCI_CACHE__DIR` | `cache.dir` (derived from `data_dir` if unset) |
| `GHSCI_CACHE__LOADER_MAX_BYTES` | `cache.loader_max_bytes` (catalog-managed Tier-1 budget) |
| `GHSCI_CACHE__MAP_TILES__THRESHOLD` | `cache.map_tiles.threshold` (tiles the map tile cache keeps) |
| `GHSCI_CACHE__MAP_TILES__MAX_BYTES` | `cache.map_tiles.max_bytes` (bytes the map tile cache keeps) |
| `GHSCI_GTFS__TRANSITLAND_API_KEY` | `gtfs.transitland_api_key` |
| `GHSCI_GTFS__MOBILITYDATABASE_REFRESH_TOKEN` | `gtfs.mobilitydatabase_refresh_token` |
| `GHSCI_GTFS__LINK_SECRET_KEYS` | `gtfs.link_secret_keys` — the AEAD key ring of pasted links' keys, `v1:<b64-32>,v2:…`; the FIRST entry seals, the rest only open |
| `GHSCI_GTFS__LINK_DOWNLOAD_DEADLINE_S` | `gtfs.link_download_deadline_s` |
| `GHSCI_EARTH_ENGINE__PROJECT` | `earth_engine.project` |
| `GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE` | `earth_engine.service_account_key_file` |
| `GHSCI_USGS__USERNAME` | `usgs.username` |
| `GHSCI_USGS__M2M_TOKEN` | `usgs.m2m_token` |
| `GHSCI_SPATIAL_SERVING__TIPPECANOE_PATH` | `spatial_serving.tippecanoe_path` |
| `GHSCI_SPATIAL_SERVING__SNAPSHOTS_ENABLED` | `spatial_serving.snapshots_enabled` |
| `GHSCI_SPATIAL_SERVING__SNAPSHOT_RETENTION` | `spatial_serving.snapshot_retention` |

The former `server.host` / `server.port` settings are **retired** — a `.env`
still carrying them warns and loads; the bind address is uvicorn's
`--host` / `--port` (§4.4).

### 8.1 Identity (`GHSCI_AUTH__*`)

Every `AuthSettings` field, because this is the one section where an omission
is not a default: `extra="forbid"` turns a misspelt name into a startup
failure, and a *missing* one silently leaves an installation on a value nobody
chose. See `21_MULTI_USER.md` for the design these implement.

| Env var | Sets |
|---|---|
| `GHSCI_AUTH__MODE` | `auth.mode` (`disabled` \| `bootstrap` \| `enforced`) — **not** settable by hand alone: startup compares it against the activation sentinel in both directions |
| `GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS` | `auth.allow_unauthenticated_network_access` — with `disabled`, serve other machines too (default: this machine only). Everyone who reaches it can then change and delete every project |
| `GHSCI_AUTH__SECRET_KEY` | `auth.secret_key` — required when mode ≠ `disabled`; ≥32 bytes. Signs short-lived flow bindings, not the opaque sessions, and keys the stored hash of every personal access token, so rotating it ends them all |
| `GHSCI_AUTH__TOTP_ENCRYPTION_KEYS` | `auth.totp_encryption_keys` — the AEAD key ring, `v1:<b64-32>,v2:…`; the FIRST entry encrypts, the rest only decrypt, which makes rotation a deploy rather than a migration |
| `GHSCI_AUTH__SENTINEL_PATH` | `auth.sentinel_path` — the activation marker. Deliberately outside `data_dir`, so it survives a factory reset and a restore |
| `GHSCI_AUTH__PUBLIC_BASE_URL` | `auth.public_base_url` — canonical browser ORIGIN, no path or query. Required for OAuth and for emailed invitations; HTTPS except on a loopback host |
| `GHSCI_AUTH__COOKIE_NAME` | `auth.cookie_name` |
| `GHSCI_AUTH__COOKIE_SECURE` | `auth.cookie_secure` |
| `GHSCI_AUTH__SESSION_IDLE_TTL_S` | `auth.session_idle_ttl_s` |
| `GHSCI_AUTH__SESSION_ABSOLUTE_TTL_S` | `auth.session_absolute_ttl_s` — the ceiling no amount of activity extends |
| `GHSCI_AUTH__ADMIN_SESSION_IDLE_TTL_S` | `auth.admin_session_idle_ttl_s` — shorter than the member value on purpose |
| `GHSCI_AUTH__ADMIN_SESSION_ABSOLUTE_TTL_S` | `auth.admin_session_absolute_ttl_s` |
| `GHSCI_AUTH__RECENT_MFA_WINDOW_S` | `auth.recent_mfa_window_s` — how fresh a TOTP verification must be for sensitive administration |
| `GHSCI_AUTH__CATASTROPHIC_RECENT_MFA_WINDOW_S` | `auth.catastrophic_recent_mfa_window_s` — the stricter window for global system mutations; validated never to exceed the ordinary one |
| `GHSCI_AUTH__GOOGLE_CLIENT_ID` | `auth.google_client_id` |
| `GHSCI_AUTH__GOOGLE_CLIENT_SECRET` | `auth.google_client_secret` |
| `GHSCI_AUTH__GITHUB_CLIENT_ID` | `auth.github_client_id` |
| `GHSCI_AUTH__GITHUB_CLIENT_SECRET` | `auth.github_client_secret` |
| `GHSCI_AUTH__ALLOWED_EMAIL_DOMAINS` | `auth.allowed_email_domains` (JSON list; empty = no restriction) |
| `GHSCI_AUTH__INVITE_TTL_S` | `auth.invite_ttl_s` — how long a freshly issued or resent link lives |
| `GHSCI_AUTH__INVITE_MAX_LIFETIME_S` | `auth.invite_max_lifetime_s` — the ceiling on extension by resend, measured from the ORIGINAL creation. Without it, repeated resends keep a credential alive forever and the sweep never collects it |
| `GHSCI_AUTH__INVITE_MIN_RESEND_LIFETIME_S` | `auth.invite_min_resend_lifetime_s` — below this much headroom, resend answers 409 `expired_beyond_extension` instead of handing back a link with seconds to live |
| `GHSCI_AUTH__INVITE_RETENTION_DAYS` | `auth.invite_retention_days` — how long an unaccepted, expired invite is kept. Accepted rows are never swept: they record who vouched for whom |
| `GHSCI_AUTH__INVITE_MINT_MAX_PER_ADDRESS_PER_HOUR` | `auth.invite_mint_max_per_address_per_hour` — charged by create, convert and resend alike, keyed on the address |
| `GHSCI_AUTH__INVITE_MINT_MAX_PER_HOUR` | `auth.invite_mint_max_per_hour` — the global counter. Named for minting because it also fires in the default `manual` mail mode, where nothing is sent |
| `GHSCI_AUTH__LOGIN_RATE_LIMIT_ACCOUNT_ATTEMPTS` | `auth.login_rate_limit_account_attempts` — counts FAILURES, per normalized email |
| `GHSCI_AUTH__LOGIN_RATE_LIMIT_SOURCE_ATTEMPTS` | `auth.login_rate_limit_source_attempts` — counts failures per client IP |
| `GHSCI_AUTH__LOGIN_RATE_LIMIT_WINDOW_S` | `auth.login_rate_limit_window_s` |
| `GHSCI_AUTH__PUBLIC_AUTH_MAX_PER_IP_PER_HOUR` | `auth.public_auth_max_per_ip_per_hour` — counts REQUESTS on the unauthenticated invite and OAuth endpoints, which have no trustworthy failure signal |
| `GHSCI_AUTH__PUBLIC_AUTH_MAX_PER_HOUR` | `auth.public_auth_max_per_hour` |
| `GHSCI_AUTH__ARGON2_MAX_CONCURRENCY` | `auth.argon2_max_concurrency` — permits on the process-wide hashing semaphore. Each verify costs ~46 MiB, so this bounds hashing memory at ~140 MiB by default; benchmark on the production host before raising it |
| `GHSCI_AUTH__ACCESS_TOKEN_DEFAULT_TTL_DAYS` | `auth.access_token_default_ttl_days` — a personal access token's lifetime when none is chosen |
| `GHSCI_AUTH__ACCESS_TOKEN_MAX_TTL_DAYS` | `auth.access_token_max_ttl_days` — the ceiling, at most 365; a longer request is refused, not clamped |
| `GHSCI_AUTH__ACCESS_TOKEN_RATE_LIMIT_PER_MINUTE` | `auth.access_token_rate_limit_per_minute` — counts REQUESTS per token |
| `GHSCI_AUTH__ACCESS_TOKEN_USER_RATE_LIMIT_PER_MINUTE` | `auth.access_token_user_rate_limit_per_minute` — counts requests across all of one account's tokens |
| `GHSCI_AUTH__ACCESS_TOKEN_CREATE_MAX_PER_HOUR` | `auth.access_token_create_max_per_hour` — creations per account, charged before the password check |
| `GHSCI_AUTH__ACCESS_REQUESTS_ENABLED` | `auth.access_requests_enabled` — the public "request access" form |
| `GHSCI_AUTH__ACCESS_REQUEST_MAX_PENDING` | `auth.access_request_max_pending` — queue capacity; over it, submissions are accepted and dropped rather than answered differently |
| `GHSCI_AUTH__ACCESS_REQUEST_MAX_PER_IP_PER_HOUR` | `auth.access_request_max_per_ip_per_hour` |
| `GHSCI_AUTH__ACCESS_REQUEST_MAX_PER_HOUR` | `auth.access_request_max_per_hour` — the global counter, which is the one that matters under a botnet: per-IP alone is defeated by using more IPs |
| `GHSCI_AUTH__SIGNUP_MAX_PER_IP_PER_HOUR` | `auth.signup_max_per_ip_per_hour` — Create account requests per client IP per hour (20), counted for every address alike (a weak-password 400 is not counted); the deployment-wide ceiling is `auth.access_request_max_per_hour`, shared with Request access. An unknown address typed into Create account becomes an access request, so one IP can file up to this many an hour that way |
| `GHSCI_AUTH__SIGNUP_MAX_PER_ADDRESS_PER_HOUR` | `auth.signup_max_per_address_per_hour` — confirmation emails Create account sends one address per hour from one client IP (3); past it the same 202 and no mail. Create account needs `mail.mode=smtp` and `auth.public_base_url` |
| `GHSCI_AUTH__SIGNUP_MAX_PER_ADDRESS_ALL_SOURCES_PER_HOUR` | `auth.signup_max_per_address_all_sources_per_hour` — confirmation emails Create account sends one address per hour from every client together (20), the ceiling on flooding one mailbox; past it the same 202 and no mail |
| `GHSCI_AUTH__ACCESS_REQUEST_RETENTION_DAYS` | `auth.access_request_retention_days` — handled rows only; pending ones are the queue, not litter |
| `GHSCI_AUTH__DATA_EXPORT_MAX_PER_ACCOUNT_PER_HOUR` | `auth.data_export_max_per_account_per_hour` — how often one account may download its own data |
| `GHSCI_AUTH__DATA_EXPORT_MAX_PER_HOUR` | `auth.data_export_max_per_hour` — the global counter for the same |

### 8.2 Privacy notice (`GHSCI_PRIVACY__*`)

Every `PrivacySettings` field (§4.12b). Unset is a statement too: the notice
says the operator has not stated it.

| Env var | Sets |
|---|---|
| `GHSCI_PRIVACY__CONTROLLER_NAME` | `privacy.controller_name` |
| `GHSCI_PRIVACY__CONTROLLER_CONTACT` | `privacy.controller_contact` |
| `GHSCI_PRIVACY__DPO_CONTACT` | `privacy.dpo_contact` |
| `GHSCI_PRIVACY__LEGAL_BASIS` | `privacy.legal_basis` |
| `GHSCI_PRIVACY__HOSTING_PROVIDER` | `privacy.hosting_provider` |
| `GHSCI_PRIVACY__THIRD_COUNTRY_TRANSFERS` | `privacy.third_country_transfers` |
| `GHSCI_PRIVACY__SUPERVISORY_AUTHORITY` | `privacy.supervisory_authority` |
| `GHSCI_PRIVACY__LOG_RETENTION_DAYS` | `privacy.log_retention_days` — what the installed host log settings keep |
| `GHSCI_PRIVACY__ACCESS_LOG_ADDRESSES` | `privacy.access_log_addresses` (`network` \| `full`) |
| `GHSCI_PRIVACY__BACKUP_RETENTION_DAYS` | `privacy.backup_retention_days` — the longest a backup keeps a copy |

Two failure modes, and they differ:

- **Unknown field in a known section** — e.g. `GHSCI_CACHE__IDEMPOTENCY_TTL_S`,
  `GHSCI_STORAGE__DSN` — is a `ValidationError` at startup. Loud, which is the
  point: a typo cannot silently un-set a security knob.
- **Unknown top-level section** — e.g. `GHSCI_LOG__*` (the section is `logging`)
  — is **silently ignored**. Nothing fails and nothing is configured.

**`DeploymentConfig` reads environment variables only — it does not read a `.env` file.** That is deliberate: a settings class that auto-read a file from the working directory would let a developer's `.env` leak into every test run and make results depend on where pytest was launched. Whoever starts the process supplies the environment — `make dev` sources `.env` into it, and the systemd unit uses `EnvironmentFile=`.

The operator CLIs (`python -m ghsci.auth.*`) are the exception, because nothing sources a file for them: each loads `$GHSCI_APP_DIR/.env`, then `./.env`, before reading configuration, and takes `--env-file` to override. Only `GHSCI_`-prefixed keys are applied (a real `.env` carries unrelated entries, and this model forbids extras), and a value already exported wins — the same precedence as `EnvironmentFile=`.

`ProjectConfig` is **never** populated from env vars; it is loaded from
YAML/JSON or the API.

---

## 9. End-to-end YAML example

A complete project YAML demonstrating every commonly-used knob, including the
optional tuning overrides:

```yaml
name: "Las Palmas (full config)"
codename: "es-las-palmas-full"
description: "Complete project configuration exercising the optional tuning knobs."

region:
  kind: "file"
  path: "/data/regions/las_palmas_admin.gpkg"
  layer: "admin_l4"
  where: "name == 'Las Palmas de Gran Canaria'"

metric_crs:
  id: "EPSG:5635"           # ETRS89-extended / LAEA Europe (equal-area)

target_year: 2023
country:
  code: "ES"

documentation:
  authors: ["Rossano Schifanella"]
  contact_email: "rossano.schifanella@isi.it"

aggregation:
  method: "metric_regular"
  grid_size_m: 100.0
  grid_crs: "EPSG:5635"

sources:
  population:
    loader: "raster_grid_loader"
    preset: "ghs_pop_2023a"
    params:
      attribute_key: "population_total"
      pixel_inclusion: "centroid"

  osm:
    loader: "osm_loader"
    preset: "osm_geofabrik_planet_latest"
    params:
      osm_extract_source: "Geofabrik"

  # No GTFS preset ships: a feed is a custom source, so it states its metadata.
  gtfs:
    - loader: "gtfs_loader"
      params:
        source_path: "/data/gtfs/guaguas_2023.zip"
        representative_date: "20230315"
        time_window: "weekday_am_peak"
      metadata:
        title: "Guaguas Municipales GTFS"
        attribution: "Guaguas Municipales"
        license: "CC-BY-4.0"
        citations: ["Guaguas Municipales GTFS feed, 2023."]

# Top-level sections (siblings of `sources`) — how the network is built and
# how the accessibility pipeline runs. CRS/identity plumbing is resolver-owned
# and not configurable here.
street_network:
  profile: "ghsci_pedestrian"  # ghsci_pedestrian | walking | cycling | driving
  pedestrian_sample_model: "network"   # or "grid"
  simplify: true            # standard routable graph (default)
  retain_all: false

sample_points:
  interval_m: 30.0
  clip_to_grid_cells: true

# Accessibility routing radius / density buffer are per-INDICATOR
# parameters now (accessibility is indicators, not a loader). Set them as
# per-slug overrides keyed by the producer slug; unspecified params keep their
# modern defaults.
indicators:
  overrides:
    sp_distance_fresh_food_market_m:
      accessibility_distance_m: 1500.0
    sp_local_nh_avg_pop_density:
      density_buffer_m: 1000.0
      intersection_count_tolerance_m: 10.0
    sp_local_nh_avg_intersection_density:
      density_buffer_m: 1000.0
      intersection_count_tolerance_m: 10.0
  # disabled: []   # indicator slugs to skip computing (one unified set; no legacy variants)

# poi accepts taxonomy overlays; omitted = packaged defaults.
# open_space carries only the minimum-area filter; the definition is fixed legacy.
```

The matching deployment env (`.env`):

```bash
GHSCI_STORAGE__DATA_DIR=/var/lib/ghsci
GHSCI_STORAGE__UPLOADS_DIR=/var/lib/ghsci/uploads
GHSCI_EXECUTOR__RECONCILE_ORPHANED_AT_STARTUP=true
# Absolute: the default is relative and fails under an immutable release.
GHSCI_LINEAGE__TRANSPORT=file
GHSCI_LINEAGE__FILE_PATH=/var/log/ghsci/openlineage
GHSCI_LOGGING__LEVEL=INFO
GHSCI_LOGGING__FORMAT=json
# The host is reachable, so do not publish Swagger's mutating console.
GHSCI_SERVER__ENABLE_DOCS=false
GHSCI_SERVER__FRONTEND_DIR=/opt/ghsci/current/web/build
GHSCI_SERVER__SERVE_FRONTEND=true
GHSCI_GEOCODING__USER_AGENT="ghsci/0.1 (ops@example.org)"
# CORS stays EMPTY for the normal same-origin deployment — the browser only ever
# talks to one origin. Set it only for a genuinely split-origin setup.
```

The bind address is not here: it is `uvicorn --host 127.0.0.1 --port 8000` in the
systemd unit.

---

**Last updated:** 2026-08-04.

**Maintained by:** keep in sync with `src/ghsci/settings/*.py`,
`src/ghsci/loaders/builtins/*.py` and the indicator parameter models in
`src/ghsci/indicators/builtins/`. When a Pydantic field is added or a default
changes, update this document in the same PR.

To re-derive §4 and §6 from the code rather than trusting this page:

```bash
.venv/bin/python -c "
from ghsci.settings import DeploymentConfig
import json; print(json.dumps(DeploymentConfig().model_dump(mode='json'), indent=2, default=str))"
```
