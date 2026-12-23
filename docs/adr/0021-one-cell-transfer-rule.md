# 21. One rule moves every grid value into a boundary: the share of the cell inside it

- **Status:** Accepted — 2026-11-08. Built on branch design/one-cell-transfer-rule.
- **Deciders:** Rossano (owner)
- **Related:** [ADR 0020](0020-custom-area-grain.md) (custom areas);
  [`METHODOLOGY_DECISIONS.md`](../architecture/METHODOLOGY_DECISIONS.md), "A region's
  population counts its border cells by share" and "The default method is legacy GHSCI
  4.16" (both revisited here);
  [`methodology.py`](../../src/ghsci/indicators/methodology.py) `population_border_cells`
  and `grid_point_ownership`;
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
| `grid_dest_count_*` (retired 2026-12) | `intersects` per cell: a point on a shared edge counts in both cells |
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
     boundary). For a cell of more than one pixel the share is P(cell ∩ boundary) ÷
     P(cell), both measured on the source pixels in one `pieces_population` call; the
     denominator is the people the pixels put on the cell's footprint, not the value
     stored on the cell, so a stored value that was rounded or allocated differently
     cannot push the share above 1 (`population_shares`, `loaders/builtins/custom_areas._cell_shares`). The stored
     value only decides which cells hold people. On the default 100 m grid each cell *is* one GHS-POP pixel, so this is
     exactly the share of the cell's area; it differs only on coarser grids, where a
     1 km cell is 100 pixels and the boundary can be counted pixel by pixel (Las Palmas
     at 1 km: 11.9% of people would land in the sea under area alone);
   - for **land** (land share, density denominators), the share of the cell's area
     inside, geodesic, as `AnalysisRegionOverlap` measures it today.

   Green cover is not a cell share at all: `GreennessLoader` measures it on the
   Sentinel-2 pixels over each boundary (decision 5).

   Both live in one table, {boundary, cell → share}, built once per phase. For a file
   that tiles the region, every cell's shares across the areas add up to its share of
   the region, so the areas add up to the city by construction.

2. **Every measure applies the share the same way**, by what it measures:

   | Measure | Examples | Formula (*s* = share, *P* = people) |
   |---|---|---|
   | people | `region_population`, `area_population` | Σ *s*·*P* |
   | population-weighted mean | `pop_*`, `area_pop_*`, walkability z-scores | Σ *s*·*P*·*x* / Σ *s*·*P* |
   | rate over land | `green_cover_pct`, `area_green_cover_pct` | the share of the boundary's valid pixels at or above the threshold, from one zonal pass over the pixels (`GreennessLoader`, decision 5) — never a mean of cell rates |
   | density | `pop_per_sqkm` | Σ *s*·*P* / area of the boundary |
   | point counts | destinations, intersections, sample points | the points themselves: nothing to split |

   **A point is not split, so no methodology share applies to it.** A point counts once
   unless the file's areas overlap. When it lies on an edge that boundaries share,
   `one_owner` draws one of them: among the polygons that `covers` the point it picks
   one by a hash (blake2b, seed `ghsci/adr-0021/point-tie`) of the point's coordinates;
   the candidates are first ordered by a hash of their geometry (WKB), never by id or
   input order, so the same file re-uploaded, or with its rows reordered, gives the same
   counts. The draw is unbiased in expectation (each of k candidates gets 1/k of the
   tied points), it is an integer, and it needs no neighbour or other state.
   `owned_counts` is the number of points `one_owner` gives each polygon.

   **Custom-area counts follow the file** (`_area_point_counts`). The loader stamps
   `file_overlaps` on every area (`FILE_OVERLAPS_ATTRIBUTE`, set by `overlapping_areas`).
   If it is false, destination and intersection counts are `owned_counts`: each point
   once, so a file that tiles the region adds up to the city. If it is true on any area,
   they are `points_per_polygon(..., predicate="covers")`: a point counts in every area
   that touches it, so a district and each of its barrios count the points on their
   edges. `point_owners`, which split a point between overlapping areas by interior and
   edge, is gone. The test is per pair of areas (`overlapping_areas`): the polygonal parts
   of their intersection, projected to the metric CRS, must have a mean width
   `2 × area ÷ perimeter` above `OVERLAP_MIN_WIDTH_M` (10 m); pairs that only touch never
   count; a pair of identical areas (`shapely.equals`) always overlaps, because
   geometry cannot tell them apart and the seeded draw would depend on row order. The
   reason for the width: two neighbours digitised a few metres apart along a
   shared edge leave a strip that thin however long the edge, so they still tile; a
   nested area is as wide as itself, whatever its size beside the file, so it overlaps.
   Sample-point averages (`area_local_*`) are the exception: a
   mean is not a count, so `_points_in_areas` keeps a sample point on a shared edge in
   every area that `covers` it, in any file, and `area_sample_point_count` is that same
   set.

   | Figure | `"share"` (GHSCI method) | `"whole"` (legacy GHSCI 4.16) |
   |---|---|---|
   | area destination / intersection counts | `owned_counts`, or `covers` in a file that overlaps | the same |
   | area sample-point averages and count | `covers` | `covers` |
   | grid destination counts | `one_owner` | `intersects` (unchanged) |
   | grid intersection counts | `one_owner` | `cell_intersection_counts` (unchanged) |
   | region intersection count | `covers` | `touching_cells` (unchanged) |
   | region destination / sample-point counts | unchanged (`intersects` ≡ `covers` for points) | unchanged |

   The grid's rule is its own methodology field, `grid_point_ownership`: `one_owner` (a
   point on the edge of two cells counts in one, by the draw; `legacy_v0` and `v1`) or
   `legacy_predicates` (legacy's `ST_Intersects` for destinations, every touching cell,
   and `ST_Contains` for intersections, neither cell; `legacy_v4_16`). It is read in
   `_grid_destinations` and `_grid_intersections`, so it is no longer inferred from
   `population_border_cells`. `population_border_cells` governs the region's population
   and density, the regional population-weighted means, the source of a custom area's
   shares (stored shares, `"share"`, or planar, `"whole"`), and whether the custom-areas
   loader stores shares at all. The areas' points follow the file, not the methodology.

