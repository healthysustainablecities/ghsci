# Urban heat pipeline: a legacy match that is also the fast path

Date: 2026-11-13. Replaces the draft of 2026-11-06 (speed only), which is deleted.
Applies to `UrbanHeatLoader`, the heat indicators and `ghsci.imagery` (ADR 0019).
Status: approved by the project owner on 2026-11-17. Both of the reviewer's questions were
answered on 2026-11-14; revised on 2026-11-17 for the merged green index (#926) and two more
decisions of the owner. Plans: `docs/superpowers/plans/2026-11-17-urban-heat-on-green-parts.md`
(steps 1 and 2); steps 3 to 5 get their own.

## Why

The owner's goal changed on 2026-11-13. The heat pipeline must be:

1. **correct**, meaning it replicates legacy's Earth Engine indicators within a confidence
   interval;
2. **efficient**, above all in what it downloads;
3. **open**: no Earth Engine;
4. **in step with the green index**: the same data layer is not downloaded twice.

Today it is none of the first two.

- **It does not match legacy.** The app has only the `reviewed` method, which fixes legacy's
  defects. That moves Las Palmas' city index by +8.3 points and its exposure score by +24.6
  (parity study, §0.1). The `legacy_ee` heat profile of ADR 0019 was never built.
- **It is slow.** A cold run of the heat loader on a 40 × 40 km area over London took 4,141 s,
  of which Sentinel-2 at 10 m took 4,056 s (323 scenes, 8.1 GB, 11.7 GB of memory).

## What "matches legacy" means

Nothing new is invented here. The parity study (2026-10-17 to 2026-11-02) pre-registered the
question in these words: can an open pipeline "replicate the legacy GHSCI Earth Engine
indicators within pre-declared equivalence margins at 95 % confidence"?

- **Reference:** legacy's own code run on Earth Engine in seven cities (Las Palmas, Olomouc,
  Wellington, Tallinn, Santo Domingo, Copenhagen, Djibouti). Its outputs are in
  `tests/fixtures/legacy_ee/`.
- **Interval:** 95 %, by a 2 km spatial-block bootstrap, 2,000 resamples.
- **Rule:** PASS when the whole interval is inside the margin, FAIL when it is all outside,
  INCONCLUSIVE otherwise.
- **Margins** (`PROTOCOL.md`): the index within ±3 points and CCC at least 0.95; each score and
  sub-index within ±3 and CCC at least 0.90; cell temperature within ±0.5 °C, RMSE at most
  1.0 and CCC at least 0.95; classes κw at least 0.80; the most vulnerable class by which
  cells are in it (κ and Jaccard at least 0.85 outside a ±0.5-point band at the cut-off).

Where three candidates stand against it:

| Pipeline | Result in the study |
| -------- | ------------------- |
| The app's `reviewed` method | Outside the margins by design |
| Study replica, no login (`LF`) | Las Palmas passes everything. Olomouc fails city temperature (+1.51 °C) and Wellington fails exposure (+4.6), because Planetary Computer lacks two Landsat scenes in each. Not run for Copenhagen and Djibouti |
| Study replica with a free USGS account and GRDI (`LFU`, `LFXU`) | No primary outcome fails in any of the seven cities; cell index CCC 1.000 |

The replica is a study script, `lf_guhvi.py`. It reads native pixels and averages them itself.

## What was measured for this design

- **Legacy read coarse data.** Earth Engine served legacy's 1 km request from its image
  pyramids: Sentinel-2 at 640 m and Landsat at 960 m in most cities, one level finer in some
  (study, rule 1). Green's legacy replica reads the 40 m level. Every one of these levels is
  a whole multiple of 40 m, counted from the tile's corner.
- **Earth Search already stores that 40 m level.** On one Las Palmas scene, the 20 m and 40 m
  overviews of red and near-infrared, and the 40 m overview of short-wave infrared, equal the
  mean of the native pixels to within 0.5 of a digital number on every pixel. The 80 m and
  coarser overviews do not: 10,980 pixels do not divide by 8.
