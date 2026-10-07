# 2. Phase 0 decision record — canonical population analysis grid (`g1`)

- **Status:** **Accepted** — signed 2026-07-27. The Phase 0 gate is closed: Track B / Phase 2 canonical-grid work may proceed against the definition and tolerances below.
- **Date:** 2026-07-27 (rev 2 after adversarial review; signed at rev 2)
- **Deciders:** Rossano (owner)
- **Scope:** closes D-CRS, D-AREA, D-GRAIN, the exact `g1` definition, the conservation partition, and the numerical-tolerance table
- **Plan:** `~/.claude/plans/revfiew-this-plan-yes-deep-clarke.md` §17 (Phase 0), §9.2, §21
- **Does not decide:** D-GLOBAL, D-DENSITY, D-XPROD beyond the MVP rule, continental grains (Phases 3–5)

**What signing commits.** `g1` is now frozen: its geometry determines `grid_id`, which
determines every `record_ref`, `cell_key` and feature UUID written under it. Before the first
production apply this is cheap to revisit (edit one line, re-run tests); afterwards, changing
it orphans every stored cell and forces a re-ingest, indicator recompute and scenario
re-point. The tolerance table is likewise frozen as golden-test constants
(`tests/unit/test_phase0_grid_decision_record.py`), and a PROJ / PROJ-data / GDAL / rasterio /
exactextract bump that moves any of them fails the suite — which is the signal to re-measure
and **re-sign**, not to loosen a constant.

**Accepted with one open judgement call.** 100 m is settled as the *allocation* grain by
measurement (native GHS-POP lattice → exact integer block-sum, zero resampling). It is
**not** settled as the *reporting and weighting* grain: the nearest MAUP evidence puts
250–300 m already inside the insensitive regime for population-weighted access indicators, so
100 m is buying provenance and future-proofing rather than demonstrable accuracy. That is a
sound reason, and it is recorded here as the reason — but it means a future move to a coarser
reporting grain is a *product* decision, not a correction. The two measurements that would
settle it (population share of populated cells containing zero sample points at 100 m vs
250/300 m, across cities of contrasting urban form; and the resulting indicator deltas)
remain unmade and are **not** blockers for Phase 2.

## Context

Track A (parity-preserving acceleration of the product-native `raster_pixels` mode) is
complete: byte-identical to the scalar reference, 1.84× faster, raster-side peak memory
33.1 MB → 4.1 MB. **Track B** introduces an opt-in canonical equal-area lattice of record.

Track B cannot start until the lattice is *exactly* defined and the tolerances gating its
correctness are *actual numbers*. Every number here is measured on the repo's real GHS-POP
tile (`src/ghsci/loaders/data/las_palmas_ghs_pop_e2020_r2022a.tif`, ESRI:54009, 100 m,
10000×10000, `nodata=-200.0`, 256×256 internal tiles).

**Revision 2** follows an adversarial review that found five substantive defects in rev 1,
all since re-measured and corrected here: a conservation-partition **reference-rule** error
that made the headline tolerance meaningless on realistic partitions; an unmeasured row 6;
a tautological "oracle"; a dimensionally incoherent row 7; and two live code bugs
(bounding-box instead of ellipse domain; `grid_id` hashing non-geometry fields). What
survived unchanged is the *direction*: Mollweide, 100 m, per-cell geodesic area.

## Decisions

### D-CRS — canonical CRS = **World Mollweide, ESRI:54009** (CLOSED)

**Measured justification — congruence, and only congruence.** GHS-POP R2022A ships natively
in ESRI:54009 at 100 m with tile origin `(-2041000, 4000000)`; `-2041000/100 = -20410` and
`4000000/100 = 40000` are exact integers, so a lattice anchored at the CRS origin is exactly
congruent and allocation is an integer block-sum with zero resampling.

**The rejection of EASE-Grid 2.0 (EPSG:6933) is restated — rev 1 had it backwards.** EASE-2
is *better* on the two properties rev 1 claimed to be selecting for. Measured, nominal 100 m
cell, geodesic ground footprint:

