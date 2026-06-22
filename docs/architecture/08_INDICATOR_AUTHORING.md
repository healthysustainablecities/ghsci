# Indicator Authoring

This document is the **contributor surface** for the indicator subsystem. Read it if you are adding, changing, or deprecating an indicator. It assumes you have skimmed [`07_INDICATOR_ARCHITECTURE.md`](07_INDICATOR_ARCHITECTURE.md) for the layered model.

You should be able to ship a first version of a new indicator after reading *only this document*. If you find yourself needing to read [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md) or [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md) just to understand the authoring surface, this document is incomplete — please flag it.

## The authoring surface in one minute

Adding an indicator is **one Python module** with **one decorated function**.

```text
src/ghsci/indicators/builtins/<your_slug>.py

  @indicator(slug=..., name=..., computation_kind=..., result_grain=...,
             value_type=..., unit=..., inputs={...}, parameters={...},
             materializations=[...])
  def compute_<your_slug>(ctx, inputs, params):
      ...
      yield IndicatorResultRow(feature_id=..., value=..., ...)
```

No database migration. No manual catalog insert. No backend-specific SQL. Catalog sync picks up the registered indicator at the next server start (see [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md)).

## Indicator IDL: Pydantic v2 is the single source of truth

Every typed surface of the indicator subsystem — the `Input` discriminated union, the `parameters` schema, the `IndicatorResultRow`, the `IndicatorContext` — is a **Pydantic v2 model**. The catalog's JSON-Schema columns (`parameters_json`, `materializations_json`) are *generated* from the models via `.model_json_schema()`. Hand-written JSON Schema is forbidden in indicator code.

This rule keeps **one source of truth** for every type. Drift between decorator validation, catalog persistence, planner input checks, the public API contract, and the frontend form generator is impossible because they all derive from the same Pydantic models.

Rules:

- `FeatureInput`, `ObservationInput`, `IndicatorResultInput`, `AssetInput`, `ParameterInput` are Pydantic models with `model_config = {"extra": "forbid"}` and a discriminated union via Pydantic's `Tag`/`Discriminator` (the literal `input_kind`).
- The `parameters` argument of `@indicator` is a Pydantic model class (not a dict). The decorator generates the JSON Schema; sync writes it.
- `IndicatorResultRow` is a Pydantic model with a `value` field whose type is consistent with the decorator's `value_type` (sync enforces; see `09_INDICATOR_LIFECYCLE.md`).
- The public catalog API (`GET /api/v1/indicators`) returns the same models that the decorator consumes — the API contract is *generated*, never hand-coded.

Note: `parameters` must be a Pydantic model class (`type[BaseModel] | None`). The decorator stores it on the spec as `parameters_model` and generates its JSON Schema for the catalog (`parameters_json`). Dict-shaped `parameters` are not accepted.

### Pydantic v2 lock-in (acknowledged tradeoff)

Choosing Pydantic v2 as the IDL is a deliberate commitment, not a default. Acknowledged tradeoffs:

- **Library coupling.** The IDL surface (decorators, `Input` classes, `IndicatorResultRow`, parameters, public API contracts) imports Pydantic types directly. Replacing Pydantic with msgspec, attrs + jsonschema, or dataclasses would touch every IDL-bearing module.
- **Version coupling.** Pydantic v3, if it ships with breaking changes, would require a coordinated migration. Mitigation: most GHSCI usage is the well-established subset (model classes, field validators, JSON Schema generation) that has been stable across v2 minor releases.
- **Why we accept the lock-in:** Pydantic v2 is the FastAPI-native answer; the same models drive request/response validation, OpenAPI generation, and frontend SDK generation. Alternatives that decouple from Pydantic (`msgspec`, generic dataclasses) sacrifice this end-to-end IDL pipeline for an abstraction we have no concrete pressure to use.

If a future need to decouple from Pydantic emerges, the change is **bounded refactoring across the IDL-bearing modules**, not an architectural redesign. The contract — typed inputs, generated JSON Schema, declared output types — is preserved across any underlying library swap.

## Decorator signature (target shape)

