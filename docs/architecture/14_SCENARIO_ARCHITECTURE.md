# Scenario Architecture

**Status:** **data model implemented; API surface parked (slice 2c).** The data model, repository overlays, worker propagation, and fingerprint participation are complete, tested, and part of the v1 architectural commitment — `scenario_id` is a fully-wired run dimension end-to-end through the orchestrator and worker (a sibling of `network_mode`). What is **parked** is the *outward* surface: there is no scenario-authoring API (`POST/GET /scenarios…` were never built), `POST …/data-preparation/run` does not yet accept a `scenario_id`, and the per-indicator `GET …/indicators/compare` endpoint was removed in slice 2c. Scenario is a planning what-if feature, not observatory-core; the travel-mode dimension does not depend on it. The data tables, repositories, and worker plumbing stay so the feature can be unparked (wire the data-preparation entry point + a scenarios CRUD router) without re-architecting. UX polish (authoring UI, comparison reports, scenario chaining beyond depth 5) remains a later follow-up.

GHSCI exists to support "what-if" analysis for healthy, sustainable cities: *"what would walkability look like if we added five parks here?"*, *"how does population density change under this rezoning proposal?"*. Those are scenarios. The data model, repository overlay, worker propagation, and fingerprint participation all ship and are tested; the API trigger surface is parked per the status note above.

This document is the single home for the scenario story. It cuts across data model, storage, configuration, indicators, and serving, so reviewers can challenge the story in one place rather than chasing it across six files.

For terms see [`01_TERMINOLOGY.md`](01_TERMINOLOGY.md). For canonical tables see [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md). For repository ports see [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md). For indicator mechanics see [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md).

## What a scenario is

A **scenario** is a named project-scoped *delta* over baseline canonical state, plus a configuration overlay. It does not duplicate the world; it records only what changes.

| Concept | Meaning |
|---|---|
| Baseline | Canonical state with no scenario applied (`scenario_id IS NULL`). |
| Scenario | A named, project-scoped collection of deltas + optional config overrides. |
| Scenario delta | One additive, subtractive, or override change to a baseline canonical row (feature added/removed, observation overridden, **relationship added/removed**). |
| Scenario result | An indicator result computed against a scenario, stored alongside baseline results, distinguishable by `scenario_id`. |

A scenario is **comparable to baseline** and **comparable to other scenarios** because all results live in the same long-format table, distinguished by `scenario_id`.

## Conceptual model

```mermaid
flowchart TD
    base["Baseline canonical state<br/>curated.feature / observation"]
    delta["curated.scenario_delta<br/>(adds / removes / overrides)"]
    overlay["Resolved scenario view<br/>(read-time overlay)"]
    cfg["Project config snapshot<br/>scenario overrides"]
    plan["Planner<br/>fingerprint includes scenario_id"]
    worker["Worker<br/>passes scenario_id to repos"]
    kernel["Kernel<br/>(scenario-unaware)"]
    rs["indicator_result_set<br/>scenario_id stamped"]
    res["indicator_result<br/>or a grid layer"]
    cmp["Compare baseline vs scenario<br/>(serving)"]

    base --> overlay
    delta --> overlay
    cfg --> plan
    overlay --> worker
    plan --> worker
    worker --> kernel
    kernel --> worker
    worker --> rs
    rs --> res
    res --> cmp
```

The picture to take away: **scenarios are an overlay applied at read time.** Indicators are blind to whether they're computing baseline or a scenario. The worker resolves scenario context; the kernel sees a unified input view.

## Why this shape

Three options were considered. The architecture commits to (3).

1. **Scenario as full data clone (write-time materialization).** Storage blow-up; clean read path. Rejected: real scenarios are small deltas (a handful of POIs, a few rezoned cells); cloning the world is wasteful.
2. **Scenario as branch (lakeFS / Nessie / Dolt model).** Conceptually clean; requires a versioned-data substrate. Rejected for v2: too much infrastructure for the actual scenario sizes GHSCI sees.
3. **Scenario as delta overlay (this architecture).** Storage proportional to the change. Read path is `baseline ∪ scenario_adds − scenario_removes ⊕ scenario_overrides`, resolved by repositories. Indicators are unaware. Selected.

