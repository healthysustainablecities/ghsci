"""The near-tile filter of ``network_tile_from_parquet`` only saves work: every
tile is byte-identical to the one read without it."""

from __future__ import annotations

import math
from pathlib import Path

import geopandas as gpd  # type: ignore[import-untyped]
import numpy as np
import pytest
import shapely

from ghsci.storage.duckdb import tile as tile_module

pytestmark = pytest.mark.unit

_CRS = "EPSG:32628"  # UTM 28N, Las Palmas


def _tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2**z
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return int((lon + 180) / 360 * n), int(y)


@pytest.mark.parametrize("encoding", ["geoarrow", "WKB"])
def test_near_filter_leaves_every_tile_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, encoding: str
) -> None:
    rng = np.random.default_rng(7)
    n = 3000
    start = np.stack(
        [rng.uniform(452_000, 462_000, n), rng.uniform(3_104_000, 3_114_000, n)], 1
    )
    end = start + rng.normal(0, 80, (n, 2))
    edges = tmp_path / "edges.parquet"
    gpd.GeoDataFrame(
        {"u": np.arange(n), "v": np.arange(n) + 1, "key": np.zeros(n, dtype="int64")},
        geometry=shapely.linestrings(np.stack([start, end], 1)),
        crs=_CRS,
    ).to_parquet(edges, geometry_encoding=encoding, index=False)

    con = tile_module.scratch_spatial_connection()
    geom_expr = tile_module.parquet_geometry_expr(con, edges)
    assert geom_expr is not None

    def read(z: int, x: int, y: int, min_zoom: int) -> bytes | None:
        monkeypatch.setattr(tile_module, "_NEAR_MIN_ZOOM", min_zoom)
        return tile_module.network_tile_from_parquet(
            con,
            edges_path=edges,
            target_crs=_CRS,
            geom_expr=geom_expr,
            z=z,
            x=x,
            y=y,
            extent=4096,
            buffer=64,
            simplify_tolerance_m=2.0,
        )

    seen = 0
    for z in (12, 13, 14):
        x0, y1 = _tile(-15.52, 28.03, z)
        x1, y0 = _tile(-15.36, 28.17, z)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                without = read(z, x, y, 99)
                assert read(z, x, y, 12) == without
                seen += without is not None
    assert seen > 20
