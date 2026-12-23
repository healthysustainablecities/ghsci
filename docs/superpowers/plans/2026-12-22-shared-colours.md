# Shared Map Colours Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Overview, the Analysis page and the PDF report take every map colour from one file, so a measure has one scale and one direction everywhere.

**Architecture:** `src/ghsci/colours.json` holds the scales and says which topic, metric and layer uses which. Python loads it through `ghsci.colours`; the web build inlines it, as it does the language list, and reads it through `#lib/colours`. Existing map, legend and PDF drawing code stays and is handed different colours.

**Tech Stack:** Python 3.12, Pydantic v2, pytest; SvelteKit, Svelte 5 runes, d3-scale-chromatic, Paraglide, vitest, Playwright; Typst.

**Spec:** `docs/superpowers/specs/2026-12-22-shared-colours-design.md`

## Global Constraints

- One branch, `feat/shared-colours`, and one pull request at the end. Pushing, opening the pull request and merging each need the owner's word.
- Change no file under `src/ghsci/indicators/` or `src/ghsci/spatial/`, and import `ghsci.colours` from neither: both are hashed into every indicator, so every project would recompute.
- No new dependency.
- Colour values are exactly the spec's. No scale colour may be written anywhere but `src/ghsci/colours.json`.
- Colour rule, the same in both languages: position `t` in 0..1 on `k` colours lies on the straight line, per sRGB channel, between colours `floor(t*(k-1))` and the next; each channel is `floor(x + 0.5)`; output is lower-case `#rrggbb`. `n` colours are taken at `i/(n-1)`; `n = 1` gives the last.
- New copy goes in `svelte/messages/en.json` and `es.json`, each new Spanish key marked `"draft"` in `es.review.json`, then `npm run i18n -- --sort`.
- Run only the touched tests while working, and one full run before the pull request. Python runs through the project `.venv`. Stage files by name.

## Review Focus

- **A palette was already chosen, or saved settings are old or broken:** the page opens on By topic and keeps other map settings. Task 4.
- **A walkability map whose values are all above 0, or pass 6:** 0 keeps the middle colour; values outside fall in the end classes. Task 4.
- **A city with one value everywhere:** one class, a readable legend. Tasks 3 and 4.
- **A PDF drawn by custom areas:** an area at 0 % and one with no value still differ. Task 6.
- **A search limit that removes walking classes:** the nearest class keeps its colour. Task 3.

---

### Task 1: The colour file and its Python reader

**Files:**
- Create: `src/ghsci/colours.json`, `src/ghsci/colours.py`, `tests/unit/test_colours.py`, `tests/fixtures/colour_samples.json`
- Modify: `pyproject.toml` (package data), `scripts/ci_changes.py` (`_FRONTEND`)

**Interfaces, produces:**
- JSON keys: `scales: {name: [5 hex]}`, `topics: {topic: scale}`, `metrics: {metric key: {scale, range?}}`, `layers: {raster layer id: scale}`, `study_area: hex`.
- `colours.sample(scale: str, n: int) -> list[str]`
- `colours.scale_of_metric(key: str, topic: str) -> str`: the metric's entry, else its topic's; an unknown topic raises `KeyError`.
- `colours.scale_of_layer(layer_id: str) -> str` and `colours.STUDY_AREA: str`.
- `colour_samples.json`: `[{"scale", "n", "colours"}]` for each scale at n = 1, 4, 5 and 9. The web tests read it too.

- [ ] **Step 1:** Write failing tests:
  - `test_samples_match_the_shared_table`
  - `test_every_published_metric_has_a_scale`: over `published_metrics()`, each resolves to a name in `scales`.
  - `test_every_named_exception_exists`: each `metrics` key is a published metric; each `topics` key is a `Topic`.
  - `test_every_raster_layer_has_a_scale`: `layers` has exactly the ids of `LAYER_REGISTRY` whose `transport_hint` is `"raster"`.
  - `test_the_file_ships_with_the_package`: `pyproject.toml` package data lists `colours.json`.
- [ ] **Step 2:** Run `pytest tests/unit/test_colours.py`. Expected: import error.
- [ ] **Step 3:** Write the JSON from the spec's tables and the module. Work out the 5-colour rows of `colour_samples.json` by hand from the spec; generate the rest once and check that the ends equal the scale's ends.
- [ ] **Step 4:** Run `pytest tests/unit/test_colours.py tests/unit/test_ci_changes.py`. Expected: pass.
- [ ] **Step 5:** Commit `feat(colours): one file for every map scale`.

