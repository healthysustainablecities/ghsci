"""GreennessLoader on two synthetic Sentinel-2 scenes served by a fake STAC API, and on
its Earth Engine route with the Earth Engine side faked (``green_ee.scene_ids`` and
``green_ee.build``: an expression cannot be built without a session)."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import rasterio
import shapely.wkb
from pydantic import ValidationError
from rasterio.features import geometry_mask

from ghsci.cache.maintenance import prune_stale_project_artifacts
from ghsci.imagery import earth_engine_client, green_ee
from ghsci.imagery.earth_engine_client import EarthEngineUnavailable
from ghsci.loaders._artifact_cache import required_artifacts_available
from ghsci.loaders.builtins import greenness
from ghsci.loaders.builtins.greenness import GreennessLoader, _zonal_means
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    items = s2.scenes(tmp_path)
    bodies: list[dict] = []
    monkeypatch.setattr(httpx, "post", s2.fake_search(items, bodies))
    region = s2.feature("region", "project_region", s2.utm_box(0, 400))
    park = s2.feature("open_space", "open_space_1", s2.utm_box(50, 150))
    west_cell = s2.feature("grid_cell", "px_0_0", s2.utm_box(0, 200))
    east_cell = s2.feature("grid_cell", "px_0_1", s2.utm_box(200, 400))
    upstreams = {
        "region": s2.upstream("region", [region]),
        "open_space": s2.upstream("open_space", [park]),
        "raster_grid": s2.upstream("raster_grid", [west_cell, east_cell]),
    }
    return dict(
        items=items,
        bodies=bodies,
        upstreams=upstreams,
        ids={
            "region": region.id,
            "park": park.id,
            "west": west_cell.id,
            "east": east_cell.id,
        },
    )


def _values(batch: CuratedWriteBatch) -> dict[tuple[Any, str], float | None]:
    return {
        (o.feature_id, o.attribute_key): o.value_numeric for o in batch.observations
    }


def test_composite_and_observations(tmp_path: Path, setup: dict[str, Any]) -> None:
    batch = GreennessLoader().derive(s2.context(tmp_path), setup["upstreams"])
    v, ids = _values(batch), setup["ids"]
    assert v[ids["park"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[ids["park"], "ndvi_valid_share"] == pytest.approx(1.0)
    assert v[ids["park"], "ndvi_green"] == 1.0  # 2/3 >= 0.2
    assert v[ids["west"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[ids["east"], "ndvi_mean"] == pytest.approx(1 / 6, abs=1e-3)
    assert v[ids["west"], "green_share"] == pytest.approx(1.0)
    assert v[ids["east"], "green_share"] == pytest.approx(0.0)
    assert v[ids["region"], "green_share"] == pytest.approx(0.5, abs=1e-3)
    assert len(batch.observations) == 8
    d = batch.details_json
    assert d["outcome"] == "ok" and d["crs"] == s2.CRS
    assert d["scene_ids"] == ["S2A_a", "S2B_b"]
    assert d["scenes_with_clear_pixels"] == 2
    assert d["clear_observations_median"] == 1.5  # west 1, east 2
    assert d["resolution_m"] == 40.0 and d["recipe_version"] == "3"
    body = setup["bodies"][0]
    assert body["collections"] == ["sentinel-2-c1-l2a"]
    assert body["datetime"] == "2025-01-01T00:00:00Z/2026-01-01T00:00:00Z"
    assert body["query"] == {"eo:cloud_cover": {"lt": 90.0}}


def test_the_composite_is_reused_until_the_scene_list_changes(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    loader = GreennessLoader()
    first = loader.derive(s2.context(tmp_path), setup["upstreams"])
    again = loader.derive(s2.context(tmp_path), setup["upstreams"])
    assert again.details_json["composite_cache"] == "hit"
    assert _values(again) == _values(first)
    setup["items"].pop()  # one scene withdrawn from the catalogue
    changed = loader.derive(s2.context(tmp_path), setup["upstreams"])
    assert changed.details_json["composite_cache"] == "built"
    assert changed.details_json["scene_ids"] == ["S2B_b"]


def test_another_project_reads_the_images_the_first_downloaded(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    loader = GreennessLoader()
    first = loader.derive(
        s2.context(tmp_path / "one", cache_dir=shared), setup["upstreams"]
    )
    _blank_the_bands(setup["items"])
    second = loader.derive(
        s2.context(tmp_path / "two", cache_dir=shared), setup["upstreams"]
    )
    assert second.details_json["composite_cache"] == "built"
    assert _values(second) == _values(first)


def _blank_the_bands(items: list[dict[str, Any]]) -> None:
    """Were the files downloaded again, they would hold nothing."""
    for item in items:
        for asset in ("scl", "nir", "red"):
            s2.blank(item["assets"][asset]["href"])


def test_a_repaired_composite_reads_the_images_already_kept(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """Green space off for a run, or a year and back, prunes the composite; the run
    that wants it again repairs it with ``force_refresh``. That rebuilds an output, it
    asks for no fresher bytes."""
    shared = tmp_path / "cache"
    loader = GreennessLoader()
    first = loader.derive(s2.context(tmp_path, cache_dir=shared), setup["upstreams"])
    _blank_the_bands(setup["items"])
    repair = s2.context(tmp_path, cache_dir=shared).model_copy(
        update={"force_refresh": True}
    )
    rebuilt = loader.derive(repair, setup["upstreams"])
    assert rebuilt.details_json["composite_cache"] == "forced"
    assert _values(rebuilt) == _values(first)


def test_a_forced_redownload_goes_back_to_the_files(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    loader = GreennessLoader()
    loader.derive(s2.context(tmp_path, cache_dir=shared), setup["upstreams"])
    _blank_the_bands(setup["items"])
    fresh = s2.context(tmp_path, cache_dir=shared).model_copy(
        update={"force_refresh": True, "source_update_mode": "force_redownload"}
    )
    assert (
        loader.derive(fresh, setup["upstreams"]).details_json["outcome"]
        == "no_clear_pixel"
    )


def test_a_store_that_cannot_open_costs_the_run_nothing(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    shared.mkdir()
    (shared / "imagery").write_text("a file where the store's directory goes")
    batch = GreennessLoader().derive(
        s2.context(tmp_path, cache_dir=shared), setup["upstreams"]
    )
    assert batch.details_json["outcome"] == "ok"


def test_caching_off_keeps_no_images(tmp_path: Path, setup: dict[str, Any]) -> None:
    ctx = s2.context(tmp_path).model_copy(update={"cache_enabled": False})
    assert GreennessLoader().derive(ctx, setup["upstreams"]).observations
    assert not list(tmp_path.rglob("blocks.sqlite"))


def test_a_reused_run_keeps_the_composite(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """A reused run never opens the composite. Its manifest's proof is the access
    that keeps it from the pruning at the run's end, which would otherwise delete it,
    and the next change of open spaces would download a year of images again."""
    catalog = tmp_path / "global.sqlite"
    ctx = s2.context(tmp_path, cache_catalog_path=catalog)
    batch = GreennessLoader().derive(ctx, setup["upstreams"])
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


def test_no_scene_writes_no_observation(tmp_path: Path, setup: dict[str, Any]) -> None:
    setup["items"].clear()
    batch = GreennessLoader().derive(s2.context(tmp_path), setup["upstreams"])
    assert batch.observations == []
    assert batch.details_json["outcome"] == "no_scenes"


# Custom areas (ADR 0021): measured on the pixels, as the region is.


class FakeEarthEngine:
    """Earth Engine as the loader sees it: a scene list, and a composite of the square
    on the grid asked for, 2/3 in the west half (one observation), 1/6 in the east
    (two), no data outside the region."""

    def __init__(self) -> None:
        self.ids = ["S2A_x"]
        self.builds = 0
        self.masks: list[str] = []
        self.bounds: list[tuple[float, ...]] = []

    def scene_ids(
        self, year: int, bounds: tuple[float, ...], max_cloud_pct: float
    ) -> list[str]:
        self.bounds.append(bounds)
        return list(self.ids)

    def build(
        self,
        year: int,
        region_metric: Any,
        g: Any,
        mask: str,
        bounds: tuple[float, ...],
        max_cloud_pct: float,
        dest: Path,
    ) -> None:
        self.builds += 1
        self.masks.append(mask)
        self.bounds.append(bounds)
        centres = g.west + (np.arange(g.width) + 0.5) * g.res
        west = np.broadcast_to(centres < s2.WEST + 200, g.shape)
        ndvi = np.where(west, 2 / 3, 1 / 6)
        ndvi = np.where(green_ee.inside(region_metric, g), ndvi, np.nan)
        with rasterio.open(dest, "w", **g.profile(2, "float32", None)) as out:
            out.write(ndvi.astype("float32"), 1)
            out.write(np.where(west, 1, 2).astype("float32"), 2)


@pytest.fixture
def fake_ee(monkeypatch: pytest.MonkeyPatch) -> FakeEarthEngine:
    fake = FakeEarthEngine()
    monkeypatch.setattr(green_ee, "scene_ids", fake.scene_ids)
    monkeypatch.setattr(green_ee, "build", fake.build)
    return fake


EE = {"method": "legacy_ee", "metric_crs": s2.CRS}
METHODS = {
    "reviewed": (_zonal_means, {}),
    "legacy_ee": (green_ee.centre_means, EE),
}


def _with_areas(
    setup: dict[str, Any], spans: list[tuple[float, float]]
) -> tuple[dict[str, Any], list[Any]]:
    areas = [
        s2.feature("custom_area", f"area_{i}", s2.utm_box(*span))
        for i, span in enumerate(spans)
    ]
    return setup["upstreams"] | {
        "custom_areas": s2.upstream("custom_areas", areas)
    }, areas


def _composite(tmp_path: Path) -> Path:
    (path,) = tmp_path.rglob("ndvi.tif")
    return path


@pytest.mark.parametrize("method", list(METHODS))
def test_greenness_measures_each_custom_area(
    tmp_path: Path, setup: dict[str, Any], fake_ee: FakeEarthEngine, method: str
) -> None:
    zonal, params = METHODS[method]
    # one inside the green half, one across both, one overlapping the other two
    upstreams, areas = _with_areas(setup, [(0, 150), (150, 300), (100, 250)])
    batch = GreennessLoader().derive(s2.context(tmp_path, **params), upstreams)
    v = _values(batch)
    expected = zonal(
        _composite(tmp_path),
        [shapely.wkb.loads(bytes.fromhex(a.geometry_wkb_hex)) for a in areas],
        0.2,
    )["green"]
    for area, green in zip(areas, expected, strict=True):
        assert np.isfinite(green)
        assert v[area.id, "green_share"] == green
        assert [
            o.attribute_key for o in batch.observations if o.feature_id == area.id
        ] == ["green_share"]
    assert 0 < v[areas[1].id, "green_share"] < 1


def _valid_pixels(composite: Path, geometry: Any) -> int:
    """Clear pixels whose centre is inside ``geometry`` (EPSG:4326)."""
    import geopandas as gpd

    with rasterio.open(composite) as src:
        ndvi = src.read(1)
        projected = gpd.GeoSeries([geometry], crs="EPSG:4326").to_crs(src.crs)
        inside = ~geometry_mask(projected, ndvi.shape, src.transform)
    return int((inside & np.isfinite(ndvi)).sum())


TILING = {
    "reviewed": [(0, 160), (160, 240), (240, 400)],  # 40 m pixels
    "legacy_ee": [(0, 150), (150, 250), (250, 400)],  # legacy's 50 m pixels
}


@pytest.mark.parametrize("method", list(METHODS))
def test_tiling_areas_green_adds_up(
    tmp_path: Path, setup: dict[str, Any], fake_ee: FakeEarthEngine, method: str
) -> None:
    """Edges on the pixel edges of the method's grid (40 m, or legacy's 50 m), so
    every pixel is wholly in one area: the areas' green pixels add up to the
    region's."""
    _, params = METHODS[method]
    upstreams, areas = _with_areas(setup, TILING[method])
    batch = GreennessLoader().derive(s2.context(tmp_path, **params), upstreams)
    v, composite = _values(batch), _composite(tmp_path)
    region = setup["upstreams"]["region"].applied["features"][0]

    def green_pixels(f: Any) -> float:
        geometry = shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex))
        return v[f.id, "green_share"] * _valid_pixels(composite, geometry)

    total = sum(green_pixels(a) for a in areas)
    assert total > 0
    assert total == pytest.approx(green_pixels(region), rel=1e-12, abs=0)


