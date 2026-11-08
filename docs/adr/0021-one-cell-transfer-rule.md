# 21. One rule moves every grid value into a boundary: the share of the cell inside it

- **Status:** Accepted — 2026-11-08. Nothing is built yet.
- **Deciders:** Rossano (owner)
- **Related:** [ADR 0020](0020-custom-area-grain.md) (custom areas);
  [`METHODOLOGY_DECISIONS.md`](../architecture/METHODOLOGY_DECISIONS.md), "A region's
  population counts its border cells by share" and "The default method is legacy GHSCI
  4.16" (both revisited here);
  [`methodology.py`](../../src/ghsci/indicators/methodology.py) `population_border_cells`;
  [`_grid_allocation.py`](../../src/ghsci/loaders/builtins/_grid_allocation.py)
  `population_shares`.

## Context

A grid value reaches a boundary — the city's analysis region or a user's custom area —
by several rules today, chosen measure by measure:

| Where | Rule today |
|---|---|
| `region_population`, regional `pop_*` under `legacy_v4_16` (the default) | every cell that touches the region, with all its people |
| the same under `legacy_v0` / `v1` | the share of the cell's people inside the region, measured on the source pixels (`population_shares`) |
| `area_population`, `area_pop_*` | the planar share of the cell's *area* inside the area, network CRS |
| `grid_dest_count_*` | `intersects` per cell: a point on a shared edge counts in both cells |
| `intersection_count` under legacy | sum of whole touching cells' counts |
| heat population density | the cell's centroid picks the 1 km square |

So the pieces do not add up. Las Palmas, legacy's own run: eight areas that tile the city
hold 374,937 people, the city 379,235 (+1.13%). The 739 border cells hold 4,313 people
who live outside the region. Even under `legacy_v0` the areas would not sum to the city,
because the city splits cells by population and the areas by area.

Two literature reviews (2026-11-06; summary under *Evidence*) find no source — statistical
agency, crosswalk producer or method paper — that counts a border unit whole in more than
one parent. Every one either splits it by fractional weights that sum to 1 (NHGIS, ABS,
Geocorr, `exactextract`, tobler) or gives it whole to exactly one parent by its
population-weighted centroid (ONS best-fit, LODES).

## Decision

1. **One rule: a grid value counts toward a boundary by the share of the cell inside
   it.** The region is one more boundary, not a special case, and custom areas are
   clipped to the region first (ADR 0020). The share is measured on the finest data the
   measure has:
   - for **people**, the share of the cell's people inside, read from the source
     population pixels (`population_shares`, generalised from the region to any
     boundary). On the default 100 m grid each cell *is* one GHS-POP pixel, so this is
     exactly the share of the cell's area; it differs only on coarser grids, where a
     1 km cell is 100 pixels and the boundary can be counted pixel by pixel (Las Palmas
     at 1 km: 11.9% of people would land in the sea under area alone);
   - for **land** (green cover, land share, density denominators), the share of the
     cell's area inside, geodesic, as `AnalysisRegionOverlap` measures it today.

   Both live in one table, {boundary, cell → share}, built once per phase. For a file
   that tiles the region, every cell's shares across the areas add up to its share of
   the region, so the areas add up to the city by construction.

2. **Every measure applies the share the same way**, by what it measures:

   | Measure | Examples | Formula (*s* = share, *P* = people) |
   |---|---|---|
   | people | `region_population`, `area_population` | Σ *s*·*P* |
   | population-weighted mean | `pop_*`, `area_pop_*`, walkability z-scores | Σ *s*·*P*·*x* / Σ *s*·*P* |
   | rate over land | green cover | Σ *s*·num / Σ *s*·den — never a mean of cell rates |
   | density | `pop_per_sqkm` | Σ *s*·*P* / area of the boundary |
   | point counts | destinations, intersections, sample points | the points themselves: nothing to split |

   A point on a shared edge goes to one boundary only, the one that `covers` it with the
   lowest id; the per-cell `grid_dest_count_*` follow the same one-owner rule.

3. **This is the default.** New projects default to
   Settings › Aggregation › Custom (the canonical grid, `legacy_v0`), whose
   `population_border_cells` is already `"share"`. This reverses the 2026-10-08 default.

