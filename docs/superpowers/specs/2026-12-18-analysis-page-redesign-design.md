# Analysis page redesign

Date: 2026-12-18
Status: draft for approval
Spike: local branch `spike/results-mockups` (throwaway; never merged). Every
part below was built there against real Haarlem data and checked on desktop
and phone. The spike is the visual reference, not code to keep.

## Why

The Analysis page (`/projects/[id]/analysis`) is the researchers' tool: they
compute indicators, look at them on the map, and revise. Three things made it
look dated and cost space:

1. The indicator list is large cards and takes too much room.
2. The map is flat and top-down only.
3. The run header is two rows with a progress bar and a lot of white space,
   and "Details" opens a side panel that eats a third of the map.

City officials do not use this page. They use the project Overview (whole-city
figures with ⓘ, `CitySummary`) and Compare. No new page for them.

## Principles (binding, from the owner)

- **Compact, details on demand.** Show the minimum; one click opens more.
- **Reuse and consistency.** The same UI kit parts as the rest of the app; one
  component per pattern, used everywhere that pattern appears.
- **No repetition.** Each control and each status word appears in one place.
- **Phone too.** Every part has a phone form, designed together with desktop.

## Goals

- The map gets the whole height and nearly the whole width.
- The indicators, downloads and layers lists are one shared component.
- The run status is one control in the app top bar, with three levels of
  detail: chip → summary → run log page.
- Every run state is designed: setup incomplete, not run, out of date,
  queued, running, failed, cancelled, offline, up to date.
- Per-indicator state (out of date, failed) is visible on the list and on the
  legend, from real server data.
- Earlier runs are browsable.

## Non-goals

- The access threshold card (`AccessExplore`). The accessibility widget was
  redesigned separately; this design does not touch it.
- Custom areas get no new design here beyond being one more group in the
  shared list (see "Left to the builder").
- 3D extrusion of indicator grid cells (needs vector cells; the raster stays).
- Run time estimates. The run shows step counts only (owner's earlier choice;
  the time model was deleted on purpose).
- Any change to the Overview or Compare pages.

## Anti-goals (would make this a failure even if it works)

- A status, action or count shown twice on the same screen.
- A new list, popover or legend style that exists only on this page.
- A phone layout that hides something the desktop can do, without saying where
  it went.

## Approaches considered

| Area | Options | Picked | Why |
|---|---|---|---|
| Run status | (a) today's two-row bar; (b) same bar on one row; (c) floating card on the map; (d) **chip in the app top bar + summary popover + run log page** | (d) | (a) wastes space; (b) still a row and still repeats Re-run in a button, its menu and the Details panel; (c) covers the map. (d) is the pattern of GitHub checks / Vercel deployments: one word and a colour, details on click. |
| Indicator picker | (a) today's cards; (b) **compact grouped list with search** | (b) | Denser, searchable, keyboard-friendly; the same component serves downloads and layers. |
| Side icon bar (indicators / areas / layers / download) | (a) keep; (b) **drop** | (b) | Owner's call. Indicators sit in a fixed side panel; layers move to a map control; downloads become a drill-in of the side panel. |
| Legend | (a) today's full legend with definition and notes; (b) **minimal: name, ⓘ, eye, opacity, colour strip** | (b) | Definition and notes move behind ⓘ. |
| Map view | (a) page-specific tilt; (b) **widget in the shared `BaseMap`** | (b) | Every map in the app behaves the same. |

## The design

### Page layout

```
┌ GHSCI  Haarlem ⌄  [● Results ready ⌄]                    ⚙ ☰ ? 👤 ┐  app top bar
├───────────────┬───────────────────────────────────────────────────┤
│ 🔍 Search   / │                                                   │
│ All Access …  │                    map (full height)              │
│ ACCESS        │   ◎                                               │
│  Bar        ✓ │   ▣ map display (2D / tilted / 3D, basemap)       │
│  Cafe       ● │   ≡ layers                                        │
│  …            │                                                   │
│ WALKABILITY   │ ┌ ● Access to a bar  ⓘ 👁 ◐ ⌃ ┐                  │
│  …            │ │ ▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇              │                  │
│ ⤓ Downloads   │ │ 0                       1.5k │                  │
└───────────────┴─┴──────────────────────────────┴──────────────────┘
```

