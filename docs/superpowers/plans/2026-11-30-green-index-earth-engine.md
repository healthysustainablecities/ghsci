# Green index from Earth Engine, on demand — Implementation Plan (step 1)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the Earth Engine route to the green index (`legacy_ee`, `legacy_ee_scl`), with `reviewed` still the default, and delete the open-data imitation of Earth Engine.

**Architecture:** One shared Earth Engine client (`ghsci.imagery.earth_engine_client`) reads a server credential and turns an `ee.Image` into a GeoTIFF on a given grid. Green's recipe (`ghsci.imagery.green_ee`) builds legacy's expression with either mask, on legacy's 50 m grid. `GreennessLoader` picks the route by `method` in one place; the open-data route is untouched and the two never import each other.

**Tech Stack:** Python 3.12, pydantic / pydantic-settings, `earthengine-api` (new), rasterio, numpy, pytest.

**Spec:** `docs/superpowers/specs/2026-11-30-green-index-earth-engine-design.md`

## Global Constraints

- Run everything with `/Users/rschifan/Desktop/projects/ghsci/.venv/bin/python` (written `$PY` below) and `PYTHONPATH=src:.` from the worktree root.
- `reviewed` stays the default in this plan. The default flip and the move of every project are step 2 (end of this file), not built here.
- Method values: `reviewed`, `legacy_ee`, `legacy_ee_scl`. English labels, in that order: `Open data (no Google)`, `Legacy (Earth Engine)`, `Legacy, better cloud mask (Earth Engine)`.
- Server settings follow `GHSCI_<section>__<field>`: `GHSCI_EARTH_ENGINE__PROJECT`, `GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE`.
- The key file's contents never appear in logs, run details, exceptions or API dumps. The path and the project id may.
- No silent fallback between routes: a project runs the method its settings name or the step fails naming the cause.
- No year- or date-based rule anywhere in green's code.
- The Earth Engine modules import nothing from the open-data modules (`sentinel2`, `composite`, `read`, `zonal`), and those import nothing from them.
- `earthengine-api` at its latest release; never pin pandas below 3; `mypy --strict src/ghsci` stays clean; ruff clean.
- Stage explicit paths only; never `git add -A`. No push, no PR without the owner's words.
- The unmerged branch `feat/heat-legacy-replica` edits `legacy_ee.py`, `greenness.py` and `green_space.py` and adds its own `ghsci.imagery.earth_engine` (an imitation). Nothing on main uses `legacy_ee` besides green, so Task 3 deletes it; whoever merges second resolves the conflict, keeping heat's rules with heat.

## Review Focus

1. **No credential on the server** with an Earth Engine method chosen: the run's greenness step fails with a message naming `GHSCI_EARTH_ENGINE__PROJECT` / `__SERVICE_ACCOUNT_KEY_FILE`, earlier observations stay current. Test in Task 3.
2. **A new or reprocessed scene** in Earth Engine: the source identity changes and the composite is rebuilt; an identical re-apply downloads nothing. Test in Task 3.
3. **A project with no metric CRS set** (`metric_crs=None`): the grid falls back to the local UTM zone, as `resolve_metric_crs` does today. Test in Task 2.
4. **Earth Engine refuses the request** (too large, quota, timeout): the error reaches the run unchanged in meaning, never retried forever. Test in Task 1.
5. **The key's contents leaking** through an exception or `repr` of the settings. Test in Task 1.

---

### Task 1: Earth Engine server settings and client

**Files:**
- Modify: `src/ghsci/settings/deployment.py` (new `EarthEngineSettings`, field `earth_engine` on `DeploymentConfig`)
- Modify: `.env.example` (an "Earth Engine" block with both lines commented out and a two-line explanation)
- Modify: `pyproject.toml`, `uv.lock` (add `earthengine-api`, latest)
- Create: `src/ghsci/imagery/earth_engine_client.py`
- Test: `tests/unit/test_earth_engine_client.py`

