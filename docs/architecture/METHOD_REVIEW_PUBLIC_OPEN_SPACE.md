# Method review: which open space is public

Date: 2026-12-03. Status: proposals, none decided.

This is a method review: the weak points of a legacy rule the product reproduces, each
with a suggestion and the place the change would live. It decides nothing. What a method
review is, and the path from review to decision to code, is at the top of
[`METHOD_REVIEW_GREEN_SPACE.md`](METHOD_REVIEW_GREEN_SPACE.md). This document is the
detail behind point 1 of that review.

The rule reviewed: how legacy GHSCI decides that an area of open space is public
(`osm_open_space.yml` and `_06_open_space_areas_setup.py`, branch `earth-engine` @
`9bdbad12`). The product reproduces it in `loaders/builtins/open_space.py`, from the
definition in `loaders/builtins/_open_space_def.py`. Every indicator that uses open
space depends on it: access to any public open space, to a large one, and to a large
green one.

Evidence marked *measured* was taken on 2026-12-02 and 2026-12-03 on legacy's reference
runs of seven cities (Las Palmas, Djibouti, Santo Domingo, Olomouc, Copenhagen,
Wellington, Tallinn), read-only. Evidence marked *paper* is from Turner et al. 2025
(*Geographical Analysis* 57(4):793-808). Everything else is marked *not measured*.

## The rule today

A polygon enters as open space when it has a `leisure` or `beach` tag, is a square or a
pedestrian area, or has one of 18 `landuse` or 8 `boundary` values. Then:

1. **Cut out.** Land tagged military, agricultural, forestry or industrial, or with
   `access` in `no`, `private`, `employee`, `staff`, is subtracted from every polygon.
2. **Public by tags.** A polygon is public unless one of ten keys (`amenity`,
   `leisure`, `building`, `area`, `natural`, `recreation_ground`, `sport`, `access`,
   `tourism`, `garden:type`) has a value on a list of not-public values, or it has a
   `golf` tag, or it is a water feature.
3. **Nesting.** A public polygon that lies inside a not-public one becomes not public.
4. **Area.** Touching polygons form one area. Its public part is the union of its public
   polygons, and its size is the size of that part.

There is no step that asks for a sign that the public can enter.

## Summary

| # | Weak point | Suggestion | Effort |
|---|---|---|---|
| 1 | No positive test: public is the default | grade by evidence: tags and walkable paths | high |
| 2 | The not-public list reads few access signs | read `fee`, `ownership`, more `access` values | low |
| 3 | Woods are not public, forests are | one rule for both, decided by paths | low |
| 4 | Every garden is not public | public gardens by tag or by paths | low |
| 5 | Beaches and waterside land are never public | separate "is it water" from "is it public" | medium |
| 6 | Nesting demotes for any reason | demote only when the outer one restricts access | low |
| 7 | Access is yes or no | a grade, and a band on the published figure | with 1 |
| 8 | The list is one hand-made list for the world | keep the list, let evidence correct it | with 1 |
| 9 | The flag was never validated on its own | precision and recall of the flag per city | study |
| 10 | OSM is the only source | official park layers where a city has one | owner's decision |

## 1. No positive test

**Why weak.** OSM mappers rarely state access. So "public" mostly means that nobody
wrote otherwise, and the result follows local tagging habits.

**Evidence, measured.** Public polygons with any `access` tag: Santo Domingo 2 of 330
(0.6 %), Las Palmas 55 of 1,005 (5 %), Copenhagen 275 of 3,102 (9 %), Tallinn 334 of
2,042 (16 %). Public spaces of at least 1 ha that no edge of legacy's pedestrian network
touches: Djibouti 4 of 7, Olomouc 34 of 103, Wellington 51 of 173, Santo Domingo 14 of
48, Las Palmas 7 of 34, Tallinn 50 of 266, Copenhagen 11 of 187.

**Evidence, paper.** Validators found green inside gated communities counted as public
(Mexico City, 61.7 % of sampled parks correct), and parks with entry fees (Los Angeles).

**Suggestion.** Two independent signals per area:
- *made for the public*: a type that is public by purpose (`leisure=park`, playground,
  dog park, common, village green, recreation ground, nature reserve, square) or
  `access=yes` / `permissive`;
- *can be walked into*: the pedestrian network, which already leaves out private ways,
  enters or crosses the area.

Both: confirmed. One: probable. Neither: unverified. Tags fail by mapping culture and
paths by mapping completeness, so an area that passes both is hard to get wrong.

**Where.** A policy field (`open_space_public_rule`: `legacy_tags` | `evidence`) in
`MethodologyPolicy`; the grade as an attribute of the open space; `legacy_v4_16` keeps
`legacy_tags`.

**Not known.** What "enters" means: any crossing, a minimum length inside, or a path
within a few metres of the boundary. A missing path may only mean nobody mapped it.

## 2. The not-public list reads few signs of restricted access

**Why weak.** `access` is read for three values (`customers`, `private`, `no`), plus
four in the cut-out. OSM has other common ways to say the same thing that the rule never
reads: `access=permit`, `members`, `residents`; `fee=yes`; `ownership=private`;
`operator:type=private`.

