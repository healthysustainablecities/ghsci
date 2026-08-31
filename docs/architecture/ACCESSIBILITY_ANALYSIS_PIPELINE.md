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
   `population_total × analysis_region_overlap_fraction`; a grid result does not
   read population.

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
immutable structures. Each producer copies only the native routing graph before
adding its temporary super-source.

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

## Configuration

New projects default to a 100 m `metric_regular` grid. Population counts are
allocated fractionally and mass-conservingly. `canonical` remains available
when a governed global lattice is required; `raster_pixels` is an explicit
compatibility choice whose spatial support is tied to the selected raster.

`street_network.profile` selects the routable mode. `sample_points` configures
only the specialised pedestrian/walkability support; it has no effect on the
generic grid accessibility origin set.