- No page header row. The run status lives in the app top bar
  (`AppTopBar`), beside the project name.
- No side icon bar. A fixed side panel (w-72) holds the indicator list and,
  at its foot, **Downloads**, which drills in (← Indicators).
- Layers open from a control in the map's control group.

### Shared grouped list (`ui/grouped-list/GroupedList.svelte`)

One generic component, `GroupedList<T>`, used by the indicator list,
downloads and layers. Built on the kit's `Command` (bits-ui) plus its
`Group`/`GroupHeading`/`GroupItems` primitives.

- Search box; `/` focuses it.
- Group chips ("All" + one per group) to filter.
- Sticky uppercase group headings; one row height.
- Optional footer pinned at the bottom.
- Each use supplies only: `groups`, `itemKey`, `keywords`, a `row` snippet,
  and, for a listbox, `onSelect`.
- Two modes (owner's decision, `as`): **Indicators** stay a listbox (rows are
  options; arrows move, Enter chooses). **Layers and Downloads** are a plain
  list (`as="list"`): rows hold real controls (checkboxes, links, the Style
  menu, POI categories), reached with Tab. A listbox may contain only options.

| Use | Groups | Row | Choosing it |
|---|---|---|---|
| Indicators | indicator topics (`metricsByTopic`, chip label "Access" for "Access to destinations") | short name ("Access to a bar" → "Bar"), state dot, ✓ when on the map | paints it |
| Downloads | Report, the indicator topics, Layers, Legacy | checkbox, name; report rows have View/Download; legacy rows GeoParquet/GeoPackage | ticks it; footer: GeoJSON/CSV switch + Download |
| Layers | Population, Streets, Destinations, Green space, Urban heat, Reference | checkbox, legend symbol, name, count, ⋯ style menu; POI category ticks, cover note and raster legend when on | shows/hides it |

The download selection logic now in `DownloadPanel` moves into a shared model
used by the new rows (the spike copied it; the build must not).

### Map display widget (`map/BaseMap.svelte` + `map/mapView.ts`)

The basemap dropdown becomes **Map display**: a **View** radio group
(2D / Tilted / 3D buildings) and the existing **Basemap** section. It is part
of `BaseMap`, so every interactive map gets it (Analysis, region, custom
areas, GTFS, Data page).

- 2D: pitch 0. Tilted: pitch 50, bearing −17. 3D buildings: pitch 60, plus a
  `fill-extrusion` layer from the basemap's `building` source layer
  (`render_height`), from zoom 12.
- The buildings layer is re-added after every style change.
- *My call:* maps where the user draws or edits shapes (region, custom areas)
  keep the View switch off while drawing: `BaseMap` gets a prop that turns it
  off, and those maps set it during an edit. Tilting while drawing would put
  clicks in the wrong place.

### Minimal legend (`layers/GraduatedLegendImplementation.svelte`)

`● Access to a bar  ⓘ 👁 ◐ ⌃` over a colour strip with min and max.

- **ⓘ** (`IndicatorAbout`) holds the definition and the notes (reversed scale,
  unreached distance, out of date). `IndicatorAbout` gains a `notes` list.
- **👁** hides/shows the indicator surface.
- **◐** opens a popover with an opacity slider (the surface's opacity, kept
  per browser).
- **⌃** expands to today's class table.
- **Amber dot** before the name when the painted indicator is out of date.
- When the chosen indicator failed, the legend's place shows a small card:
  "Couldn't compute this indicator · See why in the log". No retry button
  there; Run again is on the chip.

### Run status: three levels

**Rule:** the chip says the state in a few words; the one action that state
asks for is joined to the chip; everything else is one click deeper. Each
action appears once:

| Action | Only place |
|---|---|
| Update / Run analysis / Run again / Cancel / Finish setup | the chip's attached button, only when the state asks for it |
| Run one phase again | ↻ on that phase's row in the summary (on hover; always visible on touch) |
| Check for source updates | summary footer, only once a run exists and nothing is running |
| Notify me when it finishes | summary, only while running |
| Everything else | run log page |

**Where the chip lives (owner's decision):** on every project page except
Overview: Analysis, Data, Settings. It replaces today's top-bar run badge
(`nav/RunIndicator.svelte`) and its `RunCard` popover, which go away. Overview
keeps its own run status and shows no chip, so the run is never stated twice.
On pages other than Analysis, "Log →" and the state's action go to the
Analysis page (the run log is part of it). The chip is therefore a global part
of `AppTopBar`, not a per-page slot.

**Level 0 — chip** (`workflow/RunStatusChip.svelte`) in the app top bar:
status dot (or spinner/clock), headline, step count while running, ⌄. When
running, a thin progress line along the chip's bottom edge. The chip also
carries the run's screen-reader live region (phase changes, then "Run
complete"), moved from the old bar.

**Level 1 — summary** (popover on desktop, bottom sheet on phone;
`workflow/RunSummary.svelte`): one row per phase (mark, name, time or count);
the failure reason, the "what the next run updates" line, or a server notice;
then the footer "15m ago · Check for updates · Log →". No title: the chip
already says the state.

**Level 2 — run log** (`workflow/RunLog.svelte`), over the workspace like a
page of its own, at `?panel=workflow` (the old Details address, so links
keep working and step rows load):

- Header: ← Map, "Run log", run summary line.
- Left: "Latest run" phases (status, count, time), then "Earlier runs" (date,
  result, kind, duration). Picking an earlier run shows its phases and steps;
  "Back to latest" returns.
- Right: the chosen phase's steps, using today's step list
  (`WorkflowInspectorImplementation` in an embedded mode). Opens on the failed
  or running phase. Failure diagnostics (`RunFailure`) show with the failed
  phase.
- Phone: one column; earlier runs fold behind "Earlier runs (n) ⌄".

When a run watched on this page ends well, a toast says "Run complete ·
Results are up to date" with a **Run log** action.

### Every state

| State | Chip | Summary | List | Map + legend |
|---|---|---|---|---|
| Setup incomplete | ● amber "Setup incomplete" **[Finish setup]** → first missing setting | phases "Not run"; "{Setting} is required before the analysis can run." | greyed | region outline only, no legend |
| Not run yet | ○ "Not run yet" **[▶ Run analysis]** | phases "Not run"; "Prepares the data, then computes N indicators and the report." | greyed | region outline only, no legend |
| Out of date | ● amber "Needs an update" **[▶ Update analysis]** | out-of-date phases; "Settings changed: … will be recomputed." | amber dot on affected indicators | old results stay; amber dot on legend |
| Queued | 🕒 "Waiting for a free slot" · **■ Cancel** | the server's capacity reason first | normal | normal |
| Running | spinner "Computing indicators · 12 of 49 done" · **■ Cancel** (plain text after a divider, no box) | running phase count; notify switch | normal | normal; toast at the end |
| Partly failed (`partial_success`) | ● amber "Some indicators failed" **[▶ Run again]** | the failed steps' reasons | red dot on failed indicators | results that worked stay; failed indicator: the legend card |
| Failed | ● red "Last run didn't finish" **[▶ Run again]** | failed phase ✗; reason in a red box | red dot on failed indicators | failed indicator: card in the legend's place; others normal |
| Cancelled | ● grey "Run cancelled" **[▶ Update analysis]** | unfinished phases "Cancelled" | normal | normal |
| Offline | ◌ grey "Reconnecting…", no button | "Lost contact with the server…"; no ↻, no Check for updates | normal | map keeps what it has |
| Up to date | ● "Results ready", no button | ✓ phases, times, ↻ per phase, Check for updates | normal | normal |

Removed because they repeated the chip: the page-top "Setup incomplete"
banner, the map's "Analysis stopped", "Waiting for capacity" and
"Reconnecting" banners, the header's Re-run split button and its menu, the
Details button and side panel, the progress-bar row, and the phone run sheet
(`RunSheet`/`RunCard`).

### Phone (< 640 px)

- The top-bar chip is hidden; the status dot in the map pill replaces it.
  Both carry the live region; only the displayed one is in the accessibility
  tree, so it is announced once.

- Map full screen. A pill at the top: status dot (opens the summary sheet,
  with the state's button full width inside it) + painted indicator name ⌄
  (opens a 75 vh sheet with the indicator list and the Downloads drill-in;
  closes when an indicator is chosen).
- Layers and map display: from the map's control group, as on desktop.
- Legend: the same minimal legend, collapsed.
- Run log: full screen.

### Per-indicator state (real data)

- **Out of date:** `analysis.indicators.affected` (already served by
  `GET /projects/{id}/analysis/state`): nodes with `kind: "indicator"` and
  `status: "will_update"`; node id `indicator:<key>`. No server change.
- **Failed:** indicator steps (`task_kind: "indicator_compute"`,
  `status: "failed"`, `node_ref` = slug) of the run on screen. The step rows
  load today only while a run goes or the log is open; they must also load
  after a failed run.
- A list item matches when its metric key, its painted slug or its whole-city
  slug matches.
- *My call:* failed dots come from the latest run that computed indicators
  (a later data-only run must not clear them); the step rows of that run are
  fetched once after it ends. Picking an earlier run in the run log does not
  change the list or legend. When an indicator is both failed and out of date,
  the red dot wins.

### Server: run history

New: `GET /api/v1/projects/{project_id}/workflow-runs?limit=20` (1–100).

- Returns `{ items: WorkflowStateResponse[] }`, newest first, each item the
  same summary the project's `workflow-state` poll returns (phases with counts,
  no task rows). The newest item equals `workflow-state`'s answer.
- One run's steps: the existing `GET /api/v1/workflow-runs/{id}`.
- Repository: `list_workflows(project_id, scenario_key, *, limit)` on the
  workflow repository port and its SQLite adapter, same ordering as
  `get_latest_workflow` (`created_at DESC, rowid DESC`).
- Access: `PROJECT_READ` route policy; readable with a `projects:read` token
  (added to `token_scopes`).
- Regenerate `openapi.json` and `svelte/src/lib/api/schema.d.ts`.
- Tests: contract test (newest first, limit, newest = `workflow-state`); route
  policy and OpenAPI sync tests updated.
- `WorkflowStateResponse` has no run-level start/end time; the run log derives
  them from the phases. Adding `created_at`/`completed_at` to the response is
  a builder's call.

## Constraints

- Svelte 5 runes, shadcn-svelte/bits-ui kit, Tailwind; client-only SPA.
- Status words and colours from `lib/workflow/vocabulary.ts` and
  `conditionDotClass`/`conditionTextClass`; no new status vocabulary.
- One run-state reading: the chip must not re-derive what `runView`/
  `barTrack` already compute; that logic moves to one module the chip and
  summary share, and the old bar is deleted.
- Tests in the same PR (Tier 1–3 for the server; component tests for the
  chip states, the grouped list and the legend).
- Accessibility: one live region; every icon button has a name; ↻ reachable by
  keyboard; touch shows ↻ without hover.

## What goes away

`AnalysisRail` and the panel registry (`lib/analysis/panels.ts`), the
indicator cards, `WorkflowStatusBar`, the `WorkflowInspector` side panel,
`RunSheet`/`RunCard`, `MapLayersPanel`/`LayerPanel` row markup (replaced by
`GroupedLayers` rows), `DownloadPanel` markup, and the page banners listed
above. Their tests that only protect the removed behaviour go with them.

## Left to the builder

- Order of delivery and how to split it into PRs.
- Custom areas: a group in the indicator list (proposal), styled like the
  rest.
- Exact copy of notices and tooltips, keeping the words in the tables above.
- Whether run history adds run-level times to the response.
- Keeping the user's opacity and map view per browser (localStorage) or per
  project.
