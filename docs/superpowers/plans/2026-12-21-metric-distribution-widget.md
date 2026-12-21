# Metric Distribution Widget Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show, at the top of the Analysis map, how a city's residents are spread over the values of the painted metric, for every metric whose city figure is an average over residents.

**Architecture:** The workspace response says which grid metrics have a distribution, derived from the catalog. The browser picks the bar limits with one pure function, gets the people per bar from the existing `format=classes` read, and takes the headline from the existing city summary. A rounded bar extracted from the access control holds the chart.

**Tech Stack:** FastAPI and Pydantic v2; SvelteKit, Svelte 5 runes, TanStack Query, bits-ui, Paraglide, plain SVG; pytest and vitest browser mode.

**Spec:** `docs/superpowers/specs/2026-12-21-metric-distribution-widget-design.md`

## Global Constraints

- Work in a new worktree on branch `feat/metric-distribution`, cut from a freshly fetched `origin/main`. Copy the spec and this plan into it.
- Do not edit `src/ghsci/indicators/` or `src/ghsci/distributions.py`: either marks every project's results out of date.
- No metric slug or name in the widget, the chart or the page.
- No new dependency. The bars are plain SVG.
- At most 24 limits per count (`_MAX_BREAKS = 24`); the browser sends at most 23.
- New copy goes in `svelte/messages/en.json` and `es.json`, with each new Spanish key marked `"draft"` in `es.review.json`; then `npm run i18n -- --sort`.
- Copy never says that more is better.
- Run only the touched tests while working, and one full run before the pull request.
- Python runs through the project `.venv`. Stage files by name, never `git add -A`.
- Pushing, opening the pull request and merging each need the owner's word.

## Review Focus

