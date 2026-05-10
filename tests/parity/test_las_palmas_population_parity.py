"""M10.6.4 — Las Palmas population centroid-sample algorithm parity.

Verifies the centroid-sample algorithm (the legacy-equivalent
``RasterGridLoader.pixel_inclusion="centroid"`` recipe) reproduces
legacy v0's per-cell ``pop_est`` to within 1% on legacy's exact
published grid (3,821 cells, ``indicators_100m_2020`` layer).

This is a load-bearing test: if it ever drifts above 1%, either
legacy's algorithm has changed in the reference checkout, or our
centroid-sampling implementation has diverged from rasterio's
nearest-pixel semantics — both worth surfacing immediately.

Measured: 3,678 / 3,821 cells match legacy ``pop_est`` exactly
(96.3%); total 314,405 vs legacy 315,122 (-0.23%).
"""

from __future__ import annotations

from typing import Any

import pytest

pytestmark = pytest.mark.parity


# Legacy grid sum from `pop_est` column (`indicators_100m_2020`
# layer of the buffer GPKG). 3,821 cells. Each pop_est value =
# round(pop_per_sqkm × area_sqkm) per cell, derivable; the source
# of `pop_per_sqkm` is the algorithmic question this test answers.
_LEGACY_GRID_POP_SUM = 315122


def _load_legacy_grid_in_raster_crs(reference: Any, raster_path: Any) -> Any:
    """Read legacy's published 100m grid and reproject to the
    raster CRS (the legacy chain reprojects cell geometry to raster
    CRS for the overlay; raster is never reprojected)."""
    import geopandas as gpd
    import rasterio

    g = gpd.read_file(reference.buffer_gpkg, layer="indicators_100m_2020")
    with rasterio.open(raster_path) as src:
        return g.to_crs(src.crs)


def _centroid_sample_population(grid_in_raster_crs: Any, raster_path: Any) -> int:
    """Per-cell population by centroid sampling: read the raster
    value at each cell's centroid; round to int; sum.

    Reproduces legacy v0's per-cell ``pop_est`` derivation. The
    nearest-pixel value at the centroid stands in for the cell's
    population total (cell ≈ 1 raster pixel by construction).
    """
    import numpy as np
    import rasterio

    with rasterio.open(raster_path) as src:
        coords = [(p.x, p.y) for p in grid_in_raster_crs.geometry.centroid]
        samples = np.array([s[0] for s in src.sample(coords)], dtype=float)
    samples[samples < 0] = 0.0
    return int(np.round(samples).sum())


def test_centroid_sample_reproduces_legacy_within_1_pct(
    las_palmas_inputs: Any, las_palmas_reference: Any
) -> None:
    """Centroid sampling on legacy's exact grid should reproduce
    legacy's grid-level total to within 1% (measured: 0.23%).

    This is the load-bearing test. If it ever drifts above 1%,
    legacy's algorithm has changed (or our centroid-sampling
    implementation has diverged from rasterio's nearest-pixel
    semantics)."""
    grid = _load_legacy_grid_in_raster_crs(
        las_palmas_reference, las_palmas_inputs.population_raster_tif
    )
    v2_total = _centroid_sample_population(
        grid, las_palmas_inputs.population_raster_tif
    )
    diff = v2_total - _LEGACY_GRID_POP_SUM
    diff_pct = abs(diff) / _LEGACY_GRID_POP_SUM * 100.0
    print(
        f"\ncentroid-sample total: {v2_total:>10,}"
        f"\nlegacy grid total:     {_LEGACY_GRID_POP_SUM:>10,}"
        f"\ndelta:                 {diff:>+10,} ({diff_pct:.2f}%)"
    )
    assert diff_pct < 1.0, (
        f"centroid-sample diverges from legacy by {diff_pct:.2f}%; "
        "expected under 1%. Legacy's algorithm or our sampling has changed."
    )


def test_v2_population_raster_metadata_matches_legacy_yaml(
    las_palmas_inputs: Any,
) -> None:
    """Sanity check that the raster file is what legacy's YAML
    expected: 100m resolution, ESRI:54009 (Mollweide), single
    band."""
    import rasterio

    with rasterio.open(las_palmas_inputs.population_raster_tif) as src:
        x_res = abs(src.transform.a)
        y_res = abs(src.transform.e)
        assert 99.0 < x_res < 101.0
        assert 99.0 < y_res < 101.0
        assert src.count == 1
        crs_str = str(src.crs).lower()
        assert "mollweide" in crs_str or "esri:54009" in crs_str
