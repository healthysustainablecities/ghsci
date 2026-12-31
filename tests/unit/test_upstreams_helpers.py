"""Tier 2 — shared ``_upstreams`` accessors used by every derived OSM-chain
loader (NetworkLoader / PoiLoader / OpenSpaceLoader / GtfsLoader).

These consolidate logic that was previously copy-pasted per loader; the
contract (strict record-ref match, loud raise on missing region feature /
missing OSM asset) is pinned here once.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry
import shapely.wkb

from ghsci.imagery import green_ee
from ghsci.loaders.builtins import _upstreams, custom_areas
from ghsci.loaders.builtins.custom_areas import CustomAreasLoader
from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
from ghsci.loaders.builtins.open_space import OpenSpaceLoader
from ghsci.loaders.builtins.poi import PoiLoader
from ghsci.roi._geometry import resolve_metric_crs
from tests._support.feature_seed import ZONE_EDGE_REGION


def _region_result(refs_to_geom: dict[str, object]) -> SimpleNamespace:
    features = [
        SimpleNamespace(
            source_record_ref=ref,
            geometry_wkb_hex=shapely.wkb.dumps(geom).hex(),
        )
        for ref, geom in refs_to_geom.items()
    ]
    return SimpleNamespace(applied={"features": features})


@pytest.mark.unit
def test_region_polygon_returns_matching_feature() -> None:
    box = shapely.geometry.box(0, 0, 1, 1)
    result = _region_result(
        {"project_region": box, "other": shapely.geometry.box(5, 5, 6, 6)}
    )
    geom = _upstreams.region_polygon(result, "project_region", loader_name="PoiLoader")
    assert geom.equals(box)


@pytest.mark.unit
def test_region_polygon_missing_ref_raises_with_loader_name_and_seen_refs() -> None:
    result = _region_result({"project_region": shapely.geometry.box(0, 0, 1, 1)})
    with pytest.raises(
        ValueError, match="NetworkLoader: region feature 'nope' not found"
    ):
        _upstreams.region_polygon(result, "nope", loader_name="NetworkLoader")


@pytest.mark.unit
def test_require_osm_asset_returns_path_for_each_kind() -> None:
    osm_result = SimpleNamespace(
        raw_asset=SimpleNamespace(path="/data/raw/x.osm.pbf"),
        standardized_asset=SimpleNamespace(path="/data/std/x.parquet"),
    )
    raw = _upstreams.require_osm_asset(
        osm_result, kind="raw", loader_name="NetworkLoader"
    )
    std = _upstreams.require_osm_asset(
        osm_result, kind="standardized", loader_name="PoiLoader"
    )
    assert str(raw) == "/data/raw/x.osm.pbf"
    assert str(std) == "/data/std/x.parquet"


@pytest.mark.unit
def test_require_osm_asset_none_raises_naming_the_step() -> None:
    osm_result = SimpleNamespace(raw_asset=None, standardized_asset=None)
    with pytest.raises(ValueError, match="fetch_raw step ran"):
        _upstreams.require_osm_asset(
            osm_result, kind="raw", loader_name="NetworkLoader"
        )
    with pytest.raises(ValueError, match="standardize step ran"):
        _upstreams.require_osm_asset(
            osm_result, kind="standardized", loader_name="OpenSpaceLoader"
        )


def test_grid_raster_without_a_path_says_so() -> None:
    from ghsci.loaders.result import LoaderRunResult

    grid = LoaderRunResult.model_construct(
        params={"feature_type_id": "g", "fetch": {"provider": "worldpop"}}
    )
    with pytest.raises(ValueError, match="X .*population raster"):
        _upstreams.grid_raster(grid, owner="X")


def test_grid_raster_is_the_grids_params() -> None:
    from ghsci.loaders.result import LoaderRunResult

    grid = LoaderRunResult.model_construct(
        params={"feature_type_id": "g", "source_path": "/p.tif", "band": 2}
    )
    params = _upstreams.grid_raster(grid, owner="X")
    assert (params.source_path, params.band) == ("/p.tif", 2)


def test_grid_cells_are_the_grid_cell_features() -> None:
    cell = SimpleNamespace(type_slug="grid_cell", id="a")
    other = SimpleNamespace(type_slug="region", id="r")
    grid = SimpleNamespace(applied={"features": [other, cell]})
    assert _upstreams.grid_cells(grid) == [cell]  # type: ignore[arg-type]


def test_population_by_cell_leaves_out_missing() -> None:
    layers = {"population_total": {"a": 800.0, "b": None}, "x": {"a": 9.0}}
    grid = SimpleNamespace(applied={"grid_layers": layers})
    assert _upstreams.population_by_cell(grid) == {"a": 800.0}  # type: ignore[arg-type]


def test_run_metric_crs_reads_the_plain_region() -> None:
    def result(**attributes: object) -> SimpleNamespace:
        region = SimpleNamespace(
            source_record_ref="project_region", attributes_json=attributes
        )
        return SimpleNamespace(applied={"features": [region]})

    crs = _upstreams.run_metric_crs(result(metric_crs="EPSG:32630"), loader_name="X")  # type: ignore[arg-type]
    assert crs == "EPSG:32630"
    with pytest.raises(ValueError, match="X: .*metric_crs"):
        _upstreams.run_metric_crs(result(), loader_name="X")  # type: ignore[arg-type]


class _AskedFor(Exception):
    """Raised by the spy where a loader hands its CRS on: nothing past it runs."""


def _derive(loader: Any) -> Callable[..., Any]:
    return lambda ctx, upstreams: loader().derive(ctx, upstreams)


# Where each reader hands its CRS to what projects, and how that takes it: a positional
# index or a keyword. The network's is read off its stored feature, in
# ``tests/integration/test_one_metric_crs.py``.
_READERS = [
    pytest.param(
        _derive(OpenSpaceLoader),
        (OpenSpaceLoader, "_read_metric_polygons", 3),
        {},
        id="open_space",
    ),
    pytest.param(
        _derive(PoiLoader),
        (PoiLoader, "_read_osm_parquet", "legacy_crs"),
        {"osm_model": "legacy"},
        id="poi",
    ),
    pytest.param(
        lambda ctx, upstreams: NdviYearLoader.resolve_runtime_params(
            ctx.params, upstreams
        ),
        (green_ee, "search_bounds", 1),
        {"method": "legacy_ee", "year": 2025},
        id="ndvi_year",
    ),
    pytest.param(
        _derive(CustomAreasLoader),
        (custom_areas, "check_area_file", "metric_crs"),
        {"source_path": "areas.gpkg", "population_border_cells": "whole"},
        id="custom_areas",
    ),
]


@pytest.mark.parametrize(("run", "handed_to", "params"), _READERS)
def test_a_reader_works_in_the_regions_crs_not_its_own_zone(
    run: Callable[..., Any],
    handed_to: tuple[Any, str, int | str],
    params: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert resolve_metric_crs(ZONE_EDGE_REGION, None) == "EPSG:32630"
    region = SimpleNamespace(
        source_record_ref="project_region",
        geometry_wkb_hex=shapely.to_wkb(ZONE_EDGE_REGION, hex=True),
        attributes_json={"metric_crs": "EPSG:32631"},
    )
    upstreams = {
        "region": SimpleNamespace(applied={"features": [region]}),
        "osm": SimpleNamespace(standardized_asset=SimpleNamespace(path=Path("osm"))),
    }
    owner, name, where = handed_to

    def spy(*args: Any, **kwargs: Any) -> None:
        raise _AskedFor(args[where] if isinstance(where, int) else kwargs[where])

    monkeypatch.setattr(owner, name, spy)
    ctx = SimpleNamespace(params={"feature_type_id": str(uuid4()), **params})
    with pytest.raises(_AskedFor, match=r"^EPSG:32631$"):
        run(ctx, upstreams)