```text
@indicator(
    # Identity
    slug: str,                          # snake_case; stable; the public ID
    name: str,                          # human-readable label
    description: str,                   # one paragraph; appears in API/UI
    category: str | None = None,        # optional grouping label
    version: str = "1",                 # free-text version label (v1)

    # Computation kind
    computation_kind: Literal["direct", "derived", "composite"],
    # direct    — reads observations / features only; one indicator -> result rows
    # derived   — reads features + observations + assets; produces a new metric
    # composite — combines other indicators' results (weighted or otherwise)

    # Result shape
    result_grain: str,                  # feature_type slug receiving result rows
    applies_to: list[str] | None = None, # other compatible feature types
    value_type: Literal["numeric", "integer", "boolean",
                        "text", "categorical",
                        "object", "array"],
    unit: str | None = None,            # e.g. "people_per_km2", "minutes"
    valid_min: float | None = None,
    valid_max: float | None = None,
    aggregation_method: Literal["sum", "mean", "median",
                                "min", "max", "weighted_mean"] | None = None,

    # Inputs (typed discriminated union — see below)
    inputs: dict[str, Input],

    # Parameters: a Pydantic model class (decorator generates its JSON Schema;
    # stored on the spec as `parameters_model`)
    parameters: type[BaseModel] | None = None,

    # Optional output materializations (lazy in v1)
    materializations: list[Literal["geojson", "mvt", "cog",
                                   "geoparquet", "csv"]] = [],
)
def compute_fn(ctx, inputs, params): ...
```

### Field rules

- `slug`: snake_case, stable, must be unique in the registry. Changing the slug is treated as deletion + insertion (see lifecycle). Choose carefully.
- `version`: free text in v1. Bump it when you change kernel logic so the fingerprint changes and downstream caches recompute.
- `result_grain`: must reference an existing `feature_type.type_slug`. Sync rejects unknown grains.
- `value_type`: drives the value-column-union invariant in `06_CANONICAL_DATA_MODEL.md`. Changing it on an existing indicator is a breaking change → new slug.
- `unit`: required for numeric indicators that have one. Use stable strings (`people_per_km2`, `meters`, `minutes`); do not encode source-specific hints.
- `aggregation_method`: declares how this indicator rolls up to coarser grains (`sum` / `mean` / `median` / `min` / `max` / `weighted_mean`). Leave it `None` (the default) if rollup is not meaningful.
- `parameters`: a Pydantic model class describing parameter names, types, defaults, and constraints (the decorator generates the JSON Schema and stores the class on the spec as `parameters_model`). The planner validates parameter values per request. A dict is **not** accepted.
- `materializations`: declared kinds are *available*; they are not produced eagerly in v1. See `10_INDICATOR_EXECUTION.md`.

## Typed input DSL

`inputs` is a dict from alias to a typed input object. The alias is what the kernel receives in `inputs.<alias>`.

```mermaid
classDiagram
    class Input {
      <<discriminated union>>
      +str alias
      +bool required
      +str cardinality   "one|many"
      +dict filters
    }
    class FeatureInput {
      +str feature_type_slug
    }
    class ObservationInput {
      +str attribute_key
      +str feature_type_slug?
    }
    class IndicatorResultInput {
      +str dependency_indicator_slug
      +float weight?
    }
    class AssetInput {
      +str asset_role
      +str format?
    }
    class ParameterInput {
      +str parameter_key
    }
    Input <|-- FeatureInput
    Input <|-- ObservationInput
    Input <|-- IndicatorResultInput
    Input <|-- AssetInput
    Input <|-- ParameterInput
```

| Class | When to use | Maps to `indicator_input.input_kind` |
|---|---|---|
| `FeatureInput` | The kernel needs spatial objects of a given feature type (grid cells, regions, POIs, network nodes). | `feature` |
| `ObservationInput` | The kernel needs measured/derived attribute values about features (population, NDVI, count). | `observation` |
| `IndicatorResultInput` | The kernel composes another indicator's results (composites; chained metrics). | `indicator_result` |
| `AssetInput` | The kernel needs to read a registered file asset directly (raster zonal stats over a COG). Prefer `ObservationInput` over `AssetInput` once the upstream zonal-stats step has materialized observations — assets are for low-level processing indicators. | `asset` |
| `ParameterInput` | A parameter that is logically an input rather than a tuning knob. Rare. | `parameter` |

