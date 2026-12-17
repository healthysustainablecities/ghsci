# Methodology decisions and open questions

A living register of the **science** choices this platform makes, why it makes
them, and what would change them. It is not a changelog and not a limitations
list — [`ACCESSIBILITY_ANALYSIS_PIPELINE.md`](ACCESSIBILITY_ANALYSIS_PIPELINE.md)
states what the engine supports today. This document exists for the questions
where more than one defensible answer exists and we picked one.

Each entry records the same five things, because an entry missing any of them
is an opinion rather than a decision:

1. **What we do** — the shipped behaviour.
2. **Why** — the reasoning, including the reference implementation where one exists.
3. **The alternative** — what else is defensible, stated fairly.
4. **Evidence** — measurements, not intuitions.
5. **What would change our mind** — the concrete thing that would flip it.

New entries go at the end. An entry that gets revisited is edited in place with
a dated note, so the reasoning stays next to the decision rather than
scattering into commit messages nobody re-reads.

The mechanism for changing any of these safely is
[`methodology.py`](../../src/ghsci/indicators/methodology.py): one project-level
switch resolving to a frozen `MethodologyPolicy`. A science change lands as a
new policy field, never as a silent edit to a kernel.

---

## 1. Access to a park: proximity, not inferred entrances

**What we do.** A polygon destination (open space) expands to pseudo entry
points every `open_space_entry_interval_m` (20 m) along its exterior ring, and
those points are kept only if they lie within `open_space_network_gate_m`
(30 m) of a routable edge. Distance to the park is the network distance to the
nearest surviving point. Both values are policy fields, tunable per methodology
version.