- **Planetary Computer's overviews are not means** (RMSE 47 digital numbers at 20 m on the
  same scene). Only Earth Search can serve the 40 m level.
- **London at 40 m:** red, near-infrared and short-wave infrared of all 323 scenes read in
  49.5 s, and legacy's cloud masks for them in 62.9 s (22.6 MB, 5 scenes without one). That is
  reads only, with no composite, against 4,056 s at 10 m.

- **Green's 40 m read is merged** (#926, 2026-11-16), and it is the read this design planned
  to build: one file, one stored level, the file's own pixels, block by block through the
  store, with the level in the store's key.
- **Heat finds green's blocks** (2026-11-17, Las Palmas 2025, real scenes, the merged code
  called as heat would call it):

  | Step | Scenes | Time | Downloaded |
  | ---- | -----: | ---: | ---------- |
  | Green's year, empty store | 98 | 15.8 s | Everything: 149 MB kept |
  | Heat's hot season, same store | 36, all in green's list | 5.0 s | Short-wave infrared only: 65 blocks, 8.5 MB kept |
  | Heat's hot season again | 36 | 0.4 s | Nothing |

  The two scene searches took 1.8 s and 1.5 s. CHELSA's season took 7.2 s, and today that is
  paid before every apply.

Not measured: a full heat run at 40 m, Landsat through the store, MODIS, and whether a legacy
match built from the stored 40 m level passes the protocol. "Proof" covers each.

## The owner's decisions

2026-11-17, after the measurements (steps 1 and 2 built; `METHODOLOGY_DECISIONS.md` has the tables):

- **40 m stays**, though proof 2's margins did not all hold: three coastal cities are over 0.01, in squares that are
  mostly water, and Las Palmas has 6 of 57 cells changing class.
- **Landsat stays on its own pixels**, though proof 9's margin did not hold: the gap to the earlier warp (0.08 to
  0.24 °C) is that warp's half pixel, the read agrees with a warp onto the scenes' own grid within 0.01 °C, and the
  replica needs the scenes' own pixels. The owner restated the goal that day: the fastest replica of legacy's pipeline.
- The live tests assert guards set after measuring, not the margins set before.

2026-11-17:

- **Nothing is downloaded or computed twice, and heat is built from green's parts.** Section 4
  goes through every input.
- **Every project measures heat.** The switch and its checkbox go, as green has none
  (section 6).

2026-11-14:

- **The bar for the legacy match is the study's replica.** Under the study's protocol, no
  outcome gets a worse result than the replica got from the same inputs, in the order PASS,
  INCONCLUSIVE, FAIL. The comparison is per city and per outcome:
  - with USGS files and GRDI, against `LFXU` (`LFU` in Las Palmas, Olomouc and Wellington,
    where the measured level rule changes nothing). No primary outcome failed there, so none
    may fail here. Its inconclusive results stay acceptable: Copenhagen's three cell scores
    (coastline date) and the share in the most vulnerable class in Tallinn and Santo Domingo;
  - with no account, against `LF`. Its two known fails stay (Olomouc city temperature,
    Wellington exposure) and are reported.
- **Measure more before the legacy match leaves the study's range.** The missing Earth Engine
  facts are measured and reference cities are added (section 5). The method is not offered
  where its rules were never measured.

2026-11-13:

- The legacy match is an option (`urban_heat.method: legacy_ee`). `reviewed` stays the
  default, as ADR 0019 decided and as ADR 0021 did for the other indicators.