Common fields on every input:

- `required: bool = True` — when `False`, the kernel must handle the alias being absent.
- `cardinality: "one" | "many" = "many"` — `"one"` enforces a single resolved row at plan-time.
- `filters: dict | None` — declarative filter (e.g. `{"is_current": true}`); applied by the worker via the repository port.
- `grouped_by: feature_type_slug | None` (only meaningful on `IndicatorResultInput` and `ObservationInput`) — declares cross-grain aggregation. The worker resolves the input by joining the underlying child rows to the parent specified by `grouped_by`: - **Direct parent** (one level): if `grouped_by` matches the child's `feature_type.parent_type_slug`, the worker reads `feature_relationship` rows of kind `spatial_containment` directly. - **Transitive ancestor** (multi-level): if `grouped_by` names a coarser type that is an ancestor of the child's parent type (e.g. `grouped_by="region"` on `sample_point` inputs, where `sample_point → grid_cell → region`), the worker reads transitive descendants via `list_descendants_of`, which **recomputes on read** by walking the base `feature_relationship` edges (a recursive CTE in the duckdb adapter, the single v1 backend) — there is no materialized closure table, and at depth ≤ 2 the walk is sub-millisecond. The result handed to the kernel is uniform — `dict[parent_feature_id, list[ChildRow]]` — regardless of whether the relationship is direct or transitive. Used by the entire class of grid-cell and city-grain aggregation indicators (~30% of the GHSCI indicator catalog). See worked example below; see [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md), "`curated.feature_relationship`" and "Transitive containment reads" for the underlying model.

**Scope of `grouped_by` (containment-style only).** The field walks *transitive containment-style* relationships only — currently `spatial_containment`. It does **not** walk `network_proximity` or `euclidean_proximity` — those are non-transitive and many-to-many, with parameters (distance threshold, metric) that don't fit the grouping shape. Future transitive kinds added to the enum (e.g. an administrative-hierarchy kind) extend `grouped_by`'s scope automatically.

For proximity-based aggregation ("count of PT stops within 800 m of each grid cell"), the recommended pattern is:
  1. The accessibility-style loader precomputes the metric and persists it as observations on the parent feature (`count_pt_stops_within_800m_network` on `grid_cell`).
  2. The indicator declares an `ObservationInput` for that attribute_key with no `grouped_by` — the observation is already at the right grain.

This keeps `grouped_by` semantically clean (it means "walk the containment tree") and pushes proximity-based aggregation into the loader layer where it belongs (see `05_DATA_PIPELINE.md`, "Network-derived metrics live in observations").

## Concrete schemas

Pydantic v2 models implementing the decorator surface and the kernel contract. Naming conventions per `04_CONFIGURATION_MANAGEMENT.md`, "Naming conventions (canonical reference for all schemas)" — applied uniformly across this doc and the others.

### `IndicatorSpec` — the decorator's accepted argument shape

```text
IndicatorSpec  (validated when `@indicator(...)` is invoked)

  # ---- Identity ----
  slug                              str               # snake_case; stable; public ID
  name                              str               # human-readable label
  description                       str               # one paragraph; appears in API/UI
  category                          str | None        = None
  version                           str               = "1"  # free-text label

  # ---- Computation kind ----
  computation_kind                  Literal["direct", "derived", "composite"]

  # ---- Result shape ----
  result_grain                      str               # feature_type.type_slug
  applies_to                        list[str]         = []
                                                      # additional compatible
                                                      # feature_type slugs
  value_type                        Literal["numeric", "integer", "boolean",
                                            "text", "categorical",
                                            "object", "array"]
  unit                              str | None        = None
                                                      # e.g. "people_per_km2",
                                                      #      "metres", "minutes"
  valid_min                         float | None      = None
  valid_max                         float | None      = None
  aggregation_method                Literal["sum", "mean", "median",
                                            "min", "max",
                                            "weighted_mean"] | None = None

  # ---- Inputs ----
  inputs                            dict[str, Input]  # keyed by alias

  # ---- Parameters ----
  parameters_model                  type[BaseModel] | None = None
                                                      # a Pydantic model class
                                                      # (NOT a JSON Schema dict);
                                                      # the decorator arg is named
                                                      # `parameters`, the IndicatorSpec
                                                      # field is `parameters_model`;
                                                      # JSON Schema is generated
                                                      # via .model_json_schema()
                                                      # per the IDL pipeline

  # ---- Materializations (optional projections; lazy in v1) ----
  materializations                  list[Literal["geojson", "mvt", "cog",
                                                 "geoparquet", "csv"]] = []

  # ---- Implementation reference (set by the decorator, not authored) ----
  implementation_ref                str               # dotted path to the kernel function
```

