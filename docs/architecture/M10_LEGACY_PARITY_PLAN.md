# M10.6 — Legacy Parity + Strategy-Pattern Indicator Subsystem

**Two goals, one milestone:**

1. **Parity (now)**: v2 reproduces the legacy v0 indicator values
   for Las Palmas de Gran Canaria 2023 with default settings.
2. **Personalization (later, foundation lands now)**: operators
   switch between legacy formulas and modernized alternatives
   via a single per-indicator parameter — no kernel edits, no
   catalog forks.

The architecture upgrade — a **strategy / named-registry**
pattern for indicator scoring/combination/reference choices —
delivers both. Legacy formulas become v1 defaults; the
modernized alternatives shipped in M10.4 (soft-threshold,
weighted-mean-of-4, fixed-benchmark z-score) become opt-in
strategies recorded in `indicator_result_set.parameters_json`.
**No code is deleted**; existing kernels become named
strategies in their registries.

## 1. The legacy reference (Las Palmas)

Two roots:
- Legacy **code + bundled inputs** → `/Users/rschifan/Desktop/projects/global-indicators/` (the `global-indicators/...` input paths below live under its `process/data/`).
- Legacy **reference outputs** (the answer key) → `/Users/rschifan/Desktop/projects/ghsci-example/` (the `example_ES_Las_Palmas_2023/...` paths below).

| Asset | Path |
|---|---|
| Project YAML | `example_ES_Las_Palmas_2023.yml` |
| OSM PBF | `global-indicators/.../OpenStreetMap/Example/example_las_palmas_2023_osm_20230221.pbf` |
| GHS-POP raster | `global-indicators/.../population_grids/Example/GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17/*.tif` |
| GTFS feed | `global-indicators/.../transit_feeds/Example/gtfs_es_las_palmas_de_gran_canaria_guaguas_20230222.zip` |
| Region boundary | `global-indicators/.../region_boundaries/Example/Las Palmas...EPSG4326.geojson` |
| Reference CSV (region) | `example_ES_Las_Palmas_2023/example_ES_Las_Palmas_2023_indicators_region.csv` (1 row, region-level) |
| Reference CSV (grid) | `example_ES_Las_Palmas_2023/example_ES_Las_Palmas_2023_indicators_100m_2020.csv` (3,821 grid cells) |
| **Reference GPKG (gold mine)** | `example_ES_Las_Palmas_2023/example_ES_Las_Palmas_2023_1600m_buffer.gpkg` — 12 layers carrying every intermediate (network nodes/edges, intersections, AOS, destinations, pt_stops_headway) AND `indicators_sample_points` (33,613 SP rows × 25 indicator columns) |
| Runtime parameters | `example_ES_Las_Palmas_2023/_parameters_2026-03-31_1655.yml` |
| Processing log | `example_ES_Las_Palmas_2023/__Las Palmas..._processing_log.txt` |

Nothing else needed. Inputs + outputs + parameters + processing
log all present.

## 2. Three legacy/v2 algorithmic divergences (root cause)

By cross-referencing legacy code (`process/subprocesses/`) against
the legacy reference CSV/GPKG values:

### 2.1 Access scoring: `binary` (legacy) vs `soft_threshold` (v2)

**Legacy** — `_11_neighbourhood_analysis.py:259`:

```python
sample_points[access_score_names] = binary_access_score(
    sample_points, distance_names, accessibility_distance,
)
```

`binary_access_score` returns `1 if d ≤ 500 else 0`. Las Palmas
output confirmed: `sp_access_fresh_food_market_score` ∈ {0.0, 1.0}.

**v2 catalog**: soft-threshold logistic (Higgs 2019, slope=5),
continuous in (0, 1).

### 2.2 Daily living: 3-component sum (legacy) vs 4-component weighted mean (v2)

**Legacy** — `process/configuration/templates/indicators.yml`:

```yaml
sp_daily_living_score:
  columns: [sp_access_fresh_food_market_score, sp_access_convenience_score, sp_access_pt_any_score]
  formula: sum
```

3 components, sum (range 0–3). Las Palmas confirmed: values ∈
{0.0, 1.0, 2.0, 3.0}.

**v2 catalog**: weighted mean of 4 (adds `public_open_space_any`),
default equal weights, range [0, 1].

### 2.3 Walkability z-score reference: within-city (legacy) vs fixed 25-city (v2)

