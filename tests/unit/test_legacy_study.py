"""Legacy's study setup, shared by heat_season, the two composites and urban_heat."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from shapely.geometry import box

from ghsci.loaders.builtins import _legacy_study
from ghsci.spatial.geo import reproject
from tests._support import sentinel2 as s2

REGION = box(500_000.0, 5_000_000.0, 502_000.0, 5_002_000.0)
BUFFER = REGION.buffer(1600.0)


def _4326(shape: Any) -> Any:
    return reproject(shape, src_crs=s2.CRS, dst_crs="EPSG:4326")


def _upstreams(**more: Any) -> dict[str, Any]:
    return {
        "region": s2.upstream(
            "region",
            [
                s2.feature("region", "project_region", _4326(REGION)),
                s2.feature(
                    "region", "project_region_buffered", _4326(BUFFER)
                ).model_copy(update={"attributes_json": {"buffer_m": 1600.0}}),
            ],
        ),
        **more,
    }


def test_the_study_is_the_region_and_its_buffer() -> None:
    region, buffered, buffer_m = _legacy_study.study(
        _upstreams(),
        region_ref="project_region",
        buffered_ref="project_region_buffered",
        owner="X",
    )
    assert buffer_m == 1600.0
    assert region.equals_exact(_4326(REGION), 1e-12)
    assert buffered.equals_exact(_4326(BUFFER), 1e-12)


def test_season_params_refuse_without_season() -> None:
    with pytest.raises(
        ValueError, match="^X under legacy_open needs heat_season's window; "
    ):
        _legacy_study.season_params(
            _upstreams(), method="legacy_open", metric_crs=s2.CRS, owner="X"
        )


def test_season_params_refuse_without_metric_crs() -> None:
    with pytest.raises(ValueError, match="^X under legacy_ee needs metric_crs$"):
        _legacy_study.season_params(
            _upstreams(heat_season=object()),
            method="legacy_ee",
            metric_crs=None,
            owner="X",
        )


def test_regions_refuse_before_runtime() -> None:
    p = SimpleNamespace(region_wkt=None, buffered_wkt=None)
    with pytest.raises(ValueError, match="X: resolve_runtime_params must run first"):
        _legacy_study.regions(p, owner="X")


def test_in_metric_reprojects_both() -> None:
    region_m, buffer_m = _legacy_study.in_metric(s2.CRS, _4326(REGION), _4326(BUFFER))
    assert region_m.equals_exact(REGION, 1e-6)
    assert buffer_m.symmetric_difference(BUFFER).area < 1e-3