**Why.** This reproduces the published GHSCI method exactly. The reference
implementation ([`global-indicators`](https://github.com/healthysustainablecities/global-indicators),
`process/subprocesses/_06_open_space_areas_setup.py`) is:

```sql
-- Generate a point every 20m along a park outlines:
SELECT ST_LineInterpolatePoint(geom, fraction) ... FROM aos_line;

-- Create table of points within 30m of lines (should be your road network)
AND ST_DWithin(n.geom, l.geom, 30);
```

There is **no entrance concept anywhere in the legacy codebase** — `entrance`
does not appear in it. The 30 m gate is not slop, and this is the part that is
easy to get wrong: a road **centreline** never coincides with a park boundary.
Carriageway width, footway offset and digitisation put metres between them. The
tolerance is the published allowance for that gap, and without it a park with a
road along its entire frontage is unreachable.

**The alternative.** Entrance-based access, and the literature is clear that it
is the more realistic model — when entrance data exist. It is "mainly
applicable to areas close to large urban parks connected by road networks"
([Access to urban parks: comparing three GIS-based approaches](https://www.sciencedirect.com/science/article/pii/S0198971521001204)).
The industry treats entrances as **data, not inference**: Ordnance Survey Open
Greenspace ships an `AccessPoint` layer alongside its polygons precisely because
you cannot derive entrances from geometry. OSM has `entrance=*` and
`barrier=gate`, but park coverage is sparse — and those tags do not currently
survive our OSM prefilter.

**Evidence.** An entrance-first model was implemented (crossings of routable
edges with the polygon boundary define entrances; frontage overlaps sampled at
20 m; polygons with no crossing fall back to the sampled boundary and are
flagged `low_coverage`). Measured across the full nine-city sweep corpus, both
arms run into one data directory against the same projects so the only
difference is the methodology — `pop_pct_access_500m_public_open_space_large_score`:

| city | published method | entrance-first | change |
|---|---|---|---|
| monaco | 48.81 | 23.89 | **−51.1 %** |
| port-louis | 1.29 | 0.93 | −28.1 % |
| andorra-la-vella | 63.24 | 54.21 | −14.3 % |
| vaduz | 80.00 | 69.83 | −12.7 % |
| podgorica | 28.99 | 25.40 | −12.4 % |
| ljubljana | 46.53 | 41.45 | −10.9 % |
| reykjavik | 29.65 | 27.99 | −5.6 % |
| nicosia | 33.87 | 32.31 | −4.6 % |
| valletta | 93.56 | 93.87 | +0.3 % |

**Eight of nine cities lose access, median −12.4 %.** The direction is
essentially universal, so this is a systematic downward bias rather than
per-city noise, and it is not explained by better data — the destination set is
identical, only the test for which boundary points count changed.

The legacy config ships the 25-city reference distribution for this indicator:
**p25 = 24.60, p50 = 46.75, p75 = 62.81**. The published method puts Monaco at
the median of that distribution; the entrance-first model puts it at the bottom
quartile. A change that moves cities down a published reference distribution
needs to be right for reasons better than plausibility.

The mechanism is the strictness of the test rather than the idea. A crossing is
a geometric intersection, so a road running *alongside* a park contributes
nothing, while a single footpath clipping the boundary **suppresses the
fallback entirely** — collapsing a park's access to that one path. A one-metre
digitisation gap, not a fence, was doing the work.

**Decision (2026-09-03).** Keep the published method. `entrance_first` stays a
policy field, defaults `False` in every shipped version, and the implementation
stays covered by tests against an explicitly constructed policy so it cannot rot
and cannot be switched on untested.

**What would change our mind.** Real entrance data. In order of preference:

1. An access-point dataset where one exists (OS Open Greenspace and equivalents).
2. Mapped `entrance=*` / `barrier=gate` nodes, which first requires them to
   survive the OSM prefilter — a recorded data-plumbing follow-up.
3. Failing both, an entrance model that **adds** crossings to the tolerance-gated
   frontage rather than replacing it, so a single crossing cannot suppress a
   park's whole street frontage. This is the cheapest honest improvement and the
   likely shape of any future work here.

Any of these should be measured against the published reference distribution
before shipping, not just against the previous release.

---

## 2. The analysis grain moves the answer more than the methodology does

**What we do.** The canonical grid (`aggregation.method: canonical`): a World
Mollweide (ESRI:54009) lattice anchored at the CRS origin, at 100 m by default
(`g1_mollweide_100m`; 200, 500 and 1000 m are exact aggregations of it). The
custom fishnet (`metric_regular`, `grid_size_m`) remains available. Population
is allocated mass-conservingly (an exact block sum for GHS-POP, which shares the
lattice; areal weighting for other sources), and a boundary cell contributes the
share of its people its source pixels put inside the analysis region
(`POPULATION_SOURCES.md`).

**Why.** It is the default a new project gets, its cells are fixed pieces of the
earth whatever the population product, and 100 m is the source resolution of the
default population product, which it reads with no resampling at all.

**Evidence.** Monaco on the fishnet, same methodology, only the cell size changed:

| indicator | 100 m | 250 m | change |
|---|---|---|---|
| `pop_walkability` | 0.4353 | 0.1951 | **−55%** |
| `pop_nh_intersection_density` | 192.1 | 153.0 | −20% |
| `pop_nh_pop_density` | 14,280 | 11,760 | −18% |
| `region_population` | 32,972 | 31,984 | −3.0% |

The grain moves walkability further than the entire v0→v1 methodology overhaul
does. This matches the literature's finding that the distance threshold and the
transport mode matter more to an accessibility answer than the choice of
destination model.

**Consequence.** Figures are comparable across cities only at a common cell
size. Any cross-city comparison must state its grain, and the 25-city reference
distribution is only meaningful against runs at the grain it was computed for.
Every report states its grain with this sensitivity, on its "About these
figures" page (`13_REPORTS.md`).

**Resolved (2026-10-07): the drift in `region_population`.** It was not the
allocation, which conserves mass exactly. A boundary cell used to bring its
population times the share of its *area* inside the region, i.e. it assumed the
people were spread evenly over the cell; on a coastline the source pixels put
them on land and the area share put some of them in the sea. On Las Palmas
(GHS-POP 2025) that lost 0.49% of the region's people at 200 m, 3.85% at 500 m and
11.88% at 1000 m, and moved population-weighted indicators at 1000 m by up to
6.3%. A boundary cell now brings the share of its people that its source pixels
put inside the region, so the region's population is the same at every grain;
the Monaco figure above predates that. The indicators themselves still move with
the grain, which is the consequence stated above.

---

## 3. Binary 500 m threshold

**What we do.** A destination is accessible or not, at 500 m network distance.
`soft_threshold` (a Higgs et al. 2019 sigmoid) exists and is opt-in.

**Why.** The published method is binary at 500 m, and the slugs
(`pct_access_500m_*`) are a parity contract pinned across map tiles,
baselines and the portal.

**The alternative.** A continuous decay is more defensible as a model of
behaviour — nobody's willingness to walk falls off a cliff at 500 m.

**What would change our mind.** A decision to publish under a new indicator
name. The threshold cannot change under the existing slugs without silently
redefining a published figure; the naming limitation is already recorded on
`GridAccessibilityParams`.

---

## 4. Distance, not travel time

**What we do.** Directed routing minimises **distance**. No speeds, no turn
restrictions, no elevation or traffic stress.

**Why.** Pedestrian access over short ranges is well modelled by distance, and
the published method is distance-based.

**Evidence.** R5 cross-validation (`tests/validation/`) shows walking distances
agree with an independent engine to a median 0.1 % (r = 1.000, 12 Florence
routes). The same comparison shows cycling diverging by a median 29 %
(r = 0.75) — because R5's bike router optimises traffic-stress comfort, which
is a different question, not a bug in either engine.

**Consequence.** Cycling and driving profiles remain rejected for indicator
computation. The directed engine is built and guarded.

**What would change our mind.** A distance-mode reference engine, or a
hand-audited sample, able to certify directed routing the way R5 certifies
walking.

---

## 5. Sample points are a support, not a population

**What we do.** Street sample points at a fixed interval are the origin support
for the walkability chain; under v1 `dedup_junctions` collapses coincident
points at junctions.

**Why.** The support should sample routable street length evenly. Coincident
junction points overweight junctions.

**Evidence.** Monaco: `urban_sample_point_count` 6,575 → 4,593 (−30 %) under
v1. That is a change to the *support*, not to anyone's access, and it is why
that indicator moving is not evidence of a science regression.

**Consequence.** Sample-point counts are not comparable across methodology
versions, and are not published (`sample_point` is not a portal grain — those
results are compute intermediates and are no longer persisted at all).

---

## 6. Walkability is a within-city z-score, so the support moves it

**What we do.** `sp_walkability_index` sums the z-scores of three components
(population density, intersection density, daily living) against **this city's
own** sample-point mean and standard deviation. `pop_walkability` is then the
population-weighted mean of the grid-cell average of that.

**Why.** It reproduces the published method
(`_11_neighbourhood_analysis.calculate_sample_point_indicators`, formula
`sum_of_z_scores`). A within-city z-score answers "which parts of this city are
relatively walkable", which is the question the choropleth is for.

**The consequence, which is easy to miss.** The z-score's reference is the
distribution over sample points. Change *which points are in the support* and
every z-score moves, even where nobody's actual environment changed. Population
weighting then does not cancel it: a within-city z-score has mean zero over the
support by construction, so a positive `pop_walkability` says the populated
parts score above the support's mean — and shifting the support shifts that
reading directly.

**Evidence.** v0 against v1 across the nine-city corpus, with the open-space
model held at the published one so it cannot confound. **In index units, not
percentages** — see below for why that distinction is the whole point:

| city | v0 | v1 | shift |
|---|---|---|---|
| ljubljana | 0.860 | 1.058 | +0.198 |
| vaduz | 0.626 | 0.820 | +0.194 |
| podgorica | 0.792 | 0.952 | +0.160 |
| andorra-la-vella | 0.900 | 1.033 | +0.133 |
| nicosia | 0.556 | 0.685 | +0.130 |
| reykjavik | 0.662 | 0.750 | +0.087 |
| port-louis | 0.641 | 0.707 | +0.065 |
| valletta | −0.063 | −0.038 | +0.026 |
| monaco | 0.414 | 0.435 | +0.021 |

**Median +0.13 index units.** The index sums three z-scores, so its
sample-point spread is on the order of 1.7 (independent components) to 3
(perfectly correlated). The shift is therefore roughly **0.05–0.08 standard
deviations** — consistently positive, and small.

**A correction, recorded because the mistake is instructive.** This entry first
reported the same data as "+20.2 % median, +5.2 % … +40.4 %" and attributed it
to junction dedup. Both halves were wrong.

*The percentage was the wrong statistic.* A percentage needs a ratio scale, and
this index has no meaningful zero — it is centred near zero by construction and
freely negative. Valletta topped the movers table at **+40 %** on an absolute
shift of 0.026, roughly a sixtieth of the index's spread: the ranking was
measuring proximity to the origin. The report now picks its statistic from the
indicator's declared `valid_min` and ranks ratio-scale and index indicators in
separate tables.

*The attribution did not survive checking.* The correlation between a city's
sample-point change and its walkability shift is **r = 0.27** — nothing — and
the sign is wrong for that story: Monaco has the largest sample-point drop
(−30.1 %) and the smallest walkability shift (+0.021). Junction dedup is not
the driver.

**Decomposed (Vaduz, 2026-09-03).** The region figure decomposes exactly:

    pop_walkability = sum_c (population-weighted mean_c − mu_c) / sigma_c

so each component contributes one term, and a term can move for exactly three
reasons — the component's weighted mean moved, the sample-point mean it is
measured against moved, or the spread it is divided by moved. `mu` and `sigma`
live at sample-point grain, so this needed a run that kept the sample-point
values (then a research switch that stored them as rows; since 2026-12-17 every
run writes them to the snapshot's `sample_point_results.parquet`). The reconstruction was checked against the
stored figure before anything was read into it: **+0.6260 against a stored
0.626 (v0), +0.8198 against 0.8198 (v1)** — exact in both arms.

| component | pop-weighted mean | mu (the yardstick) | sigma | term |
|---|---|---|---|---|
| pop_density | 1614.0 → **1602.7** | 1525.3 → **1475.7** | 368.4 → 415.9 | +0.241 → +0.305 |
| intersection_density | 162.1 → **161.8** | 159.7 → **158.2** | 12.6 → 14.5 | +0.194 → +0.251 |
| daily_living | 1.818 → **1.778** | 1.653 → **1.547** | 0.866 → 0.878 | +0.191 → +0.264 |

**Every one of walkability's three inputs went DOWN, and walkability went UP.**

That is the finding. The population-weighted means all fell — pop density
−0.7 %, intersections −0.2 %, daily living −2.2 % (the last is real: PR6's
connector charging makes distances honestly longer). But `mu` fell further in
every case (−3.2 %, −0.95 %, −6.4 %), so populated areas ended up further above
a yardstick that had dropped beneath them. For pop_density the numerator gap
grew 88.8 → 127.0 (+43 %) while sigma grew only +13 %.

**The city did not become more walkable. The reference distribution moved.**

`mu` fell because the support's *composition* changed, and both v1 network
changes push the same way: junction dedup removes points clustered at
intersections (dense, high-intersection places) and component retention adds
peripheral segments from small components (sparse places). Both drag `mu` down;
retention also widens `sigma` by 13–15 % on the densities. Note this refines
rather than restores the earlier claim — dedup contributes through
*composition*, not through the count reduction, which is why the correlation
with sample-point count was only r = 0.27. Separating dedup's share from
retention's would need a third arm with one disabled, which has not been
measured.

All three components contribute almost equally (+0.064, +0.057, +0.073) — the
signature of a support-wide effect rather than anything specific to one input.

**What this settles.** Walkability's scale is defined by whatever the support
happens to be, so **a v0 figure and a v1 figure are not comparable even though
both publish under the same slug**. Vaduz is the worked example: a reader
comparing the two would see a 31 % improvement in a city where all three
underlying measures got slightly worse. That is a property of a within-city
z-score, not a defect v1 introduced — but v1 is what makes it visible.

**What would change our mind.** The decomposition raises this from a caveat to
something worth fixing. Two options:

1. **A fixed reference distribution.** The bundled 25-city benchmark already
   exists as `sp_walkability_index`'s opt-in `reference="benchmark"` mode. Using
   it makes the scale independent of the support, so the number means the same
   thing across versions and across cities. It also changes what the index *is*
   — a position against 25 reference cities rather than against this city — and
   the bundled mean/sd were computed under the legacy method, so they would need
   recomputing before they could carry a v1 run.
2. **Say so at the point of publication.** State wherever walkability is shown
   that its scale is city- and support-relative and that values from different
   methodology versions cannot be compared. Cheap, honest, and it does not
   change any number.

Option 2 is the minimum and should happen regardless. Option 1 is the real fix
and is a research decision, not an engineering one.

---

## Reviewing this document

Read it before changing any `MethodologyPolicy` field, and add an entry when a
new field is added. The test
`test_the_stamping_sentinel_is_not_the_product_default` guards a related trap:
`DEFAULT_METHODOLOGY` is the *stamping sentinel* (an absent key means
`legacy_v0` by definition, forever) and is not the product default, which is
`ProjectConfig.methodology`. Only the latter may move.


## Pedestrian samples are not gated by population

**What we do.** `sample_points.origin_pop_threshold` is **off by default** (since
2026-09-11). Pedestrian sample points are placed along the street network
wherever the network runs inside the study region, whatever the population of
the cell containing them. The packaged Las Palmas example switches it on at one
person, alongside the other v0 parity filters, because it reproduces published
numbers whose origin set was gated.

**Why.** Accessibility is a property of a location. Whether a transit stop lies
within a 500 m walk of a street does not depend on how many people currently
sleep nearby. Population belongs one step later, as the weight in the
population-weighted aggregates, where an unpopulated cell already contributes
nothing to the answer. Gating the raw samples conflated the measurement with its
weighting, and it removed the measurement precisely where planning questions are
asked: the edge of the built-up area, land approved but not yet occupied, a cell
about to be housed.

**The alternative.** Keep the gate on, as GHSCI v0 does. It is defensible on two
grounds: it reproduces the published walkability contract exactly, and it saves
compute in proportion to how much of a region is empty. Neither is a claim about
what accessibility means, which is why the default moved and the parity example
kept the gate rather than the reverse.

**Evidence.** Measured on the Las Palmas example by running it both ways on the
deployment (2026-09-11). With the gate on, 4,471 of the study region's 6,758
cells carried sample points; with it off, 5,090 — so the gate was costing **619
cells** their measurement, each left to be estimated from a single
representative point rather than the network points a sampled cell receives.
Sample points rose from 43,528 to 46,382, 6.6%.

The first estimate of the cost was 1,345 cells, obtained by counting every cell
holding less than one resident. It was wrong, and instructively so: about 726 of
those cells contain no street to sample, so no setting reaches them. Counting
what a filter *could* exclude is not the same as measuring what it *did*, and
only running it both ways settles it.

Grid-grain accessibility was never affected either way: every in-region cell
already carried a value, including the 866 with a population of exactly zero.

**What would change our mind.** A measurement showing that sampling unpopulated
cells materially moves a population-weighted published indicator — it should not,
since those cells carry zero weight — or a compute budget where the extra samples
cost more than the coverage is worth. On Las Palmas they cost 6.6% more sample
points, which is not a budget argument. In that case the honest fix would be a
documented compute knob, not a silent redefinition of what was measured.

## A region's population counts its border cells by share

**What we do.** `region_population` and `pop_per_sqkm` count a grid cell that the
region's boundary cuts by the share of its people inside the region (its
`analysis_region_overlap_fraction`). The methodology version `legacy_v4_16`, which
reproduces legacy GHSCI (global-indicators 4.16), counts every cell that touches the
region with all its people instead: the policy field `population_border_cells`,
`"share"` in `legacy_v0` and `v1`, `"whole"` in `legacy_v4_16`. That version also
reports the density as a whole number (`population_density_integer`), because legacy
stores "Population per sqkm" in an integer column; that is a storage artefact, kept
only so the figures match.

How a point on the edge of two grid cells is counted is a separate field,
`grid_point_ownership` ([ADR 0021](../adr/0021-one-cell-transfer-rule.md)): `one_owner` in
`legacy_v0` and `v1` (one cell, by the seeded draw), `legacy_predicates` in
`legacy_v4_16` (`ST_Intersects` for destinations, `ST_Contains` for intersections). It
used to follow `population_border_cells`; a custom area's point counts follow the file
instead (`_area_point_counts`).

**Why.** A region's population is the people who live inside it. A border cell's
people are partly outside, and counting them whole adds those to the region. The
excess is not a fixed bias: it is the population of the border cells' outer parts, so
it grows with the cell size and with how populated the boundary is.

**The alternative.** Count border cells whole. Legacy GHSCI does (`_04`: the sum of
`pop_est` over every cell that intersects the study region), and its published
"Population estimate" and "Population per sqkm" are that. It needs no assumption
about where people live inside a cell, and it is the only way to reproduce those
figures, which is why `legacy_v4_16` keeps it. Legacy also divides that whole-cell
total by the region's exact area, so its density is inflated by the same excess.

**Evidence.** Legacy's own Las Palmas 2025 run (reference at 08f9614e):
- the resampling legacy applies conserves the population exactly (408,160.0916
  people before and after, bit for bit), so the difference is not the reprojection;
- on legacy's own cells, counting by share gives 374,937 and counting whole gives
  legacy's 379,235: the 739 border cells hold 4,313 people who live outside the
  region (+1.15%);
- on the source product's own pixels, counting by share gives 375,998 (the exact
  apportioning of the source) and counting whole 379,222 (+0.86%);
- under `legacy_v4_16`, on legacy's grid built by ghsci (`resample_m`), the run gives
  legacy's 379,235 people and 10,192 people per km² exactly.

`harness/pop_border.py` in the parity workspace computes these.

**What would change our mind.** Nothing would make whole-cell counting the more
accurate count: it reports people who do not live in the region. It stays available,
under `legacy_v4_16`, for comparisons with published legacy figures.

*Revisited 2026-10-08.* `legacy_v4_16` is now the project default (see "The default
method is legacy GHSCI 4.16" below), so a new project counts border cells whole. The
reasoning above is unchanged: counting by share is the exact count, and it is one choice
away (Settings › Aggregation: any grid but legacy GHSCI's runs `legacy_v0`). Existing
projects keep the method they had.

*Revisited 2026-11-08.* The GHSCI method (`legacy_v0`) is the project default again
([ADR 0021](../adr/0021-one-cell-transfer-rule.md)), so a new project counts border cells
by share. Whole-cell counting stays under `legacy_v4_16` (Settings › Aggregation ›
Standard). Existing projects keep the method they had.

## The acquisition buffer is drawn with 16 segments per quarter circle

**What we do.** `RegionLoader` buffers the analysis region by `buffer_m` (1,600 m by
default) to get the area that data is collected from, and draws the buffer's rounded
corners with 16 segments per quarter circle, shapely's default. The methodology version
`legacy_v4_16` draws them with 8: the policy field `region_buffer_quad_segs` is 16 in
`legacy_v0` and `v1`, 8 in `legacy_v4_16`. The resolver hands the loader
`buffer_quad_segs: 8` only then, so no other project's loader parameters or fingerprint
move. (Like any edit to loader code, this one changes the loader code identity that
every ingestion key includes, so each project's loaders re-ingest once after the
deploy.)

**Why.** Both drawings approximate the same circle of radius 1,600 m with straight
segments. 16 segments stay within 1.9 m of it and 8 within 7.7 m, so 16 is the closer
drawing and the better default. No result is meant to depend on the difference: the
margin only has to reach far enough that the region's edge is not cut off, and the
analysis region itself is not buffered. In Las Palmas one result of 572,673 moved, by a
tie-break (below).

**The alternative.** Draw 8 for the study-region buffer, as PostGIS's `ST_Buffer` does
by default and as legacy GHSCI did (`_01_create_study_region.py:202`). It is the only
way to collect the same features as legacy at the margin, which is why `legacy_v4_16`
keeps it. Legacy's other buffers, such as the 500 m guard OSMnx draws around the network
polygon, use 16, as ghsci's do.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the same project run on the code
before and after the change (`harness/s1_3b_pr1_buffer.py` in the parity workspace):
- the buffered region. Legacy's polygon has 195 vertices and 105,684,951 m². ghsci's
  16-segment polygon has 292 vertices, 125,078 m² more (0.12 %), and lies 10.8 m from
  it (Hausdorff). The 8-segment polygon has 195 vertices and lies 2.76 mm from it, the
  floor of two PROJ round trips;
- an 8-segment shapely buffer equals PostGIS's `ST_Buffer` (PostGIS 3.5.2, in legacy's
  own container) to a micrometre on a two-part region;
- the 16-segment polygon reached five network nodes and ten grid cells that legacy never
  had, all beyond the study area. With 8 segments the grid cells equal legacy's 10,831
  exactly (by raster row and column), the analysis region is bit-identical, and the
  region's population (379,235) and density (10,192) are unchanged;
- of the 572,673 stored results the two runs share, 563,522 are bit-identical and 9,151
  are not. 9,138 are distances that differ by at most 5e-13 m: a destination on a
  two-way street can snap to either of the street's two mirrored edge rows, and
  `STRtree.nearest` picks by the tree built from every edge, including the ten rows the
  change removed (786 of 2,768 points of interest pick the other row), so the offsets
  round differently. Twelve population-weighted means differ by 5e-15 relative, as two
  runs of the same code do. One differs materially: a sample point's distance to the
  nearest OSM public-transport stop (32.04 m, then 31.05 m; legacy 32). The stop is
  1.46 m from a node where six edge rows meet, and the pick fell on a row of another
  street. The corner shape does not cause these ties; the way a destination snaps to the
  network does, and the parity plan tracks it.

**What would change our mind.** Dropping legacy parity would remove the reason for the
rule; the default of 16 stays either way.

*Revisited 2026-10-08.* `legacy_v4_16` is now the project default, so a new project draws
8 segments. `legacy_v0` and `v1` keep 16.

*Revisited 2026-11-08.* `legacy_v0` is the project default again (ADR 0021), so a new
project draws 16 segments; `legacy_v4_16` keeps 8.

## The default method is legacy GHSCI 4.16

**What we do.** A new project uses legacy GHSCI 4.16's settings unless it chooses
otherwise:
- `methodology: legacy_v4_16`;
- `aggregation: {method: legacy_grid}`, legacy's 100 m population grid: the raster
  resampled with GDAL's `sum` onto 100 m squares in the project's `metric_crs` (the
  local UTM zone when unset), each storing whole people. The resolver hands the
  loader `raster_pixels` with `resample_m: 100` and `round_value: true`.

The grid carries the method, under Settings › Aggregation: Standard (legacy GHSCI's
grid) runs `legacy_v4_16`, Custom (the canonical grid) and any other grid the GHSCI
method (`legacy_v0`), so the exact count is one
choice away; a project on `v1` keeps it on every grid. The map projection is set under
Settings › Region, and Settings › General › Restore default settings puts every option
back to the defaults, which reproduce legacy. (Until 2026-10-08 the method was its own
choice under Settings › General and moved the grid with it; one choice now does both.
Since 2026-10-12 the page offers only Standard and Custom; the fishnet and raster pixels
are shown only to a project that already uses them.)
Existing projects keep what they ran on: storage migrations `global/0003` and Postgres
`0018` write `legacy_v0` and the canonical grid into every draft that relied on the old
defaults. The built-in Las Palmas example follows the new
defaults.

**Why.** Decided 2026-10-08 (Rossano): a project run with ghsci's defaults should give
the figures legacy GHSCI publishes, so default results continue the legacy series. With
the default settings, ghsci reproduces legacy's population layer for Las Palmas
(evidence). The exact count stays one choice away.

**The alternative.** Keep the GHSCI method on the canonical grid as the default. It is
the more accurate population:
- it splits border cells by the share of their people inside the region instead of
  counting them whole (+0.86% in Las Palmas; see "A region's population counts its
  border cells by share");
- the canonical grid is one equal-area lattice shared by every project, so cells are
  comparable across cities and years, and population is summed exactly per cell;
- legacy's grid is resampled with GDAL's `sum`, which splits source pixels by
  approximate coverage (up to 10.6 people per cell away from exact area weighting), and
  it is drawn in a projection chosen per project; the default UTM zone is conformal,
  not equal-area.

**Evidence.** Las Palmas 2025, legacy main @ 08f9614e against two runs of this change
with no `methodology`, `aggregation` or `population` section, on legacy's inputs and its
study projection EPSG:5635 (the GHS-POP tile uploaded, and GHS-POP downloaded by ghsci;
`harness/pop_default.py` in the parity workspace):
- bitwise: the clip, the lattice, the resampled total (408,160.0916 people), the cell
  set (10,831 cells), every cell's population, the cell corners, the region's
  population (379,235) and its density (10,192);
- within 1e-6: the cells' density (≤ 4.5e-9) and the region's area (6.1e-7), because
  ghsci measures area geodesically and legacy in the plane. Legacy's cell area is
  exactly 0.01 km², so a planar cell area on legacy's grid would make the density
  bitwise too;
- the GHSCI method on the canonical grid gives 375,997.862 people (−0.854%).

**What would change our mind.** A project mix that needs comparability across cities and
years, or exact counts, more than continuity with legacy figures; or a reviewed method
(`v1`) validated against the legacy series, which would become the default in its turn.

*Revisited 2026-11-08.* The first of these happened: custom areas (ADR 0020) need the
areas of a file that tiles the region to add up to it, and under legacy GHSCI 4.16 they
cannot, because the region counts its border cells whole and an area counts its share.
Decided 2026-11-08 (Rossano): new projects default to the GHSCI method on the canonical
grid, `methodology: legacy_v0` and `aggregation: {method: canonical}` (Settings ›
Aggregation › Custom), where every grid value counts toward a boundary by the share of
the cell inside it ([ADR 0021](../adr/0021-one-cell-transfer-rule.md), Decisions 3 and 4).
Legacy GHSCI 4.16 stays opt-in for parity (Settings › Aggregation › Standard) and keeps
its figures: under it, Las Palmas 2025 still gives 379,235 people and 10,192 per km². On
the defaults it gives the canonical grid's 375,997.862 people (Evidence above). The area summary says whether a project's areas add up to
the region (`adds_up_to_region`): true when the areas' people add up to the city's within
a relative 1e-6, read from the results; so a file that overlaps or leaves out part of the
city where people live is false, while overlaps or gaps where nobody lives do not show
in it. Existing projects keep what they ran on:
storage migrations `global/0004` and Postgres `0025` write `legacy_v4_16` and
`legacy_grid` into every draft that relied on the 2026-10-08 defaults, key by key, as
`global/0003` did the other way. Settings › General › Restore default settings now puts a
project on the GHSCI method and the canonical grid. The built-in Las Palmas example
follows the defaults; the Las Palmas 2025 reference run, which exists to reproduce
legacy's figures, states `legacy_v4_16` on legacy's grid.

## The street network keeps one edge per street, in the direction legacy GHSCI stored it

**What we do.** The network loader builds the walkable network with a graph-free
columnar builder and stores every street as two directed edges, one for each way, with
the geometry mirrored. The methodology version `legacy_v4_16` builds it the way legacy
GHSCI did (`_03_create_network_resources.py`) instead: OSMnx reads the streets as a
directed graph that respects one-way streets and roundabouts, networkx's
`to_undirected()` folds it into one edge per street, and one pass drops the dead-end
edges shorter than half the sample-point interval (15 m at the default 30 m). Two policy
fields carry it: `network_construction` is `"bidirectional"` in `legacy_v0` and `v1` and
`"legacy_directed_fold"` in `legacy_v4_16`, and `network_dangle_prune_fraction` is `None`
and 0.5. The resolver turns them into one parameter of the network loader, `legacy_fold`,
and picks the OSMnx builder, the only one that can do it; it hands over nothing for the
other versions, so no other project's loader parameters or fingerprint move. The build
reads the PBF ghsci already holds: nothing is downloaded from Overpass. (Like any edit to
loader code, this one changes the loader code identity that every ingestion key includes,
so each project's loaders re-ingest once after the deploy.) The intersection rule is the
next step: under `legacy_v4_16` the intersection candidates still come from the stored
street count.

**Why.** The direction an edge is stored in decides where its sample points sit: they
start at the edge's first vertex and repeat every 30 m. Legacy keeps one edge per street,
in the direction networkx visited it last. That is a by-product of `to_undirected()`, not a
rule anyone chose: of the two arcs of a two-way street between nodes a < b it keeps the one
that runs from b, so the street is stored as (a, b) with that geometry. No rule applied to
the data reproduces it, only the same library calls on the same data do. On Las Palmas legacy's direction applied to ghsci's
own geometry reproduces 99.73 % of legacy's origins, ghsci's own rule 44.6 %.

**The alternative.** Keep the bidirectional build and correct the fold. OSMnx's own
`ox.convert.to_undirected` merges the two arcs of a two-way street by an explicit rule and
keeps parallel edges that differ in geometry, so it is the better network for analysis:
legacy's fold keeps one of two different streets that join the same pair of intersections
and loses the other (50 pairs in Las Palmas), and legacy's prune removes 410 of the 17,775
streets (2.3 %), dead ends shorter than 15 m. But a corrected fold stores its edges in
another direction, so its sample points sit elsewhere and legacy's figures cannot be
reproduced from it. A corrected fold stays a candidate for the reviewed method (`v1`),
not for `legacy_v4_16`, whose reason to exist is legacy's own numbers.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the
resolver and the loader as shipped, against legacy's tables from its own reference run
(`harness/s1_3b_network.py` and `harness/s1_3b_pr4_gate.sh` in the parity workspace):
- nodes: 11,979 and 11,979, the same ids and the same `street_count` on every node,
  coordinates within 7.1e-9 m;
- edges: 17,365 and 17,365, the same `(u, v, key)` with the ends in legacy's order,
  lengths within 1.1e-13 m, geometry vertex by vertex within 6.5e-9 m and running the
  same way, and the way kind equal as a set on every edge (436 edges carry several kinds,
  in both);
- origins: each of legacy's 26,743 sample points, found by edge and distance along it and
  walked from the first vertex of ghsci's edge, lands on legacy's point (worst 9.9e-9 m);
- the fold: 27,644 arcs read, 17,775 streets after the fold, 410 dead ends dropped,
  17,365 edges left;
- under `legacy_v0` and `v1` the network artifacts are byte for byte what they were
  before, the same results are stored, and those that are not bit-identical (11 of
  572,693 and of 479,442) differ by less than 2.3e-15 relative, as any two runs of the
  same code do;
- what the change moves in `legacy_v4_16` itself: the network goes from 35,420 edges and
  12,333 nodes to 17,365 and 11,979, sample points from 33,422 to 32,951 (-1.4 %), and the
  region-level results by at most 1.4 % (walkability 1.0575 to 1.0468, the intersection
  count 4,331 to 4,343). Legacy's own sample-point set (26,743) is not matched yet: its
  origin rules (duplicate points, trunk roads, open-space exclusion) are a separate step.

**What would change our mind.** Dropping legacy parity would remove the reason for the
rule. A measurement showing that the dead-end prune or the merged streets move a published
indicator materially would argue for correcting them in `v1`, never in `legacy_v4_16`.

## An intersection is a node with at least two streets left on the network

**What we do.** Intersection density and count use consolidated intersection points: a
buffer of `intersection_count_tolerance_m` (12 m) is drawn round every candidate node,
touching buffers are dissolved, and each dissolved polygon's centroid is one intersection
(OSMnx's `consolidate_intersections`, as legacy GHSCI uses it). A candidate is a node that
is not a dead end, and which nodes are dead ends depends on how their streets are counted.
The policy field `intersection_candidates` is `"stored_street_count"` in `legacy_v0` and
`v1`: the street count OSMnx stored when it read the network, on the 500 m guarded graph,
before the cut to the region and before any fold or prune. In `legacy_v4_16` it is
`"recounted_degree"`: the streets left at the node on the network ghsci keeps (an edge
counts at each of its ends, a self-loop twice), keeping nodes with two or more. That is the
count legacy recomputes before it consolidates (`_03`, `load_intersections`). The radius, the
dissolve and the counting of points per cell do not change. The recount counts one row per
street, so it belongs to the folded network: a policy test refuses it without
`network_construction: legacy_directed_fold`. The resolver hands the loader nothing for
this, and the memo keys of the other versions do not change.

**Why.** Legacy's comment gives the reason: OSMnx sets the count when it retrieves the
graph, before the graph is made undirected, short dead ends are pruned and the pedestrian
subgraph is taken, so by then it is stale and dead ends would be miscounted. Legacy
recalculates it, so ghsci must too to find the same intersections.

**The alternative.** Keep the stored count. It is the better description of a junction at
the cut of the collection area: the stored count includes streets that lie beyond the cut, so
a real junction there stays a junction, where the recount takes it for a dead end when the
cut leaves it one street. Those nodes lie 1.6 km from the study area at most, and matter only
through the neighbourhood densities of sample points near the edge. It also keeps one rule for
every method. But it finds intersections legacy does not, and misses some it does.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver and
the loader as shipped, against legacy's tables (`harness/s1_4_intersections.py` and
`harness/s1_4_gate.sh` in the parity workspace):
- 5,591 intersection points and legacy's 5,591, each within 1.0e-8 m of one of the other's;
- per 100 m cell, the points each cell contains (`ST_Contains`, as `_04`) equal legacy's
  `intersection_count` on all 10,831 cells;
- the stored regional `intersection_count` (4,343) equals the legacy points inside the
  unbuffered study region;
- against the same project before the change, only the intersection density around sample
  points and the walkability indices built on it moved (36,135 of 565,652 shared results,
  mostly near the edge of the collection area); `legacy_v0` and `v1` are byte for byte what
  they were (network artifacts) with the same results;
- on the same folded network the stored count gives 5,607 points, 30 of them with no legacy
  point within a micrometre and 14 legacy points with no ghsci point; the recount closes
  both to zero.

Not part of this rule: legacy's regional figure (4,415, density 118.6 per km²) sums the
per-cell counts of every cell that touches the study region, so it includes points outside
it. When this step landed ghsci counted the points inside the region; since "The city's
intersection count is the sum of the counts of the cells that touch it" (#626)
`legacy_v4_16` counts as legacy does, and `legacy_v0` and `v1` still count the points
inside. That is a difference in how a region is counted, not in which nodes are intersections.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule.
A measurement showing that the recount's loss of junctions at the cut moves a published
indicator materially would argue for the stored count in a reviewed method (`v1`), never in
`legacy_v4_16`.

## Walking sample points follow legacy's origin rules

**What we do.** Under `legacy_v4_16` the pedestrian sample points (the origins every access
indicator starts from) are made as legacy GHSCI makes them (`_07_locate_origins_destinations`),
by three methodology fields the resolver hands to the sample point loader:
- `dedup_junctions` is on. Where several streets meet, each starts a point at the junction;
  legacy keeps one (`DELETE ... WHERE st_equals(a.geom, b.geom)`). `v1` already does this;
  `legacy_v0` does not, and the project setting `sample_points.dedup_coincident` is overruled
  by the methodology in all three, as it was.
- `origin_excluded_highways` is `("trunk", "trunk_link")`. Legacy places no point on a street
  whose OSM `highway` is exactly one of those values (`WHERE highway NOT IN ('trunk',
  'trunk_link')`). The test is on the whole text: a street OSMnx tagged with several kinds
  (`residential|trunk`) is kept, which is what legacy's string comparison does. The network
  artifact built by the legacy fold now carries a `highway` column for this (sorted,
  `|`-joined, so it is the same on every run); the loader refuses to run without it when the
  list is not empty. The points are masked, not cut with their edges, so the walk counter and
  the ids of the other points do not move, and the mask comes before the dedup (legacy never
  creates those points, so one cannot take the place of a neighbouring street's).
- `origin_integer_offsets` is on. Legacy stores each point's distance to its street's two end
  nodes in integer columns (`ST_Length(...)::int`); ours are rounded half to even, as
  PostgreSQL rounds a double. These are the distances the access distances start from, so a
  destination exactly at a threshold can fall either side.

**Why.** These are the rules that decide which points exist and where their distance starts,
and legacy's access results are computed from them. Without them ghsci has 32,951 origins in
Las Palmas against legacy's 26,743.

**The alternative.** Keep origins on trunk roads. A trunk road is a road for vehicles, but in
a city the carriageway is often the street (a boulevard tagged `trunk`, its pavement mapped as
part of it, no separate footway), so leaving it out removes real walkable streets: here 129
street segments and 707 places. Whole-metre distances throw away precision for no gain in
accuracy. A reviewed method would keep both; legacy does neither, and the parity version exists
to say what legacy says.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver and
the loader as shipped, against legacy's `urban_sample_points`
(`harness/s1_8_origins.py` and `harness/s1_8_gate.sh` in the parity workspace):
- 32,951 origins before the change, 26,901 after, 26,743 in legacy. Of the 6,050 that go, 707
  sit only on trunk streets (every one within 1.4 mm of a legacy `trunk` or `trunk_link`
  edge) and the other 5,343 are copies of a point that stays;
- every legacy origin but five has a ghsci origin within 5 mm, and the other way round for all
  but 163. The 163 (and the five) are the open-space difference, which this change does not
  touch (parity plan SP-3, the next section): ghsci excludes origins inside public open space,
  legacy inside every area of open space. 151 of the 163 are inside a legacy area, the other 12
  lie within 1.4 mm of its boundary, where legacy's `ST_Intersects` and ghsci's reprojected
  polygon disagree by millimetres; the five legacy origins ghsci lacks lie within 5 mm of
  ghsci's public surface;
- no two ghsci origins are at the same place, and the one pair closer than a millimetre without
  being equal is also in legacy. Our dedup rounds to the millimetre, legacy's compares exactly;
  they agree here, but a pair a few micrometres apart would be merged by ours and kept by
  legacy;
- every stored distance is a whole number. For the 19,080 origins that are not at a node and
  not on a loop, the (node, metres) pairs equal legacy's on all of them; for the 7,483 at a
  node, the coincident node and its zero distance agree;
- against the same project before the change no origin appears, and `legacy_v0` and `v1` are
  byte for byte what they were (network artifacts) with the same results.

**Not reproduced.** On a street that starts and ends at one node (a loop; 175 origins in Las
Palmas), legacy locates that node at the start or at the end of the line, and which one is decided
by differences of 1 to 5 nm between its node table and its edge table. So a point 30 m along a
247 m loop is 30 m or 217 m from "its" node, loop by loop: legacy measured from the start for 99 of
the 175 origins and from the end for 76. That is noise, not a rule, and it cannot be reproduced;
ghsci measures from the start, which is also what shapely does, so those 76 differ.

**What would change our mind.** Dropping legacy parity would remove the reason for the three
rules. A comparison showing that trunk exclusion removes walkable streets in the cities this
method is used for would argue for keeping those origins in a reviewed method (`v1`), never in
`legacy_v4_16`.

## Origins stay out of every area of open space, not only the public ones

**What we do.** When a project keeps sample points out of open space
(`sample_points.exclude_open_space`), the methodology field `origin_open_space_surface` says
which open space. `"public"` (`legacy_v0`, `v1`) is the public Areas of Open Space ghsci
derives and stores, the same ones the access indicators use as destinations. `"all_areas"`
(`legacy_v4_16`) is every Area of Open Space legacy builds (`_06`, the `open_space_areas`
table): the union of the polygons in its four cluster branches, public or not. Legacy's
`_07` deletes every origin that intersects any of them. The public derivation clusters only
the polygons that can carry public area; the branch left out is the one for polygons that
are not public and not inside a public space (private gardens, sports grounds and the like),
3,608 of Las Palmas's 5,347 open-space polygons. `all_areas_of_open_space` runs the same
inclusion, exclusion, morphology and public-containment steps and keeps every polygon in any
of the four branches (a transcription of legacy's SQL, pinned for all 32 flag combinations).

The surface is built by the sample point loader from the OSM data (the loader now also lists
`osm` as an upstream), in the network's CRS, not read from the stored open-space features.
Those are stored in EPSG:4326, and a round trip through it moves a polygon corner by about a
millimetre. A street node that is also a vertex of a park, which is how many origins meet a
park, is on the polygon only if the polygon is projected the way the node was. Building the
surface takes 0.9 s in Las Palmas.

**Why.** Legacy keeps origins out of all of its areas of open space, and the public ones are
only 2.08 km2 of the 3.63 km2 it has in Las Palmas. With the public surface ghsci had 163
origins legacy does not (151 inside a non-public area, 12 on the edge of one).

**The alternative.** Exclude public open space only, as before. It is the surface the access
indicators treat as parks, and it keeps one meaning for "open space" in ghsci. But a street
through a private garden or a sports ground is a street legacy has no origins on, and the
difference is 160 of Las Palmas's 26,744 origins (0.6 %), each of them a point that is counted
in the neighbourhood density, the walkability index and the access shares.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver
and the loader as shipped, against legacy's tables (`harness/s1_8_origins.py` and
`harness/s1_8_gate.sh`, report `log/S1.8/pr7`):
- the surface ghsci builds equals legacy's `open_space_areas` inside the study region: 3,267,817
  m2 each, no area in one and not the other (in the buffer around it ghsci has 6,743 m2 more,
  where no origin is placed);
- 26,901 origins before, 26,744 after, 26,743 in legacy. The 160 that go are all inside a legacy
  area of open space; three come back that the old surface's 4326 round trip had wrongly kept
  out, each with a legacy origin at the same place;
- nine origins differ from legacy, all on the edge of an area of open space: five of ours are
  inside a legacy area by 0.2 to 1.4 mm, four of legacy's are within 4e-10 m of the outside of
  ours. The two projections of the OSM polygons (legacy's through PostGIS with PROJ 7.2.1,
  ours through pyproj) differ by about a millimetre here; I did not trace why, and a point
  that sits on a polygon's edge can fall on either side of it, so this is the floor of the
  method as built;
- the origin rules of the previous section hold unchanged: the (node, metres) pairs equal
  legacy's on all 19,081 origins that are not at a node or on a loop, the coincident node
  on all 7,483 at a node; `legacy_v0` and `v1` network artifacts are byte for byte what they
  were, with the same results.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule.
A comparison showing that excluding origins from non-public open space removes residential
streets in the cities this method is used for would argue for the public surface in a reviewed
method (`v1`), never in `legacy_v4_16`.

## A destination can snap onto a street that starts and ends at one node

**What we do.** Each destination (a point of interest, a transit stop, an open-space entry
point) is attached to the network by its nearest street: the street's two end nodes become the
places the walk starts, with the distance along the street to each. Under `legacy_v4_16`
the street index that does this includes streets that start and end at the same node (a
cul-de-sac circle, a loop road); the methodology field is `snap_to_self_loops`. `legacy_v0` and
`v1` leave them out, as before. A snap onto a loop has both ends at the same node, so the
destination is as far from it as the shorter way round the loop (the search takes the smaller of
the two distances at a node). The same index gates open-space entry points ("within 30 m of a
street"), so a boundary point near only a loop now passes, as in legacy.

**Why.** Legacy snaps over every edge in its table, loops included (`ghsci.py`
`add_nearest_node_associations`: `ORDER BY e.geom <-> point LIMIT 1`), and gates entry points
against every edge (`_06`: `ST_DWithin(n.geom, l.geom, 30)`). ghsci's index dropped loops
(`tails != heads`), so a destination whose nearest street is a loop was snapped to the next one,
by a connector that is longer and a distance that can differ by tens of metres.

**What was not the problem.** Ties. Several of the plan's destination snap worries (DST-1)
were about which of two equally near edges the snap picks. On the folded network there is one
row per street, so the mirrored pairs behind the earlier flips are gone; the 40 snaps in Las Palmas
that pick another edge than legacy do so at an exact tie at a node shared by both edges, and
those give the same distance to every node (the far end of either edge is always reachable
through the near one, so its seed is never the minimum). Nothing needs a tie-break rule.

**The alternative.** Keep leaving loops out. A loop is a place nothing connects through, and
"nearest street" arguably should mean a street someone can walk to and on. But a person at a
cul-de-sac circle walks on it, and legacy counts it.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, ghsci's snap (`_snap_points_to_edges`) on
the index the access indicators build, over the network the workflow stored, applied to legacy's
own destination points and compared with its snap tables (`harness/s1_9_snaps.py` and
`harness/s1_9_gate.sh`, report `log/S1.9/pr8`):
- the index has all of the network's 17,365 edges (17,301 without loops; 64 are loops);
- of 12,689 snaps (2,768 destinations, 7,935 and 1,986 open-space entry points) none is on
  another edge than legacy's, but 40 exact ties at a shared node (harmless, above) and 30 snaps
  onto a loop, all in the entry points;
- on every one of the 12,619 snaps onto a non-loop edge the walk to each end node equals legacy's
  whole metres;
- on the 30 loop snaps legacy's distance is the way round from the start or from the end of the
  line (its node and edge tables differ by a few nanometres, as for origins on loops, so it
  picks one of the two by noise); ghsci's is the shorter of the two;
- against the same project before the change only indicators that read the destination snaps
  moved (public transport and open space distances and access scores, and the rollups built on
  them); `legacy_v0` and `v1` are byte for byte what they were, with the same results.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule.

## Distances to the nearest destination are legacy's, in whole metres, with the cap on the walk

**What we do.** The methodology field `destination_leg_cap_m` is `None` in `legacy_v0` and `v1`
and 500 in `legacy_v4_16`. `None` is ghsci's own search: one multi-source search from a virtual
source, whose radius (`accessibility_distance_m`, 1500 m) bounds the walk to a destination's door
as a whole, offset along its street included, and whose distances are not rounded. The number is
legacy GHSCI's model (`_11` and `setup_sp`, `accessibility_distance: 500`):
- the cap bounds the walk along the NETWORK from the destination's end node, inclusive, and the
  destination's offset along its street is added afterwards, so a distance can pass the cap by up
  to the offset, and a destination whose network leg is just over the cap does not count even when
  its total would be shorter than a farther one's (`pgr_drivingDistance`, or the in-memory twin
  `_nearest_poi_distances_from_graph`, then `MIN(dist + offset)`);
- the offset is a whole number of metres (`ST_Length(...)::int`), rounded half to even;
- the distance at each node is rounded to whole metres, half to even (`round(nodes_poi_dist, 0)`),
  so the distance of an origin, a sum of that and its own whole-metre offset, is a whole number.
The origin end is unchanged: ghsci's `_sample_distances` already is `create_full_nodes` (a point on
a node takes the node's value, otherwise the smaller of node distance plus offset over its two nodes).

Each destination end node is searched on its own, as legacy does (`_leg_capped_distances`), because
one search from a virtual source cannot enforce a cap on the leg alone. The search is a compiled
Dijkstra bounded at the cap (`_leg_cap_kernel.leg_capped_min_chunk`) that folds offset plus
distance into each node it reaches, so a seed costs the nodes within 500 m of it. It replaced a
chunked scipy Dijkstra (kept as `_leg_capped_distances_scipy`, its test oracle) that wrote a row
over every node per seed, with a 0.5 m exploration guard and a mask beyond the cap: on a synthetic
608,400-node graph with 4,000 seeds, 33.7 s there and 0.12 s here. The values are the same bits:
both add a path's lengths in float64 from the seed outward, and take the smallest such sum.
`tests/unit/test_leg_cap_kernel.py` checks that on random graphs (ties, zero and NaN lengths, caps
exactly on a node, any chunking and threading), and the benchmark in
`tests/perf/test_leg_capped_distances_bench.py`.

**Why.** The access scores threshold these distances at 500 m, and a distance of 500.4 rounds to 500
and counts, where 500.4 as it comes does not. The raw distances (`sp_distance_*_m`) are also
published. And the tail beyond 500 differs: legacy's NULL where no destination is within a network
leg of 500, ghsci's a number up to 1500.

**The alternative.** Keep ghsci's search. It is one fast search, its distances are the true ones
rather than rounded ones, and the two agree on every score except at the rounding boundary. But
it gives a distance for the 1,100 to 7,500 origins per category (of ghsci's own destinations) whose
nearest destination is farther than a 500 m walk (legacy has none), and no distance equals legacy's, so nothing downstream
can be compared.

**Evidence.** Two checks (`harness/s2_1_distances.py` and `harness/s2_1_e2e.py`, reports
`log/S2.1/pr9`):
- Kernel harness, on legacy's own inputs (its `edges`, its snaps with their whole-metre offsets, its
  `urban_sample_points`): for each of the eight `sp_nearest_node_*` columns of legacy's
  `indicators_sample_points` (21,998 to 25,468 origins with a distance each) ghsci's distance equals
  legacy's on every origin, and exactly the same origins have none. The same inputs through ghsci's
  own search (`legacy_v0`) give 1,161 to 7,193 equal per column, and differ in whether an origin
  has a distance for 1,116 to 10,488.
- Through the pipeline, with ghsci's own network, destinations and origins (whose sets are not yet
  legacy's): every stored `sp_distance_*_m` is a whole number; the share of origins equal to
  legacy's goes from about nothing to 99.4 % (OSM public transport, 25,308 of 25,464), 99.8 %
  (GTFS stops), 88 % (convenience), 85 % (fresh food) and 31 % (open space, whose entry points
  differ from legacy's), and the origins whose presence of a distance differs from legacy's fall
  from 1,116 to 7,522 per category to between 0 and 131. What remains is the difference in the
  destinations themselves. Only the distance family moved (28 indicators: distances, access
  scores, daily living, walkability); `legacy_v0` and `v1` are byte for byte what they were, with
  the same results.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A
reviewed method (`v1`) should keep the true distance and the total bound, and drop the cap
differences.

## Destinations are made from OSM the way legacy's import presents it

**What we do.** The methodology field `destination_osm_model` is `"ghsci"` in `legacy_v0` and
`v1` and `"legacy"` in `legacy_v4_16`, and the POI loader takes it as `osm_model`. The classifier,
the tag rules and the categories are the same in both (all 36 conditions of legacy's definitions are
byte for byte ghsci's); what differs is which elements there are and where their point is:
- ghsci puts a point on the surface of each way or relation, clipped to the study area, one per
  element, whatever its geometry. Legacy reads OSM into osm2pgsql's point and polygon tables, and
  `_05` takes a node as it is and an area at `ST_Centroid` of its projected geometry
  (`geom = ST_Transform(way, srid)`, so the centroid is taken in the project's metric CRS, of the whole
  ring, not clipped). The `legacy` model does the same: centroid of the whole ring in the metric CRS.
- Lines are not read: osm2pgsql's line table is never used.
- osm2pgsql writes a multipolygon relation with several outer rings as one row per ring, so legacy has
  one destination per ring; the `legacy` model makes one per ring too, and numbers them in the
  reference (`..._part0`, `..._part1`), where a single ring or a node keeps its reference.
- The `supermarket` key is not seen. osm2pgsql fills only the columns of its default style and keeps the
  other tags in an hstore; legacy's `_02` then adds a column for each key of its open-space definition,
  `supermarket` among them, which nothing fills, so a rule `supermarket IS NOT NULL` never matches. (No
  element in Las Palmas carries that key, so this rule has no effect there; it is read from the code.)

The project setting `poi.conflation` now defaults to `none`, as legacy has no de-duplication; `evidence`
(merging only provable same-venue twins) stays one click away and is still the loader's own default.
Each is an ordinary setting, "Restore default settings" resets it, and nothing refuses or warns about
another value.

**Why.** The distance to the nearest shop, stop or restaurant is measured from the point, and a polygon's
point on the surface can be 16 m from its centroid. Legacy's ids also count: 1,123 public transport
destinations with the evidence conflation against legacy's 1,170.

**The alternative.** Keep a point on the surface, lines and one point per relation. A point on the surface
always lies in the building, which a centroid of an L-shaped or ring-shaped building need not, and a
platform drawn as a line is a real stop. A reviewed method would keep all of that; legacy does none of it,
and the parity version exists to say what legacy says.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver and the loader
as shipped with default `poi` settings, against legacy's `destinations` table from its reference run
(`harness/s1_5_destinations.py` and `harness/s1_5_gate.sh`, report `log/S1.5/pr10`):
- 2,768 destinations and legacy's 2,768, in the same 9 categories with the same counts, and no
  (category, element) on one side only (before: one line, one extra and one missing ring, and the
  relation ids read with a sign);
- every destination within 1.4 mm of legacy's, 2,660 of them within 1e-6 m. Of the 108 farther than that,
  all are areas: ghsci stores EPSG:4326 and the projection round trip is about 1.4 mm. Measured on the 105
  area destinations, the centroid in the metric CRS is within 2.4e-9 m of legacy's on all 105; a point on
  the surface is within 1e-5 m on 4 of them, with a worst case of 16.5 m;
- through the distance rules of the previous section, the share of origins whose distance equals legacy's
  goes from 88 % to 99.8 % for convenience (17,852 of 17,880), from 85 % to 99.8 % for fresh food
  (17,489 of 17,522) and from 99.4 % to 99.7 % for OSM public transport (25,389 of 25,464); the origins
  whose presence of a distance differs from legacy's go to zero. GTFS stops (24,890 of 24,950, S1.7) and
  open space (7,033 of 22,444, S1.6) are unchanged;
- only the indicators that read destinations moved (16); `legacy_v0` and `v1` are byte for byte what they
  were, with the same results.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A comparison
showing that dropping lines or splitting rings loses real destinations in the cities this method is used
for would argue for keeping them in a reviewed method (`v1`), never in `legacy_v4_16`.

## Areas of open space are made from OSM the way legacy's import presents it

**What we do.** The same methodology field, `destination_osm_model` (`"ghsci"` in `legacy_v0` and `v1`,
`"legacy"` in `legacy_v4_16`), now also tells the open-space loader how to read OSM, and a second field,
`large_open_space_strict`, changes one comparison. The definition of an area of open space (the tag rules, the
exclusion mask, the `linear_feature` and `acceptable_linear_feature` rules, `within_public`, the 0.001 ha floor) is
byte for byte legacy's in both models; what differs is the polygons it is applied to and a few numbers:
- osm2pgsql writes a multipolygon with several outer rings as one row per ring, so each ring has its own flags,
  and the mask is subtracted from each ring on its own. The `legacy` model does the same and numbers the
  rings in the reference (`open_space_relation_9_part0`, `_part1`).
- osm2pgsql fills only the columns of its default style; legacy's `_02` then adds an empty column for each key of
  its open-space definition. So 14 keys are never seen (`golf`, `playground`, `river`, ...): a park tagged
  `golf=*` is still public in legacy. The list is the one the destinations already use (`_osm_import.py`).
- Roundness and the 800 m diameter limit come from `ST_MinimumBoundingCircle`, whose polygon has 192 sides and
  an area 1.0000893 times the true circle's. A rectangle at roundness 0.2500 is linear in legacy (0.24998) and not
  in ghsci's own model (0.2516). The `legacy` model uses the 192-gon (`192 r^2 tan(pi/192)`).
- Clusters are `ST_ClusterWithin(geom, .001)`: polygons within 1 mm, not only touching ones.
- A polygon the exclusion mask cut into several parts clusters with its neighbours but is then lost from the
  area: legacy joins the cluster's pieces back to `open_space` on identical geometry (`USING(geom)`), which a
  multi-part row never has. The `legacy` model does the same.
- osm2pgsql writes every exterior ring counter-clockwise from its westernmost vertex (lowest longitude, then
  latitude), and legacy rewrites a row with `ST_Difference` only where it `ST_Intersects` the mask. The
  `legacy` model orders the rings that way before reprojecting and subtracts the mask only from polygons that
  truly intersect it. This matters because the 20 m entry points of an area start at the first vertex of its
  exterior ring: a different ring start moves every point by up to 10 m.
- Large open space is `aos_ha_public > 1.5`, more than 1.5 ha, where ghsci's own rule is at least 1.5
  (`large_open_space_strict`). Las Palmas has no area of exactly 1.5 ha (decision D9 of the parity plan).

Each is an ordinary methodology consequence; nothing refuses or warns about another value, and "Restore default
settings" resets it. The loader takes the model as `osm_model` (left out of its stored parameters while `ghsci`,
so the fingerprints of other projects do not move).

**Why.** The distance to the nearest park is measured from the points on the boundary of an area of open space.
With ghsci's own model 31 % of the sample points had legacy's distance to the nearest public open space, because
the entry points began elsewhere on the ring and legacy's multi-ring and cluster rules built different areas.

**The alternative.** Keep ghsci's polygons: one per OSM element, every tag, true circles, touching-only clusters,
every part of a cut polygon, rings in the order the data arrive. These are easier to defend as a method (a cut
park is still a park) and a reviewed method (`v1`) would keep them; the parity version exists to say what legacy
says.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver and the loader as
shipped (`harness/s1_6_gate.sh`, report `log/S1.6/pr11`), against legacy's `open_space`, `aos_public` and
`aos_nodes` from its reference run:
- on legacy's own 5,348 `open_space` rows the legacy model reproduces every flag (0 differences on 5 flags),
  roundness and diameter to 1e-9 relative, the 760 public areas with equal public area, and the union of all
  areas with a symmetric difference of 0 (`harness/s1_6_open_space.py`);
- through the pipeline: 760 areas and legacy's 760; 757 have a twin with the same outline (Hausdorff distance at
  most 1.4 mm, the 4326 round trip) and public area within 1e-6; the same number of ring points in all 757;
- of the three without a twin, two (AOS 383 and 3289) lie within 100 m of the edge of the buffered region, where
  legacy's `osmconvert` cut the OSM extract and ghsci's PBF is whole: five elements differ there (relation 9382235
  and ways 365055830, 53007443, 946946451, 221796915). Given legacy's own geometry for those five, both have a
  twin. The third (AOS 1081) is a cluster of 23 polygons that ghsci splits in two; the polygons differ from legacy's
  by less than 5 mm (the 4326 round trip) and given legacy's own geometry for its 23 elements it has a twin
  (`explore/aos_fix5.py`), so it is coordinate noise acting on a containment or clustering test. Total public area 209.907 ha against 209.581 ha, the difference being those rim areas;
- entry points: 6,436 of 8,414 ring points within 5 mm of legacy's (from 1,081 before the ring order), and, of the
  areas made of one polygon, 591 of 596 have every point there. The areas made of several polygons have 68 of 161:
  the start of a union's ring is set by GEOS, and legacy's PostGIS ran GEOS 3.9.0's overlay where shapely has
  GEOS 3.13's OverlayNG. Same vertices and direction in 167 of 167 rings, same first vertex in 99. Not reachable
  without the old overlay;
- distances: the share of sample points whose distance to the nearest public open space (any) equals legacy's goes
  from 31.3 % (7,033 of 22,444) to **83.6 %** (18,786 of 22,458), and the origins whose presence of a distance
  differs from legacy's from 131 to 0. The other four distances are unchanged;
- 6 indicators moved, all in the distance family; `legacy_v0` and `v1` are byte for byte what they were, with
  the same results.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A comparison showing
that losing a cut park from the area, or counting a 1.5 ha park as not large, misrepresents a city this method is
used for would argue for keeping ghsci's rules in a reviewed method (`v1`), never in `legacy_v4_16`. Reproducing the
union ring start would need legacy's overlay, so the 16 % of open-space distances that still differ stay a documented
floor.

## A transit stop's headway is counted the way legacy counts it

**What we do.** The methodology field `gtfs_headway_model` is `"gtfs_kit"` in `legacy_v0` and `v1` and
`"legacy"` in `legacy_v4_16`, and the GTFS loader takes it as `headway_model`. Both read the same feed over the
same service dates and the same window; what differs is the number a stop is given. gtfs-kit reports the mean
gap between a stop's consecutive departures in the window. Legacy (`_gtfs_utils.get_hlc_stop_frequency`) does
not look at gaps:
- for each stop, direction and service date it counts the departures whose `departure_time` falls in
  `[start, end)`, compared as text (`'07:00:00' <= t < '19:00:00'`), and takes `round(window_minutes / n)`,
  half to even, so a day's headway is a whole number of minutes;
- it averages those over the dates the stop is served and keeps the lower direction (`groupby(stop,
  direction).mean()`, then `min`); a trip with no `direction_id` is a direction of its own (-1);
- it works out each mode on its own, from the routes of one `route_type` (the ten standard types, one mode each),
  and a stop in two modes has a row for each; a stop counts as frequent when any row does, so the stop carries
  the lowest of its modes. A route of any other type belongs to no mode and its stops are not in the table;
- a `frequencies.txt` entry for a trip replaces the count for the stops of that trip: the average of
  `headway_secs` weighted by the hours of its window inside the analysis window (to one decimal), the lower
  direction, in minutes, even where the count would have given a shorter headway.

Consequences against gtfs-kit: a stop with one departure has a headway (the whole window; gtfs-kit has none),
the window excludes its end (gtfs-kit's includes it: 173 departures at exactly 19:00:00 in Las Palmas), a day's
headway is rounded, and `frequencies.txt` is read at all. The dates (end exclusive, Monday to Friday) are project settings in both models, as legacy's region config set
them (the parity project and the built-in reference run, on the 2025 feed, set 2025-04-05 to 2025-06-05; the other built-in
Las Palmas example, on the 2023 feed, sets 2023-04-05 to 2023-06-05); so is the window, whose default is the
methodology's (the last entry about GTFS below). The loader takes `headway_model` only under a methodology
that sets it (`exclude_if`), so the parameters and fingerprints of other projects do not change.

`legacy_no_direction_split` is not legacy parity, and the documentation that said so is corrected: legacy splits by
direction and keeps the lowest, as ghsci does by default; setting the flag pools the directions and reports a
shorter headway (2 legacy-only and 34 ghsci-only stops within 20 minutes in Las Palmas).

D5 (hand-rolled numerics) and D3 (copy legacy quirks) were applied per the plan's recommendation on your "proceed";
the veto stays open until merge. The counter is a small pandas module (`_gtfs_legacy_headway.py`), certified against legacy's own function
(below), not a new model.

**Why.** The share of people within 500 m of a stop with service at least every 30 minutes is a headline indicator
and decides on a cut-off. In Las Palmas the gtfs-kit number is 0.21 minutes lower than legacy's at the median
stop, up to 150 minutes different (a stop with four departures 30 minutes apart: 30 against 180), 12 of 837 stop headways agree, and the stops
within 30 minutes differ by 13 (8 only in ghsci, 5 only in legacy) and within 20 by 2.

**The alternative.** Keep gtfs-kit's gap. It measures what a traveller waits between buses: four departures in the
first hour and none in the other eleven give a short gap and a long window count, and the count hides the bunching.
A reviewed method (`v1`) would keep the gap and drop the rounding; legacy does neither, and the parity version
exists to say what legacy says.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, against legacy's `pt_stops_headway` from its reference run:
- **kernel** (`harness/s1_7_kernel.py`, report `log/S1.7/pr12/kernel.md`), legacy's feed through the loader: 837 of
  837 stops with a headway equal legacy's table (largest difference 0), and the same 723 within 30 and 485 within
  20 minutes (gtfs-kit: 12 of 837, 726 with 8 / 5 stops different, 483 with 0 / 2). Legacy's own function, fed the
  way legacy fed it, reproduces the table (837 of 837), so the kernel's oracle is sound;
- **golden** (`tests/fixtures/gtfs_legacy_headway_golden.json`, written by `harness/gen_gtfs_golden.py` from legacy's
  own function): nine small feeds that each pin a rule (window end, a single departure, half to even both ways,
  directions and a missing direction, unpadded times, calendar exceptions, modes, frequencies) and the Las Palmas
  2023 feed ghsci bundles, 788 stops, all replayed through the loader with equal headways. One line of legacy's
  function is rewritten in memory for pandas 3 (`fillna(inplace=True)` on a column does nothing under
  copy-on-write; legacy ran pandas 2.3.3, where it fills the column); nothing on disk is touched;
- **pipeline** (`harness/s1_7_gate.sh`, report `log/S1.7/pr12`): the 817 stops ghsci reads inside the buffered
  region have legacy's headway (largest difference 0 minutes), and the stops with a headway, within 30 (707) and
  within 20 minutes (475) are legacy's, stop for stop. The 20 stops of legacy's table that ghsci lacks lie outside
  the buffered region (legacy cut the feed at the bounding box); no indicator reaches them. Two indicators move
  (the access score for stops within 30 minutes and its population-weighted twin); `legacy_v0` and `v1` are byte
  for byte what they were, with the same results.

Not reproduced, on purpose: legacy stops with `sys.exit` when a feed has null departure times and no
interpolation is configured; ghsci fills them from the arrival time (the spec's fallback). Legacy's custom
`modes` and `agency_id` per mode have no ghsci equivalent beyond the `route_types` and `agency_ids` filters.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A comparison
showing that the count misranks real services in the cities this method is used for (a stop of four departures
bunched into one hour counted as frequent) would argue for the gap in a reviewed method (`v1`), never in
`legacy_v4_16`.

*Revisited 2026-10-26.* A `frequencies.txt` entry whose start or end time is not a time (blank, `7h`; GTFS requires
both) is no entry: it weighs nothing in the average, as gtfs-kit's expansion, which the in-window count reads under
every model, skips it. Legacy's `weight_hours` reads the times with `int()` and would stop there; the counter here
failed the run with no error code (found by `tests/unit/test_gtfs_input_hardening.py`). A feed whose frequencies are
written as GTFS asks gives the same result as before; Las Palmas has none.

## A transit stop's legacy headway, with the places that depend on how the feed is written put right

**What we do.** The methodology field `gtfs_headway_model` has a third value, `"legacy_corrected"`, and the GTFS
loader's `headway_model` too. It is legacy's counter (the entry above: `round(window_minutes / departures)` per
direction, mode and date, averaged over the dates the stop is served, the lowest direction and mode kept, a
`frequencies.txt` entry replacing the count) with two rules changed and a third made visible. Each is a place where
legacy's answer depends on how the feed is written and not on its service:
- **Times are compared as seconds, not as text.** Legacy's window is `'07:00:00' <= departure_time < '19:00:00'` on the
  strings, so `7:15:00` (GTFS allows `H:MM:SS`) is not in it and every 07:00-09:59 departure of a feed with unpadded
  hours is lost. Reading times as seconds is what the established tools do (tidytransit, gtfs-kit).
- **A departure is a departure.** The last stop of a trip (no next stop) and a stop time with `pickup_type` 1 (no
  pickup) are not counted; legacy counts every stop time in the window. This is a convention, not an error (ArcGIS
  Pro lets the user count arrivals or departures); it is the one a rider boarding at the stop sees. A row with no
  `stop_sequence` or no `stop_id` is not a stop time of its trip.
- **A direction that is not known is said so.** Legacy puts a trip with no `direction_id` in a direction of its own
  (-1), so for a feed that leaves the field out the two directions of a street are one group and the headway is
  half what either direction has. That is not changed: it is what gtfs-kit and ArcGIS do as well, and no established
  tool infers the direction (below). What changes is that it is no longer silent: every stop with a counted departure
  from a trip that has no `direction_id` is stored with `split_directions` false (the attribute the stop already has,
  true for every stop until now whatever the feed), and the loader logs how many stops that is. A trip that is not
  counted (a route type with no mode, a service that runs on none of the requested dates) flags nothing, and a feed
  with the field on most trips is not switched to anything: the labelled trips use their label and the others are their
  own group, as in legacy.

The headway being averaged only over the dates a stop is served (a stop served one weekday in five is reported with that
day's headway) is not changed in the counter either: the stop table already carries what tells it apart,
`service_coverage`, and the methodology field `gtfs_coverage_gate` is what reads it (`v1` sets 0.8, `legacy_v4_16` none);
a reviewed method sets the gate, not a new counter. No methodology sets `"legacy_corrected"` yet, so no project's
numbers move; the loader's other models, their parameters and fingerprints are as they were.

**Why.** The register of defects and changes of 2026-10-11 (DC-6, DC-7, DC-8, AP-10). Legacy's own function, run on the
small test feeds, gives the numbers the tests pin as legacy's; on legacy's own Las Palmas 2025 feed with its writing changed
the effects are: hours unpadded, stops within 20 minutes 485 to 367 and within 30 minutes 723 to 515; the direction field
removed, 485 to 519 and 723 to 734. None of them is a measurement of a city.

**Considered and not done: inferring the direction of a trip that has none.** The first version of this model took the
direction of a departure to be the next stop of its trip. It was measured and withdrawn. No established tool does it:
tidytransit and ArcGIS Pro use the field, Cal-ITP's high-quality-transit method works per (route, direction) with
shape-based collinearity, and OneBusAway infers a stop's direction from shapes and gives up where the junction is ambiguous.
On Las Palmas 2025 with the labels removed (837 stops, against the answer from its own labels) the next-stop rule was exact
for 79 % of stops against 74 % for legacy's pooling, but it traded pooling's one-sided error (26 % of stops too frequent, down
to half the true headway) for errors both ways (11 % too frequent, 9 % too sparse; up to 4 times too sparse at a stop
labelled 3 minutes). A bearing rule (split the next-stop bearings of a stop on their axial mean) was exact for 82 % (17 % too
frequent, 2 % too sparse). The aggregate sets looked close (481 against 484 stops within 20 minutes) only because the
errors cancel. Synthetic feeds show why a rule from the stop sequence cannot be exact: a hub where three routes diverge after
the stop, a trunk with two branches, and an express service sharing a stop with a local one are one direction of travel and
several next stops, so the lowest group wins and a stop every 10 minutes reads as every 30. The answer from the labels is
itself not physical direction: `direction_id` 0 and 1 are only consistent within a route. A real fix is Cal-ITP's: a
headway per (route, direction), combined across routes only where their shapes are collinear (register item DC-7, large).

**The alternative.** Keep legacy's rules, which is what `"legacy"` does and what `legacy_v4_16` still sets. They are
legacy's, and the two defects that depend on the writing of a feed do not show on a feed that is written the way legacy's
Las Palmas feed is.

**Evidence.** Small feeds, one per defect (`tests/unit/test_gtfs_legacy_corrected.py`), pin what legacy's counter gives
(checked against legacy's own function) and what this gives: unpadded hours 27 minutes against 20; no `direction_id` 10 and
10, every stop flagged; two trips with no `direction_id` among labelled ones 21 and 21, the stops they serve flagged; the
last stop and a no-pickup stop not counted; twelve stops in any order with text sequence numbers; a blank time; the window
edges; a stop served one weekday in five has coverage 0.2 and is dropped by the `v1` gate and kept by `legacy_v4_16`. On the
Las Palmas feeds, written the way legacy expects (padded times, `direction_id` on every trip, no stop flagged): 2023 feed, 8
of 788 stop headways differ from legacy's, all longer (stops whose arrivals at the end of a trip no longer count), and the
stops within 20 and 30 minutes are the same sets (448 and 675); 2025 feed, 12 of 837 differ, within 20 minutes 485 to 484 and
within 30 minutes 723 unchanged. With the defects put into the 2025 feed: hours unpadded, 484 and 723 again, as for the clean
feed; direction field removed, 496 and 724 with all 837 stops flagged (legacy 519 and 734). The legacy path is byte for byte
what it was (22 frames compared exactly, the golden cases and both Las Palmas feeds, split and pooled). The first run on the
real feed gave every stop a null headway: its `pickup_type` is a nullable integer whose missing values compared as unknown and
dropped every row, which the small feeds (plain integers) did not show; a test on the bundled feed pins it.

**What would change our mind.** A published, validated way to infer a trip's direction from its stop sequence or shape, or
the choice of the Cal-ITP per-(route, direction) definition for a reviewed method.

## An access score is NaN for a category no sample point reaches

**What we do.** The methodology field `absent_category_score` is `"zero"` in `legacy_v0` and `v1` and `"nan"` in
`legacy_v4_16`. The binary rule itself (1 within 500 m, else 0; an origin that reaches nothing scores 0) is legacy's in
both models, bit for bit. What `"nan"` adds is legacy's last line of `binary_access_score` (and of `soft_access_score`):
```
nulls = df[distance_names].isnull().all()
df1[nulls.index[nulls]] = np.nan
```
when the distance column is null for EVERY origin, the whole score column is NaN. In ghsci that is a null result for
every origin of the score (lineage reason `category_unreachable_everywhere`), and the two composites that read it follow
legacy's pandas: `sp_daily_living_score` adds the scores that exist (`sum(axis=1)` skips NaN), `sp_access_pt_any_score`
takes the larger of the two that exist (`max(axis=1)` skips NaN; NaN only where both are, which here means no value for
anyone). The model applies to both scoring methods. One origin that reaches the category is enough for the rest to
score 0, not NaN.

This decision is the sample-point layer. The grid cells (`pct_access_500m_*_score`) follow it in "The access figure of
a grid cell is the share of its sample points that reach the place type" below (no value in any cell, and so none in the
city share); the city weights (S4.1) are still ghsci's. A project whose GTFS feed is absent still has no
`sp_access_pt_gtfs_any_score` at all where legacy writes an all-NaN column; every consumer reads the two the same, so it
is not reproduced.

D8 was applied per the plan's recommendation on your "proceed with S2.2"; the veto stays open until merge.

**Why.** "Nobody in this city can reach a convenience store" and "everyone in this city scores 0 on convenience" are
reported differently: the second is a measured result, the first says the category is not present in the data at all
(an OSM extract with no shop tags, a taxonomy without the category). Legacy reports the first as no value, and its
daily living score then counts the categories that exist instead of treating the missing one as a failure.

**The alternative.** Keep 0 (`11_INDICATOR_CATALOG.md` decided on it): nobody within 500 m is a true 0 % access, a
missing value in a report hides the problem, and a daily living score that quietly omits a component is easy to
misread. A reviewed method (`v1`) should keep 0; legacy does not, and the parity version exists to say what legacy says.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, against legacy's `indicators_sample_points`:
- **kernel** (`harness/s2_2_scores.py`, report `log/S2.2/pr13/kernel.md`): legacy's distances (`sp_nearest_node_*`, NaN
  where nothing is within 500 m) through ghsci's score give legacy's `sp_access_*_score` for all 26,743 origins in each
  of the five categories, bit for bit and NaN pattern included, and legacy's own function reproduces the stored scores
  the same way;
- **golden** (`tests/fixtures/access_score_legacy_golden.json`, written by `harness/gen_access_score_golden.py` from
  legacy's own `binary_access_score` and `soft_access_score`): columns that each pin a rule (a mixed column, exactly
  500, none reached, all reached, all beyond, one reached), replayed for both methods;
- **pipeline** (`harness/s2_2_e2e.py`, report `log/S2.2/pr13/e2e.md`): the scores equal legacy's for 26,732, 26,735,
  26,739, 26,736 and 26,733 of the 26,739 shared origins, and every one of the 20 that differ is an origin whose
  distance (ghsci's against legacy's) is on the other side of 500 m, the remainder of the distance differences the
  previous steps documented. Las Palmas reaches every category, so no indicator moves against the run before, and
  `legacy_v0` and `v1` are byte for byte what they were;
- **a category nobody reaches** (`harness/s2_2_absent_run.sh`, report `log/S2.2/pr13/absent.md`): the Las Palmas project
  with a convenience category that matches no OSM element. Under `legacy_v4_16` the convenience score is null for all
  26,744 origins, the daily living score is still there for every origin and equals the fresh food and transit scores
  added, and every indicator result set succeeds; under `legacy_v0` the convenience score is 0 for every origin and the
  daily living score is the same.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A report or an export that
cannot show a missing score where the category is really absent would argue for keeping 0 in `v1` and for a flag on
the null (the lineage reason is already there), never in `legacy_v4_16`.

## Large open space and frequent service have sample-point distances and scores again

**What we do.** Under every methodology, the sample-point distance and score for three destination categories run
again: large public open space (`sp_distance_public_open_space_large_m`, `sp_access_public_open_space_large_score`) and
the stops with service every 30 and every 20 minutes (`sp_distance_pt_gtfs_freq_{30,20}_m`,
`sp_access_pt_gtfs_freq_{30,20}_score`). They were removed in the 2026-09 orphan cut because nothing consumed them
(about 100,000 result rows per run each); the destination table kept the rows because the fused grid scores route to the
same destinations. The producers, the predicates (`area_ha >= 1.5` or, under `legacy_v4_16`, `> 1.5`; `headway_min <= 30`
and `<= 20`) and the score rule are the ones the other five categories use, unchanged; what changes is that
`DESTINATION_CATEGORIES` and `_FAMILY_1` have eight rows each, and the retirement list (`_SP_DISTANCE_RETIRED`) is gone.
The stop categories still require `pt_stop`, so a project without a GTFS feed leaves them unscheduled.

D9 was applied per the plan's recommendation on your "proceed with S3.2", which needs them: legacy's grid access is the
mean of the sample-point scores of each cell, and these are three of its nine columns (S3.2 follows). Until that step
lands the six indicators are minted and not read. The cost is about a third more stored results: Las Palmas
585,080 results before, 785,612 after, under `legacy_v0` and `v1` as well.

**Why.** Legacy computes all eight sample-point distances and scores (`sp_nearest_node_*`, `sp_access_*_score`), and a
parity check against `indicators_sample_points` needs them; the grid step cannot be exact without them.

**The alternative.** Keep them retired and compute the three in the grid kernel from the stored sample points. That
avoids the rows for projects that never read them, at the price of a second implementation of the sample-point
distance and score; the grid mean of per-point scores (including the transit score, a per-point maximum) is then only
exact if both stay in step. The eight rows of one table are simpler. Projects that do not want them can list the slugs
in `indicators.disabled`.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s2_6_gate.sh`, report `log/S2.6/pr14`), against `indicators_sample_points`:
- stops every 30 minutes: 23,478 origins have a distance and legacy has 23,478; 23,418 are equal (99.7 %), no origin
  differs in having one; every score that differs from legacy's (10 of 26,739) has its distance on the other side of
  500 m. Stops every 20 minutes: 21,994 and 21,994; 21,943 equal (99.8 %); 7 scores differ, all across 500 m. The headway
  of S1.7 makes the two stop sets legacy's;
- large public open space: 12,183 origins have a distance and legacy has 12,181; 6,520 of 12,167 are equal (53.6 %), 30
  differ in presence; 45 scores differ, all across 500 m. This is the entry-point floor of S1.6, larger here because the
  large areas are the unions: of legacy's 25 areas over 1.5 ha, 17 are made of several polygons and 2 of those have
  every ring point where legacy's are, against 8 of 8 for the single polygons (1,294 of 2,103 ring points in all);
- every distance is a whole number; no existing indicator moves against the run before; the six are the only new ones;
  `legacy_v0` and `v1` store the same results as before plus the six, all equal within 1e-12.

**What would change our mind.** If the stored rows turn out to cost more than they are worth for projects that read
none of them, the three can move into the grid kernel (the alternative) once S3.2 shows how the grid reads them.

## The access figure of a grid cell is the share of its sample points that reach the place type

**What we do.** The methodology field `grid_access_from_sample_points` is `False` in `legacy_v0` and `v1` and `True` in
`legacy_v4_16`. It changes where the nine `pct_access_500m_*_score` grid indicators get their value. Legacy
(`_12_aggregation`) takes every sample point's access score, groups them by grid cell and writes
`groupby('grid_id').mean()`, then multiplies every `pct_` column by 100. ghsci's own grid access routes from ONE
representative point per cell (`legacy_v0`: a point on the surface of the cell clipped to the region, so a value is 0 or
100) or from every street sample after re-snapping it (`v1`). Under `legacy_v4_16` the grid kernel does what legacy does:
- a cell's value is `mean(scores) * 100`, divided first and scaled after (legacy's order; summing 100s differs in the last
  bit), over the cells that hold at least one sample point; a cell without one has no value;
- the scores are the sample-point scores themselves: the same shared routing prep, destination field, two-node distance
  and `score_array` as `sp_access_<key>_score`, so a cell is the mean of the stored scores of its points and not a second
  measurement (a point belongs to the first cell that covers it, as the sample-point loader assigns it);
- `pct_access_500m_pt_any_score` is the mean of the per-point maximum of the two sources, read from
  `sp_access_pt_any_score` as a grouped mean, not the larger of two cell means (the two differ when one point reaches
  the one source and its neighbour the other);
- under `absent_category_score = "nan"` a category no sample point reaches has no value in any cell (decision D8 of the
  parity plan, applied to the grid; the lineage says why), as legacy's NaN means. The regional `pop_pct_*` shares
  then have nothing to average and have no value either.

The Dijkstra of a category is shared with the sample-point producer through the run's destination-field cache, so the grid
kernel adds no routing under `legacy_v4_16`. Cell membership (at least 10 % inside the region, S3.1) and the weights of the
regional shares (the whole integer population, S4.1) are not in this step.

D6 and D8 were applied per the plan's recommendation on your "proceed with S3.2"; the veto stays open until merge.

**Why.** The sample-point access scores are the unit legacy measures and the cell value is only their mean. With one
point per cell Las Palmas gave legacy's value in 2,646 to 2,834 of legacy's 3,068 cells, and the population-weighted
city figures were 0.4 to 2.2 points below legacy's.

**The alternative.** Keep one routed point per cell. It is cheap and independent of the sample points (a cell with no
street still gets a value), and the all-origins support of `v1` already shows the mean over street samples is the better
estimate of a cell; but it reports only 0 or 100 per cell, which no reader of a legacy map expects, and it cannot be
checked against legacy by a cell-level comparison. A reviewed method (`v1`) keeps its own.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s3_2_gate.sh`, report `log/S3.2/pr15`), against `indicators_100m_2025`:
- every one of legacy's 3,068 cells is a ghsci cell with a value, and the value is legacy's in 3,067, 3,068, 3,068, 3,063,
  3,034, 3,067, 3,066, 3,067 and 3,068 of them (fresh food, convenience, OSM transit, open space, large open space,
  transit stops, stops every 30 and every 20 minutes, any transit); before 2,646 to 2,834. Every cell that differs holds a
  sample point whose score differs from legacy's (the distance residuals of S1.5, S1.6 and S2.1; the 34 cells of large open
  space are the entry-point floor of S1.6) and none is unexplained;
- every ghsci value is 100 × the mean of the stored sample-point scores of its cell, bit for bit, for all nine slugs;
- 12 cells that legacy does not have also have a value (fewer than 10 % inside the region, S3.1);
- the nine regional shares move from 0.4 to 2.2 points below legacy's to within 0.26 points above it; the rest is the
  weights and membership of S3.1 and S4.1;
- 18 indicators move against the run before, the nine grid slugs and their nine regional shares and nothing else;
  `legacy_v0` and `v1` store the same results as before, byte for byte.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A report that needs a value
for a cell with no sample point (a park, a square) would argue for the routed point in a reviewed method (`v1`), never in
`legacy_v4_16`.

*Revisited 2026-10-11.* `v1`'s own cell value is also a mean over its street samples, so its
`pct_access_500m_pt_any_score` is now read the same way: the mean of each sample point's better
score of the two sources (`sp_access_pt_any_score`), not the better of the two cell means (a cell with one
point that reaches only a stop of the one source and one that reaches only the other's was 50, and is
100). With no sample point the grid is one point per cell and the maximum of the two stands. `legacy_v0`
is unchanged (one point per cell, where the two are equal). The same pass fixed a `v1` crash when a kind of
place is absent from the area (the rows are the cells', not one per origin).

## A project that chooses no transit window is measured over legacy's twelve hours

**What we do.** The methodology field `gtfs_default_time_window` is `None` in `legacy_v0` and `v1` and
`("07:00:00", "19:00:00")` in `legacy_v4_16`. When the first GTFS feed of a project declares no `time_window`, the
resolver sends the methodology's band to the GTFS loader as `{"start": "07:00:00", "end": "19:00:00"}`; a methodology
with no default sends nothing, and the loader's own default, the weekday AM peak (07:00-10:00), applies as before. The
settings page shows the same band as the default hours (it reads them from `GET …/gtfs/days`), and a timetable added
through it states no hours, so it is measured in that band. A window the project sets is used as set: a named bucket,
an explicit band, or the AM peak itself. The dates stay the project's (`date_range`; legacy's region config requires
them and has no default), and a band measures Monday to Friday, as legacy's `dow` does.

Legacy's default is `GTFS_DEFAULTS['analysis_period'] = ['07:00:00', '19:00:00']` (`ghsci.py`), which a feed's or a
region's own `analysis_period` replaces (`resolve_gtfs_setting`). The settings page reads the methodology's hours from the
days route (`GET …/gtfs/days`), so the hours it shows are the ones the run uses.

This closes the question left open by the headway step: the window was a project setting with no legacy default, so a
project that omitted it measured a quarter of legacy's day.

**Why.** The share of people near a stop with service every 30 or every 20 minutes depends on the hours counted, and the
headway rule of the previous GTFS entry reproduces legacy only over legacy's hours. In Las Palmas, with no window
chosen, 334 of 817 stop headways equal legacy's (the other 483 are the AM peak's), and the stops within 30 minutes
differ by 11 (only ghsci) and 17 (only legacy), within 20 minutes by 20 and 1.

**The alternative.** Keep the AM peak as the default. It is a standard bucket (TCQSM) and a short, busy band, and the
gtfs-kit model is built around it; a reviewed method (`v1`) keeps it. But `legacy_v4_16` exists to say what legacy
says, and anyone who wants the peak picks it in the window picker or states it in the configuration.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver with the project's GTFS
source stating no window (`harness/s1_7b_gate.sh`, report `log/S1.7/pr16`), against `pt_stops_headway`:
- the commit before: 334 of 817 headways equal legacy's, 701 stops within 30 minutes against legacy's 707 (11 only in
  ghsci, 17 only in legacy), 494 within 20 against 475 (20 and 1);
- this commit: 817 of 817 equal (largest difference 0), and the stops within 30 and 20 minutes are legacy's, stop for
  stop (707 and 475);
- 8 indicators move against the run before, all of the transit frequency family (the two distances and the two scores of
  a sample point, the two grid and the two city figures); `legacy_v0` and `v1` with no window store the same results as
  before, byte for byte.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule.

## A grid cell is analysed when a tenth of it lies inside the region

**What we do.** The methodology field `grid_cell_min_inside` is `None` in `legacy_v0` and `v1` and `0.1` in
`legacy_v4_16`. Legacy (`_12_aggregation`) builds its grid summary from the cells with
`SUM(ST_Area(ST_Intersection(cell, region))) / ST_Area(cell) >= 0.1` that also hold a sample point. A cell under that
share still touches the region, so it stays in the region's population and area, which sum every cell that touches it
(`population_border_cells`), but it has no grid indicator and, having none, no weight in a regional figure.
- the grid loader measures the share, in the CRS the grid is built in, and stamps it on each cell as
  `analysis_region_planar_fraction` (loader parameter `analysis_planar_fraction`, set by the resolver only under a
  methodology that asks, so the parameters and ingestion key of other projects do not change). The CRS is the project's
  `metric_crs` when the raster is resampled, the source raster's own when a project supplies it already resampled, the
  fishnet's or the canonical lattice's otherwise; the cells and the region, stored in EPSG:4326, are put back into it
  vertex by vertex, which is how legacy's own geometries were made;
- the indicator worker drops the rows of the cells under the share from every grid-cell indicator before they are
  stored, ephemeral intermediates included, so a new grid indicator follows the rule without knowing it exists; the
  indicators built on a grid indicator, and the regional rollups, which take the cells that have a value, follow. A cell
  a scenario adds has only the geodesic share its derivation stamps, and that stands in; a cell with no share at all is
  kept, and the run says so (unknown is not small, and dropping data on no information is the worse mistake);
- "at least one sample point" is not part of this rule: the kernels that read the points already leave a cell with none
  empty. `grid_sample_point_count` (zeros for empty cells, S3.4) and `population_per_sqkm` (a density for every populated
  cell, S3.5) keep their own cell sets for now, restricted to the cells at or above a tenth.

The geodesic `analysis_region_area_fraction` the loader already stamps is not this share. It is a ratio of areas on the
ellipsoid; in Las Palmas it differs from legacy's planar ratio by up to 0.0018 (114 of 4,142 cells by more than 1e-4), and
the planar ratio itself reads up to 0.0007 apart in the UTM zone and 0.0018 in Web Mercator, because a
straight cell or region edge in one projection is a curve in another. Neither can say which side of 10 % a border cell is on.

D7 (city membership) was applied per the plan's recommendation on your "proceed with S3.1"; the veto stays open until
merge. The weights of the regional figures (the whole integer population, S4.1) are not in this step.

**Why.** In Las Palmas 171 of the 4,142 cells that touch the region are under 10 % inside, 12 of them with sample
points (986 of the 379,235 people live in the 171). Those 12 cells had grid values ghsci published and legacy does not,
and counted, a little, in the city's figures.

**The alternative.** Keep every touching cell, weighted by its share (`legacy_v0`, `v1`): a cell with 5 % inside brings 5 %
of its people, which is the better estimate of the region's figure and needs no threshold. The threshold is legacy's, and
the parity version exists to say what legacy says.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s3_1_gate.sh`, report `log/S3.1/pr17`), against legacy's tables:
- legacy's own SQL, replayed on its tables, gives exactly the 3,068 cells of `indicators_100m_2025` (3,971 are at least
  10 % inside, 3,068 of them hold a point);
- the stamped planar share equals legacy's for all 4,142 cells that touch the region (largest difference 4.7e-11), and the
  3,971 cells at or above 10 % are legacy's;
- no cell under 10 % has a row of any grid indicator; the nine grid access indicators, the four `local_*` means, the
  daily living, walkability and the two all-cities walkability indicators have exactly legacy's 3,068 cells (before, 12
  more); `grid_sample_point_count` and `population_per_sqkm` have the 3,971 cells at or above 10 % (S3.4 and S3.5 take
  the 903 without a point);
- 35 indicators move against the run before: the 19 grid indicators and 16 regional figures. The region's population
  (379,235), area and densities do not move. The nine access shares move by at most 0.003 points (the 12 cells weigh
  little); the 0.05 to 0.26 points between them and legacy's is the weighting and the cells' people, S4.1;
- `legacy_v0` and `v1` store the same results as before, byte for byte.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A report that wants the
people of a border cell whatever its share would argue for the fractional weight in a reviewed method (`v1`), never in
`legacy_v4_16`.

## A region's population-weighted figures weigh each cell as legacy does

**What we do.** Legacy (`calc_cities_pop_pct_indicators`) computes each regional figure as
`(pop_est * value).sum() / N` over the grid summary, with `N = pop_est.sum()` over every cell of it, a column of NaN
giving NaN. Three things differ from ghsci's own weighted mean, which is `SUM(value·w·m) / SUM(w·m)` over the cells that
have a value, with `w` the cell's population and `m` the share of its people inside the region:
- the weight is the cell's whole integer population (`pop_est`), not the share inside the region. This is the existing
  methodology field `population_border_cells = "whole"` (until now only the region's population and density), and the
  resolver drops the share multiplier from the weighted mean under it;
- a cell without a value keeps its people in the denominator, and adds nothing to the numerator. New field
  `regional_mean_missing_cells`: `"leave_out"` in `legacy_v0` and `v1`, `"count_weight"` in `legacy_v4_16`. The aggregate
  takes it as `keep_null_weights` (the port, the DuckDB and Postgres pushdowns and the Python scenario path, which must
  agree to the last bit): a child with no value is validated like any other, so its missing population is an error, and a
  group with no valued child has no row;
- the cells are S3.1's: 10 % or more inside the region, with a sample point.

A region row now says how its people were counted (`lineage_json`: `population_boundary_method`,
`boundary_allocation_assumption`, and `cells_without_a_value` under legacy's rule). Cells that have a sample point but
no row at all in a grid indicator (a `local_*` mean whose points are all NaN) are not in the denominator: ghsci's grid
indicators leave such a cell out instead of writing a null row, so legacy's `N` would be short of its people. Las
Palmas has none in the regional indicators; a city whose transit feed covers only part of it might. Writing a null row
for them belongs to S3.3, which reworks those means.

D7 (city weights) and D8 (a NaN indicator gives NaN) were applied per the plan's recommendation on your "proceed with
S4.1"; the veto stays open until merge.

**Why.** In Las Palmas the nine access shares were 0.05 to 0.26 points above legacy's and the neighbourhood population
density 51 people per km² above (18,526.5 against 18,475.6): the weights and the border cells, not the cell values.

**The alternative.** Keep the share of a border cell's people as its weight (`legacy_v0`, `v1`): a regional figure is then
about the people inside the region, and a border cell's whole population is not. The whole population is legacy's, and
the cells that have no value dropping out of the denominator makes a regional share a share of the people who were
measured; legacy's counts everybody. The parity version exists to say what legacy says.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s4_1_gate.sh`, report `log/S4.1/pr18`), against `indicators_region`:
- every one of legacy's 3,068 summary cells is a ghsci cell with the same whole population, and each of the 13 regional
  indicators has exactly those cells; `N` is legacy's 367,328;
- legacy's formula over legacy's own cell values and ghsci's weights gives legacy's regional value for all 13 (relative
  difference 0): nothing else differs; legacy's formula over ghsci's cell values gives ghsci's stored value (largest
  relative difference 2.1e-15);
- the regional value equals legacy's to 4e-14 for the convenience, OSM transit and any transit shares (the values of those
  three are legacy's in all 3,068 cells; before they were 0.07 to 0.26 points apart). The others differ by 8e-4 to 0.067
  points (access) and 0.042 people/km² (density), all of it the cell values (the distance residuals of S1.5 to S2.2);
  before, 0.05 to 0.26 points and 50.9 people/km²;
- 16 indicators move against the run before, all regional figures; no grid indicator, population, area or density moves.
  `legacy_v0` and `v1` store the same results as before, byte for byte;
- the contract tier pins the pushdown on both engines (a valueless child counts only in the denominator, an all-valueless
  group has no row, a valueless child with no population raises only when it counts, SQL and Python agree), and the worker
  test runs the three methodologies through the baseline and the scenario path.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A report that reads the
regional share as "of the people we could measure" would argue for leaving valueless cells out, in a reviewed method
(`v1`), never in `legacy_v4_16`.

## A grid cell's area is the planar one, in the grid's CRS

**What we do.** The methodology field `cell_area` is `"geodesic"` in `legacy_v0` and `v1` and `"planar"` in
`legacy_v4_16`. Legacy (`_04`) sets `area_sqkm = ST_Area(geom) / 10^6` in the project CRS and
`pop_per_sqkm = pop_est / area_sqkm`; every one of its 10,831 cells is exactly 0.01. ghsci stamped `area_km2` on each
cell as the area of its footprint on the WGS84 ellipsoid, which divides into `population_per_sqkm` and into the
neighbourhood densities of every sample point (`sp_local_nh_avg_pop_density`, `..._intersection_density`).
- the grid loader takes a new parameter `planar_cell_area` (set by the resolver only under a methodology that asks, so the
  parameters and ingestion key of other projects do not change) and stamps `area_km2` from the lattice itself, not from
  the footprint reprojected, which would be off by the projection's round trip: `w * h / 10^6` for a lattice of `w` by `h`
  metre cells, so `100 * 100 / 10^6` is the double nearest 0.01, bit for bit what legacy stores. The size is the resampled
  lattice's (`resample_m`), the fishnet's (`grid_size_m`), the canonical lattice's, or the source raster's own pixel for
  native projected pixels (a raster a project supplies already resampled, as legacy's chain writes it). A geographic
  raster's pixels have no metric size and keep the geodesic area;
- `population_per_sqkm` says which area its density divides by in `lineage_json`. The region's area, which the plan's
  D15 also covers (S4.3), is not in this step: it is a polygon, and a planar area for it reprojected from the stored
  EPSG:4326 geometry would not be bitwise legacy's.

The choice is not cosmetic. EPSG:5635 (REGCAN95 / LAEA Europe, the CRS legacy names for Las Palmas) is equal-area, so
the geodesic and planar areas of its 100 m cells agree to 5 parts in a billion. In a UTM zone the scale is not 1: a
100 m by 100 m cell is 0.0100075 km² on the ellipsoid, so a project with no `metric_crs` set (the zone is picked) gets
densities 0.075 % lower than legacy's rule gives, and the same city reads sparser or denser by the CRS. A scenario-added
cell still gets the geodesic area its derivation computes.

D15 was applied per the plan's recommendation on your "proceed with S3.5"; the veto stays open until merge.

**Why.** Bitwise equality of `population_per_sqkm` with legacy's needs the same area; and the sample-point
neighbourhood densities, the walkability index and the city figures built on them were all off by it.

**The alternative.** Keep the ellipsoidal area. It is the true area of the cell and does not depend on the projection the
user picked; for a cell of a UTM lattice, legacy's number is the one that is wrong by 0.075 %. A reviewed method (`v1`)
keeps it; the parity version says what legacy says.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s3_5_gate.sh`, report `log/S3.5/pr19`), against `population_100m_2025`:
- the stamped `area_km2` is legacy's `area_sqkm` in 10,831 of 10,831 cells, bit for bit (3 before);
- `population_per_sqkm` is legacy's `pop_per_sqkm` in all 3,971 cells it has a row for, bit for bit (448 before);
- the grid's neighbourhood densities, which were equal to legacy's in no cell, are now equal in 3,039 of 3,068
  (population) and 3,036 of 3,068 (intersections); the rest is the sample points, S3.3. The city values and the largest
  differences did not move (they are in those few cells);
- 13 indicators move against the run before, all of the density family and what is built on it; the access, daily living
  and sample-point count indicators do not. `legacy_v0` and `v1` store the same results as before, byte for byte;
- 17 of 17 mutants caught.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A user who sets a UTM
`metric_crs` and wants true densities would argue for the geodesic area as the default of a reviewed method.

## A node, an intersection and a sample point are placed in a cell by its exact box

**What we do.** The methodology field `cell_bounds` is `"footprint"` in `legacy_v0` and `v1` and `"lattice"` in
`legacy_v4_16`. Legacy puts a node in a grid cell (`spatial_join_index_to_gdf`), counts an intersection in one
(`st_contains(h.geom, i.geom)`) and gives a sample point its `grid_id` against the polygons of its population grid, whose
corners are the lattice's own floats. ghsci stored each cell in EPSG:4326 and reprojected it back, which moves an edge by
about a millimetre and a half in EPSG:5635: a node or a point within that of an edge went to the neighbour.
- the grid loader takes a new parameter `exact_cell_bounds` (set by the resolver only under a methodology that asks, so
  other projects' parameters and ingestion keys do not change) and stamps each cell with `cell_bounds_m`
  (`[minx, miny, maxx, maxy]`) and `cell_bounds_crs`: `c + col * a` and `f + row * e` of the raster's transform, which is
  what GDAL writes for a pixel. In Las Palmas this is legacy's polygon bit for bit in all 10,831 cells. It applies to
  raster pixels, resampled (the transform is in the resample audit) or native and projected; a fishnet, a canonical
  lattice, a geographic or a rotated raster keep the footprints;
- the shared helper `spatial/cell_bounds.exact_cell_polygons` returns the boxes when every cell has one in the target CRS
  (compared as CRSs, not strings) and nothing otherwise. The neighbourhood densities (node to cell, intersection count per
  cell) and the sample-point loader (a point's parent cell) use it; without boxes they use the footprints as before.

What stays between ghsci and legacy, and why. (1) The 9 origins of the S1.8 open-space edge floor (5 ghsci origins inside
legacy's areas of open space by 0.2 to 1.4 mm, 4 legacy within 4e-10 m outside ghsci's): they change the points of 8
cells, the count and means of those, and, through the mean and spread of all the city's points, `local_walkability` of every
cell by at most 2.7e-4 index points (7.4e-2 in the cells holding a floor origin). (2) Seven sample points whose access
score is on the 500 m threshold differ from legacy's (S1.5 to S2.1): one cell's daily living score. (3) pandas' `groupby`
mean is a Kahan sum in the physical row order of legacy's table, which cannot be derived (it differs from the point id's
order); ghsci's is the correctly rounded `fsum`, independent of order. They differ in the last bit in up to 9 cells
(2.7e-16 relative). Replaying legacy's mean with Kahan in its physical order reproduces its cells bit for bit (3,066 to 3,068 of
3,068), which is how this was established; the z-score sum of `sp_walkability_index` likewise is numpy's pairwise sum in
that order (26,743 of 26,743 bit for bit), and ghsci's own replay of it over its own components agrees to 1.8e-15.

No plan decision is involved: this is the geometry the cells were already meant to have.

**Why.** The neighbourhood densities of 55 sample points differed from legacy's, and so did 19 cells' means and the
walkability index built on them: two of 11,979 nodes sat within a millimetre of a cell edge, and each moves the density of
every node within 1,000 m of it (17 nodes); one sample point 1.75 mm inside its cell was given the next, which moved two
cells' counts and means.

**The alternative.** Keep the footprints. They are the cells as stored and need no extra attribute; a millimetre of
round trip is far below any data's accuracy, and the neighbour a point was given is as good an estimate as the cell it
fell in. For the parity version the question is what legacy does.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s3_3_gate.sh`, report `log/S3.3/pr20`), against legacy's tables:
- legacy's node-level densities are reproduced from its own tables (a scipy Dijkstra of 1,000 m, the distinct cells in
  nearest-first order, their mean) for all 11,979 nodes; on ghsci's network and cells, with legacy's cell values, 17
  nodes differed from legacy's table and all 17 trace to 2 nodes in the neighbouring cell (0.7 mm from an edge);
- `sp_local_nh_avg_pop_density` and `sp_local_nh_avg_intersection_density` are legacy's bit for bit in all 26,739 sample
  points both sides have (26,702 and 26,684 before);
- every cell without one of the floor origins has legacy's two neighbourhood-density means within 2.7e-16 relative
  (3,051 and 3,054 of 3,060 bit for bit), `grid_sample_point_count` differs in 7 cells, all holding a floor origin (9
  before), and `local_daily_living` differs in one cell, the one with the point at the 500 m threshold;
- 11 indicators move against the run before, all density family, grid or regional; no sample-point score, population,
  area or network indicator moves. `legacy_v0` and `v1` store the same results as before, byte for byte;
- 19 of 19 mutants caught.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. Reproducing the floor
origins needs legacy's GEOS overlay and PROJ build; the physical row order of its tables cannot be reproduced at all.

## The grid cell's own area, population and intersections are indicators

**What we do.** Under every methodology, four indicators at the grid-cell grain carry what legacy's population grid keeps
on each cell (`_04_create_population_grid`): `grid_area_sqkm` (`area_sqkm`), `grid_population` (`pop_est`),
`grid_intersection_count` (`intersection_count`) and `grid_intersections_per_sqkm` (`intersections_per_sqkm`). Each
joins the metric family of its city figure (`region_area_sqkm`, `region_population`, `intersection_count`,
`intersections_per_sqkm`), the way `grid_sample_point_count` joins `urban_sample_point_count`, so the picker shows one
metric with a map grid and a whole-city figure and needs no new editorial copy.
- the area is the one the grid loader stamped on the cell (planar in the grid's CRS under `legacy_v4_16`, S3.5; geodesic
  otherwise) and the population is the cell's `population_total`;
- the intersection count is the number of consolidated intersection points the cell contains (`ST_Contains`, so a point
  on a shared edge is in neither cell; `0` for a cell with none, as legacy's `LEFT JOIN` gives); the density is that
  count over the cell's area. The points, the tolerance, the candidate rule and the cell polygons (the exact lattice box
  under `legacy_v4_16`, S3.3) are the neighbourhood densities': one function (`cell_intersection_counts`) counts for
  both, and the points are memoised for the run, so the intersections are not consolidated twice;
- the sums (`aggregation_method="sum"`) give a zoomed-out block its total; the density is the mean of the block's
  equal-area cells, as `population_per_sqkm`'s is.

No plan decision is involved. The cost is four results per cell (about 16,000 rows in Las Palmas) and one pass over the
cells and the intersection points; a project that does not want them lists the slugs in `indicators.disabled`.

**Why.** Legacy's summary table has these four columns, so the parity check of the grid compares them, and the step that
gives each of legacy's per-cell figures an indicator is the last before the regional figures built on them (S4).

**The alternative.** Leave them as inputs only: the area is on the cell and the population is an observation, and
`grid_intersection_count` is what `local_nh_intersection_density` already averages. That stores nothing new, at the price
of figures the portal cannot map or export and a parity check that has to recompute them.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s3_6_gate.sh`, report `log/S3.6/pr21`), against legacy's tables:
- on the 3,068 cells of `indicators_100m_2025` all four have a row and equal legacy's value: the area, the density and
  the count bit for bit, the population as the same whole number;
- on all 3,971 cells ghsci holds a row for, against legacy's whole population grid (`population_100m_2025`, 10,831
  cells): the same, 3,971 of 3,971 in each of the four (993 of the 3,068 summary cells hold no intersection, and 0);
- the four are the only new indicators, no existing indicator moves against the run before; `legacy_v0` and `v1` store the
  same results as before plus the four, all equal within 1e-12;
- 18 of 18 mutants caught.

**What would change our mind.** If projects that never map these cells find the extra results costly, the pair that needs
the network can be left to the regional figures; the area and the population are the cell's own and cost nothing.

## The city also has the plain mean of its map squares

**What we do.** Under every methodology, four region-grain indicators are the plain mean of a grid indicator over the grid
cells that have a value, each cell counted once: `mean_nh_pop_density` (of `local_nh_population_density`),
`mean_nh_intersection_density` (`local_nh_intersection_density`), `mean_daily_living` (`local_daily_living`) and
`mean_walkability` (`local_walkability`). Legacy's city table holds them beside the population-weighted `pop_*` figures
(`extra_unweighted_vars`, `gdf_grid[[...]].mean()`, pandas skipping NaN), under the grid's own names.
- they are rollups of the same table as the weighted ones (`Rollup.weighting="none"`): a plain grouped `mean` of the grid
  slug at the region, so the baseline is the SQL pushdown (`math.fsum(values) / count`, the same on both engines) and a
  scenario takes the Python path, with no weight or multiplier input. The cells are the ones the grid indicator has a row
  for, which are the analysed cells (S3.1);
- the names are decision D10: `mean_` where the weighted figure has `pop_`, because ghsci slugs are unique across grains and
  legacy's reuse of the grid names at city level cannot be followed;
- a plain mean is a different quantity from the weighted one, so each is a metric family of its own (`metric_family` is its
  slug; a rollup's own tag now wins over its root's) and the portal lists it as "… simple average", with its own wording of
  how it was formed ("Averaged across the map squares of the city, each counted once however many people live in it"),
  not as a second city figure of the weighted metric.

D10 was applied per the plan's recommendation on your "proceed with S4.2"; the veto is open until the merge.

**Why.** Legacy's city table has the columns, and a parity check of the city compares them. They answer a different
question from the weighted figure: a city of mostly empty squares has a low plain mean of a population density, while the
weighted figure says what the people who live there experience.

**The alternative.** Leave them out and treat the weighted figure as the city's. That is the better summary for people, and
the simple average is easy to misread next to it; the picker now shows two walkability rows. They are in legacy's output
and cost almost nothing, so they are computed, and the wording says which is which. If two rows are too many in the
portal, the unweighted ones can be hidden from the picker without changing what is computed.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s4_2_gate.sh`, report `log/S4.2/pr22`), against `indicators_region`:
- the four means are over legacy's 3,068 cells; each stored value is `math.fsum(cell values) / count` bit for bit; pandas'
  `mean()` over legacy's own cell values is legacy's city value bit for bit in all four, and over ghsci's cell values it is
  ghsci's within 2.2e-16 (the last bit of `mean_daily_living`, where pandas sums pairwise in the table's row order);