3. **This is the default.** New projects default to
   Settings › Aggregation › Custom (the canonical grid, `legacy_v0`), whose
   `population_border_cells` is already `"share"`. This reverses the 2026-10-08 default.
   *Amended 2026-12-23:* projects created in the app start on Standard with legacy's
   sample-point filters, to continue the legacy series first; the backend default is
   unchanged. See METHODOLOGY_DECISIONS.md, "The default method is legacy GHSCI 4.16".

4. **Legacy GHSCI 4.16 stays, for parity** (opt-in until the 2026-12-23 amendment above). Settings › Aggregation › Standard
   keeps `legacy_v4_16` and its whole-cell city figures bit for bit, so published legacy
   series can still be reproduced. The one exception is decision 6: a value outside a
   declared bound by at most 1e-9 × max(1, |bound|) is stored at the bound
   (`snap_to_bounds`, through `bounds_gate`), under this method too. Under it custom areas keep ADR 0020's rule, for
   people (planar area share), the loader storing no shares; their points follow the rule above.
   Whether a project's areas add up to the city is read from the results, not inferred
   from the method or the file: the area summary's `adds_up_to_region` (`areas_add_up`) is
   true when Σ `area_population` equals `region_population` within a relative 1e-6
   (`ADDS_UP_RELATIVE_TOLERANCE`), and false before either has been computed. The region
   figure comes from `region_value`, the reader the city summary uses too. It is a
   check on people: a file that overlaps, or leaves out part of the city where people
   live, is false; overlaps or gaps where nobody lives do not show in it. Saying so in the UI and the report, and why, is a
   follow-up. Existing projects keep the method they ran on: migrations `global/0004`
   (storage) and Postgres `0025` pin every draft that has no `methodology` key to
   `legacy_v4_16`, and every draft with no `aggregation` key and no
   pre-`aggregation` `population` grid keys to `legacy_grid` (a key that is present,
   even null, is left alone), so the new default reaches only new projects.
   `global/0003` / Postgres `0018` had pinned earlier keyless drafts to `legacy_v0`
   on `canonical`.

5. **The missing area twins come from the table, not new rules:** the nine destination
   counts (point counts), green cover, and the three walkability z-scores
   (population-weighted mean of the cell z-scores; linear, so equal to the z of the
   weighted mean against the same μ, σ). Green cover is measured on the pixels, as the
   region's is: `GreennessLoader` declares `custom_areas` an optional upstream
   (`optional_upstream_loaders`; `upstream_roles` is the rule) and adds each area to
   the zonal pass it already makes over the open spaces, the cells and the region, so
   an area's `green_share` is the share of its valid pixels at or above the threshold.
   `area_green_cover_pct` reads that observation, 100 times it. A run without the areas
   (no file, or the loader failed) is not blocked and writes nothing on them. Because
   the areas are in the loader's reuse key when present, a changed area file reruns the
   green-space step.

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
  exactextract coverage pieces sum to 1 within about 5e-7 each. The summary's own
  tolerance, a relative 1e-6, sits above that gap (about 300 times the largest observed).
  The areas' destination counts add up to the region's exactly under both methodologies
  (`owned_counts`, the fixture's file not overlapping), and the intersection counts under the GHSCI method: the fixture
  puts destinations and intersections exactly on shared edges and on the region's
  boundary, so a tie is exercised rather than assumed.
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
- **Counts on an edge move, under both methodologies.** An area's destination or
  intersection count now counts a point on a shared edge in one area (`owned_counts`), or in each area that
  `covers` it when the file's areas overlap (`_area_point_counts`);
  an area's sample-point count and means keep it in each area that `covers` it
  (`_points_in_areas`), so Σ `area_sample_point_count` can exceed the city's count by
  the sample points on shared edges. Under the GHSCI method `grid_dest_count_*` and
  `grid_intersection_count` count such a point in one cell (`one_owner`), and the
  region's `intersection_count` counts one on its boundary (`covers`, where it used
  `contains`). Legacy GHSCI 4.16 keeps `intersects`, `ST_Contains` and `touching_cells`
  for its grid and region figures.
