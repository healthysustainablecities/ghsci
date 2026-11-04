# Terminology

This document defines the vocabulary used by the canonical spatial architecture. Each term has one meaning across the codebase and documentation.

## Core terms

| Term | Definition |
|---|---|
| Project | A user workspace with config intent, files, outputs, and a project spatial database. |
| Global orchestration DB | The application-level DuckDB owning projects, immutable config snapshots, runs, and tasks. Per-project canonical state (file assets, features, observations, results) lives in the per-project spatial DB. |
| Project spatial DB | The per-project canonical spatial database. DuckDB is the v1 default backend; PostgreSQL/PostGIS may implement the same contracts later. |
| Storage backend | A concrete database implementation behind repository interfaces, such as DuckDB now or PostgreSQL later. |
| Repository port | A backend-neutral interface for canonical operations such as registering sources, writing observations, or reading serving data. |
| Source | A registered external or user-provided dataset, service, or generated data stream. |
| Asset | A concrete file or object produced by a source or ingestion run, such as a COG, PBF, GeoParquet, or CSV. |
| Loader | A typed unit of code that produces canonical features (or observations). External fetching is one kind of first step; reading upstream loaders' outputs is another. Loaders chain via `upstream_loaders` to form a DAG. There is no separate concept for "feature derivers" — a derivation is a loader whose inputs are other loaders. See `05_DATA_PIPELINE.md`, "Loader contract". |
| Ingestion run | A recorded attempt to execute one `transformation_step` of a loader, producing Raw, Standardized, or Curated state. |
| Raw | Immutable, content-addressed copy of source material exactly as it arrived. Equivalent to "raw zone" / "landing zone" in lakehouse terminology and "Bronze" in Databricks medallion vocabulary. |
| Standardized | Cleaned, format-conformant, schema-on-write assets ready for canonical loading or direct computation (CRS-normalized, geometry-validated, format-canonical). Equivalent to "Analysis Ready Data (ARD)" in Earth-observation conventions and "Silver" in Databricks medallion vocabulary. |
| Curated | Canonical typed tables for features, observations, indicator metadata, and results. |
| Serving | Stable read views over Curated tables for APIs, workers, and tiles. |
| Feature | A spatial object with identity and geometry, such as a region, grid cell, road, POI, or administrative area. |
| Feature relationship | A typed relationship between two features. Three v1 kinds: **spatial_containment** (one parent per child, transitive), **network_proximity** (many-to-many, parameterized by `relationship_metric` and `distance_m`), **euclidean_proximity** (many-to-many, parameterized by `distance_m`). Stored in `curated.feature_relationship`. The standard relational/Kimball/OMOP bridge-table pattern, named for spatial features. Drives cross-grain aggregation indicators and accessibility loaders. The `custom_area` grain has none: a grid cell can sit in several areas, so its indicators resolve membership from geometry. The closed enum is additively extensible (e.g. an `administrative_parent` or `aoi_membership` kind can land later) without schema migration. See `06_CANONICAL_DATA_MODEL.md`. |
| Transitive containment reads | The transitive descendants of a `spatial_containment` chain. **Recomputed on read** by walking the base `feature_relationship` edges — a recursive CTE in each adapter (`list_descendant_ids_of`). There is no materialized closure table (removed; depth ≤ 2 single-city hierarchies, sub-millisecond walk — see `06_CANONICAL_DATA_MODEL.md` and `ARCH_REMEDIATION_PLAN_2026-06-14.md` P1-03'). Backs the reporting scope (which features of a grain lie inside the analysis region); `grouped_by` resolves direct parents only. |
| Observation | A measured or derived value about a feature, such as population, NDVI, distance, or count. |
| Indicator definition | The canonical contract for an analytical metric: value semantics, result grain, inputs, parameters, dependencies, and materializations. |
| Indicator input | A declared requirement for an indicator, such as a feature type, observation attribute, prior indicator result, asset, or parameter. |
| Indicator result set | Metadata for one execution batch of an indicator, including config snapshot, parameters, status, code version, and lineage. |
| Indicator result | A user-facing computed indicator value for one feature within a result set. |
| Artifact | A file materialization or pointer used for API compatibility, downloads, or cache reuse. |
| Region | The analysis boundary declared by project intent and persisted as canonical feature state. |
| AOI | A named area of interest inside a project. AOI behavior is not required in v1, but the term is reserved. |
| Baseline | Canonical project state with no scenario applied. In every storage row this is `scenario_id IS NULL`. |
| Scenario | A named, project-scoped collection of deltas over baseline canonical state, plus optional configuration overrides. **Implemented in v1.** Stored in `catalog.scenario` + `curated.scenario_delta`; resolved as a read-time overlay by the repository layer; propagated through every run, task, and indicator result_set via `scenario_id`. See `14_SCENARIO_ARCHITECTURE.md`. |
| Scenario delta | One additive (`feature_add` / `relationship_add`), subtractive (`feature_remove` / `observation_remove` / `relationship_remove`), or override (`observation_override`) change recorded against a scenario. Stored in `curated.scenario_delta` (active in v1). |

## Routing rules

Every incoming dataset must be classified before it is loaded. The routing question is: what does this dataset represent?

```mermaid
flowchart TD
    incoming["Incoming dataset"] --> question{"What does it represent?"}

    question -->|"Spatial objects with identity"| feature["curated.feature"]
    question -->|"Measurement about objects"| obs["curated.observation"]
    question -->|"Large file asset"| asset["catalog.file_asset"]
    question -->|"Computed metric for users"| result["curated.indicator_result"]

    asset -->|"zonal stats / extraction"| obs
    asset -->|"object detection / extraction"| feature
    obs -->|"indicator computation"| result
    feature -->|"indicator computation"| result
```

Use these rules:

- Data that defines spatial objects becomes `curated.feature`.
- Data that measures or describes existing objects becomes `curated.observation`.
- Large files are registered as `catalog.file_asset` and then derive features or observations.
- User-facing computed metrics become `curated.indicator_result`.
- File artifacts are not canonical results. They are compatibility outputs or optimized materializations.

## Examples

| Input | Canonical route |
|---|---|
| Project region polygon | `curated.feature` with feature type `region` |
| Grid cells generated inside a region | `curated.feature` with feature type `grid_cell` |
| GHS-POP raster | `catalog.file_asset`, then zonal stats into `curated.observation` |
| OSM POIs | `curated.feature` with feature type `poi` |
| Count of POIs near each grid cell | `curated.observation` or `curated.indicator_result` depending on whether it is an input measurement or a published metric |
| Accessibility score | `curated.indicator_result` |

## Naming guidance

- Use stable snake-case slugs for feature types and indicators.
- Use attribute keys for observations, for example `population_total_2020`.
- Use indicator slugs for results, for example `population_per_sqkm`.
- Do not encode source-specific filenames into canonical slugs.
