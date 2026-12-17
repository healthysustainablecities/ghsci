# Grid Layers, Slice 1 (urban heat and greenness) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The 18 urban heat and greenness values of every grid square are stored as one raster file per key instead of one database row per square, in both editions, with the same numbers on real Rome.

**Architecture:** A pure module writes and reads the two-band file. One shared class, `GridLayers`, is the only code that stores or reads a grid layer; each edition supplies a small SQL repository for two new tables (`curated.grid`, `curated.grid_input`). Loaders put `GridLayerWrite`s in their batch, the batch is applied in the existing transaction, and the loader manifest records each layer's digest.

**Tech Stack:** Python 3.12, numpy, rasterio/GDAL, pyarrow, DuckDB 1.5.2+, Postgres with psycopg 3.

**Spec:** `docs/adr/0028-grid-values-are-stored-as-raster-files.md`, decisions 1 to 9 and 13 for inputs. Slices 2 to 5 (population, results and averages, map, the rest) get their own plans after this slice's gate on Rome.

## Global Constraints

**From the owner:**
- Remove everything not strictly needed: no dead code, duplication or shims. Existing projects are run again; no compatibility code.
- If any value differs from today's rows on Rome, stop. Do not adjust the comparison.
- Earth Engine runs only on the owner's word. Never print or log credentials or `.env` values.
- Never connect this branch's code to the database `ghsci_local`.
- Stage specific files, never `git add -A`; never bare `git stash`; never stage `docs/architecture/METHODOLOGY_DECISIONS.md`. Do not push.

**From the spec:**
- File: tiled GeoTIFF in the grid's CRS, 256 px blocks, DEFLATE, `PREDICTOR=3`, no overviews, two float64 bands. Band 1 is the value, NaN where there is none. Band 2 is the state: 0 no record, 1 `ok`, 2 `null`, 3 `low_coverage`, 4 `imputed`, 5 `interpolated`, 6 `suspect`. This slice writes only 0, 1 and 2.
- Path: `{data_dir}/artifacts/{project_id}/grid/{digest}.tif`. The digest is a SHA-256 of the format version, the grid digest and both arrays, never of the file's bytes.
- The file is written first (`durable_replace`), then the row, in the step's own transaction.
- Values travel with feature ids. Nothing relies on the order of the grid's squares.
- A missing or outdated layer is never an empty or partial result.

**Repository:**
- Python through the worktree's `.venv`. Gates: `ruff check`, `ruff format --check` (line length 88), `mypy --strict src/ghsci src/ghsci_server`, `lint-imports`.
- Postgres tests need `GHSCI_TEST_POSTGRES_DSN` (a test database, never `ghsci_local`). A skipped Postgres leg is not a pass.
- Migrations: DuckDB `src/ghsci/migrations/v1/project/0020_grid_layers.sql`; Postgres `src/ghsci_server/storage_postgres/migrations/0027_grid_layers.sql`, appended to `_MIGRATIONS` in `storage_postgres/_connection.py`. Run `scripts/record_migration_checksums.py` after. Never edit an earlier migration.

**What stays rows in this slice:** `population_total` on the grid, every value not on the grid, and all results. One function, `is_grid_layer`, holds that exception, and slice 2 deletes it.

## Review Focus

1. **A setting changed and changed back (A, B, A).** Expected: A's layers are shown again, never B's. Test: Task 3, `test_a_return_to_an_earlier_setting_does_not_keep_the_other_layers`.
2. **A grid reused from the store lists its squares in another order than a fresh one.** Expected: every value stays on its own square. Test: Task 2, `test_values_land_by_id_whatever_the_order`.
3. **The grid changes while heat fails or is switched off.** Expected: the old heat layers cannot be read. Test: Task 2, `test_a_changed_grid_drops_its_layers`.
4. **A project created before this change.** Expected: its next run makes the layers; it never reports heat as done with nothing stored. Test: Task 2, `test_the_migration_clears_grid_rows_and_manifests`.
5. **A key that lives on several kinds of place (`ndvi_mean`, `green_share`).** Expected: a run that finds no clear pixel removes it from squares, parks, areas and the region alike. Test: Task 4, `test_no_clear_pixel_leaves_no_greenness_anywhere`.

