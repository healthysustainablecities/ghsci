# Indicator Lifecycle

This document defines what happens to an indicator over time: how registered Python definitions sync into the project catalog, how they evolve, how they are deprecated, and where they are validated. It is the operational counterpart to [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md) (what the contributor writes) and [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md) (what the runtime does).

The Python registry is the **authoring source of truth** in v1. The catalog tables `curated.indicator_definition`, `curated.indicator_input`, and `curated.indicator_dependency` are a *projection* of the registered definitions. They exist so the planner, the API, and the UI can read indicator metadata without importing Python; they do not own metadata of their own.

## Lifecycle states

```mermaid
stateDiagram-v2
    [*] --> active: registered (default status)
    active --> experimental: spec marks status="experimental"
    active --> deprecated: spec marks status="deprecated"
    experimental --> active: promoted to production
```

`status` is a label carried on the `@indicator` spec (`IndicatorStatus = Literal["active", "deprecated", "experimental"]`, default `"active"`), upserted into `indicator_definition.status` by catalog sync. State definitions:

- `active` — default. Present in the registry and synced to the catalog; available for planning, execution, and UI selection. Catalog reads filter `WHERE status='active'` (`storage/duckdb/indicator_catalog.py`). All 52 v1 builtins are `active`.
- `experimental` — registered but not production-ready; synced to the catalog but excluded from `active`-only reads.
- `deprecated` — superseded slug, kept for historical reads.

Note: there is **no** persisted `proposed` or `removed` status. Automatic deprecation/removal transitions (retiring a catalog row when its slug leaves the registry) are a **v1.x follow-up** — current catalog sync upserts the present specs and leaves absent ones in place (`storage/duckdb/indicator_catalog.py`); the "different formula → different slug" rule means slugs are added, not mutated in place.

## Catalog sync

Catalog sync runs at:

- API server startup (lifespan event).
- Project init / project switch.
- Explicit admin trigger (CLI / API).

It is **idempotent**, **fail-fast**, and **non-destructive**. It never hard-deletes a row that has historical results pointing at it.

### Algorithm

```mermaid
flowchart TD
    start["Sync start"] --> discover["Discover registered @indicator definitions"]
    discover --> validate["Validate each definition against the<br/>indicator-metadata JSON Schema"]
    validate --> manifest["Compute deterministic manifest hash<br/>over all definitions + input rows + deps"]
    manifest --> compare{"Manifest hash<br/>matches catalog?"}
    compare -->|"yes"| noop["No-op; sync complete"]
    compare -->|"no"| graph["Build dependency graph from input_kind=indicator_result entries"]
    graph --> cycles{"Cycle?"}
    cycles -->|"yes"| fail["Abort sync with cycle path; nothing is written"]
    cycles -->|"no"| upsert["Upsert indicator_definition rows<br/>(active for present slugs)"]
    upsert --> rebuild["Replace indicator_input rows for present slugs<br/>(delete + insert in one transaction)"]
    rebuild --> deps["Rebuild indicator_dependency rows<br/>derived from indicator_input"]
    deps --> retire["Slugs present in catalog but not registry:<br/>left in place (auto-deprecation is a v1.x follow-up)"]
    retire --> stamp["Write manifest hash + synced_at"]
    stamp --> done["Sync complete"]
```

Sync rules:

- **Idempotent.** Running sync twice with the same registry state must produce no row changes. The manifest hash short-circuits work after the first run.
- **Atomic.** Either all rows for the new state are written, or none are; sync runs inside one repository transaction.
- **Fail-fast.** Any validation failure (schema, cycle, slug collision, unknown `result_grain` feature type, parameter JSON-Schema invalid) aborts the entire sync. The catalog stays in its previous valid state. A startup sync failure must surface visibly (API health check fails or shows degraded; logs include the indicator slug and the failing rule).
- **Non-destructive.** Slugs that disappear from the registry are never hard-deleted while history references them. In v1, sync **leaves absent slugs in place unchanged** (it upserts present specs only); automatic transition of an absent slug to `deprecated` is a v1.x follow-up (see the status note above). The "different formula → different slug" rule means slugs are added, not mutated or removed in place.
- **Dependency rebuild.** `indicator_dependency` is fully derived from `indicator_input` rows where `input_kind = indicator_result`. The sync rebuilds it; do not write `indicator_dependency` from any other source.