### Task 2: The web reader and the readability checks

**Files:**
- Create: `svelte/src/lib/colours/index.ts`, `svelte/src/lib/colours/colours.test.ts`
- Modify: `svelte/vite.config.ts`, `svelte/src/app.d.ts`

**Interfaces, produces:**
- `type ScaleName = 'access' | 'amount' | 'vegetation' | 'heat' | 'midpoint'`
- `scaleColours(name: ScaleName, n: number, reversed = false): string[]`
- `scaleOfMetric(key: string, topic: string): ScaleName`; an unknown topic gives `'amount'`, so a newer server cannot blank the map.
- `rangeOfMetric(key: string): readonly [number, number] | null`
- `scaleOfLayer(id: string): ScaleName`, `'amount'` for an unknown id; `STUDY_AREA: string`.

- [ ] **Step 1:** Write failing tests. Move `VISION`, `seen` and `apart` here from `topics.test.ts`.
  - samples match `tests/fixtures/colour_samples.json`
  - five classes: every pair, and each class against `#f2f3f0` and `#0e0e0e`, more than 0.07 apart in all four kinds of vision
  - `access`, `amount`, `vegetation`, `heat`: lightness falls at each step for n = 3 to 9; `midpoint`: both ends darker than the middle
  - `access` at 4 and 5 classes: more than 0.07 from the no-result grey `#5e5e5e`, now `MAP_INK`'s in both themes
- [ ] **Step 2:** Run `npx vitest run src/lib/colours`. Expected: fail.
- [ ] **Step 3:** Inline the JSON as `__COLOURS__` beside `__UI_LANGUAGES__`, declare its type, write the module.
- [ ] **Step 4:** Run the same tests, and `pytest tests/unit/test_ci_changes.py tests/unit/test_release_frontend_layout.py`. Expected: pass.
- [ ] **Step 5:** Commit `feat(colours): the web app reads the shared scales`.

### Task 3: The Overview

**Files:**
- Modify in `svelte/src/lib/components/project/home/`: `profile.ts`, `topics.ts`, `topics.test.ts`, `ClassLegend.svelte`, `ProfileMap.svelte`, `profileMap.ts` and the tests beside them
- Modify: `svelte/messages/en.json`, `es.json`, `es.review.json`

**Interfaces:**
- Consumes: `scaleColours`, `scaleOfMetric`.
- Produces: `MeasureMap` has `scale: ScaleName`, `reversed?: boolean` and `benchmark?: number` in place of `ramp`. `classesOf` still returns `{ breaks, ramp, bands }`, plus `mark: number | null`, the index of the class that starts at the benchmark.

- [ ] **Step 1:** Write failing tests in `topics.test.ts`:
  - walking maps are `access`, reversed: with four classes the nearest is `#08306b`; with classes cut by the search limit it still is
  - density and intersections are `amount`, `benchmark` 5700 and 100, `mark` 2; with the project's own threshold, or outdated settings, `mark` is null
  - each grid measure's scale equals `scaleOfMetric` for the metric it paints: `neighbourhood_population_density`, `neighbourhood_intersection_density` (topic `density`), `green_cover_pct` (`green_space`), `urban_heat_guhvi_class` (`urban_heat`)
  - a temperature sample of one value gives two classes, as today
  - `ClassLegend` with `mark: 2` shows the mark at the left edge of the third class, with its text for screen readers; with `null`, no mark
- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3:** Implement. `Row.map` also receives the `TopicInput`, so the two density rows set `benchmark` only when `publishedThreshold(input, …)` holds. Walking colours are `scaleColours('access', 4, true)` cut to the class count. The mark is a small triangle over the swatches, labelled with the new message `legend_benchmark` ("Benchmark" / "Valor de referencia"). Delete the four `*_RAMP` constants.
- [ ] **Step 4:** Run `npx vitest run src/lib/components/project/home` and `node --test 'scripts/*.test.mjs'`. Expected: pass.
- [ ] **Step 5:** Commit `feat(overview): maps take the shared scales`.

### Task 4: The Analysis page

