# Grid Layers, Slices 4 and 5 (map, exports, checks, move, backup) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:test-driven-development. One implementer builds everything in order and commits per task. There is no review per task: one review follows the last task.

**Goal:** The map draws the stored grid files themselves, with no second copy. Maintenance, the move between editions and the server's backup treat those files as the project's data.

**Architecture:** Publication writes a small immutable record per map layer instead of a float32 copy. The tile route reads the record and the files it names, and no database. The rest of the work makes each existing upkeep path count, check, move or save the `grid/` folder.

**Spec:** `docs/adr/0028-grid-values-are-stored-as-raster-files.md`, decisions 11 to 16, and ADR 0027 for what the map promises. The owner joined the ADR's slices 4 and 5 on 2026-12-16. Slices 1 to 3 are built: read `src/ghsci/storage/grid_layers.py` first.

## Global Constraints

- Remove everything not strictly needed: no dead code, duplicate, shim or compatibility code. Existing projects are run again.
- A test that only protected the float32 copies or a removed path is deleted, with its helpers. A test of something the app still does keeps its assertions and gets new data.
- **Run only the tests that touch the changed files, in both editions where storage is involved.** No full suite: that runs once, before the PR.
- URLs, TileJSON fields and the tile encoding do not change, so the frontend needs no change. If it does, stop and report.
- The tile route opens no database: the map draws while a run holds it.
- Every new test is seen failing for its own reason before the code that makes it pass.
- Test databases only (`GHSCI_TEST_POSTGRES_*`). Never `ghsci_local` or `ghsci_raster_gate`. No Earth Engine. Never touch `METHODOLOGY_DECISIONS.md`. Stage files by path; no push.

## Review Focus

1. **A file is pruned while the map still shows it.** A grid file named by a current map record stays, even when no result set names it any more. Test: Task 1, `test_a_file_a_map_record_names_is_not_pruned`.
2. **A square with a value and no population, under a weighted block.** It weighs 0, as now, and does not blank its block. Test: Task 1, `test_a_square_without_people_weighs_nothing`.
3. **A damaged value file.** Its tiles are 404 and the other layers draw. Test: Task 1, `test_a_damaged_file_takes_one_layer_off_the_map`.
4. **A desktop project last opened by the previous release is moved.** It arrives with no grid value as a row, and asks for a run. Test: Task 2, `test_an_older_project_moves_without_grid_rows`.
5. **A project is moved to a server with another data folder.** Its files travel and every value reads. Test: Task 2, `test_the_move_brings_the_grid_files`.

---

### Task 1: The map reads the stored files

**Files:** `src/ghsci/orchestration/rasters.py`, `orchestration/orchestrator.py`, `spatial/value_raster.py`, `api/routes/rasters.py`, `api/layers_service.py`, `api/workspace.py`, `storage/grid_layers.py`, `api/maintenance_service.py`.

**Produces:** `{artifact root}/rasters/{key}.json`, one per grid layer on the map:

```json
{"value": "<grid layer digest>", "rule": "mean|weighted|peak", "people": "<digest or null>", "scope": "<mask key>"}
```

**Decisions:**
- The key is the digest of that record and of `RASTER_FORMAT_VERSION`, which goes up by one. The key still has 64 hexadecimal digits.
- The scope mask is `{artifact root}/rasters/{mask key}.scope.tif`: one `uint8` band, 1 inside, on the window of the grid files. Its key is the digest of the grid digest and `scope_digest`. One is written per grid and scope.
- A square draws when its state is `ok`, its value is finite and the mask is 1, as now.
- What the weighted file held (value times people, people, value) is computed in the render from the three files, with float64 values. The peak and mean rules read the value file alone.
- The facts of a layer (bounds, range, zooms) are over the squares that draw, as now.
- `_Cells` and the float32 writer go. Reading, placing and the window come from `grid_layers`.
- Composites keep their hard links and their keys' shape.
- Pruning runs in this order: publish the records, remove the superseded records and masks, then remove the grid files that no input row, no result set and no record names. A failed lookup removes nothing.
- Everything that looks for `rasters/{key}.tif` of a grid layer looks for its record.

