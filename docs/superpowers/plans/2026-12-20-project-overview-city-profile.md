# Project main page as a city profile — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the Overview's ≈40-figure city summary with a city profile: a fixed walking-time map, five headline figures, an address lookup, and four report-style topics.

**Architecture:** Every map is an existing *access view* raster or a grid result raster; the access-view machinery (`indicators/access_views.py`, `/access/{key}/view`) learns three things — a virtual `daily_needs` key, a median-distance raster and a no-result raster. A new read-only `POST /projects/{id}/address-lookup` geocodes one address (no cache), and reads the published per-point parquet. The Svelte Overview swaps `CitySummary` for new home components; Analysis gains a `?metric=` deep link.

**Tech Stack:** FastAPI + Pydantic v2, numpy/pyarrow, DuckDB (unchanged), SvelteKit + Svelte 5 runes, MapLibre (`BaseMap`, `ValueRasterLayer`), paraglide i18n, vitest browser tests, pytest.

**Spec:** `docs/superpowers/specs/2026-12-20-project-overview-communication-design.md` (approved 2026-12-20). Visual reference (throwaway, not in git): `.superpowers/brainstorm/60292-1797800225/content/overview-v10.html` in the main checkout.

## Global Constraints

- Headline figures and labels, verbatim (English; Spanish in `es.json`):
  - `pop_pct_access_500m_pt_any_score` — "500 m walk to any transport stop"
  - `pop_pct_access_500m_pt_gtfs_freq_20_score` — "500 m walk to a stop with service ≤ 20 min"
  - `pop_pct_nh_population_density_meets_threshold` — "Neighbourhood meets density benchmark"
  - `pop_pct_access_500m_large_public_green_space_score` — "500 m walk to a large green space"
  - `pop_pct_urban_heat_guhvi_class_5_most_vulnerable` — "Most heat-vulnerable areas"
- Heading above them: "Share of residents". Kicker: "City profile · results of {date}". Link: "Study area and data dates" → the project's Data page.
- Facts: `region_population` (label "residents (estimate)"), `region_area_sqkm` ("study area"), `pop_per_sqkm` ("residents per km²").
- Walking minutes = metres / 80, rounded; "<1 min" below 1. 500 m mark placed by metres.
- Minute bands everywhere: `<5, 5–10, 10–15, 15–20, 20–25, ≥25`. Walkability classes: `<−3, −3 to −1.5, −1.5 to 0, 0 to 1.5, 1.5 to 3, ≥3`.
- "Any transport stop" = nearer of OSM and GTFS stop (`pt_any` access key); OSM only when no GTFS.
- No 25-city reference, median mark or comparison anywhere on the page. The city card (`reports/card.py`) is unchanged.
- Buttons: "Share city card" (primary), "Full spatial report (PDF)", "Open in Analysis →".
- Footer: "Page, city card and full spatial report use the same analysis run".
- Addresses never stored, never logged, never in a URL, never cached (geocoder built with `cache=None`).
- Address states: outside unbuffered study area → "Outside the study area of {city}"; nearest sample point > 200 m → "No street point near this address"; no geocoder hit → "Address not found"; a row with no distance → "No route result".
- App supports light and dark: use app tokens; only map ramps are literal colours.
- Overview rules stay: no `role="progressbar"`, exactly one `[data-role="next-action"]`.
- New strings through paraglide (`svelte/messages/en.json`, `es.json`), then `npm run i18n -- --sort`.
- Every new route: `tests/_support/route_policy.py` entry (`RoutePolicy.PROJECT_READ`), `make dump-openapi`, `npm run generate:api`.
- Run only the touched tests per task; one full `make test-fast` + `npm test` + `npm run check` + `npm run lint` before the PR.

## Review Focus

1. Project without GTFS: `daily_needs` and `pt_any` still resolve (OSM only); the ≤20 / ≤30 rows and the transport map's frequency layer disappear without errors. → Task 1 and Task 7 tests.
2. Project without heat or greenness results: heat topic, its headline row, and vegetation cover row drop; page renders. → Task 7 test.
3. Address in the buffer ring (inside buffered, outside unbuffered region) → "outside", never figures. → Task 3 test.
4. A square whose every point has no distance appears in the no-result raster and has no value in the distance raster; a square with no points appears in neither. → Task 2 test.
5. Stale results: profile still shows, with the existing stale banner and the results date. → Task 5 test.

---

### Task 1: Virtual `daily_needs` access key

**Files:**
- Modify: `src/ghsci/indicators/access_views.py`
- Test: `tests/unit/test_access_views.py`

