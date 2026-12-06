"""GreennessLoader on two synthetic Sentinel-2 scenes served by a fake STAC API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import rasterio
import shapely.wkb
from rasterio.features import geometry_mask

from ghsci.imagery import composite, legacy_ee, sentinel2
from ghsci.loaders.builtins.greenness import (
    OBSERVATION_SCOPES,
    GreennessLoader,
    _zonal_means,
)
from ghsci.loaders.types import CuratedWriteBatch
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return s2.green_setup(tmp_path, monkeypatch)


def _values(batch: CuratedWriteBatch) -> dict[tuple[Any, str], float | None]:
    return {
        (o.feature_id, o.attribute_key): o.value_numeric for o in batch.observations
    }


def test_composite_and_observations(tmp_path: Path, setup: dict[str, Any]) -> None:
    batch = s2.run_green(tmp_path, setup["upstreams"])
    v, ids = _values(batch), setup["ids"]
    assert v[ids["park"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[ids["park"], "ndvi_valid_share"] == pytest.approx(1.0)
    assert v[ids["park"], "ndvi_green"] == 1.0  # 2/3 >= 0.2
    assert v[ids["west"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[ids["east"], "ndvi_mean"] == pytest.approx(1 / 6, abs=1e-3)
    assert v[ids["west"], "green_share"] == pytest.approx(1.0)
    assert v[ids["east"], "green_share"] == pytest.approx(0.0)
    assert v[ids["region"], "green_share"] == pytest.approx(0.5, abs=1e-3)
    # the region's own mean over its pixels: its two halves read 2/3 and 1/6
    assert v[ids["region"], "ndvi_mean"] == pytest.approx(5 / 12, abs=1e-3)
    assert len(batch.observations) == 9
    d = batch.details_json
    assert d["outcome"] == "ok" and d["crs"] == s2.CRS
    assert d["scene_ids"] == ["S2A_a", "S2B_b"]
    assert d["scenes_with_clear_pixels"] == 2
    assert d["clear_observations_median"] == 1.5  # west 1, east 2
    assert d["resolution_m"] == 40.0 and d["method"] == "reviewed"
    assert d["year"] == 2025 and d["scenes_found"] == 2
    assert batch.observations[0].lineage_json["year"] == 2025
    assert not batch.required_artifacts  # the file is the layer's to keep


def test_no_scene_writes_no_observation(tmp_path: Path, setup: dict[str, Any]) -> None:
    setup["items"].clear()
    batch = s2.run_green(tmp_path, setup["upstreams"])
    assert batch.observations == []
    assert batch.details_json["outcome"] == "no_scenes"


# Custom areas (ADR 0021): measured on the pixels, as the region is.

METHODS = {
    "reviewed": (_zonal_means, {}),
    "legacy_ee": (
        legacy_ee.centre_means,
        {"method": "legacy_ee", "metric_crs": s2.CRS},
    ),
}


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    s2.legacy_bucket(monkeypatch)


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
    tmp_path: Path, setup: dict[str, Any], bucket: None, method: str
) -> None:
    zonal, params = METHODS[method]
    # one inside the green half, one across both, one overlapping the other two
    upstreams, areas = _with_areas(setup, [(0, 150), (150, 300), (100, 250)])
    batch = s2.run_green(tmp_path, upstreams, **params)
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


@pytest.mark.parametrize("method", list(METHODS))
def test_legacy_measures_a_park_on_its_public_part(
    tmp_path: Path, setup: dict[str, Any], bucket: None, method: str
) -> None:
    """Legacy's ``NDVI_mean`` is over ``geom_public``; the reviewed method keeps the
    whole park (register, "Large public green space is...")."""
    from ghsci.loaders.builtins.open_space import PUBLIC_GEOMETRY_KEY

    zonal, params = METHODS[method]
    whole, public = s2.utm_box(50, 350), s2.utm_box(250, 350)
    park = s2.feature("open_space", "open_space_1", whole).model_copy(
        update={
            "attributes_json": {
                PUBLIC_GEOMETRY_KEY: shapely.wkb.dumps(public).hex().upper()
            }
        }
    )
    upstreams = setup["upstreams"] | {"open_space": s2.upstream("open_space", [park])}
    batch = s2.run_green(tmp_path, upstreams, **params)
    on_whole, on_public = zonal(_composite(tmp_path), [whole, public], 0.2)["ndvi"]
    assert on_whole != on_public
    measured = _values(batch)[park.id, "ndvi_mean"]
    assert measured == (on_public if method == "legacy_ee" else on_whole)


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
    tmp_path: Path, setup: dict[str, Any], bucket: None, method: str
) -> None:
    """Edges on the pixel edges of the method's grid (40 m, or legacy's 50 m), so
    every pixel is wholly in one area: the areas' green pixels add up to the
    region's."""
    _, params = METHODS[method]
    upstreams, areas = _with_areas(setup, TILING[method])
    batch = s2.run_green(tmp_path, upstreams, **params)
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
    without = s2.run_green(tmp_path, setup["upstreams"])
    with_areas = s2.run_green(tmp_path, upstreams)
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
        (ids["region"], "ndvi_mean"),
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
    batch = s2.run_green(tmp_path, upstreams, region_record_ref="unbuffered")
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
    batch = s2.run_green(tmp_path, upstreams, region_record_ref="unbuffered")
    assert batch.details_json["outcome"] == "ok"
    v = _values(batch)
    assert v[park.id, "ndvi_mean"] == pytest.approx(1 / 3, abs=1e-3)
    assert v[region.id, "green_share"] is None


