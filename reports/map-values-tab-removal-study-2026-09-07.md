# Removing the "Map values" tab — impact study

Date: 2026-09-07. Frontend at `main` (6b0658f0).
Scope: the `distribution` entry of the Analysis rail (label "Map values", bar-chart icon), i.e. `DistributionPanel.svelte` and everything only it uses.

## 1. What the tab is

Registry entry in `svelte/src/lib/analysis/panels.ts`: `{ id: 'distribution', label: 'Map values', component: DistributionPanel, isAvailable: hasMapIndicators }`. It is the default tab for every user (`stores/analysisPanels.svelte.ts`, `DEFAULTS.activePanelId = 'distribution'`) and the tab the onboarding tour opens twice (steps "Map values" and "Choose an indicator", both `reveal: DISTRIBUTION_PANEL`).

Body (`components/analysis/panels/DistributionPanel.svelte`, 67 lines), top to bottom:

| Block | Source | Only here? |
|---|---|---|
| Indicator label, plain-language summary, unit · grain | `workspace.selectedMetric` | Yes. The picker shows the summary only inside its open dropdown; the legend shows label + scale caveat, never the unit sentence |
| Loading skeleton (`aria-busy`) | `workspace.metricLoading` | Yes, but the map already dims and shows a "Loading…" overlay |
| Histogram: hover-preview, drag-brush, keyboard filter, screen-reader bin table, "peak N of M" / "Approximate distribution · N values" | `DistributionChart` (569-line implementation) | Yes |
| Export CSV / GeoJSON links | `ExportMenu` (19 lines) | Yes, sole consumer |

Not in the tab: the "Select an indicator" picker and the visibility toggle. The rail renders `IndicatorsSelector` above whichever panel is active (`AnalysisRailImplementation.svelte:138-142`). Map, legend, City summary and Input layers are untouched by anything below.

## 2. Why the plot reads as useless, verified against the code

1. **Access scores are binary at grid grain.** `pct_access_500m_*_score` is 100 for every cell inside the walk isochrone and 0 outside, so the histogram is two spikes. The chart's own comment (`DistributionChartImplementation.svelte:92-99`) and the fixture in its test describe exactly this shape. The one number the plot carries, the share of cells at 100, is an unweighted cell count. The City summary tab already shows the population-weighted figure the pipeline stored, which is the correct aggregate.
2. **For tile-baked metrics the histogram is not of the data.** When the metric is in `baked_indicators` the client fetches `format=summary`, a 101-point percentile sample (`src/ghsci/api/routes/indicator_results.py:419-455`), and bins those 101 stops. Bar heights are counts of quantile stops, so the shape is flat by construction except where values repeat. The screenshot ("Approximate distribution · 130.7k values") is this case: 101 numbers standing in for 130.7k. ADR 0009 §6 accepted this knowingly ("labels its histogram as a sample").
3. **The controls that would make it informative were never wired.** `ResultsSelection` carries `chartKind` (violin), `axisScale` (log) and `binCount`, and the chart implements all three, but no component calls `setChartKind`, `setAxisScale` or `setBinCount`. Violin and log axis are unreachable; the bin count is always 28, which on a 0–100 domain yields 20 bins.
4. **The legend already carries the actionable part.** `scaleNote` (`lib/choropleth/scale.ts:101`) prints "N of M classes in use — X% of cells in one class" under the legend. That is the crowding fact a histogram is for.

## 3. What is lost

| Capability | Users notice? | Mitigation |
|---|---|---|
| Drag-to-filter and hover-preview of the map by value range, with keyboard filter and aria-live announcements | Only if used. No telemetry exists; the tour advertises it | None cheap. A range slider on the legend would restore it without a plot (option C) |
| Export CSV / GeoJSON | Yes, sole UI entry point | Move `ExportMenu` under the picker or into City summary (a two-line change) |
| Always-visible indicator description (summary sentence, unit, grain) | Yes | Move the 14-line block into `IndicatorsSelector` or the legend |
| Values-loading skeleton | No, the map already signals it | None needed |
| Screen-reader bin table | No, it exists only to mirror the chart | None |
| Default landing tab | Yes, the first tab becomes City summary (one big number) | Pick the new default explicitly |

## 4. What does not change (pre-empting false savings)

- **Network.** The choropleth scale and legend are computed client-side from the same values (`lib/analysis/resultsController.svelte.ts:211-218`), and non-baked metrics join the value columns onto tiles by feature id. So `format=arrays`, `format=summary`, `/feature-ids`, `HeldFrame` and `paintedValues` all stay. A metric switch costs the same bytes with or without the chart.
- **Server.** `percentile_sample` (also used by `api/layers_service.py:206`), the summary format and the export endpoint stay. Zero server lines deleted.
- **City summary, Input layers, picker, rail, map.** Untouched.