- [ ] Write the failing tests: 1, 2 and 3 of the Review Focus; a render that equals today's, per block rule, on a small grid with nulls and off-scope squares, against numbers computed by hand in the test; no database opened by the tile route; superseded records and masks removed.
- [ ] Run them and see each fail for its own reason.
- [ ] Implement. Delete what the change retires.
- [ ] Time a cold tile of a weighted layer at 172,000 squares, median of 50. The limit is 15 ms. If it is above, report it with the split between opening, reading and drawing; do not add a cache.
- [ ] Run the raster publication, raster API, value raster, layer route, workspace, maintenance and grid layer tests. Commit.

### Task 2: Checks and the move between editions

**Files:** `api/maintenance_service.py`, `src/ghsci_server/migrate.py`, `storage/duckdb/migrations.py`, and whatever of decision 14 slice 3 left.

**Decisions:**
- Maintenance's integrity audit counts the layers that cannot be read: no file, a damaged file, or another grid. It names them. The repair removes a damaged file, so the ordinary run rebuilds it; that is the way out of "remove the file by hand".
- Storage usage counts `grid/` as the project's data, not as files that can be cleared.
- "Clear" and "reset" actions: check what each does to `grid/`, `rasters/` and the rows, and make the two agree.
- The move copies `grid/` to the target's artifact folder before its transaction commits, reads each named file back against its digest, and fails by name if one is missing or damaged. Where source and target are the same folder it copies nothing.
- `_upgrade_schema_if_stale` upgrades a file with any migration pending, not only one without `catalog.input_generation`. `MigrationRunner` already knows which are applied.
- `_verify` compares the layers' digests too.

- [ ] Write the failing tests: 4 and 5 of the Review Focus; a missing and a damaged file in the audit; a repair followed by an ordinary run; the move refusing a damaged file and leaving no project behind.
- [ ] Run them and see each fail for its own reason.
- [ ] Implement.
- [ ] Run the maintenance, reset, deletion, migration and edition move tests. Commit.

### Task 3: Backup

**Files:** `deploy/backup_config.py`, `deploy/install-backups.sh`, `deploy/restore_drill.py`, one new service and timer in `deploy/systemd/`, `docs/DEPLOY.md`.

**Decisions:**
- One scheduled one-way copy of every project's `grid/` to the store the server's backups already use, with the credentials and the encryption those units already have. New files only; nothing is deleted or overwritten by the copy.
- Removed files stay in the store as long as a past moment can be restored, 14 days. Use the store's own lifecycle rule for it, documented, rather than code.
- Choose the tool by this order: one already installed by `install-backups.sh`; else one Debian package. State the choice and its reason in the report. Write no upload code.
- The restore drill restores `grid/` and checks that every digest the restored database names has its file.
- It stays off until the owner provisions the store, like the rest of that section. Do not contact any store.

- [ ] Write the failing tests beside those of the existing backup units: the rendered files, the missing credential, the drill's check of a lost file.
- [ ] Implement, then run the deploy tests. Commit.

### Task 4: Last sweep and documents

- [ ] Search the whole repository for grid-only row paths that no caller reaches any more, in both editions, and for settings, counters, columns and indexes only they used. Delete them. List anything that looks unused but is not from this branch, for the owner.
- [ ] ADR 0028: status, "Not proven yet" and the order of work as built. ADR 0027: what decision 11 changed. `docs/architecture`, docstrings, the Unreleased line of the CHANGELOG, `openapi.json` and the TypeScript types.
- [ ] Gates: `ruff check`, `ruff format` on the changed files, `mypy --strict src/ghsci src/ghsci_server`, `lint-imports`. Commit.

## Gate, run by the controller

On the copies of real Rome (Postgres) and Las Palmas (both editions):

1. The map: every in-scope square of every layer reads its stored value within one step at two zooms, and every other square reads no data. Tiles next to those of slice 3 at zooms 9 to 14.
2. Median cold tile at most 15 ms; the map draws during a run.
3. Values and results as in slice 3's gate, after one full run that includes data preparation. That run may need Earth Engine: ask the owner first.
4. Real Las Palmas moved from desktop to server into another folder: every value reads, and the project is current.
5. A look at the real map in the browser: heat, population, an indicator, its legend, and a layer that is not available.

Then one review, one round of fixes, one full run of everything CI runs, and the question to the owner about the PR.
