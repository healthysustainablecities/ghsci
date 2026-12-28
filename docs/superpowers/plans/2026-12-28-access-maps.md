# Access Maps (Within | Distance) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An access indicator in Analysis can be read as "Residents within 500 m (%)" or as "Walking distance (km)", and every classed map on Analysis and the Overview has one compact legend.

**Architecture:** The access view answer (`GET …/access/{key}/view`) also counts the squares and residents per class at the limits it is asked for. The web app asks for it with `statistic=median_distance` to paint the distance rasters that already exist, and folds 125 m counts into both the small chart and the legend's shares. One legend component, `GraduatedLegend`, serves both pages; `ClassLegend` goes.

**Tech Stack:** FastAPI, NumPy, DuckDB/PostgreSQL adapters (untouched), SvelteKit with Svelte 5, svelte-query, MapLibre, Paraglide.

**Spec:** `docs/superpowers/specs/2026-12-28-settings-and-walking-distance-design.md`, part A.

## Global Constraints

- New branch from `main`, after pull request 1138 is merged. One pull request for this plan.
- Labels exactly: switch `Within` | `Distance`; titles `Residents within 500 m (%)` (the distance follows the slider) and `Walking distance (km)`; chart `Walk to the nearest {destination}` with `Share of residents at each distance`; icon `Show classes`; note `Uncoloured squares have no street to measure from.` "Residents", never "people". No median or "typical" figure anywhere.
- Walking limits: 0.25, 0.5, 1, 1.5, 2 km, those up to the search distance; last class `>{last limit}`. Chart bars: 125 m, the last one beyond the search distance or 2 km.
- Colours: scale `access`, dark = good access, so reversed for distance. No new colour anywhere but `src/ghsci/colours.json`.
- Reuse `DistributionChart`, `distributionBars`, `MapControlBar`, `Segmented`'s radio group, `legendClasses`, `class_totals`. No second chart, no second legend.
- Stage files by name. `make generate-api` after the route changes, both generated files committed. Texts in `messages/en.json` and `messages/es.json` (Spanish stays draft in `es.review.json`).
- Read `/Users/rschifan/Desktop/projects/ghsci/DESIGN.md` before any component. Never commit it.
- `$PY` is the Python of an installed environment: `make install-dev` in the worktree, then `.venv/bin/python`.
- Nothing in this plan edits a file of the indicators' shared identity (`src/ghsci/indicators/`, `src/ghsci/distributions.py`): no project is recomputed.
- Run only the touched tests per task; one full run in Task 8.

## Review Focus

1. A city where no street point reached the destination: only the no-result squares exist, `distance_raster_key` is null. The map paints them in the last class; it must not say "not yet" or fail. (Task 5)
2. Switching while the next raster loads: the old map, its colours, its title and its shares stay together until the new tiles are in. (Task 5)
3. A search distance under 2 km (1 km): limits 0.25, 0.5, 1 and `>1`; no limit or bar past 1 km; colours keep their meaning. (Tasks 3, 4)
4. A shared link `?view=distance` opened on an indicator without a distance (walkability, daily living amenities): shows it normally, no switch. (Task 4)
5. A run holding the project (409) while the reader switches: the present map stays and the switch answers when the run lets go. (Task 4)

## File structure

| File | Change |
|---|---|
| `src/ghsci/orchestration/rasters.py` | both extra rasters are cut from the median view, new key tags |
| `src/ghsci/api/class_counts.py` (new) | checked breaks and people per class, moved from `indicator_results.py` so both routes share them |
| `src/ghsci/api/routes/access.py` | `breaks` in, `classes` out |
| `src/ghsci/colours.json`, `colours.py`, `svelte/src/lib/colours/index.ts`, `app.d.ts` | `classes`, `walking_distance_km` |
| `svelte/src/lib/choropleth/walking.ts` (new) | limits, scale, chart limits and folding of the walking distance |
| `svelte/src/lib/analysis/accessController.svelte.ts`, `api/access.ts`, `areasController.svelte.ts` | the reader's view |
| `svelte/src/lib/components/analysis/AccessDistanceControl.svelte` | the switch and the small chart |
| `svelte/src/lib/components/layers/GraduatedLegendImplementation.svelte` | the compact legend |
| `svelte/src/lib/components/results/ResultsMapImplementation.svelte` | second raster, hover text |
| `svelte/src/lib/components/project/home/*` | same limits and legend; `ClassLegend.svelte` deleted |

