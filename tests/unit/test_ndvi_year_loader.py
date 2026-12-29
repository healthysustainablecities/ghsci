"""NdviYearLoader on two synthetic Sentinel-2 scenes served by a fake STAC API."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
import shapely.wkb
from pydantic import ValidationError

from ghsci.cache.maintenance import prune_stale_project_artifacts
from ghsci.imagery import (
    composite,
    earth_engine_client,
    green_ee,
    read,
    sentinel2,
    zonal,
)
from ghsci.imagery.earth_engine_client import EarthEngineUnavailable
from ghsci.loaders._artifact_cache import required_artifacts_available
from ghsci.loaders.builtins import _imagery_layers as layers
from ghsci.loaders.builtins import ndvi_year
from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
from ghsci.loaders.pins import SourcePinUnavailable
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

EE = {"method": "legacy_ee", "metric_crs": s2.CRS}


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return s2.green_setup(tmp_path, monkeypatch)


@pytest.fixture
def fake_ee(monkeypatch: pytest.MonkeyPatch) -> s2.FakeEarthEngine:
    return s2.fake_earth_engine(monkeypatch)


def _derive(
    setup: dict[str, Any], ctx: LoaderContext | Path, **params: Any
) -> CuratedWriteBatch:
    region = setup["upstreams"]["region"]
    if isinstance(ctx, Path):
        ctx = s2.ndvi_year_context(ctx, region=region, **params)
    return NdviYearLoader().derive(ctx, {"region": region})


def _attrs(batch: CuratedWriteBatch) -> dict[str, Any]:
    (feature,) = batch.features
    return feature.attributes_json


def _pixels(batch: CuratedWriteBatch) -> np.ndarray:
    with rasterio.open(_attrs(batch)["path"]) as src:
        return np.asarray(src.read())


def _halves(ndvi: np.ndarray, count: np.ndarray) -> dict[int, float]:
    """Mean NDVI of the pixels seen once and of those seen twice."""
    return {
        int(n): round(float(ndvi[count == n].mean()), 3)
        for n in np.unique(count[count > 0])
    }


def test_the_sentinel_points_to_the_composite(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    batch = _derive(setup, tmp_path)
    (f,) = batch.features
    a = f.attributes_json
    assert f.type_slug == "ndvi_year" and f.source_record_ref == "ndvi_year"
    assert Path(a["path"]).name == "ndvi.tif" and Path(a["path"]).exists()
    assert a["bands"] == ["ndvi", "ndvi_count"]
    assert a["period"] == ["2025-01-01", "2026-01-01"]
    assert a["method"] == "reviewed" and a["scene_ids"] == ["S2A_a", "S2B_b"]
    assert a["scenes_found"] == 2 and a["scenes_with_clear_pixels"] == 2
    assert a["grid"]["res"] == 40.0 and a["grid"]["crs"] == s2.CRS
    assert a["size_bytes"] == Path(a["path"]).stat().st_size
    assert (
        len(a["layer_key"]) == 64 and Path(a["path"]).parent.name == a["layer_key"][:16]
    )
    assert shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)).equals(
        s2.utm_box(0, 400)
    )
    assert {m.member_name for r in batch.required_artifacts for m in r.members} == {
        "ndvi.tif",
        "meta.json",
    }
    d = batch.details_json
    assert d["outcome"] == "ok" and d["recipe_version"] == "3"
    assert d["composite_cache"] == "built" and d["scenes_found"] == 2
    body = setup["bodies"][0]
    assert body["collections"] == ["sentinel-2-c1-l2a"]
    assert body["datetime"] == "2025-01-01T00:00:00Z/2026-01-01T00:00:00Z"
    assert body["query"] == {"eo:cloud_cover": {"lt": 90.0}}


def test_the_composite_holds_the_mean_of_clear_observations(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    ndvi, count = _pixels(_derive(setup, tmp_path))
    # the west half was seen once (2/3), the east twice (0 and 1/3)
    assert _halves(ndvi, count) == {1: 0.667, 2: 0.167}


def test_a_found_composite_gives_the_same_sentinel(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    ctx = s2.ndvi_year_context(tmp_path)
    first, again = _derive(setup, ctx), _derive(setup, ctx)
    assert again.details_json["composite_cache"] == "hit"
    assert again.features[0] == first.features[0]


def test_the_composite_is_reused_until_the_scene_list_changes(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    first = _derive(setup, tmp_path)
    again = _derive(setup, tmp_path)
    assert again.details_json["composite_cache"] == "hit"
    assert np.array_equal(_pixels(again), _pixels(first), equal_nan=True)
    setup["items"].pop()  # one scene withdrawn from the catalogue
    changed = _derive(setup, tmp_path)
    assert changed.details_json["composite_cache"] == "built"
    assert _attrs(changed)["scene_ids"] == ["S2B_b"]
    assert _attrs(changed)["layer_key"] != _attrs(first)["layer_key"]


def _blank_the_bands(items: list[dict[str, Any]]) -> None:
    for item in items:
        for asset in ("red", "nir", "scl"):
            s2.blank(item["assets"][asset]["href"])


def test_another_project_reads_the_images_the_first_downloaded(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    first = _derive(setup, s2.ndvi_year_context(tmp_path / "a", cache_dir=shared))
    _blank_the_bands(setup["items"])
    second = _derive(setup, s2.ndvi_year_context(tmp_path / "b", cache_dir=shared))
    assert second.details_json["composite_cache"] == "built"
    assert np.array_equal(_pixels(second), _pixels(first), equal_nan=True)


def test_a_repaired_composite_reads_the_images_already_kept(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """Green space off for a run, or a year and back, prunes the composite; the run
    that wants it again repairs it with ``force_refresh``. That rebuilds an output, it
    asks for no fresher bytes."""
    shared = tmp_path / "cache"
    first = _pixels(_derive(setup, s2.ndvi_year_context(tmp_path, cache_dir=shared)))
    _blank_the_bands(setup["items"])
    repair = s2.ndvi_year_context(tmp_path, cache_dir=shared).model_copy(
        update={"force_refresh": True}
    )
    rebuilt = _derive(setup, repair)
    assert rebuilt.details_json["composite_cache"] == "forced"
    assert np.array_equal(_pixels(rebuilt), first, equal_nan=True)


def test_a_forced_redownload_goes_back_to_the_files(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    _derive(setup, s2.ndvi_year_context(tmp_path, cache_dir=shared))
    _blank_the_bands(setup["items"])
    fresh = s2.ndvi_year_context(tmp_path, cache_dir=shared).model_copy(
        update={"force_refresh": True, "source_update_mode": "force_redownload"}
    )
    batch = _derive(setup, fresh)
    assert batch.details_json["outcome"] == "ok"
    assert _attrs(batch)["scenes_with_clear_pixels"] == 0


def test_a_store_that_cannot_open_costs_the_run_nothing(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    shared.mkdir()
    (shared / "imagery").write_text("a file where the store's directory goes")
    batch = _derive(setup, s2.ndvi_year_context(tmp_path, cache_dir=shared))
    assert batch.details_json["outcome"] == "ok"


def test_caching_off_keeps_no_images(tmp_path: Path, setup: dict[str, Any]) -> None:
    ctx = s2.ndvi_year_context(tmp_path).model_copy(update={"cache_enabled": False})
    assert Path(_attrs(_derive(setup, ctx))["path"]).exists()
    assert not list(tmp_path.rglob("blocks.sqlite"))


def test_a_reused_run_keeps_the_composite(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """A reused run never opens the composite. Its manifest's proof is the access
    that keeps it from the pruning at the run's end, which would otherwise delete it,
    and the next change of open spaces would download a year of images again."""
    catalog = tmp_path / "global.sqlite"
    ctx = s2.ndvi_year_context(tmp_path, cache_catalog_path=catalog)
    batch = _derive(setup, ctx)
    run_started = datetime.now(UTC)
    assert required_artifacts_available(batch.required_artifacts, catalog)
    plane = SqliteControlPlane(catalog)
    try:
        prune_stale_project_artifacts(
            ctx.artifact_dir, plane.cache_catalog, accessed_before=run_started
        )
    finally:
        plane.close()
    assert (batch.required_artifacts[0].root_path / "ndvi.tif").is_file()
    assert (batch.required_artifacts[0].root_path / "meta.json").is_file()


def test_no_scene_still_gives_one_sentinel(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    setup["items"].clear()
    batch = _derive(setup, tmp_path)
    a = _attrs(batch)
    assert a["path"] is None and a["grid"] is None and a["layer_key"] is None
    assert a["reason"] == "no_scenes" and a["scenes_found"] == 0
    assert a["scene_ids"] == [] and a["method"] == "reviewed"
    assert a["period"] == ["2025-01-01", "2026-01-01"]
    assert not batch.required_artifacts
    assert batch.details_json["outcome"] == "no_scenes"


@pytest.mark.parametrize("res", [10.0, 20.0])
def test_a_finer_pixel_still_builds(
    tmp_path: Path, setup: dict[str, Any], res: float
) -> None:
    batch = _derive(setup, tmp_path, resolution_m=res)
    assert _attrs(batch)["grid"]["res"] == res
    assert _halves(*_pixels(batch)) == {1: 0.667, 2: 0.167}


@pytest.mark.parametrize("res", [30.0, 80.0])
def test_a_pixel_size_the_scenes_do_not_hold_exactly_is_refused(
    tmp_path: Path, setup: dict[str, Any], res: float
) -> None:
    with pytest.raises(ValidationError, match="resolution_m"):
        _derive(setup, tmp_path, resolution_m=res)


# The Earth Engine route (``legacy_ee``, ``legacy_ee_scl``): ``green_ee`` faked.


def _region(setup: dict[str, Any]) -> Any:
    (region,) = setup["upstreams"]["region"].applied["features"]
    return shapely.wkb.loads(bytes.fromhex(region.geometry_wkb_hex))


def _derive_ee(
    setup: dict[str, Any],
    where: Path,
    fake: s2.FakeEarthEngine,
    ids: list[str] | None = None,
    **params: Any,
) -> CuratedWriteBatch:
    if ids is not None:
        fake.ids = ids
    return _derive(setup, where, **EE | params)


@pytest.mark.parametrize(
    ("method", "mask"), [("legacy_ee", "qa60"), ("legacy_ee_scl", "scl")]
)
def test_the_earth_engine_sentinel_points_to_the_composite(
    tmp_path: Path,
    setup: dict[str, Any],
    fake_ee: s2.FakeEarthEngine,
    method: str,
    mask: str,
) -> None:
    batch = _derive_ee(setup, tmp_path, fake_ee, method=method)
    a = _attrs(batch)
    assert Path(a["path"]).name == "ndvi.tif" and Path(a["path"]).exists()
    assert a["method"] == method and a["scene_ids"] == ["S2A_x"]
    assert a["scenes_found"] == 1 and a["scenes_with_clear_pixels"] is None
    assert a["request_s"] >= 0
    assert a["grid"]["res"] == green_ee.RESOLUTION_M and a["grid"]["crs"] == s2.CRS
    assert _halves(*_pixels(batch)) == {1: 0.667, 2: 0.167}
    assert fake_ee.masks == [mask]
    d = batch.details_json
    assert d["outcome"] == "ok" and d["composite_cache"] == "built"
    assert d["collection"] == green_ee.COLLECTION
    assert d["recipe_version"] == green_ee.RECIPE_VERSION
    # one extent, the region's 1,600 m buffer, for the scene list and the pixels
    assert fake_ee.bounds == [green_ee.search_bounds(_region(setup), s2.CRS)] * 2
    assert fake_ee.built_ids == [["S2A_x"]]


def test_a_new_earth_engine_scene_rebuilds_and_the_same_list_reuses(
    tmp_path: Path, setup: dict[str, Any], fake_ee: s2.FakeEarthEngine
) -> None:
    region = setup["upstreams"]["region"]
    ctx = s2.ndvi_year_context(tmp_path, region=region, **EE)
    first, again = _derive(setup, ctx), _derive(setup, ctx)
    fake_ee.ids = ["S2A_x", "S2B_y"]
    changed = _derive(setup, ctx)
    assert fake_ee.builds == 2
    assert again.details_json["composite_cache"] == "hit"
    assert again.features[0] == first.features[0]
    assert changed.details_json["composite_cache"] == "built"
    assert _attrs(changed)["scene_ids"] == ["S2A_x", "S2B_y"]
    assert _attrs(changed)["layer_key"] != _attrs(first)["layer_key"]


def test_the_two_masks_keep_their_own_composites(
    tmp_path: Path, setup: dict[str, Any], fake_ee: s2.FakeEarthEngine
) -> None:
    qa60 = _derive_ee(setup, tmp_path, fake_ee, method="legacy_ee")
    scl = _derive_ee(setup, tmp_path, fake_ee, method="legacy_ee_scl")
    assert fake_ee.builds == 2
    assert _attrs(qa60)["layer_key"] != _attrs(scl)["layer_key"]


def test_earth_engine_composites_ignore_the_reviewed_recipe(
    tmp_path: Path,
    setup: dict[str, Any],
    fake_ee: s2.FakeEarthEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    producers: list[str] = []
    build_layer = layers.build_layer

    def spy(*args: Any, **kwargs: Any) -> Any:
        producers.append(kwargs["producer_version"])
        return build_layer(*args, **kwargs)

    monkeypatch.setattr(layers, "build_layer", spy)

    def key(params: dict[str, Any], where: str) -> tuple[str, str]:
        batch = _derive(setup, tmp_path / where, **params)
        return _attrs(batch)["layer_key"], batch.details_json["recipe_version"]

    earth_engine, reviewed = key(EE, "a"), key({}, "b")
    assert earth_engine[1] == green_ee.RECIPE_VERSION
    assert reviewed[1] == ndvi_year.REVIEWED_RECIPE_VERSION
    assert producers == [green_ee.RECIPE_VERSION, ndvi_year.REVIEWED_RECIPE_VERSION]
    monkeypatch.setattr(ndvi_year, "REVIEWED_RECIPE_VERSION", "4")
    assert key(EE, "c") == earth_engine
    assert key({}, "d")[0] != reviewed[0]


def test_no_earth_engine_scene_still_gives_one_sentinel(
    tmp_path: Path, setup: dict[str, Any], fake_ee: s2.FakeEarthEngine
) -> None:
    batch = _derive_ee(setup, tmp_path, fake_ee, ids=[])
    a = _attrs(batch)
    assert a["path"] is None and a["layer_key"] is None
    assert a["reason"] == "no_scenes" and a["scene_ids"] == []
    assert a["method"] == "legacy_ee"
    assert not batch.required_artifacts
    assert batch.details_json["outcome"] == "no_scenes"
    assert fake_ee.builds == 0


def _params(**more: Any) -> dict[str, Any]:
    """The loader's parameters as the runner hands them, before a context exists."""
    return s2.ndvi_year_context(Path(), **EE | more).params


