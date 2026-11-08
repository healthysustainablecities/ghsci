# Accessibility Analysis Pipeline

## Decision

Generic accessibility is computed on the analysis grid, independently of
population. Population is an extensive attribute allocated onto that grid and
is used only when a grid result is aggregated to a region.

Pedestrian street samples are a separate, specialised support retained for the
published walkability method. They are not the origin support for generic
accessibility. The grid support is mode-neutral; each deployed travel mode must
still supply a routing graph and connector policy that honour its direction,
access, impedance, and transfer rules.

This separation follows four invariants:

1. **Spatial support is stable.** A change of population product cannot create,
   remove, or move an accessibility origin.
2. **Every AOI grid cell is analysed.** Zero population, missing population,
   and distance from a street are analytical states, not row filters.
3. **Travel mode changes routing, not geography.** The grid-cell identity is
   shared; a mode-qualified graph and connector policy determine the cost. The
   current public catalog uses the pedestrian network; directional cycling,
   driving, or transit profiles require their corresponding policy rather than
   reinterpreting the pedestrian graph.
4. **Population weights summaries only.** A regional accessibility mean uses
   `population_total × analysis_region_overlap_fraction` (the share of the cell's
   people its source pixels put inside the region); a grid result does not read
   population. A grid cell whose access could not be measured (no usable street
   origin, under `v1`) has no value, so it is left out of the regional mean rather
   than counted as residents without access.

The high-resolution/aggregate split is consistent with Liu et al., *A
Generalized Framework for Measuring Pedestrian Accessibility around the World
Using Open Data*, DOI `10.1111/gean.12290`. This implementation generalises the
origin support so pedestrian-specific sampling is not silently imposed on
other travel modes.

## Canonical data flow

```text
analysis region
    ↓
100 m metric/canonical grid ───────────────┐
    ↓                                       │
population raster ─ fractional allocation  │
                                            │
grid geometry ─ in-memory AOI origin        │
    ↓                                       │
mode-specific nearest-edge connector        │
    ↓                                       │
shared bounded multi-source shortest path   │
    ↓                                       │
grid accessibility result (all cells)       │
    ↓                                       │
regional weighted mean ← population × overlap
```

The origin is `point_on_surface(grid_cell ∩ analysis_region)`. It is derived in
memory and never written as a feature. The connector projects this point to the
nearest routable edge and charges both the off-network straight-line leg and
the along-edge distance to either endpoint. Destination snapping retains the
published GHSCI convention; origin and destination connector semantics are
therefore deliberately separate and documented in code.

## Module boundaries

| Responsibility | Module |
|---|---|
| Population-independent grid origins and fused route-and-score indicators | `indicators/builtins/grid_accessibility.py` |
| Shared graph, edge index, connector and shortest-path algorithms | `indicators/builtins/_accessibility_core.py` |
| Shared network-artifact preparation and pedestrian metrics | `indicators/builtins/accessibility.py` |
| Destination declarations and typed parameters | `indicators/builtins/_accessibility_config.py` |
| Population-weighted regional summaries | `indicators/builtins/_rollups.py` |
| Metric/canonical grid and mass-conserving population allocation | `loaders/builtins/raster_grid.py` |

There is one graph build, one node index, and one edge index per network
artifact in an indicator phase. Grid and pedestrian origin supports reuse those
immutable structures. Each destination category is routed once per phase, on
the graph's cached CSR, and that field is shared by both origin supports;
nothing mutates the graph.

