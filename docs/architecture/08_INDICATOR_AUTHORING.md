# Indicator Authoring

This document is the **contributor surface** for the indicator subsystem. Read it if you are adding, changing, or deprecating an indicator. It assumes you have skimmed [`07_INDICATOR_ARCHITECTURE.md`](07_INDICATOR_ARCHITECTURE.md) for the layered model.

You should be able to ship a first version of a new indicator after reading *only this document*. If you find yourself needing to read [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md) or [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md) just to understand the authoring surface, this document is incomplete — please flag it.

## What an indicator is

> An indicator is a named, documented summary measure of a health- or
> sustainability-relevant aspect of a city, computed by a stated method from data for a
> reporting unit (a sample point, grid cell, area or the region) and expressed so values
> compare across units and cities (a rate, share, density, distance, weighted mean or
> score). A published sub-index of a composite is an indicator. A value used only as an
> input, a denominator or a study-region fact is data or context, even when stored per
> grid cell: it is not listed as an indicator, and where it has a map form it is a map
> layer.

**Known exceptions**, listed as indicators today and left for follow-up:

- annual NDVI per cell (`grid_green_index`, `green_index`);
- the City profile facts and counts (`grid_population`, `region_population`, areas,
  `intersection_count`, sample-point counts);
- gross density (`population_per_sqkm`, `pop_per_sqkm`);
- the coverage share `pct_urban_heat_guhvi_measured`;
- the GUHVI class (a classed view of the index).

No automated check enforces this: the heat index and its sub-indices republish values a
loader wrote, so a check on an indicator's inputs cannot tell results from inputs.

## The authoring surface in one minute

Adding an indicator is **one Python module** with **one decorated function**.

```text
src/ghsci/indicators/builtins/<your_slug>.py

  @indicator(slug=..., name=..., computation_kind=..., result_grain=...,
             value_type=..., unit=..., inputs={"alias": FeatureInput(...)},
             parameters=MyParams,   # a Pydantic model class, or omit if none
             materializations=[...])
  def compute_<your_slug>(ctx, inputs, params):
      ...
      yield IndicatorResultRow(feature_id=..., value=..., ...)
```

Add one explicit import in `builtins/__init__.py` and a test module. No database migration, manual catalog insert, API route, worker change, or backend-specific SQL is needed for an ordinary formula using existing inputs and grains. Catalog sync projects registered definitions when the workflow starts.

### Working examples and tests

The executable examples in `tests/fixtures/indicators/authoring_direct.py` and
`authoring_composite.py` demonstrate a parameterized direct formula and a composite.
`tests/integration/test_indicator_authoring.py` verifies registration, scheduling,
computation, publication metadata and reuse without any engine changes. Copy the
appropriate definition, replace the example formula and metadata, and import it
explicitly from `builtins/__init__.py`.

Import supported authoring types from `ghsci.indicators`, including
`FeatureAttributeInput`, `IndicatorResultBatch`, and `MetricPublication`.
Use `ghsci.testing.indicators.evaluate_indicator(kernel, context=..., inputs=...,
parameters=...)` to test a formula with supplied resolved inputs and production
parameter/value validation, without a database. Feature integrity and persistence
remain integration-test responsibilities.

### Explicit lifecycle declarations

- `result_storage="persisted"` is the default, at **every** grain. Use
  `"intermediate"` explicitly for numeric/integer values consumed inside the phase.
  Intermediates have durable result-set lineage but no stored value rows; consumers
  reconstruct historical rowless sets on demand. Portal visibility never decides
  storage. A run writes the sample-grain values it holds to its generation
  snapshot's `sample_point_results.parquet` (one `double` column per slug, joined to
  the `sample_point` layer by `feature_id`); there is no switch that stores them as
  rows.
- `scientific_resources=("package:relative/path.yaml",)` declares bundled reference
  data read by the formula. Resource **bytes** enter both reuse identities; missing
  resources fail closed. No absolute or parent-relative paths are accepted. Normal
  feature, observation and upstream-result dependencies belong in `inputs`, not here.
- `category=Topic.<X>` is the indicator's topic, the one grouping every view uses
  (portal, Settings › Indicators, run timeline). The topics are `access`,
  `walkability`, `green_space`, `urban_heat` and `city_profile`, in display order;
  `GET /api/v1/catalog/enums` serves their headings in the reader's language.
  Members of one family share their topic.
