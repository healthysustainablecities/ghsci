# Urban heat slice 4: checks by method — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **Revised 2026-12-11** (owner): routes are checked by method, not by pass values; `legacy_open` must run legacy's formulas on its own sources; population density read legacy's way (option A); one shared Earth Engine read for every input. Tasks 1-2 were built before the revision; Task 2's pass-value parts are removed in Task 5.

**Goal:** Prove both routes compute legacy's way: fix the two input steps that don't (ages, population density) through one shared Earth Engine read, check the index arithmetic on legacy's own inputs, and measure the Turin budget.

**Architecture:** `ee_emulation.raster_at` is the one way any raster reaches legacy's cells (pyramid level + block mean, as Landsat and Sentinel-2 already use). Ages and population density become legacy's recipes on top of it, shared by both routes. A method test feeds legacy's per-cell normalised inputs through our sub-index arithmetic. The seven `legacy_open` cities are reported, not gated.

**Tech Stack:** Python 3.12, rasterio, numpy, pytest; `ghsci.imagery.ee_emulation`, `ghsci.testing.legacy_runs`.

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` (§1, §4 Ages and Population rows, §6.8, §6.9 "Method checks", §7 item 4). Method review: `docs/architecture/METHOD_REVIEW_URBAN_HEAT.md`.

## Global Constraints

- `legacy_open` = legacy's formulas, only the sources differ; a step computing differently is a bug, a wished change goes to `METHOD_REVIEW_URBAN_HEAT.md` (owner, 2026-12-11).
- No pass values on figures from other sources (spec §6.9).
- Parity = `|ours − legacy| ≤ 1e-4 · max(1, |legacy|)`, every cell of legacy's grid; one side empty is a mismatch.
- Every raster reaches legacy's cells through `ee_emulation.raster_at` / `file_at` only (reuse; no per-input sampling).
- Ages (`legacy:1503-1650`): popv = Σ(0,1,65..80+ bands) / total × 100; cdr = (Σ children / total) / (Σ working / total) × 100; each band read at its pyramid level first, then the formula; NaN where total ≤ 0; a result of exactly 0 masked.
- Population density (`legacy:1491`): the project's `raster_grid` raster (`upstreams["raster_grid"].params["source_path"]`) read at the cell, divided by its native pixel area in km² (geodesic for a geographic raster).
- Budget, Turin, empty caches: `legacy_open` ≤ 900 s, rerun ≤ 60 s; `legacy_ee` ≤ 240 s (raised by the owner 2026-12-12 from 600 s and 120 s), rerun ≤ 60 s.
- Earth Engine only on the owner's word (`GHSCI_EE_TESTS=1`); network tests `GHSCI_NET_TESTS=1`.
- Credentials through the environment only. One PR after all slices; adversarial review until no critical finding.

## Review Focus

1. A cell where the total population is 0 but an age band is not (raster mismatch): rates are NaN, not inf. → Task 4 `test_no_total_no_rate`.
2. A rate of exactly 0 (people, nobody vulnerable): masked, as legacy does. → Task 4 `test_a_zero_rate_is_masked`.
3. A population raster in degrees (WorldPop) vs metres (GHS-POP Mollweide): density per km² right for both. → Task 4 `test_density_per_km2_in_degrees_and_metres`.
4. A raster finer than the cell (100 m into 1 km): read at the pyramid level, a block mean, not one pixel. → Task 3 `test_a_finer_raster_is_read_as_its_block_mean`.
5. A raster_grid run with no `source_path` (an upload staged elsewhere, or a reused run): heat fails naming the population layer, never reads another file. → Task 4 `test_without_the_grids_raster_heat_says_so`.

---

### Task 1: Fixes the checks depend on

**Files:**
- Modify: `src/ghsci/imagery/usgs.py:73-83` (`Session._post`), `src/ghsci/imagery/legacy_heat_index.py` (`index` ranges), `src/ghsci/loaders/builtins/_urban_heat_legacy.py` (ranges filter; `unmeasured` call), `src/ghsci/imagery/legacy_grid.py` (`unmeasured`)
- Test: `tests/unit/test_imagery_usgs.py`, `tests/unit/test_imagery_legacy_heat_index.py`, `tests/unit/test_imagery_legacy_heat.py`, `tests/unit/test_urban_heat_legacy.py`

**Interfaces:**
- Produces: `index(..., ranges: Mapping[str, Range | None] | None)` — a key mapped to `None` means "unscored"; an absent key means "range from the lattice". `unmeasured(region, area_km2, year, buffer_m) -> str | None` lists every case that applies, joined by "; ", in today's order.

- [ ] **Step 1: Failing tests**
  - `test_a_reply_that_is_not_json_is_retried`: an `httpx.MockTransport` answering 503 with an HTML body twice, then `{"data": "key"}`; `Session(..., client=...)._api(...)` succeeds after 3 posts (patch the retry sleep to a no-op). A body that is never JSON raises `ValueError` whose text contains `"USGS"` and `"503"`.
  - `test_a_degenerate_given_range_leaves_the_input_unscored`: `_index(_all(), ranges={"lst": None})` → `found.scores` has no finite `lst` value; `found.ranges["lst"] is None`.
  - `test_legacy_keeps_a_degenerate_earth_engine_range` (`test_urban_heat_legacy.py`): `stub_inputs` with `ranges={"shdi": None}` → `details_json["ranges"]["shdi"] is None`.
  - `test_every_out_of_range_reason_is_named`: `unmeasured(box(24.5, 59.4, 24.6, 59.45), 10.0, 2025, 800.0)` contains `"1,600 m"`, `"25 km²"` and `"59.6"`.
  - `test_the_seasons_year_is_judged` (`test_urban_heat_legacy.py`): params with `year=2025` and a `heat_season` window `["2024-05-01","2024-09-01"]` → `not_checked_against_legacy` contains `"before 2025"`.
- [ ] **Step 2:** Run → each FAIL for its own reason.
- [ ] **Step 3:** Implement. `_post`: retry on `(httpx.TransportError, _NotJson)` where `_NotJson(ValueError)` is raised when `response.json()` fails, its message `"USGS answered {status} without JSON"`. `index`: `None` in `ranges` → unscored. `_urban_heat_legacy`: pass `inputs.ranges` through unfiltered; call `unmeasured(..., int(p.window[0][:4]), p.buffer_m)`. `unmeasured`: collect cases.
- [ ] **Step 4:** Tests PASS; `make lint type-check`.
- [ ] **Step 5:** Commit `fix(heat): what the checks rely on — USGS retries, kept ranges, every reason`.

### Task 2: One parity rule, one pass-value judge, gates per route

**Files:**
- Modify: `src/ghsci/imagery/legacy_reference.py`, `tests/integration/test_heat_layers_live.py`
- Create: `tests/fixtures/legacy_ee/heat_pass_values.json` (empty `{}` until the owner fills it, Task 4)
- Test: `tests/unit/test_legacy_reference.py`

**Interfaces:**
- Produces:
  - `parity(city: str, ours: pd.DataFrame, key: str) -> dict[str, Any]` — `ours` has columns `key` (cell key) and `key`'s values; returns `{"n", "off", "max_abs", "only_ours", "only_legacy"}` on legacy's grid (keys of `guhvi_guhvi`), legacy's value from `TABLES[key]` or `guhvi_<key>.equal_weighted_average` for a sub-index; the rule in Global Constraints.
  - `pass_values(route: Literal["legacy_open","legacy_ee"]) -> dict[str, dict[str, float]]` — reads `heat_pass_values.json`: `{route: {output: {"ccc_min"?, "bias_max"?, "kw_min"?}}}`; `{}` when the route is absent.
  - `judge(outcomes: dict[str, Any], values: dict[str, dict[str, float]]) -> list[str]` — one line per failed measure, `"<output>: ccc 0.91 < 0.95"`; point estimates (`outcome["ccc"][0]`, `abs(outcome["bias"][0])`, `outcome["kw"][0]`); an output with `decision == "n/a"` fails every value set for it.
- Live tests (in `test_heat_layers_live.py`):
  - `test_layers_match_legacy` and `test_index_matches_legacy` use `parity` and run for `legacy_ee` only (open cases removed).
  - `test_index_meets_pass_values[city-method]`: `judge(index_outcomes(...), pass_values(method)) == []`; skips with "no pass values for <method> in heat_pass_values.json" when `pass_values(method) == {}`; prints the judged outputs.
  - `test_index_under_the_protocol` stays (records).

- [ ] **Step 1: Failing unit tests** (`test_legacy_reference.py`, on `lp`'s real gpkg):
  - `test_parity_of_legacys_own_values_is_exact`: `ours` = legacy's `guhvi_lst.lst` renamed → `off == 0`, `only_ours == only_legacy == 0`.
  - `test_parity_counts_a_cell_only_we_have`: in `lp`, `guhvi_popv` has 54 rows against `guhvi_guhvi`'s 58. `ours` = legacy's `percent_popv` as `popv`, plus 50.0 on one of the 4 keys legacy lacks → `off == 1`, `only_ours == 1`; with NaN on that key instead → `off == 0`.
  - `test_parity_relative_above_one`: legacy values × (1 + 0.5e-4) → `off == 0`; × (1 + 2e-4) → `off == n` for values above 1.
  - `test_unset_outputs_are_not_judged`: `judge({"guhvi": bad, "hei": bad}, {"guhvi": {"ccc_min": 0.9}})` has one line, starting `"guhvi:"`.
  - `test_an_output_with_nothing_to_compare_fails_its_value`: `judge({"aci": {"n": 0, "decision": "n/a"}}, {"aci": {"ccc_min": 0.9}})` has one line.
  - `test_without_values_the_gate_skips`: with `GHSCI_LEGACY_REFERENCE_DIR` at a tmp dir holding `heat_pass_values.json` = `{}`, `pass_values("legacy_open") == {}`.
- [ ] **Step 2:** Run → FAIL (`parity`, `pass_values`, `judge` missing).
- [ ] **Step 3:** Implement the three functions; replace the live file's `_close` with `parity`; restrict the two 1e-4 tests to `legacy_ee`; add `test_index_meets_pass_values`. The values file sits beside `MANIFEST.json` (`reference_dir()`).
- [ ] **Step 4:** Unit PASS; live file collects (`--collect-only`); gates.
- [ ] **Step 5:** Commit `feat(heat): one parity rule and the owner's pass values gate`.