**Legacy** — `_11_neighbourhood_analysis.py:calculate_sample_point_indicators`:

```python
sample_points[var] = (
    (sample_points[columns] - sample_points[columns].mean())
    / sample_points[columns].std()
).sum(axis=1)
```

Each component z-scored against the **city's own** mean/sd, then summed.

**v2 catalog**: z-scored against a **bundled 25-city Liu et al.
2022 reference**, fixed across all cities.

## 3. The strategy-pattern upgrade

For each indicator with a legacy/modern divergence, declare a
**named strategy** in the params model. The kernel dispatches
through a registry. Defaults match legacy. Operators override
via the standard `ProjectConfig.indicators.<slug>.parameters`
surface.

### 3.1 Access-score strategies (Family 1)

```python
# _kernels.py
def binary_access_score(d, *, threshold_m, **_): ...           # legacy default
def soft_threshold_score(d, *, threshold_m, slope, **_): ...   # already exists
def cumulative_gaussian_score(d, *, threshold_m, k, **_): ...

ACCESS_SCORE_STRATEGIES: dict[str, Callable] = {
    "binary": binary_access_score,
    "soft_threshold": soft_threshold_score,
    "cumulative_gaussian": cumulative_gaussian_score,
}
```

```python
# _params.py
class AccessScoreParams(BaseModel):
    scoring_method: Literal["binary", "soft_threshold", "cumulative_gaussian"] = "binary"
    threshold_m: int = 500
    slope: float = 5.0          # soft_threshold only
    k: float = 129842.0         # cumulative_gaussian only
```

Project-config override:
```yaml
indicators:
  sp_access_fresh_food_market_score:
    parameters: { scoring_method: soft_threshold }
```

### 3.2 Daily-living strategies (Family 3.2)

```python
# _kernels.py
def sum_components(input_rows_by_alias) -> Iterable[IndicatorResultRow]: ...   # legacy
# element_wise_weighted_mean already exists

DAILY_LIVING_STRATEGIES = {
    "sum": sum_components,
    "weighted_mean": element_wise_weighted_mean,
}
```

```python
class DailyLivingParams(BaseModel):
    combination_method: Literal["sum", "weighted_mean"] = "sum"
    components: list[str] = Field(default_factory=lambda: [
        "fresh_food_market", "convenience", "pt_any",  # legacy 3
    ])
    weights: dict[str, float] | None = None  # required when combination_method="weighted_mean"
```

The composite kernel filters the upstream IndicatorResultInputs
by `params.components`. The decorator declares all 4 possible
upstream slugs as inputs; the kernel reads only those listed.

### 3.3 Walkability z-score strategies (Family 3.3)

```python
# _kernels.py
def within_city_z_sum(input_rows_by_alias, *, component_aliases, **_):
    """Per component, z-score against the in-input mean/sd (legacy)."""
def fixed_benchmark_z_sum(input_rows_by_alias, *, benchmark_obs, component_aliases, **_):
    """Per component, z-score against the bundled benchmark observation."""

WALKABILITY_STRATEGIES = {
    "within_city": within_city_z_sum,
    "fixed_benchmark": fixed_benchmark_z_sum,
}
```

```python
class WalkabilityParams(BaseModel):
    reference_method: Literal["within_city", "fixed_benchmark"] = "within_city"
    benchmark_attribute_key: str = "walkability_z_reference"  # used only when fixed
    component_aliases: dict[str, str] = Field(default_factory=...)
```

The walkability indicator's `benchmark` ObservationInput is
declared as **optional** at the input level (or always declared
but ignored when not used). When `reference_method=within_city`,
the benchmark observation is not required; the kernel computes
mean/sd from the input rows. When `fixed_benchmark`, the
benchmark observation is required or the kernel raises.

The bundled `walkability_benchmark_25city.yaml` + bootstrap stay
as the opt-in path. The resolver no longer auto-bootstraps in
default mode.

## 4. Why strategy-pattern (vs Path A "delete the modern stuff")

| Criterion | Strategy-pattern (chosen) | Path A (delete-modern) |
|---|---|---|
| Legacy parity | ✓ defaults match legacy | ✓ |
| Stage-2 personalization | ✓ one param override | ✗ requires unbuild + rebuild |
| No code deletion | ✓ soft/weighted/benchmark stay as opt-in | ✗ deletes ~400 LOC + tests |
| Industry-standard pattern | ✓ named strategy registry (dbt metrics, Cube.dev measures, sklearn) | — |
| Provenance | ✓ `parameters_json.scoring_method` records active strategy | partial |
| Test surface | strategy-per-method tested independently | smaller now, but doubled when modern reintroduced |
| Future modernization | None — adding a strategy is one helper + one registry entry | Each future modernization requires catalog version bump |

