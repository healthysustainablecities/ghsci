# Per-project indicator display and compute — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Each project chooses, per published metric, `shown` / `hidden` / `off`; code declares the default; the backend resolves the list and Analysis, Overview, downloads and Settings consume it.

**Architecture:** A `default_display` field on the publication owner spec gives the code default. One pure module `indicators/display.py` resolves a project's `indicators.display` map against the registry (state, default, `needed_by`, `off_reason`, and the slug set to skip). `disabled_slugs()` keeps its name and callers but now returns that skip set, so planner cascade and fingerprints work unchanged. A new `GET /api/v1/projects/{project_id}/metrics` serves the resolved list from the draft; the frontend swaps `/catalog/metrics` for it everywhere but Compare.

**Tech Stack:** Python 3.12, Pydantic v2 strict, FastAPI; SvelteKit + Svelte 5 runes, TanStack Query, openapi-typescript, shadcn-svelte, paraglide.

**Spec:** `docs/superpowers/specs/2026-12-20-indicator-display-and-compute-design.md`

## Global Constraints

- Unit of choice = published-metric key (`PublishedMetric.key`, same as `MetricFamily.key`). No per-slug switch in any UI.
- States: `"shown" | "hidden" | "off"`. Code default is only ever `"shown"` or `"hidden"`.
- Code-default `hidden`: exactly the 21 keys in `HIDDEN_BY_DEFAULT` (Task 1): the six 25-city comparisons, all five City profile metrics, and the nine urban-heat index inputs plus `pct_urban_heat_guhvi_measured`. Everything else (31 metrics) is `shown`, including `local_nh_population_density_meets_threshold` and `local_nh_intersection_density_meets_threshold`.
- Config stores only non-default values: `IndicatorSettings.display: dict[str, Literal["shown","hidden","off"]]`; `IndicatorSettings.disabled` is **deleted** (no compat shim; projects are recomputed).
- A `shown`↔`hidden` change must not change `compute_fingerprints(config)` (any field).
- Hidden: absent from Analysis list and Overview figures; present in downloads. Off: absent from all three.
- Compare (`/compare`) and the backend report (`reports/`) are untouched.
- Endpoint must not open the per-project DuckDB (draft from the global repo + registry only).
- Lint `TID251`, `mypy --strict`, `ruff`; frontend `npm run check` + `npm run lint`. Run only touched tests per task; one full `make test-fast` + frontend `npm test` at the end.

## Review Focus

- A draft with `display` keys for a metric that no longer exists (renamed in code) → apply/run fails with `UnresolvableConfigError` naming the key; the endpoint itself ignores it (draft is permissive) rather than 500. Test in Task 2 + Task 4.
- A project with no `indicators` section at all (old draft) → endpoint returns code defaults; Settings seeds `{overrides: {}, display: {}}`. Test in Task 4 + Task 6.
- Switching a metric back to its default removes the key, so a later code-default change reaches the project. Test in Task 6.
- Turning `off` a dependency of a `hidden` metric still cascades it to `off` (cascade ignores display). Test in Task 2.
- Overview for a project whose every region figure is hidden → empty-state, not a crash. Test in Task 5.

---

### Task 1: `default_display` on the spec + the reviewed defaults

**Files:**
- Modify: `src/ghsci/indicators/decorator.py` (`IndicatorSpec`, `indicator(...)` kwarg)
- Modify: `src/ghsci/indicators/metrics.py` (`PublishedMetric` gains `default_display`)
- Modify: `src/ghsci/indicators/builtins/composites.py` (`all_cities_walkability` spec, `_median_flag`, the z_ specs)
- Test: `tests/unit/test_published_metrics.py`

**Interfaces:**
- Produces: `IndicatorSpec.default_display: Literal["shown", "hidden"] = "shown"`; `PublishedMetric.default_display: Literal["shown", "hidden"]` (taken from the publication owner).

- [ ] **Step 1: Write failing tests**