**Interfaces:**
- Produces: access key `"daily_needs"` accepted wherever access keys are (`region_view`, `square_values`, `distance_set_ids`, `view_raster_key`, `/access/{key}/view`). Constant `DAILY_NEEDS_KEYS = ("fresh_food_market", "convenience", "pt_any")` in `access_views.py`.

- [ ] **Step 1: Write failing tests**

```python
def test_daily_needs_point_distance_is_longest_of_three_with_nearer_stop():
    # food 230, convenience 184, osm stop 155, gtfs stop 165 -> 230
    # food 100, convenience 90, osm 700, gtfs 300 -> 300 (nearer stop)
    assert daily_needs_distances(food, conv, [osm, gtfs]).tolist() == [230.0, 300.0]

def test_daily_needs_point_without_any_one_distance_has_no_result():
    # food NaN -> NaN even when the others are finite
    assert np.isnan(daily_needs_distances(...)[0])

def test_daily_needs_without_gtfs_uses_osm_stops_only(): ...

def test_daily_needs_square_median_distance_view(): # median_distance over squares via square_values
```

- [ ] **Step 2: Run** `pytest tests/unit/test_access_views.py -k daily_needs -v` → FAIL (name not defined).
- [ ] **Step 3: Implement** `daily_needs_distances(food: ndarray, convenience: ndarray, stops: Sequence[ndarray]) -> ndarray` (stop = `np.fmin` over present sources; result = `np.max` of the three, NaN if any NaN — not `fmax`). Route `_measure`/`_source_keys` so key `daily_needs` reads its sources' distance columns and yields one combined source. Methodology policy and block rule for `daily_needs` are borrowed from `fresh_food_market` (same `grid_cell_min_inside`, same people-weighted block rule); `distance_set_ids("daily_needs")` = the union of its sources' ids, sorted. `share_within` for `daily_needs` is allowed (share of residents whose longest daily walk is within the threshold) but not shown anywhere yet.
- [ ] **Step 4: Run** the same tests → PASS; also `pytest tests/unit/test_access_views.py tests/integration/test_access_view_api.py -q`.
- [ ] **Step 5: Commit** `feat(access): daily-needs view — longest of three walks`

### Task 2: Distance and no-result rasters for access views

**Files:**
- Modify: `src/ghsci/orchestration/rasters.py` (`view_raster_key`)
- Modify: `src/ghsci/api/routes/access.py` (`AccessViewResponse`, `_read`)
- Modify: `openapi.json`, `svelte/src/lib/api/schema.d.ts` (generated)
- Test: `tests/integration/test_access_view_api.py`, `tests/integration/test_raster_publication.py`

**Interfaces:**
- Consumes: Task 1 key.
- Produces: `AccessViewResponse.distance_raster_key: str | None` — squares' median nearest distance in metres at the view; `AccessViewResponse.no_result_raster_key: str | None` — value `1.0` on squares that have sample points and none with a distance, no value elsewhere. Both `None` for an area file's view. Existing `raster_key` (share) unchanged, so Analysis is unaffected.

- [ ] **Step 1: Failing tests**

```python
def test_access_view_returns_distance_and_no_result_rasters(client, project):
    body = client.get(f"/api/v1/projects/{pid}/access/daily_needs/view").json()
    assert body["distance_raster_key"] and body["no_result_raster_key"]
    assert client.get(f"/api/v1/projects/{pid}/rasters/{body['distance_raster_key']}.json").status_code == 200

def test_no_result_raster_marks_only_squares_whose_points_all_lack_a_distance():
    # fixture: square A two NaN points, square B one NaN + one 300 m, square C no points
    assert no_result_squares(...) == {A}
    assert distance_squares(...)[B] == 300.0 and A not in distance_squares(...)
```

- [ ] **Step 2: Run** `pytest tests/integration/test_access_view_api.py -k raster -v` → FAIL.
- [ ] **Step 3: Implement.** Generalise `view_raster_key(..., view, ...)` to draw any statistic (`median_distance` uses a plain mean block rule over metres, not people-weighted); add `no_result_raster_key(project_backend, artifact_root, key, *, network_mode, per_point, input_cache) -> str | None` beside it, digest-tagged `"access_no_result_raster"`, written once like view rasters and counted in `VIEW_RASTERS_KEPT`. In `access.py` compute both after the share raster with `view.model_copy(update={"statistic": "median_distance"})`.
- [ ] **Step 4: Run** the two test files → PASS. `make dump-openapi && (cd svelte && npm run generate:api)`; `pytest tests/unit/api/test_openapi_contract_sync.py -q` → PASS.
- [ ] **Step 5: Commit** `feat(access): median-distance and no-result square rasters`

