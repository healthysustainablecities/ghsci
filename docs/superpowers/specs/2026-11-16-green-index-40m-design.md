# Green index at 40 m: legacy's own level, a tenth of the download

Date: 2026-11-16. Applies to the `reviewed` profile of `GreennessLoader` (ADR 0019).
Replaces the design of 2026-11-06 (finished 10 km cells and a faster mirror) and the
20 m draft of 2026-11-14. Neither was built. What they measured is kept under "Measured"
and "For later".

## Why

The green index reads a year of Sentinel-2 images for every project. A project is usually
a new city, run once, so the first run is the cost that matters. In the app on 2026-11-11
the green step took 913 s of Turin's 1,399 s of data preparation, 557 s in Milan and 536 s
in Chivasso.

Cold runs of 2025 on a laptop, measured since, say where the time goes:

- **On a slow link, time is bytes divided by link speed.** Turin at 10 m is 4.4 GB. At
  5 MB/s that is 15 minutes, which is what the app took. The same laptop link moved between
  4 and 29 MB/s within one hour.
- **On a fast link, time is round trips.** Each image block is fetched alone, 0.3 to 0.4 s
  each from Oregon, and one slow pass holds back the passes behind it: of 32 reads allowed
  at once, about 20 were working.
- **Legacy never saw 10 m.** It asked Earth Engine for 50 m, and Earth Engine answered
  from its stored 40 m averages, one value every 50 m (`ghsci/imagery/legacy_ee.py`,
  measured in the parity study). Earth Search stores the same 40 m averages.

## What was decided

By the project owner:

- **2026-11-16: the default composite reads 40 m, legacy's own level.** On 2026-11-14 the
  owner first chose 20 m, then asked whether legacy's level would serve better. It was
  measured: a 40 m default lands about twice as close to legacy as a 20 m one, with less
  than half the download (see "Measured"). This reverses the choice of 2026-11-05 to keep
  10 m.
- **2026-11-16: urban heat's move to 40 m is built in heat's own design**
  (`2026-11-13-urban-heat-pipeline-design.md`), not here. This work builds the reader
  heat will use and leaves heat's numbers alone.
- **2026-11-13: first-run speed is the priority, on laptop links too.** So the bytes
  must drop. A faster server is not enough.
- **Still standing from 2026-11-06:** results fill in as cities run, with no prebuilt
  pack. 2017 to 2022 are not filled, and no comparison across years is added. The
  `legacy_ee` replica stays exactly as it is.

## Goals

1. A city the size of Turin downloads about 0.6 GB for its green index, not 4.4 GB.
2. Building Turin's composite cold takes at most 40 % of the time it takes today on the
   same link: about 2 minutes against 15 at 5 MB/s.
3. The default lands closer to legacy than a 20 m default would, in the seven cities
   where Earth Engine's own run is kept ("Proof", item 1).
4. The parallel-read changes move no number at all: the composite is bit-identical.
5. A block is downloaded once per machine and level, whoever asks for it. This is the
   heat design's goal 4. Heat plans to read the same 40 m red and near-infrared, so after
   green has run, heat finds them in the store.

## Non-goals

- **Giving legacy's exact figures by default.** 40 m is closer to legacy, not equal to
  it: the cloud mask fix and the buffer stay. Legacy's figures are what `legacy_ee` is
  for.
- **A second image source.** Planetary Computer's 10 m pixels are bit-identical to Earth
  Search's, and its smaller copies are not averages.
- **A store of finished results.** Cities are run once each, so it rarely pays.
- **Reading fewer passes.** One pass per 5 days was measured with two rules, and each
  skews one city (see "Measured").
- **Urban heat.** As built today it keeps reading exactly what it reads now. Its own
  design (`2026-11-13-urban-heat-pipeline-design.md`) moves it to the reader built here.
- **Filling past years, comparing years, a prebuilt pack.** Decided on 2026-11-06.
- **Anything under "For later".**