def test_the_earth_engine_search_covers_the_regions_buffer(
    setup: dict[str, Any],
) -> None:
    params = NdviYearLoader.resolve_runtime_params(
        _params(), {"region": setup["upstreams"]["region"]}
    )
    assert params["acquisition_bounds"] == green_ee.search_bounds(
        _region(setup), s2.CRS
    )


def test_earth_engine_reads_the_extent_the_runner_resolved(
    tmp_path: Path, setup: dict[str, Any], fake_ee: s2.FakeEarthEngine
) -> None:
    bounds = (-15.5, 28.0, -15.3, 28.2)
    ctx = s2.ndvi_year_context(tmp_path, **EE, acquisition_bounds=bounds)
    NdviYearLoader().derive(ctx, {"region": setup["upstreams"]["region"]})
    assert fake_ee.bounds == [bounds] * 2


def test_earth_engine_needs_the_runner_to_resolve_the_extent(
    tmp_path: Path, setup: dict[str, Any], fake_ee: s2.FakeEarthEngine
) -> None:
    ctx = s2.ndvi_year_context(tmp_path, **EE)
    with pytest.raises(ValueError, match="resolve_runtime_params"):
        NdviYearLoader().derive(ctx, {"region": setup["upstreams"]["region"]})


def test_the_method_is_always_given() -> None:
    """The settings hold its default; the loader has none of its own to drift."""
    params = s2.ndvi_year_context(Path()).params
    params.pop("method", None)
    with pytest.raises(ValidationError, match="method"):
        ndvi_year.NdviYearLoaderParams.model_validate(params)