## 5. The Las Palmas parity validation harness

Whichever path is chosen, the harness is the same. It exists to
prove that v2 with **default parameters** reproduces the legacy
reference values within stated tolerances.

### 5.1 Layer-by-layer probes (in dependency order)

The legacy `1600m_buffer.gpkg` exposes every intermediate. Probe
each in dependency order; if a layer disagrees, every downstream
indicator inherits the disagreement. Stop at the first divergence
and fix.

| # | Layer (legacy GPKG) | Compare | Tolerance |
|---|---|---|---|
| 1 | `nodes` (14,617) | network node count, spatial coverage | count ± 1% |
| 2 | `edges` (20,739) | edge count, total length | edges ± 1%, length ± 0.5% |
| 3 | `intersections_osmnx_12m` (7,126) | post-12m-cleanup count | ± 2% (cleanup ordering) |
| 4 | `destinations` (2,214) | POI count per category | exact per category ± 1% |
| 5 | `aos_public` (733) | AOS count + total area | count ± 1%, area ± 0.5% |
| 6 | `pt_stops_headway` (792) | stop count + per-stop headway | exact stop count, headway ± 1 min |
| 7 | `indicators_sample_points` (33,613) | SP count + grid_cell containment | exact ± 0.5% |
| 8 | `sp_nearest_node_*` (per SP) | distance to nearest, per category | ± 5% (Dijkstra) |
| 9 | `sp_local_nh_avg_*_density` | 1000m-buffer densities | ± 5% |
| 10 | `sp_access_*_score` | binary parity (with default `scoring_method=binary`) | ≥ 99% exact |
| 11 | `sp_access_pt_any_score` / `sp_daily_living_score` / `sp_walkability_index` | match legacy formulas | ≥ 99% exact / Spearman ρ ≥ 0.99 |
| 12 | `indicators_100m_2020` (Family 4) | grid-cell aggregations | mean ± 2% |
| 13 | `indicators_region` (Family 5) | region-level | per-indicator ± 1% |

### 5.2 Tolerance rationale

