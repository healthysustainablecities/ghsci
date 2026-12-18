# Analysis Page Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the Analysis page as a full-height map with a compact indicator list, a minimal legend, a map-display widget in every map, and one run-status chip in the app top bar (chip → summary → run log), covering every run state.

**Architecture:** One pure run-state reader (`lib/workflow/runStatus.ts`) feeds one chip component, mounted globally in `AppTopBar`. The Analysis page registers a controller-backed source with real actions; other pages get a read-only source whose actions route to Analysis. One generic `GroupedList` serves indicators, downloads and layers. The server gains one read endpoint for run history.

**Tech Stack:** SvelteKit SPA, Svelte 5 runes, shadcn-svelte / bits-ui, Tailwind, TanStack Query, svelte-maplibre-gl, vitest + vitest-browser-svelte; FastAPI, SQLite control plane, pytest.

**Spec:** `docs/superpowers/specs/2026-12-18-analysis-page-redesign-design.md` (approved 2026-12-18). Read it first; this plan does not repeat its tables.

**Visual reference (not code to keep):** worktree `.claude/worktrees/results-mockups`, branch `spike/results-mockups`. Each task names the spike file that shows the look. Never merge or cherry-pick that branch; rewrite cleanly. Exception: Task 1 may port the spike's server commit `d1de2d794` as is, since it is tested.

## Global Constraints

- Svelte 5 runes only; UI parts from `src/lib/components/ui/*` (no new kit, no new dependency).
- Status words come from `lib/workflow/vocabulary.ts` and paraglide messages; colours from `conditionDotClass` / `conditionTextClass`. No new status vocabulary except the copy fixed in the spec's state table.
- Each action appears in exactly one place (spec, "Run status: three levels").
- Phone breakpoint: `sm` (640 px). Every task that adds UI states its phone form.
- One live region for the run, inside the chip.
- Run progress is step counts only; no time estimates.
- Tests: run only the touched test files while working (`npx vitest run <file>`, `pytest <file>`); one full `npm run check && npm run lint && npm test` and `make test-fast` before opening the PR.
- Python via the project venv: `/Users/rschifan/Desktop/projects/ghsci/.venv/bin/python` with `PYTHONPATH=src` from the worktree root.
- Commit by path (`git add -- <files>`); never `git add -A`.
- Delete code and tests that only protect removed behaviour in the same task that removes it.

## Review Focus

1. **A run that starts or ends while the user is on Data or Settings:** the chip there must switch to running / back to rest without a reload, and its button must not offer an action the page cannot perform. Test in Task 11.
2. **Offline while a run is going:** the chip must say "Reconnecting…", offer no button and no ↻, and recover to the running state when polls succeed again. Test in Task 2 (reader) and Task 9 (summary hides actions).
3. **Partly failed run (`succeeded` run whose `indicator_computation` phase has `warningCount > 0`):** must read amber "Some indicators failed", not "Results ready". Test in Task 2.
4. **Failed dots after a later data-only run:** dots must stay, taken from the latest run that computed indicators. Test in Task 12.
5. **Drawing on the region / custom-area map while tilted:** the View switch must be off during an edit and the map back to 2D. Test in Task 7.

---

### Task 1: Server — run history endpoint

**Files:**
- Modify: `src/ghsci/storage/interfaces/workflow.py`, `src/ghsci/storage/sqlite/repositories/workflow.py`, `src/ghsci/api/routes/workflow.py`, `src/ghsci/api/token_scopes.py`, `tests/_support/route_policy.py`, `tests/contract/test_workflow_route_contract.py`, `openapi.json`, `svelte/src/lib/api/schema.d.ts`

**Interfaces:**
- Produces: `WorkflowRepository.list_workflows(project_id: str, scenario_key: str, *, limit: int) -> list[WorkflowRunRow]`; route `GET /api/v1/projects/{project_id}/workflow-runs?limit=` (1–100, default 20) → `WorkflowRunListResponse { items: list[WorkflowStateResponse] }`, operation id `list_project_workflow_runs`.