def _resolve(method: str) -> Any:
    bounds = green_ee.search_bounds(s2.utm_box(0, 400), s2.CRS)
    return NdviYearLoader.resolve_source_with_context(
        _params(method=method, acquisition_bounds=bounds),
        cache_catalog_path=None,
        cache_enabled=False,
        source_update_mode="use_available",
        pinned={},
    )[""]


def test_the_earth_engine_source_is_its_scene_list(
    fake_ee: s2.FakeEarthEngine,
) -> None:
    fake_ee.ids = ["S2A_x", "S2B_y"]
    source = _resolve("legacy_ee_scl")
    assert (
        source.source_key
        == NdviYearLoader.source_selector(
            _params(
                method="legacy_ee_scl",
                acquisition_bounds=green_ee.search_bounds(s2.utm_box(0, 400), s2.CRS),
            )
        )[""]
    )
    assert source.provider == "earth_engine"
    assert source.metadata == {"scene_ids": ["S2A_x", "S2B_y"]}
    fake_ee.ids = ["S2A_x"]
    assert _resolve("legacy_ee_scl").identity_sha256 != source.identity_sha256


def test_no_credential_fails_the_step_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    def unset() -> None:
        raise EarthEngineUnavailable("GHSCI_EARTH_ENGINE__PROJECT is not set")

    monkeypatch.setattr(earth_engine_client, "connect", unset)
    with pytest.raises(EarthEngineUnavailable, match="GHSCI_EARTH_ENGINE__PROJECT"):
        _resolve("legacy_ee")