## Anti-goals

Any of these makes the work a failure even if it runs:

- A 40 m pixel that is not the mean of its sixteen 10 m pixels, to rounding, with nothing
  saying so.
- A number that depends on what the store holds, on how many reads run at once, or on
  which pass finished first.
- A `legacy_ee` number that moves, or an urban heat number that moves.
- A new user setting, or a new dependency.
- A first run slower than today's, in any city.

## The design

Two changes, one PR each, in this order. The first changes numbers and is the owner's
decision above. The second changes no number.

### 1. One way to read Sentinel-2

This is step 1 of the heat design, built here because green needs it first.

**What Earth Search holds.** Each 10 m band file (`nir`, `red`) carries smaller copies of
itself at 20, 40, 80 and 160 m. The file says how they were made
(`OVR_RESAMPLING_ALG=AVERAGE` in its tags). The 40 m copy is the mean of the sixteen
10 m pixels, counted from the tile's corner and rounded to a whole digital number: on
three scenes (Turin 2025, Las Palmas 2021, Tallinn 2019, both bands, 262,144 pixels
each) every pixel is within 0.5 of that mean. It is not built from the rounded 20 m
copy, which would be up to 0.75 off. The coarser copies are not exact, because 10,980
pixels do not divide by 8. The 40 m copy has blocks of 512 pixels, so one block is
20.5 km a side.

**The read.** `rasterio.open(href, overview_level=1)` opens the 40 m copy as an image of
its own. One function reads a window of one file at one level, on the file's own pixels,
block by block through the block store.

- **The store key gains the level:** `href|level|row|col`. With no level the key stays as
  it is today, so the 10 m blocks urban heat reads stay valid.
- **The level follows from the grid:** a grid pixel twice the band's own (`gsd` on the
  asset) reads level 0, four times reads level 1.
- **A file that does not declare average copies is refused.** When a level is asked and
  the opened image does not say `AVERAGE`, the read raises an error naming the file. Two
  declarations count: the tag `OVR_RESAMPLING_ALG`, which Earth Search writes, and
  `OVERVIEW_RESAMPLING` under `IMAGE_STRUCTURE`, which GDAL's own COG writer sets. The
  tag is on the image as opened at the level, so checking it costs no request. GDAL's
  declaration is only on the file's main image (checked 2026-11-16), so it is looked up
  with one more open, and only when the tag is absent. Planetary Computer's files carry
  neither. A survey of 238 Earth Search files (eight places on five
  continents, 2018 to 2025, Sentinel-2A, 2B and 2C, baselines 05.00 to 05.11) found the
  tag and the 40 m copy on every one, so the refusal is not expected to fire. The
  refusal, and a file with no such level, must not be retried: today a missing level
  raises `RasterioIOError`, which `read_with_retry` retries five times.
- **No remote warping.** Today a file that does not sit on the grid's pixels is warped
  whole by GDAL: every block is fetched, whatever the cloud mask says, and none reaches
  the store. Here a file is always read on its own pixels, only the blocks that can hold
  a wanted pixel, and the pixels are moved onto the grid in memory. At 40 m this is not
  optional, because of the next point.
- **The scene classification goes through the same function,** at its own 20 m, so a
  rebuild downloads nothing and heat finds it too.

**Tiles do not share one 40 m grid.** Tile corners are multiples of 20 m everywhere, but
not of 40 m: in Las Palmas, Milan and Rome one tile's 40 m pixels sit 20 m off its
neighbour's. So:

- **The grid** is in the CRS most scenes carry, as today, aligned on the 40 m corner
  most scenes in that CRS share. A file's corner is in its `proj:transform`, and its
  offset from a multiple of 40 m is 0 or 20 m each way. On a tie the smaller offsets
  win, east first. `Grid.covering` gains the corner to align on.
