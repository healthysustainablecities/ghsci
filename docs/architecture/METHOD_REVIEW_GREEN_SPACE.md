# Method review: green space

Date: 2026-12-03. Status: proposals, none decided.

A method review lists the weak points of a legacy method the product reproduces, and
says for each one how it could be made stronger and where that change would live in the
code. It decides nothing. The path of a change is:

1. **Review** (this kind of document): the weak point, the evidence, the suggestion.
2. **Decision**: the owner picks one. It becomes an entry in
   [`METHODOLOGY_DECISIONS.md`](METHODOLOGY_DECISIONS.md), with its five parts.
3. **Code**: one switch, in the one place that kind of rule lives (table below). The
   legacy value stays reachable, so legacy's figures can always be reproduced.

| Kind of rule | Where the switch lives | Legacy stays as |
|---|---|---|
| A rule of the science (how a thing is counted, measured, snapped) | a field of `MethodologyPolicy` (`indicators/methodology.py`) | its value in `legacy_v4_16` |
| A second formula for the same idea | a new indicator slug or a new row of `destinations.py` | the existing slug or row |
| A recipe for reading a source | a setting of that source (`green_space.method`) | `legacy_ee` |
| A threshold a city may reasonably move | a project setting with legacy's value as default | the default |

Each point below has the same parts: what legacy does, why it is weak, the evidence, the
suggestion, where it would live, and what is not known.

