# Urban heat slice 4 — evidence for the owner's pass values

**Goal.** Measure `legacy_open` against legacy's seven reference runs and the Turin
budget, so the owner can set pass values per output (spec §6.9). `legacy_ee` has not
run: it waits for the owner's word.

**Run.** 2026-12-11, branch `feat/heat-legacy-open-port` at `baa71c13`, each city on an
empty folder through `legacy_runs.run_heat` (open route), shared download cache across
cities. Outcomes are `legacy_reference.compare_heat` (point [95 % block-bootstrap
interval]); parity is `legacy_reference.parity` (cells off by more than 1e-4 on
legacy's grid).

## Built vs not built

- Built: the parity rule, the pass-value gate (skips while `heat_pass_values.json` is
  `{}`), the Turin budget test, this evidence.
- Not built: the gates themselves (need the owner's values), every `legacy_ee` run.

## Turin budget (spec §6.8) — FAILS for `legacy_open`

| Step | First run (s) |
|---|---|
| region | 0.5 |
| heat_season | 47.1 |
| landsat_hot_season | 271.0 |
| s2_hot_season | 59.3 |
| raster_grid | 15.9 |
| urban_heat | 276.9 |
| **total** | **670.6** (budget 600) |

Rerun: 3.9 s, every step reused (budget 60 s): passes.
Slice 3 measured 629 s with `heat_season` at 0.3 s; here it is 39–51 s in every city.
Not yet explained.

## Seven cities, `legacy_open`

Wall time (s): cph 1186, jib 1195, lp 1161, olo 682, sdq 299, tll 676, wlg 631
(`urban_heat` 42–605 s of it).

### Inputs — read from the same sources as legacy

| Output | Cities | CCC (point) | |bias| |
|---|---|---|---|
| lst | 7/7 PASS | 1.000 | ≤ 0.002 K |
| lsa | 7/7 PASS | 1.000 | 0.000 |
| ndvi, ndbi | all | 0.994–1.000 | ≤ 0.003 |
| lcz, shdi, imr | all | 1.000, 0 cells off | 0 |
| hei | 7/7 PASS | 1.000 | ≤ 0.11 |

Parity (1e-4): `lsa`, `lcz`, `shdi`, `imr` 0 cells off everywhere; `lst` off by ≤ 0.0055 K
in up to 188/353 cells (wlg); `ndvi`/`ndbi` off by ≤ 0.17 (tll).

### Population inputs and what they feed

| City | popd CCC | popv CCC | cdr CCC | hsi CCC | aci CCC | guhvi CCC / bias | class κw | class-5 κ |
|---|---|---|---|---|---|---|---|---|
| cph | 0.900 | 0.152 | 0.000 | 0.843 | 0.850 | 0.952 / −1.7 | 0.963 | 0.931 |
| jib | 0.951 | 0.000 | 0.000 | 0.909 | 0.696 | 0.909 / +5.7 | 0.837 | 0.759 |
| lp | 0.878 | 0.000 | 0.000 | 0.835 | 0.835 | 0.976 / −1.1 | 0.923 | 0.769 |
| olo | 0.941 | 0.004 | 0.000 | 0.650 | −0.132 | 0.714 / +5.1 | 0.742 | 0.764 |
| sdq | 0.857 | 0.019 | 0.402 | 0.651 | 0.869 | 0.883 / −1.3 | 0.757 | 0.782 |
| tll | 0.906 | 0.038 | 0.000 | 0.783 | 0.381 | 0.933 / +2.0 | 0.905 | 0.805 |
| wlg | 0.818 | −0.073 | 0.274 | 0.752 | 0.116 | 0.849 / +3.6 | 0.816 | 0.843 |

Study decisions on guhvi: 0 PASS, 3 INCONCLUSIVE, 4 FAIL.

## Finding before any pass value: `popv` and `cdr` do not have legacy's shape

Checked on lp, jib and cph (values on legacy's cells):

| City | ours popv | legacy popv | ours cdr | legacy cdr |
|---|---|---|---|---|
| lp | 1–2 distinct values (23.1) | 37 values (0.6–20.3) | 1 value (15.2) | 1 value (20.7) |
| jib | 1 value (14.7) | 53 values (0.2–14.6) | 1 value (44.6) | 1 value (45.1) |
| cph | 120 values | 59 values | 121 values | 1 value (24.9) |

Legacy's `cdr` is one value per city; its `popv` varies per cell. Ours is flat for both
in lp and jib, and varies for both in cph.

**Cause (investigated 2026-12-11): the data, not our code.** Traced on lp, boundary by
boundary:

- WorldPop R2025A's ESP files read by the run vary pixel to pixel over the buffered
  box (popv 18.0–23.2, 84 distinct values on legacy's cells), and their national
  totals give sane rates (popv 24.5 %, cdr 19.8).
- `age_on` passes that variation on. Inside the region, though, all 60 cells hold the
  same value (23.0972 to 4 decimals): R2025A spreads one age profile over the
  administrative unit, and Las Palmas is one unit. Only the buffer cells, which reach
  other municipalities, differ. `index` keeps the region's cells, so popv and cdr come
  out flat.
- Legacy's `cdr` is flat for the same reason: its ratio cancels the total and leaves
  GP/100m's per-unit profile. Its `popv` varies because legacy divides the vulnerable
  age bands by GP/100m's separate `population` band, not by their own sum
  (`legacy:1512-1545`), so it carries every difference between the two rasters. That
  this mismatch explains legacy's values (0.6–20.3, where the age profile alone gives
  one value) is inferred from the recipe; confirming it needs Earth Engine.
- cph varies on our side because R2025A splits Copenhagen into several units.

So `popv` and `cdr` on `legacy_open` differ from legacy by source, as expected, and
the flat values are faithful to R2025A. No code change. The `hsi`, `aci`, `guhvi` and
class numbers above are therefore the open route's real agreement, and are evidence
for pass values. The `popv` recipe difference (sum of ages vs a separate total) goes to
`METHOD_REVIEW_URBAN_HEAT.md`.

## Recommendation

1. Set `legacy_open` pass values from the tables above. The population inputs differ by
   source, so the index can only meet values below the study's (guhvi CCC 0.71–0.98
   across cities, class κw 0.74–0.96).
2. Explain the `heat_season` 40–50 s, then decide on the budget (670 s vs 600 s).
3. `legacy_ee` runs (seven cities + Turin) on the owner's word, independent of 1–2.

Also found: in a fresh process, `legacy_runs.legacy_cells` on a run that `run_heat`
reused entirely can fail with "the database was closed while this statement ran"
(it reads the population layer lazily through the closed runner). It is a harness
fault, not the loader's; it is tracked for the slice's review.