The implementation may *optionally* materialize a scenario's resolved view into shadow tables for read performance — that's a backend choice, not a contract change. The repository contract is the overlay semantics; how the backend serves them is a backend concern.

## Surfaces implemented in v1

### Data model (in `06_CANONICAL_DATA_MODEL.md`)

- `catalog.scenario` table — registers named scenarios with `parent_scenario_id` chaining (depth ≤ 5).
- `curated.scenario_delta` table — append-only typed deltas with six `delta_kind`s: `feature_add`, `feature_remove`, `observation_override`, `observation_remove`, `relationship_add`, `relationship_remove`.
- `indicator_result_set.scenario_id` — populated when a run computes against a scenario; baseline = `NULL`.
- `feature_relationship.scenario_id` and `feature_relationship.is_removal` — relationships join the overlay model. Scenarios that modify region boundaries or sample-point sets produce relationship deltas; most scenarios leave relationships unchanged (no rows under that scenario_id).
- Relationship reads under a scenario apply the overlay to the baseline edges (`apply_relationship_overlay`). There is no transitive read under a scenario: the only one, `list_descendant_ids_of`, is baseline-only, and there is no materialized closure table (see `06_CANONICAL_DATA_MODEL.md` "Transitive containment reads").
- The **duplicate-run guard** composite key includes `scenario_id`: uniqueness over `(indicator_slug, input_fingerprint, scenario_id)` for rows where `status IN ('running', 'succeeded')`.
- The **input fingerprint** composition includes `scenario_id` so two runs against different scenarios produce different fingerprints.

### Storage (in `03_STORAGE_ABSTRACTION.md`)

- `ScenarioRepository` is **active in v1** with full CRUD on scenarios and append-only delta writes. Immutability is enforced (a scenario referenced by any `indicator_result_set` cannot accept new deltas; a new scenario id must be created).
- Every repository read method accepts an optional `scenario_id` parameter, defaulting to `None` (baseline). When non-null, the repository **applies the scenario overlay automatically** — resolves the ancestor chain via `ScenarioRepository.resolve_ancestor_chain`, unions baseline with scenario adds, filters scenario removes, applies overrides — and returns the unified view.
- Write methods are **baseline-only**. Scenario state is written through `ScenarioRepository.add_delta` as typed delta rows, never through the baseline write methods.

### Indicator subsystem (in `08_INDICATOR_AUTHORING.md`, `10_INDICATOR_EXECUTION.md`)

- The kernel is **scenario-unaware**. The worker resolves scenario context and passes it to repository reads; the kernel sees a unified input. Reading `ctx.scenario_id` inside a kernel is an authoring anti-pattern.
- The worker stamps `scenario_id` on the `indicator_result_set` it opens.
- OpenLineage events emit a `ghsci.scenarioId` facet (null for baseline).

### Orchestration (in `12_ORCHESTRATION.md`)

- `runs.scenario_id` is populated for scenario applies.
- The `Orchestrator` constructor accepts a `scenario_id` that flows through every task in the resulting run, and the repository overlay / input-fingerprint / compare **serving view + repository** (`indicator_result_compare_v` / `list_indicator_compare`) are all real. **Status:** the workflow API endpoint (`POST /api/v1/projects/{id}/workflow-runs`) refuses a `scenario_id` ("scenario workflows are not available in this release"), and the HTTP compare endpoint was removed (slice 2c), so scenario-tagged applies/compares are reachable from the Orchestrator/repository layer but **not** through any HTTP endpoint — wiring them is a follow-up.
- An apply against a scenario reuses successful baseline tasks via the duplicate-run guard *only when the underlying inputs do not change under the scenario*; otherwise the input fingerprint diverges and a fresh result_set is computed.

### Configuration (in `04_CONFIGURATION_MANAGEMENT.md`)

- **Status:** `ProjectConfig` has **no `scenarios` section yet** — config-driven scenario authoring (declaring scenarios in YAML/web forms that create `scenario` rows + `scenario_delta` deltas) is **planned, not active in v1**. Today scenarios + deltas are created through the `ScenarioRepository` ports directly; the underlying tables and repository are real.

## Tables (implemented in v1)

The full schemas of `catalog.scenario` and `curated.scenario_delta` live in [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md). Summary:

### `catalog.scenario`

