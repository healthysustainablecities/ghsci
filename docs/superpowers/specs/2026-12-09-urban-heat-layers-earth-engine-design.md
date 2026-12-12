# Urban heat: legacy's index on Earth Engine by default, an open route, layers apart from the index

- **Date:** 2026-12-09
- **Status:** Draft, for the owner's approval. No plan or code before approval.
- **Owner:** Rossano
- **Builds on:** ADR 0022 (raster layers are loaders), ADR 0023 (green from Earth Engine), ADR 0024 (source pins);
  PR #969 (green on Earth Engine), #976, #977; the local branch `feat/heat-legacy-replica` (open-data replica of
  legacy's heat index, not pushed).
- **Legacy reference:** `global-indicators`, branch `earth-engine` @ `9bdbad12`,
  `process/subprocesses/_earth_engine_indicators.py` (cited as `legacy:<line>`); seven reference runs in
  `tests/fixtures/legacy_ee/MANIFEST.json`.

## 1. What and why

Do for the heat vulnerability index (GUHVI) what was done for green, in the same two steps (owner, 2026-12-10):

1. **Implement legacy's pipeline** and reproduce legacy's figures within 1e-4 per cell (6.9). No improvement goes into
   the code in this work.
2. **Then write `METHOD_REVIEW_URBAN_HEAT.md`**, as `METHOD_REVIEW_GREEN_SPACE.md` was written for green: every issue
   in legacy's pipeline and every change we would like, each with legacy's behaviour, the evidence, the proposed
   change, its effect on the figures and the sources (starting list in 11). Nothing in it changes until the owner
   decides.

How:

- **Legacy on Earth Engine by default** (`legacy_ee`): legacy's sources, evaluated where legacy evaluated them.
- **One open route** (`legacy_open`): legacy's method, formula for formula, on open data sources, and fast ("we
  can't allow 1h computations"). Only the sources differ; a step that computes differently from legacy is a bug
  (owner, 2026-12-11).
- **Modular and reused:** every input is read at legacy's cells by one shared Earth Engine emulation
  (`ee_emulation`), the same for satellite bands, ages, population and deprivation.
- **Data apart from the index, every piece once:** the season and the two hot-season composites are layers; the
  Earth Engine client, Sentinel-2 parts, pins, layer machinery, block store, population layer and download cache are
  green's.

Today's `reviewed` method stays the production default until `legacy_ee` has passed its check; then one release
switches to `legacy_ee`, removes `reviewed` and resets projects. `legacy_open` joins the settings once its method checks pass
(6.9). `reviewed`'s differences from legacy go to
`METHOD_REVIEW_URBAN_HEAT.md`. No compatibility work for existing projects (owner, 2026-12-09).

## 2. Goals and non-goals

**Goals**

- `urban_heat.method`: `legacy_ee` (default), and `legacy_open` once it passes.
- `legacy_ee`: every input except population, and the exposure and adaptive-capability sub-indices, agree with
  legacy's seven reference runs at the 1e-4 level per cell; population density, sensitivity, index and classes are
  checked by method (6.9), since our population is the project's layer, not legacy's.
- `legacy_open` runs legacy's method on its own sources: proven by the method checks (6.9), and the time budget on
  Turin (6.8). It is not judged by agreement with legacy's figures: other sources give other numbers, and both are
  right when computed legacy's way (owner, 2026-12-11).
- One season for both composites; every source pinned (ADR 0024), Earth Engine assets included.
- Heat's save made fast, after a profile says where the time goes.
- The method review lists every departure from legacy.

**Non-goals**

- Changing legacy's figures (any change goes to the method review).
- A population source other than the project's `raster_grid`.
- Changing green.
- An open fallback when Earth Engine is down (green has none; ADR 0023).
- Compatibility for existing projects: no config migration, no "unchanged for old projects" rules.

## 3. Pipeline

```
region ──► heat_season ──► landsat_hot_season ─┐
                       └─► s2_hot_season ──────┼─► urban_heat (index loader) ──► heat indicators
region, raster_grid ───────────────────────────┘     + climate zone, ages, deprivation, land share
```

