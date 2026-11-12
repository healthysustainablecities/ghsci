# Custom Areas as a "Results by" Choice — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One Settings page chooses Grid or Custom areas; the uploaded areas are previewed on a map before a run; a project reporting by areas opens the Analysis page on its areas and gets a report whose nine maps colour each area.

**Architecture:** One vector reader (`read_vector_features`) serves the region and the areas; one area-file module (`_custom_area_file.check_area_file`) serves the loader and the preview; one upload-staging module (`api/upload_staging.py`) serves both previews; the custom-area preview reuses `preview_region` for the region geometry. The report swaps the cells for the snapshot's `custom_area` polygons and the grid slugs for the area slugs through one table.

**Tech Stack:** Python 3.12, pydantic, FastAPI, geopandas/shapely, DuckDB snapshots, Typst report; Svelte 5 + TypeScript, TanStack Query, MapLibre, paraglide; pytest, vitest.

**Spec:** `docs/superpowers/specs/2026-11-11-custom-areas-results-by-design.md`

## Global Constraints

- Branch `feature/custom-areas-results-by` (from `design/one-cell-transfer-rule`, PR #902). Never touch the `global-indicators` repository. No attribution lines in commits.
- `CustomAreasConfig.report_by_areas` defaults to `False`; no migration. New fields `layer`, `where`, `source_crs` default `None`.
- Region preview: cache namespace `region_preview`, key prefix `region_preview:v5:` unchanged; its responses and errors unchanged (existing region preview tests pass untouched).
- Bad files raise the existing `RegionResolutionError` (`src/ghsci/api/errors.py`, 400). No new error class.
- Endpoint: `POST /api/v1/custom-areas/preview`, same auth as `POST /api/v1/regions/preview`; the route holds no staging, caching or reading code.
- Report: projects not reporting by areas render byte-identical reports (`report_settings_identity` unchanged for them).
- Area map slugs exactly as the spec table (§6); walkability keeps −6..6; heat vulnerability by area is 0–100 %.
- Overlap rule unchanged: per pair, identical, or mean width `2·area/perimeter` > `OVERLAP_MIN_WIDTH_M` (10 m).
- Adds-up tolerance unchanged: relative 1e-6 (`ADDS_UP_RELATIVE_TOLERANCE`).
- UI strings in `svelte/messages/en.json` and `es.json`; new es keys listed as `"draft"` in `es.review.json`. Report strings in `src/ghsci/i18n/messages/en.json` and `es.json`.
- Python: `uv run pytest …`; Svelte: `cd svelte && npm test -- <pattern>` and `npm run check`. Regenerate OpenAPI and the client with `make generate-api`; the config schema baseline with the command named in `tests/unit/config/test_schema_baseline_parity.py`.

## Review Focus

1. **A file with several layers and no layer chosen** — refused with a message that names the layers and points to the Advanced "Layer" option (loader and preview alike). Test in Task 2.
2. **A CRS-less file** — read in `source_crs`, else the project's `default_source_crs`, else EPSG:4326 (the region's rule); a metre-coordinate file still fails the lon/lat bounds check with the region's message. Test in Task 2.
3. **"Custom areas" chosen but the run published no areas** (loader failed, or an older snapshot) — the report draws grid maps and no note; the Analysis page opens as before. Tests in Tasks 6 and 9.
4. **Preview while the study region is not yet previewable** — the page shows the upload and a "set the study region first" line, no request. Test in Task 8.
5. **Overlapping areas in the report** — same-coloured neighbours stay distinct (each area outlined), and the note says the areas overlap. Tests in Tasks 6 and 7.

---

### Task 1: One vector reader

**Files:**
- Modify: `src/ghsci/roi/_geometry.py` (`read_polygon_from_file_with_provenance` ~914; `FilePolygonResult` ~517; `__all__`)
- Test: `tests/unit/test_roi.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class VectorFeatures: frame: geopandas.GeoDataFrame` (EPSG:4326, `where` applied) `; declared_file_crs: str | None; source_crs: str | None; source_crs_used: bool`; `read_vector_features(path: str, *, layer: str | None, where: str | None, source_crs: str = "EPSG:4326") -> VectorFeatures`.
- `read_polygon_from_file_with_provenance` = `read_vector_features` → `coerce_to_polygonal(frame.geometry.union_all(), …)` → the existing bounds check and message → `FilePolygonResult`. Its signature, results and messages unchanged.
- `read_vector_features` does: `validate_where_expression` before opening; `layer` passed when set; the zero-rows `where` error; `set_crs(source_crs)` when the file has none; `to_crs("EPSG:4326")`; `validate_lonlat_bounds` on the frame's total bounds (as a box) with the existing CRS-hint wording. Bounds are checked here so both readers fail the same way.

