# Green index from Earth Engine, on demand — design

- **Date:** 2026-11-30
- **Owner:** Rossano
- **Supersedes, for green space only:** ADR 0019 decision 1 ("open sources only; no Earth Engine path"), its
  rejection of "an Earth Engine path, even optional", and its rejection of "the replica as the default". Urban heat
  is not changed by this design.

## Intent

The green index (large public urban green space, LPUGS) should reproduce legacy GHSCI by default, exactly, with one
simple pipeline that does not branch by year. Legacy computes it in Google Earth Engine. Asking Earth Engine for the
same computation is the only route that gives legacy's numbers exactly, and it is also the least code.

A user can switch the cloud mask to a better one in Settings, the same way other method choices are made there.

The open-data pipeline built in #926–#928 stays, as a clearly separated module and a third choice, so green can
still be measured without Google.

## What the study established (evidence for this design)

- Legacy's results are one run per city, all on **2025** imagery (`tests/fixtures/legacy_ee/MANIFEST.json`, 7
  cities). No legacy result uses the 2022-01-25 to 2024-02-27 window in which Earth Engine's `QA60` band is empty.
- Earth Engine asked for legacy's composite **on the city's own 50 m grid** equals legacy's stored raster pixel for
  pixel (parity study, 7 cities; again for Las Palmas 2025 on 2026-11-30). A city's request takes 8–49 s.
- A fixed planet-wide grid queried afterwards is not exact (UTM 40 m: RMSE 0.0009 Las Palmas, 0.029 Olomouc;
  latitude/longitude: worse, 2 parks swapped in Las Palmas). A planet export would take weeks to months of Earth
  Engine time and 200–400 GB a year. Rejected.
- ESA's own archive (Copernicus Data Space) reproduces the 2025 scene list exactly but not the parks (20 green parks
  against legacy's 18, cause not found), and a first run takes about 27 minutes because of ESA's request limits.
  Rejected as the default; not built.

## Goals

1. Default = legacy's green index, exact: Earth Engine evaluates legacy's own expression for the project's year,
   region and grid.
2. One pipeline for every year. No date rule in our code.
3. A Settings choice for the cloud mask, in the existing `green_space.method` field.
4. The open-data pipeline kept, isolated, selectable, unchanged in behaviour.
5. One Earth Engine connection for the whole app, shared with urban heat when heat adopts Earth Engine.

## Non-goals

- A planet-wide or precomputed layer; batch exports; Earth Engine assets.
- Moving the open-data pipeline to ESA's own archive.
- Changing urban heat.
- New observation keys, indicators or UI beyond the setting's labels.

## Anti-goals (a failure even if it works)

- Earth Engine code mixed into the open-data module, or the reverse.
- A second Earth Engine client or credential mechanism next to heat's.
- A year-based branch anywhere in green's code.
- Silent fallback from Earth Engine to open data: a project computes with the method its settings name, or fails
  and says why.

## Approaches considered

| Approach | Matches legacy | First run | Depends on | Picked |
|---|---|---|---|---|
| **Earth Engine on demand, city grid** | Exactly | Seconds | Google Earth Engine account on the server | **Yes** |
| Earth Engine planet file, queried locally | Same parks in 2 cities, pixels differ | Seconds, after weeks of export | Google, plus 200–400 GB a year to host | No |
| ESA files per city (Copernicus Data Space) | Close; 2 parks flip in Las Palmas | ~27 min, then cached | Free ESA account | No |

## The design

### Settings: `green_space.method` (existing field, new meaning, new default)

| Value | Label (en) | What it does |
|---|---|---|
| `legacy_ee` **(default from step 2)** | Legacy (Earth Engine) | Legacy's expression on Earth Engine, `QA60` cloud mask, exactly as legacy ran. |
| `legacy_ee_scl` | Legacy, better cloud mask (Earth Engine) | Same, masking with the scene classification (`SCL`) instead of `QA60`. |
| `reviewed` (default until step 2) | Open data (no Google) | The current open-data pipeline, unchanged. |