- `publication=MetricPublication(label=..., short_label=..., group=Group.<X>, order=...,
  summary=..., unit_label=...)` opts a
  family into publication at supported portal grains, under the topic of the spec
  that declares it (a publication without a `category` is a definition error). Declare it
  on exactly **one** family member; rollups and independently computed siblings
  sharing `metric_family` inherit the metadata by family key. A family with no declaration is
  deliberately unpublished but remains computable. Conflicting owners fail catalog
  validation, not a later HTTP request. Human labels and unit phrases are editorial
  information, not mechanical copies of technical slugs.

The engine fingerprints transitive builtin code dependencies, not just the defining
family file. Edits to shared engine code conservatively invalidate all indicators;
family edits invalidate their dependent families. Editing publication metadata in a
definition may also cause conservative recomputation. Neither changes scientific
formulas. Deploy code consistently to API and worker processes and restart them
together; source and loaded code must not diverge during a running phase.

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
    category: Topic | None = None,      # the topic; required with publication=
    metric_family: str | None = None,   # optional explicit metric-family id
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
- `metric_family`: optional explicit metric-family id. A *metric family* groups the same metric across grains (e.g. the sample-point score, its grid-cell rollup, and its region rollup) so the results explorer can offer a grain selector. Rollup chains derive their family automatically from aggregate edges; set `metric_family` explicitly only for a non-rollup grain that should still be grouped (e.g. `population_density`). It is **presentation-only** — excluded from the manifest hash, so changing it never invalidates a cached result.
- `version`: free text in v1. Bump it when you change kernel logic so the fingerprint changes and downstream caches recompute.
- `result_grain`: must reference an existing `feature_type.type_slug`. Sync rejects unknown grains.
- `value_type`: drives the value-column-union invariant in `06_CANONICAL_DATA_MODEL.md`. Changing it on an existing indicator is a breaking change → new slug.
- `unit`: required for numeric indicators that have one. Use stable strings (`people_per_km2`, `meters`, `minutes`); do not encode source-specific hints.
- `aggregation_method`: declares how this indicator rolls up to coarser grains (`sum` / `mean` / `median` / `min` / `max` / `weighted_mean`). Leave it `None` (the default) if rollup is not meaningful.
- `parameters`: a Pydantic model class describing parameter names, types, defaults, and constraints (the decorator generates the JSON Schema and stores the class on the spec as `parameters_model`). The planner validates parameter values per request. A dict is **not** accepted.
- `materializations`: declared kinds are *available*; they are not produced eagerly in v1. See `10_INDICATOR_EXECUTION.md`.

## Typed input DSL

`inputs` is a dict from alias to a typed input object. The alias is the key the kernel reads the resolved input under — `inputs["<alias>"]` (dict access; `inputs` is a plain `dict[str, Any]`, not an attribute object).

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
- `cardinality: "one" | "many" = "many"` — only `"many"` is implemented; `"one"` is rejected when the indicator is defined.
- `filters: dict = {}` — nonempty filters are not implemented and are rejected when the indicator is defined. Declare supported projections/aggregations explicitly; do not rely on a silently ignored filter.
- `grouped_by: feature_type_slug | None` (only meaningful on `IndicatorResultInput` and `ObservationInput`) — declares cross-grain aggregation. The worker resolves the input by joining the underlying child rows to the parent specified by `grouped_by`: - **Direct parent** (one level): if `grouped_by` matches the child's `feature_type.parent_type_slug`, the worker reads `feature_relationship` rows of kind `spatial_containment` directly. - **Transitive ancestor** (multi-level, e.g. `grouped_by="region"` on `sample_point` inputs, where `sample_point → grid_cell → region`): **not supported** — the resolver rejects a `grouped_by` that is not the child type's direct parent. The result handed to the kernel is `dict[parent_feature_id, list[ChildRow]]`. Used by the entire class of grid-cell and city-grain aggregation indicators (~30% of the GHSCI indicator catalog). See worked example below; see [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md), "`curated.feature_relationship`" and "Transitive containment reads" for the underlying model.

**Scope of `grouped_by` (containment-style only).** The field walks *transitive containment-style* relationships only — currently `spatial_containment`. It does **not** walk `network_proximity` or `euclidean_proximity` — those are non-transitive and many-to-many, with parameters (distance threshold, metric) that don't fit the grouping shape. Future transitive kinds added to the enum (e.g. an administrative-hierarchy kind) extend `grouped_by`'s scope automatically.