**Interfaces:**
- Produces:
  - `class EarthEngineSettings(BaseModel)`: `project: str | None = None`, `service_account_key_file: Path | None = None`.
  - `class EarthEngineUnavailable(RuntimeError)`.
  - `def connect() -> None`: idempotent per process; reads `DeploymentConfig().earth_engine`; raises `EarthEngineUnavailable` when either value is missing or the file does not exist; otherwise `ee.Initialize(credentials=ee.ServiceAccountCredentials(None, key_file=...), project=...)` once.
  - `def info(obj: Any) -> Any`: `connect()` then `obj.getInfo()`, transient errors retried with `ghsci.retrying.retry_transient` and `ghsci.imagery.read.READ_RETRY`.
  - `def geotiff(image: Any, crs: str, transform: tuple[float, float, float, float, float, float], width: int, height: int, dest: Path) -> None`: `connect()`, then one pixel request on that grid (GeoTIFF), written to `dest`; transient errors retried as `info`; a refusal (HTTP 400/429 after retries, `ee.EEException`) raised as `EarthEngineUnavailable` with Earth Engine's message.

- [ ] **Step 1: Write the failing tests**

```python
def test_settings_read_the_earth_engine_section(monkeypatch):
    monkeypatch.setenv("GHSCI_EARTH_ENGINE__PROJECT", "p")
    monkeypatch.setenv("GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE", "/k.json")
    cfg = DeploymentConfig()
    assert cfg.earth_engine.project == "p"
    assert cfg.earth_engine.service_account_key_file == Path("/k.json")

def test_no_credential_names_the_settings(monkeypatch):      # Review Focus 1
    _settings(monkeypatch, project=None, key=None)
    with pytest.raises(EarthEngineUnavailable, match="GHSCI_EARTH_ENGINE__PROJECT"):
        earth_engine_client.connect()

def test_connect_initialises_once(monkeypatch, tmp_path):
    calls = _fake_ee(monkeypatch)            # records ee.Initialize calls
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    earth_engine_client.connect(); earth_engine_client.connect()
    assert calls == [("p",)]

def test_the_key_never_shows(monkeypatch, tmp_path):          # Review Focus 5
    key = _key_file(tmp_path, private_key="SECRET-123")
    _fake_ee(monkeypatch, initialise_raises=RuntimeError("bad key"))
    _settings(monkeypatch, project="p", key=key)
    with pytest.raises(EarthEngineUnavailable) as err:
        earth_engine_client.connect()
    assert "SECRET-123" not in str(err.value)
    assert "SECRET-123" not in repr(DeploymentConfig())

def test_a_refused_request_is_named_not_retried_forever(monkeypatch, tmp_path):  # Review Focus 4
    attempts = _fake_pixels(monkeypatch, status=400, text="Total request size must be less than or equal to 50331648 bytes")
    with pytest.raises(EarthEngineUnavailable, match="request size"):
        earth_engine_client.geotiff(object(), "EPSG:32628", (50, 0, 0, 0, -50, 0), 10, 10, tmp_path / "x.tif")
    assert attempts() <= READ_RETRY.max_attempts   # use the policy's own attempt count field
```

The helpers (`_settings`, `_key_file`, `_fake_ee`, `_fake_pixels`) live in the test file; `connect()` resets per test through a module-level flag the tests clear (or `monkeypatch.setattr(earth_engine_client, "_connected", False)`).

- [ ] **Step 2: Run and see them fail**

Run: `PYTHONPATH=src:. $PY -m pytest tests/unit/test_earth_engine_client.py -q`
Expected: FAIL, `ModuleNotFoundError: ghsci.imagery.earth_engine_client` / no `earth_engine` field.

- [ ] **Step 3: Add the dependency** — `uv add earthengine-api` (latest), check `uv.lock` changed only for it and its own dependencies.

