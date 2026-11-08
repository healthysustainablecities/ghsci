# GHSCI Architecture Guide

This directory defines the target architecture for GHSCI's canonical spatial data platform. It is intentionally documentation-first: no schema or code should be rewritten until these contracts are reviewed and accepted.

## Reading order

1. `01_TERMINOLOGY.md` - shared vocabulary and data-routing rules.
2. `02_DATABASE_ARCHITECTURE.md` - global orchestration DB vs project spatial DB.
3. `03_STORAGE_ABSTRACTION.md` - repository ports and backend-swappable storage.
4. `04_CONFIGURATION_MANAGEMENT.md` - YAML, web forms, validation, snapshots, and reproducibility.
5. `05_DATA_PIPELINE.md` - Raw, Standardized, Curated, and ingestion lifecycle (geospatial-native medallion vocabulary).
6. `06_CANONICAL_DATA_MODEL.md` - minimum v1 tables and serving views.
7. `07_INDICATOR_ARCHITECTURE.md` - hub doc: system model, layer seams, v1/v2 line.
8. `08_INDICATOR_AUTHORING.md` - contributor surface: how to add or change an indicator.
9. `09_INDICATOR_LIFECYCLE.md` - catalog sync, deprecation, validation surfaces.
10. `10_INDICATOR_EXECUTION.md` - planner, worker, kernel, materialization, failure semantics.
11. `11_INDICATOR_CATALOG.md` - methodology behind the v1 indicators (**one unified set, no `__legacy` twins**; legacy↔modern method is a per-slug parameter defaulted to the published methodology). The roster itself is not duplicated in prose — read it from the registry or `GET /api/v1/catalog/metrics`.
12. `12_ORCHESTRATION.md` - run model, task DAG, dispatch semantics, and the build-vs-buy rationale for executing **one phase**. Read together with [`adr/0003-server-owned-project-workflow.md`](../adr/0003-server-owned-project-workflow.md), which owns the layer above it (phase sequencing, durable workflow state, the HTTP surface) and supersedes this document's API-surface and SSE sections; doc 12's status table says which of its sections still stand.
13. `13_REPORTS.md` - reports as a third typed-transformation kind (alongside loaders and indicators); localization first-class.
14. `14_SCENARIO_ARCHITECTURE.md` - cross-cutting scenario story; v1 implements core scenario behavior; UX polish in Phase 9.
15. `15_TESTING.md` - layered test architecture (decorator / kernel-unit / repository-contract / loader-integration / apply-smoke / data-quality).
16. `16_SECURITY_AND_DEPLOYMENT.md` - deployment model, security posture, what v1 reserves vs implements vs defers.
17. `17_API_DESIGN.md` - unified HTTP API contract: versioning, error shape (RFC 9457), pagination, idempotency, SSE conventions, OpenAPI generation, v1 endpoint catalog.
18. `18_FRONTEND_ARCHITECTURE.md` - SvelteKit route structure, state management (Svelte 5 runes), generated API contract, terminal-aware query polling, components, MapLibre, JSON-Schema forms, i18n, accessibility, testing.
19. `19_POPULATION_VERTICAL_SLICE.md` - first end-to-end canonical workflow.
20. `20_MIGRATION_STRATEGY.md` - phased transition from the current codebase.
21. `21_MULTI_USER.md` - invite-only identity, opaque sessions, administrator MFA,
    owner-scoped projects, deletion/transfer lifecycle, and the single-worker
    multi-user operating envelope.
22. `22_PRODUCTION_READINESS.md` - real-user deployment contract: threat model,
    security invariants, pilot and resilient-production gates, required evidence,
    SLO/RPO/RTO, and phased hardening programme.
23. `23_VECTORIZED_LOADER_ARCHITECTURE.md` - normative 2026 architecture for
    predicate-pushed, vectorized, bounded-Arrow vector loaders and their parity,
    memory, telemetry, and deployment gates.