- [ ] **Step 1: Write failing tests** `test_read_vector_features_keeps_rows_and_reprojects` (a 2-row EPSG:3857 GeoPackage → 2 rows, `frame.crs.to_epsg() == 4326`, `declared_file_crs` set, `source_crs_used is False`), `test_read_vector_features_crsless_uses_source_crs` (no CRS, `source_crs="EPSG:32628"` coordinates → `source_crs_used is True`, `source_crs == "EPSG:32628"`), `test_read_vector_features_where_and_layer` (two layers; `layer="b"`, `where="kind == 'x'"` → only matching rows of b), `test_read_vector_features_bad_bounds` (metre coordinates, default `source_crs` → `ValueError` whose message contains `"source_crs"`).
- [ ] **Step 2:** `uv run pytest tests/unit/test_roi.py -q -k read_vector_features` → FAIL (`ImportError`).
- [ ] **Step 3:** Implement `VectorFeatures`, `read_vector_features`; rewrite `read_polygon_from_file_with_provenance` on it; export both new names.
- [ ] **Step 4:** `uv run pytest tests/unit/test_roi.py tests/unit/test_region_preview_*.py -q` → PASS (existing region tests untouched).
- [ ] **Step 5:** Commit `refactor(roi): one vector reader for the region and custom areas`.

### Task 2: Area file module; config fields; loader on it

**Files:**
- Create: `src/ghsci/loaders/builtins/_custom_area_file.py`
- Modify: `src/ghsci/loaders/builtins/custom_areas.py` (delete `_polygonal`, `_file_overlaps`, `_read_areas`; `derive`; `CustomAreasLoaderParams`; move `OVERLAP_MIN_WIDTH_M` and `ANALYSED_SHARE_ATTRIBUTE` to the new module and re-export them), `src/ghsci/settings/custom_areas.py`, `src/ghsci/orchestration/resolver/source_canonicalization.py` (~402-411), `src/ghsci/settings/yaml_comments.py` if it documents sub-fields, `tests/fixtures/project_config_schema_baseline.json` (regenerated), `svelte/src/lib/api/schema.d.ts` (Task 4 regenerates)
- Test: create `tests/unit/test_custom_area_file.py`; modify `tests/unit/test_custom_areas_loader.py`, `tests/unit/config/test_custom_areas_config.py`, `tests/unit/test_custom_areas_resolution.py`

**Interfaces:**
- Consumes: `read_vector_features` (Task 1).
- Produces, in `_custom_area_file.py`:
  - `@dataclass(frozen=True) class KeptArea: row: int; name: str; whole: Any; clipped: Any; analysed_share: float` (`analysed_share = min(1.0, clipped.area / whole.area)`).
  - `@dataclass(frozen=True) class SkippedRow: row: int; reason: Literal["no_polygon", "outside_region"]`.
  - `@dataclass(frozen=True) class CheckedAreas: areas: list[KeptArea]; skipped: list[SkippedRow]; columns: list[str]; overlapping: frozenset[int]` (indices into `areas`) `; property file_overlaps -> bool` (`bool(overlapping)`).
  - `overlapping_areas(shapes: list[Any], region: Any, metric_crs: str | None) -> frozenset[int]` — today's `_file_overlaps` rule, returning every index in an overlapping pair.
  - `check_area_file(path: str, *, region: Any, name_column: str | None, layer: str | None, where: str | None, source_crs: str, metric_crs: str | None) -> CheckedAreas` — when `layer is None` and `gpd.list_layers(path)` has more than one layer, `ValueError` naming them and saying "choose the layer under Advanced"; unknown `name_column` → today's message; names as today (`"Area N"`, 1-based file row); no polygon at all → today's "no polygons" error; none touching the region → today's "no area touches" error. Errors keep the `CustomAreasLoader:` prefix only in the loader (the module raises plain `ValueError`; the loader re-raises with the prefix via `raise ValueError(f"CustomAreasLoader: {exc}") from exc`).
