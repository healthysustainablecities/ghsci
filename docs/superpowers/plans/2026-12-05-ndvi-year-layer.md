# Raster layers as loaders, stages 0 and 1 (value pins, then green) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pin today's green and heat values on synthetic scenes, then move the year's NDVI composite out of `GreennessLoader` into a layer loader of its own, `ndvi_year`, that `GreennessLoader` reads as an upstream.

**Architecture:** A layer loader is an ordinary loader on `NetworkLoader`'s pattern: it builds a GeoTIFF with a `meta.json` in the per-project durable store, declares it a required artifact, and emits one sentinel feature that points to it. The shared part lives in `ghsci/imagery/layers.py`. `GreennessLoader` keeps only zonal statistics and its own arithmetic. One orchestrator branch changes so that an optional loader blocked by a failed upstream does not fail the run.

**Tech Stack:** Python 3.12, DuckDB, rasterio, pytest; SvelteKit for the three frontend tables.

**Spec:** `docs/superpowers/specs/2026-12-03-sources-and-indices-design.md` (eleventh version, approved 2026-12-05). Executors read it first: sections 1, 2, 3, "Costs" and "Gates".

**Scope:** Stages 0 and 1 of the spec, two pull requests. Stage 2 (heat) gets its own plan once stage 1 is merged, written against `layers.py` as built. Stages 3 and 4 each need a short design first (spec, "Delivery").

## Global Constraints

- No rule by which a value is computed changes. Same readers, same scene order, same key material: `canonical_digest({"recipe": version} [| {"method", "region"} for legacy_ee] | {"grid": grid.__dict__, "scenes": scene_ids})`, with `RECIPE_VERSION = "2"` and `REVIEWED_RECIPE_VERSION = "3"`.
- Every sentinel attribute is in the form JSON gives back: lists, not tuples; no NaN. Geometry through `ghsci.loaders.builtins._geometry.wkb_hex`.
- Credits do not change: `catalog/attribution.py` `_REGISTERED_SLOTS` is not edited.
- No phase implementation version bump (spec, "Deploy with no run in flight").
- `import duckdb` only under `src/ghsci/storage/duckdb/` (lint rule TID251).
- Loader specification files change in the same pull request as the loader (`tests/unit/test_loader_spec_parity.py`).
- Run Python as `PYTHONPATH=src:. /Users/rschifan/Desktop/projects/ghsci/.venv/bin/python -m pytest …`.
- Stage explicit paths, never `git add -A`. No push and no pull request without the owner's word.
- Names fixed here: role, feature type and source slot `ndvi_year`; class `NdviYearLoader` in `src/ghsci/loaders/builtins/ndvi_year.py`; shared module `src/ghsci/imagery/layers.py`.

## Review Focus

1. A run that finds the layer must write the same sentinel as the run that built it, or green recomputes on every run. Test in Task 2 (`test_a_found_layer_writes_the_sentinel_of_the_built_one`).
2. A year with no scene: the sentinel has no path, and green retires its observations and does not fail. Tests in Tasks 3 and 4.
3. An imagery outage must end "partial" with earlier values kept, not "failed". Test in Task 5 (the existing outage test, with `ndvi_year` in the chain).
4. A layer file removed from disk is rebuilt before green reads it. Test in Task 5 (`test_a_removed_layer_file_is_rebuilt_and_green_runs_again`).
5. A project prepared before the split must read as out of date, not break: `loader_settings_identities` must not raise on the new role (test in Task 5, `test_settings_identities_name_the_layer`). That test does not prove the "out of date" label itself; Task 8, Step 2 checks it on a real project before the run.

---

# Stage 0: pin the values (pull request 1, branch `test/imagery-value-pins`)

### Task 1: Pins for green (both methods) and heat