- [ ] **Step 1: Write the failing contract test** `test_run_history_lists_every_run_newest_first` (spike commit `d1de2d794` has it): create a run, end it by hand with `set_workflow_status(..., status="failed", completed_at=now)`, create a second; assert item ids `[second, first]`, `items[0].workflow_run_id == workflow-state's`, and `?limit=1` returns only the second.
- [ ] **Step 2: Run it, expect FAIL** — `PYTHONPATH=src $PY -m pytest tests/contract/test_workflow_route_contract.py -k history -q` → 404/405.
- [ ] **Step 3: Implement** the port method, the SQLite query (`ORDER BY created_at DESC, rowid DESC LIMIT ?`), and the route (same gate/label pattern as `workflow-state`, label `workflow:run-history`, `include_tasks=False`). Add `("GET", "/api/v1/projects/{project_id}/workflow-runs", RoutePolicy.PROJECT_READ)` to route policy and `f"{_PROJECT}/workflow-runs"` to `token_scopes`.
- [ ] **Step 4: Regenerate contracts** — `make generate-api PY="env PYTHONPATH=src $PY"`.
- [ ] **Step 5: Run** `pytest tests/contract/test_workflow_route_contract.py tests/unit/api/ tests/unit/test_nginx_admin_allowlist.py -q` and `mypy --strict` on the two changed modules → all pass.
- [ ] **Step 6: Commit** `feat(api): list a project's workflow runs`.

### Task 2: One run-state reader

**Files:**
- Create: `svelte/src/lib/workflow/runStatus.ts`, `svelte/src/lib/workflow/runStatus.test.ts`
- Modify: `svelte/src/lib/components/workflow/runView.ts` (no behaviour change; `runStatus` calls `runView` and `barTrack`)

**Interfaces:**
- Produces:
```ts
export type RunNotice = { kind: 'capacity' | 'offline'; text: string };
export type RunStatusInput = {
  phases: ReadonlyArray<WorkflowPhaseView>;
  running: boolean;
  action: WorkflowBarAction | null;          // from the controller / source
  setup: { label: string; href: string } | null;
  notice: RunNotice | null;
  lastStatus: string | null;                  // run on screen: 'succeeded' | 'failed' | 'cancelled' | …
  now: number;
};
export type RunAsk =
  | (WorkflowBarAction & { href?: undefined })
  | { label: 'Finish setup'; kind: 'link'; href: string };
export type RunStatus = {
  condition: Condition;                       // dot colour
  icon: 'dot' | 'spinner' | 'clock';
  headline: string;
  detail: string | null;                      // "12 of 49 done" while running, else null
  percent: number | null;                     // chip's bottom-edge line
  ask: RunAsk | null;                         // the one attached action, or null
  track: TrackCell[];                         // summary rows
  announce: string;                           // live-region text
  actionsLocked: boolean;                     // offline: no ↻, no Check for updates
};
export function runStatus(input: RunStatusInput): RunStatus;
```

- [ ] **Step 1: Write failing table test** `runStatus.test.ts`, one case per spec state, asserting `{headline, condition, icon, ask?.label ?? null}`:
  - setup → `'Setup incomplete'`, `attention`, `dot`, `'Finish setup'`
  - never run (all phases `not_started`/`missing`, action Run analysis) → `'Not run yet'`, `none`, `'Run analysis'`
  - out of date (compute freshness `stale`) → `'Needs an update'`, `attention`, `'Update analysis'`
  - queued (`notice.kind='capacity'`, running) → `'Waiting for a free slot'`, `clock`, `'Cancel'`, `detail === null`
  - running (compute `running`, 12/49) → headline `'Computing indicators'`, `spinner`, `detail` contains `'12 of 49'`, `'Cancel'`
  - failed (compute `failed`) → `"Last run didn't finish"`, `error`, `'Run again'`
  - partly failed (`lastStatus 'succeeded'`, compute `succeeded` with `warningCount: 3`) → `'Some indicators failed'`, `attention`, `'Run again'`
  - cancelled (`lastStatus 'cancelled'`, not running) → `'Run cancelled'`, `none`, action label passed through
  - offline (notice offline, any phases) → `'Reconnecting…'`, `none`, `spinner`, `ask === null`, `actionsLocked === true`
  - up to date (all `current`, action kind run) → `'Results ready'`, `ok`, `ask === null`
  - `announce`: running → the phase headline; a call with `running:false` after a `running:true` input is the caller's concern (chip), so assert only `announce === headline` while running and `''` at rest.
