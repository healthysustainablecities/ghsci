# Method review: one satellite layer for several indices

Date: 2026-12-03. Status: proposals, none decided.

This is a method review: weak points of what the product reproduces today, each with a
suggestion and the place the change would live. It decides nothing. What a method review
is, and the path from review to decision to code, is at the top of
[`METHOD_REVIEW_GREEN_SPACE.md`](METHOD_REVIEW_GREEN_SPACE.md).

The subject: green space and urban heat both read vegetation (NDVI) from Sentinel-2, each
by its own recipe. The product keeps both recipes as they are, so that each index
reproduces its own reference. This review asks what it would take, and what it would
change, to read one layer for both. The software side (how layers are declared, keyed
and stored so that one layer is a change of declaration) is the design
`docs/superpowers/specs/2026-12-03-sources-and-indices-design.md`.

Evidence marked *measured* is from 2026-12-03, Santo Domingo, year 2025, the product's
own run and a scratch experiment. Everything else is marked *not measured*.

## The recipes today

| | Green, legacy method (default) | Green, reviewed method | Urban heat |
|---|---|---|---|
| Scenes | every scene of the calendar year | every scene of the calendar year | the four hottest months |
| Cloud rule | legacy's QA60 bits; none from 2022-01-25 to 2024-02-27 | scene classification | scene classification, water also removed |
| Pixels read | 10 m, averaged 4 x 4 over valid pixels | the file's 40 m average | the file's 40 m average |
| Output grid | 50 m on the project's metric CRS | 40 m on the scenes' own grid | 40 m on the scenes' own grid |
| Area | the region, without its buffer | the buffered region | the buffered region |
| Unit of the mean | a scene | a pass (its tiles together) | a pass |
| Bands | NDVI | NDVI | NDVI, built-up index |

## Summary

| # | Weak point | Suggestion | Effort |
|---|---|---|---|
| 1 | Two recipes give two different NDVI for the same place and months | one recipe for every index | method decision |
| 2 | The cloud rule differs, and legacy's masks nothing for two years | the scene classification for all | in the green review, point 7 |
| 3 | The pixel grid differs (50 m and 40 m) | one grid | low once 1 is decided |
| 4 | The area differs (with and without the buffer) | the buffered region for all; an index crops | low |
| 5 | A year and a season are built apart | months as the unit; a period is a sum of months | medium; needs a fixed grid rule first |
| 6 | Water is removed for heat only | one rule on water, stated per index at extraction | low |

## 1. Two recipes, two NDVI

**Evidence, measured.** Hot-season NDVI (June to September) taken from the legacy green
recipe's monthly layer, against heat's own layer, on the 36,463 pixels both hold: mean
difference -0.028, median absolute difference 0.033, 95th percentile 0.15, correlation
0.96. All 52 of heat's scenes are among green's 164: the same scenes, read differently.

**Why weak.** A user who sees two NDVI layers on the map for one city will ask which is
right. Twice the scenes are read. A threshold tuned on one layer does not transfer to
the other.

**Suggestion.** One recipe: scene classification for cloud, the file's 40 m average, the
scenes' own grid, the buffered region, months as the unit. Green reads the NDVI band
over the year; heat reads NDVI and the built-up index over its season.

**What it changes.** Green under the legacy method would no longer reproduce legacy's
raster: the 0.2 line would be applied to slightly different values, so some parks would
change side. How many: *not measured*. Heat would not change if its recipe is the one
kept.

**Where.** The declarations of the two loaders (the recipe each names). The legacy
recipes stay in the table, as `green_space.method: legacy_ee` stays a setting, so
legacy's figures remain reproducible.

**Not known.** The number of parks changing side per city, and the change in the share
of population with access. One run on the seven reference cities answers both.

## 2 to 4. Cloud rule, grid, area

They are the parts of point 1, listed apart because each can be decided alone.

- **Cloud rule.** Already point 7 of the green-space review, with its evidence (Las
  Palmas green share from 19.8 % to 4.6 % with no mask).
- **Grid.** 50 m on the metric CRS is legacy's Earth Engine request, not a property of
  the data. On the scenes' own 40 m grid no pixel is resampled.
- **Area.** Legacy reads the region only, so a park at the edge is seen in part (point 8
  of the green-space review). Reading the buffered region and cropping at extraction
  gives every index the same layer. Values inside the region do not depend on the area
  read, provided the grid is the same: *not measured*.

## 5. A year and a season

**Today.** The year's layer and the season's layer are built separately, each from its
own scenes, even where the recipe is the same.

**Suggestion.** Keep each layer per month, as sum and count. A period is then the sum of
its months, and two periods share the months they have in common.

**Evidence, measured.** For the legacy green recipe, the annual mean rebuilt from twelve
monthly sums and counts equals the product's stored composite on all 36,534 pixels, bit
for bit. The twelve files are 6.4 MB against 0.18 MB for the annual one.

**What stands in the way.** Found in the code, not measured:
- Three of the four recipes place their pixel grid from the scenes found
  (`imagery/read.py` `common_grid`: the corner most scenes carry). A year's scenes and a
  season's can give grids half a pixel apart, and then no month is shared. A grid rule
  that ignores the scene list is needed first, and it changes values.
- Scenes are added in id order. Grouping by month changes the order of the additions, so
  on large grids a last-bit difference is possible, and a pixel exactly on the 0.2 line
  could change side. The one-city result above does not rule it out.
- A Sentinel-2 pass must go whole into one month; near 160°E a pass crosses midnight UTC.
- Storage is about eighteen times a single layer's.

**Where.** Inside `loaders/builtins/_imagery_layers.py` only: loaders read a layer through its interface
and not through its files (the design, section 3).

## 6. Water

**Today.** Heat removes pixels classified as water before averaging; green does not.

**Why weak.** It is a decision about the index (should a river lower a cell's greenness)
made inside the layer, where another index cannot choose otherwise.

**Suggestion.** The layer keeps water as observed and carries the water share; each
index says at extraction whether water counts. Point 9 of the green-space review (water
in the denominator of green cover) is the same question.

**Not known.** Whether heat's values move when water is removed at extraction instead of
before the mean: *not measured*.

## Suggested order

Point 4 is the cheapest real step. Points 2, 3 and 1 are one decision in three parts and
need the seven-city run first. Point 5 follows point 3, which gives it the fixed grid.
Point 6 follows point 1.