- `CustomAreasConfig` gains `report_by_areas: bool = False`, `layer: str | None = None`, `where: str | None = None`, `source_crs: str | None = None` (each with a one-line attribute docstring as the existing fields have).
- `CustomAreasLoaderParams` gains `layer: str | None = None`, `where: str | None = None`, `source_crs: str = "EPSG:4326"`. The canonical params add `layer`, `where` and `source_crs = custom_areas.source_crs or project default_source_crs.id or "EPSG:4326"` — the same fallback as `_region_file_spec`; extract that fallback into `_source_crs_for(project_config, explicit: str | None) -> str` and use it in both. `report_by_areas` never reaches loader params (it changes no figure).
- `derive` = `check_area_file(...)` → feature writes from `KeptArea`s (`ANALYSED_SHARE_ATTRIBUTE: kept.analysed_share`, `FILE_OVERLAPS_ATTRIBUTE: checked.file_overlaps`) → `_cell_shares` on `[k.clipped …]`; `details_json` counts from `checked.skipped` by reason. Stored features unchanged for an existing file.

- [ ] **Step 1: Write failing tests** in `test_custom_area_file.py`: `test_names_from_column_and_numbered`, `test_skipped_rows_have_reasons` (a point row → `no_polygon`; a far polygon → `outside_region`), `test_clip_and_analysed_share` (half outside → 0.5 ± 1e-9), `test_overlapping_areas_by_width_and_identity` (a 20 m-wide overlap → both indices; a 2 m sliver → none; two identical shapes → both), `test_several_layers_need_a_layer` (message names both layers), `test_layer_and_where_select_rows`, `test_crsless_file_read_in_source_crs`. Config: `report_by_areas` defaults False and an old dict without it validates. Resolution: canonical params carry `layer`, `where`, and `source_crs` from the project default when unset.
- [ ] **Step 2:** `uv run pytest tests/unit/test_custom_area_file.py tests/unit/config/test_custom_areas_config.py tests/unit/test_custom_areas_resolution.py -q` → FAIL.
- [ ] **Step 3:** Implement the module, config fields, resolver params, loader `derive`; regenerate the schema baseline.
- [ ] **Step 4:** `uv run pytest tests/unit/test_custom_area_file.py tests/unit/test_custom_areas_loader.py tests/unit/config tests/unit/test_custom_areas_resolution.py tests/unit/test_validate_static_apply_config.py tests/unit/test_loader_spec_parity.py -q` and `uv run pytest tests/contract/test_custom_areas_contract.py -q` → PASS (existing loader tests unchanged, except the multi-layer message assertion if one exists).
- [ ] **Step 5:** Commit `refactor(custom-areas): one area-file module for the loader and the preview; file options`.

### Task 3: Shared upload staging and preview cache

**Files:**
- Create: `src/ghsci/api/upload_staging.py`
- Modify: `src/ghsci/api/region_service.py` (`_file_spec_for_preview` ~368, `preview_region` ~430)
- Test: create `tests/unit/test_upload_staging.py`

**Interfaces:**
- Produces:
  - `@contextmanager def staged_vector_upload(path: str, *, deployment: Any | None, owner_id: str | None, field_label: str) -> Iterator[tuple[str, str]]` — yields `(local_path, content_sha256)`; the body of today's `_file_spec_for_preview` from `resolve_source_locator` to `stage_source_file` (no-uploads-dir branch included), every `ValueError`/`UnresolvableConfigError` raised as `RegionResolutionError`; removes the staging dir on exit (normal or error).
  - `def cached_preview(namespace: str, key: str, model: type[M], compute: Callable[[], M], *, deployment: Any | None) -> M` — `get_cache(namespace, deployment)`; a cached entry that fails `model.model_validate` is recomputed; stores `model_dump(mode="json")`. The caller builds `key` (region keeps its exact `region_preview:v5:{hash}:{include}:{tol}:{grid}`).