**Files:**
- Modify: `svelte/src/lib/components/layers/palettes.ts`, `paint.ts`, `layerCatalog.ts`, `GroupedLayers.svelte`; `svelte/src/lib/stores/preferences.svelte.ts`; `svelte/src/lib/choropleth/fixedScales.ts`, `classification.ts`, `legend.ts`; `GraduatedLegendImplementation.svelte`; `svelte/src/lib/analysis/resultsController.svelte.ts`; `svelte/src/lib/components/analysis/areaModel.ts`; `svelte/src/routes/projects/[project_id]/analysis/+page.svelte`; `svelte/src/lib/components/preferences/PaletteSelect.svelte`; the messages and the tests beside them

**Interfaces, produces:**
- `MapPrefs.mapColours: 'topic' | PaletteId` replaces `palette`; default `'topic'`; `setMapColours(id)` replaces `setPalette`.
- `mapRamp(prefs: MapPrefs, scale: ScaleName, n: number): readonly string[]`: the shared scale for `'topic'` or an unknown id, else the chosen palette. It replaces every call of `paletteRamp`.
- `fixedScaleFor(unit, range?: readonly [number, number] | null)`: a range gives five equal classes over it and wins over the unit.
- `areaScale(rows, unit, ramp, range?)`; `AreaMeasure` gains `key` and `topic`, set in `areaMeasures()`.
- `ChoroplethScale.open?: boolean`: the ends are limits, not the data's own, so the legend writes "under x" and "x or more".
- `DEFAULT_CLASSIFICATION` is quantile, 5 classes.

- [ ] **Step 1:** Write failing tests:
  - default settings: access is `access`, density `amount`, `sp_walkability_index` `midpoint` with breaks -3.6, -1.2, 1.2, 3.6; a component's are -1.8, -0.6, 0.6, 1.8
  - `urban_heat_guhvi_class`: `range` [0.5, 5.5] gives five classes, labelled 1 to 5, also where a city lacks a class
  - walkability values all above 0, and one of 8: same breaks, 8 in the last class, whose row reads "3.6 or more"
  - switching from an access metric to walkability: the map waiting to be shown already has walkability's scale and limits, and the one on screen keeps access's
  - one value everywhere: one class
  - a stored `{palette: 'viridis', zoomScaling: false}` loads as `mapColours: 'topic'`, `zoomScaling: false`; a stored blob that is not an object loads the defaults
  - Magma chosen: every Analysis map uses it, darkest for the highest value; an Overview map does not change
  - each of the nine palettes gets darker at each step, n = 3 to 9
  - `PaletteSelect` offers "By topic" first, checked by default, showing one colour strip per scale
  - a layer row's symbol shows its own scale
- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3:** Implement. In the controller, `paintOf` finds the metric from the frame's own `item.slug`: it serves both the map on screen and the next one, so `paintedMetric` would be wrong for the second. Sample the five interpolated palettes from high to low. Delete `CHOROPLETH_RAMP`, `PaletteOption.ramp` and the `layerColors` reader. Leave `MetricDistribution.svelte` calling `fixedScaleFor(unit)` alone, so its bars do not move.
- [ ] **Step 4:** New messages: `palette_by_topic` ("By topic" / "Por tema"); `palette_description` becomes "Colours for maps on the Analysis page. By topic matches the Overview and the PDF report." and its Spanish. Also `legend_under` and `legend_or_more`, unless equal messages exist. Keep `palette_label`: an e2e test reads it. Spanish keys are drafts.
- [ ] **Step 5:** Run `npx vitest run src/lib/components/layers src/lib/components/preferences src/lib/components/analysis src/lib/choropleth src/lib/stores src/lib/analysis` and the analysis page's test. Expected: pass.
- [ ] **Step 6:** Commit `feat(analysis): maps are coloured by topic unless a palette is chosen`.

### Task 5: One copy of the layer colours in the web app

**Files:**
- Modify in `svelte/src/lib/components/`: `layers/layerCatalog.ts`, `map/aoi.ts`, `project/ProjectOutline.svelte`; and `src/ghsci/templates/preview.py`
- Delete: `svelte/src/lib/components/map/aoiColor.ts`
- Test: `layerCatalog.test.ts`, `aoi.test.ts`, `tests/unit/test_template_preview.py`, `tests/unit/test_colours.py`

**Interfaces, produces:** `LayerCatalogEntry` has no `color`. `resolveLayerStyle` takes the user's colour, else the layer's own from the server, else `STUDY_AREA` for `region`, else `#888888`.

