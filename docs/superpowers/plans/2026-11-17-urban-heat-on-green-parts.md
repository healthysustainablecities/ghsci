# Urban Heat on Green's Parts, Always On: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The default heat method reads Sentinel-2 at 40 m and Landsat through green's read layer and block store, moves raster values by exact coverage, and runs for every project with no switch.

**Architecture:** No new read code. `UrbanHeatLoader` calls what the green index merged in #926 (`read_window`, `block_store`, `covering_grid`, `index_pass_on_tiles`), and two helpers move out of `sentinel2.py` so Landsat can use them too. One `zonal` function replaces the loader's own averaging. The on/off switch goes the way green's went.

**Tech Stack:** Python 3.12, rasterio/GDAL, exactextract 0.3.0, shapely 2, numpy, pydantic v2, pytest. SvelteKit only for one test fixture.

**Spec:** `docs/superpowers/specs/2026-11-13-urban-heat-pipeline-design.md` (approved 2026-11-17). This plan is its order-of-work steps 1 and 2. Steps 3 to 5 (the measuring round, `legacy_ee`, the USGS fallback) get their own plans. The cloud masks kept once and the Earth Engine rules module belong to the `legacy_ee` plan. CHELSA and LCZ as local files belong to the shared reference data design, which is not approved yet: here both are still read remotely.

## Global Constraints

- No new dependency.
- No second copy of something green already has: a read, a mask, a grid rule, a store.
- No new user setting. The 40 m size is a constant, not a parameter.
- `reviewed` is never changed to look like legacy.
- Run everything with the project's `.venv` (`.venv/bin/python`, `.venv/bin/pytest`).
- `make lint` (ruff, line length 88) and `make type-check` (`mypy --strict`) pass at every commit.
- Tier 1+2+3 tests ship in the same PR as the code (`make test-fast`).
- A loader change updates `docs/architecture/specs/loaders/urban_heat.md` in the same PR (`tests/unit/test_loader_spec_parity.py`).
- Stage explicit paths only, never `git add -A`. Work on a feature branch in a worktree.
- Tests that need the network sit behind `GHSCI_NET_TESTS=1`.
- `/codex:adversarial-review` before each merge. Only the owner starts it.
- Two PRs, one release: PR A = Tasks 1 to 9 (`feat/heat-on-green-parts`), PR B = Task 10 (`feat/heat-always-on`, branched from A). B merges only after A.

**Old branch.** Tasks 1, 2 and 6 port code from the local branch `feat/heat-green-standard`. It cannot be merged (12 conflicts), so read files with `git show feat/heat-green-standard:<path>` and port by hand.

## Review Focus

Inputs the spec implies and that are most likely to bite. Each has its test in the task named.

1. **A hot season that crosses New Year** (southern hemisphere): its scenes are not all in green's year. Heat must build from an empty or partly filled store. Task 5.
2. **A region on two UTM zones** (London): tiles and Landsat scenes of the next zone must land on the grid in memory, with every pixel observed. Tasks 3 and 4.
3. **A file with no 40 m copy, or copies not declared averages:** the step fails naming the file. It must not fall back to another read silently. Task 5.
4. **No block store** (no shared cache, or the operator asked for fresh sources): the composites are the same, and nothing is kept. Task 5.
5. **A Landsat scene with no grid information** (`proj:transform` absent): an error naming the scene, not a `KeyError`. Task 4.

## File Structure

| File | Change | Responsibility after |
| ---- | ------ | -------------------- |
| `src/ghsci/imagery/zonal.py` | Rewrite | The one raster-to-polygon read: `zonal`, `band_means`, `squares_to_cells`, `block_means` |
| `src/ghsci/imagery/read.py` | Add | `Lattice`, `Grid.squares`, `common_grid`, `tile_window` |
| `src/ghsci/imagery/sentinel2.py` | Shrink | `covering_grid` and `index_pass_on_tiles` call the two shared helpers |
| `src/ghsci/imagery/landsat.py` | Rewrite reader | `lattice`, `covering_grid`, `scene_reader(grid, blocks=)` on the scene's own pixels |
| `src/ghsci/imagery/lcz.py` | Rewrite | `clip`, `heat_rank`, `cell_rank` on the map's own pixels |
| `src/ghsci/imagery/chelsa.py` | Modify | Coverage-weighted regional mean |
| `src/ghsci/loaders/builtins/urban_heat.py` | Modify | Wiring only: which parts, which grids, which keys |
| `src/ghsci/loaders/builtins/_age_structure.py` | Modify | Repair rule |
| `src/ghsci/indicators/builtins/urban_heat.py`, `_rollups.py` | Add | "People with a heat index" |
| `src/ghsci/settings/urban_heat.py`, `settings/draft.py`, `orchestration/resolver/*` | Modify (PR B) | No switch |
| `tests/_support/sentinel2.py` | Modify | Short-wave infrared at 20 m; Landsat with grid information |
| `tests/unit/test_imagery_zonal.py` | Create | Ported |
| `tests/integration/test_urban_heat_40m_live.py`, `tests/perf/heat_probe.py` | Create | Live proofs |

---

## PR A: heat on green's parts

### Task 1: One zonal function

**Files:**
- Modify: `src/ghsci/imagery/zonal.py`, `src/ghsci/imagery/read.py` (`Grid`)
- Create: `tests/unit/test_imagery_zonal.py`
- Test: `tests/unit/test_imagery_heat_inputs.py`

**Interfaces:**
- Produces:
  - `Grid.squares(self) -> list[Any]`: each pixel as a polygon in `crs`, row by row from the top left.
  - `zonal(source: Any, geometries: Sequence[Any], ops: Sequence[str], *, weights: Any = None, geometry_crs: str = "EPSG:4326") -> pd.DataFrame`
  - `band_means(bands, profile, geometries, *, op: str | Sequence[str] = "mean", geometry_crs: str = "EPSG:4326") -> NDArray[np.float64]`
  - `squares_to_cells(bands: NDArray, lattice: Grid, geometries: list[Any], *, op: str = "mean") -> NDArray[np.float64]`
  - `block_means(composite: Path, layers: int, lattice: Grid) -> list[NDArray[np.float64]]`
  - `_ROUNDING_M = 0.01`