| city | lat | **Mollweide** E–W × N–S | shear° | area m² | **EASE-2** E–W × N–S | area m² |
|---|---:|---:|---:|---:|---:|---:|
| Quito | −0.18 | 111.1 × 89.4 | 0.2 | 9933.1 | 115.4 × 86.7 | **10000.0** |
| Las Palmas | 28.12 | 106.0 × 94.3 | 4.5 | 9962.7 | 101.8 × 98.2 | **10000.0** |
| Melbourne | −37.81 | 101.7 × 137.0 | 44.2 | 9983.2 | 91.3 × 109.6 | **10000.0** |
| Auckland | −36.85 | 102.2 × 148.6 | 48.9 | 9981.1 | 92.4 × 108.2 | **10000.0** |
| Anchorage | 61.22 | 84.9 × 209.9 | 55.7 | 10036.0 | 55.7 × 179.6 | **10000.0** |
| Tromsø | 69.65 | 75.6 × 135.6 | 11.3 | 10051.0 | 40.2 × 248.5 | **10000.0** |

EASE-2 is exactly equal-area on the WGS84 ellipsoid (10000.0 m² at every probe, vs
Mollweide's 9933–10051 range) and is shear-free by construction (columns are true meridians).
Mollweide is equal-area only on an authalic **sphere**, and shears up to ~56°.

**So the correct — and only — ground for choosing Mollweide is congruence with GHS-POP.**
Adopting EASE-2 would convert every allocation from an exact integer block-sum into an
off-frame resampling problem, with the per-cell allocation ambiguity that entails. That is a
real trade, not a free win: we are accepting up to ~1.2 % area error and large shape shear in
exchange for exactness against the primary population product. *(Note: EASE-2 is not
uniformly better on shape either — at Tromsø its 40.2 × 248.5 footprint is a 6.2:1 aspect
against Mollweide's 1.8:1.)* Revisit only by minting a new `grid_id`.

### Grain is **nominal, not ground** (new in rev 2)

A "100 m cell" is 100 m **in the projection**, not on the ground. Even at the best case
(central meridian, equator) the parallel-scale factor 2√2/π = 0.9003 makes the cell ~11 % too
wide and ~10 % too short; away from the central meridian it shears heavily (table above).

Consequences, binding:
- **Do not describe the output as "100 m ground resolution"** in methods text or publications.
  Say: *"100 m in the canonical accounting lattice; ground footprint varies ~76–255 m by
  latitude and longitude"* (measured tail: Anadyr 81.3 × 254.4 m, aspect 0.32 — high-latitude
  cities are in scope for a 1000-city platform).
- **Never use cell dimensions as a distance proxy** (no "cells within N of X" as a metric
  radius, no cell-count-based distance). Distances are network or geodesic, always.
- Emit per-city `ground_ew_m` / `ground_ns_m` / column azimuth as diagnostics so the
  distortion is auditable rather than invisible.

### Buffering and every distance operation happen in a **geodesic or local metric CRS** (new)

The conservation partition references a "buffered acquisition region". That buffer, and every
other distance operation, is computed in a geodesic metric or a local projected CRS
appropriate to the AOI — **never in Mollweide metres**, where a nominal 1600 m buffer is
anisotropic and systematically undersized (measured: Anchorage 1358 m E–W vs 3360 m N–S;
Tromsø 1209 m E–W). An undersized buffer under-corrects edge effects for exactly the
15-minute-city indicators the platform exists to compute. Only the *result* is intersected
against the `g1` lattice. Regression test required at a high-latitude city.

### D-AREA — authoritative area surface = **WGS84 ellipsoidal (geodesic)** (CONFIRMED)

`area_km2` and `analysis_region_overlap_fraction` stay WGS84 geodesic. The equal-area lattice
is an allocation convenience, not an area authority.

> **Amended 2026-10-07.** The geodesic area share is now `analysis_region_area_fraction`
> (membership: the containment edge). `analysis_region_overlap_fraction`, the weight every
> regional population number uses, is the share of the cell's *population* inside the
> region, measured on the source pixels: the area share assumed the people were spread
> evenly over the cell, which at the coarser levels put a coastal city's people in the sea
> (Las Palmas -11.9% at 1000 m). For a cell that is one source pixel the two coincide.
> `area_km2` is unchanged. See `docs/architecture/POPULATION_SOURCES.md`.

**"Every cell is 0.01 km²" is false** — measured WGS84 geodesic area of a 100 m Mollweide
cell varies **1.23 %** across latitude (0.009933 km² at the equator → 0.010056 km² at 72.8°).
Area stays per-cell.

**Row memoisation along a Mollweide row is NOT approved — for any path** (rev 2 change).
Rev 1 permitted it for Track B under `rtol=1e-8` against a measured 2.79e-09. That headroom
was an artefact of sampling: the spread scales with |x| and the measurement covered only ~28 %
of the domain; sampled to the limb it reaches ~9.7e-09 (a 1.03× margin), and it also varies
with the densification length, which appeared only in the test and nowhere in this record.
Since the saving is a cache of one cheap geodesic call, the decision is simply: **compute
area per cell everywhere.** No tolerance in this record now depends on how densely something
was sampled.

*(Mechanism, retained for the reader: along a row the latitude band and edge widths are
identical, so area is geometrically invariant — Mollweide is equal-area. The cell is sheared
and translated in longitude as |x| grows, so the densified vertex set differs and geodesic
integration rounds differently: ~2.7e-11 km² ≈ 27 mm² on a 10,000 m² cell. Physically
nothing, but it moves the stamped `area_km2` float, which the SCD-2 layer byte-compares.)*

### D-GRAIN — canonical grain = **100 m** for the city-scale MVP (CONFIRMED)

Matches GHS-POP native resolution. **Note the testing consequence:** at 100 m over a 100 m
source, *k = 1*, so the aligned "block-sum" is a copy and tolerance rows 1 and 3 are
structurally trivial for the MVP. The `k ∈ {2,5,10}` measurements are retained as
**pre-validation of the deferred 200 m / 500 m / 1 km grains**, not as MVP gates.

**Deferred grains must NEST in the source pixel: 200 m / 500 m / 1 km — NOT 250 m.**
`congruence()` requires an integer resolution ratio, and 250/100 = 2.5, so a 250 m
`grid_id` would route *every* GHS-POP allocation down the fractional off-frame path —
defeating the only reason D-CRS chose Mollweide. (1 km also matches GHSL's own 1 km
product.) Each deferred grain still needs its own measured cell-count and
write-throughput benchmark before use.

### The exact `g1` definition

```
grid_id           = full sha256 of the canonicalised GEOMETRY block only:
                      { crs authority code, cell_size, origin_x, origin_y, axis_convention }
                    schema_version / version are NOT hashed (see below)
crs               = ESRI:54009            # authority code or PROJJSON; never raw WKT
cell_size_m       = 100.0                 # dx = dy; NOMINAL (projected), not ground
origin_x_m        = 0.0                   # lattice anchored at the CRS origin
origin_y_m        = 0.0
axis_convention   = x east-positive, y north-positive; row SOUTHWARD, col EASTWARD
col_index         = floor((x - origin_x_m) / cell_size_m)
row_index         = floor((origin_y_m - y) / cell_size_m)
cell_bounds(r,c)  = minx = origin_x_m + c*100,  maxx = minx + 100
                    maxy = origin_y_m - r*100,  miny = maxy - 100
quantisation      = snap x,y to integer NANOMETRES before floor()  (see below)
valid_domain      = the inscribed ELLIPSE (NOT a bounding box):
                      (x/18040095.6961)^2 + (y/9020047.8481)^2 <= 1,  R = 6378137.0
                    tested on ALL FOUR corners of a cell
```

- **`grid_id` hashes geometry only.** Rev 1 hashed `schema_version`/`version`, contradicting
  its own "geometry only" claim: a routine schema bump would have re-keyed every
  geometrically identical cell, invalidating scenario deltas (which carry
  `source_record_ref` by value), cached tiles and stored indicator joins. Now excluded and
  test-locked.
- **The domain is an ellipse, not a box.** Rev 1's box predicate accepted `(12e6, 7e6)` and
  `(17e6, 8e6)` — both inverse-project to `(inf, inf)`. Corrected and test-locked.
- **Global cell count at 100 m is 5.112×10¹⁰** (ellipse), not the 6.5×10¹⁰ rev 1 quoted from
  the bounding box. Only AOI cells are ever materialised.
- **The lattice does not tile its own domain** (`XMAX/100 = 180400.956961` is not an integer),
  so the outermost cells straddle the limb. Rule: a cell not wholly inside the ellipse is
  **excluded and recorded as a diagnostic**.
- **Antimeridian:** for the MVP, an AOI whose geometry crosses ±180° is **rejected with a
  clear error**. Mollweide's limb makes silent wrap-around the worse failure.
- **Indices are signed** (GHS-POP tile at `col=-20410`, `row=-40000`). *Why not anchor at the
  domain corner so indices are ≥0?* The domain half-extents are not whole multiples of the
  cell size, so a corner-anchored lattice lands **95.70 m / 47.85 m** off GHS-POP's grid,
  destroying the block-sum. Signed indices buy zero-resampling congruence.
- **`record_ref` = `g{grid_id}_{row}_{col}`** (full digest); `cell_key` = `{grid_id}:{row}:{col}`.
- **Coordinates are quantised to integer nanometres before `floor()`.** `floor` is
  discontinuous at every cell boundary, so a coordinate 2 ULP low lands in the *previous*
  cell: measured, a 54009→4326→54009 round trip turns `500000.0` into `499999.99999999994`
  and flips `col` 5000 → 4999. No tolerance protects a discontinuous function; the input
  must be snapped. A nanometre is ~11 orders below the cell size, so the snap can only
  repair round-trip noise, never move a real point across a boundary.

### Conservation partition — the reference rule (rev 2: this was the critical defect)

> **Partition:** every emitted `g1` cell whose geometry intersects the buffered acquisition
> region. Buffer-intersecting cells are included. NoData excluded identically on both sides.
> An extent shortfall on an analysis-participating cell **raises** (it is a provisioning
> failure, not a partial value) and is excluded from the comparison.
>
> **Reference estimator — MUST match the estimator under test:**
> - **Pixel-aligned partition boundary** (the aligned path): centre-based and area-weighted
>   references are identical, because every coverage fraction is exactly 0.0 or 1.0. Either
>   may be used; assert the alignment precondition.
> - **Otherwise (any off-frame path): area-weighted.** The reference is the coverage-weighted
>   sum over the union polygon, computed with the same estimator as the cells.

**Why this matters — measured.** Rev 1 specified a centre-based reference unconditionally. On
a partition that *contains* the raster (rev 1's own test) that is harmless, because every
pixel is both fully allocated and fully counted. On a realistic **interior** partition — a
buffered AOI whose boundary cuts through populated raster — a boundary pixel contributes
100 % to a centre-based reference but only its coverage fraction to the cells:

| reference rule | interior 40×40 km partition | vs `rtol=1e-7` |
|---|---:|---|
| centre-based (rev 1) | **4.339e-03** — 1,333.65 people misallocated | fails by 43,388× |
| **area-weighted (rev 2)** | **5.007e-09** | passes, ~20× headroom |

The defect was never the tolerance; it was comparing two *different estimators* and calling
the difference a conservation error.

**Global conservation is not sufficient on its own.** It is invariant under misplacement — a
whole-lattice shift conserves the total exactly. Required alongside it:
- **per-zone residuals** (row 6), and
- a **per-cell oracle**: compare every emitted cell against `exactextract` in L∞ **people**.
  This is the only check that catches a swap or shift, and it is cheap.

### Numerical tolerance table (measured; rev 2)

Form: `abs_error <= atol + rtol * |reference|`, float64. **The `measured` column now states
its units** — rev 1 silently mixed absolute and relative values under an absolute header,
which would let a maintainer compare the wrong quantity after a PROJ bump.

| # | Comparison | Scope | **Measured** | atol | rtol |
|---|---|---|---|---:|---:|
| 1 | Aligned block-sum vs `math.fsum` | per-cell | 0.0 (abs, people) | 1e-9 | 1e-12 |
| 2 | Aligned global accumulation | global | 1.16e-10 people ≡ 1.47e-16 rel (= 1 ULP) | 1e-6 | **1e-10** |
| 3 | Co-registration **sanity check** vs `exactextract` | per-cell | 0.0 (abs, people) | 1e-9 | 1e-12 |
| 4 | Off-frame conservation, **interior** partition, area-weighted ref | global | **5.007e-09 rel** | 1e-6 | 1e-7 |
| 5 | Off-frame conservation, cross-CRS | global | 1.39e-09 rel (6933→54009, harness); **2.18e-09 rel** (EPSG:4326 → `g1`, **through the loader**) | 1e-6 | 1e-7 |
| 6 | **Per-zone** conservation, area-weighted ref | per-zone (10 km) | **4.975e-09 rel** (worst of 3 populated zones) | 1e-6 | 1e-7 |
| 7a | Coordinate comparisons | geometric | — | 1e-6 · `cell_size_m` (0.1 mm @ 100 m) | — |
| 7b | Geodesic **area** comparisons | geometric | — | — | **1e-8** |
| 8 | *(row memoisation)* | — | **withdrawn — not approved on any path** | — | — |
| 9 | **Per-cell off-frame oracle** vs an independent (shapely) coverage computation | per-cell, L∞ | **8.11e-05 people** (3.02e-08 rel on a 2685-person cell) | **1e-3 people** | — |

Notes that are part of the contract:

- **Row 2 — the reduction algorithm is specified, not incidental.** `rtol=1e-12` pinned an
  artefact of numpy's pairwise reduction. Naive sequential accumulation over the same tile
  measures 6.54e-12 — already over that gate — and the error grows superlinearly with N.
  Therefore: **global accumulation MUST use pairwise or compensated (Kahan/Neumaier)
  summation; naive sequential accumulation is prohibited**, and the gate is relaxed to
  `rtol=1e-10` so a legitimate compensated-but-not-bit-identical path does not flake.
- **Row 3 is a definitional identity, not an oracle.** On a co-registered source every
  `exactextract` coverage fraction is exactly 0.0 or 1.0, so it degenerates to the same block
  sum being tested; "bit-exact" was the only possible outcome and it exercises no allocation
  logic. Kept as a cheap co-registration sanity check, and explicitly **not** counted as
  independent validation. The check that carries weight is the off-frame per-cell oracle above.
- **Row 6 has its own measurement** — rev 1's `(adopt #4)` was unmeasured, and a global
  relative residual cannot be inherited by a sub-scope (numerator scales with perimeter,
  denominator with area). Measured at zone scope under the corrected reference rule it is
  fp-scale.
- **Rows 4 and 9 are now measured through the LOADER, not only in the record's own
  harness.** The Phase 2 off-frame path (`allocate_off_frame` →
  `grid_method="canonical"`) was measured on the shipped GHS-POP tile rewritten 30 m off
  `g1`'s phase — same CRS, same 100 m grain, real population, congruence failing on
  exactly one clause. Over a 160 × 160 cell interior AOI (25,921 emitted cells,
  58,520.34 people):

  | | measured through the loader | gate |
  |---|---:|---:|
  | row 4 — conservation vs area-weighted reference | **5.84e-15 rel** | 1e-7 |
  | row 9 — worst per-cell vs independent shapely coverage | **3.65e-05 people** | 1e-3 |
  | *(mutation)* one-cell lattice shift, worst cell | 4.61e+03 people | — |

  Separation between the row-9 agreement and the shift it must catch is **1.26e+08**. The
  30 m offset is deliberate rather than a half pixel: it gives asymmetric 0.7/0.3 coverage
  fractions per axis, so an implementation that transposed the axes or assumed 0.5 cannot
  pass by symmetry.
- **Row 5 (cross-CRS) is now measured through the LOADER** (rev 3). Until then a
  WorldPop-style geographic source had never been run end to end, and *every* off-frame
  fixture in the suite shared `g1`'s CRS — so `allocate_off_frame`'s reprojection into the
  raster plane was the identity, `shapely.segmentize` was a no-op on the result, and
  deleting both outright left all 58 tests green. The planar-degree coverage ratios were
  argued and unit-checked, never exercised.

  Measured on a WorldPop-shaped EPSG:4326 count raster (3 arcsec ≡ 1/1200°, origin snapped
  to the graticule, resampled real GHS-POP values, an interior NoData rectangle) over a
  486-cell AOI holding 63,833.65 people at ~26.6°N:

  | | measured through the loader | gate |
  |---|---:|---:|
  | row 5 — conservation vs area-weighted reference | **2.18e-09 rel** | 1e-7 |
  | row 9 — worst per-cell vs converged shapely coverage | **1.24e-04 people** (3.55e-08 rel) | 1e-3 |

  A 100 m `g1` cell covers **1.30** source pixels here (0.20 at the AOI edge), against
  ~1.0 for the same cell over a metric source — which is what makes this the row that can
  catch a degree-plane area chain that is off by the pixel size.

  **Densification is invisible to conservation.** Dropping it entirely (transforming only
  the four corners) perturbs a 100 m cell's reprojected footprint by 3.5e-07 of its area,
  yet leaves row 5 at 2.2e-09 — because the error is per-cell and cancels across shared
  interior edges. Only the row-9 per-cell oracle catches it. A conservation-only gate would
  license deleting `_DENSIFY_DIVISOR`.
- **Row 7 was dimensionally incoherent** — one length-derived value cannot serve as both a
  coordinate and an area tolerance. Split.

### Epistemic scope of these tolerances (new in rev 2)

These bound **implementation** error, not **estimation** error. GHS-POP's own local-level
accuracy is ~4.5–11.6 % MAPE with a systematic dense-under / sparse-over bias, and **no
cell-level validation of GHS-POP exists at 100 m** — all published validation is at 250 m or
1 km. Conserving a modelled surface to 1e-9 conserves its bias to 1e-9. Nothing here licenses
a claim about population *accuracy*.

**Calibration scope, stated honestly:** rows 4/5/6 were measured on one tile, one
1000×1000 window, at ~28°N, and row 6's figure is the worst of **3 populated zones** — a
sample, not a bound. Re-measurement at a ≥55°N AOI is a **Phase 2 acceptance criterion**.

Rows 1 and 3's exact `0.0` is partly a property of GHS-POP's float32-quantised counts (values
are integer multiples of 2⁻³⁶ and cell totals stay under 2¹⁷, so 53 bits suffice), not purely
of the method; rescaled to people/m² a few percent of cells go inexact (~1e-16, still far
inside `atol`). Do not carry "bit-exact" into a conservation *narrative*.

### Source decoding is alignment-independent (updated in rev 5)

The aligned path and the exactextract-backed off-frame path reach pixels through different
libraries, so mask, scale/offset and finite-value behavior are explicit invariants rather
than assumptions. All direct Rasterio reads pass through `read_decoded_band`, which
combines the selected band mask, the configured/embedded NoData value, scale and offset,
and normalises every invalid decoded sample to NaN before allocation.

**Rev 4 asserted this invariant; it did not hold.** The off-frame path handed the raster
*file* to exactextract via `RasterioRasterSource`, which discards the band's validity mask
for any read window smaller than the whole raster — that is, for every real AOI. Measured
on the shipped GHS-POP fixture with one masked pixel: the aligned path removed 6,956 people
and the off-frame path removed none, from the same bytes, differing only in lattice phase.
On a scaled band it compounds — exactextract reports no NoData sentinel when scale is set,
so NoData rides on the mask alone and the raw sentinel leaks as population (measured: −200).
Neither was visible, because both regression tests built their fixture on-phase and so only
ever ran the aligned path.

The invariant is now structural rather than asserted: `_decoded_source` builds an
exactextract `NumPyRasterSource` over the array `read_decoded_band` returns, so both paths
consume the *same decoded samples*. Regression tests for mask bands, scale metadata, NoData
override and infinity are parametrised over both phases, and assert the exact delta rather
than a direction.

Two rev-4 clauses are withdrawn as consequences:

- *"The off-frame path rejects infinite aggregate results because exactextract otherwise
  treats infinity as a numeric value."* Infinity no longer reaches exactextract; it is
  normalised to NaN and is missing data on both paths, matching `allocate_block`'s
  long-standing `~np.isfinite` rule. The result-level check is retained only as an
  accumulation-overflow post-condition.
- *"A NoData override that differs from raster metadata remains rejected off-frame because
  exactextract cannot be supplied that override safely."* The override is applied by
  `read_decoded_band` before exactextract sees a sample. Keeping the rejection would itself
  have violated this section: the same configuration succeeded on-phase and aborted
  off-frame. The guard is removed and replaced by a both-paths agreement test.

### Membership is a property of the lattice, never of the dataset (new in rev 3)

**There is no "skipped" allocation outcome.** Every candidate cell is emitted; one with no
valid pixels under it — all NoData, or outside the raster footprint entirely — is emitted
with an **unknown** (null) observation. Previously such buffer-only cells were dropped,
which made lattice membership track the dataset: measured on identical terrain, encoding an
empty buffer ring as NoData rather than 0.0 changed the emitted lattice by **22,081 of
36,481 cells**, same ground and same `grid_id`. On a vintage that reclassified ocean, the
source-scoped orphan sweep would retire those cells and SCD-2 re-insert them under fresh
uuids, breaking every stored scenario delta and cached tile keyed on them.

The asymmetry that showed it was unintended: under `nodata_policy="zero"` an all-NoData
*participating* cell was emitted as `0.0` while the geometrically identical *buffer* cell
vanished. This supersedes the "no valid coverage → skip" row of the plan's buffer-only
table; the remaining rows of that table are unchanged, and a strict `nodata_policy` still
never fails the run over a buffer cell.

> **Amended 2026-10-07.** An all-NoData buffer cell that the raster covers now follows
> `nodata_policy` like a partly-NoData one (`0.0` under `zero`); only a buffer cell that
> hangs off the raster is unknown. Buffer cells enter no regional total, but the
> neighbourhood densities of the sample points near the boundary reach them, and WorldPop's
> constrained rasters spell unsettled land NoData. Membership is unaffected: every
> candidate cell is still emitted.

**Membership needs its own oracle.** Every *value* oracle in the canonical test file builds
its reference by iterating the **emitted** cells and reading each cell's own `row`/`col`, so
a dropped cell disappears from both sides and cannot fail them — verified: dropping one
third of the lattice left all 21 tests green. `test_every_candidate_cell_is_emitted`
enumerates the expected set from `cell_bounds` alone and fails on both paths under that
mutation.

## Consequences

- Track B / Phase 2 is unblocked once signed.
- Tolerances become golden-test constants; **re-measure and re-sign** on any bump of
  PROJ / PROJ-data / GDAL / rasterio / exactextract.
- `area_km2` stays per-cell geodesic; no code may assume constant cell area, and none may
  use cell dimensions as a ground-distance proxy.
- Any conservation test must state its reference estimator and use an **interior** partition;
  a partition that contains the raster proves nothing.
- **The serving/tile pyramid is exempt from the immutability contract.** Visual rollups are
  derived, carry no `record_ref`, and may be regenerated freely; shipping a choropleth must
  not require reopening a signed ADR.

## Registry safety — a code invariant, not a governance role

An earlier draft named a human owner ("D-GOV") for the grid registry and dataset
certification. Dropped: GHSCI is a single-maintainer codebase and a named owner prevents
nothing the code does not already prevent. Restated as two requirements:

1. **Grid definitions are immutable — structural.** `grid_id` is the content digest of the
   lattice geometry, so editing a grid necessarily yields a different id; it cannot silently
   reuse one and re-point cells at different ground.
2. **`value_semantics` must be explicit and un-inferrable — a Phase 2 build requirement.**
   Declaring a people/km² raster as a count inflates population by roughly the cell area
   without crashing. When built it MUST be a required field (never defaulted or inferred from
   units/filename), stamped into the run's allocation manifest, and gated by the conservation
   check as a hard failure. Custom uploads are operator-declared under a `custom:<digest>`
   dataset id, never silently added to the built-in registry.

## Open items deliberately NOT closed here

D-GLOBAL (single global lattice vs per-region tiled), D-DENSITY (denominator surface + land
mask), full cross-product identity (D-XPROD beyond the MVP single-source-slot rule).

## Implementation clarification (2026-07-28)

This clarification does not alter the signed `g1` geometry or numerical
tolerances:

- Operator configuration selects `active_grid_name`; `grid_id` is the computed
  geometry digest persisted in data.
- Canonical Phase 2 accepts certified extensive population counts only.
- Rotated/sheared sources and antimeridian-crossing AOIs are rejected before
  allocation; supporting them is a later phase.
- Runtime global/zone conservation is a structural partition-integrity gate.
  Independent per-cell Shapely coverage remains the scientific certification/CI
  oracle, because an estimator cannot independently validate itself.
- `allocation_algorithm_version` is owned by code, never by operator input.
- Product provenance is persisted once per ingestion-run allocation manifest,
  while the source-catalog population row is a stable logical slot.
