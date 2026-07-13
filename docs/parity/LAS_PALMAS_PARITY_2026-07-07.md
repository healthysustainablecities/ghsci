# Las Palmas legacy↔v2 parity — 2026-07-07

> **⚠️ CORRECTION (2026-07-07, later same day).** The reference below is the local
> `ghsci-example/` output, which is legacy **v4.12.1 (pandana accessibility engine)** —
> NOT the canonical current output. Since then upstream legacy rewrote its accessibility
> engine to **pgRouting `pgr_drivingDistance` + `build_dest_node_lookup`** (#612/#653,
> shipped in v4.13/v4.14). **Decision: the parity target is now the current/next-gen
> legacy** (pgRouting), so the numbers below re-baseline. v2 today reproduces v4.12.1
> exactly; against the next-gen reference the open gaps are: **`open_space_large` +16.7%**
> (v2 48.96 vs current 41.95 — the pandana→pgRouting swap; open-space *definition* is
> byte-identical, so this is the engine, not the geometry), plus `convenience` +1.7%,
> `open_space_any` +2.9%, `pt_gtfs_freq_*` +2.6–3.1%. Population-density deltas (+5–9%)
> stay a v2-is-more-accurate residual (raster conserved vs Mollweide→5635 resample loss).
> **Next: re-target v2's accessibility kernel to the pgRouting destination-node method.**
> The region-check route (`svelte …/region-summary`) already compares against the current
> reference. The layer-by-layer results below remain valid **as a v4.12.1 reproduction**.

**Verdict: PASS vs legacy v4.12.1** (pandana engine). The shipped Las Palmas example, run
**as-is** from HEAD (no parity-only overrides), reproduces the v4.12.1 outputs across all
four layers; residuals there are documented + intentional (population product, grid
tessellation, GTFS headway method) — none a v2 defect. Re-targeting to the next-gen
(pgRouting) reference is the open task (see correction above).

- **Legacy** = `healthysustainablecities/global-indicators` (v4.x), outputs at
  `ghsci-example/example_ES_Las_Palmas_2023/`.
- **v2** = this repo @ HEAD; the shipped `las_palmas_example_config()` on the bundled
  2023-02-21 frozen snapshot.
- Method: two fresh in-process computes (`raster_pixels` primary + `metric_regular` grid
  variant) via the current apply/indicator API, probed against the legacy gpkg + CSVs.
  Scratch tooling: `data_parity/run_parity.py`, `data_parity/probe_parity.py` (gitignored);
  machine report `data_parity/rerun/parity_report.json`.