- [ ] **Step 2: Run** `npx vitest run src/lib/workflow/runStatus.test.ts` → FAIL (module missing).
- [ ] **Step 3: Implement `runStatus`.** Precedence: setup > offline > capacity > running > cancelled > failed (any phase `failed`) > partly failed > out of date (`attention` in track) > never run (`none`) > up to date. `ask`: setup → link; offline → null; cancel action while running; up to date → null; else the passed action, but for partly failed and failed use label `'Run again'`. Headline strings for failed / out of date / ready / never come from `m.run_bar_stopped()`, `m.run_bar_update()`, `m.run_bar_ready()`, `m.run_bar_never()`; add paraglide messages `run_bar_setup`, `run_bar_queued`, `run_bar_partial`, `run_bar_cancelled`, `run_bar_offline` with the spec's exact copy.
- [ ] **Step 4: Run test → PASS.**
- [ ] **Step 5: Commit** `feat(workflow): one run-state reader for every state`.

### Task 3: Shared grouped list

**Files:**
- Create: `svelte/src/lib/components/ui/grouped-list/GroupedList.svelte`, `index.ts`, `GroupedList.svelte.test.ts`, `GroupedListHarness.svelte` (test only)
- Reference: spike `svelte/src/lib/components/ui/grouped-list/GroupedList.svelte`

**Interfaces:**
- Produces:
```ts
export type ListGroup<T> = { key: string; label: string; chip?: string; icon?: Component; items: T[] };
// <GroupedList<T> groups itemKey keywords row onSelect label placeholder chips? footer? class? />
//   itemKey: (item: T) => string; keywords: (item: T) => string[];
//   row: Snippet<[T]>; onSelect: (item: T) => void; chips default true; footer?: Snippet
```

- [ ] **Step 1: Write failing tests** (harness with two groups "Access" [Bar, Cafe] and "Walkability" [Dense]):
  - `filters by search across groups` — typing "caf" shows only Cafe.
  - `a chip shows one group` — clicking chip "Walkability" hides Access rows; `aria-pressed="true"` on it; "All" restores.
  - `Enter chooses the highlighted row` — ArrowDown + Enter calls `onSelect` with Bar.
  - `slash focuses the search` — key `/` on document focuses the input.
  - `the footer stays outside the scrolling list` — footer snippet rendered after the list viewport.
- [ ] **Step 2: Run** `npx vitest run src/lib/components/ui/grouped-list` → FAIL.
- [ ] **Step 3: Implement** on `Command.Root/Input/List/Viewport/Empty/Item` and bits-ui `Command.Group/GroupHeading/GroupItems`; item `value` = `` `${group.key}:${itemKey(item)}` ``; sticky uppercase headings; `/` focuses `[data-slot="command-input"]` inside this component only (not a global querySelector of the first one).
- [ ] **Step 4: Run → PASS.**
- [ ] **Step 5: Commit** `feat(ui): shared grouped list`.

### Task 4: Indicator list on the grouped list

**Files:**
- Create: `svelte/src/lib/components/analysis/indicatorGroups.ts` (+ `.test.ts`), `svelte/src/lib/components/analysis/panels/IndicatorList.svelte` (+ `.svelte.test.ts`)
- Modify: `svelte/src/lib/components/analysis/panels/IndicatorsPanel.svelte` (keep its progress / upcoming-topics header; replace the card list with `IndicatorList`), `IndicatorsPanel.svelte.test.ts`
- Reference: spike `indicatorGroups.ts`, `panels/CompactIndicators.svelte`