- **A tile on those pixels** lands by a slice, as every tile does today.
- **A tile 20 m off** is moved by nearest pixel. Each grid pixel then straddles two or
  four of the tile's pixels equally, so the rule is fixed: it takes the tile pixel that
  holds its north-west quarter.
- **A tile of another UTM zone** is moved by nearest pixel in memory.

### 2. The composite at 40 m

For each tile of a pass, on the tile's own pixels:

- **Clear or not.** A 40 m pixel is clear when all four of its 20 m classes are clear
  (not in `SCL_EXCLUDED`). This is heat's rule. It also settles the swath edge: a pixel
  with a no-data class under it is dropped, however its mean was made. Measured against
  taking one of the four classes: park means move by +0.001 to +0.002, and the median
  pixel keeps 99 of 100 clear observations.
- **Then moved onto the grid,** mask and bands the same way, so a pixel's mask always
  belongs to its values.
- **Which tile, and which blocks:** as today. The tile that sees most of the grid clear
  goes first, later tiles add only pixels not yet seen, and a band block is read only
  when it can hold such a pixel.
- **NDVI** comes from the mean reflectances of the 40 m pixel.

Unchanged: one observation per pass, the mean over passes with its count, the buffered
extent, the zonal statistics (coverage-weighted means over valid pixels, exactextract),
and every observation the loader writes.

**The loader.** `GreennessLoaderParams.resolution_m` defaults to `40.0`. It stays a
loader parameter, not a setting; `10` and `20` still work, through the same reader. Only
`reviewed` composites get a new key. `RECIPE_VERSION` is one constant for both profiles
today, so moving it would make every `legacy_ee` project download its year again for
identical numbers: the `reviewed` recipe is versioned on its own.

**Urban heat, until its own design lands,** keeps today's read path (`index_pass` on its
10 m grid, remote warp included), so its numbers do not move. That leaves two read paths
for a while. Heat's design removes the old one.

### 3. Keep every read busy

Three changes to code that green and urban heat share. None changes a value. At 40 m
they matter more than before, because the bytes are small and the round trips are what
is left: Turin makes 620 classification reads and about 870 band reads.

- **A slow pass no longer stops the others.** `build_composite` adds passes in order, so
  the sums are the same every run, and today it starts a new pass only when the oldest
  has been added. It will start a new pass whenever a read is free, and hold finished
  passes until their turn. A finished pass waiting costs 9 bytes a pixel for each of its
  layers (green has one, urban heat two) against 62 for one being read, and the number
  waiting is capped, so the memory rule
  (`_concurrent_reads`) counts both and the 8 GiB budget holds. Measured on Turin at
  20 m with no cap: 95 s to 66 s, bit-identical.
- **The red and near-infrared files of a tile are read together,** not one after the
  other.
- **The scene classifications of a pass's tiles are read together.**

The existing unit test `test_a_slow_scene_holds_back_what_is_read_next` pins today's
rule. It is rewritten to pin the new one: passes are added in order, and no more than the
cap wait.

### 4. What an existing project sees

- Its next run rebuilds the green index once and downloads the 40 m blocks. The 10 m
  blocks already in the store are not used again by green and leave as the store fills.
- Its green values move, as measured against today's 10 m: parks by about −0.03 on
  average and parks of 1 to 2 ha by −0.04 to −0.05, because the street around a small
  park is averaged into it, as it was in legacy. One or two parks per city change their
  green flag. City green cover moved by −0.6 points in Las Palmas and +4.3 in Turin.
- The run details show `resolution_m: 40` and the new recipe version.
- A `legacy_ee` project sees nothing: same key, same composite, no download.
- Urban heat re-derives once after each PR, because the shared image code is part of
  its code identity. Its composites are found in the cache, so it downloads nothing.
  The same holds for green after the second PR.

### What fails, and how

