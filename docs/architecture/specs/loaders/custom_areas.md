---
loader_class: CustomAreasLoader
module: ghsci.loaders.builtins.custom_areas
integration_role: custom_areas
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [region, raster_grid]
optional_upstream_loaders: []
produces_feature_types: [custom_area]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: CustomAreasLoaderParams
parameters_fields:
  [
    feature_type_id,
    layer,
    metric_crs,
    name_column,
    planar_area,
    population_border_cells,
    population_sha256,
    region_record_ref,
    source_crs,
    source_path,
    where,
  ]
expectation_set: CustomAreasExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# CustomAreasLoader specification

## 1. Purpose

`CustomAreasLoader` turns one uploaded file of polygons (school districts, suburbs,
census tracts) into `custom_area` features, the fourth result grain. See
[ADR 0020](../../../adr/0020-custom-area-grain.md).

## 2. Identity

- **Integration role** — `custom_areas`
- **Provider** — `derived` (reads the uploaded file during `derive`)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `region`, `raster_grid` (its cells, their `population_total`
  and `population_share_basis`)
- **Optional upstreams** — none
- **Read by** — `greenness`, which lists this role as an optional upstream and measures
  each area's `green_share` on the pixels (ADR 0021); a change to the areas reruns it.
- **Produces** — `custom_area` features, in EPSG:4326, clipped to the analysis region.
  No relationships and no observations.
- **Runs when** — the project's `custom_areas` section is set. The data source is
  registered with the `custom` role, as the other derived chain links. Without the
  section, provisioning retires any `custom_area` features an earlier run wrote.

## 3. Configuration parameters

`CustomAreasLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The resolver sets
them from the `custom_areas` section and the methodology.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `source_path` | `str` | — | always | The staged copy of the uploaded file. Out of the reuse key: the bytes are in `source_fingerprint`. |
| `name_column` | `str \| None` | `None` | — | Column holding each area's name. `None` numbers the areas in file order. |
| `layer` | `str \| None` | `None` | — | Layer to read. Only layers with shapes count: `None` reads the file's only such layer, so a file whose other layers are attribute tables (QGIS's `layer_styles`) reads its one spatial layer; a file with several spatial layers is refused. |
| `where` | `str \| None` | `None` | — | Filter on the file's rows (the region file's safe grammar). |
| `source_crs` | `str` | `"EPSG:4326"` | — | Coordinate system of a file that states none. |
| `feature_type_id` | `str` | — | always | The provisioned `custom_area` feature type. |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region the areas are clipped to. |
| `planar_area` | `bool` | `false` | — | Stamp `planar_area_km2` and `planar_area_crs` on each area, as `RegionLoader` stamps the region. Set under a methodology whose `region_area` is `planar`. |
| `metric_crs` | `str \| None` | `None` | always (set by the resolver) | The project's metric CRS, in which the overlap widths (`file_overlaps`) and `planar_area` are measured, as the preview measures them; `None` (no metric CRS in the project) reads the run's from the region (`metric_crs`). |
| `population_border_cells` | `"share" \| "whole"` | — | always (set by the resolver) | The methodology's `population_border_cells`. Under `share` each area stores its cells' shares (step 6); under `whole` it stores none, since the kernels share cells by planar area. |
| `population_sha256` | `str \| None` | `None` | — | Under `share`, the digest of the raster the grid read in this apply, copied by `resolve_runtime_params` from the grid's run result (`source_content_sha256`); nothing is fetched or hashed. A param, so it is in the reuse key: the grid can store identical rows from a raster whose bytes changed. |

## 4. Behavior

The single `derive` step:

1. Read the file through the region file's reader (`read_vector_features`): the
   `layer` (the file's only one when unset), the rows `where` selects, in the CRS the
   file states or, when it states none, in `source_crs`, reprojected to EPSG:4326.
2. Make each row's geometry valid and reduce it to its polygons. A row with none is
   skipped and counted.
3. Clip each polygon to the analysis region. An area outside it, or touching it only
   along an edge, is skipped and counted. The clipped edges then follow the region's
   line (`_on_region_line`): the region's vertices that lie on them (within 1e-9°) are
   added, and the other edges are cut to at most 0.01° as the region's are
   (`densify_region`). So a point on the region's side is not left in a strip between
   the two outlines in the metric CRS.
4. Name each area from `name_column`, or `Area <row + 1>` where that is empty or unset.
5. Write one feature per remaining polygon, `source_record_ref = "area:<row>"`, with the
   attributes `analysed_share` (clipped area over the area as uploaded, both geodesic) and
   `file_overlaps` (see below).
6. Under `population_border_cells = "share"` only, stamp `cell_area_shares` and
   `cell_people_shares` on each area (ADR 0021): `{cell id: share}` for every grid cell
   with a share above 0, keys sorted. On the stored cell footprints: the geodesic share
   of the cell's area, and the share of its people on the source pixels, measured by
   `pieces_population`, the call that measures each cell's region share. Every area's
   pieces of the cells it splits (with people, on cells whose
   `population_share_basis` is `pixels`) go to one `pieces_population` call over the
   raster the grid read (`source_path` from the grid's resolved params); the raster is
   opened only when there is such a piece. Other cells take the area share for people.
   So for areas that tile the region, each cell's shares add up to its region shares.
   Under `share` the indicators refuse an area without them (`_stored_shares`), so
   areas stored without them raise until this loader runs again. A cell a scenario
   adds has no stored share and is not counted; compute its share when scenarios open.

`file_overlaps` (`FILE_OVERLAPS_ATTRIBUTE`) is true on every area when some pair of the
clipped areas overlaps (`overlapping_areas`): the polygonal part of the pair's intersection,
projected to the metric CRS, has an area and a mean width
`2 × area ÷ perimeter` (holes included) above `OVERLAP_MIN_WIDTH_M` (10 m). Pairs that
only touch never count. A pair of identical areas (`shapely.equals`) always counts,
however thin: geometry cannot tell them apart, so the seeded draw would depend on row
order. A strip left by neighbours digitised a few metres apart is that
thin however long the edge, so such a file still tiles; a nested area is as wide as
itself, so it overlaps. The indicators read it to count destinations and intersections
once (no overlap) or in every area that covers them (`_area_point_counts`).

`details_json` records `areas`, `skipped_no_polygon`, `skipped_outside_region` and
`file_overlaps`.

**Why no relationship rows.** A grid cell can sit in several areas and containment is
one parent per child: a cell→area edge would retire the cell→region edge. An area→region
edge would reach the region's scenario rollups, which read every containment edge
whatever its child type, as a cell with no people. The indicators resolve membership
from geometry when they run (`indicators/builtins/custom_areas.py`).

**Clipped once.** A scenario that replaced the region would keep areas clipped to the old
one. Scenario runs are refused today (`CreateWorkflowRequest`); clip in the kernels when
they open.

## 5. Validation & expectations

`CustomAreasExpectations.expected_min_features = 1`: `derive` writes at least one area
or raises.

## 6. Error conditions

Each message starts `CustomAreasLoader: `, which `diagnostics.py` maps to
`custom_areas_source_invalid`, so the failure links to Settings › Study area, where the file and its options (layer, filter, coordinate system) are set.

- The file cannot be read as a file of areas (GDAL cannot open it). Any other failure to read it says "The file could not be read" with the cause, and is logged.
- The file has several layers with shapes and `layer` is unset, `layer` is not one of the file's layers, or the file has none. The message names the layers with shapes (or "none").
- The file, or the chosen layer, has no shapes: it is a table of attributes only.
- `where` is not a safe column comparison, names a column the file does not have (the message lists the columns), compares a column with a value of another type, is not a true/false condition (a bare column, or an operand of `and` / `or` / `not` / `&` / `|` / `~` that is not a comparison or a boolean column; the message names it — `&` / `|` are read as pandas reads them, so `a == 1 & b == 2` is `(a == 1) & (b == 2)`), spans more than one line, tests `in` a list of one column (write `==`), is nested more than 470 deep (too long), or matches no rows. The region file's reader and the upload word each refusal from one table (`WHERE_MESSAGES` in `ghsci.roi._where`).
- `source_crs` is not a coordinate system that is known.
- The file states no coordinate system and its coordinates are not valid in `source_crs`, or it states one its coordinates are not in. The message points to the coordinate system option under Advanced.
- `name_column` is not a column of the file. The message lists the columns.
- The file has no polygons.
- No area touches the study region, usually a wrong CRS or the wrong city's file.

A file with an unsupported extension is refused before the run, at
`ensure_single_file_vector_upload`.

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| One file, optional name column, clipped to the region | Shipped |
| Several named files | Planned, on demand |
| `clip: false`, `aggregate_within_distance`, `weight`, `area_weighted: false`, `join`, `keep_columns`, `OSM:` polygons, area-from-area | Not built; legacy options left out of the first version |

## 8. References

- [ADR 0020](../../../adr/0020-custom-area-grain.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- Legacy: `process/subprocesses/_12_aggregation.py` `custom_aggregation`, branch
  `cycling-2025`
