"""Array-ops raster path == stripewise path, exactly (plan P2 gate).

The stripewise path is the retained oracle (itself gated against the scalar
reference in ``test_raster_grid_loader.py``); the array-ops path must produce
the SAME triple — features, observations, relationships — field-for-field:
same order, ids, WKB, values, fractions, areas, lineage. Every configuration
axis that changes emit behaviour gets a case: pixel_inclusion, thresholds via
min_intersection_pct, round_value, and all three nodata policies including
``"error"``'s first-offending-pixel determinism.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import pytest
import rasterio
import shapely.geometry
from rasterio.transform import from_origin

from ghsci.loaders.builtins._raster_grid_core import (
    _iterate_pixels_arrayops,
    _iterate_pixels_stripewise,
    iterate_pixels_vectorized,
)
from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams
from ghsci.loaders.types import LoaderContext


@pytest.fixture()
def raster_4326(tmp_path: Path) -> str:
    """32x32 px, 0.001-degree north-up 4326 grid near (7.6E, 45.0N), values
    row*100+col, with a NaN hole and a nodata strip."""
    path = tmp_path / "t.tif"
    h = w = 32
    data = (np.arange(h)[:, None] * 100.0 + np.arange(w)[None, :] + 0.25).astype(
        "float32"
    )
    data[15:18, 12:16] = -200.0  # nodata strip, centred inside ANALYSIS
    transform = from_origin(7.600, 45.032, 0.001, 0.001)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=h,
        width=w,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=transform,
        nodata=-200.0,
    ) as dst:
        dst.write(data, 1)
    return str(path)


def _params(source: str, **over: Any) -> RasterGridLoaderParams:
    base: dict[str, Any] = dict(
        source_path=source,
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        validate_as_cog=False,
    )
    base.update(over)
    return RasterGridLoaderParams(**base)


def _ctx(params: RasterGridLoaderParams, tmp: Path) -> LoaderContext:
    return LoaderContext(
        project_id=uuid4(),
        source_id=uuid4(),
        ingestion_run_id=uuid4(),
        config_snapshot_id=uuid4(),
        raw_dir=tmp / "raw",
        standardized_dir=tmp / "std",
        work_dir=tmp / "work",
        params=params.model_dump(mode="json"),
        started_at=datetime.now(UTC),
    )


# Irregular region: a box with a triangular bite, so boundary cells carry
# partial fractions on slanted edges (the interesting parity surface).
REGION = shapely.geometry.Polygon(
    [
        (7.6025, 45.0025),
        (7.6285, 45.0025),
        (7.6285, 45.0245),
        (7.6160, 45.0300),
        (7.6025, 45.0245),
    ]
)
# Unbuffered analysis polygon strictly inside the acquisition one, so the two
# fraction kinds diverge and some cells get no containment edge.
ANALYSIS = shapely.geometry.Polygon(
    [
        (7.6060, 45.0060),
        (7.6250, 45.0060),
        (7.6250, 45.0210),
        (7.6140, 45.0265),
        (7.6060, 45.0210),
    ]
)


def _run_both(params: RasterGridLoaderParams, tmp: Path):
    ctx = _ctx(params, tmp)
    ft = UUID(params.feature_type_id)
    region_id = uuid4()
    analysis_id = uuid4()
    a = _iterate_pixels_stripewise(
        ctx,
        params,
        REGION,
        ft,
        region_id,
        analysis_region_polygon_4326=ANALYSIS,
        analysis_region_id=analysis_id,
    )
    b = _iterate_pixels_arrayops(
        ctx,
        params,
        REGION,
        ft,
        region_id,
        analysis_region_polygon_4326=ANALYSIS,
        analysis_region_id=analysis_id,
    )
    return a, b


def _assert_identical(a, b) -> None:
    (af, ao, ar), (bf, bo, br) = a, b
    assert len(af) == len(bf) > 0
    assert len(ao) == len(bo)
    assert len(ar) == len(br)
    for x, y in zip(af, bf, strict=True):
        assert x.model_dump() == y.model_dump()
    for x, y in zip(ao, bo, strict=True):
        assert x.model_dump() == y.model_dump()
    for x, y in zip(ar, br, strict=True):
        assert x.model_dump() == y.model_dump()


def test_parity_intersect_zero_policy(raster_4326: str, tmp_path: Path) -> None:
    _assert_identical(*[_run_both(_params(raster_4326), tmp_path)][0])


def test_parity_centroid_mode(raster_4326: str, tmp_path: Path) -> None:
    _assert_identical(
        *[_run_both(_params(raster_4326, pixel_inclusion="centroid"), tmp_path)][0]
    )


def test_parity_min_intersection_pct(raster_4326: str, tmp_path: Path) -> None:
    _assert_identical(
        *[_run_both(_params(raster_4326, min_intersection_pct=0.4), tmp_path)][0]
    )


def test_parity_round_value(raster_4326: str, tmp_path: Path) -> None:
    _assert_identical(*[_run_both(_params(raster_4326, round_value=True), tmp_path)][0])


def test_parity_missing_policy_null_observations(
    raster_4326: str, tmp_path: Path
) -> None:
    a, b = _run_both(_params(raster_4326, nodata_policy="missing"), tmp_path)
    _assert_identical(a, b)
    flags = {o.quality_flag for o in b[1]}
    assert "null" in flags  # the NaN hole inside the analysis region surfaced


def test_error_policy_same_first_pixel(raster_4326: str, tmp_path: Path) -> None:
    params = _params(raster_4326, nodata_policy="error")
    ctx = _ctx(params, tmp_path)
    ft = UUID(params.feature_type_id)
    refs: list[str] = []
    for fn in (_iterate_pixels_stripewise, _iterate_pixels_arrayops):
        with pytest.raises(ValueError) as exc:
            fn(
                ctx,
                params,
                REGION,
                ft,
                uuid4(),
                analysis_region_polygon_4326=ANALYSIS,
                analysis_region_id=uuid4(),
            )
        refs.append(str(exc.value).split("'")[1])
    assert refs[0] == refs[1]
    assert refs[0].startswith("px_")


def test_dispatcher_env_flag_forces_stripewise(
    raster_4326: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GHSCI_LEGACY_EMIT=1 must never enter the array-ops body."""
    import ghsci.loaders.builtins._raster_grid_core as core

    def _boom(*a: Any, **k: Any):
        raise AssertionError("array-ops path entered under GHSCI_LEGACY_EMIT=1")

    monkeypatch.setattr(core, "_iterate_pixels_arrayops_columnar", _boom)
    monkeypatch.setenv("GHSCI_LEGACY_EMIT", "1")
    params = _params(raster_4326)
    out = iterate_pixels_vectorized(
        _ctx(params, tmp_path),
        params,
        REGION,
        UUID(params.feature_type_id),
        uuid4(),
        analysis_region_polygon_4326=ANALYSIS,
        analysis_region_id=uuid4(),
    )
    assert len(out[0]) > 0


