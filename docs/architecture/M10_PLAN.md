# M10 — Indicator Wiring (Accessibility + Aggregation)

**Goal.** Land the indicator subsystem against the M7-M9 curated
features. Two new loaders (`SamplePointLoader`,
`AccessibilityLoader`) produce the per-sample-point observations
that the 25 indicators in
[`11_INDICATOR_CATALOG.md`](11_INDICATOR_CATALOG.md) read.

**Scale honestly.** Legacy v0 was ~954 LOC across 4 files
(`setup_sp.py` 542 + `_07_*` 221 + `_11_*` 359 + `_12_*` 374,
already-counted overlaps elided). v2 lands in ~800 LOC of loader
code + ~300 LOC of indicator decorators (5-20 LOC each × 25
indicators) + ~150 LOC of bundled reference data. The framework's
planner/worker (M5/M6) absorbs the legacy aggregation boilerplate.

This is too large for one slice. Five slices, each
independently shippable and codex-reviewed:

## Slices

### Slice 10.1 — `SamplePointLoader`

**Scope.** Generate evenly-spaced sample points along the
pedestrian network and write spatial_containment relationships
into `feature_relationship` (each row stored as
`parent_feature_id=grid_cell, child_feature_id=sample_point`).
Family 4 then reads these rows via `child_type_slug='sample_point'`
and groups by `parent_feature_id` (the grid_cell). Family 5
reads the GridLoader-emitted rows
`(parent_feature_id=region, child_feature_id=grid_cell)` the
same way. Closure maintenance still backs the data model in
case a future v1.x indicator needs the transitive walk; no v1
indicator does.

- Derived loader, upstream `["region", "network", "grid_cells"]`.
- Reads the network graph from the upstream `network` sentinel's
  `attributes_json["artifact_path"]` (M8 slice 4 contract).
- Walks each edge geometry; emits a `sample_point` feature every
  `interval_m` (default 30 — legacy GHSCI v0 + Higgs et al. 2019).
- For each sample point, emits one
  `RelationshipWrite(parent=grid_cell, child=sample_point,
   kind="spatial_containment")` after a point-in-polygon test.
- Geometric ops via shapely (interpolate along LineString edges).

Files:
- `src/ghsci/loaders/builtins/sample_point.py` (~200 LOC)
- `tests/unit/test_sample_point_loader.py`
- `tests/contract/test_sample_point_loader_contract.py`

Acceptance: Tier 2 unit (synthetic 4-edge graph + 1 grid cell →
expected sample point count + containment count). Tier 3 contract
(round-trip both backends; closure-table query reaches
sample_point from region — verifying the closure is still
maintained correctly even though no v1 indicator uses the
transitive walk).

### Slice 10.2 — `AccessibilityLoader` part 1: distances

**Scope.** Per-sample-point distance-to-nearest-destination
observations. Replaces legacy
`_11_neighbourhood_analysis.calculate_poi_accessibility` (~100 LOC).

- Derived loader, upstream `["region", "network", "sample_points",
  "osm_pois", "osm_open_space", "gtfs"]`.
- Reads network from the `network` sentinel; builds a
  `pandana.Network` (or pure-NetworkX shortest-paths fallback for
  small test graphs).
- Per sample point, computes nearest distance for:
  - 5 POI categories (one observation key per category).
  - 2 open-space variants (any / ≥ 1.5 ha filter).
  - 3 pt_stop variants (any / headway ≤ 30 / headway ≤ 20).
- Emits one `ObservationWrite` per (sample_point, attribute_key).
- Cap at `accessibility_distance` parameter (default 1500 m;
  beyond → null observation, score=0 indicator-side).

Files:
- `src/ghsci/loaders/builtins/accessibility.py` (~400 LOC; this is
  the heavyweight)
- `tests/unit/test_accessibility_loader.py`
- `tests/contract/test_accessibility_loader_contract.py`

Acceptance: Tier 2 unit per category (synthetic 4-node grid,
1 sample_point, 1 POI → distance matches manual calculation
within ±1 m). Tier 3 contract (round-trip both backends).

### Slice 10.3 — `AccessibilityLoader` part 2: densities

**Scope.** Per-sample-point neighborhood density observations.

- Adds a second derive pass to the same `AccessibilityLoader`:
  - **Population density**: 1000 m network buffer → sum of
    `population_total_<year>` from grid cells whose centroids fall
    within the buffer, divided by buffer area in km².
  - **Intersection density**: extracts intersection features from
    the network graph (nodes of degree ≥ 3) → 1000 m network
    buffer → count / km².
- Both observations keyed per the catalog
  (`population_within_1000m_network_per_sqkm`,
  `intersection_density_within_1000m_network_per_sqkm`).
- The intersection-feature derivation is internal to the loader;
  no separate intersection feature_type lands in canonical tables.

Files:
- Extends `accessibility.py` (~200 LOC added)
- Extends both test files

Acceptance: Tier 2 unit (4-cell synthetic grid with known
population, ground-truth pop density per sample point). Tier 3
end-to-end on both backends.

### Slice 10.4 — 25 indicators (Families 1-5 + Family 2-gc)