**Interfaces:**
- Consumes: `GroupedList`, `ListGroup` (Task 3).
- Produces: `indicatorGroups(metrics: readonly PickableMetric[]): ListGroup<PickableMetric>[]`; `shortLabel(label: string): string`; `<IndicatorList workspace marks? muted? />` with `marks: ReadonlyMap<string, 'stale' | 'failed'>`, `muted: boolean`.

- [ ] **Step 1: Failing tests:**
  - `shortLabel('Access to a fresh food market') === 'Fresh food market'`; `shortLabel('Access to any public open space') === 'Public open space'`; `shortLabel('Dense enough for walking')` unchanged.
  - `indicatorGroups` chip for topic "Access to destinations" is `'Access'`.
  - `IndicatorList`: selected metric row shows a check; a `stale` mark renders an element with `aria-label="Out of date"`; a `failed` mark `aria-label="Couldn't compute"`; `muted` shows no check and rows still listed.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement.** Row: `shortLabel`, dot (`conditionDotClass('attention' | 'error')`, `size-1.5`), check if selected. `onSelect` → `workspace.selectFamily(key)`. Remove the card markup from `IndicatorsPanel` and its now-dead tests.
- [ ] **Step 4: Run** both test files → PASS.
- [ ] **Step 5: Commit** `feat(analysis): compact searchable indicator list`.

### Task 5: Downloads on the grouped list

**Files:**
- Create: `svelte/src/lib/analysis/downloads.svelte.ts` (+ `.test.ts`), `svelte/src/lib/components/analysis/panels/GroupedDownloads.svelte` (+ `.svelte.test.ts`)
- Delete: `svelte/src/lib/components/analysis/panels/DownloadPanel.svelte`, `DownloadPanel.svelte.test.ts` (move every behaviour test still true into the new files)
- Reference: spike `panels/GroupedDownloads.svelte`

**Interfaces:**
- Produces:
```ts
export function createDownloads(workspace: AnalysisWorkspace): {
  format: 'geojson' | 'csv';
  metricKeys: SvelteSet<string>;      // starts with the selected indicator
  layerSlugs: SvelteSet<string>;
  readonly hrefs: string[];           // same URLs DownloadPanel builds today
  readonly reportNote: { text: string; action: string | null } | null;
  download(): Promise<void>;
  downloadLegacy(kind: 'geoparquet' | 'geopackage'): Promise<void>;
};
```
- `<GroupedDownloads workspace />`. Groups: Report, the indicator topic groups (`indicatorGroups`), Layers, Legacy. Footer: `Segmented` GeoJSON/CSV over a full-width Download button.

- [ ] **Step 1: Failing tests** — port DownloadPanel's assertions to `createDownloads` (hrefs for a selected metric and a layer in both formats; report notes for `updating`, `stale`, `failed`, `absent`); component: ticking a layer row adds its export URL; report row has View and Download links; the footer button is disabled with nothing ticked.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** by moving DownloadPanel's logic into `createDownloads` unchanged, then the component on `GroupedList` (checkbox rows; report/legacy row links `stopPropagation`).
- [ ] **Step 4: Run → PASS.**
- [ ] **Step 5: Commit** `feat(analysis): grouped downloads`.

### Task 6: Layers on the grouped list

**Files:**
- Create: `svelte/src/lib/components/layers/GroupedLayers.svelte` (+ `.svelte.test.ts`)
- Delete: `svelte/src/lib/components/analysis/panels/MapLayersPanel.svelte`, `svelte/src/lib/components/layers/LayerPanel.svelte`, `LayerPanel.svelte.test.ts` (port still-true assertions)
- Reference: spike `layers/GroupedLayers.svelte`