For proximity-based aggregation ("count of PT stops within 800 m of each grid cell"), the recommended pattern is:
  1. The accessibility-style loader precomputes the metric and persists it as observations on the parent feature (`count_pt_stops_within_800m_network` on `grid_cell`).
  2. The indicator declares an `ObservationInput` for that attribute_key with no `grouped_by` — the observation is already at the right grain.

This keeps `grouped_by` semantically clean (it means "walk the containment tree") and pushes proximity-based aggregation into the loader layer where it belongs (see `05_DATA_PIPELINE.md`, "Network-derived metrics live in observations").

### Projection pushdown (`projection`)

`FeatureInput`, `ObservationInput`, and `IndicatorResultInput` accept narrow
projection hints that skip full Pydantic row materialization:

- `FeatureInput(projection="ids")` — `tuple[FeatureId, ...]`; no geometry,
  attributes, source, or SCD columns are selected.
- `FeatureInput(projection="spatial")` — compact tuple rows containing only
  `id`, `ingestion_run_id`, `type_slug`, `geometry_wkb_hex`, and
  `attributes_json`. The ingestion lineage keeps content-addressed kernel caches
  correct. Use this for
  geometry kernels that do not inspect source/SCD lineage fields.
- `FeatureInput(grouped_by="…", aggregation="count")` — direct-containment
  `COUNT(*) GROUP BY parent_feature_id` in the database; the kernel receives
  `dict[parent_id, int]`. Parents with zero children are intentionally absent,
  so pair it with an ID projection of the parent set when explicit zero rows
  are required.

- `projection="values"` — the worker reads only `(feature_id, value_numeric)` and hands the kernel `inputs[alias]` as a `dict[FeatureId, float]` (non-null values only).
- `projection="values_with_nulls"` — same, but includes feature_ids whose value is null, as `dict[FeatureId, float | None]`. Family 1 access scores use this so an origin that can't reach its destination arrives as `None` and is scored 0 (counted in the grid mean) rather than dropped by the NULL filter.

This is a measured optimization (≈70% of Family 1 and ≈35% of Family 3
composite wall-clock at medium scale). **`projection` is mutually exclusive with
`grouped_by`** — the two describe different resolution paths, and combining them
is rejected at decorator time (a config error, not a silent no-op).

The feature pushdowns are measured as well. On a 442,538-sample-point project,
the old grid count resolved 268,270 full cell rows, 442,538 full point rows, and
442,538 relationship models: 13.25 s and 4.03 GB peak RSS. ID + count pushdown
resolved the same result in 0.55 s and 308 MB (24× faster, 92% less memory).
The compact spatial projection reduced the point read from 5.26 s / 2.33 GB to
2.06 s / 1.30 GB. These are the default authoring patterns for large feature
sets; a full `FeatureInput` is reserved for kernels that genuinely consume its
source or SCD fields.

## Concrete schemas

Pydantic v2 models implementing the decorator surface and the kernel contract. Naming conventions per `04_CONFIGURATION_MANAGEMENT.md`, "Naming conventions (canonical reference for all schemas)" — applied uniformly across this doc and the others.

### `IndicatorSpec` — the decorator's accepted argument shape

```text
IndicatorSpec  (validated when `@indicator(...)` is invoked)

  # ---- Identity ----
  slug                              str               # snake_case; stable; public ID
  name                              str               # human-readable label
  description                       str               # one paragraph; appears in API/UI
  category                          Topic | None      = None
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

The kernel returns `Iterable[IndicatorResultRow]`. The worker bulk-writes these to `curated.indicator_result`, or to a raster file for `result_grain="grid_cell"`, per `10_INDICATOR_EXECUTION.md`.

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
context. The context does **not** expose repository ports, a `logger`, or a
`cancellation_token` (cancellation is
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

> Both examples are the **shipping** kernels (`src/ghsci/indicators/builtins/`),
> trimmed only for length. They are the canonical reference for the contract:
> the kernel signature is `(ctx, inputs, params)`; `inputs` is a **dict** keyed
> by the decorator's input alias (`inputs["pop"]`); `params` is an **instance of
> the declared Pydantic model**, read by attribute (`params.formula`) — never a
> dict. `parameters=` takes a Pydantic model **class**, never a JSON-Schema dict
> (the decorator generates the JSON Schema; see "single source of truth" above).

### Example 1 — direct: `grid_population`

This kernel takes **no parameters** (the common case — most `direct` indicators
need none). It reads one `ObservationInput` in the `values` projection (a
`{feature_id: value}` map, NULLs already dropped in SQL) and returns one row per
cell as a columnar batch.

```python
from typing import Any

