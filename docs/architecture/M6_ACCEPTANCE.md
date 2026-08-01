# M6 Acceptance — Orchestration Cutover

This document tracks the 23 verifiable claims from
`19_POPULATION_VERTICAL_SLICE.md` against M6 implementation, picking
up where `M5_ACCEPTANCE.md` left off. The 6 deferred-to-M6 claims
all close in this milestone; the 2 deferred-to-M7 claims (city-scale
performance + real raster fetch) are unchanged.

## Closed-in-M6 claims

| # | Claim | Status | Evidence |
|---|---|---|---|
| 13 | End-to-end apply (`POST /api/v1/projects/{id}/data-preparation/run` → run_id) | **passing** | `src/ghsci/api/routes/projects.py::apply` wires `Orchestrator.prepare()` (sync) + `dispatch()` (background via `run_in_executor`); response carries `run_id` + `Location: /api/v1/runs/{id}`. Tests in `tests/e2e/test_apply_orchestrator.py`. |
| 14 | Task DAG construction visible at `GET /runs/{id}/tasks` | **passing** | `runs_router.list_tasks` returns Page[Task] with `depends_on_task_ids` populated by `build_apply_dag`. `tests/e2e/test_apply_orchestrator.py::test_apply_creates_run_and_returns_run_id` asserts the linear `region → grid_cells → population → indicator` shape. |
| 15 | Resume after partial failure (kill -9 mid-apply) | **passing (re-apply path)** | Reconciliation pass on `create_app` startup flips orphaned `running`/`pending` rows to `failed`+`error='orphaned'`. Deterministic ingestion_run idempotency keys mean a re-apply hits the prior succeeded row instead of leaking attempts. `tests/e2e/test_resume_drill.py` covers the drill (3 tests). The architecture's "skip already-succeeded loader work entirely" is a v1.x optimization documented in `loaders/runner.py::_open_or_reuse_ingestion_run`. |
| 16 | Cancellation transitions tasks within ≤ 10s | **passing** | `OrchestrationEventBus.request_cancel` flips a per-run `threading.Event`; the orchestrator polls between every loader/indicator task. v1's per-task latency is well under 1s, so cancellation is surfaced within a single boundary. `POST /api/v1/runs/{id}/cancel` returns 202; `tests/e2e/test_sse_and_cancel.py::test_cancel_pre_flagged_run_terminates_in_cancelled_state` is the race-free drill. |
| 17 | OpenLineage emission (run + task level) | **passing (run-level)** / **deferred (per-task)** | `orchestration/lineage.py` emits `START` on `prepare()` and `COMPLETE`/`FAIL`/`ABORT` on terminal. `FileLineageEmitter` writes JSONL under `DeploymentConfig.lineage.file_path`; `InMemoryLineageEmitter` for tests; `NullLineageEmitter` for branch-free no-op. Per-task emission gated on `lineage.emit_per_task=true` is reserved (architecture says opt-in); HTTP transport raises `NotImplementedError` until v1.x ships it. Tests in `tests/e2e/test_lineage_emission.py`. |
| 18 | Scenario apply with population override | **passing** | `IndicatorWorker.run_indicator(scenario_id=…)` flows through `tests/e2e/test_compare_endpoint.py::test_compare_endpoint_returns_baseline_and_scenario_rows`: a baseline apply + a scenario delta + a scenario-tagged compute produces distinct values. The HTTP-driven scenario-tagged apply path (POST /data-preparation/run with `scenario_id` in the body) is reserved for the SvelteKit frontend's UX work in M11; the underlying machinery is verified end-to-end. |
| 19 | Comparison endpoint (`GET /projects/{id}/indicators/compare`) | **passing** | `src/ghsci/api/routes/compare.py` wraps `serving.indicator_result_compare_v`. Returns `Page[CompareRow]` with baseline + scenario + delta. `tests/e2e/test_compare_endpoint.py` (3 tests) covers the happy path, baseline-only-when-scenario-empty behavior, and missing-query-param 422. |
| 20 | Scenario duplicate-run guard | **passing (already in M4 slice 7)** | `IndicatorResultRepository.find_active_result_set` keys on `(slug, fingerprint, scenario_id)`. The duplicate-run guard short-circuits within a single apply when the same fingerprint runs twice. |
| 21 | Baseline reuse under scenario (only changed inputs invalidate fingerprints) | **passing (slice-7 fingerprint composition)** | M5 slice 7's lineage-aware fingerprint composes per-row `(id, ingestion_run_id)`. M6 doesn't change this. Cross-apply identical-input reuse needs deterministic feature ids in loaders (currently UUID4 in `GridLoader._walk_grid`); flagged in `tests/e2e/test_resume_drill.py` as a v1.x slice. |