- **`heat_season`** (new loader): legacy's hottest four months from MODIS LST over five years (`legacy:1190`);
  reads only `region` (MODIS, and the area for the grid scale). It writes no GeoTIFF: one sentinel feature whose
  attributes hold the window (start, end, monthly values), read downstream from the upstream result (not through
  `build_layer`, which assumes a file, `imagery/layers.py:47-91`). ADR 0025 reverses ADR 0022 decision 4 ("the hot
  season is a function, not a loader"): only a loader can be an upstream with its own pin.
- **`landsat_hot_season`**: LST and albedo over the season on legacy's grid.
- **`s2_hot_season`**: NDVI and NDBI from the season's band means on legacy's grid.
- These two are heat's own cached, pinned inputs: their values are on heat's grid and only heat reads them. Green's
  NDVI picture is not shared, because legacy computes heat's NDVI differently (band means over four months vs
  per-scene NDVI over a year); sharing goes to the method review.
- **Climate zone, ages (with child dependency ratio, `legacy:1564-1640`), deprivation, land share** are not layers:
  cheap per run and values on heat's grid. One module, `imagery/heat_inputs.py`, reads each, two routes, each pinned
  as a source. `urban_heat.derive` calls it (network reads under `legacy_ee`, Tier-1 cached downloads under
  `legacy_open`).
- **Population** is the project's `raster_grid`, resampled to the grid inside `urban_heat`.
- **Upstream kind.** `heat_season` is an optional upstream of the composites and of `urban_heat` until the release
  (`optional_upstream_loaders`, `loaders/dag.py:39`, as `greenness.py:113`); the gate harness (6.9) selects it, and
  production's `reviewed` chain never contains it. At the release it becomes required, so a failed season skips heat
  (ADR 0022 decision 5).

### Legacy's grid

1 km, or 100 m when the study region is under 25 km² (`legacy:874-890`). Two grids per scale, as the replica builds
them: cells on multiples of the scale in the project CRS over the project's buffered region (legacy uses its
configured study buffer, 1,600 m by default, `legacy:236-246`), and a lattice in EPSG:4326 over the region. Cells
and imagery use the same buffered region, as the replica does (`_urban_heat_legacy.py:99-102`). A layer holds one GeoTIFF per grid; `Layer` (one `path` today,
`imagery/layers.py:168-172`) learns to name the two. The scale is in every layer's selector and file names. No legacy
reference exists under 25 km², and the emulation's climate-zone pyramid level was measured at 1 km only, so the
100 m path is unit-tested and runs as "not checked against legacy" until a small-region legacy run exists.

## 4. Sources