```python
HIDDEN_BY_DEFAULT = {
    # Walkability: the 25-city comparisons
    "z_local_daily_living", "z_local_nh_population_density",
    "z_local_nh_intersection_density", "all_cities_walkability",
    "all_cities_walkability_above_median", "all_cities_walkability_below_median",
    # City profile: study-region facts, not results
    "sample_point_count", "region_area_sqkm", "region_population",
    "intersection_count", "intersections_per_sqkm",
    # Urban heat: index inputs + coverage check
    "urban_heat_land_surface_albedo", "urban_heat_ndvi", "urban_heat_ndbi",
    "urban_heat_local_climate_zone_ordered",
    "urban_heat_population_density_per_sqkm", "urban_heat_vulnerable_pop_pct",
    "urban_heat_child_dependency_ratio", "urban_heat_subnational_hdi",
    "urban_heat_infant_mortality_rate", "pct_urban_heat_guhvi_measured",
}

def test_hidden_by_default_is_exactly_the_reviewed_set() -> None:
    hidden = {m.key for m in published_metrics() if m.default_display == "hidden"}
    assert hidden == HIDDEN_BY_DEFAULT

def test_default_display_needs_a_publication() -> None:
    with pytest.raises(ValidationError):  # same pattern as _publication_has_topic
        IndicatorSpec(slug="x", name="x", default_display="hidden", ...)
```

(Keys verified against `published_metrics()` on 2026-12-20.)

- [ ] **Step 2:** `pytest tests/unit/test_published_metrics.py -v` → FAIL (`default_display` unknown).
- [ ] **Step 3:** Add the field + a model validator rejecting `default_display="hidden"` without `publication`; thread it through `indicator(...)` and `register_from_table` row builders; set `"hidden"` on the owners of the 21 keys (table rows via `register_from_table`, hand-written specs directly); populate `PublishedMetric.default_display` in `published_metrics()`.
- [ ] **Step 4:** Rerun → PASS. Also `pytest tests/unit -k "metric or catalog" -q`.
- [ ] **Step 5:** Commit `feat(indicators): code default for whether a metric is shown`.

### Task 2: `indicators/display.py` — the resolver

**Files:**
- Create: `src/ghsci/indicators/display.py`
- Test: `tests/unit/test_indicator_display.py`

**Interfaces:**
- Consumes: `published_metrics()`, `metric_families()`, `indicator_registry`, `PublishedMetric.default_display`.
- Produces:
  ```python
  DisplayState = Literal["shown", "hidden", "off"]

  class ResolvedDisplay(BaseModel):  # frozen
      key: str
      display: DisplayState
      default_display: Literal["shown", "hidden"]
      needed_by: list[str]   # published keys that require this one (transitively, through unpublished slugs), sorted
      off_reason: list[str]  # keys of explicitly-off metrics that cascaded this one off; [] otherwise

  def resolve_display(choices: Mapping[str, str], *, strict: bool) -> dict[str, ResolvedDisplay]
  def off_slugs(choices: Mapping[str, str]) -> set[str]
  ```
  `strict=True` raises `UnresolvableConfigError("indicators.display references unknown metric(s) [...]")` on unknown keys or values; `strict=False` drops them.

Rules:
- `off_slugs` = every slug of every family (all grains, not just portal grains, plus slugs whose `output_of` lands in the family) whose key is explicitly `"off"`.
- Required-dependency edges = the same predicate the planner's cascade uses for *required* `IndicatorResultInput`s (`planner.py` feasibility pass; reuse/extract it, do not re-derive). An optional input never cascades.
- A metric is cascaded `off` if any of its portal-grain slugs transitively requires a slug in `off_slugs`; `off_reason` lists the explicitly-off keys responsible.
- Precedence: explicit `"off"` > cascaded off > explicit `"shown"`/`"hidden"` > `default_display`.
- Result ordered as `published_metrics()`.

- [ ] **Step 1: Write failing tests**

