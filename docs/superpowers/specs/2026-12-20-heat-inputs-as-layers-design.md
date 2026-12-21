# Urban-heat inputs as map layers — design

Date: 2026-12-20. Status: owner decisions recorded below; revised after two adversarial
reviews (code correctness, design coherence). Builds on
`feat/indicator-display-compute` (per-project shown/hidden/off): implementation starts
from `main` once that branch has merged.

## Intent

The Analysis indicator list should hold results only. The ten inputs of the urban heat
vulnerability index (GUHVI) are data a source supplies, not results; they belong with
Population in the map's layers section. The owner wants the definition of "indicator"
written in the code, so the distinction is a rule, not a one-off clean-up. The display
branch already hides nine of the inputs by default; this change makes the catalog
match the definition (owner: go ahead).

## The definition (adopted, wording tightened after review)

Sources: SDMX / Eurostat / OECD-JRC (comparability), GCOS (LST and albedo are Essential
Climate Variables), Turner et al. 2025 (GUHVI's ten layers are "inputs"), SDG 11.6.2
(population-weighted mean as an indicator), legacy `output_data_dictionary.csv`
(study-region statistics apart from indicator estimates). Report: side-session notes,
`reports/Indicator definition for GHSCI.md`.

> An indicator is a named, documented summary measure of a health- or
> sustainability-relevant aspect of a city, computed by a stated method from data for a
> reporting unit (a sample point, grid cell, area or the region) and expressed so values
> compare across units and cities (a rate, share, density, distance, weighted mean or
> score). A published sub-index of a composite is an indicator. A value used only as an
> input, a denominator or a study-region fact is data or context, even when stored per
> grid cell: it is not listed as an indicator, and where it has a map form it is a map
> layer.

Written into the `IndicatorSpec` docstring (`src/ghsci/indicators/decorator.py`) and at
the top of `docs/architecture/08_INDICATOR_AUTHORING.md`, with a **known exceptions**
list for follow-up: annual NDVI per cell (`grid_green_index`, `green_index`), the City
profile facts and counts (`grid_population`, `region_population`, areas,
`intersection_count`, sample-point counts), gross density (`population_per_sqkm`,
`pop_per_sqkm`), the coverage share `pct_urban_heat_guhvi_measured`, and the GUHVI class
(a classed view of the index). No automated check: the index and sub-indices republish
loader-written values, so an input-shape check cannot tell results from inputs.

Population-weighted LST is kept as an indicator by the owner's choice, on a stated
rationale: population exposure to a hazard, the SDG 11.6.2 analogue. The definition
would admit other population-weighted inputs (e.g. NDVI) too; none has that rationale
here, so they go.

## Goals

1. Delete nine heat-input indicators (`HEAT_INPUTS` except LST) and every rollup and
   custom-area twin generated from them.
2. Keep the city and per-area population-weighted LST (`pop_urban_heat_land_surface_temp_c`,
   `area_pop_urban_heat_land_surface_temp_c`) with identical values (owner: hidden grid
   step, below).
3. All ten inputs are selectable map layers in the urban-heat group.
4. Downloads carry all ten per-cell values the index used.
5. The PDF report keeps both land-surface-temperature maps.

## Non-goals

- Reclassifying the known exceptions above.
- Moving heat scoring out of `UrbanHeatLoader`.
- Listing figure-only metrics in Analysis (owner: LST shows in the Overview city
  summary, the custom-areas panel and the report; per-cell temperature is the layer).
- A picker control in the layer panel (option C, rejected).

## Anti-goals

- No compat machinery: existing projects recompute; saved layer visibility resets. A
  project whose saved `indicators.display` names a deleted metric fails apply naming the
  key (the display branch's strict check); the release note says to clear it in Settings.
- No new name or unit vocabularies beyond what one layer entry needs.

## Approaches (owner chose A)

- **A. Registry keyed by layer id (chosen).** `LAYER_REGISTRY` key = layer id;
  `LayerStyle.feature_type` written explicitly on every entry. Flat; Population moves
  onto the same mechanism.
- B. Views per feature type inside `LayerStyle`. Same result, two-level structure in
  registry, raster lookup and maintenance audit. Rejected.
- C. One "Heat index inputs" row with a picker. New control; A's id change still needed.
  Rejected.

**Satellite inputs (owner, re-confirmed after review).** LST, albedo, hot-season NDVI and
NDBI show as hot-season composite bands. Under today's heat methods (`legacy_open`,
`legacy_ee`) those composites are on legacy's grid — 1 km, or 100 m for a region under
25 km² (`imagery/legacy_grid.py:30-34, 79-82`) — and each project cell's grid value is
the coverage-weighted mean of those cells (`_urban_heat_legacy.py::derive`). So today the
band layer and the grid value carry the same information. A future, finer method makes
the band layer finer with no change here, while a grid value stays capped at the
project's grid size; the grid values (what the index used) ship in the download.

## The layers

| Layer id | Feature type | Source | Unit label | New? |
|---|---|---|---|---|
| `population` | `grid_cell` | grid layer `population_total` | people (count) | was `grid_cell` |
| `heat_lst` | `landsat_hot_season` | band `lst` | °C | was `landsat_hot_season` |
| `heat_albedo` | `landsat_hot_season` | band `albedo` | albedo (0 to 1) | new |
| `heat_ndvi` | `s2_hot_season` | band `ndvi` | NDVI (−1 to 1) | new |
| `heat_ndbi` | `s2_hot_season` | band `ndbi` | NDBI (−1 to 1) | was `s2_hot_season` |
| `heat_lcz_rank` | `grid_cell` | grid layer `lcz_rank` | rank (1 to 17) | new |
| `heat_pop_density` | `grid_cell` | grid layer `pop_density` | people per km² | new |
| `heat_vulnerable_pct` | `grid_cell` | grid layer `popv_pct` | % of people | new |
| `heat_child_dependency` | `grid_cell` | grid layer `cdr` | children per 100 | new |
| `heat_hdi_deprivation` | `grid_cell` | grid layer `shdi` | deprivation (0 to 100) | new |
| `heat_infant_mortality` | `grid_cell` | grid layer `imr` | deprivation (0 to 100) | new |

Band names `albedo`, `ndvi` exist (`heat_ee.BANDS`, `legacy_grid.band_names`). Grid
attribute keys come from `_heat_keys.INPUT_COLUMNS` values, never re-spelled. Unit
labels are the deleted indicators' `MetricLabel.unit_label` strings, carried by the layer
as one `unit_label` (the display text), translated by the key `layer.<id>.unit_label`; `ValueUnit` (`ndvi`, `celsius`, `index`) keeps
only its job of number formatting — `cdr` is not a percent. Names: the deleted
indicators' `MetricLabel.label` (hot-season NDVI named so it cannot be read as the
Green group's "NDVI, year"); the satellite layers' legend says "hot-season composite, at
its own resolution". All heat layers: `theme="urban_heat"`, `surface=True`,
`default_visible=False`, `scenario_aware=False`. Ordinal LCZ is averaged in overview
blocks like today; accepted.

## Backend changes

- **`spatial/layer_registry.py`.** Key = layer id; explicit `feature_type`; `unit_label`.
  No `value_rule`: the overview rule comes from `block_rule()` — `peak` for Population
  (a count), `mean` otherwise. `TILE_ATTRIBUTES` stays keyed by feature type.
- **`api/layers_service.py`.** Manifest entry gains `id`; `type_slug` = `feature_type`.
  Counts, GeoJSON/tile/PMTiles/export URLs stay by `type_slug`; `raster_keys` by id.
  `served_manifest` (lines 182-188) looks up `raster_keys` and the registry by `id`.
  `_raster_key_of` passes `style.feature_type` to `composite_raster_source` and drops the
  `slug == "grid_cell"` case. A grid-attribute layer other than Population is listed only
  when its grid layer is stored (`grid_layers.digest(attr)` not None), so projects
  without heat show no heat rows. A heat grid layer whose raster has no file is left
  out of the served list, like a composite; only Population is listed without one. `manifest_schema_version` needs no bump.
- **`orchestration/rasters.py`.** `attribute_raster_key(backend, attribute, rule)` takes
  the rule, so manifest and published record agree on the key. `_grid_wanted` publishes
  every registry grid-attribute layer that is stored (rule from `block_rule`);
  `composite_sources` passes `style.feature_type`.
- **Routes (`api/routes/layers.py`).** `_layer_or_404` resolves a feature type; for
  `grid_cell` the GeoJSON feed colours by Population explicitly. The export
  (`/layers/{type_slug}/export`) carries the attribute of every stored layer of that
  type plus, for `grid_cell`, all ten `INPUT_COLUMNS` grid values (minus `land`) that
  are stored; `missing_layers` lists only layers the project has but could not read.
- **Maintenance audit, `choropleth_values`, `indicator_results.py` class totals.** The
  audit counts Population only: heat inputs are blank by design, and a stored heat layer
  that is missing or damaged is already named by `unreadable_grid_layers`. Class totals read the `population` layer explicitly.
- **Indicators.** `urban_heat.py`: nine `HEAT_INPUTS` rows deleted; LST stays under its
  slug `urban_heat_land_surface_temp_c` with `result_storage="intermediate"` and no
  publication, so it is computed, never published or listed. Its `Rollup` row and
  custom-area twin stay as they are: identical values under every methodology, the
  family key and `per_person` basis note unchanged, `AREA_TWINS` / `AREA_COPY_SLUGS` /
  `AREA_MAPS` intact. The LST `MetricLabel` moves onto the region rollup (the family's
  publication owner); builder confirms `metrics.py` accepts an intermediate root with a
  published child. `_heat_rollups` keeps only LST.
- **Report (`reports/build.py`).** `MAPS["land_surface_temperature"]` reads grid layer
  `lst_c` from the snapshot's `observations.parquet` (it carries every grid layer,
  `spatial/snapshots.py:679-683`); `REPORT_SLUGS` gains `pop_urban_heat_land_surface_temp_c`
  for lineage; `reports/phase.py` also treats `lst_c` missing from `OBSERVATIONS_NAME`
  as a missing map. The grid map is drawn only when the project computed temperature
  (its region result is in the snapshot). Under `legacy_v4_16` the grid map may paint cells the result
  excluded (`min_inside`); accepted for a map of data.
