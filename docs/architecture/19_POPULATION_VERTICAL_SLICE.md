# Population Vertical Slice

Population raster is the first canonical end-to-end workflow. It exercises the new source, asset, observation, indicator, and serving contracts without taking on OSM network complexity.

> **Historical note (build-time milestone).** This slice was the *first* end-to-end workflow during the build, exercised in isolation. It is **not** a shipping product mode: as of the mandatory-OSM change, `ProjectSources.osm` is required, so a project always resolves the full OSM chain and there is no population-only apply. The contracts validated here still hold; they are simply always accompanied by the OSM chain at runtime.

## Target flow

```mermaid
flowchart TD
    popcfg["population config<br/>service or file"] --> popldr["RasterGridLoader<br/>(raster→cells primitive)"]
    popldr --> src["catalog.data_source<br/>GHS-POP or custom raster"]
    popldr --> run["catalog.ingestion_run"]
    run --> raw["Raw raster (sha256-addressed)"]
    raw --> stdz["Standardized COG raster"]
    stdz --> asset["catalog.file_asset (target; not wired in v1)"]

    regldr["RegionLoader"] --> rfeat["curated.feature (region)"]
    rfeat --> popldr
    popldr --> gfeat["curated.feature (grid_cell)<br/>(one cell per raster pixel)"]

    asset --> zones["population to_curated step<br/>(zonal stats)"]
    gfeat --> zones

    zones --> obs["curated.observation<br/>population values by grid_cell"]
    obs --> ind["population_per_sqkm indicator"]
    ind --> rs["curated.indicator_result_set"]
    rs --> res["curated.indicator_result"]
    res --> serving["serving.observation_current_v + indicator_result_current_v"]
    serving --> api["API / tiles / frontend"]
```

The slice exercises the full chain: a region loader (`RegionLoader`) and a raster→cells loader (`RasterGridLoader`) — the raster IS the grid; no separate tessellation needed for the population pipeline. The validation gate, the canonical indicator runtime, and serving views complete the chain. See `05_DATA_PIPELINE.md`, "Loader contract" for the loader patterns.

## Inputs

Population config remains in `config.yaml` as project intent.

Supported source intent:

- Uploaded / server-side GeoTIFF source (provider `GHS-POP` via the `ghs_pop_2023a` preset, or a custom `user` raster), storage type `raster`.
- **Auto-fetch service sources (implemented):** `worldpop_r2025a` (provider `WorldPop`) and `ghsl_ghs_pop_r2023a` (provider `GHS-POP`, 100 m) — the raster is downloaded for the AOI at apply via `RasterGridLoader`'s `fetch` spec (Mode B). Neither is resampled: WorldPop arrives in WGS84 (EPSG:4326), GHSL on its native 100 m World Mollweide grid (ESRI:54009), which the canonical grid shares. See `POPULATION_SOURCES.md` for the one method every source goes through and what each product is, `specs/loaders/raster_grid.md` §4 and `LOADER_CONFIGURATION.md` "Population source modes".

The loaded canonical source state must be persisted in `catalog.data_source`.

## Raw

For file inputs, Raw stores the uploaded or referenced raster copy as it arrived, content-addressed by `sha256`.

For service inputs, Raw stores the downloaded source tile(s) or a source manifest sufficient to re-run the transformation. The implementation can choose the exact representation during coding, but it must be linked to the ingestion run and recorded with a content hash.

## Standardized

Standardized stores the analysis-ready raster asset, conforming to the `raster_v1` Standardized contract (see `05_DATA_PIPELINE.md`).

Rules:

- COG format (Cloud-Optimized GeoTIFF).
- EPSG:4326 unless explicitly documented otherwise on the asset.
- Standardized artifacts are durable + content-addressed on disk (a re-apply
  with unchanged input reuses the prior conversion rather than re-running it).