---

### Task 1: The file

**Files:**
- Create: `src/ghsci/spatial/grid_file.py`
- Test: `tests/unit/test_grid_file.py`

**Interfaces:**
- Consumes: `Lattice` (`ghsci.spatial.lattice`), `durable_replace` (`ghsci.spatial._publish`).
- Produces:
  - `GRID_FORMAT_VERSION = 1`; `STATE_OF: dict[QualityFlag, int]` with the codes above.
  - `@dataclass(frozen=True) class GridWindow: lattice: Lattice; row0: int; col0: int; shape: tuple[int, int]`
  - `layer_digest(grid_digest: str, value: np.ndarray, state: np.ndarray) -> str` (64 hex characters)
  - `write_grid_file(path: Path, window: GridWindow, value: np.ndarray, state: np.ndarray) -> None`
  - `read_grid_file(path: Path) -> tuple[np.ndarray, np.ndarray]` (value as float64, state as uint8)

- [ ] **Step 1: Bring in the bulk-write fix this slice depends on**

```bash
git merge --no-ff fix/postgres-copy-writes -m "merge: bulk writes with COPY (ADR 0028 depends on it)"
```

Expected: no conflict, and `git merge-base --is-ancestor 95f2231d7 HEAD` succeeds.

- [ ] **Step 2: Write the failing tests**

```python
WINDOW = GridWindow(
    Lattice("EPSG:3035", (100.0, 0.0, 4_500_000.0, 0.0, -100.0, 2_100_000.0)),
    row0=-31179, col0=7, shape=(300, 270),
)

def test_values_and_states_come_back_bit_for_bit(tmp_path):
    # seeded normals * 1e6, plus 0.1 + 0.2, -0.0, 5e-324 and 1.7e308;
    # a third of the squares state 2, a third state 0, all of those NaN
    write_grid_file(path, WINDOW, value, state)
    v, s = read_grid_file(path)
    assert v.tobytes() == value.tobytes()
    assert s.tolist() == state.tolist()

def test_the_file_is_what_the_design_says(tmp_path):
    # open with rasterio
    assert (src.count, set(src.dtypes), src.block_shapes[0]) == (2, {"float64"}, (256, 256))
    assert src.compression.name == "deflate" and src.overviews(1) == []
    assert src.tags(ns="IMAGE_STRUCTURE")["PREDICTOR"] == "3"
    assert src.transform * (0, 0) == (4_500_000.0 + 7 * 100, 2_100_000.0 + 31179 * 100)

def test_the_digest_names_the_content():
    assert layer_digest("g", v, s) == layer_digest("g", v.copy(), s.copy())
    assert len({layer_digest("g", v, s), layer_digest("h", v, s),
                layer_digest("g", v2, s), layer_digest("g", v, s2)}) == 4

def test_a_failed_write_leaves_nothing(tmp_path, monkeypatch):
    # durable_replace raises OSError
    assert list(tmp_path.iterdir()) == []

def test_the_state_codes_are_fixed():
    assert STATE_OF == {"ok": 1, "null": 2, "low_coverage": 3,
                        "imputed": 4, "interpolated": 5, "suspect": 6}
```

- [ ] **Step 3: Run to see them fail**

Run: `.venv/bin/pytest tests/unit/test_grid_file.py -q`
Expected: collection error, `No module named 'ghsci.spatial.grid_file'`.

- [ ] **Step 4: Implement the module**

Stage as `.{uuid4().hex}-{name}.tmp` beside the target and remove the stage on failure, as `orchestration/rasters._write` does. The digest reads the arrays as little-endian C order; every NaN is written as `np.nan` first, so a NaN's bits cannot change the name.

- [ ] **Step 5: Run the tests and the gates**

Run: `.venv/bin/pytest tests/unit/test_grid_file.py -q && .venv/bin/ruff check src tests && .venv/bin/mypy --strict src/ghsci src/ghsci_server && .venv/bin/lint-imports`
Expected: 5 passed; every gate clean.

- [ ] **Step 6: Commit**

```bash
git add src/ghsci/spatial/grid_file.py tests/unit/test_grid_file.py
git commit -m "feat(grid): the two-band raster file of one grid layer"
```