| Failure | Behaviour |
| ------- | --------- |
| Earth Search search fails | As today: the apply fails before a run opens. |
| A read fails after its retries | As today: the step fails with a warning (`required=False`), earlier results stay, the next run tries again. Blocks already stored are kept. |
| A file has no 40 m copy, or one that is not declared an average | The read raises once, and the step fails as above. Never a silent stand-in. |
| The block store cannot be read or written | A miss, as today. |
| Abort | Between passes, as today. |

## Proof

Each is a measurement to run before the work is called done.

1. **Closer to legacy than 20 m.** `tests/fixtures/legacy_ee` holds Earth Engine's own
   2025 run for seven cities (Las Palmas, Olomouc, Wellington, Tallinn, Santo Domingo,
   Copenhagen, Djibouti): legacy's region, its parks, its raster and its green parks.
   For each city build the default at 40 m and at 20 m, and compare parks of at least
   1 ha with legacy's own values. The rule, fixed now: in every city the median absolute
   difference from legacy is smaller at 40 m than at 20 m, and no more parks differ from
   legacy's green flag. A city that breaks the rule goes to the owner with its numbers
   before merge. The table goes into `METHODOLOGY_DECISIONS.md`.

   **Run on 2026-11-16, and decided by the owner the same day.** The gap is smaller at
   40 m in all seven cities. Olomouc broke the flag rule by one park: `aos_id` 821,
   120 ha, half lake, whose mean is 0.1792 in legacy, 0.1987 at 20 m (0.0013 under the
   line) and 0.2161 at 40 m. Over the seven cities 12 flags differ from legacy at 20 m
   and 10 at 40 m. The owner accepted 40 m: the gap rule stays per city, the flags are
   counted over the seven cities together, and the park is named in the method note.
2. **No surprise against 10 m.** Las Palmas, on the fixture's own 34 parks, 40 m against
   10 m: a mean shift between −0.051 and −0.021, and at most five green flags changed.
   The test harness gave −0.036 and three. This is a check for mistakes in the build,
   not a choice: the shift itself was accepted on 2026-11-16.
3. **The 40 m read is the pixels.** On one live scene, every pixel of a block read at
   level 1 is within 0.5 of the 4 × 4 mean of the 10 m pixels. A unit test does the same
   on a small file, and another shows a file with neither declaration is refused, once.
   A plain two-level build makes the 40 m copy from the rounded 20 m copy, up to 1 off,
   so the test file uses digital numbers whose means are whole at both levels.
4. **The mask rule.** Unit tests: a 40 m pixel with one cloudy class under it is not an
   observation, and nor is one with a no-data class under it.
5. **Tiles off the grid.** Unit tests: a tile 20 m off lands by the north-west rule, and
   a tile of another zone lands by nearest pixel, mask and values together. Live, on
   the fixture regions, which were checked against the catalogue on 2026-11-16: Olomouc
   and Djibouti (two and four 40 m corners in one zone, each a tie), Wellington and
   Tallinn (two UTM zones each) build, and every pixel of the region has an
   observation. The fixture regions of Las Palmas and Copenhagen sit on one tile corner
   in one zone, so they do not test this.
6. **The store.** A unit test reads the same block position at 10 m and at 40 m through
   one store and gets each its own pixels. A second build over the same place downloads
   no band block and no classification block.
7. **Urban heat does not move.** Its composite is bit-identical before and after each
   PR.
8. **Change 3 moves nothing.** Before and after it, the green composites of Las Palmas
   and of Tallinn (two zones) are bit-identical. A unit test finishes passes out of
   order and gets the same bytes.