---

### Task 1: The walking distance counts every street point

**Files:**
- Modify: `src/ghsci/orchestration/rasters.py:261-361`
- Test: `tests/integration/test_access_view_api.py`

**Interfaces:**
- Produces: `view_raster_key(..., raster=...)` keeps its signature. `distance` holds each square's median over all its street points; `no_result` holds `1.0` where that median is past the search.

`cell_values` already takes that median for `median_distance`. `indicators/access_views.py` is NOT edited here: it is part of every indicator's identity, so an edit recomputes every project, and the Settings plan (its Task 2) already causes one such recompute. `raster_cell_values` and the `raster` parameter lose their last reader and are deleted there.

- [ ] **Step 1: Write the failing test**, beside `test_a_square_with_no_distance_is_drawn_only_in_the_no_result_raster`: `test_the_two_rasters_draw_the_median_of_all_points`, for `SHORT` (`bar`; with `convenience` no square of the fixture changes, so it proves nothing). Read both rasters back as that test does. For every square holding a street point: exactly one raster has a value there; the `distance` one equals `square_values` under `statistic="median_distance"` where that is within the search; and at least one square with a reached point is in `no_result`.
- [ ] **Step 2: Run it.** `$PY -m pytest tests/integration/test_access_view_api.py -q`. Expected: FAIL on the equality with the median view.
- [ ] **Step 3: Implement.** For `raster` set, `view_raster_key` calls `square_values` without `raster=`, with `view.model_copy(update={"statistic": "median_distance"})`, then keeps the finite values (`distance`) or `1.0` where the value is `None` (`no_result`). A finite median above `search_horizon(…)` counts as past the search too: the network leg alone is capped in one methodology, so a distance can end a little beyond (`_accessibility_core.py:537`), and `region_view` already answers `None` there. Digest tag `f"access_median_{raster}_raster"`, so old files are never read again. Delete `test_no_result_raster_marks_only_squares_whose_points_all_lack_a_distance`, which tests the old rule, and read the median view in the test that passes `raster=` to `square_values` (line 715). Correct the docstrings that state the old rule: `rasters.py:279-281` and `routes/access.py:99-104` (its text is in the generated API files: `make generate-api`).
- [ ] **Step 4: Run** the file and `tests/unit/test_access_views.py`. Expected: PASS. `make lint type-check`: clean.
- [ ] **Step 5: Commit** `fix(access): a square's walking distance counts the street points that reach nothing`.

### Task 2: The access view counts its classes

**Files:**
- Create: `src/ghsci/api/class_counts.py`
- Modify: `src/ghsci/api/routes/indicator_results.py`, `src/ghsci/api/routes/access.py`, generated API files
- Test: `tests/integration/test_access_view_api.py`

**Interfaces:**
- Produces:

```python
# class_counts.py
MAX_BREAKS = 24
def checked_breaks(breaks: list[float]) -> list[float]: ...   # 422 as today
def cell_class_counts(
    backend: ProjectBackend, values: Mapping[FeatureId, float], breaks: Sequence[float]
) -> tuple[list[int], list[float] | None]: ...  # squares, whole-cell residents

# access.py
class AccessViewClasses(BaseModel):
    breaks: list[float]
    cells: list[int]
    population: list[float] | None
# AccessViewResponse.classes: AccessViewClasses | None   (None unless breaks are given)
# query: breaks: Annotated[list[float] | None, Query()] = None
```

- [ ] **Step 1: Write the failing tests.** `City` is a plain dataclass: write `_view(city, key, **query)`, `_classes(city, key, breaks)`, `_no_result_squares(city, key)` (squares whose median view is `None` or past the search) and `_squares_with_a_point(city, key)` as module functions beside `_get` and `_ok`, and read `city.view(…)` below as them.

