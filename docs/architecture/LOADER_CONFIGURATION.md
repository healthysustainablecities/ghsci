# Loader configuration reference

Single-page reference for the loaders' configurable knobs, the
**modern v2 default** vs **legacy v0 reproduction** recipes, and the
trade-offs each knob expresses. Generated and maintained alongside
the M10.6.4 parity work; if a loader gains a new knob, document it
here.

> **Per-loader normative specs.** This page focuses on the parity-sensitive
> ingestion loaders (Region, RasterGrid, Grid, Network) and their modern-vs-legacy
> recipes. The **complete, normative parameter contract for every builtin loader**
> — including OSM, POI, OpenSpace, SamplePoint, and GTFS — lives in
> [`specs/loaders/<integration_role>.md`](specs/loaders/) (kept in sync with code by
> `tests/unit/test_loader_spec_parity.py`). Per-project override knobs for the
> derived loaders are summarized in "Per-project override knobs" below.

## Why two recipes per loader?

The v2 codebase reproduces legacy v0 numbers when configured for it,
and runs the modern v2 contract by default. Both behaviours coexist
because:

- **Modern v2** picks the geospatial-correct algorithm for each step
  (e.g. exactextract zonal stats with area-weighted partial-pixel
  inclusion, pyrosm's full-topology graph). New analyses should use
  modern.
- **Legacy v0** matches the published 25-city Liu et al. 2022 study
  outputs. Reproduction matters for backwards-comparison and for
  re-running historical analyses.

The architecture's "duplicate where there's actual divergence" rule
maps each Pydantic knob 1:1 to a formula choice. Indicator slugs
encode the formula via the `__legacy` suffix; loader knobs select
which upstream the indicator binds to.

---

## RegionLoader

Defines the project's study region polygon.

| Knob | Type | Default | Modern recipe | Legacy recipe |
|---|---|---|---|---|
| `kind` | str | `"bounds"` | `"bounds"` | `"file"` |
| `bounds` | `ghsci.roi.BoundsSpec \| None` | `None` | a tight `bbox` over study area | `None` (use file) |
| **`file`** | `ghsci.roi.FileSpec \| None` | `None` | `None` | set to municipal-boundary polygon file |
| `place` | `ghsci.roi.PlaceSpec \| None` | `None` | optional place-name boundary | `None` |
| `wkt` | `ghsci.roi.WKTSpec \| None` | `None` | optional inline WKT polygon | `None` |
| `geojson` | `ghsci.roi.GeoJSONSpec \| None` | `None` | optional inline GeoJSON polygon | `None` |
| `crs` | str | `"EPSG:4326"` | `"EPSG:4326"` | `"EPSG:4326"` (auto-reprojected for files) |
| `feature_type_id` | str | required | the registered region feature type | same |
| `source_record_ref` | str | `"project_region"` | `"project_region"` | `"project_region"` |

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
    where='name == "Las Palmas"',              # optional pandas .query()
    source_crs="EPSG:4326",                    # used only for CRS-less files
)
```

Auto-reprojects non-4326 inputs to EPSG:4326. Embedded file CRS metadata wins;
`source_crs` is only a fallback for files with no CRS metadata. The base region
polygon flows into the same downstream pipeline regardless of whether it came
from a bbox or a file.

### Legacy urban-intersection recipe

Legacy v0's `urban_intersection: true` (clip the study region to a GHS-UCDB
urban centre) is reproduced **without a separate clip step**: point
`kind="file"` at the urban-centre polygon with a `where` filter — the urban
polygon IS the region.

```python
FileSpec(
    path="/path/to/urban_centres.gpkg",
    where='UC_NM_MN.str.contains("Las Palmas")',
)
```

**Las Palmas measured impact**: the municipal boundary gives ~401k; the
urban-centre polygon gives ~333k (region-level) / ~315k (grid-level),
matching the legacy reference.

---

## RasterGridLoader (general primitive)

**Use this when**: you have a raster (population, DEM, NDVI, LST, urban density, any rasterio-readable GeoTIFF) and want each pixel inside an upstream region to become a `grid_cell` feature with the pixel value as a per-cell observation.

Modern raster-vector pattern: cells = pixels. No artificial grid construction, no centroid sampling against a misaligned grid, no CRS-distortion area mismatch. Single raster read, single reprojection step (pixel polygon → EPSG:4326 storage).

| Knob | Type | Default | Modern recipe | Legacy GHS-POP recipe |
|---|---|---|---|---|
| `source_path` | str \| None | `None` (or `fetch`) | path to GeoTIFF | path to GHS-POP GeoTIFF |
| `fetch` | PopulationFetchSpec \| None | `None` | — (set `source_path`) | auto-download (see "Population source modes") |
| `feature_type_id` | str | required | grid_cell type id | same |
| `region_record_ref` | str | `"project_region"` | `"project_region"` | `"project_region"` |
| `band` | int | `1` | `1` | `1` |
| `attribute_key` | str | `"raster_value"` | `"elevation_m"` / `"ndvi"` / etc. | `"population_total"` |
| `unit` | str | `"raster_unit"` | `"metres"` / `"index_-1_to_1"` / etc. | `"people"` |
| `nodata` | float \| None | `None` (use raster's) | `None` | `-200.0` (legacy GHS-POP sentinel) |
| `pixel_inclusion` | Literal | `"intersect"` | `"intersect"` | `"centroid"` (legacy convention) |
| `min_intersection_pct` | float \| None | `None` | typically `None` or `0.5` | not applicable in centroid mode |
| `min_value_threshold` | float \| None | `None` | `None` | `1.0` (legacy `pop_min_threshold`) |
| `round_value` | bool | `False` | `False` | `True` (legacy `pop_est = round(pixel)`) |

### Population source modes (upload vs auto-fetch)

For the **population** slot, the raster can be supplied three ways (mirrors OSM's
Mode A / Mode B). Set exactly one of `source_path` / `fetch`; the model validator
requires at least one.

| Mode | `sources.population` | What happens at apply |
|---|---|---|
| **Upload** | `preset: ghs_pop_2023a`, `params.source_path: <GeoTIFF>` | Reads the uploaded/server-side raster (current behaviour). |
| **WorldPop** | `preset: worldpop_r2025a`, `params.fetch: {provider: worldpop, variant: constrained\|unconstrained}` | Downloads the per-country 100 m GeoTIFF and windows the AOI. Constrained = R2025A (2015–2030); unconstrained = 2000–2020. Needs `project.country`. |
| **GHSL** | `preset: ghsl_ghs_pop_r2023a`, `params.fetch: {provider: ghsl}` | Downloads the covering GHSL 3 arc-second (~90 m) 10°×10° tile(s), mosaics + clips. Year snaps to the nearest GHSL epoch. Global, no country. |

Mechanics (Mode B): `RasterGridLoader.resolve_runtime_params` derives the AOI bbox
from the resolved (unbuffered) region, downloads via
`ghsci.loaders.builtins._population_fetch.fetch_population_raster` into the
content-addressed cache (`DeploymentConfig.cache.dir / population`, threaded as
`fetch_cache_dir`), and injects the local clip into `source_path` — so the rest of
the pipeline is identical to the upload path. The resolver injects `year` (from
`target_year`), `fetch_cache_dir`, and `fetch_country_alpha2`. WorldPop's server
ignores HTTP Range requests, so the whole country file (~90 MB) is downloaded once
and windowed locally; GHSL tiles are ~6 MB each. Both are cached and shared across
re-applies and sibling projects. See `specs/loaders/raster_grid.md` §4.

### Output

For each pixel that survives the filters, the loader emits:
- One `grid_cell` feature: geometry = pixel polygon (reprojected to EPSG:4326), `attributes_json` carrying `row`, `col`, `area_intersection_pct`
- One observation: `value_numeric` = pixel value (optionally rounded), `attribute_key`/`unit` from params, `lineage_json` recording source raster + band + (row, col)
- One `spatial_containment` relationship: region → pixel cell

### When to use this vs other loaders

| Goal | Use |
|---|---|
| "I have a raster, I want each pixel as a feature with its value" | **RasterGridLoader** (default population pipeline) |
| "I have a raster, I want one region-level total (zonal stats into existing polygons)" | a future `RasterZonalLoader` (deferred — not currently needed) |
| "I want a synthetic grid (admin grid, sample-point bins) NOT derived from a raster" | `GridLoader` |
| "I want population auto-downloaded for my region (WorldPop / GHSL)" | **RasterGridLoader** with a `fetch` spec — see "Population source modes" (GHSL fetch mosaics multi-tile distributions automatically) |

### Las Palmas measured behaviour (M10.6.4)

Recipe: legacy GHS-POP (`pixel_inclusion="centroid"`, `round_value=True`, `min_value_threshold=1.0`):

| Metric | v2 RasterGridLoader | Legacy reference | Δ |
|---|---:|---:|---|
| Cells | 4,540 | 3,821 | +18.8% |
| Pop sum | 351,879 | 315,122 | +11.7% |

The +18.8% / +11.7% **isn't a RasterGridLoader bug**. v2 captures every populated raster pixel in the urban-centre region. Legacy applies an *additional* downstream filter — `urban_sample_point_count >= 1` — which drops cells that have population but no walkable-network coverage (gated communities, industrial zones, water-adjacent areas). Math check: legacy 315,122 + extras 36,757 = v2 351,879 exactly. The 719 extra cells are populated-but-unwalkable.

For exact legacy parity at this layer, a downstream "filter cells by sample-point coverage" step needs the OSM/network pipeline loaded. Independent concern from rasterizing pixels.

---

## GridLoader

Tessellates a region into synthetic grid cells (NOT derived from a raster). Use for admin grids, sample-point bins, visualization grids.

| Knob | Type | Default | Modern recipe | Legacy recipe |
|---|---|---|---|---|
| `cell_size_deg` | float \| None | `None` | `0.001` (≈100 m at equator) | `None` (use metric) |
| **`cell_size_m`** | float \| None | `None` | `None` (use degrees) | `100.0` |
| **`metric_crs`** | str \| None | `None` | `None` | local LAEA / UTM (e.g. `"EPSG:5635"`) |
| `feature_type_id` | str | required | grid_cell type | same |
| `region_record_ref` | str | `"project_region"` | `"project_region"` | `"project_region"` |
| `source_record_ref_prefix` | str | `"cell"` | `"cell"` | `"cell"` |
| **`min_intersection_pct`** | float \| None | `None` | `None` (keep every touching cell) | `0.1` (drop boundary-only) |

### Mode selection

- **Degree mode** (`cell_size_deg` set): tessellate the bbox in
  WGS84 degrees. Cells are exactly square in degrees but distort
  with latitude. Modern v2 default.
- **Metric mode** (`cell_size_m` + `metric_crs` set): reproject
  region to `metric_crs`, tessellate in metric squares, reproject
  cells back to EPSG:4326 for storage. Each cell is exactly
  `cell_size_m × cell_size_m` ground truth. Required for legacy
  parity (legacy uses 100 m metric).

Validator enforces exactly one of `cell_size_deg` / `cell_size_m`;
metric mode requires `metric_crs`.

### `min_intersection_pct`

Drops cells whose intersection with the region covers less than
the threshold of the cell's total area. Reproduces legacy SQL
filter: `ST_Area(ST_Intersection(cell, region)) / ST_Area(cell) >= 0.1`.

Every cell carries `attributes_json["area_intersection_pct"]`
regardless of whether the filter is active — downstream consumers
can do their own filtering.

---

## NetworkLoader

Reads the OSM PBF and builds a routable pedestrian graph.

| Knob | Type | Default | Modern recipe | Legacy recipe |
|---|---|---|---|---|
| `feature_type_id` | str | required | network sentinel feature type | same |
| `region_record_ref` | str | `"project_region"` | `"project_region"` | `"project_region"` |
| `profile` | `"walking"`/`"cycling"`/`"driving"` | `"walking"` | `"walking"` | `"walking"` |
| `retain_all` | bool | `False` (largest comp) | `False` | `False` |
| `connection_threshold` | int \| None | `None` | `None` | `None` |
| `target_crs` | str | resolver-set from `metric_crs` | local UTM if available | `EPSG:3857` (set project `metric_crs`) |
| **`apply_osmnx_simplify`** (config: `simplify`) | bool | `True` | `True` | `True` |

> Configured via the typed top-level **`street_network`** section (profile,
> origin_model, simplify, retain_all, connection_threshold, reader), not a
> `network_overrides` dict. The `feature_type_id` / `region_record_ref` /
> `target_crs` rows are resolver-owned. The profile's concrete edge filters come
> from `network_profiles.NETWORK_PROFILES`. `origin_model` is forwarded by the
> resolver into `sample_points` params (the SamplePointLoader generation path).
>
> **`reader="overpass"` without `overpass_date` pins the first apply's graph.**
> The overpass reader has no `source_fingerprint` (no local bytes to hash;
> fingerprinting must not hit the network), so the idempotency key is built
> from params + upstream ids alone — a dateless config yields the same key on
> every apply, and a re-apply months later silently reuses the original graph
> instead of re-querying current Overpass. Set `overpass_date` (changing it
> forces a rebuild) or use `reader="pyrosm"` (the PBF bytes are fingerprinted)
> for reproducibility/refresh.
>
> The routing graph is the **simplified** graph (standard routable
> representation). NetworkLoader does **not** run
> `consolidate_intersections(rebuild_graph=True)` — that collapsed dense
> intersection clusters into a single super-node with straight radial
> connectors (a map "starburst" + corrupt routing topology). Intersection
> density is counted non-destructively by the accessibility density
> indicator (`intersection_count_tolerance_m`, `rebuild_graph=False`).

### Pipeline order

The pipeline is documented in `NetworkLoader`'s class docstring;
every step is gated on a parameter so configurations compose. Knobs
are independent booleans/values rather than enums so combinations
are unambiguous.

### Reader-level parity note (Las Palmas, legacy = 14,617 nodes / 20,739 edges)

With the default simplified pipeline, the residual node/edge-count
gap vs legacy is a **reader-level** difference (pyrosm includes
nodes osmium discards), not a pipeline knob. Closing it would require another
reader (e.g. pyosmium) behind the existing `pbf_reader` knob (deferred).

### Reader alternatives evaluated (M10.6.4)

- **QuackOSM** — feature extractor, not graph builder. No exposed
  per-segment OSM node IDs; synthesized IDs prevent feature-id
  parity. Best config produced +0.7% edges / +16.5% nodes; node
  IDs synthetic. Not worth shipping.
- **pyosmium** — low-level libosmium binding, gives raw node refs.
  Substantially more adapter code than pyrosm; tracked as a
  future `pbf_reader` option if feature-id parity becomes
  required.

---

## Per-project override knobs

The derived loaders (which don't ingest external data, but derive from upstream
loaders) expose their knobs through **typed top-level config sections**, not
`*_overrides` dicts (the dicts were removed in the fast-follow). The resolver
maps each section's operator-facing fields into the matching loader's
`params_by_role`, and sets the resolver-owned keys (`feature_type_id`,
`region_record_ref`, `source_record_ref_prefix`, CRS pins, `target_year`,
`origin_model`) itself — those are structurally absent from the
typed sections (`extra="forbid"`), so no key-stripping is needed.

| Config section | Forwards to | Operator-facing keys |
|---|---|---|
| `street_network` | `NetworkLoaderParams` | `profile`, `origin_model`, `simplify`, `retain_all`, `connection_threshold` |
| `sample_points` | `SamplePointLoaderParams` | `interval_m`, `clip_to_grid_cells` |
| `poi` | `PoiLoaderParams` | `layer2_overlay_path` (additive destination overlay), `who_destinations_path`, `id_presets_dir` |
| `open_space` | `OpenSpaceLoaderParams` | `metric_crs` (resolver-wired; rest are defaults) |

The `accessibility` config section (`density_formula`, `accessibility_distance_m`,
`density_buffer_m`, `intersection_count_tolerance_m`) is **not** a loader knob — the
accessibility computation is a set of scalar `direct` indicators, so the resolver
maps that section onto the producer indicator slugs via the indicator-parameter
channel (`accessibility_params_by_slug` → `params_by_slug` →
`worker.run_indicator(parameters_json=…)`), the indicator-side analogue of
`params_by_role`. See `10_INDICATOR_EXECUTION.md`.

`poi` is the **per-project seam for redefining which POIs count** without
editing packaged taxonomies or code: point it at a YAML overlay (declarative
`MatchExpression` rules). Overlay files are fingerprinted (`source_fingerprint`),
so a re-apply re-derives whenever the overlay changes. **Open space** has no
per-project seam — `OpenSpaceLoader` uses a fixed legacy GHSCI v0 definition
(`loaders/builtins/_open_space_def.py`); to change it, edit that module (the
definition is fingerprinted, so a re-apply re-derives). Full key lists are in
the per-loader specs under [`specs/loaders/`](specs/loaders/).

---

## Slug → loader-config mapping

Each `__legacy` indicator slug expects its upstream loader to be
configured with the legacy recipe. Each modern slug expects modern.

### Family 1 — per-sample-point access scores (8 slugs)

| Indicator slug | Loader recipe expected |
|---|---|
| `sp_access_*__legacy` (8 destinations) | Network: legacy recipe |
| `sp_access_*` (modern) | Network: modern recipe |

### Family 2 — neighbourhood density (3 slugs, all singular — no `__legacy` variants)

| Slug | Notes |
|---|---|
| `sp_local_nh_avg_pop_density` | Singular: modern formula = legacy formula |
| `sp_local_nh_avg_intersection_density` | Singular |
| `population_per_sqkm` | Singular |

### Family 3 — composites (3 pairs)

| Indicator slug | Loader recipe expected |
|---|---|
| `sp_daily_living_score__legacy` | Family 1 legacy upstreams |
| `sp_walkability_index__legacy` | Family 1 legacy + Family 2 (singular) |
| `sp_access_pt_any_score__legacy` | OSM-PT + GTFS-PT legacy upstreams |

### Family 4 — grid-cell aggregations (5 slugs)

| Indicator slug | Population loader recipe |
|---|---|
| `pct_access_500m_*__legacy` (4) | Family 1 legacy SP scores |
| `local_walkability__legacy` | Family 3 legacy SP walkability |

### Family 5 — city-level pop-weighted means (3 slugs)

| Indicator slug | Population loader recipe |
|---|---|
| `pop_pct_access_500m_*__legacy` (2) | RasterGridLoader (`pixel_inclusion="centroid"`, `round_value=True`, `min_value_threshold=1.0`) + Family 4 legacy grids |
| `pop_walkability__legacy` | RasterGridLoader (centroid recipe) + local_walkability__legacy |

---

## Two-source pattern (legacy + modern coexisting)

A `ProjectConfig` can declare two parallel raster-grid sources in
the same project, one per indicator family. Both run on the same
raster; only the loader knobs differ:

```toml
[loaders.population_legacy]
loader = "RasterGridLoader"
pixel_inclusion = "centroid"
round_value = true
min_value_threshold = 1.0
# bound by indicators with __legacy slugs