from ghsci.indicators import indicator, ObservationInput, Topic
from ghsci.indicators import IndicatorContext, IndicatorResultBatch


@indicator(
    slug="grid_population",
    name="Grid cell population",
    description="Modelled population of each grid cell; a cell with no population is omitted.",
    category=Topic.CITY_PROFILE,
    metric_family="region_population",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="people",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={
        "pop": ObservationInput(
            attribute_key="population_total",      # the v1 curated population key
            feature_type_slug="grid_cell",
            projection="values",
        ),
    },
    # no `parameters=` — this indicator has none. See Example 2 for params.
)
def compute_grid_population(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> IndicatorResultBatch:
    return IndicatorResultBatch(
        feature_ids=list(inputs["pop"]),
        values=list(inputs["pop"].values()),
        lineage_json={"observation_attribute_key": "population_total"},
    )
```

What this example demonstrates:

- A direct indicator reading an `ObservationInput` (values) in its narrowest projection.
- `inputs` is a **dict** keyed by alias (`inputs["pop"]`).
- A columnar `IndicatorResultBatch`, so large grids never build one object per row.
- No canonical I/O in the kernel; no `import duckdb`.

`population_per_sqkm` is this population over the cell's area (`grid_area_sqkm`).
It has no kernel of its own: a quotient of two results is a row of the `RATIOS`
table in `city_profile.py`, and a count of points in an area a row of
`POINT_COUNTS`. Before writing a kernel, check whether one of the builtin tables
already generates it (a destination is a row of the registry in `destinations.py`).

### Example 2 — composite with a Pydantic parameter model: `sp_daily_living_score`

A composite depends on other indicators via `IndicatorResultInput` and is tuned
by a **Pydantic params model**. The model is declared as a normal class and
passed to `parameters=`; the worker validates the per-project override against it
and hands the kernel a typed instance (`params.formula`, `params.weights`).

```python
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ghsci.indicators import indicator, Topic
from ghsci.indicators import IndicatorResultInput
from ghsci.indicators import IndicatorContext, IndicatorResultRow
from ghsci.indicators.builtins._kernels import element_wise_weighted_mean, sum_components


class DailyLivingParams(BaseModel):
    """Parameters for the daily-living composite (Pydantic model — NOT a dict)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    formula: str = "sum"                            # "sum" | "weighted_mean"
    weights: dict[str, float] = Field(
        default_factory=lambda: {
            "fresh_food_market": 0.25, "convenience": 0.25, "pt_any": 0.25,
        }
    )


@indicator(
    slug="sp_daily_living_score",
    name="Sample-point daily living score",
    description="Composite of fresh-food, convenience, and PT access scores.",
    category=Topic.ACCESS,
    version="1",
    computation_kind="composite",
    result_grain="sample_point",
    value_type="numeric",
    unit="count_0_to_3",
    valid_min=0.0,
    valid_max=3.0,
    aggregation_method="mean",
    inputs={
        "fresh_food_market": IndicatorResultInput(
            dependency_indicator_slug="sp_access_fresh_food_market_score",
            projection="values",                    # see "Projection pushdown" above
        ),
        "convenience": IndicatorResultInput(
            dependency_indicator_slug="sp_access_convenience_score",
            projection="values",
        ),
        "pt_any": IndicatorResultInput(
            dependency_indicator_slug="sp_access_pt_any_score",
            projection="values",
        ),
    },
    parameters=DailyLivingParams,                   # a model CLASS, not a dict
)
def sp_daily_living_score(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: DailyLivingParams,                      # a typed INSTANCE
) -> Iterable[IndicatorResultRow]:
    components = {
        "fresh_food_market": inputs["fresh_food_market"],
        "convenience": inputs["convenience"],
        "pt_any": inputs["pt_any"],
    }
    if params.formula == "sum":                     # attribute access, not params["..."]
        yield from sum_components(components)
        return
    yield from element_wise_weighted_mean(components, weights=dict(params.weights))
```

What this example demonstrates:

- A composite that depends on **other indicators** via `IndicatorResultInput`. Catalog sync writes one `indicator_dependency` row per upstream slug automatically.
- `parameters=` is a Pydantic **model class**; the kernel reads `params` **by attribute** (`params.formula`).
- `projection="values"` on `IndicatorResultInput` — the per-feature scalar pushdown (see "Projection pushdown" above). It is mutually exclusive with `grouped_by`.

The third archetype, `derived`, is between these two: it consumes features + observations (like Example 1) but produces a metric whose semantics are not themselves an observation (like Example 2). No separate worked example is needed — pattern-match by combining the two above.

### Example 3 — cross-grain aggregation: `pct_access_500m_fresh_food_market`

Many GHSCI indicators are produced at one feature grain (sample point) and aggregated up to a coarser grain (grid cell, then region/city). The reference repo's `pct_access_500m_*` family alone has 8 indicators of this shape, plus the population-weighted city-grain aggregations on top. The architecture handles this with the `grouped_by` typed input, which reads child-grain rows joined to their parent feature via current `feature_relationship` rows.

```python
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.indicators import indicator, Topic
from ghsci.indicators import IndicatorResultInput
from ghsci.indicators import IndicatorContext, IndicatorResultRow


class PctAccessParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    score_threshold: float = 0.0   # sample points scoring above this count as "with access"


@indicator(
    slug="pct_access_500m_fresh_food_market_score",
    name="Percentage of sample points with access to a fresh food market (per grid cell)",
    description="Fraction of sample points within a grid cell whose fresh-food-market access score is positive.",
    category=Topic.ACCESS,
    version="1",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="percent",
    valid_min=0,
    valid_max=100,
    aggregation_method="weighted_mean",
    inputs={
        "sp_scores_by_grid": IndicatorResultInput(
            dependency_indicator_slug="sp_access_fresh_food_market_score",
            grouped_by="grid_cell",   # <-- cross-grain aggregation (no projection)
        ),
    },
    parameters=PctAccessParams,
    materializations=["mvt"],
)
def compute_pct_access_500m_fresh_food_market(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: PctAccessParams,
) -> Iterable[IndicatorResultRow]:
    threshold = params.score_threshold
    # grouped_by (no aggregation pushdown) → dict[parent_id, list[ChildRow]]
    for grid_cell_id, sp_results in inputs["sp_scores_by_grid"].items():
        if not sp_results:
            continue
        n = len(sp_results)
        n_with_access = sum(1 for r in sp_results if r.value > threshold)
        yield IndicatorResultRow(
            feature_id=grid_cell_id,
            value=100.0 * n_with_access / n,
            confidence=float(n),   # how many sample points contributed
            quality_flag="low_coverage" if n < 10 else "ok",
        )
```

What this example demonstrates:

- A `grouped_by` input that *automatically* resolves to a parent → list-of-children mapping. The kernel never writes a spatial join, never queries the relationship table, never imports anything backend-specific.
- The platform's contract: the worker reads `feature_relationship` rows of kind `spatial_containment` where the parent `feature_type_slug` matches `grouped_by`. The kernel sees the result as a typed dict.
- Quality semantics surfacing through `confidence` (count of contributing children) and `quality_flag = "low_coverage"` (controlled vocabulary from `06_CANONICAL_DATA_MODEL.md`).
- Caching: changing the relationship state (e.g. a new sample-point loader run) automatically invalidates this indicator's `input_fingerprint` because relationships flow through repository reads — no special handling required.

The same `grouped_by` pattern produces every grouped grid-cell aggregation in the reference catalog (`local_daily_living`, `local_walkability`, etc.) and every city-grain aggregation (with `grouped_by="region"` instead of `grouped_by="grid_cell"` — both resolve via direct parent relationships, not transitive closure). The neighbourhood densities `local_nh_population_density` and `local_nh_intersection_density` follow the same pattern — they are `computation_kind="composite"` grid-cell means of their sample-point producers. The genuine exceptions are the city-profile figures of a cell itself (`grid_population`, `grid_area_sqkm`, and `population_per_sqkm`, their quotient), with no aggregation at all.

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
- **Returning artifacts as the only result.** The kernel returns a value per feature. File outputs are projections, not the result.
- **Cross-indicator imports.** A composite must declare its upstream via `IndicatorResultInput`. `from ghsci.indicators.builtins.foo import compute_foo` is a bug.
- **Implicit parameter defaults.** All defaults belong in the JSON Schema or in the decorator declaration. Defaulting inside the kernel hides behavior from the planner and the fingerprint.
- **Parameterless variants that should be different indicators.** If an indicator's behavior changes meaningfully based on a parameter (e.g. "distance" vs "duration"), make it two indicators with different slugs.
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
