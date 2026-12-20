# Urban-heat inputs as map layers — design

Date: 2026-12-20. Status: approved approaches (owner, this date); builds on
`feat/indicator-display-compute` (per-project shown/hidden/off), so implementation
starts from `main` once that branch has merged.

## Intent

The Analysis indicator list should hold results only. The ten inputs of the urban heat
vulnerability index (GUHVI) are data a source supplies, not results; they belong with
Population in the map's layers section. The owner wants the definition of "indicator"
written in the code, so this distinction is a rule, not a one-off clean-up.

## The definition (adopted)

Backed by a sourced review (SDMX / Eurostat / OECD-JRC comparability test; GCOS lists
LST and albedo as Essential Climate Variables; Turner et al. 2025 call GUHVI's ten
layers "inputs"; SDG 11.6.2 is a population-weighted mean; legacy's
`output_data_dictionary.csv` separates study-region statistics from indicator
estimates). Report: side-session notes, `reports/Indicator definition for GHSCI.md`.

> An indicator is a named, documented summary measure of a health- or
> sustainability-relevant aspect of a city, computed by a stated method from data for a
> reporting unit (a grid cell, an area or the region) and expressed so values compare
> across units and cities (a rate, share, density, distance, weighted mean or score).
> Input layers, denominators and study-region facts are data or context, even when
> stored per grid cell. Data is shown as a map layer, not listed as an indicator.

Written into the `IndicatorSpec` docstring (`src/ghsci/indicators/decorator.py`) and at
the top of `docs/architecture/08_INDICATOR_AUTHORING.md`. No automated check: the
index and sub-indices also republish loader-written values, so an input-shape check
cannot tell results from inputs without moving the heat scoring out of the loader.

## Goals

1. Delete the ten heat-input indicators (`HEAT_INPUTS` in
   `indicators/builtins/urban_heat.py`) and every rollup generated from them, except
   the population-weighted land surface temperature.
2. Keep `pop_urban_heat_land_surface_temp_c` (region) and
   `area_pop_urban_heat_land_surface_temp_c` (custom area) as indicators, now reading
   the grid layer `lst_c` directly instead of the deleted grid indicator. Same slugs,
   same values.
3. All ten inputs are selectable map layers in the urban-heat group.
4. Downloads still carry all ten per-cell values.
5. The PDF report keeps both land-surface-temperature maps.
6. The LST metric keeps its key `urban_heat_land_surface_temp_c` (owner, 2026-12-20):
   the region rollup carries `metric_family="urban_heat_land_surface_temp_c"` and the
   `MetricLabel` copy moves onto it (today on the grid `HeatInput`, and the family key
   comes from the root of the rollup chain, `metrics.py:148-152`). Analysis lists it as
   a city and per-area figure with no grid map; per-cell temperature is the satellite
   layer. Saved `indicators.display` keys and `metric.urban_heat_land_surface_temp_c.*`
   i18n strings stay valid; the grid grain's `basis_note`, if any, goes.

## Non-goals

- GUHVI class as a classed view rather than its own indicator (noted, follow-up).
- `grid_population` and the City profile facts as data (follow-up; display plan
  already hides the profile).
- Moving heat scoring out of `UrbanHeatLoader`.
- A picker control in the layer panel (option C, rejected).

## Anti-goals

- No compat shims for existing projects or saved layer visibility; they recompute /
  reset.
- No second catalog of layer facts: the backend registry stays the one source; the
  frontend catalog keeps only presentation it already owns.

## Approaches (owner chose A)

- **A. Registry keyed by layer id (chosen).** `LAYER_REGISTRY` key = layer id;
  `LayerStyle` gains `feature_type` (defaults to the key). Flat, one entry per layer;
  Population moves onto the same mechanism.
- B. Views per feature type: a list of views inside each `LayerStyle`. Same result,
  two-level structure in registry, raster lookup and maintenance audit. Rejected.
