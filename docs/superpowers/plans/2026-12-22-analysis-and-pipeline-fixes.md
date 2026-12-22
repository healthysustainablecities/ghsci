# Analysis Page and Pipeline Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** What the Analysis page shows is always true to the last run, failures recover or say so, and each rule lives in one place.

**Architecture:** Six pull requests. Each bug is fixed where all callers meet (one "busy" error class, one retry rule for every read, one refresh list after a phase, one layers-manifest reader), and the copies are deleted in the same pull request. No new dependency, no new service, no migration.

**Tech Stack:** Python 3.12, FastAPI, SQLite, DuckDB / Postgres; SvelteKit, Svelte 5 runes, TanStack Query 6, Paraglide; pytest and vitest.

**Spec:** the review of 2026-12-22; its findings are the table below.

## Findings and where they are fixed

| # | Finding | Task |
|---|---|---|
| 1 | One failed indicator keeps the whole old result set on show, marked current | 3 |
| 1b | Results go live before the phase succeeds; a crash in between is not recorded | 3 |
| 2 | A cancel during publishing is lost | 2 |
| 3 | Areas coloured by an access metric keep the old run's values | 12 |
| 4 | "Project busy" counts as a failure in two places | 1 |
| 5 | Access squares keep an old file when only their scoring or population changed | 7 |
| 6 | A stopped data preparation serves new layers under the old version | 8 |
| 7 | The page does not recover after an outage | 9 |
| 8 | Failures are hidden (lists, Run and Cancel, "no results") | 8, 9, 10 |
| 9 | The page does a controller's job; slugs are parsed; the raster swap exists twice | 11, 12, 13 |
| 10 | Two layers-manifest implementations | 14 |
| 11 | Postgres rebuilds the grid index on every read | 6 |
| 12 | Repeating a finished request marks fresh results stale | 4 |
| 13 | "A phase ended" is handled in three places | 10 |
| 14 | Large bodies are built on the event loop; input cache keeps old runs; dots cut at tile edges | 6, 15 |
| 15 | Lost keyboard focus, a layer error that never clears, English strings | 10, 13 |
| 16 | Unused retry code; the orchestrator is assembled twice and is 1,750 lines | 5, 16 |

## Global Constraints

- Work in a new worktree cut from a freshly fetched `origin/main`. One branch per pull request (A to F).
- **Edits that make every project compute again ship together, in pull request A.** `storage/errors.py`, `project_lease.py`, `grid_layers.py` and the DuckDB storage files are part of the code identity of both the results and the loaded data, so A costs each project one full re-run, data preparation included (downloads stay cached). No other pull request may: do not edit `src/ghsci/indicators/`, `src/ghsci/spatial/`, `src/ghsci/loaders/` or those storage files in B to F. Prove it before each of them: `indicator_code_version(spec)` for every registered spec, and `loader_code_version(cls)` for every builtin loader, are identical on `origin/main` and on the branch.
- No new dependency. No edit to an applied migration.
- A second copy of a rule is deleted in the task that creates the shared one, with the tests that only protected the copy.
- Behaviour documented in `docs/architecture/` or an ADR changes in the same pull request as the code.
- Both editions: a change to `storage/` is made in DuckDB and Postgres, and the contract tests run on both.
- New interface text goes in `svelte/messages/en.json` and `es.json`, with new Spanish keys marked `"draft"` in `es.review.json`; then `npm run i18n -- --sort`.
- API schema changes: `make generate-api`, and commit `openapi.json` and `schema.d.ts`.
- Only the touched tests while working; one full `make test-fast` and `npm test` before each pull request. Each adds a line to `CHANGELOG.md`.
- Python runs through the project `.venv`. Stage files by name, never `git add -A`.
- Pushing, opening a pull request, merging and deploying each need the owner's word.

## Decisions for the owner

1. **A partly failed run publishes what succeeded** (Task 3). The failed indicators disappear until the next good run, and the run chip names them. The alternative, keeping the old set and marking it out of date, would block every new result of a project that has one permanently failing indicator. The documentation (`12_ORCHESTRATION.md`, "Partial success") already promises the recommended behaviour.
2. **The unused automatic task retry is deleted, not wired up** (Task 5). A re-run already reuses finished work.

3. **Pull request A makes every project re-run once, in full** (Tasks 1 and 6). Results do not change. If that is unwelcome now, hold those two tasks: Tasks 2 to 5 touch none of these files.

