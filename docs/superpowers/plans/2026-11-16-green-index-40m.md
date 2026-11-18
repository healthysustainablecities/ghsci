# Green Index at 40 m Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The default (`reviewed`) green composite reads Earth Search's stored 40 m averages on each tile's own pixels, and every read stays busy, so a first run downloads about a tenth of today's bytes.

**Architecture:** One level-aware read (`read_window`) fetches a window of one file at one stored level, block by block through the block store. A new pass reader (`index_pass_on_tiles`) reads each tile on its own pixels and moves mask and bands onto the grid in memory by index arrays (`pixels_from`), with no remote warp. The old reader (`index_pass`) keeps its behaviour for urban heat; both share one skeleton (`_pass`), so the parallel reads of PR 2 reach both.

**Tech Stack:** Python 3.12, rasterio/GDAL (`overview_level`), NumPy, pyproj, pydantic v2, pytest. No new dependency.

**Spec:** `docs/superpowers/specs/2026-11-16-green-index-40m-design.md` (approved 2026-11-16). Read it first: "The design", "Proof" and "Tests and documents" are binding.

## Global Constraints

- Two PRs, in order. PR 1 (Tasks 1 to 5, branch `feat/green-index-40m`) changes green's numbers. PR 2 (Tasks 6 to 8, branch `perf/imagery-busy-reads`, cut after PR 1 is merged) changes no number.
- No new dependency. No new user setting.
- `legacy_ee` does not move: same composite key, same numbers, its unit tests pass unchanged.
- Urban heat does not move: `index_pass` keeps its signature and its results, bit for bit.
- The new reader never warps remotely: no `WarpedVRT`, no `read_onto`.
- Store key: `href|level|row|col`. With no level it stays `href|row|col`, as today. `href` is cut at `?`, as today.
- Level rule: grid pixel 1 × the band's own pixel reads no level, 2 × reads level 0, 4 × reads level 1. Anything else is refused.
- A level is read only from a file that declares average copies: tag `OVR_RESAMPLING_ALG`, or `OVERVIEW_RESAMPLING` under `IMAGE_STRUCTURE`, equal to `AVERAGE` in any case.
- Refusals raise `ValueError` naming the file, so `read_with_retry` (which retries `RasterioIOError` only) does not retry them.
- A grid pixel is clear only when every scene-classification pixel under it is clear (not in `SCL_EXCLUDED` = 0, 1, 3, 8, 9, 10).
- `MAX_READS` stays 32. `_READ_MEMORY_BYTES` stays 8 GiB.
- Tier 1+2+3 tests ship in the same PR and need no network. Live checks sit behind `GHSCI_NET_TESTS=1`.
- `docs/architecture/specs/loaders/greenness.md` changes in PR 1 (`tests/unit/test_loader_spec_parity.py`).
- Run everything with `.venv/bin/python`. Before each PR: `make test-fast`, `make lint`, `make type-check` all pass. In a git worktree, use the main checkout's interpreter with `PYTHONPATH=src:.`, so the worktree's code is what gets imported.
- The spec and this plan are untracked files in the main checkout. Copy both into the worktree before starting. They are committed with Task 5.
- Stage with `git add <explicit paths>` only, never `-A`. The untracked files on `main` under `docs/architecture/`, `docs/superpowers/` (other than this plan and its spec), `tests/perf/export_project_fixture.py`, `tests/perf/workflow_report.py`, `tests/unit/test_project_fixture_export.py`, `tests/unit/test_workflow_performance_report.py` and `package-lock.json` belong to other work: leave them alone.
- `/codex:adversarial-review` before each merge. Merging needs the owner's explicit words.

## Review Focus

Inputs the spec implies but does not test. Each has a test in the task named.

