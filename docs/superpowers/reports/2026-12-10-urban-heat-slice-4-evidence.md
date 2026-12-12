# Urban heat slice 4 — evidence

**Goal.** Check both routes against legacy by method (spec §6.9, revised 2026-12-11):
`legacy_ee` must reproduce legacy's cells within 1e-4; `legacy_open` uses legacy's
method on open data, so its figures against legacy are evidence, not a gate. Also
Turin against the time budget (§6.8).

## Built vs not built

- Built: the parity rule; the method tests on legacy's own inputs
  (`tests/unit/test_legacy_heat_method.py`, 42 tests); Earth Engine's own reads (one
  pixel export, `reduceRegions` at the cells, its clip mask at region edges); the Turin
  budget test; this evidence. Pass values were removed (owner, 2026-12-11).
- Not built: none of the slice's code. The Earth Engine tests ran on the owner's word
  (2026-12-12, below): 34 of 36 pass; `aci` misses 1e-4 in cph (3 cells) and lp (1
  cell); Turin on `legacy_ee` takes 163 s against 120 s.

## `legacy_ee` (scratch driver, 2026-12-11, before the review fix)

Seven cities with the 1 km GHS-POP 2025 raster legacy read, cells off by more than
1e-4 on legacy's grid: 0 in every input in every city; `hsi`/`aci`/`guhvi` 0 in jib,
olo, sdq, tll, wlg; lp 1 cell (2.1e-4); cph 3 adjacent edge cells (Earth Engine's
clip mask there is 144/255 where ours reads 146/255 — every input score matches;
likely a sliver of the region's shape, not chased). `guhvi_class` and
`class5_membership` agree in all seven. 44–114 s a city.

## Earth Engine tests (2026-12-12, `7dc96325`, owner's word)

`test_heat_layers_live.py -k "legacy_ee or percentile_against_earth_engine"`: 34
passed, 2 failed, 17 min 26 s. The season, layers, protocol, rerun and percentile
tests pass in all seven cities. `test_index_matches_legacy` fails in two cities, both
on `aci` only. Every input, `popv` and `cdr` included, is 0 cells off:

| City | `aci` cells off / n | max abs |
|---|---|---|
| cph | 3 / 138 | 0.060 |
| lp | 1 / 58 | 1.7e-4 |

These are the cells the scratch run showed before the review fix (cph's three
adjacent edge cells, lp's one); the population fixes moved none of them.

Impact, checked 2026-12-12 and not chased further (owner: a few cells with no effect
on the result are not worth the time). `aci` is built from `cdr`, `shdi` and `imr`
only, and all three are 0 cells off in both cities, so the gap is in how the three
are put together at edge cells, where Earth Engine's clip mask differs (cph 144/255
against our 146/255). Under the study's protocol in the same run, `aci`, `guhvi` and
`guhvi_class` PASS in both cities; lp's `class5_membership` is INCONCLUSIVE and
`popd_norm` FAILs in both, as for every city whose population raster is not legacy's.
Known difference: cph 3 of 138 cells, lp 1 of 58; no class changes.

`test_heat_budget_live.py[legacy_ee]` fails: 163.3 s against 120 s on empty caches —
region 0.5, heat_season 6.0, landsat 5.5, s2 6.0, **raster_grid 104.7**, urban_heat
40.7. `raster_grid` is the GHS-POP 100 m tile download, the same step that took
71 s on the open route and 16 s in slice 3: network-bound.

## Turin budget (spec §6.8), `legacy_open`, empty caches — 607 s, over by 7 s

| Step | Slice 3 (s) | 2026-12-11 (s) | 2026-12-12 (s) |
|---|---|---|---|
| region | 0.5 | 0.5 | 0.5 |
| heat_season | 0.3 | 47.1 | 59.3 |
| landsat_hot_season | 302.8 | 271.0 | 265.4 |
| s2_hot_season | 96.9 | 59.3 | 57.2 |
| raster_grid | 8.7 | 15.9 | 70.8 |
| urban_heat | 219.4 | 276.9 | 153.5 |
| **total** | 629 | 670.6 | **606.7** (budget 600) |

Rerun: 3.9 s, every step reused (budget 60 s): passes.

**`heat_season`'s 40–60 s, explained.** It is MODIS read cold from Planetary Computer
(five years of monthly means), kept afterwards per region, year and scale. Slice 3's
profile ran with the default deployment cache, which already held Turin's means: its
0.3 s was a read of the kept copy. The seven cities below ran with the download store
of the earlier runs: `heat_season` 0.4–1.9 s in every city. `raster_grid` varies with
the GHS-POP tile download (16 s, then 71 s on 2026-12-12, after the fetch revision moved).
Landsat on USGS is the larger part either way.

## Seven cities, `legacy_open` (2026-12-12, `19c4c88c`; same figures on `acf207b0`)

Fresh project folders, shared download store. First-run seconds (jib's first run
failed on a USGS disconnect; its rerun reused the satellite steps):

| City | landsat | s2 | raster_grid | urban_heat | total |
|---|---|---|---|---|---|
| cph | 99.3 | 8.1 | 35.8 | 29.1 | 173 |
| lp | 113.5 | 8.1 | 3.2 | 18.5 | 146 |
| olo | 167.2 | 11.4 | 43.5 | 29.4 | 253 |
| sdq | 53.0 | 8.6 | 8.6 | 26.1 | 99 |
| tll | 179.9 | 18.0 | 28.1 | 44.9 | 273 |
| wlg | 145.1 | 12.9 | 7.9 | 58.2 | 228 |

Inputs read from legacy's own sources agree: `lst`, `lsa`, `lcz`, `shdi`, `imr` CCC
1.000 in all seven (`lsa`, `lcz`, `shdi`, `imr` 0 cells off; `lst` ≤ 0.0055 K);
`ndvi`/`ndbi` 0.994–1.000; `hei` 1.000.

Population inputs come from other data (GHS-POP R2023A 100 m, WorldPop R2025A ages):

| City | popd | popv | cdr | hsi | aci | guhvi CCC / bias | class κw | class-5 κ |
|---|---|---|---|---|---|---|---|---|
| cph | 0.859 | 0.150 | 0.000 | 0.834 | 0.837 | 0.956 / −2.2 | 0.947 | 0.909 |
| jib | 0.903 | 0.007 | 0.000 | 0.794 | 0.874 | 0.934 / +4.8 | 0.878 | 0.646 |
| lp | 0.691 | 0.000 | 0.000 | 0.753 | 0.836 | 0.966 / −1.8 | 0.924 | 0.791 |
| olo | 0.913 | 0.012 | 0.000 | 0.540 | 0.221 | 0.712 / +5.6 | 0.732 | 0.794 |
| sdq | 0.785 | 0.011 | 0.338 | 0.600 | 0.853 | 0.875 / −2.0 | 0.776 | 0.800 |
| tll | 0.882 | 0.055 | 0.000 | 0.832 | 0.491 | 0.953 / +0.2 | 0.924 | 0.747 |
| wlg | 0.795 | −0.056 | 0.206 | 0.728 | 0.404 | 0.897 / +1.9 | 0.857 | 0.882 |

`popd` now reads the 100 m clip on the product's own pyramid (an 8 × 8 block mean at
1 km, as Earth Engine reads GHS-POP); before the review fix a small city's clip was
read one pixel a cell. The differences against legacy are those of the data: the
method on legacy's own inputs is checked by the method tests.