## Review Focus

- **Every indicator fails:** the run is `failed` and the previous results stay on show, as today. Task 3.
- **Cancel pressed twice, or as the workflow goes from pending to running:** one cancelled run. Task 2.
- **A read refused for good (403, 404):** it is not asked again for ever. Task 9.
- **Dragging the walking distance quickly, then switching destination:** never a figure of another distance or destination. Task 12.
- **Two tabs open right after a run:** the layers manifest is built once. Task 14.

---

# Pull request A: a run tells the truth

Branch `fix/run-truth`.

### Task 1: One definition of "project busy"

**Files:**
- Modify: `src/ghsci/storage/errors.py`, `src/ghsci/storage/project_lease.py:201`
- Modify: `src/ghsci/workflow/publication.py:229`, `src/ghsci/workflow/engine.py:569`, `src/ghsci/storage/duckdb/worker_storage.py:57`, `src/ghsci/api/analysis_state.py:879`
- Modify: `src/ghsci/workflow/recovery.py` (`on_startup`, `_relaunch_abandoned_ready`)
- Test: `tests/contract/test_phase_publication_contract.py`, `tests/contract/test_workflow_recovery_contract.py`

**Interfaces:**
- Produces: `class ProjectDbUnavailableError(StorageError)` in `storage/errors.py`: another process owns the project database; ask again shortly. `DbLockedError`, `DbConnectionClosedError` and `ProjectDbBusy` become its subclasses and keep their `code` and `status`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("busy", [ProjectDbBusy, DbLockedError, DbConnectionClosedError])
def test_a_busy_project_never_uses_up_publication_attempts(busy, ...):
    # marker_committed phase; markers_for raises busy("held")
    for _ in range(MAX_PUBLICATION_ATTEMPTS + 1):
        publisher.reconcile()
    assert phase().publication_status == "marker_committed"
    assert phase().publication_attempts == 0


def test_startup_leaves_the_phase_of_a_busy_project_to_the_sweep(...):
    # abandoned running phase; is_project_busy returns True; the launcher records calls
    reconciler.on_startup()
    assert launched == []
    assert workflow_status() == "running"
```

- [ ] **Step 2: Run them.** `pytest tests/contract/test_phase_publication_contract.py tests/contract/test_workflow_recovery_contract.py -k "busy"`. Expected: the `ProjectDbBusy` case fails with status `failed`, and the startup test with `failed`.
- [ ] **Step 3: Implement.** The four catch sites name only the base class. `on_startup` skips a workflow whose project is busy, through one private helper shared with `_relaunch_abandoned_ready`; the sweep picks it up after its grace.
- [ ] **Step 4: Run both files.** Expected: PASS.
- [ ] **Step 5: Commit** `fix(workflow): one busy error, never counted as a failure`.

### Task 2: A cancel always wins

**Files:**
- Modify: `src/ghsci/storage/interfaces/workflow.py`, `src/ghsci/storage/sqlite/repositories/workflow.py` (`set_phase_ready`)
- Modify: `src/ghsci/workflow/engine.py` (`_start`), `src/ghsci/api/routes/workflow.py:600`
- Test: `tests/contract/test_workflow_engine_contract.py`, `tests/contract/test_workflow_repository_contract.py`

**Interfaces:**
- Produces: `WorkflowRepository.request_cancel(workflow_run_id: str) -> bool`: one `UPDATE … SET status = 'cancelling' WHERE id = ? AND status IN ('pending', 'running')`; `True` when the workflow is now `cancelling`.
- Changes: `set_phase_ready` also requires, in the same statement, that the phase's workflow is not `cancelling` or terminal.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_cancel_during_publication_stops_the_next_phase(plane, launcher, project):
    # data preparation succeeded; the publish callback calls request_cancel, then advance
    engine.advance(workflow.id)
    assert launcher.started == ["data_preparation"]
    assert status(workflow.id) == "cancelled"


def test_no_phase_becomes_ready_under_a_cancelling_workflow(plane, project):
    plane.workflow.request_cancel(workflow.id)
    assert plane.workflow.set_phase_ready(phase.id) is False


def test_cancel_wins_over_pending_to_running(plane, project):
    plane.workflow.set_workflow_status(workflow.id, status="running", expected="pending")
    assert plane.workflow.request_cancel(workflow.id) is True
```