### Task 3: One shared read of a raster at legacy's cells

**Files:**
- Modify: `src/ghsci/imagery/ee_emulation.py` (add `raster_at`, `file_at`), `src/ghsci/imagery/legacy_heat_inputs.py` (`nearest` → `file_at`; delete `nearest`)
- Test: `tests/unit/test_ee_emulation.py` (or the file holding `block_reduce` tests)

**Interfaces:**
- `raster_at(read: Callable[[Window], NDArray], transform: Affine, crs: str, size: int, grids: dict[str, Points], *, how: Literal["mean","sample"] = "mean", valid: Callable[[NDArray], NDArray[bool]]) -> dict[str, Layer]` — `pyramid_factor(abs(transform.a), size, crs, points)` then `block_reduce(read, (transform.c, transform.f), abs(transform.a), crs, factor, points, how=how, valid=valid)` per grid.
- `file_at(path: Path | str, grids, *, band: int = 1, how="mean") -> dict[str, Layer]` — opens the file; valid = finite and not the file's nodata; reads windows (zeros past the edges, invalid there).

- [ ] Step 1: failing tests — `test_a_raster_as_fine_as_the_cell_is_read_at_its_pixel` (factor 1 equals the old `nearest` on a fixed 1 km raster); `test_a_finer_raster_is_read_as_its_block_mean` (100 m raster, 1 km points: the mean of the valid 100 m pixels of the level's block, a nodata pixel left out); `test_deprivation_reads_through_the_shared_read` (unchanged values on the existing deprivation fixture).
- [ ] Step 2: RED. Step 3: implement; `deprivation` calls `file_at`; delete `nearest`. Step 4: GREEN, gates. Step 5: commit `refactor(heat): one Earth Engine read for every raster at legacy's cells`.

### Task 4: Ages and population density on legacy's recipe

**Files:**
- Modify: `src/ghsci/loaders/builtins/_age_structure.py` (the release's total population file: `https://data.worldpop.org/GIS/Population/Global_2015_2030/R2025A/{year}/{ISO3}/v1/1km_ua/constrained/{iso3}_pop_{year}_CN_1km_R2025A_UA_v1.tif`, one more file per country in the same slot; `age_groups` returns 5 bands, total last), `src/ghsci/loaders/builtins/_heat_population.py` (`legacy_ages(bands, profile, grids)`, `legacy_density(path, grids)`), `src/ghsci/imagery/heat_inputs.py` (open route calls `legacy_ages`), `src/ghsci/loaders/builtins/_urban_heat_legacy.py` (popd via `legacy_density` from `upstreams["raster_grid"].params["source_path"]`; key the run on `source_content_sha256`), reviewed path keeps `age_figures` on the first 4 bands.
- Test: `tests/unit/test_heat_population.py`, `tests/unit/test_urban_heat_legacy.py`, `tests/unit/test_age_structure*.py`; regenerate `tests/fixtures/imagery/value_pins.json` if pins move.

**Interfaces:**
- `legacy_ages(bands: NDArray (5, h, w), profile: dict, grids) -> tuple[dict[str, Layer], dict[str, Layer]]` — each band through `raster_at` (mean), then the Global Constraints formulas.
- `legacy_density(path: Path | str, grids, crs_of_cells) -> dict[str, Layer]` — `file_at` mean count / native pixel km².

- [ ] Step 1: failing tests — `test_vulnerable_share_divides_by_the_total_band` (bands where total ≠ sum: popv = vulnerable/total×100); `test_child_dependency_is_children_over_working_ages`; `test_no_total_no_rate`; `test_a_zero_rate_is_masked`; `test_density_per_km2_in_degrees_and_metres` (a 1 km Mollweide raster: the pixel value; a 3″ WorldPop-like raster: count / geodesic pixel km²); `test_without_the_grids_raster_heat_says_so`; `test_the_age_slot_names_the_total_file`.
- [ ] Step 2: RED. Step 3: implement. Step 4: GREEN; `make test-fast`; pins regenerated with `GHSCI_WRITE_PINS=1` only for the age source. Step 5: commit `fix(heat): ages and population density on legacy's recipe`.
- [ ] Step 6: spec loader doc `docs/architecture/specs/loaders/urban_heat.md` updated (ages and popd recipes).

### Task 5: Method test, and the pass values removed

**Files:**
- Modify: `src/ghsci/imagery/legacy_reference.py` (delete `VALUES_FILE`, `_MEASURES`, `pass_values`, `judge`), `tests/integration/test_heat_layers_live.py` (delete `test_index_meets_pass_values`), `tests/unit/test_legacy_reference.py` (delete the judge/pass-values tests)
- Delete: `tests/fixtures/legacy_ee/heat_pass_values.json`
- Create: `tests/unit/test_legacy_heat_method.py`

**Interfaces:** consumes `legacy_reference.legacy_cells`, `legacy_heat_index.masked_mean`, `SUB_INDICES`, `INPUTS`.

- [ ] Step 1: failing test `test_sub_indices_from_legacys_inputs[city]` (all seven): per cell, legacy's `normalised_band` of each input of a sub-index (mask 1 where present) through `masked_mean` equals legacy's `equal_weighted_average` of that sub-index within 1e-4; `test_index_from_legacys_sub_indices[city]`: the mean of the three equals legacy's guhvi within 1e-4. If a city fails, find the cause before going on (ledger).
- [ ] Step 2: run → RED only for a real difference (else it is a characterization test: ledger it as such, since the arithmetic exists).
- [ ] Step 3: delete the pass-value code and its tests. Step 4: gates. Step 5: commit `test(heat): the index method on legacy's own inputs; pass values removed`.

### Task 6: Evidence rerun, budget, review

- [ ] Step 1: rerun the seven cities under `legacy_open` and Turin (`test_heat_budget_live.py`) with the scratch driver; report per city the figures vs legacy (evidence, not a gate) and, for Turin, seconds per step against the budget; explain `heat_season`'s 40-50 s (slice 3: 0.3 s).
- [ ] Step 2: update `docs/superpowers/reports/2026-12-10-urban-heat-slice-4-evidence.md`; add any method point found to `METHOD_REVIEW_URBAN_HEAT.md`. Commit.
- [ ] Step 3: adversarial review of the slice diff with this Review Focus; fix critical/important test-first; repeat until no critical.
- [ ] Step 4: report to the owner; ask the word for the Earth Engine runs (`test_heat_layers_live.py` `legacy_ee`, `test_heat_budget_live.py[legacy_ee]`, `test_percentile_against_earth_engine`).
