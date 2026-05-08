# M10 — Indicator Computation Design Synthesis

This document is a **design synthesis** for the M10 indicator
implementation. It is not a new architecture surface — docs 07-11
already specify the subsystem in full. This file maps every
M10-slice choice back to a docs-07-11 commitment, names what is
NOT yet captured in the existing docs, and states the design
choices specific to slice 10.4 (worker extension + kernel sharing
+ file layout + parameter models) for explicit review before
implementation.

The goal is operational coherence: every implementation choice
either (a) implements an existing architectural commitment
verbatim, or (b) is called out here as a *new* choice that
requires explicit approval.

## 1. Scope of this document

| Question | Answered in | This doc adds |
|---|---|---|
| What are the layers of the indicator subsystem? | `07_INDICATOR_ARCHITECTURE.md` §"Layered model" | — |
| What is the decorator IDL? | `08_INDICATOR_AUTHORING.md` | — |
| How does catalog sync work? | `09_INDICATOR_LIFECYCLE.md` | — |
| How does the worker resolve `IndicatorResultInput`? | `10_INDICATOR_EXECUTION.md` §"Worker contract" item 2 | implementation pointer |
| How does the worker resolve `grouped_by`? | `10_INDICATOR_EXECUTION.md` §"`grouped_by` resolution" | implementation pointer |
| What is the catalog of v1 indicators? | `11_INDICATOR_CATALOG.md` | — |
| What kernel-level patterns recur across the 25? | — | **§3 of this doc** |
| Where do shared kernel helpers live? | — | **§4 of this doc** |
| What is the file layout for `builtins/`? | — | **§5 of this doc** |
| What parameter models are shared? | hinted in `11_…` Family 1 + 3.2 | **§6 of this doc** |
| What is the worker-extension implementation scope? | spec'd in `10_…`; not yet implemented | **§7 of this doc** |
| Is the design industry-standard? | — | **§8 of this doc** |
| What gaps remain between spec and code? | — | **§9 of this doc** |

## 2. End-to-end coherence map

The flow from a user-authored decorator to a queryable indicator
result is a single arrow chain. Every step has a fixed seam:

```text
@indicator (Python module)
   │  authoring contract: 08_INDICATOR_AUTHORING.md
   ▼
catalog sync  →  curated.indicator_definition / _input / _dependency
   │  algorithm: 09_INDICATOR_LIFECYCLE.md
   ▼
DAG planner   →  input_fingerprint per node, reuse | recompute | block
   │  contract: 10_INDICATOR_EXECUTION.md §"Planner contract"
   ▼
worker        →  resolve typed inputs · open result_set · invoke kernel
   │              · bulk-write rows · close result_set · emit OL events
   │  contract: 10_INDICATOR_EXECUTION.md §"Worker contract"
   ▼
kernel        →  pure (ctx, inputs, params) → Iterable[IndicatorResultRow]
   │  contract: 10_INDICATOR_EXECUTION.md §"Compute kernel contract"
   ▼
curated.indicator_result_set + curated.indicator_result
   │  schema + invariants: 06_CANONICAL_DATA_MODEL.md
   ▼
serving views, materializers, API
   │  read-only projections; never canonical
   ▼
SvelteKit frontend / PMTiles / API consumers
```

**Result management** is canonical-rows-first: long-format
`indicator_result` rows are the durable answer; materializations
(MVT/PMTiles, COG, GeoJSON, GeoParquet, CSV) are post-write
projections registered in `catalog.file_asset` with
`role='materialization'`. This is the pattern used by Conveyal R5
(metric rows + tile pyramid), OpenTripPlanner Analyst (raster
metric + on-demand tiles), and Cube.dev (semantic-layer rows +
cached projections).

**Aggregation** is a worker-resolved projection of relationships,
not an indicator concern: declaring `grouped_by="grid_cell"` on
an `IndicatorResultInput` instructs the worker to walk
`feature_relationship` (direct) or
`feature_relationship_closure` (transitive) before handing the
kernel a `dict[parent_id, list[child_row]]`. The kernel performs
the math; the framework does the join. This is the pattern dbt
metrics + Cube.dev push down to SQL group-by; we push it into
the worker because spatial closures are not native SQL group-by
keys in DuckDB.

## 3. The 25 indicator decorators decompose into 6 kernel patterns