### `Input` — discriminated union over typed input kinds

```text
Input  (tagged union; discriminator = "kind")

  FeatureInput
    kind                            Literal["feature"] = "feature"
    feature_type_slug               str               # validated against catalog
    required                        bool              = True
    cardinality                     Literal["one", "many"] = "many"
    filters                         dict[str, Any]    = {}  # repository-applied
    grouped_by                      str | None        = None  # not meaningful here

  ObservationInput
    kind                            Literal["observation"] = "observation"
    attribute_key                   str
    feature_type_slug               str | None        = None  # optional scope
    required                        bool              = True
    cardinality                     Literal["one", "many"] = "many"
    filters                         dict[str, Any]    = {}
    grouped_by                      str | None        = None
                                                      # parent feature_type_slug
                                                      # for cross-grain aggregation

  IndicatorResultInput
    kind                            Literal["indicator_result"] = "indicator_result"
    dependency_indicator_slug       str               # validated against catalog
    weight                          float | None      = None
                                                      # composite weighting
    required                        bool              = True
    cardinality                     Literal["one", "many"] = "many"
    filters                         dict[str, Any]    = {}
    grouped_by                      str | None        = None

  AssetInput
    kind                            Literal["asset"]  = "asset"
    asset_role                      str               # e.g. "raster", "graph_index"
    format                          str | None        = None  # hint
    required                        bool              = True
    cardinality                     Literal["one", "many"] = "one"

  ParameterInput  (rare; usually use the `parameters` model instead)
    kind                            Literal["parameter"] = "parameter"
    parameter_key                   str
    required                        bool              = True
```

### `IndicatorResultRow` — what the kernel yields

```text
IndicatorResultRow

  feature_id                        UUID                # references curated.feature.id
  value                             float | int | bool | str | dict | list
                                                        # union; the worker writes
                                                        # the matching value_*
                                                        # column per value_type
  quality_flag                      QualityFlag         = "ok"
                                                        # null | ok | low_coverage |
                                                        # imputed | interpolated |
                                                        # suspect
  confidence                        float | None        = None  # in [0.0, 1.0]
  lineage_json                      dict[str, Any]      = {}
                                                        # optional row-level lineage;
                                                        # most rows inherit lineage
                                                        # via result_set_id
```

The kernel returns `Iterable[IndicatorResultRow]`. The worker bulk-writes these to `curated.indicator_result` per `10_INDICATOR_EXECUTION.md`.

### `Inputs` — what the kernel receives

```text
Inputs                              # constructed by the worker, given to the kernel
                                    # one attribute per declared input alias

  <alias>                           # for each entry in IndicatorSpec.inputs:
                                    #   FeatureInput     -> FeatureRows
                                    #   ObservationInput -> ObservationRows | dict[parent_id, ObservationRows]
                                    #   IndicatorResultInput -> IndicatorResultRows | dict[parent_id, IndicatorResultRows]
                                    #   AssetInput       -> FileAssetHandle
                                    #   ParameterInput   -> the resolved value
                                    # The dict[parent_id, ...] form is used iff
                                    # the input declared `grouped_by`.

  # Underlying row types (returned by the worker via repository ports;
  # kernels treat them as iterables of typed rows):

FeatureRow
    id                              UUID
    feature_type_slug               str
    geometry                        Geometry            # shapely / GeoJSON-shaped
    name                            str | None
    attributes                      dict[str, Any]      = {}  # per-source extras

ObservationRow
    id                              UUID
    feature_id                      UUID
    attribute_key                   str
    value_type                      ValueType
    value                           float | int | bool | str | dict | list
                                                        # union; the row carries
                                                        # the populated value_*
                                                        # field as `value`
    unit                            str | None
    quality_flag                    QualityFlag | None
    valid_from                      datetime
    valid_to                        datetime | None

IndicatorResultRowRead              # same shape as IndicatorResultRow plus
                                    # result_set_id and the joining feature_id
    result_set_id                   UUID
    feature_id                      UUID
    value                           float | int | bool | str | dict | list
    quality_flag                    QualityFlag | None
    confidence                      float | None

FileAssetHandle
    id                              UUID
    path                            Path                # resolved local path
    format                          str
    crs                             str | None          # native CRS if non-WGS84
    metadata                        dict[str, Any]      = {}
```