9. **Speed.** Cold, 2025, Las Palmas and a city of Turin's size, each beside a 10 m run
   of today's code in the same hour, because the link moves. The bars are ratios, so the
   exact boundary does not matter: the fixture's region for Las Palmas, and Turin's
   municipal boundary with the app's default buffer. What is timed is the composite build, not
   the search or the zonal statistics. Bytes are bytes on the wire, counted from the
   blocks read and the sizes each file records for them (the store holds them
   uncompressed, so its size is not the measure). The work passes when the 40 m run
   downloads at most a fifth of the 10 m run's bytes and, after the second PR, takes at
   most 40 % of its time. Rome's municipality is measured the same way and recorded,
   with no bar: its full run has not been measured at any level below 10 m. All of it goes into
   `CACHING.md` with the link speed of the day.
   Measured 2026-11-17: Turin took 17 % to 22 % of its 10 m time. Las Palmas took 47 %,
   36 % and 31 % in three pairs on the second PR, and 20 %, 29 % and 33 % in three
   more once its reads kept their connections (a third PR). Rome at 10 m is not run.
10. **`legacy_ee` is untouched.** Its unit tests pass unchanged.

## Tests and documents

- Tier 1+2+3 with each PR, reusing `tests/_support/sentinel2`, so nothing needs the
  network. Today its files have no smaller copies, no `gsd` and no tag, its scene
  classification is written at 10 m with the bands' shape, and every item sits on one
  corner. It is extended to write average copies, to set the tag by hand, to write the
  classification at 20 m, and to make a tile 20 m off and a tile of another zone. The
  heat and `legacy_ee` tests share these files and must keep passing. Live checks stay behind
  `GHSCI_NET_TESTS=1`.
- `docs/architecture/specs/loaders/greenness.md` in the first PR
  (`tests/unit/test_loader_spec_parity.py` enforces it): the `resolution_m` row, step 3
  of section 4 (grid, mask rule, off-grid tiles), and section 7, where "10 m" becomes
  "40 m" and the two "Planned" rows (Planetary Computer for 2022, block-wise composite)
  are removed with a line saying why.
- ADR 0019: the `reviewed` profile's "10 m pixels with coverage-weighted means" becomes
  40 m, with a dated note of this decision. Legacy's defect was taking one 40 m value
  every 50 m; coverage weights over every 40 m pixel are the fix, and the level is now
  legacy's.
- `METHODOLOGY_DECISIONS.md` (what we do, why 40 m, both proof tables, the mask rule,
  the off-grid tiles, and the corrected line on legacy's 50 m grid), `CACHING.md` (the
  key, no remote warp, the 10 m figures for Chivasso and Florence beside the new
  timings), and the changelog.
- The comments that state 10 m figures: `_BLOCK_STORE_BYTES` in `imagery/read.py`,
  `_concurrent_reads` in `imagery/composite.py` and its test in
  `tests/unit/test_imagery_composite.py`, the module docstring of `greenness.py`.
- The heat design's table "In step with the green index" still says green is "10 m
  today, 20 m proposed". It belongs to the heat work and is not edited here.
- `/codex:adversarial-review` before each merge, as the project requires.

## Measured

Kept so nobody has to measure it again. Cold runs, 2025, nothing cached, one laptop, link
at 24 to 29 MB/s unless said. "Parks" are open spaces of at least 1 ha. The 40 m runs
came from a test harness that warped off-grid tiles with GDAL, so they are close to this
design, not equal to it. The cities are projects on the author's machine, not in the
repository: each one's buffered region for the composite, and its own open spaces, as
ingested in November 2026 (Las Palmas `01a1110f`, Turin `dfc6130a`, Rome `97924f7c`).
Only the comparisons with Earth Engine's Las Palmas run use the fixture's parks.

**Time and bytes of one composite**

| City (buffered area, passes) | 10 m | 20 m | 40 m |
| ---- | ---- | ---- | ---- |
| Las Palmas (156 km², 98) | 97 s, 1.7 GB | 38 s, 0.5 GB | 26 to 29 s, under 0.2 GB |
| Turin (231 km², 179) | 183 s, 4.4 GB | 95 to 111 s, 1.2 GB | 86 s, 0.47 GB |

- Las Palmas at 40 m counted 80 MB for the half of its tiles on the grid; the other half
  was warped and not counted.
