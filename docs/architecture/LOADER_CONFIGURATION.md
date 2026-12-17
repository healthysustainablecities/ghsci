# Loader configuration reference

Execution and cache/source policy: [loader runtime contract](LOADER_RUNTIME.md).
Use the checked per-loader specs below for exact parameter fields and defaults.

Single-page reference for the loaders' configurable knobs and the trade-offs
each knob expresses. If a loader gains a new knob, document it here.

> **Per-loader normative specs.** This page focuses on the ingestion loaders
> (Region, RasterGrid, Network) and their tuning knobs. The **complete, normative
> parameter contract for every builtin loader** — including OSM, POI, OpenSpace,
> SamplePoint, and GTFS — lives in
> [`specs/loaders/<integration_role>.md`](specs/loaders/) (kept in sync with code by
> `tests/unit/test_loader_spec_parity.py`). Per-project override knobs for the
> derived loaders are summarized in "Per-project override knobs" below.

## One recommended configuration per knob

There is a single recommended configuration for each knob. Each
Pydantic knob maps 1:1 to a loader-side choice that expresses a real
trade-off — the geospatial algorithm (e.g. partial-pixel inclusion
mode), the coordinate reference system, or the reader. Pick the value
that matches your input and the geospatial behaviour you want.

---

## RegionLoader

Defines the project's study region polygon.

| Knob | Type | Default | Recommended |
|---|---|---|---|
| `kind` | str | `"bounds"` | `"bounds"` for a bbox; `"file"` for a polygon file |
| `bounds` | `ghsci.roi.BoundsSpec \| None` | `None` | a tight `bbox` over study area (when `kind="bounds"`) |
| **`file`** | `ghsci.roi.FileSpec \| None` | `None` | a boundary polygon file (when `kind="file"`) |
| `place` | `ghsci.roi.PlaceSpec \| None` | `None` | optional place-name boundary (when `kind="place"`) |
| `wkt` | `ghsci.roi.WKTSpec \| None` | `None` | optional inline WKT polygon (when `kind="wkt"`) |
| `geojson` | `ghsci.roi.GeoJSONSpec \| None` | `None` | optional inline GeoJSON polygon (when `kind="geojson"`) |
| `crs` | str | `"EPSG:4326"` | `"EPSG:4326"` (auto-reprojected for files) |
| `feature_type_id` | str | required | the registered region feature type |
| `source_record_ref` | str | `"project_region"` | `"project_region"` |

### Alternative ways to define the base region

`kind="bounds"`, `kind="file"`, `kind="place"`, `kind="wkt"`, and
`kind="geojson"` are **independent alternatives**. They aren't supposed to
give the same numerical result; you pick one based on whether your input is a
rectangle, a vector file, a geocodable place name, or inline geometry.

Validator enforces:
- `kind="bounds"` requires `bounds` (which carries `bbox` + `crs`)
- `kind="file"` requires `file`
- `kind="place"` requires `place`
- `kind="wkt"` requires `wkt`
- `kind="geojson"` requires `geojson`

Each kind rejects the other source fields.

### `ghsci.roi.FileSpec` fields

```python
FileSpec(
    path="/path/to/municipal_boundary.geojson",
    layer=None,                                # optional, multi-layer files
    where='name == "Las Palmas"',              # optional row filter (ghsci.roi._where)
    source_crs="EPSG:4326",                    # used only for CRS-less files
)
```

Auto-reprojects non-4326 inputs to EPSG:4326. Embedded file CRS metadata wins;
`source_crs` is only a fallback for files with no CRS metadata. The base region
polygon flows into the same downstream pipeline regardless of whether it came
from a bbox or a file.

### Urban-centre region recipe

To analyse an urban centre (e.g. a GHS-UCDB urban-centre polygon) rather than a
municipal boundary, there is **no separate clip step**: point `kind="file"` at
the urban-centre polygon with a `where` filter — the urban polygon IS the
region.

