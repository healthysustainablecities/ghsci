# Custom areas as a "Results by" choice — design

**Date:** 2026-11-11 · **Owner:** Rossano · **Builds on:** ADR 0020 (custom areas), ADR 0021 (one cell transfer rule), branch `design/one-cell-transfer-rule` (PR #902).

## Intent

A project reports its results either by the grid or by the user's own areas. Today custom areas live on their own Settings page, cannot be inspected before a run, and appear only in the Analysis Areas panel; the report ignores them. After this change:

- one Settings page decides how results are reported, and shows the uploaded areas on a map before anything runs;
- a project reporting by areas opens the Analysis page on its areas (the grid stays one click away) and gets a report whose indicator maps are coloured by area;
- when the areas do not add up to the city, the Areas panel and the report say so and why.

**Success:** a user uploads a district file, sees the districts, picks the name column, chooses "Custom areas", runs, and gets an Analysis view and a report by district — with no code path that previews a file differently from how the run reads it, and no code duplicated between the region and custom-area previews.

## Owner decisions (2026-11-11)

1. One Settings page (approach A): a "Results by" choice — Grid (default) or Custom areas. The grid stays configured and visible: the areas are computed from it.
2. Reporting by areas makes the Analysis page open on areas; the grid results stay available, not hidden.
3. The report keeps legacy's pages and layout. When reporting by areas, its nine indicator maps colour each area instead of each cell.
4. Map values for areas: the existing area figures; for walkability the residents' (population-weighted) average of the 25-city walkability (new area indicator); for population and intersection density the area's own people and intersections per km².
5. The uploaded file is inspected on a map in Settings before a run.
6. Maximise reuse: the custom-area upload, file reading, checks and preview reuse the region's; `POST /api/v1/custom-areas/preview` and `POST /api/v1/regions/preview` share their staging, caching and error handling — no duplicated code.

## 1. Configuration

`CustomAreasConfig` (`src/ghsci/settings/custom_areas.py`) gains:

- `report_by_areas: bool = False` — whether results are reported by these areas. Default False, so every existing project with a file keeps reporting by grid until the user chooses areas. No migration (an absent key reads as False).
- `layer: str | None = None`, `where: str | None = None`, `source_crs: str | None = None` — the same file options the region's `RegionFromFile` has, read by the same reader (§3). Absent keeps today's behaviour, except that a file without CRS metadata is now read in `source_crs` (default EPSG:4326, as the region) instead of refused.

The custom areas indicators run whenever a file is configured (as today); `report_by_areas` changes only what the Analysis page opens on and what the report draws. The config schema baseline and the Svelte types are regenerated.

## 2. Settings › Aggregation (one page)

- The page `settings/aggregation` gains, above `AggregationEditor`, a **Results by** radio group (the radio pattern `AggregationEditor` uses): *Grid* / *Custom areas*.
- The grid controls stay as they are, under a heading that says they are the grid the figures are measured on.
- Choosing *Custom areas* reveals: the existing `FileUploadField kind="region_boundary"` (unchanged upload path, profile, limits and sandbox); a **map preview** (§4) — the region outline, the areas outlined and labelled by name, overlapping areas highlighted, parts outside the region greyed; a **name column** select listing the file's columns (replacing the free-text input); the file options of §1 under an "Advanced" disclosure as the region page shows them; a **summary line** — number of areas, rows skipped and why, whether the file overlaps and what that means for counts ("a point on an edge two areas share counts in each").
- Choosing *Grid* keeps the uploaded file and its settings; it sets `report_by_areas = false`. Removing the file is a separate button, as today.
- The route `settings/custom-areas` and its menu entry are removed; links to it go to `settings/aggregation`. Strings in en and es; the es review file marks new keys "draft".

## 3. One reader, one set of area checks

- `src/ghsci/roi/_geometry.py`: extract `read_vector_features(path, *, layer, where, source_crs) -> VectorFeatures` from `read_polygon_from_file_with_provenance` — the layer and `where` handling (with `validate_where_expression`), CRS-less files read in `source_crs`, reprojection to EPSG:4326, the lon/lat bounds check, and CRS provenance. `VectorFeatures` = the EPSG:4326 frame plus the provenance fields of `FilePolygonResult`. `read_polygon_from_file_with_provenance` becomes `read_vector_features` + union + `coerce_to_polygonal`; its results and errors are unchanged (existing region tests pass untouched).
- `src/ghsci/loaders/builtins/_custom_area_file.py` (new; `_custom_area_shares.py` keeps the share computation only): the area rules, moved out of the loader unchanged — reading rows through `read_vector_features` and naming them by `name_column` (numbered in file order when empty), the polygon check and skipped-row reasons, clipping to the region with `analysed_share`, and `_file_overlaps` (per pair, mean width > 10 m or identical). Returns one `CheckedAreas` value: the kept areas (row, name, clipped geometry, analysed share), the skipped rows with reasons, the columns, and `file_overlaps`.
- `CustomAreasLoader.derive` calls it and keeps only what is the loader's own (feature writes, cell shares). `_read_areas` and the moved helpers are deleted.

## 4. Preview endpoints with shared plumbing

- `src/ghsci/api/upload_staging.py` (new), extracted from `region_service.py` without behaviour change:
  - `staged_vector_upload(path, *, deployment, owner_id, field_label) -> ContextManager[tuple[Path, str]]` — `resolve_source_locator`, the single-file vector check, staging under `user_uploads_root`, the bundled-example allowlist, the content sha256, and removal of the staged copy on exit (today's `_file_spec_for_preview` + `preview_region`'s `finally`).
  - `cached_preview(namespace, version, identity, model, compute)` — the disk-cache pattern of `preview_region` (canonical digest of the identity, a schema-version segment, recompute when an entry no longer validates).
  - Errors: no new class. Both previews raise the existing `RegionResolutionError` (`src/ghsci/api/errors.py`, a `ProblemError`, 400) for a bad file, so existing handlers and messages are unchanged.
- `region_service.preview_region` uses both helpers; its cache namespace (`region_preview`) and version (`v5`) are unchanged, so cached entries stay valid.
- `src/ghsci/api/custom_area_service.py` (new): `preview_custom_areas(request, *, deployment, owner_id) -> CustomAreasPreview` — the region resolved by the same function `preview_region` uses (one region-resolution path; the draft region the Settings page holds, so the preview works before the project is saved), `staged_vector_upload` for the file, then the §3 area module against that region → `CustomAreasPreview` (areas as GeoJSON FeatureCollection with name and analysed share; `columns`; `skipped: [{row, reason}]`; `file_overlaps`; `region` outline), cached through `cached_preview("custom_area_preview", "v1", …)`.
- `POST /api/v1/custom-areas/preview`, a thin route shaped like `POST /api/v1/regions/preview` (same auth): a typed body `CustomAreasPreviewRequest {region: RegionDefinition, default_source_crs, metric_crs, areas: {path, name_column, layer, where, source_crs}}` (`metric_crs` measures the overlap widths, as the loader does), `run_in_threadpool`, the service. No staging, caching or reading code in the route.
- OpenAPI and `svelte/src/lib/api/schema.d.ts` regenerated (`make dump-openapi generate-api`).
- Frontend: `customAreasPreviewQuery` modelled on `regionPreviewQuery` (`svelte/src/lib/api/queries.ts`, a `queryKeys` entry); the map is the shared `MapPreview` widget.

## 5. Analysis page

When `custom_areas.report_by_areas` is true and the run published area results, the Analysis workspace opens with the Areas panel and the area map selected (`svelte/src/lib/analysis/workspace.ts` default); the grid results remain one selection away. Otherwise nothing changes. The Areas panel shows one sentence when `adds_up_to_region` is false: the areas' people sum and the city's, and the reason (the file's areas overlap — `file_overlaps`; else they leave part of the city out).

## 6. Report

- `src/ghsci/reports/build.py`: when the project reports by areas, `build_context` draws each of the nine `MAPS` from the area figures instead of the cells, through the same `F.report_map`, layout and legends:

  | Map | Area figure |
  |---|---|
  | walkability | `area_pop_all_cities_walkability` (new: population-weighted mean of the cells' `all_cities_walkability`, built through `_weighted_spec`) |
  | population_density | `area_pop_per_sqkm` |
  | intersection_density | `area_intersections_per_sqkm` |
  | public_transport | `area_pop_pct_access_500m_pt_gtfs_freq_20_score` (or the `pt_any` twin, as the grid map falls back) |
  | public_open_space | `area_pop_pct_access_500m_public_open_space_large_score` |
  | green_cover | `area_green_cover_pct` |
  | green_space_access | `area_pop_pct_access_500m_large_public_green_space_score` |
  | land_surface_temperature | `area_pop_urban_heat_land_surface_temp_c` |
  | heat_vulnerability | `area_pop_pct_urban_heat_guhvi_class_5_most_vulnerable` |

  One table (`AREA_MAPS: dict[MapName, str]` next to `MAPS`) holds this mapping; `REPORT_SLUGS` includes it.
- Map kinds: the area maps reuse `MAP_KINDS`, except `heat_vulnerability`, which for areas is a 0–100 % scale (a percentage, not classes) — one `AREA_MAP_KINDS` override entry. Density maps already scale to the data.
- The cells' geometry source becomes the areas' stored geometry (the snapshot's `custom_area` features); the area polygons are drawn with the map's fill opacity and an outline so adjacent areas stay distinct.
- `_read` (snapshot reader) returns the areas and their values alongside the cells; nothing else in the report changes. Legacy-method projects reporting by grid get byte-identical reports.
- When `adds_up_to_region` is false, the "About these figures" page carries the same one-sentence note as the Areas panel (new message keys, en/es).

## 7. Testing

- `read_vector_features`: layer, where, CRS-less in `source_crs`, bad bounds; existing region file tests pass unchanged.
- Area module: names (column / numbered), skipped rows with reasons, clip and analysed share, overlap (width, identical); the loader's existing tests pass unchanged.
- `upload_staging`: per-user root rejection, bundled-example allowlist, cleanup on error, `cached_preview` recompute on a stale entry; existing region preview tests pass unchanged (the refactor's guard).
- Custom-area preview: service and route tests (400 on a bad file, 400 on a file outside the user's uploads, 422 on a malformed body), and `test_preview_and_loader_agree` (same file → same names, kept rows, skipped reasons and overlap flag).
- Svelte: the Aggregation page (choice, upload, preview, column select, summary, switching back keeps the file); the Analysis default; the Areas panel note.
- Report: `build_context` draws area maps for a project reporting by areas and grid maps otherwise (grid report unchanged); `AREA_MAPS` covers every `MAPS` key; one rendered-report smoke test with areas.
- New indicator `area_pop_all_cities_walkability`: kernel test and the rollup catalog baseline regenerated.

## Out of scope

Area pages beyond the nine maps (tables, per-area profiles); scenario runs with custom areas (refused today); changing the grid's own settings UI beyond its heading.
