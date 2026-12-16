# 19. Green space and urban heat come from open imagery, with a reviewed default and an opt-in legacy replica

- **Status:** Accepted — 2026-11-03. Decisions taken 2026-10-17 and 2026-11-02. Nothing is built yet; the delivery
  order is at the end.
- **Superseded in part:** for green space, by [ADR 0023](0023-green-index-from-earth-engine.md) (decision 1, and the
  "An Earth Engine path, even optional" and "The replica as the default" rejections); for urban heat, by
  [ADR 0025](0025-urban-heat-legacy-methods.md) (decision 1 and the same two rejections).
- **Deciders:** Rossano (owner)
- **Related:** legacy GHSCI `global-indicators`, branch `earth-engine` @ `9bdbad12`
  (`process/subprocesses/_earth_engine_indicators.py`, `process/configuration/indicators-ee.yml`);
  [`05_DATA_PIPELINE.md`](../architecture/05_DATA_PIPELINE.md);
  [`methodology.py`](../../src/ghsci/indicators/methodology.py);
  Turner et al. 2025, *Urban Climate* 64:102716 (GUHVI); *Geographical Analysis* 57(4):793 (LPUGS).

## Context

Legacy GHSCI computes two indicator families only on its `earth-engine` branch, never on `main` @ `08f9614e` (the
`legacy_v4_16` reference):

- **LPUGS:** large public urban green space, an OSM public open space of at least 1 ha whose mean annual Sentinel-2
  NDVI is at least 0.2, with the usual 500 m network access;
- **GUHVI:** the urban heat vulnerability index, the mean of three equal-weight pillars over a 1 km grid:
  - exposure: Landsat LST in the hottest four months, found from MODIS;
  - sensitivity: albedo, NDVI, NDBI, LCZ, population density, the share aged under 5 or 65 and over;
  - adaptive capability: child dependency ratio, and GRDI's SHDI and IMR components.

  Each input is min-max normalised within the city, and the index is cut into city quintiles.

Everything runs inside Google Earth Engine, partly on private assets. Earth Engine needs a Google account, a
non-commercial registration and a quota. Its private assets cannot be re-created, and its evaluation rules are not
documented.

A parity study (2026-10-17 to 2026-11-02, with a pre-registered protocol and two frozen confirmatory tests) ran legacy's
Earth Engine module verbatim as the reference in seven cities, from 41° S to 59° N. The cities were Las Palmas,
Olomouc, Wellington, Tallinn, Santo Domingo, Copenhagen and Djibouti. It then replicated legacy from open data only:

- **LPUGS:** the same parks and the same access in all seven cities, and the green share within 0.04 percentage
  points.
- **GUHVI:** the six population-weighted city means pass the equivalence margins in all seven cities, and the 1 km
  cells agree at CCC 1.000 once the inputs share their version date.