- against legacy's city values: `mean_nh_pop_density` 12,939.07 (legacy 12,939.26, 1.45e-5 relative), `mean_nh_intersection_density`
  180.2711 (180.2713, 8.5e-7), `mean_daily_living` 1.85351 (1.85353, 1.2e-5), `mean_walkability` -0.67770 (-0.67758, 1.8e-4).
  The differences are the cell values: 17, 14 and 1 cells differ in the first three (the nine open-space-edge origins of S1.8
  and the sample point on the 500 m threshold) and every cell's walkability differs by at most 2.7e-4 through the mean and
  spread of all the city's points; nothing in the mean itself;
- the four are the only new indicators and no existing indicator moves against the run before; `legacy_v0` and `v1` store the
  same results as before plus the four, all equal within 1e-12;
- 15 of 15 mutants caught.

Parity with legacy has one stated exception (ADR 0021, decision 6): a value outside a
declared bound by at most 1e-9 × max(1, |bound|) is stored at the bound (`snap_to_bounds`,
through `bounds_gate`), under `legacy_v4_16` too. Every other figure above is bit for bit.

**What would change our mind.** Reproducing the floor origins needs legacy's GEOS overlay and PROJ build. If the two rows
of one metric confuse readers in the portal, hide the unweighted ones from the picker.