- Values `legacy_ee` and `reviewed` keep their names, so stored drafts and snapshots stay valid; no migration. Only
  `legacy_ee`'s implementation and the default change, plus one new value.
- `SCL` classes masked: the set `ghsci.imagery.scl.SCL_EXCLUDED` defines, so "better mask" means the
  same thing in both routes.
- `ndvi_threshold`, `year`, `max_scene_cloud_pct` keep their meaning for all three. `resolution_m` and the buffered
  acquisition region stay `reviewed`-only, as today.
- The field stays under `x-ui: advanced`; its help text says the two Earth Engine choices need the server's Earth
  Engine credential, and that `legacy_ee` reproduces legacy's known defects, including no cloud masking for imagery
  from 2022-01-25 to 2024-02-27.

### The Earth Engine route (`legacy_ee`, `legacy_ee_scl`)

For the project's year, Earth Engine evaluates legacy's expression (`global-indicators` `earth-engine` @
`9bdbad12`, `lpugs_analysis`):

`COPERNICUS/S2_SR_HARMONIZED`, `filterBounds` on the bounds of the region's 1,600 m buffer (legacy's, fixed, not
the project's `buffer_m`; it only sets the scene list, not the pixels), 1 January to 1 January,
`CLOUDY_PIXEL_PERCENTAGE < max_scene_cloud_pct`, mask (`QA60` bits 10 and 11, or `SCL` classes), divide by 10000,
`normalizedDifference(B8, B4)`, `mean()`.

- **Grid:** legacy's, as `legacy_ee.grid()` builds it today: 50 m in the project's metric CRS, on multiples of 50 m,
  over the bounds of the region simplified by 50 m. Pixels whose centre is outside the region are no data
  (`legacy_ee.inside()`).
- **Bands returned:** NDVI mean, and the count of clear observations per pixel (band 2, read by today's
  `_clear_median`).
- **Request:** one direct pixel request (`getDownloadURL` / `computePixels`) per run, GeoTIFF on that grid.
- **Zonal means:** today's `legacy_ee.centre_means` (centre-in, plain mean), unchanged.
- **Reuse key and new scenes:** `resolve_source_with_context` asks Earth Engine for the filtered collection's
  `PRODUCT_ID`s (one small metadata call), and those ids are the source identity, as STAC ids are today. An identical
  re-apply reads nothing; a new or reprocessed scene rebuilds.
- **Cache:** the downloaded raster goes through the existing tier-2 artifact cache, keyed by method, year, grid,
  region and scene ids.
- **Recorded:** method, Earth Engine collection and scene count in the run's details; scene ids and request time in
  the layer's feature (from the composite's `meta.json`).

### Module boundaries ("clearly separated")

- `ghsci.imagery.earth_engine_client`: the one Earth Engine connection: reads the server credential, initialises
  once per process, retries transient errors, and offers "evaluate this image on this grid and give me a GeoTIFF".
  No green or heat knowledge. If urban heat's work lands an equivalent client first, green uses that one instead.
- `ghsci.imagery.green_ee`: green's Earth Engine recipe (the expression above, both masks), its grid, extent and
  `centre_means`. It replaces the open-data imitation of Earth Engine in today's `ghsci.imagery.legacy_ee`.
- The open-data route keeps its modules (`sentinel2`, `composite`, `read`, `zonal`, …) and imports nothing from the
  two above, and they import nothing from it.
- `GreennessLoader.derive` picks the route by `method` in one place and calls one function per route.

