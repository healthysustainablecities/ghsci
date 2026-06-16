# Legacy GHSCI v0 Parity — Configuration Reference

**Status:** living document. Every legacy-vs-modern algorithmic divergence
that has a configurable knob in v2 is listed below. Entries marked
**(not config)** require code changes; entries marked **(config)** flip via
typed top-level ``ProjectConfig`` sections — `street_network`, `sample_points`,
`poi` (and `region.buffer_m`) — or, for the accessibility distances/densities
(now indicators, not a loader), per-slug entries under `indicators.overrides`.
The former ``ProjectSources.*_overrides`` dicts were removed; the headings below
name the section + field (or the producer slug → param).

## How to read this document

Each entry has:

- **Knob**: full dotted path to the parameter
- **Modern v2 default**: what you get out-of-the-box
- **Legacy GHSCI v0 value**: what reproduces the published study
- **Impact**: which indicators it affects and by how much (measured on
  Las Palmas)
- **Trade-off**: why the modern default differs

The full legacy-parity stack for Las Palmas is encoded in
``scripts/run_las_palmas_apply.py``; copy that block to any project.

---

## Population grid construction (`RasterGridLoader`)

### `population.params.grid_method`

Three values:

| | `"raster_pixels"` (modern) | `"metric_regular"` (recommended legacy) | `"raster_pixels_in_target_crs"` (true legacy) |
|---|---|---|---|
| Algorithm | Vectorise pixels in raster's native CRS (Mollweide) | Build fishnet in `grid_crs`, area-weight pixels into cells | Reproject raster to `grid_crs`, then vectorise resulting pixels |
| Cell shape | ~100 m × ~88 m (Mollweide @ 28°N) | Exactly `grid_size_m × grid_size_m` | ~100 m × ~100 m (LAEA-aligned) |
| Pop assignment | Pixel value | Σ(pixel_value × area_fraction) per cell | Reprojected pixel value (nearest-neighbour) |
| Legacy fidelity | Lowest | Mid | Highest (matches `gdal.Translate + raster2pgsql` chain) |
| Required extra params | none | `grid_size_m`, `grid_crs` | `grid_crs` |
| **Las Palmas density indicators** | +6–17 % over legacy | ±10 % of legacy | mixed: intersection bit-exact, pop +13–17 % |
| **Las Palmas pop_walkability** | n/a (modern-only formula) | −3.6 % ✅ | −25.8 % ❌ |
| Trade-off | Simplest, fastest | Best overall balance | Best for intersection-only metrics |

**Recommendation:** start with `"metric_regular"` for legacy-parity work.
Switch to `"raster_pixels_in_target_crs"` only if intersection-related
indicators are your priority and you can accept the pop drift.

### `population.params.grid_size_m` (required when `grid_method="metric_regular"`)

Legacy: **100.0** m. Smaller values increase cell count quadratically. Match
the legacy study's cell size if reproducing published indicator values.

### `population.params.grid_crs` (required when `grid_method="metric_regular"`)

Legacy picks per-region. For European cities (Las Palmas, Madrid, Paris):
**EPSG:5635** (ETRS89-extended / LAEA Europe, equal-area). For other regions
use a local equal-area projection: e.g. EPSG:32733 / 32635 (UTM zones) or a
specific national grid.

### `population.params.pixel_inclusion`

| | Modern | Legacy |
|---|---|---|
| Value | `"intersect"` (any-overlap) | `"centroid"` (pixel centroid in region) |
| **Impact on total pop** | +5.7% over legacy (more boundary pixels included) | matches |

Note: only meaningful for `grid_method="raster_pixels"`.

### `population.params.resampling_method`

Only meaningful for `grid_method="raster_pixels_in_target_crs"` (controls
the `rasterio.warp.Resampling` algorithm used to reproject the raster
into `grid_crs` before vectorising).

| Value | Behaviour | Las Palmas `pop_nh_pop_density` vs legacy |
|---|---|---|
| `"nearest"` (default) | Each output pixel snaps to closest input pixel | **+13.2%** (Run 31) — preserves dense pixels, concentrates tail |
| `"average"` (recommended for parity) | Area-weighted mean of overlaps | **+11.0%** (Run 32) — smooths dense tail |
| `"sum"` | Per-output-pixel sum | For coarser target than source |
| `"bilinear"` / `"cubic"` | Spatial interpolation | Smooth-surface rasters (elevation/NDVI) |
| `"med"` / `"mode"` | Robust to outliers | Categorical / outlier-prone inputs |

