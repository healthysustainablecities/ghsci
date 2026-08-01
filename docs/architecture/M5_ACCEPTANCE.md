# M5 Acceptance — Population Vertical Slice

This document tracks the 23 verifiable claims from
`19_POPULATION_VERTICAL_SLICE.md` against M5 implementation. Each
claim is marked **passing** (verified by code + tests in M5) or
**deferred** (with the milestone where it actually lands and why).

The marquee Tier 5 test at `tests/e2e/test_population_apply.py`
exercises every passing claim end-to-end and skips each deferred one
with an explicit reason that points back to this document.

## Loader contract claims

| # | Claim | Status | Evidence / pointer |
|---|---|---|---|
| 1 | Multi-step external loader (raw_fetch → standardize_to_cog → to_curated) | **passing** | `GhsPopLoader` in `src/ghsci/loaders/builtins/population.py` against a CSV-backed source format; loader contract verified by `tests/integration/test_ghs_pop_loader.py` |
| 2 | Pure derivation loader (upstream_loaders chain) | **passing** | `RegionLoader` (no upstreams) + `GridLoader` (`upstream_loaders=["region"]`); chained in `tests/integration/test_grid_loader.py` |
| 3 | CuratedWriteBatch with relationships (atomic features + containment) | **passing** | `apply_curated_write_batch` on both backends; `test_atomicity_contract.py::test_apply_curated_write_batch_atomic_across_lists` |
| 4 | Validation gate behavior (per-record quarantine; suite-level abort) | **passing (suite-level)**, **deferred (per-record)** | Suite-level: `LoaderRunner._evaluate_expectations` raises `ExpectationSuiteFailed`; tests in `test_validation_gate.py`. Per-record quarantine routing: writes happen via `IngestionQuarantineRepository.record_quarantine_rows`; loader-side per-record routing wired as each loader needs it (M7 — when `OsmLoader`'s expectations include per-record geometry-validity checks). |

## Canonical data model claims

| # | Claim | Status | Evidence |
|---|---|---|---|
| 5 | Two-tier database boundary (global + per-project) | **passing** | M4 storage layer; `DuckdbBackend.open_project_backend` |
| 6 | Current-row uniqueness on feature + observation | **passing** | M4 slices 4-5; repository RMW pattern |
| 7 | Reprojection policy (no reprojection in indicator kernels) | **passing (v1 EPSG:4326 path)** / **deferred (metric_crs)** | All v1 geometries are EPSG:4326; the kernel uses `pyproj.Geod(WGS84)` directly. Metre-based `metric_crs` cells + reprojection-on-ingest land with the rasterio toolchain in M7. |
| 8 | JSON-column policy (planner / sync / worker branch on typed columns only) | **passing** | Worker resolves through repository ports; no JSON-column branches |

## Indicator runtime claims

| # | Claim | Status | Evidence |
|---|---|---|---|
| 9 | Pydantic IDL pipeline (single source of truth) | **passing** | All inputs/outputs are Pydantic models; JSON Schema generated via `model_json_schema` in `IndicatorRegistry.to_manifest` |
| 10 | Functional core / imperative shell | **passing** | `compute_population_per_sqkm` is pure (no I/O); worker is the only canonical-write path |
| 11 | Catalog sync (idempotent on manifest_hash; cycles rejected) | **passing** | M4 slice 7 + slice 6 wiring; `IndicatorRegistry.to_manifest` + `IndicatorCatalogRepository.sync` |
| 12 | Duplicate-run guard ((slug, fingerprint, scenario_id)) | **passing** | M4 slice 7 + slice 6 worker; `tests/integration/test_population_indicator_apply.py::test_apply_idempotent_via_duplicate_run_guard` |

## Orchestration claims

All M6 territory. M5 ships the underlying loader-runner + indicator-worker chain; M6 ("Orchestration Cutover") wires `/api/v1/runs/*`, SSE, cancellation, resume, and OpenLineage on top.

| # | Claim | Status | Where it lands |
|---|---|---|---|
| 13 | End-to-end apply (POST /api/v1/projects/{id}/data-preparation/run → run_id) | **closed in M6** | see `M6_ACCEPTANCE.md` |
| 14 | Task DAG construction visible at GET /runs/{id}/tasks | **closed in M6** | see `M6_ACCEPTANCE.md` |
| 15 | Resume after partial failure (kill -9 mid-apply) | **closed in M6** | see `M6_ACCEPTANCE.md` |
| 16 | Cancellation transitions tasks within ≤ 10s | **closed in M6** | see `M6_ACCEPTANCE.md` |
| 17 | OpenLineage emission (run + task level) | **closed in M6 (run-level)** | see `M6_ACCEPTANCE.md` |

## Scenario claims

| # | Claim | Status | Evidence |
|---|---|---|---|
| 18 | Scenario apply with population override | **partial** | M4 slice 6 ships scenario overlay reads on Feature/Observation/FeatureRelationship; the apply path that exercises them via `IndicatorWorker.run_indicator(scenario_id=…)` works (`scenario_id` flows through). The end-to-end "define a scenario, apply, see different cells" test lives in M6's apply-path acceptance |
| 19 | Comparison endpoint | **closed in M6** | see `M6_ACCEPTANCE.md` |
| 20 | Scenario duplicate-run guard | **passing** | M4 slice 7 + slice 6 worker — the guard's composite key includes `scenario_id` |
| 21 | Baseline reuse under scenario (only changed inputs invalidate fingerprints) | **passing (slice 7 fingerprint)** | The fingerprint composition includes `ingestion_run.id` per resolved row; identical baselines + scenario-only changes reuse correctly |

## Performance claims

| # | Claim | Status | Where it lands |
|---|---|---|---|
| 22 | Baseline city-scale apply ≤ 5 minutes | **deferred** | M7 (real raster path; performance budgets are exercised against the production loader) |
| 23 | Scenario-tagged apply against unchanged baseline ≤ 30 seconds | **deferred** | M7 |

## Summary

| Bucket | Count |
|---|---|
| Passing | 13 |
| Partial | 2 |
| Deferred (M6 territory) | 6 |
| Deferred (M7 territory) | 2 |

M5 ships every claim that's verifiable without M6's orchestration API surface. The deferred-to-M6 claims are explicit:

* `POST /api/v1/projects/{id}/data-preparation/run` (the HTTP wrapper around the loader runner + indicator worker)
* SSE event stream + cancellation + resume drills
* OpenLineage emission

Per the roadmap, M6 is "Orchestration Cutover" — the milestone whose deliverable is exactly that surface. Pulling those claims into M5 would re-couple the two milestones.

The deferred-to-M7 claims are the rasterio + exactextract real path and city-scale performance budgets — those need the geospatial-IO toolchain that M7 introduces alongside `OsmLoader`.

## Honest residuals (not claims, but flagged for transparency)

* **Per-step `ingestion_run` lifecycle.** Architecture says one `ingestion_run` per `transformation_step`. M5 ships one per loader (slice 2 simplification kept through slice 7). The refactor doesn't change v1 behavior of any test; M6 will revisit alongside the orchestrator's per-task lifecycle.
* **`grouped_by` cross-grain aggregation in worker.** The architecture's `grouped_by` resolver lives in `IndicatorWorker._resolve_inputs` for inputs declared with `grouped_by="region"` etc. — used by ~30% of the v1 indicator catalog. `population_per_sqkm` doesn't use it (cell-grain only). Lands in M8 (indicator catalog migration) when the first city-grain indicator is introduced.
* **`IndicatorResultInput` / `AssetInput` / `ParameterInput` resolution.** Slice-6 worker only resolves Feature + Observation. Composite indicators (M8) need `IndicatorResultInput`; raw-asset reads (rare) need `AssetInput`.
* **Materialization triggers.** `materializations=["geojson", "mvt", ...]` declarations are stored on indicator metadata but no materializer runs in v1. Lazy-on-request triggers land in M11 (frontend buildout, the consumer).
* **`RegionFromFile` / `RegionFromPlace`.** v1 supports only `RegionFromBounds`. File-based regions need pyogrio (M7). Place-based regions need a geocoder (v1.x or v2).