### Task 3: Address lookup endpoint

**Files:**
- Modify: `src/ghsci/geocoding/nominatim.py` (new method), `src/ghsci/geocoding/__init__.py` (new model)
- Create: `src/ghsci/api/routes/address_lookup.py`
- Modify: `src/ghsci/api/app.py` (register with `project_scoped`), `src/ghsci/api/token_scopes.py` (read scope), `tests/_support/route_policy.py`, `openapi.json`, `svelte/src/lib/api/schema.d.ts`
- Test: `tests/unit/test_geocoding_nominatim.py`, `tests/integration/test_address_lookup_api.py`

**Interfaces:**
- Produces:
  - `AddressPoint(BaseModel)`: `label: str`, `lon: float`, `lat: float`.
  - `NominatimGeocoder.locate_address(query: str, *, viewbox: tuple[float, float, float, float]) -> AddressPoint | None` — `/search`, `format=jsonv2`, `limit=1`, `bounded=1`, `viewbox=` study-area bbox; uses the existing throttle and User-Agent via `_get`; never touches `self._cache`, never logs `query`.
  - `POST /api/v1/projects/{project_id}/address-lookup`, body `AddressLookupRequest{address: str (1–200 chars)}`, response `AddressLookupResponse`:
    `status: Literal["ok","outside","no_street_point","not_found"]`, `label: str | None`, `lon/lat: float | None`, `snap_m: float | None`, `rows: list[AddressRow]` (`key: Literal["fresh_food_market","convenience","pt_any","pt_gtfs_freq_20","public_open_space_any","large_public_green_space"]`, `distance_m: float | None`), `longest_daily_m: float | None`. Rows absent for keys the project did not compute.
  - Dependency override seam: `get_address_geocoder(request) -> NominatimGeocoder` (built once per app with `cache=None`), overridden in tests with a stub.

- [ ] **Step 1: Failing tests**

```python
def test_locate_address_bypasses_cache_and_sends_bounded_viewbox(httpx_mock): ...
def test_lookup_returns_distances_of_nearest_point(client, stub_geocoder):  # Triana-like fixture
    r = client.post(url, json={"address": "Calle Mayor de Triana 50"}).json()
    assert r["status"] == "ok" and r["snap_m"] < 200
    assert {row["key"] for row in r["rows"]} >= {"fresh_food_market", "convenience", "pt_any"}
    assert r["longest_daily_m"] == max(food, conv, min(osm, gtfs))
def test_lookup_in_buffer_ring_is_outside(client, stub_geocoder): ...
def test_lookup_far_from_street_points_is_no_street_point(client, stub_geocoder): ...
def test_lookup_not_found(client, stub_geocoder): ...
def test_lookup_never_logs_the_address(client, stub_geocoder, caplog): assert "Triana" not in caplog.text
def test_lookup_works_while_project_db_is_held(client, held_gate): ...  # reads parquet only
```

- [ ] **Step 2: Run** `pytest tests/integration/test_address_lookup_api.py tests/unit/test_geocoding_nominatim.py -k "lookup or locate" -v` → FAIL.
- [ ] **Step 3: Implement.** Region: unbuffered `analysis_region(...)` polygon (read through `get_db_gate` like `city-summary`; that read is cheap). Points: snapshot `sample_point.parquet` (4326) + `sample_point_results.parquet` via `access_views.read_points`; nearest point by projecting to the network CRS from the snapshot's network reference. Distances per key: the per-point column for the key's distance slug; `pt_any` = `fmin` of OSM/GTFS; `longest_daily_m` via Task 1's `daily_needs_distances`. 200 m cutoff is a module constant `MAX_SNAP_M = 200.0`. Errors: 409 while no published snapshot (reuse `access.py` pattern).
- [ ] **Step 4: Run** tests → PASS; `pytest tests/unit/api/test_route_policy_coverage.py tests/unit/api/test_openapi_contract_sync.py -q` after regenerating → PASS.
- [ ] **Step 5: Commit** `feat(api): address lookup for the city profile`

### Task 4: Heat window on the city summary

**Files:**
- Modify: `src/ghsci/api/city_summary.py` (`CitySummaryResponse`), `src/ghsci/api/routes/indicators.py` (`_city_summary`), generated API files
- Test: `tests/unit/test_city_summary.py`

**Interfaces:**
- Produces: `CitySummaryResponse.heat_window: tuple[date, date] | None` — first and last day of the `heat_season` feature's `window` (end exclusive in storage → last day = end − 1 day); `None` without heat.