---

### Task 2: The tables and the store

**Files:**
- Create: `src/ghsci/storage/grid_layers.py`, `src/ghsci/storage/duckdb/grid_records.py`, `src/ghsci_server/storage_postgres/grid_records.py`, the two migrations, `tests/_support/grid.py`
- Modify: `src/ghsci/storage/interfaces/backend.py`, `src/ghsci/storage/duckdb/backend.py`, `src/ghsci_server/storage_postgres/{backend,project_backend,_connection}.py`, `src/ghsci/storage/errors.py`, `src/ghsci/spatial/lattice.py`, `src/ghsci/orchestration/rasters.py`
- Test: `tests/contract/test_grid_layers_contract.py`; adapt `tests/contract/test_grid_lattice_contract.py`, `tests/integration/test_raster_publication.py`

**Interfaces:**
- Consumes: Task 1.
- Produces, in `ghsci.storage.grid_layers`:

```python
def is_grid_layer(type_slug: str | None, attribute_key: str) -> bool
    # grid_cell, and not population_total until slice 2

@dataclass(frozen=True)
class GridLayerWrite:
    attribute_key: str
    unit: str | None
    lineage_json: dict[str, Any]
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    feature_ids: Sequence[FeatureId]
    values: np.ndarray  # float64; NaN is a null

class GridRow(NamedTuple): lattice: Lattice; grid_digest: str
class GridInputRow(NamedTuple):
    attribute_key: str; digest: str; grid_digest: str; unit: str | None
    lineage_json: dict[str, Any]; source_id: DataSourceId; ingestion_run_id: IngestionRunId

class GridRecords(Protocol):  # one per edition: SQL only
    def grid(self) -> GridRow | None: ...
    def put_grid(self, row: GridRow | None) -> None: ...
    def inputs(self) -> list[GridInputRow]: ...
    def put_input(self, row: GridInputRow) -> None: ...
    def delete_inputs(self, keys: Collection[str] | None = None) -> None: ...  # None: all

class GridLayers:  # ProjectBackend.grid_layers
    def __init__(self, records: GridRecords, feature: FeatureRepository, directory: Path | None)
    def lattice(self) -> Lattice | None
    def record_grid(self, lattice: Lattice | None) -> None
    def put(self, write: GridLayerWrite) -> None
    def retire(self, keys: Collection[str]) -> None
    def input(self, key: str) -> GridInputRow | None    # whatever its state
    def digest(self, key: str) -> str | None            # None unless current and its file is there
    def keys(self) -> list[str]                         # those with a digest, sorted
    def values(self, key: str, *, include_nulls: bool = False) -> dict[FeatureId, float | None]
```

  - `GridLayerUnavailable` in `ghsci.storage.errors`.
  - `tests/_support/grid.py`: `write_grid(backend, cells: Mapping[str, tuple[int, int]]) -> dict[str, FeatureId]` (name to row and column, with a lattice) and `write_layer(backend, key, values: Mapping[FeatureId, float | None]) -> None`.

**Rules the signatures do not say:**
- `record_grid` runs in `apply_curated_write_batch` of both editions, after the write and inside its transaction, when the batch holds `grid_cell` features. It takes the lattice from `batch.details_json["lattice"]`; `None` stores no grid.
- The grid digest covers the lattice and every current square's id, row and column, sorted by id. If it moved, `record_grid` deletes every `grid_input` row. If not, it changes nothing.
- The index (ids sorted, rows, columns, window) is built from the current squares and kept on the instance per grid digest.
- `put` raises `ValueError` for an id that is not on the grid, a repeated id, a length mismatch or an infinite value. A square given no value has state 0. An unchanged layer (same digest, unit, lineage and source) leaves its row untouched.
- `values` raises `GridLayerUnavailable` when `digest(key)` is `None`. If the file disappears between the two, it reads the row once more before raising.
- `grid_lattice()` is deleted. `orchestration/rasters.py` calls `project_backend.grid_layers.lattice()`. `spatial/lattice.py` keeps `Lattice` and `cell_square`, and no longer imports the backend.