## The study region's area is the planar one, in the metric CRS

**What we do.** The methodology field `region_area` is `"geodesic"` in `legacy_v0` and `v1` and `"planar"` in
`legacy_v4_16`. Legacy (`_04`) takes `area_sqkm = ST_Area(u.geom) / 10^6` of the study region in the project CRS and
divides by it for the city's `Population per sqkm` (an integer column) and `Intersections per sqkm`. ghsci measured the
stored polygon on the WGS84 ellipsoid (`region_area_sqkm`, `pop_per_sqkm`, `intersections_per_sqkm`).
- the region loader takes a new parameter `planar_area` (set by the resolver only under a methodology that asks, so other
  projects' parameters, fingerprint and ingestion key do not change) and stamps the analysis region (not the buffered one)
  with `planar_area_km2` and `planar_area_crs`: the area of the stored polygon projected into `buffer_crs`, which is the
  project's `metric_crs` (an auto-picked UTM zone when there is none), the same CRS the buffer is drawn in. The resolver
  now sends `buffer_crs` under this methodology with or without a buffer;
- the three region kernels read the stamp under `region_area = "planar"`; a region stored before the methodology asked has
  none and is measured on the ellipsoid, and the lineage (`method`, `area_crs`) says which it was. The cell's area
  (`cell_area`, S3.5) is the same rule at the grid grain.

What stays between ghsci and legacy, and why. The area is not legacy's to the last bit: the stored EPSG:4326 region is a
round trip of legacy's EPSG:5635 polygon, and 5635 -> 4326 -> 5635 does not return its own coordinates. The REGCAN95
pipeline moves each vertex by up to 1.3 mm, and PostGIS 3.5.2 (PROJ 7.2.1) does the same to legacy's own polygon, with the
same +1.880e-08 km² (5.05e-10 of 37.21 km²). Legacy built its polygon in the metric CRS (the boundary clipped by the
urban region); a region a user supplies in EPSG:4326 and legacy transforms once would not have this gap, and a region
supplied in the metric CRS itself is the case where reading the source geometry would reach legacy's figure. The intersection
count the density divides is S4.4's.

No plan decision beyond D15 is involved. D15 was applied per the plan's recommendation on your "proceed with S4.3"; the
veto stays open until merge.

**Why.** `region_area_sqkm` read 6.07e-7 away from legacy's `Area (sqkm)` and every density built on it with it; an
integer density hides that, but `intersections_per_sqkm`, `region_population / area` and anything a user computes from the
area do not. In a UTM zone, where the scale is not 1, the gap would be a tenth of a per cent.

**The alternative.** Keep the ellipsoidal area. It is the true area of the region and does not depend on the CRS the
user picked; for a UTM project, legacy's number is the one that is wrong. A reviewed method (`v1`) keeps it; the parity
version says what legacy says.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s4_3_gate.sh`, report `log/S4.3/pr23`), against `indicators_region`:
- `region_area_sqkm` is the stamped area in EPSG:5635 and is the pyproj area of the stored polygon bit for bit; it is
  37.21063115066331 against legacy's 37.210631131866144, 5.05e-10 relative (6.07e-7 before);
- `pop_per_sqkm` is legacy's 10,192 (as before); `intersections_per_sqkm` is its own count over the planar area, bit for
  bit; with legacy's count (4,415, S4.4) over ghsci's area it is 118.64888779 against legacy's 118.64888785, the same
  5.05e-10;
- the area and `intersections_per_sqkm` are the only indicators that move; `legacy_v0` and `v1` store the same results as
  before, byte for byte;
- 17 of 17 mutants caught.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. A user who sets a UTM
`metric_crs` and wants true densities would argue for the ellipsoidal area as the default of a reviewed method.

## The city's intersection count is the sum of the counts of the cells that touch it

**What we do.** The methodology field `region_intersections` is `"inside"` in `legacy_v0` and `v1` and
`"touching_cells"` in `legacy_v4_16`. Legacy (`_04`) gives every cell of its population grid `intersection_count` =
the intersections its polygon `st_contains`, and the study region `SUM(p.intersection_count)` over the cells with
`ST_Intersects(u.geom, p.geom)`, whole, and `intersections_per_sqkm = intersection_count / area_sqkm`. ghsci counted the
consolidated intersection points inside the region's polygon.
- under `touching_cells`, `intersection_count` and `intersections_per_sqkm` count the points inside each grid cell that has
  a containment edge to the unbuffered region (the same set the city's population uses), whole: the function that counts
  a grid cell's intersections (`cell_intersection_counts`, `st_contains`, so a point on an edge two cells share is in
  neither) over the cell polygons the density path uses (the exact lattice box under `cell_bounds`, S3.3). A boundary
  cell brings the intersections in its outside part too, and a cell with a sliver inside counts, which the grid
  indicators leave out (`grid_cell_min_inside`, S3.1): the sum is over the containment set, not over the analysed cells;
- the two indicators read the grid cells and the containment set as inputs, under every methodology (the kernel uses
  them only under `touching_cells`), so their results are recomputed once after the deploy;
- the lineage records the rule (`intersections: cells_touching_region`, `cells`).

D3 (copy legacy's quirks) was applied per the plan's recommendation on your "proceed with S4.4"; the veto stays open until
merge.

**Why.** The count read 4,343 against legacy's 4,415, and the density 1.6 % below its 118.649, because the cells that touch
the study area hold 72 more intersections than the area itself (the parts of boundary cells outside it). Counting those is a convention, not a measurement of the
city, and legacy applies it to the city's figure.

**The alternative.** Keep the polygon count. It is the number of intersections in the city, the quantity the figure claims
to be; for the parity version the question is what legacy reports. The reviewed method (`v1`) keeps it.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s4_4_gate.sh`, report `log/S4.4/pr24`), against `indicators_region` and `population_100m_2025`:
- `intersection_count` is legacy's 4,415 (4,343 before); the 4,142 cells ghsci counts in are legacy's `ST_Intersects`
  cells exactly (symmetric difference 0), and legacy's own per-cell counts summed over them are 4,415;