- `catalog.file_asset` registration (resolution / bounds / per-band metadata on
  `file_asset.metadata_json`, contract version on the row) is **target design,
  not yet wired in v1** — see `05_DATA_PIPELINE.md` "CuratedWriteBatch" /
  "FileAssetRegistration" status notes. Nothing reads `catalog.file_asset` yet.

## Curated features

The population workflow requires spatial units to attach observations to.

Minimum v1 options:

- Region feature from project region.
- Grid-cell features generated for analysis.

The implementation should choose one default spatial unit for the first slice: grid cells are preferred because population values naturally attach to repeated spatial units and can feed later indicators.

## Curated observations

Zonal stats compute population values per feature.

Recommended observation keys:

- `population_total_<year>`
- `population_count_<year>` if preserving current indicator language is useful

Observation rows must include:

- Feature ID.
- Source ID.
- Ingestion run ID.
- Numeric value.
- Unit `people`.
- Lineage pointing to the raster asset and statistics method.

## Indicator result

`population_per_sqkm` should become a canonical indicator result over the population observations.

During transition, the existing raster artifact may still be materialized for API compatibility. The canonical result is the row set in `curated.indicator_result`.

## Serving views

Population v1 should expose:

- Current population observations by feature.
- Current population indicator results by feature.
- A map-friendly view with feature geometry and population value.

The exact view names follow the canonical model: population observations are served via `serving.observation_current_v` (current observations joined to feature type) and the `population_per_sqkm` indicator via `serving.indicator_result_current_v`. (There is no dedicated `population_observation_v` view.)

## Compatibility

Existing API behavior should continue while the slice is introduced:

- Job submission still returns run/job IDs.
- Artifacts still exist where current frontend/API paths require them.
- New canonical result rows are additive until consumers migrate.

## Acceptance criteria

The population slice is ready for implementation when:

- Source registration rules are clear for service and file sources.
- Raw and Standardized outputs are defined.
- Project DB tables and serving views are defined.
- Spatial unit choice is confirmed.
- Observation keys and indicator result semantics are defined.
- Compatibility artifact behavior is explicit.

## Verification by Phase 6 — what this slice tests

The architecture is documentation-first; every commitment is a *claim* until exercised by code. Phase 6 (this slice) is the explicit validation moment for the following architectural commitments. Each item below is a property the slice's implementation must demonstrate before the architecture is considered "verified by use."

### Loader contract claims tested

- **Raster-native cells loader** — `RasterGridLoader` exercises `derive` (one-shot: COG validation → region clip → per-pixel emit). Tests: content fingerprinting via `source_fingerprint`, optional COG validation gate, `ExpectationSet` gate on emitted observations.
- **Pure derivation loader** — `RasterGridLoader` (upstream `region`, clips the raster to the AOI) and `RegionLoader` exercise the loader-chaining pattern. Tests: `upstream_loaders` resolution, derivation-step idempotency keyed on upstream `ingestion_run.id`.
- **`CuratedWriteBatch` with relationships** — `RasterGridLoader` writes `feature_relationship` rows (`grid_cell` → `region`, `spatial_containment`) atomically with the features. Tests: current-row uniqueness invariant on the relationship table; transitive descendants/ancestors recomputed on read.
- **Validation gate behavior** — deliberately corrupt a Standardized raster fixture; confirm records route to `catalog.ingestion_quarantine` rather than silently propagating.

### Canonical data model claims tested

- **Two-tier database boundary** — (historical: workflow runs now land in the control plane, ADR 0026) runs/tasks landed in the global orchestration DB; canonical state in the project spatial DB; FK references work across the boundary.
- **Current-row uniqueness** on `feature` and `observation` enforced via repository invariant under concurrent writes. Tests: stress test with two concurrent ingestion attempts of the same source.
- **Reprojection policy** — the legacy `ghs_pop_2023a` **upload** preset arrives in Mollweide (ESRI:54009); Standardized COG records source CRS in `metadata_json.crs`; observations land in EPSG:4326 via the zonal-stats step. (The `ghsl_ghs_pop_r2023a` **auto-fetch** arrives on that same Mollweide grid and `worldpop_r2025a` in WGS84; neither fetch reprojects. See Inputs above.) Tests: confirm no kernel reprojects.
- **JSON-column policy** — confirm planner / sync / worker code branches on no JSON columns; only on typed columns.

