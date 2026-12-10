# Urban heat slice 4: checks against legacy — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Measure both legacy routes against legacy's seven reference runs and the Turin budget, with one parity rule and one pass-value gate, so the owner can decide what passes.

**Architecture:** One pure parity function and one pure pass-value judge in `ghsci.imagery.legacy_reference`, used by the live tests and the evidence script alike. The 1e-4 rule applies to `legacy_ee` only (spec §6.9); `legacy_open` and `legacy_ee`'s population-dependent outputs are judged against pass values the owner writes into one fixture file. The live runs produce an evidence report; the owner sets the values from it; then the gates run.

**Tech Stack:** Python 3.12, pytest, the slice-3 harness (`ghsci.testing.legacy_runs`), `legacy_reference.compare_heat` (parity study's protocol).

**Spec:** `docs/superpowers/specs/2026-12-09-urban-heat-layers-earth-engine-design.md` (§6.8 Speed, §6.9 Checks, §7 item 4).

## Global Constraints

- Parity = `|ours − legacy| ≤ 1e-4 · max(1, |legacy|)`, every cell; cells are legacy's grid for the city (the keys of `guhvi_guhvi`); both empty agrees, one side empty is a mismatch (spec §6.9).
- `legacy_ee` at 1e-4: every input except `popd`, plus `hei` and `aci`. `popd`, `hsi`, `guhvi`, `guhvi_class`: the owner's pass values (spec §6.9).
- `legacy_open`: only the owner's absolute pass values per output (minimum CCC, maximum |bias|, minimum κ); no 1e-4 test (spec §6.9).
- Budget, Turin, empty caches: `legacy_open` first run ≤ 10 min, rerun ≤ 1 min; `legacy_ee` ≤ 2 min, rerun ≤ 1 min. Far over: stop and report options (spec §6.8).
- Earth Engine runs only on the owner's word; live EE tests gated by `GHSCI_EE_TESTS=1`, open-network ones by `GHSCI_NET_TESTS=1`.
- Credentials (USGS, Earth Engine) through the environment only; never printed, logged, or in params, details or pins.
- One PR after all slices, on the owner's word; adversarial review after the slice until it finds nothing critical. Fixes land on this branch (owner's rule supersedes spec §7's "own PRs").
- GUHVI assets are readable (slice 1): the spec's "assets unreadable" branch is not built.

## Review Focus

1. A cell legacy has no row for but we have a value (legacy writes a row only where every band is present, `legacy:2129`): must count as a mismatch, not be dropped by a left join. → Task 2 `test_parity_counts_a_cell_only_we_have`.
2. An output the owner set no pass value for: not gated, and the gate says which outputs it judged; a missing values file skips with a reason naming the file, never passes silently. → Task 2 `test_unset_outputs_are_not_judged`, `test_without_values_the_gate_skips`.
3. A `compare_heat` outcome with `decision: "n/a"` (no range, no index): judged as a failure when the owner set a value for it, not as a pass. → Task 2 `test_an_output_with_nothing_to_compare_fails_its_value`.
4. A USGS reply that is not JSON (5xx page, empty body): retried like a transport error, then fails naming USGS and the status. → Task 1 `test_a_reply_that_is_not_json_is_retried`.
5. An Earth Engine range that is degenerate (one value): the input stays unscored, as legacy masks it; never replaced by a local lattice range. → Task 1 `test_a_degenerate_given_range_leaves_the_input_unscored`.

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

### Task 3: Evidence — seven cities and the Turin budget

**Files:**
- Create: `tests/integration/test_heat_budget_live.py`, `docs/superpowers/reports/2026-12-10-urban-heat-slice-4-evidence.md`

**Interfaces:**
- Consumes: `legacy_runs.run_heat`, `Place`, `legacy_cells`, `index_outcomes`; Task 2's `parity`.
- `test_heat_budget_live.py`: `test_turin_within_budget[method]` — geocodes "Torino, Italy", `Place("turin", region, "EPSG:32632", 2025)`, `run_heat` on an empty `tmp_path` folder, then again; asserts `sum(first.seconds.values()) <= {"legacy_open": 600, "legacy_ee": 120}[method]`, `all(second.reused.values())`, `sum(second.seconds.values()) <= 60`; prints seconds per step. `legacy_ee` case behind `GHSCI_EE_TESTS`.

- [ ] **Step 1:** Write `test_heat_budget_live.py`; collects.
- [ ] **Step 2:** Run `GHSCI_NET_TESTS=1` for `legacy_open` only (Turin) and, with the same credentials, a throwaway driver over the seven cities under `legacy_open`: per city `index_outcomes` (decision, CCC, |bias|, κ point and interval for every output) and `parity` per input and sub-index.
- [ ] **Step 3:** Write the evidence report: goal; table per output × city (decision, CCC, |bias|, κ); parity counts; Turin seconds per step, first and rerun, against the budget (slice 3 measured 629 s cold, 29 s over: if over again, the report lists the options with their seconds — e.g. the 864 MB water polygons and WorldPop are per-machine downloads, Landsat's USGS links); proposed pass values are **not** written — the owner sets them.
- [ ] **Step 4:** Commit `docs(heat): slice-4 evidence for the owner's pass values` (report + live test).
- [ ] **Step 5: STOP.** Report to the owner: the table, the budget, and two asks — the pass values per route and output, and the word for the Earth Engine runs (`legacy_ee` seven cities + Turin budget).

### Task 4: Gates (after the owner's values and word)

**Files:**
- Modify: `tests/fixtures/legacy_ee/heat_pass_values.json` (the owner's values, verbatim)
- Modify: the report (gate results)

- [ ] **Step 1:** Write the owner's values into the fixture; `test_index_meets_pass_values` for `legacy_open`, seven cities (`GHSCI_NET_TESTS=1`).
- [ ] **Step 2:** On the owner's word only: `GHSCI_NET_TESTS=1 GHSCI_EE_TESTS=1` — `test_heat_layers_live.py` (`legacy_ee`: season, layers 1e-4, index 1e-4, pass values, rerun) and `test_heat_budget_live.py[legacy_ee]`, plus `test_percentile_against_earth_engine`.
- [ ] **Step 3:** Each failure: a cause found in our code → fix test-first on this branch (a unit test reproducing it on fixture data, RED→GREEN, suite green) and rerun the city; a difference that is legacy's behaviour or a source difference (e.g. WorldPop R2025A vs GP/100m on the open route) → a line for `METHOD_REVIEW_URBAN_HEAT.md` (slice 6) in the ledger, not a code change.
- [ ] **Step 4:** Report section "Gates" with each test's result; commit `test(heat): the owner's pass values and the gate results`.
- [ ] **Step 5:** Adversarial review of the slice diff (fresh reviewer, most capable model) with this Review Focus; fix critical and important test-first; repeat until no critical. Report to the owner: goal → built / not built → recommendation; numbers after.