def _imports(module: Any) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(Path(module.__file__).read_text())):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names |= {node.module} | {f"{node.module}.{a.name}" for a in node.names}
    return names


def test_the_routes_import_nothing_from_each_other() -> None:
    open_data = (sentinel2, composite, read, zonal)
    earth_engine = (green_ee, earth_engine_client)
    for these, those in ((open_data, earth_engine), (earth_engine, open_data)):
        for module in these:
            assert not _imports(module) & {m.__name__ for m in those}, module


# The source is pinned (docs/superpowers/specs/2026-12-07-unified-source-pins-design.md)


def _resolved(
    setup: dict[str, Any],
    pinned: dict[str, Any] | None = None,
    mode: str = "use_available",
    **params: Any,
) -> Any:
    ctx = s2.ndvi_year_context(Path(), region=setup["upstreams"]["region"], **params)
    return NdviYearLoader.resolve_source_with_context(
        ctx.params,
        cache_catalog_path=None,
        cache_enabled=False,
        source_update_mode=mode,  # type: ignore[arg-type]
        pinned=pinned or {},
    )[""]


def _derive_from(
    setup: dict[str, Any], where: Path, source: Any, **params: Any
) -> CuratedWriteBatch:
    region = setup["upstreams"]["region"]
    ctx = s2.ndvi_year_context(where, region=region, **params)
    ctx = ctx.model_copy(update={"resolved_sources": {"": source}})
    return NdviYearLoader().derive(ctx, {"region": region})