- [ ] **Step 1: Port the tests.** Copy `tests/unit/test_imagery_zonal.py` whole from the old branch (5 tests). Into `tests/unit/test_imagery_heat_inputs.py` copy from the old branch's version: `test_squares_run_row_by_row_from_the_top_left`, `test_a_one_band_file_averages_over_the_lattice_too`, `test_a_cell_on_a_square_with_no_value_keeps_none`, and replace main's `test_a_cell_takes_the_coverage_weighted_mean_of_the_squares_it_touches` with the branch's.

- [ ] **Step 2: Run them.** `.venv/bin/pytest tests/unit/test_imagery_zonal.py tests/unit/test_imagery_heat_inputs.py -q`. Expected: FAIL (`zonal`, `squares`, `squares_to_cells` not defined).

- [ ] **Step 3: Port the code.** `zonal.py` whole from the old branch. `Grid.squares` from the branch's `read.py` (the only change there to take; it needs `import shapely`).

- [ ] **Step 4: Run.** Same command, then `.venv/bin/pytest tests/unit/test_greenness_loader.py -q`. Expected: PASS. Green calls `band_means` with its defaults, and `test_band_means_unchanged` pins that.

- [ ] **Step 5: Commit.**

```bash
git add src/ghsci/imagery/zonal.py src/ghsci/imagery/read.py tests/unit/test_imagery_zonal.py tests/unit/test_imagery_heat_inputs.py
git commit -m "refactor(imagery): zonal, the one raster-to-polygon read"
```

### Task 2: LCZ and CHELSA by coverage

**Files:**
- Modify: `src/ghsci/imagery/lcz.py`, `src/ghsci/imagery/chelsa.py`
- Test: `tests/unit/test_imagery_heat_inputs.py`

**Interfaces:**
- Consumes: `zonal`, `squares_to_cells`, `Grid.squares` (Task 1).
- Produces:
  - `lcz.clip(lattice: Grid, out: Path) -> None`: the map's own pixels under `lattice`, in the map's CRS.
  - `lcz.heat_rank(zones: Path, lattice: Grid) -> NDArray[np.float64]`: per square, the rank of the zone covering most of it, the higher zone in a tie, NaN with no zone.
  - `lcz.cell_rank(ranks: NDArray[np.float64], lattice: Grid, geometries: list[Any]) -> NDArray[np.float64]`
  - `lcz.RES_M` is removed.
  - `chelsa.monthly_tasmax(region)` keeps its signature. The mean is coverage-weighted.

- [ ] **Step 1: Port the tests** by name from the old branch's `tests/unit/test_imagery_heat_inputs.py`: `test_chelsa_mean_is_coverage_weighted`, `test_a_square_takes_the_class_with_most_coverage`, `test_a_no_zone_square_stays_nan`, `test_the_zones_are_clipped_on_the_maps_own_pixels`, `test_a_cell_spanning_squares_takes_the_rank_covering_most_of_it`, `test_a_cell_on_a_square_with_no_rank_has_none`, `test_a_round_trip_through_epsg_4326_hands_no_cell_a_rank`, `test_a_tie_goes_to_the_higher_zone`, `test_a_cell_on_a_tie_takes_the_higher_rank`. Replace main's `test_a_square_takes_its_commonest_zone_and_the_rank_of_that_zone` and `test_the_climate_is_read_over_the_region_land_only` with the branch's versions.

- [ ] **Step 2: Run.** `.venv/bin/pytest tests/unit/test_imagery_heat_inputs.py -q`. Expected: FAIL.

- [ ] **Step 3: Port** `lcz.py` and the `monthly_tasmax` body from the old branch.

- [ ] **Step 4: Run.** Same command. Expected: PASS. `tests/unit/test_urban_heat_loader.py` now fails on `lcz.RES_M`; Task 6 fixes the loader. Do not patch it here.

- [ ] **Step 5: Commit.**

```bash
git add src/ghsci/imagery/lcz.py src/ghsci/imagery/chelsa.py tests/unit/test_imagery_heat_inputs.py
git commit -m "feat(imagery): zones and the season's climate by exact coverage"
```

### Task 3: The grid helpers leave `sentinel2.py`

Pure refactor: no number changes, and green's tests are the proof.

**Files:**
- Modify: `src/ghsci/imagery/read.py`, `src/ghsci/imagery/sentinel2.py`
- Test: `tests/unit/test_imagery_levels.py`

**Interfaces:**
- Produces, in `read.py`:
  - `Lattice = tuple[str, float, float, int, int]`: a raster's CRS, top-left corner (west, north), height and width, in pixels of one size.
  - `common_grid(lattices: Iterable[Lattice], bounds: tuple[float, float, float, float], res: float) -> Grid`: the body of today's `sentinel2.covering_grid`. `bounds` are EPSG:4326.
  - `tile_window(grid: Grid, lattice: Lattice, step: int = 1) -> tuple[NDArray[np.int32], NDArray[np.int32], NDArray[np.bool_], Window] | None`: the body of today's `taken` inside `index_pass_on_tiles`. `step` is its `max(1, round(scl_m / grid.res))`.
- `sentinel2.covering_grid(items, bounds, res)` and `index_pass_on_tiles(...)` keep their signatures and call the two. `taken` keeps its `lru_cache` and becomes a one-line call.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_imagery_levels.py`:

```python
def test_a_common_grid_takes_the_corner_most_lattices_share() -> None:
    on_15 = ("EPSG:32630", 406485.0, 3309915.0, 100, 100)
    on_0 = ("EPSG:32630", 406500.0, 3309900.0, 100, 100)
    grid = common_grid([on_15, on_15, on_0], (-4.0, 29.80, -3.99, 29.81), 30.0)
    assert (grid.crs, grid.west % 30, grid.north % 30) == ("EPSG:32630", 15.0, 15.0)