| Input | `legacy_ee` | `legacy_open` |
|---|---|---|
| Season | `MODIS/061/MOD11A1`, twelve monthly means in one `info` call (legacy makes 24, `legacy:1277-1285`) | Planetary Computer MODIS (`modis.py`) |
| LST | `LANDSAT/LC08/C02/T1_L2` (`legacy:1345`) | Planetary Computer, Landsat 8 |
| Albedo | `LANDSAT/LC08/C02/T1_TOA` (`legacy:1390`) | USGS Level-1 TOA with an account; surface reflectance without (known difference) |
| NDVI, NDBI | `COPERNICUS/S2_SR_HARMONIZED`, QA60 (green's mask), the buffered region's bounds, cloud cap 90 (`legacy:1424-1427`) | Earth Search, QA60 from `MSK_CLASSI` |
| Climate zone | `RUB/RUBCLIM/LCZ/global_lcz_map/latest` (`legacy:1477-1478`) | Zenodo LCZ with Earth Engine's mode pyramid rebuilt |
| Ages | `WorldPop/GP/100m/pop_age_sex_cons_unadj`, mosaicked with no year filter (`legacy:1503-1505`) | WorldPop R2025A age groups and its total population, 1 km (known difference); legacy's recipe: per pixel, vulnerable ages over the `population` band, children over working ages, 0 masked (`legacy:1503-1650`), read at the cell by Earth Engine's rules |
| Deprivation | `GUHVI/SHDI`, `GUHVI/IMR` (`legacy:1658-1659`) | GRDI from the operator's copy in `reference_dir/grdi`, as main reads it (known difference) |
| Land share | `GUHVI/OpenStreetMap_GlobalCoastlines` (`legacy:976-977`) | OSM water polygons |
| Population | project `raster_grid`'s raster (its `source_path`, as `CustomAreasLoader` reads it), read at the cell by Earth Engine's rules and turned into people per km² (legacy: `GUHVI/POPD`, a 1 km people-per-km² raster, `legacy:1491`) | same |

`GUHVI/*` are a third party's assets (`projects/ee-global-indicators/assets/GUHVI/*`). Whether our Earth Engine
project can read them is checked first (slice 1, on the owner's word). If not, those inputs use the open source
under `legacy_ee` too, as known differences.

**USGS.** Main has no USGS credential setting. It is added in slice 1 (`GHSCI_USGS__*`, server-side, never logged,
optional; production does not use it before `legacy_open` is selectable): without it `legacy_open` uses
surface-reflectance albedo. The USGS API serves one request at a time per account (`usgs.py:7-8`); projects on one
account retry with longer backoff, no lock.

## 5. Pins

- `heat_season` pins the window; selector: region, year, scale, method. ADR 0025 amends ADR 0024 decision 4: the
  window moves here from the composites' pin.
- The composites take the window as an optional param (`… | None = None`, since the runner validates params before
  `resolve_runtime_params` fills it, `runner.py:323`, `:339`), filled from `heat_season`; the legacy routes refuse to
  run without it. Selector under the legacy methods: what main's `_selector` holds (`hot_season.py:176-195`:
  collection, cloud cap, acquisition bounds) plus window, method, scale, and for `landsat_hot_season` the albedo
  source (USGS TOA or surface reflectance). Under `reviewed` the selector and file names stay as they are until the
  release (a test pins today's digest), so production does not re-pin. The reuse key does move (new optional params
  and loader code, `runner.py:1370`), so each `reviewed` project re-derives once after each such deploy, reusing its
  pinned scenes. Pins: scene ids, provider `earth_engine` or
  `stac`.
- Heat's own inputs: selectors hold method and scale.
- Earth Engine assets: `GUHVI/*` by update time (`ee.data.getAsset`); the LCZ and WorldPop collections by the list of
  image ids they resolve to. OSM water polygons by the Tier-1 download's identity. A change fails the run with
  `source_pin_unavailable` until "Check for source updates" moves it.
- `loaders/pins.py`'s `URBAN_HEAT_DATASETS` gains the new sources.
- Known limit, recorded in ADR 0025: an Earth Engine id does not change when the data is reprocessed.
- The default year is the last whose season has ended (seasons can cross December). A season not yet ended is
  refused; legacy ran on partial windows, so this is a method-review item.

## 6. Design

### 6.1 The index loader

`UrbanHeatLoader` reads `region`, `raster_grid`, `heat_season` and both composites, takes the other inputs from
`heat_inputs.py`, runs legacy's arithmetic on legacy's grids, and moves results to the project's cells
(coverage-weighted mean; majority for class and climate zone), as the branch does.

**Weights.** The replica's weighting is kept as is; the code is the description
(`legacy_heat_index.py:195-246`): each input's mask times the pixel's share inside the region, as legacy clips every
input to the region before scoring; the two inputs legacy clips to the buffer (`normalise_band_nulls`,
`legacy:1151-1175`) take the buffer mask instead; then the per-pixel band means, the sub-indices' clip and the
quintile weights. Ranges select pixels by centre inside the region, unweighted (`input_range`, `:104-118`), as
legacy's `reduceRegion` does. Means onto the project's cells happen in the heat loader, weighted by cell coverage.

The one rule a builder needs under `legacy_ee`: take each band's Earth Engine mask (`img.mask()`, a companion band)
**before** legacy's region clip, so `:212` applies the region share exactly once. Under `legacy_open` the emulation
produces the same unclipped mask. A test checks an edge pixel against legacy.

**Where each step runs:**

| Step | `legacy_ee` | `legacy_open` |
|---|---|---|
| Inputs and masks | Earth Engine | emulation (`imagery/ee_emulation.py`, the branch's `earth_engine.py` renamed) |
| Input ranges, except population (`legacy:1676`, `1864`) | Earth Engine, one `info` call | emulation |
| Population's range | local | local |
| Scores, sub-indices (exposure `legacy:1671-1712`, sensitivity from `1947`, adaptive capability `1968-2035`), index | local | local |
| Quintiles (`legacy:2068-2076`) and classes | local (`weighted_quantile`) | local |

Quintiles cannot run on Earth Engine: they come from the index (`legacy:2046-2056`), whose sensitivity sub-index
includes population (`legacy:1952-1959`), and our population is not on Earth Engine. Earth Engine's percentile
method (histogram above 1,000 values) differs from `weighted_quantile`; a unit test measures the two on fixed arrays,
and the result is a known difference.

### 6.2 Changing method (once `legacy_open` is selectable)

Selectors already hold the method, so switching never reuses the other method's pins or composites. What remains is
a failed layer leaving the other method's index values current. So, before the chain runs, `provision_apply` (`apply_provisioning.py:234`) reads the method of the run that wrote heat's
current values (the `ingestion_run_id` of a current heat observation, then `get()`, `details_json["method"]`). If it
differs from the new method, it retires every heat observation key and the current composite features. A failed
layer then leaves no heat, never the other method's; no current heat observation means nothing to retire. Indicator
results show as stale until the next indicator run (`analysis_state.py:511-579`). Test: A → B → A → A retires
nothing on the last run.

### 6.3 Outside the measured range

North of 59.6° N, before 2025, across a 60° seam, under 25 km², a region buffer other than 1,600 m: both methods
run and the run's details say "not checked against
legacy", with the reason. The replica's refusals (`legacy_heat.py:102-123`) become that detail, reworded (today's
text ends "Use the reviewed method there").

### 6.4 What heat publishes

Slug names stay; the legacy loader feeds them.

| Slugs | Under the legacy methods |
|---|---|
| Ten input slugs (`urban_heat_land_surface_temp_c` … `_infant_mortality_rate`) | The loader's input on the cell, no scoring in the kernel. The four satellite ones get their map publication back (main sets `publication=None` on them because their maps are the own-pixel slugs, `indicators/builtins/urban_heat.py:408`). |
| Four own-pixel slugs (#976) | Removed |
| Three sub-indices, `urban_heat_guhvi`, `urban_heat_guhvi_class` | The loader's legacy values |
| `pct_urban_heat_guhvi_class_5_most_vulnerable`, `pct_urban_heat_guhvi_measured` | Unchanged |
| `_heat_rollups`, custom-area maps, report heat maps | Kept, by slug; own-pixel rows removed |

### 6.5 What goes with `reviewed` (at the release)

CHELSA season and the reviewed composites in `hot_season.py`; the `reviewed` branches of
`apply_resolution.py:802-846`; the period check (`urban_heat.py:657-667`); `HEAT_INPUTS` scoring; `HeatIndexParams`
(`_params.py:155-165`) and its seeds (`indicators/config.py:116-117`); the own-pixel slugs; the settings `season`,
`season_start_month`, `scale_m`, `normalisation`, `min_land_share` and their form fields and strings in every
locale; report text that names the reviewed method or CHELSA (`about.py`, `context.py`, `figures.py`,
`reports/build.py:112`). `published_metrics.json` regenerated.

### 6.6 Interface and docs (at the release)

- Method field with labels in every locale; the Data page lists `heat_season`; `apply_resolution.py:185-201`
  settings-only list, `api/layer_registry.py`, `layerCatalog.ts`, `vocabulary.ts`; `heat_season`'s feature type in
  provisioning (from slice 2); Earth Engine attribution on the assets route (`assets.py:480`); "not checked against legacy" in run
  details; regenerated schema baseline, `openapi.json`, `schema.d.ts`. `legacy_open`'s label and the method field's
  second value land only when it passes.
- Loader specs (new `heat_season`; `landsat_hot_season`, `s2_hot_season`, `urban_heat`) in the PR that changes each.
- ADR 0025; `METHOD_REVIEW_URBAN_HEAT.md`; `LOADER_CONFIGURATION.md`; CHANGELOG (projects reset); DEPLOY (Earth
  Engine credential needed for heat's default; for `legacy_open`, the optional USGS credential and the GRDI copy).

### 6.7 Reuse with green

Shared: Earth Engine client and credential, QA60 (imported from `green_ee`), layer machinery, Tier-2 cache,
scene-id pins, Tier-1 block store, population layer, download cache. Not shared: green's NDVI picture (method
review).

### 6.8 Speed

- Slice 1 profiles `legacy_open` on Turin by step (MODIS, Landsat, USGS, Sentinel-2, inputs, index, save), with
  seconds per scene so other cities can be estimated.
- Budget, Turin, empty caches:

  | Case | First run | Rerun, same pins |
  |---|---|---|
  | `legacy_open` (with or without USGS) | ≤ 15 min | ≤ 1 min |
  | `legacy_ee` | ≤ 4 min | ≤ 1 min |

  Raised by the owner on 2026-12-12 from 10 min and 2 min. Cold runs measured 607–671 s
  (`legacy_open`) and 163 s (`legacy_ee`), mostly in downloads.

  Far over budget in slice 1: stop and report options.
- Save: the row path already bulk-inserts and keeps unchanged rows (`observation.py:92-123`), so the 16 s on Turin
  is elsewhere (building 305k writes, the identity join, `validate_feature_ids_current`, likely). The profile
  decides; one candidate is keeping heat on its own cells and joining at indicator time.

### 6.9 Checks against legacy

- **Gate harness** (slice 2): built as `testing/legacy_runs._project` already is (`legacy_runs.py:202`): the normal
  `resolve_apply_args` on a `ProjectConfig` (which runs provisioning, `apply_resolution.py:164`), then the method set
  in the heat roles' params; the harness adds `HeatSeasonLoader` to the loader list (`_project` passes it explicitly,
  `legacy_runs.py:262-263`) and registers its source and params itself, since production's provisioning and resolver
  does not emit that role before the release. Run by `LoaderRunner` with `cache_dir` and `cache_catalog_path` so pins,
  reuse and the save run as in production. It replaces `legacy_runs.run_heat`, which calls loaders directly and
  cannot measure reruns. It also computes our values on legacy's cells with the loader's own functions; production
  does not store them.
- **Which cells:** our cells inside legacy's grid for that city. Legacy writes a row only where every band of a
  table is present (`legacy:2129`), so per table a cell matches when both sides are empty, or both have values within
  tolerance; one side empty is a mismatch. Matching is at 1 km (all seven runs are 1 km; today's `cell_keys`,
  `legacy_reference.py:107-116`).
- **Parity = agreement at the 1e-4 level** (owner): `|ours − legacy| ≤ 1e-4 · max(1, |legacy|)`, every cell
  (58-353 per city).
- **`legacy_ee`** (owner-triggered, before the release):
  - assets readable: every input except population density, plus exposure and adaptive capability, match exactly;
    population density, sensitivity, index and classes are reported on `compare_heat`'s measures (CCC, bias, κ;
    `legacy_reference.py:183-275`) and checked by method. Today's arithmetic matches the parity study's own port
    (`lf_guhvi_x.py`) in three cities at 1e-6 (`tests/integration/test_legacy_heat_index_live.py:124`), not legacy's
    Earth Engine output; slice 4 checks it against legacy's exported cells;
  - assets unreadable (not the case: slice 1 found them readable).