**Interfaces:**
- Produces: `<GroupedLayers layers: VisibleLayer[] surfaceAbove?: string | null />`. Theme groups in this order: population, streets, destinations, green_space, urban_heat, reference ("Reference").

- [ ] **Step 1: Failing tests:** choosing "Street network" sets `visible` true and bumps `shownAt`; choosing again hides it; the ⋯ style menu opens without toggling the row; a visible POI layer shows its category checkboxes; a raster layer that is on shows `RasterLegend`; a layer covered by the surface shows the cover note.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** reusing `LayerSymbol`, `LayerStyleMenu`, `RasterLegend`, `poiCategories`, and LayerPanel's grouping helper (move it to `layerCatalog.ts` if it lives in the component).
- [ ] **Step 4: Run → PASS.**
- [ ] **Step 5: Commit** `feat(layers): grouped layers list`.

### Task 7: Map display widget in `BaseMap`

**Files:**
- Create: `svelte/src/lib/components/map/mapView.ts` (+ `.test.ts`)
- Modify: `svelte/src/lib/components/map/BaseMap.svelte`; the region and custom-area editing maps (find with `grep -rn "<BaseMap" svelte/src | grep -i "draw\|edit"` and the components using terra-draw / draw mode)
- Reference: spike `map/mapView.ts`, `BaseMap.svelte` diff