def test_a_tile_that_holds_no_pixel_of_the_grid_has_no_window() -> None:
    grid = Grid("EPSG:32632", 500_000.0, 5_000_400.0, 40.0, 10, 10)
    far = ("EPSG:32632", 600_000.0, 5_000_400.0, 10, 10)
    assert tile_window(grid, far) is None


def test_a_tile_on_the_grids_pixels_is_a_slice_of_it() -> None:
    grid = Grid("EPSG:32632", 500_000.0, 5_000_400.0, 40.0, 10, 10)
    rows, cols, inside, window = tile_window(grid, (grid.crs, grid.west - 80, grid.north + 40, 20, 20))
    assert inside.all() and (window.col_off, window.row_off) == (2, 1)
    assert rows.ravel().tolist() == list(range(10)) and cols.ravel().tolist() == list(range(10))
```

- [ ] **Step 2: Run.** `.venv/bin/pytest tests/unit/test_imagery_levels.py -q`. Expected: the three FAIL on import.

- [ ] **Step 3: Move the code.** Cut the two bodies into `read.py` under the names above, and call them from `sentinel2.py`.

- [ ] **Step 4: Run.** `.venv/bin/pytest tests/unit/test_imagery_levels.py tests/unit/test_imagery_composite.py tests/unit/test_greenness_loader.py -q`. Expected: PASS, with no existing test edited.

- [ ] **Step 5: Commit.**

```bash
git add src/ghsci/imagery/read.py src/ghsci/imagery/sentinel2.py tests/unit/test_imagery_levels.py
git commit -m "refactor(imagery): the common grid and a tile's window serve any sensor"
```

### Task 4: Landsat on its own pixels, through the store

**Files:**
- Modify: `src/ghsci/imagery/landsat.py`, `tests/_support/sentinel2.py` (`landsat_scene`)
- Test: `tests/unit/test_imagery_heat_inputs.py`

**Interfaces:**
- Consumes: `Lattice`, `common_grid`, `tile_window` (Task 3); `read_window(href, window, where, *, level=None, blocks=None)`.
- Produces:
  - `landsat.RES_M = 30.0`
  - `landsat.lattice(item: dict[str, Any]) -> Lattice`: from the item's own `proj:transform` and `proj:shape` (item properties, as Planetary Computer gives them) and `stac.item_crs(item)`. `ValueError` naming the scene id when either is absent.
  - `landsat.covering_grid(items: list[dict[str, Any]], bounds: tuple[float, float, float, float]) -> Grid`
  - `landsat.scene_reader(grid: Grid, *, blocks: Cache | None = None) -> Callable[[dict[str, Any]], Layers | None]`

- [ ] **Step 1: Test support.** `landsat_scene` gains keyword arguments `west`, `north`, `crs` and `size`, defaulting to `WEST`, `NORTH`, `CRS` and `LANDSAT_SIZE`, passed on to `_tif`, and in `properties`: `"proj:transform": [30, 0, west, 0, -30, north]` and `"proj:shape": [size, size]`.

- [ ] **Step 2: Write the failing tests.** Change the existing Landsat tests to call `landsat.scene_reader(landsat.covering_grid([scene], BOUNDS))`, where `BOUNDS = s2.utm_box(0, 400).bounds`. Their assertions stay. Add:

```python
def test_a_second_landsat_read_downloads_nothing(tmp_path: Path) -> None:
    scene, blocks = s2.landsat_scene(tmp_path), s2.Blocks()
    grid = landsat.covering_grid([scene], BOUNDS)
    first = landsat.scene_reader(grid, blocks=blocks)(scene)
    for asset in scene["assets"].values():
        s2.blank(asset["href"])
    again = landsat.scene_reader(grid, blocks=blocks)(scene)
    np.testing.assert_array_equal(first[0][0], again[0][0])
    np.testing.assert_array_equal(first[1][0], again[1][0])


def test_a_landsat_scene_of_the_next_zone_lands_on_the_grid(tmp_path: Path) -> None:
    home = s2.landsat_scene(tmp_path)
    west, north = s2.zone33_corner()
    (tmp_path / "z33").mkdir()
    other = s2.landsat_scene(  # 600 m: zone33_corner leaves 100 m to spare each side
        tmp_path / "z33", west=west, north=north, crs="EPSG:32633", size=20
    )
    grid = landsat.covering_grid([home, home, other], BOUNDS)
    lst, clear = landsat.scene_reader(grid)(other)[0]
    square = s2.inside_square(grid)  # pixels whose centre is in the 400 m square
    assert clear[square].all()
    assert lst[square] == pytest.approx(s2.LANDSAT_LST_DN * 0.00341802 + 149.0 - 273.15)


def test_a_landsat_scene_without_its_grid_is_named(tmp_path: Path) -> None:
    scene = s2.landsat_scene(tmp_path)
    del scene["properties"]["proj:transform"]
    with pytest.raises(ValueError, match="LC09_T1"):
        landsat.lattice(scene)