- **The exact replica emulates Earth Engine's own behaviour**, each rule measured on Earth Engine and none tuned to
  legacy's numbers.
  - Pyramid level = 2^floor(log2(root mean square of the output pixel's two sides, in source pixels) + 0.098), capped
    at the asset's top level. This rule made a correct new prediction in Copenhagen.
  - Mask and percentile semantics.
  - The simplified region.
  - Where Earth Engine anchors each asset's pyramid.
- **Legacy also has defects**, measured on Las Palmas 2025:
  - **Sentinel-2 cloud mask.** Earth Engine's QA60 band is empty from 2022-01-25 to 2024-02-28, so the mask does
    nothing for those target years (green share 19.8 % falls to 4.6 % unmasked). It is leaky outside them.
  - **Land-share damping.** Every score is multiplied by the cell's land share, which damps 38.8 % of the population
    by ×0.90.
  - **Albedo** is computed from top-of-atmosphere reflectance with a constant ten times too large (−0.018 for −0.0018).
  - **Water pixels** score as maximally sensitive.
  - **Silent coarsening:** `bestEffort` makes Earth Engine coarsen the season and quintile reductions without saying
    so.
  - **Classes** are truncated cell means.
  - **The hot season** is found from MODIS, which ends in late 2026 or early 2027.

## Decision

1. **Open sources only; no Earth Engine path.**

   | Input | Source |
   |---|---|
   | Sentinel-2 L2A | Earth Search `sentinel-2-c1-l2a`; Planetary Computer `sentinel-2-l2a` for 2022, where C1 has a gap |
   | Landsat 8/9 Collection 2 L2 | Planetary Computer; USGS M2M as a fallback for scenes it lacks |
   | Landsat Collection 2 L1 (replica albedo only) | USGS M2M |
   | MODIS LST (replica hot season) | Planetary Computer `modis-11A1-061` |
   | Air-temperature hot season (default) | CHELSA V2.1 1981-2010 monthly `tasmax` (CC0) |
   | LCZ | Demuzere et al. v3, Zenodo |
   | Age structure | WorldPop R2025A 1 km, year-matched (default); WorldPop 2020 constrained (replica) |
   | SHDI, IMR | CIESIN GRDI v1 components, from a copy each deployment keeps, put there by hand once; without it, ACI and GUHVI are not computed |
   | Water | OSM water polygons (osmdata.openstreetmap.de) |
   | Population density | the project's own population grid |

2. **Pixels become observations at ingest.**
   - Two loaders, `GreennessLoader` (role `greenness`) and `UrbanHeatLoader` (role `urban_heat`), compute zonal
     statistics and write `curated.observation` rows. Since [ADR 0028](0028-grid-values-are-stored-as-raster-files.md)
     their values on the grid are raster files, not rows. Since [ADR 0022](0022-raster-layers-are-loaders.md) the
     composites they measure are built by loaders of their own (`ndvi_year`, `s2_hot_season`, `landsat_hot_season`). Indicators read them through `ObservationInput`, as today. The
     planner still refuses `AssetInput`.
   - They share one package, `ghsci.imagery`: STAC search (the report basemap's, moved), windowed reads, block-wise
     compositing, exactextract zonal statistics, and provenance.
   - The package lives outside `ghsci/loaders/*.py`, so an imagery edit re-keys only these two loaders
     (`loader_code_files`).
   - No new dependency.
   - Green space and urban heat read imagery for every project, each as an optional step: an outage is a warning
     on the run.
     - *2026-11-17:* urban heat had a switch, off by default, while a season cost minutes of downloads. Reading the
       40 m averages through green's block store removed that cost, and the switch with it
       (`docs/superpowers/specs/2026-11-13-urban-heat-pipeline-design.md`, section 6).

3. **Two method profiles per family.** A setting in the family's section (`green_space.method`, `urban_heat.method`)
   chooses between them.
   - **`reviewed` (the default until 2026-12-01, see below):** legacy's method where legacy is right, with each defect fixed and listed in the
     deviation register:
     - SCL cloud mask; the buffered extent; 40 m pixels with coverage-weighted means; the published annual-mean NDVI ≥ 0.2;
       - *2026-11-16:* 40 m, not 10 m. It is the stored average legacy read, a sixteenth of the pixels, and each tile
         is read on its own pixels (`docs/superpowers/specs/2026-11-16-green-index-40m-design.md`);
     - for heat:
       - *2026-11-17:* Sentinel-2 at the same 40 m, through the same read and block store, and Landsat on each
         scene's own 30 m pixels through that store; values reach 1 km squares and cells by exact coverage
         (`docs/superpowers/specs/2026-11-13-urban-heat-pipeline-design.md`; the measurements are in
         `METHODOLOGY_DECISIONS.md`);
       - the CHELSA air-temperature hot season (MODIS and fixed months as settings), on the last complete season;
       - Landsat 8 and 9; surface-reflectance albedo with the published constant;
       - water masked, no land-share damping;
       - per-city min-max normalisation (winsorised as a setting);
       - the project grid with a 1 km smoothing scale; the majority LCZ class per cell;
       - classes assigned per cell from exact quintiles;
       - WorldPop R2025A.
   - **`legacy_ee`:** an exact replica of legacy's `earth-engine` branch @ `9bdbad12`, defects included, for continuity
     with legacy's published figures. It emulates Earth Engine:
     - the RMS pyramid-level rule above, with mask-weighted pyramids;
     - QA60 rebuilt from `MSK_CLASSI` in the public Sentinel-2 bucket;
     - QA60 and Landsat `QA_PIXEL` read as top-left samples;
     - LCZ as a mask-weighted mode;
     - the weighted `reduceRegion` percentile;
     - the region simplified as a 50 m Douglas-Peucker in the project CRS (≡ Earth Engine's `simplify(100)` of the
       planar region);
     - WorldPop pyramids anchored at the Earth Engine asset's origin;
     - for heat, the 1 km EPSG:4326 lattice and 1 km cells, with centre-inside min/max;
     - for heat, legacy's inputs and arithmetic: TOA albedo, land-share damping, MODIS hot season;
     - for green space, the 40 m pyramid sampled at 50 m.
   - **Not tied to `ProjectConfig.methodology`.** `legacy_v4_16` describes `main` @ `08f9614e`, which has neither
     family. It is also the project default, so binding the replica to it would switch legacy's defects on by
     default.
   - **"Restore default settings" returns both families to the default.**
   - *2026-12-01, the owner's decision:* for now ghsci is to give legacy's figures, so the default of
     `green_space.method` is `legacy_ee`; `reviewed` is the setting to choose. A project that names no method moves
     to the replica on its next run. Urban heat follows once its replica is on `main`; until then it has the
     reviewed method only. This overrides "The replica as the default" under the rejected alternatives, whose
     cost stands: the replica copies legacy's defects into every project that names no method.
   - *2026-12-07:* for green space, `legacy_ee` is no longer the emulation above: Earth Engine itself evaluates
     legacy's expression, and `legacy_ee_scl` adds the scene classification as its mask
     ([ADR 0023](0023-green-index-from-earth-engine.md)). The emulation is removed from green; urban heat's replica is
     still to come.

4. **Inputs are the latest, and their versions are recorded.**
   - A run fetches the current version of each input. It records that version in the composite's STAC provenance and
     on the data page: scene ids, OSM extract timestamp, water-polygon date, WorldPop release, LCZ version, GRDI
     version, CHELSA version.
   - A replication run pins every input to the reference run's version. An input that cannot be pinned is reported as
     an input difference, not a method difference.
   - Example: Copenhagen's only residual against legacy was the coastline's date. Legacy's copy of the OSM water
     polygons is from May 2025, and the current file maps the Lynetteholm land reclamation.

5. **The replica is held to the certification.**
   - The seven reference runs' outputs (every `guhvi_*` table, the LPUGS polygons and the 50 m NDVI raster) become
     test fixtures in the replica's first PR. They bring their stored land share, so the coastline is pinned.
   - The margins are the certification's.
   - Class 5 is judged by which cells are in it, outside a ±0.5-point band at the cut-off, because its share moves
     in steps of one cell's population whenever a cell sits at the quantile.

6. **Credentials stay server-side:**
   - a USGS M2M token for the replica's TOA albedo and as the Landsat fallback (without it, the replica's albedo
     comes from surface reflectance and the run says so);
   - none for GRDI: NASA serves it behind a login, whose tokens last 60 days, and the Global Data Lab's non-commercial
     terms on its SHDI layer leave a public copy open, so an operator copies the files to the server once;
   - none for green space.

## Rejected

- **An Earth Engine path, even optional:** an account, a quota, private assets nobody can re-create, and undocumented
  evaluation rules.
- **The replica as the default:** it copies the defects listed above into every new project.
- **Only the reviewed method:** ghsci could then never give legacy's figures, nor continue a legacy series.
- **Freezing production inputs at legacy's editions** (the 2025 coastline, WorldPop 2020): older and less accurate
  for a present-day indicator. Pinning belongs to replication runs.
- **xarray, dask, odc-stac or pystac-client in v1:** the measured runs need none of them. odc-stac is the first thing
  to add if metropolitan mosaics become the bottleneck.

## Consequences

- **Two code paths per family.** The replica is a port of the parity scripts (about 600 lines) and is tested against
  the fixtures.
- **The replica cannot reproduce the hot season** for target years after MODIS ends (late 2026 or early 2027); the
  reviewed default does not depend on MODIS.
- **The class-5 share is fragile by construction** in both profiles. It must not be compared across cities, and
  validation uses class-5 membership.
- **Disk and network.** An estimated 6-12 GB of Sentinel-2 reads per city-year at 1,000 km², still to be measured by
  the sweep. The composites go into the shared Tier-2 cache.
- **Delivery order, green space first** (about 26 developer-days in all). Each loader's spec
  (`docs/architecture/specs/loaders/<role>.md`) and its `METHODOLOGY_DECISIONS.md` entries ship in the PR that
  ships its code.
  1. `ghsci.imagery` and `GreennessLoader` (`reviewed`).
  2. The LPUGS access chain, which becomes one registry row if a single destination registry lands first.
  3. The settings UI.
  4. The `legacy_ee` green-space profile, with the fixtures.
  5. `UrbanHeatLoader` and the GUHVI indicators (`reviewed`).
  6. The report pages.
  7. The `legacy_ee` heat profile.
  8. A nine-city sweep on the server.