The example runs on **backend defaults** — all four legacy indicator params already equal
the v2 defaults (`threshold_m=500`, `sample_point_snap=two_node_interpolation`,
`density_formula=unique_cell_mean`, `intersection_count_tolerance_m=12` — legacy Las Palmas
uses **12 m**, `example_ES_Las_Palmas_2023.yml:221`, layer `intersections_osmnx_12m`; the
old parity script's `17` was wrong). So this verifies *what ships*, with no divergence-masking.

---

## Layer 1 — Data sources: IDENTICAL

v2 bundles the exact legacy example inputs. Verified by **git blob SHA** (GitHub content id)
three-way — v2 bundled == local legacy == `global-indicators@main`:

| source | blob SHA | identical |
|---|---|---|
| OSM extract (`…osm_20230221.pbf`) | `6614b3af…` | ✅ |
| Population raster (GHS-POP R2022A E2020, R6_C17) | `764712f8…` | ✅ |
| GTFS feed (Guaguas 20230222) | `e3a09939…` | ✅ |
| raw region boundary (Centro Nacional) | `81a59fd2…` | ✅ |
| urban centre (GHS-UCDB 2015) | `460a7f94…` | ✅ |

Since the raw bytes are identical, **any downstream delta is algorithm, not input.**

---

## Layer 2 — Raw / derived data

### OSM / population / GTFS bytes — identical (above).

### OSM pedestrian network — ≈exact
Backbone of sample points and every accessibility metric; proven both structurally and
functionally.

| metric | v2 | legacy | Δ |
|---|---|---|---|
| nodes | 14 619 | 14 617 | +2 (1600 m buffer ring) |
| edges (directed rows) | 41 398 | 20 739 undirected | pair-equivalent |
| intersections (osmnx 12 m) | ~7 128 | 7 126 | +2, 99.97 % within 0.5 m *(prior Jaccard 0.9999)* |
| profile / CRS | `ghsci_pedestrian` / EPSG:5635 | same | — |

Functional proof: the per-sample-point network distances (Layer 4) match to **median |Δ| ≈
0.35 m** — the *routable* graph, not just its geometry, reproduces legacy.

---

## Layer 3 — Intermediate features

| feature | v2 | legacy | note |
|---|---|---|---|
| **region** (urban_study_region) | 62.988 km² | 62.988 km² | **IoU 0.999999** (boundary ∩ urban centre; residual = 4326↔5635 reprojection) |
| **sample points** | 33 598 | 33 613 / 33 581 | +0.05 % vs the region-CSV count |
| **open space** (total) | 726 | 733 | −1.0 % (now against the **frozen** PBF — the earlier +7.5 % was 3.5 y OSM drift, now gone) |
| **open space** (large ≥1.5 ha, the access gate) | 28 | 27 | +1 (v2 gate `≥1.5`, legacy `>1.5`; one feature at the boundary) |
| **pt_stop** (GTFS) | 788 | 792 | −0.5 % |
| **POI** by category | | | near-exact — see below |

POI per category (v2 `poi.category_id` vs legacy `dest_type`): bar 153/153, cafe 298/299,
convenience 220/221, fast_food 114/114, food_court 1/1, fresh_food_market 266/267,
pub 34/34, restaurant 424/424, **pt_any 690/701** (−1.6 %, the only >1 % gap). Category ids
are identical between the two taxonomies.

---

## Layer 4 — Final indicators

### Region grain (v2 / legacy, direct slug↔column match)

| indicator | v2 | legacy | ratio |
|---|---|---|---|
| pop_pct_access_500m_fresh_food_market | 53.96 | 53.91 | **1.001** |
| pop_pct_access_500m_convenience | 56.91 | 56.84 | **1.001** |
| pop_pct_access_500m_pt_osm_any | 85.85 | 85.61 | **1.003** |
| pop_pct_access_500m_public_open_space_any | 76.55 | 76.03 | **1.007** |
| pop_pct_access_500m_public_open_space_large | 48.96 | 48.98 | **1.000** |
| pop_pct_access_500m_pt_gtfs_any | 85.64 | 85.30 | **1.004** |
| pop_pct_access_500m_pt_gtfs_freq_30 | 83.44 | 81.44 | 1.025 |
| pop_pct_access_500m_pt_gtfs_freq_20 | 75.98 | 74.60 | 1.019 |
| pop_pct_access_500m_pt_any | 93.06 | 92.70 | **1.004** |
| pop_daily_living | 2.039 | 2.034 | **1.002** |
| pop_walkability | 0.761 | 0.735 | 1.036 |
| pop_nh_intersection_density | 187.2 | 184.9 | **1.013** |
| pop_nh_pop_density | 11 179 | 10 307 | 1.085 *(pop product)* |
| pop_per_sqkm | 5 627 | 5 288 | 1.064 *(pop product)* |
| intersection_count | 5 291 | 5 405 | 0.979 |
| urban_sample_point_count | 33 598 | 33 581 | **1.0005** |

Access scores land **within ≤0.7 %** across every walkability family. The larger ratios
(pop density +8.5 %, pop_per_sqkm +6.4 %, walkability +3.6 %) all trace to the population
product residual (below), not the accessibility logic.

### Per-sample-point (21 558 of ~33.6k matched ≤5 m)

| distance producer | median \|Δ\| | corr |
|---|---|---|
| fresh_food_market | 0.35 m | 0.988 |
| convenience | 0.36 m | 0.992 |
| public_transport_osm | 0.34 m | 0.989 |
| public_open_space_any | 0.34 m | 0.982 |
| public_open_space_large | 0.37 m | 0.996 |
| pt_stop (GTFS) | 0.32 m | 0.990 |
| pt_stop headway ≤30 | 0.33 m | 0.980 |
| pt_stop headway ≤20 | 0.34 m | 0.955 |

Access-score **exact-match** per point: 99.5–99.9 % (OSM/open-space/POI), 97–98 % (GTFS
frequency, per the method note). The Dijkstra distances reproduce legacy to sub-metre.

### GTFS family — first-ever verdict: PASS (close, method-explained)

pt_stop count 788 / 792. Headway (`headway_min` vs legacy `headway`): **median 16.0 = 16.0**,
mean 20.7 / 21.6, %≤20 min 57.9 / 56.9, %≤30 min 86.8 / 85.7. Region gtfs access scores
within 0.4 % (`any`) to 2.5 % (`freq_30`).

The freq_20/30 residual (~2 %) is expected and **by design** — two documented method
differences (`examples.py:128-132`, `gtfs.py`): legacy averages headways over the
20230405–20230605 window while v2 uses one representative service day (20230419), and v2
splits directions (min across directions) while legacy does not (a `legacy_no_direction_split`
knob exists for bit-parity). Both push the *frequency-thresholded* scores slightly, exactly
where the ~2 % shows up.

---

## Grid strategies — how population reaches the grid

The user asked whether the grids are *coincident*. Measured answer: **no, not cell-for-cell.**

- **Legacy** grid = the GHSL raster pixels (`raster_to_db(reference_grid=True)`) — ~103.7 m
  cells in EPSG:5635.
- **v2 `raster_pixels`** (shipped default) = one cell per GHSL pixel. Both are GHSL-derived
  and cover the same area, **but register ~40 m apart** (median centroid offset; only 26 of
  3821 legacy cells fall within 5 m of a v2 pixel centre) — roughly a half-pixel offset. So
  cell-to-cell 1:1 matching is not valid; where cells do align, values track at ×1.08 (the
  resample residual).
- **v2 `metric_regular`** = a clean 100 m fishnet snapped to the 5635 lattice, area-weighted
  (mass-conserving) — a *different* tessellation again.

Because no strategy is cell-registered with legacy, grid parity is judged at **region grain**,
where all three agree up to the population residual:

| | region pop_per_sqkm | vs legacy |
|---|---|---|
| legacy | 5 288 | — |
| v2 raster_pixels | 5 627 | +6.4 % |
| v2 metric_regular | 5 658 | +7.0 % |

Both v2 strategies conserve raster mass and land ~+7 % over legacy — i.e. they agree with
*each other* and differ from legacy only by the resample loss legacy incurs.

---

## Documented residuals (expected, not defects)

1. **Population: legacy's warp lattice (+6–8 %).** *Corrected 2026-07-13 — the earlier text
   here claimed a "~10.5 % Mollweide→EPSG:5635 resampling loss, census-validated". That was
   **wrong**: it cited `examples.py`, which cited nothing, and no census artifact exists. Both
   CRSs are equal-area, so the warp itself cannot lose mass (~0.4 %).*

   The real mechanism is a **cell-size mismatch with unrescaled counts**. Legacy calls
   `calculate_default_transform(...)` with **no `resolution=`** (`_utils.py:2745-2781`,
   `origin/cycling-2025`), so GDAL picks its own output lattice: **104.63 m**, not the source's
   100 m. `Resampling.nearest` then assigns each 104.63 m cell the person-count of one 100 m
   pixel and never rescales it — each cell carries the people of 10 000 m² while covering
   10 948 m²:

   ```
   10000 / 10947.58 = 0.9134   →   ~8.7 % of the population evaporates
   ```

   **Measured, not asserted.** Replaying legacy's chain on its own lattice reproduces **98 %**
   of its published population grid *cell-for-cell* (3 668 / 3 742 cells with an identical
   integer count) — `data_parity/test_legacy_population_replication.py`. The published *total*
   is still 0.81 % out, because GDAL's `Translate(projWin=…)` window snapping is not reproduced;
   that is a bit-exactness gap, not a mechanism gap. Rescaling the counts by the cell-area ratio
   recovers the mass, confirming the cause from the other direction.

   v2 reads the raster natively and carries each count intact, so **v2 is the more accurate
   side**.

   > **RESOLVED 2026-07-13 — the boundary over-count is gone.** This paragraph used to
   > record that v2 was "not *exactly* conservative: ~+0.7 % above a true zonal sum,
   > because a pixel ≥10 % inside the region contributes fully". That all-or-nothing
   > membership rule has been replaced by **coverage-weighted allocation**: every grid
   > cell carries a geodesic `analysis_region_overlap_fraction`, and regional quantities
   > weight by `population_total × fraction`. Population is extensive, so a boundary cell
   > now contributes its *share*.
   >
   > Re-measured on this same example (bundled GHS-POP tile, real unbuffered region,
   > 62.988 km²), the shipped grid has **906 boundary cells**, and the old rule mishandled
   > both sides of its own threshold:
   >
   > | | cells | cell population | coverage-weighted estimate | old rule allocated |
   > |---|---|---|---|---|
   > | below 10 % overlap | 338 | 6 546.5 | **32.0** | 0 — *dropped* |
   > | at or above 10 % | 568 | 10 230.6 | **7 577.9** | 10 230.6 — *in full* |
   >
   > Net, **relative to fractional areal weighting**: the old rule *over-allocated* 2 652.7
   > at the ≥10 % cells and *under-allocated* 32.0 in the sub-10 % slivers, a **+2 620.7
   > over-allocation** — exactly the observed difference. Regional population moves
   > 354 434.67 → **351 813.98** (−0.739 %), and `pop_per_sqkm` 5 627.02 → **5 585.41**
   > people/km².
   >
   > **What this establishes, and what it does not.** The decomposition closing validates
   > *implementation consistency* — the code follows the fractional formula, and the
   > difference is fully accounted for by the two boundary buckets. It does **not**
   > establish that the new figure is ground truth. The GHS-POP surface is a model, and
   > apportioning a boundary cell assumes population is uniform within it
   > (`boundary_allocation_assumption` in result lineage). Fractional areal weighting is a
   > standard, defensible estimator, and strictly better founded than an all-or-nothing
   > threshold — but it remains an estimate.
   >
   > The direction was not targeted and the magnitude was not assumed; both fall out of the
   > method. Legacy numerical parity is not a goal — only internal consistency and
   > scientific correctness.
2. **Grid tessellation / registration.** raster_pixels ≈half-pixel offset from legacy;
   metric_regular is a distinct fishnet. Judge grid indicators at region grain + per-point,
   not per-cell. (v2 grid cells span the buffered region: 15 968 / 15 931 vs legacy's
   study-clipped 3 821.)
3. **GTFS headway method** (window-average + no direction-split vs single-day + split) —
   ~2 % on frequency-thresholded scores only.
4. **Network +2 nodes** = the 1600 m buffer ring (Jaccard 0.9999).
5. **POI `pt_any` −1.6 %** and **intersection_count −2.1 %** — small OSM-tag / grid-containment
   differences, within tolerance and swamped by the buffered-vs-clipped grid construction.

---

## Reproducibility

- **Region provenance:** `scripts/derive_las_palmas_region.py` regenerates the bundled
  `urban_study_region.geojson` from the two bundled raw sources
  (`las_palmas_region_boundary.geojson` ∩ `las_palmas_urban_centre.gpkg`, EPSG:5635) and
  self-verifies (area 62.988 km², IoU 0.999999).
- **Re-run the parity computes:** `.venv/bin/python data_parity/run_parity.py both`
  (~2.5 min, in-process) → `.venv/bin/python data_parity/probe_parity.py`
  → `data_parity/rerun/parity_report.json`. (`data_parity/` is gitignored scratch; no parity
  test harness is committed, per the 2026-06-28 decision.)
