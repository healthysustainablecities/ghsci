# Run details panel and project tabs

Status: approved by the owner (2026-12-26), third version, after two adversarial reviews.

## Why

- The run log takes two steps to open, covers the map, and from Data or Settings it moves the
  reader to Analysis.
- Once a project has results, Data is linked only from a dialog on the Overview. Saved
  snapshots live on that page and are just as hidden.
- The log lists steps and seconds. The reader's question is: can I use these results, and if
  not, what do I do?

## Tabs

Overview, Analysis and Data are always visible in the top bar. Below 1024 px they are a row of
their own under it. Settings stays the gear. A long project name shortens first. The Data page's
title becomes "Data and saved snapshots".

## Status control

- On every project page: state icon, state in words, and a visible **Details** button. On a
  phone: the state icon and Details. Every state has its own shape, not only its own colour
  (waiting is a clock, offline a crossed cloud). The accessible name says the state.
- Run, Update and Cancel are joined to it when the state asks for them. On a phone they are in
  the panel.
- **On the Overview there is no run command**, neither here nor in the panel: the page's banner
  keeps the one action, and the panel offers "Open Analysis".
- The status dot on the phone's Analysis map goes away.

## Panel

Details opens it; Details again or × closes it, and so does Escape when focus is inside.

- Beside the page from 1280 px, 400 px wide. Over the page below that, and always on the
  Overview, whose layout follows the window. On a phone: from the bottom, modal.
- Opening moves focus to its heading; closing returns it to Details.
- It stays open from tab to tab. The address (`?panel=workflow`) opens it on arrival and is then
  removed, so reload and Back never reopen it. Links inside the app open it directly. A project
  switch closes it.

From top to bottom:

1. **The answer**, one sentence; then the run's purpose, date and duration; then, when true,
   which results the reader sees (below).
2. **Three phases**, one line each: icon, name, what it did ("6 steps run, 8 unchanged", "122
   indicators"), duration. A phase opens on click: data steps as "Sources" and "Made from them",
   indicators by topic. ↻ runs one phase again.
3. **Problem blocks**, always open, under their phase. One block per cause: 22 indicators with
   the same error are one block. It has the reason, the action that can help, the steps it
   stopped, and the technical details with the e-mail report folded.
4. **Earlier runs**: icon, purpose, date, duration. A click shows that run in the panel with its
   own result, never the project's state today, and without actions.
5. **Bottom**: "Get newer data and update", with the line "Looks for newer source data.
   Unchanged steps are kept." While running: Notify me and Cancel.

### One name for each thing

| Thing | Text |
|---|---|
| All is well, in status and panel | Up to date |
| Run on what changed | Update |
| Run with a source check, everywhere | Get newer data and update |
| Run of all steps | Full run |
| Run of one phase | Data preparation only, Indicators only, Report only |
| OpenStreetMap step and its file | OpenStreetMap data |

### States

The first state that is true gives the sentence; the next one, if any, a second line.

| Order | State | The answer | Action |
|---|---|---|---|
| 1 | Offline | Reconnecting…, last known state marked as old | none |
| 2 | Cancelling | Cancelling… | none |
| 3 | Waiting for a slot | Waiting for a free slot | Cancel |
| 4 | Running | Preparing data: 5 of 14 steps; phase 1 of 3; the step running now and for how long | Cancel |
| 5 | Setup incomplete | Setup incomplete | Finish setup |
| 6 | Never run | Not run yet | Run analysis |
| 7 | Failed | Stopped while preparing data / computing indicators | see "Run again" |
| 8 | Cancelled | Run cancelled | Update |
| 9 | Out of date | Needs an update, and what changed | Update |
| 10 | Incomplete | Finished, but heat data is missing | see "Run again" |
| 11 | Report failed | Up to date, but the report could not be made | Make the report |
| 12 | Report out of date | The report is out of date | Update report |
| 13 | Up to date | Up to date | none |

**Incomplete** is the important one. Four recorded runs "succeeded" without heat data; today
the status looks only at the indicators' warnings, and the server calls such a project
up to date. The Overview says it too: "Heat results are missing for this city."

### Which results the reader sees

Data preparation changes the input layers in place, so "the map still shows the old results" is
not always true. The panel says it only when the app can still read those results:

- preparing or computing: "Until the new results are ready, you see those of 21 December."
- report phase: "The new results are ready. The report is being made."
- stopped, readable: "You still see the indicators of 21 December."
- stopped, not readable: "Some earlier results cannot be shown until a run finishes."

After a stopped run the Overview keeps the city profile when it is readable; today it hides it.

### Run again

It is hidden **when the app knows it cannot work** (source gone, wrong setting, damaged
database), in the status, on ↻ and in the panel alike. For an unknown error it is offered
without a promise: 77 of the 79 recorded errors are of an unknown kind. Known optional steps get their own
sentence ("Heat data could not be made").

## How it is built

- **One owner of the run**, for one project at a time: a component that draws nothing, loaded
  lazily inside the project layout, with the project's id as a constant. It publishes to the
  slot the top bar already reads (`runStatusSource`); top bar, panel and Analysis read it.
  `globalRunStatus` is removed.
- This fixes a fault found in the review, by reading the code: confirming Rebuild on one project
  and switching before the reset answers would start a run on the other project.
- The panel is drawn in the root layout beside `<main>`, blocked together with it during a
  project switch. End-of-run messages move so they do not cover Cancel.
- It replaces `RunSummary`, `RunLog`, `WorkflowInspector` and `RunFailure`, which are removed.
- One message when a run ends, not two.
- **"Unchanged" is counted anew.** Today a step that found a file in the cache counts as reused
  even when it then worked for several seconds (28 of the population grid's 137 runs).
- **A small server change**: the run's `start_phase`, `recompute_policy` and
  `source_update_mode` are stored but not sent; the purpose needs them.
- Texts in English and Spanish.

## Order of work, in one pull request

1. The tabs and the Data page's title.
2. The server fields, then one owner of the run, with the Rebuild fix.
3. The panel, the states and the wording; the old log is removed.

## Time bars

Tried in the mockup and dropped by the owner. At the mockup's size the typical run shows 59 % of
its data steps and 97 % of its indicators under 3 px wide. Durations stay as numbers.

## Later, not now

- Who started a run, why each step was run again, and what changed in the results since the
  previous run. The last is the most useful one.
- An address for one run; more than the latest 20 runs.
- Error kinds for the frequent unknown errors, so more of them get a real action.

## Alternatives considered

A page of runs (the reader leaves the map), a dock under the map (half its height, poor on
phones), Data in the project menu (hidden until opened) or inside Analysis (not reachable from
the Overview).

## Checks

- Unit tests: every row of the states table and each pair that can be true together; one block
  per cause; earlier runs keep their own result; no Run again when it cannot work; Rebuild
  followed by a project switch.
- Browser tests: Data in one click from every page; the panel opens on every project page
  without leaving it; no run command on the Overview; the map is not reloaded; focus in and
  out; 44 px targets on touch.
- By eye at 390, 768, 1024, 1280 and 1440 px, light and dark, Spanish, 200 % text, keyboard only.