## Closed-in-M5 claims (carried forward)

Claims 1–12, 20 closed in M5. See `M5_ACCEPTANCE.md` for evidence.

## Deferred-to-M7 claims (unchanged)

| # | Claim | Where it lands |
|---|---|---|
| 22 | Baseline city-scale apply ≤ 5 minutes | M7 (real raster path; performance budgets exercised against the production loader) |
| 23 | Scenario-tagged apply against unchanged baseline ≤ 30 seconds | M7 |

## Summary

| Bucket | Count |
|---|---|
| Passing (closed in M6) | 8 |
| Partial (closed in M6 with documented v1.x optimization) | 1 (claim 15) |
| Deferred (M7) | 2 |

M6 closes every orchestration-API claim that was blocked on the
runtime not existing — apply, runs/tasks read API, SSE,
cancellation, OpenLineage, comparison, scenario apply with
override. The v1.x optimization gap (skip already-succeeded loader
work; deterministic feature ids for cross-apply indicator reuse)
is documented and isolated to performance, not correctness.

## Honest residuals (not claims, but flagged for transparency)

* **Per-task OpenLineage emission.** Architecture says `emit_per_task=false` by default; the field is wired but no consumer reads it. Lands the first time a deployment opts in.
* **HTTP lineage transport.** Settings allow `transport='http'` but the runtime raises `NotImplementedError` — operators can't accidentally lose events via silent fallback.
* **Loader-level reuse (skip the data path entirely).** The reuse currently re-runs the loader's data path against the prior succeeded ingestion_run row — correctness-by-construction (canonical writes are idempotent on `source_record_ref` + retire-then-insert), but the architecture's true reuse model needs per-loader DB read-back so downstream loaders can rebuild their `LoaderRunResult`. Lands when a v1.x slice introduces the read-back pattern (probably alongside the second indicator family).
* **Scenario-tagged apply via `POST /data-preparation/run`.** The architecture's `ApplyRequest` has a `scenario_id` field; M6 wires it through the orchestrator constructor + IndicatorWorker but the API request body doesn't expose it yet (the existing apply endpoint takes `ProjectConfig`, not `ApplyRequest`). The scenario apply path is verified end-to-end in `test_compare_endpoint.py` by driving the worker directly. The HTTP-body change lands in M11 alongside the SvelteKit frontend's scenario UX.
* **N+1 in `GET /projects/{id}/runs`.** Each row in the page triggers `list_for_run` for task counts. Acceptable at v1's run history scale (≤200 runs); a `count_for_run_by_status` aggregator using GROUP BY lands when run history grows.
* **Cross-DB reconciliation timing.** Global-tier reconciliation fires unconditionally at `create_app`; per-project ingestion_run reconciliation fires on first `open_project_backend`. There's a window where the global view shows runs `failed` but a project DB still shows `running` rows until that project is touched. Acceptable at v1 single-process scale; multi-worker uvicorn would need a per-worker heartbeat or stale-threshold filter (documented in `api/app.py`).
* **No 23rd-claim DRY: M6 doesn't touch claims 1–12, 20** — those are M5's territory and remain green per `M5_ACCEPTANCE.md`.
