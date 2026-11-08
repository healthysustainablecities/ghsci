# 21. One rule moves every grid value into a boundary: the share of the cell inside it

- **Status:** Accepted — 2026-11-08. Built on branch design/one-cell-transfer-rule.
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
   lowest id; the per-cell `grid_dest_count_*` follow the same one-owner rule. Who owns
   a point follows the methodology (Ruling 16): under `population_border_cells ==
   "whole"` (legacy GHSCI 4.16) the grid cells and the custom areas keep `intersects`,
   ADR 0020's rule, so a point on an edge areas share counts in each of them. The
   region's own `intersection_count` keeps `contains` (Ruling 17): an intersection
   lying exactly on the region's outer boundary is counted by the area it lies on
   (`covers`) but not by the region, so Σ `area_intersection_count` can exceed the
   region's count by such points.

3. **This is the default.** New projects default to
   Settings › Aggregation › Custom (the canonical grid, `legacy_v0`), whose
   `population_border_cells` is already `"share"`. This reverses the 2026-10-08 default.

4. **Legacy GHSCI 4.16 stays, opt-in, for parity only.** Settings › Aggregation › Standard
   keeps `legacy_v4_16` and its whole-cell city figures bit for bit, so published legacy
   series can still be reproduced. Under it custom areas keep ADR 0020's rule, for
   people (planar area share) and for points (`intersects`, Ruling 16). Whether a
   project's areas add up to the city is in the API: the area summary's
   `adds_up_to_region`, true only under the share rule, for a file whose areas do not
   overlap, cover the region (their analysed area within a relative 1e-3 of the
   region's, Ruling 18) and carry stored shares. Saying so in the UI and the report,
   and why, is a follow-up. Existing projects keep the method they ran on; nothing is
   migrated.

5. **The missing area twins come from the table, not new rules:** the nine destination
   counts (point counts), green cover (area-based rate, needs `ndvi_valid_share` per
   cell), and the three walkability z-scores (population-weighted mean of the cell
   z-scores; linear, so equal to the z of the weighted mean against the same μ, σ).

6. **Values are snapped to their declared range when written** (`snap_to_bounds`): a
   value outside `valid_min`/`valid_max` by at most 1e-9 × max(1, |bound|) is stored as
   the bound, so a weighted mean of 100s is stored as 100, not 100.00000000000004
   flagged `suspect`. A larger excursion is still flagged. It applies to every
   indicator with a bound, under every methodology, legacy runs included.

## Consequences

- **Additivity is a test, not a hope.** For a file that tiles the region:
  Σ `area_population` = `region_population` within a relative tolerance, and the
  region's `pop_*` equals the people-weighted mean of the areas' `area_pop_*`. Both run
  in CI on a synthetic city (`tests/integration/test_custom_areas_add_up.py`, marker
  `pipeline`, on DuckDB and Postgres): an irregular pentagon at Las Palmas latitude, a
  population raster on GHS-POP's grid 50 m off its phase, a street lattice, and an
  8-area 4 × 2 tiling, through the real resolver, loaders and kernels. The largest
  relative gap observed is 3.05e-9 (people; 4.4e-11 on the access mean), so the test's
  `REL_TOL` is 3.1e-8. The gap comes from the cells an area edge cuts: their
  exactextract coverage pieces sum to 1 within about 5e-7 each. The areas' destination
  counts add up to the region's exactly.
- **Default figures move.** Legacy's Las Palmas 2025 inputs (the bundled reference
  example) run through the real loaders and kernels on 2026-11-08: on the new defaults
  (`legacy_v0`, canonical 100 m grid) the city has 375,997.86 people and 10,104.59 per
  km²; on `legacy_v4_16` with `legacy_grid` 379,235 and 10,192, legacy's figures. An
  8-area file tiling the region (its bbox cut 4 × 2, clipped) holds 375,997.86 people
  under the defaults, a relative gap of 7.3e-12 to the city's. Comparison with
  published legacy needs Standard. This is the trade the 2026-10-08 decision made the
  other way. (A one-off check, not a CI test: Sentinel-2 green space left out, which
  needs the network.)
- **Custom-area values change slightly** under the GHSCI method: the planar share in the
  network CRS becomes the table's share (identical in principle on 100 m cells; geodesic
  rather than planar, and pixel-based on coarser grids). Areas shipped 2026-11-04, so no published figures move.
- **Cost.** One exactextract pass per target over its boundary cells only (interior cells
  are 1 or 0). The loader computes the shares once and stores them on each area
  (`cell_people_shares`, `cell_area_shares`); the kernels read them. To read the source
  raster the custom-areas loader re-resolves the population params as the grid does
  (`resolve_runtime_params`); for a fetched raster the fetch cache makes that a read of
  the file the grid already downloaded, not a second download.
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