```python
def test_defaults_when_no_choices():
    r = resolve_display({}, strict=True)
    assert r["all_cities_walkability"].display == "hidden"
    assert r["pop_walkability_key"].display == "shown"  # use the real Walkability key

def test_project_choice_beats_default():
    assert resolve_display({"all_cities_walkability": "shown"}, strict=True)["all_cities_walkability"].display == "shown"

def test_off_expands_to_every_family_slug():
    s = off_slugs({"<daily living key>": "off"})
    assert {"local_daily_living", "pop_daily_living", "sp_daily_living_score"} <= s

def test_off_cascades_with_reason_even_when_dependent_is_hidden():
    r = resolve_display({"<Dense enough key>": "off", "<walkability key>": "hidden"}, strict=True)
    # pick a real published metric that requires the off one; assert display == "off"
    # and off_reason == ["<Dense enough key>"]

def test_needed_by_lists_dependents():
    assert "<walkability key>" in resolve_display({}, strict=True)["<daily living key>"].needed_by

def test_unknown_key_strict_raises_lenient_drops():
    with pytest.raises(UnresolvableConfigError, match="gone_metric"):
        resolve_display({"gone_metric": "off"}, strict=True)
    assert "gone_metric" not in resolve_display({"gone_metric": "off"}, strict=False)
```

(Fill the `<…>` keys from `published_metrics()` before writing; the dependency pairs must be real registry edges.)

- [ ] **Step 2:** `pytest tests/unit/test_indicator_display.py -v` → FAIL (module missing).
- [ ] **Step 3:** Implement. Cache the registry-derived graph with `functools.cache` (registry is static per process).
- [ ] **Step 4:** Rerun → PASS.
- [ ] **Step 5:** Commit `feat(indicators): resolve a project's shown/hidden/off choices`.

### Task 3: Config — replace `disabled` with `display`

**Files:**
- Modify: `src/ghsci/settings/indicators.py` (delete `disabled`, add `display`, rewrite module docstring paragraph)
- Modify: `src/ghsci/indicators/config.py::disabled_slugs` → `return off_slugs(project_config.indicators.display)` after `resolve_display(..., strict=True)` validation
- Modify: `src/ghsci/settings/yaml_comments.py` (`indicators.display` comment replaces `indicators.disabled`), `src/ghsci/diagnostics.py:92` (match the new message prefix `"indicators.display references"`)
- Modify: `tests/fixtures/project_config_schema_baseline.json` (regenerate the way its own test says)
- Modify tests using `disabled`: `tests/unit/test_resolver_indicator_feasibility.py` (307, 407, 423), `tests/unit/test_diagnostics_factory.py`, `tests/unit/config/test_accessibility_pipeline_config.py`, `tests/unit/assets/test_asset_graph.py`, `tests/e2e/test_admin_and_modes.py`, `tests/e2e/test_indicator_run_endpoint.py` — express each via `display={key: "off"}`
- Modify: built-in example config if it sets `indicators.disabled` (`grep -rn disabled src/ghsci/api/builtin_examples.py src/ghsci/**/examples*`)
- Docs: `docs/architecture/04_CONFIGURATION_MANAGEMENT.md`, `10_INDICATOR_EXECUTION.md`, `11_INDICATOR_CATALOG.md`, `CONFIGURATION_REFERENCE.md`, `METHODOLOGY_DECISIONS.md` — replace every `indicators.disabled` mention
- Test: `tests/unit/test_indicator_display_fingerprints.py` (new)

**Interfaces:**
- Consumes: Task 2 `resolve_display`, `off_slugs`.
- Produces: `IndicatorSettings.display: dict[str, Literal["shown","hidden","off"]] = {}`; `disabled_slugs(project_config) -> set[str]` unchanged signature.

- [ ] **Step 1: Write failing tests**

```python
def test_hiding_a_metric_leaves_every_fingerprint_alone():
    base = make_project_config()
    hidden = base.model_copy(update={"indicators": IndicatorSettings(display={"<walkability key>": "hidden"})})
    assert compute_fingerprints(hidden) == compute_fingerprints(base)

def test_switching_a_metric_off_changes_the_indicator_fingerprint():
    off = ...display={"<walkability key>": "off"}
    assert compute_fingerprints(off).indicators != compute_fingerprints(base).indicators
    assert compute_fingerprints(off).map_layers == compute_fingerprints(base).map_layers

def test_old_disabled_field_is_rejected():
    with pytest.raises(ValidationError):
        IndicatorSettings.model_validate({"disabled": ["x"]})
```