```python
def test_the_view_counts_its_squares_at_the_limits_asked(city: City) -> None:
    view = city.view("bar", breaks=[20, 40, 60, 80])
    stored = city.classes("bar", breaks=[20, 40, 60, 80])  # format=classes
    assert view["classes"]["cells"] == stored["cells"]
    # Sums of the same fractions in another order.
    assert view["classes"]["population"] == pytest.approx(stored["population"])

def test_squares_that_reach_nothing_are_in_the_last_class(city: City) -> None:
    near = city.view("bar", statistic="median_distance", breaks=[500, 1000])
    assert near["classes"]["breaks"] == [500, 1000]
    assert near["classes"]["cells"][-1] >= city.no_result_squares("bar") > 0
    assert sum(near["classes"]["cells"]) == city.squares_with_a_point("bar")

def test_no_limits_no_counts(city: City) -> None:
    assert city.view("bar")["classes"] is None

@pytest.mark.parametrize("breaks", [[2, 1], [1, 1], list(range(25))])
def test_bad_limits_are_422(city: City, breaks: list[float]) -> None: ...

def test_limits_are_of_the_whole_city_only(city: City) -> None:
    """422 with ``unit=area:…``: an area view has no squares of its own."""
```

The fixture's reporting scope holds all 610 squares, so add `test_only_squares_in_the_reporting_scope_count`: in the module that counts, patch `reporting_scope_feature_ids` to give half of them for `grid_cell` and to pass other grains through, and `sum(cells)` falls to those.

- [ ] **Step 2: Run.** Expected: FAIL, `classes` is not in the answer.
- [ ] **Step 3: Implement.** Move `_checked_breaks`, `_MAX_BREAKS` and the population read out of `indicator_results.py` into `class_counts.py`, and use them in both routes. In `_read`, with `breaks` given: `square_values` of the requested view, `None`, or more than the search, as `math.inf` when `statistic` is `median_distance` and left out otherwise, limited to `reporting_scope_feature_ids(backend, "grid_cell")`.
- [ ] **Step 4: Run** `tests/integration/test_access_view_api.py` and the tests of `indicator_results`. Expected: PASS. Then `make generate-api` and `make lint type-check`. The generated type requires `classes`: add `classes: null` to `accessController.svelte.test.ts:16-32` and `svelte/tests/e2e/deterministic/artifact-fixtures.ts:1124-1147`, and `npm run check` passes.
- [ ] **Step 5: Measure.** Time the view with and without `breaks` on the largest local city already built, read-only, second request (warm cache). Write both numbers in the commit body. If `breaks` adds more than 300 ms, keep the squares' values in `RunScopedInputCache` under the raster key's digest and measure again.
- [ ] **Step 6: Commit** `feat(api): the access view counts squares and residents per class`.

### Task 3: The class count and the walking limits in one file

**Files:**
- Modify: `src/ghsci/colours.json`, `src/ghsci/colours.py`, `src/ghsci/reports/classes.py:21,60-68`, `src/ghsci/reports/figures.py:364-426`, `svelte/src/app.d.ts`, `svelte/src/lib/colours/index.ts`, `svelte/src/lib/choropleth/{classification,fixedScales,index}.ts`, `svelte/src/lib/components/analysis/areaModel.ts:25`, `svelte/src/lib/components/project/home/topics.ts` (percent breaks)
- Create: `svelte/src/lib/choropleth/walking.ts`, `walking.test.ts`
- Test: `tests/unit/test_colours.py`, `svelte/src/lib/choropleth/classification.test.ts`

**Interfaces:**
- Produces: `colours.json` keys `"classes": 5`, `"walking_distance_km": [0.25, 0.5, 1, 1.5, 2]`. Python `colours.CLASSES: int`, `colours.percent_breaks() -> tuple[float, ...]`. Web `CLASSES: number`, `WALKING_LIMITS_M: readonly number[]` from `#lib/colours`, and:

```ts
// walking.ts: metres in, kilometres only where written
export function walkingScale(horizon: number): ChoroplethScale;      // open above, colours reversed
export function walkingBars(horizon: number): number[];              // multiples of 125 below the end, then the end: min(horizon, 2000)
export function foldClasses(tally: ClassTally, breaks: readonly number[]): ClassTally | null;
export const kilometres: (metres: number) => string;                 // "0.25", "1.5", "2"
export const walkingText: (metres: number) => string;                // "350 m", "1.4 km"
```

- [ ] **Step 1: Write the failing tests**

```ts
test('the limits stop at the search distance and the last class is open', () => {
	const scale = walkingScale(2000);
	expect(scale.breaks).toEqual([250, 500, 1000, 1500, 2000]);
	expect(scale.colors).toEqual(scaleColours('access', 6, true));
	expect(legendClasses(scale, null).at(-1)).toMatchObject({ low: 2000, open: 'above' });
	expect(walkingScale(3000).breaks).toEqual(scale.breaks);
});
test('a colour keeps its meaning when the search is short', () => {
	const short = walkingScale(1000);
	expect(short.breaks).toEqual([250, 500, 1000]);
	expect(short.colors.slice(0, 3)).toEqual(scaleColours('access', 6, true).slice(0, 3));
	expect(short.colors.at(-1)).toBe(scaleColours('access', 6, true).at(-1));
});
test('every class limit is a bar limit, so the bars fold into the classes', () => {
	const bars = walkingBars(2000);
	expect(bars).toHaveLength(16);
	expect(walkingBars(700)).toEqual([125, 250, 375, 500, 625, 700]);
	const cells = Array.from({ length: 17 }, (_, i) => i + 1);
	const folded = foldClasses({ breaks: bars, cells, population: cells }, walkingScale(2000).breaks)!;
	expect(folded.cells).toEqual([3, 7, 26, 42, 58, 17]);
	expect(foldClasses({ breaks: [100], cells: [1, 2], population: null }, [250])).toBeNull();
});
```

`classification.test.ts`: with `classes` mocked to 7, `percent` gives 6 limits, density 7 classes, while `ndvi` and a metric with its own `range` keep 5. `test_colours.py`: the report's percent breaks and class count come from the file; `heat_vulnerability` by grid keeps `(1.5, 2.5, 3.5, 4.5)`; a report map with 7 classes gets 7 different colours.