- From Planetary Computer, 10 m took 48 s (Las Palmas) and 129 s for 3.8 GB (Turin).
- The same Las Palmas 10 m run took 459 s when the link fell to about 4 MB/s.

**The default against legacy, parks of at least 1 ha (default minus legacy)**

| | 10 m | 20 m | 40 m | 40 m, all-four mask |
| -- | ---- | ---- | ---- | ---- |
| Las Palmas, against Earth Engine's own run (31 parks, 18 green): mean | +0.084 | +0.076 | +0.044 | +0.046 |
| Las Palmas: median absolute difference | 0.068 | 0.063 | 0.041 | 0.042 |
| Las Palmas: parks the default calls green | 24 | 24 | 21 | 21 |
| Turin, against the replica (170 parks, 160 green): mean | +0.046 | +0.038 | +0.018 | +0.019 |
| Turin: median absolute difference | 0.040 | 0.033 | 0.022 | 0.023 |
| Turin: parks whose green flag differs | 3 | 2 | 1 | 2 |

Turin has no Earth Engine run, so legacy there is the `legacy_ee` replica built for this
check (383 s for 619 scenes: it reads 10 m and averages to 40 m itself). Pixel size is
about half of the gap between the 10 m default and legacy. The rest is what `reviewed`
fixes on purpose, mostly the cloud mask.

**20 m and 40 m against 10 m, parks (Las Palmas / Turin)**

| | 20 m | 40 m, all-four mask |
| -- | ---- | ---- |
| Mean shift | −0.007 / −0.009 | −0.031 / −0.027 |
| Parks of 1 to 2 ha | −0.010 / −0.013 | −0.047 / −0.038 |
| Parks over 5 ha | 0.000 / −0.003 | +0.001 / −0.008 |
| 95th percentile, absolute | 0.020 / 0.026 | 0.11 / 0.07 |
| `ndvi_green` flips | 0 of 37 / 1 of 238 | 2 of 37 / 1 of 238 |
| Region green cover, points | −0.3 / +1.4 | −0.6 / +4.3 |

**The two sources**

- 10 m composites from Planetary Computer and Earth Search are bit-identical (Las Palmas,
  Turin).
- Earth Search's 20 m copy is the 2 × 2 mean (mean difference 0.25 digital numbers, which
  is rounding). Planetary Computer's is not, and its 20 m NDVI differs from Earth Search's
  by a median of 0.011 per pixel.
- At a swath edge, on two Turin scenes of 2025-06-06, no 20 m pixel had only some of its
  10 m pixels with data, and the empty ones read 0.

**One pass per 5 days, against every pass, parks at 10 m**

| Rule | Las Palmas | Turin |
| ---- | ---------- | ----- |
| Clearest pass of each window | +0.010, green cover +1.9 points | −0.001 |
| First pass of each window | +0.003 | −0.026, green cover −0.9 points |

**Where a build spends its time (2026-11-14, at 20 m)**

- Turin, 32 reads allowed: 620 classification reads at about 1 s, 888 band reads at about
  1.5 s for 3,448 blocks. About 20 of the 32 reads are busy. At 40 m the same reads fetch
  1,822 blocks.
- Turin, exact changes, each bit-identical to the plain run: no waiting on slow passes
  95 s to 66 s. Reading a band's blocks in one request 95 s to 84 s.
- Rome (two UTM zones, 16 reads allowed by memory at 20 m), 24 of its 169 passes: plain
  88 s; no waiting 66 s; plus reads of the other zone's tiles limited to what the mask
  needs 57 s; plus bands and classifications read together 43 s.
- A tile of the other UTM zone, warped whole by GDAL, takes 3.9 s a band against 4.5 s
  for a tile read block by block. Warping is not what keeps Rome slow. Blocks fetched one
  at a time, idle reads and the memory limit are.