**Migrations (both editions):**
- `curated.grid`: `crs TEXT`, `transform_json`, `grid_digest TEXT`, one row per project.
- `curated.grid_input`: the columns of `GridInputRow` plus `updated_at`, primary key `attribute_key` (Postgres: `project_id, attribute_key`).
- Delete `grid_cell` observations other than `population_total`, with their lineage, and every row of `catalog.loader_output_manifest`. Without the second, a step would still be judged current.
- Postgres also: `project_id` referencing `projects`, row-level security with the `tenant` policy of 0011, grants as 0019 gave its tables and 0024 gives `ghsci_maintenance`. Re-create `delete_project_data` and `purge_project_data` (bodies in 0026) with the two tables, and add both to `_PROJECT_TABLES_CHILD_FIRST`.

- [ ] **Step 1: Write the failing contract tests** (each runs on both editions)

```python
def test_a_layer_reads_back_with_and_without_nulls(backend):
    # squares a, b, c, d; d given no value at all
    assert layers.values("lst_c") == {a: 31.5, c: 0.1 + 0.2}
    assert layers.values("lst_c", include_nulls=True) == {a: 31.5, b: None, c: 0.1 + 0.2}

def test_values_land_by_id_whatever_the_order(backend):
    # the same ids and values, reversed
    assert (layers.values("k"), layers.digest("k")) == before

def test_an_identical_write_changes_nothing(backend):
    assert layers.input("k").ingestion_run_id == first_run
    assert len(list(directory.glob("*.tif"))) == 1

def test_a_changed_grid_drops_its_layers(backend):
    # re-apply the grid with one square more
    assert layers.input("lst_c") is None and layers.digest("lst_c") is None
    with pytest.raises(GridLayerUnavailable): layers.values("lst_c")

def test_the_same_grid_again_keeps_its_layers(backend): ...          # digest unchanged

def test_a_missing_file_is_not_a_layer(backend):
    assert layers.digest("lst_c") is None and layers.keys() == []
    with pytest.raises(GridLayerUnavailable): layers.values("lst_c")

@pytest.mark.parametrize("bad", ["unknown id", "repeated id", "length", "infinity"])
def test_a_bad_layer_is_refused_and_leaves_nothing(backend, bad): ... # ValueError, no row, no file

def test_a_rollback_keeps_the_previous_layer(backend):
    # put new values in unit_of_work(), then raise
    assert layers.values("k") == old

def test_two_projects_do_not_see_each_other(backend): ...            # same key, two values

def test_the_migration_clears_grid_rows_and_manifests(...):
    # at the previous migration: lst_c and population_total on squares, green_share
    # on the region, one manifest; then migrate
    assert kept == {("population_total", "grid_cell"), ("green_share", "region")}
    assert manifests == 0
```

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/pytest tests/contract/test_grid_layers_contract.py -q`
Expected: collection error, `No module named 'ghsci.storage.grid_layers'`.

- [ ] **Step 3: Write the migrations, the two repositories and `GridLayers`; wire both backends**

`directory` is `{data_dir}/artifacts/{project_id}/grid`, from `ProjectLifecycle.artifacts_dir`. It is `None` for a handle built without a deployment, and then `put` raises.

- [ ] **Step 4: Run the tests, with the suites that watch new tables**

Run: `.venv/bin/pytest tests/contract/test_grid_layers_contract.py tests/contract/test_grid_lattice_contract.py tests/integration/test_raster_publication.py -q && .venv/bin/pytest tests -q -k "migration or row_level or rls or purge or delete_project or lifecycle"`
Expected: all pass, with no Postgres skip.

- [ ] **Step 5: Run the gates of Task 1, step 5, then commit the files listed above**

```bash
git commit -m "feat(grid): a store of grid layers, and the grid's lattice, in both editions"
```

---

### Task 3: A loader step writes layers, and is reused only with them

**Files:**
- Modify: `src/ghsci/loaders/types.py`, `src/ghsci/storage/curated_batch.py`, `src/ghsci/loaders/runner.py`
- Test: `tests/contract/test_grid_layer_batches_contract.py`, `tests/unit/test_loader_runner_rehydrate.py`

**Interfaces:**
- Consumes: Task 2.
- Produces: `CuratedWriteBatch.grid_layers: list[GridLayerWrite] = []`; manifest digests under `grid_layer:{attribute_key}`.

**Rules:**
- `apply_row_batch` handles layers after the observations. A `retired_observation_scopes` pair for which `is_grid_layer` is true goes to `grid_layers.retire`; every other pair goes to the observation repository, as today.
- `apply_row_batch` raises `ValueError` for an observation on a grid square whose key is a grid layer.
- `_write_output_manifest` records each written key's digest, and `""` for each retired layer key. `_manifest_matches` compares with `grid_layers.digest(key) or ""`, so a missing file is a mismatch. A layer key gets no `observation:` digest.

- [ ] **Step 1: Write the failing tests**

```python
def test_layers_and_rows_land_together_or_not_at_all(backend):
    # one layer plus the season's two rows; the manifest step raises inside the unit of work
    assert backend.grid_layers.input("lst_c") is None and season_rows == []