24. `24_INDICATOR_PERFORMANCE.md` - normative shared performance architecture
    for storage pushdown, run-scoped derived artifacts, vectorized kernels,
    columnar results, telemetry, and catalog-wide qualification.
25. `25_ANALYTICS_SNAPSHOTS.md` - snapshot export contracts and analytical
    interoperability.
26. `26_FRONTEND_PERFORMANCE.md` - Svelte route-weight, interaction, memory,
    accessibility and release-qualification contracts.

## Target system

GHSCI remains DuckDB-first. The global orchestration DuckDB owns: projects, immutable config snapshots, runs, and tasks. Each project also owns a spatial database that becomes the canonical source of loaded spatial data, observations, feature relationships, scenarios + deltas, indicator metadata + results, and report runs. In v1 that spatial database is DuckDB by default, but application code must depend on repository interfaces so PostgreSQL/PostGIS can be added later without changing indicators, APIs, or ingestion workflows.

Configuration is a first-class interface. Users may edit project intent through YAML, generated web forms, or direct YAML text editing in the web UI. The same typed config model and JSON Schema validate every path. Once a config is applied, the exact normalized config snapshot is stored with the project/run so it can be reproduced. Loaded source state, lineage, observations, and results live in the configured project spatial backend. DuckDB is the v1 default.

```mermaid
flowchart TD
    yaml["config.yaml<br/>import/export"] --> config["Project config model<br/>typed intent"]
    web["Web forms<br/>JSON Schema"] --> config
    config --> validate["Validate + normalize"]
    validate --> snapshot["Config snapshot<br/>versioned/reproducible"]
    snapshot --> submit["API / CLI submission"]
    submit --> orch["Global orchestration DuckDB<br/>projects, snapshots, runs, tasks"]

    snapshot --> ingest["Ingestion pipeline"]
    ingest --> raw["Raw<br/>immutable source files (sha256-addressed)"]
    raw --> stdz["Standardized<br/>analysis-ready assets (COG/GeoParquet)"]
    stdz --> catalog["Project spatial backend: catalog<br/>sources, assets, ingestion runs"]

    catalog --> curated["Project spatial backend: curated<br/>features, observations, indicator metadata/results"]
    curated --> serving["Project spatial backend: serving views"]
    serving --> workers["Indicator workers"]
    serving --> api["API read endpoints"]
    serving --> tiles["Tiles / map layers"]

    workers --> curated
    workers --> mat["catalog.file_asset<br/>materializations (COG/MVT/GeoParquet)"]
    mat --> api
```

## Document ownership