def test_greenness_without_custom_areas_is_unchanged(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    upstreams, areas = _with_areas(setup, [(0, 150), (150, 400)])
    loader = GreennessLoader()
    without = loader.derive(s2.context(tmp_path), setup["upstreams"])
    with_areas = loader.derive(s2.context(tmp_path), upstreams)
    ids = setup["ids"]
    expected = {
        (ids["park"], "ndvi_mean"),
        (ids["park"], "ndvi_valid_share"),
        (ids["park"], "ndvi_green"),
        (ids["west"], "ndvi_mean"),
        (ids["west"], "green_share"),
        (ids["east"], "ndvi_mean"),
        (ids["east"], "green_share"),
        (ids["region"], "green_share"),
    }
    assert set(_values(without)) == expected
    assert {
        k: x
        for k, x in _values(with_areas).items()
        if k[0] not in {a.id for a in areas}
    } == _values(without)
    assert without.retired_observation_scopes == []


def test_an_area_with_clear_pixels_does_not_make_a_clear_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only scene B, cloudy over the west half: the region (west) has no clear pixel,
    an area in the east does, and the run finds nothing."""
    (cloudy_west, _) = s2.scenes(tmp_path)
    monkeypatch.setattr(httpx, "post", s2.fake_search([cloudy_west], []))
    region = s2.feature("region", "unbuffered", s2.utm_box(0, 200))
    acquisition = s2.feature("region", "project_region", s2.utm_box(0, 400))
    east = s2.feature("custom_area", "east", s2.utm_box(200, 400))
    upstreams = {
        "region": s2.upstream("region", [region, acquisition]),
        "open_space": s2.upstream("open_space", []),
        "raster_grid": s2.upstream("raster_grid", []),
        "custom_areas": s2.upstream("custom_areas", [east]),
    }
    batch = GreennessLoader().derive(
        s2.context(tmp_path, region_record_ref="unbuffered"), upstreams
    )
    assert batch.details_json["outcome"] == "no_clear_pixel"
    assert batch.observations == []


def test_a_clear_open_space_keeps_a_cloudy_region_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As before custom areas: a clear open space in the buffer is enough, and keeps
    its values; the cloudy region's green_share is null."""
    (cloudy_west, _) = s2.scenes(tmp_path)
    monkeypatch.setattr(httpx, "post", s2.fake_search([cloudy_west], []))
    region = s2.feature("region", "unbuffered", s2.utm_box(0, 200))
    acquisition = s2.feature("region", "project_region", s2.utm_box(0, 400))
    park = s2.feature("open_space", "open_space_1", s2.utm_box(250, 350))
    upstreams = {
        "region": s2.upstream("region", [region, acquisition]),
        "open_space": s2.upstream("open_space", [park]),
        "raster_grid": s2.upstream("raster_grid", []),
    }
    batch = GreennessLoader().derive(
        s2.context(tmp_path, region_record_ref="unbuffered"), upstreams
    )
    assert batch.details_json["outcome"] == "ok"
    v = _values(batch)
    assert v[park.id, "ndvi_mean"] == pytest.approx(1 / 3, abs=1e-3)
    assert v[region.id, "green_share"] is None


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


def test_the_earth_engine_composites_key_ignores_the_reviewed_recipe(
    tmp_path: Path,
    setup: dict[str, Any],
    fake_ee: FakeEarthEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def key(method: str, where: str) -> tuple[str, str]:
        batch = GreennessLoader().derive(
            s2.context(tmp_path / where, **METHODS[method][1]), setup["upstreams"]
        )
        composite = batch.observations[0].lineage_json["composite"]
        return composite, batch.details_json["recipe_version"]

    earth_engine, reviewed = key("legacy_ee", "a"), key("reviewed", "b")
    assert earth_engine[1] == green_ee.RECIPE_VERSION and reviewed[1] == "3"
    monkeypatch.setattr(greenness, "REVIEWED_RECIPE_VERSION", "4")
    assert key("legacy_ee", "c") == earth_engine
    assert key("reviewed", "d")[0] != reviewed[0]


# The Earth Engine route (``legacy_ee``, ``legacy_ee_scl``).


def _region(setup: dict[str, Any]) -> Any:
    (region,) = setup["upstreams"]["region"].applied["features"]
    return shapely.wkb.loads(bytes.fromhex(region.geometry_wkb_hex))


def _derive_ee(
    where: Path,
    fake: FakeEarthEngine,
    setup: dict[str, Any],
    ids: list[str] | None = None,
    **params: Any,
) -> CuratedWriteBatch:
    if ids is not None:
        fake.ids = ids
    return GreennessLoader().derive(
        s2.context(where, **EE | params), setup["upstreams"]
    )


@pytest.mark.parametrize(
    ("method", "mask"), [("legacy_ee", "qa60"), ("legacy_ee_scl", "scl")]
)
def test_earth_engine_route_writes_legacys_observations(
    tmp_path: Path,
    setup: dict[str, Any],
    fake_ee: FakeEarthEngine,
    method: str,
    mask: str,
) -> None:
    batch = _derive_ee(tmp_path, fake_ee, setup, method=method)
    v, ids = _values(batch), setup["ids"]
    assert v[ids["park"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-6)
    assert v[ids["park"], "ndvi_valid_share"] == 1.0
    assert v[ids["park"], "ndvi_green"] == 1.0
    assert v[ids["west"], "green_share"] == 1.0
    assert v[ids["east"], "green_share"] == 0.0
    assert v[ids["region"], "green_share"] == pytest.approx(0.5)
    assert len(batch.observations) == 8
    assert fake_ee.masks == [mask]
    d = batch.details_json
    assert d["outcome"] == "ok" and d["method"] == method
    assert d["collection"] == green_ee.COLLECTION
    assert d["recipe_version"] == green_ee.RECIPE_VERSION
    assert d["scenes_found"] == 1 and d["scene_ids"] == ["S2A_x"]
    assert d["crs"] == s2.CRS and d["resolution_m"] == green_ee.RESOLUTION_M
    assert d["composite_cache"] == "built" and d["request_s"] >= 0
    assert d["clear_observations_median"] == 1.5  # west 1, east 2
    # one extent, the region's 1,600 m buffer, for the scene list and the pixels
    assert fake_ee.bounds == [green_ee.search_bounds(_region(setup), s2.CRS)] * 2


def test_a_new_scene_rebuilds_and_the_same_list_reuses(
    tmp_path: Path, setup: dict[str, Any], fake_ee: FakeEarthEngine
) -> None:
    first = _derive_ee(tmp_path / "a", fake_ee, setup, ids=["S2A_x"])
    again = _derive_ee(tmp_path / "a", fake_ee, setup, ids=["S2A_x"])
    changed = _derive_ee(tmp_path / "a", fake_ee, setup, ids=["S2A_x", "S2B_y"])
    assert fake_ee.builds == 2
    assert again.details_json["composite_cache"] == "hit"
    assert "request_s" not in again.details_json
    assert _values(again) == _values(first)
    assert changed.details_json["composite_cache"] == "built"
    assert changed.details_json["scene_ids"] == ["S2A_x", "S2B_y"]


def test_the_two_masks_keep_their_own_composites(
    tmp_path: Path, setup: dict[str, Any], fake_ee: FakeEarthEngine
) -> None:
    _derive_ee(tmp_path, fake_ee, setup, method="legacy_ee")
    _derive_ee(tmp_path, fake_ee, setup, method="legacy_ee_scl")
    assert fake_ee.builds == 2


def test_earth_engine_with_no_scene_writes_no_observation(
    tmp_path: Path, setup: dict[str, Any], fake_ee: FakeEarthEngine
) -> None:
    batch = _derive_ee(tmp_path, fake_ee, setup, ids=[])
    assert batch.observations == []
    assert batch.details_json["outcome"] == "no_scenes"
    assert fake_ee.builds == 0


def test_the_earth_engine_search_covers_the_regions_buffer(
    setup: dict[str, Any],
) -> None:
    params = GreennessLoader.resolve_runtime_params(
        {"year": 2025, **EE}, setup["upstreams"]
    )
    assert params["acquisition_bounds"] == green_ee.search_bounds(
        _region(setup), s2.CRS
    )


def _resolve(method: str) -> Any:
    bounds = green_ee.search_bounds(s2.utm_box(0, 400), s2.CRS)
    return GreennessLoader.resolve_source_with_context(
        {"year": 2025, **EE, "method": method, "acquisition_bounds": bounds},
        cache_catalog_path=None,
        cache_enabled=False,
        source_update_mode="use_cache",
    )


def test_the_earth_engine_source_is_its_scene_list(fake_ee: FakeEarthEngine) -> None:
    fake_ee.ids = ["S2A_x", "S2B_y"]
    source = _resolve("legacy_ee_scl")
    assert source.source_key == f"{green_ee.COLLECTION}/2025"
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
    from ghsci.imagery import composite, read, sentinel2, zonal

    open_data = (sentinel2, composite, read, zonal)
    earth_engine = (green_ee, earth_engine_client)
    for these, those in ((open_data, earth_engine), (earth_engine, open_data)):
        for module in these:
            assert not _imports(module) & {m.__name__ for m in those}, module