def test_a_grid_value_cannot_be_a_row(backend):
    with pytest.raises(ValueError, match="lst_c"): backend.apply_curated_write_batch(batch)

def test_population_is_still_a_row(backend): ...       # accepted until slice 2

def test_retiring_a_key_on_the_grid_leaves_the_others(backend):
    # green_share on squares and on the region; retire only ("grid_cell", "green_share")
    assert backend.grid_layers.input("green_share") is None
    assert region_values == {region: 0.4}

def test_a_return_to_an_earlier_setting_does_not_keep_the_other_layers(runner):
    # a stub loader writes lst_c = its parameter and one constant region row; run 1, 2, 1
    assert set(backend.grid_layers.values("lst_c").values()) == {1.0}

def test_a_key_written_by_another_setting_is_retired_on_return(runner): ...  # A writes x, B writes y

def test_a_deleted_file_is_made_again(runner):
    # delete the file, run the same settings
    assert derive_calls == 2 and backend.grid_layers.digest("lst_c") is not None

def test_an_unchanged_step_is_still_reused(runner):
    assert derive_calls == 1
```

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/pytest tests/contract/test_grid_layer_batches_contract.py -q`
Expected: failures on the unknown field `grid_layers`.

- [ ] **Step 3: Implement the three changes**

In the third test the retired scope names the grid only. Today's code retires by key on every kind of place, so the observation repository must not be called for it.

- [ ] **Step 4: Run**

Run: `.venv/bin/pytest tests/contract/test_grid_layer_batches_contract.py tests/contract/test_row_batch_dependents_contract.py tests/unit/test_loader_runner_rehydrate.py tests/unit/test_loader_runner.py -q`
Expected: all pass, with no Postgres skip. Then the gates.

- [ ] **Step 5: Commit**

```bash
git commit -m "feat(loaders): a step writes grid layers and is reused only while they stand"
```

---

### Task 4: Urban heat and greenness move over

Loaders and readers change together: with one side alone the indicators read nothing.

**Files:**
- Modify: `src/ghsci/loaders/builtins/{urban_heat,greenness}.py`, `src/ghsci/orchestration/resolver/apply_provisioning.py`, `src/ghsci/indicators/{_input_resolver,_reuse_key,planner}.py`
- Test: `tests/contract/test_{urban_heat,greenness}_loader_contract.py`, `tests/contract/test_{urban_heat,green_space}_indicators_contract.py`, `tests/unit/test_{urban_heat,green_space}_indicators.py`, `tests/unit/test_greenness_loader.py`, `tests/integration/test_urban_heat_reapply.py`, `tests/integration/test_reuse_key_worker.py`

**Interfaces:**
- Consumes: Tasks 2 and 3, and the helpers in `tests/_support/grid.py`.
- Produces: nothing new for later tasks.