- Heat reads Sentinel-2 at 40 m. The green index moved to 40 m three days later (#926), so
  both now read the same blocks.
- The useful parts of the unmerged branch `feat/heat-green-standard` are kept.

Still standing from 2026-11-06:

- A London first run under 20 minutes. Typical use is many cities, run once each.
- Coarser reads for `reviewed` only after a seven-city test. London's 69 minutes met the
  condition that opens that test.
- Cells with no temperature are marked missing, never scored from two pillars and never
  filled (CDC practice). The app shows the share of people who have an index.
- Regions under 25 km² keep 1 km in `reviewed`, with one test.
- LCZ, CHELSA, WorldPop and GHSL move to the shared reference data work
  (`2026-11-06-shared-reference-data-design.md`).

## Goals

1. `legacy_ee` is as good as the study's replica on the seven reference cities: under the
   study's protocol, no outcome gets a worse result than the replica got from the same inputs.
2. `reviewed` reads 40 m and stays within a margin of its own 10 m results, set before
   measuring.
3. The heat loader's first run on London's real boundary takes under 20 minutes in either
   method.
4. An image block, a cloud mask or a reference file is downloaded once per machine, whoever
   asks for it: green or heat, either method, any project.
5. Each run says which method made its numbers and which inputs it could not get.
6. `legacy_ee` runs only where its rules were measured, and that range grows from seven
   cities in one year to every country, small regions, the far north and a second year.
7. Every project gets the heat index with no switch, and a public service being down never
   fails a run.

## Non-goals

- **Moving green's legacy replica to 40 m, or into the block store.** At 40 m it would get
  about 16 times lighter, but it is a certified method and needs its own seven-city check. In
  the store its native 10 m blocks would push out everything else (Rome: about 16 GB).
- **A cache of per-pass results shared by green and heat.** Recomputing the season from
  green's blocks took 0.4 s on Las Palmas.
- **Filling temperature holes.** The spike's numbers are in "For later".
- **Keeping images between cities** beyond the block store.
- **Earth Engine, or any paid source.**

## Anti-goals

Any of these makes the work a failure even if it runs:

- A legacy number that depends on the mirror, the store or the order of runs.
- `legacy_ee` passing because a rule was tuned to the seven cities' numbers. Every rule is the
  study's, measured on Earth Engine.
- A run that silently used a stand-in: fewer Landsat scenes, surface albedo, no cloud mask.
- A new dependency.
- A second copy of something green already has: a read, a mask, a grid rule, a store.
- A user setting beyond the method choice the family already has.

## The design

### 1. One way to read Sentinel-2: already built

The green work merged this layer on 2026-11-16 (#926). Heat adds nothing to it and copies
nothing from it.

| Part | Where | Heat uses it for |
| ---- | ----- | ---------------- |
| `read_window`: one file, one stored level, the file's own pixels, block by block through the store. It refuses a file whose smaller copies are not declared averages | `imagery/read.py` | Every Sentinel-2 band, and Landsat (section 4) |
| `block_store`: one store for every project, keyed by file, level and block | `imagery/read.py` | The same store green fills |
| `search`, `passes` | `imagery/sentinel2.py` | The season's scenes, one observation per satellite pass |
| `covering_grid`: the grid on the pixels most scenes have | `imagery/sentinel2.py` | The 40 m grid |
| `index_pass_on_tiles`: any list of band pairs, any set of masked classes, nothing warped remotely | `imagery/sentinel2.py` | NDVI and NDBI in one pass, with water masked |
| `build_composite` | `imagery/composite.py` | The season's mean |
| `band_means` | `imagery/zonal.py` | Squares and cells |

- **Levels heat reads:** red and near-infrared at their 40 m copy (green's blocks),
  short-wave infrared at its 40 m copy, the scene classification at its own 20 m (green's
  blocks).
- **Source:** Earth Search only. Planetary Computer's smaller copies are not averages, and
  `read_window` refuses them.
- **Reads at once:** 32, as green.

Both methods below use these parts, and nothing else, for Sentinel-2.

### 2. The default method at 40 m

What changes in `reviewed`:

- **Grid.** Green's rule, through `covering_grid`: the CRS most scenes carry, on the 40 m
  corner most of them share. A tile half a pixel off, or in the next UTM zone, is moved in
  memory.
- **Cloud and water.** `index_pass_on_tiles` already counts a 40 m pixel only when every
  classification pixel under it is clear. Heat hands it water as one more masked class. The
  land rule (`_LAND_SEEN_SHARE`) is unchanged, on 40 m pixels.

  So the Sentinel-2 half of this change is two calls swapped in the loader, not new code.
- **Indices.** NDVI and NDBI come from the 40 m mean reflectances.
- **1 km squares.** In the scenes' CRS, as agreed on 2026-11-06. Each square takes its pixels
  by exact coverage, because 40 m pixels do not nest in 1 km squares.
- **Landsat.** Same values, read another way (section 4): 30 m, on each scene's own pixels,
  through the store. It is 54 s of the London run today.

From the old branch, five rules that close what ADR 0021 left "to revisit". Each has tests
there:

1. A cell's people are split over the 1 km squares by the share of the cell in each, not given
   to the square under its centre.
2. Squares and cells take raster values by exact coverage, through one function.
3. LCZ is read on the map's own pixels, and a square or cell takes the zone covering most of
   it.
4. A square with no zone stays without one, and a cell on a square with no value keeps none.
5. CHELSA's regional mean is coverage-weighted.

The branch cannot merge: it conflicts with ADR 0021's code in twelve files, and its first rule
uses a helper main does not have. The five rules are ported, with their tests.

Also in this part, as agreed last week: the indicator "people with a heat index" (100 or 0
per cell, rolled up as usual), and the missing-data rule and both undocumented legacy
differences written into `METHODOLOGY_DECISIONS.md`.

`RECIPE_VERSION` moves, so every heat project recomputes once.

### 3. The legacy match

`urban_heat.method: legacy_ee`, an exact port of the study's replica with its measured level
rule (`lf_guhvi_x.py`), defects included. It reads through section 1 and changes how values are
taken, not which data exist.

**Sentinel-2, per scene, with no composite raster.** For each scene and each output point
(the 1 km cells in the project CRS, and the 1 km EPSG:4326 lattice):

1. take the pyramid block holding the point, built from that tile's 40 m pixels and counted
   from the tile's corner, at the level the study's rule gives (640 m in most cities);
2. compute NDVI and NDBI from the block's mean reflectances;
3. mask by legacy's cloud flag, sampled as Earth Engine samples it. The flag is rebuilt from
   `MSK_CLASSI` in Google's public bucket, by the function green's replica already has;
4. average over the scenes, weighted by the masks.

Two approximations come with reading the stored 40 m level, which the study's replica, reading
10 m, does not have: the mean of a block at a swath edge weights its 40 m pixels equally, and
reflectance is clamped at zero after averaging, not before. If they cost one result against
the study's replica, this method reads native pixels, at about 16 times the bytes. `reviewed`
is not affected.

**Other inputs.**

| Input | Legacy's rule | Source | Cost |
| ----- | ------------- | ------ | ---- |
| Hot season | Hottest four months of MODIS day temperature over the five years before | Planetary Computer `modis-11A1-061`, chosen by item id | About 1,800 small reads. Not measured |
| Temperature | Landsat 8 only, pyramid level by the rule, quality band by top-left sample | Planetary Computer | Native windows |
| Albedo | Top-of-atmosphere, legacy's constant | Surface reflectance stands in. Exact needs USGS Level-1 files | See "Accounts" |
| LCZ | Mode pyramid, mask-weighted | The local LCZ copy | 1.4 GB, shared |
| Age structure | WorldPop 2020 constrained 100 m, read at 8× | WorldPop, whole files, 36 a country | Spain 0.9 GB, New Zealand 4.7 GB, USA 17 GB. Once per country |
| Population density | GHS-POP 2025, 1 km | JRC | 308 MB in the study's copy |
| SHDI, IMR | GRDI v1 | The hand copy, as today | 110 MB |
| Land share | OSM water polygons | osmdata.openstreetmap.de | 864 MB. Its date is recorded |

GHS-POP at 1 km and the water polygons join the shared reference data list. WorldPop 2020
stays per country in the existing download cache.

**Arithmetic.** Legacy computes on its lattice from start to end, so in this method the loader
does too, and the indicators pass its values through:

- the range of each input over lattice pixels whose centre is inside the simplified region;
- each score multiplied by the cell's land share;
- sub-indices as mask-weighted means, and the index as the plain mean of the sub-indices
  present. A cell with no temperature therefore gets a two-pillar index here, as in legacy;
- quintiles by Earth Engine's weighted percentile, and classes as legacy cuts them;
- every 1 km cell that touches the region.

The published slugs, the maps and the report pages do not change. A result's lineage names the
method, as green's does. Project grid cells take the legacy cells' values by exact coverage.

**Accounts.**

- **None:** surface-reflectance albedo, and Planetary Computer's scene list. The loader
  compares that list with Earth Search's free Landsat catalogue and names every missing scene
  in the run's details and on the report's imagery line.
- **A USGS token on the server** (ADR 0019, decision 6): the missing scenes are fetched. Exact
  top-of-atmosphere albedo is fetched only if the stand-in costs a result against the
  study's replica (proof 3). Expect it: the stand-in's bias in Olomouc was +3.0 against ±3.
  Level-1 files come whole, about 18 GB for two cities in the study.

**Limit.** MODIS ends in late 2026 or early 2027, and the rule needs the five years before
the target year. A target year whose window MODIS no longer covers is refused, with a message
saying why. Section 5 covers the other cases the study never measured.

### 4. Built from green's parts, with nothing fetched or computed twice

The current heat code was read against the merged green code, input by input.

| Input | Today | After this work |
| ----- | ----- | --------------- |
| Sentinel-2 red, near-infrared and scene classification | Heat downloads its own 10 m copies | Green's blocks. Measured: after green, heat downloads none of them |
| Short-wave infrared | 10 m | 40 m, heat only: 8.5 MB kept for Las Palmas |
| Landsat, eight files a scene | Warped remotely on every build and never kept | Read on the scene's own pixels through `read_window` and the store. A second project on the city, a repair, or the other method downloads nothing |
| Legacy's cloud masks (`MSK_CLASSI`) | Green's replica lists the bucket and downloads every mask on every build | One function for both replicas. Each mask is kept once, in the store |
| Earth Engine's rules: pyramid means, the cloud flag's sampling, the region's simplifying | Inside green's replica | One module. Green's replica and heat's both call it |
| WorldPop age files | A repair downloads the whole country again | Downloaded again only when the operator asks for fresh sources, the store's rule. Then local (shared reference data) |
| CHELSA's season | Twelve remote reads before every apply: 7.2 s, even when nothing changed | Local files (shared reference data) |
| LCZ | Read from Zenodo once per project and grid: 34 s | A local file (shared reference data) |
| Squares from pixels | Two copies of one averaging (`_block_mean` in the loader, `block_means` in `zonal`) | One zonal function (section 2, rule 2) |
| Population | The project's grid | The same. GHS-POP 1 km in the replica only |

Loaders run one after another, so whichever of green and heat runs second finds the first's
blocks.

Left as they are, on purpose:

- **Two scene searches,** 1.8 s and 1.5 s. Heat could filter green's list, but the two
  loaders would then depend on each other, and a season can cross New Year.
- **Heat computes its season's NDVI again** from green's blocks: 0.4 s.
- **Composites stay per project.** A second project on the same city builds them again from
  the store, with no download.

Landsat through the store costs store space, not measured: about 30 MB a scene for a
London-size area, by arithmetic (1,334 × 1,334 pixels, two bytes, eight files).

### 5. A wider measured range for the legacy match

The study certified seven cities: all in 2025, all over 25 km², none north of 59.5° N, in
seven countries. Each of its rounds before the last found a new Earth Engine rule (in
Olomouc, Wellington and Tallinn), so the method is not trusted where nothing was measured.
One more round of the study widens the range, with the study's own tools and its method:
scripts, region settings and the decision rule are frozen and hashed before any value exists
for a new city, and the cities are chosen by criteria written down first.

| Unknown | What is measured | Needs |
| ------- | ---------------- | ----- |
| Where Earth Engine anchors the age data of other countries. Six of the seven use the file's own corner, New Zealand does not | The projection of every country image in the collection, in one pass, against the file WorldPop publishes. The result is a small table in the repo, a row per country | Earth Engine only. No new city |
| Regions under 25 km². Legacy switches them to a 100 m grid, which changes every level it reads | A reference city under 25 km² | A legacy database for the city |
| North of about 63.5° N, where the level rule predicts one more change | A reference city there, over 25 km² | A legacy database for the city |
| Another year. Only dates change in legacy's code, but Earth Engine's older Sentinel-2 scenes may not equal Earth Search's reprocessed ones. Not known | Las Palmas again, for one earlier year | Nothing new: its legacy database exists |

For each new city or year the round runs legacy's code on Earth Engine (the reference), the
predicted levels against the levels Earth Engine really reads (`predict_levels.py`,
`measure_levels.py`), and the study's replica under the protocol. Its outputs join the seven
as fixtures, so `legacy_ee` is built against all of them.

Large regions need no city. Legacy's large-region guard (`bestEffort`) starts coarsening
above 10 million pixels, and a city at 1 km has a few thousand.

**It runs on the owner's Earth Engine account**, as the study did, and only on the owner's
word. The login the study used is on the laptop that ran it. Whether it still works was not
checked. A new city also needs its files from USGS for the comparison with files (about
18 GB for two cities in the study).

**After the round, `legacy_ee` runs where every rule it uses was measured:** a country in the
anchor table, any region size if the small city held, latitudes up to the northernmost
reference city, and years from the earlier checked year on. Anything else is refused before
any download, with a message naming what was not measured.

**When a new case does not hold,** the study's loop opens: the rule is measured on Earth
Engine directly, added to the replica, and confirmed on one more city chosen first. Until
then that case stays refused. This is the open-ended part of the cost.

### 6. Every project measures heat

Green has no switch: every project measures it. Heat gets the same.

**What goes.** `urban_heat.enabled`, and with it the checkbox: the settings form is drawn
from the settings model, so the checkbox cannot go alone. The resolver's and the
provisioner's "switched off" branches go too.

**What makes that safe.**

1. **The loader becomes optional in green's sense** (`required=False`). Today a failed heat
   step stops the run. After: a warning on a successful run, earlier values stay current, and
   the next run tries again.
2. **Stored drafts and snapshots that still carry `enabled`** drop it when read, as green's
   switch is dropped (`settings/draft.py`). Without that they fail at apply.
3. **Tests.** The chain tests pass their loaders by hand or stub the resolver, and
   `tests/_support/sentinel2.py` already serves heat fake searches and local files, so no
   test needs the network. The tests that pin the planned chain, or set the switch, change.
4. **The built-in example** gains the heat index on its next run. Its stored settings read the
   same once the switch is dropped, so a deployment that seeds it keeps its build (corrected
   2026-11-17: this said it is rebuilt once).

**What every project then pays** on its first run: the imagery (goal 3), and until shared
reference data is installed, LCZ (34 s) and WorldPop's age files for a new country (98 s for
Spain).

**When.** In the same release as `reviewed` at 40 m, not before. Today's path costs 512 s on
Las Palmas and 69 minutes on a London-size area, and every project would pay it.

## What fails, and how

| Failure | Behaviour |
| ------- | --------- |
| Earth Search, Planetary Computer or any other service unreachable | As green today: the step fails with a warning, the run succeeds, earlier values stay (section 6). Today a failed heat step stops the run |
| A scene with no `MSK_CLASSI` | Left out and counted, as green's replica does |
| Planetary Computer lacks a Landsat scene | Named in the details and on the report. Fetched when a USGS token is set |
| No GRDI copy | As today: no SHDI, IMR, adaptive capability or index, and the run says so |
| MODIS window not covered | `legacy_ee` is refused for that year. `reviewed` does not use MODIS |
| `legacy_ee` asked for a case nobody measured | Refused before any download. The message names the missing measurement and offers `reviewed` |
| WorldPop 2020 has no file for a country | That input is missing and the run says so |
| Block store unreadable | A miss. The block is downloaded |

## Proof

Each is a measurement to run before the work is called done.

1. **The 40 m read is the pixels.** A read of the 20 m and 40 m levels equals the block mean of
   native pixels within 0.5 of a digital number, on five scenes, one of them at a swath edge.
2. **`reviewed` at 40 m against 10 m.** Seven cities, both built from the same scenes. Set
   now: at 1 km, RMSE at most 0.01 for `ndvi_hot` and for `ndbi`, and at most 5 % of cells
   changing class. Over the margin, the owner decides between 20 m and 10 m.
3. **`legacy_ee` against the protocol.** The study's statistics and decision rule, unchanged,
   on the seven cities. The bar is the owner's decision of 2026-11-14: per city and outcome,
   no result worse than the study's replica got from the same inputs. Without a USGS token
   the result is reported per city and nothing is claimed beyond it.
   - **From the fixtures as they are:** the hot season, every cell quantity with a margin, and
     membership of the most vulnerable class.
   - **City indicators, the study's way:** both sides take the same path from cells to city,
     so only the replica is judged. The fixtures hold cells only, so they gain one small table
     per city: each population-grid cell's people and its shares of legacy's 1 km cells,
     exported once from the study's legacy databases. Those appear to exist still (a stopped
     container and its volume). They were not opened.
   - **The app's own city figures:** one full project run, Las Palmas under Settings ›
     Aggregation › Standard, against legacy's published figures with the same margins. The
     other six cities have no such project.
4. **Speed.** The heat loader alone, shared data installed, empty block store, on the laptop
   that gave 4,141 s, for London's real boundary: under 20 minutes in each method. The MODIS
   step and a first WorldPop 2020 country are timed apart.
5. **Nothing twice.** Counted with a counting store in a unit test, and seen in one live run:
   - green then heat: heat downloads no red, near-infrared or classification block (measured
     already on Las Palmas);
   - heat then green: green downloads none of the season's;
   - two projects on one city: the second downloads no image block, Landsat included;
   - a repair downloads no image block and no WorldPop file;
   - both replicas on one city: each cloud mask is downloaded once.
6. **Missing data.** A real Olomouc run in `reviewed` leaves the hole cells blank and shows
   the share of people with an index.
7. **Small region.** A real region under 25 km² in `reviewed` writes values and classes.
8. **Stand-ins are visible.** A run without a USGS token names its missing scenes and its
   albedo source in the details and on the report.
9. **Landsat on its own pixels.** Against today's remote warp, seven cities, at 1 km. Set
   now: temperature within 0.05 °C RMSE and albedo within 0.002. Over that, Landsat keeps
   today's warp and stays out of the store.
10. **Always on.** `make test-fast` passes with the network blocked. A run with Earth Search
    unreachable succeeds with a warning. A stored draft that carries `enabled` applies.
11. **The wider range.** The round of section 5, registered as the study's next amendment
    before any value exists. Decided now: a new case joins the range when no primary outcome
    fails and every Earth Engine level equals its prediction. Levels were a primary outcome
    in the study's second confirmatory test. A case that fails stays refused.

## Order of work

1. **`reviewed` on green's parts:** sections 2 and 4. The 40 m composite through
   `index_pass_on_tiles`, Landsat through the store, one zonal function, the repair rule for
   WorldPop. Proofs 2, 4 to 7 and 9. No new read code.
2. **Always on:** section 6 and proof 10, in the same release as step 1.
3. **Measure:** section 5 and proof 11, with the study's tools. It needs nothing from the app,
   so it runs beside steps 1 and 2. The legacy databases take the longest and start first.
4. **`legacy_ee`:** section 3 in three steps: imagery inputs (with Earth Engine's rules moved
   to one module and the cloud masks kept once), static inputs, arithmetic with settings and
   report. Proof 3 gates the last, on the seven cities and the new ones.
5. **USGS fallback:** missing scenes, then exact albedo only if proof 3 needs it.

Step 4 needs step 3. If step 3 is late, step 4 ships for the study's range and the range
widens when step 3 lands. The read layer that used to be step 1 is green's, and merged.

## Tests and documents

- Tier 1+2+3 with each PR, on `tests/_support/sentinel2` and synthetic arrays for each Earth
  Engine rule. The seven-city runs need the network and stay behind `GHSCI_NET_TESTS=1`.
- `docs/architecture/specs/loaders/urban_heat.md` in the same PR as each loader change.
- ADR 0019: heat reads 40 m; the replica's inputs and limit. `METHODOLOGY_DECISIONS.md`,
  `CACHING.md`, and the shared reference data design (two new rows).
- The wider range: the study's next amendment in `PROTOCOL.md`, new fixtures beside the seven
  in `tests/fixtures/legacy_ee/`, and the anchor table with a test that every listed country
  has a row.
- Always on: the settings reference, `CLAUDE.md`'s loader chain, the changelog, and the
  frontend's heat vocabulary and tests.
- `/codex:adversarial-review` before each merge.

## For later

- **Filling temperature holes.** Inside holes only emissivity is missing. Rebuilt from the
  same overpass, 15 scenes in five cities, against USGS at 1 km: Olomouc 0.84-1.37 °C, Las
  Palmas 0.48-0.80, Copenhagen 0.29-0.31, Santo Domingo 0.26-0.29, Wellington 0.17-0.20. Not
  testable inside the holes.
- **Green's replica on the 40 m level.** Same layer, about 16 times fewer pixels.
- **The replica's age structure.** Legacy's vulnerable-population layer is resampling noise
  inside a city (study, §6), yet matching it needs up to 17 GB for one country.

## Calls the author made, not yet agreed by the owner

- The acceptance test for the legacy match is the study's protocol, unchanged.
- City indicators are judged the study's way in all seven cities, and through the app's own
  figures in Las Palmas only.
- `reviewed` masks a 40 m pixel unless all four of its classification pixels are clear land.
- The `reviewed` margin against 10 m: RMSE at most 0.01, at most 5 % of cells changing class.
- In `legacy_ee` the loader computes scores, index and classes, and the indicators pass them
  through under the same slugs.
- In `legacy_ee` a cell with no temperature gets legacy's two-pillar index, because the method
  is a replica. `reviewed` keeps it blank.
- Without a USGS token the replica runs, and says what it lacks. It does not refuse.
- Exact top-of-atmosphere albedo is built only if the stand-in costs a result against the
  study's replica in proof 3.
- The study has no no-account run for Copenhagen and Djibouti. A no-account result there is
  reported and not judged.
- The wider range includes a second year, checked on Las Palmas. The owner's answer named a
  small region and a far-north city. Without a year check the method would stay at 2025.
- A year after 2025 runs, since its inputs are the same products, and the run's details say
  the year was not checked. Every other unmeasured case is refused, not labelled.
- A new case joins the range when no primary outcome fails and every level equals its
  prediction.
- `legacy_ee` may ship for the study's range before the wider range is measured.
- Landsat moves to `read_window` and the store. It was "unchanged" before the owner asked for
  nothing to be downloaded twice. Its margin is in proof 9.
- The two scene searches and the 0.4 s of recomputing stay, and green's replica stays out of
  the store.
- The heat loader becomes optional in green's sense.
- The switch goes in the same release as `reviewed` at 40 m, not before.
- The 20 minutes covers the heat loader alone, on the laptop, for London's real boundary.
- `reviewed` first, `legacy_ee` beside it.

## Left to the builder

- Where the legacy scores are stored and how the kernels read them.
- Whether Landsat's stored overviews are means, which would let the replica read them.
- How the MODIS result is cached.
- The new reference cities and the earlier year, by criteria written before anything runs.
- The name of the module that holds Earth Engine's rules.
- How the proofs that need a real project (Olomouc's holes, a small region, London's
  boundary) are scripted.
