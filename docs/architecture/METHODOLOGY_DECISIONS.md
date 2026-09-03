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
flagged `low_coverage`). Measured on Monaco, v0 against that model:

| indicator | published method | entrance-first |
|---|---|---|
| `pop_pct_access_500m_public_open_space_large_score` | 48.81 | **23.89** |
| `pop_pct_access_500m_public_open_space_any_score` | 99.48 | 97.22 |

The legacy config ships the 25-city reference distribution for that first
indicator: **p25 = 24.60, p50 = 46.75, p75 = 62.81**. So the published method
puts Monaco at the median of the reference distribution, and the entrance-first
model puts it at the bottom quartile.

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

**What we do.** A uniform 100 m metric fishnet (`PopulationConfig.grid_size_m`),
with area-weighted, mass-conserving population allocation.

**Why.** It is the default a tester gets, its geometry is independent of the
population product, and 100 m matches the source resolution of the default
population raster.

**Evidence.** Monaco, same methodology, only the cell size changed:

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

**Open question.** The 3.0 % drift in `region_population` between grains should
not happen if allocation were perfectly mass-conserving. It is small, but it is
the population denominator under every population-weighted indicator. Worth
isolating: it may be boundary-cell clipping rather than the allocation itself.

---

## 3. Binary 500 m threshold

**What we do.** A destination is accessible or not, at 500 m network distance.
`soft_threshold` (a Higgs et al. 2019 sigmoid) exists and is opt-in.

**Why.** The published method is binary at 500 m, and the slugs
(`pct_access_500m_*`) are a parity contract pinned across baked tiles,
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

## Reviewing this document

Read it before changing any `MethodologyPolicy` field, and add an entry when a
new field is added. The test
`test_the_stamping_sentinel_is_not_the_product_default` guards a related trap:
`DEFAULT_METHODOLOGY` is the *stamping sentinel* (an absent key means
`legacy_v0` by definition, forever) and is not the product default, which is
`ProjectConfig.methodology`. Only the latter may move.