### `IndicatorContext` — the runtime context passed to the kernel

```text
IndicatorContext  (src/ghsci/indicators/idl.py; read-only from the kernel's perspective)

  project_id                        ProjectId
  task_id                           TaskId
  result_set_id                     IndicatorResultSetId
  indicator_slug                    str
  code_version                      str                 # git-sha + package-version
  config_snapshot_id                ConfigSnapshotId
  scenario_id                       ScenarioId | None   # baseline = None
  network_mode                      str | None          # travel-mode run dim
                                                        # (walking/cycling/driving)
  work_dir                          Path                # per-task scratch
  artifacts_dir                     Path                # per-task artifact tree
```

The v1 `IndicatorContext` carries exactly those fields. The resolved `params`
and typed `inputs` are passed as **separate arguments** when the worker invokes
the kernel — `kernel(ctx, inputs, params)` — they are not attributes on the
context. The context does **not** expose repository ports, a scratch
`DuckDBRuntime`/session, a `logger`, or a `cancellation_token` (cancellation is
the worker's responsibility — it transitions a `running` result set to
`cancelled`). The kernel may NOT read repository ports, files outside
`ctx.work_dir` / `ctx.artifacts_dir`, or canonical tables directly. The
`IndicatorContext` is intentionally narrow.

### Closed enums (referenced above; sourced from `/catalog/*`)

```text
ValueType    = Literal["numeric", "integer", "boolean", "text",
                       "categorical", "object", "array"]

QualityFlag  = Literal["ok", "low_coverage", "imputed",
                       "interpolated", "suspect"]   # plus None

InputKind    = Literal["feature", "observation", "indicator_result",
                       "asset", "parameter"]

ComputationKind = Literal["direct", "derived", "composite"]

AggregationMethod = Literal["sum", "mean", "median",
                            "min", "max", "weighted_mean"]

MaterializationKind = Literal["geojson", "mvt", "cog",
                              "geoparquet", "csv"]
```

These vocabularies are exposed via the catalog API (`GET /api/v1/catalog/{value-types,quality-flags,…}`) so frontends and SDKs do not hardcode them.

## Two worked examples

### Example 1 — direct: `population_per_sqkm`

```python
from ghsci.indicators import indicator
from ghsci.indicators import FeatureInput, ObservationInput
from ghsci.indicators import IndicatorResultRow


@indicator(
    slug="population_per_sqkm",
    name="Population density",
    description="Population per square kilometre at the result grain.",
    category="population",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="people_per_km2",
    valid_min=0,
    aggregation_method="weighted_mean",
    inputs={
        "cells": FeatureInput(feature_type_slug="grid_cell", cardinality="many"),
        "population": ObservationInput(
            attribute_key="population_total_2020",
            feature_type_slug="grid_cell",
            cardinality="many",
        ),
    },
    parameters={
        "type": "object",
        "properties": {
            "minimum_value": {"type": "number", "default": 0.0,
                              "description": "Drop result rows below this density."},
        },
    },
    materializations=["mvt", "geojson"],
)
def compute_population_per_sqkm(ctx, inputs, params):
    pop_by_feature = {row.feature_id: row.value for row in inputs.population}
    minimum = params["minimum_value"]
    for cell in inputs.cells:
        area_km2 = _area_km2(cell.geometry)  # local helper
        if area_km2 <= 0:
            continue
        people = pop_by_feature.get(cell.feature_id, 0.0)
        density = people / area_km2
        if density < minimum:
            continue
        yield IndicatorResultRow(
            feature_id=cell.feature_id,
            value=density,
            quality_flag=None,
            confidence=None,
            lineage=None,
        )
```