4. **Legacy GHSCI 4.16 stays, opt-in, for parity only.** Settings › Aggregation › Standard
   keeps `legacy_v4_16` and its whole-cell city figures bit for bit, so published legacy
   series can still be reproduced. Under it custom areas keep ADR 0020's rule, and the
   UI and report say that the areas do not sum to the city and why. Existing projects keep
   the method they ran on; nothing is migrated.

5. **The missing area twins come from the table, not new rules:** the nine destination
   counts (point counts), green cover (area-based rate, needs `ndvi_valid_share` per
   cell), and the three walkability z-scores (population-weighted mean of the cell
   z-scores; linear, so equal to the z of the weighted mean against the same μ, σ).

6. **Percentages are clamped to their declared range after aggregation** (to [0, 100]
   when within 1e-9 of a bound), so a weighted mean of 100s is stored as 100, not
   100.00000000000004 flagged `suspect`. A larger excursion still fails validation.

## Consequences

- **Additivity is a test, not a hope.** For a file that tiles the region:
  Σ `area_population` = `region_population` within a relative tolerance pinned from the
  first Las Palmas run (floating point and exactextract coverage on densified edges;
  expected well under 1e-6), and the
  region's `pop_*` equals the people-weighted mean of the areas' `area_pop_*`. Both run
  on Las Palmas in CI.
- **Default figures move.** A new Las Palmas project reports about 376,000 people (375,998
  by pixel share on the source pixels; the canonical grid's figure is pinned when built),
  not legacy's 379,235. Comparison with published legacy needs
  Standard. This is the trade the 2026-10-08 decision made the other way.
- **Custom-area values change slightly** under the GHSCI method: the planar share in the
  network CRS becomes the table's share (identical in principle on 100 m cells; geodesic
  rather than planar, and pixel-based on coarser grids). Areas shipped 2026-11-04, so no published figures move.
- **Cost.** One exactextract pass per target over its boundary cells only (interior cells
  are 1 or 0). The table is computed once per phase and cached in the shared artifacts,
  as `_cell_shares` is today; the source raster is reopened from the loader's cached
  `source_path`.
- **Out of scope here:** the 10% `grid_cell_min_inside` filter and legacy's
  `touching_cells` counts (legacy-only, untouched); the urban-heat lattice steps
  (cell → 1 km square by centroid, a separate transfer to revisit); the Settings merge of
  Aggregation and Custom areas, and the report's area pages, which follow this.

## Evidence

- **Practice.** NHGIS crosswalks (block atoms, population/housing weights summing to 1;
  Schroeder 2017); ABS correspondences (population-weighted ratios); Geocorr `afact`;
  ONS best-fit (whole OA by population-weighted centroid); Eurostat GEOSTAT 2021
  (point-in-cell). None counts a unit whole in two parents. Rates and means are always
  rebuilt as weighted numerator ÷ weighted denominator (NHGIS forum guidance).
- **Methods.** Areal weighting (Goodchild & Lam 1980), volume preservation (Tobler 1979),
  dasymetric refinement (Mennis 2003; Zandbergen & Ignizio 2010, doi:10.1559/152304010792194985),
  review in Comber & Zeng 2019 (doi:10.1111/gec3.12465). `exactextract`'s `sum` and
  `weighted_mean` are exactly the formulas in decision 2; rasterstats warns that
  `all_touched` "may give severely biased results".
- **Las Palmas** (METHODOLOGY_DECISIONS.md): share 374,937 vs whole 379,235 on legacy's
  cells; 375,998 vs 379,222 on the source pixels.
- **Unverified:** primary pages of nhgis.org, Eurostat and the GHSL site were not
  reachable from the review session; those rows rest on search excerpts.
  Markakis et al. 2026 (IJGI 15:244, centroid vs area-proportional) was seen in snippets
  only and is not relied on.

## What would change our mind

A source population finer than the grid that the pixel share cannot use (building
footprints, address points) would measure the people share from that layer
instead: the same rule and table, a finer share. Nothing found makes whole-cell counting the more
accurate count.
