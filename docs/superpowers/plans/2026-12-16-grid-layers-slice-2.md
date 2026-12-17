# Grid Layers, Slice 2 (population) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:test-driven-development. One implementer builds the whole slice in order and commits per task. There is no review per task: one review follows the last task.

**Goal:** The population of every grid square is stored once, as a raster file, like heat and greenness. No grid value is an observation row any more, in either edition, and every number stays the same.

**Architecture:** The grid loader hands its population over as a `GridLayerWrite` in the batch that writes the squares. Readers ask `grid_layers`. The population-weighted city average moves from SQL, where it joined population rows, to the Python function that scenarios and custom areas already use.

**Spec:** `docs/adr/0028-grid-values-are-stored-as-raster-files.md`, decisions 8, 9, 10 and 14. Slice 1 is built: read `src/ghsci/storage/grid_layers.py` first.

## Global Constraints

- Remove everything not strictly needed: no dead code, duplicate, shim or compatibility code. Existing projects are run again.
- A test that only protected population rows, the stamped attribute or the SQL average is deleted, with its helpers. A test of something the app still does keeps its assertions and gets new data.
- **Run only the tests that touch the changed files, in both editions where storage is involved.** No full suite: that runs once, before the PR.
- Results on the grid stay rows until slice 3. Maps keep their own files until slice 4.
- The two migrations are not released: extend `0020_grid_layers.sql` (DuckDB) and `0027_grid_layers.sql` (Postgres) instead of adding new ones, then run `scripts/record_migration_checksums.py`.
- A missing or outdated population layer raises `GridLayerUnavailable`. It is never an empty result or a zero.
- Test databases only (`GHSCI_TEST_POSTGRES_*`). Never `ghsci_local` or `ghsci_raster_gate`. No Earth Engine. Never touch `METHODOLOGY_DECISIONS.md`. Stage files by path; no push.

## Review Focus

1. **The population filter is on.** Dropped squares leave no value, and the kept ones keep theirs. Test: Task 1, `test_a_filtered_grid_holds_only_the_kept_squares`.
2. **The same grid with another population raster.** The squares stay, the layer changes, and every weighted average is computed again. Test: Task 1, `test_new_population_on_the_same_grid_moves_what_it_weights`.
3. **A square with a value and no population.** The average raises, as now. Test: Task 2, `test_a_valued_square_without_population_raises`.
4. **A null value under "count in the weight".** It counts below the line and not above. Test: Task 2, `test_a_null_counts_in_the_weight_only_when_asked`.
5. **The grid step is reused and sample points are not.** They still get the population. Test: Task 1, `test_a_reused_grid_gives_its_population`.

---

### Task 1: The grid loader writes a layer

**Files:** `src/ghsci/loaders/columnar.py`, `filters.py`, `runner.py`; `loaders/builtins/raster_grid.py`, `_raster_grid_core.py`, `_raster_grid_emit.py`, `_raster_grid_canonical.py`, `_raster_grid_strategies.py`, `_upstreams.py`, `sample_point.py`, `custom_areas.py`; `storage/curated_batch.py`, `storage/grid_layers.py`, the columnar apply of both editions; both migrations; `testing/synthetic.py`.

**Produces:**
- `ColumnarCuratedBatch.grid_layers: list[GridLayerWrite]`, as `CuratedWriteBatch` has.
- `is_grid_layer(type_slug: str | None) -> bool`: true of `grid_cell`, for every key. Where that leaves a plain comparison, inline it and delete the function.
- `LoaderRunResult.applied["grid_layers"]: dict[str, dict[FeatureId, float | None]]`, read only when asked for, the same for a step that ran and one that was reused.
- `population_by_cell(grid_result)` keeps its signature and reads the above.