- [ ] **Step 2: Run.** Expected: FAIL, `walking.ts` is missing.
- [ ] **Step 3: Implement.** The open lowest class needs `open: 'above'` alone: `ChoroplethScale.open` becomes `'above' | 'both'` (`fixedScaleFor` passes `'both'`; the walk starts at a real 0). The present `open: true` in `legend.test.ts:68` and `areaModel.test.ts:159` becomes `'both'`. `class_colours(scale, count)` samples the scale at `max(count, 5)` colours instead of five, so its answers up to five classes do not change (its docstring says that with more than five classes a map with fewer groups can differ by a shade from the web's); the kinds pinned at five are pinned by their break lists. Vegetation cover in percent follows `classes`; only the vegetation index is pinned.
- [ ] **Step 4: Run** the listed tests, `tests/unit/test_report*` and `npm run check`. Expected: PASS, and `class_breaks.json` unchanged.
- [ ] **Step 5: Commit** `refactor(colours): the number of classes and the walking limits live in colours.json`.

### Task 4: The reader's view: Within or Distance

**Files:**
- Modify: `svelte/src/lib/api/access.ts`, `queryKeys.ts:98`, `svelte/src/lib/analysis/accessController.svelte.ts`, `areasController.svelte.ts`, `svelte/src/lib/components/analysis/{areaModel.ts,AccessDistanceControl.svelte,panels/AreasPanel.svelte}`, `svelte/src/routes/projects/[project_id]/analysis/+page.svelte`, `messages/*.json`
- Test: `accessController.svelte.test.ts`, `areasController.svelte.test.ts`, `analysis-page.svelte.test.ts`; create `AccessDistanceControl.svelte.test.ts`

**Interfaces:**
- Consumes: `walkingScale`, `walkingBars`, `foldClasses` (Task 3); `classes` in the answer (Task 2).
- Produces:

```ts
export type AccessMode = 'within' | 'distance';
// accessAnswerQuery input gains `mode: AccessMode` and `breaks: readonly number[]`, both in its key
// createAccessController input gains `mode: AccessMode`
interface AccessController {            // added to the present members
	readonly mode: AccessMode;          // of the answer on screen, not of the one asked for
	readonly tally: ClassTally | null;  // at the breaks of the answer: bars when 'distance'
	readonly paint: { url: string | null; none: string | null; scale: ChoroplethScale } | null;
}                                       // replaces `rasterUrl`; null: the published raster stands
```

- [ ] **Step 1: Write the failing tests**
  - Controller: `mode: 'distance'` asks `statistic=median_distance` with the 125 m breaks and no `threshold_m`; `paint` holds both raster addresses and `walkingScale(horizon_m)`. `mode: 'within'` asks the percent breaks at any slider distance, so `tally` follows the slider. Going back to `within` restores the distance held before. A 409 on the new mode keeps the last answer, with `mode` still the old one.
  - The request for the areas never carries `breaks`: the server refuses them there (Task 2).
  - Areas: under `distance`, an area's value is its median in metres. A null group (past the search) is painted in the last class, through `horizon_m + 1` in the painted values only; its row has `value: null` and `beyond: true`. A missing group (nobody lives there) has no value. `areaTally` counts a row beyond, and its residents, in the last class. Rows sort nearest first, those beyond last; `reference` and `cityValue` are null, so no city median shows.
  - The areas' CSV stays the published figures, whatever is on the map.
  - Areas panel: under `distance` the column is `Walking distance`, figures use `walkingText`, a row beyond reads `More than 2 km`, and there is no "Whole city" row.
  - Control: a radio group named "Show" with `Within` and `Distance`; `Within` shows the slider and the city's percentage as today; `Distance` shows the small chart and `Residents`, which opens the title, `Share of residents at each distance` and the full chart.
  - Page: `?view=distance` opens on the walking distance; choosing it writes `view=distance` with `replaceState` and keeps `metric`; `Within` removes it; the address also gets the `metric` on screen whenever `view` is written, and again when another indicator is picked while `view=distance` is there, so that the link opens the same map; `Distance` stays chosen from one access indicator to the next; on walkability with `?view=distance` there is no switch and its own distribution shows.
- [ ] **Step 2: Run** the four files with `npx vitest run`. Expected: FAIL.
- [ ] **Step 3: Implement.** The horizon comes from the published answer, which is already read first, so the breaks are known before the distance is asked for. The mode is state of the page, read once from the address: SvelteKit's `replaceState` does not change `page.url`. The switch goes inside `MapControlBar`'s children, before the slider or the chart, built on `ui/radio-group` with quiet text: the chosen word in the foreground colour with a thin underline, no pill (owner). `MapRangeControl` gets a `lead?: Snippet` for it. At 375 px the bar stays one line: the "· 6 min" text gives way first. Chart text through messages `access_view_within`, `access_view_distance`, `access_view_show`, `access_chart_title` (`Walk to the nearest {destination}`), `access_chart_note`, `access_chart_open` (`Residents`). Load the chart through `DeferredComponent`, as `MetricDistribution` is, to stay inside the page's bundle limit.
- [ ] **Step 4: Run** the four files and `npm run check`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(analysis): access can be read as a walking distance`.

### Task 5: Drawing the walking distance

**Files:**
- Modify: `svelte/src/routes/projects/[project_id]/analysis/+page.svelte:135-175`, `svelte/src/lib/analysis/resultsController.svelte.ts` (`PaintFrame`), `svelte/src/lib/components/results/{ResultsMap,ResultsMapImplementation,AreaChoroplethLayer}.svelte`, `svelte/src/lib/async/rasterReady.svelte.ts`
- Test: `analysis-page.svelte.test.ts`, `rasterReady.svelte.test.ts`

**Interfaces:**
- Consumes: `AccessController.paint`, `walkingText`.
- Produces: `PaintFrame` gains `noneUrl?: string | null` (squares with no result, painted in the last colour) and `format?: (value: number) => string` (hover). `rasterReady(urls: () => readonly string[], …)`: ready when all are in.

- [ ] **Step 1: Write the failing tests**
  - `rasterReady` waits for both addresses, and for one when only one is given.
  - The page holds the whole frame (addresses, scale, title, shares) until the next one is ready; none of them changes alone.
  - `distance_raster_key: null` with a no-result raster: it is painted, no "map not yet" and no "map failed".
  - Hover says `350 m`, `1.4 km`, and `More than 2 km` on a no-result square; areas say the same. Never "none within": up to half of such a square's street points may have reached one.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** `held` in the page keeps `{ paint: PaintFrame; title: string; tally: ClassTally | null; mode: AccessMode }`; the squares' legend (title, shares, colours) and the small chart read these. The slider's distance and percentage keep reading `access.value` and `access.current`, as today, so that a share never stands beside another distance. The switch's chosen word follows the reader at once. With areas on the map nothing is held: their legend follows `areas.frame` and the mode of the answer it was made from. The no-result raster is a second `ValueRasterLayer` with a one-colour scale and its own tooltip. Message `access_more_than` = `More than {distance}`.
- [ ] **Step 4: Run** both files. Expected: PASS.
- [ ] **Step 5: Commit** `feat(analysis): draw the walking distance and the squares that reach nothing`.

### Task 6: One compact legend

**Files:**
- Modify: `svelte/src/lib/components/layers/{GraduatedLegendImplementation,GraduatedLegend}.svelte`, `svelte/src/lib/choropleth/legend.ts`, `analysis/+page.svelte:515-600`, `messages/*.json`
- Test: `GraduatedLegend.svelte.test.ts`, `GraduatedLegend.layout.svelte.test.ts`

**Interfaces:**
- Produces: `GraduatedLegend` props `title: string` (short, with the unit), `fullName: string`, `format?: (value: number) => string`, `notes?: string[]`. `shareBar` and `label` go. `LegendClass.squares: number | null` (0–1), beside `share`.

- [ ] **Step 1: Write the failing tests**

```ts
// closed: the bar, its limits, nothing else
expect(ticks(walkingScale(2000))).toEqual(['0', '0.25', '0.5', '1', '1.5', '2', '>2']);
expect(ticks(percentScale)).toEqual(['0', '20', '40', '60', '80', '100']);
// open: Value | Squares | Residents, both as shares of the city
// tally: cells [29, 29, 23, 8, 3, 8], population [45, 23, 21, 7, 2, 2]
expect(row(0)).toEqual(['0–0.25 km', '29%', '45%']);
```

  Also: a thin line at each end of the bar and an outline around it; no gap before the last class; the button says `Show classes` / `Hide classes`; the notes show only when open; out-of-date mark, information, hide, opacity, benchmark and whole city still work (the present tests, kept); buttons are 44 px under `pointer: coarse`; closed at first at every width; the table still readable by a screen reader when closed.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Titles: `Residents within {distance} (%)`, `Walking distance (km)`, else the indicator's name and unit. Where two limits would touch at the legend's width (15rem), leave out every second one, never the ends. The access information button opens `access_about_within`: "A square's value is the share of its street points within {distance} of {destination}. It is not a count of residents." For distance, `access_about_distance`: "The middle walking distance of the square's street points. A point that reaches nothing within {horizon} counts as the farthest." Replace `legend_column_people` with `Residents` and `legend_column_cells` with `Squares`. Notes: the uncoloured squares, only for an access view in Analysis and where `measure.streets` on the Overview (elsewhere an unpainted square means nobody lives there, or nothing was counted), and never on the areas' legend, which gets neither note; and, when the search goes past the last limit (3 km, or 700 m with a last limit of 0.5 km), `>{last limit} km includes squares where nothing was found within {horizon}.` The areas' legend uses the same component; its column `Areas` keeps the counts it shows today. `a11y_map_alternatives` says "squares and share of residents".
- [ ] **Step 4: Run** both files and the page's test. Expected: PASS. Remove `access_threshold_legend` and any other message nothing reads.
- [ ] **Step 5: Commit** `feat(web): one compact legend for classed maps`.

### Task 7: The Overview uses the same limits and legend

**Files:**
- Modify: `svelte/src/lib/components/project/home/{topics,profileMap}.ts`, `ProfileMap.svelte`, `ProfileMapImplementation.svelte`, `svelte/src/lib/api/access.ts` (`accessViewQuery`, `walkingMap`), `routes/projects/[project_id]/+page.svelte:350-395`, `docs/adr/0032-one-set-of-classes-per-map.md`
- Delete: `svelte/src/lib/components/project/home/ClassLegend.svelte`
- Test: `topics.test.ts:80-140,285-296`, `ProfileMap.svelte.test.ts`, `overview-page.svelte.test.ts`

**Interfaces:**
- Consumes: `walkingScale`, `kilometres`, `GraduatedLegend`.
- Produces: `MapFrame` carries `scale: ChoroplethScale` in place of `breaks`, `ramp`, `beyond`, `bands`, `horizon`; `MapRaster` gains `tally: ClassTally | null` (access) and `resultSetId: string | null` (a grid result).

- [ ] **Step 1: Write the failing tests**
  - Every walking measure has the scale of `walkingScale(horizon)`, also when its published share uses 400 m.
  - The squares with no result have the last class's colour, and the legend has no class of its own for them.
  - The legend shows the shares of squares and residents of an access map (from the view) and a grid result (from `resultClassesQuery`); an input layer such as surface temperature shows its limits without share columns.
  - The benchmark mark, the "all above" and "all below" words, and the heat classes 1 to 5 stay as they are.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** `accessViewQuery` asks `statistic=median_distance` with all five `WALKING_LIMITS_M` as breaks, in its one request, and folds the answer to `walkingScale(horizon_m).breaks`. A grid result's breaks can come from its raster's own values, so `ProfileMap` asks `resultClassesQuery` for `resultSetId` once it has them; `gridRasters` keeps that id beside the address. `walkTo` has no breaks of its own any more; `MeasureMap.reversed` goes if nothing else sets it. ADR 0032: a section "Changed 2026-12-28" with the fixed walking limits, the two readings of access, and the class count in `colours.json`; its last "Two maps still differ" paragraph is corrected.
- [ ] **Step 4: Run** the three files. Expected: PASS.
- [ ] **Step 5: Commit** `feat(overview): the walking maps use the shared limits and legend`.

### Task 8: Check on real cities, and finish

**Files:** `CHANGELOG.md`; `svelte/tests/e2e/deterministic/{artifact-fixtures.ts,view-changes.spec.ts,touch-targets.spec.ts,map-keyboard.spec.ts,artifact-states.spec.ts}`

- [ ] **Step 1:** `map-keyboard.spec.ts:87-110,154-170` reads the legend's old table (`Value`, `Cells`, `People`), and `artifact-states.spec.ts` its colours and buttons: move them to the new legend, keeping what they check. In `artifact-fixtures.ts`, give the access view raster addresses and tiles for both modes (its `raster_key` is null today). Extend `view-changes.spec.ts`: switch to `Distance` and back; the address, the legend title and the painted raster agree at every step.
- [ ] **Step 2:** On a local city, read-only, in the built-in browser: both views, a slider distance of 800 m, my own areas, Overview, dark and light, 375 px. Compare the shares in the legend with a direct count from the project's data. Check that the chart's bars add up to 100 %.
- [ ] **Step 3:** Measure the contrast of the scale's pale end against the light card and the light basemap. Under 1.3:1, make the bar's outline and the squares' edge darker; do not change the scale.
- [ ] **Step 4:** CHANGELOG, "Unreleased": the two views; the new legend; the Overview's limits; the corrected distance.
- [ ] **Step 5:** Full run: `make lint type-check test-fast test-integration`; in `svelte/`, `npm run check && npm run lint && npm test`, then `npx playwright test`. Expected: all pass.
- [ ] **Step 6:** Commit. Opening the pull request waits for the owner's word.
