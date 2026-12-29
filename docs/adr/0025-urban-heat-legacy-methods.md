# 25. Urban heat runs legacy's method, on Earth Engine or on open data; the hot season is a loader

- **Status:** Accepted — 2026-12-12. Built in slices 1-6 of the design; proven live on Earth Engine and on open data
  (Consequences).
- **Deciders:** Rossano (owner)
- **Supersedes in part:** [ADR 0019](0019-green-space-and-urban-heat-from-open-imagery.md) decision 1 and its "An
  Earth Engine path, even optional" and "The replica as the default" rejections, for urban heat (ADR 0023 did the
  same for green space); [ADR 0022](0022-raster-layers-are-loaders.md) decision 4 (reversed);
  [ADR 0024](0024-source-pins.md) decision 4 (amended for the hot season).
- **Related:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` (the design);
  legacy GHSCI `global-indicators`, branch `earth-engine` @ `9bdbad12`
  (`process/subprocesses/_earth_engine_indicators.py`);
  [`METHOD_REVIEW_URBAN_HEAT.md`](../architecture/METHOD_REVIEW_URBAN_HEAT.md) (the proposed changes);
  [`specs/loaders/heat_season.md`](../architecture/specs/loaders/heat_season.md),
  [`specs/loaders/landsat_hot_season.md`](../architecture/specs/loaders/landsat_hot_season.md),
  [`specs/loaders/s2_hot_season.md`](../architecture/specs/loaders/s2_hot_season.md),
  [`specs/loaders/urban_heat.md`](../architecture/specs/loaders/urban_heat.md);
  [the evidence report](../superpowers/reports/2026-12-10-urban-heat-slice-4-evidence.md).

## Context

The urban heat vulnerability index (GUHVI) should reproduce legacy GHSCI by default, as the green index does (ADR
0023). Legacy computes it in Google Earth Engine: a hot season from five years of MODIS day temperature, Landsat 8 and
Sentinel-2 composites over that season, and inputs from its own Earth Engine assets (SHDI, IMR, coastlines). The app's
own method ("reviewed", ADR 0019) used open data, a CHELSA climatology for the season and its own formulas; its figures
were not legacy's, and comparing them could not say whether a difference came from the method or the data.

The owner's rule (2026-12-11): both routes run legacy's method, formula for formula; a route may differ only in where
its data comes from. Data that differs (another population raster, a newer release) is not a failure, as long as the
method is computed the right way. Improvements to the method go to the method review, for a later release.

| Approach | Matches legacy | Depends on | Picked |
|---|---|---|---|
| Legacy's method on Earth Engine, legacy's assets | Same inputs, about 1e-4 per cell | Earth Engine credential on the server | Yes, default |
| Legacy's method on open copies of its data | Same formulas; inputs agree where the data is the same | Planetary Computer, Earth Search, USGS, Zenodo, WorldPop, GRDI by hand | Yes |
| The app's reviewed method (CHELSA season, own formulas) | No | Open data | No, removed |

## Decision

1. **Two methods, both legacy's.**
   - `legacy_ee` (the default): Earth Engine with legacy's own data — MODIS MOD11A1, Landsat 8, Sentinel-2, the
     local climate zone map, WorldPop GP 100 m age structure, and the GUHVI assets (SHDI, IMR, coastlines).
   - `legacy_open`: the same formulas on open copies — MODIS and Landsat 8 through Microsoft Planetary Computer,
     Landsat top-of-atmosphere through USGS M2M, Sentinel-2 through Earth Search (Element 84), the climate zone map
     v3 from Zenodo, WorldPop R2025A, GRDI v1 (copied by hand, DEPLOY.md) and the OpenStreetMap water polygons.
   - The reviewed method and CHELSA are removed, with their settings and maps.
2. **The hot season is a loader, `heat_season`.** It reverses ADR 0022 decision 4. Only a loader is an upstream with
   its own pin: the season is decided once, and the two composites and the index read it, so they cannot disagree.
3. **The season's pin is `heat_season`'s.** It amends ADR 0024 decision 4: the window is pinned once, on the season;
   the composites pin their scenes under the window they are given.
4. **Layers stay separate from the index** (ADR 0022). `landsat_hot_season` and `s2_hot_season` hold legacy's two
   grids; `urban_heat` computes the index from them and the other inputs, each project cell taking the
   coverage-weighted mean of the legacy cells it touches.
5. **Legacy's `POPD` is replaced by the project's population layer** (owner, 2026-12-11). Population is the project's
   own choice; the method is legacy's. *Amended 2026-12-29 (owner):* the density is the people inside each of legacy's
   squares over its area, and its range is over those squares. Legacy reads a 1 km raster pixel by pixel, for the
   value and for the range; doing the same on a 100 m raster scored 1 km densities on a scale that ended at the most
   crowded 100 m pixel, and read one pixel per square on an uploaded file.
6. **Checks against legacy are method checks:** about 1e-4 per cell on the same data. Different data is not a
   failure. A run outside what legacy's study covered says "not checked against legacy" in its details.
7. **One reset after deploy.** Every project's data phase says its settings changed, and its next run measures heat
   again under `legacy_ee`; the removed settings and maps are listed in the CHANGELOG's Unreleased heat entry.

## Rejected

- **The reviewed method, kept beside the two legacy methods:** its figures are not legacy's, and two methods of our
  own would need two reviews. Its improvements are proposals in the method review.
- **The season as a function each layer calls** (ADR 0022 decision 4): two layers could find two seasons, and the
  season had no pin of its own.
- **A CHELSA climatology season:** not legacy's season. Kept as a proposal (method review, point 6).

## Consequences

- **Proven:**
  - `legacy_ee` on Earth Engine (2026-12-12, seven reference cities): the season, both layers, every input and the
    study's protocol pass; `aci` differs from legacy in 3 of 138 cells in Copenhagen and 1 of 58 in Las Palmas, at
    the region's edge, with no class change (evidence report, "Earth Engine tests").
  - `legacy_open` on open data (seven cities): inputs read from legacy's own sources agree (`lst`, `lsa`, `lcz`,
    `shdi`, `imr` concordance 1.000) (evidence report, "Seven cities").
  - The release's live run (`legacy_open`, Las Palmas and Tallinn): 6 passed.
- **Saving is faster:** the observation save reads back the rows it wrote only when a later step asks. Rewriting
  376,000 values of Turin's size (31,351 cells × 12 keys, a synthetic probe on DuckDB) takes 3.5 s instead of 11.6 s.
- **The server depends on Google Earth Engine** for the default, as green does (ADR 0023): without the credential the
  heat steps fail and name the missing setting. `legacy_open` needs none of it, but needs the download store on: it
  keeps the water polygons (864 MB) there.
- **Known limits:**
  - An Earth Engine asset id does not change when its data is reprocessed, so a pin cannot see it.
  - The catalogues lag a season's end by a few days, so a season run days after it ended can be composited short
    of its last scenes, and pinned that way (METHOD_REVIEW_URBAN_HEAT.md, point 20).
  - "Not checked against legacy" shows only in the run's details (METHOD_REVIEW_URBAN_HEAT.md, point 21).
- **Legacy's defects come with both methods**, as with green (ADR 0023). Each is listed with a suggestion in the
  method review; none is fixed here.