- **Everyone meets the target** (target below every value, as in Milan's street connectivity): the target mark is still on the chart. Task 3.
- **The "Dense enough" share is switched off in the project:** the headline becomes the city average and the target mark stays. Task 5.
- **Every square has the same value, or there are no people counts:** no widget, no empty box. Tasks 3 and 5.
- **Switching metric quickly:** the chart, headline and target always belong to the same metric. Task 5.
- **Page opened during a run:** a refused city summary is read again when the run ends. Task 5.

---

### Task 1: The workspace says which metrics have a distribution

**Files:**
- Create: `src/ghsci/api/metric_distribution.py`
- Modify: `src/ghsci/api/workspace.py` (`WorkspaceIndicatorDescriptor`, `_indicator_descriptor`)
- Modify: `openapi.json`, `svelte/src/lib/api/schema.d.ts` (generated)
- Test: `tests/unit/test_metric_distribution.py`

**Interfaces:**
- Produces: `DistributionTarget(value: float, share_slug: str)`, `MetricDistribution(city_slug: str, target: DistributionTarget | None)`, `metric_distributions() -> dict[str, MetricDistribution]` keyed by grid slug.
- Produces: `WorkspaceIndicatorDescriptor.distribution: MetricDistribution | None = None`.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_distribution_goes_with_a_per_resident_city_figure_in_the_same_unit():
    found = metric_distributions()
    assert {grid: d.city_slug for grid, d in found.items()} == {
        "local_nh_population_density": "pop_nh_pop_density",
        "local_nh_intersection_density": "pop_nh_intersection_density",
        "local_walkability": "pop_walkability",
        "local_daily_living": "pop_daily_living",
        "urban_heat_guhvi": "pop_urban_heat_guhvi",
        "urban_heat_exposure_index": "pop_urban_heat_exposure_index",
        "urban_heat_sensitivity_index": "pop_urban_heat_sensitivity_index",
        "urban_heat_adaptive_capability_index": "pop_urban_heat_adaptive_capability_index",
    }


def test_targets_come_from_the_bundled_reference():
    targets = {g: d.target for g, d in metric_distributions().items() if d.target}
    assert targets == {
        "local_nh_population_density": DistributionTarget(
            value=5700, share_slug="pop_pct_nh_population_density_meets_threshold"
        ),
        "local_nh_intersection_density": DistributionTarget(
            value=100, share_slug="pop_pct_nh_intersection_density_meets_threshold"
        ),
    }


def test_the_bars_agree_with_the_stored_share():
    # Five squares: two on the border, one of them without a value.
    values = {"a": 5700.0, "b": 9000.0, "c": 2000.0, "d": 6000.0}
    people = {"a": 100.0, "b": 200.0, "c": 100.0, "d": 40.0, "e": 50.0}
    inside = {"a": 1.0, "b": 1.0, "c": 1.0, "d": 0.9, "e": 0.5}
    _, counted = class_totals(values, [5700.0], people)
    bars = 100 * counted[1] / sum(counted)
    flags = {k: 100.0 if v >= 5700 else 0.0 for k, v in values.items()}
    stored = grouped_population_weighted_mean(
        {"city": list(people)}, flags, people, inside
    )["city"]
    assert bars == pytest.approx(stored, abs=0.5)
```

Add to the same file a test that `_indicator_descriptor` on an `IndicatorListItem` with slug `local_walkability` carries `distribution.city_slug == "pop_walkability"`, and that one with slug `population_per_sqkm` carries `None`.

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/unit/test_metric_distribution.py -v`
Expected: FAIL, `ModuleNotFoundError: ghsci.api.metric_distribution`

- [ ] **Step 3: Implement `metric_distributions()`, cached with `functools.lru_cache`**

For each `published_metrics()` entry with both a `grid_cell` and a `region` grain, include it when the region grain's `basis_note == BASIS_NOTES["per_person"]` and the two slugs have the same `unit` in `indicator_registry`. Targets: for each `REFERENCE_FLAGS` row with `reference == "threshold"`, the value is `load_25city_reference().thresholds[base_slug].criteria` and the share is the row's `share_slug`. Raise if a relationship is not `">="`, because the bars count a value at a limit as above it. Both models are frozen with `extra="forbid"`. Import `ghsci.indicators.metrics` inside the function, as `city_summary.py` does. In `_indicator_descriptor`, set `distribution` from `metric_distributions().get(item.slug)`.

- [ ] **Step 4: Regenerate the API contract**

Run: `make generate-api`
Expected: `openapi.json` and `schema.d.ts` gain `MetricDistribution` and `DistributionTarget`, and nothing else changes.

- [ ] **Step 5: Run the tests**

Run: `.venv/bin/python -m pytest tests/unit/test_metric_distribution.py tests/integration/test_workspace_api.py -v`
Expected: PASS

- [ ] **Step 6: Check that no result goes out of date**

Run in the worktree and in a clean checkout of `origin/main`:
`PYTHONPATH=src .venv/bin/python -c "import ghsci.indicators.builtins; from ghsci.indicators._input_fingerprint import _shared_core_hash as h; print(h())"`
Expected: the same hash twice.

- [ ] **Step 7: Commit** as `feat(api): the workspace says which metrics have a distribution`

---

### Task 2: Up to 24 limits per count

**Files:**
- Modify: `src/ghsci/api/routes/indicator_results.py:72-73`
- Test: `tests/integration/test_indicator_results_api.py` (`test_values_classes_count_cells_and_people_per_class`)

**Interfaces:**
- Produces: `format=classes` accepts 24 `breaks` and answers 422 for 25.

- [ ] **Step 1: Change the test.** In the `bad` list, `list(range(20))` becomes `list(range(25))`. After the loop, add:

```python
    most = client.get(url, params={"format": "classes", "breaks": list(range(24))})
    assert most.status_code == 200
    assert len(most.json()["cells"]) == 25
```

- [ ] **Step 2: Run it to see it fail**

Run: `.venv/bin/python -m pytest tests/integration/test_indicator_results_api.py -k classes -v`
Expected: FAIL, 422 for 24 breaks

- [ ] **Step 3: Set `_MAX_BREAKS = 24`**, with the docstring "The most a distribution chart asks for; a legend has at most nine classes."

- [ ] **Step 4: Run it again.** Expected: PASS

- [ ] **Step 5: Commit** as `feat(api): count people in up to 25 classes`

---

### Task 3: Choosing the bars

**Files:**
- Create: `svelte/src/lib/choropleth/distribution.ts`, `svelte/src/lib/choropleth/distribution.test.ts`
- Modify: `svelte/src/lib/choropleth/index.ts` (export both functions and the type)

**Interfaces:**
- Consumes: `ChoroplethScale`, `ClassTally`; the summary's 101 percentiles (`ValueSummary.values`).
- Produces:

```ts
export interface DistributionBar {
	low: number | null; // null: open below
	high: number | null; // null: open above
	color: string;
	share: number; // 0–1 of the people
}
export function distributionLimits(
	percentiles: ArrayLike<number>,
	domain: readonly [number, number] | null,
	target: number | null
): number[];
export function distributionBars(
	limits: readonly number[],
	counts: ClassTally,
	scale: ChoroplethScale
): DistributionBar[] | null;
```

- [ ] **Step 1: Write the failing tests**

```ts
const spread = (low: number, high: number) =>
	Array.from({ length: 101 }, (_, i) => low + ((high - low) * i) / 100);

test('the target is a limit, on equal round steps', () => {
	const limits = distributionLimits(spread(17, 18_400), null, 5700);
	expect(limits).toContain(5700);
	expect(limits[1] - limits[0]).toBe(1000);
	expect(limits.length).toBeLessThanOrEqual(23);
});
test('a target below every value is still a limit', () => {
	expect(distributionLimits(spread(110, 260), null, 100)[0]).toBe(100);
});
test('a target above every value is still a limit', () => {
	expect(distributionLimits(spread(500, 3000), null, 5700).at(-1)).toBe(5700);
});
test('no limit sits at or below the smallest value', () => {
	const limits = distributionLimits(spread(0, 3), null, null);
	expect(limits[0]).toBeCloseTo(0.2);
	expect(limits.at(-1)).toBeLessThanOrEqual(3);
});
test('a fixed domain gives inner limits only', () => {
	const limits = distributionLimits(spread(20, 60), [0, 100], null);
	expect(limits).toEqual(Array.from({ length: 19 }, (_, i) => 5 * (i + 1)));
});
test('steps have no floating-point tails', () => {
	expect(distributionLimits(spread(0, 3), null, null)).toContain(0.6);
});
test('negative values keep round limits', () => {
	expect(distributionLimits(spread(-7, 5), null, null)).toContain(0);
});
test('one repeated value, or none, has no bars', () => {
	expect(distributionLimits(spread(4, 4), null, null)).toEqual([]);
	expect(distributionLimits([], null, 5700)).toEqual([]);
});

const scale = { breaks: [10, 20], colors: ['a', 'b', 'c'], min: 0, max: 30 };
test('a bar takes its middle colour, an open bar the colour at its limit', () => {
	const bars = distributionBars(
		[5, 12, 25],
		{ breaks: [5, 12, 25], cells: [1, 1, 1, 1], population: [10, 20, 30, 40] },
		scale
	);
	expect(bars).toEqual([
		{ low: null, high: 5, color: 'a', share: 0.1 },
		{ low: 5, high: 12, color: 'a', share: 0.2 },
		{ low: 12, high: 25, color: 'b', share: 0.3 },
		{ low: 25, high: null, color: 'c', share: 0.4 }
	]);
});
test('no people, or counts for other limits, give no bars', () => {
	const counts = { breaks: [5], cells: [1, 1], population: [0, 0] };
	expect(distributionBars([5], counts, scale)).toBeNull();
	expect(distributionBars([5], { ...counts, population: null }, scale)).toBeNull();
	expect(distributionBars([6], { ...counts, population: [1, 1] }, scale)).toBeNull();
});
```

- [ ] **Step 2: Run them to see them fail**

Run: `cd svelte && npx vitest --run src/lib/choropleth/distribution.test.ts`
Expected: FAIL, module not found

- [ ] **Step 3: Implement both functions**

`distributionLimits`: return `[]` when there are no values or the smallest equals the largest. The range is the domain, or the 1st to 99th percentile (`percentiles[1]`, `percentiles[99]`); stretch it to include the target. If its ends are equal, return `[]`. Anchor at the target, else 0. Take the smallest step of 1, 2, 2.5 or 5 × 10ⁿ for which `anchor + k × step` falls in the range at most 23 times. Round each limit with `Number(x.toPrecision(12))`. With a domain, drop limits at either end of it. Without one, keep the target, and drop any other limit at or below the smaller of the lowest value and the target.

`distributionBars`: a value's colour is `scale.colors[number of scale.breaks at or below it]`, as the map's `step` paints it.

- [ ] **Step 4: Run them again.** Expected: PASS

- [ ] **Step 5: Commit** as `feat(web): bar limits for a metric's distribution`

---

### Task 4: The shared map bar and the chart

**Files:**
- Create: `svelte/src/lib/components/map/MapControlBar.svelte`
- Modify: `svelte/src/lib/components/map/MapRangeControl.svelte`
- Create: `svelte/src/lib/components/results/DistributionChart.svelte`, `DistributionChart.svelte.test.ts`
- Modify: `svelte/messages/en.json`, `es.json`, `es.review.json`
- Test (unchanged): `MapRangeControl.svelte.test.ts`, `MapRangeControl.layout.svelte.test.ts`

**Interfaces:**
- Consumes: `DistributionBar` (Task 3).
- Produces: `MapControlBar` props `slotName: string`, `children: Snippet` (left side), `readout: string | null` (null shows the spinner), `reading: boolean` (dims and sets `aria-busy`), `widestReadout?: string`, `details?: Snippet | null` (without it the readout is plain text), `detailsClass?: string` (default `w-72`), `class?: string`.
- Produces: `DistributionChart` props `bars: DistributionBar[]`, `target: number | null`, `format: (v: number) => string`, `label: string`, `size: 'small' | 'full'`.

- [ ] **Step 1: Extract `MapControlBar`.** Move the outer rounded box and the whole readout side (sizer, spinner, popover) out of `MapRangeControl`. The held readout and the escaped explanation stay in `MapRangeControl`, which passes the paragraph as `details`. Pass `slotName="map-range-control"` so `data-slot` does not change.

- [ ] **Step 2: Run the access control's tests, unedited**

Run: `cd svelte && npx vitest --run src/lib/components/map/MapRangeControl`
Expected: PASS

- [ ] **Step 3: Commit** as `refactor(web): the map's top bar is its own component`

- [ ] **Step 4: Add the copy**

| Key | English |
|---|---|
| `distribution_label` | `How residents are spread: {label}` |
| `distribution_under` | `Under {value}` |
| `distribution_from` | `{value} or more` |
| `distribution_target` | `Walking target: {value}` |
| `distribution_readout_target` | `{share} meet the target` |
| `distribution_readout_average` | `Average {value}` |
| `distribution_explain_target` | `{share} of residents live where this is at least {target} {unit}, the level linked to walking for transport.` |
| `distribution_explain_average` | `The average for residents is {value} {unit}. The bars show how residents are spread around it.` |
| `distribution_note` | `Map squares with no value are left out.` |

Spanish, all `"draft"`: `Cómo se reparten los residentes: {label}`; `Menos de {value}`; `{value} o más`; `Objetivo para caminar: {value}`; `{share} alcanza el objetivo`; `Media {value}`; `El {share} de los residentes vive donde este valor es de al menos {target} {unit}, el nivel asociado a caminar como transporte.`; `La media de los residentes es {value} {unit}. Las barras muestran cómo se reparten alrededor de ella.`; `Los cuadrados del mapa sin valor no se cuentan.`

- [ ] **Step 5: Write the failing chart tests**, with three bars (`null–5700`, `5700–6700`, `6700–null`, shares 0.2, 0.3, 0.5), target 5700:
  - `full`: a table named by `label` has rows "Under 5,700" 20%, "5,700 to 6,700" 30%, "6,700 or more" 50%;
  - `full`: hovering the middle bar shows "5,700 to 6,700" and "30%";
  - `full`: "Walking target: 5,700" is shown, and `[data-target]` sits at the boundary between the first and second bar;
  - `small`: an image named by `label`, three `[data-bar]`, `[data-target]` present, no table and no axis text;
  - target `null`: no `[data-target]`;
  - bar heights are in the ratio 0.2 : 0.3 : 0.5.

- [ ] **Step 6: Run them to see them fail**

Run: `cd svelte && npx vitest --run src/lib/components/results/DistributionChart.svelte.test.ts`
Expected: FAIL, component not found

- [ ] **Step 7: Implement `DistributionChart`.** Read the `dataviz` skill first. Equal-width SVG bars from a zero baseline, filled with `bar.color`; the target line in `currentColor`. In `full`, axis labels sit at the limits, thinned to about five and always including the target; the hovered bar's range and share take a fixed line under the chart, so nothing moves. The table is `sr-only`. Reuse `legend_range`, `legend_column_value` and `legend_column_people`, and move the legend's `shareText` helper to `svelte/src/lib/choropleth/shareText.ts` so both use it.

- [ ] **Step 8: Run the tests and the catalogue check**

Run: `cd svelte && npx vitest --run src/lib/components/results/DistributionChart.svelte.test.ts src/lib/components/layers && npm run i18n -- --sort && npm run i18n`
Expected: PASS, no catalogue problems

- [ ] **Step 9: Commit** as `feat(web): a distribution chart that knows no metric`

---

### Task 5: The widget on the Analysis page

**Files:**
- Create: `svelte/src/lib/components/results/MetricDistribution.svelte`, `MetricDistribution.svelte.test.ts`
- Modify: `svelte/src/routes/projects/[project_id]/analysis/+page.svelte`
- Test: `svelte/src/routes/projects/[project_id]/analysis/analysis-page.svelte.test.ts`

**Interfaces:**
- Consumes: Tasks 1, 3 and 4; `resultClassesQuery`, `citySummaryQuery`, `fixedScaleFor`, `formatHeadline`.
- Produces: `MetricDistribution` props `projectId: string`, `item: WorkspaceIndicatorDescriptor`, `summary: ValueSummary`, `scale: ChoroplethScale`, `label: string`, `unit: string`, `cityVersion: string | null`, `class?: string`.

- [ ] **Step 1: Write the failing component tests** (mock `valuesTransport.js` and `client.js` as the page test does):
  - with a target and its share at 88.4: the readout is "88.4 % meet the target", and opening it shows the sentence with "5,700", the note and the table;
  - the share missing from the city figures: the readout is "Average 11.1k" and `[data-target]` is present;
  - no target: the readout is "Average 0.78";
  - population `null`, a failed count, a failed city summary, or no limits: the component renders nothing;
  - `item`, `summary` and `label` change while the new counts are pending: the old bars, readout and name stay together, dimmed, then all change together;
  - `cityVersion` goes from `null` to a value: the city summary is read then, not before.

- [ ] **Step 2: Run them to see them fail**

Run: `cd svelte && npx vitest --run src/lib/components/results/MetricDistribution.svelte.test.ts`
Expected: FAIL, component not found

- [ ] **Step 3: Implement `MetricDistribution`.** The limits come from `distributionLimits(summary.values, fixedScaleFor(item.unit)?.domain ?? null, target)`; the counts from `resultClassesQuery` at those limits with a null minimum. Hold one object `{ bars, readout, target, label, sentence }` and replace it only when the counts and the city figure for the current item are both in. Clear it on an error. Render `MapControlBar` (`slotName="metric-distribution"`, `detailsClass="w-96 max-w-[calc(100vw-2rem)]"`) with the small chart as its children, and the sentence, full chart and note as its details.

- [ ] **Step 4: Run them again.** Expected: PASS

- [ ] **Step 5: Write the failing page tests**
  - a painted grid metric with `distribution` shows `[data-slot="metric-distribution"]`, and the status chips start at `top-16`;
  - one without `distribution` does not show it;
  - it goes when the surface is hidden, when an area measure is chosen, and when the selected indicator failed;
  - an access metric shows only `[data-slot="map-range-control"]`;
  - a project without custom areas gets its headline from `/city-summary`.

- [ ] **Step 6: Run them to see them fail**

Run: `cd svelte && npx vitest --run "src/routes/projects/[project_id]/analysis/analysis-page.svelte.test.ts" -t distribution`
Expected: FAIL

- [ ] **Step 7: Wire the page**

```ts
/** The painted metric's distribution is on the map. */
const showDistribution = $derived(
	!!frame?.item.distribution && !areaSlug && !areaFrame && !selectedFailed && results.indicatorVisible
);
```

Place it beside `MapRangeControl` with the same phone classes. Load it with `{#await import('#lib/components/results/MetricDistribution.svelte') then module}` and an empty `{:catch}`, because a widget that cannot load must not cover the map with an error. Pass `cityVersion` as the city result-set ids, or `null` while `city_indicators.status === 'updating'`. The status chips' `top-16 max-sm:top-28` applies when either control is shown.

- [ ] **Step 8: Run the page tests and the type check**

Run: `cd svelte && npx vitest --run "src/routes/projects/[project_id]/analysis/analysis-page.svelte.test.ts" && npm run check`
Expected: PASS, no errors

- [ ] **Step 9: Commit** as `feat(web): how residents are spread, on the Analysis map`

---

### Task 6: Check it on real cities and finish

**Files:**
- Modify: `CHANGELOG.md` (one line under Unreleased), `docs/architecture/17_API_DESIGN.md` and `18_FRONTEND_ARCHITECTURE.md` (where they describe the workspace response and the Analysis map)
- Modify: the spec, only for what the real check changes

- [ ] **Step 1: Look at the four walking metrics on a real local city**, in light and dark, at desktop width and 375 px. Check the numbers against the spec's Evidence table: Las Palmas, 88.4% for density and 97.5% for connectivity. The local projects were last run in October, so expect to recompute one first. If the local app asks for a sign-in, the owner signs in.
- [ ] **Step 2: Look at the four heat metrics on one project with heat results.** No local project checked has any, so ask the owner which project to use, or say plainly that heat was not checked.
- [ ] **Step 3: Decide on Daily living amenities.** If its spiky bars mislead, tell the owner before changing the rule.
- [ ] **Step 4: Write the changelog line and the two doc updates.** The line says that no project needs a new run.
- [ ] **Step 5: Run everything once**

Run: `make lint && make type-check && make test-fast && make test-integration`, then `cd svelte && npm run lint && npm run check && npm test && npm run profile:bundle`
Expected: all pass; the Analysis page's first-load growth stays under the 15 KiB budget.

- [ ] **Step 6: Commit** as `docs: the metric distribution widget`
- [ ] **Step 7: Ask the owner** whether to push and open the pull request, with screenshots from Steps 1 and 2.