**Rules:**
- **Heat:** `_batch` writes one `GridLayerWrite` per column that has any finite value, with lineage `{"hot_season": season}`. The two season dates stay rows on the region.
- **Greenness:** `ndvi_mean` (unit `NDVI`) and `green_share` (unit `fraction`) on squares become layers, with lineage `{"year": year, "composite": key[:16]}`. Parks, areas and the region stay rows.
- **A change of heat method:** `_retire_heat_of_other_method` reads the method from the run of the first `grid_layers.input(key)` found, and retires the cell keys there and the season keys as rows. Delete `RETIRED_HEAT_KEYS`: the migration removed those rows.
- **Resolver:** for `is_grid_layer(...)`, `_resolve_observation` returns `grid_layers.values(...)`, cached as now. An optional input without a digest is `{}`. A scenario raises `GridLayerUnavailable` (decision 17 comes in slice 5). A grouped input raises too: no indicator declares one.
- **Reuse key:** the term is `{"grid_layer": digest}`. Without a digest it is `{"grid_layer": "absent"}` for an optional input and `_Unsupported("grid_layer_unavailable")` for a required one.
- **Planner:** the prior-state probe is `grid_layers.digest(key) is not None`.

- [ ] **Step 1: Change the tests of both loaders to expect layers, and add these**

```python
def test_no_heat_value_is_a_row(...):
    assert {o.attribute_key for o in batch.observations} == {"hot_season_start", "hot_season_end"}
    assert sorted(w.attribute_key for w in batch.grid_layers) == sorted(details["keys_written"])

def test_no_clear_pixel_leaves_no_greenness_anywhere(backend):
    # a good year, then one with no clear pixel
    assert backend.grid_layers.keys() == []
    assert greenness_rows_on(("open_space", "region", "custom_area")) == []

def test_a_method_change_leaves_no_layer_of_the_old_one(backends): ...   # in test_urban_heat_reapply

def test_an_indicator_whose_layer_is_gone_fails_with_its_reason(...):
    # delete lst_c's file, compute the indicator that reads it
    with pytest.raises(GridLayerUnavailable, match="lst_c"): ...

def test_equal_values_from_a_new_run_keep_the_indicator(...): ...        # reuse key unchanged
def test_a_changed_value_moves_the_reuse_key(...): ...
```

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/pytest tests -q -k "heat or green or reuse_key"`
Expected: the new and changed tests fail, because the batches still hold one observation per square.

- [ ] **Step 3: Move both loaders, then the readers**

- [ ] **Step 4: Run the whole Python suite**

Run: `.venv/bin/pytest tests/unit tests/contract tests/integration -q`
Expected: all pass, with no Postgres skip. A test that wrote a grid value as a row now uses `write_layer`; no test is deleted unless the rule it checks is gone.

- [ ] **Step 5: Check nothing is left, run the gates, commit**

Run: `grep -rn "RETIRED_HEAT_KEYS\|grid_lattice(" src tests`
Expected: no output.

```bash
git commit -m "feat(grid): urban heat and greenness are stored as grid layers"
```

---

### Task 5: The export and the clean-up of old files

**Files:**
- Modify: `src/ghsci/spatial/snapshots.py`, `src/ghsci/storage/grid_layers.py`, `src/ghsci/orchestration/orchestrator.py`, `src/ghsci/api/maintenance_service.py`
- Test: `tests/contract/test_grid_layers_contract.py`, the existing snapshot tests, `tests/unit/test_maintenance_service.py`

**Interfaces:**
- Produces: `GridLayers.prune() -> int`, the number of files removed; `GridLayers.table(key: str) -> pa.Table` in the columns and types of `observations.parquet`.

**Rules:**
- `observations.parquet` keeps its columns, types and content: the rows as today, then one row group per layer key. `value_type` is `numeric`, `quality_flag` is `ok` or `null`, a square with state 0 has no row. Layers are written one at a time, never all in memory.
- `prune` removes each `*.tif` no `grid_input` row names, and each leftover `.*.tmp`. It reads the rows first; if that fails, it removes nothing.
- It runs where `prune_rasters` runs: after `_prune_superseded_results` at the end of a run, and in maintenance with the project admitted as idle. Both are best-effort and log a failure.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_export_holds_layers_as_rows_did(backend):
    # squares a = 1.5, b = null; the region's green_share
    assert rows("ndvi_mean") == {(a, "numeric", 1.5, "NDVI", "ok"), (b, "numeric", None, "NDVI", "null")}
    assert schema == pq.read_schema(export_without_layers)

def test_prune_keeps_the_files_in_use(backend):
    # replace lst_c, leave an orphan and a temporary file
    assert layers.prune() == 3
    assert layers.values("lst_c") == new

def test_prune_removes_nothing_when_the_rows_cannot_be_read(backend, monkeypatch): ...
def test_a_run_and_maintenance_prune(...): ...
```