- `preview_region` uses both: the file branch of `_spec_from_region` moves inside `with staged_vector_upload(...)` (non-file kinds take a no-op path). Keep `_file_spec_for_preview` only if still needed for `FileSpec` building, now without staging.

- [ ] **Step 1: Write failing tests** `test_staged_upload_rejects_another_users_file` (`RegionResolutionError`), `test_staged_upload_allows_bundled_example`, `test_staged_upload_removes_staging_on_error` (raise inside the `with`; the staging dir no longer exists), `test_cached_preview_recomputes_a_stale_entry` (seed the cache with `{"bad": 1}`; `compute` called once; result stored).
- [ ] **Step 2:** `uv run pytest tests/unit/test_upload_staging.py -q` → FAIL.
- [ ] **Step 3:** Implement; refactor `region_service`.
- [ ] **Step 4:** `uv run pytest tests/unit/test_upload_staging.py tests/unit/test_region_preview_*.py tests/api -q -k "region or upload"` → PASS, region tests unmodified.
- [ ] **Step 5:** Commit `refactor(api): one upload staging and preview cache for both previews`.

### Task 4: `POST /api/v1/custom-areas/preview`

**Files:**
- Create: `src/ghsci/api/custom_area_service.py`, `src/ghsci/api/routes/custom_areas.py`
- Modify: the router registry where `regions.router` is included (find with `grep -rn "regions.router" src/ghsci/api`), `openapi.json`, `svelte/src/lib/api/schema.d.ts` (`make generate-api`)
- Test: create `tests/unit/test_custom_area_preview.py`; an API test beside the region preview API tests

**Interfaces:**
- Consumes: `preview_region`, `RegionPreviewRequest` (Task 3), `staged_vector_upload`, `cached_preview` (Task 3), `check_area_file`, `CheckedAreas` (Task 2).
- Produces:
  - `class CustomAreasFile(BaseModel)`: `path: str; name_column: str | None = None; layer: str | None = None; where: str | None = None; source_crs: str | None = None` (extra="forbid").
  - `class CustomAreasPreviewRequest(BaseModel)`: `region: RegionDefinition; default_source_crs: CRSReference | None = None; metric_crs: CRSReference | None = None; areas: CustomAreasFile`.
  - `class SkippedArea(BaseModel)`: `row: int; reason: Literal["no_polygon", "outside_region"]`.
  - `class CustomAreasPreview(BaseModel)`: `areas: dict[str, Any]` (FeatureCollection; properties `row`, `name`, `analysed_share`, `overlaps: bool`) `; outside: dict[str, Any]` (FeatureCollection of `whole − region` parts, property `row`) `; columns: list[str]; skipped: list[SkippedArea]; file_overlaps: bool; region: dict[str, Any]` (the region geometry GeoJSON) `; bbox: tuple[float, float, float, float]` (areas ∪ region).
  - `preview_custom_areas(request: CustomAreasPreviewRequest, *, geocoder: GeocodingService | None, deployment: Any | None, owner_id: str | None) -> CustomAreasPreview` — region geometry from `preview_region(RegionPreviewRequest(region=…, default_source_crs=…, include_geometry=True), …)` (its own cache) via `geometry_from_geojson(summary.geometry_geojson)`; file via `staged_vector_upload(field_label="custom_areas.path")`; `source_crs` = `areas.source_crs or default_source_crs.id or "EPSG:4326"`; cache `cached_preview("custom_area_preview", f"custom_area_preview:v1:{canonical_digest(identity)}", …)` with identity = region `preview_hash`, file sha256, `name_column`, `layer`, `where`, `source_crs`, `metric_crs`; `ValueError`/`OSError` → `RegionResolutionError`.
  - Route `POST /api/v1/custom-areas/preview` (`response_model=CustomAreasPreview`): geocoder only when `body.region.kind == "place"`, `run_in_threadpool(preview_custom_areas, …)`, `owner_id=request_owner_id(request)`.

