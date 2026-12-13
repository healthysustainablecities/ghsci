# Method review: urban heat vulnerability index (GUHVI)

Date: started 2026-12-11, kept up to date to 2026-12-12. Status: proposals,
none decided.

This is a method review: weak points of what the product reproduces today, each with a
suggestion and the place the change would live. It decides nothing. What a method review
is, and the path from review to decision to code, is at the top of
[`METHOD_REVIEW_GREEN_SPACE.md`](METHOD_REVIEW_GREEN_SPACE.md).

The product computes the index legacy's way on both routes: `legacy_ee` with legacy's
own sources on Earth Engine, `legacy_open` with open sources and the same formulas
(design: `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md`).
Every point below is a change for a later release; none is in the code. The decision
to run legacy's method on both routes, and to keep these as proposals, is
[ADR 0025](../adr/0025-urban-heat-legacy-methods.md).

Evidence is marked *measured* (with date and cities), *from legacy's code* (with lines of
`process/subprocesses/_earth_engine_indicators.py`, written `legacy:N`) or *not measured*.

## Summary

| # | Weak point | Suggestion | Effort |
|---|---|---|---|
| 1 | The vulnerable share divides by a total population raster that need not equal the sum of its own age bands | divide by the sum of the age bands | low |
| 2 | Age profiles are one per administrative unit, so the vulnerable share and child dependency are flat across a city | say so in the output; consider dropping them where flat | method decision |
| 3 | A rate of exactly 0 is treated as no data | keep 0 as a value | low |
| 4 | Population density is one raster pixel read at the cell centre | the people in the cell over the area populated, from the project's cells | low |
| 5 | Seven inputs' ranges come from single edge pixels (min-max over the region) | robust ranges (percentiles) for those seven | method decision |
| 6 | The season comes from five years of MODIS day temperature | a climatological season (e.g. CHELSA) | method decision |
| 7 | A square on the region's edge weighs its inputs by Earth Engine's approximate share of it inside the region | the exact share | low |
| 8 | A season that has not ended is composited from the scenes so far | keep refusing it; state the season's year where the index is shown | low |
| 9 | Landsat 8 only | Landsat 8 and 9 | low |
| 10 | Albedo from top-of-atmosphere, with a constant ten times Liang's, shadows not masked | Liang on surface reflectance, 0.0018, LST's mask | method decision |
| 11 | Sentinel-2's QA60 mask is empty from 2022-01-25 to 2024-02-27 | the scene classification (SCL) | low |
| 12 | One top-left quality pixel decides a whole block | mask at native resolution, then average | method decision |
| 13 | Water is not masked in surface temperature | mask water (QA bit 7) | low |
| 14 | NDVI and NDBI are ratios of block means | per native pixel and scene, then averaged | method decision |
| 15 | Two grids (1 km, or 100 m under 25 km²), coarser than the cells | one finer grid, or each cell's own pixels (#976) | method decision |
| 16 | Land share from a sea-only coastline snapshot scales every score | leave water out of the inputs; any land share from current imagery | method decision |
| 17 | SHDI and IMR from copies of unstated version and year | current, dated releases on both routes | method decision |
| 18 | WorldPop ages from a mosaic of no stated year | filter by the season's year | low |
| 19 | Two NDVI pictures, green's and heat's | one monthly NDVI layer | method decision |
| 20 | A season that ended days ago can be composited short of its last scenes | accept it some days after its end | low |
| 21 | "Not checked against legacy" is only in the run's details | show it on the Data page and in the report | low |
| 22 | Density on a projected raster that is not equal-area uses the map's pixel area | the geodesic pixel area | low |

## 1. Vulnerable share: total band, not the age bands' sum

