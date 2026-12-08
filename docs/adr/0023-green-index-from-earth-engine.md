# 23. The green index can come from Earth Engine, which gives legacy's figures exactly

- **Status:** Accepted — 2026-11-30. Amended 2026-12-07: `legacy_ee` on Earth Engine is the default in the same
  change (decision 7), and the route plugs into the `ndvi_year` layer loader of
  [ADR 0022](0022-raster-layers-are-loaders.md). Built and proven live on the seven reference cities (Consequences).
- **Deciders:** Rossano (owner)
- **Supersedes, for green space only:** [ADR 0019](0019-green-space-and-urban-heat-from-open-imagery.md) decision 1
  ("Open sources only; no Earth Engine path") and two of its "Rejected" bullets ("An Earth Engine path, even
  optional" and "The replica as the default"). Urban heat is not changed.
- **Related:** `docs/superpowers/specs/2026-11-30-green-index-earth-engine-design.md` (the design);
  legacy GHSCI `global-indicators`, branch `earth-engine` @ `9bdbad12` (`lpugs_analysis`);
  [ADR 0022](0022-raster-layers-are-loaders.md) (the year's NDVI is a layer loader);
  [`specs/loaders/ndvi_year.md`](../architecture/specs/loaders/ndvi_year.md);
  [`specs/loaders/greenness.md`](../architecture/specs/loaders/greenness.md);
  [`METHODOLOGY_DECISIONS.md`](../architecture/METHODOLOGY_DECISIONS.md).

## Context

The green index (large public urban green space, LPUGS) should reproduce legacy GHSCI by default, exactly, with one
pipeline that does not branch by year. Legacy computes it in Google Earth Engine. ADR 0019 ruled out any Earth Engine
path and built an open-data imitation of it. The study since then found:

- Legacy's results are one run per city, all on 2025 imagery (`tests/fixtures/legacy_ee/MANIFEST.json`, 7 cities). No
  legacy result uses the 2022-01-25 to 2024-02-27 window in which Earth Engine's `QA60` band is empty.
- Earth Engine asked for legacy's composite on the city's own 50 m grid equals legacy's stored raster pixel for pixel
  (parity study, 7 cities; again for Las Palmas 2025 on 2026-11-30). A city's request takes 8-49 s.
- A fixed planet-wide grid queried afterwards is not exact (UTM 40 m: RMSE 0.0009 Las Palmas, 0.029 Olomouc;
  latitude/longitude: worse, 2 parks swapped in Las Palmas). A planet export would take weeks to months of Earth
  Engine time and 200-400 GB a year.
- ESA's own archive (Copernicus Data Space) reproduces the 2025 scene list exactly but not the parks (20 green parks
  against legacy's 18, cause not found), and a first run takes about 27 minutes because of ESA's request limits.

| Approach | Matches legacy | First run | Depends on | Picked |
|---|---|---|---|---|
| Earth Engine on demand, city grid | Exactly | Seconds | Google Earth Engine account on the server | Yes |
| Earth Engine planet file, queried locally | Same parks in 2 cities, pixels differ | Seconds, after weeks of export | Google, plus 200-400 GB a year to host | No |
| ESA files per city (Copernicus Data Space) | Close; 2 parks flip in Las Palmas | About 27 min, then cached | Free ESA account | No |

## Decision

1. **Earth Engine evaluates legacy's own expression for the project's year, region and grid.** One pipeline for every
   year; no date rule in our code.
   - `COPERNICUS/S2_SR_HARMONIZED`, filtered to the bounds of the region's 1,600 m buffer (legacy's, fixed), 1 January
     to 1 January, `CLOUDY_PIXEL_PERCENTAGE` under `max_scene_cloud_pct`, cloud mask, divided by 10000,
     `normalizedDifference(B8, B4)`, mean.
   - Legacy's grid: 50 m in the project's metric CRS, on multiples of 50 m, over the bounds of the region simplified
     by 50 m. Pixels whose centre is outside the region are no data. Bands returned: the NDVI mean and the count of
     clear observations.
   - Zonal means as today: pixel centre inside, plain mean.
2. **`green_space.method` has three values** (under `x-ui: advanced`; `ndvi_threshold`, `year` and
   `max_scene_cloud_pct` keep their meaning for all three; `resolution_m` and the buffered region stay `reviewed`-only):

   | Value | Label (en) | What it does |
   |---|---|---|
   | `reviewed` | Open data (no Google) | The open-data pipeline of ADR 0019, unchanged. |
   | `legacy_ee` | Legacy (Earth Engine) | Legacy's expression, `QA60` cloud mask, exactly as legacy ran. |
   | `legacy_ee_scl` | Legacy, better cloud mask (Earth Engine) | The same, masking with the scene classification (`SCL_EXCLUDED`) instead of `QA60`. |

   `reviewed` and `legacy_ee` keep their names, so stored drafts and snapshots stay valid and nothing is migrated.
   Only `legacy_ee`'s implementation changes (the open-data imitation of Earth Engine is deleted), and one value is new.
3. **Modules are separate.** `ghsci.imagery.earth_engine_client` is the one Earth Engine connection for the app: it
   reads the server credential, initialises once per process, retries transient errors and returns a GeoTIFF for an
   image on a grid; it knows nothing of green or heat. `ghsci.imagery.green_ee` holds green's recipe (both masks), its
   grid, extent and zonal means. The open-data route imports neither and is imported by neither.
   `NdviYearLoader.derive` (the year's NDVI layer, ADR 0022) picks the route by `method` in one place;
   `GreennessLoader` only measures the layer, with `green_ee.centre_means` under both Earth Engine methods.
4. **The source identity is the scene ids Earth Engine returns** for the filtered collection (one small metadata call,
   on a first run and on "Check for source updates"; an ordinary rerun asks for the pinned ids instead, [ADR 0024](0024-source-pins.md)). The composite is cached in the tier-2 artifact cache, keyed by recipe version (`ee-1`), method,
   region, grid and those scene ids. An identical re-apply reads nothing; a new or reprocessed scene rebuilds. The
   run's details record the method, collection and scene count; the layer's feature (from the composite's
   `meta.json`) records the scene ids and the request time.
5. **The credential is the server's, never a user's.** A Google Cloud service account registered for Earth Engine. Its
   Cloud project and its key file's path are `GHSCI_EARTH_ENGINE__PROJECT` and
   `GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE`. The key is never logged, never stored in a run's details, never
   sent to the browser. New dependency: `earthengine-api`.
6. **No silent fallback.** With no credential, Earth Engine unreachable or a request refused (quota, too large,
   timeout), the NDVI layer's step (`ndvi_year`) fails with a message naming the cause and green space is skipped.
   The phase succeeds with a warning, an earlier run's observations stay current and the next run tries again. A project computes with the method its settings name.
   No scene or no clear pixel is handled as before.
7. **`legacy_ee` on Earth Engine is the default, in this change (owner's decision, 2026-12-07).** Main had already
   made `legacy_ee` the default on 2026-12-01, when it was the open-data imitation; this change keeps that default
   and makes it Earth Engine. Nothing is migrated: a project that left the method empty gets `legacy_ee`, and one
   that stored `reviewed` keeps it. The step planned on 2026-11-30, which would have moved every project's draft to
   `legacy_ee` by a data migration, is not built.

## Rejected

- **Earth Engine planet file, queried locally:** not exact, and a planet export is weeks to months of Earth Engine
  time and 200-400 GB a year.
- **ESA files per city as the default:** 2 parks flip in Las Palmas, and a first run is about 27 minutes. Not built.
- **A second Earth Engine client or credential mechanism next to heat's, a year-based branch in green's code, and a
  silent fallback from Earth Engine to open data.**

## Consequences

- **Legacy's defects come with `legacy_ee`:** it reproduces legacy's known defects, including no cloud masking for
  imagery from 2022-01-25 to 2024-02-27. `legacy_ee_scl` is the choice without that defect.
- **The server depends on Google Earth Engine** for the two Earth Engine choices: an account, a quota and the service
  account's key. Open data (`reviewed`) needs none of it.
- **A request Earth Engine refuses as too large is not split.** Build that only if a real project hits it.
- **Urban heat does not change.** If heat adopts Earth Engine, it uses `earth_engine_client`.
- **Tests:** unit tests need no network. `tests/integration/test_green_space_earth_engine_live.py` is skipped without
  `GHSCI_EARTH_ENGINE__PROJECT`; it checks, for the 7 reference cities with `legacy_ee` on 2025, the raster against
  `tests/fixtures/legacy_ee/*_lpugs_ndvi50.tif` (more than 99.9 % of pixels within 1e-6) and the same green parks as
  legacy, and that `legacy_ee_scl` runs and differs. Run on 2026-12-07: in all 7 cities 100 % of pixels within
  1e-6 of legacy's raster and the same green parks, about 30 s a city; `legacy_ee_scl` runs and differs.