| Document | Owns |
|---|---|
| `01_TERMINOLOGY.md` | Canonical terms, routing rules, boundary between concepts |
| `02_DATABASE_ARCHITECTURE.md` | Database ownership, schemas, migration posture, transaction rules |
| `03_STORAGE_ABSTRACTION.md` | Backend-swappable storage manager, repository ports, adapter rules |
| `04_CONFIGURATION_MANAGEMENT.md` | YAML/web configuration, validation, snapshots, apply semantics, reproducibility |
| `05_DATA_PIPELINE.md` | Ingestion lifecycle, Raw/Standardized/Curated rules, loader contracts, validation gate, lineage events |
| `06_CANONICAL_DATA_MODEL.md` | Minimum v1 tables, columns, lineage, serving views |
| `07_INDICATOR_ARCHITECTURE.md` | Hub doc: system model, layer seams, v1/v2 deferred items |
| `08_INDICATOR_AUTHORING.md` | Contributor-facing decorator surface, typed-input DSL, examples, anti-patterns |
| `09_INDICATOR_LIFECYCLE.md` | Catalog sync algorithm, deprecation flow, validation surfaces |
| `10_INDICATOR_EXECUTION.md` | Planner / worker / kernel contracts, materialization, failure semantics |
| `11_INDICATOR_CATALOG.md` | Methodology behind the v1 indicators: what each family computes, which published choice is the default, which alternatives are opt-in parameters. Deliberately carries no roster — that lives in the registry |
| `12_ORCHESTRATION.md` | Run + task DAG model, dispatch, status aggregation, API surface, OpenLineage at run level; v1 in-process reference implementation; refactoring plan for existing orchestrator code |
| `13_REPORTS.md` | Reports as a typed transformation; `@report` decorator; multilingual rendering; reference benchmarks |
| `15_TESTING.md` | Six-tier test architecture: decorator / kernel-unit / repository-contract / loader-integration / apply-smoke / data-quality |
| `16_SECURITY_AND_DEPLOYMENT.md` | Deployment security posture, multi-user boundaries, release artifacts and explicitly deferred infrastructure |
| `17_API_DESIGN.md` | Unified HTTP API contract: conventions, RFC 9457 errors, pagination, idempotency, SSE, OpenAPI generation, full v1 endpoint catalog |
| `18_FRONTEND_ARCHITECTURE.md` | SvelteKit (Svelte 5 runes) architecture: routes, state, generated API contract, query polling, components, MapLibre, JSON-Schema forms, i18n, accessibility and testing |
| `14_SCENARIO_ARCHITECTURE.md` | Scenario data model + delta tables, scenario-aware repository overlays, worker propagation, fingerprint participation, comparison endpoints; v1 implements core behavior, Phase 9 covers UX polish |
| `19_POPULATION_VERTICAL_SLICE.md` | First implementation slice after docs approval |
| `20_MIGRATION_STRATEGY.md` | Rollout order and compatibility constraints |
| `21_MULTI_USER.md` | Multi-user authentication, authorization, project isolation, admin operations, lifecycle and single-worker envelope |
| `22_PRODUCTION_READINESS.md` | Controlled-pilot and resilient-production release gates, threat model, invariants, operational evidence and phase sequence |
| `23_VECTORIZED_LOADER_ARCHITECTURE.md` | Required architecture and review checklist for new or materially changed vector loaders |
| `24_INDICATOR_PERFORMANCE.md` | Required execution tiers, shared-artifact contract, result transport, geospatial rules, and automatic performance qualification for indicators |
| `25_ANALYTICS_SNAPSHOTS.md` | Analytical snapshot formats, provenance and interoperability contracts |
| `26_FRONTEND_PERFORMANCE.md` | Frontend bundle, network, interaction, memory, correctness and CI qualification rules |
| `METHODOLOGY_DECISIONS.md` | Living register of the SCIENCE choices where more than one answer is defensible: what we do, why, the alternative stated fairly, the measurements, and what would change our mind. Read it before changing a `MethodologyPolicy` field |

## Design decisions already fixed

- GHSCI stays DuckDB-first in v1.
- PostgreSQL/PostGIS compatibility is a design constraint, not a v1 implementation target.
- Application code depends on repository interfaces, not DuckDB SQL.
- YAML and web forms are equal configuration interfaces over the same typed project config model.
- Applied config snapshots are persisted for reproducibility.
- Config expresses desired state; the configured storage backend records loaded canonical state and run history.
- Python decorators remain the indicator authoring interface.
- Indicator metadata and dependencies sync into project spatial catalogs.
- Scenario / intervention behavior is implemented in v1: data model (`catalog.scenario`, `curated.scenario_delta`), repository overlay, worker propagation, fingerprint participation, and a per-indicator comparison endpoint all ship. Scenario UX polish (authoring forms, multi-scenario aggregate reports, materialization-on-apply) lands in Phase 9. Kernels are scenario-blind by contract.
- Population raster is the first canonical vertical slice.
- v1 indicator catalog: **211 slugs, one unified set, no `__legacy` twins** (legacy↔modern method is a per-slug parameter, defaulted to the published methodology) ([`11_INDICATOR_CATALOG.md`](11_INDICATOR_CATALOG.md)).
- No backward compatibility with the legacy `/api/v1/jobs/*` API or the legacy schemas; the legacy paths and migrations are deleted in their owning milestones (no parallel-run window).