- [ ] **Step 1:** Write failing tests: a layer takes the server's colour; `region` without a layer takes `STUDY_AREA`; a user's colour wins; `LAYER_REGISTRY["region"].color` equals the file's `study_area`; the region preview is byte for byte the committed SVG.
- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3:** Implement. The layers API and `layer_registry.py` do not change.
- [ ] **Step 4:** Run the listed tests and `npm run check`. Expected: pass.
- [ ] **Step 5:** Commit `refactor(layers): the web app keeps no copy of the layer colours`.

### Task 6: The PDF report

**Files:**
- Modify: `src/ghsci/reports/figures.py`, `src/ghsci/reports/view.py`, `src/ghsci/reports/build.py` (`report_settings_identity`: version 2), `src/ghsci/i18n/messages/*.json`
- Delete: `src/ghsci/reports/batlow.json`
- Test: `tests/unit/test_report_figures.py`, `test_report_view.py`, `test_report_build.py`, `test_report_render.py`, `tests/reports/test_report_standards.py`, `tests/unit/fixtures/report_figures/legacy_golden.json`

**Interfaces, produces:** `MapKind.scale: str`, required, replaces `ramp`. `palette(kind)` returns `colours.sample(kind.scale, kind.classes or 256)`. `scale_hex(scale, value, vmin, vmax)` replaces `batlow_hex`.

- [ ] **Step 1:** Write failing tests:
  - for each of the nine maps, grid and area kind, `MapKind.scale` equals `scale_of_metric` for the metric owning the slug it draws (`MAPS`; for areas, `AREA_MAPS` through `AREA_COPY_SLUGS`); for temperature, the scale of layer `heat_lst`
  - walkability at -6, 0 and 6 is `#8f4205`, `#eedba6`, `#2b5096` within one step of 256
  - access chart bars use `access`
  - green space access: grid squares at 0 undrawn; an area at 0 % is `#afd1e7` and one without a value is hatched; parks are drawn after the squares, solid, with a 0.2 pt dark outline
  - the access chart's dots and lines and the target triangle have a white edge
  - the references page has no colour-scale credit
  - the report identity's version is 2
- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3:** Implement. Keep value lookup, ticks, ranges, layout and the squares' opacity. Leave the frozen `"version": 1` in `legacy_fingerprints` alone. Remove batlow, its citation, the `citation_colour` message in every language, `colours` in `legacy_golden.json` and its test. Reword the module text to say what still follows legacy.
- [ ] **Step 4:** Run `pytest tests/unit/test_report_*.py tests/reports`. Expected: pass, PDF/UA and PDF/A checks included.
- [ ] **Step 5:** Commit `feat(reports): maps take the shared scales`.

### Task 7: Records, real maps and the full run

**Files:**
- Create: `docs/adr/0031-one-file-of-map-colours.md`
- Modify: `docs/adr/0014-report-rendering-typst.md` (a line pointing to 0031), `docs/architecture/13_REPORTS.md`, `docs/architecture/18_FRONTEND_ARCHITECTURE.md`, `CHANGELOG.md`

- [ ] **Step 1:** Write the ADR (the spec's rules, approaches and evidence) and the document changes. The changelog says: colours now match across pages and PDF, saved palette choices reset once, reports show as out of date until the next update.
- [ ] **Step 2:** Search for leftovers. `grep -rniE "batlow|WALK_RAMP|HEAT_RAMP|GREEN_RAMP|BENCHMARK_RAMP|CHOROPLETH_RAMP|AOI_COLOR|paletteRamp|citation_colour" src svelte/src tests` finds only the `source` note of `legacy_golden.json`. Each scale colour of the spec is found only in `colours.json` and tests.
- [ ] **Step 3:** Compare every indicator's code version with `origin/main`: all equal.
- [ ] **Step 4:** With a local copy of a real city, capture the Overview, Analysis and PDF maps of vegetation, temperature, vulnerability, population density, walkability and access, in light and dark. Send them to the owner side by side. **Stop until the owner approves the look.**
- [ ] **Step 5:** Full run: `make lint`, `make type-check`, `make test-fast`, `make test-integration-e2e`; in `svelte/`: `npm run lint`, `npm run check`, unit tests, `npm run build`, the deterministic e2e tests. All pass; the bundle check stays in budget.
- [ ] **Step 6:** A whole-branch review by a fresh reviewer; fix what it finds; commit. Then ask the owner before pushing and opening the one pull request.
