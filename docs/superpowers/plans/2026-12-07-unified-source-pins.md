# Unified Source Pins Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every data source a project reads from outside the app is pinned the same way, by the loader runner, so a rerun reproduces its results until the owner runs "Check for source updates".

**Architecture:** Loaders describe sources (`source_selector`, `resolve_source_with_context(..., pinned=)`) per part; one shared rule (`ghsci.loaders.pins.pinned_sources_for`) decides, for the runner and the prefetch alike, whether a step reads its pins or resolves afresh; the runner writes pins for every provider into a rebuilt `cache_project_sources`. One error (`source_pin_unavailable`), one update action.

**Tech Stack:** Python 3.12, pydantic, SQLite control plane (`control_sqlite` migrations), DuckDB, Svelte 5 + vitest.

**Spec:** `docs/superpowers/specs/2026-12-07-unified-source-pins-design.md`

## Global Constraints

- Branch from `main` **after** #969 (Earth Engine green route) and #972 (budget keeps pinned payloads) are merged; Task 0 checks this.
- An ordinary rerun (`source_update_mode="use_available"`) never reads a newer snapshot than its pin.
- A failed step never moves a pin.
- Pins are written whenever the control plane exists, cache enabled or not.
- Clear downloads keeps `cache_project_sources` and `cache_sources` (owner's ruling).
- Error code `source_pin_unavailable`; exception `SourcePinUnavailable(ValueError)` with `dataset: str`.
- Frontend copy (exact): title "A source this project was prepared from is gone"; message "The {dataset} this project was prepared from is no longer available. Choose Check for source updates in the run button's menu to move to the current one; results will change."
- Python via the project `.venv`, `PYTHONPATH=src:.`; `mypy --strict src/ghsci` and `ruff` clean; stage explicit paths only.
- No value moves for a project whose sources are unchanged upstream.

## Review Focus

1. A project created before deploy, rerun after it: its OSM pin back-fills or fails closed; it never silently moves to a newer extract. → Task 1 back-fill tests, Task 4 test.
2. The owner changes the region or year: the selector changes, the step re-resolves without an update check. → Task 3 test `test_changed_selector_resolves_afresh`.
3. One of three timetables vanishes upstream: only that feed fails; the other two keep their pins. → Task 6 test.
4. A run is stopped or a step fails mid-update-check: no pin moves for that step. → Task 3 test `test_failed_step_keeps_its_pin`.
5. Clear downloads, then an ordinary rerun: satellite and population refetch the same snapshot; OSM falls back to its clip or fails with `source_pin_unavailable`. → Task 9 test.

---

### Task 0: Preconditions

- [ ] **Step 1:** `git fetch origin && git log origin/main --oneline | grep -E "#969|#972"` — Expected: both merge commits present. If not, stop and report.
- [ ] **Step 2:** `git switch -c feat/unified-source-pins origin/main`; cherry-pick the design doc and this plan from `design/unified-source-pins`.

### Task 1: Pin storage (one row per part, no foreign key, the resolved source kept)

**Files:**
- Create: `src/ghsci/migrations/v1/control_sqlite/0013_unified_source_pins.sql`
- Modify: `src/ghsci/storage/interfaces/cache_catalog.py` (`ProjectSourcePin`), `src/ghsci/storage/sqlite/repositories/cache_catalog.py` (pin methods, `forget_payloads_under` untouched here), `src/ghsci/cache/sources.py` (`SourceCatalog.pin_project_source`)
- Test: `tests/unit/test_cache_artifact_service.py`, new `tests/unit/test_source_pins_storage.py`

**Interfaces:**
- Produces: `ProjectSourcePin` gains `source_part: str = ""` and `resolved_json: str | None = None`. Repository: `get_project_source(project_id, loader_role, source_part="") -> ProjectSourcePin | None`, `list_project_sources(project_id, loader_role) -> list[ProjectSourcePin]`, `pin_project_source(pin)` (upsert on `(project_id, loader_role, source_part)`), `drop_project_source(project_id, loader_role, source_part) -> None`.

- [ ] **Step 1: Failing tests** in `test_source_pins_storage.py`:
  - `test_a_pin_needs_no_cache_source_row`: pin with `provider="stac"`, no `cache_sources` row → insert succeeds, read back equal.
  - `test_parts_are_separate_pins`: pins `("p","gtfs","feed-a")` and `("p","gtfs","feed-b")`; `list_project_sources("p","gtfs")` returns both; `drop_project_source` removes one.
  - `test_osm_pin_backfills_when_identity_matches` / `test_osm_pin_is_left_without_json_when_the_row_moved`: build a pre-0013 database (apply migrations ≤ 0012), insert a `cache_sources` row and an OSM pin whose identity equals `tagged_digest("osm_extract", extract_id, kind, value)` of the row (and one that does not); run 0013; assert `resolved_json` is set for the first, `None` for the second.
  - Existing `test_a_pin_names_its_bytes_and_retains_the_payload_holding_them` still passes (view recreated).
- [ ] **Step 2:** Run `pytest tests/unit/test_source_pins_storage.py -v` — Expected: FAIL (no `source_part`).
- [ ] **Step 3: Migration 0013.** Rebuild the table: new table with columns of today + `source_part TEXT NOT NULL DEFAULT ''`, `resolved_json TEXT`, primary key `(project_id, loader_role, source_part)`, `project_id` FK to `projects` ON DELETE CASCADE kept, **no** FK to `cache_sources`; copy rows; drop old; rename; recreate `cache_retained_artifacts` exactly as in 0011. OSM back-fill is done in Python, not SQL: the migration runner's Python hook if one exists (check `ghsci/migrations`), else a one-time back-fill function `backfill_osm_pins(con)` called by the control plane on open after migrating, idempotent (only rows with `resolved_json IS NULL AND provider='osm_extract'`). Back-fill writes `ResolvedSource(...).model_dump_json()` built from the row's `cache_sources` record (source_uri, validator, metadata) only when the recomputed identity equals the pin's.
- [ ] **Step 4:** Update repository methods and `SourceCatalog.pin_project_source(..., source_part="", resolved_json=None)`.
- [ ] **Step 5:** Run `pytest tests/unit/test_source_pins_storage.py tests/unit/test_cache_artifact_service.py -v` — Expected: PASS.
- [ ] **Step 6:** Commit `feat(cache): pins per source part, with the resolved source, for any provider`.

### Task 2: The loader contract and the shared pin rule

**Files:**
- Create: `src/ghsci/loaders/pins.py`
- Modify: `src/ghsci/loaders/types.py` (hook protocols), `src/ghsci/loaders/__init__.py` (export)
- Test: `tests/unit/test_loader_pins.py`

**Interfaces:**
- Produces (in `ghsci.loaders.pins`):
  - `class SourcePinUnavailable(ValueError)`: `error_code = "source_pin_unavailable"`, `__init__(self, dataset: str, detail: str)`, attribute `dataset`.
  - `def pinned_sources_for(*, catalog: SourceCatalog | None, project_id: str, loader_role: str, selectors: Mapping[str, str], mode: SourceUpdateMode) -> dict[str, ResolvedSource]`: for each part, the pin's `ResolvedSource` when `mode == "use_available"`, a pin exists, its `source_key == selectors[part]` and `resolved_json` is set; parts without a usable pin are absent. A pin with matching selector but **no** `resolved_json` raises `SourcePinUnavailable` (fail closed; Review Focus 1).
  - `def step_identity(resolved: Mapping[str, ResolvedSource]) -> str`: `tagged_digest("source_parts_v1", [(part, rs.identity_sha256) for part in sorted(resolved)])`; for a single part `""` it returns that part's `identity_sha256` unchanged (so existing reuse keys do not move).
- Produces (in `types.py`): `SourceSelectorHook.__call__(params) -> dict[str, str]`; `ResolveSourceHook.__call__(params, *, cache_catalog_path, cache_enabled, source_update_mode, pinned: Mapping[str, ResolvedSource]) -> dict[str, ResolvedSource]`.

- [ ] **Step 1: Failing tests:** `test_use_available_returns_matching_pins`, `test_changed_selector_drops_the_part`, `test_check_for_updates_returns_nothing`, `test_pin_without_json_fails_closed` (raises `SourcePinUnavailable`, `error_code == "source_pin_unavailable"`), `test_single_part_identity_is_unchanged`, `test_parts_identity_is_order_independent`.
- [ ] **Step 2:** Run — Expected: FAIL (module missing).
- [ ] **Step 3:** Implement `pins.py` and the protocol changes.
- [ ] **Step 4:** Run — Expected: PASS.
- [ ] **Step 5:** Commit `feat(loaders): one pin rule for every source`.

### Task 3: The runner pins every source

**Files:**
- Modify: `src/ghsci/loaders/runner.py` (`_compose_identity` ~L840, `_pin_source` ~L655, both call sites L426 and L940)
- Test: `tests/unit/test_runner_source_pins.py` (fake external loader with two parts, no network)

**Interfaces:**
- Consumes: Task 2 `pinned_sources_for`, `step_identity`, hooks.
- Produces: `LoaderContext.resolved_sources: dict[str, ResolvedSource]` (replaces `resolved_source`; keep a read-only property `resolved_source` returning part `""` until Task 8 removes its last reader); performance counter `source_pin_moved` (count of parts whose identity differs from the previous pin).

- [ ] **Step 1: Failing tests** with a fake loader counting resolve calls:
  - `test_ordinary_rerun_reads_its_pins` — second run: hook called with `pinned` = first run's sources; `reused_ingestion == 1`; upstream fake changed meanwhile but not read.
  - `test_changed_selector_resolves_afresh` — change the param feeding the selector; hook gets `pinned == {}`.
  - `test_check_for_updates_moves_the_pin` — mode `check_for_updates`, fake upstream changed → pin identity updated, counter `source_pin_moved == 1`.
  - `test_failed_step_keeps_its_pin` — check_for_updates with a failing `derive` → pin unchanged.
  - `test_pins_are_written_with_the_cache_off` — `cache_enabled=False` → pin row exists.
  - `test_a_removed_part_loses_its_pin` — selector drops a part → its row gone after success.
- [ ] **Step 2:** Run — Expected: FAIL.
- [ ] **Step 3:** In `_compose_identity`: if the loader has the hook, `selectors = cls.source_selector(params)`, `pinned = pinned_sources_for(...)`, `resolved = hook(..., pinned=pinned)`, `source_content_sha256 = step_identity(resolved)`. Loaders with only `source_fingerprint` unchanged. In `_pin_source`: drop the `osm_extract` and cache conditions (require only a catalog path); upsert every part with `resolved_json=rs.model_dump_json()` and `content_sha256` (raw asset's for part `""` when present, else `rs.content_sha256`); drop rows for parts not in `selectors`; increment `source_pin_moved`.
- [ ] **Step 4:** Run the new tests plus `pytest tests/unit -k "runner or loader" -n 4` — Expected: PASS.
- [ ] **Step 5:** Commit `feat(loaders): the runner pins every source and reads its pins on a rerun`.

### Task 4: OpenStreetMap reads its pin, not the shared selection

**Files:**
- Modify: `src/ghsci/loaders/builtins/osm.py` (`resolve_source_with_context` L1118, `_resolve_auto_extract_for_policy` ~L860, `prefetch_source` L1054, `NewerOsmExtractAvailable` L124 → removed), `src/ghsci/orchestration/orchestrator.py` (prefetch call ~L1034 passes `pinned`), `src/ghsci/api/workflow_service.py` (`_remote_osm_source_changed` → generic, see Task 8)
- Test: `tests/integration/test_osm_pinned_snapshot.py`, `tests/unit/test_osm_*` as affected

**Interfaces:**
- Consumes: Task 2/3.
- Produces: `OsmLoader.source_selector(params) -> {"": selector}` (today's `osm_extract_selector_v1` digest, or the operator path digest); with `pinned[""]` the loader rebuilds the extract URL/validator from the pin's JSON and never calls the network resolver; the clip fallback stays; when neither extract nor clip is left it raises `SourcePinUnavailable(dataset="OpenStreetMap extract", ...)`.
- Produces: `prefetch_source(params, upstreams, *, ..., pinned: Mapping[str, ResolvedSource])` (same for GTFS and raster grid in Tasks 6–7); the orchestrator computes `pinned` with `pinned_sources_for`.

- [ ] **Step 1: Failing tests:** `test_another_projects_update_does_not_move_this_project` (two projects, same selector; project B runs `check_for_updates` after upstream moved; project A's ordinary rerun reads Monday); rename the existing newer-extract test to expect `SourcePinUnavailable`; `test_prefetch_downloads_the_pinned_extract_not_the_newer_one`.
- [ ] **Step 2:** Run — Expected: FAIL.
- [ ] **Step 3:** Implement. Replace every `NewerOsmExtractAvailable` reference (`grep -rn NewerOsmExtractAvailable src tests svelte`).
- [ ] **Step 4:** Run `pytest tests/integration/test_osm_pinned_snapshot.py tests/unit -k osm -n 4` — Expected: PASS.
- [ ] **Step 5:** Commit `feat(osm): a project reads its own pinned extract`.

### Task 5: Satellite layers pin their scenes

**Files:**
- Modify: `src/ghsci/loaders/builtins/ndvi_year.py`, `src/ghsci/loaders/builtins/hot_season.py`, `src/ghsci/imagery/sentinel2.py`, `src/ghsci/imagery/landsat.py`, `src/ghsci/imagery/green_ee.py` (from #969)
- Test: `tests/unit/test_ndvi_year_loader.py`, `tests/unit/test_hot_season_loader.py` (or the existing hot-season test file), `tests/_support/sentinel2.py`

**Interfaces:**
- Produces: `sentinel2.items_by_id(stac_url, collection, ids: list[str]) -> list[dict]`, `landsat.items_by_id(ids) -> list[dict]` (STAC `ids=` search, order preserved, missing ids absent); `green_ee.images_by_product_id(ids) -> list[str]` (or the #969 equivalent). `source_key` = selector digest of (collection, year/season inputs that are not the date, acquisition bounds, cloud cap, method). `ResolvedSource.metadata` = `{"scene_ids": [...], "season": {"start": ..., "end": ...}}` for hot season; no STAC items. Missing pinned scene → `SourcePinUnavailable(dataset="Sentinel-2 images, year")` (panel names from `svelte/src/lib/workflow/vocabulary.ts`).

- [ ] **Step 1: Failing tests:** `test_rerun_reads_the_pinned_scenes_even_when_a_new_one_appears` (fake STAC adds a scene; ordinary rerun keeps identity); `test_update_check_adds_the_new_scene`; `test_a_withdrawn_scene_is_source_pin_unavailable`; hot season: `test_the_season_window_is_pinned` (freeze "today" one year later; ordinary rerun keeps the old window); `test_metadata_holds_no_stac_items`.
- [ ] **Step 2:** Run — Expected: FAIL.
- [ ] **Step 3:** Implement; `derive` reads items via `items_by_id(resolved[""].metadata["scene_ids"])`.
- [ ] **Step 4:** Run the loader tests and `tests/unit/test_imagery_value_pins.py` — Expected: PASS, value pins unchanged.
- [ ] **Step 5:** Commit `feat(imagery): satellite layers pin their scene lists`.

### Task 6: Timetables pin one part per feed

**Files:**
- Modify: `src/ghsci/loaders/builtins/gtfs.py` (`source_fingerprint` L871 → hooks; `prefetch_source` L731), `src/ghsci/loaders/builtins/_gtfs_fetch.py` (`GtfsFetchSpec.sha256` L100 removed, `_check_sha256`/`GtfsFeedChanged` → `SourcePinUnavailable(dataset="Transit timetable {feed_id}")`, `pinned_for` and the "Use the {year} copy" offer removed), `src/ghsci/api/routes/gtfs.py` (body `sha256` L575 removed), settings schema + `tests/contract/project_config_schema_baseline.json`
- Create: `src/ghsci/migrations/v1/control_sqlite/0014_seed_gtfs_pins.sql` or a Python back-fill alongside Task 1's (seed one pin per feed from each project's **latest snapshot** config `sha256`, `provider` from the feed spec, `identity_sha256 = sha256`)
- Test: `tests/unit/test_gtfs_*`, `tests/unit/test_source_pins_storage.py` (seeding)

**Interfaces:**
- Produces: `GtfsLoader.source_selector(params) -> {feed_id: digest(provider, feed_id, dataset_id or url)}`; resolve returns per feed `ResolvedSource(identity_sha256=file sha256, content_sha256=same, metadata={"replaced_in_place": provider == "url"})`.

- [ ] **Step 1: Failing tests:** `test_each_feed_has_its_own_pin`; `test_one_vanished_feed_fails_alone` (three feeds, one upstream changed and cache cleared → error names that feed, other two pins intact); `test_seed_pins_from_config_sha256`; config schema no longer has `sha256` on a feed.
- [ ] **Step 2:** Run — Expected: FAIL.
- [ ] **Step 3:** Implement; draft configs with `sha256` still validate (field accepted and ignored for one release, `deprecated=True`) so old drafts load.
- [ ] **Step 4:** Run `pytest tests/unit -k gtfs -n 4 && pytest tests/contract -n 4` — Expected: PASS.
- [ ] **Step 5:** Commit `feat(gtfs): each timetable is pinned by the runner`.

### Task 7: Population raster grid

**Files:** Modify `src/ghsci/loaders/builtins/raster_grid.py` (`source_fingerprint` L834, `prefetch_source` L643), `src/ghsci/loaders/builtins/_population_fetch.py`. Test: `tests/unit/test_raster_grid_*`.

**Interfaces:** `RasterGridLoader.source_selector(params) -> {"": digest(dataset_id, aoi)}` (an upload: `{"": digest("upload", content sha256)}`); resolve returns `identity_sha256 = content_sha256 = file sha256` (so `cache_retained_artifacts` keeps it), `metadata={"dataset_id", "url", "replaced_in_place": False}`.

- [ ] **Step 1: Failing tests:** `test_population_is_pinned_by_its_file`; `test_refetched_population_must_match_its_pin` (served bytes differ → `SourcePinUnavailable(dataset="Population")`).
- [ ] **Step 2–4:** Run (FAIL), implement, run (PASS).
- [ ] **Step 5:** Commit `feat(population): the population file is pinned`.

### Task 8: Urban heat inputs, freshness probe, last readers of `resolved_source`

**Files:** Modify `src/ghsci/loaders/builtins/urban_heat.py`, `_grdi.py`, `_age_structure.py`, `src/ghsci/imagery/chelsa.py`, `src/ghsci/imagery/lcz.py`; `src/ghsci/api/workflow_service.py` (`_remote_osm_source_changed` → `_sources_changed`); `src/ghsci/loaders/types.py` (remove `LoaderContext.resolved_source` property). Test: `tests/unit/test_urban_heat_*`, `tests/unit/test_workflow_service*`.

**Interfaces:**
- `UrbanHeatLoader.source_selector(params) -> {"grdi": ..., "chelsa": ..., "lcz": ..., "age_structure": ...}`; each part identity = file SHA-256; GRDI absent on the deployment → part identity `tagged_digest("grdi_absent", year)` (pinned too: adding GRDI later reaches a project only via update check).
- Optional loader hook `source_changed(pin: ProjectSourcePin) -> bool | None`; `_sources_changed(project_id, plane, deployment) -> bool | None` = any `True` → True; all `None` → None. OSM implements it (today's MD5/ETag check); others omit it.

- [ ] **Step 1: Failing tests:** `test_urban_heat_inputs_are_pinned_per_file`; `test_grdi_added_later_waits_for_an_update_check`; `test_freshness_probe_asks_every_loader`.
- [ ] **Step 2–4:** Run (FAIL), implement, run (PASS); `grep -rn "resolved_source\b" src` returns nothing.
- [ ] **Step 5:** Commit `feat(urban-heat): its inputs are pinned; the freshness probe asks every source`.

### Task 9: Clear downloads keeps pins

**Files:** Modify `src/ghsci/storage/sqlite/repositories/cache_catalog.py` (`forget_payloads_under` L553: remove the two `DELETE`s), `src/ghsci/api/maintenance_service.py`, `src/ghsci/api/routes/system.py` (new `GET /api/v1/system/cache/pinned-projects` → `[{project_id, name, datasets: [str]}]` for pins with `resolved_json.metadata.replaced_in_place`). Test: `tests/unit/test_maintenance_service*.py`, `tests/integration/test_osm_pinned_snapshot.py`.

- [ ] **Step 1: Failing tests:** `test_clear_downloads_keeps_pins`; `test_pinned_projects_lists_replaced_in_place_sources_only`; integration `test_after_clear_downloads_osm_reruns_from_its_clip_or_fails_closed` (Review Focus 5).
- [ ] **Step 2–4:** Run (FAIL), implement, run (PASS).
- [ ] **Step 5:** Commit `fix(maintenance): clearing downloads keeps project pins`.

### Task 10: Frontend

**Files:** Modify `svelte/src/lib/api/diagnostics.ts` (one `source_pin_unavailable` entry, remove `osm_newer_extract_available` and `gtfs_feed_changed`; section `null`, label "Check for source updates" opens the run menu action), `svelte/src/lib/components/gtfs/TimetableCard.svelte` (remove `changed`/newer-copy UI), `svelte/src/lib/components/analysis/workflowModel.ts` + `workflow/model.ts` (a succeeded step with counter `source_pin_moved > 0` → `{icon: 'done', text: 'Updated'}` before the Cached rule), the Maintenance "Clear downloads" confirmation (list from the new endpoint: "These projects will need Check for source updates before they can run again: …"), regenerate `svelte/src/lib/api/schema.d.ts`, message catalogues (`svelte/messages/en.json`, `es.json` + review file).

- [ ] **Step 1: Failing tests:** diagnostics test for the exact copy (Global Constraints); `model.test.ts` `'says Updated for a step whose pin moved'`; TimetableCard tests for the removed state deleted; Maintenance dialog test lists the projects.
- [ ] **Step 2–4:** `npx vitest run <files>` (FAIL), implement, run (PASS); `npx svelte-check --threshold error` 0 errors.
- [ ] **Step 5:** Commit `feat(ui): one message and one action for a source that moved`.

### Task 11: Docs and a live check

**Files:** `docs/architecture/CACHING.md` (pins section rewritten), `docs/architecture/specs/loaders/{osm,gtfs,ndvi_year,greenness,urban_heat,raster_grid}.md`, new `docs/adr/0024-source-pins.md` (decision, approaches A/B/C, owner's rulings), `CHANGELOG.md` (one entry: what users see — one update action, timetable button gone, Clear downloads keeps pins, satellite figures may move once on the first run after deploy).

- [ ] **Step 1:** Write docs.
- [ ] **Step 2:** Full suites: `pytest tests/unit tests/contract -n 8`, `pytest tests/integration tests/e2e -n 4`, `npx vitest run`, `mypy --strict src/ghsci`, `ruff check src tests` — Expected: all pass (known flaky browser "Frame was detached" reruns allowed, named in the report).
- [ ] **Step 3:** Live check on a copied Las Palmas project: run, rerun (all steps Cached, no network for satellite search), check for updates (pins move only where upstream changed). Record in the PR body.
- [ ] **Step 4:** Commit docs; open PR (owner's go-ahead required).