@pytest.mark.parametrize("method", list(METHODS))
def test_greenness_reads_no_scene_and_builds_nothing(
    tmp_path: Path,
    setup: dict[str, Any],
    bucket: None,
    method: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenes are searched, read and composited by the layer loader only."""
    _, params = METHODS[method]
    region = {"region": setup["upstreams"]["region"]}
    layer = s2.run_ndvi_year(tmp_path, region, **params)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("an index loader does not read imagery")

    monkeypatch.setattr(httpx, "post", boom)
    monkeypatch.setattr(httpx, "get", boom)
    monkeypatch.setattr(sentinel2, "search", boom)
    monkeypatch.setattr(sentinel2, "index_pass_on_tiles", boom)
    monkeypatch.setattr(legacy_ee, "scene_reader", boom)
    monkeypatch.setattr(composite, "build_composite", boom)
    batch = GreennessLoader().derive(
        s2.green_context(tmp_path), setup["upstreams"] | {"ndvi_year": layer}
    )
    assert batch.details_json["outcome"] == "ok" and len(batch.observations) == 9
    assert batch.details_json["method"] == method
    assert not batch.required_artifacts


def test_a_layer_without_a_file_retires_the_observations(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    setup["items"].clear()
    batch = s2.run_green(tmp_path, setup["upstreams"])
    assert batch.observations == []
    assert batch.retired_observation_scopes == list(OBSERVATION_SCOPES)
    assert batch.details_json == {
        "method": "reviewed",
        "year": 2025,
        "scenes_found": 0,
        "outcome": "no_scenes",
    }


def test_scenes_with_no_clear_pixel_retire_the_observations(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    for item in setup["items"]:
        for asset in ("red", "nir", "scl"):
            s2.blank(item["assets"][asset]["href"])
    batch = s2.run_green(tmp_path, setup["upstreams"])
    assert batch.details_json["outcome"] == "no_clear_pixel"
    assert batch.observations == []
    assert batch.retired_observation_scopes == list(OBSERVATION_SCOPES)


def test_green_names_the_scenes_the_layer_had_no_cloud_mask_for(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(httpx, "get", s2.fake_bucket({}))
    batch = s2.run_green(
        tmp_path, setup["upstreams"], method="legacy_ee", metric_crs=s2.CRS
    )
    assert batch.details_json["scenes_without_cloud_mask"] == ["S2A_a", "S2B_b"]
    assert batch.details_json["outcome"] == "no_clear_pixel"


def test_a_parameter_no_loader_takes_is_refused(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """The helper shares parameters out between two loaders: a misspelt one must not
    vanish and leave the test running on a default."""
    with pytest.raises(TypeError, match="ndvi_treshold"):
        s2.run_green(tmp_path, setup["upstreams"], ndvi_treshold=0.9)


def test_how_the_composite_is_built_is_not_greens_code() -> None:
    """As for heat: an edit to the layer loader re-keys the layer, not green. (Legacy's
    zonal rule lives beside legacy's reader, so that module is green's too.)"""
    from ghsci.loaders._ingestion import loader_code_files
    from ghsci.loaders.builtins.greenness import GreennessLoader

    names = {path.name for path in loader_code_files(GreennessLoader)}
    assert "_layer_roles.py" in names
    assert not names & {"ndvi_year.py", "sentinel2.py"}