def test_rerun_reads_the_pinned_scenes_even_when_a_new_one_appears(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    pin = _resolved(setup)
    setup["items"].append(s2.cloudy_scene(tmp_path))  # published since
    again = _resolved(setup, {"": pin})
    assert again.identity_sha256 == pin.identity_sha256
    assert again.source_key == pin.source_key
    batch = _derive_from(setup, tmp_path, again)
    assert _attrs(batch)["scene_ids"] == ["S2A_a", "S2B_b"]
    # derive read the pinned items by id, not the year's search
    assert setup["bodies"][-1]["ids"] == ["S2A_a", "S2B_b"]


def test_update_check_adds_the_new_scene(setup: dict[str, Any], tmp_path: Path) -> None:
    pin = _resolved(setup)
    setup["items"].append(s2.cloudy_scene(tmp_path))
    moved = _resolved(setup, mode="check_for_updates")
    assert moved.identity_sha256 != pin.identity_sha256
    assert moved.metadata["scene_ids"] == ["S2A_a", "S2B_b", "S2C_c"]


def test_a_withdrawn_scene_is_source_pin_unavailable(setup: dict[str, Any]) -> None:
    pin = _resolved(setup)
    setup["items"].pop()
    with pytest.raises(SourcePinUnavailable) as raised:
        _resolved(setup, {"": pin})
    assert raised.value.dataset == "Sentinel-2 images, year"
    assert raised.value.error_code == "source_pin_unavailable"


def test_metadata_holds_no_stac_items(setup: dict[str, Any]) -> None:
    source = _resolved(setup)
    assert source.metadata == {"scene_ids": ["S2A_a", "S2B_b"]}
    assert len(source.model_dump_json()) < 1000


def test_the_selector_names_what_chooses_the_scenes(setup: dict[str, Any]) -> None:
    def key(**params: Any) -> str:
        ctx = s2.ndvi_year_context(
            Path(), region=setup["upstreams"]["region"], **params
        )
        (selector,) = NdviYearLoader.source_selector(ctx.params).values()
        return selector

    base = key()
    assert _resolved(setup).source_key == base
    assert key() == base
    others = [
        key(year=2024),
        key(max_scene_cloud_pct=20.0),
        key(collection="sentinel-2-l2a"),
        key(**EE),
        key(**EE | {"method": "legacy_ee_scl"}),
    ]
    assert len({base, *others}) == len(others) + 1


def test_the_selector_names_the_acquisition_bounds() -> None:
    def key(bounds: tuple[float, ...]) -> str:
        params = s2.ndvi_year_context(Path(), acquisition_bounds=bounds).params
        return NdviYearLoader.source_selector(params)[""]

    assert key((0.0, 0.0, 1.0, 1.0)) != key((0.0, 0.0, 1.0, 2.0))


def test_the_earth_engine_pin_is_reused_and_built_from(
    tmp_path: Path, setup: dict[str, Any], fake_ee: s2.FakeEarthEngine
) -> None:
    pin = _resolved(setup, **EE)
    fake_ee.ids = ["S2A_x", "S2B_y"]  # a scene Earth Engine has since added
    again = _resolved(setup, {"": pin}, **EE)
    assert again.identity_sha256 == pin.identity_sha256
    batch = _derive_from(setup, tmp_path, again, **EE)
    assert _attrs(batch)["scene_ids"] == ["S2A_x"]
    # Earth Engine averages exactly the pinned scenes
    assert fake_ee.built_ids == [["S2A_x"]]


def test_a_withdrawn_earth_engine_scene_is_source_pin_unavailable(
    setup: dict[str, Any], fake_ee: s2.FakeEarthEngine
) -> None:
    pin = _resolved(setup, **EE)
    fake_ee.ids = []
    with pytest.raises(SourcePinUnavailable) as raised:
        _resolved(setup, {"": pin}, **EE)
    assert raised.value.dataset == "Sentinel-2 images, year"