**Legacy** (*from legacy's code*, `legacy:1512-1545`): per WorldPop pixel, the people
under 5 and 65 and over, divided by the image's separate `population` band, times 100.

**Weak point.** The `population` band is a separate raster: where it differs from the
sum of the age bands, the share moves for reasons that are not about age. Legacy's
Las Palmas share ranges 0.6-20.3 %, mean 12.7 %, while Spain's age structure gives about
24.5 % (*measured* 2026-12-11 on WorldPop R2025A national totals; that legacy's spread
comes from the denominator is inferred from the recipe, *not measured* on Earth Engine).

**Suggestion.** Divide by the sum of the age bands, so the share is a share of the
people the bands count. Lives in `imagery/legacy_heat_inputs.ages` (`legacy_open`) and
`imagery/heat_ee._popv` (`legacy_ee`).

## 2. Age profiles are per administrative unit

**Legacy.** WorldPop's age rasters spread one national or subnational age profile over
each unit's people.

**Weak point** (*measured* 2026-12-11): with R2025A, all 60 Las Palmas cells inside the
region carry one value (23.0972 %); child dependency is one value per city in legacy's
own runs of Las Palmas, Jibuti and Copenhagen. A flat input adds nothing to a
within-city ranking, but still enters the sub-index mean.

**Suggestion.** Report when an input is flat over the region; decide whether a flat
input should be left out of its sub-index. Method decision.

## 3. A rate of 0 is no data

**Legacy** (`legacy:1553-1557`, `1646-1650`): a vulnerable share or a child dependency
of exactly 0 is masked.

**Weak point.** A cell with people and nobody under 5 or 65 and over is a real 0, not a
missing value. *Not measured* how often it happens at 1 km.

**Suggestion.** Mask only where nobody lives. Ages step.

## 4. Population density: one pixel at the cell centre

**Legacy** (`legacy:1491-1497`): `GUHVI/POPD`, a 1 km people-per-km² raster, read at the
cell. The product reads the project's own population raster the same way and turns its
pixel into people per km² (design, option A, 2026-12-11).

**Weak point.** A pixel read at the centre ignores how much of the cell is populated
or covered; with a raster finer than the cell, Earth Engine's pyramid averages blocks
that need not line up with the cell.

**Suggestion.** The people in the cell over the area it covers, from the project's
cells (the method the product used before 2026-12-11: `_heat_population.density_on`, removed
in slice 4; in git history).

## 5. Ranges set by single pixels

**Legacy** (`legacy:1676-1923`): seven inputs (LST, albedo, NDVI, NDBI, climate zone,
population density, vulnerable share) are scored on their minimum and maximum over the
region; child dependency, SHDI and IMR on a fixed 0-100 (`legacy:1977-1978`, `1995-1996`,
`2013-2014`). One edge pixel moves every cell's score of the seven.

**Suggestion.** Percentile ranges (e.g. 2nd-98th) for the seven min-max inputs. Method
decision.

## 6. The season from five years of MODIS, not a climate

**Legacy** (*from legacy's code*, `legacy:1180-1325`): the hot season is the four
consecutive months with the highest mean, over the region, of each calendar month's
hottest MODIS day temperature (1 km) in the five years before the target year. The
window is then laid on the target year.

**Weak point.** Five years of daily day-time temperatures are a short, cloud-gappy record:
a single hot spell or a cloudy month moves the season, and the season can change from one
target year to the next for one city. Day temperature of the surface is also not the air
temperature a heat season usually means. *Not measured* how often the window moves.

**Suggestion.** A climatological season (e.g. the four hottest months of a 30-year
monthly mean of maximum air temperature, as CHELSA gives, which the product used before
ADR 0025). Lives in `heat_season`. Method decision.

## 7. Edge squares weigh by an approximate share

**Legacy** (`legacy:1364-1669`, `1948-1965`): every input is clipped to the region, and a
sub-index is the per-pixel mean of its inputs weighted by their masks. On a square the
region only partly covers, the clip mask is Earth Engine's estimate of the share inside:
eight scanlines in y, the x extent of each in 1/256 of a square, stored in 1/255 steps
(*measured* 2026-12-11 on rectangles and on the 92 edge cells of reference city `olo`: off the exact
share by up to 6/255; a sliver of a few thousandths can get no mask, and then the square has no
value). The age inputs score 0 with the buffer's whole mask where nobody lives, so the
error in the other inputs' weight moves the sub-index: up to 2.4 index points in the
seven reference cities.

`legacy_ee` uses Earth Engine's own mask (exported with its inputs) and so matches
legacy on every cell; `legacy_open` uses the exact share, so its edge squares differ
from what legacy would give with the same data (*measured* 2026-12-11: the exact share
leaves 35-120 edge cells per city off legacy's `hsi` by more than 1e-4, none inside).

**Suggestion.** The exact share on both routes: it is what the mask estimates. Lives in
`heat_inputs.ee_inputs` (stop passing `region_shares`).

## 8. A season that has not ended

**Legacy** (*from legacy's code*, `legacy:1305-1321`, `1343-1346`): the window is laid on
the target year with no check that it has ended (and a window from November ends in the
next year); the composites take whatever scenes exist so far.

**Weak point.** A run during the season composites part of it: a July run of a
June-September season has one month of four, and its figures change on the next run. The
product refuses a season that has not ended (and the year after the last MODIS year), so
the default year steps back to an older season instead (`heat_season`).

**Suggestion.** Keep refusing a partial season, and state the season's year wherever the
index is shown (Data page, report), so an older season is not read as this year's. Low.

## 9. Landsat 8 only

**Legacy** (`legacy:1343-1346`, `1388-1395`): surface temperature and albedo from
`LANDSAT/LC08` only.

**Weak point** (*from legacy's code*): Landsat 9 (from late 2021) carries the same
instruments and halves the revisit to 8 days; a four-month season has about half the
clear scenes it could have, which matters most in cloudy cities.

**Suggestion.** Landsat 8 and 9 together, the same masks and scale factors. Lives in
`landsat_hot_season` (both routes). Low.

## 10. Albedo on top-of-atmosphere, with a constant ten times the published one

**Legacy** (`legacy:1366-1401`): albedo is Liang's shortwave formula on Landsat 8
top-of-atmosphere reflectance, `(0.356 B2 + 0.130 B4 + 0.373 B5 + 0.085 B6 + 0.072 B7 -
0.018) / 1.016`; the cloud mask is QA bit 3 only.

**Weak point** (*from legacy's code*): Liang's formula is for surface reflectance, and
its published constant is 0.0018, not 0.018; the extra 0.0162 shifts every value by the
same amount, so the score (min-max over the region) is unchanged but the albedo shown is
not an albedo. Top-of-atmosphere reflectance adds the atmosphere's path radiance, and
cloud shadows (bit 4) are not masked.

**Suggestion.** Liang's formula on surface reflectance (`LC08/C02/T1_L2`, the same scenes
as LST) with 0.0018, and the same cloud and shadow mask as LST. Lives in
`landsat_hot_season`. Method decision (it changes the albedo shown).

## 11. Sentinel-2 cloud mask from QA60, empty for two years

**Legacy** (`legacy:1405-1430`): NDVI and NDBI scenes are masked by `QA60` bits 10 and 11,
among scenes under 90 % cloud.

**Weak point** (*measured* in the parity study, recorded in `imagery/ee_emulation.py`):
`QA60` is empty for scenes sensed from 2022-01-25 to 2024-02-27, so nothing is masked in
those seasons; a 90 % cloud filter lets nearly every scene in.

**Suggestion.** The scene classification (`SCL`: cloud, shadow, cirrus, snow excluded),
as green's `legacy_ee_scl` does (ADR 0023). Lives in `s2_hot_season`. Low.

## 12. Quality bands sampled at a block's top-left

**Legacy** (`legacy:1328-1335`, `1368-1372`, `1405-1420`): the masks are built from
quality bands, but the composites are read on a 1 km (or 100 m) grid, so Earth Engine
reads each band from a coarser pyramid level.

**Weak point** (*measured* in the parity study, `imagery/ee_emulation.py`): a level's
quality pixel is the block's top-left native pixel, not a summary of the block, so one
pixel decides whether a whole block of a scene is kept; the data bands are block means.

**Suggestion.** Mask at native resolution, then average: a block's value is the mean of
its clear native pixels. Lives in `landsat_hot_season` and `s2_hot_season`. Method
decision (it moves every value slightly).

## 13. Water is not masked in surface temperature

**Legacy** (`legacy:1328-1363`): the Landsat mask drops fill, dilated cloud, cirrus,
cloud and shadow (`QA_PIXEL` bits 0-4); water (bit 7) stays.

**Weak point** (*from legacy's code*): water is cooler by day than land, so a cell with a
river, a lake or a harbour reads cooler than its land does; only the sea share lowers the
score afterwards (point 16), and inland water not at all. *Not measured* in cells.

**Suggestion.** Mask water (`QA_PIXEL` bit 7) in LST. Lives in `landsat_hot_season`. Low.

## 14. NDVI and NDBI from band means

**Legacy** (`legacy:1430-1471`): per scene, NDVI and NDBI of the bands as Earth Engine
reads them at the output pixel (block means of each band, point 12), then their mean over
the season.

**Weak point** (*from legacy's code*): a ratio of block means is not the mean of the
pixels' ratios; a block half water and half vegetation gives a different NDVI from its
pixels'. Green's NDVI is computed per native pixel over a year (ADR 0023), so the same
place has two NDVIs.

**Suggestion.** NDVI and NDBI per native pixel and scene, then averaged. Lives in
`s2_hot_season`. Method decision.

## 15. Two grids, 1 km, coarser than the project's cells

**Legacy** (`legacy:866-890`): every input is read on a 1 km grid, or a 100 m one for a
region under 25 km²; the product's cells take the coverage-weighted mean of the legacy
cells they touch.

**Weak point** (*from legacy's code*): a 1 km cell mixes a park with the streets around
it, so the index cannot rank places inside a kilometre, and a region of 24 km² and one of
26 km² are measured at scales ten times apart. The product measured LST, albedo, NDVI and
NDBI on each cell's own pixels before ADR 0025 (issue #976 of this repository; removed).

**Suggestion.** One grid for every region, finer (e.g. 100 m), or the inputs on each
cell's own pixels as #976 did. Lives in `landsat_hot_season`, `s2_hot_season` and
`urban_heat`. Method decision.

## 16. Land share from a coastline snapshot

**Legacy** (`legacy:974-1038`, `1084-1101`): each 1 km square's share of land is 100 minus
its overlap with OpenStreetMap's sea polygons (an Earth Engine copy updated on 2 May of
one year), and every input's score is multiplied by it.

**Weak point** (*from legacy's code*): sea only (a lake or a wide river counts as land),
from a fixed snapshot; and multiplying a score by the land share pulls a coastal square's
heat score down even where its land is hot.

**Suggestion.** Leave water out of each input (point 13) and score the land that remains,
instead of scaling the score; if a land share is kept, take it from current imagery (e.g.
a water class) for all water. Lives in `imagery/legacy_heat_inputs.py` (`land_share`),
`imagery/heat_ee.py` and `urban_heat`. Method decision.

## 17. SHDI and IMR from copies of unstated provenance

**Legacy** (`legacy:1655-1669`): SHDI and IMR are read from `GUHVI/SHDI` and `GUHVI/IMR`,
assets of the `ee-global-indicators` project; their source versions, years and terms are
not stated. `legacy_open` reads GRDI v1's SHDI and IMR layers (CIESIN), whose SHDI
derives from Global Data Lab's SHDI v4.0 under non-commercial terms.

**Weak point** (*from legacy's code*): the two routes' deprivation may differ in version
and year, and neither need be the current release (Global Data Lab updates SHDI regularly).

**Suggestion.** Read SHDI from Global Data Lab's current release with its year, and infant
mortality from a dated, documented source, the same on both routes. Lives in
`imagery/legacy_heat_inputs.deprivation` and `imagery/heat_ee.ASSETS`. Method decision (and a licence decision).

## 18. WorldPop ages from a mosaic with no year

**Legacy** (`legacy:1499-1546`, `1560-1639`): the age shares are computed on
`WorldPop/GP/100m/pop_age_sex_cons_unadj` mosaicked with no year filter, so the mosaic
takes whichever year's image lies on top (`.mosaic()` at `legacy:1546`, `1637-1639`).
`legacy_open` reads WorldPop R2025A for the
season's year.

**Weak point** (*from legacy's code*): the year the ages stand for is not stated and need
not be the season's.

**Suggestion.** Filter by the season's year (or the nearest one held). Lives in
`imagery/heat_ee._ages` (`legacy_ee`). Low.

## 19. Two NDVI pictures for green and heat

**Legacy** (`legacy:1430-1449`; green: `METHOD_REVIEW_SATELLITE_LAYERS.md` §1): heat's
NDVI is a four-month band-mean NDVI on a 1 km grid; green's is a yearly per-pixel NDVI at
50 m.

**Weak point** (*from legacy's code*): two downloads and two answers for the same
vegetation.

**Suggestion.** One monthly NDVI layer, from which green takes the year and heat the
season (`METHOD_REVIEW_SATELLITE_LAYERS.md` §1, §5). Lives in the layer loaders (ADR 0022).
Method decision.

## 20. A season that ended days ago can be short of its last scenes

**Product** (*not measured*): the catalogues (Planetary Computer, Earth Engine) publish
MODIS and Landsat days after acquisition; a season is accepted once its end date has
passed, and a scene search right after that finds the last days missing.

**Weak point.** A run a few days after a season ends composites it short of its last
scenes, and pins those scenes; an explicit year on 1-10 January passes the MODIS check
before December's days are published. *Not measured* how often.

**Suggestion.** Accept a season (and a MODIS year) only some days after its end (e.g. 16
days, a Landsat revisit and processing), and say so when it is refused. Lives in `heat_season`. Low.

## 21. "Not checked against legacy" is only in the run's details

**Product** (*not measured*): a run outside what legacy's study covered (another buffer, a
region under 25 km², a season before 2025 and others) records
`not_checked_against_legacy` in its `details_json`
(`loaders/builtins/_urban_heat_legacy.py`).

**Weak point.** Nobody reads `details_json` on the Data page or in a report, so figures
outside the checked range look as checked as the others.

**Suggestion.** Show it on the Data page next to the heat step and in the report's heat
inputs. Low.

## 22. Density on a projected raster that is not equal-area

**Product** (*not measured*): `imagery/legacy_heat_inputs.py` turns a population raster's
people per pixel into people per km² with the pixel's area: geodesic for a raster in
degrees, the CRS's own area otherwise.

**Weak point.** A projected CRS that is not equal-area (e.g. an uploaded raster in
EPSG:3857) has pixels whose ground area is not their map area: off by a factor of
1/cos² of the latitude (about 1.3 at Las Palmas, 2 at 45°).

**Suggestion.** The geodesic pixel area for any CRS (or only an equal-area CRS taken
as is). Lives in `legacy_heat_inputs`. Low.