```

`s2.inside_square(grid) -> NDArray[bool]` is new support: the pixels of `grid` whose centre lies in the square.

- [ ] **Step 3: Run.** `.venv/bin/pytest tests/unit/test_imagery_heat_inputs.py -q -k landsat`. Expected: FAIL.

- [ ] **Step 4: Implement.** The reader takes `tile_window(grid, lattice(item))`; a scene that holds no grid pixel returns `None`. It reads `qa_pixel` first with `read_window(planetary.signed(href), window, blocks=blocks)`; with no clear pixel it returns `None` and reads no other file (the existing test pins this). Every other file is read with `where=` the clear pixels of the window, so a cloudy block is not downloaded. The arithmetic (masks, scale factors, albedo) is unchanged and runs on the window; the two layers then move onto `grid` by the rows and columns `tile_window` gave. Pixels the scene does not hold are not clear.

- [ ] **Step 5: Run.** Same command. Expected: PASS.

- [ ] **Step 6: Commit.**

```bash
git add src/ghsci/imagery/landsat.py tests/_support/sentinel2.py tests/unit/test_imagery_heat_inputs.py
git commit -m "feat(imagery): Landsat is read on its own pixels, through the block store"
```

### Task 5: The loader reads through green's parts

**Files:**
- Modify: `src/ghsci/loaders/builtins/urban_heat.py`, `src/ghsci/orchestration/resolver/apply_resolution.py:781-797`, `tests/_support/sentinel2.py` (`_item`, `_tif`), `docs/architecture/specs/loaders/urban_heat.md`
- Test: `tests/unit/test_urban_heat_loader.py`

**Interfaces:**
- Consumes: `sentinel2.covering_grid`, `sentinel2.index_pass_on_tiles`, `sentinel2.passes`, `sentinel2.MAX_READS`, `block_store`; `landsat.covering_grid`, `landsat.scene_reader` (Task 4).
- Produces:
  - `RECIPE_VERSION = "3"`, `_SENTINEL2_RES_M = 40.0`, `_LANDSAT_RES_M` removed (`landsat.RES_M`).
  - Inside `derive`: `composite(name, items, covering: Callable[[list[dict[str, Any]]], Grid], reader: Callable[[Grid], Any], observations=None, reads=DEFAULT_READS) -> Path | None`. The grid is asked for only when there are items.
  - Details gain `"sentinel2_resolution_m": 40.0`.
  - The resolver no longer passes `metric_crs` for `urban_heat`, so the squares sit in the region's own UTM zone (`resolve_metric_crs(acquisition, None)`). That is the scenes' CRS, fixed by the region, so a change in the scene mix cannot move the squares. The loader parameter stays for tests and for the `legacy_ee` plan.

- [ ] **Step 1: Test support.** In `_item`, short-wave infrared is kept at 20 m with its 40 m average, as Earth Search holds it: `swir16[::2, ::2]` at `res=20` with one copy. `_tif(copies: Sequence[int] = ())` takes the factors: `(2, 4)` for the 10 m bands, `(2,)` for short-wave infrared. `s2.context` gains keyword arguments `force_refresh: bool = False` and `source_update_mode: SourceUpdateMode = "use_available"`, handed to `LoaderContext` (today every extra keyword becomes a loader parameter). Run `.venv/bin/pytest tests/unit/test_greenness_loader.py tests/unit/test_imagery_levels.py -q`: PASS.

- [ ] **Step 2: Write the failing tests.** Replace `test_the_composites_are_in_the_lattices_crs` and add the rest:

```python
def test_each_composite_sits_on_its_scenes_own_pixels(tmp_path, setup) -> None:
    context = s2.context(tmp_path, metric_crs="EPSG:3035", **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    found = {m.member_name: a.root_path / m.member_name
             for a in batch.required_artifacts for m in a.members}
    with rasterio.open(found["sentinel2.tif"]) as src:
        assert (str(src.crs), src.res) == (s2.CRS, (40.0, 40.0))
    with rasterio.open(found["landsat.tif"]) as src:
        assert (str(src.crs), src.res) == (s2.CRS, (30.0, 30.0))
    assert batch.details_json["sentinel2_resolution_m"] == 40.0


def test_heat_finds_the_blocks_green_kept(tmp_path, setup, monkeypatch) -> None:
    kept = s2.Blocks()
    monkeypatch.setattr("ghsci.imagery.read.block_store", lambda ctx: nullcontext(kept))
    items = setup["scenes"]["sentinel-2-c1-l2a"]
    grid = sentinel2.covering_grid(items, s2.utm_box(0, 400).bounds, 40.0)
    green = sentinel2.index_pass_on_tiles(grid, [("nir", "red")], blocks=kept)
    for one in sentinel2.passes(items):
        green(one)
    before = set(kept.kept)
    UrbanHeatLoader().derive(s2.context(tmp_path, **FIXED), setup["upstreams"])
    files = {Path(key.split("|")[0]).name for key in set(kept.kept) - before}
    new = {name.split("_")[-1] for name in files if name.startswith("S2")}
    assert new == {"swir16.tif"}  # no red, near-infrared or classification block


def test_a_second_project_and_a_repair_download_no_image_block(
    tmp_path, setup, monkeypatch
) -> None:
    kept = s2.Blocks()
    monkeypatch.setattr("ghsci.imagery.read.block_store", lambda ctx: nullcontext(kept))
    first = UrbanHeatLoader().derive(s2.context(tmp_path / "a", **FIXED), setup["upstreams"])
    count = len(kept.kept)
    other = UrbanHeatLoader().derive(s2.context(tmp_path / "b", **FIXED), setup["upstreams"])
    repair = UrbanHeatLoader().derive(
        s2.context(tmp_path / "a", force_refresh=True, **FIXED), setup["upstreams"]
    )
    assert len(kept.kept) == count  # Landsat's blocks included
    assert other.details_json["sentinel2_composite_cache"] != "hit"
    assert repair.details_json["landsat_composite_cache"] != "hit"
    assert _values(other) == _values(repair) == _values(first)


def test_with_no_store_the_values_are_the_same(tmp_path, setup, monkeypatch) -> None:
    kept = s2.Blocks()
    monkeypatch.setattr("ghsci.imagery.read.block_store", lambda ctx: nullcontext(kept))
    stored = UrbanHeatLoader().derive(s2.context(tmp_path / "a", **FIXED), setup["upstreams"])
    monkeypatch.setattr("ghsci.imagery.read.block_store", lambda ctx: nullcontext(None))
    plain = UrbanHeatLoader().derive(s2.context(tmp_path / "b", **FIXED), setup["upstreams"])
    assert kept.kept and _values(plain) == _values(stored)


def test_a_season_across_new_year_builds_from_an_empty_store(tmp_path, setup) -> None:
    for item in setup["scenes"]["sentinel-2-c1-l2a"]:
        item["properties"]["datetime"] = "2025-01-05T10:00:00Z"
    context = s2.context(tmp_path, **FIXED | {"season_start_month": 11, "year": 2024})
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert batch.details_json["hot_season"] == ["2024-11-01", "2025-03-01"]
    assert _values(batch)[setup["west"], "ndvi_hot"] == pytest.approx(2 / 3, abs=1e-3)


def test_a_band_with_no_average_copy_fails_naming_the_file(tmp_path, setup) -> None:
    red = setup["scenes"]["sentinel-2-c1-l2a"][0]["assets"]["red"]["href"]
    with rasterio.open(red, "r+") as dst:
        dst.update_tags(OVR_RESAMPLING_ALG="NEAREST")
    with pytest.raises(ValueError, match="not declared average"):
        UrbanHeatLoader().derive(s2.context(tmp_path, **FIXED), setup["upstreams"])
```

`nullcontext` is `contextlib.nullcontext`. `derive` imports `block_store` when it runs, so patching `ghsci.imagery.read.block_store` reaches it; if that import moves to the module's top, patch the loader module's name. In `test_enabled_plans_the_loader_after_the_grid`, the `metric_crs` assertion becomes `assert "metric_crs" not in params`.

- [ ] **Step 3: Run.** `.venv/bin/pytest tests/unit/test_urban_heat_loader.py -q`. Expected: the new tests FAIL.

- [ ] **Step 4: Implement.** One `with block_store(ctx) as blocks:` around both composites. Sentinel-2: `covering=lambda items: sentinel2.covering_grid(items, acquisition.bounds, _SENTINEL2_RES_M)` and `reader=lambda grid: sentinel2.index_pass_on_tiles(grid, [("nir", "red"), ("swir16", "nir")], SCL_EXCLUDED | {_SCL_WATER}, blocks=blocks)`. Landsat: `covering=lambda items: landsat.covering_grid(items, acquisition.bounds)` and `reader=lambda grid: landsat.scene_reader(grid, blocks=blocks)`. The cache key keeps its shape (recipe, sensor, grid, scenes). Drop `metric_crs` from the resolver's `urban_heat` params. Rewrite the module docstring's Sentinel-2 and Landsat lines and the spec file to say 40 m, the scenes' own pixels and the shared store.

- [ ] **Step 5: Run.** Same command, then `.venv/bin/pytest tests/unit/test_loader_spec_parity.py -q`. Expected: PASS, except the loader tests Task 6 owns (`lcz.RES_M`).

- [ ] **Step 6: Commit.**

```bash
git add src/ghsci/loaders/builtins/urban_heat.py src/ghsci/orchestration/resolver/apply_resolution.py tests/_support/sentinel2.py tests/unit/test_urban_heat_loader.py docs/architecture/specs/loaders/urban_heat.md
git commit -m "feat(urban-heat): Sentinel-2 at 40 m and Landsat from green's read layer and store"
```

### Task 6: Squares and cells by exact coverage

**Files:**
- Modify: `src/ghsci/loaders/builtins/urban_heat.py`, `docs/architecture/specs/loaders/urban_heat.md`
- Test: `tests/unit/test_urban_heat_loader.py`

**Interfaces:**
- Consumes: `zonal`, `band_means`, `squares_to_cells`, `block_means`, `Grid.squares` (Task 1); `lcz.clip`, `lcz.heat_rank`, `lcz.cell_rank` (Task 2); `ghsci.spatial.geo.reproject_many`.
- Produces (loader-private):
  - `_density(grid_result, cells, geometries, lattice) -> np.ndarray`: each cell's people split over the squares by the share of the cell in each.
  - `_block_mean(pixels: np.ndarray, profile: dict[str, Any], lattice: Grid) -> np.ndarray`
  - `_land(sentinel2: Path) -> tuple[np.ndarray, dict[str, Any]]`
  - `_land_means(composite: Path, land: tuple[np.ndarray, dict[str, Any]], lattice: Grid) -> list[np.ndarray]`
  - `_under_centres` is deleted.

- [ ] **Step 1: Port the tests** by name from the old branch's `tests/unit/test_urban_heat_loader.py`: `test_a_cell_on_a_square_with_no_value_has_none`, `test_population_splits_across_squares_and_conserves`, `test_a_cell_with_no_population_observation_counts_zero`, `test_the_zones_are_not_taken_for_the_old_metric_copy`. Update the three `_land` tests to the new return shape, as the branch has them.

- [ ] **Step 2: Run.** `.venv/bin/pytest tests/unit/test_urban_heat_loader.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.** Take `_block_mean`, `_land`, `_land_means`, the zones block (`lcz.clip`, `heat_rank`, `cell_rank`) and the cells' `squares_to_cells` read from the old branch's loader. `_density` differs: main has no `polygon_shares`. Write it with shapely alone:

```python
metric = reproject_many(geometries, src_crs="EPSG:4326", dst_crs=lattice.crs)
squares = np.array(lattice.squares(), dtype=object)
square_at, cell_at = shapely.STRtree(metric).query(squares, predicate="intersects")
share = np.minimum(
    shapely.area(shapely.intersection(squares[square_at], metric[cell_at]))
    / shapely.area(metric[cell_at]),
    1.0,
)
people = np.array([population.get(cell.id, 0.0) for cell in cells])
density = np.zeros(lattice.width * lattice.height)
np.add.at(density, square_at, people[cell_at] * share)
```

then reshape and divide by the square's area in km² as today.

- [ ] **Step 4: Run.** `.venv/bin/pytest tests/unit/test_urban_heat_loader.py tests/contract/test_urban_heat_loader_contract.py tests/integration/test_urban_heat_reapply.py tests/unit/test_loader_spec_parity.py -q`. Expected: PASS, the whole file.

- [ ] **Step 5: Commit.**

```bash
git add src/ghsci/loaders/builtins/urban_heat.py tests/unit/test_urban_heat_loader.py docs/architecture/specs/loaders/urban_heat.md
git commit -m "feat(urban-heat): squares and cells take their values by exact coverage"
```

### Task 7: A repair keeps WorldPop's files

**Files:**
- Modify: `src/ghsci/loaders/builtins/_age_structure.py:80`
- Test: `tests/unit/test_urban_heat_loader.py`

- [ ] **Step 1: Write the failing tests.**

```python
def test_a_repair_downloads_no_country_again(tmp_path, setup) -> None:
    UrbanHeatLoader().derive(s2.context(tmp_path, **FIXED), setup["upstreams"])
    asked = len(setup["urls"])
    UrbanHeatLoader().derive(
        s2.context(tmp_path, force_refresh=True, **FIXED), setup["upstreams"])
    assert len(setup["urls"]) == asked


def test_fresh_sources_download_the_country_again(tmp_path, setup) -> None:
    UrbanHeatLoader().derive(s2.context(tmp_path, **FIXED), setup["upstreams"])
    asked = len(setup["urls"])
    UrbanHeatLoader().derive(
        s2.context(tmp_path, force_refresh=True, source_update_mode="force_redownload", **FIXED),
        setup["upstreams"])
    assert len(setup["urls"]) > asked
```


- [ ] **Step 2: Run.** Expected: the first FAILS.

- [ ] **Step 3: Implement.** In `national_files`: `force=ctx.source_update_mode == "force_redownload"`, the rule `block_store` already follows.

- [ ] **Step 4: Run.** Expected: PASS.

- [ ] **Step 5: Commit.**

```bash
git add src/ghsci/loaders/builtins/_age_structure.py tests/unit/test_urban_heat_loader.py
git commit -m "fix(urban-heat): a repair downloads no country's age files again"
```

### Task 8: "People with a heat index"

**Files:**
- Modify: `src/ghsci/indicators/builtins/urban_heat.py`, `src/ghsci/indicators/builtins/_rollups.py:432-451`, `docs/architecture/11_INDICATOR_CATALOG.md`
- Regenerate: `tests/unit/rollup_catalog_baseline.json`, `tests/fixtures/indicators/published_metrics.json`
- Test: `tests/unit/test_urban_heat_indicators.py`

**Interfaces:**
- Produces: `MEASURED_SLUG = "pct_urban_heat_guhvi_measured"`, a `composite` indicator at `grid_cell` grain, unit `score_0_100`, range 0 to 100, `aggregation_method="weighted_mean"`. Inputs: `"index"` (`IndicatorResultInput(GUHVI_SLUG, projection="values")`) and `"inside"` (the same `FeatureAttributeInput` the class indicator uses). Every cell in `inputs["inside"]` gets 100.0 with an index and 0.0 without. Label "People with a heat index", summary "People living where the heat index could be measured.", unit label "% of people", grid unit label "measured (0 or 100)". Rollup `pop_pct_urban_heat_guhvi_measured`, "Share of people with a heat index", `percent_0_100`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_a_cell_with_an_index_counts_100_and_one_without_counts_0() -> None:
    inputs = {"index": {"a": 41.0}, "inside": {"a": 1.0, "b": 1.0}}
    batch = heat.pct_urban_heat_guhvi_measured(CTX, inputs, None)
    assert _result(batch) == {"a": 100.0, "b": 0.0}


def test_the_share_of_people_with_an_index_reaches_the_city() -> None:
    spec = indicator_registry.get("pop_pct_urban_heat_guhvi_measured")
    assert (spec.result_grain, spec.unit) == ("region", "percent_0_100")
```

`CTX`, `_result` and `heat` are the module's own.

- [ ] **Step 2: Run.** `.venv/bin/pytest tests/unit/test_urban_heat_indicators.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement** the indicator after `pct_urban_heat_guhvi_class_5_most_vulnerable`, and one row in `_heat_rollups`' `scores` tuple. Export `MEASURED_SLUG`.

- [ ] **Step 4: Regenerate and update.** `.venv/bin/python tests/unit/test_rollup_catalog_snapshot.py`. Add the two new entries to `published_metrics.json` in the order `published_metrics()` gives. Update the pinned count in `tests/unit/test_indicator_decorators_m10_4d.py:114` to what the registry holds (expected: 2 more). Add the indicator to the urban heat paragraph of `11_INDICATOR_CATALOG.md`. No Spanish entry: a phrase not yet translated reads in English.

- [ ] **Step 5: Run.** `make test-fast`. Expected: PASS.

- [ ] **Step 6: Commit.**

```bash
git add src/ghsci/indicators/builtins/urban_heat.py src/ghsci/indicators/builtins/_rollups.py tests/unit/test_urban_heat_indicators.py tests/unit/rollup_catalog_baseline.json tests/fixtures/indicators/published_metrics.json tests/unit/test_indicator_decorators_m10_4d.py docs/architecture/11_INDICATOR_CATALOG.md
git commit -m "feat(urban-heat): the share of people with a heat index"
```

### Task 9: Live proofs and documents

**Files:**
- Create: `tests/integration/test_urban_heat_40m_live.py`, `tests/perf/heat_probe.py`
- Modify: `tests/integration/test_urban_heat_live.py`, `docs/architecture/METHODOLOGY_DECISIONS.md`, `docs/architecture/CACHING.md`, `docs/adr/0019-*.md`, `CHANGELOG.md`

**Interfaces:**
- `tests/perf/heat_probe.py REGION --year 2025 [--res 40|10] [--store DIR]` prints one JSON line: `seconds`, `wire_mb`, `blocks_downloaded` by asset, and the per-square `ndvi_hot`, `ndbi`, `lst_c`, `albedo` as a saved `.npz` path. `REGION` is a city of `tests/fixtures/legacy_ee` or a file GeoPandas reads. `--res 10` builds Sentinel-2 at 10 m through the same parts. It is a script, as `tests/perf/composite_probe.py` is, and reuses that file's `_region`, recording store and `_wire_bytes`.

- [ ] **Step 1: Write the live tests** (`pytestmark` as `test_green_space_40m_live.py`: integration, network, skipped without `GHSCI_NET_TESTS`). Margins are the spec's, fixed before running:

```python
CITIES = ("lp", "olo", "wlg", "tll", "sdq", "cph", "jib")

@pytest.mark.parametrize("city", CITIES)
def test_40_m_stays_within_its_margin_of_10_m(city, built) -> None:      # proof 2
    at_40, at_10 = built(city, 40), built(city, 10)
    for key in ("ndvi_hot", "ndbi"):
        assert rmse(at_40[key], at_10[key]) <= 0.01

@pytest.mark.parametrize("city", CITIES)
def test_landsat_on_its_own_pixels_matches_the_remote_warp(city, built, warped) -> None:  # proof 9
    assert rmse(built(city, 40)["lst_c"], warped(city)["lst_c"]) <= 0.05
    assert rmse(built(city, 40)["albedo"], warped(city)["albedo"]) <= 0.002

def test_after_green_heat_downloads_only_short_wave_infrared(counting) -> None:  # proof 5
    counting.green("lp", 2025)
    assert set(counting.heat("lp", 2025)) == {"B11"}

def test_heat_then_green_downloads_none_of_the_seasons_blocks(counting) -> None:  # proof 5
    season = counting.heat("lp", 2025, keys=True)
    assert not season & counting.green("lp", 2025, keys=True)
```

`counting` is a fixture over one empty counting store: `green(city, year)` and `heat(city, year)` build that composite and return what they downloaded, as a count per band, or with `keys=True` as the set of block keys. `built(city, res)` runs the probe's build once per city and size on the 1 km squares, land rule applied. `warped(city)` builds the Landsat composite the old way (`read_onto` per file, kept in this test file only) on the same grid. `rmse` is over squares finite in both.

- [ ] **Step 2: Class changes (proof 2, second margin).** In the same file: for each city, run the heat indicator kernels in dependency order on the two sets of square values, as `tests/unit/test_urban_heat_indicators.py` calls them, with every other input identical, and assert the share of squares whose class differs is at most 0.05.

- [ ] **Step 3: Extend `test_urban_heat_live.py`** (proofs 6 and 7): `test_olomouc_leaves_its_hole_cells_blank` (cells with no `lst_c` have a null row, and at least one cell has a value) and `test_a_region_under_25_km2_writes_values`, on a 4 km box inside Las Palmas.

- [ ] **Step 4: Run the proofs.**

```bash
GHSCI_NET_TESTS=1 .venv/bin/pytest tests/integration/test_urban_heat_40m_live.py tests/integration/test_urban_heat_live.py -q
PYTHONPATH=src:. .venv/bin/python tests/perf/heat_probe.py london.geojson --year 2025    # proof 4
```

`london.geojson` is Greater London's boundary (OSM relation 175342), fetched once and kept out of the repo. Expected: every test PASSES, and London's `seconds` is under 1,200 with an empty store. **If a margin fails, stop and report the numbers.** The spec gives the owner that decision (20 m or 10 m for proof 2; today's warp for proof 9).

- [ ] **Step 5: Documents.**
  - `METHODOLOGY_DECISIONS.md`, under "The heat season is the climate's hottest four months…": heat reads 40 m averages; the five transfer rules; a cell without all three sub-indices has no index and is never filled; and legacy's two differences, both in its module (`normalised_band.unmask(0)` scores a missing input 0; `reduce(ee.Reducer.mean())` gives a cell with no temperature an index from two sub-indices). Put the measured numbers of Step 4 beside the margins.
  - `CACHING.md`: heat's blocks are green's; Landsat blocks; a repair downloads nothing.
  - ADR 0019: heat reads 40 m.
  - `CHANGELOG.md`: one line.

- [ ] **Step 6: Gate and commit.** `make lint && make type-check && make test-fast`. Expected: PASS.

```bash
git add tests/integration/test_urban_heat_40m_live.py tests/integration/test_urban_heat_live.py tests/perf/heat_probe.py docs/architecture/METHODOLOGY_DECISIONS.md docs/architecture/CACHING.md docs/adr CHANGELOG.md
git commit -m "docs(urban-heat): 40 m proofs, method notes and changelog"
```

---

## PR B: every project measures heat

### Task 10: The switch goes

**Files:**
- Modify: `src/ghsci/settings/urban_heat.py`, `src/ghsci/settings/draft.py:44-112`, `src/ghsci/settings/yaml_comments.py:70`, `src/ghsci/orchestration/resolver/apply_resolution.py:780-797`, `src/ghsci/orchestration/resolver/apply_provisioning.py:13,362-395`, `src/ghsci/loaders/builtins/urban_heat.py` (decorator and docstring), `src/ghsci/reports/build.py:510-511`, `src/ghsci/i18n/app/es.json:220-221`, `src/ghsci/i18n/app/es.review.json:220-221`
- Modify (docs): `docs/architecture/specs/loaders/urban_heat.md:44`, `docs/architecture/CONFIGURATION_REFERENCE.md:107`, `docs/architecture/11_INDICATOR_CATALOG.md:86`, `docs/architecture/METHODOLOGY_DECISIONS.md:2376`, `CLAUDE.md` (the loader chain), `CHANGELOG.md`
- Test: `tests/unit/test_urban_heat_loader.py`, `tests/unit/test_urban_heat_indicators.py:213-232`, `tests/unit/test_report_build.py:536-541`, `tests/unit/assets/test_asset_graph.py:65`, `tests/integration/test_urban_heat_reapply.py`, `tests/integration/test_resolver_uses_raster_grid_chain.py`, `tests/unit/test_builtin_examples.py`, `svelte/src/routes/projects/[project_id]/settings/general/general-page.svelte.test.ts:64`

**Interfaces:**
- `UrbanHeatConfig` has no `enabled`. `UrbanHeatLoader.__loader_spec__.required is False`.
- `draft.py`: `_OBSOLETE_URBAN_HEAT_KEYS: frozenset[str] = frozenset({"enabled"})`, dropped where green's are.

- [ ] **Step 1: Write the failing tests.** In `tests/unit/test_urban_heat_loader.py`, replace `test_off_by_default_so_no_imagery_is_fetched` and rename `test_enabled_plans_the_loader_after_the_grid` to `test_the_loader_is_planned_after_the_grid` (no `enabled=` anywhere):

```python
def test_every_project_plans_the_loader() -> None:
    assert UrbanHeatLoader in planned_loader_classes(make_project_config())


def test_a_failed_heat_step_does_not_stop_the_run() -> None:
    assert UrbanHeatLoader.__loader_spec__.required is False


def test_a_stored_switch_is_dropped_on_read_and_refused_in_an_import() -> None:
    stored = make_project_config().model_dump(mode="json", by_alias=True)
    stored["urban_heat"] = {"enabled": False, "scale_m": 500}
    config = project_config_from_stored_json(json.dumps(stored))
    assert config.urban_heat == UrbanHeatConfig(scale_m=500)
    assert UrbanHeatLoader in planned_loader_classes(config)
    with pytest.raises(ValidationError, match="enabled"):
        ProjectConfig.model_validate(stored)
```

Imports as in `tests/unit/test_green_space_resolution.py`, whose test of the same name this mirrors. In `tests/integration/test_urban_heat_reapply.py`, replace `test_switching_it_off_retires_its_observations` with `test_an_outage_keeps_the_values_and_costs_the_next_run_nothing`, written as green's test of that name in `tests/integration/test_green_space_reapply.py:274`. In `tests/unit/test_builtin_examples.py`, add heat's twin of the green snapshot test at line 270 (`raw["urban_heat"]["enabled"] = False`).

- [ ] **Step 2: Run.** `.venv/bin/pytest tests/unit/test_urban_heat_loader.py tests/integration/test_urban_heat_reapply.py tests/unit/test_builtin_examples.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - Delete the `enabled` field; the module docstring says every project measures it.
  - `draft.py`: the obsolete-key set and its four-line drop.
  - Resolver: the `urban_heat` block runs for every project. Provisioner: the source is always registered; the `else` branch that retires the observations goes, with its import; fix the docstring at line 13.
  - Loader: `required=False` on `@source_loader`, and green's paragraph on being optional in the docstring.
  - `reports/build.py`: remove the `urban_heat` key from `report_settings_identity`.
  - `yaml_comments.py`: "Urban heat from satellite imagery."
  - Delete the two `schema.UrbanHeatConfig.enabled.*` keys from both Spanish files.

- [ ] **Step 4: Fix what pinned the old behaviour.**
  - `test_urban_heat_indicators.py`: `_family` loses its `enabled` argument, and `test_the_family_is_scheduled_only_with_urban_heat` becomes `test_the_family_is_scheduled_for_every_project`.
  - `test_report_build.py`: `test_only_a_project_with_urban_heat_moves_the_reports_identity` is deleted.
  - `test_asset_graph.py`: the `heat` argument goes; `urban_heat` is always a node.
  - `test_resolver_uses_raster_grid_chain.py`: add `"UrbanHeatLoader"` to the expected chains at lines 105, 755 and 892, and `"urban_heat"` to the roles at 172.
  - `general-page.svelte.test.ts:64`: `urban_heat: { scale_m: 500 }`.
  - The docs listed above: every "off by default" and "`urban_heat.enabled`" becomes "every project".

- [ ] **Step 5: Run.** `make lint && make type-check && make test-fast`, then `cd svelte && npm run check && npm run lint && npm test`. Expected: PASS. Then, with the network blocked, `HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 make test-fast`. Expected: the same result as on `main` under the same setting (spec, proof 10). Then `grep -rn "urban_heat.enabled\|enabled=True\b.*[Hh]eat\|UrbanHeatConfig(enabled" src tests svelte/src docs/architecture CLAUDE.md` returns nothing.

- [ ] **Step 6: See it.** Start the app (`make dev`), open a project's Settings › Urban heat: no "Measure urban heat" checkbox, the other fields unchanged. Attach a screenshot to the PR.

- [ ] **Step 7: Commit.**

```bash
git add src/ghsci/settings/urban_heat.py src/ghsci/settings/draft.py src/ghsci/settings/yaml_comments.py src/ghsci/orchestration/resolver/apply_resolution.py src/ghsci/orchestration/resolver/apply_provisioning.py src/ghsci/loaders/builtins/urban_heat.py src/ghsci/reports/build.py src/ghsci/i18n/app/es.json src/ghsci/i18n/app/es.review.json tests svelte/src docs/architecture CLAUDE.md CHANGELOG.md
git commit -m "feat(urban-heat)!: every project measures urban heat"
```

Before `git add tests svelte/src docs/architecture`, run `git status` and stage only the files this task changed.

**Release note for the PR body:** a deployment that seeds the built-in example keeps its build, and the example gains heat on its next run (corrected: this said it is rebuilt once); every project's first run after the release computes heat (Las Palmas: the imagery in seconds after green, LCZ 34 s, WorldPop's age files 98 s for Spain, once per country).
