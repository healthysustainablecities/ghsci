# 20. Custom areas are a grain whose members come from geometry, not containment

- **Status:** Accepted — 2026-11-04.
- **Deciders:** Rossano (owner)
- **Related:** [`specs/loaders/custom_areas.md`](../architecture/specs/loaders/custom_areas.md);
  [`11_INDICATOR_CATALOG.md`](../architecture/11_INDICATOR_CATALOG.md);
  legacy `_12_aggregation.py` `custom_aggregation`, branch `cycling-2025`.

## Context

Legacy GHSCI computes its indicators for user polygons, such as school districts or
suburbs (`custom_aggregations:`). GHSCI's three grains nest: a sample point has one grid
cell, a grid cell one region. Areas do not nest. A cell can sit in several areas, each
with its own share, and polygons in one file can overlap.

The existing grains are built on `spatial_containment` edges, so edges were the first
idea. They cannot carry this:

- Containment is one parent per child. Writing a cell→area edge retires the cell→region
  edge (`_bulk_handle_one_kind`), which empties the region grain.
- An area→region edge breaks the region too. Under a scenario the containment read does
  not filter by child type, so the area reaches `region_population` as a cell with no
  people, and it raises.

## Decision

1. **`custom_area` is a feature type with no relationship rows.** A new
   `CustomAreasLoader` writes the polygons, clipped to the analysis region.
2. **Membership is resolved from geometry when an indicator runs,** inside one family
   module, once per phase through the run's shared artifacts. A cell's share is
   `area(cell ∩ area) / area(cell)`, planar in the network's metric CRS, capped at 1.
3. **The weight rules hold through one path.** `area_pop_*` calls
   `grouped_population_weighted_mean` once per area with the shares as multiplier.
4. **Each formula has its own slug:** population-weighted from the grid (`area_pop_*`),
   the mean of sample points inside (`area_pct_access_500m_*`, `area_local_*`), and the
   basics.
5. **A map colours only per-person and per-km² figures** (`AREA_TWINS`), with a colour
   meaning the same thing for any number of areas: percentages on the city map's 0-100
   ruler, the rest in five equal bands between the lowest area and the highest. Where a
   file's polygons overlap the map draws outlines, because stacked fills blend into a
   colour the legend does not have.
6. **Read through one route.** `GET …/area-summary` is GeoJSON with every figure in the
   feature's properties. The areas paint from it directly, not from tiles: the grid's
   pyramid exists for hundreds of thousands of cells, and a file of areas has no such
   problem.

## Consequences

- No migration, and no change to the resolver, the rollup SQL or `_weights.py`, so the
  three existing grains cannot move. Las Palmas confirms it to the bit.
- Scenario cells reach the kernels through the same inputs, with no edge to maintain.
  Under the share rule ([ADR 0021](0021-one-cell-transfer-rule.md)) a scenario-added
  cell has no stored share, so it is not counted in the areas; compute its share when
  scenarios open. A scenario that replaced the region would also keep areas clipped to
  the old one. Scenario runs are refused today (`CreateWorkflowRequest`).
- `area_population` under `legacy_v4_16` counts every overlapping cell. Legacy stops at
  the cells of its grid table, those at least a tenth inside with a sample point. Tiled
  areas do not sum exactly to `region_population`, which uses pixel shares, or whole
  border cells under `legacy_v4_16`. (Revisited 2026-11-08, [ADR 0021](0021-one-cell-transfer-rule.md):
  under the GHSCI method, now the default again, areas use the region's own shares and
  tiled areas add up to it; under `legacy_v4_16` they still do not, and the area summary
  says so with `adds_up_to_region`.)
- A change to the area file alone rebuilds the rowless sample-point values for the means.
  About 0.4 s per distance on Las Palmas.
- An area with very few residents paints at full strength. The list and hover show its
  people. There is no floor because there is no defensible number for one yet.
- `aggregation.method="zones"` (`settings/aggregation.py`) stays a different idea: zones
  as the analysis lattice itself, replacing the grid. This grain reports on top of it.

## Alternatives considered

- **A new many-to-many relationship kind with the share on the edge.** Works, and costs
  most: DuckDB cannot alter the kind's CHECK, so the table is rebuilt; `_group_rows_by_parent`,
  the weighted pushdown and its Python twin all assume one parent; and scenario edits
  must keep the edges up to date, which `add_grid_cell` does not. Worth reopening only if
  something outside the kernels needs to query the pairs.
- **A new `AreaOverlapInput` kind in the IDL.** The same result with more resolver code.
- **Tiles for the choropleth.** A non-pyramid branch in both engines' tile routes, for a
  layer small enough to send whole.

## Amended 2026-11-11: custom areas as a "Results by" choice

The grain is unchanged. What changed is how a project chooses it, how its file is read,
and what the report draws.

- **Results by.** `custom_areas.report_by_areas` (default `false`, no migration) says
  the project's results are shown by its areas. In Settings the Custom areas page is
  merged into Aggregation as "Results by": the grid or the areas. The figures are
  measured on the grid either way. The Analysis page opens on the Areas panel when the
  project reports by them.
- **File options.** `custom_areas.layer`, `where` and `source_crs` default to `None`. A
  file with several layers and no `layer` is refused, and the message names the layers.
  A file that states no coordinate system is read in `source_crs`, else the project's
  `default_source_crs`, else EPSG:4326; before, it was refused. The three options enter
  the loader's canonical params, so a project that already has a file runs the
  custom-areas loader once more after the upgrade. Its stored output is the same
  except in one case: the project's `metric_crs` is now always passed to the loader, so
  a project with a `metric_crs` and a region area not in a planar CRS measures overlap
  widths in that CRS, where it used to use the automatic UTM zone. A pair near the 10 m
  overlap threshold can flip, and with it `file_overlaps` and how points on shared edges
  are counted.
  `report_by_areas` is not a loader param, since it changes no figure.
- **Preview.** `POST /api/v1/custom-areas/preview` reads a file over the draft region
  as a run would and returns the areas, the rows it skipped and why, and whether they
  overlap, before anything is saved. Bad files raise `RegionResolutionError` (400), as the
  region preview does, and the two previews share their staging and cache code.
- **Report.** When the project reports by areas and the snapshot has areas, the report
  draws its nine maps by area (`AREA_MAPS` in `indicators/builtins/custom_areas.py`), each area edged in
  white so neighbours of one colour stay apart, and the About these figures page gains an Areas note saying
  whether the areas' residents add up to the city's, and if not why (`areas_shortfall`).
  Overlapping areas are drawn as black outlines only, without a colour bar, and a note takes
  the bar's place, as the Analysis page draws them: stacked fills would hide the areas underneath
  or blend into colours the scale does not have. An
  area with no value is filled in a neutral no-data grey (`NO_DATA_FILL`), and the Areas note
  explains the grey; a grid map still leaves a cell
  with no value unfilled. A
  density map by area is each area's gross density, so it carries no neighbourhood
  target and is titled per km² of each area. Heat vulnerability and the access maps by
  area are shares of the area's people, their ticks percentages. The
  snapshot now carries the `custom_area` table (`custom_area.parquet`) with its
  `file_overlaps` flag. A project that does not report by areas renders the report it
  did before.
- **One adds-up rule.** The area summary, the report and the Analysis page all use
  `areas_add_up`: the areas' people equal the city's within a relative 1e-6.
- **New indicator.** `area_pop_all_cities_walkability`, the population-weighted mean of
  the cells' walkability relative to 25 cities, so the report's walkability map can be
  drawn by area.