- C. One "Heat index inputs" row with a picker. Shorter panel, but a new control no
  other layer has, and A's id change is still needed underneath. Rejected.

Satellite-band inputs (owner chose satellite detail): LST, albedo, hot-season NDVI and
NDBI show as composite bands at native resolution; the other six as grid values.

## The layers

| Layer id | Feature type | Source | Value unit | New? |
|---|---|---|---|---|
| `population` | `grid_cell` | grid layer `population_total` | (count) | renamed from `grid_cell` |
| `landsat_hot_season` | `landsat_hot_season` | band `lst` | `celsius` | exists |
| `heat_albedo` | `landsat_hot_season` | band `albedo` | `fraction` | new |
| `heat_ndvi` | `s2_hot_season` | band `ndvi` | `ndvi` | new |
| `s2_hot_season` | `s2_hot_season` | band `ndbi` | `index` | exists |
| `heat_lcz_rank` | `grid_cell` | grid layer `lcz_rank` | `rank` | new |
| `heat_pop_density` | `grid_cell` | grid layer `pop_density` | `people_per_km2` | new |
| `heat_vulnerable_pct` | `grid_cell` | grid layer `popv_pct` | `percent` | new |
| `heat_child_dependency` | `grid_cell` | grid layer `cdr` | `percent` | new |
| `heat_hdi_deprivation` | `grid_cell` | grid layer `shdi` | `score` | new |
| `heat_infant_mortality` | `grid_cell` | grid layer `imr` | `score` | new |

Band names (`albedo`, `ndvi`) are as the hot-season loader lists them in the feature's
`bands`; builder verifies against `loaders/builtins/hot_season.py`. Existing ids keep
their names where the layer already existed (only `grid_cell` → `population`, since a
type slug can no longer name one of seven layers). Names/i18n: reuse the deleted
indicators' `MetricLabel` copy (label, summary, unit label) for the layer names and
tooltips. *Our call:* names follow the existing pattern — frontend paraglide
`m.layer_<id>` (`layerCatalog.ts`) plus backend `layer.<id>` vocabulary
(`api/vocabulary.py`, `i18n/app/es.json`); the unit shows through `value_unit`; no
summary field on `LayerStyle` (YAGNI). All new layers:
`theme="urban_heat"`, `surface=True`, `default_visible=False`, `scenario_aware=False`.
Grid-attribute keys come from `_heat_keys.INPUT_COLUMNS`, never re-spelled.

## Backend changes

- **`spatial/layer_registry.py`.** Key = layer id; `LayerStyle.feature_type: str`;
  new `value_rule: BlockRule` for grid-attribute layers (`peak` for Population,
  `mean` for the heat layers: a map of data, not people-weighted); `ValueUnit` gains
  `fraction`, `people_per_km2`, `percent`, `rank`, `score`. `TILE_ATTRIBUTES` stays
  keyed by feature type.
- **`api/layers_service.py`.** Manifest entry gains `id` (registry key) beside
  `type_slug` (= `feature_type`); counts, GeoJSON/tile/export URLs and archives stay
  keyed by `type_slug`; `raster_keys` keyed by layer id. `_raster_key_of` uses the
  style's own attribute (drop the `slug == "grid_cell"` special case). Every layer
  sharing a feature type is `raster` transport, so none carries GeoJSON/tile URLs
  twice.
- **`orchestration/rasters.py`.** `_grid_wanted` publishes every registry grid layer
  (`choropleth_attribute` with its `value_rule`) instead of only `POPULATION`;
  `composite_sources` and `_raster_key_of` must pass `style.feature_type` (not the
  registry key) to `composite_raster_source`, or the two new bands find no feature.
  `_Grid.record`'s `weighted` path is untouched.
- **Routes (`api/routes/layers.py`).** `_layer_or_404` looks up by feature type
  (any registry entry whose `feature_type` matches), so GeoJSON, tile, PMTiles and
  export URLs keep working under `type_slug`.