## Why `popv` and `cdr` do not have legacy's shape on the open route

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
the flat values are faithful to R2025A. No code change. The `popv` recipe difference
(sum of ages vs a separate total) is in `METHOD_REVIEW_URBAN_HEAT.md`.

## Slice review (2026-12-12)

Adversarial review of `fb2b2106^..ca66ce7a`:

- Critical, fixed (`ca66ce7a`): a population clip was read on its own pyramid, not its
  product's, so a 100 m clip under ~1,200 px read one pixel (or a 2×2/4×4 block) per
  1 km cell, with blocks counted from the clip's corner; both routes. Clips now carry
  the product's size and corner as GeoTIFF tags; fetch revisions moved (ghsl 3,
  worldpop 4).
- Important, declined: re-hashing `source_path` in heat. The grid's step identity is
  the file's SHA-256, re-resolved every apply before reuse, so a changed or missing
  file fails at `raster_grid` by name.
- Minor, deferred: density of an upload in a projection that does not keep area
  (EPSG:3857) is off by 1/cos²(lat); `density_range` loops per native pixel in Python
  for rasters in degrees (slow, correct); age clips are read at the clip's size, which
  is harmless while the age bands are 1 km.
- Second review (of the fixes): no critical. Important, fixed (`acf207b0`): the
  WorldPop age clips were still read on their own pyramid; they now carry the national
  file's size and corner too. No change in any of the seven cities (rerun on
  `acf207b0`, every figure identical): at 1 km on the 1 km age product the level is one
  pixel even at Tallinn; it matters for a finer age product or a coarser grid. Minor,
  deferred: a tagged file off its product's lattice would be read rounded to it (no
  writer does that); the GHSL clip's audit manifest lacks the fetch revision (its key
  has it).
- Harness fix found by this run (`19c4c88c`): `legacy_runs.legacy_cells` read
  `<folder>/cache` instead of the run's cache, downloaded the water polygons again and
  failed the pin check.

## Recommendation

1. `aci` edge cells (cph 3, lp 1): recorded as a known difference, no class changes.
2. The `legacy_open` budget: 607 s on empty caches is network-bound (Landsat on USGS
   265 s, MODIS 59 s, GHS-POP tiles 71 s). Either raise the budget to the measured
   range or accept it; no code change makes a cold USGS read faster. Same choice for
   `legacy_ee`: 163 s against 120 s, 105 s of it the GHS-POP tile download.