- [ ] **Step 1: Write failing tests** `test_preview_lists_areas_columns_and_skips`, `test_preview_marks_overlapping_areas`, `test_preview_outside_parts`, `test_preview_and_loader_agree` (same fixture file through `preview_custom_areas` and `CustomAreasLoader.derive` → same names, kept rows, skipped reasons, overlap flag), `test_preview_bad_file_is_400`, `test_preview_other_users_file_is_400`, `test_preview_malformed_body_is_422`, `test_preview_is_cached` (second call does not open the file: patch `check_area_file` to count).
- [ ] **Step 2:** `uv run pytest tests/unit/test_custom_area_preview.py -q` → FAIL.
- [ ] **Step 3:** Implement service and route; register the router; `make generate-api`.
- [ ] **Step 4:** Tests PASS; `uv run pytest tests/unit -q -k "openapi or route" -p no:cacheprovider` PASS; `cd svelte && npm run check` PASS.
- [ ] **Step 5:** Commit `feat(api): preview a custom-area file before a run`.

### Task 5: Walkability by area; one adds-up rule with its numbers

**Files:**
- Modify: `src/ghsci/indicators/builtins/custom_areas.py` (registration ~851), the reader copy for area z twins (find where `area_pop_z_` slugs get labels: `grep -rn "area_pop_z_\|pop_z_" src/ghsci --include=*.py --include=*.json`), `tests/unit/rollup_catalog_baseline.json` (regenerated as `test_rollup_catalog_snapshot.py` says), `src/ghsci/api/area_summary.py`
- Test: `tests/unit/test_custom_area_kernels.py`, the area summary tests (`grep -rln area_summary tests`)

**Interfaces:**
- Produces:
  - Indicator `area_pop_all_cities_walkability` = `_weighted_spec(slug=area_slug("pop_all_cities_walkability"), base_slug="all_cities_walkability", output_of="all_cities_walkability", name="Population-weighted walkability relative to 25 cities, per custom area", unit="z_score", category=Topic.WALKABILITY, valid_min=None, valid_max=None, description=…)` with kernel `_z_weighted_mean`. Not in `AREA_TWINS` (no region twin).
  - In `src/ghsci/indicators/builtins/custom_areas.py`: `ADDS_UP_RELATIVE_TOLERANCE = 1e-6` (moved from `area_summary.py`) and `areas_add_up(area_people: Sequence[float | None], region_population: float | None) -> bool` — today's `_adds_up` rule on numbers (empty, missing, non-finite or ≤ 0 region, or any missing area → False).
  - `AreaSummaryResponse` gains `areas_population: float | None` (fsum of `area_population`, None if any missing) and `region_population: float | None`; `adds_up_to_region` computed by `areas_add_up`.

- [ ] **Step 1: Write failing tests** `test_area_all_cities_walkability_is_people_weighted` (two cells, z sums 2 and −1, people 300 and 100, wholly inside → 1.25; a null cell is left out), `test_areas_add_up_rule` (1e-6 edge, missing area, zero region), summary returns `areas_population` and `region_population`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement; regenerate the rollup baseline (only the new slug added: check `git diff tests/unit/rollup_catalog_baseline.json`).
- [ ] **Step 4:** `uv run pytest tests/unit/test_custom_area_kernels.py tests/unit/test_rollup_catalog_snapshot.py -q` and the area summary tests → PASS.
- [ ] **Step 5:** Commit `feat(custom-areas): walkability by area; one adds-up rule`.

### Task 6: The report draws areas

**Files:**
- Modify: `src/ghsci/spatial/snapshots.py` (`DEFAULT_SNAPSHOT_LAYERS` ~107), `src/ghsci/reports/build.py` (`MAPS` ~66, `REPORT_SLUGS` ~108, `build_context` ~122, `_read` ~293, `report_settings_identity` ~384), `src/ghsci/reports/figures.py` (`MAP_KINDS` ~438, `map_svg` ~223, `report_map` ~878), `src/ghsci/reports/context.py` (`ReportMap` ~133; new `ReportAreas`), `src/ghsci/reports/context.schema.json` (regenerate as its test says), `src/ghsci/reports/view.py` (`_map` ~368)
- Test: `tests/unit/test_report_build.py`, the figures/view tests (`grep -rln "report_map\|_map(" tests/unit`), the snapshot tests