Named scenario per project, with optional `parent_scenario_id` chaining (max depth 5), tied to a `config_snapshot_id`. Immutable once referenced by an `indicator_result_set`.

### `curated.scenario_delta`

Append-only typed deltas with six `delta_kind` values:
- `feature_add`, `feature_remove`
- `observation_override`, `observation_remove`
- `relationship_add`, `relationship_remove`

The repository computes a scenario's resolved view at read time by walking the `parent_scenario_id` chain and applying deltas in order. Clients (kernels, indicators, reports) see only the resolved view.

## Concrete schemas

Pydantic v2 models. Naming conventions per `04_CONFIGURATION_MANAGEMENT.md`, "Naming conventions (canonical reference for all schemas)".

### `ScenarioDelta` — discriminated union over the six delta kinds

Used in `ProjectConfig.scenarios[*].deltas` (per `04_CONFIGURATION_MANAGEMENT.md`) and persisted to `curated.scenario_delta`.

```text
ScenarioDelta  (tagged union; discriminator = "kind")

  FeatureAddDelta
    kind                            Literal["feature_add"] = "feature_add"
    target_feature_type_slug        str
    payload                         FeatureRow         # see 05_DATA_PIPELINE.md
                                                       # "Concrete schemas"

  FeatureRemoveDelta
    kind                            Literal["feature_remove"] = "feature_remove"
    target_feature_type_slug        str
    target_feature_id               UUID               # baseline feature being removed

  ObservationOverrideDelta
    kind                            Literal["observation_override"] = "observation_override"
    target_feature_id               UUID
    target_attribute_key            str
    payload                         ObservationOverridePayload

  ObservationRemoveDelta
    kind                            Literal["observation_remove"] = "observation_remove"
    target_feature_id               UUID
    target_attribute_key            str

  RelationshipAddDelta
    kind                            Literal["relationship_add"] = "relationship_add"
    payload                         FeatureRelationshipRow   # see 05_DATA_PIPELINE.md

  RelationshipRemoveDelta
    kind                            Literal["relationship_remove"] = "relationship_remove"
    parent_feature_id               UUID
    child_feature_id                UUID
    relationship_kind               Literal["spatial_containment",
                                            "network_proximity",
                                            "euclidean_proximity"]

ObservationOverridePayload
  value                             float | int | bool | str | dict | list
  unit                              str | None        = None
  quality_flag                      Literal["ok", "low_coverage", "imputed",
                                            "interpolated", "suspect"] | None = None
  confidence                        float | None      = None     # in [0.0, 1.0]
```

### `Scenario` — the read model (`GET /api/v1/scenarios/{scenario_id}` is planned; not yet wired)

```text
Scenario

  id                                UUID
  project_id                        UUID
  name                              str               # project-unique
  description                       str | None
  parent_scenario_id                UUID | None       # chain depth ≤ 5
  config_snapshot_id                UUID
  delta_count                       int               # convenience
  is_immutable                      bool              # true once any
                                                      # indicator_result_set
                                                      # references it
  created_by                        str
  created_at                        datetime
```

### `ScenarioDeclaration` — what users write in `ProjectConfig.scenarios`

```text
ScenarioDeclaration                                   # see 04_CONFIGURATION_MANAGEMENT.md

  name                              str               # project-unique slug
  description                       str | None        = None
  parent_scenario                   str | None        = None
                                                      # name of another scenario
                                                      # in the same project
  deltas                            list[ScenarioDelta] = []
```

The repository converts a `ScenarioDeclaration` into a `catalog.scenario` row plus N `curated.scenario_delta` rows on save. Subsequent edits that add deltas are accepted only while `is_immutable=False`; once any `indicator_result_set` references the scenario, the scenario freezes and edits create a new scenario id.

## Indicator transparency

Indicators do not know about scenarios. The reasons:

1. **Authoring stays simple.** A contributor adds a new indicator without thinking about scenario semantics; their kernel just receives typed inputs.
2. **One indicator works for any scenario.** Switching from baseline to "Scenario B" does not require touching kernels.
3. **Comparisons are mechanical.** Comparing baseline to a scenario is a join on `feature_id` + `indicator_slug` filtered by `scenario_id`; no per-indicator comparison logic.
4. **Lineage stays clean.** Each `indicator_result_set` carries its `scenario_id`; full provenance for any value is `(indicator_definition, parameters, config_snapshot, scenario, source ingestion runs)`.