**Interfaces:**
- Produces: `type MapView = 'flat' | 'tilted' | 'buildings'`; `MAP_VIEWS: { value: MapView; label: string }[]` (labels `2D`, `Tilted`, `3D buildings`); `applyMapView(map: MlMap, view: MapView): void` (pitch 0 / 50 / 60, bearing 0 / −17 / −17); `syncBuildings(map: MlMap, on: boolean): void` (layer id `map-view-buildings`, `fill-extrusion` from the first vector source's `building` source layer, `render_height`, minzoom 12). BaseMap props: `viewControl?: boolean` (default `true`), `controls?: Snippet` (rendered in the left control group).

- [ ] **Step 1: Failing tests:** `applyMapView` calls `easeTo` with the pitch/bearing above (fake map object); `syncBuildings(map, true)` adds one layer once (idempotent), `false` removes it; BaseMap test: the "Map display" menu lists View options when `interactive`; with `viewControl={false}` there is no View group and the map is eased back to 2D.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement.** The basemap dropdown becomes "Map display" (View radio group + Basemap section), shown when `showStyleControl || interactive`. Re-run `syncBuildings` on `style.load`. Editing maps pass `viewControl={!editing}`.
- [ ] **Step 4: Run** `npx vitest run src/lib/components/map` → PASS.
- [ ] **Step 5: Commit** `feat(map): map display widget with tilted and 3D views`.

### Task 8: Minimal legend

**Files:**
- Modify: `svelte/src/lib/components/layers/GraduatedLegendImplementation.svelte`, `GraduatedLegend.svelte.test.ts`, `svelte/src/lib/components/indicators/IndicatorAbout.svelte`
- Create: `svelte/src/lib/analysis/surfaceOpacity.svelte.ts` (persisted opacity, localStorage key `ghsci-surface-opacity`, default `0.85`, clamp 0.1–1)
- Reference: spike `GraduatedLegendImplementation.svelte`

**Interfaces:**
- Produces: legend props `opacity?: number | null`, `onOpacity?: (v: number) => void`, `stale?: boolean`, `collapsed?: boolean` (replaces the spike's `startCollapsed`); `IndicatorAbout` prop `notes?: string[]`; `surfaceOpacity: { value: number; set(v: number): void }`.

- [ ] **Step 1: Failing tests:** collapsed legend shows the name, ⓘ, eye, opacity and expand buttons and no definition text; the opacity button opens a slider whose change calls `onOpacity`; `stale` renders `aria-label="Out of date"` and the ⓘ popover contains the out-of-date note; the reversed-scale notes appear inside ⓘ when collapsed; `surfaceOpacity.set(2)` stores `1`.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement.** Out-of-date note copy: "Out of date: these values are from before the last settings change. Update the analysis to recompute them."
- [ ] **Step 4: Run → PASS.**
- [ ] **Step 5: Commit** `feat(legend): minimal legend with opacity and out-of-date mark`.

### Task 9: Run chip and summary

**Files:**
- Create: `svelte/src/lib/components/workflow/RunStatusChip.svelte`, `RunSummary.svelte`, `RunStatusChip.svelte.test.ts`, `RunChipHarness.svelte`
- Reference: spike `workflow/RunStatusChip.svelte`, `RunSummary.svelte`

**Interfaces:**
- Consumes: `runStatus`, `RunStatusInput`, `RunStatus` (Task 2); `RunNotifySwitch` (existing).
- Produces:
```ts
export type RunStatusSource = RunStatusInput & {
  affected: string;                                  // "what the next run updates" line
  onAction?: () => void | Promise<void>;             // runs or cancels
  onCheckForUpdates?: () => void | Promise<void>;
  onPhaseAction?: (phaseKey: string) => void | Promise<void>;
  onOpenLog: () => void;
};
// <RunStatusChip source: RunStatusSource variant: 'popover' | 'sheet' dotOnly?: boolean class? />
```
  (put `RunStatusSource` in `lib/workflow/runStatus.ts` next to `RunStatusInput`).

- [ ] **Step 1: Failing tests** (harness feeds sources for each state):
  - the chip shows `ask.label` as a button only for setup / never / stale / failed / partial / cancelled / running; none for up to date and offline.
  - Cancel renders as text after a divider (button has no `rounded-full` and has `border-l`).
  - setup's button is a link to `setup.href`.
  - opening the chip shows one row per phase and no heading repeating the headline.
  - up to date: footer has "Check for updates" and "Log"; ↻ button for a phase with `action` calls `onPhaseAction(key)`.
  - running: summary shows the notify switch and no "Check for updates".
  - offline: no ↻, no "Check for updates", notice text first.
  - failed: the failed step's `label: error` in the red box.
  - `variant='sheet'`: the state's button is inside the sheet, full width.
  - live region: `role="status"` contains the running headline.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement.** ↻ hidden until row hover/focus, always visible under `@media (hover: none)`; progress line = `percent` width on the chip's bottom edge. No toast here: `RunSignals` (Task 11) owns the end-of-run toast.
- [ ] **Step 4: Run → PASS.**
- [ ] **Step 5: Commit** `feat(workflow): run status chip and summary`.

### Task 10: Run log page

**Files:**
- Create: `svelte/src/lib/components/workflow/RunLog.svelte` (+ `.svelte.test.ts`), `svelte/src/lib/api/runHistory.ts`
- Modify: `svelte/src/lib/components/workflow/WorkflowInspectorImplementation.svelte` (add `embedded` mode: no panel chrome, no header), `svelte/src/lib/api/queryKeys.ts` (`runHistory(projectId)`)
- Reference: spike `workflow/RunLog.svelte`, `api/runHistory.ts`

**Interfaces:**
- Consumes: Task 1 endpoint; `workflowRunDetailQuery` (existing).
- Produces: `runHistoryQuery(projectId: () => string | null): CreateQueryResult<HistoryRun[] | null>` (null when the server answers non-OK); `type HistoryRun = components['schemas']['WorkflowStateResponse']`; `<RunLog phases summary onClose failure? history currentRunId selectedRunId onSelectRun />`.

- [ ] **Step 1: Failing tests:** opens on the failed phase, else the running one, else the last; picking a phase shows its steps; earlier runs list excludes `currentRunId`, shows date, result word (Completed / Failed / Cancelled), kind (Update / One phase / From one phase on) and duration from phase times; picking one calls `onSelectRun(id)`; "Back to latest" calls `onSelectRun(null)`; `history === null` shows "No run history on this server"; on a 375 px viewport earlier runs are folded behind "Earlier runs (n)"; Escape calls `onClose`.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement.** Invalidate `runHistory` when the observed run id changes.
- [ ] **Step 4: Run → PASS.**
- [ ] **Step 5: Commit** `feat(workflow): run log page with earlier runs`.

### Task 11: Chip in the app top bar on every project page but Overview

**Files:**
- Create: `svelte/src/lib/workflow/runStatusSource.svelte.ts`, `svelte/src/lib/workflow/globalRunStatus.svelte.ts` (+ `.test.ts`)
- Modify: `svelte/src/lib/components/nav/AppTopBar.svelte`, `AppTopBar.svelte.test.ts`, `AppTopBarHarness.svelte`, `svelte/src/lib/components/nav/RunSignals.svelte` (+ test): the success toast reads "Run complete · Results are up to date" with a **Run log** action → `…/analysis?panel=workflow`
- Delete: `svelte/src/lib/components/nav/RunIndicator.svelte`, `svelte/src/lib/components/workflow/RunCard.svelte`, `RunSheet.svelte` (and tests or harness parts that only cover them)

**Interfaces:**
- Consumes: `RunStatusChip`, `RunStatusSource` (Task 9).
- Produces:
```ts
// runStatusSource.svelte.ts — a page that owns the run registers its source
export const runStatusSource: { current: RunStatusSource | null };
// globalRunStatus.svelte.ts — read-only source for pages without a controller
export function createGlobalRunStatus(projectId: () => string | null): RunStatusSource;
//   phases: buildAnalysisWorkflowView({ workflow: workflowState, detail: null, analysis, indicatorCatalog: new Map(), topics: [], updating: false, running })
//   setup from getProjectReadiness(projectStore.config); notice from capacity_block / waiting_reason
//   onAction: run kinds → goto(analysis?autorun=1); cancel → cancelWorkflowRun(id)
//   onOpenLog → goto(analysis?panel=workflow); no onPhaseAction, no onCheckForUpdates
```
- AppTopBar: chip shown when `projectStore.id && activeSection !== 'overview'`; source = `runStatusSource.current ?? global`; on phone (`< sm`) the chip is `dotOnly` + `variant='sheet'`, except on Analysis, where it is hidden (the map pill carries it). Remove `showRunBadge` and its lazy import.

- [ ] **Step 1: Failing tests:**
  - AppTopBar on Data with a running workflow shows the chip headline and Cancel; with none running shows the rest state; on Overview shows no chip.
  - `createGlobalRunStatus`: a stale analysis gives an Update action whose `onAction` navigates to `/projects/{id}/analysis?autorun=1`; `onOpenLog` navigates to `…/analysis?panel=workflow`.
  - `RunSignals`: a watched run that ends `succeeded` toasts with a "Run log" action.
  - Review Focus 1: flipping the mocked workflow state from running to succeeded updates the chip with no remount.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement.** The queries are the ones the bar already runs (`projectWorkflowStateQuery`) plus `analysisStateQuery`; TanStack dedups with the Analysis page.
- [ ] **Step 4: Run** `npx vitest run src/lib/components/nav src/lib/workflow` → PASS.
- [ ] **Step 5: Commit** `feat(nav): run status chip in the top bar`.

### Task 12: Analysis page layout and per-indicator state

**Files:**
- Modify: `svelte/src/routes/projects/[project_id]/analysis/+page.svelte`, `analysis-page.svelte.test.ts`, `svelte/src/lib/analysis/workflowController.svelte.ts`, `svelte/src/lib/components/results/ResultsMapImplementation.svelte` (props `layerOpacity`, `controls`), `svelte/src/lib/onboarding/tourAnchors.ts` (re-point the run, rail and layers anchors to the chip, side panel and layers control)
- Delete: `svelte/src/lib/components/analysis/AnalysisRail.svelte`, `AnalysisRailImplementation.svelte`, `svelte/src/lib/analysis/panels.ts`, `panelAvailability.ts` if only the rail uses it, `svelte/src/lib/components/workflow/WorkflowStatusBar.svelte`, `WorkflowStatusBar.svelte.test.ts`, `WorkflowStatusTestHarness.svelte`, `WorkflowInspector.svelte` (the deferred side-panel wrapper). Port every `WorkflowStatusBar` test whose behaviour survives (phase words, durations, failed-run wording, cancelling) to `runStatus.test.ts` or `RunStatusChip.svelte.test.ts` before deleting.
- Reference: spike `routes/projects/[project_id]/analysis/+page.svelte`

**Interfaces:**
- Consumes: everything above.
- Produces (controller additions):
```ts
readonly staleIndicators: ReadonlySet<string>;   // analysis.indicators.affected, kind 'indicator', status 'will_update', id without 'indicator:'
readonly failedIndicators: ReadonlySet<string>;  // node_ref of failed indicator_compute tasks of the latest run that computed indicators
readonly lastRun: { id: string; status: string } | null;
viewOfRun(run: WorkflowState): WorkflowPhaseView[];
readonly source: RunStatusSource;                // registered into runStatusSource.current while the page is mounted
```

- [ ] **Step 1: Failing tests** (`analysis-page.svelte.test.ts`, controller test in `lib/analysis/controllers.test.ts`):
  - page renders no rail, no status bar, no Details button; side panel shows the indicator list and a "Downloads" footer that drills in and back.
  - layers open from the map control group as `GroupedLayers`.
  - legend is collapsed; failed selected indicator shows "Couldn't compute this indicator" with "See why in the log" opening `?panel=workflow`, and no retry button.
  - `?panel=workflow` shows `RunLog`, ← Map closes it.
  - no "Setup incomplete", "Analysis stopped", "Waiting for capacity" or "Reconnecting" banners render in any state.
  - phone (375 px): map full screen; pill opens a sheet with the indicator list; choosing an indicator closes it; the pill's dot opens the run summary sheet.
  - controller: `staleIndicators` from a fixture `analysis.indicators.affected`; `failedIndicators` from a failed task; Review Focus 4: with history `[dataOnlyRun, indicatorRunWithFailure]` the failed set still comes from the second.
  - a list item is marked when its metric key, painted slug or whole-city slug matches; failed wins over stale.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** per the spec's layout; side panel `w-72`, `min-h-0`; opacity from `surfaceOpacity`; the page sets `runStatusSource.current = workflow.source` on mount and clears it on destroy. Fetch the failed-indicator run's detail once it ends (pick it from `runHistoryQuery`: newest item whose `indicator_computation` phase has `in_run` and is settled).
- [ ] **Step 4: Run** `npx vitest run src/routes/projects src/lib/analysis` → PASS.
- [ ] **Step 5: Commit** `feat(analysis): map-first layout with run chip, list and minimal legend`.

### Task 13: End-to-end checks and the full gate

**Files:**
- Modify: `svelte/tests/e2e/analysis-workspace.spec.ts`, `project-create-flow.spec.ts`, `project-overview.spec.ts` (replace `run-badge`, `workflow-inspector`, `workflow-run-control`, rail selectors with the chip / run log / list)

- [ ] **Step 1: Update the e2e specs** to: start a run from the chip, watch the step count, open the summary and the run log, choose an indicator from the list, toggle a layer, change opacity.
- [ ] **Step 2: Run** `npm run test:e2e -- analysis-workspace project-create-flow project-overview` → PASS.
- [ ] **Step 3: Full gate** — `cd svelte && npm run check && npm run lint && npm test && npm run build`, then `make test-fast` and `make lint type-check` from the root → all pass.
- [ ] **Step 4: Browser check** with the dev server on Haarlem: every state the live project can reach, desktop and 375 px; screenshot the chip at rest, the summary, the run log.
- [ ] **Step 5: Commit** `test(e2e): analysis redesign flows`.