The method reviewed: legacy GHSCI's large public urban green space (LPUGS), branch
`earth-engine` @ `9bdbad12`, published in Turner et al. 2025 (*Geographical Analysis*
57(4):793-808). What the product does today is in three entries of the register
("Green space is the annual mean NDVI…", "Green space can reproduce legacy's Earth Engine
figures exactly…", "Large public green space is a public open space…") and is not
repeated here.

Evidence marked *measured* was taken on 2026-12-02 and 2026-12-03 on legacy's reference
runs of seven cities (Las Palmas, Djibouti, Santo Domingo, Olomouc, Copenhagen,
Wellington, Tallinn), read-only.

## Summary

| # | Weak point | Effect | Suggestion | Effort |
|---|---|---|---|---|
| 1 | "Public" means no tag says otherwise | wrong parks in, real parks out, differently per country | grade public access by evidence: tags and walkable paths | high |
| 2 | A park passes on its mean NDVI | paved squares with trees pass, parks with water fail | share of the park that is vegetated | low |
| 3 | NDVI is the annual mean | cold and dry cities read lower | greenest-season composite | medium |
| 4 | One value each for 0.2, 1 ha, 500 m | the figure's sensitivity is unknown | publish a small family of variants | low |
| 5 | Entry points are every 20 m of boundary | fenced parks look reachable | where paths cross the boundary | low, built |
| 6 | Validated on other imagery than it runs on | the 0.2 line was set on lower NDVI values | re-check the line on surface reflectance | study |
| 7 | Clouds are not masked from 2022 to early 2024 | green share and park set collapse | the `reviewed` recipe | built |
| 8 | Only the region is read, not its buffer | parks at the edge are never seen | the `reviewed` recipe | built |
| 9 | "Land area" includes water | green cover of coastal cities is understated | take water out of the denominator | low |
| 10 | Access is the only dimension | says nothing on greenness at home or crowding | two more indicators | medium |
| 11 | Validation reports accuracy only | hides that about half of real green space is missed | precision and recall per city | study |

The one point where the product did not follow legacy is at the end.

## 1. "Public" means that no tag says otherwise

**Legacy.** An open-space polygon is public unless one of its tags is on a list of
not-public values (schools, churches, golf, pitches, `natural=wood`, …), it is a water
feature, or it lies inside a not-public polygon. Polygons tagged `access=private` or
`no` were removed before. There is no positive test.

**Why weak.** OSM mappers rarely state access, and what they map differs by country. So
the rule measures tagging habits as much as access. The paper's own validators reported
every kind of error from it: green in gated communities (Mexico City, 61.7 % of sampled
parks correct), parks with entry fees (Los Angeles), verges beside motorways (Munich),
and public forests left out because they carry only `natural=wood` (Helsinki, Chapultepec
in Mexico City). Legacy's import adds one more: it never reads the `golf` key, so a park
tagged `golf=*` stays public (register, "Areas of open space are made from OSM…").

**Evidence, measured.** Public polygons that carry any `access` tag:

| City | With an access tag |
|---|---|
| Santo Domingo | 2 of 330 (0.6 %) |
| Las Palmas | 55 of 1,005 (5 %) |
| Copenhagen | 275 of 3,102 (9 %) |
| Tallinn | 334 of 2,042 (16 %) |

What "public" is made of differs: in Tallinn 77 % of public open-space area is
`landuse=forest` with no other tag; in Las Palmas 64 % is `leisure=park`.

Public open spaces of at least 1 ha that no edge of legacy's pedestrian network touches:

| City | Spaces | Not touched | Their area |
|---|---|---|---|
| Djibouti | 7 | 4 | 16 of 20 ha |
| Olomouc | 103 | 34 | 76 of 1,508 ha |
| Wellington | 173 | 51 | 410 of 4,467 ha |
| Santo Domingo | 48 | 14 | 46 of 901 ha |
| Las Palmas | 34 | 7 | 26 of 136 ha |
| Tallinn | 266 | 50 | 441 of 4,812 ha |
| Copenhagen | 187 | 11 | 26 of 3,231 ha |

**Suggestion.** Grade each space by two independent signals instead of one yes or no:
- *type or tag*: made for public use (`leisure=park`, playground, dog park, common,
  square, recreation ground, nature reserve) or `access=yes` / `permissive`;
- *paths*: the pedestrian network, which already leaves out private ways, enters or
  crosses the space.

Both: confirmed. One: probable. Neither: unverified. Publish access to confirmed spaces
as the figure and access to confirmed plus probable as its upper bound. Tags fail by
mapping culture and paths by mapping completeness; a space that passes both is hard to
get wrong, and a city with poor mapping shows a wide band instead of a false precision.

**Where.** A policy field for the rule (`open_space_public_rule`: `legacy_tags` |
`evidence`), the grade as an attribute of the open space, and one destination row per
grade. `legacy_v4_16` keeps `legacy_tags`.

**Not known.** How far the access figure moves per city, and what counts as "a path
enters" (any crossing, or a minimum length inside). A missing path can also mean nobody
mapped it. One experiment on the seven cities answers both.

## 2. A park is green by its mean NDVI

**Legacy.** `AVG(NDVI) >= 0.2` over the pixels of the park's public part.

**Why weak.** In the literature 0.2 is a pixel rule for "vegetation is present" (Martinez
& Labib 2023; Huang et al. 2021). On a mean it is a low bar: a space one third trees and
two thirds paving can pass. It also fails parks that are mostly water (Pig's Eye Regional
Park, Minneapolis, in the paper), although blue space has health value of its own.

**Evidence.** Olomouc `aos_id` 821 (120 ha, 45 % water): 0.179 in legacy, 0.199 and 0.216
in the product at 20 m and 40 m (register). One park, three answers, all from the mean
sitting on the line.

**Suggestion.** The share of the park's pixels at NDVI >= 0.2, with a minimum share
(start at one half), and water pixels left out of both counts.

**Where.** A policy field (`park_green_rule`: `mean_ndvi` | `vegetated_share`). The loader
already computes the share per cell; per park it is one more observation.

**Not known.** The right minimum share. It needs the same sensitivity run as point 4.

## 3. NDVI is the annual mean

**Legacy.** Mean of every unmasked scene of the calendar year.

**Why weak.** It mixes winter, snow and leftover cloud. The paper chose it on purpose,
for comparability, but a leaf-off season lowers a northern city against a tropical one
for the same park.

**Evidence.** Annual mean and median agree in Las Palmas (register). Not measured in a
city with a cold season.

**Suggestion.** A greenest-season composite: the median of the three greenest months, or
an upper percentile of the year.

**Where.** A second value of the composite in the `reviewed` recipe, not a change to
`legacy_ee`.

**Not known.** The size of the effect in Tallinn, Copenhagen and Olomouc.

## 4. One value each for 0.2, 1 ha and 500 m

**Legacy.** NDVI 0.2 and 1 ha are written into the code; 500 m is a setting nobody moves.

**Why weak.** The paper ran one sensitivity test (`natural=wood`) and none on these
three. Martinez & Labib 2023 find that 0.2 to 0.3 moves green share by about 17 %. WHO
Europe (van den Bosch et al. 2016) uses 0.5 or 1 ha within 300 m straight-line; the
3-30-300 rule uses 300 m.

**Suggestion.** Publish the figure with its neighbours: 0.5 ha and 1 ha, 300 m and
500 m, NDVI 0.2 and 0.3.

**Where.** Rows of `destinations.py` (area and distance) and the existing
`green_space.ndvi_threshold`. No new mechanism.

## 5. Entry points are every 20 m of the boundary

Already in the register, entry 1 ("Access to a park: proximity, not inferred
entrances"), with its alternative built and switched off (`entrance_first`). It matters
more for point 1 than on its own: path crossings are the same computation.

## 6. The 0.2 line was validated on other imagery

**Legacy.** The paper used Sentinel-2 Level-1C (top of atmosphere), 1 March 2023 to
1 March 2024, with a 1 km buffer. The code runs on Level-2A (surface reflectance), the
calendar year, with a 1,600 m buffer.

**Why weak.** Surface reflectance gives higher NDVI over vegetation than top of
atmosphere. The expert validation therefore judged park sets made with lower values
than the software produces.

**Suggestion.** A study, not a code change: both products for the paper's thirteen
cities, and the number of parks that change side.

## 7 and 8. Unmasked clouds, and the region without its buffer

Both are in the register with their evidence (Las Palmas green share from 19.8 % to
4.6 % with no mask; 2 of 34 qualifying parks unseen at the edge), and both are fixed in
the `reviewed` recipe. They are listed so the review is complete.

## 9. "Land area" includes water

**Legacy.** Green cover is pixels at NDVI >= 0.2 over all valid pixels inside the region.
The report calls the denominator "study region land area".

**Why weak.** Harbours, lakes and rivers are in the denominator. The paper clipped
coastal boundaries by hand for this reason; the software does not.

**Suggestion.** Leave water pixels out of the denominator, as the heat index already
does with its land rule.

**Where.** A policy field (`green_cover_denominator`: `valid_pixels` | `land_pixels`).

**Not known.** Which water mask; the heat index's choice should be reused, not a second
one.

## 10. Access is the only dimension

**Legacy.** One question: is a large green public space within 500 m.

**Why weak.** Health pathways differ (Markevych et al. 2017): cooling and mental health
work through greenness near home, physical activity through parks one can use. And a
1 ha park serving 50,000 people counts the same as one serving 500. Battiston &
Schifanella 2024 argue for several dimensions for this reason.

**Suggestion.** Two more indicators beside access: greenness of the walking
neighbourhood of each sample point (the product's per-cell green index averaged the way
the neighbourhood densities are), and green area per person within reach.

**Where.** New slugs. Nothing existing changes.

## 11. Validation reports accuracy only

**Legacy.** The paper reports 90.5 to 93.9 % accuracy against official data in four
cities.

**Why weak.** Most of a city is not park in either source, so agreement on that land
dominates. From the paper's Table 3:

| City | Precision | Recall |
|---|---|---|
| Porto Alegre | 0.43 | 0.50 |
| Minneapolis | 0.77 | 0.61 |
| Melbourne | 0.78 | 0.53 |
| Belfast | 0.81 | 0.64 |

Between 36 and 50 % of official green-space area is not found, so the indicator
understates access.

**Suggestion.** Where a city has an official layer, show precision and recall of the
park set next to the figure. It is the measure every other point in this review would be
judged by.

## Where the product did not follow legacy

**Park NDVI was measured over the whole park; legacy measures the public part.** Measured:
of 818 public open spaces of at least 1 ha in the seven cities, 2 have a public part
smaller than the whole (one in Copenhagen, one in Wellington), and no park changes side.
Closed on 2026-12-03: the open-space loader keeps the public polygon where it is smaller,
and the `legacy_ee` recipe measures the park on it. It is part of that recipe, not a new
switch. `reviewed` still measures the whole park.

## Suggested order

Points 2, 4 and 9 are cheap and need no new data. Point 1 is the one that matters most
and needs an experiment first. Point 10 adds meaning rather than repairing. Points 6 and
11 are studies.
