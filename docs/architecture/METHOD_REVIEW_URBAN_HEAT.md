# Method review: urban heat vulnerability index (GUHVI)

Date: started 2026-12-11, kept up to date as the work finds points. Status: proposals,
none decided.

This is a method review: weak points of what the product reproduces today, each with a
suggestion and the place the change would live. It decides nothing. What a method review
is, and the path from review to decision to code, is at the top of
[`METHOD_REVIEW_GREEN_SPACE.md`](METHOD_REVIEW_GREEN_SPACE.md).

The product computes the index legacy's way on both routes: `legacy_ee` with legacy's
own sources on Earth Engine, `legacy_open` with open sources and the same formulas
(design: `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md`).
Every point below is a change for a later release; none is in the code.

Evidence is marked *measured* (with date and cities), *from legacy's code* (with lines of
`process/subprocesses/_earth_engine_indicators.py`, written `legacy:N`) or *not measured*.

## Summary

| # | Weak point | Suggestion | Effort |
|---|---|---|---|
| 1 | The vulnerable share divides by a total population raster that need not equal the sum of its own age bands | divide by the sum of the age bands | low |
| 2 | Age profiles are one per administrative unit, so the vulnerable share and child dependency are flat across a city | say so in the output; consider dropping them where flat | method decision |
| 3 | A rate of exactly 0 is treated as no data | keep 0 as a value | low |
| 4 | Population density is one raster pixel read at the cell centre | the people in the cell over the area populated, from the project's cells | low |
| 5 | Ranges come from single edge pixels (min-max over the region) | robust ranges (percentiles) | method decision |
| 6 | The season and the scenes (from the design's starting list) | see the list below | per item |
| 7 | A square on the region's edge weighs its inputs by Earth Engine's approximate share of it inside the region | the exact share | low |

## 1. Vulnerable share: total band, not the age bands' sum

**Legacy** (*from legacy's code*, `legacy:1512-1545`): per WorldPop pixel, the people
under 5 and 65 and over, divided by the image's separate `population` band, times 100.

**Weak point.** The `population` band is a separate raster: where it differs from the
sum of the age bands, the share moves for reasons that are not about age. Legacy's
Las Palmas share ranges 0.6-20.3 %, mean 12.7 %, while Spain's age structure gives about
24.5 % (*measured* 2026-12-11 on WorldPop R2025A national totals; that legacy's spread
comes from the denominator is inferred from the recipe, *not measured* on Earth Engine).

**Suggestion.** Divide by the sum of the age bands, so the share is a share of the
people the bands count. Lives in the ages step of both routes (`heat_inputs`).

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

**Legacy** (`legacy:1676-1923`): each input is scored on its minimum and maximum over the
region. One edge pixel moves every cell's score.

**Suggestion.** Percentile ranges (e.g. 2nd-98th). Method decision.

## 6. Starting list from the design

From the design's section 11, each to be written out as the points above:
MODIS five-year season vs CHELSA; partial seasons; Landsat 8 only vs 8+9; albedo on TOA
with a constant ten times the published one; QA60 empty 2022-01-25 to 2024-02-27 vs SCL;
quality bands sampled at a block's top-left; water not masked in LST; NDVI/NDBI from band
means vs per-scene; two grids and 1 km vs finer own-pixel inputs (#976); land share from
coastlines vs imagery; SHDI/IMR vs GRDI; WorldPop mosaic with no year vs R2025A; a shared
monthly NDVI layer for green and heat (`METHOD_REVIEW_SATELLITE_LAYERS.md` §1, §5).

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