- **Vocabulary / i18n.** `vocabulary.py::localized_layers` keys `layer.<id>`;
  `es.json`: `layer.grid_cell` → `layer.population`, new heat layer names, and the
  `metric.<deleted>.*` keys removed.

## Frontend changes

`LayerManifestEntry.id` identifies a layer everywhere; data fetches keep `type_slug`:
`ManifestLayers.svelte` (`{#each}` key), `surfaces.ts` (`topSurface`, `coveredBy`),
`GroupedLayers.svelte` (rows, test ids, cover lookup, `displayName`),
`layerCatalog.ts` (`CATALOG_BY_SLUG` → by id, `rasterTooltip`, `resolveLayerStyle`,
`paintLayerIds`, `attrLabel` via the layer's name/unit), `RasterInputLayer.svelte`,
`RasterLegend.svelte`, `layersController.svelte.ts` (grid gate = `id === 'population'`),
`exploreLayerVisibility` (by id), `featureHover`, e2e `artifact-fixtures.ts`. Downloads
(`GroupedDownloads.svelte`, `downloads.svelte.ts`): one row per feature type (the grid
row holds Population and the ten heat values); a composite row once per type. Legend
and hover show `unit_label`. Regenerate `api/schema.d.ts`.

## Cost

Every indicator's code hash covers `ghsci.spatial` and `_rollups.py`, so this re-keys
every indicator: a full recompute after deploy (fine: projects recompute).

## Tests and fixtures

Update `rollup_catalog_baseline.json`, `published_metrics.json`,
`test_urban_heat_indicators*.py`, `test_population_layer_contract.py`,
`test_report_build.py`, `test_reuse_key_worker.py`, `test_app_vocabulary.py`, the
display branch's `HIDDEN_BY_DEFAULT` and `default_display` rows, and
`docs/architecture/11_INDICATOR_CATALOG.md`; fix the stale heat comment in
`metrics.py::published_metrics`. New: every `INPUT_COLUMNS` key except `land` is shown
by exactly one layer; manifest with two layers of one type (both composite and grid);
no heat rows without heat; export with all ten values; region and area LST unchanged
on a fixture under both methodologies (1e-4). Touched tests only while working; one
`make test-fast` + `npm run check` + `npm test` before the PR. PR only on the owner's
word.

## Left to the builder

Colours and unique `z_index` for new layers (below vector layers).