The canonical roster (`11_INDICATOR_CATALOG.md`, updated in this
same change) is **25 decorators** across six rosters: 8 + 2 + 2-gc
+ 3 + 5 + 5. Family 5.3 + 5.4 read two grid-cell direct
indicators (`local_nh_population_density`,
`local_nh_intersection_density`) which are themselves prerequisite
decorators (now Family 2-gc in the catalog). Those 25 decorators
instantiate six recurring kernel patterns:

| Pattern | Catalog rows | Kernel shape | Reusable helper |
|---|---|---|---|
| **A. Soft-threshold score** | Family 1 (8) | `score = 1 / (1 + exp(slope · (d − T) / T))` per ObservationInput row | `soft_threshold_score(distance_m, *, threshold_m, slope)` |
| **B-sp. Pass-through observation (sample_point)** | Family 2 (2) | `value = obs.value_numeric` at sample_point grain | `passthrough_obs(obs_iter)` |
| **B-gc. Pass-through observation (grid_cell)** | grid-cell direct (2) — `local_nh_population_density`, `local_nh_intersection_density` — see §13 | `value = obs.value_numeric` at grid_cell grain | same `passthrough_obs(obs_iter)` (grain-agnostic) |
| **C-max. Element-wise max** | Family 3.1 | per feature_id, `max(values)` across N upstream `IndicatorResultInput`s | `element_wise_max(input_rows_by_alias)` |
| **C-mean. Element-wise weighted mean** | Family 3.2 | per feature_id, `sum(w_i · v_i) / sum(w_i)` | `element_wise_weighted_mean(input_rows_by_alias, *, weights)` |
| **D. Z-score sum vs benchmark** | Family 3.3 | per feature_id, `Σ (v_i − μ_i) / σ_i` | `z_score_sum_against_benchmark(...)` |
| **E. Group-and-mean** | Family 4 (5) | per group_id, `mean(values)` over grouped rows | `grouped_mean(grouped_rows)` |
| **F. Group-and-population-weighted-mean** | Family 5 (5) | per group_id, `Σ (v · w) / Σ w` paired by feature_id | `grouped_population_weighted_mean(value_grouped, weight_grouped)` |

**Implication.** ~7 reusable kernel helpers + 25 thin decorator
declarations (8 + 2 + 2 + 3 + 5 + 5). The two grid-cell direct
pass-throughs share Pattern B's helper because the helper is
grain-agnostic — it doesn't care whether `feature_id` is a
sample_point or a grid_cell.

## 4. Where the abstractions live (kernel sharing)

```
src/ghsci/indicators/
├── decorator.py              ← existing — IndicatorSpec, @indicator
├── idl.py                    ← existing — Inputs, IndicatorContext, IndicatorResultRow
├── registry.py               ← existing — module-level registry
├── worker.py                 ← EXTEND (§7) — IndicatorResultInput + grouped_by
└── builtins/
    ├── __init__.py           ← imports all builtin modules (registers @indicator)
    ├── _kernels.py           ← NEW — 7 pure-functional helpers (Patterns A-F)
    ├── _params.py            ← NEW — shared Pydantic Params models
    ├── population_per_sqkm.py        ← existing canonical reference, untouched
    ├── access_scores.py              ← NEW — 8 Family-1 declarations
    ├── density.py                    ← NEW — 4 pass-through declarations
    │                                       (2 sample_point + 2 grid_cell;
    │                                        Pattern B-sp + B-gc)
    ├── composites.py                 ← NEW — 3 Family-3 declarations
    ├── grid_aggregations.py          ← NEW — 5 Family-4 declarations
    └── city_aggregations.py          ← NEW — 5 Family-5 declarations
```

**Why this layout, justified against alternatives:**

1. **Why not 25 files?** Repeats the soft-threshold formula 8×,
   the group-and-mean 5×, the population-weighted-mean 5×.
   Refactoring later is a 13-file edit instead of a 1-file edit.
2. **Why not 1 file?** Loses the 1:1 mapping with the catalog's
   family grouping. Reviewers reading `access_scores.py` should
   see all 8 access scores side-by-side and tell at a glance how
   they differ (just thresholds + observation keys + slugs).
3. **Why not declarative YAML?** The `@indicator` decorator + the
   Pydantic `IndicatorSpec` already provide the declarative
   surface. Adding YAML would re-derive what the decorator gives.
   Per `07_…` v1/v2 line, declarative authoring is a v2 item;
   not adding it here.
4. **Why prefix kernels with `_`?** Module-private. Indicator
   declarations import from `._kernels` and `._params`; nothing
   outside `builtins/` should. Enforced by a follow-up
   `TID251`-style import rule if needed.

## 5. The seven shared kernel helpers (precise signatures)