- [ ] Steps: failing test (`heat_window == (date(2026,5,1), date(2026,8,31))` for a fixture window `["2026-05-01","2026-09-01"]`; `None` without the feature) → run FAIL → implement (read via `backend.feature.list_current_features(feature_type_slug="heat_season")`) → run PASS → regenerate API → commit `feat(api): heat period on the city summary`.

### Task 5: Static map and first screen

**Files:**
- Create: `svelte/src/lib/components/project/home/ProfileMap.svelte`, `CityProfile.svelte`, `profile.ts`
- Modify: `svelte/src/routes/projects/[project_id]/+page.svelte`
- Delete: `svelte/src/lib/components/project/home/CitySummary.svelte`, `CitySummary.svelte.test.ts`; in `citySummary.ts` delete `citySections`/`CitySection`/`CityTile` and the `reference` handling once unused
- Modify: `svelte/messages/en.json`, `es.json`
- Test: `svelte/src/lib/components/project/home/CityProfile.svelte.test.ts`, `ProfileMap.svelte.test.ts`, `svelte/src/routes/projects/[project_id]/overview-page.svelte.test.ts`

**Interfaces:**
- Consumes: Task 2 response fields; Task 4 `heat_window`; `citySummaryQuery`.
- Produces:
  - `profile.ts`: `HEADLINES` (the five slugs + icon + message key, in order), `minutes(m: number): string` ("<1 min" / "{n} min"), `MINUTE_BREAKS = [5,10,15,20,25]`, `WALK_BREAKS = [-3,-1.5,0,1.5,3]`, `headlineRows(figures: CityFigure[]): HeadlineRow[]` (drops absent slugs).
  - `ProfileMap.svelte` props: `region: Geometry`, `valueRaster: string | null` (TileJSON URL), `breaks: number[]`, `ramp: string[]`, `noResultRaster?: string | null`, `legend: Snippet`, `alt: string`, `pin?: {lon:number; lat:number} | null`. Renders `BaseMap interactive={false}` fitted to region, a `ValueRasterLayer` with a fixed-break scale (breaks in metres = minutes × 80 for walking maps), the no-result raster in the muted token, the region outline, the pin. A missing `valueRaster` renders a one-line note instead of the map.
  - `CityProfile.svelte`: kicker, name, data-dates link, facts, "Share of residents" rows, three actions (reuse `CityCardShare` and `CityReportMenu`).

- [ ] **Step 1: Failing tests** — `CityProfile` renders the five labels verbatim in order with values; a missing slug drops its row; no element mentions a median/25-city reference; buttons named per Global Constraints. `profile.ts`: `minutes(38)==="<1 min"`, `minutes(889)==="11 min"`. Overview page test: hero shows `ProfileMap` with legend "Longest walk to a daily need"; zero `progressbar`; exactly one `[data-role="next-action"]`; stale state shows banner + profile + date; `CitySummary` no longer rendered.
- [ ] **Step 2: Run** `cd svelte && npx vitest run src/lib/components/project/home src/routes/projects/\[project_id\]/overview-page.svelte.test.ts` → FAIL.
- [ ] **Step 3: Implement.** Hero reads `/access/daily_needs/view` (new query `accessViewQuery` if none exists in `lib/api/`, else reuse) for `distance_raster_key`/`no_result_raster_key`. Legend: title "Longest walk to a daily need", subtitle "Food market, convenience store, any stop · minutes", bands, "No route result", "Study area". Layout per mockup: map ≈55 %, profile right; phone width stacks profile → map.
- [ ] **Step 4: Run** tests → PASS; `npm run i18n -- --sort`; `npm run check`.
- [ ] **Step 5: Commit** `feat(overview): city profile first screen`

### Task 6: Address search and card

**Files:**
- Create: `svelte/src/lib/components/project/home/AddressLookup.svelte`, `AddressCard.svelte`; `svelte/src/lib/api/addressLookup.ts`
- Modify: `+page.svelte` (mount over the hero), messages
- Test: `AddressCard.svelte.test.ts`, `AddressLookup.svelte.test.ts`

**Interfaces:**
- Consumes: Task 3 endpoint; `profile.ts` `minutes`, `MINUTE_BREAKS`.
- Produces: `lookupAddress(projectId: string, address: string): Promise<AddressLookupResponse>` (mutation, not a cached query — the address must not enter a query key or URL).

