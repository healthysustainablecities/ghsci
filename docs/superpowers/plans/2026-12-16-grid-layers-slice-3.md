# Grid Layers, Slice 3 (results) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:test-driven-development. One implementer builds the whole slice in order and commits per task. There is no review per task: one review follows the last task.

**Goal:** An indicator's values on the grid are stored once, as a raster file, like the inputs. No result row belongs to a grid square, in either edition, and every number stays the same.

**Architecture:** A result set whose grain is `grid_cell` names its file with two new columns, `grid_layer_digest` and `grid_digest`. The file is written before the transaction that marks the set `succeeded`. Publication, pruning, "Clear results", row-level security and the move between editions then follow the result set, as today.

**Spec:** `docs/adr/0028-grid-values-are-stored-as-raster-files.md`, decisions 1 to 6, 8, 12, 13, 14 and 17. Slices 1 and 2 are built: read `src/ghsci/storage/grid_layers.py` first.

## Global Constraints

- Remove everything not strictly needed: no dead code, duplicate, shim or compatibility code. Existing projects are run again.
- A test that only protected grid result rows is deleted, with its helpers. A test of something the app still does keeps its assertions and gets new data.
- **Run only the tests that touch the changed files, in both editions where storage is involved.** No full suite: that runs once, before the PR.
- Results on sample points, custom areas and the region stay rows. Maps keep their own files until slice 4.
- The two migrations are not released: extend `0020_grid_layers.sql` (DuckDB) and `0027_grid_layers.sql` (Postgres) instead of adding new ones, then run `scripts/record_migration_checksums.py`.
- A missing, damaged or outdated result layer raises `GridLayerUnavailable`. It is never an empty result, a zero or a partial one.
- Every new test is seen failing for its own reason before the code that makes it pass.
- Test databases only (`GHSCI_TEST_POSTGRES_*`). Never `ghsci_local` or `ghsci_raster_gate`. No Earth Engine. Never touch `METHODOLOGY_DECISIONS.md`. Stage files by path; no push.

## Review Focus

1. **A published result's file is deleted.** The project asks for a run, and the ordinary run rebuilds that file. Test: Task 1, `test_a_lost_result_file_is_computed_again`.
2. **The grid changes and the indicators have not run.** Every reader says "not computed"; none shows the old values. Test: Task 2, `test_results_of_an_old_grid_are_not_shown`.
3. **A square with a null next to a square with no record.** They stay distinct through file, API, export and averages. Test: Task 1, `test_a_null_and_no_record_stay_distinct`.
4. **Two indicators with equal values share one file.** Pruning one keeps the file for the other. Test: Task 1, `test_pruning_keeps_a_file_another_result_names`.
5. **The disk fills, or the process dies, between file and record.** The set is not `succeeded`, and the next run completes. Test: Task 1, `test_a_failed_layer_write_leaves_no_succeeded_result`.

---

### Task 1: A grid result is a layer

**Files:** both migrations; `storage/grid_layers.py`; `storage/interfaces/indicator_result.py` and both editions' `indicator_result.py`; `storage/row_mapping.py`; `indicators/worker.py`, `_result_writer.py`, `idl.py`; `orchestration/orchestrator.py`, `orchestration/worker.py`; the freshness code slice 1 extended with the published files.

**Produces:**
- `IndicatorResultSetRow.grid_layer_digest: str | None` and `.grid_digest: str | None`. Both are set for a succeeded set of grid grain that stored its values, and both are `None` otherwise.
- `GridLayers.put_result(feature_ids: Sequence[FeatureId], values: np.ndarray) -> tuple[str, str]`: writes the file and returns `(grid_layer_digest, grid_digest)`.
- `GridLayers.result_values(result_set: IndicatorResultSetRow, *, include_nulls: bool = False) -> dict[FeatureId, float | None]`.
- `complete_result_set(..., grid_layer: tuple[str, str] | None = None)`.