```python
# src/ghsci/indicators/builtins/_kernels.py
# Pure functional, deterministic, no I/O. Tested in isolation
# with hand-computed expected values.

def soft_threshold_score(
    distance_m: float | None, *, threshold_m: float, slope: float
) -> float:
    """Pattern A. None / NaN distance → 0 (asymptote). 8 callers
    (Family 1). Default params: threshold_m=500, slope=5 (Higgs
    et al. 2019 + GHSCI v0)."""

def passthrough_obs(
    obs_iter: Iterable[ObservationRow],
) -> Iterable[IndicatorResultRow]:
    """Pattern B. 2 callers (Family 2). Skips rows with
    value_numeric is None (quality_flag preserved)."""

def element_wise_max(
    input_rows_by_alias: dict[str, list[IndicatorResult]],
) -> Iterable[IndicatorResultRow]:
    """Pattern C-max. Emits one row per feature_id present in
    ALL inputs (intersection); else skipped. 1 caller (3.1)."""

def element_wise_weighted_mean(
    input_rows_by_alias: dict[str, list[IndicatorResult]],
    *,
    weights: dict[str, float],
) -> Iterable[IndicatorResultRow]:
    """Pattern C-mean. Per feature_id, weights[alias] · values[alias]
    summed and divided by Σ weights. Same intersection rule.
    1 caller (3.2)."""

def z_score_sum_against_benchmark(
    input_rows_by_alias: dict[str, list[IndicatorResult]],
    *,
    benchmark_obs: list[ObservationRow],
    component_to_alias: dict[str, str],
) -> Iterable[IndicatorResultRow]:
    """Pattern D. benchmark_obs carries per-component
    (mean, sd) keyed by attribute_key like
    `walkability_z_reference_<component>_mean`. 1 caller (3.3)."""

def grouped_mean(
    grouped_rows: dict[Any, list[IndicatorResult]],
) -> Iterable[IndicatorResultRow]:
    """Pattern E. Worker has already done the parent-relationship
    grouping; kernel just averages each group. 5 callers (Family 4)."""

def grouped_population_weighted_mean(
    value_grouped: dict[Any, list[IndicatorResult]],
    weight_grouped: dict[Any, list[ObservationRow]],
) -> Iterable[IndicatorResultRow]:
    """Pattern F. Per group_id, align value_rows + weight_rows
    by feature_id, emit Σ(v·w) / Σw. 5 callers (Family 5)."""
```

## 6. Shared parameter models

```python
# src/ghsci/indicators/builtins/_params.py

class AccessScoreParams(BaseModel):
    """8 Family-1 callers. Defaults match catalog Layer A."""
    threshold_m: int = 500
    slope: float = 5.0
    # extra="forbid", frozen=True via project Pydantic base

class DailyLivingParams(BaseModel):
    """1 Family-3.2 caller. Per-project YAML can rebalance."""
    weights: dict[str, float] = Field(default_factory=lambda: {
        "fresh_food_market":     0.25,
        "convenience":           0.25,
        "pt_any":                0.25,
        "public_open_space_any": 0.25,
    })

class WalkabilityParams(BaseModel):
    """1 Family-3.3 caller. Component → upstream-input alias map."""
    component_aliases: dict[str, str] = Field(default_factory=lambda: {
        "pop_density":          "pop_density",
        "intersection_density": "intersection_density",
        "daily_living":         "daily_living",
    })
```

Family 4 + 5 indicators have no shared params (group-and-mean
takes no tunables; weighted mean's only tunable is the weight
input, which is structural, not parametric).

## 7. Worker-extension scope (the spec-vs-code gap)

`docs/architecture/10_INDICATOR_EXECUTION.md` §"Worker contract"
items 2 + §"`grouped_by` resolution" specify three primitives
that the slice-6 worker (`src/ghsci/indicators/worker.py:202-238`)
does **not yet implement**. M10.4a closes this gap.