- [ ] **Step 1: Failing tests** — submitting runs exactly one POST with the address in the body; typing alone sends nothing; card shows "Nearest street point 14 m away", top line "3 min · longest walk to a daily need", groups "Daily needs" (food market, convenience store, any transport stop) and "Also nearby" (stop with ≤ 20 min service, public open space, large green space), each row "{m} m · {min}"; bar scale 0–1.2 km with dashed mark at 500 m (41.7 %); footnote "Along streets, at 4.8 km/h. Address not stored."; `outside` / `no_street_point` / `not_found` render their messages and no rows; a null row reads "No route result"; Escape / close button hides card and pin.
- [ ] **Step 2–4:** run FAIL → implement → run PASS (same vitest command, the two files).
- [ ] **Step 5: Commit** `feat(overview): address lookup card`

### Task 7: Four topics and footer

**Files:**
- Create: `svelte/src/lib/components/project/home/ProfileTopic.svelte`, `topics.ts`
- Modify: `+page.svelte`, messages
- Test: `ProfileTopic.svelte.test.ts`, `topics.test.ts`, `overview-page.svelte.test.ts`

**Interfaces:**
- Consumes: `ProfileMap`, `citySummaryQuery` (`figures`, `heat_window`), access views (`pt_gtfs_freq_20`, `large_public_green_space`), grid raster URLs from the workspace descriptor for `local_walkability` and `urban_heat_guhvi_class`, Task 8 deep link.
- Produces: `TOPICS: Topic[]` in `topics.ts`, each `{id, titleKey, introKey, figures: {slug, labelKey}[], map: MapSpec, metric: string, definitionKey}`:
  1. Walkability and destination access — `pop_pct_nh_population_density_meets_threshold`, `pop_pct_nh_intersection_density_meets_threshold`, `pop_pct_access_500m_fresh_food_market_score`, `pop_pct_access_500m_convenience_score`; map `local_walkability`, `WALK_BREAKS`.
  2. Public transport access — `…pt_any_score`, `…pt_gtfs_freq_20_score`, `…pt_gtfs_freq_30_score`; map access view `pt_gtfs_freq_20` median distance.
  3. Public open space and green cover — `…large_public_green_space_score`, `…public_open_space_any_score`, `green_cover_pct` (label "vegetation cover in satellite imagery"); map access view `large_public_green_space`.
  4. Urban heat exposure and vulnerability — `pop_pct_urban_heat_guhvi_class_5_most_vulnerable` ("live in the most heat-vulnerable areas (class 5 of 5)"), `pop_urban_heat_land_surface_temp_c` ("mean surface temperature, {heat_window}"); map `urban_heat_guhvi_class`, classes 1–5.
  Definition panel texts: the spec's "Definition panels (exact copy)", the heat one filled from `heat_window`.

- [ ] **Step 1: Failing tests** — topics render in spec order; a topic whose figures are all absent is not rendered; no GTFS → ≤ 20 / ≤ 30 rows absent and transport map falls back to `pt_any`; no heat → heat topic absent; each topic has a closed `<details>` "How this is measured" with the exact copy and an "Explore in Analysis →" link to `analysis?metric=<family>`; footer text verbatim.
- [ ] **Step 2–4:** run FAIL → implement → run PASS.
- [ ] **Step 5: Commit** `feat(overview): report topics with maps and definitions`

### Task 8: `?metric=` deep link into Analysis

**Files:**
- Modify: `svelte/src/lib/analysis/resultsController.svelte.ts` (default-pick effect ~:123-135), `svelte/src/routes/projects/[project_id]/analysis/+page.svelte`
- Test: `svelte/src/lib/analysis/controllers.test.ts`, `analysis-page.svelte.test.ts`

**Interfaces:**
- Produces: Analysis opened with `?metric=<ProjectMetric.key>` selects that family once metrics load (hidden metrics included, as the existing comment allows); an unknown key falls back to the normal default; the param is read once, not re-applied after the user picks another metric.

- [ ] Steps: failing tests (known key selected; unknown key → default; user change sticks) → run FAIL → implement via a `url` getter into the controller, consumed in the default-pick effect → run PASS → commit `feat(analysis): open a metric from a link`. Task 7's links depend on this; do Task 8 before Task 7.

### Task 9: Final checks

- [ ] `make test-fast` → all pass (known unrelated failure: `test_indicator_listing_reflects_computed_status`).
- [ ] `make lint type-check` → clean.
- [ ] `cd svelte && npm test && npm run check && npm run lint && npm run build` → all pass (bundle budget included).
- [ ] Run the app (`make dev`), open the Las Palmas project Overview; screenshot with Playwright (the browser pane draws no basemap tiles); check light and dark, phone width, the example address, an address outside the region.
- [ ] Update `CHANGELOG.md`; commit `docs: changelog for the city profile`.

Order: 1 → 2 → 3 → 4 → 8 → 5 → 6 → 7 → 9.