[loaders.population_modern]
loader = "RasterGridLoader"
pixel_inclusion = "intersect"
# (raw float per-pixel values; no threshold)
# bound by indicators with modern slugs
```

Each indicator binds to whichever source matches its expectations.

The same pattern applies to RegionLoader (bbox vs file region),
GridLoader (legacy metric vs modern degree — for synthetic non-raster
grids), and NetworkLoader (with vs without simplify).

---

## Parity validation status (M10.6.4)

| Layer | Coverage | Result |
|---|---|---|
| Indicator formulas | 19/19 `__legacy` slugs validated against legacy reference | 100% pass — kernels are 1:1 with legacy v0 |
| Population (centroid_sample) | Algorithm-level | 96.3% cells exact; total -0.23% |
| Population (exactextract) | Algorithm-level | -6.4% (intentional divergence; modern method) |
| Population end-to-end | Full chain | +16% — RegionLoader bbox-only limit (xfail) |
| Network nodes | Real PBF | +9.2% (xfail; pyrosm reader limit) |
| Network edges | Real PBF | -3.8% (xfail) |

5 xfails total, all with measured numbers documenting structural
gaps. The kernel formulas are correct; the residual end-to-end gap
traces to the `kind="file"` RegionLoader path being deferred and
the pyrosm-vs-osmium reader difference.