### Validation surfaces

Bad indicators must fail at the earliest possible surface so the failure is cheap to diagnose. The four surfaces, in order of execution:

| # | Surface | Triggered by | Rejects |
|---|---|---|---|
| 1 | Decorator-time | Python import of the indicator module | Type errors on decorator arguments; `@indicator` invariants the decorator checks at registration (e.g. `slug` is non-empty snake_case; `value_type` ∈ allowed set; `inputs` is a dict of typed input objects). |
| 2 | Sync-time | Catalog sync algorithm | Indicator-metadata JSON Schema violations; dependency cycles; `result_grain` referencing an unregistered `feature_type`; parameter JSON Schema is itself invalid; slug collisions; required fields missing; `computation_kind` consistency rules (see below); typed-IDL coherence (see below). |
| 3 | Plan-time | Planner builds the DAG for a request | Required input is unavailable in the project (no current observations, no current features of the required type, missing upstream `indicator_result_set`); explicit parameter override fails parameter JSON Schema. Unsupported cardinality/filter declarations are rejected at definition time. |
| 4 | Run-time | Worker / kernel execution | Repository-port preconditions not met (e.g. unexpected null geometry); kernel-raised exceptions; backend errors. |

Each surface has a documented error contract:

- **Decorator-time** raises `IndicatorDefinitionError` at import; the import itself fails. The server fails to start.
- **Sync-time** raises `CatalogSyncError` and aborts sync; no rows are written this run; the catalog stays at its previous valid state. The error includes the offending slug and the rule.
- **Plan-time** returns a planner-error response to the API caller naming the missing precondition. No `indicator_result_set` is created.
- **Run-time** opens an `indicator_result_set` with `status='running'`, catches the kernel/repository exception, transitions the result set to `status='failed'`, and records the error on the result set. Partial result rows must not be persisted; the worker either commits the full set or none.

### `computation_kind` consistency rules (enforced at sync)

`computation_kind` is not a label; the sync algorithm enforces what each value means so the planner and UI can rely on it:

| `computation_kind` | Required | Forbidden |
|---|---|---|
| `direct` | At least one `FeatureInput` or `ObservationInput` (or `AssetInput`). | Any `IndicatorResultInput`. |
| `derived` | At least one `FeatureInput` or `ObservationInput` *and* at least one other input kind (typically `AssetInput` or `ParameterInput` carrying domain knobs). | Any `IndicatorResultInput`. |
| `composite` | At least one `IndicatorResultInput`. | A `composite` may also reference features/observations, but the defining property is upstream-indicator dependency. |

Sync rejects definitions that violate these rules with an explicit error naming the offending slug, the declared `computation_kind`, and which rule it broke.

### Typed-IDL coherence (enforced at sync)

Because input/parameter/result-row types are Pydantic v2 models (see the "Indicator IDL" section in `08_INDICATOR_AUTHORING.md`), sync also validates:

- Each declared input class is one of the supported `Input` subtypes.
- The Pydantic model's generated JSON Schema for `parameters` is what is written to `indicator_definition.parameters_json` — it is not authored separately.
- The kernel's declared result-row Pydantic model carries a `value` attribute whose type is consistent with the decorator's `value_type` (numeric → `float`/`int`, text → `str`, object/array → JSON-serialisable).

Mismatches between the typed IDL and the decorator metadata are sync errors, not run-time errors.

## Versioning posture (v1 minimal)

V1 deliberately avoids SemVer rules:

- `version` is a free-text label on the decorator (e.g. `"2026-04-30"`, `"v1"`, `"1.0.0"`). It is recorded on the catalog row and stamped on every `result_set.code_version`.
- A **breaking change** (changed inputs, changed `result_grain`, changed `value_type` or `unit`, changed semantics) must be expressed as a **new slug**. The old slug is `deprecated` until its results retire. There is no compound `(slug, version)` identity in v1.
- A **non-breaking change** (additive optional parameter, additive materialization, doc/comment edit) can keep the slug; bump the `version` label so the result_set fingerprint changes and downstream caches recompute.
- Indicator authors document the change rationale in the module docstring.

This is intentionally conservative. Once GHSCI carries ≥ 10 indicators with active downstream consumers, the deferred SemVer rules listed in [`07_INDICATOR_ARCHITECTURE.md`](07_INDICATOR_ARCHITECTURE.md) ("v1 / v2 line") may be promoted into this document.

## Decorator → catalog mapping

This is the contract sync upholds. Each decorator field maps to specific catalog rows / columns; nothing in the catalog comes from outside this mapping.

```mermaid
flowchart LR
    subgraph dec["@indicator(...)"]
      slug["slug"]
      name["name / description / category"]
      version["version"]
      compkind["computation_kind"]
      grain["result_grain / applies_to"]
      vtype["value_type / unit / valid_min / valid_max / aggregation_method"]
      params["parameters (JSON Schema)"]
      mats["materializations"]
      inputs["inputs: dict[alias, FeatureInput | ObservationInput | IndicatorResultInput | AssetInput | ParameterInput]"]
    end

    subgraph cat["catalog"]
      def["indicator_definition row"]
      inp["indicator_input rows<br/>(one per alias)"]
      dep["indicator_dependency rows<br/>(derived)"]
    end

    slug --> def
    name --> def
    version --> def
    compkind --> def
    grain --> def
    vtype --> def
    params --> def
    mats --> def
    inputs --> inp
    inputs --> dep
```

Field-level mapping reference:

- `slug` → `indicator_definition.slug` (also keys `indicator_input.indicator_slug`).
- `name`, `description`, `category` → `indicator_definition.name`, `.description`, `.category`.
- `version` → `indicator_definition.version`.
- `computation_kind` → `indicator_definition.computation_kind`.
- `result_grain` → `indicator_definition.result_grain`; must reference an existing `feature_type.type_slug`.
- `applies_to` (optional list of feature types) → `indicator_definition.applies_to`.
- `value_type`, `unit`, `valid_min`, `valid_max`, `aggregation_method` → same-named columns on `indicator_definition`.
- `parameters` (a JSON Schema) → `indicator_definition.parameters_json`.
- `materializations` → `indicator_definition.materializations_json`.
- `inputs[alias]` → one `indicator_input` row with: - `input_alias = alias` - `input_kind` set from the typed input class (`FeatureInput → feature`, `ObservationInput → observation`, `IndicatorResultInput → indicator_result`, `AssetInput → asset`, `ParameterInput → parameter`) - `feature_type_slug`, `observation_attribute_key`, `dependency_indicator_slug`, `asset_role`, `cardinality`, `filters_json`, `metadata_json` set from the input object's fields.
- For each `IndicatorResultInput` in `inputs`, sync also writes one `indicator_dependency` row (`indicator_slug → depends_on_slug`).

The implementation function reference is recorded in `indicator_definition.implementation_ref` (e.g. dotted path `ghsci.indicators.builtins.city_profile:compute_grid_population`) so the worker can resolve and invoke the kernel without re-importing the whole registry.

## Manifest hash

The manifest hash is a deterministic fingerprint over the entire registry state. It is recorded with `synced_at` so re-runs of sync can short-circuit with no DB writes when nothing has changed.

Composition:

1. Sorted list of indicator slugs.
2. For each slug in order: the canonicalized JSON of its `indicator_definition` columns (excluding `synced_at`), followed by the sorted list of its `indicator_input` rows in canonical JSON.
3. Hash function is a stable choice (e.g. SHA-256) recorded in the project spatial DB header so backends interoperate.

The hash is **not** the same as `input_fingerprint`. The manifest fingerprints the registry; `input_fingerprint` (defined in `06_CANONICAL_DATA_MODEL.md`) fingerprints a single execution.