**Interfaces:**
- Consumes: `area_pop_all_cities_walkability`, `areas_add_up` (Task 5).
- Produces:
  - `DEFAULT_SNAPSHOT_LAYERS` gains `SnapshotLayerSpec("custom_area")` (skipped when absent, as every layer).
  - `AREA_MAPS: dict[MapName, str]` next to `MAPS`, exactly the spec §6 table; `_AREA_PT_ANY = "area_pop_pct_access_500m_pt_any_score"` (the same fallback as the grid map); `REPORT_SLUGS` adds `*AREA_MAPS.values()`, `_AREA_PT_ANY`, `"area_population"`, `"region_population"`.
  - `figures.AREA_MAP_KINDS: dict[str, MapKind] = {"heat_vulnerability": MapKind(False, (0.0, 100.0), (0.0, 100.0), captioned=True)}`; `figures.map_kind(name: str, by_areas: bool) -> MapKind` (`AREA_MAP_KINDS.get(name, MAP_KINDS[name])` when `by_areas`); `report_map(…, by_areas: bool = False)` uses it and passes `outline=by_areas` to `map_svg(…, outline: bool = False)`, which, when set, draws every polygon's boundary as one path (`stroke="#ffffff"`, width 0.5, over the fill group) so same-coloured neighbours stay distinct.
  - `ReportMap.by_areas: bool = False`. `view._map` reads `F.map_kind(name, drawn.by_areas)`; for an area `heat_vulnerability` the tick labels are percentages (`cat.percent(tick, 0)`) and the caption is the new key `guhvi_area_caption` ("Residents in the most vulnerable class").
  - `ReportAreas(BaseModel)`: `count: int; adds_up: bool; overlap: bool; areas_population: float | None; region_population: float | None`; `ReportContext.areas: ReportAreas | None = None`.
  - `_read` also returns the `custom_area` polygons by id and their `file_overlaps` attribute when the table exists (`SHOW TABLES`), else `{}`.
  - `build_context`: `by_areas = project.custom_areas is not None and project.custom_areas.report_by_areas and areas_with_values` (any area has a value of any `AREA_MAPS` slug). When `by_areas`: each map draws `AREA_MAPS[name]` values on the area polygons; thresholds and criteria still looked up by the grid slug `MAPS[name]`; `context.areas` set (adds-up via `areas_add_up`). Otherwise exactly today's path.
  - `report_settings_identity` adds `"custom_areas_report": True` only when `report_by_areas` is set and a file is configured.

- [ ] **Step 1: Write failing tests** `test_build_context_draws_areas_when_reporting_by_areas` (snapshot fixture with two areas and their values: every map's `by_areas` true, the population density map's data range is the areas' `area_pop_per_sqkm`), `test_build_context_falls_back_to_grid_without_published_areas` (report_by_areas true, snapshot without `custom_area` → grid maps, `areas is None`), `test_grid_report_unchanged` (report_by_areas false → `ReportContext` equal to today's, identity dict unchanged), `test_area_maps_cover_every_map` (`AREA_MAPS.keys() == MAPS.keys()`), `test_area_heat_vulnerability_is_a_percentage` (`map_kind("heat_vulnerability", True).value_range == (0.0, 100.0)` and `classes == 0`), `test_map_svg_outlines_areas` (two adjacent same-colour squares with `outline=True` → an outline path present; with False → absent), snapshot test: a project with areas writes `custom_area.parquet`.
- [ ] **Step 2:** Run those → FAIL.
- [ ] **Step 3:** Implement; regenerate `context.schema.json`; add `guhvi_area_caption` to `src/ghsci/i18n/messages/en.json` and `es.json`.
- [ ] **Step 4:** `uv run pytest tests/unit -q -p no:cacheprovider -n auto -k "report or snapshot or figures"` → PASS.
- [ ] **Step 5:** Commit `feat(report): the nine maps by area when the project reports by areas`.

### Task 7: The note on "About these figures"; rendered smoke test

**Files:**
- Modify: `src/ghsci/reports/view.py` (`_about` ~852 and its caller in `build_view` ~150), `src/ghsci/i18n/messages/en.json`, `es.json`
- Test: the view/about tests (`grep -rln "_about\|about_figures" tests/unit`); a rendered smoke test beside the existing report render test (`grep -rln "render_pdf" tests`)