- [ ] **Step 2: Run them.** Expected: the first fails with `indicator_computation` started and status `cancelling`.
- [ ] **Step 3: Implement.** When `set_phase_ready` refuses, `_start` re-reads the workflow; if it is `cancelling`, it calls `_advance_claimed` again, which finishes it as cancelled. The route replaces its ignored compare-and-set with `request_cancel`; on `False` it re-reads, and answers `already_terminal` when the run has ended.
- [ ] **Step 4: Run both files and** `tests/contract/test_workflow_route_contract.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(workflow): a cancel during publication stops the run`.

### Task 3: Publish what succeeded

**Files:**
- Modify: `src/ghsci/orchestration/orchestrator.py:847-869` (delete `_serves_no_current_result`)
- Modify: `src/ghsci/workflow/registry.py` (`rewrites_canonical_state`), `src/ghsci/workflow/engine.py` (docstring of `_invalidate_partial_applies`)
- Modify: `docs/architecture/12_ORCHESTRATION.md`, `docs/architecture/06_CANONICAL_DATA_MODEL.md:649`
- Test: `tests/integration/test_orchestrator.py`, `tests/integration/test_early_cutoff.py`, `tests/contract/test_workflow_engine_contract.py`

**Interfaces:**
- Changes: `published = bool(indicator_result_sets) and not cancelled`.
- Renames: `PhaseDefinition.rewrites_canonical_state` to `changes_what_is_served`, true for `data_preparation` and `indicator_computation`: a run on changed inputs that ends without succeeding may already have changed what readers see.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_partly_failed_run_replaces_the_served_results(...):
    # run 1: A and B succeed. Run 2, new parameters: A succeeds, B fails.
    assert final.status == "partial_success"
    served = project_backend.indicator_result.current_succeeded_sets_by_slug(...)
    assert set(served) == {"A"}
    assert served["A"].id == run2_result_set_id


def test_a_run_where_everything_failed_keeps_the_served_results(...):
    assert final.status == "failed"
    assert set(served) == {"A", "B"}


def test_an_indicator_phase_that_dies_on_changed_inputs_stops_vouching(...):
    # current output for inputs X; a phase on inputs Y ends failed
    assert state("indicator_computation").invalidation_reason == "partial_apply"