**Recommendation:** for legacy parity with `raster_pixels_in_target_crs`,
use `"average"`. It eliminates the dense-tail over-count that drives
the remaining `pop_nh_pop_density` divergence; the +11% residual on
Las Palmas comes from grid tessellation, not resampling choice.

### `population.params.round_value`

Legacy: **True** (rounds raster value to int before threshold check).
Matches legacy ``pop_est = round(raw_pixel_value)``.

### `population.params.min_value_threshold`

Legacy: **1.0** (drops pixels with population < 1 person).
Matches legacy YAML ``pop_min_threshold: 1``.

---

## Network construction (`NetworkLoader`)

### `street_network.reader`

| | Modern | Legacy |
|---|---|---|
| Value | `"pyrosm"` | `"overpass"` |
| Data source | Local PBF | Overpass API (online) |
| Reproducibility | Bit-exact across re-runs (pinned to PBF bytes) | Subject to Overpass mirror state |
| **Trade-off** | Airgapped-deploy compatible; mirror-immune | Bit-exact match to legacy if combined with `overpass_date` |

### `street_network.overpass_date`

Used only when `reader="overpass"`. ISO-8601 timestamp; legacy Las Palmas:
**`"2023-02-21T00:00:00Z"`** (PBF snapshot date).

### `street_network.overpass_filter_override`

When `reader="overpass"`. Legacy Boeing & Higgs 2022 walk regex:

```
["highway"]["area"!~"yes"]
["highway"!~"motor|proposed|construction|abandoned|platform|raceway"]
["foot"!~"no"]["service"!~"private"]["access"!~"private"]
```

### `street_network.edge_filter_overrides`

When `reader="pyrosm"` (default). Override pyrosm's default `walking`
exclude list to match legacy:

| | Modern (pyrosm default) | Legacy walk filter |
|---|---|---|
| Excludes | `cycleway, motor, …` | `motor, motorway, motorway_link, proposed, construction, abandoned, platform, raceway` |
| Keeps | — | `cycleway` (pedestrians walk on them) |

### `region.buffer_m`

| | Modern | Legacy |
|---|---|---|
| Value | `0` | `1600` |
| Effect | Use raw urban polygon | Buffer urban polygon by 1.6 km in `target_crs` before network extraction |
| **Caveat** | none | Pair with `sample_points.clip_to_grid_cells=True` |

### `street_network.intersection_tolerance_m` — **removed**

This knob (and the `osmnx.consolidate_intersections(rebuild_graph=True)` it
drove) was **removed**. Rebuilding the routable graph by consolidation
collapsed dense intersection clusters into a single super-node with straight
radial connectors — the map "starburst" artifact and a corrupt routing
topology — with no legacy basis: legacy GHSCI v0 runs consolidate **with
`rebuild_graph=False`** (for the intersection point count only) and never
rebuilds the routable graph. v2 now matches that: routing is on the simplified
graph; the intersection-density count lives in the density indicators'
`intersection_count_tolerance_m` param (`rebuild_graph=False`).

### `street_network.simplify`

| | Modern (default) | Legacy |
|---|---|---|
| Value | `True` | `True` |
| Effect | Collapse degree-2 chains into edge geometry (standard routable graph) | same |

`simplify=True` is now the default — the standard routable representation,
which also matches legacy. Set `False` only for raw shape-vertex topology.

### `street_network.retain_all`

Legacy: **False**. Keeps only the largest weakly-connected component.

---

## Sample points (`SamplePointLoader`)

### `sample_points.interval_m`

Legacy: **30.0** m. Same as v2 default.

### `sample_points.clip_to_grid_cells`

| | Modern | Legacy |
|---|---|---|
| Value | `False` | `True` |
| Effect | Emit sample points along every network edge | Drop points outside the grid_cell set (urban polygon) |

**Critical when paired with `region.buffer_m`**: the buffer extends the
network into suburbs; without clipping, suburban sample points dilute the
within-city z-score in `pop_walkability` (saw −58% wrong-direction error
during this session before adding this knob).

---

## Accessibility / Family-2 density (accessibility **indicators**)