Code identity includes transitive builtin dependencies and explicitly declared
scientific-resource bytes. Deploy the API and worker from the same source build
and restart them together. This identity correction requires no database reset or
migration: historical results remain intact, and the next computation may produce
fresh result sets rather than reuse entries created under the old identity rules.

## Compute intermediates (which results are kept at all)

Not every result set keeps rows. An indicator explicitly declaring `result_storage="intermediate"` is a **compute intermediate**: it runs, validates values and feature references against its declared contract, opens and completes a result set with full lineage — and holds its values in a run-scoped store instead of writing them to `curated.indicator_result`. Storage defaults to `"persisted"` at every grain and is independent of portal visibility. Intermediate value types are currently numeric/integer only; invalid definitions fail before execution.

Today that is the fifteen `sample_point` indicators — five distance producers, five access scores, two neighbourhood densities, three composites. They are 85–93 % of every persisted indicator row on a metro-scale project (London: 66.5 M of 74.3 M), no map tile carries a sample-grain value, and the published data dictionary reports at city and grid scale only. Each exists to feed one of the four grid rollups that terminate its chain.

The rule is the publication rule, not a slug list: a new sample-grain indicator is intermediate the day it is authored, and promoting a grain to the portal makes its results durable with no code change.

What this does and does not change:

- **Values are unchanged by construction.** Same kernels, same dependency edges, same validation. It is a persistence decision, so it carries no methodology version and behaves identically under `legacy_v0` and `legacy_v4_16`.
- **One measured exception.** A grid rollup over an intermediate aggregates in Python (the path scenarios already use) rather than as a SQL `AVG`, and floating-point summation is not associative. Measured on Monaco, same project database, only the code differing: 31 of 49 (case, slug) pairs bit-identical, 13 intermediates with no rows to compare, and 5 rollups shifted by 1–2 units in the last place — `local_nh_population_density`, `local_nh_intersection_density`, `local_walkability`, `pop_nh_intersection_density`, `pop_walkability`. `local_daily_living` is unaffected because its inputs are small integers, which sum exactly in any order. Exact reproduction of DuckDB's summation is not attainable without keeping the rows, and 3×10⁻¹⁶ is fifteen orders of magnitude below the metre- and percent-scale uncertainty of the underlying method.
- **Reads fail closed.** A consumer that asks for values the run cannot produce raises; it is never served the empty container the repository would have returned. `/indicator-results/{id}/values` answers 404 for an intermediate rather than 200 with `count: 0`.
- **Repeat runs stay cheap.** The duplicate guard short-circuits the whole chain as before. When only a downstream changed, the guard still skips the producer, and the store holds a thunk that recomputes its kernel on demand — nothing recomputes unless a consumer needs it.

**The per-point values leave the run as one file.** Before the run lets its store go, it hands the sample-grain values it holds to the generation snapshot's results pass, which writes `sample_point_results.parquet` (`spatial/snapshots.py`, see `25_ANALYTICS_SNAPSHOTS.md`): `feature_id`, the point's `grid_id` (its stored containment edge), and one `double` column per sample-grain slug, the file metadata naming each column's result set. Reading them never forces a reused set's recompute: a reused column is copied from the file that already holds its result set, a file whose sets are all unchanged is kept, and a reused set no file holds leaves the file out with a `missing_reason` in the manifest. No snapshot (PMTiles off, so no generation), a scenario run or a cancelled run writes no file. This replaces the research switch that stored the rows. Certification fixtures write the upstream rows `_assert_mean_parity` reads directly.

## Retention and cleanup

V1 keeps `deprecated` rows indefinitely. A retention policy can later move deprecated definitions to `removed` once their referenced result sets are beyond a project-defined retention window. Retention is project-level configuration, not per-indicator metadata.

## Cross-references

- Per-field decorator details and contributor checklist: [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md).
- Planner / worker / kernel mechanics: [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md).
- Catalog table schemas: [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md).
- Repository ports the sync algorithm uses (`IndicatorCatalogRepository`): [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md).