A graph node's index is its row in the network's node table (OSM id order), and
every snap, field and lookup outside the searches uses it. The searches run on a
copy of the CSR renumbered by reverse Cuthill-McKee, so a neighbourhood's nodes
sit together in memory, and map their sources in and their answers back at
their boundary; no value depends on the numbering
([24_INDICATOR_PERFORMANCE.md](24_INDICATOR_PERFORMANCE.md#node-order-of-the-routing-graph)).

## Result semantics

- A reachable grid origin is scored from its finite network distance.
- A destination category absent from the AOI scores zero with lineage reason
  `no_destination_in_aoi`.
- A destination present but unreachable within the search radius scores zero
  with lineage reason `beyond_max_distance`.
- Distance and scoring are fused in one indicator, avoiding a redundant
  city-scale intermediate result set. Consequently
  the published `pct_access_*` grid layers contain every analysed cell and do
  not render analytical gaps as transparent holes.
- A genuinely missing/not-computed result remains distinct from zero access.

## Scientific and engineering gates

Changes to this pipeline must demonstrate all of the following:

1. Grid origin IDs and coordinates are unchanged when population values or the
   population source change.
2. The number of grid access rows equals the number of AOI grid cells for every
   scheduled destination family.
3. Connector unit tests charge the perpendicular and along-edge legs exactly.
4. Regional results equal an independent
   `Σ(value × population × overlap) / Σ(population × overlap)` calculation.
5. CRS transformation, AOI-boundary, empty-destination, disconnected-network,
   and no-GTFS cases are covered.
6. The run-scoped cache builds routing structures and grid connectors once per
   artifact/input identity.
7. Performance certification records wall time, peak RSS, row count, and a
   deterministic result digest. A candidate must not regress the certified
   city-scale budget without an explicit architecture decision.

### Turin reference measurement (2026-08-31)

The archived Turin project provides a migration-scale check on the same local
machine and network artifact:

| Measure | Former sample/rollup path | Direct grid path |
|---|---:|---:|
| Routing origins represented | 103,476 persisted street samples | 21,998 in-memory AOI grid origins |
| Convenience-access grid rows | 12,454 | 21,998 |
| AOI grid coverage | 56.6% | 100% |
| Cold fused convenience route + score | — | 3.32 s |
| Cold incremental peak RSS | — | about 248 MiB |

The direct path reduces the generic origin working set by 78.7%, emits 76.6%
more valid grid rows, and removes the persisted-origin read plus the separate
distance-result and sample-to-grid rollup tasks. Timing is a local reference,
not a universal deployment SLA; CI performance certification remains the gate.

## Supported contract and scientific limitations

What this engine claims, and what it does not. Stated plainly because an
accessibility number carries none of this on its face, and a reader who
assumes the missing half will misread the result.

### Supported

- **Pedestrian accessibility** on a symmetric network: distance to the nearest
  destination of a category, bounded by an explicit search radius, scored
  binary at a threshold (or by a soft threshold when configured).
- **Two methodology versions**, selected per project by `methodology`.
  `legacy_v0` reproduces the published pipeline exactly and is frozen by
  parity fixtures (the sweep baseline in `tests/sweep` is superseded, not a
  comparison oracle). `v1` applies the reviewed
  corrections: symmetric charged connectors with a snap cap, offsets converted
  into the routing metric, small-component retention, edge-intersection AOI
  truncation, junction dedup, GTFS service-coverage gating and all-origins
  grid support (the entrance-first open-space model is built and tested but off
  in every version). Changing the version mints new result
  sets rather than mutating old ones.
- **Directed distance routing** for cycling and driving: one-way arcs are kept,
  destination-seeded searches run on the transpose, and a mid-edge snap cannot
  be approached against the arrow. This engine exists but is **not reachable**:
  directed profiles are still refused. See "Validation evidence" for what would
  change that.

### Validation evidence

`make test-validation` (see `tests/validation/`) checks the engine three ways,
against answers not derived from this code.

- **Pedestrian routing is externally validated.** Against R5 — a third-party
  engine that reads the same `.osm.pbf` with its own parser, permissions and
  geometry — walking distances over a central-Florence extract agree to a
  **median of 0.1%, worst case 2.0%, r=1.000** across twelve routes. The
  declared tolerance is 5% median, set with margin for another city rather
  than set loosely enough to pass.
- **Seeding is validated against the definition.** The offset/connector
  seeding is compared with an independent shortest-path implementation given
  an explicit virtual node per destination, over randomised destinations —
  exact agreement, for both methodology versions.
- **Directedness is validated by inequality, not by a third party.** R5 cannot
  serve as a distance oracle for the directed modes: its bicycle router
  optimises traffic-stress comfort and its car router works in per-link travel
  time, so both routinely choose something other than the shortest legal
  route. Measured here, cycling disagrees by a **median of 29% (r=0.75)** —
  the engines are answering different questions. Instead the directed engine
  is checked against properties that must hold whatever the right answer is:
  restrictions never shorten a journey, one-ways do make some journeys
  asymmetric, and the pedestrian graph stays exactly symmetric.

**Why the directed guard stays on.** Those invariants prove the engine honours
direction; they do not establish that a cycling or driving *distance* is the
right quantity to publish, and no external oracle here can. Lifting the guard
needs either a distance-mode reference engine to cross-check against, or a
hand-audited sample of real routes in a city with known restrictions — plus a
decision about whether distance without travel time is a number worth
publishing for those modes at all.

### Limitations

- **Impedance is distance, not time.** There are no mode speeds, no travel-time
  matrices and no departure-time modelling. A cycling result would be "network
  metres by a legal route", not "minutes by bicycle". For travel-time or
  multimodal transit routing, an R5-class engine is the appropriate tool.
- **No turn restrictions or junction penalties.** A directed route may make a
  turn a vehicle legally cannot.
- **No barrier data.** Fences, walls, waterways and gated parcels are not
  modelled. The connector snap cap is a bounded proxy: it refuses an
  implausibly long hop onto the network, but it cannot tell a 20 m walk across
  grass from a 20 m walk through a wall.
- **Open-space entrances are inferred, not mapped.** The methodologies sample
  the boundary of an area every 20 m and keep the points within 30 m of a street;
  the entrance-first model (routable edges crossing the boundary, with a boundary
  fallback flagged `low_coverage`) is built and tested but off in every version.
  Mapped `entrance=*` / `barrier=gate` nodes do not survive the OSM prefilter
  today.
- **GTFS is a scheduled-service proximity model.** It answers "is there a stop
  nearby whose timetable is frequent enough across enough of the analysis
  window", not "can this trip be made". There is no transfer modelling, no
  in-vehicle time and no realtime data. Feed-declared service spans are
  reported, not enforced.
- **The published access threshold is 500 m and binary by default.** The slug
  names encode it; a project may override `threshold_m` or select
  `soft_threshold` scoring, and the catalog records what was used. No distance
  decay function is fitted to local behaviour.
- **Resolution sensitivity is a property of the grid, not of the method.** Cell
  size changes which origins share a cell and therefore the aggregate; the
  methodology report quantifies this for the reference corpus rather than
  claiming invariance.

## Configuration

New projects default to the canonical grid (`canonical`) under the GHSCI method
(`legacy_v0`), so the areas of a custom-area file that tiles the region add up to it
([ADR 0021](../adr/0021-one-cell-transfer-rule.md)). Legacy GHSCI's 100 m population grid
(`legacy_grid`, built in the project's `metric_crs`) under the `legacy_v4_16` method is
opt-in, for figures that continue the legacy series (METHODOLOGY_DECISIONS.md, "The
default method is legacy GHSCI 4.16"). `canonical` is the global `g1` Mollweide ladder (100 m to 1 km in 100 m steps): a
population source congruent with it (GHS-POP) is summed exactly per
cell; any other source is allocated by coverage fraction, mass-conservingly. `metric_regular` (custom fishnet) builds
a project-local grid of any cell size in a metric CRS; `raster_pixels` is an
explicit compatibility choice whose spatial support is tied to the selected
raster. Drafts saved before a default changed keep what they always ran on:
the fishnet (storage migration `global/0002`, Postgres `0017`), and the
canonical grid with `legacy_v0` (`global/0003`, Postgres `0018`), and legacy
GHSCI's grid with `legacy_v4_16` (`global/0004`, Postgres `0025`). Settings ›
Aggregation offers two choices, **Standard** (`legacy_grid`) and **Custom**
(`canonical`, with its cell size, the default); the fishnet and raster pixels are shown
only to a project that already uses them.

`street_network.profile` selects the routable mode. `sample_points` configures
only the specialised pedestrian/walkability support; it has no effect on the
generic grid accessibility origin set.