Accessibility is no longer a loader — the nearest-destination distances and
neighbourhood densities are scalar `direct` indicators
(`src/ghsci/indicators/builtins/accessibility.py`). Their knobs are
**per-indicator parameters** set under `indicators.overrides[<slug>]`, not a
shared config section. The relevant producer slugs:

- **Distance producers** — `sp_distance_<destination>_m`
  (params: `DistanceProducerParams` — `accessibility_distance_m`,
  `sample_point_snap`).
- **Density producers** — `sp_local_nh_avg_pop_density` /
  `sp_local_nh_avg_intersection_density`
  (params: `DensityProducerParams` — `density_buffer_m`, `density_formula`,
  `intersection_count_tolerance_m`, `sample_point_snap`).

### `sp_local_nh_avg_*_density` → `density_formula`

| | Modern | Legacy |
|---|---|---|
| Value | `"network_buffer_sum"` | `"unique_cell_mean"` |
| Formula | `Σ(reachable_node_attribute) / (π·buffer_km²)` | `mean(per-cell-density of reached cells)` |
| **Impact** | ~55% of legacy magnitude on Las Palmas | Matches legacy formula |
| Trade-off | Strictly proportional to network-reachable area | Spatially-averaged density, network-distance-weighted |

Reproduces legacy `_11_neighbourhood_analysis.py:109-130`:

```python
grid.loc[unique(reached_cells), nh_fields].mean()
```

### `sp_local_nh_avg_*_density` → `intersection_count_tolerance_m`

| | Modern | Legacy |
|---|---|---|
| Value | `None` (count degree-≥3 nodes) | `17` (cluster centroids) |
| Algorithm | `degree(n) >= 3` per node | `consolidate_intersections(tolerance, rebuild_graph=False)` cluster count |

**Why 17 not 12** (legacy default): pyrosm-vs-osmium reader drift —
calibrated empirically for Las Palmas. For other cities, sweep
12 ≤ tol ≤ 25 and pick the value that lands closest to legacy's
`Intersections` count.

### `sp_distance_<destination>_m` → `accessibility_distance_m`

Legacy: **500.0** m for binary access scores; **1000.0** m for density
indicators. The distance producers default to **1500.0** m search radius
(kept higher to give the soft-threshold scorers room to decay).

### `sp_local_nh_avg_*_density` → `density_buffer_m`

Legacy: **1000.0** m. v2 default same. (Legacy `neighbourhood_distance`).

---

## GTFS / Public transit (`GtfsLoader`)

### `gtfs[0].params.representative_date`

Legacy Las Palmas: **`"20230503"`** (mid-window weekday inside the
service period `20230405..20230605`). Use a typical midweek date.

### `gtfs[0].params.threshold_class`

| | Modern (WHO Healthy Cities) | Legacy (Boeing & Higgs 2022) |
|---|---|---|
| Value | `"frequent_20"` | `"frequent_30"` |

### `gtfs[0].params.legacy_no_direction_split`

| | Modern (Conveyal R5) | Legacy |
|---|---|---|
| Value | `False` | `True` |
| Effect | Per-direction headway split | Single headway per stop (legacy paper convention) |

---

## Open spaces (`OpenSpaceLoader`)

**Not yet config**: legacy uses a complex multi-criteria SQL filter
spanning ~12 OSM tag keys with dozens of value exclusions
(`/global-indicators/process/configuration/templates/osm_open_space.yml`).
v2 currently uses a simpler tag predicate. On Las Palmas this gives ~+22%
on `pop_pct_access_500m_public_open_space_any_score__legacy`.

Future config knob (TBD): `open_space.tag_predicates`
accepting the same multi-key dictionary legacy uses, applied in the
loader. ~50-100 LOC implementation, single-loader scope.

---

## What's currently NOT reproducible without code changes

Documented for honesty:

- **OSM snapshot drift**: Overpass mirrors may return different bytes than
  what legacy got at the published date. Combine `overpass_date` with
  Overpass mirror selection if absolute bit-parity matters.
- **rasterstats vs custom area-weight implementation**: v2 uses shapely
  STRtree intersection for area-weighting; legacy uses `rasterstats.zonal_stats`
  via PostGIS. Both compute `Σ(value × area_fraction)` but may differ in
  floating-point rounding at boundary pixels (sub-1% effect).
- **Grid origin alignment**: v2's metric_regular fishnet origin snaps to
  multiples of `grid_size_m`; legacy's "grid" is reprojected raster pixels,
  origin determined by the raster reprojection grid. ~7% pop-total
  divergence from this.