Deleted: green's use of the open-data imitation of Earth Engine in `legacy_ee.py` (`scene_reader`, `_pyramid_40m`,
`_band`, `_flagged`, `_classi_href`, `QA60_EMPTY`, the Google bucket reads). `grid`, `inside` and `centre_means` move
to `green_ee`. Tests that pin the imitation for green are replaced by the Earth Engine route's tests.
*(Builder check, my call: the unmerged branch `feat/heat-legacy-replica` builds heat's own imitation on the same rules
in `ghsci.imagery.earth_engine`. Whatever of them heat still needs when it lands stays with heat; this work deletes
only what nothing on main uses after it. The real client is named `earth_engine_client`, so the two never share a
name.)*

### Credential (server-side, never per user)

- A Google Cloud service account registered for Earth Engine. Its key file path and the Cloud project id are server
  settings, in a settings section of their own following the `GHSCI_<section>__<field>` rule of `.env.example` (as
  the Earthdata token on the heat branch does), added empty to `.env.example`. *(Builder check, my call: green
  owns these names and the client; heat's work in flight brings no Earth Engine client of its own.)*
- The key is never logged, never stored in a run's details, never sent to the browser.
- New dependency: `earthengine-api` (latest).

### Failure

- No credential, or Earth Engine unreachable, or the request is refused (quota, too large, timeout): the greenness
  step fails with a message naming the cause. The phase succeeds with a warning, an earlier run's observations stay
  current, and the next run tries again (today's optional-loader behaviour). No silent switch to `reviewed`.
- No scene, or no clear pixel: unchanged (`_nothing_found`).

### Delivery in two steps (owner's decision, 2026-11-30)

1. **Earth Engine route, default unchanged.** Everything above, with `reviewed` still the default: the client, the
   credential settings, `green_ee`, the three choices, the live tests, the docs and ADR 0022. Nothing changes for any
   project until someone picks an Earth Engine choice.
2. **Default flip, once the server has the credential.** A separate small change: the default becomes `legacy_ee`,
   and **every existing project moves to `legacy_ee`** (owner's decision), including any that chose `reviewed` on
   purpose. Snapshots store the full config, so `reviewed` is explicit in every applied project and cannot be told
   apart from a deliberate choice.
   - The move rewrites each project's **draft** once (a one-time data migration). It is not a read-time rule in
     `normalize_draft`, which also reads snapshots: an old snapshot keeps reading as the `reviewed` it ran, so its
     audit record stays true.
   - Each project's next apply and run produce new green figures from Earth Engine. Earlier results are superseded
     through the usual result-set rules, never mutated.
   - The built-in Las Palmas example follows the default, refreshed through the existing example-drift detection.

## Tests

- **Unit, no network:** settings (three values; default `reviewed` in step 1, `legacy_ee` in step 2; old drafts
  still valid; step 2's migration moves drafts and leaves snapshots reading as they ran); resolver passes
  `method` through; route dispatch; the recipe builds the expected Earth Engine expression for each mask (serialised
  graph, no network) and asks for legacy's grid; credential missing gives the named failure; the key never appears in
  details or logs.
- **Live, skipped without the credential:** the 7 reference cities, `legacy_ee` on 2025, pixel-equal to
  `tests/fixtures/legacy_ee/*_lpugs_ndvi50.tif` and the same green parks as legacy; `legacy_ee_scl` runs and differs.
- The open-data route's existing tests run unchanged.

## Documents to change

New ADR 0022 recording this decision and what it supersedes in ADR 0019 (green only); ADR 0019 gets a pointer;
`docs/architecture/specs/loaders/greenness.md`; `METHODOLOGY_DECISIONS.md` (green entries);
`CONFIGURATION_REFERENCE.md`; `CACHING.md` (green's key); the setting's labels in `src/ghsci/i18n` (en, es); the
loader's module docstring; `CHANGELOG`.

## Left to the builder

- `getDownloadURL` or `computePixels`, and the GeoTIFF handling.
- How the client retries and what counts as transient.
- Whether the scene-id call and the pixel call share one built collection object.
- Splitting a request that Earth Engine refuses as too large: not built now. Build it only if a real project hits it.
