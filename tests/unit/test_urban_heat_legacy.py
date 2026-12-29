"""The heat loader under the legacy methods (``legacy_open``, ``legacy_ee``): legacy's
index on legacy's grids, from the season's composites and heat's own inputs, onto the
project's cells (``ghsci.loaders.builtins._urban_heat_legacy``)."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from shapely.geometry import box

from ghsci._hashing import tagged_digest
from ghsci.imagery import heat_ee, heat_inputs, legacy_grid
from ghsci.loaders.builtins import _legacy_heat_files, _urban_heat_legacy
from ghsci.loaders.builtins._heat_keys import LEGACY_RESULT_KEYS
from ghsci.loaders.builtins.urban_heat import (
    CELL_KEYS,
    SEASON_KEYS,
    UrbanHeatLoader,
)
from ghsci.loaders.types import CuratedWriteBatch, ResolvedSource
from ghsci.spatial.geo import reproject
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

WINDOW = ["2025-05-01", "2025-09-01"]
SCALE = 1000.0
#: A 2 km square in the fixture's UTM zone, and its 1,600 m buffer.
REGION_M = box(s2.WEST, s2.NORTH - 2000, s2.WEST + 2000, s2.NORTH)
BUFFER_M = REGION_M.buffer(1600, join_style="mitre")
INPUT_KEYS = ("lcz", "popv", "cdr", "shdi", "imr")


def _4326(shape: Any) -> Any:
    return reproject(shape, src_crs=s2.CRS, dst_crs="EPSG:4326")


def _region() -> Any:
    buffered = s2.feature("region", "project_region_buffered", _4326(BUFFER_M))
    buffered = buffered.model_copy(update={"attributes_json": {"buffer_m": 1600.0}})
    return s2.upstream(
        "region", [s2.feature("region", "project_region", _4326(REGION_M)), buffered]
    )


def _season(window: list[str] = WINDOW) -> Any:
    sentinel = s2.feature("heat_season", "heat_season", _4326(REGION_M))
    sentinel = sentinel.model_copy(
        update={
            "attributes_json": {
                "window": window,
                "scale_m": SCALE,
                "metric_crs": s2.CRS,
                "year": 2025,
            }
        }
    )
    return s2.upstream("heat_season", [sentinel])


def _metric(shape: Any) -> Any:
    """``shape`` as the loader sees it: through EPSG:4326 and back."""
    return reproject(_4326(shape), src_crs="EPSG:4326", dst_crs=s2.CRS)


def _points(buffer_m: Any = BUFFER_M) -> dict[str, Any]:
    return legacy_grid.grids(_metric(REGION_M), _metric(buffer_m), s2.CRS, SCALE)


def _constant(points: dict[str, Any], value: float) -> dict[str, Any]:
    return {
        n: (np.full(p.x.shape, value), np.ones(p.x.shape)) for n, p in points.items()
    }


def _composite(
    tmp_path: Path,
    role: str,
    keys: tuple[str, str],
    *,
    points: dict[str, Any] | None = None,
    period: list[str] = WINDOW,
) -> Any:
    points = points or _points()
    folder = tmp_path / role
    folder.mkdir(exist_ok=True)
    layers = {
        k: {
            n: (np.linspace(0.1, 0.9, p.x.size).reshape(p.x.shape), np.ones(p.x.shape))
            for n, p in points.items()
        }
        for k in keys
    }
    bands = legacy_grid.write_grids(layers, points, folder)
    grid = {n: dict(legacy_grid.grid_of(p).__dict__) for n, p in points.items()}
    feature = s2.feature(role, role, _4326(BUFFER_M)).model_copy(
        update={
            "attributes_json": {
                "path": str(folder / "cells.tif"),
                "bands": bands,
                "grid": grid,
                "period": period,
                "method": "legacy_open",
                "scene_ids": [f"{role}_1"],
                "scene_ids_by_collection": {role: [f"{role}_1"]},
            }
        }
    )
    return s2.upstream(role, [feature])


#: People per 100 m pixel of the project's population raster: 500 per km².
PEOPLE_PER_PIXEL = 5.0


def _population_raster(tmp_path: Path) -> Path:
    """The raster the project's grid read: 100 m pixels, 3 km around the cells."""
    import rasterio
    from rasterio.transform import from_origin

    path = tmp_path / "population.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=50,
        height=50,
        count=1,
        dtype="float32",
        crs=s2.CRS,
        transform=from_origin(s2.WEST - 1500, s2.NORTH + 1500, 100, 100),
        nodata=-1.0,
    ) as dst:
        dst.write(np.full((50, 50), PEOPLE_PER_PIXEL, np.float32), 1)
    return path