---

## Recommended profile presets

### Modern v2 (default)

Everything as default. Pixels-as-cells, no buffer, sum-over-disc density.

### Legacy GHSCI v0 parity (Las Palmas-calibrated)

The data sources and the typed parity sections are siblings on `ProjectConfig`
(the full runnable stack is in `scripts/run_las_palmas_apply.py`):

```python
ProjectConfig(
    # … name / metric_crs / target_year / country …
    region=RegionFromFile(
        # … path / source_crs …
        buffer_m=1600,                          # was network_overrides.region_buffer_m
    ),
    street_network=StreetNetworkConfig(
        simplify=True,                          # default; standard routable graph
        edge_filter_overrides=[                 # was network_walk_excludes
            "motor", "motorway", "motorway_link",
            "proposed", "construction", "abandoned",
            "platform", "raceway",
        ],
    ),
    sample_points=SamplePointsConfig(clip_to_grid_cells=True),
    indicators=IndicatorSettings(
        # accessibility is indicators now — knobs are per-slug overrides
        overrides={
            "sp_local_nh_avg_pop_density": {
                "density_formula": "unique_cell_mean",
                "intersection_count_tolerance_m": 17,   # calibrate per-city
            },
            "sp_local_nh_avg_intersection_density": {
                "density_formula": "unique_cell_mean",
                "intersection_count_tolerance_m": 17,
            },
        },
    ),
    sources=ProjectSources(
        population=SourceSelection(
            loader="ghs_pop_loader",
            params={
                "source_path": "/path/to/raster.tif",
                "pixel_inclusion": "centroid",
                "round_value": True,
                "min_value_threshold": 1.0,
                "grid_method": "metric_regular",
                "grid_size_m": 100.0,
                "grid_crs": "EPSG:5635",  # change per-region
            },
        ),
        osm=...,
        gtfs=[SourceSelection(
            loader="gtfs_loader",
            params={
                "source_path": ".../feed.zip",
                "representative_date": "20230503",  # change per-city
                "threshold_class": "frequent_30",
                "legacy_no_direction_split": True,
            },
        )],
    ),
)
```

Achieves 5 of 8 region indicators bit-exact (≤5%) and 8 of 8 within ±10%
on Las Palmas.

### Bit-exact Overpass mode (online, slower)

Same as above but set on `street_network`:

```python
reader="overpass",
overpass_date="2023-02-21T00:00:00Z",        # match published study date
overpass_filter_override=None,                # uses legacy walk regex
```

Trades 4 of 8 → 3 of 8 bit-exact on Las Palmas (the Overpass network
shrinks fresh_food_market reach), but matches legacy's reader exactly.

---

## How to add a new legacy-parity knob

1. Identify the divergence: read the relevant legacy `process/subprocesses/_NN_*.py`
   and the corresponding v2 loader/kernel.
2. Add a typed field to the loader's `*Params` class with:
   - Modern default that documents v2's current behavior
   - Doc string explaining the legacy value and trade-off
   - Validator if interaction constraints exist
3. Branch in the loader's algorithm on the field.
4. Expose it as an **operator-facing field on the matching typed config
   section** (`street_network` / `sample_points` / `poi`, in
   `src/ghsci/settings/`) for a *loader* knob, **or** as a field on the
   indicator's `parameters` model (set via `indicators.overrides[<slug>]`) for an
   *accessibility-indicator* knob. Resolver-owned plumbing (CRS pins, ids) is
   *not* a config field — the resolver sets it directly.
5. Wire it through the matching channel: a loader knob maps into `params_by_role`
   in the resolver's `_wire_osm_chain` (a one-line assignment; no protected-key
   filtering — typed sections structurally cannot carry resolver-owned keys); an
   indicator knob flows automatically via `indicator_params_by_slug`
   (`indicators.overrides[slug]` overlaid on the producer's parameter defaults).
6. Add a unit test that exercises both branches.
7. Document the knob in this file with the same table format.

Schema baseline regeneration after any field added to `ProjectSources`:

```bash
python3 -c "
import json
from ghsci.settings import ProjectConfig
print(json.dumps(ProjectConfig.model_json_schema(), indent=2, sort_keys=True))
" > tests/fixtures/project_config_schema_baseline.json
```