What this example demonstrates:

- A direct indicator that combines `FeatureInput` (geometries) and `ObservationInput` (values).
- Parameter use (`minimum_value`).
- Streaming `yield` so large grids stay memory-friendly.
- No canonical I/O in the kernel; no `import duckdb`.

### Example 2 — composite: `healthy_neighborhood_index`

```python
from ghsci.indicators import indicator
from ghsci.indicators import IndicatorResultInput
from ghsci.indicators import IndicatorResultRow


@indicator(
    slug="healthy_neighborhood_index",
    name="Healthy neighborhood index",
    description="Weighted composite of accessibility, density, and green-space scores.",
    category="composite",
    version="1",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="index_0_to_1",
    valid_min=0,
    valid_max=1,
    aggregation_method="weighted_mean",
    inputs={
        "access": IndicatorResultInput(
            dependency_indicator_slug="walkable_poi_access",
            weight=0.5,
        ),
        "density": IndicatorResultInput(
            dependency_indicator_slug="population_per_sqkm",
            weight=0.3,
        ),
        "green": IndicatorResultInput(
            dependency_indicator_slug="green_space_share",
            weight=0.2,
        ),
    },
    parameters={
        "type": "object",
        "properties": {
            "weights": {
                "type": "object",
                "description": "Optional override map {input_alias -> weight}; "
                               "must sum to 1.0 if provided.",
                "additionalProperties": {"type": "number"},
            },
        },
    },
    materializations=["mvt"],
)
def compute_healthy_neighborhood_index(ctx, inputs, params):
    weights = _resolve_weights(inputs, params.get("weights"))  # decorator defaults vs override
    by_feature: dict = {}
    for alias, w in weights.items():
        for row in getattr(inputs, alias):
            slot = by_feature.setdefault(row.feature_id, {"sum": 0.0, "covered": 0.0})
            slot["sum"] += w * row.value
            slot["covered"] += w
    for feature_id, slot in by_feature.items():
        if slot["covered"] <= 0:
            continue
        yield IndicatorResultRow(
            feature_id=feature_id,
            value=slot["sum"] / slot["covered"],
            quality_flag=None,
            confidence=slot["covered"],  # how much of the weight schema was covered
            lineage=None,
        )
```

What this example demonstrates:

- A composite that depends on **other indicators** via `IndicatorResultInput`. Catalog sync writes one `indicator_dependency` row per upstream slug automatically.
- Decorator-declared default weights with an optional per-request override through `parameters`.
- Use of `confidence` to record how much of the weight schema actually produced a value for each feature.

The third archetype, `derived`, is between these two: it consumes features + observations (like Example 1) but produces a metric whose semantics are not themselves an observation (like Example 2). No separate worked example is needed — pattern-match by combining the two above.

### Example 3 — cross-grain aggregation: `pct_access_500m_fresh_food_market`

Many GHSCI indicators are produced at one feature grain (sample point) and aggregated up to a coarser grain (grid cell, then region/city). The reference repo's `pct_access_500m_*` family alone has 8 indicators of this shape, plus the population-weighted city-grain aggregations on top. The architecture handles this with the `grouped_by` typed input, which reads child-grain rows joined to their parent feature via current `feature_relationship` rows.