def _cells(tmp_path: Path) -> tuple[Any, list[Any]]:
    west = s2.feature(
        "grid_cell",
        "px_0_0",
        _4326(box(s2.WEST, s2.NORTH - 1000, s2.WEST + 1000, s2.NORTH)),
    )
    east = s2.feature(
        "grid_cell",
        "px_0_1",
        _4326(box(s2.WEST + 1000, s2.NORTH - 1000, s2.WEST + 2000, s2.NORTH)),
    )
    grid = s2.upstream("raster_grid", [west, east]).model_copy(
        update={
            "params": {
                "feature_type_id": "g",
                "source_path": str(_population_raster(tmp_path)),
                "nodata_policy": "zero",
            },
            "source_content_sha256": "raster-bytes",
        }
    )
    grid.applied["grid_layers"] = {  # type: ignore[index]
        "population_total": {west.id: 800.0, east.id: 400.0}
    }
    return grid, [west, east]


def _upstreams(tmp_path: Path, **layers: Any) -> dict[str, Any]:
    grid, _ = _cells(tmp_path)
    return {
        "region": _region(),
        "raster_grid": grid,
        "heat_season": _season(),
        "landsat_hot_season": layers.get("landsat")
        or _composite(tmp_path, "landsat_hot_season", ("lst", "albedo")),
        "s2_hot_season": layers.get("sentinel2")
        or _composite(tmp_path, "s2_hot_season", ("ndvi", "ndbi")),
    }


def _params(method: str = "legacy_open", **extra: Any) -> dict[str, Any]:
    return {
        "year": 2025,
        "method": method,
        "metric_crs": s2.CRS,
        "acquisition_region_record_ref": "project_region_buffered",
    } | extra


@pytest.fixture
def stub_inputs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Heat's own inputs, constant, on whatever grids the run asks for."""
    asked: dict[str, Any] = {"keys": INPUT_KEYS}

    def gather(ctx: Any, p: Any, sources: Any, points: Any, *a: Any) -> Any:
        asked["points"] = points
        return heat_inputs.Inputs(
            layers={k: _constant(points, 3.0 + i) for i, k in enumerate(asked["keys"])},
            land=np.full(points["cells"].x.shape, 100.0),
            ranges=None,
            details={"lcz": "stub"},
        )

    monkeypatch.setattr(_urban_heat_legacy, "gather", gather)
    return asked


def _derive(
    tmp_path: Path, upstreams: dict[str, Any], method: str = "legacy_open"
) -> CuratedWriteBatch:
    params = UrbanHeatLoader.resolve_runtime_params(_params(method), upstreams)
    ctx = s2.context(tmp_path, **params).model_copy(
        update={"resolved_sources": {"stub": _source("stub")}}
    )
    return UrbanHeatLoader().derive(ctx, upstreams)


def _source(key: str, **metadata: Any) -> ResolvedSource:
    return ResolvedSource(
        source_key=key,
        provider="test",
        source_uri="test",
        identity_sha256=key,
        resolved_at=datetime.now(UTC),
        metadata=metadata,
    )


def _written(batch: CuratedWriteBatch) -> dict[str, list[Any]]:
    """Each key's values on the cells."""
    return {w.attribute_key: w.values.tolist() for w in batch.grid_layers}


def _retired(batch: CuratedWriteBatch) -> set[str]:
    return set(batch.retired_grid_layers)


def test_legacy_without_season_is_refused() -> None:
    upstreams = {"region": _region()}
    with pytest.raises(ValueError, match="urban_heat under legacy_open needs"):
        UrbanHeatLoader.resolve_runtime_params(_params(), upstreams)


def test_legacy_selectors_hold_method_and_scale(tmp_path: Path) -> None:
    upstreams = {
        "region": _region(),
        "heat_season": _season(),
        "raster_grid": _cells(tmp_path)[0],
    }
    resolved = UrbanHeatLoader.resolve_runtime_params(_params(), upstreams)
    first = UrbanHeatLoader.source_selector(resolved)
    assert set(first) >= {"grdi", "lcz", "water"}
    other_scale = UrbanHeatLoader.source_selector(resolved | {"legacy_scale_m": 100.0})
    assert all(other_scale[k] != first[k] for k in first)
    ee = UrbanHeatLoader.source_selector(
        UrbanHeatLoader.resolve_runtime_params(_params("legacy_ee"), upstreams)
    )
    assert set(ee) == {"heat_assets", "lcz", "age_structure"}
    assert ee["lcz"] != first["lcz"]