```

- [ ] **Step 2: Run them.** Expected: the first serves both old sets; the third has no invalidation.
- [ ] **Step 3: Implement**, and replace the comment above `published` with one sentence: a generation is what one run produced, never a mix of two.
- [ ] **Step 4: Repair the tests that used a partial run to leave unpublished sets behind** (`_leave_newer_unpublished_producers` in `test_early_cutoff.py`): make `publish_generation` raise in that run instead. Their subject, reuse against unpublished sets, is unchanged.
- [ ] **Step 5: Run the three files.** Expected: PASS.
- [ ] **Step 6: Commit** `fix(runs): a partly failed run serves its own results, not the old ones`.

### Task 4: A repeated request changes nothing

**Files:**
- Modify: `src/ghsci/workflow/creation.py`, `src/ghsci/storage/interfaces/workflow.py` and `src/ghsci/storage/sqlite/repositories/workflow.py` (`create_workflow_with_phases`), `src/ghsci/api/workflow_service.py:158`
- Test: `tests/contract/test_workflow_route_contract.py`

**Interfaces:**
- Produces: `class CreatedWorkflow(NamedTuple): workflow: WorkflowRunRow; phases: list[PhaseRunRow]; created: bool`, returned by `create_workflow_with_phases` and `create_workflow`.

- [ ] **Step 1: Write the failing test** `test_repeating_a_finished_request_leaves_results_current`: POST with `recompute_policy="always"` and a key, let it finish, POST the same again. Assert the same `workflow_run_id`, and `stale_since is None` for `indicator_computation`.
- [ ] **Step 2: Run it.** Expected: FAIL, `stale_since` set with `upstream_refresh_pending`.
- [ ] **Step 3: Implement.** Skip the whole invalidation block when `created` is false.
- [ ] **Step 4: Run the file and** `test_workflow_creation_contract.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(api): replaying a workflow request invalidates nothing`.

### Task 5: Delete the unused retry machinery

**Files:**
- Delete: `src/ghsci/workflow/retry.py`, `tests/unit/workflow/test_retry.py`
- Modify: `src/ghsci/workflow/recovery.py` (its `RetryPolicy` argument and `promoted_retries`), workflow repository interface and SQLite implementation (`promote_due_retries`, the `next_attempt_at` argument), `src/ghsci/orchestration/orchestrator.py` (`_failure_envelopes`)
- Modify: `docs/adr/0003-server-owned-project-workflow.md` (dated note), the contract tests that named them

- [ ] **Step 1: Confirm nothing uses them.** `git grep -nE "workflow\.retry|promote_due_retries|_failure_envelopes"`. Expected: definitions, tests, and `recovery.py`, whose sweep promotes tasks that nothing ever puts in `waiting_retry`.
- [ ] **Step 2: Delete.** Keep `ghsci/retrying.py`, which production uses. Leave the `waiting_retry` value and the nullable columns in the applied migration; remove `waiting_retry` from the Python literal and queries.
- [ ] **Step 3: Run** `pytest tests/contract -k workflow` and `make type-check`. Expected: PASS.
- [ ] **Step 4: Commit** `refactor(workflow): remove the retry policy nothing used`.

### Task 6: The other edits that cost a re-run

Three small fixes, here so that projects re-run once and not again later.

**Files:**
- Modify: `src/ghsci/storage/grid_layers.py:499`, `src/ghsci/storage/duckdb/tile.py`
- Modify: `src/ghsci/loaders/builtins/{osm,raster_grid,gtfs}.py`, `src/ghsci/orchestration/orchestrator.py:120,1010`
- Test: `tests/unit/test_grid_index.py`, `tests/contract/test_grid_layers_contract.py`, `tests/integration/test_layers_api.py`, `tests/unit/test_download_steps.py`

**Interfaces:**
- A process-wide LRU of 8 grid indexes, keyed by `grid_digest` and guarded by a lock, replaces `GridLayers._index`. The digest covers the lattice, ids, rows and columns, so an entry can never belong to another grid.
- The DuckDB intersect envelope grows by `buffer / extent`, as in `storage_postgres/tile.py`, in both `read_layer_tile` and `network_tile_from_parquet`.
- Each loader with a `prefetch_source` gains `downloads(params: dict[str, Any], *, cached: bool) -> bool`, a classmethod that `prefetch_source` itself uses for its early return. `Orchestrator._downloads_source` calls it, and `_DOWNLOAD_RULES`, the inverted copy of those conditions, is deleted.

- [ ] **Step 1: Write the failing tests:** two `GridLayers` over one project read the index once; a changed grid is read again; a point just outside a tile but within its buffer is in the DuckDB tile; for each loader and parameter set in `test_download_steps.py`, `downloads` is true exactly when `prefetch_source` fetches.
- [ ] **Step 2: Implement, one commit each.** Run the four files on both editions. Expected: PASS.
- [ ] **Step 3: Measure** `/values?format=summary` on Postgres before and after, on the largest local project, and put both figures in the pull request.

---

# Pull request B: a read tells the truth

Branch `fix/read-truth`.

### Task 7: The access raster's name covers all it is drawn from

**Files:**
- Modify: `src/ghsci/orchestration/rasters.py:257-330` (`view_raster_key`), `RASTER_FORMAT_VERSION`
- Test: `tests/integration/test_access_view_api.py`

**Interfaces:**
- `view_raster_key` keeps its signature. For the share, its digest also covers the block rule, `grid.scope`, the population layer digest when the rule is `weighted`, and, when `published` is true, `parameters_json` of each source's published score set (for `pt_any`, `score_slug(source)` of every source; else `grid_access_slug(scored_key(key))`).

- [ ] **Step 1: Write the failing tests** `test_a_new_gtfs_threshold_gives_the_pt_any_squares_a_new_key` and `test_new_population_gives_the_squares_a_new_key`: change only that input, keep the distance sets, and assert `raster_key` differs. Add `test_the_same_inputs_keep_the_key`.
- [ ] **Step 2: Run them.** Expected: the first two fail with equal keys.
- [ ] **Step 3: Implement** by reading the record's parts from `_Grid` before the digest is made. Read the score sets from `current_succeeded_sets_by_slug`. Bump the version.
- [ ] **Step 4: Run the file and** `tests/integration/test_raster_publication.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(map): access squares are named by every input they use`.

### Task 8: No live layers from a half-rewritten store, no failure read as "no results"

**Files:**
- Modify: `src/ghsci/api/routes/layers.py` (`_require_current_generation`, its two callers)
- Modify: `src/ghsci/api/analysis_state.py:886` (`_has_results`)
- Test: `tests/integration/test_layers_api.py`, `tests/unit/test_analysis_state.py`

**Interfaces:**
- `_require_current_generation` also raises `PreconditionFailedError` (409) when the current `data_preparation` state has `invalidation_reason == "partial_apply"`. Tile archives, rasters and tile-cache hits are untouched.
- Both callers check once more after the read, before the answer is cached or marked immutable: `ensure_project_readable`, then `_require_current_generation`.
- `_has_results` returns `False` for `NotFoundError` and for a read that finds nothing; any other exception is logged and returns `None`.

- [ ] **Step 1: Write the failing tests**

```python
def test_live_layers_are_refused_after_a_stopped_data_preparation(...):
    # publish, then mark data_preparation stale with reason "partial_apply"
    assert client.get(f"{layers}/region/geojson?v={version}").status_code == 409