- [ ] **Step 2: Run to see them fail.** Run: `.venv/bin/pytest tests -q -k "export_holds_layers or prune"`. Expected: the new tests fail.

- [ ] **Step 3: Implement, then run** `.venv/bin/pytest tests -q -k "snapshot or grid_layer or maintenance or orchestrator"`. Expected: all pass. Then the gates.

- [ ] **Step 4: Commit**

```bash
git commit -m "feat(grid): exports hold the layers; files nothing names are removed"
```

---

### Task 6: Killed writers, and the gate on real Rome

This task reports; its scripts stay in the scratchpad. Only the kill test is repository work.

**Files:**
- Create: `tests/integration/test_grid_layer_kill.py`
- Modify: `docs/adr/0028-grid-values-are-stored-as-raster-files.md` ("What was measured", "Not proven yet", Status)

- [ ] **Step 1: The kill test**

A child process applies a batch that replaces `lst_c` and is killed with SIGKILL at three points: before the rename, after it and before the row, after the row and before the commit. After each, on both editions:

```python
assert reopened.grid_layers.values("lst_c") == old
apply_again(); assert reopened.grid_layers.values("lst_c") == new
assert reopened.grid_layers.prune() == pruned  # parameter: 2, 1, 1
```

`pruned` is 2 for the first point (the old file and the stage) and 1 for the other two (the old file: the second apply reuses the new one).

Run: `.venv/bin/pytest tests/integration/test_grid_layer_kill.py -q`. Expected: 6 passed. Commit it.

- [ ] **Step 2: Keep the baseline**

The database `ghsci_raster_gate` holds a complete Rome and Las Palmas made by the row-based code, and step 3 overwrites it. First export from it, read-only, to Parquet in the scratchpad:
- every current grid observation: project, row, column, key, value as float64, unit, flag;
- every published result: project, indicator, the place's `source_record_ref` (row and column for squares), value, flag and status.

Check the counts before going on: 3,267,544 observations and 5,651,244 grid results for Rome. Do not copy the database: it is 6 GB and the disk has 17 GB free. Las Palmas on DuckDB has its own project file; copy that file.

- [ ] **Step 3: Run Rome in place with this branch**

Use the gate's server scripts (`scratchpad/gate/scripts/server.sh`, `start.py`, `watch.sh`). The folder and database stay where they are, because composites are recorded by path. If the log shows that the heat or greenness composites would be fetched again from Earth Engine, stop and ask the owner.

- [ ] **Step 4: Compare and record each number**

| Check | Passes if |
|---|---|
| The 18 keys on 171,976 squares, matched by row and column | all 3,095,568 values equal bit for bit, flags equal |
| Every published result, grid, region and area | equal bit for bit on the grid; within a relative 1e-12 elsewhere |
| `grid_cell` observations left | only `population_total` |
| Size of the 18 files | at most 12 MB |
| Writing the 16 heat layers | at most 10 s |
| Heat step's peak memory | at most 2 GB |
| Heat method changed and changed back | the layers' digests are the first run's (needs the other method's imagery: ask the owner before any Earth Engine call; the offline test of Task 4 covers it otherwise) |
| One layer file deleted, data preparation forced | the step runs and the digest is back |

Report the heat step's and the whole run's time beside the baseline's 397 s and 503 s, with the machine's load. Neither is a pass condition.

- [ ] **Step 5: Las Palmas on both editions**

The same comparison with its own baseline: 18 keys on 15,919 squares.

- [ ] **Step 6: Write the numbers into ADR 0028, commit, and report to the owner**

If a value differs, stop here and report it. If all pass, the plan for slice 2 (population) comes next.

---

## Known gaps until later slices

This branch is not shippable between slices. After this one:
- a deleted file is rebuilt only when data preparation runs; making its phase out of date is slice 3;
- a copy from DuckDB to Postgres does not carry the layers (slice 5);
- maintenance's integrity audit does not check layers (slice 5);
- a population grid configured to write another key than `population_total` still writes rows, which the readers no longer look for (slice 2).