**Decisions:**
- `put` and `put_result` share the placing and the writing; `values` and `result_values` share the reading. Two copies of either is a defect.
- The worker chooses by `spec.result_grain`: `grid_cell` goes to `put_result` and then `complete_result_set`, every other grain to rows. An intermediate that stores no values stays as it is, with neither column set.
- Writing a result row on a grid square raises.
- A grid result is numeric. A row's own note and `confidence` are not stored for the grid (owner's decision 1). Before deleting, check that no reader of a grid result uses them; if one does, stop and report.
- The duplicate guard takes a succeeded set only if its layer can be read. Otherwise it marks the set `failed`, with the reason, and computes again. The planner follows the same rule.
- The indicator phase records the files it published, as data preparation does since slice 1, and is current only while they exist. One mechanism for both phases.
- Pruning: a file goes when no input row and no result set names it. It runs where it runs now, after superseded results are pruned.
- The migrations add the two columns and delete every result set, result row and publication of the grid's indicators, together with what depends on them. Choose the smallest statement that leaves the rest consistent, and say which in the report.

- [ ] Write the failing tests: 1, 3, 4 and 5 of the Review Focus; a text, infinite or duplicate value on the grid refused; a row on a square refused; the migration in both editions.
- [ ] Run them and see each fail for its own reason.
- [ ] Implement. Delete what the change retires, such as the part of the columnar result write only the grid used.
- [ ] Run the result repository, worker, planner, freshness, resume, pruning and migration tests in both editions. Commit.

### Task 2: Readers

**Files:** `indicators/_input_resolver.py`, `_input_fingerprint.py`; `orchestration/rasters.py`, `lineage.py`; `api/routes/indicator_results.py`, `api/routes/indicators.py`, `api/analysis_state.py`, `api/indicator_service.py`, `api/maintenance_service.py`; `spatial/snapshots.py`; `reports/build.py`, `reports/phase.py`; the serving views and every SQL that joins `indicator_result`, in both editions.

**Decisions:**
- One function reads a result set's values whatever its grain, and every reader uses it. It belongs where both stores are already at hand, not in a new layer.
- The mean over a parent (`aggregate_by_parent`) runs for a grid child through the Python mean scenarios already use (`grouped_mean`), over the resolver's cached edges. The SQL stays for children that are rows. If no child that is a row uses it any more, delete it.
- Both means stay `math.fsum` over the values divided by their count, so results stay bit for bit.
- `indicator_results.parquet` keeps its columns, types and order within an indicator. The grid's rows come from the layers, one row group each, as `observations.parquet` does. A layer that cannot be read is left out and named in `missing_layers`.
- A published grid result without its layer: the API answers as for an indicator that has not run, the map says not available, the report phase says what is missing.
- The scenario comparison of grid results is computed in Python from two layers.
- Maintenance's integrity check counts a grid result as present when its layer can be read.

- [ ] Write the failing tests: 2 of the Review Focus; CSV, GeoJSON, value classes, statistics, snapshot and report read the layer; the same values through the API in both editions; a scenario result on the grid and its comparison.
- [ ] Run them and see each fail for its own reason.
- [ ] Implement. Search for every remaining reader of `indicator_result` rows that can be asked for a grid indicator.
- [ ] Run the resolver, rollup, raster, result API, layer API, snapshot, report, maintenance, scenario and edition move tests, and `tests/perf/test_indicator_pipeline.py` in both editions. Commit.

### Task 3: Documents

- [ ] Correct every sentence the change makes false in `docs/architecture`, the docstrings, the Unreleased line of the CHANGELOG and ADR 0028. Regenerate `openapi.json` and the TypeScript types if a description changed.
- [ ] Gates: `ruff check`, `ruff format` on the changed files, `mypy --strict src/ghsci src/ghsci_server`, `lint-imports`. Commit.

## Gate, run by the controller

On the copies of real Rome (Postgres) and Las Palmas (both editions), against the rows saved before slice 1:

1. Results on the grid, on points and on areas equal bit for bit, nulls included, except population-weighted averages: equal to a relative 1e-12.
2. `indicator_result` holds no row of the grid.
3. Time of the indicator phase in a forced, uninterrupted run, next to the 395 s measured after slice 1 for Rome. In 43 % of the samples taken then, the run was inserting result rows.
4. Size of the database and of the files, before and after.
5. One result file deleted: the ordinary run rebuilds it, byte for byte.

Data preparation stays current through this slice's upgrade, so this gate should not need Earth Engine. If it turns out to, ask the owner first.

Then one review of the whole slice, one round of fixes, and the plan for slice 4.