- [ ] **Step 4: Implement `EarthEngineSettings`, the `earth_engine` field, and `earth_engine_client`** as in Interfaces. `geotiff` uses `ee.data.computePixels` with `fileFormat="GEO_TIFF"` and a `grid` of `crsCode` + `affineTransform` + `dimensions` (or `getDownloadURL` + httpx; builder's call, per the spec).

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH=src:. $PY -m pytest tests/unit/test_earth_engine_client.py tests/unit/config -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/ghsci/settings/deployment.py .env.example pyproject.toml uv.lock src/ghsci/imagery/earth_engine_client.py tests/unit/test_earth_engine_client.py
git commit -m "feat(imagery): one Earth Engine client, on a server credential"
```

---

### Task 2: Green's Earth Engine recipe

**Files:**
- Create: `src/ghsci/imagery/scl.py` (moves `SCL_EXCLUDED` out of `composite.py`; `composite.py` re-imports it from there)
- Create: `src/ghsci/imagery/green_ee.py`
- Modify: `src/ghsci/imagery/composite.py` (import `SCL_EXCLUDED` from `scl`; drop the docstring's pointer to `legacy_ee`)
- Test: `tests/unit/test_imagery_green_ee.py`

**Interfaces:**
- Consumes: Task 1's `earth_engine_client.info`, `earth_engine_client.geotiff`.
- Produces (all in `green_ee`):
  - `RESOLUTION_M = 50.0`, `COLLECTION = "COPERNICUS/S2_SR_HARMONIZED"`, `SEARCH_BUFFER_M = 1600.0`, `RECIPE_VERSION = "ee-1"`.
  - `Mask = Literal["qa60", "scl"]`; `MASK_OF_METHOD: dict[str, Mask] = {"legacy_ee": "qa60", "legacy_ee_scl": "scl"}`.
  - `grid(region, crs) -> Grid`, `inside(region, g) -> NDArray[bool]`, `centre_means(composite: Path, geometries, threshold) -> dict[str, NDArray]`: moved verbatim from `legacy_ee.py`.
  - `search_bounds(region_4326: BaseGeometry, crs: str) -> tuple[float, float, float, float]`: EPSG:4326 bounds of `region` buffered by `SEARCH_BUFFER_M` in `crs`.
  - `scene_ids(year: int, bounds: tuple[float, ...], max_cloud_pct: float) -> list[str]`: sorted `PRODUCT_ID`s of the filtered collection (via `info`).
  - `build(year: int, region_metric: BaseGeometry, g: Grid, mask: Mask, bounds: tuple[float, ...], max_cloud_pct: float, dest: Path) -> None`: writes a 2-band float32 GeoTIFF on `g`: band 1 NDVI mean, band 2 clear-observation count; NaN in band 1 outside `inside(region_metric, g)` and where Earth Engine has no value.
- The expression (both masks): `ImageCollection(COLLECTION).filterBounds(Geometry.Rectangle(bounds)).filterDate(f"{year}-01-01", f"{year + 1}-01-01").filter(Filter.lt("CLOUDY_PIXEL_PERCENTAGE", max_cloud_pct))`, each image masked (`qa60`: `QA60` bits 10 and 11 both 0; `scl`: `SCL` not in `SCL_EXCLUDED`), `.divide(10000)`, `normalizedDifference(["B8", "B4"])`; then `mean()` and `count()` as the two bands, `unmask(-9999)` before download (converted to NaN after).

- [ ] **Step 1: Write the failing tests**

```python
def test_search_bounds_buffer_the_region_by_1600_m():
    box = shapely.box(-15.45, 28.10, -15.40, 28.15)
    w, s, e, n = green_ee.search_bounds(box, "EPSG:32628")
    assert w < -15.45 - 0.014 and e > -15.40 + 0.014      # 1,600 m ≈ 0.0163° of longitude at 28° N
    assert s < 28.10 - 0.014 and n > 28.15 + 0.014

def test_build_keeps_the_region_and_both_bands(monkeypatch, tmp_path):
    monkeypatch.setattr(earth_engine_client, "geotiff", _fake_geotiff(ndvi=0.5, count=7))
    g = green_ee.grid(REGION_METRIC, "EPSG:32628")
    green_ee.build(2025, REGION_METRIC, g, "qa60", BOUNDS, 90.0, tmp_path / "ndvi.tif")
    ndvi, count = _read(tmp_path / "ndvi.tif")
    inside = green_ee.inside(REGION_METRIC, g)
    assert np.all(ndvi[inside] == 0.5) and np.isnan(ndvi[~inside]).all()
    assert np.all(count[inside] == 7)

def test_the_two_masks_build_different_expressions(monkeypatch):
    seen = _capture_images(monkeypatch)   # fake geotiff storing image.serialize()
    for mask in ("qa60", "scl"):
        green_ee.build(2025, REGION_METRIC, GRID, mask, BOUNDS, 90.0, TMP / f"{mask}.tif")
    assert "QA60" in seen["qa60"] and "SCL" not in seen["qa60"]
    assert "SCL" in seen["scl"] and "QA60" not in seen["scl"]

def test_no_metric_crs_uses_the_local_utm_zone():                    # Review Focus 3
    crs = resolve_metric_crs(REGION_4326, None)
    assert green_ee.grid(reproject(REGION_4326, src_crs="EPSG:4326", dst_crs=crs), crs).res == 50.0
```

If the installed `earthengine-api` refuses to build expressions before `ee.Initialize`, `test_the_two_masks_build_different_expressions` moves to Task 5's live file; ledger it as a Ruling.

- [ ] **Step 2: Run and see them fail**

Run: `PYTHONPATH=src:. $PY -m pytest tests/unit/test_imagery_green_ee.py -q`
Expected: FAIL, `ModuleNotFoundError: ghsci.imagery.green_ee`.

- [ ] **Step 3: Implement `scl.py`, `green_ee.py`, and the `composite.py` import** per Interfaces. Do not delete `legacy_ee.py` yet (Task 3 does).

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src:. $PY -m pytest tests/unit/test_imagery_green_ee.py tests/unit -q -k "imagery or composite or green"`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/ghsci/imagery/scl.py src/ghsci/imagery/green_ee.py src/ghsci/imagery/composite.py tests/unit/test_imagery_green_ee.py
git commit -m "feat(imagery): green's yearly NDVI as legacy's Earth Engine expression, either mask"
```

---

### Task 3: Settings, resolver and the loader's Earth Engine route; delete the imitation

**Files:**
- Modify: `src/ghsci/settings/green_space.py` (three values, `reviewed` default, labels, help text)
- Modify: `src/ghsci/orchestration/resolver/apply_resolution.py:~740` (`legacy = green.method in ("legacy_ee", "legacy_ee_scl")`)
- Modify: `src/ghsci/loaders/builtins/greenness.py` (params `method` Literal of three; route dispatch; module docstring)
- Modify: `src/ghsci/i18n/app/es.json`, `src/ghsci/i18n/app/es.review.json` (keys `schema.GreenSpaceConfig.method.option.{reviewed,legacy_ee,legacy_ee_scl}`; `es.review.json` marks new/changed ones `draft`)
- Modify: `tests/fixtures/project_config_schema_baseline.json` (regenerate with the command in `tests/unit/config/test_schema_baseline_parity.py`)
- Delete: `src/ghsci/imagery/legacy_ee.py`, `tests/unit/test_imagery_legacy_ee.py`, `tests/integration/test_green_space_replica_live.py`, and the `classi*` / `fake_bucket` helpers in `tests/_support/sentinel2.py` once nothing uses them
- Modify tests: `tests/unit/test_greenness_loader.py`, `tests/unit/test_green_space_resolution.py`, `tests/unit/test_app_vocabulary.py`, `tests/contract/test_greenness_loader_contract.py` (where they name `legacy_ee` internals)

**Interfaces:**
- Consumes: Task 1 (`EarthEngineUnavailable`), Task 2 (`green_ee.*`).
- Produces:
  - `GreennessLoaderParams.method: Literal["reviewed", "legacy_ee", "legacy_ee_scl"] = "reviewed"`.
  - `resolve_runtime_params`: for an Earth Engine method, `acquisition_bounds = green_ee.search_bounds(region, resolve_metric_crs(region, p.metric_crs))`; for `reviewed`, unchanged.
  - `resolve_source_with_context`: for an Earth Engine method, `ResolvedSource(source_key=f"{green_ee.COLLECTION}/{p.year}", provider="earth_engine", source_uri="earthengine.googleapis.com", identity_sha256=tagged_digest("ee_scenes", ids), metadata={"scene_ids": ids})` with `ids = green_ee.scene_ids(...)`; `reviewed` unchanged.
  - `derive`: `reviewed` → today's path unchanged; Earth Engine → `green_ee.grid` on the projected region, cache key `canonical_digest({"recipe": green_ee.RECIPE_VERSION, "method", "region": wkb_hex, "grid", "scenes": ids})`, build through `ac.get_or_build_cached` with `green_ee.build`, zonal stats with `green_ee.centre_means`. Details: `method`, `collection`, `year`, `recipe_version`, `scenes_found`, `scene_ids`, `crs`, `resolution_m`, `composite_cache`, and `request_s` (seconds the Earth Engine build took; absent on a cache hit). The shared tail (targets, observations, `_clear_median`, `_nothing_found`) is used by both routes.

- [ ] **Step 1: Write / change the failing tests**

```python
# test_green_space_resolution.py
def test_the_default_is_still_open_data():
    assert GreenSpaceConfig().method == "reviewed"

@pytest.mark.parametrize("method", ["legacy_ee", "legacy_ee_scl"])
def test_earth_engine_methods_read_the_region_only_on_the_project_grid(method):
    params = _params(GreenSpaceConfig(method=method))
    assert params["method"] == method
    assert params["acquisition_region_record_ref"] == REGION_SOURCE_RECORD_REF

# test_app_vocabulary.py (existing test, new expectation)
assert ui == {"advanced": True, "enumNames": ["Open data (no Google)", "Réplica", "Legacy, better cloud mask (Earth Engine)"]}

# test_greenness_loader.py — Earth Engine route with green_ee.scene_ids / green_ee.build faked
def test_earth_engine_route_writes_legacys_observations(tmp_path, setup, fake_ee): ...
    # open spaces get ndvi_mean / ndvi_valid_share / ndvi_green; region gets green_share

def test_a_new_scene_rebuilds_and_the_same_list_reuses(tmp_path, setup, fake_ee):   # Review Focus 2
    first = _derive_ee(tmp_path / "a", fake_ee, ids=["S2A_x"])
    again = _derive_ee(tmp_path / "a", fake_ee, ids=["S2A_x"])
    changed = _derive_ee(tmp_path / "a", fake_ee, ids=["S2A_x", "S2B_y"])
    assert fake_ee.builds == 2 and again.details_json["composite_cache"] == "hit"

def test_no_credential_fails_the_step_by_name(tmp_path, setup, monkeypatch):        # Review Focus 1
    monkeypatch.setattr(earth_engine_client, "connect", _raise(EarthEngineUnavailable("GHSCI_EARTH_ENGINE__PROJECT is not set")))
    with pytest.raises(EarthEngineUnavailable, match="GHSCI_EARTH_ENGINE__PROJECT"):
        GreennessLoader.resolve_source_with_context(_ee_params("legacy_ee"), cache_catalog_path=None, cache_enabled=False, source_update_mode=...)

def test_the_routes_import_nothing_from_each_other():
    # import-graph check: green_ee / earth_engine_client import no ghsci.imagery.{sentinel2,composite,read,zonal}, and vice versa
```

The existing `METHODS` parametrisation (custom areas add up, cloudy region, etc.) keeps `reviewed` and swaps its `legacy_ee` entry for the faked Earth Engine route with `green_ee.centre_means`; the `bucket` fixture goes. `test_legacy_ee_composites_keep_their_key` becomes "the Earth Engine composite's key ignores `REVIEWED_RECIPE_VERSION`".

- [ ] **Step 2: Run and see them fail**

Run: `PYTHONPATH=src:. $PY -m pytest tests/unit/test_green_space_resolution.py tests/unit/test_greenness_loader.py tests/unit/test_app_vocabulary.py -q`
Expected: FAIL on the new method value and the new route.

- [ ] **Step 3: Implement settings, resolver, loader params, dispatch** per Interfaces; delete `legacy_ee.py` and the replica's tests and helpers; update `es.json` / `es.review.json`; regenerate the schema baseline.

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src:. $PY -m pytest tests/unit tests/contract -q -k "green or imagery or vocabulary or schema or resolution"` then `make test-unit` and `$PY -m mypy --strict src/ghsci` and `$PY -m ruff check src tests`
Expected: all PASS / clean.

- [ ] **Step 5: Commit**

```bash
git add src/ghsci/settings/green_space.py src/ghsci/orchestration/resolver/apply_resolution.py src/ghsci/loaders/builtins/greenness.py src/ghsci/i18n/app/es.json src/ghsci/i18n/app/es.review.json tests/fixtures/project_config_schema_baseline.json tests/unit/test_greenness_loader.py tests/unit/test_green_space_resolution.py tests/unit/test_app_vocabulary.py tests/contract/test_greenness_loader_contract.py tests/_support/sentinel2.py
git rm src/ghsci/imagery/legacy_ee.py tests/unit/test_imagery_legacy_ee.py tests/integration/test_green_space_replica_live.py
git commit -m "feat(green): the Earth Engine route, chosen in Settings; the open-data imitation goes"
```

---

### Task 4: Live proof against legacy's seven runs

**Files:**
- Create: `tests/integration/test_green_space_earth_engine_live.py`

**Interfaces:**
- Consumes: Task 3's loader; fixtures `tests/fixtures/legacy_ee/{city}_inputs.gpkg`, `{city}_R-A.gpkg`, `{city}_R-A_lpugs_ndvi50.tif`, `MANIFEST.json`.

- [ ] **Step 1: Write the test**

```python
pytestmark = [pytest.mark.network, pytest.mark.skipif(
    not os.environ.get("GHSCI_EARTH_ENGINE__PROJECT"),
    reason="asks Earth Engine; set GHSCI_EARTH_ENGINE__PROJECT and __SERVICE_ACCOUNT_KEY_FILE")]

@pytest.mark.parametrize("city", ["lp", "olo", "wlg", "tll", "sdq", "cph", "jib"])
def test_earth_engine_gives_legacys_raster_and_parks(city, tmp_path):
    batch, tif = _run(city, tmp_path, method="legacy_ee", year=2025)
    assert _green_parks(batch) == set(_lpugs(city).aos_id)
    ref, ours = _read_ref(city), _read_band1(tif)
    seen = (ref != -9999) & np.isfinite(ours)
    assert seen.sum() / (ref != -9999).sum() > 0.999
    assert np.mean(np.abs(ours - ref)[seen] < 1e-6) > 0.999

def test_the_better_mask_runs_and_differs(tmp_path):
    a = _read_band1(_run("lp", tmp_path / "a", method="legacy_ee", year=2025)[1])
    b = _read_band1(_run("lp", tmp_path / "b", method="legacy_ee_scl", year=2025)[1])
    assert np.nanmax(np.abs(a - b)) > 0.01
```

The `_run` helper builds upstreams as the deleted replica test did (region, parks as `open_space`, empty `raster_grid`) with `s2.context(tmp_path, method=..., metric_crs=f"EPSG:{srid}", year=2025)`.

- [ ] **Step 2: Run it with the credential**

Run: `set -a; source /Users/rschifan/Desktop/projects/ghsci/.env; set +a; PYTHONPATH=src:. $PY -m pytest tests/integration/test_green_space_earth_engine_live.py -q`
Expected: 8 passed. Without the credential in `.env`: 8 skipped — then stop and ask the owner for it; do not mark the task complete on skips.

- [ ] **Step 3: Commit**

```bash
git add tests/integration/test_green_space_earth_engine_live.py
git commit -m "test(green): Earth Engine gives legacy's raster and parks in the seven cities"
```

---

### Task 5: Documents

**Files:**
- Create: `docs/adr/0022-green-index-from-earth-engine.md` (status Accepted 2026-11-30, decider Rossano; supersedes ADR 0019 decision 1 and two "Rejected" bullets, for green only; the evidence table and the two-step delivery from the spec)
- Modify: `docs/adr/0019-green-space-and-urban-heat-from-open-imagery.md` (one line under Status: green superseded in part by ADR 0022)
- Modify: `docs/architecture/specs/loaders/greenness.md`, `docs/architecture/METHODOLOGY_DECISIONS.md` (green entries ~2247–2340), `docs/architecture/CONFIGURATION_REFERENCE.md` (the `earth_engine` section and the three `method` values), `docs/architecture/CACHING.md` (green's Earth Engine key), `CHANGELOG.md`

- [ ] **Step 1: Write the documents.** Each says what the spec says, nothing more; the help text and labels match Task 3's.
- [ ] **Step 2: Check links and the docs tests**

Run: `PYTHONPATH=src:. $PY -m pytest tests -q -k "doc or adr or changelog or configuration_reference"`
Expected: PASS (or no tests selected, then note it).

- [ ] **Step 3: Commit**

```bash
git add docs/adr/0022-green-index-from-earth-engine.md docs/adr/0019-green-space-and-urban-heat-from-open-imagery.md docs/architecture/specs/loaders/greenness.md docs/architecture/METHODOLOGY_DECISIONS.md docs/architecture/CONFIGURATION_REFERENCE.md docs/architecture/CACHING.md CHANGELOG.md
git commit -m "docs(green): ADR 0022, the Earth Engine route and its setting"
```

---

## Step 2 (separate change, not in this plan's execution)

Once the production server and CI have the Earth Engine credential:

1. `GreenSpaceConfig.method` default → `legacy_ee` (and `GreennessLoaderParams.method`); label order unchanged; regenerate the schema baseline.
2. A one-time data migration rewriting `green_space.method` from `reviewed` to `legacy_ee` in every project's **draft** (owner's decision: all projects). Not a read-time rule in `normalize_draft`: snapshots keep reading as the `reviewed` they ran. Test: a draft moves, a snapshot read through `project_config_from_stored_json` still says `reviewed`.
3. The built-in Las Palmas example's fixture refreshed through example-drift detection.
4. CHANGELOG and ADR 0022 status line.

It gets its own short plan when the credential is in place.
