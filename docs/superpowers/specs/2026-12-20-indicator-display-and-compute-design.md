# Per-project indicator display and compute — design

Date: 2026-12-20. Status: draft for owner approval.

## Intent

A project owner decides, per project, which indicators the Analysis page shows
and which the pipeline computes. Today both are hard to change:

- **Display** is tied to editorial copy: an indicator appears in Analysis iff its
  spec carries `publication=MetricLabel(...)`. Hiding one means deleting its copy.
  No project can change it.
- **Compute** exists only as `indicators.disabled` (a per-*slug* list in
  `settings/indicators.py`, consumed by `indicators/config.py::disabled_slugs`),
  with no UI. Per-slug is the wrong unit: a reader can switch off the whole-city
  figure of an indicator while keeping its map grid.

The first concrete use: hide the six indicators that compare the city with the
25-city baseline (`z_local_daily_living`, `z_local_nh_population_density`,
`z_local_nh_intersection_density`, `all_cities_walkability`, and the above/below
25-city median pair). They still compute; they are just not shown by default.

## Goals

- One unit for both choices: the **published metric** (one Analysis row: map grid
  + whole city), identified by the stable `PublishedMetric.key` already served by
  `GET /api/v1/catalog/metrics`.
- Three states per metric: **shown** (computed, listed), **hidden** (computed,
  kept in downloads and available to other indicators, not listed), **off** (not
  computed).
- Code-level defaults per metric, separate from the editorial copy.
- Per-project override, editable in Settings → Indicators.
- Backend is the single source of "what this project shows".

## Non-goals

- The backend report (`reports/`): it reproduces the fixed legacy report layout
  (`templates/spatial/layout.yaml`) and keeps its own indicator list. An
  indicator the report needs that is **off** renders as missing, as today.
- Compare (`/compare`): cross-project, keeps using the global catalog with code
  defaults applied (shown only). Per-project choices do not apply there.
- Unpublished intermediates (sample-point distances, raw scores): no switch. They
  compute whenever something shown or hidden needs them.
- No reordering or renaming of indicators per project.

## Anti-goals

- Toggling show/hide must **never** mark a result stale or trigger recompute.
- A hidden indicator must not vanish from downloads or from composites that need it.
- No second place (frontend table, localStorage) deciding visibility.

## Approaches considered

- **A. Backend resolves per project (chosen).** New `GET /projects/{id}/metrics`
  merges code defaults with the project's choices and returns each metric with
  its state; Analysis and Overview consume it. One answer everywhere; cost is one
  endpoint + one config change.
- B. Frontend filters the global catalog with the draft. Smaller, but Overview
  would repeat the filter and the two drift.
- C. localStorage preference. Rejected: not shared across users of the project.

## Design

### Defaults (code)

- Add a `default_display: Literal["shown", "hidden"] = "shown"` to the publication
  declaration (beside `MetricLabel` on the owning spec, or as a field of the
  publication — builder's call, but it must not live inside the reader copy
  strings). One place per metric; no separate list to keep in sync.
- Initial `hidden` defaults (owner decisions, 2026-12-20 category review; 21 of
  52 hidden, 31 shown):
  - **Access**: none hidden (all 15 shown, including the 6 food & drink places
    and large public green space).
  - **Walkability**: the six 25-city comparisons above.
  - **Density**: none hidden.
  - **City profile**: all five — `sample_point_count`, `region_area_sqkm`,
    `region_population`, `intersection_count`, `intersections_per_sqkm`. Legacy
    calls these study-region information, not indicators; population and area
    are on the Overview card and the population layer.
  - **Green space**: none hidden.
  - **Urban heat**: the nine index inputs and the coverage check —
    `urban_heat_land_surface_albedo`, `urban_heat_ndvi`, `urban_heat_ndbi`,
    `urban_heat_local_climate_zone_ordered`,
    `urban_heat_population_density_per_sqkm`, `urban_heat_vulnerable_pop_pct`,
    `urban_heat_child_dependency_ratio`, `urban_heat_subnational_hdi`,
    `urban_heat_infant_mortality_rate`, `pct_urban_heat_guhvi_measured`. Shown:
    the index, its class, people most vulnerable, land surface temperature and
    the three sub-scores.
- The legacy report's log-scale distribution chart of neighbourhood densities
  (with the 5,700 / 100 thresholds) is **not** part of this work; separate
  follow-up.
- "Dense enough / Connected enough for walking" stay **shown** (owner decision
  2026-12-20): their thresholds come from the 25-city study (Cerin et al. 2022)
  but they are absolute yes/no tests, not a comparison with the 25 cities.