### Indicator runtime claims tested

- **Pydantic IDL pipeline** — `population_per_sqkm` indicator's generated JSON Schema matches the OpenAPI surface and the frontend SDK without hand-coding.
- **Functional core / imperative shell** — the kernel passes a test-harness suite that fabricates typed `Inputs` without any DB.
- **Catalog sync** — adding/renaming the indicator triggers idempotent sync; manifest hash short-circuit confirmed; cycles rejected at sync time.
- **Duplicate-run guard** — re-applying the same snapshot is a no-op; tasks reuse via `(slug, input_fingerprint, scenario_id)` partial uniqueness.

### Orchestration claims tested

- **End-to-end apply** — `POST /api/v1/projects/{id}/workflow-runs` starts the workflow; polling `GET /api/v1/projects/{id}/workflow-state` shows each phase reach `succeeded`.
- **Task DAG construction** — verified via `GET /runs/{id}/tasks`. Apply is **ingest-only** (the loader chain `RegionLoader → RasterGridLoader → …`, zero indicator tasks); `population_per_sqkm` runs in a separate `kind="indicator_computation"` run (the workflow's indicator phase) over the last ingest's snapshot, with the accessibility distance/density producers scheduled there too (they are `direct`/`composite` indicators, not loaders).
- **Resume after partial failure** — kill the process mid-apply; re-issue apply; verify `succeeded` tasks reuse and only `running` / `pending` tasks re-execute.
- **Cancellation** — `POST /runs/{id}/cancel` during a long-running task transitions tasks to `cancelled` within one cooperative checkpoint.
- **OpenLineage emission** — events emitted at run + task level with parent/child facets; `ghsci.scenarioId` facet present.

### Scenario claims tested

- **Scenario apply** — define a scenario that overrides a population observation for one grid cell; confirm `pop_per_sqkm` differs only for that cell under `scenario_id=S` and is unchanged in baseline.
- **Comparison** — the `serving.indicator_result_compare_v` view + `ServingRepository.list_indicator_compare` return per-feature baseline-vs-scenario deltas. (The HTTP comparison endpoint that wrapped it was parked in slice 2c — see `14_SCENARIO_ARCHITECTURE.md` "Status".)
- **Scenario duplicate-run guard** — re-applying the same scenario reuses prior `succeeded` per-step records.
- **Baseline reuse under scenario** — only inputs that change under the scenario invalidate downstream fingerprints; unchanged upstreams reuse baseline `ingestion_run`s.

### Performance claims tested

The quantitative budgets from `06_CANONICAL_DATA_MODEL.md`, "Quantitative performance budgets," are exercised against the slice's reference workload. Specifically:

- Baseline city-scale apply ≤ 5 minutes end-to-end.
- Scenario-tagged apply against unchanged baseline ≤ 30 seconds.
- Hot-path budgets (observation lookup, current-feature reads, closure reads, scenario overlay reads) measured and reported.

If any budget fails, the architecture's claim that "v1 ships on a laptop" needs revision — likely in implementation details (better indexing, narrower batch sizes), not in architectural commitments. But the failure must be visible.

### What this slice intentionally does not test

- Multi-source / multi-region apply (single project, single region).
- GTFS loader and headway accessibility (separate slice; needs GTFS feed availability).
- Multilingual report rendering (separate concern; covered by `13_REPORTS.md` validation).
- Distributed orchestration (out of scope until v2).
- Multi-tenant deployment (out of scope; see `16_SECURITY_AND_DEPLOYMENT.md`).

These are explicitly deferred. Phase 6 is the population slice; later phases exercise additional architectural commitments through their own slices.