- **Method checks (both routes; owner, 2026-12-11).** A route is right when it computes legacy's way, whatever its
  sources. No pass values on figures from other sources.
  - The index from legacy's own inputs: each reference city's per-cell normalised inputs (legacy's tables) through
    our sub-index, index and class arithmetic match legacy's within 1e-4 where the tables determine it: heat exposure
    and the index everywhere, adaptive capability on cells wholly in the region. Legacy weighs a sub-index's inputs
    by their masks (the region's share of the cell; for sensitivity, also the share of valid pixels on the pyramid
    level read), which its tables do not hold: elsewhere every cell must lie between its inputs' least and greatest
    score (`tests/unit/test_legacy_heat_method.py`).
  - Each input step applies legacy's recipe on its own source, tested on fixed rasters: ages (vulnerable ages over
    the total band, children over working ages, 0 masked), population density, deprivation, land share, climate zone,
    each read at the cell by the one Earth Engine emulation.
  - `legacy_ee` against legacy's exported cells within 1e-4 (above) is also the check that the emulation and the
    sources together reproduce legacy.
  - The seven cities under `legacy_open` are run and reported (figures and differences, as evidence), not gated.
  - The Turin budget.
- Tiers 1-3 with each PR: routes with Earth Engine stubbed at `earth_engine_client`; season pin and selectors
  (region, albedo source, `reviewed`'s digest unchanged); asset pins; an edge pixel's weights against legacy (6.1);
  `weighted_quantile` vs Earth Engine's percentile on fixed arrays; method change (6.2); a failed season skipping
  heat; the 100 m grid.

## 7. Order of work

New branch from main (the replica branch is nine heat PRs behind). Each PR deploys on merge; production stays on
`reviewed` until slice 5.

1. **Asset check, port, profile.** Check `GUHVI/*` readability (owner's word). Port, renamed to `legacy_open`, the
   replica modules that do not need the branch's heat loader, with their tests and everything they import:
   `legacy_heat`, `legacy_heat_inputs`, `legacy_heat_index`, `modis`, `usgs`, `earth_engine` → `ee_emulation`,
   `legacy_reference`, `parity_stats`, the branch's `lcz`, `_heat_population`, `_legacy_heat_files`, GRDI's
   `verified()`; the branch's renames still missing on main (`sentinel2._level` → `stored_level`, `lcz._RANK` →
   `RANK`) and its `landsat` changes applied on main's file, keeping `items_by_id` (main's `hot_season.py` uses it)
   and updating `tests/integration/test_urban_heat_40m_live.py`; the ported modules import `Grid` from `imagery/grid.py`
   (main moved it there; the branch imports it from `read`), and `block_means` stays deleted. The optional USGS setting. Profile
   `legacy_open` on Turin with a throwaway script calling these modules in order (the replica's driver,
   `_urban_heat_legacy.legacy_run`, needs the branch's heat loader; no save step). Report; stop if far over budget.
   No user-visible change.
2. **Layers and harness.** `heat_season` (optional upstream; its feature type registered in provisioning now,
   harmless before the release) and the composites' legacy routes, open and Earth Engine; `Layer` with two grids;
   pins and selectors (5); the gate harness (6.9).
3. **Index.** `heat_inputs.py` (both routes), the index loader's legacy path with weights and Earth Engine ranges
   (6.1), outside-range details (6.3); the rest of `testing/legacy_runs`, the notebook and
   `tests/integration/test_legacy_heat_index_live.py` (it imports `legacy_runs`); the save profile.
4. **Checks.** Method checks (6.9) and the fixes they need (ages and population density on legacy's recipe, through
   the one emulation); Turin budget, reruns included; `legacy_ee` gate (owner's word); the seven cities under
   `legacy_open` reported. Fixes on this branch (one PR after all slices, owner).
5. **Release.** Method field (`legacy_ee`, plus `legacy_open` if it passed); `heat_season` required; `reviewed`
   removed (6.5); published slugs (6.4); method change (6.2) if `legacy_open` is in; interface (6.6). Projects reset.
6. **Docs:** ADR 0025, method review, DEPLOY, save change if the profile justified one (its own PR). `legacy_open`
   joins the settings once its method checks pass.

## 8. Decided by the owner

Legacy via Earth Engine as default; open routes close to legacy and fast; approach A reusing green's parts; legacy
first, improvements in a method review; one population layer; one open route; `reviewed` removed; parity at 1e-4;
no compatibility for existing projects; `reviewed` kept as default until one release switches to `legacy_ee`;
`legacy_open` runs legacy's method on other sources and is checked by method, not by pass values (2026-12-11);
population density read legacy's way from the project's raster (2026-12-11, option A); improvements tracked in
`METHOD_REVIEW_URBAN_HEAT.md` as found, for the next release.

## 9. My calls (check these)

- Only the season and the two composites are layers.
- Names: `legacy_open`, `heat_season`, `heat_inputs.py`, `ee_emulation.py`; Earth Engine recipes in
  `imagery/heat_ee.py` (season, composites, inputs, masks, ranges), beside `green_ee.py`.
- Budget figures.
- 1e-4 relative to `max(1, |legacy|)`, every cell.
- Outside the measured range (including a buffer other than 1,600 m): run and say "not checked", rather than refuse.
- GRDI from the operator's copy, as main reads it, not the branch's Earthdata download.
- Unreadable assets fall back to open sources.
- A season not yet ended is refused.
- USGS credential optional; no lock, longer backoff.
- Slug names kept.

## 10. Risks

- Earth Engine credential required for the default.
- Cold downloads (USGS Landsat, MODIS, GHS-POP tiles) vary several-fold; the Turin budgets leave room for it.
- Third-party assets unreadable or changing (checked first; pinned).
- No reference under 25 km² or outside the measured range.
- #976's own-pixel maps lost (method review).

## 11. Method review items (`METHOD_REVIEW_URBAN_HEAT.md`)

Kept up to date in `docs/architecture/METHOD_REVIEW_URBAN_HEAT.md` (started 2026-12-11). Starting list:
MODIS five-year season vs CHELSA; partial seasons; Landsat 8 only vs 8+9; albedo on TOA with a constant ten times
the published one; QA60 empty 2022-01-25 to 2024-02-27 vs SCL; quality bands sampled at a block's top-left; water
not masked in LST; NDVI/NDBI from band means vs per-scene; two grids and 1 km vs finer own-pixel inputs (#976);
min-max ranges set by single edge pixels vs robust scoring; land share from coastlines vs imagery; SHDI/IMR vs GRDI;
WorldPop mosaic with no year vs R2025A; legacy's `POPD` vs the project's layer (approved); a shared monthly NDVI
layer for green and heat (`METHOD_REVIEW_SATELLITE_LAYERS.md` §1, §5).