```python
from ghsci.indicators import indicator
from ghsci.indicators import IndicatorResultInput
from ghsci.indicators import IndicatorResultRow


@indicator(
    slug="pct_access_500m_fresh_food_market_score",
    name="Percentage of sample points with access to a fresh food market (per grid cell)",
    description="Fraction of sample points within a grid cell whose fresh-food-market access score is positive.",
    category="accessibility",
    version="1",
    computation_kind="derived",
    result_grain="grid_cell",
    value_type="numeric",
    unit="percent",
    valid_min=0,
    valid_max=100,
    aggregation_method="weighted_mean",
    inputs={
        "sp_scores_by_grid": IndicatorResultInput(
            dependency_indicator_slug="sp_access_fresh_food_market_score",
            cardinality="many",
            grouped_by="grid_cell",   # <-- cross-grain aggregation
        ),
    },
    parameters={
        "type": "object",
        "properties": {
            "score_threshold": {"type": "number", "default": 0.0,
                                 "description": "Sample points with score above this count as 'with access'."},
        },
    },
    materializations=["mvt"],
)
def compute_pct_access_500m_fresh_food_market(ctx, inputs, params):
    threshold = params["score_threshold"]
    for grid_cell_id, sp_results in inputs.sp_scores_by_grid.items():
        if not sp_results:
            continue
        n = len(sp_results)
        n_with_access = sum(1 for r in sp_results if r.value > threshold)
        yield IndicatorResultRow(
            feature_id=grid_cell_id,
            value=100.0 * n_with_access / n,
            confidence=float(n),   # how many sample points contributed
            quality_flag="low_coverage" if n < 10 else None,
        )
```

What this example demonstrates:

- A `grouped_by` input that *automatically* resolves to a parent → list-of-children mapping. The kernel never writes a spatial join, never queries the relationship table, never imports anything backend-specific.
- The platform's contract: the worker reads `feature_relationship` rows of kind `spatial_containment` where the parent `feature_type_slug` matches `grouped_by`. The kernel sees the result as a typed dict.
- Quality semantics surfacing through `confidence` (count of contributing children) and `quality_flag = "low_coverage"` (controlled vocabulary from `06_CANONICAL_DATA_MODEL.md`).
- Caching: changing the relationship state (e.g. a new sample-point loader run) automatically invalidates this indicator's `input_fingerprint` because relationships flow through repository reads — no special handling required.

The same `grouped_by` pattern produces every grouped grid-cell aggregation in the reference catalog (`local_daily_living`, `local_walkability`, etc.) and every city-grain aggregation (with `grouped_by="region"` instead of `grouped_by="grid_cell"` — both resolve via direct parent relationships, not transitive closure). The two grid-cell direct densities `local_nh_population_density` and `local_nh_intersection_density` are different: they are pass-through `computation_kind="direct"` indicators reading observations on the grid_cell directly (Family 2-gc in `11_INDICATOR_CATALOG.md`), not `grouped_by` aggregations.

## Authoring checklist

Run through this before opening a review. Each item maps to a sync-time or plan-time validation in [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md).

1. **Slug** is snake_case, stable, and unique. Adding an existing slug is a collision and sync will fail.
2. **`result_grain`** matches a registered `feature_type.type_slug`.
3. **`value_type`** is set, and the kernel returns values of that type only. Mixed types per row are not allowed.
4. **`unit`** is set if the value is numeric and unit-bearing. Stable string, no source filenames.
5. **Inputs** declared for everything the kernel reads. If the kernel reads it, it must come through `inputs`. No back-channel imports.
6. **Cardinality** is correct (`"one"` for single-row inputs like a region; `"many"` for collections).
7. **`parameters`** is a valid JSON Schema. Defaults are explicit. Optional parameters are typed.
8. **Materializations** declared — list only the kinds you support. Lazy in v1, so missing materializations do not break runs.
9. **Anti-patterns avoided** — see next section.
10. **Tests**: at least one unit test that runs the kernel against fabricated typed `inputs` and asserts the returned `IndicatorResultRow` set. Kernel tests must not require a database.
11. **Module docstring** explains the metric (definition, motivation, references); reviewers and the API/UI surface this.
12. **Deprecation note** if you are replacing an existing indicator: open a new slug, add a docstring linking the old slug, and let the old slug transition to `deprecated` automatically at sync.

## Anti-patterns to forbid in review