def test_dispatcher_routes_non_4326_to_stripewise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A projected raster must take the stripewise path (row-area shortcut is
    only valid on a geographic north-up lattice)."""
    import ghsci.loaders.builtins._raster_grid_core as core

    path = tmp_path / "m.tif"
    h = w = 8
    data = np.ones((h, w), dtype="float32")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=h,
        width=w,
        count=1,
        dtype="float32",
        crs="EPSG:3857",
        transform=from_origin(846_000, 5_643_000, 100, 100),
        nodata=-200.0,
    ) as dst:
        dst.write(data, 1)

    def _boom(*a: Any, **k: Any):
        raise AssertionError("array-ops path entered for a non-4326 raster")

    monkeypatch.setattr(core, "_iterate_pixels_arrayops_columnar", _boom)
    params = _params(str(path))
    from rasterio.warp import transform_bounds

    w4326, s4326, e4326, n4326 = transform_bounds(
        "EPSG:3857", "EPSG:4326", 846_100, 5_642_300, 846_700, 5_642_900
    )
    region_m = shapely.geometry.box(w4326, s4326, e4326, n4326)
    out = iterate_pixels_vectorized(
        _ctx(params, tmp_path),
        params,
        region_m,
        UUID(params.feature_type_id),
        uuid4(),
        analysis_region_polygon_4326=region_m,
        analysis_region_id=uuid4(),
    )
    assert len(out[0]) > 0