**Interfaces:**
- Consumes: `ReportContext.areas` (Task 6).
- `_about(report, about, areas: ReportAreas | None)` appends `("about_areas", sentence)` when `areas` is set: `about_areas_add_up` ("The figures are reported for {count} areas. Their residents add up to the city's.") when `adds_up`; else `about_areas_overlap` ("… Their residents number {areas}, the city's {city}: the areas overlap, so people in shared parts count in each.") when `overlap`; else `about_areas_partial` ("… Their residents number {areas}, the city's {city}: the areas leave part of the city out."). Numbers through `cat.number`. Label key `about_areas` ("Areas").

- [ ] **Step 1: Write failing tests** one per sentence (add up / overlap / partial) and none when `areas is None`; smoke test renders a report with areas to PDF (skips where the Typst binary is absent, as the existing render test does).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement; add the keys. **Step 4:** Run → PASS; `uv run pytest tests/unit -q -p no:cacheprovider -n auto -k "report or i18n or catalogue"` PASS.
- [ ] **Step 5:** Commit `feat(report): say whether the areas add up to the city`.

### Task 8: Settings › Aggregation holds the choice and the preview

**Files:**
- Modify: `svelte/src/routes/projects/[project_id]/settings/aggregation/+page.svelte`, `svelte/src/lib/components/widgets/MapPreviewImplementation.svelte`, `svelte/src/lib/api/queries.ts`, `svelte/src/lib/api/queryKeys.ts`, `svelte/src/lib/settings/sections.ts`, `svelte/src/lib/api/diagnostics.ts` (~125: `section: 'aggregation'`), `svelte/messages/en.json`, `es.json`, `es.review.json`
- Create: `svelte/src/lib/components/aggregation/CustomAreasEditor.svelte` (the Custom-areas half of the page), `svelte/src/lib/components/map/AreaOutlines.svelte` (the preview's area layers)
- Delete: `svelte/src/routes/projects/[project_id]/settings/custom-areas/+page.svelte` and its `custom_areas_page_title` / `settings_section_custom_areas` keys if nothing else uses them
- Test: `svelte/src/lib/components/aggregation/CustomAreasEditor.svelte.test.ts`; update tests that list sections

**Interfaces:**
- Consumes: `CustomAreasPreview`, `CustomAreasPreviewRequest` from the generated schema (Task 4).
- Produces:
  - `queryKeys.customAreasPreview(input: CustomAreasPreviewInput | null)` → `['custom-areas-preview', input]`.
  - `type CustomAreasPreviewInput = { region: RegionInput; defaultSourceCrs: string | null; metricCrs: string | null; areas: { path: string; name_column: string | null; layer: string | null; where: string | null; source_crs: string | null } }`; `customAreasPreviewQuery(input: () => CustomAreasPreviewInput | null)` modelled on `regionPreviewQuery` (`staleTime: Infinity`, `enabled: browser && input() != null`).
  - `MapPreview` gains `areas?: { areas: GeoJSON.FeatureCollection; outside: GeoJSON.FeatureCollection } | null`, drawn by `AreaOutlines`: `outside` filled grey at 0.35; `areas` outlined (the results map's area outline paint), `overlaps: true` features filled amber at 0.25; a symbol layer labelling `name`.
  - Page: "Results by" radio (`grid` / `areas`). Shown choice = `areas` when `custom_areas?.report_by_areas`, else a page-local `$state` choice (so *Custom areas* can be chosen before any file: `custom_areas` needs a `path`). Choosing `areas` reveals the editor; uploading while `areas` is chosen writes `custom_areas` with `report_by_areas: true`; choosing `areas` with a file already saved sets it true; grid section heading `aggregation_grid_heading` ("The grid the figures are measured on"); `CustomAreasEditor` when `areas` is chosen or a file exists: `FileUploadField kind="region_boundary"` (as today), the map (`MapPreview` with region geometry from `regionPreviewQuery` and `areas` from the preview), a `Select` of `preview.columns` (first option "Number the areas" = null), an "Advanced" disclosure with `layer`, `where`, `source_crs` inputs as the region page shows them, the summary line (`custom_areas_summary`: "{count} areas", plus `custom_areas_skipped` per reason with the rows, plus `custom_areas_overlap_note` when `file_overlaps`), the error of a failed preview (the 400's detail), and the remove button. Choosing Grid sets `report_by_areas = false` and keeps the file. Region not previewable → `custom_areas_region_first` line, no request.

- [ ] **Step 1: Write failing tests** (vitest, mocking the query): choosing Custom areas without a file reveals the upload and stores nothing; uploading then stores `report_by_areas: true`; the column select lists `columns`; the summary shows count, skipped reasons and the overlap note; choosing Grid keeps `path`; region not previewable → no request and the hint shown; `settingsSections` has no `custom-areas`; the diagnostics entry points at `aggregation`.
- [ ] **Step 2:** `cd svelte && npm test -- CustomAreasEditor sections diagnostics` → FAIL.
- [ ] **Step 3:** Implement; strings in en/es with es keys `"draft"` in `es.review.json`.
- [ ] **Step 4:** `npm test -- CustomAreasEditor sections diagnostics aggregation MapPreview` and `npm run check` → PASS.
- [ ] **Step 5:** Commit `feat(settings): Results by grid or custom areas, with the areas on a map`.

### Task 9: Analysis opens on areas; the Areas panel note

**Files:**
- Modify: `svelte/src/routes/projects/[project_id]/analysis/+page.svelte` (~115-140, `workspace` getters), `svelte/src/lib/analysis/workspace.ts` (~42-55), `svelte/src/lib/components/analysis/panels/AreasPanel.svelte`, messages
- Test: `svelte/src/lib/components/analysis/panels/AreasPanel.svelte.test.ts`, the analysis page/controllers test that covers area selection

**Interfaces:**
- Consumes: `AreaSummaryResponse.areas_population`, `region_population`, `adds_up_to_region`, `file_overlaps` (Task 5); `projectStore.config.custom_areas?.report_by_areas`.
- Produces: `AnalysisWorkspace.areasAddUp: { addsUp: boolean; overlap: boolean; areas: number | null; city: number | null } | null` (null without areas). On first load of a project whose `report_by_areas` is true and whose area summary has rows, the page sets `areaSlug` to `area_pop_all_cities_walkability` if among `measures`, else the first measure, and calls `analysisPanels.setActivePanel('areas')` once per project id (a `$state` guard keyed by project id). Choosing a grid metric still clears the area measure. `AreasPanel` shows `areas_dont_add_up_overlap` or `areas_dont_add_up_partial` (same wording as the report's sentences, numbers formatted) when `addsUp` is false.

- [ ] **Step 1: Write failing tests**: reporting by areas → the areas panel is active and a measure is selected; not reporting by areas → indicators panel, no measure; adds-up false with overlap → the overlap sentence; true → no sentence.
- [ ] **Step 2:** `npm test -- AreasPanel controllers analysis` → FAIL. **Step 3:** Implement. **Step 4:** Same tests and `npm run check` → PASS.
- [ ] **Step 5:** Commit `feat(analysis): open on the areas when the project reports by them`.

### Task 10: Docs and full verification

**Files:**
- Modify: `docs/adr/0020-custom-area-grain.md` (an "Amended 2026-11-11" section: Results by choice, file options, preview endpoint, report maps), `docs/architecture/11_INDICATOR_CATALOG.md` (the new walkability-by-area indicator), `CHANGELOG.md` (Unreleased: the Settings change, the preview, the report maps, the CRS-less behaviour change)

- [ ] **Step 1:** Edit the docs; every sentence checked against the code it names.
- [ ] **Step 2:** `uv run pytest tests/unit tests/decorator -q -p no:cacheprovider -n auto` → PASS.
- [ ] **Step 3:** Contract and integration on DuckDB and Postgres (restart Postgres if the container lost it: `su postgres -c "/usr/lib/postgresql/16/bin/pg_ctl -D /var/tmp/ghsci-pg -l /var/tmp/ghsci-pg/log -o '-p 55432 -k /tmp' start"`; DSN `postgresql://postgres@localhost:55432/ghsci_test`) → PASS (`custom_area.parquet` exported on both backends).
- [ ] **Step 4:** `cd svelte && npm test && npm run check` → PASS except the 9 known environment failures (`Intl.DurationFormat`).
- [ ] **Step 5:** Commit `docs: custom areas as a Results by choice`; push `feature/custom-areas-results-by`.