- **Reading files inside the kernel.** Use `AssetInput` and let the worker hand the kernel a `FileAssetHandle`. Never `open(...)` raw paths.
- **Calling `duckdb.connect(...)` or any project-DB connection from the kernel.** Canonical I/O is the worker's job.
- **Returning artifacts as the only result.** A canonical result row per feature is required. File outputs are projections, not the result.
- **Cross-indicator imports.** A composite must declare its upstream via `IndicatorResultInput`. `from ghsci.indicators.builtins.foo import compute_foo` is a bug.
- **Implicit parameter defaults.** All defaults belong in the JSON Schema or in the decorator declaration. Defaulting inside the kernel hides behavior from the planner and the fingerprint.
- **Parameterless variants that should be different indicators.** If an indicator's behavior changes meaningfully based on a parameter (e.g. "distance" vs "duration"), make it two indicators with different slugs.
- **Backend-specific SQL.** No DuckDB-only syntax in the kernel. Use the scratch session `ctx.duckdb.job` for portable SQL only.
- **Hidden non-determinism.** Random sampling, tie-breaking, and timezone defaults must be parameterized so the input fingerprint captures them.
- **Direct reads of `serving.*` views.** The kernel does not see serving views; consumers do.
- **Branching on scenario state.** Reading `ctx.scenario_id` inside a kernel, or constructing different inputs based on whether a scenario is active, is forbidden. Kernels are scenario-blind by contract; the worker resolves scenario context and passes the unified input view. See [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md).
- **Graph computation inside consumer/composite kernels.** Importing rustworkx / NetworkX / igraph / pandana inside a *consumer* kernel and computing shortest paths, sausage buffers, or accessibility on the fly is forbidden. The sanctioned home for the network Dijkstra is the small roster of accessibility **producer** `direct` indicators (`sp_distance_*_m`, `sp_local_nh_avg_*` in `indicators/builtins/accessibility.py`): they declare `FeatureInput("network")` (plus `sample_point`/destination features), rebuild the routable graph from the network sentinel, and run the Dijkstra/density in-kernel. Every other indicator — the Family 1/2 scores and all composites — reads those producer results via `IndicatorResultInput`, never recomputing the graph. A `NetworkInput` typed input may be added later if a real use case appears that cannot be expressed via a producer indicator; it does not exist in v1.

## Migrating from the current decorator

Today's decorator (see `src/ghsci/indicators/registry.py`) accepts a narrower set of fields. Map old → new:

| Current field | Target field | Notes |
|---|---|---|
| `id` | `slug` | Same idea, renamed for consistency with the canonical model. |
| `name`, `description`, `category`, `tags`, `version` | unchanged (`tags` rolls into `category` or module-level metadata) | |
| `input_layers: dict[str, LayerSpec]` | `inputs: dict[str, FeatureInput | ObservationInput | …]` | Layer-thinking is replaced by typed canonical inputs. |
| `parameters: dict[str, ParameterSchema]` | `parameters: dict` (JSON Schema) | Old per-key `ParameterSchema` becomes JSON Schema properties. |
| `output_type: DataType` | replaced by `result_grain` + `value_type` | "raster"/"vector"/"table" is no longer the metadata; what matters is which feature type receives result rows and what value type each row carries. |
| `output_format: str` | replaced by `materializations: list[...]` | Output format is now an optional projection, not a primary attribute. |
| `prerequisites: list[str]` | replaced by `IndicatorResultInput` entries in `inputs` | Dependencies become first-class typed inputs. Catalog rebuilds `indicator_dependency` automatically. |

The kernel signature also changes:

```text
# old
def compute(layers: dict, ctx, **kwargs) -> Any:
    ...

# new
def compute(ctx, inputs, params) -> Iterable[IndicatorResultRow]:
    ...
```

Worker-side adapters during migration are described in [`20_MIGRATION_STRATEGY.md`](20_MIGRATION_STRATEGY.md) Phase 8.

## Where to put the file

- `src/ghsci/indicators/builtins/<slug>.py` for v1 builtins.
- One module per indicator. Helpers go alongside in the same file unless they are reused across indicators (then put them in `src/ghsci/indicators/utils/`).
- Tests under `tests/unit/` (e.g. `tests/unit/test_indicator_kernels.py`; kernel-only tests, no DB).

## Cross-references

- Sync, deprecation, validation surfaces: [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md).
- Planner / worker / kernel / failure semantics: [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md).
- Canonical schemas, value-union invariant, fingerprint: [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md).
- System model + layered architecture + v1/v2 line: [`07_INDICATOR_ARCHITECTURE.md`](07_INDICATOR_ARCHITECTURE.md).