**Scope.** Author every catalog indicator as a decorated function.
Per `11_INDICATOR_CATALOG.md` (current roster) and
`M10_INDICATOR_DESIGN.md` (kernel-pattern decomposition):

- **Family 1 (8)**: each is ~10 LOC — read one observation, run
  the soft-threshold formula, emit one indicator_result per
  sample_point. Shared `AccessScoreParams` Pydantic model.
- **Family 2 (2)**: pass-through sample-point density observations.
  ~5 LOC each.
- **Family 2-gc (2)**: pass-through grid-cell direct densities
  (`local_nh_population_density`, `local_nh_intersection_density`)
  read by Family 5.3/5.4. Same `passthrough_obs` helper as
  Family 2 (the helper is grain-agnostic). ~5 LOC each.
- **Family 3 (3)**: composite indicators reading other indicators'
  results. `daily_living` is a weighted mean (4 inputs);
  `walkability_index` is a z-score sum against the
  reference_benchmark observation (slice 10.5 lands the benchmark).
  `pt_any_score` is element-wise max of two upstreams.
- **Family 4 (5)**: grid-cell aggregations via
  `grouped_by="grid_cell"` (direct parent relationship — depth=1).
  ~10 LOC each — kernel just calls `mean()` on the grouped
  results dict.
- **Family 5 (5)**: city-grain population-weighted aggregations
  via `grouped_by="region"` — also a **direct parent
  relationship** because `grid_cell.parent_type_slug='region'`,
  NOT a closure walk. Kernel zips the cell_value + cell_population
  aligned dicts and computes `sum(v*w)/sum(w)`. ~15 LOC each.

Files:
- `src/ghsci/indicators/builtins/_kernels.py` (shared helpers)
- `src/ghsci/indicators/builtins/_params.py` (shared Pydantic param models)
- `src/ghsci/indicators/builtins/access_scores.py` (Family 1)
- `src/ghsci/indicators/builtins/density.py` (Family 2 + Family 2-gc — 4 pass-through declarations total)
- `src/ghsci/indicators/builtins/composites.py` (Family 3)
- `src/ghsci/indicators/builtins/grid_aggregations.py` (Family 4)
- `src/ghsci/indicators/builtins/city_aggregations.py` (Family 5)
- `tests/unit/test_indicator_kernels.py` (one test per indicator)
- `tests/contract/test_indicator_pipeline_contract.py`
  (full chain end-to-end)

Acceptance: every indicator's kernel passes a hand-computed test
against synthetic inputs (Tier 2). End-to-end pipeline produces
expected city-walkability number for the synthetic test region
(Tier 3).

### Slice 10.5 — Reference benchmark (z-score reference data)

**Scope.** Bundle the 25-city Liu et al. mean/sd reference data so
`walkability_index` (indicator 3.3) has its z-score reference.

- New `data_source` row at app init with
  `integration_role="reference_benchmark"`,
  `provider="ghsci_25city"`, citation citing Liu et al.
  *Lancet Global Health* 2022.
- Synthetic `feature_type="benchmark"` with one feature row,
  carrying observations:
  - `walkability_z_reference_pop_density_mean`
  - `walkability_z_reference_pop_density_sd`
  - `walkability_z_reference_intersection_density_mean`
  - `walkability_z_reference_intersection_density_sd`
  - `walkability_z_reference_daily_living_mean`
  - `walkability_z_reference_daily_living_sd`
- Values from the published 25-city paper (cited in the bundled
  YAML).
- Operator override per-project via `ProjectConfig.benchmark_overrides`
  for studies that want a different reference (e.g., regional vs
  global comparison).

Files:
- `src/ghsci/loaders/data/walkability_benchmark_25city.yaml`
- App-init wiring to upsert the benchmark feature on first run
- Tests asserting the values land

Acceptance: Tier 2 unit (benchmark observations queryable after
init). Tier 3 contract (`walkability_index` indicator computes
correctly using the benchmark on a synthetic input).

## Codex review-fix loop

Each slice ships through the same codex adversarial review pattern
M8 + M9 used. Expect 2-4 fix rounds per slice — accessibility
math has many edge cases (null distances, sample points outside
any grid cell, single-direction networks, near-zero-area buffers
for boundary sample points).

## What gets DEFERRED

- **Pandana dep**: if pure-NetworkX shortest-paths is fast enough
  on city-scale graphs (legacy v0 hits ~10s for a mid-sized city
  via pandana) → ship without pandana, add it as a v1.x perf
  optimization. Decision at slice 10.2 implementation time.
- **`is_current=True` snapshot consistency** between sample_points
  and the upstream network artifact: addressed at the orchestrator
  layer when loaders apply in dependency order. Not a per-loader
  concern.
- **NDVI / greenness indicators**: post-v1 per the catalog's "Open
  extensions" section.
- **Air-quality indicators**: same.

## Verification

```bash
make test-fast           # all 5 slices' unit + contract (~90s)
make lint                # ruff
mypy --strict src/ghsci  # types
```

Plus per-slice codex adversarial review.

## Out of scope

- Frontend wiring to display the indicator results (M11).
- Reports rendering (M12).
- GTFS Realtime corrections to the headway numbers (post-v1).