## 5. What becomes deletable (measured)

| Item | Lines |
|---|---|
| `panels/DistributionPanel.svelte` | 67 |
| `results/DistributionChart.svelte` + `DistributionChartImplementation.svelte` | 17 + 569 |
| `results/DistributionChart.svelte.test.ts` | 93 |
| `stores/resultsSelection.svelte.ts`: chart fields + hover/brush link. Keep `selectedSlug`, `selectedResultSetId`, `selectMetric`, `refreshResultSetId`, `clear` | ≈70 of 108, and 4 of 7 cases in its test |
| `results/ResultsMapImplementation.svelte`: rAF-coalesced `mapRange` block, `selection` prop, two `setHoveredValue` calls | ≈30 |
| `results/choroplethOpacity.ts`: `range` / `inRange` branch and its tests | ≈10 + tests |
| `AnalysisWorkspace`: `values`, `distributionCount`, `metricLoading` and their page getters | ≈15 |
| `messages/en.json`: 15 `distribution_*` keys, 2 `tour_values_*` keys | 17 |
| `onboarding/analysisTour.ts`: the "Map values" step; re-point the "Choose an indicator" step's `reveal` | ≈8 |
| `package.json`: `d3-brush`, `d3-selection`, `d3-scale` and their three `@types`. `d3-array` stays (`quantileSorted` in classification), `d3-scale-chromatic` stays (palettes) | 6 deps |

Roughly 650 lines of component code and 150–250 lines of tests go outright; about 130 lines of link plumbing are trimmed from files that stay. The analysis route chunk loses three D3 modules; measure the byte saving with the existing bundle-budget job rather than guessing.

## 6. Tests and docs that must change

- `routes/projects/[project_id]/analysis/analysis-page.svelte.test.ts`: setup pins `setActivePanel('distribution')`; 5 assertions use the panel's `aria-busy` as the "values arrived" probe; 2 assert the CSV/GeoJSON hrefs; 1 asserts the "Map values" tab is absent for region-only results. A replacement probe already exists: `results-map`'s `data-pending="false"` and `data-value-count`.
- `tests/e2e/analysis-workspace.spec.ts`: the three-tools-in-viewport list becomes two; "selecting an indicator drives the map" waits on the panel and then expects the chart image.
- `tests/e2e/deterministic/artifact-states.spec.ts`: the per-scenario tab-count matrix, and "a tile-baked result never downloads whole-city value columns" waits on the panel. Its `format=summary` assertion still holds, because the scale needs the summary.
- `onboarding/analysisTour.test.ts`: step counts.
- Docs: ADR 0009 §6 last sentence; `docs/architecture/18_FRONTEND_ARCHITECTURE.md:261` ("v1: histograms"). The phase-0 baseline note is historical, leave it.

## 7. The picker's visibility (checked: no guard needed)

The rail renders nothing when no panel is available (`AnalysisRailImplementation.svelte:67`, `{#if panels.length}`), and the picker lives inside the rail. Today `distribution` guarantees a panel whenever map indicators exist. Without it the picker depends on City summary or Input layers being available. Input layers is available whenever `prepared_layers.items` is non-empty, and the map's own grain (`grid_cell`) is one of those items: the map cannot paint without it (`layersController.svelte.ts:41-46`). So every project with a map result also has the Input layers tool, and the picker stays. The unit test "a map-only result does not expose a city-summary tool" pins the other half: no city tool is invented for map-only results.

## 8. Options

**A. Remove the tab (recommended).** Relocate the description block and `ExportMenu` under the picker so they show on every tab; drop the brush/hover link; default tab becomes `city-summary`; update tests, tour, i18n, docs, deps. About one day. No server or data change; a plain git revert undoes it.

**B. Keep the tab, replace the plot with text.** Same panel, histogram swapped for min / median / max and "N% of cells at 100", computed from the values already in hand (the percentile sample gives p50 and p90 for free). Keeps export and description where they are, loses the brush. Smaller diff, but it keeps a tab whose content is three lines of text and two links, under a label that no longer describes it.

**C. Remove the plot, keep the filter.** As A, plus a dual-handle range slider beside the legend writing `selection.brushedRange`. Only worth it if drag-to-filter is known to be used; nothing in the codebase or the logs can tell.

Recommendation: A, unless someone is known to rely on drag-to-filter. Points 2.1 to 2.4 mean the plot is misleading for the two dominant cases and its rescue controls never shipped; the legend note and City summary already carry what it was for.