@pytest.mark.usefixtures("stub_inputs")
def test_legacy_writes_inputs_and_results(tmp_path: Path) -> None:
    batch = _derive(tmp_path, _upstreams(tmp_path))
    written = _written(batch)
    for key in (
        "lst_c",
        "albedo",
        "ndvi_hot",
        "ndbi",
        "lcz_rank",
        "pop_density",
        "popv_pct",
        "cdr",
        "shdi",
        "imr",
        "heat_land_share",
        *LEGACY_RESULT_KEYS.values(),
    ):
        assert key in written, key
        assert len(written[key]) == 2
    assert {o.attribute_key: o.value_text for o in batch.observations} == dict(
        zip(SEASON_KEYS, WINDOW, strict=True)
    )
    classes = written[LEGACY_RESULT_KEYS["guhvi_class"]]
    assert all(c.is_integer() for c in classes)
    assert written["lcz_rank"] == [3.0, 3.0]
    details = batch.details_json
    assert details["method"] == "legacy_open"
    assert details["hot_season"] == WINDOW
    assert details["quintiles"] is not None
    assert set(details["scene_ids"]) == {"landsat_hot_season", "s2_hot_season"}


@pytest.mark.usefixtures("stub_inputs")
def test_layers_on_another_grid_are_refused(tmp_path: Path) -> None:
    other = _points(REGION_M.buffer(3200, join_style="mitre"))
    landsat = _composite(
        tmp_path, "landsat_hot_season", ("lst", "albedo"), points=other
    )
    with pytest.raises(ValueError, match="landsat_hot_season"):
        _derive(tmp_path, _upstreams(tmp_path, landsat=landsat))


@pytest.mark.usefixtures("stub_inputs")
def test_layers_of_another_season_are_refused(tmp_path: Path) -> None:
    sentinel2 = _composite(
        tmp_path, "s2_hot_season", ("ndvi", "ndbi"), period=["2024-05-01", "2024-09-01"]
    )
    with pytest.raises(ValueError, match="s2_hot_season"):
        _derive(tmp_path, _upstreams(tmp_path, sentinel2=sentinel2))


def test_without_deprivation_no_index_is_written(
    tmp_path: Path, stub_inputs: dict[str, Any]
) -> None:
    stub_inputs["keys"] = ("lcz", "popv", "cdr")
    batch = _derive(tmp_path, _upstreams(tmp_path))
    written = _written(batch)
    assert LEGACY_RESULT_KEYS["hei"] in written
    for key in ("aci", "guhvi", "guhvi_class"):
        assert LEGACY_RESULT_KEYS[key] not in written
        assert LEGACY_RESULT_KEYS[key] in _retired(batch)
    assert {"shdi", "imr"} <= _retired(batch)
    assert "shdi, imr" in batch.details_json["no_index"]


def test_without_ages_no_index_is_written(
    tmp_path: Path, stub_inputs: dict[str, Any]
) -> None:
    stub_inputs["keys"] = ("lcz", "shdi", "imr")
    batch = _derive(tmp_path, _upstreams(tmp_path))
    written = _written(batch)
    for key in ("aci", "guhvi", "guhvi_class"):
        assert LEGACY_RESULT_KEYS[key] not in written
    assert "cdr" in batch.details_json["no_index"]


@pytest.mark.usefixtures("stub_inputs")
def test_layers_of_another_method_are_refused(tmp_path: Path) -> None:
    """Composites built under legacy_open carry STAC scene ids, which no Earth Engine
    range can be read for."""
    with pytest.raises(
        ValueError, match="landsat_hot_season was built under legacy_open"
    ):
        _derive(tmp_path, _upstreams(tmp_path), method="legacy_ee")


@pytest.mark.usefixtures("stub_inputs")
def test_legacy_retires_the_keys_it_does_not_write(tmp_path: Path) -> None:
    batch = _derive(tmp_path, _upstreams(tmp_path))
    written = set(_written(batch))
    assert _retired(batch) == {k for k in CELL_KEYS if k not in written}


def test_pinned_inputs_read_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no(*a: Any, **k: Any) -> Any:
        raise AssertionError("read")

    for name in ("asset_versions", "collection_ids", "geometries"):
        monkeypatch.setattr(heat_ee, name, no)
    monkeypatch.setattr(_legacy_heat_files, "water_polygons", no)
    upstreams = {
        "region": _region(),
        "heat_season": _season(),
        "raster_grid": _cells(tmp_path)[0],
    }
    for method in ("legacy_ee", "legacy_open"):
        params = UrbanHeatLoader.resolve_runtime_params(_params(method), upstreams)
        params["age_countries"] = []
        pins = {
            part: _source(key)
            for part, key in UrbanHeatLoader.source_selector(params).items()
        }
        if "grdi" in pins:  # this deployment has no copy: that is what is pinned
            pins["grdi"] = _source(tagged_digest("grdi_absent", 2025))
        resolved = UrbanHeatLoader.resolve_source_with_context(
            params,
            cache_catalog_path=None,
            cache_enabled=True,
            source_update_mode="use_available",
            pinned=pins,
        )
        assert all(resolved[part] is pin for part, pin in pins.items())
        assert set(resolved) == set(pins)