Port `test_disabled_producer_cascades_to_dependent_composite`, `test_disabled_unknown_slug_raises`, `test_disabled_optional_dep_keeps_consumer_schedulable` to the new field (rename `disabled`→`off` in the test names).

- [ ] **Step 2:** Run the new + ported tests → FAIL.
- [ ] **Step 3:** Implement; sweep with `grep -rn "indicators.disabled\|\.disabled\b" src tests docs` until only unrelated hits (auth mode `disabled`, UI `disabled` props) remain.
- [ ] **Step 4:** Run the touched test files → PASS; `make type-check`.
- [ ] **Step 5:** Commit `feat(config)!: indicators.display replaces indicators.disabled`.

### Task 4: `GET /api/v1/projects/{project_id}/metrics`

**Files:**
- Modify: `src/ghsci/api/routes/indicators.py` (or the router that owns `/projects/{id}/indicators`; same `_OWN` dependency, `ProjectConfigRepoDep`, `DbGateDep`, `LocaleDep` as `projects.get_draft` and `catalog.list_metrics`)
- Modify: `src/ghsci/indicators/metrics.py` or a response module next to it: `ProjectMetric(PublishedMetric)` + `ProjectMetricsResponse`
- Modify: `openapi.json` (`make dump-openapi`), `svelte/src/lib/api/schema.d.ts` (`make generate-api`)
- Test: `tests/contract/` or `tests/integration/` API test beside the existing catalog-metrics API test (`grep -rln "catalog/metrics" tests`)

**Interfaces:**
- Consumes: Task 2 `resolve_display(..., strict=False)`; `localized_metrics(published_metrics(), locale)`; `repo.get_draft`.
- Produces:
  ```python
  class ProjectMetric(PublishedMetric):
      display: Literal["shown", "hidden", "off"]
      default_display: Literal["shown", "hidden"]
      needed_by: list[str]
      off_reason: list[str]
  class ProjectMetricsResponse(BaseModel):
      items: list[ProjectMetric]
  ```
  Draft missing or no `indicators.display` → `{}` choices. Unknown project → 404 `not_found` (same as draft route). No ETag needed (draft changes often); `Cache-Control: no-store`.

- [ ] **Step 1: Write failing tests**: defaults (the 21 `HIDDEN_BY_DEFAULT` keys hidden), a draft `{"indicators": {"display": {"<k>": "off"}}}` yields `off` for `<k>` and its dependents with `off_reason`, a draft with an unknown key returns 200 without it, a project with no draft returns defaults, items order equals `/catalog/metrics` order.
- [ ] **Step 2:** Run → FAIL (404 route).
- [ ] **Step 3:** Implement route; regenerate OpenAPI + TS schema.
- [ ] **Step 4:** Run → PASS; also the OpenAPI drift test (`grep -rln openapi.json tests`).
- [ ] **Step 5:** Commit `feat(api): per-project resolved metric list`.

### Task 5: Analysis, Overview and downloads read the project list

**Files:**
- Modify: `svelte/src/lib/api/metrics.ts` — add `projectMetricsQuery(projectId: () => string, enabled?: () => boolean)` (query key includes project id; invalidated on draft save the same way `projectIndicatorsQuery` is, or `staleTime: 0`)
- Modify: `svelte/src/lib/analysis/resultsController.svelte.ts`, `svelte/src/routes/projects/[project_id]/analysis/+page.svelte` (the two `catalogMetricsQuery` uses), `svelte/src/routes/projects/[project_id]/+page.svelte` (Overview)
- Modify: `buildPickableMetrics` (where `PickableMetric` is defined) to carry `display`; drop `off` metrics there
- Modify: `svelte/src/lib/components/analysis/panels/IndicatorList.svelte` — `indicatorGroups(workspace.metrics.filter((m) => m.display === 'shown'))`
- `GroupedDownloads.svelte` keeps `workspace.metrics` (shown + hidden, off already dropped)
- Modify: `svelte/src/lib/components/project/home/citySummary.ts` — `citySections` considers only `display === 'shown'` items; `cityFacts` (`CARD_FACTS`) ignores display and drops only `off` items, so the card keeps population/area while City profile is hidden
- Tests: `analysis-page.svelte.test.ts`, `overview-page.svelte.test.ts`, `indicatorModel.test.ts`, `CitySummary.svelte.test.ts` — mock path `/api/v1/projects/{id}/metrics`