- `off` is never a code default (that is a project decision).

### Project config

- Replace `IndicatorSettings.disabled: list[str]` with
  `IndicatorSettings.display: dict[str, Literal["shown", "hidden", "off"]]`, keyed
  by published-metric key. Absent key = code default.
- Validation at apply/run: unknown key → `UnresolvableConfigError` (same as the
  current unknown-slug check). Draft stays permissive.
- `disabled_slugs(project_config)` becomes "every slug of every metric whose state
  is `off`" (expanded via the metric families in `indicators/metrics.py`). The
  planner's existing cascade then drops dependents unchanged.
- Breaking change is fine: existing projects are recomputed; the built-in Las
  Palmas example and any fixtures using `disabled` are updated.
- **Fingerprint rule:** only the `off` set may reach any compute/phase
  fingerprint. `shown`↔`hidden` changes must leave every fingerprint and
  freshness state unchanged. Builder verifies where indicator config enters the
  workflow fingerprints (`workflow/phase_thunks.py`, `api/workflow_service.py`)
  and adds a test asserting a shown→hidden flip changes nothing.

### When each choice applies

- shown/hidden: read from the **draft**, immediately, no run.
- off/on: *display* follows the draft immediately (an `off` metric leaves the
  Analysis list at once, like `hidden`); *compute* takes effect at the next Run
  analysis (frozen into the snapshot like today's `disabled`). Settings shows
  "applies at next run" on a Compute switch changed since the last run.
  (Builder-check call: one source — the draft — for the endpoint; no "pending"
  state.)
- Prior results of an `off` metric: storage unchanged (they stay frozen, as
  `disabled` does today), but no reader surface uses them — not listed, and
  **excluded from downloads**, so nobody exports a stale value. (Builder-check
  call.)
- A metric whose required dependency is `off` resolves to `off` as well, with
  `off_reason: [<key of the off dependency>, …]`. Settings shows it switched off
  and disabled, naming the cause ("Off because Dense enough for walking is off");
  switching the dependency back on restores it. The endpoint computes this cascade
  from the registry (same rule as the planner's). (Builder-check call: not an
  empty row, not a blocked switch.)

### API

`GET /api/v1/projects/{project_id}/metrics` → the published-metric list (same
shape and order as `/catalog/metrics`, localized) plus per item:

- `display`: `"shown" | "hidden" | "off"` (resolved: draft override else default)
- `default_display`: the code default, so the UI can show "changed from default"
- `needed_by`: keys of other published metrics that require this one, following
  chains through unpublished steps (so the UI can warn before switching it off)
- `off_reason`: when `display` is `off` because a dependency is off, the keys of
  those dependencies; empty when the project switched it off itself

Pure read; must not open the locked per-project DB (reads draft from the global
DB + registry, like the layers manifest).

### Frontend

- **Analysis page** (`IndicatorsPanel` / `IndicatorList` via
  `indicatorModel.ts`, `resultsController`, `areaModel`): read the project
  metrics endpoint instead of `/catalog/metrics`; list only `shown`.
- **Overview city summary** (`api/city_summary.py` + `citySummary.ts`): the
  result boxes (`citySections`) list only `shown` metrics. The card facts
  (`cityFacts`, the fixed `CARD_FACTS` list: population, area, density,
  intersections) are **not** filtered by display — they are the city's
  description, and City profile is hidden by default. They drop out only when
  `off` (no result to show).
- **Settings → Indicators** (existing page,
  `routes/projects/[project_id]/settings/indicators`): add a list of every
  published metric grouped by topic, each row with **Show** and **Compute**
  switches (Compute off forces Show off). Writes `config.indicators.display` to
  the autosaving draft; writes only non-default values (reset = delete key).
  Switching Compute off for a metric with non-empty `needed_by` shows an inline
  warning naming them ("Walkability needs Dense enough for walking"). Existing
  parameter forms on that page stay.
- Downloads: hidden metrics remain in exports; `off` metrics are left out.

## Tests (Tier 1–3 with the change)

- Config: unknown key rejected at run; `off` expands to all family slugs;
  dependent cascade still works (port the existing `disabled` tests).
- Fingerprint: shown→hidden flip leaves phase fingerprints/freshness identical.
- Endpoint: defaults, override precedence, `needed_by`, 25-city metrics hidden
  by default.
- Frontend: Analysis lists only shown; Settings switches write the draft; warning
  appears for `needed_by`.

## Left to the builder

- Exact field placement of `default_display` on the spec.
- Whether `/catalog/metrics` also gains `default_display` (fine if useful for
  Compare).
- Settings row layout, within the existing shadcn-svelte kit.