- A GDAL warp of a window does not pick exactly the pixels a warp of the whole grid
  picks: 1.8 % of Rome's pixels changed. So remote warps cannot be made mask-aware
  without moving numbers, which is one more reason to read on the file's own pixels.

## For later

- **The legacy replica from the stored 40 m copy.** `legacy_ee` downloads 10 m and
  averages to 40 m itself, about 16 times the bytes it needs. The owner set this aside on
  2026-11-13.
- **Tiles 20 m off, rebuilt from their 20 m copy.** A 40 m pixel on the home grid is
  exactly four of the other tile's 20 m pixels, so averaging those would remove the 20 m
  shift. It costs four times the bytes for those tiles. Worth it only if the shift shows
  in "Proof", item 1.
- **One request for all of a band's blocks.** Rejected at 20 m: on Rome it read 33 %
  more blocks than needed.
- **Starting green's download beside the rest of the chain.** The composite needs only
  the region and the scene list, yet it waits for open spaces, late in the chain. The
  orchestrator already runs downloads beside the chain (`prefetch_source`), but only once
  all of a loader's upstreams are done.
- **Saying when a year has scenes missing** ("5 of 58 scenes"). It needed the second
  catalogue to know the 58. A small piece of work of its own.
- **Filling past years.** Not planned. Earth Search holds scenes reprocessed at baseline
  05.00 or later; Planetary Computer holds most of what it lacks, in part in older
  processing (Milan 2022 could go from 5 scenes to 58). Measured on one 10 km block of
  2021, as 100 m means over land:

  | What differs | City | Median change | 95th percentile | Largest | Crossing 0.2 |
  | ------------ | ---- | ------------- | --------------- | ------- | ------------ |
  | Every scene in older processing, against the same scenes reprocessed | Milan | 0.0070 | 0.0202 | 0.1002 | 2.07 % |
  | | Las Palmas | 0.0060 | 0.0268 | 0.0733 | 2.49 % |
  | No January, June, July or September, against the complete year | Milan | 0.0076 | 0.0761 | 0.1660 | 1.50 % |
  | | Las Palmas | 0.0050 | 0.0213 | 0.0507 | 1.84 % |

  Processing alone shifts a year by a median of +0.003 to +0.006, which is why a
  difference between two years is not automatically a real change. Three traps wait for
  whoever fills: a scene taken from Planetary Computer alone needs `offset = -0.1` from
  baseline 04.00, because its items declare none; 2022 and 2023 hold both versions of a
  scene, so keep one per scene key; `s2:datatake_id` ends in the baseline, so one pass
  built from both catalogues would count as two.

## Calls the author made, not yet agreed by the owner

- The grid sits on the 40 m corner most scenes share, and a tile 20 m off is moved by
  the north-west rule. The heat design says "the home tile"; this is the same idea
  without needing tile names.
- A 40 m pixel is clear only when all four classes under it are. Heat's rule; measured
  effect +0.001 to +0.002.
- The scene classification goes through the block store.
- The rule in "Proof", item 1, and the bounds in item 2.
- The speed bars are ratios to a 10 m run of the same hour, not seconds.
- A file whose copies are not declared averages is refused, not read anyway.
- `legacy_ee` composites keep their key, so the recipe version is split by profile.
- `resolution_m` stays a loader parameter with default 40. No setting is added.
- Reads allowed at once stay at 32, measured again after change 3.
- Two PRs: the reader and 40 m first, then the parallel reads.
- The design and plan of 2026-11-06 are deleted once this one is approved.

## Left to the builder

- The shape of the read function, and whether `index_pass` grows a second path or a
  sibling for the time urban heat stays on the old one.
- How a block is judged able to hold a wanted pixel for a tile off the grid. The bounding
  box of the wanted pixels, in the tile's own pixels, is enough.
- The cap on finished passes waiting, and how `_concurrent_reads` counts them.
- Where the small pool for a pass's own reads lives, and its size.
- Whether the band's pixel size comes from `gsd` or from `proj:transform`.