- **Layer export (`api/routes/layers.py::export_layer`).** Stays per feature type
  (`/layers/{type_slug}/export`); carries the attribute of every registry layer of
  that type, one property each (Population + six heat values on `grid_cell`).
  `missing_layers` lists any absent. The four satellite inputs' per-cell values reach
  the grid export too: the export also includes `lst_c`, `albedo`, `ndvi_hot`, `ndbi`
  as extra grid attributes (an `export_attributes` tuple on the feature type, next to
  `TILE_ATTRIBUTES`), so all ten values the index used ship in one file.
- **`choropleth_values`, maintenance audit (`maintenance_service.py`),
  `indicator_results.py` people lookup.** Iterate / look up by layer id; the class
  totals read the `population` layer explicitly.
- **Indicators.** Delete `HEAT_INPUTS` registration from `urban_heat.py` (keep the
  dataclass only if `_rollups.py` still needs the LST row; simplest is one explicit
  LST spec). `ObservationInput` has no weighted-mean pushdown (only
  `IndicatorResultInput` does, `idl.py:178-198`), so the region LST reads `lst_c`
  per cell (`ObservationInput`, `projection="values_with_nulls"`) beside the existing
  population and overlap inputs and weights in its kernel with the resolver's
  population-weighting helper (`_input_resolver.py` `population_weighting` /
  `grouped_population_weighted_mean`) — *our call: no engine extension for one
  indicator*. A cell with a null `lst_c` follows the same
  `regional_mean_missing_cells` rule as a cell with no result. The custom-area twin in
  `custom_areas.py` reads `lst_c` the same way (`projection="values_with_nulls"` is
  valid there). Slugs unchanged.
- **Report (`reports/build.py`).** `MAPS["land_surface_temperature"]` reads the grid
  layer `lst_c` rather than the deleted slug; `REPORT_SLUGS` drops it. Builder checks
  the generation snapshot (`observations.parquet` / grid layers) carries `lst_c`; if
  not, the snapshot materializer adds it. The custom-area map is unchanged
  (`area_pop_…` stays).
- **`manifest_schema_version`.** No bump: it already digests the whole registry.

## Frontend changes

- `LayerManifestEntry.id` is the key everywhere a layer is identified: `GroupedLayers`
  rows/test ids, `CATALOG_BY_SLUG` (→ by id), `resolveLayerStyle`, `paintLayerIds`,
  `surfaces.ts`, `exploreLayerVisibility` (saved flags by id; old keys ignored),
  `layersController`. Data fetches keep `type_slug`.
- Downloads (`GroupedDownloads.svelte`, `downloads.svelte.ts`): *our call* — one
  row per feature type, not per layer: the grid row (named for Population and the
  heat inputs) downloads the one `grid_cell` export with all ten heat values;
  composite rows behave as today.
- `formatRasterValue`: digits/suffix per new unit (`fraction` 2 dp, `percent` 0 dp +
  %, `people_per_km2`/`rank` 0 dp, `score` 0 dp).
- Regenerate `api/schema.d.ts`.

## Tests and fixtures

Update `rollup_catalog_baseline.json`, `fixtures/indicators/published_metrics.json`,
`test_urban_heat_indicators*.py`, `test_population_layer_contract.py`,
`test_report_build.py`, `test_reuse_key_worker.py`, the display branch's
`HIDDEN_BY_DEFAULT` (drops the nine input keys), `docs/architecture/11_INDICATOR_CATALOG.md`.
New: registry test that every `urban_heat` grid layer's attribute is one of the
observation keys in `INPUT_COLUMNS` values (excluding `heat_land_share`, not a layer); manifest test with two layers of one type; export test carrying all
ten values; LST rollup equal to the old value on a fixture (1e-4). Work: touched tests
only; one `make test-fast` + `npm run check` + `npm test` before the PR. PR only on the
owner's word.

## Left to the builder

Exact band names; colours and `z_index` for new layers (below vector layers, unique);
whether `HeatInput` survives as a type.