**Files:**
- Create: `tests/unit/test_imagery_value_pins.py`
- Create: `tests/fixtures/imagery/value_pins.json`
- Modify: `tests/_support/sentinel2.py` (helpers, end of file)
- Modify: `tests/unit/test_greenness_loader.py`, `tests/unit/test_urban_heat_loader.py` (their `setup` bodies and green's `bucket` body move to `tests/_support/sentinel2.py` as `green_setup(tmp_path, monkeypatch)`, `heat_setup(tmp_path, monkeypatch)`, `legacy_bucket(monkeypatch)`; the fixtures stay as one-line wrappers. `tests/unit/test_imagery_legacy_ee.py` has another `bucket`, returning a dict: leave it.)

**Interfaces:**
- Produces, in `tests/_support/sentinel2.py`:
  - `run_green(tmp_path: Path, upstreams: dict[str, Any], **params: Any) -> CuratedWriteBatch`: today `GreennessLoader().derive(context(tmp_path, **params), upstreams)`. Stage 1 changes only this body.
  - `run_heat(tmp_path: Path, upstreams: dict[str, Any], **params: Any) -> CuratedWriteBatch`: the same for `UrbanHeatLoader`. Stage 2 changes only this body.
  - `pinned(batch: CuratedWriteBatch, upstreams: dict[str, Any]) -> dict[str, Any]`: `{"observations": {"<source_record_ref>/<attribute_key>": [value_numeric_or_text, unit, quality_flag, lineage_json]}, "retired": [[type, key], …], "details": {…}, "artifacts": [sorted root_path.name of each required artifact]}`, keys sorted. Without a cache catalog an artifact's folder is named by its key's first 16 characters, so `artifacts` pins the composite keys; heat's lineage holds only the season, so this is the only pin of heat's keys. The feature's `source_record_ref` is looked up in the upstreams' `applied["features"]` (ids are random per run).

- [ ] **Step 1: Write the test**

```python
CASES = {
    "green_reviewed": ("green", {}),
    "green_legacy_ee": ("green", {"method": "legacy_ee", "metric_crs": s2.CRS}),
    "heat": ("heat", {"season": "fixed", "season_start_month": 6,
                      "scale_m": 200.0, "metric_crs": s2.CRS}),
}
GREEN_DETAILS = ("method", "year", "scenes_found", "crs", "resolution_m", "scene_ids",
                 "scenes_with_clear_pixels", "scenes_without_cloud_mask",
                 "clear_observations_median", "outcome")
HEAT_DETAILS = ("hot_season", "landsat_scene_ids", "sentinel2_scene_ids",
                "sentinel2_scenes_with_clear_pixels")

@pytest.mark.parametrize("case", list(CASES))
def test_values_are_the_pinned_ones(case, tmp_path, monkeypatch, bucket):
    got = _run(case, tmp_path, monkeypatch)        # pinned(...) with details cut to the tuple above
    if os.environ.get("GHSCI_WRITE_PINS"):
        _write(case, got); pytest.skip("pins written")
    want = json.loads(PINS.read_text())[case]
    assert got["observations"].keys() == want["observations"].keys()
    for key, (value, *rest) in want["observations"].items():
        seen, *seen_rest = got["observations"][key]
        assert seen_rest == rest, key
        assert seen == (pytest.approx(value, rel=1e-12, abs=1e-12)
                        if isinstance(value, float) else value), key
    assert got["retired"] == want["retired"] and got["details"] == want["details"]
    assert got["artifacts"] == want["artifacts"]
```

`_run` calls `s2.green_setup` (and `s2.legacy_bucket` for the legacy case) or `s2.heat_setup`, then `s2.run_green` / `s2.run_heat`. The tolerance is `1e-12`, not zero, so that the pins hold on the CI's platform (Linux) as on the developer's (macOS arm64). That is not proven: the values pass through float32 composites. If CI disagrees at `1e-12`, stop and report the size of the difference to the owner; do not loosen the tolerance alone. Green's lineage (`composite` key) and `artifacts` are compared exactly: they prove the key material did not move.

In stage 1 the green cases' `artifacts` are taken from the layer loader's batch (the composite moves there), by the same rule: `pinned` takes an optional `artifacts_from: CuratedWriteBatch`, and Task 4 adds `run_green_with_layer(...) -> tuple[CuratedWriteBatch, CuratedWriteBatch]` (layer batch, green batch), which `run_green` wraps. A layer's folder name is still `key[:16]`, so the pinned names do not change.

- [ ] **Step 2: Write the pins and check them in**

Run: `GHSCI_WRITE_PINS=1 PYTHONPATH=src:. .venv/bin/python -m pytest tests/unit/test_imagery_value_pins.py -q` then the same without the variable.
Expected: first 3 skipped, then 3 passed. The second run uses other temporary folders, so its passing shows no pinned field depends on a path; if one does, leave that field out of `pinned` and say which in the test's docstring. Open the JSON: `green_reviewed` holds 9 observations, `heat` 20 and two retired scopes (`grid_cell/shdi`, `grid_cell/imr`).

- [ ] **Step 3: Prove a pin can fail**

Change `ndvi_threshold` default to 0.7 locally, run, expect `green_reviewed` FAIL (first on `open_space_1/ndvi_green`: 2/3 is under 0.7); revert.

- [ ] **Step 4: Lint, type-check, commit**

```bash
make lint && make type-check
git add tests/unit/test_imagery_value_pins.py tests/fixtures/imagery/value_pins.json tests/_support/sentinel2.py tests/unit/test_greenness_loader.py tests/unit/test_urban_heat_loader.py
git commit -m "test(imagery): pin every green and heat observation on synthetic scenes"
```

---

# Stage 1: green (pull request 2, branch `feat/ndvi-year-layer`, from main after stage 0)

`tests/fixtures/imagery/value_pins.json` is not edited in this stage. That is the gate.

### Task 2: `ghsci/imagery/layers.py`

**Files:**
- Create: `src/ghsci/imagery/layers.py`
- Test: `tests/unit/test_imagery_layers.py`

**Interfaces:**
- Consumes: `ghsci.loaders._artifact_cache` (`get_or_build_cached`, `durable_base`, `required_artifact`, `CacheBuildResult`), `ghsci.loaders.builtins._feature_ids.feature_id_for`, `ghsci.loaders.builtins._geometry.wkb_hex`.
- Produces:

```python
META_NAME = "meta.json"

def build_layer(
    ctx: LoaderContext, *, namespace: str, key: str, tif: str,
    meta: dict[str, Any],                       # known before the build: bands, grid, layer_key, scene_ids
    build: Callable[[Path], dict[str, Any]],    # writes staging/tif, returns the facts only a build knows
    artifact_kind: str, producer: str, producer_version: str,
    input_manifest: dict[str, Any],
) -> CacheBuildResult
# lands at durable_base(ctx, namespace, tier=2) / key[:16], members [tif, META_NAME],
# force=ctx.force_refresh; meta.json = meta | build(staging) | {"size_bytes": <tif size>}

def layer_sentinel(
    ctx: LoaderContext, *, feature_type_id: FeatureTypeId, type_slug: str,
    geometry: BaseGeometry, cached: CacheBuildResult | None, tif: str,
    run: dict[str, Any],                        # facts of this run: period, method, scenes_found, reason
) -> FeatureWrite
# attributes = NO_LAYER | (meta.json of cached, plus {"path": str(root/tif)}) | run
# NO_LAYER = {"path": None, "grid": None, "layer_key": None, "size_bytes": None}
# id = feature_id_for(feature_type_id, ctx.source_id, type_slug); source_record_ref = type_slug

def layer_artifact(cached: CacheBuildResult, tif: str) -> RequiredArtifact   # members [tif, META_NAME]

@dataclass(frozen=True)
class Layer:
    meta: dict[str, Any]                        # the sentinel's attributes
    @property
    def path(self) -> Path | None
    @property
    def key(self) -> str | None                 # meta["layer_key"]
    def band(self, name: str) -> np.ndarray     # by position of name in meta["bands"]
    def count(self, name: str) -> np.ndarray    # band f"{name}_count"
    @classmethod
    def from_upstream(cls, result: LoaderRunResult, type_slug: str) -> Layer
    # exactly one feature of type_slug in result.applied["features"], else ValueError naming the role
```

- [ ] **Step 1: Write the failing tests** (`tests/unit/test_imagery_layers.py`, with `s2.context(tmp_path)` and a `build` that writes a 2-band 4x4 float32 GeoTIFF and returns `{"scenes_with_clear_pixels": 2}`)

```python
def test_a_built_layer_keeps_its_facts_beside_the_file(tmp_path):
    cached = _build(tmp_path)
    meta = json.loads((cached.root_path / "meta.json").read_text())
    assert meta["scenes_with_clear_pixels"] == 2 and meta["bands"] == ["ndvi", "ndvi_count"]
    assert meta["size_bytes"] == (cached.root_path / "x.tif").stat().st_size

def test_a_found_layer_writes_the_sentinel_of_the_built_one(tmp_path):
    ctx = s2.context(tmp_path)        # one context: s2.context draws a new source_id per call, and the id derives from it
    first, again = _sentinel(ctx), _sentinel(ctx)                # second build must not be called
    assert again.attributes_json == first.attributes_json
    assert again.id == first.id and again.geometry_wkb_hex == first.geometry_wkb_hex

def test_sentinel_attributes_are_what_json_gives_back(tmp_path):
    attrs = _sentinel(tmp_path).attributes_json
    assert json.loads(json.dumps(attrs)) == attrs

def test_no_layer_gives_a_sentinel_without_a_file(tmp_path):
    attrs = _sentinel(tmp_path, cached=None, run={"reason": "no_scenes", "period": ["2025-01-01", "2026-01-01"]}).attributes_json
    assert attrs["path"] is None and attrs["grid"] is None and attrs["layer_key"] is None
    assert attrs["reason"] == "no_scenes"

def test_a_layer_is_read_back_by_band_name(tmp_path):
    layer = Layer.from_upstream(s2.upstream("x", [_row(_sentinel(tmp_path))]), "x_type")
    assert layer.band("ndvi").shape == (4, 4) and layer.count("ndvi").dtype.kind in "iuf"
    assert layer.key == KEY

def test_an_upstream_without_its_sentinel_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="x_type"):
        Layer.from_upstream(s2.upstream("x", []), "x_type")
```

- [ ] **Step 2: Run, expect FAIL** (`ModuleNotFoundError: ghsci.imagery.layers`)
- [ ] **Step 3: Implement the interface above.** `build_layer` wraps `build` so that `meta.json` is written inside the staging folder before promotion, as `network.py` does at its `(staging / "meta.json").write_text(...)`.
- [ ] **Step 4: Run, expect 6 passed; `make lint && make type-check`**
- [ ] **Step 5: Commit** `feat(imagery): a stored raster layer with its sentinel feature`

### Task 3: `NdviYearLoader`

**Files:**
- Create: `src/ghsci/loaders/builtins/ndvi_year.py`
- Create: `docs/architecture/specs/loaders/ndvi_year.md` (from `docs/architecture/specs/SPEC_TEMPLATE.md`)
- Create: `tests/unit/test_ndvi_year_loader.py`
- Modify: `tests/unit/test_loader_spec_parity.py:46-58` (add `NdviYearLoader` to `BUILTIN_LOADERS`)
- Modify: `tests/_support/sentinel2.py` (`run_ndvi_year`)

**Interfaces:**
- Consumes: Task 2's `build_layer`, `layer_sentinel`, `layer_artifact`.
- Produces:

```python
RECIPE_VERSION = "2"; REVIEWED_RECIPE_VERSION = "3"     # moved from greenness.py, values unchanged
LAYER_TYPE = "ndvi_year"; TIF = "ndvi.tif"; BANDS = ["ndvi", "ndvi_count"]

class NdviYearLoaderParams(BaseModel):   # extra="forbid", frozen; fields moved verbatim from GreennessLoaderParams:
    method, metric_crs, year, acquisition_region_record_ref, acquisition_bounds,
    stac_url, collection, max_scene_cloud_pct, resolution_m (+ its validator)
    feature_type_id: FeatureTypeId

@source_loader(provider="derived", integration_role="ndvi_year", upstream_loaders=["region"],
               transformation_steps=["derive"], standardized_contract="raster_v1",
               produces_feature_types=["ndvi_year"], parameters=NdviYearLoaderParams,
               expectation_set=<its own ExpectationSet subclass, one feature expected,
               modelled on NetworkLoader's>, required=False)
class NdviYearLoader:
    resolve_runtime_params, resolve_source_with_context    # moved verbatim from GreennessLoader
    def derive(self, ctx, upstreams) -> CuratedWriteBatch
```

- `tests/_support/sentinel2.py`:
  - `ndvi_year_context(tmp_path, *, cache_dir=None, cache_catalog_path=None, **params) -> LoaderContext`: `context(...)` with a fixed `feature_type_id` added. Tests that need `force_refresh`, `source_update_mode` or `cache_enabled` apply `model_copy(update=…)` to it, as today's tests do to `context`.
  - `layer_upstream(batch: CuratedWriteBatch) -> LoaderRunResult`: `upstream("ndvi_year", [<FeatureRow made from the batch's one FeatureWrite>])`.
  - `run_ndvi_year(tmp_path, upstreams, **params) -> LoaderRunResult`: `layer_upstream(NdviYearLoader().derive(ndvi_year_context(tmp_path, **params), upstreams))`.

`derive` is lines 255-345 of today's `greenness.py`, moved: the scene source, `legacy` branch, grid, key, `build` closure. Differences, all of them:
- the cache call is `build_layer(ctx, namespace="ndvi_year", key=key, tif=TIF, meta={"bands": BANDS, "grid": grid.__dict__, "layer_key": key, "scene_ids": scene_ids}, build=…, artifact_kind="sentinel2_annual_ndvi", producer="ghsci.loaders.ndvi_year", producer_version=version, input_manifest={"scene_ids": scene_ids, "grid": grid.__dict__})`;
- `build` returns `{"scenes_with_clear_pixels": n, "scenes_without_cloud_mask": sorted(without_mask)}` (the list is empty for `reviewed`);
- the batch is `CuratedWriteBatch(features=[layer_sentinel(..., geometry=acquisition, run={"period": [f"{year}-01-01", f"{year + 1}-01-01"], "method": p.method, "scenes_found": len(items)})], required_artifacts=[layer_artifact(cached, TIF)], details_json={method, stac_url, collection, year, recipe_version, scenes_found, composite_cache: cached.outcome, outcome: "ok"})`;
- with no item: the same batch with `cached=None`, `run` plus `{"reason": "no_scenes", "scene_ids": []}`, no required artifact, `outcome: "no_scenes"`. Never an empty feature list.

- [ ] **Step 1: Move the composite tests.** From `tests/unit/test_greenness_loader.py` to `tests/unit/test_ndvi_year_loader.py`, calling `NdviYearLoader().derive(s2.ndvi_year_context(...), {"region": …})`. They test the composite, so where one asserts observations today, the assertion becomes one on the raster or the sentinel:

| Test | Today asserts | In the layer's file asserts |
|---|---|---|
| `test_the_composite_is_reused_until_the_scene_list_changes` | `_values` equal across runs | `ndvi.tif` bytes equal across runs; `composite_cache`, `scene_ids` as today |
| `test_another_project_reads_the_images_the_first_downloaded` | `_values` equal | `ndvi.tif` bytes equal |
| `test_a_repaired_composite_reads_the_images_already_kept` | `_values` equal | `ndvi.tif` bytes equal |
| `test_a_forced_redownload_goes_back_to_the_files` | `outcome == "no_clear_pixel"` | sentinel `scenes_with_clear_pixels == 0`, layer `outcome == "ok"` |
| `test_a_store_that_cannot_open_costs_the_run_nothing` | as written | unchanged apart from the call |
| `test_caching_off_keeps_no_images` | `.observations` non-empty | sentinel `path` exists |
| `test_a_reused_run_keeps_the_composite` | required artifacts | unchanged apart from the call (members now `ndvi.tif`, `meta.json`) |
| `test_a_finer_pixel_still_builds` | cell values | sentinel `grid["res"] == res` and the raster's mean over each half (2/3 west, 1/6 east) |
| `test_a_pixel_size_the_scenes_do_not_hold_exactly_is_refused` | `ValidationError` | unchanged apart from the params model |
| `test_legacy_ee_composites_keep_their_key` | the key | unchanged apart from the call |

and the search-body assertions of `test_composite_and_observations`. The green file keeps one test of `no_clear_pixel` (scenes with no clear pixel: green returns that outcome and retires). Add:

```python
def test_the_sentinel_points_to_the_composite(tmp_path, setup):
    batch = NdviYearLoader().derive(_ctx(tmp_path), {"region": setup["upstreams"]["region"]})
    (f,) = batch.features
    a = f.attributes_json
    assert f.type_slug == "ndvi_year" and Path(a["path"]).name == "ndvi.tif" and Path(a["path"]).exists()
    assert a["bands"] == ["ndvi", "ndvi_count"] and a["period"] == ["2025-01-01", "2026-01-01"]
    assert a["method"] == "reviewed" and a["scene_ids"] == ["S2A_a", "S2B_b"]
    assert a["scenes_found"] == 2 and a["scenes_with_clear_pixels"] == 2
    assert a["grid"]["res"] == 40.0 and a["grid"]["crs"] == s2.CRS
    assert shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)).equals(s2.utm_box(0, 400))
    assert {m.member_name for r in batch.required_artifacts for m in r.members} == {"ndvi.tif", "meta.json"}

def test_a_found_composite_gives_the_same_sentinel(tmp_path, setup):     # incl. scenes_with_clear_pixels
    first, again = (_derive(tmp_path, setup) for _ in range(2))
    assert again.details_json["composite_cache"] == "hit"
    assert again.features[0].attributes_json == first.features[0].attributes_json

def test_no_scene_still_gives_one_sentinel(tmp_path, setup):
    setup["items"].clear()
    batch = _derive(tmp_path, setup)
    (f,) = batch.features
    assert f.attributes_json["path"] is None and f.attributes_json["reason"] == "no_scenes"
    assert f.attributes_json["period"] == ["2025-01-01", "2026-01-01"] and not batch.required_artifacts

def test_legacy_names_the_cloud_masks_it_lacked(tmp_path, setup, bucket):
    a = _derive(tmp_path, setup, method="legacy_ee", metric_crs=s2.CRS).features[0].attributes_json
    assert a["method"] == "legacy_ee" and isinstance(a["scenes_without_cloud_mask"], list)
```

- [ ] **Step 2: Run, expect FAIL** (no module `ndvi_year`)
- [ ] **Step 3: Implement `ndvi_year.py`** as above. Leave `greenness.py` untouched in this task (it still builds its own composite; Task 4 removes that).
- [ ] **Step 4: Write `docs/architecture/specs/loaders/ndvi_year.md`** from the template; add the loader to `BUILTIN_LOADERS`.
- [ ] **Step 5: Run** `pytest tests/unit/test_ndvi_year_loader.py tests/unit/test_loader_spec_parity.py -q`, expect all passed; `make lint && make type-check`
- [ ] **Step 6: Commit** `feat(loaders): the year's NDVI is a layer loader, ndvi_year`

### Task 4: `GreennessLoader` only extracts

**Files:**
- Modify: `src/ghsci/loaders/builtins/greenness.py`
- Modify: `docs/architecture/specs/loaders/greenness.md`
- Modify: `tests/_support/sentinel2.py` (`run_green` body, `green_context`)
- Modify: `tests/unit/test_greenness_loader.py`, `tests/unit/test_imagery_legacy_ee.py:169-191`, `tests/contract/test_greenness_loader_contract.py`
- Modify: `tests/perf/composite_probe.py:128-131`, `tests/integration/test_green_space_40m_live.py:81-82`, `tests/integration/test_green_space_replica_live.py:54-58`, `tests/integration/test_urban_heat_40m_live.py:281-284` (each calls `GreennessLoader().derive(s2.context(...))` with layer parameters: each becomes `NdviYearLoader` through `s2.ndvi_year_context`, then green through `s2.green_context` with `s2.layer_upstream`. The live ones are skipped without network: after the edit, run them once with network and report.)

**Tasks 4 and 5 are one commit and one review.** After this task the loader requires an upstream the resolver and provisioning do not yet know, so the integration tests are red until Task 5 is done. Task 4's own step 6 passes; nothing is committed before Task 5, Step 6.

**Interfaces:**
- Consumes: `Layer.from_upstream(upstreams["ndvi_year"], "ndvi_year")`; `s2.run_ndvi_year`.
- Produces: `GreennessLoaderParams` with exactly `ndvi_threshold` and `region_record_ref`; `upstream_loaders=["region", "raster_grid", "open_space", "ndvi_year"]`, `optional_upstream_loaders=["custom_areas"]` unchanged.

What `derive` becomes:
- `layer = Layer.from_upstream(...)`; `legacy = layer.meta["method"] == "legacy_ee"`; `year = int(layer.meta["period"][0][:4])`.
- `details = {"method", "year", "scenes_found"}` from the sentinel; with `layer.path is None` return `_nothing_found(details, "no_scenes")`.
- then `details |= {"crs": grid["crs"], "resolution_m": grid["res"], "scene_ids", "scenes_with_clear_pixels", **({"scenes_without_cloud_mask": …} if legacy else {})}` from the sentinel. (`scenes_with_clear_pixels` is now present on every run; before, only on a run that built.)
- zonal statistics, the no-clear-pixel rule, `obs` and the loop: unchanged, with `composite = layer.path` and `lineage_json={"year": year, "composite": layer.key[:16]}`.
- `_clear_median` reads `layer.count("ndvi")`.
- the batch declares no required artifact (the layer loader does).
- Deleted from the file: `RECIPE_VERSION`, `REVIEWED_RECIPE_VERSION`, `_scene_source`, `resolve_runtime_params`, `resolve_source_with_context`, the `build` closure, every import of `sentinel2`, `composite`, `block_store`, `_artifact_cache`, `resolve_metric_crs`, `reproject`. `legacy_ee` stays imported for `centre_means` only. The module docstring is cut to what the loader still does and points to `ndvi_year.py`.

- [ ] **Step 1: Add `s2.green_context` and change `s2.run_green`.** `s2.context` always puts `year` in the params, and the reduced `GreennessLoaderParams` forbids it. So `green_context(tmp_path, **params) -> LoaderContext` is `context(tmp_path).model_copy(update={"params": {k: v for k, v in params.items() if k in GreennessLoaderParams.model_fields}})`. `run_green` becomes: `layer = run_ndvi_year(tmp_path, {"region": upstreams["region"]}, **<params whose key is in NdviYearLoaderParams.model_fields>)`, then `GreennessLoader().derive(green_context(tmp_path, **params), upstreams | {"ndvi_year": layer})`. No test builds green's context from `s2.context` directly after this task.

- [ ] **Step 2: Add the "no second builder" gate** to `tests/unit/test_greenness_loader.py`:

```python
@pytest.mark.parametrize("method", list(METHODS))
def test_greenness_reads_no_scene_and_builds_nothing(tmp_path, setup, bucket, method, monkeypatch):
    _, params = METHODS[method]
    layer = s2.run_ndvi_year(tmp_path, {"region": setup["upstreams"]["region"]}, **params)
    def boom(*a, **k): raise AssertionError("an index loader does not read imagery")
    monkeypatch.setattr(httpx, "post", boom)
    monkeypatch.setattr(sentinel2, "search", boom)
    monkeypatch.setattr(sentinel2, "index_pass_on_tiles", boom)
    monkeypatch.setattr(legacy_ee, "scene_reader", boom)
    monkeypatch.setattr(composite, "build_composite", boom)
    batch = GreennessLoader().derive(s2.green_context(tmp_path), setup["upstreams"] | {"ndvi_year": layer})
    assert batch.details_json["outcome"] == "ok" and not batch.required_artifacts

def test_no_layer_file_retires_the_observations(tmp_path, setup):
    setup["items"].clear()
    batch = s2.run_green(tmp_path, setup["upstreams"])
    assert batch.observations == [] and batch.retired_observation_scopes == list(OBSERVATION_SCOPES)
    assert batch.details_json["outcome"] == "no_scenes"
```

- [ ] **Step 3: Run the pins and the new tests, expect FAIL** (`GreennessLoader` has no upstream `ndvi_year` yet / params rejected)
- [ ] **Step 4: Reduce `greenness.py`** as described. Then make the remaining tests of `test_greenness_loader.py`, the two of `test_imagery_legacy_ee.py` (lines 169-191) and those of `test_greenness_loader_contract.py` call `s2.run_green` or `s2.green_context` (contract: its own `_derive` passes `params={}` in place of `{"year": 2025}`, and `_base_upstreams` gains an `ndvi_year` upstream built by `s2.run_ndvi_year`), and drop from them the assertions on `composite_cache`, `recipe_version`, `stac_url`. Edit the perf probe and the three live tests as listed under Files.
- [ ] **Step 5: Update `docs/architecture/specs/loaders/greenness.md`**: upstreams, parameters, what moved.
- [ ] **Step 6: Run** `pytest tests/unit/test_imagery_value_pins.py tests/unit/test_greenness_loader.py tests/unit/test_imagery_legacy_ee.py tests/unit/test_ndvi_year_loader.py tests/unit/test_loader_spec_parity.py tests/contract/test_greenness_loader_contract.py -q`
Expected: all passed, and `git diff --stat tests/fixtures/imagery/value_pins.json` empty.
- [ ] **Step 7: `make lint && make type-check`. No commit:** go on to Task 5.

### Task 5: The plan has the layer; an outage is "partial"

**Files:**
- Modify: `src/ghsci/orchestration/orchestrator.py:577-591` (one line)
- Modify: `src/ghsci/orchestration/resolver/apply_resolution.py:181-196` (`_SETTINGS_ONLY_IDS` gains `"ndvi_year"`) and `:737-759`
- Modify: `src/ghsci/orchestration/resolver/apply_provisioning.py` (feature type after `custom_area`, source row before `greenness`)
- Modify: `tests/integration/test_green_space_reapply.py`, `tests/unit/assets/test_asset_graph.py:83-96`, `tests/unit/assets/test_impact.py`, `tests/integration/test_resolver_uses_raster_grid_chain.py:165-175`, `tests/integration/test_custom_areas_add_up.py:54-60,392`, `tests/unit/test_attribution.py`, `tests/unit/test_green_space_resolution.py`

**Interfaces:**
- Consumes: `NdviYearLoader`, reduced `GreennessLoader`.
- Produces:
  - orchestrator, blocked-by-upstream branch only: `loader_failed = loader_failed or spec.required` (the download-failed branch below it is not touched).
  - resolver: `loader_classes.append(NdviYearLoader)` before `GreennessLoader`; `params_by_role["ndvi_year"] = {"method", "year", "max_scene_cloud_pct", "acquisition_region_record_ref" (same legacy rule as today), "metric_crs" (same legacy rule), "feature_type_id": str(ft["ndvi_year"])}`; `params_by_role["greenness"] = {"ndvi_threshold", "region_record_ref"}`.
  - provisioning: `ft["ndvi_year"] = upsert_feature_type(type_slug="ndvi_year", name="NDVI, year", geometry_family="polygon")`; `src["ndvi_year"] = register_or_get_source(slot_name="ndvi_year", provider="derived", storage_type="raster", integration_role="custom", loader="ndvi_year", upstream_version="v1", preset_id=None, citation={"title": "Sentinel-2 L2A", "attribution": "Contains modified Copernicus Sentinel data", "license": "Copernicus Sentinel data terms", "citations": []})`. The `greenness` row is not edited.

- [ ] **Step 1: Put the layer in the reapply harness and add the gates.** In `tests/integration/test_green_space_reapply.py` `_apply`: add `NdviYearLoader` to `loader_classes`, `"ndvi_year": src["ndvi_year"]` to `sources`, `"ndvi_year": {"year": …, "feature_type_id": str(ft["ndvi_year"])}` and `"greenness": {}` to `params_by_role`. `_apply` always passes `artifact_dir=tmp_path / "art"` to `Orchestrator`: each `_apply` has its own scratch folder, and without a durable folder the layer would land in scratch, its path would change on every run and every run would replace the sentinel. It accepts an optional `cache_catalog_path`. `_current_rows` splits its `"features"` entry: `"features"` without the type `ndvi_year`, and `"layer"` (the current sentinel's id and attributes).

The existing tests keep their names. Their expectations change where a second loader now writes; these, and no other:

| Test | Line today | Becomes |
|---|---|---|
| `test_a_green_rederive_of_identical_rows_moves_no_generation` | `len(applies) == 4` | `== 5` |
| `test_a_new_scene_rebuilds_what_reuse_would_otherwise_keep` | `len(applies) == 1 and applies[0].observations`; `applies[0].details_json["scene_ids"]` | two applies, layer first: `[bool(a.features) for a in applies] == [True, False]`, `applies[1].observations`, `applies[1].details_json["scene_ids"] == […]`; `after["features"] == before["features"]` holds on the split entry; `after["layer"] != before["layer"]` |
| `test_a_year_that_finds_nothing_leaves_no_green_observation` | `[outcome]` (twice) | `["no_scenes", "no_scenes"]` for `no_scenes`, `["ok", "no_clear_pixel"]` for `no_clear_pixel` |
| same | `_current_rows(...) == {**built, "green": []}` (twice) | compared without the `"layer"` entry |
| same | moved generations `== {observation_term(*scope) …}` | plus the feature term of type `ndvi_year` |
| same | `len(applies) == 1 and applies[0].observations` (twice) | `len(applies) == 2 and applies[1].observations` |

The outage test keeps `partial_success` and now covers the orchestrator change. Add:

```python
def test_a_removed_layer_file_is_rebuilt_and_green_runs_again(backends, park_loader, tmp_path, monkeypatch):
    # catalog bound: a rebuild lands in a new folder, so the sentinel's path moves
    _apply(..., "first", cache_catalog_path=tmp_path / "cache.sqlite", artifact_dir=tmp_path / "art")
    before = _layer_path(project_backend); rows = _current_rows(project_backend)
    Path(before).unlink()
    applies = _count_applies(project_backend, monkeypatch)
    _apply(..., "second", cache_catalog_path=..., artifact_dir=...)
    assert Path(_layer_path(project_backend)).exists() and _layer_path(project_backend) != before
    assert _current_rows(project_backend)["green"] == rows["green"]      # identical values: not rewritten

def test_two_loaders_naming_one_layer_build_it_once(backends, park_loader, tmp_path, monkeypatch):
    # a second extraction loader (role "greenness_twin", upstream ["region", "ndvi_year"]) declared
    # inside isolate_loaders(), with a source row of its own registered as the contract test's
    # `_source` does and an entry in `sources`; count calls to composite.build_composite
    assert builds == 1

def test_an_outage_skips_green_and_does_not_retire_it(...):
    # after a good run, with httpx.post unreachable: the ndvi_year task is failed, the greenness
    # task is skipped with "upstream task failed: ['ndvi_year']", run partial_success, rows unchanged
```

In `tests/unit/test_green_space_resolution.py`, five existing tests read under `["greenness"]` keys that move (lines 35, 54, 66-67, 80-82, 89: `year`, `method`, `acquisition_region_record_ref`, `metric_crs`): read them under `["ndvi_year"]`; `ndvi_threshold` and `region_record_ref` stay under `["greenness"]`. Add:

```python
def test_settings_identities_name_the_layer():
    ids = loader_settings_identities(make_project_config())
    assert "ndvi_year" in ids and "greenness" in ids

def test_the_method_is_the_layers_setting_and_the_threshold_the_indexs():
    args = resolve_apply_args(cfg_legacy, pb)       # as the neighbouring tests build them
    assert args.params_by_role["ndvi_year"]["method"] == "legacy_ee"
    assert set(args.params_by_role["greenness"]) == {"ndvi_threshold", "region_record_ref"}
```

- [ ] **Step 2: Run, expect FAIL** (`KeyError: 'ndvi_year'` from provisioning; the outage tests end `failed`)
- [ ] **Step 3: Implement** the orchestrator line, the resolver block, `_SETTINGS_ONLY_IDS`, provisioning.
- [ ] **Step 4: Bring the roster tests in line.**
  - `test_asset_graph.py:83-96`: add `"ndvi_year"` to the role set.
  - `test_resolver_uses_raster_grid_chain.py`: add `"ndvi_year"` to the sources set (`:165-175`), and `"NdviYearLoader"` just before `"GreennessLoader"` in the three ordered class-name lists (`FULL_CHAIN` at `:97-107`, and the chains at `:747-757` and `:887-897`).
  - `test_custom_areas_add_up.py`: `import ghsci.loaders.builtins.ndvi_year` beside `greenness` at `:54-60` (a loader first imported inside `isolate_loaders` is gone after it); `:392` `online = {"ndvi_year", "greenness", "urban_heat"}`.
  - `test_impact.py`: the threshold test stays (`greenness` `will_update`); add one: a change of `green_space.method` gives `loader_node("ndvi_year")` `will_update` and `loader_node("greenness")` `will_check`.
  - `test_attribution.py`: add one: a source row with `slot_name="ndvi_year"` yields no credit, and the credits of a project with both rows equal those with the `greenness` row alone.
- [ ] **Step 5: Run** `make test-fast` and `pytest tests/integration/test_green_space_reapply.py tests/integration/test_resolver_uses_raster_grid_chain.py tests/integration/test_custom_areas_add_up.py tests/integration/test_orchestrator.py -q`
Expected: all passed.
- [ ] **Step 6: `make lint && make type-check`; commit Tasks 4 and 5 together** `refactor(green-space): GreennessLoader extracts from the ndvi_year layer, which is in every plan`. The orchestrator line goes in the same commit: the outage test needs both.

### Task 6: The "Layers" group in the Details panel

**Files:**
- Modify: `svelte/src/lib/workflow/vocabulary.ts` (`STEPS`, `LOADER_ORDER`, `LOADER_NOUNS`, new `LAYER_ROLES`)
- Modify: `svelte/src/lib/components/workflow/model.ts:66,285-289` (`TaskGroup`, `GROUP_TITLES`)
- Modify: `svelte/src/lib/components/analysis/workflowModel.ts:56-59` (`loaderGroup`)
- Modify: `svelte/messages/en.json`, `es.json`, `es.review.json` (key `layer_ndvi_year`)
- Test: `svelte/src/lib/workflow/vocabulary.test.ts`, `svelte/src/lib/components/workflow/model.test.ts`

**Interfaces:**
- Produces: `export const LAYER_ROLES: readonly string[] = ['ndvi_year']`; `TaskGroup = 'setup' | 'sources' | 'layers' | 'processing'`; `GROUP_TITLES.layers = 'Layers'`, between sources and processing; `STEPS.ndvi_year = 'NDVI, year (Sentinel-2)'`, `STEPS.greenness = 'Measure vegetation greenness'`; `LOADER_ORDER` has `'ndvi_year'` just before `'greenness'`; `LOADER_NOUNS.ndvi_year = m.layer_ndvi_year` ("NDVI, year" / "NDVI, anual" / "draft").

- [ ] **Step 1: Write the failing tests**

```ts
// vocabulary.test.ts
expect(loaderStepName('derived.ndvi_year.derive')).toBe('NDVI, year (Sentinel-2)');
expect(LOADER_ORDER.indexOf('ndvi_year')).toBe(LOADER_ORDER.indexOf('greenness') - 1);
// model.test.ts: tasks grouped 'sources', 'layers', 'processing' come back as blocks titled
// ['Sources', 'Layers', 'Processing'] in that order; a run with no 'layers' task shows no empty block
```

- [ ] **Step 2: Run** `cd svelte && npx vitest run src/lib/workflow/vocabulary.test.ts src/lib/components/workflow/model.test.ts`, expect FAIL
- [ ] **Step 3: Implement.** `loaderGroup`: download step → `'sources'`; role `region` → `'setup'`; role in `LAYER_ROLES` → `'layers'`; else `'processing'`. `taskGroups` already drops a block with no task. Keep the three message files sorted by key.
- [ ] **Step 4: Run** the two test files, then `npm run i18n && npm run check && npm run lint`; and `PYTHONPATH=src:. .venv/bin/python -m pytest tests/unit/test_app_vocabulary.py -q`. Expected: all passed.
- [ ] **Step 5: Commit** `feat(analysis): layers have their own group in the run's steps`

### Task 7: Documents of the stage

**Files:**
- Modify: `docs/adr/0003-server-owned-project-workflow.md` (a dated note)
- Modify: `docs/architecture/05_DATA_PIPELINE.md`, `docs/architecture/LOADER_CONFIGURATION.md` (the loader lists and green's knobs)
- Modify: `CHANGELOG.md` (under "Unreleased")

- [ ] **Step 1: ADR 0003 note.** Say: the data-preparation plan gained a loader without a phase version bump; why (one version per phase in the registry, and the start-up check over unfinished workflows would stop the service with a run in flight); the consequence (a run whose phase was already planned at deploy is refused on replanning, ends failed with the general "worker exited" message, and is started again); deploy with no run in flight.
- [ ] **Step 2: `05_DATA_PIPELINE.md` and `LOADER_CONFIGURATION.md`**: `ndvi_year` in the loader lists; green's method, year, cloud limit and pixel size listed under `ndvi_year`.
- [ ] **Step 3: CHANGELOG**, in the file's own voice: the run's steps show the year's NDVI as a layer of its own; every project shows data preparation as out of date until run again, and that run reads the year's imagery once more; under the legacy method a value can move if a scene's cloud mask was republished since; no credit changes.
- [ ] **Step 4: Run** `make test-fast`; commit `docs: the ndvi_year layer in ADR 0003, the pipeline docs and the changelog`

### Task 8: The gate on a real city (not repository work)

Run from the session's scratch folder; nothing is committed. Report the numbers to the owner.

- [ ] **Step 1:** On `main` before stage 1, prepare one city under the legacy method and one under the reviewed method into scratch data folders; export every current `ndvi_mean`, `ndvi_valid_share`, `ndvi_green`, `green_share` observation with its feature's `source_record_ref`, and the scene ids from the run's details. For legacy, record each scene's cloud-mask address with a scratch script around `ghsci.imagery.legacy_ee._classi_href`.
- [ ] **Step 2:** On the stage-1 branch, open the same two projects in the same folders: before any run, each shows its data preparation as out of date (not an error). Then run them (the "existing projects" gate: each layer is built once).
- [ ] **Step 3:** Compare scene ids first, cloud-mask addresses second, values last. Expected with both unchanged: zero observations differ, and the count of green observations rewritten is zero. If the scene list or a mask address moved, say so and do not read a moved value as a fault.
- [ ] **Step 4:** Run the project a third time, nothing changed. Expected: no feature written, no layer built ("Reuse" gate).

---

## Not in this plan

- Stage 2 (heat: `s2_hot_season`, `landsat_hot_season`, the shared season function, CHELSA kept): its own plan after stage 1 merges.
- Stages 3 (Data page) and 4 (Map): a short design each first.
- Stage 5 documents other than those of Task 7 (the new ADR for the model, ADR 0019, `CACHING.md`).
- Moving the composites built before the split; per-dataset credits; step names served by the backend (spec, "Not goals" and "Costs").