- **Network/destinations/AOS/pt_stops** are deterministic from inputs once cleanup tolerances match; near-exact parity achievable.
- **Distances** depend on shortest-path engine. Pandana (legacy) vs rustworkx (v2) may differ in tie-breaking; expect ± 5% per-SP, ≤ 1% mean across all SPs.
- **Binary access scores** flip at d=500m. Most SPs have distances clearly above or below; near-threshold disagreements affect a small minority.
- **Aggregations** propagate distance variance to grid_cell (~1%) and region (<1%).
- **Walkability index** under within-city z-score: a single-SP comparison is sensitive (z depends on the whole city's mean/sd). Spearman correlation is the right metric.

## 6. Implementation order (M10.6 sub-slices)

| # | Sub-slice | Scope | Codex review |
|---|---|---|---|
| **6.1** | Strategy-pattern foundation | Add `ACCESS_SCORE_STRATEGIES` / `DAILY_LIVING_STRATEGIES` / `WALKABILITY_STRATEGIES` registries; update kernel signatures; update `AccessScoreParams` / `DailyLivingParams` / `WalkabilityParams` to carry strategy fields; defaults match legacy. **No deletions** — soft / weighted / benchmark stay as named strategies. | yes |
| **6.2** | Walkability decoupling | `benchmark` ObservationInput conditional on `reference_method`; resolver no longer auto-bootstraps in default mode (only when `fixed_benchmark` requested per project config). Bootstrap stays as opt-in. | yes |
| **6.3** | Parity harness scaffolding | `tests/parity/conftest.py` with Las Palmas inputs + reference loader; `tests/parity/test_las_palmas_parity.py` with all 13 layer probes (initially skipped). | no (read-only) |
| **6.4** | Layers 1–6 parity (loader-side) | network, intersections, destinations, AOS, pt_stops; debug + fix until probes pass. | yes per fix |
| **6.5** | Layers 7–9 parity (sample-point + distances + densities) | per-SP geometries + per-SP distances + per-SP densities. | yes per fix |
| **6.6** | Layers 10–11 parity (per-SP scores + composites) | binary access + sum daily-living + within-city walkability. With strategy defaults from 6.1 this should mostly work; this slice debugs residuals. | yes per fix |
| **6.7** | Layers 12–13 parity (Family 4 + 5 aggregations) | grid-cell aggregations + region-level. | yes per fix |
| **6.8** | Document residual divergences | `M10_LEGACY_PARITY_REPORT.md` with per-indicator stats (correlation, mean diff, max diff) + investigation notes for any indicator that doesn't meet tolerance. | review only |

## 7. Architecture-doc updates

`docs/architecture/`:

- **`11_INDICATOR_CATALOG.md`** — Family 1 / 3.2 / 3.3 prose updated to:
  > "Default reproduces legacy v0 (binary access; sum-of-3 daily living; within-city z-score walkability). Alternative methods (soft-threshold per Higgs 2019; weighted-mean-of-4 daily living; fixed-benchmark z-score per Liu et al. 2022) selectable per project; see [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md) §"Strategy parameters"."

- **`08_INDICATOR_AUTHORING.md`** — new §"Strategy parameters" documenting the registry pattern: how to add a new strategy (1 helper + 1 registry entry), how the params Pydantic model carries the strategy enum, how operators override.

- **`M10_INDICATOR_DESIGN.md`** — Pattern A reframed as "strategy-dispatched kernel" with three named strategies; Pattern D similarly reframed.

- **`M10_LEGACY_AUDIT.md`** — extend with the legacy/v2 divergence table from §2 above. Documents the historical context.

## 8. Stage-2 customization (out of M10 scope but enabled by 6.1)

Once 6.1 lands, operators have these levers via `ProjectConfig`:

```yaml
# Switch one project to soft-threshold per Higgs et al. 2019
indicators:
  sp_access_fresh_food_market_score:
    parameters: { scoring_method: soft_threshold, slope: 5 }

  # 4-component weighted daily-living
  sp_daily_living_score:
    parameters:
      combination_method: weighted_mean
      components: [fresh_food_market, convenience, pt_any, public_open_space_any]
      weights: { fresh_food_market: 0.25, convenience: 0.25, pt_any: 0.25, public_open_space_any: 0.25 }

  # Cross-city walkability normalization per Liu et al. 2022 25-city benchmark
  sp_walkability_index:
    parameters:
      reference_method: fixed_benchmark
```

Adding a NEW strategy is the same way as M10.4b kernels: one
function in `_kernels.py`, one registry entry, optionally one
new param field, one test case. No catalog migration. No
breaking change.

## 9. Ship gate for M10.6

- [ ] Strategy-pattern foundation (6.1) lands with codex approval; defaults match legacy formulas.
- [ ] Walkability decouple (6.2) lands; benchmark bootstrap is opt-in.
- [ ] Parity harness exists (6.3); all 13 layer probes are present (initially skipped, then enabled as 6.4–6.7 lands).
- [ ] **Per-SP binary access score parity ≥ 99%** of SPs match legacy exactly (per category).
- [ ] **Per-SP daily-living parity ≥ 99%** of SPs match legacy exactly.
- [ ] **Per-SP walkability Spearman ρ ≥ 0.99** vs legacy.
- [ ] **Grid-cell aggregations** mean differ from legacy by < 2%.
- [ ] **Region-level** indicators differ from legacy by < 1%.
- [ ] All 1095+ existing tests still pass; lint + mypy clean.
- [ ] M10.4c/d test fixtures updated: tests use the new default strategies.

If any tolerance not met, document with investigation note in
6.8 and explicit operator-visible disclaimer (e.g.
`upstream_version` qualifier).

## 10. After M10.6

Stage 1 (parity) is complete. v2 reproduces legacy v0 numbers
within tolerance for Las Palmas.

M11 (frontend) consumes the v2 catalog with the mental model
"these numbers are within 1% of the legacy v0 numbers for the
same inputs, with the active scoring strategy recorded in
`indicator_result_set.parameters_json`". The frontend can
display the active strategy in tooltips ("scoring: binary
threshold ≤ 500m").

Stage 2 (personalization rollout) — actively communicating the
strategy options to operators, building project-config UI for
the strategy switches — happens within M11/M12 frontend work,
NOT as a separate milestone.