- `intersections_per_sqkm` is its count over the planar area of S4.3 bit for bit, 118.64888779 against legacy's
  118.64888785: 5.05e-10, which is the area (the stored region is a 4326 round trip of legacy's polygon);
- the count and the density are the only indicators that move; `legacy_v0` and `v1` store the same results as before;
- 14 of 14 mutants caught (one more was an equivalent guard, removed).

**What would change our mind.** Dropping legacy parity would remove the reason for the rule.

## The city's sample-point count is the sum of the counts of the cells the analysis keeps

**What we do.** The methodology field `region_sample_points` is `"inside"` in `legacy_v0` and `v1` and `"analysed_cells"`
in `legacy_v4_16`. Legacy (`_12_aggregation`) joins each sample point to its grid cell, keeps the cells of the grid summary
(a tenth of their planar area inside the region, S3.1, and at least one sample point) and sets the city's
`urban_sample_point_count` to the sum of the cells' counts. ghsci counted the sample points inside the region's polygon.
- under `analysed_cells`, `urban_sample_point_count` is the sum of `grid_sample_point_count`, which has a row for exactly the
  cells the analysis keeps (empty cells emit 0), so a sample point in a cell with less than a tenth inside is not counted;
- the indicator therefore reads the grid count as an optional input (`required=False`, `projection="values"`) under every
  methodology, which makes it a chained metric (`computation_kind="composite"`, was `"direct"`) that waits for the grid
  count; a project that disabled `grid_sample_point_count`, or has no cell, is counted by the polygon and the lineage says
  so (`clip`: `analysed_grid_cells`, with `cells`, or `unbuffered_analysis_region`).

D3 was applied per the plan's recommendation on your "proceed with S4.5"; the veto stays open until merge.

**Why.** The figure read 26,744 against legacy's 26,721 because 22 sample points sit in cells with under a tenth inside the
region (legacy's region holds 26,743), and ghsci's own floor origins add one. A city figure that is a sum of its grid is
also consistent with the map a reader sees.

**The alternative.** Keep the polygon count: the number of sample points in the city, whatever grid is drawn over it. For the
parity version the question is what legacy reports.

**Evidence.** Las Palmas 2025 under `legacy_v4_16`, the whole workflow through the resolver as shipped
(`harness/s4_5_gate.sh`, report `log/S4.5/pr25`), against `indicators_region` and `indicators_100m_2025`:
- `urban_sample_point_count` is 26,722 against legacy's 26,721 (26,744 before); it is the sum of the 3,971 cells' counts, and
  the cells with a point are legacy's 3,068; legacy's own per-cell counts sum to its 26,721;
- the per-cell counts differ from legacy's in 7 cells, the ones holding an open-space-edge origin of S1.8 (S3.3), whose net
  is the whole difference of one;
- the count is the only indicator that moves; `legacy_v0` and `v1` store the same results as before;
- 11 of 11 mutants caught.

**What would change our mind.** Dropping legacy parity would remove the reason for the rule. Reproducing the floor origins
needs legacy's GEOS overlay and PROJ build.

## A frequency-based trip counts every departure under the gtfs-kit headway model

**What we do.** Under `legacy_v0` and `v1` (`gtfs_headway_model = "gtfs_kit"`), the GTFS loader expands every
`frequencies.txt` entry into one trip per departure (`gtfs_kit.Feed.expand_frequencies`) before counting departures and
measuring headways. A template trip running every 10 minutes from 07:00 to 08:00 is six departures at each of its stops.
`legacy_v4_16` is unchanged, and so is the `legacy_corrected` counter: legacy's own rule, the weighted average of
`headway_secs` in place of the count, stays in `_gtfs_legacy_headway`.

The same change makes the loader refuse an empty layer: when no feed has a stop in the study area served in the chosen
hours on the chosen days, the run fails with `gtfs_no_stops_in_area` and sends the user to the public transport settings,
instead of reporting no frequent service anywhere.

**Why.** The GTFS reference defines a `frequencies.txt` trip as a template that runs at every headway in its window.
gtfs-kit's `compute_stop_stats` reads `stop_times` only, so it saw the template once: each stop of a frequency-based
route had one departure and no headway, and dropped out of frequent service. Metro and BRT feeds describe their service
this way. An empty layer is never a measurement: it means the days, the hours or the feed were wrong for the area.

**The alternative.** Keep the gtfs-kit default and count stop times as published. It is what the library does, but it
misreads a valid feed; legacy itself does not count it that way.

**Evidence.** `tests/unit/test_gtfs_area_slim.py::test_a_frequency_based_trip_counts_every_departure_under_gtfs_kit`:
one template trip every 10 minutes, 07:00-08:00, gives 6 departures and a 10-minute headway (it gave 1 and none). The
Las Palmas feed has no `frequencies.txt`, so the Las Palmas results under every methodology are the same as before.

**What would change our mind.** gtfs-kit counting frequencies itself, which would make the expansion redundant.

## A project that states no transit days is measured in a full week picked from its timetables

**What we do.** When no GTFS entry of a project states its days, the resolver sends `auto_days_year` (the project's
target year), and the GTFS loader picks the days once the feeds are local files (`_gtfs_days.py`):
- the Monday-start week nearest the middle of legacy's seasonal window: 5 May in the northern hemisphere and 6 November in
  the southern, decided by the study area's centre;
- every analysed day of that week (Monday to Friday, or the Saturday or Sunday a window names) runs in every feed;
- none of those days is reduced: a date is reduced when it has fewer than 0.8 of the usual trips of its weekday in that
  feed, which leaves out holidays and dates an operator cut. Usual is the 0.9 quantile of that weekday's served dates
  (see the decision below);
- of two weeks as near, the one whose analysed days come nearer the anchor wins, then the earlier.

The headway is averaged over the analysed days of that week (`date_range`, end-exclusive). When the feeds share no such
week, each feed is measured in its own week. A feed with no full week gets its nearest analysed day, and a feed that runs
on none is left out. Days a project states are used as stated, now also when they differ between feeds.

**Why.** Legacy GHSCI (`_10_gtfs_analysis.py`) takes `start_date_mmdd` and `end_date_mmdd` from each feed's region
configuration and has no default. Its documentation (`gtfs_analysis_readme.md`, `docs/6.-Data.md`) recommends late
spring outside school holidays: 5 April to 5 June north, 8 October to 5 December south.

ghsci refused a project without a date, and the settings page then defaulted to today. On a weekend that found no
service, and on a weekday it found whatever that day happened to run.

A week averages day-to-day noise. A single day does not, and the averaged week is legacy's own reduction (Monday to
Friday over its dates). The middle of legacy's window keeps the pick in the season legacy measures whenever the
timetables cover it.

**The alternative.** Two other rules are defensible:
- Use the whole of legacy's window when the feeds cover it. That is closer to legacy, but most published feeds cover a few
  weeks around their release date, so the window would rarely be inside them.
- Use the latest full week before today. That is simple, but it moves with the day the run happens to start.

**Evidence.**
- Las Palmas (bundled feed, target year 2023): the pick is 1–5 May 2023, a week inside legacy's window. The parity
  project states its dates, so its parameters and results are unchanged.
- Milan, the live Mobility Database feeds on 13 Oct 2026:
  - ATM's (`mdb-2666`) runs about 25,000 weekday trips from 14 September to 2 October and about 9,000 after.
  - Trenord's (`mdb-855`) runs about 2,900 weekday trips throughout.
  - The pick is 14–18 September, the first week both run in full. The week of 12 October, which the design mockups
    showed, would have measured ATM at a third of its service.

`tests/unit/test_gtfs_days.py` covers the rest: holidays, ties, Saturday windows, feeds sharing no week, and a profile
weighted by trips.

**What would change our mind.** Two findings would:
- Feeds routinely covering legacy's whole window, which would make the window itself the better default.
- A reviewed source of school holidays per country, which would let the pick avoid them directly instead of through
  the trip counts.

## A weekday's usual service is judged from the days that run, near the study year

**What we do.** The day pick's reduced-day test (`_full_days` in `_gtfs_days.py`) compares each date with the usual
trips of its weekday. Usual is the 0.9 quantile of that weekday's trip counts on the dates that have service. Days without
service are not counted, and a profile counts only the dates within two years of the pick's anchor clamped into the
feed's dates (as OpenTripPlanner bounds the service it loads).

**Why.** The rule it replaces took the median over the feed's whole span, counting days without service as 0. Whatever
level covered most of the span became usual, and two common shapes made reduced weeks count as full (review of
2026-10-15, item 3, reproduced on synthetic feeds):
- a small service with a placeholder end date: a 2-trip service to `20991231` beside a 100-trip timetable to March 2027
  made 2 trips usual, and a study of 2027 was measured in a 2-trip May week;
- a cut-back timetable longer than the full one: a Milan-shaped feed (25,000 weekday trips for five weeks, 9,000 for six
  months) made the cut-back usual, and a study of 2027 was measured in its last 9,000-trip week.

Leaving out days without service, and the years far from the study, keeps a placeholder from setting usual; a high
quantile of served days takes the full timetable as usual even when it is the shorter stretch.

**The alternative.** The median of served days only (no zeros) fixes the placeholder but not the cut-back timetable. A
fixed reference (the busiest week) would let one special event set usual.

**Evidence.** `tests/unit/test_gtfs_days.py`: the three cases of the review (placeholder service, a holiday beside it,
the cut-back timetable) and every earlier case (Las Palmas, week of 1 May 2023; Milan, 14–18 September 2026; holidays,
ties, Saturday windows, feeds sharing no week).

**What would change our mind.** A feed whose busiest tenth of a weekday's dates is special service (a long festival
season) would make ordinary days read as reduced; a reviewed per-country list of special periods would then be the better
reference. The rule changes only days ghsci picks; days a project states are used as stated.