def test_a_layer_replaced_during_the_read_is_not_served_as_immutable(...):
    # the publication changes while the read runs
    assert response.status_code in (409, 410)


def test_a_failed_read_is_unknown_not_missing(...):
    # current_succeeded_sets_by_slug raises RuntimeError; the indicator phase is current
    assert state.results.status == "current"
```

- [ ] **Step 2: Run them.** Expected: 200, 200 and `missing`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run both files.** Expected: PASS.
- [ ] **Step 5: Commit** `fix(api): refuse half-rewritten layers, and report unknown as unknown`.

---

# Pull request C: the page recovers and says so

Branch `fix/page-recovery`.

### Task 9: One retry rule for every read

**Files:**
- Create: `svelte/src/lib/api/queryClient.ts`
- Modify: `svelte/src/routes/+layout.svelte:33`, `svelte/src/lib/api/workflow.ts`, `workspace.ts`, `analysis.ts`, `layers.ts`, `queries.ts` (each `refetchInterval`)
- Modify: `svelte/src/lib/analysis/resultsController.svelte.ts` (delete the refetch when a run settles)
- Test: `svelte/src/lib/api/polling.test.ts`

**Interfaces:**
- Produces:
  - `createAppQueryClient(): QueryClient`, the present defaults plus `refetchInterval: pollInterval()`.
  - `pollInterval<T>(whileWell?: (data: T | undefined) => number | false)`: a failed read is asked again after `recoveryDelay(query.state)`; otherwise `whileWell(data)`, or `false`.
  - `recoveryDelay(state): number | false`: 1,500 ms, doubling with each error in a row, at most 30,000; `false` for a 4xx, except a 409 whose code is not `precondition_failed`.
- Replaces: `heavyReadInterval`'s own error branch.

- [ ] **Step 1: Write the failing tests.** Table test over every polled query in `polling.test.ts`, workflow state and run detail included: error with 500 or no status → 1500; 404 → `false`; 409 `pipeline_running` → 1500; 409 `precondition_failed` → `false`; sixth error in a row → 30000; success at rest → `false`; success in a run → its present cadence.
- [ ] **Step 2: Run** `npx vitest run src/lib/api/polling.test.ts`. Expected: workflow state gives `false` on error.
- [ ] **Step 3: Implement.** Count errors in a row, not `errorUpdateCount`, which never resets: keep the count in a `WeakMap` keyed by the query, cleared on success.
- [ ] **Step 4: Run** the file and `src/lib/analysis/controllers.test.ts`. Expected: PASS.
- [ ] **Step 5: Check in the app.** Scratch API: stop it, choose an indicator, start it again. Expected: the map paints by itself within 30 s, and the chip leaves "Reconnecting…".
- [ ] **Step 6: Commit** `fix(web): every failed read is asked again`.

### Task 10: One refresh after a phase, and no silent failure

**Files:**
- Create: `svelte/src/lib/api/invalidate.ts`
- Modify: `AppTopBar.svelte`, `workflowController.svelte.ts`, Overview `+page.svelte`, `queryKeys.ts`, `workflow.ts` (`startWorkflow`, `cancelWorkflow`), Analysis `+page.svelte`, `ValueRasterLayer.svelte`, `BaseMap.svelte`
- Test: `analysis-page.svelte.test.ts`, `AppTopBar` tests, `BaseMap` tests, `controllers.test.ts`

**Interfaces:**
- Produces: `invalidateAfterPhase(queryClient: QueryClient, projectId: string): Promise<void>` over workspace, analysis state, layers, project indicators, project assets, city summaries, area summaries, access views, attributions and the region layer. New key prefix `queryKeys.areaSummaries(projectId)`.
- Produces: `AnalysisResultsController.retry(): void`, and `failed` also true when the metric list or the painted raster's TileJSON failed.

- [ ] **Step 1: Write the failing tests**
  - A phase change in the top bar calls `invalidateAfterPhase` once, and `area-summary` is read again.
  - With the metrics read failing, the page shows an alert and a "Try again" button; clicking it reads again.
  - With `fetch` rejecting, Run, Cancel and "Reset and run" each show an error toast, and the button is enabled again.
  - A layer error leaves when that source loads, and when it is removed.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** The top bar is the only watcher that refreshes data. The Analysis controller keeps its toasts and the run history; the Overview keeps `releasedAt`. The commands go through the existing `settled()` in `submit.ts`. `BaseMap` stores the failing `sourceId`. `map_failed` becomes "Could not load this indicator", beside a button with the existing `try_again` message.
- [ ] **Step 4: Run the four files.** Expected: PASS.
- [ ] **Step 5: Commit** `fix(web): one refresh after a phase, and every failure is said`.

---

# Pull request D: one owner for areas and walking distance

Branch `refactor/analysis-controllers`.

### Task 11: The server says what an indicator is

**Files:**
- Create: `src/ghsci/api/access_metric.py`
- Modify: `src/ghsci/api/workspace.py` (`WorkspaceIndicatorDescriptor`, `_indicator_descriptor`), `openapi.json`, `schema.d.ts`
- Test: `tests/unit/test_access_metric.py`, `tests/unit/test_metric_distribution.py`

**Interfaces:**
- Produces: `access_keys() -> dict[str, str]`, cached: every grid access slug and its custom-area twin, to its destination key, from the destination registry (`grid_access_slug`, `area_slug(access_share_slug(key))`).
- Produces: `WorkspaceIndicatorDescriptor.access_key: str | None = None` and `opens_areas: bool = False`, true for `AREA_MAPS["walkability"]` only.

- [ ] **Step 1: Write the failing tests:** `access_keys()["pct_access_500m_bar_score"] == "bar"`, `access_keys()["area_pop_pct_access_500m_pt_any_score"] == "pt_any"`, every key is served by the access view route's registry check, and exactly one area descriptor has `opens_areas`.
- [ ] **Step 2: Run, implement, run.** Expected: FAIL on import, then PASS.
- [ ] **Step 3:** `make generate-api`, then **commit** `feat(api): indicators carry their access key`.

### Task 12: Walking distance through svelte-query

**Files:**
- Create: `svelte/src/lib/analysis/accessController.svelte.ts`
- Modify: `svelte/src/lib/api/access.ts`, `queryKeys.ts` (`accessView`)
- Delete: `accessThreshold.svelte.ts`, `accessView.ts` and their tests, once their cases are carried over
- Test: `svelte/src/lib/analysis/accessController.svelte.test.ts`

**Interfaces:**
- Consumes: `access_key` (Task 11), the default retry (Task 9).
- Produces: `accessAnswerQuery(input: () => { projectId: string; key: string | null; version: string | null; threshold: number | null; areas: boolean })`, data `AccessAnswer | null`; its `queryFn` reads the region and, with `areas`, every area file. `placeholderData` keeps the previous answer only for the same project, key and version.
- Produces: `createAccessController(input: () => { projectId: string; key: string | null; version: string | null; areas: boolean })` with `value`, `answer`, `current`, `failed`, `set(metres)`, `refresh()`, `legendTitle` and `rasterUrl: string | null | undefined` (`undefined`: the published raster stands).

- [ ] **Step 1: Write the failing tests**
  - A new `version` reads again, and the old answer is not offered as current.
  - The present cases of `accessThreshold.svelte.test.ts` and `accessView.test.ts`: saved distance, clamping to the search limit, late answers dropped, back to the answered distance after a failure.
  - A failed first read gives `failed === true` with no answer.
  - Changing destination never shows the last destination's answer.
  - At the published distance (`view.exploratory === false`) `rasterUrl` is `undefined`, so one set of tiles is fetched.
- [ ] **Step 2: Prove the last case is safe.** In `test_access_view_api.py`, assert the published view's raster and the published raster hold the same values for a plain destination and for `pt_any`. If they differ, drop that case, keep the view raster and say so in the pull request.
- [ ] **Step 3: Implement.** `localStorage` holds only the chosen distance, under the present key. The query's `signal` replaces the hand-made abort; `refetch()` replaces the retry of pruned rasters.
- [ ] **Step 4: Run the test file.** Expected: PASS.
- [ ] **Step 5: Commit** `refactor(web): the walking distance reads through the query cache`.

### Task 13: The page only composes

**Files:**
- Create: `svelte/src/lib/analysis/areasController.svelte.ts`, `svelte/src/lib/async/rasterReady.svelte.ts`
- Modify: Analysis `+page.svelte`, `resultsController.svelte.ts`, `lib/async/heldFrame.svelte.ts`, `RunFailureImplementation.svelte`
- Delete: `lib/stores/resultsSelection.svelte.ts` and its test
- Test: `areasController.svelte.test.ts`, `rasterReady.svelte.test.ts`, `analysis-page.svelte.test.ts`

**Interfaces:**
- Produces: `rasterReady(url: () => string | null): { readonly ready: boolean; tilesReady(url: string): void }`, true once that address's tiles are in or 2,500 ms have passed. The one copy of the timeout, used by the results controller and the page's access raster.
- Produces: `createAreasController(input: () => { projectId: string; workspace: ProjectWorkspaceManifest | undefined; access: AccessController })` with `measures`, `rows`, `measure`, `frame`, `reference` and `select(slug: string | null)`.

- [ ] **Step 1: Write the failing test** in the page suite, `test('areas coloured by an access metric take the new run’s values')`: choose an access measure by area, publish new result-set ids, and assert the table shows the new figures without touching the slider.
- [ ] **Step 2: Write** `rasterReady` tests with fake timers: ready on tiles, ready after 2,500 ms, and false again on a new address.
- [ ] **Step 3: Move the code.** From the page: lines 162-356. Delete with it the two slug patterns, `OPENING_MEASURE`, the project-switch resets (the layout already remounts the page per project), `ResultsSelection` (a `$derived` of the selected item), `HeldFrame.isLoading` and `fallbackError`.
- [ ] **Step 4: Small page fixes, each with a page test.** Moving between the list, Areas and Downloads puts focus on the back button, and back on the opener; a run that ends does not change the panel while focus is in it. `MetricDistribution` loads through `DeferredComponent`. The page's hard-coded English moves to messages.
- [ ] **Step 5: Run** the page suite, the controllers' tests and `npm run check`. Expected: PASS, and the page under 650 lines.
- [ ] **Step 6: Look at it** on the scratch Las Palmas copy and on a project with custom areas, at 1280×800 and 375×812: every indicator, the slider, Areas, Downloads.
- [ ] **Step 7: Commit** `refactor(web): areas and walking distance leave the page`.

---

# Pull request E: one manifest, cheaper reads

Branch `refactor/one-layers-manifest`.

### Task 14: One layers manifest

**Files:**
- Modify: `src/ghsci/api/layers_service.py`, `src/ghsci/api/routes/layers.py:189-351`, `src/ghsci/api/workspace.py:220-277`
- Test: `tests/unit/api/test_layers_manifest_cache.py`

**Interfaces:**
- Produces: `materialized_manifest(backend: GlobalBackend, project_id: ProjectId, generation: MapGeneration, *, artifact_root: Path, open_project: Callable[[], ProjectBackend] | None) -> MaterializedLayersManifest | None`: the stored manifest when it matches the generation, archives and composites; else built once under a per-project lock, stored and returned; `None` when it must be built and `open_project` is `None`. A complete stored manifest that only lacks a new composite is still served when it cannot be rebuilt.
- Both endpoints call it and add only their run-state fields. A scenario read keeps calling `build_layers_manifest` directly.

- [ ] **Step 1: Write the failing tests:** eight threads ask for a missing manifest and `build_layers_manifest` runs once; `/layers` and `/workspace` list the same layers for one generation; a busy project serves the stored manifest that lacks a composite.
- [ ] **Step 2: Implement and delete both old paths,** with the single miss log line in the new function.
- [ ] **Step 3: Run** the file, `tests/integration/test_layers_api.py` and the workspace tests. Expected: PASS.
- [ ] **Step 4: Commit** `refactor(api): one layers manifest, built once`.

### Task 15: Bodies off the event loop, and a bounded cache

**Files:**
- Modify: `src/ghsci/api/routes/access.py` (`_inputs`), `src/ghsci/api/routes/layers.py`, `src/ghsci/api/routes/indicator_results.py`
- Test: `tests/integration/test_layers_api.py`, `tests/integration/test_access_view_api.py`

**Interfaces:**
- `_inputs(project_id, data_preparation, results_version)`: the current results generation joins the key, so an old run's entries leave with it.
- Layer GeoJSON and `/values`: `ensure_project_readable`, building, `model_dump` and serializing run inside the gated function.

- [ ] **Step 1: Write the failing tests:** a new results generation gives `_inputs` a new cache; `feature_collection` and the GeoJSON's `model_dump` run on a thread other than the event loop's.
- [ ] **Step 2: Implement; run both files.** Expected: PASS.
- [ ] **Step 3: Commit** `perf(api): build large bodies off the event loop`.

---

# Pull request F: a smaller orchestrator

Branch `refactor/orchestrator`. Only after A is merged. No behaviour change.

### Task 16: One assembly, three parts

**Files:**
- Create: `src/ghsci/orchestration/assembly.py`, `src/ghsci/orchestration/loader_phase.py`
- Modify: `src/ghsci/orchestration/orchestrator.py`, `publication.py`, `worker.py:401`, `src/ghsci/workflow/phase_thunks.py:170,676`
- Test: `tests/unit/test_orchestrator_assembly.py`

**Interfaces:**
- Produces: `orchestrator_for(job: WorkerJob, *, deployment: DeploymentConfig, progress: OrchestrationProgressBackend, project_backend: ProjectBackend, event_bus: OrchestrationEventBus | WorkerEventBus | None, lineage_emitter: Any | None) -> Orchestrator`, the only production construction. Both in-process factories call it with the job their `build_job` already makes.
- Moves: the loader loop and downloads of `_dispatch` to `loader_phase.run_loader_phase(...)`; everything from `publish_generation` on to `RunArtifactPublisher.publish_run(...)`. `Orchestrator` keeps the run's life cycle, the indicator dispatch and the task transitions.

- [ ] **Step 1: Write the failing test:** for one indicator job and one data-preparation job, the worker path and the in-process path hand `Orchestrator` the same arguments, apart from progress, event bus and lineage.
- [ ] **Step 2: Implement `orchestrator_for`; run; commit** `refactor(runs): one way to build the orchestrator`. A difference the test finds is a finding: name it in the pull request and keep the worker's value.
- [ ] **Step 3: Move the loader phase; run** `tests/integration/test_orchestrator.py`, `tests/unit/test_download_steps.py`, `test_osm_prefetch.py` and `test_loader_optional_upstreams.py`; **commit.**
- [ ] **Step 4: Move the publication part; run** the same and `test_raster_publication.py`; **commit.** Expected: `orchestrator.py` under 1,200 lines.
- [ ] **Step 5: One real run** of Las Palmas on a scratch copy before and after: same result digests, same files.

---

## Left alone on purpose

- **The custom orchestrator and the two stores.** A workflow framework adds a service and still leaves the lock handover and the publication to write.
- **Five-class legend for yes/no indicators.** `fixedScales.ts` shares one scale so maps compare across projects and scoring modes. That is a design choice, not a slip.
- **One query per city figure, repeated result-set reads, the POI category read.** Not timed, and small. Measure before changing.
- **`on_project_database_invalidated`.** Unwired, but it guards a real case for in-process runs. Task 16 decides: wire it in `orchestrator_for`, or remove it with its test.
- **`semantic_fingerprint` and `reused_output_id`.** Empty nullable columns in both editions. Removing them costs a migration and gains nothing.

## Order

A, then B and C in either order, then D (needs C), then E, then F (needs A). Every pull request can ship alone, once those it needs are in.

## Done when

- Each finding in the table has a test that failed before its fix.
- On a scratch copy: a run with one failing indicator, a cancel during publishing, an API restart during a run and an API outage at rest each end with a page that is correct without a reload.
- `git grep` finds one definition of each: the busy error, the raster timeout, the after-phase refresh, the manifest reader and the orchestrator construction.