| Primitive | Spec section | Current code | M10.4a delta |
|---|---|---|---|
| `IndicatorResultInput` resolution | `10_…` §"Worker contract" item 2, third bullet | `worker.py:228-237` raises `IndicatorWorkerError("not yet supported by the slice-6 worker")` | **planner** resolves the upstream `result_set_id` (matching: status='succeeded', scenario_id, fingerprint, parameter and code-version constraints) and stamps it on the plan node; **worker** calls `IndicatorResultRepository.list_results(result_set_id)` (existing API) and validates status before reading rows. No `list_current_results(slug, …)` API is added — slug-only resolution would silently mix runs that differ in params/code/fingerprint, exactly the staleness the fingerprint exists to prevent. |
| `grouped_by` direct (one parent level — child's `feature_type.parent_type_slug` matches `grouped_by`) | `10_…` §"`grouped_by` resolution" step 3, "direct" branch | not implemented | wire the **existing** `FeatureRelationshipRepository.list_relationships_by_kind(relationship_kind="spatial_containment", child_type_slug=…, scenario_id=…)` method (defined in `src/ghsci/storage/interfaces/feature_relationship.py:137-148`). Single batch read returns all (child, parent) edges for that kind+type+scenario; the worker groups in-process by `parent_feature_id`. No new repository API. Family 4 (sample_point→grid_cell) AND Family 5 (grid_cell→region) both use this — `grid_cell.parent_type_slug='region'` makes Family 5 a direct relationship, NOT a closure walk. |
| `grouped_by` transitive (ancestor-of-type beyond immediate parent) | `10_…` §"`grouped_by` resolution" step 3, "transitive" branch | not implemented | wire the **existing** `FeatureRelationshipRepository.list_ancestors_of(...)` (`feature_relationship.py:115-123`) for per-row reverse closure lookups, OR add a new batch-of-kind closure read if the per-row pattern is too N+1 at scale. **No v1 indicator currently requires this primitive.** Implement and test it for spec coverage; do not block M10.4d on perf tuning. |

These are *implementation* of an already-documented contract,
not new architectural choices.

### 7.1 Fingerprint must include relationship lineage for grouped inputs

The current worker fingerprint (`worker.py:240-273`) hashes data
rows only — `(row_id, ingestion_run_id)` per resolved input. For
*grouped* inputs that is **insufficient**: a scenario that adds
or removes containment relationships (the typical scenario
overlay) without changing observation values would still hash to
the same fingerprint, so a grouped aggregation could be
incorrectly reused from the baseline scenario.

**M10.4a must extend `_compute_fingerprint`**: when an input
declares `grouped_by`, append the resolved relationship rows'
identity tuples (relationship id + ingestion_run_id; for
transitive lookups, the closure path id) to that input's
fingerprint payload. Acceptance test (Tier-3 contract): change
ONLY containment relationships under a scenario_id, re-request
the indicator, assert a new `result_set` is created (not a cache
hit). This is essential for scenario correctness and is called
out in `10_…` §"`grouped_by` resolution" step 6 ("the closure
is part of the same lineage") but is not yet realized in code.

### 7.2 Multi-input alignment

Family 5 takes two `grouped_by="region"` inputs — a value + a
weight. The worker resolves and groups each input independently
→ kernel receives two `dict[group_id, list[row]]` aligned on the
same key. Alignment at compute time is the kernel's job
(`_kernels.grouped_population_weighted_mean`). Keeping the
worker generic over the grouping primitive is deliberate;
per-indicator alignment logic in the worker would be a leaky
abstraction.

## 8. Industry-standard checks

The design choices map to widely-used patterns. A reviewer can
challenge any of these by naming a more appropriate pattern.

| Choice | Pattern in industry |
|---|---|
| Functional-core / imperative-shell (kernel vs worker) | Brandon Rhodes, *The Clean Architecture in Python*; same model dbt uses for `materializations` vs `compile`. |
| Long-format result rows + projections | Cube.dev semantic layer; OpenTripPlanner Analyst (rows + tile pyramid); Conveyal R5. |
| Repository ports for storage abstraction | Hexagonal architecture (Cockburn 2005); Django ORM + alternative backends. |
| Fingerprint-based cache reuse | dbt model state hashing; Bazel build graph; Nix store hashes. |
| OpenLineage events at task granularity | OpenLineage spec v1; default in Airflow 2.7+, dbt-core 1.5+, Marquez. |
| `@decorator` as authoring surface | dbt sources/models, Prefect tasks, Dagster ops, Pandas TA indicators, scikit-learn estimators. |
| Closure table for spatial containment | Joe Celko, *Trees and Hierarchies in SQL*; PostGIS `ltree` on hierarchy queries. |
| Pure pure-Python kernels with Pydantic typed inputs | Pandera, scikit-learn pipelines, FastAPI request models. |
| `value_numeric` / `value_text` / `value_json` value-column-union | Generic-attribute table pattern (Fowler); EAV with type constraints. |
| Soft-threshold scoring formula | Higgs et al. 2019 (the reference paper for the catalog); also used in WHO Urban Health Equity Assessment. |
| Population-weighted regional aggregation | Standard in epidemiology (DALY weighting); GHSCI v0 inherits from Liu et al. 2022 *Lancet GH*. |

No invented patterns; every choice is sourced.

## 9. Spec-vs-code gap summary (status before M10.4)

| Area | Specified in | Implemented in | Gap |
|---|---|---|---|
| Decorator IDL + sync algorithm | 08, 09 | `decorator.py`, `registry.py` | none |
| Planner contract | 10 §"Planner contract" | M6 planner | none material |
| Worker FeatureInput / ObservationInput resolution | 10 §"Worker contract" 2 (1st-2nd bullets) | `worker.py:210-227` | none |
| Worker IndicatorResultInput resolution | 10 §"Worker contract" 2 (3rd bullet) | NOT implemented | **M10.4a** |
| Worker grouped_by direct (sample_point→grid_cell, grid_cell→region) — covers all v1 indicators | 10 §"`grouped_by` resolution" 3 (direct) | NOT implemented | **M10.4a** |
| Worker grouped_by transitive (closure walk, e.g. sample_point→region) | 10 §"`grouped_by` resolution" 3 (transitive) | NOT implemented | M10.4a (spec coverage; no v1 indicator uses it) |
| Fingerprint inclusion of relationship lineage for grouped inputs | 10 §"`grouped_by` resolution" step 6 (implicit) | NOT implemented (worker hashes data rows only) | **M10.4a (§7.1 of this doc)** |
| `result_set` lifecycle (running → succeeded/failed) | 10 §"Worker contract" 4-7 | `worker.py:82-180` | none |
| Bulk-write atomicity | 10 §"Failure semantics" | covered by `transactions.atomic()` | none |
| OpenLineage events (per-task) | 10 §"Observability" | implemented behind config flag | none |
| Materializations | 10 §"Materialization" | NOT implemented | post-M10 (lazy on first request) |
| 25 indicator decorators (8 + 2 + 2-gc + 3 + 5 + 5) | 11 (full roster) | only `population_per_sqkm` | **M10.4c + M10.4d** |
| Reference benchmark | 11 §3.3, 04 Layer A | NOT implemented | **M10.5** |

## 10. Slice ordering rationale

```text
M10.4a  worker extension (framework only, no indicators)
        ↓ unblocks
M10.4b  _kernels.py + _params.py (foundation, no decorators)
        ↓ unblocks
M10.4c  Family 1 + 2 + 3 (13 indicators, depends on 10.4a + 10.4b)
        ↓ independent of 10.4d's tests
M10.4d  Family 4 + 5 (10 indicators, depends on 10.4a direct-grouping primitive)
        ↓ unblocks
M10.5   Reference benchmark (one indicator's data dep)
```

Each sub-slice ships through codex review independently.
M10.4a is highest-risk (grouped-input fingerprint + direct-relationship batch lookup semantics); M10.4b is
lowest (pure functions, hand-computable test fixtures);
M10.4c + M10.4d are mostly mechanical once their preconditions
land.

## 11. Open questions for adversarial review

These are explicit invitations for the codex pass:

1. **Is `_kernels.py` the right level of sharing?** Alternative: a
   class-based strategy hierarchy (`AccessScoreKernel`,
   `GroupedMeanKernel`, …). Argument against classes: each
   indicator's kernel is a single `yield from helper(...)` — a
   class adds state with no state to hold. Argument for: easier
   to subclass for slight variations. Verdict: pure functions
   for v1; revisit if a real subclass need appears.

2. **Should the worker materialize grouped inputs eagerly or
   lazily?** Spec says eagerly (`dict[group_id, list[row]]`);
   alternative is a lazy iterator that streams. Eager wins for
   v1 because grouped means / weighted means need a full pass
   anyway; lazy adds complexity without payoff.

3. **Is two-`grouped_by` alignment in the kernel the right
   abstraction boundary?** Alternative: worker zips and hands
   the kernel `dict[group_id, list[(value, weight)]]`. Drawback:
   the worker has to know the kernel wants pairs, not arbitrary
   N-way alignment. Keeping it in the kernel matches scikit-learn
   pipeline composition: the framework hands you typed inputs;
   you compose. Verdict: kernel side is the right boundary.

4. **`AccessScoreParams` as one shared model vs 8 per-indicator
   models.** Shared wins: one place to override across all 8
   when an operator wants `threshold_m=400` city-wide. Per-indicator
   wins: independent override per indicator. v0 used a single
   shared model; v1 follows. Operators who need per-indicator
   overrides use the per-indicator override surface in
   ProjectConfig (already supported by the parameter resolution
   chain in `04_…` Layer B).

5. **Direct vs transitive grouping for v1**. Family 5
   (`grouped_by="region"` on grid_cell-grain inputs) is a *direct*
   parent relationship because `grid_cell.parent_type_slug='region'`.
   No v1 indicator requires the transitive (closure-walk) path.
   Implementing transitive support for spec coverage is fine, but
   M10.4a's hot-path correctness depends on the *direct*
   relationship lookup; the transitive path is exercise-only.
   Worth verifying that `feature_relationship` has an index on
   `(child_feature_id, kind)` to make direct lookups O(log n) at
   scale (the closure index is irrelevant for direct lookups).

## 12. Acceptance criteria for "the indicator subsystem is
   coherent and industry-standard"

After M10.4a + M10.4b + M10.4c + M10.4d + M10.5 ship:

- [ ] All **25** catalog indicators (Family 1×8 + Family 2×2 +
      Family 2-gc×2 + Family 3×3 + Family 4×5 + Family 5×5) are
      registered and pass their Tier-2 unit tests against
      hand-computed expected values. The two grid-cell direct
      densities (`local_nh_population_density`,
      `local_nh_intersection_density`) are explicit acceptance
      items — Family 5.3/5.4 cannot ship without them.
- [ ] Tier-3 contract tests pass on both backends (memory +
      duckdb), exercising every input kind and both `grouped_by`
      paths (direct + transitive).
- [ ] Tier-4 integration test runs the full Family-1 → Family-5
      chain on a synthetic 4-cell region and produces the
      expected city-grain population-weighted walkability number.
- [ ] OpenLineage events emit on `START` / `COMPLETE` / `FAIL`
      for every indicator run (per
      `DeploymentConfig.lineage.emit_per_task=true`).
- [ ] Fingerprint reuse works: re-requesting an indicator with
      identical inputs returns the cached `result_set` without
      kernel invocation.
- [ ] Scenario overlay flows through to indicator results:
      requesting an indicator with a non-null `scenario_id`
      produces a distinct `result_set` carrying the scenario id;
      the kernel does not branch on it.
- [ ] No `import duckdb` in `src/ghsci/indicators/builtins/*`
      (enforced by the `TID251` lint rule).
- [ ] No reads of `curated.*` / `serving.*` from kernels.
- [ ] **Fingerprint changes when ONLY containment relationships
      change** (Tier-3 test under a scenario overlay). Reuse must
      not fire for grouped inputs whose grouping has shifted.
- [ ] **Composite indicator (Family 3.x) reading via
      `IndicatorResultInput` reads from the planner-resolved
      upstream `result_set_id`**, not by slug-and-scenario only.
      Verify in a test where two upstream result_sets exist for
      the same slug+scenario but different fingerprints; only the
      planner-selected one is read.

If any of these fail post-implementation, the design has drifted
from the architecture commitments and needs explicit
re-approval.

## 13. Catalog reconciled with this design

`docs/architecture/11_INDICATOR_CATALOG.md` was updated in the
same change to:

- Raise the official v1 total to **25 indicators** (8 + 2 + 2-gc + 3 + 5 + 5).
- Add a "Family 2-gc — Grid-cell direct densities" sub-section
  for `local_nh_population_density` + `local_nh_intersection_density`.
- Correct Family 5's grouping description from "transitive
  closure walk" to **direct parent relationship**
  (`grid_cell.parent_type_slug='region'`, depth=1).

After this change, 11_… and M10_INDICATOR_DESIGN.md are
internally consistent: pattern decomposition, file layout, and
worker-extension scope all match the canonical roster.

## Cross-references

- `07_INDICATOR_ARCHITECTURE.md` — system model, layered model,
  fixed design constraints.
- `08_INDICATOR_AUTHORING.md` — decorator IDL.
- `09_INDICATOR_LIFECYCLE.md` — sync algorithm, validation
  surfaces.
- `10_INDICATOR_EXECUTION.md` — planner / worker / kernel /
  `grouped_by` resolution / failure semantics.
- `11_INDICATOR_CATALOG.md` — 25-indicator roster.
- `06_CANONICAL_DATA_MODEL.md` — `feature_relationship_closure`,
  value-column-union invariant, fingerprint composition.
- `M10_PLAN.md` — slice-by-slice scope.
- `M10_LEGACY_AUDIT.md` — what legacy v0 carries that M10 must
  capture.