## A stop's service coverage is taken over the dates its timetable describes

**What we do.** A requested analysis date outside a feed's declared calendar span (before its first `calendar.txt`
`start_date` or `calendar_dates.txt` date, or after its last) is left out of that feed's analysis: the headways, the
in-window trip count and the `service_coverage` share are taken over the requested dates inside the span. The number left
out is still stored on each stop as `dates_outside_feed_span` and logged. A feed with no requested date inside its span
gives no stops, as before. This holds for every headway model.

**Why.** The loader already called such dates "absence of data, not absence of service", yet counted them as days without
service in the share. A feed ending on a Wednesday, asked about Monday to Friday, gave a stop served in the window every day
it describes a coverage of 0.6, and the `v1` gate (0.8) dropped it as intermittent (review of 2026-10-15, item 6, reproduced
on a synthetic feed). The MobilityData validator treats a feed whose calendar ends before the analysis as a feed problem
(`service_window_outside_feed_period`), not as a service pattern. Headways and trip counts do not change: no service runs
on a date outside the span, so those dates had no rows.

**The alternative.** Keep the requested dates as the denominator, as before. It reads a feed's publication window as
reduced service, and it fails exactly the projects whose timetable expires during the analysed week.

**What would change our mind.** Feeds that declare a short calendar but are known to run beyond it (a rolling 7-day
export), where a date past the span is likely service the export left out; then the right answer is a fresher copy, which
the Settings page offers.

*Revisited 2026-10-25.* Under `v1` the span is the whole timetable's, read before the `route_types` and `agency_ids`
filters: a mode whose own calendar ends midweek, in a timetable that runs all week, is not running on the days after,
which is absence of service (see "Under v1, a stop's service coverage is that of the service its headway reports"
below). `legacy_v0` and `legacy_v4_16` keep the span of the routes the filters keep.

## Under v1, a stop a trip passes with blank times is given interpolated ones

**What we do.** Under `v1`, a project whose first GTFS feed does not set `interpolate_stop_times` has it set: blank
`arrival_time` / `departure_time` values are filled linearly between the trip's timed stops before the headways are
counted (`gtfs_interpolate_stop_times` in the methodology). A value the project sets is used as set. `legacy_v0` and
`legacy_v4_16` send nothing, so their stops and ingestion keys are as they were; in every methodology the stops left
without a time are counted in a warning and in the timetable's full check (`untimed_stops_in_area`).

**Why.** The GTFS Reference requires times only at a trip's first and last stop and at timepoints; between them they may
be blank, and consumers are expected to interpolate (it asks producers who can to give interpolated times with
`timepoint=0`). gtfs-kit, ArcGIS ("Interpolate blank stop times") and gtfslib interpolate. Without it, the loader's
in-window count reads departures, so a stop every trip passes untimed had none and vanished from the layer without a word
(review of 2026-10-15, item 5, reproduced on a synthetic feed: the middle stop of a three-stop line, every 10 minutes,
dropped). Linear interpolation is what those tools do and is enough for a headway: the gaps between departures at a stop
come from the gaps between trips, which the interpolation keeps.

**The alternative.** Keep the stops out and say so (what `legacy_v0` and `legacy_v4_16` do now). It is legacy's rule, so
the legacy versions keep it for parity. Interpolating by `shape_dist_traveled` is what a router needs for arrival times; a
headway does not.

**What would change our mind.** A feed whose untimed stops are not passed at all (a stop listed but skipped, which GTFS
writes with `pickup_type` and `drop_off_type` 1, not with blank times); the interpolated departures would then be
services that do not exist there.

## Under v1, an extended route type counts as its base mode

**What we do.** Under `v1`, a project's `route_types` filter reads a route of an extended type (100-1700, Google's
extended route types, the HVT table) as its base mode: 100 rail, 200 and 700 bus, 400 metro, 800 trolleybus, 900 tram,
1000 and 1200 ferry, 1300 aerial lift, 1400 funicular (`gtfs_vocab.base_route_type`, the table the Settings page already
shows modes by). Air, taxi and miscellaneous services have no base mode and are left out by a filter. Without a filter
every route counts, as before. `legacy_v0` and `legacy_v4_16` read the codes as they are; legacy's ten modes still leave
the extended types out, and the loader now says how many routes that is.