@pytest.mark.usefixtures("stub_inputs")
def test_outside_the_measured_range_runs_and_says_so(tmp_path: Path) -> None:
    said = _derive(tmp_path, _upstreams(tmp_path)).details_json[
        "not_checked_against_legacy"
    ]
    assert "under 25 km²" in said
    assert "reviewed" not in said


def test_legacy_keeps_a_degenerate_earth_engine_range(
    tmp_path: Path, stub_inputs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    stubbed = _urban_heat_legacy.gather

    def with_ranges(*a: Any) -> Any:
        found = stubbed(*a)
        varied = {  # a lattice with a range of its own, that must not be used
            n: (np.linspace(1.0, 9.0, p.x.size).reshape(p.x.shape), np.ones(p.x.shape))
            for n, p in stub_inputs["points"].items()
        }
        return dataclasses.replace(
            found, layers=found.layers | {"lcz": varied}, ranges=given
        )

    monkeypatch.setattr(_urban_heat_legacy, "gather", with_ranges)
    given: dict[str, Any] = {}
    assert _derive(tmp_path, _upstreams(tmp_path)).details_json["ranges"]["lcz"]
    given = {"lcz": None}
    details = _derive(tmp_path, _upstreams(tmp_path)).details_json
    assert details["ranges"]["lcz"] is None


def test_the_seasons_year_is_judged(tmp_path: Path, stub_inputs: Any) -> None:
    window = ["2024-05-01", "2024-09-01"]
    upstreams = _upstreams(
        tmp_path,
        landsat=_composite(
            tmp_path, "landsat_hot_season", ("lst", "albedo"), period=window
        ),
        sentinel2=_composite(
            tmp_path, "s2_hot_season", ("ndvi", "ndbi"), period=window
        ),
    ) | {"heat_season": _season(window)}
    said = _derive(tmp_path, upstreams).details_json["not_checked_against_legacy"]
    assert "before 2025" in said


def test_a_buffer_other_than_1600_m_is_named() -> None:
    region = box(-15.45, 28.10, -15.35, 28.20)
    said = legacy_grid.unmeasured(region, 100.0, 2025, 800.0)
    assert said is not None and "1,600 m" in said
    assert legacy_grid.unmeasured(region, 100.0, 2025, 1600.0) is None


@pytest.mark.usefixtures("stub_inputs")
def test_population_density_is_read_from_the_grids_raster(tmp_path: Path) -> None:
    """The people of the project's own raster in each of legacy's cells, per km²,
    whatever people the grid's cells hold (800 and 400 here)."""
    written = _written(_derive(tmp_path, _upstreams(tmp_path)))
    assert written["pop_density"] == [pytest.approx(500.0, rel=2e-3)] * 2


@pytest.mark.usefixtures("stub_inputs")
def test_density_is_scored_on_the_range_of_the_cells_not_of_pixels(
    tmp_path: Path,
) -> None:
    """One 100 m pixel of 500 people is 50,000 per km² of its own, but its cell's
    density is 995: the scale ends there."""
    import rasterio

    upstreams = _upstreams(tmp_path)
    with rasterio.open(tmp_path / "population.tif", "r+") as raster:
        people = raster.read(1)
        people[20, 20] = 500.0
        raster.write(people, 1)
    low, high = _derive(tmp_path, upstreams).details_json["ranges"]["popd"]
    assert low == pytest.approx(500.0, rel=2e-3)
    assert high == pytest.approx(995.0, rel=2e-3)


def test_the_rasters_bytes_key_the_run(tmp_path: Path) -> None:
    resolved = UrbanHeatLoader.resolve_runtime_params(_params(), _upstreams(tmp_path))
    assert resolved["population_sha256"] == "raster-bytes"


@pytest.mark.usefixtures("stub_inputs")
def test_without_the_grids_raster_heat_says_so(tmp_path: Path) -> None:
    upstreams = _upstreams(tmp_path)
    upstreams["raster_grid"] = upstreams["raster_grid"].model_copy(
        update={"params": {"feature_type_id": "g", "fetch": {"provider": "worldpop"}}}
    )
    with pytest.raises(ValueError, match="population raster"):
        _derive(tmp_path, upstreams)
