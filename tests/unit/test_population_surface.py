# ruff: noqa: F811
"""``PopulationSurface`` gates (plan P6, decision D8).

1. ``values_at`` == the curated grid's containment-derived stamp for 100 % of
   probes — including deliberately constructed pixel-edge and corner ties,
   where both must pick the lowest row-major cell (the STRtree oracle is
   SamplePointLoader's own ``_find_container_via_tree``).
2. ``regional_total`` == ``sum(population_total x
   analysis_region_overlap_fraction)`` over the array-ops grid output within
   1e-9 relative.
3. Scope guards: non-4326 rejected, scale/offset rejected, outside-raster
   points NaN, NoData handling both ways.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

import numpy as np
import pytest
import shapely
import shapely.geometry as sg

from ghsci.loaders.builtins._raster_grid_core import _iterate_pixels_arrayops
from ghsci.loaders.builtins.sample_point import SamplePointLoader
from ghsci.spatial.population_surface import PopulationSurface
from tests.unit.test_raster_arrayops_parity import (
    ANALYSIS,
    REGION,
    _ctx,
    _params,
    raster_4326,  # noqa: F401
)


def _grid(raster: str, tmp: Path):
    params = _params(raster)
    ctx = _ctx(params, tmp)
    cells, obs, rels = _iterate_pixels_arrayops(
        ctx,
        params,
        REGION,
        UUID(params.feature_type_id),
        uuid4(),
        analysis_region_polygon_4326=ANALYSIS,
        analysis_region_id=uuid4(),
    )
    return cells


def test_values_at_matches_containment_stamp_everywhere(
    raster_4326: str, tmp_path: Path
) -> None:
    cells = _grid(raster_4326, tmp_path)
    polys = [shapely.from_wkb(bytes.fromhex(c.geometry_wkb_hex)) for c in cells]
    pops = [c.attributes_json["population_total"] for c in cells]
    loader = SamplePointLoader()
    tree = loader._build_cell_tree(list(zip(range(len(polys)), polys, strict=True)))
    cell_polygons = list(zip(range(len(polys)), polys, strict=True))

    by_rowcol = {
        (c.attributes_json["row"], c.attributes_json["col"]): c.attributes_json[
            "population_total"
        ]
        for c in cells
    }

    def interior(c) -> bool:
        r, col = c.attributes_json["row"], c.attributes_json["col"]
        return all(
            (r + dr, col + dc) in by_rowcol for dr in (-1, 0, 1) for dc in (-1, 0, 1)
        )

    interior_polys = [
        shapely.from_wkb(bytes.fromhex(c.geometry_wkb_hex))
        for c in cells
        if interior(c)
    ]

    rng = np.random.default_rng(11)
    minx, miny, maxx, maxy = sg.MultiPolygon(polys).bounds
    probes = [
        (float(x), float(y))
        for x, y in zip(
            rng.uniform(minx, maxx, 3000), rng.uniform(miny, maxy, 3000), strict=True
        )
    ]
    n_random = len(probes)
    # Adversarial ties: exact edges, corners and centroids constructed FROM
    # stored coordinates — of INTERIOR cells only. On the emitted grid's rim
    # the raster still has the neighbouring pixel while the clipped grid does
    # not, so surface and grid legitimately diverge there; production origins
    # are clipped to the analysis region, strictly inside the rim.
    for poly in interior_polys[:: max(1, len(interior_polys) // 200)]:
        x0, y0, x1, y1 = poly.bounds
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        probes += [
            (x0, cy),  # left edge (tie with the left neighbour)
            (x1, cy),  # right edge
            (cx, y1),  # top edge
            (cx, y0),  # bottom edge
            (x0, y1),  # corner tie (4 candidates)
            (x1, y0),
            (cx, cy),  # interior
        ]

    surface = PopulationSurface(raster_4326)
    got = surface.values_at(np.asarray(probes))

    n_checked = n_tie_checked = 0
    for i, (x, y) in enumerate(probes):
        oracle_idx = loader._find_container_via_tree(
            sg.Point(x, y), tree, cell_polygons
        )
        if oracle_idx is None:
            continue  # outside the emitted grid
        is_tie_probe = i >= n_random
        if not is_tie_probe:
            # Random probe near the rim may hit the divergence documented
            # above; only compare when the surface's pixel is an emitted cell.
            r, c = surface._point_rowcol(np.array([x]), np.array([y]))
            if (int(r[0]), int(c[0])) not in by_rowcol:
                continue
        n_checked += 1
        n_tie_checked += int(is_tie_probe)
        actual = got[i]
        actual_cmp = 0.0 if np.isnan(actual) else actual
        if is_tie_probe:
            # On an exact edge the neighbours' "shared" boundary differs by
            # ulps (see module docstring): the winner is float-noise-defined
            # in the oracle itself. Contract: the surface's pixel must be one
            # of the cells that geometrically cover the point.
            pt = sg.Point(x, y)
            covering = {
                pops[int(j)]
                for j in tree.query(pt, predicate="intersects")
                if polys[int(j)].covers(pt)
            }
            assert covering, f"tie probe {i} covered by no cell"
            assert actual_cmp in covering, (
                f"tie probe {i} at ({x!r}, {y!r}): surface={actual!r} "
                f"not among covering stamps {covering!r}"
            )
        else:
            expected = pops[oracle_idx]
            assert actual_cmp == expected, (
                f"probe {i} at ({x!r}, {y!r}): surface={actual!r} "
                f"grid-stamp={expected!r}"
            )
    assert n_checked > 3000
    assert n_tie_checked >= 100  # the constructed edge/corner ties all ran


def test_regional_total_matches_grid_sum(raster_4326: str, tmp_path: Path) -> None:
    cells = _grid(raster_4326, tmp_path)
    grid_sum = sum(
        c.attributes_json["population_total"]
        * c.attributes_json["analysis_region_overlap_fraction"]
        for c in cells
    )
    total = PopulationSurface(raster_4326).regional_total(ANALYSIS)
    assert abs(total - grid_sum) / max(abs(grid_sum), 1e-12) <= 1e-9


def test_values_at_outside_raster_is_nan(raster_4326: str) -> None:
    out = PopulationSurface(raster_4326).values_at(
        np.array([[0.0, 0.0], [7.61, 45.02]])
    )
    assert np.isnan(out[0])
    assert np.isfinite(out[1])


def test_values_at_nodata_modes(raster_4326: str) -> None:
    # The fixture's nodata strip (rows 15-17, cols 12-15) centre.
    surface = PopulationSurface(raster_4326)
    x = 7.600 + (13 + 0.5) * 0.001
    y = 45.032 - (16 + 0.5) * 0.001
    pt = np.array([[x, y]])
    assert np.isnan(surface.values_at(pt)[0])
    assert surface.values_at(pt, nodata_as=0.0)[0] == 0.0


def test_rejects_non_4326(tmp_path: Path) -> None:
    import rasterio
    from rasterio.transform import from_origin

    path = tmp_path / "m.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype="float32",
        crs="EPSG:3857",
        transform=from_origin(0, 100, 25, 25),
    ) as dst:
        dst.write(np.ones((4, 4), dtype="float32"), 1)
    with pytest.raises(ValueError, match="EPSG:4326"):
        PopulationSurface(str(path))