**Why.** Swiss and German feeds (Zurich's national SKI feed, DELFI) write most routes with extended types. `route_types`
names only the ten standard codes, so a `v1` project that measured its buses (`[3]`) on such a feed lost every 700 route,
and the empty-layer error blamed the days (review of 2026-10-15, item e, reproduced on a synthetic feed). Google Maps
supports most of the extended table, and OpenTripPlanner maps its transit modes from the codes by range in the same way.

**The alternative.** Let `route_types` take the extended codes themselves. It would make a project list every code an
operator might use for a bus (700-716, 200-209) to keep its buses, which no one does correctly.

**What would change our mind.** An extended code whose base mode is wrong for accessibility (a 1700 service that is in
fact a bus), which would argue for reading the route's own mode rather than its code.

*Revisited 2026-10-26.* The table missed three hundreds of Google's list and read one code wrong: suburban railway (300),
metro (500) and underground (600) had no base mode, so a `v1` filter left their routes out whatever it named, and the
monorail (405), among the urban railway services (400s), read as metro. Now 300 is rail, 500 and 600 are metro, and 405
is the monorail (12), as OpenTripPlanner maps them (it reads 300 as rail, 500-699 as subway and 405 as monorail; it also
reads 400, 403 and 404 as rail, where this table keeps every other 400s code as metro, unchanged). Results move only under
`v1`, with a `route_types` filter, on a feed with routes of those types: a filter naming rail (2) now keeps the 300 routes;
one naming metro (1) keeps the 500 and 600 routes and no longer the 405 ones, which a filter naming the monorail (12)
keeps. `legacy_v0` and `legacy_v4_16` read the codes as they are and never consult the table, nor does a project with no
filter. The bundled Las Palmas feed has no extended route type, so none of its results moves. The Settings page names the
modes by the same table (300 rail, 500 and 600 metro, 405 as the monorail, which it shows as rail).

## The figures to cite come from legacy's own Las Palmas inputs, pinned

**What we do.** A second built-in example, "Las Palmas 2025 — reference run (legacy 4.16 inputs)"
(`las_palmas_2025_reference_template`, codename `las-palmas-2025-reference`), carries the inputs of legacy GHSCI 4.16's own
worked example, `ES_Las_Palmas_2025.yml` at global-indicators 08f9614e, the run the Las Palmas 2025 evidence in this file
was measured against:
- target year 2025, EPSG:5635, the 1,600 m study buffer, `legacy_v4_16` on legacy's 100 m grid;
- the map: legacy's OpenStreetMap.fr extract of 2026-07-28 (`las_palmas-260728.osm.pbf`, ODbL 1.0);
- the population: legacy's clip of GHS-POP E2025 R2023A, tile R6_C17 (CC BY 4.0);
- the timetable: legacy's 2025 Guaguas feed, weekdays 2025-04-05 to 2025-06-05 (end exclusive), 07:00-19:00. The feed
  carries no licence statement; legacy describes it as published for public reuse, with credit to Guaguas;
- the region: the municipality intersected with the GHS-UCDB R2024A urban centre, 37.2106 km². Legacy builds it at run
  time and ships no copy, so ghsci derives it from legacy's two files as legacy's `_01_create_study_region.py` does
  (`scripts/build_las_palmas_2025_region.py`).

Every file is bundled in the package and named in the config with its SHA-256 (`package://ghsci.loaders.data/<name>@sha256:<digest>`);
resolving the locator refuses a file with other bytes. Nothing is downloaded, so every instance runs the same inputs. The
first Las Palmas example is unchanged: it fetches the latest map, so its figures move when the map is refreshed, and its
description now says so.

**Why.** A beta tester asked to cite a Las Palmas figure was citing the first example, whose number depended on the day
its instance first fetched OpenStreetMap, mixed a 2026 map with 2023 timetables, and was not the run the parity checks
were made on. The 2023 map bundled for tests cannot replace that example's download: the network loader refuses it for
that region (its bounds stop about 47 m short of the area OSMnx's guard asks for, and 1,743 street nodes are missing,
because legacy's 2023 clip did not keep whole streets). Legacy's 2026 clip is refused for that 62.99 km² region as well
(671 missing nodes) but holds for legacy's own 37.21 km² region with every street whole, which is one reason the
reference run is a separate example with legacy's region rather than new inputs for the first one.

**The alternative.** Keep one example on live data and let a tester record the extract its instance used. The map would
stay current, but no two instances would agree, and none would be the parity-checked run. Or bundle a whole extract, as
the parity runs read (the Canary Islands extract legacy cut its clip from is 59 MB); the clip legacy distributes is 4 MB
and is legacy's own input for destinations and open space.

**Evidence.**
- the SHA-256 of every file copied from legacy is legacy's at 08f9614e (`tests/unit/config/test_reference_example.py`);
- the network loader's own extraction (coverage, every street whole, type-then-id order) passes on the region this
  example asks for, with 25 to 50 m to spare on the tightest side, and is refused on the other example's region;
- the region's planar area in EPSG:5635 is 37.2106 km². Legacy's density is its 379,235 people over this area, a whole
  number, and its 10,192 people per km² put the area between 37.2072 and 37.2109 km².

Two differences from legacy remain, and the nightly certification will say what they move: legacy built its street
network from Overpass as of 2026-07-28T00:00Z, and this example builds it from the extract, replicated at 20:21Z that
day; and the parity runs read a whole extract where this example reads legacy's clip, which differs only at the rim
(five elements, "Areas of open space are made from OSM the way legacy's import presents it"). The headline figures
(379,235 people; legacy's 837 stop headways, 817 of them inside the buffered region) need a full apply and are left to
that certification.

**What would change our mind.** A certification run whose figures differ from legacy's reference outputs because of the
clip or the derived region; then the example should carry the whole extract or legacy's own region polygon.

## Under v1, a stop's service coverage is that of the service its headway reports

**What we do.** Under `v1` (`gtfs_coverage_model = "reported_service"`), the GTFS loader measures a stop's
`service_coverage`, the share of the analysed days with a departure in the window that the `v1` gate (0.8) reads, on the
service the stop's headway reports:
- in the direction whose headway is reported: the lowest of the directions' mean headways; of two as low, the better
  covered. With the directions pooled (a feed that leaves `direction_id` blank on a trip, or `legacy_no_direction_split`),
  the two together, as before;
- over the analysed days inside the whole timetable's calendar span, read before the `route_types` and `agency_ids`
  filters (the dated note on "A stop's service coverage is taken over the dates its timetable describes");
- not on a single analysed day. One day measured (a stated date, a week of which the timetable describes one day, or the
  nearest day the day pick gives a timetable with no full week) stores no coverage (`service_coverage` null,
  `coverage_unmeasured` true), and the gate counts the stop as not frequent. The loader logs it, and the stop's card on
  the map says "Not counted: measured on one day".

Each stop also stores `coverage_basis_days`, the number of days its share is taken over, and `dates_outside_feed_span`
counts the days outside the timetable's span. The headway, `headway_p85`, the in-window trip count and the stops emitted do
not change. `legacy_v0` and `legacy_v4_16` send nothing, so their stops, parameters and ingestion keys are as they were. The
legacy counters (`headway_model` `legacy` and `legacy_corrected`) keep their own share, and the loader refuses
`reported_service` with them.

**Why.** The gate counts a stop frequent when its headway is within the cutoff and that service runs on 80 % of the days
measured. Three readings of the share measured something else. Each is reproduced on a synthetic feed in
`tests/unit/test_gtfs_coverage_basis.py`, through the parameters the resolver gives a `v1` project and `v1`'s own
predicate:
- The headway is the lowest direction's (Conveyal R5 and OpenTripPlanner do the same, and so does legacy), and the days
  were counted in either direction. A stop served one way every 10 minutes on Mondays only, and the other way hourly every
  weekday, had a headway of 10 minutes and a coverage of 1.0, so `v1` counted it frequent within 20 minutes. The 10-minute
  service runs on one day of five: 0.2.
- On one analysed day every stop with service that day had a share of 1.0, so the gate passed every stop its headway
  passed. One day says nothing of the regularity the gate is there to check.
- The span decides which requested days are absence of data rather than of service. It was read after the filters, from
  the calendars of the kept routes alone. A tram line whose calendar ends on a Wednesday, in a timetable whose buses run all
  week, measured for its trams from Monday to Friday, read Thursday and Friday as absence of data and the stop as covered
  (1.0). The timetable describes those days, and the trams do not run on them: 0.6.

**The alternative.**
- Gate each direction on its own: a stop is frequent when some direction is within the cutoff on 80 % of the days. It is
  exact where the lowest direction is intermittent and another is frequent every day, which the rule above counts as not
  frequent. It needs a headway and a coverage per direction on each stop, which the stop record does not carry. On Las
  Palmas the two readings give the same stops (448 within 20 minutes and 661 within 30, over the example's days).
- Keep a share of 1.0 on one day, as `legacy_v0` does. It is the reason a day measured passed every stop.
- Ask for more than two days. Not done: at 80 %, two days already need both.

**Evidence.**
- `tests/unit/test_gtfs_coverage_basis.py`: the three reproductions, and the week of which the timetable describes one day,
  fail `v1`'s gate on the code before this change and pass after it. Under `legacy_v0` and `legacy_v4_16` the same stops are
  stored as before, with no new attribute, and stay frequent.
- Las Palmas, the bundled 2023 feed: the GTFS parameters the resolver shapes for each methodology, the stops the loader
  stores and each methodology's two frequent-service predicates. The days are the bundled example's (43 weekdays from 5
  April to 5 June 2023, 07:00–19:00), the same with no window (the AM peak), its Saturdays (9), one date (19 April), a bus
  filter, and the directions pooled; the areas are the study region (742 stops) and a box holding every stop (788).
  - `legacy_v0` and `legacy_v4_16`: 24 configurations, every stop's attributes and both predicates identical. The loader's
    own records under each headway model (66 configurations, 33,162 records) are identical too.
  - `v1` over a range: no stop's coverage moves, so neither predicate does. Every stop's coverage is 1.0 before and after:
    Las Palmas runs the same timetable on every weekday it measures, and in every stop's lowest direction. Each stop gains
    `coverage_basis_days` (43, or 9 on Saturdays).
  - `v1` on one date: every stop's coverage goes from 1.0 to unmeasured. The stops counted frequent go from 448 to none
    within 20 minutes, and from 661 to none within 30 (676 on the box).

**What would change our mind.** A reviewed method that gates each direction on its own headway and coverage, which would
replace the rule. Or projects that can only be measured on one day (a timetable published for a single day), where a single
day's service would have to stand for the week.

## A time's hours are read in one form, with no leading zero beyond two digits

**What we do.** The GTFS loader keeps a time's hours with two digits at least and no leading zero beyond them, in the
project's window (`TimeOfDayWindow`: `7:00:00` as `07:00:00`, as before, and now `010:00:00` as `10:00:00`) and in the stop
times the area cut keeps (`010:00:00` as `10:00:00`, `0025:30:00` as `25:30:00`). `25:30:00` and `100:00:00` are kept as
written, and so is a one-digit hour in a stop time (`7:15:00`). This holds under every methodology.

**Why.** GTFS writes a time `HH:MM:SS` (`H:MM:SS` accepted), with hours past 24 for a trip after midnight. gtfs-kit reads
the hours with `int()` and pandas with `to_timedelta`, so `010:00:00` is 10:00 to both, and the in-window gate, the
`gtfs_kit` headways and `legacy_corrected` read it so. Legacy's counter (`headway_model = "legacy"`, `legacy_v4_16`)
compares times as text, as legacy GHSCI does, and `010:00:00` sorts before `07:00:00`: a window of `010:00:00`-`019:00:00`,
which the window's validator accepted as written, counted no departure and gave every stop a null headway, and a feed's
`007:10:00` departures were never counted (both reproduced in `tests/unit/test_gtfs_input_hardening.py`). A zero before a
two-digit hour is no form GTFS writes, so there is no legacy GHSCI result on a real feed to keep; the text comparison was
never meant to see it. A one-digit hour is a form GTFS allows and legacy GHSCI loses (every 07:00-09:59 departure written
`7:15:00`): `legacy_v4_16` keeps that loss for parity, and `legacy_corrected` reads it.

**The alternative.**
- Pad one-digit hours in the stop times as well. It would move `legacy_v4_16` away from legacy GHSCI on every feed that
  writes `7:15:00`, which is valid GTFS; that correction is `legacy_corrected`'s.
- Refuse a window or a feed with such times. The times are readable, and every other reader already read them.

**Evidence.**
- Synthetic feeds (`tests/unit/test_gtfs_input_hardening.py`): under `legacy`, the window `010:00:00`-`019:00:00` gave a
  null headway at every stop and now gives the 45 minutes `10:00:00`-`19:00:00` gives; a feed whose departures are written
  `007:10:00` gives under each headway model the records the same feed written `07:10:00` gives (under `legacy`, null
  headways before). A Hypothesis property writes zeros before random hours of a feed and of its window, and no record
  moves under any headway model.
- What moves: under `legacy_v4_16`, the headways of a project whose window, or whose feed's stop times, write an hour of
  three or more digits with a leading zero (null before). Under `legacy_v0` and `v1` (the `gtfs_kit` model) no headway or
  count moves; a window written `010:00:00` is stored, and named on each stop (`time_window_start`), as `10:00:00`, so such
  a project's parameters and ingestion key change once.
- Las Palmas, the bundled 2023 feed: each of its 152,558 stop times writes both its times with a two-digit hour, so the cut
  writes them as before. The loader's records under each headway model (66 configurations) and every methodology's stops and
  frequent-service predicates (36 configurations) are identical before and after.

**What would change our mind.** A feed whose extra zeros mean something other than the hour (none is known), or legacy
GHSCI reading times another way than as text.

## A result names its methodology by the digest of its rules, not only by its name

**What we do.** Every result set records the methodology it was computed under in its `lineage_json`
(`methodology_identity` in [`methodology.py`](../../src/ghsci/indicators/methodology.py)): the version name, the SHA-256
of the whole policy (every rule and the name, as canonical JSON) and, for `legacy_v4_16`, a sub-version that counts its
aligned rules, shown as "25 of 38 aligned". `legacy_v0` and `v1` get the digest too. An aligned rule is how the policy
table already records one: a field where `legacy_v4_16` differs from `legacy_v0`, the base it is built from (see "The
default method is legacy GHSCI 4.16"); 38 is every rule a policy has. The CSV export of a result carries the label and
the digest on each row, and the GeoJSON export carries them, with the software versions, in a top-level `result_set`
member. The record is never part of `parameters_json` or a fingerprint: no value, hash or cache key moves.

**Why.** `legacy_v4_16` is built one rule at a time and is not frozen until every legacy indicator matches, so the rules
under that name change at each parity step while the name does not. Two results labelled `legacy_v4_16`, one computed
before a step and one after, said the same thing about themselves, and an export of either carried no methodology at all.
The digest tells them apart; the count tells a reader how far the parity work had got.

**The alternative.** Rename the version at each step (`legacy_v4_16_r25`). It would identify the rules in the name
itself, but every project's configuration would have to be migrated to each new name, the settings and the editor would
gain a version per step, and results from one step to the next would read as different methods rather than successive
states of one.

**Evidence.** `tests/contract/test_run_identity_contract.py` computes one indicator twice under `legacy_v4_16`, once with a
rule changed as a parity step would change it: the exported values are bit-identical, the label is
`legacy_v4_16 (25 of 38 aligned)` in both, and the `methodology_sha256` differs. Result sets written before the record
existed name their version only (an absent `methodology` parameter is `legacy_v0`) and no digest is guessed for them.

**What would change our mind.** `legacy_v4_16` frozen: its rules would stop moving and the name would identify them
again, though the digest would still guard a later edit.

## Green space is the annual mean NDVI of every clear Sentinel-2 observation, masked by scene classification

**What we do.** For every project, `NdviYearLoader` builds the year's NDVI composite and keeps it as a layer, and
`GreennessLoader` measures it on the project's open spaces, grid cells and region (ADR 0019,
`docs/architecture/specs/loaders/ndvi_year.md` and `greenness.md`):
- every Sentinel-2 L2A scene of the year (Earth Search `sentinel-2-c1-l2a`) under 90 % tile cloud, over the buffered
  acquisition region;
- a pixel is 40 m: near infrared and red are read as the average of the 16 pixels of 10 m under it, which Earth Search
  keeps in each band's file. Each tile is read on its own pixels and moved onto the grid in memory;
- a pixel is an observation where every scene-classification pixel under it (four of 20 m) is not no data, saturated,
  cloud shadow, medium or high cloud, or thin cirrus (SCL 0, 1, 3, 8, 9, 10), and NDVI comes from reflectance by each
  band's own scale and offset;
- the grid sits on the 40 m corner most scenes share (a tile's corner is a multiple of 20 m, not of 40 m). A tile 20 m
  off gives each grid pixel the pixel holding its north-west quarter, and a tile of another UTM zone the pixel holding
  its centre, the mask and the values by the same pixel;
- the composite is the mean of every observation per 40 m pixel, the published LPUGS composite; one satellite pass is one
  observation, so where tiles overlap (`s2:datatake_id`) a pixel comes from one of them, not from each;
- per open space and grid cell, the coverage-weighted mean NDVI of its valid pixels (exactextract), the valid share of
  each open space, and the share of valid pixels at NDVI ≥ 0.2 per cell and for the unbuffered region;
- the imagery year is the target year, or the last complete year when the target year has not ended.

The run records the scene ids it used, and the composite is cached by them, so a new or reprocessed scene builds a new
composite.

**Why.** It is legacy's green-space method (branch `earth-engine` @ `9bdbad12`) with three of its defects fixed:
- legacy masks clouds with Earth Engine's QA60 band, which is empty from 2022-01-25 to 2024-02-28, so the target years
  2022-2024 (the published papers used 2023) are effectively unmasked; since 2024 QA60 is rebuilt from `MSK_CLASSI`
  and still lets cloud through;
- legacy reads the region only, not the buffer, so parks at the edge are never seen;
- legacy takes one value of the 40 m level every 50 m, at pixel centres; coverage weights over every 40 m pixel use
  them all.

**Why 40 m.** It is the level legacy read: Earth Engine answers a 50 m request from the 40 m level of its pyramid, the
average of 16 pixels of 10 m. So the default now differs from legacy by its cloud mask, its buffered extent, its
weights and a satellite pass counted once, and no longer by its pixel. It was 10 m until 2026-11-16 (the owner's decision of that day,
`docs/superpowers/specs/2026-11-16-green-index-40m-design.md`), which is sixteen times the pixels to download. On the
seven cities with a legacy run of 2025, parks of at least 1 ha, the same recipe at 20 m and at 40 m against legacy's
own value per park (`tests/integration/test_green_space_40m_live.py`):

| City | Parks | Median gap to legacy, 20 m | 40 m | Green flags differing from legacy, 20 m | 40 m |
| ---- | ----: | ----: | ----: | ----: | ----: |
| Las Palmas | 31 | 0.063 | 0.049 | 6 | 4 |
| Olomouc | 69 | 0.048 | 0.040 | 0 | 1 |
| Wellington | 156 | 0.083 | 0.077 | 1 | 1 |
| Tallinn | 186 | 0.091 | 0.081 | 0 | 0 |
| Santo Domingo | 37 | 0.058 | 0.038 | 0 | 0 |
| Copenhagen | 131 | 0.075 | 0.059 | 4 | 4 |
| Djibouti | 7 | 0.037 | 0.017 | 1 | 0 |
| All seven | 617 | | | 12 | 10 |

The gap is smaller at 40 m in every city. The flags are counted over the seven cities together, because a park whose
mean sits on the 0.2 line changes its flag with the pixel size, either way. Olomouc's one is such a park (`aos_id` 821,
120 ha, 45 % of its pixels water): 0.179 in legacy, 0.199 at 20 m and 0.216 at 40 m. Two thirds of the rise from 20 m
to 40 m is in the 12 % of its 40 m pixels that hold both water and land: NDVI on averaged reflectance weighs each part
by its brightness, and water is dark, so such a pixel reads 0.10 above the mean of its four 20 m pixels. The rest is
in its land pixels, which read 0.016 higher. Why legacy sits below both was not measured. Against 10 m, Las Palmas's
34 parks read 0.025 lower on average at 40 m, and two change their green flag.

**The alternative.** Reproduce legacy's mask, extent and 50 m grid exactly. That is the `legacy_ee` profile (below), on
Earth Engine and the default since 2026-12-07. A median or a growing-season composite is also defensible;
the published method is the annual mean. A finer pixel resolves a small park better and is still built when
`resolution_m` asks for 10 or 20, but 20 m is further from legacy's figures in every city above, and a first run at
10 m downloads nine times as much (Turin 2025: 4,561 MB against 518 MB).

**Evidence.** Las Palmas 2025 and six more cities (parity study, 2026-10-17 to 2026-11-02):
- with no cloud mask, as legacy runs in 2022-2024, Las Palmas's green share falls from 19.8 % to 4.6 % and its LPUGS
  from 26 to 13 of 34 parks;
- in 2025, three Las Palmas parks fall under 0.2 in legacy only because its QA60 mask lets cloud through, which moves
  the city's LPUGS access by +7.1 percentage points;
- reading the region only leaves 2 of Las Palmas's 34 qualifying parks unseen;
- the annual mean and median agree in Las Palmas; the composite above, with legacy's mask, extent and grid emulated,
  gives legacy's LPUGS sets and access exactly in all seven cities.
- a pass counted once per tile doubled it where tiles overlap, which only weighs that pass against the others: counting
  it once moves Chivasso 2025 (four tiles, 311 scenes, 170 passes) by at most 0.02 NDVI per 100 m cell and 0.004 points of
  green share, moves no large park, and takes the step from 170 s to 108 s on one connection. On one tile the composite
  is bit-identical (Florence 2025).

**What would change our mind.** A published validation showing that another composite (median, growing season) or
another mask (s2cloudless, Cloud Score+) classifies public green space better against ground truth.

## Green space can reproduce legacy's Earth Engine figures exactly, defects included

**What we do.** `green_space.method` has three values (ADR 0023); each chooses who builds the year's NDVI layer
(`ndvi_year`, `docs/architecture/specs/loaders/ndvi_year.md`), and `GreennessLoader` only measures it. `legacy_ee`, the
default since 2026-12-07 (the owner's decision: ghsci gives legacy's figures), asks Google Earth Engine to evaluate
legacy's own expression for the project's year (`COPERNICUS/S2_SR_HARMONIZED`, scene cloud under
`max_scene_cloud_pct`, `QA60` bits 10 and 11 masked, NDVI per scene, mean) on legacy's 50 m grid in the project's metric
CRS (`ghsci.imagery.green_ee`). Legacy's scene search uses the bounds of the region's 1,600 m buffer; the pixels are the
unbuffered region's, and the mean of each open space uses the pixels whose centre is inside it. `legacy_ee_scl` is the
same with the scene classification as the cloud mask, the set the open-data route uses. `reviewed`, the open-data
pipeline of the entry above, was the default before and is now the setting to choose. The two Earth Engine methods
need the server's Earth Engine credential; a run without it, or with Earth Engine refusing, fails the NDVI layer's step
naming the cause and does not fall back to `reviewed`. Until 2026-12-07 `legacy_ee` was an imitation of Earth Engine
from open data (`QA60` rebuilt from `MSK_CLASSI` in the public Sentinel-2 bucket); it is removed.

**Why.** It is the only way to continue a legacy series or to compare with its published figures, and Earth Engine is
the only route that gives legacy's numbers exactly, with the least code. It supersedes ADR 0019's decision that there is
no Earth Engine path, for green only. `legacy_ee` copies legacy's defects: its `QA60` mask does nothing for imagery from
2022-01-25 to 2024-02-27 (the entry above has the effect), which is why `legacy_ee_scl` exists.

**The alternative.** An Earth Engine planet-wide file queried locally is not exact (UTM 40 m: RMSE 0.0009 Las Palmas,
0.029 Olomouc; latitude/longitude: 2 parks swapped in Las Palmas) and would take weeks to months of Earth Engine time and
200-400 GB a year. ESA's own archive reproduces the 2025 scene list exactly but gives 20 green parks in Las Palmas
against legacy's 18 (cause not found), and a first run takes about 27 minutes.

**Evidence.** The parity study (2026-10-17 to 2026-11-02) ran legacy's module verbatim on Earth Engine in seven cities
from 41° S to 59° N. Earth Engine asked for legacy's composite on the city's own 50 m grid equals legacy's stored raster
pixel for pixel in all seven, and again for Las Palmas 2025 on 2026-11-30; a city's request takes 8-49 s.
`tests/fixtures/legacy_ee` keeps legacy's runs, and `tests/unit/test_legacy_ee_fixtures.py` holds the grid, the extent,
each park's mean and the green share to them. `tests/integration/test_green_space_earth_engine_live.py` asks Earth
Engine for the seven cities and requires the raster and the green parks to match them. Run on 2026-12-07 on 2025:
in all seven, every pixel within 1e-6 of legacy's raster and the same green parks, about 30 s a city; `legacy_ee_scl`
runs and differs.

**What would change our mind.** Earth Engine changing `QA60` or its pyramids for past scenes, which would move legacy's
own results and the fixtures would be re-run.

## Large public green space is a public open space of at least 1 ha whose annual mean NDVI is green

**What we do.** With green space enabled, the access family of destination `large_public_green_space` routes to the
open spaces with at least 1 ha of public area (`area_ha >= 1`, inclusive under every methodology) whose `ndvi_green`
observation is 1, which `GreennessLoader` writes when the space's annual mean NDVI is at least `green_space.ndvi_threshold`
(0.2). The four members keep legacy's names: `sp_distance_large_public_green_space_m`,
`sp_access_large_public_green_space_score`, `pct_access_500m_large_public_green_space_score` and
`pop_pct_access_500m_large_public_green_space_score`. Green cover is 100 × `green_share`: `grid_green_cover_pct` per
cell and `green_cover_pct` for the unbuffered region (legacy's "overall greenery"). Without green space none of them is
scheduled.

**Why.** It is legacy's LPUGS (`earth-engine` @ `9bdbad12`, `_earth_engine_indicators.py` :569-601:
`aos_ha_public >= 1` and the mean NDVI of the public part `>= 0.2`), routed like every other destination: entry points
along the space's edge within 30 m of a street, the 500 m score, and the population-weighted share. The threshold is the
section's one setting, so the green share and the green spaces cannot disagree on what is green.

**The alternative.** Compare the NDVI inside the access producer with a threshold of its own; that would duplicate
the setting. Or measure the NDVI over the whole open space instead of its public part (decision D6 of the green space
study kept the stored geometry, the open space as `OpenSpaceLoader` makes it, and measures the gap later).

*2026-12-03.* The gap is measured and closed for `legacy_ee`: of 818 public open spaces of at least 1 ha in
the seven reference cities, 2 have a public part smaller than the whole (one in Copenhagen, one in Wellington) and
no park changes side. The open-space loader now keeps that part where it is smaller (`public_geometry_wkb_hex`)
and `legacy_ee` measures the park on it, as legacy does (`geom_public`); so does `legacy_ee_scl` since 2026-12-07.
`reviewed` still measures the whole area.

**Evidence.** With legacy's mask, extent and grid emulated, the same NDVI gives legacy's LPUGS sets and its access
figure exactly in seven cities (the parity study, 2026-11-02). `tests/unit/test_green_space_indicators.py` pins the
1 ha test under the three methodologies and the scheduling without green space.

**What would change our mind.** Evidence that a different area or NDVI rule (the WHO 0.5 ha within 300 m, a
growing-season composite) reads green-space access better for health outcomes; it would be another destination row,
not a change to this one.

## The heat season is the climate's hottest four months, and the heat inputs fix legacy's defects

**What we do.** For every project, `UrbanHeatLoader` writes the
satellite and population inputs of the heat vulnerability index onto the project's grid cells (ADR 0019,
`docs/architecture/specs/loaders/urban_heat.md`). The two satellite composites are layers, each built by a loader of
its own (`landsat_hot_season.md`, `s2_hot_season.md` beside it), which find the season:
- the hot season is the four consecutive months with the highest CHELSA V2.1 1981-2010 maximum air temperature over the
  region, on the last such season that has ended, or four months the project fixes;
- land surface temperature and albedo come from every Tier 1 Landsat 8 and 9 scene of the season, on pixels clear of
  cloud, cirrus, shadow, water and saturation; albedo is computed from surface reflectance with Liang's published
  constant, −0.0018;
- NDVI and NDBI come from every Sentinel-2 L2A scene of the season, masked by scene classification, water included, one
  satellite pass being one observation where tiles overlap;
- population density is the project's own population grid;
- every layer is averaged over 1 km squares in the region's own UTM zone, and a grid cell takes the coverage-weighted
  mean of the squares it touches (the two sections below say how the pixels are read and moved);
- the local climate zone is the one covering most of each square on Demuzere et al.'s v3 map, ranked by the heat it
  keeps in legacy's order, and a cell takes the rank covering most of it, because a rank has no mean;
- the share aged under 5 or 65 and over and the child dependency ratio come from WorldPop R2025A 1 km for the project's
  year, as ratios of the people in WorldPop's own pixels;
- SHDI and IMR are GRDI v1's own components, as a coverage-weighted mean of GRDI's pixels, from a copy each deployment
  keeps; without it neither is written.

**Why.** It is legacy's method (branch `earth-engine` @ `9bdbad12`) with these defects fixed:
- legacy finds the season from clear-sky MODIS surface temperature, which peaks with sun and dryness rather than with
  the air people breathe, and MODIS ends in late 2026 or early 2027;
- legacy applies the season to the target year even when it has not ended;
- legacy uses Landsat 8 only;
- legacy computes albedo from top-of-atmosphere reflectance, with a constant ten times too large and a mask that misses
  cloud shadow and cirrus;
- legacy lets water pixels into NDVI and albedo, where they then score as maximally sensitive;
- legacy reads a fixed 1 km GHS-POP asset whatever the project's population source and year;
- legacy averages the zone rank over a cell and truncates the mean;
- legacy reads WorldPop 2020 whatever the project's year, and its band reducer scales the vulnerable people by a
  pixel's valid share but not the total, so the share reads too low.

**The alternative.** Legacy's MODIS rule. It is the published definition, and it arrives as a setting with the `legacy_ee`
profile, but it measures surface rather than air temperature, and it cannot run once MODIS ends. Fixed months stay a
setting.

**Evidence.** In Las Palmas (parity study, E5, E6) legacy's rule gives May to August and air temperature gives July to
October, in CHELSA and in ERA5 2020-2024, so the gap comes from surface against air temperature and not from the choice
of statistic. Landsat 8 and 9 together raise the clear observations per pixel from 6 to 9.
On the seven reference cities the share aged under 5 or 65 and over averages 14.7 % to 25.1 %, against 5.9 % to 18.5 %
in legacy: Olomouc reads 25.1 % against legacy's 11.0 %. On UTM squares the rank of the zone matches legacy's in 61 % to
89 % of legacy's cells, and a majority taken on those cells themselves does no better (59 % to 90 %), so what remains is
legacy's coarser pyramid and not the squares. On those cities' cells IMR differs from legacy's by an RMSE of 0.14 at
most and SHDI by 0 to 5.6, on a 0 to 100 scale; the parity study's replica of legacy's pyramid reproduced both from the
same files.
`tests/unit/test_urban_heat_loader.py` and `tests/unit/test_imagery_heat_inputs.py` pin each rule, and
`tests/integration/test_urban_heat_live.py` runs the real sources on Las Palmas.

**What would change our mind.** Evidence that the surface-temperature season predicts heat health outcomes better than
the air-temperature one.

## The four satellite inputs of heat are mapped on each cell's own pixels; the index stays at 1 km

**What we do.** `UrbanHeatLoader` writes each satellite layer twice on a grid cell: the value of the 1 km squares it
lies on (`lst_c`, `albedo`, `ndvi_hot`, `ndbi`), and the coverage-weighted mean of the layer's own land pixels inside the
cell (`lst_c_cell`, `albedo_cell`, `ndvi_hot_cell`, `ndbi_cell`). The map of each of the four inputs shows the second
(`urban_heat_<input>_cell`). Everything computed reads the first: the three scores, the index, its class, and every
city figure, the four inputs' own included. The other six inputs (zone, people, age, deprivation) have one value, on
the squares or on their source's pixels, as before.

**Why.** On a 100 m grid the squares' value drew blocks of ten by ten cells with one colour, which reads as an error
in a map of vegetation or temperature whose source has 30 m and 40 m pixels (owner's ruling, 2026-12-07: leave the
input layers at their own grain, publish the index at the method's). The index is defined at 1 km (ADR 0019): its
population, age and deprivation inputs are 1 km products, and scoring a 30 m temperature against a 1 km deprivation
value would give a precision the index does not have. So the scale of the index does not move, and
`test_only_the_input_maps_read_what_a_cell_saw_itself` holds that nothing computed reads a cell's own pixels.

**Where we leave legacy.** Legacy samples every band, the four satellite inputs included, on its 1 km analysis grid
(`_earth_engine_indicators.py`, `raster_to_vector_by_grid` at `guhvi_scale`, 100 m only for a region too small for
1 km squares). Its input maps are the squares. Ours are finer for these four maps only; the numbers legacy publishes
(scores, index, class, city means) are compared on the squares as before. The PDF report's surface temperature map
keeps the squares.

**What the map says.** Every other heat map carries the note "Measured at the scale of the heat method, 1 km unless
the project sets another"
(`BASIS_NOTES["per_km_square"]`); the four own-pixel maps do not. The city figure beside an own-pixel map is the
population-weighted mean of the squares' value, so the two can differ slightly: one metric, two grains.

**What would change our mind.** A published version of the index at a finer scale with inputs to match, or evidence
that readers take the finer input maps for the scale of the index.

## Heat reads the 40 m averages each file keeps, and each sensor on its own pixels

**What we do.** The default heat method reads Sentinel-2 as the green index does (`sentinel2.index_pass_on_tiles`): red,
near infrared and short-wave infrared from the 40 m average each band's file keeps on Earth Search, the scene
classification at its own 20 m, every tile on its own pixels. A 40 m pixel counts in a pass only when all four
classification pixels under it are clear and not water. Landsat is read on each scene's own 30 m pixels. Both go block by
block through the shared image block store (`CACHING.md`): the red, near-infrared and classification blocks are the green
index's, and a second project on a city, a repair or a rebuilt composite downloads no image block. 40 m is a constant,
not a setting.

Five rules then move the values (ADR 0021 had left heat's lattice "to revisit"):
- the 1 km squares sit in the region's own UTM zone, whatever the project's metric CRS, so they move neither with that
  CRS nor with the mix of scenes;
- a square takes each layer from its pixels by the share of each pixel inside it, and a cell from the squares it touches
  the same way, through one function (`ghsci.imagery.zonal`). 40 m and 30 m pixels do not nest in the squares, and a
  composite can be in the next UTM zone;
- a cell's people are split over the squares by the share of the cell in each, not given to the square under its centre;
- the climate zone is read on the map's own pixels. A square takes the zone covering most of it and a cell the rank
  covering most of it, the higher one in a tie, and a square with no zone has none;
- CHELSA's regional mean counts a border pixel by the share of it inside the region.

**Why.** Speed, with nothing fetched twice. Every project measures heat, so its first run has to be short: at 10 m a
London-size area took 69 minutes, 68 of them Sentinel-2. The 40 m copy holds a sixteenth of the pixels and is their true
average. Legacy read far coarser data: Earth Engine served its 1 km request from the 640 m level of its Sentinel-2
pyramid and the 960 m level of Landsat's (parity study, rule 1). And 640 m is a whole multiple of 40 m counted from a
tile's corner, so the replica of legacy (`legacy_ee`, still to come) builds Earth Engine's blocks from these same stored
pixels, and from Landsat's own pixels.

**The alternative.** 20 m, the classification's own pixel, which loses no shoreline pixel (below). It costs two and a
half times the download (London: 4.5 GB against 1.8 GB), and its red and near-infrared blocks are not the green index's,
so one band would be downloaded at two levels. 10 m is the earlier read. For Landsat, the earlier read warped every file
remotely onto a grid on multiples of 30 m and kept nothing; Landsat's pixel corners sit on odd multiples of 15 m, so
that grid resampled every scene by half a pixel.

**Evidence.** Measured on 2026-11-17 on the seven reference cities, for the hot season of 2025, on each city's 1 km
squares that touch the region, both sides built from the same scenes (`tests/integration/test_urban_heat_40m_live.py`,
`tests/perf/heat_probe.py`). The design had set margins before measuring: for 40 m against 10 m an RMSE of at most 0.01
for each index and at most 5 % of cells changing class; for Landsat against the earlier warp 0.05 °C and 0.002 of albedo.
They did not all hold.

Sentinel-2, RMSE at 1 km, NDVI / NDBI:

| City | 40 m against 10 m, every square | Squares all land | Squares under half land | Cells changing class | 20 m against 10 m, every square |
| ---- | ---- | ---- | ---- | ---- | ---- |
| Las Palmas | 0.0038 / 0.0055 | 0.0016 / 0.0031 | 0.0070 / 0.0084 | 6 of 57 | 0.0008 / 0.0033 |
| Olomouc | 0.0054 / 0.0059 | 0.0042 / 0.0054 | one square | 2 of 46 | 0.0014 / 0.0030 |
| Wellington | 0.0162 / 0.0102 | 0.0041 / 0.0053 | 0.0399 / 0.0220 | 4 of 227 | 0.0026 / 0.0049 |
| Tallinn | 0.0430 / 0.0255 | 0.0079 / 0.0103 | 0.1001 / 0.0563 | 3 of 202 | 0.0104 / 0.0132 |
| Santo Domingo | 0.0073 / 0.0067 | 0.0060 / 0.0056 | 0.0177 / 0.0150 | 2 of 65 | 0.0025 / 0.0036 |
| Copenhagen | 0.0149 / 0.0181 | 0.0069 / 0.0134 | 0.0337 / 0.0282 | 2 of 121 | 0.0029 / 0.0088 |
| Djibouti | 0.0042 / 0.0034 | 0.0014 / 0.0013 | 0.0090 / 0.0071 | 2 of 139 | 0.0006 / 0.0013 |

Three coastal cities are over 0.01, and the gap is at the water's edge: a 40 m pixel that holds any water is left out
whole, where the 10 m read kept its land, so a square that is mostly water takes its value from fewer and greener pixels
(NDVI higher by 0.02 to 0.06 there). Inland a smaller shift of the same sign remains (Tallinn: +0.007 NDVI, -0.009
NDBI), and a city's own 0 to 100 scoring takes most of a uniform shift out: classes change in 1.4 % to 4.3 % of cells in
six cities. Las Palmas's 6 of 57 is over 5 %, and it is inside the measure's own noise: moving Landsat by 15 m (below)
changes 6 of its 57 cells too. The classes were computed on legacy's 1 km cells, with the imagery inputs from each side
and every other input legacy's own.

Landsat, RMSE at 1 km, land surface temperature / albedo:

| City | Own pixels against the earlier warp | Own pixels against a warp onto the scenes' own grid | Cells changing class, own pixels against the earlier warp |
| ---- | ---- | ---- | ---- |
| Las Palmas | 0.135 °C / 0.0035 | 0.000 °C / 0.0000 | 6 of 57 |
| Olomouc | 0.162 °C / 0.0010 | 0.010 °C / 0.0001 | 6 of 45 |
| Wellington | 0.092 °C / 0.0014 | 0.004 °C / 0.0001 | 0 of 227 |
| Tallinn | 0.140 °C / 0.0022 | 0.003 °C / 0.0000 | 7 of 202 |
| Santo Domingo | 0.089 °C / 0.0007 | 0.000 °C / 0.0000 | 0 of 65 |
| Copenhagen | 0.079 °C / 0.0014 | 0.003 °C / 0.0001 | 2 of 121 |
| Djibouti | 0.243 °C / 0.0028 | 0.000 °C / 0.0000 | 6 of 139 |

The read is the pixels: against a warp onto the scenes' own grid it is the same where a season's scenes are in one UTM
zone, and within 0.01 °C where a scene of the next zone is moved (by exact coordinates here, by GDAL's approximation in
the warp). The 0.08 to 0.24 °C against the earlier warp is that warp's half pixel. Olomouc keeps its coverage: 15.5 % of
pixels and 58 of 150 squares have a temperature, against 15.7 % and 57 with the earlier warp.

The project owner kept 40 m and Landsat's own pixels on 2026-11-17, on this table. The live test now asserts guards set
after measuring, at about one and a half times the largest value seen (0.02 on all-land squares, 15 % of cells, 0.02 °C
on the scenes' own grid), so a read that gets worse is seen. They are not the margins set before.

Speed and reuse, same day, empty block store, imagery only: Greater London's real boundary
(1,595 km², 324 Sentinel-2 and 24 Landsat scenes) in 265 s (Sentinel-2 192 s, Landsat 71 s), 1.8 GB downloaded, where a
London-size area took 69 minutes; Las Palmas in 22 s. After the green index, heat's only Sentinel-2 download is
short-wave infrared (65 blocks for Las Palmas); after heat, the green index downloads 242 of its 382 blocks, the ones
heat had not fetched.

**What would change our mind.** A use of the index at the shoreline, where the pixels 40 m leaves out matter: then 20 m
for heat alone, at the cost above.

## A cell with no temperature has no heat index, and the app says how many people have one

**What we do.** Landsat's surface temperature has fixed gaps over dry land, where no emissivity was ever measured. A
square with no temperature has none, a cell on such squares has no `lst_c`, so no exposure score, and so no index and no
class: the index needs all three sub-indices. Nothing is filled in and nothing is scored from two. An overlap thinner
than a hundred-thousandth of a square does not hand a cell its neighbour's value. `pct_urban_heat_guhvi_measured` is 100
for a cell with an index and 0 for one without, and its regional figure, "People with a heat index", is the share of the
city's people the index speaks for.

**Why.** It is what the public indices of this kind do with a missing input (CDC's Heat and Health Index and Social
Vulnerability Index leave the unit unscored), and a number built from two thirds of an index does not mean what the
other cells' numbers mean. Saying how many people are covered keeps the gap in view.

**The alternative.** Legacy's behaviour, which its documentation does not state. Both are in its module
(`_earth_engine_indicators.py`, branch `earth-engine` @ `9bdbad12`):
- each input's score is `normalised_band.unmask(0)`, so a missing input scores 0, the least vulnerable;
- each sub-index and the index are `reduce(ee.Reducer.mean())`, which skips a missing band, so a cell with no
  temperature gets an index from the other two sub-indices.

Rebuilding the temperature inside the gaps from the same overpass was measured (15 scenes in five cities, 0.17 to 1.37 °C
RMSE against USGS where it exists) and set aside: inside a gap there is nothing to check it against.

**Evidence.** In Olomouc legacy has a temperature in 97 of its 141 cells and an index in all 141: 44 cells carry an index
of two sub-indices. On the same cells the app's run of 2026-11-17 has a temperature in 53 and leaves 88 blank
(`tests/integration/test_urban_heat_live.py`).

**What would change our mind.** A second open source of surface temperature that fills the gaps and can be checked.

## Only land sets a city's heat scale

**What we do.** A pixel enters a heat layer only if Sentinel-2 saw it as land regularly: at least a tenth as often as the
region's most-seen pixels, a satellite pass counting once. Each input then scores 0 to 100 over the city's range, as
published, but the range comes only from cells inside the region whose squares are at least
`urban_heat.min_land_share` (0.5) land. Every cell still scores, clamped to that range. The share is a setting, and
`normalisation: robust` takes the 5th to 95th percentile instead.

**Why.** Scene masks miss water. Under thin cloud a sea pixel can pass as clear land, and with its other scenes masked as
water, that one reading is its whole season, so the sea reads far below freezing in summer. Min-max then lets one such
square stretch the scale and squeeze every other cell. A share of pixels with a Landsat value cannot say what is land,
because Landsat's temperature has fixed gaps over dry land: in Olomouc, which is inland, 84 % of pixels have none, and
legacy has the same gaps.

**The alternative.** Legacy's range over every cell, which multiplies each score by the cell's land share to mute the
coast instead (G6). A share of 0 keeps every cell in the range, without the multiplier.

**Evidence.** On the seven reference cities the coolest 1 km square with land rises from -10.8 to 17.9 °C in Tallinn
(legacy's coolest cell: 12.4 °C) and from -0.8 to 15.4 °C in Wellington, and Olomouc keeps its range of 23.9 to 38.4 °C
(legacy: 22.4 to 38.7 °C) instead of losing 114 of its 132 cells. The temperature ranges are the same with the land rule at
0.1 and 0.25; at 0.5 it starts to drop land where fewer tiles overlap. Over land pixels, a share of 0.5 raises a city's
coolest value by 4.7 °C in Djibouti, 2.2 °C in Las Palmas and 0.8 °C in Tallinn, and by nothing in the other four. At least
84 % of the cells with a temperature still set the range in every city. It changes the class of up to 28 % of cells
(Las Palmas); there is no measured harm to judge that against, and legacy is not one, so 0.5 is a judgement: a square
that is mostly sea should not define the city's coolest place.

Those figures were taken on tile counts, where one pass over two tiles read twice. Counting a pass once (the green space
composite, above) changes what a tenth means. Duplicates had raised the most-seen count, so the rule was stricter by
accident: in passes, 0.31 of that count in Tallinn, 0.26 in Wellington, 0.19 in Olomouc, 0.17 in Santo Domingo and 0.10 in
Las Palmas, Copenhagen and Djibouti. Most-seen pixels are now at most 1.5 times a typical one.

Rebuilt both ways from the same scenes (2026-11-05: each region unbuffered, 1 km squares standing in for cells, ESA
WorldCover 2021 as the water reference, the index itself not recomputed), five cities flip under 0.05 % of pixels and no
square crosses 0.5. Wellington and Tallinn gain land, 0.03 and 0.17 % of pixels, and one and three squares start to set
the range, each 51 to 53 % water by WorldCover and within 0.01 of the share. Water taken for land rises from 59.82 to
62.08 % of WorldCover's water in Wellington and from 9.05 to 10.43 % in Tallinn. That is worse, and small: Tallinn's
coolest square falls 0.09 °C, Wellington's stays, and the scores of squares that set the range move by a median of at
most 0.38 points. A rule at 0.25 undoes those squares and keeps the temperature ranges within 0.1 °C, but takes a mostly
land square out of the range in Las Palmas and in Copenhagen, which counting passes left alone, and raises Copenhagen's
lowest NDVI from 0.127 to 0.162. So the rule stays at 0.1, which now means the same in every city. The larger change is
to the means, not the mask: in Tallinn the median NDVI score moves 0.96 points in all, against 0.04 from the mask alone.

Over these cities the index ranks cells differently from legacy (rank correlation 0.43 to 0.79), by design. The inputs
that describe the surface mostly agree (LST 0.65 to 0.97; NDVI 0.53 to 0.90; NDBI 0.74 to 0.94; zone rank 0.61 to 0.88).
The gap comes from the age structure, nearly constant across a legacy city and varying by cell in WorldPop 2025, from
legacy's land-share multiplier, and from the hot season, which differs in five of the seven cities. The `legacy_ee`
profile is what reproduces legacy's figures.

**What would change our mind.** A share that orders cells better against observed heat harm, or a city where 0.5 leaves too
few cells to set a range.
