# Legacy ↔ v2 parity diagnosis (Las Palmas)

**Purpose.** State, **for each metric, exactly what legacy GHSCI v0 computes vs what v2 computes,
where the number comes from, and whether they agree** — replacing vague "network density" hand-waving
with measured quantities. Every number below was measured 2026-06-14 from reproducible sources
(cited per row); the v2 side reproduces by re-running `scripts/run_las_palmas_apply.py`
(`GHSCI_BACKEND=duckdb GHSCI_RUN_INDICATORS=all`).

**Sources.** v2: the per-sample-point dump `reports/las_palmas/sample_point_metrics.csv`, the network
GeoParquet under `reports/las_palmas/_artifacts/<project>/network/graph/<hash>/`, and the project
DuckDB `curated.feature`. Legacy: the reference GPKG `…/ghsci-example/example_ES_Las_Palmas_2023/
…_1600m_buffer.gpkg` (layer `indicators_sample_points`) + `…_indicators_region.csv`.

---

## Per-metric comparison

| Metric | Legacy | v2 | Ratio | Exactly what differs |
|---|---|---|---|---|
| **Region boundary area** | 62.99 km² | 62.99 km² | 1.00 | **FIXED.** Legacy = `urban_study_region` = admin (CNIG, 103.3 km²) ∩ GHS-UCDB urban centre (111.6 km²), via `_01_create_study_region.py` `ST_Intersection` under `urban_intersection: true`. v2 now pre-intersects to the same polygon (`run_las_palmas_apply._build_urban_study_region`). Pointing at the raw GHS-UCDB polygon (111.6 km²) was the original 1.77× overshoot. |
| **Network nodes** | 14,617 | 15,827 | 1.08 | Genuine, small: pyrosm extract vs legacy overpass/osmnx. Not a defect. |
| **Network edges** | 20,739 | 44,646 → **22,075** | 1.06 (undirected) | v2's osmnx `MultiDiGraph` stores every two-way street as `u→v` AND `v→u` (100% reciprocal: 44,646 → 22,075 undirected). The **undirected** count (22,075) ≈ legacy (20,739). |
| **Sample points** | 33,613 | 69,260 → **38,169** | 1.14 | Was 2.06× = 2.02 (directed double-walk) × 1.06 (pyrosm). **FIXED**: `SamplePointLoader` now collapses reciprocal edges (walks each segment once) → 1.14× (the residual is the genuine pyrosm-vs-osmnx edge/node difference). Did NOT degrade the distributional metrics — they improved slightly. |
| **POI fresh_food_market** | part of 2,214 | 243 | — | Comparable; categorisation parity already good. |
| **POI convenience** | " | 206 | — | Comparable. |
| **POI pt_any (OSM)** | " | 596 | — | Comparable. |
| **pt_stop (GTFS)** | 792 | 788 | 1.00 | **Match.** |
| **open_space** | 733 | 726 | 0.99 | **Match.** |
| **Access rate ≤500 m** | baseline | −1.5..−5.8 pp | ~match | **Matched** (within ±10 pp across all 5 categories) after the boundary + reciprocal fixes; small residual from the minor POI/node differences above. It is what flows to the binary `sp_access_*_score` (default `scoring="binary"`). |
| **Population total** | 333,051 | 351,614 | 1.06 | `RasterGridLoader` `metric_regular` area-weights raster pixels into a uniform 100 m fishnet → more boundary cells cross `min_value_threshold=1` than legacy's native-raster-pixel grid. A grid-construction choice (see `LEGACY_PARITY_CONFIGURATION.md`), tunable. |
| **Grid cells** | 3,821 | 5,280 | 1.38 | Same cause: pixel→fishnet area-weighting populates more boundary cells. Every v2 cell is exactly 0.01 km²; only 43 have <10 % region overlap, so legacy's ≥10 % filter is **not** the cause. |
| **Pop density (median)** | 8,629 | 9,322 | 1.08 | **Matched** (within ±15 %). |
| **Intersection density (median)** | 177.6 | 126.5 | 0.71 | **Open residual.** Candidate levers (need a per-cell intersection-count measurement to split): (a) `intersection_count_tolerance_m=17` vs legacy `consolidate_intersections(12)` — 17 over-merges → fewer intersections; (b) uniform 0.01 km² `metric_regular` cells vs legacy reprojected raster cells change the per-cell denominator; (c) `unique_cell_mean` neighbourhood reach averages a different cell set. NOT the edge doubling (consolidation works on nodes, unaffected by reciprocal edges). |

---

## The two things that drove most of the gap

### 1. Region boundary (1.77× area) — FIXED
Legacy's analysis boundary is the **intersection** of two polygons (`study_region_boundary` ∩
`urban_region`), not either file directly. v2's `RegionFromFile` is single-file + `where`, so the
script originally pointed at the raw GHS-UCDB urban polygon (111.6 km²) — 1.77× legacy's 62.99 km²,
only 56 % of it inside the admin boundary. Pre-intersecting to one polygon dropped population from
+25.8 % to +5.6 %, fixed the access-rate gap (+44 pp → −3 pp), and the pop-density gap (0.79× → 1.06×).
(Product follow-up: a native two-source `urban_intersection` on the region config, since v2 has only
single-file + `where`.)

### 2. Sample points (2.06×) — FIXED (it was a bug, not "density")
For pedestrian analysis the network is **undirected**, but osmnx stores it as a directed
`MultiDiGraph` (every two-way street = `u→v` + `v→u`). We can't blanket-undirect the stored graph —
`NetworkLoader.profile` supports drive/bike where one-way streets matter. Routing already undirects
(`_build_rx_network` builds `PyGraph(multigraph=False)` and folds reciprocals), so distances/densities
were never affected. The **only** harmed consumer was `SamplePointLoader`, which walked
`graph.edges()` (directed) → sampled each street twice. Fix: collapse reciprocal edges before walking
(sample each segment once) — correct for every profile, doesn't change any already-matched indicator.

---

## What is genuinely still open

- **Intersection-density median 0.71×** — the one unresolved residual (three candidate levers above;
  a per-cell intersection-count comparison would isolate which dominates).
- **Population/grid +6 %** — the `metric_regular` pixel→fishnet area-weighting; a deliberate
  grid-construction choice, tunable via the grid params, not a defect.

Both are tracked in `tests/parity/test_las_palmas_sample_point_production_parity.py`: access-rate and
pop-density now **pass**; intersection-density is a documented `xfail` until the residual is closed.

## How to reproduce the v2 numbers
```bash
GHSCI_BACKEND=duckdb GHSCI_RUN_INDICATORS=all python scripts/run_las_palmas_apply.py
# → reports/las_palmas/sample_point_metrics.csv + summary.json + the run log
```