**Decisions:**
- In one transaction: squares, then `record_grid`, then the layers. The layers carry the ids the squares were stored under, not the provisional ones.
- One provenance note for the layer: band, nodata policy, grid mode and whatever is equal for all squares. The counts of valid, empty and outside pixels go (owner's decision 1).
- `stamp_value_attr` and the stamped value go. The threshold filter reads the value from the batch's layer when its key is one, and filters the layer with the squares.
- Writing any observation on a grid square raises, in both batch forms.
- Building `GridLayerWrite` in greenness, heat and the grid uses one helper if two of them are alike; slice 1 left two copies.
- The migrations delete every observation on the grid and remove `population_total` from the squares' attributes. A project prepared before then reads out of date, as slice 1 made it.

- [ ] Write the failing tests: the three named above for this task; `test_no_observation_on_the_grid_is_accepted` (both batch forms); the population round trip with nulls for metric, raster-pixel and canonical grids; the migration test extended to population rows and attributes.
- [ ] Run them and see each fail for its own reason.
- [ ] Implement. Delete what the change retires.
- [ ] Run the loader, runner, curated batch, migration and grid layer tests in both editions. Commit.

### Task 2: Readers, and one weighted average

**Files:** `indicators/_input_resolver.py`, `_reuse_key.py`, `planner.py`, `_weights.py`, `builtins/_kernels.py`, `builtins/custom_areas.py`; `storage/interfaces/indicator_result.py` and both editions' `indicator_result.py`; `orchestration/rasters.py`; `api/layers_service.py`, `api/routes/layers.py`, `api/routes/indicator_results.py`; `spatial/snapshots.py`, `spatial/pmtiles.py`; both editions' `feature.py` and `tile.py`; `src/ghsci_server/migrate.py`.

**Produces:**

```python
def grouped_population_weighted_mean(
    members: Mapping[FeatureId, Sequence[FeatureId]],
    values: Mapping[FeatureId, float | None],
    weights: Mapping[FeatureId, float | None],
    multipliers: Mapping[FeatureId, float | None] | None,
    *,
    multiplier_attribute_key: str = ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
    keep_null_weights: bool = False,
) -> dict[FeatureId, float]
```

**Decisions:**
- It is the only weighted average: baseline, scenarios and custom areas. Both sums are `math.fsum`, so the result depends on the values alone, as `aggregate_by_parent` does. This replaces the order by feature id in decision 10.
- A child of `members` that `values` does not name does not take part. One named with `None` is a null.
- `aggregate_weighted_by_parent` goes from the interface and both editions, with its tests. `aggregate_by_parent` stays.
- The resolver caches the containment edges, the population and the fractions for the run, so 30 averages read them once.
- The population's digest, in fingerprints, reuse keys and raster keys, is `grid_layers.digest("population_total")`.
- No SQL joins a grid observation any more. `include_observation` and `include_observations` go from both editions if the grid was their only user; the GeoJSON route, the GeoParquet export and the snapshot add `population_total` from the layer in shared code, with the same column name and type.
- Population without a layer: the map says not available, the legend's people are `None`, and an export leaves it out and names it, as slice 1 does for heat.

- [ ] Write the failing tests: the two named above for this task; baseline, scenario and custom area averages equal for the same input; an average that does not depend on the order of the squares; GeoJSON, GeoParquet, value classes, choropleth statistics and the population raster read from the layer; a scenario that overrides population.
- [ ] Run them and see each fail for its own reason.
- [ ] Implement. Search for every remaining use of `population_total`, and for every reader of observations that can be asked for `grid_cell`.
- [ ] Time one real-sized average: 172,000 squares, one region, as rows in each edition. Report it next to the SQL's time.
- [ ] Run the resolver, reuse key, planner, kernel, custom area, scenario, raster, layer route, snapshot, report build and edition move tests, and `tests/perf/test_indicator_pipeline.py` in both editions. Commit.

### Task 3: Documents

- [ ] Correct every sentence the change makes false in `docs/architecture/05_DATA_PIPELINE.md`, `06_CANONICAL_DATA_MODEL.md`, the raster grid spec and docstrings. ADR 0028 decision 10: `math.fsum` in place of the feature id order.
- [ ] Gates: `ruff check`, `ruff format` on the changed files, `mypy --strict src/ghsci src/ghsci_server`, `lint-imports`. Commit.

## Gate, run by the controller

On the copies of real Rome (Postgres) and Las Palmas (both editions), against the rows saved before slice 1:

1. Population of every square equal bit for bit, nulls included; heat and greenness as before.
2. Results on the grid, on points and on areas equal bit for bit, except population-weighted averages: equal to a relative 1e-12.
3. `observation` holds no row of the grid, and no square's attributes hold its population.
4. Time of the grid step and of the indicators, next to slice 1's.

A run of data preparation asks Earth Engine for the heat inputs: ask the owner first.

Then one review of the whole slice, one round of fixes, and the plan for slice 3.