**Evidence.** Paper: fee parks counted as public in Los Angeles. How often these tags
occur on open space in the seven cities: *not measured*.

**Suggestion.** Read them. Restricted `access` values and private ownership make an area
not public. `fee=yes` is its own class (see point 7), not a silent yes.

**Where.** A second `OpenSpaceDefinition` beside `LEGACY`. The definition is already one
swappable block; the algorithm does not change.

## 3. Woods are not public, forests are

**Why weak.** `natural=wood` is on the not-public list. `landuse=forest` is an inclusion
value and is on no list. The two tags describe the same thing and their use differs by
country, so the same woodland is public in one city and not in another.

**Evidence, measured.** In Tallinn 77 % of public open-space area is `landuse=forest`
with no other tag. **Paper.** Public forests left out because they carry only
`natural=wood` (Helsinki; Chapultepec in Mexico City). The paper's one sensitivity test
was on this tag.

**Suggestion.** Treat both the same and let paths decide: woodland the walking network
enters is probable, woodland it does not is unverified.

**Where.** The same second definition as point 2, read together with the grade of
point 1.

## 4. Every garden is not public

**Why weak.** `leisure=garden` is on the not-public list whatever else is tagged. The
intent is private yards, but municipal and botanical gardens carry the same tag.
`garden:type` is read only to make more gardens not public.

**Evidence.** *Not measured.*

**Suggestion.** A garden is public when it says so (`access=yes` / `permissive`, or
`garden:type` of `botanical`, `community`, `public`) or when paths enter it; otherwise as
today.

**Where.** The second definition.

## 5. Beaches and waterside land are never public

**Why weak.** One flag, "water feature", does two jobs: it marks water and it removes
public access. Any polygon with a `beach`, `river`, `water`, `waterway` or `wetland`
tag, or a water sport, is not public. A public beach therefore enters as open space and
is then never a public one, and a park polygon that also carries a water tag is lost
whole.

**Evidence.** Paper: Pig's Eye Regional Park (Minneapolis), mostly water, missed. Count
of beaches and tagged parks lost in the seven cities: *not measured*.

**Suggestion.** Two flags. Whether an area is water stays a fact about its surface, used
for greenness and for area. Whether it is public is decided like any other area.

**Where.** The second definition, plus one attribute on the open space.

## 6. Nesting demotes for any reason

**Why weak.** A public polygon inside a not-public one becomes not public, whatever made
the outer one not public. That is right inside a school or a prison. It is not right
when the outer polygon is not public only for its type, for example a wood, a wetland or
a water body, which says nothing about who may enter.

**Evidence.** Number of demotions by reason in the seven cities: *not measured*.

**Suggestion.** Demote only when the outer polygon restricts access (an `access` value,
an institution on the `amenity` list, private ownership). Leave the inner one alone when
the outer is not public for its type.

**Where.** A policy field (`open_space_nesting_rule`: `any_reason` | `access_only`).

## 7. Access is yes or no

**Why weak.** One bit hides three different cases: open to all, open with a fee or by
hours, and unknown. A city with thin mapping gets the same confident figure as a city
with complete mapping.

**Suggestion.** Publish access to confirmed areas as the figure, and access to confirmed
plus probable as its upper bound. Fee areas are counted in the upper bound only. A wide
band tells the reader the mapping is thin.

**Where.** One row of `destinations.py` per grade. No new mechanism.

## 8. One hand-made list for the world

**Why weak.** The lists were written from one country's tagging. They hold local sports
(`trugo`, `lawn_bowls`), and misspellings kept in case mappers made them (`privates`,
`residental`, `lacross`). A tag habit of another country that is not on the list passes
as public.

**Evidence.** Paper: verges beside motorways counted as public green (Munich).

**Suggestion.** Do not grow the list country by country. Keep it as the first signal
and let the second signal, paths, catch what it misses. Verges and traffic islands have
no path into them.

**Where.** Nothing of its own: it is the reason for point 1.

## 9. The flag was never validated on its own

**Why weak.** The paper validated the final park set, where the public rule, the 1 ha
rule and the NDVI rule are mixed. An error cannot be traced to the public rule.

**Suggestion.** Where a city has an official layer of public parks, report precision and
recall of the public flag alone, before size and greenness. It is the measure by which
points 1 to 6 would be accepted or rejected.

**Where.** A study, run from scratch space. No product code.

## 10. OSM is the only source

**Suggestion.** Where a city publishes its public parks, use that layer as a third
signal, or as the answer. This is a new data source and needs the owner's decision; it
also breaks comparability between cities with and without such a layer.

## What one experiment would settle

On the seven cities, for each of points 1 to 6 switched on alone and then together:

- how many areas of at least 1 ha change class, and their area;
- how far the share of population within 500 m of a large public green space moves;
- for point 1, the result under each meaning of "enters".

Points 2 to 6 need only the tags already stored. Point 1 needs the pedestrian network,
which is also stored. No new data.

## Suggested order

Points 3 and 6 are single rules with clear evidence or logic. Points 2, 4 and 5 are tag
changes in one new definition. Point 1 carries the most and needs the experiment first;
7 and 8 come with it. Point 9 is the yardstick and is worth doing before any of them is
decided. Point 10 waits for a decision on data.