- **Two edge cases stay as they were, so two figures treat the same point differently.**
  The sample-point to grid-cell assignment in `grid_accessibility.py` (`covered_by`,
  lowest cell index) is untouched, and so is its loader-side twin, `_covering_cells` in
  `loaders/builtins/sample_point.py`; they also feed legacy-parity figures. The walkability
  neighbourhood intersection density (`_build_density_node_attrs` in `accessibility.py`,
  through `cell_intersection_counts`) keeps legacy's `ST_Contains`. Under the GHSCI method `grid_intersection_count`
  (one owner) and `local_nh_intersection_density` (`contains`) therefore treat an
  intersection exactly on a cell edge differently.
- **Areas stored before this change have no stored shares, and the area indicators
  raise on them** (`_stored_shares`: "re-run the custom areas loader") until the loader
  runs again. Under the GHSCI method the loader writes the shares; under `legacy_v4_16`
  it writes none and the kernels use the planar share (`population_border_cells` is a
  required param). The loader has no `population` parameter and `file_covers_region` is
  gone.
- **One recompute, accepted.** Editing the loaders and `_grid_allocation.py` changes the
  code identities, and the new `grid_point_ownership` field changes `policy_sha256`, so
  every loader and indicator of every project recomputes once on the next apply;
  consumers still reuse wherever the stored rows are identical.
- **Green space.** A year in which nothing is found (no scene, or no clear pixel on any
  open space, cell or the region) retires every `green_share`, the areas' included,
  because retirement is by attribute key (`_nothing_found`). Only a successful run
  without `custom_areas` leaves the areas' earlier values current. The areas never
  decide the no-clear-pixel outcome: it is tested on the open spaces, cells and region
  alone, so the same year gives the same outcome with or without an area file.
- **Scenario cells.** Under `"share"` a scenario-added cell has no stored share, so it
  is not counted in the areas; compute its share when scenarios open. Scenario runs are
  refused today (`CreateWorkflowRequest`).
- **Cost.** One exactextract pass per target over its boundary cells only (interior cells
  are 1 or 0). The loader computes the shares once and stores them on each area
  (`cell_people_shares`, `cell_area_shares`); the kernels read them. The custom-areas
  loader does not resolve the population raster itself: `loaders/builtins/custom_areas._cell_shares` reads the grid's
  resolved params (`LoaderRunResult.params`) for the raster path, and
  `resolve_runtime_params` copies the grid's `LoaderRunResult.source_content_sha256`
  into the loader's own `population_sha256` param, so a raster whose bytes changed
  reruns the areas even when the grid's rows are identical. Nothing is fetched or
  hashed. The raster is opened only when some cell is split by an area, has people and
  is a pixel-basis cell; all such pieces, of every area, go through one
  `pieces_population` call, the function the region's border cells use (it replaces
  `boundary_shares`). When no piece reaches the raster it returns `None` and the area
  shares stand, for the region (`population_shares`) and the areas alike. The
  orchestrator's download rows wait for required upstreams only (`upstream_loaders`
  in `build_apply_dag`), so a failed optional upstream no longer skips a required
  download.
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
- **Points exactly on a shared edge** (Las Palmas 2025, 13 OSM admin-level-9 barrios,
  2026-11-10): 0 of 4,331 intersections, 1 of 2,544 destinations and 135 of 32,510
  sample points lie exactly on an edge two barrios share; for Fincas Unidas, up to 18%
  of its sample points. Intersections and destinations are rarely on an edge, so the
  tie-break moves their counts by a unit at most; sample points are on one in 135 of
  32,510 cases overall and up to 18% of one barrio's, so
  their averages keep them in every area they touch (`_points_in_areas`).

## What would change our mind

A source population finer than the grid that the pixel share cannot use (building
footprints, address points) would measure the people share from that layer
instead: the same rule and table, a finer share. Nothing found makes whole-cell counting the more
accurate count.
