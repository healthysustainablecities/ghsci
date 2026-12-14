# Urban heat slice 6: faster save, small fixes, ADR 0025, method review — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the urban-heat work:
- the shared observation save stops doing work nobody uses;
- the heat credits and two error messages are fixed;
- ADR 0025 records the decisions;
- the method review lists every proposed improvement.

**Architecture:**
- **Save (storage only, no heat code).** Measured 2026-12-12 with a probe of 31,351 cells × 12 keys = 376,212 writes on DuckDB (Turin's urban_heat save, profiled at 15.9 s in slice 3). A rewrite takes 12.6 s:
  - re-reading the saved rows: 3.8 s of SQL (one `IN` list of 376k placeholders), plus 1.7-3.1 s building 376k `ObservationRow`s;
  - retiring the old rows: 2.1 s (384 `UPDATE`s of 1,000 ids);
  - the rest: Python work on the writes.
- **Nobody reads the re-read rows.** In production, `applied["observations"]` is read only by `_upstreams.population_by_cell`, on `raster_grid`'s result, which is columnar.
- **So the write returns ids.** The row apply hands back rows read by id only when asked, through the existing `LazyApplied` (moved to storage, where the apply lives). DuckDB retires in one `UPDATE … FROM` a registered Arrow table and reads by id through a join, as Postgres already does.
- **Fixes reuse what exists:** `heat_citation`, `HEAT_DATASETS`, `HEAT_METHOD_DATASETS` and the run details that `about.py` already reads.
- **Docs** follow ADR 0023's layout and the method review's existing form.

**Tech Stack:** Python 3.12, DuckDB 1.5 (pyarrow registration), psycopg (Postgres), pytest (contract tier on both backends), Markdown.

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` (§7 item 6, §11). The owner chose (2026-12-12):
- speed up the shared row save, not a heat-only columnar path;
- fold the cheap reviewer minors into this slice.

## Global Constraints

- **Legacy source:** `global-indicators` branch `earth-engine` @ `9bdbad12` (`origin/earth-engine` in `/Users/rschifan/Desktop/projects/global-indicators`), file `process/subprocesses/_earth_engine_indicators.py`, cited `legacy:N`. Read it with `git -C /Users/rschifan/Desktop/projects/global-indicators show origin/earth-engine:process/subprocesses/_earth_engine_indicators.py`.
- **The method review decides nothing.** Each point: Legacy (`legacy:N`), Weak point with evidence (*measured* with date and cities / *from legacy's code* / *not measured*), Suggestion with where the change would live.
- **Both routes run legacy's method;** `legacy_open` differs only in data sources (owner, binding).
- **Credentials:** never printed, logged, or put in params, details or pins.
- **Owner's word required:** for an Earth Engine live run (`GHSCI_EE_TESTS=1`), and for any push, PR or merge.
- **Staging:** specific files only. Never stage `docs/architecture/METHODOLOGY_DECISIONS.md`.
- **Gates:** `PATH="$PWD/.venv/bin:$PATH" make lint type-check`; `make test-fast`. Before the final review: `make test-pre-merge`.
- **No compatibility shims:** a moved name is imported from its new home everywhere.

## Review Focus

1. **A rewrite where some values are unchanged and the same cell carries other keys.** Unchanged rows keep their ids. Changed rows are retired by (feature, key) only: a cell's other keys stay current. Pinned by Task 1 Step 1.
2. **A downstream loader reading `applied["observations"]` of a fresh row-path run.** It gets the same rows, in write order, as before; the read happens on first access, once. Pinned by Task 1 Step 1.
3. **Applied rows read after a later step retired them.** The by-id read returns the rows the step wrote (now `is_current = False`), not nothing. Pinned by Task 1 Step 1 (`..._read_by_id_after_retire`).
4. **A report published under one method while Settings name the other.** The heat credit follows the method the run recorded, not the settings. Pinned by Task 2.
5. **An explicit season year whose MODIS span has not ended, on `legacy_ee`.** The user gets a sentence naming the year and the date MODIS must reach, before any Earth Engine call. Pinned by Task 2.

---

### Task 1: The save returns ids; rows are read when asked

**Files:**
- Modify: `src/ghsci/storage/interfaces/observation.py` (`ObservationRepository`)
- Modify: `src/ghsci/storage/duckdb/observation.py` (`bulk_upsert_current_observations`, ~lines 92-238)
- Modify: `src/ghsci_server/storage_postgres/observation.py` (`bulk_upsert_current_observations`, ~lines 107-165)
- Modify: `src/ghsci/storage/curated_batch.py` (`apply_row_batch`; receives `LazyApplied`)
- Modify: `src/ghsci/loaders/result.py` (`LazyApplied` removed from here), `src/ghsci/loaders/runner.py:56` (import from storage)
- Modify: both backends' `apply_curated_write_batch` return annotation (`src/ghsci/storage/duckdb/backend.py`, `src/ghsci_server/storage_postgres/project_backend.py`) → `Mapping[str, list[Any]]`
- Modify: the two callers that drop the returned rows call `write_current_observations` instead (`src/ghsci/indicators/builtins/walkability_benchmark.py:295`, `src/ghsci/testing/synthetic.py:303`)
- Modify: `CHANGELOG.md` (one line under Unreleased, with Step 5's measured times)
- Test: `tests/contract/test_feature_observation_contract.py`, `tests/contract/test_row_batch_dependents_contract.py`

**Interfaces:**
- Produces, on `ObservationRepository` (both backends):
  - `write_current_observations(observations: Iterable[ObservationWrite]) -> list[str]` — the body of today's upsert without the re-read; ids in write order, kept rows under their stored id.
  - `list_observations_by_ids(ids: Sequence[str]) -> list[ObservationRow]` — rows in the order of `ids`, current or not.
  - `bulk_upsert_current_observations(observations) -> list[ObservationRow]` keeps its contract; each backend implements it as `return self.list_observations_by_ids(self.write_current_observations(observations))`.
- Produces: `ghsci.storage.curated_batch.LazyApplied` (moved unchanged from `ghsci.loaders.result`).
- `apply_row_batch(backend, batch) -> LazyApplied`: `"features"` and `"relationships"` are as today; `"observations"` is `lambda: backend.observation.list_observations_by_ids(ids)`.

- [ ] **Step 1: Pin behaviour and the lazy read.** In the contract files, both backends through each file's own fixture: `project_backend` with `_seed`, `_feature_write`, `_obs_write` in the feature/observation file; `backend` with `_feature` and `ObservationWrite` built as `test_a_row_batch_retires_the_dependents_of_what_it_retired` builds them in the row-batch file.
  - `test_bulk_upsert_retires_by_feature_and_key_across_many_rows` (feature/observation contract):
    - insert 1,500 features; write keys `"a"` and `"b"` on all of them (3,000 writes);
    - rewrite `"a"` with 700 changed values and 800 unchanged;
    - assert `list_current_observations(attribute_key="a", feature_type_slug="grid_cell")` (no limit by default) has 1,500 rows; the 800 unchanged keep their earlier ids; the 700 changed have new ids and the new values;
    - assert `"b"` keeps its 1,500 current rows and ids;
    - assert the returned list has 1,500 rows in write order.
  - `test_observations_read_by_id_after_retire` (feature/observation contract): write a key, keep the ids of `write_current_observations`, rewrite every value. `list_observations_by_ids(old_ids)` returns the old rows in id order, each `is_current is False`.
  - `test_applied_observations_are_read_when_asked` (row-batch contract): `apply_curated_write_batch` of a row batch with 3 features × 2 keys.
    - Wrap `backend.observation.list_observations_by_ids` in a counting spy (`monkeypatch.setattr` on the instance) before the apply. Count 0 right after the apply.
    - `applied["observations"]` has 6 rows whose `(feature_id, attribute_key, value_numeric)` follow the batch's observation writes in order (feature ids through `applied["features"]`), each `is_current`; count 1.
    - A second access: still 1.
- [ ] **Step 2: Run.** Run: `pytest tests/contract/test_feature_observation_contract.py tests/contract/test_row_batch_dependents_contract.py -k "across_many_rows or read_by_id_after_retire or read_when_asked" -v`. Expected: `across_many_rows` PASS (it pins today's behaviour). The other two FAIL: `AttributeError: ... has no attribute 'write_current_observations'` / `'list_observations_by_ids'`.
- [ ] **Step 3: Measure before.** Copy the probe `/private/tmp/claude-501/s/220060003948/scratchpad/probe/save_probe.py` into the plan's workspace. It times the first write, a full rewrite and an identical rewrite of 376,212 values on DuckDB. Run it with `.venv/bin/python` from the worktree root and put the three times in the ledger. Reference on 2026-12-12: 11.3 s / 12.6-15.6 s / 7.3 s.
- [ ] **Step 4: Implement.**
  - Interface: add the two methods with docstrings.
  - DuckDB:
    - `write_current_observations` is today's body up to the lineage insert and `bump_generations`.
    - The per-key `retire_current_by_ids` loop becomes one registration of the distinct `(feature_id, attribute_key)` pairs of the changed writes, then `UPDATE curated.observation SET valid_to = ?, is_current = FALSE FROM <rel> t WHERE curated.observation.is_current AND curated.observation.feature_id = t.feature_id AND curated.observation.attribute_key = t.attribute_key`, unregistering in `finally` (as `bulk_insert_arrow` does).
    - It returns `ids`.
    - `list_observations_by_ids` registers the ids as a one-column table, joins `curated.observation o` to it (with `_LINEAGE_JOIN`), and returns rows in input order.
  - Postgres: the same split. Today's `SELECT ... WHERE o.id = ANY(%s)` becomes `list_observations_by_ids`.
  - Move `LazyApplied` into `curated_batch.py`. `apply_row_batch` returns it. Update the runner's import and `result.py`'s import and `__all__`.
  - `walkability_benchmark.py` and `synthetic.py` ignore the returned rows: they call `write_current_observations`.
- [ ] **Step 5: Verify.**
  - Run Step 2's command. Expected: 3 PASS on both backends.
  - Run `make test-fast`. Expected: exit 0.
  - Rerun the probe and ledger the after-times. Expected: a full rewrite at most half of Step 3's. If not, run `cProfile` on the probe, ledger the top five functions, and stop optimising: the owner decides.
- [ ] **Step 6: CHANGELOG.** One line under Unreleased: a step's values are saved faster (a full rewrite of Turin's heat values, before → after, from Step 5's ledger), no figure changes.
- [ ] **Step 7: Commit.** Message: `perf(storage): the observation save returns ids; applied rows are read when asked`.

### Task 2: Heat credits from the shared tables and the run's method; clear errors for a future year and a missing store

**Files:**
- Modify: `src/ghsci/orchestration/resolver/apply_provisioning.py` (the `heat_season` source row, ~line 625)
- Modify: `src/ghsci/reports/about.py` (split the run-details lookup out of `_imagery`, ~line 78)
- Modify: `src/ghsci/reports/build.py` (`_HEAT_CITATION` ~line 108, `build_context` ~line 145, caption ~line 267)
- Modify: `src/ghsci/reports/phase.py` (~line 296, pass the method)
- Modify: `src/ghsci/loaders/builtins/heat_season.py` (`_source`, ~line 233)
- Modify: `src/ghsci/loaders/builtins/_urban_heat_legacy.py` (water-store error, ~line 193)
- Modify: `CHANGELOG.md` (the Unreleased urban-heat entry: the two messages)
- Test: `tests/contract/test_source_citation_refresh_contract.py`, `tests/unit/test_report_build.py`, `tests/unit/test_report_phase.py`, `tests/unit/test_heat_season_loader.py`, `tests/unit/test_urban_heat_source_pins.py`

**Interfaces:**
- Consumes: `heat_citation(method: str) -> dict[str, Any]`, `HEAT_DATASETS`, `HEAT_METHOD_DATASETS` (MODIS is each tuple's first key).
- Produces:
  - `about.heat_run_method(project_backend: Any, data_generation: str) -> str | None`: `details_json["method"]` of the `urban_heat` run behind `data_generation`, read through the same `run_of` lookup `_imagery` uses (one helper serves both).
  - `build.imagery_credits(maps: Collection[str], heat_method: str | None) -> list[str]`: the caption's citations, green's then heat's (the list `build_context` builds inline today at ~line 267).
  - `build_context(..., heat_method: str | None = None)`, passing it to `imagery_credits`.

- [ ] **Step 1: Failing tests.**
  - `test_the_season_row_credits_modis_from_the_dataset_table` (contract, parametrized over both methods): after provisioning, the `heat_season` row's citation `title`, `attribution` and `license` equal `HEAT_DATASETS[HEAT_METHOD_DATASETS[method][0]]`'s `title`, `attribution` and `licence`.
  - `test_the_report_credits_heat_by_the_run_s_method` (`tests/unit/test_report_build.py`, parametrized over both methods): `imagery_credits({"land_surface_temperature"}, m)` has one entry; it contains `heat_citation(m)["attribution"]` and "Urban Climate 2025". Under `legacy_ee` it lacks "GRDI v1"; under `legacy_open` it lacks "GUHVI assets". `imagery_credits(set(), m) == []`.
  - `test_the_report_phase_passes_the_run_s_heat_method` (`tests/unit/test_report_phase.py`, with the `build_context` spy at ~line 683 recording `kwargs.get("heat_method")`): with `about.run_of` monkeypatched to return an `urban_heat` run whose `details_json` is `{"method": "legacy_open"}` (pattern: `tests/unit/test_report_view.py:841-867`), the spy sees `"legacy_open"`.
  - `test_a_season_year_whose_modis_has_not_ended_is_refused_by_name` (`test_heat_season_loader.py`, parametrized over both methods): `_source(_resolved(method, year=2027), today=date(2026, 12, 12))` with `HeatSeasonLoader._monthly` monkeypatched to raise `AssertionError`. Expect `ValueError` whose message contains `"2027"` and `"2026-12-31"`.
  - `test_without_the_download_store_the_error_says_how_to_fix` (`test_urban_heat_source_pins.py`, new; the case is untested today). Do NOT use the file's `setup` fixture: it replaces `water_source` with a fake. `_urban_heat_legacy.water_source(UrbanHeatLoaderParams.model_validate(_params(tmp_path, {})), None, cache_catalog_path=None, cache_enabled=False, force=False)` (`UrbanHeatLoaderParams` from `ghsci.loaders.builtins.urban_heat`) raises `ValueError` containing `"GHSCI_CACHE__ENABLED"`. `cache.dir` defaults from `data_dir`, so the cache turned off is the real way to get here.
- [ ] **Step 2: Run.** Run: `pytest tests/contract/test_source_citation_refresh_contract.py tests/unit/test_report_build.py tests/unit/test_report_phase.py tests/unit/test_heat_season_loader.py tests/unit/test_urban_heat_source_pins.py -k "dataset_table or run_s_method or run_s_heat_method or modis_has_not_ended or how_to_fix" -v`. Expected: FAIL. The title is "MODIS MOD11A1 v6.1"; `imagery_credits` does not exist (ImportError); the spy sees `None`; the `AssertionError` comes from `_monthly`; the water message lacks `GHSCI_CACHE__ENABLED`.
- [ ] **Step 3: Implement.**
  - **Season row:** the citation is `{"title": d.title, "attribution": d.attribution, "license": d.licence, "citations": []}` with `d = HEAT_DATASETS[HEAT_METHOD_DATASETS[project_config.urban_heat.method][0]]`, the shape the layer rows use.
  - **Report caption:**
    - `_HEAT_CITATION` keeps only the paper reference.
    - The caption is the paper reference + `"; "` + `heat_citation(heat_method)["attribution"]` when `heat_method` is set. `heat_citation` is imported inside the function from `ghsci.orchestration.resolver.apply_provisioning`, to avoid a module-level import of the resolver package.
    - `phase.py` passes `heat_method=heat_run_method(self._project_backend, self._generation)`.
  - **Future year:** in `_source`, after the pin check, raise when `p.year is not None and today < date(p.year, 1, 1)`, with: `f"legacy's hot season of {p.year} is ranked on MODIS through {p.year - 1}-12-31, which has not ended by {today.isoformat()}"`.
  - **Missing store:** the water error ends `"; turn the deployment's download store on (cache.enabled, GHSCI_CACHE__ENABLED)"`.
  - **CHANGELOG:** in the Unreleased urban-heat entry, one sentence: a season year whose five MODIS years have not ended, and `legacy_open` with the download store off, now stop with a message naming why.
- [ ] **Step 4: Verify.** Run Step 2's command. Expected: all PASS. Then `make lint type-check test-fast`. Expected: exit 0 (lint covers the import contracts).
- [ ] **Step 5: Commit.** Message: `fix(heat): credits from the shared tables and the run's method; name why a future year or a missing store stops heat`.

### Task 3: ADR 0025 and the ADRs it changes

**Files:**
- Create: `docs/adr/0025-urban-heat-legacy-methods.md`
- Modify: `docs/adr/0019-green-space-and-urban-heat-from-open-imagery.md`, `docs/adr/0022-raster-layers-are-loaders.md`, `docs/adr/0024-source-pins.md`, `docs/DEPLOY.md`

- [ ] **Step 1: Write ADR 0025** in ADR 0023's layout: bullets Status, Deciders, Supersedes in part, Related; then `## Context` (with its table of approaches), `## Decision` (numbered bold decisions), `## Rejected`, `## Consequences`.
  - **Title:** "25. Urban heat runs legacy's method, on Earth Engine or on open data; the hot season is a loader".
  - **Status:** "Accepted — 2026-12-12".
  - **Related** (relative links from `docs/adr/`): the spec, `../architecture/METHOD_REVIEW_URBAN_HEAT.md`, `../architecture/specs/loaders/{heat_season,landsat_hot_season,s2_hot_season,urban_heat}.md`, `../superpowers/reports/2026-12-10-urban-heat-slice-4-evidence.md`.

  Decisions:
  1. **Two methods, both legacy's.**
     - `legacy_ee` (default): Earth Engine with legacy's own assets (MODIS, Landsat 8, Sentinel-2, LCZ, WorldPop GP 100 m, GUHVI's SHDI/IMR/coastlines).
     - `legacy_open`: the same formulas on open copies — MODIS and Landsat 8 through Microsoft Planetary Computer, Landsat top-of-atmosphere through USGS M2M, Sentinel-2 through Earth Search, LCZ v3 from Zenodo, WorldPop R2025A, GRDI v1, OSM water polygons.
     - The reviewed method and CHELSA are removed.
  2. **The hot season is a loader (`heat_season`).** It reverses ADR 0022 decision 4. Only a loader is an upstream with its own pin, so the window is decided once and the two composites and the index read it.
  3. **The window's pin moves from the composites to `heat_season`.** It amends ADR 0024 decision 4. The composites pin their scenes under the window they are given.
  4. **Layers stay separate from the index** (ADR 0022). `landsat_hot_season` and `s2_hot_season` hold legacy's two grids; `urban_heat` computes the index.
  5. **Legacy's `POPD` is replaced by the project's population layer**, read at the cell as legacy reads `POPD` (owner, 2026-12-11).
  6. **Checks against legacy are method checks:** about 1e-4 per cell on the same data. Different data is not a failure (owner's rule).
  7. **One reset after deploy;** the removed settings and maps as in the CHANGELOG's Unreleased heat entry.

  Consequences:
  - Proven: the evidence report's "Earth Engine tests" and "Seven cities" sections; the slice-5 live run (`legacy_open`, lp and tll: 6 passed).
  - Save: Task 1's before/after probe times.
  - Known limits:
    - an Earth Engine id does not change when the data is reprocessed, so a pin cannot see it;
    - the catalogue lags a season's end by a few days;
    - "not checked against legacy" shows only in `details_json`.
  - The catalogue lag cites method-review point 20 and the details-only flag point 21, as plain text ("METHOD_REVIEW_URBAN_HEAT.md, point 20"); the numbers are fixed by Task 4.

  Rejected: the reviewed method (removed); the season as a function (ADR 0022 decision 4); a CHELSA climatology season.
- [ ] **Step 2: Mark the amended ADRs** (status-line additions and a one-line pointer under each amended decision; the original text is not rewritten):
  - 0019 "Superseded in part" gains: "for urban heat, by ADR 0025 (decision 1 and the same two rejections)", replacing "Urban heat is unchanged".
  - 0022: status line "Amended by ADR 0025 (2026-12-12): decision 4"; under decision 4, "Reversed by ADR 0025: the season is the `heat_season` loader."
  - 0024: status line "Amended by ADR 0025 (2026-12-12): decision 4"; under decision 4, "Amended by ADR 0025: the season window's pin is `heat_season`'s; CHELSA is removed."
  - `DEPLOY.md`: link ADR 0025 in the Earth Engine paragraph that covers heat (~line 174); after the GRDI paragraph (~line 799), one sentence: `legacy_open` keeps the OpenStreetMap water polygons (864 MB) in the download store, so it needs the cache on (`GHSCI_CACHE__ENABLED`, the default).
- [ ] **Step 3: Verify links.** Run this from the worktree root. Expected: no output.

  ```bash
  .venv/bin/python - <<'EOF'
  import re, pathlib
  for f in ["docs/adr/0025-urban-heat-legacy-methods.md", "docs/adr/0019-green-space-and-urban-heat-from-open-imagery.md", "docs/adr/0022-raster-layers-are-loaders.md", "docs/adr/0024-source-pins.md", "docs/DEPLOY.md"]:
      p = pathlib.Path(f)
      for t in re.findall(r"\]\(([^)#\s]+)", p.read_text()):
          if not t.startswith("http") and not (p.parent / t).exists():
              print(f, t)
  EOF
  ```

  Then run `make test-fast` (it includes `tests/unit/test_docs_parity.py`). Expected: exit 0.
- [ ] **Step 4: Commit.** Message: `docs(adr): 0025 urban heat on legacy's method; the season is a loader`.

### Task 4: Complete the method review

**Files:**
- Modify: `docs/architecture/METHOD_REVIEW_URBAN_HEAT.md`

- [ ] **Step 1: Write out the starting list,** in the form of points 1-5, each reading legacy's lines at `9bdbad12` and giving the evidence marking. Numbers stay contiguous: point 6 ("Starting list from the design") is replaced by the list's first item, point 7 stays, the rest follow it.
  - 6: MODIS five-year season vs a climatology (CHELSA);
  - 8: partial seasons;
  - 9: Landsat 8 only vs 8 and 9;
  - 10: albedo on top-of-atmosphere with a constant ten times the published one;
  - 11: QA60 empty 2022-01-25 to 2024-02-27 vs SCL;
  - 12: quality bands sampled at a block's top-left;
  - 13: water not masked in LST;
  - 14: NDVI and NDBI from band means vs per scene;
  - 15: two grids and 1 km vs finer own-pixel inputs (issue #976 of this repository);
  - 16: land share from coastlines vs imagery;
  - 17: SHDI and IMR vs GRDI;
  - 18: WorldPop mosaic with no year vs R2025A;
  - 19: a shared monthly NDVI layer for green and heat (`METHOD_REVIEW_SATELLITE_LAYERS.md` §1, §5).

  Then the points the work found:
  - 20: the catalogue lags a season's end by a few days, so a season that ended days ago is refused;
  - 21: "not checked against legacy" is only in `details_json` (suggest: show it on the Data page and in the report);
  - 22: population density on a raster in a projected CRS that is not equal-area uses the CRS's pixel area (off by 1/cos² latitude on EPSG:3857; suggest the geodesic pixel area for any CRS, `heat_inputs` density).

  Point 4 already covers `POPD`; point 5 covers min-max vs robust scoring.
- [ ] **Step 2: Update the Summary table:**
  - rewrite row 6 and add rows 8-22 (weak point, suggestion, effort: low / method decision / per item);
  - the date line reads "started 2026-12-11, kept up to date to 2026-12-12";
  - the intro's last paragraph names ADR 0025.
- [ ] **Step 3: Verify.**
  - Run `grep -c "^## " docs/architecture/METHOD_REVIEW_URBAN_HEAT.md`. Expected: `23` (Summary + points 1-22).
  - Run Task 3's link check with this file in the list. Expected: no output.
  - Open every `legacy:N` the file cites against `9bdbad12` and ledger "legacy lines checked: N cites".
- [ ] **Step 4: Commit.** Message: `docs(heat): method review lists every proposed change`.

### Task 5: Slice gate

- [ ] **Step 1:**
  - Run `make test-pre-merge`. Expected: exit 0.
  - Run `pytest tests/e2e -q`. Expected: no failure beyond the known `test_indicator_listing_reflects_computed_status`.
- [ ] **Step 2:** Adversarial review of `git diff 4219bd23..HEAD` by a fresh reviewer on the most capable model, given this plan's Review Focus and the ledger's `Ruling:` lines.
  - Fix every critical and important finding test-first.
  - Repeat until no critical finding remains.
  - Minors go to the ledger.
- [ ] **Step 3:** Report to the owner: goal → built / not built → recommendation; numbers after. Ask for the word to open the one PR covering slices 1-6.