The contract: **kernels read `inputs`. The worker decides whether `inputs` came from baseline or a scenario.** Kernels that branch on `ctx.scenario_id` are not portable across scenarios and are rejected in review.

## Comparison and serving (data model present; HTTP endpoint parked)

The comparison **data model** is in place:

- `serving.indicator_result_compare_v(baseline_set_id, scenario_set_id)` serving view — one row per `feature_id` with both values and a delta column — **stays** (migration `0007`), as does `ServingRepository.list_indicator_compare`. Results on the grid are not in the view: the repository compares their two layers in Python.
- The HTTP endpoint that wrapped it (`GET /api/v1/projects/{project_id}/indicators/compare`) was **removed in slice 2c**: with no API to author scenarios it could only ever return baseline rows, so it was unreachable for its purpose. Unparking it is a thin re-add of the router over the view that already exists.

The data model's long-format shape (one row per feature, `scenario_id` first-class) keeps comparison a mechanical join whenever the surface is unparked.

V2 stage adds:

- Multi-scenario comparison reports (`@report` consuming N scenarios at once).
- Frontend scenario authoring UI (the v1 surface is YAML or API; v2 adds web-form editing of deltas).
- Scenario chaining beyond depth 5 (rare; v2 may relax the cap or introduce a closure-style optimization for chains).

## Resolved decisions (v1 commitments)

The questions previously listed as "open" are now resolved by the v1 implementation:

1. **Materialization vs on-the-fly resolution** → **on-the-fly** in v1. The repository computes the overlay at read time using SQL union / filter / coalesce. v2 may add materialization-on-apply behind the same repository contract for very large scenarios; v1 measurements on city-scale data show on-the-fly resolution is sub-second.
2. **Scenario chaining depth** → **chained, capped at 5**. The chain is walked via `parent_scenario_id` and produces an ordered ancestor list applied to baseline reads. Cycles rejected at write time.
3. **Override semantics for observations** → **transparent**. Indicator kernels depending on an overridden observation see the override automatically when running under the scenario; the kernel is scenario-blind by contract.
4. **Snapshot vs live scenario** → **immutable on first use**. A scenario referenced by any `indicator_result_set` cannot accept new deltas. Modifying creates a new scenario id; the old scenario remains for historical comparison.
5. **Comparison API ergonomics** → **per-indicator** when unparked (a `GET …/indicators/compare?indicator_slug=…&scenario_id=…` router over `indicator_result_compare_v`). The endpoint is parked in slice 2c (the view remains); per-scenario aggregate endpoints (`GET /api/v1/scenarios/{a}/vs/{b}`) stay later polish.

## What v1 must *not* do

To keep v2 cheap, v1 must avoid these traps:

- **Do not** add a non-nullable `scenario_id` anywhere. Baseline must remain `NULL`-clean.
- **Do not** assume the `feature` and `observation` tables hold the only features and observations a worker ever sees. The repository contract is the seam; v1 implementations always return baseline, but the signature already accepts `scenario_id`.
- **Do not** bake "scenario or not" branching into kernels. The contract is that kernels are blind.
- **Do not** ship a closed `aggregation_method` enum that cannot describe scenario-aware aggregations. The current enum is fine; just keep `none`/`custom` available.
- **Do not** generate per-indicator serving views that filter `scenario_id IS NULL` implicitly — every indicator-facing serving view must accept and respect a `scenario_id` parameter (or be parameterized by one) when it ships.

## Cross-references

- [`01_TERMINOLOGY.md`](01_TERMINOLOGY.md) — definitions of `Scenario`, `Baseline`, `Scenario delta`.
- [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) — `scenario_id` on `indicator_result_set`, fingerprint composition, duplicate-run guard.
- [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md) — repository signatures, `ScenarioRepository` port.
- [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md) — kernel-unaware contract, scenario-checking anti-pattern.
- [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md) — how `scenario_id` flows through planner → worker → repositories.
- [`20_MIGRATION_STRATEGY.md`](20_MIGRATION_STRATEGY.md) — Phases 4–7 deliver the scenario data model and overlay; Phase 9 (UX polish) adds frontend authoring and multi-scenario comparison reports.