**Interfaces:**
- Consumes: Task 4 `ProjectMetric` via `components['schemas']['ProjectMetric']`.
- Produces: `PickableMetric.display: 'shown' | 'hidden'`.

- [ ] **Step 1: Write failing tests**: Analysis list omits a `hidden` metric; downloads list includes it; an `off` metric appears in neither; Overview omits a hidden region figure from the result boxes; the card still shows `region_population` while it is `hidden` (but not when `off`); Overview with all figures hidden shows its existing empty state.
- [ ] **Step 2:** `cd svelte && npx vitest run <the four files>` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Rerun → PASS; `npm run check`.
- [ ] **Step 5:** Commit `feat(analysis): show only the project's shown indicators`.

### Task 6: Settings → Indicators: Show / Compute per metric

**Files:**
- Create: `svelte/src/lib/components/indicators/MetricDisplayList.svelte` (grouped by topic via `indicatorGroups`/`groupByFamily`'s topic ordering; one row per `ProjectMetric`: label, Show switch, Compute switch)
- Delete: `svelte/src/lib/components/indicators/IndicatorComputeCheckbox.svelte`; remove its use and the `disabled` branch in `IndicatorConfigRow.svelte`
- Modify: `svelte/src/routes/projects/[project_id]/settings/indicators/+page.svelte` (render `MetricDisplayList` above the parameter sections)
- Modify: `svelte/src/lib/stores/project/types.ts` (`IndicatorsCfg = { overrides: …; display: Record<string, 'shown' | 'hidden' | 'off'> }`), `defaults.ts`, every `{ overrides: {}, disabled: [] }` seed
- Modify: `svelte/messages/*.json` (paraglide) — new keys, English + every existing locale file
- Test: `svelte/src/routes/projects/[project_id]/settings/indicators/settings-indicators.svelte.test.ts`

Behaviour:
- Show on/off writes `shown`/`hidden`; Compute off writes `off` and renders Show off + disabled; Compute on restores the default.
- Writing a value equal to `default_display` deletes the key.
- Compute switch on a metric with non-empty `needed_by`: inline warning "{dependents} need(s) this" before/after switching (copy: `"{labels} need this. They will be switched off too."`).
- A metric whose `off_reason` is non-empty: both switches disabled, text `"Off because {labels} is off"`.
- A Compute switch whose value differs from the last run's: hint `"Applies at the next run"` (compare against the snapshot's `indicators.display` if the page already has it; otherwise show the hint whenever the draft differs from the endpoint's last-fetched default — builder's call, keep it simple).

- [ ] **Step 1: Write failing tests**: toggling Show on a default-shown metric writes `display[key] = 'hidden'`; toggling it back deletes the key; Compute off writes `'off'` and disables Show; a `needed_by` metric shows the warning naming the dependent label; an `off_reason` row is disabled with the reason; a draft without `indicators` seeds `{ overrides: {}, display: {} }`.
- [ ] **Step 2:** Run the settings test file → FAIL.
- [ ] **Step 3:** Implement with existing `ui/switch` (or `checkbox`) primitives; the endpoint query refetches after draft autosave so cascades update.
- [ ] **Step 4:** Rerun → PASS; `npm run check && npm run lint`.
- [ ] **Step 5:** Commit `feat(settings): choose which indicators a project shows and computes`.

### Task 7: Final gate

- [ ] `make lint && make type-check && make test-fast` → all pass (note the known pre-existing e2e failure only if it appears, by name).
- [ ] `cd svelte && npm run check && npm run lint && npm test && npm run build` → pass.
- [ ] Manual: `make dev`, open the Las Palmas example → Analysis lists no 25-city metric; Settings → Indicators shows them with Show off; switch one on → it appears in Analysis without a run.
- [ ] Add `CHANGELOG.md` entry (breaking: `indicators.disabled` removed).
- [ ] Commit; open PR only on the owner's word.