1. A tile of a pass with no pixel on the grid (the search's bounding box touches it, the grid does not): it adds nothing, none of its files is opened, nothing crashes. Task 3.
2. A region that crosses a tile's edge: pixels past the edge are not seen by that tile, and another tile of the pass fills them. Task 3.
3. A scene whose assets carry no `proj:transform` or `proj:shape` (`stac_url` is a parameter, so another catalogue can answer): the step fails naming the scene and the field, not with a bare `KeyError`. Task 2.
4. A kept block whose length does not match its block (written by another version, or damaged): it is read again from the file and replaced, not a crash on every run. Task 1.
5. A pass that fails while others wait their turn: the step fails without reading the passes not yet started. Task 6.

## File Structure

| File | Responsibility | Tasks |
| ---- | -------------- | ----- |
| `src/ghsci/imagery/read.py` | `read_window`, `pixels_from`, `Grid.covering(corner=)`, shared block loop | 1, 2 |
| `src/ghsci/imagery/sentinel2.py` | `covering_grid`, `_pass`, `index_pass_on_tiles`; `index_pass` kept | 2, 3, 7 |
| `src/ghsci/loaders/builtins/greenness.py` | default 40 m, own recipe version, new grid and reader | 4 |
| `src/ghsci/imagery/composite.py` | finished passes wait their turn, memory rule | 6 |
| `tests/_support/sentinel2.py` | items as Earth Search writes them; `Blocks`, `averaged_band`, `blank`, `clear_strip`, `zone33_corner` | 1, 3 |
| `tests/unit/test_imagery_levels.py` (new) | the level read, the grid corner, the pass on tiles' own pixels | 1, 2, 3, 7 |
| `tests/unit/test_imagery_composite.py` | composite order and cap | 1, 3, 6 |
| `tests/unit/test_greenness_loader.py` | loader at 40 m | 4 |
| `tests/integration/test_green_space_40m_live.py` (new) | proofs 1, 2, 3, 5 on the real catalogue | 5 |
| `tests/perf/composite_probe.py` (new) | digest, seconds and bytes of one composite, for proofs 7, 8, 9 | 5, 8 |

---

# PR 1: the 40 m read

### Task 1: `read_window`, one file at one level through the store

**Files:**
- Modify: `src/ghsci/imagery/read.py`
- Modify: `tests/_support/sentinel2.py`, `tests/unit/test_imagery_composite.py` (its `_Blocks` moves to the support module)
- Create: `tests/unit/test_imagery_levels.py`

**Interfaces:**
- Produces, in `ghsci.imagery.read`:
  - `read_window(href: str, window: Window, where: NDArray[np.bool_] | None = None, *, level: int | None = None, blocks: Cache | None = None, timeout_s: int = 120) -> NDArray[Any]`. Band 1 of `href` as opened at `level` (`None`: its own pixels), the pixels of `window` in that image's rows and columns, shape `(window.height, window.width)`, the file's dtype. A block with no pixel of `where` (shape of the window; `None` wants all) is not read. Those pixels, and pixels outside the file, are the file's nodata or 0.
  - `read_with_retry(href, read, *, level: int | None = None, timeout_s: int = 120)`: `level` is new, default unchanged.
- Produces, in `tests._support.sentinel2`:
  - `class Blocks` (the `_Blocks` of `test_imagery_composite.py`, moved: a `Cache` over the dict `kept`).
  - `averaged_band(path: Path, size: int = 512, *, declared: bool = True) -> str`: a 10 m `uint16` band at `(WEST, NORTH)` in `CRS`, nodata 0, 256 px blocks, with 20 m and 40 m average copies in 64 px blocks, and the tag `OVR_RESAMPLING_ALG=AVERAGE` when `declared`. Pixel `(row, col)` holds `16 * (1 + (7 * row + 3 * col) % 4000)`, so both copies are whole numbers.
  - `blank(href: str) -> None`: writes zeros to band 1 and rebuilds whatever copies the file has.

- [ ] **Step 1: Extend the support module**

Move `_Blocks` to `tests/_support/sentinel2.py` as `Blocks` and import it in `test_imagery_composite.py`. Add `averaged_band` and `blank`. Build the copies inside `rasterio.Env(GDAL_TIFF_OVR_BLOCKSIZE=64)` with `dst.build_overviews([2, 4], Resampling.average)`, then `dst.update_tags(OVR_RESAMPLING_ALG="AVERAGE")`. `blank` reopens `r+`, writes zeros, and calls `build_overviews(dst.overviews(1), Resampling.average)` when the list is not empty.

- [ ] **Step 2: Write the failing tests** in `tests/unit/test_imagery_levels.py`

```python
"""Sentinel-2 read at a stored level, on each tile's own pixels (green index at 40 m)."""

pytestmark = pytest.mark.unit


def _level1(href: str) -> np.ndarray:
    with rasterio.open(href) as src:
        return src.read(1).reshape(128, 4, 128, 4).mean(axis=(1, 3))


def _opens_at_a_level(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every open that asks for a level, as it happens."""
    asked: list[int] = []
    real = rasterio.open

    def counting(*args: Any, **kwargs: Any) -> Any:
        if "overview_level" in kwargs:
            asked.append(kwargs["overview_level"])
        return real(*args, **kwargs)

    monkeypatch.setattr(rasterio, "open", counting)
    return asked


def test_a_level_1_read_is_the_mean_of_each_4_by_4_block(tmp_path: Path) -> None:
    href = s2.averaged_band(tmp_path / "band.tif")
    got = read_window(href, Window(0, 0, 128, 128), level=1)
    np.testing.assert_array_equal(got, _level1(href))
    assert got.dtype == np.uint16


def test_a_window_ends_at_the_files_edge(tmp_path: Path) -> None:
    href = s2.averaged_band(tmp_path / "band.tif")
    got = read_window(href, Window(120, 60, 16, 8), level=1)  # 8 columns past the edge
    np.testing.assert_array_equal(got[:, :8], _level1(href)[60:68, 120:128])
    assert not got[:, 8:].any()


def test_only_the_blocks_of_a_level_holding_a_wanted_pixel_are_read(
    tmp_path: Path,
) -> None:
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    where = np.zeros((128, 128), bool)
    where[100, 5] = True  # the 64 px block at the bottom left, and no other
    got = read_window(href, Window(0, 0, 128, 128), where, level=1, blocks=blocks)
    assert list(blocks.kept) == [f"{href}|1|64|0"]
    np.testing.assert_array_equal(got[64:, :64], _level1(href)[64:, :64])
    assert not got[:64].any() and not got[:, 64:].any()


def test_the_levels_of_a_file_keep_their_own_blocks(tmp_path: Path) -> None:
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    corner = Window(0, 0, 64, 64)
    native = read_window(href, corner, blocks=blocks)
    copy = read_window(href, corner, level=1, blocks=blocks)
    assert set(blocks.kept) == {f"{href}|0|0", f"{href}|1|0|0"}
    assert not np.array_equal(native, copy)
    s2.blank(href)  # were a block read again, it would hold nothing
    np.testing.assert_array_equal(read_window(href, corner, blocks=blocks), native)
    np.testing.assert_array_equal(
        read_window(href, corner, level=1, blocks=blocks), copy
    )


def test_a_block_kept_by_read_band_serves_a_read_with_no_level(tmp_path: Path) -> None:
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 64, 64)
    on_grid = read_band(href, grid, np.ones(grid.shape, bool), blocks=blocks)
    s2.blank(href)
    np.testing.assert_array_equal(
        read_window(href, Window(0, 0, 64, 64), blocks=blocks), on_grid
    )


def test_a_file_that_declares_no_average_copies_is_refused_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    href = s2.averaged_band(tmp_path / "band.tif", declared=False)
    asked = _opens_at_a_level(monkeypatch)
    with pytest.raises(ValueError, match=r"band\.tif.*average"):
        read_window(href, Window(0, 0, 8, 8), level=1)
    assert asked == [1]
    assert read_window(href, Window(0, 0, 8, 8)).all()  # its own pixels need none


def test_a_file_with_no_such_level_is_refused_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    href = s2._tif(tmp_path / "plain.tif", np.ones((8, 8), np.uint16))
    asked = _opens_at_a_level(monkeypatch)
    with pytest.raises(ValueError, match=r"plain\.tif.*level 1"):
        read_window(href, Window(0, 0, 2, 2), level=1)
    assert asked == [1]


def test_gdals_own_declaration_counts(tmp_path: Path) -> None:
    path = tmp_path / "cog.tif"
    with rasterio.open(
        path, "w", driver="COG", width=64, height=64, count=1, dtype="uint16",
        crs=s2.CRS, transform=from_origin(s2.WEST, s2.NORTH, 10, 10),
        blocksize=16, overview_resampling="average",
    ) as dst:
        dst.write(np.full((64, 64), 4000, np.uint16), 1)
    got = read_window(str(path), Window(0, 0, 16, 16), level=1)
    np.testing.assert_array_equal(got, 4000)


def test_a_kept_block_of_the_wrong_length_is_read_again(tmp_path: Path) -> None:
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    blocks.kept[f"{href}|1|0|0"] = b"short"
    got = read_window(href, Window(0, 0, 64, 64), level=1, blocks=blocks)
    np.testing.assert_array_equal(got, _level1(href)[:64, :64])
    assert len(blocks.kept[f"{href}|1|0|0"]) == 64 * 64 * 2
```

- [ ] **Step 3: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_levels.py -q`
Expected: collection error, `cannot import name 'read_window'`.

- [ ] **Step 4: Implement in `src/ghsci/imagery/read.py`**

The open, whose order of checks the tests do not fix:

```python
def _open_at(href: str, level: int | None) -> Any:
    """``href`` as its smaller copy ``level``; with no level, as itself. A copy is read
    only from a file that says its copies are averages: any other is another raster."""
    if level is None:
        return rasterio.open(href)
    try:
        src = rasterio.open(href, overview_level=level)
    except rasterio.errors.RasterioIOError:
        # a lost connection fails here again, and is retried; a file with no such
        # copy opens, and is not
        with rasterio.open(href) as whole:
            if level >= len(whole.overviews(1)):
                raise ValueError(f"{href}: no smaller copy at level {level}") from None
        raise
    declared = src.tags().get("OVR_RESAMPLING_ALG", "")
    if not declared:
        # GDAL's own writer says it on the main image only
        with rasterio.open(href) as whole:
            declared = whole.tags(ns="IMAGE_STRUCTURE").get("OVERVIEW_RESAMPLING", "")
    if declared.upper() != "AVERAGE":
        src.close()
        raise ValueError(f"{href}: its smaller copies are not declared average")
    return src
```

- `read_with_retry` opens with `_open_at(href, level)`.
- Move the block loop of `read_band` into `_window_pixels(src, href, window, where, level, blocks) -> NDArray[Any]`, which both `read_band` (on-grid branch, `level=None`, `window = Window(col, row, grid.width, grid.height)`) and `read_window` call. One loop, not two.
- The key follows the Global Constraints. A kept block is used only when `len(kept)` equals the block's pixel count times the dtype's item size; otherwise the block is read and set again.

- [ ] **Step 5: Run the tests**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_levels.py tests/unit/test_imagery_composite.py tests/unit/test_imagery_legacy_ee.py tests/unit/test_imagery_heat_inputs.py -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add src/ghsci/imagery/read.py tests/_support/sentinel2.py tests/unit/test_imagery_levels.py tests/unit/test_imagery_composite.py
git commit -m "feat(imagery): read one file at one stored level through the block store"
```

### Task 2: the grid's corner, and which pixel a grid pixel takes

**Files:**
- Modify: `src/ghsci/imagery/read.py`, `src/ghsci/imagery/sentinel2.py`
- Modify: `tests/_support/sentinel2.py`, `tests/unit/test_imagery_levels.py`

**Interfaces:**
- Produces, in `ghsci.imagery.read`:
  - `Grid.covering(crs, bounds, res, corner: tuple[float, float] = (0.0, 0.0)) -> Grid`: aligned on `corner + n * res` each way. The default is today's behaviour.
  - `pixels_from(grid: Grid, crs: str, west: float, north: float) -> tuple[NDArray[np.int32], NDArray[np.int32]]`: for each pixel of `grid`, the row and column of the pixel it takes from a raster of `grid.res` in `crs` whose top-left corner is `(west, north)`. Not clipped: negative or past the raster's end means outside it.
- Produces, in `ghsci.imagery.sentinel2`:
  - `covering_grid(items: list[dict[str, Any]], bounds: tuple[float, float, float, float], res: float) -> Grid`: `bounds` in EPSG:4326.
  - `_lattice(item: dict[str, Any], res: float) -> tuple[str, float, float, int, int]`: the tile's CRS, corner (west, north), and height and width in pixels of `res`, from the `scl` asset's `proj:transform` and `proj:shape` (all assets of a tile share the corner). Raises `ValueError(f"{item['id']}: the scene classification has no {field}")` when either is missing.
- Produces, in `tests._support.sentinel2`: `zone33_corner() -> tuple[float, float]`: the top-left corner, in EPSG:32633, of a 600 m tile that holds the fixture's square with 100 m to spare. Transform the square's four corners; west is `floor(min x / 20) * 20 - 100`, north is `ceil(max y / 20) * 20 + 100`.

- [ ] **Step 1: Write the failing tests** (append to `tests/unit/test_imagery_levels.py`)

```python
GRID_40 = Grid(s2.CRS, s2.WEST, s2.NORTH, 40.0, 10, 10)
BOUNDS = s2.utm_box(0, 400).bounds


def _scene(name: str, west: float, north: float, crs: str = s2.CRS) -> dict[str, Any]:
    """A scene as far as a grid needs it: its CRS and its tile's corner."""
    scl = {"proj:transform": [20, 0, west, 0, -20, north], "proj:shape": [5490, 5490]}
    return {"id": name, "properties": {"proj:code": crs}, "assets": {"scl": scl}}


def test_a_grid_sits_on_the_corner_it_is_given() -> None:
    bounds = (500_005.0, 4_999_990.0, 500_390.0, 5_000_395.0)
    assert Grid.covering(s2.CRS, bounds, 40.0) == Grid(
        s2.CRS, 500_000.0, 5_000_400.0, 40.0, 10, 11
    )
    assert Grid.covering(s2.CRS, bounds, 40.0, corner=(20.0, 20.0)) == Grid(
        s2.CRS, 499_980.0, 5_000_420.0, 40.0, 11, 11
    )


def test_the_grid_takes_the_corner_most_scenes_of_its_crs_share() -> None:
    scenes = [
        _scene("a", 499_980.0, 5_100_000.0),
        _scene("b", 499_980.0, 5_100_000.0),
        _scene("c", 399_960.0, 5_100_000.0),
        _scene("x", 199_960.0, 5_100_000.0, "EPSG:32633"),
        _scene("y", 199_960.0, 5_100_000.0, "EPSG:32633"),
    ]
    grid = covering_grid(scenes, BOUNDS, 40.0)
    # (0, 0) is the commonest corner overall, (20, 0) the commonest in the grid's CRS
    assert (grid.crs, grid.west % 40, grid.north % 40) == (s2.CRS, 20.0, 0.0)
    assert grid.west <= s2.WEST and grid.north >= s2.NORTH
    at_20 = covering_grid(scenes, BOUNDS, 20.0)
    assert (at_20.west % 20, at_20.north % 20) == (0.0, 0.0)


def test_a_tie_goes_to_the_smaller_offsets_east_first() -> None:
    scenes = [
        _scene("a", 499_980.0, 5_100_000.0),  # (20, 0)
        _scene("b", 399_960.0, 5_100_020.0),  # (0, 20)
        _scene("c", 499_980.0, 5_100_020.0),  # (20, 20)
    ]
    grid = covering_grid(scenes, BOUNDS, 40.0)
    assert (grid.west % 40, grid.north % 40) == (0.0, 20.0)


def test_a_scene_without_its_corner_is_named() -> None:
    scene = _scene("S2A_bare", 399_960.0, 5_100_000.0)
    del scene["assets"]["scl"]["proj:transform"]
    with pytest.raises(ValueError, match=r"S2A_bare.*proj:transform"):
        covering_grid([scene], BOUNDS, 40.0)


def test_a_raster_on_the_grids_pixels_is_taken_by_a_slice() -> None:
    rows, cols = pixels_from(GRID_40, s2.CRS, s2.WEST - 80, s2.NORTH + 120)
    assert rows.shape == (10, 1) and cols.shape == (1, 10)
    assert rows.ravel().tolist() == list(range(3, 13))
    assert cols.ravel().tolist() == list(range(2, 12))


def test_a_raster_20_m_off_gives_the_pixel_holding_the_north_west_quarter() -> None:
    rows, cols = pixels_from(GRID_40, s2.CRS, s2.WEST - 20, s2.NORTH + 20)
    assert rows.ravel().tolist() == cols.ravel().tolist() == list(range(10))
    rows, cols = pixels_from(GRID_40, s2.CRS, s2.WEST + 20, s2.NORTH - 20)
    assert rows.ravel().tolist() == cols.ravel().tolist() == list(range(-1, 9))


def test_a_raster_of_another_zone_gives_the_pixel_holding_the_centre() -> None:
    west, north = s2.zone33_corner()
    rows, cols = pixels_from(GRID_40, "EPSG:32633", west, north)
    assert rows.shape == cols.shape == GRID_40.shape
    to33 = Transformer.from_crs(s2.CRS, "EPSG:32633", always_xy=True)
    for i, j in ((0, 0), (7, 3), (9, 9)):
        x, y = to33.transform(s2.WEST + 40 * (j + 0.5), s2.NORTH - 40 * (i + 0.5))
        assert (rows[i, j], cols[i, j]) == (int((north - y) // 40), int((x - west) // 40))
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_levels.py -q`
Expected: collection error on `pixels_from` and `covering_grid`.

- [ ] **Step 3: Implement**

- `Grid.covering`: subtract the corner before `floor` and `ceil`, add it back after.
- `pixels_from`, cached with `functools.lru_cache(maxsize=16)` (a tile's answer serves every pass), arrays `int32` and read-only:
  - same CRS as the grid: each grid pixel is sampled at the centre of its north-west quarter, `(grid.west + (j + 0.25) * res, grid.north - (i + 0.25) * res)`. Rows have shape `(height, 1)` and columns `(1, width)`. One rule covers a raster on the grid's pixels and one 20 m off.
  - another CRS: each grid pixel is sampled at its centre, moved with `pyproj.Transformer.from_crs(grid.crs, crs, always_xy=True)`. Both arrays have the grid's shape.
  - row is `floor((north - y) / res)`, column is `floor((x - west) / res)`.
- `covering_grid`: the CRS most items carry (`collections.Counter(item_crs(i) for i in items).most_common(1)[0][0]`, as `greenness.py` does today). Among the items of that CRS, count `(west % res, north % res)` from `_lattice`; take the commonest, a tie going to the smallest tuple. Then `Grid.covering(crs, transform_bounds("EPSG:4326", crs, *bounds), res, corner)`.

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_levels.py tests/unit/test_imagery_composite.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/ghsci/imagery/read.py src/ghsci/imagery/sentinel2.py tests/_support/sentinel2.py tests/unit/test_imagery_levels.py
git commit -m "feat(imagery): a grid on the corner most scenes share, and the pixel each grid pixel takes"
```

### Task 3: a pass read on its tiles' own pixels

**Files:**
- Modify: `src/ghsci/imagery/sentinel2.py`
- Modify: `tests/_support/sentinel2.py`, `tests/unit/test_imagery_composite.py`, `tests/unit/test_imagery_levels.py`

**Interfaces:**
- Consumes: `read_window`, `pixels_from`, `_lattice` (Tasks 1 and 2).
- Produces, in `ghsci.imagery.sentinel2`:
  - `index_pass_on_tiles(grid: Grid, indices: Sequence[tuple[str, str]], excluded: frozenset[int] = SCL_EXCLUDED, *, blocks: Cache | None = None) -> Callable[[list[dict[str, Any]]], Layers | None]`. Same contract as `index_pass`.
  - `_pass(grid, indices, see, read) -> Callable[[list[dict[str, Any]]], Layers | None]`, where `see(tile) -> NDArray[np.bool_]` gives the grid's pixels the tile sees clear and `read(tile, asset, new) -> NDArray[Any]` gives an asset's digital numbers on the grid, right where `new` is true.
  - `_level(item: dict[str, Any], asset: str, res: float) -> int | None`: by the level rule, from the asset's `proj:transform[0]`; `ValueError` naming the scene, the asset and both sizes for any other ratio.
  - `index_pass`: signature and results unchanged; its body becomes a call to `_pass`.
- Produces, in `tests._support.sentinel2`:
  - `_tif(path, pixels, res=10, *, west=WEST, north=NORTH, crs=CRS, copies=False) -> str`: `copies` adds the 20 m and 40 m average copies and the tag.
  - `_item(tmp, name, scl, nir, red, swir16, *, west=WEST, north=NORTH, crs=CRS)`: the scene classification is written at 20 m, from `scl[::2, ::2]` (callers give classes per 10 m pixel, constant over each 20 m pixel). `nir`, `red` and `swir16` stay at 10 m and get copies. Every asset carries `proj:transform` (`[res, 0, west, 0, -res, north]`) and `proj:shape`. `proj:code` is `crs`.
  - `clear_strip(tmp, name, west, east, nir) -> dict[str, Any]`: the `_tile` of `test_imagery_composite.py`, moved (a tile clear from 10 m column `west` to `east`, cloud elsewhere, red 0.1, datatake `"take"`).

- [ ] **Step 1: Extend the support module, and see the old tests still pass**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_composite.py tests/unit/test_imagery_heat_inputs.py tests/unit/test_imagery_legacy_ee.py tests/unit/test_greenness_loader.py tests/unit/test_urban_heat_loader.py tests/contract/test_greenness_loader_contract.py tests/contract/test_urban_heat_loader_contract.py -q`
Expected: all pass. The old reader warps the 20 m classification onto its 10 m grid by nearest pixel, so it reads the same classes.

- [ ] **Step 2: Write the failing tests** (append to `tests/unit/test_imagery_levels.py`)

```python
NDVI = [("nir", "red")]
FULL = np.ones((s2.SIZE, s2.SIZE))


@pytest.mark.parametrize(("res", "lost"), [(40.0, 2), (20.0, 2), (10.0, 8)])
def test_a_pixel_is_clear_only_when_every_class_under_it_is(
    tmp_path: Path, res: float, lost: int
) -> None:
    scl = np.full((s2.SIZE, s2.SIZE), 4)
    scl[0:2, 0:2] = 9  # one cloudy class under the 40 m pixel (0, 0)
    scl[0:2, 4:6] = 0  # one class with no data under the 40 m pixel (0, 1)
    item = s2._item(tmp_path, "S2A_m", scl, 0.5 * FULL, 0.1 * FULL, FULL)
    side = round(400 / res)
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, res, side, side)
    layers = index_pass_on_tiles(grid, NDVI)([item])
    assert layers is not None
    ((ndvi, usable),) = layers
    assert not usable[0, 0] and usable.sum() == side * side - lost
    np.testing.assert_allclose(ndvi[usable], 2 / 3, rtol=1e-3)


def test_a_pass_observes_a_pixel_once_at_40_m(tmp_path: Path) -> None:
    big = s2.clear_strip(tmp_path, "S2A_big", 0, 32, 0.5)  # 2/3
    small = s2.clear_strip(tmp_path, "S2A_small", 16, 40, 0.3)  # 1/2
    out = tmp_path / "c.tif"
    used = build_composite(
        passes([small, big]), GRID_40, index_pass_on_tiles(GRID_40, NDVI), out
    )
    assert used == 1
    with rasterio.open(out) as src:
        mean, count = src.read(1), src.read(2)
    np.testing.assert_array_equal(count, 1)
    np.testing.assert_allclose(mean[:, :8], 2 / 3, rtol=1e-3)
    np.testing.assert_allclose(mean[:, 8:], 1 / 2, rtol=1e-3)


def test_a_tile_20_m_off_lands_by_its_north_west_quarter_mask_and_values_together(
    tmp_path: Path,
) -> None:
    number = np.arange(100).reshape(10, 10)  # the tile's 40 m pixels
    k = number.repeat(4, 0).repeat(4, 1)  # on its 10 m pixels
    nir = 0.2 + 0.005 * k
    item = s2._item(
        tmp_path, "S2A_off", np.where(k == 34, 9, 4), nir, 0.1 * FULL, nir,
        west=s2.WEST - 20, north=s2.NORTH + 20,
    )
    layers = index_pass_on_tiles(GRID_40, NDVI)([item])
    assert layers is not None
    ((ndvi, usable),) = layers
    # grid pixel (i, j) takes tile pixel (i, j), the one holding its north-west quarter
    np.testing.assert_array_equal(usable, number != 34)
    want = (0.1 + 0.005 * number) / (0.3 + 0.005 * number)
    np.testing.assert_allclose(ndvi[usable], want[usable], atol=1e-4)


def test_a_tile_of_another_zone_lands_by_nearest_pixel_mask_and_values_together(
    tmp_path: Path,
) -> None:
    west, north = s2.zone33_corner()
    k = np.arange(225).reshape(15, 15).repeat(4, 0).repeat(4, 1)
    rows, cols = pixels_from(GRID_40, "EPSG:32633", west, north)
    source = rows * 15 + cols  # the tile's 40 m pixel each grid pixel takes
    cloudy = int(source[5, 5])
    nir = 0.2 + 0.002 * k
    item = s2._item(
        tmp_path, "S2A_east", np.where(k == cloudy, 9, 4), nir, np.full(k.shape, 0.1),
        nir, west=west, north=north, crs="EPSG:32633",
    )
    layers = index_pass_on_tiles(GRID_40, NDVI)([item])
    assert layers is not None
    ((ndvi, usable),) = layers
    np.testing.assert_array_equal(usable, source != cloudy)
    want = (0.1 + 0.002 * source) / (0.3 + 0.002 * source)
    np.testing.assert_allclose(ndvi[usable], want[usable], atol=1e-4)


def test_a_tile_with_no_pixel_on_the_grid_is_never_opened(tmp_path: Path) -> None:
    near = s2.clear_strip(tmp_path, "S2A_near", 0, 40, 0.5)
    far = s2._item(
        tmp_path, "S2A_far", np.full((s2.SIZE, s2.SIZE), 4), 0.3 * FULL, 0.1 * FULL,
        FULL, west=s2.WEST + 100_000,  # 100 km east
    )
    for asset in far["assets"].values():
        asset["href"] = str(tmp_path / "missing.tif")
    read = index_pass_on_tiles(GRID_40, NDVI)
    np.testing.assert_equal(read([near, far]), read([near]))


def test_past_a_tiles_edge_nothing_is_seen_and_another_tile_fills_it(
    tmp_path: Path,
) -> None:
    wide = Grid(s2.CRS, s2.WEST - 80, s2.NORTH, 40.0, 12, 10)  # 2 columns west of it
    here = s2.clear_strip(tmp_path, "S2A_here", 0, 40, 0.5)  # 2/3
    layers = index_pass_on_tiles(wide, NDVI)([here])
    assert layers is not None
    assert not layers[0][1][:, :2].any() and layers[0][1][:, 2:].all()
    left = s2._item(
        tmp_path, "S2A_left", np.full((s2.SIZE, s2.SIZE), 4), 0.3 * FULL, 0.1 * FULL,
        FULL, west=s2.WEST - 400,
    )
    left["properties"]["s2:datatake_id"] = "take"
    layers = index_pass_on_tiles(wide, NDVI)([here, left])
    assert layers is not None
    ((ndvi, usable),) = layers
    assert usable.all()
    np.testing.assert_allclose(ndvi[:, :2], 1 / 2, rtol=1e-3)
    np.testing.assert_allclose(ndvi[:, 2:], 2 / 3, rtol=1e-3)


def test_a_second_read_of_a_pass_downloads_no_block(tmp_path: Path) -> None:
    items, blocks = s2.scenes(tmp_path), s2.Blocks()
    read = index_pass_on_tiles(GRID_40, NDVI, blocks=blocks)
    first = [read([item]) for item in items]
    kept = dict(blocks.kept)
    for item in items:
        for asset in ("scl", "nir", "red"):
            s2.blank(item["assets"][asset]["href"])
    np.testing.assert_equal([read([item]) for item in items], first)
    assert blocks.kept == kept


def test_a_band_that_holds_no_such_level_is_named(tmp_path: Path) -> None:
    item = s2.clear_strip(tmp_path, "S2A_x", 0, 40, 0.5)
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, 80.0, 5, 5)
    with pytest.raises(ValueError, match=r"S2A_x.*nir.*80"):
        index_pass_on_tiles(grid, NDVI)([item])
```

- [ ] **Step 3: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_levels.py -q`
Expected: collection error on `index_pass_on_tiles`.

- [ ] **Step 4: Implement in `src/ghsci/imagery/sentinel2.py`**

`_pass` is today's `index_pass.scene`, unchanged except that `see(tile)` stands where `clear_pixels(read_onto(...), excluded)` is and `read(tile, asset, new).astype(np.float64)` where `read_band(...)` is. `index_pass` passes exactly those two expressions.

`index_pass_on_tiles` passes these. The window arithmetic is the part the tests do not fix:

```python
def index_pass_on_tiles(grid, indices, excluded=SCL_EXCLUDED, *, blocks=None):
    @lru_cache(maxsize=16)  # a tile's answer serves every pass
    def taken(lattice: tuple[str, float, float, int, int], scl_m: float):
        """Per grid pixel, its row and column in the tile's window; which grid pixels
        the tile holds; the window (tile pixels of ``grid.res``). None: it holds none."""
        crs, west, north, height, width = lattice
        rows, cols = pixels_from(grid, crs, west, north)
        inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
        if not inside.any():
            return None
        r = np.broadcast_to(rows, grid.shape)[inside]
        c = np.broadcast_to(cols, grid.shape)[inside]
        # whole classification pixels: it matters only when they are coarser (10 m)
        step = max(1, round(scl_m / grid.res))
        r0, c0 = int(r.min()) // step * step, int(c.min()) // step * step
        r1, c1 = -(-(int(r.max()) + 1) // step) * step, -(-(int(c.max()) + 1) // step) * step
        return rows - r0, cols - c0, inside, Window(c0, r0, c1 - c0, r1 - r0)

    def window_of(tile):
        scl_m = float(tile["assets"]["scl"]["proj:transform"][0])
        return taken(_lattice(tile, grid.res), scl_m), grid.res / scl_m

    def see(tile):
        seen = np.zeros(grid.shape, bool)
        found, per = window_of(tile)  # ``per``: classification pixels per grid pixel side
        if found is None:
            return seen
        rows, cols, inside, win = found
        scl = read_window(
            tile["assets"]["scl"]["href"],
            Window(*(round(v * per) for v in (win.col_off, win.row_off, win.width, win.height))),
            blocks=blocks,
        )
        clear = clear_pixels(scl, excluded)
        if per >= 1:  # every class under the pixel
            n = round(per)
            clear = clear.reshape(win.height, n, win.width, n).all(axis=(1, 3))
        else:  # the one class over it
            n = round(1 / per)
            clear = clear.repeat(n, 0).repeat(n, 1)
        seen[inside] = clear[
            np.broadcast_to(rows, grid.shape)[inside],
            np.broadcast_to(cols, grid.shape)[inside],
        ]
        return seen

    def read(tile, asset, new):
        rows, cols, _, win = window_of(tile)[0]  # ``new`` is within what ``see`` gave
        r, c = np.broadcast_to(rows, grid.shape)[new], np.broadcast_to(cols, grid.shape)[new]
        wanted = np.zeros((win.height, win.width), bool)
        wanted[r, c] = True
        dn = read_window(
            tile["assets"][asset]["href"], win, wanted,
            level=_level(tile, asset, grid.res), blocks=blocks,
        )
        # ponytail: index arrays for every tile; slices for tiles on the grid's own
        # pixels if 10 m builds ever need the speed
        out = np.zeros(grid.shape, dn.dtype)
        out[new] = dn[r, c]
        return out

    return _pass(grid, indices, see, read)
```

`_level` raises from `read`, when a band is first asked for. Nothing checks levels earlier.

- [ ] **Step 5: Run the tests**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_levels.py tests/unit/test_imagery_composite.py tests/unit/test_imagery_heat_inputs.py tests/unit/test_urban_heat_loader.py -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add src/ghsci/imagery/sentinel2.py tests/_support/sentinel2.py tests/unit/test_imagery_levels.py tests/unit/test_imagery_composite.py
git commit -m "feat(imagery): read a Sentinel-2 pass on its tiles' own pixels, with no remote warp"
```

### Task 4: the loader at 40 m

**Files:**
- Modify: `src/ghsci/loaders/builtins/greenness.py`
- Modify: `tests/unit/test_greenness_loader.py`
- Modify: `docs/architecture/specs/loaders/greenness.md`

**Interfaces:**
- Consumes: `sentinel2.covering_grid`, `sentinel2.index_pass_on_tiles`.
- Produces: `GreennessLoaderParams.resolution_m: Literal[10.0, 20.0, 40.0] = 40.0`; `greenness.REVIEWED_RECIPE_VERSION = "3"`; `greenness.RECIPE_VERSION` stays `"2"` and now belongs to `legacy_ee` alone.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_greenness_loader.py`

In `test_composite_and_observations` add:

```python
    assert d["resolution_m"] == 40.0 and d["recipe_version"] == "3"
```

Replace the body of `_blank_the_bands` (the copies would otherwise still hold the pixels, and the classification is kept now too):

```python
    for item in items:
        for asset in ("scl", "nir", "red"):
            s2.blank(item["assets"][asset]["href"])
```

`test_tiling_areas_green_adds_up` needs every area edge on a pixel edge. Its spans `(0, 150), (150, 250), (250, 400)` sit on legacy's 50 m pixels and on 10 m pixels, not on 40 m ones. Give each method its own spans and fix the docstring to match:

```python
TILING = {
    "reviewed": [(0, 160), (160, 240), (240, 400)],  # 40 m pixels
    "legacy_ee": [(0, 150), (150, 250), (250, 400)],  # legacy's 50 m pixels
}
```

Add (with `from pydantic import ValidationError` and `from ghsci.loaders.builtins import greenness`):

```python
@pytest.mark.parametrize("res", [10.0, 20.0])
def test_a_finer_pixel_still_builds(
    tmp_path: Path, setup: dict[str, Any], res: float
) -> None:
    batch = GreennessLoader().derive(
        s2.context(tmp_path, resolution_m=res), setup["upstreams"]
    )
    v, ids = _values(batch), setup["ids"]
    assert batch.details_json["resolution_m"] == res
    assert v[ids["west"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[ids["east"], "ndvi_mean"] == pytest.approx(1 / 6, abs=1e-3)


@pytest.mark.parametrize("res", [30.0, 80.0])
def test_a_pixel_size_the_scenes_do_not_hold_exactly_is_refused(
    tmp_path: Path, setup: dict[str, Any], res: float
) -> None:
    with pytest.raises(ValidationError, match="resolution_m"):
        GreennessLoader().derive(
            s2.context(tmp_path, resolution_m=res), setup["upstreams"]
        )


def test_legacy_ee_composites_keep_their_key(
    tmp_path: Path,
    setup: dict[str, Any],
    bucket: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def key(method: str, where: str) -> tuple[str, str]:
        batch = GreennessLoader().derive(
            s2.context(tmp_path / where, **METHODS[method][1]), setup["upstreams"]
        )
        composite = batch.observations[0].lineage_json["composite"]
        return composite, batch.details_json["recipe_version"]

    legacy, reviewed = key("legacy_ee", "a"), key("reviewed", "b")
    assert legacy[1] == "2" and reviewed[1] == "3"
    monkeypatch.setattr(greenness, "REVIEWED_RECIPE_VERSION", "4")
    assert key("legacy_ee", "c") == legacy
    assert key("reviewed", "d")[0] != reviewed[0]
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/unit/test_greenness_loader.py -q`
Expected: the new assertions and tests fail (`resolution_m` is 10.0, the version is "2", 30.0 is accepted).

- [ ] **Step 3: Implement in `greenness.py`**

- `resolution_m` as in Interfaces, with the docstring: "`reviewed`: composite pixel size in metres. The scenes hold exact averages at 20 and 40 m only (40 is legacy's level)."
- In `derive`, one `version = RECIPE_VERSION if legacy else REVIEWED_RECIPE_VERSION` feeds `details["recipe_version"]`, the `recipe` dict and `producer_version`.
- The `reviewed` branch: `grid = sentinel2.covering_grid(items, acquisition.bounds, p.resolution_m)`, `crs = grid.crs`, and the reader is `sentinel2.index_pass_on_tiles(grid, [("nir", "red")], blocks=blocks)`. Drop the imports this leaves unused.
- Module docstring: "per 10 m pixel" becomes 40 m, each tile read on its own pixels at the level Earth Search stores, a pixel clear only when every class under it is, `index_pass_on_tiles`.

- [ ] **Step 4: Update the loader spec** `docs/architecture/specs/loaders/greenness.md`

- Parameter row: `resolution_m` | `10` \| `20` \| `40` | `40` | — | "`reviewed`: composite pixel size. 40 m is the stored average legacy read. Not a setting."
- Section 4, step 3, rewritten to the spec's sections 1 and 2: the grid in the CRS most scenes carry, on the 40 m corner most of them share; each tile read on its own pixels at the stored level, with no remote warp; a tile 20 m off by the north-west quarter, a tile of another zone by nearest pixel, mask and bands together; a pixel clear only when every class under it is; the file must declare average copies or the step fails; the classification and the bands both go through the block store.
- Section 7: "10 m" becomes "40 m" in the Shipped row. Remove the two "Planned" rows and add one line under the table: Planetary Computer's smaller copies are not averages, so it cannot serve this read, and at 40 m a metropolitan grid is a few million pixels, so no block-wise composite is needed (design of 2026-11-16).

- [ ] **Step 5: Run the tests**

Run: `.venv/bin/python -m pytest tests/unit/test_greenness_loader.py tests/unit/test_loader_spec_parity.py tests/contract/test_greenness_loader_contract.py tests/integration/test_green_space_reapply.py tests/unit/test_imagery_legacy_ee.py tests/unit/test_legacy_ee_fixtures.py -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add src/ghsci/loaders/builtins/greenness.py tests/unit/test_greenness_loader.py docs/architecture/specs/loaders/greenness.md
git commit -m "feat(greenness): the default composite reads the stored 40 m averages"
```

### Task 5: proofs on the real catalogue, documents, PR 1

**Files:**
- Create: `tests/integration/test_green_space_40m_live.py`, `tests/perf/composite_probe.py`
- Modify: `docs/adr/0019-green-space-and-urban-heat-from-open-imagery.md`, `docs/architecture/METHODOLOGY_DECISIONS.md`, `docs/architecture/CACHING.md`, `CHANGELOG.md`, `src/ghsci/imagery/read.py` (one comment)

**Interfaces:**
- Consumes: everything above; `tests/fixtures/legacy_ee/` (`MANIFEST.json`; per city `<c>_inputs.gpkg` with layers `region` and `parks`, where `parks` is already the parks of at least 1 ha; `<c>_R-A.gpkg` layer `large_public_urban_green_space`; `<c>_R-A_lpugs_ndvi50.tif`, nodata -9999).
- Produces: `composite_probe.py`, used again in Task 8.

- [ ] **Step 1: Write the live tests** `tests/integration/test_green_space_40m_live.py`

Markers and the fixture folder as in `tests/integration/test_green_space_replica_live.py`. Two helpers, then the tests:

- `built(city: str, res: float) -> tuple[np.ndarray, Path]`, a module-scoped fixture that builds once per pair: `GreennessLoader().derive` on the fixture's region and parks (upstreams as the replica test makes them), `s2.context(folder, cache_dir=shared, resolution_m=res)`. Returns the parks' `ndvi_mean` in the order of the `parks` layer (NaN where the observation has no value) and the path of `ndvi.tif`.
- `_legacy(city: str, tmp: Path) -> tuple[np.ndarray, np.ndarray]`: legacy's own mean per park, as `legacy_ee.centre_means(copy, parks, 0.2)["ndvi"]` on a copy of the fixture raster whose -9999 is NaN, and whether the park's `aos_id` is in legacy's green parks.
- `_region(city)` is the fixture's region in EPSG:4326, `_in(region, crs)` the same polygon in a raster's CRS, and `STAC = "https://earth-search.aws.element84.com/v1"`.

```python
CITIES = ("lp", "olo", "wlg", "tll", "sdq", "cph", "jib")


@pytest.mark.parametrize("city", CITIES)
def test_the_default_is_closer_to_legacy_at_40_m_than_at_20_m(
    city: str, built: Any, tmp_path: Path
) -> None:
    legacy, legacy_green = _legacy(city, tmp_path)
    at = {res: built(city, res)[0] for res in (20.0, 40.0)}
    seen = np.isfinite(legacy) & np.isfinite(at[20.0]) & np.isfinite(at[40.0])
    gap = {res: float(np.median(np.abs(v - legacy)[seen])) for res, v in at.items()}
    flags = {res: int(((v >= 0.2) != legacy_green)[seen].sum()) for res, v in at.items()}
    print(f"{city}: {seen.sum()} parks, median gap {gap}, flags differing {flags}")
    assert gap[40.0] < gap[20.0]
    assert flags[40.0] <= flags[20.0]


def test_las_palmas_at_40_m_holds_no_surprise_against_10_m(built: Any) -> None:
    fine, coarse = built("lp", 10.0)[0], built("lp", 40.0)[0]
    seen = np.isfinite(fine) & np.isfinite(coarse)
    shift = float((coarse - fine)[seen].mean())
    flips = int(((coarse >= 0.2) != (fine >= 0.2))[seen].sum())
    print(f"lp: {seen.sum()} parks, 40 m minus 10 m {shift:+.4f}, flags changed {flips}")
    assert -0.051 <= shift <= -0.021 and flips <= 5


@pytest.mark.parametrize(
    ("city", "zones", "corners"),
    [("olo", 1, 2), ("jib", 1, 4), ("wlg", 2, 2), ("tll", 2, 2)],
)
def test_every_pixel_of_the_region_is_observed(
    city: str, zones: int, corners: int, built: Any
) -> None:
    region = _region(city)  # the fixture's region, EPSG:4326
    june = sentinel2.search(STAC, "sentinel-2-c1-l2a", region.bounds, "2025-06-01", "2025-07-01", 90.0)
    # the region still tests what it is here for
    assert len({item_crs(i) for i in june}) == zones
    assert len({tuple(v % 40 for v in sentinel2._lattice(i, 40.0)[1:3]) for i in june}) >= corners
    with rasterio.open(built(city, 40.0)[1]) as src:
        count = src.read(2)
        inside = ~geometry_mask([_in(region, src.crs)], count.shape, src.transform)
    assert count[inside].min() > 0


def test_a_live_40_m_block_is_the_mean_of_its_sixteen_pixels() -> None:
    june = sentinel2.search(STAC, "sentinel-2-c1-l2a", _region("lp").bounds, "2025-06-01", "2025-07-01", 90.0)
    scene = min(june, key=lambda i: i["properties"].get("s2:nodata_pixel_percentage", 100))
    for band in ("red", "nir"):
        href = scene["assets"][band]["href"]
        fine = read_window(href, Window(4096, 4096, 2048, 2048)).astype(np.float64)
        copy = read_window(href, Window(1024, 1024, 512, 512), level=1)
        blocks = fine.reshape(512, 4, 512, 4)
        whole = (blocks > 0).all(axis=(1, 3))  # GDAL leaves nodata out of a mean
        assert whole.mean() > 0.5
        assert np.abs(copy - blocks.mean(axis=(1, 3)))[whole].max() <= 0.5
```

- [ ] **Step 2: Run them**

Run: `GHSCI_NET_TESTS=1 .venv/bin/python -m pytest tests/integration/test_green_space_40m_live.py -s -q`
Expected: all pass, about 20 to 30 minutes on a fast link. Keep the printed lines: they are the tables of Step 4.

**If a city fails `test_the_default_is_closer_to_legacy_at_40_m_than_at_20_m`: stop.** The spec sends that city, with its printed numbers, to the owner before merge. Do not change the rule, the mask or the grid to make it pass.

- [ ] **Step 3: Write `tests/perf/composite_probe.py` and run proofs 7 and 9**

A script, not a test:

```
composite_probe.py green REGION [--res 40] [--year 2025]
composite_probe.py heat  REGION [--start 2025-06-01] [--end 2025-07-01]
```

- `REGION` is a fixture city code or a file GeoPandas reads. Output: one JSON line with `mode`, `region`, `res`, `scenes`, `grid` (width, height), `seconds`, `blocks`, `wire_mb`, `sha256`.
- `green` runs `GreennessLoader().derive` with empty `open_space` and `raster_grid` upstreams, `resolution_m=res` and a new temporary `cache_dir` (a cold run). It times `ghsci.imagery.composite.build_composite` alone, by wrapping it. It wraps `ghsci.imagery.read.block_store` so every key set is recorded, and afterwards sums, for each key, the size the file records for that block: `src.get_tag_item(f"BLOCK_SIZE_{col // block_width}_{row // block_height}", "TIFF", bidx=1)` on the file opened at the key's level. That is the bytes on the wire.
- `heat` calls the shared code as `urban_heat.py` does, with no store: `Grid.covering(crs, bounds, 10.0)` in the scenes' commonest CRS, then `build_composite(sentinel2.passes(items), grid, sentinel2.index_pass(grid, [("nir", "red"), ("swir16", "nir")], SCL_EXCLUDED | {6}), out, layers=2, reads=sentinel2.MAX_READS)`.
- `sha256` is of `src.read().tobytes()` of the composite.
- It imports only names that exist on `main` today, so it runs against the base commit too.

Proof 7 (urban heat does not move). The base is a worktree of the commit this branch started from:

```bash
git worktree add ../ghsci-base "$(git merge-base HEAD main)"
PYTHONPATH=../ghsci-base/src:. .venv/bin/python tests/perf/composite_probe.py heat tll
PYTHONPATH=src:. .venv/bin/python tests/perf/composite_probe.py heat tll
```

Expected: the two `sha256` are equal. Tallinn has tiles of two zones, so both the block path and the warp are read. Write the base commit's sha into the PR body: Task 8 needs the same base again.

Proof 9, bytes. Make the two regions once (Turin's municipality is about 130 km², Rome's about 1,290 km²; check before buffering):

```bash
.venv/bin/python -c "import osmnx as ox; g = ox.geocode_to_gdf('Torino, Italy'); g.to_crs(g.estimate_utm_crs()).buffer(1600).to_crs(4326).to_file('/tmp/turin.gpkg')"
```

For each of `lp`, `/tmp/turin.gpkg` and Rome, in the same hour: `green REGION --res 10` with `PYTHONPATH=../ghsci-base/src:.` (today's code), then `green REGION --res 40` on the branch. Expected for Las Palmas and Turin: `wire_mb` at 40 m is at most a fifth of the 10 m run's. Rome is recorded with no bar. Keep every JSON line, with the link speed of the hour.

- [ ] **Step 4: Write the documents**

- `METHODOLOGY_DECISIONS.md`, the section "Green space is the annual mean NDVI of every clear Sentinel-2 observation": what we do now says 40 m, each tile on its own pixels, the all-classes rule and the two rules for tiles off the grid. Why 40 m: it is the level legacy read, the owner's decision of 2026-11-16, with the table of Step 2 (seven cities, 20 m against 40 m) and the Las Palmas line against 10 m. Correct the line on legacy's grid: legacy took one 40 m value every 50 m, and coverage weights over every 40 m pixel are the fix. State what stays different from legacy (cloud mask, buffered extent).
- ADR 0019: "10 m pixels with coverage-weighted means" becomes 40 m, with a note dated 2026-11-16 naming the design.
- `CACHING.md`, the block store section: the key with its level, the classification kept too, no remote warp for green, urban heat still on the old path until its own design. Keep the 10 m figures for Chivasso and Florence and put Step 3's lines beside them.
- `CHANGELOG.md`, under "Unreleased", one line in the file's voice: the green index now reads 40 m averages, the level legacy used; a first run downloads about a tenth of what it did (give Turin's measured megabytes); green values move (parks about -0.03, small parks more, one to three parks per city change their green flag) and land closer to legacy; a project's next run rebuilds green once; `legacy_ee` projects are untouched.
- `src/ghsci/imagery/read.py`: the comment on `_BLOCK_STORE_BYTES` says "1.2 GB a city-year at 10 m on one tile". Restate it with the 40 m size measured in Step 3, and say the 10 m figure now applies to urban heat.

- [ ] **Step 5: Gates**

Run: `make test-fast && make lint && make type-check`
Expected: all pass.

- [ ] **Step 6: Commit, review, open the PR**

```bash
git add tests/integration/test_green_space_40m_live.py tests/perf/composite_probe.py docs/adr/0019-green-space-and-urban-heat-from-open-imagery.md docs/architecture/METHODOLOGY_DECISIONS.md docs/architecture/CACHING.md CHANGELOG.md src/ghsci/imagery/read.py docs/superpowers/specs/2026-11-16-green-index-40m-design.md docs/superpowers/plans/2026-11-16-green-index-40m.md
git commit -m "docs(greenness): 40 m proofs, method notes and changelog"
git worktree remove ../ghsci-base
```

Run `/codex:adversarial-review`, fix what it finds with a regression test each, then open the PR with the proof tables in its body. Stop there: merging is the owner's word.

---

# PR 2: keep every read busy

Cut `perf/imagery-busy-reads` from `main` after PR 1 is merged. Before any change, record the base digests for Task 8:

```bash
PYTHONPATH=src:. .venv/bin/python tests/perf/composite_probe.py green lp
PYTHONPATH=src:. .venv/bin/python tests/perf/composite_probe.py green tll
PYTHONPATH=src:. .venv/bin/python tests/perf/composite_probe.py heat tll
```

### Task 6: finished passes wait their turn

**Files:**
- Modify: `src/ghsci/imagery/composite.py`
- Modify: `tests/unit/test_imagery_composite.py`

**Interfaces:**
- Produces: `_concurrent_reads(pixels: int, reads: int, layers: int = 1) -> int`. `build_composite` keeps its signature.

- [ ] **Step 1: Write the failing tests**

Replace `test_a_slow_scene_holds_back_what_is_read_next` and `test_a_larger_grid_reads_fewer_scenes_at_once`:

```python
ONE_PIXEL = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 1, 1)


def _one(value: float) -> list[Any]:
    return [(np.array([[value]]), np.array([[True]]))]


def test_a_slow_pass_does_not_stop_the_others_and_only_so_many_wait(
    tmp_path: Path,
) -> None:
    started: list[int] = []
    third_done = threading.Event()
    seen_by_third: list[int] = []

    def scene(i: int) -> list[Any]:
        started.append(i)
        if i == 0:
            assert third_done.wait(5)  # slow until pass 3 has been read
        if i == 3:
            time.sleep(0.05)
            seen_by_third.extend(started)
            third_done.set()
        return _one(float(i))

    build_composite(list(range(6)), ONE_PIXEL, scene, tmp_path / "c.tif", reads=2)
    assert 4 not in seen_by_third  # 2 being read and 2 waiting: no fifth


def test_passes_finished_out_of_order_give_the_same_bytes(tmp_path: Path) -> None:
    values = [0.1, 0.7, 1e-9, 0.3, 0.2, 0.9, 1e-7, 0.5]

    def late_first(i: int) -> list[Any]:
        time.sleep(0.02 * (len(values) - i))
        return _one(values[i])

    build_composite(range(8), ONE_PIXEL, late_first, tmp_path / "busy.tif", reads=4)
    build_composite(
        range(8), ONE_PIXEL, lambda i: _one(values[i]), tmp_path / "one.tif", reads=1
    )
    with rasterio.open(tmp_path / "busy.tif") as a, rasterio.open(tmp_path / "one.tif") as b:
        assert a.read().tobytes() == b.read().tobytes()


def test_a_failed_pass_stops_the_passes_not_yet_started(tmp_path: Path) -> None:
    started: list[int] = []

    def scene(i: int) -> list[Any]:
        started.append(i)
        time.sleep(0.05 if i == 0 else 0.3)
        if i == 0:
            raise OSError("no connection")
        return _one(1.0)

    with pytest.raises(OSError, match="no connection"):
        build_composite(list(range(8)), ONE_PIXEL, scene, tmp_path / "c.tif", reads=2)
    assert 3 not in started


def test_a_larger_grid_reads_fewer_passes_at_once() -> None:
    assert composite._concurrent_reads(2_000_000, 32) == 32
    assert composite._concurrent_reads(30_000_000, 32) == 4
    assert composite._concurrent_reads(30_000_000, 32, layers=2) == 3
    assert composite._concurrent_reads(10_000_000_000, 32) == 1
    assert composite._concurrent_reads(2_000_000, composite.DEFAULT_READS) == 6
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_composite.py -q`
Expected: the first fails on `assert third_done.wait(5)` after 5 s, the third on `3 not in started`, the fourth on the `layers` argument. The second passes already: it guards the order, which must not change.

- [ ] **Step 3: Implement in `composite.py`**

- `window = _concurrent_reads(pixels, reads, layers)` passes are read at once, and as many more may be read and waiting: the queue of futures is drained from its head when it holds `2 * window`, not `window`. Passes are still added in the order of `items`.
- Memory rule: a pass being read peaks at 62 bytes a pixel, one waiting holds 9 a pixel for each layer, so `_concurrent_reads` divides the budget by `(_BYTES_PER_PIXEL + 9 * layers) * pixels`. Name the 9.
- When adding a pass raises, cancel what has not started before leaving the pool: `pool.shutdown(wait=False, cancel_futures=True)`, then re-raise.
- Rewrite the comment in the loop and the docstring of `_concurrent_reads` to the new rule. Its figures become: 32 passes up to about 380 km² at 10 m and 6,000 km² at 40 m (one layer).

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_composite.py tests/unit/test_imagery_levels.py tests/unit/test_imagery_heat_inputs.py tests/unit/test_greenness_loader.py tests/unit/test_urban_heat_loader.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/ghsci/imagery/composite.py tests/unit/test_imagery_composite.py
git commit -m "perf(imagery): a slow pass no longer stops the passes behind it"
```

### Task 7: a pass reads its files together

**Files:**
- Modify: `src/ghsci/imagery/sentinel2.py`
- Modify: `tests/unit/test_imagery_levels.py`

**Interfaces:**
- Consumes: `_pass` (Task 3). No signature changes.

- [ ] **Step 1: Write the failing tests**

```python
def _together(monkeypatch: pytest.MonkeyPatch, wanted: Callable[..., bool]) -> None:
    """Every read ``wanted`` waits for one other: read one after the other, they time out."""
    gate = threading.Barrier(2, timeout=5)
    real = sentinel2.read_window

    def read(href: str, *args: Any, **kwargs: Any) -> Any:
        if wanted(href, kwargs):
            gate.wait()
        return real(href, *args, **kwargs)

    monkeypatch.setattr(sentinel2, "read_window", read)


def test_the_bands_of_a_tile_are_read_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tile = s2.clear_strip(tmp_path, "S2A_t", 0, 40, 0.5)
    _together(monkeypatch, lambda href, kwargs: kwargs.get("level") is not None)
    assert index_pass_on_tiles(GRID_40, NDVI)([tile]) is not None


def test_the_classifications_of_a_pass_are_read_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = s2.clear_strip(tmp_path, "S2A_big", 0, 32, 0.5)
    small = s2.clear_strip(tmp_path, "S2A_small", 16, 40, 0.3)
    _together(monkeypatch, lambda href, kwargs: href.endswith("_scl.tif"))
    assert index_pass_on_tiles(GRID_40, NDVI)([small, big]) is not None
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_levels.py -q -k together`
Expected: both fail with `threading.BrokenBarrierError` after 5 s.

- [ ] **Step 3: Implement in `_pass`**

One `concurrent.futures.ThreadPoolExecutor` per pass, opened at the top of `scene` and closed when the pass is done, with `max_workers=max(len(tiles), len(assets))`. `see` is mapped over the pass's tiles on it; for each tile, `read` is mapped over its assets on it. The order of results is the order of the inputs, so nothing else changes. `index_pass` and `index_pass_on_tiles` both get it, being the same skeleton.

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m pytest tests/unit/test_imagery_levels.py tests/unit/test_imagery_composite.py tests/unit/test_imagery_heat_inputs.py tests/unit/test_greenness_loader.py tests/unit/test_urban_heat_loader.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/ghsci/imagery/sentinel2.py tests/unit/test_imagery_levels.py
git commit -m "perf(imagery): a pass reads its bands and its classifications together"
```

### Task 8: proofs 7, 8 and 9, documents, PR 2

**Files:**
- Modify: `docs/architecture/CACHING.md`, `CHANGELOG.md`, `docs/architecture/specs/loaders/greenness.md` (only if section 4 describes the read order)

- [ ] **Step 1: Nothing moved (proofs 7 and 8)**

Run the three probe commands from the top of this PR again, on the branch.
Expected: each `sha256` equals the one recorded before the change.

- [ ] **Step 2: Speed (proof 9)**

Recreate the base worktree at the sha PR 1's body records (`git worktree add ../ghsci-base <sha>`), and remove it when done. In one hour, for `lp` and `/tmp/turin.gpkg`: `green REGION --res 10` against that base (as in Task 5, Step 3), then `green REGION --res 40` on this branch. Expected: the 40 m `seconds` are at most 40 % of the 10 m run's. Rome the same way, recorded with no bar. Then Turin once more at 40 m with `sentinel2.MAX_READS` set to 16 and to 64 for the run: the spec keeps 32 "measured again after change 3", so record the three timings; change the constant only if another value wins by more than the run-to-run spread, and say so in the PR.

**If a bar is missed: stop and bring the numbers to the owner.** Do not thin passes or add a source to reach it; the spec rules both out.

- [ ] **Step 3: Write the documents**

- `CACHING.md`: the timings of Step 2 beside PR 1's, with the link speed, and the new waiting rule in one sentence.
- `CHANGELOG.md`, under "Unreleased": the green index and urban heat read their images in parallel within a pass and no longer wait on a slow pass; values are unchanged; give the measured before and after for Turin.

- [ ] **Step 4: Gates**

Run: `make test-fast && make lint && make type-check`
Expected: all pass.

- [ ] **Step 5: Commit, review, open the PR**

```bash
git add docs/architecture/CACHING.md CHANGELOG.md
git commit -m "docs(imagery): timings of the busy reads"
```

Run `/codex:adversarial-review`, fix what it finds with a regression test each, then open the PR with the digests and timings in its body. Stop there: merging is the owner's word.

---

## Calls made in this plan

The spec left these to the builder. They are settled here so every task agrees.

- The old reader stays as `index_pass` for urban heat, and the new one is its sibling `index_pass_on_tiles`. Both run on one skeleton (`_pass`), so PR 2's parallel reads reach urban heat too, with no value changed. Heat's own design deletes the old pair.
- A tile's pixels reach the grid by index arrays (`pixels_from`), one mechanism for a tile on the grid, one 20 m off and one of another zone. No GDAL warp, in memory or remote.
- A band block is wanted when a tile pixel in it feeds a grid pixel still unseen. That is exact, not the bounding box the spec allows.
- The band's pixel size and the tile's corner both come from `proj:transform`. `gsd` is not read.
- `resolution_m` is a `Literal[10.0, 20.0, 40.0]`, so 30 or 80 fail at validation with the allowed values.
- As many finished passes may wait as are read at once, and the memory rule counts 62 + 9 × layers bytes a pixel.
- The pool for a pass's own reads lives in the pass and holds one thread per tile or per band, whichever is more.
- Proofs 5 and 8 use the fixture regions that really have the property: Olomouc and Djibouti for several 40 m corners, Wellington and Tallinn for two UTM zones. The spec's proof 5 was corrected to say so on 2026-11-16.

## Changed while building PR 1 (2026-11-16)

Where the build left this plan, and why. The code and the PR are the record; this keeps the plan from contradicting them.

- **Proof 1, decided by the owner.** Olomouc broke the flag rule by one park on the 0.2 line (`aos_id` 821, half lake). The owner accepted 40 m: the gap rule stays per city, and the flags are counted over the seven cities together (10 against 12). The live test and the spec say so.
- `resolution_m` is a `float` with a validator, not a `Literal`: `mypy --strict` rejects float members of `Literal`. 30 or 80 still fail at validation.
- `pixels_from` has no module cache. `index_pass_on_tiles` keeps a tile's answer for the build, and a module cache would hold full-grid index arrays after it.
- `_pass` reads a pass's assets in sorted order, so a pass that cannot be read fails on the same band every run.
- `_level` names the scene and the asset when a band has no `proj:transform`.
- The base commit for proofs 7 and 9 was an export of `96524718` (`git archive`), not a second worktree.
- `composite_probe.py` also prints `store_mb`, the size of the block store.
- Rome at 10 m was not run (about 40 GB by Turin's rate). Rome at 40 m is recorded.

## Changed while building PR 2 (2026-11-17)

- Task 6, Step 2: the test of a failed pass passes on the untouched code (a queue of one window never submits the fourth pass). It was seen to fail once the queue held two windows, and to pass once the failure cancelled what had not started.
- Task 7 also takes PR 1's deferred item: passes that first ask for a tile together work out its pixel mapping once (a lock, and a test).
- Not planned: `clear_pixels` looks classes up in a table. Reading a pass's classifications together raised one pass's peak memory at 40 m from 71 to 106 bytes a grid pixel, because `np.isin` takes eleven bytes per classification pixel; the table takes one, and the peak is 71 again.
- The base commit for the proofs was an export (`git archive`), as in PR 1.
- Proof 9, Las Palmas: the 40 m build takes 10.5 to 11.6 s, and the 10 m build 22.5 to 37.1 s over three runs in the hour, so 31 % to 47 %. The 40 % bar is met in two pairs of three. Nothing was thinned or added to reach it; the numbers went to the owner. Turin is at 19 %.
- Rome at 40 m took 149 and 189 s on PR 1's code, not the 483 s measured on 2026-11-16. Rome at 10 m is still not run.
- From the review of the branch: the tests of the waiting cap and of the adding order could not fail and were rewritten; and a cancelled run read every pass of its composite, because `raise_if_aborted` was asked in the pool's threads, which do not see the run's probe. It is asked by the building thread now. Older than this branch, fixed here.
- Not planned, after the owner asked for more speed (2026-11-17): the reading threads are kept for the build, a row of missing blocks is one read, and the threads fit the open-file limit, which the process raises first. The last is a fix: with 256 files allowed (a macOS shell) the branch's build of Turin did not finish. A rectangle of blocks in one read was tried and dropped: Rome took 189 to 201 s against 108 to 126 s. They are a third PR: the second was merged while they were being measured.
- Proof 9, Las Palmas, taken again on that code: 20 %, 29 % and 33 % of the 10 m time in three pairs (51.5, 34.7, 36.5 s, then 10.5, 9.9, 11.9 s). Under the bar in each.
- Measured and left for heat's own design: a two-layer pass (urban heat) peaks at 87 bytes a pixel and holds 18 once read, so a pass being read and one waiting take 105 bytes where the rule counts 80.