```python
FileSpec(
    path="/path/to/urban_centres.gpkg",
    where='UC_NM_MN.str.contains("Las Palmas")',
)
```

Note that the urban-centre polygon yields a smaller population than the
municipal boundary (e.g. for Las Palmas the municipal boundary gives ~401k,
while the urban-centre polygon gives ~333k region-level / ~315k grid-level).

---

## RasterGridLoader (general primitive)

**Use this when**: you have a raster (population, DEM, NDVI, LST, urban density, any rasterio-readable GeoTIFF) and want each pixel inside an upstream region to become a `grid_cell` feature with the pixel value as a per-cell observation.

Three explicit representations share one decoding and write contract: native raster
pixels, a project-local metric fishnet, and the governed canonical lattice.

| Knob | Type | Default | Recommended |
|---|---|---|---|
| `source_path` | str \| None | `None` (or `fetch`) | path to GeoTIFF (or use `fetch`) |
| `fetch` | PopulationFetchSpec \| None | `None` | auto-download (see "Population source modes") |
| `feature_type_id` | str | required | grid_cell type id |
| `region_record_ref` | str | `"project_region"` | `"project_region"` |
| `band` | int | `1` | `1` |
| `attribute_key` | str | `"raster_value"` | `"population_total"` / `"elevation_m"` / `"ndvi"` / etc. |
| `unit` | str | `"raster_unit"` | `"people"` / `"metres"` / `"index_-1_to_1"` / etc. |
| `nodata` | float \| None | `None` (use raster's) | `-200.0` for the GHS-POP nodata sentinel; else `None` |
| `pixel_inclusion` | Literal | `"intersect"` | `"intersect"` (area-weighted) or `"centroid"` |
| `min_intersection_pct` | float \| None | `None` | typically `None` or `0.5` (not applicable in centroid mode) |
| `threshold` | `Threshold` | `{enabled:false}` | `{enabled:false}`; set `{enabled:true, value:1.0}` to drop sub-threshold cells (applied in the ingestion Filter phase, not the pixel read) |
| `round_value` | bool | `False` | raster pixels only; allocated grids reject rounding. From `population.round_value`; `true` for `legacy_grid` |
| `resample_m` | float \| None | `None` | raster pixels only, counts only: resample with GDAL `sum` onto this cell size in `resample_crs` first (legacy GHSCI's grid; from `aggregation.resample_m`) |
| `resample_crs` | str \| None | `None` | resolver-injected `metric_crs`; unset → the region's local UTM CRS |
| `analysis_planar_fraction` | bool | `False` | resolver-owned from the methodology (`grid_cell_min_inside`): stamp `analysis_region_planar_fraction` on each cell |
| `planar_cell_area` | bool | `False` | resolver-owned from the methodology (`cell_area`): stamp `area_km2` with the planar area of the lattice cell in the grid's CRS |
| `exact_cell_bounds` | bool | `False` | resolver-owned from the methodology (`cell_bounds`): stamp `cell_bounds_m` and `cell_bounds_crs`, the cell's exact box in the grid's CRS |
| `grid_method` | Literal | threaded from `aggregation.method` (default `canonical`); `legacy_grid` threads as `"raster_pixels"` with `resample_m: 100` and `round_value: true` | `"canonical"` for the canonical grid, the default; `"metric_regular"` for a custom fishnet |
| `active_grid_name` | str \| None | `None` | required for canonical, e.g. `"g1_mollweide_100m"` |
| `dataset_id` | str \| None | `None` | certified preset identity; custom sources use `custom:<lowercase SHA-256>` |
| `value_semantics` | Literal \| None | `None` | canonical Phase 2 requires explicit `"count"` |

Metric and canonical modes reject raster-pixel inclusion/rounding controls. Canonical
mode additionally rejects enabled ingestion thresholds and density semantics. It emits a
complete lattice partition, runs local-zone plus global conservation audits, and
persists the allocation manifest on the ingestion run.

### Population source modes (upload vs auto-fetch)

For the **population** slot, the raster can be supplied three ways (mirrors OSM's
Mode A / Mode B). Set exactly one of `source_path` / `fetch`; the model validator
requires at least one.

| Mode | `sources.population` | What happens at apply |
|---|---|---|
| **Upload** | `preset: ghs_pop_2023a`, `params.source_path: <GeoTIFF>` | Reads the uploaded/server-side raster (current behaviour). |
| **WorldPop** | `preset: worldpop_r2025a`, `params.fetch: {provider: worldpop, variant: constrained\|unconstrained}` | Downloads the per-country 100 m GeoTIFF and windows the AOI. Constrained = R2025A (2015–2030); unconstrained = the 2000–2020 UN-adjusted release (certified as `worldpop_unadj_2000_2020`, not as R2025A). Needs the project country, or a study area that carries one. WorldPop is one raster per country with NoData outside the border, so a region that reaches a border also gets the neighbouring countries' rasters, found from the bundled Natural Earth 10m map-unit outlines (public domain; `scripts/build_country_boundaries.py` rebuilds `loaders/data/country_boundaries_ne_10m.parquet`) and mosaicked onto one grid without resampling. |
| **GHSL** | `preset: ghsl_ghs_pop_r2023a`, `params.fetch: {provider: ghsl}` | Downloads the covering GHSL 100 m World Mollweide tile(s) (1,000 km squares, the canonical grid's own lattice), mosaics + clips them without resampling. Year snaps to the nearest GHSL epoch. Global, no country. |

How the sources are read and allocated, per product, is in `POPULATION_SOURCES.md`.

Mechanics (Mode B): `RasterGridLoader.resolve_runtime_params` derives the AOI bbox
from the region the grid is built over and the grid itself (every cell that touches the region is covered), downloads via
`ghsci.loaders.builtins._population_fetch.fetch_population_raster` into the
content-addressed cache (`DeploymentConfig.cache.dir / population`, threaded as
`fetch_cache_dir`), and injects the local clip into `source_path` — so the rest of
the pipeline is identical to the upload path. The resolver injects `year` (from
`target_year`), `fetch_cache_dir`, and `fetch_country_alpha2`. WorldPop's server
ignores HTTP Range requests, so the whole country file (~90 MB) is downloaded once
and windowed locally; GHSL tiles are zips of a few MB to tens of MB (measured: Las
Palmas 3 MB, London 42 MB, Delhi 72 MB). Both are cached and shared across
re-applies and sibling projects. See `specs/loaders/raster_grid.md` §4.

### Output

For each pixel that survives the filters, the loader emits:
- One `grid_cell` feature: geometry = the pixel's densified EPSG:4326 footprint, `attributes_json` carrying `row`, `col`, `area_km2`, `acquisition_region_overlap_fraction` (planar, vs the buffered acquisition polygon — a diagnostic), `analysis_region_area_fraction` (geodesic, vs the unbuffered `project_region` — membership) and `analysis_region_overlap_fraction` (the share of the cell's population inside the unbuffered `project_region`, measured on the source pixels — P(cell ∩ region) ÷ P(cell) — the analytical quantity every regional population number is weighted by; for a one-pixel cell it equals the area fraction), plus `population_share_basis` (`"area"` for a cell that is one native source pixel, `"pixels"` for a multi-pixel cell, resampled ones included, which `RasterGridLoader.derive_columnar` restamps after a `resample_m` run; `CustomAreasLoader` reads it)
- Its value in one grid layer for the whole grid: the pixel value (optionally rounded), `attribute_key`/`unit` from params, `lineage_json` recording the source raster and band
- One `spatial_containment` relationship: region → pixel cell

### When to use this vs other loaders

| Goal | Use |
|---|---|
| "I have a raster, I want each pixel as a feature with its value" | **RasterGridLoader** (default population pipeline) |
| "I have a raster, I want one region-level total (zonal stats into existing polygons)" | a future `RasterZonalLoader` (deferred — not currently needed) |
| "I want population auto-downloaded for my region (WorldPop / GHSL)" | **RasterGridLoader** with a `fetch` spec — see "Population source modes" (GHSL fetch mosaics multi-tile distributions automatically) |

### Grid completeness

The grid is built **complete**: every populated pixel inside the region becomes
a `grid_cell` feature. Dropping sub-threshold cells is opt-in via the
`threshold` Filter knob (e.g. `{enabled:true, value:1.0}`); by default no cells
are dropped.

---

## NetworkLoader

Reads the OSM PBF and builds a routable pedestrian graph.

| Knob | Type | Default | Recommended |
|---|---|---|---|
| `feature_type_id` | str | required | network sentinel feature type |
| `region_record_ref` | str | `"project_region"` | `"project_region"` |
| `profile` | `"ghsci_pedestrian"`/`"walking"`/`"cycling"`/`"driving"` | `"ghsci_pedestrian"` | `"ghsci_pedestrian"` (published filter; the others are versioned OSMnx profiles) |
| `retain_all` | bool | `False` (largest comp) | `False` |
| `connection_threshold` | int \| None | `None` | `None` |
| `target_crs` | str | resolver-set from `metric_crs` | local UTM if available (set project `metric_crs`) |
| **`apply_osmnx_simplify`** (config: `simplify`) | bool | `True` | `True` |
| `builder_backend` | `legacy_osmnx_xml` / `columnar_v1` | `columnar_v1` | certified default; select legacy only for rollback |
| `fallback_to_legacy_on_compatibility_error` | bool | `False` | `False`; enable only when deployment policy accepts an explicitly recorded compatibility fallback |

> Configured via the typed top-level **`street_network`** section (profile,
> pedestrian_sample_model, simplify, retain_all, connection_threshold, builder_backend,
> fallback_to_legacy_on_compatibility_error), not a
> `network_overrides` dict. The `feature_type_id` / `region_record_ref` /
> `target_crs` rows are resolver-owned. The profile's concrete edge filters come
> from `network_profiles.NETWORK_PROFILES`. `pedestrian_sample_model` is mapped
> by the resolver to the SamplePointLoader's internal generation parameter; it
> does not affect generic grid accessibility.
>
> **Source freshness belongs to OsmLoader.** NetworkLoader always consumes the
> raw PBF, whether uploaded or selected/downloaded from an extract provider.
> Its SHA-256 and snapshot metadata enter artifact provenance and cache identity.
>
> The routing graph is the **simplified** graph (standard routable
> representation). NetworkLoader does **not** run
> `consolidate_intersections(rebuild_graph=True)` — that collapsed dense
> intersection clusters into a single super-node with straight radial
> connectors (a map "starburst" + corrupt routing topology). Intersection
> density is counted non-destructively by the accessibility density
> indicator (`intersection_count_tolerance_m`, `rebuild_graph=False`).

### Pipeline order

The default columnar pipeline removes XML and NetworkX construction while preserving
the same guarded truncate, simplify, final truncate, street-count, and
projection order. The PBF → sparse complete-way XML → OSMnx pipeline remains
available as the explicit legacy backend. See `specs/loaders/network.md`.

---

## Per-project override knobs

The derived loaders (which don't ingest external data, but derive from upstream
loaders) expose their knobs through **typed top-level config sections**, not
`*_overrides` dicts (the dicts were removed in the fast-follow). The resolver
maps each section's operator-facing fields into the matching loader's
`params_by_role`, and sets the resolver-owned keys (`feature_type_id`,
`region_record_ref`, `source_record_ref_prefix`, CRS pins, `target_year`,
internal sample model) itself — those are structurally absent from the
typed sections (`extra="forbid"`), so no key-stripping is needed.

| Config section | Forwards to | Operator-facing keys |
|---|---|---|
| `street_network` | `NetworkLoaderParams` + sample-model resolver mapping | `profile`, `pedestrian_sample_model`, `simplify`, `retain_all`, `connection_threshold`, `builder_backend`, `fallback_to_legacy_on_compatibility_error` (`intersection_count_tolerance_m` goes to the indicators) |
| `sample_points` | `SamplePointLoaderParams` | `interval_m`, `clip_to_grid_cells` |
| `poi` | `PoiLoaderParams` | `layer2_overlay_path` (additive destination overlay), `who_destinations_path`, `id_presets_dir` |
| `open_space` | `OpenSpaceLoaderParams` | `metric_crs` (resolver-wired; rest are defaults) |
| `urban_heat` | `HeatSeasonParams`, the two hot-season layers' params, `UrbanHeatLoaderParams` | `method` (`legacy_ee`, the default: legacy's method on Earth Engine; `legacy_open`: the same method on open copies of its data), `year` (the season's; empty = the latest hot season that has ended, up to `target_year`). `heat_season` decides the window, the year and the metric CRS (the region's UTM zone) once; the composites and `urban_heat` take them from it |

Accessibility/density parameters (`accessibility_distance_m`,
`density_buffer_m`, `intersection_count_tolerance_m`, …) are **not** loader knobs —
the accessibility computation is a set of scalar `direct` indicators, so they flow
through the indicator-parameter channel: per-slug `indicators.overrides` →
`indicator_params_by_slug` → `params_by_slug` →
`worker.run_indicator(parameters_json=…)`, the indicator-side analogue of
`params_by_role`. One thematic exception:
`street_network.intersection_count_tolerance_m` is *seeded* by
`indicator_params_by_slug` into every schedulable indicator whose parameters
model declares that field (the density producers + intersection covariates);
an explicit per-slug `indicators.overrides` entry wins over the seed. See
`10_INDICATOR_EXECUTION.md`.

`poi` is the **per-project seam for redefining which POIs count** without
editing packaged taxonomies or code: point it at a YAML overlay (declarative
`MatchExpression` rules). Overlay files are fingerprinted (`source_fingerprint`),
so a re-apply re-derives whenever the overlay changes. **Open space** has no
per-project seam — `OpenSpaceLoader` uses a fixed canonical definition
(`loaders/builtins/_open_space_def.py`); to change it, edit that module (the
definition is fingerprinted, so a re-apply re-derives). Full key lists are in
the per-loader specs under [`specs/loaders/`](specs/loaders/).

---

## Loader recipe ↔ indicator parameter

The loader recipe (this doc) and the indicator method are **orthogonal**
choices, and both default to the published methodology:

- **Loader side** — the knobs in this doc (e.g. `pixel_inclusion`, network
  simplify, `intersection_tolerance`) select the ingest behaviour. Set per
  loader in `ProjectConfig`.
- **Indicator side** — each slug's method is a parameter in
  `indicators.overrides[slug]`, defaulted to the published value
  (`scoring="binary"`, `formula="sum"`, `reference="within_city"`,
  `output="percent"`, `sample_point_snap="two_node_interpolation"`,
  `intersection_count_tolerance_m=12`).
  There is **one slug per metric** (see
  [`11_INDICATOR_CATALOG.md`](11_INDICATOR_CATALOG.md)).

So **out of the box the slugs already implement the published indicator
methodology**; the loader recipes here control the *ingest* (e.g. RasterGrid
`pixel_inclusion`, `round_value`, `threshold`; the Network knobs) independently.
Selecting an alternative indicator method is a per-slug override (e.g.
`{"sp_access_fresh_food_market_score": {"scoring": "soft_threshold"}}`).

The same loader-recipe choice applies to RegionLoader (bbox vs file
region), RasterGridLoader (metric-regular vs raster-pixels grid), and
NetworkLoader (with vs without simplify).
